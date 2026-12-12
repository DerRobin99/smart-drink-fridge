"""Location-scoped stocktake drafts, atomically confirmed with conflict detection."""
import hmac
import json
import secrets
import time
from contextlib import closing
from datetime import datetime

from flask import Blueprint, abort, current_app, redirect, request, session, url_for
from location_inventory import adjust_location_stock, resolve_location
from routes.home_assistant import sync_home_assistant_shopping_list_data
from utils.auth import booking_user, settings_admin_required
from utils.db import get_db
from utils.render import HTML_START, render_page

stocktake_bp = Blueprint('stocktake', __name__)


def snapshot(conn, location_id):
    return [dict(row) for row in conn.execute('''
        SELECT p.id, p.name, COALESCE(s.bestand,0) AS expected,
          COALESCE((SELECT MAX(b.id) FROM buchungen b
            WHERE b.produkt_id=p.id AND b.standort_id=?),0) AS revision
        FROM produkte p LEFT JOIN standort_bestaende s
          ON s.produkt_id=p.id AND s.standort_id=? ORDER BY p.name COLLATE NOCASE, p.id
    ''', (location_id, location_id))]


PAGE = HTML_START + '''
<a href="/einstellungen">{{ t('settings') }}</a>
<h1>{{ t('stocktake_title') }}</h1>
{% if error %}<div class="card" role="alert">{{ t(error) }}</div>{% endif %}
{% if not draft %}
<div class="card"><p>{{ t('stocktake_intro') }}</p>
<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>{{ t('stocktake_location') }} <select name="location" required>
{% for location in locations %}<option value="{{ location.id }}">{{ location.name }}</option>{% endfor %}
</select></label><button name="action" value="start">{{ t('stocktake_start') }}</button></form></div>
{% else %}
<p><strong>{{ draft.location_name }}</strong> · {{ t('stocktake_scope') }}</p>
{% if draft.status == 'draft' and step < draft['items']|length %}
{% set item = draft['items'][step] %}
<div class="card"><p>{{ step + 1 }} / {{ draft['items']|length }}</p><h2>{{ item.name }}</h2>
<p>{{ t('stocktake_expected') }}: {{ item.expected }}</p>
<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="draft" value="{{ draft.id }}"><input type="hidden" name="product" value="{{ item.id }}">
<label>{{ t('stocktake_count') }} <input name="count" type="number" min="0" max="1000000" step="1" inputmode="numeric" required autofocus value="{{ item.count if item.count is defined else '' }}"></label>
<button name="action" value="count">{{ t('stocktake_next') }}</button></form>
{% if step > 0 %}<a href="{{ url_for('stocktake.stocktake', step=step-1) }}">{{ t('stocktake_back') }}</a>{% endif %}
</div>
{% else %}
<h2>{{ t('stocktake_done') if draft.status == 'done' else t('stocktake_review') }}</h2>
<p>{{ t('stocktake_saved') if draft.status == 'done' else t('stocktake_confirm_help') }}</p>
<div style="overflow-x:auto"><table><thead><tr><th>{{ t('product') }}</th><th>{{ t('stocktake_expected') }}</th><th>{{ t('stocktake_count') }}</th><th>{{ t('stocktake_result') }}</th></tr></thead><tbody>
{% for item in draft['items'] %}<tr><td data-label="{{ t('product') }}">{{ item.name }}</td><td data-label="{{ t('stocktake_expected') }}">{{ item.expected }}</td><td data-label="{{ t('stocktake_count') }}">{{ item.count }}</td><td data-label="{{ t('stocktake_result') }}">
{% if item.count == item.expected %}{{ t('stocktake_matches') }}{% else %}{{ t('stocktake_difference') }}: {{ '%+d'|format(item.count-item.expected) }}{% endif %}
{% if draft.status == 'draft' %} · <a href="{{ url_for('stocktake.stocktake', step=loop.index0) }}">{{ t('stocktake_edit') }}</a>{% endif %}</td></tr>{% endfor %}
</tbody></table></div>
{% if draft.status == 'draft' %}<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="draft" value="{{ draft.id }}"><button name="action" value="commit">{{ t('stocktake_confirm') }}</button></form>{% endif %}
{% endif %}
<form method="post" style="margin-top:24px"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="draft" value="{{ draft.id }}"><button class="filter" name="action" value="cancel">{{ t('stocktake_new') if draft.status == 'done' else t('stocktake_cancel') }}</button></form>
{% endif %}
'''


