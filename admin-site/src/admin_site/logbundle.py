"""Session log bundle: one zip with every service's logs for a meeting session.

Assembled from the OpenObserve stream (docs/plans/LOGGING.md): the events that belong
to the session (``session_id`` field, or the id inside the message text) split
per service, the session transcript and timings from the advisor admin face, and
the warning/error lines of the same time window that belong to no session
(``window_all`` takes every such line instead).
"""
import datetime
import io
import json
import re
import time
import zipfile

from .advisor_client import AdvisorApiError
from .openobserve import OpenObserveError

STREAM = 'app_logs'
SERVICES = ('advisor', 'stt-server', 'llm-gateway', 'bot', 'auth', 'admin-site')
EXTRA_FIELDS = ('session_id', 'source', 'request_id', 'job_id')
SESSION_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
MAX_EVENTS = 50_000
MAX_BYTES = 32 * 1024 * 1024
PAGE = 1000
LEAD_PAD_S = 600
TAIL_PAD_S = 3600


def sql_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


ORDER = 'ORDER BY _timestamp ASC, service ASC, message ASC'


def session_query(session_id, *, with_field=True):
    literal = sql_literal(session_id)
    if with_field:
        where = f'session_id = {literal} OR str_match(message, {literal})'
    else:
        where = f'str_match(message, {literal})'
    return f'SELECT * FROM {STREAM} WHERE {where} {ORDER}'


def context_query(session_id, *, window_all=False, with_field=True):
    literal = sql_literal(session_id)
    where = f'NOT str_match(message, {literal})'
    if with_field:
        where += f' AND (session_id IS NULL OR session_id != {literal})'
    if not window_all:
        where += " AND level IN ('warning', 'error')"
    return f'SELECT * FROM {STREAM} WHERE {where} {ORDER}'


def time_window(session, now):
    """Query range in microseconds: a lead before creation, an hour after the end."""
    start = float(session['started_at'])
    end = float(session['ended_at']) if session.get('ended_at') else float(now)
    return (int((start - LEAD_PAD_S) * 1e6), int((max(end, start) + TAIL_PAD_S) * 1e6))


def render_line(event):
    """One human-readable line in the pre-platform ``time LEVEL message`` shape."""
    stamp = datetime.datetime.fromtimestamp(event.get('_timestamp', 0) / 1e6)
    message = str(event.get('message') or '')
    extras = ' '.join(f'{key}={event[key]}' for key in EXTRA_FIELDS
                      if event.get(key) and str(event[key]) not in message)
    line = f'{stamp:%Y-%m-%d %H:%M:%S}.{stamp.microsecond // 1000:03d} ' \
           f'{str(event.get("level") or "-").upper():<8} {message}'
    if extras:
        line += ' ' + extras
    if event.get('exception'):
        line += '\n' + '\n'.join('    ' + part for part in str(event['exception']).splitlines())
    return line + '\n'


def _versions(events):
    seen = {}
    for event in events:
        tag = '@'.join(str(event[key]) for key in ('version', 'commit') if event.get(key))
        if tag:
            seen.setdefault(str(event.get('service') or 'unknown'), set()).add(tag)
    return {service: sorted(tags) for service, tags in sorted(seen.items())}


def _local(us):
    return datetime.datetime.fromtimestamp(us / 1e6).strftime('%Y-%m-%d %H:%M:%S')


