"""Admin-only database changes. Never put a database password in the session."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from database import DB, get_db_connection
from routes.auth import _rate_limited, _record_failed_login
from utils.auth import SESSION_EPOCH_SQL, accounts_enabled, admin_required
from utils.render import render_page
from utils.storage.selection import (
    ENGINES,
    SwitchError,
    Unavailable,
    current,
    directory,
    target_profile,
)
from utils.storage.switch import preview, switch

storage_bp = Blueprint("storage", __name__)


def _binding(db, *, password=False):
    """Check the account again under the transfer lock, including password changes."""
    row = db.execute(
        f"""
        SELECT b.password_hash, i.instance, e.wert
        FROM benutzer b CROSS JOIN scan_instance i CROSS JOIN einstellungen e
        WHERE b.id=? AND b.aktiv=1 AND b.rolle='admin' AND e.schluessel='benutzerkonten_aktiv'
        AND {SESSION_EPOCH_SQL}=?
    """,
        (session.get("user_id"), session.get("session_epoch", "")),
    ).fetchone()
    if not row or not accounts_enabled(row[2]):
        abort(403)
    if password:
        if _rate_limited():
            raise SwitchError("login_rate_limited")
        supplied = request.form.get("admin_password", "")
        if not 1 <= len(supplied) <= 1024 or not check_password_hash(row[0], supplied):
            _record_failed_login()
            raise SwitchError("error_wrong_password")
    identity = [session["user_id"], session["_csrf_token"], row[0], row[1]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _verify(db):
    return _binding(db, password=True)


def _display(profile):
    return {
        "label": profile.label,
        "engine": profile.engine,
        "address": profile.address,
        "database": profile.database,
        "tls": profile.tls,
        "receipt": profile.receipt,
    }


def _page(**context):
    active = current(DB)
    return render_page(
        template_name="pages/storage.html",
        active=_display(active),
        engines=ENGINES,
        allow_private=bool(os.getenv("DATABASE_TRUSTED_HOSTS")),
        **context,
    )


@storage_bp.after_request
def protect_database_page(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    )
    return response


@storage_bp.route("/einstellungen/datenbank", methods=["GET", "POST"])
@admin_required
def settings():
    if current_app.config.get("PUBLIC_DEMO"):
        abort(403)
    if os.getenv("SECRET_KEY", "") in {"", "change-me"}:
        return _page(error="db_secret", disabled=True), 403
    if request.method == "GET":
        return _page()
    action = request.form.get("action")
    try:
        if action == "preview":
            target = target_profile(request.form)
            token, counts = preview(DB, target, _verify)
            return _page(target=_display(target), token=token, counts=counts)
        if action == "switch" and request.form.get("confirm") == "1":
            switch(DB, request.form.get("token", ""), _binding)
            return redirect(url_for("storage.settings"), code=303)
        if action == "download":
            with closing(get_db_connection()) as source:
                _verify(source)
                receipt = current(DB).receipt
                if not receipt:
                    abort(404)
                snapshot = directory(DB) / receipt["snapshot"]
                if snapshot.is_symlink() or not snapshot.is_file():
                    abort(404)
                return send_file(
                    snapshot,
                    as_attachment=True,
                    download_name=snapshot.name,
                    mimetype="application/octet-stream",
                    conditional=False,
                )
        abort(400)
    except SwitchError as error:
        key = str(error)
        status = {
            "error_wrong_password": 403,
            "login_rate_limited": 429,
            "db_invalid": 400,
            "db_tls_required": 400,
        }.get(key, 409)
        return _page(error=key), status
    except (sqlite3.Error, OSError, ValueError, OverflowError, TypeError) as error:
        # Keep hostnames, raw SQL, server error messages and credentials out of
        # logs, HTML and flash cookies. An offline source will trigger HTTP 503.
        if isinstance(error, Unavailable) and action == "preview":
            return _page(error="db_connect_error"), 409
        return _page(error="db_failed"), 409
