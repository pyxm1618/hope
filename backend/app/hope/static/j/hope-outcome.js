'use strict';
// Revisit the same outcome in place. This controller never writes to the
// sealed wish; the only mutation is the caller's verified outcome request.
window.HopeOutcome=(()=>{
 const penSource=(window.HopePublicAsset||((url)=>url))(new URL('assets/velvet/pen.webp',document.currentScript.src).href);
 const states=['ACHIEVED','PARTIAL','IN_PROGRESS','LET_GO'];
 return function mountOutcome(root,w,h,back,unlockDate){
  const stage=document.createElement('article');
  stage.id='j-unlock-screen';
  stage.className='j-screen ff-surface journal-page';
  stage.dataset.design='33';stage.dataset.jPage='24';
  stage.innerHTML=window.HopeControls.bar('','<button type="button" id="later" class="ui-back" aria-label="返回愿望">返回</button>','仅自己可见')+`
<div id="volume">
 <section class="leaf">
  <h1><span>${window.HopeFolio.today()===unlockDate?'这一年':'这些日子'}，</span>后来怎样？</h1>
  <div class="legend" id="legend"><span>圈出你的答案</span></div>
  <div id="answers" role="radiogroup" aria-labelledby="legend">
    <button type="button" role="radio" aria-checked="false"><span>已实现</span></button>
    <button type="button" role="radio" aria-checked="false" tabindex="-1"><span>部分实现</span></button>
    <button type="button" role="radio" aria-checked="false" tabindex="-1"><span>仍在努力</span></button>
    <button type="button" role="radio" aria-checked="false" tabindex="-1"><span>不再想实现</span></button>
  </div>
  <div id="writing"><textarea aria-label="记下后来的事，选填，最多300字" rows="6" placeholder="记下后来的事……" spellcheck="false" id="entry" maxlength="300"></textarea><small id="counter" hidden></small></div>
  <footer><button id="save">保存</button></footer>
 </section>
 <div class="backleaf" aria-hidden="true"><div class="bookMark"></div><div class="engraved"><i></i>时光存折</div></div>
</div>
<div id="status" role="status" hidden></div>
<img src="${penSource}" id="pen" alt="" aria-hidden="true">
`;
  root.replaceChildren(stage);window.scrollTo(0,0);
  const $=query=>stage.querySelector(query);
  const options=[...stage.querySelectorAll('[role=radio]')];
  const pen=$('#pen'),field=$('#entry'),leaf=$('.leaf'),cover=$('.backleaf');
  const unit=()=>stage.clientWidth/390;
  const reduce=()=>matchMedia('(prefers-reduced-motion: reduce)').matches;
  const busy=value=>stage.setAttribute('aria-busy',String(value));
  let index=-1,motion=0,returnTimer=0,locked=false;
function tip(x,y,angle){
  const u=unit();
  pen.style.transform='translate('+(x-2.3*u)+'px,'+(y-26.32*u)+'px) rotate('+angle+'deg)';
}
function shouldHidePen(){return locked||document.activeElement===field||field.value.length>38||field.value.split('\n').length>3||field.scrollHeight>field.clientHeight+3}
function rest(){
  const b=stage.getBoundingClientRect(),box=field.getBoundingClientRect();
  tip(259*unit(),box.bottom-b.top-19*unit(),-32);
  pen.style.opacity=shouldHidePen()?0:1;
}
function loop(t){return t*t*(3-2*t)}
function resetMotion(){
  cancelAnimationFrame(motion);motion=0;
  for(const path of stage.querySelectorAll('.ring'))path.style.strokeDashoffset='0';
}
function choose(i,animate=true){
  if(locked||!stage.isConnected)return;
  resetMotion();
  clearTimeout(returnTimer);$('#status').hidden=true;index=i;
  options.forEach((el,k)=>{
    el.setAttribute('aria-checked',String(k===i));el.tabIndex=k===Math.max(i,0)?0:-1;
    el.querySelector('svg')?.remove();
  });
  if(i<0){rest();busy(false);return}
  const el=options[i],u=unit(),b=el.getBoundingClientRect(),s=stage.getBoundingClientRect();
  // The turning page distorts viewport bounds. Draw in the button's own coordinates.
  const w=el.offsetWidth/u,h=el.offsetHeight/u,cx=w/2,cy=h/2+1,rx=(el.querySelector('span').offsetWidth/u)/2+15,ry=21;
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 '+w+' '+h);
  svg.setAttribute('aria-hidden','true');
  const pts=[];
  for(let d=0;d<=144;d++){
    const theta=-1.78+d*6.64/144;
    const dx=Math.cos(theta)*rx,dy=Math.sin(theta)*ry;
    pts.push([cx+dx+.9*Math.sin(theta*3+i)-dy*.018,cy+dy-.069*dx+.84*Math.sin(2*theta+.9*i)+d*.014-1.22]);
  }
  const path=document.createElementNS(svg.namespaceURI,'path');
  path.setAttribute('d','M'+pts.map(p=>p.join(' ')).join(' L'));path.setAttribute('class','ring');
  const dry=path.cloneNode();dry.setAttribute('class','ring dry');dry.setAttribute('transform','rotate(2 '+cx+' '+cy+') translate(.2 .64)');
  svg.append(path,dry);el.append(svg);
  if(!animate||reduce()){rest();busy(false);return}
  busy(true);
  const length=path.getTotalLength();
  for(const p of [path,dry]){p.style.strokeDasharray=length;p.style.strokeDashoffset=length}
  const start=performance.now();
  const dx=b.left-s.left,dy=b.top-s.top;
  const x0=shouldHidePen()?s.width+16*u:259*u,y0=shouldHidePen()?b.bottom-s.top+68*u:field.getBoundingClientRect().bottom-s.top-19*u;
  const park=field.getBoundingClientRect().bottom-s.top-19*u;
  const trace=now=>{
    if(!stage.isConnected)return;
    const t=now-start;
    const p=Math.min(1,Math.max((t-130)/450,0));
    const at=path.getPointAtLength(p*length);
    path.style.strokeDashoffset=length*(1-p);
    dry.style.strokeDashoffset=length*(1-p);
    let x=dx+at.x*u,y=dy+at.y*u;
    if(t<130){const a=loop(t/130);x=x0+(x-x0)*a;y=y0+(y-y0)*a}
    if(t>580){const a=loop(Math.min(1,(t-580)/235));x=x+(259*u-x)*a;y=y+(park-y)*a-34*u*Math.sin(a*Math.PI)}
    tip(x,y,-32+4*Math.sin(p*2*Math.PI));
    pen.style.opacity=t>580&&shouldHidePen()?Math.max(0,(815-t)/235):1;
    if(t<815)motion=requestAnimationFrame(trace);
    else {motion=0;rest();busy(false)}
  };
  trace(start);
}
options.forEach((el,i)=>{
  el.onclick=()=>choose(i);
  el.onkeydown=e=>{
    if(!['ArrowLeft','ArrowRight','ArrowDown','ArrowUp','Home','End'].includes(e.key))return;
    e.preventDefault();
    const j=e.key==='Home'?0:e.key==='End'?3:(i+({ArrowRight:1,ArrowLeft:3,ArrowUp:2,ArrowDown:2}[e.key]))%4;
    options[j].focus();choose(j);
  };
});
window.HopeText.bind(field,300);
function count(){
  const chars=Array.from(field.value);

  $('#counter').hidden=chars.length<250;$('#counter').textContent=chars.length+' / 300';
  if(!motion)rest();
}
field.oninput=e=>{if(!e.isComposing)count()};
field.addEventListener('compositionend',count);
field.onfocus=()=>{resetMotion();busy(false);rest()};
field.onblur=()=>requestAnimationFrame(()=>{if(!motion)rest()});

  const valid=()=>stage.isConnected&&h.valid();
  function report(message){
    clearTimeout(returnTimer);
    const box=$('#status');box.hidden=false;box.textContent=message;
    returnTimer=setTimeout(()=>box.hidden=true,2100);
  }
  async function canLeave(){
    if(!valid()||locked)return false;
    if(field.value!==(w.outcome?.reflection||'')||index!==states.indexOf(w.outcome?.outcome_status)){
      const confirmed=await window.HopeMobile.form('离开编辑？',[],'舍弃并离开','未保存的后来记录将丢失。');
      if(!confirmed||!valid()||locked)return false;
    }
    return true;
  }
  stage.canLeave=canLeave;
  async function exit(){
    if(!await canLeave())return;
    resetMotion();clearTimeout(returnTimer);back();
  }
  async function save(){
    if(!valid()||locked)return;
    resetMotion();
    if(index<0){
      field.blur();rest();report('先圈出一个答案吧');
      if(!reduce())$('#legend').animate([{color:'#89111c'},{scale:1.04,color:'#89111c'},{scale:1}],420);
      return;
    }
    if(!window.HopeText.check(field))return;
    const data={outcome_status:states[index],reflection:window.HopeText.trim(field.value)};
    locked=true;leaf.inert=true;busy(true);rest();
    $('#status').hidden=true;
    try{
      await h.save(data);
    }catch(err){
      if(valid()){locked=false;leaf.inert=false;busy(false);rest();h.fail(err)}
      return;
    }
    if(!valid())return;
    w.outcome=data;
    if(!reduce()&&cover.animate){
      const close=cover.animate([-167,-71,0,-1.6,0].map((angle,i)=>({
        transform:'perspective(1500px) rotateY('+angle+'deg)',offset:[0,.43,.89,.94,1][i]
      })),{duration:820,easing:'ease-in-out',fill:'forwards'});
      $('.bookMark').animate([{translate:'0 -92px'},{translate:'0 6px'},{translate:'0 0'}],{duration:420,delay:470,fill:'both'});
      await new Promise(done=>setTimeout(done,1020));
      close.finish();
    }
    if(valid())back();
  }
  $('#save').onclick=save;$('#later').onclick=exit;
  field.value=w.outcome?.reflection||'';
  count();choose(states.indexOf(w.outcome?.outcome_status),false);
  if(!reduce()&&leaf.animate){
    const turn=leaf.animate([{transform:'perspective(950px) rotateY(-36deg)',opacity:.4},{transform:'none',opacity:1}],{duration:490,easing:'ease-out'});
    turn.onfinish=()=>{if(valid()&&!motion&&!locked)rest()};
  }
  const observer=new ResizeObserver(()=>{if(valid()&&!locked)choose(index,false)});
  observer.observe(stage);
  const cleanup=new MutationObserver(()=>{if(!stage.isConnected){observer.disconnect();cleanup.disconnect();resetMotion();clearTimeout(returnTimer)}});
  cleanup.observe(root,{childList:true});
  document.fonts.ready.then(()=>{if(valid()&&!motion&&!locked)choose(index,false)});
 };
})();
