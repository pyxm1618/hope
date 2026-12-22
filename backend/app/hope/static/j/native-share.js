'use strict';
// Native sharing only complements the QR/clipboard flow. An invitation is
// never sent to the timeline and never stored outside the current page.
window.HopeNativeShare=({browserOrigin,onHint})=>{
  const publicShare={title:'HOPE 跨年愿望',desc:'今晚写下一句愿望，明年今天免费开封。',
    link:new URL('/h5/share',browserOrigin).href};
  let invite=null,bridge=null,valid=()=>false,generation=0;
  function apply(){
    onHint(false);
    const current=++generation,w=bridge;
    if(!w||!valid())return;
    const active=invite;
    try {
      w.updateTimelineShareData?.({...publicShare});
      w.updateAppMessageShareData?.({...publicShare,
        ...(active?{title:'给你的 HOPE 自填邀请',desc:'这是私密邀请，请勿公开转发。',link:active}:{}),
        success:()=>{
          if(current===generation&&valid())onHint(Boolean(active));
          else if(active&&!invite&&w===bridge&&valid())apply();
        }
      });
    } catch(_) { onHint(false); }
  }
  function set(value){
    invite=null;
    if(value){
      try{
        const url=new URL(value,browserOrigin);
        if(url.origin===browserOrigin && /^\/h5\/c\/[A-Za-z0-9_-]{8,96}$/.test(url.pathname)
            && !url.search && !url.hash)invite=url.href;
      }catch(_){/* Untrusted paths never reach the bridge. */}
    }
    apply();
  }
  function bind(newBridge, guard){
    if(!guard())return;
    bridge=newBridge;valid=guard;apply();
  }
  function suspend(){
    // Must run while the old document is still active. Restores public data
    // synchronously through the native command, then invalidates callbacks.
    set(null);bridge=null;valid=()=>false;++generation;
  }
  return Object.freeze({set,bind,suspend});
};
