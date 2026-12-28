const fs=require('node:fs');
const path=require('node:path');
const {randomUUID}=require('node:crypto');
const root=path.resolve(__dirname,'..');
const dir=()=>process.env.SOROS_MANAGER_DATA_DIR||path.join(root,'manager-data');
const file=name=>path.join(dir(),name+'.json');
function read(name){try{return JSON.parse(fs.readFileSync(file(name),'utf8'));}catch(e){if(e.code==='ENOENT')return null;throw e;}}
function write(name,value){
 fs.mkdirSync(dir(),{recursive:true});
 const tmp=file(name)+'.'+randomUUID()+'.tmp';
 try{fs.writeFileSync(tmp,JSON.stringify(value),{mode:0o600});fs.renameSync(tmp,file(name));}
 finally{try{fs.unlinkSync(tmp);}catch(e){if(e.code!=='ENOENT')throw e;}}
}
function request(action,target=null){
 if(!['check','apply','restart-dashboard','start-worker'].includes(action))throw new Error('Unsupported action');
 fs.mkdirSync(dir(),{recursive:true});
 const info={id:randomUUID(),action,target,requestedAt:new Date().toISOString()};
 const fd=fs.openSync(file('request'),'wx',0o600);
 try{fs.writeFileSync(fd,JSON.stringify(info));}finally{fs.closeSync(fd);}
 return info;
}
function consume(){const req=read('request');if(req)fs.unlinkSync(file('request'));return req;}
function fresh(state){return !!state&&Date.now()-Date.parse(state.heartbeat)<20000&&Date.now()>=Date.parse(state.heartbeat)-5000;}
module.exports={root,dir,read,write,request,consume,fresh};
