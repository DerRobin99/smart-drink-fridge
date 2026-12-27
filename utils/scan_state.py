"""Server-owned scan context, temporary input modes and unresolved events.

A ticket represents a consistent server snapshot observed by a scanner. Its
revision is compared only with changes relevant to the specific scan. Device
wall clocks are useful for display, never for deciding whether to apply a scan.
"""

import json
import os
import secrets
import time

from itsdangerous import BadData, URLSafeSerializer


def _serializer():
    return URLSafeSerializer(os.environ["SECRET_KEY"], salt="scanner-context-v1")


def _accounts(conn):
    row = conn.execute("SELECT wert FROM einstellungen WHERE schluessel='benutzerkonten_aktiv'").fetchone()
    return bool(row and row[0].lower() in {"1", "on", "yes", "true"})


def mark_count(conn, location_id, product_id=None):
    scope = f"inventory:{location_id}" if product_id is None else f"count:{location_id}:{product_id}"
    conn.execute("DELETE FROM scan_changes WHERE scope=?", (scope,))
    conn.execute("INSERT INTO scan_changes(scope) VALUES(?)", (scope,))


def mode_for(conn, scanner_id):
    return conn.execute(
        "SELECT * FROM scan_modes WHERE scanner_id=? AND expires_at>?", (scanner_id, int(time.time()))
    ).fetchone()


def scan_context(conn, scanner_id):
    # One SQL statement: a concurrent change must never give an old location
    # or mode a newer revision number.
    row = conn.execute(
        """
        SELECT s.standort_id, m.token, m.mode, i.instance,
               COALESCE((SELECT MAX(revision) FROM scan_changes),0) AS revision,
               (SELECT wert FROM einstellungen WHERE schluessel='benutzerkonten_aktiv') AS accounts
        FROM scanner_geraete s CROSS JOIN scan_instance i
        LEFT JOIN scan_modes m ON m.scanner_id=s.scanner_id AND m.expires_at>?
        WHERE s.scanner_id=? AND s.aktiv=1""",
        (int(time.time()), scanner_id),
    ).fetchone()
    if not row:
        return {}
    ticket = _serializer().dumps(
        [row["instance"], scanner_id, row["standort_id"], row["revision"], row["token"], row["accounts"]]
    )
    return {"ticket": ticket, "mode": row["mode"], "location_id": row["standort_id"]}


def verify_context(conn, scanner_id, location, ean, ticket, offline, mode):
    """Return a rejection reason and the last confirmed location, if known."""
    if not ticket:
        if offline:
            return ("offline_user_unverified" if _accounts(conn) else "context_missing"), None
        return ("mode_changed" if mode else None), location
    try:
        instance, device, original, revision, token, accounts = _serializer().loads(ticket)
    except (BadData, TypeError, ValueError):
        return "context_missing", None
    if device != scanner_id or instance != conn.execute("SELECT instance FROM scan_instance").fetchone()[0]:
        return "context_missing", None
    if token != (mode["token"] if mode else None) or (offline and mode):
        return "mode_changed", original
    if offline and (_accounts(conn) or str(accounts).lower() in {"1", "on", "yes", "true"}):
        return "offline_user_unverified", original
    if original != location:
        return "scanner_moved", original
    if not offline:
        return None, original

    # Compare only the scopes that can change the meaning of this event.
    # An unrelated product or location must not block a valid offline scan.
    scopes = {
        f"pi:{scanner_id.lower()}": "scanner_moved",
        f"ean:{ean}": "barcode_changed",
        "accounts": "offline_user_unverified",
        f"inventory:{location}": "stock_counted",
    }
    barcode = conn.execute("SELECT produkt_id FROM produkt_barcodes WHERE ean=?", (ean,)).fetchone()
    if barcode:
        scopes[f"count:{location}:{barcode[0]}"] = "stock_counted"
    scopes[f"mode:{scanner_id.lower()}"] = "mode_changed"
    placeholders = ",".join("?" for _ in scopes)
    changed = {
        row[0]
        for row in conn.execute(
            f"SELECT scope FROM scan_changes WHERE scope IN ({placeholders}) AND revision>?",
            (*scopes, revision),
        )
    }
    return next((reason for scope, reason in scopes.items() if scope in changed), None), original


def add_review(conn, event_id, scanner_id, ean, reason, scanned_at, location, detail=None):
    if type(scanned_at) is not int or not 0 < scanned_at <= time.time() + 300:
        scanned_at = None
    conn.execute(
        """
        INSERT OR IGNORE INTO scan_reviews(event_id,scanner_id,ean,reason,scanned_at,
            location_id,received_at,detail) VALUES(?,?,?,?,?,?,?,?)""",
        (event_id, scanner_id, ean, reason, scanned_at, location, int(time.time()), detail),
    )


