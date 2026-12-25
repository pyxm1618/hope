/**
 * 安全解码 URL 编码字符串，防止畸形 % 序列抛出 URIError 导致页面崩溃。
 */
function safeDecode(raw) {
  try {
    return decodeURIComponent(String(raw));
  } catch (_err) {
    return String(raw || '');
  }
}

/**
 * 从原始扫码结果严格提取合法推广码（ASCII 字母/数字/下划线/短横线，支持带高熵随机凭证的码如 A0001_K7M9X2P4Q8）。
 */
function extractPromoCodeFromScan(raw) {
  const text = safeDecode(raw).trim();
  if (!text) return '';

  const pathMatch = text.match(/\/q\/([A-Za-z0-9_-]{3,40})(?:[/?#]|$)/i);
  if (pathMatch) return pathMatch[1].toUpperCase();

  const queryMatch = text.match(/[?&]code=([A-Za-z0-9_-]{3,40})(?:&|$)/i);
  if (queryMatch) return queryMatch[1].toUpperCase();

  if (/^[A-Za-z0-9_-]{3,40}$/.test(text)) {
    return text.toUpperCase();
  }

  return '';
}

function parsePromoCodeFromOptions(options) {
  if (!options) return '';

  if (options.code) {
    return extractPromoCodeFromScan(options.code);
  }

  if (options.scene) {
    const rawScene = safeDecode(options.scene).trim();
    const matchKv = rawScene.match(/(?:^|&)code=([A-Za-z0-9_-]{3,40})(?:&|$)/i);
    if (matchKv) return matchKv[1].toUpperCase();
    return extractPromoCodeFromScan(rawScene);
  }

  if (options.q) {
    return extractPromoCodeFromScan(options.q);
  }

  return '';
}

function clearAuthCache() {
  const globalData = getApp().globalData;
  globalData.token = '';
  globalData.openid = '';
  globalData.isDistributor = false;
  globalData.hasDistributorProfile = false;
  wx.removeStorageSync('auth_token');
  wx.removeStorageSync('auth_openid');
}

function rawRequest(path, options = {}) {
  const globalData = getApp().globalData;
  if (!globalData.apiBaseUrl) return Promise.reject(new Error('仅支持旧版开发环境'));
  const method = options.method || 'GET';
  const headers = Object.assign({ 'Content-Type': 'application/json' }, options.header || {});
  if (globalData.token) {
    headers.Authorization = `Bearer ${globalData.token}`;
  }

  return new Promise((resolve, reject) => {
    wx.request({
      url: `${globalData.apiBaseUrl}${path}`,
      method,
      data: options.data,
      header: headers,
      success(res) {
        resolve(res);
      },
      fail(err) {
        reject(new Error((err && err.errMsg) || '网络异常，请检查后端服务地址'));
      },
    });
  });
}

function rawDownload(path) {
  const globalData = getApp().globalData;
  if (!globalData.apiBaseUrl) return Promise.reject(new Error('仅支持旧版开发环境'));
  const headers = {};
  if (globalData.token) {
    headers.Authorization = `Bearer ${globalData.token}`;
  }
  return new Promise((resolve, reject) => {
    wx.downloadFile({
      url: `${globalData.apiBaseUrl}${path}`,
      header: headers,
      success(res) {
        resolve(res);
      },
      fail(err) {
        reject(new Error((err && err.errMsg) || '下载失败，请检查网络'));
      },
    });
  });
}

function wxLoginCode() {
  return new Promise((resolve, reject) => {
    wx.login({
      success(res) {
        if (res.code) resolve(res.code);
        else reject(new Error('wx.login 未返回 code'));
      },
      fail(err) {
        reject(new Error((err && err.errMsg) || 'wx.login 调用失败'));
      },
    });
  });
}

// F29 修复：并发重登单飞合并锁，8 路并发 401 只触发 1 次 wx.login
let _inflightLoginPromise = null;

function _getOrCreateMockDeviceOpenid() {
  // F34 修复：仅在本地 MOCK 模式生效的稳定设备标识（生产模式后端忽略 mock_openid 字段）
  let saved = wx.getStorageSync('mock_device_openid') || '';
  if (!saved) {
    saved = `mock_dev_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
    wx.setStorageSync('mock_device_openid', saved);
  }
  return saved;
}

async function ensureLogin(force = false) {
  const globalData = getApp().globalData;
  if (!force && globalData.token && globalData.openid) {
    return {
      token: globalData.token,
      openid: globalData.openid,
      is_distributor: globalData.isDistributor,
      has_distributor_profile: globalData.hasDistributorProfile,
      mock_mode: globalData.mockMode,
    };
  }

  if (_inflightLoginPromise) {
    return _inflightLoginPromise;
  }

  _inflightLoginPromise = (async () => {
    if (force) {
      clearAuthCache();
    }

    const code = await wxLoginCode();
    // N12 修复：登录请求始终附带稳定设备 mock_openid（后端生产模式完全忽略此字段，仅用真实 code 换取微信 OpenID；
    // 在 HTTPS MOCK 模式下，从首次登录到后续重登都能稳定保持同一设备身份不漂移）
    const loginBody = {
      code,
      mock_openid: _getOrCreateMockDeviceOpenid(),
    };

    const res = await rawRequest('/api/auth/login', {
      method: 'POST',
      data: loginBody,
    });

    if (res.statusCode < 200 || res.statusCode >= 300) {
      const detail = (res.data && (res.data.detail || res.data.message)) || `登录失败(${res.statusCode})`;
      throw new Error(detail);
    }

    const data = res.data;
    globalData.token = data.token;
    globalData.openid = data.openid;
    globalData.isDistributor = !!data.is_distributor;
    globalData.hasDistributorProfile = !!data.has_distributor_profile;
    globalData.mockMode = !!data.mock_mode;
    wx.setStorageSync('auth_token', data.token);
    wx.setStorageSync('auth_openid', data.openid);
    return data;
  })();

  try {
    return await _inflightLoginPromise;
  } finally {
    _inflightLoginPromise = null;
  }
}

async function request(path, options = {}, _retried = false) {
  const sentToken = getApp().globalData.token || '';
  const res = await rawRequest(path, options);

  if (res.statusCode >= 200 && res.statusCode < 300) {
    return res.data;
  }

  if (res.statusCode === 401 && !_retried && path !== '/api/auth/login') {
    // N11 修复：若在本次旧请求飞行期间，已有其他请求完成了重登刷新了新 Token，
    // 直接复用新 Token 重试，绝不再清掉新会话重复触发 wx.login！
    const currentToken = getApp().globalData.token || '';
    if (!currentToken || currentToken === sentToken) {
      await ensureLogin(true);
    }
    return request(path, options, true);
  }

  const detail = (res.data && (res.data.detail || res.data.message)) || `请求失败(${res.statusCode})`;
  throw new Error(detail);
}

async function downloadWithAuth(path, _retried = false) {
  const sentToken = getApp().globalData.token || '';
  const res = await rawDownload(path);

  if (res.statusCode === 200 && res.tempFilePath) {
    return res.tempFilePath;
  }

  if (res.statusCode === 401 && !_retried) {
    const currentToken = getApp().globalData.token || '';
    if (!currentToken || currentToken === sentToken) {
      await ensureLogin(true);
    }
    return downloadWithAuth(path, true);
  }

  if (res.statusCode === 400) {
    throw new Error('推广码已过有效期，无法生成电子码');
  }
  if (res.statusCode === 404) {
    throw new Error('推广码不存在或已停用');
  }
  throw new Error(`获取电子码失败(${res.statusCode})`);
}

/**
 * F18 修复：隐私查询 fail 时采用 fail-closed（返回 needAuthorization: true），绝不静默放行！
 */
function checkPrivacyNeed() {
  return new Promise((resolve) => {
    if (typeof wx.getPrivacySetting !== 'function') {
      resolve({ needAuthorization: false, privacyContractName: '《小程序隐私保护指引》' });
      return;
    }
    wx.getPrivacySetting({
      success(res) {
        resolve({
          needAuthorization: !!res.needAuthorization,
          privacyContractName: res.privacyContractName || '《小程序隐私保护指引》',
        });
      },
      fail() {
        resolve({
          needAuthorization: true,
          privacyContractName: '《小程序隐私保护指引》',
        });
      },
    });
  });
}

function formatYuan(fen) {
  return ((Number(fen) || 0) / 100).toFixed(2);
}

function formatBeijingTime(isoStr) {
  if (!isoStr) return '';
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(String(isoStr))) {
    return String(isoStr);
  }
  const ms = Date.parse(isoStr);
  if (Number.isNaN(ms)) return String(isoStr);
  const bj = new Date(ms + 8 * 3600 * 1000);
  const pad = (n) => (n < 10 ? `0${n}` : `${n}`);
  return `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())} ${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}:${pad(bj.getUTCSeconds())}`;
}

function formatSplitDelayLabel(seconds) {
  const sec = Number(seconds);
  if (!sec || Number.isNaN(sec) || sec <= 90) {
    return '约 1 分钟';
  }
  if (sec < 3600) {
    return `约 ${Math.ceil(sec / 60)} 分钟`;
  }
  if (sec < 86400) {
    return `约 ${Math.round(sec / 3600)} 小时`;
  }
  return `约 ${Math.round(sec / 86400)} 天`;
}

module.exports = {
  safeDecode,
  extractPromoCodeFromScan,
  parsePromoCodeFromOptions,
  clearAuthCache,
  request,
  downloadWithAuth,
  ensureLogin,
  checkPrivacyNeed,
  formatYuan,
  formatBeijingTime,
  formatSplitDelayLabel,
};
