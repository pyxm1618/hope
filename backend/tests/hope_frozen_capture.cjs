'use strict';
// A capture must contain the assets, not the first unpainted DOM. Decode visible
// sprite/background resources as well as normal images; do not change their layout.
module.exports=async(p)=>{
 await p.evaluate(async()=>{
  await document.fonts.ready;
  const srcs=new Set();
  for(const n of document.querySelectorAll('body *')){
   if(n.getBoundingClientRect().width===0||!n.checkVisibility())continue;
   if(n.matches('img')&&n.currentSrc)srcs.add(n.currentSrc);
   for(const px of [null,'::before','::after']){
    const bg=getComputedStyle(n,px).backgroundImage;
    for(const m of bg.matchAll(/url\(["']?([^"')]+)["']?\)/g))srcs.add(m[1]);
   }
  }
  await Promise.all([...srcs].map(async src=>{const im=new Image();im.src=src;await im.decode();}));
  await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
 });
 await p.waitForTimeout(120);
 if(process.env.HOPE_VIEW_BOXES){
 const rows=await p.evaluate(()=>{const actual=[...document.querySelectorAll('[data-design]')].filter(n=>n.checkVisibility()&&n.getBoundingClientRect().width).at(-1);
 return actual&&[actual.dataset.design,...[actual,...actual.querySelectorAll('h2,h3,p,form,label,.paper,footer,.ff-art,.ff-bar,button,textarea,.row')].filter(x=>x.checkVisibility()&&x.getBoundingClientRect().width).map(x=>{const r=x.getBoundingClientRect(),c=getComputedStyle(x);return [x.tagName,x.className,x.id||'',Math.round(r.y),Math.round(r.height),c.color,c.backgroundColor]})];});
 if(rows)require('fs').appendFileSync(process.env.HOPE_VIEW_BOXES,JSON.stringify(rows)+'\n');}
};
