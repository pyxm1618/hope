'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),fs=require('node:fs'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio','--disable-background-networking']});
 try{
  for(const fail of [false,true]){
   const ctx=await b.newContext({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});
   const p=await ctx.newPage(),cd=await ctx.newCDPSession(p),outside=[];p.setDefaultTimeout(10000);
   p.on('request',r=>{if(new URL(r.url()).origin!==base)outside.push(r.url())});
   let requests=0,release;
   let held=new Promise(ok=>{release=ok});
   await p.route(/\/assets\/velvet\/box-00\.webp$/,async r=>{requests++;await held;return fail?r.abort():r.continue()});
   await p.goto(base+'/h5?mock_openid=folio-lock-'+(fail?'failure':'slow'));
   await p.getByRole('button',{name:'继续写',exact:true}).click();
   await p.locator('#j-idea').fill('希望家人健康');
   await p.locator('[data-j-act=ask]:visible').click();
   await p.locator('[data-j-act=hand]:visible').click();
   await p.locator('[data-j-act=seal]:visible').click();
   await p.locator('#sheet-submit').click();
   await p.locator('#input-sheet[data-design="17"]').waitFor();
   await p.locator('#sheet-cancel').click();
   const lock=p.locator('[data-design="15"]:has(.ff-opening-date) .ff-lock-complete');await lock.waitFor();
   const loading=await lock.evaluate(x=>{
     const a=x.querySelector('.ff-lock-draft'),t=x.nextElementSibling,ar=a.getBoundingClientRect(),tr=t.getBoundingClientRect();
     return {state:x.dataset.artStatus,draft:getComputedStyle(a).visibility,img:Number(getComputedStyle(x.querySelector('img')).opacity),
       date:t.textContent,internalDate:!!x.querySelector('time'),separate:tr.top>=ar.bottom-1,box:[ar.x,ar.y,ar.width,ar.height]};
   });
   assert.equal(loading.state,'loading');assert.equal(loading.draft,'visible');assert.equal(loading.img,0);
   assert.equal(loading.date,'2027 年 12 月 24 日');assert(!loading.internalDate&&loading.separate,JSON.stringify(loading));
   assert(await p.getByRole('button',{name:'设置提醒',exact:true}).isEnabled());
   if(process.env.HOPE_VISUAL_DIR){const shot=await cd.send('Page.captureScreenshot',{format:'png',fromSurface:true});fs.writeFileSync(process.env.HOPE_VISUAL_DIR+'/15-'+(fail?'fail':'slow')+'-first.png',Buffer.from(shot.data,'base64'))}
   release();await p.locator('[data-design="15"] .ff-lock-complete[data-art-status="'+(fail?'unavailable':'ready')+'"]').waitFor();
   const done=await lock.evaluate(x=>{const a=x.querySelector('.ff-lock-draft'),r=a.getBoundingClientRect();return{draft:getComputedStyle(a).visibility,img:Number(getComputedStyle(x.querySelector('img')).opacity),box:[r.x,r.y,r.width,r.height]}});
   assert.equal(done.draft,fail?'visible':'hidden');assert.equal(done.img,fail?0:1);assert.deepEqual(done.box,loading.box);assert.equal(requests,1);
   assert(await p.getByRole('button',{name:'设置提醒',exact:true}).isEnabled());assert.deepEqual(outside,[]);
   if(process.env.HOPE_VISUAL_DIR){const shot=await cd.send('Page.captureScreenshot',{format:'png',fromSurface:true});fs.writeFileSync(process.env.HOPE_VISUAL_DIR+'/15-'+(fail?'fail':'slow')+'-settled.png',Buffer.from(shot.data,'base64'));}
   console.log(JSON.stringify({fail,loading,done,requests}));await ctx.close();
  }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
