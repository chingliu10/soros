// Read-only aggregation: never infer a signal, trade or missing gate from absent events.
const names={sniper_v1:'Sniper V1',lowkey_v1:'Lowkey V1',moses_2024_v1:'Moses 2024 V1',execution_probe_v1:'Execution Test'};
const label=s=>String(s||'Unreported').replaceAll('_',' ');
const text=x=>typeof x==='string'?x:'';
const stamp=x=>{const t=new Date(x);return x&&Number.isFinite(t.getTime())?t.toISOString().replace('T',' ').slice(0,19)+' UTC':'—';};
function group(rows,fn){const m=new Map();for(const r of rows){const k=fn(r);m.set(k,(m.get(k)||0)+1);}return [...m].map(([name,count])=>({name:label(name),count})).sort((a,b)=>b.count-a.count||a.name.localeCompare(b.name));}
function reason(e){
 const p=e.payload||{};
 if(e.event_type==='MOSES_OPPORTUNITY'){
  if(p.stage==='CONFIRMED')return 'Confirmed retest with CHoCH and observed prior liquidity breach.';
  if(p.stage==='RETEST_WATCH')return 'Retest observed; '+[p.classification!=='CHOCH'?'CHoCH not reported':null,p.has_sweep!==true?'prior directional sweep not reported':null].filter(Boolean).join('; ')+'.';
  if(p.stage==='CANDIDATE')return 'Parent-zone contact and lower-timeframe structural break. Retest not yet verified in this event.';
 }
 if(e.event_type==='BAR_DECISION'&&p.strategy==='moses_2024_v1'&&p.stage==='NO_SIGNAL')return 'No opportunity emitted on this closed minute. Individual failed gates were not reported.';
 return text(p.reason)||text(p.outcome)||text(p.stage)||text(p.action)||'See reported event details.';
}
function summarize(run,events,totals,worker,lastDecision,lastOpportunity){
 const decisions=events.filter(e=>e.event_type==='BAR_DECISION');
 const opportunities=events.filter(e=>e.event_type==='MOSES_OPPORTUNITY');
 const latest=lastDecision||decisions[0], newest=events[0], p=latest?.payload||{};
 const latestOpportunity=lastOpportunity||opportunities[0], op=latestOpportunity?.payload||{};
 const age=latest?Math.max(0,Math.floor((Date.now()-new Date(latest.occurred_at))/1000)):null;
 const stages=group(opportunities,r=>r.payload.stage);
 const outcomes=group(decisions,r=>r.payload.outcome);
 const signals=Number(totals.find(r=>r.event_type==='SIGNAL')?.count||0);
 const fills=Number(totals.find(r=>r.event_type==='FILL_CONFIRMED')?.count||0);
 const counts=totals.filter(r=>['BAR_DECISION','MOSES_OPPORTUNITY','SIGNAL','ENTRY_INTENT','FILL_CONFIRMED','PROTECTION_VERIFIED','POSITION_CLOSED','DATA_WAIT','SIGNAL_SKIPPED','HALT_NEW_ENTRIES','SAFETY_STOP'].includes(r.event_type)).map(r=>({name:label(r.event_type),count:Number(r.count)}));
 const report=(name,value,detail)=>({name,value,detail});
 let evidence=[];
 if(run?.strategy_version_id==='moses_2024_v1'&&latestOpportunity){
  evidence=[
   report('Parent-zone contact',op.parent_tf||'Unreported',op.parent_id||'No parent ID reported'),
   report('Structural break',op.classification||'Unreported',op.structure_tf||'No structure timeframe reported'),
   report('Prior liquidity breach',op.has_sweep===true?'Observed':op.has_sweep===false?'Not observed':'Unreported',op.sweep_type||'No breach type reported'),
   report('Order-block retest',['CONFIRMED','RETEST_WATCH'].includes(op.stage)?'Observed':op.stage==='CANDIDATE'?'Not yet reported':'Unreported',op.setup_id||'No setup ID reported'),
   report('Confirmed opportunity',op.stage==='CONFIRMED'?'Reported':'Not confirmed in this event',op.stage||'Unreported')
  ];
 }else if(run?.strategy_version_id==='sniper_v1'&&latest){
  const zone=p.latest_closed_m15_fvg;
  evidence=[report('Latest M15 FVG',zone?.status||'Unreported','Only reported diagnostic status'),
   report('Recent zone records',Array.isArray(p.recent_zones)?p.recent_zones.length:'Unreported','Reported diagnostic records'),
   report('Signal candidate records',Array.isArray(p.signal_candidates)?p.signal_candidates.length:'Unreported','Reported diagnostic records')];
 }else if(run?.strategy_version_id==='lowkey_v1'&&latest){
  evidence=[report('Module',p.stage||'Unreported','Reported module'),report('Signals this candle',Array.isArray(p.signals)?p.signals.length:'Unreported','Reported signal array')];
 }
 const format=e=>({...e,when:stamp(e.occurred_at),bar:stamp(e.payload?.bar_close_utc||e.payload?.decision_utc),summary:reason(e),stage:e.payload?.stage||e.payload?.outcome||'',setup:e.payload?.setup_id||''});
 return {runName:names[run?.strategy_version_id]||run?.strategy_version_id||'No run',latest:latest?format(latest):null,latestAge:age,
  latestOpportunity:latestOpportunity?format(latestOpportunity):null,newest:newest?format(newest):null,signals,fills,counts,stages,outcomes,evidence,
  decisions:decisions.map(format),opportunities:opportunities.map(format),events:events.map(format),sampleSize:events.length,
  status:!run?'No run selected':run.actual_state==='stopped'?'Historical run':!worker?.online?'Worker offline':latest?'Decision telemetry received':'Waiting for first decision'};
}
module.exports={summarize,stamp,names};
