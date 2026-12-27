'use strict';
// Approved folio layouts. This module receives presentation values and callbacks;
// it owns no permission, network request, payment, consent or audience selection.
window.HopeFolio=(()=>{
 const $=id=>document.getElementById(id),e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const art=name=>'<i class="ff-art" data-art="'+name+'" aria-hidden="true"></i>';
 const bar=(right='',warm=false)=>'<header class="ff-bar'+(warm?' warm':'')+'"><strong><i class="folio-mark" aria-hidden="true"></i>时光存折</strong><span>'+e(right)+'</span></header>';
 const shortDate=d=>(d||'').slice(0,10).replace(/-/g,'.');
 const longDate=d=>{const m=String(d||'').match(/^(\d{4})-(\d{2})-(\d{2})$/);return m?m[1]+' 年 '+Number(m[2])+' 月 '+Number(m[3])+' 日':'';};
 const dates=(due,open)=>'<p class="ff-dates"><time>'+e(due)+'</time> 前领取并锁上礼盒<br><time>'+e(shortDate(open))+'</time> 拆礼物</p>';
 const block=(t,html)=>'<section class="ff-block"><h3>'+e(t)+'</h3>'+html+'</section>';
 // Decode only generic illustrations. No identity, private URL or personalized art is ever prefetched.
 const artBase=new URL('assets/folio/',document.currentScript.src);
 const primed=new Map();
 function warm(name){
   if(!primed.has(name)){
    const i=new Image();i.src=new URL(name+'.webp',artBase).href;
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
  const promise=window.HopeMobile.form(title,fields,primary,note,opt.commit||null);
  dlg.dataset.design=id;dlg.classList.add('ff-dialog');
  const head=document.createElement('div');head.className='ff-lead';head.innerHTML=bar(opt.side||'')+(opt.lead||'');
  form.insertBefore(head,titleNode);
  const upper=document.createElement('div');upper.className='ff-upper';if(opt.upper)upper.innerHTML=opt.upper;titleNode.after(upper);
  const after=document.createElement('div');after.className='ff-after';if(opt.after)after.innerHTML=opt.after;$('sheet-fields').after(after);
  const cancel=$('sheet-cancel');cancel.textContent=opt.back||'返回';const controls=form.lastElementChild;
  const inputs=[...$('sheet-fields').querySelectorAll('input, textarea')];
  for(const input of inputs){if(input.maxLength>0&&['textarea','text'].includes(input.type)){
    const counter=document.createElement('small');counter.className='ff-count';const report=()=>{counter.textContent=input.value.length+' / '+input.maxLength+' 字'};report();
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
  try{return await promise}finally{head.remove();upper.remove();after.remove();if(seq===generation){delete dlg.dataset.design;dlg.classList.remove('ff-dialog');cancel.textContent='取消';}}
 }
 function lock(date){
  const url=new URL('../visual-c/gift-closed.webp',artBase).href;
  // The same generic empty-date gift shape as the album, drawn immediately
  // in DOM. The full WebP replaces it only after decoding; CSP remains self-only.
  const draft='<svg class="ff-lock-draft" viewBox="0 0 260 247" aria-hidden="true"><path fill="#dbbd9c" d="M9 112 249 94 254 192 232 238 13 231Z"/><path fill="#efdbc1" d="M10 125 235 143 231 235 14 228Z"/><path fill="#d2b394" d="m235 140 20-35-2 86-22 45Z"/><path fill="#f7e9d6" d="m4 103 36-49 214 10 5 33-25 49L4 133Z"/><path fill="#e7cfaf" d="m4 103 230 10 25-46-3 40-23 42L4 135Z"/><path fill="#8c152a" d="m121 76 29 4-9 157-33-2 1-126Z"/><path fill="#ad2336" d="M3 185c24-41 17-94 112-115l11 8C56 89 66 139 45 198l-16-24Z"/><path fill="#8a0d21" d="M220 151c-15-37-22-56-76-76l-2 4c27 24 37 41 54 74l5-16Z"/><path fill="#9e1a32" d="M125 73C76 76 24 63 38 30 49 3 80-4 96 8s20 24 36 55Zm18-9c23-5 46-38 74-27 16 5 33 35 19 49-22 20-64-3-92-6Z"/><path fill="#660b1b" d="M42 33c22-18 39 21 76 32-37 0-80 7-76-32Zm116 43c24-9 52-20 70-13 20 8-2 38-70 13Z"/><path fill="#b32e40" d="M42 29c21-33 44-28 61-9l22 39C90 29 72 3 42 29Zm117 38c17-14 49-33 66-23l12 23c-20-12-51-2-78 8Z"/><path fill="#4c4b20" d="m140 62 60-59 4 2-61 61Z"/><path fill="none" stroke="#8c813e" stroke-width="3" stroke-linecap="round" d="m148 54 18-40m-8 30 18-35m-4 21 15-26m-10 24 25-12m-41 31 27-12m-17 2 36-15m-53 31 28-12"/><path fill="#a62232" d="M121 51q13-11 25 1l-2 31q-12 6-23 0-7-10 0-32Z"/><circle cx="160" cy="64" r="8" fill="#970d1c"/><circle cx="170" cy="56" r="7" fill="#ae2934"/><path fill="none" stroke="#a36c36" stroke-width="6" d="M109 160v-17c0-22 35-24 35 0v17"/><path fill="none" stroke="#eac38a" stroke-width="3.3" d="M110 157v-14c0-21 32-21 32 0v14"/><rect x="81" y="153" width="87" height="41" rx="14" fill="#af7b45"/><rect x="84" y="155" width="81" height="36" rx="13" fill="#e7b779"/><rect x="87" y="158" width="75" height="30" rx="11" fill="#f4dec1"/></svg>';
  return '<div class="ff-lock ff-lock-complete" data-art-status="loading" role="img" aria-label="礼盒，开封日 '+e(shortDate(date))+'">'+draft+'<img alt="" aria-hidden="true" width="670" height="637" src="'+e(url)+'"><time datetime="'+e(date)+'">'+e(shortDate(date))+'</time></div>';
 }
 function action(label,callback,major=false){
  const b=document.createElement('button');b.type='button';b.className=major?'ff-main':'ff-link';b.textContent=label;b.onclick=callback;return b;
 }
 function surface(id,html,buttons=[]){
  prepare(id);const page=document.createElement('article');page.className='j-screen ff-surface';page.dataset.design=id;const legacy={'15':'06','27':'21','28':'23','29':'07','30':'08','31':'08','32':'08','33':'24'}[id];if(legacy)page.dataset.jPage=legacy;page.innerHTML=html;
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
  const stop=()=>{observer.disconnect();window.HopeMobile.closeDialog(d);d.remove();};
  const guard=()=>{if(!valid()){stop();return false}return true};
  const observer=new MutationObserver(()=>{if(!controls.valid())stop();if(!d.isConnected)observer.disconnect()});
  observer.observe(document.getElementById('page-views'),{subtree:true,attributes:true,attributeFilter:['hidden']});
  let sms=null,phone='',code='',askedFor='',expanded=false,busy=false,wx=null,info='';
  const sync=async task=>{if(busy||!guard())return;busy=true;info='';draw();try{await task()}catch(err){if(valid())info=err.message||'状态尚未确认，请稍后核对。'}finally{busy=false;if(guard())draw();}};
  d.oncancel=event=>{event.preventDefault();if(!busy)stop()};
  function draw(){
   d.replaceChildren();const enabled=wx?.status==='ACTIVE', smsOn=['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY'].includes(sms);
   const available=wx?.available===true,once=wx?.mode==='one_time';
   const verified=enabled&&available&&(once||wx.following===true);
   const wxCopy=enabled?(verified?'拆礼物当天提醒一次。':'已记录选择，暂时无法确认能否发送。'):
     !available?'微信提醒未核实或暂未开放。':once?'无需关注，确认一次即可。':'服务号通知，须关注并单独同意。';
   d.innerHTML='<i class="ff-handle" aria-hidden="true"></i><h2 id="ff-remind-title">明年，提醒我拆礼物</h2><p class="ff-remind-date">'+e(longDate(item.unlock_date))+'</p>'+
     '<section><h3>微信提醒 <small>'+e(verified?'已开启':'')+'</small></h3><p>'+e(wxCopy)+'</p></section>'+
     '<section><h3>短信提醒 <small>'+e(({ACTIVE:'已开启',SENDING:'发送中',UNKNOWN_PENDING_QUERY:'发送结果待确认',SENT:'已发送',FAILED:'发送失败',CANCELLED:'已取消',NOT_SUBSCRIBED:''})[sms]??'暂未核实')+'</small></h3><p>'+(expanded||smsOn?'仅在拆礼物当天发一条短信。':'也可以多留一份提醒。')+'</p></section>';
   const [wechat,sm]=d.querySelectorAll('section');wechat.className='ff-remind-wx';sm.className='ff-remind-sms';
   if(expanded&&verified){wechat.classList.add('ff-compact');}else if(enabled||available)wechat.append(action(enabled?'取消微信提醒':'开启微信提醒',()=>sync(async()=>{await controls.wechat();wx=null;if(valid())wx=await controls.state()}),!enabled));
   if(smsOn)sm.append(action('取消短信提醒',()=>sync(async()=>{
     const receipt=await controls.cancelSms();
     sms=null;
     sms=receipt?.cancelled===true?'CANCELLED':await controls.smsStatus();
     info=sms==='CANCELLED'?'已取消短信提醒。':'未能确认取消，请核对短信状态。';
   })));
   else if(!sms||!['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY','NOT_SUBSCRIBED','CANCELLED','FAILED','SENT'].includes(sms))sm.append(action('重新核对短信状态',()=>sync(async()=>{sms=await controls.smsStatus();})));
   else if(sms==='SENT'||sms==='FAILED'){/* Terminal delivery status is not an invitation to re-send. */}
   else if(!expanded){const open=action('开启短信提醒',()=>{expanded=true;draw();d.querySelector('[type=tel]')?.focus()});open.classList.add('ff-outline');sm.append(open);}
   else{
     const fields=document.createElement('form');fields.className='ff-remind-sms-form';fields.innerHTML='<label>手机号<input type="tel" inputmode="tel" required pattern="1[0-9]{10}" maxlength="11" autocomplete="tel-national"></label><div class="ff-code-row"><label>验证码<input type="text" inputmode="numeric" required pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code"></label></div>';
     const [pn,cd]=fields.querySelectorAll('input');pn.value=phone;cd.value=code;pn.oninput=()=>{phone=pn.value;askedFor="";code="";cd.value=""};cd.oninput=()=>{code=cd.value};
     const get=action('获取验证码',()=>{if(pn.reportValidity())sync(async()=>{const receipt=await controls.request(phone);
       if(!['SENT','UNKNOWN'].includes(receipt?.delivery_status))throw Error('未能确认验证码发送结果，请稍后重试。');
       askedFor=phone;
       info=controls.mock?'模拟环境，不发送真实短信。':receipt.delivery_status==='SENT'?'验证码已发送，请查看短信。':'暂时无法确认发送结果，如收到验证码可继续填写。';});});get.classList.add('ff-code-get');fields.querySelector('.ff-code-row').append(get);
     const confirm=action('开启短信提醒',()=>{if(!fields.reportValidity())return;if(askedFor!==phone){info='请先为这个号码获取验证码。';draw();return;}sync(async()=>{const receipt=await controls.save(phone,code);phone=code=askedFor='';sms=receipt?.status??null;expanded=false;
       info=sms==='ACTIVE'?'已开启短信提醒。':'短信提醒尚未核实，请稍后核对。';});},true);
     fields.onsubmit=evt=>{evt.preventDefault();confirm.click()};fields.append(confirm);sm.append(fields);
   }
   if(info){const status=document.createElement('p');status.setAttribute('role','status');status.textContent=info;d.append(status);}
   d.append(action(expanded?'暂不开启短信':enabled||smsOn?'完成':'暂不设置',()=>{if(expanded){expanded=false;phone=code=askedFor='';info='';draw()}else stop()}));
   if(busy)for(const b of d.querySelectorAll('button,input'))b.disabled=true;
  }
  const [w,sub]=await Promise.allSettled([controls.state(),controls.smsStatus()]);
  if(w.status==='fulfilled')wx=w.value;else info='暂时未能核实微信提醒。';
  if(sub.status==='fulfilled')sms=sub.value;
  if(!guard())return;draw();window.HopeMobile.openDialog(d);
 }
 return {e,bar,art,shortDate,longDate,dates,block,form,lock,action,surface,reminder,prime,prepareArt};
})();
