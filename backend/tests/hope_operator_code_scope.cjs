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
    await page.goto(origin+'/previous-admin#ops-codes');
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
    // Fail only the unscoped GET, not the real database write or inventory reads.
    const globalTime=page.locator('#ops-code-meter-updated'), globalStatus=page.locator('#ops-code-meter-status');
    const lastGood=await globalTime.getAttribute('datetime'), lastGoodLabel=await globalTime.textContent();
    assert.ok(lastGood&&lastGoodLabel.includes('北京时间'));
    const globalMetrics=u=>u.pathname==='/api/hope/admin/metrics'&&!u.search;
    const failOverview=r=>r.fulfill({status:503,json:{detail:'合成概览读失败'}});
    await page.route(globalMetrics,failOverview);
    await panel.getByText('生成一批码',{exact:true}).click();
    const create=panel.locator('#codes-create');
    await create.getByLabel('批次名',{exact:true}).fill('C-复核批次');
    await create.getByLabel('编号前缀',{exact:true}).fill('AUDITC');
    const saved=page.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname==='/api/hope/admin/codes');
    const readFailed=page.waitForResponse(r=>r.status()===503&&globalMetrics(new URL(r.url())));
    await create.getByRole('button',{name:'批量生成',exact:true}).click();
    const added=(await (await saved).json()).items[0].code;
    await readFailed;
    await point('累计生成',[a,b1,b2,added]);
    await panel.locator('#codes-status').getByText('已批量生成推广码',{exact:true}).waitFor();
    await page.locator('#operations aside a[href="#ops-summary"]').click();
    const overviewTotal=page.locator('#ops-code-meter .meter').filter({has:page.getByText('累计生成',{exact:true})}).locator('strong');
    await globalStatus.getByText('全站推广码统计更新失败。暂保留上次结果与时间，当前为旧值。请点顶部「刷新」重试。',{exact:true}).waitFor();
    assert.equal(await overviewTotal.innerText(),'3');
    assert.equal(await globalTime.getAttribute('datetime'),lastGood);
    assert.equal(await globalTime.textContent(),lastGoodLabel);
    await page.unroute(globalMetrics,failOverview);
    const reread=page.waitForResponse(r=>r.ok()&&globalMetrics(new URL(r.url())));
    await page.locator('#admin-refresh').click();
    const fresh=await (await reread).json();
    assert.equal(fresh.funnel.promo_codes.generated,4);
    await overviewTotal.getByText('4',{exact:true}).waitFor();
    assert.equal(await globalStatus.textContent(),'');
    assert.equal(await globalTime.getAttribute('datetime'),fresh.as_of);
    let sawOld,finishOld;
    const oldStarted=new Promise(resolve=>{sawOld=resolve;});
    const oldCanReply=new Promise(resolve=>{finishOld=resolve;});
    let held=false;
    const outOfOrder=async route=>{
      if(held)return route.continue();
      held=true;sawOld();
      await oldCanReply;
      return failOverview(route);
    };
    await page.route(globalMetrics,outOfOrder);
    await page.locator('#admin-refresh').click();await oldStarted;
    const currentReply=page.waitForResponse(r=>r.ok()&&globalMetrics(new URL(r.url())));
    await page.locator('#admin-refresh').click();await (await currentReply).finished();
    const oldReply=page.waitForResponse(r=>r.status()===503&&globalMetrics(new URL(r.url())));
    finishOld();await (await oldReply).finished();
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert.equal(await overviewTotal.innerText(),'4');
    assert.equal(await globalStatus.textContent(),'','an older failed read must not mark the newer success stale');
    await page.unroute(globalMetrics,outOfOrder);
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
    await staleTab.goto(origin+'/previous-admin#ops-cases');
    await staleTab.locator('#ops-refunds-tools > summary').click();
    const staleRefund=staleTab.locator('#admin-refunds .subcard').filter({hasText:process.env.HOPE_QUEUE_REFUND});
    await staleRefund.getByRole('button',{name:action,exact:true}).waitFor();
    const reportsTab=await operator.newPage();reportsTab.setDefaultTimeout(8000);
    await reportsTab.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
    await reportsTab.goto(origin+'/previous-admin#ops-payments');
    const orderRef=process.env.HOPE_QUEUE_ORDER;
    const payments=reportsTab.locator('#ops-report-payments');
    const query=reportsTab.locator('#ops-toolbar-payments form');
    async function chooseOrder(ref){
      await reportsTab.locator('#ops-find-orders').click();
      await query.locator('[name=search]').fill(ref);
      const filtered=reportsTab.waitForResponse(r=>{
        const u=new URL(r.url());return r.ok()&&u.pathname==='/api/hope/admin/reports/orders'&&u.searchParams.get('search')===ref;
      });
      await query.getByRole('button',{name:'查询',exact:true}).click();
      const result=await (await filtered).json();
      assert.deepEqual(result.items.map(order=>[order.order_no,order.payment,order.channel_payment_verified]),[[ref,'PAID',false]]);
      const orderRow=payments.locator('tbody tr').filter({has:reportsTab.getByRole('button',{name:'查看原单摘要 '+ref,exact:true})});
      await orderRow.locator('details.op-row-detail > summary').click();
      return orderRow.getByRole('button',{name:'核实历史原单实付',exact:true});
    }
    const reportAction=await chooseOrder(orderRef);
    const pathFor=ref=>u=>u.pathname==='/api/hope/admin/orders/'+ref+'/verify-original-payment';
    const verifyPath=pathFor(orderRef);
    const waitForProof=(tab,status,path=verifyPath)=>tab.waitForResponse(r=>r.status()===status&&r.request().method()==='POST'&&path(new URL(r.url())));
    const pendingText='实付核对：尚未核实原交易，保持待核。此操作不发送退款。';
    // Exercise the actual 409 by simulating the channel's normal not-found result in Python.
    const refused=waitForProof(reportsTab,409);await reportAction.click();await refused;
    await payments.getByText('暂未核实原交易，保持待核，不可退款',{exact:true}).waitFor();
    const queueRefused=waitForProof(page,409);
    await refund.getByRole('button',{name:action,exact:true}).click();await queueRefused;
    await page.locator('#admin-message').getByText('暂未核实原交易，保持待核，不可退款',{exact:true}).waitFor();
    for(const [tab,button,region,res] of [[reportsTab,reportAction,payments,{}],
      [reportsTab,reportAction,payments,{status:'UNKNOWN'}],
      [page,refund.getByRole('button',{name:action,exact:true}),page.locator('#admin-message'),{}],
      [page,refund.getByRole('button',{name:action,exact:true}),page.locator('#admin-message'),{status:'UNKNOWN'}]]){
      const stub=r=>r.fulfill({status:200,json:res});
      await tab.route(verifyPath,stub);
      const accepted=waitForProof(tab,200);await button.click();await accepted;
      await region.getByText(pendingText,{exact:true}).waitFor();
      await tab.unroute(verifyPath,stub);
    }
    for(const [tab,card,fact,line] of [[page,refund,'VERIFIED_ORIGINAL','实付核对：实付已核实。此操作不发送退款。'],
      [staleTab,staleRefund,'ALREADY_VERIFIED','实付核对：实付此前已核实，无需重复查询。此操作不发送退款。']]){
      const proof=tab.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&
        new URL(r.url()).pathname.endsWith('/verify-original-payment'));
      await card.getByRole('button',{name:action,exact:true}).click();
      assert.equal((await (await proof).json()).status,fact);
      await tab.locator('#admin-message').getByText(line,{exact:true}).waitFor();
    }
    await staleTab.close();
    const already=waitForProof(reportsTab,200);await reportAction.click();
    assert.equal((await (await already).json()).status,'ALREADY_VERIFIED');
    await payments.getByText('实付核对：实付此前已核实，无需重复查询。此操作不发送退款。',{exact:true}).waitFor();
    const reportOriginal=process.env.HOPE_REPORT_ORDER, verifyNewReport=await chooseOrder(reportOriginal);
    const verifiedReport=waitForProof(reportsTab,200,pathFor(reportOriginal));await verifyNewReport.click();
    assert.equal((await (await verifiedReport).json()).status,'VERIFIED_ORIGINAL');
    await payments.getByText('实付核对：实付已核实。此操作不发送退款。',{exact:true}).waitFor();
    await reportsTab.close();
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
