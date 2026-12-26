'use strict';
const fs=require('node:fs');
const path=require('node:path');
const {randomUUID}=require('node:crypto');
const {spawn}=require('node:child_process');
const {err}=require('./store');
const ROOT=path.resolve(__dirname,'..');
const FILE=/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}\.zip$/;
const ID=/^[a-f0-9-]{36}$/;
function date(d){
 if(typeof d!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(d))throw err('Enter a valid UTC date.');
 const x=new Date(d+'T00:00:00Z');
 if(!Number.isFinite(x.getTime())||x.toISOString().slice(0,10)!==d)throw err('Enter a valid UTC date.');
 return x.getTime();
}
function research({dataDir=process.env.SOROS_REPLAY_DATA_DIR||path.join(ROOT,'replay-data'),
                   jobsDir=process.env.SOROS_REPLAY_JOBS_DIR||path.join(ROOT,'replay-runs'),
                   python=process.env.SOROS_REPLAY_PYTHON||'python'}={}){
 let active=null;
 function datasets(){
  if(!fs.existsSync(dataDir))return [];
  return fs.readdirSync(dataDir,{withFileTypes:true}).filter(x=>x.isFile()&&FILE.test(x.name)).map(x=>x.name).sort();
 }
 function read(id){
  if(!ID.test(id))throw err('Unknown research run',404);
  const dir=path.join(jobsDir,id);
  if(!fs.existsSync(path.join(dir,'job.json')))throw err('Unknown research run',404);
  const job=JSON.parse(fs.readFileSync(path.join(dir,'job.json'),'utf8'));
  if(fs.existsSync(path.join(dir,'result.json'))){
   const result=JSON.parse(fs.readFileSync(path.join(dir,'result.json'),'utf8'));
   return {...job,state:'complete',result};
  }
  let detail='';
  if(fs.existsSync(path.join(dir,'error.txt')))detail=fs.readFileSync(path.join(dir,'error.txt'),'utf8').slice(0,1000);
  return {...job,state:active===id?'running':detail?'failed':'interrupted',detail};
 }
 function tape(id,chunk){
  const job=read(id);
  if(job.state!=='complete')throw err('Playback not ready.',409);
  const dir=path.join(jobsDir,id,'tape'),indexPath=path.join(dir,'index.json');
  if(!fs.existsSync(indexPath))throw err('This older run has no minute tape. Run the historical test again.',404);
  const index=JSON.parse(fs.readFileSync(indexPath,'utf8'));
  if(chunk===undefined){
   // Trade outcomes become visible at their historical timestamps in the player.
   const events=[];
   for(const t of job.result.trades){
    if(t.status!=='RESOLVED'&&t.status!=='FILLED_UNKNOWN')continue;
    events.push({t:t.t,type:'ENTRY',side:t.side,price:t.entry_price});
    const times=String(t.add_times||'').split(';').filter(Boolean).map(Number);
    const prices=String(t.add_prices||'').split(';').filter(Boolean).map(Number);
    times.forEach((time,i)=>events.push({t:time,type:'ADD',side:t.side,price:prices[i]}));
    events.push({t:t.exit_time??t.reserve,type:t.status==='RESOLVED'?'EXIT':'UNKNOWN',side:t.side,reason:t.reason,net:t.stress_R});
   }
   events.sort((a,b)=>a.t-b.t);
   return {...index,events};
  }
  if(typeof chunk!=='string'||!/^\d{1,5}$/.test(chunk)||Number(chunk)>=index.chunks.length)throw err('Invalid playback chunk.');
  return JSON.parse(fs.readFileSync(path.join(dir,'chunk-'+String(Number(chunk)).padStart(5,'0')+'.json'),'utf8'));
 }
 function recent(){
  if(!fs.existsSync(jobsDir))return [];
  const ids=fs.readdirSync(jobsDir,{withFileTypes:true}).filter(x=>x.isDirectory()&&ID.test(x.name)).sort((a,b)=>fs.statSync(path.join(jobsDir,b.name)).mtimeMs-fs.statSync(path.join(jobsDir,a.name)).mtimeMs).slice(0,30);
  return ids.flatMap(x=>{try{const {result,...job}=read(x.name); return [job];}catch(e){return [];}});
 }
 function start(body){
  if(active)throw err('A research job is already running. Wait for it to finish.',409);
  if(body.strategy!=='lowkey_v1')throw err('Only the frozen Lowkey replay is integrated.');
  if(!datasets().includes(body.dataset))throw err('Select a verified local ZIP dataset.');
  const start=date(body.start),end=date(body.end);
  if(end-start<2*86400000||end-start>366*86400000||end>Date.now())throw err('Select 2–366 historical UTC days.');
  const id=randomUUID(),dir=path.join(jobsDir,id);
  fs.mkdirSync(dir,{recursive:true});
  fs.writeFileSync(path.join(dir,'job.json'),JSON.stringify({id,dataset:body.dataset,start:body.start,end:body.end,created:new Date().toISOString(),strategy:'lowkey_v1'}),{flag:'wx'});
  const args=[path.join(ROOT,'research','lowkey','replay_job.py'),'--zip',path.join(path.resolve(dataDir),body.dataset),'--start',body.start,'--end',body.end,'--out',path.join(path.resolve(dir),'result.json')];
  active=id;
  // A dedicated process with a fixed offline script and explicit arguments.
  // It never receives account credentials or a command chosen by the browser.
  const childEnv={...process.env};
  for(const key of Object.keys(childEnv))if(/TOKEN|PASSWORD|DATABASE_URL|SOROS_REAL/i.test(key))delete childEnv[key];
  let child;
  const fail=msg=>{fs.writeFileSync(path.join(dir,'error.txt'),msg);if(active===id)active=null;};
  try{
   const fd=fs.openSync(path.join(dir,'diagnostics.log'),'w');
   try{child=spawn(python,args,{stdio:['ignore',fd,fd],windowsHide:true,env:childEnv,shell:false});}
   finally{fs.closeSync(fd);}
  }catch(e){fail('Unable to launch Python: '+e.message);return id;}
  const timeout=setTimeout(()=>{child.kill();fail('Replay exceeded the 20-minute research limit.');},20*60*1000);
  timeout.unref();
  child.once('error',e=>{clearTimeout(timeout);fail('Unable to launch Python: '+e.message);});
  child.once('exit',code=>{clearTimeout(timeout);
   if(code!==0||!fs.existsSync(path.join(dir,'result.json'))){
    const tail=fs.readFileSync(path.join(dir,'diagnostics.log'),'utf8').trim().split('\n').slice(-3).join('\n');
    fail(tail||'Replay failed. Check the local diagnostics log.');
   }else if(active===id)active=null;
  });
  return id;
 }
 return {datasets,recent,read,start,tape};
}
module.exports={research,date};
