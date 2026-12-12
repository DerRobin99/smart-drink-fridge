"""Exercise the complete stocktake, isolation, races, retries and permissions."""
import os
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
ROOT = Path('/app') if Path('/app/app.py').exists() else Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
TEMP = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_PATH=TEMP.name+'/test.db', SECRET_KEY='test-stocktake-secret',UPDATE_CHECKER_ENABLED='false')
from app import app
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
            for table in ('stocktake_drafts','buchungen','standort_bestaende','produkt_barcodes','produkte','benutzer'):
                db.execute('DELETE FROM '+table)
            db.execute("INSERT OR IGNORE INTO standorte(id,name,aktiv) VALUES(2,'Lager',1)")
            db.execute("INSERT INTO produkte(id,name,bestand,mindestbestand,sollbestand) VALUES(1,'Cola <test>',25,1,10),(2,'Wasser',4,1,10)")
            db.execute('INSERT INTO standort_bestaende(produkt_id,standort_id,bestand,mindestbestand,sollbestand) VALUES(1,1,5,1,10),(1,2,20,1,30),(2,1,4,1,10)')
        self.client.get('/einstellungen/inventur')
        with self.client.session_transaction() as s:self.csrf=s['stocktake_csrf']

    def post(self,action,**kw):
        return self.client.post('/einstellungen/inventur',data=dict(csrf=self.csrf,action=action,**kw))

    def start(self):
        self.assertEqual(self.post('start',location=1).status_code,302)
        import json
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

    def test_changed_stock_and_removed_location(self):
        self.start();self.counts()
        with closing(get_db()) as db,db:db.execute('UPDATE standort_bestaende SET bestand=6 WHERE produkt_id=1 AND standort_id=1')
        self.assertEqual(self.post('commit',draft=self.draft).status_code,409)

    def test_validation_csrf_and_session_isolation(self):
        self.assertEqual(self.client.post('/einstellungen/inventur',data={'action':'start','location':'1'}).status_code,400)
        self.assertEqual(self.post('start',location=999).status_code,400)
        self.start()
        self.assertEqual(self.post('start',location=1).status_code,409)
        self.assertEqual(self.post('commit',draft=self.draft).status_code,400)
        for v in ['-1','1.5','1000001','abc','']:
            self.assertEqual(self.post('count',draft=self.draft,product=1,count=v).status_code,400)
        self.assertEqual(self.post('count',draft='wrong',product=1,count=2).status_code,409)
        other=app.test_client();other.get('/einstellungen/inventur')
        with other.session_transaction() as s:token=s['stocktake_csrf']
        self.assertEqual(other.post('/einstellungen/inventur',data=dict(csrf=token,action='commit',draft=self.draft)).status_code,409)
        self.assertEqual(self.post('cancel',draft=self.draft).status_code,302)

    def test_permission_and_empty(self):
        set_setting('benutzerkonten_aktiv','1')
        self.assertEqual(self.client.get('/einstellungen/inventur').status_code,302)
        with closing(get_db()) as db,db:
            db.execute("INSERT INTO benutzer(id,name,login_name,password_hash,rolle,aktiv) VALUES(1,'User','u',?,'user',1)",(generate_password_hash('pw'),))
        with self.client.session_transaction() as s:s['user_id']=1
        self.assertEqual(self.client.get('/einstellungen/inventur').status_code,403)
        set_setting('benutzerkonten_aktiv','0')
        with closing(get_db()) as db,db:db.execute('DELETE FROM produkte')
        self.assertEqual(self.post('start',location=1).status_code,400)

if __name__=='__main__':unittest.main()
