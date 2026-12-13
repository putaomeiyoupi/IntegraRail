/* nav_history.js —— 浏览器历史集成（视图级路由，2026-12-02）
 * ============================================================================
 * 为什么需要它
 * ------------
 * 本 SPA 的视图切换是 `app.js::_showView()` 对 9 个容器做 hidden 增删，**全程不碰 history**
 * （本文件落地前，`frontend/` 里 pushState / replaceState / popstate / location.hash 零命中）。
 * 结果：浏览器历史里只有一条文档级记录 ⇒ 用户在任何页面按「后退」，浏览器都退到文档级历史，
 * 重新加载/恢复旧文档 ⇒ 令牌还在就自动登录到门户、不在就停在登录页 —— 表现为「被踢出应用」。
 *
 * 本模块做三件事：
 *   ① 把「视图 + 合同管理 tab」写入 history.state；
 *   ② 接管 popstate，把「后退」翻译成应用内语义：
 *        关浮层 → 回父列表 → 回上一层视图 → 门户到底（不动，不退出）
 *   ③ 钉一个「哨兵」条目在门户之前，防止在首页再按后退时真的离开应用。
 *
 * 🔴 边界（B 方案定调，2026-12-02 用户拍板）：**二级详情不进 URL**
 *   合同详情 / 仓库单据只写 state、不写 hash —— 深链（#/contracts/123）会牵出
 *   「URL 手改越权」「单据已删除 404 页」「状态序列化契约」三笔额外工程，
 *   B 方案不做。后退到详情条目时统一回父列表，**前进也不会重建详情**（前后一致）。
 *
 * 🔴 另一条边界：**URL 保持不动，不做 hash 镜像、不恢复刷新位置**
 *   初版曾把状态同步成 `#/main/supply` 并在启动时按 hash 恢复，被 `test_voided_ledger_block_renders`
 *   当场抓红：该用例与既有交互都建立在「**刷新后终态 = 门户**」之上（登录恢复链路
 *   `tryRestoreSession → enterApp → showPortal`；Q1「每次登录先见门户」同理）。
 *   刷新保持位置是 C 方案（深链）的收益，不该由 B 顺手改掉既有约定 —— 故 URL 一律不写。
 *   若将来要做，须同时改那条 e2e 与 Q1 交互定义，属于独立议题。
 *
 * 🔴 两条必须守住的纪律
 *   1. `suppress` / `restoring` 期间**禁止写历史**：popstate 触发恢复时会再次走
 *      `_showView` / `switchTab`，不抑制就会边退边 push，把历史栈无限撑大。
 *   2. 任何「吃掉后退」的分支（关浮层、门户到底、越界）都必须 `pushNow()` 把当前状态
 *      重新压回，否则浏览器停在目标条目上、下一条 state 与界面不再对应。
 * ============================================================================ */
