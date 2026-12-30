'use strict';
// API text limits count Unicode code points, not UTF-16 code units. By default
// use the trimmed value sent by the form; raw name/filter contracts opt out. Let
// editing/paste/IME finish without chopping an existing suffix; validation
// prevents an oversized or blank required value from being submitted.
window.HopeText=(()=>{
  const trim=value=>String(value??'').replace(/^[\s\u0085\u001c-\u001f]+|[\s\u0085\u001c-\u001f]+$/gu,'');
  const size=value=>Array.from(trim(value)).length;
  const bound=new WeakMap();
  function validate(el){
    if(!bound.has(el))return true;
    const {max,trimmed}=bound.get(el),count=trimmed?size(el.value):Array.from(el.value).length;
    el.setCustomValidity(!count&&el.required?'请填写有效内容。':max!==null&&count>max?'请缩短到 '+max+' 字以内。':'');
    return el.validity.valid;
  }
  function bind(el,max,{trimmed=true}={}){
    if(!el||(max!==null&&(!Number.isInteger(max)||max<1)))return el;
    if(!bound.has(el)){
      el.addEventListener('input',()=>validate(el));
      el.addEventListener('compositionend',()=>validate(el));
      // A reset must not leave a stale custom error blocking the next form.
      el.form?.addEventListener('reset',()=>Promise.resolve().then(()=>validate(el)));
      // The optional memo may be folded after an invalid edit. Reopen its
      // existing disclosure so native validation can focus the actual field.
      el.addEventListener('invalid',()=>{
        for(let detail=el.closest('details');detail;detail=detail.parentElement?.closest('details'))detail.open=true;
      });
    }
    bound.set(el,{max,trimmed});el.removeAttribute('maxlength');
    if(max===null)delete el.dataset.codepointMax;
    else el.dataset.codepointMax=String(max);
    validate(el);return el;
  }
  return Object.freeze({trim,size,validate,bind,check:el=>{validate(el);return el.reportValidity();}});
})();
