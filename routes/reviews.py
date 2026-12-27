"""Resolve a scanner rejection once, without replaying the rejected request."""

import time
from contextlib import closing
from datetime import datetime

from flask import Blueprint, abort, redirect, request, url_for

from location_inventory import adjust_location_stock, record_movement
from utils.auth import accounts_enabled, booking_user, settings_admin_required
from utils.db import get_db
from utils.operations import (
    active_locations,
    positive,
    quantity,
    refresh_list,
    transaction,
    valid_location,
)
from utils.render import render_page
from utils.stock_dates import parse_date

reviews_bp = Blueprint("reviews", __name__)


@reviews_bp.get("/einstellungen/scans")
@settings_admin_required
def reviews():
    closed = request.args.get("closed") == "1"
    before = positive(request.args["before"]) if request.args.get("before") else 2**63 - 1
    with closing(get_db()) as conn:
        state = "IS NOT NULL" if closed else "IS NULL"
        rows = conn.execute(
            f"""
            SELECT r.*, COALESCE(b.produkt,p.name) AS product, pb.produkt_id, pb.menge,
                   l.name AS location, b.menge AS confirmed, b.standort_name AS destination,
                   b.benutzer_name AS person
            FROM scan_reviews r LEFT JOIN produkt_barcodes pb ON pb.ean=r.ean
            LEFT JOIN produkte p ON p.id=pb.produkt_id
            LEFT JOIN standorte l ON l.id=r.location_id
            LEFT JOIN buchungen b ON b.id=r.booking_id
            WHERE r.resolved_at {state} AND r.id<? ORDER BY r.id DESC LIMIT 51
        """,
            (before,),
        ).fetchall()
        locations = active_locations(conn)
        users = conn.execute("SELECT id,name FROM benutzer WHERE aktiv=1 ORDER BY name").fetchall()
    return render_page(
        template_name="pages/reviews.html",
        cases=rows[:50],
        closed=closed,
        more=len(rows) > 50,
        locations=locations,
        users=users,
        local_time=lambda t: datetime.fromtimestamp(t).strftime("%d.%m.%Y %H:%M"),
    )


@reviews_bp.post("/einstellungen/scans/<int:case_id>")
@settings_admin_required
def resolve(case_id):
    action = request.form.get("action")
    if action not in {"book", "included", "discard"}:
        abort(400)
    _, operator = booking_user()
    with transaction() as conn:
        case = conn.execute("SELECT * FROM scan_reviews WHERE id=?", (positive(case_id),)).fetchone()
        if not case:
            abort(404)
        if case["resolved_at"] is not None:
            return redirect(url_for("reviews.reviews", closed=1))
        booking = None
        if action == "book":
            if case["detail"] or case["reason"] == "mode_changed":
                abort(409)
            product = conn.execute(
                """SELECT p.* FROM produkt_barcodes b JOIN produkte p
                ON p.id=b.produkt_id WHERE b.ean=?""",
                (case["ean"],),
            ).fetchone()
            if not product or product["id"] != positive(request.form.get("product_id")):
                abort(409)
            user = (None, None)
            if accounts_enabled():
                row = conn.execute(
                    "SELECT id,name FROM benutzer WHERE aktiv=1 AND id=?",
                    (positive(request.form.get("user_id")),),
                ).fetchone()
                if not row:
                    abort(400)
                user = tuple(row)
            location = valid_location(conn, request.form.get("location_id"))
            direction = request.form.get("direction")
            if direction not in {"einlagern", "entnehmen"}:
                abort(400)
            qty = quantity(request.form.get("quantity"))
            incoming = direction == "einlagern"
            try:
                day = parse_date(request.form.get("best_before"))
            except ValueError:
                abort(400)
            if day and not incoming:
                abort(400)
            try:
                change = adjust_location_stock(
                    conn,
                    product["id"],
                    qty if incoming else -qty,
                    location,
                    case["scanner_id"],
                    best_before=day,
                )
            except ValueError:
                abort(409)
            booking = record_movement(
                conn,
                product,
                change,
                "Eingelagert" if incoming else "Ausgebucht",
                "scanner-review",
                user,
                ean=case["ean"],
            )
        conn.execute(
            """UPDATE scan_reviews SET resolved_at=?,outcome=?,resolved_by=?,booking_id=?
                        WHERE id=?""",
            (int(time.time()), action, operator, booking, case_id),
        )
    if booking:
        refresh_list()
    return redirect(url_for("reviews.reviews"))
