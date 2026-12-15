import json, math, sys
D = json.load(open('/tmp/cc_dayflat/replay.json')); R = D['rows']
print('n', len(R), R[0]['day'], R[-1]['day'], 'live-rule FLAT', sum(r['dir'] == 'FLAT' for r in R))
h = len(R)//2; halves = (('all', R), ('H1', R[:h]), ('H2', R[h:]), ('last60', R[-60:]))
def ev(name, sig, thr=0.0):
    s = []
    for hn, rs in halves:
        calls = [(sig(r), r['actual']) for r in rs if sig(r) is not None and abs(sig(r)) > thr]
        right = sum((v > 0) == (a > 0) for v, a in calls)
        pts = sum((a if v > 0 else -a) for v, a in calls)
        s.append('%s %d/%d=%.0f%% edge%+.2f%%' % (hn, right, len(calls), 100*right/len(calls) if calls else 0, pts/len(calls) if calls else 0))
    print('%-22s thr %-5s ' % (name, thr) + ' | '.join(s))
for thr in (0, 0.02, 0.05, 0.1):
    ev('p_raw-0.5', lambda r: r['p_raw']-0.5, thr)
    ev('p_model-0.5', lambda r: r['p_model']-0.5, thr)
for thr in (0, 0.05, 0.1, 0.15):
    ev('analog_up-0.5', lambda r: (r['analog_up']-0.5) if r['analog_up'] is not None else None, thr)
for x in ('x_reg', 'x_tech', 'x_trend', 'x_analog', 'first', 'gap', 'prev'):
    for thr in (0, 0.5, 1.0):
        ev(x, lambda r, x=x: r[x], thr)
# correlation t-stats
def t(xs, ys):
    n = len(xs); mx = sum(xs)/n; my = sum(ys)/n
    sxy = sum((a-mx)*(b-my) for a, b in zip(xs, ys)); sxx = sum((a-mx)**2 for a in xs); syy = sum((b-my)**2 for b in ys)
    r = sxy/math.sqrt(sxx*syy) if sxx and syy else 0; return r, r*math.sqrt((n-2)/max(1e-9, 1-r*r))
for x in ('p_raw', 'p_model', 'analog_up', 'mean_end', 'x_reg', 'x_tech', 'x_trend', 'x_analog', 'first', 'gap', 'prev'):
    out = []
    for hn, rs in halves[:3]:
        pr = [(r[x], r['actual']) for r in rs if r[x] is not None]
        rr, tt = t([a for a, _ in pr], [b for _, b in pr]); out.append('%s r=%+.3f t=%+.2f' % (hn, rr, tt))
    print('corr %-10s ' % x + ' | '.join(out))
import statistics
print('abs actual median %.2f%%' % statistics.median(abs(r['actual']) for r in R))
