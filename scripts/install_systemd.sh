#!/usr/bin/env bash
# Installs (or removes) the job-radar services on a Linux machine with systemd.
#   ./scripts/install_systemd.sh             → ingest 5 times a day (09:05-20:15) and, if .env has Telegram, digest 09:30 and 20:30 + bot
#   ./scripts/install_systemd.sh uninstall   → disables and deletes everything
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="$(id -un)"
INGEST=(job-radar-ingest.service job-radar-ingest.timer)
TELEGRAM=(job-radar-digest.service job-radar-digest.timer job-radar-bot.service)
ENABLE=(job-radar-ingest.timer)

if [[ "${1:-}" == "uninstall" ]]; then
  sudo systemctl disable --now job-radar-ingest.timer job-radar-digest.timer job-radar-bot.service 2>/dev/null || true
  for unit in "${INGEST[@]}" "${TELEGRAM[@]}"; do sudo rm -f "/etc/systemd/system/$unit"; done
  sudo systemctl daemon-reload
  echo "Services removed."
  exit 0
fi

[[ -x "$DIR/.venv/bin/python" ]] || { echo "$DIR/.venv is missing: install the project first"; exit 1; }
[[ -f "$DIR/.env" ]] || { echo "$DIR/.env is missing"; exit 1; }

UNITS=("${INGEST[@]}")
# Only checks that the variables have a value; never prints them
if grep -qE '^TELEGRAM_BOT_TOKEN=.+' "$DIR/.env" && grep -qE '^TELEGRAM_CHAT_ID=.+' "$DIR/.env"; then
  UNITS+=("${TELEGRAM[@]}")
  ENABLE+=(job-radar-digest.timer job-radar-bot.service)
else
  echo "No TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID in .env: installing only the ingest."
fi

for unit in "${UNITS[@]}"; do
  sed "s|__DIR__|$DIR|g; s|__USER__|$USER_NAME|g" "$DIR/deploy/systemd/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
done
sudo systemd-analyze verify "${UNITS[@]/#//etc/systemd/system/}"
sudo systemctl daemon-reload
sudo systemctl enable --now "${ENABLE[@]}"
sudo systemctl restart job-radar-bot.service 2>/dev/null || true   # picks up new code after a git pull
systemctl list-timers 'job-radar-*' --no-pager
echo
echo "Logs: journalctl -u job-radar-ingest.service -u job-radar-digest.service -u job-radar-bot.service -n 50 --no-pager"
