"""Authenticated API used by the native Apple clients."""

import hashlib
import secrets
import time
from collections import defaultdict, deque
from contextlib import closing
from datetime import datetime
from functools import wraps

from flask import Blueprint, abort, jsonify, redirect, request
from werkzeug.security import check_password_hash

from database import get_setting
from location_inventory import resolve_location
from scanner_booking import book_barcode
from translation import get_default_language, normalize_language
from utils.auth import ACCOUNTS_SQL, LOGIN_USER_SQL, SESSION_EPOCH_SQL, accounts_enabled, current_user
from utils.csrf import csrf_exempt
from utils.db import get_db
from utils.operations import (
    active_locations,
    claim,
    positive,
    refresh_list,
    transaction,
    valid_location,
    web_location,
)
from utils.receipts import receive_lines
from utils.render import render_page
from utils.stock_dates import date_rows, date_status, parse_date
from version import CURRENT_VERSION

mobile_api_bp = Blueprint("mobile_api", __name__)
_login_attempts = defaultdict(deque)
_LOGIN_WINDOW_SECONDS = 300
_LOGIN_LIMIT = 8


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _login_allowed(remote_address):
    now = time.monotonic()
    attempts = _login_attempts[remote_address]
    while attempts and now - attempts[0] > _LOGIN_WINDOW_SECONDS:
        attempts.popleft()
    return len(attempts) < _LOGIN_LIMIT


def _record_failed_login(remote_address):
    _login_attempts[remote_address].append(time.monotonic())


def _authenticated_user():
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer "):
        return None
    token = authorization[7:].strip()
    if not token:
        return None
    with closing(get_db()) as conn, conn:
        user = conn.execute(
            f"""
            SELECT u.id, u.name, u.login_name, u.rolle, t.id AS token_id, t.location_id
            FROM mobile_api_tokens t
            JOIN benutzer u ON u.id=t.benutzer_id
            WHERE t.token_hash=? AND t.widerrufen_am IS NULL AND u.aktiv=1 AND {ACCOUNTS_SQL}
            """,
            (_token_hash(token),),
        ).fetchone()
        if user:
            conn.execute(
                "UPDATE mobile_api_tokens SET zuletzt_verwendet=? WHERE id=?",
                (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), user["token_id"]),
            )
    return user


def mobile_auth_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = _authenticated_user()
        if user is None:
            return jsonify(ok=False, error="unauthorized"), 401
        return view(user, *args, **kwargs)

    return csrf_exempt(wrapped)


def _user_payload(user):
    return {
        "id": user["id"],
        "name": user["name"],
        "login_name": user["login_name"],
        "role": user["rolle"],
    }


def _issue_token(user, location_id=None):
    token = secrets.token_urlsafe(48)
    with closing(get_db()) as conn, conn:
        # A restore or account shutdown may finish while checking a password.
        inserted = conn.execute(
            f"""INSERT INTO mobile_api_tokens (benutzer_id,token_hash,location_id,device_label)
                SELECT id,?,?,? FROM benutzer WHERE id=? AND aktiv=1
                AND {ACCOUNTS_SQL} AND {SESSION_EPOCH_SQL}=?""",
            (_token_hash(token), location_id, request.user_agent.string[:64], user["id"], user["session_epoch"]),
        )
        if not inserted.rowcount:
            return jsonify(ok=False, error="unauthorized"), 401
    return jsonify(ok=True, token=token, user=_user_payload(user))


@mobile_api_bp.post("/api/mobile/v1/login")
@csrf_exempt
def mobile_login():
    if not accounts_enabled():
        return jsonify(ok=False, error="accounts_disabled"), 409
    remote_address = request.remote_addr or "unknown"
    if not _login_allowed(remote_address):
        return jsonify(ok=False, error="rate_limited"), 429
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="invalid_request"), 400
    login_name = str(data.get("login_name", "")).strip()
    password = str(data.get("password", ""))
    if not login_name or not password or len(login_name) > 120 or len(password) > 512:
        return jsonify(ok=False, error="invalid_request"), 400
    conn = get_db()
    user = conn.execute(
        LOGIN_USER_SQL + "b.login_name=? COLLATE NOCASE",
        (login_name,),
    ).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        conn.close()
        _record_failed_login(remote_address)
        return jsonify(ok=False, error="invalid_credentials"), 401
    conn.close()
    _login_attempts.pop(remote_address, None)
    return _issue_token(user)


