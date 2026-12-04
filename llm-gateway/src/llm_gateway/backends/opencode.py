"""Owned loopback OpenCode server; only validated decisions leave the gateway.

Port of the adviser-side execution invariants (deny-all config, private XDG
stores, per-decision instance, guardian EOF kill) with gateway error codes.
Stage timings follow docs/plans/LLM_GATEWAY_PERFORMANCE_MEASUREMENT.md.
"""
import fnmatch
import json
import logging
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib import request

from .._private import FileLock, LockBusy, private_directory
from ..decisions import InvalidDecision, validate
from .base import BackendError
from .opencode_measure import OpenCodeMeasurements, _ResourceSampler
from .opencode_seed import OpenCodeSeeder
from .opencode_runtime import AGENT, OpenCodeRuntimeLoader
from .opencode_transport import OpenCodeTransport, _NoRedirect, _TransportDisconnected

LOG = logging.getLogger(__name__)

def _clean_runtime(root, *, strict=False):
    """Remove only owned abandoned runs. A live guardian protects its directory."""
    root = Path(root)
    if not root.exists():
        return
    private_directory(root)
    for path in root.glob('run-*'):
        if path.is_symlink() or not path.is_dir():
            raise BackendError('backend_unavailable')
        try:
            with FileLock(path / 'guard.lock'):
                shutil.rmtree(path)
        except FileNotFoundError:
            pass
        except LockBusy:
            if strict:
                raise BackendError('backend_unavailable') from None


