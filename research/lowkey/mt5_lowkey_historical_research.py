"""SOROS Lowkey research R1, offline OHLC simulation; no orders, no MT5 connection.
Usage: py mt5_lowkey_historical_research.py --zip moses_deriv_candles.zip
Requires NumPy. Native candle data, M1 execution proxy, no tick replay.
"""
import argparse,csv,json,math,zipfile
from pathlib import Path
from datetime import datetime,timezone
from collections import Counter
import numpy as np

UTC=timezone.utc
TF={'M1':60,'M3':180,'M15':900,'M30':1800,'H1':3600,'H4':14400}
MODELS={'A_HTF_SHIFT':(('H1','H4'),'M15','CHOCH'),
        'B_M30_SHIFT':(('M30',),'M15','CHOCH'),
        'C_HTF_M3_SWEEP':(('H1','H4'),'M3','SWEEP'),
        'C2_HTF_M3_ENGINEERING':(('H1','H4'),'M3','SWEEP_THEN_CHOCH')}
ENTRY=('MARKET','REFINED_LIMIT')
TARGETS=(2,4)
HOLDS=(8,24)
COSTS=(0.,.05,.10)
START='2026-09-08'
END='2026-12-17'
SPLIT='2026-10-01'

def stamp(d):return int(datetime.strptime(d,'%Y-%m-%d').replace(tzinfo=UTC).timestamp())
def iso(t):return datetime.fromtimestamp(int(t),UTC).isoformat()
def csvout(p,rr,fields=None):
    fields=fields or list(dict.fromkeys(k for r in rr for k in r))
    with p.open('w',newline='',encoding='utf8') as f:
        if fields:
            w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rr)

class Series:
    def __init__(self,zipf,symbol,tf):
        with zipf.open(symbol+'_'+tf+'.csv') as f:
            self.a=np.genfromtxt(f,delimiter=',',skip_header=1,usecols=(0,1,2,3,4,5,6,7),
                dtype=[('t','i8'),('o','f8'),('h','f8'),('l','f8'),('c','f8'),('v','i8'),('sp','i8'),('real','i8')])
        if self.a.ndim!=1 or len(self.a)<30 or np.any(np.diff(self.a['t'])<=0):raise ValueError(symbol+' '+tf+': invalid time order')
        a=self.a
        if not np.all(np.isfinite(np.c_[a['o'],a['h'],a['l'],a['c']])) or np.any(a['h']<np.maximum(a['o'],a['c'])) or np.any(a['l']>np.minimum(a['o'],a['c'])):raise ValueError('invalid OHLC')
        self.t=a['t'];self.end=self.t+TF[tf];self.o=a['o'];self.h=a['h'];self.l=a['l'];self.c=a['c'];self.sp=a['sp']
        self.tf=tf
    def last(self,t):return int(np.searchsorted(self.end,t,side='right'))-1

def market_events(b):
    """Last close crossing confirmed 2-left/2-right pivot. CHOCH requires previous opposite BOS."""
    h,l,c=b.h,b.l,b.c;n=len(h);choch=np.zeros(n,dtype=np.int8);sweep=np.zeros(n,dtype=np.int8)
    hi=lo=None;direction=0
    for j in range(1,n):
        up=hi is not None and c[j-1]<=hi<c[j];dn=lo is not None and c[j-1]>=lo>c[j]
        if up!=dn:
            d=1 if up else -1
            if direction==-d:choch[j]=d
            direction=d
        if j>=4:
            p=j-2
            if h[p]>max(h[p-2],h[p-1],h[p+1],h[p+2]):hi=h[p]
            if l[p]<min(l[p-2],l[p-1],l[p+1],l[p+2]):lo=l[p]
        if j>=5 and b.t[j]-b.t[j-5]==5*TF[b.tf] and np.all(np.diff(b.t[j-5:j+1])==TF[b.tf]):
            lo5=l[j-5:j].min();hi5=h[j-5:j].max()
            buy=l[j]<lo5<c[j];sell=h[j]>hi5>c[j]
            if buy!=sell:sweep[j]=1 if buy else -1
    return choch,sweep

