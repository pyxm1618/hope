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
};
