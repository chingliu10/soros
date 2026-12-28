const express=require('express');
const {engine}=require('express-handlebars');
const path=require('node:path');
const crypto=require('node:crypto');
const {repository,err}=require('./store');
const manager=require('../manager/state');
const inspector=require('./inspector');
const {createReplay}=require('./replay');
function same(a,b){
 const x=Buffer.from(String(a||'')),y=Buffer.from(String(b||''));
 return x.length===y.length&&crypto.timingSafeEqual(x,y);
}
const STRATEGIES=[
 {id:'sniper_v1',name:'Sniper V1',description:'Nested FVG retest',execution:'Track signals / execute',demoOnly:false},
 {id:'lowkey_v1',name:'Lowkey Pyramid V1',description:'Fresh zone and structure shift',execution:'Track signals only',demoOnly:true},
 {id:'moses_2024_v1',name:'Moses 2024 V1',description:'Parent zones, liquidity and structure',execution:'Track signals only',demoOnly:true},
 {id:'execution_probe_v1',name:'Execution Test',description:'Synthetic random BUY/SELL · 60s · max 3 attempts',execution:'Track signals / demo execution',demoOnly:true,diagnostic:true}
];
const random=()=>crypto.randomBytes(32).toString('hex');
const timeText=x=>x?new Date(x).toISOString().replace('T',' ').slice(0,19)+' UTC':'—';
const money=x=>x==null?'—':Number(x).toFixed(2);
const fmtEvent=e=>{const p=e.payload||{};if(e.event_type==='MOSES_OPPORTUNITY')return [p.stage,p.side,p.parent_tf,p.structure_tf,p.classification,p.signal_price].filter(v=>v!==undefined).join(' · ');return p.reason||p.outcome||p.action||p.side||p.message||((p.ticket!=null)?'Ticket '+p.ticket:'');};
function createApp({pool,adminUser,adminPassword,workerId,workerToken,extraWorkers={},secureCookie=false}){
 if(!adminUser||!adminPassword||!workerId||!workerToken)throw new Error('Admin and worker credentials must be configured.');
 const enrolled=new Map([[workerId,workerToken]]);
 if(Object.keys(extraWorkers).length>7)throw new Error('At most eight workers may be enrolled');
 for(const [id,token] of Object.entries(extraWorkers)){
  if(enrolled.has(id)||!/^[a-zA-Z0-9_-]{1,50}$/.test(id)||typeof token!=='string'||token.length<32||token.includes('REPLACE_')||[...enrolled.values()].includes(token))
   throw new Error('Configure a unique additional worker ID and token of at least 32 characters');
  enrolled.set(id,token);
 }
 const hosts=new Map(enrolled);
 let slots=new Map();
 async function refreshSlots(){
  const current=new Map();
  for(const slot of await repo.managedSlots()){
   if(!hosts.has(slot.parent_id)||hosts.has(slot.id)||slot.id!==slot.parent_id+'__slot'+slot.slot_number)continue;
   current.set(slot.id,slot);
  }
  // Replace derived identities; statically enrolled hosts are preserved.
  for(const id of enrolled.keys())if(!hosts.has(id))enrolled.delete(id);
  for(const [id,slot] of current)enrolled.set(id,crypto.createHmac('sha256',hosts.get(slot.parent_id)).update('soros-slot-v1:'+id).digest('hex'));
  slots=current;
 }
 function selectedWorker(value){return typeof value==='string'&&enrolled.has(value)?value:workerId;}
 const app=express(),repo=repository(pool),sessions=new Map(),replay=createReplay(pool);
 app.disable('x-powered-by');app.engine('hbs',engine({extname:'.hbs',defaultLayout:'main',helpers:{
  eq:(x,y)=>x===y, json:x=>JSON.stringify(x,null,2), money,timeText,
  statusClass:s=>['running','online','success','PROTECTION_VERIFIED','POSITION_CLOSED','STRATEGY_PASSED','SIGNAL_REPORTED'].includes(s)?'green':['paused','requested','starting','draining','ENTRY_BLOCKED','ENTRY_WINDOW_EXPIRED'].includes(s)?'amber':['error','offline','SAFETY_STOP','HALT_NEW_ENTRIES','SIGNAL_SKIPPED'].includes(s)?'red':'muted'
 }}));
 app.set('view engine','hbs');app.set('views',path.join(__dirname,'views'));
 app.use((req,res,next)=>{res.set({'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Referrer-Policy':'same-origin','Content-Security-Policy':"default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",'Cache-Control':'no-store'});next();});
 app.use('/assets',express.static(path.join(__dirname,'public'),{index:false}));
 app.use(express.json({limit:'3mb'}));app.use(express.urlencoded({extended:false,limit:'16kb'}));
 const cookieName='soros_sid';
 function session(req){const pair=String(req.headers.cookie||'').split(';').map(s=>s.trim()).find(s=>s.startsWith(cookieName+'='));const id=pair?.slice(cookieName.length+1);const s=sessions.get(id);if(s&&s.expires>Date.now())return{id,...s};if(id)sessions.delete(id);return null;}
 async function auth(req,res,next){req.session=session(req);if(!req.session)return res.redirect('/login');res.locals.csrf=req.session.csrf;await refreshSlots();next();}
 function csrf(req,res,next){if(!same(req.body.csrf,req.session.csrf))return next(err('Invalid session token. Reload the page and try again.',403));next();}
 const limiter=new Map();
 app.get('/login',(req,res)=>session(req)?res.redirect('/'):res.render('login',{login:true,title:'Sign in'}));
 app.post('/login',(req,res)=>{
  // In-memory login throttling for this single-admin deployment.
  const key=req.ip,now=Date.now();let slot=limiter.get(key);if(!slot||slot.until<now)slot={attempts:0,until:now+600000};
  slot.attempts++;limiter.set(key,slot);
  if(slot.attempts>12)return res.status(429).render('login',{login:true,error:'Too many attempts. Try again later.',title:'Sign in'});
  if(!same(req.body.username,adminUser)||!same(req.body.password,adminPassword))return res.status(401).render('login',{login:true,error:'Incorrect credentials.',title:'Sign in'});
  limiter.delete(key);
  const old=session(req);if(old)sessions.delete(old.id);
  for(const [id,s] of sessions)if(s.expires<=now)sessions.delete(id);
  const id=random();sessions.set(id,{csrf:random(),expires:now+12*3600000});
  res.cookie(cookieName,id,{httpOnly:true,sameSite:'strict',secure:secureCookie,maxAge:12*3600000,path:'/'});res.redirect('/');
 });
 app.post('/logout',auth,csrf,(req,res)=>{sessions.delete(req.session.id);res.clearCookie(cookieName,{path:'/'});res.redirect('/login');});
 app.get('/healthz',(req,res)=>res.json({status:'ok',pid:process.pid}));
 app.post('/api/worker/:id/heartbeat',async(req,res)=>{
  if(!req.body||typeof req.body!=='object'||Array.isArray(req.body))throw err('Invalid heartbeat',400);
  await refreshSlots();
  const id=req.params.id;
  if(!enrolled.has(id)||!same(req.get('Authorization'),'Bearer '+enrolled.get(id)))throw err('Unauthorized',401);
  const slot=slots.get(id);
  const result=await repo.heartbeat(id,req.body,{slot,host:hosts.has(id)});
  if(slot?.pending_strategy){
   try{await repo.activateSlot(id);}catch(e){console.error('Managed assignment failed',e.code||e.message);}
  }
  if(hosts.has(id)&&req.body.managed_slots_v1===true){
   result.managed_slots=(await repo.managedSlots()).filter(s=>s.parent_id===id&&!hosts.has(s.id)).map(s=>({id:s.id,slot_number:s.slot_number,login:s.account_login,server:s.account_server,currency:s.account_currency,symbol:s.symbol}));
  }
  res.json(result);
 });
 function viewData(d,req,page){
  const chosen=selectedWorker(req.query.worker);
  const workers=d.workers.filter(w=>enrolled.has(w.id)).map(w=>{
   const fresh=Date.now()-new Date(w.last_seen).getTime()<30000,online=fresh&&w.online;
   return {...w,online,stale:!fresh,statusLabel:!fresh?'offline':w.status,displaySeen:timeText(w.last_seen),accountMode:({0:'Demo',1:'Contest',2:'Real'})[w.account_mode]||'Unknown',managed:slots.has(w.id),canTrade:online&&w.algo_allowed&&!slots.has(w.id)};
  });
  const running=(d.activeRuns||d.runs.filter(r=>r.actual_state!=='stopped')).filter(r=>enrolled.has(r.worker_id));
  const worker=workers.find(w=>w.id===chosen)||null;
  const active=running.find(r=>r.worker_id===chosen)||null;
  const workerChoices=[...enrolled.keys()].map(id=>{const w=workers.find(x=>x.id===id),r=running.find(x=>x.worker_id===id);return {id,selected:id===chosen,online:!!w?.online,account:w?.accountMode,server:w?.account_server,symbol:w?.symbol,run:r?.strategy_version_id,state:r?.actual_state||'idle',registry:w?.supported_strategies?.length?String(w.supported_strategies.length)+' reported':'Not reported — refresh supervisor'};});
  const events=d.events.map(e=>({...e,summary:fmtEvent(e),when:timeText(e.occurred_at),runShort:e.run_id.slice(0,8)}));
  const mosesEvents=d.mosesEvents.map(e=>({...e,when:timeText(e.payload.decision_utc||e.occurred_at),stage:e.payload.stage,side:e.payload.side,parent:e.payload.parent_tf,structure:e.payload.structure_tf,classification:e.payload.classification,price:e.payload.signal_price,sweep:e.payload.has_sweep?"Yes":"No",session:e.payload.session}));
  const decisions=d.decisions.map(e=>({...e,when:timeText(e.occurred_at),outcome:e.payload.outcome,stage:e.payload.stage,reason:e.payload.reason,bar:e.payload.bar_close_utc}));
  const demoMode=!!worker&&worker.canTrade&&worker.account_mode===0;
  const lowkeyMode=!!worker&&worker.account_mode===0;
  const realMode=!!worker&&worker.online&&worker.real_armed&&worker.account_mode===2&&!slots.has(chosen);
  const canStart=!!worker&&worker.online&&!active;
  const requestedStrategy=STRATEGIES.some(s=>s.id===req.query.strategy)?req.query.strategy:'sniper_v1';
  const strategyRows=STRATEGIES.map(s=>{
   const assignments=running.filter(r=>r.strategy_version_id===s.id).map(r=>({worker:r.worker_id,mode:r.mode,modeLabel:r.mode==='signals'?'Tracking signals':r.mode==='demo'?'Demo execution':'Real execution',state:r.actual_state,detail:r.detail}));
   const pending=[...slots.values()].filter(x=>x.pending_strategy===s.id).map(x=>({worker:x.id,modeLabel:'Tracking signals',state:'Provisioning',detail:x.detail}));
   const idle=workers.filter(w=>w.online&&(!s.diagnostic||w.supported_strategies?.includes(s.id))&&!running.some(r=>r.worker_id===w.id)&&!slots.get(w.id)?.pending_strategy&&(!s.demoOnly||Number(w.account_mode)===0));
   const preferred=s.diagnostic?idle.filter(w=>!w.managed):idle;
   const target=preferred.find(w=>w.id===chosen)||preferred[0]||idle[0];
   return {...s,assignments:[...assignments,...pending],targetWorker:target?.id,status:assignments.length?'Assigned':pending.length?'Provisioning':'Not started'};
  });
  const availableStrategies=STRATEGIES.map(s=>({...s,optionLabel:s.execution==='Track signals only'?s.name+' · Signals only':s.diagnostic?s.name+' · Demo only':s.name,selected:s.id===requestedStrategy,disabled:(s.demoOnly&&!lowkeyMode)||(s.diagnostic&&!worker?.supported_strategies?.includes(s.id))}));
  const snap=d.snapshot;
  const live=!!worker&&worker.online&&!!snap&&snap.account_login===worker.account_login&&snap.account_server===worker.account_server&&snap.account_mode===worker.account_mode&&snap.currency===worker.account_currency&&Date.now()-new Date(snap.observed_at).getTime()<40000;
  const positionsReady=live&&snap.position_count!==null&&Array.isArray(snap.positions);
  const livePositions=positionsReady?snap.positions.map(p=>({...p,opened:timeText(p.opened_at),profitText:money(p.profit),swapText:money(p.swap)})):[];
  const samples=(d.samples||[]).map(s=>({time:new Date(s.sample_time).getTime(),balance:Number(s.balance),equity:Number(s.equity)})).filter(s=>Number.isFinite(s.time)&&Number.isFinite(s.balance)&&Number.isFinite(s.equity));
  const performance=d.performance.map(p=>({...p,winRate:Number(p.trades)>0?(100*Number(p.wins)/Number(p.trades)).toFixed(1)+'%':'—'}));
  return {title:({trades:'Trades',logs:'Activity log',strategies:'Strategies',positions:'Live positions',analytics:'Analytics'})[page]||'Overview',page,worker,workers,active,canStart,realMode,
    demoMode,lowkeyMode,strategyRows,availableStrategies,managedOnly:slots.has(chosen),workerChoices,selectedWorkerId:chosen,currentPath:req.path,hasWorker:!!worker,csrf:req.session.csrf,runs:d.runs.map(r=>({...r,created:timeText(r.created_at),short:r.id.slice(0,8)})),
    events,decisions,mosesEvents,trades:d.trades.map(t=>({...t,opened:timeText(t.opened_at),closed:timeText(t.closed_at),net:money(t.net_profit)})),
    performance,live,positionsReady,livePositions,positionsTruncated:positionsReady&&snap.position_count>livePositions.length,positionCount:positionsReady?snap.position_count:null,floatingProfit:live?snap.floating_profit:null,snapshotTime:live?timeText(snap.observed_at):null,samples,sampleCount:samples.length,sampleStart:samples.length?timeText(samples[0].time):null,sampleEnd:samples.length?timeText(samples[samples.length-1].time):null,activeCount:running.length,tradeCount:d.trades.length,signalCount:events.filter(e=>e.event_type==='SIGNAL').length,updatedAt:timeText(new Date())};
 }
 for(const [route,page] of [['/','overview'],['/strategies','strategies'],['/positions','positions'],['/trades','trades'],['/analytics','analytics'],['/logs','logs']])
  app.get(route,auth,async(req,res)=>res.render(page,viewData(await repo.dashboard(selectedWorker(req.query.worker)),req,page)));
 app.get('/inspector',auth,async(req,res)=>{
  const chosen=selectedWorker(req.query.worker),runId=typeof req.query.run==='string'?req.query.run:null;
  const [d,i]=await Promise.all([repo.dashboard(chosen),repo.inspect(chosen,runId)]);
  const base=viewData(d,req,'inspector');
  res.render('inspector',{...base,title:'Strategy Inspector',inspection:inspector.summarize(i.run,i.events,i.totals,base.worker,i.latestDecision,i.latestOpportunity),
   inspectedRun:i.run,runChoices:i.runs.map(r=>({...r,selected:i.run?.id===r.id,name:inspector.names[r.strategy_version_id]||r.strategy_version_id,created:timeText(r.created_at)}))});
 });
 app.get('/replay',auth,async(req,res)=>{
  const base=viewData(await repo.dashboard(selectedWorker(req.query.worker)),req,'replay');
  const jobs=replay.recent(),jobId=typeof req.query.job==='string'?req.query.job:null;
  const job=jobId?replay.get(jobId):jobs[0]||null;
  res.render('replay',{...base,title:'Historical Replay',job,jobs,defaultSymbol:base.worker?.symbol||'XAUUSDm',jobId:job?.id||'',replayBusy:jobs.some(j=>['queued','running','cancelling'].includes(j.status))});
 });
 function replayCsrf(req,res,next){if(!same(req.get('X-CSRF-Token'),req.session.csrf))return next(err('Invalid session token.',403));next();}
 app.post('/api/replay/start',auth,replayCsrf,async(req,res)=>{
  if(!req.body||req.body.source!=='mt5')throw err('Select MT5 history or upload a ZIP.');
  const worker=(await pool.query('SELECT * FROM workers WHERE id=$1',[selectedWorker(req.body.worker)])).rows[0];
  res.status(202).json(await replay.start(req.body,null,worker));
 });
 app.post('/api/replay/upload',auth,replayCsrf,express.raw({type:'application/zip',limit:'48mb'}),async(req,res)=>{
  res.status(202).json(await replay.start({...req.query,source:'zip'},req.body,null));
 });
 app.get('/api/replay/:id',auth,(req,res)=>res.json(replay.get(req.params.id)));
 app.post('/api/replay/:id/cancel',auth,replayCsrf,(req,res)=>res.json(replay.cancel(req.params.id)));
 app.get('/api/replay/:id/result',auth,(req,res)=>res.sendFile(replay.result(req.params.id)));
 app.get('/workers',auth,async(req,res)=>{
  const chosen=selectedWorker(req.query.worker);
  const [d,caps,active]=await Promise.all([repo.dashboard(chosen),repo.capableHosts(),repo.activeRuns()]);
  const base=viewData(d,req,'workers');
  const machines=[...hosts.keys()].map(id=>{
   const w=base.workers.find(x=>x.id===id),cap=caps.find(x=>x.worker_id===id);
   const capable=!!cap&&Date.now()-new Date(cap.observed_at)<30000;
   const children=[...slots.values()].filter(x=>x.parent_id===id);
   return {id,online:!!w?.online,capable,ready:!!w?.online&&w.account_mode===0&&capable,mode:w?.accountMode||'Unknown',server:w?.account_server,symbol:w?.symbol,capacity:children.length,active:active.find(x=>x.worker_id===id)};
  });
  const rows=[...enrolled.keys()].map(id=>{
   const w=base.workers.find(x=>x.id===id),slot=slots.get(id),run=active.find(r=>r.worker_id===id);
   return {id,w,slot,run,online:!!w?.online,status:run?.actual_state||(slot?.pending_strategy?'Provisioning':w?.online?'Idle':'Offline'),
    requested:slot?.pending_strategy,assignment:slot?.detail,detail:w?.detail};
  });
  res.render('workers',{...base,title:'Worker Manager',machines,workerRows:rows});
 });
 app.post('/workers/launch',auth,csrf,async(req,res)=>{
  if(!hosts.has(req.body.parent))throw err('Unknown registered machine.',400);
  await repo.allocateSlot(req.body.parent,req.body.strategy,adminUser,[...hosts.keys()]);
  res.redirect('/workers?worker='+encodeURIComponent(selectedWorker(req.body.selected_worker)));
 });
 app.post('/workers/:id/cancel',auth,csrf,async(req,res)=>{
  if(!slots.has(req.params.id))throw err('Unknown managed worker.',404);
  await repo.cancelSlot(req.params.id,adminUser);res.redirect('/workers?worker='+encodeURIComponent(selectedWorker(req.body.selected_worker)));
 });
 async function systemView(req){
  const selected=selectedWorker(req.query.worker),base=viewData(await repo.dashboard(selected),req,'system');
  const [syncRows,gateRows,activeRows,pendingRows]=await Promise.all([
   pool.query('SELECT * FROM system_resync WHERE worker_id=$1',[selected]),
   pool.query('SELECT active FROM system_maintenance WHERE id=1'),
   pool.query("SELECT id, worker_id, actual_state FROM bot_runs WHERE actual_state<>'stopped'"),
   pool.query("SELECT id FROM managed_signal_slots WHERE pending_strategy IS NOT NULL")
  ]);
  let status=null,queued=null,managerError=false;
  try{status=manager.read('status');queued=manager.read('request');}catch{managerError=true;}
  const available=manager.fresh(status),busy=!!queued||status?.job?.status==='running';
  const job=status?.job;
  const sync=syncRows.rows[0],snapshot=base.snapshotTime;
  const verified=!!sync?.verified_at;
  const syncState=!sync?'Not requested':verified?'Verified':Date.now()-new Date(sync.requested_at).getTime()>60000?'Timed out':'Waiting for fresh snapshot';
  const v=status?.version,activeCount=activeRows.rowCount,maintenance=!!gateRows.rows[0]?.active;
  return {...base,title:'System Manager',managerAvailable:available,managerError,managerStatus:available?'Online':'Offline / not installed',managerSeen:timeText(status?.heartbeat),
   dashboardStatus:available?status.dashboard:'Online (not supervised)',databaseStatus:'Online',managerStarted:timeText(status?.startedAt),
   installed:status?.revision||v?.installed||'Not checked',latest:v?.latest||'Not checked',checkedAt:timeText(v?.checkedAt),versionMessage:v?.blocker||'Check GitHub to compare versions.',
   changes:v?.changes||[],job:queued?{action:queued.action,status:'queued',phase:'waiting',detail:'Waiting for local manager.',updatedAt:queued.requestedAt}:job,
   activeReplay:replay.recent().find(j=>['queued','running','cancelling'].includes(j.status)),timeline:(status?.timeline||[]).map(e=>({...e,when:timeText(e.at)})),canCheck:available&&!busy,canApply:available&&!busy&&v?.eligible&&!activeCount&&!maintenance&&!pendingRows.rowCount,
   canControl:available&&!busy&&!activeCount&&!maintenance&&!pendingRows.rowCount,pendingCount:pendingRows.rowCount,
   activeCount,maintenance,syncState,syncRequested:timeText(sync?.requested_at),snapshotVerified:verified,verifiedTime:timeText(sync?.verified_at),snapshot,workerDetail:base.worker?.detail,refreshError:false};
 }
 app.get('/system',auth,async(req,res)=>res.render('system',await systemView(req)));
 app.post('/system/update',auth,csrf,async(req,res)=>{
  const action=req.body.action;if(!['check','apply','restart-dashboard','start-worker'].includes(action))throw err('Unknown operation',400);
  const status=manager.read('status');
  if(!manager.fresh(status))throw err('Local Manager is offline. Start the Windows Manager task.',409);
  if(status.job?.status==='running'||manager.read('request'))throw err('An operation is already in progress.',409);
  if(action==='apply'){
   if(!status.version?.eligible||req.body.target!==status.version.latest)throw err('Check GitHub first and review the current eligible revision.',409);
  }
  if(['apply','restart-dashboard','start-worker'].includes(action)){
   if((await pool.query('SELECT active FROM system_maintenance WHERE id=1')).rows[0]?.active)throw err('Maintenance or replay is active.',409);
   if((await pool.query("SELECT id FROM bot_runs WHERE actual_state<>'stopped'")).rowCount)throw err('Stop and drain all active runs first.',409);
   if((await pool.query('SELECT id FROM managed_signal_slots WHERE pending_strategy IS NOT NULL')).rowCount)throw err('Cancel pending worker assignments first.',409);
  }
  try{manager.request(action,action==='apply'?status.version.latest:null);}catch(e){if(e.code==='EEXIST')throw err('An operation is already queued.',409);throw e;}
  res.redirect('/system?worker='+encodeURIComponent(selectedWorker(req.body.worker)));
 });
 app.post('/system/resync',auth,csrf,async(req,res)=>{
  const selected=selectedWorker(req.body.worker);
  const snap=(await pool.query('SELECT observed_at FROM worker_account_snapshots WHERE worker_id=$1',[selected])).rows[0];
  await pool.query('INSERT INTO system_resync(worker_id,requested_at,baseline_at) VALUES($1,$2,$3) ON CONFLICT(worker_id) DO UPDATE SET requested_at=EXCLUDED.requested_at,baseline_at=EXCLUDED.baseline_at,verified_at=NULL',[selected,new Date().toISOString(),snap?.observed_at||null]);
  res.redirect('/system?worker='+encodeURIComponent(selected));
 });
 app.get('/api/dashboard',auth,async(req,res)=>res.json(viewData(await repo.dashboard(selectedWorker(req.query.worker)),req,'overview')));
 app.post('/runs',auth,csrf,async(req,res)=>{if(!enrolled.has(req.body.worker_id))throw err('Unknown or unenrolled worker',400);await repo.createRun(req.body,adminUser);res.redirect('/?worker='+encodeURIComponent(req.body.worker_id));});
 app.post('/runs/:id/state',auth,csrf,async(req,res)=>{await repo.command(req.params.id,req.body.desired_state,adminUser,req.body.confirm_real);res.redirect((req.body.return_to==='workers'?'/workers':'/')+'?worker='+encodeURIComponent(selectedWorker(req.body.selected_worker)));});
 app.use((req,res)=>res.status(404).send('Not found'));
 app.use((e,req,res,next)=>{
  const status=e.status||500;
  if(status>=500)console.error('Request failed',e.code||e.message);
  const message=status>=500?'Request failed. Check server logs.':e.message;
  if(req.path.startsWith('/api/'))return res.status(status).json({error:message});
  res.status(status).render('error',{title:'Request failed',error:message,login:!session(req),csrf:session(req)?.csrf});
 });
 return app;
}
module.exports={createApp};
