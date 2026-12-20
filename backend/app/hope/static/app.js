'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const mobile=window.HopeMobile, velvet=window.HopeVelvetMotion;
  const bjTime=value=>value ? new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'short'}).format(new Date(value))+'（北京时间）' : '待确认';
  let newPurchaseApproval=null,cancelBridge=null;
  let session = null, stopped=false, viewEpoch=0, routeKey='';
  const stale=()=>Object.assign(new Error(''),{name:'StalePage'});
  const field=(label,extra={})=>({label,...extra});
  const decide=async(title,note,action='确认')=>(await mobile.form(title,[],action,note))!==null;
  const monotonic=()=>globalThis.performance?.now?.() ?? NaN;
  const cashierDeadlines=new WeakMap();
  const sessionOwner=s=>s&&[s.user_id,s.appid,s.csrf].join(':');
  const privateViews = new Set(['invite','gift','blessing','vendor_activate']);
  let entryView=null,entryToken=null;
  const privateLanding=(()=>{
    const startupUrl=new URL(location.href);
    const hashParams=new URLSearchParams(startupUrl.hash.slice(1));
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
    studio:openStudio,sent:loadSentSeats,invite:loadInviteView,gift:loadGiftView,blessing:loadBlessingView,unlock:loadUnlock};
  function stopSession(message){
    if(stopped)return;
    stopped=true;++viewEpoch;velvet?.reset();cancelBridge?.();newPurchaseApproval=null;
    mobile.forgetHistory();
    mobile.closeSheet();clearShareCard();clearPrivateStudioDom();clearVendor();wipePanels();
    clearCheckoutDisplay();session=null;
    $('page-views').hidden=true;document.querySelector('.nav').hidden=true;
    $('mobile-back').hidden=true;$('toast').hidden=true;$('mock-mark').hidden=true;
    document.body.removeAttribute('data-checking-identity');
    mobile.wait('');$('page-feedback').hidden=true;$('session-stop').hidden=false;
    $('session-message').textContent=message;
    // Ask users to reopen the original private message or scan, rather than
    // rebuilding a capability URL in a link, history, or browser storage.
    entryToken=null;
    $('session-reenter').href=entryView==='vendor' ? '/vendor' : '/h5';
    $('session-reenter').textContent=entryView==='vendor' ? '重新进入摊主工作台' : '去固定首页找回已有订单';
    if(privateLanding)$('session-message').textContent+=' 请在原消息中重新打开私密卡片。';
  }
  function wipePanels() {
    for(const id of ['my-wishes-list','orders-list','sent-seats-list','unlock-content','invite-detail','gift-detail','blessing-detail','pay-result','share-acquire-out','vendor-body','sent-meta','sealed-ticket-meta','blessing-link','studio-meta']){
      $(id).replaceChildren();
    }
    for(const id of ['sealed-ticket-img','blessing-qr-img'])$(id).removeAttribute('src');
    $('studio-sealed-panel').hidden=true;
  }
  async function verifyIdentity(){
    const owner=sessionOwner(session), lifetime=pageLifetime;
    const resp=await fetch('/api/hope/session',{method:'GET',credentials:'same-origin',cache:'no-store'});
    if(parked||stopped||lifetime!==pageLifetime||owner!==sessionOwner(session))throw stale();
    if(resp.status===401||resp.status===403){stopSession('当前微信会话已失效。请重新进入；未确认付款先查原单。摊位新购请重扫原码。');throw stale();}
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

  function clearPrivateStudioDom() {
    studioEpoch += 1;
    studioReady = false;
    seenVersion=null;seenText='';seenTargets=[];seenDate=null;aiIntent=null;toneIntent=null;
    $('draft-text').value = '';
    $('ai-input').value = '';
    $('draft-text').disabled = true;
    $('ai-input').disabled = true;
    guideStep=0; guideBusy=false; guideAvailable=true; starterIndex=0;
    $('ai-log').replaceChildren();
    $('ai-phrases').open=false;
    $('ai-phrases').hidden=true;
    $('ai-phrase-list').replaceChildren();
    $('ai-status').hidden=true;
    $('ai-status').textContent='';
    $('btn-ai-restart').hidden=true;
    $('btn-ai-revise').hidden=true;
    $('ai-opening').hidden=false;
    $('ai-starter').textContent=starters[0];
    $('draft-heading').textContent='愿望正文';
    $('ai-input').placeholder='一句话，几个词，都可以';
    $('ai-options').replaceChildren();
    $('ai-analysis-box').textContent = '';
    $('ai-analysis-box').hidden = true;
    $('share-companions').replaceChildren();
    $('incoming-shared-list').replaceChildren();
    $('incoming-shared-box').hidden = true;
    ['btn-save-draft', 'btn-ai-send', 'btn-ai-finish', 'btn-tone-gentle', 'btn-tone-firm', 'btn-confirm-seal']
      .forEach(id => { $(id).disabled = true; });
  }

  async function api(path, method = 'GET', body = undefined, signal = undefined) {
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
      resp = await fetch(path, {method, credentials:'same-origin', cache:'no-store', signal, headers,
        body:body!==undefined?JSON.stringify(body):undefined});
      if(stopped||parked||generation!==viewEpoch)throw stale();
      if(resp.status===401){stopSession('微信会话已失效。请先核对原单，摊位新购请重扫原码。');throw stale();}
      data = await resp.json();
    } catch(e) {
      if(stopped||generation!==viewEpoch||signal?.aborted)throw stale();
      const err=Error('未收到完整结果。请检查网络，先刷新状态；付款请只核对原单。');
      if(!signal)mobile.failure(err);
      throw err;
    }
    if(stopped||generation!==viewEpoch)throw stale();
    if(resp.status===403 && session){
      await verifyIdentity();
      if(stopped||generation!==viewEpoch)throw stale();
    }
    if(resp.status===403 && data.detail==='页面状态已过期，请刷新后重试'){
      stopSession('微信会话已失效或已更换。原有订单和已封存的内容不会因此消失；请重新进入，摊位新购请重扫原码。');throw stale();
    }
    if (!resp.ok) {
      const err = new Error(typeof data.detail === 'string' ? data.detail : '操作未完成，请核对后重试');
      err.status = resp.status;
      if(!signal && [409,410,429,502,503].includes(err.status))mobile.failure(err);
      throw err;
    }
    if(Number.isSafeInteger(data?.cashier_ttl_ms) && data.cashier_ttl_ms>0 && data.cashier_eligible===true)
      // Start at request dispatch, not arrival. All transit and subsequent identity
      // checks spend the server's remaining budget; a late response cannot renew it.
      cashierDeadlines.set(data,started+data.cashier_ttl_ms);
    // Mutations carry the original CSRF; bare GETs can otherwise read a newer
    // cookie after another tab changes the signed-in identity or scan entry.
    if(session && method==='GET' && !path.endsWith('/session')){
      await verifyIdentity();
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

  function showView(name,...args) {
    if(stopped||parked)throw stale();
    velvet?.reset();
    ++viewEpoch;cancelBridge?.();newPurchaseApproval=null;
    if(name!=='vendor' && vendorPage)clearVendor();
    if(name!=='studio')clearPrivateStudioDom();
    clearShareCard();
    const key=JSON.stringify([name,...args]);
    const routeChanged=key!==routeKey;
    if(routeChanged)$('toast').hidden=true;
    routeKey=key;
    for(const id of ['my-wishes-list','orders-list','sent-seats-list','unlock-content','invite-detail','gift-detail','blessing-detail']) {
      // A late failed/superseded request must never leave an old card readable.
      $(id).replaceChildren();
    }
    $('studio-sealed-panel').hidden=true;
    $('sealed-ticket-meta').textContent=''; $('blessing-link').textContent='';
    $('sealed-ticket-img').removeAttribute('src');$('blessing-qr-img').removeAttribute('src');
    if(name!=='checkout'){ $('pay-result').replaceChildren();$('pay-result').hidden=true; }
    mobile.enter(name,key,()=>views[name](...args));
    document.querySelectorAll('.view').forEach(v=>{v.hidden=true;});
    $('view-'+name).hidden=false;
    velvet?.hideOpen();
    if(routeChanged)velvet?.enter(name);
  }
  function guardedLoad(fn){
    return async(...args)=>{
      const promise=fn(...args),epoch=viewEpoch;
      mobile.wait('正在读取…');
      try{return await promise;}
      catch(e){if(epoch===viewEpoch&&!stopped)mobile.failure(e);}
      finally{if(epoch===viewEpoch)mobile.wait('');}
    };
  }
  // Also cover calls started by a button whose caller does not await the view.
  loadHome=guardedLoad(loadHome);loadCheckout=guardedLoad(loadCheckout);
  loadOrders=guardedLoad(loadOrders);loadVendor=guardedLoad(loadVendor);
  openStudio=guardedLoad(openStudio);loadSentSeats=guardedLoad(loadSentSeats);
  loadGiftView=guardedLoad(loadGiftView);loadInviteView=guardedLoad(loadInviteView);
  loadBlessingView=guardedLoad(loadBlessingView);loadUnlock=guardedLoad(loadUnlock);
  Object.assign(views,{home:loadHome,checkout:loadCheckout,orders:loadOrders,vendor:loadVendor,
    studio:openStudio,sent:loadSentSeats,invite:loadInviteView,gift:loadGiftView,blessing:loadBlessingView,unlock:loadUnlock});

  async function initWechatShareSdk() {
    // WeChat signs the loaded document URL without its fragment. A clean
    // public landing is the only surface where we enable native SDK sharing;
    // private cards retain their explicit copy/QR actions instead.
    const sdkUrl=document.querySelector('meta[name="hope-wechat-sdk"]')?.content;
    if(privateLanding || !sdkUrl || !session || location.href.split('#')[0]!==documentUrl)return;
    const page=new URL(documentUrl), query=[...page.searchParams];
    if(page.pathname!=='/h5/app' || query.length>1 ||
       (query.length===1 && (query[0][0]!=='view' || !['home','checkout'].includes(query[0][1]))))return;
    const owner=sessionOwner(session), lifetime=pageLifetime;
    const current=()=>!stopped&&!parked&&lifetime===pageLifetime&&owner===sessionOwner(session);
    try {
      if(!window.wx){
        await new Promise((resolve,reject)=>{
          const script=document.createElement('script');script.src=sdkUrl;
          script.onload=resolve;script.onerror=reject;document.head.append(script);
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
          const common={title:'HOPE 跨年愿望',desc:'今晚写下一句愿望，明年今天免费开封。',
            link:new URL('/h5/share',location.origin).href};
          wx.updateAppMessageShareData?.(common);
          wx.updateTimelineShareData?.(common);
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
            settle({ok:res?.err_msg==='get_brand_wcpay_request:ok'}));
        }catch(_){settle({ok:false});}
      }
      const readyTimer=setTimeout(()=>settle({ok:false}),5000);
      cancelBridge=()=>settle({ok:false});
      if(window.WeixinJSBridge)run();else document.addEventListener('WeixinJSBridgeReady',run);
    });
  }

  function playGentleChime() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = 528;
      gain.gain.setValueAtTime(0.08, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.6);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.6);
    } catch (_) {}
  }

  // ---- 1. Checkout (Fixes C09: never drop checkout_intent on UNPAID or bridge non-ok!) ----
  async function loadCheckout() {
    showView('checkout');
    quote=null; $('checkout-controls').disabled=true; $('btn-pay').disabled=true; $('checkout-total').textContent='待报价';
    $('agree-terms').checked=false; $('confirm-dup').checked=false;
    $('tier-list').replaceChildren(); $('promo-banner').hidden=true;
    quote = await api('/api/hope/checkout/quote');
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

    const tl = $('tier-list');
    const updateTotal=()=>{const tier=quote?.tiers.find(t=>t.seat_count===selectedSeats);
      $('checkout-total').textContent=tier?fenToYuan(tier.amount_fen):'待报价';};
    updateTotal();
    tl.replaceChildren(...quote.tiers.map(t => {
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
    $('unlock-hint').textContent = `可选范围：${quote.unlock_date_min} 至 ${quote.unlock_date_max}（默认次年同月同日）`;
    $('midnight-notice').hidden = !quote.spans_midnight;
    $('midnight-notice').textContent = quote.midnight_notice || '';
    $('after-sales-notice').textContent = quote.after_sales_notice;
    $('dup-warn-wrap').hidden = !quote.duplicate_purchase_warning;
    // A fresh, identity-checked quote is the only way to unlock controls after pagehide.
    $('checkout-controls').disabled=checkoutBusy;
    $('btn-pay').disabled = checkoutBusy || (quote.entry_source === 'DIRECT_SCAN' && ['INVALID', 'EXPIRED', 'CONSUMED'].includes(quote.promo_status));
    const previous=loadCheckoutDraft();
    if(previous){
      const box=$('pay-result');box.hidden=false;box.textContent='还有一条结账记录。先核对原单不会扣款。';
      const b=document.createElement('button');b.className='btn';b.textContent='核对上次订单（不会付款）';
      b.onclick=async()=>{
        const d=loadCheckoutDraft();if(!d)return loadCheckout();
        const order=d.orderNo?{out_trade_no:d.orderNo}:(await api('/api/hope/checkout/intents/'+encodeURIComponent(d.intent))).order;
        if(!order){box.textContent='暂未找到这次结账的订单。要继续，请按本页原结账记录操作；不会自动另建一笔。';return;}
        d.orderNo=order.out_trade_no;saveCheckoutDraft(d);
        const resolved=await api('/api/hope/orders/'+encodeURIComponent(d.orderNo));
        if(['PAID','CLOSED','REFUNDED','ANOMALY_REVIEW'].includes(resolved.pay_status))saveCheckoutDraft(null);
        renderPayment(box,resolved);
      };
      box.append(b);
    }
  }

  // One consent is for exactly one visible quote and one original-order intent.
  function capturePurchase(){
    const selected=quote?.tiers.find(t=>t.seat_count===selectedSeats);
    const date=$('unlock-date').value;
    if(!selected || !date || date<quote.unlock_date_min || date>quote.unlock_date_max)throw Error('请重新选择有效人数和开封日。');
    return Object.freeze({seats:selected.seat_count,amount:selected.amount_fen,date,terms:quote.after_sales_terms_version,
      day:quote.quote_day,entry:quote.entry_source,agreed:$('agree-terms').checked,duplicate:$('confirm-dup').checked,
      sourceQuote:quote,owner:sessionOwner(session),epoch:viewEpoch});
  }
  function checkPurchase(snap){
    if(stopped || viewEpoch!==snap.epoch || sessionOwner(session)!==snap.owner)throw stale();
    if(quote!==snap.sourceQuote || quote.after_sales_terms_version!==snap.terms || quote.entry_source!==snap.entry ||
       selectedSeats!==snap.seats || $('unlock-date').value!==snap.date || !snap.agreed ||
       $('agree-terms').checked!==snap.agreed || $('confirm-dup').checked!==snap.duplicate)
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
    if(o.mock){await api('/api/hope/mock/pay-success/'+encodeURIComponent(o.out_trade_no),'POST',{});return;}
    await invokeWechatPay(async()=>{
      if(!current())return null;
      const fresh=await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no));
      if(!current() || fresh.out_trade_no!==o.out_trade_no || !usablePayOrder(fresh) ||
         !sameOrderChoice(fresh,{seats:o.seat_count,amount:o.amount_fen,date:o.unlock_date,entry:o.entry_source}))return null;
      const {timeStamp,nonceStr,package:pkg,signType,paySign}=fresh.pay_params;
      return {appId:session.appid,timeStamp,nonceStr,package:pkg,signType,paySign};
    });
    current();
  }
  $('btn-pay').onclick = async () => {
    if (checkoutBusy || !quote || stopped) return;
    if (!$('agree-terms').checked) return toast('请先勾选确认售后与封存规则');
    if (quote && quote.duplicate_purchase_warning && !$('confirm-dup').checked) {
      return toast('请先确认并非重复购买');
    }
    const snap=capturePurchase();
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
        const prior = await api('/api/hope/orders/' + encodeURIComponent(draft.orderNo));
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
          if (!sameChoice) {
            box.hidden = false;
            box.textContent = `原订单 ${prior.out_trade_no} 尚未确认完成，请先处理原单或等待关单后再修改人数/日期，切勿重复付款。`;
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
          const existing=await api('/api/hope/orders/'+encodeURIComponent(candidate.out_trade_no));
          checkPurchase(snap);
          const renewed=existing.pay_status==='PAID' && newPurchaseApproval?.order===existing.out_trade_no &&
            newPurchaseApproval.seats===snap.seats && newPurchaseApproval.date===snap.date &&
            newPurchaseApproval.quote===snap.sourceQuote && newPurchaseApproval.owner===snap.owner;
          if(!renewed){
            box.hidden=false;renderPayment(box,existing,true);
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
          confirm_duplicate_purchase: snap.duplicate,
        });
      } catch (postErr) {
        if(postErr.name==='StalePage')throw postErr;
        // Some 4xx errors can happen AFTER an order was created (for example
        // upstream prepay). No error code alone may discard the key.
        saveCheckoutDraft(draft);
        if (postErr.message.includes("报价日期已变更") || postErr.message.includes("保存及退出说明已更新")) {
          $('agree-terms').checked = false;
          await loadCheckout();
          if(quote)$('unlock-date').value = quote.unlock_date_default;
        }
        throw postErr;
      }
      draft.orderNo = ord.out_trade_no;
      draft.uncertain = false;
      saveCheckoutDraft(draft);

      checkPurchase(snap);
      if(!sameOrderChoice(ord,snap))throw Error('原订单与本次确认的人数、金额、日期或来源不一致，不会唤起支付。');
      await payOriginal(ord,()=>checkPurchase(snap));
      const checked = await api('/api/hope/orders/' + encodeURIComponent(ord.out_trade_no));
      box.hidden = false;
      if (['PAID', 'CLOSED', 'REFUNDED', 'ANOMALY_REVIEW'].includes(checked.pay_status)) {
        saveCheckoutDraft(null);
      }
      renderPayment(box,checked);
    } catch (e) {
      if(e.name!=='StalePage'){
        const d=loadCheckoutDraft();box.hidden=false;
        box.textContent=e.message+(d?' 再次操作会先核对原结账记录，不会按新订单重试。':'');
        if(d?.orderNo){const b=document.createElement('button');b.className='btn';b.textContent='只查询原单';b.onclick=async()=>renderPayment(box,await api('/api/hope/orders/'+encodeURIComponent(d.orderNo)));box.append(b);}
      }
    } finally {
      checkoutBusy = false;
      $('checkout-controls').disabled=stopped||parked||!quote;
      $('btn-pay').disabled = stopped||parked||!quote || (quote.entry_source==='DIRECT_SCAN' && ['INVALID','EXPIRED','CONSUMED'].includes(quote.promo_status));
    }
  };

  function renderPayment(box,checked,recovered=false){
    $('page-feedback').hidden=true;box.hidden=false;box.replaceChildren();$('agree-terms').checked=false;
    const notice=document.createElement('div');notice.className='banner';box.append(notice);
    const action=(label,fn)=>{const b=document.createElement('button');b.className='btn';b.textContent=label;b.onclick=fn;box.append(b);};
    if(checked.pay_status==='PAID'){
      notice.textContent=(session.mock?'模拟':'')+'支付成功！填写截止：'+bjTime(checked.write_deadline_at)+' · 开封日：'+checked.unlock_date;
      if(recovered)notice.textContent='找到刚才已付款的原单，无须再次付款。'+notice.textContent;
      if(quote)action('另买一份（新订单）',async()=>{
        const tier=quote?.tiers.find(t=>t.seat_count===selectedSeats),date=$('unlock-date').value;
        if(!tier||!date)return;
        const owner=sessionOwner(session),sourceQuote=quote;
        if(!await decide('确认是另一笔新购','原单 '+checked.out_trade_no+' 已付款。只想继续写或送人请取消。另购为 '+tier.seat_count+' 人，整单 '+fenToYuan(tier.amount_fen)+'，开封日 '+date+'。','我要另买一份'))return;
        if(quote!==sourceQuote||owner!==sessionOwner(session)||selectedSeats!==tier.seat_count||date!==$('unlock-date').value)return;
        newPurchaseApproval={order:checked.out_trade_no,seats:tier.seat_count,date,quote,owner};
        box.textContent='已选择另买一份。请再次勾选规则并点击支付，才会创建新订单。';
        $('agree-terms').checked=false;$('agree-terms').focus();
      });
      const openPaid=async(send)=>{
        const orders=await api('/api/hope/orders/mine');
        const exp=orders.items.find(o=>o.out_trade_no===checked.out_trade_no)?.experience_id;
        if(!exp)return loadHome();
        if(send)return loadSentSeats(exp);
        const mine=await api('/api/hope/wishes/mine');
        const item=mine.items.find(x=>x.experience_id===exp);
        if(item?.my_seat_id && item.my_wish_status==='EDITING')return openStudio(item.my_seat_id,exp);
        return loadHome();
      };
      action('开始写我的愿望',()=>openPaid(false));action('送给朋友',()=>openPaid(true));
    }else if(checked.pay_status==='CLOSED'){
      notice.textContent='原订单已关闭。确认要另购后，请重新勾选。';
    }else if(['REFUNDED','ANOMALY_REVIEW'].includes(checked.pay_status)){
      notice.textContent=checked.pay_status==='REFUNDED'?'原单已退款，无须重付。':'付款记录待核实，请勿重付；可从原订单申请售后。';
      action('查看原订单与售后',loadOrders);
    }else{
      notice.textContent='支付结果正在确认。只查原单不会扣款；若想继续原笔支付，请先核对。';
      action('只查询原单',async()=>{const res=await api('/api/hope/orders/'+encodeURIComponent(checked.out_trade_no));if(['PAID','CLOSED','REFUNDED','ANOMALY_REVIEW'].includes(res.pay_status))saveCheckoutDraft(null);renderPayment(box,res);});
      const description=checked.out_trade_no+' · '+checked.seat_count+' 人 · '+fenToYuan(checked.amount_fen)+' · 开封日 '+checked.unlock_date;
      const details=document.createElement('p');details.textContent='待核原单：'+description;box.append(details);
      if(usablePayOrder(checked))action('继续这笔原单支付',async()=>{
        if(!await decide('只继续这笔原单',description+'。不会按当前页面的其他人数或日期新建订单。','继续原单'))return;
        const path='/api/hope/orders/'+encodeURIComponent(checked.out_trade_no);
        const prior=await api(path);
        if(prior.out_trade_no!==checked.out_trade_no || !sameOrderChoice(prior,{seats:checked.seat_count,amount:checked.amount_fen,date:checked.unlock_date,entry:checked.entry_source})){
          throw Error('原订单信息有变化，请重新核对，不会发起支付。');
        }
        await payOriginal(prior);
        const result=await api(path);
        if(['PAID','CLOSED','REFUNDED','ANOMALY_REVIEW'].includes(result.pay_status))saveCheckoutDraft(null);
        renderPayment(box,result);
      });

    }
  }

  // ---- 2. My Wishes ("我的愿望" — Fix I05: independent notes, live responses & SMS cancel!) ----
  async function loadHome() {
    showView('home');
    const data = await api('/api/hope/wishes/mine');
    const list = $('my-wishes-list');
    if (!data.items.length) {
      list.innerHTML = '<p class="muted">还没有愿望记录，点底部「许愿选购」开启你的跨年愿望。</p>';
      return;
    }
    list.replaceChildren(...data.items.map(item => {
      const card = document.createElement('div');
      card.className = 'subcard';
      card.innerHTML = `
        <div class="row between">
          <strong class="velvet-wish-date">开封日 ${esc(item.unlock_date)}</strong>
          <span class="small velvet-status">${item.is_unlocked ? '已到期 · 免费开封' : `还剩 ${esc(item.remaining_days)} 天`}</span>
        </div>
        <div class="small muted velvet-wish-meta">我的愿望：${esc(({EDITING:'可继续写',EXPIRED:'未完成，已到截止',SEALED:'已封存',NONE:'仅收礼或便笺'})[item.my_wish_status]||item.my_wish_status)} · 收到便笺 ${esc(item.received_notes_count)} · 礼物 ${esc(item.received_gifts_count)} · 朋友祝福 ${esc(item.blessing_count)} · 短信提醒 ${esc(({ACTIVE:'已订阅',SENDING:'发送中',UNKNOWN_PENDING_QUERY:'发送结果待核对',CANCELLED:'已取消',NOT_SUBSCRIBED:'未订阅',SENT:'已发送',FAILED:'发送失败'})[item.sms_reminder_status]||item.sms_reminder_status)}</div>
      `;
      const actions = document.createElement('div');
      actions.className = 'row';
      const addCard = (label, type, url) => {
        const b=document.createElement('button'); b.className='btn small'; b.textContent=label;
        b.onclick=()=>showShareCard(type,url,new URL('/h5',location.origin).href);
        actions.append(b);
      };
      if (item.can_save_return_card) {
        addCard('保存我的回访凭证','回访凭证 · '+item.unlock_date,
                '/api/hope/experiences/'+item.experience_id+'/return-card.png');
        addCard('分享开封提醒卡','开封提醒 · '+item.unlock_date,'/api/hope/experiences/'+item.experience_id+'/return-card.png?reminder=true');
      }
      if (item.my_seat_id && item.my_wish_status === 'EDITING') {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '继续写愿望';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        actions.append(b);
      }
      if (item.sealed_wish_id && !item.is_unlocked) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '查看纪念票 / 祝福卡';
        b.onclick = () => openStudio(item.my_seat_id, item.experience_id);
        actions.append(b);
      }
      if (item.is_buyer) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '我送出的愿望';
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
            opt.textContent = c.display_name;
            compSelect.append(opt);
          });
          actions.append(compSelect);
        }

        const bNote = document.createElement('button');
        bNote.className = 'btn small'; bNote.textContent = '给同伴寄密封便笺';
        bNote.onclick = async () => {
          const chosenId = compSelect ? Number(compSelect.value) : item.companions_for_notes[0].user_id;
          const comp = item.companions_for_notes.find(c => c.user_id === chosenId) || item.companions_for_notes[0];
          const values=await mobile.form('给 '+comp.display_name+' 寄密封便笺',[
            field('你的署名',{value:'我',max:40}),field('便笺正文',{required:true,long:true,max:1000})],
            '确认寄出','只有这位同伴能在共同开封日读到，寄出后不能修改。');
          if(!values)return;const [sender,body]=values;
          try {
            await api(`/api/hope/experiences/${item.experience_id}/notes`, 'POST', {
              recipient_user_id: comp.user_id, sender_display_name: sender, body,
            });
            toast(`写给 ${comp.display_name} 的密封便笺已确认寄出！`);
          } catch (e) { toast(e.message); }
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
              row.innerHTML = `<strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」`;
              const btn = document.createElement('button');
              btn.className = 'btn small'; btn.textContent = `回应 ${s.author_display_name}`;
              btn.onclick = async () => {
                const [reply]=await mobile.form('回应 '+s.author_display_name,[field('回应（仅双方可见）',{long:true,required:true,max:500})],'确认回应')||[];
                if (!reply) return;
                try {
                  await api(`/api/hope/shared/${s.shared_sentence_id}/respond`, 'POST', { body: reply });
                  toast('回应已记录！');
                } catch (e) { toast(e.message); }
              };
              row.append(btn);
              return row;
            }));
          } catch (e) { toast(e.message); }
        };
        actions.append(bLive);
      }
      if (item.is_unlocked) {
        const b = document.createElement('button');
        b.className = 'btn primary small'; b.textContent = '免费开封';
        b.onclick = () => loadUnlock(item.experience_id, item.sealed_wish_id);
        actions.append(b);
      }
      // Fix I03 & I05: Keep "取消短信提醒" available for ALL 3 active statuses (ACTIVE / SENDING / UNKNOWN_PENDING_QUERY) regardless of unlock date!
      const cancellableSmsStatuses = ['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'];
      if (cancellableSmsStatuses.includes(item.sms_reminder_status)) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '取消短信提醒';
        b.onclick = () => toggleSmsReminder(item.experience_id, item.sms_reminder_status);
        actions.append(b);
      } else if (!item.is_unlocked && item.has_unlockable_content) {
        const b = document.createElement('button');
        b.className = 'btn small'; b.textContent = '订阅开封短信';
        b.onclick = () => toggleSmsReminder(item.experience_id, item.sms_reminder_status);
        actions.append(b);
      }
      card.append(actions);
      if (liveBox) card.append(liveBox);
      return card;
    }));
  }

  async function toggleSmsReminder(expId, currentStatus) {
    try {
      if (['ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY'].includes(currentStatus)) {
        await api(`/api/hope/experiences/${expId}/sms-reminder`, 'DELETE');
        toast('已取消开封短信并清理手机号');
        return loadHome();
      }
      const [phone]=await mobile.form('订阅本单开封提醒',[field('本人 11 位手机号',{type:'tel',mode:'tel',autocomplete:'tel-national',pattern:'1[0-9]{10}',max:11,required:true})],'获取验证码','只用于本单的一次提醒，不订阅也能免费开封。')||[];
      if (!phone) return;
      await api('/api/hope/sms/verify-code', 'POST', { phone, experience_id: expId });
      const [code]=await mobile.form('验证本人手机号',[field('6 位验证码',{mode:'numeric',autocomplete:'one-time-code',pattern:'[0-9]{6}',max:6,required:true})],'确认订阅',session.mock?'模拟环境，不发送真实短信。':'请使用 5 分钟内收到的验证码。')||[];
      if (!code) return;
      await api(`/api/hope/experiences/${expId}/sms-reminder`, 'POST', { phone, code });
      toast('已订阅开封日短信提醒');
      loadHome();
    } catch (e) { toast(e.message); }
  }

  $('btn-share-acquire').onclick = () => {
    const url = new URL('/h5/share', location.origin).href;
    $('share-acquire-out').textContent = '复制无佣金分享链接：' + url;
  };
  $('btn-renew-wish').onclick = () => { location.href = '/h5/renew'; };
  $('btn-delete-mine').onclick = async () => {
    if (!await decide('删除我的私密愿望','将删除你的愿望正文、草稿与问答记录，不能恢复。不影响他人已收到的独立内容与依法留存的交易记录。','确认删除')) return;
    try {
      clearPrivateStudioDom();
      const res = await api('/api/hope/privacy/delete-mine', 'POST', { impact_acknowledged: true });
      toast('已完成删除，受理编号：' + res.request_no);
      loadHome();
    } catch (e) { toast(e.message); }
  };

  // ---- 3. Wish Studio (Fixes C10: complete private DOM clear, disable tabs on seal, epoch guard!) ----
  function lockStudioAsSealed(res, celebrate=false) {
    studioSealed = true;
    clearPrivateStudioDom();
    $('tab-ai').disabled = true;
    $('tab-hand').disabled = true;
    $('studio-ai-panel').hidden = true;
    $('studio-draft-panel').hidden = true;
    $('studio-sealed-panel').hidden = false;
    $('sealed-ticket-meta').textContent = `编号：${res.ticket_no} · 开封日：${res.unlock_date} · 封存时剩余 ${res.remaining_days_at_seal} 天`;
    $('sealed-ticket-img').src = res.ticket_png_url || `/api/hope/tickets/${res.sealed_wish_id}/png`;
    $('blessing-qr-img').src = res.blessing_qr_url || `/api/hope/cards/qr.png?kind=blessing&token=${encodeURIComponent(res.blessing_card_token)}`;
    $('blessing-link').textContent = res.blessing_share_url || new URL(`/h5/b/${res.blessing_card_token}`, location.origin).href;
    if(celebrate && !res.idempotent)velvet?.seal();
  }

  let seenVersion, seenText, seenTargets, seenDate;
  let aiIntent=null,toneIntent=null;
  let guideStep=0,guideBusy=false,guideAvailable=true,starterIndex=0;
  const starters=[
    '明年这个时候，你最希望有什么不一样？',
    '今年有哪一刻，你希望明年还能再过一次？',
    '如果明年能少一件烦心事，你想先放下哪件？',
  ];
  function guideStatus(message='') {
    $('ai-status').textContent=message;
    $('ai-status').hidden=!message;
  }
  function guideControls(busy=false) {
    guideBusy=busy;
    $('btn-ai-send').disabled=busy || !guideAvailable;
    $('btn-ai-finish').disabled=busy || !guideAvailable;
    $('btn-ai-restart').disabled=busy;
    $('btn-ai-send').hidden=!guideAvailable;
    $('btn-ai-finish').hidden=!guideAvailable;
    $('btn-ai-own').disabled=busy;
    $('btn-ai-restart').hidden=!guideStep && !seenText;
    if (!guideAvailable) {
      guideStatus('这份愿望的 AI 用量已用完。挑一句原话，或写下现在的想法，点「就用这句」继续。');
      $('ai-phrases').open=true;
    }
  }
  function guideQuestion(question,options=[]) {
    $('ai-opening').hidden=true;
    const m=document.createElement('div');
    m.className='msg ai';m.textContent=question;
    $('ai-log').replaceChildren(m);
    $('ai-options').replaceChildren(...options.map(opt=>{
      const b=document.createElement('button'); b.textContent=opt; b.className='btn small';
      b.onclick=()=>{if(studioReady && !guideBusy && !studioSealed)$('ai-input').value=opt;};
      return b;
    }));
    $('ai-input').placeholder=options.length?'选一个，或用自己的话说':'用自己的话说就好';
  }
  function rememberPhrase(text) {
    if (!text || text.length>500) return;
    const list=$('ai-phrase-list');
    if (Array.from(list.children).some(b=>b.textContent===text))return;
    const b=document.createElement('button');b.className='btn small';b.textContent=text;
    b.onclick=()=>useOwnWords(text);
    list.append(b);$('ai-phrases').hidden=false;
  }
  function presentDraft(analysis) {
    $('studio-ai-panel').hidden=true;
    $('ai-options').replaceChildren();
    $('ai-log').replaceChildren();
    $('ai-opening').hidden=true;
    $('draft-heading').textContent='这句话，像你想说的吗？';
    $('ai-analysis-box').textContent=analysis ? 'AI 试写 · '+analysis : '';
    $('ai-analysis-box').hidden=!analysis;
    $('btn-ai-revise').hidden=false;
    $('ai-input').placeholder='哪里不对？也可以只告诉我想改哪几个字';
  }

  async function openStudio(seatId, expId) {
    clearPrivateStudioDom();
    activeSeatId = seatId;
    activeExpId = expId;
    studioSealed = false;
    const myEpoch = studioEpoch;
    showView('studio',seatId,expId);
    const d = await api(`/api/hope/seats/${seatId}/draft`);
    if (myEpoch !== studioEpoch) return;
    if (d.status === 'SEALED') {
      lockStudioAsSealed(d);
      return;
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
    aiIntent=null;toneIntent=null;
    $('studio-meta').textContent = `开封日：${d.unlock_date} · 填写截止：${bjTime(d.write_deadline_at)}`;
    seenVersion = d.draft_version; seenText = d.current_wish || ''; seenDate = d.unlock_date; seenTargets = d.shared_targets || [];
    $('draft-text').value = seenText;
    $('draft-text').disabled = false;
    $('ai-input').disabled = false;
    guideStep=d.guide_step || 0;
    guideAvailable=d.guide_available!==false;
    (d.my_phrases || []).forEach(rememberPhrase);
    if(d.tone_switch_used){$('btn-tone-gentle').disabled=true;$('btn-tone-firm').disabled=true;}
    if (d.pending_question) {
      guideQuestion(d.pending_question.question,d.pending_question.options);
    } else if (d.ai_candidate && d.current_wish) {
      presentDraft(d.ai_candidate===seenText ? d.ai_analysis : '');
    } else if (d.mode==='HANDWRITTEN' && d.current_wish) {
      $('tab-hand').onclick();
    }
    guideControls();

    const sc = $('share-companions');
    if (d.eligible_companions && d.eligible_companions.length) {
      sc.replaceChildren(...d.eligible_companions.map(c => {
        const b = document.createElement('button');
        b.className = 'btn small';
        b.textContent = '给 ' + c.display_name + ' 看这一句';
        b.onclick = async () => {
          if (!studioReady || studioSealed || seatId !== activeSeatId || myEpoch !== studioEpoch) return;
          const mySeat = seatId;
          const clickEpoch = studioEpoch;
          const wishText = $('draft-text').value;
          if(!wishText.trim())return toast('请先写下一句愿望');
          if(!await decide('给 '+c.display_name+' 看这一句',wishText+(seenTargets.length && wishText.trim()!==seenText?'\n改稿会使原分享及回应失效。':'')+'\n其他问答与分析不会分享。','确认分享'))return;
          if(clickEpoch!==studioEpoch)return;
          try {
            const saved = await api(`/api/hope/seats/${mySeat}/draft`, 'PUT', { wish_text: wishText, expected_draft_version: seenVersion });
            if (clickEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
            seenVersion = saved.draft_version; seenText = wishText.trim(); if (saved.shares_invalidated) seenTargets = [];
            await api(`/api/hope/seats/${mySeat}/share`, 'POST', {
              target_user_id: c.user_id,
              expected_draft_version: saved.draft_version,
            });
            if (clickEpoch !== studioEpoch) return;
            if (!seenTargets.some(t => t.target_user_id === c.user_id)) seenTargets.push({target_user_id:c.user_id,target_name:c.display_name});
            toast('已分享给 ' + c.display_name);
          } catch (e) { toast(e.message); }
        };
        return b;
      }));
    } else {
      sc.textContent = '暂无已领取的自填同伴可分享。';
    }

    const live = await api(`/api/hope/experiences/${expId}/shared-live`);
    if (myEpoch !== studioEpoch || studioSealed) return;
    $('incoming-shared-box').hidden = !live.items.length;
    $('incoming-shared-list').replaceChildren(...live.items.map(s => {
      const box = document.createElement('div');
      box.className = 'notice-box';
      box.innerHTML = `<strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」`;
      const btn = document.createElement('button');
      btn.className = 'btn small'; btn.textContent = '当场回应一句';
      btn.onclick = async () => {
        const [body]=await mobile.form('回应 '+s.author_display_name,[field('回应（仅双方可见）',{long:true,required:true,max:500})],'确认回应')||[];
        if (!body) return;
        try {
          await api(`/api/hope/shared/${s.shared_sentence_id}/respond`, 'POST', { body });
          toast('回应已记录');
        } catch (e) { toast(e.message); }
      };
      box.append(btn);
      return box;
    }));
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

  $('btn-ai-starter').onclick=()=>{
    starterIndex=(starterIndex+1)%starters.length;
    $('ai-starter').textContent=starters[starterIndex];
  };
  $('btn-ai-revise').onclick=()=>{
    if(!studioReady || studioSealed)return;
    $('tab-ai').onclick();
    $('btn-ai-revise').hidden=true;
    guideQuestion('这句里，哪里还差一点？');
    $('ai-input').placeholder='可以改意思，也可以只改说法';
    $('ai-input').focus();
  };
  async function useOwnWords(text) {
    if(!studioReady || studioSealed || guideBusy)return;
    if(!text.trim())return toast('先写一句，或从说过的话里挑一句');
    const epoch=studioEpoch;
    const local=$('draft-text').value.trim();
    if(local && local!==seenText && local!==text && !await decide('替换正文', '将替换尚未保存的文字。', '使用这句'))return;
    if(epoch!==studioEpoch || studioSealed)return;
    $('draft-text').value=text;
    $('ai-input').value='';
    $('ai-phrases').open=false;
    $('tab-hand').onclick();
    $('ai-analysis-box').hidden=true;
    $('draft-heading').textContent='用我自己的话';
    $('draft-text').focus();
    toast('已放入正文。可以继续改，离开前记得保存。');
  }
  $('btn-ai-own').onclick=()=>useOwnWords($('ai-input').value.trim());
  $('btn-ai-restart').onclick=async()=>{
    if(!studioReady || studioSealed || guideBusy)return;
    const epoch=studioEpoch, seat=activeSeatId, version=seenVersion, step=guideStep;
    if(!await decide('换件事，重新想','将清空这份未封存的对话和草稿，旧分享与回应也会失效，无法恢复。填写截止时间和 AI 用量不变。','清空并重新开始'))return;
    if(epoch!==studioEpoch || studioSealed)return;
    guideControls(true);
    try {
      await api(`/api/hope/seats/${seat}/ai/restart`, 'POST', {
        expected_draft_version:version, expected_step:step, confirmed_explicitly:true,
      });
      if(epoch===studioEpoch && !studioSealed)await openStudio(seat,activeExpId);
    } catch(e) {
      if(epoch===studioEpoch && !studioSealed){guideControls();toast(e.message);}
    }
  };

  async function sendAi(finishNow) {
    if (!studioReady || studioSealed || guideBusy || !guideAvailable) return;
    const text = $('ai-input').value.trim();
    if (!text && (!finishNow || !guideStep)) return toast('请先写一句想法');
    const myEpoch = studioEpoch;
    const mySeat = activeSeatId;
    const wishAtRequest = $('draft-text').value;
    const unsaved=wishAtRequest.trim()!==seenText;
    const fingerprint=JSON.stringify([mySeat,seenVersion,guideStep,text,finishNow]);
    if(aiIntent && aiIntent.key!==fingerprint)return toast('上一轮结果尚不明确，请回到我的愿望重新打开草稿后再修改。');
    if(seenTargets.length && !aiIntent && !await decide('继续 AI 引导','若它生成新稿，原分享与回应将失效。','继续'))return;
    if (myEpoch!==studioEpoch || studioSealed || guideBusy)return;
    aiIntent=aiIntent||{key:fingerprint,id:randId('ai_')};
    guideControls(true);
    guideStatus(finishNow?'正在试写这一句…':'正在读你写的话…');
    try {
      const res = await api(`/api/hope/seats/${mySeat}/ai/turn`, 'POST', {
        request_id:aiIntent.id, expected_draft_version:seenVersion, expected_step:guideStep,
        user_input:text, finish_now:finishNow,
      });
      if (myEpoch!==studioEpoch || mySeat!==activeSeatId || studioSealed)return;
      aiIntent=null;
      if (res.draft_version<seenVersion || res.guide_step<guideStep)return;
      guideStep=res.guide_step ?? guideStep;
      guideAvailable=res.guide_available!==false;
      const localEdit=unsaved || $('draft-text').value!==wishAtRequest;
      if (res.draft_version!==seenVersion)seenTargets=[];
      seenVersion=res.draft_version;
      seenText=res.type==='draft' ? res.candidate_wish : (res.current_wish ?? seenText);
      if(!localEdit)$('draft-text').value=seenText;
      rememberPhrase(text);
      guideStatus();
      if (res.type==='fallback_handwritten') {
        if(res.error_code==='MODEL_UNHELPFUL_ASK')guideQuestion('回头看一看，你最想留住哪句话？');
        guideStatus(res.message);
        $('ai-options').replaceChildren();
        $('ai-phrases').open=true;
        return;
      }
      const newInput=$('ai-input').value.trim()!==text;
      if (!newInput)$('ai-input').value='';
      $('ai-phrases').open=false;
      if (res.type==='ask') {
        guideQuestion(res.question,res.options);
      } else if (res.type==='draft') {
        if(localEdit || newInput){
          guideQuestion('AI 试写 · '+res.candidate_wish);
          guideStatus('你的新输入已保留。可以继续改，或保存当前正文。');
          return;
        }
        presentDraft(res.analysis);
        $('studio-draft-panel').scrollIntoView?.({block:'nearest'});
      }
    } catch(e) {
      if(myEpoch===studioEpoch && mySeat===activeSeatId && !studioSealed){
        if(e.status && e.status<500)aiIntent=null;
        guideStatus(e.message);
      }
    } finally {
      if(myEpoch===studioEpoch && mySeat===activeSeatId && !studioSealed)guideControls();
    }
  }
  $('btn-ai-send').onclick = () => sendAi(false);
  $('btn-ai-finish').onclick = () => sendAi(true);

  $('btn-save-draft').onclick = async () => {
    if (!studioReady || studioSealed) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    try {
      const text = $('draft-text').value.trim();
      if(seenTargets.length && text!==seenText && !await decide('保存修改并撤销旧分享','旧分享与回应将失效。此前对方已经看过的内容无法收回。','保存修改'))return;
      const r = await api(`/api/hope/seats/${mySeat}/draft`, 'PUT', { wish_text: text, expected_draft_version: seenVersion });
      if (mySeat !== activeSeatId || myEpoch !== studioEpoch || studioSealed) return;
      seenVersion = r.draft_version; seenText = text; if (r.shares_invalidated) seenTargets = [];
      $('btn-ai-restart').hidden=!guideStep && !seenText;
      toast(r.shares_invalidated ? '草稿已更新（原分享与回应已失效，新稿默认私密）' : '草稿已保存');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  };

  async function switchTone(tone) {
    if (!studioReady || studioSealed) return;
    const myEpoch = studioEpoch;
    const mySeat = activeSeatId;
    const wishAtRequest = $('draft-text').value;
    try {
      if(wishAtRequest.trim()!==seenText)return toast('请先保存你刚修改的原句，再换语气。');
      if(!seenText)return toast('请先写下并保存一句愿望。');
      if(seenTargets.length && !toneIntent && !await decide('更换语气','若生成新稿，原分享与回应将失效。','确认'))return;
      const k=JSON.stringify([mySeat,seenVersion,tone]);
      if(toneIntent && toneIntent.key!==k)return toast('上一次换语气结果尚未确认，请重新打开草稿后核对。');
      toneIntent=toneIntent||{key:k,id:randId('tn_')};
      const r = await api(`/api/hope/seats/${mySeat}/ai/tone`, 'POST', { request_id: toneIntent.id, expected_draft_version: seenVersion, target_tone: tone });
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      guideStep=r.guide_step ?? guideStep;
      toneIntent=null;$('btn-tone-gentle').disabled=true;$('btn-tone-firm').disabled=true;
      if ($('draft-text').value !== wishAtRequest) {
        return toast('换语气结果已保存；你的本地修改仍保留。请先复制修改，再重新打开草稿核对。');
      }
      if (r.draft_version !== seenVersion) seenTargets = [];
      seenVersion = r.draft_version; seenText = r.candidate_wish;
      $('draft-text').value = r.candidate_wish;
      toast('已完成换语气（每席限一次）');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  }
  $('btn-tone-gentle').onclick = () => switchTone('gentle');
  $('btn-tone-firm').onclick = () => switchTone('firm');

  $('btn-confirm-seal').onclick = async () => {
    if (!studioReady || studioSealed) return;
    const mySeat = activeSeatId;
    const myEpoch = studioEpoch;
    const wishText = $('draft-text').value;
    if (!mySeat || !wishText.trim())return toast('请先写下要封存的愿望');
    const targets = wishText.trim() === seenText ? seenTargets : [];
    if (!await decide('确认并封存',`确认封存：${wishText}\n开封日：${seenDate}\n可看这一句：${targets.map(t=>t.target_name).join('、') || '仅本人'}\n封存后不可修改。`,'确认并封存')) return;
    try {
      const res = await api(`/api/hope/seats/${mySeat}/seal`, 'POST', {
        confirmed_explicitly: true, final_wish_override: wishText,
        expected_draft_version: seenVersion, expected_target_ids: targets.map(t=>t.target_user_id),
      });
      if (myEpoch !== studioEpoch || mySeat !== activeSeatId || studioSealed) return;
      $('page-feedback').hidden=true;
      $('page-error').textContent='';
      lockStudioAsSealed(res,true);
      toast('愿望已封存！');
    } catch (e) { if (myEpoch === studioEpoch && mySeat === activeSeatId && !studioSealed) toast(e.message); }
  };

  // ---- 4. Sent Seats (Fix I05: show saveable inline QR card!) ----
  function clearShareCard() {
    velvet?.invitationCard(false);
    const card=$('share-card-modal');
    if (card) {mobile.closeDialog(card);card.hidden=true;}
    $('share-card-qr')?.removeAttribute?.('src');
    const link=$('share-card-url'), meta=$('share-card-meta');
    if(link) link.textContent='';
    if(meta) meta.textContent='';
  }
  function showShareCard(title, qrUrl, shareUrl, info = "") {
    $('btn-copy-card').textContent='复制链接';
    $('share-card-title').textContent = title;
    const meta=$('share-card-meta'); if (meta) meta.textContent=info;
    $('share-card-qr').src = qrUrl;
    $('share-card-url').textContent = shareUrl;
    $('share-card-modal').hidden = false;
    mobile.openDialog($('share-card-modal'));
  }
  $('btn-close-card').onclick = clearShareCard;
  $('share-card-modal').oncancel=e=>{e.preventDefault();clearShareCard();};
  $('btn-copy-card').onclick=async()=>{
    const url=$('share-card-url').textContent;
    try {await navigator.clipboard.writeText(url);$('btn-copy-card').textContent='已复制链接';}
    catch(_){const r=document.createRange();r.selectNodeContents($('share-card-url'));const sel=window.getSelection();sel.removeAllRanges();sel.addRange(r);$('btn-copy-card').textContent='请长按已选中的链接复制';}
  };

  async function loadSentSeats(expId) {
    activeExpId = expId;
    showView('sent',expId);
    const data = await api(`/api/hope/experiences/${expId}/sent`);
    $('sent-meta').textContent = `共同开封日：${data.unlock_date} · 填写截止：${bjTime(data.write_deadline_at)}`;
    const list = $('sent-seats-list');
    list.replaceChildren(...data.seats.map(s => {
      const card = document.createElement('div');
      card.className = 'subcard';
      card.innerHTML = `<strong>${esc(s.display_label)}</strong> · ${esc(s.usage_status)} ${s.write_window_ended ? '（填写期已结束）' : ''}`
        + (s.buyer_private_memo ? `<div class="small muted">我的备注：${esc(s.buyer_private_memo)}</div>` : '');
      const row = document.createElement('div'); row.className = 'row';
      if (!s.is_used && !s.write_window_ended) {
        const bInv = document.createElement('button');
        bInv.className = 'btn primary small'; bInv.textContent = s.active_invite_token ? '重新生成邀请卡' : '请你写（发邀请+夹便笺）';
        bInv.onclick = async () => {
          const values=await mobile.form('请你写 · 私人邀请',[
            field('你的署名',{value:'我',max:40}),field('对方称呼（可选）',{value:s.display_label,max:40}),
            field('密封便笺（可选）',{long:true,max:1000}),field('仅我可见的备注（可选）',{value:s.buyer_private_memo,max:120})],
            '生成邀请卡','请只发给指定朋友。第一位符合条件并确认领取的人会成为收件人。'+(s.active_invite_token?'重新生成会作废原邀请及旧便笺。':''));
          if(!values)return;const [sender,label,note,memo]=values;
          try {
            const r = await api(`/api/hope/seats/${s.seat_id}/invite`, 'POST', {
              sender_display_name: sender, recipient_label: label, attached_note_body: note, buyer_private_memo:memo,
            });
            if ($('view-sent').hidden || activeExpId!==expId) return;
            if(!await loadSentSeats(expId))return;
            if ($('view-sent').hidden || activeExpId!==expId) return;
            showShareCard('自填邀请卡（请私发给朋友）', r.qr_png_url, r.share_url,
              '发件人：'+sender+' · 填写截止：'+new Date(r.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+r.unlock_date);
            velvet?.invitationCard(true);
          } catch (e) { toast(e.message); }
        };
        row.append(bInv);

        if (s.active_invite_token) {
          const bShow = document.createElement('button');
          bShow.className = 'btn small'; bShow.textContent = '查看邀请二维码';
          bShow.onclick = async () => {
            try {
              const info=await api('/api/hope/invites/'+encodeURIComponent(s.active_invite_token));
              if ($('view-sent').hidden || activeExpId!==expId || info.status!=='SELF_SENDER') return;
              showShareCard('自填邀请卡（请私发给朋友）',
                `/api/hope/cards/qr.png?kind=invite&token=${encodeURIComponent(s.active_invite_token)}`,
                new URL(`/h5/c/${s.active_invite_token}`,location.origin).href,
                '发件人：'+info.sender_display_name+' · 填写截止：'+new Date(info.write_deadline_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间） · 开封日：'+info.unlock_date);
            } catch(e) { toast(e.message); }
          };
          row.append(bShow);

          const bRev = document.createElement('button');
          bRev.className = 'btn small'; bRev.textContent = '撤回邀请';
          bRev.onclick = async () => {
            if(!await decide('撤回邀请','这张旧卡及其中的密封便笺会立即作废。','撤回'))return;
            await api(`/api/hope/seats/${s.seat_id}/invite/revoke`, 'POST', {});
            toast('已撤回邀请并作废旧卡及旧便笺');
            return loadSentSeats(expId);
          };
          row.append(bRev);
        }

        const bGift = document.createElement('button');
        bGift.className = 'btn small'; bGift.textContent = '我替你许愿（代写封存）';
        bGift.onclick = async () => {
          const values=await mobile.form('我替你许 · 封存礼物',[
            field('你的署名',{value:'我',max:40}),field('收礼人称呼（可选）',{max:40}),
            field('我希望你……',{long:true,required:true,max:1000}),field('仅我可见的备注（可选）',{max:120,value:s.buyer_private_memo})],
            '确认封存礼物','将占用这一份名额。正文封好后不可改，须与收件人核对短码绑定。'+(s.active_invite_token?'此前邀请及夹带便笺将作废。':''));
          if(!values)return;const [sender,label,body,memo]=values;
          try {
            const r = await api(`/api/hope/seats/${s.seat_id}/gift`, 'POST', {
              author_display_name: sender, recipient_label: label, body, buyer_private_memo:memo,
            });
            if(!await loadSentSeats(expId))return;
            showShareCard('代写礼物卡（可立即送或到期再送）', r.qr_png_url, r.share_url);
          } catch (e) { toast(e.message); }
        };
        row.append(bGift);
      }

      if (s.gift && !s.gift.is_bound) {
        if (s.gift.active_card_token) {
          const bGShow = document.createElement('button');
          bGShow.className = 'btn small'; bGShow.textContent = '查看礼物二维码';
          bGShow.onclick = () => showShareCard(
            '代写礼物卡（核对短码后绑定收件人）',
            `/api/hope/cards/qr.png?kind=gift&token=${encodeURIComponent(s.gift.active_card_token)}`,
            new URL(`/h5/g/${s.gift.active_card_token}`, location.origin).href
          );
          row.append(bGShow);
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
          row.append(bC);
        });
      }
      card.append(row);
      return card;
    }));
    return true;
  }

  // ---- 5. Invite / Gift / Blessing / Unlock / Orders / Vendor ----
  async function loadInviteView(token) {
    showView('invite',token);
    $('invite-unbox').hidden=false;$('invite-detail').hidden=true;
    $('btn-unbox-sound').onclick = playGentleChime;
    $('btn-unbox-skip').onclick = async () => {
      mobile.wait('正在核对邀请…');
      const box = $('invite-detail');
      box.hidden = false;
      const info = await api('/api/hope/invites/' + encodeURIComponent(token));
      mobile.wait('');velvet?.previewReset();$('invite-unbox').hidden=true;
      box.innerHTML = `<p><strong>${esc(info.sender_display_name || '朋友')}</strong>：${esc(info.already_paid_notice || '')}</p>
        <p class="small muted">开封日：${esc(info.unlock_date || '-')} · 填写截止：${esc(bjTime(info.write_deadline_at))}</p>`;
      if(info.has_attached_note){const n=document.createElement('p');n.textContent='邀请里夹了一张密封便笺，绑定后到开封日可读。';box.append(n);}
      if (info.status === 'CLAIMABLE') {
        const btn = document.createElement('button');
        btn.className = 'btn primary full'; btn.textContent = '确认领取这份愿望名额（免费）';
        btn.onclick = async () => {
          const values=await mobile.form('领取这份已付名额',[field('你的署名（可选）',{value:info.recipient_label,max:40})],'确认领取','不会收款。领取后该席位不能换人。');if(!values)return;const [name]=values;
          const res = await api('/api/hope/invites/' + encodeURIComponent(token) + '/claim', 'POST', { claimer_display_name: name });
          toast('领取成功！现在去写愿望吧');
          openStudio(res.seat_id, res.experience_id);
        };
        box.append(btn);
      } else if (info.status === 'ALREADY_MINE') {
        const btn = document.createElement('button');
        btn.className = 'btn primary full'; btn.textContent = '进入我的愿望';
        btn.onclick = () => openStudio(info.seat_id, info.experience_id);
        box.append(btn);
      } else {
        const p = document.createElement('p'); p.className = 'warn-text'; p.textContent = info.reason || '邀请已失效';
        box.append(p);
      }
    };
  }

  async function loadGiftView(token) {
    showView('gift',token);
    const info = await api('/api/hope/gifts/card/' + encodeURIComponent(token));
    const box = $('gift-detail');
    box.innerHTML = `<p>来自：${esc(info.author_display_name || '朋友')} · 开封日：${esc(info.unlock_date || '-')}</p>`;
    if (info.status === 'APPLICABLE') {
      const btn = document.createElement('button');
      btn.className = 'btn primary full'; btn.textContent = '申请收下这份礼物（生成核对短码）';
      btn.onclick = async () => {
        const values=await mobile.form('申请收礼',[field('你的称呼（方便赠送人识别）',{max:40})],'生成核对码','申请不会显示正文，须由赠送人核对后绑定。');if(!values)return;const [name]=values;
        const res = await api(`/api/hope/gifts/card/${encodeURIComponent(token)}/apply`, 'POST', { applicant_display_name: name });
        const b = document.createElement('div'); b.className = 'banner';
        b.innerHTML = `你的 6 位核对短码：<strong>${esc(res.verify_code)}</strong><br>${esc(res.notice)}`;
        btn.disabled=true;box.append(b);
      };
      box.append(btn);
    } else {
      const p = document.createElement('p'); p.className = 'muted';
      p.textContent = info.reason || '已绑定，请前往「我的愿望」查看';
      box.append(p);
    }
  }

  async function loadBlessingView(token) {
    showView('blessing',token);
    const info = await api('/api/hope/blessings/' + encodeURIComponent(token));
    const box = $('blessing-detail');
    if (info.status !== 'OPEN') {
      box.innerHTML = `<p class="muted">${esc(info.reason || '祝福收集已截止')}</p>`;
      return;
    }
    box.innerHTML = `<p>收件人：<strong>${esc(info.recipient_display_name)}</strong> · 开封日：${esc(info.unlock_date)}</p>
      <input id="bls-name" aria-label="祝福署名" maxlength="40" placeholder="你的署名" />
      <textarea id="bls-body" maxlength="500" aria-label="祝福正文" rows="3" placeholder="写一句祝福，开封日零点对方会拆开"></textarea>
      <label class="check"><input type="checkbox" id="bls-ok" /><span>我确认收件人无误</span></label>
      <button id="bls-submit" class="btn primary full">封存这份祝福（免费）</button>`;
    $('bls-submit').onclick = async () => {
      try {
        if(!$('bls-ok').checked || !$('bls-body').value.trim())return toast('请写下祝福并确认收件人');
        await api('/api/hope/blessings/' + encodeURIComponent(token), 'POST', {
          author_display_name: $('bls-name').value,
          body: $('bls-body').value,
          confirmed_recipient: $('bls-ok').checked,
        });
        box.innerHTML = '<div class="banner">你的祝福已封存！</div>';
      } catch (e) { toast(e.message); }
    };
  }

  async function loadUnlock(expId, sealedWishId, opened=null) {
    showView('unlock',expId,sealedWishId);
    const out = $('unlock-content');
    out.replaceChildren();
    if (sealedWishId) {
      const w = opened || await api(`/api/hope/wishes/${sealedWishId}/open`, 'POST', {});
      if (w.stage === 'REVISIT_QUESTION') {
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
          const values=await mobile.form('记录结局：'+lb,[field('我的感想（可选）',{long:true,max:500})],'保存记录','仅本人可见，不沿用去年的分享对象。');if(!values)return;const [refl]=values;
          await api(`/api/hope/wishes/${sealedWishId}/outcome`, 'POST', { outcome_status: st, reflection: refl });
          toast('已记录结局（仅本人可见）');
        };
        oRow.append(b);
      });
      wCard.append(oRow); out.append(wCard);
      if(w.stage==='OPENED')velvet?.open(w.first_open===true,wCard);
    }

    const items = await api(`/api/hope/experiences/${expId}/open-items`);
    const renderBlock = (title, arr, fmt) => {
      if (!arr || !arr.length) return;
      const b = document.createElement('div'); b.className = 'subcard';
      b.innerHTML = `<h3>${esc(title)}</h3>` + arr.map(fmt).join('');
      out.append(b);
    };
    renderBlock('寄出的便笺', items.sent_notes_status, n=>`<p>${esc(n.status_label)}</p>`);
    renderBlock('收到的密封便笺', items.received_notes, n => `<p><strong>${esc(n.sender_display_name)}</strong>：${esc(n.body)}</p>`);
    renderBlock('代写愿望礼物', items.gifts, g => `<p><strong>${esc(g.author_display_name)}</strong>：${esc(g.body)}</p>`);
    renderBlock('共同约定（分享句与回应）', items.shared_sentences, s =>
      `<p><strong>${esc(s.author_display_name)}</strong>：「${esc(s.sentence)}」</p>` +
      (s.responses || []).map(r => `<p class="small muted">回应：${esc(r.body)}</p>`).join(''));
    if(!sealedWishId && [items.received_notes,items.gifts,items.shared_sentences,items.free_blessings].some(x=>x?.length))
      velvet?.open(false,out); // Received-only items have no durable first-open fact.
    if (items.free_blessings?.length) {
      const box=document.createElement('div'); box.className='subcard';
      const h=document.createElement('h3'); h.textContent='朋友留下的免费祝福'; box.append(h);
      for (const f of items.free_blessings) {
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
      out.append(box);
    }
  }

  async function loadOrders() {
    showView('orders');
    const data = await api('/api/hope/orders/mine');
    const list = $('orders-list');
    if (!data.items.length) { list.textContent = '暂无订单记录。'; return; }
    list.replaceChildren(...data.items.map(o => {
      const card = document.createElement('div'); card.className = 'subcard';
      card.innerHTML = `<strong>${esc(o.out_trade_no)}</strong> · ${esc(o.seat_count)}人 · ${esc(fenToYuan(o.amount_fen))} · ${esc(o.pay_status)}
        <div class="small muted">开封日：${esc(o.unlock_date)}</div>`;
      if(o.pay_status==='UNPAID'){
        const check=document.createElement('button');check.className='btn';check.textContent='只查询支付结果';
        check.onclick=async()=>{const result=await api('/api/hope/orders/'+encodeURIComponent(o.out_trade_no));
          if(result.pay_status==='UNPAID')toast('原单尚未确认付款，不会重新扣款');else return loadOrders();};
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
  }

  async function loadVendor(activateToken = '', offset = 0, period = 'today') {
    showView('vendor',activateToken,offset,period);
    const box = $('vendor-body');
    if (activateToken) {
      clearVendor();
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
    const owner=session?.user_id;
    if (!vendorPage || vendorPage.owner!==owner) {
      clearVendor();
      const status=document.createElement('p'), live=document.createElement('div'), period=document.createElement('div');
      status.setAttribute('role','status');
      status.textContent='正在获取佣金状态';
      box.replaceChildren(status,live,period);
      vendorPage={owner,status,live,period,lastOk:null};
    }
    vendorLive?.stop();
    const page=vendorPage;
    vendorLive=window.HopeVendorLive.create({
      read: signal=>api('/api/hope/vendor/dashboard?offset='+offset+'&period='+period,'GET',undefined,signal),
      result: d=>{
        if (vendorPage!==page) return;
        if (d.viewer_user_id!==owner || session?.user_id!==owner) {
          clearVendor();
          box.textContent='账号已更换，已清除旧数据；请从微信重新进入。';
          return;
        }
        const when=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'medium'});
        page.lastOk=when.format(new Date(d.observed_at));
        page.status.textContent='状态更新：'+page.lastOk+'（北京时间）';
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
        if (!page.period.childElementCount) window.HopeReports?.mount(page.period,true,
          async path=>{
            const epoch=viewEpoch;
            const res=await fetch(path,{cache:'no-store',credentials:'same-origin'});
            if(stopped||epoch!==viewEpoch||page!==vendorPage)throw stale();
            if(res.status===401||res.status===403){clearVendor();box.textContent='摊主身份失效，请从原微信重新进入。';throw stale();}
            await verifyIdentity();
            if(stopped||epoch!==viewEpoch||page!==vendorPage)throw stale();
            return res;
          });
      },
      error: err=>{
        if (vendorPage!==page) return;
        if ([401,403,404].includes(err.status)) {
          clearVendor();
          box.textContent='摊主身份已失效，已清除旧数据；请从微信重新进入。';
          return;
        }
        page.status.textContent=page.lastOk
          ? '刷新失败；保留上次成功数据 '+page.lastOk+'（北京时间，可能已过期）。'
          : '暂时无法获取佣金状态，请重试。';
        const retry=document.createElement('button');retry.textContent='重试';retry.onclick=()=>loadVendor('',offset,period);page.status.append(retry);
      },
    });
    vendorLive.start(!document.hidden);
  }

  document.addEventListener('visibilitychange', () => {
    if(!session||stopped||parked)return;
    document.body.setAttribute('data-checking-identity','');
    if(document.hidden){vendorLive?.setVisible(false);return;}
    verifyIdentity().then(()=>{
      if(stopped||document.hidden)return;
      document.body.removeAttribute('data-checking-identity');
      vendorLive?.setVisible(!$('view-vendor').hidden);
    }).catch(e=>{if(e.name!=='StalePage'){mobile.failure(e);$('page-retry').onclick=()=>location.reload();}});

  });
  window.addEventListener('pagehide', () => {
    parked=true;++pageLifetime;
    document.body.setAttribute('data-checking-identity','');
    ++viewEpoch;cancelBridge?.();newPurchaseApproval=null;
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
      if(!parked&&!stopped)document.body.removeAttribute('data-checking-identity');
    }catch(e){
      if(e.name==='StalePage')return;
      mobile.failure(e);$('page-retry').onclick=restorePrivatePage;
    }
  }
  window.addEventListener('pageshow', e => {
    if(!e.persisted)return;
    if(privateLanding)restorePrivatePage();
    else location.reload();
  });

  document.querySelectorAll('[data-nav]').forEach(btn => {
    btn.onclick = () => {
      const target = btn.getAttribute('data-nav');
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
      else if (view === 'home') await loadHome();
      else if (view === 'orders') await loadOrders();
      else await loadCheckout();
    } catch (e) {
      if(stopped||parked||e.name==='StalePage')return;
      mobile.wait('');mobile.failure(e);
      $('page-retry').onclick=boot;
    }
  }
  boot();
})();
