'use strict';
// Render only inert, same-origin artwork; this module neither reads app data nor handles actions.
(() => {
  const sprite=(window.HopePublicAsset||((url)=>url))(new URL('assets/marks.svg',document.currentScript.src).href);
  const ns='http://www.w3.org/2000/svg';
  const mark=name=>{const i=document.createElement('i');i.dataset.icon=name;return i;};
  function decorate(el){
    if(el.matches('i[data-icon]')){
      if(el.firstElementChild || !/^[a-z0-9_-]+$/.test(el.dataset.icon))return;
      const svg=document.createElementNS(ns,'svg'),use=document.createElementNS(ns,'use');
      el.setAttribute('aria-hidden','true');use.setAttribute('href',sprite+'#mark-'+el.dataset.icon);
      svg.append(use);el.append(svg);return;
    }
    if(!el.closest('.j-screen'))return;
    if(el.matches('.paper')&&!el.querySelector(':scope > .frame')){
      const frame=document.createElement('div');frame.className='frame';frame.setAttribute('aria-hidden','true');
      for(let n=0;n<4;n++)frame.append(mark('leaf'));el.prepend(frame);
    }
    if(el.matches('.ornament')&&!el.querySelector(':scope > i[data-icon="branch"]')){
      const text=document.createElement('span');text.append(...el.childNodes);el.append(mark('branch'),text,mark('branch'));
    }
  }
  function scan(n){if(n.nodeType!==1)return;decorate(n);n.querySelectorAll('.paper,.ornament,i[data-icon]').forEach(decorate);}
  new MutationObserver(changes=>{for(const c of changes)for(const n of c.addedNodes)scan(n);})
    .observe(document.body,{subtree:true,childList:true});
  scan(document.body);
})();
