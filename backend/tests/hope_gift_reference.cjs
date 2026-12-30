'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const outside=[],errors=[],phone=[],orders=[];
const small=process.env.HOPE_GIFT_SMALL==='1',viewport=small?{width:320,height:568}:{width:390,height:693};
const confirmCopy=async(page,url,proof)=>{
  const modal=page.locator('#share-card-modal'),button=modal.locator('#btn-copy-card');
  const feedback=modal.locator('.toast');
  // Wait for the invitation's save hint to settle before measuring the button.
  if(await modal.locator('.hg-print').count())await modal.locator('.hg-save').waitFor();
  const before=await button.boundingBox();
  await button.tap();
  await feedback.filter({hasText:'邀请链接已复制'}).waitFor();
  assert.equal(await modal.locator('#share-copy-label').innerText(),'复制邀请链接');
  assert.equal(await modal.locator('#share-card-url').textContent(),'');
  assert(await modal.locator('#share-card-url').isHidden());
  assert.doesNotMatch(await modal.innerText(),/https?:\/\/|长按.*复制/);
  assert.deepEqual(await button.boundingBox(),before);
  assert(await feedback.evaluate(el=>{
    const card=el.closest('.hg-21'),rect=el.getBoundingClientRect();
    return rect.top>=card.querySelector('h2').getBoundingClientRect().bottom&&
      rect.bottom<=card.querySelector('#btn-copy-card').getBoundingClientRect().top;
  }),'copy feedback leaves the recipient and action visible');
  if(proof&&process.env.HOPE_VISUAL_DIR){
    await page.waitForTimeout(240); // Allow the native tap highlight to clear.
    await page.screenshot({path:process.env.HOPE_VISUAL_DIR+'/copy-'+proof+'.png'});
  }
  // Paste through Chrome's native shortcut. Never print a private link.
  await modal.locator('.hg-21').evaluate(el=>{
    const input=document.createElement('input');
    input.id='test-paste';input.style.opacity=0;input.style.position='fixed';
    el.append(input);input.focus({preventScroll:true});
    if(document.activeElement!==input)throw Error('paste target must be focused');
  });
  await page.keyboard.press('ControlOrMeta+v');
  await page.waitForFunction(()=>document.querySelector('#test-paste')?.value.length>0);
  assert(await page.locator('#test-paste').evaluate((el,expected)=>{
    const ok=el.value===expected;el.remove();return ok;
  },url),'pasted text matches only the active invitation');
};
const newP=async()=>{const q=await b.newPage({viewport,hasTouch:true,isMobile:true,reducedMotion:small?'reduce':'no-preference'});q.setDefaultTimeout(6000);
await q.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){outside.push(r.request().url());return r.abort()}return r.continue()});q.on('pageerror',e=>errors.push(e.message));q.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/sms/verify-code'))phone.push(1);if(r.method()==='POST'&&r.url().endsWith('/api/hope/orders'))orders.push(1)});return q;};
const shot=async(q,id)=>{await q.locator('[data-design="'+id+'"]:visible').first().waitFor();
 if(['18','24'].includes(id))assert(await q.locator('#sheet-fields textarea').evaluate(t=>parseFloat(getComputedStyle(t).fontSize)>=16),'short-width native input must be at least 16px');
 if(id==='26')assert(await q.locator('[data-design="26"]:visible').evaluate(el=>{
   const heading=el.querySelector('#sent-heading h2');
   const family=getComputedStyle(heading).fontFamily.split(',')[0].trim();
   const ink=[el.querySelector('#sent-heading'),...el.querySelectorAll('.ff-record h4,.ff-record .fb-status,.ff-record-action')].map(n=>n?.innerText||'').join('');
   return family==='XiSong' && [400,600].every(w=>document.fonts.check(w+' 20px '+family,ink));
 }),'the rendered invitation list font ranges are ready at first visibility');
 await q.evaluate(async()=>{await Promise.allSettled([...document.querySelectorAll('.hg-view')].flatMap(el=>el.getAnimations({subtree:true})).map(a=>a.finished));});
 await require('./hope_frozen_capture.cjs')(q);if(process.env.HOPE_VISUAL_DIR)await q.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+id+'-'+viewport.width+'x'+viewport.height+'.png'});assert(await q.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))};
