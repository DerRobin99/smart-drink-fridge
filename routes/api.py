import hashlib
import hmac
import json
import os
import base64
import re
import sqlite3
import time
from contextlib import closing
from functools import wraps
from utils.csrf import csrf_exempt
from datetime import datetime

from flask import Blueprint, jsonify, request

from scanner_booking import book_barcode
from utils.scan_state import add_review, scan_context
from scanner_diagnostics import consume_remote_command, write_remote_diagnostics
from utils.auth import accounts_enabled, capture_rfid_enrollment, hash_rfid, set_scanner_user
from utils.db import get_db
from werkzeug.security import check_password_hash
from version import CURRENT_VERSION

api_bp = Blueprint("api", __name__)


def _pairing_token(scanner_id, pairing_secret_hash):
    digest = hmac.new(
        os.environ["SECRET_KEY"].encode(),
        f"{scanner_id}:{pairing_secret_hash}".encode(),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _pairing_payload():
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or not isinstance(data.get("scanner_id"), str)
            or not isinstance(data.get("pairing_secret"), str) or not isinstance(data.get("name", ""), str)):
        return None
    scanner_id = data["scanner_id"].strip()
    name = data.get("name", scanner_id).strip()[:100]
    secret = data["pairing_secret"].strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", scanner_id) or not name or not 32 <= len(secret) <= 256:
        return None
    return scanner_id, name, secret


def _authenticated_scanner(conn):
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer "):
        return None
    supplied = authorization[7:].strip()
    if not supplied:
        return None
    digest = hashlib.sha256(supplied.encode()).hexdigest()
    return conn.execute(
        """SELECT sg.* FROM scanner_geraete sg
           JOIN standorte s ON s.id=sg.standort_id
           WHERE sg.aktiv=1 AND s.aktiv=1 AND sg.api_token_hash=?""",
        (digest,),
    ).fetchone()


