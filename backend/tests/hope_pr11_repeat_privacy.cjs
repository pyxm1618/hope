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
    const scoped=oldReceipt.locator('xpath=ancestor::*[contains(concat(" ",normalize-space(@class)," ")," j-scoped-privacy ")][1]');
    assert.equal(await scoped.count(),1);
    const repeat=scoped.getByRole('button',{name:'再次申请删除本笔私密内容',exact:true});
    assert.equal(await repeat.isEnabled(),true);
    await repeat.click();
    await page.locator('#input-sheet').waitFor();
    const accepted=page.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/privacy/delete-mine');
    await page.locator('#sheet-submit').click();
    const result=await (await accepted).json();
    assert.equal(result.status,'PENDING');
    assert.notEqual(result.request_no,process.env.HOPE_OLD_DELETE_RECEIPT);
    const again=scoped.getByRole('button',{name:'已受理删除申请 '+result.request_no,exact:true});
    await again.waitFor({state:'visible'});
    assert.equal(await again.isDisabled(),true);
    assert.equal(await repeat.count(),0);
    await scoped.getByText('此前已完成删除：'+process.env.HOPE_OLD_DELETE_RECEIPT,{exact:true}).waitFor();
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