const p=await newP(),arrivals=[],exports=[];p.on('request',r=>{const url=new URL(r.url());if(url.pathname.startsWith('/api/hope/cards/'))exports.push(url);});p.on('response',async r=>{if(r.request().method()==='POST'&&/\/seats\/\d+\/invite$/.test(r.url())&&r.ok())arrivals.push(await r.json())});
// Simulate the WeChat SDK callback at the native-share boundary, not a sent message.
await p.route('**/j/native-share.js',async route=>{
  const response=await route.fetch();
  const script=await response.text();
  await route.fulfill({response,body:script+`
    const bindFixture=window.HopeNativeShare;
    window.HopeNativeShare=options=>{
      const share=bindFixture(options);
      share.bind({updateAppMessageShareData(info){window.friendShare=info;}},()=>true);
      return share;
    };`});
});
await p.goto(origin+'/h5?mock_openid=author-gift');
await p.locator('#j-confirm:enabled').click();await p.locator('[data-scene=friends]').click();await p.locator('#j-plus').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
if(small)assert(await p.evaluate(()=>{delete Path2D.prototype.roundRect;return !Path2D.prototype.roundRect;}));
await p.locator('.folio-gift-link').click();await shot(p,'26');assert.match(await p.locator('#sent-heading').innerText(),/4\s*份/);
const name=small?'给一起长大的亲爱的好朋友啊'.slice(0,12):'阿宁',sender=small?'冬日里认真写信的老朋友啊'.slice(0,12):'小林',wish=small?'愿你一直有喜欢的生活。'.repeat(16).slice(0,120):'等你上台唱自己的歌，我坐第一排。';
const reply=small?wish:'和阿姨去看海时，记得请路人给你们拍张合照。', privateWish=small?'愿我有在舞台上唱歌的自由。'.repeat(50).slice(0,500):'明年，我想第一次站上舞台，唱自己的歌。';
await p.locator('#sent-heading .ff-main').click();await p.locator('#sheet-fields textarea').fill(wish);await shot(p,'18');await p.locator('#sheet-submit').click();
await p.locator('#sheet-fields input').nth(0).fill(name);await p.locator('#sheet-fields .hg-from textarea').fill(sender);await shot(p,'19');
assert.equal(await p.locator('#sheet-fields details').count(),0);
const memo='只给自己的私人备注';
assert.equal(await p.locator('#sheet-fields input').count(),1);
await p.locator('#sheet-submit').click();await shot(p,'20');
assert(!(await p.locator('#input-sheet').innerText()).includes(memo));
assert.equal(await p.locator('#sheet-submit').innerText(),'锁上祝福，生成邀请卡');
assert(await p.locator('.hg-autograph').evaluate(sign=>{
  const r=sign.getBoundingClientRect();
  return sign.contains(document.elementFromPoint(r.right-10,r.top+r.height/2));
}));
const body=p.locator('.hg-letter p');
if(small){
  assert(await body.evaluate(n=>{n.scrollTop=n.scrollHeight;return n.scrollTop>0&&n.scrollHeight-n.scrollTop<=n.clientHeight+1;}));
}else assert(await body.evaluate(n=>n.scrollHeight<=n.clientHeight+1));
await p.locator('#sheet-cancel').click();await p.locator('#input-sheet[data-design="19"]').waitFor();
assert.equal(await p.locator('.hg-from textarea').inputValue(),sender);
await p.locator('#sheet-cancel').click();await p.locator('#input-sheet[data-design="18"]').waitFor();
assert.equal(await p.locator('#sheet-fields textarea').inputValue(),wish);
await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="19"]').waitFor();
assert.equal(await p.locator('.hg-from textarea').inputValue(),sender);
assert.equal(await p.locator('#sheet-fields details input').count(),0);
await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="20"]').waitFor();
assert.equal(await p.locator('#sheet-title').innerText(),'写给'+name+'的祝福');
assert.equal(await p.locator('.hg-autograph').innerText(),'—— '+sender);
assert.equal(await p.locator('.hg-letter p').textContent(),wish);
assert.equal(await p.locator('.hg-proof,.hg-facts,.hg-terms,.hg-20 canvas,#sheet-note:visible').count(),0);
assert.equal(arrivals.length,0);
if(small){
  // The approval screen must remain editable if the create request is refused.
  const reject='**/api/hope/seats/*/invite';
  await p.route(reject,r=>r.fulfill({status:409,json:{detail:'未能确认制卡结果'}}),{times:1});
  await p.locator('#sheet-submit').click();
  await p.locator('#input-sheet[data-design="20"] #sheet-submit:enabled').waitFor();
  assert.equal(await p.locator('.hg-letter p').textContent(),wish);
  assert.equal(await p.locator('.hg-closing,#share-card-modal[open]').count(),0);
  assert.equal(arrivals.length,0);
}
await p.evaluate(()=>{
  window.sealTimings=[];
  window.uncoveredFrames=0;
  const checkTransition=()=>{
    if(document.querySelector('#share-card-modal[open]'))return;
    if(!document.querySelector('#input-sheet[open]'))window.uncoveredFrames++;
    requestAnimationFrame(checkTransition);
  };
  requestAnimationFrame(checkTransition);
  const animate=Element.prototype.animate;
  Element.prototype.animate=function(frames,options){
    if(this.closest('.hg-20.hg-closing'))window.sealTimings.push([this.className,options.delay,options.duration]);
    return animate.call(this,frames,options);
  };
});
await p.locator('#sheet-submit').click();await shot(p,'21');
const card=arrivals[0];assert(card?.invite_id);
assert.equal(await p.locator('.hg-21 h2').innerText(),'送给'+name+'的邀请卡');
assert.doesNotMatch(await p.locator('.hg-21').innerText(),/邀请 #/);
assert.equal(await p.locator('#share-card-modal .ff-sharing-help,.ff-private-notice').count(),0);
assert.equal(await p.locator('#share-copy-label').textContent(),'复制邀请链接');
assert(await p.locator('#share-card-wechat-tip').isHidden());
assert(await p.locator('#share-card-qr').evaluate(async i=>{await i.decode();return i.naturalWidth>0}));
assert(!(await p.locator('#share-card-modal').innerText()).includes(wish));
assert.equal(await p.evaluate(()=>window.uncoveredFrames),0,'keep the envelope visible until the invitation is ready');
assert.deepEqual(await p.evaluate(()=>window.sealTimings),small?[]:[
  ['hg-letter',0,500],['hg-lid',500,400],['hg-seal',0,1500]
]);
assert(await p.evaluate(url=>window.friendShare.link===url,card.share_url));
await p.evaluate(()=>window.friendShare.success());
await p.locator('.hg-21 #share-card-wechat-tip:visible').waitFor();
assert.match(await p.locator('#share-card-wechat-tip').innerText(),/发送给朋友/);
await p.context().grantPermissions(['clipboard-read','clipboard-write'],{origin});
assert(await p.evaluate(()=>isSecureContext&&!!navigator.clipboard?.writeText));
await confirmCopy(p,card.share_url,'created-'+viewport.width);
assert(await p.evaluate(async url=>(await navigator.clipboard.readText())===url,card.share_url));
if(!small)await p.locator('.hg-21 .toast').waitFor({state:'hidden'});
const print=p.locator('#share-card-modal .hg-print');
assert.equal(card.qr_png_url,'/api/hope/cards/invite/'+card.invite_id+'/qr.png');
assert.equal(card.share_url.split('/').at(-1),card.token);
assert.equal(exports.filter(u=>u.pathname===card.qr_png_url&&/^\?card=1&view=\d+$/.test(u.search)).length,1);
assert(exports.every(u=>!u.href.includes(card.token)&&!u.searchParams.has('token')));
const label=await print.getAttribute('aria-label');
assert(label.includes(name)&&label.includes(sender)&&label.includes('邀请 '+card.invite_id));
assert(!label.includes(wish)&&!label.includes(memo));
assert(!(await p.locator('#share-card-modal').innerText()).includes(memo));
const image=print.locator('img');
await image.waitFor();
const initialSource=await image.evaluate(el=>el.currentSrc);
assert.deepEqual(await image.evaluate(i=>{
  const c=document.createElement('canvas');c.width=i.naturalWidth;c.height=i.naturalHeight;
  const ctx=c.getContext('2d');ctx.drawImage(i,0,0);
  return [i.naturalWidth,i.naturalHeight,ctx.getImageData(0,0,1,1).data[3],ctx.getImageData(50,50,1,1).data[3],
    getComputedStyle(i).pointerEvents,getComputedStyle(i).touchAction,i.closest('a')===null,
    i===document.querySelector('#share-card-qr'),i.currentSrc===new URL(i.src,location.origin).href];
}),[1050,1380,0,255,'auto','auto',true,true,true]);
const saveImage=async()=>{
  const url=await image.evaluate(el=>el.currentSrc);
  const source=new URL(url);
  assert.equal(source.origin+source.pathname,origin+card.qr_png_url);
  assert.match(source.search,/^\?card=1&view=\d+$/);
  // The native viewer can request this exact PNG again in the sender's session.
  const response=await p.request.get(url);
  assert(response.ok()&&response.headers()['content-type']==='image/png');
  assert.match(response.headers()['cache-control'],/no-store/);
  return response.body();
};
const master=await saveImage();
assert.equal(master.toString('hex',0,8),'89504e470d0a1a0a');
assert.equal(await print.locator('canvas,a[download]').count(),0);
if(process.env.HOPE_VISUAL_DIR){
  const output=process.env.HOPE_VISUAL_DIR+'/invite-original-'+viewport.width;
  require('node:fs').writeFileSync(output+'.png',master);
  require('node:fs').writeFileSync(output+'.sha256',require('node:crypto').createHash('sha256').update(card.share_url).digest('hex'));
}
// Exercise the photograph and the QR area itself, including the animated sleeve.
const point=await image.evaluate(el=>{
  const r=el.getBoundingClientRect(),scale=Math.min(r.width/el.naturalWidth,r.height/el.naturalHeight);
  const x=r.left+r.width/2+(360-el.naturalWidth/2)*scale,y=r.top+r.height/2+(1206-el.naturalHeight/2)*scale;
  if(document.elementFromPoint(x,y)!==el||document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)!==el)
    throw Error('invitation is obscured');
  window.menuEvents=[];
  for(const kind of ['touchstart','touchend','contextmenu'])document.addEventListener(kind,event=>{
    if(event.target===el)window.menuEvents.push(event);
  },{capture:true,passive:true});
  return {x,y};
});
const input=await p.context().newCDPSession(p);
await input.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]});
await p.waitForTimeout(850);
await input.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
await input.detach();
// Headless Chrome on macOS does not pop a native menu on emulated touch.
// Independently test Chrome's context-menu gesture at the same point.
await p.mouse.click(point.x,point.y,{button:'right'});
assert(await p.evaluate(()=>['touchstart','touchend','contextmenu'].every(kind=>
  window.menuEvents.some(e=>e.type===kind))&&window.menuEvents.every(e=>!e.defaultPrevented)));
