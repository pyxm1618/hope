'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),fs=require('node:fs'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio','--disable-background-networking']});
 try{
  for(const fail of [false,true]){
   const ctx=await b.newContext({userAgent:'Mozilla/5.0 MicroMessenger/8.0',viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'}),p=await ctx.newPage(),cd=await ctx.newCDPSession(p),outside=[];
   p.setDefaultTimeout(10000);p.on('request',r=>{if(new URL(r.url()).origin!==base)outside.push(r.url())});
   let requests=0, release;const held=new Promise(ok=>{release=ok});
   await p.route(/\/assets\/folio\/recovery-paper\.webp$/,async r=>{requests++;await held;return fail?r.abort():r.continue()});
   // Finish the first document's genuine ordinary history request before
   // injecting a session failure for the next document. A visible view alone
   // is not ready: loadHome may still be waiting on its assets or /mine.
   const history=p.waitForResponse(r=>r.ok()&&r.request().method()==='GET'&&
     new URL(r.url()).pathname==='/api/hope/wishes/mine');
   await p.goto(base+'/h5?mock_openid=folio-recovery-loading-'+fail);await history;
   await p.locator('#j-confirm:enabled').waitFor();
   assert.equal(requests,0,'the generic recovery artwork is not fetched during ordinary history');
   await p.route('**/api/hope/wishes/mine*',r=>r.fulfill({status:401,json:{detail:'mock session ended'}}));
   await p.goto(base+'/h5/app?view=home&reopen=1',{waitUntil:'domcontentloaded'});
   const material=p.locator('#ff-recovery-material');await material.waitFor();
   const first=await material.evaluate(e=>{const r=e.getBoundingClientRect(),svg=e.querySelector('svg');return {state:e.dataset.artStatus,draft:getComputedStyle(svg).visibility,box:[r.x,r.y,r.width,r.height],paths:svg.querySelectorAll('path').length,high:!!e.querySelector('img')}});
   assert.equal(first.state,'loading');assert.equal(first.draft,'visible');assert(first.paths>=8&&first.box[2]>370&&first.box[3]>=693&&!first.high);
   assert.equal(await p.locator('#session-reenter').getAttribute('href'),'/h5');assert(await p.locator('#session-reenter').isVisible());
   assert(!(await p.locator('#session-stop').innerText()).includes('mock_openid'));
   assert.equal(await p.locator('#session-reenter').innerText(),'重新进入');
   assert(await p.locator('#copy-public-home').isHidden());
   assert.equal((await p.locator('#session-message').innerText()).replaceAll('\n',''),'请用当时的微信账号，重新进入。');
   if(process.env.HOPE_VISUAL_DIR){const shot=await cd.send('Page.captureScreenshot',{format:'png',fromSurface:true});fs.writeFileSync(process.env.HOPE_VISUAL_DIR+'/44-'+(fail?'fail':'slow')+'-first.png',Buffer.from(shot.data,'base64'))}
   release();await p.locator('#ff-recovery-material[data-art-status="'+(fail?'unavailable':'ready')+'"]').waitFor();
   const done=await material.evaluate(e=>{const r=e.getBoundingClientRect();return {state:e.dataset.artStatus,draft:getComputedStyle(e.querySelector('svg')).visibility,box:[r.x,r.y,r.width,r.height],high:!!e.querySelector('img')}});
   assert.equal(done.draft,fail?'visible':'hidden');assert.equal(done.high,!fail);assert.deepEqual(done.box,first.box);assert.equal(requests,1);assert.deepEqual(outside,[]);
   if(process.env.HOPE_VISUAL_DIR){const shot=await cd.send('Page.captureScreenshot',{format:'png',fromSurface:true});fs.writeFileSync(process.env.HOPE_VISUAL_DIR+'/44-'+(fail?'fail':'slow')+'-settled.png',Buffer.from(shot.data,'base64'))}
   console.log(JSON.stringify({first,done,requests,fail}));await ctx.close();
  }
  for(const [mode,w,h] of [['outside',320,568],['private',375,812],['wechat',390,693]]){
    const p=await b.newPage({viewport:{width:w,height:h},hasTouch:true,isMobile:true,reducedMotion:'reduce',
      userAgent:mode==='wechat'?'MicroMessenger/8.0':'Mozilla/5.0'});
    p.setDefaultTimeout(6000);
    await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
    await p.goto(base+'/h5?mock_openid=restore-example-'+mode);
    await p.locator('#j-confirm:enabled').waitFor();
    if(mode!=='private')await p.route('**/api/hope/wishes/mine*',r=>r.fulfill({status:401,json:{detail:'untrusted-error'}}));
    await p.goto(base+'/h5/app'+(mode==='private'?'#view=invite&token=broken':'?view=home&reopen=1'));
    await p.locator('#ff-recovery-material[data-art-status=ready]').waitFor();
    assert.equal(await p.locator('#session-stop').getAttribute('data-mode'),mode);
    assert.doesNotMatch(await p.locator('#session-stop').innerText(),/broken|mock_openid|untrusted-error|重付|扣款/);
    assert.doesNotMatch(p.url(),/token|broken/);
    assert.equal(await p.locator('#session-reenter').isVisible(),mode==='wechat');
    assert.equal(await p.locator('#copy-public-home').isVisible(),mode==='outside');
    if(mode==='private')assert.equal(await p.locator('#session-message').innerText(),'请在微信中打开原邀请卡。');
    await p.evaluate(()=>document.fonts.ready);
    const heading=await p.locator('#session-stop h2').boundingBox();
    assert(Math.abs(heading.x+heading.width/2-w/2)<2&&heading.height<.15*w);
    if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/44-'+mode+'-'+w+'x'+h+'.png'});
    if(mode==='outside'){
      await p.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{window.copied=text}}}));
      await p.locator('#copy-public-home').tap();
      assert.equal(await p.evaluate(()=>window.copied),base+'/h5');
      await p.evaluate(()=>{navigator.clipboard.writeText=async()=>{throw Error('denied')}});
      await p.locator('#copy-public-home').tap();
      assert.equal(await p.locator('#public-home-status').innerText(),'请长按复制 '+base+'/h5');
    }
    await p.close();
  }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
