"""Log platform guards: one byte-identical jsonlog per service, wired into every CLI;
deploy scripts render a self-consistent OpenObserve + Vector setup."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {'advisor': 'advisor', 'bot': 'bot', 'auth': 'auth', 'stt-server': 'stt_server',
            'llm-gateway': 'llm_gateway', 'admin-site': 'admin_site'}
SCRIPTS = ROOT / 'scripts'
RENDER_ENV = {'ROOT': '/srv/meeting', 'user': 'ops', 'group': 'ops', 'home': '/home/ops',
              'PUBLIC_HOST': 'meeting-advisor.nioint.com'}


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
        result = subprocess.run(['bash', '-uc', command], capture_output=True, text=True,
                                env=dict(os.environ, **RENDER_ENV), timeout=10)
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return out.read_text()


class JsonLogParityTests(unittest.TestCase):
    def test_every_service_ships_the_same_jsonlog(self):
        sources = {name: (ROOT / name / 'src' / package / 'jsonlog.py').read_bytes()
                   for name, package in SERVICES.items()}
        self.assertEqual(len(set(sources.values())), 1, 'jsonlog.py copies drifted apart')

    def test_every_service_wires_setup_logging(self):
        for name, package in SERVICES.items():
            main = (ROOT / name / 'src' / package / '__main__.py').read_text()
            normalized = main.replace('"', "'")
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

    def test_nginx_exposes_openobserve_under_logs_with_websockets(self):
        nginx = render(heredoc('prod-up.sh', 'nginx_config'))
        self.assertIn('location = /logs { return 301 /logs/; }\n', nginx)
        self.assertIn('location /logs/ {\n        proxy_pass http://127.0.0.1:5080;\n', nginx)
        self.assertIn('proxy_set_header Upgrade $http_upgrade;\n', nginx)
        self.assertIn('proxy_set_header Connection "upgrade";\n', nginx)

    def test_vector_config_is_valid_and_only_uses_exported_variables(self):
        toml = (SCRIPTS / 'logs' / 'vector.toml').read_text()
        config = tomllib.loads(toml)
        self.assertEqual(config['sources']['app_logs']['include'], ['${LOGS_DIR}/*.log'])
        self.assertEqual(config['sinks']['openobserve']['uri'],
                         '${VECTOR_ENDPOINT}/api/${OPENOBSERVE_ORG}/${OPENOBSERVE_STREAM}/_json')
        run = (SCRIPTS / 'logs-run.sh').read_text()
        provided = set(re.findall(r'\$\{([A-Z_]+)', run)) | set(re.findall(r'\b([A-Z_]+)=', run))
        code = '\n'.join(line for line in toml.splitlines() if not line.startswith('#'))
        referenced = set(re.findall(r'\$\{([A-Z_]+)\}', code))
        self.assertEqual(referenced - provided, set())
        for variable in ('LOGS_DIR', 'VECTOR_DATA_DIR', 'VECTOR_ENDPOINT', 'OPENOBSERVE_STREAM'):
            self.assertRegex(run, rf'\b{variable}=')
        self.assertIn('source "$ROOT/scripts/prod.env"', run)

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
