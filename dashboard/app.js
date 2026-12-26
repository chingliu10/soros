const express=require('express');
const {engine}=require('express-handlebars');
const path=require('node:path');
const crypto=require('node:crypto');
const {repository,err}=require('./store');
const {research}=require('./research');
function same(a,b){
 const x=Buffer.from(String(a||'')),y=Buffer.from(String(b||''));
 return x.length===y.length&&crypto.timingSafeEqual(x,y);
}
const random=()=>crypto.randomBytes(32).toString('hex');
const ZONES=['Africa/Dar_es_Salaam','UTC','Europe/Berlin','Europe/London','America/New_York'];
function formatTime(x,zone='UTC'){
 if(!x)return '—';
 const d=new Date(x);if(!Number.isFinite(d.getTime()))return '—';
 if(zone==='UTC')return d.toISOString().replace('T',' ').slice(0,19)+' UTC';
 return new Intl.DateTimeFormat('en-GB',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23',timeZoneName:'shortOffset'}).format(d);
}
function slotToken(token,slotId){return crypto.createHmac('sha256',token).update('soros-slot-v1:'+slotId).digest('hex');}
const money=x=>x==null?'—':Number(x).toFixed(2);
const fmtEvent=e=>{const p=e.payload||{};return p.reason||p.outcome||p.action||p.side||p.message||((p.ticket!=null)?'Ticket '+p.ticket:'');};
function createApp({pool,adminUser,adminPassword,workerId,workerToken,extraWorkers={},secureCookie=false,researchOptions={}}){
 if(!adminUser||!adminPassword||!workerId||!workerToken||!/^[a-zA-Z0-9_-]{1,50}$/.test(workerId)||/(?:__slot|__demo)/.test(workerId))throw new Error('Admin and worker credentials must be configured.');
 const enrolled=new Map([[workerId,workerToken]]);
 if(Object.keys(extraWorkers).length>7)throw new Error('At most eight workers may be enrolled');
 for(const [id,token] of Object.entries(extraWorkers)){
  if(/(?:__slot|__demo)/.test(id)||enrolled.has(id)||!/^[a-zA-Z0-9_-]{1,50}$/.test(id)||typeof token!=='string'||token.length<32||token.includes('REPLACE_')||[...enrolled.values()].includes(token))
   throw new Error('Configure a unique additional worker ID and token of at least 32 characters');
  enrolled.set(id,token);
 }
 function derivedSlot(id){
  if(typeof id!=='string')return null;
  const m=/^([a-zA-Z0-9_-]{1,50})__(slot|demo)([2-8])$/.exec(id);
  return m&&enrolled.has(m[1])?{parent:m[1],role:m[2],token:slotToken(enrolled.get(m[1]),id)}:null;
 }
 function credential(id){return enrolled.get(id)||derivedSlot(id)?.token;}
 function selectedWorker(value){return typeof value==='string'&&credential(value)?value:workerId;}
 const app=express(),repo=repository(pool),sessions=new Map(),lab=research(researchOptions);
 app.disable('x-powered-by');app.engine('hbs',engine({extname:'.hbs',defaultLayout:'main',helpers:{
  eq:(x,y)=>x===y, json:x=>JSON.stringify(x,null,2), money,timeText:formatTime,
  statusClass:s=>['running','online','success','PROTECTION_VERIFIED','POSITION_CLOSED','STRATEGY_PASSED','SIGNAL_REPORTED'].includes(s)?'green':['paused','requested','starting','draining','ENTRY_BLOCKED','ENTRY_WINDOW_EXPIRED'].includes(s)?'amber':['error','offline','SAFETY_STOP','HALT_NEW_ENTRIES','SIGNAL_SKIPPED'].includes(s)?'red':'muted'
 }}));
 app.set('view engine','hbs');app.set('views',path.join(__dirname,'views'));
 app.use((req,res,next)=>{res.set({'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Referrer-Policy':'same-origin','Content-Security-Policy':"default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",'Cache-Control':'no-store'});next();});
 app.use('/assets',express.static(path.join(__dirname,'public'),{index:false}));
 app.use(express.json({limit:'3mb'}));app.use(express.urlencoded({extended:false,limit:'16kb'}));
 const cookieName='soros_sid';
 function session(req){const pair=String(req.headers.cookie||'').split(';').map(s=>s.trim()).find(s=>s.startsWith(cookieName+'='));const id=pair?.slice(cookieName.length+1);const s=sessions.get(id);if(s&&s.expires>Date.now())return{id,...s};if(id)sessions.delete(id);return null;}
 function auth(req,res,next){req.session=session(req);if(!req.session)return res.redirect('/login');res.locals.csrf=req.session.csrf;
  const tz=String(req.headers.cookie||'').split(';').map(x=>x.trim()).find(x=>x.startsWith('soros_tz='))?.slice(9);
  req.zone=ZONES.includes(tz)?tz:'Africa/Dar_es_Salaam';
  res.locals.zone=req.zone;res.locals.zones=ZONES.map(id=>({id,selected:id===req.zone}));next();}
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
 app.post('/settings/timezone',auth,csrf,(req,res)=>{
  if(!ZONES.includes(req.body.zone))throw err('Unsupported display time zone');
  res.cookie('soros_tz',req.body.zone,{httpOnly:true,sameSite:'strict',secure:secureCookie,maxAge:365*86400000,path:'/',encode:v=>v});
  res.redirect('/');
 });
 app.get('/healthz',(req,res)=>res.json({status:'ok'}));
 app.post('/api/worker/:id/heartbeat',async(req,res)=>{
  if(!credential(req.params.id)||!same(req.get('Authorization'),'Bearer '+credential(req.params.id)))throw err('Unauthorized',401);
  // Derived signal slots are read-only; derived demo slots cannot arm real trading.
  const role=derivedSlot(req.params.id)?.role;
  const body=role?{...req.body,algo_allowed:role==='demo'&&req.body.account?.mode===0&&req.body.algo_allowed===true,real_armed:false,online:req.body.online===true&&(role!=='demo'||req.body.account?.mode===0)}:req.body;
  res.json(await repo.heartbeat(req.params.id,body));
 });
 function viewData(d,req,page){
  const chosen=selectedWorker(req.query.worker);const timeText=x=>formatTime(x,req.zone);
  const workers=d.workers.filter(w=>credential(w.id)).map(w=>{
   const fresh=Date.now()-new Date(w.last_seen).getTime()<30000,online=fresh&&w.online;
   return {...w,online,stale:!fresh,statusLabel:!fresh?'offline':w.status,displaySeen:timeText(w.last_seen),accountMode:({0:'Demo',1:'Contest',2:'Real'})[w.account_mode]||'Unknown',canTrade:online&&w.algo_allowed};
  });
  const running=d.runs.filter(r=>r.actual_state!=='stopped');
  const worker=workers.find(w=>w.id===chosen)||null;
  const active=running.find(r=>r.worker_id===chosen)||null;
  const workerChoices=[...new Set([...enrolled.keys(),...workers.map(w=>w.id)])].map(id=>{const w=workers.find(x=>x.id===id),r=running.find(x=>x.worker_id===id);return {id,selected:id===chosen,online:!!w?.online,account:w?.accountMode,server:w?.account_server,symbol:w?.symbol,run:r?.strategy_version_id,state:r?.actual_state||'idle'};});
  const events=d.events.map(e=>({...e,summary:fmtEvent(e),when:timeText(e.occurred_at),runShort:e.run_id.slice(0,8)}));
  const decisions=d.decisions.map(e=>({...e,when:timeText(e.occurred_at),outcome:e.payload.outcome,stage:e.payload.stage,reason:e.payload.reason,bar:e.payload.bar_close_utc}));
  const demoMode=!!worker&&worker.canTrade&&worker.account_mode===0;
  const lowkeyMode=!!worker&&worker.account_mode===0;
  const realMode=!!worker&&worker.online&&worker.real_armed&&worker.account_mode===2;
  const canStart=!!worker&&worker.online&&!active;
  const snap=d.snapshot;
  const live=!!worker&&worker.online&&!!snap&&snap.account_login===worker.account_login&&snap.account_server===worker.account_server&&snap.account_mode===worker.account_mode&&snap.currency===worker.account_currency&&Date.now()-new Date(snap.observed_at).getTime()<40000;
  const positionsReady=live&&snap.position_count!==null&&Array.isArray(snap.positions);
  const livePositions=positionsReady?snap.positions.map(p=>({...p,opened:timeText(p.opened_at),profitText:money(p.profit),swapText:money(p.swap)})):[];
  const samples=(d.samples||[]).map(s=>({time:new Date(s.sample_time).getTime(),balance:Number(s.balance),equity:Number(s.equity)})).filter(s=>Number.isFinite(s.time)&&Number.isFinite(s.balance)&&Number.isFinite(s.equity));
  const performance=d.performance.map(p=>({...p,winRate:Number(p.trades)>0?(100*Number(p.wins)/Number(p.trades)).toFixed(1)+'%':'—'}));
  return {title:({trades:'Trades',logs:'Activity log',strategies:'Strategies',positions:'Live positions',analytics:'Analytics'})[page]||'Overview',page,worker,workers,active,canStart,realMode,
    demoMode,lowkeyMode,workerChoices,selectedWorkerId:chosen,currentPath:req.path,hasWorker:!!worker,csrf:req.session.csrf,runs:d.runs.map(r=>({...r,created:timeText(r.created_at),short:r.id.slice(0,8)})),
    events,decisions,trades:d.trades.map(t=>({...t,opened:timeText(t.opened_at),closed:timeText(t.closed_at),net:money(t.net_profit)})),
    performance,live,positionsReady,livePositions,positionsTruncated:positionsReady&&snap.position_count>livePositions.length,positionCount:positionsReady?snap.position_count:null,floatingProfit:live?snap.floating_profit:null,snapshotTime:live?timeText(snap.observed_at):null,samples,sampleCount:samples.length,sampleStart:samples.length?timeText(samples[0].time):null,sampleEnd:samples.length?timeText(samples[samples.length-1].time):null,activeCount:running.length,tradeCount:d.trades.length,signalCount:events.filter(e=>e.event_type==='SIGNAL').length,updatedAt:timeText(new Date())};
 }
 for(const [route,page] of [['/','overview'],['/strategies','strategies'],['/positions','positions'],['/trades','trades'],['/analytics','analytics'],['/logs','logs']])
  app.get(route,auth,async(req,res)=>res.render(page,viewData(await repo.dashboard(selectedWorker(req.query.worker)),req,page)));
 app.get('/api/dashboard',auth,async(req,res)=>res.json(viewData(await repo.dashboard(selectedWorker(req.query.worker)),req,'overview')));
 app.post('/runs',auth,csrf,async(req,res)=>{if(!credential(req.body.worker_id))throw err('Unknown or unenrolled worker',400);
  const role=derivedSlot(req.body.worker_id)?.role;
  if(role==='slot'&&req.body.mode!=='signals')throw err('This slot is signal-only.',409);
  if(role==='demo'&&req.body.mode==='real')throw err('Derived account slots are demo-only.',409);await repo.createRun(req.body,adminUser);res.redirect('/?worker='+encodeURIComponent(req.body.worker_id));});
 app.post('/runs/:id/state',auth,csrf,async(req,res)=>{await repo.command(req.params.id,req.body.desired_state,adminUser,req.body.confirm_real);res.redirect('/?worker='+encodeURIComponent(selectedWorker(req.body.selected_worker)));});
 app.get('/research',auth,(req,res)=>{
  const job=req.query.id?lab.read(req.query.id):null;
  const r=job?.result;
  res.render('research',{title:'Historical research',page:'research',csrf:req.session.csrf,
   datasets:lab.datasets(),jobs:lab.recent(),job,
   result:r?{...r,net:Number(r.stress_R).toFixed(3),dd:Number(r.max_drawdown_R).toFixed(3),
    trades:r.trades.map(t=>({...t,result_R:t.stress_R.toFixed(3),at:formatTime(t.time,req.zone),exit:formatTime(t.exit_utc,req.zone)}))}:null,
   updatedAt:formatTime(new Date(),req.zone)});
 });
 app.post('/research',auth,csrf,(req,res)=>res.redirect('/research?id='+lab.start(req.body)));
 app.get('/api/research/:id/tape',auth,(req,res)=>res.json(lab.tape(req.params.id,req.query.chunk)));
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
module.exports={createApp,formatTime,slotToken};

