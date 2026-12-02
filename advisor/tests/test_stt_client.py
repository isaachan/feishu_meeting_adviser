"""STT client shutdown handshake: single reader, ordered tail finals, bounded close."""
import asyncio
import json
import unittest

import websockets

from advisor.stt_client import RemoteSttSession


class SttClientHandshakeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = None

    async def asyncTearDown(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def serve(self, handler):
        self.server = await websockets.serve(handler, '127.0.0.1', 0)
        port = self.server.sockets[0].getsockname()[1]
        return f'ws://127.0.0.1:{port}'

    async def session(self, url, finals, *, stop_timeout=5.0):
        return RemoteSttSession(
            url, 's-1', 'loopback',
            lambda text, start, end, _tag: finals.append((text, start, end)),
            stop_timeout=stop_timeout)

    async def recv_start(self, ws):
        start = json.loads(await ws.recv())
        self.assertEqual(start['type'], 'start')
        await ws.send(json.dumps({'type': 'started', 'protocol': 2}))

    async def test_tail_final_is_delivered_before_close_completes(self):
        async def handler(ws):
            await self.recv_start(ws)
            async for raw in ws:
                if isinstance(raw, str) and json.loads(raw).get('type') == 'stop':
                    await ws.send(json.dumps({
                        'type': 'final', 'text': '尾句',
                        'start_offset': 0, 'end_offset': 16000}))
                    await ws.send(json.dumps({'type': 'stopped', 'finals': 1}))
                    return

        url = await self.serve(handler)
        finals = []
        stt = await self.session(url, finals)
        await stt.feed(b'\x00\x00' * 160)
        result = await stt.close()

        self.assertTrue(result.ok, result.reason)
        self.assertEqual([item[0] for item in finals], ['尾句'])
        self.assertEqual(stt.finals, 1)

    async def test_multiple_tail_finals_keep_server_order(self):
        async def handler(ws):
            await self.recv_start(ws)
            async for raw in ws:
                if isinstance(raw, str) and json.loads(raw).get('type') == 'stop':
                    for index, text in enumerate(('一', '二', '三')):
                        await ws.send(json.dumps({
                            'type': 'final', 'text': text,
                            'start_offset': index * 16000,
                            'end_offset': (index + 1) * 16000}))
                    await ws.send(json.dumps({'type': 'stopped', 'finals': 3}))
                    return

        url = await self.serve(handler)
        finals = []
        stt = await self.session(url, finals)
        await stt.feed(b'\x00\x00' * 160)
        result = await stt.close()

        self.assertTrue(result.ok, result.reason)
        self.assertEqual([item[0] for item in finals], ['一', '二', '三'])

    async def test_stop_without_tail_final_succeeds(self):
        async def handler(ws):
            await self.recv_start(ws)
            async for raw in ws:
                if isinstance(raw, str) and json.loads(raw).get('type') == 'stop':
                    await ws.send(json.dumps({'type': 'stopped', 'finals': 0}))
                    return

        url = await self.serve(handler)
        finals = []
        stt = await self.session(url, finals)
        await stt.feed(b'\x00\x00' * 160)
        result = await stt.close()

        self.assertTrue(result.ok, result.reason)
        self.assertEqual(finals, [])

    async def test_disconnect_before_stopped_is_failure(self):
        async def handler(ws):
            await self.recv_start(ws)
            await ws.close()

        url = await self.serve(handler)
        stt = await self.session(url, [])
        await stt.feed(b'\x00\x00' * 160)
        await asyncio.sleep(0.05)
        result = await stt.close()

        self.assertFalse(result.ok)
        self.assertIn('closed', result.reason)

    async def test_stop_timeout_is_failure_and_bounded(self):
        async def handler(ws):
            await self.recv_start(ws)
            async for _ in ws:
                pass  # swallow stop, never acknowledge

        url = await self.serve(handler)
        stt = await self.session(url, [], stop_timeout=0.2)
        await stt.feed(b'\x00\x00' * 160)
        result = await asyncio.wait_for(stt.close(), timeout=2)

        self.assertFalse(result.ok)
        self.assertIn('stopped', result.reason)

    async def test_repeated_close_is_bounded_and_idempotent(self):
        async def handler(ws):
            await self.recv_start(ws)
            async for raw in ws:
                if isinstance(raw, str) and json.loads(raw).get('type') == 'stop':
                    await ws.send(json.dumps({'type': 'stopped', 'finals': 0}))
                    return

        url = await self.serve(handler)
        stt = await self.session(url, [])
        await stt.feed(b'\x00\x00' * 160)
        first = await stt.close()
        second = await asyncio.wait_for(stt.close(), timeout=1)

        self.assertTrue(first.ok)
        self.assertIs(first, second)

    async def test_close_without_connection_is_ok(self):
        stt = await self.session('ws://127.0.0.1:1', [])
        result = await stt.close()
        self.assertTrue(result.ok)
        self.assertEqual(result.reason, 'not connected')


if __name__ == '__main__':
    unittest.main()