@mobile_api_bp.post("/api/mobile/v1/session")
def mobile_session_login():
    """Exchange an existing authenticated web session for a mobile API token."""
    user = current_user()
    if user is None:
        return jsonify(ok=False, error="unauthorized"), 401
    with closing(get_db()) as conn:
        location = web_location(conn)["location_id"] if request.cookies.get("fridge_location") else None
    return _issue_token(user, location)


@mobile_api_bp.post("/api/mobile/v1/logout")
@mobile_auth_required
def mobile_logout(user):
    authorization = request.headers.get("Authorization", "")[7:].strip()
    with transaction() as conn:
        revoked = conn.execute(
            """UPDATE mobile_api_tokens SET widerrufen_am=CURRENT_TIMESTAMP
               WHERE token_hash=? AND id=? AND widerrufen_am IS NULL""",
            (_token_hash(authorization), user["token_id"]),
        )
        if revoked.rowcount:
            # Old registrations have no reliable device link. Pause them until
            # the app registers them again, keeping other linked devices active.
            conn.execute(
                """UPDATE mobile_push_devices SET aktiviert=0
                   WHERE benutzer_id=? AND (api_token_id=? OR api_token_id IS NULL)""",
                (user["id"], user["token_id"]),
            )
    return jsonify(ok=True)


@mobile_api_bp.get("/api/mobile/v1/me")
@mobile_auth_required
def mobile_me(user):
    return jsonify(ok=True, user=_user_payload(user), version=CURRENT_VERSION)


@mobile_api_bp.get("/api/mobile/v1/dashboard")
@mobile_auth_required
def mobile_dashboard(user):
    conn = get_db()
    try:
        location = resolve_location(conn, scanner_id="", location_id=user["location_id"])
    except ValueError:
        conn.close()
        return jsonify(ok=False, error="invalid_location"), 409
    locations = active_locations(conn)
    products = conn.execute(
        """
        SELECT p.id,p.name,p.marke,p.verpackungsinfo,p.bestand AS total_stock,
               COALESCE(s.bestand,0) AS bestand,COALESCE(s.mindestbestand,p.mindestbestand) AS mindestbestand,
               COALESCE(s.sollbestand,p.sollbestand) AS sollbestand,p.preis_cent,p.waehrung,
               COALESCE(s.bestand,0) AS location_stock,
               (SELECT MIN(best_before) FROM stock_dates
                WHERE product_id=p.id AND location_id=s.standort_id) AS best_before,
               GROUP_CONCAT(pb.ean) AS barcodes
        FROM produkte p
        LEFT JOIN standort_bestaende s ON s.produkt_id=p.id AND s.standort_id=?
        LEFT JOIN produkt_barcodes pb ON pb.produkt_id=p.id
        GROUP BY p.id, s.standort_id, s.bestand, s.mindestbestand, s.sollbestand ORDER BY p.name COLLATE NOCASE
        """, (location["location_id"],)
    ).fetchall()
    bookings = conn.execute(
        """
        SELECT id,ean,produkt,aktion,zeitpunkt,menge,bestand_nachher,quelle,
               einzelpreis_cent,waehrung,benutzer_name,standort_name
        FROM buchungen WHERE storniert=0 ORDER BY id DESC LIMIT 30
        """
    ).fetchall()
    summary = {"products": len(products), "units": sum(p["location_stock"] for p in products),
               "total_units": sum(p["total_stock"] for p in products),
               "low_stock": sum(p["location_stock"] <= p["mindestbestand"] for p in products)}
    conn.close()
    return jsonify(
        ok=True,
        version=CURRENT_VERSION,
        language=normalize_language(get_setting("language", get_default_language())),
        user=_user_payload(user),
        location=location,
        locations=[dict(row) for row in locations],
        summary=summary,
        products=[dict(row) for row in products],
        bookings=[dict(row) for row in bookings],
    )