assert(await image.isVisible());
if(!small){
  // Resolve the receipt after closing and reopening the very same card.
  await p.evaluate(()=>{
    const native=navigator.clipboard;
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
      writeText(text){
        window.inCopyGesture=navigator.userActivation.isActive;
        const gate=new Promise(resolve=>{window.releaseCopy=resolve;});
        return native.writeText(text).then(()=>gate);
      }
    }});
  });
  await p.locator('#btn-copy-card').tap();
  assert(await p.evaluate(()=>window.inCopyGesture));
  assert(await p.locator('.hg-21 .toast').isHidden());
}
await p.locator('#btn-close-card').click();
assert.equal(await p.locator('#share-card-modal .hg-print').count(),0);
assert(await p.evaluate(()=>window.friendShare.link===location.origin+'/h5/share'));
await p.getByRole('button',{name:/查看邀请卡/}).click();
await image.waitFor();
if(!small){
  await p.evaluate(()=>{delete navigator.clipboard;window.releaseCopy();});
  await p.evaluate(()=>new Promise(requestAnimationFrame));
}
assert(await p.locator('.hg-21 .toast').isHidden());
await confirmCopy(p,card.share_url,'reopened-'+viewport.width);
assert.notEqual(await image.evaluate(el=>el.currentSrc),initialSource);
assert.equal(exports.filter(url=>url.pathname===card.qr_png_url).length,2);
assert((await saveImage()).equals(master),'reopened card saves the original PNG');
await p.locator('#btn-close-card').click();
if(!small){
  const desktop=await b.newPage({viewport:{width:900,height:800},reducedMotion:'reduce'});
  desktop.setDefaultTimeout(6000);
  await desktop.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
  await desktop.goto(origin+'/h5?mock_openid=author-gift');
  await desktop.getByRole('button',{name:'送礼物给朋友',exact:true}).click();
  await desktop.getByRole('button',{name:/查看邀请卡/}).click();
  const download=desktop.waitForEvent('download');
  await desktop.locator('.hg-21 a.hg-print[download] img').click();
  assert(require('node:fs').readFileSync(await (await download).path()).equals(master));
  await desktop.close();
  await p.bringToFront();
}
if(!small){
  // Chromium treats 127.0.0.1 as secure. Replay the same local GETs under
  // a non-secure HTTP origin so the browser itself omits navigator.clipboard.
  const preview='http://gift-preview.invalid';
  const lan=await b.newPage({viewport,isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  lan.setDefaultTimeout(6500);
  lan.on('pageerror',error=>errors.push(error.message));
  await lan.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.origin!==preview||request.method()!=='GET')return route.abort();
    const response=await p.request.get(origin+url.pathname+url.search,{maxRedirects:0});
    await route.fulfill({response});
  });
  await lan.goto(preview+'/h5/app?view=home');
  assert(await lan.evaluate(()=>!isSecureContext&&!navigator.clipboard));
  await lan.getByRole('button',{name:'送礼物给朋友',exact:true}).click();
  await lan.getByRole('button',{name:/查看邀请卡/}).click();
  await lan.locator('.hg-21 .hg-print img').waitFor();
  const expected=preview+new URL(card.share_url).pathname;
  // Require the selection that a WebView needs to start its native copy.
  // The command, copy event and subsequent paste are the browser's own.
  await lan.evaluate(url=>{
    const native=document.execCommand.bind(document);
    document.execCommand=command=>{
      const node=document.activeElement;
      if(command!=='copy'||!node.matches('#share-card-modal[open] .hg-21 textarea[readonly]')||
          !navigator.userActivation.isActive||node.value!==url||
          node.selectionStart!==0||node.selectionEnd!==url.length||
          !node.getClientRects().length||getComputedStyle(node).opacity!=='0')return false;
      return native(command);
    };
  },expected);
  await confirmCopy(lan,expected,'http');
  assert.equal(await lan.locator('#share-card-modal textarea').count(),0);
  await lan.evaluate(()=>window.addEventListener('copy',e=>e.preventDefault(),{once:true}));
  await lan.locator('#btn-copy-card').tap();
  await lan.locator('.hg-21 .toast').filter({hasText:'复制失败，请重试'}).waitFor();
  assert.equal(await lan.locator('#share-card-modal textarea').count(),0);
  // A WebView may claim support yet dispatch no copy event.
  await lan.evaluate(()=>{document.execCommand=()=>true;});
  await lan.locator('#btn-copy-card').tap();
  await lan.locator('.hg-21 .toast').filter({hasText:'复制失败，请重试'}).waitFor();
  assert.doesNotMatch(await lan.locator('.hg-21').innerText(),/https?:\/\/|长按.*复制|已复制/);
  if(process.env.HOPE_VISUAL_DIR){
    await lan.waitForTimeout(240);
    await lan.screenshot({path:process.env.HOPE_VISUAL_DIR+'/copy-http-failure.png'});
  }
  await lan.close();
  await p.bringToFront();
}
if(small){
  let interrupted=0;
  await p.route(url=>url.pathname===card.qr_png_url&&url.searchParams.get('card')==='1',r=>{
    interrupted++;return r.abort('failed');
  },{times:1});
  await p.getByRole('button',{name:/查看邀请卡/}).click();
  await p.locator('#share-card-modal[open]').waitFor();
  assert.equal(interrupted,1,'the invitation is requested again after closing its previous view');
  await p.locator('#share-card-modal .hg-fallback').waitFor();
  if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/21-no-image.png'});
  assert.match(await p.locator('.hg-21').innerText(),/单独发给对方|私发给对方/);
  assert.equal(await p.locator('#share-card-modal canvas,#share-card-modal a[download]').count(),0);
  await p.evaluate(()=>{
    window.deniedFallbacks=0;
    document.execCommand=()=>{window.deniedFallbacks++;return false;};
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
      writeText:async()=>{throw new DOMException('denied','NotAllowedError');}
    }});
  });
  await p.locator('#btn-copy-card').click();
  await p.locator('.hg-21 .toast').filter({hasText:'复制失败，请重试'}).waitFor();
  assert.equal(await p.locator('#share-copy-label').innerText(),'复制邀请链接');
  assert(await p.locator('#share-card-url').isHidden());
  assert.doesNotMatch(await p.locator('.hg-21').innerText(),/https?:\/\/|长按.*复制|已复制/);
  if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/copy-denied.png'});
  assert.equal(await p.evaluate(()=>window.deniedFallbacks),0);
  await p.evaluate(()=>{delete document.execCommand;delete navigator.clipboard;});
  await confirmCopy(p,card.share_url,'retry');
  await p.locator('#btn-close-card').click();
}
assert.equal(await p.locator('.ui-record-menu').count(),0);
await p.locator('.invite-row-link').first().waitFor();
// No withdraw action on issued cards.
// A separate unused invitation is still pending when the claim window closes.
await p.locator('#sent-heading .ff-main').click();await p.locator('#sheet-fields textarea').fill('祝你平安');await p.locator('#sheet-submit').click();
await p.locator('#sheet-fields input').nth(0).fill('妈妈');await p.locator('#sheet-fields .hg-from textarea').fill('阿宁');await p.locator('#sheet-submit').click();
await p.locator('#sheet-submit').click();await p.locator('#share-card-modal [data-design="21"]').waitFor();
await require('./hope_frozen_capture.cjs')(p);
await p.locator('.hg-21 .hg-print img').waitFor();
assert(await p.locator('.hg-21').evaluate(el=>{
  const card=el.querySelector('.hg-print img').getBoundingClientRect();
  const button=el.querySelector('#btn-copy-card').getBoundingClientRect();
  const save=el.querySelector('.hg-save').getBoundingClientRect();
  return card.bottom<=button.top+1&&button.bottom<=save.top+1&&save.bottom<=innerHeight+1;
}));
if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/21-normal.png'});
require('node:fs').writeFileSync(process.env.HOPE_UNUSED_INVITE,arrivals[1].share_url);await p.locator('#btn-close-card').click();
const pendingMom=p.locator('.ff-record').filter({has:p.getByRole('heading',{name:'妈妈',exact:true})});
assert.equal(await pendingMom.locator('.invite-row-link').count(),1);
const q=await newP(),link=new URL(card.share_url);link.searchParams.set('mock_openid','receiver-gift');await q.goto(link.href);await shot(q,'22');assert(!(await q.locator('body').innerText()).includes(wish));assert.equal(orders.length,1);
await q.getByRole('button',{name:'立即领取'}).click();await q.locator('#j-idea').waitFor();
await q.locator('#j-idea').fill('我想换工作，把想做的事找回来');await q.locator('[data-j-act=ask]:visible').click();
await q.locator('.ws-option').first().click();
await q.getByRole('heading',{name:'为了实现这个愿望，有没有哪样东西是你绝对不愿意牺牲的？',exact:true}).waitFor();
await q.locator('.ws-option').nth(1).click();
await q.getByRole('heading',{name:/关于想法 3/}).waitFor();
await q.locator('[data-j-act=hand]').tap();await q.locator('#j-wish').waitFor();await q.locator('#j-wish').fill(privateWish);await q.locator('[data-j-act=seal]:visible').click();
assert.equal(await q.locator('#sheet-fields input').inputValue(),name);
await q.locator('#sheet-fields textarea').fill(reply);await q.locator('#sheet-fields input').fill(name);await shot(q,'24');await q.locator('#sheet-submit').click();await shot(q,'25');
assert.equal(await q.locator('.hg-pair h3').nth(1).textContent(),'写给'+sender);
const jump=q.locator('.hg-jump');
assert.equal(await jump.isVisible(),small);
if(small){
  await jump.tap();
  assert.equal(await jump.isVisible(),false);
  assert(await q.locator('.hg-pair').evaluate(pair=>{
    const heading=pair.querySelector('section:last-child h3');
    const frame=pair.getBoundingClientRect(),title=heading.getBoundingClientRect();
    return pair.scrollTop>0&&title.top>=frame.top&&title.bottom<=frame.bottom&&document.activeElement===heading;
  }));
  if(process.env.HOPE_VISUAL_DIR)await q.screenshot({path:process.env.HOPE_VISUAL_DIR+'/25-reply-320x568.png'});
  await q.locator('.hg-pair').evaluate(pair=>{pair.scrollTop=0;});
  await jump.waitFor();await jump.tap();
}
await q.getByRole('button',{name:'修改祝福'}).click();
assert.equal(await q.locator('#sheet-fields input').inputValue(),name);assert.equal(await q.locator('#sheet-fields textarea').inputValue(),reply);await q.locator('#sheet-submit').click();
await q.locator('[data-design="25"]:visible').waitFor();await q.getByRole('button',{name:'修改愿望'}).click();await q.locator('#j-wish').waitFor();await q.locator('[data-j-act=seal]:visible').click();await q.locator('[data-design="24"]:visible').waitFor();assert.equal(await q.locator('#sheet-fields input').inputValue(),name);await q.locator('#sheet-submit').click();await q.locator('[data-design="25"]:visible').waitFor();
await q.locator('#sheet-submit').click();await q.locator('#j-studio-screen[data-design="15"]').waitFor();await p.goto(origin+'/h5/app?view=home');const nav=p.locator('[data-design="27"]').getByRole('button',{name:/^(邀请记录|送礼物给朋友)$/}).first();if(!await nav.isVisible()){const extra=p.getByText('更多操作',{exact:true});if(await extra.isVisible())await extra.click();}await nav.click();await shot(p,'26');assert.equal(await p.locator('.ff-record[data-claimed=true]').getByRole('button',{name:'撤回邀请'}).count(),0);assert.match(await p.locator('#sent-heading').innerText(),/2\s*份/);if(!small){
  // In the frozen mixed-seat state both actual displayed Chinese names use
  // the same real embedded face/weight, not merely the same CSS declaration.
  const cdp=await p.context().newCDPSession(p);
  await cdp.send('DOM.enable');await cdp.send('CSS.enable');
  const {root}=await cdp.send('DOM.getDocument');
  const picked=[];
  for(const status of ['true','false']){
    const selector='.ff-record[data-available="false"][data-claimed="'+status+'"] h4';
    const {nodeId}=await cdp.send('DOM.querySelector',{nodeId:root.nodeId,selector});
    const {fonts}=await cdp.send('CSS.getPlatformFontsForNode',{nodeId});
    assert(fonts.length>0&&fonts.every(f=>f.isCustomFont&&f.familyName.startsWith('Hope Folio')&&f.glyphCount>0),JSON.stringify(fonts));
    picked.push(fonts.map(f=>f.postScriptName).sort().join('/'));
  }
  assert.equal(picked[0],picked[1],JSON.stringify(picked));
  if(process.env.HOPE_VISUAL_DIR)require('node:fs').writeFileSync(process.env.HOPE_VISUAL_DIR+'/26-actual-type.json',JSON.stringify(picked));
  await cdp.detach();
}
await p.getByRole('button',{name:'写祝福，送礼物'}).click();
await p.locator('#sheet-fields textarea').fill('撤回前的祝福');
await p.locator('#sheet-submit').click();
// The two pending invitations have matching names, signatures and dates.
await p.locator('.hg-who input').fill('妈妈');await p.locator('.hg-from textarea').fill('阿宁');
await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="20"]').waitFor();
await p.locator('#sheet-submit').click();await p.locator('#share-card-modal [data-design="21"]').waitFor();
if(process.env.HOPE_VISUAL_DIR){
  await p.locator('.hg-21 .hg-print img').waitFor();
  await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/21-same-'+viewport.width+'.png'});
}
await p.locator('.hg-21').getByText('邀请 #'+arrivals[2].invite_id,{exact:true}).waitFor();
await p.locator('#btn-close-card').click();
const same=p.locator('.ff-record').filter({has:p.getByRole('heading',{name:'妈妈',exact:true})});
assert.equal(await same.count(),2);
assert.match(await p.locator('#sent-heading').innerText(),/1\s*份/);
for(const invitation of arrivals.slice(1)){
  const reference='邀请 #'+invitation.invite_id;
  await same.filter({hasText:reference}).locator('.invite-row-link').click();
  await p.locator('.hg-21').getByText(reference,{exact:true}).waitFor();
  await confirmCopy(p,invitation.share_url);
  await p.locator('#btn-close-card').click();
}
assert.equal(arrivals.length,3);
assert.equal(await same.count(),2);
assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1;});
