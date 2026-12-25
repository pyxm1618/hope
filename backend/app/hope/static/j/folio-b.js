'use strict';
// Only the twelve approved gift-journey layouts. All submits, identity checks
// and server state remain owned by the original flow; no mock account or URL.
window.HopeGiftFolio=(()=>{
 const by=id=>document.getElementById(id),root=new URL('assets/folio-b/',document.currentScript.src);
 // Stage *only* the selected layout's public images. Decoded Image
 // references are retained so the subsequent versioned CSS paint is warm.
 // Private codes are never prefetched and are never cached in this map.
 const ready=new Map(),basic=['paper','velvet'];
 const files={
  18:[...basic,'quill','write-frame'],19:[...basic,'corner-present','write-frame'],
  20:[...basic,'ribbon-edge','present-mini','mini-lock'],21:[...basic,'quill','private-present','gold-bow','card-frame'],
  22:[...basic,'arrival','arrival-silk','../folio/mark'],23:['paper'],24:['paper','ribbon-loop','write-frame'],
  25:[...basic,'open-lid'],26:['paper','envelopes'],40:[...basic,'revoke','revoke-frame','sprig','floret'],
  41:['paper','expired','../folio/mark'],42:[...basic,'intro','corner-fold']
 };
 const routeInk={
   21:'返回只发给这位朋友邀请卡已做好一起许个愿吧这份我已经付好了各自许个愿再给对方留一句祝福前锁上礼盒拆礼物长按识别免费收下请只私发给对方不要发到群里第一个符合条件并确认收下的人会收到这份礼物怎么私发邀请卡复制邀请链接关闭查看转发链接',
   22:'举报有一句祝福明年才能读到送给来自这份礼物已经为你付好了和 AI 聊聊自己的愿望再回赠对方一句祝福你的愿望只有你能看前锁上礼盒拆礼物看看怎么领取暂不领取继续写这份愿望',
   26:'还有份礼物可以送想起谁就送给谁我的邀请历史记录朋友需在前领取并锁上礼盒写祝福送礼物邀请记录查看邀请卡撤回邀请写祝愿邀请朋友我的备注待领取已领取已使用可送出已撤回填写期已结束前领取并写完',
   41:'这份邀请已到期领取和填写都已截止这次没有留下彼此的祝福不会向你收费查看历史记录自己许个愿起',
   42:'明年的你还想要同一件事吗和 AI 聊清真正想要的锁上礼盒一年后拆开看看今天的自己产品介绍码扫码了解起朋友自行购买不占你的赠送名额转发介绍卡复制介绍链接关闭卡片'
 };
 function readyArt(id,seatRows=[],dynamicInk='',extraJobs=[]){
   const names=[...(files[id]||[])];
   if(Number(id)===26)for(const s of seatRows)if(!s.available)names.push(s.is_used?'claimed-slip':'pending-slip');
   const jobs=[...new Set(names)].map(name=>{
     if(!ready.has(name)){
       const img=new Image(),url=new URL(name+'.webp',root);
       const task=new Promise((resolve,reject)=>{
         img.onload=()=>resolve();img.onerror=reject;img.src=(window.HopePublicAsset||((url)=>url))(url.href);
         if(img.complete&&img.naturalWidth)resolve();
       }).then(()=>img.decode?img.decode():null).then(()=>img).catch(()=>{ready.delete(name);return null});
       ready.set(name,task);
     }return ready.get(name);
   });
   if(routeInk[id]&&document.fonts?.load){
     // FontFaceSet picks the applicable unicode-ranges. text stays inside
     // the browser; requests contain static WOFF URLs only, never the names.
     // The current archive's visible labels/statuses use these same
     // selected font ranges, including a dynamic recipient's real name.
     // The collapsed private memo body is NOT required to paint this state.
     const rowInk=Number(id)===26?seatRows.map(s=>(s.display_label??'')+(s.usage_status??'')).join(''):'';
     const ink='时光存折年月日0123456789：:，。？·¥—— '+routeInk[id]+dynamicInk+rowInk;
     for(const weight of [400,600])jobs.push(document.fonts.load(weight+' 20px "Hope Folio Serif"',ink).catch(()=>null));
   }
   jobs.push(...extraJobs);
   let expiry;
   return Promise.race([Promise.all(jobs),new Promise(done=>{expiry=setTimeout(done,4500)})]).finally(()=>clearTimeout(expiry));
 }
 function form(id,title,fields,submit,note,opt={}){
   const task=window.HopeFolio.form(id,title,fields,submit,note,opt);
   const f=by('sheet-form'),lead=f.querySelector('.ff-lead'),cancel=by('sheet-cancel'),row=cancel.parentElement;
   const upper=f.querySelector('.ff-upper'),after=f.querySelector('.ff-after'),details=by('sheet-fields').querySelector('details');
   const split=title.indexOf('，');const titleParts={'18':split>=0?[title.slice(0,split+1),title.slice(split+1)]:null,'19':['礼物上，','写谁的名字？']};
   if(titleParts[id])by('sheet-title').replaceChildren(document.createTextNode(titleParts[id][0]),document.createElement('br'),document.createTextNode(titleParts[id][1]));
   const extra=[],moved=[];const move=(node,into)=>{if(!node||!into)return;const marker=document.createComment('folio-return');node.before(marker);into.append(node);moved.push([marker,node])};
   const add=(parent,tag,cl,txt)=>{const n=document.createElement(tag);n.className=cl;n.textContent=txt;parent.append(n);extra.push(n);return n};
   if(['18','19','20','24','25'].includes(id)){
     const back=add(lead,'button','fb-back',id==='19'?'返回修改祝福':id==='20'?'返回修改':'返回');
     back.type='button';back.onclick=()=>cancel.click();
   }
   if(id==='19'){if(details)move(details,after);move(by('sheet-note'),lead);}
   if(id==='23'){move(by('sheet-note'),upper);}
   if(id==='24'){
     const label=by('sheet-fields').querySelectorAll('label')[1],input=label?.querySelector('input');
     if(label&&input){const edit=add(label,'button','fb-edit-signature','修改落款');edit.type='button';edit.onclick=()=>{input.focus();input.select()};}
   }
   if(id==='25'){
     const [own,recipient]=upper.querySelectorAll('section');
     // Preserve the real cancel and secondary controls, including their
     // original handlers and field-state retention on either return path.
     move(cancel,own);move(after.querySelector('.ff-extras button'),recipient);
   }
   if(id==='40'){
     by('sheet-note').replaceChildren(document.createTextNode('旧卡和原来的祝福都会作废。'),document.createElement('br'),document.createTextNode('截止前，这一份可以重新送给别人。'));
     const [who,when]=upper.querySelectorAll('p');
     if(who)move(who,lead);
     if(when){when.className='fb-deadline';move(when,after);}
   }
   return task.finally(()=>{
     for(const [marker,node] of moved.reverse()){if(node===cancel && !marker.parentNode)row.prepend(cancel);else marker.replaceWith(node);}
     extra.forEach(node=>node.remove());
     // The note is a shared live node; the folio's temporary head and upper
     // wrappers are removed first. The marker keeps its true insertion point.
   });
 }
 function due(iso){if(!iso)return '';const d=new Date(iso);if(!Number.isFinite(+d))return '';
  const parts=Object.fromEntries(new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(d).map(x=>[x.type,x.value]));
  return Number(parts.month)+' 月 '+Number(parts.day)+' 日 '+parts.hour+':'+parts.minute;
 }
 function date(s){const m=/^(\d{4})-(\d{2})-(\d{2})/.exec(s??'');return m?m[1]+' 年 '+Number(m[2])+' 月 '+Number(m[3])+' 日':''}
 function dates(t,o){const e=window.HopeFolio.e,dt=due(t),opened=date(o),lines=[];
  if(dt)lines.push('<time datetime="'+e(t)+'">'+e(dt)+'</time> 前锁上礼盒');
  if(opened)lines.push('<time datetime="'+e(o)+'">'+e(opened)+'</time> 拆礼物');
  return lines.length?'<p class="ff-dates">'+lines.join('<br>')+'</p>':'';
 }
 function price(){const raw=document.querySelector('meta[name="hope-public-base-price-fen"]')?.content;
  if(!/^[1-9]\d*$/.test(raw??''))return '';const v=Number(raw);return Number.isSafeInteger(v)?' · ¥'+(v/100).toLocaleString('zh-CN',{useGrouping:false,maximumFractionDigits:2})+' 起':''}
 return {form,due,date,dates,price,readyArt};
})();