@mobile_api_bp.get("/api/mobile/v1/statistics")
@mobile_auth_required
def mobile_statistics(user):
    conn = get_db()
    totals = conn.execute(
        """
        SELECT COALESCE(-SUM(menge),0) AS drinks,
               COUNT(*) AS bookings,
               COUNT(DISTINCT date(zeitpunkt)) AS active_days
        FROM buchungen
        WHERE benutzer_id=? AND menge<0 AND storniert=0 AND quelle NOT IN ('storno', 'inventory-correction')
        """,
        (user["id"],),
    ).fetchone()
    by_product = conn.execute(
        """
        SELECT produkt,COALESCE(-SUM(menge),0) AS drinks,
               COALESCE(SUM(-menge*COALESCE(einzelpreis_cent,0)),0) AS cost_cent,
               COALESCE(waehrung,'EUR') AS currency
        FROM buchungen
        WHERE benutzer_id=? AND menge<0 AND storniert=0 AND quelle NOT IN ('storno', 'inventory-correction')
        GROUP BY produkt,COALESCE(waehrung,'EUR') ORDER BY drinks DESC
        """,
        (user["id"],),
    ).fetchall()
    timeline = conn.execute(
        """
        SELECT date(zeitpunkt) AS day,COALESCE(-SUM(menge),0) AS drinks
        FROM buchungen
        WHERE benutzer_id=? AND menge<0 AND storniert=0 AND quelle NOT IN ('storno', 'inventory-correction')
          AND zeitpunkt>=datetime('now','localtime','-30 days')
        GROUP BY date(zeitpunkt) ORDER BY day
        """,
        (user["id"],),
    ).fetchall()
    conn.close()
    return jsonify(ok=True, totals=dict(totals), products=[dict(row) for row in by_product], timeline=[dict(row) for row in timeline])


@mobile_api_bp.post("/api/mobile/v1/book")
@mobile_auth_required
def mobile_book(user):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="invalid_request"), 400
    if not isinstance(data.get("ean"), str):
        return jsonify(ok=False, error="invalid_request"), 400
    ean = data["ean"].strip()
    if not ean or len(ean) > 128:
        return jsonify(ok=False, error="invalid_request"), 400
    event_id = request.headers.get("Idempotency-Key") or data.get("event_id")
    if event_id is not None and (not isinstance(event_id, str) or not 1 <= len(event_id.strip()) <= 100):
        return jsonify(ok=False, error="invalid_request"), 400
    try:
        day = parse_date(data.get("best_before"))
    except ValueError:
        return jsonify(ok=False, error="invalid_date"), 400
    with closing(get_db()) as conn:
        location = _mobile_location(conn, data.get("location_id", user["location_id"]))
    result = book_barcode(
        ean,
        location_id=location["location_id"],
        scanner_id="",
        best_before=day,
        source="ios-app",
        return_details=True,
        user_id=user["id"],
        user_name=user["name"],
        event_id=f"mobile:{user['id']}:{event_id.strip()}" if event_id else None,
    )
    if result.get("error") == "event_conflict":
        return jsonify(result), 409
    return jsonify(result), 200 if result.get("ok") else 422


