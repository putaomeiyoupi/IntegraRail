const { api } = require('../../utils/request.js');
const { money, fmtDate, statusClass, statusText } = require('../../utils/format.js');

// P2（审计复核 2026-08-31）：合同列表分页接入后端可选分页参数
// （GET /supply-contracts?limit=&offset= + X-Total-Count 响应头）。
// 合同量级小时首页即可拉完；量大时触底自动加载下一页。
const PAGE_SIZE = 20;
// 搜索输入防抖（2026-10-28）：改为服务端搜索后，每敲一个字都会打一次请求，必须收一下。
const SEARCH_DEBOUNCE_MS = 300;

Page({
  data: {
    list: [],
    filtered: [],
    keyword: '',
    loading: true,
    loadingMore: false, // 触底加载中
    hasMore: false, // 是否还有下一页
  },

  onShow() {
    this.load(true);
  },

  onUnload() {
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this._searchTimer = null;
  },

  async onPullDownRefresh() {
    await this.load(true);
    wx.stopPullDownRefresh();
  },

  // 触底自动加载下一页
  onReachBottom() {
    if (this.data.loading || this.data.loadingMore || !this.data.hasMore) return;
    this.loadMore();
  },

  /**
   * 拉取列表。
   * @param {boolean} reset true=重置从第一页拉取（首载/下拉刷新/搜索词变化）；false=追加下一页
   * @param {boolean} silent true=不显示整页 loading（搜索时用，避免列表闪一下空白）
   */
  async load(reset, silent) {
    // 请求序号闸门：输入连发/翻页并发时，先发的慢响应不得覆盖后发结果
    const seq = (this._reqSeq = (this._reqSeq || 0) + 1);
    const kw = (this.data.keyword || '').trim();
    if (reset && !silent) this.setData({ loading: true });
    const offset = reset ? 0 : this.data.list.length;
    // 服务端搜索（2026-10-28）：后端 `/supply-contracts` 已支持 q（合同号 / 外部编号 / 客户名）。
    // 此前两条路都不完整：① 只在已加载的 20 条里本地过滤 ⇒ 第 2 页起搜不到；
    // ② 后来改成「搜索时一次拉 1000 条再本地筛」⇒ 合同破千仍会漏。现在恢复成**正常分页 +
    // 服务端匹配**，条数多少都不影响，`X-Total-Count` 仍是「命中且可见」的总数。
    const qs = ['limit=' + PAGE_SIZE, 'offset=' + offset];
    if (kw) qs.push('q=' + encodeURIComponent(kw));
    try {
      const { data, headers } = await api.get('/supply-contracts?' + qs.join('&'), { raw: true });
      if (seq !== this._reqSeq) return; // 过期响应：已有更新的请求发出
      // wx.request 的响应头键为小写；兼容大小写两种形态
      const total = parseInt(headers['x-total-count'] || headers['X-Total-Count'] || '0', 10);
      data.forEach((c) => {
        c.statusClass = statusClass(c.status);
        c.statusText = statusText(c.status);
        c.signDate = fmtDate(c.sign_date);
        c.amountText = money(c.total_amount);
      });
      const list = reset ? data : this.data.list.concat(data);
      this.setData({
        list,
        filtered: list, // 过滤完全在服务端做，前端不再二次过滤（保留字段避免改模板）
        loading: false,
        loadingMore: false,
        // 旧后端无 X-Total-Count 时视为已拉完，避免死循环
        hasMore: !Number.isNaN(total) && total > list.length,
      });
    } catch (e) {
      if (seq !== this._reqSeq) return;
      wx.showToast({ title: (e && e.detail) || '加载失败', icon: 'none' });
      this.setData({ loading: false, loadingMore: false });
    }
  },

  async loadMore() {
    this.setData({ loadingMore: true });
    await this.load(false);
  },

  onSearch(e) {
    this.setData({ keyword: e.detail.value });
    // 防抖后重取第 1 页（静默），不再区分「进入/退出搜索态」——两种状态走同一条取数路径。
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this._searchTimer = setTimeout(() => {
      this._searchTimer = null;
      this.load(true, true);
    }, SEARCH_DEBOUNCE_MS);
  },

  openDetail(e) {
    const id = e.currentTarget.dataset.id;
    wx.navigateTo({ url: '/pages/supply/detail?id=' + id });
  },
});
