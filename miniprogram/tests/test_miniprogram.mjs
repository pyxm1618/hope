import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const MINI_DIR = fileURLToPath(new URL('../', import.meta.url));

const storage = new Map();
let loginCalls = 0;
let requestHandler = null;
let downloadHandler = null;
let privacyFailMode = false;

global.getApp = () => global.__app;
global.__app = {
  globalData: {
    apiBaseUrl: 'https://test.example.com',
    token: 'EXPIRED_TOKEN',
    openid: 'old_openid',
    isDistributor: false,
    hasDistributorProfile: false,
    mockMode: false,
    currentPromoCode: '',
    pendingScanCode: '',
  },
};

global.wx = {
  getStorageSync: (k) => storage.get(k) || '',
  setStorageSync: (k, v) => storage.set(k, v),
  removeStorageSync: (k) => storage.delete(k),
  showToast: () => {},
  setClipboardData: ({ success }) => success && success(),
  getPrivacySetting: ({ success, fail }) => {
    if (privacyFailMode) {
      fail && fail({ errMsg: 'getPrivacySetting:fail' });
    } else {
      success && success({ needAuthorization: true, privacyContractName: '《测试隐私协议》' });
    }
  },
  login: ({ success }) => {
    loginCalls += 1;
    setTimeout(() => success({ code: `wx_code_${loginCalls}` }), 10);
  },
  request: (opts) => requestHandler(opts),
  downloadFile: (opts) => downloadHandler(opts),
};

const api = require(path.join(MINI_DIR, 'utils/api.js'));

// 1. F05/F31 扫码解析：支持带高熵后缀的码 A0001_K7M9X2P4Q8，拒绝中文与无关 URL
assert.equal(api.parsePromoCodeFromOptions({ q: encodeURIComponent('https://a.cn/q/A0001_K7M9X2P4Q8') }), 'A0001_K7M9X2P4Q8');
assert.equal(api.extractPromoCodeFromScan('摊0001'), '');
assert.equal(api.extractPromoCodeFromScan('https://www.baidu.com'), '');

// 2. F18: getPrivacySetting.fail 必须 fail-closed（needAuthorization=true），绝不放行！
privacyFailMode = true;
const pFail = await api.checkPrivacyNeed();
assert.equal(pFail.needAuthorization, true);
privacyFailMode = false;

// 3. F29: 8 路并发 401 必须合并为仅 1 次 wx.login（防登录风暴）
let apiCalls = 0;
requestHandler = ({ url, header, success }) => {
  if (url.endsWith('/api/auth/login')) {
    setTimeout(() => {
      success({
        statusCode: 200,
        data: { token: 'FRESH_TOKEN', openid: 'fresh_openid', is_distributor: false, has_distributor_profile: false, mock_mode: false },
      });
    }, 15);
    return;
  }
  apiCalls += 1;
  if (header.Authorization === 'Bearer EXPIRED_TOKEN') {
    success({ statusCode: 401, data: { detail: 'expired' } });
  } else {
    success({ statusCode: 200, data: { ok: true } });
  }
};

const results8 = await Promise.all(Array.from({ length: 8 }, () => api.request('/api/products')));
assert.equal(results8.length, 8);
assert.equal(loginCalls, 1, '8路并发401必须合并为仅1次wx.login！');

// 4. F17 & F27 & F18: landing 默认不勾选不可退款；bind 页具备独立隐私拦截
let capturedPageDef = null;
global.Page = (def) => {
  capturedPageDef = def;
};
delete require.cache[require.resolve(path.join(MINI_DIR, 'pages/landing/index.js'))];
require(path.join(MINI_DIR, 'pages/landing/index.js'));
assert.equal(capturedPageDef.data.agreedNoRefund, false, 'F17: 不可退款复选框初始必须为未勾选！');

delete require.cache[require.resolve(path.join(MINI_DIR, 'pages/bind/index.js'))];
require(path.join(MINI_DIR, 'pages/bind/index.js'));
const bindInst = {
  ...capturedPageDef,
  data: JSON.parse(JSON.stringify(capturedPageDef.data)),
  setData(patch) { Object.assign(this.data, patch); },
};
bindInst.data.code = 'A0001_XYZ1234567';
bindInst.data.agreedTerms = true;
bindInst.data.privacyNeedAuth = true;
let bindSubmitted = false;
requestHandler = ({ url, success }) => {
  if (url.includes('/bind')) bindSubmitted = true;
  success({ statusCode: 200, data: {} });
};
await bindInst.handleBind();
assert.equal(bindSubmitted, false, 'F18: 绑定页未同意隐私指引时绝不可提交个人信息！');
assert.equal(bindInst.data.showPrivacyModal, true);

