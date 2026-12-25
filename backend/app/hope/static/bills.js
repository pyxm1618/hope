"use strict";

const get = id => document.getElementById(id);
const path = "/api/hope/admin/bills";
let csrf = "";
let preview = null;
let after = 0, billEpoch = 0;
let alertAfter = 0, alertEpoch = 0, sessionEpoch = 0, parked=false,lastBill=null,lastAlert=null;
let billScopeEpoch=0,fileEpoch=0,alertScopeEpoch=0,messageEpoch=0;
const billScope=()=>get("day").value+'|'+get("kind").value;
const stale=()=>Object.assign(Error("页面状态已更换，请重试。"),{name:"StalePage"});
const types = {PAYMENT:"支付", REFUND:"退款", SPLIT:"分账", REVOKED:"撤销", SPLIT_RETURN:"分账回退"};
const reasons = {EXTERNAL_ONLY:"微信独有", LOCAL_ONLY:"本地独有", IDENTIFIER_MISMATCH:"单号不符",
                 AMOUNT_MISMATCH:"金额不符", RECEIVER_MISMATCH:"接收方不符",
                 CROSS_DAY_PENDING:"跨日待匹配", INSUFFICIENT_EVIDENCE:"证据不足"};
const dispositions = {OPEN:"待受理", IN_REVIEW:"正在核实", WAITING_EXTERNAL:"等待外部结果", RESOLVED:"已处置"};

function setPreview(value) {
  preview = value;
  get("confirmed").checked = false;
  get("confirmed").disabled = !preview;
  get("send").disabled = true;
  get("preview-data").textContent = value ?
    `${value.bill_day} · 有效明细 ${value.rows} 笔 · 其他应用跳过 ${value.ignored_app_rows} 笔\n金额（分）：${JSON.stringify(value.totals_fen)}\n文件摘要：${value.file_digest}` : "";
}

function period() {
  if (!get("day").value) throw Error("请选择账日");
  return new URLSearchParams({day: get("day").value, kind: get("kind").value});
}

async function api(url, options = {}) {
  const epoch=sessionEpoch;
  if(parked||document.hidden||(options.method==='POST'&&!csrf))throw stale();
  const response = await fetch(url, {credentials:"same-origin", cache:"no-store", ...options,
    headers:{...(options.method === "POST" ? {"X-CSRF-Token":csrf} : {}), ...options.headers}});
  if(parked||document.hidden||epoch!==sessionEpoch)throw stale();
  if([401,403].includes(response.status)){
    clearSession("会话已结束，请返回运营后台登录。");
    throw stale();
  }
  const data = await response.json();
  if(parked||document.hidden||epoch!==sessionEpoch)throw stale();
  if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "操作未完成，复核账单格式或重新登录后再试。");
  return data;
}

const bjStamp=value=>{
  if(!value)return '—';
  const dt=new Date(value);
  return Number.isNaN(dt.valueOf())?'—':new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(dt)+'（北京时间）';
};

