'use strict';
// Same-document mobile navigation. Only indexes enter history; form values, identities,
// card tokens and wish text are not copied into new entries or storage.
window.HopeMobile = (() => {
  const $ = id => document.getElementById(id);
  const titles = {checkout:'许愿选购',home:'历史记录',orders:'订单售后',vendor:'我的摊位',
    sent:'邀请记录',studio:'写愿望',invite:'领取邀请',unlock:'到期开封'};
  // WebKit can pan the visual viewport without resizing the layout viewport.
  const viewport=window.visualViewport;
  function fitViewport(){
    const root=document.documentElement;
    root.style.setProperty('--visible-height',viewport.height+'px');
    root.style.setProperty('--visible-top',viewport.offsetTop+'px');
    root.classList.toggle('compact-input',viewport.height<500);
  }
  if(viewport){
    viewport.addEventListener('resize',()=>{
      fitViewport();
      // A keyboard can obscure an already focused field inside a scrolling form.
      if(viewport.height<500)requestAnimationFrame(()=>{
        const input=document.activeElement;
        if(!input?.matches('#input-sheet.hg-dialog #sheet-fields :is(input,textarea)'))return;
        const panel=input.closest('.paper,#sheet-fields');
        const field=input.getBoundingClientRect(),area=panel.getBoundingClientRect();
        if(field.top<area.top||field.bottom>area.bottom)
          panel.scrollTop+=field.top-area.top-(area.height-field.height)/2;
      });
    });
    viewport.addEventListener('scroll',fitViewport);
    fitViewport();
  }
  const entries = new Map();
  let next=0, current=null, restoring=null, cancelSheet=null, serial=0, forgotten=false, headingObserver=null;
  const controls=new WeakSet();
  const active=()=>entries.get(current);
  if('scrollRestoration' in history)history.scrollRestoration='manual';
  // Older embedded WebViews may not implement native <dialog>. Keep the same
  // labelled controls and explicit cancel; do not fall back to blocking prompts.
  let priorFocus=null, overlay=null;
  const fallbackRegions='#page-views,.topbar,#page-feedback';
  const fallbackState=new WeakMap();
  function syncScrollLock(){
    // Keep background controls still while a modal is open.
    document.documentElement.classList.toggle('hope-dialog-open',!!document.querySelector('dialog[open]'));
  }
  function openDialog(d){
    priorFocus=document.activeElement;overlay=d;
    // A direct checkout has no in-app parent to absorb Back from the terms sheet.
    if(d.id==='j-terms'&&!history.state?.hopeTerms)
      history.pushState({...history.state,hopeTerms:true},'');
    if(d.id==='j-group'||d.querySelector('.j-choice-list'))window.HopeJSound?.cue('sheet');
    if(typeof d.showModal==='function'){if(!d.open)d.showModal();d.addEventListener('close',syncScrollLock,{once:true});syncScrollLock();return;}
    const regions=[...document.querySelectorAll(fallbackRegions)];
    const containingRegion=regions.find(region=>region.contains(d));
    let home=null;
    if(containingRegion){
      // A fallback modal inside an inert page cannot receive focus or pointer events.
      // Suspend it beside that page until close, then restore its original position.
      home=document.createComment('fallback dialog');
      d.before(home);containingRegion.after(d);
    }
    fallbackState.set(d,{home,regions:regions.map(region=>[region,region.inert])});
    d.classList.add('fallback-sheet');d.setAttribute('open','');d.setAttribute('role','dialog');d.setAttribute('aria-modal','true');
    document.body.classList.add('has-fallback-sheet');syncScrollLock();
    for(const region of regions)region.inert=true;
    (d.querySelector('input,textarea,button')||d).focus();
  }
  function closeDialog(d){
    if(!d || (!d.open && !d.hasAttribute('open')))return;
    if(d.id==='j-terms'&&history.state?.hopeTerms&&!history.state.hopeReader&&!document.hidden)history.back();
    if(typeof d.close==='function')d.close();else d.removeAttribute('open');
    if(d.classList.contains('fallback-sheet')){
      d.classList.remove('fallback-sheet');document.body.classList.remove('has-fallback-sheet');
      const state=fallbackState.get(d);
      if(state){
        for(const [region,wasInert] of state.regions)region.inert=wasInert;
        state.home?.replaceWith(d);fallbackState.delete(d);
      }
    }
    syncScrollLock();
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
  function focusViewHeading(name){
    headingObserver?.disconnect();
    const focus=$('mobile-route-focus');focus.textContent=titles[name]||'时光存折';
    focus.focus({preventScroll:true});
    const host=$('view-'+name), generation=serial;
    if(!host)return;
    let observer;
    const visibleHeading=()=>{
      if(generation!==serial||document.activeElement!==focus){observer.disconnect();return;}
      if(host.hidden||host.hasAttribute('aria-busy'))return;
      const heading=[...host.querySelectorAll('.j-screen > .bar h2,.card > h2')].find(el=>(
        el.getClientRects().length>0&&getComputedStyle(el).visibility==='visible'
      ));
      if(heading){observer.disconnect();heading.tabIndex=-1;heading.focus({preventScroll:true});}
    };
    headingObserver=observer=new MutationObserver(visibleHeading);
    observer.observe(host,{childList:true,subtree:true,attributes:true,attributeFilter:['hidden','aria-busy']});
    requestAnimationFrame(visibleHeading);
  }
  function enter(name, key, reload, replace=false) {
    closeSheet();
    const previous=active()?.name;
    ++serial;
    if(restoring!=null){current=restoring;restoring=null;}
    else if(replace&&active()&&active().key!==key){
      // A completed private-invite landing has become the recipient's own
      // record. Replace that transient entry, avoiding a Back→redirect loop.
      const parent=active().parent;
      history.replaceState({hopePage:current,hopeView:['home','orders','vendor','checkout'].includes(name)?name:'home'},'');
      entries.set(current,{key,name,reload,scroll:0,parent});
    }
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
    document.title=(titles[name]||'愿望')+' · 时光存折';
    for(const el of document.querySelectorAll('nav [data-nav]')){
      const selected=el.dataset.nav===(['studio','sent','unlock'].includes(name)?'home':name);
      if(selected)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');
    }
    $('page-retry').onclick=retry;
    $('page-feedback').hidden=true;
    $('page-wait').hidden=true;
    if(previous!==name)focusViewHeading(name);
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
  // When the calling view has confirmed that its edits may be discarded,
  // restore the actual archive entry (including scoped invite ownership).
  let confirmedExit=null;
  function returnToArchive(fallback){
    const parent=active()?.parent;
    if(parent==null || entries.get(parent)?.name!=='home')return fallback();
    confirmedExit={owner:current,parent};
    history.back();
  }
  function failure(e){
    if(e?.name==='StalePage')return;
    const p=$('page-feedback'); p.hidden=false;
    wait('');p.scrollIntoView({block:'center'});
    $('page-error').textContent=e?.message||'没有收到结果，请检查网络后刷新当前页面。';
  }
  function wait(label){$('page-wait').textContent=label;$('page-wait').hidden=!label;}
  // Native modal semantics keep keyboard focus inside and offer cancel via Escape/back.
  function form(title, fields=[], submit='确认', note='', commit=null, options={}) {
    closeSheet();
    const dlg=$('input-sheet'), form=$('sheet-form'), box=$('sheet-fields');
    const noteEl=$('sheet-note'), submitEl=$('sheet-submit'), cancelEl=$('sheet-cancel');
    $('sheet-title').textContent=title; noteEl.textContent=note;
    submitEl.textContent=submit;cancelEl.hidden=!!options.notice;
    if(commit)noteEl.setAttribute('role','status');
    box.replaceChildren();
    dlg.classList.toggle('j-guide-sheet',active()?.name==='studio');
    const nodes=fields.map((f,index)=>{
      if(f.choices){
        const group=document.createElement('fieldset'),legend=document.createElement('legend');
        group.className='j-choice-list';legend.textContent=f.label;group.append(legend);
        for(const item of f.choices){
          const label=document.createElement('label'),radio=document.createElement('input'),text=document.createElement('span');
          radio.type='radio';radio.name='sheet-choice-'+index;radio.value=item.value;
          radio.required=!!f.required;radio.autocomplete='off';text.textContent=item.label;
          label.append(radio,text);group.append(label);
        }
        box.append(group);return group;
      }
      const label=document.createElement('label'); label.className='field'; label.textContent=f.label;
      const el=document.createElement(f.options?'select':f.long?'textarea':'input');
      if(f.options){
        el.add(new Option('请选择',''));
        for(const {label,value} of f.options)el.add(new Option(label,value));
      }else if(f.long)el.rows=3;
      else el.type=f.type||'text';
      el.required=!!f.required;
      el.value=f.value||''; el.autocomplete=f.autocomplete||'off';
      if(f.mode)el.inputMode=f.mode;
      if(f.pattern)el.pattern=f.pattern;
      if(!f.options&&!f.pattern&&(f.long||el.type==='text'))window.HopeText.bind(el,f.max||80);
      else if(!f.options)el.maxLength=f.max||80;
      label.append(el);box.append(label);return el;
    });
    const restoreTask=options.task?window.HopeControls.task(form,cancelEl):null;
    const generation=serial;
    return new Promise(resolve=>{
      let finished=false, pending=false;
      const values=(raw=false)=>nodes.map(n=>n.tagName==='FIELDSET'
        ? (n.querySelector('input:checked')?.value||'') : raw?n.value:window.HopeText.trim(n.value));
      function finish(result){
        if(finished)return;
        finished=true;cancelSheet=null;restoreTask?.();
        form.removeAttribute('data-discard');form.onsubmit=null;dlg.oncancel=null;
        cancelEl.onclick=null;
        submitEl.disabled=cancelEl.disabled=false;cancelEl.hidden=false;
        form.removeAttribute('aria-busy');noteEl.removeAttribute('role');
        closeDialog(dlg);dlg.classList.remove('j-guide-sheet');
        box.replaceChildren();$('sheet-note').textContent='';$('sheet-title').textContent='';
        resolve(generation===serial?result:null);
      }
      cancelSheet=()=>finish(null);
      const back=async()=>{
        if(pending||finished)return;
        if(options.beforeBack&&!await options.beforeBack()){
          if(finished)return;
          if(!form.hasAttribute('data-discard')){
            form.setAttribute('data-discard','');
            noteEl.textContent='未能保存。点下方按钮重试，或再次返回放弃未保存的改动。';return;
          }
        }
        if(!pending&&!finished){options.onBack?.(values(true));finish(null);}
      };
      cancelEl.onclick=back;
      dlg.oncancel=e=>{e.preventDefault();back();};
      form.onsubmit=async e=>{
        e.preventDefault();
        if(pending||finished)return;
        nodes.forEach(window.HopeText.validate);
        if(!form.reportValidity())return;
        const data=values();
        if(!commit){finish(data);return;}
        pending=true;
        // Keep the privacy confirmation visible while the selected-recipient
        // share is committing; do not present a dismissal as a cancellation.
        submitEl.disabled=cancelEl.disabled=true;
        noteEl.textContent='正在提交，正在等待确认。';
        try{await commit(data);finish(data);}
        catch(err){
          if(finished)return;
          noteEl.textContent=err.message||'未收到确认，请重试。';
          pending=false;submitEl.disabled=cancelEl.disabled=false;submitEl.focus();
        }
      };
      openDialog(dlg);
      (nodes[0]?.querySelector('input')||nodes[0]||(options.notice?submitEl:cancelEl)).focus();
    });
  }

  // Consume a hardware Back on the topmost in-app layer before leaving
  // its owner. Never create history entries for form data or external URLs.
  window.addEventListener('popstate',e=>{
    const destination=e.state?.hopePage;
    // Reader-only history traversal must not reload the underlying checkout.
    if(destination===current){
      if(overlay?.id==='j-terms'&&!e.state?.hopeTerms)overlay.dispatchEvent(new Event('cancel',{cancelable:true}));
      return;
    }
    const approved=confirmedExit?.owner===current && confirmedExit.parent===destination;
    confirmedExit=null;
    if(!approved && !forgotten && active() && active().parent!=null && destination===active().parent){
      // A disabled payment prompt cannot be closed by its own cancel handler.
      // Restore the prior view so its navigation cancels any delayed cashier.
      const paying=active().name==='checkout'&&$('checkout-controls').disabled;
      const d=overlay?.open&&!paying?overlay:null;
      const order=active().name==='checkout'&&!$('j-order').hidden&&
        $('pay-result').hidden&&!$('j-edit-order').matches(':disabled');
      const step=document.querySelector('.view:not([hidden]) :is(.ws-ready,.ws-start,.ws-conversation,.journal-page)');
      if(d||order||step){
        const name=active().name;
        history.pushState({hopePage:current,hopeView:['home','orders','vendor','checkout'].includes(name)?name:'home'},'');
        if(d)d.dispatchEvent(new Event('cancel',{cancelable:true}));
        else if(order)$('j-edit-order').click();
        else step.closest('.j-screen').querySelector('.ui-back')?.click();
        return;
      }
    }
    restore(destination);
  });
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
  function forgetHistory(){headingObserver?.disconnect();entries.clear();current=null;restoring=null;forgotten=true;++serial;}
  return {enter,back,returnToArchive,parentView:()=>entries.get(active()?.parent)?.name,forgetHistory,reloadActive:()=>active()?.reload(),form,openDialog,closeDialog,closeSheet,failure,wait,get generation(){return serial;}};
})();
