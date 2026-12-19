// 生产部署前请将 PROD_API_BASE_URL 替换为你已 ICP 备案的 HTTPS 域名（不带末尾斜杠）
const PROD_API_BASE_URL = 'https://your-domain.com';
const DEV_API_BASE_URL = 'http://127.0.0.1:8000';

function resolveApiBaseUrl() {
  try {
    if (typeof wx !== 'undefined' && typeof wx.getAccountInfoSync === 'function') {
      const info = wx.getAccountInfoSync();
      const env = info && info.miniProgram && info.miniProgram.envVersion;
      if (env === 'develop') return DEV_API_BASE_URL;
      if (env === 'release' || env === 'trial') {
        return PROD_API_BASE_URL;
      }
    }
  } catch (_err) {
    // 忽略低版本环境异常
  }
  return PROD_API_BASE_URL;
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
    const savedToken = wx.getStorageSync('auth_token') || '';
    const savedOpenid = wx.getStorageSync('auth_openid') || '';
    if (savedToken) {
      this.globalData.token = savedToken;
      this.globalData.openid = savedOpenid;
    }
  },

  // 热启动兜底：统一捕获当次进入携带的扫码参数（包含新码、同码或无码直开）
  onShow(options) {
    if (!options || !options.query) return;
    const { parsePromoCodeFromOptions } = require('./utils/api');
    const code = parsePromoCodeFromOptions(options.query);
    this.globalData.pendingScanCode = code;
    this.globalData.pendingScanEvent = { code };
  },
});