def start_mode(conn, scanner_id, mode, owner, location_id, user_id, payload, expires_at):
    now = int(time.time())
    conn.execute("DELETE FROM scan_modes WHERE expires_at<=?", (now,))
    scanner = conn.execute(
        """SELECT scanner_id FROM scanner_geraete
        WHERE scanner_id=? COLLATE NOCASE AND standort_id=? AND aktiv=1""",
        (scanner_id, location_id),
    ).fetchone()
    if not scanner or expires_at <= now or mode_for(conn, scanner_id):
        return None
    token = secrets.token_urlsafe(24)
    conn.execute(
        """INSERT INTO scan_modes(scanner_id,mode,token,owner,location_id,user_id,expires_at,payload)
        VALUES(?,?,?,?,?,?,?,?)""",
        (scanner[0], mode, token, owner, location_id, user_id, expires_at, json.dumps(payload)),
    )
    return token


def scanner_login(conn, scanner_id):
    return conn.execute(
        """
        SELECT s.user_id,s.expires_at FROM scanner_sessions s JOIN benutzer u ON u.id=s.user_id
        WHERE s.scanner_id=? AND u.aktiv=1 AND s.expires_at>?
        UNION ALL
        SELECT u.id, CAST(e.wert AS INTEGER) FROM scanner_geraete g
        JOIN einstellungen a ON a.schluessel='aktiver_scanner_benutzer'
        JOIN einstellungen e ON e.schluessel='aktiver_scanner_benutzer_bis'
        JOIN benutzer u ON u.id=CAST(a.wert AS INTEGER) AND u.aktiv=1
        WHERE g.scanner_id=? AND g.lokal_erkannt=1 AND CAST(e.wert AS INTEGER)>?
    """,
        (scanner_id, int(time.time()), scanner_id, int(time.time())),
    ).fetchone()


def cart_user_matches(conn, mode):
    payload = json.loads(mode["payload"])
    active = scanner_login(conn, mode["scanner_id"])
    return bool(active and active[0] == mode["user_id"] and active[1] == payload["session_end"])


def end_cart(conn, cart):
    """Only clear the scanner login that was actually used to start this basket."""
    if cart_user_matches(conn, cart):
        expires = json.loads(cart["payload"])["session_end"]
        removed = conn.execute(
            "DELETE FROM scanner_sessions WHERE scanner_id=? AND user_id=? AND expires_at=?",
            (cart["scanner_id"], cart["user_id"], expires),
        )
        if not removed.rowcount:
            conn.execute("""UPDATE einstellungen SET wert='' WHERE schluessel IN
                ('aktiver_scanner_benutzer','aktiver_scanner_benutzer_bis','aktiver_scanner_benutzer_quelle')""")
    conn.execute("DELETE FROM scan_modes WHERE token=?", (cart["token"],))


def mode_scan(conn, mode, ean, location_id):
    """Route a scan into a draft only. A stale input mode must never fall through."""
    barcode = conn.execute(
        """SELECT pb.produkt_id, pb.menge, p.name FROM produkt_barcodes pb
        JOIN produkte p ON p.id=pb.produkt_id WHERE pb.ean=?""",
        (ean,),
    ).fetchone()
    if not barcode:
        return {"ok": False, "error": "unknown_barcode", "ean": ean}
    if mode["location_id"] != location_id or not 1 <= barcode["menge"] <= 1_000_000:
        return {"ok": False, "error": "mode_changed"}
    payload = json.loads(mode["payload"])
    product_id, qty, name = barcode
    if mode["mode"] == "stocktake":
        row = conn.execute(
            "SELECT payload FROM stocktake_drafts WHERE owner=? AND user_id IS ? AND created_at>=?",
            (mode["owner"], mode["user_id"], time.time() - 86400),
        ).fetchone()
        draft = json.loads(row[0]) if row else {}
        item = next((i for i in draft.get("items", []) if i["id"] == product_id), None)
        if not item or draft["id"] != payload["draft"] or draft["status"] != "draft":
            return {"ok": False, "error": "mode_changed"}
        count = item.get("count", 0) + qty
        if count > 1_000_000:
            return {"ok": False, "error": "invalid_quantity"}
        draft["undo"] = [product_id, item.get("count")]
        item["count"] = count
        item.pop("conflict", None)
        draft["last_scan"] = [name, qty, count]
        draft["edit"] = draft.get("edit", 0) + 1
        conn.execute(
            "UPDATE stocktake_drafts SET payload=? WHERE owner=?", (json.dumps(draft), mode["owner"])
        )
    else:
        items = payload["items"]
        count = items.get(str(product_id), 0) + qty
        if mode["mode"] == "cart":
            if not cart_user_matches(conn, mode):
                return {"ok": False, "error": "user_required"}
            row = conn.execute(
                "SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=?",
                (product_id, location_id),
            ).fetchone()
            if not row or count > min(row[0], 100):
                return {"ok": False, "error": "insufficient_stock"}
        elif mode["mode"] == "refill":
            # The scanner can be at either end of the move. Accept shortages so
            # that the picker can compare the actual count to the source stock.
            if location_id not in (payload["source"], payload["target"]):
                return {"ok": False, "error": "mode_changed"}
            if count > 1_000_000:
                return {"ok": False, "error": "invalid_quantity"}
        else:
            return {"ok": False, "error": "mode_changed"}
        items[str(product_id)] = count
        payload["edit"] += 1
        conn.execute("UPDATE scan_modes SET payload=? WHERE token=?", (json.dumps(payload), mode["token"]))
    return {"ok": True, "mode": mode["mode"], "quantity": qty, "count": count, "product": name}
