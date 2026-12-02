"""Bounded OpenCode stage, tool and process resource measurements."""
import json
import logging
from contextlib import contextmanager
from pathlib import Path
import subprocess
import threading
import time

LOG = logging.getLogger(__name__)


def _parse_cputime(text: str) -> float:
    days = 0
    if '-' in text:
        days_text, text = text.split('-', 1)
        days = int(days_text)
    parts = text.split(':')
    if len(parts) == 2:
        hours, minutes, seconds = 0, parts[0], parts[1]
    elif len(parts) == 3:
        hours, minutes, seconds = parts
    else:
        raise ValueError(text)
    return days * 86400 + int(hours) * 3600 + int(minutes) * 60 + float(seconds)


class _ResourceSampler:
    """Best-effort ps polling of the guardian process group (RSS/CPU/count)."""

    INTERVAL_S = 0.25

    def __init__(self, pgid: int):
        self.pgid = pgid
        self.stop_event = threading.Event()
        self.peak_rss_kb = 0
        self.max_processes = 0
        self.cpu_seconds: float | None = None
        self.failed = False
        self.thread = threading.Thread(target=self._run, name='opencode-rss-sample',
                                       daemon=True)

    def _run(self):
        while not self.stop_event.wait(self.INTERVAL_S):
            try:
                result = subprocess.run(['ps', '-eo', 'pgid=,rss=,time='],
                                        capture_output=True, text=True, timeout=2)
                if result.returncode != 0:
                    raise OSError('ps failed')
            except (OSError, ValueError, subprocess.SubprocessError):
                self.failed = True
                return
            rss_sum = count = 0
            cpu = 0.0
            for line in result.stdout.splitlines():
                fields = line.split()
                if len(fields) < 3:
                    continue
                try:
                    if int(fields[0]) != self.pgid:
                        continue
                    rss_sum += int(fields[1])
                    cpu += _parse_cputime(fields[2])
                except ValueError:
                    continue
                count += 1
            if count:
                self.peak_rss_kb = max(self.peak_rss_kb, rss_sum)
                self.max_processes = max(self.max_processes, count)
                self.cpu_seconds = cpu

    def start(self):
        self.thread.start()

    def finish(self) -> dict:
        self.stop_event.set()
        self.thread.join(timeout=2)
        if self.failed or not self.max_processes:
            return {}
        stats: dict[str, int | float] = {'peak_rss_kb': self.peak_rss_kb,
                                         'process_count': self.max_processes,
                                         'rss_sample_interval_ms': int(self.INTERVAL_S * 1000)}
        if self.cpu_seconds is not None:
            stats['cpu_seconds'] = round(self.cpu_seconds, 3)
        return stats


