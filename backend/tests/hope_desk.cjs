'use strict';
// Exercise the production entry, not the archived admin fixture.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const origin = process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
(async () => {
  const browser = await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try {
    const p = await browser.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:390,height:844}});
    p.setDefaultTimeout(6000);
    const errors = [];
    p.on('pageerror', e => errors.push(e.name));
    await p.route('**/*', r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    const el = s=>p.locator(s);
    const tab = name=>el('[data-tab="'+name+'"]').click();
    const action = name=>el('[data-action="'+name+'"]').first().click();
    const text = s=>el('#panel').getByText(s,{exact:false}).first().waitFor();
    // WebKit uses an opaque Origin for these POSTs if it inherits no-referrer.
    await p.addInitScript(()=>{
      const request=window.fetch.bind(window);
      window.deskPosts=[];
      window.fetch=(path,opts)=>{
        if(opts?.method==='POST' && String(path).includes('/api/hope/admin/'))
          window.deskPosts.push([opts.mode,opts.referrerPolicy,opts.redirect]);
        return request(path,opts);
      };
    });
    await p.goto(origin+'/admin');
    await el('#admin-password').fill(process.env.OPS_LOGIN);
    await el('#admin-login button').click();
    await text('ACC1-001');
    assert.deepEqual(await p.evaluate(()=>window.deskPosts[0]),['same-origin','same-origin','error']);
    assert.equal(await el('[data-tab]').count(),3);
    const summary=await el('.metrics').innerText();
    for(const value of ['2 人','4 人','¥55.00','¥46.00','1 件'])assert(summary.includes(value),summary);
    await el('#find-stall').fill('005');
    await action('issue');
    await el('.pin').waitFor();
    await action('reload');
    await el('.pin').waitFor();
    await action('appeals');
    await action('case');
    await text('模拟反馈');
    const buyer=await browser.newPage({locale:'zh-CN',viewport:{width:390,height:844},hasTouch:true,isMobile:true});
    buyer.setDefaultTimeout(6500);
    buyer.on('pageerror',e=>errors.push(e.name));
    await buyer.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    await buyer.goto(origin+'/h5?mock_openid=test_buyer_n');
    await buyer.waitForURL('**/h5/app**');
    const orderPage=origin+'/h5/app?view=orders&order='+process.env.ORDER;
    const answer=async t=>{
      await el('#answer textarea').fill(t);
      await el('#answer [type=submit]').click();
      await el('.conversation').getByText(t,{exact:true}).waitFor();
    };
    await answer('已收到，请确认退款金额。');
    await buyer.goto(orderPage);
    await buyer.getByText(/项目方回复 已收到/).first().waitFor();
    await buyer.locator('.j-open-progress').click();
    await buyer.getByText('已收到，请确认退款金额。',{exact:true}).first().waitFor();
    await buyer.locator('.j-case-follow textarea').fill('确认是这笔订单。');
    await buyer.locator('.j-case-follow button').tap();
    await buyer.getByText('确认是这笔订单。',{exact:true}).first().waitFor();
    await action('back');
    await el('#appeals').getByText('确认是这笔订单。').waitFor();
    await action('case');
    await text('确认是这笔订单。');
    await answer('确认收到，会按原单办理。');
    await buyer.reload();
    await buyer.getByText('确认收到，会按原单办理。',{exact:true}).first().waitFor();
    assert.equal(await buyer.locator('.j-case-item').count(),1);
    await action('back');
    await el('#appeals').getByText('已回复').waitFor();
    await tab('orders');
    await el('#period').selectOption('yesterday');
    await el('#filters button[type=submit]').click();
    await text('¥34.00');
    await el('#period').selectOption('all');
    await el('#filters button[type=submit]').click();
    await text('¥46.00');
    for(const width of [320,390,1366]){
      await p.setViewportSize({width,height:840});
      assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    }
    await el('.order').filter({hasText:'普通订单'}).click();
    await action('refund');
    assert.equal(await el('[name=amount]').inputValue(),'');
    assert.equal(await el('[name=refund_basis]').inputValue(),'');
    await el('[name=refund_basis]').selectOption('NON_DELIVERY');
    await el('[name=amount]').fill('999');
    await el('[name=reason]').fill('核对模拟订单');
    await el('#refund-form button').click();
    await text('不超过');
    assert.equal(await el('dialog').count(),0);
    await el('[name=amount]').fill('4.25');
    await el('#refund-form button').click();
    assert.match(await el('dialog').innerText(),/HP\d+.*普通订单/);
    assert.match(await el('dialog').innerText(),/未按约交付/);
    assert.match(await el('dialog').innerText(),/部分退款只调整金额/);
    let posts=0;
    await p.route('**/desk/orders/*/refund',async r=>{
      const result=await r.fetch();
      assert.equal(result.status(),200);
      posts++;
      await r.abort('connectionreset');
    });
    await el('dialog button[type=submit]').click();
    await text('退款申请 ¥4.25');
    await action('readOrder');
    await text('已有退款待确认');
    assert.equal(await el('[data-action=refund]').count(),0);
    assert.equal(posts,1);
    await p.context().setOffline(true);
    await action('reload');
    await text('网络中断');
    await p.context().setOffline(false);
    await action('reload');
    await text('已有退款待确认');
    assert.doesNotMatch(await el('body').innerText(),/网络中断|Failed to fetch/);
    await p.context().clearCookies();
    await action('reload');
    await el('#admin-login').waitFor();
    assert.match(await el('#admin-message').innerText(),/过期/);
    assert.equal(await el('#admin-workspace').isVisible(),false);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e.name,e.message.split('\n')[0],e.stack.split('\n').filter(s=>s.includes('hope_desk.cjs')));process.exitCode=1;});
