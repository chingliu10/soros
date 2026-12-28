const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {newDb}=require('pg-mem');
const request=require('supertest');
const {createApp}=require('../dashboard/app');
const {normalizeRun}=require('../dashboard/store');
const token='test-worker-token-with-more-than-32-characters';
const account={login:'1234',server:'Test-Demo',mode:0,currency:'USD',balance:1000,equity:1000};
const setup=(extraWorkers={})=>{
 const mem=newDb();mem.public.none(fs.readFileSync(path.join(__dirname,'../db/schema.sql'),'utf8'));
 const {Pool}=mem.adapters.createPg(),pool=new Pool();
 const app=createApp({pool,adminUser:'admin',adminPassword:'test-password-only',workerId:'mt5-01',workerToken:token,extraWorkers});
 return {app,pool};
};
async function login(app){
 const a=request.agent(app);
 await a.post('/login').type('form').send({username:'admin',password:'test-password-only'}).expect(302);
 const page=await a.get('/').expect(200);
 const csrf=page.text.match(/name="csrf" value="([a-f0-9]+)"/)[1];
 return {a,csrf};
}
const heartbeat=(app,body)=>request(app).post('/api/worker/mt5-01/heartbeat').set('Authorization','Bearer '+token).send(body);
const online={account,symbol:'XAUUSDm',online:true,algo_allowed:true,real_armed:false,status:'idle',events:[]};
test('account gates and signs-only defaults',()=>{
 const w={online:true,last_seen:new Date(),account_login:'1234',account_server:'Test-Demo',account_mode:0,account_currency:'USD',symbol:'XAUUSDm',algo_allowed:true,real_armed:false};
 const b={strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'signals'};
 assert.equal(normalizeRun(b,w).risk_money,null);
 assert.throws(()=>normalizeRun({...b,mode:'real'},w),/not locally armed/);
 assert.throws(()=>normalizeRun({...b,symbol:'EURUSD'},w),/supported gold symbol/);
 assert.throws(()=>normalizeRun({...b,mode:'demo'},w),/positive/);
 assert.throws(()=>normalizeRun(b,{...w,last_seen:new Date(0)}),/online/);
 const real={...w,account_mode:2,real_armed:true};
 const risk={risk_money:10,max_lots:.01,max_spread:.5,max_slippage:.1};
 assert.throws(()=>normalizeRun({...b,...risk,mode:'real'},real),/exact live/);
 assert.equal(normalizeRun({...b,...risk,mode:'real',confirm_real:'LIVE 1234 Test-Demo'},real).mode,'real');
});
test('private pages, worker auth, csrf, run lifecycle and exactly-once telemetry',async()=>{
 const {app,pool}=setup();
 try{
  await request(app).get('/').expect(302);
  await request(app).post('/api/worker/mt5-01/heartbeat').send(online).expect(401);
  await heartbeat(app,online).expect(200);
  const {a,csrf}=await login(app);
  const base={csrf,worker_id:'mt5-01',strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'demo',risk_money:'10',max_lots:'.01',max_spread:'.5',max_slippage:'.1'};
  await a.post('/runs').type('form').send({...base,csrf:'bad'}).expect(403);
  await a.post('/runs').type('form').send(base).expect(302);
  const first=(await heartbeat(app,online).expect(200)).body.run;
  assert.equal(first.desired_state,'running');assert.equal(first.account_login,'1234');
  await a.post('/runs').type('form').send(base).expect(409);
  const at=new Date().toISOString();
  const events=[
    {id:'a'.repeat(64),run_id:first.id,payload:{utc:at,event:'FILL_CONFIRMED',ticket:7,side:'BUY',actual_entry:2000,stop:1998,target:2004,volume:.01,estimated_risk:2,currency:'USD'}},
    {id:'b'.repeat(64),run_id:first.id,payload:{utc:at,event:'PROTECTION_VERIFIED',ticket:7,sl:1998,tp:2004}},
    {id:'c'.repeat(64),run_id:first.id,payload:{utc:at,event:'BAR_DECISION',outcome:'NO_SIGNAL',stage:'NO_NESTED_SIGNAL'}},
    {id:'d'.repeat(64),run_id:first.id,payload:{utc:at,event:'POSITION_CLOSED',ticket:7,net_account_currency:3.9,currency:'USD',initial_estimated_risk:2}}
  ];
  const runReport={id:first.id,state:'running'};
  const eventResponse=await heartbeat(app,{...online,run:runReport,events}).expect(200);
  assert.equal(eventResponse.body.accepted,4);
  await heartbeat(app,{...online,run:runReport,events}).expect(200);
  assert.equal((await pool.query('SELECT * FROM events')).rowCount,4);
  const t=(await pool.query('SELECT * FROM trades')).rows[0];assert.equal(Number(t.net_profit),3.9);assert.equal(t.protection_verified,true);
  const trades=await a.get('/trades').expect(200);assert.match(trades.text,/3.9/);
  const logs=await a.get('/logs').expect(200);assert.match(logs.text,/NO_SIGNAL/);
  await a.post('/runs/'+first.id+'/state').type('form').send({csrf,desired_state:'paused'}).expect(302);
  assert.equal((await heartbeat(app,online)).body.run.desired_state,'paused');
  await a.post('/runs/'+first.id+'/state').type('form').send({csrf,desired_state:'stopped'}).expect(302);
  assert.equal((await heartbeat(app,{...online,run:{id:first.id,state:'stopped',drained:false}})).body.run.desired_state,'stopped');
  assert.equal((await heartbeat(app,{...online,run:{id:first.id,state:'stopped',drained:true}})).body.run,null);
  await a.post('/runs').type('form').send({...base,mode:'signals'}).expect(302);
  const second=(await heartbeat(app,online)).body.run;assert.notEqual(second.id,first.id);
  await heartbeat(app,{...online,events:[{...events[0],run_id:'foreign'}]}).expect(403);
 }finally{await pool.end();}
});