def zone_list(b,m):
    """Type1/2 diagram proxy: sweep other wick, close beyond far wick.
    Zone bounds use previous far wick and second candle swept extreme.
    All consumption/invalidation timestamps use completed M1 bars only.
    """
    zones=[]
    for j in range(1,len(b.t)):
        if b.t[j]-b.t[j-1]!=TF[b.tf]:continue
        side=1 if b.c[j]>b.o[j] and b.l[j]<b.l[j-1] and b.c[j]>b.h[j-1] else -1 if b.c[j]<b.o[j] and b.h[j]>b.h[j-1] and b.c[j]<b.l[j-1] else 0
        if not side or b.c[j-1]==b.o[j-1]:continue
        typ=1 if side*(b.c[j-1]-b.o[j-1])>0 else 2
        lo,hi=(b.l[j],b.h[j-1]) if side==1 else (b.l[j-1],b.h[j])
        t=int(b.end[j]);expiry=int(b.end[j+20]) if j+20<len(b.t) else 2**62
        a=int(np.searchsorted(m.t,t));v=int(np.searchsorted(m.t,expiry))
        mid=(lo+hi)/2
        q=m.l[a:v] if side==1 else m.h[a:v]
        invalid=np.flatnonzero(q<lo if side==1 else q>hi)
        consumed=np.flatnonzero(q<=mid if side==1 else q>=mid)
        zones.append(dict(tf=b.tf,formed=t,expiry=expiry,side=side,type=typ,lo=float(lo),hi=float(hi),
                  invalid=int(m.end[a+invalid[0]]) if len(invalid) else 2**62,
                  consumed=int(m.end[a+consumed[0]]) if len(consumed) else 2**62,
                  fresh_known=t>=m.t[0]))
    return zones

def select_zone(zs,side,react_start,t,b,j):
    eligible=[]
    for z in zs:
        if z['formed']>react_start or z['expiry']<=t or z['invalid']<=t or z['side']!=side:continue
        if not any(b.l[k]<=z['hi'] and b.h[k]>=z['lo'] for k in range(j-2,j+1)):continue
        # Must not close through the distal boundary of the higher timeframe zone.
        if (side==1 and b.c[j]<z['lo']) or (side==-1 and b.c[j]>z['hi']):continue
        eligible.append(z)
    return max(eligible,key=lambda z:(z['formed'],TF[z['tf']])) if eligible else None

def make_events(bars,zones,model,start,end,point):
    parents,confirm,kind=MODELS[model];b=bars[confirm];choch,sweep=market_events(b)
    zs=sorted([z for tf in parents for z in zones[tf]],key=lambda z:z['formed'])
    ztimes=np.array([z['formed'] for z in zs]);max_parent=max(TF[x] for x in parents)
    ready=[]
    for j in range(20,len(b.t)):
        t=int(b.end[j]);side=int(sweep[j] if kind=='SWEEP' else choch[j])
        if not side or not start<=t<end:continue
        if kind=='SWEEP_THEN_CHOCH' and not np.any(sweep[j-3:j+1]==side):continue
        if not np.all(np.diff(b.t[j-3:j+1])==TF[confirm]):continue
        react_start=int(b.t[j-2])
        # Native zones can stay active for twenty completed parent bars. Use a
        # generous lookback (90 calendar days) to account for closures.
        lo=int(np.searchsorted(ztimes,t-max(90*86400,30*max_parent)))
        hi=int(np.searchsorted(ztimes,react_start,side='right'))
        z=select_zone(zs[lo:hi],side,react_start,t,b,j)
        if z is None:continue
        fresh=bool(z['fresh_known'] and z['consumed']>react_start)
        # Refined local zone: last opposite candle within previous five closed bars.
        k=next((k for k in range(j-1,j-6,-1) if side*(b.c[k]-b.o[k])<0),None)
        level=None if k is None else float((b.l[k]+b.h[k])/2)
        origin=min(j-3,k) if k is not None else j-3
        scale=float(np.median(b.h[j-20:j]-b.l[j-20:j]))
        if scale<=0:continue
        stop=(float(b.l[origin:j+1].min()) if side==1 else float(b.h[origin:j+1].max()))-side*max(point,.10*scale)
        # Local FMD proxy; require the confirmation to finish beyond stop.
        if side*(b.c[j]-stop)<=0:continue
        ready.append(dict(model=model,side=side,t=t,zone_tf=z['tf'],zone_type=z['type'],zone_low=z['lo'],zone_high=z['hi'],
                          zone_formed=z['formed'],fresh=fresh,stop_bid=stop,limit=level,confirm_close=float(b.c[j])))
    return ready

