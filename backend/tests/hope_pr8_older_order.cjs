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
  try{
      const [p]=await enter('history');
      await p.locator('#view-home').getByText('开封短信发送失败。仍可用原微信在「历史记录」免费开封。',{exact:true}).waitFor();
      const unconfirmed=p.locator('#view-home').getByText('未能确认开封短信送达，不会自动重发。仍可用原微信在「历史记录」免费开封。',{exact:true});
      await unconfirmed.first().waitFor();assert.equal(await unconfirmed.count(),2);
      assert.equal(await p.locator('.fa-slip').count(),3);
      assert.doesNotMatch(await p.locator('#view-home').innerText(),/FAILED_FINAL|UNKNOWN_QUERY_BUDGET_EXHAUSTED/);
      await p.goto(origin+'/h5/app?view=orders');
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
    assert.deepEqual(errors,[]);assert.deepEqual(sms,[]);assert.deepEqual(payments,[]);
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
