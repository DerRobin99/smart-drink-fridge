import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from contextlib import closing

from flask import Blueprint, abort, redirect, request

from database import get_setting, get_settings, set_settings
from location_inventory import (
    recalculate_product_stock,
    record_inventory_correction,
    transfer,
)
from scanner_diagnostics import discover_local_scanners
from utils.auth import admin_required, current_user
from utils.db import get_db
from utils.operations import (
    REASONS,
    claim,
    correction_detail,
    positive,
    refresh_list,
    transaction,
    valid_location,
)
from utils.render import render_page
from utils.scan_state import mark_count
from utils.stock_dates import save_booking_dates, take_dates

locations_bp = Blueprint("locations", __name__)


def sync_local_scanners(conn):
    """Register fresh scanner heartbeats without overwriting user edits."""
    discovered = discover_local_scanners()
    if not discovered:
        return 0
    default_location = int(get_setting("default_location_id", "1"))
    if not conn.execute("SELECT 1 FROM standorte WHERE id=? AND aktiv=1", (default_location,)).fetchone():
        default_location = conn.execute(
            "SELECT id FROM standorte WHERE aktiv=1 ORDER BY id LIMIT 1"
        ).fetchone()[0]
    added = 0
    with conn:
        for scanner in discovered:
            existing = conn.execute(
                "SELECT id FROM scanner_geraete WHERE scanner_id=? COLLATE NOCASE",
                (scanner["scanner_id"],),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE scanner_geraete SET letzte_lokale_erkennung=datetime(?, 'unixepoch'), letzter_kontakt=datetime(?, 'unixepoch') WHERE id=?",
                    (scanner["updated_at"], scanner["updated_at"], existing[0]),
                )
                continue
            digest = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
            conn.execute(
                """INSERT INTO scanner_geraete
                   (scanner_id, name, standort_id, api_token_hash, lokal_erkannt,
                    letzte_lokale_erkennung, letzter_kontakt)
                   VALUES (?, ?, ?, ?, 1, datetime(?, 'unixepoch'), datetime(?, 'unixepoch'))""",
                (
                    scanner["scanner_id"],
                    scanner["name"],
                    default_location,
                    digest,
                    scanner["updated_at"],
                    scanner["updated_at"],
                ),
            )
            added += 1
    return added


