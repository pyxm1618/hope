'use strict';
(() => {
  const $=id=>document.getElementById(id);
  const root=$('admin-workspace'), panel=$('panel'), login=$('admin-login'), tools=$('tools');
  const prefix='/api/hope/admin/';
  const prompt=window.HopeOpsDialog;
  const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;");
  const cash=n=>Number.isSafeInteger(n)?(n<0?'−':'')+'¥'+(Math.abs(n)/100).toFixed(2):'待核实';
  const time=t=>t?new Date(t).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'—';
  const day=t=>new Date(new Date(t).getTime()+28800000).toISOString().slice(0,10);
  const button=(action,text,id='',cls='')=>`<button type="button" data-action="${action}" data-key="${esc(id)}" class="${cls}">${esc(text)}</button>`;
  const line=(name,value)=>`<div class="pair"><span>${esc(name)}</span><b>${esc(value)}</b></div>`;
  const tag=(s,cls='')=>`<span class="tag ${cls}">${esc(s)}</span>`;
  const info=(s,cls='')=>`<p class="info ${cls}">${esc(s)}</p>`;
  const metric=(s,v)=>`<div><small>${esc(s)}</small><strong>${esc(v)}</strong></div>`;
  let epoch=0, csrf='', until=0, home=null, stack=[], busy=false, expires, pendingNotice='', timer;
  let tab='stalls', identity=null, offsets=[], sessionId='';
  const actions={},views={},inputs={},forms={};
  const screen=()=>stack[stack.length-1];
  const now=()=>Date.parse(home.now)+performance.now()-home.received;
  const stale=()=>Object.assign(Error('页面已切换'),{stale:true});
  const sessionMessage='登录已过期，请重新登录并查看原记录，勿重复提交。';
  function toast(text,source){
    const el=$('admin-message');
    if(source?.isConnected&&source.closest('#panel')){
      const box=source.closest('form,.card,.item,.actions')||source;
      box.insertAdjacentElement('afterend',el);
    }else if(root.hidden)login.after(el);
    else panel.before(el);
    el.textContent=text;
    if(text && (el.getBoundingClientRect().top<0||el.getBoundingClientRect().bottom>innerHeight))
      el.scrollIntoView({block:'center'});
  }
  function conceal(){
    epoch++;busy=false;clearTimeout(timer);clearTimeout(expires);
    prompt.close();csrf='';home=null;
    login.hidden=tools.hidden=root.hidden=$('admin-synthetic').hidden=true;
    login.reset();toast('');panel.replaceChildren();$('count').textContent='';
  }
  function signedOut(message){
    conceal();stack=[];offsets=[];sessionId='';identity=null;ctx.clearCodes();login.hidden=false;
    login.querySelector('button').disabled=false;
    toast(message);
  }
  async function send(path,body,download=false){
    const version=epoch;
    let response;
    try{
      response=await fetch(prefix+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',
        mode:'same-origin',referrerPolicy:'same-origin',cache:'no-store',redirect:'error',
        headers:body===undefined?{}:{'Content-Type':'application/json',...(csrf?{'X-CSRF-Token':csrf}:{})},
        body:body===undefined?undefined:JSON.stringify(body)});
    }catch{
      if(epoch!==version)throw stale();
      throw Object.assign(Error(body===undefined?'网络中断，请刷新重试。':'结果未确认，请先刷新查看原记录。'),{unknown:true});
    }
    if(epoch!==version)throw stale();
    if([401,403].includes(response.status)&&path!=='login'){
      signedOut(path==='session'&&!sessionId?'':sessionMessage);
      throw stale();
    }
    if(download&&response.ok){
      const file=await response.blob();
      if(epoch!==version)throw stale();
      if(!file.size)throw Error('未取得文件，请重试');
      return file;
    }
    let out;
    try{out=await response.json()}catch{throw Object.assign(Error('未收到完整结果，请刷新核对。'),{unknown:true})}
    if(epoch!==version)throw stale();
    if(!response.ok){
      const detail=typeof out.detail==='string'?out.detail:'请检查输入后重试。';
      throw Object.assign(Error(response.status>=500?'服务暂时不可用，请稍后核实结果。':detail),
        {status:response.status,unknown:response.status>=500});
    }
    return out;
  }
  async function load(){
    const result=await send('desk');
    if(!Array.isArray(result.items)||!Array.isArray(result.stalls)||!result.summary||!Array.isArray(result.threads)||!Number.isFinite(Date.parse(result.now)))throw Error('后台数据不完整，请重新读取。');
    home={...result,received:performance.now()};
    clearTimeout(expires);
    expires=setTimeout(()=>signedOut(sessionMessage),Math.max(0,Math.min(1800000,until-Date.parse(home.now))));
    $('count').textContent=home.threads.filter(t=>t.status!=='CLOSED'&&t.last_actor!=='ADMIN').length||'';
    ctx.trimCodes();
  }
  async function render({refresh=false,notice='',restore=false,quiet=false}={}){
    const version=++epoch;
    clearTimeout(timer);toast('');prompt.close();
    const page=screen(),offset=restore?(offsets[stack.length-1]||0):0;
    root.setAttribute('aria-busy','true');
    root.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-current',String(b.dataset.tab===tab)));
    if(!quiet)panel.innerHTML='<p class="hint">正在读取…</p>';
    panel.inert=true;
    try{
      if(!home||refresh)await load();
      if(version!==epoch)return;
      const html=await views[page.name](page);
      if(version!==epoch)return;
      panel.innerHTML=(stack.length>1?button('back','‹ 返回','','back'):'')+html;
      if(notice)toast(notice);
      if(!quiet)scrollTo(0,notice?0:offset);
      schedule();
    }catch(err){
      if(err.stale||version!==epoch)return;

      panel.innerHTML=(stack.length>1?button('back','‹ 返回','','back'):'')+
        info(err.message+' 当前结果尚未更新。','warn')+button('reload','重试');
    }finally{
      if(version===epoch){panel.inert=false;root.removeAttribute('aria-busy')}
    }
  }
  function schedule(){
    clearTimeout(timer);
    if(!csrf||!['stalls','stall','tasks','order','checks'].includes(screen().name))return;
    const page=screen();
    if(page.name==='order'&&!page.waiting)return;
    timer=setTimeout(()=>{
      if(busy||document.querySelector('dialog[open]')||panel.contains(document.activeElement)&&document.activeElement.matches('input,textarea,select')){
        schedule();return;
      }
      offsets[stack.length-1]=scrollY;
      render({refresh:true,quiet:true,restore:true});
    },page.name==='stall'||page.name==='order'||document.querySelector('.pin')?4000:15000);
  }
  function move(name,props={},options={}){
    offsets[stack.length-1]=scrollY;
    stack.push({name,...props});
    history.pushState({desk:sessionId,depth:stack.length},'');
    return render(options);
  }
  function returnToOrder(uncertain,notice){
    const parent=stack[stack.length-2];
    parent.uncertain=uncertain;parent.notice=notice;
    back();
  }
  function back(){
    if(stack.length>1){history.back()}
  }
  function nav(name,props={},notice=''){
    tab=name;stack=[{name,...props}];offsets=[0];
    history.replaceState({desk:sessionId,depth:1},'');
    return render({refresh:true,notice});
  }
  window.addEventListener('popstate',e=>{
    if(!csrf)return;

    if(e.state?.desk===sessionId&&e.state.depth>0&&e.state.depth<stack.length){
      stack.length=e.state.depth;offsets.length=e.state.depth;
      const notice=screen().notice;delete screen().notice;
      render({refresh:true,restore:true,notice});
    }else nav(tab);
  });
  function saveFile(file,name){
    const url=URL.createObjectURL(file),a=document.createElement('a');
    a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),20000);
  }
  function auth(data){
    if(!data.csrf_token||!data.expires_at)throw Error('未能确认登录状态');
    csrf=data.csrf_token;until=Date.parse(data.expires_at);
    if(identity!==csrf){
      ctx.clearCodes();identity=csrf;sessionId=crypto.randomUUID();tab=location.hash==='#ops-cases'?'tasks':location.hash==='#ops-payments'?'orders':'stalls';
      stack=[{name:tab}];offsets=[0];

    }
    history.replaceState({desk:sessionId,depth:stack.length},'');
    $('admin-synthetic').hidden=!data.mock;login.hidden=true;tools.hidden=root.hidden=false;
    expires=setTimeout(()=>signedOut(sessionMessage),1800000);
    const tip=pendingNotice;pendingNotice='';
    return render({refresh:true,notice:tip,restore:true});
  }
  async function start(){
    if(document.hidden)return;
    try{await auth(await send('session'))}catch(err){if(!err.stale)signedOut('暂时无法读取会话，请重新登录。')}
  }
  login.onsubmit=async e=>{
    e.preventDefault();const b=login.querySelector('button');if(b.disabled)return;
    b.disabled=true;toast('');
    try{await auth(await send('login',{password:$('admin-password').value}))}
    catch(err){if(!err.stale)toast(err.message)}
    finally{login.reset();b.disabled=false}
  };
  actions.logout=async()=>{await send('logout',{});signedOut('已退出')};
  actions.reload=()=>{return render({refresh:true})};
  actions.settings=()=>move('settings');
  actions.back=back;
  views.settings=async page=>{
    const x=page.limit=await send('ai-capacity');
    const minimum=Math.ceil((x.used+x.protected)/x.attempts_per_person);
    const exact=x.day_limit%x.attempts_per_person===0;
    return `<h1>设置</h1><form class="card" id="capacity"><h2>AI 每日额度</h2>
      ${line('当前上限',x.day_limit+' 次')}${line('今日已用',x.used+' 次')}
      ${line('需要保障',x.protected+' 次')}${line('当前可用',x.available+' 次')}
      <p class="hint">每人 ${x.attempts_per_person} 次。${x.protected?
          '已有订单需保障，暂不能设为 0。至少填写 '+minimum+' 人。':'没有待保障名额，可填 0 暂停新购。'}</p>
      <label>调整为每天（人）<input type="number" min="0" max="${x.max_people}" required
        value="${exact?x.day_limit/x.attempts_per_person:''}" placeholder="不填写则保留原额度" id="people"></label>
      <p id="capacity-preview" role="status">${exact?'':'保留现有 '+x.day_limit+' 次。'}</p>
      <button type="submit" id="save-limit" class="primary" disabled>保存</button></form>
      <div class="card"><h2>账单维护</h2><p class="hint">用于导入微信账单、核实差异和登记预警。</p>
      <a href="/h5/admin/bills" target="_blank" rel="noopener">核对微信账单</a></div>`;
  };
  inputs.people=el=>{
    const x=screen().limit,n=el.valueAsNumber,limit=n*x.attempts_per_person;
    const valid=el.validity.valid && (limit>=x.used+x.protected||n===0&&x.protected===0);
    $('save-limit').disabled=!valid||limit===x.day_limit;
    $('capacity-preview').textContent=!el.value?'保留现有 '+x.day_limit+' 次。':
      !valid?'无法保存，请核对人数和需要保障的次数。':'调整后上限 '+limit+' 次。';
  };
  forms.capacity=async()=>{
    if(!$('people').value||!$('people').checkValidity())return;
    const people=$('people').valueAsNumber,{revision,day,day_limit,attempts_per_person,protected:held,used}=screen().limit;
    const next=people*attempts_per_person;
    if(!Number.isInteger(people)||next===day_limit||next<used+held&&!(people===0&&!held))return;
    if(!await prompt.confirm('每日额度从 '+day_limit+' 次调整为 '+next+' 次。'+(people?'每天 '+people+' 人。':'新购将暂停。'),'确认保存'))return;
    await send('ai-capacity',{people,revision,day});
    return render({notice:'设置已保存。'});
  };
  const ctx={$ ,button,line,tag,info,metric,esc,time,cash,day,now,screen,nav,move,back,returnToOrder,render,send,prompt,toast,
    views,actions,inputs,forms,saveFile,
    home:()=>home,load};
  window.installStalls(ctx);window.installOrders(ctx);
  async function perform(action,el){
    if(busy||!csrf)return;
    busy=true;toast('');const current=screen();
    el.disabled=true;
    try{await action()}catch(err){
      if(!err.stale&&current===screen())toast(err.message,el);
    }finally{busy=false;el.disabled=false}
  }
  document.addEventListener('click',event=>{
    const b=event.target.closest('button[data-action],button[data-tab]');
    if(!b)return;
    perform(()=>b.dataset.tab?nav(b.dataset.tab):actions[b.dataset.action](b.dataset.key,b),b);
  });
  panel.addEventListener('submit',e=>{
    e.preventDefault();const form=e.target;
    perform(()=>forms[form.id](new FormData(form)),e.submitter||form.querySelector('button[type=submit]'));
  });
  panel.addEventListener('input',e=>inputs[e.target.id]?.(e.target));
  function hide(){
    if(busy)pendingNotice='刚才的操作可能已提交，请核对原记录。';
    conceal();
  }
  window.addEventListener('pagehide',hide);
  window.addEventListener('pageshow',e=>{if(e.persisted)start()});
  document.addEventListener('visibilitychange',()=>document.hidden?hide():start());
  start();
})();
