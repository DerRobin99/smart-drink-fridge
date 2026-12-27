import re
from functools import lru_cache

from flask import current_app, render_template, request

from database import get_settings
from utils.auth import accounts_enabled, current_user
from utils.csrf import protect_forms
from utils.money import CURRENCY_CHOICES, currency_symbol
from utils.operations import browser_owner, request_id
from utils.stock_dates import date_status

_get_language_callback = None
_translations = {}
_current_version = ""


def configure_rendering(
    get_language_callback,
    translations,
    current_version,
):
    global _get_language_callback
    global _translations
    global _current_version

    _get_language_callback = get_language_callback
    _translations = translations
    _current_version = current_version


def get_language():
    if _get_language_callback is None:
        raise RuntimeError("Rendering wurde noch nicht konfiguriert.")

    return _get_language_callback()


HTML_START = '{% include "fragments/page_start.html" %}\n'


@lru_cache(maxsize=64)
def _compiled_template(environment, source):
    """Cache compilation only; user, language and stock are rendered per request."""
    return environment.from_string(source)


BOOKING_ACTION_KEYS = {
    "Anfangsbestand": "booking_initial_stock",
    "Ausgebucht": "remove",
    "Checkout": "checkout",
    "Eingelagert": "booking_stocked",
    "Manuell eingelagert": "booking_stocked",
    "Manuell entnommen": "booking_removed_manually",
    "Scanner-Buchung storniert": "booking_scanner_undone",
    "Bestandskorrektur": "stock_correction",
}


def product_label(product):
    """Distinguish drinks that share a name but have a different brand or size."""
    return " · ".join(filter(None, (product["name"], product["marke"], product["verpackungsinfo"])))


def render_page(template=None, *, template_name=None, **context):
    lang = get_language()
    browser_owner()
    if "request_id" not in context:
        context["request_id"] = request_id()
    context["lang"] = lang
    context["current_version"] = _current_version
    context["current_path"] = request.path

    settings = get_settings({
        "theme_accent": "#38bdf8",
        "benutzerkonten_aktiv": "0",
        "checkout_mode_enabled": "0",
        "default_currency": "EUR",
    })
    theme_accent = settings["theme_accent"]
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", theme_accent):
        theme_accent = "#38bdf8"
    accounts_active = accounts_enabled(settings["benutzerkonten_aktiv"])
    context["theme_accent"] = theme_accent
    context["accounts_enabled"] = accounts_active
    context["checkout_enabled"] = accounts_active and settings["checkout_mode_enabled"].lower() in {
        "1", "true", "yes", "on"
    }
    context["current_user"] = current_user(accounts_active=accounts_active)
    context["currency_choices"] = CURRENCY_CHOICES
    context["default_currency"] = settings["default_currency"]
    labels = _translations.get(lang, {})

    def booking_action(action):
        key = BOOKING_ACTION_KEYS.get(action)

        if not key:
            return action

        return labels.get(key, action)

    context["booking_action"] = booking_action
    context["product_label"] = product_label

    def format_money(cents, currency):
        if cents is None:
            return "—"

        cents = int(cents)
        sign = "-" if cents < 0 else ""
        absolute = abs(cents)
        separator = "," if lang in ("de", "fr") else "."

        code = currency or "EUR"
        symbol = currency_symbol(code)
        return (
            f"{sign}{symbol} "
            f"{absolute // 100}{separator}{absolute % 100:02d}"
        )

    def format_day(day):
        if lang in {"de", "de-ch"} and day:
            return ".".join(reversed(day.split("-")))
        return day

    context["date_status"] = date_status
    context["format_day"] = format_day
    context["format_money"] = format_money

    if template_name is None:
        template_name = _compiled_template(current_app.jinja_env, template)
    html = render_template(template_name, t=lambda key: labels.get(key, key), **context)

    return protect_forms(html)