@stocktake_bp.route('/einstellungen/inventur', methods=['GET', 'POST'])
@settings_admin_required
def stocktake():
    owner = session.setdefault('stocktake_owner', secrets.token_urlsafe(32))
    csrf = session.setdefault('stocktake_csrf', secrets.token_urlsafe(32))
    user_id, user_name = booking_user()
    error, status, changed = None, 200, False
    with closing(get_db()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('DELETE FROM stocktake_drafts WHERE created_at < ?', (time.time()-86400,))
        row = conn.execute('SELECT * FROM stocktake_drafts WHERE owner=? AND user_id IS ?', (owner, user_id)).fetchone()
        draft = json.loads(row['payload']) if row else None
        if request.method == 'POST':
            if not hmac.compare_digest(csrf.encode(), request.form.get('csrf', '').encode()):
                abort(400)
            action = request.form.get('action')
            if action == 'start':
                if draft:
                    abort(409)
                try:
                    location = resolve_location(conn, scanner_id='', location_id=int(request.form.get('location', '')))
                except ValueError:
                    abort(400)
                items = snapshot(conn, location['location_id'])
                if not items:
                    error, status = 'stocktake_empty', 400
                else:
                    draft = dict(id=secrets.token_urlsafe(24), status='draft', items=items, **location)
                    conn.execute('INSERT INTO stocktake_drafts(owner,user_id,created_at,payload) VALUES(?,?,?,?)',
                                 (owner, user_id, time.time(), json.dumps(draft)))
            elif action in {'count', 'commit', 'cancel'}:
                if not draft or request.form.get('draft') != draft['id']:
                    abort(409)
                if action == 'cancel':
                    conn.execute('DELETE FROM stocktake_drafts WHERE owner=?', (owner,))
                    draft = None
                elif draft['status'] != 'done':
                    if action == 'count':
                        try:
                            product_id = int(request.form.get('product', ''))
                            count = int(request.form.get('count', ''))
                        except ValueError:
                            abort(400)
                        item = next((i for i in draft['items'] if i['id'] == product_id), None)
                        if item is None or not 0 <= count <= 1000000:
                            abort(400)
                        item['count'] = count
                    else:
                        if any('count' not in i for i in draft['items']):
                            abort(400)
                        location = conn.execute('SELECT name FROM standorte WHERE id=? AND aktiv=1', (draft['location_id'],)).fetchone()
                        baseline = [{k: i[k] for k in ('id', 'name', 'expected', 'revision')} for i in draft['items']]
                        if not location or snapshot(conn, draft['location_id']) != baseline:
                            error, status = 'stocktake_conflict', 409
                        else:
                            for item in draft['items']:
                                delta = item['count'] - item['expected']
                                if not delta:
                                    continue
                                stock = adjust_location_stock(conn, item['id'], delta, location_id=draft['location_id'])
                                product = conn.execute('SELECT preis_cent,waehrung FROM produkte WHERE id=?', (item['id'],)).fetchone()
                                conn.execute('''INSERT INTO buchungen(ean,produkt,aktion,zeitpunkt,menge,bestand_vorher,bestand_nachher,
                                    quelle,einzelpreis_cent,waehrung,benutzer_id,benutzer_name,produkt_id,standort_id,standort_name)
                                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                                    (f"produkt:{item['id']}",item['name'],'Bestandskorrektur',datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                                     delta,stock['before'],stock['after'],'inventory-correction',product['preis_cent'],product['waehrung'],
                                     user_id,user_name,item['id'],draft['location_id'],location['name']))
                            draft['status'] = 'done'
                            changed = True
                    conn.execute('UPDATE stocktake_drafts SET payload=? WHERE owner=?', (json.dumps(draft), owner))
            else:
                abort(400)
        locations = conn.execute('SELECT id,name FROM standorte WHERE aktiv=1 ORDER BY name').fetchall()
        conn.commit()
    if changed:
        try:
            sync_home_assistant_shopping_list_data()
        except Exception:
            current_app.logger.warning('Home Assistant sync after stocktake failed')
    if request.method == 'POST' and not error:
        return redirect(url_for('stocktake.stocktake'))
    step = next((n for n, i in enumerate(draft['items']) if 'count' not in i), len(draft['items'])) if draft else 0
    if draft and request.args.get('step', '').isdigit():
        step = min(int(request.args['step']), step)
    return render_page(PAGE, draft=draft, locations=locations, step=step, csrf=csrf, error=error), status
