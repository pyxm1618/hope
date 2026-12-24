'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const errors=[],outside=[],viewport=process.env.HOPE_GIFT_SMALL==='1'?{width:320,height:568}:{width:390,height:693};const p=await b.newPage({viewport,hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(5000);p.on('pageerror',e=>errors.push(e.message));
await p.route('**/*',r=>{if(new URL(r.request().url()).origin!==base){outside.push(r.request().url());return r.abort()}return r.continue()});
const stage=n=>p.locator('[data-design="'+n+'"]:visible').first();
const shot=async id=>{await stage(id).waitFor();await require('./hope_frozen_capture.cjs')(p);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+id+'-'+viewport.width+'x'+viewport.height+'.png'});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))};
await p.goto(base+'/h5?mock_openid=receiver-gift');await stage('27').waitFor();await p.getByText('分享、隐私与记录').click();
const intro=p.getByRole('button',{name:'把时光存折介绍给朋友'});
for(const warm of [false,true]){
 await intro.scrollIntoViewIfNeeded();
 await intro.click();await stage('42').waitFor();
 const placement=await stage('42').evaluate(d=>{const r=d.getBoundingClientRect(),brand=d.querySelector('.ff-bar').getBoundingClientRect(),title=d.querySelector('#share-card-title').getBoundingClientRect();return {y:r.y,x:r.x,w:r.width,h:r.height,brand:brand.y,title:title.y,viewport:innerHeight,docY:window.scrollY,internal:d.scrollTop};});
 assert(Math.abs(placement.y)<1&&placement.h+1>=placement.viewport&&placement.brand>=0&&placement.title>=0&&placement.internal===0,JSON.stringify(placement));
 if(!warm)await shot('42');assert.equal(await p.locator('#share-card-url').textContent(),base+'/h5/share');await p.locator('#share-card-qr').evaluate(i=>i.decode());await p.locator('#btn-close-card').click();
 await stage('42').waitFor({state:'hidden'});
}
const late=await b.newPage({viewport,hasTouch:true,isMobile:true,reducedMotion:'reduce'});await late.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());const u=new URL(require('node:fs').readFileSync(process.env.HOPE_UNUSED_INVITE,'utf8'));u.searchParams.set('mock_openid','late-recipient');await late.goto(u.href);
const expired=late.locator('[data-design="41"]');await expired.waitFor();assert.equal(await expired.getByRole('button',{name:/看看怎么领取|确认领取/}).count(),0);assert(!(await expired.innerText()).includes('祝你平安'));
await require('./hope_frozen_capture.cjs')(late);if(process.env.HOPE_VISUAL_DIR)await late.screenshot({path:process.env.HOPE_VISUAL_DIR+'/41-'+viewport.width+'x'+viewport.height+'.png'});// A real terminal receipt can intentionally expose status only. Never reconstruct identities or dates.
let safeReads=0;await late.route('**/api/hope/invites/*',r=>{assert.equal(r.request().method(),'GET');safeReads++;return r.fulfill({json:{status:'EXPIRED'}});});
await late.goto(u.href);await late.locator('[data-design="41"]').waitFor();assert.equal(safeReads,1);
assert.equal(await late.getByRole('button',{name:/^自己许个愿 · ¥10 起$/}).evaluate(b=>getComputedStyle(b).color),'rgb(76, 41, 30)');
assert(!(await late.locator('[data-design="41"]').innerText()).match(/待确认|2027|阿宁|晚到的朋友|undefined|Invalid Date/));
assert.equal(await late.getByRole('button',{name:/确认领取|免费领取/}).count(),0);
await late.close();assert.deepEqual(errors,[]);assert.deepEqual(outside,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
