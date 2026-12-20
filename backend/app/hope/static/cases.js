'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const args = new URLSearchParams(location.search), role = args.get('role'), ref = args.get('ref');
  const staff = role === 'admin', vendor = role === 'vendor';
  if (!staff) document.body.classList.add('mobile-flow');
  if (!staff && ((!vendor && role !== 'buyer') || !ref)) {
    $('notice').textContent = '请从自己的订单或工作台进入。';
    return;
  }
  const root = staff ? '/api/hope/admin/cases' : vendor ? '/api/hope/vendor/orders/' : '/api/hope/orders/';
  const url = staff ? root : root + encodeURIComponent(ref) + '/case';
  const statusText = {SUBMITTED:'待受理', IN_REVIEW:'核实中', WAITING_EXTERNAL:'等待外部结果', CLOSED:'已关闭', REOPENED:'重新打开'};
  let csrf = '', offset = 0, epoch = 0, sessionEpoch=0, locked=false, busy=false;
  const stale=()=>Object.assign(Error("页面状态已更换，请重试。"),{name:"StalePage"});
  function lock(){
    locked=true;epoch++;sessionEpoch++;csrf='';offset=0;
    $('next').hidden=true;$('next').onclick=null;$('filter-box').hidden=true;
    $('cases').replaceChildren();$('message').value='';$('submit-case').hidden=true;
    $('refresh').disabled=true;
    $('notice').textContent='身份已变化或会话失效，请从原微信重新进入。';
  }
  async function verify(){
    if(!csrf)return;
    const owner=csrf,current=sessionEpoch;
    const r=await fetch(staff?'/api/hope/admin/session':'/api/hope/session',{credentials:'same-origin',cache:'no-store'});
    if(current!==sessionEpoch)throw stale();
    if(r.status===401||r.status===403){lock();throw Error('请从原微信重新进入。');}
    if(!r.ok)throw Error('暂时无法核对身份；请稍后重试。');
    const identity=await r.json();
    if(current!==sessionEpoch)throw stale();
    if((staff?identity.csrf_token:identity.csrf)!==owner){lock();throw Error('微信会话已更换，已清除旧工单。');}
  }
  function text(tag, value) { const x = document.createElement(tag); x.textContent = value; return x; }
  function button(title, action) {
    const b = text('button',title);
    b.type = 'button';
    b.onclick = action;
    return b;
  }
  async function request(path, body) {
    if(locked)throw stale();
    const generation=sessionEpoch;
    const headers = {};
    if (body) {
      headers['Content-Type'] = 'application/json';
      headers[staff ? 'X-CSRF-Token' : 'X-Hope-CSRF'] = csrf;
    }
    const r = await fetch(path,{credentials:'same-origin',cache:'no-store',headers,method:body?'POST':'GET',
      body:body?JSON.stringify(body):undefined});
    if(generation!==sessionEpoch)throw stale();
    if (!r.ok) {
      if ([401,403].includes(r.status)) {
        lock();throw stale();
      }
      throw Error([401,403].includes(r.status) ? '会话失效或无权查看。请回工作台重新进入。' : '操作未完成，请核对订单或说明后重试。');
    }
    const data=await r.json();
    if(!body && csrf)await verify();
    if(generation!==sessionEpoch)throw stale();
    return data;
  }
  function draw(item) {
    const card = document.createElement('article');
    card.append(text('h2',item.case_no),text('p',statusText[item.status] || item.status));
    if (item.appeal_no) card.append(text('p','财务申诉：'+item.appeal_no+' · '+(item.appeal_status || '待核验')));
    if (staff) card.append(text('p','原单：'+item.order_no),text('p','经办人：'+(item.assigned_to || '未分派')));
    for (const x of item.entries) {
      const who = x.actor_role === 'ADMIN' ? '项目方' : x.actor_role === 'VENDOR' ? '摊主' : '买家';
      card.append(text('p',who+(x.visibility==='INTERNAL'?'（内部）':'')+' · '+(statusText[x.body] || x.body)));
    }
    if (staff) {
      const act = async payload => {
        try { await request(url+'/'+encodeURIComponent(item.case_no),payload); await refresh(); }
        catch (e) { if(e.name!=='StalePage')$('notice').textContent = e.message; }
      };
      const status = document.createElement('select');
      for (const k of Object.keys(statusText).filter(k=>k!=='REOPENED')) {
        const o = text('option',statusText[k]); o.value=k; o.selected=k===item.status; status.append(o);
      }
      card.append(status,button('更新工单进度（不改变资金状态）',()=>act({action:'STATUS',status:status.value})),
        button('分派',()=>{const assignee=prompt('经办人'); if (assignee) act({action:'ASSIGN',assignee});}),
        button('公开回复',()=>{const message=prompt('此回复申诉人可见。请勿输入支付凭据或个人信息。'); if(message)act({action:'REPLY',message});}),
        button('内部备注',()=>{const message=prompt('仅运营可见。勿粘贴支付凭据或私密正文。'); if(message)act({action:'NOTE',message});}));
    }
    return card;
  }
  async function refresh() {
    const id = ++epoch;
    try {
      const filter = new URLSearchParams({offset});
      if (staff && $('filter').value) filter.set('status',$('filter').value);
      const data = await request(url + (staff ? '?' + filter.toString() : ''));
      if (id !== epoch) return;
      $('cases').replaceChildren(...data.items.map(draw));
      if(!document.hidden){$('cases').hidden=false;$('submit-case').hidden=staff;}
      if (!data.items.length) $('cases').append(text('p','没有符合范围的工单。'));
      $('next').hidden = !staff || data.next_offset == null;
      $('next').onclick = () => { offset=data.next_offset; refresh(); };
      $('notice').textContent = '';
    } catch (e) { if(e.name!=='StalePage')$('notice').textContent=e.message; }
  }
  $('back').href= staff ? '/h5/admin' : vendor ? '/vendor' : '/h5/app?view=orders';
  $('scope').textContent=staff?'项目方处理台':vendor?'我的摊位订单反馈':'我的订单售后';
  $('refresh').onclick=()=>{if(!csrf){location.reload();return;}refresh();};
  $('filter').onchange=()=>{offset=0; refresh();};
  const reasons=vendor ? {NOT_RECEIVED:'未到账',AMOUNT_MISMATCH:'金额不符',OTHER:'其他'}
                        : {DELIVERY:'未按约交付',DUPLICATE:'疑似重复扣款',REFUND:'退款咨询',OTHER:'其他'};
  for(const [value,label] of Object.entries(reasons)){const o=text('option',label);o.value=value;$('reason').append(o);}
  $('submit-case').onsubmit=async e=>{
    e.preventDefault();
    if(busy||locked)return;busy=true;
    try {
      await request(url,{reason:$('reason').value,message:$('message').value});
      $('message').value=''; await refresh();
    } catch(err) { if(err.name!=='StalePage')$('notice').textContent=err.message; } finally {busy=false;}
  };
  document.addEventListener('visibilitychange',()=>{
    if(locked||!csrf)return;
    if(document.hidden){$('cases').hidden=true;$('submit-case').hidden=true;$('next').hidden=true;return;}
    refresh();
  });
  window.addEventListener('pagehide',()=>{
    lock();$('notice').textContent='正在核对会话…';
  });
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
  request(staff?'/api/hope/admin/session':'/api/hope/session').then(s=>{
    csrf=staff?s.csrf_token:s.csrf;
    if(!csrf)throw Error('无法确认会话，请刷新。');
    $('filter-box').hidden=!staff;
    return refresh();
  }).catch(e=>{if(e.name!=='StalePage')$('notice').textContent=e.message;});
})();