def scanner_required(view):
    """Authenticate once and close the connection on every return or exception."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        with closing(get_db()) as conn:
            scanner = _authenticated_scanner(conn)
            if scanner is None:
                return jsonify(ok=False, error="unauthorized"), 401
            return view(conn, scanner, *args, **kwargs)
    return csrf_exempt(wrapped)


@api_bp.post("/api/scanner/v1/pair")
@csrf_exempt
def scanner_pair():
    payload = _pairing_payload()
    if payload is None:
        return jsonify(ok=False, error="invalid_request"), 400
    scanner_id, name, secret = payload
    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    # Two devices claiming the same name must not both see a free ID.
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT name,secret_hash,status FROM scanner_kopplungsanfragen WHERE scanner_id=? COLLATE NOCASE",
            (scanner_id,),
        ).fetchone()
        if existing:
            if not hmac.compare_digest(existing["secret_hash"], secret_hash):
                return jsonify(ok=False, error="scanner_id_in_use"), 409
            if existing["status"] == "pending" and existing["name"] != name:
                conn.execute("UPDATE scanner_kopplungsanfragen SET name=? WHERE scanner_id=?", (name, scanner_id))
            return jsonify(ok=True, status=existing["status"])
        if conn.execute(
            "SELECT 1 FROM scanner_geraete WHERE scanner_id=? COLLATE NOCASE", (scanner_id,)
        ).fetchone():
            return jsonify(ok=False, error="scanner_id_in_use"), 409
        conn.execute(
            "INSERT INTO scanner_kopplungsanfragen (scanner_id,name,secret_hash) VALUES (?,?,?)",
            (scanner_id, name, secret_hash),
        )
    return jsonify(ok=True, status="pending")


@api_bp.post("/api/scanner/v1/pair/status")
@csrf_exempt
def scanner_pair_status():
    payload = _pairing_payload()
    if payload is None:
        return jsonify(ok=False, error="invalid_request"), 400
    scanner_id, _name, secret = payload
    conn = get_db()
    pairing = conn.execute(
        "SELECT * FROM scanner_kopplungsanfragen WHERE scanner_id=? COLLATE NOCASE",
        (scanner_id,),
    ).fetchone()
    conn.close()
    if pairing is None or not hmac.compare_digest(
        pairing["secret_hash"], hashlib.sha256(secret.encode()).hexdigest()
    ):
        return jsonify(ok=False, error="unauthorized"), 401
    result = {"ok": True, "status": pairing["status"]}
    if pairing["status"] == "approved":
        result["token"] = _pairing_token(pairing["scanner_id"], pairing["secret_hash"])
    return jsonify(result)


@api_bp.route("/api/status")
def api_status():
    return {
        "name": "Smart Drink Fridge",
        "version": CURRENT_VERSION,
        "status": "ok",
    }


@api_bp.route("/api/products")
def api_products():
    conn = get_db()

    rows = conn.execute(
        """
        SELECT
            id,
            name,
            marke,
            verpackungsinfo
        FROM produkte
        ORDER BY name
        """
    ).fetchall()

    conn.close()

    return {
        "products": [
            {
                "id": row["id"],
                "name": row["name"],
                "brand": row["marke"],
                "packaging": row["verpackungsinfo"],
            }
            for row in rows
        ]
    }


@api_bp.route("/api/stock")
def api_stock():
    conn = get_db()

    rows = conn.execute(
        """
        SELECT
            id,
            bestand
        FROM produkte
        ORDER BY id
        """
    ).fetchall()

    conn.close()

    return {
        "stock": [
            {
                "product_id": row["id"],
                "stock": row["bestand"],
            }
            for row in rows
        ]
    }


@api_bp.post("/api/scanner/v1/book")
@scanner_required
def scanner_api_book(conn, scanner):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="invalid_request"), 400
    if any(not isinstance(data.get(key), str) for key in ("event_id", "scanner_id", "ean")):
        return jsonify(ok=False, error="invalid_request"), 400
    event_id = data["event_id"].strip()
    scanner_id = data["scanner_id"].strip()
    ean = data["ean"].strip()
    ticket = data.get("ticket")
    if (ticket is not None and (not isinstance(ticket, str) or len(ticket) > 1024)) or (
        "offline" in data and type(data["offline"]) is not bool
    ):
        return jsonify(ok=False, error="invalid_request"), 400
    expected_session = data.get("expected_session")
    if expected_session is not None and (
        not isinstance(expected_session, list) or len(expected_session) != 2
        or any(type(value) is not int for value in expected_session)
    ):
        return jsonify(ok=False, error="invalid_request"), 400
    if (
        not event_id
        or len(event_id) > 100
        or scanner_id.casefold() != scanner["scanner_id"].casefold()
        or not ean or len(ean) > 128
    ):
        return jsonify(ok=False, error="invalid_request"), 400
    try:
        result = book_barcode(
            ean, scanner_id=scanner["scanner_id"], location_id=scanner["standort_id"],
            source="scanner-api", return_details=True, event_id=event_id,
            offline=data.get("offline") is True, ticket=ticket, scanned_at=data.get("scanned_at"),
            expected_session=tuple(expected_session) if expected_session else None,
        )
    except sqlite3.Error:
        return jsonify(ok=False, error="booking_unavailable"), 503
    return jsonify(result), 200 if result.get("ok") else 422


@api_bp.get("/api/scanner/v1/config")
@scanner_required
def scanner_api_config(conn, scanner):
    location = conn.execute(
        "SELECT name FROM standorte WHERE id=?", (scanner["standort_id"],)
    ).fetchone()
    conn.execute(
        "UPDATE scanner_geraete SET letzter_kontakt=? WHERE id=?",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), scanner["id"]),
    )
    conn.commit()
    return jsonify(
        ok=True,
        scanner_id=scanner["scanner_id"],
        name=scanner["name"],
        location=location["name"], context=scan_context(conn, scanner["scanner_id"]),
    )


@api_bp.post("/api/scanner/v1/diagnostics")
@scanner_required
def scanner_api_diagnostics(conn, scanner):
    raw_status = request.form.get("status", "{}")
    if len(raw_status) > 50_000:
        return jsonify(ok=False, error="invalid_status"), 400
    try:
        status = json.loads(raw_status)
    except (TypeError, ValueError):
        return jsonify(ok=False, error="invalid_status"), 400
    if not isinstance(status, dict):
        return jsonify(ok=False, error="invalid_status"), 400
    for field in ("last_success_at", "last_error_at", "last_scan_at", "updated_at"):
        value = status.get(field)
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= time.time() + 300):
            return jsonify(ok=False, error="invalid_status"), 400
    barcodes = status.get("detected_barcodes", [])
    if not isinstance(barcodes, list) or len(barcodes) > 100 or any(
        not isinstance(barcode, str) or len(barcode) > 128 for barcode in barcodes
    ):
        return jsonify(ok=False, error="invalid_status"), 400
    upload = request.files.get("frame")
    frame = upload.read(2_000_001) if upload else None
    if frame and (len(frame) > 2_000_000 or not frame.startswith(b"\xff\xd8")):
        return jsonify(ok=False, error="invalid_frame"), 400
    write_remote_diagnostics(scanner["scanner_id"], status, frame=frame)
    conn.execute(
        "UPDATE scanner_geraete SET letzter_kontakt=? WHERE id=?",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), scanner["id"]),
    )
    conn.commit()
    return jsonify(ok=True, context=scan_context(conn, scanner["scanner_id"]))


@api_bp.post("/api/scanner/v1/review")
@scanner_required
def scanner_review(conn, scanner):
    """Import a legacy edge rejection without replaying the old booking."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="invalid_request"), 400
    event_id = data.get("event_id")
    ean = data.get("ean")
    if not (isinstance(event_id, str) and 1 <= len(event_id) <= 100 and isinstance(ean, str)
            and 1 <= len(ean) <= 128 and str(data.get("scanner_id")).casefold() == scanner["scanner_id"].casefold()):
        return jsonify(ok=False, error="invalid_request"), 400
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT scanner_id,result_json FROM scanner_events WHERE event_id=?",
                           (event_id,)).fetchone()
        if row and row["scanner_id"] != scanner["scanner_id"]:
            return jsonify(ok=False, error="invalid_request"), 400
        previous = json.loads(row["result_json"]) if row else {}
        if not previous.get("ok"):
            reason = previous.get("error", "legacy_review")
            add_review(conn, event_id, scanner["scanner_id"], ean, reason, data.get("scanned_at"), None)
            if not row:
                conn.execute("INSERT INTO scanner_events(event_id,scanner_id,result_json) VALUES(?,?,?)",
                             (event_id, scanner["scanner_id"], json.dumps(
                                 {"ok": False, "error": reason, "review_recorded": True})))
    return jsonify(ok=True)


