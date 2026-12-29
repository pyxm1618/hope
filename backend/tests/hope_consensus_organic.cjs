// Two isolated customers; all data, charge and OAuth identities synthetic.
const {chromium}=require('playwright'),assert=require('node:assert/strict');
(async()=>{
 const origin=process.env.HOPE_BROWSER_ORIGIN, browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true});
 try{
  for(const used of [false,true]){
   const ctx=await browser.newContext({viewport:{width:390,height:844}}), req=ctx.request;let p=await ctx.newPage();
   await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
   const json=async path=>(await req.get(origin+path)).json();
   const code=used?process.env.HOPE_TEST_CODE:'BAD_LOCAL_CODE';
   await p.goto(origin+'/q/'+code+'?mock_openid=test-organic-'+used);
   const original=await json('/api/hope/session');
   assert.equal(original.entry,'DIRECT_SCAN');let old=null;
   if(used){
    await p.locator('#daylight[open]').getByRole('button',{name:'跳过'}).click();
    await p.locator('#j-confirm:enabled').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();
    const got=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/hope/orders'&&r.request().method()==='POST');
    await p.locator('#btn-pay').click();old=(await (await got).json()).out_trade_no;
    await p.waitForFunction(()=>document.querySelector('#j-idea')?.offsetParent || document.querySelector('#pay-result')?.textContent.includes('送给朋友'));
    // Re-open checkout in the same signed session, without rescanning: a real
    // new direct scan grants a new entitlement and is NOT a consumed entry.
    await p.close();p=await ctx.newPage();await p.goto(origin+'/h5/app?view=checkout');
   }
   const blocked=await json('/api/hope/checkout/quote');assert.equal(blocked.promo_status,used?'CONSUMED':'INVALID');
   assert.equal((await json('/api/hope/session')).entry,'DIRECT_SCAN');
   const choice=p.getByRole('link',{name:'改为直接购买（不归属摊主）'});
   await choice.waitFor();assert.equal(await choice.getAttribute('href'),'/h5?buy=1');
   await choice.click();await p.locator('#j-confirm:enabled').waitFor();
   const now=await json('/api/hope/session');assert.equal(now.user_id,original.user_id);assert.equal(now.entry,'ORGANIC');
   assert.equal(now.has_promo_entitlement,false);
   const quote=await json('/api/hope/checkout/quote');assert.equal(quote.entry_source,'ORGANIC');assert.equal(quote.promo_status,'NONE');
   if(old)assert.equal((await json('/api/hope/orders/'+old)).pay_status,'PAID');
   await p.locator('#j-confirm').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();
   if(await p.locator('#confirm-dup').isVisible())await p.locator('#confirm-dup').check();
   const got=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/hope/orders'&&r.request().method()==='POST');
   await p.locator('#btn-pay').click();
   if(used){
    await p.getByRole('button',{name:'另买一份（新订单）',exact:true}).click();
    await p.locator('#sheet-submit').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
   }
   const r=await got;assert.equal(r.status(),200);
   assert.notEqual((await r.json()).out_trade_no,old);
   await p.waitForFunction(()=>document.querySelector('#j-idea')?.offsetParent || document.querySelector('#pay-result')?.textContent.includes('送给朋友'));
   await ctx.close();
  }
  // A previous unresolved promotional order remains the buyer's original order
  // even after a later invalid scan and an explicit fresh organic entry.
  const ctx=await browser.newContext(),p=await ctx.newPage(),req=ctx.request;
  await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  await p.goto(origin+'/q/'+process.env.HOPE_TEST_CODE+'?mock_openid=test-organic-pending');
  const original=await (await req.get(origin+'/api/hope/session')).json();
  const quote=await (await req.get(origin+'/api/hope/checkout/quote')).json();
  const create=await req.post(origin+'/api/hope/orders',{headers:{Origin:origin,'X-Hope-CSRF':original.csrf},data:{seat_count:2,
   quote_day:quote.quote_day,unlock_date:quote.unlock_date_default,checkout_intent:'synthetic-pending-original',
   return_entry_saved:true,agreed_after_sales:true,terms_version:quote.after_sales_terms_version,
   displayed_terms_version:await p.locator('#purchase-full .legal-copy').getAttribute('data-edition')}});
  assert(create.ok());const no=(await create.json()).out_trade_no;
  await p.goto(origin+'/q/'+process.env.HOPE_TEST_CODE+'?mock_openid=test-organic-pending');
  await p.locator('.book-pending').getByRole('button',{name:'查原单'}).waitFor();
  assert.equal(await p.locator('#j-front:visible,#daylight[open],.book-renew,.book-home').count(),0);
  assert.match(await p.locator('.book-pending').innerText(),new RegExp(no.slice(-4)));
  await p.locator('.fa-tabs [data-filter="gift"]').click();
  await p.locator('.book-empty').waitFor();
  assert.equal(await p.locator('.book-renew,.book-home,.book-pending').count(),0);
  await p.locator('.fa-tabs [data-filter="all"]').click();
  await p.locator('.book-pending').getByRole('button',{name:'查原单'}).waitFor();
  await p.goto(origin+'/q/BAD_LOCAL_CODE?mock_openid=test-organic-pending');await p.getByRole('link',{name:'改为直接购买（不归属摊主）'}).click();
  await p.locator('#j-confirm:enabled').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();
  await p.getByRole('button',{name:'核对原单',exact:true}).waitFor();
  const prior=await (await req.get(origin+'/api/hope/orders/'+no)).json();
  assert.equal(prior.pay_status,'UNPAID');assert.equal(prior.entry_source,'DIRECT_SCAN');
  assert.equal((await (await req.get(origin+'/api/hope/session')).json()).user_id,original.user_id);
  await ctx.close();
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
