"""Shopping receipts and multiple stock transfers."""

import json
import time
from contextlib import closing

from flask import Blueprint, abort, flash, jsonify, redirect, request, url_for

from location_inventory import transfer
from translation import translate
from utils.auth import booking_user, settings_admin_required
from utils.db import get_db
from utils.operations import (
    active_locations,
    browser_owner,
    claim,
    positive,
    refresh_list,
    selected_quantities,
    transaction,
    valid_location,
    web_location,
)
from utils.receipts import receive_lines
from utils.render import get_language, render_page
from utils.scan_state import start_mode

batches_bp = Blueprint("batches", __name__)


@batches_bp.get("/einstellungen/einkauf")
@settings_admin_required
def shopping():
    page = positive(request.args.get("page", 1), 1_000_000)
    checked = request.args.get("checked") == "1"
    with closing(get_db()) as conn:
        locations = active_locations(conn)
        location = web_location(conn)
        items = conn.execute(
            """SELECT id,titel,menge FROM mobile_einkaufsliste
            WHERE erledigt=? AND received_at IS NULL ORDER BY id DESC LIMIT 26 OFFSET ?""",
            (checked, (page - 1) * 25),
        ).fetchall()
        products = conn.execute(
            "SELECT id,name,marke,verpackungsinfo,waehrung FROM produkte ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
    # Ambiguous titles, including different brands with the same name, need manual selection.
    matches = {}
    for product in products:
        key = product["name"].casefold()
        matches[key] = None if key in matches else product["id"]
    return render_page(
        template_name="pages/shopping.html",
        items=items[:25],
        page=page,
        more=len(items) > 25,
        checked=checked,
        products=products,
        locations=locations,
        matches=matches,
        booking_location=location,
    )


@batches_bp.post("/einstellungen/einkauf")
@settings_admin_required
def shopping_update():
    action = request.form.get("action")
    user = booking_user()
    with transaction() as conn:
        if not claim(conn, "shopping"):
            return redirect(url_for("batches.shopping"))
        if action == "add":
            title = request.form.get("title", "").strip()
            if not 1 <= len(title) <= 200:
                abort(400)
            conn.execute(
                "INSERT INTO mobile_einkaufsliste(titel,menge,erstellt_von) VALUES(?,?,?)",
                (title, positive(request.form.get("quantity"), 999), user[0]),
            )
        elif action == "receive":
            location_id = valid_location(conn, request.form.get("location_id"))
            lines = [
                {
                    "item_id": item_id,
                    "quantity": amount,
                    "checked": request.form.get("checked") == "1",
                    **{
                        key: request.form.get(f"{key}_{item_id}")
                        for key in ("expected", "product_id", "unit_price", "currency", "best_before")
                    },
                }
                for item_id, amount in selected_quantities(999).items()
            ]
            receive_lines(conn, lines, location_id, user)
        else:
            abort(400)
    if action == "receive":
        refresh_list()
        flash(translate("receipt_saved", get_language()))
    return redirect(url_for("batches.shopping"))


def _refill_data(conn, source, target):
    return conn.execute(
        """
        SELECT p.id,p.name,p.marke,p.verpackungsinfo, COALESCE(a.bestand,0) AS available, COALESCE(b.bestand,0) AS current,
               COALESCE(b.sollbestand,p.sollbestand) AS goal,
               (SELECT MIN(best_before) FROM stock_dates
                WHERE product_id=p.id AND location_id=?) AS next_date
        FROM produkte p
        LEFT JOIN standort_bestaende a ON a.produkt_id=p.id AND a.standort_id=?
        LEFT JOIN standort_bestaende b ON b.produkt_id=p.id AND b.standort_id=?
        ORDER BY p.name COLLATE NOCASE""",
        (source, source, target),
    ).fetchall()


def _refill_scanner(conn, user_id):
    return conn.execute(
        """SELECT * FROM scan_modes WHERE mode='refill' AND owner=?
        AND user_id IS ? AND expires_at>?""",
        (browser_owner(), user_id, int(time.time())),
    ).fetchone()


def _refill_view(conn, source, target, quantities=None, mode=None, conflict=False):
    rows = _refill_data(conn, source, target) if source else []
    locations = active_locations(conn)
    scanners = conn.execute(
        """SELECT scanner_id,name,standort_id FROM scanner_geraete
        WHERE aktiv=1 AND standort_id IN (?,?) ORDER BY name""",
        (source, target),
    ).fetchall()
    payload = json.loads(mode["payload"]) if mode else {}
    if quantities is None and mode:
        quantities = {int(pid): n for pid, n in payload["items"].items()}
        conflict = any(quantities.get(r["id"], 0) > r["available"] for r in rows)
    barcodes = (
        {r[0]: [r[1], r[2]] for r in conn.execute("SELECT ean,produkt_id,menge FROM produkt_barcodes")}
        if source
        else {}
    )
    names = {r["id"]: r["name"] for r in locations}
    return render_page(
        template_name="pages/refill.html",
        rows=rows,
        locations=locations,
        names=names,
        source=source,
        target=target,
        quantities=quantities or {},
        barcodes=barcodes,
        scanners=scanners,
        mode=mode,
        edit=payload.get("edit"),
        conflict=conflict,
    )


@batches_bp.get("/einstellungen/nachfuellen")
@settings_admin_required
def refill():
    with closing(get_db()) as conn:
        mode = _refill_scanner(conn, booking_user()[0])
        if mode:
            payload = json.loads(mode["payload"])
            return _refill_view(conn, payload["source"], payload["target"], mode=mode)
        target = valid_location(conn, request.args.get("target", web_location(conn)["location_id"]))
        source = request.args.get("source")
        if source is None:
            source = next((r["id"] for r in active_locations(conn) if r["id"] != target), None)
        else:
            source = valid_location(conn, source)
        if source == target:
            abort(400)
        return _refill_view(conn, source, target)


@batches_bp.get("/einstellungen/nachfuellen/scanner")
@settings_admin_required
def refill_progress():
    with closing(get_db()) as conn:
        mode = _refill_scanner(conn, booking_user()[0])
        return jsonify(edit=json.loads(mode["payload"])["edit"] if mode else -1)


@batches_bp.post("/einstellungen/nachfuellen/scanner")
@settings_admin_required
def bind_refill():
    user_id = booking_user()[0]
    with transaction() as conn:
        mode = _refill_scanner(conn, user_id)
        if request.form.get("action") == "cancel":
            if mode and mode["token"] == request.form.get("mode_token"):
                conn.execute("DELETE FROM scan_modes WHERE token=?", (mode["token"],))
            return redirect(url_for("batches.refill"))
        if mode:
            abort(409)
        source = valid_location(conn, request.form.get("source"))
        target = valid_location(conn, request.form.get("target"))
        if source == target:
            abort(400)
        scanner = request.form.get("scanner", "")
        row = conn.execute(
            """SELECT standort_id FROM scanner_geraete WHERE scanner_id=?
            AND standort_id IN (?,?) AND aktiv=1""",
            (scanner, source, target),
        ).fetchone()
        items = selected_quantities(allow_empty=True)
        if not row or not start_mode(
            conn,
            scanner,
            "refill",
            browser_owner(),
            row[0],
            user_id,
            {"source": source, "target": target, "items": items, "edit": 0},
            int(time.time()) + 1800,
        ):
            abort(409)
    return redirect(url_for("batches.refill"))


@batches_bp.post("/einstellungen/nachfuellen")
@settings_admin_required
def refill_stock():
    quantities = selected_quantities()
    user_id, user_name = booking_user()
    with transaction() as conn:
        source = valid_location(conn, request.form.get("source"))
        target = valid_location(conn, request.form.get("target"))
        if source == target:
            abort(400)
        url = url_for("batches.refill", source=source, target=target)
        if not claim(conn, "refill"):
            return redirect(url)
        mode = _refill_scanner(conn, user_id)
        if mode or request.form.get("mode_token"):
            if not mode or mode["token"] != request.form.get("mode_token"):
                abort(409)
            payload = json.loads(mode["payload"])
            if (
                source != payload["source"]
                or target != payload["target"]
                or str(payload["edit"]) != request.form.get("edit")
                or not all("qty_" + pid in request.form for pid in payload["items"])
            ):
                abort(409)
        available = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT produkt_id,bestand FROM standort_bestaende WHERE standort_id=?", (source,)
            )
        }
        if any(available.get(pid, 0) < amount for pid, amount in quantities.items()):
            # Nothing has moved. Release the claim and show the original selection with fresh maxima.
            conn.rollback()
            return _refill_view(conn, source, target, quantities, mode, conflict=True), 409
        for pid, amount in quantities.items():
            transfer(conn, pid, source, target, amount, user_name, mode["scanner_id"] if mode else None)
        if mode:
            conn.execute("DELETE FROM scan_modes WHERE token=?", (mode["token"],))
    refresh_list()
    flash(translate("refill_saved", get_language()))
    return redirect(url)
