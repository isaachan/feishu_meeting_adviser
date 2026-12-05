#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SITE_HOST=meetingadvisor.nioint.com
SITE_ROOT=/var/www/meetingadvisor
STUDIO_PORT="${PROMPT_STUDIO_PORT:-8765}"
SITE_CONFIG=/etc/nginx/sites-available/meetingadvisor-official
STATS_USER=www-data
STATS_DIR="$SITE_ROOT/stats"
STATS_URL="${PUBLIC_STATS_URL:-http://meetingadvisor-admin.nioint.com/public-stats}"
STATS_LIB=/usr/local/lib/meetingadvisor
STATS_SCRIPT="$STATS_LIB/fetch_public_stats.py"
STATS_SERVICE=/etc/systemd/system/meetingadvisor-public-stats.service
STATS_TIMER=/etc/systemd/system/meetingadvisor-public-stats.timer
DOWNLOAD_API_URL="${DOWNLOAD_API_URL:-https://api.github.com/repos/isaachan/meetingadvisor-client/releases?per_page=100}"
DOWNLOAD_SCRIPT="$STATS_LIB/fetch_download_stats.py"
DOWNLOAD_SERVICE=/etc/systemd/system/meetingadvisor-download-stats.service
DOWNLOAD_TIMER=/etc/systemd/system/meetingadvisor-download-stats.timer

[[ "$(uname -s)" == Linux ]] || { echo 'Official site deployment requires Linux/systemd' >&2; exit 1; }
command -v nginx >/dev/null || { echo 'Install nginx first' >&2; exit 1; }
command -v python3 >/dev/null || { echo 'Install python3 first' >&2; exit 1; }
id -u "$STATS_USER" >/dev/null 2>&1 || { echo "User $STATS_USER not found" >&2; exit 1; }
[[ "$STUDIO_PORT" =~ ^[1-9][0-9]{0,4}$ ]] && ((STUDIO_PORT <= 65535)) \
  || { echo 'PROMPT_STUDIO_PORT must be 1-65535' >&2; exit 1; }
[[ "$STATS_URL" == http://* ]] || { echo 'PUBLIC_STATS_URL must be an http:// URL' >&2; exit 1; }
[[ "$DOWNLOAD_API_URL" == https://* ]] || { echo 'DOWNLOAD_API_URL must be an https:// URL' >&2; exit 1; }
git -C "$ROOT" diff --quiet && git -C "$ROOT" diff --cached --quiet \
  || { echo 'Commit source changes before deploying' >&2; exit 1; }
PYTHON3="$(command -v python3)"

nginx_config="$(mktemp)"
stats_service="$(mktemp)"
stats_timer="$(mktemp)"
download_service="$(mktemp)"
download_timer="$(mktemp)"
trap 'rm -f "$nginx_config" "$stats_service" "$stats_timer" "$download_service" "$download_timer"' EXIT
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
    location = /stats/stats.json {
        add_header Cache-Control "no-cache";
    }
    location = /stats/downloads.json {
        add_header Cache-Control "no-cache";
    }
    location / {
        try_files \$uri \$uri/ =404;
    }
}
EOF

cat >"$stats_service" <<EOF
[Unit]
Description=Fetch meeting advisor public stats
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$STATS_USER
Group=$STATS_USER
UMask=0022
ExecStart=$PYTHON3 $STATS_SCRIPT --url $STATS_URL --output $STATS_DIR/stats.json
TimeoutStartSec=20
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=$STATS_DIR
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
EOF

cat >"$stats_timer" <<EOF
[Unit]
Description=Fetch meeting advisor public stats every 30 minutes

[Timer]
OnCalendar=*:0/30
Persistent=true
AccuracySec=1min
Unit=meetingadvisor-public-stats.service

[Install]
WantedBy=timers.target
EOF

cat >"$download_service" <<EOF
[Unit]
Description=Fetch meeting advisor desktop download stats and latest release
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$STATS_USER
Group=$STATS_USER
UMask=0022
LoadCredential=github-token:/etc/meetingadvisor/github-token
EnvironmentFile=-/etc/meetingadvisor/download-stats.env
ExecStart=$PYTHON3 $DOWNLOAD_SCRIPT --api-url $DOWNLOAD_API_URL --output $STATS_DIR/downloads.json
TimeoutStartSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=$STATS_DIR
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
EOF

cat >"$download_timer" <<EOF
[Unit]
Description=Fetch meeting advisor desktop download stats every 5 minutes

[Timer]
OnCalendar=*:0/5
Persistent=true
AccuracySec=1min
Unit=meetingadvisor-download-stats.service

[Install]
WantedBy=timers.target
EOF

sudo install -d -m 755 "$SITE_ROOT"
sudo install -d -m 755 /etc/meetingadvisor
sudo install -d -o "$STATS_USER" -g "$STATS_USER" -m 755 "$STATS_DIR"
sudo chown "$STATS_USER:$STATS_USER" "$STATS_DIR"
sudo install -d -m 755 "$STATS_LIB"
sudo install -m 755 "$ROOT/scripts/fetch_public_stats.py" "$STATS_SCRIPT"
sudo install -m 755 "$ROOT/scripts/fetch_download_stats.py" "$DOWNLOAD_SCRIPT"
sudo install -m 644 "$ROOT/official-site/"{index.html,site.js,favicon.svg} "$SITE_ROOT/"
sudo install -m 644 "$nginx_config" "$SITE_CONFIG"
sudo install -m 644 "$stats_service" "$STATS_SERVICE"
sudo install -m 644 "$stats_timer" "$STATS_TIMER"
sudo install -m 644 "$download_service" "$DOWNLOAD_SERVICE"
sudo install -m 644 "$download_timer" "$DOWNLOAD_TIMER"
sudo ln -sfn "$SITE_CONFIG" /etc/nginx/sites-enabled/meetingadvisor-official
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
sudo systemctl daemon-reload
sudo systemctl enable --now meetingadvisor-public-stats.timer
sudo systemctl enable --now meetingadvisor-download-stats.timer
if ! sudo systemctl start meetingadvisor-public-stats.service; then
  echo 'Warning: initial public stats fetch failed; check journalctl -u meetingadvisor-public-stats.service' >&2
fi
if ! sudo systemctl start meetingadvisor-download-stats.service; then
  echo 'Warning: initial download stats fetch failed; check journalctl -u meetingadvisor-download-stats.service' >&2
fi
printf 'Official site: http://%s/\nPrompt Studio: http://%s/prompt-studio/\nPublic stats: http://%s/stats/stats.json\nDownload stats: http://%s/stats/downloads.json\nDownloads: http://%s/#download\n' \
  "$SITE_HOST" "$SITE_HOST" "$SITE_HOST" "$SITE_HOST" "$SITE_HOST"
