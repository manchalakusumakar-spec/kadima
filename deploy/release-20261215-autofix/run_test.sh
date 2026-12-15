#!/bin/bash
# Runs the forecast test suites against a temp copy of the live code with this item's file applied.
set -u
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=${KADIMA_ROOT:-/home/ubuntu/kadima-py}; PY=$ROOT/venv/bin/python
T=$(mktemp -d); rsync -a --exclude venv --exclude .git --exclude __pycache__ "$ROOT/" "$T/"
cp "$HERE/hourly_forecast.py" "$T/kadima/hourly_forecast.py"; cp "$HERE"/test_forecast_autofix_2026120*.py "$HERE"/test_forecast_autofix_2026121*.py "$T/tools/"
RC=0
for f in test_forecast_autofix_20261215.py test_forecast_autofix_20261207.py test_hourly_forecast.py; do
  [ -f "$T/tools/$f" ] || { echo "SKIP $f (not in live tools/)"; continue; }
  D=$(mktemp -d); (cd "$T" && KADIMA_DATA_DIR=$D $PY tools/$f > $D/out 2>&1); r=$?; echo "$f rc=$r $(tail -1 $D/out)"; [ $r -eq 0 ] || RC=1; rm -rf "$D"
done
rm -rf "$T"; exit $RC
