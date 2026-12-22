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
    assert.equal((await page.goto(origin+'/h5/admin')).status(),200);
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
        await page.locator('#codes-bind-actions').getByRole('button',{name:'输入核对码',exact:true}).waitFor();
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
    await page.goto(origin+'/h5/admin#ops-cases');
    await page.locator('#operations').waitFor();
    await page.locator('#admin-logout').click();
    await page.locator('#admin-workspace').waitFor({state:'hidden'});
    assert.equal(await page.locator('#admin-work-items').innerText(),'');
    assert.deepEqual(errors,[]);
    assert.deepEqual(network,[]);
    console.log('PASS order cross-day drill, bill page, logout data clearing; no page errors or external requests');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
