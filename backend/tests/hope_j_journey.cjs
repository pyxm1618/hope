// J studio acceptance using the real H5 entry and a private local fixture.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const path = require('node:path');

(async()=>{
  const origin=process.env.HOPE_BROWSER_ORIGIN;
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const browser=await chromium.launch({executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE,headless:true,args:['--disable-dev-shm-usage','--no-sandbox']});
  const errors=[],external=[];
  try {
    const width=Number(process.env.HOPE_J_WIDTH||390);
    const ctx=await browser.newContext({viewport:{width,height:844},deviceScaleFactor:1,isMobile:true,hasTouch:true});
    await ctx.route('**/*',route=>{
      if(new URL(route.request().url()).origin!==origin){external.push(route.request().url());return route.abort();}
      return route.continue();
    });
    const page=await ctx.newPage();
    page.setDefaultTimeout(9000);
    page.on('pageerror',error=>errors.push(error.message));
    await page.clock.setFixedTime(new Date(process.env.HOPE_BROWSER_NOW));
    const active=code=>page.locator('article[data-j-page="'+code+'"]:visible');
    const check=async code=>{
      const root=active(code);
      await root.waitFor();
      await page.evaluate(()=>document.fonts.ready);
      assert.equal(await root.evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
      for(const box of await root.locator('.j-guide-actions .secondary:visible').evaluateAll(elements=>
        elements.map(b=>{const {width,height}=b.getBoundingClientRect();return {width,height};}))){
        assert.ok(box.width>=44&&box.height>=44,'J guidance secondary targets are independently tappable');
      }
      const dir=process.env.HOPE_J_JOURNEY_SHOTS;
      if(dir)await root.screenshot({path:path.join(dir,code+'-'+width+'.png'),animations:'disabled'});
      return root;
    };
    const open = await page.goto(origin+'/h5?mock_openid=j-journey-owner');
    assert.equal(open.status(),200);
    await page.locator('#view-home').waitFor();
    async function start(){
      const root=page.locator('#view-home');
      await root.getByRole('button',{name:/继续写|去写|开始写/}).first().click();
    }
    async function fillSheet(values){
      const dlg=page.locator('#input-sheet');
      await dlg.waitFor();
      for(const [i,value] of values.entries())
        await dlg.locator('input,textarea').nth(i).fill(value);
      await dlg.locator('#sheet-submit').click();
    }
    if(process.env.HOPE_J_PHASE==='original-retry'){
      const payloads=[];
      page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/ai/turn'))payloads.push(r.postDataJSON());});
      await start();const opening=await check('03');
      await opening.locator('#j-idea').fill('陪妈妈一起散步');
      await opening.getByRole('button',{name:'陪我想一想'}).click();
      const paused=await check('30');await paused.locator('[data-j-act=retry]').click();
      const next=await check('04');assert(await next.isVisible());
      assert.equal(payloads.length,2);assert.deepEqual(payloads[0],payloads[1]);assert.deepEqual(errors,[]);
    }else if(process.env.HOPE_J_PHASE==='guide-states'){
      const aiRequests=[];
      page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/ai/turn'))aiRequests.push(r);});
      await start();
      const opening=await check('03');
      async function bottomHome(){
        const menu=page.locator('#j-navigation');
        if(await menu.getAttribute('open')===null)await menu.locator('summary').tap();
        await menu.locator('[data-nav=home]').tap();
      }
      const posts=[];page.on('request',r=>{if(r.method()==='POST')posts.push(r.postData()||'');});
      await opening.locator('#j-idea').fill('只在本地的未发送文字');
      await bottomHome();await page.locator('#input-sheet:visible #sheet-cancel').click();
      assert.equal(await opening.locator('#j-idea').inputValue(),'只在本地的未发送文字');
      await bottomHome();await page.getByRole('button',{name:'舍弃未保存的修改并离开',exact:true}).click();
      await page.locator('#view-home:visible').waitFor();
      assert(!posts.some(body=>body.includes('只在本地的未发送文字')));
      await start();assert.equal(await opening.locator('#j-idea').inputValue(),'');
      await opening.locator('#j-idea').fill('先把周末留出来');
      await opening.getByRole('button',{name:/还没想好/}).click();
      assert.match(await opening.locator('h3').innerText(),/过去一年/);
      assert.equal(await opening.locator('#j-idea').inputValue(),'先把周末留出来');
      assert.equal(aiRequests.length,0);
      await opening.getByRole('button',{name:'陪我想一想'}).click();
      const options=await check('04');
      assert.equal(await options.locator('input:checked').count(),0);
      // The original input has already been accepted; opening this new question does not make it a dirty editor.
      await bottomHome();await page.locator('#view-home:visible').waitFor();assert(!await page.locator('#input-sheet').isVisible());
      await start();await check('04');
      await options.locator('input[name=j-answer]').first().check();
      await bottomHome();await page.locator('#input-sheet:visible #sheet-cancel').click();
      assert.equal(await options.locator('input:checked').count(),1);
      await options.getByRole('button',{name:'写下其他答案'}).click();
      await options.locator('#j-followup').fill('追问中的本地答复');
      await bottomHome();await page.locator('#input-sheet:visible #sheet-cancel').click();
      assert.equal(await options.locator('#j-followup').inputValue(),'追问中的本地答复');
      await options.locator('#j-followup').fill('');

      await options.getByRole('button',{name:'继续',exact:true}).click();
      assert.equal(aiRequests.length,1);
      await options.getByRole('button',{name:'先试写一句'}).click();
      let draft=await check('05');
      assert.match(await draft.innerText(),/尚未封存/);
      assert.equal(await draft.locator('#j-wish').inputValue(),'先把周末留出来');
      const sheet=page.locator('#input-sheet'),tone=draft.locator('[data-j-act=tone]');
      const toneCalls=[];
      page.on('request',r=>{if(r.url().endsWith('/ai/tone'))toneCalls.push(r);});
      await tone.click();
      await sheet.getByRole('radio',{name:'温柔'}).check();
      await sheet.locator('#sheet-cancel').click();
      assert.equal(toneCalls.length,0);
      await tone.click();
      assert.equal(await sheet.locator('input:checked').count(),0);
      assert.ok(await sheet.evaluate(d=>d.scrollWidth<=d.clientWidth));
      await sheet.getByRole('radio',{name:'坚定'}).check();
      if(process.env.HOPE_J_JOURNEY_SHOTS)
        await page.screenshot({path:path.join(process.env.HOPE_J_JOURNEY_SHOTS,'tone-'+width+'.png')});
      await sheet.locator('#sheet-submit').click();
      await page.waitForFunction(()=>document.querySelector('#j-wish')?.value==='我一定要先把周末留出来');
      assert.equal(toneCalls.length,1);
      assert.equal(toneCalls[0].postDataJSON().target_tone,'firm');
      assert.ok(!await tone.isVisible());
      await draft.getByRole('button',{name:'换件事，重新想'}).click();
      await sheet.getByText(/旧|原分享/,{exact:false}).first().waitFor();
      await sheet.locator('#sheet-cancel').click();
      assert.equal(await draft.locator('#j-wish').inputValue(),'我一定要先把周末留出来');
      // Feedback parked by the top-left Back is still local even if the saved
      // main text is unchanged. Both Back and bottom navigation must guard it.
      await draft.getByRole('button',{name:'还差一点'}).click();
      await draft.locator('#j-feedback').fill('先别丢掉这条修改意见');
      await draft.locator('[data-j-act=back]').click();
      await draft.locator('[data-j-act=back]').click();
      await sheet.locator('#sheet-cancel').click();
      await bottomHome();await sheet.locator('#sheet-cancel').click();
      await draft.getByRole('button',{name:'还差一点'}).click();
      assert.equal(await draft.locator('#j-feedback').inputValue(),'先别丢掉这条修改意见');
      await draft.locator('#j-feedback').fill('');await draft.locator('[data-j-act=back]').click();
      await draft.locator('#j-wish').fill('我手写的新正文：陪妈妈');
      await draft.getByRole('button',{name:'还差一点'}).click();
      await draft.locator('#j-feedback').fill('不是工作，是兑现答应妈妈的事');
      await bottomHome();await page.locator('#input-sheet:visible #sheet-cancel').click();
      assert.equal(await draft.locator('#j-feedback').inputValue(),'不是工作，是兑现答应妈妈的事');

      await draft.getByRole('button',{name:'继续想一想'}).click();
      const noOptions=await check('04');
      assert.equal(aiRequests.at(-1).postDataJSON().editor_text,'我手写的新正文：陪妈妈');
      assert.equal(await noOptions.locator('input[type=radio]').count(),0);
      assert.equal(await noOptions.locator('#j-followup').isVisible(),true);
      await page.goto(origin+'/h5?mock_openid=j-journey-owner');
      await start();
      await check('04');
      assert.match(await noOptions.locator('h3').textContent(),/妈妈/);
      await noOptions.locator('#j-followup').fill('和她去看海');
      await noOptions.getByRole('button',{name:'先试写一句'}).click();
      draft=await check('05');
      assert.equal(await draft.locator('#j-wish').inputValue(),'和她去看海');
      await draft.locator('details.j-phrases summary').click();
      const callCount=aiRequests.length;
      await draft.getByRole('button',{name:'不是工作，是兑现答应妈妈的事',exact:true}).tap();
      await page.waitForFunction(()=>document.querySelector('#j-wish')?.value==='不是工作，是兑现答应妈妈的事',{},{timeout:3000});
      await draft.locator('details.j-phrases summary').click();
      await draft.getByRole('button',{name:'和她去看海',exact:true}).press('Enter');
      await fillSheet([]);
      await page.waitForFunction(()=>document.querySelector('#j-wish')?.value==='和她去看海',{},{timeout:3000});
      assert.equal(aiRequests.length,callCount);
      await draft.locator('#j-wish').fill('我没先按保存的手写正文');
      await draft.getByRole('button',{name:'还差一点'}).tap();
      await draft.locator('#j-feedback').fill('先按这个意思试写');
      await draft.getByRole('button',{name:'再试写一句'}).tap();
      await page.waitForFunction(()=>document.querySelector('#j-wish')?.value==='先按这个意思试写');
      assert.equal(aiRequests.at(-1).postDataJSON().editor_feedback,true);
      assert.equal(aiRequests.at(-1).postDataJSON().editor_text,'我没先按保存的手写正文');
      await draft.locator('details.j-phrases summary').click();
      assert.equal(await draft.getByRole('button',{name:'我没先按保存的手写正文',exact:true}).isVisible(),true);
      await draft.getByRole('button',{name:'换件事，重新想'}).click();
      await fillSheet([]);
      const reset=await check('03');
      assert.equal(await reset.locator('#j-idea').inputValue(),'');
      assert.doesNotMatch(await reset.innerText(),/和她去看海|先把周末留出来/);
    }else if(process.env.HOPE_J_PHASE==='ceremony-seal'){
      await start();await (await check('03')).locator('#j-idea').fill('想在毕业前上台唱自己写的歌，又怕紧张到忘词。');
      await page.getByRole('button',{name:'陪我想一想'}).click();
      const asking=await check('04');
      assert.equal(await asking.locator('.previous p').textContent(),'“想在毕业前上台唱自己写的歌，又怕紧张到忘词。”');
      assert.equal(await asking.locator('h3').textContent(),'第一次上台，怎样就算成功？');
      assert.equal(await asking.locator('i[data-icon=music]').count(),1);
      await asking.getByRole('button',{name:'写下其他答案'}).click();
      await asking.locator('#j-followup').fill('紧张也能唱完\n整首歌。');
      await asking.getByRole('button',{name:'先试写一句'}).click();
      await (await check('05')).getByRole('button',{name:'确认并封存'}).click();
      await fillSheet([]);
      const sealed=await check('06');
      assert.doesNotMatch(await sealed.innerText(),/第一排|唱完自己写的那首歌/);
    }else if(process.env.HOPE_J_PHASE==='ceremony-open'){
      await page.locator('#view-home').getByRole('button',{name:'打开',exact:true}).click();
      await page.getByRole('button',{name:'打开这份礼物',exact:true}).click();
      const question=await check('07');
      assert.equal(await question.locator('h3').textContent(),'第一次上台，怎样就算成功？');
      assert.equal(await question.locator('#revisit-ans').inputValue(),'','the owner must author the new answer');
      assert.doesNotMatch(await question.innerText(),/第一排|唱完自己写的那首歌|紧张也能唱完/);
      await question.locator('#revisit-ans').fill('有人跟着我唱，\n哪怕只有一句。');
      await question.getByRole('button',{name:'拆开我的愿望'}).click();
      const opened=await check('08');
      assert.equal(await opened.locator('[data-icon=music]').count(),1);
      assert.equal(await opened.locator('.note p').innerText(),'万一忘词了，就看第一排。\n我会对口型。');
      assert.equal(await opened.locator('.then-now p').first().innerText(),'紧张也能唱完\n整首歌。');
      assert.equal(await opened.locator('.then-now p').last().innerText(),'有人跟着我唱，\n哪怕只有一句。');
      await opened.getByRole('button',{name:'查看当年的想法和简析'}).click();
      await page.locator('#input-sheet').waitFor();
      await page.locator('#sheet-submit').click();
      await opened.getByRole('button',{name:'记录结果'}).click();
      await check('24');
    }else if(process.env.HOPE_J_PHASE==='open'){
      await page.locator('#view-home').getByRole('button',{name:/^打开$|免费开封|到期开封|打开愿望|今天开封/}).first().click();
      const arrival=page.getByRole('button',{name:'打开这份礼物',exact:true});
      await arrival.click();
      const revisit=await check('07');
      assert.equal(await revisit.getByText('真实地去做一次',{exact:false}).count(),0,'old text absent before revisit choice');
      await revisit.locator('#revisit-ans').fill('现在，希望我会和朋友一起做。');
      await revisit.getByRole('button',{name:'拆开我的愿望'}).click();
      const revealed=await check('08');
      assert.equal(await revealed.locator('[data-icon=music]').count(),0);
      assert.match(await revealed.innerText(),/现在，希望我会和朋友一起做。/);
      assert.ok((await revealed.locator('.then-now').innerText()).includes('那时'));
      assert.ok((await revealed.locator('.then-now').innerText()).includes('现在'));
    }else{
      await start();
      const opening=await check('03');
      await opening.locator('#j-idea').fill('我想真实地去做一次，但会紧张。');
      if(process.env.HOPE_J_PHASE==='pause'){
        await opening.getByRole('button',{name:'陪我想一想'}).click();
        const paused=await check('30');
        assert.equal(await paused.locator('.message .hand').innerText(),'我想真实地去做一次，但会紧张。');
        await paused.locator('[data-j-act=hand]').click();
        const field=page.locator('#j-wish');
        assert.equal(await field.inputValue(),'我想真实地去做一次，但会紧张。');
        await field.fill('我真实地去做一次。');
        await check('05');
      }else{
        await opening.getByRole('button',{name:'陪我想一想'}).click();
        const followup=await check('04');
        assert.equal(await followup.locator('i[data-icon=music]').count(),0);
        assert.match(await followup.locator('.previous p').innerText(),/我想真实地去做一次，但会紧张。/);
        if(!await followup.locator('#j-followup').isVisible())
          await followup.getByRole('button',{name:'写下其他答案'}).click();
        await followup.locator('#j-followup').fill('紧张也会做完。');
        await followup.getByRole('button',{name:'先试写一句'}).click();
        const confirmation=await check('05');
        assert.match(await confirmation.locator('#j-wish').inputValue(),/紧张也会做完/);
        await confirmation.getByRole('button',{name:'确认并封存'}).click();
        let release;
        const gate=new Promise(resolve=>{release=resolve;});
        await page.route('**/api/hope/wishes/mine',async r=>{await gate;await r.continue();},{times:1});
        const sealedAck=page.waitForResponse(r=>r.ok()&&r.request().method()==='POST'&&new URL(r.url()).pathname.endsWith('/seal'));
        await fillSheet([]);
        const sealed=await check('06');
        const receipt=await (await sealedAck).json();
        const fullRef=sealed.getByRole('textbox',{name:'完整纪念票编号',exact:true});
        const showRef=sealed.getByLabel('查看完整纪念票编号',{exact:true});
        assert.equal(await fullRef.isVisible(),false);
        assert.equal(await showRef.evaluate(n=>getComputedStyle(n).fontSize),'13px');
        await showRef.press('Enter');
        assert.equal(await fullRef.inputValue(),receipt.ticket_no);
        await fullRef.focus();
        assert.ok(await fullRef.evaluate(n=>n.readOnly&&n.selectionEnd===n.value.length&&n.selectionStart===0));
        await showRef.press('Space');
        assert.equal(await fullRef.isVisible(),false);
        assert.doesNotMatch(await sealed.innerText(),/真实地去做|紧张也会做完/);
        const qr=sealed.locator('.j-ticket-qr img');
        // A real ticket exists immediately; resolving eligibility for extra
        // actions must not replace it or move the user off a focused action.
        await qr.evaluate(img=>img.decode());
        const codeBox=await sealed.locator('.j-ticket-qr').boundingBox();
        assert.equal(codeBox.width,70);assert.equal(codeBox.height,70);
        assert.match(await qr.getAttribute('src'),/^\/api\/hope\/tickets\/\d+\/png$/);
        const ticket=await qr.elementHandle();
        const save=sealed.getByRole('button',{name:'保存纪念票'});await save.focus();
        release();
        await sealed.getByRole('button',{name:'送给朋友'}).waitFor();
        assert.equal(await ticket.evaluate(e=>e.isConnected),true);
        assert.equal(await save.evaluate(e=>document.activeElement===e),true);
        await sealed.getByRole('button',{name:'保存纪念票'}).click();
        assert.match(await page.locator('#share-card-url').innerText(),/\/h5$/);
        assert.equal(await page.locator('#draft-text').inputValue(),'');
      }
    }
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    console.log('Verified J journey '+process.env.HOPE_J_PHASE+' at '+width+'px in Chromium '+browser.version());
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});