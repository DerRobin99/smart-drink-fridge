"""Regression tests for backup safety and consistent stock booking."""

import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/app")

data_directory = tempfile.TemporaryDirectory(dir="/data")
database_file = Path(data_directory.name) / "fridge.db"
backup_directory = Path(data_directory.name) / "backups"
os.environ["DATABASE_PATH"] = str(database_file)
os.environ["SECRET_KEY"] = "ci-reliability-secret"
os.environ["UPDATE_CHECKER_ENABLED"] = "false"

try:
    from app import app
    from csrf_support import CsrfClient
    app.test_client_class = CsrfClient
    from backup import create_backup
    import routes.home_assistant as home_assistant
    import scanner_booking
    from werkzeug.security import generate_password_hash

    app.config.update(TESTING=True)
    admin_client = app.test_client()
    user_client = app.test_client()

    conn = sqlite3.connect(database_file)
    conn.executemany(
        """
        INSERT INTO benutzer (name, login_name, password_hash, rolle, aktiv)
        VALUES (?, ?, ?, ?, 1)
        """,
        [
            ("Admin", "admin", generate_password_hash("admin-pass"), "admin"),
            ("User", "user", generate_password_hash("user-pass"), "user"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO einstellungen (schluessel, wert) VALUES (?, ?)
        ON CONFLICT(schluessel) DO UPDATE SET wert=excluded.wert
        """,
        [
            ("benutzerkonten_aktiv", "1"),
            ("backup_path", str(backup_directory)),
            ("backup_max_backups", "1"),
            ("backup_max_age_days", "0"),
            ("restore_marker", "from-backup"),
        ],
    )
    conn.commit()
    conn.close()

    assert admin_client.post(
        "/anmelden",
        data={"login_name": "admin", "password": "admin-pass"},
    ).status_code == 302
    assert user_client.post(
        "/anmelden",
        data={"login_name": "user", "password": "user-pass"},
    ).status_code == 302

    selected_backup = create_backup(database_file, backup_directory, "selected")
    selected_path = Path(selected_backup["path"])
    conn = sqlite3.connect(database_file)
    conn.execute(
        "UPDATE einstellungen SET wert='changed' WHERE schluessel='restore_marker'"
    )
    conn.commit()
    conn.close()

    for method, path in (
        (user_client.post, "/settings/backup/create"),
        (user_client.get, f"/settings/backup/download/{selected_path.name}"),
        (user_client.post, f"/settings/backup/delete/{selected_path.name}"),
        (user_client.post, f"/settings/backup/restore/{selected_path.name}"),
    ):
        assert method(path).status_code == 403

    response = admin_client.post(
        f"/settings/backup/restore/{selected_path.name}"
    )
    assert response.status_code == 302
    assert selected_path.is_file()
    for browser, name in ((admin_client, "admin"), (user_client, "user")):
        assert "/anmelden" in browser.get("/konto").location
        assert browser.post(
            "/anmelden", data={"login_name": name, "password": name + "-pass"}
        ).status_code == 302
        assert browser.get("/konto").status_code == 200
    conn = sqlite3.connect(database_file)
    assert conn.execute(
        "SELECT wert FROM einstellungen WHERE schluessel='restore_marker'"
    ).fetchone()[0] == "from-backup"

    conn.execute(
        "UPDATE einstellungen SET wert='1' WHERE schluessel='checkout_mode_enabled'"
    )
    product_id = conn.execute(
        """
        INSERT INTO produkte (
            name, bestand, mindestbestand, sollbestand, preis_cent, waehrung
        ) VALUES ('Cola', 7, 1, 8, 150, 'EUR')
        """
    ).lastrowid
    second_location = conn.execute(
        "INSERT INTO standorte (name, aktiv) VALUES ('Garage', 1)"
    ).lastrowid
    conn.execute(
        """
        INSERT OR REPLACE INTO standort_bestaende (
            produkt_id, standort_id, bestand, mindestbestand, sollbestand
        ) VALUES (?, 1, 4, 1, 8)
        """,
        (product_id,),
    )
    conn.execute(
        """
        INSERT INTO standort_bestaende (
            produkt_id, standort_id, bestand, mindestbestand, sollbestand
        ) VALUES (?, ?, 3, 1, 8)
        """,
        (product_id, second_location),
    )
    conn.execute(
        """
        INSERT INTO produkt_barcodes (ean, produkt_id, menge, aktion)
        VALUES ('checkout-code', ?, 1, 'entnehmen'),
               ('scanner-code', ?, 1, 'entnehmen')
        """,
        (product_id, product_id),
    )
    conn.commit()
    conn.close()

    assert user_client.post(
        "/checkout/remove",
        data={"product_id": product_id, "quantity": 2},
    ).status_code == 302
    conn = sqlite3.connect(database_file)
    assert conn.execute(
        "SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=1",
        (product_id,),
    ).fetchone()[0] == 2
    assert conn.execute(
        "SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=?",
        (product_id, second_location),
    ).fetchone()[0] == 3
    assert conn.execute(
        "SELECT bestand FROM produkte WHERE id=?", (product_id,)
    ).fetchone()[0] == 5
    booking_location = conn.execute(
        "SELECT standort_id FROM buchungen WHERE quelle='checkout' ORDER BY id DESC"
    ).fetchone()[0]
    assert booking_location == 1
    conn.close()

    sync_calls = []
    home_assistant.sync_home_assistant_shopping_list_data = (
        lambda: sync_calls.append("synced")
    )
    result = scanner_booking.book_barcode(
        "scanner-code",
        source="ios-app",
        return_details=True,
        user_id=2,
        user_name="User",
    )
    assert result["ok"]
    assert sync_calls == ["synced"]

    # Compilation reuse must not cache rendered data or disable HTML escaping.
    from utils.render import render_page, _compiled_template
    with app.test_request_context('/'):
        assert render_page('{{ marker }}', marker='<first>') == '&lt;first&gt;'
        hits = _compiled_template.cache_info().hits
        assert render_page('{{ marker }}', marker='<second>') == '&lt;second&gt;'
        assert _compiled_template.cache_info().hits == hits + 1

    # Enrollment captures one card and consumption is atomic across callers.
    from concurrent.futures import ThreadPoolExecutor
    from utils.auth import start_rfid_enrollment, capture_rfid_enrollment, consume_rfid_enrollment, hash_rfid
    token = start_rfid_enrollment()
    assert capture_rfid_enrollment("AABBCCDD")
    assert capture_rfid_enrollment("11223344")
    with ThreadPoolExecutor(max_workers=2) as pool:
        digests = list(pool.map(consume_rfid_enrollment, [token, token]))
    assert digests.count(hash_rfid("AABBCCDD")) == 1 and digests.count(None) == 1

    # Invalid legacy product input must not create negative inventory or crash.
    for value in ("invalid", "-1", "1000001"):
        assert admin_client.post("/produkt", data={"ean":"bad", "name":"Bad", "bestand":value}).status_code == 400
    # Deleting an empty product also removes its location records.
    assert admin_client.post("/produkt", data={"ean":"empty-code", "name":"Empty", "bestand":"0"}).status_code == 302
    with sqlite3.connect(database_file) as check:
        empty_id = check.execute("SELECT id FROM produkte WHERE name='Empty'").fetchone()[0]
    assert admin_client.post(f"/produkt/{empty_id}/loeschen").status_code == 302
    with sqlite3.connect(database_file) as check:
        assert check.execute("SELECT COUNT(*) FROM standort_bestaende WHERE produkt_id=?", (empty_id,)).fetchone()[0] == 0
        source_id = check.execute("INSERT INTO produkte(name,bestand) VALUES('Merge source',0)").lastrowid
        target_id = check.execute("INSERT INTO produkte(name,bestand) VALUES('Merge target',0)").lastrowid
        check.execute("INSERT INTO produkt_barcodes(ean,produkt_id) VALUES('reused',?)", (source_id,))
        # An older, identified booking with the same barcode belongs elsewhere.
        check.execute("INSERT INTO buchungen(ean,produkt,aktion,produkt_id) VALUES('reused','Unrelated','Entnommen',?)", (product_id,))
        unrelated_id = check.execute("SELECT last_insert_rowid()").fetchone()[0]
        check.execute("INSERT INTO buchungen(ean,produkt,aktion,produkt_id) VALUES('manual','Merge source','Entnommen',?)", (source_id,))
    assert admin_client.post(f"/produkt/{source_id}/zusammenfuehren", data={"ziel_id":target_id}).status_code == 302
    with sqlite3.connect(database_file) as check:
        assert check.execute("SELECT produkt,produkt_id FROM buchungen WHERE id=?", (unrelated_id,)).fetchone() == ('Unrelated', product_id)
        assert check.execute("SELECT produkt,produkt_id FROM buchungen WHERE ean='manual'").fetchone() == ('Merge target', target_id)

    # The static stylesheet is served separately; page accent remains dynamic.
    style = admin_client.get('/static/app.css')
    assert style.status_code == 200 and style.mimetype == 'text/css'
    assert b'{{' not in style.data and b'.card' in style.data
    fonts = re.findall(r'url\("([^"]+\.woff2)"\)', style.get_data(as_text=True))
    assert fonts and all(path.startswith("fonts/fira-sans/") for path in fonts)
    for path in fonts:
        with admin_client.get("/static/" + path) as font:
            assert font.status_code == 200 and font.data.startswith(b"wOF2")
    settings_html = admin_client.get('/einstellungen').get_data(as_text=True)
    assert '/static/app.css?v=' in settings_html

    # Period summaries, rankings and daily totals must agree and exclude
    # corrections, cancellations and incoming stock. Large stock cannot crash
    # the forecast through an out-of-range calendar date.
    from unittest.mock import patch
    with sqlite3.connect(database_file) as check:
        check.execute('DELETE FROM buchungen')
        check.execute('UPDATE produkte SET bestand=1000000 WHERE id=?', (product_id,))
        for days, quantity, source, cancelled in (
            (0,-2,'web',0), (10,-3,'web',0), (40,-5,'web',0),
            (120,-7,'web',0), (400,-11,'web',0),
            (0,-100,'inventory-correction',0), (0,-100,'storno',0),
            (0,-100,'web',1), (0,100,'web',0),
        ):
            # Old rows use the barcode, while a stored ID takes precedence over it.
            ref = None if days == 0 else product_id
            barcode = "checkout-code" if ref is None else "reused"
            currency = "CHF" if quantity > 0 else None
            check.execute("""INSERT INTO buchungen
                (produkt_id,ean,produkt,aktion,zeitpunkt,menge,quelle,storniert,einzelpreis_cent,waehrung)
                VALUES (?,?,'Cola','Test',datetime('now','localtime',?),?,?,?,?,?)""",
                (ref, barcode, f'-{days} days', quantity, source, cancelled, 10, currency))
    for period, consumed in (('7',2), ('30',5), ('3m',10), ('6m',17), ('1j',17), ('alle',28), ('invalid',5)):
        with patch('routes.statistics.render_page', return_value='ok') as render:
            assert admin_client.get('/statistik?zeitraum='+period).status_code == 200
        context = render.call_args.kwargs
        assert context['stats'] == dict(heute=2,tage7=2,tage30=5,monate3=10,jahr=17,gesamt=28)
        assert sum(row['verbrauch'] for row in context['ranking']) == consumed
        assert sum(row['verbrauch'] for row in context['tage']) == consumed
        assert all(row['produkt_id'] == product_id for row in context['ranking'])
        money = {row["waehrung"]: row for row in context["money_totals"]}
        assert money["EUR"]["verbrauch_cent"] == consumed * 10
        assert money["CHF"]["einkauf_cent"] == 1000
        assert len(context["chart_days"]) == 14
        assert sorted(row["verbrauch"] for row in context["chart_days"])[-2:] == [2, 3]
        forecast = next(row for row in context['forecasts'] if row['produkt_id'] == product_id)
        assert forecast['status'] == 'insufficient_data'

    # Eleven drinks consumed in 30 days: 11 left lasts exactly 30 days.
    # A fractional forecast must still round up to the next whole day.
    with sqlite3.connect(database_file) as check:
        check.execute("""INSERT INTO buchungen
            (produkt_id,ean,produkt,aktion,zeitpunkt,menge,quelle,storniert)
            VALUES (?,'checkout-code','Cola','Test',datetime('now','localtime'),-6,'web',0)""",
            (product_id,))
    for stock, expected_days in ((11, 30), (12, 33)):
        with sqlite3.connect(database_file) as check:
            check.execute('UPDATE produkte SET bestand=? WHERE id=?', (stock, product_id))
        with patch('routes.statistics.render_page', return_value='ok') as render:
            assert admin_client.get('/statistik?zeitraum=7').status_code == 200
        forecast = next(row for row in render.call_args.kwargs['forecasts'] if row['produkt_id'] == product_id)
        assert forecast['consumed_30_days'] == 11
        assert forecast['days_left'] == expected_days, forecast

    with sqlite3.connect(database_file) as check:
        check.execute("UPDATE buchungen SET zeitpunkt='1900-bad' WHERE zeitpunkt=(SELECT MIN(zeitpunkt) FROM buchungen)")
    assert admin_client.get('/statistik').status_code == 200

    # Run the guided stocktake regressions through this existing CI entrypoint.
    import unittest
    from stocktake_test import StocktakeTests
    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(StocktakeTests))
    assert result.wasSuccessful(), "Stocktake regression tests failed"

    print("All reliability regression tests passed.")
finally:
    data_directory.cleanup()
