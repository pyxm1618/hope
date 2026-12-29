'use strict';
window.installOrders=ctx=>{
  const {$,esc,cash,time,day,line,tag,info,metric,button,send,move,render,screen,home,prompt,views,actions,forms,inputs}=ctx;
  const url=encodeURIComponent;
  const names={UNPAID:'待支付',PAID:'已支付',CLOSED:'已关闭',REFUNDED:'已退款',ANOMALY_REVIEW:'付款待核',
    PENDING:'等待处理',PROCESSING:'处理中',VERIFY:'待核实',SETTLED:'已到账',CANCELLED:'已取消',NONE:'不计佣',
    SUCCESS:'成功',MANUAL_COMPLETED:'线下已完成',UNKNOWN_PENDING_QUERY:'结果待核实',SHORT_REFUND_REVIEW:'退回金额不符',
    ABNORMAL:'异常',SUBMITTED:'待受理',IN_REVIEW:'核实中',WAITING_EXTERNAL:'等待结果',REJECTED:'已驳回',
    UNDER_REVIEW:'审核中',APPROVED_REFUND:'已核准',MANUAL_CHANNEL_REQUIRED:'需线下处理',COMPLETED:'已完成',
    ADMIN:'运营',BUYER:'顾客',VENDOR:'摊主',COMPANION:'朋友',USERPAYING:'付款中',NOTPAY:'尚未支付',PAYERROR:'支付异常',
    NOT_APPLICABLE:'无需处理',UNAVAILABLE:'暂未确认',NO_CHANGE:'未变更',RETRY:'待重查',UNKNOWN:'待核实',
    QUEUED_ORIGINAL_REFUND:'原退款已排队',ALREADY_QUEUED_ORIGINAL_REFUND:'已在队列中',VERIFIED_ORIGINAL:'原交易已核实',
    ALREADY_VERIFIED:'此前已核实',ALREADY_RECONCILED:'此前已核对',UNFROZEN:'已解冻',CLOSE_RETRY:'稍后再查'};
  const reasons={BIND:'收款登记待核',BUYER_CASE:'顾客反馈',VENDOR_CASE:'摊主反馈',APPEAL:'售后申请',
    REFUND:'退款待核',REFUND_REVIEW:'退款异常',SPLIT_REVIEW:'分账异常',SPLIT_STALE:'分账超时',
    PAYMENT_REVIEW:'支付待核',PAID_WITHOUT_ENTITLEMENT:'已扣款未交付',ORDER_CLOSE_REVIEW:'关单待核',
    WX_REMINDER:'微信提醒异常',DEADLINE_CLEANUP:'截止清理异常',BILL_DIFFERENCE:'账单差异',DUPLICATE_PAYMENT_REVIEW:'重复扣款待核',REMINDER_REVIEW:'提醒异常'};
  const label=k=>Object.hasOwn(names,k)?names[k]:'待核实';
  const stall=code=>home().stalls.find(s=>s.code===code);
  const owner=(code,vendor)=>{
    const s=stall(code);
    if(!code&&!vendor)return '普通订单';
    const name=s?.note||s?.delivery_name||s?.display_name;
    return [s?.label||code,name&&name!=='摊位 '+s?.label?name:'',vendor?'摊主 '+vendor:''].filter(Boolean).join(' · ');
  };
  const options=(list,value)=>list.map(([k,v])=>`<option value="${esc(k)}" ${k===value?'selected':''}>${esc(v)}</option>`).join('');
  function orderStatus(o){
    if(o.pending_fen)return '退款中';
    if(o.refund_fen>0)return o.refund_fen>=o.amount_fen?'已全退':'部分已退';
    return label(o.payment);
  }
  function query(page){
    const params=new URLSearchParams({simple:true}),today=day(home().now);
    if(page.period==='all'||page.search)params.set('all_dates','true');
    else if(page.period==='custom'){params.set('start',page.start);params.set('end',page.end)}
    else if(page.period==='yesterday'){
      const yesterday=day(Date.parse(home().now)-86400000);
      params.set('start',yesterday);params.set('end',yesterday);
    }
    else params.set('start',today);
    if(page.search)params.set('search',page.search);
    else{
      if(page.stallCode)params.set('code',page.stallCode);
      if(page.stall)params.set('stall',page.stall);
      if(page.state)params.set('payment',page.state);
    }
    return params.toString();
  }
  function orderRows(items){
    return items.map(o=>`<button class="order item" data-action="order" data-key="${esc(o.order_no)}">
      <span><b>${esc(owner(o.code,o.vendor_id))}</b><small>${esc(o.order_no)}</small><small>${time(o.moment)} · ${orderStatus(o)}</small></span>
      <span class="amount"><b>${o.paid_verified?cash(o.customer_fen):'未计入'}</b><small>${o.expected_fen?'分账 '+label(o.payout):label(o.payout)}</small></span>
    </button>`).join('');
  }
  views.orders=async p=>{
    const params=query(p);
    const result=await send('reports/orders?'+params);
    const a=result.summary;
    const previousCount=p.query===params?p.loaded:0;
    p.query=params;p.report=result;p.dirty=false;
    while(result.next_cursor&&result.items.length<previousCount){
      const next=await send('reports/orders?'+params+'&cursor='+url(result.next_cursor));
      result.items.push(...next.items);result.next_cursor=next.next_cursor;
    }
    p.loaded=result.items.length;
    const range=p.search?'精准查单 · 全部日期':p.period==='all'?'全部日期':p.period==='custom'?p.start+' 至 '+p.end:day(result.from);
    const total=`<div class="metrics four">${metric('成交 '+a.paid_count+' 笔',cash(a.gross_fen))}
      ${metric('成功退款',cash(a.refund_fen))}${metric('应分佣金',cash(a.expected_fen))}${metric('预计结余',cash(a.reference_balance_fen))}</div>`;
    const hints=[a.pending_fen?'退款中 '+cash(a.pending_fen)+'，成功后扣减':'',a.unknown_customer_count?a.unknown_customer_count+' 笔实付待核':'',
      a.anomaly_count?a.anomaly_count+' 笔付款异常，需核实':'',a.verify_fen?'待核佣金 '+cash(a.verify_fen):''].filter(Boolean);
    return `<div class="heading"><h1>订单</h1>${button('export','导出订单')}</div>
      ${total}<small>按原付款日统计，未扣手续费等。${hints.join(' · ')}</small>
      <form id="filters" class="card">
        <div class="form-row"><label>付款日期<select name="period" id="period">${options([['today','今天'],['yesterday','昨天'],['all','全部日期'],['custom','选日期']],p.period||'today')}</select></label>
        <label>订单状态<select name="state">${options([['','全部'],...['PAID','REFUNDED','UNPAID','ANOMALY_REVIEW','CLOSED'].map(k=>[k,label(k)])],p.state||'')}</select></label></div>
        <div id="dates" class="form-row" ${p.period==='custom'?'':'hidden'}><label>开始日<input type="date" name="start" value="${esc(p.start||day(home().now))}"></label><label>结束日<input type="date" name="end" value="${esc(p.end||day(home().now))}"></label></div>
        <div class="search"><input aria-label="摊位或原单" name="keyword" value="${esc(p.search||p.stall||'')}" type="search" placeholder="单号、摊位编号或备注" maxlength="128">
        <button type="submit" class="primary">查询</button>${button('resetOrders','清空')}</div>
        <small>${esc(range)}${p.stallCode?' · '+esc(owner(p.stallCode)):''} · 共 ${a.rows} 笔 · 北京时间</small>
      </form>
      <div class="card rows" id="order-list">${orderRows(result.items)||info('没有符合条件的订单。')}</div>
      ${result.next_cursor?button('moreOrders','加载更多','','wide'):''}`;
  };
  inputs.period=select=>{$('dates').hidden=select.value!=='custom'};
  forms.filters=async form=>{
    const p=Object.fromEntries(form),term=p.keyword.trim();
    if(p.period==='custom'&&(!p.start||!p.end||p.start>p.end))throw Error('请填写正确的起止日期。');
    let exact=/^(HP\d{8,}|RF_|PS_|WX|[0-9]{12,}|[a-f\d]{8}-)/i.test(term);
    const codeMatch=home().stalls.find(s=>s.code===term||s.label===term);
    if(term&&!exact&&!codeMatch&&term.length>12&&!home().stalls.some(s=>s.note?.includes(term)||s.delivery_name?.includes(term)))exact=true;
    if(codeMatch)exact=false;
    Object.assign(screen(),p,{search:exact?term:'',stall:exact||codeMatch?'':term,stallCode:codeMatch?.code||(!term?screen().stallCode:null)});
    if(exact)Object.assign(screen(),{period:'all',state:''});
    return render({refresh:true});
  };
  actions.resetOrders=()=>ctx.nav('orders');
  actions.moreOrders=async (_,b)=>{
    const p=screen();
    if(p.dirty)throw Error('筛选已变更，请先查询。');
    const r=await send('reports/orders?'+p.query+'&cursor='+url(p.report.next_cursor));
    $('order-list').insertAdjacentHTML('beforeend',orderRows(r.items));
    p.loaded+=r.items.length;p.report.next_cursor=r.next_cursor;if(!r.next_cursor)b.remove();
  };
  actions.export=async()=>{
    const p=screen();
    if(p.dirty)throw Error('筛选已变更，请先查询再导出。');
    const file=await send('reports/orders/export?'+p.query+'&snapshot='+url(p.report.snapshot),undefined,true);
    ctx.saveFile(file,'HOPE-订单-'+day(home().now)+'.csv');
    ctx.toast('已生成 '+p.report.summary.rows+' 笔订单的文件。');
  };
  $('panel').addEventListener('input',e=>{if(e.target.closest('#filters'))screen().dirty=true});
  actions.order=no=>move('order',{no},{refresh:true});
  const details=no=>'desk/orders/'+url(no);
  const nameOf=o=>owner(o.promo_code,o.distributor_id);
  const stamp=o=>o.out_trade_no+' · '+nameOf(o);
  function refundList(o){
    return o.refunds.map(r=>{
      const task=o.actions.find(a=>a.out_refund_no===r.out_refund_no);
      const key=r.out_refund_no;
      const done=['SUCCESS','MANUAL_COMPLETED'].includes(r.status);
      const actions=[];
      if(task){
        if(task.needs_original_resume&&task.channel_payment_verified||task.rejected_recovery_available)
          actions.push(button('resumeRefund','恢复原退款',key));
        else if(task.channel==='WECHAT_API'&&task.can_query_original)actions.push(button('reconcile','查退款结果',key));
        if(task.channel==='MANUAL_OFFLINE'||task.closed_manual_authorized_at&&r.status==='CLOSED')
          actions.push(button('voucher','录入线下凭证',key));
        else if(r.status==='CLOSED')actions.push(button('closed','登记后续处理',key));
      }
      return `<section class="card"><h2>${done?'已退':'退款申请'} ${cash(done?r.actual_refund_fen:r.requested_fen)} · ${label(r.status)}</h2>
        <small>${esc(key)}<br>${time(done?r.channel_event_at||r.succeeded_at:r.requested_at)}</small>
        ${task?.rejected_recovery_available?info('渠道拒绝受理。处理原因后，可恢复同一笔退款。','warn'):''}
        ${task?.next_query_at?info('下次核查 '+time(task.next_query_at)):''}
        <div class="actions">${actions.join('')}</div></section>`;
    }).join('');
  }
  function paymentActions(o,p){
    const ap=o.appeal,review=ap&&['SUBMITTED','UNDER_REVIEW'].includes(ap.status);
    return `${review?info('售后申请 '+ap.appeal_no+' · '+ap.reason_detail):''}
      ${p.uncertain?info('上次提交结果待核实，请先刷新原订单。','warn'):o.blocked?info(o.blocked):''}
      <div class="actions">${!o.blocked&&!p.uncertain?button('refund','退款','','primary'):''}
      ${review&&ap.reason_code==='REQUEST_LATE_FULFILLMENT'?button('fulfill','核实后补交付'):''}
      ${review&&!p.uncertain?button('reject','驳回申请'):''}
      ${p.uncertain?button('readOrder','核对原记录','','primary'):''}</div>`;
  }
  views.order=async p=>{
    const o=p.detail=await send(details(p.no));
    p.waiting=!p.uncertain&&o.refunds.some(r=>['PENDING','PROCESSING','UNKNOWN_PENDING_QUERY'].includes(r.status));
    return `<h1>订单详情</h1><section class="card">
      <h2>${esc(nameOf(o))}</h2><small>${esc(p.no)}</small>
      ${line('状态',label(o.pay_status))}${line('付款时间',time(o.paid_at))}${line('订单金额',cash(o.amount_fen))}
      ${line('顾客实付',o.paid_verified?cash(o.payer_total_fen):'未确认')}${line('佣金',cash(o.expected_fen)+' · '+label(o.payout))}
      ${line('已成功退款',cash(o.refund_fen))}${line('在途及待核占用',cash(Math.max(0,o.reserved_fen-o.refund_fen)))}
      ${line('预计结余',o.paid_verified?cash(o.amount_fen-o.refund_fen-o.expected_fen):'待核实')}
      ${paymentActions(o,p)}</section>${refundList(o)}
      ${o.cases.map(c=>`<div class="card heading"><span>${label(c.author_role)}反馈 · ${label(c.status)}</span>${button('case','查看反馈',c.case_no)}</div>`).join('')}
      <section class="card"><h2>核对原单</h2>
      ${line('微信交易号',o.transaction_id||'未确认')}${line('分账单号',o.split_no||'—')}${line('到账时间',time(o.split_at))}
      ${o.payout==='VERIFY'&&!o.split_dispatched?info('分账尚未发出，请先核对原支付、退款和收款登记。'):''}
      <div class="actions">${button('checkOrder','查询微信原单')}
      ${!o.channel_payment_verified&&o.paid_verified?button('verify','核实实付'):''}
      ${o.split_dispatched&&o.payout==='VERIFY'?button('recheckSplit','核对原分账'):''}
      ${p.reason==='ORDER_CLOSE_REVIEW'?button('closeOrder','核对关单'):''}
      ${p.reason==='REFUND'&&p.unfreeze?button('residual','核查解冻'):''}</div>
      <div id="channel-result" role="status"></div></section>`;
  };
  actions.readOrder=()=>{screen().uncertain=false;return render({refresh:true})};
  actions.checkOrder=async()=>{
    const r=await send('orders/'+url(screen().no)+'/channel-check',{});
    const result=x=>label(x.outcome)+(x.matches_local===false?' · 与本地不符':'');
    $('channel-result').innerHTML=info((r.mock?'模拟核对 · ':'')+'付款'+result(r.payment)+'，分账'+result(r.split)+'。仅查询，不发款。');
  };
  for(const [key,path] of [['verify','verify-original-payment'],['recheckSplit','recheck-original-split'],['closeOrder','recheck-close'],['residual','recheck-residual']]){
    actions[key]=async()=>{
      const result=await send('orders/'+url(screen().no)+'/'+path,{});
      await render({refresh:true,notice:'原单核对结果 · '+label(result.outcome||result.status)});
    };
  }
  actions.refund=()=>{
    const o=screen().detail;
    if(!o.blocked)return move('refund',{o,id:crypto.randomUUID()});
  };
  views.refund=({o})=>`<h1>原路退款</h1><form class="card" id="refund-form">
    <h2>${esc(nameOf(o))}</h2><small>${esc(o.out_trade_no)}</small>
    ${line('顾客实付',cash(o.payer_total_fen))}${line('成功退款',cash(o.refund_fen))}
    ${line('在途及待核占用',cash(o.reserved_fen-o.refund_fen))}${line('本次最多可退',cash(o.remaining_fen))}
    ${o.appeal?info('售后申请 '+o.appeal.appeal_no+' · '+o.appeal.reason_detail):''}
    ${o.payout==='SETTLED'?info('已分给摊主的 '+cash(o.expected_fen)+' 由平台承担，不从顾客退款中扣除。','warn'):''}
    <label>退款金额（元）<input name="amount" inputmode="decimal" value="${(o.remaining_fen/100).toFixed(2)}" required></label>
    <label>退款原因<textarea name="reason" maxlength="300" required></textarea></label>
    <button type="submit" class="primary wide">核对退款</button></form>`;
  forms['refund-form']=async form=>{
    const page=screen(),o=page.o,raw=form.get('amount').trim(),reason=form.get('reason').trim();
    const fen=Math.round(Number(raw)*100);
    if(!/^\d+(\.\d{1,2})?$/.test(raw)||fen<=0||fen>o.remaining_fen)throw Error('请输入大于 0 且不超过 '+cash(o.remaining_fen)+' 的金额，最多两位小数。');
    if(!reason)throw Error('请填写退款原因。');
    const detail=stamp(o)+'\n实付 '+cash(o.payer_total_fen)+' · 已退 '+cash(o.refund_fen)+' · 可退 '+cash(o.remaining_fen)+
      '\n'+(o.appeal?'申请 '+o.appeal.appeal_no+'\n':'')+'本次退款 '+cash(fen)+'，'+reason+
      (o.payout==='SETTLED'?'\n已分佣金由平台承担。':o.expected_fen?'\n未分佣金先暂停，部分退款需核查。':'');
    if(!await prompt.confirm(detail,'确认退款 '+cash(fen)))return;
    let notice;
    try{
      const r=await send(details(o.out_trade_no)+'/refund',{request_id:page.id,remaining_fen:o.remaining_fen,
        split_state:o.split_state,appeal_no:o.appeal?.appeal_no||'',approved_fen:fen,reason});
      notice=r.channel==='MANUAL_OFFLINE'?'已登记线下退款待办，尚未退款。':'已受理 '+cash(fen)+'，请以原退款单结果为准。';
    }catch(err){
      if(err.stale)throw err;
      if(!err.unknown&&err.status!==409)throw err;
      page.uncertain=true;
      notice=err.unknown?'未收到完整回执，正在核实原记录，勿重复提交。':err.message;
    }
    return ctx.returnToOrder(Boolean(page.uncertain),notice);
  };
  for(const [key,decision,title] of [['reject','REJECT','驳回申请'],['fulfill','FULFILL_ORIGINAL','补交付']]){
    actions[key]=async()=>{
      const o=screen().detail,ap=o.appeal;
      const values=await prompt.form(title,[{label:'处理依据',long:true,max:300}],'确认'+title,stamp(o)+' · '+ap.appeal_no);
      if(!values)return;
      await send('appeals/'+url(ap.appeal_no)+'/review',{decision,resolution_note:values[0]});
      await render({refresh:true,notice:'处理结果已登记。'});
    };
  }
  for(const [key,path,title] of [['reconcile','reconcile','查询原退款'],['resumeRefund','resume-original','恢复原退款'],
    ['closed','closed-followup','登记后续处理'],['voucher','manual-complete','录入线下凭证']]){
    actions[key]=async number=>{
      const o=screen().detail,ref=o.refunds.find(r=>r.out_refund_no===number),payload={};
      if(!ref)return;
      if(key!=='reconcile'){
        const fields=key==='voucher'?[{label:'线下已退款凭证及说明',long:true,max:500}]:[];
        const answer=await prompt.form(title,fields,'确认'+title,stamp(o)+'\n'+number+' · '+cash(ref.requested_fen)+
          (key==='resumeRefund'?'，仅恢复这一笔已经核准的原退款。':key==='voucher'?'，仅在线下已经足额退回后登记。':'，不直接退款。'));
        if(!answer)return;
        if(key==='voucher')Object.assign(payload,{manual_voucher:answer[0],actual_refund_fen:ref.requested_fen});
      }
      const out=await send('refunds/'+url(number)+'/'+path,payload);
      await render({refresh:true,notice:title+' · '+label(out.outcome||out.status)+'，请核对原退款记录。'});
    };
  }
  function tasks(p){
    const q=(p.search||'').trim().toLowerCase(),list=home().items.filter(item=>
      (!p.reason||p.reason===item.reason)&&[item.key,item.out_trade_no,item.distributor_id,stall(item.code)?.label]
        .join(' ').toLowerCase().includes(q));
    return list.slice(0,p.limit||50).map(t=>{
      const code=stall(t.code),name=code?code.label:t.out_trade_no||'查看账单维护';
      const title=reasons[t.reason]||'异常待核';
      const n=t.reason.startsWith('SPLIT')?t.commission_fen:t.order_fen;
      return `<div class="item"><div><b>${esc(title)}</b> ${n!=null?tag((t.reason.startsWith('SPLIT')?'佣金 ':'订单 ')+cash(n),'wait'):''}
        <small>${esc(name)}</small><small>${time(t.seen)}${t.distributor_id?' · 摊主 '+t.distributor_id:''}</small></div>
        ${!code&&(!t.out_trade_no||['BILL_DIFFERENCE','REMINDER_REVIEW','WX_REMINDER','DEADLINE_CLEANUP'].includes(t.reason))?
        '<a href="/h5/admin/bills" target="_blank" rel="noopener">核查账单</a>':button('task','处理',t.key)}</div>`;
    }).join('')+(list.length>(p.limit||50)?button('moreTasks','加载更多','','wide'):'')||info('当前范围没有待处理事项。','ok');
  }
  views.tasks=p=>{
    const types=new Set(home().items.map(t=>t.reason));if(p.reason)types.add(p.reason);
    return `<div class="heading"><h1>待处理 · ${home().items.length}</h1><small>不限日期</small></div>
      <div class="form-row"><input aria-label="查找待处理" id="task-search" type="search" value="${esc(p.search)}" placeholder="搜索订单或编号">
      <select id="task-kind" aria-label="按原因筛选">${options([['','全部原因'],...Array.from(types,k=>[k,reasons[k]||'异常待核'])],p.reason||'')}</select></div>
      <div class="card rows" id="tasks">${tasks(p)}</div>`;
  };
  inputs['task-search']=el=>{const p=screen();p.search=el.value;p.limit=50;$('tasks').innerHTML=tasks(p)};
  inputs['task-kind']=el=>{const p=screen();p.reason=el.value;p.limit=50;$('tasks').innerHTML=tasks(p)};
  actions.moreTasks=()=>{const p=screen();p.limit=(p.limit||50)+50;$('tasks').innerHTML=tasks(p)};
  actions.task=key=>{
    const task=home().items.find(t=>t.key===key);
    if(task.code)return actions.stall(task.code);
    if(key.startsWith('CASE:'))return actions.case(key.slice(5));
    return move('order',{no:task.out_trade_no,reason:task.reason,unfreeze:key.startsWith('UNFREEZE:')},{refresh:true});
  };
  actions.case=number=>move('case',{number});
  views.case=async p=>{
    const item=p.item=await send('cases/'+url(p.number));
    const messages=item.entries.map(e=>`<div class="entry"><small>${label(e.actor_role)} · ${time(e.created_at)} · ${e.visibility==='INTERNAL'?'仅内部':'双方可见'}</small><p>${esc(e.kind==='STATUS'?label(e.body):e.body)}</p></div>`).join('');
    return `<h1>${label(item.author_role)}反馈</h1><section class="card"><small>${esc(item.order_no)} · ${label(item.status)}</small>
      ${messages}<div class="actions">${button('order','查看原单',item.order_no,'primary')}
      ${button('reply','公开回复')}${button('note','内部备注')}
      ${item.status==='CLOSED'?'':button('finish','结束咨询')}</div>
      <small>结束咨询不会改变退款或分账状态。</small></section>`;
  };
  for(const [key,action,title] of [['reply','REPLY','公开回复'],['note','NOTE','内部备注'],['finish','STATUS','结束咨询']]){
    actions[key]=async()=>{
      const item=screen().item,close=key==='finish';
      const answer=await prompt.form(title,close?[]:[{label:'内容',long:true,max:1000}],'确认'+title,
        item.order_no+' · '+(close?'只关闭本次咨询，不改变资金状态。':key==='reply'?'对方可见，请勿填写内部信息。':'仅运营可见。'));
      if(!answer)return;
      await send('cases/'+url(item.case_no),close?{action,status:'CLOSED'}:{action,message:answer[0]});
      await render({refresh:true,notice:title+'已完成。'});
    };
  }
};
