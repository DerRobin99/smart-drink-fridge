"""Public demo denies admin/API access, enforces CSRF and seeds no real data."""
import importlib.util
import sys
import unittest
from contextlib import closing
sys.path.insert(0,'/app')
spec=importlib.util.spec_from_file_location('demo_app','/app/deploy/demo/app.py')
demo=importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
from utils.db import get_db

class DemoTests(unittest.TestCase):
    def setUp(self):self.client=demo.app.test_client()
    def test_language_preview(self):
        response = self.client.get('/sprache/fr', follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request.path, '/')
        self.assertIn(b'<html lang="fr"', response.data)

    def test_allowed_pages_and_banner(self):
        for path in ['/','/produkt/1','/statistik','/einstellungen','/einstellungen/inventur','/health','/static/app.css']:
            r=self.client.get(path)
            self.addCleanup(r.close)
            self.assertEqual(r.status_code,200,path)
            if path not in ('/health','/static/app.css'):self.assertIn(b'Public demo',r.data)
        self.assertIn("frame-ancestors 'none'",r.headers['Content-Security-Policy'])
    def test_sample_dates_are_read_only(self):
        dates = self.client.get('/mhd')
        self.assertEqual(dates.status_code, 200)
        self.assertIn(b'Sparkling water', dates.data)
        self.assertIn(b'due_week', dates.data)
        self.assertNotIn(b'name="from_date"', dates.data)
        self.assertEqual(self.client.post('/mhd').status_code, 403)

    def test_admin_and_api_denied(self):
        for path in ['/setup','/einstellungen/system','/einstellungen/nutzung','/api/mobile/v1/dashboard','/api/scanner-diagnostics','/settings/backup/download/demo.db','/produkt/1/bearbeiten','/service-worker.js','/api/produkt-suche/123']:
            for method in ('get','post'):
                self.assertEqual(getattr(self.client,method)(path).status_code,403,path)
    def test_csrf_and_demo_booking(self):
        self.assertEqual(self.client.post('/bestand/1/minus').status_code,400)
        r=self.client.get('/produkt/1')
        with self.client.session_transaction() as s:token=s['_csrf_token']
        self.assertIn(token.encode(),r.data)
        self.assertEqual(self.client.post('/bestand/1/minus',data={'csrf_token':token}).status_code,302)
    def test_sample_data_and_upload_limit(self):
        with closing(get_db()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM produkte').fetchone()[0],6)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM benutzer').fetchone()[0],0)
        self.assertEqual(self.client.post('/bestand/1/minus',data='x'*17000,content_type='application/x-www-form-urlencoded').status_code,413)

if __name__=='__main__':unittest.main()
