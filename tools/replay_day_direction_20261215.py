"""Read-only day-direction replay: NIFTY day forecast made at 09:20 (k=1) for every past session.
Sources opened mode=ro; imports only the pure model module; writes only /tmp/cc_dayflat/."""
import sys, json, sqlite3, importlib.util, os, math
from datetime import datetime, timedelta, date
sys.dont_write_bytecode = True
CODE = sys.argv[1] if len(sys.argv) > 1 else '/home/ubuntu/kadima-py'
spec = importlib.util.spec_from_file_location('hfm', os.path.join(CODE, 'kadima/hourly_forecast_model.py'))
M = importlib.util.module_from_spec(spec); sys.modules['hfm'] = M; spec.loader.exec_module(M)
TOK = '99926000'
f = sqlite3.connect('file:/var/lib/kadima/forecast.db?mode=ro', uri=True)
k = sqlite3.connect('file:/var/lib/kadima/kadima.db?mode=ro', uri=True)
params = json.loads(f.execute("select params from hourly_forecast_model where index_name='NIFTY'").fetchone()[0])
merged = {}
for r in f.execute('select start_ts,open,high,low,close from history_candles where token=?', (TOK,)): merged[r[0]] = r[1:]
for r in k.execute("select start_ts,open,high,low,close from candles where token=? and interval=5 and closed=1", (TOK,)): merged[r[0]] = r[1:]
def dt(s): return datetime.fromisoformat(s).replace(tzinfo=None)
rows = []
for ts in sorted(merged):
    o, h, lo, c = merged[ts]; rows.append((dt(ts), o, h, lo, c))
# same junk-print filter as hourly_forecast._sanitize
out, ranges, prev = [], [], None
for start, o, h, lo, c in rows:
    if any(x is None for x in (o, h, lo, c)): out.append((start, o, h, lo, c)); prev = None; continue
    last = sorted(ranges[-12:]); med = last[len(last)//2] if last else 0.0; lim = max(40.0, 4.0*med)
    if prev is not None and prev[0].date() == start.date() and abs(o - prev[1]) > lim: o = prev[1]
    top, bot = max(o, c), min(o, c); h = min(max(h, top), top+lim); lo = max(min(lo, bot), bot-lim)
    out.append((start, o, h, lo, c)); ranges.append(h-lo); prev = (start, c)
rows = out
alldays = M.build_days(rows)
full = [d for d in alldays if all(x is not None for x in d.closes) and d.day.weekday() < 5]
print('sessions', len(alldays), 'full', len(full), full[0].day, full[-1].day, file=sys.stderr)
os.makedirs('/tmp/cc_dayflat', exist_ok=True)
res = []
def sf(fn):
    try: return fn()
    except Exception: return None
idx = {r[0]: i for i, r in enumerate(rows)}
starts = [r[0] for r in rows]
import bisect
for d in full:
    if d.day < full[0].day + timedelta(days=45): continue
    t = datetime(d.day.year, d.day.month, d.day.day, 9, 20)
    lo_i = bisect.bisect_left(starts, t - timedelta(days=90)); hi_i = bisect.bisect_left(starts, t)
    days = M.build_days(rows[lo_i:hi_i], fill_before=d.day)
    if not days or days[-1].day != d.day: continue
    di = len(days) - 1
    anchor = d.closes[0]
    try:
        fc = M.make_forecast(days, di, 1, M.BARS_PER_DAY - 1, anchor, as_of=d.day, tod=M.tod_profile(days[:di]), params=params)
    except Exception as e:
        print('err', d.day, e, file=sys.stderr); continue
    if fc is None: continue
    i = fc.inputs
    pd = days[di-1] if di >= 1 else None
    res.append(dict(day=d.day.isoformat(), p=fc.prob_up, dir=fc.direction, p_raw=i['p_raw'], p_model=i['p_model'],
        analog_up=i.get('analog_up'), analog_used=i.get('analog_used'), mean_end=i['mean'][-1], sd_end=i['sd_end'],
        **{x: i[x] for x in ('x_reg', 'x_analog', 'x_tech', 'x_trend', 'x_oi', 'x_day')},
        gap=sf(lambda: (d.opens[0]/[c for c in pd.closes if c][-1]-1)*100),
        first=sf(lambda: (d.closes[0]/d.opens[0]-1)*100), prev=sf(lambda: ([c for c in pd.closes if c][-1]/[c for c in pd.closes if c][0]-1)*100),
        actual=(d.closes[-1]/anchor-1)*100))
json.dump(dict(params=params, rows=res), open('/tmp/cc_dayflat/replay.json', 'w'))
print('done', len(res), file=sys.stderr)
