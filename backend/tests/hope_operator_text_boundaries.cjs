'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const origin=process.env.HOPE_BROWSER_ORIGIN,mode=process.env.HOPE_OPERATOR_TEXT_MODE;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const boundary=(n,suffix='待办137')=>'🔎'+'记'.repeat(n-1-[...suffix].length)+suffix;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
 try{
  const p=await browser.newPage({viewport:{width:1024,height:820}}),writes=[],errors=[];
  p.setDefaultTimeout(6500);await p.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  p.on('request',r=>{if(r.method()==='POST'&&/\/api\/hope\/admin\//.test(r.url()))writes.push(r);});
  const insert=async(el,value)=>{await el.fill('');await el.focus();await p.keyboard.insertText(value);assert.equal(await el.inputValue(),value,'valid Unicode boundary must retain final character');};
  const over=async(el,value,button)=>{await el.fill(value+'另');assert.equal(await el.evaluate(e=>e.validity.valid),false);const before=writes.length;await button.click();assert.equal(writes.length,before);assert.equal(await el.inputValue(),value+'另');};
  if(mode==='case'){
   await p.goto(origin+'/h5?mock_openid=operator-text-fixture');
   const sess=await (await p.request.get(origin+'/api/hope/session')).json();
   const initial=await p.request.post(origin+'/api/hope/orders/'+process.env.HOPE_OPERATOR_CASE_ORDER+'/case',{headers:{Origin:origin,'X-Hope-CSRF':sess.csrf},data:{reason:'OTHER',message:'仅本地合成工单'}});
   assert.equal(initial.status(),200);const caseNo=(await initial.json()).case_no;assert(caseNo);
  }
  const auth=await p.request.post(origin+'/api/hope/admin/login',{headers:{Origin:origin},data:{password:process.env.HOPE_OPS_PASS}});assert.equal(auth.status(),200);
  const session=(await (await p.request.get(origin+'/api/hope/admin/session')).json()).csrf_token;
  const modal=p.locator('.ops-prompt[open]');
  if(mode==='alert'){
   const path='/api/hope/admin/bills/alerts';
   await p.goto(origin+'/h5/admin/bills');await p.getByRole('button',{name:'登记核查'}).click();
   const owner=boundary(64,'负责人'),note=boundary(300),i=modal.locator('input'),t=modal.locator('textarea'),submit=modal.getByRole('button',{name:'确认登记'});
   await insert(i,owner);await insert(t,note);await over(t,note,submit);assert.equal(await i.inputValue(),owner);
   await t.fill('　　');assert.equal(await t.evaluate(e=>e.validity.valid),false);const before=writes.length;await submit.click();assert.equal(writes.length,before);
   await t.fill(note);const response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/review'));await submit.click();const posted=await response;assert.equal(posted.status(),200);
   assert.deepEqual(posted.request().postDataJSON(),{assigned_to:owner,next_step:note});
   const receipt=(await (await p.request.get(origin+path)).json()).alerts[0];assert.equal(receipt.next_step,note);assert.equal(receipt.assigned_to,owner);
   // The raw API accepts the identical full Unicode body; UI and channel agree.
   const direct=await p.request.post(origin+path+'/'+receipt.id+'/review',{headers:{Origin:origin,'X-CSRF-Token':session},data:{assigned_to:owner,next_step:note}});assert.equal(direct.status(),200);
   assert.equal((await (await p.request.get(origin+path)).json()).alerts[0].next_step,note);
  }else if(mode==='difference'){
   await p.goto(origin+'/h5/admin/bills');
   const note=boundary(300),i=p.getByRole('textbox',{name:'处理依据或下一步'}).first(),submit=p.getByRole('button',{name:'保存处置'}).first();
   await i.waitFor();await insert(i,note);await over(i,note,submit);await i.fill(note);
   const response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/disposition'));
   await submit.click();const posted=await response;assert(posted.ok());assert.equal(posted.request().postDataJSON().next_step,note);
   const data=await (await p.request.get(origin+'/api/hope/admin/bills?day=2026-12-24&kind=TRANSACTION')).json();assert(data.differences.some(d=>d.next_step===note));
  }else if(mode==='case'){
   await p.goto(origin+'/h5/cases?role=admin');
   const roster=await (await p.request.get(origin+'/api/hope/admin/cases')).json();assert.equal(roster.items.length,1);const url='/api/hope/admin/cases/'+roster.items[0].case_no;
   const cases=[
    ['分派','确认分派','input',64,'assignee','ASSIGN'],
    ['公开回复','发送回复','textarea',1000,'message','REPLY'],
    ['内部备注','保存备注','textarea',1000,'message','NOTE']
   ];
   for(const [action,confirm,selector,max,key,apiAction] of cases){
    await p.getByRole('button',{name:action,exact:true}).click();const value=boundary(max,action),input=modal.locator(selector),submit=modal.getByRole('button',{name:confirm,exact:true});
    await insert(input,value);await over(input,value,submit);await input.fill(value);
    const response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(url));
    await submit.click();const posted=await response;assert(posted.ok());assert.equal(posted.request().postDataJSON()[key],value);assert.equal(posted.request().postDataJSON().action,apiAction);
    const item=(await (await p.request.get(origin+'/api/hope/admin/cases')).json()).items[0];
    if(key==='assignee')assert.equal(item.assigned_to,value);
    else assert(item.entries.some(e=>e.body===value));
    await p.getByText(value,{exact:false}).first().waitFor();
   }
  }else if(mode==='inventory'){
   await p.goto(origin+'/h5/admin#ops-codes');await p.getByText('生成一批码',{exact:true}).click();
   const form=p.locator('#codes-create'),name=form.locator('[name=name]'),location=form.locator('[name=location]'),batch=boundary(60,'批次'),spot=boundary(100,'地点'),submit=form.getByRole('button',{name:'批量生成'});
   await insert(name,batch);await insert(location,spot);await over(location,spot,submit);assert.equal(await name.inputValue(),batch);
   await location.fill(spot+' ');assert.equal(await location.evaluate(el=>el.validity.valid),false,'raw names/locations count spaces exactly as stored');
   await form.evaluate(f=>f.reset());await p.waitForFunction(()=>document.querySelector('#codes-create [name=location]').validity.valid);
   await name.fill(batch);await location.fill(spot);
   await form.locator('[name=prefix]').fill('TEXTOPS');
   const creation=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/hope/admin/codes'));await submit.click();const created=await creation;assert(created.ok());assert.equal(created.request().postDataJSON().name,batch);assert.equal(created.request().postDataJSON().location,spot);
   const code=(await created.json()).items[0].code;
   const row=p.locator('#codes-list').getByRole('row').filter({hasText:/TEXTOPS/});
   await row.getByRole('button',{name:/选择推广码/}).click();await p.getByRole('button',{name:'登记／更正交付'}).click();
   const d=p.locator('.op-codes-form[open]'),who=d.getByLabel('接收人'),memo=d.getByLabel('摊位备注'),delivery=d.getByRole('button',{name:'确认交付'});
   const recipient=boundary(60,'摊主'),note=boundary(240,'备注');await insert(who,recipient);await insert(memo,note);await over(memo,note,delivery);await memo.fill(note);
   await d.getByLabel('实际交付时间（北京时间）').fill('2026-12-24T21:00');
   const deliveryResponse=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/deliver'));await delivery.click();const delivered=await deliveryResponse;
   assert(delivered.ok());assert.equal(delivered.request().postDataJSON().name,recipient);assert.equal(delivered.request().postDataJSON().note,note);
   const item=(await (await p.request.get(origin+'/api/hope/admin/codes')).json()).items.find(r=>r.code===code);
   assert.equal(item.batch_name,batch);assert.equal(item.delivery_name,recipient);assert.equal(item.delivery_note,note);
   await p.getByRole('button',{name:'输入核对码',exact:true}).click();const fixed=p.locator('.op-codes-form[open]');
   const short=fixed.getByLabel('摊主核对码');assert.equal(await short.evaluate(e=>e.maxLength),10);assert.equal(await short.getAttribute('data-codepoint-max'),null);
   const evidence=fixed.getByLabel('核验凭证编号（不要填证件或手机号）');await insert(evidence,boundary(120,'凭证'));
   assert.equal(await evidence.getAttribute('data-codepoint-max'),'120');await fixed.getByRole('button',{name:'取消',exact:true}).click();
   // A named batch filter must preserve the exact name it just stored.
   await p.locator('a[href="#ops-summary"]').click();
   const filter=p.locator('#ops-summary-query');
   await filter.locator('xpath=..').locator('summary').click();
   const field=filter.locator('[name=batch]');await insert(field,batch);
   const filtered=p.waitForRequest(r=>r.method()==='GET'&&new URL(r.url()).searchParams.get('batch')===batch);
   await filter.getByRole('button',{name:'查询',exact:true}).click();await filtered;
  }else throw Error('bad mode');
  assert.deepEqual(errors,[]);
  console.log(mode,'exact allowed code points written/read back, oversize retained without write');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
