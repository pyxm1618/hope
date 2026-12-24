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
  return '<div class="ff-lock ff-lock-complete" role="img" aria-label="礼盒，开封日 '+e(shortDate(date))+'"><img alt="" aria-hidden="true" width="670" height="637" src="'+e(url)+'"><time datetime="'+e(date)+'">'+e(shortDate(date))+'</time></div>';
 }
 function action(label,callback,major=false){
  const b=document.createElement('button');b.type='button';b.className=major?'ff-main':'ff-link';b.textContent=label;b.onclick=callback;return b;
 }
 function surface(id,html,buttons=[]){
  prepare(id);const page=document.createElement('article');page.className='j-screen ff-surface';page.dataset.design=id;const legacy={'15':'06','27':'21','28':'23','29':'07','30':'08','31':'08','32':'08','33':'24'}[id];if(legacy)page.dataset.jPage=legacy;page.innerHTML=html;
  const foot=document.createElement('footer');foot.className='ff-actions';foot.append(...buttons.filter(Boolean));page.append(foot);return page;
 }
 async function reminder(item,controls){
  if(!controls.valid())return;
  const d=document.createElement('dialog');d.className='ff-remind';d.dataset.design='16';d.setAttribute('aria-labelledby','ff-remind-title');document.body.append(d);
  const valid=()=>controls.valid()&&d.isConnected;
  const stop=()=>{window.HopeMobile.closeDialog(d);d.remove();};
  const guard=()=>{if(!valid()){stop();return false}return true};
  const observer=new MutationObserver(()=>{if(!controls.valid())stop();if(!d.isConnected)observer.disconnect()});
  observer.observe(document.getElementById('page-views'),{subtree:true,attributes:true,attributeFilter:['hidden']});
  let sms=null,phone='',code='',askedFor='',expanded=false,busy=false,wx=null,info='';
  const sync=async task=>{if(busy||!guard())return;busy=true;draw();try{await task()}catch(err){if(valid())info=err.message||'状态尚未确认，请稍后核对。'}finally{busy=false;if(guard())draw();}};
  d.oncancel=event=>{event.preventDefault();if(!busy)stop()};
  function draw(){
   d.replaceChildren();const enabled=wx?.status==='ACTIVE', smsOn=['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY'].includes(sms);
   d.innerHTML='<i class="ff-handle" aria-hidden="true"></i><h2 id="ff-remind-title">明年，提醒我拆礼物</h2><p class="ff-remind-date">'+e(longDate(item.unlock_date))+'</p>'+
     '<section><h3>微信提醒 <small>'+e(enabled?'已开启':'')+'</small></h3><p>'+e(enabled?'拆礼物当天提醒一次。':wx?.mode==='one_time'?'无需关注，确认一次即可。':wx?.available?'服务号通知，须关注并单独同意。':'微信提醒未核实或暂未开放。')+'</p></section>'+
     '<section><h3>短信提醒 <small>'+e(({ACTIVE:'已开启',SENDING:'发送中',UNKNOWN_PENDING_QUERY:'发送结果待确认',SENT:'已发送',FAILED:'发送失败',CANCELLED:'已取消',NOT_SUBSCRIBED:''})[sms]??'暂未核实')+'</small></h3><p>仅在拆礼物当天发一次。</p></section>';
   const [wechat,sm]=d.querySelectorAll('section');wechat.className='ff-remind-wx';sm.className='ff-remind-sms';
   if(expanded&&enabled){wechat.classList.add('ff-compact');}else if(wx&&(enabled||wx.available))wechat.append(action(enabled?'取消微信提醒':'开启微信提醒',()=>sync(async()=>{await controls.wechat();if(valid())wx=await controls.state()}),!enabled));
   if(smsOn)sm.append(action('取消短信提醒',()=>sync(async()=>{await controls.cancelSms();sms='CANCELLED';info='已取消短信提醒。'})));
   else if(!sms||!['ACTIVE','SENDING','UNKNOWN_PENDING_QUERY','NOT_SUBSCRIBED','CANCELLED','FAILED','SENT'].includes(sms))sm.append(action('重新核对短信状态',()=>sync(async()=>{sms=await controls.smsStatus();})));
   else if(sms==='SENT'||sms==='FAILED'){/* Terminal delivery status is not an invitation to re-send. */}
   else if(!expanded){const open=action('开启短信提醒',()=>{expanded=true;draw();d.querySelector('[type=tel]')?.focus()});open.classList.add('ff-outline');sm.append(open);}
   else{
     const fields=document.createElement('form');fields.className='ff-remind-sms-form';fields.innerHTML='<label>手机号<input type="tel" inputmode="tel" required pattern="1[0-9]{10}" maxlength="11" autocomplete="tel-national"></label><div class="ff-code-row"><label>验证码<input type="text" inputmode="numeric" required pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code"></label></div>';
     const [pn,cd]=fields.querySelectorAll('input');pn.value=phone;cd.value=code;pn.oninput=()=>{phone=pn.value;askedFor="";code="";cd.value=""};cd.oninput=()=>{code=cd.value};
     const get=action('获取验证码',()=>{if(pn.reportValidity())sync(async()=>{await controls.request(phone);askedFor=phone;info=controls.mock?'模拟环境，不发送真实短信。':'验证码已发送，请查看短信。';});});get.classList.add('ff-code-get');fields.querySelector('.ff-code-row').append(get);
     const confirm=action('开启短信提醒',()=>{if(!fields.reportValidity())return;if(askedFor!==phone){info='请先为这个号码获取验证码。';draw();return;}sync(async()=>{const receipt=await controls.save(phone,code);phone=code='';sms=receipt.status;expanded=false;info=sms==='ACTIVE'?'已开启短信提醒。':'已收到订阅回执。';});},true);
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
