"""OpenObserve search client for the session log bundles (stdlib only).

Speaks ``POST /api/{org}/_search?use_cache=false`` (SQL + time range +
``from``/``size`` paging). The query string bypasses OpenObserve's result cache,
which would otherwise replay a stale page for a session still being logged.
The response's ``total`` is the page size, not the overall match count (verified
against OpenObserve v1.2.0), so callers page until a short page comes back.
The stream contract is documented in docs/plans/LOGGING.md.
"""
import base64
import json
from urllib import error, request


class OpenObserveError(Exception):
    def __init__(self, status, code, message=''):
        super().__init__(f'{status} {code}: {message}' if message else f'{status} {code}')
        self.status, self.code, self.message = status, code, message


class OpenObserveClient:
    def __init__(self, base_url='http://127.0.0.1:5080', *, org='default', user='',
                 password='', timeout=60, opener=None):
        self.base_url = base_url.rstrip('/')
        self.org = org
        self.timeout = timeout
        token = base64.b64encode(f'{user}:{password}'.encode()).decode()
        self._headers = {'Content-Type': 'application/json',
                         'Authorization': 'Basic ' + token}
        self.opener = opener or request.build_opener(request.ProxyHandler({})).open

    def search(self, sql, start_us, end_us, *, size=1000, offset=0,
               search_type='download'):
        """Return ``(hits, total)`` for one page of the query; ``total`` == page size."""
        body = {'query': {'sql': sql, 'start_time': int(start_us), 'end_time': int(end_us),
                          'from': int(offset), 'size': int(size)},
                'search_type': search_type}
        req = request.Request(f'{self.base_url}/api/{self.org}/_search?use_cache=false',
                              data=json.dumps(body).encode(), method='POST',
                              headers=self._headers)
        try:
            with self.opener(req, timeout=self.timeout) as response:
                payload = json.loads(response.read() or b'{}')
        except error.HTTPError as exc:
            try:
                details = json.loads(exc.read() or b'{}')
            except ValueError:
                details = {}
            raise OpenObserveError(exc.code, details.get('code', 'http_error'),
                                   details.get('message', '')) from None
        except (error.URLError, OSError, ValueError) as exc:
            raise OpenObserveError(502, 'openobserve_unreachable',
                                   exc.__class__.__name__) from exc
        if not isinstance(payload, dict):
            raise OpenObserveError(502, 'openobserve_unreachable', 'bad payload')
        return list(payload.get('hits') or []), int(payload.get('total') or 0)
