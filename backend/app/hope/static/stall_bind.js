'use strict';
(() => {
  const el=id=>document.getElementById(id);
  const form=el('binding'),pin=el('pin'),agree=el('agree'),submit=el('bind'),status=el('status');
  const cells=Array.from(form.querySelectorAll('.digits span'));
  const terms=el('terms'),rules=el('rules'),closeRules=rules.querySelector('.j-close');
  const endpoint='/api/hope/vendor/bind';
  let csrf='',generation=0,timer;
  const live=id=>id===generation&&!document.hidden;

  function paint(){
    cells.forEach((cell,i)=>{
      cell.textContent=pin.value[i]||'';
      cell.classList.toggle('cursor',i===Math.min(pin.selectionStart,5));
    });
  }
  function erase(){
    pin.value='';paint();
  }
  pin.oninput=()=>{
    const at=pin.selectionStart;
    const cleaned=pin.value.replace(/[^A-Za-z0-9]/g,'').toUpperCase();
    status.textContent=cleaned.length===pin.value.length?'':'请只输入数字或英文字母。';
    pin.value=cleaned;pin.setSelectionRange(at,at);paint();
  };
  pin.addEventListener('focus',paint);
  pin.addEventListener('keyup',paint);
  pin.addEventListener('click',()=>{pin.setSelectionRange(pin.value.length,pin.value.length);paint();});
  function dismissRules(){
    if(!rules.hasAttribute('open'))return;
    if(rules.classList.contains('fallback-sheet')){
      rules.removeAttribute('open');rules.classList.remove('fallback-sheet');
      document.body.classList.remove('has-fallback-sheet');form.inert=false;
    }else rules.close();
    document.documentElement.classList.remove('hope-dialog-open');
    if(!document.hidden)terms.focus({preventScroll:true});
  }
  terms.onclick=event=>{
    event.preventDefault();
    if(rules.hasAttribute('open'))return;
    if(typeof rules.showModal==='function')rules.showModal();
    else{
      form.inert=true;rules.classList.add('fallback-sheet');
      document.body.classList.add('has-fallback-sheet');
      rules.setAttribute('role','dialog');rules.setAttribute('aria-modal','true');rules.setAttribute('open','');
    }
    document.documentElement.classList.add('hope-dialog-open');
    closeRules.focus({preventScroll:true});
    rules.scrollTop=rules.querySelector('.j-terms-body').scrollTop=0;
  };
  rules.oncancel=event=>{event.preventDefault();dismissRules();};
  rules.onkeydown=event=>{
    if(event.key==='Escape'){event.preventDefault();dismissRules();}
    else if(event.key==='Tab'&&rules.classList.contains('fallback-sheet'))event.preventDefault();
  };
  closeRules.onclick=dismissRules;
  function display(message,ready,canRefresh=false){
    status.textContent=message;
    el('entry').hidden=el('agreement').hidden=submit.hidden=!ready;
    form.classList.toggle('waiting',!ready);
    pin.disabled=agree.disabled=submit.disabled=!ready;
    el('refresh').hidden=!canRefresh;
    submit.textContent='确认绑定';
  }
  function outcome(state){
    if(state==='BOUND'){
      erase();display('绑定成功，正在进入摊主工作台…',false);
      location.replace('/h5/app?view=vendor');
    }else if(['REGISTERING','REVIEW','UNKNOWN'].includes(state)){
      const message=state==='REGISTERING'?'正在绑定，请稍候。':'微信登记待确认，请联系管理员，无需再次绑定。';
      erase();display(message,false,true);
      timer=setTimeout(refresh,10000);
    }else if(state==='VERIFIED_EXPIRED'){
      erase();display('二维码已过期，请联系管理员。',false);
    }else{
      throw Error('未确认绑定状态');
    }
  }
  const message=(r,d)=>[401,403].includes(r.status)?'微信登录已变化，请重新扫码。':
    typeof d.detail==='string'?d.detail:'状态未确认，请刷新。';
  async function refresh(){
    clearTimeout(timer);
    const id=++generation;
    el('refresh').disabled=true;
    try{
      const r=await fetch(endpoint,{cache:'no-store'}),d=await r.json();
      if(!live(id))return;
      if(!r.ok){display(message(r,d),false,r.status>=500);return;}
      if(!d.csrf||!d.label)throw Error('绑定信息不完整');
      if(csrf&&csrf!==d.csrf){display('微信或扫码入口已更换，请重新扫码。',false);return;}
      csrf=d.csrf;
      el('stall').textContent='绑定编号  '+d.label;
      if(d.state==='READY')display('',true);
      else outcome(d.state);
    }catch{
      if(live(id))display('暂时无法读取绑定编号，请刷新。',false,true);
    }finally{if(live(id))el('refresh').disabled=false;}
  }
  el('refresh').onclick=refresh;
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!csrf||submit.disabled)return;
    if(!/^[A-Z0-9]{6}$/.test(pin.value)){status.textContent='请输入完整的 6 位激活码。';pin.focus();return;}
    if(!agree.checked){status.textContent='请先同意《摊主推广协议》。';agree.focus();return;}
    const id=++generation;
    submit.disabled=pin.disabled=agree.disabled=true;
    submit.textContent='正在绑定…';status.textContent='';
    try{
      const r=await fetch(endpoint,{method:'POST',cache:'no-store',
        headers:{'Content-Type':'application/json','X-Hope-CSRF':csrf},
        body:JSON.stringify({activation_code:pin.value,agreed:true,terms_version:document.querySelector('[name="hope-vendor-terms"]').content})});
      const d=await r.json();
      if(!live(id))return;
      erase();
      if(r.ok){outcome(d.state);return;}
      const retry=r.status===400||r.status===422;
      display(message(r,d),retry,r.status>=500);
      if(retry)pin.focus();
    }catch{
      if(live(id)){erase();display('未收到绑定结果，请刷新状态。',false,true);}
    }
  };
  function hide(){
    ++generation;clearTimeout(timer);
    erase();agree.checked=false;
    dismissRules();
    pin.disabled=agree.disabled=submit.disabled=true;
  }
  document.addEventListener('visibilitychange',()=>document.hidden?hide():refresh());
  window.addEventListener('pagehide',hide);
  window.addEventListener('pageshow',e=>{if(e.persisted)refresh();});
  refresh();
})();
