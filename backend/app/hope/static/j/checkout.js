'use strict';
// The purchase sheet renders a server quote. Only app.js can submit or query an order.
window.HopeJCheckout=(()=>{
  const $=id=>document.getElementById(id), one=s=>$('view-checkout').querySelector(s);
  const choices=[...$('tier-list').querySelectorAll('[data-scene]')];
  const order=$('j-order'), sheet=one('.folio-sheet'), box=$('pay-result');
  const ui=window.HopeControls;
  $('front-bar').outerHTML=ui.bar('folio-bar');
  $('order-bar').outerHTML=ui.bar('order-bar','<button type="button" class="ui-back" id="j-edit-order">返回</button>');
  const fd=v=>Number.isSafeInteger(v)?(v/100).toFixed(v%100?2:0):'—';
  let party=2,scene='friend',terms=null,selectTier=null,activeDialog=null;
  let allowPurchase=false;
  const tiers=()=>[...(terms?.tiers||[])].filter(t=>Number.isSafeInteger(t.giftable_count)&&
    t.giftable_count>0 && t.seat_count===t.giftable_count+1 && Number.isSafeInteger(t.amount_fen)&&t.amount_fen>0)
    .sort((a,b)=>a.giftable_count-b.giftable_count);
  const isResult=()=>!box.hidden;
  function dismiss(){if(activeDialog){window.HopeMobile.closeDialog(activeDialog);activeDialog=null;}}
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
  function review(open){
    $('agree-terms').checked=$('confirm-dup').checked=false;
    $('j-review').hidden=!open;
    $('pay-verb').textContent=open?'支付':'核对订单';
    order.classList.toggle('j-reviewing',open);
    const toggle=$('j-show-terms');
    toggle.setAttribute('aria-expanded',String(open));
    toggle.setAttribute('aria-controls',isResult()?'j-terms':'j-review');
    toggle.textContent=isResult()?'服务与售后':open?'收起规则':(terms?.write_window_hours?terms.write_window_hours+' 小时内锁上礼盒':'封存规则')+' · 服务与售后';
    redraw();
    sheet.scrollTop=open?sheet.scrollHeight:0;
  }
  function subpage(next,focus=true){
    const front=$('j-front'),choosing=next!=='front';
    front.inert=choosing;
    front.setAttribute('aria-hidden',String(choosing));
    order.hidden=!choosing;
    $('view-checkout').classList.toggle('folio-choosing',choosing);
    if(next!=='payment'){
      delete order.dataset.paymentState;
      box.hidden=true;box.replaceChildren();$('j-purchase-choice').hidden=false;
      orderNotice('');review(false);
    }
    if(focus){
      const heading=choosing?one('#j-order h2'):$('j-headline');
      heading.tabIndex=-1;heading.focus({preventScroll:true});window.scrollTo(0,0);
    }
  }
  function reset(){
    dismiss();terms=selectTier=null;scene='friend';allowPurchase=false;
    subpage('front',false);warmArt();
    $('j-confirm').disabled=true;
    for(const b of choices)b.disabled=true;
    $('j-minus').disabled=$('j-plus').disabled=true;
  }
  function warmArt(){
    window.HopeFolio.prepareArt('pair',one('.folio-pair'));
    for(const [key,asset] of [['friend','friend'],['parents','parents'],['choose','custom']])
      window.HopeFolio.prepareArt(asset,one('[data-scene="'+key+'"] span'));
  }
  for(const b of choices){
    b.querySelector('span').insertAdjacentHTML('beforeend',
      '<svg viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="59" pathLength="100"/></svg>');
  }
  warmArt();
  function quote(q,seats,cb,mock,previousScene){
    terms=q;selectTier=cb;party=seats;
    const notice=$('j-quote-notice');
    notice.textContent=[q.spans_midnight?q.midnight_notice:'',!$('promo-banner').hidden?$('promo-banner').textContent:''].filter(Boolean).join(' ');
    notice.hidden=!notice.textContent;
    scene=previousScene||(seats===2?'friend':'choose');
    $('j-hours').textContent=q.write_window_hours;
    $('j-checkout-source').textContent=mock?'模拟环境':'';
    $('j-rule').textContent='自己固定一份，也可以不送。人数和金额按本次选择确定，一次付清，不自动续费。晚领不顺延。';
    allowPurchase=!$('btn-pay').disabled;
    review(false);
    release(allowPurchase);
  }
  function release(enabled){
    allowPurchase=enabled;
    $('j-confirm').disabled=!allowPurchase||!tiers().some(t=>t.seat_count===party);
    if(isResult())$('btn-pay').disabled=true;
    else redraw();
  }
  function restoreChoice(checked,original){
    const match=tiers().find(t=>t.seat_count===checked.seat_count&&t.amount_fen===checked.amount_fen);
    if(!match)return false;
    // Never infer a relationship from the number of gifts in a recovered order.
    if(original||party!==match.seat_count)scene='choose';
    party=match.seat_count;selectTier(party);
    subpage('order');
    return true;
  }
  function select(mode,n){
    if(!terms||isResult()||$('checkout-controls').disabled||!tiers().some(t=>t.seat_count===n))return;
    if(party===n&&scene===mode)return;
    party=n;scene=mode;selectTier(n);
    review(false);
    window.HopeJMotion?.picked();
  }
  function step(delta){
    const opts=tiers(),i=opts.findIndex(t=>t.seat_count===party),next=opts[i+delta];
    if(i>=0&&next)select(scene,next.seat_count);
  }
  function redraw(){
    if(!terms)return;
    const opts=tiers(),idx=opts.findIndex(t=>t.seat_count===party),tier=opts[idx];
    const locked=isResult();
    for(const b of choices){
      const mode=b.dataset.scene;
      const wanted=mode==='choose'?tier:opts.find(t=>t.giftable_count===(mode==='friend'?1:2));
      b.disabled=locked||!wanted;
      b.setAttribute('aria-pressed',String(mode===scene));
      b.onclick=()=>{if(wanted)select(mode,wanted.seat_count);};
    }
    $('j-edit-order').disabled=locked;
    $('j-minus').disabled=locked||idx<=0;
    $('j-plus').disabled=locked||idx<0||idx>=opts.length-1;
    $('btn-pay').disabled=locked||!tier||!allowPurchase||(!$('j-review').hidden&&
      (!$('agree-terms').checked||terms.duplicate_purchase_warning&&!$('confirm-dup').checked));
    const count=tier?.giftable_count;
    $('j-qty').textContent=tier?'送出 '+count+' 份':'待核对';
    const [summary,desc]=(scene==='friend'&&count===1)?['自己一份，好友一份。','明年，看看好友给你写了什么。']:
      (scene==='parents'&&count===2)?['自己一份，爸妈各一份。','明年，收下爸妈的两份祝福。']:
      (scene==='parents'&&count===1)?['自己一份，送出一份。','这一份，送给爸爸或妈妈。']:
      [tier?'自己一份，送出'+count+'份。':'','把一份留给每个惦记的人。'];
    $('j-scene-summary').textContent=summary;$('j-scene-desc').textContent=desc;
    const base=opts[0];
    $('j-included').textContent=base?'已含自己 1 份和送人的 '+base.giftable_count+' 份':'';
    one('[data-price]').textContent=fd(tier?.amount_fen);
    const date=$('unlock-date').value;
    one('[data-date]').textContent=date?date.replaceAll('-','.'):'待核对';
    one('[data-date]').dateTime=date;
  }
  $('j-minus').onclick=()=>step(-1);$('j-plus').onclick=()=>step(1);
  $('agree-terms').onchange=$('confirm-dup').onchange=redraw;
  $('j-service').onclick=()=>dialog($('j-terms'));
  $('j-show-terms').onclick=()=>isResult()?dialog($('j-terms')):review($('j-review').hidden);
  $('j-confirm').onclick=()=>{
    if(!allowPurchase||$('j-confirm').disabled||isResult())return;
    if(!$('unlock-date').value||!$('unlock-date').checkValidity()){dialog($('j-calendar'));$('unlock-date').reportValidity();return;}
    subpage('order');
  };
  $('j-edit-order').onclick=()=>{
    if($('checkout-controls').disabled||isResult())return;
    if(!$('j-review').hidden)review(false);else subpage('front');
  };
  order.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&!activeDialog&&!$('checkout-controls').disabled&&!isResult()){
      event.preventDefault();
      if(!$('j-review').hidden){review(false);$('j-show-terms').focus();}
      else{subpage('front');$('j-confirm').focus();}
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
      facts.textContent=checked.seat_count+' 人 · ¥'+fd(checked.amount_fen)+(checked.unlock_date?' · 开封日 '+checked.unlock_date:'');
      disclosure.append(facts);
    }
    return disclosure;
  }
  function payment(checked,{original=false}={}){
    const message=box.firstElementChild,buttons=[...box.querySelectorAll('button')];
    $('j-purchase-choice').hidden=true;box.hidden=false;
    review(false);
    order.dataset.paymentState=checked.pay_status;
    subpage('payment',false);
    // An order recovered in another session has no stored relationship. Never derive one from the quantity.
    if(original){
      choices.forEach(b=>b.setAttribute('aria-pressed','false'));
      $('j-scene-summary').textContent=checked.seat_count?'自己一份，送出'+(checked.seat_count-1)+'份。':'';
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
    if(checked.seat_count&&Number.isSafeInteger(checked.amount_fen)){
      const total=document.createElement('p');total.className='j-payment-total';
      total.append('送出 '+(checked.seat_count-1)+' 份',document.createElement('i'),'¥'+fd(checked.amount_fen));
      message.before(total);
    }
    box.append(actions);
    if(checked.out_trade_no)box.append(reference(checked));
    box.classList.toggle('has-reference',!!checked.out_trade_no);
    sheet.scrollTop=0;message.focus({preventScroll:true});
  }
  return {reset,quote,redraw,payment,dismiss,subpage,orderNotice,review,release,restoreChoice,scene:()=>scene};
})();
