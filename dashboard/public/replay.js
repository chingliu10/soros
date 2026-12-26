(() => {
 const player=document.querySelector('.replay-player');
 if(!player)return;
 const get=id=>document.getElementById(id);
 const toggle=get('playback-toggle'),step=get('playback-step'),speed=get('playback-speed'),jump=get('playback-jump');
 const canvas=get('replay-candles'),clock=get('replay-clock'),detail=get('playback-detail');
 const url='/api/research/'+encodeURIComponent(player.dataset.run)+'/tape';
 const fmt=new Intl.DateTimeFormat('en-GB',{timeZone:player.dataset.zone||'UTC',dateStyle:'short',timeStyle:'medium'});
 let meta,chunk=0,rows=[],i=0,history=[],playing=false,busy=false,timer=null,lastTime=0;
 function stop(){playing=false;clearTimeout(timer);toggle.textContent='Play';}
 function error(e){stop();clock.textContent='Tape unavailable';detail.textContent=e.message;toggle.disabled=true;step.disabled=true;}
 async function load(k){
  const res=await fetch(url+'?chunk='+k,{credentials:'same-origin'});
  if(!res.ok)throw new Error('Minute prices could not be loaded.');
  rows=await res.json();chunk=k;i=0;jump.value=String(k);
 }
 function draw(){
  const bars=history.slice(-65);
  if(!bars.length)return;
  const w=canvas.clientWidth,h=canvas.clientHeight||250,dpr=Math.min(devicePixelRatio||1,2);
  canvas.width=w*dpr;canvas.height=h*dpr;
  const c=canvas.getContext('2d');c.scale(dpr,dpr);
  const left=58,top=14,plotW=w-left-10,plotH=h-top-22;
  const lo=Math.min(...bars.map(x=>x[3])),hi=Math.max(...bars.map(x=>x[2]));
  const pad=Math.max((hi-lo)*.08,.01),min=lo-pad,max=hi+pad;
  const y=p=>top+(max-p)/(max-min)*plotH;
  c.font='11px system-ui';c.fillStyle='#94a7b9';c.textAlign='right';
  for(let j=0;j<5;j++){let p=min+(max-min)*j/4,yy=y(p);c.strokeStyle='#263649';c.beginPath();c.moveTo(left,yy);c.lineTo(w-10,yy);c.stroke();c.fillText(p.toFixed(2),left-5,yy+3);}
  const dx=plotW/Math.max(30,bars.length);
  bars.forEach((r,j)=>{
   const x=left+(j+.5)*dx,up=r[4]>=r[1];c.strokeStyle=c.fillStyle=up?'#56c99b':'#ef7d7d';
   c.beginPath();c.moveTo(x,y(r[2]));c.lineTo(x,y(r[3]));c.stroke();
   c.fillRect(x-dx*.3,Math.min(y(r[1]),y(r[4])),dx*.6,Math.max(1,Math.abs(y(r[1])-y(r[4]))));
  });
  c.textAlign='left';c.fillStyle='#94a7b9';c.fillText('Completed M1 bars only',left,h-5);
 }
 function render(){
  const last=history[history.length-1];if(!last)return;
  lastTime=last[0];
  const seen=meta.events.filter(e=>e.t<=lastTime);
  const net=seen.reduce((s,e)=>s+(Number(e.net)||0),0),event=seen[seen.length-1];
  get('playback-time').textContent=fmt.format(new Date(lastTime*1000));
  get('playback-r').textContent=net.toFixed(3)+'R';
  get('playback-event').textContent=event?event.type+' '+event.side:'—';
  clock.textContent=playing?'Playing':'Paused';
  detail.textContent=event?fmt.format(new Date(event.t*1000))+' · '+(event.reason||event.type)+(event.price!=null?' @ '+event.price:''):'No campaign event yet';
  draw();
 }
 async function advance(n){
  if(busy)return;busy=true;
  try{
   for(let k=0;k<n;k++){
    if(i>=rows.length){if(chunk+1>=meta.chunks.length){stop();break;}await load(chunk+1);}
    history.push(rows[i++]);if(history.length>65)history.shift();
   }
   render();
  }catch(e){error(e);}
  finally{busy=false;}
 }
 function loop(){
  if(!playing)return;
  advance(Math.max(1,Math.floor(Number(speed.value)/5))).then(()=>{if(playing)timer=setTimeout(loop,Number(speed.value)===1?1000:200);});
 }
 toggle.addEventListener('click',()=>{if(playing)stop();else{playing=true;toggle.textContent='Pause';loop();}});
 step.addEventListener('click',()=>{stop();advance(1);});
 jump.addEventListener('change',async()=>{if(busy)return;stop();busy=true;
  try{history=[];await load(Number(jump.value));history.push(rows[i++]);render();}catch(e){error(e);}finally{busy=false;}
 });
 window.addEventListener('resize',draw);
 (async()=>{try{
  const res=await fetch(url,{credentials:'same-origin'});if(!res.ok)throw new Error('No tape for this historical run; rerun the backtest to generate one.');
  meta=await res.json();if(!meta.chunks.length)throw new Error('No minute bars.');
  for(const k of meta.chunks){const o=document.createElement('option');o.value=k.chunk;o.textContent=fmt.format(new Date(k.first*1000));jump.append(o);}
  await load(0);toggle.disabled=false;step.disabled=false;await advance(1);
 }catch(e){error(e);}})();
})();
