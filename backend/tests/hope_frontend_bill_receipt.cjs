'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN,mode=env.MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await br.newPage({viewport:{width:1180,height:900}});p.setDefaultTimeout(8500);
 const errors=[];p.on('pageerror',e=>errors.push(e.message));
 await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
 await p.goto(base+'/h5/admin');await p.locator('#admin-password').fill(env.OPS_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
 await p.goto(base+'/h5/admin/bills');await p.locator('#desk').waitFor();await p.locator('#bill-state').filter({hasText:/待取账|查询失败/}).waitFor();
 const path='/api/hope/admin/bills',day=p.locator('#day'),kind=p.locator('#kind'),file=p.locator('#file'),
   message=p.locator('#message'),state=p.locator('#bill-state');
 const change=async(d='2026-12-24',k='TRANSACTION')=>{await day.fill(d);await day.dispatchEvent('change');await kind.selectOption(k);};
 const query=async(d,k)=>{
   const read=p.waitForResponse(r=>{const u=new URL(r.url());return u.pathname===path&&u.searchParams.get('day')===d&&u.searchParams.get('kind')===k});
   await p.locator('#load').click();const r=await read;assert(r.ok());return r.json();
 };
 const prepare=async()=>{
   await file.setInputFiles(env.CSV);
   const read=p.waitForResponse(r=>new URL(r.url()).pathname===path+'/preview');await p.locator('#preview').click();
   const r=await read;assert(r.ok());await p.locator('#confirmed').check();
 };
 await change();await prepare();
 if(mode==='ordinary'){
   const receipts=[];
   await p.route('**'+path+'/import?*',async r=>{
    const actual=await r.fetch();assert(actual.ok());receipts.push(await actual.json());await r.fulfill({response:actual});
   });
   const importBill=async expected=>{
    const read=p.waitForResponse(r=>new URL(r.url()).pathname===path+'/import');await p.locator('#send').click();
    const r=await read;assert(r.ok());assert.equal(receipts.at(-1).status,expected);
    await message.filter({hasText:expected==='IMPORTED'?'账单已导入并核对':'相同账单已经导入'}).waitFor();
    await state.filter({hasText:'有差异待核实'}).waitFor();
   };
   await importBill('IMPORTED');await change('2026-12-25');
   assert.equal(await message.innerText(),'');assert.equal((await query('2026-12-25','TRANSACTION')).status,'WAITING_BILL');
   await state.filter({hasText:'待取账'}).waitFor();assert.equal(await message.innerText(),'');
   await change();await prepare();await importBill('ALREADY_IMPORTED');
   await kind.selectOption('SPLIT');assert.equal(await message.innerText(),'');
   const s=await query('2026-12-24','SPLIT');assert.equal(s.status,'WAITING_BILL');await state.filter({hasText:'待取账'}).waitFor();
 }else{
   let receive,release;const held=new Promise(r=>receive=r),paused=new Promise(r=>release=r);
   await p.route('**'+path+'/import?*',async r=>{
    if(mode==='late-error'){receive({status:'ERROR'});await paused;return r.fulfill({status:503,json:{detail:'合成旧账单导入错误'}});}
    const real=await r.fetch();assert(real.ok());receive(await real.json());await paused;await r.fulfill({response:real});
   });
   await p.locator('#send').click();const data=await held;
   if(mode!=='late-error')assert.equal(data.status,'IMPORTED');
   if(mode==='file-change'){
    await file.setInputFiles({name:'same-content-new-selection.csv',mimeType:'text/csv',buffer:require('node:fs').readFileSync(env.CSV)});
    assert.equal(await message.innerText(),'');
   }else if(mode==='leave-return'){
    // Return to identical text scope, but a different selection generation.
    await change('2026-12-25');await change();assert.equal(await message.innerText(),'');
   }else{
    await change('2026-12-25','SPLIT');assert.equal(await message.innerText(),'');
   }
   const targetDay=await day.inputValue(),targetKind=await kind.inputValue();
   const actual=await query(targetDay,targetKind);
   if(mode==='file-change'||mode==='leave-return')assert.equal(actual.status,'NEEDS_REVIEW');
   else assert.equal(actual.status,'WAITING_BILL');
   const before=await state.innerText(),done=p.waitForResponse(r=>new URL(r.url()).pathname===path+'/import');
   release();await(await done).finished();await p.waitForTimeout(100);
   assert.equal(await message.innerText(),'');assert.equal(await state.innerText(),before);
   assert.equal(await p.locator('#confirmed').isChecked(),false);assert.equal(await p.locator('#send').isDisabled(),true);
 }
 assert.deepEqual(errors,[]);
}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
