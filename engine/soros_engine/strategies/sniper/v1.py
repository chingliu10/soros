import numpy as np
from bisect import bisect_right
from datetime import datetime, timezone
from ...core.common import stamp, NotReady
UTC=timezone.utc
def first(mask):
    a=np.flatnonzero(mask)
    return int(a[0]) if len(a) else None

def aggregate_15(bars,period):
    """Only complete 15-minute bars; never manufacture a missing lower bar."""
    rows=[]; n=900//period; t=bars['time']
    for i in np.flatnonzero(t%900==0):
        if i+n>len(bars) or not np.array_equal(t[i:i+n],t[i]+np.arange(n)*period):continue
        b=bars[i:i+n];r=b[0].copy()
        r['open']=b['open'][0];r['high']=b['high'].max();r['low']=b['low'].min();r['close']=b['close'][-1]
        rows.append(r)
    return np.asarray(rows,dtype=bars.dtype)


CUTOFF_HOUR=20
CUTOFF_MINUTE=45
MIN_MINUTES_TO_CUTOFF=15


def policy_deadline(fms,hours,flatten):
    end=fms+int(hours*3600000)
    if not flatten:return end
    d=datetime.fromtimestamp(fms/1000,UTC)
    cutoff=int(d.replace(hour=CUTOFF_HOUR,minute=CUTOFF_MINUTE,second=0,microsecond=0).timestamp()*1000)
    if cutoff-fms<MIN_MINUTES_TO_CUTOFF*60000:return None
    return min(end,cutoff)


def full_containment(ev):
    return ev['m5_low']>=ev['m15_low']-1e-8 and ev['m5_high']<=ev['m15_high']+1e-8

EXPIRY_SECONDS=6*3600
MAX_REJECTION_BARS=3

def fvg_zones(x,period,latest=None):
    """Three-candle wick gap with middle candle directional body >= earlier
    20-bar median range, with no missing bars. Known only at third close."""
    if latest is not None:
        latest.update(status='INSUFFICIENT_HISTORY',bars=len(x))
        if len(x):latest['close_utc']=stamp((int(x[-1]['time'])+period)*1000)
    for i in range(21,len(x)):
        d=latest if latest is not None and i==len(x)-1 else None
        if x['time'][i]-x['time'][i-21]!=21*period:
            if d is not None:d['status']='CANDLE_HISTORY_GAP'
            continue
        a,m,z=x[i-2:i+1];side=int(np.sign(float(m['close']-m['open'])))
        scale=float(np.median(x['high'][i-21:i-1]-x['low'][i-21:i-1]))
        if d is not None:
            d.update(body=float(abs(m['close']-m['open'])),minimum_body=scale,
                     side='BUY' if side==1 else 'SELL' if side==-1 else 'NEUTRAL')
        if abs(m['close']-m['open'])<scale:
            if d is not None:d['status']='DISPLACEMENT_TOO_SMALL'
            continue
        if side==1 and z['low']>a['high']:lo,hi=float(a['high']),float(z['low'])
        elif side==-1 and z['high']<a['low']:lo,hi=float(z['high']),float(a['low'])
        else:
            if d is not None:d['status']='NO_WICK_GAP'
            continue
        if d is not None:d.update(status='FVG_CONFIRMED',low=lo,high=hi)
        yield dict(side=side,lo=lo,hi=hi,first=int(a['time']),middle=int(m['time']),known=int(z['time'])+period)

