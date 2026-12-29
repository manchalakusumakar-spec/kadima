"""Replay 29-Dec on COPIES of forecast.db / kadima.db: day path actuals + reforecasts and the 09:15
hourly slot, stepping the clock every 5 minutes with no live engine (st=None). Read-only on live data."""
import json, os, sys
from datetime import date, datetime, timedelta
sys.path.insert(0, '.')
from kadima import audit
audit.log = lambda *a, **k: None
from kadima import hourly_forecast as HF, day_forecast as DF, storage
from kadima.config import IST
D = date(2026, 12, 29); d = D.isoformat(); TOKEN = '99926000'
db = HF.DB_PATH
c = DF.conn(db)
with c:
    c.execute("DELETE FROM day_forecast_revisions WHERE day=?", (d,))
    c.execute("UPDATE day_forecast_points SET actual=NULL, actual_source=NULL WHERE day=?", (d,))
    c.execute("UPDATE day_forecasts SET status='live', dir_hit=NULL, mae_pts=NULL, coverage=NULL, end_error_pts=NULL, "
              "actual_pct=NULL, actual_end=NULL, reasons=NULL, finalized_at=NULL WHERE day=?", (d,))
    c.execute("DELETE FROM hourly_forecast_revisions WHERE day=? AND slot='09:15'", (d,))
    c.execute("UPDATE hourly_forecast_points SET actual=NULL, actual_source=NULL WHERE day=? AND slot='09:15'", (d,))
    c.execute("UPDATE hourly_forecasts SET status='live', dir_hit=NULL, mae_pts=NULL, coverage=NULL, end_error_pts=NULL, "
              "actual_pct=NULL, actual_end=NULL, finalized_at=NULL WHERE day=? AND slot='09:15'", (d,))
    c.execute("UPDATE hourly_forecasts SET status='done_replay' WHERE status='live' AND NOT (day=? AND slot='09:15')", (d,))
hf = HF.HourlyForecaster(None, db=db)
dfc = hf.day
t = datetime(2026, 12, 29, 9, 20, 20, tzinfo=IST)
end = datetime(2026, 12, 29, 15, 50, 0, tzinfo=IST)
while t <= end:
    for _ in range(3):
        dfc.tick('NIFTY', None, t, token=TOKEN)
    if t < datetime(2026, 12, 29, 10, 40, tzinfo=IST):
        hf.update_actuals('NIFTY', t, token=TOKEN, give_up=t >= datetime(2026, 12, 29, 10, 30, tzinfo=IST))
    t += timedelta(minutes=1)
revs = DF.revisions(d, 'NIFTY', db)
pts = [dict(p) for p in c.execute("SELECT * FROM day_forecast_points WHERE day=? ORDER BY k", (d,))]
act = DF.active_path(pts, revs)
a = [p for p in pts if p['actual'] is not None]
inf = []
for p in a:                                            # path in force when each candle printed
    cur = {q['k']: q['forecast'] for q in pts}
    for v in revs:
        if v['trigger_k'] < p['k']:
            for q in json.loads(v['points']):
                cur[q['k']] = q['forecast']
    inf.append(abs(p['actual'] - cur[p['k']]))
srcs = {}
for p in pts:
    srcs[p['actual_source']] = srcs.get(p['actual_source'], 0) + 1
r = c.execute("SELECT status, mae_pts FROM day_forecasts WHERE day=?", (d,)).fetchone()
h = c.execute("SELECT status, mae_pts, dir_hit FROM hourly_forecasts WHERE day=? AND slot='09:15'", (d,)).fetchone()
print(json.dumps(dict(day_revisions=len(revs), last_rev=revs[-1]['trigger_ts'][11:16] if revs else None,
                      kinds=[v['kind'] for v in revs], sources=srcs,
                      day_inforce_mae=round(sum(inf) / len(inf), 1) if inf else None,
                      day_inforce_over5=sum(x > 5 for x in inf), day_inforce_max=round(max(inf), 1) if inf else None,
                      day_status=r['status'], day_mae_orig=r['mae_pts'],
                      h0915=dict(h) if h else None)))
