import hashlib
import hmac
import os
import secrets
import time
from contextlib import closing
from functools import wraps

from flask import abort, redirect, session

from database import get_setting
from utils.db import get_db
from utils.scan_state import end_cart

RFID_ENROLLMENT_SECONDS = 60

# Fetch the login generation in the same statement as the account. A restore
# can reuse a numeric ID for a different person. A database move, in contrast,
# preserves both the account and its generation.
SESSION_EPOCH_SQL = "COALESCE((SELECT wert FROM einstellungen WHERE schluessel='session_epoch'), '')"
ACCOUNTS_SQL = """EXISTS (SELECT 1 FROM einstellungen WHERE schluessel='benutzerkonten_aktiv'
                          AND LOWER(wert) IN ('1','true','yes','on'))"""
LOGIN_USER_SQL = f"""SELECT b.*, {SESSION_EPOCH_SQL} AS session_epoch
    FROM benutzer b WHERE b.aktiv=1 AND {ACCOUNTS_SQL} AND """


def invalidate_logins(conn):
    """Run inside the transaction disabling accounts or preparing a restore."""
    conn.execute(
        """INSERT INTO einstellungen(schluessel,wert) VALUES('session_epoch',?)
           ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert""",
        (secrets.token_hex(16),),
    )
    conn.execute("UPDATE mobile_api_tokens SET widerrufen_am=CURRENT_TIMESTAMP WHERE widerrufen_am IS NULL")
    conn.execute("UPDATE mobile_push_devices SET aktiviert=0 WHERE aktiviert=1")
    conn.execute("DELETE FROM scan_modes")
    conn.execute("DELETE FROM scanner_sessions")
    conn.execute("""UPDATE einstellungen SET wert='' WHERE schluessel IN
                    ('aktiver_scanner_benutzer','aktiver_scanner_benutzer_bis','aktiver_scanner_benutzer_quelle',
                     'rfid_anlernen_token','rfid_anlernen_bis','rfid_anlernen_hash')""")


def accounts_enabled(value=None):
    if value is None:
        value = get_setting("benutzerkonten_aktiv", "0")
    return value.lower() in {"1", "true", "yes", "on"}


def normalize_rfid(value):
    normalized = "".join(
        character
        for character in str(value or "").strip().upper()
        if character.isalnum()
    )
    if len(normalized) < 4 or len(normalized) > 128:
        raise ValueError("invalid RFID value")
    return normalized


def hash_rfid(value):
    normalized = normalize_rfid(value)
    secret = os.environ["SECRET_KEY"].encode()
    return hmac.new(
        secret,
        normalized.encode(),
        hashlib.sha256,
    ).hexdigest()


def start_rfid_enrollment():
    token = secrets.token_urlsafe(24)
    conn = get_db()
    with conn:
        conn.execute(
            """
            INSERT INTO einstellungen (schluessel, wert)
            VALUES ('rfid_anlernen_token', ?)
            ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert
            """,
            (token,),
        )
        conn.execute(
            """
            INSERT INTO einstellungen (schluessel, wert)
            VALUES ('rfid_anlernen_bis', ?)
            ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert
            """,
            (str(int(time.time()) + RFID_ENROLLMENT_SECONDS),),
        )
        conn.execute(
            """
            INSERT INTO einstellungen (schluessel, wert)
            VALUES ('rfid_anlernen_hash', '')
            ON CONFLICT(schluessel) DO UPDATE SET wert = excluded.wert
            """
        )
    conn.close()
    return token


def _enrollment_values(conn):
    return dict(conn.execute(
        """SELECT schluessel,wert FROM einstellungen WHERE schluessel IN
           ('rfid_anlernen_token','rfid_anlernen_bis','rfid_anlernen_hash')"""
    ).fetchall())


def _enrollment_status(values, token):
    if not token or not hmac.compare_digest(
        token.encode(), values.get("rfid_anlernen_token", "").encode()
    ):
        return "invalid"
    try:
        if int(values.get("rfid_anlernen_bis", "0")) < int(time.time()):
            return "expired"
    except ValueError:
        return "expired"
    return "captured" if values.get("rfid_anlernen_hash") else "waiting"


