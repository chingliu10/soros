let edited=false;
function wire(){
 const mode=document.querySelector('#mode'),form=document.querySelector('#start-form');
 function changeMode(){
  if(!mode)return;
  const trade=mode.value!=='signals';
  const risk=document.querySelector('#risk-fields'),real=document.querySelector('#real-fields');
  risk.classList.toggle('hidden',!trade);real.classList.toggle('hidden',mode.value!=='real');
  for(const el of risk.querySelectorAll('input')){el.required=trade;el.disabled=!trade;}
  for(const el of real.querySelectorAll('input')){el.required=mode.value==='real';el.disabled=mode.value!=='real';}
 }
 if(mode&&!mode.dataset.wired){mode.dataset.wired='1';mode.addEventListener('change',changeMode);changeMode();}
 if(form&&!form.dataset.wired){
  form.dataset.wired='1';const selected=form.querySelector('[name="symbol"]');
  const workerSymbol=document.querySelector('.status-banner p')?.textContent.trim().split('·').pop()?.trim();
  if([...selected.options].some(o=>o.value===workerSymbol))selected.value=workerSymbol;
  form.addEventListener('input',()=>{edited=true;});
 }
 for(const f of document.querySelectorAll('form[data-confirm]'))if(!f.dataset.wired){
  f.dataset.wired='1';f.addEventListener('submit',e=>{if(!confirm(f.dataset.confirm))e.preventDefault();});
 }
}
wire();
let polling=false;
async function poll(){
 if(polling||document.hidden||!document.querySelector('.shell'))return;
 polling=true;
 try{
  const response=await fetch(location.pathname,{cache:'no-store',credentials:'same-origin'});
  if(response.redirected||!response.ok)return;
  const doc=new DOMParser().parseFromString(await response.text(),'text/html');
  const ids=['refresh-time','worker-status','metrics','recent-activity','run-history','performance','trade-history','decision-history','execution-history'];
  for(const id of ids){
   const current=document.getElementById(id),next=doc.getElementById(id);
   // Keep an inspected log entry open rather than interrupt the user's reading.
   if(current&&next&&!current.querySelector('details[open]'))current.replaceWith(next);
  }
  const current=document.getElementById('bot-control'),next=doc.getElementById('bot-control');
  if(current&&next&&current.dataset.stateKey!==next.dataset.stateKey&&!current.contains(document.activeElement)&&!edited){
    current.replaceWith(next);wire();
  }
 }catch(e){/* Keep last known state and timestamp; worker lease is independent of the browser. */}
 finally{polling=false;}
}
if(document.querySelector('.shell'))setInterval(poll,5000);
