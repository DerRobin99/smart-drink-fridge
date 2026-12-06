import logging

import requests
from flask import Blueprint, has_app_context, has_request_context, jsonify, request

from translation import translate
from utils.db import get_db



home_assistant_bp = Blueprint(
    "home_assistant",
    __name__,
)


def _message(key):
    language = request.cookies.get("lang", "") if has_request_context() else ""
    return translate(key, language)




def sync_home_assistant_shopping_list_data():
    """Add missing products to the Home Assistant shopping list."""
    conn = get_db()

    settings = dict(
        conn.execute(
            """
            SELECT schluessel, wert
            FROM einstellungen
            WHERE schluessel IN (
                'ha_einkaufsliste_aktiv',
                'ha_url',
                'ha_token',
                'shopping_list_scope'
            )
            """
        ).fetchall()
    )

    enabled = str(settings.get("ha_einkaufsliste_aktiv", "")).lower() \
        in ("1", "true", "yes", "on")
    ha_url = settings.get("ha_url", "").rstrip("/")
    ha_token = settings.get("ha_token", "")

    if not enabled:
        conn.close()
        return {
            "success": False,
            "error": _message("error_integration_disabled"),
        }, 400

    if not ha_url or not ha_token:
        conn.close()
        return {
            "success": False,
            "error": _message("error_home_assistant_not_configured"),
        }, 400

    separate = settings.get("shopping_list_scope", "shared") == "separate"
    if separate:
        products = conn.execute(
            """
            SELECT p.id, p.name, sb.bestand, sb.mindestbestand, sb.sollbestand,
                   CAST(p.id AS TEXT) || ':' || CAST(s.id AS TEXT) AS sync_key,
                   s.name AS location_name
            FROM standort_bestaende sb
            JOIN produkte p ON p.id=sb.produkt_id
            JOIN standorte s ON s.id=sb.standort_id
            WHERE s.aktiv=1 AND sb.bestand <= sb.mindestbestand
              AND sb.sollbestand > sb.bestand
            ORDER BY s.name COLLATE NOCASE, p.name COLLATE NOCASE
            """
        ).fetchall()
        tracked = {
            row["sync_key"]: row["item_name"]
            for row in conn.execute("SELECT sync_key, item_name FROM ha_location_sync")
        }
    else:
        products = conn.execute(
            """
            SELECT id, name, bestand, mindestbestand, sollbestand,
                   CAST(id AS TEXT) AS sync_key, NULL AS location_name
            FROM produkte
            WHERE bestand <= mindestbestand AND sollbestand > bestand
            ORDER BY name COLLATE NOCASE
            """
        ).fetchall()
        tracked = {
            str(row["produkt_id"]): row["item_name"]
            for row in conn.execute("SELECT produkt_id, item_name FROM ha_shopping_sync")
        }

    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }

    added = []
    removed = []
    unchanged = []

    try:
        needed_product_ids = {product["sync_key"] for product in products}

        for sync_key, old_item in list(tracked.items()):
            if sync_key not in needed_product_ids:
                response = requests.post(
                    f"{ha_url}/api/services/shopping_list/remove_item",
                    headers=headers,
                    json={"name": old_item},
                    timeout=10,
                )
                response.raise_for_status()

                if separate:
                    conn.execute("DELETE FROM ha_location_sync WHERE sync_key=?", (sync_key,))
                else:
                    conn.execute("DELETE FROM ha_shopping_sync WHERE produkt_id=?", (int(sync_key),))
                conn.commit()
                removed.append(old_item)

        for product in products:
            quantity = product["sollbestand"] - product["bestand"]
            prefix = f"[{product['location_name']}] " if separate else ""
            item_name = f"{prefix}{quantity}x {product['name']}"
            old_item = tracked.get(product["sync_key"])

            if old_item == item_name:
                unchanged.append(item_name)
                continue

            if old_item:
                response = requests.post(
                    f"{ha_url}/api/services/shopping_list/remove_item",
                    headers=headers,
                    json={"name": old_item},
                    timeout=10,
                )
                response.raise_for_status()
                if separate:
                    conn.execute("DELETE FROM ha_location_sync WHERE sync_key=?", (product["sync_key"],))
                else:
                    conn.execute("DELETE FROM ha_shopping_sync WHERE produkt_id=?", (product["id"],))
                conn.commit()
                removed.append(old_item)

            response = requests.post(
                f"{ha_url}/api/services/shopping_list/add_item",
                headers=headers,
                json={"name": item_name},
                timeout=10,
            )
            response.raise_for_status()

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
        conn.close()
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

    conn.close()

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
    conn = get_db()

    setting = conn.execute(
        """
        SELECT wert
        FROM einstellungen
        WHERE schluessel = 'ha_einkaufsliste_aktiv'
        """
    ).fetchone()

    enabled = bool(
        setting
        and str(setting["wert"]).lower()
        in ("1", "true", "yes", "on")
    )

    items = []

    if enabled:
        products = conn.execute(
            """
            SELECT
                id,
                name,
                marke,
                bestand,
                mindestbestand,
                sollbestand
            FROM produkte
            WHERE bestand <= mindestbestand
              AND sollbestand > bestand
            ORDER BY name COLLATE NOCASE
            """
        ).fetchall()

        for product in products:
            items.append(
                {
                    "product_id": product["id"],
                    "name": product["name"],
                    "brand": product["marke"],
                    "stock": product["bestand"],
                    "minimum_stock": product["mindestbestand"],
                    "target_stock": product["sollbestand"],
                    "quantity_needed": (
                        product["sollbestand"]
                        - product["bestand"]
                    ),
                }
            )

    conn.close()

    return jsonify(
        {
            "enabled": enabled,
            "items": items,
        }
    )
