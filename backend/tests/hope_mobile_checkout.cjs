'use strict';
// All transport goes to the loopback mock merchant. Read-only JS bridge spy never opens a real cashier.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('node:fs');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
 const errors=[];let created=0;
 async function enter(who,bridgeOnly=false,skew=0,keepStorage=false){
   const ctx=await browser.newContext({isMobile:true,hasTouch:true,viewport:{width:320,height:693}});
   await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
   const p=await ctx.newPage();p.setDefaultTimeout(7000);p.on('pageerror',e=>errors.push(e.message));
   p.on('request',r=>{if(r.method()==='POST' && new URL(r.url()).pathname==='/api/hope/orders')created++;});
   await p.clock.setFixedTime(new Date(Date.parse(process.env.HOPE_BROWSER_NOW)+skew));
   await p.addInitScript(keep=>{
     if(!keep)Object.defineProperty(window,'sessionStorage',{get(){throw Error('Storage unavailable');}});
     window.bridgeCalls=0;
   },keepStorage);
   if(bridgeOnly)await p.route('**/api/hope/session',async route=>{
     const resp=await route.fetch();await route.fulfill({json:{...await resp.json(),mock:false}});
   });
   // Direct checkout must recover a real pending or recent order even
   // when the buyer did not enter through the archive.
   await p.goto(origin+'/h5?buy=1&mock_openid='+who);
   await p.locator('#j-confirm:enabled:visible,.wish-leaf:visible').first().waitFor();return p;
 }
 async function checkedOrder(route){
   const response=await route.fetch();
   assert.equal(response.status(),200,route.request().method()+' checkout must succeed before fixture changes');
   const order=await response.json();
   assert.match(order.out_trade_no,/^HP/);
   assert.equal(order.pay_status,'UNPAID');
   if(route.request().method()==='POST'){
     assert.equal(order.cashier_eligible,true);
     assert(order.cashier_ttl_ms>0 && order.pay_params && Object.keys(order.pay_params).length);
   }
   return order;
 }
 const pay=async p=>{if(!await p.locator('#j-order').isVisible()&&await p.locator('#j-front').isVisible())await p.locator('#j-confirm:enabled').tap();if(!await p.locator('#j-review').isVisible())await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').tap();};
 const action=(p,name)=>p.getByRole('button',{name,exact:true});
 const finished=p=>p.waitForFunction(()=>!document.querySelector('#checkout-controls').disabled);
 try{
   const day=86400000;
   if(process.env.HOPE_RESTORE_ORDER){
     const p=await enter('original-reload-cancel',true,0,true);
     const refs=new Set();
     await p.route(/\/api\/hope\/orders(?:\/HP[A-Za-z0-9]+)?$/,async r=>{
       const order=await checkedOrder(r);refs.add(order.out_trade_no);
       await r.fulfill({json:{...order,mock:false}});
     });
     await p.evaluate(()=>{window.WeixinJSBridge={invoke(name,args,cb){window.bridgeCalls++;cb({err_msg:'get_brand_wcpay_request:ok'});}};});
     await p.locator('#j-confirm').tap();await p.locator('[data-scene=friends]').tap();
     await p.locator('#j-plus').tap();
     await pay(p);await finished(p);
     assert.equal(await p.evaluate(()=>window.bridgeCalls),1);
     assert.equal(created,1);
     await p.reload();
     await action(p,'核对上次订单').tap();
     await p.evaluate(()=>{window.WeixinJSBridge={invoke(name,args,cb){window.bridgeCalls++;cb({err_msg:'get_brand_wcpay_request:cancel'});}};});
     await action(p,'核对原单').tap();await p.locator('#sheet-submit').tap();
     await p.locator('#j-review[open]').waitFor();
     assert(await p.locator('#btn-pay').isDisabled());
     assert.equal(await p.locator('#agree-terms').isChecked(),false);
     await p.locator('#agree-terms').check();await p.locator('#btn-pay').tap();
     const returned=p.locator('#j-order #j-show-terms:enabled');
     await returned.waitFor();
     assert.equal(await p.locator('#j-qty').innerText(),'送出 4 份');
     assert.equal(await returned.textContent(),'下一步　¥25');
     assert.equal(await p.locator('#checkout-total').textContent(),'¥25.00');
     assert.equal(await p.locator('#tier-list [aria-pressed=true]').count(),0);
     assert.equal(await p.locator('#agree-terms').isChecked(),false);
     assert.equal(created,1);
     // With no wishes yet, returning via the archive now opens the sole
     // pending order. Back past both routes to revisit the original checkout.
     await p.locator('#j-edit-order').tap();await p.locator('#front-back').tap();
     await action(p,'查原单').waitFor();await p.evaluate(()=>history.go(-2));
     // Delay only the identity GET following the order read.
     await action(p,'核对上次订单').waitFor();
     let release;
     const held=new Promise(ok=>{release=ok;});
     await p.route('**/api/hope/session',async r=>{await held;await r.abort();},{times:1});
     const identity=p.waitForRequest('**/api/hope/session');
     try{
       await action(p,'核对上次订单').tap();await identity;
       const pending=p.locator('#pay-result');
       await pending.locator('summary').tap();
       assert.equal(await pending.getByRole('textbox',{name:'完整原单编号'}).inputValue(),[...refs][0]);
       assert.equal(await pending.locator('.j-pending-reference span').count(),0);
       assert.doesNotMatch(await pending.innerText(),/undefined|NaN|¥—/);
       await p.locator('#j-order[data-payment-state="DELAYED"]').waitFor({timeout:12000});
       assert(await action(p,'查询结果').isEnabled());assert(await action(p,'订单').isEnabled());
       assert(await p.locator('#btn-pay').isHidden());
       assert.equal(await action(p,'核对原单').count(),0);
     }finally{release();}
     await action(p,'查询结果').tap();
     await action(p,'核对原单').waitFor();
     await p.locator('#pay-result summary').tap();
     await p.locator('#pay-result').getByText('5 人 · ¥25',{exact:true}).waitFor();
     assert.equal(await p.evaluate(()=>window.bridgeCalls),1);
     assert.equal(refs.size,1);assert.equal(created,1);assert.deepEqual(errors,[]);
     return;
   }
   if(process.env.HOPE_CAPACITY_ORDER){
     const ref=process.env.HOPE_CAPACITY_ORDER;
     const url=origin+'/api/hope/orders/'+ref;
     for(const prior of [false,true]){
       const p=await enter(prior?'slow-phone-expired':'full-new-buyer',true);
       await p.evaluate(()=>{window.WeixinJSBridge={invoke(k,args,cb){window.bridgeCalls++;cb({err_msg:'cancel'});}};});
       const response=p.waitForResponse(prior?url:origin+'/api/hope/orders');
       await pay(p);
       const result=await response;
       assert.equal(result.status(),prior?200:503);
       await p.locator('#pay-result').getByText(prior?/许愿服务暂时满额，已暂停付款/:/许愿服务暂时满额，已暂停新订单/).waitFor();
       if(prior){
         const refreshed=p.waitForResponse(url);
         await action(p,'查询结果').tap();
         for(const r of [result,await refreshed]){
           assert.equal(r.status(),200);
           const order=await r.json();
           assert.equal(order.out_trade_no,ref);
           assert.equal(order.prepay_stage,'AI_CAPACITY');
           assert.equal(order.cashier_eligible,false);
           assert.equal(order.prepay_retry_available,false);
           assert.equal(order.pay_params,null);
         }
         assert.equal(await action(p,'核对原单').count(),0);
         assert.equal(await action(p,'重新准备这笔原单').count(),0);
       }
       assert.equal(created,1);
       assert.equal(await p.evaluate(()=>window.bridgeCalls),0);
       await p.context().close();
     }
     assert.deepEqual(errors,[]);return;
   }
   if(process.env.HOPE_CLOCK_SIGNAL){
     const base=process.env.HOPE_CLOCK_SIGNAL;
     const p=await enter('slow-phone-delayed-bridge',true,-365*day);
     const checks=[];
     await p.route(/\/api\/hope\/orders(?:\/HP[A-Za-z0-9]+)?$/,async r=>{
       const d=await checkedOrder(r);if(r.request().method()==='GET')checks.push(d.cashier_eligible);
       await r.fulfill({json:{...d,mock:false}});
     });
     await p.evaluate(()=>{
       const add=document.addEventListener.bind(document);
       document.addEventListener=(key,...args)=>{if(key==='WeixinJSBridgeReady')window.waitingBridge=true;return add(key,...args);};
     });
     await pay(p);await p.waitForFunction(()=>window.waitingBridge);
     fs.writeFileSync(base+'.ready','ready');
     for(let i=0;!fs.existsSync(base+'.advanced')&&i<200;i++)await new Promise(r=>setTimeout(r,10));
     assert(fs.existsSync(base+'.advanced'),'pytest advances only the server clock');
     await p.evaluate(()=>{window.WeixinJSBridge={invoke(k,args,cb){window.bridgeCalls++;cb({err_msg:'cancel'});}};document.dispatchEvent(new Event('WeixinJSBridgeReady'));});
     await finished(p);assert.equal(await p.evaluate(()=>window.bridgeCalls),0);assert(checks.includes(false));assert.deepEqual(errors,[]);return;
   }
   if(process.env.HOPE_EXPIRY_STAGE){
     const fresh=await enter('slow-phone-expired',false,-365*day);
     if(process.env.HOPE_EXPIRY_STAGE==='create'){
       await fresh.route('**/api/hope/mock/pay-success/*',r=>r.abort('failed'));
       await pay(fresh);await finished(fresh);assert.equal(created,1);
     }else{
       const read=fresh.waitForResponse(r=>/\/api\/hope\/orders\/HP/.test(new URL(r.url()).pathname));
       await pay(fresh);const order=await (await read).json();await finished(fresh);
       assert.equal(order.pay_status,'UNPAID');assert.equal(order.cashier_eligible,false);assert.equal(order.cashier_ttl_ms,0);
       assert.equal(created,0);assert.equal(await action(fresh,'核对原单').count(),0);
     }
     assert.deepEqual(errors,[]);return;
   }
   const p=await enter('test-mobile-consent',false,-365*day);
   let release,atLookup;const pending=new Promise(r=>release=r),waiting=new Promise(r=>atLookup=r);
   await p.route('**/api/hope/orders/mine',async r=>{atLookup();await pending;await r.continue();},{times:1});
   await pay(p);await waiting;
   for(const l of [p.locator('#tier-list button').last(),p.locator('#unlock-date'),p.locator('#agree-terms'),p.locator('#confirm-dup')])assert(await l.isDisabled());
   // A mobile date picker may dispatch a queued change after the first tap.
   await p.evaluate(()=>{document.querySelector('#agree-terms').checked=false;document.querySelector('#unlock-date').value=document.querySelector('#unlock-date').min;});
   release();await finished(p);
   await p.locator('#pay-result').getByText(/已停止支付/).waitFor();
   assert.equal(created,0,'never charge without unchanged consent');
   await p.getByRole('button',{name:'返回结账核对',exact:true}).tap();
   // Real mock charge commits, then the mobile client loses the acknowledgement.
   await p.route('**/api/hope/mock/pay-success/*',async r=>{const paid=await r.fetch();assert(paid.ok());await r.abort('failed');},{times:1});
   await pay(p);await finished(p);assert.equal(created,1);
   await p.context().close();
   const returned=await enter('test-mobile-consent',false,365*day);
   await returned.locator('.wish-leaf').waitFor();
   assert.equal(created,1,'fresh WeChat browser with no local marker restores the verified paid order');
   await action(returned,'订单').tap();await returned.locator('.j-order-number').waitFor();
   assert.equal(await returned.locator('.j-payment-status').innerText(),'已支付');
   await returned.locator('.purchases .ui-back').tap();
   await action(returned,'再送礼').tap();await returned.locator('#j-show-terms:enabled').waitFor();
   // Even if storage is unavailable and the gift payment receipt is lost,
   // refreshing the checkout must recover records, never offer another charge.
   await returned.route('**/api/hope/mock/pay-success/*',async r=>{
     const paid=await r.fetch();assert(paid.ok());await r.abort('failed');
   },{times:1});
   await pay(returned);await action(returned,'查询结果').waitFor();
   await returned.reload();await returned.locator('.wish-leaf').first().waitFor();
   assert.equal(await returned.locator('.wish-leaf').count(),2);
   assert.equal(await returned.locator('#j-order:visible,#btn-pay:visible').count(),0);
   await action(returned,'订单').tap();await returned.locator('.j-order-number').first().waitFor();
   assert.deepEqual(await returned.locator('.receipt-heading strong').allInnerTexts(),['¥5','¥10']);
   assert.equal(created,2,'an explicit new gift purchase is permitted');
   // A provider-review incident is not an invitation to buy again. This response
   // fixture represents the already-recorded anomaly; no provider is contacted.
   const review=await enter('test-manual-review');
   const held={out_trade_no:'LOCAL-REVIEW-1',pay_status:'ANOMALY_REVIEW',seat_count:2,amount_fen:1000,
     created_at:process.env.HOPE_BROWSER_NOW,unlock_date:'2027-12-24',entry_source:'ORGANIC'};
   await review.route('**/api/hope/orders/mine',r=>r.fulfill({json:{items:[held]}}));
   await review.route('**/api/hope/orders/LOCAL-REVIEW-1',r=>r.fulfill({json:held}));
   const priorCreated=created;await pay(review);await review.locator('#pay-result').getByText(/付款待核实/).waitFor();
   assert.equal(created,priorCreated);assert.equal(await action(review,'另买一份（新订单）').count(),0);
   // A risk-held, previously prepared original exposes only its read path.
   const heldBuyer=await enter('test-ready-risk-hold',true);
   const risk={...held,out_trade_no:'LOCAL-HOLD-2',pay_status:'UNPAID',prepay_stage:'REVIEW_ONLY',
     cashier_eligible:false,cashier_ttl_ms:0,prepay_retry_available:false,pay_params:null};
   await heldBuyer.route('**/api/hope/orders/mine',r=>r.fulfill({json:{items:[risk]}}));
   await heldBuyer.route('**/api/hope/orders/LOCAL-HOLD-2',r=>r.fulfill({json:risk}));
   const beforeRisk=created;
   await pay(heldBuyer);await heldBuyer.locator('#pay-result').getByText(/原订单暂停继续支付/).waitFor();
   assert.equal(created,beforeRisk);assert.equal(await heldBuyer.evaluate(()=>window.bridgeCalls),0);
   assert.equal(await action(heldBuyer,'核对原单').count(),0);
   assert.equal(await action(heldBuyer,'重新准备这笔原单').count(),0);
   assert.equal(await action(heldBuyer,'查询结果').count(),1);
   // Terminal states with leftover synthetic pay params must never call the bridge, even in the presence of one.
   for(const state of ['PAID','CLOSED','REFUNDED','ANOMALY_REVIEW','EXPIRED_UNPAID','INCOMPLETE_UNPAID']){
     const probe=await enter('test-terminal-'+state,true,-365*day);
     await probe.evaluate(()=>{window.WeixinJSBridge={invoke(name,args,callback){window.bridgeCalls++;callback({err_msg:'cancel'});}};});
     await probe.route('**/api/hope/orders',async r=>{
       const ord=await checkedOrder(r);
       ord.mock=false;
       if(state==='EXPIRED_UNPAID'){ord.cashier_eligible=false;ord.cashier_ttl_ms=0;}
       else if(state==='INCOMPLETE_UNPAID')ord.pay_params={};
       else ord.pay_status=state;
       await r.fulfill({json:ord});
     });
     await pay(probe);await finished(probe);
     assert.equal(await probe.evaluate(()=>window.bridgeCalls),0,state+' must be read-only');
     await probe.context().close();
   }
   // Positive contract seam: only fresh, payable re-check results open the
   // stub once. The stub reports OK but the server still says UNPAID.
   const positive=await enter('test-valid-bridge',true,365*day);
   await positive.evaluate(()=>{window.WeixinJSBridge={invoke(name,args,callback){window.bridgeCalls++;callback({err_msg:'get_brand_wcpay_request:ok'});}};});
   await positive.route(/\/api\/hope\/orders(?:\/HP[A-Za-z0-9]+)?$/,async r=>{
     await r.fulfill({json:{...await checkedOrder(r),mock:false}});
   });
   await pay(positive);await finished(positive);
   assert.equal(await positive.evaluate(()=>window.bridgeCalls),1);
   await positive.locator('#pay-result').getByText(/付款结果还在确认中/).first().waitFor();
   assert.equal(await action(positive,'核对原单').count(),0);
   assert(await positive.locator('#btn-pay').isHidden());
   // Unknown upstream state cannot reopen a cashier, even with cached parameters.
   await positive.route(/\/api\/hope\/orders\/HP[A-Za-z0-9]+$/,async r=>{
     await r.fulfill({json:{...await checkedOrder(r),mock:false,unpaid_confirmed:false}});
   },{times:1});
   const unknown=positive.waitForResponse(r=>/\/api\/hope\/orders\/HP/.test(r.url()));
   await action(positive,'查询结果').tap();await unknown;
   await positive.locator('#j-order[data-payment-state="UNPAID"]').waitFor();
   assert.equal(await action(positive,'核对原单').count(),0);
   assert.equal(await positive.evaluate(()=>window.bridgeCalls),1);
   // Explicit cancellation AND a fresh NOTPAY restore the original selection.
   await positive.evaluate(()=>{window.WeixinJSBridge.invoke=(name,args,cb)=>{window.bridgeCalls++;cb({err_msg:'get_brand_wcpay_request:cancel'});};});
   const beforeResume=created;
   await action(positive,'查询结果').tap();
   await action(positive,'核对原单').tap();await positive.locator('#sheet-submit').tap();
     await positive.locator('#j-review[open]').waitFor();
     assert(await positive.locator('#btn-pay').isDisabled());
     assert.equal(await positive.locator('#agree-terms').isChecked(),false);
     await positive.locator('#agree-terms').check();await positive.locator('#btn-pay').tap();
   await positive.locator('#j-order #j-show-terms:enabled').waitFor();
   assert.equal(await positive.evaluate(()=>window.bridgeCalls),2);
   assert.equal(await positive.locator('#agree-terms').isChecked(),false);
   assert.equal(await positive.locator('[data-scene=couple]').getAttribute('aria-pressed'),'true');
   assert.equal(created,beforeResume);
   // Slow response exhausts the server budget even though the handset is a year behind.
   const spent=await enter('test-spent-budget',true,-365*day);
   await spent.evaluate(()=>{window.WeixinJSBridge={invoke(){window.bridgeCalls++;}};});
   await spent.route('**/api/hope/orders',async r=>{
     const ord=await checkedOrder(r);await new Promise(resolve=>setTimeout(resolve,120));
     await r.fulfill({json:{...ord,mock:false,cashier_eligible:true,cashier_ttl_ms:30}});
   });
   await pay(spent);await finished(spent);assert.equal(await spent.evaluate(()=>window.bridgeCalls),0);
   // The WeChat bridge becoming available after the user navigates away cannot open a cashier.
   const late=await enter('test-late-bridge',true);
   await late.route('**/api/hope/orders',async r=>{await r.fulfill({json:{...await checkedOrder(r),mock:false}});});
   await late.evaluate(()=>{
     const orig=document.addEventListener.bind(document);
     document.addEventListener=(name,...args)=>{if(name==='WeixinJSBridgeReady')window.waitingBridge=true;return orig(name,...args);};
   });
   await pay(late);await late.waitForFunction(()=>window.waitingBridge);
   await late.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
   assert(await late.locator('body').evaluate(b=>b.hasAttribute('data-checking-identity')));
   await late.evaluate(()=>{window.WeixinJSBridge={invoke(){window.bridgeCalls++;}};document.dispatchEvent(new Event('WeixinJSBridgeReady'));});
   assert(await late.locator('#checkout-controls').evaluate(fieldset=>fieldset.disabled));
   assert.equal(await late.evaluate(()=>window.bridgeCalls),0);
   await late.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
   await finished(late);assert.equal(await late.evaluate(()=>window.bridgeCalls),0);
   assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
