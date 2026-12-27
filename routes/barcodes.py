from flask import Blueprint, redirect, request

from database import get_setting
from location_inventory import initialize_product_location, record_initial_stock
from translation import translate
from utils.db import get_db, link_legacy_barcode_bookings
from utils.money import normalize_currency, parse_optional_price_cents
from utils.operations import check_expected, positive, refresh_list, transaction, web_location
from utils.render import render_page
from utils.stock_dates import parse_date

barcodes_bp = Blueprint("barcodes", __name__)


def _message(key):
    return translate(key, request.cookies.get("lang", ""))


@barcodes_bp.route("/barcode")
def barcode_seite():
    conn = get_db()

    produkte = conn.execute(
        """
        SELECT *
        FROM produkte
        ORDER BY name
        """
    ).fetchall()

    location = web_location(conn)
    conn.close()

    return render_page(
        template_name="pages/barcodes.html",
        produkte=produkte, booking_location=location, prefill=request.args.get("ean", "")[:128]
    )

@barcodes_bp.route("/barcode/speichern", methods=["POST"])
def barcode_speichern():

    ean = request.form.get("ean", "").strip()
    modus = request.form.get("modus", "neu")
    aktion = request.form.get("aktion", "entnehmen")

    if not 1 <= len(ean) <= 128:
        return _message("error_invalid_barcode_or_quantity"), 400
    menge = positive(request.form.get("menge", "1"), 1_000_000)
    if aktion not in ("entnehmen", "einlagern"):
        return _message("error_invalid_barcode_action"), 400

    if modus == "neu":
        name = request.form.get("name", "").strip()
        if not name:
            return _message("error_product_name_required"), 400
        marke = request.form.get("marke", "").strip()
        verpackung = request.form.get("verpackungsinfo", "").strip()
        bestand, minimum, target = (
            positive(request.form.get(field) or "0", 1_000_000, 0)
            for field in ("bestand", "mindestbestand", "sollbestand")
        )
        target = max(target, minimum)
        try:
            day = parse_date(request.form.get("best_before"))
        except ValueError:
            return _message("workflow_invalid"), 400
        if day and not bestand:
            return _message("error_invalid_quantity"), 400
        try:
            preis = parse_optional_price_cents(request.form.get("preis")) or 0
            waehrung = normalize_currency(get_setting("default_currency", "EUR"))
        except ValueError:
            return _message("error_invalid_price_or_currency"), 400
    elif modus == "bestehend":
        produkt_id = positive(request.form.get("produkt_id"))
    else:
        return _message("error_invalid_mode"), 400

    with transaction() as conn:
        if conn.execute("SELECT 1 FROM produkt_barcodes WHERE ean=?", (ean,)).fetchone():
            return _message("error_barcode_already_assigned"), 400
        if modus == "neu":
            location = web_location(conn, check_form=True)
            produkt_id = conn.execute(
                """INSERT INTO produkte (name,marke,verpackungsinfo,bestand,
                    mindestbestand,sollbestand,preis_cent,waehrung) VALUES (?,?,?,?,?,?,?,?)""",
                (name, marke, verpackung, bestand, minimum, target, preis, waehrung)
            ).lastrowid
            location_id = initialize_product_location(
                conn, produkt_id, bestand, minimum, target, day, location_id=location["location_id"]
            )
            if bestand:
                record_initial_stock(conn, produkt_id, location_id, ean, "web")
        elif not conn.execute("SELECT 1 FROM produkte WHERE id=?", (produkt_id,)).fetchone():
            return _message("error_product_not_found"), 404

        conn.execute("INSERT INTO produkt_barcodes (ean,produkt_id,menge,aktion) VALUES (?,?,?,?)",
                     (ean, produkt_id, menge, aktion))
    if modus == "neu" and bestand <= minimum and target > bestand:
        refresh_list()
    return redirect(f"/produkt/{produkt_id}")


@barcodes_bp.post("/barcode/bearbeiten")
@barcodes_bp.post("/barcode/<ean>/bearbeiten")
def barcode_bearbeiten(ean=None):
    # The form also accepts codes containing URL delimiters such as /, # or ?.
    if ean is None:
        ean = request.form.get("ean", "")
    if not 1 <= len(ean) <= 128:
        return _message("error_invalid_barcode_or_quantity"), 400
    target = positive(request.form.get("produkt_id"))
    with transaction() as conn:
        barcode = conn.execute(
            "SELECT produkt_id, menge, aktion FROM produkt_barcodes WHERE ean=?", (ean,)
        ).fetchone()
        if barcode is None:
            return _message("error_barcode_not_found"), 404
        check_expected(barcode, "produkt_id", "menge", "aktion")
        amount = positive(request.form.get("menge", barcode["menge"]), 1_000_000)
        action = request.form.get("aktion", barcode["aktion"])
        if action not in ("entnehmen", "einlagern"):
            return _message("error_invalid_action"), 400
        if not conn.execute("SELECT id FROM produkte WHERE id=?", (target,)).fetchone():
            return _message("error_target_product_not_found"), 404
        if barcode["produkt_id"] != target:
            link_legacy_barcode_bookings(conn, ean, barcode["produkt_id"])
        conn.execute(
            "UPDATE produkt_barcodes SET produkt_id=?, menge=?, aktion=? WHERE ean=?",
            (target, amount, action, ean),
        )
    return redirect(f"/produkt/{target}")
