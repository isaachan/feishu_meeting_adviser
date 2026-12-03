from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DeployScriptTests(unittest.TestCase):
    def render_nginx(self, name, **env):
        script = (ROOT / 'scripts' / name).read_text(encoding='utf-8')
        marker = 'cat >"$nginx_config" <<EOF'
        start = script.index(marker)
        end = script.index('\nEOF', start) + len('\nEOF')
        block = script[start:end]

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'nginx.conf'
            command = f'nginx_config={shlex.quote(str(target))}\n{block}'
            result = subprocess.run(
                ['bash', '-uc', command], check=False, capture_output=True, text=True,
                env=dict(os.environ, **env),
                timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            return target.read_text(encoding='utf-8')

    def test_admin_vhost_routes_root_and_keeps_oauth_callbacks_distinct(self):
        rendered = self.render_nginx('prod-up.sh', PUBLIC_HOST='meetingadvisor-admin.nioint.com')
        self.assertIn('server_name meetingadvisor-admin.nioint.com;', rendered)
        self.assertIn('location / {\n        proxy_pass http://127.0.0.1:8390;', rendered)
        self.assertIn('location = /oauth/callback { proxy_pass http://127.0.0.1:8381; }',
                      rendered)
        self.assertIn('location = /oauth/admin/callback { '
                      'proxy_pass http://127.0.0.1:8390/oauth/callback; }', rendered)
        self.assertNotIn('location /admin/', rendered)
        self.assertNotIn('/prompt-studio', rendered)

    def test_official_vhost_serves_static_files_and_strips_studio_prefix(self):
        rendered = self.render_nginx('official-site-up.sh', SITE_HOST='meetingadvisor.nioint.com',
                                     SITE_ROOT='/var/www/meetingadvisor', STUDIO_PORT='8765')
        self.assertIn('server_name meetingadvisor.nioint.com;', rendered)
        self.assertIn('root /var/www/meetingadvisor;', rendered)
        self.assertIn('try_files $uri $uri/ =404;', rendered)
        self.assertIn('location = /prompt-studio { return 301 /prompt-studio/; }', rendered)
        self.assertIn('location ^~ /prompt-studio/ {\n        proxy_pass http://127.0.0.1:8765/;',
                      rendered)
        self.assertIn('proxy_set_header Host $host;', rendered)
        self.assertIn('proxy_set_header X-Forwarded-Proto $scheme;', rendered)
        self.assertIn(
            'proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
            rendered)


if __name__ == '__main__':
    unittest.main()
