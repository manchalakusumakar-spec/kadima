"""Offline tests for the 30-Dec forecast autofix. No broker, no network.

    KADIMA_DATA_DIR=$(mktemp -d) python3 tools/test_forecast_autofix_20261230.py

30-Dec 13:48 the tick feed went silent (ws "Connection closed", 70+ failed reconnects) until the
engine was restarted at 15:05. No NIFTY candle exists for 13:50 ... 15:05. The day path judges
candles in order and waited for the 13:50 point for the rest of the day: no 14:15 or 15:15
milestone and no deviation reforecast after 13:45, while 15:15-15:30 ran up to 95 pts away.

Fix: a day-path point is passed over once a LATER point has a verified price and the point is
GAP_SKIP_SEC old (no price will come for it); a milestone missed inside the gap is passed over too.
While nothing later is verified the path still waits, exactly as before.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

os.environ.setdefault('KADIMA_DATA_DIR', tempfile.mkdtemp())
sys.path.insert(0, '.')
sys.path.insert(0, 'tools')
from kadima import audit                                               # noqa: E402
audit.log = lambda *a, **k: None                                      # never write the audit log
from kadima import hourly_forecast as HF, storage                      # noqa: E402
from kadima import day_forecast as DF                                  # noqa: E402
from kadima.config import IST                                         # noqa: E402
from test_hourly_forecast import synthetic                            # noqa: E402

DF.ANCHOR_0920 = False
DF.FAST_REFORECAST = False

FAILS = []
TOKEN = '99926000'


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        FAILS.append(name)


def put(start, close, closed=True, interval=5, o=None, h=None, lo=None):
    o = close if o is None else o
    storage.upsert_candle(TOKEN, interval, start.isoformat(), o, max(o, close) if h is None else h,
                          min(o, close) if lo is None else lo, close, 0, close, closed)


def setup(name):
    rows = synthetic(n_days=41)
    days = sorted({r[0].date() for r in rows})
    today = days[-1]
    c = storage.conn()
    with c:
        c.execute('DELETE FROM candles WHERE token=?', (TOKEN,))
    for r in rows:
        if r[0].date() < today:
            st, o, h, lo, cl = r[:5]
            storage.upsert_candle(TOKEN, 5, st.replace(tzinfo=IST).isoformat(), o, h, lo, cl, 0, cl, True)
    db = os.path.join(os.environ['KADIMA_DATA_DIR'], name)
    hf = HF.HourlyForecaster(None, db=db)
    dfc = hf.day
    at = lambda h, m, s=0: datetime(today.year, today.month, today.day, h, m, s, tzinfo=IST)  # noqa: E731
    o = 25000.0
    put(at(9, 15), o, closed=False, o=o, h=o + 3, lo=o - 3)
    dfc.tick('NIFTY', None, at(9, 15, 20))
    fc = {p['k']: p['forecast'] for p in DF.conn(db).execute('SELECT * FROM day_forecast_points ORDER BY k')}
    return today, db, dfc, fc


def bar(today, k, close, closed=True):
    put(DF.ts_of(today, k - 1), close, closed=closed, o=close - 1, h=close + 4, lo=close - 4)


def outage():
    today, db, dfc, fc = setup('day_outage.db')
    check('day forecast made', len(fc) == 75)
    for k in range(1, 21):                             # on the path 09:20 .. 11:00
        bar(today, k, fc[k] + (2 if k % 2 else -2))
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=10))
    n0 = len(DF.revisions(today.isoformat(), 'NIFTY', db))
    # Feed silent 11:00 .. 12:05: no candle at all for k 21 .. 33 (11:05 .. 12:05, incl. the 11:15
    # milestone k 24). The loop keeps ticking.
    for k in range(21, 34):
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=10))
    revs = DF.revisions(today.isoformat(), 'NIFTY', db)
    check('during the gap with nothing later: the path still waits (no revision)', len(revs) == n0)
    # Feed back at 12:05: the market has moved 40 pts below the path.
    for k in range(34, 40):                            # 12:10 .. 12:35, incl. the 12:15 milestone k 36
        bar(today, k, fc[k] - 40)
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=10))
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=40))
    revs = DF.revisions(today.isoformat(), 'NIFTY', db)
    after = [v for v in revs if v['trigger_k'] >= 34]
    check('after the gap the day path reforecasts again', len(after) >= 1)
    check('the 12:15 milestone after the gap is published',
          any(v['kind'] == 'milestone' and v['trigger_k'] == 36 for v in revs))
    check('no revision is triggered by a point inside the gap',
          not any(21 <= v['trigger_k'] <= 33 for v in revs))
    check('the post-gap deviation is caught (two candles beyond the limit)',
          any(v['kind'] == 'deviation' and v['trigger_k'] == 35 for v in revs))


def short_wait():
    """A point is not passed over before GAP_SKIP_SEC even when a later one is verified."""
    today, db, dfc, fc = setup('day_short.db')
    for k in range(1, 5):
        bar(today, k, fc[k])
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=10))
    n0 = len(DF.revisions(today.isoformat(), 'NIFTY', db))
    bar(today, 6, fc[6] - 40)                          # k 5 missing, k 6 verified
    bar(today, 7, fc[7] - 40)
    early = DF.ts_of(today, 5) + timedelta(seconds=DF.GAP_SKIP_SEC - 30)
    dfc.tick('NIFTY', None, early)
    check('missing point younger than GAP_SKIP_SEC: still waits',
          len(DF.revisions(today.isoformat(), 'NIFTY', db)) == n0)
    dfc.tick('NIFTY', None, DF.ts_of(today, 7) + timedelta(seconds=10))
    revs = DF.revisions(today.isoformat(), 'NIFTY', db)
    check('once old enough the later candles are judged', any(v['trigger_k'] == 7 for v in revs))


def main():
    check('GAP_SKIP_SEC defined (the fix is present)', hasattr(DF, 'GAP_SKIP_SEC'))
    if not hasattr(DF, 'GAP_SKIP_SEC'):
        DF.GAP_SKIP_SEC = 300
    outage()
    short_wait()
    print(f'{len(FAILS)} failure(s)')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
