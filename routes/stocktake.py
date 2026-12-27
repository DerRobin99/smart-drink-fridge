"""Location-scoped stocktake drafts, atomically confirmed with conflict detection."""
import json
import secrets
import time
from contextlib import closing
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    request,
    send_file,
    session,
    url_for,
)
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    LongTable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)

from location_inventory import (
    adjust_location_stock,
    record_inventory_correction,
    resolve_location,
)
from routes.home_assistant import sync_home_assistant_shopping_list_data
from utils.auth import booking_user, settings_admin_required
from utils.db import get_db
from utils.operations import REASONS, correction_detail
from utils.render import product_label, render_page
from utils.scan_state import mark_count, start_mode
from utils.stock_dates import save_booking_dates

stocktake_bp = Blueprint('stocktake', __name__)


def snapshot(conn, location_id):
    rows = conn.execute('''
        WITH local_transfers AS (
            SELECT produkt_id, MAX(id) AS revision
            FROM bestands_umlagerungen
            WHERE von_standort_id = :location OR zu_standort_id = :location
            GROUP BY produkt_id
        )
        SELECT p.id, p.name, p.marke, p.verpackungsinfo, COALESCE(s.bestand, 0) AS expected,
               COALESCE((SELECT MAX(b.id) FROM buchungen b
                         WHERE b.produkt_id = p.id AND b.standort_id = :location), 0) AS revision,
               COALESCE(t.revision, 0) AS transfer_revision
        FROM produkte p
        LEFT JOIN standort_bestaende s ON s.produkt_id = p.id AND s.standort_id = :location
        LEFT JOIN local_transfers t ON t.produkt_id = p.id
        ORDER BY p.name COLLATE NOCASE, p.id
    ''', {"location": location_id})
    return [{"id": row["id"], "name": product_label(row), "expected": row["expected"],
             "revision": row["revision"], "transfer_revision": row["transfer_revision"]} for row in rows]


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
    item.pop('conflict', None)
    if count < item['expected']:
        reason = request.form.get("reason") or "missing"
        note = request.form.get("note", "").strip()
        if reason not in REASONS or len(note) > 250:
            abort(400)
        item.update(reason=reason, note=note)
    draft.pop('undo', None)
    draft.pop('last_scan', None)


def _commit_draft(conn, draft, user_id, user_name):
    """Validate the entire snapshot before applying any stock corrections."""
    if any('count' not in item for item in draft['items']):
        abort(400)
    location = conn.execute(
        'SELECT name FROM standorte WHERE id=? AND aktiv=1', (draft['location_id'],)
    ).fetchone()
    fields = ('id', 'name', 'expected', 'revision', 'transfer_revision')
    baseline = [{key: item.get(key) for key in fields} for item in draft['items']]
    latest = snapshot(conn, draft['location_id'])
    if (not location or location['name'] != draft['location_name']
            or any(item['transfer_revision'] is None for item in baseline)
            or {item['id'] for item in baseline} != {item['id'] for item in latest}):
        return False
    current = {item['id']: item for item in latest}
    conflicts = []
    for old, item in zip(baseline, draft['items']):
        new = current[old['id']]
        if old != new:
            cause = ('transfer_changed' if old['transfer_revision'] != new['transfer_revision']
                     else 'booking_changed' if old['revision'] != new['revision'] else 'item_changed')
            item.clear()
            item.update(new, conflict=cause)
            conflicts.append(item['name'])
    if conflicts:
        draft.pop('last_scan', None)
        draft.pop('undo', None)
        return False
    mark_count(conn, draft['location_id'])
    for item in draft['items']:
        delta = item['count'] - item['expected']
        if delta:
            stock = adjust_location_stock(conn, item['id'], delta, location_id=draft['location_id'], scanner_id='')
            booking = record_inventory_correction(
                conn, item['id'], draft['location_id'], stock['before'], stock['after'], user_id, user_name,
            )
            if delta < 0:
                save_booking_dates(conn, booking, stock['dates'])
                correction_detail(conn, booking, delta, item.get("reason"), item.get("note", ""))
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
            location_id = int(request.form.get('location', ''))
            if not 1 <= location_id < 2**63:
                abort(400)
            location = resolve_location(conn, scanner_id='', location_id=location_id)
        except ValueError:
            abort(400)
        items = snapshot(conn, location['location_id'])
        if not items:
            return None, 'stocktake_empty', 400, False
        draft = dict(id=secrets.token_urlsafe(24), status='draft', items=items, edit=0, **location)
        if request.form.get('scanner'):
            _bind(conn, draft, owner, user_id)
        conn.execute('INSERT INTO stocktake_drafts(owner,user_id,created_at,payload) VALUES(?,?,?,?)',
                     (owner, user_id, time.time(), json.dumps(draft)))
        return draft, None, 200, False
    if action not in {'count', 'commit', 'cancel', 'bind', 'release', 'undo'}:
        abort(400)
    if not draft or request.form.get('draft') != draft['id']:
        abort(409)
    if action == 'cancel':
        _release(conn, draft, owner)
        conn.execute('DELETE FROM stocktake_drafts WHERE owner=?', (owner,))
        return None, None, 200, False
    if draft['status'] == 'done':
        return draft, None, 200, False
    if request.form.get('edit') is not None and request.form['edit'] != str(draft.get('edit', 0)):
        return draft, 'scan_updated', 409, False
    changed = False
    error = None
    if action == 'count':
        _count_item(draft)
    elif action == 'bind':
        _bind(conn, draft, owner, user_id)
    elif action == 'release':
        _release(conn, draft, owner)
    elif action == 'undo':
        if not draft.get('undo'):
            abort(409)
        product_id, previous = draft.pop('undo')
        item = next(i for i in draft['items'] if i['id'] == product_id)
        if previous is None:
            item.pop('count', None)
        else:
            item['count'] = previous
        draft.pop('last_scan', None)
    else:
        changed = _commit_draft(conn, draft, user_id, user_name)
        if changed:
            _release(conn, draft, owner)
        elif any('conflict' in i for i in draft['items']):
            error = 'recount_required'
        else:
            return draft, 'stocktake_conflict', 409, False
    draft['edit'] = draft.get('edit', 0) + 1
    conn.execute('UPDATE stocktake_drafts SET payload=? WHERE owner=?', (json.dumps(draft), owner))
    return draft, error, 409 if error else 200, changed


