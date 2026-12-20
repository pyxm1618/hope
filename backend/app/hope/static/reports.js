'use strict';
(() => {
  const states = new Map();
  function dispose(el) {
    if (states.has(el)) { states.get(el)(); states.delete(el); }
    el.replaceChildren();
  }
  const node = (tag, text) => {
    const x = document.createElement(tag);
    if (text !== undefined) x.textContent = text;
    return x;
  };
  const heading = {
    order_no:'原单号', channel:'渠道',source:'来源',batch:'批次',code:'码号',seats:'套餐人数',
    payment:'支付状态',payout:'分账状态',paid_at:'支付时间',moment:'归集或成功时间',row_id:'编号',
    amount_fen:'金额（分）',customer_fen:'顾客金额（分）',refund_fen:'成功退款（分）',
    expected_fen:'应分（分）',transaction_id:'微信交易号',split_no:'分账单号',
    receiver_detail_no:'接收明细号',anomaly_reason:'差异原因',external_no:'外部编号',event_type:'事件类型',
    case_ref:'工单关联编号',vendor_id:'摊主编号',batch_id:'批次编号',label:'码标签',code_status:'码状态',
    delivered_at:'交付时间',bound_at:'绑定时间',visits:'有效访问',visitors:'去重人数',converted_visits:'成交访问',
    paid_count:'付款笔数',settled_fen:'已到账（分）',processing_fen:'处理中（分）',verify_fen:'待核实（分）',

  };
  const times = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'medium'});
  function mount(el, vendor, request) {
    if (!el) return;
    dispose(el);
    const prefix='/api/hope/'+(vendor?'vendor':'admin')+'/reports/';
    let generation=0, stopped=false, running=false, cursor=null, lastOk=null, retry=10000, timer;
    states.set(el,()=>{stopped=true;generation++;clearTimeout(timer);document.removeEventListener('visibilitychange',visibility);});
    const details=node('details');details.append(node('summary','期间经营与资金流水'));
    const form=node('form'); details.append(form);
    function field(label,name,type='text',choices) {
      const l=node('label',label+' ');
      const ctl=node(choices?'select':'input');ctl.name=name;
      if(choices) for(const [value,text] of choices){const opt=node('option',text);opt.value=value;ctl.append(opt);}
      else ctl.type=type;
      l.append(ctl);form.append(l,document.createTextNode(' '));return ctl;
    }
    const view=field('视图','view','',[['orders','按原支付日'],['funds','按事件成功日'],['codes','推广码与期间活动']]);
    field('开始日','start','date');field('结束日（含）','end','date');
    field('开始时刻（可替代日期）','from_time','datetime-local');field('结束时刻（不含）','to_time','datetime-local');
    field('批次','batch');field('批次编号','batch_id','number');field('推广码','code');if(!vendor) field('摊主编号','vendor_id','number');
    field('来源','source','',[['','不限'],['DIRECT_SCAN','推广扫码'],['ORGANIC','自然'],['SHARE','分享'],['RENEWAL','续购']]);
    field('套餐人数','seats','number');
    field('支付状态','payment','',[['','不限'],...['PAID','REFUNDED','UNPAID','CLOSED','ANOMALY_REVIEW'].map(k=>[k,k])]);
    field('分账状态','payout','',[['','不限'],...['PROCESSING','VERIFY','SETTLED','CANCELLED','NONE'].map(k=>[k,k])]);
    field('事件类型','event','',[['','不限'],['PAYMENT','支付'],['SPLIT','分账'],['REFUND','退款']]);
    field('仅待核日期（流水）','undated','checkbox').value='true';
    field(vendor?'工单关联编号':'完整原单号或外部编号','search');
    const refresh=node('button','查询');refresh.type='submit';form.append(refresh);
    const exportBtn=node('button','下载本筛选的 CSV');exportBtn.type='button';form.append(exportBtn);
    const next=node('button','下一页');next.type='button';next.disabled=true;form.append(next);
    const status=node('p');status.setAttribute('role','status');details.append(status);
    const summary=node('pre');details.append(summary);
    const dataTable=node('table');details.append(dataTable);el.append(details);
    let snapshotQuery=new URLSearchParams();
    function params() {
      const p=new URLSearchParams([...new FormData(form)].filter(([k,v])=>k!=='view' && v!==''));
      if(view.value!=='funds'){p.delete('event');p.delete('undated');}
      return p;
    }
    function schedule() {
      clearTimeout(timer);
      if(!stopped && details.open && !document.hidden) timer=setTimeout(()=>load(false,true),retry);
    }
    async function load(page=false, auto=false) {
      if (!el.isConnected) {dispose(el);return;}
      if (stopped || (running && auto)) {schedule();return;}
      running=true;
      const token=++generation;
      if(!page && !auto) snapshotQuery=params();
      const p=new URLSearchParams(snapshotQuery);
      if(page && cursor) p.set('cursor',cursor);
      try {
        const response=await request(prefix+view.value+'?'+p);
        const result=await response.json();
        if(!response.ok) throw new Error(typeof result.detail==='string'?result.detail:'暂时无法查询');
        if(stopped || generation!==token) return;
        cursor=result.next_cursor;next.disabled=!cursor;
        lastOk=times.format(new Date(result.as_of));
        status.textContent='上次更新：'+lastOk+'（北京时间）'+(result.items.length?'':'，无匹配数据');
        summary.textContent=JSON.stringify(result.summary,null,2);
        const thead=node('thead'), head=node('tr'), tbody=node('tbody');
        const cols=Object.keys(result.items[0]||{}).filter(k=>heading[k]);
        for(const k of cols) head.append(node('th',heading[k]));thead.append(head);
        for(const item of result.items) {
          const r=node('tr');
          for(const k of cols){
            const cell=node('td');
            if(vendor && k==='case_ref' && item[k]){
              const a=node('a',item[k]);a.href='/h5/cases?role=vendor&ref='+encodeURIComponent(item[k]);cell.append(a);
            } else cell.textContent=item[k]===null?'待核':(['moment','paid_at','delivered_at','bound_at'].includes(k)?times.format(new Date(item[k])):String(item[k]));
            r.append(cell);
          }
          tbody.append(r);
        }
        dataTable.replaceChildren(thead,tbody); retry=10000;
      } catch(err) {
        if(!stopped && generation===token){status.textContent=(lastOk?'查询失败，保留上次数据 '+lastOk+'：':'查询失败：')+err.message; retry=Math.min(retry*2,120000);}
      } finally {
        if(generation===token){running=false;schedule();}
      }
    }
    function visibility(){ clearTimeout(timer);if(!document.hidden && details.open && el.isConnected) load(false,true); }
    document.addEventListener('visibilitychange',visibility);
    details.ontoggle=()=>{if(details.open) load();else clearTimeout(timer);};
    form.onsubmit=e=>{e.preventDefault();load();};
    next.onclick=()=>load(true);
    exportBtn.onclick=async()=>{
      const epoch=generation;exportBtn.disabled=true;
      try {
        const response=await request(prefix+view.value+'/export?'+params());
        if(!response.ok) throw new Error((await response.json()).detail||'导出失败');
        const blob=await response.blob();
        if(stopped || epoch!==generation || !el.isConnected) return;
        const url=URL.createObjectURL(blob), a=node('a');a.href=url;a.download='hope_report.csv';
        document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
      } catch(err) {if(!stopped) status.textContent=err.message;}
      finally {exportBtn.disabled=false;}
    };
  }
  function adminSession(signedIn) {
    const el=document.getElementById('hope-period-reports');
    if(!el) return;
    if(signedIn) mount(el,false,path=>fetch(path,{cache:'no-store',credentials:'same-origin'}));
    else dispose(el);
  }
  document.addEventListener('hope:admin-session',e=>adminSession(Boolean(e.detail?.signedIn)));
  if (window.HopeAdmin?.isSignedIn()) adminSession(true);
  window.HopeReports={mount,clear:()=>{for(const el of states.keys()) dispose(el);}};
})();
