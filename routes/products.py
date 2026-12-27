import requests
from flask import Blueprint, jsonify, request, redirect, url_for

from utils.db import get_db, link_legacy_barcode_bookings
from utils.stock_dates import parse_date, date_rows, date_status
from utils.operations import REASONS, active_locations, check_expected, positive, refresh_list, transaction, web_location
from utils.money import (
    normalize_currency,
    parse_optional_price_cents,
    weighted_average_cents,
)
from utils.render import render_page
from translation import translate
from database import get_setting
from location_inventory import (
    initialize_product_location,
    recalculate_product_stock,
    record_initial_stock,
    resolve_location,
)

products_bp = Blueprint("products", __name__)


def _message(key):
    return translate(key, request.cookies.get("lang", ""))


@products_bp.route("/produkt", methods=["POST"])
def produkt():
    ean = request.form.get("ean", "").strip()
    name = request.form.get("name", "").strip()
    try:
        bestand = int(request.form.get("bestand", ""))
        best_before = parse_date(request.form.get("best_before"))
    except ValueError:
        return _message("error_invalid_quantity"), 400
    if not 0 <= bestand <= 1_000_000 or not 1 <= len(ean) <= 128 or not name or (best_before and not bestand):
        return _message("error_invalid_barcode_or_quantity"), 400
    try:
        preis_cent = (
            parse_optional_price_cents(request.form.get("preis"))
            or 0
        )
        waehrung = normalize_currency(
            request.form.get("waehrung"),
            get_setting("default_currency", "EUR"),
        )
    except ValueError:
        return _message("error_invalid_price_or_currency"), 400

    with transaction() as conn:
        vorhanden = conn.execute(
            "SELECT ean FROM produkt_barcodes WHERE ean = ?",
            (ean,),
        ).fetchone()

        if vorhanden is None:
            location = web_location(conn, check_form=True)
            cursor = conn.execute(
                """
                INSERT INTO produkte
                (name, bestand, preis_cent, waehrung)
                VALUES (?, ?, ?, ?)
                """,
                (name, bestand, preis_cent, waehrung),
            )
            conn.execute(
                """
                INSERT INTO produkt_barcodes (ean, produkt_id, menge, aktion)
                VALUES (?, ?, 1, 'entnehmen')
                """,
                (ean, cursor.lastrowid),
            )
            location_id = initialize_product_location(conn, cursor.lastrowid, bestand, best_before=best_before,
                                                      location_id=location["location_id"])
            if bestand:
                record_initial_stock(conn, cursor.lastrowid, location_id, ean, "web")

    return redirect("/")


@products_bp.route("/produkt/<int:produkt_id>/bearbeiten", methods=["POST"])
def produkt_bearbeiten(produkt_id):

    positive(produkt_id)
    name = request.form.get("name", "").strip()
    if not name:
        return redirect(url_for("products.produkt_detail", produkt_id=produkt_id))

    with transaction() as conn:
        old = conn.execute(
            "SELECT name,marke,verpackungsinfo,mindestbestand,sollbestand FROM produkte WHERE id=?",
            (produkt_id,),
        ).fetchone()
        if not old:
            return _message("error_product_not_found"), 404
        check_expected(old, "name", "marke", "verpackungsinfo", "mindestbestand", "sollbestand")
        marke = request.form.get("marke", old["marke"]).strip()
        pack = request.form.get("verpackungsinfo", old["verpackungsinfo"]).strip()
        minimum = positive(request.form.get("mindestbestand", old["mindestbestand"]), 1_000_000, 0)
        target = max(minimum, positive(request.form.get("sollbestand", old["sollbestand"]), 1_000_000, 0))
        conn.execute(
            """UPDATE produkte SET name=?, marke=?, verpackungsinfo=?, mindestbestand=?, sollbestand=?
               WHERE id=?""",
            (name, marke, pack, minimum, target, produkt_id),
        )
        if (minimum, target) != (old["mindestbestand"], old["sollbestand"]):
            # Only propagate defaults to a location still using the previous pair.
            default_location = resolve_location(conn, scanner_id="")["location_id"]
            conn.execute(
                """UPDATE standort_bestaende SET mindestbestand=?, sollbestand=?
                   WHERE produkt_id=? AND standort_id=? AND mindestbestand=? AND sollbestand=?""",
                (minimum, target, produkt_id, default_location, old["mindestbestand"], old["sollbestand"]),
            )

    refresh_list()
    return redirect(url_for("products.produkt_detail", produkt_id=produkt_id))


