'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const outside=[],errors=[],phone=[],orders=[];
const small=process.env.HOPE_GIFT_SMALL==='1',viewport=small?{width:320,height:568}:{width:390,height:693};
const newP=async()=>{const q=await b.newPage({viewport,hasTouch:true,isMobile:true,reducedMotion:'reduce'});q.setDefaultTimeout(6000);
await q.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){outside.push(r.request().url());return r.abort()}return r.continue()});q.on('pageerror',e=>errors.push(e.message));q.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/sms/verify-code'))phone.push(1);if(r.method()==='POST'&&r.url().endsWith('/api/hope/orders'))orders.push(1)});return q;};
const shot=async(q,id)=>{await q.locator('[data-design="'+id+'"]:visible').first().waitFor();
 if(['18','24'].includes(id))assert(await q.locator('#sheet-fields textarea').evaluate(t=>parseFloat(getComputedStyle(t).fontSize)>=16),'short-width native input must be at least 16px');
 if(id==='26')assert(await q.locator('[data-design="26"]:visible').evaluate(el=>{const ink=[el.querySelector('#sent-heading'),...el.querySelectorAll('.ff-record h4,.ff-record .fb-status,.ff-record-action')].map(n=>n?.innerText||'').join('');return [400,600].every(w=>document.fonts.check(w+' 20px "Hope Folio Serif"',ink));}),'the rendered invitation list font ranges are ready at first visibility');
 await require('./hope_frozen_capture.cjs')(q);if(process.env.HOPE_VISUAL_DIR)await q.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+id+'-'+viewport.width+'x'+viewport.height+'.png'});assert(await q.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))};
