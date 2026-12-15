#!/bin/bash
# KADIMA forecast autofix 15-Dec (branch claude/forecast-autofix-20261215, PR #70):
#  (a) expiry-day ATM IV: engine._dte() is floored at 0.5 day, so on expiry day the forecast solved the
#      expiring ATM option's IV for "half a day left" all session; the IV sank through the afternoon
#      and at 15:15 fell under the 3% floor -> no IV (01-Dec, 08-Dec, 15-Dec). The forecast's IV read
#      now scales the half day by the session share left. engine._dte() (trading) is NOT changed.
#  (b) the 07-Dec IV carry (PR #69): reuse a good ATM IV read <= 300 s old when the chain read is stale.
# Only kadima/hourly_forecast.py changes. Expiry-day afternoon bands get wider (replay avg +-58 -> +-73
# pts on 1/8/15-Dec 10:15-15:15) -> stop distances that follow the band move with them.
# No Gamma Blast, CAS, Shield, stop-loss, order, login or weight change.
#   bash deploy.sh                # gates, backup, install, restart kadima, health (auto-rollback)
#   bash deploy.sh --no-restart   # gates, backup, install only (the 08:00 queue run restarts once)
#   bash deploy.sh --rollback     # restore the backed-up file, restart kadima
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${KADIMA_ROOT:-/home/ubuntu/kadima-py}
PY=$ROOT/venv/bin/python
HF=$ROOT/kadima/hourly_forecast.py
OLD_HF=508c8a88e6715a14a08bb0efa8d78fb928f8c4ce056d15be9bd99bba953b9eba
NEW_HF=2d250182f1d95e115c802c26b87ccf9ae1ee33272d6845348bf9e6261596acb0
# live forecast files this sits on (15-Dec 22:38 IST)
LIVE_MD=373fca5d0938c3e4f34f6b2c1f279cdc17161f30c8179af3027e51b928c57a0c
LIVE_DF=463770df7bb2cafae86258b1c02880a8850349e4bde71a636400e101c5461994
LIVE_LF=97f58cfe69755dd21df7700e275dbe1aa74685d0b2866ea97452b7f21d6d2d8f
MARK=$ROOT/.forecast-autofix-20261215-backup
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
TS=$(date +%Y%m%d_%H%M%S); mkdir -p /home/ubuntu/backups; BD=$(mktemp -d /home/ubuntu/backups/forecast-autofix-20261215-$TS-XXXX)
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
