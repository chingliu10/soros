#!/usr/bin/env python3
"""SOROS Lowkey Pyramid V1 research; offline only, no orders or live account.
Usage: py lowkey_pyramid_v1.py --zip moses_deriv_candles.zip --candidates candidates.csv
Needs numpy/pandas. Candidates are the original Lowkey R1 rules, not verified Moses signals.
"""
import argparse,json,math,zipfile
from pathlib import Path
import pandas as pd
import numpy as np

POINT=.01
HOLDS=8*3600
PLANS={'A_SINGLE':(1.,),'A_HALF_CONTROL':(.5,),'B_ONE_ADD':(.5,.5),'C_TWO_ADDS':(.5,.3,.2)}
THRESHOLDS=(.5,1.)
SETS={'C2_FRESH':('C2_HTF_M3_ENGINEERING',True),'C2_ALL':('C2_HTF_M3_ENGINEERING',False),
      'A_HTF_ALL':('A_HTF_SHIFT',False),'B_M30_ALL':('B_M30_SHIFT',False),'C_M3_SWEEP_ALL':('C_HTF_M3_SWEEP',False)}
EXITS={'STATIC_2R':(2.,False),'STATIC_4R':(4.,False),'BASKET_BE_2R':(2.,True)}
def grid(v,up):return (math.ceil(v/POINT-1e-9) if up else math.floor(v/POINT+1e-9))*POINT
def dt(t):return pd.to_datetime(t,unit='s',utc=True).isoformat()

class Feed:
    def __init__(self,path):
        with zipfile.ZipFile(path) as z:
            m=pd.read_csv(z.open('XAUUSD_M1.csv')).drop_duplicates('time').sort_values('time')
            b=pd.read_csv(z.open('XAUUSD_M3.csv')).drop_duplicates('time').sort_values('time')
        self.t=m.time.to_numpy(np.int64);self.o=m.open.to_numpy(float);self.h=m.high.to_numpy(float);self.l=m.low.to_numpy(float);self.c=m.close.to_numpy(float)
        self.sp=np.r_[np.nan,m.spread.to_numpy(float)[:-1]*POINT]
        self.breaks={}
        for j in range(3,len(b)):
            a=b.iloc[j-3:j+1]
            if not np.all(np.diff(a.time)==180):continue
            side=1 if a.close.iloc[-1]>a.high.iloc[:-1].max() else -1 if a.close.iloc[-1]<a.low.iloc[:-1].min() else 0
            if side:self.breaks[int(a.time.iloc[-1])+180]=side
    def idx(self,t):return int(np.searchsorted(self.t,t))
    def exit_quote(self,k,side,kind='o'):return float(getattr(self,kind)[k]+(self.sp[k] if side==-1 else 0))
    def entry_quote(self,k,side):return float(self.o[k]+(self.sp[k] if side==1 else 0))