const p=await newP(),arrivals=[];p.on('response',async r=>{if(r.request().method()==='POST'&&/\/seats\/\d+\/invite$/.test(r.url())&&r.ok())arrivals.push(await r.json())});
await p.goto(origin+'/h5?mock_openid=author-gift');await p.locator('#view-home').waitFor();await p.goto(origin+'/h5/app?view=checkout');
await p.locator('#j-confirm:enabled').click();await p.locator('[data-scene=choose]').click();await p.locator('#j-plus').click();await p.locator('#j-plus').click();await p.locator('#j-plus').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
await p.locator('.folio-gift-link').click();await shot(p,'26');assert.match(await p.locator('#sent-heading').innerText(),/4\s*份/);
const name=small?'给一起长大的亲爱的好朋友啊'.slice(0,12):'阿宁',sender=small?'冬日里认真写信的老朋友啊'.slice(0,12):'小林',wish=small?'愿你一直有喜欢的生活。'.repeat(16).slice(0,120):'等你上台唱自己的歌，我坐第一排。';
const reply=small?wish:'和阿姨去看海时，记得请路人给你们拍张合照。', privateWish=small?'愿我有在舞台上唱歌的自由。'.repeat(50).slice(0,500):'明年，我想第一次站上舞台，唱自己的歌。';
await p.locator('#sent-heading .ff-main').click();await p.locator('#sheet-fields textarea').fill(wish);await shot(p,'18');await p.locator('#sheet-submit').click();
await p.locator('#sheet-fields input').nth(0).fill(name);await p.locator('#sheet-fields input').nth(1).fill(sender);await shot(p,'19');await p.locator('#sheet-submit').click();await shot(p,'20');
assert.match(await p.locator('.ff-upper').innerText(),new RegExp(name));assert.equal(arrivals.length,0);
await p.locator('#sheet-submit').click();await shot(p,'21');assert.match(await p.locator('.ff-private-notice').innerText(),/请只私发给对方，不要发到群里。\s*第一个符合条件并确认收下的人，会收到这份礼物。/);await p.getByText('怎么私发邀请卡',{exact:true}).click();assert(await p.getByText(/粘贴并发送/).isVisible());await p.getByText('怎么私发邀请卡',{exact:true}).click();assert.equal(await p.locator('#share-copy-label').textContent(),'复制邀请链接');const card=arrivals[0];assert(card?.invite_id);assert(!card.qr_png_url.includes(card.token));assert.match(card.qr_png_url,/\/cards\/invite\/\d+\/qr\.png/);assert.equal(await p.locator('#share-card-qr').evaluate(async i=>{await i.decode();return i.naturalWidth>0}),true);assert(!(await p.locator('#share-card-modal').innerText()).includes(wish));
await p.locator('#btn-close-card').click();await p.getByRole('button',{name:'撤回邀请',exact:true}).click();await p.locator('#sheet-cancel').click();
// A separate unused invitation is still pending when the 72 hour window closes.
await p.locator('#sent-heading .ff-main').click();await p.locator('#sheet-fields textarea').fill('祝你平安');await p.locator('#sheet-submit').click();
await p.locator('#sheet-fields input').nth(0).fill('妈妈');await p.locator('#sheet-fields input').nth(1).fill('阿宁');await p.locator('#sheet-submit').click();
await p.locator('#sheet-submit').click();await p.locator('#share-card-modal [data-design="21"]').waitFor();
await require('./hope_frozen_capture.cjs')(p);
const screenOrder=await p.evaluate(()=>{const el=document.querySelector('#share-card-modal [data-design="21"]'),tip=el.querySelector('.ff-sharing-help'),go=el.querySelector('#btn-copy-card');return {tip:tip.getBoundingClientRect().bottom,top:go.getBoundingClientRect().top,bottom:go.getBoundingClientRect().bottom,screen:innerHeight};});assert(screenOrder.tip<=screenOrder.top+1);if(!small)assert(screenOrder.bottom<=screenOrder.screen+1,JSON.stringify(screenOrder));else await p.locator('#btn-copy-card').scrollIntoViewIfNeeded();
if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/21-normal.png'});
require('node:fs').writeFileSync(process.env.HOPE_UNUSED_INVITE,arrivals[1].share_url);await p.locator('#btn-close-card').click();
const pendingMom=p.locator('.ff-record').filter({has:p.getByRole('heading',{name:'妈妈',exact:true})});
await pendingMom.getByRole('button',{name:'撤回邀请',exact:true}).click();await shot(p,'40');await p.locator('#sheet-cancel').click();
const q=await newP(),link=new URL(card.share_url);link.searchParams.set('mock_openid','receiver-gift');await q.goto(link.href);await shot(q,'22');assert(!(await q.locator('body').innerText()).includes(wish));assert.equal(orders.length,1);
await q.getByRole('button',{name:'看看怎么领取'}).click();await shot(q,'23');await q.locator('#sheet-submit').click();await q.locator('#j-idea').waitFor();
await q.locator('#j-idea').fill('我想换工作，把想做的事找回来');await q.locator('#folio-consent').check();await q.locator('[data-j-act=ask]:visible').click();
await q.locator('[name=j-answer]').first().check();await q.locator('[data-j-act=ask]:visible').click();
await q.getByRole('heading',{name:'为了实现这个愿望，有没有哪样东西是你绝对不愿意牺牲的？',exact:true}).waitFor();
await q.locator('[name=j-answer]').nth(1).check();await q.locator('[data-j-act=ask]:visible').click();await q.locator('#j-wish').waitFor();await q.locator('#j-wish').fill(privateWish);await q.locator('[data-j-act=seal]:visible').click();
await q.locator('#sheet-fields textarea').fill(reply);await q.locator('#sheet-fields input').fill(name);await shot(q,'24');await q.locator('#sheet-submit').click();await shot(q,'25');
await q.getByRole('button',{name:'修改祝福'}).click();assert.equal(await q.locator('#sheet-fields textarea').inputValue(),reply);await q.locator('#sheet-submit').click();
await q.locator('[data-design="25"]:visible').waitFor();await q.getByRole('button',{name:'修改愿望'}).click();await q.locator('#j-wish').waitFor();await q.locator('[data-j-act=seal]:visible').click();await q.locator('[data-design="24"]:visible').waitFor();await q.locator('#sheet-submit').click();await q.locator('[data-design="25"]:visible').waitFor();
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
}assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1;});