def round_grid(x,p,up):
    q=x/p
    return float((math.ceil(q-1e-9) if up else math.floor(q+1e-9))*p)

def simulate(e,m,point,mode,target_R,hold_hours,end,spread_mult=1.0):
    """OHLC proxy. Prior completed M1 spread translated from points.
    Same candle touching stop and target -> stop. No favorable target in limit fill minute.
    Missing minutes -> unknown, not silently skipped; reserve possible holding period."""
    t=e['t'];side=e['side'];expiry=t+3600;hold=hold_hours*3600
    i=int(np.searchsorted(m.t,t));base=dict(status='NO_ENTRY_DATA',t=t,fill='',exit='',risk='',R='',reason='NO_NEXT_MINUTE',reserve=t)
    if i>=len(m.t) or m.t[i]!=t or i==0 or m.t[i-1]!=t-60:return base
    def sp(k):return max(0,float(m.sp[k-1]))*point*spread_mult
    def q(k,kind,exit_quote=False):
        value={'o':m.o,'h':m.h,'l':m.l}[kind][k]
        # buy opens at ask, sells close at ask
        return float(value)+(sp(k) if (side==-1 if exit_quote else side==1) else 0.)
    # Sell stop is an ask price; add observed spread to structural bid stop.
    stop=round_grid(e['stop_bid']+(sp(i) if side==-1 else 0.),point,side==-1)
    fill=i
    if mode=='REFINED_LIMIT':
        if e['limit'] is None:return dict(base,status='INVALID',reason='NO_REFINED_ZONE')
        entry=round_grid(e['limit'],point,side==-1)
        # Orders must have been passive at signal close (prior completed bar).
        last_quote=float(m.c[i-1])+(sp(i) if side==1 else 0.)
        if side*(last_quote-entry)<=0:return dict(base,status='INVALID',reason='NOT_PASSIVE')
        if side*(entry-stop)<=0:return dict(base,status='INVALID',reason='STOP_WRONG_SIDE')
        fill=None; j=i
        while j<len(m.t) and m.t[j]<expiry:
            if j>i and m.t[j]-m.t[j-1]!=60:
                return dict(base,status='ORDER_UNKNOWN',reason='PENDING_GAP',reserve=min(expiry+hold,end))
            # A passive entry at limit, no favorable improvement assumed.
            if (side==1 and q(j,'l')<=entry) or (side==-1 and q(j,'h')>=entry):
                fill=j;break
            if (side==1 and q(j,'l',True)<=stop) or (side==-1 and q(j,'h',True)>=stop):
                return dict(base,status='CANCELLED',reason='STOP_ZONE_BEFORE_FILL',reserve=int(m.t[j])+60)
            j+=1
        if fill is None:
            if j>=len(m.t) or (j>i and m.t[j]-m.t[j-1]!=60 and m.t[j-1]+60<expiry):
                return dict(base,status='ORDER_UNKNOWN',reason='PENDING_GAP',reserve=min(expiry+hold,end))
            return dict(base,status='EXPIRED',reason='NO_RETEST',reserve=expiry)
    else:
        entry=q(i,'o')
    risk=side*(entry-stop)
    if risk<=0:return dict(base,status='INVALID',reason='STOP_WRONG_SIDE')
    target=round_grid(entry+side*target_R*risk,point,side==1)
    deadline=min(int(m.t[fill])+hold,end)
    r=dict(base,status='FILLED_UNKNOWN',fill=int(m.t[fill]),entry=entry,stop=stop,target=target,
           risk=risk,exit=deadline,reason='PATH_GAP',reserve=deadline)
    k=fill
    while k<len(m.t) and m.t[k]<deadline:
        if k>fill and m.t[k]-m.t[k-1]!=60:return r
        op,hi,lo=(q(k,d,True) for d in ('o','h','l'))
        stop_hit=lo<=stop if side==1 else hi>=stop
        target_hit=hi>=target if side==1 else lo<=target
        if stop_hit:
            px=min(op,stop) if side==1 else max(op,stop)
            why='BOTH_STOP_FIRST' if target_hit else 'STOP'
        elif target_hit and not (mode=='REFINED_LIMIT' and k==fill):
            px=target;why='TARGET'
        else:
            k+=1;continue
        return dict(r,status='RESOLVED',exit=int(m.t[k])+60,R=side*(px-entry)/risk,reason=why,reserve=int(m.t[k])+60)
    if k>=len(m.t) or m.t[k]!=deadline or (k>fill and m.t[k]-m.t[k-1]!=60):return r
    if deadline>=end:return dict(r,reason='END')
    px=q(k,'o',True)
    # If a time exit and protective stop cross at the opening quote, the actual quote is used.
    return dict(r,status='RESOLVED',exit=deadline,R=side*(px-entry)/risk,reason='TIME',reserve=deadline+60)

