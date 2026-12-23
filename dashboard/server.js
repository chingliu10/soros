require('dotenv').config();
const {Pool}=require('pg');
const {createApp}=require('./app');
const required=['DATABASE_URL','ADMIN_USER','ADMIN_PASSWORD','WORKER_ID','WORKER_TOKEN'];
for(const k of required)if(!process.env[k]||process.env[k].includes('REPLACE_'))throw new Error(k+' must be configured in .env');
if(process.env.ADMIN_PASSWORD.length<16||process.env.WORKER_TOKEN.length<32)throw new Error('Set a strong admin password (16+) and worker token (32+).');
let extraWorkers={};
if(process.env.WORKER_TOKENS_JSON){
 try{extraWorkers=JSON.parse(process.env.WORKER_TOKENS_JSON);}catch(e){throw new Error('WORKER_TOKENS_JSON must be valid JSON');}
}
if(!extraWorkers||typeof extraWorkers!=='object'||Array.isArray(extraWorkers))throw new Error('WORKER_TOKENS_JSON must be an object of worker IDs and tokens');
const pool=new Pool({connectionString:process.env.DATABASE_URL,max:10,connectionTimeoutMillis:5000});
pool.on('error',e=>console.error('Database connection error',e.code||e.message));
const app=createApp({pool,adminUser:process.env.ADMIN_USER,adminPassword:process.env.ADMIN_PASSWORD,workerId:process.env.WORKER_ID,workerToken:process.env.WORKER_TOKEN,extraWorkers,secureCookie:process.env.SECURE_COOKIE==='1'});
const port=Number(process.env.PORT||4080),host=process.env.HOST||'127.0.0.1';
const server=app.listen(port,host,()=>console.log('SOROS listening on '+host+':'+port));
for(const sig of ['SIGINT','SIGTERM'])process.on(sig,()=>server.close(()=>pool.end().then(()=>process.exit(0))));
