'use strict';
(() => {
  const get = id => document.getElementById(id);
  const api = (...args) => window.HopeAdmin.api(...args);
  const status = msg => { get('codes-status').textContent = msg; };
  const clear = () => { get('codes-private').value = ''; get('codes-secret').hidden = true; };
  let offset=0, epoch=0, requestId=null, count=0;
  function button(title, callback) {
    const b = document.createElement('button');
    b.type='button'; b.textContent=title;
    b.onclick=async()=>{ b.disabled=true; try {await callback();} catch(e){status(e.message);} finally {b.disabled=false;} };
    return b;
  }
  async function load() {
    const e=++epoch;
    const {items}=await api('/api/hope/admin/codes?limit=30&offset='+offset);
    if(e!==epoch || !window.HopeAdmin.isSignedIn()) return;
    count=items.length;
    get('codes-list').replaceChildren(...items.map(r=>{
      const row=document.createElement('div'); row.className='subcard';
      const p=document.createElement('p');
      const display = value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'});
      p.textContent=[r.label,r.code,r.delivery_name,r.delivered_at?'实际交付 '+display(r.delivered_at):'未交付',
        r.bound_at?'历史绑定 '+display(r.bound_at):'未绑定',r.status,
        r.available?'可推广':(r.paused_at?'已暂停':'不可推广')].filter(Boolean).join(' · ');
      row.append(p);
      const path='/api/hope/admin/codes/'+encodeURIComponent(r.code);
      const change=async (action,data={})=>{
        clear(); const owner=epoch;
        const out=await api(path+'/'+action,'POST',{...data,version:r.version});
        if(owner!==epoch || !window.HopeAdmin.isSignedIn()) return;
        if(out.private_activation_url){get('codes-private').value=out.private_activation_url;get('codes-secret').hidden=false;}
        status(out.state ? '核对结果：'+out.state : '已记录操作');
        await load();
      };
      if(r.batch_id){
        const print=document.createElement('a');
        print.href='/api/hope/admin/codes/batch/'+r.batch_id+'/print';
        print.textContent='下载本批公开码'; row.append(print);
        const single=document.createElement('a');
        single.href='/api/hope/admin/codes/'+encodeURIComponent(r.code)+'/print.png';
        single.textContent='单张查看／打印'; single.target='_blank'; single.rel='noopener'; row.append(single);
      }
      if(r.status==='UNBOUND'&&!r.paused_at){
        row.append(button('登记／更正交付',async()=>{
          const name=prompt('实际接收人称呼：',r.delivery_name||'');
          if(!name)return;
          const note=prompt('摊位备注：',r.delivery_note||''); if(note===null)return;
          const delivered_at=prompt('实际交付时间（含时区，例如 2026-12-20T10:20:00+08:00）：',
            r.delivered_at || new Date().toISOString());
          if(delivered_at)await change('deliver',{name,note,delivered_at,reason:r.delivered_at?'运营更正':'实际交付'});
        }));
        if(r.delivered_at)row.append(button('签发／重发私密邀请',()=>change('invite')),
          button('输入核对码',async()=>{
            const short_code=prompt('摊主本人提供的核对码：'); if(!short_code)return;
            const evidence=prompt('线下身份及收款核验凭证编号（不要填写证件或手机号）：'); if(!evidence)return;
            if(confirm('确认这位摊主已授权登记微信接收方？'))await change('confirm',{short_code:short_code.trim().toUpperCase(),evidence});
          }));
      }
      if(r.status!=='DISABLED'){
        if(r.paused_at)row.append(button('恢复',async()=>{
          const reason=prompt('运营复核凭证编号：'); if(reason)await change('resume',{reason});
        }));
        if(!r.paused_at)row.append(button('暂停',async()=>{
          const reason=prompt('暂停原因：'); if(reason)await change('pause',{reason});
        }));
        row.append(button('永久作废',async()=>{
          const reason=prompt('作废原因：'); if(reason&&confirm('该编号永不复用，确认作废？'))await change('revoke',{reason});
        }));
      }
      return row;
    }));
  }
  const refresh=()=>load().catch(e=>status(e.message));
  get('codes-hide-secret').onclick=clear;
  get('codes-refresh').onclick=refresh;
  get('codes-prev').onclick=()=>{offset=Math.max(0,offset-30);refresh();};
  get('codes-next').onclick=()=>{if(count===30){offset+=30;refresh();}};
  get('codes-create').onsubmit=async e=>{
    e.preventDefault();const data=Object.fromEntries(new FormData(e.currentTarget));
    const submit=e.submitter;if(submit)submit.disabled=true;
    try {
      if(!requestId)requestId=crypto.randomUUID();
      await api('/api/hope/admin/codes','POST',{...data,count:Number(data.count),request_id:requestId});
      requestId=null;offset=0;await load();
    } catch(ex){status(ex.message);}
    finally {if(submit)submit.disabled=false;}
  };
  document.addEventListener('hope:admin-session', e=>{
    if(e.detail.signedIn)refresh();
    else {epoch++;offset=0;count=0;requestId=null;clear();get('codes-create').reset();get('codes-list').replaceChildren();status('');}
  });
  if(window.HopeAdmin?.isSignedIn())refresh();
})();
