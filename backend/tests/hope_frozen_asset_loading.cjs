'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6500);
 // Do not install browser request routing here: it disables the cache we need
 // to measure. Mock application URLs are localhost only.
 const cd=await p.context().newCDPSession(p);
 await cd.send('DOM.enable');await cd.send('CSS.enable');await cd.send('Network.enable');
 const outside=[],bad=[];p.on('request',r=>{if(new URL(r.url()).origin!==base)outside.push(new URL(r.url()).origin)});
 p.on('response',r=>{if(r.status()>=400&&r.url().includes('/h5/static/'))bad.push([r.status(),new URL(r.url()).pathname])});
 let assetRequests=[];cd.on('Network.requestWillBeSent',r=>{if(/\/assets\/(folio\/[^/]+\.(?:webp|woff2)|[^/]+\.woff2)$/.test(r.request.url))assetRequests.push(new URL(r.request.url).pathname)});
 const capture=async(phase)=>{
   await p.locator('#j-confirm:enabled').waitFor();await p.locator('.folio-pair[data-art-status=ready] img').waitFor();
   await require('./hope_frozen_capture.cjs')(p);
   assert.equal(await p.evaluate(()=>performance.getEntriesByType('resource').some(r=>r.name.endsWith('/velvet/brush.woff2'))),false);
   const font={};const boxes=await p.evaluate(()=>Object.fromEntries(['#j-front','.folio-bar','.folio-front-head','#j-headline','.folio-pair','.folio-front-letter','.folio-action','#j-confirm'].map(s=>{const el=document.querySelector(s),r=el.getBoundingClientRect(),c=getComputedStyle(el);return [s,{x:r.x,y:r.y,w:r.width,h:r.height,padding:c.padding,margin:c.margin,justify:c.justifyContent,font:c.fontFamily,weight:c.fontWeight}]})));
   async function getFont(sel){const {root}=await cd.send('DOM.getDocument');const {nodeId}=await cd.send('DOM.querySelector',{nodeId:root.nodeId,selector:sel});const out=await cd.send('CSS.getPlatformFontsForNode',{nodeId});return out.fonts;}
   for(const sel of ['#j-headline','.folio-front-letter h3'])font[sel]=await getFont(sel);
   if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/02-'+phase+'-cache.png'});
   await p.locator('#j-confirm').click();await p.locator('#j-order h2').waitFor();await p.waitForFunction(()=>document.querySelectorAll('#j-order span[data-art-status=ready] img').length===3);await require('./hope_frozen_capture.cjs')(p);
   for(const sel of ['#j-order h2','#j-scene-summary'])font[sel]=await getFont(sel);
   if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/03-'+phase+'-cache.png'});
   const perf=await p.evaluate(()=>performance.getEntriesByType('resource').filter(r=>/\/assets\/(folio\/[^/]+\.(?:webp|woff2)|[^/]+\.woff2)$/.test(r.name)).map(r=>({file:new URL(r.name).pathname,size:r.decodedBodySize,transfer:r.transferSize,type:r.initiatorType})));
   return {phase,requests:assetRequests.slice(),perf,font,boxes};
 };
 await p.goto(base+'/h5?mock_openid=folio-asset-cache');await p.locator('#j-confirm:enabled').waitFor();
 const cold=await capture('cold');
 assetRequests=[];await p.reload();const warm=await capture('warm');
 // Actual first render under an intentionally slow local asset response: the
 // visible silhouettes reserve the artwork box and do not block purchase.
 const slow=await b.newPage({viewport:{width:390,height:632},hasTouch:true,isMobile:true,reducedMotion:'reduce'});slow.setDefaultTimeout(6500);
 await slow.goto(base+'/h5?mock_openid=folio-asset-slow');await slow.locator('#j-confirm:enabled').waitFor();
 const slowRequests=[];await slow.route(/\/assets\/folio\/(pair|couple|parents|friends)\.webp$/,async route=>{
   slowRequests.push(new URL(route.request().url()).pathname);await new Promise(ok=>setTimeout(ok,1250));return route.continue();
 });
 await slow.goto(base+'/h5/app?view=checkout',{waitUntil:'domcontentloaded'});
 await slow.locator('#j-confirm:enabled').waitFor();
 const first=await slow.locator('.folio-pair').evaluate(x=>({state:x.dataset.artStatus,box:x.getBoundingClientRect().height,placeholder:getComputedStyle(x,'::before').content,hasImage:!!x.querySelector('img')}));
 assert.equal(first.state,'loading');assert(first.box>160&&first.placeholder!=='none'&&!first.hasImage);
 if(process.env.HOPE_VISUAL_DIR)await slow.screenshot({path:process.env.HOPE_VISUAL_DIR+'/02-cold-first.png'});
 await slow.locator('#j-confirm').click();await slow.locator('#j-order h2').waitFor();
 const firstChoices=await slow.locator('#j-order span[data-art-status]').evaluateAll(nodes=>nodes.map(x=>({state:x.dataset.artStatus,w:x.getBoundingClientRect().width,bg:getComputedStyle(x).backgroundImage})));
 assert(firstChoices.length===3&&firstChoices.every(x=>x.state==='loading'&&x.w>65&&x.bg!=='none'),JSON.stringify(firstChoices));
 assert(await slow.locator('#j-show-terms').isEnabled());assert(await slow.locator('#btn-pay').isDisabled());
 if(process.env.HOPE_VISUAL_DIR)await slow.screenshot({path:process.env.HOPE_VISUAL_DIR+'/03-cold-first.png'});
 await slow.waitForFunction(()=>document.querySelectorAll('#j-order span[data-art-status=ready] img').length===3);
 await slow.waitForFunction(()=>document.querySelector('.folio-pair[data-art-status=ready] img'));
 const settled=await slow.locator('#j-order span[data-art-status]').evaluateAll(nodes=>nodes.map(x=>({state:x.dataset.artStatus,w:x.getBoundingClientRect().width,natural:x.querySelector('img').naturalWidth})));
 assert(settled.every((x,i)=>x.state==='ready'&&x.w===firstChoices[i].w&&x.natural>0));
 if(process.env.HOPE_VISUAL_DIR)await slow.screenshot({path:process.env.HOPE_VISUAL_DIR+'/03-cold-settled.png'});
 // A failing decorative request must not disable a valid quote or change its price.
 await slow.unroute(/\/assets\/folio\/(pair|couple|parents|friends)\.webp$/);
 await slow.route(/\/assets\/folio\/parents\.webp$/,route=>route.abort());
 await slow.reload({waitUntil:'domcontentloaded'});await slow.locator('#j-confirm:enabled').waitFor();await slow.locator('#j-confirm').click();
 const noParent=slow.locator('[data-scene=parents] span[data-art-status=unavailable]');await noParent.waitFor();
 assert(await slow.locator('[data-scene=parents]').isEnabled());await slow.locator('[data-scene=parents]').click();assert.match(await slow.locator('#btn-pay').innerText(),/15/);
 if(process.env.HOPE_VISUAL_DIR)await slow.screenshot({path:process.env.HOPE_VISUAL_DIR+'/03-art-unavailable.png'});
 // A transient failure must not disable all later animations during this visit.
 await slow.emulateMedia({reducedMotion:'no-preference'});
 let missing=0;
 await slow.route('**/velvet/box-09.webp',route=>++missing===1?route.abort():route.continue());
 assert.equal(await slow.evaluate(()=>window.HopeParcel.preload()),false);
 assert.equal(await slow.evaluate(()=>window.HopeParcel.preload()),true);
 assert.equal(missing,2);
 // Packing has no skip action. A later unwrapping still offers one.
 await slow.evaluate(()=>{window.packing=window.HopeParcel.play({reverse:true,labels:['给自己']})});
 const parcel=slow.locator('dialog.hope-parcel[open]');
 await parcel.waitFor();assert.equal(await parcel.getByRole('button').count(),0);
 await slow.evaluate(()=>{window.HopeParcel.cancel();return window.packing;});
 await slow.evaluate(()=>{window.opening=window.HopeParcel.play({reverse:false})});
 await parcel.getByRole('button',{name:'跳过动效',exact:true}).click();
 await slow.evaluate(()=>window.opening);assert.equal(await parcel.count(),0);
 await slow.close();
 const evidence={cold,warm,outside,bad,slow:{first,firstChoices,settled,requests:slowRequests}};
 if(process.env.HOPE_VISUAL_DIR)require('node:fs').writeFileSync(process.env.HOPE_VISUAL_DIR+'/folio-asset-loading.json',JSON.stringify(evidence,null,2));
 if(process.env.HOPE_ASSET_MEASURE_ONLY!=='1'){
  assert.deepEqual(outside,[]);assert.deepEqual(bad,[]);
  for(const run of [cold,warm])for(const path of run.requests)assert.match(path,/^\/h5\/static\/v\/[a-f0-9]{24}\/j\/assets\//);
  for(const run of [cold,warm])for(const sel of Object.keys(run.font))assert(run.font[sel].length&&run.font[sel].every(f=>f.isCustomFont&&(sel==='.folio-front-letter h3'?f.familyName==='Hope Folio Hand':f.familyName==='Hope Folio Serif')&&f.glyphCount>0),sel+' has unexpected system font glyphs '+JSON.stringify(run.font[sel]));
  assert(cold.perf.some(a=>a.file.endsWith('/pair.webp')&&a.transfer>0));
  for(const name of ['pair','couple','parents','friends']){
    const rows=warm.perf.filter(a=>a.file.endsWith('/'+name+'.webp'));assert(rows.length>0,name+' absent');
    assert(rows.every(a=>a.transfer===0),name+' transferred again on warm navigation');
  }
 }
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
