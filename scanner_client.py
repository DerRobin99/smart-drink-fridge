"""Remote scanner client with an idempotent local offline queue."""

import fcntl
import json
import os
import secrets
import socket
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import local

import requests
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

_discovered_url = None

_http = local()


def _http_session():
    """Share connections within one worker thread, including after process forks."""
    pid = os.getpid()
    session = getattr(_http, "session", None)
    if session is None or _http.pid != pid:
        if session is not None:
            session.close()
        _http.session = session = requests.Session()
        _http.pid = pid
    return session


def _request(method, url, **kwargs):
    session = _http_session()
    try:
        return session.request(method, url, **kwargs)
    finally:
        # Keep calls independent: scanner authentication uses explicit headers, not cookies.
        session.cookies.clear()


def credentials_path():
    root = Path(os.environ.get("SCANNER_DATA_DIR", "/data"))
    return root / "scanner-network-credentials.json"


def _credentials():
    try:
        values = json.loads(credentials_path().read_text(encoding="utf-8"))
        return values if isinstance(values, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_credentials(values):
    path = credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(values, handle)
    temporary.replace(path)


class _DiscoveryListener(ServiceListener):
    def __init__(self):
        self.urls = []

    def add_service(self, zeroconf, service_type, name):
        info = zeroconf.get_service_info(service_type, name, timeout=1500)
        if not info:
            return
        for address in info.parsed_scoped_addresses():
            if ":" not in address:
                self.urls.append(f"http://{address}:{info.port}")

    def update_service(self, zeroconf, service_type, name):
        self.add_service(zeroconf, service_type, name)

    def remove_service(self, zeroconf, service_type, name):
        return None


def discover_server(timeout=3):
    listener = _DiscoveryListener()
    zeroconf = Zeroconf()
    browser = ServiceBrowser(zeroconf, "_smartfridge._tcp.local.", listener)
    try:
        deadline = time.monotonic() + timeout
        while not listener.urls and time.monotonic() < deadline:
            time.sleep(0.1)
        return listener.urls[0] if listener.urls else ""
    finally:
        browser.cancel()
        zeroconf.close()


def server_url():
    global _discovered_url
    configured = os.environ.get("SCANNER_SERVER_URL", "").strip().rstrip("/")
    if configured:
        return configured
    saved = str(_credentials().get("server_url", "")).strip().rstrip("/")
    if saved:
        return saved
    enabled = os.environ.get("SCANNER_AUTO_DISCOVERY", "false").lower() in {"1", "true", "yes", "on"}
    if enabled and _discovered_url is None:
        _discovered_url = discover_server()
    return _discovered_url or ""


def scanner_token():
    return os.environ.get("SCANNER_TOKEN", "").strip() or str(_credentials().get("token", "")).strip()


def ensure_pairing():
    url = server_url()
    if not url or scanner_token():
        return bool(scanner_token())
    lock_path = credentials_path().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        if scanner_token():
            return True
        return _pair(url)


def _pair(url):
    values = _credentials()
    secret = values.get("pairing_secret") or secrets.token_urlsafe(32)
    scanner_id = os.environ.get("SCANNER_ID", "").strip()
    name = os.environ.get("SCANNER_NAME", scanner_id).strip()
    values.update({"server_url": url, "pairing_secret": secret})
    _save_credentials(values)
    try:
        _request(
            "POST",
            f"{url}/api/scanner/v1/pair",
            json={"scanner_id": scanner_id, "name": name, "pairing_secret": secret},
            timeout=5,
        ).raise_for_status()
        response = _request(
            "POST",
            f"{url}/api/scanner/v1/pair/status",
            json={"scanner_id": scanner_id, "pairing_secret": secret},
            timeout=5,
        )
        response.raise_for_status()
        result = _response_object(response)
        if result.get("status") == "approved" and result.get("token"):
            values["token"] = result["token"]
            values.pop("pairing_secret", None)
            _save_credentials(values)
            return True
    except requests.RequestException:
        return False
    return False


def queue_path():
    scanner_id = os.environ.get("SCANNER_ID", "scanner").strip() or "scanner"
    root = Path(os.environ.get("SCANNER_DATA_DIR", "/data"))
    return root / f"offline-{scanner_id}.jsonl"


def _event(ean):
    return {
        "event_id": str(uuid.uuid4()),
        "scanner_id": os.environ.get("SCANNER_ID", "").strip(),
        "ean": str(ean),
    }


def _send(event):
    if not ensure_pairing():
        raise requests.ConnectionError("scanner pairing pending")
    response = _request(
        "POST",
        f"{server_url()}/api/scanner/v1/book",
        json=event,
        headers={"Authorization": f"Bearer {scanner_token()}"},
        timeout=5,
    )
    if response.status_code == 422:
        return _response_object(response)
    response.raise_for_status()
    return _response_object(response)


def _response_object(response):
    """Treat malformed server responses as retryable transport failures."""
    try:
        result = response.json()
    except ValueError as exc:
        raise requests.RequestException("Invalid server JSON") from exc
    if not isinstance(result, dict):
        raise requests.RequestException("Expected a JSON object")
    return result


@contextmanager
def _queue_lock():
    # Separate file: the queue itself is replaced atomically or deleted.
    path = queue_path().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _authorized_headers():
    if not ensure_pairing():
        raise requests.ConnectionError("scanner pairing pending")
    return {"Authorization": f"Bearer {scanner_token()}"}


def publish_diagnostics(status, image_path=None):
    """Upload scanner health and the newest camera frame to the central server."""
    files = None
    image = None
    try:
        if image_path and Path(image_path).is_file():
            image = Path(image_path).open("rb")
            files = {"frame": ("frame.jpg", image, "image/jpeg")}
        response = _request(
            "POST",
            f"{server_url()}/api/scanner/v1/diagnostics",
            data={"status": json.dumps(status, ensure_ascii=False)},
            files=files,
            headers=_authorized_headers(),
            timeout=8,
        )
        response.raise_for_status()
        return _response_object(response)
    finally:
        if image is not None:
            image.close()


def poll_command():
    response = _request(
        "GET",
        f"{server_url()}/api/scanner/v1/commands",
        headers=_authorized_headers(),
        timeout=5,
    )
    response.raise_for_status()
    return _response_object(response).get("command")


def remote_activate_uid(uid):
    response = _request(
        "POST",
        f"{server_url()}/api/scanner/v1/nfc",
        json={"uid": str(uid)},
        headers=_authorized_headers(),
        timeout=5,
    )
    response.raise_for_status()
    return _response_object(response)


def remote_display_state():
    response = _request(
        "GET",
        f"{server_url()}/api/scanner/v1/display",
        headers=_authorized_headers(),
        timeout=5,
    )
    response.raise_for_status()
    return _response_object(response)


def remote_display_login(user_id, pin, duration_seconds=120):
    response = _request(
        "POST",
        f"{server_url()}/api/scanner/v1/display/login",
        json={"user_id": int(user_id), "pin": str(pin), "duration_seconds": int(duration_seconds)},
        headers=_authorized_headers(),
        timeout=5,
    )
    if response.status_code == 401:
        return False
    response.raise_for_status()
    return bool(_response_object(response).get("ok"))


def _read_queue():
    try:
        lines = queue_path().read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return []
    events = []
    damaged = []
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not event.get("event_id"):
                raise ValueError("invalid event")
        except ValueError:
            damaged.append(line)
        else:
            events.append(event)
    if damaged:
        review_path = queue_path().with_suffix(".review.jsonl")
        with review_path.open("a", encoding="utf-8") as review:
            for line in damaged:
                review.write(json.dumps({"error": "invalid_queue_line", "line": line}) + "\n")
        _write_queue(events)
    return events


def pending_review_count():
    try:
        with queue_path().with_suffix(".review.jsonl").open(encoding="utf-8") as review:
            return sum(1 for line in review if line.strip())
    except FileNotFoundError:
        return 0


def _write_queue(events):
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not events:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_suffix(".tmp")
    temporary.write_text("".join(json.dumps(event) + "\n" for event in events))
    temporary.replace(path)


def flush_queue(limit=2):
    with _queue_lock():
        events = _read_queue()
        delivered = []
        for event in events[:limit]:
            try:
                details = _send({**event, "offline": True})
            except requests.RequestException:
                break
            if not details.get("ok"):
                # Keep unresolved events locally for review, separately from retries.
                path = queue_path().with_suffix(".review.jsonl")
                with path.open("a", encoding="utf-8") as review:
                    review.write(json.dumps({"event": event, "result": details}) + "\n")
            delivered.append(details)
        if delivered:
            _write_queue(events[len(delivered):])
        return delivered


def remote_book_barcode(ean, expected_session=None):
    event = _event(ean)
    if expected_session is not None:
        event["expected_session"] = list(expected_session)
    try:
        details = _send(event)
    except requests.RequestException:
        with _queue_lock():
            events = _read_queue()
            events.append(event)
            _write_queue(events)
        return {"ok": False, "queued": True, "error": "server_unreachable"}
    return details
