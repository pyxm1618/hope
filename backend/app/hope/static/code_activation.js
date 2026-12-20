'use strict';
(async () => {
  const get = id => document.getElementById(id);
  const incoming = location.hash.slice(1);
  let token = incoming;
  try {
    if (incoming) sessionStorage.setItem('hopeActivationInvite', incoming);
    else token = sessionStorage.getItem('hopeActivationInvite') || '';
  } catch (_) { /* A signed-in browser can still use a fragment. */ }
  history.replaceState(null, '', location.pathname);
  if (!token) { get('status').textContent = '请重新打开项目方私发的邀请。'; return; }
  try {
    const session = await fetch('/api/hope/session', {cache:'no-store'});
    if (session.status === 401) { get('signin').hidden = false; return; }
    if (!session.ok) throw new Error('暂时无法读取微信授权。');
    const {csrf} = await session.json();
    async function poll() {
      try {
        const r=await fetch('/api/hope/vendor/activation/status',{
          method:'POST',cache:'no-store',headers:{'Content-Type':'application/json','X-Hope-CSRF':csrf},
          body:JSON.stringify({token,agreed:true})
        });
        if(!r.ok)return;
        const {state}=await r.json();
        if(state==='BOUND' || state==='EXPIRED'){
          get('status').textContent=state==='BOUND'?'已通过核验，可以前往摊主工作台。':'邀请已失效，请联系项目方。';
          get('apply').hidden=true;
          try {sessionStorage.removeItem('hopeActivationInvite');} catch(_){}
        } else if(state==='REVIEW'){
          get('status').textContent='正在核对微信收款关系。核对完成前不会开放推广。';
        }
      } catch (_) { /* Preserve the last verified status. */ }
    }
    let interval;
    function watch(){
      clearInterval(interval);
      if(!document.hidden){poll();interval=setInterval(poll,10000);}
    }
    document.addEventListener('visibilitychange',watch);
    window.addEventListener('pagehide',()=>clearInterval(interval));
    watch();
    const detail=await fetch('/api/hope/vendor/activation/preview',{
      method:'POST',cache:'no-store',headers:{'Content-Type':'application/json','X-Hope-CSRF':csrf},
      body:JSON.stringify({token,agreed:false})
    });
    if(detail.ok){
      const d=await detail.json();
      get('stall').textContent='核对摊位：'+d.delivery_name+' · '+d.code;
      get('apply').disabled=false;
    } else {
      get('stall').textContent='邀请不能用于新申请。已提交的申请仍可查看状态。';
      return;
    }
    get('apply').onclick = async () => {
      if (!get('agree').checked) { get('status').textContent = '须先同意分账登记。'; return; }
      get('apply').disabled = true;
      try {
        const resp = await fetch('/api/hope/vendor/activation/apply', {
          method:'POST', cache:'no-store', headers:{'Content-Type':'application/json','X-Hope-CSRF':csrf},
          body:JSON.stringify({token, agreed:true})
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || '申请失败');
        get('status').textContent = '码 ' + data.code + '：仅向项目方提供核对码 ' + data.short_code;
        watch();
      } catch (e) { get('status').textContent = e.message; }
      finally { get('apply').disabled = false; }
    };
  } catch (e) { get('status').textContent = e.message; }
})();
