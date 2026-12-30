'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const adminPrefix = '/api/hope/admin/';
  const dialog=window.HopeOpsDialog;
  let csrf = '';
  let epoch = 0, parked = false;
  const stale = () => new Error('页面状态已更换，请刷新。');
  const message = text => { if(!parked&&!document.hidden)$('admin-message').textContent = text; };
  async function adminFetch(path, method = 'GET', body) {
    if (parked || document.hidden) throw stale();
    if (!path.startsWith(adminPrefix)) throw new Error('无效管理地址');
    const myEpoch = epoch;
    const writes = !['GET', 'HEAD', 'OPTIONS'].includes(method);
    const resp = await fetch(path, {
      method, cache: 'no-store', credentials: 'same-origin', mode: 'same-origin',
      referrerPolicy: 'same-origin', redirect: 'error',
      headers: { ...(writes && csrf && path !== adminPrefix + 'login' ? {'X-CSRF-Token': csrf} : {}),
                 ...(body !== undefined ? {'Content-Type': 'application/json'} : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (parked || document.hidden || myEpoch !== epoch) throw stale();
    if ([401,403].includes(resp.status) && csrf && path !== adminPrefix + 'login') {
      clearAdminSession();
    }
    return resp;
  }
  async function api(path, method = 'GET', body) {
    const myEpoch=epoch;
    const resp = await adminFetch(path, method, body);
    const data = await resp.json().catch(() => ({}));
    if (parked || document.hidden || myEpoch !== epoch) throw stale();
    if (!resp.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作未完成');
    return data;
  }
  const labels=Object.freeze({
    SUBMITTED:'待受理',UNDER_REVIEW:'核实中',IN_REVIEW:'核实中',REOPENED:'已重新打开',WAITING_EXTERNAL:'等待渠道结果',
    APPROVED_REFUND:'已核准退款',MANUAL_CHANNEL_REQUIRED:'待线下处理',REJECTED:'已驳回',RESOLVED:'已结案',
    RESOLVED_NO_REFUND:'已结案（未退款）',FULFILLED_ORIGINAL:'原单已补发',PENDING:'等待处理',PROCESSING:'处理中',
    SUCCEEDED:'处理完成',SUCCESS:'已成功',FAILED:'待人工核对',FAILED_FINAL:'已停止重试',ABNORMAL:'渠道异常',
    SHORT_REFUND_REVIEW:'退款金额待核实',UNKNOWN_PENDING_QUERY:'待查询确认',CLOSED:'已关闭',MANUAL_COMPLETED:'线下处理完成',
    UNFREEZE_CLOSED_NEEDS_REVIEW:'原解冻单已关闭，余额未确认；请在账单预警登记核查',ORIGINAL_SPLIT_STILL_UNCONFIRMED:'原分账尚未确认，须核对原单渠道终态',NOT_ENOUGH:'渠道明确余额不足，未受理原退款',UNFREEZE_QUERY_ONLY:'仅可查询原解冻单',UNFREEZING:'解冻待确认',UNFROZEN:'已解冻',PAUSED:'已暂停',
    MANUAL_REVIEW:'待人工核实',ANOMALY_REVIEW:'付款待核实',PAID:'已支付',REFUNDED:'已退款',UNPAID:'待支付',
    OPEN_COMPLAINT:'投诉待核实',REFUND_WAITING_FOR_UNFREEZE:'等待核实原解冻单',
    REFUND_ORIGINAL_UNVERIFIED:'原单实付尚未核实',HISTORICAL_REFUND_RESUME_REVIEW:'原退款待人工复核',
    PROVIDER_ERROR:'渠道返回异常',JOB_BUDGET_EXHAUSTED:'查询次数已用完',REFUND_SLOW_POLL_EXHAUSTED_MANUAL_ALERT:'低频查询已停止，请人工核对',
    CLOSE_RETRY:'尚未确认关单',REQUEUED:'原单已重新排队',VERIFIED:'已核实',NOT_FOUND:'未找到原单',
    DUPLICATE:'疑似重复扣款',DUPLICATE_CHARGE:'疑似重复扣款',REQUEST_LATE_FULFILLMENT:'申请补发原单',
    NO_ENTITLEMENT:'已付款但未获得权益',PRODUCT_UNAVAILABLE:'无法继续使用',OTHER:'其他问题',
    UNFREEZE_REVIEW:'解冻待核实',UNFREEZE_VERIFIED:'原解冻已核实',UNFREEZE_CLOSED:'原解冻已关闭',
    ALREADY_RECONCILED:'此前已核对',UNFREEZE_STILL_UNKNOWN:'原解冻结果仍待核对',
    UNFREEZE_RECORD_CHANGED:'原解冻记录已变化，请重新核对',QUEUED_ORIGINAL_REFUND:'原退款已排队',
    ALREADY_QUEUED_ORIGINAL_REFUND:'原退款已经排队',MISMATCH:'渠道结果与原单不符，待人工核对',
    RETRY:'等待再次查询',RUNNING:'查询中',DONE:'处理完成',BLOCKED:'暂不能处理',MISSING:'未找到记录',
  });
  const label=(code,fallback='待核对')=>code?String(code).split(',').map(entry=>labels[entry]||fallback).join('、'):'—';
  const formatTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'short'});
  const localTime=stamp=>stamp?formatTime.format(new Date(stamp)):'—';
  const yuan=fen=>fen==null?'待核实':'¥'+(Number(fen)/100).toFixed(2);
  function followup(order,original,kind){
    const panel=document.createElement('details'),summary=document.createElement('summary'),state=document.createElement('select');
    summary.textContent='原单人工跟进（不改变资金）';panel.append(summary);
    for(const [v,t] of Object.entries({TAKEN:'接手核查',EVIDENCE_RECORDED:'登记证据',ESCALATED:'升级处理',REOPENED:'重新跟进'})){
      const option=document.createElement('option');option.value=v;option.textContent=t;state.append(option);
    }
    const ref=document.createElement('input'),when=document.createElement('input'),out=document.createElement('p');
    ref.placeholder='证据编号，不含密钥/个人资料';ref.maxLength=64;ref.setAttribute('aria-label',ref.placeholder);
    when.type='datetime-local';when.setAttribute('aria-label','下次复查时间（本机时区）');out.setAttribute('role','status');
    const path=adminPrefix+'orders/'+encodeURIComponent(order)+'/review-followups';
    const words={TAKEN:'接手核查',EVIDENCE_RECORDED:'登记证据',ESCALATED:'升级处理',REOPENED:'重新跟进'};
    let readEpoch=0;const read=async()=>{const version=++readEpoch;let r=await api(path);if(version!==readEpoch)return;out.textContent=r.items.filter(x=>x.kind===kind&&x.original_ref===original)
      .map(x=>localTime(x.checked_at)+' '+(words[x.state]||'已记录')+' · '+x.evidence_ref+' · 下次 '+localTime(x.next_check_at)).join('；')||'暂无跟进。';};
    panel.append(state,ref,when,button('保存跟进',async call=>{
      if(!/^[a-zA-Z0-9_.:-]{3,64}$/.test(ref.value)||!Number.isFinite(when.valueAsNumber)){++readEpoch;out.textContent='请填写证据编号和复查时间。';return;}
      await call(path,'POST',{kind,original_ref:original,state:state.value,evidence_ref:ref.value,next_check_at:new Date(when.value).toISOString()});
      await read();
    },false),out);
    panel.ontoggle=()=>{if(panel.open)read().catch(e=>{out.textContent=e.message;});};
    return panel;
  }
  function enteredFen(raw) {
    const parts=/^([0-9]+)(?:\.([0-9]{1,2}))?$/.exec(raw.trim());
    const value=parts ? Number(parts[1])*100+Number((parts[2]||'').padEnd(2,'0')) : NaN;
    if(!Number.isSafeInteger(value)||value<=0)throw new Error('请输入大于零且最多两位小数的退款金额（元）');
    return value;
  }
  function originalPaymentMessage(outcome){
    const text=outcome?.status==='VERIFIED_ORIGINAL'?'实付已核实。':
      outcome?.status==='ALREADY_VERIFIED'?'实付此前已核实，无需重复查询。':'尚未核实原交易，保持待核。';
    return '实付核对：'+text+'此操作不发送退款。';
  }
  window.HopeAdmin = Object.freeze({api, request:adminFetch, isSignedIn: () => Boolean(csrf), label, localTime, yuan, originalPaymentMessage});
  function announceSession(signedIn) {
    document.dispatchEvent(new CustomEvent('hope:admin-session', {detail: {signedIn}}));
  }
  function button(label, action, refreshAfter=true) {
    const scope=workGeneration;
    const btn = document.createElement('button');
    btn.className = 'btn small'; btn.textContent = label;
    btn.onclick = async () => {
      if(btn.disabled||!btn.isConnected||!workReady||scope!==workGeneration)return;
      const myEpoch = epoch;
      const live=()=>btn.isConnected&&workReady&&scope===workGeneration&&myEpoch===epoch;
      const scopedApi=async(...args)=>{
        if(!live())throw stale();
        const receipt=await api(...args);
        // The original action might have succeeded, but its result must
        // never open a notice or update a different selected work scope.
        if(!live())throw stale();
        return receipt;
      };
      btn.disabled = true;workActionCount++;
      try { await action(scopedApi); if (live()&&btn._errorNote){btn._errorNote.remove?.();btn._errorNote=null;} if (refreshAfter && live()) await refresh(); }
      catch (err) { if (live()&&err.name!=='StalePage'){message(err.message);const note=btn._errorNote||document.createElement('small');btn._errorNote=note;
        note.setAttribute?.('role','status');note.textContent=err.message;btn.after?.(note);} }
      finally { workActionCount=Math.max(0,workActionCount-1);btn.disabled = false; }
    };
    return btn;
  }
  let ledgerOffset=0,ledgerNext=null,refreshGeneration=0,codeOverviewGeneration=0;
  let workGeneration=0,workReady=false,lastWork=null,lastLedger=null,lastFlow=null;
  let workActionCount=0;
  const stamp=()=>localTime(new Date().toISOString())+'（北京时间，本机成功读取）';
  const workStatus=$('work-query-status'),ledgerStatus=$('daily-ledger-status'),flowStatus=$('cash-query-status');
  function noticeAt(node,message,retry){
    node.replaceChildren();node.hidden=!message;
    if(!message)return;
    node.textContent=message;
    if(retry){const b=document.createElement('button');b.type='button';b.textContent='重试';b.onclick=retry;node.append(' ',b);}
  }
  function workControls(ready){
    workReady=ready;
    for(const id of ['admin-work-items','admin-appeals','admin-refunds','ops-case-detail'])$(id).inert=!ready;
  }
  function publishWorkScope(filter){
    const reason=filter.get('reason'),label=reason?$('work-reason').querySelector('option[value="'+reason+'"]')?.textContent||reason:'';
    document.dispatchEvent(new CustomEvent('hope:work-scope',{detail:{filters:Object.fromEntries(filter),reasonLabel:label}}));
  }
  function clearWork(filter){
    for(const id of ['admin-work-items','admin-appeals','admin-refunds'])$(id).replaceChildren();
    document.dispatchEvent(new CustomEvent('hope:work-selection',{detail:null}));
    $('ops-case-heading').textContent=filter.size?'所选范围未结项（待查询）':'全站未结项（待查询）';
    $('ops-cases-time').textContent='本次范围尚无结果';$('ops-cases-time').title='';
    publishWorkScope(filter);
  }
  const liveOverview=mine=>mine===codeOverviewGeneration&&csrf&&!parked;
  const publishOverview=(metrics,mine)=>{
    if(!liveOverview(mine))return;
    const f=metrics.funnel,c=f.promo_codes;
    const disclosed=value=>value==null?'不披露':String(value);
    $('admin-metrics').textContent = `已生成 ${c.generated}，实际已发 ${c.delivered}，历史已绑定 ${c.ever_bound}，当前可推广 ${c.available}，作废 ${c.disabled}。有效扫码 ${f.promo_scans}，推广成交 ${f.qualified_scan_paid_orders}，转化率 ${f.qualified_conversion_rate===null?'—':(100*f.qualified_conversion_rate).toFixed(1)+'%'}；全部付款 ${f.paid_orders}，买家封存 ${disclosed(f.buyer_sealed)}，同伴封存 ${disclosed(f.companion_sealed)}，已开封 ${disclosed(f.opened_wishes)}。`;
    const stamp=$('ops-code-meter-updated');
    stamp.dateTime=metrics.as_of;
    stamp.textContent='全站推广码统计更新于 '+localTime(metrics.as_of)+'（北京时间）';
    stamp.hidden=false;
    $('ops-code-meter-status').textContent='';
    document.dispatchEvent(new CustomEvent('hope:metrics',{detail:metrics}));
  };
  function refreshOverview(){
    const mine=++codeOverviewGeneration;
    const request=api('/api/hope/admin/metrics').then(metrics=>{
      if(!metrics?.funnel?.promo_codes||typeof metrics.as_of!=='string'||!Number.isFinite(Date.parse(metrics.as_of)))
        throw new Error('无法确认全站推广码统计');
      return metrics;
    });
    request.then(data=>publishOverview(data,mine),()=>{
      if(!liveOverview(mine))return;
      const old=!$('ops-code-meter-updated').hidden;
      $('ops-code-meter-status').textContent='全站推广码统计更新失败。'+
        (old?'暂保留上次结果与时间，当前为旧值。':'暂无可用统计。')+'请点顶部「刷新」重试。';
    });
    return request;
  }
  document.addEventListener('hope:code-inventory-change',refreshOverview);
  let capacity=null,capacityGeneration=0;
  const people=$('capacity-people'),saveCapacity=$('capacity-save');
  const remaining=$('capacity-seats');
  function clearCapacity(){
    capacityGeneration++;capacity=null;people.value='';saveCapacity.disabled=true;
    $('capacity-panel').open=false;
    remaining.textContent='';$('capacity-totals').textContent='';$('capacity-message').textContent='';
  }
  async function requestCapacity(change){
    const generation=++capacityGeneration;
    saveCapacity.disabled=true;
    remaining.textContent=change?'正在保存…':'正在读取…';
    $('capacity-totals').textContent='';
    $('capacity-message').textContent='';
    try{
      const report=await api(adminPrefix+'ai-capacity',change?'POST':'GET',change);
      if(generation!==capacityGeneration)return;
      const {day,day_limit,used,protected:held,available,available_seats:seats,attempts_per_person:unit}=report;
      if(!day||![day_limit,used,held,available,seats,unit,report.revision,report.max_people].every(
        value=>Number.isSafeInteger(value)&&value>=0)||!unit||!report.max_people)throw new Error('无法核对名额');
      capacity=report;
      remaining.textContent='还可接 '+seats+' 个名额'+(seats<2?' · 新购已暂停':'');
      people.max=report.max_people;
      people.value=day_limit%unit===0?day_limit/unit:'';
      $('capacity-totals').textContent=day+' · 上限 '+day_limit+' 次 · 已用 '+used+' 次 · 需保障 '+held+' 次 · 可用 '+available+' 次';
      $('capacity-message').textContent=change?'已保存，下次请求起生效。':report.revision?'当前使用后台设置。':'当前沿用环境配置。';
      saveCapacity.disabled=false;
    }catch(err){
      if(generation!==capacityGeneration)return;
      remaining.textContent='名额待核对，请刷新';
      if(change&&capacity){
        saveCapacity.disabled=false;
        $('capacity-message').textContent=err.message;
        return;
      }
      $('capacity-message').textContent=err.message+'。请刷新核对后再调整。';
      $('capacity-totals').textContent='';
      capacity=null;
    }
  }
  $('capacity-recommend').onclick=()=>{people.value=1000;};
  $('capacity-form').onsubmit=async event=>{
    event.preventDefault();
    if(!capacity||saveCapacity.disabled)return;
    const count=people.valueAsNumber;
    if(!await dialog.confirm('将全站每日容量设为 '+count+' 人（'+count*capacity.attempts_per_person+' 次），立即生效并每天沿用？'))return;
    return requestCapacity({people:count,revision:capacity.revision,day:capacity.day});
  };
  async function refresh(closeWorkFilter=false, refreshCodes=false) {
    const myEpoch = epoch;
    const generation = ++refreshGeneration;
    const day = $('ledger-day').value;
    const filter=new URLSearchParams();
    for(const [key,id] of [['start','work-start'],['end','work-end'],['vendor_id','work-vendor'],['reason','work-reason']]) {
      const value=$(id)?.value; if(value) filter.set(key,value);
    }
    const inventoryScope=new URLSearchParams(refreshCodes?window.HopeCodeInventory?.scope()||{}:{});
    const metricsRequest=refreshOverview();
    if(!capacity||refreshCodes)requestCapacity();
    if(refreshCodes)document.dispatchEvent(new CustomEvent('hope:code-inventory-refresh',
      {detail:{totals:inventoryScope.size?null:metricsRequest.then(data=>data.funnel.promo_codes)}}));
    const workKey=filter.toString(),oldWork=lastWork?.key===workKey?lastWork:null;
    const ledgerKey=(day||'')+'|'+ledgerOffset,oldLedger=lastLedger?.key===ledgerKey?lastLedger:null;
    ++workGeneration;workControls(false);
    if(!oldWork&&workActionCount)dialog.close();
    if(!oldWork){lastWork=null;clearWork(filter);}
    noticeAt(workStatus,oldWork?'正在更新，保留上次结果 '+oldWork.time+'，旧操作暂不启用。':'正在查询所选待处理范围…');
    if(!oldLedger){lastLedger=null;$('admin-ledger').textContent='';$('previous-exceptions').disabled=$('next-exceptions').disabled=true;}
    noticeAt(ledgerStatus,oldLedger?'正在更新，保留上次成功对账。':'正在查询所选订单日…');
    const [workResult,ledgerResult] = await Promise.allSettled([
      api('/api/hope/admin/financial-review-queue'+(filter.size?'?'+filter:'')), api('/api/hope/admin/reconciliation?offset=' + ledgerOffset + (day ? '&day=' + encodeURIComponent(day) : '')),
    ]);
    if (myEpoch !== epoch || !csrf || generation !== refreshGeneration) return;
    if(ledgerResult.status==='fulfilled'){
      const ledger=ledgerResult.value;$('ledger-day').value=ledger.day;
      ledgerNext=ledger.next_offset;lastLedger={key:ledger.day+'|'+ledgerOffset,time:localTime(ledger.generated_at)+'（北京时间）'};
      $('previous-exceptions').disabled=ledgerOffset===0;$('next-exceptions').disabled=ledgerNext===null;
      // payer_total_fen is intentionally the known-only sum in the API.
      // Keep the raw reconciliation fields and label the actual receipt basis
      // so zero with missing provider facts is never presented as true zero.
      const paid=ledger.orders,receipt=paid&&window.HopeReports?.customerPaidReceipt(paid.paid_orders,paid.payer_total_fen,paid.unknown_customer_count);
      const view=paid?{...ledger,orders:{...paid,payer_total_receipt:receipt||'实付口径待核实',payer_total_basis:'payer_total_fen 仅为已核实实付合计（分），不是标价或含待核项的总实付'}}:ledger;
      $('admin-ledger').textContent=JSON.stringify(view,null,2);noticeAt(ledgerStatus,'');
    }else{
      ledgerNext=null;$('previous-exceptions').disabled=$('next-exceptions').disabled=true;
      noticeAt(ledgerStatus,'订单日对账查询失败：'+ledgerResult.reason.message+(oldLedger?'。保留上次成功 '+oldLedger.time:'。本次范围无结果。'),()=>refresh().catch(e=>message(e.message)));
    }
    if(workResult.status==='rejected'){
      if(oldWork)$('ops-cases-time').textContent='上次成功：'+oldWork.time;
      noticeAt(workStatus,'待处理查询失败：'+workResult.reason.message+(oldWork?'。保留上次成功结果，旧操作暂不启用。':'。本次范围无结果。'),
        ()=>refresh(true).catch(e=>message(e.message)));
      throw workResult.reason;
    }
    const queue=workResult.value;lastWork={key:workKey,time:stamp()};
    $('ops-cases-time').textContent='更新：'+lastWork.time;$('ops-cases-time').title=lastWork.time;
    noticeAt(workStatus,'');workControls(true);
    const scopeGeneration=workGeneration,liveWork=()=>workReady&&scopeGeneration===workGeneration&&!!csrf;
    const list=$('admin-work-items');
    if(list) {
      const rows=queue.items||[];
      const title=$('ops-case-heading');
      if(title)title.textContent=(filter.size?'筛选后未结项':'全站未结项')+' · '+(queue.truncated?'超过 100':rows.length)+' 笔';
      const reasonName=item=>$('work-reason')?.querySelector?.('option[value="'+item.reason+'"]')?.textContent || label(item.reason);
      const reason=filter.get('reason');
      document.dispatchEvent(new CustomEvent('hope:work-scope',{
        detail:{filters:Object.fromEntries(filter),reasonLabel:reason?reasonName({reason}):''},
      }));
      if(closeWorkFilter)window.HopeReports.closeFilter($('work-filter'));
      const show=item=>{if(liveWork())document.dispatchEvent(new CustomEvent('hope:work-selection',{
        detail:item?{...item, reason_label:reasonName(item)}:null,
      }));};
      show(rows[0]);
      if(!rows.length)list.textContent='当前范围无未结事项。';
      else {
        const table=document.createElement('table'), head=document.createElement('thead'), header=document.createElement('tr');
        for(const key of ['原单号','关联摊位','原因','首见时间','当前状态','下一步']){
          const col=document.createElement('th');col.scope='col';col.textContent=key;header.append(col);
        }
        head.append(header);table.append(head);
        const body=document.createElement('tbody');
        for(const item of rows){
          const row=document.createElement('tr');
          const reason=reasonName(item);
          for(const value of [item.out_trade_no||'—',item.distributor_id?'摊主 '+item.distributor_id:'—',reason,
            localTime(item.seen),label(item.status)]){
            const cell=document.createElement('td');cell.textContent=value;row.append(cell);
          }
          const cell=document.createElement('td'),a=document.createElement('a');
          a.href=item.target;a.textContent='查看详情 ›';
          if(item.key?.startsWith('CASE:')&&item.target.startsWith('/h5/cases'))
            a.href=item.target+'&case_no='+encodeURIComponent(item.key.slice(5));
          else if(item.target==='/h5/admin/bills')a.textContent='打开账单及预警（按账期核对） ›';
          if(['#admin-appeals','#admin-refunds'].includes(item.target))a.onclick=e=>{
            e.preventDefault();
            const block=$(item.target.slice(1));
            const detail=block.closest('details');
            if(detail)detail.open=true;
            const exact=item.key.startsWith('APPEAL:')?['appealNo',item.key.slice(7)]:
              item.key.startsWith('REFUND:')?['refundNo',item.key.slice(7)]:null;
            const selected=exact?[...block.children].find(el=>el.dataset[exact[0]]===exact[1]):null;
            if(selected)selected.scrollIntoView({block:'nearest'});
            else{
              noticeAt(workStatus,exact?'当前辅助列表未包含这笔记录，请缩小范围核对准确编号。':
                '已打开相关待办列表，请按原单或退款编号核对。');
              block.scrollIntoView({block:'nearest'});
            }
          };
          const inspect=document.createElement('button');inspect.type='button';inspect.textContent='查看摘要';inspect.onclick=()=>show(item);
          if(['UNFREEZE_QUERY_ONLY','UNFREEZE_CLOSED_NEEDS_REVIEW'].includes(item.status)){
            const recheck=button('只查询原解冻单',async call=>{
              const r=await call('/api/hope/admin/orders/'+encodeURIComponent(item.out_trade_no)+'/recheck-residual','POST',{});
              message('原解冻单核对结果：'+label(r.outcome));
            });cell.append(inspect,recheck,followup(item.out_trade_no,item.out_trade_no,'RESIDUAL_UNFREEZE'));
          }else if(item.reason==='ORDER_CLOSE_REVIEW'){
            cell.append(followup(item.out_trade_no,item.out_trade_no,'ORDER_CLOSE'));a.removeAttribute('href');const retry=button('重新向微信核对原单',async call=>{
              const result=await call('/api/hope/admin/orders/'+encodeURIComponent(item.out_trade_no)+'/recheck-close','POST',{});
              await dialog.notice(result.status==='CLOSE_RETRY'?'微信仍未确认，保留原单，不释放资格。':'原单核对结果：'+label(result.status));
            });cell.append(inspect,retry);
          }else cell.append(inspect,a);row.append(cell);body.append(row);
        }
        table.append(body);list.replaceChildren(table);
      }
      if(queue.truncated){const p=document.createElement('p');p.textContent='超过 100 项，请缩小范围查看其余事项。';list.append(p);}
    }
    $('admin-appeals').replaceChildren(...queue.appeals.map(ap => {
      const card = document.createElement('div'); card.className = 'subcard';card.dataset.appealNo=ap.appeal_no;
      const info = document.createElement('p');
      info.textContent = `${ap.appeal_no} · ${ap.out_trade_no} · ${label(ap.status)} · ${localTime(ap.created_at)}（北京时间）\n${label(ap.reason_code,'售后原因')}：${ap.reason_detail}`;
      card.append(info);
      if(ap.reason_code==='REQUEST_LATE_FULFILLMENT' && ['SUBMITTED','UNDER_REVIEW'].includes(ap.status))
        card.append(button('核实后补发原单',async call=>{
          const result=await dialog.form('核实后补发原单',[{label:'核实原买家申请、无重复订单的依据',long:true,max:1000}], '确认补发','不会延长原期限。');
          if(!result)return;const [note]=result;
          await call('/api/hope/admin/appeals/'+encodeURIComponent(ap.appeal_no)+'/review','POST',
            {decision:'FULFILL_ORIGINAL',resolution_note:note});
        }));
      card.append(button('核准退款', async call => {
        const order=await call(adminPrefix+'desk/orders/'+encodeURIComponent(ap.out_trade_no));
        if(order.blocked)throw Error(order.blocked);
        if(order.appeal?.appeal_no!==ap.appeal_no)throw Error('退款申请已变化，请刷新原单');
        const result=await dialog.form('核准退款',[{label:'核准退款金额（元，最多两位小数）',mode:'decimal'},
          {label:'退款事由',options:order.refund_bases},
          {label:'核实依据和退款范围（仅运营可见）',long:true,max:300},
          {label:'给顾客的说明（选填）',long:true,max:300,required:false}],
          '核对金额','本单最多可退 '+yuan(order.remaining_fen));
        if(!result)return;
        const [value,refund_basis,reason,note]=result;
        const amount=enteredFen(value);
        if(amount>order.remaining_fen||order.remainder_only&&amount!==order.remaining_fen)throw Error('请核对原单可退余额');
        if(!Object.hasOwn(order.refund_bases,refund_basis)||!reason)throw Error('请核实退款事由、依据和范围');
        if (!await dialog.confirm(`${ap.out_trade_no} · ${order.refund_bases[refund_basis]}\n${dialog.refundImpact(order,amount)}\n内部依据 ${reason}\n顾客可见 ${note||'仅金额和进度'}`,'确认退款 '+yuan(amount))) return;
        await call(`/api/hope/admin/appeals/${encodeURIComponent(ap.appeal_no)}/review`, 'POST', {
          decision: 'APPROVE_REFUND', approved_refund_fen: amount, refund_basis, reason,
          resolution_note: note, split_state:order.split_state, remaining_fen:order.remaining_fen,
        });
        message(ap.exceeds_365_days ? '已登记线下退款待办，请执行后留存凭证' : '已登记原单退款，等待供应商结果');
      }));
      card.append(button('驳回申诉', async call => {
        const result=await dialog.form('驳回申诉',[{label:'核实依据与驳回说明',long:true,max:1000}],'确认驳回');
        if(!result)return;const [note]=result;
        await call(`/api/hope/admin/appeals/${encodeURIComponent(ap.appeal_no)}/review`, 'POST', {
          decision: 'REJECT', resolution_note: note,
        });
      }));
      return card;
    }));
    $('admin-refunds').replaceChildren(...queue.refunds.map(ref => {
      const card = document.createElement('div'); card.className = 'subcard';card.dataset.refundNo=ref.out_refund_no;
      const info = document.createElement('p');
      info.textContent = `${ref.out_refund_no} · ${label(ref.status)} · 核准 ${yuan(ref.requested_fen)} · ${localTime(ref.updated_at)}（北京时间）\n`
        + (ref.status==='SHORT_REFUND_REVIEW'?' 实退 '+yuan(ref.actual_refund_fen)+'，仍待核 '+yuan(ref.short_refund_diff_fen)+'。只查原退款单，不另发差额退款。':'')
        + (ref.manual_check_required ? '需要人工核查。' : '')
        + (ref.next_query_at ? `低频任务 ${label(ref.slow_job_status)}，下次：${localTime(ref.next_query_at)}（北京时间）。` : '')
        + (ref.last_error ? `\n${label(ref.last_error,'请核对原单或联系运营负责人')}` : '');
      card.append(info);
      if(ref.status==='SHORT_REFUND_REVIEW')card.append(followup(ref.out_trade_no,ref.out_refund_no,'SHORT_REFUND'));
      if (ref.last_error === 'REFUND_WAITING_FOR_UNFREEZE' && ref.needs_original_resume) {
        card.append(button('只查询原解冻单', async call => {
          const out=await call(`/api/hope/admin/orders/${encodeURIComponent(ref.out_trade_no)}/recheck-residual`,'POST',{});
          message('原解冻单核对结果：'+label(out.outcome));
        }));
      }
      if (ref.channel === 'WECHAT_API' && ref.status === 'CLOSED' && ref.appeal_status === 'APPROVED_REFUND') {
        card.append(button('核实原退款并转人工续办', async call => {
          if (!await dialog.confirm('仅核对原退款并保留原核准金额，不会自动退款或结案。')) return;
          await call(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/closed-followup`, 'POST', {});
        }));
      }
      if (ref.needs_original_resume && !ref.channel_payment_verified) {
        card.append(button('只核实历史原单实付', async call => {
          const out=await call(`/api/hope/admin/orders/${encodeURIComponent(ref.out_trade_no)}/verify-original-payment`,'POST',{});
          message(originalPaymentMessage(out));
        }));
      } else if (ref.needs_original_resume || ref.rejected_recovery_available) {
        const rejected=ref.rejected_recovery_available;
        const action=rejected?'核准恢复渠道已拒绝的原退款':'核准恢复原未发送退款';
        const warning=rejected?'上次已请求，渠道明确拒绝。确认仅恢复同一退款号和原核准金额？不会新建退款。':
          '确认恢复同一笔已经核准、尚未外发的原退款？不会增加金额。';
        card.append(button(action, async call => {
          if (!await dialog.confirm(warning)) return;
          const out = await call(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/resume-original`, 'POST', {});
          message('原退款排队状态：' + label(out.outcome));
        }));
      } else if (ref.channel === 'WECHAT_API' && ref.can_query_original) card.append(button('仅查询原单并对账', async call => {
        const out = await call(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/reconcile`, 'POST', {});
        message('原退款单查询结果：' + label(out.outcome));
      }));
      if (ref.channel === 'MANUAL_OFFLINE' || (ref.closed_manual_authorized_at && ref.status==='CLOSED')) card.append(button('录入已执行的线下凭证', async call => {
        const result=await dialog.form('录入已执行的线下凭证',[{label:'凭证号及处理说明',long:true,max:500}],'确认录入',`仅在线下退款已经完成后填写。确认已向顾客退还完整 ${yuan(ref.requested_fen)}？`);
        if(!result)return;const [voucher]=result;
        await call(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/manual-complete`, 'POST', {
          actual_refund_fen: ref.requested_fen, manual_voucher: voucher,
        });
      }));
      return card;
    }));
    if(ledgerResult.status==='rejected')throw ledgerResult.reason;
  }
  function acceptAdminSession(data) {
    if (typeof data.csrf_token !== 'string' || !data.csrf_token) throw new Error('无法确认管理会话');
    clearCapacity();
    csrf = data.csrf_token;
    if($('admin-synthetic'))$('admin-synthetic').hidden=!data.mock;
    epoch += 1;
    $('admin-password').value = '';
    $('admin-login').hidden = true; $('admin-actions').hidden = false; $('admin-workspace').hidden = false;
    announceSession(true);
  }
  $('admin-login').onsubmit = async event => {
    event.preventDefault();
    const submit = $('admin-login').querySelector('button[type=submit]');
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      const data = await api(adminPrefix + 'login', 'POST', {password: $('admin-password').value});
      acceptAdminSession(data);
      message('已登录；管理会话最多保留 30 分钟');
      await refresh();
    } catch (err) { message(err.message); }
    finally { submit.disabled = false; }
  };
  $('admin-query').onsubmit = async event => {
    event.preventDefault();
    try {
      const out = await api(`/api/hope/admin/refunds/${encodeURIComponent($('admin-refund-no').value.trim())}/reconcile`, 'POST', {});
      message('查询结果：' + label(out.outcome)); await refresh();
    } catch (err) { message(err.message); }
  };
  $('admin-refresh').onclick = () => refresh(false,true).catch(err => message(err.message));
  let flowNext = null, flowGeneration = 0;
  async function loadCashFlow(offset = 0) {
    const myEpoch = epoch, generation = ++flowGeneration;
    const params = new URLSearchParams({offset, undated: $('cash-flow-undated').checked});
    if ($('cash-flow-day').value) params.set('day', $('cash-flow-day').value);
    const undated=params.get('undated')==='true',key=(undated?'undated':params.get('day')||'')+'|'+offset;
    const old=lastFlow?.key===key?lastFlow:null;
    if(!old){lastFlow=null;$('cash-flow-items').textContent='';}
    $('cash-flow-next').disabled=true;
    noticeAt(flowStatus,old?'正在更新，保留上次成功数据。':'正在查询所选流水…');
    let data;
    try{data=await api('/api/hope/admin/cash-flow?' + params);}
    catch(err){
      if(epoch===myEpoch&&csrf&&generation===flowGeneration){
        flowNext=null;noticeAt(flowStatus,'资金流水查询失败：'+err.message+(old?'。保留上次成功 '+old.time:'。本次范围无结果。'),()=>loadCashFlow(offset).catch(e=>message(e.message)));
      }
      throw err;
    }
    if (epoch !== myEpoch || !csrf || generation !== flowGeneration) return;
    lastFlow={key:(data.undated?'undated':data.day)+'|'+offset,time:stamp()};
    noticeAt(flowStatus,'更新：'+lastFlow.time);
    if (data.day) $('cash-flow-day').value = data.day;
    const types={payment:'渠道收款',refund:'退款',split:'已分佣金'};
    const events=data.events.map(row=>[types[row.type]||'渠道事项',yuan(row.amount_fen),
      localTime(row.event_at),'原单尾号 '+String(row.out_trade_no||'—').slice(-8)].join(' · '));
    $('cash-flow-items').textContent = ['渠道收款 '+yuan(data.summary.payment.amount_fen)+' · 已分佣金 '+yuan(data.summary.split.amount_fen)
      +' · 退款 '+yuan(data.summary.refund.amount_fen),'净流量 '+yuan(data.net_amount_fen),...events].join('\n');
    flowNext = data.next_offset;
    $('cash-flow-next').disabled = flowNext === null;
  }
  $('cash-flow-form').onsubmit = e => { e.preventDefault(); loadCashFlow().catch(e=>message(e.message)); };
  $('cash-flow-next').onclick = () => {
    if (flowNext !== null) loadCashFlow(flowNext).catch(e=>message(e.message));
  };
  if ($('work-filter')) $('work-filter').onsubmit=e=>{e.preventDefault();refresh(true).catch(err=>message(err.message));};
  function clearAdminSession() {
    $('cash-flow-form').reset(); $('cash-flow-items').textContent='';
    flowNext=null; $('cash-flow-next').disabled=true;lastFlow=lastLedger=lastWork=null;
    ++workGeneration;workControls(false);
    noticeAt(flowStatus,'');noticeAt(ledgerStatus,'');noticeAt(workStatus,'');
    $('work-filter')?.reset();
    $('admin-message').textContent='';
    ledgerNext=null; ledgerOffset=0;
    clearCapacity();
    csrf = ''; epoch += 1; codeOverviewGeneration++;
    const overviewStamp=$('ops-code-meter-updated');
    overviewStamp.hidden=true;overviewStamp.dateTime='';overviewStamp.textContent='';
    $('ops-code-meter-status').textContent='';
    $('admin-password').value = ''; $('admin-refund-no').value = '';
    if($('admin-synthetic'))$('admin-synthetic').hidden=true;
    ['admin-refunds', 'admin-appeals', 'admin-ledger','admin-metrics','admin-work-items'].forEach(id => $(id)?.replaceChildren());
    $('admin-login').hidden = false; $('admin-actions').hidden = true; $('admin-workspace').hidden = true;
    announceSession(false);
  }
  function openLedger(offset){
    if (!csrf || parked) return;
    ledgerOffset=offset;
    refresh().catch(e=>message(e.message));
  }
  $('ledger-day').onchange=()=>openLedger(0);
  $('previous-exceptions').onclick=()=>openLedger(Math.max(0,ledgerOffset-50));
  $('next-exceptions').onclick=()=>{if(ledgerNext!==null)openLedger(ledgerNext);};
  $('admin-logout').onclick = async () => {
    const control = $('admin-logout');
    if (control.disabled) return;
    control.disabled = true;
    try {
      const response = await adminFetch(adminPrefix + 'logout', 'POST');
      if (!response.ok && response.status !== 401) throw new Error('未确认退出，请重试');
      if (csrf) clearAdminSession();
      message('已退出，管理会话已失效');
    } catch (_) {
      message('未确认退出，请重试');
    } finally { control.disabled = false; }
  };
  window.addEventListener('pagehide',()=>{parked=true;clearAdminSession();});
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
  function bootstrap(){
    const bootstrapEpoch = epoch;
    api(adminPrefix + 'session').then(data => {
      if (epoch !== bootstrapEpoch || parked || document.hidden) return;
      acceptAdminSession(data);
      return refresh();
    }).catch(() => {
      if (epoch === bootstrapEpoch + 1 && csrf) message('管理台数据未加载，请刷新');
    });
  }
  document.addEventListener('visibilitychange',()=>{
    if(parked)return;
    if(document.hidden){clearAdminSession();$('admin-login').hidden=true;}
    else{$('admin-login').hidden=false;bootstrap();}
  });
  bootstrap();
})();
