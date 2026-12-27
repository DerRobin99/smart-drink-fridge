"""Location-specific best-before overview and corrections."""

from contextlib import closing
from datetime import date

from flask import Blueprint, abort, flash, redirect, request, url_for

from location_inventory import adjust_location_stock, record_movement
from utils.auth import booking_user, settings_admin_required
from utils.db import get_db
from utils.operations import (
    REASONS,
    active_locations,
    claim,
    correction_detail,
    positive,
    quantity,
    refresh_list,
    transaction,
    valid_location,
)
from utils.render import product_label, render_page
from utils.stock_dates import (
    add_dates,
    date_rows,
    date_status,
    date_totals,
    parse_date,
    take_dates,
)

dates_bp = Blueprint("dates", __name__)
PERIODS = ("past_date", "due_week", "due_month", "later", "undated")
PAGE_SIZE = 30


def _filters():
    loc = request.args.get("location_id")
    product = request.args.get("product_id")
    period = request.args.get("period", "")
    if period and period not in PERIODS:
        abort(400)
    page = positive(request.args.get("page", 1), 1_000_000)
    location_id = positive(loc) if loc else None
    product_id = positive(product) if product else None
    return dict(location_id=location_id, product_id=product_id, period=period or None), page


@dates_bp.get("/mhd")
def overview():
    filters, page = _filters()
    today = date.today()
    with closing(get_db()) as conn:
        # Page, totals and filters must reflect the very same inventory.
        conn.execute("BEGIN")
        totals = date_totals(conn, filters["product_id"], filters["location_id"], today)
        rows = date_rows(conn, **filters, today=today, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
        if not rows and page > 1:
            return redirect(url_for("dates.overview", **filters))
        locations = active_locations(conn)
        products = conn.execute(
            "SELECT id,name,marke,verpackungsinfo FROM produkte ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
    for row in rows:
        row["status"] = date_status(row["best_before"], today)
    return render_page(
        template_name="pages/dates.html",
        locations=locations,
        products=products,
        **filters,
        update_url=url_for("dates.update", page=page if page > 1 else None, **filters),
        periods=PERIODS,
        totals=totals,
        lots=rows[:PAGE_SIZE],
        previous=url_for("dates.overview", page=page - 1, **filters) if page > 1 else None,
        following=url_for("dates.overview", page=page + 1, **filters) if len(rows) > PAGE_SIZE else None,
        reasons=REASONS,
    )


@dates_bp.post("/mhd")
@settings_admin_required
def update():
    filters, page = _filters()
    back = url_for("dates.overview", page=page if page > 1 else None, **filters)
    product_id = positive(request.form.get("product_id"))
    amount = quantity(request.form.get("quantity"))
    action = request.form.get("action")
    user = booking_user()
    try:
        source = parse_date(request.form.get("from_date")) or ""
        day = parse_date(request.form.get("best_before"))
    except ValueError:
        abort(400)
    with transaction() as conn:
        location = valid_location(conn, request.form.get("location_id"))
        if not claim(conn, "dates"):
            return redirect(back)
        product = conn.execute("SELECT * FROM produkte WHERE id=?", (product_id,)).fetchone()
        stock = conn.execute(
            "SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=?",
            (product_id, location),
        ).fetchone()
        if not product or not stock:
            abort(404)
        try:
            if action == "date":
                if source == (day or ""):
                    abort(400)
                take_dates(conn, product_id, location, stock[0], amount, source)
                if day:
                    add_dates(conn, product_id, location, {day: amount})
            elif action == "loss":
                change = adjust_location_stock(conn, product_id, -amount, location, "", selected_date=source)
                booking = record_movement(
                    conn, product, change, "Bestandskorrektur", "inventory-correction", user
                )
                correction_detail(
                    conn, booking, -amount, request.form.get("reason"), request.form.get("note", "")
                )
            else:
                abort(400)
        except ValueError:
            abort(409)
    if action == "loss":
        refresh_list()
    flash(
        {
            "action": action,
            "product": product_label(product)[:80],
            "quantity": amount,
            "day": source if action == "loss" else day,
        },
        "dated_change",
    )
    return redirect(back)
