import logging
from contextlib import closing
from urllib.parse import urlsplit

import requests
from flask import Blueprint, has_app_context, has_request_context, jsonify, request

from database import DB
from translation import translate
from utils.db import get_db
from utils.notifications import decrypt_secret, encrypt_secret
from utils.storage.selection import Unavailable, lock


home_assistant_bp = Blueprint(
    "home_assistant",
    __name__,
)


def _message(key):
    language = request.cookies.get("lang", "") if has_request_context() else ""
    return translate(key, language)


def shopping_lock():
    return lock(f"{DB}.ha", exclusive=True, wait=10)


def _token(settings):
    encrypted = settings.get("ha_token_encrypted")
    return decrypt_secret(encrypted) if encrypted else settings.get("ha_token", "")


def save_connection(conn, url, token, *, clear=False, expected_url=None):
    """Keep the secret server-side and never reuse it on a different host."""
    stored = dict(conn.execute(
        """SELECT schluessel,wert FROM einstellungen
           WHERE schluessel IN ('ha_url','ha_token','ha_token_encrypted')"""
    ))
    old = stored.get("ha_url", "")
    if expected_url is not None and old != expected_url:
        raise ValueError("workflow_conflict")
    url = old if url is None else url.strip().rstrip("/")
    if url:
        try:
            parts = urlsplit(url)
            if (parts.scheme not in ("http", "https") or not parts.hostname or parts.port == 0
                    or parts.username is not None or parts.query or parts.fragment or any(x.isspace() for x in url)):
                raise ValueError
        except ValueError:
            raise ValueError("settings_invalid") from None
    if token and not token.isprintable():
        raise ValueError("settings_invalid")
    if old.rstrip("/") != url:
        if not (token or clear) and (stored.get("ha_token") or stored.get("ha_token_encrypted")):
            raise ValueError("ha_token_change_url")
        # A new HA instance has not received any of the previously tracked items.
        conn.execute("DELETE FROM ha_shopping_sync")
        conn.execute("DELETE FROM ha_location_sync")
    encrypted = stored.get("ha_token_encrypted", "")
    if clear:
        encrypted = ""
    elif token or (stored.get("ha_token") and not encrypted):
        encrypted = encrypt_secret(token or stored["ha_token"])
    conn.executemany(
        """INSERT INTO einstellungen(schluessel,wert) VALUES (?,?)
           ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert""",
        [("ha_url", url), ("ha_token_encrypted", encrypted), ("ha_token", "")],
    )


def _shopping_products(conn, separate):
    if separate:
        return conn.execute(
            """
            SELECT p.id, p.name, p.marke, p.verpackungsinfo, sb.bestand, sb.mindestbestand, sb.sollbestand,
                   CAST(p.id AS TEXT) || ':' || CAST(s.id AS TEXT) AS sync_key,
                   s.id AS location_id, s.name AS location_name
            FROM standort_bestaende sb
            JOIN produkte p ON p.id=sb.produkt_id
            JOIN standorte s ON s.id=sb.standort_id
            WHERE s.aktiv=1 AND sb.bestand <= sb.mindestbestand
              AND sb.sollbestand > sb.bestand
            ORDER BY s.name COLLATE NOCASE, p.name COLLATE NOCASE
            """
        ).fetchall()
    return conn.execute(
        """
        SELECT id, name, marke, verpackungsinfo, bestand, mindestbestand, sollbestand,
               CAST(id AS TEXT) AS sync_key, NULL AS location_id, NULL AS location_name
        FROM produkte
        WHERE bestand <= mindestbestand AND sollbestand > bestand
        ORDER BY name COLLATE NOCASE
        """
    ).fetchall()


def sync_home_assistant_shopping_list_data():
    """Serialize a read/send/record cycle across web and scanner processes."""
    try:
        lease = shopping_lock()
    except Unavailable:
        return {"success": False, "error": _message("error_home_assistant_sync_failed")}, 503
    with lease, closing(get_db()) as conn:
        return _sync(conn)


