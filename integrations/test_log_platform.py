"""Log platform guards: one byte-identical jsonlog per service, wired into every CLI;
deploy scripts render a self-consistent OpenObserve + Vector setup."""
import os
import re
import shlex
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {'advisor': 'advisor', 'bot': 'bot', 'auth': 'auth', 'stt-server': 'stt_server',
            'llm-gateway': 'llm_gateway', 'admin-site': 'admin_site'}
SCRIPTS = ROOT / 'scripts'
RENDER_ENV = {'ROOT': '/srv/meeting', 'user': 'ops', 'group': 'ops', 'home': '/home/ops',
              'PUBLIC_HOST': 'meetingadvisor-admin.nioint.com'}


def heredoc(script, target):
    """Body of the unquoted ``cat >"$target" <<EOF`` block inside a deploy script."""
    text = (SCRIPTS / script).read_text()
    marker = f'cat >"${target}" <<EOF\n'
    start = text.index(marker) + len(marker)
    return text[start:text.index('\nEOF\n', start)]


def render(body):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / 'rendered'
        command = f'cat >{shlex.quote(str(out))} <<EOF\n{body}\nEOF\n'
        result = subprocess.run(['bash', '-uc', command], check=False, capture_output=True, text=True,
                                env=dict(os.environ, **RENDER_ENV), timeout=10)
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return out.read_text()


class JsonLogParityTests(unittest.TestCase):
    def test_services_share_one_kernel(self):
        for name, package in SERVICES.items():
            self.assertFalse((ROOT / name / 'src' / package / 'jsonlog.py').exists(),
                             f'{name} still ships a local jsonlog.py')
            config = tomllib.loads((ROOT / name / 'pyproject.toml').read_text())
            dependencies = config['project'].get('dependencies', [])
            self.assertTrue(any(dep.startswith('meeting-shared') for dep in dependencies),
                            f'{name} does not depend on meeting-shared')
        kernel = tomllib.loads((ROOT / 'shared' / 'pyproject.toml').read_text())
        self.assertEqual(kernel['project']['name'], 'meeting-shared')

    def test_every_service_wires_setup_logging(self):
        for name, package in SERVICES.items():
            main = (ROOT / name / 'src' / package / '__main__.py').read_text()
            normalized = main.replace('"', "'")
            self.assertIn('from meeting_shared.jsonlog import setup_logging', normalized, name)
            self.assertIn(f"setup_logging('{name}', version=__version__)", normalized, name)
            self.assertNotIn('basicConfig', main, name)


