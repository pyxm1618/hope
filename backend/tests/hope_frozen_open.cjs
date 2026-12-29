'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const errors=[],outside=[];const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(5000);p.on('pageerror',e=>errors.push(e.message));
await p.route('**/*',r=>{if(new URL(r.request().url()).origin!==base){outside.push(r.request().url());return r.abort()}return r.continue()});
const stage=n=>p.locator('[data-design="'+n+'"]:visible').first();
const shot=async id=>{await stage(id).waitFor();await require('./hope_frozen_capture.cjs')(p);await require('./hope_viewport.cjs')(p,id);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+id+'-390x693.png'});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))};
// Match the mobile calendar to the server-side anniversary fixture.
await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
await p.goto(base+'/h5?mock_openid=receiver-gift');await shot('27');
await stage('27').locator('.fa-record .unlocked img[src$="box-00.webp"]').first().waitFor();
await p.getByRole('button',{name:'朋友送的'}).click();await p.getByRole('button',{name:'打开',exact:true}).click();await shot('28');assert.match(await stage('28').locator('h2').innerText(),/一年了/);
await p.getByRole('button',{name:'打开我的愿望'}).click();await shot('29');const question=await stage('29').locator('h2').innerText();assert(question.includes('牺牲'));
const answer=p.locator('#revisit-ans'),answerText=('仍然要留出和家人相处的时间。'+'愿'.repeat(500)).slice(0,499)+'𠮷';
await answer.focus();await p.keyboard.insertText(answerText);assert.equal(await answer.inputValue(),answerText);
await p.keyboard.insertText('再');await p.getByRole('button',{name:'看看去年的答案'}).click();assert(await stage('29').isVisible());
await answer.fill(answerText);const [answered]=await Promise.all([p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/open')),p.getByRole('button',{name:'看看去年的答案'}).click()]);assert(answered.ok());assert.equal(answered.request().postDataJSON().revisit_new_answer,answerText);
await shot('30');const wish=await stage('30').innerText();assert(wish.includes('陪家人朋友的时间'));assert(wish.includes('仍然要留出'));
const readCalls=[];p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/read'))readCalls.push(r.url())});
await p.getByRole('button',{name:/拆朋友的礼物/}).click();await shot('31');assert.equal(readCalls.length,0);assert(!(await stage('31').innerText()).includes('愿你一直有喜欢的生活'));
await p.locator('.fa-letter').first().click();await shot('32');assert.equal(readCalls.length,1);assert((await stage('32').innerText()).includes('愿你一直有喜欢的生活'));assert.equal(await stage('32').getByRole('button',{name:/拆开.*的礼物/}).count(),0);
await p.getByRole('button',{name:'记下后来的事'}).click();await shot('33');const journal=stage('33');
assert.deepEqual(await journal.locator('header .ui-brand').evaluate(el=>{
 const s=getComputedStyle(el);
 return [s.fontFamily.split(',')[0],s.fontWeight];
}),['XiSong','600']);
// A short viewport can be a landscape phone, even with the keyboard closed.
const originalSize=p.viewportSize();
for(const [width,height] of [[430,500],[390,499],[568,320],[667,375]]){
  await p.setViewportSize({width,height});
  await p.waitForFunction(h=>document.documentElement.classList.contains('compact-input')===(h<500),height);
  assert.equal(await journal.getByRole('radio').count(),4,'All choices must be available on short screens');
  for(const choice of await journal.getByRole('radio').all())await choice.click({trial:true});
  const box=await journal.locator('textarea').boundingBox();
  assert(box&&box.height>=44,'Reflection field not accessible at '+width+'x'+height+': '+box?.height);
  await journal.locator('#save').click({trial:true});
}
assert.equal(await journal.getByRole('radio',{checked:true}).count(),0);
assert.equal(await journal.getByRole('radio').count(),4);
await journal.getByRole('button',{name:'保存',exact:true}).click();
await journal.getByText('先圈出一个答案吧').waitFor();
await journal.getByRole('radio',{name:'部分实现'}).click();
assert.equal(await journal.getByRole('radio',{name:'部分实现'}).getAttribute('aria-checked'),'true');
const reflection=journal.locator('textarea'),reflectionText=('我换了工作，也留了一天给家人。'+'愿'.repeat(300)).slice(0,299)+'𠮷';
await reflection.focus();await p.keyboard.insertText(reflectionText+'再');assert.equal(await reflection.inputValue(),reflectionText+'再');
await journal.getByRole('button',{name:'保存',exact:true}).click();assert(await journal.isVisible());await reflection.fill(reflectionText);await p.getByRole('button',{name:'保存',exact:true}).click();await stage('30').waitFor();
await p.setViewportSize(originalSize);
// The restored selection must still surround the label after the page turn.
await p.emulateMedia({reducedMotion:'no-preference'});
await p.getByRole('button',{name:'查看或修改后来记录'}).click();assert.equal(await journal.getByRole('radio',{name:'部分实现'}).getAttribute('aria-checked'),'true');assert.match(await stage('33').locator('textarea').inputValue(),/换了工作/);
await journal.locator('.leaf').evaluate(async leaf=>{
  await document.fonts.ready;
  await Promise.all(leaf.getAnimations().map(a=>a.finished));
});
assert.ok(await journal.getByRole('radio',{name:'部分实现'}).evaluate(el=>{
  const ring=el.querySelector('.ring').getBoundingClientRect();
  const label=el.querySelector('span').getBoundingClientRect();
  return ring.left<label.left&&ring.right>label.right&&ring.top<label.top&&ring.bottom>label.bottom;
}));
await p.emulateMedia({reducedMotion:'reduce'});
await p.getByRole('button',{name:'返回愿望'}).click();await p.getByRole('button',{name:'返回历史记录',exact:true}).click();await stage('27').waitFor();await p.getByText('分享、隐私与记录').click();await p.getByRole('button',{name:'把时光存折介绍给朋友'}).click();await shot('42');assert.equal(await p.locator('#share-card-url').textContent(),base+'/h5/share');await p.locator('#share-card-qr').evaluate(i=>i.decode());await p.locator('#btn-close-card').click();
await p.route('**/api/hope/wishes/mine*',r=>r.fulfill({status:401,contentType:'application/json',body:'{"detail":"session ended"}'}));await p.goto(base+'/h5/app?view=home');await shot('44');assert.equal(await p.locator('#session-reenter').getAttribute('href'),'/h5');assert(!(await stage('44').innerText()).includes('陪家人朋友的时间'));const late=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});await late.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());const u=new URL(require('node:fs').readFileSync(process.env.HOPE_UNUSED_INVITE,'utf8'));u.searchParams.set('mock_openid','late-recipient');await late.goto(u.href);
const expired=late.locator('[data-design="41"]');await expired.waitFor();assert.equal(await expired.getByRole('button',{name:/立即领取|看看怎么领取|确认领取/}).count(),0);assert(!(await expired.innerText()).includes('祝你平安'));
await require('./hope_frozen_capture.cjs')(late);if(process.env.HOPE_VISUAL_DIR)await late.screenshot({path:process.env.HOPE_VISUAL_DIR+'/41-390x693.png'});// A real terminal receipt can intentionally expose status only. Never reconstruct identities or dates.
let safeReads=0;await late.route('**/api/hope/invites/*',r=>{assert.equal(r.request().method(),'GET');safeReads++;return r.fulfill({json:{status:'EXPIRED'}});});
await late.goto(u.href);await late.locator('[data-design="41"]').waitFor();assert.equal(safeReads,1);
assert.equal(await late.getByRole('button',{name:'重新购买',exact:true}).evaluate(b=>getComputedStyle(b).color),'rgb(255, 242, 217)');
assert(!(await late.locator('[data-design="41"]').innerText()).match(/待确认|2027|阿宁|晚到的朋友|undefined|Invalid Date/));
assert.equal(await late.getByRole('button',{name:/确认领取|免费领取/}).count(),0);
await late.close();assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
