require('dotenv').config();
const fs = require('node:fs');
const path = require('node:path');
const {Pool}=require('pg');
(async()=>{
  if(!process.env.DATABASE_URL)throw new Error('DATABASE_URL is required');
  const pool=new Pool({connectionString:process.env.DATABASE_URL});
  const c=await pool.connect();
  try{
    await c.query('BEGIN');
    await c.query(fs.readFileSync(path.join(__dirname,'schema.sql'),'utf8'));
    await c.query('COMMIT');
    console.log('SOROS schema ready');
  }catch(e){await c.query('ROLLBACK');throw e;}
  finally{c.release();await pool.end();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