class OpenCodeBackend:
    """One blocking decision per call with a fresh isolated opencode instance."""

    def __init__(self, *, executable: str, model: str, auth_path: Path | None,
                 runtime_base: Path | None, command: list | None = None,
                 skills_dir: Path | None = None, auth_url: str = 'http://127.0.0.1:8381',
                 noam_bin: str = 'noam', jira_url: str = '',
                 provider_config: Path | None = None,
                 nsdp_cache_db: Path | None = None,
                 prompt_dir: Path | None = None,
                 seed_dir: Path | None = None):
        self.executable = executable
        self.auth_path = Path(auth_path) if auth_path else None
        self.provider_config = (Path(provider_config) if provider_config else None)
        self.command = command
        self.skills_dir = Path(skills_dir) if skills_dir else Path(__file__).resolve().parents[1] / 'skills'
        self.auth_url = auth_url
        self.noam_bin = noam_bin
        self.nsdp_cache_db = Path(nsdp_cache_db) if nsdp_cache_db else None
        self.prompt_dir = Path(prompt_dir) if prompt_dir else None
        self.seed_dir = Path(seed_dir) if seed_dir else None
        self.seeder = OpenCodeSeeder(self.seed_dir)
        self.jira_url = jira_url
        self.owner_open_id = None
        self.workdir = Path(runtime_base or (Path(tempfile.gettempdir()) /
                                             'llm-gateway-runtime')) / 'opencode'
        self.provider, self.model_name = model.split('/', 1)
        self.runtime_loader = OpenCodeRuntimeLoader(
            auth_path=self.auth_path, provider_config=self.provider_config,
            provider=self.provider, model_name=self.model_name,
            skills_dir=self.skills_dir, auth_url=self.auth_url,
            noam_bin=self.noam_bin, nsdp_cache_db=self.nsdp_cache_db,
            prompt_dir=self.prompt_dir, jira_url=self.jira_url, seeder=self.seeder)
        self.opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())
        self.transport = OpenCodeTransport(self.opener, self._guard)
        self.process = self.reader = self.watcher = None
        self.runtime = self.origin = self.session_id = None
        self.password = None
        self.deadline = None
        self.stop_event: threading.Event | None = None
        self.watch_done = threading.Event()
        self.tools: dict = {}
        self.tool_events: set[str] = set()
        self.logged_tools: set[str] = set()
        self.measurements = OpenCodeMeasurements()
        self.stderr_log: Path | None = None
        self._stderr_file = None
        self.attempts = 0
        self.timing_request_id: str | None = None
        self._log_session_id: str | None = None
        self._sampler: _ResourceSampler | None = None

    # ---- measurement ----

    @property
    def stage_timings(self):
        return self.measurements.stage_timings

    @property
    def failed_stage(self):
        return self.measurements.failed_stage

    @property
    def tool_timings(self):
        return self.measurements.tool_timings

    @property
    def resource_stats(self):
        return self.measurements.resource_stats

    @property
    def diagnostics(self):
        return self.measurements.diagnostics

    def _stage(self, name: str):
        return self.measurements.stage(name, self.timing_request_id, self._log_session_id)

    def _reset_measurements(self):
        self.measurements.reset()
        self.stderr_log = None
        self._close_stderr()
        self._sampler = None

    def _observe_wait(self, messages, message_id, posted_at):
        self.measurements.observe_wait(
            messages, message_id, posted_at, self.session_id, self.tools)

    def _capture_stderr(self):
        self.measurements.capture_stderr(self.stderr_log, self.attempts)

    def _close_stderr(self):
        handle, self._stderr_file = self._stderr_file, None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _observe_tool_part(self, part):
        self.measurements.observe_tool_part(part)

    def _read_tool_timing_file(self):
        self.measurements.read_tool_timing_file(self.runtime)

    def _finalize_measurements(self):
        self.measurements.finalize()

    # ---- lifecycle ----

    def _guard(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise BackendError('cancelled')
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise BackendError('execution_timeout')
        if self.process is not None and self.process.poll() is not None:
            raise _TransportDisconnected()

    def _environment(self):
        return self.runtime_loader.environment(
            self.runtime, self.password, self.owner_open_id, self.deadline)

    # ---- external artifact seeding ----

    def _seed_runtime(self):
        self.seeder.seed(self.runtime)

    def _harvest_seed(self):
        self.seeder.harvest(self.runtime, self.timing_request_id)

    def _start(self):
        private_directory(self.workdir)
        _clean_runtime(self.workdir)
        self.runtime = Path(tempfile.mkdtemp(prefix='run-', dir=self.workdir))
        self.password = secrets.token_urlsafe(32)
        env = self._environment()
        command = self.command or [self.executable, 'serve', '--pure',
                                   '--hostname', '127.0.0.1', '--port', '0']
        guardian = [sys.executable, '-m', 'llm_gateway.backends.opencode_guard',
                    str(self.runtime), '--', *command]
        self.stderr_log = self.runtime / 'opencode.stderr.log'
        try:
            self._stderr_file = open(self.stderr_log, 'ab')
        except OSError:
            raise BackendError('backend_unavailable') from None
        try:
            self.process = subprocess.Popen(guardian, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE,
                                            stderr=self._stderr_file, cwd=str(self.runtime),
                                            env=env, bufsize=0, start_new_session=True)
        except OSError:
            self._close_stderr()
            raise BackendError('backend_unavailable') from None
        self._sampler = _ResourceSampler(self.process.pid)
        self._sampler.start()
        origins = queue.Queue(maxsize=1)
        stream = self.process.stdout
        if stream is None:
            raise BackendError('backend_unavailable')

        def drain():
            buffer = b''
            try:
                while chunk := stream.read(4096):
                    buffer = (buffer + chunk)[-16384:]
                    match = re.search(rb'http://127\.0\.0\.1:([0-9]{1,5})(?:\s|$)', buffer)
                    if match and 0 < int(match[1]) < 65536 and origins.empty():
                        origins.put_nowait('http://127.0.0.1:' + match[1].decode())
            except (OSError, ValueError, queue.Full):
                pass

        self.reader = threading.Thread(target=drain, name='opencode-output-drain', daemon=True)
        self.reader.start()
        self.watch_done.clear()
        process = self.process

        def watch():
            while not self.watch_done.wait(0.05):
                if ((self.stop_event is not None and self.stop_event.is_set())
                        or (self.deadline is not None
                            and time.monotonic() >= self.deadline)):
                    stdin = process.stdin
                    try:
                        if stdin is not None:
                            stdin.close()
                    except (OSError, ValueError):
                        pass
                    return

        self.watcher = threading.Thread(target=watch, name='opencode-deadline', daemon=True)
        self.watcher.start()
        while self.origin is None:
            self._guard()
            try:
                self.origin = origins.get(timeout=0.05)
            except queue.Empty:
                continue
        health = self._request('GET', '/global/health')
        if not isinstance(health, dict) or health.get('healthy') is not True:
            raise BackendError('backend_unavailable')

    def close(self):
        self.watch_done.set()
        if self.watcher:
            self.watcher.join(timeout=1)
            self.watcher = None
        if self._sampler is not None:
            self.resource_stats.update(self._sampler.finish() or {})
            self._sampler = None
        if self.failed_stage is not None:
            self._capture_stderr()
        process, self.process = self.process, None
        if process:
            if process.stdin:
                process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=2)
            if self.reader:
                self.reader.join(timeout=1)
            stdout = process.stdout
            if stdout:
                stdout.close()
        self._close_stderr()
        self._read_tool_timing_file()
        self._finalize_measurements()
        if self.runtime and self.runtime.exists():
            _clean_runtime(self.workdir)
        self.runtime = self.origin = self.session_id = self.reader = None

    # ---- transport ----

    def _request(self, method, path, payload=None):
        return self.transport.request(
            self.origin, self.password, self.deadline, method, path, payload)

    # ---- verification ----

    def _verify(self):
        with self._stage('verify_config'):
            config = self._request('GET', '/config')
            expected_permission = {'*': 'deny', 'skill': 'allow', 'meeting_nsdp_*': 'allow',
                                   'meeting_jira_*': 'allow'}
            if (not isinstance(config, dict) or config.get('permission') != expected_permission
                    or config.get('plugin') != [] or config.get('instructions') != []
                    or config.get('enabled_providers') != [self.provider]):
                raise BackendError('backend_unavailable')
        with self._stage('verify_agent'):
            agents = self._request('GET', '/agent')
            if not isinstance(agents, list):
                raise BackendError('backend_unavailable')
            agent = next((a for a in agents if isinstance(a, dict)
                          and a.get('name') == AGENT), {})
            rules = agent.get('permission')
            if not isinstance(rules, list) or not rules:
                raise BackendError('backend_unavailable')
            catch_all = next((i for i in range(len(rules) - 1, -1, -1) if rules[i] ==
                              {'permission': '*', 'pattern': '*', 'action': 'deny'}), None)
            allowed_permissions = {'external_directory', 'skill', 'meeting_nsdp_*',
                                   'meeting_jira_*'}
            if catch_all is None or any(rule.get('permission') not in allowed_permissions
                                        for rule in rules[catch_all + 1:]):
                raise BackendError('backend_unavailable')
        with self._stage('verify_mcp'):
            mcp = self._request('GET', '/mcp')
            if (not isinstance(mcp, dict) or set(mcp) != {'meeting_nsdp', 'meeting_jira'}
                    or any(mcp.get(name, {}).get('status') != 'connected'
                           for name in ('meeting_nsdp', 'meeting_jira'))):
                raise BackendError('backend_unavailable')
        with self._stage('verify_provider'):
            providers = self._request('GET', '/provider')
            if not isinstance(providers, dict) or not isinstance(providers.get('all'), list):
                raise BackendError('backend_unavailable')
            provider = next((p for p in providers['all']
                             if isinstance(p, dict) and p.get('id') == self.provider), {})
            if self.model_name not in provider.get('models', {}):
                raise BackendError('backend_unavailable')
            if self.provider not in providers.get('connected', []):
                raise BackendError('backend_unavailable')
        with self._stage('verify_tool'):
            tools = self._request('GET', '/experimental/tool/ids')
            if not isinstance(tools, list) or any(not isinstance(tool, str) for tool in tools):
                raise BackendError('backend_unavailable')
            for tool in tools:
                matching = [rule for rule in rules if isinstance(rule, dict)
                            and fnmatch.fnmatchcase(tool, rule.get('permission', ''))]
                expected = ('allow' if tool == 'skill'
                            or fnmatch.fnmatchcase(tool, 'meeting_nsdp_*')
                            or fnmatch.fnmatchcase(tool, 'meeting_jira_*') else 'deny')
                if not matching or matching[-1].get('action') != expected:
                    raise BackendError('backend_unavailable')
            self.tools = {tool: bool(tool == 'skill'
                          or fnmatch.fnmatchcase(tool, 'meeting_nsdp_*')
                          or fnmatch.fnmatchcase(tool, 'meeting_jira_*'))
                          for tool in tools}
            # OpenCode's tool/ids endpoint lists built-ins, not the connected MCP
            # tools. The MCP server exposes exactly this one configured tool.
            self.tools['meeting_nsdp_lookup_release'] = True
            for name in ('get_issue', 'search_issues', 'fields', 'projects'):
                self.tools['meeting_jira_' + name] = True

    # ---- one decision ----

    def _result(self, message, message_id):
        if not isinstance(message, dict):
            raise BackendError('output_invalid')
        info, parts = message.get('info'), message.get('parts')
        if not isinstance(info, dict) or not isinstance(parts, list):
            raise BackendError('output_invalid')
        if message_id is None or info.get('role') != 'assistant' \
                or info.get('parentID') != message_id:
            return None
        if (info.get('sessionID') != self.session_id
                or info.get('providerID') != self.provider
                or info.get('modelID') != self.model_name):
            raise BackendError('output_invalid')
        has_tool = False
        for part in parts:
            if not isinstance(part, dict):
                raise BackendError('output_invalid')
            if part.get('type') == 'tool':
                if not self.tools.get(part.get('tool'), False):
                    raise BackendError('output_invalid')
                self._observe_tool_part(part)
                state = part.get('state')
                if isinstance(state, dict) and state.get('status') in ('completed', 'error'):
                    call_id = part.get('callID') or part.get('id')
                    if isinstance(call_id, str) and call_id not in self.logged_tools:
                        self.logged_tools.add(call_id)
                        inputs = state.get('input')
                        name = inputs.get('name') if part['tool'] == 'skill' and isinstance(inputs, dict) else None
                        if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9-]{1,64}', name):
                            name = None
                        LOG.info('tool completed: tool=%s status=%s skill=%s',
                                 part['tool'], state['status'], name)
                if (part.get('tool') == 'meeting_nsdp_lookup_release'
                        and isinstance(state, dict) and state.get('status') == 'error'
                        and 'NSDP query failed: authorization_required' in str(state.get('error', ''))):
                    self.tool_events.add('nsdp_authorization_required')
                if (str(part.get('tool', '')).startswith('meeting_jira_')
                        and isinstance(state, dict) and state.get('status') == 'error'
                        and 'Jira query failed: authorization_required' in str(state.get('error', ''))):
                    self.tool_events.add('jira_authorization_required')
                has_tool = True
            elif part.get('type') in ('tool', 'patch', 'file', 'subtask', 'agent'):
                raise BackendError('output_invalid')
        if info.get('error'):
            raise BackendError('backend_unavailable')
        if not info.get('time', {}).get('completed'):
            return None
        if has_tool:
            return None
        if info.get('finish') in ('length', 'content-filter', 'error'):
            raise BackendError('output_invalid')
        text = ''.join(part['text'] for part in parts if part.get('type') == 'text'
                       and isinstance(part.get('text'), str))
        try:
            return validate(json.loads(text))
        except (ValueError, InvalidDecision):
            raise BackendError('output_invalid') from None

    def _decide_once(self, system, input_value) -> dict:
        try:
            with self._stage('process_start'):
                self._start()
            self._verify()
            permissions = [{'permission': '*', 'pattern': '*', 'action': 'deny'},
                           {'permission': 'skill', 'pattern': '*', 'action': 'allow'},
                           {'permission': 'meeting_nsdp_*', 'pattern': '*', 'action': 'allow'},
                           {'permission': 'meeting_jira_*', 'pattern': '*', 'action': 'allow'}]
            with self._stage('session_prepare'):
                session = self._request('POST', '/session', {
                    'title': 'Meeting decision',
                    'permission': permissions})
                self.session_id = session.get('id') if isinstance(session, dict) else None
                if (not isinstance(self.session_id, str)
                        or not re.fullmatch(r'ses[A-Za-z0-9_-]{1,160}', self.session_id)):
                    raise BackendError('backend_unavailable')
            message_id = None
            with self._stage('prompt_submit'):
                self._request('POST', f'/session/{self.session_id}/prompt_async', {
                    'agent': AGENT,
                    'model': {'providerID': self.provider, 'modelID': self.model_name},
                    'system': system, 'tools': self.tools,
                    'parts': [{'type': 'text',
                               'text': json.dumps(input_value, ensure_ascii=False)}]})
            posted_at = time.monotonic()
            decision = None
            with self._stage('decision_wait'):
                while decision is None:
                    messages = self._request('GET', f'/session/{self.session_id}/message')
                    if not isinstance(messages, list):
                        raise BackendError('output_invalid')
                    user_ids = {item['info'].get('id') for item in messages
                                if isinstance(item, dict) and isinstance(item.get('info'), dict)
                                and item['info'].get('role') == 'user'
                                and item['info'].get('sessionID') == self.session_id}
                    if (len(user_ids) > 1 or any(not isinstance(value, str)
                                                 or not value.startswith('msg')
                                                 for value in user_ids)):
                        raise BackendError('output_invalid')
                    if user_ids:
                        current_id = next(iter(user_ids))
                        if message_id is not None and current_id != message_id:
                            raise BackendError('output_invalid')
                        message_id = current_id
                        if 'prompt_visible_ms' not in self.stage_timings:
                            self.stage_timings['prompt_visible_ms'] = int(
                                (time.monotonic() - posted_at) * 1000)
                    self._observe_wait(messages, message_id, posted_at)
                    scan_started = time.monotonic()
                    decisions = [item for message in messages
                                 if (item := self._result(message, message_id)) is not None]
                    if len(decisions) > 1:
                        raise BackendError('output_invalid')
                    if decisions:
                        self.stage_timings['reply_validate_ms'] = int(
                            (time.monotonic() - scan_started) * 1000)
                        decision = decisions[0]
                        continue
                    assert self.stop_event is not None
                    deadline = self.deadline or time.monotonic()
                    self.stop_event.wait(min(0.2, max(0.0, deadline - time.monotonic())))
            if self._request('DELETE', f'/session/{self.session_id}') is not True:
                raise BackendError('backend_unavailable')
            self.session_id = None
            return decision
        except (TypeError, KeyError, AttributeError, ValueError):
            raise BackendError('output_invalid') from None

    def decide(self, system: str, input_value: dict, *, deadline_seconds: int,
               stop_event: threading.Event, metadata: dict) -> dict:
        self.stop_event = stop_event
        self.tool_events.clear()
        self.logged_tools.clear()
        owner = metadata.get('owner_open_id')
        if not isinstance(owner, str) or not re.fullmatch(r'ou_[A-Za-z0-9_-]{1,128}', owner):
            raise BackendError('backend_unavailable')
        self.owner_open_id = owner
        session_id = metadata.get('session_id')
        self._log_session_id = session_id if isinstance(session_id, str) else None
        context = metadata.get('_gateway_context')
        if context is not None:
            input_value = dict(input_value)
            input_value['reference_context'] = {'nsdp_catalog': context}
        self.deadline = time.monotonic() + deadline_seconds
        try:
            for attempt in range(2):
                self.attempts = attempt + 1
                self._reset_measurements()
                try:
                    decision = self._decide_once(system, input_value)
                    if decision is not None:
                        self._harvest_seed()
                    return decision
                except _TransportDisconnected:
                    if attempt or stop_event.is_set() or time.monotonic() >= self.deadline:
                        raise BackendError('backend_unavailable') from None
                finally:
                    self.close()
        finally:
            self.stop_event = None
            self.deadline = None
            self.owner_open_id = None
        raise BackendError('backend_unavailable')
