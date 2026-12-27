"""Remote scanner client with an idempotent local offline queue."""

import fcntl
import json
import os
import secrets
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread, local

import requests
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

_discovered_url = None
_discovery_lock = Lock()
_retry_discovery_after = 0.0
_context = {}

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
        response = session.request(method, url, allow_redirects=False, **kwargs)
        if 300 <= response.status_code < 400:
            raise requests.RequestException("Use the final scanner server URL")
        return response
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
        handle.flush()
        os.fsync(handle.fileno())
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


def _configured_server():
    configured = os.environ.get("SCANNER_SERVER_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return str(_credentials().get("server_url") or "").strip().rstrip("/")


def _enabled(name):
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def remote_enabled():
    """A network scanner stays remote even before its first successful discovery."""
    return _enabled("SCANNER_REMOTE_ONLY") or _enabled("SCANNER_AUTO_DISCOVERY") or bool(_configured_server())


def server_url():
    global _discovered_url, _retry_discovery_after
    configured = _configured_server()
    if configured or not _enabled("SCANNER_AUTO_DISCOVERY"):
        return configured
    if not _discovered_url and time.monotonic() >= _retry_discovery_after and _discovery_lock.acquire(False):
        try:
            if not _discovered_url and time.monotonic() >= _retry_discovery_after:
                try:
                    _discovered_url = discover_server()
                except (OSError, RuntimeError):
                    _discovered_url = ""
                _retry_discovery_after = time.monotonic() + 10
        finally:
            _discovery_lock.release()
    return _discovered_url or ""


def _matches_device(values, url):
    return (isinstance(values, dict) and values.get("server_url") == url
            and isinstance(values.get("scanner_id"), str)
            and values["scanner_id"].casefold() == os.getenv("SCANNER_ID", "").strip().casefold())


def scanner_token():
    explicit = os.environ.get("SCANNER_TOKEN", "").strip()
    if explicit:
        return explicit
    values = _credentials()
    url = os.environ.get("SCANNER_SERVER_URL", "").strip().rstrip("/") or values.get("server_url")
    if not url or not _matches_device(values, url) or not isinstance(values.get("token"), str):
        return ""
    return values["token"].strip()


def ensure_pairing():
    url = server_url()
    if not url:
        return False
    if scanner_token():
        return True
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
    saved = _credentials()
    scanner_id = os.environ.get("SCANNER_ID", "").strip()
    name = os.environ.get("SCANNER_NAME", "").strip() or scanner_id
    device = {"server_url": url, "scanner_id": scanner_id}
    # Older files omitted the ID. Verify ownership once at their original
    # address before using a token for bookings, PIN entry or diagnostics.
    if (saved.get("server_url") == url and not saved.get("scanner_id")
            and isinstance(saved.get("token"), str) and saved["token"]):
        try:
            response = _request(
                "GET", f"{url}/api/scanner/v1/config",
                headers={"Authorization": f"Bearer {saved['token']}"}, timeout=5,
            )
            response.raise_for_status()
            reported = _response_object(response).get("scanner_id")
        except requests.RequestException:
            return False
        if not isinstance(reported, str) or not reported:
            return False
        saved["scanner_id"] = reported
        _save_credentials(saved)
        if _matches_device(saved, url):
            return True

    pending = saved.get("pending") if saved.get("token") else saved
    # Keep a pairing already awaiting approval on a pre-upgrade Pi.
    if (isinstance(pending, dict) and pending.get("server_url") == url
            and "scanner_id" not in pending and pending.get("pairing_secret")):
        pending = {**pending, **device}
    secret = pending.get("pairing_secret") if _matches_device(pending, url) else None
    if not isinstance(secret, str) or not 32 <= len(secret) <= 256:
        secret = secrets.token_urlsafe(32)
    pending = {**device, "pairing_secret": secret}
    # Keep the working connection until an administrator approves the new one.
    values = {**saved, "pending": pending} if saved.get("token") else pending
    if values != saved:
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
        token = result.get("token")
        if result.get("status") == "approved" and isinstance(token, str) and token.strip():
            _save_credentials({**device, "token": token.strip()})
            return True
    except requests.RequestException:
        return False
    return False


def queue_path():
    scanner_id = os.environ.get("SCANNER_ID", "scanner").strip() or "scanner"
    root = Path(os.environ.get("SCANNER_DATA_DIR", "/data"))
    return root / f"offline-{scanner_id}.jsonl"


def _remember_context(response):
    context = response.get("context")
    if isinstance(context, dict) and isinstance(context.get("ticket"), str):
        _context[(server_url(), os.getenv("SCANNER_ID", "").strip())] = context["ticket"]
    return response


def _event(ean):
    scanner = os.environ.get("SCANNER_ID", "").strip()
    ticket = _context.get((server_url(), scanner))
    return {
        "scanned_at": int(time.time()),
        **({"ticket": ticket} if ticket else {}),
        "event_id": str(uuid.uuid4()),
        "scanner_id": scanner,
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
    if response.status_code != 422 and not (response.status_code == 400 and event.get("offline")):
        response.raise_for_status()
    result = _response_object(response)
    if response.status_code == 200 and result.get("ok") is True and not result.get("error"):
        return result
    error = result.get("error")
    if result.get("ok") is False and isinstance(error, str) and error:
        if response.status_code == 422 or (response.status_code == 400 and error == "invalid_request"):
            return result
    # Keep the event ID for a safe retry if the booking outcome is unclear.
    raise requests.RequestException("Invalid booking acknowledgement")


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
def _queue_lock(suffix=".lock"):
    # Separate file: the queue itself is replaced atomically or deleted.
    path = queue_path().with_suffix(suffix)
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
        if image_path and Path(image_path).is_file() and Path(image_path).stat().st_size <= 2_000_000:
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
        return _remember_context(_response_object(response))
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


def remote_display_state(*, input_only=False):
    response = _request(
        "GET",
        f"{server_url()}/api/scanner/v1/display" + ("?input=1" if input_only else ""),
        headers=_authorized_headers(),
        timeout=2,
    )
    response.raise_for_status()
    return _remember_context(_response_object(response))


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


def _read_queue(limit=None):
    """Read only the next batch unless damaged records require a repair."""
    if limit is not None and limit <= 0:
        return []
    events = []
    damaged = []
    try:
        pending = queue_path().open(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    with pending:
        for line in pending:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict) or not event.get("event_id") or "\ufffd" in line:
                    raise ValueError("invalid event")
                # Non-finite JSON numbers must never block the next valid scan.
                json.dumps(event, allow_nan=False)
            except (ValueError, RecursionError):
                damaged.append(line.rstrip("\r\n"))
            else:
                events.append(event)
                if limit is not None and len(events) >= limit and not damaged:
                    break
    if damaged:
        review_path = queue_path().with_suffix(".review.jsonl")
        with review_path.open("a", encoding="utf-8") as review:
            for line in damaged:
                review.write(json.dumps({"error": "invalid_queue_line", "line": line}) + "\n")
            review.flush()
            os.fsync(review.fileno())
        _write_queue(events)
    return events[:limit]


def _discard_delivered(events):
    """Under the producer lock, keep unacknowledged lines byte-for-byte."""
    path = queue_path()
    with path.open("rb") as pending:
        for expected in events:
            line = pending.readline()
            while line and not line.strip():
                line = pending.readline()
            try:
                if not line or json.loads(line) != expected:
                    return
            except (ValueError, RecursionError):
                # Another writer replaced the queue. Retrying by event ID is safe.
                return
        if not pending.peek(1):
            path.unlink()
            return
        temporary = path.with_suffix(".tmp")
        with temporary.open("wb") as remaining:
            shutil.copyfileobj(pending, remaining)
            remaining.flush()
            os.fsync(remaining.fileno())
        temporary.replace(path)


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
    _replace_lines(path, (json.dumps(event) for event in events))


def _replace_lines(path, lines):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        file.writelines(row + "\n" for row in lines)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def sync_review():
    """Forward one previously unreported rejection. Preserve damaged lines locally."""
    path = queue_path().with_suffix(".review.jsonl")
    if not path.is_file():
        return
    with _queue_lock(".drain.lock"):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for index, line in enumerate(lines):
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            event = entry.get("event") if isinstance(entry, dict) else None
            if not isinstance(event, dict) or not all(
                isinstance(event.get(k), str) and 1 <= len(event[k]) <= size
                for k, size in (("ean", 128), ("scanner_id", 64), ("event_id", 100))
            ) or event["scanner_id"].casefold() != os.getenv("SCANNER_ID", "").strip().casefold():
                continue
            payload = {key: event.get(key) for key in ("event_id", "scanner_id", "ean", "scanned_at")}
            if type(payload["scanned_at"]) is not int:
                payload["scanned_at"] = None
            if not payload["ean"].strip() or not payload["event_id"].strip() or "\ufffd" in line:
                continue
            response = _request("POST", f"{server_url()}/api/scanner/v1/review",
                                json=payload, headers=_authorized_headers(), timeout=3)
            if response.status_code == 400 and _response_object(response).get("error") == "invalid_request":
                # Keep the rejected entry on disk for inspection, but do not
                # let it block later cases or submit it on every heartbeat.
                lines[index] = json.dumps({"error": "invalid_review", "entry": entry})
                _replace_lines(path, lines)
                return
            response.raise_for_status()
            if _response_object(response).get("ok") is not True:
                return
            # Retain a local archive. Repeating an upload after a crash is idempotent.
            with path.with_suffix(".sent.jsonl").open("a", encoding="utf-8") as archive:
                archive.write(line + "\n")
            lines.pop(index)
            _replace_lines(path, lines)
            return


def flush_queue(limit=2):
    if not queue_path().is_file():
        return []
    # Serialize consumers without blocking a new scan on an HTTP timeout.
    # Only the short file operations share the lock used by producers.
    with _queue_lock(".drain.lock"):
        with _queue_lock():
            batch = _read_queue(limit)
        delivered = []
        started = time.monotonic()
        for event in batch:
            # Empty a backlog faster on a healthy LAN, while leaving time for
            # context refresh and display commands on a slow connection.
            if delivered and time.monotonic() - started > 1:
                break
            try:
                details = _send({**event, "offline": True})
            except requests.RequestException:
                break
            if not details.get("ok") and not details.get("review_recorded"):
                # Keep unresolved events locally for review, separately from retries.
                path = queue_path().with_suffix(".review.jsonl")
                with path.open("a", encoding="utf-8") as review:
                    review.write(json.dumps({"event": event, "result": details}) + "\n")
                    review.flush()
                    os.fsync(review.fileno())
            delivered.append(details)
        if delivered:
            with _queue_lock():
                _discard_delivered(batch[:len(delivered)])
        return delivered


def _append_event(event):
    """Caller holds the producer lock. A torn tail must not swallow a scan."""
    with queue_path().open("a+b") as pending:
        if pending.tell():
            pending.seek(-1, os.SEEK_END)
            if pending.read(1) != b"\n":
                pending.write(b"\n")
        pending.write((json.dumps(event) + "\n").encode("utf-8"))
        pending.flush()
        os.fsync(pending.fileno())


def remote_book_barcode(ean, expected_session=None, *, ticket=None):
    event = _event(ean)
    if ticket is not None:
        # Keep the state displayed *before* a USB scan, even if a heartbeat
        # learned about a new mode or count while the HID stream was open.
        event["ticket"] = ticket
    if expected_session is not None:
        event["expected_session"] = list(expected_session)
    if queue_path().is_file():
        # A fresh withdrawal must not overtake an earlier delivery after
        # reconnect. This lock never waits for the HTTP call in flush_queue.
        with _queue_lock():
            path = queue_path()
            if path.is_file() and path.stat().st_size:
                _append_event(event)
                return {"ok": False, "queued": True, "error": "pending_sync"}
    try:
        details = _send(event)
    except requests.RequestException:
        with _queue_lock():
            _append_event(event)
        return {"ok": False, "queued": True, "error": "server_unreachable"}
    return details


class EdgeSync:
    """One bounded worker keeps slow diagnostics and retries out of the scan loop."""

    def __init__(self, image_path=None):
        self.image_path = image_path
        self._stop = Event()
        self._commands = Queue(maxsize=1)
        self._thread = Thread(target=self._run, name="scanner-sync", daemon=True)
        self._thread.start()

    def _run(self):
        from scanner_diagnostics import read_status
        while not self._stop.is_set():
            try:
                # A bad frame or a missing optional API must not block pending scans.
                flush_queue(limit=12)
                if self._stop.is_set():
                    break
                status = {**read_status(), "offline_review_count": pending_review_count()}
                try:
                    publish_diagnostics(status, self.image_path)
                except requests.HTTPError as error:
                    if not self.image_path or error.response is None or error.response.status_code not in (400, 413):
                        raise
                    # A partially written or oversized snapshot must not prevent
                    # a context refresh, command polling or legacy review.
                    publish_diagnostics(status)
                sync_review()
                if self._commands.empty():
                    command = poll_command()
                    if command:
                        self._commands.put_nowait(command)
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"Scanner-Synchronisierung fehlgeschlagen: {exc}", flush=True)
            self._stop.wait(2)

    def command(self):
        try:
            return self._commands.get_nowait()
        except Empty:
            return None

    def close(self):
        self._stop.set()
