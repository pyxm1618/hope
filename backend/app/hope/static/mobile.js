'use strict';
// Same-document mobile navigation. Only indexes enter history; form values, identities,
// card tokens and wish text are not copied into new entries or storage.
window.HopeMobile = (() => {
  const $ = id => document.getElementById(id);
  const titles = {checkout:'许愿选购',home:'我的愿望',orders:'订单售后',vendor:'我的摊位',
    sent:'我送出的愿望',studio:'写愿望',invite:'领取邀请',gift:'收礼物',blessing:'留祝福',unlock:'到期开封'};
  const entries = new Map();
  let next=0, current=null, restoring=null, cancelSheet=null, serial=0, forgotten=false;
  const controls=new WeakSet();
  const active=()=>entries.get(current);
  if('scrollRestoration' in history)history.scrollRestoration='manual';
  // Older embedded WebViews may not implement native <dialog>. Keep the same
  // labelled controls and explicit cancel; do not fall back to blocking prompts.
  let priorFocus=null, overlay=null;
  function openDialog(d){
    priorFocus=document.activeElement;overlay=d;
    if(typeof d.showModal==='function'){if(!d.open)d.showModal();return;}
    d.classList.add('fallback-sheet');d.setAttribute('open','');d.setAttribute('role','dialog');d.setAttribute('aria-modal','true');
    document.body.classList.add('has-fallback-sheet');
    for(const region of document.querySelectorAll('#page-views,.topbar,#page-feedback'))region.inert=true;
    (d.querySelector('input,textarea,button')||d).focus();
  }
  function closeDialog(d){
    if(!d || (!d.open && !d.hasAttribute('open')))return;
    if(typeof d.close==='function')d.close();else d.removeAttribute('open');
    if(d.classList.contains('fallback-sheet')){
      d.classList.remove('fallback-sheet');document.body.classList.remove('has-fallback-sheet');
      for(const region of document.querySelectorAll('#page-views,.topbar,#page-feedback'))region.inert=false;
    }
    if(overlay===d){overlay=null;if(priorFocus?.isConnected)priorFocus.focus({preventScroll:true});priorFocus=null;}
  }
  document.addEventListener('keydown',e=>{
    if(!overlay?.classList.contains('fallback-sheet'))return;
    if(e.key==='Escape'){e.preventDefault();overlay.dispatchEvent(new Event('cancel',{cancelable:true}));}
    if(e.key==='Tab'){
      const focus=[...overlay.querySelectorAll('button:not(:disabled),input,textarea,select,a[href]')],last=focus.at(-1);
      if(e.shiftKey && document.activeElement===focus[0]){e.preventDefault();last?.focus();}
      else if(!e.shiftKey && document.activeElement===last){e.preventDefault();focus[0]?.focus();}
    }
  });
  function closeSheet(){if(cancelSheet)cancelSheet();}
  function enter(name, key, reload) {
    closeSheet();
    ++serial;
    if(restoring!=null){current=restoring;restoring=null;}
    else if(!active() || active().key!==key){
      if(active())active().scroll=window.scrollY;
      const old=current;
      current=++next;
      const mark={hopePage:current,hopeView:['home','orders','vendor','checkout'].includes(name)?name:'home'};
      // The app has already replaced any private startup URL.
      // Maintain a constant query/path so native SDK and browser agree on the
      // current signed document URL when the app navigates in place.
      if(old==null)history.replaceState(mark,'');
      else history.pushState(mark,'');
      entries.set(current,{key,name,reload,scroll:0,parent:old});
    }
    active().reload=reload;
    $('mobile-back').hidden=active().parent==null;
    $('screen-title').textContent=titles[name]||'HOPE';
    document.title=(titles[name]||'愿望')+' · HOPE';
    for(const el of document.querySelectorAll('nav [data-nav]')){
      const selected=el.dataset.nav===(['studio','sent','unlock'].includes(name)?'home':name);
      if(selected)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');
    }
    $('page-retry').onclick=retry;
    $('page-feedback').hidden=true;
    $('page-wait').hidden=true;
    $('screen-title').focus({preventScroll:true});
    window.scrollTo(0,0);
  }
  function restore(id) {
    if(forgotten)return;
    const entry=entries.get(id);
    if(!entry)return location.reload();
    if(active())active().scroll=window.scrollY;
    const y=entry.scroll;
    restoring=id;
    Promise.resolve(entry.reload()).then(()=>{if(current===id)window.scrollTo(0,y);}).catch(e=>failure(e));
  }
  function back(){if(active()?.parent!=null)history.back();}
  function failure(e){
    if(e?.name==='StalePage')return;
    const p=$('page-feedback'); p.hidden=false;
    wait('');p.scrollIntoView({block:'center'});
    $('page-error').textContent=e?.message||'没有收到结果，请检查网络后刷新当前页面。';
  }
  function wait(label){$('page-wait').textContent=label;$('page-wait').hidden=!label;}
  // Native modal semantics keep keyboard focus inside and offer cancel via Escape/back.
  function form(title, fields=[], submit='确认', note='') {
    closeSheet();
    const dlg=$('input-sheet'), form=$('sheet-form'), box=$('sheet-fields');
    $('sheet-title').textContent=title; $('sheet-note').textContent=note;
    $('sheet-submit').textContent=submit;
    box.replaceChildren();
    const nodes=fields.map(f=>{
      const label=document.createElement('label'); label.className='field'; label.textContent=f.label;
      const el=document.createElement(f.long?'textarea':'input');
      if(!f.long)el.type=f.type||'text';
      else el.rows=3;
      el.required=!!f.required; el.maxLength=f.max||80;
      el.value=f.value||''; el.autocomplete=f.autocomplete||'off';
      if(f.mode)el.inputMode=f.mode;
      if(f.pattern)el.pattern=f.pattern;
      label.append(el);box.append(label);return el;
    });
    const generation=serial;
    return new Promise(resolve=>{
      let finished=false;
      function finish(result){
        if(finished)return;
        finished=true;cancelSheet=null;
        form.onsubmit=null;dlg.oncancel=null;
        $('sheet-cancel').onclick=null;
        closeDialog(dlg);
        box.replaceChildren();$('sheet-note').textContent='';$('sheet-title').textContent='';
        resolve(generation===serial?result:null);
      }
      cancelSheet=()=>finish(null);
      $('sheet-cancel').onclick=cancelSheet;
      dlg.oncancel=e=>{e.preventDefault();finish(null);};
      form.onsubmit=e=>{e.preventDefault();if(form.reportValidity())finish(nodes.map(n=>n.value.trim()));};
      openDialog(dlg);
      (nodes[0]||$('sheet-cancel')).focus();
    });
  }
  $('mobile-back').onclick=back;
  window.addEventListener('popstate',e=>restore(e.state?.hopePage));
  const retry=()=>active()?.reload().catch(failure);
  $('page-retry').onclick=retry;
  // Each DOM action receives at most one tap while its promise is pending.
  document.addEventListener('click',e=>{
    const b=e.target.closest?.('button');
    if(!b||!b.onclick||b.closest('dialog')||b.matches(':disabled'))return;
    const action=b.onclick;
    e.stopImmediatePropagation();e.preventDefault();
    if(controls.has(b))return;
    controls.add(b);
    Promise.resolve().then(()=>action.call(b,e)).catch(failure).finally(()=>controls.delete(b));
  },true);
  function forgetHistory(){entries.clear();current=null;restoring=null;forgotten=true;++serial;}
  return {enter,back,forgetHistory,reloadActive:()=>active()?.reload(),form,openDialog,closeDialog,closeSheet,failure,wait,get generation(){return serial;}};
})();
