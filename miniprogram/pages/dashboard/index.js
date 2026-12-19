const {
  ensureLogin,
  request,
  downloadWithAuth,
  checkPrivacyNeed,
  formatYuan,
  formatBeijingTime,
  formatSplitDelayLabel,
  extractPromoCodeFromScan,
} = require('../../utils/api');

const SPLIT_TEXT = {
  NONE: '不分账',
  PENDING: '微信自动打款中',
  PROCESSING: '微信分账处理中',
  SUCCESS: '已到账微信零钱',
  FAILED: '分账异常（请联系老板）',
  FAILED_CLOSED: '分账失败（请联系老板补发）',
  UNFREEZED: '已解冻',
};

const PAGE_SIZE = 50;

function computeCodeState(myCode) {
  if (!myCode) return 'NONE';
  if (myCode.status === 'DISABLED') return 'DISABLED';
  if (myCode.is_expired) return 'EXPIRED';
  if (myCode.status === 'BOUND') return 'ACTIVE';
  return 'NONE';
}

Page({
  data: {
    commissionRate: 30,
    splitDelayLabel: '约 1 分钟（T+1 结算商户次日到账）',
    rangeFilter: 'ALL',
    subscribeTemplateId: '',
    notifyEnabled: false,
    support: { wechat: '', phone: '' },
    myCode: null,
    codeState: 'NONE',
    summary: {
      settledYuan: '0.00',
      pendingYuan: '0.00',
      todayOrders: 0,
      yesterdayOrders: 0,
      totalOrders: 0,
    },
    orders: [],
    ordersTotal: 0,
    hasMore: false,
    loadingMore: false,
    showQrModal: false,
    qrTempFilePath: '',
    showPrivacyModal: false,
    privacyContractName: '《小程序隐私保护指引》',
  },

  _pendingCopyWechat: false,
  // F28 修复：递增请求序号，防止快速切换 今日/昨日 时旧请求响应覆盖新状态
  _loadSeq: 0,

  async onShow() {
    await this.loadDashboard(true);
  },

  async onPullDownRefresh() {
    await this.loadDashboard(true);
    wx.stopPullDownRefresh();
  },

  async loadMoreOrders() {
    if (!this.data.hasMore || this.data.loadingMore) return;
    await this.loadDashboard(false);
  },

  async loadDashboard(reset = true) {
    const seq = ++this._loadSeq;
    const requestedRange = this.data.rangeFilter;
    const offset = reset ? 0 : this.data.orders.length;

    if (!reset) {
      this.setData({ loadingMore: true });
    }

    try {
      await ensureLogin();
      const res = await request(
        `/api/distributor/dashboard?range_filter=${encodeURIComponent(requestedRange)}&limit=${PAGE_SIZE}&offset=${offset}`
      );
      // F28 修复：丢弃已被更新请求超越的陈旧响应
      if (seq !== this._loadSeq || requestedRange !== this.data.rangeFilter) {
        return;
      }

      const s = res.summary || {};
      const batch = (res.orders || []).map((o) => ({
        ...o,
        amountYuan: formatYuan(o.amount_fen),
        commissionYuan: formatYuan(o.commission_fen),
        splitStatusText: SPLIT_TEXT[o.split_status] || o.split_status,
        paidAtCn: o.paid_at_cn || formatBeijingTime(o.paid_at || o.created_at),
      }));
      const merged = reset ? batch : this.data.orders.concat(batch);
      const rate = res.commission_rate_percent !== undefined ? res.commission_rate_percent : 30;
      const myCode = res.my_code || null;

      this.setData({
        commissionRate: rate,
        splitDelayLabel: formatSplitDelayLabel(res.split_delay_seconds),
        myCode,
        codeState: computeCodeState(myCode),
        subscribeTemplateId: res.subscribe_template_id || '',
        notifyEnabled: !!res.notify_enabled,
        support: res.support || { wechat: '', phone: '' },
        orders: merged,
        ordersTotal: res.orders_total !== undefined ? res.orders_total : merged.length,
        hasMore: !!res.has_more,
        loadingMore: false,
        summary: {
          settledYuan: formatYuan(s.settled_commission_fen),
          pendingYuan: formatYuan(s.pending_commission_fen),
          todayOrders: s.today_orders || 0,
          yesterdayOrders: s.yesterday_orders || 0,
          totalOrders: s.total_orders || 0,
        },
      });
    } catch (err) {
      if (seq === this._loadSeq) {
        this.setData({ loadingMore: false });
        wx.showToast({ title: err.message || '加载失败', icon: 'none' });
      }
    }
  },

  async switchRange(e) {
    const r = e.currentTarget.dataset.range;
    if (!r || r === this.data.rangeFilter) return;
    this.setData({ rangeFilter: r, orders: [], hasMore: false });
    await this.loadDashboard(true);
  },

  previewMyLanding() {
    if (this.data.codeState !== 'ACTIVE') return;
    const code = this.data.myCode && this.data.myCode.code;
    if (!code) return;
    wx.navigateTo({ url: `/pages/landing/index?code=${encodeURIComponent(code)}&preview=1` });
  },

  async showElectronicQr() {
    if (this.data.codeState !== 'ACTIVE') {
      wx.showToast({ title: '当前推广码已失效，无法出示电子码', icon: 'none' });
      return;
    }
    this.setData({ showQrModal: true, qrTempFilePath: '' });
    try {
      const tempPath = await downloadWithAuth('/api/distributor/my-qr.png');
      this.setData({ qrTempFilePath: tempPath });
    } catch (err) {
      wx.showToast({ title: err.message || '获取电子码失败', icon: 'none' });
      this.setData({ showQrModal: false });
    }
  },

  closeQrModal() {
    this.setData({ showQrModal: false });
  },

  noop() {},

  // F24 修复：真实可开启/关闭、并持久化到后端的成交通知开关
  async onToggleNotify(e) {
    const wantEnable = !!(e && e.detail && e.detail.value);
    if (!wantEnable) {
      try {
        await request('/api/distributor/notify-preference', {
          method: 'POST',
          data: { enabled: false },
        });
        this.setData({ notifyEnabled: false });
        wx.showToast({ title: '已关闭成交通知', icon: 'success' });
      } catch (err) {
        this.setData({ notifyEnabled: true });
        wx.showToast({ title: err.message || '关闭失败', icon: 'none' });
      }
      return;
    }

    const tmplId = this.data.subscribeTemplateId;
    if (!tmplId) {
      this.setData({ notifyEnabled: false });
      wx.showToast({ title: '老板暂未配置通知模板，可在后台设置', icon: 'none' });
      return;
    }

    wx.requestSubscribeMessage({
      tmplIds: [tmplId],
      success: async (res) => {
        if (res && res[tmplId] === 'accept') {
          try {
            await request('/api/distributor/notify-preference', {
              method: 'POST',
              data: { enabled: true },
            });
            this.setData({ notifyEnabled: true });
            wx.showToast({ title: '已开启成交通知', icon: 'success' });
          } catch (err) {
            this.setData({ notifyEnabled: false });
            wx.showToast({ title: err.message || '保存偏好失败', icon: 'none' });
          }
        } else {
          this.setData({ notifyEnabled: false });
          wx.showToast({ title: '您未允许接收通知', icon: 'none' });
        }
      },
      fail: () => {
        this.setData({ notifyEnabled: false });
        wx.showToast({ title: '调起订阅授权失败', icon: 'none' });
      },
    });
  },

  renewSubscribeQuota() {
    const tmplId = this.data.subscribeTemplateId;
    if (!tmplId) return;
    wx.requestSubscribeMessage({
      tmplIds: [tmplId],
      success(res) {
        if (res && res[tmplId] === 'accept') {
          wx.showToast({ title: '已补充 1 次通知授权', icon: 'success' });
        }
      },
    });
  },

  async copyWechat() {
    const wxId = this.data.support && this.data.support.wechat;
    if (!wxId) return;
    const privacy = await checkPrivacyNeed();
    if (privacy.needAuthorization) {
      this._pendingCopyWechat = true;
      this.setData({
        showPrivacyModal: true,
        privacyContractName: privacy.privacyContractName,
      });
      return;
    }
    this._doCopyWechat(wxId);
  },

  _doCopyWechat(wxId) {
    wx.setClipboardData({
      data: wxId,
      success() {
        wx.showToast({ title: '已复制老板微信号', icon: 'success' });
      },
    });
  },

  openPrivacyContract() {
    if (typeof wx.openPrivacyContract === 'function') {
      wx.openPrivacyContract();
    }
  },

  handleAgreePrivacy() {
    this.setData({ showPrivacyModal: false });
    if (this._pendingCopyWechat) {
      this._pendingCopyWechat = false;
      const wxId = this.data.support && this.data.support.wechat;
      if (wxId) this._doCopyWechat(wxId);
    }
  },

  handleDisagreePrivacy() {
    this._pendingCopyWechat = false;
    this.setData({ showPrivacyModal: false });
    wx.showToast({ title: '未同意隐私指引，无法复制', icon: 'none' });
  },

  callBoss() {
    const phone = this.data.support && this.data.support.phone;
    if (!phone) return;
    wx.makePhoneCall({ phoneNumber: phone });
  },

  scanNewCode() {
    wx.scanCode({
      success: async (res) => {
        const parsed = extractPromoCodeFromScan(res.result || '');
        if (!parsed) {
          wx.showToast({ title: '非本系统有效推广码', icon: 'none' });
          return;
        }
        try {
          await ensureLogin();
          const info = await request(`/api/promo/${encodeURIComponent(parsed)}`);
          if (info.status === 'UNBOUND' && !info.is_expired) {
            wx.navigateTo({ url: `/pages/bind/index?code=${encodeURIComponent(parsed)}` });
          } else if (info.status === 'BOUND') {
            wx.showToast({
              title: info.is_owner ? '该码已绑定在您名下' : '该码已被其他摊主绑定',
              icon: 'none',
            });
          } else {
            wx.showToast({ title: '该推广码已停用或已过期', icon: 'none' });
          }
        } catch (err) {
          wx.showToast({ title: err.message || '推广码无效', icon: 'none' });
        }
      },
    });
  },
});
