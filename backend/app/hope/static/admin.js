'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const adminPrefix = '/api/hope/admin/';
  let csrf = '';
  let epoch = 0;
  const message = text => { $('admin-message').textContent = text; };
  async function adminFetch(path, method = 'GET', body) {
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
    if (resp.status === 401 && csrf && myEpoch === epoch && path !== adminPrefix + 'login') {
      clearAdminSession();
    }
    return resp;
  }
  async function api(path, method = 'GET', body) {
    const resp = await adminFetch(path, method, body);
    const data = await resp.json().catch(() => ({}));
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
  async function refresh(closeWorkFilter=false) {
    const myEpoch = epoch;
    const generation = ++refreshGeneration;
    const day = $('ledger-day').value;
    const filter=new URLSearchParams();
    for(const [key,id] of [['start','work-start'],['end','work-end'],['vendor_id','work-vendor'],['reason','work-reason']]) {
      const value=$(id)?.value; if(value) filter.set(key,value);
    }
    const [queue, ledger, metrics] = await Promise.all([
      api('/api/hope/admin/financial-review-queue'+(filter.size?'?'+filter:'')), api('/api/hope/admin/reconciliation?offset=' + ledgerOffset + (day ? '&day=' + encodeURIComponent(day) : '')), api('/api/hope/admin/metrics'),
    ]);
    if (myEpoch !== epoch || !csrf || generation !== refreshGeneration) return;
    $('ledger-day').value=ledger.day;
    ledgerNext=ledger.next_offset;
    $('previous-exceptions').disabled=ledgerOffset===0;
    $('next-exceptions').disabled=ledgerNext===null;
    const f=metrics.funnel,c=f.promo_codes;
    $('admin-metrics').textContent = `已生成 ${c.generated}，实际已发 ${c.delivered}，历史已绑定 ${c.ever_bound}，当前可推广 ${c.available}，作废 ${c.disabled}。有效扫码 ${f.promo_scans}，推广成交 ${f.qualified_scan_paid_orders}，转化率 ${f.qualified_conversion_rate===null?'—':(100*f.qualified_conversion_rate).toFixed(1)+'%'}；全部付款 ${f.paid_orders}，买家封存 ${f.buyer_sealed}，同伴封存 ${f.companion_sealed}，已开封 ${f.opened_wishes}。`;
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
          cell.append(inspect,a);row.append(cell);body.append(row);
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
      if (ref.channel === 'WECHAT_API') card.append(button('仅查询原单并对账', async () => {
        const out = await api(`/api/hope/admin/refunds/${encodeURIComponent(ref.out_refund_no)}/reconcile`, 'POST', {});
        message('原退款单查询结果：' + out.outcome);
      }));
      else card.append(button('录入已执行的线下凭证', async () => {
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
  $('admin-refresh').onclick = () => refresh().catch(err => message(err.message));
  function promoForm(id, handler) {
    $(id).onsubmit = async e => {
      e.preventDefault();
      if (!csrf) return;
      const button = $(id).querySelector('button[type=submit]');
      if (button.disabled) return;
      button.disabled = true;
      const myEpoch = epoch;
      try { await handler(() => myEpoch === epoch && Boolean(csrf)); }
      catch (err) { if (myEpoch === epoch) message(err.message); }
      finally { button.disabled = false; }
    };
  }
  function clearPrivateLinks() {
    $('promo-private-links').replaceChildren();
    $('promo-private').hidden = true;
  }
  function showPrivateLinks(items) {
    clearPrivateLinks();
    for (const item of items) {
      if (typeof item.private_activation_url !== 'string' || !item.private_activation_url) continue;
      const row = document.createElement('label');
      row.className = 'subcard';
      const identity = document.createElement('span');
      identity.textContent = `推广码 ${item.code} 的私密激活链接（点击输入框全选）：`;
      const value = document.createElement('input');
      value.type = 'text'; value.readOnly = true; value.autocomplete = 'off';
      value.spellcheck = false; value.value = item.private_activation_url;
      value.addEventListener('focus', () => value.select());
      row.append(identity, value);
      $('promo-private-links').append(row);
    }
    $('promo-private').hidden = !$('promo-private-links').childElementCount;
  }
  promoForm('promo-create', async active => {
    const batch = $('promo-batch').value.trim();
    const prefix = $('promo-prefix').value.trim();
    const count = Number($('promo-count').value);
    const days = $('promo-days').valueAsNumber;
    if (!batch || !prefix) throw new Error('请填写批次名称与编号前缀');
    if (!confirm(`为「${batch}」生成 ${count} 个推广码？`)) return;
    const out = await api('/api/hope/admin/promo-batches', 'POST', {
      batch_name: batch, prefix, count, expires_in_days: Number.isNaN(days) ? null : days,
    });
    if (!active()) return;
    $('promo-download-batch').value = batch;
    showPrivateLinks(out.items);
    message(`「${batch}」已生成 ${out.items.length} 个推广码，可下载公开推广码 ZIP。`);
    await refresh();
  });
  promoForm('promo-download', async active => {
    const batch = $('promo-download-batch').value.trim();
    if (!batch) throw new Error('请填写批次名称');
    const response = await adminFetch(adminPrefix+'promo-batches/'+encodeURIComponent(batch)+'/zip');
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : '下载未完成');
    }
    const blob = await response.blob();
    if (!active()) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href=url; link.download='hope_'+batch.replace(/[^\p{L}\p{N}._-]/gu,'_')+'.zip';
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  });
  promoForm('promo-disable', async active => {
    const code = $('promo-disable-code').value.trim();
    const reason = $('promo-disable-reason').value.trim();
    if (!code || !reason) throw new Error('请填写推广码及停用原因');
    if (!confirm(`停用推广码「${code}」？已有订单不会转移。`)) return;
    await api('/api/hope/admin/promo/'+encodeURIComponent(code)+'/disable','POST',{reason});
    if (!active()) return;
    $('promo-disable').reset(); message('已停用推广码'); await refresh();
  });
  $('vendor-attest').onsubmit = async e => {
    e.preventDefault();
    const code=$('attest-code').value.trim(), evidence=$('attest-ref').value.trim();
    if(!code || !evidence || !confirm('确认已完成此摊主的线下身份核验？')) return;
    try {
      await api('/api/hope/admin/promo-codes/'+encodeURIComponent(code)+'/attest','POST',{evidence_ref:evidence});
      $('vendor-attest').reset(); message('已登记核验'); await refresh();
    } catch(err) { message(err.message); }
  };
  $('ledger-day').onchange=()=>{ledgerOffset=0;refresh().catch(e=>message(e.message));};
  $('previous-exceptions').onclick=()=>{ledgerOffset=Math.max(0,ledgerOffset-50);refresh().catch(e=>message(e.message));};
  $('next-exceptions').onclick=()=>{if(ledgerNext!==null){ledgerOffset=ledgerNext;refresh().catch(e=>message(e.message));}};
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
    ['vendor-attest','promo-create','promo-download','promo-disable'].forEach(id=>$(id).reset());
    clearPrivateLinks();
    csrf = ''; epoch += 1;
    $('admin-password').value = ''; $('admin-refund-no').value = '';
    ['admin-refunds', 'admin-appeals', 'admin-ledger','admin-metrics','admin-work-items'].forEach(id => $(id)?.replaceChildren());
    $('admin-login').hidden = false; $('admin-actions').hidden = true; $('admin-workspace').hidden = true;
    announceSession(false);
  }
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
  const bootstrapEpoch = epoch;
  api(adminPrefix + 'session').then(data => {
    if (epoch !== bootstrapEpoch) return;
    acceptAdminSession(data);
    return refresh();
  }).catch(() => {
    if (epoch === bootstrapEpoch + 1 && csrf) message('管理台数据未加载，请刷新');
  });
})();
