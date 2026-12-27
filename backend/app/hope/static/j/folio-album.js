'use strict';
// Received content must come from an order-bound receipt. Never infer
// ownership, an anniversary question, addressees or unread state from art.
window.HopeAlbum=(()=>{
 const F=window.HopeFolio,{e,bar,surface,action,art,shortDate}=F;
 // Preserve the exact original punctuation and spaces; only a compact
 // source with a few complete clauses gets verse-like visual line breaks.
 function clauses(v){const t=String(v||''),a=t.match(/[^，。！？；,!?;]+[，。！？；,!?;]?|[，。！？；,!?;]/gu)||[];
  return t.length<=90&&a.length>=2&&a.length<=6&&a.every(x=>x.length>=3)&&a.join('')===t?a.map(x=>'<span class="fc-phrase">'+e(x)+'</span>').join(''):e(t);}
 const movement=()=>!matchMedia('(prefers-reduced-motion: reduce)').matches;
 const today=()=>new Date(Date.now()+8*3600000).toISOString().slice(0,10);
 function decorate(node,frames,duration,delay=0){
   if(movement()&&node?.animate)node.animate(frames,{duration,delay,easing:'cubic-bezier(.2,.72,.18,1)',fill:'backwards'});
 }
 function lift(node,delay=0){
   decorate(node,[{opacity:0,translate:'0 14px'},{opacity:1,translate:'0 0'}],450,delay);
 }
 // Immutable same-origin public illustrations only. A slow/failed resource
 // cannot block reading, posting, reporting or returning to the archive.
 const assetBase=new URL('assets/visual-c/',document.currentScript.src), decoded=new Map();
 const artFor={'27':['slip-box','slip-binding'],'28':['gift-open','arrival-trail','arrival-curl'],'29':['notebook-top','notebook-bottom'],'30':['wish-sheet'],'31':['gift-closed'],'32':['letter-paper','envelope','ribbon','ribbon-loop','letter-underlay','wax'],'33':['journal']};
 function prewarm(id,names=artFor[id]||[]){return Promise.all(names.map(name=>{
   if(!decoded.has(name)){const img=new Image();img.src=(window.HopePublicAsset||((url)=>url))(new URL(name+'.webp',assetBase).href);
     const promise=img.decode?img.decode():new Promise((ok,no)=>{img.onload=ok;img.onerror=no;if(img.complete&&img.naturalWidth)ok()});
     decoded.set(name,promise.then(()=>img,()=>{decoded.delete(name);return null}));}return decoded.get(name);}));}
 function artwork(page,id,names=artFor[id]||[]){
   page.dataset.artState='loading';const notice=document.createElement('span');notice.className='fc-art-message';notice.setAttribute('role','status');notice.textContent='插画加载中';notice.hidden=true;page.append(notice);
   const timer=setTimeout(()=>{if(page.isConnected&&page.dataset.artState==='loading')notice.hidden=false},140);
   prewarm(id,names).then(images=>{clearTimeout(timer);page.dataset.artState=images.every(Boolean)?'ready':'unavailable';notice.remove();});
   return page;
 }
 // No partial or three-glyph specimen rendering. Only select the local
 // signature face if its real cmap covers the complete name. Fallback and
 // long names remain live, unaltered text; no private text leaves this tab.
 const faceCoverage=new WeakMap();
 function thinSignature(node){
   const name=node.textContent,chars=Array.from(name),family='Hope Album Signature';
   if(!document.fonts||!name.trim())return;
   const faces=[...document.fonts].filter(f=>f.family.replace(/["']/g,'')===family);
   const ranges=faces.flatMap(f=>{
     if(!faceCoverage.has(f)){const r=f.unicodeRange.split(',').flatMap(x=>{const m=/^U\+([0-9A-F]+)(?:-([0-9A-F]+))?$/i.exec(x.trim());
       return m?[[parseInt(m[1],16),parseInt(m[2]||m[1],16)]]:[];});faceCoverage.set(f,r);}return faceCoverage.get(f);});
   if(!chars.every(c=>ranges.some(([a,b])=>a<=c.codePointAt(0)&&c.codePointAt(0)<=b)))return;
   document.fonts.load('400 48px "'+family+'"',name).then(loaded=>{
      if(node.isConnected&&loaded.length&&loaded.every(f=>f.status==='loaded')){
        node.classList.add('fc-signature-face');if(chars.length<=4)node.classList.add('fc-fine-signature');
      }
   }).catch(()=>{});
 }
 function archiveCard(item,state,when,info,main,rest,meta){
  const letters=F.letterProgress(item);
  if(item.is_unlocked&&item.has_unlockable_content&&letters!=='remaining'&&letters!=='read')prewarm('28');
  const card=document.createElement('section');card.className='fa-slip';card.dataset.purchase=item.is_buyer?'own':'gift';
  const isDeadline=item.my_wish_status==='EDITING'||(item.my_wish_status==='EXPIRED'&&!item.has_unlockable_content);
  const dateLabel=isDeadline?'填写截止　'+when.replace(/ 截止$/,''):'开封日　'+shortDate(item.unlock_date);
  card.innerHTML='<div class="fa-record"><span>'+e(state)+'</span>'+art('history-lock')+'<h3>'+e(dateLabel)+'</h3></div>';
  if(item.is_unlocked&&item.has_unlockable_content){
    const read=item.wish_opened||(!item.sealed_wish_id&&Number.isInteger(item.unread_letters)
      &&item.unread_letters>=0&&item.unread_letters<item.received_notes_count);
    const badge=card.querySelector('[data-art="history-lock"]');
    const image=new Image();
    image.alt='';
    image.onload=()=>{badge.replaceChildren(image);badge.classList.add('unlocked')};
    image.src=window.HopeParcel.url(read?39:0);
    if(read&&!item.sealed_wish_id)card.querySelector('.fa-record>span').textContent=item.unread_letters?'还有 '+item.unread_letters+' 封未拆':'已开封';
  }
  const editing=item.my_wish_status==='EDITING';
  const head=card.firstElementChild;
  const reference=item.experience_no?(' · 存折尾号 '+String(item.experience_no).slice(-4)):'';
  const source=document.createElement('small');
  source.className='book-source';
  source.textContent=(item.is_buyer?'我买的':'朋友送的')+reference;
  head.prepend(source);
  const title=head.querySelector('span');
  if(editing){
    card.classList.add('writing');
    title.textContent='我的愿望还没写完';
  }else if(state==='已封存')title.textContent='我的愿望已锁好';
  const addLine=(text,cls)=>{
    const line=document.createElement('p');line.className=cls;line.textContent=text;card.append(line);
  };
  const all=rest.slice();
  const take=text=>{
    const index=all.findIndex(node=>node.textContent===text);
    return index<0?null:all.splice(index,1)[0];
  };
  const saved=take('保存我的回访凭证'),remind=take('设置提醒');
  if(saved)saved.textContent='保存入口';
  const invite=take('我的邀请')||take('历史邀请');
  const receipt=main?.textContent.trim()==='查看纪念票'?main:null;
  if(receipt)main=null;
  const available=item.available_count||0,pending=item.awaiting_count||0,claimed=item.claimed_count||0;
  if(invite){
    const labels=[];
    if(available)labels.push('还可送 '+available+' 份');
    if(pending)labels.push(pending+' 份待领取');
    if(claimed)labels.push(claimed+' 份已领取');
    if(labels.length)addLine(labels.join('　·　'),'book-gifts');
    if(available)invite.textContent='送礼物给朋友';
    if((pending||available)&&item.write_window_active&&item.write_deadline_at){
      const cutoff=new Date(item.write_deadline_at);
      const due=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'long',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(cutoff);
      addLine((pending?'请私发邀请卡。':'')+(editing?'朋友和你共用填写期限。':'朋友需在 '+due+' 前领取并写完。'),'book-deadline');
    }
  }
  if(meta)addLine(meta,'fa-sms-status');
  if(info.length&&!info.every(x=>x==='自己购买'||x==='来自好友的邀请'))addLine(info.join(' · '),'book-letters');
  const primary=main||((available||pending)?invite:null)||remind||receipt;
  if(primary){primary.className='book-action';card.append(primary);}
  const tools=document.createElement('div');tools.className='book-tools';
  for(const b of [invite,remind,saved]){
    if(!b||b===primary)continue;
    if(b===invite&&!available&&!pending){all.unshift(b);continue;}
    b.className='book-secondary';tools.append(b);
  }
  if(receipt&&receipt!==primary)all.unshift(receipt);
  if(all.length){
    const details=document.createElement('details'),summary=document.createElement('summary');
    summary.textContent='更多操作';details.append(summary,...all);tools.append(details);
  }
  if(tools.childElementCount)card.append(tools);
  return card;
 }
 function archive(cards,h){
  const p=surface('27',bar('')+'<h2>'+(h.scoped?'这份礼物的记录':'我的存折')+'</h2><nav class="fa-tabs" aria-label="记录类型"></nav><div class="fa-records"></div>');
  p.classList.add('passbook');
  p.querySelector('.ff-actions').remove();
  const brand=p.querySelector('.ff-bar strong');
  if(h.scoped)brand.replaceWith(action(h.backLabel,h.back));
  const top=p.querySelector('.ff-bar span');
  if(!h.scoped)top.append(action('我的订单',h.orders));
  const list=p.querySelector('.fa-records'),tabs=p.querySelector('.fa-tabs');
  if(h.scoped)tabs.remove();
  else for(const [key,label] of [['all','全部'],['own','我买的'],['gift','朋友送的']]){
    const b=action(label,()=>{if(key!==h.initialFilter)h.onFilter(key);});
    b.dataset.filter=key;b.setAttribute('aria-pressed',String(key===h.initialFilter));tabs.append(b);
  }
  list.append(...(h.pending||[]),...cards);
  if(!list.childElementCount){
    const empty=document.createElement('p');empty.className='book-empty';
    empty.textContent=h.initialFilter==='gift'?'还没有收到朋友的礼物。':h.initialFilter==='own'?'还没有购买记录。':'还没有愿望记录。';
    list.append(empty);
    if(h.offer&&h.initialFilter==='all')list.append(h.offer);
  }
  if(h.history)list.append(action('历史邀请',h.history));
  if(h.extra&&!h.scoped)list.append(h.extra);
  return artwork(p,'27');
 }
 function arrival(v,h){
  const n=Number.isSafeInteger(v.unread_letters)&&v.unread_letters>0?v.unread_letters:0,p=surface('28',bar('')+'<div class="fc-return-hero"><h2>'+(F.today()===v.unlock_date?'一年了':'好久不见')+'，<br>你回来啦。</h2><p><time datetime="'+e(v.unlock_date)+'">'+e(shortDate(v.unlock_date))+'</time> · 开封日</p><i class="fc-arrival-art" aria-hidden="true"></i></div><div class="fa-arrival-note">'+(v.sealed_wish_id?'曾经写下的愿望，还在这里。':'朋友写给你的礼物，还在这里。')+(n?'<div>还有 <b>'+e(n)+'</b> 份写给你的祝福</div>':'')+'</div>',[action(v.sealed_wish_id?'打开我的愿望':'拆开收到的礼物',unpack,true)]);
  p.querySelector('.ff-bar span').append(action('我的存折',h.back));
  const source=p.querySelector('.fc-arrival-art');
  window.HopeParcel.preload();
  const still=new Image();still.alt='';
  still.onload=()=>{source.append(still);source.classList.add('delivered')};
  still.src=window.HopeParcel.url(0);
  decorate(source,[{translate:'40px 8px',rotate:'6deg',opacity:0},{translate:'0 0',rotate:'0deg',opacity:1}],715);
  lift(p.querySelector('.fa-arrival-note'),220);
  let opening=false;
  async function unpack(){
    if(opening)return;
    opening=true;
    const valid=()=>p.isConnected&&!p.closest('[hidden]');
    try{
      if(v.sealed_wish_id)await window.HopeParcel.play({source,valid});
      if(valid())await h.open();
    }finally{opening=false}
  }
  if(v.sealed_wish_id)prewarm('29');
  return artwork(p,'28');
 }
 function revisit(w,root,h){
  const p=surface('29',bar('仅自己可见')+'<section class="fa-paper fc-question"><p>还记得这道题吗？</p><h2>'+e(w.revisit_question)+'</h2><label for="revisit-ans"><span>今天的回答</span></label><textarea id="revisit-ans" maxlength="500" rows="3" placeholder="写下现在的想法"></textarea><div class="fc-page-actions"></div></section>');p.id='j-unlock-screen';
  const input=p.querySelector('textarea');input.required=true;window.HopeText.bind(input,500);
  const run=async(kind)=>{if(kind==='ANSWER'&&!window.HopeText.check(input))return;const ans=window.HopeText.trim(input.value);
    const bs=[...p.querySelectorAll('button')];bs.forEach(b=>b.disabled=true);try{await h.submit(kind,ans)}catch(err){if(p.isConnected)h.fail(err)}finally{bs.forEach(b=>b.disabled=false)}};
  p.querySelector('.fc-page-actions').append(action(F.previousYear(F.chinaDate(w.sealed_at))?'看看去年的答案':'看看当时的答案',()=>run('ANSWER'),true),action('跳过，直接读愿望',()=>run('SKIP')));
  p.querySelector('.ff-bar strong').replaceWith(action('我的存折',h.back));root.replaceChildren(p);lift(p.querySelector('.fc-question'));prewarm('30');return artwork(p,'29');
 }
 function open(root,w,items,h){
  const letters=items.received_notes.map(x=>({...x}));let current,seq=0,busy=false;
  let first=w?.first_open===true;
  const inviteRef=F.inviteReferences(letters,l=>l.sender_display_name);
  const sender=l=>l.sender_display_name+(inviteRef(l)?'（'+inviteRef(l)+'）':'');
  function mount(id,html,buttons){++seq;busy=false;const p=surface(id,html,buttons);p.id='j-unlock-screen';root.replaceChildren(p);current=p;window.scrollTo(0,0);if(id==='31')return p;return artwork(p,id);}
  function wish(){if(!h.valid())return;if(!w)return list();const n=letters.filter(x=>!x.read).length;
    if(letters.length)prewarm('31',letters.length>1?['gift-closed','gift-closed-right']:['gift-closed']);const cmp=w.revisit_question&&w.revisit_old_answer&&w.revisit_valid!==false;
    const keep=w.original_input||w.qa_history?.length||(w.ai_analysis&&w.analysis_valid!==false);
    const html=bar('仅自己可见')+'<section class="fa-paper fa-wish"><div class="wish-scroll" tabindex="0"><small>'+e(F.anniversary(F.chinaDate(w.sealed_at),F.today())?'一年前写给自己':F.chinaDate(w.sealed_at)?F.chinaDate(w.sealed_at)+' 写给自己':'当时写给自己')+'</small><h2>'+clauses(w.final_wish)+'</h2>'+
      (cmp?'<div class="fa-compare"><div><b>'+(F.previousYear(F.chinaDate(w.sealed_at))?'去年的回答':'当时的回答')+'</b><p>'+e(w.revisit_old_answer)+'</p></div><div><b>'+(first?'今天的回答':'重答时的回答')+'</b><p>'+e(w.revisit_new_answer||'已跳过')+'</p></div></div>':'')+
      (keep?'<details><summary>展开当时的对话</summary>'+(w.original_input?'<p>原话：'+e(w.original_input)+'</p>':'')+(w.qa_history||[]).map(t=>'<p>'+e(t.role==='AI_ASK'?'当时的提问：':t.role==='USER_FEEDBACK'?'你的补充：':'当时的记录：')+e(t.content)+'</p>').join('')+(w.ai_analysis&&w.analysis_valid!==false?'<p>当时的简析（AI 辅助）：'+e(w.ai_analysis)+'</p>':'')+'</details>':'')+'</div><div class="fc-page-actions"></div></section>';
    const page=mount('30',html,[action('我的存折',h.back),action('再许一个愿',h.restart)]);
    if(w.revisit_old_answer?.length>26||w.revisit_new_answer?.length>34)page.querySelector('.fa-compare')?.classList.add('expanded');
    if(w.final_wish.length>58)page.querySelector('.fa-wish').classList.add('long');
    if(first){
      first=false;
      lift(page.querySelector('.fa-wish'));
      lift(page.querySelector('.fa-wish h2'),120);
      page.querySelectorAll('.fa-compare>div').forEach((item,i)=>lift(item,450+i*150));
      lift(page.querySelector('.fc-page-actions'),640);
    }
    page.querySelector('.fc-page-actions').append(...[letters.length? action(n?'拆朋友的礼物 · '+n+' 份未拆':'再读朋友的礼物',list,true):null,action(w.outcome?'查看或修改后来记录':'记下后来的事',outcome,!letters.length)].filter(Boolean));
  }
  function list(){if(!h.valid())return;
    const count=letters.length,fmt=new Intl.NumberFormat('zh-Hans-CN-u-nu-hans');
    const unread=letters.filter(l=>!l.read).length;
    const title=!count?'还没有收到礼物':!unread?'再读朋友的礼物':count===1?letters[0].sender_display_name+'给你留了一份礼物':unread<count?'还有 '+unread+' 份礼物未拆':'先拆谁的礼物？';
    const sub=count===0?'没有来自朋友的来信。':count===1?'当时，有一个人惦记着你。':'当时，有'+(count===2?'两':fmt.format(count))+'份心意留给你。';
    const tint='<svg xmlns="http://www.w3.org/2000/svg" class="fc-color-plate" aria-hidden="true" focusable="false"><defs><symbol id="fc-gift-draft" viewBox="0 0 260 247"><path fill="#dbbd9c" d="M9 112 249 94 254 192 232 238 13 231Z"/><path fill="#efdbc1" d="M10 125 235 143 231 235 14 228Z"/><path fill="#d2b394" d="m235 140 20-35-2 86-22 45Z"/><path fill="#f7e9d6" d="m4 103 36-49 214 10 5 33-25 49L4 133Z"/><path fill="#e7cfaf" d="m4 103 230 10 25-46-3 40-23 42L4 135Z"/><path fill="#8c152a" d="m121 76 29 4-9 157-33-2 1-126Z"/><path fill="#ad2336" d="M3 185c24-41 17-94 112-115l11 8C56 89 66 139 45 198l-16-24Z"/><path fill="#8a0d21" d="M220 151c-15-37-22-56-76-76l-2 4c27 24 37 41 54 74l5-16Z"/><path fill="#9e1a32" d="M125 73C76 76 24 63 38 30 49 3 80-4 96 8s20 24 36 55Zm18-9c23-5 46-38 74-27 16 5 33 35 19 49-22 20-64-3-92-6Z"/><path fill="#660b1b" d="M42 33c22-18 39 21 76 32-37 0-80 7-76-32Zm116 43c24-9 52-20 70-13 20 8-2 38-70 13Z"/><path fill="#b32e40" d="M42 29c21-33 44-28 61-9l22 39C90 29 72 3 42 29Zm117 38c17-14 49-33 66-23l12 23c-20-12-51-2-78 8Z"/><path fill="#4c4b20" d="m140 62 60-59 4 2-61 61Z"/><path fill="none" stroke="#8c813e" stroke-width="3" stroke-linecap="round" d="m148 54 18-40m-8 30 18-35m-4 21 15-26m-10 24 25-12m-41 31 27-12m-17 2 36-15m-53 31 28-12"/><path fill="#a62232" d="M121 51q13-11 25 1l-2 31q-12 6-23 0-7-10 0-32Z"/><circle cx="160" cy="64" r="8" fill="#970d1c"/><circle cx="170" cy="56" r="7" fill="#ae2934"/><path fill="none" stroke="#a36c36" stroke-width="6" d="M109 160v-17c0-22 35-24 35 0v17"/><path fill="none" stroke="#eac38a" stroke-width="3.3" d="M110 157v-14c0-21 32-21 32 0v14"/><rect x="81" y="153" width="87" height="41" rx="14" fill="#af7b45"/><rect x="84" y="155" width="81" height="36" rx="13" fill="#e7b779"/><rect x="87" y="158" width="75" height="30" rx="11" fill="#f4dec1"/></symbol><symbol id="fc-gift-draft-right" viewBox="0 0 260 260"><path fill="#e7cfaf" d="M6 113 252 88 241 191 216 253 9 226Z"/><path fill="#eed8bd" d="M7 126 222 154 216 253 9 226Z"/><path fill="#cbb08f" d="m222 154 30-57-9 92-27 64Z"/><path fill="#f9ead9" d="m3 95 44-22 210 8-5 50-31 42L4 138Z"/><path fill="#efdbc3" d="M3 101 222 126 257 81l-7 42-28 51L4 138Z"/><path fill="#a82934" d="M105 86 141 92 126 242 95 238Z"/><path fill="#b32f3a" d="M6 172q20-75 102-92l8 8Q77 117 42 159l-3-16Z"/><path fill="#bf4249" d="M109 85c40 3 78 25 106 124l-19-9-8 29c-12-40-23-106-78-144Z"/><path fill="#7f111c" d="M113 85C71 92-6 96 20 51c21-47 78-15 103 19Zm15-12C148 30 176 9 198 21s42 32 20 59c-18 23-66 9-90-7Z"/><path fill="#c13b46" d="M18 50c32-48 78 0 103 21C83 55 54 25 18 50Zm110 20c29-74 61-63 83-39l8 22c-25-24-47-2-91 17Z"/><path fill="#f1d5c1" d="M153 62q37-37 49-19-1 26-49 19Z"/><path fill="#76663b" d="m109 66-49-63 3-2 51 67Z"/><path fill="none" stroke="#918351" stroke-width="3" stroke-linecap="round" d="m103 50-6-27m-5 15-7-25m-2 14-6-18m10 31-25-16m33 28L66 41m32 19L68 54"/><path fill="#a72933" d="M111 62q11-9 25 0l-2 28q-13 7-24 0Z"/><circle fill="#b3252b" cx="94" cy="58" r="8"/><circle fill="#ce3d42" cx="103" cy="70" r="7"/><g transform="rotate(6 111 188)"><path fill="none" stroke="#ae733d" stroke-width="6" d="M100 175v-17c0-24 31-24 31 0v17"/><path fill="none" stroke="#f1cb90" stroke-width="3.3" d="M101 173v-15c0-21 29-21 29 0v15"/><rect x="68" y="170" width="86" height="37" rx="13" fill="#a67543"/><rect x="70" y="172" width="82" height="33" rx="11" fill="#edbe8c"/><rect x="74" y="175" width="74" height="27" rx="9" fill="#f3dcc1"/></g></symbol></defs></svg>';
    const p=mount('31',bar(shortDate(items.unlock_date))+tint+'<h2>'+e(title)+'</h2><p>'+e(sub)+'</p><div class="fa-gift-list"></div>',[action('回到我的存折',w?wish:h.back),action('我的存折',h.back),action('再许一个愿',h.restart)]);
    const giftNames=count>1?['gift-closed','gift-closed-right']:count?['gift-closed']:[];
    artwork(p,'31',giftNames);
    if(count)prewarm('31',giftNames).then(()=>{if(current===p&&p.isConnected&&h.valid())prewarm('32')});
    const dest=p.querySelector('.fa-gift-list');
    window.HopeParcel.preload();
    if(count===1)p.classList.add('single');
    if(title.length>10)p.classList.add('long');
    if(count>2)p.classList.add('many');
    letters.forEach((l,index)=>{const b=action('',()=>read(l));b.className='fa-letter';b.dataset.read=String(l.read);if(Array.from(l.sender_display_name||'').length>4)b.dataset.longName='true';b.setAttribute('aria-label',(l.read?'重读':'拆开')+' '+sender(l)+' 的礼物');b.innerHTML='<div class="fc-gift" role="img" aria-label="礼盒"><svg class="fc-gift-draft" viewBox="0 0 260 '+(index%2?'260':'247')+'" aria-hidden="true" focusable="false"><use href="#fc-gift-draft'+(index%2?'-right':'')+'"/></svg><time datetime="'+e(items.unlock_date)+'">'+e(shortDate(items.unlock_date))+'</time></div><span><strong>'+e(l.sender_display_name)+'</strong><small>'+(inviteRef(l)?e(inviteRef(l))+'<br>':'')+(l.read?'已拆开 · 再读':'拆开 ↗')+'</small></span>';dest.append(b);lift(b,105*index);thinSignature(b.querySelector('strong'));
      // Each gift keeps its own in-place placeholder until its real image
      // decodes. Failure of one asset cannot erase the other or a true date.
      const box=b.querySelector('.fc-gift'),name=giftNames[index%2];
      prewarm('31',[name]).then(async images=>{
        if(!images[0]||!box.isConnected)return;
        const img=images[0].cloneNode(false);img.alt='';img.className='fc-gift-photo';img.setAttribute('aria-hidden','true');box.insertBefore(img,box.querySelector('time'));
        try{if(img.decode)await img.decode();if(box.isConnected){
          box.dataset.giftArt='ready';
          const model=new Image();model.alt='';model.className='parcel-pose';
          model.onload=()=>{if(box.isConnected){box.append(model);box.classList.add('modeled')}};
          model.src=window.HopeParcel.url(l.read?39:0);
        }}catch(_){img.remove();}
      });
    });
  }
  async function read(l){
    if(!h.valid()||busy)return;
    busy=true;
    const at=seq,home=current,valid=()=>at===seq&&h.valid()&&home.isConnected;
    const selected=home.querySelectorAll('.fc-gift')[letters.indexOf(l)];
    try{
      const result=await h.read(l.note_id);
      if(!valid())return;
      if(result.note_id!==l.note_id)throw Error('来信结果不一致，请重新打开。');
      const firstRead=!l.read;
      l.read=true;
      if(firstRead)await window.HopeParcel.play({source:selected,letter:true,valid});
      if(!valid())return;
      const next=letters.find(x=>!x.read);
      const title=l.sender_display_name+'送给你的祝福'+(inviteRef(l)?' · '+inviteRef(l):'');
      const mail=bar('')+'<div class="fc-stationery"><i class="fc-envelope" aria-hidden="true"></i>'+
        '<section class="fa-paper fa-letter-page"><small>'+e(title)+'</small><h2>'+e(result.recipient_label||'写给你')+'，</h2>'+
        '<p tabindex="0">'+e(result.body)+'</p><strong>'+e(l.sender_display_name)+'</strong></section>'+
        '<i class="letter-pocket" aria-hidden="true"></i><i class="fc-ribbon" aria-hidden="true"></i></div>';
      const p=mount('32',mail,[
        next?action('拆开'+sender(next)+'的礼物',()=>read(next),true):action('全部礼物',list,true),
        w&&action('记下后来的事',outcome),action('我的存折',h.back),action('再许一个愿',h.restart)
      ]);
      p.querySelector('.ff-bar span').append(action('全部礼物',list));
      const report=h.reportLetter(result.note_id);
      report.className='ff-link fa-report';p.querySelector('.ff-actions').append(report);
      const paper=p.querySelector('.fa-letter-page');
      if(result.body.length>32||title.length>11||result.recipient_label?.length>5||result.body.split('\n').length>3)paper.classList.add('verbose');
      if(firstRead){
        lift(p.querySelector('.fc-stationery'));
        decorate(paper,[{transform:'translateY(-6%) scale(.85) rotate(-3deg)'},{transform:'translateY(-26%) scale(.9) rotate(-7deg)',offset:.55},{transform:'rotate(-3.2deg)'}],930,140);
        decorate(p.querySelector('.letter-pocket'),[{opacity:1,translate:'0 0'},{opacity:1,offset:.5},{opacity:0,translate:'0 45%'}],850);
        for(const child of paper.children)lift(child,620);
        lift(p.querySelector('.ff-actions'),710);
      }
    }catch(error){if(valid())h.fail(error)}
    finally{if(at===seq)busy=false}
  }
  function outcome(){
    if(!w||!h.valid()||busy)return;
    ++seq;
    window.HopeOutcome(root,w,h,wish,items.unlock_date);
  }
  if(w)wish();else list();
 }
 return {archiveCard,archive,arrival,revisit,open};
})();
