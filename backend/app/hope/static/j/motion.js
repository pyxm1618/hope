'use strict';
// The only inputs here are visible J elements and decorative events. No model,
// identity, network, form submission or business state belongs to this layer.
window.HopeJMotion=(()=>{
  const body=document.body;
  const reduced=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  const routes=new Set(['checkout','home','studio','invite','sent','gift','giftletter','blessing','unlock','orders']);
  const allowed=()=>body.hasAttribute('data-j-customer')&&!document.hidden&&reduced?.matches===false;
  const ease='cubic-bezier(.22,.82,.29,1)';
  const boxes=new Map();
  let drag=null,flight=null,lastPulse=-Infinity;
  function pulse(ms){
    if(!allowed() || typeof navigator.vibrate!=='function' || !navigator.userActivation?.hasBeenActive)return;
    const now=performance.now();
    if(now-lastPulse<120)return;
    lastPulse=now;
    try{navigator.vibrate(ms);}catch{/* The visual cue is sufficient in unsupported webviews. */}
  }
  function clear(stage){
    const scene=boxes.get(stage);
    if(!scene)return;
    if(drag?.scene===scene)drag=null;
    boxes.delete(stage);
    clearTimeout(scene.timer);
    for(const a of scene.tracks)a.cancel();
    stage.classList.remove('j-presenting');
    scene.art.remove();scene.thread.remove();
  }
  function reset(){
    flight?.cancel();flight=null;
    for(const stage of boxes.keys())clear(stage);
    drag=null;
  }
  function route(name){
    reset();
    body.toggleAttribute('data-j-customer',routes.has(name));
    window.HopeJSound?.route();
  }
  // The lid and the foot use complementary cuts of the project's own gift.
  // Between them is an unmarked envelope. It never contains the writer's text.
  function prepare(stage){
    if(!allowed() || !stage?.isConnected || !stage.animate || !stage.offsetWidth ||
        !window.CSS?.supports('clip-path','polygon(0 0,100% 0,100% 100%)'))return;
    clear(stage);
    const art=document.createElement('span'), thread=document.createElement('span');
    art.className='j-parcel';thread.className='j-thread';
    art.setAttribute('aria-hidden','true');thread.setAttribute('aria-hidden','true');
    art.innerHTML='<span class="j-box"><span class="j-rim"></span><span class="j-lid"></span>'+
      '<span class="j-envelope"><span></span></span><span class="j-foot"></span></span>';
    thread.innerHTML='<svg viewBox="0 0 280 180" fill="none" aria-hidden="true">'+
      '<path pathLength="1" d="M20 117 C-3 69 74 63 97 93 S48 158 34 124 C7 57 223 4 250 62 C277 118 112 178 80 137 C46 94 188 37 243 95 Q263 122 233 139"/>'+
      '</svg><b></b><b></b><b></b><b></b>';
    const tracks=[];
    const scene={art,thread,tracks};
    boxes.set(stage,scene);
    stage.append(art,thread);
    // This timeline is also scrubbed by a horizontal drag. Vertical scrolling is native.
    const track=(node,frames)=>{
      const a=node.animate(frames,{duration:1000,fill:'both'});
      tracks.push(a);a.pause();a.currentTime=0;
    };
    try{
      track(art.querySelector('.j-lid'),[
        {transform:'none',easing:ease},
        {transform:'translateY(2%) scaleY(.97)',offset:.11,easing:ease},
        {transform:'translate(-11%,-7%) rotate(-10deg)',offset:.44,easing:ease},
        {transform:'translate(-26%,-8%) rotate(-20deg)'}]);
      track(art.querySelector('.j-envelope'),[
        {opacity:0,transform:'translate(-13%,14%) rotate(-12deg)',offset:0},
        {opacity:0,transform:'translate(-13%,14%) rotate(-12deg)',offset:.28,easing:ease},
        {opacity:1,transform:'translate(7%,-13%) rotate(9deg)',offset:.7,easing:ease},
        {opacity:1,transform:'translate(13%,-43%) rotate(13deg)'}]);
      track(thread.querySelector('path'),[
        {strokeDashoffset:1,opacity:0},{strokeDashoffset:.97,opacity:.95,offset:.14},
        {strokeDashoffset:0,opacity:.45}]);
      thread.querySelectorAll('b').forEach((star,i)=>{
        track(star,[{opacity:0,transform:'scale(.15) rotate(-36deg)',offset:.16+i*.12},
          {opacity:1,transform:'scale(1.14) rotate(8deg)',offset:.52+i*.12},
          {opacity:.64,transform:'scale(.78) rotate(15deg)'}]);
      });
      stage.classList.add('j-presenting');
      return scene;
    }catch{clear(stage);}
  }
  function seek(scene,value){
    for(const a of scene.tracks)a.currentTime=1000*value;
  }
  function run(stage,scene,speed,hold=false){
    clearTimeout(scene.timer);
    try{
      // Reversing an animation exactly at zero would jump to its last frame.
      if(speed<0&&scene.tracks[0].currentTime<=0){clear(stage);return;}
      for(const a of scene.tracks){a.playbackRate=speed;a.play();}
      if(hold)return;
      const time=Number(scene.tracks[0].currentTime)||0;
      const remaining=speed>0?1000-time:time;
      scene.timer=setTimeout(()=>{
        if(boxes.get(stage)!==scene)return;
        if(speed>0)run(stage,scene,-2.35);
        else clear(stage);
      },remaining/Math.abs(speed)+(speed>0?185:24));
    }catch{clear(stage);}
  }
  function parcel(root,kind){
    const stage=root?.querySelector?.('.gift-stage');
    if(stage?.isConnected)window.HopeJSound?.cue(kind==='invitation'?'invite':kind);
    const scene=prepare(stage);
    if(!scene)return;
    if(kind==='seal'){
      seek(scene,1);run(stage,scene,-1.18);pulse(16);
    }else run(stage,scene,kind==='arrival'?1.7:1.22);
  }
  function peek(box,on){
    const stage=box?.closest('.gift-stage');
    if(on){
      window.HopeJSound?.cue('ribbon');
      const scene=prepare(stage);
      if(scene){run(stage,scene,1.95,true);pulse(8);}
    }else if(boxes.has(stage))run(stage,boxes.get(stage),-2.45);
  }
  function release(){
    if(!drag)return;
    const {stage,scene}=drag;
    drag=null;
    if(scene&&boxes.get(stage)===scene)run(stage,scene,-2.25);
  }
  document.addEventListener('pointerdown',event=>{
    if(drag){release();return;}
    if(!allowed()||!event.isPrimary||event.button!==0)return;
    const stage=event.target.closest?.('.j-screen.arrival .gift-stage');
    if(stage&&!stage.querySelector('[data-preview]')){
      drag={id:event.pointerId,stage,x:event.clientX,y:event.clientY};
    }
  },{passive:true});
  window.addEventListener('pointermove',event=>{
    if(!drag||event.pointerId!==drag.id)return;
    const dx=Math.abs(event.clientX-drag.x),dy=Math.abs(event.clientY-drag.y);
    if(!drag.scene){
      if(dy>7&&dy>=dx){release();return;}
      if(dx<8||dx<=dy)return;
      drag.scene=prepare(drag.stage);
      if(!drag.scene){release();return;}
      window.HopeJSound?.cue('ribbon');
    }
    const amount=Math.min(1,dx/100);
    seek(drag.scene,amount);
    if(amount>.84&&!drag.felt){drag.felt=true;pulse(9);}
  },{passive:true});
  for(const event of ['pointerup','pointercancel']){
    window.addEventListener(event,e=>{if(e.pointerId===drag?.id)release();},{passive:true});
  }
  window.addEventListener('scroll',release,{passive:true,capture:true});
  window.addEventListener('blur',release);
  window.addEventListener('pagehide',reset);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)reset();});
  if(reduced?.addEventListener)reduced.addEventListener('change',reset);
  else reduced?.addListener?.(reset);

  // Only actual changes, never the initial preselected tier, payment or consent.
  function picked(){pulse(7);window.HopeJSound?.cue('pick');}
  document.addEventListener('change',event=>{
    if(event.isTrusted&&event.target.matches('.answers input:checked,.j-choice-list input:checked'))picked();
  });
  // Observe before mobile.js consumes a bound button's document click.
  window.addEventListener('click',event=>{
    const b=event.target.closest?.('[data-outcome][aria-pressed=false]');
    if(b&&event.isTrusted&&!b.disabled)picked();
  },true);
  function tier(previous,next){
    if(!previous||!next||previous===next)return;
    picked();
    if(!allowed())return;
    const art=next.querySelector('.art');
    if(!art?.animate)return;
    const delta=previous.getBoundingClientRect().left-next.getBoundingClientRect().left;
    if(!delta)return;
    flight?.cancel();
    try{
      flight=art.animate([
        {transform:'translateX('+delta+'px) scale(.82) rotate(-6deg)',opacity:.68,easing:ease},
        {transform:'translate(0,-4px) scale(1.04) rotate(2deg)',opacity:1,offset:.7},
        {transform:'none',opacity:1}
      ],{duration:340});
    }catch{flight=null;}
  }
  return {route,reset,parcel,peek,tier};
})();
