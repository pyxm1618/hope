'use strict';
// A single, opt-in audio sprite. No account data, storage, media element or
// recording permissions. Nothing in the purchase or reading flow awaits audio.
window.HopeJSound=(()=>{
  const Context=window.AudioContext||window.webkitAudioContext;
  if(!Context)return;
  const url=(window.HopePublicAsset||((url)=>url))(new URL('assets/hope.mp3',document.currentScript.src).href);
  // [first sample, length] in the 44.1 kHz master. decodeAudioData resamples
  // to the device rate, so pass seconds, never decoded sample positions.
  const cuts={
    listen:[0,54243],
    pick:[57551,7276],
    sheet:[68135,11466],
    ribbon:[82909,14553],
    stamp:[100770,16758],
    seal:[120836,72765],
    invite:[196909,79380],
    arrival:[279597,69678],
    read:[352583,120393],
  };
  const customer=()=>document.body.hasAttribute('data-j-customer')&&!document.hidden;
  let context,buffer,pending,voice,serial=0,beat=0,lastPick=-Infinity;
  const labels={off:'开启音效',on:'关闭音效',loading:'加载音效中，点按取消',error:'音效不可用，点按重试'};
  let state='off';
  const icon='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">'+
    '<path d="M3 9h4l5-4v14l-5-4H3Z"/><path class="j-muted" d="m16 10 5 5m0-5-5 5"/>'+
    '<path class="j-playing" d="M15.6 8.8a4.8 4.8 0 0 1 0 6.4M18.3 5.9a8.4 8.4 0 0 1 0 12.2"/></svg>';
  function sync(b){
    b.dataset.sound=state;b.title=labels[state];
    b.setAttribute('aria-label',labels[state]);
    b.querySelector('span').textContent=labels[state];
  }
  function update(value){
    state=value;document.querySelectorAll('.j-sound').forEach(sync);
  }
  function button(compact=false,b=document.createElement('button')){
    b.type='button';b.classList.add('j-sound');
    if(compact)b.classList.add('j-sound-small');
    b.innerHTML=icon+'<span></span>';b.hidden=false;
    sync(b);
    // Open or resume the context in the actual user activation, including iOS.
    b.addEventListener('click',e=>{if(e.isTrusted&&customer())toggle();});
    return b;
  }
  function quiet(){
    const old=voice;voice=null;
    if(!old)return;
    try{
      const t=old.src.context.currentTime;
      old.gain.gain.cancelScheduledValues(t);
      old.gain.gain.setTargetAtTime(0,t,.004);
      old.src.stop(t+.022);
    }catch{/* It may already be over. */}
  }
  function off(value='off'){
    ++serial;quiet();
    if(pending){clearTimeout(pending.timer);pending.abort.abort();pending=null;}
    const old=context;context=null;
    try{old?.close()?.catch(()=>{});}catch{/* A WebView may have released it. */}
    update(value);
  }
  function cue(key){
    if(state==='loading'){++beat;return;}
    if(state!=='on'||!customer()||context?.state!=='running'||!buffer||
       !Object.prototype.hasOwnProperty.call(cuts,key))return;
    const now=performance.now();
    if(key==='pick'&&now-lastPick<105)return;
    if(key==='pick')lastPick=now;
    const [start,length]=cuts[key];
    try{
      const src=context.createBufferSource(),gain=context.createGain();
      src.buffer=buffer;src.connect(gain);gain.connect(context.destination);
      src.onended=()=>{
        if(voice?.src===src)voice=null;
        src.disconnect();gain.disconnect();
      };
      quiet();
      src.start(context.currentTime,start/44100,length/44100);
      voice={src,gain};
    }catch{off('error');}
  }
  async function toggle(){
    if(context){off();return;}
    const attempt=++serial,route=beat,pressed=performance.now();
    update('loading');
    try{
      const ctx=context=new Context();
      const abort=new AbortController();
      pending={abort,timer:setTimeout(()=>{if(attempt===serial)off('error');},8000)};
      const start=ctx.resume();
      const decode=async()=>{
        if(buffer)return buffer;
        const res=await fetch(url,{credentials:'omit',referrerPolicy:'no-referrer',signal:abort.signal});
        if(!res.ok)throw Error();
        const data=await res.arrayBuffer();
        return new Promise((resolve,reject)=>{
          // Older WebKit uses callbacks. Chromium may additionally return a
          // rejecting promise for corrupt data. Observe both error channels.
          ctx.decodeAudioData(data,resolve,reject)?.then(resolve,reject);
        });
      };
      const [,bank]=await Promise.all([start,decode()]);
      if(attempt!==serial)return;
      if(!customer()||ctx.state!=='running'){off();return;}
      if(bank.duration<(cuts.read[0]+cuts.read[1])/44100)throw Error();
      clearTimeout(pending.timer);pending=null;
      buffer=bank;update('on');
      // No delayed replay of a tap, seal or invitation while the bank loaded.
      if(route===beat&&performance.now()-pressed<1500)cue('listen');
    }catch{if(attempt===serial)off('error');}
  }
  function route(){
    ++beat;quiet();
    if(!customer())off();
  }
  function hide(){
    if(state==='loading'){off();return;}
    quiet();
  }
  const brand=document.querySelector('#j-front .brand');
  if(brand)brand.append(button(true));
  const invite=document.getElementById('btn-unbox-sound');
  if(invite)button(false,invite);
  document.querySelector('#j-navigation .topbar')?.append(button());
  window.addEventListener('pagehide',()=>off());
  document.addEventListener('visibilitychange',()=>{if(document.hidden)hide();});
  // Observe before mobile.js consumes a bound button's document click.
  window.addEventListener('click',e=>{
    if(e.target.closest?.('#btn-pay,#j-confirm')){route();return;}
    if(!e.isTrusted||!customer()||state!=='on'||e.target.closest?.('.j-sound'))return;
    // Some embedded browsers suspend audio while a native sheet is on top.
    if(['interrupted','suspended'].includes(context?.state)){
      try{context.resume()?.catch(()=>{});}catch{/* No late playback. */}
    }
  },true);
  return {button,route,off,cue};
})();
