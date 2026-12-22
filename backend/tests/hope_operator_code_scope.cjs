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
    const operator=await browser.newContext({viewport:{width:1440,height:1000},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
    const page=await operator.newPage();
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
    const overview=async total=>{
      await page.locator('#operations aside a[href="#ops-summary"]').click();
      const meter=page.locator('#ops-code-meter .meter').filter({has:page.getByText('累计生成',{exact:true})});
      await meter.waitFor();
      assert.equal(await meter.locator('strong').innerText(),String(total));
      await page.locator('#operations aside a[href="#ops-codes"]').click();
      await panel.waitFor();
    };
    await point('累计生成',[a,b1,b2]);await overview(3);
    let report=await filters({batch:'A-批次',start:'2026-12-24',end:'2026-12-24'});
    await point('累计生成',[a]);
    assert.equal(report.summary.promotion.generated,1);
    assert.equal(report.summary.promotion.period_delivered,1);
    await overview(3);await point('累计生成',[a]);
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
      &&u.pathname==='/api/hope/admin/metrics'&&!u.search;});
    await page.locator('#admin-refresh').click();
    await topReply;
    await page.waitForFunction(()=>document.querySelector('#codes-list').dataset.stale==='false'
      && document.getElementById('codes-scope').textContent.includes('B-批次'));
    const top=requests.slice(before).filter(r=>r.pathname==='/api/hope/admin/metrics');
    const repeatTotals=requests.slice(before).filter(r=>r.pathname==='/api/hope/admin/codes/metrics');
    assert.equal(top.length,1);
    assert.equal(top[0].search,'');
    assert.equal(repeatTotals.length,1);
    assert.equal(repeatTotals[0].searchParams.get('batch'),'B-批次');
    await overview(3);await point('累计生成',[b1,b2]);
    const bDrill=page.waitForResponse(r=>{const u=new URL(r.url());return r.ok()
      &&u.pathname==='/api/hope/admin/codes'&&u.searchParams.get('batch')==='B-批次';});
    await tile('累计生成').click();await bDrill;await point('累计生成',[b1,b2]);
    await page.locator('#operations aside a[href="#ops-shops"]').click();
    const shops=page.locator('[data-panel=ops-shops]');
    await shops.waitFor();
    await shops.getByLabel('选择摊位详情').waitFor();
    const shopFold=shops.locator('.op-filter-fold');
    if(await shopFold.getAttribute('open')===null)await shopFold.locator('summary').first().click();
    const shopForm=shopFold.locator('form');
    await shopForm.locator('[name=vendor_id]').fill('987654321');
    await shopForm.getByRole('button',{name:'查询',exact:true}).click();
    await shops.getByText('无匹配数据',{exact:false}).first().waitFor();
    assert.equal(await page.locator('#ops-shop-detail').isVisible(),false);
    assert.equal(await shops.getByLabel('选择摊位详情').count(),0);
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
    await page.locator('#operations aside a[href="#ops-cases"]').click();
    const open=page.locator('[data-panel=ops-cases]');await open.waitFor();
    const row=open.locator('#admin-work-items tbody tr').filter({hasText:'售后申诉'});
    await row.getByText('待受理',{exact:true}).waitFor();
    await row.getByRole('button',{name:'查看摘要'}).click();
    await open.locator('#ops-case-detail').getByText('待受理',{exact:true}).waitFor();
    await open.locator('#ops-appeals-tools > summary').click();
    const appeal=open.locator('#admin-appeals .subcard').filter({hasText:process.env.HOPE_QUEUE_APPEAL});
    assert.match(await appeal.innerText(),/待受理.*11:00（北京时间）[\s\S]*疑似重复扣款：模拟申诉原因/);
    assert.doesNotMatch(await appeal.innerText(),/SUBMITTED|DUPLICATE_CHARGE/);
    await open.locator('#ops-refunds-tools > summary').click();
    const refund=open.locator('#admin-refunds .subcard').filter({hasText:process.env.HOPE_QUEUE_REFUND});
    assert.match(await refund.innerText(),/等待处理.*¥4\.20.*11:00（北京时间）/);
    assert.doesNotMatch(await refund.innerText(),/PENDING|420 分|T03:00:00/);
    const action='只核实历史原单实付';
    // Two authorized operator tabs rendered the same not-yet-verified order.
    // The second action exercises the original idempotent server response.
    const staleTab=await page.context().newPage();
    await staleTab.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    await staleTab.goto(origin+'/h5/admin#ops-cases');
    await staleTab.locator('#ops-refunds-tools > summary').click();
    const staleRefund=staleTab.locator('#admin-refunds .subcard').filter({hasText:process.env.HOPE_QUEUE_REFUND});
    await staleRefund.getByRole('button',{name:action,exact:true}).waitFor();
    for(const [tab,card,fact,line] of [[page,refund,'VERIFIED_ORIGINAL','实付核对：实付已核实。此操作不发送退款。'],
      [staleTab,staleRefund,'ALREADY_VERIFIED','实付核对：实付此前已核实，无需重复查询。此操作不发送退款。']]){
      const proof=tab.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&
        new URL(r.url()).pathname.endsWith('/verify-original-payment'));
      await card.getByRole('button',{name:action,exact:true}).click();
      assert.equal((await (await proof).json()).status,fact);
      await tab.locator('#admin-message').getByText(line,{exact:true}).waitFor();
    }
    await staleTab.close();
    assert.deepEqual(errors,[]);

    const seller=await browser.newPage({viewport:{width:390,height:844},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
    await seller.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    const [verified,anomaly]=[process.env.HOPE_CODES_VERIFIED,process.env.HOPE_CODES_ANOMALY];
    const vendorReport=seller.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname==='/api/hope/vendor/reports/orders');
    await seller.goto(origin+'/vendor?mock_openid=scope-vendor');
    const reportBox=seller.locator('.j-vendor-report');
    await reportBox.locator(':scope > summary').click();
    await reportBox.getByText('期间经营与资金流水',{exact:true}).click();
    const reply=await (await vendorReport).json();
    assert.equal(reply.summary.expected_fen,300);
    for(const [ref,proof,label] of [[verified,true,'应分（元）：3.00'],
      [anomaly,false,'佣金报价快照（元，未核实，不计应付）：3.00']]){
      const item=reply.items.find(row=>row.case_ref===ref);
      assert.equal(item?.paid_verified,proof);
      assert.equal(item?.expected_fen,300);
      assert.ok(!('transaction_id' in item)&&!('channel_payment_verified' in item));
      const card=reportBox.locator('details.subcard').filter({hasText:ref});
      await card.locator('summary').click();
      await card.getByText(label,{exact:true}).waitFor();
      if(!proof)assert.equal(await card.getByText('应分（元）：3.00',{exact:true}).count(),0);
    }
    console.log('PASS global versus two scoped batches; seller quote-only disclosure; localized administrative queue');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
