import hmac
import os
import re
from contextlib import closing

from flask import Blueprint, abort, flash, jsonify, redirect, request
from translation import LANGUAGE_NAMES, language_display_name, translate
from utils.render import get_language

from backup import BACKUP_FREQUENCIES, backup_schedule, configured_backup_dir, list_backups
from database import DB, get_setting, get_settings, set_settings
from utils.storage.selection import current as current_database
from routes.home_assistant import save_connection, shopping_lock
from utils.auth import accounts_enabled, current_user
from utils.db import get_db
from utils.system_status import get_system_status
from utils.notifications import (
    PUSHOVER_EVENTS,
    pushover_configured,
    save_pushover_credentials,
    send_pushover,
)
from utils.money import CURRENCY_CHOICES, normalize_currency
from werkzeug.security import check_password_hash
from host_control import request_host_action
from docker_update import (
    docker_update_available,
    docker_update_in_progress,
    docker_update_status,
    start_docker_update,
)


def create_settings_blueprint(
    render_page,
    available_languages,
    get_update_info,
    current_version,
):
    settings_bp = Blueprint("settings", __name__)

    def require_settings_admin():
        if not accounts_enabled():
            return
        user = current_user()
        if user is None or user["rolle"] != "admin":
            abort(403)

    def verify_control_password(password):
        user = current_user()
        if accounts_enabled():
            if user is None or user["rolle"] != "admin":
                return False
            conn = get_db()
            row = conn.execute(
                "SELECT password_hash FROM benutzer WHERE id = ?",
                (user["id"],),
            ).fetchone()
            conn.close()
            return bool(row and check_password_hash(row["password_hash"], password))
        expected = os.environ.get("STORNO_PASSWORT", "")
        return bool(expected and hmac.compare_digest(expected.encode(), password.encode()))

    @settings_bp.route("/einstellungen", methods=["GET", "POST"])
    def einstellungen():
        require_settings_admin()
        conn = get_db()

        if request.method == "POST":
            enabled = (
                "1"
                if request.form.get("ha_einkaufsliste_aktiv") == "on"
                else "0"
            )
            ha_url = request.form.get("ha_url")
            ha_token = request.form.get("ha_token", "").strip()
            clear_ha = request.form.get("clear_ha_token") == "1"
            if clear_ha:
                enabled = "0"

            show_empty_products = (
                "1"
                if request.form.get("show_empty_products") == "on"
                else "0"
            )
            checkout_mode_enabled = (
                "1" if request.form.get("checkout_mode_enabled") == "on" else "0"
            )
            host_control_enabled = (
                "1" if request.form.get("host_control_enabled") == "on" else "0"
            )
            display_show_user = (
                "1" if request.form.get("display_show_user") == "on" else "0"
            )
            display_show_booking = (
                "1" if request.form.get("display_show_booking") == "on" else "0"
            )
            display_show_inventory = (
                "1" if request.form.get("display_show_inventory") == "on" else "0"
            )
            try:
                default_currency = normalize_currency(
                    request.form.get("default_currency"), "EUR"
                )
                display_rotate_seconds = min(120, max(3, int(
                    request.form.get("display_rotate_seconds", "10")
                )))
            except (TypeError, ValueError):
                flash(translate("settings_invalid", get_language()), "error")
                conn.close()
                return redirect("/einstellungen")
            accent_color = request.form.get(
                "theme_accent",
                "#38bdf8",
            ).strip()
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent_color):
                accent_color = "#38bdf8"

            backup_enabled = (
                "1" if request.form.get("backup_enabled") == "on" else "0"
            )
            backup_frequency = request.form.get("backup_frequency", "daily")
            if backup_frequency not in BACKUP_FREQUENCIES:
                backup_frequency = "daily"
            backup_time = request.form.get("backup_time", "03:00")
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", backup_time):
                backup_time = "03:00"
            try:
                backup_weekday = min(6, max(0, int(
                    request.form.get("backup_weekday", "0")
                )))
                backup_max_backups = min(365, max(1, int(
                    request.form.get("backup_max_backups", "30")
                )))
                backup_max_age_days = min(3650, max(0, int(
                    request.form.get("backup_max_age_days", "90")
                )))
            except ValueError:
                flash(translate("backup_settings_invalid", get_language()), "error")
                conn.close()
                return redirect("/einstellungen#backup")

            try:
                with closing(conn), shopping_lock(), conn:
                    conn.execute("BEGIN IMMEDIATE")
                    save_connection(conn, ha_url, ha_token, clear=clear_ha,
                                    expected_url=request.form.get("expected_ha_url"))
                    conn.executemany(
                        """
                        INSERT INTO einstellungen (schluessel, wert)
                        VALUES (?, ?)
                        ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert
                        """,
                        [
                            ("ha_einkaufsliste_aktiv", enabled),
                            ("show_empty_products", show_empty_products),
                            ("theme_accent", accent_color.lower()),
                            ("backup_enabled", backup_enabled),
                            ("backup_frequency", backup_frequency),
                            ("backup_time", backup_time),
                            ("backup_weekday", str(backup_weekday)),
                            ("backup_max_backups", str(backup_max_backups)),
                            ("backup_max_age_days", str(backup_max_age_days)),
                            ("default_currency", default_currency),
                            ("checkout_mode_enabled", checkout_mode_enabled),
                            ("host_control_enabled", host_control_enabled),
                            ("display_show_user", display_show_user),
                            ("display_show_booking", display_show_booking),
                            ("display_show_inventory", display_show_inventory),
                            ("display_rotate_seconds", str(display_rotate_seconds)),
                        ],
                    )
            except ValueError as exc:
                flash(translate(str(exc), get_language()), "error")
                return redirect("/einstellungen")

            flash(translate("settings_saved_success", get_language()), "success")
            return redirect("/einstellungen")

        settings = dict(conn.execute("SELECT schluessel,wert FROM einstellungen").fetchall())
        enabled = settings.get("ha_einkaufsliste_aktiv", "0").lower() in {"1", "true", "yes", "on"}
        ha_url = settings.get("ha_url", "")
        ha_token_stored = bool(settings.get("ha_token") or settings.get("ha_token_encrypted"))
        show_empty_products = settings.get("show_empty_products", "1").lower() in {"1", "true", "yes", "on"}
        accent_color = settings.get("theme_accent", "#38bdf8")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent_color):
            accent_color = "#38bdf8"

        default_currency = settings.get("default_currency", "EUR")
        checkout_mode_enabled = settings.get("checkout_mode_enabled", "0") == "1"
        host_control_enabled = settings.get("host_control_enabled", "0") == "1"
        display_show_user = settings.get("display_show_user", "1") == "1"
        display_show_booking = settings.get("display_show_booking", "1") == "1"
        display_show_inventory = settings.get("display_show_inventory", "0") == "1"
        try:
            display_rotate_seconds = int(settings.get("display_rotate_seconds", "10"))
        except ValueError:
            display_rotate_seconds = 10

        conn.close()

        try:
            backups = list_backups(configured_backup_dir(settings))
        except (OSError, ValueError, RuntimeError):
            # A missing backup mount must not take down all settings.
            backups = []
            flash(translate("backup_settings_invalid", get_language()), "error")
        backup_config = backup_schedule()
        update_info = get_update_info()
        update_status = docker_update_status()

        return render_page(
            template_name="pages/settings.html",
            database_label=current_database(DB).label,
            enabled=enabled,
            ha_url=ha_url,
            ha_token_stored=ha_token_stored,
            show_empty_products=show_empty_products,
            backups=backups,
            backup_config=backup_config,
            project_languages=LANGUAGE_NAMES,
            available_languages=[
                (
                    code,
                    language_display_name(code),
                )
                for code in available_languages()
            ],
            update_info=update_info,
            current_version=current_version,
            docker_update_available=docker_update_available(),
            docker_update_in_progress=docker_update_in_progress(),
            update_status=update_status,
            accent_color=accent_color,
            currency_choices=CURRENCY_CHOICES,
            default_currency=default_currency,
            checkout_mode_enabled=checkout_mode_enabled,
            host_control_enabled=host_control_enabled,
            display_show_user=display_show_user,
            display_show_booking=display_show_booking,
            display_show_inventory=display_show_inventory,
            display_rotate_seconds=display_rotate_seconds,
        )

    @settings_bp.route(
        "/einstellungen/benachrichtigungen",
        methods=["GET", "POST"],
    )
    def notification_settings():
        require_settings_admin()

        if request.method == "POST":
            user_key = request.form.get("pushover_user", "").strip()
            app_token = request.form.get("pushover_token", "").strip()
            clear_credentials = request.form.get("clear_credentials") == "1"

            key_pattern = r"[A-Za-z0-9]{20,64}"
            if user_key and not re.fullmatch(key_pattern, user_key):
                flash(
                    translate("pushover_invalid_user_key", get_language()),
                    "error",
                )
                return redirect("/einstellungen/benachrichtigungen")
            if app_token and not re.fullmatch(key_pattern, app_token):
                flash(
                    translate("pushover_invalid_app_token", get_language()),
                    "error",
                )
                return redirect("/einstellungen/benachrichtigungen")
            stored = get_settings({"pushover_user_encrypted": "", "pushover_token_encrypted": ""})
            stored_user = bool(stored["pushover_user_encrypted"])
            stored_token = bool(stored["pushover_token_encrypted"])
            if (
                not clear_credentials
                and (user_key or app_token)
                and bool(user_key or stored_user) != bool(app_token or stored_token)
            ):
                flash(
                    translate("pushover_credentials_incomplete", get_language()),
                    "error",
                )
                return redirect("/einstellungen/benachrichtigungen")

            save_pushover_credentials(
                user_key=user_key or None,
                app_token=app_token or None,
                clear=clear_credentials,
            )
            values = {
                setting_key: "1" if request.form.get(f"event_{event}") == "on" else "0"
                for event, setting_key in PUSHOVER_EVENTS.items()
            }
            values["pushover_enabled"] = "1" if request.form.get("pushover_enabled") == "on" else "0"
            set_settings(values)

            flash(
                translate("pushover_settings_saved", get_language()),
                "success",
            )
            return redirect("/einstellungen/benachrichtigungen")

        configured, credential_source = pushover_configured()
        values = get_settings(dict.fromkeys(("pushover_enabled", *PUSHOVER_EVENTS.values()), "0"))
        enabled = values["pushover_enabled"].lower() in {"1", "true", "yes", "on"}
        selected_events = {
            event: values[setting_key].lower() in {"1", "true", "yes", "on"}
            for event, setting_key in PUSHOVER_EVENTS.items()
        }

        return render_page(
            template_name="pages/notifications.html",
            configured=configured,
            credential_source=credential_source,
            enabled=enabled,
            selected_events=selected_events,
            event_labels={
                "low_stock": "pushover_low_stock",
                "out_of_stock": "pushover_out_of_stock",
                "removed": "pushover_removed",
                "restocked": "pushover_restocked",
                "unknown_barcode": "pushover_unknown_barcode",
                "scan_blocked": "pushover_scan_blocked",
            },
        )

    @settings_bp.post("/einstellungen/benachrichtigungen/test")
    def test_notification():
        require_settings_admin()
        success, _ = send_pushover(
            None,
            translate("pushover_test_title", get_language()),
            translate("pushover_test_message", get_language()),
            force=True,
        )
        flash(
            translate(
                "pushover_test_sent" if success else "pushover_test_failed",
                get_language(),
            ),
            "success" if success else "error",
        )
        return redirect("/einstellungen/benachrichtigungen")

    @settings_bp.get("/einstellungen/system")
    def system_dashboard():
        status = get_system_status()
        return render_page(
            template_name="pages/system.html",
            status=status,
            current_version=current_version,
            host_control_enabled=get_setting("host_control_enabled", "0") == "1",
        )

    @settings_bp.post("/einstellungen/system/aktion")
    def system_action():
        require_settings_admin()
        if get_setting("host_control_enabled", "0") != "1":
            abort(403)
        action = request.form.get("action", "")
        if action not in {"reboot", "poweroff"}:
            abort(400)
        if not verify_control_password(request.form.get("password", "")):
            flash(translate("control_password_invalid", get_language()), "error")
            return redirect("/einstellungen/system")
        try:
            request_host_action(action)
        except (KeyError, OSError, RuntimeError, ValueError):
            flash(translate("host_action_failed", get_language()), "error")
            return redirect("/einstellungen/system")
        return (
            translate(
                "system_rebooting" if action == "reboot" else "system_powering_off",
                get_language(),
            ),
            202,
        )

    @settings_bp.post("/einstellungen/update-pruefen")
    def update_pruefen():
        require_settings_admin()
        update_info = get_update_info(force=True)
        message_key = (
            "update_check_failed"
            if update_info["error"]
            else "update_check_completed"
        )
        flash(translate(message_key, get_language()), "success")
        return redirect("/einstellungen#updates")

    @settings_bp.post("/einstellungen/update-installieren")
    def update_installieren():
        require_settings_admin()
        update_info = get_update_info(force=True)
        if update_info["error"] or not update_info["update_available"]:
            flash(
                translate("no_installable_update", get_language()),
                "success",
            )
            return redirect("/einstellungen#updates")

        try:
            started = start_docker_update(update_info["latest_version"])
            flash(
                translate(
                    "update_install_started"
                    if started
                    else "update_install_already_running",
                    get_language(),
                ),
                "success",
            )
        except (OSError, RuntimeError):
            flash(
                translate("update_install_failed", get_language()),
                "success",
            )

        return redirect("/einstellungen#updates")

    @settings_bp.get("/einstellungen/update-status")
    def update_status_api():
        require_settings_admin()
        status = docker_update_status()
        language = get_language()
        return jsonify({
            **status,
            "phase_label": translate(
                f"update_phase_{status['phase']}",
                language,
            ),
            "current_version": current_version,
        })

    return settings_bp
