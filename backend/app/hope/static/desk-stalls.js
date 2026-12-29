'use strict';
window.installStalls=ctx=>{
  const { $,esc,cash,time,button,tag,info,metric,line,send,home,prompt,move,render,screen,actions,views,inputs,now }=ctx;
  const find=code=>home().stalls.find(s=>s.code===code);
  const endpoint=s=>'codes/'+encodeURIComponent(s.code)+'/';
  const change=(s,action,data={})=>send(endpoint(s)+action,{...data,version:s.version});
  const live=s=>['待绑定','旧邀请有效'].includes(s.stage);
  const vendor=s=>{
    const name=s.note||s.delivery_name||s.display_name;
    return (name&&name!=='摊位 '+s.label?name:'')+(s.vendor_id?' · 摊主 '+s.vendor_id:'');
  };
  const target=s=>[s.label||s.code,vendor(s).replace(/^ · /,'')].filter(Boolean).join(' · ');
  // A PIN is shown only in the issuing admin page, never in a URL or browser storage.
  const pins=new Map();
  ctx.clearCodes=()=>pins.clear();
  ctx.trimCodes=()=>{
    const current=new Map(home().stalls.map(s=>[s.code,s]));
    for(const [code,pin] of pins){
      const s=current.get(code);
      if(!s||!live(s)||pin.version!==s.version||Date.parse(s.valid_until)<=now())pins.delete(code);
    }
  };
  function action(s){
    if(s.status==='BOUND'||s.bound_at){
      return `<span class="used"><s>已使用</s>${s.available?'':tag(s.stage,'warn')}</span>`;
    }
    if(live(s)&&pins.has(s.code)){
      return `<strong class="pin" data-expiry="${esc(s.valid_until)}" aria-label="六位激活码">${esc(pins.get(s.code).value)}</strong>`;
    }
    if(s.can_issue||live(s))return button('issue',s.stage==='未生成'?'生成激活码':'重新生成',s.code,'primary');
    return `<span data-stall="${esc(s.code)}">${tag(s.stage,'warn')}</span>`;
  }
  function list(page){
    const q=(page.q||'').trim().toLowerCase();
    const filtered=home().stalls.filter(s=>[s.code,s.label,vendor(s)].join(' ').toLowerCase().includes(q));
    return filtered.slice(0,page.limit||50).map(s=>{
      const sub=vendor(s).replace(/^ · /,'')||(live(s)&&!pins.has(s.code)?'已发码':'');
      return `<div class="item stall-row"><button class="row-open" data-action="stall" data-key="${esc(s.code)}">
        <span class="title">${esc(s.label||s.code)}</span>${sub?'<small>'+esc(sub)+'</small>':''}</button>
        ${action(s)}</div>`;
    }).join('')+(filtered.length>(page.limit||50)?button('moreStalls','加载更多','','wide'):'')||
      info(home().stalls.length?'未找到摊位。':'暂无摊位。');
  }
  views.stalls=page=>{
    const {stalls,summary:a,threads}=home();
    const count=new Set(stalls.filter(s=>s.status==='BOUND'&&s.vendor_id).map(s=>s.vendor_id)).size;
    const net=a.gross_fen-a.refunded_fen;
    const open=threads.filter(t=>t.status!=='CLOSED').length;
    return `<div class="metrics overview">
      ${metric('绑定摊主',count+' 人')}${metric('使用人数',a.users+' 人')}
      <button data-action="appeals"><small>未结售后</small><strong>${open} 件</strong></button>
      ${metric('总收入',cash(net))}${metric('预估利润',cash(net-a.commissions_fen))}</div>
      ${a.review_fen?info('另有 '+cash(a.review_fen)+' 订单待核，未计入收入和利润。','warn'):''}
      <details class="calc"><summary>成交 ${a.orders} 单　已退 ${cash(a.refunded_fen)}　分成 ${cash(a.commissions_fen)}</summary>
      <p>使用人数按已开通的买家和已领取的朋友去重。总收入为累计成交 ${cash(a.gross_fen)} 减成功退款。预估利润再减 ${a.commission_orders} 笔应分佣金，未扣手续费、AI 等成本。</p></details>
      <input id="find-stall" type="search" aria-label="查找摊位" placeholder="搜摊位编号或备注" value="${esc(page.q)}">
      <div class="card rows" id="codes-list">${list(page)}</div>`;
  };
  actions.appeals=()=>ctx.nav('tasks');
  inputs['find-stall']=input=>{const page=screen();page.q=input.value;page.limit=50;$('codes-list').innerHTML=list(page)};
  actions.moreStalls=()=>{const p=screen();p.limit=(p.limit||50)+50;$('codes-list').innerHTML=list(p)};
  actions.stall=code=>move('stall',{code},{refresh:true});
  views.stall=p=>{
    const s=find(p.code);
    if(!s)throw Error('未找到该摊位');
    const normal=s.pause_scope==='NEW_ORDERS_ONLY';
    const bound=s.status==='BOUND',active=!['作废','不可用'].includes(s.stage);
    return `<div class="heading"><h1>${esc(s.label||s.code)}</h1>${action(s)}</div>
      ${s.pause_scope?info(normal?'普通暂停 · 新购已停，原单可继续付款。':'风险暂停 · 新购和原单付款均已停。','warn'):''}
      ${s.registration_id?info('收款登记尚未确认，请核对原登记。','warn'):s.stage==='待核实'?info('收款关系待核实。','warn'):''}
      <div class="actions">
        ${s.registration_id?button('register','核对原登记',s.code):''}
        ${s.stage==='旧邀请有效'?button('legacy','核对旧邀请',s.code):''}</div>
      <section class="card">${line('摊主',s.vendor_id?'编号 '+s.vendor_id:'未绑定')}
        ${s.bound_at?line('绑定时间',time(s.bound_at)):''}
        ${line('备注',s.note||s.delivery_name||'未备注')}
        <div class="actions">${active&&!s.registration_id?button('alias','修改备注',s.code):''}
        ${s.vendor_id?button('related','查看订单',s.code,'primary'):''}</div></section>
      ${active?`<details class="card"><summary>摊位管理</summary><div class="actions">
        ${button('printOne','单张二维码',s.code)}
        ${s.stage==='暂停'?button('resume','恢复推广',s.code):button('pause','暂停推广',s.code)}
        ${bound&&(normal||s.stage!=='暂停')?button('risk',normal?'升级为风险暂停':'风险暂停',s.code):''}
        ${!s.registration_id?button('disable','永久作废',s.code,'danger'):''}</div></details>`:''}`;
  };
  actions.issue=async (code,el)=>{
    const s=find(code);
    if(!s||(!s.can_issue&&!live(s)))throw Error('摊位状态已变化，请刷新。');
    if(live(s)&&!await prompt.confirm('原激活码将失效。','重新生成'))return;
    const out=await change(s,'activation-code');
    if(out.version!==s.version+1||out.code!==s.code||!/^[A-Z0-9]{6}$/.test(out.activation_code))throw Error('未取得完整激活码，请刷新');
    pins.set(s.code,{value:out.activation_code,version:out.version});
    Object.assign(s,{stage:'待绑定',can_issue:false,version:out.version,valid_until:out.expires_at});
    if($('codes-list'))$('codes-list').innerHTML=list(screen());
    else el.outerHTML=action(s);
  };
  setInterval(()=>{
    if(!home())return;
    for(const el of document.querySelectorAll('.pin[data-expiry]')){
      if(Date.parse(el.dataset.expiry)<=now())el.textContent='已过期';
    }
    ctx.trimCodes();
  },1000);
  actions.printOne=async code=>ctx.saveFile(await send(endpoint(find(code))+'print.png',undefined,true),'摊位-'+find(code).label+'.png');
  actions.alias=async code=>{
    const s=find(code);
    const form=await prompt.form('修改备注',[{label:'备注',value:s.note,required:false,max:240}],'保存',target(s));
    if(!form)return;
    await send('desk/stalls/'+encodeURIComponent(code)+'/note',{version:s.version,note:form[0]});
    if(pins.has(code))pins.get(code).version++;
    return render({refresh:true,notice:'已保存'});
  };
  actions.related=code=>move('orders',{stallCode:code,period:'all'},{refresh:true});
  for(const [key,title,why,action] of [
    ['pause','暂停推广','只暂停新订单，原单仍可继续付款。','pause'],
    ['risk','风险暂停','同时阻止新订单和未完成的原单继续支付。','pause'],
    ['resume','恢复推广','将重新检查原收款关系。','resume'],
    ['disable','永久作废','该二维码永远不能恢复，不影响历史账目。','revoke']]){
    actions[key]=async code=>{
      const s=find(code);
      const answer=await prompt.form(title,[{label:key==='resume'?'复核说明':'原因',max:150}],'确认'+title,target(s)+'。'+why);
      if(!answer)return;
      await change(s,action,{reason:answer[0],pause_scope:key==='pause'?'NEW_ORDERS_ONLY':key==='risk'?'HOLD_EXISTING':null});
      pins.delete(code);return render({refresh:true,notice:'已更新 '+s.label+' 的状态。'});
    };
  }
  for(const key of ['legacy','register']){
    actions[key]=async code=>{
      const s=find(code),legacy=key==='legacy';
      const fields=[{label:'核验凭证编号',max:120}];
      if(legacy)fields.unshift({label:'旧邀请核对码',max:10});
      const form=await prompt.form('核对原登记',fields,'核对',target(s)+'，只核对原申请人。');
      if(!form)return;
      await change(s,legacy?'confirm':'recheck-registration',legacy?{short_code:form[0].toUpperCase(),evidence:form[1]}:
        {original_registration_id:s.registration_id,evidence:form[0]});
      return render({refresh:true,notice:'已重新查询，请查看最新绑定状态。'});
    };
  }
};
