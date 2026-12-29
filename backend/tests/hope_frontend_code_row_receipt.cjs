'use strict';
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const env=process.env,base=env.HOPE_BROWSER_ORIGIN,mode=env.MODE;
assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{const br=await chromium.launch({headless:true,executablePath:env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
try{
 const p=await br.newPage({viewport:{width:1440,height:945}});p.setDefaultTimeout(8000);
 await p.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
 await p.goto(base+'/previous-admin');await p.locator('#admin-password').fill(env.OPS_LOGIN);await p.locator('#admin-login button').click();await p.locator('#admin-workspace').waitFor();
 const session=await(await p.request.get(base+'/api/hope/admin/session')).json(),headers={Origin:base,'X-CSRF-Token':session.csrf_token};
 const path='/api/hope/admin/codes';
 const make=async (name,prefix)=>{const r=await p.request.post(base+path,{headers,data:{request_id:'local-'+prefix+'-request',name,location:'合成位置',prefix,count:1}});assert(r.ok());return (await r.json()).items[0].code};
 const a=await make('甲组','AA'),b=await make('乙组','BB');
 await p.locator('a[href="#ops-codes"]').first().click();await p.locator('#codes-refresh').click();
 const row=code=>p.locator('#codes-list tr').filter({hasText:code}),select=code=>row(code).getByRole('button',{name:'选择推广码 '+code});
 await select(a).click();
 const suffix=path+'/'+encodeURIComponent(a)+'/deliver';
 if(mode==='error'){
  const initial=(await(await p.request.get(base+path+'?code='+encodeURIComponent(a))).json()).items[0];
  const other=await p.request.post(base+suffix,{headers,data:{version:initial.version,name:'其他操作人已交付',note:'合成备注',delivered_at:'2026-12-24T20:00:00+08:00'}});
  assert(other.ok(),await other.text());
 }
 let receive,release;const held=new Promise(r=>receive=r),paused=new Promise(r=>release=r);
 await p.route('**'+suffix,async r=>{
  const actual=await r.fetch();receive(actual.status());await paused;await r.fulfill({response:actual});
 });
 await p.locator('#codes-bind-actions').getByRole('button',{name:'登记／更正交付',exact:true}).click();
 const dialog=p.locator('.op-codes-form[open]');
 await dialog.getByLabel('接收人').fill('原甲组接收人');
 await dialog.getByLabel('实际交付时间（北京时间）').fill('2026-12-24T20:01');
 await dialog.getByRole('button',{name:'确认交付'}).click();
 assert.equal(await held,mode==='success'?200:409);
 await select(b).click();await p.locator('#codes-selected').filter({hasText:b}).waitFor();
 const before=await p.locator('#codes-status').innerText(),done=p.waitForResponse(r=>new URL(r.url()).pathname===suffix&&r.request().method()==='POST');
 release();await(await done).finished();await p.waitForTimeout(200);
 assert.equal(await p.locator('#codes-selected').innerText().then(x=>x.includes(b)),true);
 assert.equal(await p.locator('#codes-status').innerText(),before,'old row action must not claim result for other selected code');
 const r=(await(await p.request.get(base+path+'?code='+encodeURIComponent(a))).json()).items[0];
 assert.equal(r.delivery_name,mode==='success'?'原甲组接收人':'其他操作人已交付');
 const untouched=(await(await p.request.get(base+path+'?code='+encodeURIComponent(b))).json()).items[0];assert(!untouched.delivered_at);
}finally{await br.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
