"""Receive open shopping-list lines together with their stock movements."""

from flask import abort

from location_inventory import adjust_location_stock, record_movement
from utils.money import (
    average_cents,
    normalize_currency,
    parse_optional_price_cents,
)
from utils.operations import positive
from utils.stock_dates import parse_date


def receive_lines(conn, lines, location_id, user):
    """Call inside the same immediate transaction as the idempotency claim."""
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        abort(400)
    seen = set()
    products = {}
    for line in lines:
        if not isinstance(line, dict):
            abort(400)
        item_id = positive(line.get("item_id"))
        product_id = positive(line.get("product_id"))
        planned = positive(line.get("expected"), 999)
        amount = positive(line.get("quantity"), planned)
        checked = line.get("checked", False)
        if item_id in seen or type(checked) is not bool:
            abort(400)
        seen.add(item_id)

        if product_id not in products:
            row = conn.execute(
                "SELECT id,name,bestand,preis_cent,waehrung FROM produkte WHERE id=?", (product_id,)
            ).fetchone()
            if not row:
                abort(409)
            products[product_id] = dict(row, value=row["bestand"] * row["preis_cent"],
                                        original_currency=row["waehrung"])
        product = products[product_id]
        try:
            day = parse_date(line.get("best_before"))
            raw_price = line.get("unit_price")
            if raw_price is not None and type(raw_price) not in (int, float, str):
                abort(400)
            price = parse_optional_price_cents(str(raw_price) if raw_price is not None else "")
            currency = normalize_currency(line.get("currency"), product["original_currency"])
        except ValueError:
            abort(400)
        # A missing price always means the price before this receipt, never
        # a rounded result from whichever line happened to be processed first.
        if price is None and currency != product["original_currency"]:
            abort(409)
        if product["bestand"] > 0 and currency != product["waehrung"]:
            abort(409)
        product["waehrung"] = currency
        product["value"] += amount * (product["preis_cent"] if price is None else price)
        product["bestand"] += amount

        # Keep the original quantity on completed lines, as the normal mobile checkbox does.
        remaining = planned - amount
        result = conn.execute(
            """UPDATE mobile_einkaufsliste
            SET menge=?,erledigt=?,aktualisiert_am=CURRENT_TIMESTAMP,
                received_at=CASE WHEN ?=0 THEN CURRENT_TIMESTAMP ELSE NULL END
            WHERE id=? AND erledigt=? AND menge=? AND received_at IS NULL""",
            (remaining or planned, int(remaining == 0), remaining, item_id, checked, planned),
        )
        if not result.rowcount:
            abort(409)
        change = adjust_location_stock(conn, product_id, amount, location_id, "", best_before=day)
        record_movement(conn, product, change, "Eingelagert", "shopping", user, price=price)

    # Round only once per product, after all lines have been accepted.
    for product in products.values():
        average = average_cents(product["value"], product["bestand"])
        if (average, product["waehrung"]) != (product["preis_cent"], product["original_currency"]):
            conn.execute(
                "UPDATE produkte SET preis_cent=?,waehrung=? WHERE id=?",
                (average, product["waehrung"], product["id"]),
            )
