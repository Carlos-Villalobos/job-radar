#!/usr/bin/env bash
# Instala (o quita) los servicios de job-radar en un servidor Linux con systemd.
#   ./scripts/install_systemd.sh             → ingesta 5 veces al día (09:05-20:15); y, si .env tiene Telegram, digest 09:30 y 20:30 + bot
#   ./scripts/install_systemd.sh uninstall   → desactiva y borra todo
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
  echo "Servicios desinstalados."
  exit 0
fi

[[ -x "$DIR/.venv/bin/python" ]] || { echo "Falta $DIR/.venv: instala el proyecto primero"; exit 1; }
[[ -f "$DIR/.env" ]] || { echo "Falta $DIR/.env"; exit 1; }

UNITS=("${INGEST[@]}")
# Solo comprueba que las variables tengan valor; nunca las imprime
if grep -qE '^TELEGRAM_BOT_TOKEN=.+' "$DIR/.env" && grep -qE '^TELEGRAM_CHAT_ID=.+' "$DIR/.env"; then
  UNITS+=("${TELEGRAM[@]}")
  ENABLE+=(job-radar-digest.timer job-radar-bot.service)
else
  echo "Sin TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID en .env: instalo solo la ingesta."
fi

for unit in "${UNITS[@]}"; do
  sed "s|__DIR__|$DIR|g; s|__USER__|$USER_NAME|g" "$DIR/deploy/systemd/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
done
sudo systemd-analyze verify "${UNITS[@]/#//etc/systemd/system/}"
sudo systemctl daemon-reload
sudo systemctl enable --now "${ENABLE[@]}"
sudo systemctl restart job-radar-bot.service 2>/dev/null || true   # recoge código nuevo tras un git pull
systemctl list-timers 'job-radar-*' --no-pager
echo
echo "Logs: journalctl -u job-radar-ingest.service -u job-radar-digest.service -u job-radar-bot.service -n 50 --no-pager"
