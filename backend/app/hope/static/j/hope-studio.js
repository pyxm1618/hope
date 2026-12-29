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
 const from=page.querySelector('.answer-selected span,.folio-kept,.j-other-answer:not([hidden]) textarea,#j-idea');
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
 const kept=page.querySelector('.folio-kept, .ws-final');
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

return {paint,origin,select};
})();
