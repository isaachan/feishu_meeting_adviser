"""Advisor GUI-face HTTP client (CONTRACT_ADVISOR_API §8).

stdlib-only (headless-testable). Never logs headers or bodies: requests carry
the device_token and login URLs.
"""
import json
import ssl
from functools import lru_cache
from urllib import error, parse, request

from . import __version__

LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '::1')


@lru_cache(maxsize=1)
def _ssl_context():
    """Use the OS trust store so packaged builds can verify GitHub TLS.

    A PyInstaller app has no Python certificate bundle on the target machine.
    ``truststore`` uses the macOS Keychain / Windows cert store, which also
    covers corporate proxy roots. ``certifi`` is the fallback for platforms
    where the native store is unavailable.
    """
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001 - fall back to a bundled CA file
        try:
            import certifi
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:  # noqa: BLE001 - last resort: system OpenSSL paths
            return ssl.create_default_context()


def _opener_for(base_url):
    """Use system/corporate proxies except for loopback test targets.

    The GUI runs on organizer laptops inside the intranet, where HTTP may only
    be reachable through the configured proxy. Disabling proxies made the
    client fail with intermittent timeouts even though the server was up.
    """
    context = _ssl_context()
    https = request.HTTPSHandler(context=context)
    host = (parse.urlsplit(base_url).hostname or '').lower()
    if host in LOOPBACK_HOSTS or host.endswith('.localhost'):
        return request.build_opener(request.ProxyHandler({}), https)
    return request.build_opener(https)


class ApiError(Exception):
    """Non-2xx reply; ``code`` follows the contract (bad_token/expired/...)."""

    def __init__(self, status, code, message='', **extra):
        self.status, self.code, self.message = status, code, message
        self.extra = extra
        self.min_supported = extra.get('min_supported')
        super().__init__(f'{status} {code}: {message}')


class NetworkError(Exception):
    """Transport-level failure (offline, timeout, malformed reply)."""


class GuiApiClient:
    def __init__(self, base_url, *, timeout=10.0, opener=None, client_version=None):
        if not isinstance(base_url, str):
            raise ValueError('base_url required')
        value = base_url.strip().rstrip('/')
        if not value.startswith(('http://', 'https://')):
            raise ValueError('server url must start with http:// or https://')
        self.base_url = value
        self.timeout = timeout
        self.client_version = client_version or __version__
        self._open = opener or _opener_for(value).open

    def _call(self, method, path, *, body=None, token=None):
        headers = {'Accept': 'application/json',
                   'X-Client-Version': self.client_version}
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        if token is not None:
            headers['Authorization'] = 'Bearer ' + token
        req = request.Request(self.base_url + path, data=data, method=method,
                              headers=headers)
        try:
            with self._open(req, timeout=self.timeout) as response:
                raw = response.read()
        except error.HTTPError as exc:
            raise _http_error(exc) from None
        except (error.URLError, TimeoutError, OSError) as exc:
            raise NetworkError(str(exc)) from exc
        try:
            payload = json.loads(raw) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise NetworkError('invalid json payload') from None
        if not isinstance(payload, dict):
            raise NetworkError('unexpected payload shape')
        return payload

    def login_start(self):
        return self._call('POST', '/gui/login/start', body={})

    def login_poll(self, device_code):
        return self._call('GET', '/gui/login/poll?device_code=' + parse.quote(device_code))

    def sessions(self, device_token):
        return self._call('GET', '/gui/sessions', token=device_token)

    def logout(self, device_token):
        return self._call('POST', '/gui/logout', body={}, token=device_token)


def _http_error(exc):
    try:
        payload = json.loads(exc.read() or b'{}')
    except (ValueError, UnicodeDecodeError):
        payload = {}
    detail = payload.get('error') if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        detail = {}
    extra = {key: value for key, value in detail.items()
             if key not in ('code', 'message')}
    return ApiError(exc.code, detail.get('code', 'internal'),
                    detail.get('message', ''), **extra)
