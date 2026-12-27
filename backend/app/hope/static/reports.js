'use strict';
(() => {
  const states = new Map();
  function dispose(el) {
    if (states.has(el)) { states.get(el)(); states.delete(el); }
    el.replaceChildren();
  }
  const node = (tag, text, classes) => {
    const x = document.createElement(tag);
    if (text !== undefined) x.textContent = text;
    if(classes)x.className=classes;
    return x;
  };
  function closeFilter(form) {
    const fold=form.closest('.op-filter-fold');
    if(!fold?.open)return;
    const restoreFocus=form.contains(document.activeElement);
    fold.open=false;
    if(restoreFocus)fold.querySelector('summary').focus({preventScroll:true});
  }
  const heading = {
    order_no:'原单号', channel:'渠道',source:'来源',batch:'批次',code:'码号',seats:'套餐人数',
    payment:'支付状态',payout:'分账状态',paid_at:'支付时间',split_at:'到账时间（微信接收成功）',moment:'归集或成功时间',row_id:'编号',
    amount_fen:'金额（分）',customer_fen:'顾客金额（分）',refund_fen:'成功退款（分）',
    quoted_commission_fen:'佣金报价快照（分）',absorbed_fen:'平台承担佣金成本（分）',expected_fen:'应分（分）',transaction_id:'微信交易号',split_no:'分账单号',
    receiver_detail_no:'接收明细号',anomaly_reason:'差异原因',external_no:'外部编号',event_type:'事件类型',
    case_ref:'工单关联编号',vendor_id:'摊主编号',batch_id:'批次编号',label:'码标签',code_status:'码状态',
    delivered_at:'交付时间',bound_at:'绑定时间',visits:'有效访问',visitors:'去重人数',converted_visits:'成交访问',vendor_name:'摊位',gross_fen:'成交额（分）',conversion_rate:'扫码成交率',
    paid_count:'付款笔数',settled_fen:'已到账（分）',processing_fen:'处理中（分）',verify_fen:'待核实（分）',

  };
  const dateOnly = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
  const beijingStamp = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const times = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'medium',timeStyle:'medium'});
  // A drill-through is the scope of the displayed receipt, not the
  // currently edited form or a fresh server default after midnight.
  function scopeFilters(data) {
    const f=data.filters||{},scope={};
    for(const key of ['batch','batch_id','vendor_id','code','source','seats','payment','payout','search'])
      if(f[key]!=null&&f[key]!=='')scope[key]=f[key];
    if(data.range_mode==='ORDER_LIFETIME'){
      scope.crossday=true;
    }else if(f.start&&f.end){
      scope.start=f.start;scope.end=f.end;
    }else if(data.from&&data.to){
      scope.from_time=data.from;scope.to_time=data.to;
    }
    if(f.undated)scope.undated=true;
    if(f.event)scope.event=f.event;
    return scope;
  }
  // A missing end date means Beijing 'today'. Store its actual receipt
  // date with the last successful query, so yesterday's implicit range
  // cannot masquerade as today's failed refresh.
  function scopeKey(view,query,data=null){
    const q=new URLSearchParams(query);q.sort();
    const implicit=!q.has('end')&&!q.has('from_time')&&q.get('crossday')!=='true';
    const day=implicit?dateOnly.format(data?.to?new Date(Date.parse(data.to)-1):new Date()):'';
    return view+'?'+q+'#'+day;
  }
  function applyFilters(form,filters,clear=false){
    if(clear)for(const ctl of form.elements){
      if(!ctl.name||ctl.name==='view')continue;
      if(ctl.type==='checkbox')ctl.checked=false;
      else ctl.value=ctl.name==='sort'?'recent':'';
    }
    for(const [key,value] of Object.entries(filters)){
      const ctl=form.elements[key];
      if(ctl?.type==='checkbox')ctl.checked=Boolean(value);
      else if(ctl?.type==='datetime-local'&&typeof value==='string'&&/(?:Z|[+-]\d{2}:\d{2})$/i.test(value)){
        const instant=new Date(value);
        if(Number.isFinite(instant.getTime())){
          const part=Object.fromEntries(beijingStamp.formatToParts(instant).map(p=>[p.type,p.value]));
          ctl.value=`${part.year}-${part.month}-${part.day}T${part.hour}:${part.minute}:${part.second}`;
        }
      }else if(ctl)ctl.value=value;
    }
  }
  const beijingDay=value=>{
    const when=new Date(value);
    return value!=null&&Number.isFinite(+when)?dateOnly.format(when):null;
  };
  // Totals are from the whole authorized snapshot, not the page of rows.
  // A known sum of zero cannot distinguish missing payer_total from true zero.
  function customerPaidReceipt(paid,known,unknown){
    if(![paid,known,unknown].every(Number.isInteger)||paid<0||known<0||unknown<0||unknown>paid)
      return '实付口径待核实';
    if(!paid)return '无确认付款原单';
    if(unknown===paid)return '待核实（'+unknown+' 笔，尚无已核实实付）';
    const amount='¥'+(known/100).toFixed(2);
    return unknown?'已核实 '+amount+'，另有 '+unknown+' 笔待核':amount;
  }
  function orderMetricInfo(metric){
    return typeof metric==='string'?{kind:metric}:metric||{};
  }
  const contributor={
    known_customer_fen:r=>r.paid_verified===true,
    refund_fen:r=>r.paid_verified===true&&r.refund_fen>0,
    expected_fen:r=>r.paid_verified===true&&r.expected_fen>0,
    reference_balance_fen:r=>r.paid_verified===true,
    non_promo_count:r=>r.paid_verified===true&&typeof r.source==='string'&&r.source!=='DIRECT_SCAN',
    vendor_gross:r=>r.paid_verified===true&&r.source==='DIRECT_SCAN',
    vendor_settled:r=>r.paid_verified===true&&r.source==='DIRECT_SCAN'&&r.payout==='SETTLED',
  };
  const metricLabels={
    known_customer_fen:'顾客实付',refund_fen:'成功退款',expected_fen:'应分佣金',
    reference_balance_fen:'参考余额',non_promo_count:'非推广确认支付',
    vendor_gross:'推广成交额',vendor_settled:'已到账佣金',
  };
  function mount(el, vendor, request, options = {}) {
    if (!el) return;
    const existing=states.get(el);
    // Workbench drill entry can target an already mounted panel. Reuse its
    // controller: matching scope retains the snapshot on failure; changed
    // filters go through the same explicit old-data clearing guard.
    if(options.filters&&options.view&&existing?.reportView===options.view){
      existing.requery(options.filters,options.orderMetric);return;
    }
    dispose(el);
    options.onClear?.();
    const prefix='/api/hope/'+(vendor?'vendor':'admin')+'/reports/';
    let generation=0, stopped=false, cursor=null, lastOk=null, lastOkKey=null, snapshot=null, frozenView=null;
    const stop=()=>{stopped=true;generation++;};
    states.set(el,stop);
    const details=node(options.view?'div':'details');
    if(!options.view) details.append(node('summary','期间经营与资金流水'));
    const form=node('form');
    if(options.view) form.className='op-filters op-report-filters';
    if(options.toolbar) options.toolbar.replaceChildren(form);
    else details.append(form);
    const advanced=options.view?node('details',undefined):null, advancedFields=options.view?node('div'):null;
    if(advanced){
      advanced.className='op-more';
      advanced.append(node('summary','更多筛选'),advancedFields);
    }
    const primary={
      orders:['start','end','search','source'],
      funds:['start','end','search','event'],
      codes:['start','end','batch','code'],
      vendors:['start','end','sort','vendor_id'],
    }[options.view]||[];
    function field(label,name,type='text',choices) {
      const l=node('label',label+' ');
      if(options.view)l.dataset.filter=name;
      const ctl=node(choices?'select':'input');ctl.name=name;
      if(choices) for(const [value,text] of choices){const opt=node('option',text);opt.value=value;ctl.append(opt);}
      else ctl.type=type;
      const parent=advanced && name!=='view' && !primary.includes(name)?advancedFields:form;
      if(options.view && name==='search') {
        ctl.placeholder='原单或查询编号';
        l.firstChild.textContent='';
        ctl.setAttribute('aria-label',label);
      }
      l.append(ctl);parent.append(l,document.createTextNode(' '));return ctl;
    }
    const controlClass=vendor?'j-vendor-report-action':undefined;
    const view=field('视图','view','',[['orders','按原支付日'],['funds','按事件成功日'],['codes','推广码与期间活动'],...(!vendor?[['vendors','摊位业绩排行']]:[])]);
    if(options.view){view.value=options.view;view.parentElement.hidden=true;}
    const start=field('开始日','start','date'), end=field('结束日（含）','end','date');
    const bj = (d) => dateOnly.format(d);
    const setDates = (from,to) => {
      start.value=bj(from);end.value=bj(to);
      form.elements.from_time.value='';form.elements.to_time.value='';
    };
    for(const [label,lag,span] of [['今天',0,0],['昨天',1,0],['近 7 天',0,6]]) {
      const b=node('button',label,controlClass); b.type='button';
      b.onclick=()=>{const to=Date.now()-lag*86400000; setDates(new Date(to-span*86400000),new Date(to));form.requestSubmit(refresh);};
      (advancedFields||form).append(b);
    }
    if (!vendor && (!options.view || ['codes','vendors'].includes(options.view))) field(options.view==='codes'?'推广码排序':'摊位排序','sort','',[['recent','最近'],['paid_count','成交笔数'],['gross','成交额'],['verify','待核金额']]);
    field('开始时刻（可替代日期）','from_time','datetime-local');field('结束时刻（不含）','to_time','datetime-local');
    field('批次','batch');field('批次编号','batch_id','number');field('推广码','code');if(!vendor) field('摊主编号','vendor_id','number');
    field('来源','source','',[['','不限'],['DIRECT_SCAN','推广扫码'],['ORGANIC','自然'],['SHARE','分享'],['RENEWAL','续购']]);
    field('套餐人数','seats','number');
    field('支付状态','payment','',[['','不限'],...Object.entries({PAID:'已支付',REFUNDED:'已退款',UNPAID:'待支付',CLOSED:'已关闭',ANOMALY_REVIEW:'付款待核实'})]);
    field('分账状态','payout','',[['','不限'],...Object.entries({PROCESSING:'处理中',VERIFY:'待核实',SETTLED:'已到账',CANCELLED:'佣金已取消',NONE:'不计佣'})]);
    const fundsFilters=!options.view||options.view==='funds';
    if(fundsFilters)field('事件类型','event','',[['','不限'],['PAYMENT','支付'],['SPLIT','分账'],['REFUND','退款']]);
    if(fundsFilters)field('仅待核日期（流水）','undated','checkbox').value='true';
    const search = field(vendor?'工单关联编号':'原单、摊主查询编号或外部编号','search');
    const crossday = vendor||!fundsFilters?null:field('按准确查询编号展开所有日期','crossday','checkbox');
    if (crossday) crossday.value='true';
    if(advanced)form.append(advanced);
    const refresh=node('button','查询',controlClass);refresh.type='submit';form.append(refresh);
    const exportBtn=node('button','下载本筛选的 CSV',controlClass);exportBtn.type='button';exportBtn.disabled=true;
    const next=node('button','下一页',controlClass);next.type='button';next.disabled=true;
    const status=node('p');status.setAttribute('role','status');
    let footer;
    if(options.view) {
      footer=node('div',undefined,'op-report-footer');
      if(options.exportMount)options.exportMount.replaceChildren(exportBtn);
      else footer.append(exportBtn);
      footer.append(next,status);
    }else {form.append(exportBtn,next);details.append(status);}

    const summary=node('div');
    if(options.view){
      const extra=node('details');extra.className='op-more';
      extra.append(node('summary','汇总与统计口径'),summary);footer.append(extra);
    }else details.append(summary);
    const detail=node('div'); detail.setAttribute('role','status'); details.append(detail);
    let checkGeneration=0,selectedOrder=null;
    function clearChecks(){++checkGeneration;selectedOrder=null;detail.replaceChildren();}
    stop.clearChecks=clearChecks;
    function selectOrder(item){
      if(selectedOrder!==item.order_no){clearChecks();selectedOrder=item.order_no;}
      options.inspect?.(item);
    }
    function checkTitle(orderNo,message){
      detail.replaceChildren(node('p','原单 '+orderNo),node('p',message));
    }
    function renderChecks(orderNo,items) {
      // The response of this same-origin endpoint includes the actual reference.
      // Never render even one returned record under a different original.
      if(!Array.isArray(items)||items.some(x=>x.order_no!==orderNo)){
        checkTitle(orderNo,'无法确认本次核对回执所属原单，请查询核对历史。');return;
      }
      checkTitle(orderNo,items.length?'原单核对记录':'尚无原单核对记录。');
      if(items.length)detail.scrollIntoView?.({block:'nearest'});
      if(!items.length)return;
      const reasons={ORDER_NUMBER:'订单号不符',MERCHANT_APP:'商户或应用不符',TRANSACTION:'交易编号不符',
        TOTAL:'订单金额不符',PAYER:'付款身份不符',CURRENCY:'币种不符或缺失',SUCCESS_TIME:'成功时间不符或缺失',
        CUSTOMER_PAID:'实付不符或未核验',TRADE_STATE:'渠道与本地支付状态不符',DETAIL:'接收明细不符',
        CHANNEL_ORDER:'微信分账单号不符'};
      const evidence={currency:'币种',success_time:'成功时间',total_fen:'渠道订单额（分）',local_total_fen:'原订单额（分）',
        payer_fen:'渠道实付（分）',local_payer_fen:'原实付（分）',amount_fen:'核验金额（分）'};
      for(const x of items) {
        detail.append(node('p',(x.mock?'模拟核对':'只读核对')+' · '+times.format(new Date(x.checked_at))+'（北京时间）'+
          (x.operator_session?' · '+x.operator_session:'')+'。未变更资金状态。'));
        for(const [name,record] of [['支付',x.payment],['分账',x.split]]) {
          const proof=Object.entries(record?.evidence||{}).map(([k,v])=>evidence[k]+'：'+(v==null?'待核':k==='success_time'?times.format(new Date(v)):v));
          const differences=(record?.differences||[]).map(k=>reasons[k]||'待核');
          detail.append(node('p',name+' '+(record?.outcome||'待核')+(proof.length?' · '+proof.join(' · '):'')+
            (differences.length?' · 差异：'+differences.join('、'):'')+(record?.reason?' · '+record.reason:'')));
        }
      }
    }
    const dataTable=node(vendor?'div':'table');
    if(options.view){const wrap=node('div');wrap.className='op-table';wrap.append(dataTable);details.append(wrap);}
    else details.append(dataTable);
    if(footer)details.append(footer);
    el.append(details);
    let snapshotQuery=new URLSearchParams();
    const enumText={PROCESSING:'处理中',VERIFY:'待核实',SETTLED:'已到账',CANCELLED:'已取消',NONE:'不计佣',UNPAID:'未支付',
      PAID:'已支付',REFUNDED:'已退款',CLOSED:'已关闭',ANOMALY_REVIEW:'待核实',PAYMENT:'支付',SPLIT:'分账',REFUND:'退款',
      REVOKED:'已撤销',EXPIRED:'已失效',UNUSED:'未使用',ACTIVE:'有效',VOID:'已作废',BOUND:'已绑定',UNBOUND:'未绑定',DISABLED:'已作废',PAUSED:'已暂停',DIRECT_SCAN:'摊位扫码',ORGANIC:'自然访问',SHARE:'分享',RENEWAL:'续购',H5:'微信 H5'};
    const presentation=vendor || Boolean(options.view);
    const viewLabel=(label,k)=>presentation && k.endsWith('_fen')?label.replace('（分）','')+'（元）':label;
    const viewValue=(k,v)=>{
      if(k==='conversion_rate' && options.view)return v==null?'—':(100*Number(v)).toFixed(1)+'%';
      if(v==null)return ['conversion_rate','visitors','visits','converted_visits'].includes(k)?'样本不足，不披露':'待确认';
      if(presentation && k.endsWith('_fen'))return (Number(v)/100).toFixed(2);
      if(['moment','paid_at','split_at','delivered_at','bound_at'].includes(k))return times.format(new Date(v))+'（北京时间）';
      return (presentation && enumText[v]) || String(v);
    };
    function params() {
      const p=new URLSearchParams([...new FormData(form)].filter(([k,v])=>k!=='view' && v!==''));
      if(view.value!=='funds'){p.delete('event');p.delete('undated');p.delete('crossday');}
      return p;
    }
    let exporting=false, exportSubset=false;
    function updateSnapshotActions(){
      const edited=Boolean(snapshot)&&(frozenView!==view.value||String(params())!==String(snapshotQuery));
      next.disabled=!cursor||edited;
      exportBtn.disabled=!snapshot||exportSubset||edited||exporting;
      exportBtn.title=edited?'筛选已改变，请先查询':exportSubset?'现接口仅导出原单母集，不能把母集 CSV 当成此指标明细':'';
    }
    form.addEventListener('input',updateSnapshotActions);
    form.addEventListener('change',updateSnapshotActions);
    async function load(page=false,closeOnSuccess=false) {
      if (!el.isConnected) {dispose(el);return;}
      if (stopped || (page && !cursor)) return;
      const token=++generation;exporting=false;clearChecks();dataTable.inert=true;
      const requestedView=page?frozenView:view.value;
      const requestedQuery=page?snapshotQuery:params();
      const p=new URLSearchParams(requestedQuery);
      if(page) p.set('cursor',cursor);
      const selected=orderMetricInfo(options.orderMetric);
      if(!page&&selected.kind==='exact_order'&&requestedQuery.get('search')!==selected.ref)options.orderMetric=null;
      const metric=requestedView==='orders'?orderMetricInfo(options.orderMetric):{};
      const subset=Boolean(contributor[metric.kind]||metric.kind==='exact_order');
      const metricScope=requestedView+'|'+(metric.kind||'')+'|'+(metric.ref||'');
      const requestedKey=page?lastOkKey:scopeKey(metricScope,requestedQuery);
      if(metric.kind==='exact_order'&&metric.needsDate&&!requestedQuery.has('start')&&!requestedQuery.has('end')&&
        !requestedQuery.has('from_time')&&!requestedQuery.has('to_time')){
        lastOk=lastOkKey=snapshot=frozenView=cursor=null;exportBtn.disabled=next.disabled=true;
        dataTable.replaceChildren();summary.replaceChildren();detail.replaceChildren();options.onClear?.();
        status.textContent='待处理回执已识别原单 '+metric.ref+'，但未能确定归集日期。请选择实际付款日或未付款原单创建日查询；不能据此认定原单不存在。';
        const fold=form.closest('.op-filter-fold');if(fold)fold.open=true;return;
      }
      if(lastOk&&requestedKey!==lastOkKey){
        // Old rows and their export must not be presented as belonging to
        // a new filter that hasn't successfully queried yet.
        lastOk=lastOkKey=snapshot=frozenView=cursor=null;
        next.disabled=exportBtn.disabled=true;
        dataTable.replaceChildren();summary.replaceChildren();detail.replaceChildren();
        options.onClear?.();
      }
      status.textContent=lastOk?'正在更新，当前显示上次快照 '+lastOk+'（北京时间）':'正在查询…';
      try {
        const response=await request(prefix+requestedView+'?'+p);
        const result=await response.json();
        if(!response.ok) throw new Error(typeof result.detail==='string'?result.detail:'暂时无法查询');
        if(stopped || generation!==token) return;
        cursor=result.next_cursor;
        const items=subset?result.items.filter(contributor[metric.kind]||(row=>row.order_no===metric.ref)):result.items;
        snapshot=result.snapshot;frozenView=requestedView;snapshotQuery=requestedQuery;
        exportSubset=subset;updateSnapshotActions();
        lastOk=times.format(new Date(result.as_of));lastOkKey=scopeKey(metricScope,requestedQuery,result);
        status.textContent=(result.range_mode==='ORDER_LIFETIME'?'该订单全周期（含跨日）；原日期不参与筛选。查询号：'+(result.filters?.search||'')+'。':'')+'快照时间：'+lastOk+'；有效至 '+times.format(new Date(result.expires_at))+'（北京时间）'+(result.items.length?'':'，无匹配数据');
        if(metric.kind&&requestedView==='orders'){
          const label=metricLabels[metric.kind],fmt=amount=>amount==null?'待核实':'¥'+(amount/100).toFixed(2);
          if(['vendor_gross','vendor_settled'].includes(metric.kind)){
            const sameRange=Date.parse(metric.from)===Date.parse(result.from)&&Date.parse(metric.to)===Date.parse(result.to)&&
              ['batch','batch_id','vendor_id','code','source','seats','payment','payout','search'].every(k=>String(metric.filters?.[k]??'')===String(result.filters?.[k]??''));
            const original=sameRange?'原摊位核验汇总（'+times.format(new Date(metric.asOf))+' 北京时间）：'+label+' '+fmt(metric.value)+'。':
              '当前筛选已改变，不再沿用原摊位核验金额。';
            status.append(node('br'),document.createTextNode(original+'以下按原支付日列出'+(metric.kind==='vendor_settled'?'已到账的':'')+'推广扫码确认付款原单，仅供对照；现接口不返回逐单摊位业绩归属标记，可能包含未计入业绩的原单，不能把原单表或其金额当成核验业绩名单。'));
          }else if(label){
            const value=metric.kind==='non_promo_count'?result.summary.non_promo_count+' 笔':
              metric.kind==='known_customer_fen'?customerPaidReceipt(result.summary.paid_count,result.summary.known_customer_fen,result.summary.unknown_customer_count):
              fmt(result.summary[metric.kind]);
            status.append(node('br'),document.createTextNode('按原支付日归集 · 当前原单报表'+label+' '+value+
              '。按当前快照的真实确认付款、来源及本指标条件逐页展示；逐笔点“跨日流水”核对事件成功日期。'));
          }else if(metric.kind==='vendor_orders'){
            status.append(node('br'),document.createTextNode('按原支付日列出本筛选摊位原单（含可能未计入摊位业绩的待核、现金及归属异常订单）；不得把原单范围等同于核验业绩。'));
          }else if(metric.kind==='exact_order'){
            status.append(node('br'),document.createTextNode('准确原单 '+metric.ref+'。'+(metric.basis||'按所选归集日期')+
              (items.length?'；已匹配原单。':'；该归集日期范围未返回匹配原单，不表示原单不存在。请核对真实付款日或创建日、或返回待处理。')));
          }
          if(subset){
            if(metric.kind!=='exact_order')status.append(node('br'),document.createTextNode('本页符合条件 '+items.length+' 笔（不是整个指标笔数）。'+
              (result.next_cursor?'原单快照还有后续页。':'已到原单快照末页。')+' 此明细不导出母集 CSV。'));
            const all=node('button','查看全部匹配原单',controlClass);all.type='button';all.onclick=()=>{options.orderMetric=null;load();};status.append(' ',all);
          }
        }
        summary.replaceChildren();
        if(options.onResult)options.onResult(subset?{...result,items}:result);
        if(closeOnSuccess)closeFilter(form);
        if(options.view)summary.parentElement.querySelector('summary').textContent=subset?'原单母集汇总（不是本页明细）':'汇总与统计口径';
        if(!vendor&&requestedView==='orders'){
          summary.append(node('p','顾客实付：'+customerPaidReceipt(result.summary.paid_count,result.summary.known_customer_fen,result.summary.unknown_customer_count)));
        }
        const labels={...heading,rows:'记录数',refund_fen:'成功退款（分）',reference_balance_fen:'参考余额（分）',
          known_customer_fen:'已核验顾客实付（分）',payment_fen:'支付（分）',split_fen:'分账（分）',
          promotion:'推广概览',generated:'截至快照累计生成',period_delivered:'所选时段已交付',period_bound:'所选时段已绑定',available:'截至快照可推广'};
        for(const [key,value] of Object.entries(result.summary)) {
          if(value==null || !labels[key] || (!vendor&&requestedView==='orders'&&key==='known_customer_fen')) continue;
          if(typeof value==='object') {
            summary.append(node('h4',labels[key]));
            for(const [k,v] of Object.entries(value)) if(v!=null && labels[k]) summary.append(node('p',viewLabel(labels[k],k)+'：'+viewValue(k,v)));
          } else summary.append(node('p',viewLabel(labels[key],key)+'：'+viewValue(key,value)));
        }
        if(vendor){
          // An order-sized disclosure fits the handheld viewport even at 200% text.
          const rows=items.map(item=>{
            const card=node('details');card.className='subcard';
            card.append(node('summary',(item.case_ref||item.code||item.label||'记录')+' · '+
              (enumText[item.payout]||enumText[item.event_type]||enumText[item.code_status]||'查看明细')));
            for(const [k,v] of Object.entries(item))if(heading[k]) {
              // Older snapshots omit the presentation boolean. Treat any
              // unproven anomaly as quote-only, never as confirmed commission.
              const quote=k==='expected_fen'&&item.payment==='ANOMALY_REVIEW'&&item.paid_verified!==true;
              card.append(node('p',(quote?'佣金报价快照（元，未核实，不计应付）':viewLabel(heading[k],k))+'：'+viewValue(k,v)));
            }
            if(item.case_ref){
              const link=node('a','反馈或查看这笔工单');
              link.href='/h5/cases?role=vendor&ref='+encodeURIComponent(item.case_ref);card.append(link);
            }
            return card;
          });
          dataTable.replaceChildren(...rows);dataTable.inert=false;
          return;
        }
        const thead=node('thead'), head=node('tr'), tbody=node('tbody');
        const cols=Object.keys(items[0]||{}).filter(k=>heading[k]);
        let hiddenCols=[];
        if(options.view) {
          const prominent = {
            orders:['order_no','source','paid_at','seats','customer_fen','payout','refund_fen'],
            vendors:['vendor_name','visits','visitors','conversion_rate','paid_count','gross_fen','settled_fen','verify_fen'],
            funds:['moment','order_no','event_type','source','amount_fen'],
            codes:['code','label','batch','code_status','visits','paid_count','gross_fen']
          }[requestedView] || [];
          const ordered=prominent.filter(k=>cols.includes(k));
          hiddenCols=cols.filter(k=>!ordered.includes(k));
          cols.splice(0,cols.length,...ordered);
        }
        for(const k of cols) head.append(node('th',viewLabel(heading[k],k)));
        const actions=!vendor && ['orders','vendors'].includes(requestedView);
        if(actions || hiddenCols.length)head.append(node('th',actions?'操作':'明细'));thead.append(head);
        for(const item of items) {
          const r=node('tr');
          const rowLive=()=>!stopped&&generation===token&&snapshot===result.snapshot&&r.isConnected&&!dataTable.inert&&
            !document.hidden&&!el.closest('[hidden]');
          for(const k of cols){
            const cell=node('td');
            if(vendor && k==='case_ref' && item[k]){
              const a=node('a',item[k]);a.href='/h5/cases?role=vendor&ref='+encodeURIComponent(item[k]);cell.append(a);
            } else if(options.inspect && k==='order_no'){
              const select=node('button',item[k],'op-order-link');select.type='button';
              select.setAttribute('aria-label','查看原单摘要 '+item[k]);
              select.onclick=()=>{if(rowLive())selectOrder(item);};cell.append(select);
            } else if(options.view && k.endsWith('_fen')){
              const money=item[k]==null?'待核实':(requestedView==='funds' && k==='amount_fen'?(item.event_type==='PAYMENT'?'+ ':'− '):'')+'¥'+(Number(item[k])/100).toFixed(2);
              cell.textContent=money;
            } else if(options.view && k==='conversion_rate'){
              cell.textContent=viewValue(k,item[k]);
            } else if(options.view && enumText[item[k]]){
              const badge=node('span',enumText[item[k]]);
              if(['payout','payment','code_status'].includes(k))badge.className='obadge '+(['VERIFY','PROCESSING','ANOMALY_REVIEW','UNBOUND'].includes(item[k])?'pending':['NONE','CANCELLED','UNPAID','DISABLED','PAUSED'].includes(item[k])?'paused':'');
              cell.append(badge);
            } else cell.textContent=item[k]===null?viewValue(k,null):(['moment','paid_at','split_at','delivered_at','bound_at'].includes(k)?times.format(new Date(item[k])):String(item[k]));
            r.append(cell);
          }
          const actionsCell=node('td'), disclosure=hiddenCols.length?node('details'):null;
          if(disclosure){
            disclosure.className='op-row-detail';disclosure.append(node('summary',requestedView==='orders'?'更多':'查看字段'));
            for(const k of hiddenCols){
              const quote=k==='expected_fen'&&item.payment==='ANOMALY_REVIEW'&&item.paid_verified===false;
              disclosure.append(node('p',(quote?'佣金报价快照（元，未核实，不计应付）':viewLabel(heading[k],k))+'：'+viewValue(k,item[k])));
            }
            if(actions&&item.order_no)disclosure.querySelector('summary').addEventListener('click',()=>{if(!disclosure.open&&rowLive())selectOrder(item);});
            actionsCell.append(disclosure);
          }
          if (actions && item.order_no) {
            const drill=node('button','跨日流水'), check=node('button','微信原单核对'), history=node('button','查看核对历史');
            drill.type=check.type=history.type='button';
            drill.onclick=()=>{
              if(!rowLive())return;
              if(options.drill)options.drill('ledger',{search:item.order_no,crossday:true});
              else {view.value='funds';search.value=item.order_no;crossday.checked=true;load();}
            };
            const action=async(btn,suffix,method,present)=>{
              if(!rowLive()||btn.disabled)return;
              selectOrder(item);
              const orderNo=item.order_no,serial=++checkGeneration;
              const live=()=>rowLive()&&selectedOrder===orderNo&&serial===checkGeneration;
              checkTitle(orderNo,'正在核对所选原单…');
              // Repeated read requests may overlap; the latest user action wins.
              // Leave write controls disabled until their original request ends.
              if(method==='POST')btn.disabled=true;
              try{
                const result=await window.HopeAdmin.api('/api/hope/admin/orders/'+encodeURIComponent(orderNo)+suffix,method);
                if(live())present(orderNo,result);
              }catch(e){if(live()&&e.name!=='StalePage')checkTitle(orderNo,e.message||'暂时无法核对，请稍后查询。');}
              finally{if(method==='POST'&&btn.isConnected)btn.disabled=false;}
            };
            check.onclick=()=>action(check,'/channel-check','POST',(orderNo,receipt)=>renderChecks(orderNo,[receipt]));
            history.onclick=()=>action(history,'/channel-check','GET',(orderNo,receipt)=>renderChecks(orderNo,receipt.items));
            if(options.view && disclosure){
              actionsCell.prepend(drill);disclosure.append(check,history);
              if(item.payment==='PAID'&&item.channel_payment_verified===false){
                const proof=node('button','核实历史原单实付');proof.type='button';
                proof.onclick=()=>action(proof,'/verify-original-payment','POST',
                  (orderNo,outcome)=>checkTitle(orderNo,window.HopeAdmin.originalPaymentMessage(outcome)));
                disclosure.append(proof);
              }
            }else actionsCell.append(drill,check,history);
          }
          if (actions && requestedView==='vendors' && item.vendor_id) {
            const b=node('button','该摊位逐单对账','op-row-drill'); b.type='button';
            b.onclick=()=>{
              if(!rowLive())return;
              const scope={...scopeFilters(result),vendor_id:item.vendor_id,source:result.filters?.source||'DIRECT_SCAN'};
              if(options.drill)options.drill('payments',scope,'vendor_orders');
              else {view.value='orders';applyFilters(form,scope,true);load();}
            };
            actionsCell.append(b);
          }
          if(actions || hiddenCols.length)r.append(actionsCell);
          tbody.append(r);
        }
        dataTable.replaceChildren(thead,tbody);dataTable.inert=false;
      } catch(err) {
        if(!stopped && generation===token){
          status.textContent=(lastOk?'查询失败，保留上次快照 '+lastOk+'（北京时间）：':'查询失败：')+err.message+' ';
          const retry=node('button','重试',controlClass);retry.type='button';retry.onclick=()=>load(page,closeOnSuccess);status.append(retry);
        }
      }
    }
    if(!options.view) details.ontoggle=()=>{if(!details.open)clearChecks();else if(!snapshot)load();};
    form.onsubmit=e=>{
      e.preventDefault();
      if(options.view==='codes' && e.submitter){
        const data=new FormData(form);
        document.dispatchEvent(new CustomEvent('hope:code-scope',{detail:Object.fromEntries(
          ['batch','batch_id','code','vendor_id'].map(k=>[k,data.get(k)]))}));
      }
      load(false,Boolean(e.submitter));
    };
    next.onclick=()=>{updateSnapshotActions();if(!next.disabled)load(true);};
    exportBtn.onclick=async()=>{
      updateSnapshotActions();
      if(exportBtn.disabled)return;
      const dataQuery=new URLSearchParams(snapshotQuery);dataQuery.set('snapshot',snapshot);
      const epoch=generation;exporting=true;updateSnapshotActions();
      try {
        const response=await request(prefix+frozenView+'/export?'+dataQuery);
        if(!response.ok) throw new Error((await response.json()).detail||'导出失败');
        const blob=await response.blob();
        if(stopped || epoch!==generation || !el.isConnected || frozenView!==view.value || String(params())!==String(snapshotQuery)) return;
        const url=URL.createObjectURL(blob), a=node('a');a.href=url;a.download='hope_report.csv';
        document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
      } catch(err) {if(!stopped&&epoch===generation) status.textContent=err.message;}
      finally {if(epoch===generation){exporting=false;updateSnapshotActions();}}
    };
    if(options.view){
      stop.reportView=options.view;
      stop.requery=(filters,metric)=>{
        options.orderMetric=metric;
        applyFilters(form,filters,true);
        if(filters.crossday)advanced.open=true;
        load();
      };
      if(options.filters)applyFilters(form,options.filters);
      if(options.filters?.crossday)advanced.open=true;
      load();
    }
  }
  function adminSession(signedIn) {
    const el=document.getElementById('hope-period-reports');
    if(!el) return;
    if(signedIn) mount(el,false,path=>window.HopeAdmin.request(path));
    else dispose(el);
  }
  document.addEventListener('hope:admin-session',e=>adminSession(Boolean(e.detail?.signedIn)));
  if (window.HopeAdmin?.isSignedIn()) adminSession(true);
  // Navigation can hide then re-show a mounted report before a reply arrives.
  // Invalidate the action, rather than accepting it after return.
  window.addEventListener('hashchange',()=>{for(const state of states.values())state.clearChecks?.();});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)for(const state of states.values())state.clearChecks?.();});
  window.HopeReports={mount,dispose,closeFilter,scopeFilters,scopeKey,beijingDay,customerPaidReceipt,clear:()=>{for(const el of states.keys()) dispose(el);}};
})();
