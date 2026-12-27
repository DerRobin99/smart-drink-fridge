"""Shared validation and transactional helpers for inventory workflows."""

import hashlib
import json
import secrets
from contextlib import closing, contextmanager

from flask import abort, current_app, request, session

from routes.home_assistant import sync_home_assistant_shopping_list_data
from utils.db import get_db


@contextmanager
def transaction():
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def positive(value, maximum=2**63 - 1, minimum=1):
    if type(value) not in (str, int) or (isinstance(value, str) and not value.isdecimal()):
        abort(400)
    try:
        n = int(value)
    except ValueError:
        abort(400)
    if not minimum <= n <= maximum:
        abort(400)
    return n


def quantity(value):
    return positive(value, 1_000_000)


def check_expected(row, *fields):
    """Compare the original form values while holding the write transaction."""
    for field in fields:
        key = "expected_" + field
        if key in request.form and request.form[key] != str(row[field]):
            abort(409)


def request_id():
    return secrets.token_urlsafe(24)


def browser_owner():
    return session.setdefault("operation_owner", request_id())


def claim(conn, kind, owner=None, token=None, *, payload=None):
    """Claim once in the same transaction as the mutation, rolling back on failure."""
    owner = owner or browser_owner()
    if token is None:
        token = request.form.get("request_id")
    if not isinstance(token, str) or not 1 <= len(token.strip()) <= 100:
        abort(400)
    if payload is None:
        payload = {key: values for key, values in request.form.lists()
                   if key not in {"request_id", "csrf_token", "next"}}
    encoded = json.dumps([request.path, payload], sort_keys=True, separators=(",", ":")).encode()
    operation = f"{kind}:{hashlib.sha256(encoded).hexdigest()}"
    existing = conn.execute(
        "SELECT owner,kind FROM completed_operations WHERE request_id=?", (token,)
    ).fetchone()
    if existing:
        # Older operations carry only their kind. Never replay a known write.
        if existing["owner"] != owner or existing["kind"] not in (operation, kind):
            abort(409)
        return False
    conn.execute(
        "INSERT INTO completed_operations(request_id,owner,kind) VALUES (?,?,?)", (token, owner, operation)
    )
    return True


def refresh_list():
    try:
        sync_home_assistant_shopping_list_data()
    except Exception:
        current_app.logger.warning("Home Assistant shopping list could not be updated")


def active_locations(conn):
    return conn.execute("SELECT id,name FROM standorte WHERE aktiv=1 ORDER BY name COLLATE NOCASE").fetchall()


def valid_location(conn, value):
    location_id = positive(value)
    if not conn.execute("SELECT 1 FROM standorte WHERE id=? AND aktiv=1", (location_id,)).fetchone():
        abort(400)
    return location_id


def web_location(conn, *, check_form=False):
    """The terminal choice survives checkout sign-outs. Never change the global setting."""
    from location_inventory import resolve_location

    raw = request.cookies.get("fridge_location", "")
    try:
        selected = int(raw) if raw else None
        if selected is not None and not 1 <= selected < 2**63:
            raise ValueError("invalid device location")
        location = resolve_location(conn, scanner_id="", location_id=selected)
    except ValueError:
        if check_form and "booking_location" not in request.form:
            abort(409)
        location = resolve_location(conn, scanner_id="")
    if (
        check_form
        and "booking_location" in request.form
        and positive(request.form["booking_location"]) != location["location_id"]
    ):
        abort(409)
    return location


LOSS_REASONS = ("breakage", "spoiled", "spill", "damaged", "missing")
REASONS = (*LOSS_REASONS, "forgotten", "other_reason")


def correction_detail(conn, booking_id, delta, reason, note):
    reason = reason or "missing"
    if reason not in REASONS or len(note) > 250 or delta >= 0:
        abort(400)
    conn.execute("INSERT INTO correction_reasons VALUES(?,?,?)", (booking_id, reason, note.strip()))


def selected_quantities(maximum=1_000_000, *, allow_empty=False):
    result = {}
    for key in request.form:
        if not key.startswith("qty_"):
            continue
        product_id = positive(key[4:])
        if len(request.form.getlist(key)) != 1 or product_id in result:
            abort(400)
        amount = positive(request.form[key] or 0, maximum, 0)
        if amount:
            result[product_id] = amount
    if not result and not allow_empty:
        abort(400)
    return result
