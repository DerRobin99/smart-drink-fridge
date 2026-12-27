"""Database selection, failure containment and optional native server round trips.

The server test uses only two disposable, dedicated loopback databases provided
by CI. It never uses the application's configured production hosts or drops any
pre-existing schema.
"""

import html
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import workflows_test as wf
from werkzeug.security import generate_password_hash

import backup
from database import DB, get_db_connection, init_db, set_settings
from routes.auth import _login_attempts
from utils.storage import selection, switch
from utils.storage.export import export
from utils.storage.selection import (
    SwitchError,
    Unavailable,
    current,
    directory,
    lock,
    target_profile,
)
from utils.storage.server import open_server
from utils.storage.transfer import compare, sequences, transfer
from utils.system_status import _database_status

URL = "/einstellungen/datenbank"
ADMIN = "test-database-admin"
SERVERS = os.getenv("SDF_TEST_SERVERS") == "1"
PRIVATE = "127.0.0.1:3306,127.0.0.1:5432"


def form(engine):
    return dict(
        action="preview",
        engine=engine,
        host="127.0.0.1",
        database="fridge",
        user="fridge",
        db_password="pgtestpass" if engine == "postgresql" else "matestpass",
        admin_password=ADMIN,
        transport="tls" if os.getenv("DATABASE_CA_FILE") else "private",
    )


