'use strict';
(() => {
  const get = id => document.getElementById(id);
  const api = (...args) => window.HopeAdmin.api(...args);
  const text=window.HopeText;
  const createForm=get('codes-create');
  // Batch names/locations are stored as entered, and are also used verbatim by filters.
  for(const [name,max] of [['name',60],['location',100]])text.bind(createForm.elements[name],max,{trimmed:false});
  const status = msg => { get('codes-status').textContent = msg; };
  let expiryTimer,displayedVersion;
  const clear = () => {
    clearTimeout(expiryTimer); displayedVersion=null;
    get('codes-private').value=''; get('codes-secret').hidden=true;
    get('codes-deadline').textContent=''; get('codes-copy').textContent='复制';
  };
  function showActivation(out, row){
    clear();
    const expiry=Date.parse(out.expires_at), life=expiry-Date.parse(out.server_now);
    if(out.code!==row.code || out.version!==row.version+1 || !/^[A-Z0-9]{6}$/.test(out.activation_code||'')
       || !Number.isFinite(life) || life<=0 || life>900000)
      throw Error('激活码生成结果未确认，请刷新后重新生成。');
    if(document.hidden)return;
    displayedVersion=out.version;
    get('codes-private').value=out.activation_code;
    get('codes-secret').hidden=false;
    const until=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',timeStyle:'medium'}).format(expiry);
    get('codes-deadline').textContent=row.label+' · 北京时间 '+until+' 前有效，仅可使用一次。';
    expiryTimer=setTimeout(clear,life);
  }
  get('codes-copy').onclick=async()=>{
    const field=get('codes-private'),value=field.value;
    if(!value)return;
    try{
      await navigator.clipboard.writeText(value);
      if(field.value===value)get('codes-copy').textContent='已复制';
    }catch{
      if(field.value===value){field.select();get('codes-copy').textContent='请手动复制';}
    }
  };
  addEventListener('pagehide',clear);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)clear();});
  let inventoryFilters={},offset=0, epoch=0, sessionEpoch=0, pendingBatch=null,creating=false,count=0, selected=null,lastInventory=null,lastMetricKey=null;
  let batchAttempts=0,selectionEpoch=0,createEditEpoch=0;
  const createStatus=get('codes-create-status'),createSubmit=createForm.querySelector('button[type=submit]');
  const batchInput=()=>{const data=Object.fromEntries(new FormData(createForm));return {
    name:data.name,location:data.location,prefix:data.prefix,count:Number(data.count)};};
  const sameBatch=(a,b)=>a.name===b.name&&a.location===b.location&&a.prefix===b.prefix&&a.count===b.count;
  const batchDescription=data=>'「'+data.name+'」'+(data.location?'／'+data.location:'')+'／前缀 '+data.prefix+'／'+data.count+' 张';
  function batchNotice(message='',recover=false){
    createStatus.replaceChildren(document.createTextNode(message));createStatus.hidden=!message;
    if(recover&&pendingBatch){
      const chosen=pendingBatch,owner=sessionEpoch,retry=document.createElement('button');
      retry.type='button';retry.textContent='核对并完成原批次';retry.disabled=creating;
      retry.onclick=()=>{if(owner===sessionEpoch&&chosen===pendingBatch&&!creating)generateBatch(chosen);};
      createStatus.append(' ',retry);
    }
  }
  function pendingNotice(extra=''){
    if(!pendingBatch)return;
    batchNotice(extra+'原批次 '+batchDescription(pendingBatch.payload)+' 结果尚未确认。核对将使用原请求编号；若原请求未送达，将完成原批次生成。不会生成当前新填写的批次。',true);
  }
  function validBatchReceipt(result,payload){
    return Number.isSafeInteger(result?.batch_id)&&result.batch_id>0&&Array.isArray(result.items)&&result.items.length===payload.count&&
      new Set(result.items.map(x=>x?.code)).size===payload.count&&result.items.every((item,index)=>{
        const label=payload.prefix+result.batch_id+'-'+String(index+1).padStart(3,'0');
        return item?.label===label&&typeof item.code==='string'&&item.code.startsWith(label+'_');
      });
  }
  const received=()=>new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium'}).format(new Date())+'（北京时间，本机成功读取）';
  function markStale(value){
    get('codes-list').dataset.stale=String(value);
    get('codes-bind-actions').inert=value;get('codes-list').inert=value;get('codes-print-actions').inert=value;
  }
  function button(title, callback) {
    const b = document.createElement('button');
    b.type='button'; b.textContent=title;
    b.onclick=async()=>{
      const owner=sessionEpoch,scope=epoch,selection=selectionEpoch;
      const live=()=>owner===sessionEpoch&&scope===epoch&&selection===selectionEpoch&&b.isConnected&&
        !b.closest('[inert]')&&window.HopeAdmin.isSignedIn();
      if(!live()||b.disabled)return;
      b.disabled=true;
      try{await callback();}catch(e){if(live())status(e.message);}finally{b.disabled=false;}
    };
    return b;
  }
  function collect(title,fields,action,note=''){
    return window.HopeOpsDialog.form(title,fields.map(([label,value,type='text',max=120,fixed=false])=>
      ({label,value,type,max,fixed,required:label!=='摊位备注'})),action,note,false,'codes');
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
    const query=new URLSearchParams({limit:31,offset,...applied});
    if(selectedScope.state)query.set('state',selectedScope.state);
    query.sort();const key=query.toString(),old=lastInventory?.key===key?lastInventory:null;
    const scopeLabel=Object.entries(applied).map(([key,value])=>filterLabels[key]+' '+value),requestedLabel=[scopes[selectedScope.state]||'全部推广码',...scopeLabel].join(' · ');
    markStale(true);
    if(!old){
      lastInventory=null;window.HopeOpsDialog.close('codes');clear();get('codes-list').replaceChildren();count=0;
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
    const items=data.items.slice(0,30);
    count=data.items.length;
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
    // A different QR, a reissued code or a completed binding invalidates the displayed value.
    if(selected===null)selected=items[0]?.code??null;
    if(displayedVersion && !items.some(r=>r.code===selected && r.version===displayedVersion &&
        r.activation_kind==='CODE' && !r.original_registration_id))clear();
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
      const credential=r.activation_kind==='CODE'?'激活码':r.activation_kind==='LEGACY'?'邀请':'';
      const reissue='请重新生成激活码并发给摊主。';
      const change=async (action,data={})=>{
        if(!active()||get('codes-list').inert||r.code!==selected)return;
        const owner=sessionEpoch,selection=selectionEpoch;
        if(action==='activation-code')clear();
        const out=await api(path+'/'+action,'POST',{...data,version:r.version});
        if(owner!==sessionEpoch || !active())return;
        document.dispatchEvent(new Event('hope:code-inventory-change'));
        if(r.code!==selected||selection!==selectionEpoch){
          // Never present a previous selection's code as the current one.
          await load();return;
        }
        if(r.code===selected){
          if(action==='activation-code'){
            showActivation(out,r);
          }else if(['deliver','pause','revoke'].includes(action) || ['BOUND','VERIFIED_EXPIRED'].includes(out.state))clear();
        }
        const outcomes={BOUND:'已绑定',REVIEW:'仍待核实',UNKNOWN:'渠道结果暂未确认',VERIFIED_EXPIRED:'原收款登记已核清；旧码已过期，不能推广，可办理新码'};
        if(action==='deliver' && credential){
          await load('交付已保存，原'+credential+'已失效。'+reissue);
        }else{
          await load(out.state ? '已保存，核对结果：'+(outcomes[out.state]||'待核实') : '已记录操作');
        }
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
      if(r.status==='UNBOUND'&&!r.paused_at&&!r.expired&&!r.original_registration_id){
        binding.append(button(r.activation_kind?'重新生成激活码':'生成激活码',async()=>{
          if(r.activation_kind && !await window.HopeOpsDialog.confirm('重新生成后，原激活码或邀请立即失效。','重新生成'))return;
          await change('activation-code');
        }));
        binding.append(button('登记／更正交付',async()=>{
          const input=await collect('登记实际交付',[['接收人',r.delivery_name,'text',60],['摊位备注',r.delivery_note,'text',240],
            ['实际交付时间（北京时间）',localStamp(r.delivered_at||Date.now()),'datetime-local']],'确认交付',
            credential?'确认交付后，当前'+credential+'将立即失效。'+reissue:'');
          if(!input)return;
          const [name,note,local]=input;
          await change('deliver',{name,note,delivered_at:local+':00+08:00',reason:r.delivered_at?'运营更正':'实际交付'});
        }));
        if(r.activation_kind==='LEGACY')binding.append(button('输入旧邀请核对码',async()=>{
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
        ++selectionEpoch;selected=r.code;select.setAttribute('aria-pressed','true');displayCode();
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
    get('codes-prev').disabled=offset===0;get('codes-next').disabled=count<=30;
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
  get('codes-next').onclick=()=>{if(count>30){offset+=30;selected=null;clear();refresh();}};
  // A request identifier is an immutable intent, not a form-wide retry key.
  // The existing API replays the original batch on the same identifier.
  async function generateBatch(intent){
    if(creating||pendingBatch!==intent||!window.HopeAdmin.isSignedIn())return;
    const owner=sessionEpoch,live=()=>owner===sessionEpoch&&window.HopeAdmin.isSignedIn(),hasPrior=++batchAttempts>1;
    let unresolvedMessage='未收到可核实的批次回执。';
    creating=true;createSubmit.disabled=true;batchNotice('正在确认批次 '+batchDescription(intent.payload)+'…');
    try {
      const response=await window.HopeAdmin.request('/api/hope/admin/codes','POST',{...intent.payload,request_id:intent.id});
      const data=await response.json().catch(()=>null);
      if(!live()||pendingBatch!==intent)return;
      if(!response.ok){
        if([400,404,409,422,429].includes(response.status)){
          const reason=typeof data?.detail==='string'?data.detail:'请核对批次参数后重试。';
          // A first known rejection is safe to correct with a new ID.
          // A later rejection cannot prove the earlier uncertain request
          // never generated codes; keep the original ID until verified.
          if(!hasPrior){pendingBatch=null;batchAttempts=0;batchNotice('原批次未获受理：'+reason);return;}
          unresolvedMessage='本次原批次核对被拒绝：'+reason+'。此前生成结果仍未确认。';return;
        }
        throw Error('未收到确认');
      }
      if(!validBatchReceipt(data,intent.payload))throw Error('未能核实原批次回执');
      const unchanged=sameBatch(batchInput(),intent.payload);
      pendingBatch=null;batchAttempts=0;
      const originalMessage='已确认原批次 '+batchDescription(intent.payload)+'；当前新填写尚未提交。';
      const savedMessage=unchanged?'已批量生成推广码':originalMessage;
      if(unchanged){createForm.reset();batchNotice();}
      else batchNotice(savedMessage);
      const editAtReceipt=createEditEpoch;
      document.dispatchEvent(new Event('hope:code-inventory-change'));
      await load(savedMessage);
      if(live()&&createEditEpoch!==editAtReceipt){batchNotice(originalMessage);status(originalMessage);}
    }catch(ex){
      // The original immutable request remains pending if no receipt.
    }finally{
      if(live()){
        creating=false;createSubmit.disabled=false;
        if(pendingBatch===intent)pendingNotice(unresolvedMessage);
      }
    }
  }
  createForm.onsubmit=e=>{
    e.preventDefault();
    if(creating||!window.HopeAdmin.isSignedIn())return;
    for(const name of ['name','location'])text.validate(createForm.elements[name]);
    if(!createForm.reportValidity())return;
    const data=batchInput();
    if(pendingBatch&&!sameBatch(data,pendingBatch.payload)){
      pendingNotice('当前参数已改变；请先处理原批次。');return;
    }
    if(!pendingBatch){batchAttempts=0;pendingBatch=Object.freeze({id:crypto.randomUUID(),payload:Object.freeze(data)});}
    generateBatch(pendingBatch);
  };
  createForm.addEventListener('input',()=>{
    ++createEditEpoch;
    if(!creating&&pendingBatch)pendingNotice(sameBatch(batchInput(),pendingBatch.payload)?'':'当前参数已改变；请先处理原批次。');
  });
  document.addEventListener('hope:admin-session', e=>{
    sessionEpoch++;
    if(e.detail.signedIn)refresh();
    else {
      window.HopeOpsDialog.close('codes');epoch++; offset=0; selected=null; count=0; pendingBatch=null;batchAttempts=0;++selectionEpoch;++createEditEpoch;creating=false;createSubmit.disabled=false;batchNotice();lastInventory=null;lastMetricKey=null; clear();markStale(false);get('codes-create').reset();get('codes-list').replaceChildren();get('codes-scope').textContent='全部推广码';inventoryFilters={};status('');
      get('codes-selected').textContent='请先选中一张码。';
      get('codes-bind-actions').replaceChildren();get('codes-print-actions').replaceChildren();
    }
  });
  if(window.HopeAdmin?.isSignedIn())refresh();
})();
