'use strict';
// Read the same public HTML in place. Do not navigate away from an order, draft or invitation.
(() => {
  const active=new Set();
  function dismissTo(depth){
    for(const dialog of [...active].reverse()){
      if(active.size<=depth)break;
      dialog.closeReading();
    }
  }
  // Give each reader its own Back step, even on a direct invitation or checkout.
  // No URLs, credentials or selections are stored in these history entries.
  window.addEventListener('popstate',event=>{
    if(!active.size)return;
    event.stopImmediatePropagation();
    dismissTo(Math.min(active.size-1,event.state?.hopeReader||0));
  },true);
  window.addEventListener('pagehide',()=>dismissTo(0));
  let hiddenDepth=0;
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){
      hiddenDepth=active.size;
      dismissTo(0);
    }else if(hiddenDepth&&history.state?.hopeReader===hiddenDepth){
      history.go(-hiddenDepth);
      hiddenDepth=0;
    }
  });
  document.addEventListener('click',event=>{
    const link=event.target.closest('a[data-legal]');
    if(!link||event.defaultPrevented||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
    const url=new URL(link.href);
    if(url.origin!==location.origin||!/^\/h5\/(privacy|legal\/[a-z0-9-]+)$/.test(url.pathname))return;
    event.preventDefault();
    const dialog=document.createElement('dialog'), wait=new AbortController();
    dialog.className='j-modal legal-reader';
    dialog.innerHTML='<h2 tabindex="-1" autofocus></h2><div class="j-terms-body" tabindex="0"><p role="status">正在读取…</p></div><button class="j-close" type="button">知道了</button>';
    const title=dialog.querySelector('h2'),body=dialog.querySelector('.j-terms-body');
    function heading(text){title.textContent=text;dialog.setAttribute('aria-label',text);}
    heading(link.textContent.replace(/[《》]/g,''));
    const parent=link.closest('dialog,main,.shell')||document.querySelector('main,.shell');
    const native=typeof dialog.showModal==='function';
    const priorInert=parent?.inert;
    function close(){
      if(!active.delete(dialog))return;
      wait.abort();
      if(native)dialog.close();
      else if(parent)parent.inert=priorInert;
      dialog.remove();
      document.documentElement.classList.toggle('hope-dialog-open',!!document.querySelector('dialog[open]'));
      if(link.isConnected&&!document.hidden)link.focus({preventScroll:true});
    }
    dialog.closeReading=close;
    history.pushState({...history.state,hopeReader:active.size+1},'');
    active.add(dialog);
    let closing=false;
    function back(){
      if(closing)return;
      closing=true;
      history.back();
    }
    dialog.oncancel=e=>{e.preventDefault();back();};
    dialog.querySelector('button').onclick=back;
    document.body.append(dialog);
    if(native)dialog.showModal();
    else{
      if(parent)parent.inert=true;
      dialog.setAttribute('open','');dialog.setAttribute('role','dialog');dialog.setAttribute('aria-modal','true');
      dialog.classList.add('legal-fallback');
      dialog.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();e.stopPropagation();back();}};
    }
    document.documentElement.classList.add('hope-dialog-open');
    title.focus({preventScroll:true});
    load();
    async function load(){
      try{
        const response=await fetch(url.pathname,{credentials:'omit',redirect:'error',signal:wait.signal,cache:'no-store'});
        if(!response.ok)throw Error('文件读取失败');
        const page=new DOMParser().parseFromString(await response.text(),'text/html');
        const content=page.querySelector('article .legal-copy'),name=page.querySelector('h1')?.textContent;
        if(!name||!content)throw Error('文件内容不完整');
        if(!active.has(dialog))return;
        heading(name);
        body.replaceChildren(content);body.scrollTop=0;
      }catch(error){
        if(wait.signal.aborted)return;
        const retry=document.createElement('button');retry.type='button';retry.textContent='重试';
        retry.onclick=()=>{retry.disabled=true;load();};
        body.replaceChildren('暂时无法打开，请检查网络后重试。',retry);
      }
    }
  });
})();
