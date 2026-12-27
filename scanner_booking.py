"""Barcode booking logic shared by the camera scanner and tests."""

import hashlib
import json
import logging
import os
import queue
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime
from time import sleep

from database import get_db_connection
from location_inventory import adjust_location_stock, location_stock, resolve_location
from scanner_client import remote_book_barcode, remote_enabled
from scanner_diagnostics import scan_feedback
from utils.apns import send_mobile_push
from utils.notifications import send_pushover
from utils.scan_state import add_review, mode_for, mode_scan, verify_context
from utils.stock_dates import save_booking_dates

_notifications = queue.Queue(maxsize=64)
_notification_worker = None
_notification_lock = threading.Lock()


def _deliver_notifications():
    while True:
        notify = _notifications.get()
        try:
            notify()
        except Exception:
            logging.getLogger(__name__).exception("Scanner notification failed")
        finally:
            _notifications.task_done()


def _schedule_notification(notify):
    global _notification_worker
    with _notification_lock:
        if _notification_worker is None:
            _notification_worker = threading.Thread(target=_deliver_notifications, daemon=True)
            _notification_worker.start()
    try:
        _notifications.put_nowait(notify)
    except queue.Full:
        logging.getLogger(__name__).warning("Scanner notification queue full")

def _beep(buzzer, count=1, duration=0.15):
    if buzzer is None:
        return
    for _ in range(count):
        buzzer.on()
        sleep(duration)
        buzzer.off()
        if count > 1:
            sleep(0.08)


def _return(details, return_details):
    return details if return_details else bool(details.get("ok"))


def _feedback(details, buzzer):
    scan_feedback(details)
    try:
        if details.get("queued"):
            _beep(buzzer, count=2, duration=0.15)
        elif details.get("ok"):
            _beep(buzzer)
        else:
            _beep(buzzer, count=3, duration=0.08)
    except Exception:
        # A booking can already be committed or stored in the retry queue.
        logging.getLogger(__name__).exception("Scanner buzzer unavailable")