@mobile_api_bp.route("/api/mobile/v1/shopping-list", methods=["GET", "POST"])
@mobile_auth_required
def mobile_shopping_list(user):
    if request.method == "POST":
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("title"), str):
            return jsonify(ok=False, error="invalid_request"), 400
        title = data["title"].strip()
        if not title or len(title) > 200:
            return jsonify(ok=False, error="invalid_request"), 400

        raw_quantity = data.get("quantity", 1)
        if type(raw_quantity) is not int and not isinstance(raw_quantity, str):
            return jsonify(ok=False, error="invalid_request"), 400
        try:
            quantity = int(raw_quantity)
        except ValueError:
            return jsonify(ok=False, error="invalid_request"), 400
        if not 1 <= quantity <= 999:
            return jsonify(ok=False, error="invalid_request"), 400

    conn = get_db()
    if request.method == "POST":
        conn.execute(
            "INSERT INTO mobile_einkaufsliste (titel,menge,erstellt_von) VALUES (?,?,?)",
            (title, quantity, user["id"]),
        )
        conn.commit()
    items = conn.execute(
        "SELECT id,titel,menge,erledigt,erstellt_am,aktualisiert_am,received_at "
        "FROM mobile_einkaufsliste ORDER BY erledigt,id DESC"
    ).fetchall()
    conn.close()
    return jsonify(ok=True, items=[dict(row) for row in items])


@mobile_api_bp.post("/api/mobile/v1/shopping-list/receive")
@mobile_auth_required
def mobile_receive(user):
    if user["rolle"] != "admin":
        return jsonify(ok=False, error="forbidden"), 403
    data = request.get_json(silent=True)
    key = request.headers.get("Idempotency-Key", "").strip()
    if not isinstance(data, dict) or not 1 <= len(key) <= 64:
        abort(400)
    with transaction() as conn:
        location = _mobile_location(conn, data.get("location_id", user["location_id"]))
        owner = f"mobile-{user['id']}"
        if not claim(conn, "shopping", owner, f"{owner}:{key}",
                     payload=[location["location_id"], data.get("lines")]):
            return jsonify(ok=True, duplicate=True)
        receive_lines(conn, data.get("lines"), location["location_id"], (user["id"], user["name"]))
    refresh_list()
    return jsonify(ok=True, duplicate=False)


@mobile_api_bp.patch("/api/mobile/v1/shopping-list/<int:item_id>")
@mobile_auth_required
def mobile_shopping_update(user, item_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("completed"), bool):
        return jsonify(ok=False, error="invalid_request"), 400
    completed = int(data["completed"])
    conn = get_db()
    cursor = conn.execute(
        """UPDATE mobile_einkaufsliste SET erledigt=?,aktualisiert_am=CURRENT_TIMESTAMP,
           received_at=CASE WHEN ?=0 THEN NULL ELSE received_at END WHERE id=?""",
        (completed, completed, item_id),
    )
    conn.commit()
    conn.close()
    return (jsonify(ok=True), 200) if cursor.rowcount else (jsonify(ok=False, error="not_found"), 404)


@mobile_api_bp.delete("/api/mobile/v1/shopping-list/<int:item_id>")
@mobile_auth_required
def mobile_shopping_delete(user, item_id):
    conn = get_db()
    cursor = conn.execute("DELETE FROM mobile_einkaufsliste WHERE id=?", (item_id,))
    conn.commit()
    conn.close()
    return (jsonify(ok=True), 200) if cursor.rowcount else (jsonify(ok=False, error="not_found"), 404)


