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

test('strategy catalogue is private and Lowkey is demo-only',async()=>{
 const {app,pool}=setup();
 try{
  await request(app).get('/strategies').expect(302);
  await heartbeat(app,online).expect(200);
  const {a,csrf}=await login(app);
  const catalog=await a.get('/strategies').expect(200);
  assert.match(catalog.text,/Lowkey Pyramid V1/);
  assert.match(catalog.text,/Demo candidate/);
  assert.match(catalog.text,/broker validation pending/);
  const overview=await a.get('/').expect(200);
  assert.match(overview.text,/value="lowkey_v1"[^>]*>Lowkey Pyramid V1 · Demo candidate/);
  await a.post('/runs').type('form').send({csrf,worker_id:'mt5-01',strategy_version_id:'lowkey_v1',symbol:'XAUUSDm',mode:'real'}).expect(409);
  assert.equal((await pool.query('SELECT * FROM bot_runs')).rowCount,0);
  await a.post('/runs').type('form').send({csrf,worker_id:'mt5-01',strategy_version_id:'lowkey_v1',symbol:'XAUUSDm',mode:'demo',risk_money:'20',max_lots:'.03',max_spread:'.5',max_slippage:'.2'}).expect(302);
  assert.equal((await heartbeat(app,online).expect(200)).body.run.strategy_version_id,'lowkey_v1');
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
  await a.post('/runs').type('form').send({...second,mode:'demo'}).expect(400);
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


test('one machine token derives read-only slots; timezone preference persists',async()=>{
 const {slotToken,formatTime}=require('../dashboard/app');
 const {app,pool}=setup();
 try{
  const slot='mt5-01__slot2',derived=slotToken(token,slot);
  assert.notEqual(derived,token);
  const beat=request(app).post('/api/worker/'+slot+'/heartbeat');
  await beat.set('Authorization','Bearer '+token).send(online).expect(401);
  await request(app).post('/api/worker/'+slot+'/heartbeat').set('Authorization','Bearer '+derived).send(online).expect(200);
  const {a,csrf}=await login(app);
  const page=await a.get('/').expect(200);
  assert.match(page.text,/mt5-01__slot2/);
  const form={csrf,worker_id:slot,strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'demo',risk_money:'10',max_lots:'.01',max_spread:'.5',max_slippage:'.1'};
  await a.post('/runs').type('form').send(form).expect(409);
  await a.post('/runs').type('form').send({...form,mode:'signals'}).expect(302);
  const response=await request(app).post('/api/worker/'+slot+'/heartbeat').set('Authorization','Bearer '+derived).send(online).expect(200);
  assert.equal(response.body.run.mode,'signals');
  assert.match(formatTime('2026-12-26T10:00:00Z','Africa/Dar_es_Salaam'),/13:00:00/);
  assert.match(formatTime('2026-12-26T10:00:00Z','Europe/Berlin'),/11:00:00/);
  assert.match(formatTime('2026-07-01T10:00:00Z','Europe/Berlin'),/12:00:00/);
  await a.post('/settings/timezone').type('form').send({csrf,zone:'bad'}).expect(400);
  await a.post('/settings/timezone').type('form').send({csrf,zone:'UTC'}).expect(302);
  assert.match((await a.get('/').expect(200)).text,/value="UTC" selected/);
 }finally{await pool.end();}
});

test('historical screen requires admin and rejects invalid data and strategies',async()=>{
 const {app,pool}=setup();
 try{
  await request(app).get('/research').expect(302);
  const {a,csrf}=await login(app);
  const page=await a.get('/research').expect(200);
  assert.match(page.text,/Offline · no orders/);
  await a.post('/research').type('form').send({csrf:'bad',strategy:'lowkey_v1'}).expect(403);
  await a.post('/research').type('form').send({csrf,strategy:'sniper_v1'}).expect(400);
  await a.post('/research').type('form').send({csrf,strategy:'lowkey_v1',dataset:'../unsafe.zip',start:'2024-01-01',end:'2024-12-31'}).expect(400);
  const {date}=require('../dashboard/research');
  assert.throws(()=>date('2026-02-30'),/valid UTC date/);
 }finally{await pool.end();}
});

test('derived demo slots need separate accounts and cannot arm real mode',async()=>{
 const {slotToken}=require('../dashboard/app'),{app,pool}=setup();
 const id='mt5-01__demo2',derived=slotToken(token,id);
 const beat=body=>request(app).post('/api/worker/'+id+'/heartbeat').set('Authorization','Bearer '+derived).send(body);
 try{
  await heartbeat(app,online).expect(200);
  await beat(online).expect(200);
  const {a,csrf}=await login(app);
  const params={csrf,worker_id:'mt5-01',strategy_version_id:'sniper_v1',symbol:'XAUUSDm',mode:'demo',risk_money:'10',max_lots:'.01',max_spread:'.5',max_slippage:'.1'};
  await a.post('/runs').type('form').send(params).expect(302);
  const low={...params,worker_id:id,strategy_version_id:'lowkey_v1'};
  await a.post('/runs').type('form').send(low).expect(409);
  await beat({...online,account:{...account,login:'9876'}}).expect(200);
  await a.post('/runs').type('form').send(low).expect(302);
  await a.post('/runs').type('form').send({...low,mode:'real'}).expect(409);
  assert.equal((await beat({...online,account:{...account,login:'9876'}}).expect(200)).body.run.strategy_version_id,'lowkey_v1');
 }finally{await pool.end();}
});
