'use strict';
(async () => {
  const $=id=>document.getElementById(id);
  const storageKey='hopeActivationInvite';
  const termsVersion=document.querySelector('[name="hope-vendor-terms"]')?.content;
  const valid=t=>typeof t==='string'&&/^[A-Za-z0-9_-]{8,96}$/.test(t);
  let token=location.hash.slice(1), csrf='', timer=0, revision=0, busy=false, done=false, parked=false;
  let short='', stall='', reason='',expiresAt=0,expiryTimer=0;
  const showCode=()=>{const el=$('private-code');el.textContent=short&&performance.now()<expiresAt?'仅向项目方提供核对码：'+short:'';el.hidden=!el.textContent;};
  function armExpiry(d){
    clearTimeout(expiryTimer);
    const life=Date.parse(d.expires_at)-(d.server_now?Date.parse(d.server_now):Date.now());
    if(!Number.isFinite(life))throw Error('无法确认邀请有效期，请重试。');
    expiresAt=performance.now()+Math.max(0,life);
    if(life<=0){finish('邀请已失效，请联系项目方重新发起。');return;}
    $('activation-expiry').textContent='邀请有效至 '+new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'short'}).format(new Date(d.expires_at))+'（北京时间）';
    $('activation-expiry').hidden=false;
    expiryTimer=setTimeout(()=>{short='';showCode();refresh();},Math.min(life,2147483647));
  }

  history.replaceState(null,'',location.pathname);
  // Discard credentials left by older clients. The signed, five-minute
  // HttpOnly OAuth flow is the only authority for the authorization round trip.
  function clearStorage(){try{sessionStorage.removeItem(storageKey);}catch(_){}}
  clearStorage();
  if(!valid(token))token='';
  let handoffBusy=false, failures=0;
  async function login(){
    if(handoffBusy||!token||done||parked)return;
    const id=++revision;handoffBusy=true;clearTimeout(timer);
    try{
      const r=await fetch('/h5/activate/login',{method:'POST',cache:'no-store',credentials:'same-origin',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({token,agreed:true,terms_version:termsVersion})});
      if(r.status===404){if(active(id))finish('邀请已失效，请联系项目方重新发起。');return;}
      if(r.status===409){if(active(id))finish('推广协议已更新，请重新打开私密邀请并核对。');return;}
      if(!r.ok)throw Error('暂时无法开始微信授权，请重试。');
      const data=await r.json();
      if(!active(id)){handoffBusy=false;return;}
      const url=new URL(data.authorization_url,location.origin);
      if(!(url.origin===location.origin&&url.pathname==='/h5/oauth/callback')&&
         !(url.origin==='https://open.weixin.qq.com'&&url.pathname==='/connect/oauth2/authorize'))throw Error('授权地址不可用。');
      location.replace(url.href);
    }catch(e){
      handoffBusy=false;
      if(active(id)){$('status').textContent=e.message||'暂时无法开始微信授权，请重试。';$('apply').disabled=false;}
    }
  }
  function clearPrivate(){
    $('private-code').textContent='';$('private-code').hidden=true;
    $('status').textContent='';$('stall').textContent='';$('stall-name').textContent='核对摊位信息';
    $('activation-expiry').textContent='';$('activation-expiry').hidden=true;
    $('agree').checked=false;$('consent').hidden=true;$('apply').disabled=true;$('apply').hidden=true;
  }
  function finish(msg){
    ++revision;done=true;clearTimeout(expiryTimer);clearTimeout(timer);short='';stall='';csrf='';token='';clearStorage();clearPrivate();
    $('apply').hidden=true;$('retry').hidden=true;$('status').textContent=msg;
    $('activation-back').replaceChildren('前往摊主工作台');
    const mark=document.createElement('i');mark.dataset.icon='right';mark.setAttribute('aria-hidden','true');$('activation-back').append(mark);
  }
  async function session(id){
    const r=await fetch('/api/hope/session',{cache:'no-store',credentials:'same-origin'});
    if(!active(id))return false;
    if(r.status===401||r.status===403){
      if(csrf)finish('微信会话已失效，请重新打开项目方给你的私密邀请。');
      return false;
    }
    if(!r.ok)throw Error('暂时无法核对微信身份，请重试。');
    const fresh=await r.json();
    if(!active(id))return false;
    if(csrf && fresh.csrf!==csrf){finish('微信身份或入口已更换，已清除旧资料。请重新打开私密邀请。');return false;}
    csrf=fresh.csrf;return true;
  }
  async function post(id,part,agreed){
    const r=await fetch('/api/hope/vendor/activation/'+part,{method:'POST',cache:'no-store',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-Hope-CSRF':csrf},body:JSON.stringify({token,agreed,terms_version:termsVersion})});
    if(!active(id))throw Error('');
    if(r.status===401||r.status===403){finish('微信身份已失效，请重新打开项目方私发的邀请。');throw Error('');}
    return r;
  }
  function active(id){return !done && !parked && !document.hidden && id===revision;}
  async function refresh(){
    clearTimeout(timer);
    if(done||parked||document.hidden||busy||handoffBusy)return;
    const id=++revision;
    try{
      const signedIn=await session(id);
      if(!active(id))return;
      if(!signedIn){
        const preview=await fetch('/h5/activate',{method:'POST',cache:'no-store',credentials:'same-origin',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({token})});
        if(!active(id))return;
        if(preview.status===404){finish('邀请已失效，请联系项目方重新发起。');return;}
        if(!preview.ok)throw Error('暂时无法核对摊位，请重试。');
        const d=await preview.json();if(!active(id))return;
        armExpiry(d);if(done)return;
        $('stall-name').textContent='摊位 '+d.label;
        $('status').textContent='同意后将通过微信登录，返回这里出示核对码。';
        $('consent').hidden=false;$('apply').hidden=false;$('apply').disabled=false;
        $('apply').textContent='同意分账并微信登录';
        return;
      }
      const r=await post(id,'status',true);if(!active(id))return;
      if(!r.ok && r.status!==404)throw Error('状态查询未完成，请重试。');
      const state=r.ok?(await r.json()).state:null;
      if(!active(id))return;
      if(state==='BOUND'){finish('已通过核验，可以前往摊主工作台。');return;}
      if(state==='EXPIRED'){finish('邀请已失效，请联系项目方重新发起。');return;}
      if(state==='REVIEW'){
        short='';showCode();$('apply').disabled=true;$('apply').hidden=true;$('consent').hidden=true;
        $('status').textContent='正在核对微信收款关系，核验完成前不能推广。';
      }else{
        const preview=await post(id,'preview',false);if(!active(id))return;
        if(preview.status===404){finish('当前邀请已过期或不可使用，请联系项目方。');return;}
        if(!preview.ok)throw Error('暂时无法核对摊位，请重试。');
        const d=await preview.json();if(!active(id))return;
        stall=d.delivery_name;
        $('stall-name').textContent=stall||'摊位名称未填写';
        $('stall').textContent='顾客码 · '+d.code;
        if(d.expires_at){armExpiry(d);if(done)return;}
        $('consent').hidden=false;$('apply').hidden=false;$('apply').disabled=false;
        $('apply').textContent=state==='PENDING'?'再次查看我的核对码':'同意分账，出示核对码';
        if(!state&&d.resume===true&&termsVersion&&d.resume_terms_version===termsVersion&&!resumed){
          resumed=true;
          return submit();
        }
        showCode();$('status').textContent=short?'请勿公开此码。':state==='PENDING'?'已申请，请查看本人核对码并交给项目方。':reason;
      }
      failures=0;$('retry').hidden=false;
    }catch(e){if(active(id)){failures=Math.min(4,failures+1);$('status').textContent=e.message||'网络未确认，请重试。';$('retry').hidden=false;}}
    finally{if(active(id))timer=setTimeout(refresh,Math.min(120000,10000*2**failures));}
  }
  let resumed=false;
  $('apply').onclick=()=>{
    if(done||parked||busy||handoffBusy||!token)return;
    if(!$('agree').checked){$('status').textContent='请先核对摊位并同意收款登记。';return;}
    if(!csrf){$('apply').disabled=true;return login();}
    return submit();
  };
  async function submit(){
    busy=true;clearTimeout(timer);const id=++revision;$('apply').disabled=true;
    try{
      const r=await post(id,'apply',true), d=await r.json();
      if(!active(id))return;
      if(!r.ok)throw Error(d.detail||'申请暂未确认，请刷新状态。');
      if(d.expires_at){armExpiry(d);if(done)return;}
      short=d.short_code;reason='';showCode();$('status').textContent='请勿公开此码。';
    }catch(e){if(active(id))reason=e.message||'申请结果未确认，请先查询状态。';}
    finally{busy=false;if(!done&&!document.hidden)refresh();}
  }
  $('retry').onclick=refresh;
  document.addEventListener('visibilitychange',()=>{
    clearTimeout(timer);++revision;
    if(document.hidden){handoffBusy=false;clearPrivate();}else refresh();
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden){short='';showCode();}});
  window.addEventListener('pagehide',()=>{parked=true;clearTimeout(expiryTimer);clearTimeout(timer);++revision;clearPrivate();short='';stall='';reason='';token='';csrf='';clearStorage();});
  window.addEventListener('pageshow',e=>{if(e.persisted){parked=false;finish('请重新打开项目方私发的邀请。');}});
  if(!token){finish('请重新打开项目方私发的邀请。');return;}
  await refresh();
})();