@mobile_api_bp.post("/api/mobile/v1/push-device")
@mobile_auth_required
def mobile_push_device(user):
    data = request.get_json(silent=True)
    flags = ("enabled", "low_stock", "server_offline", "backup_failed", "updates")
    if (not isinstance(data, dict) or not isinstance(data.get("token"), str)
            or any(type(data.get(key, True)) is not bool for key in flags)):
        return jsonify(ok=False, error="invalid_request"), 400
    token = data["token"].strip().lower()
    environment = str(data.get("environment", "development")).strip().lower()
    if (environment not in {"development", "production"} or not token.isascii()
            or not token.isalnum() or len(token) > 512):
        return jsonify(ok=False, error="invalid_request"), 400
    digest = _token_hash(token)
    with transaction() as conn:
        # A concurrent logout must not be undone by a late registration.
        if not conn.execute(
            """SELECT 1 FROM mobile_api_tokens WHERE id=? AND token_hash=?
               AND benutzer_id=? AND widerrufen_am IS NULL""",
            (user["token_id"], _token_hash(request.headers["Authorization"][7:].strip()), user["id"]),
        ).fetchone():
            return jsonify(ok=False, error="unauthorized"), 401
        conn.execute(
            """
            INSERT INTO mobile_push_devices (
                benutzer_id,api_token_id,device_token_hash,device_token,environment,
                benachrichtigungen_aktiv,niedriger_bestand,server_offline,backup_fehler,updates
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(device_token_hash) DO UPDATE SET
                benutzer_id=excluded.benutzer_id,api_token_id=excluded.api_token_id,
                device_token=excluded.device_token,environment=excluded.environment,aktiviert=1,
                benachrichtigungen_aktiv=excluded.benachrichtigungen_aktiv,
                niedriger_bestand=excluded.niedriger_bestand,
                server_offline=excluded.server_offline,
                backup_fehler=excluded.backup_fehler,updates=excluded.updates,
                aktualisiert_am=CURRENT_TIMESTAMP
            """,
            (user["id"], user["token_id"], digest, token, environment, *(int(data.get(k, True)) for k in flags)),
        )
    return jsonify(ok=True)


def _mobile_location(conn, value):
    if value is not None and (type(value) is not int or not 1 <= value < 2**63):
        abort(400)
    try:
        return resolve_location(conn, scanner_id="", location_id=value)
    except ValueError:
        abort(400)


@mobile_api_bp.route("/api/mobile/v1/location", methods=["GET", "PUT"])
@mobile_auth_required
def device_location(user):
    location_id = user["location_id"]
    with closing(get_db()) as conn, conn:
        if request.method == "PUT":
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or "location_id" not in data:
                return jsonify(ok=False, error="invalid_location"), 400
            location_id = data["location_id"]
        location = _mobile_location(conn, location_id)
        if request.method == "PUT":
            conn.execute("UPDATE mobile_api_tokens SET location_id=? WHERE id=?", (location_id, user["token_id"]))
        return jsonify(ok=True, location=location, locations=[dict(r) for r in active_locations(conn)])


@mobile_api_bp.get("/api/mobile/v1/best-before")
@mobile_auth_required
def best_before(user):
    with closing(get_db()) as conn:
        location = _mobile_location(conn, user["location_id"])
        lots = date_rows(conn, location_id=location["location_id"])
        for lot in lots:
            lot["status"] = date_status(lot["best_before"])
        return jsonify(ok=True, location=location, lots=lots)


@mobile_api_bp.route("/konto/geraete", methods=["GET", "POST"])
def devices():
    """Let existing companion clients select a location without an app update."""
    user = current_user()
    if not user:
        abort(403)
    if request.method == "POST":
        with transaction() as conn:
            token_id = positive(request.form.get("device"))
            location = request.form.get("location_id")
            if location:
                location = valid_location(conn, location)
            result = conn.execute("""UPDATE mobile_api_tokens SET location_id=?,device_label=?
                WHERE id=? AND benutzer_id=? AND widerrufen_am IS NULL""",
                (location or None, request.form.get("label","").strip()[:64], token_id, user["id"]))
            if not result.rowcount:
                abort(404)
        return redirect("/konto/geraete")
    with closing(get_db()) as conn:
        devices = conn.execute("""SELECT id,location_id,device_label,erstellt_am,zuletzt_verwendet
            FROM mobile_api_tokens WHERE benutzer_id=? AND widerrufen_am IS NULL
            ORDER BY zuletzt_verwendet DESC,id DESC""", (user["id"],)).fetchall()
        return render_page(template_name="pages/devices.html", devices=devices, locations=active_locations(conn))


@mobile_api_bp.errorhandler(400)
@mobile_api_bp.errorhandler(409)
def invalid_mobile_request(error):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="invalid_request" if error.code == 400 else "conflict"), error.code
    return error
