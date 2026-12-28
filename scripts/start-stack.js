/* Single Windows entry point. Drains runs, migrates, restarts verified tasks and checks fresh worker capability. Never clears trading data. */
const path=require('node:path');
const fs=require('node:fs');
const {spawn}=require('node:child_process');
const {Pool}=require('pg');
const dotenv=require('dotenv');
const root=path.resolve(__dirname,'..');
const state=require('../manager/state');
const delay=ms=>new Promise(r=>setTimeout(r,ms));
const taskScript=path.join(__dirname,'restart-local-tasks.ps1');
function run(exe,args){
 return new Promise((resolve,reject)=>{
  const p=spawn(exe,args,{cwd:root,stdio:'inherit',windowsHide:true});
  p.once('error',reject);p.once('close',code=>code===0?resolve():reject(new Error(exe+' exited with code '+code)));
 });
}
async function prepareRestart(pool){
 const c=await pool.connect();
 try{
  await c.query('BEGIN');
  const gate=(await c.query('SELECT active FROM system_maintenance WHERE id=1 FOR UPDATE')).rows[0];
  if(!gate||gate.active)throw new Error('Another maintenance or replay operation is active. No restart performed.');
  await c.query('UPDATE system_maintenance SET active=TRUE WHERE id=1');
  const runs=await c.query("UPDATE bot_runs SET desired_state='stopped',updated_at=NOW() WHERE actual_state<>'stopped' RETURNING id");
  for(const r of runs.rows)await c.query('INSERT INTO audit_log(actor,action,run_id,detail) VALUES($1,$2,$3,$4)',['local-start','DRAIN_FOR_RESTART',r.id,JSON.stringify({desired_state:'stopped'})]);
  await c.query("UPDATE managed_signal_slots SET pending_strategy=NULL,assignment_state='cancelled',detail='Pending assignment cancelled for clean startup' WHERE pending_strategy IS NOT NULL");
  await c.query('COMMIT');return runs.rowCount;
 }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
}
async function executionRuns(pool){
 return (await pool.query("SELECT worker_id,strategy_version_id,actual_state FROM bot_runs WHERE actual_state<>'stopped' AND mode<>'signals'")).rows;
}
async function checkNoExecution(pool){
 const active=await executionRuns(pool);
 if(active.length)throw new Error('Execution runs have not drained: '+active.map(x=>x.worker_id+' / '+x.strategy_version_id+' / '+x.actual_state).join(', ')+'. Leave workers managing positions; run npm start again when stopped.');
 // A positive snapshot is a conservative blocker, even when stale; never
 // assume an offline account with a previously reported position is flat.
 if((await pool.query('SELECT worker_id FROM worker_account_snapshots WHERE position_count>0')).rowCount)
  throw new Error('Broker snapshot reports open positions. Verify they are flat and refresh MT5 before restarting.');
}
async function awaitExecutionDrain(pool,ms=60000){
 const end=Date.now()+ms;
 while((await executionRuns(pool)).length&&Date.now()<end)await delay(2000);
 await checkNoExecution(pool);
}
async function waitReady(pool,workerId,started,port){
 const end=Date.now()+60000;
 let dashboard=false,worker=false;
 while(Date.now()<end){
  try{
   const res=await fetch('http://127.0.0.1:'+port+'/healthz',{signal:AbortSignal.timeout(2000)});
   const value=await res.json(),s=state.read('status');
   dashboard=res.ok&&value.status==='ok'&&state.fresh(s)&&s.dashboard==='online'&&Number(s.dashboardPid)===Number(value.pid)&&Date.parse(s.startedAt)>=started-1000;
  }catch{dashboard=false;}
  const w=(await pool.query('SELECT online,last_seen,supported_strategies FROM workers WHERE id=$1',[workerId])).rows[0];
  worker=!!w?.online&&new Date(w.last_seen).getTime()>=started-1000&&Array.isArray(w.supported_strategies)&&w.supported_strategies.includes('execution_probe_v1');
  if(dashboard&&worker)return {dashboard,worker};
  await delay(2000);
 }
 return {dashboard,worker};
}
async function main(){
 if(process.platform!=='win32')throw new Error('npm start controls the Windows VPS. For isolated local development use npm run start:dashboard.');
 dotenv.config({path:path.join(root,'.env')});
 if(!process.env.DATABASE_URL)throw new Error('Missing existing DATABASE_URL.');
 const envPath=path.join(root,'engine','worker.env');
 if(!fs.existsSync(envPath))throw new Error('Existing engine/worker.env is required. No new token is generated.');
 const workerId=dotenv.parse(fs.readFileSync(envPath)).SOROS_WORKER_ID;
 if(!/^[a-zA-Z0-9_-]{1,50}$/.test(workerId||''))throw new Error('Existing worker.env does not contain a valid worker ID.');
 const ps=['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',taskScript];
 console.log('SOROS clean startup: checking existing scheduled tasks...');
 await run('powershell.exe',[...ps,'-CheckOnly']);
 const managerStatus=state.read('status');
 if(state.read('request')||(state.fresh(managerStatus)&&managerStatus.job?.status==='running'))throw new Error('System Manager operation is still in progress.');
 console.log('Applying idempotent database migrations...');
 await run(process.execPath,['db/migrate.js']);
 const pool=new Pool({connectionString:process.env.DATABASE_URL,connectionTimeoutMillis:5000});
 let gated=false;
 try{
  const requested=await prepareRestart(pool);gated=true;
  console.log('Drain requested for '+requested+' runs; preserving all history and broker positions.');
  await awaitExecutionDrain(pool);
  console.log('Execution runs are stopped. Restarting only the verified local SOROS tasks.');
  const started=Date.now();
  await run('powershell.exe',ps);
  const result=await waitReady(pool,workerId,started,Number(process.env.PORT||4080));
  console.log('Dashboard: '+(result.dashboard?'verified':'not verified'));
  console.log('Registered worker '+workerId+': '+(result.worker?'updated capability verified':'not verified'));
  if(!result.dashboard||!result.worker)throw new Error('Startup incomplete. Check manager-data/dashboard.log and the default worker supervisor log; old/unregistered manual processes were not terminated.');
  // Updated tracking supervisors acknowledge interrupted signal runs; never
  // overwrite actual_state or erase local ownership/positions to fake a stop.
  const end=Date.now()+20000;let remaining=[];
  do{
   remaining=(await pool.query("SELECT worker_id,strategy_version_id,actual_state FROM bot_runs WHERE actual_state<>'stopped'")).rows;
   if(!remaining.length)break;await delay(2000);
  }while(Date.now()<end);
  if(remaining.length)console.log('Pending drains on other/manual workers: '+remaining.map(r=>r.worker_id+' / '+r.strategy_version_id+' / '+r.actual_state).join(', '));
  const workers=(await pool.query('SELECT id,supported_strategies FROM workers')).rows;
  for(const w of workers.filter(x=>x.id!==workerId&&!x.supported_strategies?.includes('execution_probe_v1')))console.log('Worker '+w.id+' has not reported the new registry; existing custom/manual workers were not restarted.');
  console.log('SOROS ready. Open your dashboard. No strategy is started automatically.');
 }finally{
  if(gated)await pool.query('UPDATE system_maintenance SET active=FALSE WHERE id=1');
  await pool.end();
 }
}
if(require.main===module)main().catch(e=>{console.error('STARTUP STOPPED: '+e.message);process.exitCode=1;});
module.exports={prepareRestart,checkNoExecution};
