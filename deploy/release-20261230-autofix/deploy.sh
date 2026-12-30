#!/bin/bash
# KADIMA forecast autofix 30-Dec (branch claude/forecast-autofix-20261230):
#  30-Dec 13:48-15:05 the tick feed was silent (ws "Connection closed", 70+ failed reconnects, ended
#  by a restart at 15:05). No NIFTY candle exists for 13:50 ... 15:05. The day path judges candles in
#  order and waited for the 13:50 point for the rest of the day: no 14:15 / 15:15 milestone and no
#  deviation reforecast after 13:45 while 15:15-15:30 ran up to 95 pts from the path.
#  Fix: a day-path point is passed over once a LATER point has a verified price and the point is
#  GAP_SKIP_SEC (300 s) old; a milestone missed in the gap is passed over too. Nothing else changes.
# Only kadima/day_forecast.py changes (forecast code). feed.py / candles.py (shared with trading) are
# NOT touched. No Gamma Blast, CAS, Shield, stop-loss, order, login or weight change.
# Independent of the 29-Dec item (hourly_forecast.py): either order works; this gate accepts the live
# hourly_forecast.py before or after that item.
#   bash deploy.sh                # gates, backup, install, restart kadima, health (auto-rollback)
#   bash deploy.sh --no-restart   # gates, backup, install only (the 08:00 queue run restarts once)
#   bash deploy.sh --rollback     # restore the backed-up file, restart kadima
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${KADIMA_ROOT:-/home/ubuntu/kadima-py}
PY=$ROOT/venv/bin/python
DFF=$ROOT/kadima/day_forecast.py
OLD_DF=463770df7bb2cafae86258b1c02880a8850349e4bde71a636400e101c5461994
NEW_DF=b38227510f10b3dc86e9a52d4d4cb25270c6bbbde5ab2aa1ed4198be8d11585b
# live forecast files this sits on (30-Dec 16:50 IST); hourly_forecast.py = live, or the 29-Dec item
LIVE_HF_A=5bcb9a8f99df138474c96e8dd300c3755998b79388c305e777db725f3263c2bb
LIVE_HF_B=057b98ce3623d58e41dd19dcb6dd5ba345c5c9f8f7c3121bf2f7d69ad3abf65d
LIVE_MD=373fca5d0938c3e4f34f6b2c1f279cdc17161f30c8179af3027e51b928c57a0c
LIVE_LF=d559a256b556f59f2dc526cdb8a1a07e689dd1f8580f663192f4cdd2178c71d3
MARK=$ROOT/.forecast-autofix-20261230-backup
h() { sha256sum "$1" 2>/dev/null | cut -c1-64; }
health() {
  sleep 25
  systemctl is-active --quiet kadima || { echo "HEALTH FAIL: kadima not active"; return 1; }
  if journalctl -u kadima --since "-1 min" --no-pager | grep -q "Traceback"; then echo "HEALTH FAIL: traceback"; return 1; fi
  echo "health ok"; return 0
}
restore() {   # $1 backup dir, $2 restart yes/no
  local BD=$1
  [ "$(h $BD/day_forecast.py)" = "$OLD_DF" ] || { echo "ABORT: backup in $BD is not the expected predecessor"; return 1; }
  cp -p "$BD/day_forecast.py" "$DFF"
  echo "restored day_forecast.py $(h $DFF | cut -c1-12)"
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
echo "live day_forecast.py $(h $DFF | cut -c1-12)"
[ "$(h $DFF)" = "$NEW_DF" ] && { echo "already installed"; exit 0; }
[ "$(h $DFF)" = "$OLD_DF" ] || { echo "ABORT: day_forecast.py is not the expected live version; nothing changed"; exit 1; }
HFH=$(h $ROOT/kadima/hourly_forecast.py)
{ [ "$HFH" = "$LIVE_HF_A" ] || [ "$HFH" = "$LIVE_HF_B" ]; } && [ "$(h $ROOT/kadima/hourly_forecast_model.py)" = "$LIVE_MD" ] \
  && [ "$(h $ROOT/kadima/live_forecast.py)" = "$LIVE_LF" ] || { echo "ABORT: live forecast files are not the expected versions; nothing changed"; exit 1; }
[ "$(h $HERE/day_forecast.py)" = "$NEW_DF" ] || { echo "ABORT: payload hash mismatch; nothing changed"; exit 1; }
$PY -m py_compile "$HERE/day_forecast.py" || { echo "ABORT: payload does not compile; nothing changed"; exit 1; }
HM=$(TZ=Asia/Kolkata date +%H%M); DOW=$(TZ=Asia/Kolkata date +%u)
if [ "$DOW" -le 5 ] && [ "$HM" -ge 0900 ] && [ "$HM" -lt 1545 ]; then echo "ABORT: market hours (IST $HM); run before 09:00 or after 15:45"; exit 1; fi
if [ "$MODE" != "--no-restart" ]; then
  TOKEN=$(sudo cat /proc/$(systemctl show -p MainPID --value kadima)/environ 2>/dev/null | tr "\\0" "\\n" | sed -n "s/^KADIMA_API_TOKEN=//p")
  OB=$(curl -s -m 10 -H "Authorization: Bearer $TOKEN" localhost:8081/order_book)
  [ "$OB" = "[]" ] || { echo "ABORT: order book not empty or unreadable ($OB); nothing changed"; exit 1; }
fi
echo "== 2. backup"
TS=$(date +%Y%m%d_%H%M%S); mkdir -p /home/ubuntu/backups; BD=$(mktemp -d /home/ubuntu/backups/forecast-autofix-20261230-$TS-XXXX)
cp -p "$DFF" "$BD/" || { echo "ABORT: backup failed"; exit 1; }
echo "$BD" > "$MARK"; sha256sum "$BD"/*.py
echo "== 3. install"
cp "$HERE/day_forecast.py" "$DFF.new-fix" && chown --reference="$BD/day_forecast.py" "$DFF.new-fix" 2>/dev/null; mv "$DFF.new-fix" "$DFF"
[ "$(h $DFF)" = "$NEW_DF" ] || { echo "== AUTO ROLLBACK (file not as expected after install)"; restore "$BD" no; exit 1; }
if [ "$MODE" = "--no-restart" ]; then echo "DONE (no restart): day_forecast.py ${NEW_DF:0:12} in place; takes effect at the next kadima restart. Backup $BD"; exit 0; fi
echo "== 4. restart + health"
sudo systemctl restart kadima
if ! health; then echo "== AUTO ROLLBACK"; restore "$BD" yes; exit 1; fi
echo "DONE: day_forecast.py ${NEW_DF:0:12} live. Backup in $BD. Rollback: bash $0 --rollback"