def book_barcode(
    ean,
    buzzer=None,
    scanner_id=None,
    location_id=None,
    source="scanner",
    return_details=False,
    user_id=None,
    user_name=None,
    event_id=None,
    offline=False,
    expected_session=None,
    ticket=None,
    scanned_at=None,
    best_before=None,
    local_mode_token=None,
):
    if source == "scanner" and remote_enabled() and scanner_id is None and location_id is None:
        details = remote_book_barcode(ean, expected_session, ticket=ticket)
        _feedback(details, buzzer)
        return _return(details, return_details)

    event_owner = scanner_id or f"mobile-user:{user_id}"
    with closing(get_db_connection()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if event_id:
            # A retransmission may arrive offline after a lost response. Match
            # the original input, independent of transport or later Pi moves.
            submitted = ([ean, location_id, best_before] if source == "ios-app" else
                         [ean, list(expected_session) if expected_session is not None else None])
            cached = conn.execute(
                "SELECT scanner_id, result_json FROM scanner_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if cached:
                details = json.loads(cached["result_json"])
                previous = details.pop("_input", None)
                if cached["scanner_id"].casefold() != event_owner.casefold() or details.get("processing"):
                    details = {"ok": False, "error": "event_needs_review"}
                elif (previous is not None and previous != submitted) or details.get("ean", ean) != ean:
                    if source == "ios-app":
                        details = {"ok": False, "error": "event_conflict"}
                    else:
                        # The original event may itself already be in review.
                        # Never auto-book a collision or erase its first result.
                        key = hashlib.sha256(json.dumps(submitted).encode()).hexdigest()[:16]
                        add_review(conn, f"{event_id}:{key}", event_owner, ean, "event_needs_review",
                                   scanned_at, None, "workflow_conflict")
                        conn.commit()
                        details = {"ok": False, "error": "event_needs_review", "review_recorded": True}
                return _return(details, return_details)
        mode = reason = None
        original = location_id
        device = scanner_id or os.environ.get("SCANNER_ID", "local-scanner").strip()
        if source in {"scanner", "scanner-api"}:
            mode = mode_for(conn, device)
            if source == "scanner-api":
                # Recheck the assignment under the write lock.
                row = conn.execute("""SELECT s.standort_id FROM scanner_geraete s
                    JOIN standorte l ON l.id=s.standort_id
                    WHERE s.scanner_id=? AND s.aktiv=1 AND l.aktiv=1""", (scanner_id,)).fetchone()
                if not row or row[0] != location_id:
                    reason = "scanner_moved"
                else:
                    reason, original = verify_context(conn, device, location_id, ean, ticket, offline, mode)
            elif local_mode_token is not None and local_mode_token != (mode["token"] if mode else ""):
                reason = "mode_changed"
            else:
                # A known but disabled local scanner must not fall through
                # to the default location. Undiscovered devices still work.
                assigned = conn.execute("""SELECT g.standort_id,g.aktiv,l.aktiv FROM scanner_geraete g
                    LEFT JOIN standorte l ON l.id=g.standort_id
                    WHERE g.scanner_id=? COLLATE NOCASE""", (device,)).fetchone()
                if assigned:
                    original = assigned[0]
                    if not assigned[1] or not assigned[2]:
                        reason = "scanner_moved"
                    elif location_id is None:
                        location_id = assigned[0]
        notify = None
        if reason:
            details = {"ok": False, "error": reason}
        elif mode:
            details = mode_scan(conn, mode, ean, location_id)
        else:
            details, notify = _book(conn, ean, scanner_id, location_id, source, user_id, user_name,
                                    offline, expected_session, best_before)
        if source in {"scanner", "scanner-api"} and not details.get("ok") and (
                offline or reason or details["error"] == "unknown_barcode"):
            add_review(conn, event_id or str(uuid.uuid4()), device, ean, details["error"],
                       scanned_at, original, mode["mode"] if mode else None)
            details["review_recorded"] = True
        if event_id:
            conn.execute(
                "INSERT INTO scanner_events (event_id, scanner_id, result_json) VALUES (?, ?, ?)",
                (event_id, event_owner, json.dumps({**details, "_input": submitted})),
            )
            conn.execute(
                "UPDATE scanner_geraete SET letzter_kontakt=CURRENT_TIMESTAMP WHERE scanner_id=?",
                (scanner_id,),
            )
        conn.commit()
    if notify and event_id:
        _schedule_notification(notify)
    elif notify:
        try:
            notify()
        except Exception:
            logging.getLogger(__name__).exception("Scanner notification failed")
    if source == "scanner":
        _feedback(details, buzzer)
    return _return(details, return_details)


def _book(conn, ean, scanner_id, location_id, source, user_id, user_name, offline, expected_session, best_before):
    barcode = conn.execute(
        """
        SELECT pb.menge AS scan_menge, pb.aktion AS scan_aktion,
               p.id AS produkt_id, p.name, p.bestand, p.mindestbestand, p.sollbestand,
               p.preis_cent, p.waehrung
        FROM produkt_barcodes pb
        JOIN produkte p ON p.id = pb.produkt_id
        WHERE pb.ean = ?
        """,
        (ean,),
    ).fetchone()

    if barcode is None:
        print(f"UNBEKANNT: EAN {ean}")
        return {"ok": False, "error": "unknown_barcode", "ean": ean}, lambda: send_pushover(
            "unknown_barcode", "Unbekannter Barcode", f"Der Barcode {ean} ist keinem Produkt zugeordnet."
        )

    device = scanner_id
    if source == "scanner" and not device:
        device = os.environ.get("SCANNER_ID", "local-scanner").strip()
    location = resolve_location(conn, scanner_id=device, location_id=location_id)
    stock = location_stock(conn, barcode, location["location_id"])
    current_stock = stock["bestand"]

    quantity = barcode["scan_menge"]
    action = barcode["scan_aktion"]
    if type(quantity) is not int or not 1 <= quantity <= 1_000_000:
        return {"ok": False, "error": "invalid_quantity"}, None
    if best_before and action != "einlagern":
        return {"ok": False, "error": "invalid_action"}, None
    if action == "entnehmen":
        if current_stock < quantity:
            print(f"NICHT GENUG BESTAND: {barcode['name']} | Bestand: {current_stock} | Barcode-Menge: {quantity}")
            return {"ok": False, "error": "insufficient_stock", "stock": current_stock}, None
        change, booking_action = -quantity, "Ausgebucht"
    elif action == "einlagern":
        change, booking_action = quantity, "Eingelagert"
    else:
        print(f"UNBEKANNTE AKTION: {action}")
        return {"ok": False, "error": "invalid_action"}, None

    accounts_row = conn.execute(
        "SELECT wert FROM einstellungen WHERE schluessel = 'benutzerkonten_aktiv'"
    ).fetchone()
    accounts_enabled = bool(accounts_row and accounts_row["wert"].lower() in ("1", "true", "yes", "on"))
    if not accounts_enabled and (expected_session is not None or source == "ios-app"):
        return {"ok": False, "error": "user_required"}, None
    if accounts_enabled:
        if offline:
            return {"ok": False, "error": "offline_user_unverified"}, None
        if user_id is None:
            if scanner_id:
                active_user = conn.execute(
                    """SELECT u.id, u.name, s.expires_at FROM scanner_sessions s
                       JOIN benutzer u ON u.id=s.user_id
                       WHERE s.scanner_id=? AND u.aktiv=1""", (scanner_id,)
                ).fetchone()
            else:
                active_user = conn.execute(
                    """
                    SELECT u.id, u.name, CAST(expiry.wert AS INTEGER) AS expires_at
                    FROM einstellungen selected
                    JOIN einstellungen expiry ON expiry.schluessel = 'aktiver_scanner_benutzer_bis'
                    JOIN benutzer u ON u.id = CAST(selected.wert AS INTEGER)
                    WHERE selected.schluessel = 'aktiver_scanner_benutzer' AND u.aktiv = 1
                    """
                ).fetchone()
            if active_user and active_user["expires_at"] <= int(time.time()):
                active_user = None
            observed = (active_user["id"], active_user["expires_at"]) if active_user else (0, 0)
            if expected_session is not None and observed != expected_session:
                return {"ok": False, "error": "user_required"}, None
            if active_user:
                user_id, user_name = active_user["id"], active_user["name"]
        required = conn.execute(
            "SELECT wert FROM einstellungen WHERE schluessel = 'scanner_benutzer_erforderlich'"
        ).fetchone()
        if required and required["wert"].lower() in ("1", "true", "yes", "on") and user_id is None:
            print("SCAN BLOCKIERT: Zuerst per PIN/Passwort oder NFC einen Benutzer auswählen.", flush=True)
            return {"ok": False, "error": "user_required"}, lambda: send_pushover(
                "scan_blocked", "Getränkescan blockiert", "Ein Getränkescan wurde ohne angemeldeten Benutzer blockiert."
            )

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stock_change = adjust_location_stock(
        conn,
        barcode["produkt_id"],
        change,
        location_id=location["location_id"],
        scanner_id=location.get("scanner_id") or "",
        best_before=best_before,
    )
    new_stock = stock_change["after"]
    total_stock = stock_change["total"]
    booking = conn.execute(
        """
        INSERT INTO buchungen (
            ean, produkt, aktion, zeitpunkt, menge, bestand_vorher,
            bestand_nachher, quelle, einzelpreis_cent, waehrung,
            benutzer_id, benutzer_name, scanner_id, standort_id, standort_name, produkt_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (ean, barcode["name"], booking_action, timestamp, change, current_stock, new_stock,
         source, barcode["preis_cent"], barcode["waehrung"], user_id, user_name,
         location.get("scanner_id"), location["location_id"], location["location_name"], barcode["produkt_id"]),
    )
    save_booking_dates(conn, booking.lastrowid, stock_change["dates"])
    if accounts_enabled and action == "entnehmen" and source in {"scanner", "scanner-api"}:
        if scanner_id:
            conn.execute("DELETE FROM scanner_sessions WHERE scanner_id=?", (scanner_id,))
        else:
            conn.execute("UPDATE einstellungen SET wert = '' WHERE schluessel IN ('aktiver_scanner_benutzer', 'aktiver_scanner_benutzer_bis')")
    return {
        "ok": True,
        "ean": ean,
        "product": barcode["name"],
        "change": change,
        "location_id": location["location_id"],
        "location": location["location_name"],
        "location_stock": new_stock,
        "stock": new_stock,
        "total_stock": total_stock,
    }, lambda: _notify_booking(barcode, quantity, action, new_stock, stock, current_stock)


def _notify_booking(barcode, quantity, action, new_stock, stock, current_stock):
    try:
        from routes.home_assistant import sync_home_assistant_shopping_list_data

        sync_home_assistant_shopping_list_data()
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Home Assistant sync after barcode booking failed: %s",
            exc,
        )

    if action == "entnehmen":
        send_pushover("removed", "Getränk entnommen", f"{barcode['name']}: {quantity} entnommen, Bestand {new_stock}.")
        if new_stock == 0:
            send_pushover("out_of_stock", "Getränk leer", f"{barcode['name']} ist jetzt leer.")
        elif stock["mindestbestand"] > 0 and current_stock > stock["mindestbestand"] >= new_stock:
            send_pushover("low_stock", "Niedriger Bestand", f"{barcode['name']}: nur noch {new_stock} vorhanden.")
            send_mobile_push(
                "low_stock",
                "Low stock",
                f"{barcode['name']}: only {new_stock} remaining.",
            )
    else:
        send_pushover("restocked", "Getränk eingelagert", f"{barcode['name']}: {quantity} eingelagert, Bestand {new_stock}.")