// 5. F28: dashboard 快速切换今日/昨日，旧慢请求返回不得覆盖最新请求！
delete require.cache[require.resolve(path.join(MINI_DIR, 'pages/dashboard/index.js'))];
require(path.join(MINI_DIR, 'pages/dashboard/index.js'));
const dashInst = {
  ...capturedPageDef,
  data: JSON.parse(JSON.stringify(capturedPageDef.data)),
  setData(patch) { Object.assign(this.data, patch); },
};
let resolveToday = null;
requestHandler = ({ url, success }) => {
  if (url.includes('range_filter=TODAY')) {
    resolveToday = () => success({
      statusCode: 200,
      data: { orders: [{ out_trade_no: 'OLD_TODAY', amount_fen: 100, commission_fen: 30, split_status: 'SUCCESS' }], summary: {}, orders_total: 1, has_more: false },
    });
  } else if (url.includes('range_filter=YESTERDAY')) {
    success({
      statusCode: 200,
      data: { orders: [{ out_trade_no: 'FRESH_YEST', amount_fen: 200, commission_fen: 60, split_status: 'SUCCESS' }], summary: {}, orders_total: 1, has_more: false },
    });
  } else {
    success({ statusCode: 200, data: {} });
  }
};
const pToday = dashInst.switchRange({ currentTarget: { dataset: { range: 'TODAY' } } });
const pYest = dashInst.switchRange({ currentTarget: { dataset: { range: 'YESTERDAY' } } });
await pYest;
resolveToday();
await pToday;
assert.equal(dashInst.data.rangeFilter, 'YESTERDAY');
assert.equal(dashInst.data.orders[0].out_trade_no, 'FRESH_YEST', 'F28: 陈旧的 TODAY 响应绝不可覆盖 YESTERDAY！');

// 6. F25 & F24 & F23 静态检查
const projCfg = JSON.parse(fs.readFileSync(path.join(MINI_DIR, 'project.config.json'), 'utf8'));
assert.equal(projCfg.setting.urlCheck, true, 'F25: urlCheck 必须为 true');

const dashWxml = fs.readFileSync(path.join(MINI_DIR, 'pages/dashboard/index.wxml'), 'utf8');
assert.ok(dashWxml.includes('onToggleNotify'), 'F24: 必须存在真实的通知开关');
assert.ok(dashWxml.includes('loadMoreOrders'), 'F35: 工作台明细必须支持加载更多');

const ordersWxml = fs.readFileSync(path.join(MINI_DIR, 'pages/orders/index.wxml'), 'utf8');
assert.ok(ordersWxml.includes('loadMore'), 'F23: 我的订单必须支持加载更多');

console.log('ALL MINIPROGRAM V2.2 REGRESSION CHECKS PASSED!');


// This repository's trial/release legacy mini-program cannot send credentials
// to the placeholder domain. Keep the existing local development test path.
const source=fs.readFileSync(path.join(MINI_DIR,'app.js'),'utf8');
for(const env of ['release','trial','unknown',undefined]){
  let captured, reads=0, notices=0;
  vm.runInNewContext(source,{App:def=>{captured=def;},wx:{
    getAccountInfoSync:()=>({miniProgram:{envVersion:env}}),
    getStorageSync:()=>{reads++;return 'must-not-read';},showModal:()=>{notices++;}
  }});
  assert.equal(captured.globalData.apiBaseUrl,'');
  captured.onLaunch();
  assert.equal(reads,0);
  assert.equal(notices,1);
}
const priorBase=global.__app.globalData.apiBaseUrl;
global.__app.globalData.apiBaseUrl='';
requestHandler=()=>assert.fail('release gate must send no network request');
await assert.rejects(api.request('/api/products'),/仅支持旧版开发环境/);
global.__app.globalData.apiBaseUrl=priorBase;
