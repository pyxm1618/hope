'use strict';
// Approved folio layouts. This module receives presentation values and callbacks;
// it owns no permission, network request, payment, consent or audience selection.
window.HopeFolio=(()=>{
 const $=id=>document.getElementById(id),e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const art=name=>'<i class="ff-art" data-art="'+name+'" aria-hidden="true"></i>';
 const bar=(right='',warm=false)=>window.HopeControls.bar('ff-bar'+(warm?' warm':''),'',e(right));
 const shortDate=d=>(d||'').slice(0,10).replace(/-/g,'.');
 const longDate=d=>{const m=String(d||'').match(/^(\d{4})-(\d{2})-(\d{2})$/);return m?m[1]+' 年 '+Number(m[2])+' 月 '+Number(m[3])+' 日':'';};
 // Dates in receipts are Beijing calendar dates, not the viewer's local
 // timezone. Relative copy is only used when the actual calendar relation
 // holds; the signed opening date itself is never recomputed.
 const chinaDateFormatter=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
 const chinaDate=value=>{const d=new Date(value);return value!=null&&Number.isFinite(+d)?chinaDateFormatter.format(d):'';};
 const today=()=>chinaDate(Date.now());
 const nextYear=date=>/^\d{4}-\d{2}-\d{2}$/.test(date||'')&&Number(date.slice(0,4))===Number(today().slice(0,4))+1;
 const anniversary=(earlier,later)=>/^\d{4}-\d{2}-\d{2}$/.test(earlier||'')&&/^\d{4}-\d{2}-\d{2}$/.test(later||'')&&
   Number(later.slice(0,4))-Number(earlier.slice(0,4))===1&&earlier.slice(4)===later.slice(4);
 const nextAnniversary=date=>anniversary(today(),date);
 // The invitation number already comes from the authorized response. It
 // disambiguates an actual repeated recipient/signature, not a UI counter,
 // seat number or sealed-note id; unique labels keep their original style.
 function inviteReferences(rows,name){
   const counts=new Map();
   for(const row of rows){const label=name(row);counts.set(label,(counts.get(label)||0)+1);}
   return row=>counts.get(name(row))>1&&Number.isSafeInteger(row.invite_id)&&row.invite_id>0?'邀请 #'+row.invite_id:'';
 }
 // Before opening day the service deliberately returns zero unread
 // letters. Only an unlocked record without a personal wish can use
 // the actual unread/total counts as its own opening progress.
 function letterProgress(item){
   const total=item.received_notes_count,unread=item.unread_letters;
   if(!item.is_unlocked||item.sealed_wish_id||!Number.isSafeInteger(total)||total<=0||
      !Number.isSafeInteger(unread)||unread<0||unread>total)return null;
   return unread===total?'first':unread===0?'read':'remaining';
 }
 const previousYear=date=>!!date&&Number(today().slice(0,4))-Number(date.slice(0,4))===1;
 const dates=(due,open)=>'<p class="ff-dates"><time>'+e(due)+'</time> 前领取并锁上礼盒<br><time>'+e(shortDate(open))+'</time> 拆礼物</p>';
 const block=(t,html)=>'<section class="ff-block"><h3>'+e(t)+'</h3>'+html+'</section>';
 // Decode only generic illustrations. No identity, private URL or personalized art is ever prefetched.
 const artBase=new URL('assets/folio/',document.currentScript.src);
 const primed=new Map();
 function warm(name){
   if(!primed.has(name)){
    const i=new Image();i.src=(window.HopePublicAsset||((url)=>url))(new URL(name+'.webp',artBase).href);
    const pending=i.decode?i.decode():new Promise((ok,no)=>{i.onload=ok;i.onerror=no;if(i.complete&&i.naturalWidth)ok();});
    const result=pending.then(()=>i,()=>{primed.delete(name);return null;});primed.set(name,result);
   }
   return primed.get(name);
 }
 function prime(names){return Promise.all(names.map(warm));}
 function prepareArt(name,node){
   if(!node||node.dataset.artStatus==='ready')return Promise.resolve(true);
   node.dataset.artStatus='loading';
   return warm(name).then(async decoded=>{
    if(!node.isConnected)return false;
    if(!decoded){node.dataset.artStatus='unavailable';return false;}
    let image=decoded;
    // Use the actual decoded element for paint, not a second CSS request.
    if(image.parentElement&&image.parentElement!==node){
     image=image.cloneNode(false);try{await image.decode();}catch(_){if(node.isConnected)node.dataset.artStatus='unavailable';return false;}
    }
    if(!node.isConnected)return false;
    image.alt='';image.className='folio-decoded-art';image.setAttribute('aria-hidden','true');
    node.append(image);node.dataset.artStatus='ready';return true;
   });
 }
 // Request only the current illustration and the very likely immediate
 // next one. The purchase module warms the first adjacent choice explicitly.
 const byPage={'17':['family']};
 function prepare(id){return prime(byPage[id]||[]);}

 let generation=0;
 async function form(id,title,fields,primary,note='',opt={}){
  prepare(id);const seq=++generation,dlg=$('input-sheet'),form=$('sheet-form'),titleNode=$('sheet-title');
  const promise=window.HopeMobile.form(title,fields,primary,note,opt.commit||null,{onBack:opt.onBack});
  dlg.dataset.design=id;dlg.classList.add('ff-dialog');
  const head=document.createElement('div');head.className='ff-lead';head.innerHTML=bar(opt.side||'')+(opt.lead||'');
  form.insertBefore(head,titleNode);
  const upper=document.createElement('div');upper.className='ff-upper';if(opt.upper)upper.innerHTML=opt.upper;titleNode.after(upper);
  const after=document.createElement('div');after.className='ff-after';if(opt.after)after.innerHTML=opt.after;$('sheet-fields').after(after);
  const cancel=$('sheet-cancel');cancel.textContent=opt.back||'返回';const controls=form.lastElementChild;
  const restore=id==='36'?window.HopeControls.sheetBack(head,cancel,opt.back):null;
  const inputs=[...$('sheet-fields').querySelectorAll('input, textarea')];
  for(const input of inputs){if(input.dataset.codepointMax){
    const counter=document.createElement('small');counter.className='ff-count';const report=()=>{counter.textContent=window.HopeText.size(input.value)+' / '+input.dataset.codepointMax+' 字'};report();
    input.addEventListener('input',report);input.after(counter);
  }}
  if(id==='36'){
    const radios=inputs.filter(input=>input.type==='radio'),go=$('sheet-submit');
    const sync=()=>{go.disabled=!radios.some(input=>input.checked);};sync();radios.forEach(input=>input.addEventListener('change',sync));
  }
  if(opt.optional&&inputs[opt.optional.index]){
    const label=inputs[opt.optional.index].closest('label'),details=document.createElement('details'),summary=document.createElement('summary');
    summary.textContent=opt.optional.label;details.append(summary);label.before(details);details.append(label);details.open=!!inputs[opt.optional.index].value;
  }
  if(opt.secondary){const extras=document.createElement('div');extras.className='ff-extras';for(const [s,fn] of opt.secondary){const b=document.createElement('button');
    b.type='button';b.textContent=s;b.onclick=()=>{cancel.click();fn()};extras.append(b);}after.append(extras);}
  // Ready actions remain in the normal flow below long letters. Do not cover inputs while the keyboard is open.
  dlg.scrollTop=0;
  try{return await promise}finally{if(restore){restore();controls.prepend(cancel);}head.remove();upper.remove();after.remove();if(seq===generation){delete dlg.dataset.design;dlg.classList.remove('ff-dialog');cancel.textContent='取消';}}
 }
 function lock(date){
  const url=(window.HopePublicAsset||((url)=>url))(new URL('../visual-c/gift-closed.webp',artBase).href);
  // The same generic empty-date gift shape as the album, drawn immediately
  // in DOM. The full WebP replaces it only after decoding; CSP remains self-only.
  const draft='<svg class="ff-lock-draft" viewBox="0 0 260 247" aria-hidden="true"><path fill="#dbbd9c" d="M9 112 249 94 254 192 232 238 13 231Z"/><path fill="#efdbc1" d="M10 125 235 143 231 235 14 228Z"/><path fill="#d2b394" d="m235 140 20-35-2 86-22 45Z"/><path fill="#f7e9d6" d="m4 103 36-49 214 10 5 33-25 49L4 133Z"/><path fill="#e7cfaf" d="m4 103 230 10 25-46-3 40-23 42L4 135Z"/><path fill="#8c152a" d="m121 76 29 4-9 157-33-2 1-126Z"/><path fill="#ad2336" d="M3 185c24-41 17-94 112-115l11 8C56 89 66 139 45 198l-16-24Z"/><path fill="#8a0d21" d="M220 151c-15-37-22-56-76-76l-2 4c27 24 37 41 54 74l5-16Z"/><path fill="#9e1a32" d="M125 73C76 76 24 63 38 30 49 3 80-4 96 8s20 24 36 55Zm18-9c23-5 46-38 74-27 16 5 33 35 19 49-22 20-64-3-92-6Z"/><path fill="#660b1b" d="M42 33c22-18 39 21 76 32-37 0-80 7-76-32Zm116 43c24-9 52-20 70-13 20 8-2 38-70 13Z"/><path fill="#b32e40" d="M42 29c21-33 44-28 61-9l22 39C90 29 72 3 42 29Zm117 38c17-14 49-33 66-23l12 23c-20-12-51-2-78 8Z"/><path fill="#4c4b20" d="m140 62 60-59 4 2-61 61Z"/><path fill="none" stroke="#8c813e" stroke-width="3" stroke-linecap="round" d="m148 54 18-40m-8 30 18-35m-4 21 15-26m-10 24 25-12m-41 31 27-12m-17 2 36-15m-53 31 28-12"/><path fill="#a62232" d="M121 51q13-11 25 1l-2 31q-12 6-23 0-7-10 0-32Z"/><circle cx="160" cy="64" r="8" fill="#970d1c"/><circle cx="170" cy="56" r="7" fill="#ae2934"/><path fill="none" stroke="#a36c36" stroke-width="6" d="M109 160v-17c0-22 35-24 35 0v17"/><path fill="none" stroke="#eac38a" stroke-width="3.3" d="M110 157v-14c0-21 32-21 32 0v14"/><rect x="81" y="153" width="87" height="41" rx="14" fill="#af7b45"/><rect x="84" y="155" width="81" height="36" rx="13" fill="#e7b779"/><rect x="87" y="158" width="75" height="30" rx="11" fill="#f4dec1"/></svg>';
  return '<div class="ff-lock ff-lock-complete" data-art-status="loading" role="img" aria-label="礼盒，开封日 '+e(shortDate(date))+'">'+draft+'<img alt="" aria-hidden="true" width="670" height="637" src="'+e(url)+'"><time datetime="'+e(date)+'">'+e(shortDate(date))+'</time></div>';
 }
 function action(label,callback,major=false){
  return window.HopeControls.button(label,callback,major?'ff-main':'ff-link');
 }
 function surface(id,html,buttons=[]){

  prepare(id);const page=document.createElement('article');page.className='j-screen ff-surface';page.dataset.design=id;const pageId={'15':'06','27':'21','28':'23','29':'07','30':'08','31':'08','32':'08','33':'24'}[id];if(pageId)page.dataset.jPage=pageId;page.innerHTML=html;
  for(const lock of page.querySelectorAll('.ff-lock-complete')){
    const img=lock.querySelector('img');
    img.decode().then(()=>{lock.dataset.artStatus='ready'},()=>{lock.dataset.artStatus='unavailable'});
  }
  const foot=document.createElement('footer');foot.className='ff-actions';foot.append(...buttons.filter(Boolean));page.append(foot);return page;
 }
 async function reminder(item,controls){
  if(!controls.valid())return;
  const d=document.createElement('dialog');d.className='ff-remind';d.dataset.design='16';d.setAttribute('aria-labelledby','ff-remind-title');document.body.append(d);
  const valid=()=>controls.valid()&&d.isConnected;
  const stop=()=>{observer.disconnect();clearInterval(ticker);phone=code=askedFor='';window.HopeMobile.closeDialog(d);d.replaceChildren();d.remove();};
  const guard=()=>{if(!valid()){stop();return false}return true};
  const observer=new MutationObserver(()=>{if(!controls.valid())stop();if(!d.isConnected)observer.disconnect()});
  observer.observe(document.getElementById('page-views'),{subtree:true,attributes:true,attributeFilter:['hidden']});
  let sms=null,phone='',code='',askedFor='',expanded=false,busy=false,wx=null,info='',until=0,ticker=0,smsClosed=false;
  const activeSms=['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY'],knownSms=[...activeSms,'NOT_SUBSCRIBED','CANCELLED','FAILED','FAILED_FINAL','SENT'];
  const smsLabel={ACTIVE:'已开启',SENDING:'发送中',UNKNOWN_PENDING_QUERY:'发送结果待确认',SENT:'已发送',FAILED:'发送失败',FAILED_FINAL:'发送结果未确认',CANCELLED:'已取消',NOT_SUBSCRIBED:''};
  const left=()=>Math.max(0,Math.ceil((until-Date.now())/1000));
  const cooldown=seconds=>{until=Date.now()+1000*Math.max(0,Math.min(60,seconds));};
  const syncGet=()=>{const get=d.querySelector('.ff-code-get');if(!get)return;const remaining=left();
    get.disabled=busy||remaining>0;get.textContent=remaining?remaining+' 秒后重发':askedFor===phone&&phone?'重新获取验证码':'获取验证码';};
  const resetFields=()=>{phone=code=askedFor='';expanded=false;};
  // If the mutation reply is ambiguous, only the authenticated, order-bound
  // status read can resolve it. A failed read leaves a recheck action, not a
  // fabricated success or another automatic mutation.
  async function checkSms(){sms=null;try{const status=await controls.smsStatus();if(valid())sms=status;}catch(err){if(err?.name==='StalePage')throw err;}return knownSms.includes(sms);}
  async function cancelSms(){
   try{const receipt=await controls.cancelSms();if(!valid())return;
     if(receipt?.cancelled===true){sms='CANCELLED';info='已取消短信提醒。';return;}
     info='本次未取消短信提醒。';
   }catch(err){if(err?.name==='StalePage')throw err;info='取消结果尚未确认。';}
   if(await checkSms())info+=' 当前状态：'+(smsLabel[sms]||'未开启')+'。';
   else info+=' 请重新核对短信状态。';
  }
  async function requestCode(){
   if(left()>0)return;
   const number=phone,previous=askedFor;askedFor='';code='';
   try{
     const receipt=await controls.request(number);if(!valid())return;
     askedFor=number;cooldown(60);
     info=receipt?.delivery_status==='UNKNOWN'?'渠道尚未确认发送。如已收到，请输入最新验证码；不会自动重发。':
       receipt?.delivery_status==='SENT'?'验证码已发送，请查看短信。':'发送结果尚未确认。如已收到，请输入最新验证码。';
   }catch(err){
     if(!valid()||err?.name==='StalePage')throw err;
     if(err?.reason==='SMS_COOLDOWN'){askedFor=previous===number?number:'';cooldown(err.retryAfter||60);info='请等待倒计时结束后重发；没有确认本次发送成功。';}
     else if(err?.reason==='SMS_OPEN_NOW'){resetFields();smsClosed=true;info='已到开封日，可直接打开礼物，不用开启短信提醒。';}
     else if(err?.reason==='SMS_UNAVAILABLE'||(err?.status&&err.status<500)){askedFor=previous===number?number:'';info=err.message;}
     else{askedFor=number;cooldown(60);info='未确认验证码是否发出。如已收到，请手动输入最新一条短信的验证码；不会自动重发。';}
   }
  }
  async function saveSms(){
   try{
     const receipt=await controls.save(phone,code);if(!valid())return;
     if(receipt?.status==='ACTIVE'){sms='ACTIVE';resetFields();info='已开启短信提醒。';return;}
     info='订阅结果尚未确认。';
   }catch(err){
     if(!valid()||err?.name==='StalePage')throw err;
     if(err?.reason==='SMS_CODE_LOCKED'){askedFor=code='';info='验证码未通过，原码已不能使用。请手动获取新码。';return;}
     if(err?.status===400&&err?.reason!=='SMS_OPEN_NOW'){info='验证码未通过。请核对最新短信；如果已经过期，请重新获取验证码。';return;}
     if(err?.reason==='SMS_OPEN_NOW')smsClosed=true;
     info=err?.reason==='SMS_OPEN_NOW'?'已到开封日，可直接打开礼物。':'短信提醒设置结果未确认。';
   }
   // An accepted OTP or concurrently sent reminder may already have
   // committed. Never re-submit or re-send it merely because the reply was lost.
   resetFields();
   if(await checkSms())info+=' 当前状态：'+(smsLabel[sms]||'未开启')+'。';
   else info+=' 请重新核对短信状态。';
  }
  const sync=async task=>{if(busy||!guard())return;busy=true;info='';draw();try{await task()}catch(err){if(valid())info=err.message||'状态尚未确认，请稍后核对。'}finally{busy=false;if(guard())draw();}};
  d.oncancel=event=>{event.preventDefault();if(!busy)d.querySelector('.ui-back')?.click()};
  function draw(){
   d.replaceChildren();const enabled=wx?.status==='ACTIVE', smsOn=activeSms.includes(sms);
   // Subscription consent is not evidence that the channel is currently
   // eligible. Following is relevant only for ordinary service templates.
   const wxOnce=wx?.mode==='one_time',wxAvailable=wx?.available===true;
   const wxReady=wxAvailable&&(wxOnce||wx.following===true);
   const wxLabel=enabled?(wxReady?'已开启':'已记录选择'):'';
   const wxMessage=enabled?(wxReady?'开封当天，服务号会提醒你一次。':'目前无法确认能否发送。请保存下方二维码，也可选择短信提醒。'):
     !wx?'微信提醒未核实，请重新打开设置核对。':!wxAvailable?'微信提醒暂未开放。请保存下方二维码，也可选择短信提醒。':
     wxOnce?'无需关注，开封当天由服务号提醒。':'关注服务号并开启后，开封当天会收到提醒。';
   d.innerHTML='<i class="ff-handle" aria-hidden="true"></i><h2 id="ff-remind-title">'+(nextYear(item.unlock_date)?'明年，提醒我拆礼物':'开封日，提醒我拆礼物')+'</h2><p class="ff-remind-date">'+e(longDate(item.unlock_date))+'</p>'+
     '<section><h3>微信提醒 <small>'+e(wxLabel)+'</small></h3><p>'+e(wxMessage)+'</p></section>'+
     '<section><h3>短信提醒 <small>'+e(smsLabel[sms]??'暂未核实')+'</small></h3><p>仅用于验证和本单开封提醒。<a href="/h5/privacy" data-legal>隐私政策</a></p></section>';
   const [wechat,sm]=d.querySelectorAll('section');wechat.className='ff-remind-wx';sm.className='ff-remind-sms';
   if(expanded&&enabled){if(wxReady)wechat.classList.add('ff-compact');}else if(wx&&(enabled||wxAvailable))wechat.append(action(enabled?'取消微信提醒':'开启微信提醒',()=>sync(async()=>{
     await controls.wechat();if(!valid())return;
     // The mutation may have committed even when the subsequent lookup
     // fails. Never retain a previously healthy badge after that failure.
     wx=null;const latest=await controls.state();if(valid())wx=latest;
   }),!enabled));
   if(smsOn)sm.append(action('取消短信提醒',()=>sync(cancelSms)));
   else if(!knownSms.includes(sms))sm.append(action('重新核对短信状态',()=>sync(async()=>{sms=await controls.smsStatus();})));
   else if(['SENT','FAILED','FAILED_FINAL'].includes(sms)){/* Terminal delivery status is not an invitation to re-send. */}
   else if(smsClosed){/* Already open: no more verification or subscription. */}
   else if(!expanded){const open=action('开启短信提醒',()=>{expanded=true;draw();d.querySelector('[type=tel]')?.focus()});open.classList.add('ff-outline');sm.append(open);}
   else{
     const fields=document.createElement('form');fields.className='ff-remind-sms-form';fields.innerHTML='<label>手机号<input type="tel" inputmode="tel" required pattern="1[3-9][0-9]{9}" maxlength="11" autocomplete="tel-national"></label><div class="ff-code-row"><label>验证码<input type="text" inputmode="numeric" required pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code"></label></div>';
     const [pn,cd]=fields.querySelectorAll('input');pn.value=phone;cd.value=code;pn.oninput=()=>{phone=pn.value;askedFor="";code="";cd.value="";syncGet();};cd.oninput=()=>{code=cd.value};
     const get=action('获取验证码',()=>{if(pn.reportValidity()&&left()===0)sync(requestCode);});get.classList.add('ff-code-get');fields.querySelector('.ff-code-row').append(get);
     const confirm=action('开启短信提醒',()=>{if(!fields.reportValidity())return;if(askedFor!==phone){info='请先为这个号码获取验证码。';draw();return;}sync(saveSms);},true);
     fields.onsubmit=evt=>{evt.preventDefault();confirm.click()};fields.append(confirm);sm.append(fields);
   }
   if(info){const status=document.createElement('p');status.setAttribute('role','status');status.textContent=info;d.append(status);}
   const wxIcon='<path fill="currentColor" d="M15 5C7 5 2 10 2 16c0 4 2 7 6 9l-1 5 6-3c1 .2 2 .3 3 .3C11 19 18 11 28 11 26 7 21 5 15 5Z"/><path fill="currentColor" d="M27 13c-6 0-11 4-11 10s5 10 11 10l3-.4 5 2-1-4c3-2 5-4 5-8 0-6-5-10-12-10Z"/><g fill="#901326"><circle cx="10" cy="13" r="1.6"/><circle cx="19" cy="13" r="1.6"/><circle cx="24" cy="20" r="1.4"/><circle cx="31" cy="20" r="1.4"/></g>';
   const smsIcon='<path d="M11 5h18a8 8 0 0 1 8 8v10a8 8 0 0 1-8 8H17l-8 5v-6a8 8 0 0 1-6-7V13a8 8 0 0 1 8-8Z" stroke="currentColor" stroke-width="2.5" fill="none"/><g fill="currentColor"><circle cx="13" cy="18" r="2"/><circle cx="20" cy="18" r="2"/><circle cx="27" cy="18" r="2"/></g>';
   for(const [section,icon] of [[wechat,wxIcon],[sm,smsIcon]]){
     section.querySelector(':scope > button')?.insertAdjacentHTML('afterbegin','<svg aria-hidden="true" viewBox="0 0 40 40">'+icon+'</svg>');
   }
   d.insertAdjacentHTML('beforeend','<div class="return-slip"><div class="return-rule" aria-hidden="true">✦</div>'+
     '<strong>记得截图保存二维码，方便找回</strong><div class="return-scene"><img alt="时光存折回访二维码"></div></div>');
   const codeImage=d.querySelector('.return-scene img');
   const loadCode=()=>{
     codeImage.hidden=false;
     codeImage.src='/api/hope/cards/qr.png?kind=return_entry';
   };
   codeImage.onerror=()=>{
     codeImage.hidden=true;
     const retry=action('重新加载二维码',()=>{retry.remove();loadCode();});
     codeImage.after(retry);
   };
   loadCode();
   d.insertAdjacentHTML('afterbegin',bar());
   window.HopeControls.back(d.querySelector('header'),()=>{if(expanded){expanded=false;phone=code=askedFor='';info='';draw()}else stop()},expanded?'暂不开启短信':enabled||smsOn?'完成':'暂不设置');
   syncGet();if(busy)for(const b of d.querySelectorAll('button,input'))b.disabled=true;
  }
  const [w,sub]=await Promise.allSettled([controls.state(),controls.smsStatus()]);
  if(w.status==='fulfilled')wx=w.value;else info='暂时未能核实微信提醒。';
  if(sub.status==='fulfilled')sms=sub.value;
  if(!guard())return;draw();window.HopeMobile.openDialog(d);ticker=setInterval(()=>{if(!guard()){clearInterval(ticker);return;}syncGet();},250);
 }
 return {e,bar,art,shortDate,longDate,chinaDate,today,nextYear,anniversary,nextAnniversary,previousYear,inviteReferences,letterProgress,dates,block,form,lock,action,surface,reminder,prime,prepareArt};
})();
