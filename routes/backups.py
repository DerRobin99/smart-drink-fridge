import os
import sqlite3
from translation import translate
from utils.render import get_language

from flask import Blueprint, flash, redirect, send_from_directory, session

from backup import configured_backup_dir, create_managed_backup, managed_backup_file, restore_backup, validate_backup_path
from pathlib import Path
from database import DB
from utils.auth import settings_admin_required


backup_bp = Blueprint("backups", __name__)


def _backup_file(filename):
    try:
        root = validate_backup_path(configured_backup_dir(), writable=False)
    except (OSError, ValueError, RuntimeError):
        return None
    return root / Path(filename).name


@backup_bp.post("/settings/backup/create")
@settings_admin_required
def backup_create():
    try:
        create_managed_backup("manual")
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        flash(translate("backup_last_failed", get_language()), "error")
        return redirect("/einstellungen#backup")

    flash(translate("backup_created_success", get_language()), "success")
    return redirect("/einstellungen#backup")


@backup_bp.get("/settings/backup/download/<filename>")
@settings_admin_required
def backup_download(filename):
    file_path = _backup_file(filename)

    if not file_path or not managed_backup_file(file_path):
        flash(translate("backup_not_found", get_language()), "error")
        return redirect("/einstellungen#backup")

    return send_from_directory(
        file_path.parent,
        file_path.name,
        as_attachment=True,
    )


@backup_bp.post("/settings/backup/delete/<filename>")
@settings_admin_required
def backup_delete(filename):
    file_path = _backup_file(filename)

    if file_path and managed_backup_file(file_path):
        os.remove(file_path)
        flash(translate("backup_deleted_success", get_language()), "success")
    else:
        flash(translate("backup_not_found", get_language()), "error")

    return redirect("/einstellungen#backup")


@backup_bp.post("/settings/backup/restore/<filename>")
@settings_admin_required
def backup_restore(filename):
    backup_file = _backup_file(filename)
    if not backup_file or not managed_backup_file(backup_file):
        flash(translate("backup_not_found", get_language()), "error")
        return redirect("/einstellungen#backup")

    try:
        restore_backup(backup_file, DB)
    except (ValueError, sqlite3.Error, OSError):
        flash(translate("restore_failed", get_language()), "error")
        return redirect("/einstellungen#backup")

    session.clear()
    flash(translate("backup_restored_success", get_language()), "success")
    return redirect("/einstellungen#backup")
