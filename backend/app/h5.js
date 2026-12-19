'use strict';
(() => {
  const el = id => document.getElementById(id);
  let session, busy = false;
  const message = t => { el('status').textContent = t; };
  const cash = n => '¥' + (n / 100).toFixed(2);
  async function api(path, body) {
    const response = await fetch(path, {method: body === undefined ? 'GET' : 'POST',
      credentials: 'same-origin', cache: 'no-store', headers: body === undefined ? {} :
        {'Content-Type':'application/json','X-Hope-CSRF':session.csrf},
      body: body === undefined ? undefined : JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '请求未完成，请重新进入');
    return data;
  }
  function invoke(params) {
    return new Promise((resolve, reject) => {
      const run = () => {
        clearTimeout(timer); document.removeEventListener('WeixinJSBridgeReady', run);
        window.WeixinJSBridge.invoke('getBrandWCPayRequest', params, r => {
          if (r.err_msg === 'get_brand_wcpay_request:ok') resolve(); else reject(Error('支付未确认，请在我的订单中查看；不要重复付款。'));
        });
      };
      const timer = setTimeout(() => { document.removeEventListener('WeixinJSBridgeReady', run);
        reject(Error('请在微信内打开网页支付')); }, 5000);
      if (window.WeixinJSBridge) run(); else document.addEventListener('WeixinJSBridgeReady', run);
    });
  }
  async function init() {
    session = await api('/api/h5/session');
    if (location.pathname.split('/').pop() !== session.page) throw Error('扫码会话已更新，请重新打开原入口。');
    const info = await api(session.promo ? '/api/promo/' + encodeURIComponent(session.promo) : '/api/products');
    if (session.promo && (info.is_expired || info.status === 'DISABLED')) throw Error('推广码已失效；本次不会扣款，请重新扫码。');
    if (session.promo && info.status === 'UNBOUND') {
      el('activate').hidden = false; message('未激活的摊主码，请由摊主本人绑定。'); return;
    }
    const opts = (info.products || []).map(p => new Option(p.title + ' · ' + cash(p.price_fen) + ' · ' + (p.validity_label || ''), p.id));
    el('products').replaceChildren(...opts); el('checkout').hidden = !opts.length;
    if (info.is_owner) {
      const d = await api('/api/distributor/dashboard');
      el('vendor').hidden = false;
      el('earnings').textContent = '已结算佣金：' + cash(d.summary.settled_commission_fen);
    }
    message(session.mock ? '本地模拟环境，不会扣款。' : opts.length ? '请选择套餐。' : '暂无可售套餐。');
  }
  el('bind').onclick = async () => {
    if (!el('terms').checked || busy) return; busy = true;
    try { await api('/api/promo/' + encodeURIComponent(session.promo) + '/bind', {agreed_terms:true}); location.reload(); }
    catch(e) {message(e.message);} finally {busy=false;}
  };
  el('pay').onclick = async () => {
    if (!el('agree').checked) return message('请先阅读并勾选购买说明。');
    if (!session || busy) return; busy=true; el('pay').disabled=true;
    try {
      const key = 'hope_checkout_' + session.appid;
      const product = Number(el('products').value);
      let draft = JSON.parse(localStorage.getItem(key) || 'null');
      const describePrior = async no => {
        const prior = await api('/api/orders/' + encodeURIComponent(no));
        const finalized = ['PAID','CLOSED','REFUNDED'].includes(prior.pay_status);
        if (finalized) localStorage.removeItem(key);
        const states = {PAID:'已支付',CLOSED:'已关闭',REFUNDED:'已退款',UNPAID:'支付尚未确认'};
        message('上一笔订单 '+no+'：'+prior.product_title+' · '+cash(prior.amount_fen)+' · '+
          (states[prior.pay_status] || prior.pay_status)+'。本次没有购买当前选择。'+
          (finalized ? '再点击一次可开始新订单。' : '请先处理上一笔订单。'));
      };
      const originChanged = draft && (draft.promo !== session.promo || draft.entry !== session.entry);
      const choiceChanged = draft && draft.product !== product;
      if (originChanged || choiceChanged) {
        const prior = draft.order || (await api('/api/h5/checkouts/' + draft.id)).out_trade_no;
        if (prior) return await describePrior(prior);
        if (originChanged) return message('上一笔订单结果未确认。请重新扫描原二维码或打开原入口，不要重复购买。');
      }
      if (!draft) {
        draft = {id:Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,'0')).join(''),
                 product, promo:session.promo, entry:session.entry};
        localStorage.setItem(key,JSON.stringify(draft));
      }
      const order = await api('/api/orders', {product_id:draft.product,quantity:1,agreed_no_refund:true,
        promo_code:session.promo, entry_page:session.page, checkout_intent:draft.id});
      draft.order = order.out_trade_no;
      localStorage.setItem(key,JSON.stringify(draft));
      if (order.pending_other || choiceChanged) return await describePrior(order.out_trade_no);
      if (order.mock) await api('/api/mock/pay-success/' + encodeURIComponent(order.out_trade_no), {});
      else if (order.pay_params) await invoke({appId:session.appid,...order.pay_params});
      const status = await api('/api/orders/' + encodeURIComponent(order.out_trade_no));
      if (['PAID','CLOSED','REFUNDED'].includes(status.pay_status)) localStorage.removeItem(key);
      message(status.pay_status === 'PAID' ? '订单已支付。' :
        status.pay_status === 'CLOSED' ? '上一笔订单已关闭，再次点击可开始新订单。' :
        status.pay_status === 'REFUNDED' ? '上一笔订单已退款。' :
        '微信支付结果尚在确认中，请查看我的订单。');
    } catch(e) {message(e.message);} finally {busy=false;el('pay').disabled=false;}
  };
  el('orders').onclick = async () => {try {
    const r=await api('/api/orders/mine');
    el('history').replaceChildren(...r.items.map(x => {const p=document.createElement('p');
      p.textContent=x.product_title+' · '+cash(x.amount_fen)+' · '+x.pay_status;return p;}));
    if (!r.items.length) el('history').textContent='暂无订单。';
  } catch(e){message(e.message);}};
  el('share').onclick=async()=>{const url=new URL('/h5/share',location.origin).href;
    try{if (navigator.share) await navigator.share({title:'愿望',url});else el('shareurl').textContent='复制分享链接：'+url;}
    catch(e){if(e.name!=='AbortError') el('shareurl').textContent=url;}};
  init().catch(e=>message(e.message));
})();
