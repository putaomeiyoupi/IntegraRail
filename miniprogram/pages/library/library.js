// 资料库浏览（2026-10-25）
//
// 两个数据源，语义不同，不合并分页（各自命中不同后端查询，混在一起 offset 会错位）：
//   1) 资料库文件 —— GET /attachments?owner_type=library&owner_id=1（单桶，owner_id 约定 1）
//   2) 业务归档   —— GET /attachments/archive（跨桶，只含「已打资料库标签」的业务附件）
//
// 两者都要求全局 library:read；无权限时直接给提示，不发请求。
// 预览统一走 utils/files.js：图片 previewImage、PDF/Office openDocument、文本降级前 2000 字。
const attApi = require('../../utils/attachments.js');
const { hasPerm, isSuper } = require('../../utils/auth.js');
const { open: openFile } = require('../../utils/files.js');

const PAGE_SIZE = 20;

Page({
  data: {
    tab: 'library', // library | archive
    q: '',
    tags: [],
    tagId: 0, // 0 = 全部
    list: [],
    loading: true,
    loadingMore: false,
    hasMore: false,
    noPerm: false,
  },

  onLoad() {
    // isSuper 兜底：后端 has_permission 对 user:manage 直通（超管即使 permissions 里
    // 没有 library:read 也放行），前端若只查码会出现「后端能看、前端不让看」的分叉。
    if (!hasPerm('library:read') && !isSuper()) {
      this.setData({ loading: false, noPerm: true });
      return;
    }
    this.loadTags();
    this.load(true);
  },

  onUnload() {
    // 防抖 timer 若在页面销毁后才触发，会对已卸载页面 setData（控制台告警且白跑一次请求）
    if (this._searchTimer) clearTimeout(this._searchTimer);
  },

  onReachBottom() {
    if (this.data.loading || this.data.loadingMore || !this.data.hasMore) return;
    this.load(false);
  },

  async onPullDownRefresh() {
    await this.load(true);
    wx.stopPullDownRefresh();
  },

  switchTab(e) {
    const t = e.currentTarget.dataset.t;
    if (t === this.data.tab) return;
    this.setData({ tab: t, list: [], hasMore: false, loading: true });
    this.load(true);
  },

  // ---------- 搜索（300ms 防抖，避免每敲一个字打一次接口） ----------
  onSearchInput(e) {
    const q = e.detail.value;
    this.setData({ q });
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this._searchTimer = setTimeout(() => this.load(true), 300);
  },

  onSearchConfirm() {
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this.load(true);
  },

  clearSearch() {
    if (this._searchTimer) clearTimeout(this._searchTimer);
    this.setData({ q: '' });
    this.load(true);
  },

  onTag(e) {
    const id = Number(e.currentTarget.dataset.id);
    if (id === this.data.tagId) return;
    this.setData({ tagId: id, list: [], hasMore: false, loading: true });
    this.load(true);
  },

  async loadTags() {
    try {
      const all = await attApi.listTags();
      // 只取根节点做 chips：移动端展开整棵树体验差，且根标签已含子孙文件（后端继承检索）
      const roots = (all || []).filter((t) => !t.parent_id);
      this.setData({ tags: roots });
    } catch (e) {
      // 标签加载失败不影响浏览（搜索与列表仍可用）
    }
  },

  async load(reset) {
    if (this.data.noPerm) return;
    // 竞态闸门（2026-10-26 审计）：切 tab / 改标签 / 改关键字都会并发请求，
    // 先发的慢响应不得覆盖后发结果（否则会出现「第二个 tab 里显示第一个 tab 的文件」）。
    const seq = (this._reqSeq = (this._reqSeq || 0) + 1);
    if (reset) this.setData({ loading: true, list: [], hasMore: false });
    else this.setData({ loadingMore: true }); // 兼作 onReachBottom 的防重入闸门
    const offset = reset ? 0 : this.data.list.length;
    const opts = { limit: PAGE_SIZE, offset, q: (this.data.q || '').trim(), tagId: this.data.tagId || null };
    try {
      const r =
        this.data.tab === 'library'
          ? await attApi.list('library', attApi.LIBRARY_OWNER_ID, opts)
          : await attApi.listArchive(opts);
      if (seq !== this._reqSeq) return; // 过期响应
      const list = reset ? r.items : this.data.list.concat(r.items);
      this.setData({
        list,
        loading: false,
        loadingMore: false,
        hasMore: r.total > list.length,
      });
    } catch (e) {
      if (seq !== this._reqSeq) return;
      this.setData({ loading: false, loadingMore: false });
      const detail = (e && e.detail) || '';
      if (detail.indexOf('library:read') >= 0 || detail.indexOf('无权限') >= 0) {
        this.setData({ noPerm: true, list: [] });
        return;
      }
      wx.showToast({ title: detail || '加载失败', icon: 'none' });
    }
  },

  openItem(e) {
    const item = this.data.list[Number(e.currentTarget.dataset.ai)];
    if (item) openFile(item);
  },
});
