"""Public demo only. Never mount a real database or credentials into this service."""
import os
import re
import secrets
import hmac
from datetime import datetime, timedelta
from pathlib import Path

# Hard-coded ephemeral path prevents accidental use of production data.
os.environ['DATABASE_PATH'] = '/data/demo.db'
os.environ['SECRET_KEY'] = secrets.token_hex(32)
os.environ['STORNO_PASSWORT'] = secrets.token_hex(32)
os.environ['UPDATE_CHECKER_ENABLED'] = 'false'
os.environ['USAGE_REPORT_URL'] = ''
# Reset happens only at process startup; deployment runs one worker and restarts hourly.
Path('/data/demo.db').unlink(missing_ok=True)
import sys
sys.path.insert(0, '/app')
from app import app
from database import set_setting
from utils.db import get_db
from flask import abort, request, session
from utils.render import HTML_START, render_page
from location_inventory import initialize_product_location

for key,value in {'setup_completed':'1','benutzerkonten_aktiv':'0','backup_enabled':'0',
                  'usage_enabled':'0','language':'en','show_empty_products':'1'}.items():
    set_setting(key,value)
db=get_db()
with db:
    db.execute("UPDATE standorte SET name='Demo fridge' WHERE id=1")
    db.execute("INSERT INTO standorte(id,name,aktiv) VALUES(2,'Demo storage',1)")
    for i,(name,stock) in enumerate([('Sparkling water',12),('Cola',8),('Orange soda',6),('Apple spritzer',4),('Iced tea',3),('Lemonade',0)],1):
        db.execute('INSERT INTO produkte(id,name,bestand,mindestbestand,sollbestand,preis_cent,waehrung) VALUES(?,?,?,?,?,?,?)',(i,name,stock,3,12,120,'EUR'))
        initialize_product_location(db,i,stock,3,12)
        db.execute('INSERT INTO produkt_barcodes(ean,produkt_id,menge) VALUES(?,?,1)',('DEMO'+str(i),i))
        for days in (3,2,1):
            db.execute("""INSERT INTO buchungen(ean,produkt,aktion,zeitpunkt,menge,bestand_vorher,bestand_nachher,
                quelle,einzelpreis_cent,waehrung,produkt_id,standort_id,standort_name)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ('DEMO'+str(i),name,'Manuell entnommen',(datetime.now()-timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S'),
                 -1,stock+days,stock+days-1,'web',120,'EUR',i,1,'Demo fridge'))
db.close()
app.config.update(MAX_CONTENT_LENGTH=16384, SESSION_COOKIE_SECURE=True, SESSION_COOKIE_NAME='sdf_demo')
READ = {'dashboard.index','products.produkt_detail','statistics.statistik','static','language.sprache','stocktake.stocktake'}
WRITE = {'inventory.bestand_aendern','stocktake.stocktake'}


def guard():
    if request.content_length and request.content_length > 16384:
        abort(413)
    if request.path == '/health' and request.method == 'GET':
        return 'ok'
    if request.method == 'GET' and request.path == '/einstellungen':
        return render_page(HTML_START+'''<h1>Demo settings</h1><p>Administration, integrations, uploads and hardware controls are disabled in this demo.</p><a class="button" href="/einstellungen/inventur">{{ t('stocktake_title') }}</a>''')
    if request.method in {'GET','HEAD'} and request.endpoint in READ:
        session.setdefault('demo_csrf',secrets.token_urlsafe(32))
        return None
    if request.method == 'POST' and request.endpoint in WRITE:
        token=session.get('demo_csrf','')
        if not token or not hmac.compare_digest(token.encode(),request.form.get('demo_csrf','').encode()):
            abort(400)
        return None
    abort(403)

# Gate runs before setup/auth and any future application handlers: default deny.
app.before_request_funcs.setdefault(None,[]).insert(0,guard)

@app.errorhandler(403)
def demo_restricted(error):
    return render_page(HTML_START + '''<h1>Not available in the public demo</h1><p>This action is disabled to keep the shared demo safe. You can try stock changes, statistics and a guided stocktake.</p><a href="/">Back to demo</a> · <a href="/einstellungen/inventur">Try stocktake</a>'''), 403


@app.after_request
def demo_headers(response):
    response.headers['X-Robots-Tag']='noindex, nofollow'
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='no-referrer'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    if response.mimetype=='text/html' and not response.direct_passthrough:
        body=response.get_data(as_text=True)
        body=body.replace('</head>', '<style>a[href="/barcode"]{display:none}</style></head>')
        token=session.setdefault('demo_csrf',secrets.token_urlsafe(32))
        body=re.sub(r'(<form\b[^>]*\bmethod=["\']post["\'][^>]*>)',lambda m:m[0]+f'<input type="hidden" name="demo_csrf" value="{token}">',body,flags=re.I)
        banner='''<aside style="padding:16px;background:#16334b;color:white;text-align:center">Smart Drink Fridge · Public demo · Shared sample data resets every hour. Do not enter personal data. <a style="color:white" href="https://github.com/DerRobin99/smart-drink-fridge">Install your own</a> · <a style="color:white" href="/einstellungen/inventur">Try stocktake / Inventur</a></aside>'''
        body=re.sub(r'(<body\b[^>]*>)',lambda m:m[0]+banner,body,count=1,flags=re.I)
        response.set_data(body)
    return response
