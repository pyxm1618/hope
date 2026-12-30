'use strict';
// Browser-only consumer actions against the local server. The parent pytest controls
// the synthetic clock between phases; no clock-control/OTP endpoint exists in the app.
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN, phase=process.env.HOPE_PHASE, file=process.env.HOPE_TEST_STATE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const state=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{};
const visual=process.env.HOPE_VISUAL_DIR;
const reduced=process.env.HOPE_VELVET_REDUCED==='1';
const button=(page,name)=>page.getByRole('button',{name,exact:true});
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
  const errs=[];
  async function enter(identity,path='/h5',beforeGoto=null){
    const ctx=await browser.newContext({viewport:{width:360,height:730},hasTouch:true,isMobile:true,locale:'zh-CN',reducedMotion:reduced?'reduce':'no-preference'});
    await ctx.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){errs.push('unexpected external request');return r.abort();}return r.continue();});
    const p=await ctx.newPage();await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));p.setDefaultTimeout(7000);
    p.on('pageerror',e=>errs.push(e.message));
    await p.addInitScript(()=>{
      window.velvetEvents=[];
      const capture=new MutationObserver(list=>{for(const change of list){
        const attr=change.target.getAttribute('data-velvet-motion');
        if(attr)window.velvetEvents.push([change.target.id,attr]);
      }});
      capture.observe(document,{subtree:true,attributes:true,attributeFilter:['data-velvet-motion']});
    });
    if(beforeGoto)await beforeGoto(p);
    const u=new URL(path,origin);assert.equal(u.origin,origin);u.searchParams.set('mock_openid','life-'+identity);
    await p.goto(u.href,beforeGoto?{waitUntil:'domcontentloaded'}:{});await p.locator('#page-views').waitFor({state:'attached'});
    if(/^\/h5\/[cgb]\//.test(u.pathname))assert.equal(p.url(),origin+'/h5/app');
    return p;
  }
  const j=(p,n)=>p.locator('article[data-j-page="'+n+'"]:visible');
  async function tap(p,name){
    let b=button(p,name).first();
    if(!await b.count()){
      await p.getByRole('button',{name,exact:true,includeHidden:true}).first().waitFor({state:'attached'});
      const summary=p.locator('details:not([open])').filter({hasText:name}).locator(':scope > summary:visible').first();
      if(!await b.count()&&await summary.count())await summary.tap();
    }
    await b.tap();
  }
  async function text(p,str){await p.getByText(str,{exact:false}).first().waitFor();}
  try{

    if(phase==='vendor-apply'){
      const seller=await enter('seller');
      const mutations=[];
      seller.on('request',r=>{if(new URL(r.url()).pathname==='/api/hope/vendor/activation/apply')mutations.push(r);});
      await seller.goto(origin+'/h5/activate#'+process.env.HOPE_TEST_INVITE);
      const activation=j(seller,'33');
      await activation.locator('#stall-name').getByText('测试花摊',{exact:true}).waitFor();
      const inset=()=>activation.evaluate(el=>parseFloat(getComputedStyle(el).paddingTop));
      assert.equal(await inset(),16);
      await seller.evaluate(()=>document.documentElement.style.setProperty('--hope-safe-top','28px'));
      assert.equal(await inset(),28);
      await seller.evaluate(()=>document.documentElement.style.removeProperty('--hope-safe-top'));
      assert.match(await seller.locator('#stall').innerText(),new RegExp(process.env.HOPE_TEST_CODE));
      assert.equal(seller.url(),origin+'/h5/activate');
      await seller.locator('#apply').tap();await text(seller,'同意收款登记');
      assert.equal(mutations.length,0);
      await seller.locator('#agree').check();await seller.locator('#apply').tap();
      await seller.locator('#private-code').getByText(/核对码：[A-Z0-9]{10}/).waitFor();
      state.short=(await seller.locator('#private-code').innerText()).split('：').at(-1);
      assert.equal(mutations.length,1);
      fs.writeFileSync(file,JSON.stringify(state));
    }else if(phase==='vendor-sale'){
      const ordinary=await enter('ordinary','/vendor');await text(ordinary,'尚未绑定应用');
      assert.equal(await ordinary.locator('body[data-j-customer]').count(),0);
      assert.equal(await ordinary.locator('img[alt="公开推广码"]').count(),0);
      const firstSeller=await enter('seller','/vendor');
      await tap(firstSeller,'查看推广订单');
      await j(firstSeller,'35').getByText('当前已绑定，尚无推广成交。',{exact:true}).waitFor();
      await firstSeller.context().close();
      // Exercise one real touch spanning the opening animation. Holding the
      // movie response keeps natural playback completion from masking a lost tap.
      let releaseFilm;const heldFilm=new Promise(ok=>{releaseFilm=ok}), intro=[];
      const scan=await enter('scan','/q/'+process.env.HOPE_TEST_CODE,async page=>{
        page.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/api/hope/checkout/intro')intro.push(r);});
        // Pause real CSS animations at the opening mutation, not after a
        // round trip from Node; even a busy CI renderer tests the first frame.
        await page.addInitScript(()=>{
          const opening=new MutationObserver(()=>{
            const dialog=document.getElementById('daylight');
            if(!dialog?.open)return;
            opening.disconnect();
            for(const animation of dialog.getAnimations()){animation.pause();animation.currentTime=0;}
          });
          opening.observe(document,{subtree:true,attributes:true,attributeFilter:['open']});
        });
        await page.route('**/j/assets/daylight.mp4',async r=>{await heldFilm;await r.continue().catch(()=>{});});
      });
      try{
        const film=scan.locator('#daylight[open]');await film.waitFor();
        const touch=await scan.context().newCDPSession(scan);
        const point=await film.evaluate(dialog=>{
          const button=dialog.querySelector('#daylight-play');
          window.trustedFilmClick=false;
          button.addEventListener('click',e=>{window.trustedFilmClick=e.isTrusted;},{once:true});
          const animations=dialog.getAnimations();
          const bounds=button.getBoundingClientRect(),x=bounds.x+bounds.width/2,y=bounds.bottom-2;
          return {x,y,hit:document.elementFromPoint(x,y)?.id,paused:animations.some(a=>a.playState==='paused'&&a.currentTime===0)};
        });
        assert.equal(point.paused,true,'the opening animation must be sampled at its real first frame');
        assert.equal(point.hit,'daylight-play','the finger must start on the actual play button');
        await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:point.x,y:point.y}]});
        await film.evaluate(dialog=>{
          for(const animation of dialog.getAnimations())animation.finish();
        });
        await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        await scan.waitForFunction(()=>window.trustedFilmClick);
        assert.equal(intro.length,0,'a tap alone must not consume the first viewing');
        assert(await film.locator('#daylight-skip').isHidden());
        const receipt=scan.waitForResponse(r=>r.url().endsWith('/checkout/intro')&&r.ok());
        releaseFilm();
        await film.locator('#daylight-skip').tap();
        await film.waitFor({state:'hidden'});
        assert.equal((await (await receipt).json()).play,true);
        assert.equal(intro.length,1);
        await touch.detach();
      }finally{releaseFilm();}
      await j(scan,'01').locator('#j-confirm:enabled').tap();
      await j(scan,'02').locator('#j-show-terms').tap();await j(scan,'02').locator('#agree-terms').check();await j(scan,'02').locator('#btn-pay').tap();
      await scan.locator('.folio-gift-link').waitFor();
      const seller=await enter('seller','/vendor');
      const dash=j(seller,'34');await dash.getByRole('heading',{name:'测试花摊',exact:true}).waitFor();
      const qr=dash.locator('img[alt="公开推广码"]');await qr.waitFor();
      assert.equal(new URL(await qr.getAttribute('src'),origin).pathname,'/api/hope/vendor/promotion/'+process.env.HOPE_TEST_CODE+'/qr.png');
      await dash.getByRole('button',{name:'昨天',exact:true}).tap();
      await dash.getByRole('button',{name:'昨天',exact:true,pressed:true}).waitFor();
      await tap(seller,'查看推广订单');await j(seller,'35').getByText('此时段暂无推广成交',{exact:false}).waitFor();
      await j(seller,'35').getByLabel('筛选付款时间').focus();
      await j(seller,'35').getByLabel('筛选付款时间').selectOption('today');
      const filtered=j(seller,'35');
      // Wait for Today's successful response; yesterday's disabled stale
      // controls must not be able to submit Today’s commission filter.
      await filtered.locator('.j-order-disclosure > summary').first().waitFor();
      assert.equal(await filtered.getByLabel('筛选付款时间').inputValue(),'today');
      assert.equal(await filtered.getByLabel('筛选付款时间').evaluate(el=>el===document.activeElement),true);
      await filtered.getByLabel('筛选佣金状态').focus();
      await filtered.getByLabel('筛选佣金状态').selectOption('CANCELLED');
      await filtered.getByText('此筛选暂无记录',{exact:false}).waitFor();
      assert.equal(await filtered.getByLabel('筛选佣金状态').evaluate(el=>el===document.activeElement),true);
      await filtered.getByLabel('筛选佣金状态').selectOption('');

      const reference=j(seller,'35').locator('.j-order-disclosure > summary').first();
      await reference.tap();
      const feedback=j(seller,'35').getByRole('link',{name:'反馈或查看工单'});
      await feedback.waitFor();
      const id=await j(seller,'35').getByRole('textbox',{name:'完整查询编号'}).inputValue();
      assert.ok(id.length>9 && (await reference.getAttribute('aria-label')).endsWith(id));
      const originalRef=new URL(await feedback.getAttribute('href'),origin).searchParams.get('ref');assert(originalRef);
      const detailed=seller.locator('.j-vendor-report');
      await detailed.locator(':scope > summary').tap();
      await detailed.getByText('期间经营与资金流水',{exact:true}).tap();
      const reportQuery=detailed.getByRole('button',{name:'查询',exact:true});
      for(const name of ['今天','查询','下一页']){
        const control=detailed.getByRole('button',{name,exact:true});
        assert.equal(await control.evaluate(btn=>{
          const css=getComputedStyle(btn);
          return parseFloat(css.borderTopWidth)>=1&&parseFloat(css.paddingLeft)>=8&&
            css.backgroundColor!=='rgba(0, 0, 0, 0)'&&btn.getBoundingClientRect().height>=44;
        }),true,name);
      }
      const update=seller.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/vendor/reports/orders');
      await reportQuery.tap();await update;
      const item=detailed.locator('details.subcard').first();await item.locator('summary').tap();
      const caseLink=item.getByRole('link',{name:'反馈或查看这笔工单'});
      assert.equal(new URL(await caseLink.getAttribute('href'),origin).searchParams.get('ref'),originalRef);
      await caseLink.tap();await tap(seller,'新建反馈');
      await seller.locator('#message').fill('模拟，请核对这笔佣金');await tap(seller,'提交反馈');
      await seller.locator('#cases').getByText('待受理',{exact:true}).first().waitFor();
      assert.equal(await seller.locator('#back').getAttribute('href'),'/vendor');
    }else if(phase==='vendor-paused'){
      const seller=await enter('seller','/vendor');await j(seller,'34').getByText('当前不可推广',{exact:false}).waitFor();
      assert.equal(await j(seller,'34').locator('img[alt="公开推广码"]').count(),0);
      await tap(seller,'查看推广订单');
      await j(seller,'35').locator('.j-order-disclosure > summary').first().tap();
      await j(seller,'35').getByRole('link',{name:'反馈或查看工单'}).waitFor();
      const scan=await enter('scan2','/q/'+process.env.HOPE_TEST_CODE);
      await j(scan,'01').locator('#promo-banner:visible').waitFor();
      assert(await scan.locator('#btn-pay').isDisabled());
    }else throw Error('unknown vendor phase');
    assert.deepEqual(errs,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
