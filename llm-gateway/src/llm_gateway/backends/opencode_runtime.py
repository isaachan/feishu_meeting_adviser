"""Construct a private, deny-all OpenCode runtime environment."""
import json
import os
from pathlib import Path
import sys

from .._private import private_directory
from ..prompts import load_agent_prompt
from .base import BackendError
from .opencode_seed import OpenCodeSeeder

AGENT = 'meeting-decision'


class OpenCodeRuntimeLoader:
    def __init__(self, *, auth_path: Path | None, provider_config: Path | None,
                 provider: str, model_name: str, skills_dir: Path,
                 auth_url: str, noam_bin: str, nsdp_cache_db: Path | None,
                 prompt_dir: Path | None, jira_url: str, seeder: OpenCodeSeeder):
        self.auth_path = auth_path
        self.provider_config = provider_config
        self.provider = provider
        self.model_name = model_name
        self.skills_dir = skills_dir
        self.auth_url = auth_url
        self.noam_bin = noam_bin
        self.nsdp_cache_db = nsdp_cache_db
        self.prompt_dir = prompt_dir
        self.jira_url = jira_url
        self.seeder = seeder

    def environment(self, runtime: Path | None, password: str | None,
                    owner_open_id: str | None, deadline: float | None):
        env = os.environ.copy()
        # Organizer credentials are acquired only by the scoped query tool.
        env.pop('NSDP_TOKEN', None)
        env.pop('JIRA_TOKEN', None)
        if password is None:
            raise BackendError('backend_unavailable')
        base = env.get('XDG_DATA_HOME') or str(Path.home() / '.local/share')
        auth_path = self.auth_path or Path(base) / 'opencode' / 'auth.json'
        try:
            if auth_path.is_symlink() or not auth_path.is_file() \
                    or auth_path.stat().st_size > 1_000_000:
                raise ValueError()
            auth = json.loads(auth_path.read_text())
        except (OSError, ValueError):
            raise BackendError('backend_unavailable') from None
        credential = auth.get(self.provider) if isinstance(auth, dict) else None
        selected = {}
        if credential is not None:
            if (not isinstance(credential, dict) or credential.get('type') != 'api'
                    or not isinstance(credential.get('key'), str) or not credential['key']):
                raise BackendError('backend_unavailable')
            selected[self.provider] = {'type': 'api', 'key': credential['key']}
        for name in tuple(env):
            if name.startswith('OPENCODE_'):
                del env[name]
        for category in ('CONFIG', 'DATA', 'CACHE', 'STATE'):
            if runtime is None:
                raise BackendError('backend_unavailable')
            path = runtime / category.lower()
            private_directory(path)
            env['XDG_' + category + '_HOME'] = str(path)
        self.seeder.seed(runtime)
        env['OPENCODE_AUTH_CONTENT'] = json.dumps(selected)
        env['OPENCODE_SERVER_PASSWORD'] = password
        env['OPENCODE_SERVER_USERNAME'] = 'meeting-adviser'
        for flag in ('DISABLE_AUTOUPDATE', 'DISABLE_CLAUDE_CODE', 'DISABLE_EXTERNAL_SKILLS',
                     'DISABLE_DEFAULT_PLUGINS', 'DISABLE_PROJECT_CONFIG', 'DISABLE_LSP_DOWNLOAD',
                     'DISABLE_SHARE'):
            env['OPENCODE_' + flag] = 'true'
        if not owner_open_id:
            raise BackendError('backend_unavailable')
        timing_file = str(runtime / 'tool-timings.jsonl')
        nsdp_command = [sys.executable, '-m', 'llm_gateway.nsdp_tool_server',
                        '--owner', owner_open_id, '--auth-url', self.auth_url,
                        '--noam-bin', self.noam_bin, '--timing-file', timing_file]
        if self.nsdp_cache_db is not None:
            nsdp_command.extend(['--cache-db', str(self.nsdp_cache_db)])
        if deadline is not None:
            nsdp_command.extend(['--deadline-monotonic', str(deadline)])
        permission = {'*': 'deny', 'skill': 'allow', 'meeting_nsdp_*': 'allow',
                      'meeting_jira_*': 'allow'}
        mcp = {'meeting_nsdp': {'type': 'local', 'enabled': True,
               'command': nsdp_command},
               'meeting_jira': {'type': 'local', 'enabled': True,
                'command': [sys.executable, '-m', 'llm_gateway.jira_tool_server',
                            '--owner', owner_open_id, '--auth-url', self.auth_url,
                            '--noam-bin', self.noam_bin, '--jira-url', self.jira_url,
                            '--timing-file', timing_file]}}
        try:
            agent_prompt = load_agent_prompt(self.prompt_dir)
        except (OSError, UnicodeError):
            raise BackendError('backend_unavailable') from None
        config = {
            'model': f'{self.provider}/{self.model_name}',
            'enabled_providers': [self.provider],
            'permission': permission, 'share': 'disabled', 'autoupdate': False,
            'snapshot': False, 'compaction': {'auto': False}, 'plugin': [], 'mcp': mcp,
            'instructions': [], 'skills': {'paths': [str(self.skills_dir)]},
            'agent': {AGENT: {'mode': 'primary', 'description': 'Meeting decisions only',
                              'permission': permission, 'steps': 12,
                              'prompt': agent_prompt}}}
        if self.provider_config is not None:
            # Custom providers (not in opencode's catalog) must be declared here;
            # the per-run XDG store never sees the operator's global config.
            try:
                if self.provider_config.is_symlink() \
                        or self.provider_config.stat().st_size > 100_000:
                    raise ValueError()
                providers = json.loads(self.provider_config.read_text())
            except (OSError, ValueError):
                raise BackendError('backend_unavailable') from None
            if (not isinstance(providers, dict)
                    or not isinstance(providers.get(self.provider), dict)
                    or any(not isinstance(name, str) or not isinstance(spec, dict)
                           for name, spec in providers.items())):
                raise BackendError('backend_unavailable')
            config['provider'] = providers
        env['OPENCODE_CONFIG_CONTENT'] = json.dumps(config)
        return env

