'use strict';

(function (root) {
  // Handles only lightweight status data, never the frozen report DOM.
  function create({read, result, error, setTimer=setTimeout, cancelTimer=clearTimeout}) {
    let generation=0, active=false, visible=false, timer=null, request=null, wait=10000;
    function cancel() {
      ++generation;
      cancelTimer(timer);
      timer=null;
      request?.abort();
      request=null;
    }
    async function refresh() {
      if (!active || !visible) return;
      const ticket=generation, controller=new AbortController();
      request=controller;
      try {
        const data=await read(controller.signal);
        if (ticket!==generation) return;
        result(data);
        wait=10000;
      } catch (err) {
        if (ticket!==generation) return;
        error(err);
        wait=Math.min(wait*2,120000);
      } finally {
        if (ticket===generation) {
          request=null;
          if (active && visible) timer=setTimer(refresh,wait);
        }
      }
    }
    return {
      start(isVisible) {
        cancel(); active=true; visible=isVisible; wait=10000;
        if (visible) refresh();
      },
      setVisible(isVisible) {
        if (!active || isVisible===visible) return;
        visible=isVisible;
        cancel();
        if (visible) refresh();
      },
      stop() { cancel();active=false; visible=false; },
    };
  }
  if (typeof module !== 'undefined' && module.exports) module.exports={create};
  else root.HopeVendorLive={create};
})(globalThis);
