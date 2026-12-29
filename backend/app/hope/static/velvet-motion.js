'use strict';
// Visual events observe the app's verified state; they never make a request,
// change authorization, submit a form, or delay/obscure readable content.
window.HopeVelvetMotion=(()=>{
  const $=id=>document.getElementById(id);
  const reduced=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  const active=new Map();
  const timings={enter:160};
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
  function reset(){
    for(const el of active.keys())stop(el);
  }
  window.addEventListener('pagehide',reset);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)reset();});
  const onMotionPreference=()=>{if(reduced?.matches)reset();};
  if(reduced?.addEventListener)reduced.addEventListener('change',onMotionPreference);
  else reduced?.addListener?.(onMotionPreference);
  return{
    reset,
    enter(name){if(['home','studio','invite','unlock','sent'].includes(name))play($('view-'+name),'enter');},
  };
})();
