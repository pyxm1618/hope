'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const path=require('node:path');
const {mkdirSync}=require('node:fs');
const origin=process.env.HOPE_BROWSER_ORIGIN;
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const screenshotDir=process.env.HOPE_VISUAL_DIR;
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE || undefined,args:['--disable-dev-shm-usage']});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:1000},locale:'zh-CN',timezoneId:'Asia/Shanghai'});
    page.setDefaultTimeout(9000);
    const errors=[], network=[];
    page.on('pageerror',err=>errors.push(err.message));
    page.on('response',r=>{if(!r.url().includes('/api/')&&!r.ok())network.push(r.status()+': '+r.url())});
    await page.route('**/*',r=>{if(new URL(r.request().url()).origin===origin)return r.continue();network.push(r.request().url());return r.abort();});
    assert.equal((await page.goto(origin+'/previous-admin')).status(),200);
    assert.equal(await page.locator('#admin-workspace').isVisible(),false);
    await page.locator('#admin-password').fill(process.env.HOPE_OPS_PASS);
    await page.locator('#admin-login button').click();
    await page.locator('#admin-workspace').waitFor({state:'visible',timeout:8000});
    async function editFilters(panel){
      const fold=panel.locator('.op-filter-fold');
      assert.equal(await fold.getAttribute('open'),null);
      const trigger=fold.locator('summary').first();
      await trigger.focus();
      await page.keyboard.press('Enter');
      await fold.locator('form').waitFor();
      return fold;
    }
    const initial=page.locator('[data-panel=ops-summary]');
    const summaryFold=await editFilters(initial);
    const summary=summaryFold.locator('form');
    await summary.locator('[name=start]').fill('2026-12-24');
    await summary.locator('[name=end]').fill('2026-12-25');
    await summary.getByRole('button',{name:'查询'}).click();
    await page.locator('#ops-summary-figures').getByText('¥46.00',{exact:true}).waitFor({timeout:9000});
    await page.locator('#ops-summary-shops').getByText('模拟花摊',{exact:false}).waitFor({timeout:9000});
    await summary.waitFor({state:'hidden'});
    assert.match(await summaryFold.locator('summary').first().innerText(),/2026\.12\.24 — 12\.25/);
    const views=[
      ['summary','#ops-summary-figures','参考余额'],
      ['codes','#codes-list','模拟未绑定摊位'],
      ['shops','#ops-report-shops','模拟花摊'],
      ['payments','#ops-report-payments','¥15.00'],
      ['ledger','#ops-report-ledger','快照时间'],
      ['usage','#ops-usage-detail','当前样本未达到披露门槛'],
      ['cases','#admin-work-items','分账异常'],
    ];
    if(screenshotDir)mkdirSync(screenshotDir,{recursive:true});
    for(const [id,selector,expected] of views){
      await page.locator('#operations aside a[href="#ops-'+id+'"]').click();
      await page.locator('[data-panel=ops-'+id+']').waitFor({state:'visible'});
      await page.locator(selector).getByText(expected,{exact:false}).first().waitFor({timeout:9000});
      // Align the period wherever the official operator example uses the
      // two-day ledger. The usage cohort is intentionally independent.
      if(['shops','payments','ledger'].includes(id)){
        const fold=await editFilters(page.locator('[data-panel=ops-'+id+']'));
        const form=fold.locator('form');
        await form.locator('[name=start]').fill('2026-12-24');
        await form.locator('[name=end]').fill('2026-12-25');
        const updated=page.waitForResponse(r=>r.ok() && new URL(r.url()).searchParams.get('start')==='2026-12-24');
        await form.getByRole('button',{name:'查询',exact:true}).click();
        await updated;
        await form.waitFor({state:'hidden'});
        assert.match(await fold.locator('summary').first().innerText(),/2026\.12\.24 — 12\.25/);
        if(id==='ledger')await page.locator('#ops-ledger-figures').getByText('¥49.00',{exact:true}).waitFor();
        if(id==='shops'){
          const section=page.locator('#ops-shop-detail'), picker=section.getByLabel('选择摊位详情');
          await section.getByRole('heading',{name:/模拟糖葫芦摊/}).waitFor();
          const options=await picker.locator('option').evaluateAll(values=>values.map(o=>({value:o.value,label:o.textContent})));
          const alternative=options.find(x=>!x.label.includes('模拟糖葫芦摊'));
          assert(alternative);
          await picker.selectOption(alternative.value);
          await section.getByRole('heading',{name:new RegExp(alternative.label.split(' · ')[0])}).waitFor();
          await section.getByRole('link',{name:/历次用码/}).waitFor();
        }
        if(id==='payments')await page.locator('#ops-payment-detail').getByText('原单归属',{exact:true}).waitFor();
      }
      if(id==='codes'){
        const generate=page.locator('#codes-operations').getByText('生成一批码',{exact:true});
        await generate.focus();await page.keyboard.press('Enter');
        await page.locator('#codes-create').getByLabel('生成数量').waitFor();
        await generate.focus();await page.keyboard.press('Space');
        await page.locator('#codes-create').waitFor({state:'hidden'});
        const select=page.locator('#codes-list').getByRole('row').filter({hasText:'模拟未绑定摊位'}).getByRole('button',{name:/选择推广码/});
        await select.click();
        await page.locator('#codes-bind-actions').getByRole('button',{name:'生成激活码',exact:true}).waitFor();
        assert.match(await page.locator('#codes-print-actions').getByRole('link',{name:'下载本批公开码'}).getAttribute('href'),/^\/api\/hope\/admin\/codes\/batch\/\d+\/print$/);
        await page.locator('#codes-report-export').getByRole('button',{name:'下载本筛选的 CSV',exact:true}).waitFor();
        const figures=page.locator('#ops-codes-figures'), inventory=page.locator('#codes-list');
        const configs=[
          ['已发出','EVER_DELIVERED','曾实际交付',3],
          ['已绑定','EVER_BOUND','曾核实绑定',2],
          ['可推广','AVAILABLE','当前可推广',2],
          ['已暂停','PAUSED','当前已暂停',0],
          ['已作废','DISABLED','永久作废',0],
          ['累计生成',null,'全部推广码',5],
        ];
        for(const [label,query,breadcrumb,total] of configs){
          const tile=figures.getByRole('link').filter({has:page.getByText(label,{exact:true})});
          assert.equal(await tile.locator('strong').innerText(), total+' 张');
          const response=page.waitForResponse(r=>{
            const url=new URL(r.url());
            return r.ok() && url.pathname==='/api/hope/admin/codes' && url.searchParams.get('state')===query;
          });
          await tile.click();
          const {items}=await (await response).json();
          assert.equal(items.length,total, label+' count/list should use one fact');
          await page.waitForFunction(scope=>document.getElementById('codes-scope').textContent===scope,breadcrumb);
          await inventory.locator('table').waitFor();
          await page.waitForFunction(n=>document.querySelectorAll('#codes-list tbody tr').length===n,total);
          if(query==='EVER_DELIVERED'){
            await inventory.getByText('模拟糖葫芦摊',{exact:true}).waitFor();
            await inventory.getByText('模拟花摊',{exact:true}).waitFor();
            await inventory.getByText('模拟未绑定摊位',{exact:true}).waitFor();
          }
        }
      }
      if(id==='payments'){
        const shortcut=page.locator('#ops-find-orders');
        await shortcut.focus();await page.keyboard.press('Enter');
        const query=page.locator('#ops-toolbar-payments input[name=search]');
        assert.equal(await query.evaluate(el=>document.activeElement===el),true);
        assert.equal(await shortcut.getAttribute('aria-expanded'),'true');
        await page.locator('#ops-filter-payments > summary').press('Space');
        await query.waitFor({state:'hidden'});
      }
      if(id==='ledger'){
        const exception=page.locator('[data-panel=ops-ledger] summary').filter({hasText:'订单日对账与累计指标'});
        await exception.click();await page.locator('#ledger-day').waitFor();await exception.click();
        await page.locator('#ledger-day').waitFor({state:'hidden'});
      }
      if(id==='cases')await page.locator('#ops-case-detail').getByText('内部核对',{exact:false}).waitFor();
      assert.equal(await page.locator('#operations [data-panel]:visible').count(),1);
      await page.evaluate(()=>document.fonts.ready);
      const panel=page.locator('[data-panel=ops-'+id+']');
      const toolbar=await panel.locator('.op-toolbar').boundingBox();
      assert.ok(Math.abs(toolbar.height-20.14)<.1,id+' toolbar should be one typography line: '+toolbar.height);
      const compact=await panel.evaluate(el=>{
        const r=el.closest('#operations').getBoundingClientRect();
        const card=el.querySelector('.op-stats a,.op-card');
        return +(card.getBoundingClientRect().y-r.y).toFixed(2);
      });
      console.log(id,'first-card-y',compact,'bar-height',toolbar.height);
      if(screenshotDir)await page.locator('#operations').screenshot({path:path.join(screenshotDir,id+'.png')});
      for(const width of [320,1440]){
        await page.setViewportSize({width,height:1000});
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,id+' overflows at '+width+'px');
        if(width===320 && id!=='usage'){
          const fold=await editFilters(panel);
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,id+' expanded editor overflows at 320px');
          if(id==='cases'){
            const controls=fold.locator('form');
            await controls.locator('#work-reason').selectOption('SPLIT_REVIEW');
            const reply=page.waitForResponse(r=>r.ok()&&new URL(r.url()).searchParams.get('reason')==='SPLIT_REVIEW');
            await controls.getByRole('button',{name:'筛选待处理'}).click();await reply;
            await controls.waitFor({state:'hidden'});
            assert.match(await fold.locator('summary').first().innerText(),/分账异常/);
          }else{
            const trigger=fold.locator('summary').first();
            await trigger.focus();
            await page.keyboard.press('Space');
            await fold.locator('form').waitFor({state:'hidden'});
          }
        }
      }
      console.log('PASS',id);
    }
    await page.locator('#operations aside a[href="#ops-summary"]').click();
    await initial.waitFor({state:'visible'});
    const timeFold=await editFilters(initial), dateForm=timeFold.locator('form');
    await dateForm.locator('[name=start]').fill('2026-12-24');
    await dateForm.locator('[name=end]').fill('2026-12-25');
    await dateForm.locator('[name=begin_clock]').fill('20:30');
    await dateForm.locator('[name=finish_clock]').fill('00:15');
    async function resubmitRange(){
      const responses=['orders','vendors'].map(view=>page.waitForResponse(r=>{
        const u=new URL(r.url());return r.ok()&&u.pathname.endsWith('/reports/'+view)&&u.searchParams.has('from_time');
      }));
      await dateForm.getByRole('button',{name:'查询',exact:true}).click();
      await Promise.all(responses);await dateForm.waitFor({state:'hidden'});
    }
    await resubmitRange();await editFilters(initial);await resubmitRange(); // same parameters must refresh both views
    const drillTime=page.waitForResponse(r=>{
      const u=new URL(r.url());return r.ok()&&u.pathname.endsWith('/reports/orders')&&u.searchParams.get('from_time')==='2026-12-24T20:30';
    });
    await page.locator('#ops-summary-figures').getByRole('link',{name:/顾客实付/}).click();
    const drilled=new URL((await drillTime).url());assert.equal(drilled.searchParams.get('to_time'),'2026-12-25T00:15');
    await page.locator('#ops-report-payments thead').getByText('顾客金额（元）',{exact:true}).waitFor();
    await page.locator('[data-panel=ops-payments]').getByRole('button',{name:'跨日流水',exact:true}).first().click();
    await page.locator('[data-panel=ops-ledger] #ops-report-ledger').getByText('该订单全周期（含跨日）',{exact:false}).first().waitFor({timeout:9000});
    await page.locator('[data-panel=ops-ledger]').getByRole('link',{name:'核对微信账单',exact:false}).click();
    await page.locator('body.op-detail #desk').waitFor({timeout:9000});
    await page.goto(origin+'/h5/cases?role=admin');
    await page.locator('body.op-detail #cases').waitFor({timeout:9000});
    await page.goto(origin+'/previous-admin#ops-cases');
    await page.locator('#operations').waitFor();
    await page.locator('#operations aside a[href="#ops-codes"]').click();
    const cards=page.locator('#ops-codes-figures'), list=page.locator('#codes-list');
    const tile=name=>cards.getByRole('link').filter({has:page.getByText(name,{exact:true})});
    const control=label=>page.locator('#codes-bind-actions').getByRole('button',{name:label,exact:true});
    const done=page.locator('#codes-status');
    await tile('已发出').click();
    const selectC=list.getByRole('row').filter({hasText:'模拟未绑定摊位'}).getByRole('button',{name:/选择推广码/});
    await selectC.click();
    const selectedCode=(await selectC.getAttribute('aria-label')).replace('选择推广码 ','');
    await control('生成激活码').click();
    await page.locator('#codes-secret').waitFor();
    const invite=await page.locator('#codes-private').inputValue();
    assert.ok(/^[A-Z0-9]{6}$/.test(invite),'six-character activation for selected code only');
    await page.locator('#codes-refresh').click();
    await page.waitForFunction(code=>document.querySelector('#codes-list button[aria-pressed=true]')?.getAttribute('aria-label')==='选择推广码 '+code,selectedCode);
    assert.ok(await page.locator('#codes-private').inputValue()===invite);
    assert.equal(await page.locator('#codes-scope').innerText(),'曾实际交付');

    let failNextMetrics=true;
    await page.route('**/api/hope/admin/codes/metrics',r=>{
      if(failNextMetrics){failNextMetrics=false;return r.fulfill({status:503,json:{detail:'模拟读失败'}});}
      return r.continue();
    });
    await control('仅暂停新订单').click();
    let dialog=page.getByRole('dialog',{name:/暂停推广码/});
    const reason='🔎'+'暂停'.repeat(57)+'原因135';assert.equal([...reason].length,120);
    const reasonField=dialog.getByLabel('暂停原因');await reasonField.focus();await page.keyboard.insertText(reason);assert.equal(await reasonField.inputValue(),reason);
    const committed=page.waitForResponse(r=>r.ok()&&new URL(r.url()).pathname.endsWith('/pause'));
    await dialog.getByRole('button',{name:'确认暂停'}).click();assert.equal((await committed).request().postDataJSON().reason,reason);
    // The list is already stale while the refresh is in flight. Wait for its failure notice.
    await done.filter({hasText:'名单和统计未更新'}).waitFor();
    assert.equal(await list.getAttribute('data-stale'),'true');
    assert.match(await done.innerText(),/已记录操作。名单和统计未更新/);
    assert.equal(await tile('已暂停').locator('strong').innerText(),'0 张');
    assert.equal(await page.locator('#codes-scope').innerText(),'曾实际交付');
    assert.equal(await page.locator('#codes-bind-actions').evaluate(e=>e.inert),true);
    await page.locator('#codes-refresh').click();
    await control('恢复').waitFor();
    await page.waitForFunction(()=>document.querySelector('#codes-list').dataset.stale==='false');
    assert.equal(await tile('已暂停').locator('strong').innerText(),'1 张');
    assert.equal(await selectC.getAttribute('aria-pressed'),'true');
    await control('恢复').click();
    dialog=page.getByRole('dialog',{name:'恢复推广码'});
    const reviewId='🔎'+'核'.repeat(114)+'凭证135';assert.equal([...reviewId].length,120);
    const reviewField=dialog.getByLabel('运营复核凭证编号');await reviewField.focus();await page.keyboard.insertText(reviewId);assert.equal(await reviewField.inputValue(),reviewId);
    const restored=page.waitForResponse(r=>r.ok()&&r.url().endsWith('/resume'));await dialog.getByRole('button',{name:'确认恢复'}).click();assert.equal((await restored).request().postDataJSON().reason,reviewId);
    await control('仅暂停新订单').waitFor();
    assert.equal(await tile('已暂停').locator('strong').innerText(),'0 张');

    // A failed drill must remove the previous rows rather than present
    // another scope's actionable inventory as this result.
    failNextMetrics=true;
    await tile('已绑定').click();
    await done.filter({hasText:'本次范围无结果'}).waitFor();
    assert.equal(await page.locator('#codes-scope').innerText(),'曾核实绑定（待查询）');
    assert.equal(await list.locator('tbody tr').count(),0);
    assert.equal(await list.evaluate(el=>el.inert),true);
    let fullMetricsReads=0, extraCodeTotalsReads=0;
    const unexpected=()=>{extraCodeTotalsReads++;};
    const global=()=>{fullMetricsReads++;};
    page.on('request',r=>{
      const path=new URL(r.url()).pathname;
      if(path==='/api/hope/admin/metrics')global();
      if(path==='/api/hope/admin/codes/metrics')unexpected();
    });
    await page.locator('#admin-refresh').click();
    await page.waitForFunction(()=>document.querySelector('#codes-list').dataset.stale==='false'
      && document.getElementById('codes-scope').textContent==='曾核实绑定');
    assert.equal(await list.locator('tbody tr').count(),2);
    assert.equal(fullMetricsReads,1);
    assert.equal(extraCodeTotalsReads,0,'toolbar refresh reuses its already-requested totals');
    await tile('已发出').click();
    await selectC.click();
    const creation=page.locator('#codes-operations').getByText('生成一批码',{exact:true});
    await creation.click();
    const createForm=page.locator('#codes-create');
    await createForm.locator('[name=name]').fill('同页刷新测试');
    await createForm.locator('[name=location]').fill('测试地点');
    await createForm.locator('[name=prefix]').fill('COUNT');
    await createForm.getByRole('button',{name:'批量生成'}).click();
    await page.waitForFunction(()=>document.querySelector('#codes-status').textContent==='已批量生成推广码');
    assert.equal(await tile('累计生成').locator('strong').innerText(),'6 张');
    assert.equal(await tile('已发出').locator('strong').innerText(),'3 张');
    assert.equal(await page.locator('#codes-scope').innerText(),'曾实际交付');
    assert.equal(await selectC.getAttribute('aria-pressed'),'true');
    await tile('累计生成').click();
    await list.getByRole('row').filter({hasText:/COUNT/}).getByRole('button',{name:/选择推广码/}).click();
    await control('生成激活码').click();
    await page.locator('#codes-secret').waitFor();
    await control('重新生成激活码').waitFor();
    await control('登记／更正交付').click();
    dialog=page.getByRole('dialog',{name:'登记实际交付'});
    await dialog.getByText(/当前激活码将立即失效/).waitFor();
    await dialog.getByRole('button',{name:'取消'}).click();
    assert(await page.locator('#codes-private').evaluate(e=>e.value.length===6));
    await control('登记／更正交付').click();
    dialog=page.getByRole('dialog',{name:'登记实际交付'});
    await dialog.getByLabel('接收人').fill('同页测试摊位');
    await dialog.getByLabel('实际交付时间（北京时间）').fill('2026-12-24T21:00');
    await dialog.getByRole('button',{name:'确认交付'}).click();
    await list.getByText('同页测试摊位',{exact:true}).waitFor();
    await done.filter({hasText:'原激活码已失效。请重新生成激活码并发给摊主。'}).waitFor();
    assert(await page.locator('#codes-secret').isHidden());
    await control('生成激活码').waitFor();
    assert.equal(await tile('已发出').locator('strong').innerText(),'4 张');
    console.log('PASS same-operator code refresh, read failure, action retention, explicit retry and invite context');
    await page.locator('#admin-logout').click();
    await page.locator('#admin-workspace').waitFor({state:'hidden'});
    assert.equal(await page.locator('#admin-work-items').innerText(),'');
    assert.deepEqual(errors,[]);
    assert.deepEqual(network,[]);
    console.log('PASS order cross-day drill, bill page, logout data clearing; no page errors or external requests');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
