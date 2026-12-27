// Legacy development-only distributor mini-program. HOPE release is H5.
const DEV_API_BASE_URL = 'http://127.0.0.1:8000';

function resolveApiBaseUrl() {
  try {
    if (wx.getAccountInfoSync()?.miniProgram?.envVersion === 'develop') return DEV_API_BASE_URL;
  } catch (_err) {}
  // Trial/release must never send credentials to a placeholder or mock backend.
  return '';
}

App({
  globalData: {
    apiBaseUrl: resolveApiBaseUrl(),
    devApiBaseUrl: DEV_API_BASE_URL,
    token: '',
    openid: '',
    isDistributor: false,
    hasDistributorProfile: false,
    mockMode: false,
    currentPromoCode: '',
    pendingScanCode: '',
    pendingScanEvent: null,
  },

  onLaunch() {
    if (!this.globalData.apiBaseUrl) {
      wx.showModal({title:'暂不可用',content:'请使用时光存折的正式微信网页。',showCancel:false});
      return;
    }
    const savedToken = wx.getStorageSync('auth_token') || '';
    const savedOpenid = wx.getStorageSync('auth_openid') || '';
    if (savedToken) {
      this.globalData.token = savedToken;
      this.globalData.openid = savedOpenid;
    }
  },

  // 热启动兜底：统一捕获当次进入携带的扫码参数（包含新码、同码或无码直开）
  onShow(options) {
    if (!this.globalData.apiBaseUrl || !options || !options.query) return;
    const { parsePromoCodeFromOptions } = require('./utils/api');
    const code = parsePromoCodeFromOptions(options.query);
    this.globalData.pendingScanCode = code;
    this.globalData.pendingScanEvent = { code };
  },
});
