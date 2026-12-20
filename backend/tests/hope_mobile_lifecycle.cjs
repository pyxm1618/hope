'use strict';
// Browser-only consumer actions against the local server. The parent pytest controls
// the synthetic clock between phases; no clock-control/OTP endpoint exists in the app.
const {chromium}=require('playwright'),fs=require('node:fs'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN, phase=process.env.HOPE_PHASE, file=process.env.HOPE_TEST_STATE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const state=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{};
const button=(page,name)=>page.getByRole('button',{name,exact:true});
const initial='想换工作，也想有时间陪家人',old='能保住周末就不换了，答应带妈妈去看海',wish='我的私密愿望是留下团聚的周末';
const note='这句便笺等你明年再读',gift='我希望你保持好奇',blessing='祝明年归来仍有好心情';
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
  const errs=[];
  async function enter(identity,path='/h5'){
    const ctx=await browser.newContext({viewport:{width:360,height:730},hasTouch:true,isMobile:true});
    await ctx.route('**/*',r=>{if(new URL(r.request().url()).origin!==origin){errs.push('unexpected external request');return r.abort();}return r.continue();});
    const p=await ctx.newPage();await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));p.setDefaultTimeout(7000);
    p.on('pageerror',e=>errs.push(e.message));
    const u=new URL(path,origin);assert.equal(u.origin,origin);u.searchParams.set('mock_openid','life-'+identity);
    await p.goto(u.href);await p.locator('#mock-mark').waitFor();
    return p;
  }
  async function tap(p,name){await button(p,name).first().tap();}
  async function nav(p,name){await p.locator('nav [data-nav="'+name+'"]').tap();}
  async function form(p,values,cancel=false){
    const d=p.locator('#input-sheet');await d.waitFor();
    for(const [i,value] of values.entries())await d.locator('input,textarea').nth(i).fill(value);
    await d.locator(cancel?'#sheet-cancel':'#sheet-submit').tap();
  }
  async function card(p){await p.locator('#share-card-modal').waitFor();const link=await p.locator('#share-card-url').textContent();await tap(p,'关闭卡片');return link;}
  async function text(p,str){await p.getByText(str,{exact:false}).first().waitFor();}
  try{
    const buyer=await enter('buyer');
    if(phase==='vendor-apply'){
      const seller=await enter('seller');
      await seller.goto(origin+'/h5/activate#'+process.env.HOPE_TEST_INVITE);
      await seller.locator('#stall').getByText(/测试花摊/).waitFor();
      await seller.locator('#apply').tap();await text(seller,'同意收款登记');
      await seller.locator('#agree').check();await seller.locator('#apply').tap();
      await seller.locator('#status').getByText(/核对码：[A-Z0-9]{10}/).waitFor();
      state.short=(await seller.locator('#status').innerText()).split('：').at(-1);
      fs.writeFileSync(file,JSON.stringify(state));
    }else if(phase==='vendor-sale'){
      const ordinary=await enter('ordinary','/vendor');await text(ordinary,'尚未绑定摊位');
      const scan=await enter('scan','/q/'+process.env.HOPE_TEST_CODE);
      await scan.locator('#agree-terms').check();await tap(scan,'立即微信支付');await text(scan,'模拟支付成功');
      const seller=await enter('seller','/vendor');
      const dash=seller.locator('#vendor-body');await dash.getByText('测试花摊',{exact:true}).waitFor();
      await dash.getByText(/摊主编号：[0-9]+/).first().waitFor();
      const qr=dash.locator('img[alt="公开推广码"]');await qr.waitFor();
      await tap(seller,'昨天');await text(seller,'此时段暂无推广成交');
      await tap(seller,'今天');await dash.getByRole('link',{name:'反馈或查看工单'}).waitFor();
      await dash.locator('summary').first().tap();
      const item=dash.locator('details.subcard').first();await item.locator('summary').tap();
      await item.getByRole('link',{name:'反馈或查看这笔工单'}).tap();
      await seller.locator('#message').fill('模拟，请核对这笔佣金');await tap(seller,'提交');
      await seller.locator('#cases').getByText('待受理',{exact:true}).first().waitFor();
      assert.equal(await seller.locator('#back').getAttribute('href'),'/vendor');
    }else if(phase==='vendor-paused'){
      const seller=await enter('seller','/vendor');await text(seller,'当前不可推广');
      assert.equal(await seller.locator('#vendor-body img[alt="公开推广码"]').count(),0);
      await seller.locator('#vendor-body').getByRole('link',{name:'反馈或查看工单'}).waitFor();
      const scan=await enter('scan2','/q/'+process.env.HOPE_TEST_CODE);
      await scan.locator('#tier-list button').first().waitFor();assert(await scan.locator('#btn-pay').isDisabled());
    }else if(phase==='buy'){
      await nav(buyer,'checkout');await buyer.getByText('共 3 人',{exact:true}).tap();await buyer.locator('#agree-terms').check();
      await tap(buyer,'立即微信支付');await tap(buyer,'送给朋友');
      await tap(buyer,'请你写（发邀请+夹便笺）');await form(buyer,['小林','阿宁',note,'私有备注']);
      state.invite=await card(buyer);
      await tap(buyer,'我替你许愿（代写封存）');await form(buyer,['小林','妹妹',gift],true);
      assert.equal(await button(buyer,'查看礼物二维码').count(),0,'cancel never seals or consumes a seat');
      await buyer.locator('#sent-seats-list .subcard').last().getByRole('button',{name:'我替你许愿（代写封存）'}).tap();
      await form(buyer,['小林','妹妹',gift]);state.gift=await card(buyer);
      await nav(buyer,'home');await tap(buyer,'继续写愿望');
      await buyer.locator('#ai-input').fill(initial);await tap(buyer,'发送');await buyer.locator('#ai-options button').first().waitFor();
      await buyer.locator('#ai-input').fill(old);await tap(buyer,'已经想清楚了');await buyer.locator('#ai-analysis-box').waitFor();
      await buyer.locator('#draft-text').fill(wish);await tap(buyer,'确认并封存');await form(buyer,[]);
      await buyer.locator('#studio-sealed-panel').waitFor();
      assert.equal(await buyer.locator('#draft-text').inputValue(),'');
      state.bless=await buyer.locator('#blessing-link').textContent();
      const friend=await enter('friend',state.bless);
      await friend.locator('#bls-body').fill(blessing);await friend.locator('#bls-name').fill('老周');await friend.locator('#bls-ok').check();
      await tap(friend,'封存这份祝福（免费）');await text(friend,'你的祝福已封存');
      fs.writeFileSync(file,JSON.stringify(state));
    }else if(phase==='join'){
      const guest=await enter('guest',state.invite);
      await tap(guest,'拆开礼物（可跳过动画）');await text(guest,'夹了一张密封便笺');
      for(const privateText of [note,wish,'私有备注'])assert(!(await guest.locator('body').innerText()).includes(privateText));
      await tap(guest,'确认领取这份愿望名额（免费）');await form(guest,['阿宁']);await guest.locator('#studio-meta').waitFor();
      await nav(guest,'home');await tap(guest,'给同伴寄密封便笺');await form(guest,['阿宁','等明年一起唱歌']);
      await text(guest,'已确认寄出');
      await tap(guest,'订阅开封短信');await form(guest,['13900000123']);await guest.locator('#sheet-title').getByText('验证本人手机号').waitFor();
      await form(guest,[fs.readFileSync(process.env.HOPE_TEST_OTP,'utf8')]);await tap(guest,'取消短信提醒');
      await text(guest,'已取消开封短信');
      await tap(guest,'保存我的回访凭证');assert.equal(new URL(await card(guest)).pathname,'/h5');
      assert.equal(await button(guest,'免费开封').count(),0);
    }else if(phase==='expired'){
      const guest=await enter('guest');await text(guest,'已到截止');
      assert.equal(await button(guest,'继续写愿望').count(),0);
      await tap(guest,'保存我的回访凭证');await card(guest);
      await tap(buyer,'我送出的愿望');await text(buyer,'填写期已结束');
      assert.equal(await button(buyer,'我替你许愿（代写封存）').count(),0);
    }else{
      const guest=await enter('guest');await tap(guest,'免费开封');await text(guest,note);
      assert(!(await guest.locator('body').innerText()).includes(wish));
      await tap(buyer,'免费开封');await text(buyer,'先用现在的想法');let before=await buyer.locator('body').innerText();
      for(const val of [wish,old,initial])assert(!before.includes(val),'first stage does not render old text');
      await buyer.locator('#revisit-ans').fill('现在更珍惜那些周末');await tap(buyer,'提交并打开愿望');
      for(const val of [wish,old,'现在更珍惜那些周末',blessing])await text(buyer,val);
      await tap(buyer,'部分实现');await form(buyer,['只有本人能看到的感想']);await text(buyer,'已记录结局');
      await nav(buyer,'home');await tap(buyer,'我送出的愿望');await tap(buyer,'重发礼物卡');await form(buyer,[]);
      const recipient=await enter('recipient',await card(buyer));
      assert(!(await recipient.locator('body').innerText()).includes(gift));
      await tap(recipient,'申请收下这份礼物（生成核对短码）');await form(recipient,['妹妹']);await text(recipient,'6 位核对短码');
      const code=await recipient.locator('#gift-detail .banner strong').textContent();
      await nav(buyer,'home');await tap(buyer,'我送出的愿望');await tap(buyer,'确认 妹妹 的收礼申请');await form(buyer,[code]);await text(buyer,'已完成礼物收件人绑定');
      const returned=await enter('recipient');await tap(returned,'免费开封');await text(returned,gift);
      for(const val of [wish,old,note,'只有本人能看到的感想'])assert(!(await returned.locator('body').innerText()).includes(val));
      const late=await enter('friend',state.bless);await late.locator('#blessing-detail').getByText(/已截止/).waitFor();
    }
    assert.deepEqual(errs,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
