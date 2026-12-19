const { parsePromoCodeFromOptions, ensureLogin, request, checkPrivacyNeed } = require('../../utils/api');

const POLL_DELAYS_MS = [1000, 2000, 3000, 5000];

const ORDER_STATUS_TITLE = {
  PAID: '✅ 支付成功，权益已生效！',
  UNPAID: '⏳ 正在确认支付结果...',
  CANCELLED: '⚠️ 您已取消支付，可重新下单',
  CLOSED: '订单已关闭',
  REFUNDED: '订单已退款',
};

Page({
  data: {
    loading: true,
    paying: false,
    mockMode: false,
    openid: '',
    promoCode: '',
    promoLabel: '',
    isOwner: false,
    products: [],
    selectedProductId: null,
    selectedProduct: null,
    // F17 修复：默认不勾选，要求用户主动点击确认不支持七天无理由退款
    agreedNoRefund: false,
    errorMsg: '',
    lastOrder: null,
    debugCodeInput: '',
    showPrivacyModal: false,
    privacyNeedAuth: false,
    privacyContractName: '《小程序隐私保护指引》',
  },

  _pollTimer: null,
  _unloaded: false,
  // N10 修复：递增请求序号，防止并发扫码加载时陈旧的 A 码响应覆盖最新的 B 码归因
  _bootSeq: 0,

  async onLoad(options) {
    this._unloaded = false;
    const code = parsePromoCodeFromOptions(options);
    const fromPreview = options && options.preview === '1';

    // 消费冷启动期间 App.onShow 已记录的同源事件，避免 onLoad + onShow 重复 bootstrap（J15）
    const app = getApp();
    if (app && app.globalData && app.globalData.pendingScanEvent) {
      if (app.globalData.pendingScanEvent.code === code) {
        app.globalData.pendingScanEvent = null;
        app.globalData.pendingScanCode = '';
      }
    }

    const privacy = await checkPrivacyNeed();
    if (this._unloaded) return;
    if (privacy.needAuthorization) {
      this.setData({
        privacyNeedAuth: true,
        showPrivacyModal: true,
        privacyContractName: privacy.privacyContractName,
      });
    }

    await this.bootstrap(code, fromPreview);
  },

  // 热启动支持：App.onShow 捕获到新码 / 同码 / 无码直开时刷新当次归因
  async onShow() {
    const app = getApp();
    if (app && app.globalData && app.globalData.pendingScanEvent) {
      const evt = app.globalData.pendingScanEvent;
      app.globalData.pendingScanEvent = null;
      app.globalData.pendingScanCode = '';
      await this.bootstrap(evt.code || '', false);
    } else if (app && app.globalData && app.globalData.pendingScanCode) {
      const nextCode = app.globalData.pendingScanCode;
      app.globalData.pendingScanCode = '';
      await this.bootstrap(nextCode, false);
    }
  },

  onUnload() {
    this._unloaded = true;
    this._bootSeq += 1;
    this._clearPollTimer();
  },

  _clearPollTimer() {
    if (this._pollTimer) {
      clearTimeout(this._pollTimer);
      this._pollTimer = null;
    }
  },

  async bootstrap(promoCode, fromPreview = false) {
    const seq = ++this._bootSeq;
    this._clearPollTimer();
    this.setData({ loading: true, errorMsg: '' });
    try {
      const loginRes = await ensureLogin(true);
      if (seq !== this._bootSeq || this._unloaded) return;

      const app = getApp();
      this.setData({
        openid: loginRes.openid,
        mockMode: !!loginRes.mock_mode,
      });

      if (!promoCode && !fromPreview && (loginRes.is_distributor || loginRes.has_distributor_profile)) {
        app.globalData.currentPromoCode = '';
        wx.reLaunch({ url: '/pages/dashboard/index' });
        return;
      }

      if (promoCode) {
        const info = await request(`/api/promo/${encodeURIComponent(promoCode)}`);
        if (seq !== this._bootSeq || this._unloaded) return;

        if (info.status === 'UNBOUND' && !info.is_expired) {
          wx.redirectTo({
            url: `/pages/bind/index?code=${encodeURIComponent(promoCode)}`,
          });
          return;
        }

        const products = info.products || [];
        const first = products[0] || null;

        if (info.status === 'DISABLED' || info.is_expired) {
          app.globalData.currentPromoCode = '';
          this.setData({
            loading: false,
            promoCode: '',
            promoLabel: '',
            isOwner: false,
            products,
            selectedProductId: first ? first.id : null,
            selectedProduct: first,
            mockMode: !!info.mock_mode,
            errorMsg: '',
          });
          return;
        }

        app.globalData.currentPromoCode = info.code;
        this.setData({
          loading: false,
          promoCode: info.code,
          promoLabel: info.label || info.code,
          isOwner: !!info.is_owner,
          products,
          selectedProductId: first ? first.id : null,
          selectedProduct: first,
          mockMode: !!info.mock_mode,
        });
      } else {
        const res = await request('/api/products');
        if (seq !== this._bootSeq || this._unloaded) return;

        app.globalData.currentPromoCode = '';
        const products = res.products || [];
        const first = products[0] || null;
        this.setData({
          loading: false,
          promoCode: '',
          promoLabel: '',
          isOwner: false,
          products,
          selectedProductId: first ? first.id : null,
          selectedProduct: first,
          mockMode: !!res.mock_mode,
        });
      }
    } catch (err) {
      if (seq !== this._bootSeq || this._unloaded) return;
      this.setData({
        loading: false,
        promoCode: '',
        promoLabel: '',
        isOwner: false,
        errorMsg: err.message || '加载失败，请稍后重试',
      });
    }
  },

  selectProduct(e) {
    const id = Number(e.currentTarget.dataset.id);
    const found = (this.data.products || []).find((p) => Number(p.id) === id) || null;
    if (found) {
      this.setData({
        selectedProductId: found.id,
        selectedProduct: found,
      });
    }
  },

  toggleNoRefundAgree() {
    this.setData({ agreedNoRefund: !this.data.agreedNoRefund });
  },

  async handleBuy() {
    if (this.data.paying) return;
    if (this.data.privacyNeedAuth) {
      this.setData({ showPrivacyModal: true });
      wx.showToast({ title: '请先阅读并同意隐私保护指引', icon: 'none' });
      return;
    }
    if (!this.data.selectedProduct) {
      wx.showToast({ title: '请先选择套餐', icon: 'none' });
      return;
    }
    if (!this.data.agreedNoRefund) {
      wx.showToast({ title: '请先勾选确认不可退款说明', icon: 'none' });
      return;
    }

    this._clearPollTimer();
    this.setData({ paying: true, errorMsg: '' });

    try {
      await ensureLogin();
      const orderRes = await request('/api/orders', {
        method: 'POST',
        data: {
          product_id: this.data.selectedProduct.id,
          promo_code: this.data.promoCode || '',
          quantity: 1,
          agreed_no_refund: true,
        },
      });

      this.setData({
        lastOrder: {
          out_trade_no: orderRes.out_trade_no,
          product_title: orderRes.product_title,
          pay_status: 'UNPAID',
          statusTitle: ORDER_STATUS_TITLE.UNPAID,
        },
      });

      if (orderRes.mock) {
        const modal = await new Promise((resolve) => {
          wx.showModal({
            title: 'MOCK 联调支付',
            content: `点击“模拟付款”将立刻完成支付并触发 30% 自动分账（${orderRes.product_title}）`,
            confirmText: '模拟付款',
            success: resolve,
            fail: () => resolve({ confirm: false }),
          });
        });

        if (modal.confirm) {
          await request(`/api/mock/pay-success/${encodeURIComponent(orderRes.out_trade_no)}?trigger_split_now=true`, {
            method: 'POST',
          });
          await this.refreshLastOrder();
          wx.showToast({ title: '支付成功', icon: 'success' });
        } else {
          this.setData({
            'lastOrder.pay_status': 'CANCELLED',
            'lastOrder.statusTitle': ORDER_STATUS_TITLE.CANCELLED,
          });
        }
        return;
      }

      await new Promise((resolve, reject) => {
        wx.requestPayment({
          ...orderRes.pay_params,
          success: resolve,
          fail: (err) => {
            if (err && err.errMsg && err.errMsg.includes('cancel')) {
              const e = new Error('您已取消支付');
              e.isCancelled = true;
              reject(e);
            } else {
              reject(new Error((err && err.errMsg) || '拉起微信支付失败'));
            }
          },
        });
      });

      wx.showToast({ title: '支付成功，确认中...', icon: 'success' });
      this._scheduleOrderPoll(0);
    } catch (err) {
      if (err && err.isCancelled && this.data.lastOrder) {
        this.setData({
          'lastOrder.pay_status': 'CANCELLED',
          'lastOrder.statusTitle': ORDER_STATUS_TITLE.CANCELLED,
        });
      }
      wx.showToast({ title: err.message || '下单失败', icon: 'none' });
      this.setData({ errorMsg: err.message || '下单失败' });
    } finally {
      this.setData({ paying: false });
    }
  },

  _scheduleOrderPoll(attemptIdx) {
    if (this._unloaded || attemptIdx >= POLL_DELAYS_MS.length) return;
    this._clearPollTimer();
    this._pollTimer = setTimeout(async () => {
      if (this._unloaded) return;
      const latest = await this.refreshLastOrder(true);
      if (this._unloaded) return;
      if (!latest || latest.pay_status === 'UNPAID') {
        this._scheduleOrderPoll(attemptIdx + 1);
      }
    }, POLL_DELAYS_MS[attemptIdx]);
  },

  async refreshLastOrder(silent = false) {
    const order = this.data.lastOrder;
    if (!order || !order.out_trade_no) return null;
    try {
      const latest = await request(`/api/orders/${encodeURIComponent(order.out_trade_no)}?sync=true`);
      if (this._unloaded) return latest;
      this.setData({
        lastOrder: {
          out_trade_no: latest.out_trade_no,
          product_title: latest.product_title,
          pay_status: latest.pay_status,
          statusTitle: ORDER_STATUS_TITLE[latest.pay_status] || latest.pay_status,
        },
      });
      return latest;
    } catch (err) {
      if (!silent) {
        wx.showToast({ title: err.message || '查询失败', icon: 'none' });
      }
      return null;
    }
  },

  goMyOrders() {
    wx.navigateTo({ url: '/pages/orders/index' });
  },

  goDashboard() {
    wx.reLaunch({ url: '/pages/dashboard/index' });
  },

  openPrivacyContract() {
    if (typeof wx.openPrivacyContract === 'function') {
      wx.openPrivacyContract();
    }
  },

  handleAgreePrivacy() {
    this.setData({ showPrivacyModal: false, privacyNeedAuth: false });
  },

  handleDisagreePrivacy() {
    this.setData({ showPrivacyModal: false, privacyNeedAuth: true });
    wx.showToast({ title: '您可先浏览，下单前需同意隐私指引', icon: 'none' });
  },

  onDebugInput(e) {
    this.setData({ debugCodeInput: (e.detail.value || '').trim().toUpperCase() });
  },

  async simulateScanCode() {
    const code = this.data.debugCodeInput;
    if (!code) {
      wx.showToast({ title: '请输入空码编号', icon: 'none' });
      return;
    }
    await this.bootstrap(code, true);
  },
});