@products_bp.route("/produkt/<int:produkt_id>")
def produkt_detail(produkt_id):
    positive(produkt_id)
    zeitraum = request.args.get("zeitraum", "30")

    conn = get_db()

    produkt = conn.execute(
        """
        SELECT *
        FROM produkte
        WHERE id = ?
        """,
        (produkt_id,)
    ).fetchone()

    if produkt is None:
        conn.close()
        return _message("error_product_not_found"), 404

    barcodes = conn.execute(
        """
        SELECT
            ean,
            produkt_id,
            menge,
            aktion
        FROM produkt_barcodes
        WHERE produkt_id = ?
        ORDER BY ean
        """,
        (produkt_id,)
    ).fetchall()

    alle_produkte = conn.execute(
        """
        SELECT
            id,
            name,
            marke,
            verpackungsinfo
        FROM produkte
        ORDER BY
            marke,
            name
        """
    ).fetchall()

    # Fall back to the unique product name only if the legacy barcode has no assignment.
    basis_where = """
        (
            produkt_id = ? OR (produkt_id IS NULL AND (ean IN (
                SELECT ean FROM produkt_barcodes WHERE produkt_id = ?
            ) OR (
                produkt = ? AND (SELECT COUNT(*) FROM produkte WHERE name = ?) = 1
                AND NOT EXISTS (SELECT 1 FROM produkt_barcodes pb WHERE pb.ean = buchungen.ean)
            )))
        )
    """

    def verbrauch_produkt(modifier=None):
        params = [
            produkt_id,
            produkt_id,
            produkt["name"], produkt["name"]
        ]

        zeit_filter = ""

        if modifier:
            zeit_filter = """
                AND zeitpunkt >= datetime(
                    'now',
                    'localtime',
                    ?
                )
            """
            params.append(modifier)

        row = conn.execute(
            f"""
            SELECT COALESCE(
                SUM(
                    CASE
                        WHEN menge < 0
                        THEN ABS(menge)
                        ELSE 0
                    END
                ),
                0
            ) AS verbrauch
            FROM buchungen
            WHERE {basis_where}
              AND storniert = 0
              AND quelle NOT IN ('storno', 'inventory-correction')
              {zeit_filter}
            """,
            params
        ).fetchone()

        return row["verbrauch"]

    stats = {
        "tage7": verbrauch_produkt("-7 days"),
        "tage30": verbrauch_produkt("-30 days"),
        "monate3": verbrauch_produkt("-3 months"),
        "gesamt": verbrauch_produkt()
    }

    modifier = {
        "7": "-7 days",
        "30": "-30 days",
        "3m": "-3 months",
        "6m": "-6 months",
        "1j": "-1 year"
    }.get(zeitraum)

    params = [
        produkt_id,
        produkt_id,
        produkt["name"], produkt["name"]
    ]

    zeit_filter = ""

    if zeitraum == "alle":
        pass

    elif modifier:
        zeit_filter = """
            AND zeitpunkt >= datetime(
                'now',
                'localtime',
                ?
            )
        """
        params.append(modifier)

    else:
        zeitraum = "30"
        zeit_filter = """
            AND zeitpunkt >= datetime(
                'now',
                'localtime',
                '-30 days'
            )
        """

    buchungen = conn.execute(
        f"""
        SELECT *
        FROM buchungen
        WHERE {basis_where}
          {zeit_filter}
        ORDER BY id DESC
        """,
        params
    ).fetchall()

    correction_locations = conn.execute(
        """SELECT s.id, s.name, COALESCE(b.bestand, 0) AS stock
           FROM standorte s LEFT JOIN standort_bestaende b
           ON b.standort_id=s.id AND b.produkt_id=? WHERE s.aktiv=1 ORDER BY s.name""",
        (produkt_id,),
    ).fetchall()
    lots = date_rows(conn, product_id=produkt_id)
    for lot in lots:
        lot["status"] = date_status(lot["best_before"])
    locations = active_locations(conn)
    booking_location = web_location(conn) if locations else None
    local_stock = next((r["stock"] for r in correction_locations
                        if booking_location and r["id"] == booking_location["location_id"]), 0)
    conn.close()

    return render_page(
        template_name="pages/product.html", local_stock=local_stock, lots=lots, reasons=REASONS, locations=locations, booking_location=booking_location,
        produkt=produkt,
        barcodes=barcodes,
        alle_produkte=alle_produkte,
        buchungen=buchungen,
        stats=stats,
        correction_locations=correction_locations,
        zeitraum=zeitraum
    )


