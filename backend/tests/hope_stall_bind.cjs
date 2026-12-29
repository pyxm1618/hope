'use strict';
// Exercise the printed QR, backstage issue and two independent WeChat identities on localhost.
const {chromium}=require('playwright'),assert=require('node:assert/strict');
const {HOPE_BROWSER_ORIGIN:origin, HOPE_TEST_CODE:code, HOPE_BIND_SHOTS:shots}=process.env;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,args:['--mute-audio']});
  const errors=[],writes=[];
  async function tab(admin=false,viewport={width:390,height:844}){
    const p=await browser.newPage({viewport:admin?{width:1280,height:900}:viewport,
      isMobile:!admin,hasTouch:!admin,deviceScaleFactor:shots&&!admin?2:1,timezoneId:'Asia/Shanghai',locale:'zh-CN'});
    p.setDefaultTimeout(9000);
    p.on('pageerror',e=>errors.push(e.name));
    await p.route('**/*',r=>{
      const req=r.request(),u=new URL(req.url());
      if(u.origin!==origin){errors.push('external request');return r.abort();}
      if(req.method()==='POST')writes.push(u.pathname);
      return r.continue();
    });
    return p;
  }
  async function capture(p,name,mask=[]){
    if(!shots)return;
    await p.evaluate(()=>document.fonts.ready);
    await p.waitForTimeout(220);
    await p.screenshot({path:shots+'/'+name+'.png',mask,maskColor:'#83503f'});
  }
  try{
    const seller=await tab(),admin=await tab(true),buyer=await tab();
    const scan=(p,identity)=>p.goto(origin+'/q/'+code+'?mock_openid='+identity);
    await scan(seller,'binding-owner');
    assert.equal(seller.url(),origin+'/h5/bind');
    await seller.locator('#stall').getByText(/HP1-001/).waitFor();
    assert.equal(await seller.locator('#rules').isVisible(),false);
    assert.equal(await seller.locator('#entry .digits span').count(),6);
    for(const [width,height] of [[320,568],[375,667],[430,932],[390,844]]){
      const phone=width===390?seller:await tab(false,{width,height});
      if(phone!==seller)await scan(phone,'layout-'+width);
      await phone.locator('#stall').getByText(/HP1-001/).waitFor();
      await phone.evaluate(()=>document.fonts.ready);
      await capture(phone,'bind-'+width);
      const layout=await phone.evaluate(()=>({
        fits:document.documentElement.scrollWidth<=innerWidth,
        bottom:document.querySelector('#bind').getBoundingClientRect().bottom,
        slots:[...document.querySelectorAll('.digits span')].map(el=>el.getBoundingClientRect().top)
      }));
      assert(layout.fits&&new Set(layout.slots).size===1);
      assert(layout.bottom<=height,'primary action is below the fold at '+width+': '+layout.bottom);
      if(phone!==seller)await phone.close();
    }
    await seller.locator('#terms').tap();await seller.locator('#rules').waitFor();
    await capture(seller,'terms');
    await seller.locator('#terms').tap();await seller.locator('#rules').waitFor({state:'hidden'});
    await seller.evaluate(()=>scrollTo(0,0));
    await seller.locator('#bind').tap();
    await seller.getByText(/请输入完整/).waitFor();
    await admin.goto(origin+'/h5/admin#ops-codes');
    await admin.locator('#admin-password').fill(process.env.HOPE_OPS_PASS);
    await admin.locator('#admin-login button').click();
    await admin.getByRole('button',{name:'生成激活码',exact:true}).click();
    const secret=admin.locator('#codes-list .pin');
    await secret.waitFor();
    const pin=await secret.innerText();
    assert(/^[A-Z0-9]{6}$/.test(pin)&&/[A-Z]/.test(pin)&&/\d/.test(pin));
    assert.equal(await admin.getByRole('button',{name:/复制|隐藏|撤销|批量|新建二维码/}).count(),0);
    await capture(admin,'issue',[secret]);
    const input=seller.getByLabel('输入激活码');
    await input.fill(pin.toLowerCase());
    assert(await input.inputValue()===pin);
    await seller.locator('#bind').tap();
    await seller.getByText(/请先同意/).waitFor();
    assert(!writes.includes('/api/hope/vendor/bind'));
    await seller.locator('#agree').check();
    await input.fill('000000');
    await seller.locator('#bind').tap();
    await seller.getByText(/激活码不正确/).waitFor();
    assert(!await input.inputValue());
    await input.fill(pin.toLowerCase());
    await seller.locator('#bind').tap();
    await seller.getByText('查看推广订单',{exact:true}).first().waitFor();
    assert.equal(seller.url(),origin+'/h5/app?view=vendor');
    await seller.getByText('可推广',{exact:true}).first().waitFor();
    await seller.locator('img[alt="公开推广码"]').first().evaluate(img=>img.decode());
    await capture(seller,'vendor');
    assert.equal(writes.filter(s=>s==='/api/hope/vendor/bind').length,2);
    assert(!writes.some(s=>s.endsWith('/confirm')||s.endsWith('/invite')||s.endsWith('/activation/apply')));
    await admin.locator('#codes-refresh').click();
    await admin.locator('#codes-list s').getByText('已使用',{exact:true}).waitFor();
    assert.equal(await admin.locator('.pin').count(),0);
    assert.equal(await admin.locator('[data-action=issue]').count(),0);
    assert(!((await admin.locator('#codes-list').innerText()).includes(pin)));
    await capture(admin,'complete');
    await scan(seller,'binding-owner');
    assert.equal(seller.url(),origin+'/h5/app?view=vendor');
    await seller.getByText('查看推广订单',{exact:true}).first().waitFor();
    await scan(buyer,'binding-buyer');
    assert.equal(buyer.url(),origin+'/h5/app?view=checkout');
    await buyer.locator('#daylight-skip').click();
    await buyer.waitForFunction(()=>document.querySelector('#j-confirm')?.disabled===false);
    await capture(buyer,'buyer');
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(error=>{console.error(error.name,error.message.replace(/[a-zA-Z0-9]{6,}/g,'…').slice(0,350),
  error.stack.split('\n').filter(row=>row.includes('hope_stall_bind.cjs')));process.exitCode=1;});
