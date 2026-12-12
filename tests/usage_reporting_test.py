"""Consent, minimisation, reporting boundaries and collector integration."""
import importlib.util
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch, MagicMock
ROOT = Path("/app") if Path("/app/app.py").exists() else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TEMP = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_PATH=TEMP.name+'/app.db', SECRET_KEY='test-secret',
                  STORNO_PASSWORT='test-password', UPDATE_CHECKER_ENABLED='false')
from app import app
from csrf_support import CsrfClient
app.test_client_class = CsrfClient
from database import set_setting
from utils.db import get_db
import usage_reporting as usage
spec = importlib.util.spec_from_file_location('usage_collector', ROOT/'deploy/usage/collector.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)
collector.DB = TEMP.name+'/collector.db'


class UsageTests(unittest.TestCase):
    def setUp(self):
        usage.consent(False)
        set_setting('benutzerkonten_aktiv', '0')
        set_setting('setup_completed', '1')
        self.now = datetime.now(timezone.utc)
        self.end = (self.now-timedelta(days=self.now.weekday())).replace(hour=0,minute=0,second=0,microsecond=0)
        self.start = self.end-timedelta(days=7)
        db = get_db()
        with db:
            db.execute('DELETE FROM buchungen')
        db.close()
        self.client = app.test_client()

    def opt_in(self):
        usage.consent(True, self.start.timestamp()-1)

    def test_default_off_never_networks(self):
        with patch('usage_reporting.requests.Session') as network:
            self.assertIsNone(usage.payload(self.now))
            self.assertFalse(usage.send_due(self.now))
            network.assert_not_called()

    def test_consent_full_week_and_changed_recipient(self):
        usage.consent(True, self.start.timestamp()+1)
        self.assertIsNone(usage.payload(self.now))
        usage.consent(False)
        self.opt_in()
        with patch.dict(os.environ, {'USAGE_REPORT_URL':'https://different.example/v1/report'}):
            self.assertFalse(usage.enabled())
            self.assertIsNone(usage.payload(self.now))
        with patch.dict(os.environ, {'USAGE_REPORT_URL':'http://insecure.example'}):
            self.assertEqual(usage.endpoint(), '')

    def test_minimal_report_and_booking_filter(self):
        self.opt_in()
        report = usage.payload(self.now)
        self.assertEqual(set(report), {'schema','installation','week','version','active'})
        self.assertFalse(report['active'])
        db = get_db()
        with db:
            db.execute('INSERT INTO buchungen(ean,produkt,aktion,zeitpunkt,menge,quelle,storniert) VALUES (?,?,?,?,?,?,?)',
                ('PRIVATE-BARCODE','PRIVATE-DRINK','Bestandskorrektur',(self.start+timedelta(days=2)).astimezone().strftime('%Y-%m-%d %H:%M:%S'),2,'inventory-correction',0))
        self.assertFalse(usage.payload(self.now)['active'])
        with db: db.execute("UPDATE buchungen SET quelle='web'")
        db.close()
        self.assertTrue(usage.payload(self.now)['active'])
        self.assertNotIn('PRIVATE', str(usage.payload(self.now)))

    def test_retry_dedup_optout(self):
        self.opt_in()
        with patch('usage_reporting.requests.Session') as network:
            client = network.return_value.__enter__.return_value
            client.post.return_value.status_code = 302
            self.assertFalse(usage.send_due(self.now))
            self.assertFalse(usage.send_due(self.now))
            self.assertEqual(client.post.call_count, 1)
            client.post.return_value.status_code = 204
            # Same week; advance sufficiently but not across Monday.
            set_setting('usage_attempt', '0')
            self.assertTrue(usage.send_due(self.now))
            self.assertFalse(usage.send_due(self.now))
            self.assertFalse(client.post.call_args.kwargs['allow_redirects'])
            self.assertFalse(client.trust_env)
            old = usage.payload(self.now)['installation']
            usage.consent(False)
            self.assertFalse(usage.send_due(self.now))
            self.opt_in()
            self.assertNotEqual(old, usage.payload(self.now)['installation'])

    def test_ui_csrf_password_explicit_consent(self):
        page = self.client.get('/einstellungen/nutzung')
        self.assertEqual(page.status_code,200)
        with self.client.session_transaction() as session: token=session['_csrf_token']
        data={'csrf_token':token,'password':'test-password','action':'enable','consent':'yes'}
        self.assertEqual(self.client.post('/einstellungen/nutzung',data={**data,'csrf_token':'wrong'}).status_code,400)
        self.assertEqual(self.client.post('/einstellungen/nutzung',data={**data,'password':'wrong'}).status_code,403)
        self.assertEqual(self.client.post('/einstellungen/nutzung',data={**data,'consent':''}).status_code,400)
        self.assertFalse(usage.enabled())
        response = self.client.post('/einstellungen/nutzung?next=https://example.invalid/', data=data,
                                    headers={'Referer': 'https://example.invalid/'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/einstellungen/nutzung')
        self.assertTrue(usage.enabled())
        self.assertEqual(self.client.post('/einstellungen/nutzung',data={**data,'action':'disable'}).status_code,302)
        self.assertFalse(usage.enabled())
        set_setting('benutzerkonten_aktiv','1')
        self.assertEqual(self.client.get('/einstellungen/nutzung').status_code,302)

    def test_unicode_admin_password_and_malformed_csrf(self):
        self.client.get('/einstellungen/nutzung')
        with self.client.session_transaction() as session:
            token = session['_csrf_token']
        data = {'csrf_token': token, 'password': 'päss🔑', 'action': 'enable', 'consent': 'yes'}
        with patch.dict(os.environ, {'STORNO_PASSWORT': 'päss🔑'}):
            self.assertEqual(self.client.post('/einstellungen/nutzung', data=data).status_code, 302)
            self.assertEqual(self.client.post('/einstellungen/nutzung', data={**data, 'password': 'fälsch'}).status_code, 403)
            self.assertEqual(self.client.post('/einstellungen/nutzung', data={**data, 'csrf_token': 'ungültig'}).status_code, 400)

    def test_unicode_credentials_in_existing_admin_flows(self):
        from utils.auth import rfid_enrollment_status, start_rfid_enrollment
        start_rfid_enrollment()
        self.assertEqual(rfid_enrollment_status('ungültig'), 'invalid')
        set_setting('host_control_enabled', '1')
        with patch.dict(os.environ, {'STORNO_PASSWORT': 'päss🔑'}), patch('routes.settings.request_host_action') as host_action:
            self.assertEqual(self.client.post('/einstellungen/system/aktion', data={
                'action': 'reboot', 'password': 'fälsch'}).status_code, 302)
            host_action.assert_not_called()
            self.assertEqual(self.client.post('/einstellungen/system/aktion', data={
                'action': 'reboot', 'password': 'päss🔑'}).status_code, 202)
            host_action.assert_called_once_with('reboot')
        set_setting('host_control_enabled', '0')
        with patch.dict(os.environ, {'STORNO_PASSWORT': 'päss🔑'}):
            response = self.client.post('/einstellungen/benutzer/aktivieren', data={
                'setup_password': 'päss🔑', 'name': 'Unicode Admin',
                'login_name': 'unicode-admin', 'password': 'valid-test-password'})
            self.assertEqual(response.status_code, 302)
            from utils.auth import accounts_enabled
            self.assertTrue(accounts_enabled())

    def test_collector_uses_utc_week_across_local_midnight(self):
        # Sunday in UTC, already Monday in a UTC+14 deployment.
        utc_now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        report = {'schema': 1, 'installation': 'a' * 32, 'week': '2026-11-23',
                  'version': '1.13.0', 'active': False}
        with patch.object(collector, 'date', wraps=collector.date) as local_date:
            local_date.today.return_value = utc_now.date() + timedelta(days=1)
            with patch.object(collector, 'datetime', create=True) as utc_clock:
                utc_clock.now.return_value = utc_now
                self.assertEqual(collector.app.test_client().post('/v1/report', json=report).status_code, 204)

    def test_collector_validation_idempotence_and_no_public_stats(self):
        self.opt_in()
        report = usage.payload(self.now)
        client = collector.app.test_client()
        self.assertEqual(client.post('/v1/report', json={**report,'email':'private'}).status_code,400)
        self.assertEqual(client.post('/v1/report', json={**report,'week':'2000-01-03'}).status_code,400)
        self.assertEqual(client.post('/v1/report', json={**report,'active':1}).status_code,400)
        self.assertEqual(client.post('/v1/report', json=report).status_code,204)
        self.assertEqual(client.post('/v1/report', json=report).status_code,204)
        db=collector.connection()
        self.assertEqual(db.execute('SELECT count(*) FROM reports WHERE installation=?',(report['installation'],)).fetchone()[0],1)
        db.close()
        self.assertEqual(client.get('/stats').status_code,404)
        self.assertEqual(client.post('/v1/report',data='x'*2048,content_type='application/json').status_code,413)

if __name__ == '__main__':
    unittest.main()
