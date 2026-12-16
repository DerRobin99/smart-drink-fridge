"""Location-scoped stocktake drafts, atomically confirmed with conflict detection."""
import json
import secrets
import time
from contextlib import closing
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape

from flask import Blueprint, abort, current_app, redirect, request, send_file, session, url_for
from location_inventory import adjust_location_stock, record_inventory_correction, resolve_location
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle
from routes.home_assistant import sync_home_assistant_shopping_list_data
from utils.auth import booking_user, settings_admin_required
from utils.db import get_db
from utils.render import HTML_START, render_page

stocktake_bp = Blueprint('stocktake', __name__)


def snapshot(conn, location_id):
    return [dict(row) for row in conn.execute('''
        WITH local_transfers AS (
            SELECT produkt_id, MAX(id) AS revision
            FROM bestands_umlagerungen
            WHERE von_standort_id = :location OR zu_standort_id = :location
            GROUP BY produkt_id
        )
        SELECT p.id, p.name, COALESCE(s.bestand, 0) AS expected,
               COALESCE((SELECT MAX(b.id) FROM buchungen b
                         WHERE b.produkt_id = p.id AND b.standort_id = :location), 0) AS revision,
               COALESCE(t.revision, 0) AS transfer_revision
        FROM produkte p
        LEFT JOIN standort_bestaende s ON s.produkt_id = p.id AND s.standort_id = :location
        LEFT JOIN local_transfers t ON t.produkt_id = p.id
        ORDER BY p.name COLLATE NOCASE, p.id
    ''', {"location": location_id})]


PAGE = HTML_START + '''
<a href="/einstellungen">{{ t('settings') }}</a>
<h1>{{ t('stocktake_title') }}</h1>
{% if error %}<div class="card" role="alert">{{ t(error) }}</div>{% endif %}
{% if not draft %}
<div class="card"><p>{{ t('stocktake_intro') }}</p>
<form method="post">
<label>{{ t('stocktake_location') }} <select name="location" required>
{% for location in locations %}<option value="{{ location.id }}">{{ location.name }}</option>{% endfor %}
</select></label><button name="action" value="start">{{ t('stocktake_start') }}</button></form></div>
{% else %}
<p><strong>{{ draft.location_name }}</strong> · {{ t('stocktake_scope') }}</p>
{% if draft.status == 'draft' and step < draft['items']|length %}
{% set item = draft['items'][step] %}
<div class="card"><p>{{ step + 1 }} / {{ draft['items']|length }}</p><h2>{{ item.name }}</h2>
<p>{{ t('stocktake_expected') }}: {{ item.expected }}</p>
<form method="post">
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
{% if draft.status == 'draft' %}<form method="post"><input type="hidden" name="draft" value="{{ draft.id }}"><button name="action" value="commit">{{ t('stocktake_confirm') }}</button></form>{% endif %}
{% endif %}
<form method="post" style="margin-top:24px"><input type="hidden" name="draft" value="{{ draft.id }}"><button class="filter" name="action" value="cancel">{{ t('stocktake_new') if draft.status == 'done' else t('stocktake_cancel') }}</button></form>
{% endif %}
{% if reports %}
<h2>{{ t('stocktake_archive') }}</h2>
<div style="overflow-x:auto"><table><thead><tr><th>{{ t('stocktake_date') }}</th><th>{{ t('stocktake_location') }}</th><th>{{ t('stocktake_person') }}</th><th>{{ t('stocktake_report_actions') }}</th></tr></thead><tbody>
{% for report in reports %}<tr><td>{{ report.completed_at }}</td><td>{{ report.location_name }}</td><td>{{ report.user_name }}</td><td>
<a href="{{ url_for('stocktake.download_report', report_id=report.id) }}">{{ t('stocktake_download') }}</a>
<form method="post" action="{{ url_for('stocktake.delete_report', report_id=report.id) }}" style="display:inline" onsubmit="return confirm({{ t('stocktake_delete_confirm')|tojson|forceescape }})"><button class="filter">{{ t('stocktake_delete') }}</button></form>
</td></tr>{% endfor %}</tbody></table></div>
{% endif %}
'''


def _count_item(draft):
    try:
        product_id = int(request.form.get('product', ''))
        count = int(request.form.get('count', ''))
    except ValueError:
        abort(400)
    item = next((item for item in draft['items'] if item['id'] == product_id), None)
    if item is None or not 0 <= count <= 1_000_000:
        abort(400)
    item['count'] = count


def _commit_draft(conn, draft, user_id, user_name):
    """Validate the entire snapshot before applying any stock corrections."""
    if any('count' not in item for item in draft['items']):
        abort(400)
    location = conn.execute(
        'SELECT name FROM standorte WHERE id=? AND aktiv=1', (draft['location_id'],)
    ).fetchone()
    fields = ('id', 'name', 'expected', 'revision', 'transfer_revision')
    baseline = [{key: item.get(key) for key in fields} for item in draft['items']]
    if not location or snapshot(conn, draft['location_id']) != baseline:
        return False
    for item in draft['items']:
        delta = item['count'] - item['expected']
        if delta:
            stock = adjust_location_stock(conn, item['id'], delta, location_id=draft['location_id'])
            record_inventory_correction(
                conn, item['id'], draft['location_id'], stock['before'], stock['after'], user_id, user_name,
            )
    completed_at = datetime.now().astimezone().isoformat(timespec='seconds')
    report_items = [{'name': item['name'], 'before': item['expected'], 'after': item['count']}
                    for item in draft['items']]
    cursor = conn.execute(
        'INSERT INTO stocktake_reports(completed_at,location_name,user_name,payload) VALUES(?,?,?,?)',
        (completed_at, location['name'], user_name or '', json.dumps(report_items, ensure_ascii=False)),
    )
    draft['report_id'] = cursor.lastrowid
    draft['status'] = 'done'
    return True