@api_bp.get("/api/scanner/v1/commands")
@scanner_required
def scanner_api_commands(conn, scanner):
    return jsonify(ok=True, command=consume_remote_command(scanner["scanner_id"]))


@api_bp.post("/api/scanner/v1/nfc")
@scanner_required
def scanner_api_nfc(conn, scanner):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="invalid_request"), 400
    uid = data.get("uid")
    if not isinstance(uid, str):
        return jsonify(ok=False, error="invalid_uid"), 400
    try:
        if capture_rfid_enrollment(uid):
            return jsonify(ok=True, status="enrolled")
        if not accounts_enabled():
            return jsonify(ok=False, status="accounts_disabled"), 409
        digest = hash_rfid(uid)
    except ValueError:
        return jsonify(ok=False, error="invalid_uid"), 400
    user = conn.execute(
        "SELECT id,name FROM benutzer WHERE rfid_hash=? AND aktiv=1", (digest,)
    ).fetchone()
    if user is None:
        return jsonify(ok=False, status="unknown_card"), 404
    if not set_scanner_user(user["id"], duration_seconds=120, scanner_id=scanner["scanner_id"]):
        return jsonify(ok=False, status="accounts_disabled"), 409
    return jsonify(ok=True, status="activated", user={"id": user["id"], "name": user["name"]})


