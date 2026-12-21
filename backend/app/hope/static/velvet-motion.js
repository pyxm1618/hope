'use strict';
// Visual events observe the app's verified state; they never make a request,
// change authorization, submit a form, or delay/obscure readable content.
window.HopeVelvetMotion=(()=>{
  const $=id=>document.getElementById(id);
  const reduced=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  const active=new Map();
  const timings={enter:160,seal:460,open:550,papers:420,tag:220};
  function stop(el){
    if(!el)return;
    clearTimeout(active.get(el));
    active.delete(el);el.removeAttribute('data-velvet-motion');
  }
  function play(el,key){
    if(!el || document.hidden || reduced?.matches)return;
    stop(el);
    el.dataset.velvetMotion=key;
    active.set(el,setTimeout(()=>stop(el),timings[key]+64));
  }
  const preview=$('velvet-preview-button'), box=$('invite-velvet-gift');
  let held=null, tapPreview=false, suppressPointerClick=false, timer=null;
  function showPreview(){box?.setAttribute('data-preview','');window.HopeJMotion?.peek(box,true);}
  function hidePreview(){box?.removeAttribute('data-preview');window.HopeJMotion?.peek(box,false);}
  function previewReset(suppress=false){
    if(held && suppress)suppressPointerClick=true;
    held=null;tapPreview=false;clearTimeout(timer);hidePreview();
    preview?.setAttribute('aria-pressed','false');
  }
  if(preview && box){
    preview.hidden=false;
    preview.addEventListener('click',e=>{
      if(e.detail && suppressPointerClick){suppressPointerClick=false;return;}
      tapPreview=!tapPreview;
      if(tapPreview)showPreview();else hidePreview();
      preview.setAttribute('aria-pressed',String(tapPreview));
    });
    preview.addEventListener('pointerdown',e=>{
      if(!e.isPrimary || e.button!==0 || e.pointerType==='mouse')return;
      clearTimeout(timer);suppressPointerClick=false;
      held={id:e.pointerId,x:e.clientX,y:e.clientY,triggered:false};
      timer=setTimeout(()=>{
        if(!held || document.hidden || preview.closest('[hidden]'))return;
        held.triggered=true;suppressPointerClick=true;showPreview();
      },400);
    },{passive:true});
    const release=e=>{
      if(held?.id!==e.pointerId)return;
      if(held.triggered || e.type==='pointercancel')previewReset(e.type==='pointercancel');
      else{clearTimeout(timer);held=null;}
    };
    window.addEventListener('pointermove',e=>{
      if(held?.id===e.pointerId && Math.hypot(e.clientX-held.x,e.clientY-held.y)>10)previewReset(true);
    },{passive:true});
    window.addEventListener('pointerup',release,{passive:true});
    window.addEventListener('pointercancel',release,{passive:true});
    window.addEventListener('pointerdown',e=>{
      if(held?.id!==undefined && held.id!==e.pointerId)previewReset(true);
      else if(e.pointerType==='mouse')suppressPointerClick=false;
    },{passive:true,capture:true});
    // No pointer capture, touchmove cancellation, or global contextmenu override.
    preview.addEventListener('contextmenu',()=>previewReset(true));
    window.addEventListener('scroll',()=>previewReset(true),{capture:true,passive:true});
  }
  function reset(){
    for(const el of active.keys())stop(el);
    previewReset(true);window.HopeJMotion?.reset();
  }
  function hideOpen(){$('open-velvet-stage').hidden=true;}
  function invitationCard(fresh){
    const tag=$('velvet-invite-fresh');
    tag.hidden=!fresh;
    if(fresh)play(tag,'tag');else stop(tag);
  }
  window.addEventListener('pagehide',reset);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)reset();});
  const onMotionPreference=()=>{if(reduced?.matches)reset();};
  if(reduced?.addEventListener)reduced.addEventListener('change',onMotionPreference);
  else reduced?.addListener?.(onMotionPreference);
  return{
    reset,previewReset,hideOpen,invitationCard,
    enter(name){if(['home','studio','invite','unlock','sent'].includes(name))play($('view-'+name),'enter');},
    seal:(published)=>play(published||$('seal-velvet-gift'),'seal'),
    openJ:(published,first)=>{
      if(first&&published){play(published,'open');window.HopeJSound?.cue('read');}
    },
    open(celebrate,papers){
      $('open-velvet-stage').hidden=false;
      if(celebrate){
        play($('open-velvet-gift'),'open');play(papers,'papers');
      }
    },
  };
})();
