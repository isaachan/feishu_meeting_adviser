from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DeployScriptTests(unittest.TestCase):
    def test_nginx_config_keeps_nginx_variables_literal(self):
        script = (ROOT / 'scripts' / 'prod-up.sh').read_text(encoding='utf-8')
        marker = 'cat >"$nginx_config" <<EOF'
        start = script.index(marker)
        end = script.index('\nEOF', start) + len('\nEOF')
        block = script[start:end]

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'nginx.conf'
            command = f'nginx_config={shlex.quote(str(target))}\n{block}'
            result = subprocess.run(
                ['bash', '-uc', command], capture_output=True, text=True,
                env=dict(os.environ, PUBLIC_HOST='meeting-advisor.nioint.com'),
                timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            rendered = target.read_text(encoding='utf-8')

        self.assertIn('server_name meeting-advisor.nioint.com;', rendered)
        self.assertIn('proxy_set_header Host $host;', rendered)
        self.assertIn('proxy_set_header X-Forwarded-Proto $scheme;', rendered)
        self.assertIn(
            'proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
            rendered)


if __name__ == '__main__':
    unittest.main()
