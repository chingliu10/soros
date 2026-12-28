"""Moses historical research, isolated paper fills. Never calls order_send/login."""
import argparse, csv, io, json, math, os, zipfile
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
import numpy as np
from .strategies.moses import v1
from .moses_replay import utc, replay

def atomic(path, value):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')),encoding='utf8')
    os.replace(tmp,path)

def stamp(ts):
    return datetime.fromtimestamp(int(ts),timezone.utc).isoformat().replace('+00:00','Z')

def zip_history(path,symbol,lo,hi,progress):
    result={}
    with zipfile.ZipFile(path) as z:
        for tf in ('M1','M5','M15'):
            filename=symbol+'_'+tf+'.csv'
            info=z.getinfo(filename)
            if info.file_size>120*1024*1024:raise ValueError(tf+' CSV is too large')
            rows=[]
            with z.open(info) as stream:
                reader=csv.DictReader(io.TextIOWrapper(stream,encoding='utf-8-sig'))
                if not set(v1.COLUMNS)<=set(reader.fieldnames or []):raise ValueError(tf+' missing time/open/high/low/close columns')
                for index,r in enumerate(reader):
                    if index>=700000:raise ValueError(tf+' CSV row limit exceeded')
                    t=int(r['time'])
                    if lo<=t and t+v1.PERIODS[tf]<=hi:
                        rows.append((t,*(float(r[k]) for k in v1.COLUMNS[1:])))
            result[tf]=np.array(rows,dtype=v1.DTYPE)
            progress('loading',f'{tf}: {len(rows):,} bars loaded')
    return result

def broker_history(symbol,terminal,login,server,lo,hi,progress):
    import MetaTrader5 as mt5
    if not (mt5.initialize(terminal,timeout=15000) if terminal else mt5.initialize(timeout=15000)):
        raise RuntimeError('MT5 initialize failed: '+str(mt5.last_error()))
    def verify():
        a=mt5.account_info();t=mt5.terminal_info()
        if not a or not t or not t.connected or int(a.trade_mode)!=mt5.ACCOUNT_TRADE_MODE_DEMO or str(a.login)!=login or str(a.server)!=server:
            raise RuntimeError('Selected local demo account identity does not match the worker.')
    try:
        verify()
        if not mt5.symbol_select(symbol,True):raise RuntimeError('Requested symbol unavailable')
        result={}
        for tf in ('M1','M5','M15'):
            values=[]
            for lower in range(lo,hi,7*86400):
                verify()
                upper=min(hi,lower+7*86400)
                rows=mt5.copy_rates_range(symbol,getattr(mt5,'TIMEFRAME_'+tf),datetime.fromtimestamp(lower,timezone.utc),datetime.fromtimestamp(upper-1,timezone.utc))
                verify()
                if rows is None:raise RuntimeError(f'{tf} history unavailable: {mt5.last_error()}')
                if len(rows):values.append(rows)
                progress('loading',f'{tf} downloaded through {stamp(upper)}')
            if not values:raise RuntimeError(tf+' has no history; check MT5 chart history')
            result[tf]=np.concatenate(values)
        return result
    finally:mt5.shutdown()

def coverage(data,start,end):
    stats={}
    for tf,rows in data.items():
        period=v1.PERIODS[tf]
        a=v1.closed(rows,period,end)
        selected=a[(a['time']>=start)&(a['time']+period<=end)]
        if not len(selected):raise ValueError(tf+': no bars inside selected dates')
        if len(a)<60 or a[0]['time']>start-86400 or selected[0]['time']>start+4*86400 or a[-1]['time']+period<end-4*86400:
            raise ValueError(tf+': insufficient warm-up or ending history; no strategy conclusion')
        # Missing bars are disclosed, not interpreted as no signals. Includes normal closures.
        diffs=np.diff(selected['time'])
        observed_dates={stamp(t)[:10] for t in selected['time']}
        missing_weekdays=[]
        for d in range(start,end,86400):
            dt=datetime.fromtimestamp(d,timezone.utc)
            if dt.weekday()<5 and dt.date().isoformat() not in observed_dates:missing_weekdays.append(dt.date().isoformat())
        stats[tf]={'missing_weekdays':len(missing_weekdays),'missing_weekday_examples':missing_weekdays[:20],
          'bars':len(selected),'warmup_bars':int(np.sum(a['time']<start)),
          'first':stamp(selected[0]['time']),'last_close':stamp(selected[-1]['time']+period),
          'gaps':int(np.sum(diffs>period)),'largest_gap_seconds':int(max(diffs,default=0)),
          'months':dict(Counter(stamp(t)[:7] for t in selected['time']))}
    return stats

