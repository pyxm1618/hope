'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let token = '';
  let epoch = 0;
  const message = text => { $('admin-message').textContent = text; };
  async function api(path, method = 'GET', body) {
    const resp = await fetch(path, {
      method, cache: 'no-store', credentials: 'omit',
      headers: { ...(token ? { Authorization: 'Bearer ' + token } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作未完成');
    return data;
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
  async function refresh() {
    const myEpoch = epoch;
    const [queue, ledger] = await Promise.all([
      api('/api/hope/admin/financial-review-queue'), api('/api/hope/admin/reconciliation'),
    ]);
    if (myEpoch !== epoch || !token) return;
    $('admin-ledger').textContent = JSON.stringify(ledger, null, 2);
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
  $('admin-login').onsubmit = async event => {
    event.preventDefault();
    try {
      const data = await api('/api/hope/admin/login', 'POST', { password: $('admin-password').value });
      token = data.token; epoch += 1;
      $('admin-password').value = '';
      $('admin-login').hidden = true; $('admin-actions').hidden = false; $('admin-workspace').hidden = false;
      await refresh(); message('已登录；凭证仅保存在本页内存中');
    } catch (err) { message(err.message); }
  };
  $('admin-query').onsubmit = async event => {
    event.preventDefault();
    try {
      const out = await api(`/api/hope/admin/refunds/${encodeURIComponent($('admin-refund-no').value.trim())}/reconcile`, 'POST', {});
      message('查询结果：' + out.outcome); await refresh();
    } catch (err) { message(err.message); }
  };
  $('admin-refresh').onclick = () => refresh().catch(err => message(err.message));
  $('admin-logout').onclick = () => {
    token = ''; epoch += 1;
    $('admin-password').value = ''; $('admin-refund-no').value = '';
    ['admin-refunds', 'admin-appeals', 'admin-ledger'].forEach(id => $(id).replaceChildren());
    $('admin-login').hidden = false; $('admin-actions').hidden = true; $('admin-workspace').hidden = true;
    message('已退出并清空待办');
  };
})();