async function render(cursor = 0) {
  const generation=++billEpoch;
  const query = period();
  query.set("after", cursor);
  const key=query.toString(),old=lastBill?.key===key?lastBill:null,list=get("differences");
  list.inert=true;get("next").hidden=true;
  if(!old){lastBill=null;list.replaceChildren();get("bill-state").textContent="所选账期查询中…";}
  let data;
  try{data=await api(path+"?"+query);}
  catch(err){
    if(generation===billEpoch&&csrf){
      get("bill-state").textContent=old?old.label+" · 查询失败；保留上次成功读取 "+old.time+"，旧操作暂不启用。":"本次账期查询失败，暂无结果。";
    }
    throw err;
  }
  if (generation!==billEpoch || query.get("day") !== get("day").value || query.get("kind") !== get("kind").value) return;
  // The documented WAITING_BILL reply omits day/kind; it is bound to
  // the exact current request. An imported bill always carries both.
  if((data.day!=null&&data.day!==query.get("day"))||(data.kind!=null&&data.kind!==query.get("kind"))||
    (data.status!=="WAITING_BILL"&&(data.day!==query.get("day")||data.kind!==query.get("kind")))){
    get("bill-state").textContent="无法核实所选账日和类型，请重新查询。";return;
  }
  list.inert=false;
  get("bill-state").textContent = data.label + (data.bill ? ` · 检查于 ${bjStamp(data.bill.checked_at)} · ${data.bill.row_count} 笔 · ${({MOCK_FIXTURE:"模拟样本，不是实际账单", WECHAT_OFFICIAL:"微信官方取账"})[data.bill.import_source] ?? "运营复核导入"}` : "");
  if (data.official_fetch) {
    const phases = {RUNNING:"取账中", WAITING_BILL:"账单未出或不存在", TEMP_UNAVAILABLE:"稍后重试",
                    FETCH_ERROR:"请求失败，检查配置", INTEGRITY_FAILED:"签名或文件摘要不一致",
                    FORMAT_REVIEW:"文件格式待核", SOURCE_CONFLICT:"已有不同证据"};
    get("bill-state").textContent += " · 官方取账：" + (phases[data.official_fetch.status] || "等待核实");
  }
  lastBill={key,label:get("bill-state").textContent,time:bjStamp(new Date())};
  list.replaceChildren();
  for (const row of data.differences) {
    const li = document.createElement("li");
    const title = document.createElement("p");
    const ev = row.evidence;
    title.textContent = `#${row.id} ${types[row.event_kind]||'其他账单事项'} / ${reasons[row.reason]||'差异原因待核对'} · ${row.present ? dispositions[row.status]+(row.status==="RESOLVED"?"（差异仍存在）":"") : "已无此差异"}` +
      (ev.order_ref ? ` · 原单 ${ev.order_ref}` : "") + ` · 事件 ${row.event_key} · 检查 ${row.occurrences} 次` +
      (ev.bill_amount_fen !== undefined ? ` · 账单 ${ev.bill_amount_fen} 分` : "") +
      (ev.local_verified_fen != null ? ` · 本地已核 ${ev.local_verified_fen} 分` : "");
    const detail=document.createElement("p");
    detail.textContent=`首见 ${bjStamp(row.first_seen_at)} · 最近复核 ${bjStamp(row.last_checked_at)} · 负责人 ${row.assignee||'未分配'}`+
      (row.next_step?` · 依据或下一步：${row.next_step}`:'');
    li.append(title,detail);
    if (row.present) {
      const select = document.createElement("select");
      select.setAttribute("aria-label", "处理状态");
      for (const [value, label] of Object.entries(dispositions)) {
        select.add(new Option(label, value, false, row.status === value));
      }
      const note = document.createElement("input");
      note.required = true;
      note.placeholder = "处理依据或下一步（不要填写私密信息）";
      note.setAttribute("aria-label", "处理依据或下一步");
      note.value = row.next_step;
      window.HopeText.bind(note,300);
      const save = document.createElement("button");
      save.textContent = "保存处置";
      save.addEventListener("click", guarded(save, async live => {
        if(!window.HopeText.check(note))return;
        await api(path + `/differences/${row.id}/disposition`, {method:"POST",
          headers:{"Content-Type":"application/json"}, body:JSON.stringify({status:select.value, next_step:window.HopeText.trim(note.value)})});
        if(live())await render(cursor);
      }));
      li.append(select, note, save);
    }
    list.append(li);
  }
  after = data.next_after ?? 0;
  get("next").hidden = !after;
}

