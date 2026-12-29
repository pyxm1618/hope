'use strict';
(() => {
  const uiSource=new URL(document.currentScript.src),uiBase=uiSource.pathname.startsWith('/h5/static/')?new URL('.',uiSource):new URL('/h5/static/',location.origin);
  const $ = id => document.getElementById(id);
  const args = new URLSearchParams(location.search), role = args.get('role'), ref = args.get('ref');
  const staff = role === 'admin', vendor = role === 'vendor';
  const selectedCase=staff?args.get('case_no'):null;
  const j=!staff&&window.HopeJMine, main=document.querySelector('main');
  if (staff) {
    const style=document.createElement('link');style.rel='stylesheet';style.href=new URL('j-operator.css',uiBase).href;document.head.append(style);
    document.body.classList.add('op-detail');
  } else if(j) {
    const styles=['j/suite.css','j-mine.css'];
    if(role==='buyer'&&ref){
      document.body.setAttribute('data-j-customer','');styles.push('j/motion.css');
    }
    for(const name of styles){const style=document.createElement('link');style.rel='stylesheet';style.href=new URL(name,uiBase).href;document.head.append(style);}
    document.body.classList.add('j-standalone');main.classList.add('j-standalone-main');
  } else document.body.classList.add('mobile-flow');
  if (!staff && ((!vendor && role !== 'buyer') || !ref)) {
    $('case-gate-status').textContent = '请从自己的订单或工作台进入。';
    return;
  }
  const root = staff ? '/api/hope/admin/cases' : vendor ? '/api/hope/vendor/orders/' : '/api/hope/orders/';
  const url = staff ? root : root + encodeURIComponent(ref) + '/case';
  const statusText = {SUBMITTED:'待受理', IN_REVIEW:'核实中', WAITING_EXTERNAL:'等待外部结果', CLOSED:'已关闭', REOPENED:'重新打开'};
  function eventText(body){
    if(body==='ORIGINAL_APPEAL_FOLLOWUP')return '新异议已登记；原财务申诉保留，不会新发退款。';
    if(body?.startsWith('REFUND_CLOSED:'))return '原退款已关闭：'+body.slice(14).trim();
    return statusText[body]||'状态已更新';
  }
  const appealText=st=>({SUBMITTED:'已提交',UNDER_REVIEW:'核实中',APPROVED_REFUND:'已批准退款',REJECTED:'已驳回',COMPLETED:'已完成',MANUAL_CHANNEL_REQUIRED:'待人工渠道处理'})[st]||'待核验';
  let csrf = '', offset = 0, epoch = 0, sessionEpoch=0, locked=false, busy=false, displayed=[];
  let staffLast=null,staffRowsLive=false;
  // Per-page and per-author receipt only; never persist private input or
  // carry it across identity/order/role. A response loss is not a rejection.
  let pendingSubmission=null,merchantRefunds=[];
  let refundConsultation=role==='buyer'&&args.get('mode')==='submit'&&args.get('consult')==='1';
  const authorRole=vendor?'VENDOR':'BUYER';
  const receiptContract=window.HopeSupportReceipt;
  const validReceipt=(item,submission)=>receiptContract.direct(item,authorRole,submission.reason,submission.message);
  function receiptRows(items,receipt){
    return [receipt,...items.filter(item=>item.case_no!==receipt.case_no)];
  }
  function updateSubmitControls(){
    const blocked=Boolean(pendingSubmission)||busy;
    $('case-send').disabled=blocked;$('message').readOnly=Boolean(pendingSubmission);$('reason').disabled=blocked;
    main.querySelectorAll('[data-reason]').forEach(btn=>btn.disabled=blocked);
  }
  function submissionNotice(message,offerRead=false){
    const notice=$('notice');notice.replaceChildren(document.createTextNode(message));
    if(offerRead){
      const generation=sessionEpoch,action=()=>{if(generation===sessionEpoch&&canAct()){if(!pendingSubmission)mode='progress';refresh();}};
      const retry=j?j.secondary('核对本单处理进度',action):button('核对本单处理进度',action);
      retry.id='case-receipt-retry';notice.append(' ',retry);
    }
  }
  function pendingNotice(failed=false){
    if(!pendingSubmission)return;
    const receipt=pendingSubmission.receipt;
    if(receipt)submissionNotice('已受理，编号 '+receipt.case_no+'。'+
      (failed?'处理进度暂不可读取，已保留受理编号，请重试读取，不要重复提交。':'正在读取处理进度。'),true);
    else submissionNotice('尚不能确认这次提交是否受理，已保留填写内容。'+
      (failed?'暂时无法核对原单，请稍后重试读取。':'请先核对本单处理进度。')+' 不要重复提交。',true);
  }
  const stale=()=>Object.assign(Error("页面状态已更换，请重试。"),{name:"StalePage"});
  let ready=false;
  const canAct=()=>ready&&!locked&&!document.hidden&&!!csrf;
  const sessionPath=staff?'/api/hope/admin/session':'/api/hope/session';
  function mask(message='正在核对会话…',retry=false){
    ready=false;main.hidden=true;
    if(staff)window.HopeOpsDialog.close();
    main.inert=true;
    $('case-gate-status').textContent=message;$('case-gate-retry').hidden=!retry;$('case-gate').hidden=false;
  }
  let mode=args.get('mode')==='submit'?'submit':'progress';
  function buyerTimeline(entries,reason,orderRef){
    const hasReview=entries.some(entry=>entry.actor_role==='ADMIN'&&(entry.kind==='STATUS'||entry.kind==='MESSAGE'));
    const visibleStatus=(entry)=>entry.body==='IN_REVIEW'?'核对中':statusText[entry.body]||'更新进度';
    const renderTime=(entry,full=false)=>{
      const actual=j.dateTime(entry.created_at,true)+'（北京时间）';
      const time=j.node('time','',full?actual:j.dateTime(entry.created_at).slice(11));
      time.dateTime=entry.created_at;time.title=actual;
      return time;
    };
    const rows=[];
    let previous=false;
    for(let i=0;i<entries.length;i++){
      const entry=entries[i], adjacent=entries[i+1];
      if(entry.kind==='STATUS'&&(entry.body==='PRIOR_CONSULTATION'||entry.body.startsWith('PRIOR_REVIEW: '))){
        previous=true;
        rows.push({tile:j.sub(entry.body==='PRIOR_CONSULTATION'?'此前退款咨询':'此前申诉 · '+entry.body.slice('PRIOR_REVIEW: '.length)),previous});
        continue;
      }
      // One operations update may save its status and public response in
      // separate events. Present them together only if they are adjacent
      // and share the same visible Beijing minute, preserving both facts.
      const pair=adjacent&&entry.actor_role==='ADMIN'&&adjacent.actor_role==='ADMIN'&&
        j.dateTime(entry.created_at)===j.dateTime(adjacent.created_at)&&
        ((entry.kind==='STATUS'&&adjacent.kind==='MESSAGE')||(entry.kind==='MESSAGE'&&adjacent.kind==='STATUS'));
      if(pair){
        const status=entry.kind==='STATUS'?entry:adjacent,message=entry.kind==='MESSAGE'?entry:adjacent;
        const update=j.node('details','j-case-event-source',
          j.node('summary','','查看状态与回复时间'),
          j.node('p','',renderTime(status,true),'　'+visibleStatus(status)),
          j.node('p','',renderTime(message,true),'　项目方公开回复'));
        const tile=j.node('div','info',j.node('b','',renderTime(entry),'　'+visibleStatus(status)),j.node('p','',message.body),update);
        rows.push({tile,previous,officialReply:true});i++;continue;
      }
      const label=entry.kind==='STATUS'?visibleStatus(entry):
        entry.actor_role==='BUYER'&&i===entries.length-1?'收到申诉':entry.actor_role==='ADMIN'?'项目方留言':'买家留言';
      const text=entry.kind==='STATUS'&&entry.body==='IN_REVIEW'?
        (reason==='DUPLICATE'?'正在核对这笔付款记录，请勿重复付款。':'正在核对你提交的问题。'):
        entry.kind==='STATUS'?eventText(entry.body):entry.body;
      const historicalOriginal=hasReview&&i>0&&i===entries.length-1&&rows.length===1&&
        entry.actor_role==='BUYER'&&entry.kind==='MESSAGE';
      const detail=historicalOriginal?j.node('details','j-case-original',
        j.node('summary','','关联订单 '+(orderRef.length>16?orderRef.slice(0,2)+'…'+orderRef.slice(-8):orderRef),j.icon('right')),
        j.node('p','','关联订单 '+orderRef),j.node('p','j-case-original-message',text)):j.node('p','',text);
      if(historicalOriginal)detail.firstElementChild.setAttribute('aria-label','查看原始申诉与关联订单');
      rows.push({tile:j.node('div','info',j.node('b','',renderTime(entry),'　'+label),detail),
        previous,officialReply:entry.actor_role==='ADMIN'&&entry.kind==='MESSAGE'});
    }
    const latestReply=rows.find(x=>!x.previous&&x.officialReply);
    const keep=rows.filter((x,i)=>!x.previous&&(i<2||x===latestReply)), earlier=rows.filter(x=>!keep.includes(x));
    const history=earlier.length?j.node('details','j-case-history',
      j.node('summary','','查看较早的 '+earlier.length+' 条记录'),j.node('div','events',earlier.map(x=>x.tile))):null;
    return [j.node('div','events',keep.map(x=>x.tile)),history];
  }
  function replyBox(j, item, live){
    const input=j.node('textarea','');
    input.placeholder='写回复';input.setAttribute('aria-label','写回复');input.rows=2;
    input.maxLength=300;input.required=true;
    const send=j.node('button','primary','发送');
    send.type='submit';
    const feedback=j.node('p','explain');
    feedback.setAttribute('role','status');
    const box=j.node('form','j-case-follow',input,send,feedback);
    box.onsubmit=async event=>{
      event.preventDefault();
      if(!live()||busy||send.disabled)return;
      const body=input.value.trim();
      if(!body){feedback.textContent='请填写回复。';return;}
      send.disabled=true;input.readOnly=true;
      try{
        await verify();
        if(!live()||!box.isConnected)return;
        const receipt=await request('/api/hope/cases/'+encodeURIComponent(item.case_no)+'/messages',{message:body});
        if(!live()||!box.isConnected)return;
        if(receipt.case_no!==item.case_no||!receipt.entries.some(e=>e.kind==='MESSAGE'&&e.actor_role===authorRole&&e.body===body))
          throw Error('未能确认回复');
        displayed=receiptRows(displayed,receipt);
        layout(displayed,true);
      }catch(e){
        if(!live()||!box.isConnected)return;
        feedback.textContent=e.status===409?'申诉已结束，请刷新。':'回复未确认，请刷新查看。';
        send.disabled=false;input.readOnly=false;
      }
    };
    return box;
  }
  function layout(items=[],authorized=false){
    if(!j)return;
    if(authorized && mode==='progress' && items.length && args.get('mode')==='submit'){
      args.set('mode','progress');
      args.delete('consult');
      history.replaceState(history.state,'',location.pathname+'?'+args.toString());
    }
    const refLabel=authorized?(vendor?'查询编号 ':'订单 ')+ref:'只显示本人的记录';
    const old=main.querySelector('.j-screen');
    const form=$('submit-case'), back=$('back'), notice=$('notice'), refreshButton=$('refresh'), cards=$('cases');
    if(!form||!back||!notice||!refreshButton||!cards)return;
    const submit=$('case-send');
    // Keep an open consultation a message across refreshes and settlement.
    if(mode!=='submit')refundConsultation=false;
    const consulting=!vendor&&authorized&&(refundConsultation||merchantRefunds.some(r=>r.status!=='已退款'));
    const reason=$('reason'),input=$('message');
    const generation=sessionEpoch, live=()=>generation===sessionEpoch&&canAct();
    const backToList=()=>{ if(live())location.href=back.href; };
    const backToOrder=()=>{ if(live())location.href=vendor?back.href:'/h5/app?view=orders&order='+encodeURIComponent(ref); };
    const progress=()=>{
      if(live()){if(pendingSubmission)refresh();else{mode='progress';layout(displayed,true);}}
    };
    const submitNow=()=>{
      if(live()&&!pendingSubmission&&!busy){mode='submit';layout(displayed,true);}
    };
    const focusRefresh=!!old&&!vendor&&document.activeElement===refreshButton;
    let screen;
    if(mode==='submit'&&authorized){
      refundConsultation=consulting;
      const choices=Object.entries(reasons).map(([value,title])=>{
        const b=j.button(title,()=>{
          if(!live()||pendingSubmission||busy)return;
          reason.value=value;choices.forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.reason===value)));
        });
        b.dataset.reason=value;b.setAttribute('aria-pressed',String(value===reason.value));return b;
      });
      form.classList.add('j-case-form');form.hidden=false;
      const oldField=reason.parentElement;oldField.hidden=true;
      const field=j.node('label','info j-case-message',j.node('b','','补充情况'),input);input.classList.add('j-input');
      input.setAttribute('aria-label','补充情况');
      submit.className='primary';submit.textContent=vendor?'提交反馈':'提交';submit.append(j.icon('arrow'));
      submit.setAttribute('form','submit-case');
      form.replaceChildren(oldField,j.node('div','outcomes',choices),field);
      const reference=!vendor&&ref.length>16?j.idDisclosure(ref,'订单编号','j-case-ref','订单 '+ref.slice(0,2)+'…'+ref.slice(-8)):j.label(refLabel);
      if(reference.tagName==='DETAILS'){
        const summary=reference.firstElementChild;
        summary.replaceChildren(j.label(j.node('span','j-case-caption','订单 ',
          j.node('span','j-case-compact-no',ref.slice(0,2)+'…'+ref.slice(-8)))));
      }
      screen=j.screen(vendor?36:27,vendor?'推广订单反馈':consulting?'咨询退款':'申请售后',null,[
        reference,consulting&&j.sub('留言不会重复退款，也不影响原退款进度。'),
        j.node('h3','',vendor?'发生了什么？':'选择原因'),form,
        j.sub(vendor?'会附上这笔推广订单的查询编号。请勿填写密码、验证码、银行卡号或愿望内容。':'请勿填写密码、验证码、银行卡号或愿望内容。'),vendor&&j.hint('提交后可在原订单里跟进。'),notice],
        [submit,vendor&&j.secondary('查看处理进度',progress)],vendor?'records':'records j-customer-complaint',backToOrder);
      cards.hidden=true;refreshButton.hidden=true;
    } else {
      // Keep the native form and button connected while switching between screens.
      if(submit.parentElement!==form)form.append(submit);
      form.hidden=true;
      cards.hidden=false;refreshButton.hidden=false;
      cards.replaceChildren();
      if(!vendor&&authorized)cards.append(...merchantRefunds.map(j.merchantRefund));
      for(const x of items){
        const entries=[...x.entries].reverse();
        const answered=x.status!=='CLOSED'&&entries.find(e=>e.kind==='MESSAGE')?.actor_role==='ADMIN';
        const title=answered?'已回复':!vendor&&x.status==='IN_REVIEW'?'已受理':statusText[x.status]||x.status;
        const defaultHeading=x.status==='CLOSED'?'本工单已关闭。':x.status==='SUBMITTED'?'我们已收到你的反馈。':'我们正在核对原单。';
        const heading=answered?'可以继续留言。':!vendor&&x.status==='WAITING_EXTERNAL'?'正在等待外部核实结果。':defaultHeading;
        const finance=x.appeal_no?j.sub('财务申诉　'+x.appeal_no+' · '+appealText(x.appeal_status)):null;
        const receipt=vendor?j.sub('受理编号　'+x.case_no):j.idDisclosure(x.case_no,'受理编号','explain j-case-context',
          '受理编号　'+(x.case_no.length>16?x.case_no.slice(0,4)+'…'+x.case_no.slice(-8):x.case_no));
        if(!vendor)receipt.append(j.sub('关联订单　'+ref),...(finance?[finance]:[]));
        const timeline=vendor?[j.node('div','events',...entries.map(e=>{
          const who=({ADMIN:'项目方',VENDOR:'摊主',BUYER:'买家'})[e.actor_role]||'工单';
          return j.block(j.dateTime(e.created_at).slice(11)+'　'+who,statusText[e.body]||e.body);
        }))]:buyerTimeline(entries,x.reason,ref);
        cards.append(j.node('section','j-case-item',j.label(title),j.node('h3','',heading),receipt,
          ...timeline,vendor&&finance,authorized&&!pendingSubmission&&x.status!=='CLOSED'&&replyBox(j,x,live)));
      }
      if(!items.length&&!merchantRefunds.length)cards.append(j.sub(pendingSubmission?'本次受理结果尚未确认，请核对原单处理进度。':authorized?'还没有已提交的工单。':'请稍候，正在核对身份。'));
      const canSubmit=authorized&&!pendingSubmission;
      const empty=!items.length&&canSubmit;
      if(!vendor){
        refreshButton.className=empty?'secondary':'primary';
        refreshButton.textContent='查看进度';
      }
      const more=!vendor&&items.length>0&&canSubmit&&j.node('details','j-case-more',
        j.node('summary','','其他售后操作'),j.node('div','j-case-tools',j.secondary('提出申诉',submitNow)));
      if(more&&old?.querySelector('.j-case-more')?.open)more.open=true;
      const side=vendor?refreshButton:null;
      screen=j.screen(vendor?36:28,vendor?'反馈进度':'售后进度',side,
        [vendor?j.label(refLabel):!items.length?j.label('订单尾号 '+ref.slice(-4)):null,cards,j.hint('处理结果会留在这里。','clock2'),notice],
        [vendor?(canSubmit&&j.primary('新建反馈',submitNow)):empty?j.primary(consulting?'咨询退款':'申请售后',submitNow):refreshButton,
          vendor?j.secondary('我的摊位',backToList):j.node('div','j-customer-tools',
            j.secondary('订单',backToList),empty?refreshButton:more)],
        vendor?'records j-case-progress':'records j-case-progress j-customer-progress',backToOrder);
    }
    if(!vendor)screen.querySelector('.ui-bar .ui-back').setAttribute('aria-label','返回原单');
    // Keep all original control IDs discoverable even in the alternate state.
    const stash=j.node('div');stash.hidden=true;stash.append(back,$('scope'),$('filter-box'),$('next'));
    for(const control of [form,cards,refreshButton])if(!screen.contains(control))stash.append(control);
    screen.append(stash);
    if(old)old.replaceWith(screen);else main.replaceChildren(screen);
    updateSubmitControls();
    if(focusRefresh&&!refreshButton.hidden&&!refreshButton.disabled)refreshButton.focus({preventScroll:true});
  }
  function lock(){
    locked=true;epoch++;sessionEpoch++;csrf='';offset=0;staffLast=null;staffRowsLive=false;
    const message=staff?'运营会话已失效，请返回后台重新登录。':'身份已变化或会话失效，请从原微信重新进入。';
    mask(message);
    $('next').hidden=true;$('next').onclick=null;$('filter-box').hidden=true;
    $('cases').replaceChildren();$('message').value='';$('submit-case').hidden=true;
    $('refresh').disabled=true;
    $('notice').textContent=message;
    pendingSubmission=null;merchantRefunds=[];refundConsultation=false;busy=false;displayed=[];if(j)layout([],false);
  }
  async function verify(){
    if(!csrf)return;
    const owner=csrf,current=sessionEpoch;
    const r=await fetch(sessionPath,{credentials:'same-origin',cache:'no-store'});
    if(current!==sessionEpoch)throw stale();
    if(r.status===401||r.status===403){lock();throw Error('请从原微信重新进入。');}
    if(!r.ok)throw Error('暂时无法核对身份；请稍后重试。');
    const identity=await r.json();
    if(current!==sessionEpoch)throw stale();
    if((staff?identity.csrf_token:identity.csrf)!==owner){lock();throw Error('微信会话已更换，已清除旧工单。');}
  }
  function text(tag, value) { const x = document.createElement(tag); x.textContent = value; return x; }
  function button(title, action) {
    const b = text('button',title);
    b.type = 'button';
    const generation=sessionEpoch,scope=epoch;
    b.onclick = ()=>{if(generation===sessionEpoch&&canAct()&&(!staff||staffRowsLive&&scope===epoch&&b.isConnected))return action();};
    return b;
  }
  async function request(path, body) {
    if(locked||(body&&!canAct()))throw stale();
    const generation=sessionEpoch;
    const headers = {};
    if (body) {
      headers['Content-Type'] = 'application/json';
      headers[staff ? 'X-CSRF-Token' : 'X-Hope-CSRF'] = csrf;
    }
    const r = await fetch(path,{credentials:'same-origin',cache:'no-store',headers,method:body?'POST':'GET',
      body:body?JSON.stringify(body):undefined});
    if(generation!==sessionEpoch)throw stale();
    if (!r.ok) {
      if ([401,403].includes(r.status)) {
        lock();throw stale();
      }
      const byStatus={400:'当前订单状态或填写内容不符合要求，请核对后重试。',
        404:'找不到这笔订单或工单，请从原订单重新进入。',
        409:'这笔工单的状态有变化，请刷新或查看已有处理进度，不要重复提交。',
        422:'请检查填写内容与长度后再提交。',
        429:'提交过于频繁，请稍后重试，或在已有工单继续沟通。'};
      const data=await r.json().catch(()=>null);
      if(generation!==sessionEpoch)throw stale();
      const publicDetail={
        400:['当前订单不支持提交','请填写申诉说明'],
        404:['找不到该订单','找不到该工单'],
        409:['已有售后在处理中；请在原工单继续，不要重复申请'],
        429:['这笔订单今日已提交多次售后，请通过原工单继续沟通'],
      };
      const safe=publicDetail[r.status]?.includes(data?.detail)?data.detail:byStatus[r.status];
      throw Object.assign(Error(safe||'暂时无法处理工单，请稍后重试。'),{status:r.status});
    }
    const data=await r.json();
    if(!body && csrf)await verify();
    if(generation!==sessionEpoch)throw stale();
    return data;
  }
  function draw(item) {
    const card = document.createElement('article');
    card.append(text('h2',item.case_no),text('p',statusText[item.status] || item.status));
    if (item.appeal_no) card.append(text('p','财务申诉：'+item.appeal_no+' · '+appealText(item.appeal_status)));
    if (staff) card.append(text('p','原单：'+item.order_no),text('p','经办人：'+(item.assigned_to || '未分派')));
    for (const x of item.entries) {
      const who = x.actor_role === 'ADMIN' ? '项目方' : x.actor_role === 'VENDOR' ? '摊主' : x.actor_role === 'COMPANION' ? '受邀人' : '买家';
      card.append(text('p',who+(x.visibility==='INTERNAL'?'（内部）':'')+' · '+(x.kind==='STATUS'?eventText(x.body):x.body)));
    }
    if (staff) {
      const generation=sessionEpoch,scope=epoch,live=()=>generation===sessionEpoch&&canAct()&&staffRowsLive&&scope===epoch&&card.isConnected;
      const act = async payload => {
        if(!live())return;
        try { await request(url+'/'+encodeURIComponent(item.case_no),payload); if(live())await refresh(); }
        catch (e) { if(live()&&e.name!=='StalePage')$('notice').textContent = e.message; }
      };
      const status = document.createElement('select');
      for (const k of Object.keys(statusText).filter(k=>k!=='REOPENED')) {
        const o = text('option',statusText[k]); o.value=k; o.selected=k===item.status; status.append(o);
      }
      card.append(status,button('更新工单进度（不改变资金状态）',()=>act({action:'STATUS',status:status.value,last_public_id:item.last_public_id})),
        button('分派',async()=>{const result=await window.HopeOpsDialog.form('分派工单',[{label:'经办人',max:64}],'确认分派');if(result&&live())await act({action:'ASSIGN',assignee:result[0]});}),
        button('公开回复',async()=>{const result=await window.HopeOpsDialog.form('公开回复',[{label:'回复内容',long:true,max:1000}],'发送回复','此回复申诉人可见。请勿输入支付凭据或个人信息。');if(result&&live())await act({action:'REPLY',message:result[0]});}),
        button('内部备注',async()=>{const result=await window.HopeOpsDialog.form('内部备注',[{label:'备注内容',long:true,max:1000}],'保存备注','仅运营可见。勿粘贴支付凭据或私密正文。');if(result&&live())await act({action:'NOTE',message:result[0]});}));
    }
    return card;
  }
  async function refresh(restoring=false) {
    if(!restoring&&!canAct())return;
    const id = ++epoch,filter = new URLSearchParams({offset});
    const checkingSubmission=pendingSubmission;
    if (staff && $('filter').value&&!selectedCase) filter.set('status',$('filter').value);
    const key=selectedCase?'case:'+selectedCase:filter.toString(),old=staffLast?.key===key?staffLast:null;
    if(staff){
      staffRowsLive=false;$('cases').inert=true;$('next').hidden=true;
      if(!old){staffLast=null;$('cases').replaceChildren();window.HopeOpsDialog.close();}
      $('notice').textContent=old?'正在更新，旧工单暂不启用。':'正在读取所选工单范围…';
    }
    try {
      const raw = await request(selectedCase?url+'/'+encodeURIComponent(selectedCase):url+(staff?'?'+filter.toString():''));
      if(selectedCase&&raw.case_no!==selectedCase)throw Error('无法核实指定工单');
      const data=selectedCase?{items:[raw],next_offset:null}:raw;
      if (id !== epoch) return;
      if(document.hidden)return;
      if(!staff&&!vendor){
        merchantRefunds=data.merchant_refunds||[];
        if(![1,2].includes(data.product_version))throw Error('无法核实原订单版本');
        window.HopeText.bind($('message'),data.product_version===2?300:1000);
      }else if(vendor)window.HopeText.bind($('message'),1000);
      let items=data.items,receiptMessage='';
      if(!staff&&checkingSubmission&&checkingSubmission===pendingSubmission){
        if(checkingSubmission.receipt){
          const known=checkingSubmission.receipt;
          if(items.some(item=>item.case_no===known.case_no)){
            pendingSubmission=null;mode='progress';
            // The normal progress card already contains the real receipt.
            // Do not duplicate its full identifier once the read succeeds.
          }else{
            // A successful POST receipt remains authoritative even if a
            // subsequent list is incomplete or temporarily delayed.
            items=receiptRows(items,known);mode='progress';
          }
        }else if(!busy){
          const proof=checkingSubmission.sent?receiptContract.reconcile(items,authorRole,checkingSubmission.reason,
            checkingSubmission.message,checkingSubmission.before):{state:'missing'};
          if(proof.state==='received'||proof.state==='existing'){
            const found=proof.record;
            pendingSubmission=null;$('message').value='';mode='progress';
            receiptMessage=proof.state==='existing'?'已有未结工单包含相同反馈，编号 '+found.case_no+'，无需重复提交。':
              '已在原单查到相同反馈的新记录，编号 '+found.case_no+'。'+(found.status==='CLOSED'?
                '该记录现已结案，可查看实际处理结果。':'请查看处理进度，无需重复提交。');
          }else if(proof.state==='missing'){
            // Only a new authenticated read, compared against the
            // pre-submit snapshot, can unlock manual retry.
            pendingSubmission=null;mode='submit';
            receiptMessage='已核对本单，暂未发现这次填写的反馈。请检查后再提交；系统不会自动重发。';
          }
          // An inconsistent or incomplete history cannot prove a new
          // receipt or absence. Keep the original draft and recovery action.
        }
      }
      if(j){
        displayed=items;layout(displayed,true);
      }else{
        displayed=items;$('cases').replaceChildren(...items.map(draw));
        $('cases').hidden=false;$('submit-case').hidden=staff||Boolean(pendingSubmission&&mode==='progress');
        if (!items.length) $('cases').append(text('p','没有符合范围的工单。'));
        if(!staff)updateSubmitControls();
      }
      $('next').hidden = !staff || data.next_offset == null;
      $('next').onclick = () => { if(canAct()&&(!staff||staffRowsLive)){offset=data.next_offset;refresh();} };
      if(staff){
        staffLast={key,time:new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium'}).format(new Date())+'（北京时间，本机成功读取）'};
        staffRowsLive=true;$('cases').inert=false;$('notice').textContent='更新：'+staffLast.time;
      }else if(pendingSubmission)pendingNotice(Boolean(pendingSubmission.receipt));
      else submissionNotice(receiptMessage);
      if(restoring){ready=true;$('case-gate').hidden=true;main.hidden=false;main.inert=false;}
    } catch (e) {
      if(e.name==='StalePage'||locked||id!==epoch)return;
      if(restoring)mask(selectedCase&&e.status===404?'找不到指定工单，请返回运营后台查看全部工单。':staff?'暂时无法核对运营会话。请重试；如已退出请从运营后台重新登录。':
        vendor?'暂时无法核对摊主会话。请重试，或返回摊主工作台。':'暂时无法核对工单。请重试，或从自己的订单重新进入。',true);
      else if(staff)$('notice').textContent='工单查询失败。'+(old?'保留上次成功 '+old.time+'，旧操作暂不启用。':'本次范围无结果。')+(selectedCase&&e.status===404?'找不到指定工单，请查看全部工单。':'请点击刷新重试。');
      else if(pendingSubmission)pendingNotice(true);
      else submissionNotice(e.status?e.message:'暂时无法加载工单，请重试。',true);
    }
  }
  $('back').href= staff ? '/h5/admin#ops-cases' : vendor ? '/vendor' : '/h5/app?view=orders';
  $('scope').textContent=staff?(selectedCase?'指定工单 '+selectedCase+' · ':'项目方处理台'):vendor?'我的摊位订单反馈':'订单售后';
  if(selectedCase){const all=text('a','查看全部工单');all.href='/h5/cases?role=admin';$('scope').append(all);}
  $('refresh').onclick=()=>{if(!csrf){location.reload();return;}refresh();};
  $('filter').onchange=()=>{offset=0; refresh();};
  const reasons=vendor ? {NOT_RECEIVED:'未到账',AMOUNT_MISMATCH:'金额不符',OTHER:'其他'}
                        : {DELIVERY:'未按约交付',DUPLICATE:'疑似重复扣款',REFUND:'退款咨询',OTHER:'其他'};
  for(const [value,label] of Object.entries(reasons)){const o=text('option',label);o.value=value;$('reason').append(o);}
  $('submit-case').onsubmit=async e=>{
    e.preventDefault();
    if(staff||busy||pendingSubmission||!canAct())return;
    if(!window.HopeText.check($('message')))return;
    const generation=sessionEpoch,submission={reason:$('reason').value,message:window.HopeText.trim($('message').value),refundConsultation,receipt:null,before:null,sent:false};
    pendingSubmission=submission;busy=true;updateSubmitControls();
    const stillOwned=()=>!locked&&pendingSubmission===submission&&generation===sessionEpoch;
    try {
      // A fresh authorized read before dispatch distinguishes a new
      // reopening from a retained old receipt, even when text is identical.
      const before=await request(url);
      if(!stillOwned())return;
      submission.before=receiptContract.baseline(before.items,authorRole,submission.reason);
      submission.sent=true;
      const receipt=await request(url,{reason:submission.reason,message:submission.message,
        ...(submission.refundConsultation?{refund_consultation:true}:{})});
      if(!stillOwned())return;
      if(!validReceipt(receipt,submission))throw Error('无法确认工单回执');
      // Render the confirmed receipt immediately; do not depend on the
      // list GET to tell the user their submission succeeded.
      submission.receipt=receipt;$('message').value='';mode='progress';
      displayed=receiptRows(displayed,receipt);
      if(j)layout(displayed,true);
      else{$('cases').replaceChildren(...displayed.map(draw));$('cases').hidden=false;$('submit-case').hidden=true;}
      pendingNotice();
      await refresh();
    } catch(err) {
      if(!stillOwned()||err.name==='StalePage')return;
      if(!submission.sent){
        pendingSubmission=null;submissionNotice('尚未提交：暂时无法核对本单已有工单。填写内容已保留，请稍后重试。');
      }else if(!submission.receipt&&[400,404,409,422,429].includes(err.status)){
        pendingSubmission=null;submissionNotice(err.message,[409,429].includes(err.status));
      }else pendingNotice(true);
    } finally {
      // On a same-identity hide/restore the uncertain draft remains in memory.
      // The old completion is not allowed to render a stale page.
      busy=false;
      if(!locked)updateSubmitControls();
    }
  };
  // Hide the entire dynamic surface, including J footer controls outside the
  // native form. Old async completions and mode switches belong to one generation.
  async function restore(){
    if(locked||document.hidden)return;
    const generation=++sessionEpoch;++epoch;mask();
    try{
      if(csrf)await verify();
      else {
        const s=await request(sessionPath);
        if(generation!==sessionEpoch||document.hidden)throw stale();

        csrf=staff?s.csrf_token:s.csrf;
        if(!csrf)throw Error('无法确认会话，请刷新。');
      }
      if(generation!==sessionEpoch||document.hidden)throw stale();
      $('filter-box').hidden=!staff||!!selectedCase;
      await refresh(true);
    }catch(e){
      if(e.name!=='StalePage'&&!locked&&generation===sessionEpoch)mask(e.message,true);
    }
  }
  if(staff){
    const back=text('a','返回运营后台');
    back.href='/h5/admin#ops-cases';
    $('case-gate').append(back);
  }
  $('case-gate-retry').onclick=restore;
  document.addEventListener('visibilitychange',()=>{
    if(locked)return;
    if(document.hidden){++sessionEpoch;++epoch;mask();return;}
    restore();
  });
  window.addEventListener('pagehide',()=>{lock();mask();});
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
  restore();
})();
