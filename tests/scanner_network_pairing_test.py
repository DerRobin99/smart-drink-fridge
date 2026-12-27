"""Remote scanner discovery and secure pairing client tests."""

import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

sys.path.insert(0, "/app")

import scanner_client


class ConnectionProbe(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps({
            "port": self.client_address[1],
            "cookie": self.headers.get("Cookie"),
        }).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "probe=one")
        self.end_headers()
        self.wfile.write(body)


with ThreadingHTTPServer(("127.0.0.1", 0), ConnectionProbe) as server:
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/"
        def probe():
            return scanner_client._request("GET", url, timeout=5).json()

        first = probe()
        assert probe() == first and first["cookie"] is None
        try:
            scanner_client._request("GET", url + "redirect", timeout=5)
        except scanner_client.requests.RequestException:
            pass
        else:
            raise AssertionError("Scanner followed an unexpected redirect")
        with ThreadPoolExecutor(max_workers=1) as thread:
            other = thread.submit(probe).result()
        assert other["port"] != first["port"] and other["cookie"] is None
    finally:
        server.shutdown()
        worker.join()

with tempfile.TemporaryDirectory() as directory:
    os.environ.update({
        "SCANNER_DATA_DIR": directory,
        "SCANNER_ID": "network-1",
        "SCANNER_NAME": "Network scanner",
        "SCANNER_AUTO_DISCOVERY": "true",
        "SCANNER_SERVER_URL": "",
        "SCANNER_TOKEN": "",
    })
    scanner_client._discovered_url = None
    assert scanner_client.remote_enabled()
    with patch.object(scanner_client, "discover_server", side_effect=[OSError("network down"), "", "http://192.0.2.10:5000"]) as discovery:
        with patch.object(scanner_client.time, "monotonic", return_value=100) as clock:
            assert scanner_client.server_url() == ""
            assert not scanner_client.ensure_pairing()
            assert discovery.call_count == 1
            clock.return_value += 11
            assert scanner_client.server_url() == ""
            assert discovery.call_count == 2
            clock.return_value += 11
            assert scanner_client.server_url() == "http://192.0.2.10:5000"
            assert discovery.call_count == 3
    with patch.dict(os.environ, SCANNER_REMOTE_ONLY="true", SCANNER_AUTO_DISCOVERY="false"):
        assert scanner_client.remote_enabled()
        assert scanner_client.server_url() == ""

    class Response:
        def __init__(self, payload):
            self.payload = payload
            self.status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    calls = []

    def paired_post(method, url, **kwargs):
        assert method == "POST"
        calls.append((url, kwargs))
        if url.endswith("/pair/status"):
            return Response({"ok": True, "status": "approved", "token": "claimed-token"})
        if url.endswith("/display/login"):
            return Response({"ok": True})
        return Response({"ok": True, "status": "pending"})

    scanner_client._request = paired_post
    assert scanner_client.server_url() == "http://192.0.2.10:5000"
    assert scanner_client.ensure_pairing()
    assert scanner_client.scanner_token() == "claimed-token"
    saved = json.loads(scanner_client.credentials_path().read_text())
    assert saved == {"server_url": "http://192.0.2.10:5000", "scanner_id": "network-1", "token": "claimed-token"}
    assert scanner_client.ensure_pairing()

    # Older files may not yet have a device ID. Confirm it at the saved URL.
    scanner_client._save_credentials({"server_url": saved["server_url"], "token": saved["token"]})
    with patch.object(scanner_client, "_request", return_value=Response({"scanner_id": "network-1"})) as api:
        assert scanner_client.ensure_pairing()
        assert api.call_args.args == ("GET", saved["server_url"] + "/api/scanner/v1/config")
        assert scanner_client._credentials() == saved

    for changed in ({"SCANNER_SERVER_URL": "http://192.0.2.11:5000"}, {"SCANNER_ID": "network-2"}):
        with patch.dict(os.environ, **changed), patch.object(
            scanner_client, "_request", return_value=Response({"status": "pending"})
        ) as api:
            assert not scanner_client.scanner_token()
            assert not scanner_client.ensure_pairing()
            first_secret = scanner_client._credentials()["pending"]["pairing_secret"]
            assert not scanner_client.ensure_pairing()
            assert scanner_client._credentials()["pending"]["pairing_secret"] == first_secret
            assert all("claimed-token" not in repr(call) for call in api.call_args_list)
        assert scanner_client.scanner_token() == saved["token"]

    # The saved URL and token survive a fresh process/cache state.
    scanner_client._discovered_url = None
    assert scanner_client.server_url() == "http://192.0.2.10:5000"
    event = scanner_client._event("12345678")
    assert event["scanner_id"] == "network-1"
    assert scanner_client._send(event)["status"] == "pending"

    def paired_request(method, url, **kwargs):
        if method == "POST":
            return paired_post(method, url, **kwargs)
        if url.endswith("/commands"):
            return Response({"ok": True, "command": {"type": "sound", "pattern": "success", "volume": 60}})
        return Response({"accounts_enabled": True, "users": [], "inventory": {}})

    scanner_client._request = paired_request
    assert scanner_client.poll_command()["pattern"] == "success"
    assert scanner_client.remote_display_state()["accounts_enabled"]
    assert scanner_client.remote_display_login(7, "1234")
    assert scanner_client.remote_activate_uid("01ABFF")["status"] == "pending"

    frame = os.path.join(directory, "frame.jpg")
    with open(frame, "wb") as image:
        image.write(b"\xff\xd8test")
    assert scanner_client.publish_diagnostics({"running": True}, frame)["status"] == "pending"

    # Invalid persisted state is ignored safely.
    scanner_client.credentials_path().write_text("not-json")
    assert scanner_client._credentials() == {}

    scanner_client.credentials_path().write_text("[]")
    assert scanner_client._credentials() == {}
    scanner_client._save_credentials({"token": "test"})
    assert scanner_client.credentials_path().stat().st_mode & 0o777 == 0o600
    os.environ["SCANNER_SERVER_URL"] = "http://192.0.2.10:5000"
    for payload in ([], None, "invalid"):
        try:
            scanner_client._response_object(Response(payload))
            raise AssertionError("Malformed server response accepted")
        except scanner_client.requests.RequestException:
            pass

    # Keep damaged and unresolved events for review; do not skip a valid scan.
    scanner_client.queue_path().write_text("bad line\n{}\n\n" + json.dumps(event) + "\n")
    assert scanner_client._read_queue() == [event]
    assert scanner_client.pending_review_count() == 2
    response = Response({"ok": False, "error": "offline_user_unverified"})
    response.status_code = 422
    os.environ["SCANNER_TOKEN"] = "test-token"
    scanner_client._request = lambda *_args, **_kwargs: response
    assert scanner_client.flush_queue() == [response.payload]
    assert scanner_client.pending_review_count() == 3
    assert not scanner_client.queue_path().exists()
    scanner_client._write_queue([event])
    # A malformed acknowledgement must never consume the pending event.
    for payload in ({}, {"ok": "false"}, {"ok": False}, {"ok": True, "error": "failed"}):
        scanner_client._request = lambda *_args, **_kwargs: Response(payload)
        assert scanner_client.flush_queue() == []
        assert scanner_client._read_queue() == [event]

    # Only an explicit permanent booking rejection goes to review.
    invalid = Response({"ok": False, "error": "invalid_request"})
    invalid.status_code = 400
    def reject_request():
        raise scanner_client.requests.HTTPError()
    invalid.raise_for_status = reject_request
    scanner_client._request = lambda *_args, **_kwargs: invalid
    assert scanner_client.remote_book_barcode("another")["queued"]
    following = scanner_client._read_queue()[1]
    assert following["ean"] == "another"
    replies = iter([invalid, Response({"ok": True})])
    scanner_client._request = lambda *_args, **_kwargs: next(replies)
    assert scanner_client.flush_queue() == [invalid.payload, {"ok": True}]
    assert not scanner_client.queue_path().exists()
    assert scanner_client.pending_review_count() == 4

    scanner_client._write_queue([event])
    def offline(*args, **kwargs):
        raise scanner_client.requests.ConnectionError("offline")
    scanner_client._request = offline
    assert scanner_client.flush_queue() == []
    assert scanner_client._read_queue() == [event]
    assert scanner_client.pending_review_count() == 4
    with scanner_client.queue_path().open("ab") as pending:
        pending.write(b'{"partial":')
    assert scanner_client.remote_book_barcode("after-crash")["queued"]
    assert [row["ean"] for row in scanner_client._read_queue()] == [event["ean"], "after-crash"]
    assert scanner_client.pending_review_count() == 5

    rejected = Response({"ok": False})
    rejected.status_code = 401
    scanner_client._request = lambda *_args, **_kwargs: rejected
    assert scanner_client.remote_display_login(7, "1234") is False

    # Concurrent producers cannot overwrite the flush's remaining events.
    import threading
    from concurrent.futures import ThreadPoolExecutor
    scanner_client._write_queue([event])
    entered, release = threading.Event(), threading.Event()
    original_send = scanner_client._send
    def controlled_send(value):
        if value.get("offline"):
            entered.set()
            assert release.wait(5)
            return {"ok": True}
        raise scanner_client.requests.ConnectionError("offline")
    scanner_client._send = controlled_send
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            flushing = pool.submit(scanner_client.flush_queue)
            assert entered.wait(5)
            appending = pool.submit(scanner_client.remote_book_barcode, "new-scan")
            assert appending.result(timeout=2)["queued"]
            release.set()
            assert flushing.result(timeout=5) == [{"ok": True}]
        assert [row["ean"] for row in scanner_client._read_queue()] == ["new-scan"]
    finally:
        release.set()
        scanner_client._send = original_send

    # When the LAN recovers, do not process a withdrawal before the previous
    # offline receipt has reached the central server.
    scanner_client._write_queue([dict(event, ean="restock")])
    sent = []
    with patch.object(scanner_client, "_send", side_effect=lambda e: sent.append(e["ean"]) or {"ok": True}):
        assert scanner_client.remote_book_barcode("withdraw")["queued"]
        assert sent == []
        assert len(scanner_client.flush_queue()) == 2
    assert sent == ["restock", "withdraw"]

    # A backlog is decoded one batch at a time. A partial response, a torn
    # tail or an append during delivery must not remove any later event.
    queue = scanner_client.queue_path()
    pending_events = [dict(event, event_id=f"queued-{i}") for i in range(50)]
    scanner_client._write_queue(pending_events)
    raw = queue.read_bytes().splitlines(keepends=True)
    with queue.open("ab") as pending:
        pending.write(b"damaged-tail\xff\n")
    with patch.object(scanner_client, "_send", side_effect=[
            {"ok": True}, scanner_client.requests.ConnectionError("interrupted")]):
        assert scanner_client.flush_queue() == [{"ok": True}]
    assert queue.read_bytes() == b"".join(raw[1:]) + b"damaged-tail\xff\n"
    with patch.object(scanner_client, "_send", return_value={"ok": True}), \
            patch.object(scanner_client.time, "monotonic", side_effect=[10.0, 11.1]):
        assert len(scanner_client.flush_queue(limit=12)) == 1
    assert scanner_client._read_queue() == pending_events[2:]
    assert scanner_client.pending_review_count() == 6
    with patch.object(scanner_client, "_send", return_value={"ok": True}):
        while queue.exists():
            assert scanner_client.flush_queue(limit=12)

    # A slow diagnostics upload must not block scan input or start a second worker.
    entered.clear()
    release.clear()
    def upload(*args, **kwargs):
        entered.set()
        assert release.wait(5)
    with patch.object(scanner_client, "publish_diagnostics", side_effect=upload), \
            patch.object(scanner_client, "flush_queue") as flushing, \
            patch.object(scanner_client, "sync_review") as review, \
            patch.object(scanner_client, "poll_command", return_value={"type":"sound"}):
        sync = scanner_client.EdgeSync()
        assert entered.wait(5)
        assert sync.command() is None
        flushing.assert_called_once()
        release.set()
        sync.close()
        sync._thread.join(timeout=5)
        assert not sync._thread.is_alive()
        assert sync.command() == {"type":"sound"}
        review.assert_called_once()

    # A rejected camera frame still permits an immediate context refresh.
    rejected_frame = scanner_client.requests.Response()
    rejected_frame.status_code = 400
    ready = threading.Event()
    with patch.object(scanner_client, "publish_diagnostics", side_effect=[
            scanner_client.requests.HTTPError(response=rejected_frame), {"ok": True}]) as diagnostic, \
            patch.object(scanner_client, "flush_queue"), \
            patch.object(scanner_client, "sync_review", side_effect=ready.set), \
            patch.object(scanner_client, "poll_command", return_value=None):
        sync = scanner_client.EdgeSync("frame.jpg")
        try:
            assert ready.wait(5)
        finally:
            sync.close()
            sync._thread.join(timeout=5)
        assert diagnostic.call_count == 2
        assert len(diagnostic.call_args.args) == 1

print("All scanner network pairing tests passed.")
