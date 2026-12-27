'use strict';
// Browser-only consumer actions against the local server. The parent pytest controls
// the synthetic clock between phases; no clock-control/OTP endpoint exists in the app.
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN, phase=process.env.HOPE_PHASE, file=process.env.HOPE_TEST_STATE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const state=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{};
const visual=process.env.HOPE_VISUAL_DIR;
const reduced=process.env.HOPE_VELVET_REDUCED==='1';
async function capture(p,key,width=390){
  if(!visual)return;
  await p.setViewportSize({width,height:844});
  await p.evaluate(async()=>{
    await document.fonts.ready;
    await Promise.all([...document.images].filter(x=>x.getClientRects().length&&x.getAttribute('src')).map(x=>x.decode().catch(()=>{})));
    window.scrollTo(0,0);
  });
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),key+' should not overflow at '+width);
  await p.screenshot({path:visual+'/'+width+'-'+key+'.png',fullPage:true,animations:'disabled',style:'#toast{visibility:hidden}'});
  if(width===390)await p.screenshot({path:visual+'/'+width+'-'+key+'-screen.png',animations:'disabled',style:'#toast{visibility:hidden}'});
}
// Optional reproducible storyboard, sampled using the actual CSS animations
// after the real simulated API allowed the page state. No script changes that authority.
async function captureMotion(page,id,kind,samples){
  if(!visual || reduced)return;
  const box=page.locator('#'+id);
  for(const [index,at] of samples.entries()){
    await box.evaluate((el,{kind,at})=>{
      el.removeAttribute('data-velvet-motion');void el.offsetWidth;
      el.dataset.velvetMotion=kind;
      for(const anim of el.getAnimations({subtree:true})){anim.pause();anim.currentTime=at;}
    },{kind,at});
    await box.screenshot({path:visual+'/motion-'+kind+'-'+String(index).padStart(2,'0')+'.png',animations:'allow'});
  }
  await box.evaluate(el=>el.removeAttribute('data-velvet-motion'));
}
const button=(page,name)=>page.getByRole('button',{name,exact:true});
const initial='想换工作，也想有时间陪家人',old='能保住周末就不换了，答应带妈妈去看海',wish=old;
const note='这句便笺等你明年再读',gift='我希望你保持好奇',blessing='祝明年归来仍有好心情';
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
    await p.goto(u.href,beforeGoto?{waitUntil:'domcontentloaded'}:{});await p.locator('#mock-mark').waitFor({state:'attached'});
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
  async function nav(p,name){
    const target=p.locator('nav [data-nav="'+name+'"]:visible');
    if(await target.count() && await target.first().evaluate(e=>!e.closest('.topbar').classList.contains('j-offstage')))
      return target.first().tap();
    // Header and footers deliberately replace the sticky bar in J. Deep links
    // exercise the same H5 identity and now serve as the common return path.
    await p.goto(origin+'/h5/app?view='+name);
  }
  async function openWish(p,again=false){
    await j(p,'21').waitFor();
    if(again && await button(p,'回看').count())return tap(p,'回看');
    await tap(p,'打开');
    await tap(p,'打开这份礼物');
  }
  async function form(p,values,cancel=false){
    const d=p.locator('#input-sheet');await d.waitFor();
    for(const [i,value] of values.entries()){
      const ctl=d.locator('input,textarea').nth(i);
      if(!await ctl.isVisible())await d.locator('.j-private-memo summary').click();
      await ctl.fill(value);
    }
    await d.locator(cancel?'#sheet-cancel':'#sheet-submit').tap();
  }
  async function card(p){
    const dialog=p.locator('#share-card-modal[open]');
    await dialog.waitFor();
    const link=await p.locator('#share-card-url').textContent();
    const img=dialog.locator('#share-card-qr'), invite=dialog.locator('.j-qr-invite');
    if(await invite.count()){
      // The user-facing tile reserves a square area. Its contents are the
      // complete, naturally proportioned invitation PNG, cropped to its QR.
      await img.evaluate(el=>el.decode());
      const [tile,png]=await Promise.all([invite.boundingBox(),img.boundingBox()]);
      const [w,h]=await img.evaluate(el=>[el.naturalWidth,el.naturalHeight]);
      assert(Math.abs(tile.width-tile.height)<1,'invitation reserves a square QR tile');
      assert(Math.abs(png.width-2*tile.width)<1 && Math.abs(png.height-png.width*h/w)<1,
        'invitation keeps the original card proportions');
    }else{
      const dimensions=await img.boundingBox();
      assert(dimensions&&Math.abs(dimensions.width-dimensions.height)<1,'card reserves a square QR area');
    }
    await tap(p,'关闭卡片');
    await dialog.waitFor({state:'hidden'});
    return link;
  }
  async function text(p,str){await p.getByText(str,{exact:false}).first().waitFor();}
  try{
    const buyer=await enter('buyer');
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
      const ordinary=await enter('ordinary','/vendor');await text(ordinary,'尚未绑定摊位');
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
          const button=dialog.querySelector('#daylight-skip');
          window.trustedFilmClick=false;
          button.addEventListener('click',e=>{window.trustedFilmClick=e.isTrusted;},{once:true});
          const animations=dialog.getAnimations();
          const bounds=button.getBoundingClientRect(),x=bounds.x+bounds.width/2,y=bounds.bottom-2;
          return {x,y,hit:document.elementFromPoint(x,y)?.id,paused:animations.some(a=>a.playState==='paused'&&a.currentTime===0)};
        });
        assert.equal(point.paused,true,'the opening animation must be sampled at its real first frame');
        assert.equal(point.hit,'daylight-skip','the finger must start on the actual skip button');
        await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:point.x,y:point.y}]});
        await film.evaluate(dialog=>{
          for(const animation of dialog.getAnimations())animation.finish();
        });
        await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        await film.waitFor({state:'hidden'});
        assert.equal(await scan.evaluate(()=>window.trustedFilmClick),true,'one native touch must activate Skip');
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
    }else if(phase==='buy'){
      await nav(buyer,'checkout');
      await j(buyer,'01').locator('#j-confirm:enabled').waitFor();
      const screenPad=()=>j(buyer,'01').evaluate(el=>parseFloat(getComputedStyle(el).paddingTop));
      assert.equal(await screenPad(),16,'no-notch screen keeps product spacing');
      await buyer.evaluate(()=>document.documentElement.style.setProperty('--hope-safe-top','28px'));
      assert.equal(await screenPad(),28,'screen accounts for inset once');
      const secondaryNav=buyer.locator('#j-navigation');
      await secondaryNav.locator(':scope > summary').tap();
      assert.equal(await secondaryNav.locator('.topbar').evaluate(el=>parseFloat(getComputedStyle(el).paddingTop)),8);
      await secondaryNav.locator(':scope > summary').tap();
      await buyer.evaluate(()=>document.documentElement.style.removeProperty('--hope-safe-top'));
      assert.equal(await buyer.locator('#checkout-total').textContent(),'¥10.00');
      assert.equal(await buyer.locator('link[href$="/j/velvet-j.css"]').count(),1);
      // The approved art now mounts the single decoded versioned IMG instead
      // of requesting the same bitmap again as a CSS background.
      const pair=j(buyer,'01').locator('.folio-pair[data-art-status=ready] img.folio-decoded-art');
      await pair.waitFor();
      assert(await pair.evaluate(e=>e.complete&&e.naturalWidth>0&&e.getBoundingClientRect().height>140&&/\/assets\/folio\/pair\.webp$/.test(new URL(e.currentSrc).pathname)),
        'the actual decoded gift illustration occupies the front hero');
      if(visual){
        await buyer.locator('#j-confirm:enabled').waitFor();
        await capture(buyer,'01-checkout');
        await capture(buyer,'01-checkout',320);await buyer.setViewportSize({width:390,height:844});
      }
      await j(buyer,'01').locator('#j-confirm').tap();await buyer.locator('[data-scene=parents]').tap();
      assert.equal(await buyer.locator('#checkout-total').textContent(),'¥15.00');
      await buyer.locator('#j-show-terms').tap();await buyer.locator('#j-service').tap();
      const beforePay=await buyer.locator('#j-terms').innerText();
      for(const must of ['72 小时','误扣','订单页发起申诉','次年同月同日','不会在当天清空','删除自己的私密内容','停止服务','售后'])assert(beforePay.includes(must),must);
      await buyer.locator('#j-terms .j-close').tap();
      await buyer.locator('#agree-terms').check();
      await buyer.locator('#btn-pay').tap();await tap(buyer,'送给朋友');
      await tap(buyer,'请你写（发邀请+夹便笺）');await form(buyer,['阿宁','小林',note,'私有备注']);
      await buyer.locator('#velvet-invite-fresh').getByText(/尚未发送/).waitFor();
      assert.equal(await buyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='tag')),!reduced);
      state.invite=await card(buyer);
      await tap(buyer,'查看邀请二维码');await buyer.locator('#share-card-modal').waitFor();
      assert(!await buyer.locator('#velvet-invite-fresh').isVisible());await tap(buyer,'关闭卡片');
      await tap(buyer,'我替你许愿（代写封存）');await form(buyer,[gift,'小林','妹妹'],true);
      assert.equal(await button(buyer,'查看礼物二维码').count(),0,'cancel never seals or consumes a seat');
      const lastSeat=buyer.locator('#sent-seats-list .slip').last(),more=lastSeat.locator('.j-seat-more');
      if(!await more.evaluate(d=>d.open))await more.locator('summary').tap();
      await lastSeat.getByRole('button',{name:'我替你许愿（代写封存）'}).tap();
      await form(buyer,[gift,'小林','妹妹']);state.gift=await card(buyer);
      await nav(buyer,'home');await tap(buyer,'继续写');
      await j(buyer,'03').locator('#j-idea').fill(initial);await tap(buyer,'陪我想一想');
      await j(buyer,'04').locator('.answers').waitFor();
      await tap(buyer,'写下其他答案');await j(buyer,'04').locator('#j-followup').fill(old);await tap(buyer,'先试写一句');
      await j(buyer,'05').locator('.thought').waitFor();
      assert.equal(await j(buyer,'05').locator('#j-wish').inputValue(),wish);
      await capture(buyer,'02-studio');
      const sealPath='**/api/hope/seats/*/seal';
      await buyer.route(sealPath,r=>r.fulfill({status:503,json:{detail:'模拟走神，请重试封存'}}),{times:1});
      await tap(buyer,'确认并封存');await form(buyer,[]);
      await buyer.locator('#page-error').getByText('模拟走神，请重试封存',{exact:true}).waitFor();
      assert.equal(await buyer.locator('#draft-text').inputValue(),wish);
      assert.equal(await buyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='seal')),false);
      await tap(buyer,'确认并封存');await form(buyer,[]);
      await j(buyer,'06').waitFor();
      assert(!await buyer.locator('#page-feedback').isVisible(),'successful seal removes the older failed attempt banner');
      assert.equal(await buyer.locator('#draft-text').inputValue(),'');
      assert.equal(await buyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='seal')),!reduced);
      await captureMotion(buyer,'j-studio-screen','seal',[0,65,120,180,235,280,330,390,460]);
      await capture(buyer,'03-sealed');state.bless=await buyer.locator('#blessing-link').textContent();
      if(visual){await nav(buyer,'home');await j(buyer,'21').waitFor();await capture(buyer,'04-home');}
      const friend=await enter('friend',state.bless);
      await friend.locator('#bls-body').fill(blessing);await friend.locator('#bls-name').fill('老周');
      let offered=0;friend.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname.startsWith('/api/hope/blessings/'))offered++;});
      await tap(friend,'免费封好祝福');
      await text(friend,'请写下祝福并确认收件人');
      assert.equal(offered,0);
      await friend.locator('#bls-ok').check();
      await tap(friend,'免费封好祝福');await text(friend,'你的祝福已封存');
      fs.writeFileSync(file,JSON.stringify(state));
    }else if(phase==='join'){
      const guest=await enter('guest',state.invite);
      await capture(guest,'05-invite');
      const preview=guest.locator('#velvet-preview-button'), proposed=guest.locator('#invite-velvet-gift');
      await preview.waitFor();await preview.focus();await guest.keyboard.press('Enter');assert.equal(await preview.getAttribute('aria-pressed'),'true');assert.equal(await proposed.getAttribute('data-preview'),'');
      const parcel=guest.locator('#invite-unbox .j-parcel');
      assert.equal(await parcel.count(),reduced?0:1);
      await guest.keyboard.press('Enter');assert.equal(await proposed.getAttribute('data-preview'),null);
      const cd=await guest.context().newCDPSession(guest);
      const rect=await preview.boundingBox(), coords={x:rect.x+rect.width/2,y:rect.y+rect.height/2,id:1};
      const sendTouch=(type,touchPoints)=>cd.send('Input.dispatchTouchEvent',{type,touchPoints});
      await sendTouch('touchStart',[coords]);await guest.waitForFunction(()=>document.querySelector('#invite-velvet-gift').hasAttribute('data-preview'));
      await sendTouch('touchEnd',[]);await guest.waitForFunction(()=>!document.querySelector('#invite-velvet-gift').hasAttribute('data-preview'));
      assert.equal(await preview.getAttribute('aria-pressed'),'false');
      await sendTouch('touchStart',[coords]);await sendTouch('touchMove',[{...coords,y:coords.y-28}]);await sendTouch('touchCancel',[]);
      assert.equal(await proposed.getAttribute('data-preview'),null);
      // A horizontal drag only scrubs the decoration. Releasing it
      // restores the untouched illustration without accepting the invitation.
      await parcel.waitFor({state:'detached'});
      const stage=guest.locator('#invite-unbox .gift-stage');
      await stage.scrollIntoViewIfNeeded();
      const b=await stage.boundingBox(), start={x:b.x+b.width/2-48,y:b.y+b.height/2,id:2};
      await sendTouch('touchStart',[start]);
      // A zero-duration 95px fling suppresses Chromium's next native click.
      // Move over real frames, decelerate, then lift as in a slow ribbon pull.
      for(const dx of [16,39,63,75,86,91,95]){
        await sendTouch('touchMove',[{...start,x:start.x+dx}]);
        await guest.evaluate(()=>new Promise(resolve=>requestAnimationFrame(resolve)));
      }
      if(!reduced){
        await parcel.waitFor({state:'visible'});
        assert.equal(await parcel.getAttribute('aria-hidden'),'true');
        assert.ok(await parcel.locator('.j-envelope').evaluate(e=>Number(getComputedStyle(e).opacity)>.9));
      }else assert.equal(await parcel.count(),0);
      await sendTouch('touchEnd',[]);
      await parcel.waitFor({state:'detached'});
      assert.equal(await proposed.isVisible(),true);
      assert.equal(await button(guest,'确认领取，开始写').count(),0);
      await guest.locator('#btn-unbox-skip').scrollIntoViewIfNeeded();
      await tap(guest,'拆开礼物（可跳过动画）');await text(guest,'夹了一张密封便笺');
      for(const privateText of [note,wish,'私有备注'])assert(!(await guest.locator('body').innerText()).includes(privateText));
      await tap(guest,'确认领取，开始写');await form(guest,['阿宁']);await j(guest,'03').waitFor();
      await nav(guest,'home');await tap(guest,'给同伴寄密封便笺');await form(guest,['等明年一起唱歌','阿宁']);
      await text(guest,'已确认寄出');
      await tap(guest,'开封时发短信提醒我');const reminder=j(guest,'22');
      await reminder.getByLabel('本人手机号').fill('13900000123');
      const smsSent=guest.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/sms/verify-code'));
      await tap(guest,'获取验证码');await smsSent;
      const confirmReminder=reminder.getByRole('button',{name:'开启短信提醒'});
      assert.equal(await confirmReminder.isDisabled(),true);
      await reminder.getByLabel('验证码',{exact:true}).fill(fs.readFileSync(process.env.HOPE_TEST_OTP,'utf8'));
      await confirmReminder.and(reminder.locator(':enabled')).waitFor();await tap(guest,'开启短信提醒');
      await j(guest,'21').waitFor();await tap(guest,'取消短信提醒');
      await text(guest,'已取消开封短信');
      await j(guest,'21').waitFor();await tap(guest,'保存我的回访凭证');assert.equal(new URL(await card(guest)).pathname,'/h5');
      assert.equal(await button(guest,'免费开封').count(),0);
    }else if(phase==='expired'){
      const guest=await enter('guest');await j(guest,'21').getByText(/到截止|未完成|已截止/).filter({visible:true}).first().waitFor();
      assert.equal(await button(guest,'继续写').count(),0);
      await tap(guest,'保存我的回访凭证');await card(guest);
      await tap(buyer,'我送出的愿望');await text(buyer,'填写期已结束');
      assert.equal(await button(buyer,'我替你许愿（代写封存）').count(),0);
    }else{
      const guest=await enter('guest');await openWish(guest);await text(guest,note);
      assert(!(await guest.locator('body').innerText()).includes(wish));
      await openWish(buyer);await j(buyer,'07').waitFor();await capture(buyer,'06-question');let before=await buyer.locator('body').innerText();
      assert(!await buyer.locator('#open-velvet-stage').isVisible());
      assert.equal(await buyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='open')),false);
      for(const val of [wish,old,initial])assert(!before.includes(val),'first stage does not render old text');
      await buyer.locator('#revisit-ans').fill('现在更珍惜那些周末');await tap(buyer,'拆开我的愿望');
      for(const val of [wish,old,'现在更珍惜那些周末',blessing])await text(buyer,val);
      await j(buyer,'08').waitFor();
      assert.equal(await buyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='open')),!reduced);
      await captureMotion(buyer,'j-unlock-screen','open',[0,70,135,190,260,320,385,455,550]);
      await capture(buyer,'06-unlock');
      await tap(buyer,'记录结果');await tap(buyer,'部分实现');await j(buyer,'24').getByLabel('再给自己留一句话').fill('只有本人能看到的感想');
      await tap(buyer,'保存这段后来');await text(buyer,'已记录结局');
      await nav(buyer,'home');await buyer.evaluate(()=>{window.velvetEvents=[];});
      await openWish(buyer,true);await text(buyer,wish);
      assert(!await buyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='open')),'revisit is static on this page');
      // New context has no persisted device state from the first read.
      const freshBuyer=await enter('buyer');
      await openWish(freshBuyer,true);await text(freshBuyer,wish);
      assert(!await freshBuyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='open')),'fresh browser re-entry is static');
      await freshBuyer.reload();await nav(freshBuyer,'home');
      await openWish(freshBuyer,true);await text(freshBuyer,wish);
      assert(!await freshBuyer.evaluate(()=>window.velvetEvents.some(([,motion])=>motion==='open')),'refresh does not replay an open');

      await nav(buyer,'home');await tap(buyer,'我送出的愿望');await tap(buyer,'重发礼物卡');await form(buyer,[]);
      const recipient=await enter('recipient',await card(buyer));
      assert(!(await recipient.locator('body').innerText()).includes(gift));
      await tap(recipient,'申请收下这份礼物（生成核对短码）');await form(recipient,['妹妹']);
      const shortCode=j(recipient,'15').locator('.shortcode strong');await shortCode.waitFor();
      const code=(await shortCode.textContent()).replace(/\s/g,'');assert.match(code,/^\d{6}$/);
      await nav(buyer,'home');await tap(buyer,'我送出的愿望');await tap(buyer,'确认 妹妹 的收礼申请');await form(buyer,[code]);await text(buyer,'已完成礼物收件人绑定');
      const returned=await enter('recipient');await openWish(returned);await tap(returned,'读 小林 的礼物');await text(returned,gift);
      for(const val of [wish,old,note,'只有本人能看到的感想'])assert(!(await returned.locator('body').innerText()).includes(val));
      const late=await enter('friend',state.bless);await late.locator('#blessing-detail').getByText(/已截止/).waitFor();
    }
    assert.deepEqual(errs,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
