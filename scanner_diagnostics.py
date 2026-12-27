"""Shared scanner health state and command channel."""

import json
import os
import re
import socket
import time
from pathlib import Path


def data_dir():
    return Path(os.environ.get("SCANNER_DATA_DIR", "/data"))


def status_path():
    return data_dir() / "scanner-diagnostics.json"


def frame_path():
    return data_dir() / "scanner-last-frame.jpg"


def command_path():
    return data_dir() / "scanner-command.json"


def discovery_dir():
    return data_dir() / "scanner-discovery"


def _scanner_id(value=None):
    value = (value or os.environ.get("SCANNER_ID", "local-scanner")).strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", value):
        raise ValueError("invalid scanner id")
    return value


def _read_object(path):
    """Treat corrupt or non-object state as unavailable, not as scanner data."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def publish_local_scanner(scanner_id=None, name=None):
    """Publish a non-secret heartbeat for discovery by a co-located web app."""
    scanner_id = _scanner_id(scanner_id)
    payload = {
        "scanner_id": scanner_id,
        "name": (name or os.environ.get("SCANNER_NAME") or scanner_id).strip()[:100],
        "hostname": socket.gethostname()[:255],
        "updated_at": int(time.time()),
    }
    directory = discovery_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{scanner_id}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
    return payload


def discover_local_scanners(max_age=90, now=None):
    """Return valid, recent scanner heartbeats from the shared data volume."""
    now = int(time.time() if now is None else now)
    discovered = []
    try:
        paths = list(discovery_dir().glob("*.json"))
    except OSError:
        return discovered
    for path in paths:
        try:
            payload = _read_object(path)
            if payload is None:
                continue
            scanner_id = _scanner_id(payload.get("scanner_id"))
            updated_at = int(payload.get("updated_at", 0))
            if path.stem != scanner_id or updated_at <= 0 or now - updated_at > max_age:
                continue
            discovered.append({
                "scanner_id": scanner_id,
                "name": str(payload.get("name") or scanner_id).strip()[:100],
                "hostname": str(payload.get("hostname") or "").strip()[:255],
                "updated_at": updated_at,
            })
        except (OSError, ValueError, TypeError):
            continue
    return sorted(discovered, key=lambda item: item["scanner_id"].lower())


def read_status():
    state = _read_object(status_path())
    if state is not None:
        return state
    return {
        "running": False,
        "fps": 0,
        "last_decode_ms": None,
        "detected_barcodes": [],
        "last_scan_at": None,
        "last_success_at": None,
        "last_success_ean": None,
        "last_error": None,
        "last_error_at": None,
        "updated_at": None,
    }


def write_status(**changes):
    state = read_status()
    state.update(changes)
    state["updated_at"] = int(time.time())
    path = status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
    return state


def queue_sound_test(pattern, volume):
    if pattern not in {"success", "warning", "error"}:
        raise ValueError("invalid sound pattern")
    volume = min(100, max(10, int(volume)))
    path = command_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps({"type": "sound", "pattern": pattern, "volume": volume}),
        encoding="utf-8",
    )
    temporary.replace(path)


def consume_command():
    path = command_path()
    try:
        command = _read_object(path)
        path.unlink(missing_ok=True)
        return command
    except (OSError, ValueError, TypeError):
        return None


def remote_diagnostics_dir(scanner_id):
    return data_dir() / "remote-scanners" / _scanner_id(scanner_id)


def write_remote_diagnostics(scanner_id, state, frame=None):
    directory = remote_diagnostics_dir(scanner_id)
    directory.mkdir(parents=True, exist_ok=True)
    state = dict(state or {})
    state["scanner_id"] = _scanner_id(scanner_id)
    state["received_at"] = int(time.time())
    temporary = directory / "status.tmp"
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temporary.replace(directory / "status.json")
    if frame:
        frame_temporary = directory / "frame.tmp"
        frame_temporary.write_bytes(frame)
        frame_temporary.replace(directory / "frame.jpg")
    return state


def read_remote_diagnostics(scanner_id):
    return _read_object(remote_diagnostics_dir(scanner_id) / "status.json")


def latest_remote_diagnostics():
    latest = None
    root = data_dir() / "remote-scanners"
    try:
        paths = root.glob("*/status.json")
    except OSError:
        return None, None
    for path in paths:
        try:
            state = _read_object(path)
            if not isinstance(state, dict):
                continue
            received_at = int(state.get("received_at", 0))
            if not 0 <= time.time() - received_at <= 90:
                continue
            if latest is None or received_at > int(latest[1].get("received_at", 0)):
                latest = (path.parent.name, state)
        except (OSError, ValueError, TypeError):
            continue
    return latest or (None, None)


def remote_frame_path(scanner_id):
    return remote_diagnostics_dir(scanner_id) / "frame.jpg"


def queue_remote_command(scanner_id, command):
    directory = remote_diagnostics_dir(scanner_id)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / "command.tmp"
    temporary.write_text(json.dumps(command), encoding="utf-8")
    temporary.replace(directory / "command.json")


def consume_remote_command(scanner_id):
    path = remote_diagnostics_dir(scanner_id) / "command.json"
    try:
        command = _read_object(path)
        path.unlink(missing_ok=True)
        return command
    except (OSError, ValueError, TypeError):
        return None


def scan_feedback(details):
    """Local edge-to-display channel that still works without the server."""
    if details.get("queued"):
        code = "queued"
    elif details.get("ok"):
        code = details.get("mode") or "booked"
    else:
        code = details.get("error", "rejected")
    message = {"code": code, "at": time.time(), "count": details.get("count")}
    path = data_dir() / "scan-feedback.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(message), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        # A failed display must not cause the caller to repeat a booking.
        pass


def recent_feedback():
    state = _read_object(data_dir() / "scan-feedback.json")
    if (state and isinstance(state.get("code"), str)
            and type(state.get("at")) in (float, int)
            and 0 <= time.time() - state["at"] < 4):
        return state
    return None