def capture_rfid_enrollment(uid):
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        values = _enrollment_values(conn)
        status = _enrollment_status(values, values.get("rfid_anlernen_token"))
        if status not in {"waiting", "captured"}:
            return False
        # Once shown as captured, a second card must not replace the first.
        if status == "waiting":
            conn.execute(
                """INSERT INTO einstellungen(schluessel,wert) VALUES('rfid_anlernen_hash',?)
                   ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert""",
                (hash_rfid(uid),),
            )
        return True


def rfid_enrollment_status(token):
    with closing(get_db()) as conn:
        return _enrollment_status(_enrollment_values(conn), token)


def consume_rfid_enrollment(token):
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        values = _enrollment_values(conn)
        if _enrollment_status(values, token) != "captured":
            return None
        conn.execute(
            """UPDATE einstellungen SET wert='' WHERE schluessel IN
               ('rfid_anlernen_token','rfid_anlernen_bis','rfid_anlernen_hash')"""
        )
        return values['rfid_anlernen_hash']


def current_user(*, accounts_active=None):
    user_id = session.get("user_id")
    if not user_id or not (accounts_enabled() if accounts_active is None else accounts_active):
        return None

    with closing(get_db()) as conn:
        user = conn.execute(
            f"""
            SELECT id, name, login_name, rolle, aktiv,
                   CASE WHEN rfid_hash IS NULL THEN 0 ELSE 1 END AS has_rfid,
                   {SESSION_EPOCH_SQL} AS session_epoch
            FROM benutzer
            WHERE id = ? AND aktiv = 1 AND {ACCOUNTS_SQL}
            """,
            (user_id,),
        ).fetchone()

    if user is None or user["session_epoch"] != session.get("session_epoch", ""):
        session.clear()
        return None
    return user


def set_scanner_user(user_id, duration_seconds=120, source="web", scanner_id=None):
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # A PIN check may have overlapped an account shutdown.
        if not conn.execute(
            f"SELECT 1 FROM benutzer WHERE id=? AND aktiv=1 AND {ACCOUNTS_SQL}", (user_id,)
        ).fetchone():
            return False
        expiry = int(time.time()) + duration_seconds
        if scanner_id:
            conn.execute("DELETE FROM scan_modes WHERE scanner_id=? AND mode='cart'", (scanner_id,))
            conn.execute(
                """INSERT INTO scanner_sessions (scanner_id, user_id, expires_at) VALUES (?, ?, ?)
                   ON CONFLICT(scanner_id) DO UPDATE SET
                   user_id=excluded.user_id, expires_at=excluded.expires_at""",
                (scanner_id, user_id, expiry),
            )
        else:
            _local_login(conn, user_id, expiry, source)
        return True


def _local_login(conn, user_id, expiry, source):
    # The scanner must never see a new account with the old session's expiry.
    conn.execute("""DELETE FROM scan_modes WHERE mode='cart' AND scanner_id IN
                    (SELECT scanner_id FROM scanner_geraete WHERE lokal_erkannt=1)""")
    conn.executemany("""INSERT INTO einstellungen(schluessel,wert) VALUES(?,?)
                         ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert""", [
        ("aktiver_scanner_benutzer", str(user_id)),
        ("aktiver_scanner_benutzer_bis", str(expiry)),
        ("aktiver_scanner_benutzer_quelle", source),
    ])


def clear_scanner_user():
    with closing(get_db()) as conn, conn:
        _local_login(conn, "", "", "")


def end_browser_modes():
    if session.get("operation_owner") or session.get("stocktake_owner"):
        with closing(get_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            carts = conn.execute("SELECT * FROM scan_modes WHERE owner=? AND mode='cart'",
                                 (session.get("operation_owner"),)).fetchall()
            for cart in carts:
                end_cart(conn, cart)
            conn.execute("DELETE FROM scan_modes WHERE owner=? AND mode='refill'",
                         (session.get("operation_owner"),))
            conn.execute("DELETE FROM scan_modes WHERE owner=? AND mode='stocktake'",
                         (session.get("stocktake_owner"),))


def login_user(user):
    end_browser_modes()
    session.clear()
    session["user_id"] = user["id"]
    session["session_epoch"] = user["session_epoch"]
    session.permanent = True


def booking_user():
    user = current_user()
    if user is None:
        return None, None
    return user["id"], user["name"]


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect("/anmelden")
        if user["rolle"] != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def settings_admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not accounts_enabled():
            return view(*args, **kwargs)
        user = current_user()
        if user is None:
            return redirect("/anmelden")
        if user["rolle"] != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapped
