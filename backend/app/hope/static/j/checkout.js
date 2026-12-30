'use strict';
// The purchase sheet renders a server quote. Only app.js can submit or query an order.
window.HopeJCheckout=(()=>{
  const $=id=>document.getElementById(id), one=s=>$('view-checkout').querySelector(s);
  const choices=[...$('tier-list').querySelectorAll('[data-scene]')];
  const order=$('j-order'), sheet=one('.folio-sheet'), box=$('pay-result');
  const front=$('j-front'),heading=one('#j-order h2'),firstTitle=heading.textContent;
  const allocation=one('.folio-allocation');
  const ui=window.HopeControls;

  $('order-bar').outerHTML=ui.bar('order-bar','<button type="button" class="ui-back" id="j-edit-order">返回</button>');
  const fd=v=>Number.isSafeInteger(v)?(v/100).toFixed(v%100?2:0):'—';
  let party=2,scene='couple',terms=null,selectTier=null,activeDialog=null;
  let allowPurchase=false;
  const bySeats=new Map();
  function giftCount(receipt){
    return receipt.seat_count-(receipt.gift_only?0:1);
  }
  const isResult=()=>!box.hidden;
  function dismiss(){window.HopeMobile.closeDialog($('j-terms'));if(!$('j-review').hidden)review(false);if(activeDialog){window.HopeMobile.closeDialog(activeDialog);activeDialog=null;}}
  function dialog(d){
    dismiss();activeDialog=d;
    window.HopeMobile.openDialog(d);
    d.oncancel=e=>{e.preventDefault();dismiss();};
    d.onclose=()=>{if(activeDialog===d)activeDialog=null;};
    d.querySelector('.j-close').onclick=dismiss;
  }
  function orderNotice(value){
    const notice=$('j-order-notice');notice.textContent=value;notice.hidden=!value;
  }
  const gate=$('j-review'),saved=$('agree-terms');
  let resume=null,entryTimer;
  function ready(){
    const image=$('entry-qr');
    return !gate.hidden&&gate.hasAttribute('open')&&!image.hidden&&image.complete&&image.naturalWidth>0&&
      !saved.disabled&&saved.checked;
  }
  function loadEntry(){
    const image=$('entry-qr'),loading=$('entry-loading'),retry=$('entry-retry');
    saved.checked=false;saved.disabled=true;image.hidden=retry.hidden=true;loading.hidden=false;
    clearTimeout(entryTimer);
    image.onload=()=>{
      clearTimeout(entryTimer);retry.hidden=true;
      if(gate.hidden||!image.naturalWidth)return;
      image.hidden=false;loading.hidden=true;saved.disabled=false;redraw();
    };
    image.onerror=()=>{
      clearTimeout(entryTimer);loading.hidden=true;retry.hidden=false;image.hidden=true;
      saved.checked=false;saved.disabled=true;redraw();
    };
    entryTimer=setTimeout(image.onerror,10000);
    image.src='/api/hope/cards/qr.png?kind=return_entry';
    redraw();
  }
  const currentEdition=order=>order.purchase_edition==='purchase-v6';
  const refundSummary=$('refund-summary'),currentRefundCopy=refundSummary.textContent;
  let paymentOrder=null;
  function showWindow(order){
    if(order.claim_write_days===7&&order.gift_only){
      $('entry-window').textContent=$('j-duration').textContent='付款后 30 天内请朋友领取。朋友领取后有 7 天写完愿望和回赠。';
    }else if(order.claim_write_days===7){
      $('entry-window').textContent='付款后 30 天内写完，并让朋友领取。朋友领取后有 7 天写完愿望和回赠。';
      $('j-duration').textContent='付款后 30 天内，请写完自己的愿望，并让朋友领取。朋友领取后有 7 天写完愿望和回赠。';
    }else if(order.claim_write_days===null){
      $('entry-window').textContent='原单付款后，所有人共用 72 小时。';
      $('j-duration').textContent='付款后所有人共用 72 小时，晚领不顺延。';
    }else{
      $('entry-window').textContent=$('j-duration').textContent='原单填写和领取期限待核对。';
    }
    const original=order!==terms;
    const current=!original||currentEdition(order);
    refundSummary.textContent=current?currentRefundCopy:'本笔退款按原单约定及适用法律处理。';
    const full=$('purchase-full'),previous=$('original-rules');
    full.open=false;full.hidden=!current;previous.hidden=current;previous.replaceChildren();
    if(!current){
      const edition=order.purchase_edition;
      if(['purchase-v3','purchase-v4','purchase-v5'].includes(edition)){
        const link=document.createElement('a');
        link.dataset.legal='';link.href='/h5/legal/'+edition;link.textContent='查看原单用户协议';
        previous.append(link);
      }else previous.textContent='此单沿用原约定，可联系运营方核对原条款。';
    }
  }
  function review(open,original=null,resolve=null){
    if(resume){resume(false);resume=null;}
    saved.checked=$('confirm-dup').checked=false;
    gate.hidden=!open;
    if(terms)showWindow(original||paymentOrder||terms);
    $('j-show-terms').setAttribute('aria-expanded',String(open));
    if(!open){
      clearTimeout(entryTimer);
      window.HopeMobile.closeDialog(gate);
      $('entry-original').textContent='';
      redraw();return;
    }
    resume=resolve;
    $('entry-quote').hidden=!!original;
    $('entry-original').hidden=!original;
    if(original){
      $('entry-original').textContent='原单尾号 '+original.out_trade_no.slice(-4)+' · '+
        (original.gift_only?'送出 '+original.seat_count+' 份':original.seat_count+' 人')+
        (currentEdition(original)?'':' · 沿用原协议');
      $('entry-price').textContent=fd(original.amount_fen);
    }
    window.HopeMobile.openDialog(gate);
    gate.scrollTop=0;$('entry-title').focus({preventScroll:true});
    loadEntry();
  }
  function confirmOriginal(order){return new Promise(resolve=>review(true,order,resolve));}
  function acceptOriginal(){
    if(!resume)return false;
    if(!ready())return true;
    const done=resume;resume=null;review(false);done(true);return true;
  }
  $('entry-back').onclick=()=>review(false);
  gate.oncancel=e=>{e.preventDefault();if(!$('checkout-controls').disabled)review(false);};
  $('entry-retry').onclick=loadEntry;
  function present(giftOnly){
    front.hidden=giftOnly;
    order.classList.toggle('gift-only',giftOnly);
    $('tier-list').hidden=allocation.hidden=giftOnly;
    heading.textContent=giftOnly?'还想送给几位朋友？':firstTitle;
    // Keep a blocked scan or a refreshed quote visible on either entry.
    const before=giftOnly?one('.j-purchase-foot'):one('#j-front .folio-action');
    before.before($('j-refresh-notice'),$('promo-banner'));
  }
  function subpage(next,focus=true){
    const choosing=next!=='front';
    present(!!terms?.gift_only||(next==='payment'&&!!paymentOrder?.gift_only));
    front.inert=choosing;
    front.setAttribute('aria-hidden',String(choosing));
    order.hidden=!choosing;
    $('view-checkout').classList.toggle('folio-choosing',choosing);
    if(next!=='payment'){
      paymentOrder=null;
      delete order.dataset.paymentState;
      box.hidden=true;box.replaceChildren();$('j-purchase-choice').hidden=false;
      orderNotice('');review(false);
    }
    if(focus){
      const title=choosing?heading:$('j-headline');
      if(next==='order')sheet.scrollTop=0;
      title.tabIndex=-1;title.focus({preventScroll:true});window.scrollTo(0,0);
    }
  }
  function reset(){
    dismiss();terms=selectTier=null;scene='couple';allowPurchase=false;bySeats.clear();
    subpage('front',false);front.hidden=true;warmArt();
    $('j-confirm').disabled=true;
    for(const b of choices)b.disabled=true;
    $('j-minus').disabled=$('j-plus').disabled=true;
  }
  function warmArt(){
    window.HopeFolio.prepareArt('pair',one('.folio-pair'));
    for(const b of choices)window.HopeFolio.prepareArt(b.dataset.scene,b.querySelector('span'));
  }
  for(const b of choices){
    b.querySelector('span').insertAdjacentHTML('beforeend',
      '<svg viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="59" pathLength="100"/></svg>');
  }
  warmArt();
  function quote(q,seats,cb,previousScene){
    terms=q;selectTier=cb;party=seats;
    bySeats.clear();
    for(const tier of q.tiers){
      const n=tier.giftable_count;
      if(!Number.isInteger(n)||n<1||n>500||tier.seat_count!==n+(q.gift_only?0:1)||
        tier.amount_fen!==500*tier.seat_count||bySeats.has(tier.seat_count))
        throw Error('无法确认赠礼份数及金额，请刷新报价。');
      bySeats.set(tier.seat_count,tier);
    }
    const notice=$('j-quote-notice');
    notice.textContent=[q.spans_midnight?q.midnight_notice:'',q.promo_status==='SELF_PURCHASE'?q.promo_message:''].filter(Boolean).join(' ');
    notice.hidden=!notice.textContent;
    scene=q.gift_only?'':previousScene??(seats===2?'couple':'');

    $('j-rule').textContent='一次付清，不自动续费。';
    allowPurchase=!$('btn-pay').disabled;
    subpage(q.gift_only?'order':'front',false);
    release(allowPurchase);
  }
  function release(enabled){
    allowPurchase=enabled;
    $('j-confirm').disabled=terms?.gift_only||!allowPurchase||!bySeats.has(party);
    redraw();
  }
  function restoreChoice(checked,original){
    const match=bySeats.get(checked.seat_count);
    if(!match||match.amount_fen!==checked.amount_fen||match.giftable_count!==giftCount(checked))return false;
    // Never infer a relationship from the number of gifts in a recovered order.
    if(original||party!==match.seat_count)scene='';
    party=match.seat_count;selectTier(party);
    subpage('order');
    return true;
  }
  function select(mode,n){
    if(!terms||isResult()||$('checkout-controls').disabled||!bySeats.has(n))return;
    if(party===n&&scene===mode)return;
    party=n;scene=mode;selectTier(n);
    review(false);
    window.HopeJMotion?.picked();
  }
  function step(delta){
    if(bySeats.has(party))select(scene,party+delta);
  }
  function redraw(){
    if(!terms)return;
    const tier=bySeats.get(party);
    const locked=isResult();
    for(const b of choices){
      const mode=b.dataset.scene;
      const wanted=!terms.gift_only&&bySeats.get(Number(b.dataset.party)+1);
      b.disabled=locked||!wanted;
      b.setAttribute('aria-pressed',String(mode===scene));
      b.onclick=()=>{if(wanted)select(mode,wanted.seat_count);};
    }
    $('j-edit-order').disabled=locked;
    $('j-minus').disabled=locked||!tier||!bySeats.has(party-1);
    $('j-plus').disabled=locked||!tier||!bySeats.has(party+1);
    $('j-show-terms').disabled=locked||!tier||!allowPurchase;
    const hint=saved.checked?'请再次确保真的已经保存到相册':'不保存，可能找不回这份愿望';
    if($('save-hint').textContent!==hint)$('save-hint').textContent=hint;
    $('btn-pay').disabled=!ready()||(!resume&&($('j-show-terms').disabled||
      terms.duplicate_purchase_warning&&!$('confirm-dup').checked));
    const count=tier?.giftable_count;
    $('j-qty').textContent=tier?'送出 '+count+' 份':'待核对';
    let summary=tier&&!terms.gift_only?'自己一份，送出'+count+'份。':'';
    if(scene==='couple'&&count===1)summary='自己一份，恋人一份。';
    if(scene==='parents'&&count===2)summary='自己一份，父母各一份。';
    if(scene==='friends'&&count===3)summary='自己一份，三位挚友各一份。';
    const desc=scene==='parents'&&count===1?'这一份，送给爸爸或妈妈。':'';
    $('j-scene-summary').textContent=summary;
    $('j-scene-desc').textContent=desc;$('j-scene-desc').hidden=!desc;
    if(!resume)$('entry-price').textContent=fd(tier?.amount_fen);
    one('[data-price]').textContent=fd(tier?.amount_fen);
    const date=paymentOrder?.cashier_unlock_date||paymentOrder?.unlock_date||$('unlock-date').value;
    one('[data-date]').textContent=date?date.replaceAll('-','.'):'待核对';
    one('[data-date]').dateTime=date;
  }
  $('j-minus').onclick=()=>step(-1);$('j-plus').onclick=()=>step(1);
  $('agree-terms').onchange=$('confirm-dup').onchange=redraw;
  $('j-service').onclick=()=>{
    const terms=$('j-terms');
    $('purchase-full').open=false;
    window.HopeMobile.openDialog(terms);
    $('j-terms-title').focus({preventScroll:true});
    terms.scrollTop=0;
    terms.querySelector('.j-terms-body').scrollTop=0;
    terms.oncancel=event=>{event.preventDefault();window.HopeMobile.closeDialog(terms);};
    terms.querySelector('.j-close').onclick=()=>window.HopeMobile.closeDialog(terms);
  };
  $('j-show-terms').onclick=()=>review(true);
  $('j-confirm').onclick=()=>{
    if(!allowPurchase||$('j-confirm').disabled||isResult())return;
    if(!$('unlock-date').value||!$('unlock-date').checkValidity()){dialog($('j-calendar'));$('unlock-date').reportValidity();return;}
    subpage('order');
  };
  $('j-edit-order').onclick=()=>{
    if($('checkout-controls').disabled||isResult())return;
    if(!$('j-review').hidden)return review(false);
    if(terms?.gift_only)return $('front-back').onclick();
    subpage('front');
  };
  order.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&gate.hidden&&!activeDialog&&!$('checkout-controls').disabled&&!isResult()){
      event.preventDefault();
      if(terms?.gift_only)$('j-edit-order').click();
      else {subpage('front');$('j-confirm').focus();}
    }
  });
  $('unlock-date').addEventListener('change',()=>review(!$('j-review').hidden));

  function reference(checked){
    const ref=String(checked.out_trade_no);
    const disclosure=document.createElement('details'),toggle=document.createElement('summary');
    disclosure.className='j-pending-reference';
    toggle.textContent='订单尾号 '+ref.slice(-4);
    const field=document.createElement('label'),full=document.createElement('input');
    full.type='text';full.readOnly=true;full.value=ref;full.addEventListener('focus',()=>full.select());
    field.append('完整原单编号',full);
    disclosure.append(toggle,field);
    if(Number.isSafeInteger(checked.seat_count)&&Number.isSafeInteger(checked.amount_fen)){
      const facts=document.createElement('span');
      facts.textContent=checked.seat_count+(checked.gift_only?' 份':' 人')+' · ¥'+fd(checked.amount_fen);
      disclosure.append(facts);
    }
    return disclosure;
  }
  function payment(checked,{original=false,resumable=false}={}){
    const message=box.firstElementChild,buttons=[...box.querySelectorAll('button')];
    $('j-purchase-choice').hidden=true;box.hidden=false;
    paymentOrder=checked.out_trade_no?{purchase_edition:checked.purchase_edition,claim_write_days:checked.claim_write_days,
      gift_only:checked.gift_only,unlock_date:checked.unlock_date,cashier_unlock_date:checked.cashier_unlock_date}:null;
    review(false);
    order.dataset.paymentState=checked.pay_status;
    subpage('payment',false);
    // An order recovered in another session has no stored relationship. Never derive one from the quantity.
    if(original){
      choices.forEach(b=>b.setAttribute('aria-pressed','false'));
      $('j-scene-summary').textContent=checked.seat_count&&!checked.gift_only?'自己一份，送出'+giftCount(checked)+'份。':'';
      $('j-scene-desc').textContent='';
    }
    const actions=document.createElement('div');actions.className='j-purchase-actions';
    actions.append(...buttons);
    message.className='j-payment-message';message.tabIndex=-1;
    if(message.textContent.startsWith('付款结果还在确认中，')){
      const [state,next]=message.textContent.split('，');
      const line=document.createElement('span');line.textContent=next;
      message.replaceChildren(state+'，',line);
    }
    if(['UNPAID','DELAYED','CLOSED','REFUNDED','ANOMALY_REVIEW'].includes(checked.pay_status)){
      const title=document.createElement('h3');
      title.className='j-result-title';
      title.textContent=({CLOSED:'订单已关闭',REFUNDED:'已退款',ANOMALY_REVIEW:'付款待核实'})[checked.pay_status]||
        (resumable?'原订单未支付':'核对付款');
      box.prepend(title);
    }
    if(checked.seat_count&&Number.isSafeInteger(checked.amount_fen)){
      const total=document.createElement('p');total.className='j-payment-total';
      total.append('送出 '+giftCount(checked)+' 份',document.createElement('i'),'¥'+fd(checked.amount_fen));
      message.before(total);
    }
    box.append(actions);
    if(checked.out_trade_no)box.append(reference(checked));
    box.classList.toggle('has-reference',!!checked.out_trade_no);
    sheet.scrollTop=0;message.focus({preventScroll:true});
  }
  return {ready,currentEdition,confirmOriginal,acceptOriginal,reset,quote,redraw,payment,dismiss,subpage,orderNotice,review,release,restoreChoice,scene:()=>scene};
})();
