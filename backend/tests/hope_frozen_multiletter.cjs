const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});try{
const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6500);await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
const phase=process.env.HOPE_PHASE;const stage=id=>p.locator('[data-design="'+id+'"]:visible').first();
const shot=async(id,key)=>{await stage(id).waitFor();await require('./hope_frozen_capture.cjs')(p);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+key+'.png'});};
const fontsBeforeList=[],giftRequests=[];p.on('request',r=>{if(/signature-(core|extra)\.woff2/.test(r.url()))fontsBeforeList.push(r.url());if(/gift-closed(?:-right)?\.webp$/.test(r.url()))giftRequests.push(new URL(r.url()).pathname)});
const failLeft=phase==='gift-degraded'||phase==='gift-degraded-both',failRight=phase==='gift-degraded-right'||phase==='gift-degraded-both';
if(failLeft)await p.route('**/assets/visual-c/gift-closed.webp',r=>r.abort());
if(failRight)await p.route('**/assets/visual-c/gift-closed-right.webp',r=>r.abort());
const readGiftState=()=>stage('31').locator('.fa-letter .fc-gift').evaluateAll(nodes=>nodes.map(n=>({ready:n.dataset.giftArt==='ready',draft:getComputedStyle(n.querySelector('.fc-gift-draft')).visibility,photo:n.querySelector('.fc-gift-photo')?.currentSrc||'',symbol:n.querySelector('use').getAttribute('href'),date:n.querySelector('time').textContent})));
if(phase==='gift-counts'){
 for(const [user,count] of [['folio-single-buyer',1],['folio-triple-buyer',3]]){
   await p.context().clearCookies();giftRequests.length=0;
   await p.goto(base+'/h5?mock_openid='+user);await stage('27').getByRole('button',{name:'打开',exact:true}).click();
   await stage('28').getByRole('button',{name:'打开我的愿望'}).click();
   await stage('30').getByRole('button',{name:new RegExp(count+'\\s*份未拆')}).click();
   await stage('31').waitFor();await p.waitForFunction(count=>document.querySelectorAll('[data-design="31"] .fc-gift[data-gift-art="ready"]').length===count,count);
   const states=await readGiftState();assert.equal(states.length,count);
   assert(states.every((state,i)=>state.ready&&state.draft==='hidden'&&state.date==='2027.12.31'&&state.photo.endsWith(i%2?'gift-closed-right.webp':'gift-closed.webp')));
   assert.equal(giftRequests.some(x=>x.endsWith('/gift-closed-right.webp')),count>1);
   const selected=stage('31').locator('.fa-letter').last();
   await selected.click();await stage('32').getByText('合成独立回信'+count,{exact:true}).waitFor();
 }
 return;
}
await p.goto(base+'/h5?mock_openid=folio-multi-buyer');await stage('27').waitFor();
if(phase==='sent'){
const a=stage('27');let nav=a.getByRole('button',{name:/^(我的邀请|历史邀请|送礼物给朋友)$/}).first();if(!await nav.isVisible()){const details=a.getByText('更多操作',{exact:true});if(await details.isVisible())await details.click();}await nav.click();await stage('26').waitFor();await shot('26','26-mixed');
const records=await stage('26').innerText();assert(records.includes('阿宁')&&records.includes('妈妈')&&records.includes('待领朋友'));assert.equal(await stage('26').getByRole('button',{name:'撤回邀请',exact:true}).count(),0);
await stage('26').locator('[data-claimed=true] .invite-row-link').first().click();
await p.locator('#input-sheet').waitFor();
assert.match(await p.locator('#sheet-note').innerText(),/已领取/);
assert.equal(await p.locator('#share-card-modal').isVisible(),false);
}else{
 if(phase==='gift-degraded'){
   await stage('27').getByRole('button',{name:'打开',exact:true}).click();await stage('28').waitFor();await stage('28').getByRole('button',{name:'打开我的愿望'}).click();
 }else{
   // The degraded probe genuinely opened the buyer's wish, not the letters.
   // On the fresh browser the server therefore exposes the revisit action.
   await stage('27').getByRole('button',{name:'回看',exact:true}).click();
 }
 await stage('30').waitFor();assert.equal(fontsBeforeList.length,0);
 await stage('30').getByRole('button',{name:/2\s*份未拆/}).click();
 if(failLeft||failRight){
   await p.waitForFunction(()=>document.querySelector('[data-design="31"]')?.dataset.artState==='unavailable');
   await p.waitForFunction(({n})=>document.querySelectorAll('[data-design="31"] .fc-gift[data-gift-art="ready"]').length===n,{n:Number(!failLeft)+Number(!failRight)});
   const states=await readGiftState();assert.equal(states.length,2);
   for(const [i,failed] of [failLeft,failRight].entries()){
     assert.equal(states[i].ready,!failed);assert.equal(states[i].draft,failed?'visible':'hidden');
     assert.equal(states[i].symbol,i?'#fc-gift-draft-right':'#fc-gift-draft');
     assert.equal(states[i].date,'2027.12.31');
     if(!failed)assert(states[i].photo.endsWith(i?'gift-closed-right.webp':'gift-closed.webp'));
   }
   assert.equal(await stage('31').locator('#fc-gift-draft path').count()>8,true);
   assert.equal(await stage('31').locator('#fc-gift-draft-right path').count()>8,true);
   if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+phase+'.png'});
   return;
 }
 await p.waitForFunction(()=>document.querySelectorAll('[data-design="31"] .fc-gift[data-gift-art="ready"]').length===2);
 await shot('31','31-two');
 assert((await readGiftState()).every((state,i)=>state.ready&&state.draft==='hidden'&&state.photo.endsWith(i?'gift-closed-right.webp':'gift-closed.webp')));
 // Deliberately different from the frozen board's December 25. The two
 // dates inside the gift plaques must be live DOM, not the sprite's text.
 assert.equal(await stage('31').locator('.ff-bar span').textContent(),'2027.12.31');
 assert.deepEqual(await stage('31').locator('.fa-letter time').evaluateAll(ns=>ns.map(n=>[n.dateTime,n.textContent])),[
   ['2027-12-31','2027.12.31'],['2027-12-31','2027.12.31']]);
 for(const width of [320,390]){await p.setViewportSize({width,height:693});
  assert.deepEqual(await p.evaluate(()=>[innerWidth,document.documentElement.scrollWidth]),[width,width]);
 }
 assert.equal(await stage('31').locator('.fa-letter').count(),2);assert.equal(await stage('31').getByRole('button',{name:/举报/}).count(),0);assert(!(await stage('31').innerText()).includes('合成回信'));
 const reads=[],reports=[];p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/read'))reads.push(r.url());if(r.method()==='POST'&&r.url().endsWith('/reports'))reports.push(r.postDataJSON());});
 const reportNow=async()=>{const report=stage('32').getByRole('button',{name:'举报这封信',exact:true});assert.equal(await report.count(),1);
   await report.click();await p.locator('#sheet-fields textarea').fill('合成举报原因');
   const done=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/reports'));
   await p.locator('#sheet-submit').click();assert.equal((await done).status(),200);
   await stage('32').getByRole('button',{name:'已提交举报',exact:true}).waitFor();
   assert.equal(reports.at(-1).target_type,'SEALED_NOTE');assert.equal(reports.at(-1).target_id,Number(reads.at(-1).split('/').at(-2)));
 };
 await stage('31').locator('.fa-letter').first().click();await stage('32').waitFor();assert.equal(reads.length,1);await shot('32','32-two-first');
 await stage('32').getByRole('button',{name:'举报这封信',exact:true}).click();await p.locator('#sheet-cancel').click();assert.equal(reports.length,0);await reportNow();const next=stage('32').getByRole('button',{name:/拆开.*的礼物/});assert.equal(await next.count(),1);
 await next.click();await stage('32').getByText('合成回信2',{exact:true}).waitFor();assert.equal(reads.length,2);assert.notEqual(reads[0],reads[1]);await shot('32','32-two-second');await reportNow();assert.equal(reports.length,2);assert.notEqual(reports[0].target_id,reports[1].target_id);
 await p.context().clearCookies();giftRequests.length=0;await p.goto(base+'/h5?mock_openid=folio-multi-zero');await stage('27').getByRole('button',{name:'打开',exact:true}).click();await stage('28').getByRole('button',{name:'打开我的愿望'}).click();await stage('30').waitFor();await shot('30','30-zero');assert.equal(await stage('30').getByRole('button',{name:/拆朋友的礼物/}).count(),0);assert.equal(await stage('30').getByRole('button',{name:/举报/}).count(),0);assert.deepEqual(giftRequests,[]);
}
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
