"""Forecast-only wide/EOD chains, collected opportunistically in a sibling thread.

Reuses the engine master, spot and authenticated SDK instance. Never logs in,
never changes an OptionChain, and never queues ahead of normal quote work.
"""
from datetime import datetime, time as clock, timedelta
import math
import threading

from . import audit
from .config import IST
from .utils import now_ist

# Reasons rate_limiter's low-priority poll gives when the shared quote budget is in use.
BUSY_REASONS=('forecast_foreground_quote_active','forecast_quote_budget_busy')
BUSY_RETRY_SEC=0.25
# 02 Nov: the engine's own quotes keep the budget busy all session, so idle capacity never
# appears and chain_wide/chain_eod stayed empty 27 Oct-02 Nov (76 skips a day). After this many
# seconds of busy retries, take ONE fair FIFO turn through the normal budgeted quote wrapper.
FIFO_FALLBACK_AFTER_SEC=6.0
FIFO_FALLBACK_MIN_LEFT_SEC=14.0  # never queue when the FIFO wait could overrun the window
# 09 Nov: the closing (EOD) chain is ~460 contracts = 10 quote calls, each taking a fair FIFO turn
# behind trading quotes. The old 15:30-15:32 window was too short: 'quote_budget_busy_until_deadline'
# at 15:32:00 on 03, 05 and 09 Nov (the good days finished at 15:31:45, 15 s from the deadline), so
# chain_eod had no rows and the next morning lost its previous-day OI inputs. The market is closed
# in this window, so the longer wait only delays forecast work, never a trading quote.
EOD_START=clock(15,30)
EOD_END=clock(15,40)
# 01 Dec: a 5-minute wide snapshot that failed ('quote_budget_busy_until_deadline' or
# 'fresh_engine_spot_unavailable') was simply lost: 5 of 75 on 26 Nov, 3 on 27 Nov, 5 on 30 Nov,
# so the next slot/reforecast read option-chain data up to 10 minutes old. A failed mark now gets
# make-up attempts in the following minutes (same 20-40 s window, own 59 s deadline), never past
# the next 5-minute mark. A make-up runs only after a failure, so on a day with no failures the
# quote load is unchanged, and a make-up never exceeds what one normal snapshot asks for.
WIDE_MAKEUP_MINUTES=(1,2,3)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS chain_wide (
 index_name TEXT NOT NULL, ts TEXT NOT NULL, expiry TEXT NOT NULL,
 strike REAL NOT NULL, opt_type TEXT NOT NULL, ltp REAL NOT NULL,
 oi INTEGER NOT NULL, volume INTEGER NOT NULL, iv REAL, spot REAL NOT NULL,
 PRIMARY KEY(index_name,ts,strike,opt_type));
CREATE INDEX IF NOT EXISTS chain_wide_time ON chain_wide(index_name,ts);
CREATE TABLE IF NOT EXISTS chain_eod (
 index_name TEXT NOT NULL, day TEXT NOT NULL, expiry TEXT NOT NULL,
 strike REAL NOT NULL, opt_type TEXT NOT NULL, ltp REAL NOT NULL,
 oi INTEGER NOT NULL, oi_change INTEGER, volume INTEGER NOT NULL, spot REAL NOT NULL,
 PRIMARY KEY(index_name,day,expiry,strike,opt_type));
CREATE TABLE IF NOT EXISTS bhav_options (
 index_name TEXT NOT NULL, day TEXT NOT NULL, expiry TEXT NOT NULL,
 strike REAL NOT NULL, opt_type TEXT NOT NULL, close REAL NOT NULL,
 settle REAL, oi INTEGER NOT NULL, oi_change INTEGER, contracts INTEGER,
 PRIMARY KEY(index_name,day,expiry,strike,opt_type));
CREATE TABLE IF NOT EXISTS nightly_status (
 step TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
 rows_saved INTEGER NOT NULL, checked_at TEXT NOT NULL, detail TEXT NOT NULL,
 PRIMARY KEY(step,day));
