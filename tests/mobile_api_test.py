"""Integration coverage for the authenticated native mobile API."""

import os
import sqlite3
import sys
import tempfile

from werkzeug.security import generate_password_hash


sys.path.insert(0, "/app")
database_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
database_file.close()
os.environ["DATABASE_PATH"] = database_file.name
os.environ["SECRET_KEY"] = "ci-mobile-api-secret"
os.environ["UPDATE_CHECKER_ENABLED"] = "false"


def expect(response, status):
    assert response.status_code == status, (
        response.request.path,
        response.status_code,
        response.get_data(as_text=True)[:300],
    )


try:
    from app import app
    from csrf_support import CsrfClient
    app.test_client_class = CsrfClient

    app.config.update(TESTING=True)
    client = app.test_client()

    expect(client.post("/api/mobile/v1/login", json={"login_name": "robin", "password": "1234"}), 409)
    conn = sqlite3.connect(database_file.name)
    conn.execute("UPDATE einstellungen SET wert='1' WHERE schluessel='benutzerkonten_aktiv'")
    conn.execute("UPDATE einstellungen SET wert='en' WHERE schluessel='language'")
    conn.execute(
        "INSERT INTO benutzer (name,login_name,password_hash,rolle) VALUES (?,?,?,?)",
        ("Robin", "robin", generate_password_hash("1234", method="pbkdf2:sha256"), "admin"),
    )
    conn.execute(
        """
        INSERT INTO produkte (name,marke,verpackungsinfo,bestand,mindestbestand,sollbestand,preis_cent,waehrung)
        VALUES ('Cola','Test','500 ml',4,2,8,149,'EUR')
        """
    )
    product_id = conn.execute("SELECT id FROM produkte WHERE name='Cola'").fetchone()[0]
    conn.execute(
        "INSERT INTO produkt_barcodes (ean,produkt_id,menge,aktion) VALUES ('4000000000001',?,1,'entnehmen')",
        (product_id,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO standort_bestaende (produkt_id,standort_id,bestand,mindestbestand,sollbestand) VALUES (?,1,4,2,8)",
        (product_id,),
    )
    conn.commit()
    conn.close()

    expect(client.post("/api/mobile/v1/session"), 401)
    expect(client.post("/api/mobile/v1/login", json={"login_name": "robin", "password": "bad"}), 401)

    web_login = client.post("/anmelden?next=/dashboard", data={"user_id": "1", "password": "1234"})
    expect(web_login, 302)
    session_login = client.post("/api/mobile/v1/session")
    expect(session_login, 200)
    session_headers = {"Authorization": f"Bearer {session_login.get_json()['token']}"}
    expect(client.get("/api/mobile/v1/me", headers=session_headers), 200)

    login = client.post("/api/mobile/v1/login", json={"login_name": "robin", "password": "1234"})
    expect(login, 200)
    token = login.get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    expect(client.get("/api/mobile/v1/me"), 401)
    expect(client.get("/api/mobile/v1/me", headers=headers), 200)
    dashboard = client.get("/api/mobile/v1/dashboard", headers=headers)
    expect(dashboard, 200)
    assert dashboard.get_json()["products"][0]["name"] == "Cola"
    assert dashboard.get_json()["language"] == "en"
    expect(client.get("/api/mobile/v1/statistics", headers=headers), 200)
    expect(client.get("/api/mobile/v1/me", headers={"Authorization": "Bearer "}), 401)
    expect(client.post("/api/mobile/v1/login", json=[1]), 400)
    expect(client.post("/api/mobile/v1/login", json={"login_name": "robin"}), 400)
    for path in ("book", "shopping-list", "push-device"):
        expect(client.post(f"/api/mobile/v1/{path}", headers=headers, json=[1]), 400)
    expect(client.post("/api/mobile/v1/book", headers=headers, json={"ean": ""}), 400)
    expect(client.post("/api/mobile/v1/book", headers=headers, json={"ean": "x", "event_id": []}), 400)
    expect(client.post("/api/mobile/v1/shopping-list", headers=headers, json={"title": "Water", "quantity": "bad"}), 400)
    expect(client.post("/api/mobile/v1/shopping-list", headers=headers, json={"title": ""}), 400)
    expect(client.patch("/api/mobile/v1/shopping-list/99999", headers=headers, json=[1]), 400)
    expect(client.patch("/api/mobile/v1/shopping-list/99999", headers=headers, json={"completed": True}), 404)
    expect(client.delete("/api/mobile/v1/shopping-list/99999", headers=headers), 404)
    expect(client.post("/api/mobile/v1/push-device", headers=headers, json={"environment": "invalid"}), 400)

    booking_headers = {**headers, "Idempotency-Key": "test-booking-1"}
    booking = client.post("/api/mobile/v1/book", headers=booking_headers, json={"ean": "4000000000001"})
    expect(booking, 200)
    assert booking.get_json()["location_stock"] == 3
    replay = client.post("/api/mobile/v1/book", headers=booking_headers, json={"ean": "4000000000001"})
    assert replay.status_code == 200 and replay.get_json() == booking.get_json()
    conn = sqlite3.connect(database_file.name)
    booked_user = conn.execute(
        "SELECT benutzer_id,benutzer_name FROM buchungen ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert booked_user == (1, "Robin")

    shopping = client.post(
        "/api/mobile/v1/shopping-list",
        headers=headers,
        json={"title": "Mineral water", "quantity": 3},
    )
    expect(shopping, 200)
    item_id = shopping.get_json()["items"][0]["id"]
    shopping_path = "/api/mobile/v1/shopping-list"
    for payload in ({"title": None}, {"title": 1}, *(
        {"title": "Water", "quantity": value} for value in (1.5, 0, -1, 1000, True)
    )):
        expect(client.post(shopping_path, headers=headers, json=payload), 400)
    for item in (str(2**63), "1" * 5000):
        expect(client.delete(f"{shopping_path}/{item}", headers=headers), 404)
    for payload in ({}, {"completed": "false"}, {"completed": None}):
        expect(client.patch(f"{shopping_path}/{item_id}", headers=headers, json=payload), 400)
    items = client.get(shopping_path, headers=headers).get_json()["items"]
    assert [(item["id"], item["menge"], item["erledigt"]) for item in items] == [(item_id, 3, 0)]
    expect(client.patch(f"/api/mobile/v1/shopping-list/{item_id}", headers=headers, json={"completed": True}), 200)
    expect(client.delete(f"/api/mobile/v1/shopping-list/{item_id}", headers=headers), 200)
    for invalid in ({"token": None}, {"token": []}, {"token": "token/other"},
                    {"token": "a" * 64, "enabled": "false"}, {"token": "a" * 64, "updates": 1}):
        expect(client.post("/api/mobile/v1/push-device", headers=headers, json=invalid), 400)
    expect(client.post("/api/mobile/v1/push-device", headers=headers, json={
        "token": "a" * 64,
        "enabled": True,
        "low_stock": True,
        "server_offline": False,
        "backup_failed": True,
        "updates": False,
    }), 200)
    conn = sqlite3.connect(database_file.name)
    push_preferences = conn.execute(
        "SELECT benachrichtigungen_aktiv,niedriger_bestand,server_offline,backup_fehler,updates FROM mobile_push_devices"
    ).fetchone()
    conn.close()
    assert push_preferences == (1, 1, 0, 1, 0)

    expect(client.post("/api/mobile/v1/logout", headers=headers), 200)
    expect(client.get("/api/mobile/v1/me", headers=headers), 401)
    print("All native mobile API integration tests passed.")
finally:
    os.unlink(database_file.name)
