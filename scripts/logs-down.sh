#!/usr/bin/env bash
# Stop the log platform (OpenObserve + Vector); data and log files are kept.
set -euo pipefail
for component in vector openobserve; do
  sudo systemctl disable --now "meeting-logs@$component.service"
done
echo 'Log platform stopped'