def _bind(conn, draft, owner, user_id):
    scanner = request.form.get('scanner')
    if not scanner or draft.get('scanner'):
        abort(409)
    expires = int(time.time()) + 1800
    token = start_mode(conn, scanner, 'stocktake', owner, draft['location_id'], user_id,
                       {'draft': draft['id']}, expires)
    if not token:
        abort(409)
    draft.update(scanner=scanner, expires=expires)


def _release(conn, draft, owner):
    conn.execute("DELETE FROM scan_modes WHERE owner=? AND mode='stocktake'", (owner,))
    draft.pop('scanner', None)
    draft.pop('expires', None)


@stocktake_bp.route('/einstellungen/inventur', methods=['GET', 'POST'])
@settings_admin_required
def stocktake():
    owner = session.setdefault('stocktake_owner', secrets.token_urlsafe(32))
    user_id, user_name = booking_user()
    error, status, changed = None, 200, False
    with closing(get_db()) as conn:
        cutoff = time.time() - 86400
        if request.method == 'POST':
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('DELETE FROM stocktake_drafts WHERE created_at < ?', (cutoff,))
        row = conn.execute(
            'SELECT payload FROM stocktake_drafts WHERE owner=? AND user_id IS ? AND created_at>=?',
            (owner, user_id, cutoff),
        ).fetchone()
        draft = json.loads(row['payload']) if row else None
        if draft and draft.get('scanner') and not conn.execute(
            "SELECT 1 FROM scan_modes WHERE owner=? AND mode='stocktake' AND expires_at>?",
            (owner, int(time.time()))
        ).fetchone():
            draft.pop('scanner')
        if request.method == 'POST':
            draft, error, status, changed = _apply_action(conn, owner, user_id, user_name, draft)
            conn.commit()
        redirect_after_post = request.method == 'POST' and not error
        if not redirect_after_post:
            locations = [] if draft else conn.execute(
                'SELECT id,name FROM standorte WHERE aktiv=1 ORDER BY name'
            ).fetchall()
            scanners = conn.execute('''SELECT g.scanner_id, g.name, g.standort_id, l.name AS location
                FROM scanner_geraete g JOIN standorte l ON l.id=g.standort_id
                WHERE g.aktiv=1 AND l.aktiv=1 ORDER BY l.name, g.name''').fetchall()
            reports = conn.execute(
                'SELECT id,completed_at,location_name,user_name FROM stocktake_reports ORDER BY id DESC'
            ).fetchall()
    if changed:
        try:
            sync_home_assistant_shopping_list_data()
        except Exception:
            current_app.logger.warning('Home Assistant sync after stocktake failed')
    if redirect_after_post:
        return redirect(url_for('stocktake.stocktake'))
    step = next((n for n, i in enumerate(draft['items']) if 'count' not in i), len(draft['items'])) if draft else 0
    requested_step = request.args.get('step', type=int)
    if draft and requested_step is not None and requested_step >= 0:
        step = min(requested_step, step)
    return render_page(template_name='pages/stocktake.html', draft=draft, locations=locations, reports=reports,
                       scanners=scanners, reasons=REASONS, step=step, error=error), status


@stocktake_bp.get('/einstellungen/inventur/stand')
@settings_admin_required
def progress():
    with closing(get_db()) as conn:
        row = conn.execute('''SELECT d.payload,m.expires_at FROM stocktake_drafts d
            LEFT JOIN scan_modes m ON d.owner=m.owner AND m.mode='stocktake' AND m.expires_at>?
            WHERE d.owner=? AND d.user_id IS ? AND d.created_at>=?''',
            (int(time.time()), session.get("stocktake_owner"), booking_user()[0], time.time()-86400)).fetchone()
    return jsonify(edit=json.loads(row[0]).get("edit", 0) if row and row[1] else -1)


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
