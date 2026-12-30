"""Replay one day's day path on COPIES of forecast.db / kadima.db (KADIMA_DATA_DIR = the copy dir):
actuals + reforecasts, stepping the clock every minute with no live engine (st=None).
Read-only on live data. Usage: KADIMA_DATA_DIR=<copy> python tools/replay_forecast_gap_20261230.py 2026-12-30"""
import json, sys
from datetime import date, datetime, timedelta
sys.path.insert(0, '.')
from kadima import audit
audit.log = lambda *a, **k: None
from kadima import hourly_forecast as HF, day_forecast as DF
from kadima.config import IST
D = date.fromisoformat(sys.argv[1] if len(sys.argv) > 1 else '2026-12-30'); d = D.isoformat(); TOKEN = '99926000'
db = HF.DB_PATH
c = DF.conn(db)
with c:
    c.execute("DELETE FROM day_forecast_revisions WHERE day=?", (d,))
    c.execute("UPDATE day_forecast_points SET actual=NULL, actual_source=NULL WHERE day=?", (d,))
    c.execute("UPDATE day_forecasts SET status='live', dir_hit=NULL, mae_pts=NULL, coverage=NULL, end_error_pts=NULL, "
              "actual_pct=NULL, actual_end=NULL, reasons=NULL, finalized_at=NULL WHERE day=?", (d,))
    c.execute("UPDATE hourly_forecasts SET status='done_replay' WHERE status='live'")
hf = HF.HourlyForecaster(None, db=db)
dfc = hf.day
t = datetime(D.year, D.month, D.day, 9, 20, 20, tzinfo=IST)
end = datetime(D.year, D.month, D.day, 15, 50, 0, tzinfo=IST)
while t <= end:
    for _ in range(3):
        dfc.tick('NIFTY', None, t, token=TOKEN)
    t += timedelta(minutes=1)
revs = DF.revisions(d, 'NIFTY', db)
pts = [dict(p) for p in c.execute("SELECT * FROM day_forecast_points WHERE day=? ORDER BY k", (d,))]
a = [p for p in pts if p['actual'] is not None and HF.verified(p)]
inf, late = [], []
for p in a:                                            # path in force when each candle printed
    cur = {q['k']: q['forecast'] for q in pts}
    for v in revs:
        if v['trigger_k'] < p['k']:
            for q in json.loads(v['points']):
                cur[q['k']] = q['forecast']
    e = abs(p['actual'] - cur[p['k']])
    inf.append(e)
    if p['ts'][11:16] >= '15:05':
        late.append(e)
r = c.execute("SELECT status, mae_pts FROM day_forecasts WHERE day=?", (d,)).fetchone()
print(json.dumps(dict(db=db, day_revisions=len(revs), last_rev=revs[-1]['trigger_ts'][11:16] if revs else None,
                      after_1345=[(v['kind'], v['trigger_ts'][11:16]) for v in revs if v['trigger_ts'][11:16] > '13:45'],
                      day_inforce_mae=round(sum(inf) / len(inf), 1) if inf else None,
                      day_inforce_over5=sum(x > 5 for x in inf), day_inforce_max=round(max(inf), 1) if inf else None,
                      after_1505_mae=round(sum(late) / len(late), 1) if late else None,
                      after_1505_max=round(max(late), 1) if late else None,
                      day_status=r['status'], day_mae_orig=r['mae_pts'])))
