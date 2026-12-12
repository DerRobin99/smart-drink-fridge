"""Session-bound CSRF protection for browser writes, including anonymous setup."""
import hmac
import secrets
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from flask import current_app, jsonify, request, session

SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})


def csrf_token():
    token = session.get('_csrf_token')
    if not isinstance(token, str) or len(token) != 64:
        token = secrets.token_hex(32)
        session['_csrf_token'] = token
    return token


def csrf_exempt(view):
    """Only for endpoints authenticating independently of browser cookies."""
    view._csrf_exempt = True
    return view


def protect_request():
    if request.method in SAFE_METHODS or request.endpoint is None:
        return None
    view = current_app.view_functions.get(request.endpoint)
    if getattr(view, '_csrf_exempt', False):
        return None
    expected = session.get('_csrf_token')
    supplied = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token', '')
    if (not isinstance(expected, str) or not isinstance(supplied, str)
            or len(expected) != 64 or len(supplied) != 64
            or not hmac.compare_digest(expected.encode(), supplied.encode())):
        if request.path.startswith('/api/') or request.is_json:
            return jsonify(ok=False, error='csrf_failed', message='Reload the page and try again.'), 400
        return ('<!doctype html><html><meta charset="utf-8"><title>Request expired</title>'
                '<h1>Anfrage abgelaufen / Request expired</h1>'
                '<p>Bitte die Seite neu laden und erneut versuchen. '
                'Please reload the page and try again.</p></html>'), 400
    return None


def init_csrf(app):
    # Register before setup/auth hooks so redirects cannot bypass validation.
    app.before_request(protect_request)
    app.jinja_env.globals['csrf_token'] = csrf_token

    @app.get('/api/csrf')
    def csrf_bootstrap():
        response = jsonify(csrf_token=csrf_token())
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response


class _FormTokens(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.offsets = [0]
        # HTMLParser counts only LF as a line break, not Unicode separators.
        for line in html.split('\n'):
            self.offsets.append(self.offsets[-1] + len(line) + 1)
        self.insertions = []

    def handle_starttag(self, tag, attrs):
        if tag != 'form':
            return
        attrs = dict(attrs)
        if (attrs.get('method') or 'get').lower() != 'post':
            return
        # Never put a session token in a form submitted to another origin.
        target = urlsplit(urljoin(request.url, attrs.get('action') or request.url))
        origin = urlsplit(request.url)
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            return
        line, column = self.getpos()
        self.insertions.append(self.offsets[line - 1] + column + len(self.get_starttag_text()))


def protect_forms(html):
    parser = _FormTokens(html)
    parser.feed(html)
    if not parser.insertions:
        return html
    hidden = f'<input type="hidden" name="csrf_token" value="{csrf_token()}">'
    chunks = []
    previous = 0
    for position in parser.insertions:
        chunks.extend((html[previous:position], hidden))
        previous = position
    chunks.append(html[previous:])
    return ''.join(chunks)
