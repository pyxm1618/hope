const { ensureLogin, request, formatYuan, formatBeijingTime } = require('../../utils/api');

const PAY_STATUS_TEXT = {
  UNPAID: '待支付',
  PAID: '已支付',
  CLOSED: '已关闭',
  REFUNDED: '已退款',
};

const PAGE_SIZE = 50;

Page({
  data: {
    loading: true,
    loadingMore: false,
    orders: [],
    total: 0,
    hasMore: false,
  },

  async onShow() {
    await this.loadOrders(true);
  },

  async onPullDownRefresh() {
    await this.loadOrders(true);
    wx.stopPullDownRefresh();
  },

  async onReachBottom() {
    if (this.data.hasMore && !this.data.loadingMore) {
      await this.loadMore();
    }
  },

  async loadMore() {
    if (!this.data.hasMore || this.data.loadingMore) return;
    await this.loadOrders(false);
  },

  async loadOrders(reset = true) {
    const offset = reset ? 0 : this.data.orders.length;
    if (reset) {
      this.setData({ loading: true });
    } else {
      this.setData({ loadingMore: true });
    }

    try {
      await ensureLogin();
      const res = await request(`/api/orders/mine?limit=${PAGE_SIZE}&offset=${offset}`);
      const batch = (res.items || []).map((o) => ({
        ...o,
        amountYuan: formatYuan(o.amount_fen),
        payStatusText: PAY_STATUS_TEXT[o.pay_status] || o.pay_status,
        displayTimeCn: o.display_time_cn || formatBeijingTime(o.paid_at || o.created_at),
      }));
      const merged = reset ? batch : this.data.orders.concat(batch);
      this.setData({
        loading: false,
        loadingMore: false,
        orders: merged,
        total: res.total !== undefined ? res.total : merged.length,
        hasMore: !!res.has_more,
      });
    } catch (err) {
      this.setData({ loading: false, loadingMore: false });
      wx.showToast({ title: err.message || '加载失败', icon: 'none' });
    }
  },
});
