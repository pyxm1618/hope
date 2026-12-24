'use strict';
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--disable-dev-shm-usage','--no-sandbox']});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
    await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    await page.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
    await page.goto(origin+'/h5?mock_openid=delete-repeat-owner');
    await page.locator('#view-home').waitFor();
    const oldReceipt=page.locator('button').filter({hasText:process.env.HOPE_OLD_DELETE_RECEIPT});
    await oldReceipt.waitFor({state:'attached'});
    assert.equal(await oldReceipt.count(),1);
    if(!await oldReceipt.isVisible()){
      const container=oldReceipt.locator('xpath=ancestor::details[1]');
      if(await container.count())await container.locator('summary').click();
      else{
        for(const op of await page.getByLabel('更多操作').all()){
          await op.click();
          if(await oldReceipt.isVisible())break;
        }
      }
    }
    // The completed receipt remains read-only history in the restored archive;
    // the separate action on that same order makes repeat eligibility explicit.
    assert.equal(await oldReceipt.isVisible(),true);
    assert.equal(await oldReceipt.isDisabled(),true);
    // Capture the exact order container as a DOM handle, not a locator that
    // re-matches the OLD receipt text (the current button is updated in place).
    const scoped=(await oldReceipt.evaluateHandle(b=>b.closest('.j-scoped-privacy'))).asElement();
    assert.ok(scoped);
    assert.equal(await scoped.evaluate((n,old)=>n.isConnected&&n.querySelector('.j-delete-receipt')?.textContent==='本笔私密内容删除已完成 '+old,process.env.HOPE_OLD_DELETE_RECEIPT),true);
    const repeat=await scoped.waitForSelector('button:not(.j-delete-receipt):not([hidden])');
    assert.equal(await repeat.textContent(),'再次申请删除本笔私密内容');
    assert.equal(await repeat.isEnabled(),true);
    await repeat.click();
    await page.locator('#input-sheet').waitFor();
    const accepted=page.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/privacy/delete-mine');
    await page.locator('#sheet-submit').click();
    const response=await accepted;
    assert.deepEqual(response.request().postDataJSON(),{
      impact_acknowledged:true,experience_id:Number(process.env.HOPE_EXPECT_DELETE_EXPERIENCE_ID)
    });
    const result=await response.json();
    assert.equal(result.status,'PENDING');
    assert.notEqual(result.request_no,process.env.HOPE_OLD_DELETE_RECEIPT);
    // The exact same physical card must show the new receipt and keep the old
    // completed receipt as read-only history. No order list index is assumed.
    await page.waitForFunction(({scope,no,prior})=>{
      const receipt=scope.querySelector('.j-delete-receipt');
      const history=scope.querySelector('.j-delete-history');
      return scope.isConnected&&receipt&&!receipt.hidden&&receipt.disabled&&
        receipt.textContent==='已受理删除申请 '+no&&history&&!history.hidden&&
        history.textContent==='此前已完成删除：'+prior;
    },{scope:scoped,no:result.request_no,prior:process.env.HOPE_OLD_DELETE_RECEIPT});
    assert.equal(await scoped.evaluate(n=>n.querySelectorAll('button:not(.j-delete-receipt):not([hidden])').length),0);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
