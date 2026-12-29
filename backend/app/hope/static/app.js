'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const mobile=window.HopeMobile,velvet=window.HopeVelvetMotion;
  let friends=window.HopeJFriends;
  const {size:textSize,trim:textTrim}=window.HopeText;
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
  let session = null, stopped=false, viewEpoch=0, routeKey='';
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
  const privateViews = new Set(['invite','vendor_activate']);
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
    studio:openStudio,sent:loadSentSeats,invite:loadInviteView,unlock:loadUnlock};
  function stopSession(message){
    window.HopeParcel?.cancel();
    if(stopped)return;
    nativeShare?.suspend();
    stopped=true;++viewEpoch;velvet?.reset();window.HopeJSound?.off();cancelBridge?.();newPurchaseApproval=null;
    window.HopeJCheckout?.dismiss();
    mobile.forgetHistory();
    mobile.closeSheet();clearShareCard();clearPrivateStudioDom();clearVendor();wipePanels();
    clearCheckoutDisplay();session=null;
    $('page-views').hidden=true;
    $('toast').hidden=true;
    document.body.removeAttribute('data-checking-identity');
    mobile.wait('');$('page-feedback').hidden=true;
    const recovery=$('session-stop'),vendor=entryView==='vendor',reenter=$('session-reenter'),copy=$('copy-public-home');
    const fromMessage=privateLanding&&(!entryToken||!routeKey||!$('view-invite').hidden);
    const inWechat=/MicroMessenger/i.test(navigator.userAgent);
    recovery.dataset.recoveryKind=vendor?'vendor':'consumer';
    recovery.dataset.mode=vendor?'vendor':fromMessage?'private':inWechat?'wechat':'outside';
    recovery.querySelector('h2').textContent=vendor?'重新进入摊主工作台':fromMessage?'请重新打开邀请卡':inWechat?'登录已过期':'请在微信中打开';
    if(!vendor)window.HopeFolio?.prepareArt('recovery-paper',$('ff-recovery-material'));
    $('session-message').textContent=vendor?message:fromMessage?(inWechat?'请从原微信消息中重新进入。':'请在微信中打开原邀请卡。'):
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
    for(const id of ['my-wishes-list','orders-list','sent-seats-list','sent-heading','unlock-content','invite-detail','pay-result','vendor-body']){
      $(id).replaceChildren();
    }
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

  function checkoutDraftKey(prefix='hope_checkout_') {
    return prefix + session.appid + ':' + session.user_id;
  }
  function loadCheckoutDraft() {
    if(!session)return null;
    if(inMemoryCheckoutDraft)return {...inMemoryCheckoutDraft};
    const key=checkoutDraftKey(),previous=checkoutDraftKey('hope_v1_checkout_');
    try{
      const stored=sessionStorage.getItem(key);
      const original=stored===null?sessionStorage.getItem(previous):null;
      const parsed=JSON.parse(stored??original);
      if(!parsed||!/^ci_[a-f0-9]{24}$/.test(parsed.intent))return null;
      inMemoryCheckoutDraft={intent:parsed.intent};
      // A pending payment can span a web update. Retire its old storage key
      // only after verifying the same account's intent survived the write.
      const value=JSON.stringify(inMemoryCheckoutDraft);
      if(stored!==value)sessionStorage.setItem(key,value);
      if(original!==null&&sessionStorage.getItem(key)===value&&sessionStorage.getItem(previous)===original)
        sessionStorage.removeItem(previous);
    }catch(error){
      // Session storage can be disabled or full. Keep the exact intent in memory.
      if(inMemoryCheckoutDraft)return {...inMemoryCheckoutDraft};
      return null;
    }
    return {...inMemoryCheckoutDraft};
  }
  function saveCheckoutDraft(d) {
    if(stopped||parked||!session)return;
    inMemoryCheckoutDraft=d?{...d}:null;
    try{
      if(d)sessionStorage.setItem(checkoutDraftKey(),JSON.stringify({intent:d.intent}));
      else sessionStorage.removeItem(checkoutDraftKey());
    }catch(error){
      if(d)toast('无法在此微信窗口保存付款记录，请在本页核对订单。');
      else toast('请从订单页核对付款结果。');
    }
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
    $('j-studio-screen')?.remove();
    jStudio=null;
    guideStep=0;guideAvailable=true;guideBusy=false;
    studioEpoch += 1;
    studioReady = false;
    seenVersion=null;seenText='';seenDate=null;aiIntent=null;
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
      const detail=typeof data.detail === 'string' ? data.detail : '操作未完成，请核对后重试';
      const err = new Error(/^\/api\/hope\/(orders|checkout)\b/.test(path)?checkoutCopy(detail):detail);
      err.status = resp.status;err.retryAfter=Number(resp.headers.get('Retry-After'))||0;err.reason=resp.headers.get('X-Hope-Error')||'';
      if(err.reason==='PAIR_UNAVAILABLE' && activeSeatId!=null && activeExpId!=null && !$('view-studio').hidden
          && path.startsWith('/api/hope/seats/'+activeSeatId+'/')){
        // A donor can finish a privacy deletion while a friend's editor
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
    clearShareCard();
    const key=JSON.stringify([name,...args]);
    const routeChanged=key!==routeKey;
    if(routeChanged){clearInviteEdits();$('toast').hidden=true;}
    routeKey=key;
    for(const id of ['my-wishes-list','orders-list','sent-seats-list','sent-heading','unlock-content','invite-detail']) {
      // A late failed/superseded request must never leave an old card readable.
      $(id).replaceChildren();
    }
    if(name!=='checkout'){ $('pay-result').replaceChildren();$('pay-result').hidden=true; }
    mobile.enter(name,key,()=>views[name](...args),replace);
    document.querySelectorAll('.view').forEach(v=>{v.hidden=true;});
    $('view-'+name).hidden=false;
    if(routeChanged)velvet?.enter(name);
  }
  async function activateScreen(name) {
    const turn=viewEpoch;
    await window.HopeJAssets(name);
    if(stopped||parked||viewEpoch!==turn)throw stale();
    friends=window.HopeJFriends;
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
  loadInviteView=guardedLoad(loadInviteView);loadUnlock=guardedLoad(loadUnlock);
  Object.assign(views,{home:loadHome,checkout:loadCheckout,orders:loadOrders,vendor:loadVendor,
    studio:openStudio,sent:loadSentSeats,invite:loadInviteView,unlock:loadUnlock});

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
  const delayedPayment='付款结果还在确认中，请勿重复付款。';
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
      const dialog=$('daylight'),video=dialog.querySelector('video'),play=$('daylight-play');let limit;
      if(!dialog.showModal)return;
      const close=()=>{if(dialog.open)dialog.close();};
      dialog.onclose=()=>{
        clearTimeout(coverTimer);clearTimeout(limit);play.hidden=true;play.onclick=null;video.onended=video.onerror=video.ontimeupdate=video.onplaying=null;delete dialog.dataset.playing;delete dialog.dataset.cover;
        video.pause();video.removeAttribute('src');video.load();
        window.removeEventListener('pagehide',close);
      };
      dialog.tabIndex=-1;dialog.showModal();dialog.focus({preventScroll:true});$('daylight-skip').onclick=close;
      window.addEventListener('pagehide',close,{once:true});
      video.onended=video.onerror=close;video.muted=true;
      const audioToggle=$('daylight-audio'),prog=$('daylight-progress');prog.value=0;
      audioToggle.dataset.muted='true';audioToggle.setAttribute('aria-label','打开影片声音');audioToggle.onclick=()=>{video.muted=!video.muted;audioToggle.dataset.muted=String(video.muted);audioToggle.setAttribute('aria-label',video.muted?'打开影片声音':'关闭影片声音');};
      // Hold the cover before the first frame. Never play the opening seconds behind it.
      dialog.dataset.cover='true';
      let coverTimer;
      video.ontimeupdate=()=>{
        if(Number.isFinite(video.duration)&&video.duration>0)prog.value=video.currentTime/video.duration;
      };
      video.onplaying=()=>{clearTimeout(limit);play.hidden=true;delete dialog.dataset.cover;dialog.dataset.playing='true';};
      coverTimer=setTimeout(()=>{
        if(!dialog.open||viewEpoch!==epoch)return;
        video.src=window.HopePublicAsset?.('/h5/static/j/assets/daylight.mp4')||'/h5/media/daylight.mp4';
        const offerPlayback=()=>{
          if(dialog.open&&!dialog.dataset.playing)play.hidden=false;
        };
        play.onclick=()=>{
          play.hidden=true;
          clearTimeout(limit);
          limit=setTimeout(offerPlayback,6000);
          video.play().catch(error=>{
            if(error.name==='NotAllowedError')offerPlayback();
            else if(error.name!=='AbortError')close();
          });
        };
        play.onclick();
      },1600);
    }catch(error){
      if(epoch===viewEpoch&&error.name!=='StalePage')toast('短片暂时无法播放，可继续核对购买');
    }
  }

  function checkoutCopy(message){
    return message.replaceAll('摊位码','二维码').replaceAll('此摊位','这里');
  }

  function startRenewal(){
    if(session.entry==='RENEWAL')return loadCheckout();
    // OAuth can land on this same document URL. Its explicit destination
    // must win over a saved archive view, even on a second visit.
    history.replaceState(null,'');
    location.replace('/h5/renew');
  }

  function displayedBuyerTerms(){
    const version=document.querySelector('#purchase-full .legal-copy')?.dataset.edition;
    return version && version===document.querySelector('[name="hope-buyer-terms"]')?.content &&
      $('j-review').querySelector('[data-legal][href="/h5/privacy"]') ? version : '';
  }
  function refreshPurchasePage(){
    checkoutMessage('用户协议已更新，请刷新整个页面后重新确认。',[
      ['刷新页面',()=>location.reload()],['订单',loadOrders]]);
  }

  async function loadCheckout(options={}) {
    showView('checkout');
    $('j-refresh-notice').hidden=true; $('j-refresh-notice').textContent='';
    quote=null; $('checkout-controls').disabled=true; $('btn-pay').disabled=true; $('checkout-total').textContent='待报价';
    if(window.HopeJAssets)await activateScreen('checkout');
    const j=window.HopeJCheckout; j.reset();
    $('agree-terms').checked=false; $('confirm-dup').checked=false;
    $('promo-banner').hidden=true; $('front-back').hidden=true;
    quote = await api('/api/hope/checkout/quote');
    const previous=loadCheckoutDraft();
    if(!options.checkOrder && (!previous||options.reverifiedQuote) &&
       (!quote.after_sales_terms_version||quote.after_sales_terms_version!==displayedBuyerTerms())){
      $('checkout-controls').disabled=checkoutBusy;
      return refreshPurchasePage();
    }
    $('front-back').hidden=!quote.has_records&&mobile.parentView?.()!=='home';
    $('front-back').onclick=()=>{
      if(loadCheckoutDraft())return loadHome();
      mobile.returnToArchive(()=>loadHome('',null,0,null,null,true));
    };
    $('j-confirm').textContent=quote.has_paid_order?'再许一个愿':'开始许愿';
    if(!quote.has_records&&!options.checkOrder&&quote.entry_source==='DIRECT_SCAN'&&['VALID','SELF_PURCHASE'].includes(quote.promo_status)&&!quote.duplicate_purchase_warning)
      await showFirstScanFilm();
    const blocked=quote.entry_source==='DIRECT_SCAN'&&['INVALID','EXPIRED','CONSUMED'].includes(quote.promo_status);
    if(blocked){
      const banner=$('promo-banner');
      banner.textContent=checkoutCopy(session.promo_error || quote.promo_message);
      const buy=document.createElement('a');buy.href='/h5?buy=1';buy.textContent='改为直接购买（不归属摊主）';
      banner.append(' ',buy);banner.hidden=false;
    }
    const updateTotal=()=>{const tier=quote?.tiers.find(t=>t.seat_count===selectedSeats);
      $('checkout-total').textContent=tier?fenToYuan(tier.amount_fen):'待报价';};
    updateTotal();

    const dInput = $('unlock-date');
    dInput.onchange=()=>{$('agree-terms').checked=false;};
    dInput.min = quote.unlock_date_min;
    dInput.max = quote.unlock_date_max;
    if (!dInput.value || dInput.value < quote.unlock_date_min || dInput.value > quote.unlock_date_max) {
      dInput.value = quote.unlock_date_default;
    }
    $('unlock-hint').textContent = `预计 ${quote.unlock_date_default} 免费开封，以微信实际付款日为准。`;
    $('dup-warn-wrap').hidden = !quote.duplicate_purchase_warning;
    // A fresh, identity-checked quote is the only way to unlock controls after pagehide.
    $('checkout-controls').disabled=checkoutBusy;
    $('btn-pay').disabled = checkoutBusy || blocked;
    j.quote(quote,selectedSeats,seats=>{selectedSeats=seats;$('agree-terms').checked=false;updateTotal();},options.scene);
    if(options.checkOrder)return checkOriginal({out_trade_no:options.checkOrder},{original:true,allowResume:true});
    if(previous&&!options.reverifiedQuote){
      checkoutMessage('上次的付款结果还需核对。',[['核对上次订单',recoverCheckout],['订单',loadOrders]],undefined,true);
    }
  }

  // One consent is for exactly one visible quote and one original-order intent.
  function capturePurchase(paymentButton){
    const selected=quote?.tiers.find(t=>t.seat_count===selectedSeats);
    const date=$('unlock-date').value;
    if(!selected || !date || date<quote.unlock_date_min || date>quote.unlock_date_max)throw Error('请重新选择有效人数和开封日。');
    const displayedTerms=displayedBuyerTerms();
    if(!displayedTerms||quote.after_sales_terms_version!==displayedTerms)return null;
    return Object.freeze({seats:selected.seat_count,amount:selected.amount_fen,date,terms:quote.after_sales_terms_version,displayedTerms,
      day:quote.quote_day,entry:quote.entry_source,agreed:paymentButton===$('btn-pay')&&!paymentButton.disabled,entrySaved:window.HopeJCheckout.ready(),duplicate:$('confirm-dup').checked,
      sourceQuote:quote,owner:sessionOwner(session),epoch:viewEpoch});
  }
  function checkPurchase(snap){
    if(stopped || viewEpoch!==snap.epoch || sessionOwner(session)!==snap.owner)throw stale();
    if(quote!==snap.sourceQuote || quote.after_sales_terms_version!==snap.terms || displayedBuyerTerms()!==snap.displayedTerms || quote.entry_source!==snap.entry ||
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
      await decide('已跨过北京时间零点','预计免费开封日更新为 '+order.cashier_unlock_date+'。','核对并继续');
    if(o.mock&&!await reviewDate(o))return;
    if(o.mock){await api('/api/hope/mock/pay-success/'+encodeURIComponent(o.out_trade_no),'POST',{});return;}
    const outcome=await invokeWechatPay(async()=>{
      if(!current())return null;
      const fresh=await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no));
      if(!current() || fresh.out_trade_no!==o.out_trade_no || fresh.purchase_edition!==o.purchase_edition ||
         fresh.unpaid_confirmed!==true || !usablePayOrder(fresh) ||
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
      checkoutMessage(delayedPayment,[['查询结果',()=>checkOriginal(order,{original,allowResume:true,cancelled})],['订单',loadOrders]],
        {...order,pay_status:'DELAYED'},original);
      return;
    }finally{clearTimeout(timeout);}
    if(['PAID','CLOSED','REFUNDED','ANOMALY_REVIEW'].includes(checked.pay_status))saveCheckoutDraft(null);
    if(cancelled&&checked.unpaid_confirmed===true&&usablePayOrder(checked)){
      // A historical order must be confirmed under its own terms on every retry.
      if(!window.HopeJCheckout.currentEdition(checked))return renderPayment(box,checked,true,true);
      // A reload retains only the intent. Restore facts from this owned, freshly checked
      // order without changing the active quote, its entry source or its opening date.
      const draft=loadCheckoutDraft();
      if(draft?.orderNo===checked.out_trade_no){
        saveCheckoutDraft({...draft,seatCount:checked.seat_count,unlockDate:checked.unlock_date,entry:checked.entry_source});
      }
      if(window.HopeJCheckout?.restoreChoice(checked,original))return;
    }
    if(checked.pay_status==='PAID'){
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
    let snap;
    try{snap=capturePurchase(event.currentTarget);}
    catch(error){return toast(error.message);}
    if(!snap)return refreshPurchasePage();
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
          if(!sameChoice||!sameOrderChoice(prior,snap)||!window.HopeJCheckout.currentEdition(prior)||
             prior.unpaid_confirmed!==true||!usablePayOrder(prior)){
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
          displayed_terms_version: snap.displayedTerms,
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
        if(["CHECKOUT_PAGE_CHANGED","CHECKOUT_TERMS_CHANGED"].includes(postErr.reason))return refreshPurchasePage();
        if (postErr.reason==="CHECKOUT_QUOTE_CHANGED") {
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
      // Another request may have won this intent after our lookup.
      if(!window.HopeJCheckout.currentEdition(ord))return await checkOriginal(ord,{original:true,allowResume:true});
      if(ord.pay_status==='UNPAID'&&!ord.pay_params){renderPayment(box,ord);return;}
      const cancelled=await payOriginal(ord,()=>checkPurchase(snap));
      await checkOriginal(ord,{cancelled});
    } catch (e) {
      if(e.name!=='StalePage'&&!$('view-checkout').hidden){
        const d=loadCheckoutDraft();
        if(d?.orderNo){
          checkoutMessage(delayedPayment,[['查询结果',()=>checkOriginal({out_trade_no:d.orderNo},{allowResume:true})],['订单',loadOrders]]);
        }else if(d&&(!e.status||e.status>=500)&&!e.message.includes('许愿服务暂时满额')){
          checkoutMessage(delayedPayment,[['查询结果',recoverCheckout],['订单',loadOrders]]);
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
    const resume=allowResume&&checked.pay_status==='UNPAID'&&checked.unpaid_confirmed===true&&usablePayOrder(checked);
    const action=(label,fn)=>paymentAction(box,label,fn);
    if(checked.pay_status==='PAID'){
      notice.textContent='支付成功！填写截止：'+bjTime(checked.write_deadline_at)+' · 开封日：'+checked.unlock_date;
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
      notice.textContent='本单不能继续付款。';
      action('去许愿',()=>window.HopeJCheckout?.subpage('order'));
    }else if(['REFUNDED','ANOMALY_REVIEW'].includes(checked.pay_status)){
      notice.textContent=checked.pay_status==='REFUNDED'?'可在原单查看详情。':'请勿重复付款。如有疑问，请从原单申请售后。';
      action('查看原单',()=>loadOrders(checked.out_trade_no));
    }else{
      const unpaid=checked.pay_status==='UNPAID';

      const stage=unpaid&&checked.prepay_stage;
      notice.textContent=stage==='PREPARING'?'原单正在准备收银台。':
        stage==='REVIEW_ONLY'?'原订单暂停继续支付，可从原单申请售后。':
        stage==='AI_CAPACITY'?'许愿服务暂时满额，已暂停付款。':
        stage==='EXPIRED'?'原订单已超过支付时限，请稍后刷新。':
        resume?'已核实原单尚未付款。':delayedPayment;
      if(!resume)action('查询结果',()=>checkOriginal(checked,{original:recovered,allowResume:true}));
      const description='订单尾号　'+checked.out_trade_no.slice(-4)+'\n人数　'+checked.seat_count+' 人\n金额　'+fenToYuan(checked.amount_fen)+'\n只继续本单，不创建新订单。';
      const sameOriginal=res=>res.out_trade_no===checked.out_trade_no&&res.purchase_edition===checked.purchase_edition&&sameOrderChoice(res,{
        seats:checked.seat_count,amount:checked.amount_fen,date:checked.unlock_date,entry:checked.entry_source});
      if(unpaid&&checked.prepay_retry_available===true)action('重新准备这笔原单',async()=>{
        const res=await api('/api/hope/orders/'+encodeURIComponent(checked.out_trade_no)+'/prepare','POST',{},undefined,'inline');
        if(!sameOriginal(res))throw Error('原订单信息有变化，请重新核对。');
        // Preparing the original order can never open a cashier.
        await checkOriginal(res,{original:recovered,allowResume:true});
      });
      if(resume)action('核对原单',async()=>{
        if(!await decide('继续支付原单？',description,'继续支付'))return;
        if(!await window.HopeJCheckout.confirmOriginal(checked))return;
        const prior=await api('/api/hope/orders/'+encodeURIComponent(checked.out_trade_no),'GET',undefined,undefined,'inline');
        if(!sameOriginal(prior))throw Error('原订单信息有变化，请重新核对。');
        const cancelled=prior.unpaid_confirmed===true&&await payOriginal(prior);
        await checkOriginal(prior,{original:recovered,cancelled});
      });
      if(resume)action('稍后处理',()=>loadOrders(checked.out_trade_no));else action('订单',loadOrders);
    }
    window.HopeJCheckout?.payment(checked,{original:recovered,resumable:resume});
  }

  // Archive and participant support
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
        },{task:true});
      helpInput=$('sheet-fields').querySelector('textarea');
      const answer=await helpForm;
      if(answer&&receipt&&live())toast((recovered==='existing'?'已有未结求助包含相同内容，编号 ':
        recovered==='received'?'已在原单查到相同求助的新记录，编号 ':'已受理，编号 ')+receipt.case_no+
        (recovered==='received'&&receipt.status==='CLOSED'?'，该记录现已结案。':''));
    }catch(error){if(live()&&error.name!=='StalePage')toast(error.message);}

  }

  async function loadHome(panel='',expId=null,offset=0,purchaseFilter=null,claimedInvite=null,replace=false) {
    const resumed=panel==='claimed-invite';
    if(resumed)showViewWithNavigation('home',[panel,expId,0,'gift',claimedInvite],true);
    else showViewWithNavigation('home',[panel,expId],replace);
    if(window.HopeJAssets)await activateScreen('home');
    const query=new URLSearchParams(expId?{experience_id:expId}:{purchase:purchaseFilter||'all',offset});
    const data=await api('/api/hope/wishes/mine?'+query);
    if(resumed){
      // Preview already identified the original claimer. A separate fresh
      // authenticated archive receipt must corroborate that exact seat and
      // experience before showing any record or enabling any action.
      const own=data.items.find(x=>x.experience_id===expId&&x.my_seat_id===claimedInvite?.seatId&&!x.is_buyer);
      if(!own){
        const node=document.createElement('p');node.textContent='暂时无法核实这份礼物的本人记录。请用原领取微信重新打开。';
        const back=document.createElement('button');back.type='button';back.textContent='查看全部历史记录';back.onclick=()=>loadHome();
        $('my-wishes-list').replaceChildren(node,back);return;
      }
      data.items=[own];data.next_offset=null;purchaseFilter='gift';
    }
    const list = $('my-wishes-list');
    const j=window.HopeJMine;
    const homeBack=()=>loadHome();
    const current=j&&data.items.find(x=>x.experience_id===expId);
    if(current&&panel==='arrival'&&current.is_unlocked&&current.has_unlockable_content){
      const letters=window.HopeFolio.letterProgress(current);
      // A previous arrival history entry may be restored after another tab
      // has opened a letter. Re-read the receipt and show the actual list,
      // replacing that stale history entry instead of replaying first-open.
      if(letters==='remaining'||letters==='read')return loadUnlock(expId,current.sealed_wish_id,null,true);
      list.replaceChildren(window.HopeAlbum.arrival(current,{open:()=>loadUnlock(expId,current.sealed_wish_id),back:homeBack}));
      return;
    }
    const items=data.items;
    const cards=items.map(item => {
      let main=null;
      const actions = document.createElement('div');
      actions.className = 'row';
      const addCard = (label, type, url) => {
        const b=document.createElement('button'); b.className='btn small'; b.textContent=label;
        b.onclick=()=>showShareCard(type,url,new URL('/h5',location.origin).href);
        actions.append(b);
      };
      const expiredEmpty=item.my_wish_status==='EXPIRED'&&!item.has_unlockable_content;
      if (item.can_save_return_card&&!expiredEmpty) {
        addCard('保存我的回访凭证','回访凭证 · '+item.unlock_date,
                item.sealed_wish_id?'/api/hope/tickets/'+item.sealed_wish_id+'/png':
                  '/api/hope/experiences/'+item.experience_id+'/return-card.png');
      }
      if (item.my_seat_id && item.my_wish_status === 'EDITING') {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '继续写';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        main=b;
      }
      if (item.sealed_wish_id && !item.is_unlocked) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '查看纪念票';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        main=b;
      }
      if (item.is_buyer) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '邀请记录';
        b.onclick = () => loadSentSeats(item.experience_id);
        actions.append(b);
      }
      if (item.is_unlocked && item.has_unlockable_content) {
        const b = document.createElement('button');
        b.className = 'btn primary small';
        b.onclick = () => loadUnlock(item.experience_id, item.sealed_wish_id);
        const letters=window.HopeFolio.letterProgress(item);
        b.textContent=item.wish_opened||letters==='read'?'回看':letters==='remaining'?'继续拆':'打开';
        if(!item.wish_opened&&letters!=='read'&&letters!=='remaining')b.onclick=()=>loadHome('arrival',item.experience_id);
        main=b;
      }
      if(item.has_unlockable_content&&!item.is_unlocked){
        const wx=document.createElement('button');
        wx.className='btn small';wx.textContent='设置提醒';wx.onclick=()=>reminderSettings(item);
        actions.append(wx);
      }
      // Keep cancellation available for pending SMS even after opening.
      const cancellableSmsStatuses = ['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'];
      const hasReminderPanel=!item.is_unlocked&&item.has_unlockable_content;
      if (!hasReminderPanel&&cancellableSmsStatuses.includes(item.sms_reminder_status)) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '取消短信提醒';
        b.onclick = () => cancelSmsReminder(item.experience_id);
        actions.append(b);
      }
      if(item.is_buyer&&item.has_unlockable_content){
        const copy=document.createElement('button');copy.className='btn small';copy.textContent='复制提醒文字';
        copy.onclick=async()=>{
          const message='我们约好在 '+item.unlock_date+' 免费开封，请用原微信从 '+new URL('/h5',location.origin).href+' 回到历史记录。';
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
      {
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
      return j.archiveCard(item,main,[...actions.children]);
    });
    const paging=[offset>0&&['上一页',Math.max(0,offset-40)],data.next_offset!=null&&['下一页',data.next_offset]].filter(Boolean);
    const pager=paging.length?document.createElement('nav'):null;
    if(pager)pager.setAttribute('aria-label','愿望记录分页');
    paging.forEach(([title,n])=>{const btn=document.createElement('button');btn.type='button';btn.className='btn';btn.textContent=title;
      btn.onclick=()=>loadHome('',null,n,purchaseFilter);pager.append(btn);});
    const pending=(data.pending_orders||[]).map(order=>{
      const unresolved=order.pay_status==='UNPAID';
      const label=unresolved?'付款确认中':'付款待核实';
      const section=j.node('section','book-pending',j.node('strong','',label),
        j.node('p','','订单尾号 '+order.out_trade_no.slice(-4)+' · '+fenToYuan(order.amount_fen)),
        j.primary(unresolved?'查原单':'查看订单',()=>unresolved?
          loadCheckout({checkOrder:order.out_trade_no}):loadOrders(order.out_trade_no)));
      return section;
    });
    const hasPending=pending.length>0||data.has_pending_order;
    const hasRecords=data.items.length>0||data.has_records;
    if(pager)cards.push(pager);
    const shareLink=j.node('p','explain');shareLink.setAttribute('role','status');
    const extra=j.node('details','j-privacy',j.node('summary','','其他服务'),
      j.node('div','j-archive-menu',
        j.legalLinks('purchase-v5'),
        j.button('分享介绍',()=>shareIntroduction(shareLink),'secondary'),shareLink));
    // Keep the reader's tab for this pagination chain only. Entering the
    // archive anew (including after a change of identity) uses its own default.
    list.replaceChildren(window.HopeAlbum.archive(cards,{pending,
      initialFilter:purchaseFilter||'all',onFilter:type=>loadHome('',null,0,type),orders:()=>loadOrders(),
      offer:hasPending||hasRecords?null:j.primary('去许愿',loadCheckout),extra,
      back:resumed?homeBack:null,renew:!resumed&&!hasPending&&hasRecords?startRenewal:null,
      homepage:hasPending||hasRecords?null:()=>loadCheckout({reverifiedQuote:true}),backLabel:resumed?'全部历史记录':null,scoped:resumed}));
  }

  function reminderSettings(item){
    const epoch=viewEpoch,owner=sessionOwner(session),ok=()=>viewEpoch===epoch&&!stopped&&!parked&&owner===sessionOwner(session);
    const path='/api/hope/experiences/'+item.experience_id;
    return window.HopeFolio.reminder(item,{valid:ok,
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
        (err.status===409||err.status===503?err.message:'操作结果尚未确认，请回到历史记录核对。'):
        '暂时无法核实提醒状态。请保存回访凭证，不影响免费开封。','知道了');
    }
  }

  async function cancelSmsReminder(expId) {
    try {
      const receipt=await api(`/api/hope/experiences/${expId}/sms-reminder`, 'DELETE');
      if(receipt?.cancelled===true){await loadHome();toast('已取消开封短信并清理手机号');}
      else{await loadHome();toast('本次未取消开封短信，请查看当前提醒状态。');}
    } catch (e) { toast(e.message); }
  }

  async function shareIntroduction(shareLink) {
    const qrPath='/api/hope/cards/qr.png?kind=product_intro',ready=await prepareGiftShare('42',qrPath);
    if(!ready)return;
    const url = new URL('/h5/share', location.origin).href;
    shareLink.textContent='普通产品介绍，不含私人邀请。';
    showShareCard('明年的你，还想要同一件事吗？',qrPath,url,'和 AI 聊清真正想要的，锁上礼盒。一年后，拆开看看今天的自己。',false,null,ready);
    resetJShare=window.HopeGiftArt.intro(ready, async () => {
      if(!navigator.share)return toast('可在微信右上角转发，或复制介绍链接。');
      try{await navigator.share({title:'时光存折',text:'给一年后的自己留一份礼物',url});}
      catch(err){if(err.name!=='AbortError')toast('可复制下方介绍链接。');}
    });
  }
  const renewWish=()=>location.assign('/h5/renew');
  let jStudio=null,pendingReplyReload=null;
  let guideStep=0, guideAvailable=true, guideBusy=false;
  // Only the two in-studio, explicitly authorized readbacks transfer an
  // unsaved reply across a studio epoch. Normal navigation/exit never calls
  // this helper. The server's separate reply version, not the changed wish
  // version, determines whether the local letter still belongs to this seat.
  function carryReplyForReload(){
    const current=jStudio;
    if(!current?.inviteId||!current.replyEdit||current.replyEdit.version!==current.replyVersion)return null;
    return {owner:sessionOwner(session),seat:activeSeatId,exp:activeExpId,inviteId:current.inviteId,version:current.replyVersion,
      edit:{...current.replyEdit},uncertain:current.replyUncertain};
  }
  function studioHasLocalEdits(){
    if(!studioReady||studioSealed)return false;
    const view=$('view-studio');
    const visible=selector=>Array.from(view.querySelectorAll(selector)).find(el=>el.getClientRects().length);
    const wish=visible('#j-wish')?.value??jStudio.wish;
    if(wish.trim()!==seenText)return true;
    if(jStudio.replyEdit&&(jStudio.replyEdit.body!==(jStudio.reply.body||'')||jStudio.replyEdit.signature!==(jStudio.reply.signature||'')))return true;
    const answer=visible('#j-idea, #j-followup')?.value??jStudio.input;
    return !!answer?.trim()&&answer.trim()!==(jStudio.persistedInput||'').trim();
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
    return window.HopeAutosave.create(current,async (edit,previous)=>{
      const path='/api/hope/seats/'+seat;
      if(textSize(edit.text)>500)throw Error('请缩短到 500 字以内');
      if(edit.stage==='ready'){
        // Clearing a handwritten wish is an edit too. Do not restore the old
        // text when the writer returns to the question or reopens the page.
        if(!previous&&edit.text===seenText)return;
        const version=seenVersion;
        const result=await persistEdit(path+'/draft',{wish_text:edit.text,expected_draft_version:version,
          mode:'HANDWRITTEN',previous_text:previous?.stage==='ready'?previous.text:undefined},path+'/draft',
          d=>d.status==='EDITING'&&d.draft_version===version+1&&d.current_wish===edit.text?d:null);
        if(!current())throw stale();
        seenVersion=result.draft_version;seenText=edit.text;
        if(!result.analysis_valid)state.analysis='';
        state.revisitValid=result.revisit_valid;
        state.unsavedOriginal=!result.analysis_valid&&state.candidate!==edit.text;
      }else{
        const revision=state.unsentRevision;
        const result=await persistEdit(path+'/unsent',{...edit,revision,previous:previous?.stage==='ready'?undefined:previous,
          expected_draft_version:seenVersion,expected_step:guideStep},path+'/draft',
          d=>d.status==='EDITING'&&d.unsent_revision===revision+1&&d.guide_step===guideStep&&
            d.draft_version===seenVersion&&(d.unsent?.text||'')===edit.text?{revision:d.unsent_revision}:null);
        if(!current())throw stale();
        state.unsentRevision=result.revision;state.persistedInput=edit.text;
      }
    },(message,retry)=>{
      const status=$('j-unsaved');
      if(!status||!current())return;
      if(message==='已保存'||message==='保存中…'){
        status.hidden=true;status.textContent='';status.dataset.saved=String(message==='已保存');return;
      }
      status.dataset.saved='false';status.hidden=false;status.textContent=message;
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
    if(!jStudio||!studioReady||studioSealed||$('view-studio').hidden)return;
    const current=jStudio, epoch=studioEpoch;
    const isCurrent=()=>epoch===studioEpoch&&jStudio===current&&studioReady&&!studioSealed;
    const capture=root=>{
      const input=root.querySelector('#j-idea, #j-followup');
      if(input)current.input=input.value;
      const editor=root.querySelector('#j-wish');
      if(editor)jStudio.wish=editor.value;
    };
    const advance=(root,event,button)=>{
      capture(root);
      const choice=button?.dataset?.choice;
      if(choice!==undefined){
        current.choice=current.options[Number(choice)];
        return sendAi(current.choice);
      }
      current.choice=null;
      const consent=root.querySelector('#folio-consent');
      if(consent&&!current.consented){
        if(!current.input.trim()){root.querySelector('#j-idea').focus();return;}
        current.consented=true;
      }
      return sendAi(current.input);
    };
    const show=next=>{current.stage=next;renderJStudio(next);};
    const hand=root=>{
      capture(root);
      // The unsent answer belongs to this question, never to the wish editor.
      if(current.failure?.canResume){
        current.choice=null;
        current.failure=null;
      }
      current.message='';
      show('ready');
    };
    if(stage==='ready')window.HopeParcel?.preload();
    const needsGuide=!current.guideReceived&&!current.exhausted;
    const status=current.exhausted&&stage==='ready'&&!current.candidate?'AI 就陪你梳理到这里。\n接下来，用自己的话写下愿望吧。':needsGuide&&!guideAvailable?'尚未完成梳理，暂时无法继续。请从原单求助。':stage==='paused'?current.failure?.message:current.message;
    const canGuide=guideAvailable&&!guideBusy&&!current.needsReload;
    const h={
      mine:()=>loadHome(),
      invite:current.gifts>0?()=>loadSentSeats(activeExpId):null,
      resume:stage==='ready'&&canGuide&&!current.exhausted&&current.question&&!current.failure?root=>{
        capture(root);
        show('questioning');
      }:null,
      earlier:stage==='questioning'&&current.followups>1&&!guideBusy?async root=>{
        const seat=activeSeatId,exp=activeExpId;
        capture(root);
        if(textTrim(current.input)&&!await decide('返回上一题？','这道题还没发送的回答将被替换，手写愿望会保留。','返回上一题'))return;
        if(!isCurrent())return;
        await api('/api/hope/seats/'+seat+'/ai/previous','POST',{
          expected_step:guideStep,expected_draft_version:seenVersion,revision:current.unsentRevision
        },undefined,'inline');
        if(isCurrent())await openStudio(seat,exp);
      }:null,
      back:async root=>{
        capture(root);
        if(stage==='ready'&&!textTrim(jStudio.wish))jStudio.wish=seenText;
        if(studioHasLocalEdits()){
          if(!await decide('离开写愿望？','已经保存的草稿和对话仍在。本页未保存的改动不会保留。','离开'))return;
        }
        if(isCurrent())return mobile.returnToArchive(loadHome);
      },
      ask:canGuide?advance:null,
      hand:!needsGuide&&!guideBusy?hand:null,
      retry:canGuide&&current.failure?.retry?()=>sendAi(current.failure.input,current.failure):null,
      reload:current.needsReload?async root=>{
        capture(root);
        if(studioHasLocalEdits()&&!await decide('重新读取草稿？','本页未保存的修改将丢失，请先复制需要保留的文字。','重新读取'))return;
        if(isCurrent())await openStudio(activeSeatId,activeExpId,null,carryReplyForReload());
      }:null,
      seal:!needsGuide&&!guideBusy?root=>{capture(root);return confirmSeal();}:null,
    };
    if(!guideBusy){
      // Synchronize the visible version before changing screens or handing text to AI.
      for(const key of ['invite','earlier','back','ask','hand','resume','seal','mine']){
        const run=h[key];
        if(run)h[key]=async(...args)=>{
          if(current.sending)return;
          current.sending=true;
          const choices=args[0]?.querySelector?.('.ws-options');
          if(choices)choices.inert=true;
          try{
            if(current.saveQueue.dirty()&&!await current.saveQueue.flush())return;
            if(isCurrent()&&!guideBusy&&args[0]?.isConnected!==false)return await run(...args);
          }finally{
            if(choices)choices.inert=false;
            current.sending=false;
          }
        };
      }
    }
    const root=window.HopeFolioStudio[stage]({
      gifts:current.gifts,needsReply:!!current.inviteId,date:seenDate,when:nextYear(seenDate)?'明年':'到开封那天',
      input:current.input,previous:current.previous,question:current.question,options:current.options,choice:current.choice,
      wish:current.wish,aiDraft:!!current.candidate&&current.wish===current.candidate,deadline:current.deadline,serverNow:current.serverNow,status,busy:guideBusy,
    },h);
    if(root&&!guideBusy){
      const field=root.querySelector('#j-wish,#j-idea,#j-followup');
      if(field){
        current.saveQueue.bind([field],()=>({stage,text:textTrim(field.value)}));
        if(stage==='ready'&&textTrim(field.value)!==seenText&&!current.needsReload)
          current.saveQueue.change({stage,text:textTrim(field.value)});
      }
    }
    root?.querySelector('#j-wish')?.addEventListener('input',event=>{
      const value=event.target.value;
      jStudio.wish=value;
    });
  }

  function lockStudioAsSealed(res, celebrate=false) {
    const {inviteId,inviter}=jStudio||{};
    studioSealed=true;
    clearPrivateStudioDom();
    const myEpoch=studioEpoch,expId=activeExpId,F=window.HopeFolio;
    const valid=()=>myEpoch===studioEpoch&&studioSealed&&!$('view-studio').hidden&&!stopped&&!parked;
    const root=F.surface('15',F.bar('')+'<h2>礼盒已锁好</h2>'+F.lock(res.unlock_date),[]);
    root.id='j-studio-screen';
    window.HopeControls.back(root.querySelector('.ff-bar'),loadHome,'返回历史记录');
    $('view-studio').append(root);
    const sealing=celebrate&&!res.idempotent ? window.HopeParcel?.play({
      reverse:true,
      labels:inviteId?['只给自己','写给'+(inviter||'赠礼的人')]:['给明年的自己'],
      valid,
    }):null;
    const hydrate=()=>api('/api/hope/wishes/mine?experience_id='+expId).then(async list=>{
      if(!valid())return;
      const item=list.items.find(item=>item.experience_id===expId);
      if(!item)throw Error('未找到这份礼物的记录。');
      const count=item.is_buyer&&item.write_window_active?item.available_count:0;
      const future=nextYear(item.unlock_date)?'明年':'开封日',self=celebrate&&!res.idempotent?'今天的我。':'当时的我。';
      const settings=()=>reminderSettings(item),invite=()=>loadSentSeats(expId);
      const newPage=F.surface('15',F.bar('')+'<h2>'+(item.is_unlocked?'又见面了，<br>当时的我。':(future+'见，<br>'+self))+'</h2>'+F.lock(item.unlock_date)+
        '<h3 class="ff-opening-date">'+F.e(F.longDate(item.unlock_date))+'</h3><p>'+(item.is_unlocked?'这份礼物已经可以拆开。':'这份礼物就能拆开了。')+'</p>',[]);
      const bar=newPage.querySelector('.ff-bar span');window.HopeControls.back(bar.parentNode,loadHome,'返回历史记录');
      const foot=newPage.querySelector('footer');
      if(!item.is_unlocked&&item.has_unlockable_content){const caption=document.createElement('p');caption.className='ff-remind-caption';caption.textContent='怕'+future+'忘了？我们可以提醒你。';foot.append(caption,F.action('设置提醒',settings,true));}
      if(count>0)foot.append(F.action('送礼物给朋友　还剩 '+count+' 份',invite));
      newPage.id='j-studio-screen';newPage.dataset.jPage='06';root.replaceWith(newPage);
      if(celebrate&&!res.idempotent&&!item.is_unlocked){
        await sealing;
        if(!valid()||stopped||parked)return;
        if(count>0&&valid()){
          const yes=await giftForm('17','这份礼物，你想送给谁？',[],'写祝福',
            '朋友需在 '+window.HopeGiftFolio.due(item.write_deadline_at)+(item.claim_write_days?' 前领取，领取后 7 天内写完。':' 前写完愿望并锁上礼盒。'),{back:'稍后再送',count,opening:item.unlock_date});
          if(yes&&valid())return loadSentSeats(expId);
          return;
        }
      }
    }).catch(()=>{
      if(myEpoch!==studioEpoch || !studioSealed || !root?.isConnected || root.querySelector('[data-ticket-retry]'))return;
      const retry=document.createElement('button');retry.type='button';retry.className='btn secondary';
      retry.dataset.ticketRetry='1';retry.textContent='提醒和邀请信息未加载，重新获取';
      retry.onclick=()=>{retry.remove();hydrate();};root.append(retry);
    });
    hydrate();
  }

  let seenVersion,seenText,seenDate,aiIntent=null;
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
      const b=document.createElement('button');b.type='button';b.className='btn';b.textContent='返回历史记录';b.onclick=()=>loadHome('',expId);section.append(help,b);
      $('view-studio').prepend(section);return;
    }
    if (d.status === 'EXPIRED' || d.status === 'DELETED') {
      toast('该愿望已过期或已删除，无法继续编辑');
      return loadHome();
    }
    studioReady=true;
    aiIntent=null;
    seenVersion=d.draft_version;seenText=d.current_wish||'';seenDate=d.unlock_date;
    guideStep=d.guide_step||0;
    guideAvailable=d.guide_available!==false&&d.guide_runtime_available!==false;
    jStudio={
      wish:seenText,gifts:0,followups:d.followup_count,guideReceived:d.guide_received,exhausted:d.guide_exhausted,inviteId:d.invite_id,inviter:d.inviter,
      reply:d.reply||{},claimSignature:d.claim_signature,replyVersion:d.reply_version,replyEdit:null,replyUncertain:false,consented:!!d.guide_received,
      stage:d.guide_exhausted||d.guide_received&&d.mode==='HANDWRITTEN'?'ready':!d.guide_received?'opening':d.pending_question&&guideAvailable?'questioning':d.current_wish?'ready':'opening',
      candidate:d.ai_candidate||'',message:guideAvailable||d.guide_available===false?'':!d.guide_received?'AI 暂不可用。可先写下想法，稍后再试。':'AI 暂不可用，还可以用原话或自己写。',
      input:!d.guide_exhausted&&!d.guide_received?(d.current_wish||d.original_input||''):'',previous:[...(d.recent_guide_history||[])].reverse().find(t=>['USER_INITIAL','USER_ANSWER','USER_FEEDBACK'].includes(t.role))?.content||d.original_input||'',question:d.pending_question?.question||'',
      options:d.pending_question?.options||[],echoLabel:d.followup_count>1?'你最初说':'你刚才说',
      analysis:d.analysis_valid?(d.ai_analysis||''):'',revisitValid:d.revisit_valid,deadline:d.write_deadline_at,serverNow:d.server_now,
      unsavedOriginal:!!d.current_wish&&!d.analysis_valid&&d.current_wish!==d.ai_candidate,
      unsentRevision:d.unsent_revision,
    };
    jStudio.saveQueue=studioQueue(jStudio);
    if(d.unsent?.text&&!d.guide_exhausted&&
       (d.unsent.stage===jStudio.stage||d.unsent.stage==='questioning'&&d.pending_question))jStudio.input=d.unsent.text;
    jStudio.persistedInput=jStudio.input;
    if(retainedReply&&retainedReply.owner===sessionOwner(session)&&
       retainedReply.seat===seatId&&retainedReply.exp===expId&&retainedReply.inviteId===d.invite_id&&
       retainedReply.version===d.reply_version&&d.status==='EDITING'){
      jStudio.replyEdit=retainedReply.edit;jStudio.replyUncertain=retainedReply.uncertain;
    }
    // The invitation shortcut is optional. A recipient never has gifts to send from this seat.
    if(jStudio.inviteId)return renderJStudio();
    let ownership;
    try{ownership=await api('/api/hope/wishes/mine?experience_id='+encodeURIComponent(expId),'GET',undefined,undefined,'inline');}
    catch(error){
      if(error.name==='StalePage')throw error;
      if(myEpoch===studioEpoch){renderJStudio();toast('暂时无法核对赠礼份数，请从历史记录查看。');}
      return;
    }
    if(myEpoch===studioEpoch&&jStudio&&!studioSealed){
      const item=ownership.items.find(i=>i.experience_id===expId&&i.my_seat_id===seatId&&i.is_buyer&&i.write_window_active);
      jStudio.gifts=item?.available_count||0;
    }
    if (myEpoch !== studioEpoch || studioSealed) return;
    renderJStudio();
  }

  function guideStatus(message='') {
    if(jStudio)jStudio.message=message;
  }
  async function sendAi(answer,original=null) {
    if(!jStudio||!studioReady||studioSealed||guideBusy||!guideAvailable)return;
    const text=textTrim(answer);
    if(textSize(text)>500)return toast('回答最多 500 字，请缩短后再发送');
    if(!text)return toast('请选择一个回答，或用自己的话写下来');
    const myEpoch=studioEpoch,mySeat=activeSeatId,displayVersion=seenVersion,displayStep=guideStep;
    const requestVersion=original?.requestVersion??displayVersion,requestStep=original?.requestStep??displayStep;
    const current=jStudio,wishAtRequest=jStudio.wish;
    if(!current.consented){
      if(!await decide('让 AI 帮我梳理','只发送本人这份愿望的相关输入和问答。请不要写姓名、住址或联系方式。祝愿与回赠不会发送。','同意并发送'))return;
      if(myEpoch!==studioEpoch||current!==jStudio)return;
      current.consented=true;
    }
    const unsaved=wishAtRequest.trim()!==seenText;
    const editorFeedback=original?.editorFeedback??!!current.revisingPrevious;
    const fingerprint=JSON.stringify([mySeat,requestVersion,requestStep,text,editorFeedback]);
    if(aiIntent&&aiIntent.key!==fingerprint)return toast('上一轮还没核实，请重试原请求或重新打开草稿。');
    const valid=()=>myEpoch===studioEpoch&&mySeat===activeSeatId&&!studioSealed;
    if(!valid()||guideBusy||displayVersion!==seenVersion||displayStep!==guideStep)return;
    aiIntent=aiIntent||{key:fingerprint,id:original?.requestId||randId('ai_')};
    const requestId=aiIntent.id;
    guideBusy=true;
    if(current.failure)current.failure={...current.failure,message:'正在重试…'};
    current.needsReload=false;
    guideStatus('正在读你的想法…');
    renderJStudio();
    try{
      const res=await api('/api/hope/seats/'+mySeat+'/ai/turn','POST',{
        processing_provider:"deepseek",processing_consent:!!current?.consented,request_id:aiIntent.id,expected_draft_version:requestVersion,expected_step:requestStep,
        user_input:text,question_only:true,finish_now:false,editor_feedback:editorFeedback,
      },undefined,'inline');
      if(!valid())return;
      aiIntent=null;
      if(res.draft_version<seenVersion||res.guide_step<guideStep)return;
      const inputEl=document.querySelector('#j-idea, .j-other-answer:not([hidden]) textarea');
      // A retry uses the same request. Preserve edits made while its first
      // attempt was in flight, even though the paused view is read-only.
      const latestInput=current.choice?text:inputEl?.value??(current.stage==='paused'?current.input:'');
      const newerInput=latestInput.trim()!==text?latestInput:'';
      const liveEditor=document.querySelector('#j-wish');
      if(liveEditor)jStudio.wish=liveEditor.value;
      const localEdit=unsaved||current.wish!==wishAtRequest;
      guideStep=res.guide_step??guideStep;
      guideAvailable=res.guide_available!==false;
      seenVersion=res.draft_version;
      seenText=res.type==='draft'?res.candidate_wish:(res.current_wish??seenText);
      if(!localEdit)jStudio.wish=seenText;
      if(res.type==='ask'||res.type==='draft')current.persistedInput='';
      else if(res.preserved_input===text)current.persistedInput=text;
      guideStatus('');
      if(current){current.exhausted=res.guide_exhausted===true;if(['ask','draft'].includes(res.type))current.revisingPrevious=false;}
      if(current&&['ask','draft'].includes(res.type))current.guideReceived=true;
      if(res.type==='ask'){
          Object.assign(current,{stage:'questioning',followups:res.followup_count,choice:null,question:res.question,options:res.options||[],
            previous:text||current.previous,echoLabel:'你刚才说',input:newerInput,failure:null});
      }else if(res.type==='draft'){
        if(newerInput)current.wish=newerInput;
        Object.assign(current,{stage:'ready',question:'',options:[],candidate:res.candidate_wish,
          analysis:localEdit?'':res.analysis||'',revisitValid:res.revisit_question_turn_id!=null,unsavedOriginal:localEdit,input:newerInput,failure:null});
        if(localEdit||newerInput)guideStatus('你的新输入还在，试写没有覆盖它。');
      }else{
        const code=res.error_code,message=!current.guideReceived&&!current.exhausted
          ?'还没有完成这次梳理，已保留你的输入。请重试，或从历史记录求助。'
          :res.message||'AI 暂时无法继续，可以自己写。';
        guideStatus(message);
        if(current){
          if(code==='AI_DAILY_BUDGET'){guideAvailable=false;}
          const retry=res.retryable===true&&guideAvailable;
          Object.assign(current,{stage:'paused',input:current.choice?current.input:newerInput||text||res.preserved_input||current.input,
            failure:{message,retry,input:text,requestId:res.retry_new_request?null:requestId,editorFeedback,
              canResume:res.guide_step===displayStep&&!!current.question&&guideAvailable,
              requestVersion:res.retry_original_request===false?seenVersion:requestVersion,
              requestStep:res.retry_original_request===false?guideStep:requestStep},needsReload:false});
        }
      }
      if(current.exhausted&&res.type!=='draft'){
        const retained=(newerInput||res.preserved_input||text||current.input||'').trim();
        if(!jStudio.wish.trim()&&retained){jStudio.wish=retained;current.unsavedOriginal=true;}
        current.stage='ready';current.failure=null;
        guideStatus('');
      }else if(!guideAvailable&&res.type==='ask'&&current){
        current.stage='paused';
        current.failure={message:'AI 就陪你梳理到这里。接下来，用自己的话写下愿望吧。',retry:false};
      }else if(!guideAvailable&&res.type==='draft'){
        guideStatus('');
      }
    }catch(e){
      if(!valid())return;
      const uncertain=!e.status||e.status>=500;
      if(!uncertain)aiIntent=null;
      guideStatus(e.message);
      if(current){
        const latest=document.querySelector('#j-idea, .j-other-answer:not([hidden]) textarea')?.value;
        if(!current.choice)current.input=latest||(current.stage==='paused'&&current.input)||text||current.input;
        current.stage='paused';
        current.needsReload=e.status===409;
        current.failure={message:e.message,retry:uncertain,input:text,requestId,editorFeedback,requestVersion,requestStep};
      }
    }finally{
      if(valid()){guideBusy=false;renderJStudio();}
    }
  }
  async function confirmSeal(){
    if (!studioReady || studioSealed || guideBusy) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    const wishText = jStudio.wish;
    const changedText=textTrim(wishText)!==seenText;
    if (!mySeat || !textSize(wishText))return toast('请先写下要封存的愿望');
    if(textSize(wishText)>500)return toast('愿望正文最多 500 字，请缩短后再锁上礼盒');
    const state=jStudio;
    const valid=()=>myEpoch===studioEpoch&&mySeat===activeSeatId&&!studioSealed&&!guideBusy&&state===jStudio;
    try {
      let reviewVersion=null;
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
              saveDraft:async (fields,previous)=>{
                if(!valid())throw stale();
                const version=state.replyVersion,path='/api/hope/seats/'+mySeat;
                const saved=await persistEdit(path+'/reply',{...fields,previous,partial:true,invite_id:state.inviteId,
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

          let backTo='wish';reviewVersion=seenVersion;
          const confirmed=await giftForm('25','两份心意，一起锁好',[],'一起锁上礼盒',
            '锁上后，不能再改，也不能提前看。',{back:'修改愿望',editReply:()=>{backTo='reply';},
              wish:seenText,inviter:state.inviter,reply:state.reply,opening:window.HopeGiftFolio.date(seenDate)});
          if(confirmed)break;
          if(!valid()||backTo!=='reply'){if(valid())$('j-wish')?.focus();return;}
        }
      }
      if(!valid())return;
      const reviewed=reviewVersion??seenVersion;
      if(!state.inviteId&&!await decide('确认锁上礼盒','愿望：'+wishText+'\n读者：仅本人\n开封日：'+seenDate+'\n锁上后不能修改、追加或提前查看。','锁上礼盒'))return;
      if(!valid()||seenVersion!==reviewed)return;
      const res = await withPending('seal:'+mySeat,'正在锁上礼盒…',()=>api(`/api/hope/seats/${mySeat}/seal`, 'POST', {
        confirmed_explicitly:true,expected_draft_version:reviewed,
        expected_invite_id:state.inviteId,expected_reply_version:state.replyVersion,
      }));
      if(!res)return;
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      $('page-feedback').hidden=true;
      $('page-error').textContent='';
      lockStudioAsSealed(res,true);
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  }

  // ---- 4. Sent Seats (Fix I05: show saveable inline QR card!) ----
  let resetJShare=null,shareCardGeneration=0;
  function clearShareCard() {
    ++shareCardGeneration;
    nativeShare?.set(null);
    const card=$('share-card-modal');
    if (card) {mobile.closeDialog(card);card.hidden=true;}
    resetJShare?.();resetJShare=null;
    $('share-card-qr')?.removeAttribute?.('src');
    const link=$('share-card-url'), meta=$('share-card-meta'), title=$('share-card-title');
    if(title) title.textContent='';
    if(link) link.textContent='';
    if(meta) meta.textContent='';
  }
  function cardImageUrl(value){
    try{
      if(typeof value!=='string'||!value)return null;
      const url=new URL(value,location.origin);
      if(url.origin!==location.origin||url.username||url.password||url.hash||url.searchParams.has('token'))return null;
      if(!/^\/api\/hope\/(?:cards\/(?:qr\.png|invite\/\d+\/qr\.png)|tickets\/\d+\/png|experiences\/\d+\/return-card\.png)$/.test(url.pathname))return null;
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
    if(design&&!staged){
      return prepareGiftShare('21',qrUrl,{recipient:design.recipient,sender:design.sender}).then(ready=>{
        if(ready)showShareCard(title,qrUrl,shareUrl,info,invitation,design,ready);
      });
    }
    ++shareCardGeneration;
    resetJShare?.();resetJShare=null;
    $('share-copy-label').textContent='复制链接';
    $('share-card-title').textContent = title;
    const personal=/\/tickets\/|\/return-card\.png$|kind=return_entry/.test(qrUrl);
    const sharingHint=$('share-card-modal').querySelector('p.muted.small');
    if(sharingHint)sharingHint.hidden=personal;
    if(personal&&!info)info='长按图片保存。换机后登录原微信，在扫一扫中从相册识别二维码。';
    nativeShare?.set(invitation?shareUrl:null);
    const meta=$('share-card-meta'); if (meta) meta.textContent=info;
    const previousQR=$('share-card-qr');
    if(staged){const next=staged.image;next.id=previousQR.id;next.className=previousQR.className;next.alt=previousQR.alt||next.alt;previousQR.replaceWith(next);}
    else {previousQR.hidden=false;previousQR.src=qrUrl;}
    $('share-card-url').textContent = shareUrl;
    $('share-card-url').hidden=personal;
    $('share-card-modal').hidden = false;
    if(design)resetJShare=window.HopeGiftArt.privateCard(design,staged);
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
    const fallback=$('share-card-modal').querySelector('.hg-copy-error');
    try {
      await navigator.clipboard.writeText(url);
      if(stillHere()){
        $('share-copy-label').textContent='已复制链接';
        if(fallback){fallback.hidden=true;target.hidden=true;}
      }
    } catch(_) {
      if(!stillHere())return;
      target.hidden=false;
      const more=target.closest('details');if(more)more.open=true;
      const r=document.createRange();r.selectNodeContents(target);
      const sel=window.getSelection();sel.removeAllRanges();sel.addRange(r);
      if(fallback){fallback.hidden=false;$('share-copy-label').textContent='复制邀请链接';}
      else $('share-copy-label').textContent='请长按已选中的链接复制';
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
    // Warm the salutation and signature before revealing the letter.
    const draft=id==='20'?args[args.length-1].draft:null;
    if(!await giftReady(id,[],draft?{recipient:draft.recipient,sender:draft.sender}:''))return null;
    return window.HopeGiftArt.form(id,...args);
  }
  async function loadSentSeats(expId) {
    activeExpId = expId;
    showView('sent',expId);
    if(window.HopeJAssets)await activateScreen('sent');
    return refreshSentSeats(expId);
  }
  async function refreshSentSeats(expId) {
    const data = await api(`/api/hope/experiences/${expId}/sent`);
    for(const [seatId,edit] of inviteEdits){
      const seat=data.seats.find(row=>row.seat_id===seatId);
      if(!seat?.available||edit.expId!==expId||edit.owner!==sessionOwner(session)||edit.version!==seat.seat_version)discardInviteEdit(seatId);
    }
    if(!await giftReady('26',data.seats))return false;
    const list = $('sent-seats-list');
    const reference=window.HopeFolio.inviteReferences(data.seats.filter(s=>!s.available),s=>s.display_label);
    list.replaceChildren(...data.seats.map(s => {
      const inviteRef=reference(s);
      const card = document.createElement('div');
      card.className = 'slip';
      card.innerHTML = friends.sentItem(s,inviteRef);
      const row = document.createElement('div'); row.className = 'row';
      if (!s.is_used && !s.write_window_ended) {
        if(s.available){
          const bInv=document.createElement('button');
          bInv.type='button';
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
            const saveInvitation=async (fields,previous)=>{
              const {revision,version}=edit,path='/api/hope/seats/'+s.seat_id+'/invitation-draft';
              const result=await persistEdit(path,{...fields,previous,revision,version},path,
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
              if(!seat?.available||seat.seat_version!==edit.version){
                discardInviteEdit(s.seat_id);
                await loadSentSeats(expId);
                toast('这份礼物的状态已变化，请查看原邀请。');
                throw stale();
              }
              edit.uncertain=false;
            };
            try{await verifyOriginal();}catch(e){if(current())toast(e.message);return;}
            let created,invitation,staged,step=18;
            // Refresh behind the sealing sheet. A read failure after issuance
            // must never re-enable the original creation form.
            const prepareCard=guardedLoad(async()=>{
              invitation=friends.inviteMeta(created,draft.sender,draft.recipient);
              discardInviteEdit(s.seat_id);
              if(!await refreshSentSeats(expId)||!current())return;
              staged=await prepareGiftShare('21',created.qr_png_url,invitation);
            });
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
                  '预览祝福','这两个名字会出现在邀请卡上。',{back:'返回修改祝福',draft,saveDraft:saveInvitation});
                if(!current())return;if(!fields){step=18;continue;}
                [draft.recipient,draft.sender]=fields;step=20;
              }else{
                const fields=await giftForm('20','写给'+draft.recipient+'的祝福',[],'锁上祝福，生成邀请卡','',
                  {back:'返回修改',draft,opening:data.unlock_date,prepareCard,
                    commit:async()=>{
                      if(!current())throw stale();
                      await verifyOriginal();
                      if(!current()||edit.pending)throw stale();
                      edit.pending=edit.uncertain=true;
                      try{created=await api('/api/hope/seats/'+s.seat_id+'/invite','POST',{
                        sender_display_name:draft.sender,recipient_label:draft.recipient,buyer_private_memo:draft.memo,
                        attached_note_body:draft.body,confirmed_explicitly:true,expected_seat_version:s.seat_version,draft_revision:draft.revision
                      });
                      if(!created?.invite_id||!created.qr_png_url||!created.share_url)throw Error('未能确认制卡结果，请返回邀请记录核对。');
                      if(!current())throw stale();
                      edit.uncertain=false;draft.body='';
                      }finally{edit.pending=false;}
                    }});
                if(!current())return;if(!fields){step=19;continue;}
                step=21;
              }
            }
            if(!current()||!created)return;
            if(!staged)return loadSentSeats(expId);
            return showShareCard('送给'+invitation.recipient+'的邀请卡',created.qr_png_url,created.share_url,
              '邀请 #'+created.invite_id+(created.claim_write_days?' · 领取截止 ':' · 填写截止 ')+bjTime(created.write_deadline_at),true,invitation,staged);
          };
          row.append(bInv);
        }

        if (s.active_invite_token) {
          const bShow = document.createElement('button');
          bShow.className = 'btn small'; bShow.textContent = '查看邀请卡';
          bShow.onclick = async () => {
            try {
              const info=await api('/api/hope/invites/'+encodeURIComponent(s.active_invite_token));
              if ($('view-sent').hidden || activeExpId!==expId || info.status!=='SELF_SENDER') return;
              showShareCard('送给'+info.recipient_label+'的邀请卡',
                `/api/hope/cards/invite/${info.invite_id}/qr.png`,
                new URL(`/h5/c/${s.active_invite_token}`,location.origin).href,
                '发件人：'+info.sender_display_name+(info.claim_write_days?' · 领取截止：':' · 填写截止：')+new Date(info.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+info.unlock_date,true,friends.inviteMeta(info,null,info.recipient_label));
            } catch(e) { toast(e.message); }
          };
          bShow.dataset.seatMain='card';row.append(bShow);
        }
      }
      card.classList.add('ff-record');card.dataset.available=String(!!s.available);card.dataset.claimed=String(!!s.is_used);
      for(const a of row.querySelectorAll('button')){a.className='ff-record-action';if(inviteRef)a.setAttribute('aria-label',a.textContent+' · '+s.display_label+' · '+inviteRef);}
      if(s.is_used){
        const read=window.HopeControls.button('查看领取记录',()=>inform('已领取',
          s.display_label+' 已领取这份礼物。'+(inviteRef?'\n'+inviteRef:'')+'\n开封日 '+s.unlock_date));
        row.append(read);
      }
      const detail=row.querySelector('button');
      if(!s.available&&detail){
        detail.className='invite-row-link';
        detail.setAttribute('aria-label',detail.textContent+' · '+s.display_label+(inviteRef?' · '+inviteRef:''));
        detail.textContent='›';
        card.append(detail);
      }else card.querySelector('.hg-controls').append(row);
      return card;
    }));
    const book=$('view-sent').querySelector('article');
    delete book.dataset.design;book.classList.remove('hg-view','hg-full');
    window.HopeGiftArt.records(book,data,loadHome);
    return true;
  }

  async function loadInviteView(token) {
    showView('invite',token);
    if(window.HopeJAssets)await activateScreen('invite');
    const path='/api/hope/invites/'+encodeURIComponent(token);
    const target=$('invite-detail'),epoch=viewEpoch;
    target.hidden=true;
    const info=await api(path);
    const current=()=>epoch===viewEpoch&&!stopped&&!parked&&!$('view-invite').hidden;
    if(!current())return;
    if(info.status==='ALREADY_MINE'){
      const {experience_id:expId,seat_id:seatId,invite_id:inviteId}=info;
      if(![expId,seatId,inviteId].every(v=>Number.isSafeInteger(v)&&v>0))throw Error('暂时无法核实这份礼物的本人记录。');
      return loadHome('claimed-invite',expId,0,'gift',{seatId});
    }
    if(['CLAIMABLE','EXPIRED'].includes(info.status)){
      if(!await giftReady(info.status==='EXPIRED'?'41':'22',[],(info.recipient_label||'')+(info.sender_display_name||''))||!current())return;
    }
    const claim=async()=>{
      if(!current()||info.status!=='CLAIMABLE')return;
      try{
        await withPending('claim:'+epoch,'正在确认领取…',async()=>{
          await verifyIdentity();
          if(!current())return;
          const reply=await api(path+'/claim','POST',{claimer_display_name:info.recipient_label,
            terms_version:document.querySelector('[name="hope-buyer-terms"]').content});
          if(!current())return;
          if(![reply?.seat_id,reply?.experience_id].every(v=>Number.isSafeInteger(v)&&v>0))throw Error('暂时无法核实领取结果，请重新打开邀请卡。');
          return openStudio(reply.seat_id,reply.experience_id);
        });
      }catch(error){if(current()&&error.name!=='StalePage')mobile.failure(error);}
    };
    friends.invite({target,info,claim,help:()=>participantHelp(info.experience_id),
      studio:()=>openStudio(info.seat_id,info.experience_id),home:loadHome,checkout:loadCheckout});
  }

  async function loadUnlock(expId, sealedWishId, opened=null, replace=false) {
    showViewWithNavigation('unlock',[expId,sealedWishId],replace);
    if(window.HopeJAssets)await activateScreen('unlock');
    const out = $('unlock-content');
    out.replaceChildren();
    const viewAtEntry=viewEpoch;
    let openedWish=null;
    if (sealedWishId) {
      const w = opened || await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', {});
      openedWish=w;
      if (w.stage === 'REVISIT_QUESTION') {
        const revisit=async(action,answer)=>{
          const result=await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST',
            action==='ANSWER'?{revisit_action:action,revisit_new_answer:answer}:{revisit_action:action});
          if(viewAtEntry===viewEpoch)return loadUnlock(expId,sealedWishId,result);
        };
        if(viewAtEntry!==viewEpoch||stopped)return;
        return window.HopeAlbum.revisit(w,out,{submit:revisit,back:loadHome,fail:mobile.failure});
      }
    }
    const items=await api('/api/hope/experiences/'+expId+'/open-items');
    if(viewAtEntry!==viewEpoch||stopped)return;
    return window.HopeAlbum.open(out,openedWish,items,{
      valid:()=>viewAtEntry===viewEpoch&&!stopped&&!parked,back:loadHome,restart:renewWish,fail:mobile.failure,
      read:id=>api('/api/hope/experiences/'+expId+'/letters/'+id+'/read','POST',{},undefined,'inline'),
      save:payload=>api('/api/hope/wishes/'+sealedWishId+'/outcome','POST',payload,undefined,'inline')});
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
      retry.type='button';retry.className='btn small';retry.textContent=orderNo&&err.status===404?'返回订单':'重新查询';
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
    const o=orderNo?data.items.find(x=>x.out_trade_no===orderNo):null;
    if(orderNo&&!o){list.replaceChildren(j.sub('未找到此订单。'));return;}
    if(!o){list.replaceChildren(j.orders(data.items,x=>loadOrders(x.out_trade_no,before,trail),()=>loadHome(),data.recovery_evaluated_at,pager,()=>loadCheckout()));return;}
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
    if(!session.is_vendor){clearVendor();box.textContent='此微信尚未绑定应用。请扫码后输入管理员提供的激活码。';return;}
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
    window.HopeAutosave?.pagehide();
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

  async function boot() {
    try {
      session = await api('/api/hope/session');
      mobile.wait('');
      initWechatShareSdk();
      const view = entryView || (session.entry === 'ORGANIC' ? 'home' : 'checkout');
      const token = entryToken;
      if(privateLanding && !token){
        stopSession('私密入口不完整。');
        return;
      }
      document.body.removeAttribute('data-checking-identity');
      if (view === 'invite' && token) await loadInviteView(token);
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
          await inform('微信开封提醒',outcome==='CONFIRMED'?'已记录你的同意。请保留回访凭证，也可在历史记录核对微信提醒状态。':
            outcome==='DECLINED'?'已取消本次申请，短信选择不变。':'没有确认本次结果，请在历史记录核对提醒状态。','知道了');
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
