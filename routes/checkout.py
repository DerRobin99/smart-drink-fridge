"""One-tap checkout and atomic mixed baskets, optionally filled by a scanner."""

import json
import time
from contextlib import closing

from flask import Blueprint, abort, flash, jsonify, redirect, request

from database import get_setting
from location_inventory import adjust_location_stock, record_movement
from translation import translate
from utils.auth import accounts_enabled, current_user
from utils.db import get_db
from utils.operations import (
    active_locations,
    browser_owner,
    claim,
    refresh_list,
    selected_quantities,
    transaction,
    web_location,
)
from utils.render import get_language, render_page
from utils.scan_state import cart_user_matches, end_cart, scanner_login, start_mode

checkout_bp = Blueprint("checkout", __name__)


def checkout_enabled():
    return accounts_enabled() and get_setting("checkout_mode_enabled", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _t(key):
    return translate(key, get_language())


def _cart(conn, user):
    return conn.execute(
        """SELECT * FROM scan_modes WHERE owner=? AND user_id=?
        AND mode='cart' AND expires_at>?""",
        (browser_owner(), user["id"], int(time.time())),
    ).fetchone()


@checkout_bp.get("/checkout")
def checkout():
    if not checkout_enabled():
        return redirect("/")
    user = current_user()
    if user is None:
        return redirect("/anmelden?next=/checkout")
    with closing(get_db()) as conn:
        location = web_location(conn)
        locations = active_locations(conn)
        products = conn.execute(
            """SELECT p.id,p.name,p.marke,p.verpackungsinfo,COALESCE(s.bestand,0) AS bestand,
            COALESCE(s.mindestbestand,p.mindestbestand) AS mindestbestand,
            (SELECT MIN(best_before) FROM stock_dates WHERE product_id=p.id AND location_id=s.standort_id) AS next_date
            FROM produkte p LEFT JOIN standort_bestaende s ON s.produkt_id=p.id AND s.standort_id=?
            WHERE p.bestand>0 OR s.bestand>0
            ORDER BY COALESCE(s.bestand,0)=0,p.name COLLATE NOCASE""",
            (location["location_id"],),
        ).fetchall()
        scanners = conn.execute(
            "SELECT scanner_id,name FROM scanner_geraete WHERE aktiv=1 AND standort_id=?",
            (location["location_id"],),
        ).fetchall()
        cart = _cart(conn, user)
        payload = json.loads(cart["payload"]) if cart else {}
        if cart and (
            cart["location_id"] != location["location_id"]
            or not cart_user_matches(conn, cart)
            or not set(payload["items"]).issubset({str(p["id"]) for p in products})
        ):
            with conn:
                end_cart(conn, cart)
            cart, payload = None, {}
            flash(_t("workflow_conflict"), "error")
    return render_page(
        template_name="pages/checkout.html",
        products=products,
        locations=locations,
        booking_location=location,
        basket=bool(cart) or request.args.get("basket") == "1",
        cart=cart,
        items=payload.get("items", {}),
        edit=payload.get("edit"),
        scanners=scanners,
    )


@checkout_bp.post("/checkout/scanner")
def scanner_cart():
    user = current_user()
    if not checkout_enabled() or not user:
        abort(403)
    with transaction() as conn:
        cart = _cart(conn, user)
        if request.form.get("action") == "cancel":
            if cart and cart["token"] == request.form.get("cart"):
                end_cart(conn, cart)
            return redirect("/checkout")
        if cart:
            abort(409)
        location = web_location(conn, check_form=True)
        scanner = request.form.get("scanner", "")
        active = scanner_login(conn, scanner)
        if not active or active[0] != user["id"]:
            flash(_t("cart_login"), "error")
        else:
            token = start_mode(
                conn,
                scanner,
                "cart",
                browser_owner(),
                location["location_id"],
                user["id"],
                {"items": {}, "edit": 0, "session_end": active[1]},
                active[1],
            )
            if not token:
                abort(409)
    return redirect("/checkout?basket=1")


@checkout_bp.get("/checkout/scanner")
def scanner_progress():
    user = current_user()
    if not checkout_enabled() or not user:
        abort(403)
    with closing(get_db()) as conn:
        cart = _cart(conn, user)
        if not cart or not cart_user_matches(conn, cart):
            return jsonify(edit=-1)
        return jsonify(edit=json.loads(cart["payload"])["edit"])


def checkout_items(conn, items, location, user, scanner_id=""):
    for product_id, amount in items.items():
        product = conn.execute("SELECT * FROM produkte WHERE id=?", (product_id,)).fetchone()
        if not product:
            raise ValueError("unavailable product")
        change = adjust_location_stock(conn, product_id, -amount, location, scanner_id)
        record_movement(conn, product, change, "Checkout", "checkout", user)


@checkout_bp.post("/checkout/remove")
@checkout_bp.post("/checkout/cart")
def checkout_remove():
    user = current_user()
    if not checkout_enabled() or not user:
        return redirect("/anmelden?next=/checkout")
    mixed = request.path == "/checkout/cart"
    if mixed:
        items = selected_quantities(100)
    else:
        try:
            product_id = int(request.form.get("product_id", "0"))
            amount = int(request.form.get("quantity", "1"))
        except ValueError:
            return redirect("/checkout")
        if not (1 <= product_id < 2**63 and 1 <= amount <= 100):
            return redirect("/checkout")
        items = {product_id: amount}
    try:
        with transaction() as conn:
            if (mixed or "request_id" in request.form) and not claim(conn, "checkout"):
                return redirect("/checkout")
            location = web_location(conn, check_form=True)
            cart = _cart(conn, user)
            if cart or request.form.get("cart"):
                if not (
                    mixed
                    and cart
                    and cart["token"] == request.form.get("cart")
                    and cart["location_id"] == location["location_id"]
                    and cart_user_matches(conn, cart)
                    and str(json.loads(cart["payload"])["edit"]) == request.form.get("edit")
                    and all("qty_" + pid in request.form for pid in json.loads(cart["payload"])["items"])
                ):
                    abort(409)
            checkout_items(
                conn,
                items,
                location["location_id"],
                (user["id"], user["name"]),
                cart["scanner_id"] if cart else "",
            )
            if cart:
                end_cart(conn, cart)
    except ValueError:
        flash(_t("not_enough_stock"), "error")
        return redirect("/checkout?basket=1" if mixed else "/checkout")
    refresh_list()
    flash(_t("checkout_booking_saved"), "success")
    return redirect("/checkout")
