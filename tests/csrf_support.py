"""Browser-like client for legacy integration tests; CSRF remains enabled."""
from flask.testing import FlaskClient
from werkzeug.datastructures import Headers


class CsrfClient(FlaskClient):
    def open(self, *args, **kwargs):
        automatic = kwargs.pop('csrf', True)
        method = kwargs.get('method', 'GET').upper()
        data = kwargs.get('data')
        headers = Headers(kwargs.get('headers'))
        if (automatic and method not in {'GET', 'HEAD', 'OPTIONS'}
                and 'X-CSRF-Token' not in headers
                and not (hasattr(data, 'keys') and 'csrf_token' in data)):
            response = super().open('/api/csrf', method='GET')
            assert response.status_code == 200, 'CSRF bootstrap failed'
            headers['X-CSRF-Token'] = response.get_json()['csrf_token']
            kwargs['headers'] = headers
        return super().open(*args, **kwargs)
