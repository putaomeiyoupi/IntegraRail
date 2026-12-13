const { api } = require('../../utils/request.js');
const { hasPerm, isSuper } = require('../../utils/auth.js');

// ⚠️ 后端 `app/routers/parties.py` 的 router **没有 prefix**，真实路径是
//    /customers、/suppliers —— 不是 /parties/customers。
//    本页长期以来是孤儿页（无任何入口），这段路径错误因此从未被执行到；
//    2026-10-25 接入「我的」后立刻暴露成 404。改路径前先对一遍后端 router 定义。
//
// 2026-10-25：物资 tab 已移出（物资不是往来单位，且没有搜索时只能当摆设），
// 独立成 pages/material（服务端搜索 + 分页 + 附件）。
const PATH_BY_TAB = {
  customer: '/customers',
  supplier: '/suppliers',
};

Page({
  data: {
    tab: 'customer',
    customers: [],
    suppliers: [],
    loading: false,
    noPerm: false,
  },

  onShow() {
    // 后端 /customers、/suppliers 都要求 party:read；无权限给明确空态，
    // 而不是只弹一句「加载失败」（2026-10-26 审计，对齐 library.js 的 noPerm 范式）。
    if (!this._canRead()) {
      this.setData({ noPerm: true, loading: false, customers: [], suppliers: [] });
      return;
    }
    this.setData({ noPerm: false });
    this.load(this.data.tab);
  },

  _canRead() {
    // isSuper 兜底：后端对 user:manage 直通，前端只查码会出现「后端能看、前端不让看」的分叉
    return hasPerm('party:read') || isSuper();
  },

  // P2：下拉刷新强制重查（默认命中缓存不再复查，新增往来单位后返回本页数据不更新）
  async onPullDownRefresh() {
    try {
      await this.load(this.data.tab, true);
    } finally {
      wx.stopPullDownRefresh();
    }
  },

  switchTab(e) {
    const t = e.currentTarget.dataset.t;
    if (t === this.data.tab) return;
    this.setData({ tab: t });
    this.load(t, true); // 切 Tab 时强制刷新，避免残留旧数据
  },

  async load(t, force) {
    if (!force && this.data[t + 's'] && this.data[t + 's'].length) return; // 已加载则不复查（除非 force）
    if (!this._canRead()) {
      this.setData({ noPerm: true, loading: false });
      return;
    }
    this.setData({ loading: true });
    try {
      // limit 必须显式给：后端默认 200 条，超出的往来单位不会出现在列表里（2026-10-26 审计）。
      // 1000 = 后端上限；本页无搜索框（分页属另一个需求）⇒ 超上限时**显式提示**，不再静默少项。
      const { data: list, headers } = await api.get(PATH_BY_TAB[t] + '?limit=1000&offset=0', { raw: true });
      this.setData({ [t + 's']: list, loading: false });
      const total = parseInt(headers['x-total-count'] || headers['X-Total-Count'] || '0', 10);
      if (!Number.isNaN(total) && total > list.length) {
        wx.showToast({ title: '共 ' + total + ' 条，仅载入前 ' + list.length + ' 条', icon: 'none', duration: 2500 });
      }
    } catch (e) {
      const detail = (e && e.detail) || '';
      // 403 兜底：token 里的权限可能已被管理员回收，前置判断是缓存值，以服务端为准
      if (detail.indexOf('party:read') >= 0 || detail.indexOf('无权限') >= 0) {
        this.setData({ noPerm: true, loading: false, [t + 's']: [] });
        return;
      }
      wx.showToast({ title: detail || '加载失败', icon: 'none' });
      this.setData({ loading: false });
    }
  },

  /** 一键拨号。号码可能含空格/分隔符 —— 去掉后再拨，否则 makePhoneCall 会失败。 */
  callPhone(e) {
    const raw = String(e.currentTarget.dataset.phone || '');
    const phone = raw.replace(/[\s\-()（）]/g, '');
    if (!phone) return;
    wx.makePhoneCall({
      phoneNumber: phone,
      // 开发者工具/无通话能力设备会 fail；不弹错误，用户可改用「复制号码」
      fail: () => {},
    });
  },

  copyPhone(e) {
    const phone = String(e.currentTarget.dataset.phone || '').trim();
    if (!phone) return;
    wx.setClipboardData({
      data: phone,
      success: () => wx.showToast({ title: '已复制', icon: 'success' }),
    });
  },
});
