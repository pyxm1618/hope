'use strict';
// View-only binding for the two quote steps. Never creates an order or invokes WeChat.
window.HopeJCheckout=(()=>{
  const $=id=>document.getElementById(id), one=(s,r=$('view-checkout'))=>r.querySelector(s);
  const many=(s,r=$('view-checkout'))=>[...r.querySelectorAll(s)];
  const text=(selector,value)=>many(selector).forEach(e=>{e.textContent=value});
  const fd=v=>Number.isSafeInteger(v)?(v/100).toFixed(v%100?2:0):'—';
  let party=2,terms=null,tier=null,selectTier=null,activeDialog=null;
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
    for(const [key,id] of [['front','j-front'],['order','j-order'],['result','pay-result']])$(id).hidden=key!==next;
    if(focus && next!=='result'){const h=one(next==='front'?'#j-headline':'#j-order h2');h.tabIndex=-1;h.focus({preventScroll:true});window.scrollTo(0,0);}
  }
  function reset(){
    dismiss();terms=tier=selectTier=null;subpage('front',false);orderNotice('');
    $('j-confirm').disabled=true;$('pay-result').replaceChildren();$('agree-terms').checked=false;
    for(const b of many('[data-party]'))b.disabled=true;
  }
  function quote(q,seats,cb,mock){
    terms=q;selectTier=cb;
    if(party!==1||seats!==2)party=seats;
    for(const b of many('[data-party]')){
      b.disabled=!q.tiers.some(t=>b.dataset.party==='group'?t.seat_count>2:t.seat_count===2);
      b.onclick=()=>{
        if(b.dataset.party!=='group')return select(Number(b.dataset.party));
        const list=$('j-group-choices');list.replaceChildren();
        q.tiers.filter(t=>t.seat_count>2).forEach(t=>{
          const b=document.createElement('button');b.type='button';b.textContent=t.label+' · ¥'+fd(t.amount_fen);
          b.onclick=()=>{select(t.seat_count);dismiss();};list.append(b);});
        dialog($('j-group'));
      };
    }
    $('j-checkout-source').textContent=mock?'模拟环境，不会实际扣款':'微信安全支付';
    $('j-confirm').disabled=$('btn-pay').disabled;redraw();
  }
  function select(n){if(!terms||$('checkout-controls').disabled||party===n)return;
    if(!terms.tiers.some(t=>t.seat_count===Math.max(2,n)))return;
    const previous=one('[data-party][aria-pressed=true]');
    party=n;selectTier(Math.max(2,n));redraw();
    window.HopeJMotion?.tier(previous,one('[data-party][aria-pressed=true]'));
  }
  function redraw(){
    if(!terms)return;
    tier=terms.tiers.find(t=>t.seat_count===Math.max(2,party));
    many('[data-party]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.party===(party>2?'group':String(party)))));
    text('#j-count',party>2?party+' 人':'多人');text('[data-price]',fd(tier?.amount_fen));
    text('[data-people]',party===1?'自己用':party+' 人共');
    text('[data-allocation]',party===1?'另含 '+(tier?.giftable_count??'—')+' 份可赠名额':'含你和 '+(tier?.giftable_count??'—')+' 位朋友');
    text('#j-edition',party===1?'自己许愿':(['','','两','三','四','五','六'][party]||party)+'人同行');
    text('#j-benefit',party===1?'自己许愿，也能再请一位朋友。':'各自许愿，彼此保密，还能互留祝福。');
    text('#j-rule',(party===1?'自己写下愿望，到期免费开封。':'各自写下愿望，同一天免费开封。')+'封存后连自己也不能提前查看或修改。');
    const date=$('unlock-date').value;
    text('[data-date]',date?date.replaceAll('-','.'): '待核对');text('[data-year]',date.slice(0,4)||'…');
    const usual=date===terms.unlock_date_default;
    text('#j-headline',usual?'这份礼物，明年再拆。':'这份礼物，到期再拆。');text('#j-when',usual?'明年':'到期时');
  }
  $('j-date').onclick=()=>{if(terms)dialog($('j-calendar'));};
  $('j-show-terms').onclick=()=>dialog($('j-terms'));
  $('j-confirm').onclick=()=>{
    if(!tier||$('j-confirm').disabled)return;
    if(!$('unlock-date').value || !$('unlock-date').checkValidity()){dialog($('j-calendar'));$('unlock-date').reportValidity();return;}
    $('agree-terms').checked=false;subpage('order');
  };
  $('j-back-order').onclick=$('j-edit-order').onclick=()=>{if(!$('checkout-controls').disabled){$('agree-terms').checked=false;subpage('front');}};
  $('unlock-date').addEventListener('change',redraw);
  function orderNotice(value){
    const notice=$('j-order-notice');notice.textContent=value;notice.hidden=!value;
  }
  function payment(box,checked,goOrders){
    const pending=!['PAID','REFUNDED','CLOSED'].includes(checked.pay_status);
    const recovery=checked.pay_status==='RECOVERY';
    const title=pending?'支付结果':checked.pay_status==='PAID'?'付款已确认':'原单状态';
    const headline=recovery?'先核对原结账记录。':checked.pay_status==='ANOMALY_REVIEW'?'这笔付款需要核实。':pending?'正在确认这笔付款。':checked.pay_status==='PAID'?'这份礼物，已准备好。':'已查到这笔原单。';
    const el=document.createElement('article');el.className='j-screen additional status';
    if(pending)el.dataset.jPage='29';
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
      toggle.textContent='原单编号 '+(ref.length>14?ref.slice(0,2)+'…'+ref.slice(-8):ref);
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
      orderDetail.replaceChildren(document.createTextNode(summary),disclosure);
      const orders=document.createElement('button');orders.className='primary';orders.type='button';
      orders.innerHTML='回到我的订单<i data-icon="arrow" aria-hidden="true"></i>';
      orders.onclick=goOrders;footer.append(orders);
    }
    let first=recovery||!pending;
    for(const n of Array.from(box.children)){
      if(n.tagName==='BUTTON'){
        n.className=first?'primary':'secondary';first=false;
        if(pending){
          n.insertAdjacentHTML('beforeend','<i data-icon="right" aria-hidden="true"></i>');secondary.append(n);
        }else footer.append(n);
      }else if(n.tagName!=='P'){n.classList.remove('banner');msg.append(n);}
    }
    if(pending&&secondary.children.length)footer.append(secondary);
    box.replaceChildren(el);subpage('result');
    const heading=item('h2');heading.tabIndex=-1;heading.focus({preventScroll:true});window.scrollTo(0,0);
  }
  return {reset,quote,redraw,payment,dismiss,subpage,orderNotice};
})();
