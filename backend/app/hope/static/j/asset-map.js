'use strict';
// The manifest contains only public static filenames and content digests.
// It comes from the same no-store HTML snapshot as the versioned script.
window.HopePublicAsset=(()=>{
  let paths={};
  try{paths=JSON.parse(document.querySelector('meta[name=hope-asset-map]')?.content||'{}');}catch(_){}
  return value=>{
    const u=new URL(value,location.origin),match=u.pathname.match(/^\/h5\/static\/(?:v\/[0-9a-f]{24}\/)?(.+)$/);
    if(u.origin===location.origin && match && Object.prototype.hasOwnProperty.call(paths,match[1]))
      return new URL(paths[match[1]],location.origin).href;
    return u.href;
  };
})();
