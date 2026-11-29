"""Probe whether Feishu card-action callbacks reach a lark-oapi long connection.

Sends one interactive card with a callback button, then watches the WebSocket:

- instruments ``lark_oapi.ws.client`` so a raw ``card`` frame is logged even if
  the SDK drops it before dispatching;
- registers ``register_p2_card_action_trigger`` and logs the callback;
- prints a verdict distinguishing "not delivered", "delivered as CARD frame but
  dropped by the SDK", and "delivered and dispatched".

Only ``lark-oapi`` is required at runtime; the pure helpers stay importable
with the standard library so ``test_probe.py`` needs no third-party package.
"""
import argparse
import contextlib
import importlib.metadata
import inspect
import json
import os
import re
import sys
import threading
import time
import uuid


def build_card(nonce: str) -> dict:
    """A minimal interactive card with exactly one callback button."""
    return {
        'config': {'wide_screen_mode': True},
        'header': {
            'title': {'tag': 'plain_text', 'content': '会参谋卡片回调验证'},
            'template': 'blue',
        },
        'elements': [
            {
                'tag': 'div',
                'text': {
                    'tag': 'lark_md',
                    'content': ('点击下面的按钮。\n'
                                '终端出现 `card_action` 记录即表示长连接回调可用。'),
                },
            },
            {
                'tag': 'action',
                'actions': [{
                    'tag': 'button',
                    'text': {'tag': 'plain_text', 'content': '点我验证'},
                    'type': 'primary',
                    'value': {'probe': 'card-callback', 'nonce': nonce},
                }],
            },
            {
                'tag': 'note',
                'elements': [{'tag': 'plain_text',
                              'content': f'probe nonce: {nonce}'}],
            },
        ],
    }


def sanitize(value):
    """Mask credential-ish keys before printing a callback payload."""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if 'token' in lowered or 'secret' in lowered:
                cleaned[key] = '***'
            else:
                cleaned[key] = sanitize(item)
        return cleaned
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return value


def masked_payload(payload: bytes):
    try:
        return sanitize(json.loads(payload.decode('utf-8')))
    except (UnicodeDecodeError, ValueError):
        return {'raw_bytes': len(payload or b'')}


def verdict(*, card_frame: bool, callback: bool, nonce_match: bool) -> str:
    if callback and nonce_match:
        return ('OK：长连接已收到卡片回调，并派发到 '
                'register_p2_card_action_trigger。')
    if callback and not nonce_match:
        return ('收到卡片回调，但 nonce 与本次卡片不一致；'
                '可能是旧卡片/其他人点击，请只点本次发送的卡片重试。')
    if card_frame:
        return ('收到 card 帧但 handler 未被调用：命中 lark-oapi ws 客户端'
                '丢弃 CARD 帧的已知缺陷（issue #126 / PR #177）。'
                '需升级/打补丁，或改用 webhook 回调地址。')
    return ('未收到任何卡片回调帧：确认「回调配置 → 卡片回传交互」的订阅方式为'
            '长连接、应用已发布、bot 已停止（避免回调被另一条长连接收走），'
            '且点击的是本探针发送的卡片。')


