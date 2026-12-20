'use strict';
(async () => {
  const $=id=>document.getElementById(id);
  const storageKey='hopeActivationInvite';
  let token=location.hash.slice(1), csrf='', timer=0, revision=0, busy=false, done=false;
  let short='', stall='', reason='';
  try{
    if(token)sessionStorage.setItem(storageKey,token);
    else token=sessionStorage.getItem(storageKey)||'';
  }catch(_){}
  history.replaceState(null,'',location.pathname);
  function clearStorage(){try{sessionStorage.removeItem(storageKey);}catch(_){}}
  function clearPrivate(){
    $('status').textContent='';$('stall').textContent='';$('stall-name').textContent='核对摊位信息';
    $('activation-expiry').textContent='';$('activation-expiry').hidden=true;
    $('agree').checked=false;$('consent').hidden=true;$('apply').disabled=true;$('apply').hidden=true;
  }
  function finish(msg,changed=false){
    ++revision;done=true;clearTimeout(timer);short='';stall='';csrf='';token='';clearStorage();clearPrivate();
    $('apply').hidden=true;$('retry').hidden=true;$('status').textContent=msg;
    if(changed)$('signin').hidden=true;
    $('activation-back').textContent='前往摊主工作台';
  }
  async function session(){
    const r=await fetch('/api/hope/session',{cache:'no-store',credentials:'same-origin'});
    if(r.status===401){
      if(csrf)finish('微信会话已失效，请重新打开项目方给你的私密邀请。',true);
      else{$('signin').hidden=false;$('status').textContent='授权后再核对摊位、决定是否同意登记。';}
      return false;
    }
    if(!r.ok)throw Error('暂时无法核对微信身份，请重试。');
    const fresh=await r.json();
    if(csrf && fresh.csrf!==csrf){finish('微信身份或入口已更换，已清除旧资料。请重新打开私密邀请。',true);return false;}
    csrf=fresh.csrf;return true;
  }
  async function post(part,agreed){
    const r=await fetch('/api/hope/vendor/activation/'+part,{method:'POST',cache:'no-store',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-Hope-CSRF':csrf},body:JSON.stringify({token,agreed})});
    if(r.status===401||r.status===403){finish('微信身份已失效，请重新打开项目方私发的邀请。',true);throw Error('');}
    return r;
  }
  function active(id){return !done && !document.hidden && id===revision;}
  async function refresh(){
    clearTimeout(timer);
    if(done||document.hidden||busy)return;
    const id=++revision;
    try{
      if(!await session()||!active(id))return;
      $('signin').hidden=true;
      const r=await post('status',true);if(!active(id))return;
      if(!r.ok && r.status!==404)throw Error('状态查询未完成，请重试。');
      const state=r.ok?(await r.json()).state:null;
      if(!active(id))return;
      if(state==='BOUND'){finish('已通过核验，可以前往摊主工作台。');return;}
      if(state==='EXPIRED'){finish('邀请已失效，请联系项目方重新发起。');return;}
      if(state==='REVIEW'){
        short='';$('apply').disabled=true;$('apply').hidden=true;$('consent').hidden=true;
        $('status').textContent='正在核对微信收款关系，核验完成前不能推广。';
      }else{
        const preview=await post('preview',false);if(!active(id))return;
        if(preview.status===404){finish('当前邀请已过期或不可使用，请联系项目方。');return;}
        if(!preview.ok)throw Error('暂时无法核对摊位，请重试。');
        const d=await preview.json();if(!active(id))return;
        stall=d.delivery_name;
        $('stall-name').textContent=stall||'摊位名称未填写';
        $('stall').textContent='顾客码 · '+d.code;
        if(d.expires_at){
          $('activation-expiry').textContent='邀请有效至 '+new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'short'}).format(new Date(d.expires_at))+'（北京时间）';
          $('activation-expiry').hidden=false;
        }
        $('consent').hidden=false;$('apply').hidden=false;$('apply').disabled=false;
        $('apply').textContent=state==='PENDING'?'再次查看我的核对码':'同意规则，出示核对码';
        $('status').textContent=short?'仅向项目方提供核对码：'+short:state==='PENDING'?'已申请，请查看本人核对码并交给项目方。':reason;
      }
      $('retry').hidden=false;
    }catch(e){if(active(id)){$('status').textContent=e.message||'网络未确认，请重试。';$('retry').hidden=false;}}
    finally{if(active(id))timer=setTimeout(refresh,10000);}
  }
  $('apply').onclick=async()=>{
    if(done||busy||!csrf)return;
    if(!$('agree').checked){$('status').textContent='请先核对摊位并同意收款登记。';return;}
    busy=true;clearTimeout(timer);const id=++revision;$('apply').disabled=true;
    try{
      const r=await post('apply',true), d=await r.json();
      if(!active(id))return;
      if(!r.ok)throw Error(d.detail||'申请暂未确认，请刷新状态。');
      short=d.short_code;reason='';$('status').textContent='仅向项目方提供核对码：'+short;
    }catch(e){if(active(id))reason=e.message||'申请结果未确认，请先查询状态。';}
    finally{busy=false;if(!done&&!document.hidden)refresh();}
  };
  $('retry').onclick=refresh;
  document.addEventListener('visibilitychange',()=>{
    clearTimeout(timer);++revision;
    if(document.hidden)clearPrivate();else refresh();
  });
  window.addEventListener('pagehide',()=>{clearTimeout(timer);++revision;clearPrivate();short='';});
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
  if(!token){finish('请重新打开项目方私发的邀请。');return;}
  await refresh();
})();