test('strategy catalogue is private and Lowkey remains non-executable',async()=>{
 const {app,pool}=setup();
 try{
  await request(app).get('/strategies').expect(302);
  await heartbeat(app,online).expect(200);
  const {a,csrf}=await login(app);
  const catalog=await a.get('/strategies').expect(200);
  assert.match(catalog.text,/Lowkey Pyramid V1/);
  assert.match(catalog.text,/Signals only/);
  assert.match(catalog.text,/Not integrated/);
  const overview=await a.get('/').expect(200);
  assert.match(overview.text,/value="lowkey_v1"[^>]*>Lowkey Pyramid V1 · Signals only/);
  await a.post('/runs').type('form').send({csrf,worker_id:'mt5-01',strategy_version_id:'lowkey_v1',symbol:'XAUUSDm',mode:'demo'}).expect(409);
  assert.equal((await pool.query('SELECT * FROM bot_runs')).rowCount,0);
 }finally{await pool.end();}
});

test('live positions and account analytics distinguish empty, unavailable and account identity',async()=>{
 const {app,pool}=setup();
 try{
  const {a}=await login(app);
  await request(app).get('/positions').expect(302);
  await request(app).get('/analytics').expect(302);
  const observed_at=new Date().toISOString();
  const sample={...account,observed_at,floating_profit:4.5,position_count:1,positions:[
   {ticket:'900',symbol:'XAUUSDm',side:'BUY',volume:.01,entry:2000,current:2004.5,sl:1995,tp:2010,profit:4.5,swap:0,magic:'0',opened_at:observed_at}
  ]};
  await heartbeat(app,{...online,account:sample}).expect(200);
  let page=await a.get('/positions').expect(200);
  assert.match(page.text,/900/);assert.match(page.text,/4.50/);assert.match(page.text,/manual and non-SOROS/);
  let analytics=await a.get('/analytics').expect(200);
  assert.match(analytics.text,/equity-chart/);
  await heartbeat(app,{...online,account:sample}).expect(200);
  assert.equal((await pool.query('SELECT * FROM account_equity_samples')).rowCount,1);
  await heartbeat(app,{...online,account:{...sample,positions:null,position_count:null}}).expect(200);
  page=await a.get('/positions').expect(200);
  assert.match(page.text,/No current position snapshot/);assert.doesNotMatch(page.text,/Broker reports no open positions/);
  await heartbeat(app,{...online,account:{...sample,positions:[],position_count:0,floating_profit:0}}).expect(200);
  page=await a.get('/positions').expect(200);assert.match(page.text,/Broker reports no open positions/);
  await heartbeat(app,{...online,account:{...sample,login:'5678',mode:0,balance:200,equity:200,positions:[],position_count:0}}).expect(200);
  assert.equal((await pool.query('SELECT * FROM account_equity_samples')).rowCount,2);
  const data=(await a.get('/api/dashboard').expect(200)).body;
  assert.equal(data.samples.length,1);assert.equal(data.samples[0].equity,200);
  await heartbeat(app,{...online,online:false,account:{...sample,login:'5678'}}).expect(200);
  page=await a.get('/positions').expect(200);assert.match(page.text,/No current position snapshot/);
 }finally{await pool.end();}
});

