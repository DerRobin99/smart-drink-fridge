import logging
from datetime import timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .const import DOMAIN, server_url


async def async_setup_entry(hass, entry, async_add_entities):
    host, port = entry.data[CONF_HOST], entry.data[CONF_PORT]
    base = server_url(host, port, entry.data.get("https", False))
    session = async_get_clientsession(hass)
    known_products = set()

    async def fetch_inventory():
        async with session.get(base / "api/products", timeout=10) as response:
            response.raise_for_status()
            products = (await response.json()).get("products", [])
        async with session.get(base / "api/stock", timeout=10) as response:
            response.raise_for_status()
            rows = (await response.json()).get("stock", [])
        return {product["id"]: product for product in products}, {
            row["product_id"]: row["stock"] for row in rows
        }

    coordinator = DataUpdateCoordinator(
        hass, logging.getLogger(__name__), name=DOMAIN,
        update_interval=timedelta(seconds=30), update_method=fetch_inventory,
    )
    await coordinator.async_config_entry_first_refresh()

    def add_new_products():
        if coordinator.last_update_success:
            products, _stock = coordinator.data
            additions = products.keys() - known_products
            known_products.update(additions)
            async_add_entities([
                SmartDrinkFridgeStockSensor(coordinator, host, port, base, products[product_id])
                for product_id in sorted(additions)
            ])

    entry.async_on_unload(coordinator.async_add_listener(add_new_products))
    add_new_products()


class SmartDrinkFridgeStockSensor(CoordinatorEntity, SensorEntity):
    """Stock sensor for one Smart Drink Fridge product."""

    _attr_native_unit_of_measurement = "Stück"
    _attr_icon = "mdi:bottle-soda"

    def __init__(self, coordinator, host, port, base, product):
        super().__init__(coordinator)
        self._product_id = product["id"]
        brand, name, packaging = (
            product.get("brand") or "", product.get("name") or f"Product {self._product_id}",
            product.get("packaging") or "",
        )
        self._attr_name = " ".join(part for part in (brand, name, packaging) if part)
        self._attr_unique_id = f"smart_drink_fridge_{host}_{port}_{self._product_id}_stock"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{host}:{port}")}, name="Smart Drink Fridge",
            manufacturer="Smart Drink Fridge", model="Smart Drink Fridge",
            configuration_url=str(base),
        )
        self._attr_extra_state_attributes = {
            "product_id": self._product_id, "brand": brand, "product": name, "packaging": packaging,
        }

    @property
    def native_value(self):
        return self.coordinator.data[1].get(self._product_id)
