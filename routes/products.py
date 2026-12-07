import requests
from flask import Blueprint, current_app, jsonify, request, redirect, url_for
from datetime import datetime

from utils.db import get_db
from utils.money import (
    normalize_currency,
    parse_optional_price_cents,
    weighted_average_cents,
)
from routes.home_assistant import sync_home_assistant_shopping_list_data
from utils.render import DETAIL_HTML, render_page
from translation import translate
from database import get_setting
from location_inventory import initialize_product_location, recalculate_product_stock, resolve_location

products_bp = Blueprint("products", __name__)


def _message(key):
    return translate(key, request.cookies.get("lang", ""))


@products_bp.route("/produkt", methods=["POST"])
def produkt():
    ean = request.form["ean"].strip()
    name = request.form["name"].strip()
    bestand = int(request.form["bestand"])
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

    conn = get_db()

    vorhanden = conn.execute(
        "SELECT ean FROM produkt_barcodes WHERE ean = ?",
        (ean,),
    ).fetchone()

    if vorhanden is None:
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
        initialize_product_location(conn, cursor.lastrowid, bestand)

        if bestand != 0:
            zeitpunkt = datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"
            )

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
                    einzelpreis_cent,
                    waehrung
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ean,
                    name,
                    "Anfangsbestand",
                    zeitpunkt,
                    bestand,
                    0,
                    bestand,
                    "web",
                    preis_cent,
                    waehrung
                )
            )

    conn.commit()
    conn.close()

    return redirect("/")


@products_bp.route("/produkt/<int:produkt_id>/bearbeiten", methods=["POST"])
def produkt_bearbeiten(produkt_id):

    name = request.form.get("name", "").strip()
    marke = request.form.get("marke", "").strip()
    verpackungsinfo = request.form.get(
        "verpackungsinfo",
        ""
    ).strip()

    try:
        mindestbestand = int(
            request.form.get("mindestbestand", "0")
        )
    except ValueError:
        mindestbestand = 0

    try:
        sollbestand = int(
            request.form.get("sollbestand", "0")
        )
    except ValueError:
        sollbestand = 0

    if not name:
        return redirect(url_for("products.produkt_detail", produkt_id=produkt_id))

    mindestbestand = max(0, mindestbestand)
    sollbestand = max(0, sollbestand)

    if sollbestand < mindestbestand:
        sollbestand = mindestbestand

    conn = get_db()

    conn.execute("BEGIN IMMEDIATE")
    default_location = resolve_location(conn, scanner_id="")["location_id"]
    conn.execute(
        """
        UPDATE produkte
        SET
            name = ?,
            marke = ?,
            verpackungsinfo = ?,
            mindestbestand = ?,
            sollbestand = ?
        WHERE id = ?
        """,
        (
            name,
            marke,
            verpackungsinfo,
            mindestbestand,
            sollbestand,
            produkt_id
        )
    )

    conn.execute(
        "UPDATE standort_bestaende SET mindestbestand=?, sollbestand=? WHERE produkt_id=? AND standort_id=?",
        (mindestbestand, sollbestand, produkt_id, default_location),
    )
    conn.commit()
    conn.close()

    return redirect(
        f"/produkt/{produkt_id}"
    )


@products_bp.route("/produkt/<int:produkt_id>")
def produkt_detail(produkt_id):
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
            marke
        FROM produkte
        ORDER BY
            marke,
            name
        """
    ).fetchall()

    # Alle Buchungen dieses Produkts werden über die
    # zugeordneten Barcodes zusammengeführt.
    #
    # Zusätzlich wird über den {{ t('product_name') }}n gesucht,
    # damit ältere Buchungen aus der Zeit vor der
    # produkt_id-Migration weiterhin sichtbar bleiben.
    basis_where = """
        (
            produkt_id = ? OR (produkt_id IS NULL AND (ean IN (
                SELECT ean
                FROM produkt_barcodes
                WHERE produkt_id = ?
            )
            OR (produkt = ? AND (SELECT COUNT(*) FROM produkte WHERE name = ?) = 1)))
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
    conn.close()

    return render_page(
        DETAIL_HTML,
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

    try:
        ziel_id = int(
            request.form.get("ziel_id", "0")
        )
    except ValueError:
        return _message("error_invalid_target_id"), 400

    if quell_id == ziel_id:
        return _message("error_cannot_merge_same_product"), 400

    conn = get_db()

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

    # Barcodes des Quellprodukts ermitteln
    quell_barcodes = conn.execute(
        """
        SELECT ean
        FROM produkt_barcodes
        WHERE produkt_id = ?
        """,
        (quell_id,)
    ).fetchall()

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

    # Historische Buchungen der verschobenen Barcodes
    # auf den Namen des Zielprodukts vereinheitlichen
    for barcode in quell_barcodes:
        conn.execute(
            """
            UPDATE buchungen
            SET produkt = ?
            WHERE ean = ?
            """,
            (
                ziel["name"],
                barcode["ean"]
            )
        )

    # Merge each location before deleting the source product.
    conn.execute(
        """
        INSERT INTO standort_bestaende
            (produkt_id, standort_id, bestand, mindestbestand, sollbestand)
        SELECT ?, standort_id, bestand, mindestbestand, sollbestand
        FROM standort_bestaende WHERE produkt_id = ?
        ON CONFLICT(produkt_id, standort_id) DO UPDATE SET
            bestand = standort_bestaende.bestand + excluded.bestand,
            mindestbestand = MAX(standort_bestaende.mindestbestand, excluded.mindestbestand),
            sollbestand = MAX(standort_bestaende.sollbestand, excluded.sollbestand)
        """,
        (ziel_id, quell_id),
    )
    conn.execute("DELETE FROM standort_bestaende WHERE produkt_id = ?", (quell_id,))
    conn.execute("UPDATE buchungen SET produkt_id=? WHERE produkt_id=?", (ziel_id, quell_id))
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
    try:
        sync_home_assistant_shopping_list_data()
    except Exception as exc:
        current_app.logger.warning("Home-Assistant-Sync fehlgeschlagen: %s", exc)


    return redirect(
        f"/produkt/{ziel_id}"
    )




@products_bp.route(
    "/produkt/<int:produkt_id>/barcode/<ean>/loeschen",
    methods=["POST"]
)
def barcode_loeschen(produkt_id, ean):
    conn = get_db()

    conn.execute(
        """
        DELETE FROM produkt_barcodes
        WHERE produkt_id = ?
          AND ean = ?
        """,
        (
            produkt_id,
            ean
        ),
    )

    conn.commit()
    conn.close()

    return redirect(f"/produkt/{produkt_id}")


@products_bp.route("/produkt/<int:produkt_id>/loeschen", methods=["POST"])
def produkt_loeschen(produkt_id):
    conn = get_db()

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

    if produkt["bestand"] > 0:
        conn.close()
        return redirect(f"/produkt/{produkt_id}")

    conn.execute(
        "DELETE FROM produkt_barcodes WHERE produkt_id = ?",
        (produkt_id,),
    )

    conn.execute(
        "DELETE FROM produkte WHERE id = ?",
        (produkt_id,),
    )

    conn.commit()
    conn.close()

    try:
        sync_home_assistant_shopping_list_data()
    except Exception as exc:
        print(f"Home-Assistant-Sync fehlgeschlagen: {exc}")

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
