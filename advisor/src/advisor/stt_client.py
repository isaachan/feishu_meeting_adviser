"""Cloud-internal STT client: one stt-server session per ingest connection.

Speaks the CONTRACT_STT_STREAM v2 shape (docs/) against a stt-server running
auth=none (intranet baseline per DEPLOYMENT §2). Finals are delivered through
the on_final callback supplied by the ingest gateway.

The background reader is the session's only receiver. `close()` sends `stop`
and waits for the reader to observe `stopped`, so the server's tail `final`
events are delivered (in order) before the handshake completes.
"""
import asyncio
import json
import logging
from dataclasses import dataclass

import websockets

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class StopResult:
    """Outcome of the `stop` -> tail finals -> `stopped` handshake."""

    ok: bool
    reason: str = ''


class RemoteSttSession:
    def __init__(self, url: str, session_id: str, source: str,
                 on_final, *, connect_timeout=5.0, stop_timeout=10.0):
        self.url = url.rstrip('/')
        self.source_id = f'{session_id}:{source}'
        self.on_final = on_final
        self.connect_timeout = connect_timeout
        self.stop_timeout = stop_timeout
        self._ws = None
        self._reader = None
        self._stopped = asyncio.Event()
        self._stop_reason = None
        self._close_lock = asyncio.Lock()
        self._close_result = None
        self.finals = 0

    async def _connect(self):
        LOG.info('stt connecting: url=%s source_id=%s', self.url, self.source_id)
        self._ws = await asyncio.wait_for(
            websockets.connect(self.url, max_size=1_048_576, ping_interval=20,
                               proxy=None),
            timeout=self.connect_timeout)
        ws = self._ws
        await ws.send(json.dumps({
            'type': 'start', 'protocol': 2, 'source_id': self.source_id,
            'rate': 16000, 'channels': 1}))
        self._reader = asyncio.create_task(self._read(ws))
        LOG.info('stt started: source_id=%s', self.source_id)

    async def _read(self, ws):
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(message, dict):
                    continue
                kind = message.get('type')
                if kind == 'final':
                    self.finals += 1
                    LOG.info('stt final: source_id=%s finals=%s offsets=%s-%s text="%s"',
                             self.source_id, self.finals,
                             message.get('start_offset'), message.get('end_offset'),
                             str(message.get('text') or '')[:120])
                    self.on_final(str(message.get('text') or ''),
                                  int(message.get('start_offset') or 0),
                                  int(message.get('end_offset') or 0),
                                  self.source_id)
                elif kind == 'stopped':
                    LOG.info('stt stopped: source_id=%s finals=%s',
                             self.source_id, self.finals)
                    return
                elif kind == 'error':
                    self._stop_reason = (f"stt error {message.get('code')}: "
                                         f"{message.get('message')}")
                    LOG.warning('stt error frame: source_id=%s code=%s message=%s',
                                self.source_id, message.get('code'),
                                message.get('message'))
                    return
        except websockets.ConnectionClosed as exc:
            code = getattr(exc.rcvd, 'code', None) if exc.rcvd is not None else None
            if code == 1000:
                LOG.info('stt connection closed: source_id=%s code=%s finals=%s',
                         self.source_id, code, self.finals)
            else:
                LOG.warning('stt connection closed abnormally: source_id=%s '
                            'code=%s finals=%s', self.source_id, code, self.finals)
            if self._stop_reason is None:
                self._stop_reason = f'connection closed (code={code})'
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reader must always signal close()
            LOG.exception('stt reader failed: source_id=%s', self.source_id)
            if self._stop_reason is None:
                self._stop_reason = f'reader failed: {exc!r}'
        finally:
            self._stopped.set()

    async def feed(self, pcm: bytes) -> None:
        if self._ws is None:
            await self._connect()
        ws = self._ws
        assert ws is not None
        await ws.send(pcm)

    async def gap(self) -> None:
        if self._ws is not None:
            await self._ws.send(json.dumps({'type': 'gap'}))

    async def close(self) -> StopResult:
        """Finish the STT session; idempotent and always bounded."""
        async with self._close_lock:
            if self._close_result is None:
                self._close_result = await self._close_locked()
            return self._close_result

    async def _close_locked(self) -> StopResult:
        ws = self._ws
        if ws is None:
            LOG.info('stt close skipped (never connected): source_id=%s',
                     self.source_id)
            return StopResult(True, 'not connected')
        LOG.info('stt closing: source_id=%s finals=%s', self.source_id, self.finals)
        try:
            await ws.send(json.dumps({'type': 'stop'}))
        except websockets.ConnectionClosed as exc:
            if self._stop_reason is None:
                self._stop_reason = f'connection closed before stopped: {exc}'
        except OSError as exc:
            if self._stop_reason is None:
                self._stop_reason = f'stop send failed: {exc}'
        else:
            try:
                await asyncio.wait_for(self._stopped.wait(),
                                       timeout=self.stop_timeout)
            except asyncio.TimeoutError:
                if self._stop_reason is None:
                    self._stop_reason = (
                        f'no stopped within {self.stop_timeout:.1f}s')
                LOG.warning('stt stop timed out: source_id=%s finals=%s',
                            self.source_id, self.finals)
        await self._teardown(ws)
        if self._stop_reason is None:
            LOG.info('stt closed: source_id=%s finals=%s',
                     self.source_id, self.finals)
            return StopResult(True, 'stopped')
        LOG.warning('stt close failed: source_id=%s reason=%s finals=%s',
                    self.source_id, self._stop_reason, self.finals)
        return StopResult(False, self._stop_reason)

    async def _teardown(self, ws):
        reader = self._reader
        self._reader = None
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        try:
            await ws.close()
        except Exception:  # noqa: BLE001 - best effort
            pass


class RemoteSttSessionFactory:
    def __init__(self, url: str):
        self.url = url

    def open(self, session_id: str, source: str, on_final):
        session = RemoteSttSession(self.url, session_id, source, on_final)
        return _Connected(session)


class _Connected:
    def __init__(self, session: RemoteSttSession):
        self.session = session

    async def feed(self, pcm: bytes) -> None:
        await self.session.feed(pcm)

    async def gap(self) -> None:
        await self.session.gap()

    async def close(self) -> StopResult:
        return await self.session.close()
