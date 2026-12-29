'use strict';
// The only inputs here are visible J elements and decorative events. No model,
// identity, network, form submission or business state belongs to this layer.
window.HopeJMotion=(()=>{
  const body=document.body;
  const reduced=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  const routes=new Set(['checkout','home','studio','invite','sent','unlock','orders']);
  const allowed=()=>body.hasAttribute('data-j-customer')&&!document.hidden&&reduced?.matches===false;
  let lastPulse=-Infinity;
  function pulse(ms){
    if(!allowed() || typeof navigator.vibrate!=='function' || !navigator.userActivation?.hasBeenActive)return;
    const now=performance.now();
    if(now-lastPulse<120)return;
    lastPulse=now;
    try{navigator.vibrate(ms);}catch{/* The visual cue is sufficient in unsupported webviews. */}
  }
  function route(name){
    body.toggleAttribute('data-j-customer',routes.has(name));
    window.HopeJSound?.route();
  }
  // Only actual changes, never the initial preselected tier, payment or consent.
  function picked(){pulse(7);window.HopeJSound?.cue('pick');}
  document.addEventListener('change',event=>{
    if(event.isTrusted&&event.target.matches('.j-choice-list input:checked'))picked();
  });
  return {route,picked};
})();
