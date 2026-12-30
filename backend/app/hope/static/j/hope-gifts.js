'use strict';
// The existing mobile form owns navigation, submission, cancellation and the live inputs.
window.HopeGiftArt=(()=>{
 const F=window.HopeGiftFolio, e=window.HopeFolio.e;
 const by=id=>document.getElementById(id);
 const reduce=()=>matchMedia('(prefers-reduced-motion: reduce)').matches;
 const pic=(name,css,alt='')=>'<img class="'+css+'" src="'+e(F.src(name))+'" alt="'+alt+'">';
 const action=(label,css='')=>'<button type="button" class="'+css+'">'+label+'</button>';
 const nib='<svg aria-hidden="true" viewBox="0 0 24 24"><path fill="currentColor" fill-rule="evenodd" d="M18.2 1.8a2.84 2.84 0 014 4l-3.7 4-4.3-4.2zM13 6.8l4.2 4.2-2 6.1L3 21.8l5.7-5.7a2.22 2.22 0 10-1-1l-5.5 5.5 4.5-11.8z"/></svg>';
 const sep='<div class="hg-sep" aria-hidden="true"></div>';
 const mast=(right='')=>window.HopeControls.bar('hg-mast','',right);
 const slot=name=>'<span data-put="'+name+'"></span>';
 const title=slot('sheet-title'), note=slot('sheet-note'), submit=slot('sheet-submit'), cancel=slot('sheet-cancel'), inputs=slot('sheet-fields');
 const lead=mast()+cancel;
 const edge='<div class="hg-banner"></div>';
 const pen=pic('velvet/pen','hg-pen');
 const sprig=pic('sprig','hg-sprig');
 const count='<small class="hg-count"></small>';
 const label=(name,css,i)=>'<label class="hg-plate '+css+'"><span>'+name+'</span>'+slot(i)+nib+'</label>';
 const motion=(node,frames,ms,delay=0,easing='cubic-bezier(.21,.72,.21,1)')=>{
   if(!node?.animate||reduce())return Promise.resolve();
   const animation=node.animate(frames,{duration:ms,delay,easing,fill:'backwards'});
   return animation.finished.catch(error=>{if(error.name!=='AbortError')throw error;});
 };
 const reveal=(el,offset=15,delay=0,ms=420)=>motion(el,[{transform:'translateY('+offset+'px)',opacity:0},{transform:'none',opacity:1}],ms,delay);
 function fillSlots(root,nodes){
   for(const place of root.querySelectorAll('[data-put]')){
     const name=place.dataset.put;
     place.replaceWith(nodes[name]||by(name));
   }
 }
 function heading(text){
   const node=by('sheet-title'), pos=text.indexOf('，')+1;
   node.replaceChildren(text.slice(0,pos),document.createElement('br'),text.slice(pos));
 }
 function stage(id){
   const el=document.createElement('div');
   el.className='hg-view hg-'+id;
   return el;
 }
 function compose(id,opt){
   switch(id){
     case '18':return lead+pic('quill','hg-quill')+title+inputs+note+submit+'<canvas class="hg-curl" aria-hidden="true"></canvas>';
     case '19':return lead+edge+title+note+inputs+submit;
     case '20':return lead+review(opt)+note+submit;
     case '24':return mast()+cancel+pic('arrival-silk','hg-trail')+title+inputs+note+submit+pen;
     case '25':return mast(action('查看回赠<span aria-hidden="true">↓</span>','hg-jump'))+'<div class="hg-wine">'+pic('folio/small-box','hg-open')+pic('arrival-silk','hg-satin')+
       action('返回','hg-back')+title+'</div><div class="hg-pair" tabindex="0">'+
       '<section><div><h3>只给自己</h3>'+cancel+'</div><p>'+e(opt.wish)+'</p></section>'+sep+
       '<section><div><h3>写给'+e(opt.inviter)+'</h3>'+action('修改祝福','hg-edit')+'</div><p>'+e(opt.reply.body)+'</p>'+
       '<div class="hg-signed">'+e(opt.reply.signature)+'</div></section></div>'+
       '<footer><b>'+e(opt.opening)+' 拆礼物</b>'+note+submit+'</footer>';
   }
 }
 function review({draft,opening}){
   const when=window.HopeFolio.nextYear(opening)?'明年':'开封日';
   return '<div class="hg-heading">'+edge+title+'<p>'+pic('mini-lock','hg-lock')+when+'，TA 才能读到</p></div>'+
     '<div class="hg-envelope"><div class="hg-inside"></div>'+
     '<div class="hg-letter"><p tabindex="0">'+e(draft.body)+'</p><div class="hg-autograph">—— '+e(draft.sender)+'</div></div>'+
     '<div class="hg-pocket"></div><div class="hg-lid"></div><div class="hg-seal" aria-hidden="true"></div></div>';
 }
 function fieldsMarkup(id,opt){
   if(id==='18')return sprig+slot(0);
   if(id==='19')return '<div class="hg-parcel">'+pic('giving/silk','hg-silk')+label('送给谁','hg-who',0)+label('我的落款','hg-from',1)+'</div><p class="hg-error" role="alert" hidden></p>';
   if(id==='24')return sprig+'<div class="hg-salute">送给 <span>'+e(opt.inviter)+'</span></div>'+slot(0)+
      '<div class="hg-signature">'+count+'<label>'+slot(1)+nib+'</label></div>';
   return '';
 }
 function setupFields(id,box,controls,fields,opt){
   if(!controls.length)return;
   box.innerHTML=fieldsMarkup(id,opt);
   fillSlots(box,controls);
   controls.forEach((el,i)=>{
     const isLetter=el.tagName==='TEXTAREA'&&id!=='19';
     const {max=80}=fields[i];
     el.setAttribute('aria-label',max===null?fields[i].label:fields[i].label+'，最多'+max+'字');
     el.placeholder=isLetter?(id==='18'?'愿你…':'留一句祝福吧…'):
       id==='19'&&!i?'点这里填称呼':'点此署名';
     const update=()=>{
       if(id==='19'&&i===1)el.value=el.value.replace(/[\r\n]+/g,'');
       const n=Array.from(el.value).length;
       window.HopeText.validate(el);
       if(isLetter){
         if(max!==null)box.querySelector('.hg-count').textContent=n?n+' / '+max:'最多 '+max+' 字';
       }else {
         const width=id==='19'?(i?139:212):232;
         const size=Math.min(id==='19'?(i?32:36):37,width/Math.max(1,n));
         el.style.setProperty('--ink-size',size);
         if(id==='19'&&i===1){
           el.rows=n>6?2:1;
           el.closest('label').classList.toggle('hg-long',n>6);
         }
         if(id==='24'){
           el.style.setProperty('--ink-width',n?Math.min(244,Math.max(56,n*38+12)):137);
           el.closest('.hg-signature').classList.toggle('hg-many',n>=6);
         }
       }
       if(id==='18')opt.draft.body=el.value;
       if(id==='19')opt.draft[['recipient','sender'][i]]=el.value;
       if(id==='24')opt.draft[i===0?'body':'signature']=el.value;
     };
     update();
     el.oninput=ev=>{if(!ev.isComposing)update();};
     el.oncompositionend=update;
     if(isLetter)return;
     el.enterKeyHint=id==='19'&&i===0?'next':'done';
     el.onkeydown=ev=>{
       if(ev.key!=='Enter'||ev.isComposing)return;
       ev.preventDefault();
       if(id==='19'&&!i)controls[1].focus();else el.blur();
     };
     el.onblur=()=>{
       if(el.value.trim())motion(el,[{textShadow:id==='19'&&!i?'0 0 7px #fff3b9,0 0 14px #ffc86b':'0 0 6px #f7a13f99',filter:'brightness(1.32)'},{textShadow:getComputedStyle(el).textShadow,filter:'none'}],490);
     };
   });
 }
 function guideNames(controls,box){
   const hint=box.querySelector('.hg-error');
   function clear(){
     controls.forEach(el=>{
       el.closest('label').classList.remove('hg-focus');
       el.removeAttribute('aria-invalid');el.removeAttribute('aria-describedby');
     });
     hint.hidden=true;hint.textContent='';
   }
   for(const [i,el] of controls.entries()){
     el.addEventListener('input',clear);
     el.addEventListener('invalid',event=>{
       event.preventDefault();
       if(controls.find(x=>!x.validity.valid)!==el)return;
       clear();
       hint.textContent=window.HopeText.size(el.value)>12?'请缩短到 12 字以内':i?'请写下你的落款':'请填收礼人的称呼';
       hint.id='hg-name-error';hint.hidden=false;
       el.setAttribute('aria-describedby',hint.id);el.setAttribute('aria-invalid','true');
       const label=el.closest('label');
       label.getAnimations().forEach(anim=>anim.cancel());
       label.classList.add('hg-focus');
       el.focus({preventScroll:true});
       const frame=()=>{if(label.isConnected&&label.classList.contains('hg-focus'))
         label.scrollIntoView({block:'center',inline:'nearest',behavior:reduce()?'instant':'smooth'});};
       frame();setTimeout(frame,320);
     });
   }
 }
 function signName(root,input,delay){
   if(reduce()||!input.value)return;
   const pen=root.querySelector('.hg-pen'),box=input.getBoundingClientRect(),stage=root.getBoundingClientRect();
   const count=Array.from(input.value).length,span=Math.min(box.width,parseFloat(getComputedStyle(input).fontSize)*count);
   const start=box.left+box.width/2-stage.left-span/2, y=box.top+box.height*.5-stage.top-pen.offsetHeight/2;
   const rest=getComputedStyle(pen).transform,signature=root.classList.contains('hg-24');
   const at=(x,y,a)=>'translate('+x+'px,'+y+'px) rotate('+a+'deg)';
   const travel=[{transform:signature?rest:at(stage.width+24,y-88,-47),opacity:1,offset:0}];
   const duration=460+Math.min(240,count*34),stops=8*count;
   for(let i=0;i<=stops;i++){
     const p=i/stops;
     travel.push({transform:at(start+p*span,y+Math.sin(i*1.77)*6.8-p*3,-39+Math.cos(i*.67)*3),opacity:1,offset:.25+p*.5});
   }
   travel.push({transform:signature?rest:at(stage.width+30,y-100,-43),opacity:signature?1:0,offset:1});
   const cut=(1-span/box.width)*50,clip=right=>'inset(0 '+right+'% 0 0)';
   motion(pen,travel,duration*2,delay,'linear');
   motion(input,[{clipPath:clip(100-cut),opacity:0},{clipPath:clip(cut),opacity:1}],duration,delay+duration*.5,'linear');
   reveal(input.nextElementSibling,4,delay+1.48*duration,210);
   input.addEventListener('focus',()=>{for(const node of [input,pen,input.nextElementSibling])for(const animation of node.getAnimations())animation.cancel();},{once:true});
 }
 function tie(root,controls){
   if(reduce())return;
   const frames=F.frames(),hero=root.querySelector('.hg-silk'),end=hero.src;
   if(frames.every(Boolean)){
     const start=performance.now();
     const frame=now=>{
       if(!root.isConnected)return;
       const i=Math.max(0,Math.floor((now-start)/740*frames.length));
       if(reduce()||i>=frames.length){hero.src=end;return;}
       if(hero.src!==frames[i].src)hero.src=frames[i].src;
       requestAnimationFrame(frame);
     };
     frame(start);
   }
   reveal(root.querySelector('.hg-parcel'),45,0,365);
   for(const [i,el] of controls.slice(0,2).entries()){
     const wait=i?590:340;
     reveal(el.previousElementSibling,5,wait-50,210);
     motion(el,[{clipPath:'inset(0 100% 0 0)'},{clipPath:'inset(0)'}],480,wait,'ease-in-out');
     motion(el.nextElementSibling,[{translate:'-105px -8px',rotate:'-14deg',opacity:0},{offset:.4,translate:'-55px 0',rotate:'12deg',opacity:1},{translate:'0 0',rotate:'0deg'}],480,wait);
     el.addEventListener('focus',()=>{for(const animation of el.getAnimations())animation.cancel();},{once:true});
   }
 }
 // Run only after the server has confirmed this exact invitation.
 async function closeEnvelope(root){
   const sheet=root.querySelector('.hg-letter');
   sheet.inert=true;
   root.classList.add('hg-closing');
   await Promise.all([
     motion(sheet,[
       {transform:'none',opacity:1},{offset:.24,transform:'translateY(-2%)',opacity:1},
       {offset:.9,transform:'translateY(69%) scale(.96)',opacity:1},{transform:'translateY(82%)',opacity:0}
     ],500,0,'ease-in-out').then(()=>sheet.replaceChildren()),
     motion(root.querySelector('.hg-lid'),[
       {opacity:0,transform:'rotateX(169deg)'},{offset:.18,opacity:1,transform:'rotateX(146deg)'},
       {opacity:1,transform:'none'}
     ],400,500,'ease-in-out'),
     motion(root.querySelector('.hg-seal'),[
       {opacity:1,transform:'none'},{offset:.14,opacity:0,transform:'translateY(-15%) scale(1.12)'},
       {offset:.60,opacity:0,transform:'translateY(-34%) scale(1.55)'},
       {offset:.76,opacity:1,transform:'scale(.92)'},{offset:.83,opacity:1,transform:'none'},
       {opacity:1,transform:'none'}
     ],1500,0,'ease-out')
   ]);
 }
 function decorateForm(id,root,controls,opt){
   const find=selector=>root.querySelector(selector);
   if(id==='18'||id==='24'){
     heading(by('sheet-title').textContent);
     reveal(find('#sheet-fields'),43,0,550);
     if(id==='18'){F.prepareRibbon();reveal(find('#sheet-title'),-14,0,380);}
     else {
       find('.hg-salute span').style.setProperty('--ink-size',Math.min(28,244/Math.max(1,Array.from(opt.inviter).length)));
       signName(root,controls[1],270);reveal(find('.hg-salute'),6,220,375);
     }
   }
   if(id==='19'&&!opt.draft.sender)tie(root,controls);
   if(id==='20'){
     root.classList.toggle('hg-long',Array.from(opt.draft.recipient).length>6);
     root.classList.toggle('hg-lengthy',Array.from(opt.draft.body).length>35||opt.draft.body.split('\n').length>3);
     if(Array.from(opt.draft.sender).length>8)find('.hg-autograph').classList.add('hg-long');
     const message=find('.hg-letter p');
     const scrollHint=()=>root.classList.toggle('hg-has-more',
       message.scrollHeight>message.clientHeight+message.scrollTop+1);
     message.addEventListener('scroll',scrollHint,{passive:true});
     window.addEventListener('resize',scrollHint);
     document.fonts?.ready.then(()=>{if(root.isConnected)scrollHint();});
     scrollHint();
     reveal(find('.hg-envelope'),26,40,430);
     return ()=>window.removeEventListener('resize',scrollHint);
   }
   if(id==='25'){
     const edit=()=>{if(!by('sheet-cancel').disabled){opt.editReply();by('sheet-cancel').click();}};
     find('.hg-edit').onclick=edit;
     find('.hg-back').onclick=edit;
     const pair=find('.hg-pair'),jump=find('.hg-jump'),heading=find('.hg-pair section:last-child h3');
     heading.tabIndex=-1;
     const sync=()=>{
       jump.hidden=heading.getBoundingClientRect().top<pair.getBoundingClientRect().bottom;
     };
     jump.onclick=()=>{
       pair.scrollTop+=heading.getBoundingClientRect().top-pair.getBoundingClientRect().top-6;
       heading.focus({preventScroll:true});
       sync();
     };
     if(pair.scrollHeight>pair.clientHeight+1)pair.classList.add('hg-lengthy');
     sync();
     pair.addEventListener('scroll',sync,{passive:true});
     window.addEventListener('resize',sync);
     document.fonts?.ready.then(()=>{if(root.isConnected)sync();});
     reveal(pair);
     return ()=>window.removeEventListener('resize',sync);
   }
 }
 async function form(id,text,fields,button,description,opt){
   const dlg=by('input-sheet'),form=by('sheet-form'),row=by('sheet-cancel').parentNode;
   if(id==='17'){
     const detail='还有 '+opt.count+' 份礼物可以送。\n';
     const pending=window.HopeMobile.form(text,fields,button,detail+description,opt.commit);
     dlg.dataset.design=id;
     by('sheet-cancel').textContent=opt.back;
     try{return await pending}finally{delete dlg.dataset.design;by('sheet-cancel').textContent='取消';}
   }
   const root=stage(id);
   let saver;
   const commit=async()=>{
     if(saver){
       controls.forEach(el=>el.readOnly=true);
       try{
         if(!await saver.flush())throw Error('草稿暂未保存，请重试或重新打开核对。');
       }finally{controls.forEach(el=>el.readOnly=false);}
       if(id!=='18')return;
     }
     if(id==='18'){
       const sheet=by('sheet-fields'),input=sheet.querySelector('textarea'),canvas=root.querySelector('canvas');
       if(reduce()||!sheet.offsetWidth||!canvas.offsetHeight)return;
       by('sheet-note').textContent=description;
       input.readOnly=true;input.blur();
       try{await rollLetter(sheet,input,canvas);}
       finally{sheet.style.visibility='';input.readOnly=false;canvas.width=1;}
     }else{
       if(id==='20')by('sheet-note').textContent='';
       await opt.commit();
       if(!root.isConnected||!dlg.hasAttribute('open'))return;
       by('sheet-note').textContent=description;
       if(id==='20')await Promise.all([closeEnvelope(root),opt.prepareCard()]);
     }
   };
   const task=window.HopeMobile.form(text,fields,button,description,id==='18'||opt.commit||opt.saveDraft?commit:null,{onBack:opt.onBack,beforeBack:()=>saver?saver.flush():true});
   dlg.dataset.design=id;dlg.classList.add('hg-dialog');
   const controls=[...by('sheet-fields').querySelectorAll('input,textarea')];
   by('sheet-cancel').textContent=opt.back;
   root.innerHTML=compose(id,opt);
   form.append(root);
   fillSlots(root,{});
   setupFields(id,by('sheet-fields'),controls,fields,opt);
   if(id==='19')guideNames(controls,by('sheet-fields'));
   if(opt.saveDraft){
     const hint=document.createElement('span');hint.className='hg-sync';hint.setAttribute('role','status');
     const report=msg=>{
       hint.hidden=id==='18'&&['自动保存','保存中…','已保存'].includes(msg);
       hint.textContent=hint.hidden?'':msg;
     };
     report('自动保存');root.querySelector('.hg-mast .ui-side').replaceChildren(hint);
     saver=window.HopeAutosave.create(()=>root.isConnected&&dlg.hasAttribute('open'),opt.saveDraft,report);
     saver.bind(controls,()=>Object.fromEntries((id==='24'?['body','signature']:['body','recipient','sender'])
       .map(k=>[k,window.HopeText.trim(opt.draft[k])])));
   }
   const restore=window.HopeControls.sheetBack(root,id==='25'?root.querySelector('.hg-back'):by('sheet-cancel'),id==='25'?'返回修改回赠':opt.back);
   if(id==='25')dlg.oncancel=event=>{event.preventDefault();root.querySelector('.hg-back').click();};
   dlg.scrollTop=0;
   let cleanup;
   try{
     cleanup=decorateForm(id,root,controls,opt);
     return await task;
   }finally{
     saver?.stop();restore();cleanup?.();
     form.append(by('sheet-title'),by('sheet-note'),by('sheet-fields'),row);
     row.append(by('sheet-cancel'),by('sheet-submit'));
     by('sheet-cancel').textContent='取消';
     root.remove();delete dlg.dataset.design;dlg.classList.remove('hg-dialog');
   }
 }
 function records(book,data,home){
   book.classList.add('hg-view','hg-full');book.dataset.design='26';
   const head=by('sent-heading'),left=data.available_count;
   head.innerHTML=mast()+ '<div class="hg-dispatch">'+pic('envelopes','hg-bundle')+
     (left?'<h2>还有<b>'+e(left)+'</b>份<br>礼物可以送</h2><p>想起谁，就送给谁。</p>':'<h2>邀请记录</h2>')+'</div>'+
     (left?action('写祝福，送礼物','ff-main'):'')+
     '<p class="hg-due">'+(data.write_window_ended?'领取已截止':data.claim_write_days?
       ((left||data.seats.some(s=>s.active_invite_token))&&Date.parse(data.write_deadline_at)-Date.parse(data.server_now)<=259200000?'请提醒朋友及时领取。':'')+
       e(F.due(data.write_deadline_at))+' 前领取，领取后 7 天内写完。':
       '朋友需在 '+e(F.due(data.write_deadline_at))+' 前领取并锁上礼盒。')+'</p>'+
     sep+'<h3>邀请记录</h3>';
   window.HopeControls.back(head.querySelector('header'),home,'返回历史记录');
   const rows=by('sent-seats-list');
   if(left)head.querySelector('.ff-main').onclick=()=>rows.querySelector('[data-available=true] .ff-record-action')?.click();
   if(!left||!data.seats.some(s=>s.invite_id))head.querySelector('h3').hidden=true;
   head.classList.toggle('hg-all-sent',!left);
   reveal(head.querySelector('h2'),10);
   for(const [i,row] of [...rows.querySelectorAll('[data-available=false]')].entries())reveal(row,12,80+Math.min(i,5)*60);
 }
 function arrival({target,info,claim,home,checkout}){
   const expired=info.status==='EXPIRED',canClaim=info.status==='CLAIMABLE',id=expired?'41':'22';
   const page=stage(id);
   page.dataset.design=id;page.dataset.jPage=expired?'31':'13';
   page.classList.add('j-friends');
   if(expired){
     page.innerHTML=mast()+'<section><h2>这份邀请已过期</h2>'+
       '<svg aria-hidden="true" viewBox="0 0 178 13"><path fill="#c48b48" d="M0 10C54-3 85 1 118 5C143 8 161 8 177 .5C158 11 141 10 118 7C85 3 54 .4 0 10Z"/></svg>'+
       '<p>无法再使用。</p>'+(info.product_version===2?'<p>没有留下彼此的祝福。</p>':'')+'</section>'+pic('expired','hg-expired');
   }else{
     page.innerHTML=mast()+'<div class="hg-given">'+pic('arrival-silk','hg-trail')+
       '<h2>有一句祝福，<br>'+(window.HopeFolio.nextYear(info.unlock_date)?'明年':'开封日')+'才能读到。</h2><div class="hg-names"><p>送给<span>'+e(info.recipient_label)+'</span></p>'+
       '<p>来自<span>'+e(info.sender_display_name)+'</span></p></div>'+pic('arrival','hg-arrival','系着酒红绒带的密封礼盒')+'</div>'+
       '<h3>这份礼物，已经为你付好了。</h3>'+sep+
       F.dates(info.write_deadline_at,info.unlock_date,info.claim_write_days);
     page.querySelector('.hg-mast').classList.add('ff-bar');
     page.classList.toggle('hg-long',Math.max(info.recipient_label.length,info.sender_display_name.length)>4);
   }
   const foot=document.createElement('footer');
   foot.append(window.HopeFolio.action(expired?'重新购买':'立即领取',expired?()=>checkout():claim,true));
   if(canClaim){
     const rule=document.createElement('div');rule.className='claim-legal';
     const original=info.purchase_edition==='purchase-v3'?
       '此旧单付款后全员共用 72 小时，晚领不顺延。<br>领取后另有 7 天的规则不适用。<a data-legal href="/h5/legal/purchase-v3">原单规则</a><br>':'';
     rule.innerHTML=original+'须用 AI 梳理并回赠，未完成则祝福不生效。主动请求梳理时，相关输入和问答会发给 DeepSeek。<br>领取即同意<a data-legal href="/h5/legal/purchase-v7">《用户协议》</a>　<a data-legal href="/h5/privacy">隐私政策</a>';
     foot.prepend(rule);foot.append(window.HopeFolio.action('暂不领取',home));
   }
   page.append(foot);
   target.replaceChildren(page);target.hidden=false;
   if(expired)reveal(page.querySelector('.hg-expired'),-11,0,650);
   else{
     motion(page.querySelector('.hg-arrival'),[{transform:'perspective(800px) translateZ(-190px) translate(16%,6%) rotateY(-9deg)',opacity:0},{opacity:1,offset:.68,transform:'perspective(800px) translateZ(12px) translate(-.5%,-1%) rotateY(1deg)'},{transform:'none',opacity:1}],970);
     motion(page.querySelector('.hg-trail'),[{transform:'translate(34%,-27%) rotate(-14deg)'},{transform:'none'}],850);
     reveal(page.querySelector('h2'),14,80,540);reveal(page.querySelector('.hg-names'),12,210,520);
     reveal(foot,12,510,400);
   }
   return page;
 }
 async function copyInvitation(url){
   if(!url)return false;
   if(navigator.clipboard?.writeText){
     // Start the write in the click itself. Do not retry a denied permission.
     const write=navigator.clipboard.writeText(url);
     return typeof write?.then==='function'&&(await write)===undefined;
   }
   // Some HTTP WebViews only dispatch copy for a focused, selected control.
   // Outside the open dialog the rest of the document is inert.
   const card=document.querySelector('#share-card-modal[open] .hg-21');
   if(!card||!document.execCommand)return false;
   const previous=document.activeElement,field=document.createElement('textarea');
   field.readOnly=true;field.tabIndex=-1;field.inputMode='none';field.spellcheck=false;
   Object.assign(field.style,{position:'fixed',top:'0',left:'0',width:'1px',height:'1px',opacity:'0',
     pointerEvents:'none',fontSize:'16px',userSelect:'text',webkitUserSelect:'text'});
   field.value=url;
   let receipt;
   function observe(event){
     if(event.isTrusted&&document.activeElement===field&&field.value===url&&
        field.selectionStart===0&&field.selectionEnd===url.length)receipt=event;
   }
   card.append(field);
   try{
     field.focus({preventScroll:true});
     field.select();
     field.setSelectionRange(0,url.length);
     if(document.activeElement!==field||field.selectionStart!==0||field.selectionEnd!==url.length)return false;
     document.addEventListener('copy',observe,true);
     return document.execCommand('copy')===true&&!!receipt&&!receipt.defaultPrevented;
   }finally{
     document.removeEventListener('copy',observe,true);
     field.value='';field.remove();
     if(previous?.isConnected&&card.contains(previous))previous.focus({preventScroll:true});
   }
 }
 // The shown card and the long-press image use one PNG. Never include the letter.
 function share(id,ready,meta,shareLink){
   const personal=id==='21',dlg=by('share-card-modal'),original=[...dlg.children],page=stage(id);
   const copy=by('btn-copy-card'),close=by('btn-close-card'),link=by('share-card-url');
   const originalText=close.textContent,hidden=link.hidden,previousCopy=copy.onclick;
   let copyAttempt=0,hideFeedback;
   dlg.classList.add('hg-dialog');
   if(personal)page.dataset.design=id;
   else dlg.dataset.design=id;
   const canvas=personal?null:document.createElement('canvas');
   const painted=ready.qrReady&&(personal||F.introPrint(canvas,ready.image));
   const alt=personal?'邀请 '+meta.inviteId+'，'+meta.recipient+'，一起许个愿吧。这份我已经付好了。—— '+meta.sender+
     '。'+F.due(meta.deadline)+(meta.claimDays?' 前领取，':' 前锁上礼盒，')+F.date(meta.unlockDate)+' 拆礼物。':
     '时光存折。明年的你，还想要同一件事吗？和 AI 聊清真正想要的，锁上礼盒。一年后，拆开看看今天的自己。扫码了解。';
   // A mobile link opens link actions instead of the native image menu.
   const desktop=!navigator.maxTouchPoints&&matchMedia('(pointer:fine)').matches&&!/MicroMessenger/i.test(navigator.userAgent);
   const tag=personal&&!desktop?'div':'a';
   const mountProps=personal?'':'target="_blank" rel="noopener"';
   const copyInstead=personal?'请复制邀请链接，单独发给对方。':'请复制介绍链接。';
   const mounted=painted?'<'+tag+' class="hg-print" '+mountProps+' aria-label="'+e(personal?alt:'打开完整原图。'+alt)+'"></'+tag+'>':
     '<p class="hg-fallback">'+e(personal?alt:alt.replace('扫码了解。',''))+'<br>二维码暂不可用，'+copyInstead+'</p>';
   if(personal){
     page.classList.toggle('hg-long',Array.from(meta.recipient||'').length>6);
     page.innerHTML=mast()+pic('quill','hg-quill')+'<h2>送给'+e(meta.recipient)+'的邀请卡</h2>'+
       '<div class="hg-display">'+mounted+'<div class="hg-sheath"></div></div>'+
       '<div class="hg-links"></div><p class="hg-save" hidden>长按邀请卡保存图片，单独发给对方</p>'+
       '<span class="toast" role="status" aria-live="polite" hidden></span>';
     const feedback=page.querySelector('.toast');
     copy.onclick=async()=>{
       const attempt=++copyAttempt;
       clearTimeout(hideFeedback);
       feedback.hidden=true;
       const copied=await copyInvitation(shareLink).catch(()=>false);
       if(attempt!==copyAttempt||!page.isConnected||!dlg.open)return;
       feedback.textContent=copied?'邀请链接已复制':'复制失败，请重试';
       feedback.hidden=false;
       hideFeedback=setTimeout(()=>{feedback.hidden=true;},2200);
     };
     const heading=page.querySelector('h2');
     heading.after(by('share-card-wechat-tip'));
     // Keep the original receipt number visible for names repeated in this order.
     const reference=[...by('sent-seats-list').querySelectorAll('.hg-who > small')]
       .find(label=>label.textContent==='邀请 #'+meta.inviteId);
     if(reference)heading.after(reference.cloneNode(true));
   }else{
     page.innerHTML=mast()+'<div class="hg-display">'+mounted+'</div><p>朋友自行购买，不占你的赠送名额。</p>'+
       action('分享','hg-share')+'<div class="hg-links"></div>';
     page.querySelector('.hg-share').onclick=shareLink;
   }
   by('share-copy-label').textContent=personal?'复制邀请链接':'复制链接';
   close.textContent=personal?'返回':'关闭卡片';
   link.hidden=true;
   const restoreBack=window.HopeControls.sheetBack(page,close,personal?'返回':'关闭卡片');
   page.querySelector('.hg-links').prepend(copy);page.append(link);
   dlg.append(page);dlg.scrollTop=0;
   const print=page.querySelector('.hg-print');
   let localURL;
   if(painted){
     if(personal){
       // Keep the original, already decoded, authorized PNG as the touch
       // target from the first frame. No canvas swap or page-local blob URL.
       ready.image.alt=alt;
       print.append(ready.image);
       if(desktop){
         print.href=ready.image.src;
         print.download='时光存折-邀请'+meta.inviteId+'.png';
       }
       page.querySelector('.hg-save').hidden=false;
       motion(print,[{opacity:0,transform:'translateY(40%) rotate(-5deg) scale(.91)'},{offset:.25,opacity:1},{offset:.74,transform:'translateY(-3%) rotate(1deg)'},{opacity:1,transform:'none'}],900);
       motion(page.querySelector('.hg-sheath'),[{opacity:1,transform:'translateY(-22%)'},{opacity:1,offset:.6,transform:'translateY(85%)'},{opacity:0,transform:'translateY(190%)'}],720);
     }else{
       print.append(canvas);
       const sheen=document.createElement('i');sheen.className='hg-glint';print.append(sheen);
       canvas.toBlob(blob=>{
         if(!page.isConnected)return;
         if(!blob){print.replaceWith('暂时无法保存，'+copyInstead);return;}
         localURL=URL.createObjectURL(blob);
         print.href=localURL;
       },'image/png');
       motion(print,[{opacity:.25,transform:'translateY(71px) rotateX(16deg) rotateZ(3deg)'},{opacity:1,transform:'translateY(-4px) rotateX(0deg) rotateZ(-.3deg)',offset:.77},{opacity:1,transform:'none'}],785);
       motion(print.querySelector('i'),[{opacity:0,translate:'-64% 0'},{opacity:.92,offset:.35},{opacity:0,translate:'84% 0'}],940,100,'ease-out');
     }
   }
   return ()=>{
     clearTimeout(hideFeedback);copy.onclick=previousCopy;
     if(localURL)URL.revokeObjectURL(localURL);
     if(personal)ready.image.alt='分享卡片二维码';
     dlg.append(...original);page.remove();if(canvas)canvas.width=1;
     delete dlg.dataset.design;dlg.classList.remove('hg-dialog');
     restoreBack();close.textContent=originalText;link.hidden=hidden;
   };
 }
// The visible portion of a scrolling letter curls up from the bottom edge.
async function rollLetter(sheet, textarea, surface) {
  const rect=sheet.getBoundingClientRect(), field=textarea.getBoundingClientRect(), stage=surface.getBoundingClientRect();
  const w=rect.width,h=rect.height,d=Math.min(2.5,window.devicePixelRatio||1);
  if(!w||!h||!field.width||!stage.width||!stage.height) throw Error('rollLetter requires visible paper and canvas bounds');
  surface.width=Math.ceil(stage.width*d);
  surface.height=Math.ceil(stage.height*d);
  if(matchMedia('(prefers-reduced-motion: reduce)').matches)return;
  const ctx=surface.getContext('2d'), cs=getComputedStyle(textarea), ps=getComputedStyle(sheet);
  const px=v=>parseFloat(v)||0;
  const x=field.left-rect.left+px(cs.borderLeftWidth), y=field.top-rect.top+px(cs.borderTopWidth);
  const tw=field.width-px(cs.borderLeftWidth)-px(cs.borderRightWidth);
  const th=field.height-px(cs.borderTopWidth)-px(cs.borderBottomWidth);
  const fs=px(cs.fontSize), line=px(cs.lineHeight)||fs*1.5;
  const first=y+px(cs.paddingTop)-textarea.scrollTop;
  const canvas=document.createElement('canvas'), f=canvas.getContext('2d');
  canvas.width=Math.ceil(w*d);canvas.height=Math.ceil(h*d);f.scale(d,d);
  const grain=document.createElement('canvas');grain.width=grain.height=96;
  const g=grain.getContext('2d'), pix=g.createImageData(96,96);
  let seed=188;
  for(let i=0;i<pix.data.length;i+=4){
    seed=(1664525*seed+1013904223)>>>0;
    const v=seed>>>24;
    pix.data[i]=pix.data[i+1]=pix.data[i+2]=v>155?255:92;
    pix.data[i+3]=Math.abs(v-155)/10;
  }
  g.putImageData(pix,0,0);
  const fibers=ctx.createPattern(grain,'repeat');
  f.beginPath();
  if(f.roundRect) f.roundRect(0,0,w,h,px(ps.borderRadius)||10);
  else f.rect(0,0,w,h);
  f.clip();f.fillStyle='#fdf1e4';f.fillRect(0,0,w,h);
  f.fillStyle=ps.backgroundColor;f.fillRect(0,0,w,h);
  f.fillStyle=f.createPattern(grain,'repeat');f.fillRect(0,0,w,h);
  const frameCSS=getComputedStyle(sheet,'::before');
  const image=F.frame();
  if(image){
    const cut=px(frameCSS.borderImageSlice)||44, edge=px(frameCSS.borderImageWidth)||23;
    const a=[0,cut,image.width-cut,image.width],b=[0,edge,w-edge,w],c=[0,edge,h-edge,h];
    for(let i=0;i<3;i++)for(let j=0;j<3;j++)if(i!==1||j!==1)
      f.drawImage(image,a[i],a[j],a[i+1]-a[i],a[j+1]-a[j],b[i],c[j],b[i+1]-b[i],c[j+1]-c[j]);
  }else{
    f.strokeStyle='#c39967';f.strokeRect(5,5,w-10,h-10);
  }
  // Let the browser resolve soft line wraps, including Chinese punctuation.
  const mirror=document.createElement('div');
  Object.assign(mirror.style,{position:'fixed',visibility:'hidden',pointerEvents:'none',left:'0',top:'0',
    margin:0,padding:0,border:0,boxSizing:'content-box',whiteSpace:'pre-wrap',overflowWrap:'break-word',
    width:tw-px(cs.paddingLeft)-px(cs.paddingRight)+'px'});
  for(const k of ['fontFamily','fontSize','fontStyle','fontWeight','lineHeight','letterSpacing','wordSpacing','textAlign','wordBreak','tabSize'])
    mirror.style[k]=cs[k];
  const node=document.createTextNode(textarea.value);
  mirror.append(node);document.body.append(mirror);
  const lines=[];
  try{
    const range=document.createRange(), origin=mirror.getBoundingClientRect();
    let i=0;
    for(const ch of node.data){
      const start=i;i+=ch.length;
      if(ch==='\n')continue;
      range.setStart(node,start);range.setEnd(node,i);
      const r=range.getBoundingClientRect();
      const top=first+Math.round((r.top-origin.top+(r.height-line)/2)/line)*line;
      if(top>y+th)break;
      if(!lines.length||lines[lines.length-1].top!==top)
        lines.push({top,left:x+px(cs.paddingLeft)+r.left-origin.left-textarea.scrollLeft,text:''});
      lines[lines.length-1].text+=ch;
    }
  }finally{mirror.remove();}
  f.beginPath();f.rect(x,y,tw,th);f.clip();
  f.fillStyle='#95623c4d';
  for(let b=first+line;b<=y+th+0.5;b+=line)if(b>=y)f.fillRect(x,b-1,tw,.85);
  f.font=cs.fontStyle+' '+cs.fontWeight+' '+fs+'px '+cs.fontFamily;
  if('letterSpacing' in f)f.letterSpacing=cs.letterSpacing==='normal'?'0px':cs.letterSpacing;
  f.fillStyle=cs.color;
  const m=f.measureText('国');
  const baseline=(line+(m.fontBoundingBoxAscent||fs*.88)-(m.fontBoundingBoxDescent||fs*.12))/2;
  for(const row of lines)f.fillText(row.text,row.left,row.top+baseline);
  const smooth=(a,b,v)=>{const t=Math.max(0,Math.min(1,(v-a)/(b-a)));return t*t*(3-2*t);};
  const gradient=(a,b,stops)=>{
    const gr=ctx.createLinearGradient(0,a,0,b);
    for(const [at,color] of stops)gr.addColorStop(at,color);
    return gr;
  };
  function draw(p){
    ctx.setTransform(d,0,0,d,0,0);ctx.clearRect(0,0,stage.width,stage.height);
    if(p>=1)return;
    const roll=smooth(0,.88,p), settle=smooth(.57,1,p),lift=smooth(.15,.96,p);
    const scale=1-.58*settle, turn=smooth(0,.32,p);
    const r=Math.min(w*.066,h*.076)*(.54+.46*Math.sqrt(roll));
    const base=h*(1-roll), half=Math.PI/2,angle=Math.min(3*half,h*roll/r);
    const yaw=.165*turn, shift=-r*yaw, cx=rect.left-stage.left+w/2, cy=rect.top-stage.top;
    ctx.save();
    ctx.globalAlpha=1-smooth(.878,1,p);
    ctx.translate(cx+(stage.width*.5-cx)*lift,cy+(stage.height*.5-cy)*lift);
    ctx.rotate(-.037*turn+.044*settle);ctx.scale(scale,scale);ctx.translate(-w/2,0);
    if(base>0){
      ctx.save();ctx.shadowColor='#48210944';ctx.shadowBlur=11*d;ctx.shadowOffsetY=5*d;
      ctx.drawImage(canvas,0,0,w*d,base*d,0,0,w,base);ctx.restore();
      const len=Math.min(base,r*2.35);
      ctx.save();ctx.globalAlpha*=smooth(0,.18,p);
      ctx.fillStyle=gradient(base-len,base,[[0,'#59280800'],[.4,'#47200725'],[.78,'#42160072'],[1,'#3713008a']]);
      ctx.fillRect(0,base-len,w,len);ctx.restore();
    }
    // Project the exposed front in narrow constant arc-length strips.
    if(angle>0 && angle<3*half){
      const n=Math.ceil(r*Math.min(angle,half)*1.35), da=Math.min(half,angle)/n;
      for(let i=0;i<n;i++){
        const a=i*da,t=base+r*Math.sin(a),dy=r*(Math.sin(a+da)-Math.sin(a));
        ctx.drawImage(canvas,0,(base+r*a)*d,w*d,r*da*d,shift*(1-Math.cos(a)),t,w,dy+.4);
      }
    }
    if(angle>half){
      const top=base+r*Math.sin(angle),bottom=base+r,round=smooth(half,3*half,angle);
      const edge=a=>shift*(1-Math.cos(a));
      // Opaque verso winds over the face and progressively hides the ink.
      ctx.save();ctx.beginPath();ctx.moveTo(edge(angle),top);ctx.lineTo(w+edge(angle),top);
      for(let i=1;i<=24;i++){
        const a=angle+(half-angle)*i/24;ctx.lineTo(w+edge(a),base+r*Math.sin(a));
      }
      ctx.lineTo(shift,bottom);
      for(let i=1;i<=24;i++){
        const a=half+(angle-half)*i/24;ctx.lineTo(edge(a),base+r*Math.sin(a));
      }
      ctx.closePath();ctx.shadowColor='#51240975';ctx.shadowBlur=6*d*scale;ctx.shadowOffsetY=4*d*scale;
      ctx.fillStyle=gradient(base-r,bottom,[[0,'#a76e41'],[.045,'#dba674'],[.12,'#f4d9b7'],[.29,'#fff9ec'],
        [.44,'#fff4df'],[.68,'#edd2ad'],[.88,'#d2a171'],[1,'#925a35']]);
      ctx.fill();ctx.shadowColor='transparent';ctx.clip();
      ctx.fillStyle=fibers;ctx.fillRect(-2*r,base-r,w+2*r,2*r);
      ctx.fillStyle='#c79554';ctx.fillRect(6+shift,top,1,bottom-top);ctx.fillRect(w-7+shift,top,1,bottom-top);
      ctx.fillStyle='#ffeed2';ctx.fillRect(shift*2,top,w+2*r,1.3);ctx.restore();
      if(round>.05){
        ctx.save();ctx.translate(w+shift,base);ctx.scale(yaw*round,round);
        ctx.beginPath();ctx.arc(0,0,r,0,Math.PI*2);ctx.fillStyle='#90552c';ctx.fill();
        ctx.beginPath();
        for(let i=0;i<=124;i++){
          const theta=i/124*Math.PI*4.6,rr=(r-1)*(1-.76*i/124);
          ctx.lineTo(rr*Math.cos(theta),rr*Math.sin(theta));
        }
        ctx.strokeStyle='#ffe4bc';ctx.lineWidth=2;ctx.stroke();ctx.restore();
      }
    }
    ctx.restore();
  }
  draw(0);sheet.style.visibility='hidden';
  return new Promise((resolve,reject)=>{
    let start;
    function frame(now){
      try{
        if(!surface.isConnected||reduce()){resolve();return;}
        if(start===undefined)start=now;
        const progress=Math.min(1,(now-start)/810);
        draw(progress);
        if(progress>=1)resolve();
        else requestAnimationFrame(frame);
      }catch(error){sheet.style.visibility='';reject(error);}
    }
    requestAnimationFrame(frame);
  });
}

 return {form,arrival,records,privateCard:(meta,ready,url)=>share('21',ready,meta,url),intro:(ready,launch)=>share('42',ready,null,launch)};
})();