test('enrolled workers run different strategy signals in parallel, with isolated commands',async()=>{
 const secondToken='second-test-worker-token-unique-32-plus';
 const {app,pool}=setup({'mt5-02':secondToken});
 const hb2=body=>request(app).post('/api/worker/mt5-02/heartbeat').set('Authorization','Bearer '+secondToken).send(body);
 try{
  await heartbeat(app,online).expect(200);
  await request(app).post('/api/worker/mt5-02/heartbeat').set('Authorization','Bearer '+token).send(online).expect(401);
  await hb2(online).expect(200);
  const {a,csrf}=await login(app);
  const first={csrf,worker_id:'mt5-01',strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'signals'};
  const second={...first,worker_id:'mt5-02',strategy_version_id:'lowkey_v1'};
  await a.post('/runs').type('form').send(first).expect(302);
  await a.post('/runs').type('form').send({...second,strategy_version_id:'sniper_v1'}).expect(409);
  await a.post('/runs').type('form').send({...second,mode:'demo'}).expect(409);
  await a.post('/runs').type('form').send(second).expect(302);
  const r1=(await heartbeat(app,online).expect(200)).body.run;
  const r2=(await hb2(online).expect(200)).body.run;
  assert.equal(r1.strategy_version_id,'sniper_v1');assert.equal(r2.strategy_version_id,'lowkey_v1');assert.notEqual(r1.id,r2.id);
  const d=(await a.get('/api/dashboard?worker=mt5-02').expect(200)).body;
  assert.equal(d.activeCount,2);assert.equal(d.worker.id,'mt5-02');assert.equal(d.active.id,r2.id);
  await a.post('/runs/'+r2.id+'/state').type('form').send({csrf,desired_state:'paused',selected_worker:'mt5-02'}).expect(302);
  assert.equal((await heartbeat(app,online).expect(200)).body.run.desired_state,'running');
  assert.equal((await hb2(online).expect(200)).body.run.desired_state,'paused');
  await a.post('/runs/'+r2.id+'/state').type('form').send({csrf,desired_state:'stopped',selected_worker:'mt5-02'}).expect(302);
  await hb2({...online,run:{id:r2.id,state:'stopped',drained:true}}).expect(200);
  await a.post('/runs/'+r1.id+'/state').type('form').send({csrf,desired_state:'stopped'}).expect(302);
  await heartbeat(app,{...online,run:{id:r1.id,state:'stopped',drained:true}}).expect(200);
  const limits={risk_money:'10',max_lots:'.01',max_spread:'.5',max_slippage:'.1'};
  await a.post('/runs').type('form').send({...first,mode:'demo',...limits}).expect(302);
  await a.post('/runs').type('form').send({...first,worker_id:'mt5-02',mode:'demo',...limits}).expect(409);
  await hb2({...online,account:{...account,login:'5678'}}).expect(200);
  await a.post('/runs').type('form').send({...first,worker_id:'mt5-02',mode:'demo',...limits}).expect(302);
 }finally{await pool.end();}
});


