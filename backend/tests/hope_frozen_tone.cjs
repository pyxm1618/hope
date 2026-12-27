const assert=require('node:assert/strict'),{chromium}=require('playwright'),base=process.env.HOPE_BROWSER_ORIGIN;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});try{
const p=await b.newPage({viewport:{width:390,height:693},hasTouch:true,isMobile:true,reducedMotion:'reduce'});p.setDefaultTimeout(6500);await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());let toneUrl='',sent=[],writes=[];
p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/ai/tone')){sent.push(r.postDataJSON());toneUrl=r.url();}if(r.method()==='PUT'&&r.url().endsWith('/draft'))writes.push(r.postDataJSON())});
await p.goto(base+'/h5?mock_openid=folio-36-'+process.env.CHECK_ADOPT);await p.locator('#view-home').waitFor();await p.goto(base+'/h5/app?view=checkout');await p.locator('#j-confirm:enabled').click();await p.locator('#j-show-terms').click();await p.locator('#agree-terms').check();await p.locator('#btn-pay').click();await p.locator('#j-idea').waitFor();await p.locator('#j-idea').fill('我想把周末留给家人，就这么写');await p.locator('[data-j-act=ask]:visible').click();await p.locator('#folio-consent').check();await p.locator('[data-j-act=ask]:visible').click();await p.locator('#j-wish').waitFor();const original=await p.locator('#j-wish').inputValue();
await p.locator('[data-j-act=tone]:visible').click();await p.locator('[data-design="36"]:visible').waitFor();await require('./hope_frozen_capture.cjs')(p);await p.locator('#sheet-cancel').click();assert.equal(sent.length,0);assert.equal(await p.locator('#j-wish').inputValue(),original);
await p.locator('[data-j-act=tone]:visible').click();await p.locator('[data-design="36"]:visible').waitFor();await p.locator('#sheet-fields input[value=gentle]').check();let response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/ai/tone'));await p.locator('#sheet-submit').click();let proposed=await (await response).json();const dialog=p.locator('#input-sheet');await dialog.getByText('采用这版语气？',{exact:true}).waitFor();const actual=await (await p.request.get(toneUrl.replace(/\/ai\/tone$/,'/draft'))).json();

assert.equal(await dialog.locator('.ws-original p').textContent(),original);
assert.equal(await dialog.locator('#sheet-note').textContent(),proposed.candidate_wish);
assert.equal(sent[0].target_tone,'gentle');
assert.equal(sent[0].processing_provider,'deepseek');
assert.equal(actual.current_wish,original);assert.equal(writes.length,0);assert.notEqual(proposed.candidate_wish,original);assert.equal(sent.length,1);
if(process.env.CHECK_ADOPT==='yes'){const write=p.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/draft'));await dialog.getByRole('button',{name:'采用这版'}).click();const r=await write;assert(r.ok());assert.equal(writes.length,1);assert.equal(writes[0].adopt_tone_step,proposed.guide_step);assert.equal(writes[0].expected_draft_version,proposed.draft_version);
assert.equal((await(await p.request.get(toneUrl.replace(/ai\/tone$/,'draft'))).json()).current_wish,proposed.candidate_wish);
}else{await dialog.locator('#sheet-cancel').click();assert.equal(writes.length,0);assert.equal((await(await p.request.get(toneUrl.replace(/ai\/tone$/,'draft'))).json()).current_wish,original);}
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