def nested_signals(b,point,diagnostic=None):
    """Frozen causal hypothesis from the preceding 60-day screen.
    M5 middle candle inside M15 middle candle; gaps overlap and M5 gap
    already known when M15 gap is confirmed. Choose greatest overlap.
    No revisit before M15 confirmation. First subsequent touch within 6h,
    rejection close beyond proximal overlap edge within 3 additional bars.
    Stop beyond observed pullback extreme + .10 recent median M5 range.
    """
    h=aggregate_15(b,300);times=b['time']
    latest_m5={};latest_m15={};recent=[]
    last_open=int(times[-1]) if len(times) else 0
    if diagnostic is not None:
        diagnostic.update(latest_m5_fvg=latest_m5,latest_closed_m15_fvg=latest_m15,
                          recent_zones=recent,lookback_hours=6)
    m5=list(fvg_zones(b,300,latest_m5 if diagnostic is not None else None))
    middles=[g['middle'] for g in m5]
    for q in fvg_zones(h,900,latest_m15 if diagnostic is not None else None):
        side=q['side'];start=q['known']
        d=None
        # Only report zones relevant to this candle, not all 14 days of history.
        if diagnostic is not None and last_open-EXPIRY_SECONDS<=start<=last_open+300:
            d=dict(side='BUY' if side==1 else 'SELL',m15_low=q['lo'],m15_high=q['hi'],
                   m15_confirmed_utc=stamp(start*1000),expiry_utc=stamp((start+EXPIRY_SECONDS)*1000),
                   status='CHECKING_NEST')
            recent.append(d)
        a0=bisect_right(middles,q['middle']-1);a1=bisect_right(middles,q['middle']+899)
        nest=[g for g in m5[a0:a1] if g['side']==side and q['middle']<=g['middle']<q['middle']+900 and g['known']<=start and max(g['lo'],q['lo'])<min(g['hi'],q['hi'])]
        if not nest:
            if d is not None:
                middle=m5[a0:a1]
                directional=[g for g in middle if g['side']==side]
                confirmed=[g for g in directional if g['known']<=start]
                d.update(m5_in_middle=len(middle),m5_same_direction=len(directional),
                         m5_confirmed_in_time=len(confirmed),m5_overlapping=0,
                         status=('NO_M5_FVG_IN_DISPLACEMENT' if not middle else
                                 'M5_DIRECTION_MISMATCH' if not directional else
                                 'M5_NOT_CONFIRMED_IN_TIME' if not confirmed else 'NO_M5_M15_OVERLAP'))
            continue
        g=max(nest,key=lambda g:min(g['hi'],q['hi'])-max(g['lo'],q['lo']))
        lo=max(g['lo'],q['lo']);hi=min(g['hi'],q['hi'])
        if d is not None:
            d.update(m5_low=g['lo'],m5_high=g['hi'],m5_confirmed_utc=stamp(g['known']*1000),
                     overlap_low=lo,overlap_high=hi,m5_overlapping=len(nest),
                     full_containment=full_containment(dict(m5_low=g['lo'],m5_high=g['hi'],
                                                          m15_low=q['lo'],m15_high=q['hi'])),
                     status='WAITING_FOR_RETEST')
        v=int(np.searchsorted(times,start));w=int(np.searchsorted(times,g['known']))
        pre=b[w:v]
        if len(pre) and np.any((pre['high']>=lo)&(pre['low']<=hi)):
            if d is not None:d['status']='RETEST_BEFORE_M15_CONFIRMATION'
            continue
        touch=None;pull=None;extreme=None
        for i in range(v,min(v+73,len(b))):
            r=b[i]
            if i and times[i]-times[i-1]!=300:
                if d is not None:d.update(status='M5_HISTORY_GAP',status_at_utc=stamp((int(times[i])+300)*1000))
                break
            if times[i]>=start+EXPIRY_SECONDS:
                if d is not None:d['status']='ZONE_EXPIRED'
                break
            if (r['close']<lo if side==1 else r['close']>hi):
                if d is not None:d.update(status='ZONE_INVALIDATED_BY_CLOSE',status_at_utc=stamp((int(times[i])+300)*1000),close=float(r['close']))
                break
            if touch is None:
                if r['high']<lo or r['low']>hi:
                    z=float(r['high'] if side==1 else r['low'])
                    extreme=z if extreme is None else (max(extreme,z) if side==1 else min(extreme,z))
                    continue
                touch=i
                if d is not None:d['touch_utc']=stamp(int(times[i])*1000)
            if i-touch>MAX_REJECTION_BARS:
                if d is not None:d['status']='REJECTION_WINDOW_EXPIRED'
                break
            z=float(r['low'] if side==1 else r['high'])
            pull=z if pull is None else (min(pull,z) if side==1 else max(pull,z))
            if d is not None:
                d.update(status='WAITING_FOR_REJECTION',retest_bar_offset=int(i-touch),
                         directional_body=bool(side*(r['close']-r['open'])>0),
                         closed_beyond_zone=bool(r['close']>hi if side==1 else r['close']<lo),
                         rejection_close=float(r['close']))
            if side*(r['close']-r['open'])>0 and (r['close']>hi if side==1 else r['close']<lo):
                scale=float(np.median(b['high'][i-20:i]-b['low'][i-20:i]))
                if d is not None:
                    d.update(status='REJECTION_CONFIRMED_NOW' if i==len(b)-1 else 'REJECTION_ON_EARLIER_CANDLE',
                             rejection_utc=stamp((int(times[i])+300)*1000),structural_stop=float(pull-side*.10*scale))
                yield dict(i=i,side=side,stop=pull-side*.10*scale,target=extreme,
                    overlap_low=lo,overlap_high=hi,m15_low=q['lo'],m15_high=q['hi'],
                    m5_low=g['lo'],m5_high=g['hi'],m15_known=start,m5_known=g['known'],
                    touch=int(times[touch]),scale=scale)
                break