class LogPlatformScriptTests(unittest.TestCase):
    def test_systemd_unit_runs_the_launcher_as_the_deploy_user(self):
        unit = render(heredoc('logs-up.sh', 'unit'))
        self.assertNotIn('$', unit)
        self.assertIn('ExecStart=/bin/bash /srv/meeting/scripts/logs-run.sh %i\n', unit)
        self.assertIn('User=ops\n', unit)
        self.assertIn('WorkingDirectory=/srv/meeting\n', unit)
        self.assertIn('Restart=on-failure\n', unit)
        self.assertIn('UMask=0077\n', unit)

    def test_logrotate_truncates_in_place_and_keeps_two_weeks(self):
        rotate = render(heredoc('logs-up.sh', 'rotate'))
        self.assertNotIn('$', rotate)
        self.assertTrue(rotate.startswith('/srv/meeting/data/prod/logs/*.log {\n'))
        for directive in ('su ops ops', 'daily', 'rotate 14', 'copytruncate', 'compress',
                          'delaycompress', 'missingok'):
            self.assertIn(directive, rotate)

    def test_up_health_checks_follow_the_base_uri(self):
        up = (SCRIPTS / 'logs-up.sh').read_text()
        self.assertIn('start openobserve 5080 "${OPENOBSERVE_BASE_URI-/logs}/healthz"', up)
        self.assertIn('start vector 8686 /health', up)

    def test_nginx_exposes_openobserve_under_logs_with_websockets(self):
        nginx = render(heredoc('prod-up.sh', 'nginx_config'))
        self.assertIn('location = /logs { return 301 /logs/; }\n', nginx)
        self.assertIn('location /logs/ {\n        proxy_pass http://127.0.0.1:5080;\n', nginx)
        self.assertIn('proxy_set_header Upgrade $http_upgrade;\n', nginx)
        self.assertIn('proxy_set_header Connection "upgrade";\n', nginx)

    def test_vector_template_placeholders_are_all_rendered_by_the_launcher(self):
        template = (SCRIPTS / 'logs' / 'vector.toml').read_text()
        code = '\n'.join(line for line in template.splitlines() if not line.startswith('#'))
        config = tomllib.loads(template)
        self.assertEqual(config['sources']['app_logs']['include'], ['@LOGS_DIR@/*.log'])
        sink = config['sinks']['openobserve']
        self.assertEqual(sink['uri'], '@OPENOBSERVE_URL@/api/@OPENOBSERVE_ORG@/@OPENOBSERVE_STREAM@/_json')
        self.assertEqual(sink['healthcheck']['uri'], '@OPENOBSERVE_URL@/healthz')
        self.assertEqual((sink['framing']['method'], sink['framing']['character_delimited']['delimiter']),
                         ('character_delimited', ','))
        self.assertNotIn('payload_prefix', sink)
        run = (SCRIPTS / 'logs-run.sh').read_text()
        rendered = re.search(r'for name in (.*?); do', run, re.DOTALL).group(1).split()
        self.assertEqual(set(re.findall(r'@([A-Z_]+)@', code)) - set(rendered), set())
        for name in rendered:
            self.assertTrue(re.search(rf'\b{name}=', run) or '"${' + name + ':?}"' in run, name)
        self.assertIn('"${text//@${name}@/${!name}}"', run)
        self.assertIn('exec "$BIN/vector" --config "$VECTOR_DATA_DIR/vector.toml"', run)
        self.assertEqual(config['api']['address'], '@VECTOR_API_ADDR@')

    def test_launcher_overrides_let_the_platform_run_against_any_data_dir(self):
        run = (SCRIPTS / 'logs-run.sh').read_text()
        for override in ('LOG_PLATFORM_DATA_DIR', 'LOG_PLATFORM_ENV_FILE', 'LOG_PLATFORM_BIN_DIR',
                         'OPENOBSERVE_BASE_URI', 'OPENOBSERVE_RETENTION_DAYS'):
            self.assertIn(override, run)
        self.assertIn('export OPENOBSERVE_BASE_URI="${OPENOBSERVE_BASE_URI-/logs}"', run)
        self.assertIn('export OPENOBSERVE_URL="${OPENOBSERVE_URL:-http://127.0.0.1:5080${OPENOBSERVE_BASE_URI}}"', run)
        self.assertIn('export ZO_ROOT_USER_EMAIL="$OPENOBSERVE_ROOT_EMAIL"', run)
        self.assertIn('ZO_COMPACT_DATA_RETENTION_DAYS="${OPENOBSERVE_RETENTION_DAYS:-60}"', run)

    def test_credentials_and_commit_come_from_prod_env(self):
        example = (SCRIPTS / 'prod.env.example').read_text()
        for variable in ('OPENOBSERVE_ROOT_EMAIL', 'OPENOBSERVE_ROOT_PASSWORD'):
            self.assertIn(f"export {variable}='", example)
            self.assertIn('"${' + variable + ':?}"', (SCRIPTS / 'logs-run.sh').read_text())
        for script in ('prod-run.sh', 'local-up.sh'):
            self.assertIn('export DEPLOY_COMMIT="$(git -C "$ROOT" rev-parse --short HEAD',
                          (SCRIPTS / script).read_text())

    def test_down_stops_vector_before_openobserve(self):
        self.assertIn('for component in vector openobserve; do',
                      (SCRIPTS / 'logs-down.sh').read_text())


if __name__ == '__main__':
    unittest.main()
