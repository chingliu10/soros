// Independent dashboard supervisor. Never invokes MT5, submits trades or stops a worker.
require('dotenv').config({path:require('node:path').join(__dirname,'../.env')});
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {Pool}=require('pg');
const state=require('./state');
const root=state.root;
const origin='https://github.com/chingliu10/soros.git';
const pause=ms=>new Promise(r=>setTimeout(r,ms));
const now=()=>new Date().toISOString();
const allowed=p=>/^(dashboard\/(?:views\/[^.]+\.hbs|public\/[a-zA-Z0-9_.\/-]+|app\.js|store\.js|server\.js)|tests\/dashboard\.test\.js|docs\/[a-zA-Z0-9_.\/-]+\.md|README\.md)$/.test(p)&&!p.includes('..');
function updateEligibility(paths){return paths.length>0&&paths.every(allowed);}
function command(exe,args,cwd=root,timeout=120000){
 return new Promise((resolve,reject)=>{
  const p=spawn(exe,args,{cwd,windowsHide:true,env:{...process.env,GIT_TERMINAL_PROMPT:'0',GCM_INTERACTIVE:'Never'},stdio:['ignore','pipe','pipe']});
  let out='',done=false;
  p.stdout.on('data',x=>{out=(out+x).slice(-120000);});
  // Do not expose arbitrary command output, credentials or URLs in the web UI.
  p.stderr.resume();
  const finish=(e,v)=>{if(done)return;done=true;clearTimeout(timer);e?reject(e):resolve(v);};
  const timer=setTimeout(()=>{p.kill();finish(new Error('Command timed out: '+exe));},timeout);
  p.on('error',()=>finish(new Error('Cannot launch '+exe)));
  p.on('close',code=>code===0?finish(null,out.trim()):finish(new Error(exe+' exited with code '+code)));
 });
}
const git=(...args)=>command('git',args);
async function checkRepository(){
 const [cur,branch,dirty]=await Promise.all([git('rev-parse','HEAD'),git('branch','--show-current'),git('status','--porcelain','--untracked-files=no')]);
 if(branch!=='main')throw new Error('Switch the deployed checkout to main before applying updates.');
 await git('fetch','--no-tags',origin,'refs/heads/main');
 const latest=await git('rev-parse','FETCH_HEAD');
 let ff=true;try{await git('merge-base','--is-ancestor',cur,latest);}catch{ff=false;}
 const changes=cur===latest?[]:(await git('diff','--no-renames','--name-only',cur,latest)).split(/\r?\n/).filter(Boolean);
 return {installed:cur,latest,dirty:!!dirty,fastForward:ff,changes:changes.slice(0,100),eligible:!dirty&&ff&&updateEligibility(changes),checkedAt:now(),
  blocker:dirty?'Tracked checkout has local edits.':!ff?'Installed revision diverges from GitHub main.':cur===latest?'Already up to date.':!updateEligibility(changes)?'This release changes engine, database, manager, dependencies or other files. Requires coordinated deployment.':'Dashboard-only update is eligible.'};
}
async function acquireMaintenance(pool){
 const c=await pool.connect();
 try{
  await c.query('BEGIN');
  const row=(await c.query('SELECT active FROM system_maintenance WHERE id=1 FOR UPDATE')).rows[0];
  if(!row||row.active)throw new Error('Maintenance gate is already active. Review local recovery instructions.');
  const active=(await c.query("SELECT id FROM bot_runs WHERE actual_state<>'stopped'")).rowCount;
  if(active)throw new Error('Stop and drain all active strategy runs before continuing.');
  if((await c.query('SELECT id FROM managed_signal_slots WHERE pending_strategy IS NOT NULL')).rowCount)throw new Error('Cancel pending worker assignments before continuing.');
  await c.query('UPDATE system_maintenance SET active=TRUE WHERE id=1');await c.query('COMMIT');
 }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
}
async function releaseMaintenance(pool){await pool.query('UPDATE system_maintenance SET active=FALSE WHERE id=1');}
async function main(){
 fs.mkdirSync(state.dir(),{recursive:true});
 const lock=path.join(state.dir(),'supervisor.lock');
 try{fs.mkdirSync(lock);}catch(e){
  if(e.code!=='EEXIST')throw e;
  // Never ignore a live or ambiguous owner. Recover only a definitely dead PID.
  let previous;try{previous=Number(fs.readFileSync(path.join(lock,'pid'),'utf8'));}catch{}
  if(!Number.isInteger(previous)||previous<=0)throw new Error('Manager lock has no verifiable owner. Review recovery instructions.');
  let dead=false;try{process.kill(previous,0);}catch(x){dead=x.code==='ESRCH';}
  if(!dead)throw new Error('Manager lock already owned by a live or unverified process.');
  fs.rmSync(lock,{recursive:true,force:true});fs.mkdirSync(lock);
 }
 fs.writeFileSync(path.join(lock,'pid'),String(process.pid));
 const pool=new Pool({connectionString:process.env.DATABASE_URL,connectionTimeoutMillis:5000});
 pool.on('error',()=>{});
 let child=null,closing=false,jobBusy=false,hold=false;
 let s={heartbeat:now(),startedAt:now(),dashboard:'starting',dashboardPid:null,db:'checking',revision:null,job:null,timeline:[],version:null};
 try{const previous=state.read('status');if(previous){s.timeline=previous.timeline||[];s.version=previous.version||null;if(previous.job&&['queued','running'].includes(previous.job.status)){s.job={...previous.job,status:'interrupted',detail:'Manager restarted during operation. Inspect checkout and maintenance gate.'};}else s.job=previous.job||null;}}catch{}
 function save(){s.heartbeat=now();state.write('status',s);}
 function event(message,level='info'){s.timeline=[{at:now(),message,level},...s.timeline].slice(0,60);save();}
 function stage(phase,detail){s.job={...s.job,phase,detail,status:'running',updatedAt:now()};event(detail);}
 function finish(status,detail){s.job={...s.job,status,detail,updatedAt:now()};event(detail,status==='failed'?'error':'info');}
 function startDashboard(){
  if(closing||child)return;
  const out=fs.openSync(path.join(state.dir(),'dashboard.log'),'a');
  const p=spawn(process.execPath,['dashboard/server.js'],{cwd:root,windowsHide:true,stdio:['ignore',out,out]});
  fs.closeSync(out);child=p;s.dashboard='starting';s.dashboardPid=p.pid||null;event('Dashboard process started.');
  const ended=()=>{if(child!==p)return;child=null;s.dashboard='offline';s.dashboardPid=null;event('Dashboard process exited.', 'error');};
  p.once('error',ended);p.once('exit',ended);
 }
 async function stopDashboard(){
  if(!child)return;
  const p=child;let exited=false;p.once('exit',()=>{exited=true;});p.kill();
  for(let i=0;i<50&&!exited&&child===p;i++)await pause(100);
  if(child===p)throw new Error('Dashboard did not stop; update cancelled.');
 }
 async function health(){
  try{await pool.query('SELECT 1');s.db='online';}catch{s.db='offline';}
  try{
   if(!child)throw Error();
   const r=await fetch('http://127.0.0.1:'+Number(process.env.PORT||4080)+'/healthz',{signal:AbortSignal.timeout(2500)});
   const j=await r.json();s.dashboard=r.ok&&j.status==='ok'&&j.pid===child.pid?'online':'unverified';
  }catch{s.dashboard=child?'starting':'offline';}
  save();
 }
 async function awaitHealth(){for(let i=0;i<25;i++){await health();if(s.dashboard==='online'&&s.db==='online')return;await pause(1000);}throw new Error('New dashboard failed its local health check.');}
 async function execute(req){
  s.job={...req,status:'running',phase:'start',updatedAt:now()};event('Operation received: '+req.action);
  let gated=false,merged=false,original=null,stageDir=null;
  try{
   if(['restart-dashboard','start-worker'].includes(req.action)){
    stage('maintenance','Checking for active runs and pending assignments.');await acquireMaintenance(pool);gated=true;hold=true;
    let detail;
    if(req.action==='restart-dashboard'){
     stage('restart','Restarting dashboard only; MT5 and worker supervisors stay running.');
     await stopDashboard();startDashboard();await awaitHealth();detail='Dashboard restarted; dashboard and database health verified.';
    }else{
     if(process.platform!=='win32')throw new Error('Registered Windows worker startup is available only on the Windows VPS.');
     stage('start-worker','Checking the existing SOROS Trading Worker task.');
     const result=await command('powershell.exe',['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',path.join(root,'scripts','start-registered-worker.ps1')],root,45000);
     const messages={'running':'The registered worker task is already running.','started':'Registered worker task is running; verify its MT5 heartbeat in Worker Manager.'};
     if(!messages[result])throw new Error({'not-installed':'No default SOROS Trading Worker task is installed. Existing custom workers were not changed.','disabled':'The existing worker task is disabled.','unexpected-action':'The task does not point to this SOROS checkout; no process was started.','not-running':'Start was requested but the task did not report Running. Check local worker logs.'}[result]||'Worker task start could not be verified.');
     detail=messages[result];
    }
    await releaseMaintenance(pool);gated=false;hold=false;finish('success',detail);return;
   }
   stage('fetch','Checking GitHub main and deployed revision.');
   const v=await checkRepository();s.version=v;s.revision=v.installed;save();
   if(req.action==='check'){finish('success',v.blocker);return;}
   if(req.action!=='apply'||!v.eligible)throw new Error(v.blocker);
   if(req.target!==v.latest)throw new Error('GitHub main changed since your check. Review the new revision before applying.');
   original=v.installed;
   stage('validate','Validating dashboard-only update in an isolated checkout.');
   stageDir=path.join(state.dir(),'stage-'+req.id);
   await git('worktree','add','--detach',stageDir,v.latest);
   // Reuse existing locked dependencies; eligible releases cannot change dependencies.
   fs.symlinkSync(path.join(root,'node_modules'),path.join(stageDir,'node_modules'),process.platform==='win32'?'junction':'dir');
   await command(process.execPath,['--test','tests/dashboard.test.js'],stageDir,180000);
   // Check after tests, not before; a user may have started a run meanwhile.
   stage('maintenance','Checking that all strategy runs are stopped.');
   await acquireMaintenance(pool);gated=true;hold=true;
   if(await git('rev-parse','HEAD')!==original||await git('status','--porcelain','--untracked-files=no'))throw new Error('Deployed checkout changed during validation.');
   stage('restart','Restarting dashboard only. MT5 and the worker remain untouched.');
   await stopDashboard();
   await git('merge','--ff-only',v.latest);merged=true;
   s.revision=v.latest;startDashboard();await awaitHealth();
   s.version={...v,installed:v.latest,eligible:false,blocker:'Already up to date.'};
   await releaseMaintenance(pool);gated=false;hold=false;
   finish('success','Update applied; dashboard and database health verified.');
  }catch(e){
   const message=e.message;
   if(gated){
    try{
     if(merged){await stopDashboard();await git('reset','--keep',original);s.revision=original;}
     startDashboard();await awaitHealth();await releaseMaintenance(pool);gated=false;hold=false;
    }catch{event('Recovery could not be verified. Maintenance remains active; manual recovery required.','error');}
   }
   finish('failed',message+(gated?' Maintenance remains active.':''));
  }finally{
   if(stageDir){
    try{fs.unlinkSync(path.join(stageDir,'node_modules'));}catch{}
    try{await git('worktree','remove','--force',stageDir);}catch{event('Staging checkout cleanup needs local attention.','error');}
   }
  }
 }
 async function close(){
  if(closing)return;closing=true;
  try{await stopDashboard();}catch{}
  try{await pool.end();}catch{}
  try{fs.rmSync(lock,{recursive:true,force:true});}catch{}
  process.exit(0);
 }
 process.on('SIGINT',close);process.on('SIGTERM',close);
 try{s.revision=await git('rev-parse','HEAD');}catch{}
 startDashboard();
 let lastStart=Date.now();
 while(!closing){
  try{
   await health();
   if(!child&&!hold&&!jobBusy&&Date.now()-lastStart>15000){lastStart=Date.now();startDashboard();}
   if(!jobBusy){
    const req=state.consume();
    if(req){
     if(!/^[a-f0-9-]{36}$/.test(req.id)||!['check','apply','restart-dashboard','start-worker'].includes(req.action)){event('Invalid local operation dropped.','error');continue;}
     jobBusy=true;
     execute(req).catch(()=>event('Unexpected operation failure.','error')).finally(()=>{jobBusy=false;});
    }
   }
  }catch{console.error('Manager state or health check failed');}
  await pause(2500);
 }
}
if(require.main===module) main().catch(e=>{console.error(e.message);process.exitCode=1;});
module.exports={updateEligibility,acquireMaintenance,releaseMaintenance};
