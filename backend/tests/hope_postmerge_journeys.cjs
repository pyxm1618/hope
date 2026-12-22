'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const origin=process.env.HOPE_BROWSER_ORIGIN,scenario=process.env.HOPE_POSTMERGE_CASE;
const host=new URL(origin);assert.equal(host.protocol,'http:');assert.equal(host.hostname,'127.0.0.1');assert.ok(host.port);
const j=(p,n)=>p.locator('article[data-j-page="'+n+'"]:visible');
const button=(p,name)=>p.getByRole('button',{name,exact:true});
const apiPath=(r,p)=>new URL(r.url()).pathname===p;
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage']});
  const errors=[],sms=[],payments=[];
  async function enter(name,path='/h5'){
    const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,
      locale:'zh-CN',timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
    await ctx.route('**/*',r=>{
      if(new URL(r.request().url()).origin!==origin){errors.push('unexpected external egress');return r.abort();}
      return r.continue();
    });
    const p=await ctx.newPage();p.setDefaultTimeout(8500);
    p.on('pageerror',e=>errors.push(e.message));
    p.on('request',r=>{
      if(r.method()==='POST'&&new URL(r.url()).pathname.includes('/sms'))sms.push(r);
      if(r.method()==='POST'&&new URL(r.url()).pathname.includes('/mock/pay-success'))payments.push(r);
    });
    const start=new URL(path,origin);start.searchParams.set('mock_openid','postmerge-'+name);
    await p.goto(start.href);
    const session=await (await p.request.get(origin+'/api/hope/session')).json();
    assert.ok(session.user_id);
    return [p,session];
  }
  async function place(p,session,quote,intent){
    const response=await p.request.post(origin+'/api/hope/orders',{
      headers:{'X-Hope-CSRF':session.csrf},data:{
        checkout_intent:intent,seat_count:2,unlock_date:quote.unlock_date_default,
        quote_day:quote.quote_day,terms_version:quote.after_sales_terms_version,
        agreed_after_sales:true,confirm_duplicate_purchase:true,
      },
    });
    const result=await response.json();assert.equal(response.status(),200,JSON.stringify(result));
    assert.equal(result.pay_status,'UNPAID');return result;
  }
  async function showCard(p,expected){
    await j(p,21).waitFor();
    const cards=j(p,21).locator('.slip').filter({has:p.getByRole('button',{name:'保存我的回访凭证',exact:true,includeHidden:true})});
    const wanted=cards.last();
    await wanted.getByLabel('更多操作').click();
    const wantedButton=wanted.getByRole('button',{name:'保存我的回访凭证',exact:true});
    const image=p.waitForResponse(r=>r.ok()&&apiPath(r,'/api/hope/experiences/'+expected+'/return-card.png'));
    await wantedButton.click();assert.match((await image).headers()['content-type'],/^image\/png/);
    const dialog=p.locator('#share-card-modal');await dialog.waitFor();
    assert.match(await dialog.innerText(),/回访凭证/);
    await button(p,'关闭卡片').click();
  }
  try{
    if(scenario==='renew'){
      for(const [lane,path,entry] of [['organic','/h5','ORGANIC'],['share','/h5/share','SHARE'],
        ['promo','/q/'+process.env.HOPE_TEST_CODE,'DIRECT_SCAN']]){
        const [p,start]=await enter(lane,path);
        assert.equal(start.entry,entry);
        if(lane==='promo')assert.equal(start.has_promo_entitlement,true);
        if(lane!=='organic')await p.goto(origin+'/h5/app?view=home'); // same trusted session, no new entry
        const beforeHome=await (await p.request.get(origin+'/api/hope/session')).json();assert.equal(beforeHome.entry,entry);
        await button(j(p,21),'打开').click();
        await button(p,'打开这份礼物').click();
        const renew=p.waitForResponse(r=>r.status()===303&&apiPath(r,'/h5/renew'));
        const quote=p.waitForResponse(r=>r.ok()&&apiPath(r,'/api/hope/checkout/quote'));
        await button(p,'再许一个愿').click();await renew;
        const priced=await (await quote).json(),current=await (await p.request.get(origin+'/api/hope/session')).json();
        assert.equal(current.user_id,start.user_id);
        assert.equal(current.entry,'RENEWAL');assert.equal(current.has_promo_entitlement,false);
        assert.equal(priced.entry_source,'RENEWAL');
        assert.equal((await place(p,current,priced,'postmerge-renew-'+lane)).entry_source,'RENEWAL');
        await p.context().close();
      }
      const [p,start]=await enter('deliberate-new','/q/'+process.env.HOPE_TEST_CODE);
      assert.equal(start.entry,'DIRECT_SCAN');
      const quote=await (await p.request.get(origin+'/api/hope/checkout/quote')).json();
      assert.equal((await place(p,start,quote,'postmerge-controlled-direct')).entry_source,'DIRECT_SCAN');
      await p.context().close();
    }else if(scenario==='privacy'){
      const exp=process.env.HOPE_CARD_EXPERIENCE;
      const [holder]=await enter('claimed');
      await showCard(holder,exp);
      await holder.context().close();
      const [p]=await enter('privacy');
      await showCard(p,exp);
      const posts=[];
      p.on('request',r=>{if(r.method()==='POST'&&apiPath(r,'/api/hope/privacy/delete-mine'))posts.push(r);});
      await j(p,21).getByText('分享、隐私与记录',{exact:true}).click();
      const destroy=button(p,'删除我的私密愿望内容'), modal=p.locator('#input-sheet');
      await destroy.click();await modal.waitFor();
      const copy=await modal.innerText();
      for(const required of ['所有订单','还未绑定的已封礼物','尚未领取的便笺','尚未锁定的分享','未发开封短信提醒将取消','他人已收到'])
        assert.ok(copy.includes(required),required);
      assert.ok(!copy.includes('合成私密礼物正文'));
      await button(modal,'取消').click();
      assert.equal(posts.length,0);
      await destroy.click();
      const completed=p.waitForResponse(r=>r.ok()&&apiPath(r,'/api/hope/privacy/delete-mine'));
      await button(modal,'确认删除').click();
      const receipt=await (await completed).json();
      assert.equal(receipt.status,'COMPLETED');
      assert.equal(receipt.deleted_sealed_wishes,0);
      assert.equal(receipt.purged_drafts,0);
      assert.equal(receipt.withdrawn_gifts,1);
      assert.equal(receipt.withdrawn_notes,1);
      assert.equal(posts.length,1);
      await p.context().close();
    }else if(scenario==='history'){
      const [p]=await enter('history');
      await j(p,21).getByText('开封短信发送失败。仍可用原微信在「我的愿望」免费开封。',{exact:true}).waitFor();
      const unconfirmed=j(p,21).getByText('未能确认开封短信送达，不会自动重发。仍可用原微信在「我的愿望」免费开封。',{exact:true});
      await unconfirmed.first().waitFor();assert.equal(await unconfirmed.count(),2);
      assert.equal(await button(j(p,21),'打开').count(),3);
      assert.doesNotMatch(await j(p,21).innerText(),/FAILED_FINAL|UNKNOWN_QUERY_BUDGET_EXHAUSTED/);
      await button(j(p,21),'订单').click();
      const number=process.env.HOPE_HISTORY_ORDER;
      await button(j(p,25),'更早订单').waitFor();
      const focus=p.getByLabel('查看完整订单编号 '+number,{exact:true});
      assert.equal(await focus.count(),0);
      await button(j(p,25),'更早订单').click();
      await focus.waitFor();
      const card=j(p,25).locator('.slip').filter({has:focus});
      await button(card,'查看详情').click();
      const report=j(p,26);await report.waitFor();
      assert.match(await report.innerText(),/支付成功/);
      await button(report,'返回').click();
      await focus.waitFor();
      await button(j(p,25),'申诉').click();
      const choose=j(p,25).getByRole('link').filter({hasText:number});
      const stored=p.waitForResponse(r=>r.ok()&&
        new URL(r.url()).pathname==='/api/hope/orders/'+number+'/case');
      await choose.click();
      await p.waitForURL(u=>u.pathname==='/h5/cases'&&u.searchParams.get('ref')===number);
      await stored;
      await p.context().close();
    }else assert.fail('unknown scenario');
    assert.deepEqual(errors,[]);assert.deepEqual(sms,[]);assert.deepEqual(payments,[]);
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