async function localAlerts(cursor = 0) {
  const current = ++alertEpoch,cleared=get("show-cleared").checked,key=String(cleared),list=get("local-alert-list");
  const old=lastAlert?.key===key?lastAlert:null;
  list.inert=true;get("local-next").hidden=true;
  if(!old){lastAlert=null;list.replaceChildren();get("watch-time").textContent="所选预警范围查询中…";}
  let data;
  try{data=await api(path + "/alerts?after=" + cursor + "&include_cleared=" + cleared);}
  catch(err){
    if(current===alertEpoch&&csrf)get("watch-time").textContent=old?old.label+" · 查询失败；保留上次成功读取 "+old.time+"，旧操作暂不启用。":"本次预警范围查询失败，暂无结果。";
    throw err;
  }
  if(current!==alertEpoch||get("show-cleared").checked!==cleared)return;
  list.inert=false;
  if (cursor === 0) list.replaceChildren();
  get("watch-time").textContent = data.last_scan_at ? "扫描更新时间 " + bjStamp(data.last_scan_at) : "没有本地扫描记录";
  lastAlert={key,label:get("watch-time").textContent,time:bjStamp(new Date())};
  const labels = {ORDER_CLOSE_REVIEW:"原单关单待核",PAYMENT_REVIEW:"支付待核", PAID_WITHOUT_ENTITLEMENT:"已扣未交付", SPLIT_STALE:"分账超时",
    SPLIT_REVIEW:"分账异常", REFUND_REVIEW:"退款待核",REMINDER_REVIEW:"提醒异常",
    DUPLICATE_PAYMENT_REVIEW:"重复扣款申诉待核"};
  const stateNames={OPEN_COMPLAINT:'有申诉待核实',UNFROZEN:'已解冻',UNFREEZING:'解冻待确认',UNPAID:'待付款',PAID:'已付款',REFUNDED:'已退款',ANOMALY_REVIEW:'付款待核',
    MANUAL_REVIEW:'待人工核实',PROCESSING:'处理中',PAUSED:'已暂停',PENDING:'待处理',CLOSED:'已关闭',
    FAILED:'待复核',FAILED_FINAL:'已停止重试',UNKNOWN_PENDING_QUERY:'渠道结果待确认',ABNORMAL:'渠道异常',
    SHORT_REFUND_REVIEW:'退款金额待核实',SUBMITTED:'已提交',UNDER_REVIEW:'核实中',REOPENED:'重新跟进',
    UNFREEZE_QUERY_ONLY:'待查原解冻单',UNFREEZE_CLOSED_NEEDS_REVIEW:'原解冻已关闭待核'};
  for (const item of data.alerts) {
    const row = document.createElement("li");
    row.textContent = (labels[item.signal] || "待核") + " · 原单 " + item.order_ref +
      " · " + (item.present ? "仍待核查" : "本地信号已消失") + " · 本地 " + String(item.local_state||"").split(",").map(v=>stateNames[v]||"待核对").join("、") +
      " · 首见 " + bjStamp(item.first_seen_at) + " · 最近观察 " + bjStamp(item.last_seen_at) + " · 检出 " + item.occurrences + " 次" +
      (item.assigned_to ? " · 负责人 " + item.assigned_to : "") + (item.next_step ? " · 下一步 " + item.next_step : "");
    if(item.present){
      const review=document.createElement("button");
      review.type="button"; review.textContent="登记核查";
      review.onclick=guarded(review, async live=>{
        const result=await window.HopeOpsDialog.form("登记核查",[
          {label:"负责人",value:item.assigned_to||"",max:64},
          {label:"下一步（勿填写姓名、手机号、密钥或原始回执）",value:item.next_step||"",long:true,max:300}
        ],"确认登记");
        if(!result||!live())return;const [assigned,next]=result;
        await api(path+"/alerts/"+item.id+"/review",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({assigned_to:assigned,next_step:next})});
        if(live())await localAlerts();
      },'alert');
      row.append(review);
    }
    list.append(row);
  }
  if (!cursor && !data.alerts.length) list.textContent = data.last_scan_at ? "最近扫描未发现本地预警。" : "待本地扫描。";
  alertAfter = data.next_after ?? 0;
  get("local-next").hidden = !alertAfter;
}

function guarded(button, action, family='bill') {
  return async () => {
    if(!csrf||parked||document.hidden||!button.isConnected||button.closest('[inert]')||button.disabled)return;
    const epoch=sessionEpoch,scope=billScope(),billScopeAt=billScopeEpoch,fileAt=fileEpoch,alertAt=alertScopeEpoch,actionAt=++messageEpoch;
    const sessionLive=()=>epoch===sessionEpoch&&!!csrf&&!parked&&!document.hidden&&button.isConnected;
    const live=()=>sessionLive()&&!button.closest('[inert]')&&
      (family==='alert'?alertAt===alertScopeEpoch:
        billScopeAt===billScopeEpoch&&scope===billScope()&&(family!=='file'||fileAt===fileEpoch));
    const feedback=()=>live()&&actionAt===messageEpoch;
    button.disabled = true;
    try {
      get("message").textContent = "";
      await action(live,feedback);
    } catch (err) {
      if(feedback()&&err.name!=='StalePage')get("message").textContent = err.message;
    } finally {
      // A displaced action must not leave a live static button disabled;
      // the currently selected preview/confirmation alone controls send.
      if(sessionLive())button.disabled = button.id === "send" && (!preview || !get("confirmed").checked);
    }
  };
}