def event_row(ev,b):
    return dict(signal_close_utc=stamp((int(b[ev['i']]['time'])+300)*1000),
        signal_open_utc=stamp(int(b[ev['i']]['time'])*1000),
        side='BUY' if ev['side']==1 else 'SELL',m15_fvg_low=ev['m15_low'],
        m15_fvg_high=ev['m15_high'],m5_fvg_low=ev['m5_low'],m5_fvg_high=ev['m5_high'],
        overlap_low=ev['overlap_low'],overlap_high=ev['overlap_high'],
        m15_confirmed_utc=stamp(ev['m15_known']*1000),m5_confirmed_utc=stamp(ev['m5_known']*1000),
        touch_utc=stamp(ev['touch']*1000),delay_minutes=(ev['touch']-ev['m15_known'])/60,
        local_stop_bid=ev['stop'],previous_extreme_bid=ev['target'],full_containment=full_containment(ev))


DIRECTIONS={1:"BUY",-1:"SELL",0:"NEUTRAL",None:"UNKNOWN"}
def bias_timeline(bars, period):
    """Process bars chronologically. Evaluate BOS using swing levels known
    BEFORE the evaluated bar closes; confirm new pivots only AFTER that step.
    The 2 right candles must be closed before a swing is usable.
    Strict inequality handles equal-high/low ties conservatively.
    """
    t = np.asarray(bars['time'], dtype=np.int64)
    if len(t) == 0: return [], []
    if np.any(np.diff(t) <= 0): raise ValueError('HTF bars must be unique and sorted')
    high, low, close = (np.asarray(bars[k], dtype=float) for k in ('high','low','close'))
    if not np.isfinite(np.c_[high, low, close]).all() or np.any(high<low):
        raise ValueError('Invalid HTF OHLC')
    top = bot = None
    direction = 0
    last_break = None
    states = []
    # Avoid creating a new pivot in the same step as its breakout.
    for i in range(len(t)):
        closed = int(t[i]) + period
        if i:
            up = top is not None and close[i-1] <= top < close[i]
            down = bot is not None and close[i-1] >= bot > close[i]
            if up and not down:
                direction, last_break = 1, closed
            elif down and not up:
                direction, last_break = -1, closed
        if i >= 4:
            p = i-2
            if high[p] > max(high[p-2], high[p-1], high[p+1], high[p+2]):
                top = float(high[p])
            if low[p] < min(low[p-2], low[p-1], low[p+1], low[p+2]):
                bot = float(low[p])
        states.append((direction, last_break, top, bot))
    return (t+period).tolist(), states

def context_at(timeline, when, period):
    closes, states = timeline
    i = bisect_right(closes, when)-1
    # Require at least 60 closed bars and reject stale latest candles.
    if i < 59 or when-closes[i] >= period:
        return dict(bias='UNKNOWN', known_utc='' if i<0 else stamp(closes[i]*1000),
                    bos_utc='', swing_high='', swing_low='')
    direction, last_break, top, bot = states[i]
    return dict(bias=DIRECTIONS[direction], known_utc=stamp(closes[i]*1000),
        bos_utc=stamp(last_break*1000) if last_break is not None else '',
        swing_high=top if top is not None else '', swing_low=bot if bot is not None else '')