def _apply_action(conn, owner, user_id, user_name, draft):
    """Return the draft, optional error, HTTP status and sync requirement."""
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
            return None, 'stocktake_empty', 400, False
        draft = dict(id=secrets.token_urlsafe(24), status='draft', items=items, **location)
        conn.execute('INSERT INTO stocktake_drafts(owner,user_id,created_at,payload) VALUES(?,?,?,?)',
                     (owner, user_id, time.time(), json.dumps(draft)))
        return draft, None, 200, False
    if action not in {'count', 'commit', 'cancel'}:
        abort(400)
    if not draft or request.form.get('draft') != draft['id']:
        abort(409)
    if action == 'cancel':
        conn.execute('DELETE FROM stocktake_drafts WHERE owner=?', (owner,))
        return None, None, 200, False
    if draft['status'] == 'done':
        return draft, None, 200, False
    changed = False
    if action == 'count':
        _count_item(draft)
    else:
        changed = _commit_draft(conn, draft, user_id, user_name)
        if not changed:
            return draft, 'stocktake_conflict', 409, False
    conn.execute('UPDATE stocktake_drafts SET payload=? WHERE owner=?', (json.dumps(draft), owner))
    return draft, None, 200, changed


@stocktake_bp.route('/einstellungen/inventur', methods=['GET', 'POST'])
@settings_admin_required
def stocktake():
    owner = session.setdefault('stocktake_owner', secrets.token_urlsafe(32))
    user_id, user_name = booking_user()
    error, status, changed = None, 200, False
    with closing(get_db()) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('DELETE FROM stocktake_drafts WHERE created_at < ?', (time.time()-86400,))
        row = conn.execute('SELECT * FROM stocktake_drafts WHERE owner=? AND user_id IS ?', (owner, user_id)).fetchone()
        draft = json.loads(row['payload']) if row else None
        if request.method == 'POST':
            draft, error, status, changed = _apply_action(conn, owner, user_id, user_name, draft)
        locations = conn.execute('SELECT id,name FROM standorte WHERE aktiv=1 ORDER BY name').fetchall()
        reports = conn.execute('SELECT id,completed_at,location_name,user_name FROM stocktake_reports ORDER BY id DESC').fetchall()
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
    return render_page(PAGE, draft=draft, locations=locations, reports=reports, step=step, error=error), status


@stocktake_bp.get('/einstellungen/inventur/abschluss/<int:report_id>.pdf')
@settings_admin_required
def download_report(report_id):
    with closing(get_db()) as conn:
        report = conn.execute('SELECT * FROM stocktake_reports WHERE id=?', (report_id,)).fetchone()
    if report is None:
        abort(404)
    font = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
    pdfmetrics.registerFont(TTFont('StocktakeSans', font))
    styles = getSampleStyleSheet()
    for style in styles.byName.values():
        style.fontName = 'StocktakeSans'
    body = styles['BodyText']
    title = styles['Title']
    def paragraph(value):
        return Paragraph(escape(str(value)), body)
    content = [Paragraph('Inventurabschluss', title), Spacer(1, 6 * mm),
               paragraph(f"Datum: {report['completed_at']}"),
               paragraph(f"Standort: {report['location_name']}"),
               paragraph(f"Durchgeführt von: {report['user_name'] or '–'}"), Spacer(1, 6 * mm)]
    rows = [[paragraph(label) for label in ('Produkt', 'Vorher', 'Nachher', 'Differenz')]]
    for item in json.loads(report['payload']):
        rows.append([paragraph(item['name']), paragraph(item['before']), paragraph(item['after']),
                     paragraph(f"{item['after'] - item['before']:+d}")])
    table = LongTable(rows, colWidths=[85 * mm, 25 * mm, 25 * mm, 25 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('GRID', (0, 0), (-1, -1), 0.3, colors.grey),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.whitesmoke]),
    ]))
    content.append(table)
    output = BytesIO()
    SimpleDocTemplate(output, leftMargin=20 * mm, rightMargin=20 * mm).build(content)
    output.seek(0)
    response = send_file(output, mimetype='application/pdf', as_attachment=True,
                         download_name=f'inventur-{report_id}.pdf', max_age=0)
    response.headers['Cache-Control'] = 'no-store'
    return response


@stocktake_bp.post('/einstellungen/inventur/abschluss/<int:report_id>/loeschen')
@settings_admin_required
def delete_report(report_id):
    with closing(get_db()) as conn, conn:
        result = conn.execute('DELETE FROM stocktake_reports WHERE id=?', (report_id,))
        if not result.rowcount:
            abort(404)
    return redirect(url_for('stocktake.stocktake'))