class Storage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        wf.Workflows.setUpClass()
        cls.admin_hash = generate_password_hash(ADMIN)

    @classmethod
    def tearDownClass(cls):
        wf.Workflows.tearDownClass()

    def setUp(self):
        self.w = wf.Workflows()
        self.w.setUp()
        self.addCleanup(self.w.doCleanups)
        self.w.change("UPDATE benutzer SET password_hash=? WHERE id=1", (self.admin_hash,))
        self.client = self.w.client
        self.trusted = patch.dict(os.environ, DATABASE_TRUSTED_HOSTS=PRIVATE)
        self.trusted.start()
        self.addCleanup(self.trusted.stop)
        _login_attempts.clear()

    def post(self, payload, expected=200):
        response = self.client.post(URL, data=payload)
        self.assertEqual(response.status_code, expected, response.data[:100])
        for password in (ADMIN, "pgtestpass", "matestpass"):
            self.assertNotIn(password.encode(), response.data)
            self.assertNotIn(password, response.headers.get("Set-Cookie", ""))
        return response

    def preview(self, engine):
        response = self.post(form(engine))
        content = response.get_data(as_text=True)
        self.assertIn("Target checked", content)
        token = re.search('name="token" value="([a-f0-9]+)"', content)[1]
        stored = (directory(DB) / "pending").read_bytes()
        self.assertNotIn(token.encode(), stored)
        self.assertNotIn(form(engine)["db_password"].encode(), stored)
        return dict(action="switch", token=token, confirm="1")

    def test_admin_csrf_demo_password_and_rate_limits(self):
        self.assertIn(URL, self.w.get("/einstellungen"))
        self.assertIn("TLS", self.w.get(URL))
        self.assertEqual(self.client.post(URL, data=form("postgresql"), csrf=False).status_code, 400)
        self.w.login(2)
        self.assertEqual(self.client.get(URL).status_code, 403)
        self.post(form("postgresql"), 403)
        self.w.login(1)
        with patch.dict(wf.app.config, PUBLIC_DEMO=True):
            self.post(form("mariadb"), 403)
        with patch.dict(os.environ, SECRET_KEY="change-me"):
            self.post(form("mariadb"), 403)
        with patch.object(switch, "open_server") as opening:
            self.post({**form("postgresql"), "admin_password": "wrong"}, 403)
            _login_attempts["127.0.0.1"] = [time.monotonic()] * 10
            self.post(form("postgresql"), 429)
            opening.assert_not_called()
        self.post({"action": "switch", "token": "abc"}, 400)
        self.post({"action": "other"}, 400)
        set_settings({"benutzerkonten_aktiv": "0"})
        self.post(form("postgresql"), 302)
        self.assertNotIn(URL, self.w.get("/einstellungen"))

    def test_restore_cannot_turn_an_existing_browser_into_another_account(self):
        with tempfile.TemporaryDirectory(dir="/data") as temp:
            set_settings({"backup_path": temp, "rfid_anlernen_token": "old-token"})
            bearer = self.w.token()
            self.client.post(wf.MOBILE + "push-device", headers=bearer, json={"token": "a"*64})
            snapshot = backup.create_backup(DB, temp)
            self.w.change("UPDATE benutzer SET rolle='user',login_name='other' WHERE id=1")
            browser = wf.app.test_client()
            browser.post("/anmelden", data={"login_name": "other", "password": ADMIN})
            self.assertEqual(browser.get(URL).status_code, 403)
            # A device logged out after the snapshot must stay logged out.
            self.assertEqual(browser.post(wf.MOBILE + "logout", headers=bearer).status_code, 200)
            backup.restore_backup(snapshot["path"], DB)
            response = browser.get(URL)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/anmelden", response.location)
            self.assertEqual(browser.post(wf.MOBILE + "session").status_code, 401)
            self.assertEqual(browser.get(wf.MOBILE + "me", headers=bearer).status_code, 401)
            self.assertEqual(self.w.rows("SELECT aktiviert FROM mobile_push_devices"), [(0,)])
            self.assertEqual(self.w.rows("SELECT wert FROM einstellungen WHERE schluessel='rfid_anlernen_token'"), [("",)])
            browser.post("/anmelden", data={"login_name": "a", "password": ADMIN})
            self.assertEqual(browser.get(URL).status_code, 200)

    def test_account_shutdown_ends_mobile_and_browser_sessions(self):
        bearer = self.w.token()
        self.client.post(wf.MOBILE + "push-device", headers=bearer, json={"token": "a"*64})
        mobile = wf.MOBILE + "me"
        other = wf.app.test_client()
        other.post("/anmelden", data={"login_name": "a", "password": ADMIN})
        self.assertEqual(other.get(URL).status_code, 200)
        self.assertEqual(other.get(mobile, headers=bearer).status_code, 200)
        self.client.post("/einstellungen/benutzer/deaktivieren")
        self.assertEqual(self.w.rows("SELECT aktiviert FROM mobile_push_devices"), [(0,)])
        self.assertEqual(other.get(mobile, headers=bearer).status_code, 401)
        display = wf.SCAN + "display/login"
        pin = {"user_id": 1, "pin": ADMIN}
        self.assertEqual(other.post(display, headers=wf.EDGE, json=pin).status_code, 409)
        self.assertEqual(self.w.rows("SELECT * FROM scanner_sessions"), [])
        set_settings({"benutzerkonten_aktiv": "1"})
        self.assertEqual(other.get(mobile, headers=bearer).status_code, 401)
        self.assertEqual(other.get(URL).status_code, 302)
        for invalid in (False, 1.2, 2**64, "²"):
            self.assertEqual(other.post(display, headers=wf.EDGE, json={**pin, "user_id": invalid}).status_code, 400)
        for invalid in ("²", "9" * 24, str(2**63)):
            self.assertEqual(other.post("/anmelden", data={"user_id": invalid, "password": ADMIN}).status_code, 302)
            self.assertEqual(other.get(URL).status_code, 302)

    def test_failed_request_releases_lease_and_rolls_back(self):
        # A traceback may retain references to an open connection long after
        # the request ends. A switch should not have to wait for GC.
        with self.assertRaises(RuntimeError):
            with wf.app.test_request_context("/dashboard"):
                db = get_db_connection()
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE produkte SET name='Uncommitted' WHERE id=1")
                raise RuntimeError("interrupted request")
        self.assertIsNone(db.lease)
        with lock(DB, exclusive=True, wait=0):
            pass
        self.assertEqual(self.w.rows("SELECT name FROM produkte WHERE id=1"), [("Cola",)])

    def test_input_and_transport_restrictions(self):
        for field, value in (
            ("engine", "ftp"),
            ("host", "/tmp"),
            ("host", "a,b"),
            ("host", "x:5432"),
            ("host", "x dbname=another"),
            ("host", "db..example"),
            ("port", "0"),
            ("port", "65536"),
            ("port", "-1"),
            ("database", "other;drop"),
            ("database", "postgres://other"),
            ("user", "foo\nbar"),
            ("db_password", ""),
            ("transport", "try"),
        ):
            with self.subTest(field=field, value=value):
                self.post({**form("postgresql"), field: value}, 400)
        self.post(form("sqlite"), 400)
        safe = {**form("mariadb"), "host": "db.example", "transport": "tls"}
        self.assertTrue(target_profile(safe).tls)
        self.assertNotIn(safe["db_password"], repr(target_profile(safe)))
        self.post({**safe, "transport": "private"}, 400)
        self.post({**safe, "port": "1", "host": "127.0.0.1"}, 409)
        self.assertEqual(current(DB).engine, "sqlite")

    def test_retention_and_settings_survive_clock_correction_and_legacy_path(self):
        self.assertEqual(backup.configured_backup_dir({"backup_path": "/backups"}), "/data/backups")
        with tempfile.TemporaryDirectory(dir="/data") as temp:
            set_settings({"backup_path": temp, "backup_max_backups": "1", "last_backup": "2099-01-02T03:04:05Z"})
            self.assertIsNone(backup.backup_schedule()["last_backup"])
            earlier = Path(backup.create_backup(DB, temp)["path"])
            future = time.time() + 86400
            os.utime(earlier, (future, future))
            fresh = backup.create_managed_backup("manual")
            self.assertTrue(Path(fresh["path"]).is_file())
            self.assertEqual(fresh["deleted"], [earlier.name])
            self.client.set_cookie("lang", "fr")
            settings = self.w.get("/einstellungen")
            self.assertIn('form="general-settings"', settings)
            self.assertIn('action="/settings/backup/create"', settings)
            self.assertNotIn('formaction="/settings/backup', settings)
            # The apostrophe in d'abord must be part of a JS string, otherwise
            # clicking the button submits the restore without confirmation.
            dialogs = [json.loads(html.unescape(s)) for s in re.findall(r'return confirm\((.*?)\);', settings)]
            self.assertTrue(any("d'abord" in message for message in dialogs))
            self.client.set_cookie("lang", "en")
            set_settings({"backup_path": "/no-such-mount"})
            self.assertIn("The backup settings are invalid.", self.w.get("/einstellungen"))
            self.assertEqual(self.client.post("/settings/backup/create").status_code, 302)
            self.assertEqual(self.client.get("/einstellungen").status_code, 200)

    def test_invalid_stock_does_not_reach_destination(self):
        with patch.object(switch, "open_server") as opening, patch.object(switch, "require_empty"):
            ticket = self.preview("postgresql")
            self.w.change("UPDATE produkte SET bestand=999 WHERE id=1")
            self.post(ticket, 409)
            self.assertEqual(opening.call_count, 1)
            self.assertEqual(current(DB).engine, "sqlite")

    def test_single_use_and_identity_binding(self):
        with patch.object(switch, "open_server") as opening, patch.object(switch, "require_empty"):
            first = self.preview("postgresql")
            last = self.preview("mariadb")
            self.post(first, 409)
            self.post({**last, "token": "x"}, 409)
            self.w.change("UPDATE benutzer SET password_hash='rotated' WHERE id=1")
            self.post(last, 409)
            self.w.change("UPDATE benutzer SET password_hash=? WHERE id=1", (self.admin_hash,))
            self.w.login(1)  # new CSRF session for the same user
            self.post(last, 409)
            ticket = self.preview("mariadb")
            with patch.object(switch, "PREVIEW_SECONDS", -2):
                self.post(ticket, 409)
            with closing(get_db_connection()):
                with self.assertRaisesRegex(SwitchError, "db_busy"):
                    switch.switch(DB, ticket["token"], lambda db: "unused", wait=0.01)
            opening.side_effect = Unavailable()
            self.post(ticket, 409)
            self.post(ticket, 409)
            self.assertEqual(opening.call_count, 4)
        self.assertEqual(current(DB).engine, "sqlite")
        self.assertEqual(self.w.stock(), [5, 12])

    def test_invalid_source_and_copy_failure_never_activate(self):
        with patch.object(switch, "open_server"), patch.object(switch, "require_empty"):
            self.w.change("CREATE TABLE unexpected(id INTEGER)")
            self.post(form("mariadb"), 409)
            self.w.change("DROP TABLE unexpected")
            target = self.preview("mariadb")
            with patch.object(switch, "portable_copy", side_effect=OSError("disk full")):
                self.post(target, 409)
            target = self.preview("mariadb")
            self.w.change("UPDATE stock_dates SET quantity=20")
            self.post(target, 409)
        self.assertEqual(current(DB).engine, "sqlite")
        self.assertEqual(self.w.stock(), [5, 12])

    def test_missing_configuration_and_wrong_key_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "app.db")
            profile = target_profile(form("mariadb"))
            with lock(path, exclusive=True) as handle:
                selection.activate(path, handle, profile)
            self.assertEqual(current(path), profile)
            filename = directory(path) / "selection"
            self.assertNotIn(b"matestpass", filename.read_bytes())
            self.assertEqual(filename.stat().st_mode & 0o777, 0o600)
            with patch.dict(os.environ, SECRET_KEY="different-key"):
                with self.assertRaises(Unavailable):
                    current(path)
            filename.write_bytes(b"bad")
            with self.assertRaises(Unavailable):
                current(path)
            filename.unlink()
            with self.assertRaises(Unavailable):
                current(path)
        with patch("database.connect", side_effect=Unavailable()):
            response = self.client.get("/api/scanner/v1/config", headers=wf.EDGE)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json["error"], "database_unavailable")
            self.assertEqual(self.client.get("/dashboard").status_code, 503)

    def seed_all_tables(self):
        self.mobile_headers = self.w.token()
        self.w.scan(event_id="retained")
        with closing(get_db_connection()) as db, db:
            for sql in (
                "INSERT INTO bestands_umlagerungen(produkt_id,von_standort_id,zu_standort_id,menge) VALUES(1,1,2,1)",
                "INSERT INTO completed_operations(request_id,owner,kind) VALUES('once','admin','stock')",
                "INSERT INTO correction_reasons VALUES(1,'sample','Ä Ö 💧')",
                "INSERT INTO ha_location_sync VALUES('1:1','Cola')",
                "INSERT INTO ha_shopping_sync VALUES(1,'Cola')",
                "INSERT INTO inventory_migration_discrepancies(product_id,previous_total,location_total) VALUES(1,2,1)",
                "INSERT INTO mobile_push_devices(benutzer_id,device_token_hash,device_token) VALUES(1,'hash','token')",
                "INSERT INTO scan_modes VALUES('standby','stocktake','mode','user',1,1,2000000000,'{}')",
                "INSERT INTO scan_reviews(event_id,scanner_id,ean,reason,received_at) VALUES('old','pi','ean','review',1)",
                "INSERT INTO scanner_kopplungsanfragen(scanner_id,name,secret_hash) VALUES('next','Next','secret')",
                "INSERT INTO scanner_sessions VALUES('standby',1,2000000000)",
                "INSERT INTO stocktake_drafts VALUES('user',1,1234567.875,'{}')",
                "INSERT INTO stocktake_reports(completed_at,location_name,user_name,payload) VALUES('now','R','Sam','{}')",
                "INSERT INTO produkte(id,name) VALUES(99,'last deleted')",
                "DELETE FROM produkte WHERE id=99",
            ):
                db.execute(sql)
            db.executemany(
                "INSERT INTO mobile_einkaufsliste(titel) VALUES(?)",
                [(f"Size {n} 💧 ? :name '%'  ",) for n in range(520)],
            )
            self.assertTrue(all(rows for rows, _ in transfer(db).values()))

    def check_backup(self, engine):
        with tempfile.TemporaryDirectory(dir="/data") as temp:
            set_settings({"backup_path": temp})
            result = backup.create_managed_backup("integration")
            with closing(sqlite3.connect(result["path"])) as copy:
                self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(copy.execute("SELECT COUNT(*) FROM mobile_einkaufsliste").fetchone()[0], 520)
            self.w.change("DELETE FROM mobile_einkaufsliste")
            before = backup.restore_backup(result["path"], DB)
            self.assertTrue(Path(before["path"]).is_file())
            self.assertEqual(current(DB).engine, engine)
            self.assertEqual(self.w.rows("SELECT COUNT(*) FROM mobile_einkaufsliste"), [(520,)])
            self.assertEqual(self.w.rows("SELECT * FROM scan_modes"), [])
            self.assertEqual(self.w.rows("SELECT * FROM scanner_sessions"), [])
            self.assertEqual(self.client.get(URL).status_code, 302)
            self.assertEqual(self.client.get(wf.MOBILE + "me", headers=self.mobile_headers).status_code, 401)
            self.client.post("/anmelden", data={"login_name": "a", "password": ADMIN})
            self.assertEqual(self.client.get(URL).status_code, 200)
            renewed = self.client.post(wf.MOBILE + "session")
            self.assertEqual(renewed.status_code, 200)
            self.mobile_headers = {"Authorization": "Bearer " + renewed.json["token"]}
            self.assertEqual(backup.check_database(DB), (True, "ok"))
            self.assertTrue(_database_status()["size"])
            data = BytesIO()
            export(data)
            self.assertTrue(data.getvalue().startswith(b"SQLite format 3"))
            self.assertNotIn(form(engine)["db_password"].encode(), data.getvalue())

    @unittest.skipUnless(SERVERS and os.getenv("DATABASE_CA_FILE"), "requires disposable TLS servers")
    def test_servers_verify_certificates_names_and_credentials(self):
        for engine in ("postgresql", "mariadb"):
            fields = form(engine)
            with closing(open_server(target_profile(fields), new=True)) as db:
                if db.postgres:
                    self.assertTrue(
                        db.run("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()[0]
                    )
                else:
                    self.assertTrue(db.run("SHOW SESSION STATUS LIKE 'Ssl_cipher'").fetchone()[1])
            for bad in ({"host": "localhost"}, {"db_password": "wrong"}):
                with self.assertRaises(Unavailable):
                    open_server(target_profile({**fields, **bad}), new=True)
            with patch.dict(os.environ, DATABASE_CA_FILE=""):
                with self.assertRaises(Unavailable):
                    open_server(target_profile(fields), new=True)

    @unittest.skipUnless(SERVERS, "requires disposable PostgreSQL and MariaDB servers")
    def test_switch_servers_and_return_to_fresh_sqlite(self):
        self.seed_all_tables()
        self.check_postgres_rollback()
        old = None
        for index, engine in enumerate(("postgresql", "mariadb", "sqlite")):
            with self.subTest(engine=engine):
                if engine == "sqlite":
                    self.check_failed_cutover()
                ticket = self.preview(engine)
                # Changes after preview must be included. Verify both logical
                # idempotency and a new booking on each subsequent engine.
                self.w.scan("pack", event_id=f"new-{index}")
                if old is None:
                    old = Path(DB).read_bytes()
                with closing(get_db_connection()) as db:
                    db.execute("BEGIN")
                    expected, counters = transfer(db), sequences(db)
                if not index:
                    self.switch_with_reader(ticket)
                else:
                    self.post(ticket, 303)
                init_db()
                self.assertEqual(Path(DB).read_bytes(), old)
                active = current(DB)
                self.assertEqual(active.engine, engine)
                self.assertEqual(active.receipt["tables"], len(expected))
                self.assertEqual(active.receipt["rows"], sum(item[0] for item in expected.values()))
                with closing(get_db_connection()) as db:
                    db.execute("BEGIN")
                    compare(db, expected, counters)
                for secret in (b"matestpass", b"pgtestpass"):
                    self.assertNotIn(secret, (directory(DB) / "selection").read_bytes())
                downloaded = self.client.post(URL, data=dict(action="download", admin_password=ADMIN))
                self.assertEqual(downloaded.status_code, 200)
                with tempfile.TemporaryDirectory() as directory_path:
                    snapshot = Path(directory_path, "download.db")
                    snapshot.write_bytes(downloaded.data)
                    downloaded.close()
                    with closing(sqlite3.connect(snapshot)) as copy:
                        compare(copy, expected, counters)
                self.post(ticket, 409)
                self.assertEqual(self.w.stock(), [10 + 6 * index, 12])
                self.w.scan(event_id="retained")
                self.assertEqual(self.w.stock(), [10 + 6 * index, 12])
                self.assertEqual(self.w.dates(), {wf.LATE: 2})
                self.assertEqual(self.w.rows("SELECT COUNT(*) FROM scanner_events"), [(index + 2,)])
                with closing(get_db_connection()) as db, db:
                    key = db.execute("INSERT INTO produkte(name) VALUES(?)", ("A ' ? :id % 💧",)).lastrowid
                    self.assertEqual(key, 100 + index)
                for path in (
                    URL,
                    "/dashboard",
                    "/mhd",
                    "/journal",
                    "/statistik",
                    "/konto",
                    "/einstellungen",
                    "/einstellungen/standorte",
                    "/checkout",
                ):
                    self.w.get(path)
                self.assertEqual(
                    self.client.get(
                        wf.MOBILE + "statistics", headers=self.mobile_headers
                    ).status_code,
                    200,
                )
                self.assertTrue(self.w.csv())
                self.test_failed_request_releases_lease_and_rolls_back()
                if engine != "sqlite":
                    self.check_interrupted_push_upgrade()
                self.check_backup(engine)
                self.check_home_assistant()
        self.post(form("postgresql"), 409)
        self.post(form("mariadb"), 409)
        self.assertNotEqual(current(DB).path(DB), Path(DB))
        self.assertEqual(Path(DB).read_bytes(), old)

    def check_interrupted_push_upgrade(self):
        # Simulate a restart after ALTER TABLE but before the version commit
        # on the disposable server created by the native round-trip test.
        with closing(get_db_connection()) as db, db:
            db.execute("DELETE FROM schema_migrations WHERE version=22")
            db.execute("UPDATE sdf_metadata SET schema_version=21 WHERE id=1")
        with self.assertRaises(Unavailable):
            get_db_connection()
        init_db()
        init_db()
        self.assertEqual(self.w.rows("SELECT api_token_id FROM mobile_push_devices"), [(None,)])
        self.assertEqual(self.w.rows("SELECT schema_version FROM sdf_metadata"), [(22,)])

    def check_postgres_rollback(self):
        ticket = self.preview("postgresql")
        before = Path(DB).read_bytes()
        from utils.storage import transfer as copying

        original_write = copying._write_batch
        injected = []

        def interrupt_after_write(db, table, rows):
            original_write(db, table, rows)
            if table.name == "mobile_einkaufsliste":
                injected.append(len(rows))
                raise Unavailable()

        with patch.object(copying, "_write_batch", interrupt_after_write):
            self.post(ticket, 409)
        self.assertTrue(injected)
        self.assertEqual(current(DB).engine, "sqlite")
        self.assertEqual(Path(DB).read_bytes(), before)
        with closing(open_server(target_profile(form("postgresql")), new=True)) as server:
            self.assertFalse(copying.database_objects(server))

    def check_home_assistant(self):
        from routes.home_assistant import sync_home_assistant_shopping_list_data

        set_settings(
            {
                "ha_einkaufsliste_aktiv": "1",
                "ha_url": "https://example.invalid",
                "ha_token": "fixture",
                "shopping_list_scope": "separate",
            }
        )
        with patch("routes.home_assistant.requests.post") as post:
            result = sync_home_assistant_shopping_list_data()
            self.assertTrue(result["success"])
            self.assertTrue(post.called)
        set_settings({"ha_einkaufsliste_aktiv": "0"})
        self.w.change("INSERT INTO ha_location_sync VALUES('1:1','Cola')")
        self.w.change("INSERT INTO ha_shopping_sync VALUES(1,'Cola')")

    def check_failed_cutover(self):
        # Alter a single field while keeping row counts, IDs, table structure
        # and SQLite integrity intact. A count-only comparison would miss this.
        real_copy = switch.portable_copy
        original = current(DB)

        def damaged_copy(source, path):
            result = real_copy(source, path)
            if path.name.startswith("active-"):
                with closing(sqlite3.connect(path)) as copy, copy:
                    copy.execute("UPDATE produkte SET name='different' WHERE id=1")
            return result

        for failure in ("cell", "publish"):
            ticket = self.preview("sqlite")
            with closing(get_db_connection()) as db:
                db.execute("BEGIN")
                expected, counters = transfer(db), sequences(db)
            if failure == "cell":
                interruption = patch.object(switch, "portable_copy", damaged_copy)
            else:
                interruption = patch.object(selection.os, "replace", side_effect=OSError("read-only volume"))
            with interruption:
                response = self.post(ticket, 409)
            if failure == "cell":
                self.assertIn(b"Data mismatch", response.data)
            self.assertEqual(current(DB), original)
            with closing(get_db_connection()) as db:
                db.execute("BEGIN")
                compare(db, expected, counters)
            self.w.change("UPDATE produkte SET marke=? WHERE id=1", ("after " + failure,))
            self.assertEqual(self.w.rows("SELECT marke FROM produkte WHERE id=1"), [("after " + failure,)])

    def switch_with_reader(self, ticket):
        reader_started = threading.Event()
        real_activate = selection.activate

        def read_after_switch():
            reader_started.set()
            with closing(get_db_connection()) as db:
                return db.execute("SELECT COUNT(*) FROM produkte").fetchone()[0], db.postgres

        def delayed(*args):
            nonlocal reader
            reader = pool.submit(read_after_switch)
            self.assertTrue(reader_started.wait(timeout=3))
            self.assertFalse(reader.done())
            real_activate(*args)

        reader = None
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(switch, "activate", delayed):
            self.post(ticket, 303)
            self.assertEqual(reader.result(timeout=3), (2, True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