def _sync(conn):
    settings = dict(
        conn.execute(
            """
            SELECT schluessel, wert
            FROM einstellungen
            WHERE schluessel IN (
                'ha_einkaufsliste_aktiv',
                'ha_url',
                'ha_token',
                'ha_token_encrypted',
                'shopping_list_scope'
            )
            """
        ).fetchall()
    )

    enabled = str(settings.get("ha_einkaufsliste_aktiv", "")).lower() \
        in ("1", "true", "yes", "on")
    ha_url = settings.get("ha_url", "").rstrip("/")

    if not enabled:
        return {
            "success": False,
            "error": _message("error_integration_disabled"),
        }, 400

    ha_token = _token(settings)
    if not ha_url or not ha_token:
        return {
            "success": False,
            "error": _message("error_home_assistant_not_configured"),
        }, 400

    separate = settings.get("shopping_list_scope", "shared") == "separate"
    products = _shopping_products(conn, separate)
    # HA addresses entries by name. Keep the existing format for unique names.
    duplicates = {row[0] for row in conn.execute(
        "SELECT name FROM produkte GROUP BY name HAVING COUNT(*) > 1"
    )} if products else set()

    # Include the previous scope so its entries can be removed after a switch.
    tracked = dict(conn.execute("""
        SELECT CAST(produkt_id AS TEXT), item_name FROM ha_shopping_sync
        UNION ALL
        SELECT sync_key, item_name FROM ha_location_sync
    """))

    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }

    added = []
    removed = []
    unchanged = []

    def send(action, item_name):
        response = requests.post(
            f"{ha_url}/api/services/shopping_list/{action}",
            headers=headers,
            json={"name": item_name},
            timeout=10,
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.is_redirect is True:
            raise requests.RequestException("Unexpected shopping-list redirect")

    def remove_tracked_item(sync_key, item_name):
        send("remove_item", item_name)
        if ":" in sync_key:
            conn.execute("DELETE FROM ha_location_sync WHERE sync_key=?", (sync_key,))
        else:
            conn.execute("DELETE FROM ha_shopping_sync WHERE produkt_id=?", (sync_key,))
        conn.commit()
        removed.append(item_name)

    try:
        needed_keys = {product["sync_key"] for product in products}
        for sync_key, old_item in tracked.items():
            if sync_key not in needed_keys:
                remove_tracked_item(sync_key, old_item)

        for product in products:
            quantity = product["sollbestand"] - product["bestand"]
            prefix = f"[{product['location_name']}] " if separate else ""
            label = product["name"]
            if label in duplicates:
                label = " · ".join(filter(None, (label, product["marke"], product["verpackungsinfo"])))
                label += f" (#{product['id']})"
            item_name = f"{prefix}{quantity}x {label}"
            old_item = tracked.get(product["sync_key"])

            if old_item == item_name:
                unchanged.append(item_name)
                continue

            if old_item:
                remove_tracked_item(product["sync_key"], old_item)

            send("add_item", item_name)

            if separate:
                conn.execute(
                    "INSERT INTO ha_location_sync (sync_key,item_name) VALUES (?,?) ON CONFLICT(sync_key) DO UPDATE SET item_name=excluded.item_name",
                    (product["sync_key"], item_name),
                )
            else:
                conn.execute(
                    "INSERT INTO ha_shopping_sync (produkt_id,item_name) VALUES (?,?) ON CONFLICT(produkt_id) DO UPDATE SET item_name=excluded.item_name",
                    (product["id"], item_name),
                )
            conn.commit()
            added.append(item_name)

        conn.commit()

    except requests.RequestException as exc:
        conn.rollback()
        logger = (
            logging.getLogger("flask.app")
            if has_app_context()
            else logging.getLogger(__name__)
        )
        logger.warning(
            "Home-Assistant shopping-list sync failed: %s",
            exc,
        )
        return {
            "success": False,
            "error": _message("error_home_assistant_sync_failed"),
            "added": added,
            "removed": removed,
            "unchanged": unchanged,
        }, 502

    return {
        "success": True,
        "added": added,
        "removed": removed,
        "unchanged": unchanged,
    }


@home_assistant_bp.post("/api/home-assistant/shopping-list/sync")
def sync_home_assistant_shopping_list():
    return sync_home_assistant_shopping_list_data()


@home_assistant_bp.get("/api/home-assistant/shopping-list")
def api_home_assistant_shopping_list():
    """Return products that should be added to the Home Assistant shopping list."""
    with closing(get_db()) as conn:
        settings = dict(conn.execute(
            """SELECT schluessel,wert FROM einstellungen
               WHERE schluessel IN ('ha_einkaufsliste_aktiv', 'shopping_list_scope')"""
        ))
        enabled = settings.get("ha_einkaufsliste_aktiv", "").lower() in ("1", "true", "yes", "on")
        separate = settings.get("shopping_list_scope") == "separate"
        products = _shopping_products(conn, separate) if enabled else []

    items = []
    for product in products:
        item = {
            "product_id": product["id"],
            "name": product["name"],
            "brand": product["marke"],
            "stock": product["bestand"],
            "minimum_stock": product["mindestbestand"],
            "target_stock": product["sollbestand"],
            "quantity_needed": product["sollbestand"] - product["bestand"],
        }
        if separate:
            item.update(location_id=product["location_id"], location_name=product["location_name"])
        items.append(item)
    return jsonify({"enabled": enabled, "items": items})
