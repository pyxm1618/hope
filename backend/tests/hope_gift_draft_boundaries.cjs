'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_GIFT_DRAFT_CASE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio'],headless:true});
 try{
  const context=await browser.newContext({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});const page=await context.newPage();page.setDefaultTimeout(9000);
  const posts=[],reads=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{const path=new URL(r.url()).pathname;
    if(r.method()==='POST'&&/\/seats\/\d+\/invite$/.test(path))posts.push(r.postDataJSON());
    if(r.method()==='GET'&&/\/experiences\/\d+\/sent$/.test(path))reads.push(path);});
  await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  const step=id=>page.locator('#input-sheet[data-design="'+id+'"][open]'),next=()=>page.locator('#sheet-submit').click(),begin=()=>page.locator('#sent-heading .ff-main').click();
  const text=page.locator('#sheet-fields textarea'),who=page.locator('#sheet-fields input').nth(0),signed=step('19').locator('.hg-from textarea'),memo=step('19').locator('details input');
  const names=async(whoText='阿宁',sign='小林')=>{await step('19').waitFor();await who.fill(whoText);await signed.fill(sign);};
  const body='愿你平安',fullname='阿'.repeat(11)+'𠮷',letters='愿'.repeat(119)+'𠮷';
  const card=()=>page.locator('#share-card-modal[open]');
  await page.goto(origin+'/h5?mock_openid=gift-draft-'+mode);await page.locator('#view-home').waitFor();
  await page.goto(origin+'/h5/app?view=checkout');await page.locator('#j-confirm:enabled').click();if(mode==='scope')await page.locator('[data-scene=parents]').click();await page.locator('#j-show-terms').click();await page.locator('#agree-terms').check();await page.locator('#btn-pay').click();
  await page.locator('.folio-gift-link').click();await begin();await step('18').waitFor();
  if(mode==='retention'){
   await text.fill(body);await next();await names();
   await step('19').getByText('加一条只给自己看的备注',{exact:true}).click();await memo.fill('只是私密备注');
   await step('19').getByRole('button',{name:'返回修改祝福'}).first().click();await step('18').waitFor();assert.equal(await text.inputValue(),body);
   await text.fill('愿你每天平安');await next();await step('19').waitFor();
   assert.deepEqual([await who.inputValue(),await signed.inputValue(),await memo.inputValue()],['阿宁','小林','只是私密备注']);
   await next();await step('20').waitFor();
   await page.route('**/api/hope/seats/*/invite',r=>r.fulfill({status:503,json:{detail:'暂时不能制卡，请稍后重试'}}),{times:1});
   await next();await page.getByText('暂时不能制卡，请稍后重试',{exact:true}).first().waitFor();
   const before=reads.length;
   await page.locator('#sheet-cancel').click();await step('19').waitFor();await page.locator('#sheet-cancel').click();await step('18').waitFor();await page.locator('#sheet-cancel').click();await begin();await step('18').waitFor();assert.equal(await text.inputValue(),'愿你每天平安');assert(reads.length>before,'must check original seat before reopening uncertain draft');
   assert.equal(posts.length,1);await next();await step('19').waitFor();
   assert.deepEqual([await who.inputValue(),await signed.inputValue(),await memo.inputValue()],['阿宁','小林','只是私密备注']);
   await next();await step('20').waitFor();
   const confirmation=page.waitForResponse(r=>r.request().method()==='POST'&&/\/seats\/\d+\/invite$/.test(r.url()));
   await next();assert((await confirmation).ok());await card().waitFor();
   // Revocation creates a different version. The previous private body/names
   // are not accessible from a newly available invitation.
   await page.locator('#btn-close-card').click();
   await page.locator('.ui-record-menu summary').click();await page.getByRole('button',{name:'撤回邀请',exact:true}).click();await step('40').waitFor();await next();
   await begin();await step('18').waitFor();assert.equal(await text.inputValue(),'');
   await text.fill('新的祝福');await next();await step('19').waitFor();
   assert.deepEqual([await who.inputValue(),await signed.inputValue()],['','']);
  }else if(mode==='validation'){
   await text.fill('　　');await next();assert(await step('18').isVisible());assert.equal(posts.length,0);assert.equal(await text.inputValue(),'　　');
   assert.equal(await text.evaluate(e=>e.validity.valid),false);
   await text.fill('\u0085');await next();assert(await step('18').isVisible());assert.equal(await text.evaluate(e=>e.validity.valid),false);
   await text.fill(body);await next();await names('　　','小林');await next();
   assert(await step('19').isVisible());assert.equal(await signed.inputValue(),'小林');assert.equal(await who.evaluate(e=>e.validity.valid),false);assert.equal(posts.length,0);
   await who.fill('阿宁');await signed.fill('　　');await next();assert(await step('19').isVisible());assert.equal(await who.inputValue(),'阿宁');
   await signed.fill('小林');await next();await step('20').waitFor();assert.equal(posts.length,0);
  }else if(mode==='unicode'){
   await text.focus();await page.keyboard.insertText(letters);assert.equal(await text.inputValue(),letters);
   assert.equal(await step('18').locator('.hg-count').innerText(),'120 / 120');
   // An IME composition or insertion in the middle must not silently discard an
   // existing suffix or split the final supplementary character.
   await text.evaluate(e=>{e.setSelectionRange(1,1);e.dispatchEvent(new CompositionEvent('compositionstart',{data:''}));});
   await page.keyboard.insertText('加');await text.evaluate(e=>e.dispatchEvent(new CompositionEvent('compositionend',{data:'加'})));
   assert.equal(await text.inputValue(),'愿加'+letters.slice(1));await next();assert(await step('18').isVisible());assert.equal(posts.length,0);
   await text.fill(letters);await next();await step('19').waitFor();
   await who.focus();await page.keyboard.insertText(fullname);assert.equal(await who.inputValue(),fullname);
   assert.equal(await who.evaluate(e=>e.checkValidity()),true);assert.match(await who.getAttribute('aria-label'),/最多12字/);
   await signed.fill('小林');await next();await step('20').waitFor();
   const confirmation=page.waitForResponse(r=>r.request().method()==='POST'&&/\/seats\/\d+\/invite$/.test(r.url()));
   await next();assert((await confirmation).ok());await card().waitFor();assert.equal(posts[0].attached_note_body,letters);assert.equal(posts[0].recipient_label,fullname);
  }else if(mode==='scope'){
   const seats=page.locator('[data-available=true] .ff-record-action');
   assert.equal(await seats.count(),2);await text.fill('只属于第一席的临时祝福');await next();await names();
   await step('19').getByRole('button',{name:'返回修改祝福'}).first().click();await step('18').waitFor();
   await step('18').getByRole('button',{name:'返回',exact:true}).first().click();await begin();await step('18').waitFor();
   assert.equal(await text.inputValue(),'只属于第一席的临时祝福');
   await next();await step('19').waitFor();assert.deepEqual([await who.inputValue(),await signed.inputValue()],['阿宁','小林']);
   const storage=await page.evaluate(()=>JSON.stringify({local:{...localStorage},session:{...sessionStorage},state:history.state}));
   assert(!storage.includes('只属于第一席')&&!storage.includes('阿宁'));
   await next();await step('20').waitFor();await next();await card().waitFor();await page.locator('#btn-close-card').click();
   assert.equal(await seats.count(),1);await begin();await step('18').waitFor();assert.equal(await text.inputValue(),'');
   await text.fill('只属于第二席');await next();await step('19').waitFor();
   assert.deepEqual([await who.inputValue(),await signed.inputValue()],['','']);await names('第二位','落款二');
   // The same document recovered after pagehide must not retain private drafts.
   await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
   assert.equal(await page.locator('#sheet-fields input').count(),0);
   await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
   await page.locator('#sent-heading .ff-main').waitFor();await begin();await step('18').waitFor();assert.equal(await text.inputValue(),'');
   await text.fill('再写一个仅本席的草稿');await next();await names();
   // An identity change in the shared browser session triggers existing
   // revalidation and must never show prior identity's unsent fields.
   const other=await page.context().newPage();await other.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
   await other.goto(origin+'/h5?mock_openid=gift-draft-second-owner');await other.locator('#view-home').waitFor();
   await page.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});document.dispatchEvent(new Event('visibilitychange'));});
   await page.locator('#session-stop').waitFor();assert.equal(await page.locator('#sheet-fields input').count(),0);
   assert.equal(posts.length,1);await other.close();
  }else if(mode==='unknown'){
   await text.fill(body);await next();await names();await next();await step('20').waitFor();
   let actual;
   await page.route('**/api/hope/seats/*/invite',async r=>{actual=(await r.fetch()).status();await r.abort();},{times:1});
   await next();await page.getByText(/未收到完整结果/).first().waitFor();assert.equal(actual,200);assert.equal(posts.length,1);
   const before=reads.length;
   await next();await page.getByRole('button',{name:'查看邀请卡',exact:true}).waitFor();
   assert(reads.length>before);assert.equal(posts.length,1);assert.equal(await step('18').count(),0);
   await page.getByRole('button',{name:'查看邀请卡',exact:true}).click();await card().waitFor();
   assert.equal(posts.length,1);
  }else throw Error('unknown test mode');
  assert.deepEqual(errors,[]);
  console.log(mode,'gift draft check PASS');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
