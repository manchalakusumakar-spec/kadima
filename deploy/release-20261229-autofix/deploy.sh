#!/bin/bash
# KADIMA forecast autofix 29-Dec (branch claude/forecast-autofix-20261229):
#  29-Dec 09:49:56 the tick feed reconnected; the candle builders started over, so the NIFTY 09:45
#  5-min bar (and the 09:49 1-min bar) were never marked closed. The forecast kept the 09:50 price
#  "provisional", the day path (which judges candles in order) froze there: no day reforecast after
#  09:45 while NIFTY fell ~240 pts, and the 09:15 hourly slot was left unscored ("incomplete").
#  Fix: an unclosed 5-min bar is scored as 'sealed_5m' once a later 1-min bar of the same day has
#  closed (the market has traded past it; no tick can change it). Nothing else changes.
# Only kadima/hourly_forecast.py changes (forecast code). candles.py / feed.py (shared with trading)
# are NOT touched. No Gamma Blast, CAS, Shield, stop-loss, order, login or weight change.
#   bash deploy.sh                # gates, backup, install, restart kadima, health (auto-rollback)
#   bash deploy.sh --no-restart   # gates, backup, install only (the 08:00 queue run restarts once)
#   bash deploy.sh --rollback     # restore the backed-up file, restart kadima
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${KADIMA_ROOT:-/home/ubuntu/kadima-py}
PY=$ROOT/venv/bin/python
HF=$ROOT/kadima/hourly_forecast.py
OLD_HF=5bcb9a8f99df138474c96e8dd300c3755998b79388c305e777db725f3263c2bb
NEW_HF=057b98ce3623d58e41dd19dcb6dd5ba345c5c9f8f7c3121bf2f7d69ad3abf65d
# live forecast files this sits on (29-Dec 16:40 IST)
LIVE_MD=373fca5d0938c3e4f34f6b2c1f279cdc17161f30c8179af3027e51b928c57a0c
LIVE_DF=463770df7bb2cafae86258b1c02880a8850349e4bde71a636400e101c5461994
LIVE_LF=d559a256b556f59f2dc526cdb8a1a07e689dd1f8580f663192f4cdd2178c71d3
MARK=$ROOT/.forecast-autofix-20261229-backup
h() { sha256sum "$1" 2>/dev/null | cut -c1-64; }
health() {
  sleep 25
  systemctl is-active --quiet kadima || { echo "HEALTH FAIL: kadima not active"; return 1; }
  if journalctl -u kadima --since "-1 min" --no-pager | grep -q "Traceback"; then echo "HEALTH FAIL: traceback"; return 1; fi
  echo "health ok"; return 0
}
restore() {   # $1 backup dir, $2 restart yes/no
  local BD=$1
  [ "$(h $BD/hourly_forecast.py)" = "$OLD_HF" ] || { echo "ABORT: backup in $BD is not the expected predecessor"; return 1; }
  cp -p "$BD/hourly_forecast.py" "$HF"
  echo "restored hourly_forecast.py $(h $HF | cut -c1-12)"
  [ "${2:-yes}" = "yes" ] && { sudo systemctl restart kadima && health; }
  return 0
}
MODE=${1:-}
if [ "$MODE" = "--rollback" ]; then
  [ -f "$MARK" ] || { echo "ABORT: no backup marker $MARK"; exit 1; }
  restore "$(cat $MARK)" yes; exit
fi
[ -z "$MODE" ] || [ "$MODE" = "--no-restart" ] || { echo "usage: $0 [--no-restart|--rollback]"; exit 2; }
echo "== 1. gates"
echo "live hourly_forecast.py $(h $HF | cut -c1-12)"
[ "$(h $HF)" = "$NEW_HF" ] && { echo "already installed"; exit 0; }
[ "$(h $HF)" = "$OLD_HF" ] || { echo "ABORT: hourly_forecast.py is not the expected live version; nothing changed"; exit 1; }
[ "$(h $ROOT/kadima/hourly_forecast_model.py)" = "$LIVE_MD" ] && [ "$(h $ROOT/kadima/day_forecast.py)" = "$LIVE_DF" ] \
  && [ "$(h $ROOT/kadima/live_forecast.py)" = "$LIVE_LF" ] || { echo "ABORT: live forecast files are not the expected versions; nothing changed"; exit 1; }
[ "$(h $HERE/hourly_forecast.py)" = "$NEW_HF" ] || { echo "ABORT: payload hash mismatch; nothing changed"; exit 1; }
$PY -m py_compile "$HERE/hourly_forecast.py" || { echo "ABORT: payload does not compile; nothing changed"; exit 1; }
HM=$(TZ=Asia/Kolkata date +%H%M); DOW=$(TZ=Asia/Kolkata date +%u)
if [ "$DOW" -le 5 ] && [ "$HM" -ge 0900 ] && [ "$HM" -lt 1545 ]; then echo "ABORT: market hours (IST $HM); run before 09:00 or after 15:45"; exit 1; fi
if [ "$MODE" != "--no-restart" ]; then
  TOKEN=$(sudo cat /proc/$(systemctl show -p MainPID --value kadima)/environ 2>/dev/null | tr "\\0" "\\n" | sed -n "s/^KADIMA_API_TOKEN=//p")
  OB=$(curl -s -m 10 -H "Authorization: Bearer $TOKEN" localhost:8081/order_book)
  [ "$OB" = "[]" ] || { echo "ABORT: order book not empty or unreadable ($OB); nothing changed"; exit 1; }
fi
echo "== 2. backup"
TS=$(date +%Y%m%d_%H%M%S); mkdir -p /home/ubuntu/backups; BD=$(mktemp -d /home/ubuntu/backups/forecast-autofix-20261229-$TS-XXXX)
cp -p "$HF" "$BD/" || { echo "ABORT: backup failed"; exit 1; }
echo "$BD" > "$MARK"; sha256sum "$BD"/*.py
echo "== 3. install"
cp "$HERE/hourly_forecast.py" "$HF.new-fix" && chown --reference="$BD/hourly_forecast.py" "$HF.new-fix" 2>/dev/null; mv "$HF.new-fix" "$HF"
[ "$(h $HF)" = "$NEW_HF" ] || { echo "== AUTO ROLLBACK (file not as expected after install)"; restore "$BD" no; exit 1; }
if [ "$MODE" = "--no-restart" ]; then echo "DONE (no restart): hourly_forecast.py ${NEW_HF:0:12} in place; takes effect at the next kadima restart. Backup $BD"; exit 0; fi
echo "== 4. restart + health"
sudo systemctl restart kadima
if ! health; then echo "== AUTO ROLLBACK"; restore "$BD" yes; exit 1; fi
echo "DONE: hourly_forecast.py ${NEW_HF:0:12} live. Backup in $BD. Rollback: bash $0 --rollback"
