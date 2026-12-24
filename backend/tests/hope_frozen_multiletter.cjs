const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});try{
const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6500);await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
const phase=process.env.HOPE_PHASE;const stage=id=>p.locator('[data-design="'+id+'"]:visible').first();
const shot=async(id,key)=>{await stage(id).waitFor();await require('./hope_frozen_capture.cjs')(p);if(process.env.HOPE_VISUAL_DIR)await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/'+key+'.png'});};
const fontsBeforeList=[];p.on('request',r=>{if(/signature-(core|extra)\.woff2/.test(r.url()))fontsBeforeList.push(r.url())});
if(phase==='gift-degraded')await p.route('**/assets/visual-c/gift-closed.webp',r=>r.abort());
await p.goto(base+'/h5?mock_openid=folio-multi-buyer');await stage('27').waitFor();
if(phase==='sent'){
const a=stage('27');let nav=a.getByRole('button',{name:/^(我的邀请|历史邀请|送礼物给朋友)$/}).first();if(!await nav.isVisible()){const details=a.getByText('更多操作',{exact:true});if(await details.isVisible())await details.click();}await nav.click();await stage('26').waitFor();await shot('26','26-mixed');
const records=await stage('26').innerText();assert(records.includes('阿宁')&&records.includes('妈妈')&&records.includes('待领朋友'));assert.equal(await stage('26').getByRole('button',{name:'撤回邀请',exact:true}).count(),1);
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
 if(phase==='gift-degraded'){
   await p.waitForFunction(()=>document.querySelector('[data-design="31"]')?.dataset.artState==='unavailable');
   assert.equal(await stage('31').locator('.fa-letter .fc-gift-draft:visible').count(),2);
   assert.equal(await stage('31').locator('#fc-gift-draft path').count()>8,true);
   assert.deepEqual(await stage('31').locator('.fa-letter time').allTextContents(),['2027.12.31','2027.12.31']);
   return;
 }
 await shot('31','31-two');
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
 await p.context().clearCookies();await p.goto(base+'/h5?mock_openid=folio-multi-zero');await stage('27').getByRole('button',{name:'打开',exact:true}).click();await stage('28').getByRole('button',{name:'打开我的愿望'}).click();await stage('30').waitFor();await shot('30','30-zero');assert.equal(await stage('30').getByRole('button',{name:/拆朋友的礼物/}).count(),0);assert.equal(await stage('30').getByRole('button',{name:/举报/}).count(),0);
}
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