test('Moses 2024 signals only on assigned demo: registration, event relay, execution blocked',async()=>{
 const {app,pool}=setup();
 try{
  await heartbeat(app,online).expect(200);
  const {a,csrf}=await login(app);
  const page=await a.get('/').expect(200);
  assert.match(page.text,/value="moses_2024_v1"/);
  const base={csrf,worker_id:'mt5-01',strategy_version_id:'moses_2024_v1',symbol:'XAUUSDm'};
  await a.post('/runs').type('form').send({...base,mode:'demo'}).expect(409);
  await a.post('/runs').type('form').send({...base,mode:'real'}).expect(409);
  await a.post('/runs').type('form').send({...base,mode:'signals'}).expect(302);
  const run=(await heartbeat(app,online).expect(200)).body.run;
  assert.equal(run.strategy_version_id,'moses_2024_v1');
  assert.equal(run.mode,'signals');
  const event={id:'e'.repeat(64),run_id:run.id,payload:{utc:new Date().toISOString(),event:'MOSES_OPPORTUNITY',stage:'CANDIDATE',side:'BUY',parent_id:'M15:test',symbol:'XAUUSDm'}};
  await heartbeat(app,{...online,run:{id:run.id,state:'running'},events:[event]}).expect(200);
  assert.equal((await pool.query("SELECT * FROM events WHERE event_type='MOSES_OPPORTUNITY'")).rowCount,1);
  assert.match((await a.get('/logs').expect(200)).text,/MOSES_OPPORTUNITY/);
  const overview=await a.get('/').expect(200);assert.match(overview.text,/Moses 2024 opportunities/);assert.match(overview.text,/CANDIDATE/);
 }finally{await pool.end();}
});

test('system manager is authenticated, has a separate maintenance gate and resync verifies a new snapshot',async()=>{
 const {app,pool}=setup();
 try{
  await request(app).get('/system').expect(302);
  const {a,csrf}=await login(app);
  const s=await a.get('/system').expect(200);assert.match(s.text,/System Manager/);assert.match(s.text,/Resync MT5/);
  await a.post('/system/resync').type('form').send({csrf:'bad'}).expect(403);
  await a.post('/system/update').type('form').send({csrf,action:'execute'}).expect(400);
  const before=new Date(Date.now()-1000).toISOString();
  const snapshot=t=>({...online,account:{...account,observed_at:t,position_count:0,positions:[],floating_profit:0}});
  await heartbeat(app,snapshot(before)).expect(200);
  await a.post('/system/resync').type('form').send({csrf,worker:'mt5-01'}).expect(302);
  assert.match((await a.get('/system').expect(200)).text,/Waiting for fresh snapshot/);
  await heartbeat(app,snapshot(before)).expect(200);
  assert.match((await a.get('/system').expect(200)).text,/Waiting for fresh snapshot/);
  await new Promise(r=>setTimeout(r,10));
  await heartbeat(app,snapshot(new Date().toISOString())).expect(200);
  assert.match((await a.get('/system').expect(200)).text,/Verified at/);
  assert.ok((await pool.query('SELECT verified_at FROM system_resync')).rows[0].verified_at);
  const {acquireMaintenance,releaseMaintenance,updateEligibility}=require('../manager/manager');
  assert.equal(updateEligibility(['dashboard/views/layouts/main.hbs','dashboard/public/app.js']),true);
  assert.equal(updateEligibility(['engine/soros_engine/agent.py']),false);
  assert.equal(updateEligibility(['db/schema.sql']),false);
  await acquireMaintenance(pool);
  const b={csrf,worker_id:'mt5-01',strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'signals'};
  await a.post('/runs').type('form').send(b).expect(409);
  await releaseMaintenance(pool);
  await a.post('/runs').type('form').send(b).expect(302);
  await assert.rejects(acquireMaintenance(pool),/Stop and drain/);
 }finally{await pool.end();}
});

