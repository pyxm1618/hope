const {chromium}=require("playwright"),assert=require("node:assert/strict");
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
 const origin=process.env.HOPE_BROWSER_ORIGIN;assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
 try{
 const c=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,reducedMotion:"reduce",deviceScaleFactor:1});
 await c.route("**/*",route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
 const p=await c.newPage();p.setDefaultTimeout(4000);
 const orders=[],errs=[];
 p.on('pageerror',e=>errs.push(e.message.slice(0,100)));
 p.on('response',r=>{if(r.status()>=400)errs.push([r.status(),r.request().method(),new URL(r.url()).pathname.split('/').slice(0,4).join('/')])});
 p.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/api/hope/orders'){let x=r.postDataJSON();orders.push([x.seat_count,x.unlock_date]);}});
 if(process.env.HOPE_PHASE==='read'){
   const quotes=[];
   p.on('request',r=>{if(r.url().endsWith('/api/hope/checkout/quote'))quotes.push(r.url());});
   await p.route('**/api/hope/wishes/mine?*',r=>r.abort(),{times:1});
   await p.goto(origin+'/q/RENEW_ABCDEFGHJK?mock_openid=review-visitor');
   await p.locator('#page-feedback').waitFor();
   assert.equal(await p.locator('#j-front:visible,#btn-pay:visible').count(),0);
   await p.locator('#page-retry').click();
   await p.locator('#view-home .book-renew').waitFor();
   assert.equal(await p.locator('#daylight[open],#j-front:visible,#hope-tabs').count(),0);
   assert.equal(orders.length,0);
   assert.equal(quotes.length,0);
   const before=await (await p.request.get(origin+'/api/hope/session')).json();
   assert.equal(before.entry,'DIRECT_SCAN');assert.equal(before.has_promo_entitlement,true);
   await p.getByRole('button',{name:'打开',exact:true}).click();
   await p.getByRole('button',{name:'拆开收到的礼物'}).click();
   const letter=p.getByRole('button',{name:/拆开.*阿宁/});
   await letter.waitFor();
   assert(!(await p.locator('body').innerText()).includes('不用工作的周末'));
   await letter.click();
   await p.getByText('愿你有一整个不用工作的周末',{exact:true}).waitFor();
   await p.locator('[data-design="32"] .ui-back').click();
   await p.locator('[data-design="31"] .ui-back').click();
   if(await p.locator('[data-design="30"]').isVisible())await p.locator('[data-design="30"] .ui-back').click();
   const renew=p.getByRole('button',{name:'再送礼',exact:true});
   await p.locator('.wish-book').waitFor();
   assert.equal(await p.locator('.fa-tabs,.book-home,#hope-tabs').count(),0);
   await renew.click();
   const heading=p.getByRole('heading',{name:'还想送给几位朋友？',exact:true});
   await heading.waitFor();
   assert.equal(await p.locator('#j-front:visible,#tier-list:visible,.folio-allocation:visible').count(),0);
   assert.equal(await p.locator('#j-qty').innerText(),'送出 1 份');
   assert.equal(await p.locator('[data-price]').innerText(),'5');
   await p.locator('#j-edit-order').click();await renew.waitFor();
   assert.equal(orders.length,0);
   await renew.click();await heading.waitFor();
   const after=await (await p.request.get(origin+'/api/hope/session')).json();
   assert.equal(after.user_id,before.user_id);assert.equal(after.entry,'RENEWAL');
   await p.locator('#j-show-terms').click();
   assert.equal(await p.locator('#entry-price').innerText(),'5');
   assert.match(await p.locator('#entry-window').innerText(),/30 天.*7 天/);
   assert(!await p.locator('#dup-warn-wrap').isVisible());
   await p.locator('#agree-terms').check();
   const ordered=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/hope/orders'));
   await p.locator('#btn-pay').click();
   const renewal=await (await ordered).json();
   assert.equal(renewal.entry_source,'RENEWAL');assert.equal(renewal.commission_fen,0);
   assert.equal(renewal.gift_only,true);assert.equal(renewal.seat_count,1);assert.equal(renewal.amount_fen,500);
   await p.locator('#view-sent #sent-heading .ff-main').waitFor();
   assert.equal(await p.locator('#sent-seats-list [data-available=true]').count(),1);
   assert.equal(await p.locator('#j-idea:visible,#pay-result:visible').count(),0);
   assert.equal(orders.length,1);
   if(process.env.HOPE_VISUAL_DIR){
     await require('./hope_frozen_capture.cjs')(p);
     await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/gift-only-paid.png'});
   }
   assert.deepEqual(errs,[]);return;
 }
 await p.goto(origin+'/h5?mock_openid=review-visitor');await p.locator('#j-confirm:enabled').waitFor();
 await p.locator('#j-confirm').tap();await p.locator('#j-order').waitFor();
 let prior=1;
 for(const n of [1,2,3,4,5,2,1]){
   while(prior!==n){await p.locator(prior<n?'#j-plus':'#j-minus').click();prior+=prior<n?1:-1;}
   const summary=await p.locator('#j-qty').innerText(),price=(await p.locator('#btn-pay').textContent()).match(/(?:¥|￥)\s*([\d.]+)/)[1];
   assert.equal(Number(price),5+5*n);assert(summary.includes(String(n)));
 }
 await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();
 await p.locator('#btn-pay').tap();await p.locator('#j-idea').waitFor();
 assert.equal(orders.length,1);assert.deepEqual(orders[0],[2,"2027-12-24"]);assert.deepEqual(errs,[]);
 const sheet=async (q,values=[],ok=true)=>{
   await q.locator('#input-sheet').waitFor();
   for(const [i,s] of values.entries())await q.locator('#sheet-fields input,#sheet-fields textarea').nth(i).fill(s);
   await q.locator(ok?'#sheet-submit':'#sheet-cancel').click();
 };
 const act=async (q,what)=>q.locator('[data-j-act="'+what+'"]:visible').first().click();
 await p.locator('.folio-gift-link').click();

 await p.locator('#sent-heading .ff-main').click();
 await sheet(p,['愿你唱出自己的歌']);await sheet(p,['阿宁','小林']);
 const cardPromise=p.waitForResponse(r=>r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/invite'));
 await sheet(p);
 const card=await (await cardPromise).json();assert.ok(card.share_url);
 const friend=await browser.newContext({viewport:{width:390,height:844},deviceScaleFactor:1,hasTouch:true,isMobile:true,reducedMotion:'reduce'});
 await friend.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
 const f=await friend.newPage();f.setDefaultTimeout(3500);
 f.on('pageerror',e=>errs.push(e.message.slice(0,80)));
 f.on('response',r=>{if(r.status()>=400)errs.push([r.status(),r.request().method(),new URL(r.url()).pathname.split('/').slice(0,4).join('/')])});
 const visit=new URL(card.share_url);visit.searchParams.set('mock_openid','review-guest');await f.goto(visit.href);
 assert(!((await f.locator('body').innerText()).includes('愿你唱出自己的歌')));
 await f.getByRole('button',{name:'立即领取'}).click();assert.equal(await f.locator('[data-design="23"]').count(),0);
 await f.locator('#j-idea').waitFor();
 let turns=0;f.on('request',r=>{if(r.url().includes('/ai/turn'))turns++});
 const first=process.env.HOPE_PHASE==='exhausted'?'我想在舞台上唱一首自己的歌':'我想在舞台上唱一首自己的歌，就这么写';
 await f.locator('#j-idea').fill(first);assert.equal(turns,0);await act(f,'ask');
 if(process.env.HOPE_PHASE==='exhausted'){
   for(let n=1;n<25;n++){
     await f.locator('[data-j-act="retry"]:visible:enabled').click();
   }
   await f.locator('[data-design="13"] #j-wish').waitFor();
   assert.equal(await f.locator('[data-j-act=resume]').count(),0);
   assert.match(await f.locator('.ws-ready').innerText(),/用自己的话写下愿望/);
   assert.doesNotMatch(await f.locator('.ws-ready').innerText(),/次数|用尽|用完/);
   assert.equal(await f.locator('#j-wish').inputValue(),'我想在舞台上唱一首自己的歌');
   await f.locator('#j-wish').fill('自己写的愿望');
   const saved=f.waitForResponse(r=>r.url().endsWith('/draft')&&r.request().method()!=='GET');
   await f.locator('#j-wish').blur();assert.ok((await saved).ok());
   await f.goto(origin+'/h5/app?view=home');
   await f.getByRole('button',{name:'继续写',exact:true}).click();
   await f.locator('#j-wish').waitFor();
   assert.equal(await f.locator('#j-wish').inputValue(),'自己写的愿望');
 }else{
   await act(f,'hand');
 }
 await act(f,'seal');await sheet(f,['愿你有一整个不用工作的周末','阿宁']);
 const joint=f.locator('#input-sheet[data-design="25"]');
 await joint.waitFor();
 const confirm=await joint.innerText();assert(confirm.includes('阿宁')&&confirm.includes('小林')&&confirm.includes('周末'));
 await sheet(f);
 assert.equal(turns,process.env.HOPE_PHASE==="exhausted"?25:1);assert.deepEqual(errs,[]);await f.locator('[data-j-page="06"]:visible, [data-j-act="reminder"]:visible').first().waitFor();
 if(process.env.HOPE_PHASE==="exhausted")return;
 await f.locator('[data-design="15"]').waitFor();
 assert(!await f.locator('#input-sheet').isVisible());
 const wxLookup=f.waitForResponse(r=>r.request().method()==='GET'&&new URL(r.url()).pathname.endsWith('/wechat-reminder'));
 await f.getByRole('button',{name:'设置提醒',exact:true}).click();
 const wxReceipt=await wxLookup;assert(wxReceipt.ok());
 assert.deepEqual(await wxReceipt.json(),{status:'OFF',following:null,available:false});
 await f.locator('dialog.ff-remind').getByText(/微信提醒暂未开放/).waitFor();
 assert.equal(await f.getByRole('button',{name:'开启微信提醒',exact:true}).count(),0);
 await f.getByRole('button',{name:'开启短信提醒',exact:true}).waitFor();
 await f.locator('.return-scene img').evaluate(img=>img.decode());
 await f.keyboard.press('Escape');await f.waitForTimeout(280);assert.equal(await f.locator('#input-sheet').isVisible(),false);
 const second=await browser.newContext({viewport:{width:390,height:844},deviceScaleFactor:1,isMobile:true,hasTouch:true,reducedMotion:'reduce'});
 await second.route("**/*",r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
 const w=await second.newPage();w.setDefaultTimeout(3400);
 await w.goto(origin+'/h5?mock_openid=review-solo'); await w.locator('#j-confirm:enabled').click();
 await w.locator('#j-show-terms').click();await w.locator('#agree-terms').check();await w.locator('#btn-pay').tap();await w.locator('#j-idea').fill('我想明年给妈妈做饭，就这么写');await w.locator('[data-j-act=ask]:visible').click();
 await act(w,'hand');await act(w,'seal');await sheet(w);await w.locator('[data-design="17"]:visible').waitFor();
 assert.match(await w.locator('#input-sheet').innerText(),/还有 1 份礼物可以送/);
 if(process.env.HOPE_VISUAL_DIR){
   await require('./hope_frozen_capture.cjs')(w);
   await w.screenshot({path:process.env.HOPE_VISUAL_DIR+'/17-390x844.png'});
 }
 await sheet(w,[],false);
 await w.locator('#input-sheet').waitFor({state:'hidden'});
 assert.equal(await w.getByRole('button',{name:'保存入口',exact:true}).count(),0);
 const invite=w.getByRole('button',{name:/送礼物给朋友.*1 份/});
 await invite.waitFor();
 assert.equal(await w.locator('#input-sheet').isVisible(),false);
 assert.equal(await w.locator('#share-card-modal').isVisible(),false);

 await invite.click();await w.locator('#sent-heading .ff-main').waitFor();
 assert.equal(await f.locator('[data-j-act="invite"]:visible').count(),0);
 const receipts=await w.request.get(origin+'/api/hope/orders/mine');
 assert(receipts.ok());
 const [owned]=(await receipts.json()).items;
 assert.equal(owned.product_version,2);
 const support=new URL('/h5/cases',origin);
 support.search=new URLSearchParams({role:'buyer',mode:'submit',ref:owned.out_trade_no});
 await w.goto(support.href);
 await w.locator('#message').waitFor();
 const appeal=w.locator('#message'),appealText='请'.repeat(299)+'𠮷';
 await appeal.focus();await w.keyboard.insertText(appealText);assert.equal(await appeal.inputValue(),appealText);
 await w.keyboard.insertText('再');await w.locator('#case-send').click();assert(await appeal.isVisible());assert.equal(await appeal.evaluate(field=>field.validity.valid),false);
 await appeal.fill(appealText);const [filed]=await Promise.all([w.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/case')),w.locator('#case-send').click()]);assert(filed.ok());assert.equal(filed.request().postDataJSON().message,appealText);
 assert.deepEqual(errs,[]);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