class OpenCodeMeasurements:
    def __init__(self):
        self.reset()

    @contextmanager
    def stage(self, name: str, request_id: str | None,
              log_session_id: str | None):
        """Record one sequential stage; partial duration kept on failure."""
        start = time.monotonic()
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            self.failed_stage = name
            raise
        finally:
            self.stage_timings[name + '_ms'] = int((time.monotonic() - start) * 1000)
            event = {'event': 'stage', 'stage': name,
                     'ms': self.stage_timings[name + '_ms']}
            if request_id is not None:
                event['request_id'] = request_id
            if log_session_id is not None:
                event['session_id'] = log_session_id
            if failed:
                event['failed'] = True
            LOG.info('timing_event: %s', json.dumps(event, ensure_ascii=False))

    def reset(self):
        self.stage_timings = {}
        self.failed_stage = None
        self.tool_timings = []
        self.resource_stats = {}
        self.diagnostics = {}
        self._tool_obs = {}
        self._trace_seen = set()
        self._trace_running = {}

    def observe_wait(self, messages, message_id, posted_at, session_id, tools):
        """Keep a bounded, content-free timeline of OpenCode message progress."""
        elapsed_ms = int((time.monotonic() - posted_at) * 1000)
        trace = self.diagnostics.setdefault('opencode_trace', {
            'source': 'message_poll', 'poll_interval_ms': 200, 'events': []})
        trace['observed_ms'] = elapsed_ms

        def add_event(key, kind, message_index, tool=None):
            if key in self._trace_seen:
                return
            self._trace_seen.add(key)
            trace['last_progress_ms'] = elapsed_ms
            if len(trace['events']) >= 128:
                trace['dropped_events'] = trace.get('dropped_events', 0) + 1
                return
            event = {'t_ms': elapsed_ms, 'kind': kind, 'message': message_index}
            if tool is not None:
                event['tool'] = tool
            trace['events'].append(event)

        assistants = [message for message in messages
                      if isinstance(message, dict) and isinstance(message.get('info'), dict)
                      and message['info'].get('role') == 'assistant'
                      and message_id is not None
                      and message['info'].get('parentID') == message_id
                      and message['info'].get('sessionID') == session_id]
        for index, message in enumerate(assistants, start=1):
            info = message['info']
            assistant_id = info.get('id')
            if not isinstance(assistant_id, str):
                continue
            add_event((assistant_id, 'assistant'), 'assistant_seen', index)
            for part_index, part in enumerate(message.get('parts') or []):
                if not isinstance(part, dict):
                    continue
                part_id = part.get('id')
                part_key = (assistant_id, part_id if isinstance(part_id, str) else part_index)
                kind = part.get('type')
                if kind in ('reasoning', 'text'):
                    add_event((part_key, kind), kind + '_seen', index)
                elif kind == 'tool':
                    name = part.get('tool')
                    tool = name if isinstance(name, str) and tools.get(name) else 'other'
                    state = part.get('state')
                    status = state.get('status') if isinstance(state, dict) else None
                    if status in ('pending', 'running', 'completed', 'error'):
                        add_event((part_key, status), 'tool_' + status, index, tool)
                        if status == 'running':
                            self._trace_running.setdefault(part_key, (tool, elapsed_ms))
                        elif status in ('completed', 'error'):
                            self._trace_running.pop(part_key, None)
            if isinstance(info.get('time'), dict) and info['time'].get('completed'):
                add_event((assistant_id, 'completed'), 'assistant_completed', index)
        trace['active_tools'] = [
            {'tool': tool, 'running_ms': max(0, elapsed_ms - started)}
            for tool, started in list(self._trace_running.values())[:16]]

        # Preserve the final observed message shape for failure diagnosis.
        if not assistants:
            self.diagnostics['wait_observation'] = {
                'assistant_messages': 0, 'user_message_seen': message_id is not None}
            return
        info = assistants[-1]['info']
        parts = assistants[-1].get('parts')
        observed = []
        for part in parts if isinstance(parts, list) else []:
            if not isinstance(part, dict):
                continue
            state = part.get('state')
            observed.append({'type': part.get('type'), 'tool': part.get('tool'),
                             'status': state.get('status') if isinstance(state, dict)
                             else None})
        completed = info.get('time')
        self.diagnostics['wait_observation'] = {
            'assistant_messages': len(assistants),
            'user_message_seen': message_id is not None,
            'completed': bool(completed.get('completed'))
            if isinstance(completed, dict) else False,
            'finish': info.get('finish'),
            'error': bool(info.get('error')),
            'parts': observed[:16]}

    def capture_stderr(self, stderr_log: Path | None, attempts: int):
        """Keep the child's stderr tail when a stage fails; the runtime is cleaned."""
        if stderr_log is None:
            return
        try:
            data = stderr_log.read_bytes()
        except OSError:
            return
        if not data:
            return
        text = data[-16384:].decode('utf-8', 'replace')
        self.diagnostics['stderr_bytes'] = len(data)
        self.diagnostics['stderr_tail'] = text[-2000:]
        LOG.warning('opencode stderr at failure: stage=%s attempt=%s bytes=%s\n%s',
                    self.failed_stage, attempts, len(data), text[-8000:].rstrip())

    def observe_tool_part(self, part):
        """Poll-observed skill bounds; precision is the 0.2s message poll."""
        if part.get('tool') != 'skill':
            return
        call_id = part.get('callID') or part.get('id')
        state = part.get('state')
        if not isinstance(call_id, str) or not isinstance(state, dict):
            return
        now = time.monotonic()
        entry = self._tool_obs.setdefault(call_id, {'started': now, 'ended': None,
                                                    'error': False})
        if entry['ended'] is None and state.get('status') in ('completed', 'error'):
            entry['ended'] = now
            entry['error'] = state.get('status') == 'error'

    def read_tool_timing_file(self, runtime: Path | None):
        if runtime is None:
            return
        try:
            lines = (runtime / 'tool-timings.jsonl').read_text().splitlines()
        except OSError:
            return
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if (isinstance(item, dict) and item.get('event') == 'nsdp_stage'
                    and isinstance(item.get('at_ns'), int)
                    and isinstance(item.get('stage'), str)):
                stages = self.diagnostics.setdefault('nsdp_stages', [])
                if len(stages) < 128:
                    stages.append({key: item[key] for key in
                                   ('call_id', 'stage', 'at_ns', 'status', 'ms')
                                   if key in item})
                continue
            if (isinstance(item, dict) and isinstance(item.get('tool'), str)
                    and isinstance(item.get('ms'), int)
                    and item.get('status') in ('ok', 'error')
                    and len(self.tool_timings) < 128):
                timing = {'tool': item['tool'], 'status': item['status'],
                          'ms': item['ms'], 'source': 'mcp'}
                for key in ('cache_hit', 'cache_age_ms', 'cache_wait_ms',
                            'auth_ms', 'noam_ms'):
                    value = item.get(key)
                    if (isinstance(value, bool) if key == 'cache_hit'
                            else isinstance(value, int) and not isinstance(value, bool)):
                        timing[key] = value
                self.tool_timings.append(timing)

    def finalize(self):
        for entry in self._tool_obs.values():
            if entry['ended'] is None or len(self.tool_timings) >= 128:
                continue
            self.tool_timings.append({'tool': 'skill',
                                      'status': 'error' if entry['error'] else 'ok',
                                      'ms': int((entry['ended'] - entry['started']) * 1000),
                                      'source': 'poll'})