def simulate(e,f,plan,target_R,be):
    side=int(e.side);t=int(e.t);i=f.idx(t); deadline=t+HOLDS
    base={'status':'NO_ENTRY_DATA','reason':'MISSING_ENTRY','reserve':t+60,'budget_used':0.,'adds':0,'units':0.,'entry_price':np.nan,'base_risk':np.nan,'R':np.nan,'peak_open_risk':0.,'exit_time':np.nan,'add_times':'','add_prices':'','BE_armed':False}
    if i>=len(f.t) or f.t[i]!=t or i==0 or f.t[i-1]!=t-60:return base
    entry=f.entry_quote(i,side);orig_stop=grid(float(e.stop_bid)+(f.sp[i] if side==-1 else 0),side==-1)
    risk=side*(entry-orig_stop)
    if risk<=0:return dict(base,status='INVALID',reason='STOP_WRONG_SIDE')
    target=grid(entry+side*target_R*risk,side==1)
    stop=orig_stop;legs=[(entry,plan[0]/risk,plan[0],t)];armed=False
    def finish(status,reason,reserve,when=np.nan,px=None):
        total_units=sum(l[1] for l in legs);used=sum(l[2] for l in legs)
        value=sum(side*(px-l[0])*l[1] for l in legs) if px is not None else np.nan
        # Each tranche is sized against original stop; aggregate nominal risk never exceeds 1R.
        assert used<=1+1e-9 and abs(sum(side*(l[0]-orig_stop)*l[1] for l in legs)-used)<1e-7
        return dict(base,status=status,reason=reason,reserve=reserve,budget_used=used,adds=len(legs)-1,units=total_units,entry_price=entry,base_risk=risk,R=value,peak_open_risk=used,exit_time=when,
                    add_times=';'.join(str(l[3]) for l in legs[1:]),add_prices=';'.join(str(round(l[0],3)) for l in legs[1:]),BE_armed=armed)
    def reached(px,level,up):return (px>=level if up else px<=level)
    k=i
    while k<len(f.t):
        now=int(f.t[k])
        if (k>i and now-f.t[k-1]!=60) or now>deadline:
            return finish('FILLED_UNKNOWN','PATH_GAP',deadline)
        op=f.exit_quote(k,side);hi=f.exit_quote(k,side,'h');lo=f.exit_quote(k,side,'l')
        if now==deadline:
            return finish('RESOLVED','TIME',now+60,now,op)
        # Existing stops/targets take precedence at the open. Never add after target/stop crossed.
        if side*(op-stop)<=0:return finish('RESOLVED','STOP_OPEN',now+60,now,op)
        if side*(op-target)>=0:return finish('RESOLVED','TARGET_OPEN',now+60,now,target)
        if k>i:
            prev_q=f.exit_quote(k-1,side,'c')
            move=side*(prev_q-entry)/risk
            # Confirmation at a CLOSED M3 bar. Only one add per M3 confirmation.
            if len(legs)<len(plan) and f.breaks.get(now)==side and move>=THRESHOLDS[len(legs)-1]:
                new=f.entry_quote(k,side)
                # Don't buy above target, sell below target, or add on a gap reversal.
                # Require new entry favourable vs prior tranche and base distance still met.
                if side*(op-entry)>=THRESHOLDS[len(legs)-1]*risk and side*(new-legs[-1][0])>=POINT-1e-8 and side*(target-new)>0 and side*(new-orig_stop)>0:
                    fraction=plan[len(legs)];legs.append((new,fraction/(side*(new-orig_stop)),fraction,now))
            # Activate basket BE only after a completed M3 bar at +1 base R.
            if be and now%180==0 and move>=1.:armed=True
            if armed:
                avg=sum(x[0]*x[1] for x in legs)/sum(x[1] for x in legs)
                level=grid(avg,side==1)
                stop=max(stop,level) if side==1 else min(stop,level)
                # If the new stop cannot be placed because current quote has passed it,
                # close at the observed opening quote, not at the desired stop.
                if side*(op-stop)<=0:return finish('RESOLVED','BE_OPEN',now+60,now,op)
        # Within-minute order unknown: stop before target, including newly added tranche.
        hit_stop=(lo<=stop if side==1 else hi>=stop)
        hit_target=(hi>=target if side==1 else lo<=target)
        if hit_stop:return finish('RESOLVED','BOTH_STOP_FIRST' if hit_target else 'STOP',now+60,now+60,stop)
        if hit_target:return finish('RESOLVED','TARGET',now+60,now+60,target)
        k+=1
    return finish('FILLED_UNKNOWN','END_DATA',deadline)

def select_events(events,f,target):
    """Use identical signals for all models; baseline's holding interval gates next setup."""
    selected=[];reserve=-1
    for e in events.itertuples(index=False):
        if e.t<reserve:continue
        r=simulate(e,f,(1.,),target,False);reserve=r['reserve'];selected.append((e,r))
    return selected

def summarize(g,cost):
    g=g.sort_values('t')
    resolved=g.status=='RESOLVED';filled=g.status.isin(['RESOLVED','FILLED_UNKNOWN'])
    v=(g.R-cost*g.budget_used)[resolved]
    net_stress=np.where(resolved,g.R-cost*g.budget_used,np.where(filled,-g.budget_used*(1+cost),0.))
    full_stress=np.where(resolved,g.R-cost*g.budget_used,np.where(filled,-1-cost,0.))
    eq=np.r_[0,np.cumsum(net_stress)]
    pf=v[v>0].sum()/(-v[v<0].sum()) if (v<0).any() else np.nan
    return {'taken':len(g),'resolved':int(resolved.sum()),'unknown':int((g.status=='FILLED_UNKNOWN').sum()),'invalid_or_no_data':int((~filled).sum()),'added_campaigns':int((g.adds>0).sum()),'two_add_campaigns':int((g.adds==2).sum()),'mean_budget_used':g.loc[filled,'budget_used'].mean(),'resolved_net_R':v.sum(),'win_pct':100*(v>0).mean() if len(v) else np.nan,'PF':pf,'stress_R':net_stress.sum(),'full_budget_unknown_stress_R':full_stress.sum(),'stress_DD_R':(np.maximum.accumulate(eq)-eq).max(),'stress_R_per_deployed_budget':net_stress.sum()/g.budget_used.sum() if g.budget_used.sum()>0 else np.nan}

