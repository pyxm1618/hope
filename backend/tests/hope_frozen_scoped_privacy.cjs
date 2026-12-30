'use strict';
const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6000);const calls=[],errors=[];
await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());p.on('pageerror',e=>errors.push(e.message));
p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/privacy/delete-mine'))calls.push(r.postDataJSON());});
await p.goto(base+'/h5?mock_openid=folio-scoped-privacy');
await p.locator('.wish-book').waitFor();
assert.equal(await p.locator('.wish-book .j-scoped-privacy').count(),0);
await p.goto(base+'/h5/app?view=privacy');
const archive=p.locator('#view-privacy');await archive.locator('.privacy-item').first().waitFor();
const old=archive.locator('.privacy-item').filter({hasText:'2027.12.24'}),other=archive.locator('.privacy-item').filter({hasText:'2027.12.25'});
assert.equal(await old.count(),1);assert.equal(await other.count(),1);
assert(await other.getByRole('button',{name:'申请删除本笔私密内容',exact:true}).isEnabled());
const prior=process.env.HOPE_PRIOR_RECEIPT;
if(process.env.HOPE_PHASE==='pending'){
 const pending=old.getByRole('button',{name:'已受理删除申请 '+prior,exact:true});await pending.waitFor();assert(await pending.isDisabled());
 assert.equal(await old.getByRole('button',{name:/^(再次)?申请删除本笔私密内容$/}).count(),0);
}else{
 const repeated=process.env.HOPE_PHASE==='repeat';
 if(repeated){const history=old.getByRole('button',{name:'本笔私密内容删除已完成 '+prior,exact:true});assert(await history.isVisible());assert(await history.isDisabled());}
 const action=old.getByRole('button',{name:repeated?'再次申请删除本笔私密内容':'申请删除本笔私密内容',exact:true});
 await action.click();await p.locator('#sheet-cancel').click();assert.equal(calls.length,0);
 await action.click();const response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/privacy/delete-mine'));
 await p.locator('#sheet-submit').click();const result=await response;assert.equal(result.status(),200);const receipt=await result.json();
 assert.equal(receipt.status,'PENDING');assert.match(receipt.request_no,/^DEL/);if(repeated)assert.notEqual(receipt.request_no,prior);
 const button=old.getByRole('button',{name:'已受理删除申请 '+receipt.request_no,exact:true});await button.waitFor();assert(await button.isDisabled());
 assert.equal(await old.getByRole('button',{name:/^(再次)?申请删除本笔私密内容$/}).count(),0);
 if(repeated)await old.getByText('此前已完成删除：'+prior,{exact:true}).waitFor();
 assert.deepEqual(calls,[{impact_acknowledged:true,experience_id:Number(process.env.HOPE_XID)}]);
 if(process.env.HOPE_VISUAL_DIR){await require('./hope_frozen_capture.cjs')(p);await p.screenshot({path:process.env.HOPE_VISUAL_DIR+'/27-privacy-'+process.env.HOPE_PHASE+'.png'});}
}
assert.deepEqual(errors,[]);
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
