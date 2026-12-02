"""Bounded HTTP transport for one owned OpenCode loopback server."""
import base64
import json
import socket
import time
from urllib import error, request

from .base import BackendError


class _TransportDisconnected(Exception):
    pass


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class OpenCodeTransport:
    def __init__(self, opener, guard):
        self.opener = opener
        self.guard = guard

    def request(self, origin, password, deadline, method, path, payload=None):
        self.guard()
        if deadline is None or password is None or origin is None:
            raise BackendError('backend_unavailable')
        remaining = deadline - time.monotonic()
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        req = request.Request(origin + path, data=body, method=method, headers={
            'Authorization': 'Basic ' + base64.b64encode(
                ('meeting-adviser:' + password).encode()).decode(),
            'Content-Type': 'application/json', 'Accept': 'application/json'})
        try:
            # Verification endpoints (notably /provider) may fetch a remote
            # catalog and exceed a tight per-request budget on slower links;
            # the decision deadline watchdog still bounds the whole call.
            with self.opener.open(req, timeout=min(10.0, max(0.01, remaining))) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise BackendError('output_invalid')
                self.guard()
                return json.loads(raw) if raw else None
        except error.HTTPError as exc:
            self.guard()
            exc.close()
            raise BackendError('backend_unavailable') from None
        except (error.URLError, OSError, socket.timeout):
            self.guard()
            raise _TransportDisconnected() from None
        except (ValueError, TypeError):
            self.guard()
            raise BackendError('output_invalid') from None

