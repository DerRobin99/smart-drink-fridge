from flask import Blueprint, redirect, request

from database import get_settings
from location_inventory import resolve_location
from utils.auth import accounts_enabled
from utils.db import get_db
from utils.render import render_page


dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@dashboard_bp.route("/dashboard")
def index():
    settings = get_settings({
        "benutzerkonten_aktiv": "0",
        "checkout_mode_enabled": "0",
        "show_empty_products": "1",
    })
    if (
        request.path == "/"
        and accounts_enabled(settings["benutzerkonten_aktiv"])
        and settings["checkout_mode_enabled"].lower() in {"1", "true", "yes", "on"}
    ):
        return redirect("/checkout")
    conn = get_db()
    show_empty = settings["show_empty_products"].lower() in {"1", "true", "yes", "on"}

    try:
        booking_location = resolve_location(conn, scanner_id="")
    except ValueError:
        booking_location = None
    location_id = booking_location["location_id"] if booking_location else None

    sql = """
        SELECT
            p.*,
            COALESCE(s.bestand, 0) AS booking_stock,
            COUNT(pb.ean) AS barcode_count
        FROM produkte p
        LEFT JOIN standort_bestaende s ON s.produkt_id = p.id AND s.standort_id = ?
        LEFT JOIN produkt_barcodes pb
            ON pb.produkt_id = p.id
    """

    if not show_empty:
        sql += "\nWHERE p.bestand > 0"

    sql += """
        GROUP BY p.id
        ORDER BY p.name
    """

    produkte = conn.execute(sql, (location_id,)).fetchall()

    summary_row = conn.execute(
        """
        SELECT
            COUNT(*) AS products,
            COALESCE(SUM(bestand), 0) AS units,
            COALESCE(SUM(
                CASE
                    WHEN bestand <= mindestbestand THEN 1
                    ELSE 0
                END
            ), 0) AS low_stock
        FROM produkte p
        """
    ).fetchone()

    consumed_7 = conn.execute(
        """
        SELECT COALESCE(-SUM(menge), 0) AS consumed
        FROM buchungen
        WHERE menge < 0
          AND storniert = 0
          AND quelle NOT IN ('storno', 'inventory-correction')
          AND zeitpunkt >= datetime('now', 'localtime', '-7 days')
        """
    ).fetchone()["consumed"]

    summary = {
        "products": summary_row["products"],
        "units": summary_row["units"],
        "low_stock": summary_row["low_stock"],
        "consumed_7": consumed_7,
    }

    buchungen = conn.execute(
        """
        SELECT
            b.*,
            p.id AS linked_product_id
        FROM buchungen b
        LEFT JOIN produkt_barcodes pb
            ON b.produkt_id IS NULL AND pb.ean = b.ean
        LEFT JOIN produkte p
            ON p.id = COALESCE(b.produkt_id, pb.produkt_id)
        ORDER BY b.id DESC
        LIMIT 30
        """
    ).fetchall()

    conn.close()

    return render_page(
        template_name="pages/dashboard.html",
        produkte=produkte,
        buchungen=buchungen,
        summary=summary,
        booking_location=booking_location,
    )