test('Inspector is private, worker scoped, and never invents missing setup evidence',async()=>{
 const {app,pool}=setup({'mt5-02':'secondary-worker-token-more-than-32-characters'});
 try{
  await request(app).get('/inspector').expect(302);
  await heartbeat(app,online).expect(200);
  const token2='secondary-worker-token-more-than-32-characters';
  await request(app).post('/api/worker/mt5-02/heartbeat').set('Authorization','Bearer '+token2).send(online).expect(200);
  const {a,csrf}=await login(app);
  const base={csrf,symbol:'XAUUSDm',mode:'signals'};
  await a.post('/runs').type('form').send({...base,worker_id:'mt5-01',strategy_version_id:'moses_2024_v1'}).expect(302);
  await a.post('/runs').type('form').send({...base,worker_id:'mt5-02',strategy_version_id:'lowkey_v1'}).expect(302);
  const r=(await heartbeat(app,online).expect(200)).body.run;
  const r2=(await request(app).post('/api/worker/mt5-02/heartbeat').set('Authorization','Bearer '+token2).send(online).expect(200)).body.run;
  const at=new Date().toISOString();
  await heartbeat(app,{...online,run:{id:r.id,state:'running'},events:[
    {id:'1'.repeat(64),run_id:r.id,payload:{utc:at,event:'BAR_DECISION',strategy:'moses_2024_v1',bar_close_utc:at,stage:'NO_SIGNAL',outcome:'NO_SIGNAL'}},
    {id:'2'.repeat(64),run_id:r.id,payload:{utc:at,event:'MOSES_OPPORTUNITY',stage:'CANDIDATE',parent_tf:'M15',structure_tf:'M5',parent_id:'parent-test',setup_id:'candidate-test',classification:'BOS',has_sweep:false,side:'BUY'}}
  ]}).expect(200);
  await request(app).post('/api/worker/mt5-02/heartbeat').set('Authorization','Bearer '+token2).send({...online,run:{id:r2.id,state:'running'},events:[
    {id:'3'.repeat(64),run_id:r2.id,payload:{utc:at,event:'BAR_DECISION',strategy:'lowkey_v1',bar_close_utc:at,outcome:'NO_SIGNAL',reason:'OTHER_WORKER_SECRET_MARKER'}}
  ]}).expect(200);
  const html=(await a.get('/inspector?worker=mt5-01').expect(200)).text;
  assert.match(html,/candidate-test/);assert.match(html,/Individual failed gates were not reported/);assert.match(html,/Not observed/);assert.doesNotMatch(html,/OTHER_WORKER_SECRET_MARKER/);
  await a.get('/inspector?worker=mt5-01&run='+r2.id).expect(404);
  assert.match((await a.get('/inspector?worker=mt5-02').expect(200)).text,/OTHER_WORKER_SECRET_MARKER/);
 }finally{await pool.end();}
});
test('Replay routes require authentication and CSRF, validate date ranges and reject unfrozen strategies',async()=>{
 const {app,pool}=setup();
 try{
  await request(app).get('/replay').expect(302);
  const {a,csrf}=await login(app);
  assert.match((await a.get('/replay').expect(200)).text,/Experimental paper trading/);
  const good={strategy:'moses_2024_v1',symbol:'XAUUSDm',source:'mt5',model:'paper',start:'2025-01-01',end:'2026-01-01',balance:100,risk:1,rr:4,spread:.2,fee:0};
  await a.post('/api/replay/start').send(good).expect(403);
  await a.post('/api/replay/start').set('X-CSRF-Token',csrf).send({...good,strategy:'sniper_v1'}).expect(400);
  await a.post('/api/replay/start').set('X-CSRF-Token',csrf).send({...good,start:'2025-02-30'}).expect(400);
  await a.post('/api/replay/start').set('X-CSRF-Token',csrf).send({...good,end:'2027-01-01'}).expect(400);
  await a.get('/api/replay/invalid/result').expect(404);
  await a.post('/api/replay/upload?'+new URLSearchParams({...good,source:'zip'})).set('X-CSRF-Token',csrf).set('Content-Type','application/zip').send(Buffer.from('not a zip')).expect(400);
  assert.equal((await pool.query('SELECT * FROM bot_runs')).rowCount,0);
 }finally{await pool.end();}
});

