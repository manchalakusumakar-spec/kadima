#!/bin/bash
# KADIMA forecast autofix 07-Dec (branch claude/forecast-autofix-20261207): carry a recent ATM IV.
# 07-Dec 11:15 (and 01-Dec 15:15): the engine's option chain had not been polled in the last 60 s
# when the slot was made, so the slot got no ATM IV and its band came out ~25% narrower than the
# slots around it (+-43 pts, coverage 0.25). A good IV read for the same index in the same session
# at most 300 s earlier is now reused. Replay of 07-Dec 11:15: band +-43 -> +-56, coverage
# 0.25 -> 0.92, centre-line MAE 37.2 -> 38.9 pts. The hourly band moves -> stop-loss distances move.
# Only kadima/hourly_forecast.py changes. No Gamma Blast, CAS, Shield, stop-loss, order, Angel One
# login or weight change.
# Run on EC2 before 09:00 or after 15:45 IST, with no open orders.
#   AUTOFIX_COMMIT=<sha> bash deploy_forecast_iv_carry_20261207.sh   # gates, backup, install, restart, health
#   bash deploy_forecast_iv_carry_20261207.sh --rollback              # restore the file, restart
set -u
ROOT=${KADIMA_ROOT:-$HOME/kadima-py}
BRANCH=claude/forecast-autofix-20261207
PY=$ROOT/venv/bin/python
HF=$ROOT/kadima/hourly_forecast.py
OLD_HF=508c8a88e6715a14a08bb0efa8d78fb928f8c4ce056d15be9bd99bba953b9eba
NEW_HF=297d906663faa146f2a64ca3fec966fe9e12aaec6904f313e5dc16feead63d3c
# The live forecast files (07-Dec 16:40 IST hashes) this sits on.
LIVE_MD=373fca5d0938c3e4f34f6b2c1f279cdc17161f30c8179af3027e51b928c57a0c
LIVE_DF=463770df7bb2cafae86258b1c02880a8850349e4bde71a636400e101c5461994
LIVE_LF=ce7e5ee2318e4e6569f0ff98a5a70bb42d934c54cdc94144beb3acd08e992092
MARK=$ROOT/.forecast-iv-carry-20261207-backup
h() { sha256sum "$1" 2>/dev/null | cut -c1-64; }
health() {
  sleep 25
  systemctl is-active --quiet kadima || { echo "HEALTH FAIL: kadima not active"; return 1; }
  if journalctl -u kadima --since "-1 min" --no-pager | grep -q "Traceback"; then echo "HEALTH FAIL: traceback"; return 1; fi
  echo "health ok"; return 0
}
restore() {
  local BD=$1
  [ "$(h $BD/hourly_forecast.py)" = "$OLD_HF" ] || { echo "ABORT: backup in $BD is not the expected predecessor"; return 1; }
  cp -p "$BD/hourly_forecast.py" "$HF"
  sudo systemctl restart kadima && health
  echo "restored hourly_forecast.py $(h $HF | cut -c1-12)"
}
if [ "${1:-}" = "--rollback" ]; then
  [ -f "$MARK" ] || { echo "ABORT: no backup marker $MARK"; exit 1; }
  restore "$(cat $MARK)"; exit
fi
COMMIT=${AUTOFIX_COMMIT:?set AUTOFIX_COMMIT to the reviewed commit of $BRANCH}
echo "== 1. gates"
echo "live hourly_forecast.py $(h $HF | cut -c1-12)"
[ "$(h $HF)" = "$NEW_HF" ] && { echo "already installed"; exit 0; }
[ "$(h $HF)" = "$OLD_HF" ] || { echo "ABORT: hourly_forecast.py is not the expected live version; nothing changed"; exit 1; }
[ "$(h $ROOT/kadima/hourly_forecast_model.py)" = "$LIVE_MD" ] && [ "$(h $ROOT/kadima/day_forecast.py)" = "$LIVE_DF" ] \
  && [ "$(h $ROOT/kadima/live_forecast.py)" = "$LIVE_LF" ] || { echo "ABORT: live forecast files are not the expected versions; nothing changed"; exit 1; }
HM=$(TZ=Asia/Kolkata date +%H%M); DOW=$(TZ=Asia/Kolkata date +%u)
if [ "$DOW" -le 5 ] && [ "$HM" -ge 0900 ] && [ "$HM" -lt 1545 ]; then echo "ABORT: market hours (IST $HM); run before 09:00 or after 15:45"; exit 1; fi
TOKEN=$(sudo cat /proc/$(systemctl show -p MainPID --value kadima)/environ 2>/dev/null | tr "\\0" "\\n" | sed -n "s/^KADIMA_API_TOKEN=//p")
OB=$(curl -s -m 10 -H "Authorization: Bearer $TOKEN" localhost:8081/order_book)
[ "$OB" = "[]" ] || { echo "ABORT: order book not empty or unreadable ($OB); nothing changed"; exit 1; }
git -C "$ROOT" cat-file -e "$COMMIT" 2>/dev/null || { echo "ABORT: commit ${COMMIT:0:12} not fetched; run: git -C $ROOT fetch origin $BRANCH"; exit 1; }
TMP=$(mktemp -d)
git -C "$ROOT" show "$COMMIT:kadima/hourly_forecast.py" > "$TMP/hf.py"
[ "$(h $TMP/hf.py)" = "$NEW_HF" ] || { echo "ABORT: payload hash mismatch; nothing changed"; rm -rf "$TMP"; exit 1; }
$PY -m py_compile "$TMP/hf.py" || { echo "ABORT: payload does not compile; nothing changed"; rm -rf "$TMP"; exit 1; }
if [ "${AUTOFIX_CONFIRMED:-}" != "YES" ]; then
  read -r -p "No open orders/positions and OK to restart kadima now? type YES: " OK
  [ "$OK" = "YES" ] || { rm -rf "$TMP"; echo "stopped, nothing changed"; exit 1; }
fi
echo "== 2. backup"
TS=$(date +%Y%m%d_%H%M%S); mkdir -p $HOME/backups; BD=$(mktemp -d $HOME/backups/forecast-iv-carry-20261207-$TS-XXXX)
cp -p "$HF" "$BD/" || { echo "ABORT: backup failed"; rm -rf "$TMP"; exit 1; }
echo "$BD" > "$MARK"; sha256sum "$BD"/*.py
echo "== 3. install"
cp "$TMP/hf.py" "$HF.new-fix" && mv "$HF.new-fix" "$HF"; rm -rf "$TMP"
[ "$(h $HF)" = "$NEW_HF" ] || { echo "== AUTO ROLLBACK (file not as expected after install)"; restore "$BD"; exit 1; }
echo "== 4. restart + health"
sudo systemctl restart kadima
if ! health; then echo "== AUTO ROLLBACK"; restore "$BD"; exit 1; fi
echo "DONE: hourly_forecast.py ${NEW_HF:0:12} live. Backup in $BD. Rollback: bash $0 --rollback"