'''


def aggregate(rows):
    ce = [r for r in rows if r['opt_type']=='CE' and r['oi']>0]
    pe = [r for r in rows if r['opt_type']=='PE' and r['oi']>0]
    if not ce or not pe:
        return None
    sce,spe = sum(r['oi'] for r in ce),sum(r['oi'] for r in pe)
    return dict(pcr=spe/sce,ce_wall=max(ce,key=lambda r:r['oi'])['strike'],
                pe_wall=max(pe,key=lambda r:r['oi'])['strike'],ce_oi=sce,pe_oi=spe)


def wide_at(c, name, point):
    # Strictly before the decision: a sample labelled t0 is not input to t0.
    row=c.execute('SELECT ts FROM chain_wide WHERE index_name=? AND ts<? ORDER BY ts DESC LIMIT 1',
                  (name,point.isoformat())).fetchone()
    if not row or not 0 < (point-datetime.fromisoformat(row['ts'])).total_seconds() <= 300:
        return []
    return [dict(r) for r in c.execute('SELECT * FROM chain_wide WHERE index_name=? AND ts=?', (name,row['ts']))]


def max_pain(rows):
    if not rows:
        return None
    strikes=sorted({r['strike'] for r in rows})
    return min(strikes,key=lambda settlement:sum(r['oi'] *
        (max(0,settlement-r['strike']) if r['opt_type']=='CE' else max(0,r['strike']-settlement)) for r in rows))


# 09 Nov: the live PCR and OI walls come from the 5-minute wide snapshot (nearest expiry, ATM
# +-15 strikes), but the previous-day values were taken over EVERY strike of the EOD chain. On
# 06 Nov the all-strike PCR was 1.79 against 0.81 over the same +-15 strikes, so the hourly model
# read 'PCR collapsed since yesterday' (prev_day_pcr vote -1) all of 09 Nov, and the deep-OTM
# 23500 PE wall made prev_day_pe_wall +1. Compare like with like: the same strike range around
# that session's closing spot.
PREV_DAY_STRIKES=15


def _near(rows,spot,step):
    if not spot or not math.isfinite(spot) or spot<=0:return []
    atm=round(spot/step)*step
    return [r for r in rows if abs(r['strike']-atm)<=PREV_DAY_STRIKES*step]


def _closing_spot(c,name,day):
    for sql in ('SELECT spot FROM chain_eod WHERE index_name=? AND day=? LIMIT 1',
                'SELECT spot FROM chain_wide WHERE index_name=? AND substr(ts,1,10)=? ORDER BY ts DESC LIMIT 1'):
        row=c.execute(sql,(name,day)).fetchone()
        if row and row[0]:return float(row[0])
    return None


def previous_chain(c,name,t0,step=50):
    """Latest observed prior session, preferring official bhavcopy for that day.

    Never jump back to an older official day when a newer broker EOD exists.
    ISO expiry ordering selects the nearest nonexpired expiry for that session.
    """
    cutoff=t0.astimezone(IST).date().isoformat()
    from . import market_session_gate
    try:
        policy=market_session_gate.validate_policy(market_session_gate.read_json(market_session_gate.POLICY))
        holidays=set(policy['holidays'])
    except (OSError,ValueError):
        return None  # cannot label an older observed date the previous session
    day=t0.astimezone(IST).date()-timedelta(days=1)
    while day.weekday()>=5 or day.isoformat() in holidays:
        day-=timedelta(days=1)
    day=day.isoformat()
    for table in ('bhav_options','chain_eod'):
        row=c.execute(f'SELECT MIN(expiry) FROM {table} WHERE index_name=? AND day=? AND expiry>=?', (name,day,cutoff)).fetchone()
        if row[0]:
            rows=[dict(r) for r in c.execute(f'SELECT strike,opt_type,oi FROM {table} WHERE index_name=? AND day=? AND expiry=?', (name,day,row[0]))]
            result=aggregate(_near(rows,_closing_spot(c,name,day),step or 50))
            if result:return dict(result,day=day,source=table)
    return None


def extra_features(c,name,t0,step):
    out={}
    previous=previous_chain(c,name,t0,step)
    if previous:
        out.update(prev_day_pcr=previous['pcr'],prev_day_ce_wall=previous['ce_wall'],
                   prev_day_pe_wall=previous['pe_wall'],prev_day=previous['day'],prev_day_source=previous['source'])
    latest=wide_at(c,name,t0)
    if latest:
        out['max_pain']=max_pain(latest)
        old=wide_at(c,name,t0-timedelta(minutes=30))
        # Compare exactly matching expiry/strike/side identities in the current
        # ATM +/-15 window. A rolling ladder or expiry switch must not fake OI.
        current={(r['expiry'],r['strike'],r['opt_type']):r for r in latest}
        before={(r['expiry'],r['strike'],r['opt_type']):r for r in old}
        if current and current.keys()==before.keys():
            atm=round(latest[0]['spot']/step)*step
            changes={side:sum(r['oi']-before[k]['oi'] for k,r in current.items()
                            if r['opt_type']==side and abs(r['strike']-atm)<=15*step) for side in ('CE','PE')}
            total=sum(r['oi'] for r in old)
            if total>0:
                out.update(oi_build=(changes['PE']-changes['CE'])/total,
                           ce_oi_build=changes['CE'],pe_oi_build=changes['PE'])
    return out


def prune_wide(c):
    with c:
        for name, in c.execute('SELECT DISTINCT index_name FROM chain_wide').fetchall():
            days=[r[0] for r in c.execute('SELECT DISTINCT substr(ts,1,10) FROM chain_wide WHERE index_name=? ORDER BY 1 DESC LIMIT 60', (name,))]
            if len(days)==60:
                c.execute('DELETE FROM chain_wide WHERE index_name=? AND substr(ts,1,10)<?', (name,days[-1]))


def contracts(master,index,day,spot,eod=False):
    rows=[]
    for r in master._options_for(index):
        try:
            expiry=datetime.strptime(r['expiry'],'%d%b%Y').date()
            strike=float(r['strike'])/100
            side=r['symbol'][-2:]
        except (KeyError,ValueError,TypeError):continue
        if expiry>=day and side in ('CE','PE') and math.isfinite(strike) and strike>0:
            rows.append(dict(token=str(r['token']),expiry=expiry.isoformat(),strike=strike,opt_type=side))
    expiries=sorted({r['expiry'] for r in rows})[:2 if eod else 1]
    atm=round(spot/index.strike_step)*index.strike_step
    return [r for r in rows if r['expiry'] in expiries and
            (eod or abs(r['strike']-atm)<=15*index.strike_step)]


class Collector:
    def __init__(self,engine,indices,db=None):
        self.engine,self.indices,self.db=engine,indices,db
        self.stop_event=threading.Event()
        self.thread=None
        self.attempted=set()
        self.failed_wide=set()
        self.pruned=None

    def start(self):
        self.thread=threading.Thread(target=self.run,daemon=True,name='forecast-chain-data')
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        # SDK HTTP may still finish; this is an isolated read-only data request.
        if self.thread:self.thread.join(timeout=1)

    def run(self):
        while not self.stop_event.is_set():
            try:self.tick(now_ist())
            except Exception as exc:
                audit.log('forecast_chain_cycle_skipped',error_type=type(exc).__name__)
            self.stop_event.wait(5)

    def tick(self,now):
        from . import hourly_forecast as HF,market_session_gate
        local=now.astimezone(IST)
        if local.weekday()>=5:return
        policy=market_session_gate.validate_policy(market_session_gate.read_json(market_session_gate.POLICY))
        if local.date().isoformat() in policy['holidays']:return
        day=local.date().isoformat()
        self.attempted={x for x in self.attempted if x[0]==day}
        if clock(15,35)<=local.time().replace(tzinfo=None) and self.pruned!=day:
            prune_wide(HF.conn(self.db));self.pruned=day
        minute=local.replace(second=0,microsecond=0)
        in_window=20<=local.second<40
        wide=(clock(9,15)<=minute.time().replace(tzinfo=None)<=clock(15,30) and
              minute.minute%5==0 and in_window)
        eod=EOD_START<=local.time().replace(tzinfo=None)<EOD_END
        self.failed_wide={x for x in getattr(self,'failed_wide',set()) if x[0]==day}
        for name in self.indices:
            mark=minute-timedelta(minutes=minute.minute%5)
            makeup=(in_window and minute.minute%5 in WIDE_MAKEUP_MINUTES and mark.time().replace(tzinfo=None)<clock(15,30) and
                    (day,name,mark.isoformat()) in self.failed_wide)
            for kind,do in (('wide',wide or makeup),('eod',eod)):
                key=(day,name,kind,minute.isoformat() if kind=='wide' else day)
                if not do or key in self.attempted:continue
                self.attempted.add(key)
                deadline=minute+timedelta(seconds=59) if kind=='wide' else local.replace(hour=EOD_END.hour,minute=EOD_END.minute,second=0,microsecond=0)
                try:
                    self.collect(name,local,deadline,kind=='eod')
                    if kind=='wide' and makeup:
                        self.failed_wide.discard((day,name,mark.isoformat()))
                        audit.log('forecast_chain_makeup_saved',index=name,mark=mark.isoformat())
                except Exception as exc:
                    if kind=='wide':self.failed_wide.add((day,name,mark.isoformat()))
                    audit.log('forecast_chain_cycle_skipped',index=name,kind=kind,error_type=type(exc).__name__,
                              error=str(exc)[:80],makeup=bool(kind=='wide' and makeup))

    def _poll_when_idle(self,poll,deadline,fallback=None,**kwargs):
        """Low-priority poll, retried while the shared quote budget is busy, until the deadline.

        27 Oct: the poll was tried once per 5-minute mark and a busy budget (engine quotes run
        almost continuously) skipped the whole cycle, so chain_wide/chain_eod never got a row
        since 21 Oct. Retrying only re-asks for idle capacity: foreground quotes still always win.

        02 Nov: idle capacity never appears on the live engine, so retrying alone still skipped
        every cycle. When `fallback` is the budgeted SDK wrapper (rate_limiter.protect_quote_api),
        one call goes through its FIFO queue after FIFO_FALLBACK_AFTER_SEC of busy retries: it
        waits its turn behind queued trading quotes and consumes one normal 1.1 s budget slot.
        Never the raw SDK, never ahead of the queue.
        """
        start=now_ist()
        while True:
            try:
                return poll(**kwargs)
            except TimeoutError as exc:
                if str(exc) not in BUSY_REASONS:
                    raise
            now=now_ist()
            if now>=deadline:
                raise TimeoutError('quote_budget_busy_until_deadline')
            if (fallback is not None and getattr(fallback,'_kadima_budgeted',False) and
                    (now-start).total_seconds()>=FIFO_FALLBACK_AFTER_SEC and
                    (deadline-now).total_seconds()>=FIFO_FALLBACK_MIN_LEFT_SEC):
                return fallback(**kwargs)
            if self.stop_event.wait(BUSY_RETRY_SEC):
                raise TimeoutError('quote_budget_busy_until_deadline')

    def collect(self,name,now,deadline,eod):
        from . import hourly_forecast as HF
        from .session import SESSION
        from .rate_limiter import SHARED_QUOTE
        st=self.engine.states.get(name)
        if (st is None or not st.is_live_tick or st.last_updated is None or not st.spot or
                not math.isfinite(st.spot) or not 0 <= (now-st.last_updated).total_seconds()<=30):
            raise ValueError('fresh_engine_spot_unavailable')
        api=SESSION.api
        poll=getattr(getattr(api,'getMarketData',None),'_kadima_low_priority',None)
        budgeted=getattr(api,'getMarketData',None)
        if not getattr(budgeted,'_kadima_budgeted',False):budgeted=None
        if poll is None or SESSION._lock.locked() or SESSION._stale():
            raise ValueError('existing_authenticated_budgeted_session_unavailable')
        requested=contracts(self.engine.scrips,st.chain.index,now.date(),st.spot,eod)
        if not requested:raise ValueError('master_contracts_unavailable')
        spot=st.spot
        fetched={}
        calls=0
        for offset in range(0,len(requested),50):
            if self.stop_event.is_set() or now_ist()>=deadline:
                raise TimeoutError('snapshot_deadline')
            batch=requested[offset:offset+50]
            response=self._poll_when_idle(poll,deadline,fallback=budgeted,mode='FULL',
                                          exchangeTokens={st.chain.index.opt_exchange:[r['token'] for r in batch]})
            calls+=1
            if not isinstance(response,dict) or response.get('status') is not True:
                raise ValueError('quote_response_unavailable')
            got=(response.get('data') or {}).get('fetched',[])
            wanted={r['token'] for r in batch}
            for r in got:
                token=str(r.get('symbolToken'))
                if token not in wanted or token in fetched or r.get('exchange',st.chain.index.opt_exchange)!=st.chain.index.opt_exchange:
                    raise ValueError('quote_identity_mismatch')
                values=(float(r['ltp']),float(r['opnInterest']),float(r['tradeVolume']))
                if not all(math.isfinite(x) and x>=0 for x in values) or not values[1].is_integer() or not values[2].is_integer():
                    raise ValueError('invalid_quote_values')
                fetched[token]=values
            if not wanted.issubset(fetched):raise ValueError('incomplete_quote_batch')
            if offset+50<len(requested) and self.stop_event.wait(SHARED_QUOTE.interval*2.05):
                raise TimeoutError('collector_stopped')
        stamp=now_ist()
        if stamp>=deadline:raise TimeoutError('snapshot_finished_late')
        c=HF.conn(self.db)
        with c:
            if eod:
                day=stamp.date().isoformat()
                previous=c.execute('SELECT MAX(day) FROM chain_eod WHERE index_name=? AND day<?',(name,day)).fetchone()[0]
                old={(r['expiry'],r['strike'],r['opt_type']):r['oi'] for r in c.execute('SELECT expiry,strike,opt_type,oi FROM chain_eod WHERE index_name=? AND day=?',(name,previous))}
                rows=[]
                for r in requested:
                    ltp,oi,volume=fetched[r['token']]
                    prior=old.get((r['expiry'],r['strike'],r['opt_type']))
                    rows.append((name,day,r['expiry'],r['strike'],r['opt_type'],ltp,int(oi),None if prior is None else int(oi)-prior,int(volume),spot))
                c.executemany('INSERT OR IGNORE INTO chain_eod VALUES (?,?,?,?,?,?,?,?,?,?)',rows)
            else:
                c.executemany('INSERT OR IGNORE INTO chain_wide VALUES (?,?,?,?,?,?,?,?,?,?)',
                    [(name,stamp.isoformat(),r['expiry'],r['strike'],r['opt_type'],fetched[r['token']][0],int(fetched[r['token']][1]),int(fetched[r['token']][2]),None,spot) for r in requested])
        audit.log('forecast_chain_saved',index=name,kind='eod' if eod else 'wide',rows=len(requested),quote_calls=calls)
