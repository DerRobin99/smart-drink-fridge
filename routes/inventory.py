import os
from contextlib import closing
from datetime import datetime

from flask import Blueprint, current_app, flash, redirect, request

from utils.db import get_db
from utils.auth import booking_user, settings_admin_required
from utils.money import (
    normalize_currency,
    parse_optional_price_cents,
    weighted_average_cents,
)
from routes.home_assistant import sync_home_assistant_shopping_list_data
from translation import translate
from database import get_setting
from location_inventory import adjust_location_stock, location_stock, resolve_location
from utils.redirects import safe_redirect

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
        price = parse_optional_price_cents(request.form.get("preis"))
        currency = normalize_currency(request.form.get("waehrung"), get_setting("default_currency", "EUR"))
    except ValueError:
        return _message("error_invalid_price_or_currency"), 400
    if not 0 < quantity <= 1_000_000:
        return _message("error_invalid_quantity"), 400
    return _record_stock_change(produkt_id, delta=quantity, price=price, currency=currency)


@inventory_bp.post("/bestand/<int:produkt_id>/korrigieren")
@settings_admin_required
def correct_stock(produkt_id):
    try:
        target = int(request.form.get("count", ""))
        location_id = int(request.form.get("location_id", ""))
    except ValueError:
        return _message("error_invalid_quantity"), 400
    if not 0 <= target <= 1_000_000:
        return _message("error_invalid_quantity"), 400
    return _record_stock_change(produkt_id, target=target, location_id=location_id)


def _record_stock_change(product_id, *, delta=None, target=None, location_id=None, price=None, currency=None):
    user_id, user_name = booking_user()
    with closing(get_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        product = conn.execute("SELECT id AS produkt_id, * FROM produkte WHERE id=?", (product_id,)).fetchone()
        if product is None:
            if target is None:
                return redirect("/")
            return _message("error_product_not_found"), 404
        try:
            location = resolve_location(conn, scanner_id="", location_id=location_id)
        except ValueError:
            return _message("error_invalid_action"), 400
        location_id = location["location_id"]
        old_stock = location_stock(conn, product, location_id)["bestand"]
        if target is not None:
            delta = target - old_stock
        if not delta:
            return _booking_redirect(product_id)

        current_price, current_currency = product["preis_cent"], product["waehrung"]
        if price is not None:
            if product["bestand"] > 0 and currency != current_currency:
                return _message("error_currency_change_with_stock"), 400
            current_price = weighted_average_cents(product["bestand"], current_price, delta, price)
            current_currency = currency
        try:
            stock = adjust_location_stock(conn, product_id, delta, location_id=location_id)
        except ValueError:
            if target is None:
                flash(_message("not_enough_stock"), "inventory_error")
                return _booking_redirect(product_id)
            return _message("not_enough_stock"), 409
        conn.execute("UPDATE produkte SET preis_cent=?, waehrung=? WHERE id=?", (current_price, current_currency, product_id))
        barcode = conn.execute(
            "SELECT ean FROM produkt_barcodes WHERE produkt_id=? ORDER BY ean LIMIT 1", (product_id,)
        ).fetchone()
        action = "Bestandskorrektur" if target is not None else ("Eingelagert" if delta > 0 else "Manuell entnommen")
        conn.execute(
            """
            INSERT INTO buchungen (
                ean, produkt, aktion, zeitpunkt, menge, bestand_vorher, bestand_nachher,
                quelle, einzelpreis_cent, waehrung, benutzer_id, benutzer_name, produkt_id, standort_id, standort_name
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (barcode["ean"] if barcode else f"produkt:{product_id}", product["name"], action,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"), delta, stock["before"], stock["after"],
             "inventory-correction" if target is not None else "web", price if price is not None else current_price,
             current_currency, user_id, user_name, product_id, location_id, location["location_name"]),
        )
        conn.commit()
    try:
        sync_home_assistant_shopping_list_data()
    except Exception as exc:
        current_app.logger.warning("Home-Assistant-Sync fehlgeschlagen: %s", exc)
    return _booking_redirect(product_id)


@inventory_bp.route("/buchung/<int:buchung_id>/stornieren", methods=["POST"])
def buchung_stornieren(buchung_id):

    eingegeben = request.form.get("passwort", "")
    richtig = os.environ.get("STORNO_PASSWORT", "")

    if not richtig or eingegeben != richtig:
        return _message("error_wrong_password"), 403

    conn = get_db()

    conn.execute("BEGIN IMMEDIATE")
    buchung = conn.execute(
        """
        SELECT *
        FROM buchungen
        WHERE id = ?
        """,
        (buchung_id,)
    ).fetchone()

    if buchung is None:
        conn.close()
        return _message("error_booking_not_found"), 404

    if buchung["quelle"] not in {"scanner", "scanner-api"}:
        conn.close()
        return (
            _message("error_only_scanner_bookings_undo"),
            400
        )

    produkt_id = buchung["produkt_id"]
    location_id = buchung["standort_id"]
    if produkt_id is None or location_id is None:
        conn.close()
        return _message("error_booking_not_found"), 409
    barcode = conn.execute(
        "SELECT id AS produkt_id, name FROM produkte WHERE id=?", (produkt_id,)
    ).fetchone()
    if barcode is None:
        conn.close()
        return _message("error_barcode_product_not_found"), 404

    if buchung["storniert"] == 1:
        conn.close()
        return redirect(
            f"/produkt/{produkt_id}"
        )

    # Die ursprüngliche Mengenänderung exakt umkehren.
    # Beispiel:
    # -1 Entnahme  -> +1 Storno
    # +6 Einlagern -> -6 Storno
    urspruengliche_menge = (
        buchung["menge"]
        if buchung["menge"] is not None
        else -1
    )

    storno_menge = -urspruengliche_menge

    try:
        stock_change = adjust_location_stock(conn, produkt_id, storno_menge, location_id=location_id)
    except ValueError:
        conn.close()
        return _message("error_undo_negative_stock"), 400
    vorher, nachher = stock_change["before"], stock_change["after"]

    zeitpunkt = datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    # Ursprüngliche Scanner-Buchung als storniert markieren
    conn.execute(
        """
        UPDATE buchungen
        SET storniert = 1
        WHERE id = ?
        """,
        (buchung_id,)
    )

    # Storno als eigene Buchung protokollieren
    conn.execute(
        """
        INSERT INTO buchungen (
            ean,
            produkt,
            aktion,
            zeitpunkt,
            menge,
            bestand_vorher,
            bestand_nachher,
            quelle,
            storniert,
            einzelpreis_cent,
            waehrung,
            benutzer_id,
            benutzer_name, produkt_id, standort_id, standort_name
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            buchung["ean"],
            barcode["name"],
            "Scanner-Buchung storniert",
            zeitpunkt,
            storno_menge,
            vorher,
            nachher,
            "storno",
            0,
            buchung["einzelpreis_cent"],
            buchung["waehrung"],
            buchung["benutzer_id"],
            buchung["benutzer_name"], produkt_id, location_id, stock_change["location_name"],
        )
    )

    conn.commit()
    conn.close()
    try:
        sync_home_assistant_shopping_list_data()
    except Exception as exc:
        current_app.logger.warning("Home-Assistant-Sync fehlgeschlagen: %s", exc)


    return redirect(
        f"/produkt/{produkt_id}"
    )
