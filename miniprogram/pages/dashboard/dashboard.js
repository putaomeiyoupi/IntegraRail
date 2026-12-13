const { api } = require('../../utils/request.js');
const { getUser } = require('../../utils/auth.js');
const { money, num } = require('../../utils/format.js');
const { scanToRecord } = require('../../utils/qr.js');

Page({
  data: {
    user: null,
    loading: true,
    cards: [],
  },

  onShow() {
    this.setData({ user: getUser() });
    this.load();
  },

  async onPullDownRefresh() {
    await this.load();
    wx.stopPullDownRefresh();
  },

  async load() {
    this.setData({ loading: true });
    try {
      const d = await api.get('/dashboard');
      const c = d.counts || {};
      const a = d.amounts || {};
      const cards = [
        { num: num(c.supply_contracts), lbl: '供货合同' },
        { num: num(c.purchase_contracts), lbl: '采购合同' },
        { num: num(c.customers), lbl: '客户' },
        { num: num(c.suppliers), lbl: '供应商' },
        { num: num(c.materials), lbl: '物资' },
        // v6：后端字段已删，移除镜像卡（否则 num(undefined) 显示异常）
        { num: num(c.payment_matches), lbl: '资金匹配' },
      ];
      const amountTexts = {
        supply: money(a.supply_contract_total),
        purchase: money(a.purchase_contract_total),
        collections: money(a.collections_total),
        payments: money(a.payments_total),
        margin: money(a.gross_margin),
      };
      // counts / amounts 原始对象不再塞进 data：WXML 只用 cards 与 amountTexts，
      // 多存一份整包数据会白增 setData 传输量（2026-10-26 审计）。
      this.setData({ amountTexts, cards, loading: false });
    } catch (e) {
      wx.showToast({ title: (e && e.detail) || '加载失败', icon: 'none' });
      this.setData({ loading: false });
    }
  },

  goSupply() {
    wx.switchTab({ url: '/pages/supply/list' });
  },
  goPurchase() {
    wx.switchTab({ url: '/pages/purchase/list' });
  },
  goTrace() {
    wx.switchTab({ url: '/pages/trace/trace' });
  },

  /** 物资查询 / 往来单位 / 资料库：非 tabBar 页，只能 navigateTo；入口同时存在于「我的」。 */
  goMaterial() {
    wx.navigateTo({ url: '/pages/material/material' });
  },
  goParties() {
    wx.navigateTo({ url: '/pages/parties/parties' });
  },
  goLibrary() {
    wx.navigateTo({ url: '/pages/library/library' });
  },

  /** 扫码定位 + 防伪验签（详见 utils/qr.js）。 */
  scanCode() {
    scanToRecord();
  },
});
