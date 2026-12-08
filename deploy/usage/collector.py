"""Minimal collector: only installation/week/version/activity, 90-day retention.
Run behind TLS with access logging disabled. Never log request bodies or IPs.
"""
import os
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from flask import Flask, abort, request

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 1024
DB = os.getenv('USAGE_DATABASE', '/var/lib/sdf-usage/reports.db')


def connection():
    db = sqlite3.connect(DB, timeout=5)
    db.execute('''CREATE TABLE IF NOT EXISTS reports (
        installation TEXT NOT NULL, week TEXT NOT NULL, version TEXT NOT NULL,
        active INTEGER NOT NULL, PRIMARY KEY (installation, week))''')
    db.execute('DELETE FROM reports WHERE week < ?', ((datetime.now(timezone.utc).date()-timedelta(days=89)).isoformat(),))
    return db


@app.post('/v1/report')
def report():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {'schema', 'installation', 'week', 'version', 'active'}:
        abort(400)
    if type(data['schema']) is not int or data['schema'] != 1 or type(data['active']) is not bool:
        abort(400)
    for key, pattern in [('installation', r'[0-9a-f]{32}'), ('version', r'v?\d{1,4}\.\d{1,4}\.\d{1,4}'), ('week', r'\d{4}-\d{2}-\d{2}')]:
        if not isinstance(data[key], str) or not re.fullmatch(pattern, data[key]):
            abort(400)
    try:
        week = date.fromisoformat(data['week'])
    except ValueError:
        abort(400)
    today = datetime.now(timezone.utc).date()
    monday = today - timedelta(days=today.weekday())
    if week != monday - timedelta(days=7):
        abort(400)
    with closing(connection()) as db, db:
        # Retries cannot increase the count. Keep the first accepted report.
        db.execute('INSERT OR IGNORE INTO reports VALUES (?, ?, ?, ?)',
                   (data['installation'], data['week'], data['version'], int(data['active'])))
    return '', 204


@app.get('/health')
def health():
    return {'ok': True}


if __name__ == '__main__':
    # Operator-only aggregate view; no publicly accessible analytics endpoint.
    with closing(connection()) as db, db:
        for row in db.execute('SELECT week, count(*), sum(active) FROM reports GROUP BY week ORDER BY week'):
            print('week=%s reporting_installations=%s active_installations=%s' % row)
