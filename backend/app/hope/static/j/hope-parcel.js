'use strict';
// Generic artwork only. No recipient data or private content in prefetches.
window.HopeParcel = (() => {
  const art = new URL('assets/velvet/',document.currentScript.src);
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const frames = new Array(40);
  const url = i => window.HopePublicAsset(new URL('box-'+String(i).padStart(2,'0')+'.webp',art).href);
  let loading,active;
  const limited = () => still.matches || navigator.connection?.saveData;
  async function preload(){
    if(limited())return false;
    if(!loading){
      const order = [0,39,...Array.from({length:38},(_,i)=>i+1)];
      let ok=true;
      async function load(){
        while(order.length&&ok&&!limited()){
          const n=order.shift();
          if(frames[n])continue;
          const image=new Image();image.decoding='async';image.fetchPriority='low';image.src=url(n);
          try{await image.decode();frames[n]=image}
          catch{ok=false}
        }
      }
      loading=Promise.all(Array.from({length:4},load)).then(()=>{
        const complete=ok&&!order.length;
        if(!complete)loading=null;
        return complete;
      });
    }
    return loading;
  }
  function cancel(){active?.finish()}
  document.addEventListener('visibilitychange',()=>{if(document.hidden)cancel()});
  window.addEventListener('pagehide',cancel);
  window.addEventListener('resize',cancel);
  still.addEventListener?.('change',cancel);
  const linear=x=>Math.max(0,Math.min(x,1));
  function ease(x){const t=linear(x);return t*t*(3-2*t)}
  function slip(root,name,kind){
    const item=document.createElement('div');
    item.className='parcel-insert '+kind;
    const label=document.createElement('span');label.textContent=name;item.append(label);
    root.append(item);return item;
  }
  async function play({reverse=false,labels=[],source=null,letter=false,valid=()=>true}={}){
    if(limited()||document.hidden||!valid())return;
    cancel();
    const ready=await Promise.race([preload(),new Promise(resolve=>setTimeout(()=>resolve(false),350))]);
    if(!valid()||limited()||document.hidden||!ready)return;
    const host=document.createElement('dialog');
    if(!host.showModal)return;
    host.className='hope-parcel';host.setAttribute('aria-label',reverse?'系上绒带':letter?'拆开来信':'打开愿望');
    host.innerHTML='<div class="parcel-wrap" aria-hidden="true"><div class="parcel-shade"></div><div class="parcel-lift"><img class="parcel-art" alt=""></div><div class="parcel-glow"></div><div class="parcel-inserts"></div><img class="parcel-rim" alt=""></div>'+(reverse?'':'<button type="button">跳过动效</button>');
    const insert=host.querySelector('.parcel-inserts'),box=host.querySelector('.parcel-lift'),picture=host.querySelector('.parcel-art'),edge=host.querySelector('.parcel-rim'),glow=host.querySelector('.parcel-glow');
    const focus=document.activeElement;
    const bounds=source?.getBoundingClientRect();
    const flip=!!source?.closest('.fa-letter:nth-child(even)');
    const marker=reverse?labels.map((l,i)=>slip(insert,l,i?'for-them':'for-me')):[slip(insert,letter?'':'写给自己',letter?'for-letter':'for-me')];
    cancel();edge.src=url(39);picture.src=url(reverse?39:0);
    host.classList.toggle('mirrored',flip);
    host.classList.toggle('sealing',reverse);
    document.body.append(host);
    try{host.showModal()}catch{host.remove();return}
    const full=box.getBoundingClientRect();
    const shift=bounds?[bounds.left+bounds.width/2-full.left-full.width/2,bounds.top+bounds.height/2-full.top-full.height/2,bounds.width/full.width]:[0,72,.74];
    const previous=source?.style.visibility;
    if(source)source.style.visibility='hidden';
    const closeDelay=reverse?(labels.length>1?1430:1040):430;
    return new Promise(resolve=>{
      let start,handle,ended=false,frame=-1;
      const finish=()=>{
        if(ended)return;
        ended=true;cancelAnimationFrame(handle);
        if(source)source.style.visibility=previous;
        if(host.open)host.close();
        host.remove();
        if(active?.finish===finish)active=null;
        if(focus?.isConnected&&valid())focus.focus?.({preventScroll:true});
        resolve();
      };
      active={finish};
      if(!reverse)host.querySelector('button').onclick=finish;
      host.oncancel=finish;
      host.onclose=finish;
      function step(time){
        if(!valid()||document.hidden||!host.open||ended)return finish();
        if(start===undefined)start=time;
        const t=time-start, pull=ease(t/430);
        const lid=linear((t-closeDelay)/1320);
        const number=Math.round(39*(reverse?1-lid:lid));
        if(frame!==number){picture.src=url(number);frame=number}
        const away=ease((t-closeDelay-(reverse?1490:1680))/213);
        const x=shift[0]*(1-pull),y=shift[1]*(1-pull);
        box.style.transform='translate('+x+'px,'+y+'px) scale('+(shift[2]+(1-shift[2])*pull)+')';
        host.style.opacity=String((1-away)*(reverse?ease(t/195):1));
        host.querySelector('.parcel-shade').style.opacity=String(pull*(reverse?1:.88));
        edge.style.opacity=String(number>=36&&pull===1?1:0);
        glow.style.opacity=String(ease((number-14)/7)*(1-ease((number-24)/9))*.83);
        if(reverse){
          marker.forEach((piece,i)=>{
            const progress=linear((t-258-i*405)/755),side=i?1:-1;
            piece.style.opacity=String(ease(progress*4)*(1-ease((progress-.84)/.16)));
            piece.style.transform='translate('+side*(labels.length>1?36:0)*(1-progress)+'%,'+(-187+257*progress)+'%) rotateZ('+(side*11*(1-progress)+4)+'deg) rotateX('+progress*46+'deg) scale('+(1.18-.51*progress)+')';
          });
        }else{
          const v=ease((t-closeDelay-1170)/498);
          marker[0].style.opacity=String(ease(v*3));
          marker[0].style.transform='translateY('+(64-v*175)+'%) rotateX('+(46*(1-v))+'deg) rotateZ(-5deg) scale('+(.57+.77*v+away*.63)+')';
        }
        if(away>=1)return finish();
        handle=requestAnimationFrame(step);
      }
      step(performance.now());
    });
  }
  return {url,preload,play,cancel};
})();
