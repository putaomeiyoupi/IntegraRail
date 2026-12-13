// 物资查询（2026-10-25）
//
// 从「往来单位」页独立出来的原因：物资不是往来单位（客户/供应商才是），
// 且那个 tab 没有搜索，只能当摆设。这里补上服务端搜索与分页。
//
// 后端 GET /materials：
//   - q 按 **名称 / 规格 / 品牌** 模糊匹配（pg_trgm 加速）
//   - limit 最大 1000、offset 分页、X-Total-Count 回传过滤后总数
//   - 排序是「编码自然序」（M999 < M1000），前端**不要二次排序**，否则会打乱后端口径
//   - 返回自带 attachments（物资照片/图纸），列表随行返回，展开不需要额外请求
//
// ⚠️ 历史价（/materials/{id}/history）明确不做 —— 用户 2026-10-25 定调 web-only。
const { api } = require('../../utils/request.js');
const { decorate, open: openFile } = require('../../utils/files.js');
const { hasPerm, isSuper } = require('../../utils/auth.js');

const PAGE_SIZE = 20;

function shape(m) {
  const atts = (m.attachments || []).map(decorate);
  return Object.assign({}, m, {
    attachments: atts,
    attCount: atts.length,
    metaText: [m.spec, m.brand, m.unit].filter(Boolean).join(' · '),
    attOpen: false,
  });
}

Page({
  data: {
    q: '',
    list: [],
    loading: true,
    loadingMore: false,
    hasMore: false,
    noPerm: false,
  },

  onLoad() {
    // 后端 /materials 要求 party:read；无权限给明确空态（2026-10-26 审计，对齐 library.js）
    if (!hasPerm('party:read') && !isSuper()) {
      this.setData({ noPerm: true, loading: false });
      return;
    }
    this.load(true);
  },

  onUnload() {
    // 防抖 timer 若在页面销毁后才触发，会对已卸载页面 setData（控制台告警且白跑一次请求）
    if (this._timer) clearTimeout(this._timer);
  },

  onReachBottom() {
    if (this.data.loading || this.data.loadingMore || !this.data.hasMore) return;
    this.load(false);
  },

  async onPullDownRefresh() {
    await this.load(true);
    wx.stopPullDownRefresh();
  },

  // ---------- 搜索（300ms 防抖） ----------
  onSearchInput(e) {
    this.setData({ q: e.detail.value });
    if (this._timer) clearTimeout(this._timer);
    this._timer = setTimeout(() => this.load(true), 300);
  },

  onSearchConfirm() {
    if (this._timer) clearTimeout(this._timer);
    this.load(true);
  },

  clearSearch() {
    if (this._timer) clearTimeout(this._timer);
    this.setData({ q: '' });
    this.load(true);
  },

  async load(reset) {
    // 竞态闸门（2026-10-26 审计）：搜索防抖连发时，先发的慢响应不得覆盖后发结果
    const seq = (this._reqSeq = (this._reqSeq || 0) + 1);
    if (this.data.noPerm) return;
    if (reset) this.setData({ loading: true, list: [], hasMore: false });
    else this.setData({ loadingMore: true }); // 兼作 onReachBottom 防重入
    const offset = reset ? 0 : this.data.list.length;
    const qs = ['limit=' + PAGE_SIZE, 'offset=' + offset];
    const kw = (this.data.q || '').trim();
    if (kw) qs.push('q=' + encodeURIComponent(kw));
    try {
      const r = await api.get('/materials?' + qs.join('&'), { raw: true });
      if (seq !== this._reqSeq) return;
      const rows = (r.data || []).map(shape);
      const list = reset ? rows : this.data.list.concat(rows);
      const total = parseInt(r.headers['x-total-count'] || r.headers['X-Total-Count'] || '0', 10) || 0;
      this.setData({
        list,
        loading: false,
        loadingMore: false,
        hasMore: total > list.length,
      });
    } catch (e) {
      if (seq !== this._reqSeq) return;
      const detail = (e && e.detail) || '';
      // 403 兜底：权限可能已被管理员回收，前置判断读的是缓存登录态，以服务端为准
      if (detail.indexOf('party:read') >= 0 || detail.indexOf('无权限') >= 0) {
        this.setData({ noPerm: true, loading: false, loadingMore: false, list: [] });
        return;
      }
      this.setData({ loading: false, loadingMore: false });
      wx.showToast({ title: detail || '加载失败', icon: 'none' });
    }
  },

  /** 点整行展开：入口常显（含「暂无附件」空状态），不再要求必须有附件才可点。 */
  toggleRow(e) {
    const i = Number(e.currentTarget.dataset.i);
    const row = this.data.list[i];
    if (!row) return;
    this.setData({ ['list[' + i + '].attOpen']: !row.attOpen });
  },

  openAtt(e) {
    const ds = e.currentTarget.dataset;
    const row = this.data.list[Number(ds.i)];
    if (!row) return;
    const att = (row.attachments || [])[Number(ds.ai)];
    if (att) openFile(att);
  },
});
