'use strict';
// Read the same public HTML in place. Do not navigate away from an order, draft or invitation.
(() => {
  function legalLinks(edition){
    const choices={'purchase-v5':'用户协议','purchase-v4':'原单规则','purchase-v3':'原单规则','vendor-v1':'摊主推广协议'};
    const links=document.createElement('div');links.className='legal-row';
    function add(text,url){
      const item=document.createElement('a');item.href=url;item.textContent=text;
      item.dataset.legal='';links.append(item);
    }
    if(Object.prototype.hasOwnProperty.call(choices,edition))add(choices[edition],'/h5/legal/'+edition);
    add('隐私政策','/h5/privacy');add('主体信息','/h5/legal/operator');
    return links;
  }
  window.HopeLegal=Object.freeze({links:legalLinks});
  const active=new Set();
  function dismissAll(){for(const d of [...active].reverse())d.closeReading();}
  window.addEventListener('pagehide',dismissAll);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)dismissAll();});
  document.addEventListener('click',async event=>{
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
    active.add(dialog);
    dialog.oncancel=e=>{e.preventDefault();close();};
    dialog.querySelector('button').onclick=close;
    document.body.append(dialog);
    if(native)dialog.showModal();
    else{
      if(parent)parent.inert=true;
      dialog.setAttribute('open','');dialog.setAttribute('role','dialog');dialog.setAttribute('aria-modal','true');
      dialog.classList.add('legal-fallback');
      dialog.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();close();}};
    }
    document.documentElement.classList.add('hope-dialog-open');
    title.focus({preventScroll:true});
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
      retry.onclick=()=>{close();link.click();};
      body.replaceChildren('暂时无法打开，请检查网络后重试。',retry);
    }
  });
})();
