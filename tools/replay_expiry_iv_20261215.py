"""Replay for the 15-Dec expiry-day IV fix: re-make the 10:15-15:15 NIFTY slots of expiry days with the
ATM IV solved the old way (engine 0.5-day floor) and the new way, other inputs equal (no Shield).
Read-only on COPIES: /tmp/fcq_copy/{forecast,kadima}.db.  usage: python tools/replay_expiry_iv_20261215.py <tree> 2026-12-01,2026-12-08,2026-12-15
"""
import sqlite3, json, sys
from datetime import datetime, timedelta
TREE = sys.argv[1]
sys.path.insert(0, TREE)
from kadima import audit; audit.log = lambda *a, **k: None
from kadima import hourly_forecast_model as M
from kadima import hourly_forecast as HF
from kadima.greeks import implied_vol_and_greeks
from kadima.config import IST
F = sqlite3.connect('file:/tmp/fcq_copy/forecast.db?mode=ro', uri=True)
K = sqlite3.connect('file:/tmp/fcq_copy/kadima.db?mode=ro', uri=True)
params = json.loads(F.execute("select params from hourly_forecast_model where index_name='NIFTY'").fetchone()[0])
rows = {}
try:
    for s, o, h, l, c in F.execute("select start_ts,open,high,low,close from history_candles where token='99926000' order by start_ts"):
        rows[s[:16]] = (s, o, h, l, c)
except Exception as e: print('no history_candles', e)
for s, o, h, l, c in K.execute("select start_ts,open,high,low,close from candles where token='99926000' and interval=5 and start_ts>='2026-11-01' order by start_ts"):
    if s[11:16] < '15:30': rows[s[:16]] = (s, o, h, l, c)
R = []
for s, o, h, l, c in sorted(rows.values()):
    d = datetime.fromisoformat(s); R.append((d if d.tzinfo else d.replace(tzinfo=IST), o, h, l, c))
days = [d for d in M.build_days(R) if sum(c is not None for c in d.closes) >= 60]
idx = {str(d.day): j for j, d in enumerate(days)}
def atm_iv(day, ts_s, dte):
    r = F.execute("select max(ts) from chain_wide where index_name='NIFTY' and ts<=? and ts>=?", (ts_s, day + 'T09:00')).fetchone()[0]
    if not r: return None, None
    q = F.execute("select expiry,strike,opt_type,ltp,spot from chain_wide where index_name='NIFTY' and ts=?", (r,)).fetchall()
    def ek(e):
        for f in ('%d%b%Y', '%Y-%m-%d', '%d-%b-%Y'):
            try: return datetime.strptime(e, f).date()
            except Exception: pass
        return None
    exps = sorted({ek(x[0]) for x in q if ek(x[0])}); near = exps[0] if exps else None
    if str(near) != day: return None, ('not_expiry', str(near))
    spot = q[0][4]; atm = round(spot / 50) * 50
    now = datetime.fromisoformat(ts_s)
    out = {}
    for lab, dd in (('old', dte), ('new', HF.expiry_day_iv_days(dte, now))):
        ivs = [implied_vol_and_greeks(spot, k, l, dd, ot)[0] for e, k, ot, l, sp in q if ek(e) == near and k == atm and l]
        ivs = [v for v in ivs if v is not None]
        out[lab] = sum(ivs) / len(ivs) if ivs else None
    return out, r
tot = {'old': [], 'new': []}
for day in sys.argv[2].split(','):
    di = idx.get(day)
    if di is None: print(day, 'no candles'); continue
    sub = days[max(0, di - 120):di + 1]; dj = len(sub) - 1; d = sub[-1]; tod = M.tod_profile(sub[:-1])
    for slot, inp, anchor in F.execute("select slot,inputs,anchor from hourly_forecasts where day=? and index_name='NIFTY' and slot>='10:15' order by slot", (day,)):
        h, m = map(int, slot.split(':')); s_ = (h, m)
        e_ = [e for s2, e in M.SLOTS if s2 == s_][0]
        i, n = M.bar_index(s_), M.slot_steps(s_, e_)
        act = [d.closes[i + k] if i + k < len(d.closes) else None for k in range(n)]
        live = json.loads(inp or '{}')
        ivs, src = atm_iv(day, f"{day}T{slot}:05+05:30", 0.5)
        if ivs is None: print(day, slot, 'skip', src); continue
        line = [day, slot, 'liveSigIV', live.get('sigma_iv') and round(live['sigma_iv'], 5)]
        for lab in ('old', 'new'):
            fc = M.make_forecast(sub, dj, i, n, anchor, as_of=d.day, tod=tod, params=params, atm_iv=ivs[lab], oi=live.get('oi_features'))
            if fc is None: line += [lab, 'none']; continue
            sc = M.score(fc.points, fc.anchor, act, fc.direction, fc.sigma, fc.inputs['sd'][-1])
            U, L, y = fc.points[-1][2], fc.points[-1][3], act[-1]
            endin = y is not None and L <= y <= U
            tot[lab].append((sc['coverage'], sc['mae_pts'], (U - L) / 2, endin, sc['dir_hit']))
            line += [lab, 'iv', ivs[lab] and round(ivs[lab], 1), 'sIV', fc.inputs['sigma_iv'] and round(fc.inputs['sigma_iv'], 5), 'band', round((U - L) / 2, 1), 'cov', sc['coverage'], 'endIn', endin, 'hit', sc['dir_hit']]
        print(*line)
for lab, v in tot.items():
    n = len(v)
    if n: print('TOTAL', lab, 'n', n, 'cov', round(sum(x[0] for x in v) / n, 3), 'mae', round(sum(x[1] for x in v) / n, 1), 'band', round(sum(x[2] for x in v) / n, 1), 'endIn', sum(x[3] for x in v), 'hits', sum(x[4] or 0 for x in v))
