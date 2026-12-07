"""Offline test for the 07-Dec ATM-IV carry fix (no broker, no network).

07-Dec 11:15: the engine's option chain had last been polled 254 s before the slot was made, so
_read_live_inputs returned no ATM IV (it only trusts a chain polled in the last 60 s). The slot's
sigma fell back to realised volatility alone (0.00056 vs ~0.0008-0.0009 for the slots around it)
and its band was +-43 pts; the price left it within 10 minutes (coverage 0.25). 01-Dec 15:15 had
the same gap. A good IV read in the same session at most IV_CARRY_SEC ago is now carried over.

    KADIMA_DATA_DIR=$(mktemp -d) python3 tools/test_forecast_autofix_20261207.py
"""
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault('KADIMA_DATA_DIR', tempfile.mkdtemp())
sys.path.insert(0, '.')
from kadima import hourly_forecast as HF                                # noqa: E402
from kadima.config import IST                                         # noqa: E402

FAILS = []


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        FAILS.append(name)


def make_state(spot, ts, polled_ago):
    quotes = {('CE', 25800): SimpleNamespace(strike=25800, ltp=99.15, opt_type='CE'),
              ('PE', 25800): SimpleNamespace(strike=25800, ltp=97.0, opt_type='PE')}
    chain = SimpleNamespace(quotes=quotes, index=SimpleNamespace(strike_step=50, token='99926000'),
                            _last_poll=time.monotonic() - polled_ago)
    return SimpleNamespace(spot=spot, last_updated=ts, is_live_tick=True, chain=chain,
                           direction='CE', score=60.0)


class Eng:
    def __init__(self, st):
        self.states = {'NIFTY': st}

    def _dte(self, st):
        return 1.0


def main():
    at = lambda h, m, s=0, d=7: datetime(2026, 12, d, h, m, s, tzinfo=IST)   # noqa: E731
    db = os.path.join(os.environ['KADIMA_DATA_DIR'], 'fix1207.db')

    # 11:13:04 - chain fresh: IV read normally
    st = make_state(25781.5, at(11, 13, 3), polled_ago=10)
    hf = HF.HourlyForecaster(Eng(st), db=db)
    iv_good = hf._read_live_inputs(st, at(11, 13, 4))[1]
    check('fresh chain gives an ATM IV', iv_good is not None and 5 < iv_good < 40)

    # 11:15:04 - same state object, chain last polled 254 s ago (07-Dec 11:15 case)
    st.chain._last_poll = time.monotonic() - 254
    st.last_updated, st.spot = at(11, 15, 3), 25779.7
    spot, iv, _, _ = hf._read_live_inputs(st, at(11, 15, 4))
    check('spot still fresh at the slot', spot == 25779.7)
    check('stale chain at the slot reuses the IV read 2 min earlier (was None)', iv == iv_good)

    # the carry is bounded: 6 min after the last good read -> no IV, exactly as before
    st.last_updated = at(11, 19, 3)
    check('no IV carried past IV_CARRY_SEC', hf._read_live_inputs(st, at(11, 19, 4))[1] is None)

    # never across sessions
    st.last_updated = at(9, 15, 3, d=8)
    check('no IV carried into the next session', hf._read_live_inputs(st, at(9, 15, 4, d=8))[1] is None)

    # stale spot: no carried IV (the late path ignores IV anyway)
    hf2 = HF.HourlyForecaster(Eng(st), db=db)
    st.chain._last_poll = time.monotonic() - 5
    st.last_updated = at(12, 0, 3)
    hf2._read_live_inputs(st, at(12, 0, 4))
    st.chain._last_poll = time.monotonic() - 200
    st.last_updated = at(12, 0, 0)
    out = hf2._read_live_inputs(st, at(12, 2, 0))
    check('stale spot -> no spot and no carried IV', out[0] is None and out[1] is None)

    # a fresh chain always wins over the carried value
    st.chain._last_poll = time.monotonic() - 5
    st.last_updated = at(12, 3, 0)
    for q in st.chain.quotes.values():
        q.ltp = q.ltp * 1.3
    iv_new = hf2._read_live_inputs(st, at(12, 3, 1))[1]
    check('fresh chain read replaces the carried IV', iv_new is not None and iv_new > iv_good)

    # one forecaster serving two indices keeps their IVs apart
    other = make_state(25781.5, at(11, 15, 3), polled_ago=254)
    check('IV is carried per index, never from another index',
          hf._read_live_inputs(other, at(11, 15, 4))[1] is None)

    print(f'\n{len(FAILS)} failure(s)')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
