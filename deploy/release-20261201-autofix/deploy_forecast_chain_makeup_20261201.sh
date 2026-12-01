#!/bin/bash
# KADIMA forecast autofix 01-Dec (branch claude/forecast-autofix-20261201): option-chain make-up snapshot.
# A 5-minute wide option-chain snapshot that failed (quote budget busy / engine spot stale) was
# lost; 5 of 75 on 30-Nov, 3 on 27-Nov, 5 on 26-Nov. A failed mark now gets make-up attempts at
# +1..+3 minutes, never past the next mark and never for 15:30. No extra quotes on a clean day.
# Only kadima/forecast_chain_data.py changes; rate_limiter.py is gated, not modified.
# No Gamma Blast, CAS, Shield, stop-loss, order, Angel One login or weight change.
# Run on EC2 before 09:00 or after 15:45 IST, with no open orders.
#   bash deploy_forecast_chain_makeup_20261201.sh             # gates, backup, install, restart, health
#   bash deploy_forecast_chain_makeup_20261201.sh --rollback  # restore the file, restart
set -u
ROOT=${KADIMA_ROOT:-$HOME/kadima-py}
BRANCH=claude/forecast-autofix-20261201
COMMIT=${AUTOFIX_COMMIT:?set AUTOFIX_COMMIT to the reviewed commit of $BRANCH}
PY=$ROOT/venv/bin/python
CD=$ROOT/kadima/forecast_chain_data.py
OLD_CD=a7e4603e6f8be23aa4aa7027132bd43511dd95824e063bdd60919d4c76688c36
NEW_CD=6d8175f85da9f83e43352837f1ea9c078d2e7a6929deff1a5eba16c95aeba917
# The shared quote wrapper this fix relies on (_kadima_budgeted FIFO quote) must be the live one.
LIVE_RL=bacccec8287f985115ac5a359f6db388c32989868dd8503ad580f4ab0b70a6a0
# The live forecast files (01-Dec 07:52 IST hashes) this sits on.
LIVE_F=a932b2d3fac9de0cbaa08dc7ce1154f45572309b4c64a32a184ca0535c6f39bc
LIVE_MD=373fca5d0938c3e4f34f6b2c1f279cdc17161f30c8179af3027e51b928c57a0c
LIVE_DF=463770df7bb2cafae86258b1c02880a8850349e4bde71a636400e101c5461994
MARK=$ROOT/.forecast-chain-makeup-20261201-backup
h() { sha256sum "$1" 2>/dev/null | cut -c1-64; }
health() {
  sleep 25
  systemctl is-active --quiet kadima || { echo "HEALTH FAIL: kadima not active"; return 1; }
  if journalctl -u kadima --since "-1 min" --no-pager | grep -q "Traceback"; then echo "HEALTH FAIL: traceback"; return 1; fi
  echo "health ok"; return 0
}
restore() {
  local BD=$1
  [ "$(h $BD/forecast_chain_data.py)" = "$OLD_CD" ] || { echo "ABORT: backup in $BD is not the expected predecessor"; return 1; }
  cp -p "$BD/forecast_chain_data.py" "$CD"
  sudo systemctl restart kadima && health
  echo "restored forecast_chain_data.py $(h $CD | cut -c1-12)"
}
if [ "${1:-}" = "--rollback" ]; then
  [ -f "$MARK" ] || { echo "ABORT: no backup marker $MARK"; exit 1; }
  restore "$(cat $MARK)"; exit
fi
echo "== 1. gates"
echo "live forecast_chain_data.py $(h $CD | cut -c1-12)"
[ "$(h $CD)" = "$NEW_CD" ] && { echo "already installed"; exit 0; }
[ "$(h $CD)" = "$OLD_CD" ] || { echo "ABORT: forecast_chain_data.py is not the expected live version; nothing changed"; exit 1; }
[ "$(h $ROOT/kadima/hourly_forecast.py)" = "$LIVE_F" ] && [ "$(h $ROOT/kadima/hourly_forecast_model.py)" = "$LIVE_MD" ] \
  && [ "$(h $ROOT/kadima/day_forecast.py)" = "$LIVE_DF" ] && [ "$(h $ROOT/kadima/rate_limiter.py)" = "$LIVE_RL" ] || { echo "ABORT: live forecast/rate_limiter files are not the expected versions; nothing changed"; exit 1; }
HM=$(TZ=Asia/Kolkata date +%H%M); DOW=$(TZ=Asia/Kolkata date +%u)
if [ "$DOW" -le 5 ] && [ "$HM" -ge 0900 ] && [ "$HM" -lt 1545 ]; then echo "ABORT: market hours (IST $HM); run before 09:00 or after 15:45"; exit 1; fi
TOKEN=$(sudo cat /proc/$(systemctl show -p MainPID --value kadima)/environ 2>/dev/null | tr "\\0" "\\n" | sed -n "s/^KADIMA_API_TOKEN=//p")
OB=$(curl -s -m 10 -H "Authorization: Bearer $TOKEN" localhost:8081/order_book)
[ "$OB" = "[]" ] || { echo "ABORT: order book not empty or unreadable ($OB); nothing changed"; exit 1; }
git -C "$ROOT" cat-file -e "$COMMIT" 2>/dev/null || { echo "ABORT: commit ${COMMIT:0:12} not fetched; run: git -C $ROOT fetch origin $BRANCH"; exit 1; }
TMP=$(mktemp -d)
git -C "$ROOT" show "$COMMIT:kadima/forecast_chain_data.py" > "$TMP/cd.py"
[ "$(h $TMP/cd.py)" = "$NEW_CD" ] || { echo "ABORT: payload hash mismatch; nothing changed"; rm -rf "$TMP"; exit 1; }
$PY -m py_compile "$TMP/cd.py" || { echo "ABORT: payload does not compile; nothing changed"; rm -rf "$TMP"; exit 1; }
if [ "${AUTOFIX_CONFIRMED:-}" != "YES" ]; then
  read -r -p "No open orders/positions and OK to restart kadima now? type YES: " OK
  [ "$OK" = "YES" ] || { rm -rf "$TMP"; echo "stopped, nothing changed"; exit 1; }
fi
echo "== 2. backup"
TS=$(date +%Y%m%d_%H%M%S); mkdir -p $HOME/backups; BD=$(mktemp -d $HOME/backups/forecast-chain-makeup-20261201-$TS-XXXX)
cp -p "$CD" "$BD/" || { echo "ABORT: backup failed"; rm -rf "$TMP"; exit 1; }
echo "$BD" > "$MARK"; sha256sum "$BD"/*.py
echo "== 3. install"
cp "$TMP/cd.py" "$CD.new-fix" && mv "$CD.new-fix" "$CD"; rm -rf "$TMP"
[ "$(h $CD)" = "$NEW_CD" ] || { echo "== AUTO ROLLBACK (file not as expected after install)"; restore "$BD"; exit 1; }
echo "== 4. restart + health"
sudo systemctl restart kadima
if ! health; then echo "== AUTO ROLLBACK"; restore "$BD"; exit 1; fi
echo "DONE: forecast_chain_data.py ${NEW_CD:0:12} live. Backup in $BD. Rollback: bash $0 --rollback"
