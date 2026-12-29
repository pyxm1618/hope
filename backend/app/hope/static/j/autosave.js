'use strict';
// One in-flight revision per editor. Capture each edit before an input can unmount.
window.HopeAutosave=(()=>{
  const active=new Set();
  function create(current,write,report){
    let timer,queued,running,inFlight,closed=false;
    const live=()=>!closed&&current();
    function change(value){
      if(!live())return;
      queued=value;
      report('保存中…');
      clearTimeout(timer);
      timer=setTimeout(flush,550);
    }
    async function drain(previous){
      while(queued&&live()){
        const edit=queued;queued=null;
        inFlight=edit;
        try{await write(edit,previous);}
        catch(error){
          if(!live())return false;
          queued=queued||edit;
          clearTimeout(timer);
          if(error.status===409)report('版本已变');
          else report(error.message.startsWith('请缩短')?error.message:'未保存',flush);
          return false;
        }finally{inFlight=null;}
      }
      if(live())report('已保存');
      return live();
    }
    function flush(){
      clearTimeout(timer);
      if(running)return running;
      if(!queued||!live())return Promise.resolve(live());
      running=drain().finally(()=>{running=null;});
      return running;
    }
    function onHide(){
      // pagehide cannot wait for a receipt. Dispatch before stop() clears the editor.
      clearTimeout(timer);
      if(queued&&live())return drain(inFlight);
    }
    function bind(fields,read){
      for(const el of fields){
        let composing=false;
        el.addEventListener('compositionstart',()=>{composing=true;});
        el.addEventListener('compositionend',()=>{composing=false;change(read());});
        el.addEventListener('input',e=>{if(!composing&&!e.isComposing)change(read());});
        el.addEventListener('blur',()=>{if(!composing)flush();});
      }
    }
    const editor={flush,onHide};
    active.add(editor);
    return {change,flush,bind,dirty:()=>!!(queued||running),stop:()=>{
      closed=true;clearTimeout(timer);queued=null;active.delete(editor);
    }};
  }
  return {create,flush:()=>{for(const editor of active)editor.flush();},
    pagehide:()=>{for(const editor of active)editor.onHide();}};
})();