class SessionLogBundles:
    def __init__(self, openobserve, advisor, *, clock=time.time,
                 max_events=MAX_EVENTS, max_bytes=MAX_BYTES, page_size=PAGE):
        self.openobserve = openobserve
        self.advisor = advisor
        self.clock = clock
        self.max_events = max_events
        self.max_bytes = max_bytes
        self.page_size = page_size

    def build(self, session_id, *, window_all=False):
        """Return ``(filename, zip_bytes)``; ``LookupError`` for an unknown session."""
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise LookupError(session_id)
        session = next((row for row in self.advisor.admin_sessions().get('sessions', [])
                        if row.get('session_id') == session_id), None)
        if session is None:
            raise LookupError(session_id)
        now = self.clock()
        start_us, end_us = time_window(session, now)
        events, truncated = self._drain(
            lambda with_field: session_query(session_id, with_field=with_field),
            start_us, end_us)
        context, context_truncated = self._drain(
            lambda with_field: context_query(session_id, window_all=window_all,
                                             with_field=with_field),
            start_us, end_us)
        extras, unavailable = {}, []
        for name, fetch in (('transcript', self.advisor.admin_session_transcript),
                            ('timings', self.advisor.admin_session_timings)):
            try:
                extras[name] = fetch(session_id)
            except AdvisorApiError:
                unavailable.append(name)
        counts = {service: 0 for service in SERVICES}
        grouped = {service: [] for service in SERVICES}
        other = []
        for event in events:
            service = event.get('service')
            if service in grouped:
                grouped[service].append(event)
                counts[service] += 1
            else:
                other.append(event)
        session_sql = session_query(session_id)
        context_sql = context_query(session_id, window_all=window_all)
        meta = {
            'session': {key: session.get(key) for key in (
                'session_id', 'meeting_no', 'title', 'phase', 'owner_name',
                'started_at', 'ended_at')},
            'generated_at': datetime.datetime.fromtimestamp(now).isoformat(timespec='seconds'),
            'time_window': {'start': _local(start_us), 'end': _local(end_us)},
            'queries': {'session': session_sql, 'context': context_sql},
            'context_scope': 'window_all' if window_all else 'warning_error',
            'counts': dict(counts, other=len(other), context=len(context)),
            'truncated': bool(truncated or context_truncated),
            'limits': {'max_events': self.max_events, 'max_bytes': self.max_bytes},
            'versions': _versions(events),
            'unavailable': unavailable,
        }
        readme = [
            '会参谋 · 会话日志包',
            f"会话 {session_id} · 会议 {session.get('meeting_no') or '—'} · "
            f"{session.get('title') or '无标题'} · 状态 {session.get('phase')}",
            f"时间窗 {meta['time_window']['start']} ~ {meta['time_window']['end']}（服务器本地时间）",
            '各服务行数：' + ', '.join(f'{service} {counts[service]}' for service in SERVICES)
            + f", 其他 {len(other)}, 上下文 {len(context)}",
            f"上下文范围：时间窗内不带会话 id 的{'全部' if window_all else ' warning/error'}日志",
            '截断：' + ('是（超过 {} 条或 {} MB 上限）'.format(self.max_events, self.max_bytes // 1048576)
                        if meta['truncated'] else '否'),
            '文件：*.log 人类可读（时间 级别 消息，traceback 缩进续行）；all.jsonl 原始事件；'
            'context-window.log 上下文日志；transcript.json / timings.json 来自 advisor 运维 API'
            + ('（缺失：' + ', '.join(unavailable) + '）' if unavailable else '') + '；meta.json 元信息',
            '会话查询：' + session_sql,
            '上下文查询：' + context_sql,
            '',
        ]
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('README.txt', '\n'.join(readme))
            archive.writestr('meta.json', json.dumps(meta, ensure_ascii=False, indent=2))
            for name, payload in extras.items():
                archive.writestr(f'{name}.json', json.dumps(payload, ensure_ascii=False, indent=2))
            for service, items in grouped.items():
                if items:
                    archive.writestr(f'{service}.log', ''.join(map(render_line, items)))
            if other:
                archive.writestr('other.log', ''.join(map(render_line, other)))
            archive.writestr('all.jsonl', ''.join(
                json.dumps(event, ensure_ascii=False, sort_keys=True) + '\n' for event in events))
            if context:
                archive.writestr('context-window.log', ''.join(map(render_line, context)))
        stamp = datetime.datetime.fromtimestamp(now)
        return f'session-{session_id}-logs-{stamp:%Y%m%d-%H%M%S}.zip', buffer.getvalue()

    def _drain(self, make_sql, start_us, end_us):
        """Page through one query until a short page; returns ``(events, truncated)``.

        A page shorter than ``page_size`` is the end of the result set; hitting
        a cap leaves truncation unknown, so it is reported conservatively.
        """
        events, size, offset = [], 0, 0
        while True:
            try:
                page = min(self.page_size, self.max_events - offset)
                hits, _ = self.openobserve.search(make_sql(True), start_us, end_us,
                                                  size=page, offset=offset)
            except OpenObserveError as exc:
                if exc.code != 20004 or offset:
                    raise
                hits, _ = self.openobserve.search(make_sql(False), start_us, end_us,
                                                  size=page, offset=offset)
            events.extend(hits)
            offset += len(hits)
            size += sum(len(str(hit.get('message') or '')) + 256 for hit in hits)
            if (len(hits) < self.page_size or offset >= self.max_events
                    or size >= self.max_bytes):
                break
        truncated = offset >= self.max_events or size >= self.max_bytes
        return events, truncated
