"""Read-only Lowkey C2_FRESH monitor for forward demo-feed validation.

Reuses the frozen research signal rules. No campaign simulation or orders.
"""
import argparse
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import mt5_lowkey_historical_research as research

UTC = timezone.utc
MODEL = 'C2_HTF_M3_ENGINEERING'
# Frozen research price increment, not the broker's possibly finer point.
RESEARCH_POINT = .01
FRAMES = ('M1', 'M3', 'H1', 'H4')


class NotReady(Exception):
    pass


def utc(t):
    return datetime.fromtimestamp(int(t), UTC)


def closed_series(raw, tf, through):
    if raw is None or not len(raw):
        raise NotReady(f'{tf}: no history')
    a = raw[raw['time'] + research.TF[tf] <= through]
    if len(a) < 30:
        raise NotReady(f'{tf}: fewer than 30 closed candles')
    t = a['time'].astype(np.int64)
    o,h,l,c = [a[k].astype(float) for k in ('open','high','low','close')]
    if (np.any(np.diff(t) <= 0) or not np.isfinite(np.c_[o,h,l,c]).all()
            or np.any(h < np.maximum(o,c)) or np.any(l > np.minimum(o,c))
            or np.any(l <= 0) or np.any(a['spread'] < 0)):
        raise NotReady(f'{tf}: invalid candle history')
    return SimpleNamespace(tf=tf, t=t, end=t+research.TF[tf], o=o, h=h, l=l, c=c, sp=a['spread'])


def audit(bars, close):
    m,b = bars['M1'],bars['M3']
    if b.end[-1] != close or m.end[-1] != close:
        raise NotReady('Latest M1/M3 closed bars not synchronized')
    if min(close-m.t[0],close-b.t[0]) < 7*86400:
        raise NotReady('Need at least 7 calendar days of M1 and M3 warm-up history')
    if not np.all(np.diff(b.t[-6:]) == 180):
        raise NotReady('Recent M3 history has gaps; wait for six consecutive candles')
    for tf in ('H1','H4'):
        p=bars[tf]
        if len(p.t)<22 or m.t[0]>p.end[-21]:
            raise NotReady(f'M1 must cover the potentially active {tf} zones')
        if close-p.end[-1]>=research.TF[tf]:
            raise NotReady(f'{tf}: most recent completed parent candle is missing')
    # Audit the latest six M3 bars against three native M1 candles each.
    for j in range(len(b.t)-6,len(b.t)):
        i=int(np.searchsorted(m.t,b.t[j]))
        if i+3>len(m.t) or not np.array_equal(m.t[i:i+3],b.t[j]+np.arange(3)*60):
            raise NotReady('Missing M1 bars within recent M3 confirmation')
        reconstructed=np.array([m.o[i],m.h[i:i+3].max(),m.l[i:i+3].min(),m.c[i+2]])
        actual=np.array([b.o[j],b.h[j],b.l[j],b.c[j]])
        if not np.allclose(reconstructed,actual,rtol=0,atol=1e-6):
            raise NotReady('Native M1/M3 OHLC mismatch; waiting for stable history')


def evaluate(bars,close):
    audit(bars,close)
    zones={tf:research.zone_list(bars[tf],bars['M1']) for tf in ('H1','H4')}
    events=research.make_events(bars,zones,MODEL,close,close+1,RESEARCH_POINT)
    fresh=[e for e in events if e['fresh']]
    return fresh, {tf:len(z) for tf,z in zones.items()}


