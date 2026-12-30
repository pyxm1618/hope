'use strict';
// Ordinary browser contracts using only locally fulfilled routes, mock sessions
// and a fake JS-SDK. No request is sent to an external service.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const root=path.join(__dirname,'../app/hope/static');
const origin='https://mock-hope.invalid';
const sdk=origin+'/fixture-sdk.js';
// Use the server-rendered agreement and the independent checkout quote version.
const html=fs.readFileSync(0,'utf8')
  .replace('<!-- HOPE_WECHAT_SDK -->',`<meta name="hope-wechat-sdk" content="${sdk}">`);
const fakeSdk=`window.shareSteps=[];window.wx={
  config(){shareSteps.push('config')},
  ready(cb){Promise.resolve().then(cb)},
  updateAppMessageShareData(d){shareSteps.push(d.link)},
  updateTimelineShareData(d){shareSteps.push(d.link)}
}`;
const userA={entry:'ORGANIC',user_id:1,appid:'fixture',csrf:'csrf-a',mock:false};
const sessionPath='/api/hope/session';
const handoff='fixtureInvite001';
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
  try{
    async function navigate(p,target){
      if(target==='orders'){
        await p.locator('#view-home').getByRole('button',{name:/^(我的)?订单$/}).click();
      }else await p.goto(origin+'/h5/app?view=checkout');
    }
    async function fixture({onceOffline=false,deferConfig=false,deferQuote=false,records=[],wechat=true}={}){
      const ctx=await browser.newContext({viewport:{width:390,height:780},isMobile:true,hasTouch:true,userAgent:wechat?"Fixture WebView MicroMessenger/8.0":"Fixture Chrome"});
      const page=await ctx.newPage();
      page.setDefaultTimeout(5000);
      const errors=[];page.on('pageerror',e=>errors.push(e.message));
      let sessionRequests=0,sdkRequests=0,configBody,configReady,session=userA;
      let release=()=>{};
      const gate=deferConfig?new Promise(resolve=>{release=resolve;}):Promise.resolve();
      const started=new Promise(resolve=>{configReady=resolve;});
      let releaseQuote=()=>{},notifyQuote;
      const quoteGate=deferQuote?new Promise(resolve=>{releaseQuote=resolve;}):Promise.resolve();
      const quoteStarted=new Promise(resolve=>{notifyQuote=resolve;});
      await ctx.route('**/*',async r=>{
        const u=new URL(r.request().url());
        assert.equal(u.origin,origin,'fixture never contacts a provider');
        const json=(data,status=200)=>r.fulfill({json:data,status});
        if(u.pathname==='/h5/app')return r.fulfill({contentType:'text/html',body:html});
        if(u.pathname.startsWith('/h5/static/')){
          const file=path.resolve(root,u.pathname.slice('/h5/static/'.length));
          return file.startsWith(root+path.sep)&&fs.existsSync(file)&&fs.statSync(file).isFile()
            ? r.fulfill({path:file}) : r.fulfill({status:404});
        }
        if(u.href===sdk){sdkRequests++;return r.fulfill({contentType:'application/javascript',body:fakeSdk});}
        if(u.pathname===sessionPath){
          sessionRequests++;
          if(onceOffline&&sessionRequests===1)return json({detail:'临时服务不可用'},503);
          return session ? json(session) : r.fulfill({status:401,contentType:'text/plain',body:'login required'});
        }
        if(u.pathname==='/api/hope/jssdk-config'){
          configBody=r.request().postDataJSON();configReady();await gate;
          return json({appId:'fixture',timestamp:1,nonceStr:'fixture',signature:'mock'});
        }
        if(u.pathname==='/api/hope/checkout/quote'){
          notifyQuote();await quoteGate;
          return json({entry_source:'ORGANIC',after_sales_terms_version:process.argv[2],
            tiers:[{seat_count:2,amount_fen:1000,label:'双人',giftable_count:1}],
            unlock_date_min:'2027-06-24',unlock_date_max:'2029-12-24',unlock_date_default:'2027-12-24',after_sales_notice:'模拟报价'});
        }
        if(u.pathname.startsWith('/api/hope/invites/')){
          return json({product_version:2,recipient_label:'朋友',sender_display_name:'测试朋友',already_paid_notice:'这份名额已支付',status:'CLAIMABLE',write_deadline_at:'2026-12-25T21:00:00+08:00',unlock_date:'2027-12-24'});
        }
        if(u.pathname==='/api/hope/wishes/mine')return json({items:records,pending_orders:[]});
        if(u.pathname==='/api/hope/orders/mine')return json({items:[]});
        return r.fulfill({status:404});
      });
      return {ctx,page,started,release,quoteStarted,releaseQuote,errors,reads:()=>sessionRequests,config:()=>configBody,
        sdkRequests:()=>sdkRequests,end:()=>{session=null;}};
    }
    {
      const f=await fixture({wechat:false});
      try{
        await f.page.goto(origin+'/h5/app?view=home');
        await f.page.locator('#j-confirm:enabled').waitFor();
        assert.equal(f.sdkRequests(),0);
        assert.equal(f.config(),undefined);
      }finally{await f.ctx.close();}
    }
    const expired={experience_id:1,product_version:2,is_buyer:true,my_wish_status:'EXPIRED',
      write_window_active:false,write_deadline_at:'2026-12-25T12:00:00Z',unlock_date:'2027-12-24',
      available_count:0,is_unlocked:false,has_unlockable_content:false,sms_reminder_status:'NOT_SUBSCRIBED'};
    {
      const active={...expired,experience_id:42,available_count:1,write_window_active:true,my_wish_status:'EDITING',my_seat_id:9};
      const f=await fixture({records:[expired,active]});
      try{
        await f.page.route('**/api/hope/experiences/*/sent?all_gifts=1',r=>r.fulfill({json:{
          ...active,seats:[],write_window_ended:false,
        }}));
        await f.page.goto(origin+'/h5/app?view=home');
        const footer=f.page.locator('[data-j-page="21"]');
        const delivery=f.page.waitForRequest(r=>new URL(r.url()).pathname.endsWith('/sent'));
        await footer.getByRole('button',{name:'送礼物给朋友',exact:true}).click();
        assert.equal(new URL((await delivery).url()).pathname,'/api/hope/experiences/42/sent');
        await f.page.locator('#view-sent').waitFor();
        assert.deepEqual(f.errors,[]);
      }finally{await f.ctx.close();}
    }
    // Only a confirmed empty archive goes shopping. Unresolved transactions
    // stay visible without enabling a second purchase or taking over a wish.
    for(const mode of ['mixed','multiple','unknown']){
      const f=await fixture({wechat:false});
      try{
        const p=f.page,quotes=[],writes=[];
        const orders=['ONE','TWO'].map(key=>({out_trade_no:'DEMO_ORDER_'+key,pay_status:'UNPAID',seat_count:2,amount_fen:1000}));
        p.on('request',r=>{
          if(r.url().endsWith('/checkout/quote'))quotes.push(r.url());
          if(r.method()!=='GET')writes.push(r.method());
        });
        const active={...expired,my_seat_id:9,write_window_active:true,my_wish_status:'EDITING',available_count:1};
        await p.route('**/api/hope/wishes/mine?*',r=>r.fulfill({json:mode==='unknown'?{items:[]}:{
          items:mode==='mixed'?[active]:[],pending_orders:mode==='mixed'?orders.slice(0,1):orders,has_pending_order:true,
        }}));
        await p.route('**/api/hope/orders/mine*',r=>r.fulfill({json:{
          items:mode==='mixed'?orders.slice(0,1):orders,recovery_evaluated_at:'2026-12-24T10:00:00+08:00',
        }}));
        await p.goto(origin+'/h5/app?view=home');
        if(mode==='mixed'){
          await p.locator('.wish-leaf').getByRole('button',{name:'继续写'}).waitFor();
          assert.equal(await p.locator('.book-renew').count(),0);
          await p.locator('.book-pending').click();await p.locator('.j-customer-order').waitFor();
          await p.getByText(orders[0].out_trade_no,{exact:true}).waitFor();
        }else if(mode==='multiple'){
          await p.locator('.purchases').waitFor();
          for(const order of orders)await p.getByText(order.out_trade_no,{exact:true}).waitFor();
        }else await p.locator('#page-retry').waitFor();
        assert.equal(await p.locator('#j-front:visible,#daylight[open],.book-renew:visible,#btn-pay:visible').count(),0);
        assert.deepEqual(quotes,[]);assert.deepEqual(writes,[]);assert.deepEqual(f.errors,[]);
      }finally{await f.ctx.close();}
    }
    for(const record of [expired,{...expired,product_version:2,has_unlockable_content:true,received_notes_count:1},
        {...expired,product_version:2,write_window_active:true,my_wish_status:'EDITING',available_count:1}]){
      const f=await fixture({records:[record]});
      try{
        await f.page.goto(origin+'/h5/app?view=home');
        const archive=f.page.locator('[data-j-page="21"]:visible');
        await archive.waitFor();
        assert.equal(await f.page.title(),'我的愿望 · 时光存折');
        for(const width of [320,390,430]){
          await f.page.setViewportSize({width,height:780});
          assert(await f.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        }
        const copy=await archive.innerText();
        if(record===expired){
          assert.match(copy,/填写已截止/);
          assert.doesNotMatch(copy,/今晚的礼物|开封|短信|我送出的愿望|2027/);
          await archive.getByRole('button',{name:'订单'}).waitFor();
          assert.equal(await archive.locator('.fa-tabs,.book-tools').count(),0);
        }else if(record.has_unlockable_content){
          assert.match(copy,/有一封来信/);
          assert.equal(await archive.getByRole('link',{name:'隐私政策'}).count(),0);
        }else{
          await archive.getByRole('button',{name:'送礼物给朋友',exact:true}).waitFor();
          assert.doesNotMatch(copy,/订阅短信|开封时发短信提醒我|查看微信提醒状态/);
        }
        const shares=await f.page.evaluate(()=>{
          const titles=[];
          const share=window.HopeNativeShare({browserOrigin:location.origin,onHint(){}});
          share.bind({updateAppMessageShareData:data=>titles.push(data.title)},()=>true);
          share.set('/h5/c/fixtureInvite001');
          return titles;
        });
        assert.deepEqual(shares,['时光存折','时光存折 · 邀你一起许愿']);
        assert.deepEqual(f.errors,[]);
      }finally{await f.ctx.close();}
    }
    {
      const f=await fixture({deferConfig:true,records:[expired]});
      try{
        const u=origin+'/h5/app?view=home';
        await f.page.goto(u);
        await f.started;
        await navigate(f.page,'orders');
        await f.page.locator('#view-orders').waitFor();
        f.release();
        await f.page.waitForFunction(()=>window.shareSteps?.length===3);
        assert.equal(f.page.url(),u);
        assert.equal(f.config().page_url,u);
        assert.deepEqual(await f.page.evaluate(()=>window.shareSteps),
          ['config',origin+'/h5/share',origin+'/h5/share']);
        assert.deepEqual(f.errors,[]);
      }finally{f.release();await f.ctx.close();}
    }
    for(const delimiter of ['#','?']){
      const f=await fixture({onceOffline:true,deferQuote:true});
      try{
        const p=f.page;
        await p.goto(origin+'/h5/app'+delimiter+'view=invite&token='+handoff);
        await p.locator('#page-retry').waitFor();
        assert.equal(p.url(),origin+'/h5/app');
        await p.locator('#page-retry').tap();
        await p.locator('#invite-detail').getByText('测试朋友',{exact:true}).waitFor();
        assert(!JSON.stringify(await p.evaluate(()=>history.state)).includes(handoff));
        assert.equal(f.sdkRequests(),0);
        await p.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
        assert.equal(await p.locator('#invite-detail').textContent(),'');
        const prior=f.reads();
        await p.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
        await p.locator('#invite-detail').getByText('测试朋友',{exact:true}).waitFor();
        assert(f.reads()>prior);
        await navigate(p,'checkout');
        await f.quoteStarted;
        assert(await p.locator('#checkout-controls').evaluate(el=>el.disabled),'unverified quote must not unlock checkout');
        f.releaseQuote();
        await p.waitForFunction(()=>!document.getElementById('j-confirm').disabled);
        assert(await p.locator('#checkout-controls').evaluate(el=>!el.disabled),'verified restored checkout must be usable');
        assert(await p.locator('#j-show-terms').isEnabled());
        f.end();
        await navigate(p,'checkout');
        await p.locator('#session-stop').waitFor();
        assert(await p.locator('#checkout-controls').evaluate(el=>el.disabled),'expired identity leaves controls disabled');
        assert.equal(await p.locator('#invite-detail').textContent(),'');
        assert.equal(await p.locator('#session-reenter').getAttribute('href'),'/h5');
        assert.deepEqual(f.errors,[]);
      }finally{f.releaseQuote();await f.ctx.close();}
    }
    console.log('Fake-SDK public shares, private URL cleanup, retry and session lifecycle PASS');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