test('managed worker launch provisions Moses beside two existing runs without a new manually entered token',async()=>{
 const {createHmac}=require('node:crypto');
 const secondary='additional-test-token-with-32-characters';
 const {app,pool}=setup({'mt5-02':secondary});
 try{
  await request(app).get('/workers').expect(302);
  await heartbeat(app,online).expect(200);
  await request(app).post('/api/worker/mt5-02/heartbeat').set('Authorization','Bearer '+secondary).send(online).expect(200);
  const {a,csrf}=await login(app);
  const base={csrf,symbol:'XAUUSDm',mode:'signals'};
  await a.post('/runs').type('form').send({...base,worker_id:'mt5-01',strategy_version_id:'lowkey_v1'}).expect(302);
  await a.post('/runs').type('form').send({...base,worker_id:'mt5-02',strategy_version_id:'sniper_v1'}).expect(302);
  const launch={csrf,parent:'mt5-01',strategy:'moses_2024_v1'};
  await a.post('/workers/launch').type('form').send({...launch,csrf:'bad'}).expect(403);
  await a.post('/workers/launch').type('form').send(launch).expect(409); // legacy agent incapable
  await heartbeat(app,{...online,managed_slots_v1:true}).expect(200);
  await a.post('/workers/launch').type('form').send(launch).expect(302);
  await a.post('/workers/launch').type('form').send(launch).expect(409);
  const host=(await heartbeat(app,{...online,managed_slots_v1:true}).expect(200)).body;
  assert.equal(host.managed_slots.length,1);
  const id=host.managed_slots[0].id;assert.equal(id,'mt5-01__slot2');
  assert.equal(host.managed_slots[0].login,account.login);assert.equal(host.managed_slots[0].token,undefined);
  const childToken=createHmac('sha256',token).update('soros-slot-v1:'+id).digest('hex');
  const child=(body,secret=childToken)=>request(app).post('/api/worker/'+id+'/heartbeat').set('Authorization','Bearer '+secret).send(body);
  await child(online,token).expect(401); // parent credential is not a slot credential
  await child({...online,account:{...account,mode:2},real_armed:true}).expect(200);
  assert.equal((await pool.query('SELECT * FROM bot_runs')).rowCount,2);
  const w=(await pool.query('SELECT * FROM workers WHERE id=$1',[id])).rows[0];assert.equal(w.online,false);assert.equal(w.real_armed,false);
  await child(online).expect(200);
  const response=(await child(online).expect(200)).body;
  assert.equal(response.run.strategy_version_id,'moses_2024_v1');assert.equal(response.run.mode,'signals');
  assert.equal((await pool.query("SELECT * FROM bot_runs WHERE actual_state<>'stopped'")).rowCount,3);
  const html=(await a.get('/workers').expect(200)).text;assert.match(html,/mt5-01__slot2/);assert.match(html,/moses_2024_v1/);
  assert.doesNotMatch(html,new RegExp(childToken));
  // stop managed run and verify it cannot be reassigned into demo/real execution
  await a.post('/runs/'+response.run.id+'/state').type('form').send({csrf,desired_state:'stopped',return_to:'workers'}).expect(302);
  await child({...online,run:{id:response.run.id,state:'stopped',drained:true}}).expect(200);
  const params={...base,worker_id:id,strategy_version_id:'sniper_v1',risk_money:10,max_lots:.01,max_spread:.5,max_slippage:.1};
  await a.post('/runs').type('form').send({...params,mode:'demo'}).expect(409);
  await a.post('/runs').type('form').send({...params,mode:'real'}).expect(409);
  await a.post('/workers/launch').type('form').send(launch).expect(302); // repurpose the same idle slot
  assert.equal((await pool.query('SELECT * FROM managed_signal_slots')).rowCount,1);
  await a.post('/workers/'+id+'/cancel').type('form').send({csrf}).expect(302);
  await child(online).expect(200);
  assert.equal((await pool.query("SELECT * FROM bot_runs WHERE actual_state<>'stopped'")).rowCount,2);
 }finally{await pool.end();}
});

