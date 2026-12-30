'use strict';
// Operator inputs and confirmations: never block the browser thread or leave
// private modal fields suspended over a signed-out or backgrounded workspace.
window.HopeOpsDialog=(()=>{
  let cancelActive=null;
  let owner='';
  const close=scope=>{if(!scope||scope===owner)cancelActive?.();};
  function form(title, fields=[], action='确认', note='', notice=false,scope=''){
    close();
    owner=scope;
    if(document.hidden)return Promise.resolve(null);
    return new Promise(resolve=>{
      const dlg=document.createElement('dialog'),f=document.createElement('form'),heading=document.createElement('h2');
      dlg.className='op-card ops-prompt';dlg.setAttribute('aria-labelledby','ops-prompt-heading');
      if(scope==='codes')dlg.classList.add('op-codes-form');
      heading.id='ops-prompt-heading';heading.textContent=title;f.append(heading);
      if(note){const p=document.createElement('p');p.textContent=note;f.append(p);}
      const controls=fields.map(field=>{
        const label=document.createElement('label'),control=document.createElement(field.options?'select':field.long?'textarea':'input');
        label.textContent=field.label;
        if(field.options){
          control.add(new Option('请选择',''));
          for(const [value,title] of Object.entries(field.options))control.add(new Option(title,value));
        }else if(!field.long)control.type=field.type||'text';
        control.value=field.value||'';control.required=field.required!==false;
        control.autocomplete='off';
        if(field.mode)control.inputMode=field.mode;
        if(field.long)control.rows=3;
        if(field.pattern)control.pattern=field.pattern;
        if(field.fixed||field.type==='datetime-local'||field.pattern||['decimal','numeric','tel'].includes(field.mode)){
          control.maxLength=field.max||300;control.oninput=()=>control.setCustomValidity('');
        }else if(!field.options)window.HopeText.bind(control,field.max||300);
        label.append(control);f.append(label);return control;
      });
      const row=document.createElement('div'),cancel=document.createElement('button'),submit=document.createElement('button');
      row.className='row';cancel.type='button';cancel.textContent='取消';cancel.hidden=notice;
      submit.type='submit';submit.textContent=action;row.append(cancel,submit);f.append(row);dlg.append(f);
      const prior=document.activeElement;
      document.body.append(dlg);
      let finished=false,regions=[];
      const finish=value=>{
        if(finished)return;
        finished=true;cancelActive=null;
        for(const control of controls){control.value='';control.defaultValue='';control.setCustomValidity('');}
        if(dlg.open&&typeof dlg.close==='function')dlg.close();
        dlg.remove();for(const [el,wasInert] of regions)el.inert=wasInert;
        if(!document.hidden&&prior?.isConnected&&!prior.closest('[hidden]'))prior.focus();
        resolve(value);
      };
      cancelActive=()=>finish(null);
      cancel.onclick=cancelActive;dlg.oncancel=e=>{e.preventDefault();finish(null);};
      dlg.onclose=()=>finish(null);
      f.onsubmit=e=>{
        e.preventDefault();
        if(finished)return;
        controls.forEach(window.HopeText.validate);
        if(!f.reportValidity())return;
        const values=controls.map(c=>c.dataset.codepointMax?window.HopeText.trim(c.value):c.value.trim());
        const missing=controls.find((c,i)=>fields[i].required!==false&&!values[i]);
        if(missing){missing.setCustomValidity('请填写有效内容。');missing.reportValidity();return;}
        finish(values);
      };
      if(typeof dlg.showModal==='function')dlg.showModal();
      else{
        dlg.open=true;dlg.classList.add('ops-prompt-fallback');dlg.setAttribute('role','dialog');dlg.setAttribute('aria-modal','true');
        regions=[...document.body.children].filter(el=>el!==dlg).map(el=>[el,el.inert]);
        for(const [el] of regions)el.inert=true;
        dlg.onkeydown=e=>{if(e.key==='Escape'){e.preventDefault();finish(null);}};
      }
      (controls[0]||(notice?submit:cancel)).focus();
    });
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)close();});
  document.addEventListener('hope:admin-session',e=>{if(!e.detail?.signedIn)close();});
  window.addEventListener('pagehide',()=>close());
  function refundImpact(order,amount){
    const cash=fen=>'¥'+(fen/100).toFixed(2);
    const balance=order.remaining_fen-amount,settled=order.payout==='SETTLED';
    const commission=balance===0&&!settled?0:order.expected_fen;
    const net=balance-commission;
    const cost=settled?'已分佣金 '+cash(commission)+' 由平台承担。':
      commission?'未分佣金暂按 '+cash(commission)+' 估算，部分退款需复核。':'';
    const scope=balance?'部分退款只调整金额，不自动减少名额。':
      '退清后停止未用名额及未领取邀请，已领取、已封存的权益单独核实。';
    const claimed=order.claimed_companions?'已领取 '+order.claimed_companions+' 份。':'';
    return claimed+scope+'\n'+cost+(net<0?'预计本单损失 ':'预计本单结余 ')+cash(Math.abs(net))+'（未计其他成本）。';
  }
  return Object.freeze({form,close,refundImpact,
    confirm:async(note,action='确认')=>(await form('请确认',[],action,note))!==null,
    notice:note=>form('操作结果',[],'知道了',note,true)});
})();
