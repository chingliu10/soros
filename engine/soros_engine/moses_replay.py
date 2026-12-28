"""Offline bar-close opportunity replay, or read-only MT5 history download. No order execution."""
import argparse,csv,json,io,zipfile
from datetime import datetime, timezone,timedelta
from pathlib import Path
import numpy as np
from .strategies.moses import v1

def utc(s):return int(datetime.strptime(s,'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())

def zip_data(path,symbol,lo,hi):
    out={}
    with zipfile.ZipFile(path) as z:
        for tf in ('M1','M5','M15'):
            name=symbol+'_'+tf+'.csv'
            with z.open(name) as raw:
                reader=csv.DictReader(io.TextIOWrapper(raw,encoding='utf-8-sig'))
                vals=[]
                for r in reader:
                    t=int(r['time'])
                    if lo<=t and t+v1.PERIODS[tf]<=hi:
                        vals.append((t,*(float(r[k]) for k in v1.COLUMNS[1:])))
            out[tf]=np.array(vals,dtype=v1.DTYPE)
    return out

def mt5_data(symbol,terminal,lo,hi):
    import MetaTrader5 as mt5
    if not (mt5.initialize(terminal) if terminal else mt5.initialize()):raise RuntimeError(str(mt5.last_error()))
    try:
        a=mt5.account_info()
        if not a or int(a.trade_mode)!=mt5.ACCOUNT_TRADE_MODE_DEMO:raise RuntimeError('Use an assigned demo MT5 account')
        if not mt5.symbol_select(symbol,True):raise RuntimeError('Symbol unavailable')
        out={}
        for tf in ('M1','M5','M15'):
            values=[]
            for lower in range(lo,hi,7*86400):
                upper=min(hi,lower+7*86400)
                rows=mt5.copy_rates_range(symbol,getattr(mt5,'TIMEFRAME_'+tf),datetime.fromtimestamp(lower,timezone.utc),
                                         datetime.fromtimestamp(upper-1,timezone.utc))
                if rows is None:raise RuntimeError(f'{tf} history unavailable: {mt5.last_error()}')
                if len(rows):values.append(rows)
            if not values:raise RuntimeError(f'{tf} has no history')
            out[tf]=np.concatenate(values)
        return out
    finally:mt5.shutdown()

def replay(data,start,end):
    for tf,r in data.items():
        if not len(r) or min(r['time'])>start-86400 or max(r['time'])<end-4*86400:
            raise ValueError(f'{tf}: insufficient warm-up or end coverage, do not interpret as no signals')
    # Cost-free opportunity count only. No price fills, returns or synthetic orders.
    return [e for e in v1.scan(data,start,end-1) if start<=e['ts']<end]

def main():
    p=argparse.ArgumentParser(description=__doc__)
    m=p.add_mutually_exclusive_group(required=True);m.add_argument('--zip');m.add_argument('--mt5',action='store_true')
    p.add_argument('--symbol',choices=['XAUUSD','XAUUSDm','XAUUSDc'],default='XAUUSDm')
    p.add_argument('--terminal');p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--out',required=True)
    a=p.parse_args();start,end=utc(a.start),utc(a.end)
    if not 0<end-start<=366*86400 or end>int(datetime.now(timezone.utc).timestamp()):p.error('Select 1–366 elapsed UTC days (end exclusive)')
    lo=start-v1.WARMUP_DAYS*86400
    data=zip_data(a.zip,a.symbol,lo,end) if a.zip else mt5_data(a.symbol,a.terminal,lo,end)
    events=replay(data,start,end);root=Path(a.out);root.mkdir(parents=True,exist_ok=True)
    cols=['ts','stage','direction','side','signal_price','session','parent_id','parent_tf','parent_born','parent_lo','parent_hi','contact_ts','setup_id','break_ts','structure_tf','classification','break_level','ob_lo','ob_hi','ob_ts','has_sweep','sweep_ts','sweep_level','sweep_type','sweep_extreme','sweep_reclaimed']
    with (root/'opportunities.csv').open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=cols,extrasaction='ignore');w.writeheader();w.writerows(events)
    summary={'model':v1.MODEL,'symbol':a.symbol,'start_utc':a.start,'end_exclusive_utc':a.end,
             'counts':{s:sum(e['stage']==s for e in events) for s in ('CANDIDATE','RETEST_WATCH','CONFIRMED')},
             'distinct_parents':len({e['parent_id'] for e in events}),
             'bars':{k:len(v) for k,v in data.items()},'orders_sent':0,'profit_simulated':False}
    (root/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8');print(json.dumps(summary,indent=2))
if __name__=='__main__':main()