@products_bp.route(
    "/produkt/<int:quell_id>/zusammenfuehren",
    methods=["POST"]
)
def produkt_zusammenfuehren(quell_id):

    positive(quell_id)
    ziel_id = positive(request.form.get("ziel_id"))
    if quell_id == ziel_id:
        return _message("error_cannot_merge_same_product"), 400

    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")

    quelle = conn.execute(
        """
        SELECT *
        FROM produkte
        WHERE id = ?
        """,
        (quell_id,)
    ).fetchone()

    ziel = conn.execute(
        """
        SELECT *
        FROM produkte
        WHERE id = ?
        """,
        (ziel_id,)
    ).fetchone()

    if quelle is None or ziel is None:
        conn.close()
        return _message("error_product_not_found"), 404

    # Bestände addieren
    if (
        ziel["bestand"] > 0
        and quelle["bestand"] > 0
        and ziel["waehrung"] != quelle["waehrung"]
    ):
        conn.close()
        return _message("error_merge_different_currencies"), 400

    neuer_bestand = (
        ziel["bestand"]
        + quelle["bestand"]
    )
    neue_waehrung = (
        quelle["waehrung"]
        if ziel["bestand"] == 0
        else ziel["waehrung"]
    )
    neuer_preis_cent = weighted_average_cents(
        ziel["bestand"],
        ziel["preis_cent"],
        quelle["bestand"],
        quelle["preis_cent"],
    )

    conn.execute(
        """
        UPDATE produkte
        SET
            bestand = ?,
            preis_cent = ?,
            waehrung = ?
        WHERE id = ?
        """,
        (
            neuer_bestand,
            neuer_preis_cent,
            neue_waehrung,
            ziel_id
        )
    )

    conn.execute(
        """UPDATE buchungen SET produkt=?, produkt_id=?
           WHERE produkt_id=? OR (produkt_id IS NULL AND ean IN (
               SELECT ean FROM produkt_barcodes WHERE produkt_id=?
           ))""",
        (ziel["name"], ziel_id, quell_id, quell_id),
    )

    # Alle Barcodes zum Zielprodukt verschieben
    conn.execute(
        """
        UPDATE produkt_barcodes
        SET produkt_id = ?
        WHERE produkt_id = ?
        """,
        (
            ziel_id,
            quell_id
        )
    )

    # Merge each location before deleting the source product.
    conn.execute(
        """
        INSERT INTO standort_bestaende
            (produkt_id, standort_id, bestand, mindestbestand, sollbestand)
        SELECT ?, standort_id, bestand, mindestbestand, sollbestand
        FROM standort_bestaende AS original WHERE produkt_id = ?
        ON CONFLICT(produkt_id, standort_id) DO UPDATE SET
            bestand = standort_bestaende.bestand + excluded.bestand,
            mindestbestand = MAX(standort_bestaende.mindestbestand, excluded.mindestbestand),
            sollbestand = MAX(standort_bestaende.sollbestand, excluded.sollbestand)
        """,
        (ziel_id, quell_id),
    )
    conn.execute("""
        INSERT INTO stock_dates(product_id,location_id,best_before,quantity)
        SELECT ?,location_id,best_before,quantity FROM stock_dates AS original WHERE product_id=?
        ON CONFLICT(product_id,location_id,best_before) DO UPDATE SET quantity=stock_dates.quantity+excluded.quantity
    """, (ziel_id, quell_id))
    conn.execute("UPDATE bestands_umlagerungen SET produkt_id=? WHERE produkt_id=?", (ziel_id, quell_id))
    conn.execute("DELETE FROM standort_bestaende WHERE produkt_id = ?", (quell_id,))
    recalculate_product_stock(conn, ziel_id)

    # Quellprodukt löschen
    conn.execute(
        """
        DELETE FROM produkte
        WHERE id = ?
        """,
        (quell_id,)
    )

    conn.commit()
    conn.close()
    refresh_list()
    return redirect(f"/produkt/{ziel_id}")


