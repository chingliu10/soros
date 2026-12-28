const {randomUUID}=require('node:crypto');
const MODES=new Set(['signals','demo','real']);
const SYMBOLS=new Set(['XAUUSD','XAUUSDm','XAUUSDc']);
const DESIRED=new Set(['running','paused','stopped']);
const ACTUAL=new Set(['requested','starting','running','paused','draining','stopped','error']);
const WORKER_STATES=new Set(['idle','starting','running','paused','draining','error','offline','stopped']);
function err(message,status=400){return Object.assign(new Error(message),{status});}
function num(v,max=1e9){const n=Number(v);if(v===null||v===''||!Number.isFinite(n)||n<=0||n>max)throw err('All execution limits must be positive numbers.');return n;}
function text(v,limit=200){return typeof v==='string'?v.slice(0,limit):'';}
function safeNumber(v){return typeof v==='number'&&Number.isFinite(v)?v:null;}
function ticket(v){const s=String(v??'');return /^\d{1,20}$/.test(s)?s:null;}
function validateAccount(w){
 if(!w||!w.online||Date.now()-new Date(w.last_seen).getTime()>30000||!w.account_login||!w.account_server)throw err('Worker and MT5 account must be online.',409);
}
function normalizeRun(body,w){
 const mode=body.mode,symbol=body.symbol;
 if(!MODES.has(mode)||!SYMBOLS.has(symbol)||!['sniper_v1','lowkey_v1','moses_2024_v1'].includes(body.strategy_version_id))throw err('Select an installed strategy and supported gold symbol.');
 validateAccount(w);
 if(body.strategy_version_id==='moses_2024_v1'&&(mode!=='signals'||Number(w.account_mode)!==0))throw err('Moses 2024 V1 requires demo-account signals only; no broker orders.',409);
 if(body.strategy_version_id==='lowkey_v1'&&(mode!=='signals'||Number(w.account_mode)!==0))throw err('Lowkey currently supports demo-account signals only. No orders.',409);
 if(w.symbol!==symbol && w.symbol!==null)throw err('Selected symbol does not match the worker-configured MT5 symbol.');
 if(mode==='demo'&&Number(w.account_mode)!==0)throw err('This worker is not connected to a demo account.',409);
 if(mode!=='signals'&&!w.algo_allowed)throw err('Enable MT5 Algo Trading and Python trading permissions first.',409);
 if(mode==='real'){
   if(Number(w.account_mode)!==2||!w.real_armed)throw err('Real account is not locally armed.',409);
   if(body.confirm_real!==('LIVE '+w.account_login+' '+w.account_server))throw err('Type the exact live account confirmation before creating a real run.');
 }
 return {mode,symbol,strategy_version_id:body.strategy_version_id,account_login:w.account_login,account_server:w.account_server,account_currency:w.account_currency,
    risk_money:mode==='signals'?null:num(body.risk_money),max_lots:mode==='signals'?null:num(body.max_lots,200),
    max_spread:mode==='signals'?null:num(body.max_spread,100),max_slippage:mode==='signals'?null:num(body.max_slippage,100)};
}
// Optional monitoring fields never change the strategy command or order path.
function monitoring(a){
 const observed=new Date(a.observed_at),now=Date.now();
 if(!a.observed_at||!Number.isFinite(observed.getTime())||now-observed.getTime()>40000||observed.getTime()-now>5000)return null;
 const login=text(a.login,30),server=text(a.server,120),currency=text(a.currency,8);
 if(!login||!server||!currency||!Number.isInteger(a.mode)||![0,1,2].includes(a.mode))return null;
 let positions=null,count=null;
 if(Number.isInteger(a.position_count)&&a.position_count>=0&&Array.isArray(a.positions)&&a.positions.length<=200&&a.positions.length===Math.min(a.position_count,200)){
  const rows=a.positions.map(p=>{
   if(!p||typeof p!=='object'||!ticket(p.ticket)||!text(p.symbol,50)||!['BUY','SELL','UNKNOWN'].includes(p.side))return null;
   const opened=new Date(p.opened_at);
   return {ticket:ticket(p.ticket),symbol:text(p.symbol,50),side:p.side,volume:safeNumber(p.volume),entry:safeNumber(p.entry),
    current:safeNumber(p.current),sl:safeNumber(p.sl),tp:safeNumber(p.tp),profit:safeNumber(p.profit),swap:safeNumber(p.swap),
    magic:text(p.magic,30),opened_at:Number.isFinite(opened.getTime())?opened.toISOString():null};
  });
  if(rows.every(Boolean)){positions=rows;count=a.position_count;}
 }
 return {login,server,mode:a.mode,currency,observed:observed.toISOString(),sampleTime:new Date(Math.floor(observed.getTime()/60000)*60000).toISOString(),
  balance:safeNumber(a.balance),equity:safeNumber(a.equity),floating:safeNumber(a.floating_profit),positions,count};
}
function repository(pool){
 async function gate(c){const row=(await c.query('SELECT active FROM system_maintenance WHERE id=1 FOR UPDATE')).rows[0];if(!row||row.active)throw err('System maintenance is active. New runs and resumes are blocked.',409);}
 async function tx(fn){const c=await pool.connect();try{await c.query('BEGIN');const result=await fn(c);await c.query('COMMIT');return result;}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}}
 return {
 async dashboard(workerId){
  const [workers,runs,events,trades,perf,decisions,snapshots,samples,mosesEvents]=await Promise.all([
   pool.query('SELECT * FROM workers ORDER BY id'),
   pool.query('SELECT * FROM bot_runs ORDER BY created_at DESC LIMIT 30'),
   pool.query("SELECT * FROM events WHERE event_type <> 'ENGINE_HEARTBEAT' ORDER BY occurred_at DESC LIMIT 60"),
   pool.query('SELECT t.*,r.mode,r.symbol,r.strategy_version_id,r.worker_id,r.account_login,r.account_server FROM trades t JOIN bot_runs r ON r.id=t.run_id ORDER BY COALESCE(t.closed_at,t.opened_at) DESC LIMIT 50'),
   pool.query("SELECT r.strategy_version_id,r.account_login,r.account_server,r.mode,t.currency,COUNT(*) AS trades,COUNT(CASE WHEN t.net_profit>0 THEN 1 END) AS wins,SUM(t.net_profit) AS net FROM trades t JOIN bot_runs r ON t.run_id=r.id WHERE t.closed_at IS NOT NULL AND t.net_profit IS NOT NULL GROUP BY r.strategy_version_id,r.account_login,r.account_server,r.mode,t.currency"),
   pool.query("SELECT * FROM events WHERE event_type='BAR_DECISION' ORDER BY occurred_at DESC LIMIT 50"),
   pool.query('SELECT * FROM worker_account_snapshots WHERE worker_id=$1',[workerId]),
   pool.query('SELECT s.* FROM account_equity_samples s JOIN workers w ON w.account_login=s.account_login AND w.account_server=s.account_server AND w.account_mode=s.account_mode AND w.account_currency=s.currency WHERE w.id=$1 ORDER BY s.sample_time DESC LIMIT 180',[workerId]),
   pool.query("SELECT * FROM events WHERE event_type='MOSES_OPPORTUNITY' AND worker_id=$1 ORDER BY occurred_at DESC LIMIT 50",[workerId])
  ]);
  return {workers:workers.rows,runs:runs.rows,events:events.rows,trades:trades.rows,performance:perf.rows,decisions:decisions.rows,mosesEvents:mosesEvents.rows,snapshot:snapshots.rows[0]||null,samples:samples.rows.reverse()};
 },
 async inspect(workerId,runId){
  const runs=(await pool.query('SELECT * FROM bot_runs WHERE worker_id=$1 ORDER BY created_at DESC LIMIT 100',[workerId])).rows;
  const run=runId?runs.find(r=>r.id===runId):runs.find(r=>r.actual_state!=='stopped')||runs[0];
  if(runId&&!run)throw err('Run not found for this worker.',404);
  if(!run)return {runs,run:null,events:[],totals:[],latestDecision:null,latestOpportunity:null};
  const [events,totals,latestDecision,latestOpportunity]=await Promise.all([
   pool.query('SELECT * FROM events WHERE run_id=$1 AND worker_id=$2 ORDER BY occurred_at DESC,event_id DESC LIMIT 250',[run.id,workerId]),
   pool.query('SELECT event_type, COUNT(*) AS count FROM events WHERE run_id=$1 AND worker_id=$2 GROUP BY event_type',[run.id,workerId]),
   pool.query("SELECT * FROM events WHERE run_id=$1 AND worker_id=$2 AND event_type='BAR_DECISION' ORDER BY occurred_at DESC,event_id DESC LIMIT 1",[run.id,workerId]),
   pool.query("SELECT * FROM events WHERE run_id=$1 AND worker_id=$2 AND event_type='MOSES_OPPORTUNITY' ORDER BY occurred_at DESC,event_id DESC LIMIT 1",[run.id,workerId])
  ]);
  return {runs,run,events:events.rows,totals:totals.rows,latestDecision:latestDecision.rows[0]||null,latestOpportunity:latestOpportunity.rows[0]||null};
 },
 async createRun(body,actor){
  return tx(async c=>{
   await gate(c);
   const w=(await c.query('SELECT * FROM workers WHERE id=$1 FOR UPDATE',[body.worker_id])).rows[0];const r=normalizeRun(body,w);
   if((await c.query("SELECT id FROM bot_runs WHERE worker_id=$1 AND actual_state<>'stopped'",[w.id])).rowCount)throw err('Drain the existing run before creating another.',409);
   const sameAccount=r.mode==='signals'?
    await c.query("SELECT id FROM bot_runs WHERE account_login=$1 AND account_server=$2 AND symbol=$3 AND strategy_version_id=$4 AND mode='signals' AND actual_state<>'stopped'",[r.account_login,r.account_server,r.symbol,r.strategy_version_id]):
    await c.query("SELECT id FROM bot_runs WHERE account_login=$1 AND account_server=$2 AND symbol=$3 AND mode<>'signals' AND actual_state<>'stopped'",[r.account_login,r.account_server,r.symbol]);
   if(sameAccount.rowCount)throw err('A conflicting run already exists on this broker account and symbol.',409);
   const id=randomUUID();
   try{await c.query(`INSERT INTO bot_runs(id,worker_id,strategy_version_id,symbol,mode,account_login,account_server,account_currency,risk_money,max_lots,max_spread,max_slippage,desired_state,actual_state)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,'running','requested')`,[id,w.id,r.strategy_version_id,r.symbol,r.mode,r.account_login,r.account_server,r.account_currency,r.risk_money,r.max_lots,r.max_spread,r.max_slippage]);}catch(e){if(e.code==='23505')throw err('A conflicting active run already exists.',409);throw e;}
   await c.query('INSERT INTO audit_log(actor,action,run_id,detail) VALUES($1,$2,$3,$4)',[actor,'CREATE_RUN',id,JSON.stringify(r)]);return id;
  });
 },
 async command(id,desired,actor,confirm){
  if(!DESIRED.has(desired))throw err('Unknown command');
  return tx(async c=>{
   if(desired==='running')await gate(c);
   const r=(await c.query('SELECT * FROM bot_runs WHERE id=$1 FOR UPDATE',[id])).rows[0];
   if(!r)throw err('Run not found',404);
   if(r.actual_state==='stopped')throw err('Run already stopped; create a new run.',409);
   if(r.desired_state==='stopped'&&desired==='running')throw err('Run is draining; wait until stopped.',409);
   if(desired==='running'){
    const w=(await c.query('SELECT * FROM workers WHERE id=$1',[r.worker_id])).rows[0];validateAccount(w);
    if(w.account_login!==r.account_login||w.account_server!==r.account_server)throw err('Worker account changed',409);
    if(r.mode!=='signals'&&!w.algo_allowed)throw err('MT5 automatic trading is disabled',409);
    if(r.strategy_version_id==='lowkey_v1'&&(r.mode!=='signals'||Number(w.account_mode)!==0))throw err('Lowkey can resume only on the assigned demo account.',409);
    if(r.mode==='demo'&&Number(w.account_mode)!==0)throw err('Worker is not on demo',409);
    if(r.mode==='real'&&(Number(w.account_mode)!==2||!w.real_armed||confirm!==('LIVE '+r.account_login+' '+r.account_server)))throw err('Real resume requires local arm and exact live confirmation.',409);
   }
   await c.query('UPDATE bot_runs SET desired_state=$2,updated_at=NOW() WHERE id=$1',[id,desired]);
   await c.query('INSERT INTO audit_log(actor,action,run_id) VALUES($1,$2,$3)',[actor,'SET_'+desired.toUpperCase(),id]);
  });
 },
 async heartbeat(workerId,body){
  return tx(async c=>{
   const a=body.account||{},status=WORKER_STATES.has(body.status)?body.status:'error';
   await c.query(`INSERT INTO workers(id,account_login,account_server,account_mode,account_currency,symbol,online,algo_allowed,real_armed,balance,equity,status,detail,last_seen)
    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,NOW()) ON CONFLICT(id) DO UPDATE SET
    account_login=EXCLUDED.account_login,account_server=EXCLUDED.account_server,account_mode=EXCLUDED.account_mode,account_currency=EXCLUDED.account_currency,symbol=EXCLUDED.symbol,
    online=EXCLUDED.online,algo_allowed=EXCLUDED.algo_allowed,real_armed=EXCLUDED.real_armed,balance=EXCLUDED.balance,equity=EXCLUDED.equity,
    status=EXCLUDED.status,detail=EXCLUDED.detail,last_seen=NOW()`,
    [workerId,text(a.login,30)||null,text(a.server,120)||null,Number.isInteger(a.mode)&&[0,1,2].includes(a.mode)?a.mode:null,text(a.currency,8)||null,SYMBOLS.has(body.symbol)?body.symbol:null,
      body.online===true,body.algo_allowed===true,body.real_armed===true,safeNumber(a.balance),safeNumber(a.equity),status,text(body.detail,500)]);
   const monitor=body.online===true?monitoring(a):null;
   if(monitor){
    await c.query(`INSERT INTO worker_account_snapshots(worker_id,account_login,account_server,account_mode,currency,observed_at,floating_profit,position_count,positions)
     VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(worker_id) DO UPDATE SET account_login=EXCLUDED.account_login,account_server=EXCLUDED.account_server,account_mode=EXCLUDED.account_mode,
     currency=EXCLUDED.currency,observed_at=EXCLUDED.observed_at,floating_profit=EXCLUDED.floating_profit,position_count=EXCLUDED.position_count,positions=EXCLUDED.positions`,
     [workerId,monitor.login,monitor.server,monitor.mode,monitor.currency,monitor.observed,monitor.floating,monitor.count,monitor.positions===null?null:JSON.stringify(monitor.positions)]);
    if(monitor.count!==null){
     const sync=(await c.query('SELECT * FROM system_resync WHERE worker_id=$1',[workerId])).rows[0];
     if(sync&&!sync.verified_at&&new Date(monitor.observed)>new Date(sync.requested_at)&&Date.now()-new Date(sync.requested_at).getTime()<=60000&&(!sync.baseline_at||new Date(monitor.observed)>new Date(sync.baseline_at)))
      await c.query('UPDATE system_resync SET verified_at=$2 WHERE worker_id=$1 AND requested_at=$3 AND verified_at IS NULL',[workerId,monitor.observed,sync.requested_at]);
    }
    if(monitor.balance!==null&&monitor.equity!==null)
     await c.query('INSERT INTO account_equity_samples(account_login,account_server,account_mode,currency,sample_time,balance,equity) VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING',
      [monitor.login,monitor.server,monitor.mode,monitor.currency,monitor.sampleTime,monitor.balance,monitor.equity]);
   }
   const run=(await c.query("SELECT * FROM bot_runs WHERE worker_id=$1 AND actual_state<>'stopped' ORDER BY created_at DESC LIMIT 1 FOR UPDATE",[workerId])).rows[0];
   const report=body.run;
   if(run&&report&&report.id===run.id&&ACTUAL.has(report.state)){
     // Only a clean drained child may finalize a run, never a disconnected worker.
     if(report.state!=='stopped'||(run.desired_state==='stopped'&&report.drained===true))
       await c.query('UPDATE bot_runs SET actual_state=$2,detail=$3,updated_at=NOW() WHERE id=$1',[run.id,report.state,text(report.detail,500)]);
   }
   const items=Array.isArray(body.events)?body.events:[];
   if(items.length>100)throw err('Event batch too large');
   let accepted=0;
   const runIds=new Map();
   for(const e of items){
    if(!e||typeof e.id!=='string'||!/^([a-f0-9]{64})$/.test(e.id)||typeof e.run_id!=='string'||!e.payload||typeof e.payload!=='object'||Array.isArray(e.payload))throw err('Malformed event');
    if(!runIds.has(e.run_id)){const owned=(await c.query('SELECT id FROM bot_runs WHERE id=$1 AND worker_id=$2',[e.run_id,workerId])).rowCount;runIds.set(e.run_id,!!owned);}
    if(!runIds.get(e.run_id))throw err('Event run is not assigned to this worker',403);
    const p=e.payload,t=text(p.event,80),at=new Date(p.utc);
    if(!t||!Number.isFinite(at.getTime())||JSON.stringify(p).length>100000)throw err('Invalid telemetry payload');
    // Heartbeats provide current status via the worker row, not unbounded event rows.
    if(t==='ENGINE_HEARTBEAT'){accepted++;continue;}
    const inserted=await c.query('INSERT INTO events(event_id,run_id,worker_id,occurred_at,event_type,payload) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(event_id) DO NOTHING RETURNING event_id',[e.id,e.run_id,workerId,at.toISOString(),t,JSON.stringify(p)]);
    accepted++;
    if(!inserted.rowCount)continue;
    const tk=ticket(p.ticket);
    if(t==='FILL_CONFIRMED'&&tk){
     await c.query(`INSERT INTO trades(run_id,ticket,opened_at,side,entry,sl,tp,volume,initial_risk,currency) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
     ON CONFLICT(run_id,ticket) DO UPDATE SET opened_at=EXCLUDED.opened_at,side=EXCLUDED.side,entry=EXCLUDED.entry,sl=EXCLUDED.sl,tp=EXCLUDED.tp,volume=EXCLUDED.volume,initial_risk=EXCLUDED.initial_risk,currency=EXCLUDED.currency`,[e.run_id,tk,at.toISOString(),text(p.side,8)||null,safeNumber(p.actual_entry),safeNumber(p.stop),safeNumber(p.target),safeNumber(p.volume),safeNumber(p.estimated_risk),text(p.currency,8)]);
    }
    if(t==='PROTECTION_VERIFIED'&&tk)await c.query('UPDATE trades SET protection_verified=TRUE,sl=$3,tp=$4 WHERE run_id=$1 AND ticket=$2',[e.run_id,tk,safeNumber(p.sl),safeNumber(p.tp)]);
    if(t==='POSITION_CLOSED'&&tk){
     await c.query(`INSERT INTO trades(run_id,ticket,closed_at,net_profit,currency,initial_risk) VALUES($1,$2,$3,$4,$5,$6)
       ON CONFLICT(run_id,ticket) DO UPDATE SET closed_at=EXCLUDED.closed_at,net_profit=EXCLUDED.net_profit,currency=EXCLUDED.currency`,[e.run_id,tk,at.toISOString(),safeNumber(p.net_account_currency),text(p.currency,8),safeNumber(p.initial_estimated_risk)]);
    }
   }
   const desired=(await c.query("SELECT * FROM bot_runs WHERE worker_id=$1 AND actual_state<>'stopped' ORDER BY created_at DESC LIMIT 1",[workerId])).rows[0]||null;
   return {run:desired,accepted};
  });
 }
 };
}
module.exports={repository,normalizeRun,err};