def snapshot(mt5,symbol,server,days,last_close=0):
    account,terminal=mt5.account_info(),mt5.terminal_info()
    if not account or not terminal or not terminal.connected:
        raise NotReady('MT5 is not connected to the broker')
    if account.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO or account.server != server:
        raise NotReady(f'Connect to the expected demo server: {server}')
    if not mt5.symbol_select(symbol,True):
        raise NotReady(f'Cannot select {symbol}: {mt5.last_error()}')
    info,tick=mt5.symbol_info(symbol),mt5.symbol_info_tick(symbol)
    if not info or not tick or not all(math.isfinite(x) for x in (tick.bid,tick.ask)) or not 0<tick.bid<=tick.ask:
        raise NotReady('No valid current quote')
    age=time.time()-tick.time_msc/1000
    if age>30 or age<-2:
        raise NotReady('Quote stale or server clock out of sync; market may be closed')
    # Evaluate completed candles only; no decision based on the current forming bar.
    close=int(tick.time)//180*180
    if close<=last_close:
        return None
    bars={}
    for tf in FRAMES:
        raw=mt5.copy_rates_range(symbol,getattr(mt5,'TIMEFRAME_'+tf),utc(close-days*86400),utc(close))
        bars[tf]=closed_series(raw,tf,close)
    events,counts=evaluate(bars,close)
    return dict(event='BAR_DECISION',bar_close=utc(close).isoformat(),bar_close_epoch=close,
                symbol=symbol,server=server,mode='DEMO_READ_ONLY',strategy='C2_FRESH',
                outcome='SIGNAL' if events else 'NO_SIGNAL',candles={tf:len(bars[tf].t) for tf in FRAMES},
                zones=counts,broker_point=float(info.point),research_point=RESEARCH_POINT,
                bid=float(tick.bid),ask=float(tick.ask),signal=events,
                scope='Signal detection only; no order or basket execution')


def self_test():
    end=180*100000
    dtype=[('time','i8'),('open','f8'),('high','f8'),('low','f8'),('close','f8'),('spread','i8')]
    bars={}
    for tf in FRAMES:
        p=research.TF[tf]
        # Aligned timeframe grid, including a forming bar that must be excluded.
        boundary=end//p*p
        t=np.arange(boundary-8*86400//p*p,boundary+p,p,dtype=np.int64)
        raw=np.zeros(len(t),dtype=dtype);raw['time']=t
        for k in ('open','high','low','close'):raw[k]=100
        s=closed_series(raw,tf,end)
        assert s.end[-1]<=end and len(s.t)==len(raw)-1
        bars[tf]=s
    events,counts=evaluate(bars,end)
    assert events==[] and counts=={'H1':0,'H4':0}
    bars['M3'].h[-1]=101
    try:evaluate(bars,end)
    except NotReady as e:assert 'OHLC mismatch' in str(e)
    else:raise AssertionError('Mismatched history was accepted')
    research.self_test()
    print('Lowkey monitor self-tests passed.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--symbol',default='XAUUSDm')
    p.add_argument('--server',default='Exness-MT5Trial9')
    p.add_argument('--terminal',help='Optional MT5 terminal64.exe path')
    p.add_argument('--days',type=int,default=30,choices=range(8,91),metavar='8-90')
    p.add_argument('--watch',action='store_true',help='Monitor every newly closed M3 bar')
    p.add_argument('--self-test',action='store_true')
    p.add_argument('--log',type=Path,default=Path.home()/'soros_worker'/'lowkey-monitor'/'events.jsonl')
    a=p.parse_args()
    if a.self_test:self_test();return
    import MetaTrader5 as mt5
    if not (mt5.initialize(a.terminal) if a.terminal else mt5.initialize()):
        raise SystemExit(f'MT5 initialize failed: {mt5.last_error()}')
    last_close=0;last_notice=None
    print(f'LOWKEY READ-ONLY MONITOR | {a.symbol} | {a.server} | log={a.log}',flush=True)
    try:
        while True:
            try:
                result=snapshot(mt5,a.symbol,a.server,a.days,last_close)
                if result is not None:
                    a.log.parent.mkdir(parents=True,exist_ok=True)
                    line=json.dumps(result,allow_nan=False)
                    with a.log.open('a',encoding='utf-8') as f:f.write(line+'\n')
                    print(line,flush=True)
                    last_close=result['bar_close_epoch'];last_notice=None
                if not a.watch:return
            except NotReady as e:
                if not a.watch:raise SystemExit(f'NOT_READY: {e}')
                if str(e)!=last_notice:print(f'WAIT: {e}',flush=True);last_notice=str(e)
            time.sleep(5)
    except KeyboardInterrupt:
        print('Monitor stopped. No orders were sent.',flush=True)
    finally:
        mt5.shutdown()


if __name__=='__main__':main()
