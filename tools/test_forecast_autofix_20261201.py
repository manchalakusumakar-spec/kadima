"""Offline test for the 01-Dec chain make-up fix (no broker, no network).

30 Nov: 5 of 75 wide option-chain snapshots were lost (10:30, 13:05, 14:50 'quote_budget_busy_until_deadline';
12:20, 14:15 'fresh_engine_spot_unavailable'), 3 on 27 Nov, 5 on 26 Nov. A failed 5-minute mark was
never retried, so the next forecast read chain data up to 10 minutes old. A failed mark now gets
make-up attempts in the next minutes (never past the next mark, never for the 15:30 mark), and a
day with no failures asks for exactly the same quotes as before.

    KADIMA_DATA_DIR=$(mktemp -d) python3 tools/test_forecast_autofix_20261201.py
"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('KADIMA_DATA_DIR', tempfile.mkdtemp())
sys.path.insert(0, '.')
from kadima import hourly_forecast as HF                                 # noqa: E402
from kadima import forecast_chain_data as F                              # noqa: E402
from kadima import market_session_gate as G                              # noqa: E402
from kadima.config import Index                                          # noqa: E402
from kadima.scrip_master import ScripMaster                              # noqa: E402
from kadima.session import SESSION                                       # noqa: E402

FAILS = []


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        FAILS.append(name)


index = Index('NIFTY', 'NSE', 'spot', 'NFO', 'NIFTY', 50, 1)
master = []
for strike in range(25000, 26550, 50):
    for side in ('CE', 'PE'):
        master.append(dict(name='NIFTY', exch_seg='NFO', instrumenttype='OPTIDX', expiry='02DEC2026',
                           strike=str(strike * 100), symbol='NIFTY02DEC2026' + str(strike) + side,
                           token=str(len(master) + 1)))


def run(script, minutes):
    """script(t) -> 'ok' | 'busy' | 'stale' for a poll at wall time t. Drives tick() at second 25
    of each listed minute. Returns (snapshot minutes saved, quote polls, skipped events)."""
    clock = {'t': None}
    st = SimpleNamespace(is_live_tick=True, last_updated=None, spot=25800.0,
                         chain=SimpleNamespace(index=index))
    engine = SimpleNamespace(states={'NIFTY': st}, scrips=ScripMaster(master))
    polls = {'n': 0}

    def low(**kwargs):
        polls['n'] += 1
        if script(clock['t']) == 'busy':
            raise TimeoutError('forecast_quote_budget_busy')
        tokens = kwargs['exchangeTokens']['NFO']
        return dict(status=True, data=dict(fetched=[dict(symbolToken=t, exchange='NFO', ltp=10,
                                                         opnInterest=5000, tradeVolume=100) for t in tokens]))

    def quote(**kwargs):                     # no FIFO fallback, as when the budget stays busy
        raise AssertionError('not used')
    quote._kadima_low_priority = low
    c = sqlite3.connect(':memory:')
    c.row_factory = sqlite3.Row
    c.executescript(F.SCHEMA)
    collector = F.Collector(engine, ('NIFTY',))
    logs = []

    def now():
        clock['t'] += timedelta(seconds=0.5)
        return clock['t']
    with patch.object(HF, 'conn', return_value=c), \
            patch.object(SESSION, 'api', SimpleNamespace(getMarketData=quote)), \
            patch.object(SESSION, '_stale', return_value=False), \
            patch.object(F, 'now_ist', now), \
            patch.object(G, 'read_json', return_value={'holidays': []}), \
            patch.object(G, 'validate_policy', side_effect=lambda p: p), \
            patch.object(collector.stop_event, 'wait', return_value=False), \
            patch.object(F.audit, 'log', side_effect=lambda e, **k: logs.append((e, k))):
        for hm in minutes:
            t = datetime(2026, 11, 30, hm[0], hm[1], 25, tzinfo=HF.IST)
            clock['t'] = t
            stale = script(t) == 'stale'
            st.last_updated = t - timedelta(seconds=45 if stale else 1)
            collector.tick(t)
            collector.tick(t + timedelta(seconds=5))         # a second loop in the same window
    saved = sorted({r[0][11:16] for r in c.execute('SELECT ts FROM chain_wide')})
    return saved, polls['n'], [k for e, k in logs if e == 'forecast_chain_cycle_skipped']


MIN = [(10, m) for m in range(25, 41)]

# 1. 30-Nov 10:30: budget busy for the whole 10:30 minute, free at 10:31
saved, polls, skips = run(lambda t: 'busy' if (t.hour, t.minute) == (10, 30) else 'ok', MIN)
check('busy 10:30 mark is made up at 10:31 (saved %s)' % saved, '10:31' in saved and '10:30' not in saved)
check('only one make-up after it succeeds (no 10:32/10:33 snapshot)', '10:32' not in saved and '10:33' not in saved)
check('normal marks unchanged: 10:25, 10:35, 10:40 saved', all(m in saved for m in ('10:25', '10:35', '10:40')))

# 2. 30-Nov 12:20: engine spot stale (>30 s) for the 12:20 minute
saved, polls, skips = run(lambda t: 'stale' if (t.hour, t.minute) == (12, 20) else 'ok', [(12, m) for m in range(20, 26)])
check('stale-spot 12:20 mark is made up at 12:21 (saved %s)' % saved, saved[:2] == ['12:21', '12:25'])

# 3. failure lasting longer than the make-up minutes: at most 3 make-ups, never past the next mark
saved, polls, skips = run(lambda t: 'busy' if (10, 30) <= (t.hour, t.minute) <= (10, 34) else 'ok', MIN)
check('make-ups stop at 10:33 and resume normally at 10:35 (saved %s)' % saved,
      '10:34' not in saved and '10:35' in saved and len([s for s in skips if s.get('makeup')]) == 3)

# 4. a day with no failure asks for the same quotes as before (one snapshot per mark)
saved, polls, skips = run(lambda t: 'ok', MIN)
check('no failure -> no extra snapshots: saved %s' % saved, saved == ['10:25', '10:30', '10:35', '10:40'] and not skips)

# 5. the 15:30 mark never gets a make-up (the closing EOD chain owns 15:30-15:40)
saved, polls, skips = run(lambda t: 'busy' if (t.hour, t.minute) == (15, 30) else 'ok', [(15, 30), (15, 31), (15, 32)])
check('no make-up for the 15:30 mark: saved %s' % saved, '15:31' not in saved and '15:32' not in saved)

print('ALL FORECAST AUTOFIX 20261201 TESTS PASS' if not FAILS else 'FAILED: %d' % len(FAILS))
sys.exit(1 if FAILS else 0)
