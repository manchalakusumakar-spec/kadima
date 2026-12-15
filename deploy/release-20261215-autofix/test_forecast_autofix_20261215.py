"""Offline test for the 15-Dec expiry-day ATM-IV fix (no broker, no network).

15-Dec (NIFTY weekly expiry): the engine's _dte() is floored at 0.5 day, so the forecast solved
the expiring ATM option's IV as if half a day were left all session. The IV it read sank through
the afternoon (slot sigma_iv 0.00116 at 10:15 -> 0.00035 at 14:15) and at 15:15 fell below the
model's 3% floor, so the slot had no IV at all (01-Dec and 08-Dec 15:15 the same). The forecast's
IV read now scales the half day by the share of the session still left. Engine _dte() unchanged.

    KADIMA_DATA_DIR=$(mktemp -d) python3 tools/test_forecast_autofix_20261215.py
"""
import os
import sys
import tempfile
import time
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault('KADIMA_DATA_DIR', tempfile.mkdtemp())
sys.path.insert(0, '.')
from kadima import hourly_forecast as HF                                # noqa: E402
from kadima import hourly_forecast_model as M                           # noqa: E402
from kadima.greeks import bs_price                                     # noqa: E402
from kadima.config import IST                                         # noqa: E402

FAILS = []
TRUE_VOL = 0.12          # 12% annualised: a normal NIFTY ATM IV


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        FAILS.append(name)


def state(spot, ts, true_days):
    """ATM 25950 CE/PE priced at TRUE_VOL with the real time left (true_days)."""
    q = {}
    for ot in ('CE', 'PE'):
        q[(ot, 25950)] = SimpleNamespace(strike=25950, opt_type=ot,
                                         ltp=round(bs_price(spot, 25950, true_days, TRUE_VOL, ot), 2))
    chain = SimpleNamespace(quotes=q, index=SimpleNamespace(strike_step=50, token='99926000'),
                            _last_poll=time.monotonic() - 5)
    return SimpleNamespace(spot=spot, last_updated=ts, is_live_tick=True, chain=chain,
                           direction=None, score=None)


class Eng:
    def __init__(self, dte):
        self.dte = dte

    def _dte(self, st):
        return self.dte


def read_iv(dte, h, m, true_days, spot=25950.0, d=15):
    now = datetime(2026, 12, d, h, m, 4, tzinfo=IST)
    st = state(spot, now, true_days)
    hf = HF.HourlyForecaster(Eng(dte), db=os.path.join(os.environ['KADIMA_DATA_DIR'], 'f1215.db'))
    return hf._read_live_inputs(st, now)[1]


def main():
    # expiry day: engine says 0.5 all day; real time left shrinks with the session
    for h, m in ((10, 15), (12, 15), (14, 15), (15, 15)):
        left = (15 * 60 + 30) - (h * 60 + m)
        true_days = 0.5 * left / 375
        iv = read_iv(0.5, h, m, true_days)
        check(f'expiry day {h:02d}:{m:02d}: ATM IV ~12% (got {iv and round(iv, 2)})',
              iv is not None and 10.5 < iv < 13.5)
        check(f'expiry day {h:02d}:{m:02d}: the model keeps it (sigma_iv not None)',
              M.iv_sigma(iv) is not None)

    # not expiry day: the engine's days are used exactly as before
    iv = read_iv(1.5, 14, 15, 1.5, d=14)
    check(f'non-expiry day unchanged (got {iv and round(iv, 2)})', iv is not None and 11.5 < iv < 12.5)
    check('helper leaves days > 0.5 alone', HF.expiry_day_iv_days(2.5, datetime(2026, 12, 15, 14, 15, tzinfo=IST)) == 2.5)
    check('helper keeps 0.5 at 09:15', abs(HF.expiry_day_iv_days(0.5, datetime(2026, 12, 15, 9, 15, tzinfo=IST)) - 0.5) < 1e-9)
    check('helper floors at 5 min left after the close',
          abs(HF.expiry_day_iv_days(0.5, datetime(2026, 12, 15, 15, 40, tzinfo=IST)) - 0.5 * 5 / 375) < 1e-9)
    check('helper tolerates None', HF.expiry_day_iv_days(None, datetime(2026, 12, 15, 14, 15, tzinfo=IST)) is None)

    print('FAILED: %d' % len(FAILS) if FAILS else 'ALL PASS')
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    main()
