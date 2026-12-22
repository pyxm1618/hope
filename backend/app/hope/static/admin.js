'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const adminPrefix = '/api/hope/admin/';
  let csrf = '';
  let epoch = 0, parked = false;
  const stale = () => new Error('页面状态已更换，请刷新。');
  const message = text => { if(!parked)$('admin-message').textContent = text; };
  async function adminFetch(path, method = 'GET', body) {
    if (parked) throw stale();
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
    if (parked || myEpoch !== epoch) throw stale();
    if ([401,403].includes(resp.status) && csrf && path !== adminPrefix + 'login') {
      clearAdminSession();
    }
    return resp;
  }
  async function api(path, method = 'GET', body) {
    const myEpoch=epoch;
    const resp = await adminFetch(path, method, body);
    const data = await resp.json().catch(() => ({}));
    if (parked || myEpoch !== epoch) throw stale();
    if (!resp.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作未完成');
    return data;
  }
  window.HopeAdmin = Object.freeze({api, request:adminFetch, isSignedIn: () => Boolean(csrf)});
  function announceSession(signedIn) {
    document.dispatchEvent(new CustomEvent('hope:admin-session', {detail: {signedIn}}));
  }
  function button(label, action) {
    const btn = document.createElement('button');
    btn.className = 'btn small'; btn.textContent = label;
    btn.onclick = async () => {
      const myEpoch = epoch;
      btn.disabled = true;
      try { await action(); if (myEpoch === epoch) await refresh(); }
      catch (err) { if (myEpoch === epoch) message(err.message); }
      finally { btn.disabled = false; }
    };
    return btn;
  }
  let ledgerOffset = 0, ledgerNext = null, refreshGeneration = 0;
  async function refresh(closeWorkFilter=false, refreshCodes=false) {
    const myEpoch = epoch;
    const generation = ++refreshGeneration;
    const day = $('ledger-day').value;
    const filter=new URLSearchParams();
    for(const [key,id] of [['start','work-start'],['end','work-end'],['vendor_id','work-vendor'],['reason','work-reason']]) {
      const value=$(id)?.value; if(value) filter.set(key,value);
    }
    const inventoryScope=new URLSearchParams(refreshCodes?window.HopeCodeInventory?.scope()||{}:{});
    const metricsRequest=api('/api/hope/admin/metrics'+(inventoryScope.size?'?'+inventoryScope:''));
    if(refreshCodes)document.dispatchEvent(new CustomEvent('hope:code-inventory-refresh',
      {detail:{getTotals:()=>metricsRequest.then(data=>data.funnel.promo_codes)}}));
    const [queue, ledger, metrics] = await Promise.all([
      api('/api/hope/admin/financial-review-queue'+(filter.size?'?'+filter:'')), api('/api/hope/admin/reconciliation?offset=' + ledgerOffset + (day ? '&day=' + encodeURIComponent(day) : '')), metricsRequest,
    ]);
    if (myEpoch !== epoch || !csrf || generation !== refreshGeneration) return;
    $('ledger-day').value=ledger.day;
    ledgerNext=ledger.next_offset;
    $('previous-exceptions').disabled=ledgerOffset===0;
    $('next-exceptions').disabled=ledgerNext===null;
    const f=metrics.funnel,c=f.promo_codes;
    $('admin-metrics').textContent = (inventoryScope.size?'推广码按当前筛选；成交按全站。':'')+`已生成 ${c.generated}，实际已发 ${c.delivered}，历史已绑定 ${c.ever_bound}，当前可推广 ${c.available}，作废 ${c.disabled}。有效扫码 ${f.promo_scans}，推广成交 ${f.qualified_scan_paid_orders}，转化率 ${f.qualified_conversion_rate===null?'—':(100*f.qualified_conversion_rate).toFixed(1)+'%'}；全部付款 ${f.paid_orders}，买家封存 ${f.buyer_sealed}，同伴封存 ${f.companion_sealed}，已开封 ${f.opened_wishes}。`;
    $('admin-ledger').textContent = JSON.stringify(ledger, null, 2);
    document.dispatchEvent(new CustomEvent('hope:metrics', {detail:metrics}));
    const list=$('admin-work-items');
    if(list) {
      const when = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'short'});
      const rows=queue.items||[];
      const title=$('ops-case-heading');
      if(title)title.textContent=(filter.size?'筛选后未结项':'全站未结项')+' · '+(queue.truncated?'超过 100':rows.length)+' 笔';
      const reasonName=item=>$('work-reason')?.querySelector?.('option[value="'+item.reason+'"]')?.textContent || item.reason;
      const reason=filter.get('reason');
      document.dispatchEvent(new CustomEvent('hope:work-scope',{
        detail:{filters:Object.fromEntries(filter),reasonLabel:reason?reasonName({reason}):''},
      }));
      if(closeWorkFilter)window.HopeReports.closeFilter($('work-filter'));
      const show=item=>document.dispatchEvent(new CustomEvent('hope:work-selection',{
        detail:item?{...item, reason_label:reasonName(item)}:null,
      }));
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
            item.seen?when.format(new Date(item.seen)):'—',item.status]){
            const cell=document.createElement('td');cell.textContent=value;row.append(cell);
          }
          const cell=document.createElement('td'),a=document.createElement('a');
          a.href=item.target;a.textContent='查看详情 ›';
          if(['#admin-appeals','#admin-refunds'].includes(item.target))a.onclick=e=>{
            e.preventDefault();
            const block=$(item.target.slice(1));
            const detail=block.closest('details');
            if(detail)detail.open=true;
            block.scrollIntoView({block:'nearest'});
          };
          const inspect=document.createElement('button');inspect.type='button';inspect.textContent='查看摘要';inspect.onclick=()=>show(item);
          if(item.status==='UNFREEZE_QUERY_ONLY'){
            const recheck=button('只查询原解冻单',async()=>{
              const r=await api('/api/hope/admin/orders/'+encodeURIComponent(item.out_trade_no)+'/recheck-residual','POST',{});
              message('原解冻单核对结果：'+r.outcome);
            });cell.append(inspect,recheck);
          }else if(item.reason==='ORDER_CLOSE_REVIEW'){
            a.removeAttribute('href');const retry=button('重新向微信核对原单',async()=>{
              const result=await api('/api/hope/admin/orders/'+encodeURIComponent(item.out_trade_no)+'/recheck-close','POST',{});
              alert(result.status==='CLOSE_RETRY'?'微信仍未确认，保留原单，不释放资格。':'原单核对结果：'+result.status);
            });cell.append(inspect,retry);
          }else cell.append(inspect,a);row.append(cell);body.append(row);
        }
        table.append(body);list.replaceChildren(table);
      }
      if(queue.truncated){const p=document.createElement('p');p.textContent='超过 100 项，请缩小范围查看其余事项。';list.append(p);}
    }
    $('admin-appeals').replaceChildren(...queue.appeals.map(ap => {
      const card = document.createElement('div'); card.className = 'subcard';
      const info = document.createElement('p');
      info.textContent = `${ap.appeal_no} · ${ap.out_trade_no} · ${ap.status}\n${ap.reason_code}：${ap.reason_detail}`;
      card.append(info);
      if(ap.reason_code==='REQUEST_LATE_FULFILLMENT' && ['SUBMITTED','UNDER_REVIEW'].includes(ap.status))
        card.append(button('核实后补发原单',async()=>{
          const note=prompt('请记录核实原买家申请、无重复订单的依据。不会延长原期限。');
          if(!note?.trim())return;
          await api('/api/hope/admin/appeals/'+encodeURIComponent(ap.appeal_no)+'/review','POST',
            {decision:'FULFILL_ORIGINAL',resolution_note:note});
        }));
      card.append(button('核准退款', async () => {
        const value = prompt('核准退款金额（整数分；以订单剩余可退额度为准）：');
        if (value === null) return;
        const amount = Number(value);
        if (!Number.isSafeInteger(amount) || amount <= 0) throw new Error('请输入正整数分');
        const note = prompt('审核依据和处理说明：') || '';
        if (!confirm(`确认核准 ${amount} 分退款？在途分账未核清时服务端会阻止核准。`)) return;
        await api(`/api/hope/admin/appeals/${encodeURIComponent(ap.appeal_no)}/review`, 'POST', {
          decision: 'APPROVE_REFUND', approved_refund_fen: amount, resolution_note: note,
        });
        message(ap.exceeds_365_days ? '已登记线下退款待办，请执行后留存凭证' : '已登记原单退款，等待供应商结果');
      }));
      card.append(button('驳回申诉', async () => {
        const note = prompt('请填写核实依据与驳回说明：');
        if (!note || !confirm('确认驳回该申诉？')) return;
        await api(`/api/hope/admin/appeals/${encodeURIComponent(ap.appeal_no)}/review`, 'POST', {
          decision: 'REJECT', resolution_note: note,
        });
      }));
      return card;
    }));
    $('admin-refunds').replaceChildren(...queue.refunds.map(ref => {
      const card = document.createElement('div'); card.className = 'subcard';
      const info = document.createElement('p');
      info.textContent = `${ref.out_refund_no} · ${ref.status} · 核准 ${ref.requested_fen} 分\n`
        + (ref.manual_check_required ? '需要人工核查。' : '')
        + (ref.next_query_at ? `低频任务 ${ref.slow_job_status}，下次：${ref.next_query_at}。` : '')
        + (ref.last_error ? `\n${ref.last_error}` : '');
      card.append(info);
      if (ref.last_error === 'REFUND_WAITING_FOR_UNFREEZE' && ref.needs_original_resume) {
        card.append(button('只查询原解冻单', async () => {
          const out=await api(`/api/hope/admin/orders/${encodeURIComponent(ref.out_trade_no)}/recheck-residual`,'POST',{});
          message('原解冻单核对结果：'+out.outcome);
        }));
      }
      if (ref.needs_original_resume && !ref.channel_payment_verified) {
        card.append(button('只核实历史原单实付', async () => {
          const out=await api(`/api/hope/admin/orders/${encodeURIComponent(ref.out_trade_no)}/verify-original-payment`,'POST',{});
          message('实付核对：'+out.status+'。此操作不发送退款。');
        }));
      } else if (ref.needs_original_resume) {
        card.append(button('核准恢复原未发送退款', async () => {
          if (!confirm('确认恢复同一笔已经核准、尚未外发的原退款？不会增加金额。')) return;
          const out = await api(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/resume-original`, 'POST', {});
          message('原退款排队状态：' + out.outcome);
        }));
      } else if (ref.channel === 'WECHAT_API' && ref.can_query_original) card.append(button('仅查询原单并对账', async () => {
        const out = await api(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/reconcile`, 'POST', {});
        message('原退款单查询结果：' + out.outcome);
      }));
      else if (ref.channel === 'MANUAL_OFFLINE') card.append(button('录入已执行的线下凭证', async () => {
        const voucher = prompt('线下退款已实际完成后，填写凭证号及处理说明：');
        if (!voucher || !confirm(`确认已向顾客退还完整 ${ref.requested_fen} 分？`)) return;
        await api(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/manual-complete`, 'POST', {
          actual_refund_fen: ref.requested_fen, manual_voucher: voucher,
        });
      }));
      return card;
    }));
  }
  function acceptAdminSession(data) {
    if (typeof data.csrf_token !== 'string' || !data.csrf_token) throw new Error('无法确认管理会话');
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
      message('查询结果：' + out.outcome); await refresh();
    } catch (err) { message(err.message); }
  };
  $('admin-refresh').onclick = () => refresh(false,true).catch(err => message(err.message));
  let flowNext = null, flowGeneration = 0;
  async function loadCashFlow(offset = 0) {
    const myEpoch = epoch, generation = ++flowGeneration;
    const params = new URLSearchParams({offset, undated: $('cash-flow-undated').checked});
    if ($('cash-flow-day').value) params.set('day', $('cash-flow-day').value);
    const data = await api('/api/hope/admin/cash-flow?' + params);
    if (epoch !== myEpoch || !csrf || generation !== flowGeneration) return;
    if (data.day) $('cash-flow-day').value = data.day;
    $('cash-flow-items').textContent = JSON.stringify(data, null, 2);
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
    flowNext=null; $('cash-flow-next').disabled=true;
    $('work-filter')?.reset();
    $('admin-message').textContent='';
    ledgerNext=null; ledgerOffset=0;
    csrf = ''; epoch += 1;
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
  const bootstrapEpoch = epoch;
  api(adminPrefix + 'session').then(data => {
    if (epoch !== bootstrapEpoch) return;
    acceptAdminSession(data);
    return refresh();
  }).catch(() => {
    if (epoch === bootstrapEpoch + 1 && csrf) message('管理台数据未加载，请刷新');
  });
})();
