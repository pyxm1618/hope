'use strict';
// HOPE J production journey: presentation from design/j (PR #7 d803e89, PR #8 7ec7698).
// Async authority, draft versions, and navigation remain in app.js. The renderers never
// make requests or manufacture a date, quote, invitation, or completion receipt.
window.HopeJJourney = (() => {
  const $ = id => document.getElementById(id);
  const e = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;',
  })[c]);
  // In the design, two short Chinese clauses sit on separate writing lines.
  // Add only a presentational break: preserve the exact authorized string,
  // explicit line breaks from the writer, and all data sent to the server.
  const clauses = value => {
    const text=String(value??'');
    const pair=text.match(/^([^，\r\n]{5,18}，)([^，\r\n]{6,18})$/u);
    return pair?e(pair[1])+'<br>'+e(pair[2]):e(text);
  };
  const isMusical = s => /(?:唱歌|演唱|弹奏|演奏|作曲|唱(?:完|出|好).{0,12}(?:首歌|整首|歌曲)|唱.{0,10}写的(?:那首)?歌)/u.test(s||'');
  const icon = n => '<i data-icon="'+n+'"></i>';
  const seam = () => '<div class="seam">'+icon('floret')+'</div>';
  const locked = '<span class="locked">'+icon('key')+'仅自己可见</span>';
  const privateAnswers = '<span class="locked">'+icon('key')+'问答仅自己可见</span>';
  const back = '<button type="button" class="back" data-j-act="back">'+icon('back')+'返回</button>';
  const brand = '<div class="brand">'+icon('brand')+'时光存折</div>';
  const mine = '<button type="button" data-j-act="mine">'+icon('mail')+'我的存折</button>';
  const button = (action,label,kind='',before='',after='') =>
    '<button type="button" '+(kind?'class="'+kind+'" ':'')+'data-j-act="'+action+'">'+
    (before?icon(before):'')+label+(after?icon(after):'')+'</button>';
  const bar = (title,right='<span></span>') => '<header class="bar">'+back+'<h2>'+title+'</h2>'+right+'</header>';
  const date = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}/.test(value)?value.slice(0,10).replace(/-/g,'.'):'';
  const chinaDate = value => {
    if (!value) return '';
    return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date(value)).replace(/-/g,'.');
  };
  const dateTime = value => new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',
    month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value)).replaceAll('-','.');
  const anniversary = w => {
    const then=chinaDate(w.sealed_at), now=date(window.HopeFolio.today());
    if(then && now && then.slice(4)===now.slice(4)){
      return ({1:'一年前',2:'两年前',3:'三年前'})[Number(now.slice(0,4))-Number(then.slice(0,4))];
    }
    return null;
  };
  const ornament = label => '<div class="ornament">'+label+'</div>';
  const dear = year => '<div class="ornament script">Dear <span>'+e(year)+'</span></div>';
  const paper = (kind,body) => '<div class="paper '+kind+'">'+body+'</div>';
  const actions = (...parts) => '<footer class="actions">'+parts.join('')+'</footer>';
  const section = (id,page,cls,inner,handlers) => {
    const view=$('view-'+id);
    if(!view || view.hidden)return null;
    let current=$('j-'+id+'-screen');
    if(!current){
      current=document.createElement('article');current.id='j-'+id+'-screen';view.append(current);
    }
    const changed=current.dataset.jPage!==page||current.className!=='j-screen '+cls;
    // Repainting an unchanged draft (save/share) must not replay the question.
    const answered=current.querySelector('.j-guide-actions[aria-busy=true]');
    current.toggleAttribute('data-j-cue',id==='studio'&&(changed||!!answered));
    current.className='j-screen '+cls;
    current.dataset.jPage=page;delete current.dataset.design;
    current.innerHTML=inner;
    window.HopeControls.legacy(current);
    for(const input of current.querySelectorAll("textarea[maxlength]"))window.HopeText.bind(input,input.maxLength);
    if(id==='studio'&&page!=='06')current.querySelector('.actions')?.classList.add('j-guide-actions');
    for(const b of current.querySelectorAll('[data-j-act]')){
      const handler=handlers[b.dataset.jAct];
      if(handler)b.onclick=evt=>handler(current,evt,b);
      else b.hidden=true;
    }
    view.classList.add('j-journey-active');
    current.removeAttribute('aria-busy');
    if(changed){
      window.scrollTo(0,0);
      const title=current.querySelector('.bar h2')||current.querySelector('.paper h2');
      if(title){title.tabIndex=-1;title.focus({preventScroll:true});}
    }
    return current;
  };
  const lines = (id,label,placeholder,value,rows,max=500) =>
    '<div class="lines"><label for="'+id+'">'+label+icon('quill')+'</label>'+
    '<textarea id="'+id+'" rows="'+rows+'" maxlength="'+max+'" placeholder="'+placeholder+'">'+e(value)+'</textarea></div>';
  const thought = value => value ? '<p class="thought j-private-text">'+e(value)+'</p>' : '';
  const primary = (action,label,before='',after='arrow') => button(action,label,'primary',before,after);
  const secondary = (action,label) => button(action,label,'secondary','','right');
  const clear = id => {
    $('j-'+id+'-screen')?.remove();
    $('view-'+id)?.classList.remove('j-journey-active');
  };
  const status = p => p.status?'<p class="j-guide-status" role="status">'+e(p.status)+'</p>':'';
  const deadline = p => p.deadline?'<div class="hint j-guide-deadline">'+icon('clock2')+
    '<span>填写截止 <time datetime="'+e(p.deadline)+'" title="北京时间">'+e(dateTime(p.deadline))+'</time></span></div>':'';
  const phrases = p => p.phrases?.length && !p.busy?'<details class="j-phrases"><summary>从我说过的话里挑一句</summary>'+
    p.phrases.map((value,i)=>'<button type="button" data-j-act="phrase" data-phrase="'+i+'" class="j-private-text">'+e(value)+'</button>').join('')+'</details>':'';
  const busy = screen => {
    if(!screen)return screen;
    screen.querySelectorAll('[data-j-act]').forEach(b=>{
      if(b.hidden&&['ask','finish','hand','keep','retry'].includes(b.dataset.jAct)){b.hidden=false;b.disabled=true;}
      if(b.dataset.jAct==='inspire')b.disabled=true;
    });
    screen.removeAttribute('data-j-cue');
    screen.querySelector('.actions')?.setAttribute('aria-busy','true');
    return screen;
  };
  const opening = (p, h) => {
    const screen=section('studio','03','opening',
      bar('写下心愿',button('hand','自己写'))+
      paper('letter',dear(p.date?.slice(0,4))+
      '<h3>'+e(p.starter)+'</h3>'+
      '<p>不必想好怎么说，先写下一点念头。</p>'+
      lines('j-idea','我的想法','一句话，几个词，都可以',p.input,3)+
      button('inspire','还没想好，给我一点灵感','help','star')+seam()+
      '<p class="privacy">'+icon('key')+(p.modern?'封存前须和 AI 梳理自己的愿望。首次发送前请确认 AI 处理相关输入和问答。别写姓名、住址或联系方式。':'选择 AI 帮忙时，AI 会收到相关问答。别写真实姓名、住址或联系方式；自己写不会发送给模型。')+'</p>'+
      status(p)+phrases(p)+deadline(p))+
      actions(primary('ask','陪我想一想'),primary('hand','自己写'),secondary('finish','先试写一句'),secondary('keep','就用这句话')),h);
    if(p.busy)busy(screen);
    if(h.ask||p.busy)screen?.querySelector('.actions [data-j-act="hand"]')?.setAttribute('hidden','');
    return screen;
  };
  const questioning = (p,h) => {
    const free=!p.options.length || (p.selectedAnswer==null && !!p.input.trim());
    const screen=section('studio','04','questioning',
      bar('写下心愿',button('hand','自己写'))+
      paper('question',ornament('想清楚一点')+
      (p.previous?'<div class="previous"><small>'+e(p.echoLabel||'你刚才说')+'</small><p class="j-private-text">“'+clauses(p.previous)+'”</p></div>':'')+
      (isMusical(p.previous)||isMusical(p.question)?icon('music'):'')+
      '<h3 class="j-private-text">'+clauses(p.question)+'</h3>'+
      '<fieldset class="answers"><legend class="sr">选择或写下你的回答</legend>'+
      p.options.map((option,i)=>'<label><input type="radio" name="j-answer" value="'+i+'"'+(p.selectedAnswer===String(i)?' checked':'')+'><span>'+e(option)+'</span></label>').join('')+
      (p.options.length?button('other','写下其他答案','','pen'):'')+
      '<div class="j-other-answer"'+(free?'':' hidden')+'>'+lines('j-followup','我的回答','用自己的话说就好',p.input,2)+'</div></fieldset>'+
      status(p)+deadline(p)+phrases(p))+
      actions(primary('ask','继续'),secondary('finish','先试写一句'),secondary('restart','换件事，重新想')),h);
    screen?.querySelectorAll('input[name="j-answer"]').forEach(radio=>{
      radio.addEventListener('change',()=>{screen.querySelector('.j-other-answer').hidden=true;});
      if(p.busy)radio.disabled=true;
    });
    return p.busy?busy(screen):screen;
  };
  const ready = (p,h) => section('studio','05','ready',
    bar('最后读一遍',p.targets?.length?privateAnswers:locked)+paper('manuscript',
    ornament(p.isTrial?'AI 试写 · 尚未封存':'我想给未来留下一句')+
    '<h3>'+ (p.isTrial?'这句话，像你想说的吗？':'写下你想留下的愿望')+'</h3>'+
    lines('j-wish','愿望正文','只写你自己的意思',p.wish,3)+
    '<p class="j-unsaved" id="j-unsaved"'+(p.unsaved?'':' hidden')+'>这次修改尚未保存。也可以核对全文后直接封存。</p>'+
    '<div class="tools j-guide-tools">'+button('save','保存草稿','','pen')+button('tone','换一次语气','','turn')+'</div>'+
    seam()+thought(p.analysis)+status(p)+
    '<div class="closing"><p>'+icon('cali')+'<span>开封日</span><b>'+e(date(p.date))+'</b></p>'+
    button('audience', '<span>提前分享这一句</span><span>'+e(p.targets?.length ? p.targets.map(t=>t.target_name).join('、') : '未分享')+'</span>','','people','right')+'</div>'+
    '<p class="warning">'+icon('key')+'一旦封存，连自己也不能提前查看或修改。</p>'+
    deadline(p)+phrases(p))+
    actions(primary('seal',p.needsReply?'写回赠并核对':'确认并封存','key',''),secondary('feedback','还差一点'),secondary('history','回看刚才的问答'),secondary('restart','换件事，重新想')),h);
  const feedback = (p,h) => {
    const screen=section('studio','05','ready j-guide-feedback',
      bar('还差一点',p.targets?.length?privateAnswers:locked)+paper('manuscript',ornament('还没有封存')+
      (p.wish?'<div class="previous"><small>这次正文</small><p class="j-private-text">'+e(p.wish)+'</p></div>':'')+
      '<h3>哪里不像你想说的？</h3>'+
      lines('j-feedback','告诉我哪里不对','可以改意思，也可以只改几个字',p.input,3)+
      '<p class="privacy">'+icon('key')+'请 AI 继续时，AI 会收到当前正文和相关问答。你也可以直接改正文，不发送给模型。</p>'+
      status(p)+phrases(p)+deadline(p))+
      actions(primary('ask','继续想一想'),secondary('finish','再试写一句'),secondary('hand','直接改正文'),secondary('restart','换件事，重新想')),h);
    return p.busy?busy(screen):screen;
  };
  const paused = (p,h) => section('studio','30','additional stationery',
    bar('写下心愿')+paper('',
    ornament(h.retry||p.needsGuide?'暂时没能接上':'可以自己继续写')+'<h3>愿望仍未封存。</h3>'+
    (p.input?'<div class="message"><h4>你刚才写的'+icon('quill')+'</h4><p class="hand j-private-text">'+e(p.input)+'</p></div>':'')+
    status(p)+(p.needsGuide?'<div class="info">尚未完成梳理。请重试，或从原单求助。</div>':'<div class="info"><b>还可以直接手写</b><p>自己保存和确认不会把内容交给模型。</p></div>')+
    phrases(p)+deadline(p))+
    actions(primary('hand',p.hasDraft?'回到愿望草稿':'保留原文，自己写'),
      secondary('retry','稍后重试这一问'),secondary('reload','重新打开草稿核对'),
      p.input?.trim()?secondary('keep','把这句放进正文'):'',secondary('restart','换件事，重新想')),h);
  function sealed(p,h){
    const sealDays=Number.isSafeInteger(p.remaining_days_at_seal)?p.remaining_days_at_seal:null;
    const days=Number.isSafeInteger(p.remaining_days_now)?p.remaining_days_now:sealDays;
    const dateAtSeal=sealDays==null?null:new Date(Date.parse(p.unlock_date+'T00:00:00Z')-86400000*sealDays);
    const from=dateAtSeal && Number.isFinite(+dateAtSeal)?date(dateAtSeal.toISOString()):'';
    const reference=String(p.ticket_no||'');
    const number=reference.length>16?'<details class="j-ticket-number"><summary aria-label="查看完整纪念票编号">NO. '+e(reference.slice(0,4)+'…'+reference.slice(-8))+icon('right')+
      '</summary><label>完整纪念票编号<input type="text" value="'+e(reference)+'" readonly></label></details>':'<p>NO. '+e(reference)+'</p>';
    const screen=section('studio','06','keepsake',
      '<header class="bar">'+brand+mine+'</header>'+
      paper('ticket',ornament('愿望已封存')+'<h2>把今晚，留给未来。</h2>'+
      '<div class="gift-stage"><div class="orbit"></div>'+icon('star')+icon('star')+icon('floret')+
      '<div class="package" role="img" aria-label="系好酒红丝绒缎带的象牙白礼盒"></div></div>'+
      (days!=null?'<p class="countdown" title="开封日倒计时">还有 <strong>'+e(days)+'</strong> 天开封</p>':'')+
      '<div class="dates"><span>'+e(from)+'</span>'+icon('floret')+'<span>'+e(date(p.unlock_date))+'</span></div>'+
      '<div class="perforation"></div><div class="stub"><div><h3>时光存折 <span>封存纪念票</span></h3>'+
      number+'<small>请一定保存回访凭证，换机也用原微信扫码</small></div>'+
      '<span class="j-ticket-qr"><img src="'+e(p.ticketUrl)+'" width="160" height="205" alt="固定首页回访二维码"></span></div>')+
      '<p class="quiet">可在微信搜索并关注服务号「元漫科技」。'+
      (p.wxOnce?'微信提醒无需关注，需本人确认一次。':p.wxConfigured?'关注后需单独开启微信提醒。':'微信提醒暂未开放。')+'不关注也能免费开封。</p>'+
      '<div class="extras">'+button('wechat',p.wxOnce?'开封时微信提醒我':'查看微信提醒状态','','bell')+button('reminder',p.canCancelReminder?'取消短信提醒':'开封时发短信提醒我','','bell')+button('invite','送给朋友','','gift')+'</div>'+
      actions(primary('save','保存凭证','download',''),secondary('bless','请朋友留句祝福')),h);
    const full=screen?.querySelector('.j-ticket-number input');
    if(full)full.addEventListener('focus',()=>full.select());
    return screen;
  }
  const revisit = (w,h) => section('unlock','07','revisiting',
    bar('今天，开封',locked)+paper('revisit',dear(date(w.unlock_date).slice(0,4))+
    (w.sealed_at?'<div class="flight"><span>'+e(chinaDate(w.sealed_at).slice(0,4))+'</span>'+icon('plane')+'<span>'+e(date(w.unlock_date).slice(0,4))+'</span></div>':'')+
    '<p>'+e(anniversary(w)||'封存前')+'，你回答过这样一个问题。</p><h3 class="j-private-text">'+clauses(w.revisit_question)+'</h3>'+
    lines('revisit-ans','今天，你会怎么回答？','写下今天的答案','',2,500)+
    '<p class="quiet">'+icon('key')+'打开以后，再看那时的答案。</p>')+
    actions(primary('answer','拆开我的愿望','openletter',''),secondary('skip','跳过，直接开封')),h);
  function reveal(w,items,h){
    const notes=(items.product_version===2?[]:items.received_notes||[]).map(n=>
      '<aside class="note"><div>'+icon('openletter')+e(n.sender_display_name)+'的便笺<time>'+e(chinaDate(n.confirmed_at))+
      '</time></div><p class="j-private-text">'+e(n.body)+'</p>'+icon('heart')+'</aside>').join('');
    const history=w?.ai_analysis||w?.original_input||w?.qa_history?.length;
    // The score belongs to the original singing motif. Only use it when
    // the already-authorized sealed wish explicitly describes making music.
    const musicalMotif=w?.revisit_question&&/(?:唱歌|演唱|弹奏|演奏|作曲|唱(?:完|出|好).{0,12}(?:首歌|整首|歌曲))/u.test(w.final_wish||'');
    const compare=w?.revisit_question?seam()+
      '<section class="contrast"><h4 class="j-private-text">'+e(w.revisit_question)+'</h4><div class="then-now">'+
      '<div><b>'+e(chinaDate(w.sealed_at).slice(0,4))+'</b> 那时<p class="j-private-text">'+e(w.revisit_old_answer)+'</p></div>'+
      '<div><b>'+e(date(w.unlock_date).slice(0,4))+'</b> 现在<p class="j-private-text">'+e(w.revisit_new_answer||'（已跳过）')+'</p></div>'+
      '</div></section>':'';
    const inner=w?paper(w.revisit_question?'memory':'memory personal','<div class="cap">'+e(anniversary(w)||'从前')+'，我许下的愿望</div><h3 class="j-private-text">'+e(w.final_wish)+'</h3>'+
      (musicalMotif?'<i data-icon="music" aria-hidden="true"></i>':'')+
      (history?button('history','<span class="j-private-text">'+e(w.ai_analysis||'回看当年的想法')+'</span>','insight','','right'):'')+
      compare):'';
    const screen=section('unlock','08','revealed',bar(w?'愿望已开封':'如约见面',locked)+inner+notes+
      '<div class="j-unlock-extra"></div>'+
      actions(w?'<p>后来，这个愿望实现了吗？</p>':'',w?primary('outcome','记录结果','pen',''):'',secondary('restart','再许一个愿')),h);
    screen?.querySelector('.insight')?.setAttribute('aria-label',w?.ai_analysis?'查看当年的想法和简析':'查看当年的想法');
    return screen;
  }
  const modern=(key,legacy)=>(p,h)=>p.modern&&window.HopeFolioStudio?window.HopeFolioStudio[key](section,p,h):legacy(p,h);
  return {clear,opening:modern('opening',opening),questioning:modern('questioning',questioning),
    ready:modern('ready',ready),feedback:modern('feedback',feedback),paused:modern('paused',paused),sealed,revisit,reveal};
})();
