'use strict';
// The case API returns a stable original number and append-only public
// messages/status history. Equal text alone proves neither a new submission
// nor a reopening. Capture the authorized pre-submit state and compare
// exact history, without assuming clock granularity or persisting content.
window.HopeSupportReceipt=(()=>{
  const statuses=['SUBMITTED','IN_REVIEW','WAITING_EXTERNAL','CLOSED','REOPENED'];
  const valid=item=>!!item&&typeof item.case_no==='string'&&!!item.case_no&&statuses.includes(item.status)&&
    Array.isArray(item.entries)&&item.entries.every(e=>typeof e.actor_role==='string'&&typeof e.kind==='string'&&
      typeof e.body==='string'&&typeof e.created_at==='string');
  const matching=(entry,role,body)=>entry.actor_role===role&&entry.kind==='MESSAGE'&&entry.body===body;
  const scoped=(items,role,reason)=>{
    if(!Array.isArray(items)||items.some(x=>!valid(x)||x.author_role!==role||typeof x.reason!=='string'))throw Error('无法核实原单工单');
    const rows=items.filter(x=>x.reason===reason);
    if(rows.length>1||rows.some(x=>!valid(x)))throw Error('无法核实原单工单');
    return rows[0]??null;
  };
  const signature=e=>JSON.stringify([e.actor_role,e.kind,e.body,e.created_at]);
  function baseline(items,role,reason){
    const prior=scoped(items,role,reason);
    return prior?{id:prior.case_no,status:prior.status,entries:prior.entries.map(signature)}:null;
  }
  function direct(item,role,reason,body){
    return valid(item)&&item.author_role===role&&item.reason===reason&&item.entries.some(e=>matching(e,role,body));
  }
  function reconcile(items,role,reason,body,before){
    let current;
    try{current=scoped(items,role,reason);}catch{return {state:'unknown'};}
    if(!current)return {state:before?'unknown':'missing'};
    if(!before)return current.entries.some(e=>matching(e,role,body))?{state:'received',record:current}:{state:'missing'};
    if(current.case_no!==before.id||current.entries.length<before.entries.length||
      !before.entries.every((sig,index)=>signature(current.entries[index])===sig))return {state:'unknown'};
    const newer=current.entries.slice(before.entries.length),newMessage=newer.findIndex(e=>matching(e,role,body));
    if(before.status==='CLOSED'){
      // Reopening is a distinct persisted event followed by that actor's
      // message; an old closed case containing that text is not a receipt.
      if(newMessage>=0&&newer.slice(0,newMessage).some(e=>e.actor_role===role&&e.kind==='STATUS'&&e.body==='REOPENED'))
        return {state:'received',record:current};
      if(current.status!=='CLOSED'||newMessage>=0)return {state:'unknown'};
      return {state:'missing'};
    }
    if(newMessage>=0)return {state:'received',record:current};
    if(current.status!=='CLOSED'&&current.entries.some(e=>matching(e,role,body)))
      return {state:'existing',record:current};
    return {state:'missing'};
  }
  return Object.freeze({baseline,direct,reconcile});
})();
