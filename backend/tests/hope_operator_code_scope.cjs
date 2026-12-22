'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const origin=process.env.HOPE_BROWSER_ORIGIN;
const local=new URL(origin);
assert.equal(local.protocol,'http:');assert.equal(local.hostname,'127.0.0.1');assert.ok(local.port);
const [a,b1,b2,vendor,batchA]=['HOPE_CODES_A','HOPE_CODES_B1','HOPE_CODES_B2','HOPE_CODES_VENDOR','HOPE_CODES_BATCH_A'].map(k=>process.env[k]);
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE||undefined,args:['--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:1000},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
    page.setDefaultTimeout(8000);
    const errors=[], requests=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    page.on('request',r=>requests.push(new URL(r.url())));
    await page.goto(origin+'/h5/admin#ops-codes');
    await page.locator('#admin-password').fill(process.env.HOPE_OPS_PASS);
    await page.locator('#admin-login button').click();
    const panel=page.locator('[data-panel=ops-codes]');
    await panel.waitFor();
    const tile=label=>page.locator('#ops-codes-figures a').filter({has:page.getByText(label,{exact:true})});
    const fold=panel.locator('.op-filter-fold'),form=fold.locator('form');
    const codes=()=>page.locator('#codes-list tbody button').evaluateAll(buttons=>buttons.map(e=>e.getAttribute('aria-label').replace('选择推广码 ','')));
    async function point(label, expectedCodes, summaryCount=expectedCodes.length){
      await page.waitForFunction(({label,total,expected})=>{
        const figure=[...document.querySelectorAll('#ops-codes-figures small')].find(e=>e.textContent===label);
        const actual=[...document.querySelectorAll('#codes-list tbody button')].map(e=>e.getAttribute('aria-label').replace('选择推广码 ','')).sort();
        return figure?.parentElement.querySelector('strong').textContent===total+' 张'
          && JSON.stringify(actual)===JSON.stringify(expected.slice().sort());
      },{label,total:summaryCount,expected:expectedCodes});
      assert.deepEqual((await codes()).sort(),expectedCodes.slice().sort());
    }
    async function filters(fields){
      if(await fold.getAttribute('open')===null)await fold.locator('summary').first().click();
      await form.waitFor();
      for(const [key,value] of Object.entries(fields)){
        const ctl=form.locator(`[name=${key}]`);
        if(!await ctl.isVisible()){
          const advanced=form.locator('details').filter({has:page.locator(`[name=${key}]`)});
          assert.equal(await advanced.count(),1);
          if(await advanced.getAttribute('open')===null)await advanced.locator('summary').click();
        }
        await ctl.fill(value);
      }
      const replied=page.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname.endsWith('/api/hope/admin/reports/codes'));
      await form.getByRole('button',{name:'查询',exact:true}).click();
      return (await replied).json();
    }
    await point('累计生成',[a,b1,b2]);
    let report=await filters({batch:'A-批次',start:'2026-12-24',end:'2026-12-24'});
    await point('累计生成',[a]);
    assert.equal(report.summary.promotion.generated,1);
    assert.equal(report.summary.promotion.period_delivered,1);
    const drill=page.waitForResponse(r=>{
      const u=new URL(r.url());
      return r.ok()&&u.pathname==='/api/hope/admin/codes'&&u.searchParams.get('batch')==='A-批次';
    });
    await tile('累计生成').click();
    await drill;await point('累计生成',[a]);
    report=await filters({start:'2026-12-25',end:'2026-12-25'});
    await point('累计生成',[a]);
    assert.equal(report.summary.promotion.generated,1);
    assert.equal(report.summary.promotion.period_delivered,0);

    await filters({batch:'B-批次'});
    await point('累计生成',[b1,b2]);
    const before=requests.length;
    const topReply=page.waitForResponse(r=>{const u=new URL(r.url());return r.ok()
      &&u.pathname==='/api/hope/admin/metrics'&&u.searchParams.get('batch')==='B-批次';});
    await page.locator('#admin-refresh').click();
    await topReply;
    await page.waitForFunction(()=>document.querySelector('#codes-list').dataset.stale==='false'
      && document.getElementById('codes-scope').textContent.includes('B-批次'));
    const top=requests.slice(before).filter(r=>r.pathname==='/api/hope/admin/metrics');
    const repeatTotals=requests.slice(before).filter(r=>r.pathname==='/api/hope/admin/codes/metrics');
    assert.equal(top.length,1);
    assert.equal(top[0].searchParams.get('batch'),'B-批次');
    assert.deepEqual(repeatTotals,[]);
    const bDrill=page.waitForResponse(r=>{const u=new URL(r.url());return r.ok()
      &&u.pathname==='/api/hope/admin/codes'&&u.searchParams.get('batch')==='B-批次';});
    await tile('累计生成').click();await bDrill;await point('累计生成',[b1,b2]);
    await page.locator('#operations aside a[href="#ops-shops"]').click();
    await page.locator('[data-panel=ops-shops]').waitFor();
    await page.locator('#operations aside a[href="#ops-codes"]').click();
    await panel.waitFor();await point('累计生成',[b1,b2]);
    assert.equal(await form.locator('[name=batch]').inputValue(),'B-批次');

    await filters({batch:'',vendor_id:vendor});
    await point('累计生成',[a]);
    const vendorDrill=page.waitForResponse(r=>{const u=new URL(r.url());return r.ok()
      &&u.pathname==='/api/hope/admin/codes'&&u.searchParams.get('vendor_id')===vendor&&u.searchParams.get('state')==='EVER_BOUND';});
    await tile('已绑定').click();await vendorDrill;await point('已绑定',[a]);
    await filters({code:b1});
    await point('累计生成',[]);
    await filters({vendor_id:'',code:b1});
    await point('累计生成',[b1]);
    const idDrill=page.waitForResponse(r=>{const u=new URL(r.url());return r.ok()
      &&u.pathname==='/api/hope/admin/codes'&&u.searchParams.get('code')===b1;});
    await tile('累计生成').click();await idDrill;await point('累计生成',[b1]);
    await filters({code:'',batch_id:batchA});
    await point('累计生成',[a]);
    await filters({batch_id:''});
    await point('累计生成',[a,b1,b2]);
    assert.deepEqual(errors,[]);
    console.log('PASS two-batch filtered inventory counts and retained metric drills; seller/code/id/period and toolbar');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
