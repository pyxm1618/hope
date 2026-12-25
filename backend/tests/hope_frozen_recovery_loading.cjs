'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),fs=require('node:fs'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio','--disable-background-networking']});
 try{
  for(const fail of [false,true]){
   const ctx=await b.newContext({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'}),p=await ctx.newPage(),cd=await ctx.newCDPSession(p),outside=[];
   p.setDefaultTimeout(10000);p.on('request',r=>{if(new URL(r.url()).origin!==base)outside.push(r.url())});
   let requests=0, release;const held=new Promise(ok=>{release=ok});
   await p.route(/\/assets\/folio\/recovery-paper\.webp$/,async r=>{requests++;await held;return fail?r.abort():r.continue()});
   // Finish the first document's genuine ordinary history request before
   // injecting a session failure for the next document. A visible view alone
   // is not ready: loadHome may still be waiting on its assets or /mine.
   const history=p.waitForResponse(r=>r.ok()&&r.request().method()==='GET'&&
     new URL(r.url()).pathname==='/api/hope/wishes/mine');
   await p.goto(base+'/h5?mock_openid=folio-recovery-loading-'+fail);await history;
   await p.locator('#view-home:not([aria-busy])').waitFor();
   assert.equal(requests,0,'the generic recovery artwork is not fetched during ordinary history');
   await p.route('**/api/hope/wishes/mine*',r=>r.fulfill({status:401,json:{detail:'mock session ended'}}));
   await p.goto(base+'/h5/app?view=home',{waitUntil:'domcontentloaded'});
   const material=p.locator('#ff-recovery-material');await material.waitFor();
   const first=await material.evaluate(e=>{const r=e.getBoundingClientRect(),svg=e.querySelector('svg');return {state:e.dataset.artStatus,draft:getComputedStyle(svg).visibility,box:[r.x,r.y,r.width,r.height],paths:svg.querySelectorAll('path').length,high:!!e.querySelector('img')}});
   assert.equal(first.state,'loading');assert.equal(first.draft,'visible');assert(first.paths>=8&&first.box[2]>370&&first.box[3]>=693&&!first.high);
   assert.equal(await p.locator('#session-reenter').getAttribute('href'),'/h5');assert(await p.locator('#session-reenter').isVisible());
   assert(!(await p.locator('#session-stop').innerText()).includes('mock_openid'));
   if(process.env.HOPE_VISUAL_DIR){const shot=await cd.send('Page.captureScreenshot',{format:'png',fromSurface:true});fs.writeFileSync(process.env.HOPE_VISUAL_DIR+'/44-'+(fail?'fail':'slow')+'-first.png',Buffer.from(shot.data,'base64'))}
   release();await p.locator('#ff-recovery-material[data-art-status="'+(fail?'unavailable':'ready')+'"]').waitFor();
   const done=await material.evaluate(e=>{const r=e.getBoundingClientRect();return {state:e.dataset.artStatus,draft:getComputedStyle(e.querySelector('svg')).visibility,box:[r.x,r.y,r.width,r.height],high:!!e.querySelector('img')}});
   assert.equal(done.draft,fail?'visible':'hidden');assert.equal(done.high,!fail);assert.deepEqual(done.box,first.box);assert.equal(requests,1);assert.deepEqual(outside,[]);
   if(process.env.HOPE_VISUAL_DIR){const shot=await cd.send('Page.captureScreenshot',{format:'png',fromSurface:true});fs.writeFileSync(process.env.HOPE_VISUAL_DIR+'/44-'+(fail?'fail':'slow')+'-settled.png',Buffer.from(shot.data,'base64'))}
   console.log(JSON.stringify({first,done,requests,fail}));await ctx.close();
  }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