def paired_ci(g,ref,rng,cost=.05):
    a=g.copy();a['v']=np.where(a.status=='RESOLVED',a.R-cost*a.budget_used,np.where(a.status=='FILLED_UNKNOWN',-a.budget_used*(1+cost),0.))
    b=ref.copy();b['refv']=np.where(b.status=='RESOLVED',b.R-cost*b.budget_used,np.where(b.status=='FILLED_UNKNOWN',-b.budget_used*(1+cost),0.))
    a=a.merge(b[['t','refv']],on='t',validate='one_to_one');a['delta']=a.v-a.refv;a['date']=pd.to_datetime(a.t,unit='s',utc=True).dt.strftime('%Y-%m-%d')
    d=a.groupby('date').delta.agg(['sum','count'])
    if len(d)<2:return (a.delta.mean(),np.nan,np.nan)
    ii=rng.integers(0,len(d),(10000,len(d)))
    v=d['sum'].to_numpy()[ii].sum(axis=1)/d['count'].to_numpy()[ii].sum(axis=1)
    return (a.delta.mean(),*np.quantile(v,[.025,.975]))

def selftest():
    # Synthetic monotonic path: add slots must size by their own distance to original stop.
    class F:
        t=np.arange(0,600,60,dtype=np.int64);o=np.array([100,100,101,106,108,112,114,121,122,123],float);h=o+.1;l=o-.1;c=o;sp=np.zeros(10);breaks={180:1,360:1}
        def idx(self,t):return int(np.searchsorted(self.t,t))
        def entry_quote(self,k,side):return self.o[k]
        def exit_quote(self,k,side,kind='o'):return getattr(self,kind)[k]
    from types import SimpleNamespace
    # Prior bar at t=120 closes at 106? adjust to hit threshold before 180.
    F.c=F.o.copy();F.c[2]=106;F.c[5]=111;F.o[2]=106;F.h[2]=106.1;F.l[2]=105.9;F.o[3]=106;F.h[3]=106.1;F.l[3]=105.9;F.o[6]=114;F.h[6]=114.1;F.l[6]=113.9
    e=SimpleNamespace(side=1,t=60,stop_bid=90.)
    r=simulate(e,F(),PLANS['C_TWO_ADDS'],2,False)
    assert r['status']=='RESOLVED' and r['adds']==2 and abs(r['budget_used']-1)<1e-8 and r['R']>0,r
    # Same minute stop + target uses stop, not target.
    F.h=F.h.copy();F.l=F.l.copy();F.h[1]=125;F.l[1]=89
    r=simulate(e,F(),PLANS['A_SINGLE'],2,False)
    assert r['reason']=='BOTH_STOP_FIRST' and abs(r['R']+1)<1e-8,r

