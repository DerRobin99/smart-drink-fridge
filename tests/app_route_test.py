"""Integration tests for the public web, inventory, and product routes."""

import os
import re
import sqlite3
import sys
import tempfile

sys.path.insert(0, "/app")

database_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
database_file.close()
os.environ["DATABASE_PATH"] = database_file.name
os.environ["SECRET_KEY"] = "ci-route-test-secret"
os.environ["STORNO_PASSWORT"] = "ci-storno"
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

    for path in ("/", "/barcode", "/statistik", "/api/status", "/api/products", "/api/stock"):
        expect(client.get(path), 200)

    dashboard_html = client.get("/dashboard").get_data(as_text=True)
    assert 'class="app-brand" href="/dashboard"' in dashboard_html
    for path in ("/", "/dashboard", "/statistik", "/barcode"):
        html = client.get(path).get_data(as_text=True)
        active = re.findall(r'<a href="([^"]+)" class="active" aria-current="page"[^>]+aria-label="[^"]+">', html)
        assert active == ["/dashboard" if path == "/" else path]
        assert '<span class="nav-short">' in html

    expect(client.get("/service-worker.js"), 200)
    expect(client.get("/api/produkt-suche/not-an-ean"), 400)
    expect(client.get("/produkt/99999"), 404)

    # Input validation for barcode creation.
    expect(client.post("/barcode/speichern", data={"ean": ""}), 400)
    expect(client.post("/barcode/speichern", data={"ean": "123", "aktion": "invalid"}), 400)
    expect(client.post("/barcode/speichern", data={"ean": "123", "modus": "invalid"}), 400)
    expect(
        client.post(
            "/barcode/speichern",
            data={
                "ean": "4000000000001",
                "modus": "neu",
                "aktion": "entnehmen",
                "menge": "1",
                "name": "Integration Cola",
                "marke": "Test Brand",
                "verpackungsinfo": "500 ml",
                "bestand": "5",
                "mindestbestand": "2",
                "sollbestand": "8",
                "preis": "1.50",
                "waehrung": "USD",
            },
        ),
        302,
    )

    conn = sqlite3.connect(database_file.name)
    conn.row_factory = sqlite3.Row
    product = conn.execute(
        "SELECT * FROM produkte WHERE name = 'Integration Cola'"
    ).fetchone()
    assert product is not None
    assert product["waehrung"] == "EUR"
    assert 'name="waehrung"' not in client.get("/barcode").get_data(as_text=True)
    product_id = product["id"]
    assert tuple(conn.execute(
        "SELECT produkt_id,standort_id,menge FROM buchungen WHERE ean=?",
        ("4000000000001",),
    ).fetchone()) == (product_id, 1, 5)
    conn.close()

    products = client.get("/api/products").get_json()["products"]
    stock = client.get("/api/stock").get_json()["stock"]
    assert any(row["id"] == product_id for row in products)
    assert any(row["product_id"] == product_id and row["stock"] == 5 for row in stock)

    for period in ("7", "30", "3m", "6m", "1j", "alle", "invalid"):
        expect(client.get(f"/produkt/{product_id}?zeitraum={period}"), 200)
        expect(client.get(f"/statistik?zeitraum={period}"), 200)

    response = client.post(f"/bestand/{product_id}/plus", data={"next": "/"})
    expect(response, 302)
    assert response.headers["Location"] == "/"
    response = client.post(
        f"/bestand/{product_id}/minus",
        data={"next": f"/produkt/{product_id}"},
    )
    expect(response, 302)
    assert response.headers["Location"] == f"/produkt/{product_id}"
    expect(client.post(f"/bestand/{product_id}/invalid"), 302)
    expect(client.post(f"/bestand/{product_id}/einlagern", data={"menge": "bad"}), 400)
    expect(client.post(f"/bestand/{product_id}/einlagern", data={"menge": "0"}), 400)
    expect(
        client.post(
            f"/bestand/{product_id}/einlagern",
            data={"menge": "2", "preis": "2.00", "waehrung": "USD"},
        ),
        400,
    )
    expect(
        client.post(
            f"/bestand/{product_id}/einlagern",
            data={"menge": "2", "preis": "2.00", "waehrung": "EUR"},
        ),
        302,
    )

    expect(
        client.post(
            f"/produkt/{product_id}/bearbeiten",
            data={
                "name": "Integration Cola Zero",
                "marke": "Test Brand",
                "verpackungsinfo": "500 ml",
                "bestand": "7",
                "mindestbestand": "3",
                "sollbestand": "2",
            },
        ),
        302,
    )
    expect(client.post(f"/produkt/{product_id}/bearbeiten", data={"name": ""}), 302)

    # Add and edit a second barcode for the existing product.
    expect(
        client.post(
            "/barcode/speichern",
            data={
                "ean": "4000000000002",
                "modus": "bestehend",
                "produkt_id": str(product_id),
                "aktion": "einlagern",
                "menge": "6",
            },
        ),
        302,
    )
    expect(
        client.post(
            "/barcode/4000000000002/bearbeiten",
            data={"produkt_id": str(product_id), "aktion": "entnehmen", "menge": "2"},
        ),
        302,
    )
    expect(client.post("/barcode/missing/bearbeiten", data={"produkt_id": product_id}), 404)
    expect(client.post(f"/produkt/{product_id}/barcode/4000000000002/loeschen"), 302)

    correction = f"/bestand/{product_id}/korrigieren"
    expect(client.post(correction, data={"location_id": "1", "count": "6"}), 302)
    expect(client.post(correction, data={"location_id": "1", "count": "6"}), 302)
    expect(client.post(correction, data={"location_id": "9999", "count": "6"}), 400)
    with sqlite3.connect(database_file.name) as conn:
        corrected = conn.execute(
            """SELECT COUNT(*), MAX(bestand_nachher) FROM buchungen
               WHERE quelle='inventory-correction' AND produkt_id=?""", (product_id,)
        ).fetchone()
        assert corrected == (1, 6), corrected

    # A scanner booking exercises all undo validation and success paths.
    conn = sqlite3.connect(database_file.name)
    cursor = conn.execute(
        """
        INSERT INTO buchungen (
            ean, produkt, aktion, menge, bestand_vorher, bestand_nachher,
            quelle, einzelpreis_cent, waehrung, produkt_id, standort_id
        ) VALUES (?, ?, 'Ausgebucht', -1, 8, 7, 'scanner', 150, 'EUR', ?, 1)
        """,
        ("4000000000001", "Integration Cola Zero", product_id),
    )
    booking_id = cursor.lastrowid
    conn.commit()
    conn.close()
    expect(client.post(f"/buchung/{booking_id}/stornieren", data={"passwort": "wrong"}), 403)
    expect(client.post("/buchung/99999/stornieren", data={"passwort": "ci-storno"}), 404)
    expect(client.post(f"/buchung/{booking_id}/stornieren", data={"passwort": "ci-storno"}), 302)
    expect(client.post(f"/buchung/{booking_id}/stornieren", data={"passwort": "ci-storno"}), 302)

    # Settings and language behavior stay usable without optional accounts.
    settings_page = client.get("/einstellungen")
    expect(settings_page, 200)
    settings_html = settings_page.get_data(as_text=True)
    assert "data.current_version !== renderedVersion" in settings_html
    assert "data.reload" not in settings_html
    assert 'href="https://github.com/DerRobin99/smart-drink-fridge"' in settings_html
    assert 'target="_blank" rel="noopener noreferrer"' in settings_html
    update_status = client.get("/einstellungen/update-status")
    expect(update_status, 200)
    assert update_status.get_json()["current_version"]
    expect(
        client.post(
            "/einstellungen",
            data={"show_empty_products": "on", "theme_accent": "invalid"},
        ),
        302,
    )
    for language in ("de", "en", "fr", "invalid"):
        expect(client.get(f"/sprache/{language}"), 302)
    switch = client.get("/sprache/fr?from=settings")
    assert switch.location == "/einstellungen#language-settings"
    french = client.get("/einstellungen").get_data(as_text=True)
    assert 'href="https://github.com/DerRobin99/smart-drink-fridge/edit/main/translations/fr.lang"' in french
    assert "improve_translation" not in french
    assert client.get("/sprache/en?from=https://example.com").location == "/"

    # Deletion is protected while stock exists, then succeeds at zero stock.
    blocked_delete = client.post(f"/produkt/{product_id}/loeschen")
    expect(blocked_delete, 302)
    assert blocked_delete.headers["Location"] == f"/produkt/{product_id}"
    assert client.post('/produkt/1%2F%2Fevil.example/loeschen').status_code == 404
    conn = sqlite3.connect(database_file.name)
    conn.execute("UPDATE produkte SET bestand = 0 WHERE id = ?", (product_id,))
    conn.commit()
    conn.close()
    # An inconsistent cached total must not allow deletion of real location stock.
    blocked_delete = client.post(f"/produkt/{product_id}/loeschen")
    expect(blocked_delete, 302)
    assert blocked_delete.headers["Location"] == f"/produkt/{product_id}"
    expect(client.get(f"/produkt/{product_id}"), 200)
    with sqlite3.connect(database_file.name) as conn:
        conn.execute("UPDATE standort_bestaende SET bestand=0 WHERE produkt_id=?", (product_id,))
    expect(client.post(f"/produkt/{product_id}/loeschen"), 302)
    expect(client.get(f"/produkt/{product_id}"), 404)

    # Activity follows the stored product, falls back to a legacy barcode,
    # and renders deleted product names without a dead link.
    with sqlite3.connect(database_file.name) as conn:
        conn.execute("INSERT INTO standorte(id,name) VALUES(99,'Reserve')")
        reserve_id = conn.execute("INSERT INTO produkte(name,bestand) VALUES('Reserve Only',4)").lastrowid
        conn.execute("INSERT INTO standort_bestaende(produkt_id,standort_id,bestand) VALUES(?,99,4)", (reserve_id,))
        linked_id = conn.execute("INSERT INTO produkte(name) VALUES('Previous product')").lastrowid
        conn.execute("INSERT INTO produkt_barcodes(ean,produkt_id) VALUES('history-code',?)", (reserve_id,))
        conn.executemany(
            "INSERT INTO buchungen(ean,produkt,aktion,produkt_id) VALUES('history-code',?,'Test',?)",
            [("Legacy booking", None), ("Stored booking", linked_id), ("Deleted product", 99999)],
        )
    client.set_cookie("lang", "de")
    dashboard = client.get("/dashboard").get_data(as_text=True)
    assert f'<a href="/produkt/{reserve_id}">Legacy booking</a>' in dashboard
    assert f'<a href="/produkt/{linked_id}">Stored booking</a>' in dashboard
    assert ">Deleted product</a>" not in dashboard and "Deleted product" in dashboard
    card = next(part for part in dashboard.split("</article>") if "Reserve Only</a>" in part)
    assert re.search(r"Gesamt</small>\s*4", card)
    assert "Standard: 0" in card
    assert re.search(r'<button class="minus"[^>]+disabled', card)
    response = client.post(f"/bestand/{reserve_id}/minus", data={"next": "/dashboard"}, follow_redirects=True)
    assert "Für diese Entnahme ist nicht genügend Bestand vorhanden." in response.get_data(as_text=True)
    with sqlite3.connect(database_file.name) as conn:
        assert conn.execute("SELECT bestand FROM produkte WHERE id=?", (reserve_id,)).fetchone()[0] == 4

    expect(client.post("/barcode/history-code/bearbeiten", data={
        "produkt_id": linked_id, "menge": 1, "aktion": "entnehmen",
    }), 302)
    assert f'<a href="/produkt/{reserve_id}">Legacy booking</a>' in client.get("/dashboard").get_data(as_text=True)
    with sqlite3.connect(database_file.name) as conn:
        conn.execute("""INSERT INTO buchungen(ean,produkt,aktion)
                        VALUES ('history-code','Before removing barcode','Test')""")
    expect(client.post(f"/produkt/{linked_id}/barcode/history-code/loeschen"), 302)
    expect(client.post("/barcode/speichern", data={
        "modus": "bestehend", "ean": "history-code", "produkt_id": reserve_id,
    }), 302)
    page = client.get("/dashboard").get_data(as_text=True)
    assert f'<a href="/produkt/{linked_id}">Before removing barcode</a>' in page
    assert f'<a href="/produkt/{reserve_id}">Legacy booking</a>' in page

    print("All route and inventory integration tests passed.")
finally:
    os.unlink(database_file.name)
