#!/usr/bin/env python3
"""Frozen Model B validation on Deriv XAUUSD, with original research modules unchanged.
Run beside mt5_lowkey_historical_research.py and lowkey_pyramid_v1.py.
No trading or parameter search.
"""
import argparse,hashlib,json,zipfile
from pathlib import Path
import pandas as pd
import numpy as np
import mt5_lowkey_historical_research as base
import lowkey_pyramid_v1 as pyramid

def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--zip',default='upload/lowkey_holdout_deriv.zip')
    p.add_argument('--out',default='lowkey_pyramid_holdout_results')
    a=p.parse_args();out=Path(a.out);out.mkdir(exist_ok=True)
    if any(out.iterdir()):raise SystemExit('Choose an empty output directory')
    pyramid.selftest();base.self_test()
    end=base.stamp('2026-09-01');requested=base.stamp('2026-01-01')
    with zipfile.ZipFile(a.zip) as z:
        meta=json.loads(z.read('metadata.json'))
        assert meta['server']=='DerivBVI-Server'
        assert [x for x in meta['symbols'] if x['symbol']=='XAUUSD' and x['point']==.01 and x['contract_size']==100]
        bars={tf:base.Series(z,'XAUUSD',tf) for tf in ('M1','M3','H1','H4')}
    m=bars['M1'];available=int(m.t[0])
    # Same 7-day warm-up minimum as the original discovery dataset, round upward to UTC day.
    start=max(requested,((available+7*86400+86399)//86400)*86400)
    if start>=end-25*3600:raise SystemExit('Insufficient covered data')
    dates=pd.to_datetime(m.t,unit='s',utc=True);months=dates.strftime('%Y-%m')
    mcounts=pd.Series(months).value_counts().sort_index().rename_axis('month').reset_index(name='M1_bars')
    mcounts.to_csv(out/'monthly_coverage.csv',index=False)
    m1=pd.DataFrame({'bucket':m.t//180*180,'o':m.o,'h':m.h,'l':m.l,'c':m.c})
    a3=m1.groupby('bucket').agg(n=('o','size'),o=('o','first'),h=('h','max'),l=('l','min'),c=('c','last'))
    b=bars['M3'];native=pd.DataFrame({'o':b.o,'h':b.h,'l':b.l,'c':b.c},index=b.t)
    full=a3[a3.n==3].join(native,how='inner',lsuffix='_m1',rsuffix='_m3')
    diff=np.max(np.abs(np.column_stack([full[k+'_m1']-full[k+'_m3'] for k in 'ohlc'])),axis=1)
    print('M1 starts',base.iso(available),'-> simulation start',base.iso(start),'M3 full matches',sum(diff<.011),'/',len(diff),flush=True)
    if len(diff)<100 or (diff>.011).mean()>.01:raise SystemExit('Candle matching unreliable')
    # Fixed C2_FRESH rules ONLY. Same common cutoff and identical static single
    # entry scheduling as original Lowkey Pyramid V1.
    zones={tf:base.zone_list(bars[tf],m) for tf in ('H1','H4')}
    candidates=base.make_events(bars,zones,'C2_HTF_M3_ENGINEERING',start,end-25*3600,.01)
    d=pd.DataFrame([dict(symbol='XAUUSD',**e) for e in candidates]).sort_values('t')
    d.to_csv(out/'candidates.csv',index=False)
    d=d[d.fresh]
    print('C2 candidates',len(candidates),'fresh',len(d),flush=True)
    f=pyramid.Feed(a.zip)
    schedule=pyramid.select_events(d,f,2.)
    rr=[]
    # Frozen Model B and pre-existing comparison controls: no selection between variants.
    for e,ref in schedule:
        for name in ['A_SINGLE','A_HALF_CONTROL','B_ONE_ADD']:
            r=pyramid.simulate(e,f,pyramid.PLANS[name],2.,True)
            rr.append(dict(model=name,t=int(e.t),time=base.iso(e.t),side=int(e.side),zone_tf=e.zone_tf,**r))
    r=pd.DataFrame(rr);r.to_csv(out/'trades.csv',index=False);r['month']=r.time.str[:7]
    periods={'ALL_AVAILABLE':r,'MAY_AUG_FULL_MONTHS':r[r.month>='2026-05'],
             'APR_PARTIAL':r[r.month=='2026-04']}
    periods.update({mo:r[r.month==mo] for mo in sorted(set(r.month))})
    s=[]
    for label,b in periods.items():
        for name,g in b.groupby('model'):
            for cost in [0.,.05,.10]:
                s.append(dict(period=label,model=name,cost_R=cost,**pyramid.summarize(g,cost)))
    s=pd.DataFrame(s);s.to_csv(out/'summary.csv',index=False)
    rng=np.random.default_rng(20261223);pairs=[]
    for name,b in periods.items():
        if len(b)==0:continue
        for ref in ['A_SINGLE','A_HALF_CONTROL']:
            mean,lo,hi=pyramid.paired_ci(b[b.model=='B_ONE_ADD'],b[b.model==ref],rng)
            pairs.append(dict(period=name,reference=ref,mean_paired_stress_delta=mean,day_bootstrap_CI_low=lo,day_bootstrap_CI_high=hi))
    pd.DataFrame(pairs).to_csv(out/'paired.csv',index=False)
    winner=r[r.model=='B_ONE_ADD'].sort_values('t').copy()
    # Nominal stress convention as frozen research. Costs on risk fractions actually deployed.
    winner['stress_R']=np.where(winner.status=='RESOLVED',winner.R-.05*winner.budget_used,np.where(winner.status=='FILLED_UNKNOWN',-1.05*winner.budget_used,0.))
    winner['cum_stress_R']=winner.stress_R.cumsum()
    winner[['time','month','status','adds','budget_used','R','stress_R','cum_stress_R']].to_csv(out/'model_b_equity.csv',index=False)
    notes={'strategy':'FROZEN C2_FRESH, B_ONE_ADD (0.5 + 0.5 risk allocation), BASKET_BE_2R, 8-hour cap, 0.05R cost per deployed risk, plus 0.10R cost stress. No changes to zone, confirmation, stop, target, fill, schedule or basket BE rules.',
           'requested_start':base.iso(requested),'available_M1_start':base.iso(available),'scored_start':base.iso(start),
           'requested_end_exclusive':base.iso(end),'signal_cutoff':base.iso(end-25*3600),
           'complete_M3_bars_compared':len(diff),'matched_M3_bars':int(sum(diff<.011)),
           'limitations':'Missing Jan to early April M1; April partial after 7+ day warmup and May-Aug complete calendar months. OHLC quote approximations; no exact tick path, latency, contract lot constraints, real margin or portfolio simulation. Nominal gap penalty not worst case. Historical holdout independent of original discovery sample, not prospective demo validation. Controls are comparisons only.',
           'sha256':{str(p):sha(p) for p in [a.zip,base.__file__,pyramid.__file__]}}
    (out/'methodology.json').write_text(json.dumps(notes,indent=2))
    print(s[(s.cost_R==.05)&(s.period.isin(['ALL_AVAILABLE','MAY_AUG_FULL_MONTHS','2026-04','2026-05','2026-06','2026-07','2026-08']))][['period','model','taken','resolved','unknown','added_campaigns','win_pct','stress_R','full_budget_unknown_stress_R','stress_DD_R','PF']].round(3).to_string(index=False),flush=True)
if __name__=='__main__':main()
