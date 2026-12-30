'use strict';
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const {HOPE_BROWSER_ORIGIN:origin,PARTIAL,MISSING,ORIGINAL,SECOND,FIRST,HOLD,OPS_PROOF_DIR:dir}=process.env;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  const errors=[];
  async function client(){
    const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,timezoneId:'Asia/Shanghai',locale:'zh-CN'});
    p.setDefaultTimeout(8000);
    p.on('pageerror',e=>errors.push(e.name));
    await p.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    return p;
  }
  try{
    const p=await client();
    const shot=async (name,tab=p)=>{
      if(!dir)return;
      await tab.evaluate(()=>scrollTo(0,0));
      await tab.waitForTimeout(120);
      await tab.screenshot({path:dir+'/'+name+'.png',fullPage:true,animations:'disabled'});
    };
    const el=s=>p.locator(s);
    const act=k=>el('[data-action="'+k+'"]').first().click();
    const tab=k=>el('[data-tab="'+k+'"]').click();
    const confirm=()=>el('dialog button[type=submit]').click();
    const view=no=>el('#order-list .order').filter({hasText:no}).click();
    const wait=txt=>p.getByText(txt,{exact:false}).first().waitFor();
    const refund=async fen=>{
      await act('refund');
      assert.equal(await el('[name=amount]').inputValue(),'');
      await el('[name=amount]').fill((fen/100).toFixed(2));
      await el('[name=refund_basis]').selectOption('PAYMENT_ERROR');
      await el('[name=reason]').fill('内部测试');
      await el('[name=customer_note]').fill('退回余款');
      await el('#refund-form button').click();
      assert.match(await el('dialog').innerText(),/退清后停止未用名额/);
      if(HOLD){
        assert.match(await el('dialog').innerText(),/预计本单损失 ¥3.00/);
        await shot('03-refund-review');
      }
      await confirm();
      await wait('退款申请 ¥'+(fen/100).toFixed(2));
    };
    await p.goto(origin+'/admin');
    await el('#admin-password').fill(process.env.OPS_LOGIN);await el('#admin-login button').click();
    await el('#codes-list').waitFor();
    if(HOLD){
      await tab('orders');await view(HOLD);
      await act('checkOrder');await el('#channel-result p').waitFor();
      await el('[data-action=recheckSplit]').waitFor();
      assert.equal(await el('[data-action=refund]').count(),0);
      await shot('03-before');await act('recheckSplit');
      await el('[data-action=refund]').waitFor();await wait('已到账');
      await shot('03-after');await refund(1000);
      assert.deepEqual(errors,[]);return;
    }
    const buyer=await client();
    await wait('¥19.00');await wait('未计入收入');await shot('06-home');
    await act('stall');await wait('普通暂停');await el('details summary').click();
    await act('alias');await el('dialog input').fill('夜市东门');await confirm();
    await wait('夜市东门');await wait('普通暂停');await el('details summary').click();
    await shot('05-scope');await act('risk');await el('dialog input').fill('风险核对');await confirm();
    await wait('风险暂停 ·');await shot('05-risk');
    await tab('orders');await el('#period').selectOption('all');await el('#filters button').first().click();
    await wait('全部日期 ·');assert.match(await el('.four').innerText(),/¥19.00/);
    await wait('未计入成交');await shot('06-all');
    await view(MISSING);await el('[data-action=verify]').waitFor();
    assert.equal(await el('[data-action=refund]').count(),0);await shot('04-proof');
    await act('verify');await el('[data-action=refund]').waitFor();await act('back');
    await view(PARTIAL);await wait('可退清余款');await shot('01-remainder');
    await act('settings');
    const people=el('#people'),save=el('#save-limit');
    await people.waitFor();
    assert.equal(await people.inputValue(),'');assert(await save.isDisabled());
    assert.match(await el('#capacity').innerText(),/22000/);
    assert.match(await el('#capacity').innerText(),/312/);
    await people.fill('0');assert(await save.isDisabled());await shot('10-protected');
    await people.fill('423');assert(await save.isEnabled());await save.click();
    assert.match(await el('dialog').innerText(),/22000.*21996/);
    await el('dialog button[type=button]').click();await act('back');
    await buyer.goto(origin+'/h5?mock_openid=desk-proof-buyer');
    await buyer.waitForURL('**/h5/app**');
    const detail=ref=>buyer.goto(origin+'/h5/app?view=orders&order='+ref);
    await detail(PARTIAL);
    await buyer.getByText('商家退款 · 已退款',{exact:true}).waitFor();
    assert.match(await buyer.locator('body').innerText(),/¥8.00/);
    assert.doesNotMatch(await buyer.locator('body').innerText(),/申诉 OP|不对客的处理依据/);
    await buyer.locator('.j-customer-order .info').last().scrollIntoViewIfNeeded();
    await shot('09-merchant',buyer);
    await buyer.locator('.j-open-progress').click();
    await buyer.getByText('商家退款 · 已退款',{exact:true}).waitFor();
    assert.doesNotMatch(await buyer.locator('body').innerText(),/还没有已提交的工单|不对客的处理依据/);
    await shot('09-progress',buyer);
    await detail(ORIGINAL);
    const appeal=no=>buyer.locator('.j-customer-order .info').filter({hasText:no});
    assert.match(await appeal(FIRST).innerText(),/首次审核意见/);
    assert.doesNotMatch(await appeal(SECOND).innerText(),/首次审核意见/);
    await appeal(FIRST).scrollIntoViewIfNeeded();
    await shot('07-reopened',buyer);
    await tab('tasks');await act('case');await wait('第二轮申请');
    await buyer.locator('.j-open-progress').click();
    await buyer.locator('.j-case-follow textarea').waitFor();
    assert.equal(await buyer.getByText('首次审核意见',{exact:true}).isVisible(),false);
    await buyer.locator('.j-case-history summary').first().click();
    await buyer.getByText('首次审核意见',{exact:true}).waitFor();
    await buyer.locator('.j-case-follow textarea').fill('新增凭据');
    await buyer.locator('.j-case-follow button').tap();
    await buyer.getByText('新增凭据',{exact:true}).waitFor();
    assert.equal(await p.getByText('新增凭据',{exact:true}).count(),0);
    await act('finish');await confirm();await wait('申诉有更新');
    await wait('新增凭据');await shot('08-stale');
    await act('finish');await confirm();await wait('申诉已结束');
    await buyer.reload();await buyer.getByText('本工单已关闭。').waitFor();
    // The refund finished after the buyer opened the consultation link.
    // Loading the form or posting it must not turn a message into a claim.
    await buyer.goto(origin+'/h5/cases?role=buyer&ref='+PARTIAL+'&mode=submit&consult=1');
    await buyer.getByText('咨询退款',{exact:true}).waitFor();
    await buyer.locator('[data-reason=OTHER]').tap();
    await buyer.locator('#message').fill('什么时候到账？');
    const submitted=buyer.waitForResponse(r=>r.url().endsWith('/case')&&r.request().method()==='POST');
    await buyer.locator('#case-send').tap();
    const response=await submitted;
    assert(response.ok());
    assert.equal((await response.json()).appeal_no,undefined);
    await buyer.locator('.j-case-follow textarea').waitFor();
    await tab('orders');await view(PARTIAL);await refund(200);await shot('01-requested');
    assert.deepEqual(errors,[]);
  }finally{await browser.close()}
})().catch(e=>{console.error(e.name,e.message.split('\n')[0],e.stack.split('\n').filter(s=>s.includes('hope_desk_rechecks.cjs')));process.exitCode=1});
