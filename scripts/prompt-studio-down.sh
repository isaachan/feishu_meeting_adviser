#!/usr/bin/env bash
set -euo pipefail
if ! command -v systemctl >/dev/null; then
  echo 'systemd is required' >&2
  exit 1
fi
if ! systemctl is-active --quiet prompt-studio.service; then
  echo 'prompt-studio.service is not running'
  exit 0
fi
sudo systemctl stop prompt-studio.service
if systemctl is-active --quiet prompt-studio.service; then
  echo 'prompt-studio.service is still active' >&2
  exit 1
fi
echo 'prompt-studio.service stopped'