def stats(rr,cost):
    actual=[r for r in rr if r['status']=='RESOLVED']
    unknown=sum(r['status']=='FILLED_UNKNOWN' for r in rr)
    pending=sum(r['status']=='ORDER_UNKNOWN' for r in rr)
    no_data=sum(r['status']=='NO_ENTRY_DATA' for r in rr)
    values=np.asarray([r['R']-cost for r in actual])
    stress=np.asarray([r['R']-cost if r['status']=='RESOLVED' else -1-cost for r in rr if r['status'] in ('RESOLVED','FILLED_UNKNOWN','ORDER_UNKNOWN')])
    eq=np.r_[0.,np.cumsum(stress)];gain=float(values[values>0].sum());loss=-float(values[values<0].sum())
    return dict(signals_taken=len(rr),resolved=len(actual),filled_unknown=unknown,order_unknown=pending,no_entry_data=no_data,
                invalid=sum(r['status']=='INVALID' for r in rr),expired=sum(r['status']=='EXPIRED' for r in rr),
                wins=int((values>0).sum()),win_pct=round(100*float((values>0).mean()),3) if len(values) else '',
                net_R=round(float(values.sum()),6),mean_R=round(float(values.mean()),6) if len(values) else '',
                PF=round(gain/loss,4) if loss else '',stress_R=round(float(stress.sum()),6),
                stress_DD_R=round(float((np.maximum.accumulate(eq)-eq).max()),6),
                targets=sum(r.get('reason')=='TARGET' for r in actual),stops=sum(r.get('reason') in ('STOP','BOTH_STOP_FIRST') for r in actual),
                timed=sum(r.get('reason')=='TIME' for r in actual))

