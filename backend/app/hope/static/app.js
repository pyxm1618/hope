'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const mobile=window.HopeMobile, velvet=window.HopeVelvetMotion;
  let friends=window.HopeJFriends;
  const {size:textSize,trim:textTrim}=window.HopeText;
  for(const id of ['ai-input','draft-text'])window.HopeText.bind($(id),500);
  const bjFormatter=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'short'});
  const bjTime=value=>value ? bjFormatter.format(new Date(value))+'（北京时间）' : '待确认';
  const nextYear=date=>window.HopeFolio.nextYear(date);
  const nextAnniversary=date=>window.HopeFolio.nextAnniversary(date);
  const readSmsStatus=async expId=>{
    const data=await api('/api/hope/wishes/mine?experience_id='+expId,'GET',undefined,undefined,'inline');
    const item=data.items.find(x=>x.experience_id===expId);
    return item?.sms_reminder_status==='FAILED_FINAL'&&item.sms_reminder_terminal==='FAILED'?'FAILED':item?.sms_reminder_status??null;
  };
  let newPurchaseApproval=null,cancelBridge=null;
  let session = null, stopped=false, viewEpoch=0, routeKey='', giftReturn=null;
  const stale=()=>Object.assign(new Error(''),{name:'StalePage'});
  const field=(label,extra={})=>({label,...extra});
  const pendingWrites=new Set();
  // Invitation fields never enter browser storage. Reopening requires an authorized read.
  // The seat id alone is not sufficient: bind each edit to owner and version.
  const inviteEdits=new Map();
  let inviteEditTurn=0;
  function discardInviteEdit(seatId){
    const edit=inviteEdits.get(seatId);
    if(edit){edit.body=edit.recipient=edit.sender=edit.memo='';inviteEdits.delete(seatId);}
  }
  function clearInviteEdits(){for(const seatId of inviteEdits.keys())discardInviteEdit(seatId);}
  async function withPending(key,label,fn){
    if(pendingWrites.has(key))return;
    pendingWrites.add(key);const pageAtStart=viewEpoch;mobile.wait(label);
    try{return await fn();}finally{pendingWrites.delete(key);if(viewEpoch===pageAtStart)mobile.wait('');}
  }
  const decide=async(title,note,action='确认')=>(await mobile.form(title,[],action,note))!==null;
  const inform=(title,note,action='知道了')=>mobile.form(title,[],action,note,null,{notice:true});
  const monotonic=()=>globalThis.performance?.now?.() ?? NaN;
  const cashierDeadlines=new WeakMap();
  const sessionOwner=s=>s&&[s.user_id,s.appid,s.csrf].join(':');
  const privateViews = new Set(['invite','gift','blessing','vendor_activate']);
  let entryView=null,entryToken=null,reminderReceipt=null;
  const privateLanding=(()=>{
    const startupUrl=new URL(location.href);
    const hashParams=new URLSearchParams(startupUrl.hash.slice(1));
    if(hashParams.has('reminder')){
      reminderReceipt=hashParams.get('reminder');
      entryView='home';
      history.replaceState(null,'',startupUrl.pathname+'?view=home');
      return false;
    }
    const oldView=startupUrl.searchParams.get('view'),hashView=hashParams.get('view');
    const fragment=privateViews.has(hashView);
    const privateEntry=fragment||privateViews.has(oldView)||startupUrl.searchParams.has('token')||hashParams.has('token');
    entryView=fragment?hashView:oldView;
    const savedView=history.state?.hopeView;
    if(!privateEntry&&['home','orders','vendor','checkout'].includes(savedView))entryView=savedView;
    const token=(fragment?hashParams:startupUrl.searchParams).get('token');
    if(privateViews.has(entryView)&&/^[A-Za-z0-9_-]{8,96}$/.test(token||''))entryToken=token;
    if(privateEntry)history.replaceState(null,'',startupUrl.pathname);
    return privateEntry;
  })();
  const documentUrl = location.href.split('#')[0];
  let parked=false,pageLifetime=0;
  const views={home:loadHome,checkout:loadCheckout,orders:loadOrders,vendor:loadVendor,
    studio:openStudio,sent:loadSentSeats,invite:loadInviteView,gift:loadGiftView,blessing:loadBlessingView,unlock:loadUnlock,giftletter:loadGiftLetter};
  function stopSession(message){
    window.HopeParcel?.cancel();
    if(stopped)return;
    nativeShare?.suspend();
    stopped=true;++viewEpoch;velvet?.reset();window.HopeJSound?.off();cancelBridge?.();newPurchaseApproval=null;
    window.HopeJCheckout?.dismiss();if($('j-navigation'))$('j-navigation').hidden=true;
    mobile.forgetHistory();
    mobile.closeSheet();clearShareCard();clearPrivateStudioDom();clearVendor();wipePanels();
    clearCheckoutDisplay();session=null;
    $('page-views').hidden=true;document.querySelector('.nav').hidden=true;
    $('mobile-back').hidden=true;$('toast').hidden=true;$('mock-mark').hidden=true;
    document.body.removeAttribute('data-checking-identity');
    mobile.wait('');$('page-feedback').hidden=true;
    const recovery=$('session-stop'),vendor=entryView==='vendor',reenter=$('session-reenter'),copy=$('copy-public-home');
    const fromMessage=privateLanding&&(!entryToken||!routeKey||!$('view-invite').hidden||!$('view-gift').hidden||!$('view-blessing').hidden);
    const inWechat=/MicroMessenger/i.test(navigator.userAgent);
    recovery.dataset.recoveryKind=vendor?'vendor':'consumer';
    recovery.dataset.mode=vendor?'vendor':fromMessage?'private':inWechat?'wechat':'outside';
    if(!vendor)window.HopeFolio?.prepareArt('recovery-paper',$('ff-recovery-material'));
    $('session-message').textContent=vendor?message:fromMessage?'请从原消息打开邀请卡。':
      inWechat?'请用当时的微信账号，\n重新进入。':'复制链接，\n用当时的微信账号打开。';
    // Never reconstruct or copy the private URL. Only the public entry may be shared.
    entryToken=null;reminderReceipt=null;
    reenter.href=vendor?'/vendor':'/h5';
    reenter.textContent=vendor?'重新进入摊主工作台':'重新进入';
    reenter.hidden=!vendor&&(fromMessage||!inWechat);
    copy.hidden=vendor||fromMessage||inWechat;
    copy.onclick=async()=>{
      const url=new URL('/h5',location.origin).href;
      try{
        await navigator.clipboard.writeText(url);
        $('public-home-status').textContent='已复制，请在原微信打开。';
      }catch(e){
        $('public-home-status').textContent='请长按复制 '+url;
      }
    };
    recovery.hidden=false;window.scrollTo(0,0);
  }
  function wipePanels() {
    clearInviteEdits();
    giftReturn=null;
    window.HopeJJourney?.clear('unlock');
    for(const id of ['my-wishes-list','orders-list','sent-seats-list','sent-heading','unlock-content','invite-detail','gift-detail','blessing-detail','gift-letter-content','pay-result','share-acquire-out','vendor-body','sent-meta','sealed-ticket-meta','blessing-link','studio-meta']){
      $(id).replaceChildren();
    }
    for(const id of ['sealed-ticket-img','blessing-qr-img'])$(id).removeAttribute('src');
    $('studio-sealed-panel').hidden=true;
  }
  async function verifyIdentity(signal){
    const owner=sessionOwner(session), lifetime=pageLifetime;
    const resp=await fetch('/api/hope/session',{method:'GET',credentials:'same-origin',cache:'no-store',signal});
    if(parked||stopped||lifetime!==pageLifetime||owner!==sessionOwner(session))throw stale();
    if(resp.status===401||resp.status===403){stopSession('当前微信会话已失效，请重新进入。');throw stale();}
    if(!resp.ok)throw Error('暂时无法确认微信身份，请检查网络后刷新。');
    const fresh=await resp.json();
    if(parked||stopped||lifetime!==pageLifetime||owner!==sessionOwner(session))throw stale();
    if(sessionOwner(fresh)!==owner){stopSession('微信账号或购买入口已变化，已清除上一会话内容。请从原入口重新进入。');throw stale();}
  }
  let vendorLive = null;
  let vendorPage = null;
  let quote = null;
  let selectedSeats = 2;
  let activeSeatId = null;
  let activeExpId = null;
  let studioEpoch = 0;
  let studioSealed = false;
  let studioReady = false;
  let checkoutBusy = false;
  let inMemoryCheckoutDraft = null;

  function toast(msg) {
    if(!msg||stopped)return;
    const t = $('toast');
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.hidden = true; }, 4500);
  }

  function fenToYuan(f) { return '¥' + (Number(f) / 100).toFixed(2); }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }
  function randId(prefix) {
    const b = new Uint8Array(12);
    crypto.getRandomValues(b);
    return prefix + Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
  }

  function checkoutDraftKey() {
    return 'hope_v1_checkout_' + (session ? session.appid + ':' + session.user_id : 'default');
  }
  function loadCheckoutDraft() {
    // Fix R08: In-memory draft is authoritative for same-page dedupe even if sessionStorage throws!
    if (inMemoryCheckoutDraft) return { ...inMemoryCheckoutDraft };
    try {
      const parsed = JSON.parse(sessionStorage.getItem(checkoutDraftKey()) || 'null');
      if (parsed && /^ci_[a-f0-9]{24}$/.test(parsed.intent)) {
        inMemoryCheckoutDraft = {intent:parsed.intent};
        sessionStorage.setItem(checkoutDraftKey(), JSON.stringify(inMemoryCheckoutDraft));
        return { ...inMemoryCheckoutDraft };
      }
    } catch (_) {}
    return null;
  }
  function saveCheckoutDraft(d) {
    if(stopped || parked || !session)return;
    inMemoryCheckoutDraft = d ? { ...d } : null;
    try {
      if (d) sessionStorage.setItem(checkoutDraftKey(), JSON.stringify({intent:d.intent}));
      else sessionStorage.removeItem(checkoutDraftKey());
    } catch (_) {}
  }

  function clearCheckoutDisplay(){
    inMemoryCheckoutDraft=null;quote=null;checkoutBusy=false;
    $('checkout-controls').disabled=true;
    $('btn-pay').disabled=true;
    $('agree-terms').checked=false;
    $('confirm-dup').checked=false;
    $('unlock-date').value='';
  }

  function clearPrivateStudioDom(keepReplyReload=false) {
    jStudio?.saveQueue?.stop();
    if(!keepReplyReload)pendingReplyReload=null;
    document.querySelector('#joint-unavailable')?.remove();
    window.HopeJJourney?.clear('studio');
    jStudio=null;
    guideStep=0;guideAvailable=true;guideBusy=false;starterIndex=0;legacyFeedback=false;legacyPersistedInput='';
    $('ai-status').hidden=true;$('ai-status').textContent='';
    $('ai-phrases').hidden=true;$('ai-phrases').open=false;$('ai-phrase-list').replaceChildren();
    $('btn-ai-revise').hidden=true;$('btn-ai-restart').hidden=true;
    $('ai-opening').hidden=false;$('ai-starter').textContent=guideStarters[0];
    studioEpoch += 1;
    studioReady = false;
    seenVersion=null;seenText='';seenTargets=[];seenDate=null;aiIntent=null;toneIntent=null;legacyRetry=null;
    $('draft-text').value = '';
    $('ai-input').value = '';
    $('draft-text').disabled = true;
    $('ai-input').disabled = true;
    $('ai-log').replaceChildren();
    $('ai-options').replaceChildren();
    $('ai-analysis-box').textContent = '';
    $('ai-analysis-box').hidden = true;
    $('share-companions').replaceChildren();
    $('incoming-shared-list').replaceChildren();
    $('incoming-shared-box').hidden = true;
    ['btn-save-draft', 'btn-ai-send', 'btn-ai-finish', 'btn-tone-gentle', 'btn-tone-firm', 'btn-confirm-seal']
      .forEach(id => { $(id).disabled = true; });
  }

  async function api(path, method = 'GET', body = undefined, signal = undefined, feedback = 'page') {
    if(stopped||parked)throw stale();
    const generation=viewEpoch, started=monotonic();
    const headers = {};
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      if (session && session.csrf) headers['X-Hope-CSRF'] = session.csrf;
    } else if (method !== 'GET' && session && session.csrf) {
      headers['X-Hope-CSRF'] = session.csrf;
    }
    let resp, data;
    try {
      resp = await fetch(path, {method, keepalive:method==='PUT'&&/\/(draft|unsent|invitation-draft|reply)$/.test(path), credentials:'same-origin', cache:'no-store', signal, headers,
        body:body!==undefined?JSON.stringify(body):undefined});
      if(stopped||parked||generation!==viewEpoch)throw stale();
      if(resp.status===401){stopSession('微信会话已失效，请重新进入。');throw stale();}
      data = await resp.json();
    } catch(e) {
      if(stopped||generation!==viewEpoch||signal?.aborted)throw stale();
      const err=Error('未收到完整结果。请检查网络，先刷新状态；付款请只核对原单。');
      if(!signal && feedback==='page')mobile.failure(err);
      throw err;
    }
    if(stopped||generation!==viewEpoch)throw stale();
    if(resp.status===403 && session){
      await verifyIdentity(signal);
      if(stopped||generation!==viewEpoch)throw stale();
    }
    if(resp.status===403 && resp.headers.get('X-Hope-Error')==='SESSION_CSRF_CHANGED'){
      stopSession('微信会话已失效或已更换，请重新进入。');throw stale();
    }
    if (!resp.ok) {
      const err = new Error(typeof data.detail === 'string' ? data.detail : '操作未完成，请核对后重试');
      err.status = resp.status;err.retryAfter=Number(resp.headers.get('Retry-After'))||0;err.reason=resp.headers.get('X-Hope-Error')||'';
      if(err.reason==='PAIR_UNAVAILABLE' && activeSeatId!=null && activeExpId!=null && !$('view-studio').hidden
          && path.startsWith('/api/hope/seats/'+activeSeatId+'/')){
        // A donor can finish a privacy deletion while a friend's old editor
        // is open. Replace those now-invalid controls with the canonical read-only state.
        await openStudio(activeSeatId,activeExpId);
        throw stale();
      }
      if(!signal && feedback==='page' && [409,410,429,502,503].includes(err.status))mobile.failure(err);
      throw err;
    }
    if(Number.isSafeInteger(data?.cashier_ttl_ms) && data.cashier_ttl_ms>0 && data.cashier_eligible===true)
      // Start at request dispatch, not arrival. All transit and subsequent identity
      // checks spend the server's remaining budget; a late response cannot renew it.
      cashierDeadlines.set(data,started+data.cashier_ttl_ms);
    // Mutations carry the original CSRF; bare GETs can otherwise read a newer
    // cookie after another tab changes the signed-in identity or scan entry.
    if(session && method==='GET' && !path.endsWith('/session')){
      await verifyIdentity(signal);
      if(stopped||generation!==viewEpoch)throw stale();
    }
    return data;
  }

  function clearVendor() {
    vendorLive?.stop();
    vendorLive = null;
    if (vendorPage) window.HopeReports?.clear();
    vendorPage = null;
    $('vendor-body')?.replaceChildren();
  }

  function showView(name,...args) {return showViewWithNavigation(name,args);}
  function showViewWithNavigation(name,args,replace=false) {
    window.HopeParcel?.cancel();
    if(stopped||parked)throw stale();
    window.HopeAutosave?.flush();
    window.HopeJCheckout?.dismiss();
    velvet?.reset();
    window.HopeJMotion?.route(name);
    ++viewEpoch;cancelBridge?.();newPurchaseApproval=null;
    if(name!=='vendor' && vendorPage)clearVendor();
    if(name!=='studio')clearPrivateStudioDom();
    window.HopeJJourney?.clear('unlock');
    clearShareCard();
    if(name!=='unlock'&&name!=='giftletter')giftReturn=null;
    const key=JSON.stringify([name,...args]);
    const routeChanged=key!==routeKey;
    if(routeChanged){clearInviteEdits();$('toast').hidden=true;}
    routeKey=key;
    for(const id of ['my-wishes-list','orders-list','sent-seats-list','sent-heading','sent-meta','unlock-content','invite-detail','gift-detail','blessing-detail','gift-letter-content']) {
      // A late failed/superseded request must never leave an old card readable.
      $(id).replaceChildren();
    }
    $('studio-sealed-panel').hidden=true;
    $('sealed-ticket-meta').textContent=''; $('blessing-link').textContent='';
    $('sealed-ticket-img').removeAttribute('src');$('blessing-qr-img').removeAttribute('src');
    if(name!=='checkout'){ $('pay-result').replaceChildren();$('pay-result').hidden=true; }
    mobile.enter(name,key,()=>views[name](...args),replace);
    document.querySelectorAll('.view').forEach(v=>{v.hidden=true;});
    $('view-'+name).hidden=false;
    if($('j-navigation')){$('j-navigation').hidden=name==='vendor';$('j-navigation').open=false;}
    velvet?.hideOpen();
    if(routeChanged)velvet?.enter(name);
  }
  async function activateScreen(name) {
    const turn=viewEpoch;
    await window.HopeJAssets(name);
    if(stopped||parked||viewEpoch!==turn)throw stale();
    friends=window.HopeJFriends;journey=window.HopeJJourney;
  }
  function guardedLoad(fn){
    return async(...args)=>{
      const promise=fn(...args),epoch=viewEpoch;
      const panel=document.querySelector?.('#page-views .view:not([hidden])');
      panel?.setAttribute?.('aria-busy','true');
      mobile.wait('正在读取…');
      try{return await promise;}
      catch(e){if(epoch===viewEpoch&&!stopped)mobile.failure(e);}
      finally{if(epoch===viewEpoch){panel?.removeAttribute?.('aria-busy');mobile.wait('');}}
    };
  }
  // Also cover calls started by a button whose caller does not await the view.
  loadHome=guardedLoad(loadHome);loadCheckout=guardedLoad(loadCheckout);
  loadOrders=guardedLoad(loadOrders);loadVendor=guardedLoad(loadVendor);
  openStudio=guardedLoad(openStudio);loadSentSeats=guardedLoad(loadSentSeats);
  loadGiftView=guardedLoad(loadGiftView);loadInviteView=guardedLoad(loadInviteView);
  loadBlessingView=guardedLoad(loadBlessingView);loadUnlock=guardedLoad(loadUnlock);loadGiftLetter=guardedLoad(loadGiftLetter);
  Object.assign(views,{home:loadHome,checkout:loadCheckout,orders:loadOrders,vendor:loadVendor,
    studio:openStudio,sent:loadSentSeats,invite:loadInviteView,gift:loadGiftView,blessing:loadBlessingView,unlock:loadUnlock,giftletter:loadGiftLetter});

  const nativeShare=window.HopeNativeShare?.({browserOrigin:location.origin,onHint:enabled=>{
    const hint=$('share-card-wechat-tip');if(hint)hint.hidden=!enabled;
  }});
  async function initWechatShareSdk() {
    // WeChat signs the loaded document URL without its fragment. A clean
    // public landing is the only surface where we enable native SDK sharing;
    // private cards retain their explicit copy/QR actions instead.
    const sdkUrl=document.querySelector('meta[name="hope-wechat-sdk"]')?.content;
    if(!/MicroMessenger/i.test(window.navigator?.userAgent||'') || privateLanding || !sdkUrl || !session || location.href.split('#')[0]!==documentUrl)return;
    const page=new URL(documentUrl), query=[...page.searchParams];
    if(page.pathname!=='/h5/app' || query.length>1 ||
       (query.length===1 && (query[0][0]!=='view' || !['home','checkout'].includes(query[0][1]))))return;
    const owner=sessionOwner(session), lifetime=pageLifetime;
    const current=()=>!stopped&&!parked&&lifetime===pageLifetime&&owner===sessionOwner(session);
    try {
      if(!window.wx){
        await new Promise((resolve,reject)=>{
          const script=document.createElement('script');script.src=sdkUrl;
          const timeout=setTimeout(()=>{script.remove();reject(Error('微信分享暂不可用'));},5000);
          script.onload=()=>{clearTimeout(timeout);resolve();};script.onerror=()=>{clearTimeout(timeout);reject(Error('微信分享暂不可用'));};document.head.append(script);
        });
      }
      const wx=window.wx;
      if(!current() || typeof wx?.config!=='function' || location.href.split('#')[0]!==documentUrl)return;
      // Do not use the view-epoch-bound generic API: ordinary navigation
      // must not invalidate a document-level SDK configuration response.
      const r=await fetch('/api/hope/jssdk-config',{method:'POST',credentials:'same-origin',cache:'no-store',
        headers:{'Content-Type':'application/json','X-Hope-CSRF':session.csrf},body:JSON.stringify({page_url:documentUrl})});
      if(!current())return;
      if(r.status===401||r.status===403){await verifyIdentity();return;}
      if(!r.ok)return;
      const cfg=await r.json();
      await verifyIdentity();
      if(!current())return;
      wx.config({debug:false,appId:cfg.appId,timestamp:cfg.timestamp,nonceStr:cfg.nonceStr,signature:cfg.signature,
        jsApiList:['updateAppMessageShareData','updateTimelineShareData']});
      wx.ready(async()=>{
        try {
          if(!current())return;
          await verifyIdentity();
          if(!current())return;
          nativeShare?.bind(wx,current);
        } catch(_) { /* Explicit card-sharing UI does not depend on SDK. */ }
      });
    } catch(_) { /* Explicit card-sharing UI does not depend on SDK. */ }
  }

  function invokeWechatPay(getCurrentParameters) {
    return new Promise(resolve=>{
      let done=false,called=false,callbackTimer=null;
      function settle(result){
        if(done)return;done=true;cancelBridge=null;
        clearTimeout(readyTimer);clearTimeout(callbackTimer);
        document.removeEventListener('WeixinJSBridgeReady',run);
        resolve(result); // Unknown/cancelled/success are all followed by original order query.
      }
      async function run(){
        if(done || called)return;called=true;
        clearTimeout(readyTimer);
        document.removeEventListener('WeixinJSBridgeReady',run);
        callbackTimer=setTimeout(()=>settle({ok:false}),45000);
        try {
          const params=await getCurrentParameters();
          if(done || document.hidden || !params)return settle({ok:false});
          window.WeixinJSBridge.invoke('getBrandWCPayRequest',params,res=>
            settle({ok:res?.err_msg==='get_brand_wcpay_request:ok',cancelled:res?.err_msg==='get_brand_wcpay_request:cancel'}));
        }catch(_){settle({ok:false});}
      }
      const readyTimer=setTimeout(()=>settle({ok:false}),5000);
      cancelBridge=()=>settle({ok:false});
      if(window.WeixinJSBridge)run();else document.addEventListener('WeixinJSBridgeReady',run);
    });
  }

  // ---- 1. Checkout (Fixes C09: never drop checkout_intent on UNPAID or bridge non-ok!) ----
  const delayedPayment='付款结果还在确认中，可稍后在『我的订单』查看。';
  function paymentAction(box,label,fn){
    const button=document.createElement('button');
    button.type='button';button.textContent=label;
    button.onclick=async()=>{
      if(button.disabled||!box.contains(button)||stopped||parked)return;
      const buttons=box.querySelectorAll('button');
      buttons.forEach(b=>b.disabled=true);
      try{await fn();}
      catch(e){if(e.name!=='StalePage')toast(e.message||'暂时无法核对，请稍后重试');}
      finally{buttons.forEach(b=>b.disabled=false);}
    };
    box.append(button);
  }
  function checkoutMessage(message,options=[],checked={pay_status:'RECOVERY'},original=false){
    const box=$('pay-result'),info=document.createElement('div');
    info.textContent=message;
    box.replaceChildren(info);box.hidden=false;
    for(const [label,fn] of options)paymentAction(box,label,fn);
    window.HopeJCheckout?.payment(checked,{original});
  }
  async function recoverCheckout(){
    const d=loadCheckoutDraft();
    if(!d)return loadCheckout();
    const order=d.orderNo?{out_trade_no:d.orderNo}:(await api('/api/hope/checkout/intents/'+encodeURIComponent(d.intent),'GET',undefined,undefined,'inline')).order;
    if(!order){
      // Preserve the exact key, even if the original POST has not committed yet.
      checkoutMessage('暂未找到这次结账的订单。',[['返回原结账记录',()=>window.HopeJCheckout?.subpage('order')],['刷新',recoverCheckout]],undefined,true);
      return;
    }
    d.orderNo=order.out_trade_no;saveCheckoutDraft(d);
    await checkOriginal(order,{original:true,allowResume:true});
  }
  async function showFirstScanFilm(){
    const epoch=viewEpoch;
    try{
      const result=await api('/api/hope/checkout/intro','POST',{},undefined,'inline');
      if(!result.play||epoch!==viewEpoch)return;
      const dialog=$('daylight'),video=dialog.querySelector('video');let limit;
      if(!dialog.showModal)return;
      const close=()=>{if(dialog.open)dialog.close();};
      dialog.onclose=()=>{
        clearTimeout(limit);video.onended=video.onerror=video.ontimeupdate=video.onplaying=null;delete dialog.dataset.playing;
        video.pause();video.removeAttribute('src');video.load();
        window.removeEventListener('pagehide',close);
      };
      dialog.tabIndex=-1;dialog.showModal();dialog.focus({preventScroll:true});$('daylight-skip').onclick=close;
      window.addEventListener('pagehide',close,{once:true});
      video.onended=video.onerror=close;video.muted=true;
      const audioToggle=$('daylight-audio'),prog=$('daylight-progress');prog.value=0;
      audioToggle.dataset.muted='true';audioToggle.setAttribute('aria-label','打开影片声音');audioToggle.onclick=()=>{video.muted=!video.muted;audioToggle.dataset.muted=String(video.muted);audioToggle.setAttribute('aria-label',video.muted?'打开影片声音':'关闭影片声音');};
      video.ontimeupdate=()=>{if(Number.isFinite(video.duration)&&video.duration>0)prog.value=video.currentTime/video.duration;};
      video.onplaying=()=>{dialog.dataset.playing='true';};
      video.poster=window.HopePublicAsset?.('/h5/static/j/assets/daylight.jpg')||'/h5/media/daylight.jpg';video.src=window.HopePublicAsset?.('/h5/static/j/assets/daylight.mp4')||'/h5/media/daylight.mp4';
      limit=setTimeout(()=>{if(dialog.open&&!dialog.dataset.playing)close();},6000);
      video.play().catch(close).finally(()=>clearTimeout(limit));
    }catch(error){
      if(epoch===viewEpoch&&error.name!=='StalePage')toast('短片暂时无法播放，可继续核对购买');
    }
  }

  async function loadCheckout(options={}) {
    showView('checkout');
    $('j-refresh-notice').hidden=true; $('j-refresh-notice').textContent='';
    quote=null; $('checkout-controls').disabled=true; $('btn-pay').disabled=true; $('checkout-total').textContent='待报价';
    if(window.HopeJAssets)await activateScreen('checkout');
    const j=window.HopeJCheckout; j?.reset();
    $('agree-terms').checked=false; $('confirm-dup').checked=false;
    if(!j)$('tier-list').replaceChildren(); $('promo-banner').hidden=true;
    quote = await api('/api/hope/checkout/quote');
    if(!options.checkOrder&&quote.entry_source==='DIRECT_SCAN'&&['VALID','SELF_PURCHASE'].includes(quote.promo_status)&&!quote.duplicate_purchase_warning)
      await showFirstScanFilm();
    const banner = $('promo-banner');
    if (quote.promo_message) {
      banner.textContent = quote.promo_message;
      banner.hidden = false;
    } else if (session.promo_error) {
      banner.textContent = session.promo_error;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }

    if (quote.entry_source==='DIRECT_SCAN' && ['INVALID','EXPIRED','CONSUMED'].includes(quote.promo_status)){
      const buy=document.createElement('a');buy.href='/h5?buy=1';buy.textContent='改为直接购买（不归属摊主）';
      banner.append(' ',buy);banner.hidden=false;
    }
    const tl = $('tier-list');
    const updateTotal=()=>{const tier=quote?.tiers.find(t=>t.seat_count===selectedSeats);
      $('checkout-total').textContent=tier?fenToYuan(tier.amount_fen):'待报价';};
    updateTotal();
    if(!j)tl.replaceChildren(...quote.tiers.map(t => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tier-item' + (t.seat_count === selectedSeats ? ' selected' : '');
      btn.innerHTML = `<span class="velvet-tier-head"><strong class="velvet-tier-label">${esc(t.label)}</strong><b class="velvet-tier-price">${esc(fenToYuan(t.amount_fen))}</b></span>
        <span class="velvet-tier-desc">另赠 ${esc(t.giftable_count)} 份</span>`;
      btn.setAttribute('aria-pressed',String(t.seat_count===selectedSeats));
      btn.onclick = () => {
        $('agree-terms').checked=false;
        tl.querySelectorAll('button').forEach(x=>x.setAttribute('aria-pressed',String(x===btn)));
        selectedSeats = t.seat_count;
        updateTotal();
        tl.querySelectorAll('.tier-item').forEach(x => x.classList.remove('selected'));
        btn.classList.add('selected');
      };
      return btn;
    }));

    const dInput = $('unlock-date');
    dInput.onchange=()=>{$('agree-terms').checked=false;};
    dInput.min = quote.unlock_date_min;
    dInput.max = quote.unlock_date_max;
    if (!dInput.value || dInput.value < quote.unlock_date_min || dInput.value > quote.unlock_date_max) {
      dInput.value = quote.unlock_date_default;
    }
    $('unlock-hint').textContent = `预计 ${quote.unlock_date_default} 免费开封，以微信实际付款日为准。`;
    $('midnight-notice').hidden = !quote.spans_midnight;
    $('midnight-notice').textContent = quote.midnight_notice || '';
    $('after-sales-notice').textContent = quote.after_sales_notice;
    $('dup-warn-wrap').hidden = !quote.duplicate_purchase_warning;
    // A fresh, identity-checked quote is the only way to unlock controls after pagehide.
    $('checkout-controls').disabled=checkoutBusy;
    $('btn-pay').disabled = checkoutBusy || (quote.entry_source === 'DIRECT_SCAN' && ['INVALID', 'EXPIRED', 'CONSUMED'].includes(quote.promo_status));
    j?.quote(quote,selectedSeats,seats=>{selectedSeats=seats;$('agree-terms').checked=false;updateTotal();},session.mock,options.scene);
    if(options.checkOrder)return checkOriginal({out_trade_no:options.checkOrder},{original:true,allowResume:true});
    const previous=loadCheckoutDraft();
    if(previous&&!options.reverifiedQuote){
      checkoutMessage('上次的付款结果还需核对。',[['核对上次订单',recoverCheckout],['我的订单',loadOrders]],undefined,true);
    }
  }

  // One consent is for exactly one visible quote and one original-order intent.
  function capturePurchase(paymentButton){
    const selected=quote?.tiers.find(t=>t.seat_count===selectedSeats);
    const date=$('unlock-date').value;
    if(!selected || !date || date<quote.unlock_date_min || date>quote.unlock_date_max)throw Error('请重新选择有效人数和开封日。');
    return Object.freeze({seats:selected.seat_count,amount:selected.amount_fen,date,terms:quote.after_sales_terms_version,
      day:quote.quote_day,entry:quote.entry_source,agreed:paymentButton===$('btn-pay')&&!paymentButton.disabled,entrySaved:window.HopeJCheckout.ready(),duplicate:$('confirm-dup').checked,
      sourceQuote:quote,owner:sessionOwner(session),epoch:viewEpoch});
  }
  function checkPurchase(snap){
    if(stopped || viewEpoch!==snap.epoch || sessionOwner(session)!==snap.owner)throw stale();
    if(quote!==snap.sourceQuote || quote.after_sales_terms_version!==snap.terms || quote.entry_source!==snap.entry ||
       selectedSeats!==snap.seats || $('unlock-date').value!==snap.date || !snap.agreed ||
       !snap.entrySaved || !window.HopeJCheckout.ready() || $('confirm-dup').checked!==snap.duplicate)
      throw Error('购买选择或确认状态已变化：已停止支付，请核对本页并重新确认。');
  }
  function sameOrderChoice(o,c){
    return o.seat_count===c.seats && o.amount_fen===c.amount && o.unlock_date===c.date && o.entry_source===c.entry;
  }
  function usablePayOrder(o){
    const p=o?.pay_params;
    return o?.pay_status==='UNPAID' && o.mock===session?.mock && o.cashier_eligible===true && cashierDeadlines.get(o)>monotonic() &&
      !!o.out_trade_no && typeof p?.timeStamp==='string' && /^[0-9]+$/.test(p.timeStamp) &&
      typeof p.nonceStr==='string' && !!p.nonceStr && typeof p.package==='string' && /^prepay_id=.+/.test(p.package) &&
      p.signType==='RSA' && typeof p.paySign==='string' && !!p.paySign;
  }
  async function payOriginal(o,ensure=()=>{}){
    const epoch=viewEpoch;const owner=sessionOwner(session);
    const current=()=>{if(stopped||epoch!==viewEpoch||owner!==sessionOwner(session))throw stale();ensure();return usablePayOrder(o);};
    if(!current())return; // Never open an old cashier for a terminal/unknown/expired order.
    const reviewDate=async order=>!order.cashier_unlock_date||order.cashier_unlock_date===o.unlock_date||
      await decide('已跨过北京时间零点','预计免费开封日更新为 '+order.cashier_unlock_date+'，实付后全员共用 72 小时。','核对并继续');
    if(o.mock&&!await reviewDate(o))return;
    if(o.mock){await api('/api/hope/mock/pay-success/'+encodeURIComponent(o.out_trade_no),'POST',{});return;}
    const outcome=await invokeWechatPay(async()=>{
      if(!current())return null;
      const fresh=await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no));
      if(!current() || fresh.out_trade_no!==o.out_trade_no || fresh.unpaid_confirmed!==true || !usablePayOrder(fresh) ||
         !sameOrderChoice(fresh,{seats:o.seat_count,amount:o.amount_fen,date:o.unlock_date,entry:o.entry_source}))return null;
      if(!await reviewDate(fresh)||!current()||!usablePayOrder(fresh))return null;
      const {timeStamp,nonceStr,package:pkg,signType,paySign}=fresh.pay_params;
      return {appId:session.appid,timeStamp,nonceStr,package:pkg,signType,paySign};
    });
    current();
    return outcome.cancelled===true;
  }

  async function checkOriginal(order,{original=false,allowResume=false,cancelled=false}={}){
    const box=$('pay-result'),epoch=viewEpoch;
    checkoutMessage('正在确认付款…',[],{...order,pay_status:'WAITING'},original);
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),8000);
    let checked;
    try{
      checked=await api('/api/hope/orders/'+encodeURIComponent(order.out_trade_no),'GET',undefined,controller.signal,'inline');
      if(!checked||checked.out_trade_no!==order.out_trade_no)throw Error('原单编号不一致');
    }catch(err){
      if(err.name==='StalePage'&&!controller.signal.aborted)return;
      if(stopped||parked||epoch!==viewEpoch)return;
      checkoutMessage(delayedPayment,[['刷新',()=>checkOriginal(order,{original,allowResume:true,cancelled})],['我的订单',loadOrders]],
        {...order,pay_status:'DELAYED'},original);
      return;
    }finally{clearTimeout(timeout);}
    if(['PAID','CLOSED','REFUNDED','ANOMALY_REVIEW'].includes(checked.pay_status))saveCheckoutDraft(null);
    if(cancelled&&checked.unpaid_confirmed===true&&usablePayOrder(checked)){
      // A reload retains only the intent. Restore facts from this owned, freshly checked
      // order without changing the active quote, its entry source or its opening date.
      const draft=loadCheckoutDraft();
      if(draft?.orderNo===checked.out_trade_no){
        saveCheckoutDraft({...draft,seatCount:checked.seat_count,unlockDate:checked.unlock_date,entry:checked.entry_source});
      }
      if(window.HopeJCheckout?.restoreChoice(checked,original))return;
    }
    if(checked.pay_status==='PAID'&&checked.product_version===2){
      try{
        const orders=await api('/api/hope/orders/mine?order_no='+encodeURIComponent(checked.out_trade_no),'GET',undefined,undefined,'inline');
        const exp=orders.items.find(o=>o.out_trade_no===checked.out_trade_no)?.experience_id;
        if(exp){
          const mine=await api('/api/hope/wishes/mine?experience_id='+exp,'GET',undefined,undefined,'inline');
          const item=mine.items.find(x=>x.experience_id===exp);
          if(item?.my_seat_id&&item.my_wish_status==='EDITING')return openStudio(item.my_seat_id,exp,checked);
        }
      }catch(err){
        if(err.name==='StalePage')return;
        // The payment is verified even when the writing surface is still unavailable.
        toast('暂时未能打开愿望，请从这笔订单继续。');
      }
    }
    renderPayment(box,checked,original,allowResume);
  }
  $('btn-pay').onclick = async event => {
    if (checkoutBusy || !quote || stopped || parked) return;
    if(window.HopeJCheckout?.acceptOriginal()||!$('pay-result').hidden)return;
    if(!window.HopeJCheckout?.ready())return toast('请先保存二维码并勾选已保存');
    if (quote && quote.duplicate_purchase_warning && !$('confirm-dup').checked) {
      return toast('请先确认并非重复购买');
    }
    const snap=capturePurchase(event.currentTarget);
    const scene=window.HopeJCheckout?.scene();
    checkoutBusy = true;
    $('checkout-controls').disabled=true;
    $('btn-pay').disabled = true;
    const box = $('pay-result');
    try {
      const chosenDate=snap.date, curEntry=snap.entry;
      let draft = loadCheckoutDraft();
      if (draft && !draft.orderNo) {
        // Recover by EXACT key, never by a fuzzy match in the latest 50 orders.
        const recovered = await api('/api/hope/checkout/intents/' + encodeURIComponent(draft.intent));
        if (recovered.order) {
          draft.orderNo = recovered.order.out_trade_no;
          draft.seatCount = recovered.order.seat_count;
          draft.unlockDate = recovered.order.unlock_date;
          draft.entry = recovered.order.entry_source;
          saveCheckoutDraft(draft);
        }
      }

      // Fix C09 & R08: If a previous unconfirmed order exists, ALWAYS query it first before creating anything new!
      if (draft && draft.orderNo) {
        const prior = await api('/api/hope/orders/' + encodeURIComponent(draft.orderNo),'GET',undefined,undefined,'inline');
        if(prior.out_trade_no!==draft.orderNo)throw Error('原单编号不一致，请重新核对。');
        if (['PAID', 'CLOSED', 'REFUNDED', 'ANOMALY_REVIEW'].includes(prior.pay_status)) {
          saveCheckoutDraft(null);
          draft = null;
          if (prior.pay_status !== 'CLOSED') {
            renderPayment(box,prior);
            return;
          }
        } else {
          // Prior order is STILL UNPAID: never create a second order!
          const sameChoice = (
            draft.seatCount === snap.seats &&
            draft.unlockDate === chosenDate &&
            draft.entry === curEntry
          );
          if(!sameChoice||!sameOrderChoice(prior,snap)||prior.unpaid_confirmed!==true||!usablePayOrder(prior)){
            renderPayment(box,prior,true,true);
            return;
          }
        }
      } else if (draft && !draft.orderNo) {
        // Even when GET saw no order, an older POST could still commit later.
        // Correct the selection but KEEP THE SAME KEY so unique(buyer, intent)
        // selects one winner and cannot produce a second charge.
        draft.seatCount = snap.seats;
        draft.unlockDate = chosenDate;
        draft.entry = curEntry;
      }

      if (!draft) {
        // Storage can disappear on restart, or this may be another tab. An existing
        // open order is not proof it matches the new selections. Show it explicitly.
        const mine=await api('/api/hope/orders/mine');
        // Paid confirmation may have been lost before this WebView opened. With
        // no key we cannot prove the scan or intent, so show recent orders rather
        // than treating a changed entry (including a public return link) as new.
        // An older server without this projection must fail conservative for
        // paid recovery; the handset's clock is not a source of business time.
        const recent=o=>o.recent_checkout!==false;
        const candidate=mine.items.find(o=>o.pay_status==='ANOMALY_REVIEW' && (recent(o) || (o.seat_count===snap.seats && o.unlock_date===snap.date)))
          || mine.items.find(o=>o.pay_status==='UNPAID') || mine.items.find(o=>o.pay_status==='PAID' && recent(o));
        if(candidate){
          const existing=await api('/api/hope/orders/'+encodeURIComponent(candidate.out_trade_no),'GET',undefined,undefined,'inline');
          if(existing.out_trade_no!==candidate.out_trade_no)throw Error('原单编号不一致，请重新核对。');
          checkPurchase(snap);
          const renewed=existing.pay_status==='PAID' && newPurchaseApproval?.order===existing.out_trade_no &&
            newPurchaseApproval.seats===snap.seats && newPurchaseApproval.date===snap.date &&
            newPurchaseApproval.quote===snap.sourceQuote && newPurchaseApproval.owner===snap.owner;
          if(!renewed){
            box.hidden=false;renderPayment(box,existing,true,true);
            return;
          }
        }
        newPurchaseApproval=null;
        draft = {
          intent: randId('ci_'),
          orderNo: '',
          seatCount: snap.seats,
          unlockDate: chosenDate,
          entry: curEntry,
          uncertain: false,
        };
      }
      // Mark uncertain BEFORE sending POST so network/5xx failure preserves same intent in-memory & storage!
      checkPurchase(snap);
      draft.uncertain = true;
      saveCheckoutDraft(draft);

      let ord;
      try {
        ord = await api('/api/hope/orders', 'POST', {
          quote_day: snap.day,
          terms_version: snap.terms,
          seat_count: draft.seatCount,
          unlock_date: draft.unlockDate,
          checkout_intent: draft.intent,
          agreed_after_sales: snap.agreed,
          return_entry_saved: snap.entrySaved,
          confirm_duplicate_purchase: snap.duplicate,
        },undefined,'inline');
      } catch (postErr) {
        if(postErr.name==='StalePage')throw postErr;
        // Some 4xx errors can happen AFTER an order was created (for example
        // upstream prepay). No error code alone may discard the key.
        saveCheckoutDraft(draft);
        if (["CHECKOUT_QUOTE_CHANGED","CHECKOUT_TERMS_CHANGED"].includes(postErr.reason)) {
          // No row yet does not exclude an earlier in-flight POST. Refresh
          // the visible terms, but reuse this exact intent on the next POST.
          const original=await api('/api/hope/checkout/intents/'+encodeURIComponent(draft.intent));
          if(original.order){draft.orderNo=original.order.out_trade_no;saveCheckoutDraft(draft);throw postErr;}
          $('agree-terms').checked=false;
          await loadCheckout({reverifiedQuote:true,scene});
          const message='预计开封日、价格或条款已更新。请重新核对。';
          if(window.HopeJCheckout){
            const notice=$('j-refresh-notice');notice.textContent=message;notice.hidden=false;
          }else checkoutMessage(message);

          return;
        }
        throw postErr;
      }
      draft.orderNo = ord.out_trade_no;
      draft.uncertain = false;
      saveCheckoutDraft(draft);

      checkPurchase(snap);
      if(!sameOrderChoice(ord,snap))throw Error('原订单与本次确认的人数、金额、日期或来源不一致，不会唤起支付。');
      if(ord.pay_status==='UNPAID'&&!ord.pay_params){renderPayment(box,ord);return;}
      const cancelled=await payOriginal(ord,()=>checkPurchase(snap));
      await checkOriginal(ord,{cancelled});
    } catch (e) {
      if(e.name!=='StalePage'&&!$('view-checkout').hidden){
        const d=loadCheckoutDraft();
        if(d?.orderNo){
          checkoutMessage(delayedPayment,[['刷新',()=>checkOriginal({out_trade_no:d.orderNo},{allowResume:true})],['我的订单',loadOrders]]);
        }else if(d&&(!e.status||e.status>=500)&&!e.message.includes('许愿服务暂时满额')){
          checkoutMessage(delayedPayment,[['刷新',recoverCheckout],['我的订单',loadOrders]]);
        }else{
          checkoutMessage(e.message,[['返回结账核对',()=>window.HopeJCheckout?.subpage('order')]]);
        }
      }
    } finally {
      checkoutBusy = false;
      $('checkout-controls').disabled=stopped||parked||!quote;
      $('btn-pay').disabled = stopped||parked||!quote || (quote.entry_source==='DIRECT_SCAN' && ['INVALID','EXPIRED','CONSUMED'].includes(quote.promo_status));
      window.HopeJCheckout?.release(!$('btn-pay').disabled);
    }
  };

  function renderPayment(box,checked,recovered=false,allowResume=false){
    $('page-feedback').hidden=true;box.hidden=false;box.replaceChildren();$('agree-terms').checked=false;
    const notice=document.createElement('div');notice.className='banner';box.append(notice);
    const action=(label,fn)=>paymentAction(box,label,fn);
    if(checked.pay_status==='PAID'){
      notice.textContent=(session.mock?'模拟':'')+'支付成功！填写截止：'+bjTime(checked.write_deadline_at)+' · 开封日：'+checked.unlock_date;
      if(recovered)notice.textContent='找到刚才已付款的原单。'+notice.textContent;
      const openPaid=async(send)=>{
        const orders=await api('/api/hope/orders/mine?order_no='+encodeURIComponent(checked.out_trade_no));
        const exp=orders.items.find(o=>o.out_trade_no===checked.out_trade_no)?.experience_id;
        if(!exp)return loadHome();
        if(send)return loadSentSeats(exp);
        const mine=await api('/api/hope/wishes/mine?experience_id='+exp);
        const item=mine.items.find(x=>x.experience_id===exp);
        if(item?.my_seat_id && item.my_wish_status==='EDITING')return openStudio(item.my_seat_id,exp);
        return loadHome();
      };
      action('开始写我的愿望',()=>openPaid(false));action('送给朋友',()=>openPaid(true));
      if(quote)action('另买一份（新订单）',async()=>{
        const tier=quote?.tiers.find(t=>t.seat_count===selectedSeats),date=$('unlock-date').value;
        if(!tier||!date)return;
        const owner=sessionOwner(session),sourceQuote=quote;
        if(!await decide('确认是另一笔新购','原单 '+checked.out_trade_no+' 已付款。只想继续写或送人请取消。另购为 '+tier.seat_count+' 人，整单 '+fenToYuan(tier.amount_fen)+'，开封日 '+date+'。','我要另买一份'))return;
        if(quote!==sourceQuote||owner!==sessionOwner(session)||selectedSeats!==tier.seat_count||date!==$('unlock-date').value)return;
        newPurchaseApproval={order:checked.out_trade_no,seats:tier.seat_count,date,quote,owner};
        window.HopeJCheckout?.subpage('order');
        window.HopeJCheckout?.orderNotice('已选择另买一份。请再次核对后付款。');
        window.HopeJCheckout?.review(true);
        $('agree-terms').checked=false;$('agree-terms').focus();
      });
    }else if(checked.pay_status==='CLOSED'){
      notice.textContent='原订单已关闭。';
      action('重新选择',()=>window.HopeJCheckout?.subpage('order'));
    }else if(['REFUNDED','ANOMALY_REVIEW'].includes(checked.pay_status)){
      notice.textContent=checked.pay_status==='REFUNDED'?'原单已退款。':'付款记录待核实，可从原订单申请售后。';
      action('查看原订单与售后',loadOrders);
    }else{
      const unpaid=checked.pay_status==='UNPAID';
      const resume=allowResume&&unpaid&&checked.unpaid_confirmed===true&&usablePayOrder(checked);
      const stage=unpaid&&checked.prepay_stage;
      notice.textContent=stage==='PREPARING'?'原单正在准备收银台。':
        stage==='REVIEW_ONLY'?'原订单暂停继续支付，可从原单申请售后。':
        stage==='AI_CAPACITY'?'许愿服务暂时满额，已暂停付款。':
        stage==='EXPIRED'?'原订单已超过支付时限，请稍后刷新。':
        resume?'已核实原单尚未付款。':delayedPayment;
      action('刷新',()=>checkOriginal(checked,{original:recovered,allowResume:true}));
      action('我的订单',loadOrders);
      const description=checked.out_trade_no+' · '+checked.seat_count+' 人 · '+fenToYuan(checked.amount_fen)+' · 开封日 '+checked.unlock_date;
      const sameOriginal=res=>res.out_trade_no===checked.out_trade_no&&sameOrderChoice(res,{
        seats:checked.seat_count,amount:checked.amount_fen,date:checked.unlock_date,entry:checked.entry_source});
      if(unpaid&&checked.prepay_retry_available===true)action('重新准备这笔原单',async()=>{
        const res=await api('/api/hope/orders/'+encodeURIComponent(checked.out_trade_no)+'/prepare','POST',{},undefined,'inline');
        if(!sameOriginal(res))throw Error('原订单信息有变化，请重新核对。');
        // Preparing the original order can never open a cashier.
        await checkOriginal(res,{original:recovered,allowResume:true});
      });
      if(resume)action('继续这笔原单支付',async()=>{
        if(!await decide('只继续这笔原单',description+'。请核对原单的份数和日期。','继续原单'))return;
        if(!await window.HopeJCheckout.confirmOriginal(checked))return;
        const prior=await api('/api/hope/orders/'+encodeURIComponent(checked.out_trade_no),'GET',undefined,undefined,'inline');
        if(!sameOriginal(prior))throw Error('原订单信息有变化，请重新核对。');
        const cancelled=prior.unpaid_confirmed===true&&await payOriginal(prior);
        await checkOriginal(prior,{original:recovered,cancelled});
      });
    }
    window.HopeJCheckout?.payment(checked,{original:recovered});
  }

  // ---- 2. My Wishes ("我的存折" — Fix I05: independent notes, live responses & SMS cancel!) ----
  async function writeCompanionNote(item,comp,[draft='',signature='我']=[]){
    const epoch=viewEpoch,valid=()=>epoch===viewEpoch&&!stopped;
    const ownSeat=item.write_window_active&&item.my_wish_status==='EDITING'&&item.my_seat_id;
    const openOwn=ownSeat?async([body,sender])=>{
      if(!valid())return;
      if((body.trim()||sender!==signature)&&!await decide('先写自己的愿望？',
        '这张便笺尚未寄出，切换将舍弃当前尚未发送的内容。','先写自己的愿望')){
        if(valid())return writeCompanionNote(item,comp,[body,sender]);
        return;
      }
      if(valid())return openStudio(ownSeat,item.experience_id);
    }:null;
    const values=await friends.form('给 '+comp.display_name+' 寄密封便笺',[
      field('只有'+comp.display_name+'会读到',{required:true,long:true,max:1000,value:draft}),field('署名',{value:signature,max:40})],
      '确认寄出','寄出后不能修改。即使已经封好自己的愿望，填写期内也能单独寄出这张便笺。',friends.noteSpec(comp.display_name,item,openOwn));
    if(!values||!valid())return;const [body,sender]=values;
    try {
      const result=await withPending('note:'+item.experience_id+':'+comp.user_id,'正在确认寄送…',()=>
        api(`/api/hope/experiences/${item.experience_id}/notes`, 'POST', {
          recipient_user_id: comp.user_id, sender_display_name: sender, body,
        }));
      if(!result)return;
      toast(`写给 ${comp.display_name} 的密封便笺已确认寄出！`);
    } catch (e) { toast(e.message); }
  }
  // A live sentence carries no trusted recipient identity beyond the reply
  // operation's own record ID. Independent sealed notes use a fresh, explicitly
  // chosen member of this experience, never a guess based on display names.
  async function chooseCompanionNote(expId,valid){
    const mine=await api('/api/hope/wishes/mine?experience_id='+expId);
    if(!valid())return;
    const item=mine.items.find(x=>x.experience_id===expId&&x.write_window_active);
    const companions=item?.companions_for_notes||[];
    if(!companions.length)return toast('填写期已结束，或目前没有可寄便笺的同伴。');
    let selected=companions[0];
    if(companions.length>1){
      const options=companions.map(c=>({label:c.display_name+'（第 '+c.seat_index+' 席）',value:String(c.seat_index)}));
      const [choice]=await mobile.form('密封便笺 · 选择收件人',
        [field('选择同伴',{options,required:true})],
        '确认收件人','只有你选中的同伴到开封日才能读到。')||[];
      if(!valid()||!choice)return;
      selected=companions.find(c=>String(c.seat_index)===choice);
      if(!selected)return toast('没有这个编号的同伴。');
    }
    // A directly presented single eligible member is still named and must
    // be explicitly confirmed in the real compose-and-send sheet.
    return writeCompanionNote(item,selected);
  }
  function liveReply(item,expId,canWriteNote){
    let draft='';
    return async ()=>{
      const epoch=viewEpoch,valid=()=>epoch===viewEpoch;
      const alternate=canWriteNote?async([body])=>{
        draft=body;
        try{await chooseCompanionNote(expId,valid);}
        catch(e){if(valid())toast(e.message);}
      }:null;
      const name=item.author_display_name;
      const [sent]=await friends.form('回应'+name,
        [field('现在就能看到的回应',{long:true,required:true,max:500,value:draft})],
        '把回应交给'+name,
        (item.additional_history?'当前显示前 '+item.response_limit+' 条回应，其余历史不会删除。':'')+name+'可以先封存，不用等你。'+(alternate?'想到开封日才让对方看到的话，可以另寄便笺。':'这句回应只给对方看。'),
        friends.responseSpec(item,alternate),async([body])=>{
          if(!valid())throw Error('当前愿望已切换，请返回重新选择。');
          await api('/api/hope/shared/'+item.shared_sentence_id+'/respond','POST',{body});
        })||[];
      if(sent){draft='';if(valid())toast('回应已记录');}
    };
  }
  async function participantHelp(experienceId){
    const path='/api/hope/experiences/'+experienceId+'/help',generation=viewEpoch,owner=sessionOwner(session);
    const live=()=>!stopped&&!parked&&generation===viewEpoch&&owner===sessionOwner(session);
    try{
      const record=(await api(path)).items[0];
      const history=record?.entries.filter(entry=>entry.kind==='MESSAGE')
        .map(entry=>(entry.actor_role==='ADMIN'?'项目方：':'我：')+entry.body).join('\n');
      const status=record&&({SUBMITTED:'已受理',IN_REVIEW:'处理中',WAITING_EXTERNAL:'等待核实',CLOSED:'已结案'})[record.status];
      if(record){
        const reopen=record.status==='CLOSED'?await decide('求助进度 · '+status,record.case_no+'\n'+history,'再次求助'):(await inform('求助进度 · '+status,record.case_no+'\n'+history),false);
        if(!reopen||record.status!=='CLOSED')return;
      }
      if(!live())return;
      let unresolved=null,receipt=null,helpInput=null,recovered=null;
      const role='COMPANION',reason='EXPERIENCE_HELP',contract=window.HopeSupportReceipt;
      const belongs=(record,body)=>contract.direct(record,role,reason,body);
      const setCheck=waiting=>{
        if(!live()||!helpInput?.isConnected||$('sheet-fields').querySelector('textarea')!==helpInput)return;
        helpInput.readOnly=waiting;
        $('sheet-submit').textContent=waiting?'核对本次求助':'再次提交求助';
      };
      const helpForm=mobile.form('本笔求助',[field('问题说明',{long:true,required:true,max:300})],
        '提交求助','请勿填写愿望、回赠、手机号或支付凭据。退款须由付款人申请。',async([body])=>{
          if(!live())throw stale();
          if(unresolved!==null){
            let data;
            try{data=await api(path,'GET',undefined,undefined,'modal');if(!Array.isArray(data.items))throw Error('无效回执');}
            catch(e){if(e.name==='StalePage'||!live())throw stale();throw Error('暂时无法核对原单，请重试读取，不要重复提交。');}
            if(!live())throw stale();
            const proof=contract.reconcile(data.items,role,reason,unresolved.body,unresolved.before);
            if(proof.state==='received'||proof.state==='existing'){receipt=proof.record;recovered=proof.state;return;}
            if(proof.state==='unknown')throw Error('现有记录尚不能证明这次求助是否受理，请继续核对原单，不要重复提交。');
            unresolved=null;setCheck(false);
            throw Error('已核对本单，暂未发现这次求助。请检查后再提交，系统不会自动重发。');
          }
          let before;
          try{
            const data=await api(path,'GET',undefined,undefined,'modal');
            if(!live())throw stale();
            before=contract.baseline(data.items,role,reason);
          }catch(e){
            if(e.name==='StalePage'||!live())throw stale();
            throw Error('尚未提交：暂时无法核对本单已有求助。填写内容已保留，请稍后重试。');
          }
          try{
            const result=await api(path,'POST',{message:body},undefined,'modal');
            if(!live())throw stale();
            if(!belongs(result,body))throw Error('未收到有效受理回执');
            receipt=result;
          }catch(e){
            if(e.name==='StalePage'||!live())throw stale();
            if([400,403,404,409,422,429].includes(e.status))throw e;
            unresolved={body,before};setCheck(true);
            throw Error('尚不能确认这次求助是否受理，已保留填写内容。请先核对本次求助，不要重复提交。');
          }
        });
      helpInput=$('sheet-fields').querySelector('textarea');
      const answer=await helpForm;
      if(answer&&receipt&&live())toast((recovered==='existing'?'已有未结求助包含相同内容，编号 ':
        recovered==='received'?'已在原单查到相同求助的新记录，编号 ':'已受理，编号 ')+receipt.case_no+
        (recovered==='received'&&receipt.status==='CLOSED'?'，该记录现已结案。':''));
    }catch(error){if(live()&&error.name!=='StalePage')toast(error.message);}

  }

  async function loadHome(panel='',expId=null,offset=0,purchaseFilter=null,claimedInvite=null) {
    $('btn-delete-mine').hidden=true;
    const resumed=panel==='claimed-invite';
    if(resumed)showViewWithNavigation('home',[panel,expId,0,'gift',claimedInvite],true);
    else showView('home',panel,expId);
    if(window.HopeJAssets)await activateScreen('home');
    const query=new URLSearchParams(expId?{experience_id:expId}:{purchase:purchaseFilter||'all',offset});
    const data=await api('/api/hope/wishes/mine?'+query);
    if(resumed){
      // Preview already identified the original claimer. A separate fresh
      // authenticated archive receipt must corroborate that exact seat and
      // experience before showing any record or enabling any action.
      const own=data.items.find(x=>x.experience_id===expId&&x.my_seat_id===claimedInvite?.seatId&&x.product_version===2&&!x.is_buyer);
      if(!own){
        const node=document.createElement('p');node.textContent='暂时无法核实这份礼物的本人记录。请用原领取微信重新打开。';
        const back=document.createElement('button');back.type='button';back.textContent='查看全部历史记录';back.onclick=()=>loadHome();
        $('my-wishes-list').replaceChildren(node,back);return;
      }
      data.items=[own];data.next_offset=null;purchaseFilter='gift';
    }
    const allowWholeAccount=data.can_delete_all_private_content===true;
    $('btn-delete-mine').hidden=!allowWholeAccount;
    const list = $('my-wishes-list');
    const j=window.HopeJMine;
    const homeBack=()=>loadHome();
    const current=j&&data.items.find(x=>x.experience_id===expId);
    const share=(item,reminder)=>showShareCard((reminder?'开封提醒':'回访凭证')+' · '+item.unlock_date,
      '/api/hope/experiences/'+item.experience_id+'/return-card.png'+(reminder?'?reminder=true':''),
      new URL('/h5',location.origin).href);
    if(current&&panel==='arrival'&&current.is_unlocked&&current.has_unlockable_content){
      const letters=window.HopeFolio.letterProgress(current);
      // A previous arrival history entry may be restored after another tab
      // has opened a letter. Re-read the receipt and show the actual list,
      // replacing that stale history entry instead of replaying first-open.
      if(letters==='remaining'||letters==='read')return loadUnlock(expId,current.sealed_wish_id,null,true);
      list.replaceChildren(j.arrival(current,{open:()=>loadUnlock(expId,current.sealed_wish_id),
        share:current.product_version!==2&&current.can_share_reminder_card?()=>share(current,true):null,back:homeBack}));
      if(current.product_version!==2)window.HopeJMotion?.parcel(list,'arrival');
      return;
    }
    if(current&&panel==='reminder'&&!current.is_unlocked&&current.has_unlockable_content&&
      !['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY'].includes(current.sms_reminder_status)){
      list.replaceChildren(j.reminder(current,{mock:session.mock,back:homeBack,
        request:phone=>api('/api/hope/sms/verify-code','POST',{phone,experience_id:expId},undefined,'inline'),
        save:async(phone,code)=>{
          await api('/api/hope/experiences/'+expId+'/sms-reminder','POST',{phone,code},undefined,'inline');
          toast('已开启短信提醒');return loadHome();
        },
        ticket:current.can_save_return_card?()=>share(current,false):null}));return;
    }
    if (!data.items.length&&!j) {
      list.innerHTML = '<p class="muted">还没有愿望记录，点底部「许愿选购」开启你的跨年愿望。</p>';
      return;
    }
    const items=data.items;
    const canSubscribe=item=>!item.is_unlocked&&item.has_unlockable_content&&
      !['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY','SENT'].includes(item.sms_reminder_status);
    const cards=items.map(item => {
      let main=null;
      const card = document.createElement('div');
      card.className = 'subcard';
      card.innerHTML = `
        <div class="row between">
          <strong class="velvet-wish-date">开封日 ${esc(item.unlock_date)}</strong>
          <span class="small velvet-status">${item.is_unlocked ? '已到期 · 免费开封' : `还剩 ${esc(item.remaining_days)} 天`}</span>
        </div>
        <div class="small muted velvet-wish-meta">我的存折：${esc(({EDITING:'可继续写',EXPIRED:'未完成，已到截止',SEALED:'已封存',NONE:'仅收礼或便笺'})[item.my_wish_status]||item.my_wish_status)} · 收到便笺 ${esc(item.received_notes_count)} · 礼物 ${esc(item.received_gifts_count)} · 朋友祝福 ${esc(item.blessing_count)} · 短信提醒 ${esc(({ACTIVE:'已开启',SENDING:'发送中',UNKNOWN_PENDING_QUERY:'发送结果待核对',CANCELLED:'已取消',NOT_SUBSCRIBED:'未开启',SENT:'已发送',FAILED:'发送失败'})[item.sms_reminder_status]||item.sms_reminder_status)}</div>
      `;
      const actions = document.createElement('div');
      actions.className = 'row';
      const addCard = (label, type, url) => {
        const b=document.createElement('button'); b.className='btn small'; b.textContent=label;
        b.onclick=()=>showShareCard(type,url,new URL('/h5',location.origin).href);
        actions.append(b);
      };
      const expiredEmpty=item.my_wish_status==='EXPIRED'&&!item.has_unlockable_content;
      if(expiredEmpty)card.textContent='填写已截止，未封存且暂无可读内容。';
      if (item.can_save_return_card&&!expiredEmpty) {
        addCard('保存我的回访凭证','回访凭证 · '+item.unlock_date,
                item.product_version===2&&item.sealed_wish_id?'/api/hope/tickets/'+item.sealed_wish_id+'/png':
                  '/api/hope/experiences/'+item.experience_id+'/return-card.png');
        if(item.product_version!==2&&item.can_share_reminder_card)addCard('分享开封提醒卡','开封提醒 · '+item.unlock_date,'/api/hope/experiences/'+item.experience_id+'/return-card.png?reminder=true');
      }
      if (item.my_seat_id && item.my_wish_status === 'EDITING') {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '继续写愿望';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        if(j){b.textContent='继续写';main=b;}else actions.append(b);
      }
      if (item.sealed_wish_id && !item.is_unlocked) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '查看纪念票 / 祝福卡';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        if(j){b.textContent='查看纪念票';main=b;}else actions.append(b);
      }
      if(resumed)actions.append(reportControl('INVITE_CARD',claimedInvite.inviteId,'邀请卡',claimedInvite.token));
      if (item.is_buyer) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = expiredEmpty?'历史邀请':item.product_version===2?'我的邀请':'我送出的愿望';
        b.onclick = () => loadSentSeats(item.experience_id);
        actions.append(b);
      }
      // Fix I03 & I05: Independent sealed notes (pick ANY companion in 2-6 group) & ALL live shared items!
      let liveBox = null;
      if (item.write_window_active && item.companions_for_notes && item.companions_for_notes.length) {
        let compSelect = null;
        if (item.companions_for_notes.length > 1) {
          compSelect = document.createElement('select');
          compSelect.className = 'btn small';
          compSelect.setAttribute('aria-label', '选择同伴');
          item.companions_for_notes.forEach(c => {
            const opt = document.createElement('option');
            opt.value = String(c.user_id);
            const duplicate=item.companions_for_notes.some(other=>other.user_id!==c.user_id&&other.display_name===c.display_name);
            opt.textContent = c.display_name+(duplicate?'（第 '+c.seat_index+' 席）':'');
            compSelect.append(opt);
          });
          actions.append(compSelect);
        }

        const bNote = document.createElement('button');
        bNote.className = 'btn small'; bNote.textContent = '给同伴寄密封便笺';
        bNote.onclick = async () => {
          const chosenId = compSelect ? Number(compSelect.value) : item.companions_for_notes[0].user_id;
          const comp = item.companions_for_notes.find(c => c.user_id === chosenId);
          if(!comp)return toast('同伴列表已更新，请重新选择。');
          await writeCompanionNote(item,comp);
        };
        actions.append(bNote);

        liveBox = document.createElement('div');
        liveBox.hidden = true;
        liveBox.className = 'small';
        const bLive = document.createElement('button');
        bLive.className = 'btn small'; bLive.textContent = '查看同伴分享';
        bLive.onclick = async () => {
          try {
            const live = await api(`/api/hope/experiences/${item.experience_id}/shared-live`);
            if (!live.items.length) {
              liveBox.hidden = true;
              return toast('暂无同伴正在分享的愿望句子');
            }
            liveBox.hidden = false;
            liveBox.replaceChildren(...live.items.map(s => {
              const row = document.createElement('div');
              row.className = 'notice-box';
              const who=s.author_display_name, seatSuffix=Number.isInteger(s.author_seat)?'（第 '+s.author_seat+' 席）':'';
              row.innerHTML = `<strong>${esc(who+seatSuffix)}</strong>：「${esc(s.sentence)}」`;
              const btn = document.createElement('button');
              btn.className = 'btn small j-live-reply'; btn.textContent = '回应 '+who;
              btn.setAttribute('aria-description',who+seatSuffix);
              btn.onclick = liveReply(s,item.experience_id,true);
              row.append(btn);
              return row;
            }));
          } catch (e) { toast(e.message); }
        };
        actions.append(bLive);
      }
      if (item.is_unlocked && item.has_unlockable_content) {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '免费开封';
        b.onclick = () => loadUnlock(item.experience_id, item.sealed_wish_id);
        if(j&&item.has_unlockable_content){
          const letters=window.HopeFolio.letterProgress(item);
          b.textContent=item.wish_opened||letters==='read'?'回看':letters==='remaining'?'继续拆':'打开';
          if(!item.wish_opened&&letters!=='read'&&letters!=='remaining')b.onclick=()=>loadHome('arrival',item.experience_id);
          main=b;
        }else actions.append(b);
      }
      if(item.has_unlockable_content&&!item.is_unlocked){
        const wx=document.createElement('button');
        wx.className='btn small';wx.textContent=session.wx_reminder_once?'开封时微信提醒我':'查看微信提醒状态';
        if(item.product_version===2){wx.textContent='设置提醒';wx.onclick=()=>reminderSettings(item);}
        else wx.onclick=()=>wechatReminder(item);
        actions.append(wx);
      }
      // Fix I03 & I05: Keep "取消短信提醒" available for ALL 3 active statuses (ACTIVE / SENDING / UNKNOWN_PENDING_QUERY) regardless of unlock date!
      const cancellableSmsStatuses = ['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'];
      const hasReminderPanel=item.product_version===2&&!item.is_unlocked&&item.has_unlockable_content;
      if (!hasReminderPanel&&cancellableSmsStatuses.includes(item.sms_reminder_status)) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '取消短信提醒';
        b.onclick = () => toggleSmsReminder(item.experience_id, item.sms_reminder_status);
        actions.append(b);
      } else if (!hasReminderPanel&&canSubscribe(item)) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '开封时发短信提醒我';
        b.onclick = () => toggleSmsReminder(item.experience_id, item.sms_reminder_status);
        actions.append(b);
      }
      if(item.product_version===2){
        if(item.is_buyer&&item.has_unlockable_content){
          const copy=document.createElement('button');copy.className='btn small';copy.textContent='复制提醒文字';
          copy.onclick=async()=>{
            const message='我们约好在 '+item.unlock_date+' 免费开封，请用原微信从 '+new URL('/h5',location.origin).href+' 回到我的存折。';
            try{await navigator.clipboard.writeText(message);toast('已复制提醒文字');}
            catch(error){await inform('请长按复制提醒文字',message);}
          };
          actions.append(copy);
        }
        if(!item.is_buyer){
          const help=document.createElement('button');help.className='btn small';help.textContent='本笔求助与进度';
          help.onclick=()=>participantHelp(item.experience_id);
          actions.append(help);
        }
      }
      if(item.product_version===2 || data.can_delete_all_private_content===false){
        // The last completed receipt is history, not a prohibition on
        // applying for subsequently created content. The service owns the
        // scope and admission; do not inspect/infer private content locally.
        const controls=document.createElement('div');controls.className='j-scoped-privacy';
        const receipt=document.createElement('button');receipt.type='button';receipt.className='btn small j-delete-receipt';receipt.disabled=true;
        const remove=document.createElement('button');remove.type='button';remove.className='btn small';
        const prior=document.createElement('p');prior.hidden=true;prior.className='j-delete-history';
        controls.append(prior,receipt,remove);
        const epoch=viewEpoch,valid=()=>viewEpoch===epoch&&!stopped&&!parked&&controls.isConnected;
        let busy=false,lastCompleted='',current={request_no:item.deletion_request_no,status:item.deletion_request_status||(!item.deletion_request_no?'NONE':'PENDING')};
        function update(next){
          current=next;
          if(next.status==='COMPLETED'&&next.request_no)lastCompleted=next.request_no;
          receipt.hidden=!next.request_no;
          receipt.textContent=next.request_no?(next.status==='COMPLETED'?'本笔私密内容删除已完成 ':next.status==='PENDING'?'已受理删除申请 ':'本笔删除申请状态待核实 ')+next.request_no:'';
          prior.hidden=!lastCompleted||lastCompleted===next.request_no;
          prior.textContent=lastCompleted?'此前已完成删除：'+lastCompleted:'';
          remove.hidden=!['NONE','COMPLETED'].includes(next.status);
          remove.textContent=next.status==='COMPLETED'?'再次申请删除本笔私密内容':'申请删除本笔私密内容';
          remove.disabled=busy||remove.hidden;
        }
        update(current);
        remove.onclick=async()=>{
          if(busy||remove.disabled||!valid())return;
          busy=true;update(current);
          try{
            const latest=await api('/api/hope/experiences/'+item.experience_id+'/privacy-request','GET',undefined,undefined,'inline');
            if(!valid())return;
            update(latest);
            if(!['NONE','COMPLETED'].includes(current.status))return;
            const repeat=current.status==='COMPLETED';
            const message=(repeat?'此前的申请已办结。若本笔后来又有新的私密内容，可再次申请。':'')+'涉及本人草稿、问答、愿望与后来记录，可能影响双方祝愿。受理后先核对影响，日期和权限保持不变。';
            if(!await decide(repeat?'再次申请删除本笔记录':'申请删除本笔记录',message,'提交申请')||!valid())return;
            const req=await api('/api/hope/privacy/delete-mine','POST',{impact_acknowledged:true,experience_id:item.experience_id},undefined,'inline');
            if(!valid())return;
            update(req);
            if(req.status==='PENDING')toast('已受理，尚未删除。编号 '+req.request_no);
          }catch(e){if(valid()&&e.name!=='StalePage')toast(e.message);}
          finally{busy=false;if(valid())update(current);}
        };
        actions.append(controls);
      }
      if(j){
        const framed=j.archiveCard(item,main,[...actions.children]);
        if(liveBox)framed.append(liveBox);
        return framed;
      }
      card.append(actions);
      if (liveBox) card.append(liveBox);
      return card;
    });
    const paging=[offset>0&&['上一页',Math.max(0,offset-40)],data.next_offset!=null&&['下一页',data.next_offset]].filter(Boolean);
    const pager=paging.length?document.createElement('nav'):null;
    if(pager)pager.setAttribute('aria-label','愿望记录分页');
    paging.forEach(([title,n])=>{const btn=document.createElement('button');btn.type='button';btn.className='btn';btn.textContent=title;
      btn.onclick=()=>loadHome('',null,n,purchaseFilter);pager.append(btn);});
    if(!j){list.replaceChildren(...cards,...(pager?[pager]:[]));return;}
    const buyer=data.items.find(x=>x.is_buyer&&x.write_window_active&&x.available_count>0);
    // A full legacy order can still have invitations to manage or notes to send.
    const legacyOrders=data.items.filter(x=>x.is_buyer&&x.product_version===1);
    const history=!buyer&&(legacyOrders.find(x=>x.write_window_active)||legacyOrders.find(x=>x.has_unlockable_content));
    const hasOrders=data.items.some(x=>x.is_buyer);
    const pending=(data.pending_orders||[]).map(order=>{
      const unresolved=order.pay_status==='UNPAID';
      const label=unresolved?'付款确认中':'付款待核实';
      const section=j.node('section','book-pending',j.node('strong','',label),
        j.node('p','','订单尾号 '+order.out_trade_no.slice(-4)+' · '+fenToYuan(order.amount_fen)),
        j.primary(unresolved?'查原单':'查看订单',()=>unresolved?
          loadCheckout({checkOrder:order.out_trade_no}):loadOrders(order.out_trade_no)));
      return section;
    });
    const modern=data.can_delete_all_private_content===false||!!pending.length||purchaseFilter!==null||!data.items.length||data.items.some(x=>x.product_version===2);
    if(pager)cards.push(pager);
    const shareLink=j.node('p','explain');shareLink.setAttribute('role','status');
    const extra=j.node('details','j-privacy',j.node('summary','','其他服务'),
      j.node('div','j-archive-menu',
        !modern&&hasOrders&&j.secondary('许愿选购',loadCheckout),
        !pending.length&&(hasOrders||!modern)&&j.link('再次许愿','/h5/renew','secondary'),
        j.button('把时光存折介绍给朋友',async()=>{
          await $('btn-share-acquire').onclick();shareLink.textContent=$('share-acquire-out').textContent;
        },'secondary'),shareLink,
        allowWholeAccount&&j.button('删除我的私密愿望内容',()=>$('btn-delete-mine').onclick(),'secondary')));
    // Keep the reader's tab for this pagination chain only. Entering the
    // archive anew (including after a change of identity) uses its own default.
    list.replaceChildren(j.archive(cards,{modern,pending,
      initialFilter:purchaseFilter||'all',onFilter:type=>loadHome('',null,0,type),orders:()=>loadOrders(),vendor:null,
      sent:buyer?()=>loadSentSeats(buyer.experience_id):null,
      history:history?()=>loadSentSeats(history.experience_id):null,canSubscribe:data.items.some(canSubscribe),
      offer:pending.length?null:hasOrders?j.primary('查看订单',()=>loadOrders()):j.primary('许愿选购',loadCheckout),extra,back:resumed?homeBack:()=>loadCheckout(),
      backLabel:resumed?'全部历史记录':null,scoped:resumed}));
  }

  function reminderSettings(item){
    const epoch=viewEpoch,owner=sessionOwner(session),ok=()=>viewEpoch===epoch&&!stopped&&!parked&&owner===sessionOwner(session);
    const path='/api/hope/experiences/'+item.experience_id;
    return window.HopeFolio.reminder(item,{valid:ok,mock:session.mock,
      state:()=>api(path+'/wechat-reminder','GET',undefined,undefined,'inline'),
      wechat:()=>wechatReminder(item),
      smsStatus:()=>readSmsStatus(item.experience_id),
      request:phone=>api('/api/hope/sms/verify-code','POST',{phone,experience_id:item.experience_id},undefined,'inline'),
      save:(phone,code)=>api(path+'/sms-reminder','POST',{phone,code},undefined,'inline'),
      cancelSms:()=>api(path+'/sms-reminder','DELETE',undefined,undefined,'inline')});
  }

  async function wechatReminder(item){
    const path='/api/hope/experiences/'+item.experience_id+'/wechat-reminder';
    const epoch=viewEpoch;
    const valid=()=>epoch===viewEpoch&&!stopped&&!parked;
    let saving=false;
    try{
      const state=await api(path,'GET',undefined,undefined,'inline');
      const once=state.mode==='one_time';
      const follow=once?'':state.following===true?'已关注「元漫科技」。':state.following===false?
        '还未关注。请在微信搜索服务号「元漫科技」并关注，回来后再点微信提醒。':'暂时无法核实关注状态。请在微信搜索服务号「元漫科技」。';
      const active=state.status==='ACTIVE';
      const ready=state.available&&(once||state.following===true);
      const message=active?(ready?'已开启开封日微信提醒，开封当天只提醒你一次。':'已记录你的选择，目前无法确认能否发送。'):
        !state.available?'微信提醒暂未开放。请保存凭证，也可单独选择短信提醒。':
        ready?'开封当天（'+item.unlock_date+'），仅通过服务号提醒你一次。':'关注不会自动开启提醒。';
      if(!active&&!ready){
        await inform('微信提醒',follow+message);return;
      }
      if((active||!once)&&!await decide('微信提醒',follow+message,active?'取消微信提醒':'开封时用微信提醒我'))return;
      if(!valid())return;
      saving=true;
      const updated=await api(path,active?'DELETE':'POST',active?undefined:{once_on_unlock_day:true},undefined,'inline');
      if(!active&&once){
        if(!valid()||updated.status!=='REQUIRES_CONFIRMATION')throw Error();
        const next=new URL(updated.authorization_url);
        if(next.origin!=='https://mp.weixin.qq.com'||next.pathname!=='/mp/subscribemsg'||
           next.hash!=='#wechat_redirect'||next.username||next.password)throw Error();
        location.assign(next.href);return;
      }
      if(updated.status!==(active?'CANCELLED':'ACTIVE'))throw Error();
      await inform(active?'已取消微信提醒':'已开启微信提醒',
        active?'短信提醒的选择不变。':'仅在开封当天提醒一次。请保持关注并保存回访凭证。','知道了');
    }catch(err){
      if(!valid()||err.name==='StalePage')return;
      await inform('微信提醒',saving?
        (err.status===409||err.status===503?err.message:'操作结果尚未确认，请回到我的存折核对。'):
        '暂时无法核实提醒状态。请保存回访凭证，不影响免费开封。','知道了');
    }
  }

  async function toggleSmsReminder(expId, currentStatus) {
    try {
      if (['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'].includes(currentStatus)) {
        const receipt=await api(`/api/hope/experiences/${expId}/sms-reminder`, 'DELETE');
        if(receipt?.cancelled===true){await loadHome();toast('已取消开封短信并清理手机号');}
        else{await loadHome();toast('本次未取消开封短信，请查看当前提醒状态。');}
        return;
      }
      if(window.HopeJMine)return loadHome('reminder',expId);
      const [phone]=await mobile.form('开封时发短信提醒我',[field('本人 11 位手机号',{type:'tel',mode:'tel',autocomplete:'tel-national',pattern:'1[0-9]{10}',max:11,required:true})],'获取验证码','只用于本单的一次提醒，不开启也能免费开封。')||[];
      if (!phone) return;
      const delivery=await api('/api/hope/sms/verify-code', 'POST', { phone, experience_id: expId });
      const [code]=await mobile.form('验证本人手机号',[field('6 位验证码',{mode:'numeric',autocomplete:'one-time-code',pattern:'[0-9]{6}',max:6,required:true})],'开启短信提醒',session.mock?'模拟环境，不发送真实短信。':delivery.delivery_status==='UNKNOWN'?'短信提交结果尚未确认。若收到，请使用 5 分钟内的验证码；请勿立即重发。':'请使用 5 分钟内收到的验证码。')||[];
      if (!code) return;
      await api(`/api/hope/experiences/${expId}/sms-reminder`, 'POST', { phone, code });
      toast('已开启短信提醒');
      return loadHome();
    } catch (e) { toast(e.message); }
  }

  $('btn-share-acquire').onclick = async () => {
    const qrPath='/api/hope/cards/qr.png?kind=product_intro',ready=await prepareGiftShare('42',qrPath);
    if(!ready)return;
    const url = new URL('/h5/share', location.origin).href;
    $('share-acquire-out').textContent = '普通产品介绍，不含私人邀请。';
    showShareCard('明年的你，还想要同一件事吗？',qrPath,url,'和 AI 聊清真正想要的，锁上礼盒。一年后，拆开看看今天的自己。',false,null,ready);
    resetJShare=window.HopeGiftArt.intro(ready, async () => {
      if(!navigator.share)return toast('可在微信右上角转发，或复制介绍链接。');
      try{await navigator.share({title:'时光存折',text:'给一年后的自己留一份礼物',url});}
      catch(err){if(err.name!=='AbortError')toast('可复制下方介绍链接。');}
    });
  };
  const renewWish=()=>location.assign('/h5/renew');
  $('btn-renew-wish').onclick=renewWish;
  $('btn-delete-mine').onclick = async () => {
    if (!await decide('删除我的私密愿望','将删除你的愿望正文、草稿与问答记录，不能恢复。不影响他人已收到的独立内容与依法留存的交易记录。','确认删除')) return;
    try {
      clearPrivateStudioDom();
      const res = await api('/api/hope/privacy/delete-mine', 'POST', { impact_acknowledged: true });
      clearShareCard();wipePanels();
      const wasMock=session.mock;
      if(!wasMock){
        const receipt='受理编号：'+res.request_no+'。你的旧会话已注销；订单记录仍可从微信重新进入查看。';
        stopSession(receipt);
        $('session-message').textContent='私密内容已删除。';
        $('session-recovery-hint').hidden=true;
        $('session-reenter').textContent='完成后重新进入';
        await inform('私密内容已删除',receipt,'完成后重新进入');
        if(!parked)location.assign('/h5');
        return;
      }
      toast('已完成删除，受理编号：' + res.request_no);
      return loadHome();
    } catch (e) { toast(e.message); }
  };


  // J is a presentation layer over these same version-checked studio commands.
  // Keep transient editor state in memory; clear it with the existing seat epoch.
  let journey=window.HopeJJourney;
  let jStudio=null,pendingReplyReload=null;
  let guideStep=0, guideAvailable=true, guideBusy=false, starterIndex=0, legacyFeedback=false,legacyPersistedInput='';
  const guideStarters=['明年这个时候，你最希望有什么不一样，或者有什么能一直不变？',
    '过去一年，有没有一个瞬间，你希望以后还能再有一次？','如果能少一件烦心事，你想先放下哪件？'];
  // Only the two in-studio, explicitly authorized readbacks transfer an
  // unsaved reply across a studio epoch. Normal navigation/exit never calls
  // this helper. The server's separate reply version, not the changed wish
  // version, determines whether the local letter still belongs to this seat.
  function carryReplyForReload(){
    const current=jStudio;
    if(!current?.modern||!current.inviteId||!current.replyEdit||current.replyEdit.version!==current.replyVersion)return null;
    return {owner:sessionOwner(session),seat:activeSeatId,exp:activeExpId,inviteId:current.inviteId,version:current.replyVersion,
      edit:{...current.replyEdit},uncertain:current.replyUncertain};
  }
  function studioHasLocalEdits(){
    if(!studioReady||studioSealed)return false;
    const view=$('view-studio');
    const visible=selector=>Array.from(view.querySelectorAll(selector)).find(el=>el.getClientRects().length);
    const wish=visible('#j-wish')||$('draft-text');
    if(wish.value.trim()!==seenText)return true;
    if(jStudio?.replyEdit&&(jStudio.replyEdit.body!==(jStudio.reply.body||'')||jStudio.replyEdit.signature!==(jStudio.reply.signature||'')))return true;
    if(!jStudio){const pending=(visible('#ai-input')?.value||'').trim();return Boolean(pending&&pending!==legacyPersistedInput);}
    const editor=visible('#j-idea, #j-feedback, #j-followup');
    const choice=visible('input[name="j-answer"]:checked');
    // Both captures happen on button actions. A tab change must read a live edit
    // even when the user never pressed Next. A cleared visible input wins.
    const values=editor?[editor.value]:choice?[jStudio.options[Number(choice.value)]]:[jStudio.input,jStudio.feedback];
    return values.some(value=>value?.trim() && value.trim()!==(jStudio.persistedInput||'').trim());
  }
  // A reply can be lost after commit. Accept only this exact successor and content.
  async function persistEdit(path,body,readPath,reconcile){
    try{return await api(path,'PUT',body,undefined,'inline');}
    catch(error){
      if(error.name==='StalePage'||(error.status&&error.status<500&&error.status!==409))throw error;
      const receipt=await api(readPath,'GET',undefined,undefined,'inline');
      const confirmed=reconcile(receipt);
      if(!confirmed)throw error;
      return confirmed;
    }
  }
  function studioQueue(state){
    const seat=activeSeatId,epoch=studioEpoch;
    const current=()=>state===jStudio&&epoch===studioEpoch&&seat===activeSeatId&&!studioSealed;
    return window.HopeAutosave.create(current,async edit=>{
      const path='/api/hope/seats/'+seat;
      if(textSize(edit.text)>500)throw Error('请缩短到 500 字以内');
      if(edit.stage==='ready'){
        if(edit.text===seenText)return;
        const version=seenVersion;
        const result=await persistEdit(path+'/draft',{wish_text:edit.text,expected_draft_version:version},path+'/draft',
          d=>d.status==='EDITING'&&d.draft_version===version+1&&d.current_wish===edit.text?d:null);
        if(!current())throw stale();
        seenVersion=result.draft_version;seenText=edit.text;
        if(!result.analysis_valid)state.analysis='';
        state.revisitValid=result.revisit_valid;
        state.unsavedOriginal=!result.analysis_valid&&state.candidate!==edit.text;
      }else{
        const revision=state.unsentRevision;
        const result=await persistEdit(path+'/unsent',{...edit,revision,
          expected_draft_version:seenVersion,expected_step:guideStep},path+'/draft',
          d=>d.status==='EDITING'&&d.unsent_revision===revision+1&&d.guide_step===guideStep&&
            d.draft_version===seenVersion&&(d.unsent?.text||'')===edit.text?{revision:d.unsent_revision}:null);
        if(!current())throw stale();
        state.unsentRevision=result.revision;state.persistedInput=edit.text;
      }
    },(message,retry)=>{
      const status=$('j-unsaved');
      if(!status||!current())return;
      status.hidden=false;status.textContent=message;
      if(retry){
        const button=document.createElement('button');button.type='button';button.textContent='重试';
        button.onclick=retry;status.append(' ',button);
      }else if(message.includes('版本已变')){
        const button=document.createElement('button');button.type='button';button.textContent='重新核对';
        button.onclick=async()=>{
          if(await decide('重新读取草稿？','本页未保存的修改将丢失，请先复制需要保留的文字。','重新读取')&&current()){
            state.saveQueue.stop();await openStudio(seat,activeExpId);
          }
        };
        status.append(' ',button);
      }
    });
  }
  function renderJStudio(stage=jStudio?.stage) {
    if(!journey||!jStudio||!studioReady||studioSealed||$('view-studio').hidden)return;
    const current=jStudio, epoch=studioEpoch;
    const isCurrent=()=>epoch===studioEpoch&&jStudio===current&&studioReady&&!studioSealed;
    const readInput=root=>{
      const free=root.querySelector('#j-idea, #j-feedback, .j-other-answer:not([hidden]) textarea');
      if(free)return free.value;
      const option=root.querySelector('input[name="j-answer"]:checked');
      return option?current.options[Number(option.value)]||'':'';
    };
    const capture=root=>{
      if(['opening','questioning','feedback'].includes(stage)) current.input=readInput(root);
      if(stage==='questioning')current.selectedAnswer=root.querySelector('input[name="j-answer"]:checked')?.value??null;
      const editor=root.querySelector('#j-wish');
      if(editor)$('draft-text').value=editor.value;
    };
    const advance=(root,finish=false)=>{
      capture(root);
      const consent=root.querySelector('#folio-consent');
      if(consent&&current.input.trim()&&!current.consented){
        if(!consent.reportValidity())return;
        current.consented=true;
      }
      $('ai-input').value=current.input;
      return sendAi(finish);
    };
    const show=next=>{current.stage=next;renderJStudio(next);};
    const use=async value=>{
      if(!textSize(value))return toast('请先写一句，或挑一句自己说过的话');
      if(textSize(value)>500)return toast('请先把原话缩短到 500 字以内');
      const edit=$('draft-text').value;
      if(edit.trim() && edit.trim()!==seenText && edit!==value &&
        !await decide('替换尚未保存的正文','当前还未保存的正文将被替换。','使用这句'))return;
      if(!isCurrent()||guideBusy)return;
      $('draft-text').value=value;
      current.unsavedOriginal=true;
      show('ready');
      $('j-wish')?.focus();
    };
    const hand=async root=>{
      capture(root);
      const existing=$('draft-text').value;
      if(existing.trim()){
        if(current.input.trim()&&current.input.trim()!==existing.trim()){
          rememberPhrase(current.input.trim());
          guideStatus('原正文未替换。刚写的这句在下方，可以自己选用。');
        }
        show('ready');$('j-wish')?.focus();return;
      }
      if((current.input||'').trim())return use(current.input);
      current.unsavedOriginal=true;
      show('ready');
      $('j-wish')?.focus();
    };
    const tone=async()=>{
      if(!isCurrent()||guideBusy)return;
      if(textTrim($('draft-text').value)!==seenText)return toast('正在保存，请稍后再试。');
      window.scrollTo(0,0);
      await switchTone();
      if(isCurrent())renderJStudio();
    };
    const audience=async()=>{
      const targets=[...$('share-companions').querySelectorAll('button')];
      if(!targets.length)return inform('提前分享这一句','暂无已领取的自填同伴可分享。','返回');
      if(!$('draft-text').value.trim())return toast('请先写下一句愿望');
      // A choice opens J17 only. The original button still owns the authorized recipient and confirmation.
      const choices=targets.map((b,i)=>({label:b.textContent,value:String(i)}));
      const [choice]=await mobile.form('提前分享这一句',[field('先让谁读到？',{required:true,choices})],
        '核对分享对象','只分享正文，问答与简析保密。下一步再确认发送。')||[];
      if(!isCurrent()||!choice||guideBusy)return;
      const button=targets[Number(choice)];
      if(!button||!button.isConnected)return toast('同伴列表已更新，请重新选择。');
      await button.onclick();
      if(isCurrent())renderJStudio();
    };
    if(current.modern&&stage==='ready')window.HopeParcel?.preload();
    const needsGuide=current.modern&&!current.guideReceived&&!current.exhausted;
    const status=needsGuide&&!guideAvailable?'尚未完成梳理，暂时无法继续。请从原单求助。':stage==='paused'?current.failure?.message:current.message;
    const canGuide=guideAvailable&&!guideBusy&&!current.needsReload;
    const h={
      entry:()=>showShareCard('保存入口','/api/hope/cards/qr.png?kind=return_entry',new URL('/h5',location.origin).href,'长按保存图片。用原微信扫一扫，从相册选图即可回来。'),
      mine:loadHome,orders:()=>loadOrders(current.paidOrder?.out_trade_no||''),
      invite:current.gifts>0?()=>loadSentSeats(activeExpId):null,
      earlier:current.history.length?async root=>{
        capture(root);
        const last=[...current.history].reverse().find(t=>t[0]==='你说');
        if(!last||!isCurrent())return;
        const [revised]=await mobile.form('回到上一答',[field('上次你说',{long:true,max:500,required:true,value:last[1]})],
          '带回这次对话','更正会作为新的补充，不会改写已经发送的回答。你确认发送前不会调用 AI。')||[];
        if(!isCurrent()||!revised||revised===last[1])return;
        const correction=revised;
        if(current.input?.trim()&&current.input.trim()!==last[1]&&
          !await decide('替换这次未发送的输入？','尚未发送的这句话会保留在自己的原话中。','替换'))return;
        if(!isCurrent())return;
        if(current.input?.trim())rememberPhrase(current.input.trim());
        current.selectedAnswer=null;current.input=correction;current.revisingPrevious=true;
        show(stage==='ready'?'feedback':'questioning');
        $('j-followup')?.focus();
      }:null,
      back:async root=>{
        capture(root);
        if(stage==='feedback'){current.feedback=current.input;current.input='';show('ready');return;}
        if(studioHasLocalEdits()){
          if(!await decide('离开写愿望？','已经保存的草稿和对话仍在。本页未保存的改动不会保留。','离开'))return;
        }
        if(isCurrent())return loadHome();
      },
      ask:canGuide?root=>advance(root):null,
      finish:canGuide?root=>advance(root,true):null,
      keep:!needsGuide&&!guideBusy?root=>use(readInput(root)||current.input):null,
      phrase:!needsGuide&&!guideBusy?(root,evt,button)=>use(current.phrases[Number(button.dataset.phrase)]):null,
      hand:!needsGuide&&!guideBusy?hand:null,
      save:!guideBusy?async root=>{capture(root);await $('btn-save-draft').onclick();if(isCurrent())renderJStudio();}:null,
      feedback:canGuide?root=>{capture(root);current.input=current.feedback||'';show('feedback');$('j-feedback')?.focus();}:null,
      inspire:root=>{capture(root);current.starter=(current.starter+1)%guideStarters.length;renderJStudio();$('j-idea')?.focus();},
      leaveCorrection:root=>{
        if(!current.revisingPrevious)return;
        const text=root.querySelector('#j-followup')?.value.trim()||current.input?.trim();
        if(text)rememberPhrase(text);
        current.revisingPrevious=false;current.input='';current.selectedAnswer=null;
      },
      other:root=>{
        if(current.revisingPrevious){h.leaveCorrection(root);const note=root.querySelector('.folio-correction');if(note)note.hidden=true;const input=root.querySelector('#j-followup');if(input)input.value='';}
        const box=root.querySelector('.j-other-answer');
        box.hidden=false;
        current.selectedAnswer=null;
        root.querySelectorAll('input[name="j-answer"]').forEach(radio=>radio.checked=false);
        box.querySelector('textarea').focus();
      },
      retry:canGuide&&current.failure?.retry?()=>{
        $('ai-input').value=current.failure.input;
        return sendAi(current.failure.finish,current.failure.requestId,current.failure.editorText,current.failure.editorFeedback,current.failure);
      }:null,
      reload:current.needsReload?async root=>{
        capture(root);
        const text=$('draft-text').value;
        const input=current.input;
        const seat=activeSeatId, exp=activeExpId;
        await openStudio(seat,exp,null,carryReplyForReload());
        if(activeSeatId===seat&&studioReady&&!studioSealed&&jStudio){
          if(text.trim()&&text.trim()!==seenText){
            // A stale client must never resubmit its old text with the new server revision.
            rememberPhrase(text.trim());
            guideStatus('已读取最新草稿。原来的文字可从下方选回。');
          }
          if(input.trim()&&current.stage!=='feedback')rememberPhrase(input);
          renderJStudio();
        }
      }:null,
      tone:(!current.modern||current.guideReceived)&&!guideBusy&&!current.needsReload&&!$('btn-tone-gentle').disabled&&$('draft-text').value.trim()?tone:null,
      audience:!current.modern&&!guideBusy?async root=>{capture(root);return audience();}:null,
      restart:guideAvailable&&!guideBusy&&!current.needsReload&&(guideStep||seenText)?restartGuide:null,
      history:current.history.length?()=>inform('最近的问答',current.history.map(t=>t[0]+'：'+t[1]).join('\n\n'),'返回'):null,
      seal:!needsGuide&&!guideBusy?root=>{capture(root);return $('btn-confirm-seal').onclick();}:null,
    };
    if(current.modern&&!guideBusy){
      // Synchronize the visible version before changing screens or handing text to AI.
      for(const key of ['orders','invite','earlier','back','ask','finish','hand','feedback','tone','seal','restart','phrase','keep','mine']){
        const run=h[key];
        if(run)h[key]=async(...args)=>{
          if(current.saveQueue.dirty()&&!await current.saveQueue.flush())return;
          if(isCurrent()&&!guideBusy&&args[0]?.isConnected!==false)return run(...args);
        };
      }
    }
    const root=journey[stage]({
      modern:current.modern,consented:current.consented,revisingPrevious:current.revisingPrevious,gifts:current.gifts,needsGuide,needsReply:!!current.inviteId,date:seenDate,when:nextYear(seenDate)?'明年':'到开封那天',starter:current.starter===0
        ? (nextAnniversary(seenDate)?'明年这个时候':'到开封那天')+'，你最希望有什么不一样，或者有什么能一直不变？'
        : guideStarters[current.starter],input:current.input,previous:current.previous,echoLabel:current.echoLabel,
      unsaved:$('draft-text').value.trim()!==seenText,
      firstAnswer:current.history.filter(turn=>turn[0]==='你说').length===1,
      retryOriginal:stage==='paused'&&current.failure?.input&&current.input.trim()!==current.failure.input.trim(),
      question:current.question,options:current.options,selectedAnswer:current.selectedAnswer,wish:$('draft-text').value,
      analysis:current.unsavedOriginal?'':current.analysis,targets:seenTargets,deadline:current.deadline,
      phrases:current.phrases,status,busy:guideBusy,isTrial:!!current.candidate&&!current.unsavedOriginal,
      hasDraft:!!$('draft-text').value.trim(),canGuide,
    },h);
    if(root&&current.paidOrder&&stage==='opening'&&!current.modern){
      const line=document.createElement('div');line.className='explain';
      line.textContent=(session.mock?'模拟':'')+'付款成功 · '+fenToYuan(current.paidOrder.amount_fen)+' · 截止 '+bjTime(current.deadline);
      const invite=document.createElement('button'),orders=document.createElement('button');
      invite.type=orders.type='button';invite.textContent='先邀请朋友（可请 '+(current.paidOrder.seat_count-1)+' 位）';
      invite.onclick=()=>loadSentSeats(activeExpId);orders.textContent='查订单';orders.onclick=()=>loadOrders();
      line.append(document.createElement('br'),invite,orders);root.querySelector('.paper')?.prepend(line);
    }
    if(current.modern&&root&&!guideBusy){
      const field=root.querySelector('#j-wish,#j-idea,#j-feedback,#j-followup');
      if(field){
        current.saveQueue.bind([field],()=>({stage,text:textTrim(field.value)}));
        if(stage==='ready'&&textTrim(field.value)!==seenText&&!current.needsReload)
          current.saveQueue.change({stage,text:textTrim(field.value)});
      }
    }
    root?.querySelector('#j-wish')?.addEventListener('input',event=>{
      const value=event.target.value;
      $('draft-text').value=value;
      const edited=value.trim()!==seenText;
      if(current.modern&&current.revisitValid&&current.candidate){
        const normalize=text=>text.replace(/[\s\p{P}]/gu,'');
        const message=normalize(value)!==normalize(current.candidate)?'修改正文后，来年将直接读愿望，不再重答旧题。':'';
        let hint=root.querySelector('.revision-impact');
        if(!hint){hint=document.createElement('p');hint.className='revision-impact explain';event.target.closest('.ws-writing')?.after(hint);}
        hint.textContent=message;hint.hidden=!message;
      }
      if(!current.modern)$('j-unsaved').hidden=!edited;
      const analysis=root.querySelector('.thought');if(analysis)analysis.hidden=value.replace(/[\s\p{P}]/gu,'')!==seenText.replace(/[\s\p{P}]/gu,'');
    });
    const incoming=$('incoming-shared-box');
    if(!incoming.hidden && root){
      const extras=document.createElement('details');
      extras.className='j-live-shares';
      const summary=document.createElement('summary');
      summary.textContent='同伴分享给你的一句';
      extras.append(summary);
      for(const legacy of incoming.querySelectorAll('.notice-box')){
        const clone=legacy.cloneNode(true);
        const action=legacy.querySelector('button');
        if(action)clone.querySelector('button').onclick=action.onclick;
        extras.append(clone);
      }
      root.append(extras);
    }
  }

  // ---- 3. Wish Studio (Fixes C10: complete private DOM clear, disable tabs on seal, epoch guard!) ----
  function lockStudioAsSealed(res, celebrate=false) {
    if(jStudio?.modern&&$('toast').textContent==='草稿已保存')$('toast').hidden=true;
    const sealedContext = {modern:jStudio?.modern,inviteId:jStudio?.inviteId,inviter:jStudio?.inviter};
    studioSealed = true;
    clearPrivateStudioDom();
    $('tab-ai').disabled = true;
    $('tab-hand').disabled = true;
    $('studio-ai-panel').hidden = true;
    $('studio-draft-panel').hidden = true;
    $('studio-sealed-panel').hidden = false;
    $('sealed-ticket-meta').textContent = `编号：${res.ticket_no} · 开封日：${res.unlock_date} · 封存时剩余 ${res.remaining_days_at_seal} 天`;
    $('sealed-ticket-img').src = res.ticket_png_url || `/api/hope/tickets/${res.sealed_wish_id}/png`;
    if(res.blessing_card_token){
      const qr=cardImageUrl(res.blessing_qr_url||`/api/hope/cards/blessing/${res.sealed_wish_id}/qr.png`);
      if(qr)$('blessing-qr-img').src=qr.href;
    }
    if(res.blessing_card_token)$('blessing-link').textContent = res.blessing_share_url || new URL(`/h5/b/${res.blessing_card_token}`, location.origin).href;
    if(!journey&&celebrate&&!res.idempotent)velvet?.seal();
    if(journey){
      const myEpoch=studioEpoch, expId=activeExpId;
      const ticketUrl=$('sealed-ticket-img').getAttribute('src');
      let observedDays=!res.idempotent&&celebrate?res.remaining_days_at_seal:null;
      const bless=()=>{
        const friendUI=window.HopeJFriends;
        showShareCard('免费祝福卡',$('blessing-qr-img').src,$('blessing-link').textContent,'',false,friendUI?.blessMeta?.(res.unlock_date,observedDays));
      };
      const save=()=>showShareCard('保存入口',ticketUrl,new URL('/h5',location.origin).href,'长按图片保存。换机后登录原微信，打开扫一扫，从相册识别二维码，进入「我的存折」。');
      const root=journey.sealed({...res,ticketUrl,wxConfigured:session.wx_reminder_configured,wxOnce:session.wx_reminder_once},{mine:loadHome,save,bless:res.blessing_card_token?bless:null});
      const animateSeal=celebrate&&!res.idempotent;
      const sealing=animateSeal&&sealedContext.modern ? window.HopeParcel?.play({
        reverse:true,
        labels:sealedContext.inviteId?['只给自己','写给'+(sealedContext.inviter||'赠礼的人')]:['给明年的自己'],
        valid:()=>myEpoch===studioEpoch&&studioSealed&&!$('view-studio').hidden&&!stopped&&!parked,
      }):null;
      if(animateSeal&&!sealedContext.modern){
        velvet?.seal(root);
        window.HopeJMotion?.parcel(root,'seal');
      }
      const hydrate=()=>api('/api/hope/wishes/mine?experience_id='+expId).then(async list=>{
        if(myEpoch!==studioEpoch||!studioSealed||$('view-studio').hidden||root?.dataset.jPage!=='06')return;
        const item=list.items.find(item=>item.experience_id===expId);
        if(!item)return;
        if(item.product_version===2){
          const F=window.HopeFolio,valid=()=>myEpoch===studioEpoch&&studioSealed&&!$('view-studio').hidden;
          const count=item.is_buyer&&item.write_window_active?item.available_count:0;
          const future=nextYear(item.unlock_date)?'明年':'开封日',self=celebrate&&!res.idempotent?'今天的我。':'当时的我。';
          const settings=()=>reminderSettings(item),invite=()=>loadSentSeats(expId);
          const newPage=F.surface('15',F.bar('')+'<h2>'+(item.is_unlocked?'又见面了，<br>当时的我。':(future+'见，<br>'+self))+'</h2>'+F.lock(item.unlock_date)+
            '<h3 class="ff-opening-date">'+F.e(F.longDate(item.unlock_date))+'</h3><p>'+(item.is_unlocked?'这份礼物已经可以拆开。':'这份礼物就能拆开了。')+'</p>',[]);
          const bar=newPage.querySelector('.ff-bar span');bar.append(F.action('我的存折',loadHome));
          const foot=newPage.querySelector('footer');
          if(item.can_save_return_card){const b=F.action('保存入口',save);b.classList.add('ff-save-ticket');foot.before(b);}
          if(!item.is_unlocked&&item.has_unlockable_content){const caption=document.createElement('p');caption.className='ff-remind-caption';caption.textContent='怕'+future+'忘了？我们可以提醒你。';foot.append(caption,F.action('设置提醒',settings,true));}
          if(count>0)foot.append(F.action('送礼物给朋友　还剩 '+count+' 份',invite));
          newPage.id='j-studio-screen';newPage.dataset.jPage='06';root.replaceWith(newPage);
          if(celebrate&&!res.idempotent&&!item.is_unlocked){
            await sealing;
            if(!valid()||stopped||parked)return;
            // Only one automatic prompt. The save and reminder actions stay on the page.
            if(count>0&&valid()){
              const yes=await giftForm('17','这份礼物，你想送给谁？',[],'写祝福',
                '朋友需在 '+window.HopeGiftFolio.due(item.write_deadline_at)+' 前写完愿望并锁上礼盒。',{back:'稍后再送',count,opening:item.unlock_date});
              if(yes&&valid())return loadSentSeats(expId);
              return;
            }
            if(valid()&&item.can_save_return_card&&await decide('请保存回访凭证','开封日 '+item.unlock_date+'，长按保存后可用原微信扫一扫找回。','保存入口')&&valid())save();
          }
          return;
        }
        // Hydrate available actions in place, preserving the live ticket image,
        // keyboard focus and the just-finished seal animation.
        const days=root.querySelector('.countdown strong');
        if(Number.isSafeInteger(item.remaining_days)){
          observedDays=item.remaining_days;if(days)days.textContent=observedDays;
        }
        if(!item.is_unlocked && item.has_unlockable_content){
          const wx=root.querySelector('[data-j-act="wechat"]');
          wx.hidden=!session.wx_reminder_configured;wx.onclick=()=>wechatReminder(item);
          const reminder=root.querySelector('[data-j-act="reminder"]');
          if(['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY'].includes(item.sms_reminder_status))reminder.lastChild.textContent='取消短信提醒';
          reminder.onclick=()=>toggleSmsReminder(expId,item.sms_reminder_status);
          reminder.hidden=false;
        }
        if(item.is_buyer&&(item.product_version!==2||item.available_count>0)){
          const invite=root.querySelector('[data-j-act="invite"]');
          if(item.product_version===2)invite.textContent='还可以请 '+item.available_count+' 位朋友';
          invite.onclick=()=>loadSentSeats(expId);invite.hidden=false;
        }
        if(item.product_version!==2||!celebrate||res.idempotent||item.is_unlocked)return;
        const stillHere=()=>myEpoch===studioEpoch&&studioSealed&&!$('view-studio').hidden;
        if(await decide('请一定保存回访凭证',
          '开封日 '+item.unlock_date+'，长按保存二维码，到时用原微信扫一扫。','保存凭证')&&stillHere())save();
      }).catch(()=>{
        if(myEpoch!==studioEpoch || !studioSealed || !root?.isConnected || root.querySelector('[data-ticket-retry]'))return;
        const retry=document.createElement('button');retry.type='button';retry.className='btn secondary';
        retry.dataset.ticketRetry='1';retry.textContent='提醒和邀请信息未加载，重新获取';
        retry.onclick=()=>{retry.remove();hydrate();};root.append(retry);
      });
      hydrate();
    }
  }

  let seenVersion, seenText, seenTargets, seenDate;
  let aiIntent=null,toneIntent=null,legacyRetry=null;
  async function openStudio(seatId, expId, paidOrder=null, retainedReply=null) {
    // A failed readback may be retried in the same studio. Keep the carry
    // in memory only while this exact route/owner remains current.
    const candidate=retainedReply||(routeKey===JSON.stringify(['studio',seatId,expId])?pendingReplyReload:null);
    pendingReplyReload=candidate&&candidate.owner===sessionOwner(session)&&candidate.seat===seatId&&candidate.exp===expId?candidate:null;
    clearPrivateStudioDom(true);
    activeSeatId = seatId;
    activeExpId = expId;
    studioSealed = false;
    const myEpoch = studioEpoch;
    showView('studio',seatId,expId);
    if(window.HopeJAssets)await activateScreen('studio');
    const d = await api(`/api/hope/seats/${seatId}/draft`);
    if (myEpoch !== studioEpoch) return;
    retainedReply=pendingReplyReload;pendingReplyReload=null;
    if (d.status === 'SEALED') {
      lockStudioAsSealed(d);
      return;
    }
    if(d.status==='PAIR_UNAVAILABLE'){
      const section=document.createElement('section');section.id='joint-unavailable';section.className='slip';
      const h=document.createElement('h2');h.textContent='这份邀请不能一起锁上了';
      const why=document.createElement('p');why.textContent=d.message;section.append(h,why);
      if(d.current_wish){const details=document.createElement('details'),summary=document.createElement('summary'),body=document.createElement('p');
        summary.textContent='查看我自己的草稿';body.textContent=d.current_wish;details.append(summary,body);section.append(details);}
      const help=document.createElement('button');help.type='button';help.className='btn primary';help.textContent='本笔求助与进度';help.onclick=()=>participantHelp(expId);
      const b=document.createElement('button');b.type='button';b.className='btn';b.textContent='返回我的存折';b.onclick=()=>loadHome('',expId);section.append(help,b);
      $('view-studio').prepend(section);return;
    }
    if (d.status === 'EXPIRED' || d.status === 'DELETED') {
      toast('该愿望已过期或已删除，无法继续编辑');
      return loadHome();
    }
    $('tab-ai').classList.add('active');$('tab-hand').classList.remove('active');
    $('tab-ai').disabled = false;
    $('tab-hand').disabled = false;
    studioReady = true;
    ['btn-save-draft', 'btn-ai-send', 'btn-ai-finish', 'btn-tone-gentle', 'btn-tone-firm', 'btn-confirm-seal']
      .forEach(id => { $(id).disabled = false; });
    $('studio-sealed-panel').hidden = true;
    $('studio-draft-panel').hidden = false;
    $('studio-ai-panel').hidden = false;
    aiIntent=null;toneIntent=null;legacyRetry=null;
    $('studio-meta').textContent = `开封日：${d.unlock_date} · 填写截止：${bjTime(d.write_deadline_at)}`;
    seenVersion = d.draft_version; seenText = d.current_wish || ''; seenDate = d.unlock_date; seenTargets = d.shared_targets || [];
    guideStep=d.guide_step||0;
    guideAvailable=d.guide_available!==false&&d.guide_runtime_available!==false;
    if(journey)jStudio={
      paidOrder,gifts:0,modern:d.product_version===2,guideReceived:d.guide_received,exhausted:d.guide_exhausted,inviteId:d.invite_id,inviter:d.inviter,
      reply:d.reply||{},claimSignature:d.claim_signature,replyVersion:d.reply_version,replyEdit:null,replyUncertain:false,consented:false,
      stage:d.guide_exhausted?'ready':d.product_version===2&&!d.guide_received?'opening':d.pending_question&&guideAvailable?'questioning':d.current_wish?'ready':'opening',
      candidate:d.ai_candidate||'',phrases:[],message:guideAvailable?'':d.guide_available===false
        ?'梳理次数用完了。你的话还在，可以自己改完。':(d.product_version===2&&!d.guide_received?'AI 暂不可用。可先写下想法，稍后再试。':'AI 暂不可用，还可以用原话或自己写。'),
      starter:0,
      input:!d.guide_exhausted&&d.product_version===2&&!d.guide_received?(d.current_wish||d.original_input||''):'',previous:[...(d.recent_guide_history||[])].reverse().find(t=>['USER_INITIAL','USER_ANSWER','USER_FEEDBACK'].includes(t.role))?.content||d.original_input||'',question:d.pending_question?.question||'',
      options:d.pending_question?.options||[],echoLabel:d.followup_count>1?'你最初说':'你刚才说',
      analysis:d.analysis_valid?(d.ai_analysis||''):'',revisitValid:d.revisit_valid,deadline:d.write_deadline_at,
      unsavedOriginal:!!d.current_wish&&!d.analysis_valid&&d.current_wish!==d.ai_candidate,
      history:(d.recent_guide_history||[]).map(t=>[t.role==='AI_ASK'?'AI 提问':'你说',t.content]),
    };
    if(jStudio?.modern){
      jStudio.unsentRevision=d.unsent_revision;
      jStudio.saveQueue=studioQueue(jStudio);
      if(d.unsent?.text&&!d.guide_exhausted){
        if(d.unsent.stage==='feedback'&&jStudio.stage==='ready')jStudio.stage='feedback';
        if(d.unsent.stage===jStudio.stage)jStudio.input=d.unsent.text;
      }
      jStudio.persistedInput=jStudio.input;
    }
    if(jStudio?.modern&&retainedReply&&retainedReply.owner===sessionOwner(session)&&
       retainedReply.seat===seatId&&retainedReply.exp===expId&&retainedReply.inviteId===d.invite_id&&
       retainedReply.version===d.reply_version&&d.status==='EDITING'){
      jStudio.replyEdit=retainedReply.edit;jStudio.replyUncertain=retainedReply.uncertain;
    }
    $('draft-text').value = seenText;
    $('draft-text').disabled = false;
    $('ai-input').disabled = false;
    if (d.mode==='HANDWRITTEN' && d.current_wish && !d.pending_question)$('tab-hand').onclick();
    (d.my_phrases||[]).forEach(rememberPhrase);
    setGuideControls();
    if(d.ai_candidate)$('btn-ai-revise').hidden=false;
    if(d.tone_switch_used){$('btn-tone-gentle').disabled=true;$('btn-tone-firm').disabled=true;}
    if (d.pending_question) {
      $('ai-log').textContent = d.pending_question.question;
      $('ai-options').replaceChildren(...d.pending_question.options.map(opt => { const b = document.createElement('button'); b.textContent = opt; b.onclick = () => { $('ai-input').value = opt; }; return b; }));
    }
    if (d.analysis_valid && d.ai_analysis) {
      $('ai-analysis-box').hidden = false;
      $('ai-analysis-box').textContent = 'AI 简析（仅供参考）：' + d.ai_analysis;
    } else {
      $('ai-analysis-box').hidden = true;
    }

    const sc = $('share-companions');
    const eligible=d.eligible_companions||[];
    if (eligible.length) {
      sc.replaceChildren(...eligible.map(c => {
        const b = document.createElement('button');
        b.className = 'btn small';
        const duplicate=eligible.some(x=>x.user_id!==c.user_id&&x.display_name===c.display_name);
        b.textContent = '给 ' + c.display_name + (duplicate?'（席位 '+c.seat_index+'）':'') + ' 看这一句';
        b.onclick = async () => {
          if (!studioReady || studioSealed || guideBusy || seatId !== activeSeatId || myEpoch !== studioEpoch) return;
          const mySeat = seatId;
          const clickEpoch = studioEpoch;
          const wishText = $('draft-text').value;
          if(!textSize(wishText))return toast('请先写下一句愿望');
          if(textSize(wishText)>500)return toast('愿望正文最多 500 字，请缩短后再继续');
          // Show only people the backend has already marked eligible. This
          // is a single-recipient confirmation, not a new way to pick access.
          const targets=[c,...eligible.filter(item=>item.user_id!==c.user_id)].map((item,i)=>
            '<div class="fieldline"><span>'+esc(item.display_name)+' · 已领取</span>'+
              (i===0?friends.tag('已选择'):'<span>未选择</span>')+'</div>').join('');
          const selection=await friends.form('给 '+c.display_name+' 看这一句',[],'仅分享给'+c.display_name,
            '改稿后，这次分享和回应会失效。对方已经看过的内容无法收回。',
            {id:'17',heading:'分享这一句',intro:friends.ornament('先让谁读到？')+friends.title(wishText,true)+
              friends.explain(['只有你选中的人能提前看到这一句。','问答和分析始终只属于你。'])+friends.seam+targets},async()=>{
              const valid=()=>clickEpoch===studioEpoch && mySeat===activeSeatId && !studioSealed && !guideBusy;
              if(!valid())throw new Error('愿望已切换，请返回重新选择。');
              const saved=await api(`/api/hope/seats/${mySeat}/draft`, 'PUT', {wish_text:textTrim(wishText), expected_draft_version:seenVersion});
              if(!valid())throw new Error('愿望已切换，请返回重新选择。');
              seenVersion=saved.draft_version;seenText=textTrim(wishText);if(saved.shares_invalidated)seenTargets=[];
              await api(`/api/hope/seats/${mySeat}/share`, 'POST', {target_user_id:c.user_id,expected_draft_version:saved.draft_version});
              if(valid() && !seenTargets.some(t=>t.target_user_id===c.user_id))seenTargets.push({target_user_id:c.user_id,target_name:c.display_name});
            });
          if(selection!==null && clickEpoch===studioEpoch)toast('已分享给 '+c.display_name);
        };
        return b;
      }));
    } else {
      sc.textContent = '暂无已领取的自填同伴可分享。';
    }

    const readOptional=promise=>promise.catch(error=>{if(error.name==='StalePage')throw error;return {items:[]};});
    const [live,ownership]=await Promise.all([
      readOptional(api(`/api/hope/experiences/${expId}/shared-live`)),
      d.product_version===2?readOptional(api('/api/hope/wishes/mine?experience_id='+encodeURIComponent(expId))):Promise.resolve({items:[]})]);
    if(myEpoch===studioEpoch&&jStudio&&!studioSealed){
      const item=ownership.items.find(i=>i.experience_id===expId&&i.my_seat_id===seatId&&i.is_buyer&&i.write_window_active);
      jStudio.gifts=item?.available_count||0;
    }
    if (myEpoch !== studioEpoch || studioSealed) return;
    $('incoming-shared-box').hidden = !live.items.length;
    $('incoming-shared-list').replaceChildren(...live.items.map(s => {
      const box = document.createElement('div');
      box.className = 'notice-box';
      box.innerHTML = `<strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」`;
      const btn = document.createElement('button');
      btn.className = 'btn small'; btn.textContent = '当场回应一句';
      btn.onclick = liveReply(s,expId,eligible.length>0);
      box.append(btn);
      return box;
    }));
    renderJStudio();
  }

  $('tab-ai').onclick = () => {
    if (studioSealed) return;
    $('tab-ai').classList.add('active');
    $('tab-hand').classList.remove('active');
    $('studio-ai-panel').hidden = false;
  };
  $('tab-hand').onclick = () => {
    if (studioSealed) return;
    $('tab-hand').classList.add('active');
    $('tab-ai').classList.remove('active');
    $('studio-ai-panel').hidden = true;
  };

  function rememberPhrase(text) {
    if (!text || textSize(text)>500)return;
    if(jStudio&&!jStudio.phrases.includes(text))jStudio.phrases.push(text);
    const list=$('ai-phrase-list');
    if(Array.from(list.children).some(b=>b.textContent===text))return;
    const b=document.createElement('button');b.className='btn small';b.textContent=text;
    b.onclick=()=>useLegacyWords(text);
    list.append(b);$('ai-phrases').hidden=false;
  }
  function guideStatus(message='') {
    $('ai-status').textContent=message;$('ai-status').hidden=!message;
    if(jStudio)jStudio.message=message;
  }
  function setGuideControls() {
    $('btn-ai-send').disabled=guideBusy||!guideAvailable;
    $('btn-ai-finish').disabled=guideBusy||!guideAvailable;
    $('btn-ai-own').disabled=guideBusy;
    $('btn-ai-restart').disabled=guideBusy;
    $('btn-ai-restart').hidden=!guideStep&&!seenText;
  }
  function legacyQuestion(question,options=[]) {
    $('ai-opening').hidden=true;
    $('ai-log').textContent=question;
    $('ai-options').replaceChildren(...options.map(opt=>{
      const b=document.createElement('button');b.textContent=opt;b.className='btn small';
      b.onclick=()=>{if(!guideBusy)$('ai-input').value=opt;};return b;
    }));
  }
  function useLegacyWords(text) {
    if(!studioReady||studioSealed||guideBusy)return;
    if(!textSize(text))return toast('先写一句，或挑一句原话');
    if(textSize(text)>500)return toast('请先把原话缩短到 500 字以内');
    $('draft-text').value=text;
    $('tab-hand').onclick();
    $('ai-analysis-box').hidden=true;
    $('draft-text').focus();
  }
  $('btn-ai-own').onclick=()=>useLegacyWords($('ai-input').value.trim());
  $('btn-ai-starter').onclick=()=>{
    starterIndex=(starterIndex+1)%guideStarters.length;
    $('ai-starter').textContent=guideStarters[starterIndex];
  };
  $('btn-ai-revise').onclick=()=>{
    if(!studioReady||studioSealed||guideBusy)return;
    legacyFeedback=true;
    $('tab-ai').onclick();legacyQuestion('这句里，哪里还差一点？');
    $('ai-input').focus();
  };
  async function restartGuide() {
    if(!studioReady||studioSealed||guideBusy)return;
    const epoch=studioEpoch,seat=activeSeatId,version=seenVersion,step=guideStep;
    const explanation=jStudio?.modern?'将清空本话题未封存的愿望草稿和问答，无法恢复。已经写好的祝愿和回赠草稿、填写截止时间和已用 AI 额度不变。':'将清空这一席未封存的对话和草稿，原分享和回应会失效，无法恢复。填写截止时间和已用 AI 额度不变。';
    if(!await decide('换件事，重新想',explanation,'清空并重新开始'))return;
    if(epoch!==studioEpoch||studioSealed||guideBusy||step!==guideStep||version!==seenVersion)return;
    guideBusy=true;setGuideControls();
    try {
      await api('/api/hope/seats/'+seat+'/ai/restart','POST',{
        expected_draft_version:version,expected_step:step,confirmed_explicitly:true,
      });
      if(epoch===studioEpoch&&!studioSealed)await openStudio(seat,activeExpId,null,carryReplyForReload());
    } catch(e) {
      if(epoch===studioEpoch&&!studioSealed){
        guideStatus(e.message);
        if(jStudio&&e.status===409){jStudio.needsReload=true;jStudio.stage='paused';}
      }
    } finally {
      if(epoch===studioEpoch&&!studioSealed){
        guideBusy=false;setGuideControls();renderJStudio();
      }
    }
  }
  $('btn-ai-restart').onclick=restartGuide;
  async function sendAi(finishNow,retryId=null,retryEditor=null,retryFeedback=null,original=null) {
    if(!studioReady||studioSealed||guideBusy||!guideAvailable)return;
    const text=textTrim($('ai-input').value);
    if(textSize(text)>500)return toast('回答最多 500 字，请缩短后再发送');
    if(!text&&(!finishNow||!guideStep))return toast(finishNow?'先写一点想法，才能试写':'请选择一个回答，或用自己的话写下来');
    const myEpoch=studioEpoch,mySeat=activeSeatId,displayVersion=seenVersion,displayStep=guideStep;
    if(!jStudio&&!retryId&&legacyRetry){
      const r=legacyRetry;
      if(r.input===text&&r.finish===finishNow&&r.displayStep===displayStep&&r.displayVersion===displayVersion
          &&r.liveEditor===$('draft-text').value&&r.feedbackMode===legacyFeedback){
        retryId=r.requestId;retryEditor=r.editorText;retryFeedback=r.editorFeedback;original=r;
      }else{legacyRetry=null;}
    }
    const requestVersion=original?.requestVersion??displayVersion,requestStep=original?.requestStep??displayStep;
    const current=jStudio,wishAtRequest=$('draft-text').value;
    if(current?.modern&&!current.consented){
      if(!await decide('让 AI 帮我梳理','只发送本人这份愿望的相关输入和问答。请不要写姓名、住址或联系方式。祝愿与回赠不会发送。','同意并发送'))return;
      if(myEpoch!==studioEpoch||current!==jStudio)return;
      current.consented=true;
    }
    const unsaved=wishAtRequest.trim()!==seenText;
    const editorText=retryEditor??(current&&wishAtRequest.trim()!==current.candidate?.trim()&&(current.stage==='feedback'||current.editorContext)
      ?textTrim(wishAtRequest):'');
    if(textSize(editorText)>500)return toast('愿望正文最多 500 字，请缩短后再继续');
    const editorFeedback=retryFeedback??(current?.stage==='feedback'||!!current?.revisingPrevious||!current&&legacyFeedback);
    const fingerprint=JSON.stringify([mySeat,requestVersion,requestStep,text,finishNow,editorText,editorFeedback]);
    if(aiIntent&&aiIntent.key!==fingerprint)return toast('上一轮还没核实，请重试原请求或重新打开草稿。');
    if(seenTargets.length&&!aiIntent&&!await decide('继续 AI 引导','若生成新稿，原分享和回应将失效。','继续'))return;
    const valid=()=>myEpoch===studioEpoch&&mySeat===activeSeatId&&!studioSealed;
    if(!valid()||guideBusy||displayVersion!==seenVersion||displayStep!==guideStep)return;
    aiIntent=aiIntent||{key:fingerprint,id:retryId||randId('ai_')};
    const requestId=aiIntent.id;
    guideBusy=true;setGuideControls();
    if(current){
      // During a radio selection keep the answer visible; never silently choose it.
      if(current.failure)current.failure={...current.failure,message:'正在重试…'};
      current.needsReload=false;
    }
    guideStatus(finishNow?'正在试写这一句…':'正在读你的想法…');
    renderJStudio();
    try{
      const res=await api('/api/hope/seats/'+mySeat+'/ai/turn','POST',{
        processing_provider:"deepseek",processing_consent:!!current?.consented,request_id:aiIntent.id,expected_draft_version:requestVersion,expected_step:requestStep,
        user_input:text,finish_now:finishNow,editor_feedback:editorFeedback,...(editorText?{editor_text:editorText}:{}),
      },undefined,current?.modern?'inline':'page');
      if(!valid())return;
      aiIntent=null;legacyRetry=null;
      if(res.draft_version<seenVersion||res.guide_step<guideStep)return;
      const inputEl=document.querySelector('#j-idea, #j-feedback, .j-other-answer:not([hidden]) textarea');
      // A retry uses the same request. Preserve edits made while its first
      // attempt was in flight, even though the paused view is read-only.
      const latestInput=inputEl?.value??(current?.stage==='paused'?current.input:'');
      const newerInput=latestInput.trim()!==text?latestInput:'';
      const liveEditor=document.querySelector('#j-wish');
      if(liveEditor)$('draft-text').value=liveEditor.value;
      const explicitlyRewriting=!!editorText&&(editorFeedback||current?.editorContext);
      // Edits written after the request always win. If the writer expressly
      // asked to revise an already edited sentence, show the returned trial
      // while keeping that manual version as a selectable local alternative.
      const freshEdit=$('draft-text').value!==wishAtRequest;
      const useNewTrial=res.type==='draft'&&explicitlyRewriting&&!freshEdit;
      const localEdit=freshEdit||(unsaved&&!useNewTrial);
      if(useNewTrial&&unsaved)rememberPhrase(wishAtRequest.trim());
      guideStep=res.guide_step??guideStep;
      guideAvailable=res.guide_available!==false;
      if(res.draft_version!==seenVersion)seenTargets=[];
      seenVersion=res.draft_version;
      seenText=res.type==='draft'?res.candidate_wish:(res.current_wish??seenText);
      if(!localEdit)$('draft-text').value=seenText;
      if(!editorFeedback)rememberPhrase(text);
      if(text&&(res.type==='ask'||res.type==='draft'||res.preserved_input===text))legacyPersistedInput=text;
      if(current&&text){
        if(res.type==='ask'||res.type==='draft'||res.preserved_input===text)current.persistedInput=text;
        current.history.push(['你说',text]);
      }
      guideStatus('');
      if(current){current.exhausted=res.guide_exhausted===true;if(['ask','draft'].includes(res.type))current.revisingPrevious=false;}
      if(current&&['ask','draft'].includes(res.type))current.guideReceived=true;
      if(res.type==='ask'){
        legacyFeedback=false;
        legacyQuestion(res.question,res.options);
        if(current){
          current.history.push(['AI 提问',res.question]);
          current.history=current.history.slice(-8);
          current.editorContext=!!editorText;
          Object.assign(current,{stage:'questioning',selectedAnswer:null,question:res.question,options:res.options||[],
            previous:text||current.previous,echoLabel:'你刚才说',input:newerInput,failure:null});
        }
      }else if(res.type==='draft'){
        legacyFeedback=false;
        $('studio-ai-panel').hidden=true;
        $('ai-analysis-box').textContent=res.analysis||'';
        $('ai-analysis-box').hidden=!res.analysis||localEdit;
        $('btn-ai-revise').hidden=false;
        if(current){
          Object.assign(current,{stage:newerInput?'feedback':'ready',candidate:res.candidate_wish,
            analysis:localEdit?'':res.analysis||'',revisitValid:res.revisit_question_turn_id!=null,unsavedOriginal:localEdit,input:newerInput,feedback:'',failure:null,editorContext:false});
          if(localEdit||newerInput)guideStatus('你的新输入还在；试写没有覆盖它。');
          else if(useNewTrial&&unsaved)guideStatus('新试写还未封存。上次手改的正文仍可在本页选回。');
        }
      }else{
        const code=res.error_code,message=current?.modern&&!current.guideReceived&&!current.exhausted
          ?'还没有完成这次梳理，已保留你的输入。请重试，或从我的存折求助。'
          :res.message||'AI 暂时无法继续，可以自己写。';
        guideStatus(message);
        if(!current&&res.retryable===true&&guideAvailable){
          legacyRetry={input:text,finish:finishNow,displayStep:guideStep,displayVersion:seenVersion,liveEditor:$('draft-text').value,
            feedbackMode:legacyFeedback,requestId:res.retry_new_request?null:requestId,editorText,editorFeedback,
            requestStep:res.retry_original_request===false?guideStep:requestStep,
            requestVersion:res.retry_original_request===false?seenVersion:requestVersion};
        }
        if(current){
          if(code==='AI_DAILY_BUDGET'){guideAvailable=false;}
          const retry=res.retryable===true&&guideAvailable;
          Object.assign(current,{stage:'paused',input:newerInput||text||res.preserved_input||current.input,
            failure:{message,retry,input:text,finish:finishNow,requestId:res.retry_new_request?null:requestId,editorText,editorFeedback,
              requestVersion:res.retry_original_request===false?seenVersion:requestVersion,
              requestStep:res.retry_original_request===false?guideStep:requestStep},needsReload:false});
        }
        $('ai-phrases').open=true;
      }
      if(current?.modern&&current.exhausted&&res.type!=='draft'){
        const retained=(newerInput||res.preserved_input||text||current.input||'').trim();
        if(retained)rememberPhrase(retained);
        if(!$('draft-text').value.trim()&&retained){$('draft-text').value=retained;current.unsavedOriginal=true;}
        current.stage='ready';current.failure=null;
        guideStatus('这份愿望的梳理次数已用完。你的话还在，可以自己改完。');
      }else if(!guideAvailable&&res.type==='ask'&&current){
        current.stage='paused';
        current.failure={message:'梳理次数用完了。你的话还在，接下来自己写吧。',retry:false};
      }else if(!guideAvailable&&res.type==='draft'){
        guideStatus('这份愿望的 AI 用量已用完，仍可以亲手修改并封存。');
      }
    }catch(e){
      if(!valid())return;
      const uncertain=!e.status||e.status>=500;
      if(!uncertain)aiIntent=null;
      guideStatus(e.message);
      if(current){
        const latest=document.querySelector('#j-idea, #j-feedback, .j-other-answer:not([hidden]) textarea')?.value;
        current.input=latest||(current.stage==='paused'&&current.input)||text||current.input;
        current.stage='paused';
        current.needsReload=e.status===409;
        current.failure={message:e.message,retry:uncertain,input:text,finish:finishNow,requestId,editorText,editorFeedback,requestVersion,requestStep};
      }
    }finally{
      if(valid()){guideBusy=false;setGuideControls();renderJStudio();}
    }
  }
  $('btn-ai-send').onclick=()=>sendAi(false);
  $('btn-ai-finish').onclick=()=>sendAi(true);

  $('btn-save-draft').onclick = async () => {
    if (!studioReady || studioSealed || guideBusy) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    try {
      const text = textTrim($('draft-text').value);
      if(textSize(text)>500)return toast('愿望正文最多 500 字，请缩短后再保存');
      if(seenTargets.length && text!==seenText && !await decide('保存修改并撤销旧分享','旧分享与回应将失效。此前对方已经看过的内容无法收回。','保存修改'))return;
      const r = await api(`/api/hope/seats/${mySeat}/draft`, 'PUT', { wish_text: text, expected_draft_version: seenVersion });
      if (mySeat !== activeSeatId || myEpoch !== studioEpoch || studioSealed) return;
      if(jStudio){if(!r.analysis_valid)jStudio.analysis='';jStudio.revisitValid=r.revisit_valid;jStudio.unsavedOriginal=!r.analysis_valid&&jStudio.candidate!==text;}
      seenVersion = r.draft_version; seenText = text; if (r.shares_invalidated) seenTargets = [];
      toast(r.shares_invalidated ? '草稿已更新（原分享与回应已失效，新稿默认私密）' : '草稿已保存');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  };

  async function switchTone(tone) {
    if (!studioReady || studioSealed || guideBusy) return;
    const myEpoch = studioEpoch;
    const mySeat = activeSeatId;
    const wishAtRequest = $('draft-text').value;
    try {
      if(textTrim(wishAtRequest)!==seenText)return toast(jStudio?.modern?'正在保存，请稍后再试。':'请先保存你刚修改的原句，再换语气。');
      if(!seenText)return toast('请先写下一句愿望。');
      const requestedVersion=seenVersion;
      let r;
      const request=async selected=>{
        if(myEpoch!==studioEpoch||mySeat!==activeSeatId||studioSealed||guideBusy)return;
        if(!['gentle','firm'].includes(selected))throw Error('请选择温柔或坚定');
        if($('btn-tone-'+selected).disabled)throw Error('这份愿望已用过润色');
        if($('draft-text').value!==wishAtRequest||seenVersion!==requestedVersion)throw Error('草稿已变化，请重新核对。');
        const k=JSON.stringify([mySeat,seenVersion,selected]);
        if(toneIntent&&toneIntent.key!==k)throw Error('上一次换语气结果尚未确认，请重新打开草稿后核对。');
        toneIntent=toneIntent||{key:k,id:randId('tn_')};
        r = await api(`/api/hope/seats/${mySeat}/ai/tone`, 'POST', { processing_provider:"deepseek", request_id: toneIntent.id, expected_draft_version: seenVersion, target_tone: selected },undefined,'inline');
      };
      if(tone)await request(tone);
      else {
        let failure;
        const choice=await window.HopeStudioArt.toneForm(wishAtRequest,null,async selected=>{
          try{await request(selected);}catch(err){failure=err;}
        });
        if(failure)throw failure;
        if(!choice)return;
      }
      if(!r)return;
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      guideStep=r.guide_step ?? guideStep;
      toneIntent=null;$('btn-tone-gentle').disabled=true;$('btn-tone-firm').disabled=true;
      if ($('draft-text').value !== wishAtRequest) {
        return toast('换语气结果已保存；你的本地修改仍保留。请先复制修改，再重新打开草稿核对。');
      }
      if(r.draft_version!==seenVersion)return toast('草稿已变化，未采用候选。');
      if(typeof r.candidate_wish!=='string'||!r.candidate_wish.trim())return toast('没有收到有效的新稿，已保留原稿。');
      const proposal=r.candidate_wish+(seenTargets.length?'（采用将撤销旧分享）':'');
      const accepted=tone?await decide('采用这版语气？',proposal,'采用这版'):
        await window.HopeStudioArt.toneForm(wishAtRequest,proposal);
      if(!accepted)return toast('已保留原稿。');
      if(myEpoch!==studioEpoch||mySeat!==activeSeatId||studioSealed||$('draft-text').value!==wishAtRequest)return;
      const saved=await api('/api/hope/seats/'+mySeat+'/draft','PUT',{wish_text:r.candidate_wish,expected_draft_version:r.draft_version,adopt_tone_step:r.guide_step});
      if(myEpoch!==studioEpoch||mySeat!==activeSeatId||studioSealed)return;
      if(saved.shares_invalidated)seenTargets=[];
      if(jStudio){if(!saved.analysis_valid)jStudio.analysis='';jStudio.revisitValid=saved.revisit_valid;}
      seenVersion=saved.draft_version; seenText=r.candidate_wish;
      if($('draft-text').value!==wishAtRequest)return toast('候选已保存，本页后续手改仍保留。');
      $('draft-text').value = r.candidate_wish;
      if(jStudio){jStudio.candidate=r.candidate_wish;jStudio.unsavedOriginal=false;}
      toast('已完成换语气（每席限一次）');
    } catch (e) {
      if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) {
        // Clear only a definite pre-generation refusal. Ambiguous transport
        // or result errors keep the same number for the next status/retry.
        if (e?.reason==='TONE_NOT_STARTED' || [400,403,404,422].includes(e?.status)) toneIntent=null;
        toast(e.message);
      }
    }
  }
  $('btn-tone-gentle').onclick = () => switchTone('gentle');
  $('btn-tone-firm').onclick = () => switchTone('firm');

  $('btn-confirm-seal').onclick = async () => {
    if (!studioReady || studioSealed || guideBusy) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    const wishText = $('draft-text').value;
    const versionAtConfirmation=seenVersion;
    const changedText=textTrim(wishText)!==seenText;
    if (!mySeat || !textSize(wishText))return toast('请先写下要封存的愿望');
    if(textSize(wishText)>500)return toast('愿望正文最多 500 字，请缩短后再锁上礼盒');
    const state=jStudio;
    const valid=()=>myEpoch===studioEpoch&&mySeat===activeSeatId&&!studioSealed&&!guideBusy&&state===jStudio;
    const targets = textTrim(wishText) === seenText ? seenTargets : [];
    try {
      let replySummary='',reviewVersion=null;
      if(state?.modern){
        if(!state.guideReceived&&!state.exhausted)return toast('请先完成这份愿望的 AI 梳理');
        if(changedText){
          state.saveQueue.change({stage:'ready',text:textTrim(wishText)});
          if(!await state.saveQueue.flush())return;
          if(!valid()||seenText!==textTrim(wishText))return;
        }
        if(state.inviteId){
          // In-memory edits are scoped to this seat. Only verified saves survive a new session.
          const retainReply=([body,signature])=>{if(valid())state.replyEdit={body,signature,version:state.replyVersion};};
          if(state.replyUncertain){
            const fresh=await api('/api/hope/seats/'+mySeat+'/draft');
            if(!valid())return;
            if(fresh.status!=='EDITING'||fresh.invite_id!==state.inviteId||fresh.draft_version!==seenVersion||
               (fresh.reply_version!==state.replyVersion&&!(fresh.reply_version===state.replyVersion+1&&fresh.reply?.body===textTrim(state.replyEdit?.body||'')&&fresh.reply?.signature===textTrim(state.replyEdit?.signature||'')))){
              state.replyEdit=null;return toast('愿望或回赠已变化，请重新打开原草稿核对。');
            }
            state.replyVersion=fresh.reply_version;state.reply=fresh.reply||{};state.replyUncertain=false;
            if(state.replyEdit)state.replyEdit.version=state.replyVersion;
          }
          while(valid()){
          const edit=state.replyEdit?.version===state.replyVersion?state.replyEdit:state.reply;
          const future=nextYear(seenDate)?'明年':'开封日';
          const values=await giftForm('24',future+'，你想让对方读到什么？',[
            field('回赠（仅邀请人'+future+'可读）',{long:true,max:120,required:true,value:edit.body}),
            field('我的落款',{max:12,required:true,value:edit.signature??state.claimSignature})],
            '核对愿望和祝福',future+'，只有对方能读到这句祝福。',{inviter:state.inviter,draft:{...edit},opening:seenDate,back:'返回愿望',onBack:retainReply,
              saveDraft:async fields=>{
                if(!valid())throw stale();
                const version=state.replyVersion,path='/api/hope/seats/'+mySeat;
                const saved=await persistEdit(path+'/reply',{...fields,partial:true,invite_id:state.inviteId,
                  expected_draft_version:seenVersion,expected_reply_version:version},path+'/draft',
                  d=>d.status==='EDITING'&&d.invite_id===state.inviteId&&d.reply_version===version+1&&
                    d.reply?.body===fields.body&&d.reply?.signature===fields.signature?d:null);
                if(!valid())throw stale();
                state.replyVersion=saved.reply_version;state.reply=fields;
              }});
          if(!values||!valid())return;
          retainReply(values);
          if(state.reply.body!==values[0]||state.reply.signature!==values[1]){
            state.replyUncertain=true;
            const saved=await api('/api/hope/seats/'+mySeat+'/reply','PUT',{body:values[0],signature:values[1],invite_id:state.inviteId,
              expected_draft_version:seenVersion,expected_reply_version:state.replyVersion});
            if(!valid())return;
            state.replyVersion=saved.reply_version;state.reply={body:values[0],signature:values[1]};state.replyUncertain=false;
          }
          state.replyEdit=null;
          replySummary='\n写给 '+state.inviter+' 的回赠：'+values[0]+'\n我的署名：'+values[1];
          let backTo='wish';reviewVersion=seenVersion;
          const confirmed=await giftForm('25','两份心意，一起锁好',[],'一起锁上礼盒',
            '锁上后，不能再改，也不能提前看。',{back:'修改愿望',editReply:()=>{backTo='reply';},
              wish:seenText,inviter:state.inviter,reply:state.reply,opening:window.HopeGiftFolio.date(seenDate)});
          if(confirmed)break;
          if(!valid()||backTo!=='reply'){if(valid())$('j-wish')?.focus();return;}
          }
        }
      }
      if(!valid())return;
      const reviewed=reviewVersion??seenVersion;
      const verified=state?.modern&&state.inviteId?true:
        await decide(state?.modern?'确认锁上礼盒':'确认并封存','愿望：'+wishText+'\n读者：'+(targets.map(t=>t.target_name).join('、')||'仅本人')+
        replySummary+'\n开封日：'+seenDate+'\n锁上后不能修改、追加或提前查看。',state?.modern?'锁上礼盒':state?.inviteId?'一起封存':'确认并封存');
      if(!verified)return;
      if(!valid()||seenVersion!==reviewed||(!state?.modern&&reviewed!==versionAtConfirmation))return;
      const res = await withPending('seal:'+mySeat,'正在锁上礼盒…',()=>api(`/api/hope/seats/${mySeat}/seal`, 'POST', {
        confirmed_explicitly:true,expected_draft_version:reviewed,
        ...(state?.modern?{expected_invite_id:state.inviteId,expected_reply_version:state.replyVersion}
          :{final_wish_override:textTrim(wishText),expected_target_ids:targets.map(t=>t.target_user_id)}),
      }));
      if(!res)return;
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      $('page-feedback').hidden=true;
      $('page-error').textContent='';
      lockStudioAsSealed(res,true);
      if(!state?.modern)toast('愿望已封存！');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  };

  // ---- 4. Sent Seats (Fix I05: show saveable inline QR card!) ----
  let resetJShare=null,shareCardGeneration=0;
  function clearShareCard() {
    ++shareCardGeneration;
    nativeShare?.set(null);
    velvet?.invitationCard(false);
    const card=$('share-card-modal');
    if (card) {mobile.closeDialog(card);card.hidden=true;}
    resetJShare?.();resetJShare=null;
    $('share-card-qr')?.removeAttribute?.('src');
    const link=$('share-card-url'), meta=$('share-card-meta');
    if(link) link.textContent='';
    if(meta) meta.textContent='';
  }
  function cardImageUrl(value){
    try{
      if(typeof value!=='string'||!value)return null;
      const url=new URL(value,location.origin);
      if(url.origin!==location.origin||url.username||url.password||url.hash||url.searchParams.has('token'))return null;
      if(!/^\/api\/hope\/(?:cards\/(?:qr\.png|(?:invite|gift|blessing)\/\d+\/qr\.png)|tickets\/\d+\/png|experiences\/\d+\/(?:return-card|reminder-card)\.png)$/.test(url.pathname))return null;
      return url;
    }catch(_){return null;}
  }
  async function prepareGiftShare(id,qrUrl,ink=''){
    const before=shareCardGeneration,url=cardImageUrl(qrUrl),personal=id==='21';
    if(!url)return null;
    if(personal){
      if(!/^\/api\/hope\/cards\/invite\/[1-9]\d*\/qr\.png$/.test(url.pathname)||url.search)return null;
      url.searchParams.set('compact','1');
    }else if(id!=='42'||url.pathname!=='/api/hope/cards/qr.png'||url.search!=='?kind=product_intro')return null;
    // Reuse this *exact decoded element*. A private QR is a no-store GET:
    // a second element pointing at the same URL could fetch again and flash.
    const image=new Image();image.alt='分享卡片二维码';
    let qrReady=false;
    const display=new Promise((resolve,reject)=>{image.onload=resolve;image.onerror=reject;image.src=url.href;})
      .then(()=>image.decode?image.decode():null)
      .then(()=>{qrReady=image.naturalWidth>0&&image.naturalWidth===image.naturalHeight;},
        ()=>{image.hidden=true;qrReady=false;});
    const valid=await giftReady(id,[],ink,[display]);
    if(!valid||before!==shareCardGeneration){image.removeAttribute('src');return null;}
    if(!qrReady){image.removeAttribute('src');image.hidden=true;}
    return {image,qrReady};
  }
  function showShareCard(title, qrUrl, shareUrl, info = "", invitation = false, design = null, staged=null) {
    const imageUrl=cardImageUrl(qrUrl);
    if(!imageUrl){toast("图片暂不可用，请从原记录重新打开。");return;}
    if(design?.frozen&&!staged){
      return prepareGiftShare('21',qrUrl,{recipient:design.recipient,sender:design.sender}).then(ready=>{
        if(ready)showShareCard(title,qrUrl,shareUrl,info,invitation,design,ready);
      });
    }
    ++shareCardGeneration;
    resetJShare?.();resetJShare=null;
    $('share-copy-label').textContent='复制链接';
    $('share-card-title').textContent = title;
    const personal=/\/tickets\/|\/return-card\.png$/.test(qrUrl);
    const sharingHint=$('share-card-modal').querySelector('p.muted.small');
    if(sharingHint)sharingHint.hidden=personal;
    if(personal&&!info)info='长按图片保存。换机后登录原微信，在扫一扫中从相册识别二维码。';
    nativeShare?.set(invitation?shareUrl:null);
    const meta=$('share-card-meta'); if (meta) meta.textContent=info;
    const previousQR=$('share-card-qr');
    if(staged){const next=staged.image;next.id=previousQR.id;next.className=previousQR.className;next.alt=previousQR.alt||next.alt;previousQR.replaceWith(next);}
    else {previousQR.hidden=false;previousQR.src=qrUrl;}
    $('share-card-url').textContent = shareUrl;
    $('share-card-modal').hidden = false;
    if(design)resetJShare=design.frozen?window.HopeGiftArt.privateCard(design,staged):friends.decorateCard(design);
    mobile.openDialog($('share-card-modal'));
    $('share-card-modal').scrollTop=0;
  }
  $('btn-close-card').onclick = clearShareCard;
  $('share-card-modal').oncancel=e=>{e.preventDefault();clearShareCard();};
  $('btn-copy-card').onclick=async()=>{
    const target=$('share-card-url'), url=target.textContent, generation=shareCardGeneration;
    // The same link may be reopened before this clipboard operation settles.
    // Feedback/selection belongs only to the modal instance that started it.
    const stillHere=()=>generation===shareCardGeneration&&target.textContent===url&&$('share-card-modal').open;
    try {
      await navigator.clipboard.writeText(url);
      if(stillHere())$('share-copy-label').textContent='已复制链接';
    } catch(_) {
      if(!stillHere())return;
      if($('share-card-modal').classList.contains('hg-dialog'))target.hidden=false;
      const more=target.closest('details');if(more)more.open=true;
      const r=document.createRange();r.selectNodeContents(target);
      const sel=window.getSelection();sel.removeAllRanges();sel.addRange(r);
      $('share-copy-label').textContent='请长按已选中的链接复制';
    }
  };

  // A slow illustration does not flash an empty gift surface. Retain the
  // current screen behind a status indicator, bound the wait, and reject
  // stale navigation before exposing another person's screen or card.
  let giftPaintTurn=0;
  async function giftReady(id,rows=[],ink='',extraJobs=[]){
    const epoch=viewEpoch,turn=++giftPaintTurn;
    const current=()=>epoch===viewEpoch&&turn===giftPaintTurn&&!stopped&&!parked;
    let indicated=false;
    const timer=setTimeout(()=>{if(current()){indicated=true;mobile.wait('正在展开礼物…');}},120);
    try{await window.HopeGiftFolio.readyArt(id,rows,ink,extraJobs);return current();}
    finally{clearTimeout(timer);if(indicated&&current())mobile.wait('');}
  }
  async function giftForm(id,...args){
    // The preview canvas needs the fonts for these two labels before its first paint.
    const draft=id==='20'?args[args.length-1].draft:null;
    if(!await giftReady(id,[],draft?{recipient:draft.recipient,sender:draft.sender}:''))return null;
    return window.HopeGiftArt.form(id,...args);
  }
  async function loadSentSeats(expId) {
    activeExpId = expId;
    showView('sent',expId);
    if(window.HopeJAssets)await activateScreen('sent');
    const data = await api(`/api/hope/experiences/${expId}/sent`);
    for(const [seatId,edit] of inviteEdits){
      const seat=data.seats.find(row=>row.seat_id===seatId);
      if(!seat?.available||data.product_version!==2||edit.expId!==expId||edit.owner!==sessionOwner(session)||edit.version!==seat.seat_version)discardInviteEdit(seatId);
    }
    if(data.product_version===2&&!await giftReady('26',data.seats))return false;
    $('view-sent').querySelector('.bar h2').textContent=data.product_version===2?'我的邀请':'我送出的愿望';
    const deadline=document.createElement('time');
    deadline.dateTime=data.write_deadline_at;deadline.title=bjTime(data.write_deadline_at);
    deadline.textContent=friends.shortTime(data.write_deadline_at);
    $('sent-meta').replaceChildren(deadline,document.createTextNode(data.write_window_ended?' 填写期已结束':' 前领取并写完'));
    $('sent-heading').innerHTML=friends.sentHeader(data);
    const list = $('sent-seats-list');
    const reference=data.product_version===2?window.HopeFolio.inviteReferences(data.seats.filter(s=>!s.available),s=>s.display_label):()=>'';
    list.replaceChildren(...data.seats.map(s => {
      const inviteRef=reference(s);
      const card = document.createElement('div');
      card.className = 'slip';
      card.innerHTML = friends.sentItem({...s,product_version:data.product_version},inviteRef);
      const row = document.createElement('div'); row.className = 'row';
      if (!s.is_used && !s.write_window_ended) {
        let invitationDraft;
        const bInv = document.createElement('button');
        bInv.className = 'btn primary small'; bInv.textContent = s.active_invite_token ? '重新生成邀请卡' : '请你写（发邀请+夹便笺）';
        bInv.onclick = async () => {
          const epoch=viewEpoch;
          const realName=s.active_invite_token||s.display_label!=='同伴 '+s.seat_index?s.display_label:'';
          const [recipientName=realName,author='我',attached='',personal=s.buyer_private_memo]=invitationDraft||[];
          const values=await friends.form('请你写 · 私人邀请',[
            field('收件人备注',{value:recipientName,max:40}),field('我的署名',{value:author,max:40}),
            field('夹一张密封便笺 · 可选',{value:attached,long:true,max:1000}),field('仅我可见的备注（可选，最多80字）',{value:personal,max:80})],
            '生成私人邀请卡','只私发本人。首位符合条件并确认者使用名额；逾期未领取则失效。'+(s.active_invite_token?'重新生成会作废原邀请及旧便笺。':''),
            {id:'10',heading:'请你一起许愿',future:nextYear(data.unlock_date)?'明年':'未来',intro:friends.ornament('留一份给你')+friends.title(nextYear(data.unlock_date)?'和我一起写给明年吧。':'和我一起写给未来吧。'),
              afterFields:friends.hint('便笺到开封日才能读。','key'),
              switchMode:async draft=>{
                if(epoch!==viewEpoch||$('view-sent').hidden||activeExpId!==expId)return;
                invitationDraft=draft;
                const [recipientName,author,,personal]=draft;
                await openGiftDraft({recipientName,author,personal});
              }});
          if(!values)return;const [label,sender,note,memo]=values;
          try {
            const r = await api(`/api/hope/seats/${s.seat_id}/invite`, 'POST', {
              sender_display_name: sender, recipient_label: label, attached_note_body: note, buyer_private_memo:memo,
            });
            if ($('view-sent').hidden || activeExpId!==expId) return;
            if(!await loadSentSeats(expId))return;
            if ($('view-sent').hidden || activeExpId!==expId) return;
            showShareCard('自填邀请卡（请私发给朋友）', r.qr_png_url, r.share_url,
              '发件人：'+sender+' · 填写截止：'+new Date(r.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+r.unlock_date,true,friends.inviteMeta(r,sender,label));
            velvet?.invitationCard(true);
          } catch (e) { toast(e.message); }
        };
        if(data.product_version===2){
          bInv.textContent='写祝愿，邀请朋友';
          bInv.onclick=async()=>{
            if(inviteEdits.get(s.seat_id)?.pending)return;
            const epoch=viewEpoch,owner=sessionOwner(session),turn=++inviteEditTurn;
            const current=()=>epoch===viewEpoch&&turn===inviteEditTurn&&!stopped&&!parked&&owner===sessionOwner(session)&&
              activeExpId===expId&&!$('view-sent').hidden;
            if(!current())return;
            let edit=inviteEdits.get(s.seat_id);
            if(edit&&(edit.expId!==expId||edit.owner!==owner||edit.version!==s.seat_version)){
              discardInviteEdit(s.seat_id);edit=null;
            }
            if(!edit){
              let saved;
              try{saved=await api('/api/hope/seats/'+s.seat_id+'/invitation-draft','GET',undefined,undefined,'inline');}
              catch(error){if(current())toast(error.message);return;}
              if(!current())return;
              if(saved.version!==s.seat_version){toast('名额已变化，请重新核对。');return loadSentSeats(expId);}
              edit={owner,expId,version:s.seat_version,body:'',recipient:'',sender:'',memo:s.buyer_private_memo||'',
                ...saved.draft,revision:saved.revision,uncertain:false};
              inviteEdits.set(s.seat_id,edit);
            }
            // Every ambiguous response is resolved against the same authorized
            // original seat before reopening an editor. No automatic POST retry.
            const draft=edit;
            const saveInvitation=async fields=>{
              const {revision,version}=edit,path='/api/hope/seats/'+s.seat_id+'/invitation-draft';
              const result=await persistEdit(path,{...fields,revision,version},path,
                r=>r.version===version&&r.revision===revision+1&&
                  Object.keys(fields).every(key=>(r.draft[key]||'')===fields[key])?r:null);
              if(!current())throw stale();
              edit.revision=result.revision;
            };
            const verifyOriginal=async()=>{
              if(!edit.uncertain)return;
              const original=await api('/api/hope/experiences/'+expId+'/sent');
              if(!current())throw stale();
              const seat=original.seats.find(row=>row.seat_id===s.seat_id);
              if(original.product_version!==2||!seat?.available||seat.seat_version!==edit.version){
                discardInviteEdit(s.seat_id);
                await loadSentSeats(expId);
                toast('这份礼物的状态已变化，请查看原邀请。');
                throw stale();
              }
              edit.uncertain=false;
            };
            try{await verifyOriginal();}catch(e){if(current())toast(e.message);return;}
            let created,step=18;
            while(current()&&step<=20){
              if(step===18){
                const fields=await giftForm('18',(nextAnniversary(data.unlock_date)?'明年的今天':'开封那天')+'，想让对方读到什么？',
                  [field('写给朋友的祝福',{max:120,long:true,required:true,value:draft.body})],'写上称呼和落款',
                  '这句祝福，对方'+(nextYear(data.unlock_date)?'明年':'开封日')+'才能读到。',{back:'返回',opening:data.unlock_date,draft,saveDraft:saveInvitation,onBack:v=>{if(current())draft.body=v[0]}});
                if(!fields)return;
                if(!current())return;draft.body=fields[0];step=19;
              }else if(step===19){
                const fields=await giftForm('19','礼物上，写谁的名字？',[
                  field('送给谁',{max:12,required:true,value:draft.recipient}),
                  field('我的落款',{long:true,max:12,required:true,value:draft.sender})],
                  '预览邀请卡','这两个名字会出现在邀请卡上。',{back:'返回修改祝福',draft,saveDraft:saveInvitation});
                if(!current())return;if(!fields){step=18;continue;}
                [draft.recipient,draft.sender]=fields;step=20;
              }else{
                const fields=await giftForm('20','做成邀请卡前，再看一眼',[],'锁上祝福，生成邀请卡',
                  '制卡会用掉一份礼物，之后你不能再查看或修改祝福。邀请卡需要你亲自发给对方。',
                  {back:'返回修改',draft,deadline:data.write_deadline_at,opening:data.unlock_date,
                    commit:async()=>{
                      if(!current())throw stale();
                      await verifyOriginal();
                      if(!current()||edit.pending)throw stale();
                      edit.pending=edit.uncertain=true;
                      try{created=await api('/api/hope/seats/'+s.seat_id+'/invite','POST',{
                        sender_display_name:draft.sender,recipient_label:draft.recipient,buyer_private_memo:draft.memo,
                        attached_note_body:draft.body,confirmed_explicitly:true,expected_seat_version:s.seat_version,draft_revision:draft.revision
                      });
                      if(!created?.invite_id||!created.qr_png_url||!created.share_url)throw Error('未能确认制卡结果，请返回我的邀请核对。');
                      if(!current())throw stale();
                      edit.uncertain=false;draft.body='';
                      }finally{edit.pending=false;}
                    }});
                if(!current())return;if(!fields){step=19;continue;}
                step=21;
              }
            }
            if(!current()||!created)return;
            const card=friends.inviteMeta({...created,product_version:2},draft.sender,draft.recipient);
            discardInviteEdit(s.seat_id);
            if(!await loadSentSeats(expId)||$('view-sent').hidden||activeExpId!==expId)return;
            return showShareCard('请私发给朋友',created.qr_png_url,created.share_url,
              '邀请 #'+created.invite_id+' · 截止 '+bjTime(created.write_deadline_at),true,card);
          };
        }
        if(data.product_version!==2||s.available)row.append(bInv);

        if (s.active_invite_token) {
          const bShow = document.createElement('button');
          bShow.className = 'btn small'; bShow.textContent = '查看邀请二维码';
          bShow.onclick = async () => {
            try {
              const info=await api('/api/hope/invites/'+encodeURIComponent(s.active_invite_token));
              if ($('view-sent').hidden || activeExpId!==expId || info.status!=='SELF_SENDER') return;
              showShareCard('自填邀请卡（请私发给朋友）',
                `/api/hope/cards/invite/${info.invite_id}/qr.png`,
                new URL(`/h5/c/${s.active_invite_token}`,location.origin).href,
                '发件人：'+info.sender_display_name+' · 填写截止：'+new Date(info.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+info.unlock_date,true,friends.inviteMeta(info,null,info.recipient_label));
            } catch(e) { toast(e.message); }
          };
          if(data.product_version===2)bShow.textContent='查看邀请卡';
          bShow.dataset.seatMain='card';row.append(bShow);

          const bRev = document.createElement('button');
          bRev.className = 'btn small'; bRev.textContent = '撤回邀请';
          bRev.onclick = async () => {
            const epoch=viewEpoch;
            const revoke=()=>api('/api/hope/seats/'+s.seat_id+'/invite/revoke'+
              (data.product_version===2?'?expected_seat_version='+s.seat_version:''),'POST',{});
            if(data.product_version===2){
              const accepted=await giftForm('40','要撤回给'+s.display_label+'的邀请吗？',[],'确认撤回',
                '原卡和祝福都会作废。截止前可重写祝福，送给别人。',{back:'保留邀请',recipient:s.display_label,
                  deadline:data.write_deadline_at,number:inviteRef?s.invite_id:null,commit:revoke});
              if(!accepted||epoch!==viewEpoch)return;
            }else{
              if(!await decide('撤回邀请','这张旧卡及其中的祝愿会立即作废。','撤回')||epoch!==viewEpoch)return;
              await revoke();
            }
            toast('已撤回邀请并作废旧卡及旧祝愿');
            return loadSentSeats(expId);
          };
          row.append(bRev);
        }

        const bGift = document.createElement('button');
        bGift.className = 'btn small'; bGift.textContent = '我替你许愿（代写封存）';
        const openGiftDraft = async ({recipientName='',author='我',personal=s.buyer_private_memo}={}) => {
          const values=await friends.form('我替你许 · 封存礼物',[
            field('用自己的话写',{long:true,required:true,max:1000}),field('署名',{value:author,max:40}),
            field('收礼人称呼（可选）',{value:recipientName,max:40}),field('仅我可见的备注（可选，最多80字）',{max:80,value:personal})],
            '确认并封存礼物','封存占一席，正文不可改。现在或到期可送，凭6位短码绑定。'+(s.active_invite_token?'原邀请和便笺将作废。':''),
            {id:'12',heading:'替朋友许愿',private:true,intro:friends.ornament('一份代写礼物')+friends.title('我希望你……')});
          if(!values)return;const [body,sender,label,memo]=values;
          try {
            const r = await api(`/api/hope/seats/${s.seat_id}/gift`, 'POST', {
              author_display_name: sender, recipient_label: label, body, buyer_private_memo:memo,
            });
            if(!await loadSentSeats(expId))return;
            showShareCard('代写礼物卡（可立即送或到期再送）', r.qr_png_url, r.share_url);
          } catch (e) { toast(e.message); }
        };
        bGift.onclick=()=>openGiftDraft();
        if(data.product_version!==2)row.append(bGift);
      }

      if (s.gift && !s.gift.is_bound) {
        if (s.gift.active_card_token) {
          const bGShow = document.createElement('button');
          bGShow.className = 'btn small'; bGShow.textContent = '查看礼物二维码';
          bGShow.onclick = () => showShareCard(
            '代写礼物卡（核对短码后绑定收件人）',
            s.gift.qr_png_url,
            new URL(`/h5/g/${s.gift.active_card_token}`, location.origin).href
          );
          bGShow.dataset.seatMain='card';row.append(bGShow);
        }
        const bRe = document.createElement('button');
        bRe.className = 'btn small'; bRe.textContent = '重发礼物卡';
        bRe.onclick = async () => {
          if(!await decide('重发礼物卡','旧领取卡和未完成的核对申请将失效。','重发'))return;
          const r = await api(`/api/hope/gifts/${s.gift.gift_id}/reissue`, 'POST', {});
          if(!await loadSentSeats(expId))return;
          showShareCard('新代写礼物卡', r.qr_png_url, r.share_url);
        };
        row.append(bRe);
        (s.gift.pending_claims || []).forEach(c => {
          const bC = document.createElement('button');
          bC.className = 'btn primary small'; bC.textContent = `确认 ${c.applicant_display_name} 的收礼申请`;
          bC.onclick = async () => {
            const [code]=await mobile.form('确认绑定给 '+c.applicant_display_name,[field('对方手机上的 6 位核对码',{required:true,pattern:'[0-9]{6}',mode:'numeric',max:6})],'绑定收件人','请与本人核对，绑定后不能换人。')||[];
            if (!code) return;
            try {
              await api(`/api/hope/gifts/claims/${c.claim_request_id}/confirm`, 'POST', { verify_code: code });
              toast('已完成礼物收件人绑定！');
              return loadSentSeats(expId);
            } catch (e) { toast(e.message); }
          };
          bC.dataset.seatMain='verify';row.append(bC);
        });
      }
      if(data.product_version!==2 && s.mode==='SELF_WRITE' && s.is_used && !s.write_window_ended && !s.sent_own_note){
        const note=document.createElement('button');note.textContent='写张便笺';
        note.onclick=async()=>{
          const mine=await api('/api/hope/wishes/mine?experience_id='+expId);
          const item=mine.items.find(x=>x.experience_id===expId&&x.is_buyer&&x.write_window_active);
          const target=item?.companions_for_notes?.find(x=>x.seat_index===s.seat_index);
          if(!target){toast('现在不能给这一席寄便笺。');return loadSentSeats(expId);}
          await writeCompanionNote(item,target);
          if(!$('view-sent').hidden&&activeExpId===expId)return loadSentSeats(expId);
        };
        row.append(note);
      }
      if(data.product_version===2){
        card.classList.add('ff-record');card.dataset.available=String(!!s.available);card.dataset.claimed=String(!!s.is_used);
        for(const a of row.querySelectorAll('button')){a.className='ff-record-action';if(inviteRef)a.setAttribute('aria-label',a.textContent+' · '+s.display_label+' · '+inviteRef);}
        card.querySelector('.hg-controls').append(row);
      }else friends.arrangeSeatActions(card,row);
      return card;
    }));
    const book=$('view-sent').querySelector('article');
    delete book.dataset.design;book.classList.remove('hg-view','hg-full');
    if(data.product_version===2)window.HopeGiftArt.records(book,data,loadHome);
    return true;
  }

  // ---- 5. Invite / Gift / Blessing / Unlock / Orders / Vendor ----
  function reportControl(kind,id,label,contextToken=null) {
    const b=document.createElement('button');b.type='button';b.className='btn small';b.textContent='举报'+label;
    b.onclick=async()=>{
      const [reason]=await mobile.form('举报'+label,[field('原因（不要复制私密正文）',{required:true,long:true,max:500})],'提交举报')||[];
      if(!reason?.trim())return;
      try {await api('/api/hope/reports','POST',{target_type:kind,target_id:id,context_token:contextToken,reason});
        b.disabled=true;b.textContent='已提交举报';}catch(ex){toast(ex.message);}
    };
    return b;
  }

  async function loadInviteView(token) {
    showView('invite',token);
    if(window.HopeJAssets)await activateScreen('invite');
    $('invite-unbox').hidden=true;$('invite-detail').hidden=true;
    const infoAtEntry=await api('/api/hope/invites/'+encodeURIComponent(token));
    if($('view-invite').hidden)return;
    if(infoAtEntry.product_version===2&&infoAtEntry.status==='ALREADY_MINE'){
      const {experience_id:expId,seat_id:seatId,invite_id:inviteId}=infoAtEntry;
      if(![expId,seatId,inviteId].every(v=>Number.isSafeInteger(v)&&v>0))throw Error('暂时无法核实这份礼物的本人记录。');
      return loadHome('claimed-invite',expId,0,'gift',{seatId,inviteId,token});
    }
    const skipEnvelope=friends.folioInvite(infoAtEntry);
    $('invite-unbox').hidden=skipEnvelope;
    $('btn-unbox-skip').onclick = async () => {
      const epoch=viewEpoch;
      mobile.wait('正在核对邀请…');
      try {
        const box=$('invite-detail'), path='/api/hope/invites/'+encodeURIComponent(token);
        const info=infoAtEntry;
        if(skipEnvelope && ['CLAIMABLE','ALREADY_MINE','EXPIRED'].includes(info.status)){
          // Use exactly the same content-addressed public asset as CSS. Keep the
          // loading indicator while decoding (bounded so asset failure cannot
          // lock a person out of the claim). No private QR/content is prefetched.
          if(!await giftReady(info.status==='EXPIRED'?'41':'22',[],(info.recipient_label||'')+(info.sender_display_name||'')))return;
          if(epoch!==viewEpoch||$('view-invite').hidden)return;
        }
        velvet?.previewReset();$('invite-unbox').hidden=true;
        const claim=async (firstNote=false)=>{
          const values=info.product_version===2?await giftForm('23','用这个微信收下礼物？',[field('我的落款',{value:info.recipient_label,max:12,required:true})],
            '确认免费领取','确认后，这份礼物就绑定当前微信，不能换人。',{back:'先不领',deadline:info.write_deadline_at,opening:info.unlock_date}):
            await mobile.form('领取这份已付名额',[field('你的署名（可选）',{value:info.recipient_label,max:40})],'确认领取','不会收款。领取后该席位不能换人。');
          if(!values||epoch!==viewEpoch)return;
          const reply=await withPending('claim:'+epoch,'正在确认领取…',()=>
            api(path+'/claim','POST',{claimer_display_name:values[0]}));
          if(!reply)return;
          toast('领取成功！');
          if(firstNote){
            // The invitation signature is only a display label. Compose an
            // independent note only after a successful claim and verified
            // same-experience recipient selection.
            const home=loadHome(), homeEpoch=viewEpoch;
            await home;
            const valid=()=>viewEpoch===homeEpoch&&!$('view-home').hidden;
            if(valid())return chooseCompanionNote(reply.experience_id,valid);
            return;
          }
          if(epoch===viewEpoch)return openStudio(reply.seat_id,reply.experience_id);
        };
        const invitation=friends.invite({target:box,info:{...info,deadline:bjTime(info.write_deadline_at)},help:()=>participantHelp(info.experience_id),
          claim:()=>claim(),note:info.product_version===2?null:()=>claim(true),studio:()=>openStudio(info.seat_id,info.experience_id),home:loadHome,checkout:loadCheckout});
        if(['CLAIMABLE','ALREADY_MINE'].includes(info.status)){
          const report=reportControl('INVITE_CARD',info.invite_id,'邀请卡',token);
          const slot=invitation.dataset.design==='22'&&invitation.querySelector('.ff-bar span');
          if(slot){report.className='fb-report';report.textContent='举报';report.setAttribute('aria-label','举报邀请卡');slot.append(report);}else box.append(report);
        }
        if(info.status==='CLAIMABLE'&&!skipEnvelope)window.HopeJMotion?.parcel(invitation,'invitation');
      } finally {if(epoch===viewEpoch)mobile.wait('');}
    };
    if(skipEnvelope)await $('btn-unbox-skip').onclick();
  }

  async function loadGiftView(token) {
    showView('gift',token);
    if(window.HopeJAssets)await activateScreen('gift');
    const epoch=viewEpoch, path='/api/hope/gifts/card/'+encodeURIComponent(token);
    const info=await api(path);
    const target=$('gift-detail'), home=loadHome, refresh=()=>loadGiftView(token);
    const apply=async()=>{
      const values=await mobile.form('申请收礼',[field('你的称呼（方便赠送人识别）',{max:40})],
        '生成核对码','申请不会显示正文，须由赠送人核对后绑定。');
      if(!values||epoch!==viewEpoch)return;
      const result=await api(path+'/apply','POST',{applicant_display_name:values[0]});
      if(result.status==='ALREADY_BOUND')return refresh();
      friends.verifyGift({target,info,result,home,refresh});
    };
    friends.verifyGift({target,info,apply,home,refresh});
  }

  async function loadBlessingView(token) {
    showView('blessing',token);
    if(window.HopeJAssets)await activateScreen('blessing');
    const path='/api/hope/blessings/'+encodeURIComponent(token), info=await api(path);
    const target=$('blessing-detail'), home=loadHome, checkout=loadCheckout;
    friends.blessing({target,info,home,checkout,submit:async()=>{
      const button=$('bls-submit');
      if(!button||button.disabled)return;
      if(!$('bls-ok').checked||!textSize($('bls-body').value))return toast('请写下祝福并确认收件人');
      if(!window.HopeText.check($('bls-body'))||!window.HopeText.check($('bls-name')))return;
      const epoch=viewEpoch;
      button.disabled=true;
      try{
        const result=await api(path,'POST',{
          author_display_name:textTrim($('bls-name').value),body:textTrim($('bls-body').value),confirmed_recipient:true,
        });
        if(epoch!==viewEpoch||stopped)return;
        if(result.status==='SEALED'){
          friends.blessing({target,info:{...info,unlock_date:result.unlock_date,remaining_days:result.remaining_days},home,checkout,done:true});
          window.HopeJSound?.cue('stamp');
          toast('你的祝福已封存');
        }
      }catch(e){if(epoch===viewEpoch&&!stopped)mobile.failure(e);}
      finally{if(epoch===viewEpoch&&button.isConnected)button.disabled=false;}
    }});
  }

  function placeGiftRouteFocus(target,epoch,view) {
    // The default heading/return link is useful when the route opens. Once
    // the reader has focused an action, a delayed paint must not steal Enter.
    requestAnimationFrame(()=>{
      if(epoch!==viewEpoch||!target.isConnected)return;
      const active=document.activeElement;
      const defaultHeading=active?.matches('h2')&&view.contains(active);
      if(active===document.body||active===$('mobile-route-focus')||defaultHeading)
        target.focus({preventScroll:true});
    });
  }
  async function loadGiftLetter(expId,giftId) {
    // The in-app history entry contains only its opaque page index. Reopening
    // through Back/Forward requests a fresh date- and role-gated receipt.
    showView('giftletter',expId,giftId);
    giftReturn={expId,giftId};
    if(window.HopeJAssets)await activateScreen('giftletter');
    const epoch=viewEpoch;
    const items=await api(`/api/hope/experiences/${expId}/open-items`);
    if(epoch!==viewEpoch||stopped)return;
    const gift=items.gifts?.find(item=>item.gift_id===giftId);
    if(!gift)throw Error('这份礼物现在无法查看，请返回我的存折。');
    const page=friends.openedGift($('gift-letter-content'),gift,mobile.back,loadHome,renewWish);
    if(gift.role==='RECIPIENT')page.append(reportControl('GIFTED_WISH',gift.gift_id,'这份礼物'));
    // The mobile router announces the heading only while it still owns focus.
    // Do not refocus it after the reader has already selected an action.
    page.addEventListener('keydown',event=>{
      if(event.key==='Escape'){event.preventDefault();mobile.back();}
    });
  }

  async function loadUnlock(expId, sealedWishId, opened=null, replace=false) {
    const restoreFocus=giftReturn?.expId===expId?giftReturn.giftId:null;
    giftReturn=null;
    showViewWithNavigation('unlock',[expId,sealedWishId],replace);
    if(window.HopeJAssets)await activateScreen('unlock');
    const out = $('unlock-content');
    out.replaceChildren();
    const viewAtEntry=viewEpoch;
    let openedWish=null, preloadedItems=null;
    if (sealedWishId) {
      const w = opened || await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', {});
      openedWish=w;
      if (w.stage === 'REVISIT_QUESTION') {
        if(journey){
          const revisit=async(action,answer)=>{
            const result=await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST',
              action==='ANSWER'?{revisit_action:action,revisit_new_answer:answer}:{revisit_action:action});
            if(viewAtEntry===viewEpoch)return loadUnlock(expId,sealedWishId,result);
          };
          preloadedItems=await api(`/api/hope/experiences/${expId}/open-items`);
          if(viewAtEntry!==viewEpoch||stopped)return;
          if(preloadedItems.product_version===2 && window.HopeAlbum)return window.HopeAlbum.revisit(w,out,{submit:revisit,back:loadHome,fail:mobile.failure});
          return journey.revisit(w,{
            back:loadHome, skip:()=>revisit('SKIP'),
            answer:root=>{
              const input=root.querySelector('#revisit-ans');
              if(!window.HopeText.check(input))return;
              const answer=textTrim(input.value);
              if(!answer)return toast('请写下现在的回答，或选择跳过');
              return revisit('ANSWER',answer);
            },
          });
        }
        const card = document.createElement('div');
        card.className = 'subcard velvet-unlock-letter';
        card.innerHTML = `<h3>先用现在的想法，回答当年这道题</h3><p><strong>${esc(w.revisit_question)}</strong></p>
          <textarea id="revisit-ans" aria-label="现在的回答" rows="3" placeholder="写下你现在的回答……"></textarea>`;
        const row = document.createElement('div'); row.className = 'row';
        const b1 = document.createElement('button'); b1.className = 'btn primary'; b1.textContent = '提交并打开愿望';
        b1.onclick = async () => {
          const answer=$('revisit-ans').value.trim();if(!answer)return toast('请写下现在的回答，或选择跳过');
          const result=await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', {
            revisit_action: 'ANSWER', revisit_new_answer: answer,
          });
          return loadUnlock(expId, sealedWishId, result);
        };
        const b2 = document.createElement('button'); b2.className = 'btn'; b2.textContent = '跳过，直接打开';
        b2.onclick = async () => {
          const result=await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', { revisit_action: 'SKIP' });
          return loadUnlock(expId, sealedWishId, result);
        };
        row.append(b1, b2); card.append(row); out.append(card);
        return;
      }
      const wCard = document.createElement('div');
      wCard.className = 'subcard velvet-unlock-letter';
      wCard.innerHTML = `<h3>当年封存的愿望</h3><p><strong>${esc(w.final_wish)}</strong></p>`
        + (w.revisit_question ? `<div class="velvet-revisit"><p>原题：${esc(w.revisit_question)}</p><div><span>当年回答</span>${esc(w.revisit_old_answer)}</div><div><span>现在回答</span>${esc(w.revisit_new_answer || '（已跳过）')}</div></div>` : '')
        + (w.ai_analysis ? `<p class="small muted">当年简析（AI 辅助）：${esc(w.ai_analysis)}</p>` : '');
      for (const line of [w.original_input && ('当年的原话：' + w.original_input), ...(w.qa_history || []).map(t => (t.role === 'AI_ASK' ? '当年提问：' : '当年记录：') + t.content), w.outcome && ('上次记录：' + ({ACHIEVED:'已实现',PARTIAL:'部分实现',IN_PROGRESS:'仍在努力',LET_GO:'不再想实现'}[w.outcome.outcome_status] || '') + ' ' + (w.outcome.reflection || ''))].filter(Boolean)) {
        const p = document.createElement('p'); p.textContent = line; wCard.append(p);
      }
      const oRow = document.createElement('div'); oRow.className = 'row';
      [['ACHIEVED', '已实现'], ['PARTIAL', '部分实现'], ['IN_PROGRESS', '仍在努力'], ['LET_GO', '不再想实现']].forEach(([st, lb]) => {
        const b = document.createElement('button'); b.className = 'btn small'; b.textContent = lb;
        b.onclick = async () => {
          const values=await mobile.form('记录结局：'+lb,[field('我的感想（可选）',{long:true,max:300})],'保存记录','仅本人可见，不沿用当时的分享对象。');if(!values)return;const [refl]=values;
          await api(`/api/hope/wishes/${sealedWishId}/outcome`, 'POST', { outcome_status: st, reflection: refl });
          toast('已记录结局（仅本人可见）');
        };
        oRow.append(b);
      });
      wCard.append(oRow); if(!journey)out.append(wCard);
      if(w.stage==='OPENED'&&!journey)velvet?.open(w.first_open===true,wCard);
    }

    const items = preloadedItems||await api(`/api/hope/experiences/${expId}/open-items`).catch(error=>{
      if(!journey||!openedWish||error.name==='StalePage')throw error;
      mobile.failure(error);
      return {};
    });
    if(viewAtEntry!==viewEpoch||stopped)return;
    if(items.product_version===2&&window.HopeAlbum){
      return window.HopeAlbum.open(out,openedWish,items,{
        valid:()=>viewAtEntry===viewEpoch&&!stopped&&!parked,back:loadHome,restart:renewWish,fail:mobile.failure,
        read:id=>api('/api/hope/experiences/'+expId+'/letters/'+id+'/read','POST',{},undefined,'inline'),
        reportLetter:id=>reportControl('SEALED_NOTE',id,'这封信'),
        save:payload=>api('/api/hope/wishes/'+sealedWishId+'/outcome','POST',payload,undefined,'inline')});
    }
    const renderBlock = (title, arr, fmt) => {
      if (!arr || !arr.length) return;
      const b = document.createElement('div'); b.className = 'subcard';
      b.innerHTML = `<h3>${esc(title)}</h3>` + arr.map(fmt).join('');
      out.append(b);
    };
    renderBlock('寄出的便笺', items.sent_notes_status, n=>`<p>${esc(n.status_label)}</p>`);
    if(items.product_version===2){
      const reference=window.HopeFolio.inviteReferences(items.received_notes,l=>l.sender_display_name);
      for(const letter of items.received_notes){
        const button=document.createElement('button'),body=document.createElement('p');
        button.className='btn';body.className='j-private-text';
        button.textContent=(letter.read?'重读':'拆信')+' · '+letter.sender_display_name+(reference(letter)?' · '+reference(letter):'');
        button.onclick=async()=>{
          try{
            const result=await api('/api/hope/experiences/'+expId+'/letters/'+letter.note_id+'/read','POST',{});
            if(viewAtEntry!==viewEpoch)return;
            body.textContent=result.body;button.textContent='已读 · '+letter.sender_display_name+(reference(letter)?' · '+reference(letter):'');
          }catch(e){toast(e.message);}
        };
        const report=reportControl('SEALED_NOTE',letter.note_id,'这封信');
        if(reference(letter))report.setAttribute('aria-label','举报这封信 · '+letter.sender_display_name+' · '+reference(letter));
        out.append(button,body,report);
      }
    }else if(!journey)renderBlock('收到的密封便笺', items.received_notes, n => `<p><strong>${esc(n.sender_display_name)}</strong>：${esc(n.body)}</p>`);
    if(items.product_version!==2)(items.received_notes||[]).forEach(n=>out.append(reportControl('SEALED_NOTE',n.note_id,'这条便笺')));
    for(const s of items.shared_sentences||[]){
      if(s.role==='TARGET')out.append(reportControl('SHARED_SENTENCE',s.shared_sentence_id,'这条约定'));
      if(s.role==='AUTHOR')for(const r of s.responses||[])out.append(reportControl('SHARED_RESPONSE',r.response_id,'这条回应'));
    }
    let giftFocus=null;
    if(items.gifts?.length){
      const list=document.createElement('div');list.className='subcard';list.innerHTML='<h3>代写愿望礼物</h3>';
      for(const g of items.gifts){
        const b=document.createElement('button');b.className='btn small';
        b.textContent='读 '+g.author_display_name+' 的礼物';
        b.onclick=()=>loadGiftLetter(expId,g.gift_id);
        if(restoreFocus===g.gift_id)giftFocus=b;
        list.append(b);if(g.role==='RECIPIENT')list.append(reportControl('GIFTED_WISH',g.gift_id,'这份礼物'));
      }
      out.append(list);
    }
    if(items.shared_sentences?.length){
      const section=document.createElement('div');section.className='subcard';out.append(section);
      const title=document.createElement('h3');title.textContent='共同约定（分享句与回应）';section.append(title);
      for(const s of items.shared_sentences){
        const group=document.createElement('div'),line=document.createElement('p');section.append(group);
        line.textContent=s.author_display_name+'：「'+s.sentence+'」';group.append(line);
        const add=r=>{const row=document.createElement('p');row.className='small muted';row.textContent='回应：'+r.body;
          if(s.role==='AUTHOR')row.append(' ',reportControl('SHARED_RESPONSE',r.response_id,'这条回应'));
          group.append(row);};
        (s.responses||[]).forEach(add);
        let cursor=s.next_response_after;
        if(cursor){const more=document.createElement('button');more.type='button';more.className='btn small';more.textContent='查看更多回应';group.append(more);
          more.onclick=async()=>{if(more.disabled)return;more.disabled=true;
            try{const page=await api(`/api/hope/experiences/${expId}/shared/${s.shared_sentence_id}/opened-responses?after=${cursor}`);
              if(viewAtEntry!==viewEpoch||!group.isConnected)return;
              more.remove();page.responses.forEach(add);cursor=page.next_response_after;if(cursor)group.append(more);
            }catch(e){if(viewAtEntry===viewEpoch)toast(e.message);}finally{more.disabled=false;}};
        }
      }
    }
    if(!journey&&!sealedWishId && [items.received_notes,items.gifts,items.shared_sentences,items.free_blessings].some(x=>x?.length))
      velvet?.open(false,out); // Received-only items have no durable first-open fact.
    if (items.free_blessings?.length) {
      const box=document.createElement('div'); box.className='subcard';
      const h=document.createElement('h3'); h.textContent='朋友留下的免费祝福'; box.append(h);
      const appendBlessing=f=>{
        const line=document.createElement('p'); line.textContent=f.author_display_name+'：'+f.body;
        const report=document.createElement('button'); report.className='btn small'; report.textContent='举报这条祝福';
        report.onclick=async()=>{
          const [reason]=await mobile.form('举报这条祝福',[field('原因（不要复制私密正文）',{required:true,long:true,max:500})],'提交举报')||[];
          if (!reason?.trim()) return;
          try {
            await api('/api/hope/reports','POST',{target_type:'FREE_BLESSING',target_id:f.blessing_id,reason});
            report.disabled=true; report.textContent='已提交举报';
          } catch(e) { toast(e.message); }
        };
        box.append(line,report);
      }
      items.free_blessings.forEach(appendBlessing);
      let cursor=items.next_blessing_after;
      if(cursor){
        const more=document.createElement('button');more.type='button';more.className='btn';more.textContent='查看更多祝福';
        more.onclick=async()=>{
          more.disabled=true;
          try {
            const page=await api(`/api/hope/experiences/${expId}/open-items?blessing_after=${cursor}`);
            if(viewAtEntry!==viewEpoch)return;
            more.remove();page.free_blessings.forEach(appendBlessing);
            cursor=page.next_blessing_after;if(cursor)box.append(more);
          }catch(e){if(viewAtEntry===viewEpoch)toast(e.message);}
          finally{more.disabled=false;}
        };
        box.append(more);
      }
      out.append(box);
    }
    if(journey){
      const render=()=>{
        if(viewAtEntry!==viewEpoch)return;
        const w=openedWish;
        const history=async()=>{
          const qa=(w.qa_history||[]).map(t=>(t.role==='AI_ASK'?'当年提问：':'当年记录：')+t.content);
          await inform('当年的想法',[w.original_input&&('原话：'+w.original_input),...qa,w.ai_analysis&&('简析（AI 辅助）：'+w.ai_analysis)].filter(Boolean).join('\n\n'),'返回');
        };
        const save=async(status,reflection)=>{
          if(viewAtEntry!==viewEpoch)return;
          await api(`/api/hope/wishes/${sealedWishId}/outcome`,'POST',{outcome_status:status,reflection});
          if(viewAtEntry===viewEpoch){
            w.outcome={outcome_status:status,reflection};
            toast('已记录结局（仅本人可见）');
            render();
          }
        };
        const outcome=async()=>{
          const screen=window.HopeJMine?.outcome?.({w,unlockDate:w.unlock_date,save,back:render});
          if(screen){
            const old=$('j-unlock-screen');
            // Put extra received-item controls back before removing the read view.
            const extra=old?.querySelector('.j-unlock-extra');
            if(extra)out.append(...extra.childNodes);
            screen.id='j-unlock-screen';
            old?.replaceWith(screen);
            window.scrollTo(0,0);
            return;
          }
          const [st,reflection]=await mobile.form('记录结局',[
            field('1 已实现，2 部分实现，3 仍在努力，4 不再想实现',{mode:'numeric',pattern:'[1-4]',max:1,required:true}),
            field('我的感想（可选）',{long:true,max:300}),
          ],'保存记录','仅本人可见。')||[];
          const status=['ACHIEVED','PARTIAL','IN_PROGRESS','LET_GO'][Number(st)-1];
          if(status)return save(status,reflection);
        };
        const prior=$('j-unlock-screen')?.querySelector('.j-unlock-extra');
        if(prior)out.append(...prior.childNodes);
        const screen=journey.reveal(w,items,{back:loadHome,restart:renewWish,history,outcome});
        if(w?.outcome){
          const p=document.createElement('p');p.className='j-private-text';
          p.textContent='上次记录：'+(({ACHIEVED:'已实现',PARTIAL:'部分实现',IN_PROGRESS:'仍在努力',LET_GO:'不再想实现'})[w.outcome.outcome_status]||'')+
            (w.outcome.reflection?'　'+w.outcome.reflection:'');
          screen.querySelector('.actions').prepend(p);
        }
        screen.querySelector('.j-unlock-extra').append(...out.childNodes);
      };
      render();
      if(openedWish?.first_open===true)velvet?.openJ?.($('j-unlock-screen'),true);
    }
    if(giftFocus)placeGiftRouteFocus(giftFocus,viewAtEntry,$('view-unlock'));
  }

  // The same backend-eligible receipt can be opened from either buyer entry point.
  const buyerCasePath=o=>['PAID','ANOMALY_REVIEW','REFUNDED'].includes(o.pay_status)
    ?'/h5/cases?role=buyer&ref='+encodeURIComponent(o.out_trade_no):null;
  async function loadOrders(orderNo='',before='',trail=[]) {
    if(typeof orderNo!=='string')orderNo='';
    showView('orders',orderNo,before,trail);
    const visit=viewEpoch, current=()=>viewEpoch===visit&&!stopped&&!parked;
    const list=$('orders-list'), backToList=()=>loadOrders('',before,trail);
    if(window.HopeJAssets)await activateScreen('orders');
    if(!current())return;
    const search=new URLSearchParams(orderNo?{order_no:orderNo}:before?{before}:{});
    let data;
    try { data=await api('/api/hope/orders/mine'+(search.size?'?'+search:'')); }
    catch(err) {
      if(!current())return;
      list.textContent=err.message;
      const retry=document.createElement('button');
      retry.type='button';retry.className='btn small';retry.textContent=orderNo&&err.status===404?'返回我的订单':'重新查询';
      retry.onclick=orderNo&&err.status===404?backToList:()=>loadOrders(orderNo,before,trail);
      list.append(retry);
      return;
    }
    if(!current())return;
    const j=window.HopeJMine;
    const pager={
      previous:trail.length?()=>loadOrders('',trail[trail.length-1],trail.slice(0,-1)):null,
      next:data.next_before?()=>loadOrders('',data.next_before,[...trail,before]):null,
    };
    if(j){
      const o=orderNo?data.items.find(x=>x.out_trade_no===orderNo):null;
      if(orderNo&&!o){list.replaceChildren(j.sub('未找到此订单。'));return;}
      if(!o){list.replaceChildren(j.orders(data.items,x=>loadOrders(x.out_trade_no,before,trail),()=>loadHome(),data.recovery_evaluated_at,buyerCasePath,pager));return;}
      const cases=buyerCasePath(o);
      list.replaceChildren(j.order(o,{back:backToList,
        manage:o.experience_id&&o.seat_count>1?()=>loadSentSeats(o.experience_id):null,
        check:o.pay_status==='UNPAID'?async()=>{
          const result=await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no));
          if(result.pay_status==='UNPAID')toast('原单尚未确认付款，不会重新扣款');
          else return loadOrders(o.out_trade_no,before,trail);
        }:null,
        requestFulfillment:o.may_request_late_fulfillment?async()=>{
          if(!await decide('申请补发这笔原单','仅当你仍希望使用原单、且没有另购时申请。需运营核实；不会再次扣款或延长原截止时间。'))return;
          await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no)+'/appeals','POST',
            {reason_code:'REQUEST_LATE_FULFILLMENT',reason_detail:'付款人申请在原期限内补发原单，请核实未重复购买。'});
          return loadOrders(o.out_trade_no,before,trail);
        }:null,
        appeal:cases?cases+'&mode=submit':null,progress:cases?cases+'&mode=progress':null}));return;
    }
    if (!data.items.length) { list.textContent = '暂无订单记录。'; return; }
    list.replaceChildren(...data.items.map(o => {
      const card = document.createElement('div'); card.className = 'subcard';
      card.innerHTML = `<strong>${esc(o.out_trade_no)}</strong> · ${esc(o.seat_count)}人 · ${esc(fenToYuan(o.amount_fen))} · ${esc(o.pay_status)}
        <div class="small muted">开封日：${esc(o.unlock_date)}</div>`;
      if(o.pay_status==='UNPAID'){
        const check=document.createElement('button');check.className='btn';check.textContent='只查询支付结果';
        check.onclick=async()=>{const result=await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no));
          if(result.pay_status==='UNPAID')toast('原单尚未确认付款，不会重新扣款');else return backToList();};
        card.append(check);
      }
      if (['PAID', 'ANOMALY_REVIEW', 'REFUNDED'].includes(o.pay_status)) {
        const b = document.createElement('a'); b.className = 'btn small'; b.textContent = '售后工单与进度';
        b.href = '/h5/cases?role=buyer&ref=' + encodeURIComponent(o.out_trade_no);
        card.append(b);
      }
      (o.appeals || []).forEach(a => {
        const p = document.createElement('div'); p.className = 'small muted';
        p.textContent = `申诉 ${a.appeal_no}：${a.status} ${a.resolution_note || ''}`;
        card.append(p);
      });
      return card;
    }));
    if(pager.previous||pager.next){
      const nav=document.createElement('nav');nav.className='j-pages';nav.setAttribute('aria-label','订单记录分页');
      for(const [label,action] of [['上一页',pager.previous],['更早订单',pager.next]])if(action){
        const button=document.createElement('button');button.type='button';button.className='btn small';
        button.textContent=label;button.onclick=action;nav.append(button);
      }
      list.append(nav);
    }
  }

  async function loadVendor(activateToken = '', offset = 0, period = 'today', panel='dashboard', caseRef='', payout='', custom=null) {
    // Treat a range, its custom dates, and the status filter as one selection.
    // Latch it before lazy assets so rapid dashboard drill-down never reuses
    // dates from the previous render. Browser history stores only route indices.
    const owner=session?.user_id;
    const selected={period,payout,dates:period==='custom'&&custom?custom.slice(0,2):null};
    if(vendorPage && vendorPage.owner===owner)vendorPage.selection=selected;
    showView('vendor',activateToken,offset,period,panel,caseRef,payout,selected.dates);
    const visit=viewEpoch;
    if(window.HopeJAssets)await activateScreen('vendor');
    if(stopped||parked||viewEpoch!==visit||session?.user_id!==owner)return;
    const box = $('vendor-body');
    if (activateToken) {
      clearVendor();
      if(!session.mock){entryToken=null;box.textContent="请使用项目方私发的新版激活邀请。";return;}
      box.innerHTML = `<input id="v-name" placeholder="摊主称呼" />
        <input id="v-real" placeholder="实名姓名（用于分账核验）" />
        <input id="v-phone" placeholder="联系手机号" />
        <button id="v-act" class="btn primary full">绑定摊主码，提交运营核验</button>`;
      const activationButton=$('v-act');
      activationButton.onclick = async () => {
        try {
          await api('/api/hope/vendor/activate', 'POST', {
            activation_token: activateToken,
            display_name: $('v-name').value,
            real_name: $('v-real').value,
            phone: $('v-phone').value,
          });
          if ($('view-vendor').hidden || $('v-act')!==activationButton) return;
          toast('摊主码已绑定；运营完成身份核验后可推广收款。');
          loadVendor();
        } catch (e) { toast(e.message); }
      };
      return;
    }
    if(!session.is_vendor){clearVendor();box.textContent='此微信尚未绑定摊位。请向项目方索取私密激活邀请；公开顾客码不能用于绑定。';return;}
    if (!vendorPage || vendorPage.owner!==owner) {
      clearVendor();
      const status=document.createElement('p'), recovery=document.createElement('div'), live=document.createElement('div'), period=document.createElement('div');
      status.setAttribute('role','status');
      status.textContent='正在获取佣金状态';
      recovery.className='j-vendor-recovery';recovery.hidden=true;
      box.replaceChildren(status,recovery,live,period);
      vendorPage={owner,status,recovery,live,period,lastOk:null};
    }
    vendorLive?.stop();
    const page=vendorPage;
    const j=window.HopeJMine;
    page.recovery.hidden=true;page.recovery.replaceChildren();
    const previousFocus=document.activeElement;
    let filterFocus=page.live.contains(previousFocus)?previousFocus.dataset.vendorFocus:null;
    page.selection=selected;
    const move=(target='dashboard',next=0,range=page.selection.period,ref='',state=page.selection.payout,
                dates=range===page.selection.period?page.selection.dates:null)=>{
      if(stopped||page!==vendorPage||session?.user_id!==owner||$('view-vendor').hidden)return;
      return loadVendor('',next,range,target,ref,state,dates);
    };
    if(j){
      page.jMark=null;page.status.classList.add('j-vendor-status');
      page.live.setAttribute('aria-busy','true');
      // Stale order filters/details must not dispatch with a previous range.
      // Dashboard navigation remains available and uses the latest selection,
      // so a quick open of the list shows the newly requested date range.
      page.live.inert=Boolean(page.live.querySelector('[data-j-page="35"],[data-j-page="36"]'));
      page.status.hidden=false;page.status.textContent='正在读取所选时段…';
    }
    const query=new URLSearchParams({offset,period});
    if(payout)query.set('payout',payout);
    if(selected.dates){query.set('start',selected.dates[0]);query.set('end',selected.dates[1]);}
    const dates=async()=>{
      const selection=await mobile.form('选择北京时间统计区间',
        [field('开始日',{type:'date',required:true,value:selected.dates?.[0]}),
         field('结束日（含）',{type:'date',required:true,value:selected.dates?.[1]})],'查询');
      if(selection?.[0]&&selection?.[1])return move(panel==='dashboard'?'dashboard':'orders',0,'custom','',payout,selection);
    };
    const isCurrent=()=>!stopped&&!parked&&visit===viewEpoch&&vendorPage===page;
    const poll=window.HopeVendorLive.create({
      read: signal=>api('/api/hope/vendor/dashboard?'+query,'GET',undefined,signal),
      result: d=>{
        if (!isCurrent()) return;
        if (d.viewer_user_id!==owner || session?.user_id!==owner) {
          clearVendor();
          box.textContent='账号已更换，已清除旧数据；请从微信重新进入。';
          return;
        }
        page.recovery.hidden=true;page.recovery.replaceChildren();
        page.live.inert=false;page.live.removeAttribute('aria-busy');
        const when=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'medium'});
        page.lastOk=when.format(new Date(d.observed_at));
        page.status.textContent='状态更新：'+page.lastOk+'（北京时间）';
        if(j){
          const order=d.orders.find(o=>o.case_ref===caseRef);
          const mark=JSON.stringify({...d,observed_at:''});
          if(page.jMark!==mark){
            const next=d.next_offset==null?null:()=>move('orders',d.next_offset);
            const prev=offset>0?()=>move('orders',Math.max(0,offset-50)):null;
            const screen=panel==='problem'&&order?j.vendorProblem(d,order,()=>move()):
              ['orders','problem'].includes(panel)?j.vendorOrders(d,{back:()=>move(),problem:o=>move('problem',offset,period,o.case_ref),selectPeriod:k=>move('orders',0,k),selectPayout:k=>move('orders',0,period,'',k),dates,next,prev}):
              j.vendorDashboard(d,{period,selectPeriod:k=>move('dashboard',0,k),showOrders:()=>move('orders'),dates,refresh:()=>move(),back:()=>loadHome()});
            page.live.replaceChildren(screen);page.jMark=mark;
          }
          const update=page.live.querySelector('.j-vendor-update');
          if(update)update.textContent='北京时间 '+j.dateTime(d.observed_at,true)+' 更新';
          page.status.textContent='';page.status.hidden=true;
          if(filterFocus && [previousFocus,document.body,document.documentElement].includes(document.activeElement)){
            Array.from(page.live.querySelectorAll('[data-vendor-focus]')).find(control=>control.dataset.vendorFocus===filterFocus)?.focus({preventScroll:true});
          }
          filterFocus=null;
          if(page.period&&!page.period.childElementCount)mountVendorPeriod(page,box);
          return;
        }
        page.live.innerHTML = `<p>摊主：<strong>${esc(d.vendor_name)}</strong> · 摊主编号：${esc(d.vendor_id)} · 已到账：${esc(fenToYuan(d.summary.settled_commission_fen))} · 处理中：${esc(fenToYuan(d.summary.processing_commission_fen))} · 待核实：${esc(fenToYuan(d.summary.pending_verify_fen))} · 本期实际到账：${esc(fenToYuan(d.summary.arrived_in_period_fen))}</p>`
          + d.orders.map(o => `<div class="subcard small">${esc(o.order_ref)} · ${esc(o.seat_count)}人单 · 订单原价 ${esc(fenToYuan(o.order_amount_fen))} · 佣金 ${esc(fenToYuan(o.commission_fen))} · <strong>${esc(o.payout_status)}</strong>
          <div>支付：${esc(when.format(new Date(o.paid_at)))} · 到账：${o.receiver_success_at?esc(when.format(new Date(o.receiver_success_at))):'待确认'}（北京时间）
          · 退款：${esc(fenToYuan(o.refund_fen))}${o.refund_fen>0?'（已退款）':''}</div><p>${esc(({'处理中':'等待微信核对目标收款人结果，不需要提现。','待核实':'暂未核实完整到账；可用本单查询编号反馈。','已到账':'已核实该笔佣金的目标接收人成功。','佣金已取消':'该单不再有待发的佣金。'})[o.payout_status]||'请以核验结果为准。')}</p><a href="/h5/cases?role=vendor&amp;ref=${encodeURIComponent(o.case_ref)}">反馈或查看工单</a></div>`).join('');
        if(!d.orders.length){const empty=document.createElement('p');empty.textContent='此时段暂无推广成交；本期实际到账可能来自更早的订单。';page.live.append(empty);}
        const refresh=document.createElement('button');refresh.textContent='刷新佣金状态';refresh.onclick=()=>loadVendor('',offset,period);page.live.append(refresh);
        const nav = (title, next) => {const b=document.createElement('button');b.textContent=title;b.onclick=()=>loadVendor('',next,period).catch(e=>toast(e.message));page.live.append(b);};
        for(const [k,label] of [['today','今天'],['yesterday','昨天'],['week','近 7 天'],['all','累计']]) {
          const b=document.createElement('button'); b.textContent=label; b.disabled=k===period;
          b.onclick=()=>loadVendor('',0,k).catch(e=>toast(e.message)); page.live.append(b);
        }
        for(const qr of d.promo_codes||[]) {
          if(!qr.code){const p=document.createElement('p');p.textContent=qr.label+' · 当前不可推广；历史订单与工单仍可查。';page.live.append(p);continue;}
          const p=document.createElement('p'), a=document.createElement('a');
          a.textContent='放大或下载公开推广码 · '+qr.label;
          a.href='/api/hope/vendor/promotion/'+encodeURIComponent(qr.code)+'/qr.png'; a.target='_blank'; a.rel='noopener';
          const img=document.createElement('img'); img.src=a.href; img.alt='公开推广码'; img.width=144;
          a.append(img); p.append(a);page.live.append(p);
        }
        if(offset>0) nav('上一页', Math.max(0,offset-50));
        if(d.next_offset!==null) nav('下一页',d.next_offset);
        if (!page.period.childElementCount) mountVendorPeriod(page,box);
      },
      error: err=>{
        if (!isCurrent()) return;
        page.live.removeAttribute('aria-busy');
        if ([401,403,404].includes(err.status)) {
          clearVendor();
          box.textContent='摊主身份已失效，已清除旧数据；请从微信重新进入。';
          return;
        }
        const invalidDates=err.status===422&&period==='custom';
        if(invalidDates)poll.stop(); // Do not keep polling invalid dates.
        // Retain the last figures for reference, but don't reactivate their old
        // order links, filters or disclosures. These controls have fresh state.
        page.live.inert=true;
        const message=(invalidDates?'开始日不能晚于结束日，区间最长 366 天且不能晚于今天。请修改日期。':'暂时无法获取佣金状态。')+
          (page.lastOk?' 下方只保留上次成功数据 '+page.lastOk+'（北京时间），不是本次结果。':'');
        page.status.hidden=false;
        if(page.status.textContent!==message)page.status.textContent=message;
        const recoveryKind=invalidDates?'dates':'retry';
        if(page.recovery.hidden||page.recovery.dataset.kind!==recoveryKind){
          const action=(text,run)=>{
            const b=document.createElement('button');b.type='button';b.className='btn';b.textContent=text;
            b.onclick=()=>{if(isCurrent())return run();};return b;
          };
          page.recovery.dataset.kind=recoveryKind;
          page.recovery.replaceChildren(
            ...(!invalidDates?[action('重试',()=>loadVendor('',offset,period,panel,caseRef,payout,selected.dates))]:[]),
            action(period==='custom'?'修改日期':'自选时段',dates),
            action('查看今天推广订单',()=>move('orders',0,'today','',payout,null)),
            action('回到我的摊位',()=>move('dashboard',0,'today','','',null)),
          );
          page.recovery.hidden=false;
        }
      },
    });
    vendorLive=poll;poll.start(!document.hidden);
  }

  function mountVendorPeriod(page,box){
    let host=page.period;
    if(window.HopeJMine){
      const j=window.HopeJMine;host=j.node('div');
      const details=j.node('details','j-vendor-report',j.node('summary','','展开详细经营报表'),host);page.period.replaceChildren(details);
    }
    window.HopeReports?.mount(host,true,async path=>{
      const epoch=viewEpoch;
      const res=await fetch(path,{cache:'no-store',credentials:'same-origin'});
      if(stopped||epoch!==viewEpoch||page!==vendorPage)throw stale();
      if(res.status===401||res.status===403){clearVendor();box.textContent='摊主身份失效，请从原微信重新进入。';throw stale();}
      await verifyIdentity();
      if(stopped||epoch!==viewEpoch||page!==vendorPage)throw stale();
      return res;
    });
  }

  document.addEventListener('visibilitychange', () => {
    if(!session||stopped||parked)return;
    document.body.setAttribute('data-checking-identity','');
    if(document.hidden){window.HopeAutosave?.flush();vendorLive?.setVisible(false);return;}
    verifyIdentity().then(()=>{
      if(stopped||document.hidden)return;
      document.body.removeAttribute('data-checking-identity');
      vendorLive?.setVisible(!$('view-vendor').hidden);
    }).catch(e=>{if(e.name!=='StalePage'){mobile.failure(e);$('page-retry').onclick=()=>location.reload();}});

  });
  window.addEventListener('pagehide', () => {
    window.HopeAutosave?.flush();
    nativeShare?.suspend();
    parked=true;++pageLifetime;
    document.body.setAttribute('data-checking-identity','');
    ++viewEpoch;cancelBridge?.();newPurchaseApproval=null;
    window.HopeJCheckout?.dismiss();
    mobile.closeSheet();clearShareCard();clearPrivateStudioDom();wipePanels();if(vendorPage) clearVendor();
    clearCheckoutDisplay();$('toast').textContent='';$('page-error').textContent='';
  });

  async function restorePrivatePage(){
    parked=false;
    try{
      if(session)await verifyIdentity();
      else if(!stopped)return boot();
      if(stopped||parked)return;
      await mobile.reloadActive();
      if(!parked&&!stopped)initWechatShareSdk();
      if(!parked&&!stopped)document.body.removeAttribute('data-checking-identity');
    }catch(e){
      if(e.name==='StalePage')return;
      mobile.failure(e);$('page-retry').onclick=restorePrivatePage;
    }
  }
  window.addEventListener('pageshow', e => {
    if(!e.persisted)return;
    restorePrivatePage();
  });

  document.querySelectorAll('[data-nav]').forEach(btn => {
    btn.onclick = async () => {
      const target = btn.getAttribute('data-nav');
      if(!$('view-studio').hidden && studioReady && !studioSealed){
        const before=studioEpoch;
        if(jStudio?.saveQueue?.dirty()&&!await jStudio.saveQueue.flush())return;
        if(before!==studioEpoch)return;
        const changed=studioHasLocalEdits();
        if(changed && !await decide('离开编辑？','尚未保存的修改不会上传。你可以留在这里继续写。','舍弃未保存的修改并离开'))return;
        if(before!==studioEpoch)return;
      }
      if (target === 'checkout') loadCheckout();
      else if (target === 'home') loadHome();
      else if (target === 'orders') loadOrders();
      else if (target === 'vendor') loadVendor();
    };
  });

  async function boot() {
    try {
      session = await api('/api/hope/session');
      $('mock-mark').hidden=!session.mock;
      mobile.wait('');
      if (session.is_vendor) $('nav-vendor').hidden = false;
      initWechatShareSdk();
      const view = entryView || (session.entry === 'ORGANIC' ? 'home' : 'checkout');
      const token = entryToken;
      if(privateLanding && !token){
        stopSession('私密入口不完整。');
        return;
      }
      document.body.removeAttribute('data-checking-identity');
      if (view === 'invite' && token) await loadInviteView(token);
      else if (view === 'gift' && token) await loadGiftView(token);
      else if (view === 'blessing' && token) await loadBlessingView(token);
      else if (view === 'vendor_activate' && token) await loadVendor(token);
      else if (view === 'vendor') await loadVendor();
      else if (view === 'home') {
        await loadHome();
        if(reminderReceipt&&!stopped&&!parked){
          const receipt=reminderReceipt;reminderReceipt=null;
          let outcome;
          try{
            outcome=(await api('/api/hope/wechat-reminder/result','POST',{receipt},undefined,'inline')).status;
          }catch(err){if(err.name==='StalePage')return;}
          if(stopped||parked)return;
          await inform('微信开封提醒',outcome==='CONFIRMED'?'已记录你的同意。请保留回访凭证，也可在对应存折核对微信提醒状态。':
            outcome==='DECLINED'?'已取消本次申请，短信选择不变。':'没有确认本次结果，请在对应存折核对提醒状态。','知道了');
        }
      }
      else if (view === 'orders') await loadOrders(new URLSearchParams(location.search).get('order')||'');
      else await loadCheckout();
    } catch (e) {
      if(stopped||parked||e.name==='StalePage')return;
      mobile.wait('');mobile.failure(e);
      $('page-retry').onclick=boot;
    }
  }
  boot();
})();
