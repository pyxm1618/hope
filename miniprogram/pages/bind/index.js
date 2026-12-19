const { ensureLogin, request, safeDecode, checkPrivacyNeed, formatSplitDelayLabel } = require('../../utils/api');

Page({
  data: {
    code: '',
    label: '',
    commissionRate: 30,
    splitDelayLabel: '约 1 分钟（T+1 结算商户次日到账）',
    canBind: true,
    agreedTerms: false,
    displayName: '',
    phone: '',
    realName: '',
    submitting: false,
    errorMsg: '',
    privacyNeedAuth: false,
    showPrivacyModal: false,
    privacyContractName: '《小程序隐私保护指引》',
  },

  async onLoad(options) {
    const code = safeDecode((options && options.code) || '').trim().toUpperCase();
    this.setData({ code });
    if (!code) {
      this.setData({ canBind: false, errorMsg: '缺少推广码编号' });
      return;
    }

    // F18 修复：空码跳转至绑定页同样检查隐私协议，未同意前禁止提交任何个人信息
    const privacy = await checkPrivacyNeed();
    if (privacy.needAuthorization) {
      this.setData({
        privacyNeedAuth: true,
        showPrivacyModal: true,
        privacyContractName: privacy.privacyContractName,
      });
    }

    try {
      await ensureLogin(true);
      const info = await request(`/api/promo/${encodeURIComponent(code)}`);
      const rate = info.commission_rate_percent !== undefined ? info.commission_rate_percent : 30;
      const delayLabel = formatSplitDelayLabel(info.split_delay_seconds);

      if (info.status === 'BOUND') {
        this.setData({
          label: info.label || code,
          commissionRate: rate,
          splitDelayLabel: delayLabel,
          canBind: false,
          errorMsg: info.is_owner ? '该推广码已绑定在您的账号下' : '该推广码已被其他摊主绑定',
        });
        return;
      }
      if (info.status === 'DISABLED' || info.is_expired) {
        this.setData({
          label: info.label || code,
          commissionRate: rate,
          splitDelayLabel: delayLabel,
          canBind: false,
          errorMsg: info.is_expired ? '该推广码已过有效期' : '该推广码已停用，请联系老板',
        });
        return;
      }

      this.setData({
        label: info.label || code,
        commissionRate: rate,
        splitDelayLabel: delayLabel,
        canBind: true,
        errorMsg: '',
      });
    } catch (err) {
      this.setData({ canBind: false, errorMsg: err.message || '加载空码信息失败' });
    }
  },

  onInputName(e) {
    this.setData({ displayName: e.detail.value });
  },

  onInputPhone(e) {
    this.setData({ phone: e.detail.value });
  },

  onInputRealName(e) {
    this.setData({ realName: e.detail.value });
  },

  toggleAgreeTerms() {
    this.setData({ agreedTerms: !this.data.agreedTerms });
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
    wx.showToast({ title: '未同意隐私指引，无法提交绑定信息', icon: 'none' });
  },

  async handleBind() {
    if (this.data.submitting || !this.data.canBind) return;
    if (this.data.privacyNeedAuth) {
      this.setData({ showPrivacyModal: true });
      wx.showToast({ title: '请先阅读并同意隐私保护指引', icon: 'none' });
      return;
    }
    if (!this.data.agreedTerms) {
      this.setData({ errorMsg: '请先勾选同意《分销合作与微信自动收款授权说明》' });
      return;
    }

    this.setData({ submitting: true, errorMsg: '' });
    try {
      await ensureLogin();
      await request(`/api/promo/${encodeURIComponent(this.data.code)}/bind`, {
        method: 'POST',
        data: {
          agreed_terms: true,
          display_name: this.data.displayName.trim(),
          phone: this.data.phone.trim(),
          real_name: this.data.realName.trim(),
        },
      });

      wx.showToast({ title: '绑定成功！', icon: 'success' });
      setTimeout(() => {
        wx.reLaunch({ url: '/pages/dashboard/index' });
      }, 800);
    } catch (err) {
      this.setData({ errorMsg: err.message || '绑定失败' });
    } finally {
      this.setData({ submitting: false });
    }
  },
});
