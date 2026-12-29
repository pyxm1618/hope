'use strict';
// The host owns authorization, draft versions and mutations.
window.HopeFolioStudio=(({escape:e})=>{
 const $=id=>document.getElementById(id);
  const section = (id,page,cls,inner,handlers) => {
    const view=$('view-'+id);
    if(!view || view.hidden)return null;
    let current=$('j-'+id+'-screen');
    if(!current){
      current=document.createElement('article');current.id='j-'+id+'-screen';view.append(current);
    }
    const changed=current.dataset.jPage!==page||current.className!=='j-screen '+cls;
    current.className='j-screen '+cls;
    current.dataset.jPage=page;delete current.dataset.design;
    current.innerHTML=inner;
    for(const input of current.querySelectorAll("textarea[maxlength]"))window.HopeText.bind(input,input.maxLength);
    if(id==='studio'&&page!=='06')current.querySelector('.actions')?.classList.add('j-guide-actions');
    for(const b of current.querySelectorAll('[data-j-act]')){
      const handler=handlers[b.dataset.jAct];
      if(handler)b.onclick=evt=>handler(current,evt,b);
      else b.hidden=true;
    }
    current.removeAttribute('aria-busy');
    if(changed){
      window.scrollTo(0,0);
      const title=current.querySelector('.bar h2')||current.querySelector('.paper h2');
      if(title){title.tabIndex=-1;title.focus({preventScroll:true});}
    }
    return current;
  };
 const act=(id,label,kind='')=>'<button type="button" data-j-act="'+id+'" class="'+kind+'">'+label+'</button>';
 const ink=(id,label,value,placeholder)=>'<div class="ws-writing"><textarea class="ws-ink" id="'+id+'" aria-label="'+label+
   '" maxlength="500" rows="4" placeholder="'+placeholder+'" autocomplete="off" spellcheck="false">'+e(value)+'</textarea><span class="ws-wet" aria-hidden="true"></span></div>';
 const header=(right='')=>window.HopeControls.bar('ws-brand',act('back','返回','ui-back'),right);
 const status=text=>text?'<p class="ws-status" role="status">'+e(text)+'</p>':'';
 const cutoff=(iso,now)=>iso&&Number.isFinite(Date.parse(iso))?'<p class="ws-deadline">'+(Date.parse(iso)-Date.parse(now)<=86400000?'即将截止，请在':'请在')+' <time datetime="'+e(iso)+'">'+e(new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'long',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(iso)))+'</time> 前锁上礼盒。</p>':'';
 const invite=p=>p.gifts>0?'<button type="button" data-j-act="invite" class="folio-gift-link"><i aria-hidden="true"></i><span><strong>先把礼物送出去</strong><small>还有 '+e(p.gifts)+' 份可以送给亲友</small></span></button>':'';
 function render(section,p,h,id,j,body) {
   const art=window.HopeStudioArt;
   const from=id==='11'&&!p.busy?art?.origin():null;
   const root=section('studio',j,'wish-studio',
     '<div class="ws-light" aria-hidden="true"></div><div class="ws-grain" aria-hidden="true"></div>'+body,h);
   if(!root)return null;
   root.dataset.design=id;
   if(!p.busy&&!root.querySelector('#j-unsaved')&&root.querySelector('textarea')){
     const label=document.createElement('span');
     label.id='j-unsaved';label.setAttribute('role','status');
     root.querySelector('.ws-writing').append(label);
   }
   if(p.busy){
     root.querySelector('.actions').setAttribute('aria-busy','true');
     root.querySelectorAll('button,input[type=radio]').forEach(b=>b.disabled=true);
   }
   art?.paint(root,from);
   root.removeAttribute('data-j-cue');
   return root;
 }
 function recovery(p,h){
   const message=p.busy?'正在接着刚才的话…':h.retry?'暂时没连上，你刚才写的还在。':p.status||'暂时无法继续，你刚才写的还在。';
   return status(message)+(p.busy?'<button type="button" class="ws-primary" disabled>正在梳理…</button>':
     act('retry','重试','ws-primary')+act('reload','重新核对草稿','ws-primary')+
     act('hand',h.retry?'自己写':'继续写',h.retry||h.reload?'ws-link':'ws-primary')+
     (h.retry||h.hand||h.reload?act('mine','历史记录 · 求助','ws-help'):act('mine','历史记录 · 求助','ws-primary')));
 }
 function start(section,p,h,paused){
   const consent=!paused&&h.ask?'<p id="folio-consent">草稿自动保存。点击即同意将本次愿望和问答发给 AI，请勿填写隐私。查看<a href="/h5/privacy" data-legal>隐私政策</a>。</p>':'';
   const action=p.busy?'<button type="button" class="ws-primary" disabled>正在梳理…</button>':
     '<div class="ws-start-row">'+
     act('ask','帮我理一理','ws-primary')+'</div>'+(!h.ask?act('mine','历史记录 · 求助','ws-link'):'');
   const body=header()+
     '<div class="ws-start"><div class="ws-intro"><h3>'+(p.when==='明年'?'到了明年':'到了开封那天')+'，<br>你希望哪件事不一样？</h3></div>'+
     (paused?'<div class="ws-writing"><p class="folio-kept ws-ink" tabindex="0">'+e(p.choice||p.input||p.wish)+'</p></div>':
       ink('j-idea','我的想法',p.input,'先写一句，几个词也好…'))+
     '<footer class="actions">'+(paused?recovery(p,h):(p.busy?'':status(p.status))+consent+action)+invite(p)+cutoff(p.deadline,p.serverNow)+'</footer></div>';
   const root=render(section,p,h,paused?'38':'08',paused?'30':'03',body);
   root?.querySelector('[data-j-act=ask]')?.setAttribute('aria-describedby','folio-consent');
   return root;
 }
 function questionTitle(text){
   const parts=String(text).match(/^(.{3,10}?[，。])(.{3,12})$/u);
   return parts?'<span>'+e(parts[1])+'</span><span>'+e(parts[2])+'</span>':e(text);
 }
 const pen='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m3 21 3-11 9-5 4 4-5 9-11 3Zm0 0 7-7m4-8 3-3 4 4-3 3"/><circle cx="11" cy="13" r="1.5"/></svg>';
 const chat='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 18C-2 12 4 3 12 3c6 0 10 3 10 8s-5 9-13 8l-4 3Z"/><path d="M8 11h.1M12 11h.1M16 11h.1" stroke-width="2.6"/></svg>';
 function questioning(section,p,h){
   const choices=p.options||[];
   const option=(text,i)=>'<button type="button" class="ws-option" data-choice="'+i+'"><span>'+e(text)+'</span></button>';
   const earlier=h.earlier?act('earlier','上一题'):'';
   const body='<canvas class="ws-silk" aria-hidden="true"></canvas>'+header(earlier)+
     '<div class="ws-said"><span aria-hidden="true">「</span><blockquote class="folio-echo ws-ink">'+e(p.previous)+'</blockquote><span aria-hidden="true">」</span></div>'+
     '<div class="ws-conversation"><span class="ai-mark">AI 生成</span><h3 tabindex="-1" class="ws-question'+(Array.from(p.question).length>20?' ws-long':'')+'" aria-label="'+e(p.question)+'">'+questionTitle(p.question)+'</h3>'+
     '<div class="ws-responses">'+
       '<div class="ws-options"><p class="answer-hint">点选一个回答，AI 会接着问</p>'+choices.map(option).join('')+
         '<button type="button" class="answer-own">'+pen+'自己回答<small hidden>草稿</small></button></div>'+
       '<div class="j-other-answer" hidden><p class="answer-hint">发送后，AI 会接着问</p>'+
         ink('j-followup','我的回答',p.input,'写下你的回答…')+
         '<div class="answer-tools"><button type="button" class="answer-back">返回选项</button>'+
         act('ask','发送给 AI','ws-primary answer-send')+'</div></div></div>'+
     '<footer class="actions"><span id="j-unsaved" role="status"></span>'+status(p.status)+
       act('hand','已经想好了？<strong>直接写愿望</strong>','write-wish')+'</footer></div>';
   const root=render(section,p,h,'11','04',body);
   if(!root)return root;
   const input=root.querySelector('#j-followup'),send=root.querySelector('.answer-send');
   const options=root.querySelector('.ws-options'),own=root.querySelector('.answer-own');
   const other=root.querySelector('.j-other-answer'),back=root.querySelector('.answer-back');
   const sync=()=>{
     const filled=!!window.HopeText.size(input.value);
     send.disabled=p.busy||!h.ask||!filled||!input.validity.valid;
     own.querySelector('small').hidden=!filled;
   };
   const compose=active=>{
     options.hidden=active;other.hidden=!active;
     back.hidden=!choices.length;
     root.querySelector('.ws-responses').scrollTop=0;
     sync();
   };
   own.onclick=()=>{compose(true);input.focus();};
   back.onclick=()=>{compose(false);own.focus({preventScroll:true});};
   input.addEventListener('input',sync);
   input.addEventListener('compositionend',sync);
   // Older saved questions can be open-ended. Never invent options for them.
   compose(!choices.length||p.busy&&!!p.input&&!p.choice);
   input.readOnly=p.busy;
   root.querySelectorAll('[data-choice]').forEach(b=>{
     b.disabled=p.busy||!h.ask;
     const answer=choices[Number(b.dataset.choice)];
     if(p.busy&&p.choice===answer)b.classList.add('answer-selected');
     b.onclick=()=>h.ask(root,null,b);
   });
   return root;
 }

 function ready(section,p,h){
   const when=p.date?'<time datetime="'+e(p.date)+'">'+e(p.date.replace(/^(\d{4})-0?(\d{1,2})-0?(\d{1,2})$/,'$1年$2月$3日'))+'</time>':'开封日';
   const title=p.when==='明年'?'给明年的自己':'给未来的自己';
   const html=header()+'<div class="ws-ready ws-editing">'+
     '<div class="wish-heading"><h3>'+title+(p.aiDraft?'<small class="ai-mark">AI 生成，请核对</small>':'')+'</h3>'+
       (h.resume?act('resume',chat+'继续和 AI 聊','resume-chat'):'')+'</div>'+ink('j-wish','愿望正文',p.wish,'写下你的愿望…')+
     '<div class="ws-box" aria-hidden="true"></div>'+
     '<span id="j-unsaved" role="status" aria-live="polite"></span>'+
     '<footer class="actions">'+status(p.status)+
     '<p>'+(window.HopeFolio.nextAnniversary(p.date)?'明年今天，':'')+when+' 开封</p>'+
     act('seal',p.needsReply?'下一步':'锁上礼盒','ws-primary')+'</footer></div>';
   const root=render(section,p,h,'13','05',html);
   if(root){
     const edit=root.querySelector('#j-wish'),done=root.querySelector('[data-j-act=seal]');
     const sync=()=>{
       done.disabled=p.busy||!window.HopeText.size(edit.value)||!edit.validity.valid;
       root.classList.toggle('ws-long-wish',Array.from(edit.value).length>55||edit.value.split('\n').length>4);
     };
     edit.addEventListener('input',sync);
     sync();
   }
   return root;
 }
 return {
   opening:(p,h)=>start(section,p,h,false),
   questioning:(p,h)=>questioning(section,p,h),
   ready:(p,h)=>ready(section,p,h),
   paused:(p,h)=>start(section,p,h,true),
 };
})({escape:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))});
