'use strict';
// One audible film in front of a ready checkout. No media request before
// app.js validates this entry. Playback and the optional UI sounds are separate.
window.HopeDaylight=(()=>{
  let current=null;
  function start(){
    if(current)return;
    const root=document.getElementById('daylight-template')?.content?.firstElementChild?.cloneNode(true);
    if(!root)return;
    const shell=document.querySelector('.shell'),video=root.querySelector('video');
    const toggle=root.querySelector('#daylight-toggle'),label=toggle.querySelector('span');
    const skip=root.querySelector('#daylight-skip'),bar=root.querySelector('progress');
    let timer,attempt=0,wanted=false;
    function finish(){
      if(current!==finish)return;
      current=null;wanted=false;++attempt;clearTimeout(timer);
      document.removeEventListener('visibilitychange',visibility);
      document.body.classList.remove('in-daylight');
      shell.inert=false;
      root.remove();
      video.pause();video.removeAttribute('src');video.load();
    }
    function leave(){
      finish();
      const title=document.getElementById('j-headline');
      title.tabIndex=-1;title.focus({preventScroll:true});
      if(!matchMedia('(prefers-reduced-motion: reduce)').matches)
        shell.animate?.([{opacity:.28},{opacity:1}],{duration:310,easing:'ease-out'});
    }
    function watch(){
      clearTimeout(timer);
      if(wanted)timer=setTimeout(finish,6000);
    }
    function prompt(){
      if(current!==finish)return;
      wanted=false;++attempt;clearTimeout(timer);
      video.pause();
      label.textContent=video.currentTime>0?'继续播放':'有声播放';
      label.hidden=false;
      toggle.setAttribute('aria-label',label.textContent);
    }
    function visibility(){if(document.hidden)prompt();}
    function request(){
      if(document.hidden)return prompt();
      const id=++attempt;
      wanted=true;
      label.hidden=true;
      toggle.setAttribute('aria-label','暂停短片');
      watch();
      // Some WebViews allow play() only in a tap. Never run a muted preview.
      video.defaultMuted=false;video.muted=false;
      try{video.volume=1;}catch{/* Hardware volume is controlled by the phone. */}
      if(video.muted||video.volume===0)return prompt();
      function denied(err){
        if(current!==finish||id!==attempt)return;
        if(video.error||err?.name==='NotSupportedError')return finish();
        prompt();
      }
      try{video.play()?.catch(denied);}catch(e){denied(e);}
    }
    function guard(){
      if(current!==finish||!wanted||document.hidden||video.muted||video.volume===0){
        video.pause();prompt();
      }
    }
    video.onplaying=guard;
    video.onvolumechange=guard;
    video.onpause=()=>{if(wanted&&video.paused&&!video.ended)prompt();};
    video.ontimeupdate=()=>{
      if(!wanted||!(video.duration>0))return;
      const progress=video.currentTime/video.duration;
      if(progress>bar.value)watch();
      bar.value=progress;
    };
    video.onended=()=>{if(current===finish)leave();};
    video.onerror=finish;
    skip.addEventListener('click',leave);
    toggle.addEventListener('click',()=>wanted?prompt():request());
    root.onkeydown=e=>{if(e.key==='Escape')leave();};
    current=finish;
    try{
      document.body.append(root);
      shell.inert=true;
      document.body.classList.add('in-daylight');
      document.addEventListener('visibilitychange',visibility);
      video.poster=video.dataset.cover;
      video.src=video.dataset.film;
      root.tabIndex=-1;root.focus({preventScroll:true});
      request();
    }catch{finish();}
  }
  return {start,close(){current?.();}};
})();
