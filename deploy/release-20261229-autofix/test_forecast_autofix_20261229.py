"""Offline tests for the 29-Dec forecast autofix. No broker, no network.

    KADIMA_DATA_DIR=$(mktemp -d) python3 tools/test_forecast_autofix_20261229.py

29-Dec 09:49:56 the tick feed dropped and reconnected (feed_stopped -> feed_started 09:50:09).
The candle builders started again from the new ticks, so the NIFTY 09:45 five-minute bar and
the 09:49 one-minute bar were never marked closed. The forecast read the 09:50 price as
"provisional" for the rest of the day, and because the day path judges candles in order it
stopped there: no day reforecast after 09:45 (not even the hourly milestones) while NIFTY fell
~240 points, and the 09:15 hourly slot was left unscored ("incomplete").

Fix: once a one-minute bar that starts at or after the end of the unclosed bar has itself
closed, the market has traded past it and no tick can change it any more; its stored close is
then final and scored as 'sealed_5m'. A bar with nothing closed after it stays provisional.
"""
import json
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
SEALED = getattr(HF, 'SEALED_5M', 'sealed_5m')


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        FAILS.append(name)


def put(start, close, closed=True, interval=5, o=None, h=None, lo=None):
    o = close if o is None else o
    storage.upsert_candle(TOKEN, interval, start.isoformat(), o, max(o, close) if h is None else h,
                          min(o, close) if lo is None else lo, close, 0, close, closed)


def reset():
    c = storage.conn()
    with c:
        c.execute('DELETE FROM candles WHERE token=?', (TOKEN,))


def unit():
    d = datetime(2026, 12, 29, tzinfo=IST).date()
    at = lambda h, m, s=0: datetime(d.year, d.month, d.day, h, m, s, tzinfo=IST)  # noqa: E731
    reset()
    put(at(9, 45), 25417.0, closed=False)              # the orphaned 09:45 bar of 29-Dec
    put(at(9, 49), 25417.0, closed=False, interval=1)  # and its last one-minute bar
    a, src = HF.actual_at(TOKEN, at(9, 50), at(9, 50, 30))
    check('bar not yet over a minute: no value yet', a is None)
    a, src = HF.actual_at(TOKEN, at(9, 50), at(9, 51, 10))
    check('nothing traded after it: still provisional (old rule kept)', src == HF.PROVISIONAL and a == 25417.0)
    put(at(9, 50), 25423.0, closed=False, interval=1)
    a, src = HF.actual_at(TOKEN, at(9, 50), at(9, 51, 10))
    check('next minute still open: still provisional', src == HF.PROVISIONAL)
    put(at(9, 50), 25423.05, closed=True, interval=1)
    a, src = HF.actual_at(TOKEN, at(9, 50), at(9, 51, 10))
    check('a later one-minute bar closed: the orphaned bar is sealed and verified',
          src == SEALED and a == 25417.0 and HF.verified(dict(actual=a, actual_source=src)))
    put(at(9, 45), 25417.5, closed=True)
    a, src = HF.actual_at(TOKEN, at(9, 50), at(9, 51, 10))
    check('a properly closed bar still reads as closed_5m', src == 'closed_5m' and a == 25417.5)
    # A bar from the next session does not seal the last bar of this one.
    reset()
    a, src = HF.actual_at(TOKEN, at(12, 0), at(12, 1, 10))
    check('no bar at all: nothing', a is None and src is None)
    put(at(11, 55), 25300.0, closed=False)
    put(at(9, 15) + timedelta(days=1), 25310.0, closed=True, interval=1)
    a, src = HF.actual_at(TOKEN, at(12, 0), at(12, 1, 10))
    check("next day's bar does not seal today's unclosed bar", src == HF.PROVISIONAL)


