'use strict';
window.HopeJFriends=(()=>{
  const $=id=>document.getElementById(id);
  const mobile=window.HopeMobile;
  const e=(v='')=>String(v??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
  const icon=n=>'<i data-icon="'+n+'" aria-hidden="true"></i>';
  const ornament=t=>'<div class="ornament">'+e(t)+'</div>';
  const shortTime=s=>{const d=new Date(s);return Number.isFinite(d.getTime())?new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(d).replaceAll('-','.'):'';};
  const explain=t=>'<p class="explain">'+(Array.isArray(t)?t.map(e).join('<br>'):e(t))+'</p>';
  const hint=(t,i='key')=>'<div class="hint">'+icon(i)+e(t)+'</div>';
  const line=(n,t)=>'<div class="fieldline"><span>'+e(n)+'</span><b>'+e(t)+'</b></div>';
  const seam='<div class="seam">'+icon('floret')+'</div>';
  const gift='<div class="package" aria-hidden="true"></div>';
  const lock='<span class="locked">'+icon('key')+'仅自己可见</span>';
  const tag=t=>'<span class="tag">'+e(t)+'</span>';
  const stamp=n=>'<div class="postmark"><span>'+icon(n)+'<em>时光存折</em></span></div>';
  const title=(t,privateText=false)=>'<h3'+(privateText?' class="j-sheet-source"':'')+'>'+e(t)+'</h3>';
  const date=v=>/^\d{4}-\d\d-\d\d$/.test(v)?v.replaceAll('-','.'):'';
  const nextCalendarYear=(unlockDate,observedDays)=>{
    const opening=Date.parse(unlockDate+'T00:00:00Z');
    return Number.isSafeInteger(observedDays)&&Number.isFinite(opening)&&
      Number(unlockDate.slice(0,4))-new Date(opening-observedDays*86400000).getUTCFullYear()===1;
  };
  const chinaDate=v=>{
    const d=new Date(v);
    return v&&Number.isFinite(+d)?new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(d).replaceAll('-','.'):'';
  };
  function button(text, action, css='', mark=''){
    const b=document.createElement('button'); b.type='button';b.className=css;
    b.textContent=text;if(mark)b.insertAdjacentHTML('beforeend',icon(mark));b.onclick=action;return b;
  }
  function screen({id,style,heading,side='',body,main,alt,onBack,showSound=true}){
    const page=document.createElement('article');page.className='j-screen additional j-friends '+style;
    page.dataset.jPage=id;
    const top=document.createElement('header');top.className='bar';
    if(onBack)top.append(button('返回',onBack,'back',''));
    else top.append(document.createElement('span'));
    if(onBack)top.firstChild.insertAdjacentHTML('afterbegin',icon('back'));
    top.insertAdjacentHTML('beforeend','<h2>'+e(heading)+'</h2>'+side);
    if(!side){
      const audio=showSound&&(id==='13'||id==='20')&&window.HopeJSound?.button(true);
      top.append(audio||document.createElement('span'));
    }
    page.append(top);
    if(style.includes('free'))page.insertAdjacentHTML('beforeend',body);
    else page.insertAdjacentHTML('beforeend','<div class="paper">'+body+'</div>');
    const footer=document.createElement('footer');footer.className='actions';
    if(main)footer.append(button(...main,'primary','arrow'));
    if(alt)footer.append(button(...alt,'secondary','right'));
    page.append(footer);
    return page;
  }
  function mount(target,spec){
    const page=screen(spec);target.replaceChildren(page);target.hidden=false;return page;
  }
  function status({id,heading,label,mark,message,body,note,main,alt}){
    return {id,heading,style:'status',showSound:false,onBack:alt?.[1],main,alt,
      body:ornament(label)+'<div class="impression">'+icon(mark)+'</div>'+title(message)+explain(body)+seam+explain(note)};
  }
  function form(titleText,fields,submit,desc,spec,commit){
    const promise=mobile.form(titleText,fields,submit,desc,commit);
    if(!spec)return promise;
    const dlg=$('input-sheet'), f=$('sheet-form'), titleNode=$('sheet-title'), note=$('sheet-note'), controls=$('sheet-fields');
    const submitButton=$('sheet-submit'), cancelButton=$('sheet-cancel'), row=submitButton.parentNode;
    const stationery=spec.id==='10'||spec.id==='12';
    const response=spec.id==='18';
    const aligned=stationery||spec.id==='14'||spec.id==='17'||response;
    const paperStyle=(spec.id==='17'?'sharing':'stationery')+(aligned?' j-aligned-form':'')+
      (response?' j-response-form':spec.id==='14'?' j-note-form':spec.id==='12'?' j-gift-compose':'');
    const page=screen({id:spec.id,style:paperStyle,heading:spec.heading||titleText,
      side:spec.switchMode?'<button type="button" class="j-sheet-switch">换方式'+icon('right')+'</button>':
        spec.private?lock:spec.scope?'<span>'+e(spec.scope)+'</span>':'',onBack:()=>cancelButton.click(),body:spec.intro});
    const inviteMethod=spec.id==='10'&&spec.switchMode;
    const cancelClass=cancelButton.className;
    let afterCancel;
    const changeMode=next=>()=>{
      if(cancelButton.disabled)return;
      const values=[...page.querySelectorAll('#sheet-fields :is(input,textarea),.j-private-memo input')].map(el=>el.value);
      afterCancel=()=>next(values);cancelButton.click();
    };
    const method=page.querySelector('.j-sheet-switch');
    if(method)method.onclick=changeMode(spec.switchMode);
    const paper=page.querySelector('.paper'), footer=page.querySelector('.actions');
    // The ornament decorator moves this text into a span and adds the two
    // original sprigs. Updating that same text node leaves the art intact.
    const giftAddress=spec.id==='12'?paper.querySelector('.ornament').firstChild:null;
    dlg.classList.add('j-friends-overlay');titleNode.hidden=true;f.append(page);
    paper.append(controls);if(spec.afterFields)paper.insertAdjacentHTML('beforeend',spec.afterFields);
    paper.append(note);footer.append(row);row.classList.add('j-friends-submit');
    let tools;
    if(aligned){
      tools=document.createElement('div');tools.className='j-form-secondary';
      cancelButton.classList.add('secondary');
      cancelButton.textContent=spec.id==='17'?'暂不分享':'取消';
      // Cancelling a gift closes this draft; it does not advance to another step.
      if(spec.id!=='12')cancelButton.insertAdjacentHTML('beforeend',icon('right'));
      submitButton.insertAdjacentHTML('beforeend',icon('arrow'));
      tools.append(cancelButton);row.append(tools);
      if(inviteMethod){
        // The real cancel control stays in the top-left return position. Both
        // mode links hand off the same unsent draft; neither submits the form.
        const back=page.querySelector('.bar .back');
        cancelButton.className='back';
        cancelButton.replaceChildren(...back.childNodes);back.replaceWith(cancelButton);
        tools.append(button('我替对方许愿',changeMode(spec.switchMode),'secondary j-invite-gift','right'));
      }
      if(spec.alternate){
        cancelButton.hidden=true;
        tools.append(button(spec.altText||'寄一张密封便笺',changeMode(spec.alternate),'secondary','right'));
      }
    }
    [...controls.children].forEach((label,i)=>{
      const control=label.lastElementChild,name=fields[i].label;
      if(fields[i].long){
        label.className='message';label.replaceChildren();
        label.insertAdjacentHTML('beforeend','<span>'+e(name)+icon('quill')+'</span>');
        control.classList.add('hand');
        if(spec.id==='10'||spec.id==='14'||response)control.rows=2;
        label.append(control);
      } else {
        label.className='fieldline';label.replaceChildren();
        const caption=document.createElement('span');caption.textContent=name;
        label.append(caption,control);
        if(stationery && i===3 && !fields[i].required){
          const extra=document.createElement('details'),summary=document.createElement('summary');
          extra.className='j-private-memo';summary.textContent='私密备注';
          summary.setAttribute('aria-label','仅自己可见的备注（可选）');
          extra.open=!!control.value;tools.append(extra);extra.append(summary,label);
        }
      }
      if(stationery&&i===(spec.id==='10'?0:2)){
        const personalize=()=>{
          const recipient=control.value.trim();
          if(spec.id==='10'){
            const prompt=paper.querySelector('h3');
            prompt.replaceChildren(document.createTextNode(recipient?recipient+'，和我一起':'和我一起'),
              document.createElement('br'),document.createTextNode('写给'+(spec.future||'未来')+'吧。'));
          }else if(giftAddress)giftAddress.data=recipient?'写给'+recipient:'一份代写礼物';
        };
        control.addEventListener('input',personalize);
        personalize();
      }
    });
    page.querySelector('.bar h2').setAttribute('aria-hidden','true');
    note.classList.add('explain');
    if(aligned)(controls.querySelector('input,textarea')||cancelButton).focus({preventScroll:true});
    return promise.finally(()=>{
      row.classList.remove('j-friends-submit');
      if(aligned){
        cancelButton.className=cancelClass;cancelButton.hidden=false;cancelButton.textContent='取消';
        submitButton.querySelector('i')?.remove();row.prepend(cancelButton);tools.remove();
      }
      f.append(titleNode,note,controls,row);titleNode.hidden=false;
      note.classList.remove('explain');dlg.classList.remove('j-friends-overlay');page.remove();
    }).then(async result=>{
      if(afterCancel)await afterCancel();
      return result;
    });
  }
  const noteSpec=(name,{unlock_date,remaining_days},alternate)=>({id:'14',heading:'密封便笺',private:true,
    intro:ornament('给'+name)+title(nextCalendarYear(unlock_date,remaining_days)?'明年，替我告诉你。':'到开封日，再读我的话。'),
    afterFields:line('和愿望一起拆',date(unlock_date))+seam,alternate,altText:'先写自己的愿望'});
  const responseSpec=(item,alternate)=>({id:'18',scope:'仅双方可见',heading:'回应'+item.author_display_name,
    intro:ornament(item.author_display_name+'想让你先读')+title(item.sentence,true)+seam,alternate});
  // Some terminal invite receipts intentionally omit identity, date and product version.
  // Only an explicit EXPIRED state can enter the generic expiry screen without those fields.
  const folioInvite=info=>info.product_version===2||(info.product_version==null&&info.status==='EXPIRED');
  function invite({target,info,claim,note,studio,home,checkout,help}){
    if(info.status==='PAIR_UNAVAILABLE'){
      // Only the original claimer gets this state; it is not a new purchase.
      return mount(target,status({id:'13',heading:'这份邀请',label:'已领取',mark:'mail',
        message:'这份邀请不能一起锁上了。',body:info.reason,
        main:['本笔求助与进度',help],alt:['查看我的草稿',studio]}));
    }
    if(folioInvite(info)&&['CLAIMABLE','ALREADY_MINE','EXPIRED'].includes(info.status)){
      const F=window.HopeFolio,expired=info.status==='EXPIRED',claimable=info.status==='CLAIMABLE';
      const page=mount(target,{id:expired?'31':'13',style:'ff-surface ff-invite',heading:expired?'邀请状态':'时光存折',onBack:home,
        body:expired?F.bar()+title('这份邀请已到期')+explain(info.product_version===2?['领取和填写都已截止。','这次没有留下彼此的祝福。','不会向你收费。']:['领取和填写都已截止。','不会向你收费。'])+
          (window.HopeGiftFolio.due(info.write_deadline_at)?'<p>'+e(window.HopeGiftFolio.due(info.write_deadline_at))+' 截止</p>':'')+F.art('closed-envelope'):
          F.bar('',true)+title('有一句祝福，<br>'+(F.nextYear(info.unlock_date)?'明年':'开封日')+'才能读到。').replace('&lt;br&gt;','<br>')+
          '<p>送给：'+e(info.recipient_label)+'<br>来自：'+e(info.sender_display_name)+'</p>'+F.art('gift-arrival')+
          '<h4>这份礼物，已经为你付好了。</h4>'+explain(['和 AI 聊聊自己的愿望，再回赠对方一句祝福。','你的愿望只有你能看。'])+
          window.HopeGiftFolio.dates(info.write_deadline_at,info.unlock_date),
        main:expired?['查看历史记录',home]:claimable?['看看怎么领取',claim]:['继续写这份愿望',studio],
        alt:expired?['自己许个愿'+window.HopeGiftFolio.price(),checkout]:claimable?['暂不领取',home]:null});
      page.dataset.design=expired?'41':'22';return page;
    }
    if(!['CLAIMABLE','ALREADY_MINE'].includes(info.status)){
      const expired=info.status==='EXPIRED';
      return mount(target,status({
        id:expired?'31':'13',heading:'一份邀请',label:info.sender_display_name?'来自'+info.sender_display_name:'私人邀请',mark:'mail',
        message:expired?'这次邀请已过期。':'这份邀请目前无法领取。',
        body:expired?['领取和填写已在',shortTime(info.write_deadline_at)+' 结束。']:info.reason,
        note:expired?(info.product_version===2?'本次没有扣款。超时未完成的邀请不产生双方来信。':'本次没有扣款。已封存的愿望和独立收到的便笺仍会保留。'):'',
        main:['去我的存折看看',home],alt:['自己另许一个愿',checkout],
      }));
    }
    return mount(target,{id:'13',style:'arrival',heading:'一份邀请',onBack:home,
      body:ornament((info.sender_display_name||'朋友')+' 请你')+title('今晚，许一个愿吧。')
        +'<div class="gift-stage"><div class="orbit"></div>'+gift+icon('star')+icon('star')+'</div>'
        +'<h4>这份礼物，我已经付好了。</h4><p class="explain"><time title="'+e(info.deadline)+'">'+
        e(shortTime(info.write_deadline_at))+'</time> 前领取并写完<br>'+e(date(info.unlock_date))+' 各自免费开封</p>'+seam
        +(info.product_version===2?hint('邀请 #'+info.invite_id+' · 先和 AI 梳理自己的愿望，再给邀请人回赠一句，一起封好双方祝愿才生效。','mail'):info.has_attached_note?hint('夹了一张密封便笺，到开封日可读。','mail'):'')
        +(info.status==='CLAIMABLE'?hint('点开不会占用名额，确认领取后绑定当前微信。'):''),
      main:info.status==='CLAIMABLE'?['确认领取，开始写',claim]:['进入我的存折',studio],
      alt:info.status==='CLAIMABLE'&&note?['确认领取，先留张便笺',note]:null});
  }
  function verifyGift({target,info,result,apply,refresh,home}){
    const sender=info.author_display_name||'朋友';
    const waiting=!!result?.verify_code;
    // One readable line under normal size; each group can move intact when
    // the user's text size makes six digits too wide for the card.
    const readableCode=waiting?[result.verify_code.slice(0,3),result.verify_code.slice(3)]
      .map(half=>'<span>'+e([...half].join(' '))+'</span>').join(' '):'';
    const instruction=waiting?['请让'+sender+'核对下方领取短码。',
      '请只把这 6 位短码告诉赠送人。','确认绑定后，才能到开封日打开。']:
      info.reason||(info.status==='APPLICABLE'?'生成核对短码后，请赠送人在自己的微信确认。':'到共同开封日后，可从「我的存折」查看。');
    const page=mount(target,{id:'15',style:'verify j-gift-verify',heading:sender+'送来的礼物',side:'<span>私密</span>',onBack:home,
      body:ornament(info.recipient_label?'写给'+info.recipient_label:'一份私密礼物')+title(info.status==='BOUND_TO_ME'?'这份礼物已收入你的愿望。':'确认是你，再拆开。')
        +explain(instruction)
        +(waiting?'<div class="shortcode"><small>我的领取短码</small><strong>'+readableCode+'</strong>'+tag('等待赠送人确认')+'</div>':'')
        +(info.unlock_date?line('开封日',date(info.unlock_date)):'')
        +explain('不需要付款。礼物卡失效时，可以请'+sender+'重新发送。'),
      main:waiting?['赠送人已核对，刷新状态',refresh]:info.status==='APPLICABLE'?['申请收下这份礼物（生成核对短码）',apply]:['去我的存折',home],
      alt:info.status==='APPLICABLE'?['回到我的存折',home]:null});
    if(waiting&&result.expires_at){
      const actions=page.querySelector('.actions'),back=actions.querySelector('.secondary');
      const tools=document.createElement('div');tools.className='j-share-actions j-gift-tools';actions.append(tools);
      if(back)tools.append(back);
      // The value has its own full-width row. Opening it never moves the
      // return link or toggle into another column, and it makes no request.
      const toggle=button('短码有效期',()=>{
        const opened=toggle.getAttribute('aria-expanded')==='true';
        toggle.setAttribute('aria-expanded',String(!opened));expiry.hidden=opened;
      },'j-gift-expiry-toggle','right');
      const expiry=document.createElement('time');
      expiry.className='j-expiry-value';expiry.id='j-gift-code-expires';expiry.hidden=true;
      expiry.dateTime=result.expires_at;expiry.textContent=shortTime(result.expires_at)+'（北京时间）';
      toggle.setAttribute('aria-expanded','false');toggle.setAttribute('aria-controls',expiry.id);
      tools.append(toggle,expiry);
    }
    return page;
  }
  function openedGift(target,item,back,home,checkout){
    // This view is reached only from the server's opened gift items. A
    // signature or recipient label is descriptive, never a binding fact.
    const bound=item.is_bound===true;
    const scope=bound?'仅双方可见':item.is_bound===false&&item.role==='AUTHOR'?'仅赠送人可见':'私密礼物';
    const privacy=bound&&item.role==='RECIPIENT'
      ?'只有你和'+(item.author_display_name||'赠送人')+'能读到这份礼物。'
      :bound&&item.role==='AUTHOR'?'只有你和已绑定的收件人能读到这份礼物。'
      :item.is_bound===false&&item.role==='AUTHOR'?'现在只有你能读到；绑定收件人后，对方也可以打开。'
      :'这是一份私密礼物。';
    return mount(target,{id:'16',heading:item.author_display_name+'的礼物',style:'letter-open',onBack:back,
      side:'<span class="locked">'+icon('key')+scope+'</span>',
      body:stamp('gift')+(item.recipient_label?'<h4>'+e(item.recipient_label)+'，</h4>':'')+
        '<p class="hand j-letter-body">'+e(item.body)+'</p><div class="signature">'+e(item.author_display_name)+
        '<br><time>'+e(chinaDate(item.sealed_at))+'</time></div>'+seam+hint(privacy),
      main:['回到我的存折',home],alt:['我也想许一个愿',checkout]});
  }
  function blessing({target,info,submit,home,checkout,done=false}){
    const recipient=info.recipient_display_name||'朋友';
    const heading='给'+recipient+'的祝福';
    const delivery=nextCalendarYear(info.unlock_date,info.remaining_days)?'你的话，明年送达。':'你的话，到开封日送达。';
    if(done||info.status!=='OPEN')return mount(target,status({
      id:done?'32':'20',heading,label:done?'已封好':'祝福卡',mark:'heart',message:done?delivery:'暂不能留下祝福。',
      body:done?date(info.unlock_date)+'，'+recipient+'会读到你的祝福。':info.reason||'祝福收集已截止。',
      note:done?'开封前，对方只知道多了一份祝福。你不需要购买，也没有占用许愿名额。':'',
      main:['看看我的存折',home],alt:['我也想许愿',checkout],
    }));
    const page=mount(target,{id:'20',heading,style:'stationery j-blessing-form',onBack:home,
      body:ornament('免费留一句话')+'<h3>等'+e(recipient)+'拆开时，<br>也会读到你的心意。</h3>'+
        '<label class="message"><span>写给'+e(recipient)+icon('quill')+'</span><textarea class="hand" id="bls-body" maxlength="500" rows="2" placeholder="写下一句祝福"></textarea></label>'+
        '<label class="fieldline"><span>署名</span><input id="bls-name" aria-label="祝福署名" maxlength="40" placeholder="你的署名"></label>'+
        line('开封时间',date(info.unlock_date)+' 00:00')+
        explain(info.recipient_display_name?'不用付款，不会占用'+recipient+'的名额。封好后，'+recipient+'只知道收到了一份祝福。':
          '不用付款，不占用许愿名额。封好后，对方只知道收到了一份祝福。'),
      main:['免费封好祝福',submit],alt:['我也想许愿',checkout]});
    // Keep the actual confirmation directly before the submit button in the
    // signature strip; matching the letter must not remove consent.
    page.querySelector('.actions').insertAdjacentHTML('afterbegin',
      '<label class="consent j-bls-consent"><input type="checkbox" id="bls-ok">我确认收件人无误</label>');
    page.querySelector('.primary').id='bls-submit';
    window.HopeText.bind(page.querySelector('#bls-body'),500);window.HopeText.bind(page.querySelector('#bls-name'),40);
    return page;
  }
  function decorateCard(meta){
    const dlg=$('share-card-modal');
    const deadline=meta.deadline&&shortTime(meta.deadline);
    const parts=deadline&&deadline.match(/^\d{4}\.(\d{2})\.(\d{2}) (\d\d:\d\d)$/);
    const precise=parts?deadline+'（北京时间）':'';
    const text=parts?'<p class="explain">这份礼物，我已经付好了。<br>请在 <time datetime="'+e(meta.deadline)+'" aria-label="'+e(precise)+
      '" title="'+e(precise)+'">'+Number(parts[1])+' 月 '+Number(parts[2])+' 日 '+e(parts[3])+'</time> 前领取并写完。</p>':explain(meta.text);
    const body=ornament(meta.eyebrow)+title(meta.heading)+
      '<div class="cardgift">'+gift+'</div>'+text+
      '<div class="coded"><div><b>'+e(meta.codeLabel)+'</b><p>'+e('开封日 · '+date(meta.unlockDate))+'</p></div></div>'+
      (meta.note?hint(meta.note):'');
    const page=screen({id:meta.id,heading:meta.title,style:'postcard',side:'<span>'+e(meta.scope)+'</span>',
      body,onBack:()=>$('btn-close-card').click()});
    if(meta.frozen){
      page.dataset.design='21';page.classList.add('ff-surface','ff-private');
      page.querySelector('.paper').innerHTML=window.HopeFolio.bar('',true)+'<button type="button" class="fb-return-private">返回</button><h2>只发给这位朋友</h2><small>邀请卡已做好。</small><div class="ff-card">'+
        '<p>邀请 '+e(meta.inviteId)+'</p><h3>'+e(meta.recipient||'朋友')+'<br>一起许个愿吧。</h3>'+window.HopeFolio.art('gift-single')+
        '<p class="fb-paid">这份我已经付好了。<small>—— '+e(meta.sender||'朋友')+'</small></p><p class="fb-card-explain">各自许个愿，再给对方留一句祝福。</p>'+window.HopeGiftFolio.dates(meta.deadline,meta.unlockDate)+
        '<div class="coded"><small>长按识别，<br>免费收下</small></div></div>';
    }
    const backPrivate=page.querySelector('.fb-return-private');if(backPrivate)backPrivate.onclick=()=>$('btn-close-card').click();
    const retained=[...dlg.children];
    dlg.classList.add('j-friends-overlay');dlg.append(page);
    const square=document.createElement('a');square.className='j-qr-square'+(meta.id==='11'?' j-qr-invite':'');
    square.href=meta.qrOriginal||$('share-card-qr').src;square.target='_blank';square.rel='noopener noreferrer';
    square.setAttribute('aria-label','打开完整转发卡，可长按保存');
    const image=$('share-card-qr');
    if(meta.frozen&&!meta.qrOriginal){const qr=new URL(square.href);qr.searchParams.set('compact','1');image.src=qr.href;}
    if(meta.frozen&&meta.qrReady===false){square.hidden=true;page.querySelector('.coded small').textContent='二维码暂不可用，请复制邀请链接。';page.querySelector('.coded').classList.add('fb-no-qr');}
    if(meta.id==='19'){
      square.classList.add('j-qr-blessing');
      const qr=new URL(square.href);qr.searchParams.set('compact','1');
      image.src=qr.href;

    }
    square.append(image);
    page.querySelector('.coded').prepend(square);
    const paper=page.querySelector('.paper');
    paper.append($('share-card-title'),$('share-card-meta'));
    const nativeTip=$('share-card-wechat-tip');
    if(meta.id==='11'){
      nativeTip.classList.add('explain');paper.append(nativeTip);
    }
    const foot=page.querySelector('.actions'),fresh=$('velvet-invite-fresh');
    foot.append(fresh);
    const details=document.createElement('details'),summary=document.createElement('summary');
    details.className='j-share-details';summary.textContent='查看转发链接';
    summary.insertAdjacentHTML('beforeend',icon('right'));
    const full=document.createElement('a');
    full.href=square.href;full.target='_blank';full.rel='noopener noreferrer';full.className='secondary';
    full.textContent='打开完整原图';
    details.append(summary,$('share-card-url'));
    if(precise){
      const due=document.createElement('p');due.className='j-share-deadline';
      due.textContent='领取和填写截止 · '+precise;details.append(due);
    }
    details.append(full);
    const secondary=document.createElement('div');secondary.className='j-share-actions';
    const close=$('btn-close-card');
    // The public blessing share card is opened from the sealed ticket itself.
    // Closing it genuinely returns to the same ticket; other sheets keep Close.
    if(meta.id==='19')close.replaceChildren('查看封存纪念票');
    // Both controls leave the card for the untouched source view.
    close.insertAdjacentHTML('beforeend',icon('right'));
    secondary.append(close,details);
    const copy=$('btn-copy-card');
    copy.insertAdjacentHTML('beforeend',icon('arrow'));
    const copyArrow=copy.lastElementChild;
    if(meta.frozen){
      $('share-copy-label').textContent='复制邀请链接';
      const personal=document.createElement('span');personal.className='ff-private-notice';
      personal.append(document.createTextNode('请只私发给对方，不要发到群里。'),document.createElement('br'),document.createTextNode('第一个符合条件并确认收下的人，会收到这份礼物。'));
      const guidance=document.createElement('details'),how=document.createElement('summary'),steps=document.createElement('p');
      const toggle=document.createElement('u');toggle.textContent='怎么私发邀请卡';how.append(toggle);steps.textContent='复制邀请，在微信里打开对方的聊天窗口，粘贴并发送。也可以打开完整原图，长按保存后单独发给对方。';
      guidance.className='ff-sharing-help';guidance.append(how,steps);foot.append(personal,guidance,copy,secondary);
    }else foot.append(copy,secondary);
    $('share-card-title').classList.add('j-friends-vhide');$('share-card-meta').hidden=true;
    $('share-card-qr').classList.add('sample');
    $('btn-copy-card').classList.add('primary');$('btn-close-card').classList.add('secondary');
    retained.find(n=>n.matches('p.muted'))?.setAttribute('hidden','');
    return ()=>{
      dlg.append(...retained);page.remove();dlg.classList.remove('j-friends-overlay');
      nativeTip.classList.remove('explain');
      $('share-card-title').classList.remove('j-friends-vhide');$('share-card-meta').hidden=false;
      $('share-card-qr').classList.remove('sample');
      copyArrow.remove();copy.classList.remove('primary');close.classList.remove('secondary');
      close.replaceChildren('关闭卡片');
      retained.find(n=>n.matches('p.muted'))?.removeAttribute('hidden');
    };
  }
  function sentHeader(data){
    const remaining=data.seats.filter(s=>!s.is_used&&!s.write_window_ended).length;
    const pending=data.seats.filter(s=>!s.is_used&&!s.write_window_ended&&s.active_invite_token).length;
    const unsent=remaining-pending;
    const label=pending&&unsent
      ? '<span>'+unsent+' 份可送出，</span><span>'+pending+' 份等领取</span>'
      : pending?'还有 '+pending+' 份等领取':unsent?'还有 '+unsent+' 份可送出':'已购同伴名额';
    return '<div class="salute"><h3>'+label+
      '</h3><p>共同开封日　'+e(date(data.unlock_date))+'</p>'+gift+'</div>';
  }
  function sentItem(s,inviteRef=''){
    if(s.product_version===2)return '<h4>'+e(s.display_label)+(inviteRef?'<small>'+e(inviteRef)+'</small>':'')+'</h4><p class="fb-status">'+
      e(s.usage_status)+'</p>'+
      (s.buyer_private_memo?'<details class="fb-memo"><summary>我的备注</summary>'+explain(s.buyer_private_memo)+'</details>':'');
    const withdrawn=s.mode==='GIFT_BY_BUYER'&&!s.gift;
    const em=s.gift||withdrawn?'gift':s.mode==='SELF_WRITE'&&s.is_used?'quill':'mail';
    const kind=s.gift||withdrawn?'我替你许':s.active_invite_token||s.mode==='SELF_WRITE'&&s.is_used?'请你写':'待选择';
    const detail=withdrawn?'礼物已撤回，不再可领取':s.gift?(s.gift.is_bound?'已核对收件人':'礼物已封好，等待绑定'):
      s.is_used?(s.sent_own_note?'已寄一张密封便笺':'对方已领取'):s.write_window_ended?'填写期已结束':s.active_invite_token?(s.invite_has_note?'已附一张密封便笺':'私人邀请已生成'):'还没送出';
    return stamp(em)+'<h4>给 <b>'+e(s.display_label)+'</b></h4><p>'+e(kind+'　·　'+s.usage_status)+'</p>'+
      '<div class="slipbottom"><span>'+e(detail)+'</span></div>'+
      (s.buyer_private_memo?explain('我的备注：'+s.buyer_private_memo):'');
  }
  function arrangeSeatActions(card,row) {
    const primary=row.querySelector('[data-seat-main="verify"]')||
      row.querySelector('[data-seat-main="card"]')||row.firstElementChild;
    if(!primary)return;
    primary.className='j-seat-link';
    const arrow=document.createElement('i');arrow.dataset.icon='right';primary.append(arrow);
    card.querySelector('.slipbottom').append(primary);
    if(row.children.length){
      const more=document.createElement('details'),title=document.createElement('summary');
      more.className='j-seat-more';title.textContent='管理';title.setAttribute('aria-label','此名额的其他操作');
      const watermark=card.querySelector('.postmark');
      more.append(title,row);card.append(more);
      if(watermark){watermark.querySelector('em').textContent='管理⌄';title.textContent='';title.append(watermark);}
    }
  }
  const blessMeta=(unlockDate,observedDays)=>{
    const nextYear=nextCalendarYear(unlockDate,observedDays);
    return {id:'19',title:'请朋友留句祝福',scope:'可转发',eyebrow:'给未来的一句话',
      heading:nextYear?'给明年的我，留句话。':'给未来的我，留句话。',
      text:[nextYear?'明年拆开愿望的时候，':'拆开愿望的时候，','我也想读到你写下的那一句。'],
      codeLabel:'免费写一句祝福',unlockDate,note:'不占许愿名额，不显示愿望正文。'};
  };
  const inviteMeta=(info,sender,recipient)=>({id:'11',frozen:info.product_version===2,inviteId:info.invite_id,recipient:recipient||info.recipient_label,sender:sender||info.sender_display_name,title:'请你写',scope:'仅私发',
    eyebrow:(sender||info.sender_display_name||'朋友')+'的邀请',heading:recipient?recipient+'，见字如面。':'见字如面。',
    text:['这份礼物，我已经付好了。','请在 '+shortTime(info.write_deadline_at)+' 前领取并写完。'],
    deadline:info.write_deadline_at,
    codeLabel:'微信扫码领取',unlockDate:info.unlock_date,note:info.product_version===2?'请与 AI 梳理愿望并写回赠，双方祝愿在'+(window.HopeFolio.nextYear(info.unlock_date)?'明年':'开封日')+'读。':info.has_attached_note?'附一张密封便笺，到开封日再拆。':''});
  return {folioInvite,arrangeSeatActions,blessMeta,inviteMeta,form,noteSpec,responseSpec,invite,verifyGift,openedGift,blessing,decorateCard,sentHeader,sentItem,date,shortTime,hint,explain,title,ornament,seam,tag};
})();