def paper(data,events,start,end,balance,risk,rr,spread,fee,progress=lambda *_:None):
    """USD notional price model: one position, fixed dollar risk; no broker margin.
    Bid candles; constant ask=bid+spread; entry next contiguous M1 open; stop first
    on ambiguous bars; stops gap adverse, targets do not receive favourable slippage.
    No actual orders, leverage, swap, lot constraints or pyramiding.
    """
    m=v1.closed(data['M1'],60,end)
    m=m[(m['time']>=start)&(m['time']+60<=end)]
    confirms={}
    for e in events:
        if e['stage']=='CONFIRMED':confirms.setdefault(int(e['ts']),[]).append(e)
    cash=float(balance);peak=cash;maxdd=0.;pos=None;trades=[];timeline=[];skips=Counter()
    prior=None
    def closed_trade(ts,price,reason):
        nonlocal cash,pos,peak,maxdd
        gross=pos['side']*(price-pos['entry'])*pos['quantity']
        pnl=gross-fee;cash+=pnl;peak=max(peak,cash);maxdd=max(maxdd,peak-cash)
        row={**pos,'exit_ts':int(ts),'exit':float(price),'reason':reason,'pnl':float(pnl),'balance':float(cash)}
        trades.append(row);timeline.append({'ts':int(ts),'kind':'PAPER_EXIT','side':'BUY' if pos['side']==1 else 'SELL','price':float(price),'reason':reason,'pnl':float(pnl),'balance':float(cash),'pnl_known_at':'bar close','setup_id':pos['setup_id']})
        pos=None
    for i,b in enumerate(m):
        t=int(b['time']);o,h,l,c=map(float,(b['open'],b['high'],b['low'],b['close']))
        # Only signals confirmed precisely at this opening may enter; gaps are not filled.
        options=confirms.pop(t,[])
        if options:
            if prior is None or t-prior!=60:skips['missing_contiguous_entry_bar']+=len(options)
            elif pos is not None:skips['position_already_open']+=len(options)
            elif len({e['direction'] for e in options})>1:skips['conflicting_signals']+=len(options)
            elif cash<risk or risk<=fee:skips['insufficient_virtual_balance']+=len(options)
            else:
                e=options[0];s=1 if e['direction']=='BUY' else -1
                entry=o+spread if s==1 else o
                # Buy SL is a bid price; sell SL is expressed on ask above the OB.
                stop=float(e['ob_lo']) if s==1 else float(e['ob_hi'])+spread
                distance=s*(entry-stop)
                if not math.isfinite(distance) or distance<=0:skips['entry_beyond_stop']+=len(options)
                else:
                    qty=(risk-fee)/distance;target=entry+s*distance*rr
                    pos={'side':s,'entry_ts':t,'entry':entry,'stop':stop,'target':target,'quantity':qty,'setup_id':e['setup_id']}
                    timeline.append({'ts':t,'kind':'PAPER_ENTRY','side':e['direction'],'price':entry,'reason':'Next M1 open; OB stop; fixed virtual risk','stop':stop,'target':target,'quantity':qty,'balance':cash,'setup_id':e['setup_id']})
                    skips['duplicate_signal']+=len(options)-1
        if pos is not None:
            s=pos['side'];stop=pos['stop'];target=pos['target']
            x=o if s==1 else o+spread
            low=l if s==1 else l+spread;high=h if s==1 else h+spread
            stop_hit=low<=stop if s==1 else high>=stop
            target_hit=high>=target if s==1 else low<=target
            if s*(x-stop)<=0:closed_trade(t+60,x,'STOP_GAP')
            elif s*(x-target)>=0:closed_trade(t+60,target,'TARGET_GAP')
            elif stop_hit:closed_trade(t+60,stop,'STOP_FIRST_AMBIGUOUS' if target_hit else 'STOP')
            elif target_hit:closed_trade(t+60,target,'TARGET')
        if pos is not None:
            mark=c if pos['side']==1 else c+spread
            equity=cash+pos['side']*(mark-pos['entry'])*pos['quantity']-fee
            peak=max(peak,equity);maxdd=max(maxdd,peak-equity)
        prior=t
        if i%25000==0:progress('simulating',f'Processed {i:,} / {len(m):,} M1 bars')
    for rows in confirms.values():skips['missing_contiguous_entry_bar']+=len(rows)
    if pos is not None and len(m):
        b=m[-1];closed_trade(int(b['time'])+60,float(b['close'])+(spread if pos['side']==-1 else 0),'END_OF_REPLAY')
    return {'starting_balance':balance,'ending_balance':cash,'net':cash-balance,'trades':len(trades),
      'wins':sum(t['pnl']>0 for t in trades),'losses':sum(t['pnl']<0 for t in trades),
      'max_drawdown_usd_bar_close':maxdd,'skipped':dict(skips)},timeline,trades

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',choices=['zip','mt5'],required=True);p.add_argument('--zip')
    p.add_argument('--terminal');p.add_argument('--login');p.add_argument('--server')
    p.add_argument('--symbol',choices=['XAUUSD','XAUUSDm','XAUUSDc'],required=True)
    p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--out',required=True)
    p.add_argument('--model',choices=['signals','paper'],required=True)
    for arg in ('balance','risk','rr','spread','fee'):p.add_argument('--'+arg,type=float,required=True)
    a=p.parse_args();root=Path(a.out)
    def progress(phase,detail):atomic(root/'progress.json',{'phase':phase,'detail':detail,'updated_at':datetime.now(timezone.utc).isoformat()})
    try:
        start,end=utc(a.start),utc(a.end)
        if not 0<end-start<=366*86400 or end>datetime.now(timezone.utc).timestamp():raise ValueError('Select 1–366 elapsed days (end exclusive)')
        if not all(math.isfinite(x) for x in (a.balance,a.risk,a.rr,a.spread,a.fee)) or not (0<a.risk<=a.balance<=1000000 and 0<a.rr<=10 and 0<=a.spread<=10 and 0<=a.fee<a.risk):raise ValueError('Invalid paper model parameters')
        lo=start-7*86400  # extra calendar warm-up for weekends
        progress('loading','Loading closed historical candles')
        if a.source=='zip':
            if not a.zip:raise ValueError('Missing archive')
            data=zip_history(a.zip,a.symbol,lo,end,progress)
        else:
            if not a.login or not a.server:raise ValueError('Expected local demo account identity required')
            data=broker_history(a.symbol,a.terminal,a.login,a.server,lo,end,progress)
        progress('coverage','Checking candle alignment and history coverage')
        stats=coverage(data,start,end)
        progress('scanning','Running frozen Moses V1 detector over closed historical candles')
        events=replay(data,start,end)
        stages=Counter(e['stage'] for e in events)
        timeline=[{**e,'kind':'OPPORTUNITY','side':e['direction'],'price':e['signal_price']} for e in events]
        model_result=None;trades=[]
        if a.model=='paper':
            progress('simulating','Running separate research-only paper fill model')
            model_result,paper_events,trades=paper(data,events,start,end,a.balance,a.risk,a.rr,a.spread,a.fee,progress)
            timeline+=paper_events
        # A close occurs before evaluation at the same close; entry after an observed signal.
        order={'PAPER_EXIT':0,'OPPORTUNITY':1,'PAPER_ENTRY':2}
        timeline.sort(key=lambda e:(e['ts'],order[e['kind']]))
        candles=v1.closed(data['M15'],900,end)
        candles=candles[(candles['time']>=start)&(candles['time']+900<=end)]
        summary={'strategy':v1.STRATEGY_ID,'model':a.model,'symbol':a.symbol,'start':a.start,'end_exclusive':a.end,
                 'source':a.source,'coverage':stats,'stage_counts':{k:stages[k] for k in ('CANDIDATE','RETEST_WATCH','CONFIRMED')},
                 'distinct_setup_ids':len({e['setup_id'] for e in events}),'orders_sent':0,'paper':model_result,
                 'parameters':{'balance':a.balance,'risk':a.risk,'rr':a.rr,'spread':a.spread,'fee':a.fee}}
        atomic(root/'result.json',{'summary':summary,'timeline':timeline,'trades':trades,'candles':[[int(c['time'])+900,*[float(c[k]) for k in v1.COLUMNS[1:]]] for c in candles]})
        progress('completed','Replay completed; no broker orders were sent.')
    except Exception as e:
        # No filesystem paths, credentials or traceback in the dashboard.
        msg=str(e) if isinstance(e,(ValueError,RuntimeError,KeyError)) else type(e).__name__+': check local replay log'
        progress('failed',msg[:350]);raise

if __name__=='__main__':main()