@products_bp.post("/produkt/<int:produkt_id>/barcode/loeschen")
@products_bp.post("/produkt/<int:produkt_id>/barcode/<ean>/loeschen")
def barcode_loeschen(produkt_id, ean=None):
    positive(produkt_id)
    if ean is None:
        ean = request.form.get("ean", "")
    if not 1 <= len(ean) <= 128:
        return _message("error_invalid_barcode_or_quantity"), 400
    with transaction() as conn:
        barcode = conn.execute(
            "SELECT produkt_id, menge, aktion FROM produkt_barcodes WHERE ean=?", (ean,)
        ).fetchone()
        if barcode:
            check_expected(barcode, "produkt_id", "menge", "aktion")
            if barcode["produkt_id"] == produkt_id:
                link_legacy_barcode_bookings(conn, ean, produkt_id)
                conn.execute("DELETE FROM produkt_barcodes WHERE produkt_id=? AND ean=?", (produkt_id, ean))
    return redirect(url_for("products.produkt_detail", produkt_id=produkt_id))


@products_bp.route("/produkt/<int:produkt_id>/loeschen", methods=["POST"])
def produkt_loeschen(produkt_id):
    positive(produkt_id)
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")

    produkt = conn.execute(
        """
        SELECT id, name, bestand
        FROM produkte
        WHERE id = ?
        """,
        (produkt_id,),
    ).fetchone()

    if produkt is None:
        conn.close()
        return redirect("/")

    location_has_stock = conn.execute(
        "SELECT 1 FROM standort_bestaende WHERE produkt_id=? AND bestand<>0 LIMIT 1",
        (produkt_id,),
    ).fetchone()
    if produkt["bestand"] != 0 or location_has_stock:
        conn.close()
        return redirect(url_for("products.produkt_detail", produkt_id=produkt_id))

    for row in conn.execute("SELECT ean FROM produkt_barcodes WHERE produkt_id=?", (produkt_id,)):
        link_legacy_barcode_bookings(conn, row["ean"], produkt_id)

    conn.execute(
        "DELETE FROM produkt_barcodes WHERE produkt_id = ?",
        (produkt_id,),
    )

    conn.execute("DELETE FROM standort_bestaende WHERE produkt_id=?", (produkt_id,))
    conn.execute(
        "DELETE FROM produkte WHERE id = ?",
        (produkt_id,),
    )

    conn.commit()
    conn.close()

    refresh_list()
    return redirect("/")


@products_bp.route("/api/produkt-suche/<ean>")
def produkt_suche(ean):
    ean = ean.strip()

    if not ean.isdigit():
        return jsonify({
            "gefunden": False,
            "fehler": _message("error_invalid_ean")
        }), 400

    url = (
        "https://world.openfoodfacts.org"
        f"/api/v2/product/{ean}.json"
    )

    headers = {
        "User-Agent":
            "SmartDrinkFridge/1.1 "
            "(https://github.com/DerRobin99/smart-drink-fridge)"
    }

    try:
        response = requests.get(
            url,
            headers=headers,
            timeout=8
        )
        response.raise_for_status()
        data = response.json()

    except (requests.RequestException, ValueError):
        return jsonify({
            "gefunden": False,
            "fehler": _message("error_product_database_unavailable")
        }), 502

    if data.get("status") != 1:
        return jsonify({
            "gefunden": False
        })

    product = data.get("product", {})

    name = (
        product.get("product_name_de")
        or product.get("product_name")
        or ""
    )

    marke = product.get("brands", "")
    menge = product.get("quantity", "")

    return jsonify({
        "gefunden": True,
        "ean": ean,
        "name": name,
        "marke": marke,
        "menge": menge
    })
