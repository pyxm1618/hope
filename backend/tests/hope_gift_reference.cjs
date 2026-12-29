'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const outside=[],errors=[],phone=[],orders=[];
const small=process.env.HOPE_GIFT_SMALL==='1',viewport=small?{width:320,height:568}:{width:390,height:693};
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
await p.goto(origin+'/h5?mock_openid=author-gift');await p.locator('#view-home').waitFor();await p.goto(origin+'/h5/app?view=checkout');
await p.locator('#j-confirm:enabled').click();await p.locator('[data-scene=choose]').click();await p.locator('#j-plus').click();await p.locator('#j-plus').click();await p.locator('#j-plus').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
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
assert(await p.locator('.hg-proof canvas').isVisible());
await p.locator('#sheet-cancel').click();await p.locator('#input-sheet[data-design="19"]').waitFor();
assert.equal(await p.locator('.hg-from textarea').inputValue(),sender);
await p.locator('#sheet-cancel').click();await p.locator('#input-sheet[data-design="18"]').waitFor();
assert.equal(await p.locator('#sheet-fields textarea').inputValue(),wish);
await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="19"]').waitFor();
assert.equal(await p.locator('.hg-from textarea').inputValue(),sender);
assert.equal(await p.locator('#sheet-fields details input').count(),0);
await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="20"]').waitFor();
assert.match(await p.locator('.ff-upper').innerText(),new RegExp(name));assert.equal(arrivals.length,0);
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
await p.locator('#sheet-submit').click();await shot(p,'21');assert.match(await p.locator('.ff-private-notice').innerText(),/请只私发给对方，不要发到群里。\s*第一个符合条件并确认收下的人，会收到这份礼物。/);await p.getByText('怎么私发邀请卡',{exact:true}).click();assert(await p.getByText(/粘贴并发送/).isVisible());await p.getByText('怎么私发邀请卡',{exact:true}).click();assert.equal(await p.locator('#share-copy-label').textContent(),'复制邀请链接');const card=arrivals[0];assert(card?.invite_id);assert.equal(await p.locator('#share-card-qr').evaluate(async i=>{await i.decode();return i.naturalWidth>0}),true);assert(!(await p.locator('#share-card-modal').innerText()).includes(wish));
const print=p.locator('#share-card-modal .hg-print');
assert.equal(card.qr_png_url,'/api/hope/cards/invite/'+card.invite_id+'/qr.png');
assert.equal(card.share_url.split('/').at(-1),card.token);
assert(exports.some(u=>u.pathname===card.qr_png_url&&u.search==='?compact=1'));
assert(exports.every(u=>!u.href.includes(card.token)&&!u.searchParams.has('token')));
const label=await print.getAttribute('aria-label');
assert(label.includes(name)&&label.includes(sender)&&label.includes('邀请 '+card.invite_id));
assert(!label.includes(wish)&&!label.includes(memo));
assert(!(await p.locator('#share-card-modal').innerText()).includes(memo));
assert.deepEqual(await print.locator('canvas').evaluate(c=>{
  const ctx=c.getContext('2d');
  return [ctx.getImageData(0,0,1,1).data[3],ctx.getImageData(50,50,1,1).data[3]];
}),[0,255]);
const master=await print.locator('canvas').evaluate(c=>c.toDataURL().split(',')[1]);
const download=p.waitForEvent('download');
await p.locator('.hg-save[href]').click();
const file=await download;
assert(require('node:fs').readFileSync(await file.path()).equals(Buffer.from(master,'base64')),'private card saves the displayed PNG');
await p.locator('#btn-close-card').click();
assert.equal(await p.locator('#share-card-modal canvas').count(),0);
await p.getByRole('button',{name:'查看邀请卡',exact:true}).click();
await print.locator('canvas').waitFor();
assert(await print.locator('canvas').evaluate((c,original)=>c.toDataURL().split(',')[1]===original,master),'reopened card matches the original');
await p.locator('#btn-close-card').click();
if(small){
  await p.route('**/api/hope/cards/invite/*/qr.png?compact=1',r=>r.abort(),{times:1});
  await p.getByRole('button',{name:'查看邀请卡',exact:true}).click();
  await p.locator('#share-card-modal .hg-fallback').waitFor();
  assert.equal(await p.locator('#share-card-modal canvas,#share-card-modal a[download]').count(),0);
  await p.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:{writeText:async()=>{throw Error('denied');}}}));
  await p.locator('#btn-copy-card').click();
  await p.locator('#share-card-url').waitFor();
  assert(await p.locator('#share-card-url').evaluate((n,url)=>n.textContent===url,card.share_url));
  await p.locator('#btn-close-card').click();
}
await p.locator('.ui-record-menu summary').click();await p.getByRole('button',{name:'撤回邀请',exact:true}).click();
await p.locator('#input-sheet[data-design="40"]').waitFor();
assert((await p.locator('#sheet-title').textContent()).includes(name));
assert.equal(await p.locator('#sheet-cancel').textContent(),'保留邀请');
await p.locator('#sheet-cancel').click();
// A separate unused invitation is still pending when the 72 hour window closes.
await p.locator('#sent-heading .ff-main').click();await p.locator('#sheet-fields textarea').fill('祝你平安');await p.locator('#sheet-submit').click();
await p.locator('#sheet-fields input').nth(0).fill('妈妈');await p.locator('#sheet-fields .hg-from textarea').fill('阿宁');await p.locator('#sheet-submit').click();
await p.locator('#sheet-submit').click();await p.locator('#share-card-modal [data-design="21"]').waitFor();
await require('./hope_frozen_capture.cjs')(p);
const screenOrder=await p.evaluate(()=>{const el=document.querySelector('#share-card-modal [data-design="21"]'),tip=el.querySelector('.ff-sharing-help'),go=el.querySelector('#btn-copy-card');return {tip:tip.getBoundingClientRect().bottom,top:go.getBoundingClientRect().top,bottom:go.getBoundingClientRect().bottom,screen:innerHeight};});assert(screenOrder.tip<=screenOrder.top+1);if(!small)assert(screenOrder.bottom<=screenOrder.screen+1,JSON.stringify(screenOrder));else await p.locator('#btn-copy-card').scrollIntoViewIfNeeded();
if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/21-normal.png'});
require('node:fs').writeFileSync(process.env.HOPE_UNUSED_INVITE,arrivals[1].share_url);await p.locator('#btn-close-card').click();
const pendingMom=p.locator('.ff-record').filter({has:p.getByRole('heading',{name:'妈妈',exact:true})});
await pendingMom.locator('.ui-record-menu summary').click();await pendingMom.getByRole('button',{name:'撤回邀请',exact:true}).click();await shot(p,'40');await p.locator('#sheet-cancel').click();
const q=await newP(),link=new URL(card.share_url);link.searchParams.set('mock_openid','receiver-gift');await q.goto(link.href);await shot(q,'22');assert(!(await q.locator('body').innerText()).includes(wish));assert.equal(orders.length,1);
await q.getByRole('button',{name:'立即领取'}).click();await shot(q,'23');
assert.equal(await q.locator('#sheet-fields input').inputValue(),name);
await q.locator('#sheet-cancel').click();
await q.getByRole('button',{name:'立即领取'}).click();
await q.locator('#sheet-fields input').fill('宁宁');
await q.locator('#sheet-submit').click();await q.locator('#j-idea').waitFor();
await q.locator('#j-idea').fill('我想换工作，把想做的事找回来');await q.locator('[data-j-act=ask]:visible').click();await q.getByRole('button',{name:'确认许愿',exact:true}).waitFor();await q.locator('[data-j-act=ask]:visible').click();
await q.locator('[name=j-answer]').first().check();await q.locator('[data-j-act=ask]:visible').click();
await q.getByRole('heading',{name:'为了实现这个愿望，有没有哪样东西是你绝对不愿意牺牲的？',exact:true}).waitFor();
await q.locator('[name=j-answer]').nth(1).check();await q.locator('[data-j-act=ask]:visible').click();await q.locator('#j-wish').waitFor();await q.locator('#j-wish').fill(privateWish);await q.locator('[data-j-act=seal]:visible').click();
assert.equal(await q.locator('#sheet-fields input').inputValue(),'宁宁');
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
await q.locator('#sheet-submit').click();await q.locator('#j-studio-screen[data-design="15"]').waitFor();await p.goto(origin+'/h5/app?view=home');const nav=p.locator('[data-design="27"]').getByRole('button',{name:/^(我的邀请|历史邀请|送礼物给朋友)$/}).first();if(!await nav.isVisible()){const extra=p.getByText('更多操作',{exact:true});if(await extra.isVisible())await extra.click();}await nav.click();await shot(p,'26');assert.equal(await p.locator('.ff-record[data-claimed=true]').getByRole('button',{name:'撤回邀请'}).count(),0);assert.match(await p.locator('#sent-heading').innerText(),/2\s*份/);if(!small){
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
await p.locator('.hg-who input').fill('妈妈');await p.locator('.hg-from textarea').fill('小林');
await p.locator('#sheet-submit').click();await p.locator('#input-sheet[data-design="20"]').waitFor();
await p.locator('#sheet-submit').click();await p.locator('#share-card-modal [data-design="21"]').waitFor();
await p.locator('#btn-close-card').click();
const same=p.locator('.ff-record').filter({has:p.getByRole('heading',{name:'妈妈',exact:true})});
assert.equal(await same.count(),2);
assert.match(await p.locator('#sent-heading').innerText(),/1\s*份/);
const pending=same.filter({hasText:'邀请 #'+arrivals[2].invite_id});
await pending.locator('.ui-record-menu summary').click();await pending.getByRole('button',{name:'撤回邀请'}).click();
await p.locator('#input-sheet[data-design="40"]').waitFor();
assert((await p.locator('#input-sheet').innerText()).includes('邀请 #'+arrivals[2].invite_id));
const refreshed=p.waitForResponse(r=>r.url().endsWith('/sent')&&r.ok());
await p.locator('#sheet-submit').click();await refreshed;
await p.locator('#sent-heading .ff-main').waitFor();
assert.match(await p.locator('#sent-heading').innerText(),/2\s*份/);
assert.equal(await same.count(),1);
assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1;});
