'use strict';
window.installStalls=ctx=>{
  const {$,esc,cash,time,button,tag,info,metric,line,send,home,prompt,move,render,screen,actions,views,inputs,forms,now}=ctx;
  const codeOf=code=>home().stalls.find(s=>s.code===code);
  const live=s=>['待绑定','旧邀请有效'].includes(s.stage);
  function vendor(s){
    const name=s.note||s.delivery_name||s.display_name;
    return (name&&name!=='摊位 '+s.label?name:'未备注')+(s.vendor_id?' · 摊主 '+s.vendor_id:'');
  }
  const target=s=>(s.label||s.code)+' · '+vendor(s);
  function countdown(t){
    const sec=Math.ceil((Date.parse(t)-now())/1000);
    return sec<=0?'已到期':'剩余 '+Math.floor(sec/60)+'分'+String(sec%60).padStart(2,'0')+'秒';
  }
  const clock=s=>`<span data-valid="${esc(s.valid_until)}">${countdown(s.valid_until)}</span>`;
  setInterval(()=>{
    document.querySelectorAll('[data-valid]').forEach(node=>{
      node.textContent=countdown(node.dataset.valid);
      if(node.textContent==='已到期'){
        ctx.clearPin();
        const secret=$('codes-secret');if(secret)secret.hidden=true;
      }
    });
  },1000);
  function status(s){
    const cls=s.available?'ok':s.stage==='待核实'?'bad':live(s)||s.registration_id?'wait':'';
    return tag(s.stage,cls);
  }
  function list(page){
    const q=(page.q||'').trim().toLowerCase();
    const filtered=home().stalls.filter(s=>{
      if(page.scope==='free'&&!s.can_issue)return false;
      if(page.scope==='bound'&&s.status!=='BOUND')return false;
      if(page.scope==='waiting'&&!live(s))return false;
      if(page.scope==='hold'&&!['暂停','作废','不可用','待核实','登记中'].includes(s.stage))return false;
      return [s.code,s.label,vendor(s),s.batch_id?'批次'+s.batch_id:''].join(' ').toLowerCase().includes(q);
    });
    return filtered.slice(0,page.limit||50).map(s=>{
      const desc=[s.vendor_id||s.note||s.delivery_name?esc(vendor(s)):'',live(s)?clock(s):'',
        s.available?'<span>可推广</span>':'',s.can_issue?'可生成激活码':''].filter(Boolean).join(' · ');
      return `<div class="item"><button class="row-open" data-action="stall" data-key="${esc(s.code)}">
        <span class="title">${esc(s.label||s.code)} ${status(s)}</span><small>${desc}</small></button>
        ${s.can_issue?button('issue',s.stage==='未生成'?'生成激活码':'重新生成',s.code,'primary'):button('stall','查看',s.code)}</div>`;
    }).join('')+(filtered.length>(page.limit||50)?button('moreStalls','加载更多','','wide'):'')||
      info(home().stalls.length?'未找到匹配的摊位。':'暂时没有摊位，先新建一张二维码。');
  }
  views.stalls=page=>{
    const {stalls,today}=home();
    const count=new Set(stalls.filter(s=>s.status==='BOUND'&&s.vendor_id).map(s=>s.vendor_id)).size;
    return `<div class="metrics">${metric('已绑定',count+' 人')}${metric('可发码',stalls.filter(s=>s.can_issue).length+' 张')}
        ${metric('今日成交',cash(today.gross_fen))}</div>
      <div class="heading"><h1>摊位</h1>${button('newBatch','新建二维码')}</div>
      <input id="find-stall" type="search" aria-label="查找摊位" placeholder="搜编号、摊主或备注" value="${esc(page.q)}">
      <div class="chips">${[['','全部'],['free','可发码'],['waiting','待绑定'],['bound','已绑定'],['hold','其他状态']].map(([key,t])=>
        button('scope',t,key,(page.scope||'')===key?'chosen':'')).join('')}</div>
      <div class="card rows" id="codes-list">${list(page)}</div>`;
  };
  inputs['find-stall']=input=>{const page=screen();page.q=input.value;page.limit=50;$('codes-list').innerHTML=list(page)};
  actions.scope=key=>{const page=screen();page.scope=key;page.limit=50;return render()};
  actions.moreStalls=()=>{const p=screen();p.limit=(p.limit||50)+50;$('codes-list').innerHTML=list(p)};
  actions.stall=code=>move('stall',{code},{refresh:true});
  actions.newBatch=()=>move('batch',{id:crypto.randomUUID()});
  views.batch=page=>`<h1>新建二维码</h1><form id="batch" class="card">
    <label>生成数量<input name="count" id="quantity" type="number" min="1" max="100" required value="${page.count||1}" ${page.count?'readonly':''}></label>
    <small>自动编号，单次最多 100 张。公开二维码不含激活码。</small>
    <button type="submit" class="primary">${page.count?'核对原批次':'生成二维码'}</button></form>`;
  forms.batch=async form=>{
    const p=screen(),count=Number(form.get('count'));
    p.count=count;p.batchName||='摊位 '+time(home().now);
    $('quantity').readOnly=true;
    try{
      const data=await send('codes',{request_id:p.id,name:p.batchName,prefix:'HP',count});
      if(data.items?.length!==count||!data.batch_id)throw Error('数量待核');
      p.name='batchDone';p.result=data;
      await render({refresh:true,notice:'已生成 '+count+' 张二维码。'});
    }catch(e){
      if(e.stale)throw e;
      $('batch').querySelector('button').textContent='核对原批次';
      throw Error('生成结果未确认，请核对原批次，不要重复新建。');
    }
  };
  views.batchDone=p=>`<h1>第 ${p.result.batch_id} 批 · ${p.count} 张</h1>
    ${button('zip','下载本批二维码',p.result.batch_id)}
    <section class="card rows">${p.result.items.map(x=>`<div class="item"><b>${esc(x.label)}</b>
    ${codeOf(x.code)?.can_issue?button('issue','生成激活码',x.code,'primary'):status(codeOf(x.code))}${button('stall','查看',x.code)}</div>`).join('')}</section>`;
  actions.zip=async id=>ctx.saveFile(await send('codes/batch/'+id+'/print',undefined,true),'HOPE-'+id+'.zip');
  const path=s=>'codes/'+encodeURIComponent(s.code)+'/';
  const change=(s,action,data={})=>send(path(s)+action,{...data,version:s.version});
  const owner=s=>s.vendor_id?'摊主 '+s.vendor_id:'尚未绑定';
  views.stall=p=>{
    const s=codeOf(p.code);
    if(!s)throw Error('未找到该摊位');
    const pin=ctx.pin(),bound=s.status==='BOUND',active=!['作废','不可用'].includes(s.stage);
    const issued=live(s)&&pin?.code===s.code&&pin.version===s.version;
    const printed=`<div class="actions">${button('printOne','单张二维码',s.code)}${s.batch_id?button('zip','下载本批',s.batch_id):''}</div>`;
    return `<div id="codes-list"><div class="heading"><h1>${esc(s.label||s.code)}</h1>${status(s)}</div>
      ${s.available?info('可推广','ok'):s.registration_id?info('原微信登记尚未确认，不能换人或重发。','warn'):s.stage==='待核实'?info('收款关系异常，已停止推广。请核对原收款账号。','warn'):''}
      <div id="codes-secret" class="card secret" ${issued?'':'hidden'}><label>一次性激活码
        <input id="codes-private" autocomplete="off" readonly value="${issued?esc(pin.value):''}"></label>
        ${issued?clock(s):''}<div class="actions">${button('copyPin','复制',s.code,'primary')}${button('hidePin','隐藏')}</div></div>
      ${live(s)&&!issued?info('等待摊主绑定 · '+countdown(s.valid_until)+'。原码已隐藏。'):''}
      <div class="actions">${s.can_issue||live(s)?button('issue',live(s)?'重新生成激活码':'生成激活码',s.code,issued?'':'primary'):''}
        ${live(s)?button('cancelPin','撤销激活码',s.code):''}
        ${s.registration_id?button('register','核对原登记',s.code):''}
        ${s.stage==='旧邀请有效'?button('legacy','核对旧邀请',s.code):''}</div>
      <section class="card">${line('绑定账号',owner(s))}${line('绑定时间',time(s.bound_at))}
        ${line('摊位备注',s.note||s.delivery_name||'未备注')}
        <div class="actions">${active&&!s.registration_id?button('alias','修改备注',s.code):''}
        ${s.vendor_id?button('related','查看订单',s.code,'primary'):''}</div></section>
      ${printed}
      ${active?`<details class="card"><summary>摊位管理</summary><div class="actions">
        ${s.stage==='暂停'?button('resume','恢复推广',s.code):button('pause','暂停推广',s.code)}
        ${bound&&s.stage!=='暂停'?button('risk','风险暂停',s.code):''}
        ${!s.registration_id?button('disable','永久作废',s.code,'danger'):''}</div></details>`:''}</div>`;
  };
  actions.issue=async code=>{
    const s=codeOf(code);
    if(!s||(!s.can_issue&&!live(s)))throw Error('不可发码，请先查看该摊位状态。');
    if(live(s)&&!await prompt.confirm(target(s)+'，新码生成后，旧激活码或旧邀请立即失效。','重新生成'))return;
    ctx.clearPin();
    const out=await change(s,'activation-code');
    if(out.version!==s.version+1||out.code!==s.code||!/^[A-Z0-9]{6}$/.test(out.activation_code))throw Error('未取得完整激活码，请刷新');
    ctx.showPin({code,value:out.activation_code,version:out.version});
    if(screen().name!=='stall')return move('stall',{code},{refresh:true});
    return render({refresh:true});
  };
  actions.copyPin=async (code,b)=>{
    const s=codeOf(code),pin=ctx.pin();
    if(!pin||pin.code!==code||Date.parse(s.valid_until)<=now())throw Error('激活码已失效，请重新生成');
    try{await navigator.clipboard.writeText('摊位 '+s.label+'，激活码 '+pin.value+'，北京时间 '+time(s.valid_until)+' 前有效。')}
    catch{if($('codes-private'))$('codes-private').select();throw Error('未能复制，请长按激活码手动复制')}
    if(b.isConnected)ctx.toast('已复制，请私下发给摊主。',b);
  };
  actions.hidePin=()=>{ctx.clearPin();return render()};
  actions.printOne=async code=>ctx.saveFile(await send(path(codeOf(code))+'print.png',undefined,true),'摊位-'+codeOf(code).label+'.png');
  actions.alias=async code=>{
    const s=codeOf(code);
    const form=await prompt.form('修改备注',[{label:'备注',value:s.note,required:false,max:240}],'保存',target(s)+'，不改变绑定账号。');
    if(!form)return;
    await send('desk/stalls/'+encodeURIComponent(code)+'/note',{version:s.version,note:form[0]});
    if(ctx.pin()?.code===code)ctx.pin().version++;
    return render({refresh:true,notice:'备注已保存'});
  };
  actions.cancelPin=async code=>{
    const s=codeOf(code);
    if(!await prompt.confirm(target(s)+'，撤销后对方将无法使用原码。','确认撤销'))return;
    await send('desk/stalls/'+encodeURIComponent(code)+'/cancel',{version:s.version});
    ctx.clearPin();return render({refresh:true,notice:'激活码已撤销'});
  };
  actions.related=code=>move('orders',{stallCode:code,period:'all'},{refresh:true});
  for(const [key,title,why,action] of [
    ['pause','暂停推广','只暂停新订单，原单仍可继续付款。','pause'],
    ['risk','风险暂停','同时阻止新订单和未完成的原单继续支付。','pause'],
    ['resume','恢复推广','将重新检查原收款关系。','resume'],
    ['disable','永久作废','该二维码永远不能恢复，不影响历史账目。','revoke']]){
    actions[key]=async code=>{
      const s=codeOf(code);
      const answer=await prompt.form(title,[{label:key==='resume'?'复核说明':'原因',max:150}],'确认'+title,target(s)+'。'+why);
      if(!answer)return;
      await change(s,action,{reason:answer[0],pause_scope:key==='pause'?'NEW_ORDERS_ONLY':key==='risk'?'HOLD_EXISTING':null});
      ctx.clearPin();return render({refresh:true,notice:'已更新 '+s.label+' 的状态。'});
    };
  }
  for(const key of ['legacy','register']){
    actions[key]=async code=>{
      const s=codeOf(code),legacy=key==='legacy';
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
