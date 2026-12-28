"""Frozen, causal, read-only Moses-inspired opportunity detector.

Time values are UTC seconds, candle timestamps are openings. No trade execution,
account data, future candles, profitability or learned trade-history labels.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import numpy as np

STRATEGY_ID='moses_2024_v1'
MODEL='MOSES_2024_PARENT_STRUCTURE_V1'
RUNNER_MODULE='soros_engine.moses_signals'
SIGNALS_ONLY=True
DEMO_ONLY=True
WARMUP_DAYS=3
COLUMNS=('time','open','high','low','close')
DTYPE=[('time','i8')]+[(k,'f8') for k in COLUMNS[1:]]
PERIODS={'M1':60,'M5':300,'M15':900,'M30':1800}
ZONE_LIFETIME=8*3600
CONTACT_WINDOW=30*60
SWEEP_WINDOW=90*60
RETEST_WINDOW=30*60

def closed(rows,period,through):
    a=np.empty(len(rows),dtype=DTYPE)
    for k in COLUMNS:a[k]=rows[k]
    a=a[np.argsort(a['time'],kind='stable')]
    if len(a)>1 and np.any(np.diff(a['time'])==0):raise ValueError('Duplicate candle timestamps')
    a=a[a['time']+period<=through]
    if len(a) and (np.any(a['time']%period) or any(not np.all(np.isfinite(a[k])) for k in COLUMNS[1:]) or
        np.any(a['low']>np.minimum(a['open'],a['close'])) or np.any(a['high']<np.maximum(a['open'],a['close'])) or np.any(a['low']<=0)):
        raise ValueError('Invalid or misaligned closed candle data')
    return a

def m30_from_m15(a):
    if len(a)<2:return np.empty(0,dtype=DTYPE)
    idx=np.flatnonzero((a['time'][:-1]%1800==0)&(np.diff(a['time'])==900))
    out=np.empty(len(idx),dtype=DTYPE)
    out['time']=a['time'][idx];out['open']=a['open'][idx];out['close']=a['close'][idx+1]
    out['high']=np.maximum(a['high'][idx],a['high'][idx+1]);out['low']=np.minimum(a['low'][idx],a['low'][idx+1])
    return out

def pivots(a,step):
    t,h,l=a['time'],a['high'],a['low'];H=np.zeros(len(a),bool);L=H.copy()
    if len(a)<5:return H,L
    ok=(t[4:]-t[:-4]==4*step)
    H[2:-2]=ok&(h[2:-2]>h[:-4])&(h[2:-2]>h[1:-3])&(h[2:-2]>=h[3:-1])&(h[2:-2]>=h[4:])
    L[2:-2]=ok&(l[2:-2]<l[:-4])&(l[2:-2]<l[1:-3])&(l[2:-2]<=l[3:-1])&(l[2:-2]<=l[4:])
    return H,L

def structures(a,step):
    t,o,h,l,c=(a[k] for k in COLUMNS);H,L=pivots(a,step)
    hs=[];ls=[];used=set();prior_break=0;prior_break_ix=-1000
    for i in range(1,len(a)):
        j=i-2
        if t[i]-t[i-1]!=step:hs=[];ls=[];prior_break=0;continue
        if j>=2 and t[i]-t[j]==2*step:
            if H[j]:hs.append(j)
            if L[j]:ls.append(j)
        hs=[k for k in hs if i-k<=48];ls=[k for k in ls if i-k<=48]
        if not hs or not ls:continue
        prior=0
        if len(hs)>=2 and len(ls)>=2:
            if h[hs[-1]]>h[hs[-2]] and l[ls[-1]]>l[ls[-2]]:prior=1
            if h[hs[-1]]<h[hs[-2]] and l[ls[-1]]<l[ls[-2]]:prior=-1
        if not prior and i-prior_break_ix<=48:prior=prior_break
        for side,idx,level in ((1,hs[-1],h[hs[-1]]),(-1,ls[-1],l[ls[-1]])):
            if (side,idx) in used or not(side*(c[i]-level)>0 and side*(c[i-1]-level)<=0):continue
            used.add((side,idx))
            cl='CHOCH' if prior==-side else 'BOS' if prior==side else 'UNKNOWN'
            prior_break=side;prior_break_ix=i
            ob=next((k for k in range(i-1,max(-1,i-9),-1) if t[i]-t[k]==(i-k)*step and side*(c[k]-o[k])<0),None)
            yield dict(ts=int(t[i]+step),side=side,classification=cl,break_level=float(level),
                       ob_lo=float(l[ob]) if ob is not None else None,ob_hi=float(h[ob]) if ob is not None else None,
                       ob_ts=int(t[ob]) if ob is not None else None)

def parent_context(a,step,m,tf):
    """Each parent starts AFTER its pivot confirmation. Distal close or gap ends it."""
    t,o,h,l,c=(a[k] for k in COLUMNS);mt=m['time']+60
    H,L=pivots(a,step);zones=[];choice={s:np.full(len(m),-1,dtype=int) for s in (1,-1)}
    contact={s:np.full(len(m),-1,dtype='i8') for s in (1,-1)}
    for j in np.flatnonzero(H|L):
        born=int(t[j+2]+step)
        for s in (1,-1):
            if not (L[j] if s==1 else H[j]):continue
            lo,hi=float(l[j]),float(h[j])
            i=np.searchsorted(mt,born,side='right');b=np.searchsorted(mt,born+ZONE_LIFETIME,side='right')
            if i>=b or mt[i]!=born+60:continue
            bad=np.r_[False,np.diff(mt[i:b])!=60]|((m['close'][i:b]<lo) if s==1 else (m['close'][i:b]>hi))
            failure=np.flatnonzero(bad)
            stop=i+failure[0] if len(failure) else b
            if stop<=i:continue
            # No signal after an invalidation. This is only used when evaluating its timestamp.
            z=dict(parent_id=f'{tf}:{born}:{s}',parent_tf=tf,parent_born=born,parent_lo=lo,parent_hi=hi,
                   end_exclusive=int(mt[stop]) if len(failure) else born+ZONE_LIFETIME+60)
            zid=len(zones);zones.append(z)
            ix=np.arange(i,stop)
            touch=(m['low'][i:stop]<=hi)&(m['high'][i:stop]>=lo)
            last=np.maximum.accumulate(np.where(touch,mt[i:stop],-1))
            best=(last>=0)&(mt[ix]-last<=CONTACT_WINDOW)&(last>=contact[s][ix])
            choice[s][ix[best]]=zid;contact[s][ix[best]]=last[best]
    return zones,choice,contact

def liquidity(m5,m30):
    """Observable level breaches: recent confirmed M30 swings and completed 4h range.
    Equal highs/lows are represented by their swing levels; not proof of resting orders.
    No synthetic sweep using a level that became known after the observation opened.
    """
    t,h,l=m30['time'],m30['high'],m30['low'];H,L=pivots(m30,1800)
    m=m5;sw={1:[], -1:[]};hi=[];lo=[];j=-1
    for i in range(1,len(m)):
        start=int(m['time'][i])
        while j+1<len(t) and t[j+1]+1800<=start:
            j+=1;k=j-2
            if k>=2:
                if H[k]:hi.append(k)
                if L[k]:lo.append(k)
        if j<0 or start-(t[j]+1800)>1800 or m['time'][i]-m['time'][i-1]!=300:continue
        hi=[k for k in hi if j-k<=48];lo=[k for k in lo if j-k<=48]
        rs={1:[(float(l[k]),'M30_SWING') for k in lo],-1:[(float(h[k]),'M30_SWING') for k in hi]}
        if j>=7 and t[j]-t[j-7]==7*1800:
            rs[1].append((float(l[j-7:j+1].min()),'4H_RANGE'));rs[-1].append((float(h[j-7:j+1].max()),'4H_RANGE'))
        for s in (1,-1):
            x=float(m['low'][i] if s==1 else m['high'][i]);p=float(m['close'][i-1])
            hits=[(level,kind) for level,kind in rs[s] if s*(p-level)>=0 and s*(x-level)<0]
            if hits:
                # Nearest crossed level to the old close; ties stable.
                level,kind=min(hits,key=lambda q:abs(p-q[0]))
                sw[s].append(dict(sweep_ts=start+300,sweep_level=level,sweep_type=kind,sweep_extreme=x,
                                  sweep_reclaimed=bool(s*(m['close'][i]-level)>0)))
    return sw

def session_label(ts):
    dt=datetime.fromtimestamp(ts,timezone.utc)
    labels=[]
    for zone,name in [('Europe/London','LONDON'),('America/New_York','NEW_YORK')]:
        local=dt.astimezone(ZoneInfo(zone))
        if 8<=local.hour<17 and local.weekday()<5:labels.append(name)
    return '+'.join(labels) if labels else 'OUTSIDE'

def scan(data,start,through):
    """Compute events from prior closed data, start <= event timestamp <= through.

    Candidate = zone contact then any LTF structural break.
    Retest = first completed M1 touch of LTF order-block proxy.
    Confirmed = retest + CHOCH + preceding directional liquidity breach.
    One event per timestamp/side/stage; source parent and break preserved.
    """
    a={tf:closed(data[tf],PERIODS[tf],through) for tf in ('M1','M5','M15')}
    a['M30']=m30_from_m15(a['M15']);m=a['M1'];mt=m['time']+60
    if not len(m) or not len(a['M5']) or not len(a['M15']):return []
    parents={tf:parent_context(a[tf],PERIODS[tf],m,tf) for tf in ('M15','M30')}
    sw=liquidity(a['M5'],a['M30']);swt={s:np.array([q['sweep_ts'] for q in sw[s]],dtype='i8') for s in (1,-1)}
    events=[]
    for tf in ('M1','M5'):
        for br in structures(a[tf],PERIODS[tf]):
            bt=br['ts'];s=br['side']
            if bt<start-RETEST_WINDOW or bt>through:continue
            i=np.searchsorted(mt,bt)
            if i>=len(mt) or mt[i]!=bt:continue
            possibilities=[]
            for htf,(zones,choice,contacts) in parents.items():
                zid=choice[s][i]
                if zid>=0:possibilities.append((int(contacts[s][i]),zones[zid]))
            if not possibilities:continue
            # Latest observed contact; favor M30 on ties, then latest confirmed zone.
            ct,z=max(possibilities,key=lambda x:(x[0],x[1]['parent_tf']=='M30',x[1]['parent_born']))
            j=np.searchsorted(swt[s],bt,side='left')-1
            sweep=sw[s][j] if j>=0 and bt-swt[s][j]<=SWEEP_WINDOW else {}
            base={k:v for k,v in z.items() if k!='end_exclusive'}
            base.update(br);base.update(sweep);base.update(direction='BUY' if s==1 else 'SELL',
                structure_tf=tf,break_ts=bt,contact_ts=ct,has_sweep=bool(sweep),
                setup_id=f"{z['parent_id']}:{tf}:{bt}")
            def emit(stage,ts,k):
                if ts<start:return
                row=dict(base,stage=stage,ts=int(ts),signal_price=float(m['close'][k]),session=session_label(ts))
                events.append(row)
            emit('CANDIDATE',bt,i)
            if br['ob_lo'] is None:continue
            end=min(z['end_exclusive']-1,bt+RETEST_WINDOW,through)
            for k in range(i+1,np.searchsorted(mt,end,side='right')):
                if mt[k]-mt[k-1]!=60:break
                if (m['close'][k]<br['ob_lo'] if s==1 else m['close'][k]>br['ob_hi']):break
                if m['low'][k]<=br['ob_hi'] and m['high'][k]>=br['ob_lo']:
                    emit('CONFIRMED' if br['classification']=='CHOCH' and sweep else 'RETEST_WATCH',int(mt[k]),k)
                    break
    # Candidate and retest stages are separate; a confirmed retest takes priority over a watch at the same time.
    chosen={}
    for e in sorted(events,key=lambda r:(r['ts'],r['side'],r['stage']!='CONFIRMED',r['structure_tf']!='M5',r['parent_id'])):
        key=(e['ts'],e['side'],'CANDIDATE' if e['stage']=='CANDIDATE' else 'RETEST')
        if key not in chosen:chosen[key]=e
    return sorted(chosen.values(),key=lambda r:(r['ts'],r['side'],r['stage']))
