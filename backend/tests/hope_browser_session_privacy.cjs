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
const html=fs.readFileSync(path.join(root,'index.html'),'utf8')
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
      const menu=p.locator('#j-navigation');
      if(await menu.getAttribute('open')===null)await menu.locator('summary').tap();
      await menu.locator('nav [data-nav="'+target+'"]').tap();
    }
    async function fixture({onceOffline=false,deferConfig=false,deferQuote=false}={}){
      const ctx=await browser.newContext({viewport:{width:390,height:780},isMobile:true,hasTouch:true});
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
          return json({entry_source:'ORGANIC',tiers:[{seat_count:2,amount_fen:1000,label:'双人',giftable_count:1}],
            unlock_date_min:'2027-06-24',unlock_date_max:'2029-12-24',unlock_date_default:'2027-12-24',after_sales_notice:'模拟报价'});
        }
        if(u.pathname.startsWith('/api/hope/invites/')){
          return json({sender_display_name:'测试朋友',already_paid_notice:'这份名额已支付',status:'CLAIMABLE',write_deadline_at:'2026-12-25T21:00:00+08:00',unlock_date:'2027-12-24'});
        }
        if(u.pathname==='/api/hope/wishes/mine'||u.pathname==='/api/hope/orders/mine')return json({items:[]});
        return r.fulfill({status:404});
      });
      return {ctx,page,started,release,quoteStarted,releaseQuote,errors,reads:()=>sessionRequests,config:()=>configBody,
        sdkRequests:()=>sdkRequests,end:()=>{session=null;}};
    }
    {
      const f=await fixture({deferConfig:true});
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
        await p.locator('#btn-unbox-skip').tap();
        await p.locator('#invite-detail').getByText('测试朋友 请你',{exact:true}).waitFor();
        assert(!JSON.stringify(await p.evaluate(()=>history.state)).includes(handoff));
        assert.equal(f.sdkRequests(),0);
        await p.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
        assert.equal(await p.locator('#invite-detail').textContent(),'');
        const prior=f.reads();
        await p.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
        await p.locator('#btn-unbox-skip').tap();
        await p.locator('#invite-detail').getByText('测试朋友 请你',{exact:true}).waitFor();
        assert(f.reads()>prior);
        await navigate(p,'checkout');
        await f.quoteStarted;
        assert(await p.locator('#checkout-controls').evaluate(el=>el.disabled),'unverified quote must not unlock checkout');
        f.releaseQuote();
        await p.waitForFunction(()=>!document.getElementById('j-confirm').disabled);
        assert(await p.locator('#checkout-controls').evaluate(el=>!el.disabled),'verified restored checkout must be usable');
        assert(await p.locator('#btn-pay').isEnabled());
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
