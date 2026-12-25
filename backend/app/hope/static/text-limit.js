'use strict';
// The API limits trimmed Unicode code points, not UTF-16 code units. Let
// editing/paste/IME finish without chopping an existing suffix; validation
// prevents an oversized or blank required value from being submitted.
window.HopeText=(()=>{
  const trim=value=>String(value??'').replace(/^[\s\u0085\u001c-\u001f]+|[\s\u0085\u001c-\u001f]+$/gu,'');
  const size=value=>Array.from(trim(value)).length;
  const bound=new WeakMap();
  function validate(el){
    if(!bound.has(el))return true;
    const max=bound.get(el),count=size(el.value);
    el.setCustomValidity(!count&&el.required?'请填写有效内容。':count>max?'请缩短到 '+max+' 字以内。':'');
    return el.validity.valid;
  }
  function bind(el,max){
    if(!el||!Number.isInteger(max)||max<1)return el;
    if(!bound.has(el)){
      el.addEventListener('input',()=>validate(el));
      el.addEventListener('compositionend',()=>validate(el));
    }
    bound.set(el,max);el.removeAttribute('maxlength');el.dataset.codepointMax=String(max);
    validate(el);return el;
  }
  return Object.freeze({trim,size,validate,bind,check:el=>{validate(el);return el.reportValidity();}});
})();