test('managed assignment is blocked during maintenance and cannot use another host credential',async()=>{
 const {createHmac}=require('node:crypto');
 const {app,pool}=setup();
 try{
  await heartbeat(app,{...online,managed_slots_v1:true}).expect(200);
  const {a,csrf}=await login(app);
  const launch={csrf,parent:'mt5-01',strategy:'moses_2024_v1'};
  await pool.query('UPDATE system_maintenance SET active=TRUE WHERE id=1');
  await a.post('/workers/launch').type('form').send(launch).expect(409);
  await pool.query('UPDATE system_maintenance SET active=FALSE WHERE id=1');
  await a.post('/workers/launch').type('form').send(launch).expect(302);
  const id='mt5-01__slot2',secret=createHmac('sha256',token).update('soros-slot-v1:'+id).digest('hex');
  await pool.query('UPDATE system_maintenance SET active=TRUE WHERE id=1');
  await request(app).post('/api/worker/'+id+'/heartbeat').set('Authorization','Bearer '+secret).send(online).expect(200);
  assert.equal((await pool.query('SELECT * FROM bot_runs')).rowCount,0);
  const slot=(await pool.query('SELECT * FROM managed_signal_slots WHERE id=$1',[id])).rows[0];assert.equal(slot.assignment_state,'blocked');assert.equal(slot.pending_strategy,null);
  await pool.query('UPDATE system_maintenance SET active=FALSE WHERE id=1');
  await request(app).post('/api/worker/'+id+'/heartbeat').set('Authorization','Bearer '+secret).send(online).expect(200);
  assert.equal((await pool.query('SELECT * FROM bot_runs')).rowCount,0);
 }finally{await pool.end();}
});

test('service controls queue only fixed authenticated operations and block active or pending runs',async()=>{
 const {app,pool}=setup();
 const state=require('../manager/state');
 const {acquireMaintenance,releaseMaintenance}=require('../manager/manager');
 const previous=process.env.SOROS_MANAGER_DATA_DIR;
 const temp=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'soros-service-controls-'));
 process.env.SOROS_MANAGER_DATA_DIR=temp;
 try {
  state.write('status',{heartbeat:new Date().toISOString(),dashboard:'online'});
  await request(app).post('/system/update').type('form').send({action:'start-worker'}).expect(302);
  const {a,csrf}=await login(app);
  const post=(action,additional={})=>a.post('/system/update').type('form').send({csrf,action,worker:'mt5-01',...additional});
  const page=await a.get('/system').expect(200);
  assert.match(page.text,/Start registered worker/);assert.match(page.text,/Restart dashboard/);
  await post('start-worker',{csrf:'invalid'}).expect(403);
  await post('run-command').expect(400);
  await post('start-worker',{task:'arbitrary-task',target:'untrusted.exe'}).expect(302);
  const queued=state.read('request');assert.equal(queued.action,'start-worker');assert.equal(queued.target,null);assert.equal(queued.task,undefined);
  await post('restart-dashboard').expect(409);
  assert.equal(state.consume().id,queued.id);
  await post('restart-dashboard').expect(302);assert.equal(state.consume().action,'restart-dashboard');
  assert.equal((await pool.query('SELECT id FROM bot_runs')).rowCount,0);
  await acquireMaintenance(pool);await post('start-worker').expect(409);await releaseMaintenance(pool);
  await heartbeat(app,{...online,managed_slots_v1:true}).expect(200);
  await a.post('/runs').type('form').send({csrf,worker_id:'mt5-01',strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'signals'}).expect(302);
  await post('restart-dashboard').expect(409);await post('start-worker').expect(409);
  assert.equal(state.read('request'),null);
  await pool.query("UPDATE bot_runs SET actual_state='stopped',desired_state='stopped'");
  await pool.query("INSERT INTO managed_signal_slots(id,parent_id,slot_number,account_login,account_server,account_currency,symbol,pending_strategy) VALUES('mt5-01__slot2','mt5-01',2,'1234','Test-Demo','USD','XAUUSDm','moses_2024_v1')");
  await post('start-worker').expect(409);await assert.rejects(acquireMaintenance(pool),/Cancel pending/);
  assert.equal(state.read('request'),null);
  assert.throws(()=>state.request('anything-else'),/Unsupported/);
 }finally{
  if(previous===undefined)delete process.env.SOROS_MANAGER_DATA_DIR;else process.env.SOROS_MANAGER_DATA_DIR=previous;
  fs.rmSync(temp,{recursive:true,force:true});await pool.end();
 }
});

