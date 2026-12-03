#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SITE_HOST=meetingadvisor.nioint.com
SITE_ROOT=/var/www/meetingadvisor
STUDIO_PORT="${PROMPT_STUDIO_PORT:-8765}"
SITE_CONFIG=/etc/nginx/sites-available/meetingadvisor-official

[[ "$(uname -s)" == Linux ]] || { echo 'Official site deployment requires Linux/systemd' >&2; exit 1; }
command -v nginx >/dev/null || { echo 'Install nginx first' >&2; exit 1; }
[[ "$STUDIO_PORT" =~ ^[1-9][0-9]{0,4}$ ]] && ((STUDIO_PORT <= 65535)) \
  || { echo 'PROMPT_STUDIO_PORT must be 1-65535' >&2; exit 1; }
git -C "$ROOT" diff --quiet && git -C "$ROOT" diff --cached --quiet \
  || { echo 'Commit source changes before deploying' >&2; exit 1; }

nginx_config="$(mktemp)"
trap 'rm -f "$nginx_config"' EXIT
cat >"$nginx_config" <<EOF
server {
    listen 80;
    server_name $SITE_HOST;
    root $SITE_ROOT;
    index index.html;

    location = /prompt-studio { return 301 /prompt-studio/; }
    location ^~ /prompt-studio/ {
        proxy_pass http://127.0.0.1:$STUDIO_PORT/;
        client_max_body_size 3m;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Host \$host;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    }
    location / {
        try_files \$uri \$uri/ =404;
    }
}
EOF

sudo install -d -m 755 "$SITE_ROOT"
sudo install -m 644 "$ROOT/official-site/"{index.html,site.js,favicon.svg} "$SITE_ROOT/"
sudo install -m 644 "$nginx_config" "$SITE_CONFIG"
sudo ln -sfn "$SITE_CONFIG" /etc/nginx/sites-enabled/meetingadvisor-official
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
printf 'Official site: http://%s/\nPrompt Studio: http://%s/prompt-studio/\n' "$SITE_HOST" "$SITE_HOST"
