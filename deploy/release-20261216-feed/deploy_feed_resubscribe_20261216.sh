#!/bin/bash
# KADIMA feed fix after 16-Dec-2026 (branch claude/forecast-autofix-20261216).
# kadima/feed.py ONLY: the websocket subscription list doubled on every repeat on_open
# (16 -> 19,244 tokens) because SmartWebSocketV2 kept our own list and extended it with
# itself; from 14:30 IST the broker closed every connection and NIFTY had no ticks/candles
# until the close. Fix: subscribe() never stores a token twice; _token_list() hands the
# library copies. No order, stop, risk, capital, Gamma, CAS or Shield change.
# SHARED ENGINE CODE (trading uses this feed): install only after Kusumakar's explicit YES.
# Run on EC2 outside market hours.
#   bash deploy_feed_resubscribe_20261216.sh               # gates, backup, install, restart, health
#   bash deploy_feed_resubscribe_20261216.sh --no-restart  # install only (restart later, e.g. at 08:00 deploy)
#   bash deploy_feed_resubscribe_20261216.sh --rollback    # restore feed.py, restart
set -u
ROOT=${KADIMA_ROOT:-/home/ubuntu/kadima-py}
HERE=$(cd "$(dirname "$0")" && pwd)
PY=$ROOT/venv/bin/python
F=$ROOT/kadima/feed.py
OLD_F=9ac0d6ffa06c71d0122df3b14bf7005d6d1173981098ca5818fb88d672d7e344
NEW_F=9c7634012a46d6d06fe35092255bcd3851c4634b631f060ff605738762f06520
MARK=$ROOT/.feed-resubscribe-20261216-backup
RESTART=1; [ "${1:-}" = "--no-restart" ] && RESTART=0
h() { sha256sum "$1" 2>/dev/null | cut -c1-64; }
health() {
  sleep 25
  systemctl is-active --quiet kadima || { echo "HEALTH FAIL: kadima not active"; return 1; }
  if journalctl -u kadima --since "-1 min" --no-pager | grep -q "Traceback"; then echo "HEALTH FAIL: traceback"; return 1; fi
  echo "health ok"; return 0
}
restore() {   # $1 = backup dir, $2 = restart 1/0
  local BD=$1
  [ "$(h $BD/feed.py)" = "$OLD_F" ] || { echo "ABORT: backup in $BD is not the expected predecessor"; return 1; }
  cp -p "$BD/feed.py" "$F"
  echo "restored feed.py $(h $F | cut -c1-12)"
  [ "${2:-1}" = 1 ] && { sudo systemctl restart kadima && health; }
  return 0
}
if [ "${1:-}" = "--rollback" ]; then
  [ -f "$MARK" ] || { echo "ABORT: no backup marker $MARK"; exit 1; }
  restore "$(cat $MARK)" 1; exit
fi
echo "== 1. gates"
echo "live feed.py $(h $F | cut -c1-12)"
[ "$(h $F)" = "$NEW_F" ] && { echo "already installed"; exit 0; }
[ "$(h $F)" = "$OLD_F" ] || { echo "ABORT: live feed.py is not the expected ${OLD_F:0:12}; nothing changed"; exit 1; }
HM=$(TZ=Asia/Kolkata date +%H%M); DOW=$(TZ=Asia/Kolkata date +%u)
if [ "$DOW" -le 5 ] && [ "$HM" -ge 0900 ] && [ "$HM" -lt 1545 ]; then echo "ABORT: market hours (IST $HM)"; exit 1; fi
SRC=$HERE/feed.py
[ "$(h $SRC)" = "$NEW_F" ] || { echo "ABORT: payload feed.py hash mismatch; nothing changed"; exit 1; }
$PY -m py_compile "$SRC" || { echo "ABORT: payload does not compile; nothing changed"; exit 1; }
echo "== 2. backup"
TS=$(date +%Y%m%d_%H%M%S); mkdir -p /home/ubuntu/backups; BD=$(mktemp -d /home/ubuntu/backups/feed-resubscribe-$TS-XXXX)
cp -p "$F" "$BD/" || { echo "ABORT: backup failed"; exit 1; }
echo "$BD" > "$MARK"; sha256sum "$BD/feed.py"
echo "== 3. install"
cp "$SRC" "$F.new-fix" && chown --reference="$BD/feed.py" "$F.new-fix" 2>/dev/null; mv "$F.new-fix" "$F"
if [ "$(h $F)" != "$NEW_F" ]; then echo "== AUTO ROLLBACK (file not as expected after install)"; restore "$BD" $RESTART; exit 1; fi
( cd "$ROOT" && $PY -I -c "import sys; sys.path.insert(0,'.'); import kadima.feed" ) || { echo "== AUTO ROLLBACK (import failed)"; restore "$BD" $RESTART; exit 1; }
echo "installed feed.py ${NEW_F:0:12}"
if [ $RESTART = 0 ]; then echo "DONE (no restart): active from the next kadima restart. Backup $BD. Rollback: bash $0 --rollback"; exit 0; fi
echo "== 4. restart + health"
sudo systemctl restart kadima
if ! health; then echo "== AUTO ROLLBACK"; restore "$BD" 1; exit 1; fi
echo "DONE: feed fix live. Backup in $BD. Rollback: bash $0 --rollback"