test('strategy-centric catalogue shows four installed strategies without workers and diagnostic remains demo-only',async()=>{
 const {app,pool}=setup();
 try{
  const {a,csrf}=await login(app);
  const page=await a.get('/').expect(200);
  const region=page.text.split('id="strategy-status"')[1].split('</section>')[0];
  for(const name of ['Sniper V1','Lowkey Pyramid V1','Moses 2024 V1','Execution Test'])assert.match(region,new RegExp(name));
  assert.equal((region.match(/Not assigned/g)||[]).length,4);
  await heartbeat(app,{...online,supported_strategies:['sniper_v1','lowkey_v1','moses_2024_v1','execution_probe_v1']}).expect(200);
  const configure=await a.get('/?worker=mt5-01&strategy=execution_probe_v1').expect(200);
  assert.match(configure.text,/value="execution_probe_v1"\s+selected/);
  assert.match(configure.text,/Track signals — no orders/);
  const body={csrf,worker_id:'mt5-01',strategy_version_id:'execution_probe_v1',symbol:'XAUUSDm',mode:'demo',risk_money:3,max_lots:.01,max_spread:.5,max_slippage:.2};
  await a.post('/runs').type('form').send({...body,max_lots:.02}).expect(409);
  await a.post('/runs').type('form').send({...body,risk_money:6}).expect(409);
  await heartbeat(app,{...online,account:{...account,mode:2},real_armed:true,supported_strategies:['execution_probe_v1']}).expect(200);
  await a.post('/runs').type('form').send({...body,mode:'real',confirm_real:'LIVE 1234 Test-Demo'}).expect(409);
  await a.post('/runs').type('form').send({...body,mode:'signals'}).expect(409);
  await heartbeat(app,{...online,supported_strategies:['sniper_v1','lowkey_v1','moses_2024_v1','execution_probe_v1']}).expect(200);
  await a.post('/runs').type('form').send(body).expect(302);
  const run=(await heartbeat(app,online).expect(200)).body.run;
  assert.equal(run.strategy_version_id,'execution_probe_v1');assert.equal(run.mode,'demo');
  const event={id:'f'.repeat(64),run_id:run.id,payload:{utc:new Date().toISOString(),event:'PROBE_SIGNAL',side:'BUY',synthetic:true}};
  await heartbeat(app,{...online,run:{id:run.id,state:'running'},events:[event]}).expect(200);
  assert.match((await a.get('/logs').expect(200)).text,/PROBE_SIGNAL/);
  const html=(await a.get('/').expect(200)).text;
  assert.match(html,/Demo execution/);assert.match(html,/Execution Test/);
 }finally{await pool.end();}
});

test('clean startup requests drains and preserves runs, blocks execution until confirmed stopped',async()=>{
 const {app,pool}=setup();
 const {prepareRestart,checkNoExecution}=require('../scripts/start-stack');
 try {
  await heartbeat(app,{...online,supported_strategies:['sniper_v1','execution_probe_v1']}).expect(200);
  const {a,csrf}=await login(app);
  const body={csrf,worker_id:'mt5-01',strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'demo',risk_money:3,max_lots:.01,max_spread:.5,max_slippage:.2};
  await a.post('/runs').type('form').send(body).expect(302);
  const before=(await pool.query('SELECT * FROM bot_runs')).rows[0];
  assert.equal(await prepareRestart(pool),1);
  const after=(await pool.query('SELECT * FROM bot_runs')).rows[0];
  assert.equal(after.id,before.id);assert.equal(after.desired_state,'stopped');assert.equal(after.actual_state,before.actual_state);
  await assert.rejects(checkNoExecution(pool),/have not drained/);
  await assert.rejects(prepareRestart(pool),/maintenance/);
  await a.post('/runs').type('form').send(body).expect(409);
  await pool.query("UPDATE bot_runs SET actual_state='stopped'");
  await checkNoExecution(pool);
  assert.equal((await pool.query('SELECT id FROM bot_runs')).rowCount,1);
  await pool.query('UPDATE system_maintenance SET active=FALSE WHERE id=1');
  await heartbeat(app,online).expect(200); // legacy worker, no installed-strategy report
  await a.post('/runs').type('form').send({...body,strategy_version_id:'execution_probe_v1'}).expect(409);
  assert.equal((await pool.query('SELECT id FROM bot_runs')).rowCount,1);
 }finally{await pool.end();}
});
