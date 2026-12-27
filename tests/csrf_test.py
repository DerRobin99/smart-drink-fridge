"""Real browser CSRF boundaries with no automatic token injection or bypass."""
import hashlib
import os
import re
import sys
import tempfile
import unittest
from contextlib import closing
from html.parser import HTMLParser
from unittest.mock import patch

sys.path.insert(0, '/app')
TEMP = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_PATH=TEMP.name+'/csrf.db', SECRET_KEY='csrf-test-secret',
                  UPDATE_CHECKER_ENABLED='false')
from app import app
from database import set_setting
from flask.testing import FlaskClient
from utils.csrf import protect_forms
from utils.db import get_db
from werkzeug.security import generate_password_hash


class Forms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.current = {'attrs':attrs, 'tokens':[]}
            self.forms.append(self.current)
        if tag == 'input' and self.current is not None and attrs.get('name') == 'csrf_token':
            self.current['tokens'].append(attrs.get('value'))
    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = None


class CsrfTests(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = False
        self.client = FlaskClient(app, app.response_class)
        set_setting('setup_completed','1')
        set_setting('benutzerkonten_aktiv','0')
        with closing(get_db()) as db, db:
            db.execute('DELETE FROM mobile_api_tokens')
            db.execute('DELETE FROM benutzer')
            db.execute("INSERT INTO benutzer(id,name,login_name,password_hash,rolle,aktiv) VALUES(1,'Admin','admin',?,'admin',1)",
                       (generate_password_hash('test-password'),))

    def token(self, client=None):
        response = (client or self.client).get('/api/csrf')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        self.assertNotIn('Access-Control-Allow-Origin',response.headers)
        return response.get_json()['csrf_token']

    def test_every_cookie_write_requires_token_even_without_accounts(self):
        checked = 0
        for rule in app.url_map.iter_rules():
            if getattr(app.view_functions[rule.endpoint], '_csrf_exempt', False):
                continue
            for method in rule.methods - {'GET','HEAD','OPTIONS'}:
                url = re.sub(r'<[^>]+>', '1', rule.rule)
                with self.subTest(url=url, method=method):
                    response = self.client.open(url, method=method)
                    self.assertEqual(response.status_code,400)
                    self.assertIn(b'Reload' if url.startswith('/api/') else b'reload',response.data)
                    checked += 1
        self.assertGreater(checked,30)
        with closing(get_db()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM produkte').fetchone()[0],0)

    def test_invalid_unicode_cross_session_and_query_tokens(self):
        token = self.token()
        for supplied in ('', 'x'*64, 'ü'*64, 'x'*10000):
            self.assertEqual(self.client.post('/produkt',data={'csrf_token':supplied}).status_code,400)
        other = FlaskClient(app, app.response_class)
        self.token(other)
        self.assertEqual(other.post('/produkt',data={'csrf_token':token}).status_code,400)
        self.assertEqual(self.client.post('/produkt?csrf_token='+token).status_code,400)
        # Fake bearer headers must not exempt a browser endpoint.
        self.assertEqual(self.client.post('/produkt',headers={'Authorization':'Bearer fake'}).status_code,400)

    def test_form_submission_rotation_and_mobile_session(self):
        set_setting('benutzerkonten_aktiv','1')
        page = self.client.get('/anmelden')
        forms = Forms();forms.feed(page.get_data(as_text=True))
        posted = [f for f in forms.forms if f['attrs'].get('method') == 'post']
        self.assertTrue(posted)
        token = posted[0]['tokens'][0]
        self.assertTrue(all(f['tokens'] == [token] for f in posted))
        self.assertEqual(self.client.post('/anmelden',data={'csrf_token':token,'login_name':'admin','password':'test-password'}).status_code,302)
        self.assertEqual(self.client.post('/api/mobile/v1/session').status_code,400)
        self.assertEqual(self.client.post('/api/mobile/v1/session',headers={'X-CSRF-Token':token}).status_code,400)
        current = self.token()
        self.assertNotEqual(token,current)
        self.assertEqual(self.client.post('/api/mobile/v1/session',headers={'X-CSRF-Token':current}).status_code,200)
        self.assertEqual(self.client.post('/abmelden',data={'csrf_token':current}).status_code,302)
        self.assertEqual(self.client.post('/api/mobile/v1/session',headers={'X-CSRF-Token':current}).status_code,400)

    def test_initial_setup_and_javascript_header(self):
        set_setting('setup_completed','0')
        page=self.client.get('/setup').get_data(as_text=True)
        self.assertIn('meta name="csrf-token"',page)
        self.assertIn('X-CSRF-Token',page)
        token=self.token()
        with patch('routes.setup._test_beep') as beep:
            self.assertEqual(self.client.post('/setup/test/beep').status_code,400)
            beep.assert_not_called()
            self.assertEqual(self.client.post('/setup/test/beep',headers={'X-CSRF-Token':token}).status_code,200)
            beep.assert_called_once()

    def test_independent_api_authentication_still_required(self):
        set_setting('benutzerkonten_aktiv','1')
        response=self.client.post('/api/mobile/v1/login',json={'login_name':'admin','password':'test-password'})
        self.assertEqual(response.status_code,200)
        headers={'Authorization':'Bearer '+response.get_json()['token']}
        self.assertEqual(self.client.post('/api/mobile/v1/shopping-list',json={'title':'Water'},headers=headers).status_code,200)
        self.assertEqual(self.client.post('/api/mobile/v1/shopping-list',json={'title':'Water'}).status_code,401)
        with closing(get_db()) as db, db:
            db.execute("INSERT OR REPLACE INTO scanner_geraete(scanner_id,name,standort_id,api_token_hash) VALUES('csrf-scanner','Test',1,?)",
                       (hashlib.sha256(b'csrf-scanner-test-token').hexdigest(),))
        self.assertEqual(self.client.post('/api/scanner/v1/book',json={}).status_code,401)
        self.assertEqual(self.client.post('/api/scanner/v1/book',json={},headers={'Authorization':'Bearer csrf-scanner-test-token'}).status_code,400)
        pair={'scanner_id':'csrf-pair','pairing_secret':'synthetic-pairing-secret-for-csrf-test'}
        self.assertEqual(self.client.post('/api/scanner/v1/pair',json=pair).status_code,200)
        # Session-authenticated API routes have no blanket /api exemption.
        self.assertEqual(self.client.post('/api/home-assistant/shopping-list/sync').status_code,400)

    def test_admin_forms_include_tokens_and_table_controls_have_owners(self):
        set_setting('benutzerkonten_aktiv','1')
        token=self.token()
        self.client.post('/anmelden',data={'csrf_token':token,'login_name':'admin','password':'test-password'})
        with closing(get_db()) as db, db:
            db.execute("INSERT OR IGNORE INTO scanner_geraete(scanner_id,name,standort_id,api_token_hash) VALUES('form-scanner','Form test',1,'synthetic-hash')")
        for path in ('/einstellungen','/einstellungen/benutzer','/einstellungen/standorte',
                     '/einstellungen/nutzung','/einstellungen/inventur','/barcode','/konto',
                     '/einstellungen/nachfuellen','/einstellungen/einkauf','/einstellungen/scans',
                     '/mhd','/journal','/journal?view=losses','/konto/geraete'):
            with self.subTest(path=path):
                response=self.client.get(path)
                self.assertEqual(response.status_code,200)
                parser=Forms();parser.feed(response.get_data(as_text=True))
                for form in parser.forms:
                    if form['attrs'].get('method','get').lower() == 'post':
                        self.assertEqual(len(form['tokens']),1)
                        self.assertEqual(len(form['tokens'][0]),64)
                if path == '/einstellungen/standorte':
                    scanner_forms=[f for f in parser.forms if f['attrs'].get('id','').startswith('scanner-')]
                    self.assertTrue(scanner_forms)
                    for form in scanner_forms:
                        self.assertIn('form="'+form['attrs']['id']+'" name="active"',response.get_data(as_text=True))

    def test_form_parser_preserves_markup_and_excludes_external_forms(self):
        with app.test_request_context('https://fridge.example/settings'):
            html='''<script>const text = '<form method="post">';</script>
<form method="POST" action="/save"><input value="a &gt; b"></form>
<form method=post action="https://evil.example/submit"></form>
<form method=get></form><form method=post></form>'''
            html = '<p>Unicode: \u2028 \u2029 \r end</p>' + html
            protected=protect_forms(html)
            parser=Forms();parser.feed(protected)
            self.assertEqual([len(f['tokens']) for f in parser.forms],[1,0,0,1])
            self.assertIn("const text = '<form method=\"post\">';",protected)
            self.assertIn('value="a &gt; b"',protected)


if __name__ == '__main__':
    unittest.main()
