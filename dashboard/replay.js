// Local research jobs, independent of strategy runs and broker order APIs.
const fs=require('node:fs');
const fsp=require('node:fs/promises');
const path=require('node:path');
const {randomUUID}=require('node:crypto');
const {spawn,execFile}=require('node:child_process');
const {promisify}=require('node:util');
const runFile=promisify(execFile);
const {parse}=require('dotenv');
const manager=require('../manager/state');
const {err}=require('./store');
const {acquireMaintenance,releaseMaintenance}=require('../manager/manager');
const UUID=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const SYMBOLS=new Set(['XAUUSD','XAUUSDm','XAUUSDc']);
const ROOT=path.resolve(__dirname,'..');
function date(s){if(typeof s!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(s))throw err('Use YYYY-MM-DD UTC dates.');const t=Date.parse(s+'T00:00:00Z');if(!Number.isFinite(t)||new Date(t).toISOString().slice(0,10)!==s)throw err('Invalid date.');return t;}
function number(x,lo,hi){if(x==null||x===''||typeof x==='object')throw err('Enter valid numerical model parameters.');const n=Number(x);if(!Number.isFinite(n)||n<lo||n>hi)throw err('Paper model parameter outside the allowed range.');return n;}
function config(body){
 if(body.strategy!=='moses_2024_v1'||!SYMBOLS.has(body.symbol)||!['mt5','zip'].includes(body.source)||!['signals','paper'].includes(body.model))throw err('Select a supported replay configuration.');
 const lo=date(body.start),hi=date(body.end);if(hi<=lo||hi-lo>366*86400000||hi>Date.now())throw err('Select 1–366 elapsed UTC days; end is exclusive.');
 const balance=number(body.balance,1,1000000),risk=number(body.risk,.01,balance),rr=number(body.rr,.1,10),spread=number(body.spread,0,10),fee=number(body.fee,0,risk);
 if(fee>=risk)throw err('Round-trip fee must be less than risk.');
 return {strategy:body.strategy,symbol:body.symbol,source:body.source,model:body.model,start:body.start,end:body.end,balance,risk,rr,spread,fee};
}
const base=()=>path.join(manager.dir(),'replays');
function jobDir(id){if(!UUID.test(id))throw err('Unknown replay job',404);return path.join(base(),id);}
const read=(file)=>{try{return JSON.parse(fs.readFileSync(file,'utf8'));}catch(e){if(e.code==='ENOENT')return null;throw e;}};
function write(file,obj){const tmp=file+'.'+randomUUID()+'.tmp';try{fs.writeFileSync(tmp,JSON.stringify(obj),{mode:0o600});fs.renameSync(tmp,file);}finally{try{fs.unlinkSync(tmp);}catch(e){if(e.code!=='ENOENT')throw e;}}}
const jobFile=id=>path.join(jobDir(id),'job.json');
function publicJob(j){
 if(!j)return null;
 const progress=read(path.join(jobDir(j.id),'progress.json'));
 return {id:j.id,status:j.status,config:j.config,createdAt:j.createdAt,finishedAt:j.finishedAt||null,
  detail:j.detail||null,progress:progress||{phase:'queued',detail:'Preparing replay'},maintenance:j.maintenance===true};
}
function createReplay(pool,{spawnProcess=spawn}={}){
 let current=null,preparing=false;
 function get(id){
  const j=read(jobFile(id));if(!j)throw err('Unknown replay job',404);
  const p=publicJob(j);
  if(['queued','running','cancelling'].includes(j.status)&&!preparing&&current?.j.id!==id){p.detail='Replay was detached by a dashboard restart. Inspect local job process and progress before clearing maintenance or starting another replay.';p.detached=true;}
  return p;
 }
 function recent(){
  try{return fs.readdirSync(base(),{withFileTypes:true}).filter(d=>d.isDirectory()&&UUID.test(d.name))
   .map(d=>read(jobFile(d.name))).filter(Boolean).sort((a,b)=>b.createdAt.localeCompare(a.createdAt)).slice(0,10).map(publicJob);}
  catch(e){if(e.code==='ENOENT')return [];throw e;}
 }
 // Interrupted jobs block another submission until a deliberate local restart/review.
 function hasUnfinished(){return recent().some(j=>['queued','running','cancelling'].includes(j.status));}
 async function start(params,archive,worker){
  const c=config(params);
  if(preparing||current||hasUnfinished())throw err('A replay is already active or was interrupted. Review its status before another test.',409);
  preparing=true;let j=null,gated=false;
  try{
   let terminal=null,expected=null;
   if(c.source==='zip'){
    if(!Buffer.isBuffer(archive)||archive.length<4||archive.readUInt32LE(0)!==0x04034b50)throw err('Upload a ZIP of symbol_M1.csv, symbol_M5.csv and symbol_M15.csv.');
   }else{
    // Never initialize a remotely selected or ambiguous terminal. Only the local enrolled worker config.
    const local=path.join(ROOT,'engine','worker.env');
    if(!fs.existsSync(local))throw err('Local engine/worker.env is not configured. Use a historical ZIP.',409);
    const env=parse(fs.readFileSync(local));
    if(!worker||worker.id!==env.SOROS_WORKER_ID||c.symbol!==(env.SOROS_SYMBOL||'XAUUSDm')||Number(worker.account_mode)!==0||!worker.online||Date.now()-new Date(worker.last_seen)>30000||!worker.account_login||!worker.account_server)throw err('Choose the online local demo worker and its configured symbol, or use a historical ZIP.',409);
    terminal=env.SOROS_TERMINAL||null;expected={login:String(worker.account_login),server:String(worker.account_server)};
   }
   // Prevent shared-host resource contention and code updates during historical processing.
   try{await acquireMaintenance(pool);gated=true;}catch(e){throw err(e.message,409);}
   const id=randomUUID();const dir=jobDir(id);
   fs.mkdirSync(dir,{recursive:true});if(archive)await fsp.writeFile(path.join(dir,'history.zip'),archive,{mode:0o600});
   j={id,config:c,status:'queued',createdAt:new Date().toISOString(),maintenance:gated};
   write(jobFile(id),j);
   const args=['-m','soros_engine.replay_lab','--source',c.source,'--symbol',c.symbol,'--start',c.start,'--end',c.end,'--model',c.model,'--balance',String(c.balance),'--risk',String(c.risk),'--rr',String(c.rr),'--spread',String(c.spread),'--fee',String(c.fee),'--out',dir];
   if(c.source==='zip')args.push('--zip',path.join(dir,'history.zip'));
   else {args.push('--login',expected.login,'--server',expected.server);if(terminal)args.push('--terminal',terminal);}
   let executable='python3';
   // Child needs OS/Python environment only, not dashboard credentials.
   const childEnv={};
   for(const key of Object.keys(process.env))if(/^(path|systemroot|windir|systemdrive|temp|tmp|home|userprofile|appdata|localappdata|programfiles(?:\(x86\))?|programdata|pathext|comspec|py_python|py_python3|lang|lc_all|tz)$/i.test(key))childEnv[key]=process.env[key];
   childEnv.PYTHONUNBUFFERED='1';
   if(process.platform==='win32'){
    // Resolve the real interpreter, not py.exe (killing a launcher can leave Python running).
    try{
     const resolved=await runFile('py',['-c','import sys; print(sys.executable)'],{env:childEnv,windowsHide:true,timeout:15000,maxBuffer:4096});
     executable=resolved.stdout.trim();if(!path.isAbsolute(executable)||!fs.existsSync(executable))throw Error('invalid interpreter');
    }catch{throw err('Cannot resolve the Windows Python interpreter. Check py and engine dependencies.',409);}
   }
   j.status='running';write(jobFile(id),j);
   const log=fs.openSync(path.join(dir,'replay.log'),'a');
   let child;
   try{child=spawnProcess(executable,args,{cwd:path.join(ROOT,'engine'),env:childEnv,windowsHide:true,stdio:['ignore',log,log],shell:false});}finally{fs.closeSync(log);}
   current={child,j};
   let done=false;
   const timer=setTimeout(()=>{if(current?.j.id===id){j.status='cancelling';j.detail='Replay exceeded 30 minutes; stopping.';write(jobFile(id),j);child.kill();}},30*60*1000);timer.unref();
   async function finish(code,error){
    if(done)return;done=true;clearTimeout(timer);
    const wasCancelled=j.status==='cancelling';
    j.status=wasCancelled?'cancelled':code===0&&fs.existsSync(path.join(dir,'result.json'))?'completed':'failed';
    j.finishedAt=new Date().toISOString();j.detail=error?'Could not launch Python. Confirm py and engine requirements are installed.':wasCancelled?'Replay stopped. Partial results are not available.':j.status==='failed'?'Replay failed; inspect the progress message.':null;
    if(gated){
     try{await releaseMaintenance(pool);j.maintenance=false;}
     catch{j.detail='Could not release maintenance. Review the local maintenance recovery instructions.';j.maintenance=true;}
    }
    try{write(jobFile(id),j);}finally{current=null;}
   }
   // Never expose child stderr or OS paths in the UI.
   child.once('error',()=>finish(null,true).catch(()=>console.error('Replay finalization failed')));
   child.once('close',code=>finish(code,false).catch(()=>console.error('Replay finalization failed')));
   return publicJob(j);
  }catch(e){
   if(gated){try{await releaseMaintenance(pool);if(j)j.maintenance=false;}catch{console.error('Replay setup could not release maintenance');}}
   if(j){j.status='failed';j.detail='Replay setup failed';j.finishedAt=new Date().toISOString();write(jobFile(j.id),j);}
   throw e;
  }finally{preparing=false;}
 }
 function cancel(id){
  if(!current||current.j.id!==id)throw err('No replay process owned by this dashboard. Interrupted jobs need local review.',409);
  current.j.status='cancelling';current.j.detail='Cancellation requested';write(jobFile(id),current.j);
  current.child.kill();return publicJob(current.j);
 }
 function result(id){
  const j=get(id);if(j.status!=='completed')throw err('Replay result is not ready.',409);
  const file=path.join(jobDir(id),'result.json');if(!fs.existsSync(file))throw err('Replay result is missing.',404);return file;
 }
 return {start,get,recent,cancel,result};
}
module.exports={createReplay,config};
