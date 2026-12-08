"""Explicitly opted-in weekly installation reports. No import-time networking."""
import logging
import os
import secrets
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
import requests
from database import get_setting, set_setting
from utils.db import get_db
from version import CURRENT_VERSION

DEFAULT_ENDPOINT = "https://usage.r-mueller.net/v1/report"
_lock = threading.RLock()


def endpoint():
    value = os.getenv("USAGE_REPORT_URL", DEFAULT_ENDPOINT)
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        return ""
    return value


def enabled():
    return bool(endpoint() and get_setting("usage_consent_v1", "") == endpoint())


def consent(allow, now=None):
    with _lock:
        if allow:
            if not endpoint():
                raise ValueError("HTTPS endpoint required")
            if not enabled():
                set_setting("usage_id", secrets.token_hex(16))
                set_setting("usage_since", str(now if now is not None else time.time()))
                set_setting("usage_sent_week", "")
                set_setting("usage_attempt", "0")
                # Store last: partially written consent never enables sending.
                set_setting("usage_consent_v1", endpoint())
        else:
            set_setting("usage_consent_v1", "")
            set_setting("usage_id", "")
            set_setting("usage_since", "0")
            set_setting("usage_sent_week", "")


def payload(now=None):
    """Only the last complete UTC week, and only if fully covered by consent."""
    if not enabled():
        return None
    now = now or datetime.now(timezone.utc)
    end = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=7)
    if float(get_setting("usage_since", "0")) > start.timestamp():
        return None
    # Booking timestamps use the server's local timezone. Compare local bounds,
    # never transmit those timestamps, row details, names or quantities.
    bounds = [x.astimezone().strftime("%Y-%m-%d %H:%M:%S") for x in (start, end)]
    with closing(get_db()) as db:
        active = db.execute("""SELECT EXISTS(SELECT 1 FROM buchungen
            WHERE zeitpunkt >= ? AND zeitpunkt < ?
            AND COALESCE(quelle, '') NOT IN ('inventory-correction', 'storno')
            AND COALESCE(storniert, 0) = 0 AND COALESCE(menge, 0) != 0)""", bounds).fetchone()[0]
    return {"schema": 1, "installation": get_setting("usage_id"),
            "week": start.date().isoformat(), "version": CURRENT_VERSION,
            "active": bool(active)}


def send_due(now=None):
    now = now or datetime.now(timezone.utc)
    with _lock:
        report = payload(now)
        if not report or get_setting("usage_sent_week", "") == report["week"]:
            return False
        if now.timestamp() - float(get_setting("usage_attempt", "0")) < 86400:
            return False
        set_setting("usage_attempt", str(now.timestamp()))
        try:
            # Never follow a redirect to another recipient. No cookies or auth.
            with requests.Session() as client:
                client.trust_env = False
                response = client.post(endpoint(), json=report, timeout=(3, 5),
                                       allow_redirects=False)
            if response.status_code != 204:
                return False
        except requests.RequestException:
            return False
        set_setting("usage_sent_week", report["week"])
        return True


def start_usage_scheduler():
    def run():
        while True:
            try:
                send_due()
            except Exception:
                # Best effort only; no payloads/identifiers in application logs.
                logging.getLogger(__name__).warning("Optional usage report could not be prepared; retrying later")
            time.sleep(3600)
    threading.Thread(target=run, daemon=True, name="optional-usage").start()
