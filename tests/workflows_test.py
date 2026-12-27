"""Integration tests for terminal, scanner and lot-aware inventory workflows."""

import csv
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, "/app")
TEMP = tempfile.TemporaryDirectory()
os.environ.update(
    DATABASE_PATH=TEMP.name + "/integration.db",
    SECRET_KEY="local-fixture",
    STORNO_PASSWORT="test-only",
    UPDATE_CHECKER_ENABLED="false",
    SCANNER_DATA_DIR=TEMP.name,
    SCANNER_ID="pi",
)
from csrf_support import CsrfClient

from app import app
from database import DB, init_db, set_settings
from utils.db import get_db
from utils.stock_dates import date_rows, date_status, date_totals

app.test_client_class = CsrfClient
app.config.update(TESTING=True)
COUNT = "/einstellungen/inventur"
REVIEWS = "/einstellungen/scans"
SCAN = "/api/scanner/v1/"
MOBILE = "/api/mobile/v1/"
EDGE = {"Authorization": "Bearer test-pi"}
EARLY = (date.today() - timedelta(days=1)).isoformat()
LATE = (date.today() + timedelta(days=4)).isoformat()


class Workflows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = sqlite3.connect(":memory:")
        with closing(get_db()) as db:
            db.backup(cls.base)

    @classmethod
    def tearDownClass(cls):
        cls.base.close()

    def setUp(self):
        with closing(get_db()) as db, db:
            self.base.backup(db)
            db.execute("INSERT INTO standorte(id,name) VALUES(2,'Reserve')")
            db.execute("""INSERT INTO benutzer(id,name,login_name,password_hash,rolle,aktiv)
                VALUES (1,'Admin','a','test','admin',1),(2,'Sam','s','test','user',1)""")
            db.execute(
                """INSERT INTO scanner_geraete(scanner_id,name,standort_id,api_token_hash)
                VALUES('pi','Kitchen Pi',1,?)""",
                (hashlib.sha256(b"test-pi").hexdigest(),),
            )
            db.execute("""INSERT INTO produkte(id,name,bestand,mindestbestand,sollbestand,preis_cent,waehrung)
                VALUES(1,'Cola',17,2,10,150,'EUR'),(2,'Water',7,1,6,0,'EUR')""")
            db.execute("""INSERT INTO produkt_barcodes(produkt_id,ean,menge,aktion)
                VALUES(1,'one',1,'entnehmen'),(1,'pack',6,'einlagern'),(2,'water',1,'entnehmen')""")
            db.execute("""INSERT INTO standort_bestaende(produkt_id,standort_id,bestand,mindestbestand,sollbestand)
                VALUES(1,1,5,2,10),(1,2,12,1,12),(2,1,3,1,6),(2,2,4,0,4)""")
            db.executemany("INSERT INTO stock_dates VALUES(1,1,?,?)", [(EARLY, 1), (LATE, 2)])
        set_settings(
            {
                "setup_completed": "1",
                "benutzerkonten_aktiv": "1",
                "checkout_mode_enabled": "1",
                "default_location_id": "1",
                "scanner_benutzer_erforderlich": "0",
                "language": "en",
            }
        )
        self.client = app.test_client()
        self.login(1)
        self.n = 0
        worker = patch("scanner_booking._schedule_notification")
        worker.start()
        self.addCleanup(worker.stop)

    def login(self, uid):
        with self.client.session_transaction() as state:
            state.clear()
            state["user_id"] = uid

    def change(self, sql, args=()):
        with closing(get_db()) as db, db:
            db.execute(sql, args)

    def rows(self, sql, args=()):
        with closing(get_db()) as db:
            return [tuple(row) for row in db.execute(sql, args)]

    def stock(self, product=1):
        return [
            r[0]
            for r in self.rows(
                "SELECT bestand FROM standort_bestaende WHERE produkt_id=? ORDER BY standort_id", (product,)
            )
        ]

    def dates(self, location=1):
        return dict(
            self.rows(
                "SELECT best_before,quantity FROM stock_dates WHERE product_id=1 AND location_id=?",
                (location,),
            )
        )

    def post(self, url, code=302, **data):
        response = self.client.post(url, data=data)
        self.assertEqual(response.status_code, code, (url, response.data[:200]))
        return response

    def get(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, (url, response.data[:200]))
        return response.get_data(as_text=True)

    def ticket(self):
        return self.client.get(SCAN + "config", headers=EDGE).json["context"]["ticket"]

    def scan(self, ean="one", status=200, **options):
        self.n += 1
        data = {"ean": ean, "scanner_id": "pi", "event_id": f"scan-{self.n}", **options}
        response = self.client.post(SCAN + "book", json=data, headers=EDGE)
        self.assertEqual(response.status_code, status, response.json)
        return response.json

    def draft(self):
        return json.loads(self.rows("SELECT payload FROM stocktake_drafts")[0][0])

    def start(self, scanner=""):
        self.post(COUNT, action="start", scanner=scanner, location=1)
        return self.draft()["id"]

    def count(self, draft, product, amount, **other):
        self.post(COUNT, action="count", draft=draft, product=product, count=amount, **other)

    def test_edit_preserves_location_overrides_and_rejects_stale_values(self):
        url = "/produkt/1/bearbeiten"
        sql = "SELECT mindestbestand,sollbestand FROM standort_bestaende WHERE produkt_id=1 ORDER BY standort_id"
        self.post(url, name="Cola", marke="Clear", mindestbestand=4, sollbestand=14)
        self.assertEqual(self.rows(sql), [(4, 14), (1, 12)])
        self.change("UPDATE standort_bestaende SET mindestbestand=5,sollbestand=20 WHERE standort_id=1 AND produkt_id=1")
        self.post(url, name="Orange", mindestbestand=4, sollbestand=14)
        self.post(url, name="Orange", mindestbestand=6, sollbestand=16)
        self.assertEqual(self.rows(sql), [(5, 20), (1, 12)])
        self.post(url, 409, name="Old tab", expected_name="Cola")
        self.post(url, 409, name="Old tab", expected_mindestbestand=4)
        self.post(url, 400, name="Invalid", sollbestand="oops")
        self.post(url, 400, name="Invalid", mindestbestand=2**65)
        self.assertEqual(self.rows("SELECT name,marke,mindestbestand,sollbestand FROM produkte WHERE id=1"),
                         [("Orange", "Clear", 6, 16)])
        self.assertIn('name="expected_name" value="Orange"', self.get("/produkt/1"))
        self.post("/produkt/1/zusammenfuehren", 400, ziel_id=2**65)

    def test_barcode_form_handles_url_characters_and_concurrent_changes(self):
        for bad in ("?", "", "0", "1000001", str(2**65)):
            self.post("/barcode/pack/bearbeiten", 400, menge=bad, produkt_id=1)
        self.assertEqual(self.rows("SELECT menge,aktion FROM produkt_barcodes WHERE ean='pack'"), [(6, "einlagern")])
        ean = "SKU/2#4?A%20&5"
        self.post("/barcode/speichern", ean=ean, modus="bestehend", produkt_id=2)
        page = self.get("/produkt/2")
        self.assertIn('action="/barcode/bearbeiten"', page)
        self.assertIn('name="ean" value="SKU/2#4?A%20&amp;5"', page)
        self.assertNotIn("/barcode/SKU", page)
        old = dict(ean=ean, expected_produkt_id=2, expected_menge=1, expected_aktion="entnehmen")
        self.post("/barcode/bearbeiten", produkt_id=1, menge=12, aktion="einlagern", **old)
        self.post("/barcode/bearbeiten", 409, produkt_id=2, **old)
        self.post("/produkt/2/barcode/loeschen", 409, **old)
        self.post("/produkt/1/barcode/loeschen", 409, ean=ean, expected_menge=6)
        query = "SELECT produkt_id,menge,aktion FROM produkt_barcodes WHERE ean=?"
        self.assertEqual(self.rows(query, (ean,)), [(1, 12, "einlagern")])
        self.post("/produkt/1/barcode/loeschen", ean=ean, expected_menge=12)
        self.assertFalse(self.rows(query, (ean,)))

    def test_home_assistant_list_uses_location_scope_and_distinguishes_variants(self):
        path = "/api/home-assistant/shopping-list"
        set_settings({"ha_einkaufsliste_aktiv": "1", "ha_token": "fixture",
                      "ha_url": "https://example.invalid", "shopping_list_scope": "separate"})
        self.change("UPDATE standort_bestaende SET mindestbestand=6,sollbestand=20 WHERE standort_id=1 AND produkt_id=1")
        items = self.client.get(path).json["items"]
        self.assertEqual([(i["location_id"], i["location_name"], i["quantity_needed"]) for i in items],
                         [(1, "Standard", 15)])
        with patch("routes.home_assistant.requests.post"):
            self.assertEqual(self.client.post(path + "/sync").json["added"], ["[Standard] 15x Cola"])
            self.post("/produkt/1/bearbeiten", name="Orange")
            self.assertEqual(self.rows("SELECT item_name FROM ha_location_sync"), [("[Standard] 15x Orange",)])
            self.change("UPDATE produkte SET name='Orange',verpackungsinfo='1 L' WHERE id=2")
            self.change("UPDATE standort_bestaende SET mindestbestand=6,sollbestand=18 WHERE standort_id=1 AND produkt_id=2")
            self.assertCountEqual(self.client.post(path + "/sync").json["added"],
                                  ["[Standard] 15x Orange (#1)", "[Standard] 15x Orange · 1 L (#2)"])
            set_settings({"shopping_list_scope": "shared"})
            self.assertEqual(self.client.get(path).json["items"], [])
            self.assertEqual(len(self.client.post(path + "/sync").json["removed"]), 2)

    def test_home_assistant_token_stays_server_side_and_is_bound_to_url(self):
        from database import get_setting
        from utils.notifications import decrypt_secret

        old, new = "https://first.invalid", "https://second.invalid"
        secret = "long-lived-token-fixture"
        set_settings({"ha_url": old, "ha_token": secret, "ha_einkaufsliste_aktiv": "1"})
        settings = "/einstellungen"
        self.assertNotIn(secret, self.get(settings))
        form = dict(ha_einkaufsliste_aktiv="on", ha_token="", expected_ha_url=old)
        self.post(settings, ha_url=old + "/", **form)
        self.assertEqual(get_setting("ha_token"), "")
        encrypted = get_setting("ha_token_encrypted")
        self.assertEqual(decrypt_secret(encrypted), secret)
        self.assertNotIn(encrypted, self.get(settings))
        self.change("UPDATE produkte SET mindestbestand=18,sollbestand=20 WHERE id=1")
        sync = "/api/home-assistant/shopping-list/sync"
        with patch("routes.home_assistant.requests.post") as call:
            call.return_value.is_redirect = True
            self.assertEqual(self.client.post(sync).status_code, 502)
            self.assertFalse(self.rows("SELECT * FROM ha_shopping_sync"))
            call.return_value.is_redirect = False
            self.assertEqual(self.client.post(sync).json["added"], ["3x Cola"])
            self.assertFalse(call.call_args.kwargs["allow_redirects"])
            self.assertEqual(call.call_args.kwargs["headers"]["Authorization"], f"Bearer {secret}")
            self.post(settings, ha_url=new, **form)
            self.assertEqual(get_setting("ha_url"), old)
            self.assertEqual(get_setting("ha_token_encrypted"), encrypted)
            self.post(settings, ha_url=new, **{**form, "ha_token": "second-token"})
            self.assertEqual(self.client.post(sync).json["added"], ["3x Cola"])
            self.assertTrue(call.call_args.args[0].startswith(new + "/"))
            self.assertEqual(call.call_args.kwargs["headers"]["Authorization"], "Bearer second-token")
            self.post(settings, ha_url=old, **{**form, "ha_token": "stale-token"})
            self.assertEqual(get_setting("ha_url"), new)
            self.post(settings, ha_url=new, expected_ha_url=new, clear_ha_token=1)
            self.assertEqual(get_setting("ha_token_encrypted"), "")
            self.assertEqual(get_setting("ha_einkaufsliste_aktiv"), "0")

    def test_simultaneous_ha_sync_sends_each_item_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from routes.home_assistant import sync_home_assistant_shopping_list_data as sync

        self.change("UPDATE produkte SET mindestbestand=18,sollbestand=20 WHERE id=1")
        set_settings({"ha_einkaufsliste_aktiv": "1", "ha_token": "fixture", "ha_url": "https://example.invalid"})
        sent, release = Event(), Event()

        def send(*args, **kwargs):
            sent.set()
            release.wait(2)
            return unittest.mock.Mock()

        with patch("routes.home_assistant.requests.post", side_effect=send) as call, ThreadPoolExecutor(2) as pool:
            first = pool.submit(sync)
            self.assertTrue(sent.wait(2))
            second = pool.submit(sync)
            try:
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.1)
            finally:
                release.set()
            self.assertEqual(first.result()["added"], ["3x Cola"])
            self.assertEqual(second.result()["unchanged"], ["3x Cola"])
            self.assertEqual(call.call_count, 1)

    def test_pairing_conflict_has_one_owner_and_matching_name(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        ready = Barrier(2)

        def claim_id(name):
            payload = dict(name=name, scanner_id="shared-id", pairing_secret=name * 40)
            with app.test_client() as client:
                ready.wait(timeout=5)
                return client.post(SCAN + "pair", json=payload).status_code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(claim_id, ("A", "B")))
        self.assertCountEqual(results, [200, 409])
        winner = ("A", "B")[results.index(200)]
        self.assertEqual(self.rows("SELECT name,secret_hash FROM scanner_kopplungsanfragen"),
                         [(winner, hashlib.sha256((winner*40).encode()).hexdigest())])
        malformed = {"scanner_id": None, "pairing_secret": "z"*40}
        self.assertEqual(self.client.post(SCAN + "pair", json=malformed).status_code, 400)

    def test_local_usb_assignment_and_inflight_input(self):
        from scanner_booking import book_barcode

        set_settings({"benutzerkonten_aktiv": "0"})
        self.change("UPDATE scanner_geraete SET lokal_erkannt=1,standort_id=2")
        self.assertTrue(book_barcode("one", local_mode_token=""))
        self.assertEqual(self.stock(), [5, 11])
        self.post(COUNT, action="start", location=2, scanner="pi")
        self.assertFalse(book_barcode("one", local_mode_token=""))
        token = self.rows("SELECT token FROM scan_modes")[0][0]
        self.assertTrue(book_barcode("one", local_mode_token=token))
        self.assertEqual(self.draft()["items"][0]["count"], 1)
        self.post(COUNT, action="cancel", draft=self.draft()["id"])
        self.assertFalse(book_barcode("one", local_mode_token=token))
        self.change("UPDATE scanner_geraete SET aktiv=0")
        self.assertFalse(book_barcode("one"))
        self.assertEqual(self.stock(), [5, 11])

    def test_optional_login_cannot_reassign_or_anonymize_an_inflight_scan(self):
        expiry = int(time.time()) + 60
        self.change("INSERT INTO scanner_sessions VALUES('pi',2,?)", (expiry,))
        self.assertEqual(self.scan(expected_session=[0, 0], status=422)["error"], "user_required")
        self.assertEqual(self.scan(expected_session=[1, expiry], status=422)["error"], "user_required")
        with patch("time.time", return_value=expiry):
            self.assertEqual(self.scan(expected_session=[2, expiry], status=422)["error"], "user_required")
            state = self.client.get(SCAN + "display", headers=EDGE).json
            self.assertIsNone(state["user"])
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})
        self.scan(expected_session=[2, expiry])
        self.scan(expected_session=[0, 0])
        self.assertEqual(self.rows("SELECT benutzer_id FROM buchungen ORDER BY id"), [(2,), (None,)])

    def test_scanner_counts_without_consumption(self):
        self.assertIn("Kitchen Pi", self.get(COUNT))
        old = self.ticket()
        draft = self.start("pi")
        self.assertIn("data-watch", self.get(COUNT))
        self.assertEqual(self.scan(status=422, ticket=old)["error"], "mode_changed")
        ticket = self.ticket()
        self.assertEqual(self.scan("pack", ticket=ticket)["count"], 6)
        self.assertEqual(self.scan("pack", ticket=ticket)["count"], 12)
        self.assertEqual(self.scan(ticket=ticket, event_id="last")["count"], 13)
        self.assertEqual(self.scan(ticket=ticket, event_id="last")["count"], 13)
        self.assertEqual(self.client.get(COUNT + "/stand").json["edit"], 3)
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.rows("SELECT * FROM buchungen"), [])
        self.post(COUNT, 409, action="count", draft=draft, product=1, count=1, edit="0")
        self.post(COUNT, action="undo", draft=draft)
        self.assertEqual(self.draft()["items"][0]["count"], 12)
        self.scan("water", ticket=ticket)
        self.post(COUNT, action="undo", draft=draft)
        self.assertNotIn("count", self.draft()["items"][1])
        self.count(draft, 2, 0)
        self.post(COUNT, action="commit", draft=draft)
        self.assertEqual(self.stock(), [12, 12])
        self.assertEqual(self.stock(2), [0, 4])
        self.assertEqual(self.scan(status=422, ticket=ticket)["error"], "mode_changed")
        self.assertEqual(self.rows("SELECT DISTINCT quelle FROM buchungen"), [("inventory-correction",)])
        self.assertEqual(self.client.get(COUNT + "/stand").json["edit"], -1)

    def test_mode_exclusivity_release_and_expiry(self):
        self.post(COUNT, 409, action="start", scanner="pi", location=2)
        draft = self.start()
        self.post(COUNT, action="bind", draft=draft, scanner="pi")
        other = app.test_client()
        with other.session_transaction() as state:
            state["user_id"] = 1
        self.assertEqual(
            other.post(COUNT, data={"action": "start", "scanner": "pi", "location": 1}).status_code, 409
        )
        self.scan("missing", 422, ticket=self.ticket())
        self.post(COUNT, action="release", draft=draft)
        self.post(COUNT, action="bind", draft=draft, scanner="pi")
        ticket = self.ticket()
        self.change("UPDATE scan_modes SET expires_at=1")
        self.assertNotIn("data-watch", self.get(COUNT))
        self.assertEqual(self.scan(ticket=ticket, status=422)["error"], "mode_changed")
        self.post(COUNT, action="cancel", draft=draft)
        self.assertEqual(self.stock(), [5, 12])

    def test_selective_recount(self):
        draft = self.start()
        self.count(draft, 1, 4, reason="breakage", note="broken")
        self.count(draft, 2, 3)
        self.scan("water")
        self.post(COUNT, 409, action="commit", draft=draft)
        items = self.draft()["items"]
        self.assertEqual(items[0]["count"], 4)
        self.assertEqual(items[1]["conflict"], "booking_changed")
        self.assertNotIn("count", items[1])
        self.assertEqual(self.stock(), [5, 12])
        self.count(draft, 2, 2)
        self.post(COUNT, action="commit", draft=draft)
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.dates(), {LATE: 2})
        self.assertEqual(self.rows("SELECT reason,note FROM correction_reasons"), [("breakage", "broken")])

    def test_offline_after_count_or_barcode_change(self):
        set_settings({"benutzerkonten_aktiv": "0"})
        ticket = self.ticket()
        draft = self.start()
        self.count(draft, 1, 4)
        self.count(draft, 2, 3)
        self.post(COUNT, action="commit", draft=draft)
        self.assertEqual(self.scan(status=422, offline=True, ticket=ticket)["error"], "stock_counted")
        self.assertEqual(self.stock(), [4, 12])
        ticket = self.ticket()
        self.change("UPDATE produkt_barcodes SET menge=6,aktion='einlagern' WHERE ean='one'")
        self.assertEqual(self.scan(status=422, offline=True, ticket=ticket)["error"], "barcode_changed")
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.scan("water", offline=True, ticket=ticket)["location_stock"], 2)
        self.change("UPDATE scanner_geraete SET standort_id=2")
        self.assertEqual(self.scan(status=422, offline=True, ticket=ticket)["error"], "scanner_moved")
        self.assertEqual(self.scan(status=422, offline=True)["error"], "context_missing")
        self.assertEqual(self.scan(status=422, offline=True, ticket="bad")["error"], "context_missing")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scan_reviews"), [(5,)])

    def test_confirmed_context_distinguishes_completed_and_abandoned_counts(self):
        set_settings({"benutzerkonten_aktiv": "0"})
        ticket = self.ticket()
        draft = self.start("pi")
        self.post(COUNT, action="cancel", draft=draft)
        self.assertEqual(self.scan(offline=True, ticket=ticket, status=422)["error"], "mode_changed")
        ticket = self.ticket()
        draft = self.start("pi")
        self.count(draft, 1, 5)
        self.count(draft, 2, 3)
        self.post(COUNT, action="commit", draft=draft)
        self.assertEqual(self.scan(offline=True, ticket=ticket, status=422)["error"], "stock_counted")
        self.assertEqual(self.stock(), [5, 12])
        self.assertFalse(self.rows("SELECT * FROM buchungen"))
        ticket = self.ticket()
        self.change("UPDATE produkt_barcodes SET menge=2 WHERE ean='one'")
        self.change("UPDATE produkt_barcodes SET menge=1 WHERE ean='one'")
        self.assertEqual(self.scan(offline=True, ticket=ticket, status=422)["error"], "barcode_changed")
        self.change("UPDATE scanner_geraete SET standort_id=2")
        self.change("UPDATE scanner_geraete SET standort_id=1")
        self.assertEqual(
            self.scan("water", offline=True, ticket=ticket, status=422)["error"], "scanner_moved"
        )

    def test_offline_retry_and_unknown_review(self):
        event = self.scan(event_id="delivered")
        self.assertEqual(self.scan(event_id="delivered", offline=True), event)
        self.assertEqual(
            self.scan(status=422, offline=True, ticket=self.ticket())["error"], "offline_user_unverified"
        )
        self.assertIn("Cola", self.get(REVIEWS))
        form = dict(action="book", product_id=1, location_id=1, quantity=1, direction="entnehmen")
        self.post(REVIEWS + "/1", 400, **form)
        self.post(REVIEWS + "/1", **form, user_id=2)
        self.post(REVIEWS + "/1", **form, user_id=2)
        self.assertEqual(self.stock(), [3, 12])
        self.assertEqual(self.rows("SELECT benutzer_id FROM buchungen WHERE quelle='scanner-review'"), [(2,)])
        self.change("UPDATE produkt_barcodes SET produkt_id=2 WHERE ean='one'")
        resolved = self.get(REVIEWS + "?closed=1")
        self.assertIn("Cola", resolved)
        self.assertIn("Sam", resolved)
        self.assertIn("/journal?booking=2", resolved)
        self.change("UPDATE produkt_barcodes SET produkt_id=1 WHERE ean='one'")
        self.scan("newcode", 422)
        self.assertIn("newcode", self.get(REVIEWS))
        self.assertIn('value="newcode"', self.get("/barcode?ean=newcode"))
        self.post(REVIEWS + "/2", 409, **form, user_id=2)
        self.change("INSERT INTO produkt_barcodes(ean,produkt_id) VALUES('newcode',1)")
        self.post(REVIEWS + "/2", action="included")
        self.login(2)
        self.assertEqual(self.client.get(REVIEWS).status_code, 403)
        self.post(REVIEWS + "/2", 403, action="discard")

    def test_legacy_review_upload(self):
        payload = dict(event_id="old", ean="one", scanner_id="pi", scanned_at=int(time.time()))
        for _ in range(2):
            self.assertTrue(self.client.post(SCAN + "review", headers=EDGE, json=payload).json["ok"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM scan_reviews"), [(1,)])
        self.post(REVIEWS + "/1", action="discard")
        self.assertEqual(self.scan(status=422, event_id="old")["error"], "legacy_review")
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.client.post(SCAN + "review", headers=EDGE, json={}).status_code, 400)

    def test_date_buckets_and_paging(self):
        today = date.today()
        for days, status in [
            (-1, "past_date"),
            (0, "due_week"),
            (7, "due_week"),
            (8, "due_month"),
            (30, "due_month"),
            (31, "later"),
        ]:
            self.assertEqual(date_status((today + timedelta(days=days)).isoformat()), status)
        self.assertEqual(self.client.get("/mhd?period=bad").status_code, 400)
        with closing(get_db()) as db, db:
            db.execute("UPDATE standort_bestaende SET bestand=35 WHERE produkt_id=1 AND standort_id=2")
            db.execute("UPDATE produkte SET bestand=40 WHERE id=1")
            db.executemany(
                "INSERT INTO stock_dates VALUES(1,2,?,1)",
                [((today + timedelta(days=i)).isoformat(),) for i in range(35)],
            )
        self.assertIn("23 × In 8–30 days", self.get("/dashboard"))
        first = self.get("/mhd?product_id=1&location_id=2")
        self.assertEqual(first.count('<section class="work-item">'), 30)
        self.assertIn("page=2", first)
        second = self.get("/mhd?product_id=1&location_id=2&page=2")
        self.assertEqual(second.count('<section class="work-item">'), 5)
        self.assertNotIn((today + timedelta(days=30)).isoformat(), first)
        self.assertIn((today + timedelta(days=30)).isoformat(), second)
        self.assertEqual(
            self.get("/mhd?product_id=1&location_id=2&period=due_week").count('<section class="work-item">'),
            8,
        )

    def test_filtered_date_pages_match_physical_units(self):
        # Leap year, boundaries, very late dates, name ties and incomplete labels.
        today = date(2028, 2, 29)
        batches = {
            (1, 1): [-1, 0, 7, 7, None],
            (1, 2): [8, 9, 30, 30, 31, 31, None, None, 1, 2, 500, -30],
            (2, 1): [None, None, None],
            (2, 2): [7, 7, 7, 7],
        }

        def category(n):
            if n is None:
                return "undated"
            if n < 0:
                return "past_date"
            if n <= 7:
                return "due_week"
            return "due_month" if n <= 30 else "later"

        with closing(get_db()) as db, db:
            db.execute("DELETE FROM stock_dates")
            db.execute("UPDATE produkte SET name='Water'")
            for (p, l), days in batches.items():
                for offset in set(days) - {None}:
                    stamp = (today + timedelta(days=offset)).isoformat()
                    db.execute("INSERT INTO stock_dates VALUES(?,?,?,?)", (p, l, stamp, days.count(offset)))
            for product in (None, 1, 2, 3):
                for location in (None, 1, 2):
                    expected = {}
                    grouped = {}
                    for (p, l), days in batches.items():
                        if product not in (p, None) or location not in (l, None):
                            continue
                        for offset in days:
                            key = category(offset)
                            expected[key] = expected.get(key, 0) + 1
                            stamp = (
                                (today + timedelta(days=offset)).isoformat() if offset is not None else None
                            )
                            grouped[(p, l, stamp)] = (key, days.count(offset))
                    self.assertEqual(date_totals(db, product, location, today), expected)
                    for period in ("", "past_date", "due_week", "due_month", "later", "undated"):
                        found = []
                        while True:
                            page = date_rows(
                                db, product, location, today=today, period=period, limit=2, offset=len(found)
                            )
                            if not page:
                                break
                            found.extend(
                                (r["product_id"], r["location_id"], r["best_before"], r["quantity"])
                                for r in page
                            )
                            self.assertLessEqual(len(found), len(grouped))
                        self.assertCountEqual(
                            found,
                            [
                                (*k, count)
                                for k, (key, count) in grouped.items()
                                if not period or period == key
                            ],
                        )
            db.execute("UPDATE standorte SET aktiv=0 WHERE id=2")
            self.assertEqual(date_totals(db, None, None, today), date_totals(db, None, 1, today))
            self.assertFalse(date_rows(db, location_id=2))

    def test_date_edits_keep_filters_and_confirm_quantity(self):
        path = "/mhd?location_id=1&period=undated"
        response = self.post(
            path,
            action="date",
            product_id=1,
            location_id=1,
            quantity=2,
            from_date="",
            best_before=LATE,
            request_id="first-edit",
        )
        self.assertEqual(response.location, path)
        page = self.get(response.location)
        self.assertIn("Best-before date saved", page)
        self.assertIn("2 × Cola", page)
        self.assertNotIn("Best-before date saved", self.get(path))
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 4})

    def test_dates_assignment_loss_and_undo(self):
        self.assertIn(EARLY, self.get("/mhd"))
        self.assertNotIn(EARLY, self.get("/mhd?location_id=1&period=due_week"))
        self.assertEqual(date_status(None), "undated")
        self.assertEqual(date_status((date.today() + timedelta(days=12)).isoformat()), "due_month")
        self.assertEqual(date_status((date.today() + timedelta(days=31)).isoformat()), "later")
        form = dict(product_id=1, location_id=1, quantity=2, from_date="", action="date", request_id="dated")
        self.post("/mhd", 400, **form, best_before="2026-02-31")
        self.post("/mhd", **form, best_before=LATE)
        self.post("/mhd", **form, best_before=LATE)
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 4})
        self.post("/mhd", 409, **{**form, "request_id": "other"}, best_before=LATE)
        self.scan()
        self.assertEqual(self.dates(), {LATE: 4})
        self.post("/buchung/1/stornieren", passwort="test-only")
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 4})
        self.post(
            "/mhd",
            action="loss",
            product_id=1,
            location_id=1,
            quantity=2,
            from_date=LATE,
            reason="spill",
            note="test",
            request_id="spill",
        )
        self.assertEqual(self.stock(), [3, 12])
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})
        self.assertEqual(self.rows("SELECT reason FROM correction_reasons"), [("spill",)])
        self.post("/mhd", **{**form, "request_id": "new", "from_date": LATE}, best_before="")
        self.assertEqual(self.dates(), {EARLY: 1})

    def test_dates_on_stock_in_and_transfer(self):
        self.post("/bestand/1/einlagern", 400, menge=2, best_before="wrong")
        self.post("/bestand/1/einlagern", menge=2, best_before=LATE)
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 4})
        self.post(
            "/einstellungen/standorte/umlagern",
            product_id=1,
            from_location_id=1,
            to_location_id=2,
            quantity=3,
        )
        self.assertEqual(self.dates(), {LATE: 2})
        self.assertEqual(self.dates(2), {EARLY: 1, LATE: 2})
        self.post("/bestand/1/korrigieren", count=2, location_id=1, reason="breakage")
        self.assertEqual(self.dates(), {})

    def token(self, person=1, key="test"):
        self.change(
            "INSERT INTO mobile_api_tokens(benutzer_id,token_hash) VALUES(?,?)",
            (person, hashlib.sha256(key.encode()).hexdigest()),
        )
        return {"Authorization": f"Bearer {key}"}

    def csv(self, args=""):
        response = self.client.get("/journal.csv" + args)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        return list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig")), delimiter=";"))

    def test_receipt_partial_and_substitute(self):
        shop = "/einstellungen/einkauf"
        self.post(shop, action="add", request_id="add", title="Cola", quantity=12)
        self.post(shop, action="add", request_id="add", title="Cola", quantity=12)
        self.assertIn("Cola", self.get(shop))
        form = dict(
            action="receive",
            location_id=2,
            request_id="recv",
            expected_1=12,
            qty_1=8,
            product_id_1=2,
            unit_price_1="1,50",
            best_before_1=LATE,
        )
        for _ in range(2):
            self.post(shop, **form)
        self.assertEqual(self.stock(2), [3, 12])
        self.assertEqual(self.rows("SELECT menge,erledigt FROM mobile_einkaufsliste"), [(4, 0)])
        self.assertEqual(self.rows("SELECT menge,einzelpreis_cent FROM buchungen"), [(8, 150)])
        self.assertEqual(self.rows("SELECT preis_cent FROM produkte WHERE id=2"), [(80,)])
        self.assertEqual(self.rows("SELECT * FROM stock_dates WHERE product_id=2"), [(2, 2, LATE, 8)])
        self.post(shop, 409, **{**form, "request_id": "stale"})
        form.update(request_id="again", expected_1=4, qty_1=4, currency_1="USD")
        self.post(shop, 409, **form)
        form.update(currency_1="EUR", best_before_1="2023-02-29")
        self.post(shop, 400, **form)
        form.update(best_before_1="", product_id_1=1)
        self.post(shop, **form)
        self.assertEqual(self.stock(), [5, 16])
        self.assertEqual(self.rows("SELECT erledigt FROM mobile_einkaufsliste"), [(1,)])
        self.assertEqual(len(self.csv("?kind=shopping")), 2)

    def test_receipt_prices_round_once_per_product_in_any_order(self):
        shop = "/einstellungen/einkauf"
        self.change("UPDATE standort_bestaende SET bestand=0 WHERE produkt_id=2")
        self.change("UPDATE produkte SET bestand=0 WHERE id=2")
        form = dict(action="receive", location_id=1, request_id="prices")
        for n, (product, price) in enumerate(((2, "0.01"), (1, "2"), (2, "0.02"), (2, "0.01"), (1, "")), 1):
            self.post(shop, action="add", request_id=f"price-{n}", title=f"Drink {n}", quantity=1)
            form.update({f"expected_{n}": 1, f"qty_{n}": 1, f"product_id_{n}": product, f"unit_price_{n}": price})
        self.post(shop, 409, currency_3="USD", **form)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM buchungen"), [(0,)])
        self.assertEqual(self.stock(2), [0, 0])
        self.post(shop, **form)
        self.assertEqual(self.rows("SELECT bestand,preis_cent FROM produkte ORDER BY id"), [(19, 153), (3, 1)])
        self.assertEqual(self.rows("SELECT einzelpreis_cent FROM buchungen ORDER BY id"),
                         [(1,), (200,), (2,), (1,), (150,)])

    def test_checked_receipt_and_mobile_date(self):
        shop = "/einstellungen/einkauf"
        headers = self.token()
        self.post(shop, action="add", request_id="add", title="Cola", quantity=12)
        url = MOBILE + "shopping-list/1"
        self.assertTrue(self.client.patch(url, headers=headers, json={"completed": True}).json["ok"])
        self.assertIn('name="expected_1"', self.get(shop + "?checked=1"))
        form = dict(
            action="receive",
            location_id=1,
            request_id="receive",
            expected_1=12,
            qty_1=8,
            product_id_1=1,
            best_before_1=LATE,
        )
        self.post(shop, 409, **form)
        self.post(shop, **form, checked=1)
        self.assertEqual(
            self.rows("SELECT menge,erledigt,received_at FROM mobile_einkaufsliste"), [(4, 0, None)]
        )
        self.post(shop, **{**form, "request_id": "new", "expected_1": 4, "qty_1": 4})
        self.assertNotIn('name="expected_1"', self.get(shop + "?checked=1"))
        self.post(shop, 409, **{**form, "request_id": "maybe", "expected_1": 4, "qty_1": 4, "checked": 1})
        self.assertEqual(self.stock(), [17, 12])
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 14})
        self.assertEqual(
            self.client.post(
                MOBILE + "book", headers=headers, json={"ean": "pack", "best_before": EARLY}
            ).status_code,
            200,
        )
        self.assertEqual(self.dates(), {EARLY: 7, LATE: 14})
        self.assertEqual(
            self.client.post(
                MOBILE + "book", headers=headers, json={"ean": "one", "best_before": EARLY}
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                MOBILE + "book", headers=headers, json={"ean": "one", "best_before": "bad"}
            ).status_code,
            400,
        )
        dashboard = self.client.get(MOBILE + "dashboard", headers=headers).json
        self.assertEqual(dashboard["products"][0]["bestand"], 23)
        self.assertEqual(dashboard["products"][0]["total_stock"], 35)

    def test_same_name_variants_require_a_choice(self):
        self.change("UPDATE produkte SET name='Cola', marke='A', verpackungsinfo='330 ml' WHERE id=2")
        self.change("UPDATE produkte SET marke='B', verpackungsinfo='500 ml' WHERE id=1")
        self.post("/einstellungen/einkauf", action="add", request_id="variants", title="Cola", quantity=2)
        shop = self.get("/einstellungen/einkauf")
        options = shop.split('name="product_id_1"', 1)[1].split("</select>", 1)[0]
        self.assertNotIn("selected", options)
        for page in [
            options,
            self.get("/mhd"),
            self.get("/einstellungen/nachfuellen"),
            self.get("/journal"),
            self.get("/barcode"),
        ]:
            self.assertIn("Cola · A · 330 ml", page)
            self.assertIn("Cola · B · 500 ml", page)
        self.start()
        self.assertIn("Cola · B · 500 ml", self.get(COUNT))

    def test_logout_keeps_other_push_devices_and_honors_reregistration(self):
        from utils import apns

        one = self.token(1, "first")
        two = self.token(1, "second")
        a, b = "a" * 64, "b" * 64

        def register(headers, token):
            result = self.client.post(MOBILE + "push-device", headers=headers, json={"token": token})
            self.assertEqual(result.status_code, 200)

        register(one, a)
        register(one, b)
        register(two, b)
        self.change("INSERT INTO mobile_push_devices(benutzer_id,device_token_hash,device_token) VALUES(1,'old','legacy')")
        self.assertEqual(self.client.post(MOBILE + "logout", headers=one).status_code, 200)
        self.assertEqual(self.rows("SELECT device_token FROM mobile_push_devices WHERE aktiviert=1"), [(b,)])
        with patch.object(apns, "configured", return_value=True), patch.object(apns, "_provider_token", return_value="fixture"), \
                patch.object(apns.httpx, "Client") as client:
            post = client.return_value.__enter__.return_value.post
            post.return_value.status_code = 200
            self.assertEqual(apns.send_mobile_push("updates", "Title", "Body")["sent"], 1)
            self.assertTrue(post.call_args.args[0].endswith("/" + b))
            self.change("UPDATE benutzer SET aktiv=0 WHERE id=1")
            self.assertEqual(apns.send_mobile_push("updates", "Title", "Body")["sent"], 0)
            self.assertEqual(post.call_count, 1)

    def test_mobile_receipt_atomic(self):
        shop = MOBILE + "shopping-list"
        headers = self.token()
        for title in ("Water", "Cola"):
            self.assertTrue(
                self.client.post(shop, headers=headers, json=dict(title=title, quantity=4)).json["ok"]
            )
        self.assertTrue(self.client.patch(shop + "/2", headers=headers, json={"completed": True}).json["ok"])
        self.assertEqual(self.stock(), [5, 12])
        lines = [
            dict(item_id=1, product_id=2, expected=4, quantity=3, best_before=LATE),
            dict(item_id=2, product_id=1, expected=4, quantity=4, unit_price=0),
        ]

        def receive(h=headers):
            return self.client.post(shop + "/receive", headers=h, json={"location_id": 1, "lines": lines})

        self.assertEqual(receive().status_code, 400)
        headers["Idempotency-Key"] = "abc"
        self.assertEqual(receive().status_code, 409)
        self.assertEqual(self.stock(2), [3, 4])
        self.assertEqual(self.rows("SELECT * FROM buchungen"), [])
        self.client.patch(shop + "/2", headers=headers, json={"completed": False})
        self.assertFalse(receive().json["duplicate"])
        self.assertTrue(receive().json["duplicate"])
        lines[0]["quantity"] = 2
        self.assertEqual(receive().status_code, 409)
        lines[0]["quantity"] = 3
        self.assertEqual(self.stock(), [9, 12])
        self.assertEqual(self.stock(2), [6, 4])
        self.assertEqual(receive(self.token(2, "sam")).status_code, 403)
        lines.append(lines[0])
        self.assertEqual(receive({**headers, "Idempotency-Key": "new"}).status_code, 409)

    def test_refill_scan_at_destination_and_commit_once(self):
        path = "/einstellungen/nachfuellen"
        bind = path + "/scanner"
        set_settings({"scanner_benutzer_erforderlich": "1"})
        self.assertIn("Kitchen Pi", self.get(path))
        fields = dict(scanner="pi", source=2, target=1)
        self.post(bind, qty_2=1, **fields)
        self.post(bind, 409, **fields)
        token = self.rows("SELECT token FROM scan_modes")[0][0]
        self.assertIn("data-watch", self.get(path))
        self.assertEqual(self.scan("pack", ticket=self.ticket())["count"], 6)
        self.assertEqual(self.scan("water", ticket=self.ticket())["count"], 2)
        self.assertEqual(self.client.get(bind).json["edit"], 2)
        self.assertEqual(self.stock(2), [3, 4])
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.rows("SELECT * FROM buchungen"), [])
        form = dict(request_id="fill", source=2, target=1, qty_1=6, qty_2=2, edit=2)
        self.post(path, 409, **form)
        form["mode_token"] = token
        self.post(path, 409, **dict(form, edit=1))
        self.post(path, 409, **dict(form, source=1, target=2))
        self.post(path, 409, **dict(form, qty_2=8))
        self.assertEqual(self.stock(), [5, 12])
        self.post(path, **form)
        self.post(path, **form)
        self.assertEqual(self.client.get(bind).json["edit"], -1)
        self.assertEqual(self.stock(), [11, 6])
        self.assertEqual(self.stock(2), [5, 2])
        self.assertEqual(self.rows("SELECT * FROM buchungen"), [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM bestands_umlagerungen"), [(2,)])
        self.assertEqual(len(self.csv("?kind=transfer&scanner=Pi")), 2)

    def test_release_refill_scan_does_not_move_stock(self):
        path = "/einstellungen/nachfuellen"
        bind = path + "/scanner"
        self.post(bind, scanner="pi", source=1, target=2)
        ticket = self.ticket()
        self.assertEqual(self.scan("pack", ticket=ticket)["mode"], "refill")
        self.assertIn("shortage", self.get(path))
        token = self.rows("SELECT token FROM scan_modes")[0][0]
        self.post(bind, action="cancel", mode_token=token)
        self.assertEqual(self.client.get(bind).json["edit"], -1)
        self.post(path, 409, request_id="later", source=1, target=2, qty_1=2, mode_token=token, edit=1)
        self.assertEqual(self.scan("one", 422, ticket=ticket)["error"], "mode_changed")
        self.assertEqual(self.stock(), [5, 12])

    def test_replays_check_payload_and_keep_the_original_result(self):
        first = self.scan("one", event_id="same-scan")
        self.assertNotIn("_input", first)
        for _ in range(2):
            rejected = self.scan("water", status=422, event_id="same-scan", offline=True)
            self.assertEqual(rejected["error"], "event_needs_review")
            self.assertTrue(rejected["review_recorded"])
        self.assertEqual(self.scan("one", event_id="same-scan", offline=True), first)
        self.assertEqual(self.rows("SELECT ean,reason FROM scan_reviews"), [("water", "event_needs_review")])
        self.assertEqual(self.stock(2), [3, 4])
        headers = {**self.token(), "Idempotency-Key": "same-phone"}
        url = MOBILE + "book"
        original = {"ean": "pack", "best_before": LATE, "location_id": 1}
        result = self.client.post(url, headers=headers, json=original).json
        self.assertTrue(result["ok"])
        for change in ({"ean": "one"}, {"location_id": 2}, {"best_before": EARLY}):
            self.assertEqual(self.client.post(url, headers=headers, json={**original, **change}).status_code, 409)
        self.assertEqual(self.client.post(url, headers=headers, json=original).json, result)
        self.assertEqual(self.stock(), [10, 12])
        self.assertEqual(self.dates(), {LATE: 8})
        self.post("/bestand/1/plus", request_id="same-page")
        self.post("/bestand/1/minus", 409, request_id="same-page")
        self.post("/bestand/1/plus", request_id="same-page")
        self.assertEqual(self.stock(), [11, 12])

    def test_single_actions_deduplicate_and_reject_stale_counts(self):
        path = "/bestand/1/"
        self.assertIn('name="request_id"', self.get("/dashboard"))
        self.assertIn('name="expected_1" value="5"', self.get("/produkt/1"))
        for _ in range(2):
            self.post(path + "minus", request_id="first", booking_location=1)
        self.assertEqual(self.stock(), [4, 12])
        self.post(path + "korrigieren", 409, count=3, location_id=1, expected_1=5, request_id="count")
        self.assertEqual(self.stock(), [4, 12])
        for _ in range(2):
            self.post(path + "korrigieren", count=3, location_id=1, expected_1=4, request_id="count")
            self.post(path + "einlagern", menge=2, best_before=EARLY, request_id="case")
        self.assertEqual(self.dates(), {EARLY: 2, LATE: 1})
        location = "/einstellungen/standorte/"
        self.post(
            location + "bestand",
            409,
            product_id=1,
            location_id=1,
            stock=7,
            expected=8,
            minimum=0,
            target=3,
            request_id="new",
        )
        for _ in range(2):
            self.post(
                location + "umlagern",
                product_id=1,
                from_location_id=1,
                to_location_id=2,
                quantity=3,
                request_id="move",
            )
        self.assertEqual(self.stock(), [2, 15])
        self.assertEqual(self.dates(2), {EARLY: 2, LATE: 1})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM buchungen"), [(3,)])
        self.post(path + "korrigieren", 400, location_id=10**30, count=3)
        self.post("/barcode/speichern", 400, ean="new", name="x", bestand="oops")

    def test_refill_stale_then_success(self):
        refill = "/einstellungen/nachfuellen"
        self.assertIn('data-suggest="5"', self.get(refill))
        form = dict(source=1, target=2, qty_1=2, qty_2=4, request_id="round")
        body = self.post(refill, 409, **form).text
        self.assertIn("shortage", body)
        self.assertIn('value="4"', body)
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.dates(2), {})
        form["qty_2"] = 3
        self.post(refill, **form)
        self.post(refill, **form)
        self.assertEqual(self.stock(), [3, 14])
        self.assertEqual(self.stock(2), [0, 7])
        self.assertEqual(self.rows("SELECT bestand FROM produkte ORDER BY id"), [(17,), (7,)])
        self.assertEqual(self.rows("SELECT * FROM buchungen"), [])
        self.assertEqual(self.dates(2), {EARLY: 1, LATE: 1})
        self.assertEqual(len(self.csv("?location_id=1")), 2)
        self.assertEqual(len(self.csv("?location_id=2")), 2)
        self.assertEqual(self.csv("?location_id=1&product_id=2")[0]["transferred"], "3")
        self.assertEqual(self.csv("?location_id=2&person=Admin")[0]["consumption"], "0")
        self.assertIn("Reserve", self.get("/journal?kind=transfer"))
        self.assertIn("Water", self.get(refill + "?source=1&target=2"))
        self.assertEqual(self.client.get(refill + "?source=1&target=1").status_code, 400)
        self.post(refill, 400, source=1, target=2, qty_1=0)
        self.post(refill, 400, source=1, target=1, qty_1=1)

    def test_loss_does_not_inflate_forecast_rate_or_personal_costs(self):
        headers = self.token()
        self.change("""INSERT INTO buchungen(ean,produkt,aktion,zeitpunkt,menge,quelle,
                       einzelpreis_cent,waehrung,benutzer_id,produkt_id,standort_id)
                       VALUES('one','Cola','Checkout',datetime('now','localtime','-10 days'),-11,
                              'checkout',150,'EUR',1,1,1)""")

        def projection():
            with patch("routes.statistics.render_page", return_value="ok") as page:
                self.get("/statistik")
            return next(row for row in page.call_args.kwargs["forecasts"] if row["produkt_id"] == 1)

        before = projection()
        self.post(
            "/mhd",
            action="loss",
            location_id=1,
            product_id=1,
            quantity=1,
            from_date=EARLY,
            reason="breakage",
            request_id="broken",
        )
        after = projection()
        self.assertEqual(before["daily_rate"], 1)
        self.assertEqual(after["daily_rate"], before["daily_rate"])
        self.assertEqual(after["days_left"], before["days_left"] - 1)
        personal = self.client.get(MOBILE + "statistics", headers=headers).json
        self.assertEqual(personal["totals"]["drinks"], 11)
        self.assertEqual(personal["products"][0]["cost_cent"], 1650)
        self.assertEqual(self.csv("?view=losses")[0]["known_value_cent"], "150")

    def test_merge_preserves_all_dates_and_reversal(self):
        self.change("INSERT INTO stock_dates VALUES(2,1,?,2)", (LATE,))
        self.change("INSERT INTO stock_dates VALUES(2,2,?,3)", (EARLY,))
        self.scan("water")
        self.post("/produkt/2/zusammenfuehren", ziel_id=1)
        self.assertEqual(self.stock(), [7, 16])
        self.assertFalse(self.rows("SELECT * FROM stock_dates WHERE product_id=2"))
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 3})
        self.assertEqual(self.dates(2), {EARLY: 3})
        self.post("/buchung/1/stornieren", passwort="test-only")
        self.assertEqual(self.stock(), [8, 16])
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 4})
        self.assertEqual(self.rows("SELECT bestand FROM produkte WHERE id=1"), [(24,)])

    def test_losses_and_journal(self):
        self.post("/bestand/1/korrigieren", count=4, location_id=1, reason="breakage", note="=1+2")
        self.post("/bestand/2/korrigieren", count=1, location_id=1)
        self.post(
            "/einstellungen/standorte/bestand",
            product_id=2,
            location_id=2,
            stock=0,
            minimum=0,
            target=10,
            reason="forgotten",
        )
        self.assertIn("cause=breakage", self.get("/journal?view=losses"))
        self.assertIn("=1+2", self.get("/journal?cause=breakage&currency=EUR"))
        self.assertEqual(len(self.csv("?cause=breakage&currency=EUR")), 1)
        self.assertFalse(self.csv("?cause=breakage&currency=CHF"))
        self.assertEqual(self.csv("?cause=forgotten")[0]["reason"], "forgotten")
        self.assertEqual(self.client.get("/journal?cause=unknown").status_code, 400)
        self.assertEqual(self.client.get("/journal?currency=123").status_code, 400)
        entries = self.csv("?view=losses")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["cause"], "missing")
        self.assertEqual(entries[0]["unpriced"], "2")
        self.assertEqual(entries[1]["known_value_cent"], "150")
        self.assertEqual(entries[1]["cause"], "breakage")
        self.assertEqual(self.csv("?booking=1")[0]["note"], "'=1+2")
        self.assertEqual(
            self.client.get(MOBILE + "statistics", headers=self.token()).json["totals"]["drinks"], 0
        )
        self.scan()
        self.post("/buchung/4/stornieren", passwort="test-only")
        self.assertEqual(len(self.csv("?scanner=pi")), 2)
        self.assertEqual(len(self.csv("?kind=cancelled")), 1)
        self.assertEqual(self.csv("?kind=scanner")[0]["consumption"], "0")
        self.assertEqual(len(self.csv(f"?from={EARLY}&to={LATE}")), 5)
        self.assertFalse(self.csv(f"?from={LATE}"))
        self.assertIn("Cola", self.get("/journal?booking=4"))
        for query in ("?from=2025-02-30", "?view=x", "?kind=zzz", "?from=2026-01-02&to=2025-01-01"):
            self.assertEqual(self.client.get("/journal" + query).status_code, 400)
        self.login(2)
        for url in ("/journal", "/journal.csv", "/einstellungen/einkauf", "/einstellungen/nachfuellen"):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.post("/mhd", 403, action="date")

    def test_web_and_mobile_devices(self):
        self.assertIn("Reserve", self.get("/dashboard"))
        self.post("/geraet/standort", location_id=2, next="/dashboard")
        self.post("/bestand/1/minus", 409, booking_location=1)
        self.post("/bestand/1/minus", booking_location=2)
        other = app.test_client()
        with other.session_transaction() as state:
            state["user_id"] = 1
        self.assertEqual(other.post("/bestand/1/minus", data={"booking_location": 1}).status_code, 302)
        self.assertEqual(self.stock(), [4, 11])
        self.post("/geraet/standort", location_id=3, code=400)
        self.post("/geraet/standort", location_id="")
        a, b = self.token(), self.token(1, "other")
        self.assertIn("Reserve", self.get("/konto/geraete"))
        self.post("/konto/geraete", device=1, location_id=2, label="Phone")
        self.assertIn("Phone", self.get("/konto/geraete"))
        self.assertEqual(self.client.get(MOBILE + "location", headers=a).json["location"]["location_id"], 2)
        self.assertEqual(self.client.get(MOBILE + "location", headers=b).json["location"]["location_id"], 1)
        self.assertEqual(
            self.client.get(MOBILE + "dashboard", headers=a).json["products"][0]["location_stock"], 11
        )
        self.assertEqual(
            self.client.get(MOBILE + "best-before", headers=b).json["lots"][0]["best_before"], LATE
        )
        for location in ("2", 0, False, 10**30, 77):
            self.assertEqual(
                self.client.put(MOBILE + "location", headers=b, json=dict(location_id=location)).status_code,
                400,
            )
        self.assertEqual(self.client.put(MOBILE + "location", headers=a, json={}).status_code, 400)
        self.assertEqual(self.client.post(MOBILE + "book", headers=a, json={"ean": "one"}).json["stock"], 10)
        self.assertEqual(
            self.client.post(MOBILE + "book", headers=a, json={"ean": "one", "location_id": 1}).json["stock"],
            3,
        )
        self.assertTrue(
            self.client.put(MOBILE + "location", headers=a, json=dict(location_id=None)).json["ok"]
        )
        self.assertEqual(self.stock(), [3, 10])
        self.assertEqual(
            self.rows("SELECT scanner_id FROM buchungen WHERE quelle='ios-app'"), [(None,), (None,)]
        )
        self.login(2)
        self.post("/konto/geraete", 404, device=1, location_id=1)
        self.login(None)
        self.assertEqual(self.client.get("/konto/geraete").status_code, 302)

    def test_basket_rollback_and_success(self):
        self.assertIn("qty_1", self.get("/checkout?basket=1"))
        form = dict(request_id="cart", booking_location=1, qty_1=1, qty_2=4)
        self.post("/checkout/cart", **form)
        self.assertEqual(self.stock(), [5, 12])
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})
        form.update(qty_2=2)
        self.post("/checkout/cart", **form)
        self.post("/checkout/cart", **form)
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.stock(2), [1, 4])
        self.assertEqual(
            self.rows("SELECT benutzer_id,quelle FROM buchungen"), [(1, "checkout"), (1, "checkout")]
        )
        self.post("/checkout/cart", 400, qty_2=-1, request_id="bad")

    def test_nfc_cart(self):
        url = "/checkout/scanner"
        self.post(url, scanner="pi")
        self.assertEqual(self.rows("SELECT * FROM scan_modes"), [])
        self.change("INSERT INTO scanner_sessions VALUES('pi',1,?)", (int(time.time()) + 60,))
        self.post(url, scanner="pi")
        self.post(url, 409, scanner="pi")
        token = self.rows("SELECT token FROM scan_modes")[0][0]
        self.assertIn(token, self.get("/checkout"))
        ticket = self.ticket()
        self.assertEqual(self.scan(ticket=ticket)["mode"], "cart")
        self.assertEqual(self.scan("pack", 422, ticket=ticket)["error"], "insufficient_stock")
        self.assertEqual(self.scan("water", ticket=ticket)["count"], 1)
        self.assertEqual(self.client.get(url).json["edit"], 2)
        self.assertEqual(self.stock(), [5, 12])
        form = dict(request_id="fin", cart=token, qty_1=1, qty_2=1)
        self.post("/checkout/cart", 409, edit=1, **form)
        self.post("/checkout/cart", edit=2, **form)
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.stock(2), [2, 4])
        self.assertEqual(self.rows("SELECT * FROM scanner_sessions"), [])
        self.assertEqual(self.client.get(url).json["edit"], -1)
        self.change("INSERT INTO scanner_sessions VALUES('pi',1,?)", (int(time.time()) + 60,))
        self.post(url, scanner="pi")
        self.scan(ticket=self.ticket())
        self.post(url, action="cancel", cart=self.rows("SELECT token FROM scan_modes")[0][0])
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.rows("SELECT * FROM scan_modes"), [])

    def test_scanner_client_against_server(self):
        """Real HTTP, simulated outage, lost acknowledgement, and a legacy review file."""
        from threading import Thread

        from werkzeug.serving import make_server

        import scanner_client as edge

        set_settings({"benutzerkonten_aktiv": "0"})
        with (
            make_server("127.0.0.1", 0, app, threaded=True) as server,
            tempfile.TemporaryDirectory() as storage,
        ):
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with patch.dict(
                    os.environ,
                    SCANNER_SERVER_URL=f"http://127.0.0.1:{server.server_port}",
                    SCANNER_TOKEN="test-pi",
                    SCANNER_DATA_DIR=storage,
                ):
                    self.assertTrue(edge.publish_diagnostics({"running": True})["ok"])
                    state = edge.remote_display_state(input_only=True)
                    self.assertNotIn("inventory", state)
                    self.assertEqual(state["context"]["location_id"], 1)
                    with patch.object(
                        edge, "_request", side_effect=edge.requests.ConnectionError("link down")
                    ):
                        self.assertTrue(edge.remote_book_barcode("one")["queued"])
                        self.assertTrue(edge.remote_book_barcode("water")["queued"])
                    queued = edge._read_queue()
                    self.assertEqual(len(queued), 2)
                    self.assertEqual(queued[0]["ticket"], state["context"]["ticket"])
                    self.assertIsInstance(queued[0]["scanned_at"], int)
                    self.post("/bestand/1/korrigieren", count=4, location_id=1)
                    results = edge.flush_queue()
                    self.assertEqual(results[0]["error"], "stock_counted")
                    self.assertTrue(results[1]["ok"])
                    self.assertEqual(edge.pending_review_count(), 0)
                    self.assertEqual(self.stock(), [4, 12])
                    self.assertEqual(self.stock(2), [2, 4])
                    self.assertFalse(edge.queue_path().exists())
                    # The server committed the scan but the Pi missed its acknowledgement.
                    edge.publish_diagnostics({"running": True})
                    request = edge._request

                    def lose_response(*args, **kwargs):
                        self.assertEqual(request(*args, **kwargs).status_code, 200)
                        raise edge.requests.Timeout()

                    with patch.object(edge, "_request", side_effect=lose_response):
                        self.assertTrue(edge.remote_book_barcode("water")["queued"])
                    self.assertEqual(self.stock(2), [1, 4])
                    self.assertEqual(edge.flush_queue()[0]["location_stock"], 1)
                    self.assertEqual(self.stock(2), [1, 4])
                    review = edge.queue_path().with_suffix(".review.jsonl")
                    old = json.dumps({"event": edge._event("legacy")})
                    rejected = edge._event("another")
                    self.change(
                        "INSERT INTO scanner_events(event_id,scanner_id,result_json) VALUES(?,?,?)",
                        (rejected["event_id"], "other-scanner", "{}"),
                    )
                    review.write_text("invalid\n{}\n" + json.dumps({"event": rejected}) + "\n" + old + "\n")
                    with patch.object(edge, "_request", side_effect=edge.requests.Timeout):
                        with self.assertRaises(edge.requests.Timeout):
                            edge.sync_review()
                    self.assertEqual(edge.pending_review_count(), 4)
                    edge.sync_review()
                    self.assertIn("invalid_review", review.read_text())
                    edge.sync_review()
                    edge.sync_review()
                    self.assertEqual(edge.pending_review_count(), 3)
                    self.assertIn(old, review.with_suffix(".sent.jsonl").read_text())
                    self.assertEqual(
                        self.rows("SELECT ean FROM scan_reviews ORDER BY id"), [("one",), ("legacy",)]
                    )
            finally:
                server.shutdown()
                thread.join()

    def test_concurrent_review_resolution(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        self.scan("one", 422, offline=True, ticket=self.ticket())
        boundary = Barrier(2)

        def resolve_case(index):
            client = app.test_client()
            with client.session_transaction() as state:
                state["user_id"] = 1
            csrf = client.get("/api/csrf").json["csrf_token"]
            boundary.wait(timeout=5)
            response = client.post(
                REVIEWS + "/1",
                data=dict(
                    action="book",
                    product_id=1,
                    location_id=1,
                    quantity=1,
                    direction="entnehmen",
                    user_id=index,
                    csrf_token=csrf,
                ),
            )
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(resolve_case, [1, 2])), [302, 302])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM buchungen"), [(1,)])
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.rows("SELECT booking_id FROM scan_reviews"), [(1,)])

    def test_reject_inconsistent_backup_before_replacing_current_stock(self):
        import backup

        with tempfile.TemporaryDirectory(dir="/data") as temp:
            path = Path(temp, "invalid.db")
            with closing(sqlite3.connect(path)) as copy:
                with closing(get_db()) as db:
                    db.backup(copy)
                with copy:
                    copy.execute("UPDATE stock_dates SET quantity=15 WHERE best_before=?", (LATE,))
            with self.assertRaises(ValueError):
                backup.restore_backup(path, DB)
            self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})
            with closing(sqlite3.connect(path)) as copy, copy:
                copy.execute(
                    "UPDATE stock_dates SET quantity=2,best_before='2025-02-29' WHERE best_before=?", (LATE,)
                )
            with self.assertRaises(ValueError):
                backup.restore_backup(path, DB)
            self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})
            with closing(sqlite3.connect(path)) as copy, copy:
                copy.execute("INSERT INTO schema_migrations(version,name) VALUES(999,'future')")
            with self.assertRaises(ValueError):
                backup.restore_backup(path, DB)
            self.assertEqual(self.stock(), [5, 12])

    def test_restore_refuses_ambiguous_context_and_invalid_location_stock(self):
        import backup

        for change in (
            "UPDATE produkte SET bestand=999 WHERE id=1",
            "UPDATE standort_bestaende SET bestand=-2 WHERE produkt_id=2",
            "UPDATE standort_bestaende SET bestand=1.5 WHERE produkt_id=2",
            "DELETE FROM standorte WHERE id=2",
            "DELETE FROM produkte WHERE id=1",
            "INSERT INTO scan_instance SELECT instance FROM scan_instance",
            "DELETE FROM scan_instance",
            "DROP TRIGGER scan_accounts_reset; CREATE TRIGGER scan_accounts_reset AFTER UPDATE ON einstellungen BEGIN SELECT 1; END",
        ):
            with self.subTest(change=change), tempfile.TemporaryDirectory(dir="/data") as temp:
                path = Path(temp, "invalid.db")
                with closing(sqlite3.connect(path)) as copy, closing(get_db()) as db:
                    db.backup(copy)
                    copy.executescript(change)
                    self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                before = Path(DB).read_bytes()
                with self.assertRaises(ValueError):
                    backup.restore_backup(path, DB)
                self.assertEqual(Path(DB).read_bytes(), before)

    def test_broken_reversal_history_or_missing_context_trigger_blocks_restore(self):
        import backup

        self.scan()
        self.assertEqual(self.stock(), [4, 12])
        self.assertEqual(self.dates(), {LATE: 2})
        for change in (
            "UPDATE booking_dates SET quantity=2",
            "UPDATE booking_dates SET booking_id=999",
            "UPDATE booking_dates SET best_before='2025-02-29'",
            "DROP TRIGGER scan_barcode_edited",
            "DROP TRIGGER clear_stock_dates",
        ):
            with self.subTest(change=change), tempfile.TemporaryDirectory(dir="/data") as temp:
                path = Path(temp, "invalid.db")
                with closing(sqlite3.connect(path)) as copy, copy:
                    with closing(get_db()) as db:
                        db.backup(copy)
                    copy.execute(change)
                original = path.read_bytes()
                with self.assertRaises(ValueError):
                    backup.restore_backup(path, DB)
                self.assertEqual(original, path.read_bytes())
                self.assertEqual(self.stock(), [4, 12])
                self.assertEqual(self.dates(), {LATE: 2})
        self.post("/buchung/1/stornieren", passwort="test-only")
        self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})

    def test_upgrade_and_restore(self):
        import backup
        import database
        import migrations

        with tempfile.TemporaryDirectory(dir="/data") as temp:
            path = Path(temp, "old.db")
            with (
                patch.object(database, "DB", str(path)),
                patch.object(migrations, "MIGRATIONS", migrations.MIGRATIONS[:18]),
            ):
                init_db()
            with closing(sqlite3.connect(path)) as old, old:
                old.execute("INSERT INTO produkte(id,name,bestand) VALUES(3,'Juice',5)")
                old.execute("INSERT INTO standort_bestaende(produkt_id,standort_id,bestand) VALUES(3,1,5)")
                old.execute(
                    "INSERT INTO bestands_umlagerungen(produkt_id,von_standort_id,zu_standort_id,menge) VALUES(3,1,1,1)"
                )
            before = path.read_bytes()
            set_settings({"backup_path": str(Path(temp, "snapshots")), "benutzerkonten_aktiv": "0"})
            ticket = self.ticket()
            self.start("pi")
            result = backup.restore_backup(path, DB)
            self.assertEqual(before, path.read_bytes())
            self.assertEqual(self.stock(3), [5])
            self.assertIn("Juice", self.get("/mhd?period=undated"))
            self.assertEqual(self.rows("SELECT product_name FROM bestands_umlagerungen"), [("Juice",)])
            self.assertEqual(
                self.rows("SELECT MAX(version) FROM schema_migrations"), [(migrations.MIGRATIONS[-1][0],)]
            )
            set_settings({"backup_path": str(Path(temp, "snapshots"))})
            backup.restore_backup(result["path"], DB)
            self.assertEqual(self.rows("SELECT * FROM scan_modes"), [])
            self.assertEqual(self.stock(), [5, 12])
            self.assertEqual(self.dates(), {EARLY: 1, LATE: 2})
            self.assertEqual(self.scan(offline=True, ticket=ticket, status=422)["error"], "context_missing")
            with closing(sqlite3.connect(path)) as old, old:
                old.execute("DROP TABLE produkte")
            with self.assertRaises(ValueError):
                backup.restore_backup(path, DB)
            self.assertEqual(self.stock(), [5, 12])
            self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])

    def test_cart_release_on_local_pin_switch_or_deactivation(self):
        from utils.auth import clear_scanner_user, set_scanner_user

        self.change("UPDATE scanner_geraete SET lokal_erkannt=1")
        set_scanner_user(1, source="nfc")
        self.post("/checkout/scanner", scanner="pi", booking_location=1)
        self.scan(ticket=self.ticket())
        self.assertIn("data-watch", self.get("/checkout"))
        set_scanner_user(2, source="display")
        self.assertNotIn("data-watch", self.get("/checkout"))
        self.login(2)
        self.post("/checkout/scanner", scanner="pi", booking_location=1)
        self.assertIn("data-watch", self.get("/checkout"))
        clear_scanner_user()
        self.assertNotIn("data-watch", self.get("/checkout"))
        self.assertEqual(self.stock(), [5, 12])
        self.login(1)
        set_scanner_user(1, scanner_id="pi")
        self.post("/checkout/scanner", scanner="pi", booking_location=1)
        self.change("UPDATE benutzer SET aktiv=0 WHERE id=1")
        self.assertFalse(self.rows("SELECT * FROM scan_modes"))
        self.assertFalse(self.rows("SELECT * FROM scanner_sessions"))

    def test_cart_does_not_follow_user_location_or_expiry(self):
        from utils.auth import set_scanner_user

        form = dict(qty_1=1, request_id="confirmed", edit=1, booking_location=1)
        for scenario in ("switch", "expiry", "logout", "moved"):
            set_scanner_user(1, scanner_id="pi")
            self.post("/checkout/scanner", scanner="pi")
            ticket = self.ticket()
            form["cart"] = self.rows("SELECT token FROM scan_modes")[0][0]
            self.assertEqual(self.scan(ticket=ticket)["mode"], "cart")
            if scenario == "switch":
                set_scanner_user(2, scanner_id="pi")
            elif scenario == "expiry":
                self.change("UPDATE scan_modes SET expires_at=1")
            elif scenario == "logout":
                self.post("/abmelden")
                self.assertEqual(self.rows("SELECT * FROM scanner_sessions"), [])
                self.login(1)
            else:
                self.change("UPDATE scanner_geraete SET standort_id=2")
            self.assertEqual(self.client.get("/checkout/scanner").json["edit"], -1)
            self.post("/checkout/cart", 409, **form)
            self.assertEqual(self.scan(ticket=ticket, status=422)["error"], "mode_changed")
        self.assertEqual(self.stock(), [5, 12])

    def test_legacy_and_invalid_scan_data(self):
        for key, bad in (
            ("ean", None),
            ("event_id", []),
            ("scanner_id", False),
            ("ticket", {}),
            ("offline", 1),
        ):
            data = dict(ean="one", event_id="bad", scanner_id="pi")
            data[key] = bad
            self.assertEqual(self.client.post(SCAN + "book", json=data, headers=EDGE).status_code, 400)
        self.assertEqual(self.rows("SELECT * FROM buchungen"), [])
        self.scan("unknown", 422)
        self.change("INSERT INTO produkt_barcodes(ean,produkt_id) VALUES('unknown',2)")
        form = dict(
            action="book",
            direction="einlagern",
            quantity=2,
            product_id=2,
            location_id=2,
            user_id=2,
            best_before=EARLY,
        )
        self.post(REVIEWS + "/1", 400, **{**form, "direction": "entnehmen"})
        self.post(REVIEWS + "/1", 400, **{**form, "user_id": 222})
        self.post(REVIEWS + "/1", 400, **{**form, "best_before": "bad"})
        self.post(REVIEWS + "/1", **form)
        self.assertEqual(self.stock(2), [3, 6])
        self.assertEqual(
            self.rows("SELECT best_before,quantity FROM stock_dates WHERE product_id=2"), [(EARLY, 2)]
        )
        self.post(REVIEWS + "/99", 404, action="discard")


if __name__ == "__main__":
    unittest.main()
