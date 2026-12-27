from contextlib import closing

from flask import Blueprint, redirect, request

from database import get_settings
from utils.auth import accounts_enabled, end_browser_modes
from utils.db import get_db
from utils.operations import active_locations, valid_location, web_location
from utils.redirects import safe_redirect
from utils.render import render_page
from utils.stock_dates import due_summary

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
        booking_location = web_location(conn)
    except ValueError:
        booking_location = None
    location_id = booking_location["location_id"] if booking_location else None

    sql = """
        SELECT
            p.*,
            COALESCE(s.bestand, 0) AS booking_stock,
            (SELECT MIN(best_before) FROM stock_dates
             WHERE product_id=p.id AND location_id=s.standort_id) AS next_date,
            COUNT(pb.ean) AS barcode_count
        FROM produkte p
        LEFT JOIN standort_bestaende s ON s.produkt_id = p.id AND s.standort_id = ?
        LEFT JOIN produkt_barcodes pb
            ON pb.produkt_id = p.id
    """

    if not show_empty:
        sql += "\nWHERE p.bestand > 0"

    sql += """
        GROUP BY p.id, s.bestand, s.standort_id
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

    locations = active_locations(conn)
    due = due_summary(conn)
    open_scans = conn.execute("SELECT COUNT(*) FROM scan_reviews WHERE resolved_at IS NULL").fetchone()[0]
    conn.close()

    return render_page(
        template_name="pages/dashboard.html",
        produkte=produkte,
        buchungen=buchungen,
        summary=summary,
        booking_location=booking_location, locations=locations, due=due, open_scans=open_scans,
    )


@dashboard_bp.post("/geraet/standort")
def set_device_location():
    value = request.form.get("location_id")
    response = safe_redirect(request.form.get("next"), fallback="/dashboard")
    if value:
        with closing(get_db()) as conn:
            location = valid_location(conn, value)
        response.set_cookie("fridge_location", str(location), max_age=31536000,
                            httponly=True, samesite="Lax", secure=request.is_secure)
    else:
        response.delete_cookie("fridge_location")
    if value != request.cookies.get("fridge_location", ""):
        end_browser_modes()
    return response
