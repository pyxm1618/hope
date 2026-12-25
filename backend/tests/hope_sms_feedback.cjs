'use strict';
// Real shipped H5 and Chromium; fake same-origin routes, no provider or outside network.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'../app/hope/static'), origin='https://hope-sms.invalid';
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try{
    const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
    const p=await ctx.newPage();await p.clock.install();p.setDefaultTimeout(20000);
    const errors=[],requests=[];p.on('pageerror',e=>errors.push(e.message));
    let wechatState={status:"OFF",following:false,available:true},wechatActions=[];
    let unknown=true,subscribed=false,fetchError=429,saveError=400,commitBeforeError=false;
    let gate,notify;
    await ctx.route('**/*',async r=>{
      const req=r.request(),u=new URL(req.url());
      assert.equal(u.origin,origin);
      const json=(data,status=200)=>r.fulfill({json:data,status});
      if(u.pathname==='/h5/app')return r.fulfill({path:path.join(root,'index.html'),contentType:'text/html'});
      if(u.pathname.startsWith('/h5/static/')){
        const file=path.resolve(root,u.pathname.slice(11));
        return file.startsWith(root+path.sep)&&fs.existsSync(file)&&fs.statSync(file).isFile()
          ?r.fulfill({path:file}):r.fulfill({status:404});
      }
      if(u.pathname==='/api/hope/session')return json({mock:true,entry:'ORGANIC',csrf:'fixture',appid:'fixture',user_id:1});
      if(u.pathname==='/api/hope/wishes/mine')return json({items:[{experience_id:1,unlock_date:'2027-12-31',my_wish_status:'NONE',
        received_notes_count:1,remaining_days:360,has_unlockable_content:true,sms_reminder_status:subscribed?'ACTIVE':'NOT_SUBSCRIBED'}]});
      if(u.pathname==='/api/hope/experiences/1/wechat-reminder'){
        if(req.method()==='POST'){
          assert.deepEqual(req.postDataJSON(),{once_on_unlock_day:true});
          wechatActions.push('enable');wechatState.status='ACTIVE';
        }
        if(req.method()==='DELETE'){wechatActions.push('cancel');wechatState.status='CANCELLED';}
        return json(wechatState);
      }
      if(req.method()==='POST'&&u.pathname==='/api/hope/sms/verify-code'){
        requests.push('send');
        if(gate){notify();await gate;}
        return fetchError?json({detail:'fixture-provider-diagnostic'},fetchError):json({delivery_status:unknown?'UNKNOWN':'SENT'});
      }
      if(req.method()==='POST'&&u.pathname==='/api/hope/experiences/1/sms-reminder'){
        requests.push('save');
        if(saveError){
          if(commitBeforeError)subscribed=true;
          return json({detail:saveError===400?'验证码错误或已过期':'fixture-provider-diagnostic'},saveError);
        }
        subscribed=true;return json({});
      }
      return r.fulfill({status:404});
    });
    await p.goto(origin+'/h5/app?view=home',{waitUntil:'domcontentloaded'});
    const archive=p.locator('[data-j-page="21"]'),panel=p.locator('[data-j-page="22"]');
    await archive.getByLabel('更多操作').click();
    const wx=archive.getByRole('button',{name:'查看微信提醒状态',exact:true});
    await wx.first().waitFor();assert.equal(await wx.count(),1);
    const sheet=p.locator('#input-sheet');
    await wx.click();await sheet.getByText(/还未关注/).waitFor();
    await sheet.getByRole('button',{name:'知道了'}).click();
    wechatState.following=true;
    await wx.click();await sheet.getByText(/已关注/).waitFor();
    assert.deepEqual(wechatActions,[]);
    await sheet.getByRole('button',{name:'开封时用微信提醒我'}).click();
    await sheet.getByText('已开启微信提醒').waitFor();await sheet.getByRole('button',{name:'知道了'}).click();
    wechatState.available=false;wechatState.following=null;
    await wx.click();await sheet.getByRole('button',{name:'取消微信提醒'}).click();
    await sheet.getByText('已取消微信提醒').waitFor();await sheet.getByRole('button',{name:'知道了'}).click();
    assert.deepEqual(wechatActions,['enable','cancel']);assert.deepEqual(requests,[]);
    await archive.getByRole('button',{name:'开封时发短信提醒我'}).click();
    const phone=panel.getByLabel('本人手机号'),code=panel.getByLabel('验证码',{exact:true}),status=panel.getByRole('status');
    const get=panel.locator('.j-code-input button'),save=panel.getByRole('button',{name:'开启短信提醒'});
    await phone.fill('12000000000');
    // Native reportValidity may show Chromium's platform bubble. Dispatch the
    // button's native click without waiting for the automation mouse protocol.
    await get.evaluate(el=>el.click());
    assert.equal(await phone.evaluate(el=>el.validity.patternMismatch),true);assert.deepEqual(requests,[]);
    await phone.fill('13800000000');await get.click();
    await status.filter({hasText:'请求已受限'}).waitFor();
    assert.deepEqual(requests,['send']);assert.equal(await code.isVisible(),false);
    assert.ok(!(await p.locator('body').innerText()).includes('fixture-provider-diagnostic'));
    fetchError=0;await get.click();await code.waitFor();await status.filter({hasText:'渠道尚未确认'}).waitFor();assert(await get.isDisabled());unknown=false;await code.fill('000001');await save.click();
    await status.filter({hasText:'验证码未通过'}).waitFor();
    assert.deepEqual(requests,['send','send','save']);assert.equal(await phone.inputValue(),'13800000000');
    assert.doesNotMatch(await status.textContent(), /000001|13800000000|fixture-provider-diagnostic/);
    assert.equal(await p.getByText('已开启短信提醒',{exact:true}).count(),0);
    saveError=503;await code.fill('000002');await save.click();
    await status.filter({hasText:'短信提醒设置结果未确认'}).waitFor();
    assert.ok(await save.isDisabled());assert.ok(await get.isDisabled());
    await panel.getByRole('button',{name:'返回'}).click();await archive.waitFor();
    await archive.getByLabel('更多操作').click();await archive.getByRole('button',{name:'开封时发短信提醒我'}).click();
    saveError=0;await phone.fill('13800000000');await get.click();await code.waitFor();
    await code.fill('000003');await save.click();
    await archive.getByText('已开启短信提醒',{exact:true}).waitFor();
    assert.deepEqual(requests,['send','send','save','save','send','save']);
    // A separate future archive entry: request a replacement, then recover an
    // already-committed subscription by simply reopening the authenticated archive.
    subscribed=false;await p.reload({waitUntil:'domcontentloaded'});await archive.getByLabel('更多操作').click();
    await archive.getByRole('button',{name:'开封时发短信提醒我'}).click();
    await phone.fill('13800000000');await get.click();await code.waitFor();await code.fill('000004');
    assert.ok(await get.isDisabled());assert.match(await get.textContent(),/秒后重发/);
    await p.clock.fastForward(61000);assert.ok(await get.isEnabled());
    fetchError=502;let resume;
    gate=new Promise(r=>{resume=r;});const inFlight=new Promise(r=>{notify=r;});
    try{
      await get.click();await inFlight;
      // The old code input is still visible as the new challenge is requested.
      await code.fill('000004');assert.ok(await save.isDisabled());
    }finally{resume();gate=null;}
    await status.filter({hasText:'不会自动重发'}).waitFor();
    assert.equal(await code.inputValue(),'');assert.ok(await save.isDisabled());
    assert.deepEqual(requests.slice(6),['send','send']);
    await code.fill('000005');commitBeforeError=true;saveError=503;await save.click();
    await status.filter({hasText:'短信提醒设置结果未确认'}).waitFor();assert.ok(await save.isDisabled());assert.ok(await get.isDisabled());
    await panel.getByRole('button',{name:'返回'}).click();
    await archive.getByText('已开启短信提醒',{exact:true}).waitFor();
    await archive.getByLabel('更多操作').click();assert.equal(await archive.getByRole('button',{name:'开封时发短信提醒我',exact:true}).count(),0);
    assert.deepEqual(requests.slice(6),['send','send','save']);assert.deepEqual(errors,[]);
    console.log('H5 reminder: rate-limit -> manual retry, invalid code -> correct code -> subscribed; no external calls.');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