def main():
    p=argparse.ArgumentParser();p.add_argument('--zip',default='upload/moses_deriv_candles.zip');p.add_argument('--candidates',default='lowkey_backtest_results/candidates.csv');p.add_argument('--out',default='lowkey_pyramid_v1_results');a=p.parse_args();selftest()
    f=Feed(a.zip);d=pd.read_csv(a.candidates);d=d[d.symbol=='XAUUSD'].sort_values('t').copy()
    out=Path(a.out);out.mkdir(exist_ok=True)
    d.to_csv(out/'source_candidates_xauusd.csv',index=False)
    rows=[];selected_rows=[]
    for setname,(model,fresh) in SETS.items():
        events=d[d.model==model];events=events[events.fresh] if fresh else events
        schedules={target:select_events(events,f,target) for target in (2.,4.)}
        print(setname,'candidates',len(events),'scheduled 2R',len(schedules[2.]),'4R',len(schedules[4.]),flush=True)
        for policy,(target,be) in EXITS.items():
            for e,ref in schedules[target]:
                for name,plan in PLANS.items():
                    r=ref if name=='A_SINGLE' and not be else simulate(e,f,plan,target,be)
                    rows.append(dict(signal_set=setname,policy=policy,model=name,t=int(e.t),time=dt(e.t),side=int(e.side),fresh=bool(e.fresh),zone_tf=e.zone_tf,**r))
    r=pd.DataFrame(rows);r.to_csv(out/'trades.csv',index=False)
    r['sample']=np.where(r.time<'2026-10-01','SEP','OCT_DEC')
    rr=pd.concat([r,r.assign(sample='ALL')]);summ=[];pairs=[];rng=np.random.default_rng(20261223)
    for keys,g in rr.groupby(['signal_set','policy','sample','model']):
        for cost in [0.,.05,.10]:
            summ.append(dict(zip(['signal_set','policy','sample','model'],keys),cost_R=cost,**summarize(g,cost)))
    for keys,g in rr.groupby(['signal_set','policy','sample']):
        for name in ['B_ONE_ADD','C_TWO_ADDS']:
            for reference in ['A_SINGLE','A_HALF_CONTROL']:
                a0=g[g.model==name];b=g[g.model==reference]
                mean,lo,hi=paired_ci(a0,b,rng)
                pairs.append(dict(zip(['signal_set','policy','sample'],keys),model=name,reference=reference,mean_paired_stress_delta=mean,day_bootstrap_CI_low=lo,day_bootstrap_CI_high=hi,n=len(a0)))
    s=pd.DataFrame(summ);s.to_csv(out/'summary.csv',index=False);pd.DataFrame(pairs).to_csv(out/'paired_comparisons.csv',index=False)
    notes={'primary':'C2_FRESH, STATIC_2R, extra 0.05R per 1R deployed. Original strict Lowkey zone + M3 sweep/shift fresh signal. Other sets/exit policies exploratory. Max hold 8h. September is outside Moses report but has been examined in earlier research, not untouched validation.',
    'entry':'All strategies receive identical candidate signals available at close; base fills next M1 open. Candidate file generated by earlier Lowkey R1 proxy; not by known Moses rules.',
    'models':PLANS,'addition':'One add after a CLOSED M3 continuation break (close beyond high/low of prior 3 consecutive M3 bars) plus +0.5R; two-add has second at +1R, separate confirmation. Threshold measured in base entry-stop distance, both previous close and current exit quote must pass threshold. New entry must improve directional price vs previous tranche. Add uses its current quote; original stop distance sizes each tranche, no leverage/risk expansion.',
    'risk':'Nominal budget 1R; half control deploys 0.5R. A 100%; B 50/50%; C 50/30/20%. Max allocated risk <=1R ignoring gap/slippage and extra execution cost. No reallocation after BE. All positions exit together. No minimum lot constraints, margin, swaps, latency, tick path or account simulation.',
    'exit':'Common price target relative to base entry (2R or 4R); common structural original stop. Basket BE variant activates at completed M3 +1R favourable move, moves stop to volume-weighted entry (rounded favourably), no retreat. Not guaranteed zero after costs. If new stop is already crossed, close at quote. Intraminute simultaneous stop/target resolved adversely; quote gap -> unresolved; no favorable same-minute sequencing assumed.',
    'schedule':'For each set/target, single full-risk STATIC model defines busy intervals for every variant; avoids overlapping positions and changing signal samples (even after earlier BE exit). Multiple signal sets overlap and are separate experiments.',
    'costs':'Lagged minute spread included, stress extra 0/0.05/0.10R times fraction of risk deployed. Unresolved filled path charged negative deployed-risk budget plus cost, or full budget in additional sensitivity. Gap losses can exceed either assumption.',
    'inference':'Paired differences on same scheduled signals at 0.05R cost, approximate 95% day-cluster bootstrap intervals. Selection across multiple conditions, no forward independent validation. Resolved-only PF/win; stress P/L and drawdown include nominal unknown-loss penalty.'}
    (out/'methodology.json').write_text(json.dumps(notes,indent=2))
    print(s[(s['sample']=='ALL')&(s.cost_R==.05)][['signal_set','policy','model','taken','resolved','unknown','added_campaigns','two_add_campaigns','mean_budget_used','stress_R','stress_DD_R','PF']].round(3).to_string(index=False))
if __name__=='__main__':main()