def _data():
    with closing(get_db()) as conn:
        sync_local_scanners(conn)
        locations = conn.execute(
            "SELECT * FROM standorte WHERE aktiv=1 ORDER BY name COLLATE NOCASE"
        ).fetchall()
        scanners = conn.execute(
            """SELECT sg.*, s.name AS location_name FROM scanner_geraete sg
               JOIN standorte s ON s.id=sg.standort_id ORDER BY sg.name COLLATE NOCASE"""
        ).fetchall()
        pending_scanners = conn.execute(
            "SELECT * FROM scanner_kopplungsanfragen WHERE status='pending' ORDER BY angefragt_am"
        ).fetchall()
        products = conn.execute(
            "SELECT id, name, marke, verpackungsinfo FROM produkte ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
        # Missing pairs have zero stock and inherit the product defaults until first use.
        stocks = conn.execute(
            """
            SELECT p.id AS produkt_id, s.id AS standort_id, p.name, p.marke, p.verpackungsinfo,
                   s.name AS location_name, COALESCE(sb.bestand,0) AS bestand,
                   COALESCE(sb.mindestbestand,p.mindestbestand) AS mindestbestand,
                   COALESCE(sb.sollbestand,p.sollbestand) AS sollbestand,
                   (SELECT MIN(best_before) FROM stock_dates d
                    WHERE d.product_id=p.id AND d.location_id=s.id) AS next_date
            FROM produkte p CROSS JOIN standorte s
            LEFT JOIN standort_bestaende sb ON sb.produkt_id=p.id AND sb.standort_id=s.id
            WHERE s.aktiv=1 ORDER BY p.name COLLATE NOCASE, p.id, s.name COLLATE NOCASE
            """
        ).fetchall()
    return locations, scanners, pending_scanners, products, stocks


def _render(token=None):
    locations, scanners, pending_scanners, products, stocks = _data()
    settings = get_settings({"default_location_id": "1", "shopping_list_scope": "shared"})
    return render_page(
        template_name="pages/locations.html",
        locations=locations,
        scanners=scanners,
        pending_scanners=pending_scanners,
        products=products,
        stocks=stocks,
        reasons=REASONS,
        token=token,
        default_location=settings["default_location_id"],
        shopping_scope=settings["shopping_list_scope"],
    )


@locations_bp.get("/einstellungen/standorte")
@admin_required
def locations_page():
    return _render()


@locations_bp.post("/einstellungen/standorte/anlegen")
@admin_required
def create_location():
    name = request.form.get("name", "").strip()
    if not name or len(name) > 100:
        abort(400)
    try:
        with transaction() as conn:
            cursor = conn.execute("INSERT INTO standorte (name) VALUES (?)", (name,))
            conn.execute(
                "INSERT INTO standort_bestaende (produkt_id, standort_id, bestand, mindestbestand, sollbestand) SELECT id, ?, 0, mindestbestand, sollbestand FROM produkte",
                (cursor.lastrowid,),
            )
    except sqlite3.IntegrityError:
        abort(409)
    return redirect("/einstellungen/standorte")


@locations_bp.post("/einstellungen/standorte/config")
@admin_required
def location_config():
    location_id = _form_int("default_location_id", "1")
    scope = request.form.get("shopping_list_scope", "shared")
    if scope not in {"shared", "separate"}:
        abort(400)
    with closing(get_db()) as conn:
        valid_location(conn, location_id)
    set_settings({"default_location_id": location_id, "shopping_list_scope": scope})
    return redirect("/einstellungen/standorte")


@locations_bp.post("/einstellungen/scanner/anlegen")
@admin_required
def create_scanner():
    name = request.form.get("name", "").strip()
    scanner_id = request.form.get("scanner_id", "").strip()
    location_id = _form_int("location_id", "0")
    if not name or len(name) > 100 or not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", scanner_id):
        abort(400)
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    try:
        with transaction() as conn:
            valid_location(conn, location_id)
            conn.execute(
                "INSERT INTO scanner_geraete (scanner_id, name, standort_id, api_token_hash) VALUES (?, ?, ?, ?)",
                (scanner_id, name, location_id, digest),
            )
    except sqlite3.IntegrityError:
        abort(409)
    return _render(token=token)


@locations_bp.post("/einstellungen/scanner/<int:scanner_db_id>/bearbeiten")
@admin_required
def edit_scanner(scanner_db_id):
    name = request.form.get("name", "").strip()
    location_id = _form_int("location_id", "0")
    active = _form_int("active", "1")
    if not name or len(name) > 100 or active not in {0, 1}:
        abort(400)
    with transaction() as conn:
        updated = conn.execute(
            """UPDATE scanner_geraete SET name=?, standort_id=?, aktiv=?
               WHERE id=? AND EXISTS (SELECT 1 FROM standorte WHERE id=? AND aktiv=1)""",
            (name, location_id, active, positive(scanner_db_id), location_id),
        )
        if not updated.rowcount:
            abort(404)
    return redirect("/einstellungen/standorte")


@locations_bp.post("/einstellungen/scanner/kopplung/<scanner_id>/bestaetigen")
@admin_required
def approve_scanner_pairing(scanner_id):
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", scanner_id):
        abort(400)
    location_id = _form_int("location_id", "0")
    try:
        with transaction() as conn:
            pairing = conn.execute(
                "SELECT * FROM scanner_kopplungsanfragen WHERE scanner_id=? AND status='pending'",
                (scanner_id,),
            ).fetchone()
            location = conn.execute(
                "SELECT 1 FROM standorte WHERE id=? AND aktiv=1", (location_id,)
            ).fetchone()
            if not pairing or not location:
                abort(404)
            scanner_id = pairing["scanner_id"]
            token = (
                base64.urlsafe_b64encode(
                    hmac.new(
                        os.environ["SECRET_KEY"].encode(),
                        f"{scanner_id}:{pairing['secret_hash']}".encode(),
                        hashlib.sha256,
                    ).digest()
                )
                .decode()
                .rstrip("=")
            )
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            conn.execute(
                "INSERT INTO scanner_geraete (scanner_id,name,standort_id,api_token_hash) VALUES (?,?,?,?)",
                (scanner_id, pairing["name"], location_id, token_hash),
            )
            conn.execute(
                "UPDATE scanner_kopplungsanfragen SET status='approved',bestaetigt_am=CURRENT_TIMESTAMP WHERE scanner_id=?",
                (scanner_id,),
            )
    except sqlite3.IntegrityError:
        abort(409)
    return redirect("/einstellungen/standorte")


def _form_int(name, default=None):
    return positive(request.form.get(name, default), minimum=0)


def _ensure_stock(conn, product_id, location_id):
    valid = conn.execute(
        """SELECT 1 FROM produkte CROSS JOIN standorte
           WHERE produkte.id=? AND standorte.id=? AND standorte.aktiv=1""",
        (product_id, location_id),
    ).fetchone()
    if not valid:
        abort(400)
    conn.execute(
        """INSERT OR IGNORE INTO standort_bestaende (produkt_id, standort_id, mindestbestand, sollbestand)
           SELECT id, ?, mindestbestand, sollbestand FROM produkte WHERE id=?""",
        (location_id, product_id),
    )


@locations_bp.post("/einstellungen/standorte/bestand")
@admin_required
def update_location_stock():
    product_id = _form_int("product_id")
    location_id = _form_int("location_id")
    stock = _form_int("stock")
    minimum = _form_int("minimum")
    target = _form_int("target")
    if not all(0 <= value <= 1_000_000 for value in (stock, minimum, target)):
        abort(400)
    user = current_user()
    with transaction() as conn:
        if "request_id" in request.form and not claim(conn, "stock-by-location"):
            return redirect("/einstellungen/standorte")
        _ensure_stock(conn, product_id, location_id)
        before, old_minimum, old_target = conn.execute(
            """SELECT bestand, mindestbestand, sollbestand FROM standort_bestaende
               WHERE produkt_id=? AND standort_id=?""",
            (product_id, location_id),
        ).fetchone()
        for field, value in (
            ("expected", before),
            ("expected_minimum", old_minimum),
            ("expected_target", old_target),
        ):
            if field in request.form and _form_int(field) != value:
                abort(409)
        if stock == before:
            mark_count(conn, location_id, product_id)
        if stock < before:
            dates = take_dates(conn, product_id, location_id, before, before - stock)
        conn.execute(
            "UPDATE standort_bestaende SET bestand=?, mindestbestand=?, sollbestand=? WHERE produkt_id=? AND standort_id=?",
            (stock, minimum, target, product_id, location_id),
        )
        recalculate_product_stock(conn, product_id)
        booking = record_inventory_correction(
            conn, product_id, location_id, before, stock, user["id"], user["name"]
        )
        if stock < before:
            save_booking_dates(conn, booking, dates)
            correction_detail(
                conn, booking, stock - before, request.form.get("reason"), request.form.get("note", "")
            )
    refresh_list()
    return redirect("/einstellungen/standorte")


@locations_bp.post("/einstellungen/standorte/umlagern")
@admin_required
def transfer_stock():
    product_id = _form_int("product_id")
    source = _form_int("from_location_id")
    target = _form_int("to_location_id")
    quantity = _form_int("quantity")
    if source == target or not 1 <= quantity <= 1_000_000:
        abort(400)
    user = current_user()
    with transaction() as conn:
        if "request_id" in request.form and not claim(conn, "transfer"):
            return redirect("/einstellungen/standorte")
        _ensure_stock(conn, product_id, source)
        _ensure_stock(conn, product_id, target)
        try:
            transfer(conn, product_id, source, target, quantity, user["name"])
        except ValueError:
            abort(409)
    refresh_list()
    return redirect("/einstellungen/standorte")
