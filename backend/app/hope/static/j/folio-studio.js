'use strict';
/* Modern seats only. All authority, persisted answers and mutations are owned by
 * the host. data-design is the frozen reference ID; data-j-page is a legacy ID. */
window.HopeFolioStudio=(({escape:e})=>{
 const act=(id,label,kind='')=>'<button type="button" data-j-act="'+id+'" class="'+kind+'">'+label+'</button>';
 const ink=(id,label,value,placeholder)=>'<div class="ws-writing"><textarea class="ws-ink" id="'+id+'" aria-label="'+label+
   '" maxlength="500" rows="4" placeholder="'+placeholder+'" autocomplete="off" spellcheck="false">'+e(value)+'</textarea><span class="ws-wet" aria-hidden="true"></span></div>';
 const header=(right='')=>window.HopeControls.bar('ws-brand',act('back','返回','ui-back'),right);
 const status=text=>text?'<p class="ws-status" role="status">'+e(text)+'</p>':'';
 const cutoff=iso=>iso&&Number.isFinite(Date.parse(iso))?'<p class="ws-deadline">请在 <time datetime="'+e(iso)+'">'+e(new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'long',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(iso)))+'</time> 前锁上礼盒。</p>':'';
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
   if(h.earlier&&id==='11'){
     const edit=window.HopeControls.button('更正上一答',()=>h.earlier(root),'ws-correct');
     edit.dataset.jAct='earlier';
     root.querySelector('.ui-side').append(edit);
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
     act('retry',p.retryOriginal?'重试上次发送的内容':'重试','ws-primary')+act('reload','重新核对草稿','ws-primary')+
     act('hand',h.retry?'自己写':'继续写',h.retry||h.reload?'ws-link':'ws-primary')+
     (h.retry||h.hand||h.reload?act('mine','也可以从<span>我的存折</span>求助。','ws-help'):act('mine','我的存折 · 求助','ws-primary')));
 }
 function start(section,p,h,paused){
   const consent=!p.consented&&h.ask?'<div class="ws-consent" id="ws-consent" hidden>'+
     '<p id="folio-consent">AI 将梳理你的愿望和问答。</p></div>':'';
   const action=p.busy?'<button type="button" class="ws-primary" disabled>正在梳理…</button>':
     '<div class="ws-start-row">'+
     act('ask','帮我理一理','ws-primary')+'</div>'+(!h.ask?act('mine','我的存折 · 求助','ws-link'):'');
   const body=header(act('entry','保存入口'))+
     '<div class="ws-start"><div class="ws-intro"><h3>'+(p.when==='明年'?'到了明年':'到了开封那天')+'，<br>你希望哪件事不一样？</h3><p class="ws-prompt">不用想得很清楚，先说说看。</p>'+consent+'</div>'+
     (paused?'<div class="ws-writing"><p class="folio-kept ws-ink" tabindex="0">'+e(p.input||p.wish)+'</p></div>':
       ink('j-idea','我的想法',p.input,'先写一句，几个词也好…'))+
     '<footer class="actions">'+(paused?recovery(p,h):(p.busy?'':status(p.status))+action)+invite(p)+cutoff(p.deadline)+'</footer></div>';
   const root=render(section,p,h,paused?'38':'08',paused?'30':'03',body);
   const panel=root?.querySelector('#ws-consent');
   if(panel){
     const ask=root.querySelector('[data-j-act=ask]'),back=root.querySelector('.ui-back'),idea=root.querySelector('#j-idea');
     const toggle=visible=>{
       panel.hidden=!visible;
       root.querySelector('.ws-prompt').hidden=visible;
       ask.setAttribute('aria-expanded',String(visible));
       ask.textContent=visible?'确认许愿':'帮我理一理';
       if(visible){
         ask.setAttribute('aria-describedby','folio-consent');
         ask.focus({preventScroll:true});
       }else{
         ask.removeAttribute('aria-describedby');
         idea.focus({preventScroll:true});
       }
     };
     ask.setAttribute('aria-controls',panel.id);
     ask.setAttribute('aria-expanded','false');
     ask.onclick=()=>{
       if(!idea.value.trim()){idea.focus();return;}
       if(panel.hidden)return toggle(true);
       return h.ask(root);
     };
     const leave=back.onclick;
     back.onclick=evt=>panel.hidden?leave(evt):toggle(false);
     panel.parentElement.addEventListener('keydown',evt=>{if(!panel.hidden&&evt.key==='Escape')toggle(false);});
   }
   return root;
 }
 function questionTitle(text){
   const parts=String(text).match(/^(.{3,10}?[，。])(.{3,12})$/u);
   return parts?'<span>'+e(parts[1])+'</span><span>'+e(parts[2])+'</span>':e(text);
 }
 function questioning(section,p,h){
   const choices=p.options||[],free=!choices.length||(p.selectedAnswer==null&&!!p.input.trim());
   const title=p.question,prev=p.previous;
   const option=(label,i)=>'<label class="ws-option"><input type="radio" name="j-answer" value="'+i+'"'+(p.selectedAnswer===String(i)?' checked':'')+'><span>'+e(label)+'</span></label>';
   const pencil='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m3 20 1.2-4.7L17.6 2a1.5 1.5 0 0 1 2.2 0l2 2a1.6 1.6 0 0 1 0 2.1L8 19.5 3 21Zm12-15 4.1 4.1M2.5 21.4l17-.4"/></svg>';
   const body='<canvas class="ws-silk" aria-hidden="true"></canvas>'+header()+
     '<div class="ws-said"><span aria-hidden="true">「</span><blockquote class="folio-echo ws-ink">'+e(prev)+'</blockquote><span aria-hidden="true">」</span></div>'+
     '<div class="ws-conversation"><h3 tabindex="-1" class="ws-question'+(Array.from(title).length>20?' ws-long':'')+'" aria-label="'+e(title)+'">'+questionTitle(title)+'</h3>'+
     (p.revisingPrevious?'<p class="folio-correction" role="status">正在更正上一答。'+act('other','改为回答本题','ws-link')+'</p>':'')+
     '<div class="ws-responses"><div class="ws-options" role="radiogroup" aria-label="选择你的回答"'+(free?' hidden':'')+'>'+choices.map(option).join('')+'</div>'+
     (choices.length?act('other',pencil+'<span>自己回答</span>','ws-free'):'')+
     '<div class="j-other-answer"'+(free?'':' hidden')+'>'+ink('j-followup','我的回答',p.input,'用自己的话说就好…')+'</div></div>'+
     '<footer class="actions">'+status(p.status)+act('ask','继续','ws-primary')+
     (choices.length?act('hand','自己写愿望','ws-link'):'')+'</footer></div>';
   const root=render(section,p,h,'11','04',body);
   if(!root)return root;
   const input=root.querySelector('textarea'),send=root.querySelector('[data-j-act=ask]'),options=root.querySelector('.ws-options');
   const refresh=()=>{send.hidden=!h.ask||!(options.hidden?input.value.trim():root.querySelector('input:checked'));};
   const toggle=active=>{
     options.hidden=active;
     root.querySelector('.j-other-answer').hidden=!active;
     const write=root.querySelector('.ws-free');
     if(write)write.hidden=active;
     const writeWish=root.querySelector('[data-j-act=hand]');
     if(writeWish)writeWish.hidden=active||!h.hand;
     refresh();
   };
   toggle(free);
   input.addEventListener('input',refresh);
   root.querySelectorAll('[data-j-act=other]').forEach(b=>{
     b.onclick=()=>{h.other(root);p.revisingPrevious=false;toggle(true);};
   });
   const back=root.querySelector('.ui-back'),leave=back.onclick;
   back.onclick=evt=>{
     if(!choices.length||!options.hidden)return leave(evt);
     if(p.revisingPrevious){h.leaveCorrection(root);root.querySelector('.folio-correction').hidden=true;p.revisingPrevious=false;input.value='';}
     toggle(false);options.querySelector('input')?.focus({preventScroll:true});
   };
   root.querySelectorAll('[name=j-answer]').forEach(r=>r.addEventListener('change',()=>{
     toggle(false);window.HopeStudioArt?.select(r.parentElement,send);
   }));
   return root;
 }

 function ready(section,p,h){
   const when=p.date?'<time datetime="'+e(p.date)+'">'+e(p.date.replace(/^(\d{4})-0?(\d{1,2})-0?(\d{1,2})$/,'$1年$2月$3日'))+'</time>':'开封日';
   const title=p.when==='明年'?'给明年的自己':'给未来的自己';
   const html=header()+'<div class="ws-ready ws-editing">'+
     '<h3>'+title+'</h3>'+ink('j-wish','愿望正文',p.wish,'写下你的愿望…')+
     '<div class="ws-box" aria-hidden="true"></div>'+
     '<span id="j-unsaved" role="status" aria-live="polite"></span>'+
     '<footer class="actions">'+status(p.status)+
     '<p>'+(window.HopeFolio.nextAnniversary(p.date)?'明年今天，':'')+when+' 开封</p>'+
     act('seal','完成','ws-primary')+'</footer></div>';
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
 return {opening:(s,p,h)=>start(s,p,h,false),questioning,ready,paused:(s,p,h)=>start(s,p,h,true)};
})({escape:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))});
