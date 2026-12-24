'use strict';
// Received content must come from an order-bound receipt. Never infer
// ownership, an anniversary question, addressees or unread state from art.
window.HopeAlbum=(()=>{
 const F=window.HopeFolio,{e,bar,surface,action,art,shortDate}=F;
 // Preserve the exact original punctuation and spaces; only a compact
 // source with a few complete clauses gets verse-like visual line breaks.
 function clauses(v){const t=String(v||''),a=t.match(/[^，。！？；,!?;]+[，。！？；,!?;]?|[，。！？；,!?;]/gu)||[];
  return t.length<=90&&a.length>=2&&a.length<=6&&a.every(x=>x.length>=3)&&a.join('')===t?a.map(x=>'<span class="fc-phrase">'+e(x)+'</span>').join(''):e(t);}
 const statuses={ACHIEVED:'已实现',PARTIAL:'部分实现',IN_PROGRESS:'仍在努力',LET_GO:'不再想实现'};
 // Immutable same-origin public illustrations only. A slow/failed resource
 // cannot block reading, posting, reporting or returning to the archive.
 const assetBase=new URL('assets/visual-c/',document.currentScript.src), decoded=new Map();
 const artFor={'27':['slip-box','slip-binding'],'28':['gift-open','arrival-trail','arrival-curl'],'29':['notebook-top','notebook-bottom'],'30':['wish-sheet'],'31':['gift-closed'],'32':['letter-paper','envelope','ribbon','ribbon-loop','letter-underlay','wax'],'33':['journal']};
 function prewarm(id){return Promise.all((artFor[id]||[]).map(name=>{
   if(!decoded.has(name)){const img=new Image();img.src=new URL(name+'.webp',assetBase).href;
     const promise=img.decode?img.decode():new Promise((ok,no)=>{img.onload=ok;img.onerror=no;if(img.complete&&img.naturalWidth)ok()});
     decoded.set(name,promise.then(()=>img,()=>{decoded.delete(name);return null}));}return decoded.get(name);}));}
 function artwork(page,id){
   page.dataset.artState='loading';const notice=document.createElement('span');notice.className='fc-art-message';notice.setAttribute('role','status');notice.textContent='插画加载中';notice.hidden=true;page.append(notice);
   const timer=setTimeout(()=>{if(page.isConnected&&page.dataset.artState==='loading')notice.hidden=false},140);
   prewarm(id).then(images=>{clearTimeout(timer);page.dataset.artState=images.every(Boolean)?'ready':'unavailable';notice.remove();});
   return page;
 }
 // Large signatures in the reference are fine ink rather than the
 // bold full-width brush. Only thin short names actually covered by the
 // loaded local handwriting face. Rare fallback glyphs stay untouched.
 const faceCoverage=new WeakMap();
 function thinSignature(node){
   const name=node.textContent,chars=Array.from(name);
   if(!document.fonts||chars.length>4||!name.trim())return;
   document.fonts.load('500 48px "Hope Folio Hand"',name).then(faces=>{
     const ranges=faces.filter(f=>f.status==='loaded'&&f.family.replace(/["']/g,'')==='Hope Folio Hand').flatMap(f=>{
       if(!faceCoverage.has(f)){const r=f.unicodeRange.split(',').flatMap(x=>{const m=/^U\+([0-9A-F]+)(?:-([0-9A-F]+))?$/i.exec(x.trim());
          return m?[[parseInt(m[1],16),parseInt(m[2]||m[1],16)]]:[];});faceCoverage.set(f,r);}return faceCoverage.get(f);});
     if(node.isConnected&&chars.every(c=>ranges.some(([a,b])=>a<=c.codePointAt(0)&&c.codePointAt(0)<=b)))node.classList.add('fc-fine-signature');
   }).catch(()=>{});
 }
 function archiveCard(item,state,when,info,main,rest,meta){
  if(item.is_unlocked&&item.has_unlockable_content)prewarm('28');
  const card=document.createElement('section');card.className='fa-slip';card.dataset.purchase=item.is_buyer?'own':'gift';
  const isDeadline=item.my_wish_status==='EDITING'||(item.my_wish_status==='EXPIRED'&&!item.has_unlockable_content);
  card.innerHTML='<div class="fa-record"><span>'+e(state==='已封存'?'礼盒已锁上':state)+'</span>'+art('history-lock')+'<h3>'+e(isDeadline?when.replace(/ 截止$/,''):shortDate(item.unlock_date))+'</h3><small>'+(isDeadline?'填写截止':'开封日')+'</small></div>';
  const head=card.firstElementChild,all=rest.slice(),row=document.createElement('div');row.className='fa-row';
  const keepsake=main&&main.textContent.trim()==='查看纪念票';
  if(main&&!keepsake)row.append(main);
  const fav=all.filter(b=>/设置提醒|开启提醒|保存我的回访凭证|设置开封短信/.test(b.textContent)).sort((a,b)=>Number(b.textContent==='设置提醒')-Number(a.textContent==='设置提醒'));
  for(const b of fav){if(b.textContent==='保存我的回访凭证'){b.setAttribute('aria-label','保存纪念卡（保存我的回访凭证）');b.title='保存我的回访凭证';b.textContent='保存纪念卡';}row.append(b);all.splice(all.indexOf(b),1);}
  if(row.childElementCount)head.after(row);
  if(meta){const m=document.createElement('p');m.className='fa-sms-status';m.textContent=meta;card.append(m);}
  if(info.length&&!info.every(x=>x==='自己购买'||x==='来自好友的邀请')){const p=document.createElement('p');p.textContent=info.join(' · ');all.unshift(p);}
  const invite=all.find(b=>/我的邀请|历史邀请/.test(b.textContent));if(invite){all.splice(all.indexOf(invite),1);const d=document.createElement('div');d.className='fa-present';
    if(item.available_count>0){const lab=document.createElement('strong');lab.textContent='还可以送 '+item.available_count+' 份礼物';d.append(lab);invite.textContent='送礼物给朋友';}d.append(invite);card.append(d);
    if(item.available_count>0&&item.write_window_active&&item.write_deadline_at){
      const deadline=new Date(item.write_deadline_at);if(Number.isFinite(+deadline)){const parts=Object.fromEntries(new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(deadline).map(v=>[v.type,v.value]));
        const hint=document.createElement('p');hint.className='fc-deadline';hint.textContent='朋友需在 '+parts.month+' 月 '+parts.day+' 日 '+parts.hour+':'+parts.minute+' 前锁上礼盒。';card.append(hint);}}}
  if(keepsake){main.classList.add('fc-keepsake');card.append(main);}
  if(all.length){const details=document.createElement('details'),s=document.createElement('summary');s.textContent='更多操作';details.append(s,...all);card.append(details);}
  return card;
 }
 function archive(cards,h){
  const p=surface('27',bar('')+'<h2>历史记录</h2><nav class="fa-tabs" aria-label="记录类型"></nav><div class="fa-records"></div>',[h.extra,h.vendor&&action('我的摊位',h.vendor),h.history&&action('历史邀请',h.history),action('返回',h.back)]);
  const top=p.querySelector('.ff-bar span');top.append(action('我的订单',h.orders));const container=p.querySelector('.fa-records'),tabs=p.querySelector('.fa-tabs');
  const paged=cards.some(c=>c.tagName==='NAV');let selection=cards.find(c=>c.dataset.purchase)?.dataset.purchase||'own';
  function show(type){selection=type;const filtered=cards.filter(c=>!c.dataset.purchase||c.dataset.purchase===type);container.replaceChildren(...filtered);
    if(!filtered.some(c=>c.tagName!=='NAV')){const label=document.createElement('p');label.textContent=paged?'本页没有这类记录。':'还没有这类记录。';container.prepend(label);if(!cards.some(x=>x.dataset.purchase)&&h.offer)container.append(h.offer);}
    tabs.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.filter===type)));}
  [['own','我买的'],['gift','朋友送的']].forEach(([key,label])=>{const b=action(label,()=>show(key));b.dataset.filter=key;tabs.append(b)});show(selection);return artwork(p,'27');
 }
 function arrival(v,h){
  const n=v.received_notes_count,p=surface('28',bar('')+'<div class="fc-return-hero"><h2>一年了，<br>你回来啦。</h2><p><time datetime="'+e(v.unlock_date)+'">'+e(shortDate(v.unlock_date))+'</time> · 开封日</p><i class="fc-arrival-art" aria-hidden="true"></i></div><div class="fa-arrival-note">'+(v.sealed_wish_id?'曾经写下的愿望，还在这里。':'朋友写给你的礼物，还在这里。')+(n?'<div>还有 <b>'+e(n)+'</b> 份礼物可以拆。</div>':'')+'</div>',[action(v.sealed_wish_id?'打开我的愿望':'拆开收到的礼物',h.open,true)]);p.querySelector('.ff-bar span').append(action('历史记录',h.back));if(v.sealed_wish_id)prewarm('29');return artwork(p,'28');
 }
 function revisit(w,root,h){
  const p=surface('29',bar('仅自己可见')+'<section class="fa-paper fc-question"><p>还记得这道题吗？</p><h2>'+e(w.revisit_question)+'</h2><label for="revisit-ans"><span>今天的回答</span></label><textarea id="revisit-ans" maxlength="500" rows="3" placeholder="写下现在的想法"></textarea><div class="fc-page-actions"></div></section>');p.id='j-unlock-screen';
  const run=async(kind)=>{const ans=p.querySelector('textarea').value.trim();if(kind==='ANSWER'&&!ans){p.querySelector('textarea').focus();return;}
    const bs=[...p.querySelectorAll('button')];bs.forEach(b=>b.disabled=true);try{await h.submit(kind,ans)}catch(err){if(p.isConnected)h.fail(err)}finally{bs.forEach(b=>b.disabled=false)}};
  p.querySelector('.fc-page-actions').append(action('看看去年的答案',()=>run('ANSWER'),true),action('跳过，直接读愿望',()=>run('SKIP')));
  p.lastElementChild.append(action('历史记录',h.back));root.replaceChildren(p);prewarm('30');return artwork(p,'29');
 }
 function open(root,w,items,h){
  const letters=items.received_notes.map(x=>({...x}));let current,seq=0,busy=false;
  function mount(id,html,buttons){++seq;busy=false;const p=surface(id,html,buttons);p.id='j-unlock-screen';root.replaceChildren(p);current=p;window.scrollTo(0,0);return artwork(p,id);}
  function wish(){if(!h.valid())return;if(!w)return list();const n=letters.filter(x=>!x.read).length;
    if(letters.length)prewarm('31');const cmp=w.revisit_question&&w.revisit_old_answer&&w.revisit_valid!==false;
    const keep=w.original_input||w.qa_history?.length||(w.ai_analysis&&w.analysis_valid!==false);
    const html=bar('仅自己可见')+'<section class="fa-paper fa-wish"><small>一年前写给自己</small><h2>'+clauses(w.final_wish)+'</h2>'+
      (cmp?'<div class="fa-compare"><div><b>去年的回答</b><p>'+e(w.revisit_old_answer)+'</p></div><div><b>今天的回答</b><p>'+e(w.revisit_new_answer||'已跳过')+'</p></div></div>':'')+
      (keep?'<details><summary>展开当时的对话</summary>'+(w.original_input?'<p>原话：'+e(w.original_input)+'</p>':'')+(w.qa_history||[]).map(t=>'<p>'+e(t.role==='AI_ASK'?'当时的提问：':t.role==='USER_FEEDBACK'?'你的补充：':'当时的记录：')+e(t.content)+'</p>').join('')+(w.ai_analysis&&w.analysis_valid!==false?'<p>当时的简析（AI 辅助）：'+e(w.ai_analysis)+'</p>':'')+'</details>':'')+'<div class="fc-page-actions"></div></section>';
    const page=mount('30',html,[action('历史记录',h.back),action('再给未来写一份',h.restart)]);
    page.querySelector('.fc-page-actions').append(...[letters.length? action(n?'拆朋友的礼物 · '+n+' 份未拆':'再读朋友的礼物',list,true):null,action(w.outcome?'查看或修改后来记录':'记下后来的事',outcome,!letters.length)].filter(Boolean));
  }
  function list(){if(!h.valid())return;
    if(letters.length)prewarm('32');const count=letters.length,fmt=new Intl.NumberFormat('zh-Hans-CN-u-nu-hans');
    const sub=count===0?'没有来自朋友的来信。':count===1?'一年前的今天，有一个人惦记着你。':'一年前的今天，有'+(count===2?'两':fmt.format(count))+'份心意留给你。';
    const p=mount('31',bar(shortDate(items.unlock_date))+'<h2>'+(count?'先拆谁的礼物？':'还没有收到礼物')+'</h2><p>'+e(sub)+'</p><div class="fa-gift-list"></div>',[action('回到我的存折',w?wish:h.back),action('历史记录',h.back),action('再许一个愿',h.restart)]);
    const dest=p.querySelector('.fa-gift-list');
    letters.forEach(l=>{const b=action('',()=>read(l));b.className='fa-letter';if(Array.from(l.sender_display_name||'').length>4)b.dataset.longName='true';b.setAttribute('aria-label',(l.read?'重读':'拆开')+' '+l.sender_display_name+' 的礼物');b.innerHTML='<div class="fc-gift" role="img" aria-label="礼盒"><time datetime="'+e(items.unlock_date)+'">'+e(shortDate(items.unlock_date))+'</time></div><span><strong>'+e(l.sender_display_name)+'</strong><small>'+ (l.read?'已拆开 · 再读':'拆开 ↗')+'</small></span>';dest.append(b);thinSignature(b.querySelector('strong'));});
  }
  async function read(l){if(!h.valid()||busy)return;busy=true;const at=seq,home=current;
   try{const result=await h.read(l.note_id);if(at!==seq||!h.valid()||!home.isConnected)return;
    // Report the actual authorized opened note, not an illustration, another
    // sender's note, a list index, or a guessed note identifier.
    if(result.note_id!==l.note_id)throw Error('来信结果不一致，请重新打开。');l.read=true;
    const next=letters.find(x=>!x.read);const p=mount('32',bar('')+'<div class="fc-stationery"><i class="fc-envelope" aria-hidden="true"></i><section class="fa-paper fa-letter-page"><small>'+e(l.sender_display_name)+'送给你的祝福</small><h2>写给你，</h2><p>'+e(result.body)+'</p><strong>'+e(l.sender_display_name)+'</strong>'+'<i class="fc-wax" aria-hidden="true"></i></section><i class="fc-ribbon" aria-hidden="true"></i></div>',[next&&action('拆开'+next.sender_display_name+'的礼物',()=>read(next),true),!next&&action('全部礼物',list,true),w&&action('记下后来的事',outcome),action('历史记录',h.back),action('再许一个愿',h.restart)]);
    p.querySelector('.ff-bar span').append(action('全部礼物',list));
    const report=h.reportLetter(result.note_id);report.className='ff-link fa-report';
    p.querySelector('.ff-actions').append(report);
   }catch(error){if(at===seq&&h.valid())h.fail(error);}finally{if(at===seq)busy=false;}}
  function outcome(){if(!w||!h.valid())return;const p=mount('33',bar('仅自己可见')+'<section class="fa-paper fc-journal"><h2>这一年，<br>后来怎样？</h2><p>记下后来的事。</p><label><span>愿望进展</span> <select aria-label="愿望进展">'+Object.entries(statuses).map(([s,lb])=>'<option value="'+s+'">'+lb+'</option>').join('')+'</select></label><textarea aria-label="后来的事" maxlength="300" rows="6" placeholder="写下后来发生的事……"></textarea><div class="fc-page-actions"></div></section>',[]);
    const status=p.querySelector('select'),txt=p.querySelector('textarea');status.value=w.outcome?.outcome_status||'ACHIEVED';txt.value=w.outcome?.reflection||'';
    const save=action('保存这段记录',async()=>{if(busy)return;busy=true;save.disabled=true;const data={outcome_status:status.value,reflection:txt.value.trim()};try{await h.save(data);if(p.isConnected&&h.valid()){w.outcome=data;wish();}}catch(err){if(p.isConnected&&h.valid())h.fail(err);}finally{if(p.isConnected){busy=false;save.disabled=false;}}},true);
    p.querySelector('.fc-page-actions').append(save,action('下次再写',wish));}
  if(w)wish();else list();
 }
 return {archiveCard,archive,arrival,revisit,open};
})();
