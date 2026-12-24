'use strict';
// View-only binding for the two quote steps. Never creates an order or invokes WeChat.
window.HopeJCheckout=(()=>{
  const $=id=>document.getElementById(id), one=(s,r=$('view-checkout'))=>r.querySelector(s);
  const many=(s,r=$('view-checkout'))=>[...r.querySelectorAll(s)];
  const text=(selector,value)=>many(selector).forEach(e=>{e.textContent=value});
  const fd=v=>Number.isSafeInteger(v)?(v/100).toFixed(v%100?2:0):'—';
  let party=2,scene="friend",terms=null,tier=null,selectTier=null,activeDialog=null;
  function closed(d){if(activeDialog===d)activeDialog=null;}
  function dismiss(){if(activeDialog){window.HopeMobile.closeDialog(activeDialog);activeDialog=null;}}
  function dialog(d){
    dismiss();activeDialog=d;
    window.HopeMobile.openDialog(d);
    d.oncancel=e=>{e.preventDefault();dismiss();};
    d.onclose=()=>closed(d);
    d.querySelector('.j-close').onclick=dismiss;
  }
  function subpage(next,focus=true){
    const front=$('j-front'), order=$('j-order'), choosing=next==='order';
    front.hidden=next==='result';front.inert=choosing;
    front.setAttribute('aria-hidden',String(choosing||front.hidden));
    order.hidden=!choosing;$('pay-result').hidden=next!=='result';
    $('view-checkout').classList.toggle('folio-choosing',choosing);
    if(focus&&next!=='result'){const heading=one(choosing?'#j-order h2':'#j-headline');
      heading.tabIndex=-1;heading.focus({preventScroll:true});window.scrollTo(0,0);}
  }
  function reset(){
    dismiss();terms=tier=selectTier=null;scene='friend';subpage('front',false);orderNotice('');warmArt();
    $('j-confirm').disabled=true;$('pay-result').replaceChildren();$('agree-terms').checked=false;
    for(const b of many('[data-scene]'))b.disabled=true;
    $('j-minus').disabled=$('j-plus').disabled=true;
  }
  // Public static art: keep the quote controls independent of image decoding.
  // One versioned request per asset, and reserve visible neutral silhouettes
  // while the actual illustration is in flight or temporarily unavailable.
  function warmArt(){
    window.HopeFolio.prepareArt('pair',one('.folio-pair'));
    for(const [scene,asset] of [['friend','friend'],['parents','parents'],['choose','custom']])
      window.HopeFolio.prepareArt(asset,one('[data-scene="'+scene+'"] span'));
  }
  warmArt();
  const tiers=()=>[...(terms?.tiers||[])].filter(t=>Number.isInteger(t.giftable_count)&&t.giftable_count>0).sort((a,b)=>a.giftable_count-b.giftable_count);
  function quote(q,seats,cb,mock){
    terms=q;selectTier=cb;party=seats;
    const notice=$('j-quote-notice');
    notice.textContent=[q.spans_midnight?q.midnight_notice:'',!$('promo-banner').hidden?$('promo-banner').textContent:''].filter(Boolean).join(' ');
    notice.hidden=!notice.textContent;
    const opts=tiers(), selected=opts.find(t=>t.seat_count===party);
    scene=selected?.giftable_count===1?'friend':selected?.giftable_count===2?'parents':'choose';
    for(const b of many('[data-scene]')){
      const mode=b.dataset.scene;
      const wanted=mode==='friend'?opts.find(t=>t.giftable_count===1):mode==='parents'?opts.find(t=>t.giftable_count===2):selected;
      b.disabled=!wanted;
      b.onclick=()=>{if(!wanted||$('checkout-controls').disabled)return;
        const oldScene=scene;scene=mode;if(mode!=='choose')select(wanted.seat_count);redraw();if(oldScene!==scene)window.HopeJMotion?.picked();};
    }
    $('j-minus').onclick=()=>step(-1);$('j-plus').onclick=()=>step(1);
    $('j-checkout-source').textContent=mock?'模拟环境，不会实际扣款':'';
    $('j-confirm').disabled=$('btn-pay').disabled||!selected;redraw();
  }
  function select(n){
    if(!terms||$('checkout-controls').disabled||party===n||!tiers().some(t=>t.seat_count===n))return;
    party=n;selectTier(n);
  }
  function step(delta){
    const opts=tiers(),i=opts.findIndex(t=>t.seat_count===party),next=opts[i+delta];
    if(i<0||!next)return;select(next.seat_count);redraw();window.HopeJMotion?.picked();
  }
  function redraw(){
    if(!terms)return;
    const opts=tiers(), idx=opts.findIndex(t=>t.seat_count===party);tier=opts[idx];
    many('[data-scene]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.scene===scene)));
    $('j-minus').disabled=idx<=0;$('j-plus').disabled=idx<0||idx>=opts.length-1;
    const count=tier?.giftable_count??0;
    text('#j-qty','送出 '+count+' 份');
    const [summary,desc]=(scene==='friend'&&count===1)?['自己一份，好友一份。','明年，看看好友给你写了什么。']:
      (scene==='parents'&&count===2)?['自己一份，爸妈各一份。','明年，收下爸妈的两份祝福。']:
      (scene==='parents'&&count===1)?['自己一份，送出一份。','这一份，送给爸爸或妈妈。']:
      ['自己一份，送出'+count+'份。','把一份留给每个惦记的人。'];
    text('#j-scene-summary',summary);text('#j-scene-desc',desc);
    const base=opts[0],included=base?base.seat_count-base.giftable_count:0;
    text('#j-included',base?'已含自己 '+included+' 份和送人的 '+base.giftable_count+' 份':'');
    text('[data-price]',fd(tier?.amount_fen));
    const raw=$('unlock-date').value;text('[data-date]',raw?raw.replaceAll('-','.'): '待核对');
    text('#j-rule','实付后全员共用 72 小时。各自和 AI 梳理愿望，锁上礼盒后不能提前查看或修改。按实付日次年同日北京时间零点免费开封，闰日对应 2 月 28 日。');
  }
  $('j-show-terms').onclick=()=>dialog($('j-terms'));
  $('j-confirm').onclick=()=>{
    if(!tier||$('j-confirm').disabled)return;
    if(!$('unlock-date').value || !$('unlock-date').checkValidity()){dialog($('j-calendar'));$('unlock-date').reportValidity();return;}
    $('agree-terms').checked=false;subpage('order');
  };
  $('j-back-order').onclick=$('j-edit-order').onclick=()=>{if(!$('checkout-controls').disabled){$('agree-terms').checked=false;subpage('front');}};
  $('j-order').addEventListener('keydown',event=>{if(event.key==='Escape'&&!activeDialog&&!$('checkout-controls').disabled){event.preventDefault();$('j-edit-order').click();$('j-confirm').focus();}});
  $('unlock-date').addEventListener('change',redraw);
  function orderNotice(value){
    const notice=$('j-order-notice');notice.textContent=value;notice.hidden=!value;
  }
  function payment(box,checked,goOrders){
    const pending=!['PAID','REFUNDED','CLOSED'].includes(checked.pay_status);
    const recovery=checked.pay_status==='RECOVERY';
    const title=pending?'支付结果':checked.pay_status==='PAID'?'付款已确认':'原单状态';
    const headline=recovery?'先核对原结账记录。':checked.pay_status==='ANOMALY_REVIEW'?'这笔付款需要核实。':pending?'正在确认付款':checked.pay_status==='PAID'?'这份礼物，已准备好。':'已查到这笔原单。';
    const el=document.createElement('article');el.className='j-screen additional status';
    if(pending){el.dataset.jPage='29';el.dataset.design='43';el.dataset.paymentState=checked.pay_status;}
    el.innerHTML='<header class="bar"><button type="button" class="back"><i data-icon="back"></i>返回</button><h2></h2><span></span></header><div class="paper"><div class="ornament"></div><div class="impression"><i></i></div><h3></h3><div class="explain order-detail"></div><div class="seam"><i data-icon="floret"></i></div><div class="explain receipt-message"></div></div><footer class="actions"></footer>';
    const item=s=>el.querySelector(s);
    item('.back').onclick=()=>{subpage('front');};item('h2').textContent=title;
    item('.ornament').textContent=pending?'请勿重复支付':'微信支付回执';
    item('.impression i').dataset.icon=pending?'clock2':'gift';item('h3').textContent=headline;
    const summary=recovery?'':checked.seat_count+' 人 · ¥'+fd(checked.amount_fen);
    const orderDetail=item('.order-detail');
    orderDetail.textContent=pending?summary:'订单 '+checked.out_trade_no+' · '+summary;
    const footer=item('.actions'), msg=item('.receipt-message');
    const secondary=document.createElement('div');secondary.className='j-pending-actions';
    if(pending && checked.out_trade_no){
      const ref=String(checked.out_trade_no||'');
      const disclosure=document.createElement('details'), toggle=document.createElement('summary');
      const field=document.createElement('label'), full=document.createElement('input');
      disclosure.className='j-pending-reference';
      toggle.textContent='订单尾号 '+ref.slice(-4);
      toggle.setAttribute('aria-label','查看完整原单编号 '+ref);
      full.type='text';full.readOnly=true;full.value=ref;full.addEventListener('focus',()=>full.select());
      field.append('完整原单编号',full);disclosure.append(toggle,field);
      const facts=document.createElement('span');
      facts.textContent=summary+(checked.unlock_date?' · 开封日 '+checked.unlock_date:'');
      disclosure.append(facts);
      if(checked.pay_status==='UNPAID'){
        const safety=document.createElement('span');safety.textContent='只查原单不会扣款；若想继续原笔支付，请先核对。';
        disclosure.append(safety);
      }
      const factsRow=document.createElement('div');factsRow.className='ff-order-facts';
      const amount=document.createElement('p');amount.append('原订单金额 ');const money=document.createElement('strong');money.textContent='¥'+fd(checked.amount_fen);amount.append(money);
      factsRow.append(amount,disclosure);
      const count=document.createElement('p');count.className='ff-order-count';count.textContent='共 '+checked.seat_count+' 份';
      orderDetail.replaceChildren(factsRow,count);
      const orders=document.createElement('button');orders.className='primary';orders.type='button';
      orders.textContent='查看我的订单';orders.classList.add('ff-order-history');
      orders.onclick=goOrders;footer.append(orders);
    }
    let first=recovery||!pending;
    for(const n of Array.from(box.children)){
      if(n.tagName==='BUTTON'){
        n.className=first?'primary':'secondary';first=false;
        if(pending){
          n.insertAdjacentHTML('beforeend','<i data-icon="right" aria-hidden="true"></i>');if(/查原单|查询原单|核对原单|查询支付结果/.test(n.textContent))n.dataset.original='true';secondary.append(n);
        }else footer.append(n);
      }else if(n.tagName!=='P'){n.classList.remove('banner');msg.append(n);}
    }
    if(pending&&secondary.children.length)footer.append(secondary);
    if(checked.pay_status==='UNPAID'){
      const warning=document.createElement('p');warning.className='ff-pay-warning';warning.textContent='如果微信已经扣款，请不要再付一次。查询原单不会扣款。';
      item('h3').after(warning);
      // This ordinary pending receipt repeats the generic warning verbatim in
      // the legacy banner. Preserve every distinct paused/expired/preparing
      // statement; the normal case has one direct safety explanation.
      if(!['PREPARING','REVIEW_ONLY','AI_CAPACITY','EXPIRED'].includes(checked.prepay_stage))msg.hidden=true;
    }
    if(pending){const wrap=document.createElement('div');wrap.innerHTML=window.HopeFolio.bar('');const brand=wrap.firstElementChild;brand.classList.add('pending-brand');brand.querySelector('span').append(window.HopeFolio.action('返回',()=>subpage('front')));el.prepend(brand);item('.impression').setAttribute('aria-hidden','true');}
    box.replaceChildren(el);subpage('result');if(pending)window.HopeFolio.prepareArt('ribbon',item('.impression'));
    const heading=item(pending?'h3':'h2');heading.tabIndex=-1;heading.focus({preventScroll:true});window.scrollTo(0,0);
  }
  return {reset,quote,redraw,payment,dismiss,subpage,orderNotice};
})();