def run(z,out,start,end,split):
    meta=json.loads(z.read('metadata.json'))
    assert meta['server']=='DerivBVI-Server','wrong feed'
    all_summary=[];all_rows=[];candidate_rows=[]
    for symbol in ('XAUUSD','BTCUSD'):
        point=next(float(x['point']) for x in meta['symbols'] if x['symbol']==symbol)
        bars={tf:Series(z,symbol,tf) for tf in TF};m=bars['M1']
        zones={tf:zone_list(bars[tf],m) for tf in ('M30','H1','H4')}
        # Equal common end for every variant: leave 25h for pending and 24h max hold.
        for model in MODELS:
            events=make_events(bars,zones,model,start,end-25*3600,point)
            candidate_rows.extend(dict(symbol=symbol,**ev) for ev in events)
            print(symbol,model,'candidates',len(events),'fresh',sum(e['fresh'] for e in events),flush=True)
            cache={}
            for filt in ('ALL_ACTIVE','FRESH_BEFORE_REACTION'):
                for entry in ENTRY:
                    for tr in TARGETS:
                        for hold in HOLDS:
                            rr=[];reserve=-1
                            for ei,e in enumerate(events):
                                if filt=='FRESH_BEFORE_REACTION' and not e['fresh']:continue
                                if e['t']<reserve:continue
                                k=(ei,entry,tr,hold)
                                if k not in cache:cache[k]=simulate(e,m,point,entry,tr,hold,end)
                                r=cache[k];reserve=r['reserve']
                                rr.append(dict(symbol=symbol,**e,filter=filt,entry_mode=entry,target_R=tr,hold_hours=hold,**{k:v for k,v in r.items() if k!='t'}))
                            all_rows.extend(rr)
                            for sample,rs in [('ALL',rr),('SEP_NOT_TRADE_SAMPLE',[r for r in rr if r['t']<split]),('OCT_DEC_DISCOVERY',[r for r in rr if r['t']>=split])]:
                                for cost in COSTS:
                                    all_summary.append(dict(symbol=symbol,model=model,filter=filt,entry_mode=entry,target_R=tr,hold_hours=hold,sample=sample,cost_R=cost,**stats(rs,cost)))
    csvout(out/'summary.csv',all_summary);csvout(out/'trades.csv',all_rows);csvout(out/'candidates.csv',candidate_rows)
    (out/'settings.json').write_text(json.dumps(dict(source='DerivBVI-Server',start=iso(start),end_exclusive=iso(end),latest_signal_before=iso(end-25*3600),split=iso(split),
        models=MODELS,entry=ENTRY,targets=TARGETS,max_hold_hours=HOLDS,extra_cost_R=COSTS,zone_age_bars=20,
        disclosure='Mechanical proxies, not confirmed Moses rules. Prior completed bar spread (not actual bid/ask tick path). Adverse same-minute ambiguity; no favorable target in limit fill minute; possible unresolved path gaps stressed at -1R plus cost only, not worst case. No stacking, true portfolio sizing, commission schedule or tick replay. Multiple configurations explored on same historical period; September is outside his observed trades but not prospective. All timeframes native. Consumed and invalidated zones evaluated only through completed M1 candles; missing history may distort zone freshness. Local FMD uses the extreme of 4 confirmation candles plus last opposite candle if older, buffered 10% median prior range. Pending midpoint of last opposite candle (research interpretation). No other HTF filters.'),indent=2),encoding='utf8')
    print('Saved',out,'with',len(all_summary),'summary rows',flush=True)

def self_test():
    assert round_grid(1.23456,.0001,False)==1.2345000000000002 or abs(round_grid(1.23456,.0001,False)-1.2345)<1e-10
    class Fake:pass
    m=Fake();m.t=np.arange(7)*60;m.o=np.array([100.,100.,100.,100.,100.,100.,100.]);m.h=np.array([100.,104.,104.,104.,104.,104.,104.]);m.l=np.array([100.,98.,98.,98.,98.,98.,98.]);m.c=m.o.copy();m.sp=np.zeros(7)
    e=dict(t=60,side=1,stop_bid=99.,limit=99.5)
    r=simulate(e,m,.01,'MARKET',2,8,6*60)
    assert r['status']=='RESOLVED' and r['R']==-1 and r['reason']=='BOTH_STOP_FIRST'
    r=simulate(e,m,.01,'REFINED_LIMIT',2,8,6*60)
    assert r['status']=='RESOLVED' and r['R']<0
    print('Self-tests passed.')

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--zip',default='moses_deriv_candles.zip');p.add_argument('--out',default='lowkey_backtest_results');p.add_argument('--self-test',action='store_true');a=p.parse_args()
 if a.self_test:self_test()
 else:
    out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):raise SystemExit('Output directory not empty; choose --out')
    with zipfile.ZipFile(a.zip) as z:run(z,out,stamp(START),stamp(END),stamp(SPLIT))
