"""Separate opt-in form; ordinary settings saves cannot enable reporting."""
import hmac
import json
import os
import secrets
from flask import Blueprint, abort, redirect, request, session, url_for
from utils.auth import accounts_enabled, settings_admin_required
from utils.render import HTML_START, render_page
import usage_reporting as usage

usage_bp = Blueprint("usage", __name__)


@usage_bp.route("/einstellungen/nutzung", methods=["GET", "POST"])
@settings_admin_required
def usage_settings():
    token = session.setdefault("usage_csrf", secrets.token_urlsafe(32))
    if request.method == "POST":
        if not hmac.compare_digest(token.encode(), request.form.get("csrf", "").encode()):
            abort(400)
        if not accounts_enabled():
            expected = os.getenv("STORNO_PASSWORT", "")
            if not expected or not hmac.compare_digest(expected.encode(), request.form.get("password", "").encode()):
                abort(403)
        action = request.form.get("action")
        if action not in {"enable", "disable"}:
            abort(400)
        if action == "enable" and (request.form.get("consent") != "yes" or not usage.endpoint()):
            abort(400)
        usage.consent(action == "enable")
        return redirect(url_for("usage.usage_settings"))
    return render_page(HTML_START + """
      <a href="/einstellungen">{{ t('settings') }}</a>
      <h1>{{ t('usage_title') }}</h1>
      <div class="card">
        <p>{{ t('usage_explanation') }}</p>
        <p>{{ t('usage_privacy') }}</p>
        <p>{{ t('usage_retention') }}</p>
        <p>{{ t('usage_recipient') }}: <code>{{ endpoint or '—' }}</code></p>
        <p>{{ t('usage_status') }}: <strong>{{ t('usage_on') if enabled else t('usage_off') }}</strong></p>
        <details><summary>{{ t('usage_preview') }}</summary><pre>{{ preview }}</pre></details>
        <form method="post">
          <input type="hidden" name="csrf" value="{{ csrf }}">
          {% if not accounts %}<label>{{ t('usage_password') }} <input type="password" name="password" required autocomplete="current-password"></label>{% endif %}
          {% if enabled %}
          <button name="action" value="disable">{{ t('usage_disable') }}</button>
          {% elif endpoint %}
          <label><input type="checkbox" name="consent" value="yes" required> {{ t('usage_consent') }}</label>
          <button name="action" value="enable">{{ t('usage_enable') }}</button>
          {% endif %}
        </form>
      </div>
    """, endpoint=usage.endpoint(), enabled=usage.enabled(), accounts=accounts_enabled(),
        csrf=token, preview=json.dumps(usage.payload() or {
            "schema": 1, "installation": "random identifier after opt-in",
            "week": "Monday of the last complete UTC week", "version": usage.CURRENT_VERSION,
            "active": False}, indent=2))
