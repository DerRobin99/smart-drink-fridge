"""Exercise the complete stocktake, isolation, races, retries and permissions."""
import json
import os
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
ROOT = Path('/app') if Path('/app/app.py').exists() else Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
TEMP = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_PATH=TEMP.name+'/test.db', SECRET_KEY='test-stocktake-secret',UPDATE_CHECKER_ENABLED='false')
from app import app
from csrf_support import CsrfClient
app.test_client_class = CsrfClient
from database import set_setting
from utils.db import get_db
from werkzeug.security import generate_password_hash

class StocktakeTests(unittest.TestCase):
    def setUp(self):
        app.config['TESTING']=True
        set_setting('setup_completed','1')
        set_setting('benutzerkonten_aktiv','0')
        self.client=app.test_client()
        with closing(get_db()) as db, db:
            for table in ('stocktake_reports','stocktake_drafts','bestands_umlagerungen','buchungen','standort_bestaende','produkt_barcodes','produkte','benutzer'):
                db.execute('DELETE FROM '+table)
            db.execute("INSERT OR IGNORE INTO standorte(id,name,aktiv) VALUES(2,'Lager',1)")
            db.execute("INSERT INTO produkte(id,name,bestand,mindestbestand,sollbestand) VALUES(1,'Cola <test>',25,1,10),(2,'Wasser',4,1,10)")
            db.execute('INSERT INTO standort_bestaende(produkt_id,standort_id,bestand,mindestbestand,sollbestand) VALUES(1,1,5,1,10),(1,2,20,1,30),(2,1,4,1,10)')
        self.client.get('/einstellungen/inventur')
        with self.client.session_transaction() as s:self.csrf=s['_csrf_token']

    def post(self,action,**kw):
        return self.client.post('/einstellungen/inventur',data=dict(csrf_token=self.csrf,action=action,**kw))

    def start(self):
        self.assertEqual(self.post('start',location=1).status_code,302)
        with closing(get_db()) as db:
            self.draft=json.loads(db.execute('SELECT payload FROM stocktake_drafts').fetchone()[0])['id']

    def counts(self):
        for p,c in [(1,3),(2,4)]:self.assertEqual(self.post('count',draft=self.draft,product=p,count=c).status_code,302)

    def test_complete_scoped_and_idempotent(self):
        self.start()
        self.assertIn(b'Cola &lt;test&gt;',self.client.get('/einstellungen/inventur').data)
        self.counts()
        self.assertEqual(self.client.get('/einstellungen/inventur').status_code,200)
        with closing(get_db()) as db:self.assertEqual(db.execute('SELECT bestand FROM produkte WHERE id=1').fetchone()[0],25)
        for _ in range(2):self.assertEqual(self.post('commit',draft=self.draft).status_code,302)
        with closing(get_db()) as db:
            self.assertEqual(db.execute('SELECT bestand FROM produkte WHERE id=1').fetchone()[0],23)
            self.assertEqual(db.execute('SELECT bestand FROM standort_bestaende WHERE produkt_id=1 AND standort_id=2').fetchone()[0],20)
            rows=db.execute('SELECT menge,quelle,bestand_vorher,bestand_nachher FROM buchungen').fetchall()
            self.assertEqual([tuple(r) for r in rows],[(-2,'inventory-correction',5,3)])
        self.assertEqual(self.client.get('/einstellungen/inventur').status_code,200)
        self.assertEqual(self.post('cancel',draft=self.draft).status_code,302)

    def test_concurrent_booking_aborts_everything(self):
        self.start();self.counts()
        with closing(get_db()) as db, db:
            db.execute("INSERT INTO buchungen(ean,produkt,aktion,produkt_id,standort_id) VALUES('x','Wasser','Entnommen',2,1)")
        self.assertEqual(self.post('commit',draft=self.draft).status_code,409)
        with closing(get_db()) as db:self.assertEqual(db.execute('SELECT bestand FROM produkte WHERE id=1').fetchone()[0],25)

    def test_report_archive_download_delete_and_permissions(self):
        self.start(); self.counts()
        self.assertEqual(self.post('commit', draft=self.draft).status_code, 302)
        self.assertEqual(self.post('commit', draft=self.draft).status_code, 302)
        with closing(get_db()) as db:
            reports = db.execute('SELECT * FROM stocktake_reports').fetchall()
            self.assertEqual(len(reports), 1)
            report_id = reports[0]['id']
            self.assertTrue(reports[0]['completed_at'])
            self.assertEqual(reports[0]['location_name'], 'Standard')
            self.assertEqual(json.loads(reports[0]['payload']), [
                {'name': 'Cola <test>', 'before': 5, 'after': 3},
                {'name': 'Wasser', 'before': 4, 'after': 4},
            ])
        pdf_path = f'/einstellungen/inventur/abschluss/{report_id}.pdf'
        delete_path = f'/einstellungen/inventur/abschluss/{report_id}/loeschen'
        response = self.client.get(pdf_path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/pdf')
        self.assertTrue(response.data.startswith(b'%PDF-'))
        self.assertEqual(self.client.post(delete_path, csrf=False).status_code, 400)
        set_setting('benutzerkonten_aktiv', '1')
        self.assertEqual(self.client.get(pdf_path).status_code, 302)
        self.assertEqual(self.client.post(delete_path).status_code, 302)
        set_setting('benutzerkonten_aktiv', '0')
        self.assertEqual(self.client.post(delete_path).status_code, 302)
        self.assertEqual(self.client.get(pdf_path).status_code, 404)
        with closing(get_db()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM stocktake_reports').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM buchungen').fetchone()[0], 1)

    def test_changed_stock_and_removed_location(self):
        self.start();self.counts()
        with closing(get_db()) as db,db:db.execute('UPDATE standort_bestaende SET bestand=6 WHERE produkt_id=1 AND standort_id=1')
        self.assertEqual(self.post('commit',draft=self.draft).status_code,409)

    def _login_admin(self):
        set_setting("benutzerkonten_aktiv", "1")
        with closing(get_db()) as db, db:
            db.execute("""INSERT INTO benutzer(id,name,login_name,password_hash,rolle)
                          VALUES (1,'Admin','admin',?,'admin')""",
                       (generate_password_hash("test-only"),))
        self.client.post("/anmelden", data={"login_name": "admin", "password": "test-only"})
        self.csrf = self.client.get("/api/csrf").json["csrf_token"]

    def test_manual_stock_changes_are_logged_refresh_shopping_and_reject_stale_count(self):
        self._login_admin()
        self.start()
        self.counts()
        from database import set_settings

        set_settings({"ha_einkaufsliste_aktiv": "1", "ha_url": "http://ha.invalid",
                      "ha_token": "fixture", "shopping_list_scope": "separate"})
        path = "/einstellungen/standorte/bestand"
        try:
            with patch("routes.home_assistant.requests.post") as fake_ha:
                for stock in (3, 5):
                    self.assertEqual(self.client.post(path, data={
                        "product_id": 1, "location_id": 1, "stock": stock,
                        "minimum": 3, "target": 10,
                    }).status_code, 302)
                self.assertEqual(
                    [(c.args[0].rsplit("/", 1)[-1], c.kwargs["json"]["name"]) for c in fake_ha.call_args_list],
                    [("add_item", "[Standard] 7x Cola <test>"), ("remove_item", "[Standard] 7x Cola <test>")],
                )
            self.assertEqual(self.post("commit", draft=self.draft).status_code, 409)
            with closing(get_db()) as db:
                rows = db.execute("""SELECT bestand_vorher,bestand_nachher,quelle,benutzer_id
                                     FROM buchungen ORDER BY id""")
                self.assertEqual([tuple(row) for row in rows],
                                 [(5, 3, "inventory-correction", 1), (3, 5, "inventory-correction", 1)])
                self.assertEqual(db.execute("SELECT bestand FROM produkte WHERE id=1").fetchone()[0], 25)
        finally:
            set_setting("ha_einkaufsliste_aktiv", "0")

    def test_round_trip_transfer_rejects_stale_count(self):
        self._login_admin()
        self.start()

        def move(source, target):
            response = self.client.post("/einstellungen/standorte/umlagern", data={
                "product_id": 1, "from_location_id": source, "to_location_id": target, "quantity": 2,
            })
            self.assertEqual(response.status_code, 302)

        move(1, 2)
        self.counts()
        move(2, 1)
        self.assertEqual(self.post("commit", draft=self.draft).status_code, 409)
        with closing(get_db()) as db:
            self.assertEqual(
                [tuple(row) for row in db.execute(
                    "SELECT standort_id,bestand FROM standort_bestaende WHERE produkt_id=1 ORDER BY standort_id"
                )],
                [(1, 5), (2, 20)],
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM buchungen").fetchone()[0], 0)

    def test_older_draft_without_transfer_snapshot_requires_restart(self):
        self.start()
        self.counts()
        with closing(get_db()) as db, db:
            payload = json.loads(db.execute("SELECT payload FROM stocktake_drafts").fetchone()[0])
            for item in payload["items"]:
                item.pop("transfer_revision")
            db.execute("UPDATE stocktake_drafts SET payload=?", (json.dumps(payload),))
        self.assertEqual(self.post("commit", draft=self.draft).status_code, 409)
        self.assertEqual(self.post("cancel", draft=self.draft).status_code, 302)
        self.start()
        self.counts()
        self.assertEqual(self.post("commit", draft=self.draft).status_code, 302)

    def test_validation_csrf_and_session_isolation(self):
        self.assertEqual(self.client.post('/einstellungen/inventur',data={'action':'start','location':'1'},csrf=False).status_code,400)
        self.assertEqual(self.post('start',location=999).status_code,400)
        self.start()
        self.assertEqual(self.post('start',location=1).status_code,409)
        self.assertEqual(self.post('commit',draft=self.draft).status_code,400)
        for v in ['-1','1.5','1000001','abc','']:
            self.assertEqual(self.post('count',draft=self.draft,product=1,count=v).status_code,400)
        self.assertEqual(self.post('count',draft='wrong',product=1,count=2).status_code,409)
        other=app.test_client();other.get('/einstellungen/inventur')
        with other.session_transaction() as s:token=s['_csrf_token']
        self.assertEqual(other.post('/einstellungen/inventur',data=dict(csrf_token=token,action='commit',draft=self.draft)).status_code,409)
        self.assertEqual(self.post('cancel',draft=self.draft).status_code,302)

    def test_invalid_steps_and_out_of_range_location(self):
        self.assertEqual(self.client.head('/einstellungen/inventur').status_code, 200)
        self.assertEqual(self.post('start', location=2**64).status_code, 400)
        self.start()
        for step in ('²', '9' * 5000):
            self.assertEqual(self.client.get('/einstellungen/inventur', query_string={'step': step}).status_code, 200)

    def test_expired_draft_is_hidden_and_can_be_replaced(self):
        self.start()
        with closing(get_db()) as db, db:
            db.execute('UPDATE stocktake_drafts SET created_at=0')
        self.assertNotIn(b'Cola &lt;test&gt;', self.client.get('/einstellungen/inventur').data)
        self.start()

    def test_permission_and_empty(self):
        set_setting('benutzerkonten_aktiv','1')
        self.assertEqual(self.client.get('/einstellungen/inventur').status_code,302)
        with closing(get_db()) as db,db:
            db.execute("INSERT INTO benutzer(id,name,login_name,password_hash,rolle,aktiv) VALUES(1,'User','u',?,'user',1)",(generate_password_hash('pw'),))
        self.client.post("/anmelden", data={"login_name": "u", "password": "pw"})
        self.csrf = self.client.get("/api/csrf").json["csrf_token"]
        self.assertEqual(self.client.get('/einstellungen/inventur').status_code,403)
        set_setting('benutzerkonten_aktiv','0')
        with closing(get_db()) as db,db:db.execute('DELETE FROM produkte')
        self.assertEqual(self.post('start',location=1).status_code,400)

if __name__=='__main__':unittest.main()
