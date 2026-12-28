let edited=false;
function wire(){
 const mode=document.querySelector('#mode'),form=document.querySelector('#start-form'),strategy=document.querySelector('#strategy-select');
 function changeMode(){
  if(!mode)return;
  const lowkey=strategy&&strategy.value==='lowkey_v1';
  const moses=strategy&&strategy.value==='moses_2024_v1';
  const probe=strategy&&strategy.value==='execution_probe_v1';
  if(probe&&mode.value==='real')mode.value='signals';
  if(lowkey||moses)mode.value='signals';
  for(const opt of mode.options){
   if(opt.dataset.originalDisabled===undefined)opt.dataset.originalDisabled=String(opt.disabled);
   opt.disabled=opt.dataset.originalDisabled==='true'||((lowkey||moses)&&opt.value!=='signals')||(probe&&opt.value==='real');
  }
  const trade=mode.value!=='signals';
  const risk=document.querySelector('#risk-fields'),real=document.querySelector('#real-fields');
  risk.classList.toggle('hidden',!trade);real.classList.toggle('hidden',mode.value!=='real');
  for(const el of risk.querySelectorAll('input')){el.required=trade;el.disabled=!trade;}
  for(const el of real.querySelectorAll('input')){el.required=mode.value==='real';el.disabled=mode.value!=='real';}
  const note=document.querySelector('#mode-note');
  const noDemo=[...mode.options].find(o=>o.value==='demo')?.disabled;
  if(note){note.classList.toggle('hidden',!lowkey&&!moses&&!probe);note.textContent=probe?'Synthetic demo-only test: three attempts, one per minute; 0.01 lots max; 5 account-currency units maximum estimated risk.'+(noDemo?' Demo execution is unavailable: use a registered demo worker with Algo Trading enabled.':''):'Execution is not integrated for this strategy yet; track signals only.';}
  if(probe&&trade){
   for(const [name,value,max] of [['risk_money','3','5'],['max_lots','0.01','0.01'],['max_spread','0.5','100'],['max_slippage','0.2','100']]){
    const field=risk.querySelector('[name="'+name+'"]');if(!field.value){field.value=value;field.dataset.probeDefault=value;}field.max=max;
   }
  }else{
   for(const field of risk.querySelectorAll('input')){field.removeAttribute('max');if(!probe&&field.dataset.probeDefault){if(field.value===field.dataset.probeDefault)field.value='';delete field.dataset.probeDefault;}}
  }
 }
 if(mode&&!mode.dataset.wired){mode.dataset.wired='1';mode.addEventListener('change',changeMode);if(strategy)strategy.addEventListener('change',changeMode);changeMode();}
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
  const response=await fetch(location.pathname+location.search,{cache:'no-store',credentials:'same-origin'});
  if(response.redirected||!response.ok)return;
  const doc=new DOMParser().parseFromString(await response.text(),'text/html');
  const ids=['strategy-status','managed-workers','inspector-state','system-status','worker-list','position-metrics','live-positions','analytics-metrics','equity-history','strategy-performance','refresh-time','worker-status','metrics','recent-activity','moses-opportunities','run-history','performance','trade-history','decision-history','execution-history'];
  for(const id of ids){
   const current=document.getElementById(id),next=doc.getElementById(id);
   // Keep an inspected log entry open rather than interrupt the user's reading.
   if(current&&next&&(id==='system-status'||!current.querySelector('details[open]'))){
    if(id==='system-status'&&current.querySelector('details[open]'))next.querySelector('details')?.setAttribute('open','');
    if(id!=='system-status'||!current.contains(document.activeElement))current.replaceWith(next);
   }
  }
  const current=document.getElementById('bot-control'),next=doc.getElementById('bot-control');
  if(current&&next&&current.dataset.stateKey!==next.dataset.stateKey&&!current.contains(document.activeElement)&&!edited){
    current.replaceWith(next);wire();
  }
  wire();
  drawEquity();
 }catch(e){/* Keep last known state and timestamp; worker lease is independent of the browser. */}
 finally{polling=false;}
}
if(document.querySelector('.shell'))setInterval(poll,5000);

// Render only real observations supplied by the authenticated account history.
// Break lines across gaps; one observation is a dot, not a fabricated trend.
function drawEquity(){
 const canvas=document.getElementById('equity-chart');
 if(!canvas)return;
 let data;
 try{data=JSON.parse(canvas.dataset.points);}catch(e){return;}
 if(!Array.isArray(data)||!data.length)return;
 const width=canvas.clientWidth,height=canvas.clientHeight;
 if(width<120||height<80)return;
 const dpr=Math.min(window.devicePixelRatio||1,2);
 canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
 const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
 const left=68,right=16,top=18,bottom=26,w=width-left-right,h=height-top-bottom;
 const values=data.flatMap(p=>[p.balance,p.equity]);
 const low=Math.min(...values),high=Math.max(...values),padding=Math.max((high-low)*.1,Math.abs(high)*.001,.01);
 const min=low-padding,max=high+padding;
 const first=data[0].time,last=data[data.length-1].time;
 const x=t=>first===last?left+w/2:left+(t-first)/(last-first)*w;
 const y=v=>top+(max-v)/(max-min)*h;
 ctx.font='11px system-ui';ctx.fillStyle='#94a7b9';ctx.textAlign='right';
 for(let i=0;i<=4;i++){
  const v=min+(max-min)*i/4,yy=y(v);ctx.strokeStyle='#263649';ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(width-right,yy);ctx.stroke();ctx.fillText(v.toFixed(2),left-7,yy+4);
 }
 ctx.textAlign='center';
 const utc=t=>new Date(t).toISOString().slice(11,16)+'Z';
 ctx.fillText(utc(first),x(first),height-8);
 if(first!==last)ctx.fillText(utc(last),x(last),height-8);
 for(const [field,color] of [['balance','#74b7d0'],['equity','#e7b75b']]){
  ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=2;ctx.beginPath();
  data.forEach((p,i)=>{if(!i||p.time-data[i-1].time>300000)ctx.moveTo(x(p.time),y(p[field]));else ctx.lineTo(x(p.time),y(p[field]));});ctx.stroke();
  if(data.length===1||data.length<12)data.forEach(p=>{ctx.beginPath();ctx.arc(x(p.time),y(p[field]),2.5,0,Math.PI*2);ctx.fill();});
 }
}
drawEquity();
window.addEventListener('resize',drawEquity);
