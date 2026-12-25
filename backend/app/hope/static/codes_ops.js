'use strict';
(() => {
  const get = id => document.getElementById(id);
  const api = (...args) => window.HopeAdmin.api(...args);
  const text=window.HopeText;
  const createForm=get('codes-create');
  // Batch names/locations are stored as entered, and are also used verbatim by filters.
  for(const [name,max] of [['name',60],['location',100]])text.bind(createForm.elements[name],max,{trimmed:false});
  const status = msg => { get('codes-status').textContent = msg; };
  const clear = () => { get('codes-private').value = ''; get('codes-secret').hidden = true; };
  let inventoryFilters={},offset=0, epoch=0, sessionEpoch=0, requestId=null, count=0, selected=null,lastInventory=null,lastMetricKey=null;
  const received=()=>new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium'}).format(new Date())+'（北京时间，本机成功读取）';
  function markStale(value){
    get('codes-list').dataset.stale=String(value);
    get('codes-bind-actions').inert=value;get('codes-list').inert=value;get('codes-print-actions').inert=value;
  }
  function button(title, callback) {
    const b = document.createElement('button');
    b.type='button'; b.textContent=title;
    b.onclick=async()=>{ b.disabled=true; try {await callback();} catch(e){status(e.message);} finally {b.disabled=false;} };
    return b;
  }
  let closeActive=null;
  function collect(title, fields, action){
    closeActive?.();
    return new Promise(resolve=>{
      const ask=document.createElement('dialog');ask.className='op-card op-codes-form';
      const form=document.createElement('form'), h=document.createElement('h2');
      h.id='ops-code-form-heading';h.textContent=title;ask.setAttribute('aria-labelledby',h.id);form.append(h);
      const inputs=fields.map(([title,value,type='text',max=120,fixed=false])=>{
        const lab=document.createElement('label'),input=document.createElement('input');
        lab.append(title,input);input.type=type;input.value=value||'';input.required=title!=='摊位备注';
        if(type==='text'&&!fixed)text.bind(input,max);
        else input.maxLength=max;
        form.append(lab);
        return input;
      });
      const cancel=document.createElement('button'),submit=document.createElement('button');
      cancel.type='button';cancel.textContent='取消';submit.type='submit';submit.textContent=action;
      form.append(cancel,submit);ask.append(form);document.body.append(ask);
      const prior=document.activeElement,close=values=>{if(closeActive!==abort)return;closeActive=null;ask.close?.();ask.remove();if(window.HopeAdmin.isSignedIn())prior?.focus();resolve(values);};
      const abort=()=>close(null);closeActive=abort;
      cancel.onclick=()=>close(null);ask.oncancel=e=>{e.preventDefault();close(null);};
      form.onsubmit=e=>{
        e.preventDefault();inputs.forEach(text.validate);if(!form.reportValidity())return;
        close(inputs.map(input=>input.dataset.codepointMax?text.trim(input.value):input.value.trim()));
      };
      if(typeof ask.showModal==='function')ask.showModal();else ask.open=true;
      (inputs[0]||cancel).focus();
    });
  }
  const localStamp=value=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value)).replace(' ','T');
  const filterLabels={batch:'批次',batch_id:'批次编号',code:'推广码',vendor_id:'摊主编号'};
  const metricScope=scope=>Object.fromEntries(Object.keys(filterLabels).filter(key=>scope[key]).map(key=>[key,scope[key]]));
  window.HopeCodeInventory=Object.freeze({scope:()=>metricScope(inventoryFilters)});
  const scopes={EVER_DELIVERED:'曾实际交付',EVER_BOUND:'曾核实绑定',AVAILABLE:'当前可推广',
    PAUSED:'当前已暂停',DISABLED:'永久作废',DELIVERED:'当前仅已交付',BOUND:'当前已绑定',CREATED:'当前未交付'};
  async function load(savedMessage='', suppliedTotals=null) {
    const e=++epoch;
    get('codes-bind-actions').inert=true;
    const active=()=>e===epoch && window.HopeAdmin.isSignedIn();
    const selectedScope=inventoryFilters, applied=metricScope(selectedScope);
    const totalsQuery=new URLSearchParams(applied);totalsQuery.sort();const metricKey=totalsQuery.toString();
    const query=new URLSearchParams({limit:30,offset,...applied});
    if(selectedScope.state)query.set('state',selectedScope.state);
    query.sort();const key=query.toString(),old=lastInventory?.key===key?lastInventory:null;
    const scopeLabel=Object.entries(applied).map(([key,value])=>filterLabels[key]+' '+value),requestedLabel=[scopes[selectedScope.state]||'全部推广码',...scopeLabel].join(' · ');
    markStale(true);
    if(!old){
      lastInventory=null;closeActive?.();clear();get('codes-list').replaceChildren();count=0;
      get('codes-bind-actions').replaceChildren();get('codes-print-actions').replaceChildren();get('codes-selected').textContent='当前范围等待查询。';
      get('codes-prev').disabled=get('codes-next').disabled=true;
      get('codes-scope').textContent=requestedLabel+'（待查询）';
      if(lastMetricKey!==metricKey){lastMetricKey=null;document.dispatchEvent(new Event('hope:code-inventory-cleared'));}
    }
    let data, totals;
    try {
      [data,totals]=await Promise.all([api('/api/hope/admin/codes?'+query),suppliedTotals||api('/api/hope/admin/codes/metrics'+(totalsQuery.size?'?'+totalsQuery:''))]);
    } catch {
      if(active()){
        markStale(true);
        status((savedMessage ? savedMessage+'。' : '')+'名单和统计未更新。'+
          (old?'暂保留上次结果 '+old.time+'，旧操作暂不启用。':'本次范围无结果。')+'请点本面板「刷新」。');
      }
      return;
    }
    if(!active())return;
    const {items}=data;
    count=items.length;
    markStale(false);
    get('codes-scope').textContent=requestedLabel;
    lastInventory={key,time:received()};lastMetricKey=metricKey;
    status(savedMessage);
    document.dispatchEvent(new CustomEvent('hope:code-inventory-metrics',{detail:{totals,scope:applied}}));
    const table=document.createElement('table'), head=document.createElement('thead'), header=document.createElement('tr'), body=document.createElement('tbody');
    for(const label of ['编号','交付对象','位置与备注','绑定','状态','操作']){
      const h=document.createElement('th');h.scope='col';h.textContent=label;header.append(h);
    }
    head.append(header);table.append(head,body);
    // The selected code's current version alone feeds the mutation controls.
    // Selecting a different row clears any private invite text from the page.
    if(selected===null)selected=items[0]?.code??null;
    const selectionVisible=items.some(r=>r.code===selected);
    let showSelected=()=>{};
    const rowSelectors=[];
    body.replaceChildren(...items.map(r=>{
      const tr=document.createElement('tr'), row=document.createElement('td');
      const binding=document.createDocumentFragment(), printing=document.createDocumentFragment();
      const display = value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
      for(const value of [[r.label,r.code].filter(Boolean).join(' · '),r.delivery_name||'—',r.delivery_note||'—',
        r.bound_at?'历史绑定 '+display(r.bound_at):'未绑定']){
        const td=document.createElement('td');td.textContent=value;tr.append(td);
      }
      const state=document.createElement('td'), badge=document.createElement('span');
      badge.className='obadge '+(r.available?'':r.delivered_at?'pending':'paused');
      badge.textContent=r.available?'可推广':r.status==='DISABLED'?'已作废':r.paused_at?'已暂停':
        r.status==='BOUND'?'当前不可推广':r.delivered_at?'已交付':'未交付';
      if(r.delivered_at)state.title='实际交付 '+display(r.delivered_at);
      state.append(badge);tr.append(state,row);
      const path='/api/hope/admin/codes/'+encodeURIComponent(r.code);
      const change=async (action,data={})=>{
        if(!active()||get('codes-list').inert)return;
        const owner=sessionEpoch;
        const out=await api(path+'/'+action,'POST',{...data,version:r.version});
        if(owner!==sessionEpoch || !active())return;
        document.dispatchEvent(new Event('hope:code-inventory-change'));
        if(r.code===selected){
          if(out.private_activation_url){
            get('codes-private').value=out.private_activation_url;
            get('codes-secret').hidden=false;
          }else if(['deliver','pause','revoke'].includes(action) || ['BOUND','VERIFIED_EXPIRED'].includes(out.state))clear();
        }
        const outcomes={BOUND:'已绑定',REVIEW:'仍待核实',UNKNOWN:'渠道结果暂未确认',VERIFIED_EXPIRED:'原收款登记已核清；旧码已过期，不能推广，可办理新码'};
        await load(out.state ? '已保存，核对结果：'+(outcomes[out.state]||'待核实') : '已记录操作');
      };
      if(r.batch_id){
        const print=document.createElement('a');
        print.href='/api/hope/admin/codes/batch/'+r.batch_id+'/print';
        print.textContent='下载本批公开码'; printing.append(print);
        const single=document.createElement('a');
        single.href='/api/hope/admin/codes/'+encodeURIComponent(r.code)+'/print.png';
        single.textContent='单张查看／打印'; single.target='_blank'; single.rel='noopener'; printing.append(single);
      }
      if(r.status==='UNBOUND'&&r.original_registration_id&&(!r.paused_at||r.expired)){
        binding.append(button('核对已发出的原登记',async()=>{
          const input=await collect('仅核对原申请人的同一收款关系，不会改绑',
            [['原登记的核验凭证编号（不要填证件或手机号）','']],'核对原登记');
          if(input)await change('recheck-registration',{original_registration_id:r.original_registration_id,evidence:input[0]});
        }));
      }
      if(r.status==='UNBOUND'&&!r.paused_at&&!r.expired){
        binding.append(button('登记／更正交付',async()=>{
          const input=await collect('登记实际交付',[['接收人',r.delivery_name,'text',60],['摊位备注',r.delivery_note,'text',240],
            ['实际交付时间（北京时间）',localStamp(r.delivered_at||Date.now()),'datetime-local']],'确认交付');
          if(!input)return;
          const [name,note,local]=input;
          await change('deliver',{name,note,delivered_at:local+':00+08:00',reason:r.delivered_at?'运营更正':'实际交付'});
        }));
        if(r.delivered_at)binding.append(button('签发／重发私密邀请',()=>change('invite')),
          button('输入核对码',async()=>{
            const input=await collect('确认摊主本人已授权登记',
              [['摊主核对码','','text',10,true],['核验凭证编号（不要填证件或手机号）','']],'核验并登记');
            if(input)await change('confirm',{short_code:input[0].toUpperCase(),evidence:input[1]});
          }));
      }
      if(r.status!=='DISABLED'){
        if(r.paused_at)binding.append(button('恢复',async()=>{
          const input=await collect('恢复推广码',[['运营复核凭证编号','']],'确认恢复');if(input)await change('resume',{reason:input[0]});
        }));
        if(!r.paused_at)binding.append(button('仅暂停新订单',async()=>{
          const input=await collect('暂停推广码（仅暂停新订单，已锁原单仍可继续）',[['暂停原因','']],'确认暂停');
          if(input)await change('pause',{reason:input[0],pause_scope:'NEW_ORDERS_ONLY'});
        }));
        binding.append(button('风险暂停（含原单）',async()=>{
          const input=await collect('风险暂停（阻止新订单及原单继续支付）',[['暂停原因','']],'确认风险暂停');
          if(input)await change('pause',{reason:input[0],pause_scope:'HOLD_EXISTING'});
        }));
        binding.append(button('永久作废',async()=>{
          const input=await collect('永久作废；该编号永不复用',[['作废原因','']],'确认永久作废');if(input)await change('revoke',{reason:input[0]});
        }));
      }
      function displayCode(){
        get('codes-selected').textContent=[r.label,r.code,r.delivery_name,badge.textContent].filter(Boolean).join(' · ');
        // Move controls instead of cloning so they retain the correct version
        // and confirmation behavior even when several rows were selected.
        for(const [id,group] of [['codes-bind-actions',binding],['codes-print-actions',printing]]){
          const target=get(id);
          target.replaceChildren(group);
        }
      }
      const select=document.createElement('button');
      select.type='button';select.textContent='选择此码';select.setAttribute('aria-label','选择推广码 '+r.code);
      select.setAttribute('aria-pressed',String(r.code===selected));
      select.onclick=()=>{
        if(r.code===selected)return;
        clear();
        for(const [previous,bind,files] of rowSelectors){
          if(previous.getAttribute('aria-pressed')==='true'){
            bind.append(...get('codes-bind-actions').childNodes);
            files.append(...get('codes-print-actions').childNodes);
          }
          previous.setAttribute('aria-pressed','false');
        }
        selected=r.code;select.setAttribute('aria-pressed','true');displayCode();
      };
      rowSelectors.push([select,binding,printing]);row.append(select);
      if(r.code===selected)showSelected=displayCode;
      return tr;
    }));
    get('codes-list').replaceChildren(table);
    if(selectionVisible)showSelected();
    else {
      clear();
      if(!count && !savedMessage)status('当前页没有推广码。');
      get('codes-selected').textContent=selected ?
        '原选择 '+selected+' 不在当前筛选结果中。' : '请先选中一张码。';
      get('codes-bind-actions').replaceChildren();get('codes-print-actions').replaceChildren();
    }
    get('codes-prev').disabled=offset===0;get('codes-next').disabled=count!==30;
  }
  const refresh=()=>load().catch(e=>status(e.message));
  document.addEventListener('hope:code-scope',e=>{
    inventoryFilters=e.detail||{};offset=0;
    refresh();
  });
  document.addEventListener('hope:code-inventory-refresh',e=>{
    load('',e.detail.totals).catch(error=>status(error.message));
  });
  get('codes-hide-secret').onclick=clear;
  get('codes-refresh').onclick=refresh;
  get('codes-prev').onclick=()=>{offset=Math.max(0,offset-30);selected=null;clear();refresh();};
  get('codes-next').onclick=()=>{if(count===30){offset+=30;selected=null;clear();refresh();}};
  get('codes-create').onsubmit=async e=>{
    e.preventDefault();const form=e.currentTarget;
    for(const name of ['name','location'])text.validate(form.elements[name]);
    if(!form.reportValidity())return;
    const data=Object.fromEntries(new FormData(form));
    const submit=e.submitter;if(submit)submit.disabled=true;
    try {
      if(!requestId)requestId=crypto.randomUUID();
      const owner=sessionEpoch;
      await api('/api/hope/admin/codes','POST',{...data,count:Number(data.count),request_id:requestId});
      if(owner!==sessionEpoch || !window.HopeAdmin.isSignedIn())return;
      requestId=null;form.reset();
      document.dispatchEvent(new Event('hope:code-inventory-change'));
      await load('已批量生成推广码');
    } catch(ex){status(ex.message);}
    finally {if(submit)submit.disabled=false;}
  };
  document.addEventListener('hope:admin-session', e=>{
    sessionEpoch++;
    if(e.detail.signedIn)refresh();
    else {
      closeActive?.();epoch++; offset=0; selected=null; count=0; requestId=null;lastInventory=null;lastMetricKey=null; clear();markStale(false);get('codes-create').reset();get('codes-list').replaceChildren();get('codes-scope').textContent='全部推广码';inventoryFilters={};status('');
      get('codes-selected').textContent='请先选中一张码。';
      get('codes-bind-actions').replaceChildren();get('codes-print-actions').replaceChildren();
    }
  });
  if(window.HopeAdmin?.isSignedIn())refresh();
})();
