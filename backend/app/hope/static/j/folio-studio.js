'use strict';
/* Modern seats only. All authority, persisted answers and mutations are owned by
 * the host. data-design is the frozen reference ID; data-j-page is a legacy ID. */
window.HopeFolioStudio=(({escape:e})=>{
 const act=(id,label,kind='')=>'<button type="button" data-j-act="'+id+'" class="'+kind+'">'+label+'</button>';
 const bar=(orders=false)=>'<header class="folio-bar"><span><i class="folio-mark" aria-hidden="true"></i>时光存折</span>'+
  (orders?act('orders','查看订单'):'')+'</header>';
 const textarea=(id,label,value,placeholder,rows)=>'<textarea id="'+id+'" aria-label="'+label+'" maxlength="500" rows="'+rows+'" placeholder="'+placeholder+'">'+e(value)+'</textarea>';
 const stat=p=>p.status?'<p class="folio-status" role="status">'+e(p.status)+'</p>':'';
 // Break short two-clause questions at their own punctuation rather than
 // splitting a meaningful phrase at an arbitrary character. Longer user/model
 // content still wraps naturally; the underlying text and choices are unchanged.
 const questionTitle=v=>{
  const text=String(v??''),m=text.match(/^([^，]{4,13}，)([^，]{4,14})$/u);
  return m?e(m[1])+'<br>'+e(m[2]):e(text);
 };
 const tools=(...parts)=>'<div class="folio-tools">'+parts.join('')+'</div>';
 const cutoff=iso=>iso&&Number.isFinite(Date.parse(iso))?'<p class="folio-cutoff">请在 <time datetime="'+e(iso)+'">'+e(new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'long',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(iso)))+'</time> 前锁上礼盒。</p>':'';
 const invite=p=>p.gifts>0?'<button type="button" data-j-act="invite" class="folio-gift-link"><i aria-hidden="true"></i><span><strong>先把礼物送出去</strong><small>还有 '+e(p.gifts)+' 份可以送给亲友</small></span></button>':'';
 const phraseList=p=>p.phrases?.length?'<details class="folio-originals"><summary>找回自己说过的话</summary>'+p.phrases.map((v,i)=>'<button type="button" data-j-act="phrase" data-phrase="'+i+'">'+e(v)+'</button>').join('')+'</details>':'';
 const f=(id,j,body,section,p,h)=>{const screen=section('studio',j,'folio-studio',body,h);if(screen){
   screen.dataset.design=id;if(p.busy){screen.querySelector('.actions')?.setAttribute('aria-busy','true');
   screen.querySelectorAll('[data-j-act],input[type=radio]').forEach(b=>b.disabled=true);}
   }return screen;};
 function opening(section,p,h){
  return f('08','03',bar(true)+'<div class="folio-writing"><h3>'+(p.when==='明年'?'到了明年':'到了开封那天')+'，<br>你希望哪件事不一样？</h3><p>不用想得很清楚，先说说看。</p>'+
   textarea('j-idea','我的想法',p.input,'一句话，几个词，都可以',5)+'</div><footer class="actions">'+
   (!p.consented?'<label class="folio-ai-consent"><input type="checkbox" required id="folio-consent">同意由 Kimi 处理本人的愿望和问答。请别写姓名、住址或联系方式；祝愿与回赠不会发送。</label>':'')+
   stat(p)+act('ask','帮我理一理','folio-primary')+invite(p)+cutoff(p.deadline)+'</footer>',section,p,h);
 }
 function questioning(section,p,h,feedback=false){
  const options=feedback?[]:p.options||[],free=feedback||!options.length||(p.selectedAnswer==null&&!!p.input.trim());
  const title=feedback?'哪里还没说准？':p.question;
  const prev=feedback?p.wish:p.previous;
  const content=bar()+tools(act(feedback?'back':'earlier',feedback?'返回正文':'返回修改上一答'))+
   '<div class="folio-question">'+(prev?'<p class="folio-echo">「'+e(prev)+'」</p>':'')+'<h3 aria-label="'+e(title)+'">'+questionTitle(title)+'</h3>'+
   (p.revisingPrevious&&!feedback?'<p class="folio-correction" role="status">正在更正上一答。'+act('other','改为回答本题','folio-underline')+'</p>':'')+
   '<fieldset class="folio-answers"><legend class="sr">选择或写下自己的回答</legend>'+
   options.map((val,i)=>'<label><input type="radio" name="j-answer" value="'+i+'"'+(p.selectedAnswer===String(i)?' checked':'')+'><span>'+e(val)+'</span></label>').join('')+
   (options.length?act('other','自己回答这道题','folio-underline'):'')+'<div class="j-other-answer"'+(free?'':' hidden')+'><label class="folio-field">'+(feedback?'我的补充':'我的回答')+
   textarea(feedback?'j-feedback':'j-followup','我的回答',p.input,'用自己的话说就好',3)+'</label></div></fieldset></div>'+
   '<footer class="actions">'+stat(p)+act('ask',feedback?'继续梳理':'继续','folio-primary')+
   tools(act('hand','我想清楚了，自己写愿望','folio-direct-write'))+'<details class="folio-more-tools"><summary>其他操作</summary>'+tools(act('finish','先帮我试写一句'),act('restart','换件事，重新想'))+'</details></footer>';
  const screen=f('11','04',content,section,p,h),send=screen?.querySelector('[data-j-act=ask]');
  if(screen){screen.dataset.answerMode=options.length?'options':'free';const extra=screen.querySelector('.folio-more-tools');if(extra&&!extra.querySelector('button:not([hidden])'))extra.hidden=true;}
  if(screen&&send&&!p.busy){
   const input=screen.querySelector('textarea');
   const refresh=()=>{send.hidden=!h.ask||(!screen.querySelector('input:checked')&&!input.value.trim());};
   refresh();input.addEventListener('input',refresh);
   screen.querySelectorAll('[name=j-answer]').forEach(r=>r.addEventListener('change',()=>{if(p.revisingPrevious){h.leaveCorrection?.(screen);const note=screen.querySelector('.folio-correction');if(note)note.hidden=true;p.revisingPrevious=false;input.value='';}screen.querySelector('.j-other-answer').hidden=true;refresh();}));
  }return screen;
 }
 function ready(section,p,h){
  const html=bar()+tools(act('earlier','返回修改上一答'))+
   '<div class="folio-writing"><h3>'+(p.when==='明年'?'给明年的自己':'给未来的自己')+'</h3>'+
   textarea('j-wish','愿望正文',p.wish,'写下你的愿望…',5)+'</div>'+
   '<p id="j-unsaved" class="folio-unsaved"'+(p.unsaved?'':' hidden')+'>尚未保存</p>'+
   '<div class="folio-box-open" aria-hidden="true"></div>'+
   '<footer class="actions">'+stat(p)+
   '<p class="folio-lock-rule">锁上后不能修改，'+(window.HopeFolio.nextAnniversary(p.date)?'明年今天':e(p.date||'开封日'))+'才能拆开。</p>'+
   act('seal',p.needsReply?'写下回赠':'锁上礼盒','folio-primary')+
   tools(act('save','保存草稿'),act('feedback','还没说准'),act('tone','换个语气'))+phraseList(p)+'</footer>';
  const root=f('13','05',html,section,p,h);
  if(root){const edit=root.querySelector('#j-wish'),seal=root.querySelector('[data-j-act=seal]');const sync=()=>seal.disabled=p.busy||!edit.value.trim();sync();edit.addEventListener('input',sync);}return root;
 }
 function paused(section,p,h){
  return f('38','30',bar(true)+'<div class="folio-writing"><h3>'+(p.when==='明年'?'到了明年':'到了开封那天')+'，<br>你希望哪件事不一样？</h3><p>不用想得很清楚，先说说看。</p>'+
   '<p class="folio-kept">'+e(p.input||p.wish)+'</p></div><footer class="actions">'+
   '<p class="folio-status" role="status">'+(h.retry?'暂时没连上，你刚才写的还在。':e(p.status||'暂时无法继续。'))+'</p>'+
   act('retry','重试','folio-primary')+tools(act('mine','也可以从历史记录求助'))+invite(p)+cutoff(p.deadline)+'<details class="folio-more-tools"><summary>其他恢复操作</summary>'+tools(act('reload','重新核对草稿'),act('hand','回到愿望草稿'))+'</details></footer>',section,p,h);
 }
 return {opening,questioning,feedback:(s,p,h)=>questioning(s,p,h,true),ready,paused};
})({escape:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))});