(function (global) {
  'use strict';

  let cur = { v: 'portalView', tab: null, sub: null };
  let inited = false;      // 已登录并初始化（登出后 reset 复位）
  let bound = false;       // popstate 只绑一次
  let pending = false;     // 微任务合并用
  let restoring = false;   // 正在按历史重建界面
  let suppress = false;    // 重建期间的写入抑制

  function cloneSub(s) { return s ? { kind: s.kind } : null; }

  function snapshot() {
    return { v: cur.v, tab: cur.tab || null, sub: cloneSub(cur.sub) };
  }

  /** 当前 history.state 与待写入状态是否等价（含 sub 的 kind）。 */
  function sameAsState(st) {
    let prev = global.history.state;
    if (!prev) return false;
    if ((prev.v || null) !== st.v) return false;
    if ((prev.tab || null) !== (st.tab || null)) return false;
    let a = prev.sub ? prev.sub.kind : null;
    let b = st.sub ? st.sub.kind : null;
    return a === b;
  }

  function pushNow() {
    let st = snapshot();
    // 第三参**必须省略**：URL 保持原样（不写 hash），见文件头「URL 保持不动」。
    try { global.history.pushState(st, ''); } catch (e) { /* 沙箱/隐私模式：静默 */ }
  }

  function commit() {
    pending = false;
    if (!inited || suppress || restoring) return;
    let st = snapshot();
    if (sameAsState(st)) return;
    pushNow();
  }

  /** 同一 tick 内的多次状态变化合并成一条历史记录。
   *  `showMain()` = `_showView('mainView')` + `switchTab('supply')` 两条同步语句，
   *  不合并就会压出「tab=null」的垃圾条目。 */
  function schedule() {
    if (!inited || suppress || restoring || pending) return;
    pending = true;
    Promise.resolve().then(commit);
  }

  /* ---------------- 对外：三个状态变更入口 ---------------- */

  function onView(id) {
    if (!inited) return;
    let changed = (id !== cur.v);
    cur.v = id;
    if (changed) cur.sub = null;
    if (id !== 'mainView') cur.tab = null;
    schedule();
  }

  function onTab(tab) {
    if (!inited) return;
    cur.v = 'mainView';
    cur.tab = tab || null;
    cur.sub = null;
    schedule();
  }

  /** 进入二级详情（合同详情）：压一条 sub 条目，后退即可回到父列表。
   *  幂等 —— 同一详情反复渲染（保存后刷新）不会重复压栈。 */
  function pushSub(kind) {
    if (!inited) return;
    cur.sub = { kind: kind };
    schedule();
  }

  /** 关掉详情回列表时调用：**replace** 当前条目而不是 push ——
   *  用户是"往回走"，不该再新增一条历史；否则后退会在两个列表态之间空转。 */
  function clearSub() {
    if (!inited || !cur.sub) return;
    cur.sub = null;
    suppress = true;
    try {
      let st = snapshot();
      global.history.replaceState(st, '');
    } catch (e) { /* 忽略 */ }
    suppress = false;
  }

  /* ---------------- popstate ---------------- */

  /** 当前有没有"盖在最上层、应该被后退先关掉"的浮层。 */
  function closeTopOverlay() {
    let modal = document.querySelector('dialog#modal[open]');
    if (modal) {
      try { global.Common.closeModal(); } catch (e) { /* 模块未就绪 */ }
      return true;
    }
    let cf = document.querySelector('dialog.cf-modal[open]');
    if (cf) {
      try { global.Common.closeConfirm(); } catch (e) { /* 同上 */ }
      return true;
    }
    let pops = document.querySelectorAll('.pop');
    for (let i = 0; i < pops.length; i++) {
      let p = pops[i];
      if (p.style.display !== 'none' && p.offsetWidth > 0) {
        try { global.App.closeAllColFilterPops(); } catch (e) { /* 同上 */ }
        return true;
      }
    }
    return false;
  }

  function onPop(ev) {
    if (!inited) return;
    let st = ev.state;

    // ① 浮层优先级最高：吃掉这次后退，只关浮层（用户心智：后退先关弹窗）
    if (closeTopOverlay()) { pushNow(); return; }

    // ② 越界：历史里没有本模块的 state（外部跳转/手改 hash）⇒ 钉回哨兵，不离开应用
    if (!st || !st.v) { pushNow(); return; }

    // ③ 已经退到门户：再退就是离开应用 ⇒ 吃掉
    if (st.v === 'portalView' && cur.v === 'portalView') { pushNow(); return; }

    restore(st);
  }

  /** 按目标 state 重建界面。**忽略 sub**：详情不重建，统一落回父列表。 */
  function restore(st) {
    if (restoring) return;
    restoring = true;
    suppress = true;
    cur = { v: st.v, tab: st.tab || null, sub: null };

    let App = global.App;
    let done = function () {
      suppress = false;
      restoring = false;
      try { global.history.replaceState(snapshot(), ''); } catch (e) { /* 忽略 */ }
    };

    if (!App) { done(); return; }

    Promise.resolve()
      .then(function () {
        if (st.v === 'portalView') return App.showPortal();
        if (st.v === 'libraryView') return App.showLibrary();
        if (st.v === 'userManageView') return App.showUserManage();
        if (st.v === 'commissioningView') return App.showCommissioning();
        if (st.v === 'warehouseView') return App.showWarehouse(st.tab || undefined);
        if (st.v === 'assetView') return App.showAsset();
        if (st.v === 'materialView') return App.showMaterial();
        if (st.v === 'mainView') {
          App._showView('mainView', { fromNav: true });
          return App.switchTab(st.tab || 'supply');
        }
        return null;
      })
      .catch(function (e) { console.warn('[nav] 历史恢复失败', e); })
      .finally(done);
  }

  /* ---------------- 生命周期 ---------------- */

  /** 登录成功后调用（`app.js::enterApp`）。钉哨兵。 */
  function init() {
    if (inited) return;
    if (!bound) {
      global.addEventListener('popstate', onPop);
      bound = true;
    }

    // ⚠️ 刻意不读 hash（见文件头「URL 保持不动」）：刷新后必须仍落在门户。
    cur = { v: 'portalView', tab: null, sub: null };
    inited = true;

    try {
      global.history.replaceState(snapshot(), '');   // 顶掉登录页条目
      global.history.pushState(snapshot(), '');      // 哨兵：门户之前多一条，后退先撞它
    } catch (e) { /* 忽略 */ }
  }

  /** 登出时调用：复位内存态。
   *  ⚠️ 顺手清掉可能残留的 hash（历史版本曾写过 `#/main/...`）—— 不依赖它做路由，
   *     但不能让它继续留在地址栏里误导用户。 */
  function reset() {
    inited = false;
    pending = false;
    restoring = false;
    suppress = false;
    cur = { v: 'portalView', tab: null, sub: null };
    try {
      let clean = global.location.pathname + global.location.search;
      global.history.replaceState(null, '', clean);
    } catch (e) { /* 忽略 */ }
  }

  global.Nav = {
    init: init,
    reset: reset,
    onView: onView,
    onTab: onTab,
    pushSub: pushSub,
    clearSub: clearSub,
    /** 供页面内「返回」控件用（走浏览器后退，历史栈不增长）。 */
    back: function () { try { global.history.back(); } catch (e) { /* 忽略 */ } },
    state: function () { return snapshot(); }
  };
})(window);