def _display_state(conn, scanner_id, location_id=None, *, input_only=False):
    if location_id is None:
        from location_inventory import resolve_location
        location_id = resolve_location(conn, scanner_id=scanner_id)["location_id"]
    keys = (
        "benutzerkonten_aktiv", "scanner_benutzer_erforderlich",
        "display_show_user", "display_show_booking", "display_show_inventory",
        "display_rotate_seconds",
    )
    placeholders = ",".join("?" for _ in keys)
    settings = {
        row["schluessel"]: row["wert"]
        for row in conn.execute(
            f"SELECT schluessel,wert FROM einstellungen WHERE schluessel IN ({placeholders})", keys
        ).fetchall()
    }
    enabled = lambda value: str(value or "").lower() in {"1", "true", "yes", "on"}
    accounts = enabled(settings.get("benutzerkonten_aktiv"))
    user = None
    active = conn.execute(
        "SELECT user_id, expires_at FROM scanner_sessions WHERE scanner_id=?", (scanner_id,)
    ).fetchone()
    active_id, active_until = tuple(active) if active else (0, 0)
    if accounts and active_id and active_until > int(time.time()):
        user = conn.execute("SELECT id,name FROM benutzer WHERE id=? AND aktiv=1", (active_id,)).fetchone()
    identity = {
        "accounts_enabled": accounts,
        "user_required": accounts and enabled(settings.get("scanner_benutzer_erforderlich")),
        "user": dict(user) if user else None,
        "user_expires_at": active_until if user else None,
    }
    if input_only:
        return identity
    users = conn.execute(
        "SELECT id,name FROM benutzer WHERE aktiv=1 ORDER BY name COLLATE NOCASE"
    ).fetchall() if accounts else []
    booking = conn.execute(
        """SELECT id,produkt,aktion,zeitpunkt,menge,bestand_nachher,benutzer_name
           FROM buchungen WHERE quelle IN ('scanner','scanner-api') AND storniert=0
             AND scanner_id=? COLLATE NOCASE AND standort_id=?
           ORDER BY id DESC LIMIT 1""", (scanner_id, location_id)
    ).fetchone()
    inventory = conn.execute(
        """SELECT COUNT(*) AS products,COALESCE(SUM(s.bestand),0) AS units,
           COALESCE(SUM(CASE WHEN COALESCE(s.bestand,0)<=COALESCE(s.mindestbestand,p.mindestbestand)
               THEN 1 ELSE 0 END),0) AS low
           FROM produkte p LEFT JOIN standort_bestaende s
             ON s.produkt_id=p.id AND s.standort_id=?""", (location_id,)
    ).fetchone()
    try:
        rotate = min(120, max(3, int(settings.get("display_rotate_seconds", "10"))))
    except (TypeError, ValueError):
        rotate = 10
    return {
        **identity,
        "users": [dict(row) for row in users],
        "booking": dict(booking) if booking else None,
        "inventory": dict(inventory),
        "show_user": enabled(settings.get("display_show_user", "1")),
        "show_booking": enabled(settings.get("display_show_booking", "1")),
        "show_inventory": enabled(settings.get("display_show_inventory", "0")),
        "rotate_seconds": rotate,
    }


@api_bp.get("/api/scanner/v1/display")
@scanner_required
def scanner_api_display(conn, scanner):
    conn.execute("BEGIN")
    result = _display_state(conn, scanner["scanner_id"], scanner["standort_id"],
                            input_only=request.args.get("input") == "1")
    result["context"] = scan_context(conn, scanner["scanner_id"])
    result["scan_mode"] = result["context"].get("mode")
    return jsonify(result)


@api_bp.post("/api/scanner/v1/display/login")
@scanner_required
def scanner_api_display_login(conn, scanner):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="invalid_request"), 400
    if not accounts_enabled():
        return jsonify(ok=False, error="accounts_disabled"), 409
    try:
        if type(data.get("user_id")) not in (str, int):
            raise ValueError
        user_id = int(data.get("user_id"))
        if not 0 < user_id < 2**63:
            raise ValueError
        duration = min(600, max(30, int(data.get("duration_seconds", 120))))
    except (TypeError, ValueError, OverflowError):
        return jsonify(ok=False, error="invalid_request"), 400
    pin = data.get("pin", "")
    if not isinstance(pin, str):
        return jsonify(ok=False, error="invalid_request"), 400
    user = conn.execute(
        "SELECT id,password_hash FROM benutzer WHERE id=? AND aktiv=1", (user_id,)
    ).fetchone()
    if user is None or len(pin) < 4 or not check_password_hash(user["password_hash"], pin):
        return jsonify(ok=False, error="invalid_credentials"), 401
    if not set_scanner_user(user_id, duration_seconds=duration, scanner_id=scanner["scanner_id"]):
        return jsonify(ok=False, error="accounts_disabled"), 409
    return jsonify(ok=True)