def sdk_card_branch() -> str:
    """Report whether the installed SDK drops CARD frames (best effort)."""
    try:
        from lark_oapi.ws import client as ws_client
        source = inspect.getsource(ws_client.Client._handle_data_frame)
    except (ImportError, OSError, TypeError):
        return 'unknown'
    if re.search(r'MessageType\.CARD:\s*\n\s*return', source):
        return 'drop'
    if 'MessageType.CARD' in source:
        return 'dispatch'
    return 'unknown'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='验证飞书卡片按钮回调能否经 lark-oapi 长连接送达')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--open-id', help='接收测试卡片的用户 open_id（单聊）')
    target.add_argument('--chat-id', help='接收测试卡片的群 chat_id')
    parser.add_argument('--nonce', default=uuid.uuid4().hex[:8],
                        help='本次验证的随机标记，用于识别回调来源')
    parser.add_argument('--timeout', type=float, default=300,
                        help='等待点击回调的秒数（默认 300）')
    parser.add_argument('--dry-run', action='store_true',
                        help='只打印卡片 JSON，不发送、不连接')
    args = parser.parse_args(argv)

    card = build_card(args.nonce)
    if args.dry_run:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0

    app_id = os.environ.get('BOT_APP_ID')
    app_secret = os.environ.get('BOT_APP_SECRET')
    if not app_id or not app_secret:
        parser.error('请设置 BOT_APP_ID 和 BOT_APP_SECRET（或 source scripts/local.env）')

    try:
        import lark_oapi as lark
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )
    except ImportError:
        parser.error('缺少 lark-oapi；用 .venv-local/bin/python 运行，'
                     '或先 pip install lark-oapi')

    def emit(record: dict) -> None:
        print(json.dumps(record, ensure_ascii=False), flush=True)

    def note(text: str) -> None:
        print(text, file=sys.stderr, flush=True)

    try:
        version = importlib.metadata.version('lark-oapi')
    except importlib.metadata.PackageNotFoundError:
        version = 'unknown'
    emit({
        'phase': 'preflight',
        'python': sys.version.split()[0],
        'lark_oapi': version,
        'sdk_card_branch': sdk_card_branch(),
        'nonce': args.nonce,
        'target': 'open_id' if args.open_id else 'chat_id',
    })

    state = {
        'card_frame': False,
        'callback': False,
        'nonce_match': False,
        'done': threading.Event(),
    }

    def instrument() -> None:
        from lark_oapi.ws import client as ws_client
        original = ws_client.Client._handle_data_frame

        async def wrapper(self, frame):
            with contextlib.suppress(Exception):
                if frame.method == ws_client.FrameType.DATA.value:
                    kind = ws_client._get_by_key(frame.headers,
                                                 ws_client.HEADER_TYPE)
                    if kind == ws_client.MessageType.CARD.value:
                        state['card_frame'] = True
                        emit({'phase': 'ws_frame', 'type': 'card',
                              'payload': masked_payload(frame.payload)})
                    elif (kind == ws_client.MessageType.EVENT.value
                          and b'card.action.trigger' in (frame.payload or b'')):
                        emit({'phase': 'ws_frame', 'type': 'event',
                              'payload': masked_payload(frame.payload)})
            return await original(self, frame)

        ws_client.Client._handle_data_frame = wrapper

    def on_card(data):
        raw = json.loads(lark.JSON.marshal(data))
        event = raw.get('event') or {}
        action = event.get('action') or {}
        value = action.get('value') or {}
        operator = event.get('operator') or {}
        context = event.get('context') or {}
        matched = isinstance(value, dict) and value.get('nonce') == args.nonce
        state['callback'] = True
        state['nonce_match'] = matched
        emit({
            'phase': 'card_action',
            'nonce_match': matched,
            'operator_open_id': operator.get('open_id'),
            'action_tag': action.get('tag'),
            'action_value': sanitize(value),
            'open_message_id': context.get('open_message_id'),
            'event': sanitize(raw),
        })
        if matched:
            state['done'].set()
        return P2CardActionTriggerResponse({
            'toast': {'type': 'success', 'content': '回调已收到'},
        })

    instrument()
    handler = (lark.EventDispatcherHandler.builder('', '')
               .register_p2_card_action_trigger(on_card)
               .build())
    ws = lark.ws.Client(app_id, app_secret, event_handler=handler,
                        log_level=lark.LogLevel.INFO)
    ws_error = {}

    def run_ws():
        try:
            ws.start()
        except Exception as exc:  # noqa: BLE001 - SDK raises arbitrary failures
            ws_error['exc'] = repr(exc)
            state['done'].set()

    threading.Thread(target=run_ws, name='card-callback-ws',
                     daemon=True).start()
    for _ in range(200):
        if getattr(ws, '_conn', None) is not None or ws_error:
            break
        time.sleep(0.1)
    if ws_error:
        emit({'phase': 'ws_error', 'error': ws_error['exc']})
        return 1
    if getattr(ws, '_conn', None) is None:
        emit({'phase': 'ws_error', 'error': 'long connection not ready'})
        return 1
    emit({'phase': 'ws_connected'})
    time.sleep(1)

    client = (lark.Client.builder().app_id(app_id)
              .app_secret(app_secret).build())
    body = (lark.im.v1.CreateMessageRequestBody.builder()
            .receive_id(args.open_id or args.chat_id).msg_type('interactive')
            .content(json.dumps(card, ensure_ascii=False)).build())
    request = (lark.im.v1.CreateMessageRequest.builder()
               .receive_id_type('open_id' if args.open_id else 'chat_id')
               .request_body(body).build())
    response = client.im.v1.message.create(request)
    if not response.success():
        emit({'phase': 'send_error', 'code': response.code,
              'msg': response.msg})
        return 1
    emit({'phase': 'card_sent', 'message_id': response.data.message_id})
    note('卡片已发送。请在飞书里点击「点我验证」按钮…')

    if not state['done'].wait(args.timeout):
        emit({'phase': 'timeout'})

    text = verdict(card_frame=state['card_frame'],
                   callback=state['callback'],
                   nonce_match=state['nonce_match'])
    emit({'phase': 'verdict', 'ok': state['callback'] and state['nonce_match'],
          'text': text})
    note(text)
    return 0 if state['callback'] and state['nonce_match'] else 1


if __name__ == '__main__':
    sys.exit(main())
