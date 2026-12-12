"""Remote scanner discovery and secure pairing client tests."""

import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

sys.path.insert(0, "/app")

import scanner_client


class ConnectionProbe(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_GET(self):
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
    scanner_client.discover_server = lambda timeout=3: "http://192.0.2.10:5000"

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
    assert saved == {"server_url": "http://192.0.2.10:5000", "token": "claimed-token"}
    assert scanner_client.ensure_pairing()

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
    def offline(*args, **kwargs):
        raise scanner_client.requests.ConnectionError("offline")
    scanner_client._request = offline
    assert scanner_client.flush_queue() == []
    assert scanner_client._read_queue() == [event]
    assert scanner_client.pending_review_count() == 3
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
            release.set()
            assert flushing.result(timeout=5) == [{"ok": True}]
            assert appending.result(timeout=5)["queued"]
        assert [row["ean"] for row in scanner_client._read_queue()] == ["new-scan"]
    finally:
        release.set()
        scanner_client._send = original_send

print("All scanner network pairing tests passed.")
