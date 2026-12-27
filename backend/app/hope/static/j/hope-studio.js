'use strict';
// Decorative surfaces read only the rendered text. No network or draft mutation here.
window.HopeStudioArt=(()=>{
const base=new URL('assets/',document.currentScript.src);
const reduced=matchMedia('(prefers-reduced-motion: reduce)');
const textures=[];
function warmSilk(){
 if(textures.length||reduced.matches)return;
 for(let i=1;i<=24;i++){
   const image=new Image();
   image.src=(window.HopePublicAsset||((url)=>url))(new URL('studio/ribbon-'+String(i).padStart(2,'0')+'.webp',base).href);
   textures.push(image);
 }
}
function scaleInk(el){
 const value=el.value??el.textContent;
 const size=Array.from(value).length;
 el.dataset.size=size>22||value.split('\n').length>=3?'s':size>8?'m':'l';
}
function keyboard(){
 const v=window.visualViewport;
 const page=document.querySelector('#j-studio-screen.wish-studio');
 if(!v||!page)return;
 const editing=page.querySelector('textarea:focus');
 const compact=(!!editing||page.classList.contains('typing')&&v.height<500)&&v.height<Math.min(530,v.width*1.48);
 page.classList.toggle('typing',compact);
 page.style.setProperty('--fit',v.height+'px');
 page.style.setProperty('--pan',v.offsetTop+'px');
}
window.visualViewport?.addEventListener('resize',keyboard);
window.visualViewport?.addEventListener('scroll',keyboard);
const unit=x=>Math.min(1,Math.max(0,x));
const smooth=x=>unit(x)**2*(3-2*unit(x));
const ramp=(t,a,b)=>smooth((t-a)/(b-a));
const mix=(a,b,f)=>a+(b-a)*f;
function flash(el,steps,ms,delay=0){
 if(reduced.matches||!el.animate)return;
 return el.animate(steps,{duration:ms,delay,easing:'cubic-bezier(.18,.74,.24,1)',fill:'backwards'});
}
function inkAccent(input) {
 const value=input.value, at=input.selectionStart;
 if(reduced.matches || !at || document.activeElement!==input)return;
 const last=Array.from(value.slice(0,at)).at(-1);
 if(!last||!last.trim())return;
 const style=getComputedStyle(input),probe=document.createElement('div'),mark=document.createElement('span');
 Object.assign(probe.style,{position:'absolute',inset:'0 auto auto 0',pointerEvents:'none',visibility:'hidden',whiteSpace:'pre-wrap',width:input.clientWidth+'px',overflowWrap:'anywhere',padding:style.padding,font:style.font,fontSize:style.fontSize,fontFamily:style.fontFamily,lineHeight:style.lineHeight,letterSpacing:style.letterSpacing,wordBreak:style.wordBreak});
 mark.textContent=last;
 probe.append(document.createTextNode(value.slice(0,at-last.length)),mark);input.parentNode.append(probe);
 const x=mark.offsetLeft,y=mark.offsetTop-input.scrollTop;
 const wet=input.parentNode.querySelector(".ws-wet");
 probe.remove();
 if(y+parseFloat(style.fontSize)>input.clientHeight+3 || y<-1)return;
 wet.textContent=last;
 Object.assign(wet.style,{fontSize:style.fontSize,left:x+'px',top:y+'px',lineHeight:'1.02'});
 wet.getAnimations().forEach(a=>a.cancel());
 flash(wet,[{opacity:.64,filter:'blur(.25px)'},{opacity:.24,filter:'blur(1.5px)',offset:.62},{opacity:0,filter:'blur(2px)'}],550);
}
function pageEdge(v,x){
 const turn=(v+1)/24;
 const travel=1-(1-Math.min(1,turn/.78))**2.2;
 return 157+5*Math.sin(x*.014-1.2)+8*Math.sin(x*.010+1.7)-224*(1-travel)
     +Math.sin(turn*Math.PI)**2*(19*(x-195)/195+13*Math.sin(x*.012+turn*6));
}
function select(option,button){
 flash(option,[{transform:'scale(.984)'},{transform:'scale(1.009)',offset:.52},{transform:'none'}],360);
 flash(button,[{transform:'translateY(5px)',opacity:.1},{transform:'none',opacity:1}],240);
}
function origin(){
 const page=document.querySelector('#j-studio-screen.wish-studio');
 if(!page||reduced.matches||!textures[23]?.naturalWidth||!page.querySelector('.actions[aria-busy="true"]'))return null;
 const from=page.querySelector('input:checked~span,.folio-kept,.j-other-answer:not([hidden]) textarea,#j-idea');
 if(!from)return null;
 const rect=from.getBoundingClientRect(),box=page.getBoundingClientRect(),style=getComputedStyle(from);
 const action=page.querySelector('.actions').getBoundingClientRect();
 const first=page.dataset.design!=='11';
 const old=page.querySelector('.ws-start,.ws-conversation');
 // Detach the previous presentation before replacing the article, so focus,
 // IDs and accessibility never describe the preceding answer during the turn.
 from.style.opacity=0;
 old.inert=true;old.setAttribute('aria-hidden','true');
 old.querySelectorAll('[id],[name],[data-j-act]').forEach(n=>{
   n.removeAttribute('id');n.removeAttribute('name');n.removeAttribute('data-j-act');
 });
 return {first,old,x:rect.left-box.left+parseFloat(style.paddingLeft),y:rect.top-box.top+parseFloat(style.paddingTop),
   w:rect.width,h:rect.height,font:parseFloat(style.fontSize),startY:action.top-box.top+24};
}
function paint(page,source){
 keyboard();
 const input=page.querySelector('textarea');
 if(input){
   scaleInk(input);
   input.addEventListener('input',event=>{
     scaleInk(input);
     if(!event.isComposing&&event.inputType?.startsWith('insert'))inkAccent(input);
   });
   input.addEventListener('compositionend',()=>inkAccent(input));
   input.addEventListener('focus',keyboard);
   input.addEventListener('blur',keyboard);
 }
 const kept=page.querySelector('.folio-kept');
 if(kept)scaleInk(kept);
 if(page.dataset.design!=='13')warmSilk();
 const echo=page.querySelector('.folio-echo');
 if(!echo){
   if(page.dataset.design==='13'&&page.hasAttribute('data-j-cue')){
     const box=page.querySelector('.ws-box');
     flash(box,[{transform:'translateY(4%) scale(.98)',opacity:.3},{transform:'none',opacity:1}],435);
   }
   return;
 }
 scaleInk(echo);
 const setScroll=()=>{echo.tabIndex=echo.scrollHeight>echo.clientHeight+1?0:-1;};
 setScroll();document.fonts.ready.then(setScroll);
 const silk=page.querySelector('.ws-silk');
 silk.width=1170;silk.height=690;
 if(source&&!reduced.matches&&textures[23]?.naturalWidth)turnPage(page,source,echo,silk);
}
function turnPage(page,src,say,silk) {
 const blackboard=document.createElement('canvas'),ink=document.createElement('span');
 const ctx=silk.getContext('2d'),brush=blackboard.getContext('2d');
 if(!ctx||!brush)return;
 blackboard.className='ws-pressure';ink.className='ws-ink ws-travel';
 for(const el of [blackboard,ink])el.setAttribute('aria-hidden','true');
 const {first,old,startY}=src;
 const axis=page.clientWidth/390,amount=first?1090:770;
 page.append(old,blackboard,ink);
 silk.classList.add('animating');
 const brand=page.querySelector('.ws-brand'),header=page.querySelector('.ws-said');
 const content=page.querySelector('.ws-conversation'),question=content.querySelector('.ws-question');
 const buttons=content.querySelector('.actions'),responses=content.querySelector('.ws-responses');
 const options=Array.from(content.querySelectorAll('.ws-option'));
 const spoken=say.textContent,shown=Array.from(spoken).length<=21;
 const base=page.getBoundingClientRect(),rect=say.getBoundingClientRect();
 const dest={x:rect.left-base.left,y:rect.top-base.top,w:rect.width,h:rect.height,font:parseFloat(getComputedStyle(say).fontSize)};
 const originWidth=Math.max(75,Math.min(base.width*.9,src.w+12));
 ink.textContent=spoken;
 Object.assign(ink.style,{opacity:'1',left:'0',top:'0',fontSize:src.font+'px',width:originWidth+'px'});
 let frameId=0,previousFrame=-1;
function film(index) {
 const pose=textures[index];
 if(!pose.complete||!pose.naturalWidth||index===previousFrame)return;
 if(silk.width!==pose.naturalWidth) {
    silk.width=pose.naturalWidth;silk.height=pose.naturalHeight;
 }
 ctx.drawImage(pose,0,0);
 previousFrame=index;
}
function sizeSurface(){
 const dpi=Math.min(2,devicePixelRatio);
 blackboard.width=Math.round(page.clientWidth*dpi);
 blackboard.height=Math.round(page.clientHeight*dpi);
 brush.setTransform(dpi,0,0,dpi,0,0);
}
function clearSurface(){
 brush.clearRect(0,0,page.clientWidth,page.clientHeight);
}
// A flexing strip of paper. Slope, not height, controls the light hitting each fiber.
function paperWave(t,from,power=1) {
 clearSurface();
 if(reduced.matches||t<=0||t>=1)return;
 const W=page.clientWidth,H=page.clientHeight,R=W/390;
 const y=mix(from+36*R,63*R,1-(1-t)**1.55);
 const amplitude=Math.pow(Math.sin(t*Math.PI),.8)*power;
 const bend=R*(12+9*Math.sin(t*4));
 const radius=R*(36+30*t);
 // Sample the changing surface normal into one continuous, antialiased band.
 const bands=144;
 const span=radius*2.15;
 const profile=brush.createLinearGradient(0,-span,0,span);
 for(let i=0;i<=bands;i++){
   const f=i/bands,d=(f*2-1)*2.15;
   const slope=d*Math.exp(-d*d*1.37);
   const b=(1.35*slope+.16*Math.exp(-((d+.04)**2)*8))*amplitude;
   profile.addColorStop(f,b>0?'rgba(255,248,198,'+Math.min(.75,b)+')':'rgba(132,67,23,'+Math.min(.38,-b*.49)+')');
 }
 brush.save();
 for(let x=0;x<blackboard.width;x++){
   const u=x/blackboard.width;
   const h=y+bend*(.38*Math.cos(u*5+2.5*t)+.5*Math.sin(Math.PI*(1.63*u-.54))-u*.26);
   brush.setTransform(1,0,0,blackboard.width/W,x,h*blackboard.width/W);
   brush.fillStyle=profile;
   brush.fillRect(0,-span,1,span*2);
 }
 brush.restore();
 const light=brush.createRadialGradient(W*.52,y,0,W*.52,y,W*.66);
 light.addColorStop(0,'rgba(255,213,129,'+amplitude*.27+')');
 light.addColorStop(1,'rgba(255,229,180,0)');
 brush.fillStyle=light;brush.fillRect(0,0,W,H);
}
 function finish(){
   cancelAnimationFrame(frameId);
   page.removeEventListener('pointerdown',finish);
   page.removeEventListener('keydown',finish);
   if(!silk.isConnected)return;
   old.remove();ink.remove();blackboard.remove();
   silk.classList.remove('animating');ctx.clearRect(0,0,silk.width,silk.height);
   for(const part of [brand,header,buttons,responses,question,silk,...options]){
     part.style.removeProperty('opacity');part.style.removeProperty('transform');
   }
 }
 sizeSurface();
 page.addEventListener('pointerdown',finish);
 page.addEventListener('keydown',finish);
 const start=performance.now();
 function tick(now){
   const t=unit((now-start)/amount);
   if(t===1||reduced.matches||!silk.isConnected||!page.offsetWidth){finish();return;}
   const liftProgress=ramp(t,first ? .1:0,first ? .73:.65);
   if(first) {
     brand.style.opacity=1-.89*Math.exp(-(((t-.275)/.061)**2));
     silk.style.opacity=ramp(t,.12,.245);
     film(Math.min(23,Math.floor(unit((t-.13)/.785)*24)));
   }else film(Math.round((1-Math.sin(t*Math.PI)**2*.16)*23));
   const disappearing=ramp(t,0,first ? .31:.215);
   if(disappearing===1&&old.isConnected)old.remove();
   old.style.opacity=1-disappearing;old.style.transform='translateY('+(-11*axis*disappearing)+'px)';
   const q=ramp(t,first ? .49:.39,first ? .82:.79);
   question.style.opacity=q;
   question.style.transform='translateY('+(20*(1-q)*axis)+'px)';
   const arrive=ramp(t,first ? .64:.56,first ? .76:.685);
   header.style.opacity=arrive;
   buttons.style.opacity=ramp(t,.71,.99);
   responses.style.opacity=ramp(t,.55,.79);
   responses.style.transform='translateY('+(18*(1-arrive)*axis)+'px)';
   for(const [i,el] of options.entries()){
     const portion=ramp(t,.595+i*.055,.88+i*.053);
     el.style.transform='translateY('+(1-portion)*10*axis+'px)';
     el.style.opacity=portion;
   }
  const x=mix(src.x,dest.x,liftProgress);
  const y=mix(src.y,dest.y,liftProgress);

  ink.style.transform='translate3d('+x+'px,'+y+'px,0)';
  ink.style.fontSize=mix(src.font,dest.font,liftProgress)+'px';
  ink.style.width=mix(originWidth,dest.w+2,liftProgress)+'px';
  ink.style.maxHeight=mix(Math.max(src.font*1.38,Math.min(165,src.h)),dest.h+3,liftProgress)+'px';
  const paintLine=pageEdge(Math.max(0,previousFrame),(x+dest.w*.41)/axis)*axis+silk.offsetTop-y;
  const cut=first&&t<.26?-4:paintLine;
  ink.style.backgroundImage='linear-gradient(to bottom,#fff2d5 '+(cut-1)+'px,#542817 '+(cut+1)+'px)';
  ink.style.backgroundClip='text';
  ink.style.webkitBackgroundClip='text';
  ink.style.color='transparent';
  ink.style.textShadow='0 2px 2px rgba(81,29,8,'+(.16*Math.sin(t*Math.PI))+')';
  ink.style.letterSpacing=mix(first ? .055 : .035,.04,liftProgress)+'em';
  ink.style.opacity=(shown?1:1-.53*Math.sin(t*Math.PI))*(1-ramp(t,first ? 0.665 : .58,first ? 0.765 : .68));
  paperWave(unit(t/(first ? 0.65 : .58)),startY,first?1:.72);
  frameId=requestAnimationFrame(tick);
 }
 tick(start);
}

// Keep the native dialog and form controls. Only the live fieldset drives the stroke.
function toneForm(original,candidate,submit){
 const proof=!!candidate;
 const fields=proof?[]:[{label:'选择一种语气',required:true,choices:[
   {label:'温柔',value:'gentle'},{label:'坚定',value:'firm'}
 ]}];
 const options={
   back:proof?'保留原稿':'取消',
   lead:'<div class="ws-original"><h3>给明年的自己</h3><p tabindex="0"></p></div><div class="ws-still" aria-hidden="true"></div>'
 };
 if(!proof)options.commit=async([tone])=>{
   stopStroke();rest();
   radios.forEach(input=>input.disabled=true);
   try{await submit(tone);}finally{radios.forEach(input=>input.disabled=false);}
 };
 const task=window.HopeFolio.form('36',proof?'采用这版语气？':'换个语气',fields,
    proof?'采用这版':'AI 润色',candidate||'只把这段愿望交给 AI，最多尝试两次。\n润色成功一次即用完，不采用也算。',options);
 const stage=document.getElementById('input-sheet'),form=stage.querySelector('#sheet-form');
 const sheet=stage.querySelector('.ff-lead'),go=stage.querySelector('#sheet-submit');
 const radios=Array.from(form.querySelectorAll('input[type=radio]'));
 const actions=radios.map(input=>input.parentElement);
 const pen=document.createElement('img');
 pen.src=(window.HopePublicAsset||((url)=>url))(new URL('velvet/pen.webp',base).href);pen.alt='';pen.className='ws-pen';
 stage.dataset.studioTone=proof?'proof':'choose';
 const originalText=sheet.querySelector('.ws-original p');
 originalText.textContent=original;
 function fitOriginal(){
   const line=parseFloat(getComputedStyle(originalText).lineHeight);
   originalText.parentElement.toggleAttribute('data-long',originalText.scrollHeight>line*2.2);
 }
 fitOriginal();
 document.fonts.ready.then(()=>{if(pen.isConnected)fitOriginal();});
 // Clip the oversized pen and rotated paper together. The native dialog
 // must not be able to scroll sideways when a radio receives focus.
 const painting=document.createElement('div');
 painting.className='ws-tone-paint';
 stage.append(painting);
 painting.append(sheet,form,pen);
 const unit=()=>stage.clientWidth/390;
 let choice=-1,run=0,lastPosition;
 function park(){
   const s=stage.getBoundingClientRect();
   return {x:s.width-101*unit(),y:form.getBoundingClientRect().top-s.top+24*unit()};
 }
 function rest(){const p=park();movePen(p.x,p.y,-36);}
 function stopStroke(){cancelAnimationFrame(run);run=0;sheet.parentElement?.querySelectorAll('.ws-ring path').forEach(p=>p.style.strokeDashoffset=0);}
function movePen(x,y,a=-31,opacity=1){
  pen.style.opacity=opacity;
  pen.style.transform='translate('+(x-2.1*unit())+'px,'+(y-25.25*unit())+'px) rotate('+a+'deg)';
  lastPosition={x,y};
}
function makeRing(button){
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 137 82');svg.setAttribute('class','ws-ring');svg.setAttribute('aria-hidden','true');
  const path=document.createElementNS(svg.namespaceURI,'path');
  const way=choice===0?'M 83 10 C 47 6, 3 26, 6 47 C 8 66, 42 76, 79 71 C 120 66, 140 43, 125 25 C 115 12, 84 6, 55 15':'M 92 11 C 53 6, 9 21, 5 40 C -1 62, 41 76, 82 69 C 114 64, 142 47, 127 27 C 117 12, 80 6, 49 16';
  path.setAttribute('d',way);path.setAttribute('stroke-linecap','round');path.setAttribute('fill','none');path.setAttribute('stroke','#9a1023');path.setAttribute('stroke-width','2.45');
  const dry=path.cloneNode();dry.setAttribute('transform','rotate(2 68 41) translate(-.35 .55)');dry.setAttribute('stroke-width','.97');dry.setAttribute('opacity','.65');
  svg.append(path,dry);button.append(svg);return {path,dry,svg};
}
 function ring(i){
   stopStroke();choice=i;
   for(const label of actions)label.querySelector('svg')?.remove();
   const {path,dry,svg}=makeRing(actions[i]);
   if(reduced.matches){rest();return;}
  const length=path.getTotalLength(),s=stage.getBoundingClientRect(),b=svg.getBoundingClientRect();
  const before=lastPosition||park(),after=park(),start=performance.now(),u=unit();
  for(const p of [path,dry])p.style.strokeDasharray=length;
  const trace=now=>{
    if(!pen.isConnected)return;const time=now-start,progress=smooth((time-155)/505);
    const at=path.getPointAtLength(length*progress);
    for(const p of [path,dry])p.style.strokeDashoffset=(1-progress)*length;
    let x=b.left-s.left+at.x*b.width/137,y=b.top-s.top+at.y*b.height/82;
    const on=smooth(time/155),off=smooth((time-660)/255);
    x=before.x+(x-before.x)*on;y=before.y+(y-before.y)*on;
    x+=(after.x-x)*off;y+=(after.y-y)*off-17*u*Math.sin(off*Math.PI);
    movePen(x,y,-36+5*Math.sin(progress*Math.PI*2));
    if(time<915)run=requestAnimationFrame(trace);
    else{run=0;rest();}
  };
  trace(start);
}
 // Fit the pen to the actual wrapped lines (including a one-line response).
 // Long text remains fully scrollable, never progressively withheld.
 function write(){
   const text=form.querySelector('#sheet-note');
   if(reduced.matches||!text.firstChild||text.scrollHeight>text.clientHeight+1){reveal();return;}
   const range=document.createRange();
   range.selectNodeContents(text);
   const lines=Array.from(range.getClientRects()).filter(r=>r.width>0);
   if(!lines.length){reveal();return;}
   const s=stage.getBoundingClientRect(),area=text.getBoundingClientRect(),p=park(),u=unit();
   const start=performance.now(),duration=1030/lines.length;
   const trace=now=>{
     if(!pen.isConnected)return;
     const t=now-start;
     if(t>=1340||reduced.matches||text.scrollTop){reveal();return;}
     const index=Math.min(lines.length-1,Math.max(0,Math.floor((t-126)/duration)));
     const row=lines[index],f=Math.max(0,Math.min(1,(t-126-index*duration)/(duration*.88)));
     const next=lines[index+1],lift=next?smooth(((t-126-index*duration)/duration-.88)/.12):0;
     const tip=row.left+row.width*f;
     const x=mix(tip,next?.left||tip,lift)-s.left;
     const y=mix(row.top,next?.top||row.top,lift)-s.top+row.height*.62+u*(5*Math.sin(f*57)-12*Math.sin(lift*Math.PI));
     const weight=smooth(t/126)*(1-smooth((t-1099)/241));
     movePen(mix(p.x,x,weight),mix(p.y,y,weight),-36+2.2*Math.sin(29*f));
     const top=row.top-area.top-2,end=row.bottom-area.top+2,right=tip-area.left;
     text.style.clipPath='polygon(0 0,100% 0,100% '+top+'px,'+right+'px '+top+'px,'+right+'px '+end+'px,0 '+end+'px)';
     run=requestAnimationFrame(trace);
   };
   trace(start);
 }
 rest();
 const note=form.querySelector('#sheet-note');
 function reveal(){
   note.style.opacity=note.style.clipPath='';
   go.disabled=false;
   rest();
 }
 let animation;
 if(proof){
   note.tabIndex=0;
   go.disabled=true;
   const turn=document.createElement('div');turn.className='ws-turn';form.append(turn);
   animation=flash(turn,[{transform:'rotateX(90deg)',opacity:0},{transform:'rotateX(58deg)',opacity:1,offset:.18},
      {transform:'none',opacity:1,offset:.6},{transform:'translateY(-6cqw) rotateX(-4deg)',opacity:0}],615);
   if(animation){
     note.style.opacity='0';
     animation.onfinish=()=>{
       if(!pen.isConnected)return;
       turn.remove();note.style.opacity='';write();
     };
   }else{turn.remove();reveal();}
 }else{
   const or=document.createElement('em');or.textContent='还是';or.setAttribute('aria-hidden','true');
   actions[0].after(or);
   radios.forEach((input,i)=>input.addEventListener('change',()=>{if(input.checked)ring(i);}));
   animation=flash(form,[{transform:'translateY(91%) rotate(2deg)'},{transform:'none'}],490);
   flash(pen,[{opacity:0,translate:'60px -39px'},{opacity:1,translate:'0 0'}],350,202);
 }
 const resize=()=>{
   stopStroke();fitOriginal();
   if(proof){animation?.cancel();form.querySelector('.ws-turn')?.remove();reveal();}
   else rest();
 };
 window.addEventListener('resize',resize);
 return task.finally(()=>{
   window.removeEventListener('resize',resize);
   animation?.cancel();stopStroke();pen.remove();
   form.querySelector('.ws-turn')?.remove();
   note.style.clipPath=note.style.opacity='';note.removeAttribute('tabindex');
   if(form.parentNode===painting)painting.before(form);
   painting.remove();
   delete stage.dataset.studioTone;
 });
}
return {paint,origin,select,toneForm};
})();
