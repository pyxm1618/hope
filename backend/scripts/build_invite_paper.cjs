// Rebuild only the public stationery from the original canvas artwork.
// No invitation, personal text or QR is loaded or stored in this template.
'use strict';
const {chromium}=require('playwright');
const path=require('node:path'),fs=require('node:fs');
const root=path.resolve(__dirname,'../app/hope/static/j');
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.HOPE_CHROMIUM_EXECUTABLE});
  try{
    const page=await browser.newPage();
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.origin!=='https://paper.invalid')return route.abort();
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:
        '<meta charset="utf-8"><link rel="stylesheet" href="hope-type.css"><link rel="stylesheet" href="type-pages.css">'+
        '<script>window.HopePublicAsset=u=>u</script>'+
        '<script defer src="typography.js"></script><script defer src="folio-b.js"></script>'});
      const file=path.resolve(root,url.pathname.slice(1));
      return file.startsWith(root+path.sep)&&fs.existsSync(file)?route.fulfill({path:file}):route.abort();
    });
    await page.goto('https://paper.invalid/');
    const paper=await page.evaluate(async()=>{
      const folio=window.HopeGiftFolio;
      await folio.readyArt('21');
      const canvas=document.createElement('canvas'),blank=document.createElement('canvas');
      const ctx=canvas.getContext('2d'),paint=ctx.fillText.bind(ctx);
      const printed=new Set(['一起许个愿吧。','这份我已经付好了。','长按识别','免费收下']);
      ctx.fillText=(text,...args)=>{
        if(!printed.delete(text))return;
        if(!ctx.font.includes('XiSong'))throw Error('Expected the shipped invitation font');
        paint(text,...args);
      };
      if(!folio.invitePrint(canvas,{recipient:' ',sender:' ',inviteId:1,
           deadline:'2000-01-01T00:00:00Z',unlockDate:'2001-01-01'},blank))throw Error('Missing invitation art');
      if(printed.size)throw Error('Invitation artwork changed');
      return canvas.toDataURL('image/webp',.95);
    });
    if(!paper.startsWith('data:image/webp;base64,'))throw Error('WebP export unavailable');
    fs.writeFileSync(path.join(root,'../../invite-paper.webp'),Buffer.from(paper.split(',')[1],'base64'));
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