function reset() {
  billScopeEpoch++;billEpoch++;messageEpoch++;after=0;lastBill=null;
  get("message").textContent="";
  setPreview(null);
  get("differences").replaceChildren();get("differences").inert=false;
  get("bill-state").textContent = get("day").value?"所选账期尚未查询，请查看账单状态。":"";
  get("next").hidden = true;
}
function clearSession(label) {
  csrf="";sessionEpoch++;alertEpoch++;alertScopeEpoch++;fileEpoch++;after=0;alertAfter=0;lastAlert=null;
  get("desk").hidden=true;get("bill-mock").hidden=true;
  window.HopeOpsDialog.close();
  // In-flight static actions belonged to the invalidated session. Reset
  // them here, not from old asynchronous finally blocks after re-entry.
  for(const id of ["load","next","local-next","preview","check"])get(id).disabled=false;
  get("access-retry").hidden=true;
  reset();
  get("file").value="";
  get("day").value="";
  get("show-cleared").checked=false;
  get("local-alert-list").replaceChildren();get("local-alert-list").inert=false;
  get("watch-time").textContent="";
  get("local-next").hidden=true;
  get("message").textContent="";
  get("access").textContent=label;
}
window.addEventListener("pagehide",()=>{parked=true;clearSession("正在确认运营登录…");});
window.addEventListener("pageshow",e=>{if(e.persisted)location.reload();});
for (const id of ["day", "kind"]) get(id).addEventListener("change", reset);
get("file").addEventListener("change", () => {fileEpoch++;messageEpoch++;get("message").textContent="";setPreview(null);});
get("confirmed").addEventListener("change", () => { get("send").disabled = !preview || !get("confirmed").checked; });

async function sendFile(which,live,feedback) {
  const file = get("file").files[0];
  const query = period().toString();
  if (!file || file.size < 1 || file.size > 2 * 1024 * 1024) throw Error("请选择至多 2 MiB 的 CSV 文件");
  if (which === "import" && (!preview || !get("confirmed").checked || preview.query !== query || preview.file !== file)) {
    throw Error("请先预览并确认核对");
  }
  const headers = {"Content-Type":"text/csv"};
  const expectedDigest=which==="import"?preview.file_digest:null;
  if (which === "import") headers["X-Reviewed-File-Digest"] = expectedDigest;
  const data = await api(path + "/" + which + "?" + query, {method:"POST", headers, body:file});
  if (!live() || period().toString() !== query || get("file").files[0] !== file) return;
  const selected=new URLSearchParams(query);
  if(data.bill_day!==selected.get("day")||data.bill_kind!==selected.get("kind")||
    typeof data.file_digest!=="string"||!data.file_digest||
    (which==="preview"?data.status!=="PREVIEW":
      !["ALREADY_IMPORTED","IMPORTED"].includes(data.status)||data.file_digest!==expectedDigest)){
    setPreview(null);throw Error("无法核实这份文件的账单回执，请查看所选账单状态。");
  }
  if (which === "preview") {
    setPreview({...data, query, file});
  } else {
    setPreview(null);
    if(feedback())get("message").textContent = data.status === "ALREADY_IMPORTED" ? "相同账单已经导入。" : "账单已导入并核对。";
    await render();
  }
}

const actions = {load: () => Promise.all([render(), localAlerts()]), next: () => render(after),
                 "local-next": () => localAlerts(alertAfter), preview: (live,feedback) => sendFile("preview",live,feedback),
                 send: (live,feedback) => sendFile("import",live,feedback), check: async live => {
                   await api(path + "/recheck?" + period(), {method:"POST"});if(live())await render();
                 }};
for (const [id, action] of Object.entries(actions)) get(id).addEventListener("click",
  guarded(get(id),action,id==='local-next'?'alert':['preview','send'].includes(id)?'file':'bill'));

get("show-cleared").addEventListener("change", () => {
  const scope=++alertScopeEpoch,session=sessionEpoch,action=++messageEpoch;
  localAlerts().catch(e=>{if(e.name!=="StalePage"&&scope===alertScopeEpoch&&session===sessionEpoch&&action===messageEpoch)get("message").textContent=e.message;});
});
async function bootstrap(){
  const epoch=sessionEpoch;
  get("access-retry").hidden=true;
  try {
    const session = await api("/api/hope/admin/session");
    if (typeof session.csrf_token !== "string" || !session.csrf_token) throw Error("登录失效");
    get("bill-mock").hidden=session.mock!==true;
    csrf = session.csrf_token;
    get("day").value = new Date(Date.now() + 8 * 3600 * 1000 - 24 * 3600 * 1000).toISOString().slice(0, 10);
    get("access").textContent = "运营会话已登录";
    get("desk").hidden = false;
    await Promise.all([render(), localAlerts()]);
  } catch (err) {
    if(epoch===sessionEpoch && err.name!=="StalePage"){
      get("access").textContent = "暂不能核账。请返回运营后台登录，或稍后重试。";
      get("access-retry").hidden=false;
    }
  }
}
get("access-retry").onclick=bootstrap;
document.addEventListener("visibilitychange",()=>{
  if(parked)return;
  if(document.hidden)clearSession("正在确认运营登录…");
  else bootstrap();
});
bootstrap();
