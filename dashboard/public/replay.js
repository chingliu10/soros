'use strict';
(()=>{
 const root=document.getElementById('replay-lab');if(!root)return;
 const $=id=>document.getElementById(id),form=$('replay-form'),source=$('replay-source'),start=$('replay-start'),cancel=$('replay-cancel');
 let jobId=root.dataset.job||null,loadedId=null,result=null,index=0,timer=null,starting=false,polling=false,busy=false;
 const csrf=root.dataset.csrf,fmt=t=>new Date(t*1000).toISOString().replace('T',' ').slice(0,19)+' UTC';
 const money=n=>Number(n).toFixed(2);
 const add=(parent,tag,content,className)=>{const el=document.createElement(tag);if(content!==undefined)el.textContent=String(content);if(className)el.className=className;parent.append(el);return el;};
 const controlSource=()=>{$('replay-upload-field').classList.toggle('hidden',source.value!=='zip');$('replay-archive').required=source.value==='zip';};
 source.addEventListener('change',controlSource);controlSource();
 async function request(url,options={}){const r=await fetch(url,{credentials:'same-origin',cache:'no-store',...options});if(r.redirected)throw new Error('Session expired; sign in again.');let data;try{data=await r.json();}catch{throw new Error('Server returned an unreadable response.');}if(!r.ok)throw new Error(data.error||'Request failed.');return data;}
 function stop(){if(timer)clearInterval(timer);timer=null;$('replay-play').textContent='Play';}
 function failure(e){$('replay-form-status').textContent=e.message;}
 form.addEventListener('submit',async e=>{
  e.preventDefault();if(starting||busy)return;
  const data=Object.fromEntries(new FormData(form));data.worker=root.dataset.worker;starting=true;start.disabled=true;$('replay-form-status').textContent='Preparing replay…';
  try{
   let response;
   if(data.source==='zip'){
    const archive=$('replay-archive').files[0];if(!archive||archive.size>48*1024*1024)throw Error('Select a ZIP smaller than 48 MB.');
    const params=new URLSearchParams(data);
    response=await request('/api/replay/upload?'+params,{method:'POST',headers:{'Content-Type':'application/zip','X-CSRF-Token':csrf},body:archive});
   }else response=await request('/api/replay/start',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(data)});
   stop();result=null;loadedId=null;jobId=response.id;
   const url=new URL(location.href);url.searchParams.set('job',jobId);history.replaceState(null,'',url);
   $('replay-results').classList.add('hidden');$('replay-form-status').textContent='';showStatus(response);
  }catch(e){failure(e);}finally{starting=false;start.disabled=busy;}
 });
 cancel.addEventListener('click',async()=>{if(!jobId)return;try{showStatus(await request('/api/replay/'+jobId+'/cancel',{method:'POST',headers:{'X-CSRF-Token':csrf}}));}catch(e){failure(e);}});
 function showStatus(j){
  busy=['queued','running','cancelling'].includes(j.status);start.disabled=starting||busy;
  $('replay-state').textContent=j.status;$('replay-state').className='badge '+(j.status==='completed'?'green':j.status==='failed'?'red':'amber');
  $('replay-detail').textContent=[j.progress?.detail,j.detail].filter(Boolean).join(' · ');
  $('replay-phase').textContent=(j.progress?.phase||'')+(j.maintenance?' · Maintenance gate active':'');
  cancel.classList.toggle('hidden',j.status!=='running'||j.detached);
 }
 async function poll(){
  if(!jobId||polling||starting)return;polling=true;
  try{
   const j=await request('/api/replay/'+jobId);showStatus(j);
   if(j.status==='completed'&&loadedId!==jobId){
    result=await request('/api/replay/'+jobId+'/result');
    loadedId=jobId;index=0;initResults();
   }
  }catch(e){failure(e);}finally{polling=false;}
 }
 function metric(parent,name,value){const b=add(parent,'div',undefined,'inspection-stat');add(b,'span',name);add(b,'strong',value);}
 function initResults(){
  stop();$('replay-results').classList.remove('hidden');
  $('replay-seek').max=String(result.timeline.length);$('replay-seek').value='0';
  const final=$('replay-final');final.replaceChildren();
  const s=result.summary;
  add(final,'h3',s.strategy+' · '+s.symbol+' · '+s.start+' to '+s.end_exclusive+' (exclusive)');
  add(final,'p','Data source: '+s.source+' · Actual broker orders sent: '+s.orders_sent,'small');
  const totals=add(final,'div',undefined,'inspection-grid');for(const [k,v] of Object.entries(s.stage_counts))metric(totals,k,v);
  metric(totals,'Distinct setup IDs',s.distinct_setup_ids);
  if(s.paper){
   add(final,'h3','Experimental paper result');
   const paper=add(final,'div',undefined,'inspection-grid');
   for(const [k,v] of [['Starting virtual USD',money(s.paper.starting_balance)],['Ending virtual USD',money(s.paper.ending_balance)],['Net virtual USD',money(s.paper.net)],['Completed virtual trades',s.paper.trades],['Wins',s.paper.wins],['Losses',s.paper.losses],['Bar-close sampled drawdown USD',money(s.paper.max_drawdown_usd_bar_close)]])metric(paper,k,v);
   add(final,'p','Skipped entries: '+JSON.stringify(s.paper.skipped),'small');
   add(final,'p','Parameters: '+JSON.stringify(s.parameters),'small');
  }
  add(final,'h3','Historical data coverage');
  add(final,'p','Timestamp gaps include normal market closures and possibly missing quotes. Results do not establish complete broker history. Check the per-timeframe counts and monthly coverage before interpreting.','small');
  for(const [tf,c] of Object.entries(s.coverage)){
   add(final,'p',tf+': '+c.bars.toLocaleString()+' bars; '+c.warmup_bars+' warm-up; '+c.first+' to '+c.last_close+'; '+c.gaps+' timestamp gaps; largest '+Math.round(c.largest_gap_seconds/3600*10)/10+'h.');
   if(c.missing_weekdays)add(final,'p',c.missing_weekdays+' weekdays without bars (includes holidays). Examples: '+c.missing_weekday_examples.join(', '),'small');
   add(final,'p',Object.entries(c.months).map(([m,n])=>m+': '+n.toLocaleString()).join(' · '),'small');
  }
  render();
 }
 function draw(at){
  const canvas=$('replay-chart'),ctx=canvas.getContext('2d');const width=canvas.clientWidth,height=canvas.clientHeight;if(width<100)return;
  const dpr=Math.min(window.devicePixelRatio||1,2);canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);ctx.scale(dpr,dpr);
  // Binary-search closed bars. No candle whose close is after replay clock is visible.
  let lo=0,hi=result.candles.length;while(lo<hi){const mid=(lo+hi)>>1;if(result.candles[mid][0]<=at)lo=mid+1;else hi=mid;}
  const bars=result.candles.slice(Math.max(0,lo-72),lo);ctx.clearRect(0,0,width,height);
  ctx.font='12px system-ui';ctx.fillStyle='#94a7b9';
  if(!bars.length){ctx.fillText('No M15 candle has closed at this replay clock.',12,22);return;}
  let bottom=Math.min(...bars.map(b=>b[3])),top=Math.max(...bars.map(b=>b[2]));
  if(top===bottom){top+=.1;bottom-=.1;}const pad=(top-bottom)*.1;top+=pad;bottom-=pad;
  const left=64,right=12,h=height-40,w=width-left-right,dx=w/bars.length,y=p=>12+(top-p)/(top-bottom)*h;
  for(let k=0;k<5;k++){const v=bottom+(top-bottom)*k/4,yy=y(v);ctx.strokeStyle='#27384a';ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(width-right,yy);ctx.stroke();ctx.fillStyle='#94a7b9';ctx.fillText(v.toFixed(2),4,yy+4);}
  bars.forEach((b,i)=>{const [,o,high,low,c]=b,x=left+(i+.5)*dx,col=c>=o?'#61c9a8':'#e67c83';ctx.strokeStyle=col;ctx.fillStyle=col;ctx.beginPath();ctx.moveTo(x,y(high));ctx.lineTo(x,y(low));ctx.stroke();ctx.fillRect(x-dx*.32,Math.min(y(o),y(c)),Math.max(1,dx*.64),Math.max(1,Math.abs(y(o)-y(c))));});
  ctx.fillStyle='#94a7b9';ctx.fillText(fmt(bars[0][0]).slice(0,16),left,height-5);ctx.textAlign='right';ctx.fillText(fmt(bars.at(-1)[0]).slice(0,16),width-right,height-5);ctx.textAlign='left';
 }
 // Prefix counters computed once, so playback remains fast for a long history.
 let cachedResult=null,prefix=[];
 function buildPrefix(){
  cachedResult=result;prefix=[{candidate:0,watch:0,confirmed:0,entries:0,exits:0,balance:result.summary.paper?.starting_balance}];
  for(const e of result.timeline){const p={...prefix.at(-1)};if(e.kind==='OPPORTUNITY'){if(e.stage==='CANDIDATE')p.candidate++;if(e.stage==='RETEST_WATCH')p.watch++;if(e.stage==='CONFIRMED')p.confirmed++;}else if(e.kind==='PAPER_ENTRY')p.entries++;else if(e.kind==='PAPER_EXIT'){p.exits++;p.balance=e.balance;}prefix.push(p);}
 }
 function render(){
  if(!result)return;if(cachedResult!==result)buildPrefix();
  const t=result.timeline,at=index?t[index-1].ts:Date.parse(result.summary.start+'T00:00:00Z')/1000;
  $('replay-clock').textContent=fmt(at);$('replay-seek').value=String(index);
  const p=prefix[index],metrics=$('replay-metrics');metrics.replaceChildren();
  metric(metrics,'Candidate events',p.candidate);metric(metrics,'Confirmed opportunities',p.confirmed);
  if(result.summary.paper){metric(metrics,'Paper exits / entries',p.exits+' / '+p.entries);metric(metrics,'Virtual balance USD',money(p.balance));}
  else{metric(metrics,'Retest watch events',p.watch);metric(metrics,'Broker orders',0);}
  const e=index?t[index-1]:null;
  $('replay-event').textContent=e?[e.kind,e.stage,e.side,e.classification,e.parent_tf,e.structure_tf,e.reason,e.pnl===undefined?'':'Virtual P/L: '+money(e.pnl),e.setup_id].filter(Boolean).join(' · '):'At start of historical window. Press Play or Step event.';
  const tbody=$('replay-events');tbody.replaceChildren();
  for(const row of t.slice(Math.max(0,index-14),index).reverse()){
   const tr=add(tbody,'tr');for(const v of [fmt(row.ts),row.kind+(row.stage?' · '+row.stage:''),row.side||'—',Number.isFinite(row.price)?money(row.price):'—',[row.reason,row.classification,row.has_sweep===true?'sweep observed':row.has_sweep===false?'sweep not observed':null,row.setup_id].filter(Boolean).join(' · ')])add(tr,'td',v);
  }
  draw(at);
  $('replay-step').disabled=index>=t.length;$('replay-play').disabled=!t.length;
  if(index>=t.length)stop();
 }
 function step(){if(result){index=Math.min(index+1,result.timeline.length);render();}}
 $('replay-play').addEventListener('click',()=>{if(timer){stop();return;}if(!result||!result.timeline.length)return;if(index>=result.timeline.length)index=0;$('replay-play').textContent='Pause';timer=setInterval(step,Number($('replay-speed').value));});
 $('replay-step').addEventListener('click',()=>{stop();step();});$('replay-reset').addEventListener('click',()=>{stop();index=0;render();});
 $('replay-seek').addEventListener('input',()=>{stop();index=Number($('replay-seek').value);render();});$('replay-speed').addEventListener('change',()=>{if(timer){clearInterval(timer);timer=setInterval(step,Number($('replay-speed').value));}});
 window.addEventListener('resize',()=>{if(result)render();});poll();setInterval(poll,2500);
})();
