"""Central scanner API, idempotency and location stock tests."""

import hashlib
import os
import sqlite3
import sys
import tempfile
import io
from pathlib import Path

sys.path.insert(0, "/app")
database_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
database_file.close()
os.environ["DATABASE_PATH"] = database_file.name
os.environ["SECRET_KEY"] = "location-test-secret"
os.environ["STORNO_PASSWORT"] = "location-test-password"
os.environ["UPDATE_CHECKER_ENABLED"] = "false"
scanner_directory = tempfile.TemporaryDirectory()
os.environ["SCANNER_DATA_DIR"] = scanner_directory.name

try:
    from app import app
    from csrf_support import CsrfClient
    app.test_client_class = CsrfClient
    app.config.update(TESTING=True)

    conn = sqlite3.connect(database_file.name)
    conn.execute(
        "INSERT INTO benutzer (id,name,login_name,password_hash,rolle,aktiv) VALUES (99,'Admin','admin','x','admin',1)"
    )
    conn.execute("UPDATE einstellungen SET wert='1' WHERE schluessel='benutzerkonten_aktiv'")
    conn.execute("INSERT INTO standorte (name) VALUES ('Kitchen')")
    location_id = conn.execute("SELECT id FROM standorte WHERE name='Kitchen'").fetchone()[0]
    token = "test-scanner-token"
    conn.execute(
        "INSERT INTO scanner_geraete (scanner_id,name,standort_id,api_token_hash) VALUES (?,?,?,?)",
        ("kitchen-1", "Kitchen scanner", location_id, hashlib.sha256(token.encode()).hexdigest()),
    )
    product_id = conn.execute(
        "INSERT INTO produkte (name,marke,verpackungsinfo,bestand,mindestbestand,sollbestand) VALUES ('Cola','','',3,0,6)"
    ).lastrowid
    conn.execute("INSERT INTO produkt_barcodes (produkt_id,ean) VALUES (?,?)", (product_id, "12345678"))
    conn.execute(
        "INSERT INTO standort_bestaende (produkt_id,standort_id,bestand,mindestbestand,sollbestand) VALUES (?,?,?,?,?)",
        (product_id, location_id, 3, 0, 6),
    )
    conn.commit()
    conn.close()

    client = app.test_client()
    with client.session_transaction() as session:
        session["user_id"] = 99

    # Full location/scanner administration workflow.
    from scanner_diagnostics import publish_local_scanner
    publish_local_scanner("local-auto", "Automatically found scanner")
    locations_page = client.get("/einstellungen/standorte")
    assert locations_page.status_code == 200, (locations_page.status_code, locations_page.headers.get("Location"), locations_page.get_data(as_text=True)[:500])
    conn = sqlite3.connect(database_file.name)
    local_scanner = conn.execute(
        "SELECT id,name,lokal_erkannt FROM scanner_geraete WHERE scanner_id='local-auto'"
    ).fetchone()
    assert local_scanner[1:] == ("Automatically found scanner", 1)
    conn.close()
    assert client.post("/einstellungen/standorte/anlegen", data={"name": ""}).status_code == 400
    assert client.post("/einstellungen/standorte/anlegen", data={"name": "Garage"}).status_code == 302
    assert client.post("/einstellungen/standorte/anlegen", data={"name": "Garage"}).status_code == 409
    conn = sqlite3.connect(database_file.name)
    garage_id = conn.execute("SELECT id FROM standorte WHERE name='Garage'").fetchone()[0]
    conn.close()
    assert client.post(
        f"/einstellungen/scanner/{local_scanner[0]}/bearbeiten",
        data={"name": "Edited local scanner", "location_id": garage_id, "active": "1"},
    ).status_code == 302
    assert client.get("/einstellungen/standorte").status_code == 200
    conn = sqlite3.connect(database_file.name)
    assert conn.execute(
        "SELECT name,standort_id FROM scanner_geraete WHERE id=?", (local_scanner[0],)
    ).fetchone() == ("Edited local scanner", garage_id)
    conn.close()
    assert client.post(
        "/einstellungen/scanner/99999/bearbeiten",
        data={"name": "Missing", "location_id": garage_id, "active": "1"},
    ).status_code == 404
    for invalid_quantity in ('0', '-1', '1000001', 'invalid', ''):
        assert client.post('/einstellungen/standorte/umlagern', data={
            'product_id': product_id, 'from_location_id': location_id,
            'to_location_id': garage_id, 'quantity': invalid_quantity,
        }).status_code == 400
    with sqlite3.connect(database_file.name) as check:
        assert check.execute('SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=?',
                             (product_id, location_id)).fetchone()[0] == 3
        assert check.execute('SELECT COUNT(*) FROM bestands_umlagerungen').fetchone()[0] == 0

    # A LAN scanner may discover the server, but remains blocked until approved.
    pairing_secret = "pairing-secret-with-at-least-thirty-two-characters"
    pairing_data = {
        "scanner_id": "cellar-network",
        "name": "Cellar network scanner",
        "pairing_secret": pairing_secret,
    }
    assert client.post("/api/scanner/v1/pair", json=pairing_data).get_json()["status"] == "pending"
    assert client.post("/api/scanner/v1/pair/status", json=pairing_data).get_json()["status"] == "pending"
    assert client.post(
        "/einstellungen/scanner/kopplung/cellar-network/bestaetigen",
        data={"location_id": garage_id},
    ).status_code == 302
    approved = client.post("/api/scanner/v1/pair/status", json=pairing_data).get_json()
    assert approved["status"] == "approved" and approved["token"]
    assert client.get(
        "/api/scanner/v1/config",
        headers={"Authorization": f"Bearer {approved['token']}"},
    ).get_json()["location"] == "Garage"
    mixed_case = client.post("/api/scanner/v1/pair/status", json={**pairing_data, "scanner_id": "CELLAR-NETWORK"}).get_json()
    assert mixed_case["token"] == approved["token"]
    conflicting = dict(pairing_data, pairing_secret="different-secret-with-at-least-thirty-two-characters")
    assert client.post("/api/scanner/v1/pair", json=conflicting).status_code == 409
    assert client.post("/einstellungen/standorte/config", data={"default_location_id": garage_id, "shopping_list_scope": "bad"}).status_code == 400
    assert client.post("/einstellungen/standorte/config", data={"default_location_id": 9999, "shopping_list_scope": "shared"}).status_code == 400
    assert client.post("/einstellungen/standorte/config", data={"default_location_id": garage_id, "shopping_list_scope": "separate"}).status_code == 302
    assert client.post("/einstellungen/scanner/anlegen", data={"name": "X", "scanner_id": "!", "location_id": garage_id}).status_code == 400
    scanner_response = client.post("/einstellungen/scanner/anlegen", data={"name": "Garage scanner", "scanner_id": "garage-1", "location_id": garage_id})
    assert scanner_response.status_code == 200 and "Scanner-Token" in scanner_response.get_data(as_text=True)
    assert client.post("/einstellungen/scanner/anlegen", data={"name": "Garage scanner", "scanner_id": "garage-1", "location_id": garage_id}).status_code == 409
    assert client.post("/einstellungen/standorte/bestand", data={"product_id": product_id, "location_id": location_id, "stock": 4, "minimum": 1, "target": 8}).status_code == 302
    assert client.post("/einstellungen/standorte/umlagern", data={"product_id": product_id, "from_location_id": location_id, "to_location_id": location_id, "quantity": 1}).status_code == 400
    assert client.post("/einstellungen/standorte/umlagern", data={"product_id": product_id, "from_location_id": location_id, "to_location_id": garage_id, "quantity": 99}).status_code == 409
    assert client.post("/einstellungen/standorte/umlagern", data={"product_id": product_id, "from_location_id": location_id, "to_location_id": garage_id, "quantity": 1}).status_code == 302

    payload = {"event_id": "event-1", "scanner_id": "kitchen-1", "ean": "12345678"}
    assert client.post("/api/scanner/v1/book", json=payload).status_code == 401
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("book", "display/login", "nfc"):
        assert client.post(f"/api/scanner/v1/{path}", headers=headers, json=[1]).status_code == 400
    for path in ("pair", "pair/status"):
        assert client.post(f"/api/scanner/v1/{path}", json=[1]).status_code == 400
    for path in ("display", "commands", "config"):
        assert client.get(f"/api/scanner/v1/{path}").status_code == 401
    assert client.post("/api/scanner/v1/book", json={**payload, "expected_session": [1]}, headers=headers).status_code == 400
    assert client.post("/api/scanner/v1/book", json={**payload, "scanner_id": "wrong"}, headers=headers).status_code == 400
    for invalid_status in ('not json', '[]', '{"updated_at":"bad"}', '{"detected_barcodes":[42]}', ' ' * 50001):
        response = client.post("/api/scanner/v1/diagnostics", headers=headers, data={"status": invalid_status})
        assert response.status_code == 400 and response.get_json()["error"] == "invalid_status"
    assert client.post("/api/scanner/v1/diagnostics", headers=headers, data={
        "frame": (io.BytesIO(b"not an image"), "frame.jpg")
    }).get_json()["error"] == "invalid_frame"
    assert client.post("/api/scanner/v1/display/login", headers=headers, json={"user_id": "invalid"}).status_code == 400
    assert client.post("/api/scanner/v1/display/login", json={"user_id": 1}).status_code == 401
    assert client.post("/api/scanner/v1/nfc", headers=headers, json={"uid": ""}).status_code == 400
    assert client.post("/api/scanner/v1/nfc", headers=headers, json={"uid": "AABBCCDD"}).status_code == 404
    with sqlite3.connect(database_file.name) as history:
        history.execute("INSERT INTO scanner_events (event_id,scanner_id,result_json) VALUES ('interrupted','kitchen-1','{\"processing\":true}')")
    replay = client.post("/api/scanner/v1/book", headers=headers, json={**payload, "event_id": "interrupted"})
    assert replay.status_code == 422 and replay.get_json()["error"] == "event_needs_review"
    response = client.post("/api/scanner/v1/book", json=payload, headers=headers)
    assert response.status_code == 200, response.get_data(as_text=True)
    result = response.get_json()
    assert result["ok"] and result["location"] == "Kitchen"
    duplicate = client.post("/api/scanner/v1/book", json=payload, headers=headers)
    assert duplicate.status_code == 200
    config = client.get("/api/scanner/v1/config", headers=headers)
    assert config.status_code == 200 and config.get_json()["location"] == "Kitchen"

    # Authenticated edge-device APIs carry diagnostics, camera frames, NFC and display state.
    diagnostics = client.post(
        "/api/scanner/v1/diagnostics",
        data={
            "status": '{"running":true,"fps":22.5}',
            "frame": (io.BytesIO(b"\xff\xd8test-frame"), "frame.jpg"),
        },
        headers=headers,
        content_type="multipart/form-data",
    )
    assert diagnostics.status_code == 200
    assert client.get("/api/scanner-diagnostics").get_json()["fps"] == 22.5
    assert client.get("/einstellungen/scanner-diagnose/frame.jpg").status_code == 200
    assert client.post(
        "/einstellungen/scanner-diagnose/ton", data={"pattern": "success", "volume": "75"}
    ).status_code == 302
    command = client.get("/api/scanner/v1/commands", headers=headers).get_json()["command"]
    assert command == {"type": "sound", "pattern": "success", "volume": 75}
    assert client.get("/api/scanner/v1/commands", headers=headers).get_json()["command"] is None

    from utils.auth import hash_rfid
    from werkzeug.security import generate_password_hash
    conn = sqlite3.connect(database_file.name)
    conn.execute(
        "INSERT INTO benutzer (id,name,login_name,password_hash,rfid_hash,rolle,aktiv) VALUES (?,?,?,?,?,?,1)",
        (101, "Edge User", "edge-user", generate_password_hash("1234"), hash_rfid("01ABFF"), "user"),
    )
    conn.commit()
    conn.close()
    nfc = client.post("/api/scanner/v1/nfc", json={"uid": "01ABFF"}, headers=headers)
    assert nfc.status_code == 200 and nfc.get_json()["user"]["name"] == "Edge User"
    display = client.get("/api/scanner/v1/display", headers=headers)
    assert display.status_code == 200 and any(user["name"] == "Edge User" for user in display.get_json()["users"])
    assert client.post(
        "/api/scanner/v1/display/login",
        json={"user_id": 101, "pin": "bad", "duration_seconds": 120}, headers=headers,
    ).status_code == 401
    assert client.post(
        "/api/scanner/v1/display/login",
        json={"user_id": 101, "pin": "1234", "duration_seconds": 120}, headers=headers,
    ).status_code == 200

    # A display must not expose another scanner's latest booking or location stock.
    with sqlite3.connect(database_file.name) as history:
        history.execute("INSERT INTO buchungen(ean,produkt,aktion,quelle,scanner_id,standort_id) VALUES('private','Elsewhere','Entnommen','scanner-api','garage-1',?)", (garage_id,))
    display_data = client.get("/api/scanner/v1/display", headers=headers).get_json()
    assert display_data["booking"]["produkt"] == "Cola"
    assert display_data["inventory"]["units"] == 2
    with sqlite3.connect(database_file.name) as history:
        history.execute("UPDATE standorte SET aktiv=0 WHERE id=?", (location_id,))
    assert client.get("/api/scanner/v1/config", headers=headers).status_code == 401
    with sqlite3.connect(database_file.name) as history:
        history.execute("UPDATE standorte SET aktiv=1 WHERE id=?", (location_id,))

    # Scanner diagnostics page, lookup, status and sound command channel.
    pending = client.post(
        "/api/scanner/v1/book",
        json={**payload, "event_id": "unverified-offline", "offline": True},
        headers=headers,
    )
    assert pending.status_code == 422
    assert pending.get_json()["error"] == "offline_user_unverified"

    assert client.get("/einstellungen/scanner-diagnose").status_code == 200
    assert client.get("/api/scanner-diagnostics").status_code == 200
    assert client.get("/einstellungen/scanner-diagnose/frame.jpg").status_code == 200
    assert client.post("/einstellungen/scanner-diagnose/testscan", data={"ean": "12345678"}).get_json()["ok"]
    assert not client.post("/einstellungen/scanner-diagnose/testscan", data={"ean": "missing"}).get_json()["ok"]
    assert client.post("/einstellungen/scanner-diagnose/ton", data={"pattern": "success", "volume": "75"}).status_code == 302
    assert client.post("/einstellungen/scanner-diagnose/ton", data={"pattern": "invalid", "volume": "75"}).status_code == 400

    # Remote scanner queues during an outage and flushes exactly once later.
    import scanner_client
    os.environ.update({"SCANNER_SERVER_URL": "https://central.example", "SCANNER_ID": "remote-1", "SCANNER_TOKEN": "secret"})

    def offline(*args, **kwargs):
        raise scanner_client.requests.RequestException("offline")

    scanner_client._request = offline
    queued = scanner_client.remote_book_barcode("998877")
    assert queued["queued"] and scanner_client.queue_path().is_file()

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True}

    scanner_client._request = lambda *args, **kwargs: Response()
    assert scanner_client.flush_queue() == [{"ok": True}]
    assert not scanner_client.queue_path().exists()
    assert scanner_client.remote_book_barcode("112233")["ok"]

    conn = sqlite3.connect(database_file.name)
    assert conn.execute(
        "SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=?",
        (product_id, location_id),
    ).fetchone()[0] == 2
    assert conn.execute("SELECT bestand FROM produkte WHERE id=?", (product_id,)).fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM buchungen WHERE scanner_id='kitchen-1'").fetchone()[0] == 1
    conn.close()
    print("All multi-location tests passed.")
finally:
    scanner_directory.cleanup()
    os.unlink(database_file.name)
