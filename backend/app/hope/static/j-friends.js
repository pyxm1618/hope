'use strict';
window.HopeJFriends=(()=>{
  const e=(v='')=>String(v??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
  const icon=n=>'<i data-icon="'+n+'" aria-hidden="true"></i>';
  const ornament=t=>'<div class="ornament">'+e(t)+'</div>';
  const explain=t=>'<p class="explain">'+(Array.isArray(t)?t.map(e).join('<br>'):e(t))+'</p>';
  const seam='<div class="seam">'+icon('floret')+'</div>';
  function button(text, action, css='', mark=''){
    const b=window.HopeControls.button(text,action,css);
    if(mark)b.insertAdjacentHTML('beforeend',icon(mark));return b;
  }
  function status(target,heading,label,message,reason,main,alt){
    const page=document.createElement('article');
    page.className='j-screen additional j-friends status';
    page.dataset.jPage='13';
    const top=document.createElement('header');top.className='bar';
    const back=button('返回',alt[1],'back');
    back.insertAdjacentHTML('afterbegin',icon('back'));
    top.append(back);
    top.insertAdjacentHTML('beforeend','<h2>'+e(heading)+'</h2><span></span>');
    page.append(top);
    page.insertAdjacentHTML('beforeend','<div class="paper">'+ornament(label)+'<div class="impression">'+icon('mail')+'</div><h3>'+e(message)+'</h3>'+explain(reason)+seam+'</div>');
    const footer=document.createElement('footer');footer.className='actions';
    footer.append(button(...main,'primary','arrow'),button(...alt,'secondary','right'));
    page.append(footer);
    window.HopeControls.masthead(page);
    target.replaceChildren(page);target.hidden=false;
  }
  function invite({target,info,claim,studio,home,checkout,help}){
    if(info.status==='PAIR_UNAVAILABLE'){
      return status(target,'这份邀请','已领取','这份邀请不能一起锁上了。',info.reason,
        ['本笔求助与进度',help],['查看我的草稿',studio]);
    }
    if(['CLAIMABLE','EXPIRED'].includes(info.status)){
      return window.HopeGiftArt.arrival({target,info,claim,home,checkout});
    }
    return status(target,'一份邀请',info.sender_display_name?'来自'+info.sender_display_name:'私人邀请',
      '这份邀请目前无法领取。',info.reason,['查看历史记录',home],['自己另许一个愿',checkout]);
  }
  function sentItem(s,inviteRef=''){
    return '<div class="hg-who'+(s.display_label.length>5?' hg-long':'')+'"><h4>'+e(s.display_label)+'</h4>'+
      (inviteRef?'<small>'+e(inviteRef)+'</small>':'')+
      (s.buyer_private_memo?'<details class="fb-memo"><summary>我的备注</summary>'+explain(s.buyer_private_memo)+'</details>':'')+
      '</div><div class="hg-controls"><strong class="fb-status">'+(s.is_used?'<i aria-hidden="true">✓</i>':'')+e(s.usage_status)+'</strong></div>';
  }
  const inviteMeta=(info,sender,recipient)=>({
    inviteId:info.invite_id,recipient:recipient||info.recipient_label,sender:sender||info.sender_display_name,
    claimDays:info.claim_write_days,deadline:info.write_deadline_at,unlockDate:info.unlock_date
  });
  return {inviteMeta,invite,sentItem};
})();