class Slot:
    """One 3-point hourly slot 09:35-09:50 (the 09:50 endpoint is the orphaned bar)."""

    def __init__(self, d):
        self.d = d
        self.db = os.path.join(os.environ['KADIMA_DATA_DIR'], 'slot.db')
        self.f = HF.HourlyForecaster(None, db=self.db)
        self.c = HF.conn(self.db)
        at = self.at
        with self.c:
            self.c.execute('INSERT INTO hourly_forecasts (day,index_name,slot,slot_end,steps,generated_at,'
                           'late,anchor,sigma,direction,prob_up,projected_pct,projected_pts,band_pts,inputs,'
                           'status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (d.isoformat(), 'NIFTY', '09:35', '09:50', 3, at(9, 35).isoformat(), 0,
                            25380.0, 0.001, 'UP', 0.6, 0.05, 12.0, 20.0, json.dumps({'sd': [1, 1.4, 1.7]}),
                            'live'))
            for k, m in enumerate((40, 45, 50), 1):
                self.c.execute('INSERT INTO hourly_forecast_points (day,index_name,slot,k,ts,forecast,upper,'
                               'lower) VALUES (?,?,?,?,?,?,?,?)',
                               (d.isoformat(), 'NIFTY', '09:35', k, at(9, m).isoformat(),
                                25380.0 + 4 * k, 25400.0 + 4 * k, 25360.0 + 4 * k))

    def at(self, h, m, s=0):
        return datetime(self.d.year, self.d.month, self.d.day, h, m, s, tzinfo=IST)

    def row(self):
        return self.c.execute("SELECT * FROM hourly_forecasts WHERE slot='09:35'").fetchone()


def hourly():
    d = datetime(2026, 12, 29, tzinfo=IST).date()
    reset()
    s = Slot(d)
    at = s.at
    put(at(9, 35), 25387.55)
    put(at(9, 40), 25390.85)
    put(at(9, 45), 25417.0, closed=False)
    put(at(9, 49), 25417.0, closed=False, interval=1)
    put(at(9, 50), 25423.05, closed=True, interval=1)
    put(at(9, 50), 25400.6)
    s.f.update_actuals('NIFTY', at(9, 55, 10), token=TOKEN)
    s.f.update_actuals('NIFTY', at(10, 6, 0), token=TOKEN, give_up=True)
    r = s.row()
    pts = s.c.execute("SELECT actual, actual_source FROM hourly_forecast_points WHERE slot='09:35' ORDER BY k").fetchall()
    check('hourly slot with the orphaned endpoint is scored, not incomplete',
          r['status'] == 'final' and r['mae_pts'] is not None)
    check('endpoint recorded from the sealed bar', pts[-1]['actual'] == 25417.0 and pts[-1]['actual_source'] == SEALED)


def day_path():
    rows = synthetic(n_days=41)
    days = sorted({r[0].date() for r in rows})
    today = days[-1]
    reset()
    for r in rows:
        if r[0].date() < today:
            st, o, h, lo, c = r[:5]
            closed = r[5] if len(r) > 5 else True
            storage.upsert_candle(TOKEN, 5, st.replace(tzinfo=IST).isoformat(), o, h, lo, c, 0, c, closed)
    db = os.path.join(os.environ['KADIMA_DATA_DIR'], 'day.db')
    hf = HF.HourlyForecaster(None, db=db)
    dfc = hf.day
    at = lambda h, m, s=0: datetime(today.year, today.month, today.day, h, m, s, tzinfo=IST)  # noqa: E731
    o = 25000.0
    put(at(9, 15), o, closed=False, o=o, h=o + 3, lo=o - 3)
    dfc.tick('NIFTY', None, at(9, 15, 20))
    c = DF.conn(db)
    fc = {p['k']: p['forecast'] for p in c.execute('SELECT * FROM day_forecast_points ORDER BY k')}
    check('day forecast made', len(fc) == 75)

    def bar(k, close, closed=True):
        put(DF.ts_of(today, k - 1), close, closed=closed, o=close - 1, h=close + 4, lo=close - 4)

    for k in range(1, 7):                              # on the path to 09:45
        bar(k, fc[k] + (2 if k % 2 else -2))
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=10))
    # 09:45 bar orphaned by a feed reconnect: never closed; the 09:50 one-minute bar closes.
    bar(7, fc[7] + 2, closed=False)
    put(DF.ts_of(today, 7) - timedelta(minutes=1), fc[7] + 2, closed=False, interval=1)
    put(DF.ts_of(today, 7), fc[7] + 3, closed=True, interval=1)
    for k in range(8, 13):                             # 09:55 .. 10:15, the market moves on
        bar(k, fc[k] - 3)
        dfc.tick('NIFTY', None, DF.ts_of(today, k) + timedelta(seconds=20))
    revs = DF.revisions(today.isoformat(), 'NIFTY', db)
    p7 = c.execute('SELECT actual_source FROM day_forecast_points WHERE k=7').fetchone()
    check('orphaned 09:50 point verified as sealed', p7['actual_source'] == SEALED)
    check('day path not frozen: the 10:15 milestone still reforecasts',
          any(v['kind'] == 'milestone' and v['trigger_k'] == 12 for v in revs))


def main():
    unit()
    hourly()
    day_path()
    print(f'{len(FAILS)} failure(s)')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