WARMUP_DAYS=90
LATENCY_MS=100
MAX_GAP_MS=10000
MODEL='FULL_NESTED_ASYMMETRIC_V1'

def passes_bias(side,h1,h4):
    return side=='BUY' or (side=='SELL' and h1=='SELL' and h4=='SELL')

def evaluate(market,close_ms,diagnostic=None):
    if diagnostic is not None:diagnostic['stage']='FETCH_M5_HISTORY'
    b=market.rates("M5",300,close_ms//1000,14)
    if int(b[-1]['time'])*1000!=close_ms-300000:raise NotReady('Last closed M5 candle not available')
    if diagnostic is not None:
        diagnostic['candle']={k:float(b[-1][k]) for k in ('open','high','low','close')}
        diagnostic['signal_candidates']=[]
    raw_events=[e for e in nested_signals(b,float(market.point),diagnostic) if e['i']==len(b)-1]
    events=[e for e in raw_events if full_containment(e)]
    candidates={}
    if diagnostic is not None:
        for e in raw_events:
            row=dict(event_row(e,b),status='AWAITING_QUOTE_AUDIT' if full_containment(e) else 'M5_NOT_FULLY_CONTAINED')
            diagnostic['signal_candidates'].append(row);candidates[id(e)]=row
        diagnostic['stage']='QUOTE_AUDIT' if events else 'STRATEGY_REJECTED' if raw_events else 'NO_NESTED_SIGNAL'
    if not events:return []
    decision,db,da=market.signal_quotes(b[-1],close_ms)
    first_tick=market.tick()
    if int(first_tick.time_msc)<decision+LATENCY_MS:
        raise NotReady('Waiting for the next quote after 100ms')
    if diagnostic is not None:
        diagnostic.update(decision_bid=db,decision_ask=da,decision_spread=da-db,
                          decision_utc=stamp(decision),stage='CONTEXT_AND_STOP')
    h1=h4=None
    plans=[]
    for e in events:
        s=e['side'];row=candidates.get(id(e))
        if s==-1:
            if h1 is None:
                h1=bias_timeline(market.rates("H1",3600,decision//1000,90),3600)
                h4=bias_timeline(market.rates("H4",14400,decision//1000,90),14400)
            x1=context_at(h1,decision/1000,3600)['bias'];x4=context_at(h4,decision/1000,14400)['bias']
            if row is not None:row.update(h1_bias=x1,h4_bias=x4)
            if not passes_bias('SELL',x1,x4):
                if row is not None:row['status']='SELL_HTF_NOT_BEARISH'
                continue
        else:
            x1=x4='NOT_REQUIRED'
            if row is not None:row.update(h1_bias=x1,h4_bias=x4)
        stop=float(e['stop'])+(da-db if s==-1 else 0.)
        decision_entry=da if s==1 else db
        if row is not None:row.update(decision_entry=decision_entry,raw_stop=stop)
        if s*(decision_entry-stop)<=0:
            if row is not None:row['status']='STOP_WRONG_SIDE_OF_ENTRY'
            continue
        if row is not None:row['status']='STRATEGY_PASSED'
        plans.append(dict(event_row(e,b),direction=s,raw_stop=stop,decision_ms=decision,
                          decision_bid=db,decision_ask=da,h1_bias=x1,h4_bias=x4))
    if diagnostic is not None:diagnostic['stage']='STRATEGY_PASSED' if plans else 'STRATEGY_REJECTED'
    return plans

STRATEGY_ID="sniper_v1"
DISPLAY_NAME="Sniper V1"
MAGIC=26012191
COMMENT_PREFIX="NFVG"
REWARD_RISK=2.0
MAX_HOURS=8
MODEL_VERSION="FULL_NESTED_ASYMMETRIC_V1"
SYMBOLS=("XAUUSD","XAUUSDm","XAUUSDc")
