import os
from contextlib import closing

from flask import Blueprint, abort, flash, redirect, request

from database import get_setting
from location_inventory import (
    adjust_location_stock,
    location_stock,
    record_movement,
    resolve_location,
)
from translation import translate
from utils.auth import booking_user, settings_admin_required
from utils.db import get_db
from utils.money import (
    normalize_currency,
    parse_optional_price_cents,
    weighted_average_cents,
)
from utils.operations import (
    claim,
    correction_detail,
    positive,
    refresh_list,
    web_location,
)
from utils.redirects import safe_redirect
from utils.scan_state import mark_count
from utils.stock_dates import add_dates, parse_date

inventory_bp = Blueprint("inventory", __name__)


def _message(key):
    return translate(key, request.cookies.get("lang", ""))


def _booking_redirect(product_id):
    return safe_redirect(
        request.form.get("next") or request.referrer,
        fallback=f"/produkt/{product_id}",
    )


@inventory_bp.route("/bestand/<int:produkt_id>/<aktion>", methods=["POST"])
def bestand_aendern(produkt_id, aktion):
    changes = {"plus": 1, "minus": -1}
    if aktion not in changes:
        return _booking_redirect(produkt_id)
    return _record_stock_change(produkt_id, delta=changes[aktion])


@inventory_bp.route("/bestand/<int:produkt_id>/einlagern", methods=["POST"])
def menge_einlagern(produkt_id):
    try:
        quantity = int(request.form.get("menge", "0"))
        best_before = parse_date(request.form.get("best_before"))
    except ValueError:
        return _message("workflow_invalid"), 400
    try:
        price = parse_optional_price_cents(request.form.get("preis"))
        currency = normalize_currency(request.form.get("waehrung"), get_setting("default_currency", "EUR"))
    except ValueError:
        return _message("error_invalid_price_or_currency"), 400
    if not 0 < quantity <= 1_000_000:
        return _message("error_invalid_quantity"), 400
    return _record_stock_change(
        produkt_id, delta=quantity, price=price, currency=currency, best_before=best_before
    )


@inventory_bp.post("/bestand/<int:produkt_id>/korrigieren")
@settings_admin_required
def correct_stock(produkt_id):
    try:
        target = int(request.form.get("count", ""))
        location_id = positive(request.form.get("location_id"))
    except ValueError:
        return _message("error_invalid_quantity"), 400
    if not 0 <= target <= 1_000_000:
        return _message("error_invalid_quantity"), 400
    return _record_stock_change(produkt_id, target=target, location_id=location_id)


def _record_stock_change(
    product_id, *, delta=None, target=None, location_id=None, price=None, currency=None, best_before=None
):
    user = booking_user()
    positive(product_id)
    with closing(get_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if "request_id" in request.form and not claim(conn, "inventory"):
            return _booking_redirect(product_id)
        product = conn.execute(
            "SELECT id AS produkt_id, produkte.* FROM produkte WHERE id=?", (product_id,)
        ).fetchone()
        if product is None:
            if target is None:
                return redirect("/")
            return _message("error_product_not_found"), 404
        try:
            location = (
                web_location(conn, check_form=True)
                if location_id is None
                else resolve_location(conn, scanner_id="", location_id=location_id)
            )
        except ValueError:
            return _message("error_invalid_action"), 400
        location_id = location["location_id"]
        if target is not None:
            old_stock = location_stock(conn, product, location_id)["bestand"]
            expected = request.form.get(f"expected_{location_id}")
            if expected is not None and positive(expected, minimum=0) != old_stock:
                abort(409)
            delta = target - old_stock
            if not delta:
                mark_count(conn, location_id, product_id)
                conn.commit()
                return _booking_redirect(product_id)

        if price is not None:
            if product["bestand"] > 0 and currency != product["waehrung"]:
                return _message("error_currency_change_with_stock"), 400
            average = weighted_average_cents(product["bestand"], product["preis_cent"], delta, price)
            conn.execute(
                "UPDATE produkte SET preis_cent=?, waehrung=? WHERE id=?", (average, currency, product_id)
            )
            product = dict(product, waehrung=currency)
        try:
            stock = adjust_location_stock(
                conn, product_id, delta, location_id=location_id, scanner_id="", best_before=best_before
            )
        except ValueError:
            if target is None:
                flash(_message("not_enough_stock"), "inventory_error")
                return _booking_redirect(product_id)
            return _message("not_enough_stock"), 409
        action = (
            "Bestandskorrektur"
            if target is not None
            else ("Eingelagert" if delta > 0 else "Manuell entnommen")
        )
        source = "inventory-correction" if target is not None else "web"
        booking = record_movement(conn, product, stock, action, source, user, price=price)
        if target is not None and delta < 0:
            correction_detail(conn, booking, delta, request.form.get("reason"), request.form.get("note", ""))
        conn.commit()
    refresh_list()
    return _booking_redirect(product_id)


@inventory_bp.route("/buchung/<int:buchung_id>/stornieren", methods=["POST"])
def buchung_stornieren(buchung_id):
    password = os.environ.get("STORNO_PASSWORT", "")
    if not password or request.form.get("passwort", "") != password:
        return _message("error_wrong_password"), 403

    with closing(get_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        booking = conn.execute("SELECT * FROM buchungen WHERE id=?", (positive(buchung_id),)).fetchone()
        if not booking:
            return _message("error_booking_not_found"), 404
        if booking["quelle"] not in {"scanner", "scanner-api"}:
            return _message("error_only_scanner_bookings_undo"), 400
        product_id, location = booking["produkt_id"], booking["standort_id"]
        if product_id is None or location is None:
            return _message("error_booking_not_found"), 409
        product = conn.execute("SELECT id,name FROM produkte WHERE id=?", (product_id,)).fetchone()
        if not product:
            return _message("error_barcode_product_not_found"), 404
        if booking["storniert"]:
            return redirect(f"/produkt/{product_id}")

        # A scanner receipt was undated. Never remove an unrelated dated lot
        # on reversal. A withdrawal restores the exact dates originally taken.
        delta = -booking["menge"] if booking["menge"] is not None else 1
        try:
            change = adjust_location_stock(
                conn,
                product_id,
                delta,
                location,
                booking["scanner_id"] or "",
                selected_date="" if delta < 0 else None,
            )
        except ValueError:
            return _message("error_undo_negative_stock"), 400
        if delta > 0:
            change["dates"] = dict(
                conn.execute(
                    "SELECT best_before,quantity FROM booking_dates WHERE booking_id=?", (buchung_id,)
                )
            )
            add_dates(conn, product_id, location, change["dates"])
        conn.execute("UPDATE buchungen SET storniert=1 WHERE id=?", (buchung_id,))
        original = dict(product, preis_cent=booking["einzelpreis_cent"], waehrung=booking["waehrung"])
        record_movement(
            conn,
            original,
            change,
            "Scanner-Buchung storniert",
            "storno",
            (booking["benutzer_id"], booking["benutzer_name"]),
            ean=booking["ean"],
        )
        conn.commit()
    refresh_list()
    return redirect(f"/produkt/{product_id}")
