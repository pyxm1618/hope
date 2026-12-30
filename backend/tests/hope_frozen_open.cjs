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
await stage('27').locator('.wish-leaf[data-state=ready] img').first().waitFor();
await p.getByRole('button',{name:'打开',exact:true}).click();
await shot('28');assert.match(await stage('28').locator('h2').innerText(),/一年了/);
const [response]=await Promise.all([
 p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/open')),
 p.getByRole('button',{name:'打开我的愿望'}).click()
]);
assert(response.ok());assert.deepEqual(response.request().postDataJSON(),{});
const wish=await response.json();
assert.equal(wish.stage,'OPENED');assert(wish.first_open);
assert.equal(wish.outcome,undefined);assert(!Object.keys(wish).some(k=>k.startsWith('revisit')));
await shot('30');
assert.equal(await stage('30').locator('.wish-original').textContent(),wish.final_wish);
assert(wish.final_wish.includes('陪家人朋友的时间'));
assert.equal(await p.locator('#revisit-ans,.fa-compare,.journal-page').count(),0);
const readCalls=[];p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/read'))readCalls.push(r.url())});
await p.getByRole('button',{name:/拆朋友的礼物/}).click();await shot('31');assert.equal(readCalls.length,0);assert(!(await stage('31').innerText()).includes('愿你一直有喜欢的生活'));
await p.locator('.fa-letter').first().click();await shot('32');assert.equal(readCalls.length,1);assert((await stage('32').innerText()).includes('愿你一直有喜欢的生活'));assert.equal(await stage('32').getByRole('button',{name:/拆开.*的礼物/}).count(),0);
assert.equal(await stage('32').locator('footer button:visible').count(),0);
for(const [width,height] of [[320,568],[375,620],[390,693]]) {
 await p.setViewportSize({width,height});
 await p.waitForTimeout(90);
 const visible=await stage('32').locator('.fa-letter-page p').evaluate(el=>{
   el.scrollTop=el.scrollHeight;
   const r=el.getBoundingClientRect();
   return r.height>30 && r.top>=0 && r.bottom<innerHeight && el.scrollTop+el.clientHeight>=el.scrollHeight-1;
 });
 assert(visible,'letter must scroll through the final line at '+width);
}
await p.getByRole('button',{name:'返回全部礼物'}).click();
await p.getByRole('button',{name:'返回愿望'}).click();
assert.equal(await stage('30').locator('.wish-original').textContent(),wish.final_wish);
await p.getByRole('button',{name:'返回我的愿望',exact:true}).click();
await stage('27').waitFor();
assert.equal(await p.locator('.journal-page,.fa-tabs,.j-archive-menu').count(),0);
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
