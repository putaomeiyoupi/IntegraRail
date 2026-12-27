// commissioning.js —— 调试管理板块（v2.1，2026-09-08）
// 设计见 docs/system_design_commissioning.md v2.1（双树 + 设备调试表 + 模板批量 + 冻结/解冻 + 节点级 ACL）
// 依赖 common.js（window.$ / esc / escA / api / toast / openModal / confirmOverlay / fmt / up）、
//        auth.js（hasPerm / isAdminUser / currentUser）、http.js（api / apiFile / up）
// 入口：门户卡片 → App.showCommissioning() → Commissioning.render()
// 页面：index.html #commissioningView（五个子页签：台账 devices / 模板分类 templates / 位置 locations / 统计 stats / 打印 print）
//   ⚠️ 原第四个「权限管理 acl」页签已于 2026-09-26 撤除（R-0135 ①）⇒ 迁移到「用户管理 → 资源授权 → 调试管理节点」
(function (global) {
  'use strict';

  const W = 'commissioning:write', R = 'commissioning:read', RP = 'commissioning:report';
  const S = {
    tab: 'devices',            // devices | templates | locations | stats | print
    nodes: [],                 // 可见项目树（扁平）
    cats: [],                  // 当前项目分类树
    tpls: [],                  // 模板缓存（按需加载）
    stages: [],                // v3.0 当前项目的阶段字典（模板页「调试阶段」卡 + 提交弹窗）
    sharedTpls: [],            // v2.6 共享模板库（池内模板）缓存：不属任何项目，对所有登录用户可见
    sharedSel: [],             // R-0156：共享库勾选的模板 id —— 批量复制的入参，也是勾选态的唯一真源
    projectId: null,           // 选中的项目根 id
    nodeId: null,              // 台账设备过滤：项目树节点（null=全部/根）
    catId: null,               // 台账设备过滤：分类（null=全部）
    frozen: '',                // 台账设备过滤：1/0/''
    status: '',                // 台账设备过滤：pending/passed/failed/''
    activeState: '',           // 台账设备过滤：active/inactive/''（启用停用，正交于 status）
    voidState: '',             // 台账设备过滤：registered/void/''（在册作废，2026-10-10）
    devSel: {},                // 台账勾选（relocate 用）
    // 台账设备分页（2026-10-27）：服务端分页（后端 /devices 支持 limit/offset + X-Total-Count）
    devPage: 1,
    devPs: (global.Pager ? global.Pager.size("commissioning_devices", 50) : 50),
    devTotal: 0,
    stageSumm: {},             // 台账设备列表：批量阶段摘要 {device_id: {stages:[...], no_stage_hint}}（§12.10.1 点串）
    treeQ: '',                 // 台账左树搜索词
    treeFold: {},              // 台账左树折叠态（{nodeId:true}=折叠）
    devLocs: [],               // 台账页：当前项目的位置树（扁平；位置筛选用，2026-12-16）
    devLocId: null,            // 台账页：位置筛选选点（null=不限；子树语义）
    devLocFold: {},            // 台账页：位置树折叠态
    devLocQ: '',               // 台账页：位置树搜索词
    // ⚠️ 2026-10-09：`S.users` 字段已删（它**只为**「调试人（内部账号）」下拉服务）。
    catFold: {},               // 模板页分类树折叠态
    catQ: '',                  // 模板页分类树搜索词
    catTreeH: null,            // 模板页分类树盒高 px（= 全展开自然高、封顶 520；折叠/搜索不改盒高 ⇒ 右栏不跳变）
    // 位置树（2026-12-16）：挂在项目根下的第三棵树；每项目一棵，一期不绑设备/模板
    locProjectId: null,        // 位置页选中的项目根 id（null=未选，必选后才加载）
    locs: [],                  // 当前项目位置树（扁平）
    locSel: null,              // 选中的位置节点 id
    locFold: {},               // 位置树折叠态
    locQ: '',                  // 位置树搜索词
    stats: [],                 // 统计结果缓存
    statsNodeId: null,         // 统计：项目树选点（🔴 R-0219 起**必选**，null=未选 ⇒ 不出结果；
                             //    选中即整棵子树汇总，恒传 rollup=1 ⇒ 只出该节点一行）
    statsCatId: null,          // 统计：分类树选点（🔴 R-0219 起**必选**，null=未选 ⇒ 不出结果；
                             //    子树范围筛选，驱动模板列）
    statsStatuses: [],         // 统计：勾选状态（筛选 + 分组维度）
    statsVoidKinds: ['active'],// 统计：勾选在册状态（active/inactive/void）；🔴 R-0218 默认 = ['active']
                             //    （= 后端缺省口径「仅启用」）⇒ **「启用」框默认勾上**（所见即所得），
                             //    ⚠️ 取消勾选后若一项不剩 ⇒ 勾回 active（空 = 不加条件 = 仅启用 ⇒ UI 必须与之一致）
    statsExcluded: null,      // 统计：最近一次排除量（作废/停用台数，来自 GET /stats/excluded）
    statsExcludedShown: null, // 统计：已渲染到面板的排除量（避免每次勾选都重渲面板 DOM）
    statsTpls: [],             // 统计：已勾选模板 id（跨顶级分类累积；筛选 + 分组维度）
    statsStages: [],           // 统计：已勾选阶段 id（筛选 + 分组维度；R-0161 刀 4）
    statsAllTpls: null,        // 统计：全量模板缓存（按项目失效）
    statsTplsProject: null,    // 统计：模板缓存对应的项目
    statsMetric: 'device',     // 统计口径：device=设备数量 | points=调试点位
    statsData: null,           // 最近一次统计响应（口径切换本地重渲染，免重复请求）
    statsDimsUsed: null,       // 最近一次查询实际使用的分组维度（口径切换重渲染用）
    statsNodeRollup: true,  // 统计：最近一次查询是否按「父级汇总」口径（恒 true，前端恒传 rollup=1）
                             //    ⇒ node/分类维只出选中项一行、缩进恒 0（见 statsTable 多维分支）
    statsApplied: null,        // 最近一次成功查询时的筛选快照（R-0216：「查询」按钮未应用标记用）
    statsTreeFold: {},         // 统计页项目树折叠
    statsTreeQ: '',            // 统计页项目树搜索词
    statsCatFold: {},          // 统计页分类树折叠
    statsCatQ: '',             // 统计页分类树搜索词
    statsLocs: [],             // 统计页：当前项目位置树（扁平；位置筛选/分组维，2026-12-16）
    statsLocId: null,          // 统计页：位置选点（null=不限；非空=按位置子树筛选 + 按具体位置分行）
    statsLocFold: {},          // 统计页位置树折叠
    statsLocQ: '',             // 统计页位置树搜索词
  };

  function canWrite() { return hasPerm(W); }
  function canRead() { return hasPerm(R) || hasPerm(RP) || isAdminUser(); }

  // ------------------------- 通用小工具 -------------------------
  function pill(st) {
    const m = { pending: ['warn', '待调试'], passed: ['ok', '调试完成'], failed: ['bad', '未通过'] };
    const v = m[st] || ['', st];
    return '<span class="pill ' + v[0] + '">' + esc(v[1]) + '</span>';
  }
  function frozenBadge(d) {
    if (!d.is_frozen) return '';
    const why = [];
    if (d.frozen_node) why.push('项目树：宿主节点已加子层');
    // 分类维度冻结已在 v2.3 废弃、列随迁移 0002 删除 ⇒ 冻结源只剩项目树一个。
    const t = escAttr('冻结源：' + (why.join('；') || '未知') + '（迁移到叶子节点或删子层恢复叶子可解冻）');
    return '<span class="pill bad" title="' + t + '">🔒 冻结</span>';
  }
  /** 动作小按钮。`act` = 委托层目标（点分路径），`args` = 实参数组（JSON 化进 data-args）。
   *  ⚠️ 2026-09-23（R-0043）：参数原先收的是**内联表达式字符串**
   *  （`'Commissioning.openRecord(' + d.id + ')'`）直接拼进属性 —— CSP 去掉
   *  `'unsafe-inline'` 后必整体失效，故改为「路径 + 实参数组」。 */
  function actBtn(perm, label, act, args, extra) {
    if (perm && !hasPerm(perm) && !isAdminUser()) return '';
    return '<button class="sm ghost u-m1x2" ' + (extra || '') +
      ' data-act="' + act + '" data-args="' + escAttr(JSON.stringify(args || [])) + '">' + esc(label) + '</button>';
  }
  function nameOf(nid) {
    const n = S.nodes.find(x => x.id === nid);
    return n ? n.name : ('#' + nid);
  }
  /** 节点完整路径名（用于下拉展示），如 城轨A线 / 车站A。 */
  function pathOf(nid) {
    const n = S.nodes.find(x => x.id === nid);
    if (!n) return '#' + nid;
    const chain = [n.name];
    let cur = n;
    let guard = 0;
    while (cur && cur.parent_id != null && guard < 20) {
      const p = S.nodes.find(x => x.id === cur.parent_id);
      if (!p) break;
      chain.unshift(p.name);
      cur = p;
      guard++;
    }
    return chain.join(' / ');
  }
  function roots() { return S.nodes.filter(n => n.parent_id == null).sort((a, b) => a.sort_order - b.sort_order || a.id - b.id); }
  function rootOf(nid) {
    let cur = S.nodes.find(x => x.id === nid);
    if (!cur) return null;
    let guard = 0;
    while (cur.parent_id != null && guard < 100) {
      const p = S.nodes.find(x => x.id === cur.parent_id);
      if (!p) break;
      cur = p;
      guard++;
    }
    return cur.id;
  }
  function childrenOf(pid) {
    return S.nodes.filter(n => n.parent_id === pid).sort((a, b) => a.sort_order - b.sort_order || a.id - b.id);
  }
  function leavesOfProject(rootId) {
    const out = [];
    const walk = pid => {
      const kids = childrenOf(pid);
      if (!kids.length) { if (pid !== rootId || true) out.push(pid); return; }
      kids.forEach(k => walk(k.id));
    };
    walk(rootId);
    // 若根本身无子也算叶子（空项目）
    if (!out.length) out.push(rootId);
    return out;
  }
  function catLeaves(cats) {
    const kids = {};
    cats.forEach(c => { if (c.parent_id != null) (kids[c.parent_id] = kids[c.parent_id] || []).push(c); });
    return cats.filter(c => !kids[c.id]).sort((a, b) => a.sort_order - b.sort_order || a.id - b.id);
  }
  function catPath(cid) {
    const c = S.cats.find(x => x.id === cid);
    if (!c) return '#' + cid;
    const chain = [c.name];
    let cur = c, guard = 0;
    while (cur && cur.parent_id != null && guard < 20) {
      const p = S.cats.find(x => x.id === cur.parent_id);
      if (!p) break;
      chain.unshift(p.name);
      cur = p;
      guard++;
    }
    return chain.join(' / ');
  }
  function escAttr(s) { return escA(s == null ? '' : s); }

  // ============ 树行通用（外观对齐资料库「标签管理」页：缩进 + 三角 + 圆点 + 名称 + 操作） ============
  // 缩进规范（2026-09-10 定稿，见 docs/DEV_CODING_GUIDE.md §5.5）：行一律走 `window.Tree.indent` 的 padding 缩进，不用引导线 SVG。
  /** 通用有序树行：扁平 list（元素需 id/parent_id/name，可带 sort_order）→ 折叠剪枝 + 关键字过滤
   *  （q 时显示命中节点及其祖先链，祖先强制展开）。算法已上移到 `Tree.rowsOf`（A 方案 2026-09-10）；
   *  row = { n, t, d, hasKids }（n/t 同指该节点）。 */
  function csRowsOf(list, foldMap, qRaw) {
    return window.Tree.rowsOf(list, {
      sort: (a, b) => (a.sort_order || 0) - (b.sort_order || 0) || a.id - b.id,
      folded: id => !!(foldMap || {})[id],
      q: qRaw
    });
  }
  /** 单行 HTML（与标签管理行同构）。o：{ q, sel, folded, tri, onName, nameExtra(n), flag(n), actions(n), title }。
   *  tri/onName 是暴露方法名（含对象前缀，如 'Commissioning.treeToggle'）；q 非空时隐藏折叠三角。 */
  function csRowHtml(row, o) {
    const n = row.n;
    const hasKids = row.hasKids;
    const q = (o.q || '').trim();
    const triSlot = window.Tree.tri(o.folded, hasKids && !q, o.tri, [n.id], (o.folded ? '展开' : '折叠') + '子级');
    // 名字 + 徽标整体包进一个 flex:1 容器（namewrap），撑满剩余宽度把 flag/actions 推到最右；
    // 徽标须作为 .libtag-name（overflow:hidden）的「兄弟节点」，否则会被裁切（Request 5 修复 + Request 6 回归修复）。
    const nameWrapStart = '<span class="libtag-namewrap fx1 d-flex u-aic u-g6 u-minw0">';
    // 行样式全部外置：`tall`/`wrap` 是 `.libtag-row` 的修饰符（index.css 末段），缩进走
    // `data-lvl` + `Tree.applyIndent` —— 本行原先是 5 条内联声明，为 CSP 收紧 `style-src` 而外置。
    return '<div class="libtag-row tall wrap' + (o.sel ? ' sel' : '') + '" data-tid="' + n.id + '"' +
      ' data-lvl="' + (row.d + 1) + '">' +
      triSlot +
      window.Tree.dot(hasKids, hasKids ? '分支节点' : '叶子节点') +
      nameWrapStart +
      '<span class="libtag-name u-cp" title="' + escAttr(o.title != null ? o.title : n.name) + '"' +
      ' data-act="' + o.onName + '" data-args="' + escAttr(JSON.stringify([n.id])) + '">' +
      '<span class="libtag-name-txt">' + esc(n.name) + '</span></span>' +
      (o.nameExtra ? o.nameExtra(n) : '') +
      '</span>' +
      (o.flag ? o.flag(n) : '') + (o.actions ? o.actions(n) : '') + '</div>';
  }

  // ------------------------- 装载 -------------------------
  async function loadNodes() {
    const list = await api('/commissioning/nodes');
    S.nodes = Array.isArray(list) ? list : [];
  }
  async function loadCats(projectId) {
    const list = await api('/commissioning/categories?project_id=' + projectId);
    S.cats = Array.isArray(list) ? list : [];
  }
  async function loadDevLocs(projectId) {
    try {
      const list = await api('/commissioning/locations?project_id=' + projectId);
      S.devLocs = Array.isArray(list) ? list : [];
    } catch (e) { S.devLocs = []; }
  }
  async function loadLocs(projectId) {
    const list = await api('/commissioning/locations?project_id=' + projectId);
    S.locs = Array.isArray(list) ? list : [];
  }
  async function loadTpls(catId) {
    const list = await api('/commissioning/templates' + (catId ? '?category_id=' + catId : ''));
    S.tpls = Array.isArray(list) ? list : [];
  }
  // ⚠️ 2026-10-09：`loadUsers` / `S.users` 已删除 —— 它们**只为**提交弹窗的「调试人（内部账号）」
  //   下拉服务；该下拉取消后，提交人由**服务端**从登录账号取，前端不再需要用户全量列表。
  //   （顺带去掉一次只在 admin 侧发的 `/users` 请求。）

  // ================= 顶层渲染 =================
  function render() {
    if (!canRead()) { toast('无调试管理查看权限'); return; }
    const adm = isAdminUser();
    $('#commissioningView').classList.remove('hidden');
    const tabs = [
      ['devices', '调试台账', true],
      ['templates', '模板与分类', true],
      ['locations', '位置', true],
      ['stats', '统计报表', hasPerm(RP) || adm],
      // 打印：放在统计报表右侧（使用者 2026-10-19 定）。页签本身不额外设码 ——
      // 记录打印只需 read；报告在模块内按 commissioning:report 禁用「调试报告」。
      ['print', '打印', true],
    ];
    $('#cs_tabs').innerHTML = tabs.map(t =>
      '<button class="tab' + (S.tab === t[0] ? ' active' : '') + (t[2] ? '' : ' hidden') + '"' +
      ' data-tab="' + t[0] + '"' +
      ' id="cs_tab_' + t[0] + '" data-act="Commissioning.setTab" data-args="[&quot;' + t[0] + '&quot;]">' + t[1] + '</button>'
    ).join('');
    // F3-03 根因：把首次渲染 promise 返回出去，让 showCommissioning 能 await ——
    //   否则 `app.js::showCommissioning()` 返回时 renderDevices 仍在飞，紧随其后的
    //   `setTab('print')`（如资产页「打印此件调试记录」）会被晚到的台账渲染覆盖 → 打印页永不出现。
    return switchTab(S.tab);
  }
  async function switchTab(tab) {
    S.tab = tab;
    document.querySelectorAll('#cs_tabs .tab').forEach(x => x.classList.toggle('active', x.dataset && x.dataset.tab === tab));
    const main = $('#cs_main');
    if (!main) return;
    if (tab === 'devices') return renderDevices(main);
    if (tab === 'templates') return renderTemplates(main);
    if (tab === 'locations') return renderLocations(main);
    if (tab === 'stats') return renderStats(main);
    if (tab === 'print') {
      // 打印模块按需加载（不进首屏包）。失败必须**可见提示**，不能白屏。
      return (async () => {
        main.innerHTML = '<div class="muted u-p20">正在加载打印模块…</div>';
        try {
          await global.lazyLoad('/ui/js/commissioning_print.js');
        } catch (e) {
          main.innerHTML = '<p class="err">打印模块加载失败，请刷新页面后重试。</p>';
          return;
        }
        if (global.CPrint) return global.CPrint.render();
        main.innerHTML = '<p class="err">打印模块未就绪（CPrint 未注册）。</p>';
      })();
    }
  }
  function setTab(tab) {
    // 使 #cs_tabs 按钮的 dataset 同步（由 render 用 id 重建，dataset 自动带上）
    const btn = document.getElementById('cs_tab_' + tab);
    if (btn) btn.setAttribute('data-tab', tab);
    switchTab(tab);
    syncTabCurrent();   // R-0288：switchTab 内部先同步 active 类，这里统一补 aria-current
  }

  // ================= 调试台账（文件浏览式：左树 + 右列表） =================
  async function renderDevices(main) {
    try { await loadNodes(); } catch (e) { main.innerHTML = '<p class="err">' + esc(e.message) + '</p>'; return; }
    const roots_ = roots();
    if (!roots_.length) {
      // 无任何项目：空态引导
      main.innerHTML =
        '<div class="d-flex u-g8 u-aic u-fww u-mb8">' +
        '<span class="sec-title u-m0">调试台账</span>' +
        '<span class="fx1"></span>' +
        (canWrite() ? '<button class="sm" data-act="Commissioning.openNodeModal" data-args="[null]">＋ 新建项目</button>' : '') +
        '</div>' +
        '<div class="card muted u-para u-p20">尚无项目。新建项目后，项目/节点将以树形展示在左侧，点节点名即可按子树筛选台账；' +
        '圆点 ● = 叶子（可挂设备）、○ = 分支节点。</div>';
      return;
    }
    if (!S.projectId || !S.nodes.some(n => n.id === S.projectId)) S.projectId = roots_[0].id;
    if (S.nodeId != null && !S.nodes.some(n => n.id === S.nodeId)) S.nodeId = null;   // 失效节点归零
    const proj = S.nodes.find(x => x.id === S.projectId) || roots_[0];
    if (proj) S.projectId = proj.id;
    await ensureCats();
    await loadDevLocs(S.projectId);
    if (S.devLocId != null && !S.devLocs.some(l => l.id === S.devLocId)) S.devLocId = null;

    // 🔴 2026-10-10：下面整块 `main.innerHTML` 会**销毁并重建** `#cs_tree`（新元素）⇒
    //    滚动位置归零。切项目（`treePick` 的 `switchProj` 分支）、切页签、点"刷新"都会走这里
    //    ⇒ 这是"点节点后滚动条跳回顶部"的**另一半根因**（另一半在 `renderTreeNodeRows`）。
    //    修法：innerHTML **之前**记住旧 `#cs_tree` 的 scrollTop，之后写回**新**元素。
    //    ⚠️ 仍**不做 scrollIntoView**：光标停在哪一行，滚动就不能动哪一行（用户 2026-10-10 指正）。
    const _oldTree = document.querySelector('#cs_tree');
    const _keepTreeTop = _oldTree ? _oldTree.scrollTop : null;

    main.innerHTML =
      // ===== 上半部：左右两栏（项目树 | 系统分类树）=====
      '<div class="d-flex u-g12 u-aifs u-mt4">' +
      // —— 左：项目/节点树 ——
      '<div class="lb-col-tree u-col1">' +
      '<div class="d-flex u-g8 u-aic u-fww u-mb8">' +
      '<b class="u-fs14">项目 / 节点</b>' +
      '<span class="fx1"></span>' +
      '<button class="ghost sm" data-act="Commissioning.treeFoldAll" data-args="[false]" title="展开全部子节点">全部展开</button>' +
      '<button class="ghost sm" data-act="Commissioning.treeFoldAll" data-args="[true]" title="折叠全部子节点">全部折叠</button>' +
      (canWrite() ? '<button class="ghost sm" data-act="Commissioning.openNodeModal" data-args="[null]" title="新建项目（树根）">＋ 新建项目</button>' : '') +
      '</div>' +
      '<input type="search" id="cs_tree_q" class="libtag-q u-w100" placeholder="搜索节点…"' +
      ' data-act="Commissioning.treeSearch" data-ev="input" data-args="[&quot;$value&quot;]" value="' + escAttr(S.treeQ) + '">' +
      '<div id="cs_tree" class="u-mt6 u-oa u-treepane"></div>' +
      '<div class="muted u-fs11 u-mt6">点节点名 = 按该子树筛选（含子层）。' +
      (canWrite() ? '「＋子 / 改名 / 删」维护树结构。' : '') + '</div>' +
      '</div>' +
      // —— 中：系统分类树（树形选择筛选设备）——
      devCatTreeHtml() +
      // —— 右：位置树（树形选择筛选设备，2026-12-16）——
      devLocTreeHtml() +
      '</div>' +
      // ===== 下半部：设备列表（由上面三棵树筛选）=====
      '<div class="u-mt14">' +
      '<div class="d-flex u-g8 u-aic u-fww u-mb8">' +
      '<span class="sec-title u-m0">调试台账 · 设备列表</span>' +
      '<span class="muted u-fs12" id="cs_scope_label">' + esc(scopeLabel()) + '</span>' +
      '<span class="fx1"></span>' +
      (canWrite() ? '<button class="sm" data-act="Commissioning.openBatch">批量生成设备</button>' : '') +
      (canWrite() ? '<button class="sm ghost" data-act="Commissioning.openManual">手工建档</button>' : '') +
      (canWrite() ? '<button class="sm ghost" id="cs_relocate_btn" data-act="Commissioning.openRelocate">冻结迁移…</button>' : '') +
      '<button class="sm ghost" data-act="Commissioning.refreshDevices">刷新</button>' +
      '</div>' +
      filterBarHtml() +
      '<div id="cs_dev_list"></div>' +
      '</div>';
    renderTreeNodeRows();
    // 🔴 把 innerHTML 之前记下的 scrollTop 写回**新**建的 `#cs_tree`（见上面的说明）。
    //    放在 `renderTreeNodeRows()` 之后：它内部会重写 `#cs_tree` 的 innerHTML，
    //    写回必须晚于它，否则又会被重渲染清掉。
    if (_keepTreeTop != null) {
      const t = document.querySelector('#cs_tree');
      if (t) t.scrollTop = _keepTreeTop;
    }
    renderDevCatTree();
    renderDevLocTree();
    // 三棵树盒高一次测到位（= 全展开高度）⇒ 之后折叠/展开/搜索只换盒内行、不改盒高
    // ⇒ 左卡片不随树高塌/涨，整行（含右栏）与下方设备列表不跳变（见 fixTreeBoxHeight）。
    projTreeFixHeight();
    devCatTreeFixHeight();
    devLocTreeFixHeight();
    await refreshDevices();
  }

  /** 列表刷新时同步「范围说明 + 筛选栏（chip/下拉）」——否则选树后 chip 与范围文字滞留旧值。 */
  function refreshDevFilterMeta() {
    const sc = document.getElementById('cs_scope_label');
    if (sc) sc.textContent = scopeLabel();
    const fb = document.getElementById('cs_filter_bar');
    if (fb) fb.outerHTML = filterBarHtml();
  }
  /** 右栏标题旁的当前筛选范围说明。 */
  function scopeLabel() {
    const parts = [];
    if (S.nodeId != null) {
      const n = S.nodes.find(x => x.id === S.nodeId);
      parts.push(n ? '节点：' + pathOf(n.id) + '（含子层）' : '节点 #' + S.nodeId);
    } else {
      const p = S.nodes.find(x => x.id === S.projectId);
      parts.push(p ? '项目：' + p.name + '（全部节点）' : '');
    }
    if (S.catId != null) {
      const c = S.cats.find(x => x.id === S.catId);
      parts.push('分类：' + (c ? catPath(c.id) : ('#' + S.catId)));
    } else {
      parts.push('全部分类');
    }
    if (S.devLocId != null) {
      const l = S.devLocs.find(x => x.id === S.devLocId);
      parts.push('位置：' + (l ? _locPickPath(S.devLocs, l.id) : ('#' + S.devLocId)) + '（含子层）');
    }
    return parts.filter(Boolean).join(' · ');
  }

  function filterBarHtml() {
    const catChip = S.catId != null
      ? '<span class="pill clearable" ' +
        'title="清除分类筛选" data-act="Commissioning.devCatClear">分类：' + esc(catPath(S.catId)) + ' ✕</span>'
      : '';
    const locChip = S.devLocId != null
      ? '<span class="pill clearable" ' +
        'title="清除位置筛选" data-act="Commissioning.devLocClear">位置：' + esc(_locPickPath(S.devLocs, S.devLocId)) + ' ✕</span>'
      : '';
    return '<div class="d-flex u-g8 u-aic u-fww u-mb8" id="cs_filter_bar">' +
      // 左：分类 chip + 状态筛选
      // 🔴 2026-10-10：四个下拉统一加 `u-wauto u-fx0a`（按内容宽度 + 不参与 flex 收缩）。
      //    根因：全局 `input,select{width:100%}`（index.css:183）在 flex 行里**默认会被压窄**
      //    ⇒ 选项文字被裁（使用者截图：「启用停用：全」/「在册作废：全」，尾部「部」看不见）。
      //    `u-wauto`(width:auto) + `u-fx0a`(flex:0 0 auto) 两者缺一不可：只给 width:auto 仍会被
      //    flex 收缩压回去，只给 flex:0 0 auto 则 width:100% 仍让基线取满宽。
      '<div class="d-flex u-g8 u-aic">' + catChip + locChip +
      '<select class="u-wauto u-fx0a" name="cs_status" aria-label="调试状态" data-act="Commissioning.setStatus" data-ev="change" data-args="[&quot;$value&quot;]">' +
      '<option value="">全部状态</option>' +
      '<option value="pending"' + (S.status === 'pending' ? ' selected' : '') + '>待调试</option>' +
      '<option value="passed"' + (S.status === 'passed' ? ' selected' : '') + '>调试完成</option>' +
      '<option value="failed"' + (S.status === 'failed' ? ' selected' : '') + '>未通过</option>' +
      '</select>' +
      // 🔴 2026-10-10：「停用/启用」与「在册/作废」是**两个正交维度**，各一个下拉。
      // ⚠️ 刻意分成两个框而非合成三态下拉：作废与调试进度（全部状态）也是正交的，
      //    合成一个多维下拉会出现 3×3=9 种组合的组合爆炸，且每加一维就要重做整个控件。
      // ⚠️ 前缀文案缩短（「启用停用：」→「启停：」）——三个下拉并排，宽度预算有限；
      //    完整含义放 `title`（悬停可见）。
      '<select class="u-wauto u-fx0a" name="cs_active" aria-label="启用状态" data-act="Commissioning.setActiveState" data-ev="change" data-args="[&quot;$value&quot;]"' +
      ' title="启用 = 正常使用中；停用 = 暂时不用（统计口径默认不含停用）">' +
      '<option value="">启停：全部</option>' +
      '<option value="active"' + (S.activeState === 'active' ? ' selected' : '') + '>启用</option>' +
      '<option value="inactive"' + (S.activeState === 'inactive' ? ' selected' : '') + '>停用</option>' +
      '</select>' +
      '<select class="u-wauto u-fx0a" name="cs_void" aria-label="作废状态" data-act="Commissioning.setVoidState" data-ev="change" data-args="[&quot;$value&quot;]"' +
      ' title="在册 = 正常计入；作废 = 从台账划掉（不参与任何统计口径，历史记录仍完整保留）">' +
      '<option value="">在册：全部</option>' +
      '<option value="registered"' + (S.voidState === 'registered' ? ' selected' : '') + '>在册</option>' +
      '<option value="void"' + (S.voidState === 'void' ? ' selected' : '') + '>作废</option>' +
      '</select></div>' +
      '<span class="fx1"></span>' +   // 推右侧
      // 右：冻结筛选
      '<div class="d-flex u-g8 u-aic">' +
      '<select class="u-wauto u-fx0a" name="cs_frozen" aria-label="冻结状态" data-act="Commissioning.setFrozen" data-ev="change" data-args="[&quot;$value&quot;]">' +
      '<option value="">冻结：全部</option>' +
      '<option value="0"' + (S.frozen === '0' ? ' selected' : '') + '>未冻结</option>' +
      '<option value="1"' + (S.frozen === '1' ? ' selected' : '') + '>仅冻结</option>' +
      '</select>' +
      '<span class="muted u-fs12">🔒 冻结 = 项目树宿主节点已加子层（其直接设备冻结，迁移到叶子节点解冻）</span></div>' +
      '</div>';
  }

  // ---- 台账左树：渲染 / 折叠 / 搜索 / 点选 ----
  /** 树行 HTML（foldMap/qRaw 缺省 = 当前态）——离屏探针取「全展开、无搜索」行实测盒高用（见 fixTreeBoxHeight）。 */
  function buildTreeNodeRows(foldMap, qRaw) {
    const fold = foldMap || S.treeFold;
    const q = ((qRaw == null ? S.treeQ : qRaw) || '').trim();
    return csRowsOf(S.nodes, fold, q).map(row => {
      const n = row.n;
      const isRoot = n.parent_id == null;
      const isSel = (n.id === S.nodeId) || (S.nodeId == null && isRoot && n.id === S.projectId);
      const frozen = (n.frozen_device_count || 0) > 0
        ? ' <span class="muted" title="该节点下直接设备 ' + n.frozen_device_count + ' 台已冻结（宿主加子层；分类树加子层不冻结设备）">🔒' + n.frozen_device_count + '</span>' : '';
      return csRowHtml(row, {
        q: q, sel: isSel, folded: !!fold[n.id],
        tri: 'Commissioning.treeToggle', onName: 'Commissioning.treePick',
        title: pathOf(n.id),
        nameExtra: n => frozen,
        flag: n => isRoot ? '<span class="libtag-flag">项目</span>' : '',
        actions: n => canWrite()
          ? '<button class="ghost sm u-p2x8" title="在「' + escAttr(n.name) + '」下新建子节点" data-act="Commissioning.openNodeModal" data-args="' + escA(JSON.stringify([n.id])) + '">＋子</button>' +
            '<button class="ghost sm u-p2x8" title="改名 / 编辑节点" data-act="Commissioning.openNodeEdit" data-args="' + escA(JSON.stringify([n.id])) + '">改名</button>' +
            '<button class="ghost sm u-p2x8" title="删除（仅无子节点且无设备可删）" data-act="Commissioning.deleteNode" data-args="' + escA(JSON.stringify([n.id])) + '">删</button>'
          : '',
      });
    }).join('') || '<div class="muted u-p12">' + (q ? '无匹配节点' : '（当前树已全部折叠）') + '</div>';
  }
  function renderTreeNodeRows() {
    const tree = $('#cs_tree'); if (!tree) return;
    // 🔴 2026-10-10：重渲染（`rowsInto` ⇒ `innerHTML`）会把滚动容器的 scrollTop
    //    **重置为 0** ⇒ 点节点名选中后，刚点的那一行被顶出视野（用户反馈"选中后滚到顶端、
    //    选中的节点消失在窗口中"）。
    //
    //    修法就是**把滚动位置原样恢复，让它一动不动**。
    //    ⚠️ 刻意**不做 `scrollIntoView`**（哪怕选中行不在视口内）：用户是用鼠标点某一行、
    //       光标就停在那儿；一旦滚动把内容挪走，**光标下面的行就换成了另一条** ⇒ 紧接着的
    //       任何点击都会误操作到别的节点（用户 2026-10-10 明确指正："不让滚动条动不就好了，
    //       为什么一定要把选中项挪到视口中部"）。
    //       ⇒ "让选中项可见"是次要目标，"光标下的内容不变"才是首要目标。
    //
    //    在**改 innerHTML 之前**就地取值（浏览器正是在赋值那一刻把 scrollTop 清零），
    //    不用"外部备忘槽 + 每个调用点记得存"那种写法 —— 后者漏一个调用点就失效。
    const keepTop = tree.scrollTop;
    window.Tree.rowsInto(tree, buildTreeNodeRows());
    tree.scrollTop = keepTop;                // 原样写回（见函数开头的说明：为何不做 scrollIntoView）
  }

  function treeToggle(nid) {
    if (S.treeFold[nid]) delete S.treeFold[nid]; else S.treeFold[nid] = true;
    renderTreeNodeRows();
  }
  /** 全部展开(collapse=false)/全部折叠(collapse=true)。 */
  function treeFoldAll(collapse) {
    S.nodes.forEach(n => { if (childrenOf(n.id).length) { if (collapse) S.treeFold[n.id] = true; else delete S.treeFold[n.id]; } });
    renderTreeNodeRows();
  }
  function treeSearch(v) {
    S.treeQ = (v || '').trim();
    renderTreeNodeRows();
  }
  /**
   * 台账页项目树（#cs_tree）盒高 = 「全部展开」后的自然高（封顶 34vh 同 `.u-treepane`、
   * 下限 160 同 min-height）⇒「全部折叠/全部展开」不再让左卡片随树高塌/涨、整行内容跳变
   * （2026-10-20 用户报，与模板页分类树同一病灶同一修法，见 fixTreeBoxHeight）。
   * 只在 renderDevices 整页重渲时测（节点增改删/切项目/切页签都走它）。
   */
  function projTreeFixHeight() {
    const el = $('#cs_tree'); if (!el) return;
    fixTreeBoxHeight(el, buildTreeNodeRows({}, ''), Math.round(window.innerHeight * 0.34), 160);
  }
  /** 点节点名 → 以该节点为筛选根（含子层）；点到项目根 = 该整项目。跨项目时切换分类缓存。 */
  async function treePick(nid) {
    const n = S.nodes.find(x => x.id === nid); if (!n) return;
    const root = rootOf(nid);
    const switchProj = root !== S.projectId;
    S.projectId = root;
    S.nodeId = isRootNode(n) ? null : nid;
    S.devSel = {};
    S.devPage = 1; // 切节点 = 换数据集，页码必须回第 1 页
    if (switchProj) {
      S.catId = null; S.cats = [];
      S.devLocId = null; S.devLocs = []; S.devLocFold = {}; S.devLocQ = '';
      await renderDevices($('#cs_main'));
    }
    else { renderTreeNodeRows(); await refreshDevices(); }
  }
  function isRootNode(n) { return n.parent_id == null; }

  async function setCat(v) { S.catId = v ? +v : null; S.devSel = {}; S.devPage = 1; await refreshDevices(); }
  async function setFrozen(v) { S.frozen = v; S.devPage = 1; await refreshDevices(); }
  async function setStatus(v) { S.status = v || ''; S.devSel = {}; S.devPage = 1; await refreshDevices(); }
  // 🔴 2026-10-10：停用位 / 在册位两个正交筛选（各自独立，互不影响）。
  async function setActiveState(v) { S.activeState = v || ''; S.devSel = {}; S.devPage = 1; await refreshDevices(); }
  async function setVoidState(v) { S.voidState = v || ''; S.devSel = {}; S.devPage = 1; await refreshDevices(); }

  async function refreshDevices() {
    const el = $('#cs_dev_list'); if (!el) return;
    el.innerHTML = '<div class="muted">加载中…</div>';
    const q = [];
    if (S.nodeId != null) q.push('node_id=' + S.nodeId + '&include_subtree=true');
    else if (S.projectId) q.push('node_id=' + S.projectId + '&include_subtree=true');
    if (S.catId) q.push('category_id=' + S.catId);
    if (S.devLocId != null) q.push('location_id=' + S.devLocId);   // 位置子树筛选（2026-12-16）
    if (S.frozen !== '') q.push('frozen=' + S.frozen);
    if (S.status) q.push('status=' + S.status);
    // 🔴 2026-10-10：两个正交筛选进查询串（列表与点串共用 ⇒ 天然对齐）。
    if (S.activeState) q.push('active_state=' + S.activeState);
    if (S.voidState) q.push('void_state=' + S.voidState);
    // 分页（2026-10-27）：原不传 limit ⇒ 后端默认 200 台，超出的设备**静默消失**且无任何提示。
    // 🔴 R-0357（2026-12-11）：原先把 limit/offset **拼进查询串**再调 `apiPage(path)` 且不传 opts，
    //    而 `apiPage` 内部会**无条件再追加** `limit=50&offset=0` ⇒ 同一参数出现两次，
    //    后端取**后者** ⇒ 列表恒为第 1 页 / 每页 50 条，翻页与改每页条数全部失效。
    //    现在分页只走 `apiPage` 的 opts（唯一来源）；点串是裸 `api`，没有 opts 机制，
    //    故显式带上**同一组** limit/offset，保持两请求结果集逐台对齐。
    const limit = S.devPs;
    const offset = Pager.offset(S.devPage, S.devPs);
    const qs = q.join('&');
    const pgQs = 'limit=' + limit + '&offset=' + offset;
    try {
      // ⚠️ 两次请求用**同一组过滤 + 同一组分页** ⇒ 列表与点串的设备集合必然对齐。
      // 点串失败**不阻断**列表（catch 后置 null ⇒ 点串位显示占位），列表是主功能。
      const [pageRet, summ] = await Promise.all([
        apiPage('/commissioning/devices?' + qs, { limit: limit, offset: offset }),
        api('/commissioning/devices/stage-summary?' + qs + (qs ? '&' : '') + pgQs).catch(() => null),
      ]);
      // 删除/迁移后页码越界：夹回末页再取一次（必然收敛）
      const lastPage = Pager.pages(pageRet.total, S.devPs);
      if (S.devPage > lastPage) { S.devPage = lastPage; return refreshDevices(); }
      S.devs = pageRet.rows;
      S.devTotal = pageRet.total;
      S.stageSumm = {};
      (Array.isArray(summ) ? summ : []).forEach(it => { S.stageSumm[it.device_id] = it; });
      renderDevTable(el);
      refreshDevFilterMeta();   // 范围说明 + 分类/位置 chip 同步（2026-12-16）
      // R-0351：列表刷新后同步「冻结迁移…」按钮的台数与禁用态。
      // ⚠️ 刻意不 await：计数是旁路信息，不能拖慢列表首屏；它自带 catch，不会冒泡。
      syncRelocateBtn();
    } catch (e) {
      el.innerHTML = '<p class="err">' + esc(e.message) + '</p>';
    }
  }

  /** 台账「实物码」列（§7.4）：显**当前在装件**的码 / 「外部」/「未装」三态。
   *
   *  ⚠️ 三态判据来自后端 `asset_summary`（`device_asset_id` 侧单一真源），前端不自己推：
   *     有码 = 当前件；无码 + `asset_external` = 「外部」（非我方采购）；两者都无 = 「未装」。
   *  ⚠️ 跳码详情要 `warehouse:read`：无该权限时**只显示文本、不给链接**（不造 403）。
   *  ⚠️ `segment_count > 1` 才加「第 N 件」小标 —— 未换装过的设备加这个只会是噪音。 */
  function _assetCell(d) {
    const s = d.asset_summary || null;
    if (!s || !s.asset_code) {
      return '<span class="muted">' + (d.asset_external ? '外部' : '未装') + '</span>';
    }
    const canReadAsset = hasPerm('warehouse:read') || isAdminUser();
    const code = esc(s.asset_code);
    return (canReadAsset
      // ⚠️ 走本地包装而不是 `Asset.openAsset`：asset.js 是**懒加载**的，
      //    从调试页首次点击时 `window.Asset` 还不存在 ⇒ data-act 会被委托层判成
      //    「目标不存在」而静默失败（仓库页跳转踩过同一个坑）。
      ? '<button class="sm ghost" data-act="Commissioning.openAssetDetail" data-args="' +
        escAttr(JSON.stringify([s.asset_id])) + '">' + code + '</button>'
      : '<span>' + code + '</span>') +
      (s.segment_count > 1
        ? ' <span class="pill" title="该设备装过 ' + s.segment_count + ' 件">第 ' + s.segment_seq + ' 件</span>' : '') +
      (s.material_name ? '<div class="muted u-fs11">' + esc(s.material_name) + '</div>' : '');
  }

  function renderDevTable(el) {
    const devs = S.devs || [];
    if (!devs.length) { el.innerHTML = '<div class="muted u-para">当前筛选下没有设备。</div>'; return; }
    const rows = devs.map(d => {
      // 🔴 2026-10-10：**作废设备一律不给「调试」**（后端也会 400 拒）——
      //    前端不给按钮是为了让人不必靠报错才知道「这台被作废了」。
      const canDebug = canWrite() && !d.is_frozen && d.is_active && !d.is_void && d.status !== 'passed';
      const acts = [];
      if (canDebug) acts.push(actBtn('', '调试', 'Commissioning.openRecord', [d.id]));
      acts.push(actBtn('', '记录', 'Commissioning.openRecords', [d.id]));
      if (canWrite() && d.is_frozen) acts.push(actBtn('', '迁移', 'Commissioning.openRelocateOne', [d.id]));
      if (canWrite() && !d.is_frozen && d.status === 'passed') acts.push(actBtn('', '重开调试', 'Commissioning.reopen', [d.id]));
      // 🔴 2026-10-10：已作废设备**不给编辑** —— 它已被「划掉」，却还能改名改备注
      //    会产生「作废但看着是活的」这种自相矛盾状态。
      if (canWrite() && !d.is_frozen && !d.is_void) acts.push(actBtn('', '编辑', 'Commissioning.openDeviceEdit', [d.id]));
      // 作废 / 恢复在册：两个按钮**互斥**（按当前态二选一），权限同样受 canWrite 约束。
      if (canWrite() && !d.is_void) {
        acts.push(actBtn('', '作废', 'Commissioning.openVoidDialog', [d.id],
          'title="从台账划掉：不参与任何统计口径，历史记录完整保留；作废后启停不可用"'));
      } else if (canWrite() && d.is_void) {
        acts.push(actBtn('', '恢复在册', 'Commissioning.openUnvoidDialog', [d.id],
          'title="重新放回台账（恢复后为停用，需再明确启用一次）"'));
      }
      // 🔴 2026-10-10 判据订正：原为 `d.status === 'pending'` ⇒ 有三处不对：
      //   ① **真源错位**：后端 `delete_device` 拦的是「有没有调试记录」，前端却拿 `status`
      //      （由记录**推导**出来的汇总位）判 ⇒ 两个真源。今天恰好等价纯属巧合：
      //      「重开调试」把阶段状态由 passed 改回 pending 后，`_recompute_device_status`
      //      返回 pending 而记录仍在 ⇒ 按钮出现、点击被后端 400 拒（契约漂移）。
      //      ⇒ 改判 `record_count`（后端批量 group-by 填充，与后端同源）。
      //   ② **冻结漏网**：`title` 明写「冻结设备若无记录亦可删」，但代码没排除 `is_frozen`
      //      ⇒ 冻结设备出现「**不能编辑、却能删**」的反常组合。设计的出路口是「迁移」。
      //   ③ **无解释**：隐藏即无按钮，使用者看不出为什么没按钮（尤其 24 台设备处于冻结）。
      // ⚠️ `record_count` 缺字段时按 0 判（从宽）：宁可放过、让后端 400 兜底，
      //    也不能因读侧没填而把「本可删」误锁死。
      const noRec = (d.record_count || 0) === 0;
      if (canWrite() && !d.is_frozen && noRec) acts.push(actBtn('', '删除', 'Commissioning.deleteDevice', [d.id], 'title="删除（无调试记录才可删；冻结设备请先「迁移」解冻）"'));
      return '<tr>' +
        '<td>' + esc(d.code) + '</td>' +
        '<td>' + esc(d.name || '') + (d.model ? '<div class="muted">' + esc(d.model) + '</div>' : '') + '</td>' +
        '<td>' + esc(d.serial_no || '') + '</td>' +
        '<td>' + _assetCell(d) + '</td>' +
        '<td>' + esc(pathOf(d.project_node_id)) + '</td>' +
        '<td>' + esc(catPath(d.category_id)) + '</td>' +
        '<td>' + esc(d.template_name || '') + '</td>' +
        '<td>' + esc(d.install_location || '') + '</td>' +
        '<td><div class="cs-status">' + pill(d.status) + frozenBadge(d) + (d.is_active ? '' : '<span class="pill">停用</span>') +
        // 🔴 2026-10-10：作废标**放在停用标之前** —— 已作废设备恒为停用（不变式），
        //    两个标并列会让人以为是两个独立状态；作废是更本质的那个，先显示。
        //    作废原因进 `title`（一行放不下全文）。
        (d.is_void ? '<span class="pill bad" title="' +
          escAttr('作废原因：' + (d.void_reason || '（未填写）') + '（作废于 ' +
            global.fmtDt(d.voided_at) + '）') +
          '">作废</span>' : '') +
        // 🔴 2026-10-10：不可删时给出**原因**，别让「按钮不见了」无从排查
        //    （判据与上面删除按钮同一份，见该处注释：真源 = record_count）。
        //    优先级：作废 > 冻结 > 有记录（作废最本质，先看它）。
        (d.is_void ? '<div class="muted u-fs11">不参与统计；「恢复在册」后可再启用</div>'
          : (d.is_frozen ? '<div class="muted u-fs11">不可删：已冻结，请先「迁移」</div>'
              : ((d.record_count || 0) > 0
                  ? '<div class="muted u-fs11">不可删：已有 ' + d.record_count + ' 条调试记录</div>' : ''))) +
        '</div></td>' +
        _stageDotsHtml(d.id) +
        '<td>' + acts.join('') + '</td></tr>';
    }).join('');
    // ⚠️ 阶段进度列用 `<colgroup>` **写死列宽**（§12.12 B8 / R-0159 判据）：
    //    点串宽度只由「阶段数 × 点距」决定，**不因阶段名长短**或状态文字多少变化
    //    ⇒ 表格横向不因内容重排（与详情页 `.cs-stage-blk` 固定宽同族手法）。
    el.innerHTML = '<div class="tbl-scroll"><table class="tbl">' +
      '<colgroup>' +
      '<col class="cs-cg-code"><col class="cs-cg-name"><col><col><col><col><col><col><col>' +
      '<col class="cs-cg-stage"><col class="cs-cg-act"></colgroup>' +
      '<thead><tr><th>编号</th><th>名称/型号</th><th>序列号</th><th>实物码</th><th>项目节点</th><th>系统分类</th><th>模板</th><th>安装位置</th><th>状态</th><th>阶段进度</th><th class="u-minw210">操作</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></div>' +
      '<div class="muted u-para">共 ' + (S.devTotal || devs.length) + ' 台' +
        (S.devTotal > devs.length ? '（本页 ' + devs.length + ' 台）' : '') +
        '。冻结设备（🔒）不可直接调试，请用「迁移」换到叶子节点后自动解冻。仅无调试记录的设备可删除（有记录请停用）。</div>' +
      '<div class="muted u-para u-fs11">阶段进度：每点 = 一个阶段；绿=已完成 · 黄=进行中/待前置 · 灰=可调试 · 空心=该设备不调此阶段 · 斜纹=已停用。悬停看点名与状态。</div>' +
      '<div id="cs_dev_pager"></div>';
    Pager.render($('#cs_dev_pager'), {
      page: S.devPage,
      pageSize: S.devPs,
      total: S.devTotal,
      storageKey: 'commissioning_devices',
      onChange: function (v) { S.devPage = v.page; S.devPs = v.pageSize; refreshDevices(); },
    });
  }

  /** 阶段进度点串（列表页紧凑形态，§12.10.1）。
   *
   *  ⚠️ 数据源 = `GET /commissioning/devices/stage-summary`（批量、一次拉全）——
   *     与详情页进度条走**同一个后端派生函数** ⇒ 不可能两套口径。
   *  ⚠️ 点串**只画点**（不写阶段名）：列表行高受限，名字放 `title` 悬停看。
   *     超出 `MAX_DOTS` 个阶段时折叠为「+N」，避免阶段很多的项目把列撑爆。 */
  let MAX_DOTS = 6;
  function _stageDotsHtml(devId) {
    const it = S.stageSumm && S.stageSumm[devId];
    if (!it) return '<td><span class="muted">—</span></td>';
    if (it.no_stage_hint || !(it.stages || []).length) {
      return '<td><span class="muted" title="该设备暂无阶段可调试（各启用阶段都无调试项）">—</span></td>';
    }
    // ⚠️ 六态 → 点样式（与详情页 `_stageBarHtml` 的 stMap **同族配色**，但点串只取色不含文案）：
    //    绿=通过、黄=进行中/待前置、灰=可调试、空=不调此项、斜纹=已停用。
    const stMap = { passed: 'ok', failed: 'warn', blocked: 'warn', ready: '', in_progress: 'warn', skipped: 'off' };
    const all = it.stages;
    const shown = all.length > MAX_DOTS ? all.slice(0, MAX_DOTS) : all;
    const dots = shown.map(s => {
      const cls = 'cs-dot ' + (stMap[s.state] || '') + (s.needed ? '' : ' cs-dot-na');
      const label = s.name + '：' + _stageStateLabel(s.state);
      return '<span class="' + cls + '" title="' + escAttr(label) + '"></span>';
    }).join('');
    const more = all.length > MAX_DOTS
      ? '<span class="cs-dot-more" title="' + escAttr(all.slice(MAX_DOTS).map(s => s.name + '：' + _stageStateLabel(s.state)).join('；')) + '">+' + (all.length - MAX_DOTS) + '</span>'
      : '';
    return '<td><div class="cs-dots">' + dots + more + '</div></td>';
  }

  /** 六态 → 中文（与详情页 `_stageBarHtml` 的 stMap 文案一致，勿各自发明）。 */
  function _stageStateLabel(state) {
    return { passed: '已完成', failed: '进行中', blocked: '待前置', ready: '可调试',
      in_progress: '进行中', skipped: '已停用' }[state] || state;
  }

  // ---- 台账：节点 CRUD ----
  async function openNodeModal(parentId) {
    // R-0291 P3-B / R-0337：合同只由**树根**承载；子节点一律继承根，不再让用户选。
    //   下拉走专用端点，避免要求调试岗位具备 supply:read。
    let contractField = '<label>所属供货合同</label><div class="muted">随根项目，无需选择</div>';
    if (parentId == null) {
      let contracts = [];
      try { contracts = await api('/commissioning/contract-options'); } catch (e) { contracts = []; }
      const copts = contracts.map(c =>
        '<option value="' + c.id + '">' + esc(c.contract_no || '') + ' · ' + esc(c.customer_name || '') + '</option>'
      ).join('');
      contractField = '<label>所属供货合同（可空）</label><select id="cs_n_contract"><option value="">（无合同 / 内部项目）</option>' + copts + '</select>';
    }
    openModal('<h3>' + (parentId ? '在「' + esc(pathOf(parentId)) + '」下新建节点' : '新建项目（项目树根）') + '</h3>' +
      contractField +
      '<label>节点名称</label><input id="cs_n_name" placeholder="如：车站C / 综合监控系统" />' +
      '<div class="grid cols-2"><div><label>类型（自由文本）</label><input id="cs_n_type" placeholder="如：车站/系统/区域" /></div>' +
      '<div><label>编码（可空）</label><input id="cs_n_code" /></div></div>' +
      '<label>排序</label><input id="cs_n_sort" type="number" value="0" />' +
      '<label>备注</label><textarea id="cs_n_remark"></textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitNode" data-args="' + escAttr(JSON.stringify([(parentId || null)])) + '">保存</button></div>');
  }
  async function submitNode(parentId) {
    const name = $('#cs_n_name').value.trim();
    if (!name) { toast('请填写节点名称'); return; }
    const body = {
      parent_id: parentId,
      name: name,
      node_type: $('#cs_n_type').value.trim() || null,
      code: $('#cs_n_code').value.trim() || null,
      sort_order: +$('#cs_n_sort').value || 0,
      remark: $('#cs_n_remark').value.trim() || null,
    };
    if (parentId == null) {
      // 合同可空（2026-12-13）：内部研发/改造/维保项目没有供货合同是正常形态。
      body.contract_id = +$('#cs_n_contract').value || null;
    }
    try {
      const created = await api('/commissioning/nodes', { method: 'POST', body: JSON.stringify(body) });
      toast('已创建' + (parentId ? '节点' : '项目'), true);
      closeModal();
      if (parentId == null) {
        // 新项目根：切到该项目（分类缓存清空，待 render 重载）
        S.projectId = created && created.id ? created.id : null;
        S.nodeId = null; S.catId = null; S.cats = [];
      } else {
        // 子节点：展开父层让新节点可见；设备筛选保持不变
        delete S.treeFold[parentId];
      }
      await renderDevices($('#cs_main'));
    } catch (e) { toast(e.message); }
  }
  async function openNodeEdit(nid) {
    const n = S.nodes.find(x => x.id === nid); if (!n) return;
    // 合同只在树根承载：子节点显示只读提示；根带 node_id 拉候选，保证当前合同必在列表里。
    let contractField = '<label>所属供货合同</label><div class="muted">随根项目，不可单独修改</div>';
    if (n.parent_id == null) {
      let contracts = [];
      try { contracts = await api('/commissioning/contract-options?node_id=' + nid); } catch (e) { contracts = []; }
      const eopts = contracts.map(c =>
        '<option value="' + c.id + '"' + (c.id === n.contract_id ? ' selected' : '') + '>' +
        esc(c.contract_no || '') + ' · ' + esc(c.customer_name || '') + '</option>'
      ).join('');
      contractField = '<label>所属供货合同（可空）</label><select id="cs_e_contract">' +
        '<option value=""' + (n.contract_id ? '' : ' selected') + '>（无合同 / 内部项目）</option>' +
        eopts + '</select>';
    }
    openModal('<h3>编辑节点</h3>' +
      contractField +
      '<label>名称</label><input id="cs_e_name" value="' + escAttr(n.name) + '" />' +
      '<div class="grid cols-2"><div><label>类型</label><input id="cs_e_type" value="' + escAttr(n.node_type) + '" /></div>' +
      '<div><label>编码</label><input id="cs_e_code" value="' + escAttr(n.code) + '" /></div></div>' +
      '<div class="grid cols-2"><div><label>排序</label><input id="cs_e_sort" type="number" value="' + (n.sort_order || 0) + '" /></div>' +
      '<div><label>启用</label><select id="cs_e_active"><option value="true"' + (n.is_active ? ' selected' : '') + '>启用</option>' +
      '<option value="false"' + (n.is_active ? '' : ' selected') + '>停用</option></select></div></div>' +
      '<label>备注</label><textarea id="cs_e_remark">' + esc(n.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitNodeEdit" data-args="' + escA(JSON.stringify([nid])) + '">保存</button></div>');
  }
  async function submitNodeEdit(nid) {
    // F3-06：名称必填且不得把空值转 null 提交（后端 PATCH 的 null 语义是「不改」，空串会被 422）
    const _nm = $('#cs_e_name').value.trim();
    if (!_nm) { toast('名称不能为空'); return; }
    const body = {
      name: _nm,
      node_type: $('#cs_e_type').value.trim() || null,
      code: $('#cs_e_code').value.trim() || null,
      sort_order: +$('#cs_e_sort').value || 0,
      is_active: $('#cs_e_active').value === 'true',
      remark: $('#cs_e_remark').value.trim() || null,
    };
    // 只有根节点渲染了合同下拉；子节点不传 contract_id（后端也会拒改）。
    if ($('#cs_e_contract')) body.contract_id = +$('#cs_e_contract').value || null;
    try {
      await api('/commissioning/nodes/' + nid, { method: 'PATCH', body: JSON.stringify(body) });
      toast('已保存', true); closeModal();
      await renderDevices($('#cs_main'));
    } catch (e) { toast(e.message); }
  }
  async function deleteNode(nid) {
    const n = S.nodes.find(x => x.id === nid); if (!n) return;
    const ok = await confirmOverlay('删除节点「' + n.name + '」？\n仅当无子节点且无设备时可删；' +
      '若它是其父节点唯一子层，删除后父恢复叶子 → 其下设备按项目维度解冻。');
    if (!ok) return;
    try {
      const r = await api('/commissioning/nodes/' + nid, { method: 'DELETE' });
      toast('已删除' + (r.thawed_devices ? '，解冻设备 ' + r.thawed_devices + ' 台' : ''), true);
      delete S.treeFold[nid];
      // 删除的是当前筛选根/当前项目根 → 归零由 renderDevices 回退到可用项目
      if (S.nodeId === nid) S.nodeId = null;
      if (S.projectId === nid) { S.projectId = null; S.nodeId = null; S.catId = null; S.cats = []; }
      await renderDevices($('#cs_main'));
    } catch (e) { toast(e.message); }
  }

  // ---- 台账：批量生成 / 手工建档 / 迁移 ----
  function leafNodeOptions(selectedId) {
    return S.nodes.filter(n => !n.has_children && n.is_active && rootOf(n.id) === S.projectId).map(n =>
      '<option value="' + n.id + '"' + (selectedId === n.id ? ' selected' : '') + '>' + escAttr(pathOf(n.id)) + '</option>'
    ).join('');
  }
  function leafCatOptions(selectedId) {
    return catLeaves(S.cats).map(c => '<option value="' + c.id + '"' + (selectedId === c.id ? ' selected' : '') + '>' +
      escAttr(catPath(c.id)) + '</option>').join('');
  }
  async function openBatch() {
    if (!canWrite()) return;
    await ensureCats();
    if (!S.cats.length) { toast('该项目还没有系统分类，请先在「模板与分类」页创建'); return; }
    // 物料名缓存（§7.2 只读展示用）：一次取全量；取不到就退化为「共 N 个物料」，不阻断生成
    await _serialMats().catch(() => []);
    // 预选 = 台账当前对应树的选择；仅当它是有效目标（叶子+启用）才预选，否则空待选
    const nn = S.nodeId != null ? S.nodes.find(x => x.id === S.nodeId) : null;
    const preNode = (nn && !nn.has_children && nn.is_active) ? nn.id : null;
    const preCat = (S.catId != null && !S.cats.some(x => x.parent_id === S.catId)) ? S.catId : null;
    openModal('<h3>批量生成设备（模板 → 编号自动生成）</h3>' +
      '<div class="d-flex u-g12 u-aifs">' +
      '<div class="u-flex1min"><div class="fw600 u-mt8 u-cmuted u-fs12">项目树叶子节点</div>' +
      '<div class="u-oa u-r8 u-catpane220">' +
      nodePickTreeHtml(null, { name: 'cs_bn', selectedId: preNode, allNodes: true, change: { act: 'Commissioning.batchNodeChange', args: ['$value'] } }) + '</div></div>' +
      '<div class="u-flex1min"><div class="fw600 u-mt8 u-cmuted u-fs12">系统分类（叶子）</div>' +
      '<div id="cs_b_cat_tree" class="u-oa u-r8 u-catpane220">' +
      catPickTreeHtml(null, null, { name: 'cs_bc', selectedId: preCat, change: { act: 'Commissioning.batchCatChange', args: ['$value'] } }) + '</div></div>' +
      '</div>' +
      // 🔴 模板下拉的**四态**全部由 `_renderBatchTpl` 单点渲染（`batchCatChange` / 跨项目重置共用）。
      //    这里只负责把**静态骨架**（select + 说明行容器）摆出来；初始态在 `openModal` 之后调
      //    `_renderBatchTpl(null)` 填「未选分类」态（`preCat` 为空时）或直接进 `batchCatChange`。
      //    ⚠️ 别在这里内联 option —— 那是本轮修掉的旧写法（无模板时留下**空白下拉**）。
      '<label for="cs_b_tpl">调试模板</label><select id="cs_b_tpl" disabled>' +
      '<option value="">（请先选择系统分类）</option></select>' +
      '<div id="cs_b_tpl_hint" class="muted u-fs11 u-mb8"></div>' +
      // v2.5：编号/命名参数只在「批量生成」时按次填写（模板不再保存）
      '<div class="grid cols-2"><div><label for="cs_b_count">生成台数</label><input id="cs_b_count" type="number" value="3" min="1" max="500" data-act="Commissioning.batchPreview" data-ev="input" /></div>' +
      '<div><label for="cs_b_start">编号起始数字（默认 1）</label><input id="cs_b_start" type="number" placeholder="留空=1" data-act="Commissioning.batchPreview" data-ev="input" /></div></div>' +
      '<label for="cs_b_prefix">编号固定前缀（必填）</label><input id="cs_b_prefix" placeholder="如 DVS-" data-act="Commissioning.batchPreview" data-ev="input" />' +
      '<div class="grid cols-2"><div><label for="cs_b_len">流水宽度（补零位数，可空）</label><input id="cs_b_len" type="number" min="1" max="12" placeholder="如 3 → 001；留空不补零" data-act="Commissioning.batchPreview" data-ev="input" /></div>' +
      '<div><label for="cs_b_pat">设备名称规则（可含 {SEQ}，可空）</label><input id="cs_b_pat" placeholder="如 摄像机-{SEQ}；留空则名称留空" data-act="Commissioning.batchPreview" data-ev="input" /></div></div>' +
      // 🔴 2026-10-10（使用者指正）：安装位置**不在模板里**，也不在批量生成里 ——
      //    它是**设备属性**，每台设备装在哪儿不同、装好后固定 ⇒ 逐台在「设备 → 编辑」填。
      //    批量生成时给一个默认值只会让全批设备静默带上同一个多半错误的位置。
      '<div class="muted u-fs11 u-mb8">📍 生成后请到<b>设备台账 → 编辑</b>逐台填「安装位置」' +
      '（位置属设备属性，每台不同，不在模板与本弹窗设置）。</div>' +
      '<div class="u-para u-p8x10 u-bgs2 u-bn u-r8 u-fs12 u-lh17var u-m8-18var">' +
      '<div><span class="muted">编号预览（实时）：</span><b class="u-cb" id="cs_b_prev"></b></div>' +
      '<div id="cs_b_prev_name"></div></div>' +
      '<div class="muted u-para u-fs12">设备编号 = 前缀 + 补零流水（名称规则<b>不影响编号</b>）；名称规则中 {SEQ} / {NO} = 未补零流水号，仅作用于「名称」列。规则仅本次生成生效、不入模板。节点与分类必须同属一个项目。</div>' +
      // 🔴 2026-10-23：调试指南（PDF，可选）—— 同批共用一个文件，生成后**一次请求**挂全批。
      //    ⚠️ 语义是「**每台设备各一条归属行**」，物理文件按 sha256 内容寻址**只存一份**
      //    （后端 D25）⇒ 同批 100 台也不会重复占盘、也不会重跑清洗。
      '<div class="fw600 u-mt8 u-cmuted u-fs12">调试指南（PDF，可选）</div>' +
      '<label class="d-flex u-aic u-g6 u-wauto"><input class="libtag-ck u-wauto" type="radio" name="cs_b_guide_mode" value="none" checked data-act="Commissioning.guideMode" data-ev="change" data-args="[&quot;b&quot;]" /> 不挂指南</label>' +
      '<div>' +
      '<label class="d-flex u-aic u-g6 u-wauto"><input class="libtag-ck u-wauto" type="radio" name="cs_b_guide_mode" value="reuse" data-act="Commissioning.guideMode" data-ev="change" data-args="[&quot;b&quot;]" /> 复用已有（不重传）</label>' +
      '<select id="cs_b_guide_pool" class="u-wauto" disabled><option value="">（加载中…）</option></select></div>' +
      '<div><label class="d-flex u-aic u-g6 u-wauto"><input class="libtag-ck u-wauto" type="radio" name="cs_b_guide_mode" value="upload" data-act="Commissioning.guideMode" data-ev="change" data-args="[&quot;b&quot;]" /> 上传新 PDF</label>' +
      '<input type="file" id="cs_b_guide" accept="application/pdf,.pdf" disabled /></div>' +
      '<div class="muted u-fs11 u-mb8">同一份文件只用传一次：第二批选「复用已有」即可（后端按内容寻址共享，' +
      '不重复占盘也不重新清洗）。每台设备各挂一条，调试窗口点「打开调试指南」查看；' +
      '文件同步进资料库（来源标签：调试资料 / 调试指南）。</div>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitBatch">生成</button></div>', '960px');
    if (preCat) await batchCatChange(preCat);
    else _renderBatchTpl(null);   // 未预选分类 ⇒ 填「未选分类」态（占位 + disabled + 指引）
    batchPreview();
    await _fillGuidePool('cs_b_guide_pool');   // 调试指南复用池（异步填充，失败不影响建档）
  }
  /** 批量弹窗：选项目树节点后，跨项目时联动切换分类上下文（后端校验节点与分类同项目）。 */
  async function batchNodeChange(nid) {
    const root = rootOf(+nid);
    if (!root || root === S.projectId) return;
    S.projectId = root;
    S.catId = null;
    S.cats = [];
    await ensureCats();
    const catBox = $('#cs_b_cat_tree');
    if (catBox) window.Tree.rowsInto(catBox, catPickTreeHtml(null, null, { name: 'cs_bc', selectedId: null, change: { act: 'Commissioning.batchCatChange', args: ['$value'] } }));
    // 跨项目 ⇒ 分类上下文已重置，模板下拉回到「未选分类」态。
    // ⚠️ 必须走 `_renderBatchTpl(null)`（option + `disabled` + 说明行**三处同步**）——
    //    只改 option 会留下「能点但选不出东西」的下拉（2026-10-20 记）。
    _renderBatchTpl(null);
  }
  /** 批量生成实时预览：编号 = 前缀+补零流水；名称 = 规则中 {SEQ}/{NO} 替换为未补零流水号（与后端 batch 语义一致）。 */
  function batchPreview() {
    const el = $('#cs_b_prev'); if (!el) return;
    const prefix = $('#cs_b_prefix').value.trim();
    const startRaw = $('#cs_b_start').value.trim();
    const lenRaw = $('#cs_b_len').value.trim();
    const pat = $('#cs_b_pat').value.trim();
    const count = Math.max(1, Math.min(500, +$('#cs_b_count').value || 1));
    const s = startRaw === '' ? 1 : (+startRaw || 1);
    const w = lenRaw === '' ? 0 : Math.max(1, Math.min(12, +lenRaw || 1));
    const fmt = n => prefix + (w ? String(n).padStart(w, '0') : String(n));
    const codes = [];
    const showN = Math.min(count, 3);
    for (let i = 0; i < showN; i++) codes.push(fmt(s + i));
    if (count > showN) { codes.push('…'); codes.push(fmt(s + count - 1)); }
    el.innerHTML = esc(codes.join('、')) + (prefix ? '' : '<span class="muted">（未填前缀）</span>');
    const nameEl = $('#cs_b_prev_name');
    if (!nameEl) return;
    if (!pat) { nameEl.replaceChildren(); return; }
    const names = [];
    for (let i = 0; i < showN; i++) names.push(pat.replace(/\{NO\}/g, String(s + i)).replace(/\{SEQ\}/g, String(s + i)));
    if (count > showN) { names.push('…'); names.push(pat.replace(/\{NO\}/g, String(s + count - 1)).replace(/\{SEQ\}/g, String(s + count - 1))); }
    nameEl.innerHTML = '<span class="muted">名称预览（实时）：</span><b class="u-cb">' + esc(names.join('、')) + '</b>';
  }
  async function ensureCats() {
    if (!S.projectId) return;
    if (!S.cats.length) { try { await loadCats(S.projectId); } catch (e) { S.cats = []; } }
  }
  async function batchCatChange(catId) {
    await loadTpls(catId);
    _renderBatchTpl(S.tpls || []);
  }
  /** 渲染批量弹窗的「调试模板」下拉 + 下方说明行 —— **四种态的单一入口**。
   *  @param {Array|null} tpls 该分类下的模板列表；**`null` = 尚未选择分类**。
   *
   *  ① `null` 未选分类   → 占位「（请先选择系统分类）」+ `disabled`
   *  ② 有启用模板        → 正常列出（名称 + 调试项数），`disabled=false`
   *  ③ 有模板但**全停用** → 占位「（该分类下的模板均已停用）」+ `disabled` + 「去启用」指引
   *  ④ 一个模板都没有    → 占位「（该分类下还没有调试模板）」+ `disabled` + 「去新建」指引
   *
   *  🔴 2026-10-20（使用者报障「下拉框显示无，现在这样很丑」）：**绝不留空下拉**。
   *     原写法 `el.innerHTML = act.map(...).join('')` 在无模板时留下一个**完全空白**的
   *     `<select>`，既看不出是「这个分类没模板」还是「页面没加载出来」，也没有下一步该做什么；
   *     点「生成」才得到一句笼统的「请选择节点/分类/模板」。
   *     ⇒ ③ ④ 两态都给出明确占位文案 + `disabled`（灰且不可选，避免「选中空值再被后端拒」），
   *     下方说明行给出**可操作的下一步**。③④ 必须分开：处置动作不同（去启用 vs 去新建）。
   *
   *  ⚠️ **为什么是单一入口**：本函数原先的逻辑散在 `openBatch`（初始态）、`batchCatChange`
   *     （选分类后）、`batchNodeChange`（跨项目重置）三处 —— 三处各写一遍必然漏同步
   *     （本轮实锤：只改 option 文案会留下「能点但选不出东西」的下拉）。三态 × 三入口 = 9 种组合。
   */
  function _renderBatchTpl(tpls) {
    const el = $('#cs_b_tpl'); if (!el) return;
    const all = tpls === null ? [] : tpls;
    // §7.2：模板适用物料在这里**只读展示**（「本批调试时按此初筛」）——
    //   不在本弹窗里选、不可改：物料清单属于模板配置，改要到「模板与分类」页改，
    //   否则同一次批量生成会因为弹窗里的临时勾选而产生无法复现的差异。
    const matTxt = (t) => {
      const ids = (t && t.material_ids) || [];
      if (!ids.length) return '未设适用物料（选码时不按物料初筛）';
      const m = S._matName || {};
      const named = ids.map(id => m[id]).filter(Boolean);
      return named.length ? named.join('、') : ('共 ' + ids.length + ' 个物料');
    };
    // ⚠️ 只列**启用中**的模板（停用模板不允许生成新设备；产品边界见 `R-0158`）。
    const act = all.filter(t => t.is_active);
    if (tpls === null) {
      el.innerHTML = '<option value="">（请先选择系统分类）</option>';
      el.disabled = true;
    } else if (act.length) {
      el.innerHTML = act.map(t => '<option value="' + t.id + '">' +
        escAttr(t.name) + '（' + (t.items || []).length + ' 项）</option>').join('');

      el.disabled = false;
    } else {
      el.innerHTML = '<option value="">（' +
        (all.length ? '该分类下的模板均已停用' : '该分类下还没有调试模板') + '）</option>';
      el.disabled = true;
    }
    // ↓ 说明行：**始终占位**（正常态也有一行，说明这个下拉是干什么的）。
    //   ⚠️ 空态换成 `.cs-warnbox`（橙底块）会比常驻态高 —— **这里允许位移**：
    //   它是「使用者点了某个分类之后」的一次性响应，与 §4.3 要防的
    //   「悬停/焦点触发的提示忽隐忽现导致位移」不同源；且带 padding 才够醒目。
    //   ⚠️ **不写死颜色**，只用既有语义类（`cs-warnbox` / `muted`）—— 门禁 C5 禁硬编码色值。
    const hint = $('#cs_b_tpl_hint'); if (!hint) return;
    if (act.length) {
      // §7.2：**只读**展示当前选中模板的适用物料（「本批调试时按此初筛」）。
      //    ⚠️ 不在本弹窗里选、不可改 —— 物料清单属模板配置，改了就没法复现这一批。
      const syncMat = () => {
        const cur = act.find(t => String(t.id) === String(el.value)) || act[0];
        hint.className = 'muted u-fs11 u-mb8';
        hint.innerHTML = '模板决定每台设备生成的调试项；这里只列出该分类下<b>启用中</b>的模板。' +
          '<br/>适用物料（只读，本批调试时按此初筛）：<b>' + esc(matTxt(cur)) + '</b>' +
          '　—— 物料只影响选码时的排序与打标，<b>不拦装配</b>；要改请到「模板与分类」页。';
      };
      el.onchange = syncMat;
      syncMat();
    } else {
      hint.className = 'cs-warnbox';
      hint.innerHTML = tpls === null
        ? '⚠️ 请先在左侧选择一个<b>系统分类（叶子）</b>，下面才会列出该分类可用的调试模板。'
        : all.length
          ? '⚠️ 该分类下的 <b>' + all.length + '</b> 个模板都处于<b>停用</b>状态，批量生成只能用启用中的模板。' +
            '请到「模板与分类」页把要用的模板启用。'
          : '⚠️ 该分类下<b>还没有调试模板</b>，无法生成设备。请先到「模板与分类」页选中这个分类、' +
            '<b>新建模板并保存</b>，再回到这里批量生成。';
    }
  }
  async function submitBatch() {
    const nodeSel = document.querySelector('input[name="cs_bn"]:checked');
    const catSel = document.querySelector('input[name="cs_bc"]:checked');
    const body = {
      node_id: nodeSel ? +nodeSel.value : 0,
      category_id: catSel ? +catSel.value : 0,
      template_id: +$('#cs_b_tpl').value,
      count: +$('#cs_b_count').value || 1,
    };
    if (!body.node_id || !body.category_id || !body.template_id) {
      // 🔴 2026-10-20：逐项指名缺哪个，并对「无可用模板」给**下一步**（原来一句
      //    「请选择节点/分类/模板」把三种情况混在一起，使用者不知道该去哪儿做什么）。
      toast(!body.node_id ? '请先选择项目树叶子节点'
        : !body.category_id ? '请先选择系统分类（叶子）'
        : '该分类下没有启用中的调试模板，请到「模板与分类」页新建或启用模板');
      return;
    }
    const prefix = $('#cs_b_prefix').value.trim();
    if (!prefix) { toast('请填写编号固定前缀'); return; }
    body.no_prefix = prefix;
    const start = $('#cs_b_start').value.trim();
    if (start !== '') body.no_start = +start;   // 留空 = 1（后端缺省）
    const len = $('#cs_b_len').value.trim();
    if (len !== '') body.no_length = Math.max(1, Math.min(12, +len || 1));
    const pat = $('#cs_b_pat').value.trim();
    if (pat) body.device_name_pattern = pat;
    try {
      const r = await api('/commissioning/devices/batch', { method: 'POST', body: JSON.stringify(body) });
      const devs = Array.isArray(r) ? r : [];
      // 🔴 调试指南**两步走**（用户拍板）：先建批拿到设备 id，再逐台绑定同一份 PDF。
      //    ⚠️ 上传失败**不回滚建批** —— 设备已生成是事实，指南可事后补传/单独重试；
      //    失败只在 toast 里如实报数，绝不静默。
      // 调试指南**一次请求**挂全批（复用已有 ⇒ 零上传；上传 ⇒ 只传一次字节）
      const gm = _guideMode('b');
      const poolId = gm === 'reuse' ? ($('#cs_b_guide_pool') && $('#cs_b_guide_pool').value) : '';
      const gf = gm === 'upload' ? (($('#cs_b_guide') && $('#cs_b_guide').files && $('#cs_b_guide').files[0]) || null) : null;
      // 🔴 2026-11-20（R-0283）：两条 toast 连弹会互相覆盖（toast 是单实例），
      //   原先「调试指南已挂到 N 台」紧接着被「已生成 N 台」盖掉 ⇒ 使用者永远看不到挂载结果。
      //   改为拼进同一条 toast，一次说清「生成了几台 + 指南挂没挂上」。
      let guideTip = '';
      if (poolId || gf) {
        try {
          const n = await _bindGuide(devs.map(d => d.id), gf, poolId);
          if (n) guideTip = '，调试指南已挂到 ' + n + ' 台设备' + (poolId ? '（复用已有文件）' : '');
        } catch (e) { guideTip = '；调试指南未挂上：' + e.message + '（设备已生成，可事后补挂）'; }
      }
      toast('已生成 ' + devs.length + ' 台设备' + guideTip, true);
      closeModal();
      // 台账上下文对齐到生成目标：跨项目/跨节点生成后，左侧树与筛选同步切换，新设备立即可见
      S.projectId = rootOf(body.node_id);
      S.nodeId = body.node_id;
      S.catId = body.category_id;
      await renderDevices($('#cs_main'));
    } catch (e) { toast(e.message); }
  }
  async function openManual() {
    if (!canWrite()) return;
    await ensureCats();
    openModal('<h3>手工建档设备</h3>' +
      '<label for="cs_m_node">项目树叶子节点</label><select id="cs_m_node">' + leafNodeOptions(null) + '</select>' +
      '<label for="cs_m_cat">系统分类（叶子）</label><select id="cs_m_cat">' + leafCatOptions(null) + '</select>' +
      '<label for="cs_m_code">设备编号（同(节点,分类)下唯一）</label><input id="cs_m_code" placeholder="如 FW-001" />' +
      '<label for="cs_m_name">名称</label><input id="cs_m_name" />' +
      '<div class="grid cols-2"><div><label for="cs_m_model">型号</label><input id="cs_m_model" /></div><div><label for="cs_m_serial">序列号</label><input id="cs_m_serial" /></div></div>' +
      '<label for="cs_m_loc">安装位置</label><div class="combo"><input id="cs_m_loc" class="combo-input u-cp" readonly placeholder="点击选择位置（可空）" autocomplete="off" title="点击选择该项目位置树中的位置（单选任意节点）" data-act="Commissioning.pickManualLoc" /></div>' +
      '<label for="cs_m_remark">备注</label><textarea id="cs_m_remark"></textarea>' +
      // 🔴 2026-10-23：调试指南（PDF，可选）—— 建档成功后一次请求挂到这台设备。
      '<div class="fw600 u-mt8 u-cmuted u-fs12">调试指南（PDF，可选）</div>' +
      '<label class="d-flex u-aic u-g6 u-wauto"><input class="libtag-ck u-wauto" type="radio" name="cs_m_guide_mode" value="none" checked data-act="Commissioning.guideMode" data-ev="change" data-args="[&quot;m&quot;]" /> 不挂指南</label>' +
      '<div>' +
      '<label class="d-flex u-aic u-g6 u-wauto"><input class="libtag-ck u-wauto" type="radio" name="cs_m_guide_mode" value="reuse" data-act="Commissioning.guideMode" data-ev="change" data-args="[&quot;m&quot;]" /> 复用已有（不重传）</label>' +
      '<select id="cs_m_guide_pool" class="u-wauto" disabled><option value="">（加载中…）</option></select></div>' +
      '<div><label class="d-flex u-aic u-g6 u-wauto"><input class="libtag-ck u-wauto" type="radio" name="cs_m_guide_mode" value="upload" data-act="Commissioning.guideMode" data-ev="change" data-args="[&quot;m&quot;]" /> 上传新 PDF</label>' +
      '<input type="file" id="cs_m_guide" accept="application/pdf,.pdf" disabled /></div>' +
      '<div class="muted u-fs11 u-mb8">建档后可在调试窗口点「打开调试指南」查看；' +
      '同一份文件只需传一次，之后选「复用已有」即可。文件同步进资料库（来源标签：调试资料 / 调试指南）。</div>' +
      '<div id="cs_m_err" class="err u-mb6"></div>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitManual">保存</button></div>', '680px');
    // 换项目树节点 ⇒ 之前选的位置可能不属于新项目，清掉重选
    const mNodeSel = $('#cs_m_node');
    if (mNodeSel) mNodeSel.addEventListener('change', () => {
      const inp = $('#cs_m_loc');
      if (inp) { inp.value = ''; inp.dataset.locId = ''; }
    });
    await _fillGuidePool('cs_m_guide_pool');
  }
  async function submitManual() {
    const body = {
      project_node_id: +$('#cs_m_node').value,
      category_id: +$('#cs_m_cat').value,
      code: $('#cs_m_code').value.trim(),
      name: $('#cs_m_name').value.trim() || null,
      model: $('#cs_m_model').value.trim() || null,
      serial_no: $('#cs_m_serial').value.trim() || null,
      remark: $('#cs_m_remark').value.trim() || null,
    };
    // 安装位置（2026-12-16）：点选了位置树节点才提交 location_id；未选 = 不绑位置（可后补）
    const mLocInp = $('#cs_m_loc');
    if (mLocInp && mLocInp.dataset.locId) body.location_id = +mLocInp.dataset.locId;
    if (!body.project_node_id) { _manualErr('请选择项目树叶子节点'); return; }
    if (!body.category_id) { _manualErr('请选择系统分类（叶子）'); return; }
    if (!body.code) { _manualErr('请填写设备编号'); return; }
    _manualErr('');
    try {
      const dev = await api('/commissioning/devices', { method: 'POST', body: JSON.stringify(body) });
      // 调试指南两步走：建档成功 ⇒ 拿到设备 id 再绑定（失败不回滚建档，如实报数）
      const gm = _guideMode('m');
      const poolId = gm === 'reuse' ? ($('#cs_m_guide_pool') && $('#cs_m_guide_pool').value) : '';
      const gf = gm === 'upload' ? (($('#cs_m_guide') && $('#cs_m_guide').files && $('#cs_m_guide').files[0]) || null) : null;
      // 🔴 2026-11-20（R-0283）：同批量弹窗——两条 toast 会互相覆盖，合并成一条。
      let guideTipM = '';
      if ((poolId || gf) && dev && dev.id) {
        try {
          const n = await _bindGuide([dev.id], gf, poolId);
          if (n) guideTipM = '，调试指南已挂到该设备' + (poolId ? '（复用已有文件）' : '');
        } catch (e) { guideTipM = '；调试指南未挂上：' + e.message + '（设备已建档，可事后补挂）'; }
      }
      toast('已建档' + guideTipM, true); closeModal();
      await refreshDevices();
    } catch (e) { _manualErr(e.message); }
  }
  /** 手工建档的**字段级**报错（2026-12-10）：弹窗内的 toast 曾长期被 `<dialog>` 遮住，
   *  用户看到的是"点保存没反应"。字段级红字不依赖层级，也更容易定位到该改哪一项。 */
  function _manualErr(msg) {
    const box = document.getElementById('cs_m_err');
    if (box) { box.textContent = msg || ''; return; }
    if (msg) toast(msg);   // 弹窗已被关掉时兜底
  }
  function openRelocate() { openRelocateModal(null); }
  function openRelocateOne(did) { openRelocateModal(did); }
  /** 批量「冻结迁移」的**范围真源**（2026-12-11，R-0351）。
   *  🔴 原实现读 `S.devs` —— 那是**当前页 + 当前筛选**的数据（`refreshDevices` 显式带
   *     `limit/offset` 与四个下拉）⇒ 冻结设备在第 2 页、或用户正按「冻结：否」筛选时，
   *     按钮误报「当前没有可迁移的冻结设备」，用户会判定这个功能不存在。
   *  现在按**当前范围**（项目/节点树 + 分类树的选点）独立取全量冻结设备：
   *  ① 恒带 `frozen=1`，**刻意不继承**列表的状态/启停/在册/冻结四个下拉 ——
   *     入口语义就是「迁移冻结设备」，列表筛选是看台账用的，不该改变可迁移集合；
   *  ② 不分页：`apiAll` 按 offset 循环拉全（单页 500，后端上限 1000）。
   *  ⚠️ 范围为空（既无节点也无分类）时后端会 422「请至少按 节点/分类/模板 之一过滤」
   *     ⇒ 直接返回 `null`（= 无范围），不发请求。 */
  function _relocateScopeQs() {
    const q = [];
    if (S.nodeId != null) q.push('node_id=' + S.nodeId + '&include_subtree=true');
    else if (S.projectId) q.push('node_id=' + S.projectId + '&include_subtree=true');
    if (S.catId) q.push('category_id=' + S.catId);
    return q;
  }
  /** 全量冻结设备（批量迁移入口用）。返回 `null` = 读取失败（已 toast）或无范围。 */
  async function loadFrozenAll() {
    const q = _relocateScopeQs();
    if (!q.length) return [];
    q.push('frozen=1');
    try {
      return (await apiAll('/commissioning/devices?' + q.join('&'), 500)) || [];
    } catch (e) {
      toast((e && e.message) || '读取冻结设备失败');
      return null;
    }
  }
  /** 同步「冻结迁移…」按钮的**数量提示与禁用态**（R-0351）。
   *  🔴 原按钮无条件渲染：点下去之前用户无从判断有没有结果，失败时只有一条 toast。
   *  现在按同一范围查一次**总数**（`limit=1` 只读 `X-Total-Count`，不拉行），
   *  0 台时禁用并写明「无」，非 0 时把台数摆在按钮上。
   *  ⚠️ 计数失败**不禁用**按钮：宁可不提示，也不要把「读不到数」显示成「没有设备」。 */
  async function syncRelocateBtn() {
    const btn = document.getElementById('cs_relocate_btn');
    if (!btn) return;
    const q = _relocateScopeQs();
    if (!q.length) { btn.disabled = true; btn.textContent = '冻结迁移…（无范围）'; return; }
    q.push('frozen=1');
    try {
      const ret = await apiPage('/commissioning/devices?' + q.join('&'), { limit: 1, offset: 0 });
      const n = ret && ret.total ? ret.total : 0;
      btn.disabled = n === 0;
      btn.textContent = n ? ('冻结迁移…（' + n + ' 台）') : '冻结迁移…（无）';
      btn.title = n
        ? ('当前范围「' + scopeLabel() + '」内共 ' + n + ' 台冻结设备；不含列表的状态/启停/在册/冻结筛选与分页')
        : ('当前范围「' + scopeLabel() + '」内没有冻结设备（冻结=项目树宿主节点已加子层）');
    } catch (e) { /* 计数失败保持可点：真正的结果由 openRelocateModal 现查现报 */ }
  }
  async function openRelocateModal(onlyId) {
    if (!canWrite()) return;
    await ensureCats();
    let frozen;
    if (onlyId != null) {
      // 行内「迁移」：那一行就在当前页里 ⇒ 直接用当前页数据（单行操作不受跨页影响）
      frozen = (S.devs || []).filter(d => d.id === onlyId);
      if (!frozen.length) { toast('该设备已不在当前列表，请刷新后重试'); return; }
    } else {
      const all = await loadFrozenAll();
      if (all === null) return;                      // 读取失败，toast 已出
      frozen = all.filter(d => d.is_frozen);         // 后端已按 frozen=1 过滤，此处仅防御
      if (!frozen.length) {
        toast('当前范围「' + scopeLabel() + '」内没有可迁移的冻结设备（冻结=项目树宿主节点已加子层）');
        return;
      }
    }
    openRelocateWith(frozen, '冻结设备迁移',
      onlyId == null ? ('范围：' + esc(scopeLabel()) + '（' + frozen.length + ' 台；不含列表的状态/启停/在册/冻结筛选与分页）') : '');
  }
  /** 冻结设备迁移弹窗主体（台账页入口；提交走 submitRelocate）。
   *  🔴 2026-10-20（R-0212）：弹窗只保留**项目树**一棵目标树。
   *    历史脉络：v2.2「双维度独立冻结」时代目标 = 项目树叶子 ∪ 分类树叶子各一棵
   *    （两维都冻的设备要完全解冻，两边都得迁）；v2.3 冻结收窄为**仅项目树单维**后
   *    （分类树加子层只滞留模板、不冻结设备），分类树失去解冻职能，仅剩「顺带换
   *    分类宿主」。使用者指出「应只在项目树上操作，不应有模板系统树」⇒ 移除目标
   *    分类面板、目标节点改必选。后端 relocate 的 target_category_id 能力保留
   *    （API 兼容：批量/其它入口仍可顺带换分类，本弹窗不再发送）。 */
  function openRelocateWith(frozen, title, scopeNote) {
    // v2.3 起冻结仅来自项目树维度（宿主节点加子层）⇒ 目标只需项目树叶子
    const curNodeIds = frozen.map(d => d.project_node_id);
    // ⚠️ 行内 checkbox 必须带 libtag-ck u-wauto：全局 input{width:100%} 会把复选框撑满整行、挤没设备信息文字（项目已知坑）
    const itemHtml = frozen.map(d => {
      const info = d.code + ' · ' + pathOf(d.project_node_id) + ' / ' + catPath(d.category_id);
      return '<label class="d-flex u-g8 u-aic u-minw0 u-py2">' +
        '<input type="checkbox" class="cs_rel libtag-ck u-wauto" value="' + d.id + '" checked />' +
        '<span class="pill u-fs11 u-fx0a" title="宿主项目节点已加子层">项目树</span>' +
        '<span class="u-ellip u-flex1min" title="' + escAttr(info) + '">' + esc(info) + '</span></label>';
    }).join('');
    // scopeNote（R-0351）：批量入口现按**范围全量**取数，与列表筛选/分页无关 ⇒
    // 必须在弹窗里写明范围，否则用户会以为「列表里明明只有 3 台，怎么冒出 20 台」。
    // ⚠️ 调用方已 `esc` 过，此处原样插入（与本文件其它 muted 说明行同口径）。
    openModal('<h3>' + title + '</h3>' +
      '<div class="muted u-para u-fs12">迁到<b>叶子节点</b>即可解冻（清项目树维度冻结）。' +
      '目标节点必选：在下方项目树中点一个叶子。</div>' +
      (scopeNote ? '<div class="muted u-para u-fs12">' + scopeNote + '</div>' : '') +
      '<label>待迁移设备</label><div class="u-oa u-catpane150">' + itemHtml + '</div>' +
      '<label>目标节点（叶子，解冻）</label>' +
      '<div class="u-oa u-r8 u-catpane280">' +
      nodePickTreeHtml(curNodeIds) + '</div>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitRelocate">迁移</button></div>', '960px');
  }
  async function submitRelocate() {
    const ids = Array.from(document.querySelectorAll('.cs_rel:checked')).map(x => +x.value);
    if (!ids.length) { toast('请勾选要迁移的设备'); return; }
    const nodeSel = document.querySelector('input[name="cs_rn"]:checked');
    if (!nodeSel) { toast('请在项目树中选择目标节点（叶子）'); return; }
    const body = { device_ids: ids, target_node_id: +nodeSel.value };
    try {
      const r = await api('/commissioning/devices/relocate', { method: 'POST', body: JSON.stringify(body) });
      const msg = '迁移完成（' + r.moved + ' 台' + (r.thawed ? '，解冻 ' + r.thawed + ' 台' : '') +
        (r.still_frozen ? '；' + r.still_frozen + ' 台仍冻结——宿主节点仍非叶子，请在项目树删子层或再迁移到叶子节点' : '') + '）';
      toast(msg, r.still_frozen ? false : true);
      closeModal();
      if (S.tab === 'templates') { await loadCats(S.projectId); renderTemplates($('#cs_main')); }
      else {
        await refreshDevices();
        // 🔴 2026-10-20（R-0212）：左树徽标 🔒N 读的是 S.nodes 的 frozen_device_count，
        //    而 refreshDevices 只重拉设备表、**不重拉节点树** ⇒ 迁移成功后源节点的
        //    锁图标与冻结计数会滞留（实机反馈：设备已挪到叶子，原节点仍显示 🔒1）。
        //    对照：节点增/改/删走的是整页 renderDevices（内含 loadNodes），迁移却不能只刷半截。
        try { await loadNodes(); } catch (e) { /* 徽标刷新失败不否定迁移结果；下次整页渲染/切页签会自愈 */ }
        renderTreeNodeRows();
      }
    } catch (e) { toast(e.message); }
  }
  function openDeviceEdit(did) {
    const d = (S.devs || []).find(x => x.id === did); if (!d) return;
    // 2026-12-16（R-0416）：已绑定实物码（存在在装段）时，名称/型号/序列号唯一真源 = 实物码，
    //   弹窗只读（disabled，灰显）+ 顶部来源说明；后端 PATCH 同样拦截反向修改。
    //   未绑定（未装/外部/拆下后）三项照旧可编辑。
    const boundCode = (d.asset_summary && d.asset_summary.asset_code) || '';
    const ro = boundCode ? ' disabled title="来自实物码 ' + escAttr(boundCode) + '（只读）"' : '';
    const boundNote = boundCode
      ? '<div class="muted u-para">实物码：' + esc(boundCode) + '（已绑定）—— 名称/型号/序列号取自实物码，不能在这里反向修改；' +
        '如需修改请在库存台账维护实物码/物料资料，或先拆下实物码。</div>'
      : '';
    openModal('<h3>编辑设备台账</h3>' +
      '<div class="muted u-para">编号：' + esc(d.code) + '（宿主/编号不可直接修改；冻结迁移请用「迁移」）</div>' +
      boundNote +
      '<label>名称</label><input id="cs_d_name" value="' + escAttr(d.name) + '"' + ro + ' />' +
      '<div class="grid cols-2"><div><label>型号</label><input id="cs_d_model" value="' + escAttr(d.model) + '"' + ro + ' /></div>' +
      '<div><label>序列号</label><input id="cs_d_serial" value="' + escAttr(d.serial_no) + '"' + ro + ' /></div></div>' +
      '<label for="cs_d_loc">安装位置</label>' +
      '<div class="combo"><input id="cs_d_loc" class="combo-input u-cp" readonly value="' + escAttr(d.install_location || '') + '"' +
      ' placeholder="点击选择位置" autocomplete="off" title="点击选择当前项目位置树中的位置（单选任意节点）"' +
      ' data-act="Commissioning.pickDeviceLoc" data-args="' + escA(JSON.stringify([did])) + '"' +
      ' data-loc-id="' + (d.location_id != null ? d.location_id : '') + '" /></div>' +
      '<div class="muted u-fs11 u-mt4">点击选择当前项目位置树中的任意节点（单选；停用位置不可选）</div>' +
      '<div class="grid cols-2"><div><label>启用</label><select id="cs_d_active"><option value="true"' + (d.is_active ? ' selected' : '') + '>启用</option>' +
      '<option value="false"' + (d.is_active ? '' : ' selected') + '>停用</option></select></div></div>' +
      '<label>备注</label><textarea id="cs_d_remark">' + esc(d.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitDeviceEdit" data-args="' + escA(JSON.stringify([did])) + '">保存</button></div>');
  }
  async function submitDeviceEdit(did) {
    const cur = (S.devs || []).find(x => x.id === did) || {};
    const bound = !!(cur.asset_summary && cur.asset_summary.asset_code);
    const body = {
      is_active: $('#cs_d_active').value === 'true',
      remark: $('#cs_d_remark').value.trim() || null,
    };
    // 2026-12-16（R-0416）：绑定实物码期间三项来自实物码（只读），不随 PATCH 提交；
    //   避免把原值原样发回去碰「与派生值不同」判定。未绑定照旧提交。
    if (!bound) {
      body.name = $('#cs_d_name').value.trim() || null;
      body.model = $('#cs_d_model').value.trim() || null;
      body.serial_no = $('#cs_d_serial').value.trim() || null;
    }
    // 安装位置（2026-12-16）：只有本次弹窗里点选/清除过才提交 location_id（三态：id / null）；
    // 没动过则不传 ⇒ 旧文本或原绑定保持不变（避免点开弹窗保存名字就把旧手填位置冲掉）。
    const locInp = $('#cs_d_loc');
    if (locInp && locInp.dataset.touched === '1') {
      body.location_id = locInp.dataset.locId ? +locInp.dataset.locId : null;
    }
    try {
      await api('/commissioning/devices/' + did, { method: 'PATCH', body: JSON.stringify(body) });
      toast('已保存', true); closeModal();
      await refreshDevices();
    } catch (e) { toast(e.message); }
  }
  async function deleteDevice(did) {
    const d = (S.devs || []).find(x => x.id === did); if (!d) return;
    const ok = await confirmOverlay('删除设备「' + d.code + '」？\n已有调试记录的设备不可删除（可停用）。');
    if (!ok) return;
    try { await api('/commissioning/devices/' + did, { method: 'DELETE' }); toast('已删除', true); await refreshDevices(); }
    catch (e) { toast(e.message); }
  }

  // ---- 作废 / 恢复在册（2026-10-10）----
  // 🔴 **两个动作都需要一份必填的文字理由**（后端 schema 也强制 min_length=1，两层都守）：
  //   · 作废 = 把设备从台账划掉（**历史记录完整保留**）——无理由就等于给了「静默藏数据」的口子；
  //   · 恢复 = 重新把设备放回统计口径（**基数会变大**）——必须留下「当初为何作废、现在为何回来」。
  // ⚠️ **刻意不用 `confirmTyping`**：它的 msg 只能单段纯文本（走 esc() 且容器无 white-space）
  //    ⇒ 无法承载「填理由」的输入框。这里自建 modal：文案 + textarea + 确认按钮。
  // ⚠️ 作废**允许带调试记录的设备** —— 这正是它作为「物理删除（records CASCADE 会静默销毁历史）」
  //    的替代出口的意义。
  /** 作废：确认 + 收集理由。 */
  function openVoidDialog(did) {
    const d = (S.devs || []).find(x => x.id === did); if (!d) return;
    openModal('<h3>作废设备「' + esc(d.code) + '」</h3>' +
      '<div class="u-para cs-warnbox">作废 = 把这台设备<b>从台账划掉</b>：' +
      '<b>不参与任何统计口径</b>（完成率分母、「本阶段需调试 N 台」、点位都不再计入），' +
      '并且<b>不能调试</b>。<br/>' +
      '⚠️ <b>历史记录完整保留</b>（调试结论、逐项明细、阶段状态一项都不删），随时可「恢复在册」。<br/>' +
      '⚠️ 带调试记录的设备<b>不能物理删除</b>（会连带销毁历史）—— 作废就是它的替代出口。' +
      (d.remark && '<br/>设备原备注：' + esc(d.remark) || '') + '</div>' +
      '<label>作废理由（必填）</label>' +
      '<textarea id="cs_void_reason" placeholder="如：方案推翻，该设备不再安装 / 重复建档，与 #123 合并"></textarea>' +
      '<div class="muted u-fs11">理由会写入操作审计，可追溯。</div>' +
      '<div class="d-flex u-row-end u-gap10 u-mt14">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitVoid" data-args="' +
      escA(JSON.stringify([did])) + '">确认作废</button></div>', '560px');
  }
  async function submitVoid(did) {
    const reason = ($('#cs_void_reason') && $('#cs_void_reason').value.trim()) || '';
    if (!reason) { toast('请填写作废理由（必填）'); return; }
    try {
      await api('/commissioning/devices/' + did + '/void',
        { method: 'POST', body: JSON.stringify({ reason: reason }) });
      toast('已作废（历史记录保留，可随时恢复在册）', true);
      closeModal();
      await refreshDevices();
    } catch (e) { toast(e.message); }
  }

  /** 恢复在册：**二次确认**（用户明确要求）—— 这是把设备放回统计口径的操作。 */
  function openUnvoidDialog(did) {
    const d = (S.devs || []).find(x => x.id === did); if (!d) return;
    openModal('<h3>恢复在册「' + esc(d.code) + '」</h3>' +
      '<div class="u-para cs-warnbox">恢复后这台设备<b>重新计入统计口径</b>，数字会变大。' +
      (d.voided_at ? '<br/>作废于 ' + esc(global.fmtDt(d.voided_at)) : '') +
      (d.void_reason ? '<br/>当初作废理由：' + esc(d.void_reason) : '') + '</div>' +
      '<div class="u-para"><b>⚠️ 恢复后是「停用」状态，不会自动启用。</b>' +
      '需你再到「编辑」里明确启用一次 —— 这样恢复这件事不会静默地改变工作量口径。</div>' +
      '<label>恢复说明（必填）</label>' +
      '<textarea id="cs_unvoid_reason" placeholder="如：方案恢复，该设备重新纳入范围（对应原作废理由…）"></textarea>' +
      '<div class="muted u-fs11">恢复说明与作废理由会一起写入审计，可追溯这次变更的理由。</div>' +
      '<div class="d-flex u-row-end u-gap10 u-mt14">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitUnvoid" data-args="' +
      escA(JSON.stringify([did])) + '">确认恢复在册</button></div>', '560px');
  }
  async function submitUnvoid(did) {
    const note = ($('#cs_unvoid_reason') && $('#cs_unvoid_reason').value.trim()) || '';
    if (!note) { toast('请填写恢复说明（必填）'); return; }
    try {
      await api('/commissioning/devices/' + did + '/unvoid',
        { method: 'POST', body: JSON.stringify({ note: note }) });
      toast('已恢复在册（当前为停用，需再明确启用一次）', true);
      closeModal();
      await refreshDevices();
    } catch (e) { toast(e.message); }
  }
  async function reopen(did) {
    const d = (S.devs || []).find(x => x.id === did) || {};
    const ok = await confirmOverlay('重新打开调试：设备「' + (d.code || ('#' + did)) + '」的**全部已通过阶段**将回到「待调试」，历史记录保留。');
    if (!ok) return;
    try {
      await api('/commissioning/devices/' + did + '/reopen', { method: 'POST' });
      toast('已重开', true);
      await refreshDevices();
      // F3-10：若「全量重开」是从记录弹窗里点的，必须就地重开弹窗刷新阶段进度条与记录
      const dlg = document.getElementById('modal');
      const inModal = dlg && (dlg.open || dlg.classList.contains('show'))
        && document.querySelector('#modalBody [data-act="Commissioning.reopen"]');
      if (inModal) await openRecords(did);
    }
    catch (e) { toast(e.message); }
  }

  /** 按阶段重开（A4：只重开指定阶段，不动别的阶段）。 */
  async function reopenStage(did, stageId) {
    const ok = await confirmOverlay('只重开该阶段（其他阶段状态不变）：该阶段将由「已完成」回到「待调试」，历史记录保留。');
    if (!ok) return;
    try {
      await api('/commissioning/devices/' + did + '/reopen',
        { method: 'POST', body: JSON.stringify({ stage_id: stageId }) });
      toast('该阶段已重开', true);
      await refreshDevices();
      await openRecords(did);     // 就地刷新弹窗（进度条 + 记录）
    } catch (e) { toast(e.message); }
  }

  // ---- 调试记录 ----
  async function deviceMeta(did) {
    const d = (S.devs || []).find(x => x.id === did);
    if (d) return d;
    // 🔴 2026-10-09b 修复：缓存未命中时**回源单设备**，而不是返回空壳 `{code, id}`。
    //    ⚠️ 空壳会让 `dev.items` 为 undefined ⇒ 提交弹窗渲染成「该阶段无调试项快照」，
    //    而后端按 `devices.items` 校验会要求逐项填写 ⇒ **UI 与后端口径不一致**。
    //    F3-07：每个根节点下设备按 apiPage 翻全（此前不传 limit / 不翻页，>200 台就查不到）；
    //    回源失败/找不到**不再静默退回空壳**（空壳会被当成「手工建档」继续走业务分支）⇒ 返回 null，
    //    由调用方提示「设备不存在或无权访问」。
    let errMsg = '';
    try {
      const nodes = await api('/commissioning/nodes');
      const roots = (nodes || []).filter(n => n.parent_id === null);
      for (const rt of roots) {
        let offset = 0;
        const limit = 200;
        for (;;) {
          const page = await apiPage('/commissioning/devices?node_id=' + rt.id + '&include_subtree=true',
            { limit, offset });
          const hit = (page.rows || []).find(x => x.id === did);
          if (hit) return hit;
          offset += limit;
          if (!(page.rows || []).length || offset >= (page.total || 0)) break;
        }
      }
    } catch (e) { errMsg = (e && e.message) || '回源失败'; }
    toast(errMsg ? ('设备信息加载失败：' + errMsg) : '设备不存在或无权访问（可刷新设备台账后重试）');
    return null;
  }
  /** 无「阶段项」可依的两种退化形态（判据与后端 `_items_of_stage` / `_stages_touched_by_items` 对齐）：
   *   · **freeForm** = 连 items 快照都没有（**手工建档**）⇒ 提交弹窗逐行**自由录入**项名；
   *   · **untagged** = 有快照但一条阶段标签都没打（存量未回填）⇒ 弹窗退化用**全快照**（后端档②同口径）。
   *  ⚠️ 两者后端都有对应放行分支（create_record 档②/档③），历史上却都被前端
   *     `needed` 门禁关在门外（点「调试」只弹 no_stage_hint）—— R-0213 一并开门。 */
  function _recDevItems(dev) {
    return Array.isArray(dev && dev.items) ? dev.items.filter(Boolean) : [];
  }
  function _recIsFreeForm(dev) { return _recDevItems(dev).length === 0; }
  function _recIsUntagged(dev) {
    return _recDevItems(dev).length > 0
      && !_recDevItems(dev).some(it => Array.isArray(it.stages) && it.stages.length);
  }
  // ================= 实物码（§7.3，v1.6.1 装配段模型） =================
  /** 提交弹窗顶部的「实物码」区块。
   *
   *  三种形态（与后端 §6.4 判定矩阵一一对应，前端**只给提示**、服务端仍是唯一判据）：
   *   · 机位有件  ⇒ 只读显示「当前实物：码 · 物料 · 第 N 件」，**不出现选码框**；
   *   · 机位空着  ⇒ 选码框（扫码回车）+ 候选列表 + 「非本公司采购」勾选（**均选填**：
   *     设备可能不是本公司的，不装码也不勾外部也可提交 —— 记录不归属任何实物段）；
   *   · 两种形态下 **「装配实物」与「拆下」两个按钮始终都在**，由当前状态决定哪个可点。
   *
   *  ⚠️ 两个按钮不能按状态藏起来（§7.3，v1.6）：只显示一个会让用户以为系统没有另一个动作，
   *     而换装恰恰就是「依次点这两个按钮」。灰化 + tooltip 才是两动作模型的界面表达。
   *  ⚠️ 这里的「装配 / 拆下」是**独立动作**（不是"顺带换装"）：有件时想换必须拆下再装，
   *     所以 `POST /records` 带异码会被后端 400 —— 文案已写明。 */
  function _recAssetHtml(dev) {
    const sum = (dev && dev.asset_summary) || null;
    const cur = (sum && sum.asset_code) ? sum : null;
    const seq = cur && cur.segment_count > 1
      ? '（第 ' + cur.segment_seq + ' 件 / 共 ' + cur.segment_count + ' 件）' : '';
    // 2026-12-15（用户拍板）：拆下后重新装配（无论同件/异件）阶段结论已清零、流程从头开始 ——
    // 在「当前实物」下明示，避免使用者以为上一件的通过记录被系统弄丢（记录仍在码页/历史）。
    const resetTip = (cur && cur.segment_seq > 1)
      ? '<div class="muted u-fs12 u-m6hvar">本设备已拆下重装（当前第 ' + cur.segment_seq + ' 件）：阶段结论已清零，' +
        '<b>调试从头开始</b>；上一件的记录保留在码页 / 更换历史。</div>'
      : '';
    const head = cur
      ? '<div class="u-para"><b>当前实物</b>：<b>' + esc(cur.asset_code) + '</b> ' +
        esc([cur.material_code, cur.material_name].filter(Boolean).join(' ')) + ' ' + esc(seq) + '</div>' + resetTip
      : '<div class="u-para"><b>实物码</b>　' +
        '<input id="cs_rec_asset" autocomplete="off" placeholder="扫码或输入实物码后回车" ' +
          'data-act="Commissioning.recAssetSearch" data-ev="input" data-args="[&quot;$value&quot;]" />' +
        '<label><input type="checkbox" id="cs_rec_ext" class="libtag-ck u-wauto" ' +
          'data-act="Commissioning.recAssetExtToggle" data-ev="change" /> ' +
          '非本公司采购（无实物码）</label>' +
        '<div class="muted u-fs12 u-m6hvar"><b>二选一</b>：扫我方实物码（提交时同事务装配），或勾「非本公司采购」；' +
          '机位空着时必须选一项 —— 勾选后另一项自动禁用。</div>' +
        // 🔴 2026-12-16 使用者：「这列的文本、元素排列很乱」→ 分层：
        //    ① 左块：仅看模板适用物料（行 1）+ 统计独立小字行（行 2），包进一个 div；
        //    ② 右：合同筛选输入（合同号/外部编号/甲方 模糊筛）。
        //    ⚠️ 2026-12-16 使用者：「合同筛选框稍微下移点处于左边两列的中间高度」——
        //       外层 `d-flex u-aic` 让输入框对齐**左侧两行整体**的垂直中心（不再只贴第 1 行）。
        //    ⚠️ 复选框不再加 u-ml10：与标题/说明/统计统一左对齐（x=段落左缘）。
        '<div class="u-mt6 d-flex u-aic"><div>' +
          // ⚠️ `u-m0`：全局 `label{margin-top:8px}` 会给左列顶上垫 8px 死空 ⇒ 输入框看似还偏上 4px
          '<label class="u-m0"><input type="checkbox" id="cs_cand_only" class="libtag-ck u-wauto" ' +
          'data-act="Commissioning.recAssetSearch" data-ev="change" data-args="[&quot;&quot;]" /> ' +
          '仅看模板适用物料</label>' +
          '<div class="muted u-fs12 u-mt4" id="cs_cand_stats"></div>' +
        '</div>' +
          '<input id="cs_cand_contract" class="cs-cand-contract" autocomplete="off" ' +
            'aria-label="按合同信息筛选候选" title="按合同信息筛选候选（合同号 / 外部编号 / 甲方名称）" ' +
            'placeholder="合同筛选：合同号 / 外部编号 / 甲方" ' +
            'data-act="Commissioning.recContractSearch" data-ev="input" /></div>' +
        '<div class="u-scroll u-mxh230 u-mt6" id="cs_cand_list"></div></div>';
    const canAsm = !cur;
    const canDet = !!cur;
    const btn = (label, act, on, tip) =>
      '<button class="sm ' + (on ? '' : 'ghost') + '" data-act="Commissioning.' + act + '"' +
      (on ? '' : ' disabled title="' + escA(tip) + '"') + '>' + label + '</button>';
    return '<div class="u-para">' + head +
      '<div class="d-flex u-g8 u-mt6">' +
        btn('装配实物', 'recAssetAssemble', canAsm, '请先拆下当前实物') +
        btn('拆下', 'recAssetDetach', canDet, '当前没有装东西') +
        '<span class="muted u-fs12">换装 = 先「拆下」（需填原因）再「装配实物」；' +
          '本轮提交不能顺带更换。</span>' +
      '</div></div>';
  }

  /** 候选列表（§6.2）：默认**不过滤**，物料匹配项置顶打标；一个开关「仅看模板适用物料」，
   *  以及 2026-12-16 使用者要求的合同筛选（`contract_q`，按合同号/外部编号/甲方名模糊筛）。
   *  全部纯展示 —— 能不能装由后端 `blockers` 说清，前端不重算规则。 */
  async function recAssetSearch(v) {
    const did = S._recDid;
    const box = document.getElementById('cs_cand_list');
    if (!box || !did) return;
    const q = String(v || '').trim();
    // 二选一联动：用户开始输入/扫码 ⇒ 视为选「有实物码」，自动取消外部勾选并恢复候选表
    if (q) {
      const ext = document.getElementById('cs_rec_ext');
      if (ext && ext.checked) { ext.checked = false; _recExtUi(false); }
    }
    const only = (document.getElementById('cs_cand_only') || {}).checked;
    // 合同筛选框（右上角）：值交给后端 `contract_q` 过滤（前端只筛当前 20 条会漏）
    const cq = String((document.getElementById('cs_cand_contract') || {}).value || '').trim();
    try {
      const r = await api('/commissioning/devices/' + did + '/asset-candidates?limit=20' +
        (q ? '&q=' + encodeURIComponent(q) : '') + (only ? '&material_only=1' : '') +
        (cq ? '&contract_q=' + encodeURIComponent(cq) : ''));
      const st = r.stats || {};
      const stats = document.getElementById('cs_cand_stats');
      if (stats) {
        stats.textContent = '项目内共 ' + (st.project_total || 0) + ' 件 · 可装 ' + (st.candidate || 0) +
          ' 件 · 已被其它设备占用 ' + (st.occupied || 0) + ' 件';
      }
      const rows = r.items || [];
      box.innerHTML = rows.length
        ? '<table class="tbl"><thead><tr><th>实物码</th><th>物料</th><th>归属 / 来源</th><th>能否装配</th></tr></thead><tbody>' +
          rows.map(it => {
            const ok = !(it.blockers || []).length;
            return '<tr>' +
              '<td class="u-nowrap"><button class="sm ghost" data-act="Commissioning.recAssetPick" data-args="' +
                escAttr(JSON.stringify([it.asset_code])) + '">' + esc(it.asset_code) + '</button>' +
                (it.material_match ? ' <span class="pill ok">模板适用</span>' : '') + '</td>' +
              '<td>' + esc([it.material_code, it.material_name].filter(Boolean).join(' ')) + '</td>' +
              '<td class="u-fs12">' + esc(it.source === 'transfer' ? '移交' : '项目领用') +
                (it.contract_no
                  ? ' · <span data-act="Commissioning.hideContractHover" data-ev="mouseout">' +
                    '<span class="cs-contract-hover" data-contract-no="' + escAttr(it.contract_no) +
                    '" data-contract-ext="' + escAttr(it.contract_external_no || '') +
                    '" data-contract-cust="' + escAttr(it.contract_customer_name || '') +
                    '" data-act="Commissioning.showContractHover" data-ev="mouseover" ' +
                    'data-args="[&quot;$el&quot;,&quot;$event&quot;]">合同 ' + esc(it.contract_no) +
                    '</span></span>'
                  : '') + '</td>' +
              '<td class="u-fs12">' + (ok ? '<span class="pill ok">可装</span>'
                : esc((it.blockers || []).join('；'))) + '</td></tr>';
          }).join('') + '</tbody></table>'
        : '<div class="muted u-fs12">没有可装的实物码（可清空关键词、合同筛选、取消「仅看模板适用物料」再试；已被占用的件见上方统计，扫码可查占用原因）</div>';
    } catch (e) {
      box.innerHTML = '<div class="muted u-fs12">候选取数失败：' + esc(e.message || e) + '</div>';
    }
  }

  /** 合同筛选框输入（2026-12-16 使用者：候选表右上角合同筛选）——
   *  以**当前主搜索词**（`#cs_rec_asset`）重查，`recAssetSearch` 内部会带上 `contract_q`。 */
  function recContractSearch() {
    const qEl = document.getElementById('cs_rec_asset');
    recAssetSearch(qEl ? qEl.value : '');
  }

  /** 合同号悬停浮窗（2026-12-16）：展示「合同号 + 外部编号 + 甲方名称」。
   *  ⚠️ 候选表每次 `recAssetSearch` 整块 `innerHTML` 重写 ⇒ 用 `data-act` 事件委托
   *     （inline_events 支持 mouseover/mouseout 冒泡），不在行上逐个挂 listener。
   *     `data-contract-ext/cust` 为空串时浮窗显示「—」。 */
  function showContractHover(el, ev) {
    const no = el.getAttribute('data-contract-no') || '';
    const ext = el.getAttribute('data-contract-ext') || '—';
    const cust = el.getAttribute('data-contract-cust') || '—';
    window.showHoverCard(el, '<b>合同</b> ' + esc(no) + '\n外部编号：' + esc(ext) +
      '\n甲方：' + esc(cust), ev);
  }

  function hideContractHover() { window.hideHoverCard(); }

  /** 二选一联动（2026-12-15 用户拍板）：勾「非本公司采购」⇒ 码输入框与候选表整体禁用并清空，
   *  反之恢复。界面上不可能再出现「勾了无实物码却还填着码」的矛盾态。 */
  function _recExtUi(on) {
    const codeEl = document.getElementById('cs_rec_asset');
    const onlyEl = document.getElementById('cs_cand_only');
    const contractEl = document.getElementById('cs_cand_contract');
    const listEl = document.getElementById('cs_cand_list');
    const statsEl = document.getElementById('cs_cand_stats');
    if (codeEl) { codeEl.disabled = !!on; if (on) codeEl.value = ''; }
    if (onlyEl) onlyEl.disabled = !!on;
    if (contractEl) contractEl.disabled = !!on;
    if (on) {
      if (listEl) listEl.innerHTML = '<div class="muted u-fs12">已标记「非本公司采购」，无需选实物码</div>';
      if (statsEl) statsEl.textContent = '';
    }
  }

  function recAssetExtToggle() {
    const extEl = document.getElementById('cs_rec_ext');
    const on = !!(extEl && extEl.checked);
    _recExtUi(on);
    if (!on) recAssetSearch('');
  }

  /** 点候选行 ⇒ 只是把码填进输入框（选不选由用户最后按「装配实物」决定）。 */
  function recAssetPick(code) {
    const el = document.getElementById('cs_rec_asset');
    if (el) el.value = code || '';
    toast('已选中 ' + (code || '') + '，点「装配实物」确认装机位', true);
  }

  /** 装配实物（§6.3）：机位空着时调入 `POST /devices/{id}/asset`。
   *  ⚠️ 与「提交调试记录」是**两个动作**：这里先把件装上，记录提交时才落 `device_asset_id`。 */
  async function recAssetAssemble() {
    const did = S._recDid;
    const codeEl = document.getElementById('cs_rec_asset');
    const extEl = document.getElementById('cs_rec_ext');
    const code = codeEl ? String(codeEl.value || '').trim() : '';
    const ext = !!(extEl && extEl.checked);
    if (!code && !ext) { toast('请扫实物码，或勾选「非本公司采购（无实物码）」'); return; }
    if (code && ext) { toast('实物码与「非本公司采购」只能二选一'); return; }
    // 2026-12-15（§7.3 / 用户 Q3）：装回**刚拆下的同一件** ⇒ 明说「结论已随拆下清空，需重新调试」，
    // 否则会以为系统丢了他的通过记录（后端 seq+1 新段、结论清零；前端预填也按段隔离）。
    const wasDetached = !!(code && S._detachedCode && S._detachedCode[did] &&
      String(S._detachedCode[did]).toUpperCase() === code.toUpperCase());
    try {
      await api('/commissioning/devices/' + did + '/asset', {
        method: 'POST',
        body: JSON.stringify(ext ? { external: true } : { asset_code: code }),
      });
      if (ext) toast('已标记为非本公司采购（无实物码）', true);
      else if (wasDetached) toast('已装配 ' + code +
        '（装回刚拆下的同一件：该件在此设备的阶段结论已随拆下清空，需重新调试）', true);
      else toast('已装配 ' + code, true);
      if (S._detachedCode) delete S._detachedCode[did];
      await refreshDevices();
      await openRecord(did);            // 重开弹窗：状态变了（选码框 → 只读当前实物）
    } catch (e) { toast(e.message); }
  }

  /** 拆下（§6.3b）：**必须填原因**（≥4 字）、不建段、不碰「非自采」标记。
   *  ⚠️ 拆下会**删掉该设备全部阶段结论行**（结论 = 当前装配的进度缓存）⇒ 弹窗关掉重开，
   *     并在文案里说清「记录保留在该码下」—— 否则使用者会以为调试成果被系统弄丢了。 */
  async function recAssetDetach() {
    const did = S._recDid;
    const dev = S._recDev || {};
    const code = ((dev.asset_summary || {}).asset_code) || '';
    const r = await global.promptDialog(
      '拆下 ' + (code || '这件实物') + '：请填写原因（送修 / 换装 / 退库…，至少 4 个字）。' +
      '拆下后该设备的阶段结论会清空（结论只对当前装配有效），调试记录仍保留在这个码下。', '');
    if (r === null) return;
    const reason = String(r).trim();
    if (reason.length < 4) { toast('拆下原因至少 4 个字（它是日后唯一能解释这次拆下的记录）'); return; }
    try {
      await api('/commissioning/devices/' + did + '/asset/detach', {
        method: 'POST', body: JSON.stringify({ reason: reason }),
      });
      if (code) { if (!S._detachedCode) S._detachedCode = {}; S._detachedCode[did] = code; }
      toast('已拆下 ' + (code || '实物') + '，机位现在空着；装新件请点「装配实物」', true);
      await refreshDevices();
      await openRecord(did);
    } catch (e) { toast(e.message); }
  }

  async function openRecord(did) {
    if (!canWrite()) return;
    const dev = await deviceMeta(did);
    if (!dev) return;   // F3-07：设备信息取不到（不存在/无权/回源失败）已在 deviceMeta 内提示
    // v3.0：先取该设备的**阶段进度**（六态派生 + can_write 由服务端判，A9）。
    let prog = null;
    try { prog = await api('/commissioning/devices/' + did + '/stages'); } catch (e) { prog = null; }
    // 🔴 2026-10-23（R-0213）：手工建档 / 存量未回填设备**放宽 needed 门禁** ——
    //    后端 create_record 档②/档③ 本就放行（退化分支），前端却把门关死。
    const freeForm = _recIsFreeForm(dev);
    const untagged = _recIsUntagged(dev);
    const stageList = (prog && prog.stages) ? prog.stages.filter(s => s.state !== 'skipped') : [];
    // 可提交阶段：needed（有项）且 can_write（服务端判）且未 passed（未完成）；
    // 退化形态设备（freeForm/untagged）不受 needed 限制（无阶段项可依，全部启用阶段可提交）。
    const submittable = stageList.filter(s => (s.needed || freeForm || untagged) && s.can_write && s.state !== 'passed');
    if (prog && prog.no_stage_hint && !freeForm && !untagged) { toast('该设备暂无阶段可调试（各启用阶段都无调试项）'); return; }
    if (!submittable.length) {
      const noPerm = stageList.filter(s => s.needed && !s.can_write).length;
      toast(noPerm ? '你没有可调试阶段的授权（请让管理员在「资源授权 → 调试管理阶段」为你授权）'
                   : '该设备没有可提交的阶段（可能已全部完成）');
      return;
    }
    // 默认阶段：优先第一个 ready（未被前置挡住），否则第一个。
    const defStage = (submittable.find(s => s.state === 'ready') || submittable[0]);
    S._recDid = did;
    S._recProg = prog;
    // ⚠️ 存下回源后的设备元数据（`_recRenderModal` 换阶段时也要用，不能每次重取）
    S._recDev = dev;
    // 🔴 2026-10-09b 增量复调：取该设备全部记录，供弹窗判定「上次通过 / 未过」。
    //    ⚠️ 失败**不阻断**开窗（默认值退化为「全勾」= 本轮全提交）。
    try { S._recRecords = await apiAll('/commissioning/devices/' + did + '/records'); }   // F3-08：翻页拉全
    catch (e) { S._recRecords = []; }
    _recRenderModal(defStage.stage_id);
  }

  /** 提交弹窗的草稿缓存（A8：换阶段不丢已填）。键 = `did:stageId`。 */
  if (!S._recDraft) S._recDraft = {};

  /** 该阶段**当前实物段**的最新一轮记录（增量复调用）；无则 null。
   *
   *  ⚠️ 必须按 `stage_id` 过滤 —— 多阶段设备各阶段独立推进，设备级最新一轮可能属于别的阶段。
   *  🔴 2026-12-15（用户拍板）：还必须按**装配段**过滤 —— 拆下后重新装配（同件/异件）调试流程
   *     从头开始，上一件/上一轮的通过项不得再预填、也不得显示「上次已通过」。
   *     判据：`dev.asset_summary.segment_id`（= 当前在装段）；机位空着（已拆下）时取 `null`
   *     ⇒ 只认「无段（外部/无码）」的记录，旧段记录一律不算。存量无段设备记录本就是 NULL ⇒ 行为不变。 */
  function _recLastRound(stageId, segId) {
    const want = (segId == null) ? null : segId;
    const rs = (S._recRecords || []).filter(
      r => r.stage_id === stageId && ((r.device_asset_id == null ? null : r.device_asset_id) === want));
    return rs.length ? rs[0] : null;   // 列表按 id 倒序（最新在前）
  }

  /** 渲染（或**就地重绘**）提交弹窗。`stageId` = 当前选中阶段。 */
  function _recRenderModal(stageId) {
    const did = S._recDid;
    const prog = S._recProg || { stages: [] };
    const stage = (prog.stages || []).find(s => s.stage_id === stageId);
    // 🔴 2026-10-09b：设备元数据取 `openRecord` **回源后**存下的 `_recDev`，
    //    不再从 `S.devs` 重取 —— 后者是**当前筛选**的缓存，设备不在筛选结果里时为空
    //    ⇒ `dev.items` 为空 ⇒ 误渲染成「该阶段无调试项快照」（与后端要求逐项填写矛盾）。
    const dev = S._recDev || (S.devs || []).find(x => x.id === did) || {};
    // 🔴 R-0213：与 openRecord 同口径放宽（换阶段重绘时这里会重算一遍 submittable）
    const freeForm = _recIsFreeForm(dev);
    const untagged = _recIsUntagged(dev);
    const submittable = (prog.stages || []).filter(s => (s.needed || freeForm || untagged) && s.can_write && s.state !== 'passed');
    // ⚠️ 阶段下拉：`option.value` 才是真值（占位 option 必须空 value + disabled，且取值先判 value）。
    const stOpts = submittable.map(s => {
      // ⚠️ 阶段语境的文案（§12.10.1）：`failed` = 「最近一轮未全通过」，属**过程**，
      //    统一叫「进行中」（与进度条 `stMap` 同口径）；**不要**在阶段层叫「失败/未通过」。
      const tag = s.state === 'blocked' ? ' · 待前置' : (s.state === 'failed' ? ' · 进行中' : '');
      return '<option value="' + s.stage_id + '"' + (s.stage_id === stageId ? ' selected' : '') + '>' +
        esc(s.name) + tag + '</option>';
    }).join('');
    // 🔴 2026-10-09b：该阶段**最新一轮**的逐项结果（决定哪些项默认不勾＝本轮不提交）。
    //    ⚠️ `R-0208` 后这里**只用于默认值回填**，不再决定任何后端校验。
    const curSegId = ((dev.asset_summary || {}).segment_id) || null;
    const lastRound = _recLastRound(stageId, curSegId);
    const prevMap = {};
    (lastRound && lastRound.items || []).forEach(function (x) { prevMap[x.item_no] = x; });
    // 该阶段在本设备的项快照子集（后端已算好 item_count；明细从 dev.items 按 stages 过滤）。
    let stageItems = _stageItemsOf(dev.items, stageId);
    // 🔴 P3-1（2026-10-03 修复，与后端 commissioning.py 同处同步改）：原条件是
    //    `!stageItems.length && stage`，即「**本阶段**子集为空」⇒ 会把「设备**已**打标签、
    //    只是打给了别的阶段」误判成「存量未回填」而退化为**全快照**
    //    ⇒ 该阶段本就没有项，却能提交整份快照并通过，**阶段闸形同虚设**。
    //    正确判据与后端 `_stages_touched_by_items` 同口径：**设备整体一条标签都没打**。
    const _devTouchedStages = (Array.isArray(dev.items) ? dev.items : []).reduce(function (acc, it) {
      if (it && Array.isArray(it.stages)) it.stages.forEach(function (sid) { acc[sid] = 1; });
      return acc;
    }, {});
    const _untaggedLegacy = !stageItems.length
      && (Array.isArray(dev.items) ? dev.items.filter(Boolean).length : 0) > 0
      && Object.keys(_devTouchedStages).length === 0;
    if (_untaggedLegacy) {
      stageItems = (Array.isArray(dev.items) ? dev.items.filter(Boolean) : [])
        .map((it, i) => Object.assign({}, it, { _no: i + 1 }));
    }
    const pres = Array.isArray(dev.preconditions) ? dev.preconditions.filter(Boolean) : [];
    // 草稿回填（A8）：切阶段前 collect 存下，这里按 `did:stageId` 取回。
    const dr = S._recDraft[did + ':' + stageId] || {};
    // 🔴 2026-10-23（R-0213）：手工建档（无 items 快照）⇒ **自由录入行** —— 项名自报 +
    //    结果 + 实测数据 + 备注，行可增删。行号 = 数组 1-based 下标（每轮自报的标签，
    //    删行后由 freeRowDel 重排连续）；草稿走 `dr.free` 数组（_recCollectDraft 同步）。
    let freeRows = [];
    if (freeForm) {
      // 🔴 2026-10-21（R-0214，使用者：「完成第一阶段调试后点击重开本轮，既有的调试项
      //   都没有了，需要重新输入也是问题」）：**预填上一轮明细** —— 自由录入没有快照
      //   可依，「上一轮报过什么」就是唯一参照；留白让人每轮重敲同样的项名。
      //   · `item_name` / `note` / `test_data` 沿用（明细列 `item_name` 由 R-0213 落库）；
      //   · `result` 恒默认 passed（由各行 radio 默认勾选承担，本轮重新判定）。
      // ⚠️ `dr.free`（本会话已收集的草稿）优先 —— 那是使用者刚改到一半的，别被预填覆盖。
      freeRows = (dr.free && dr.free.length) ? dr.free.slice()
        : ((lastRound && (lastRound.items || []).length)
            ? lastRound.items.map(x => ({
                name: x.item_name || '', result: 'passed',
                note: x.note || '', test_data: x.test_data || '' }))
            : [{ name: '', result: 'passed', note: '', test_data: '' }]);
      stageItems = freeRows.map((r, i) => Object.assign({}, r, { _no: i + 1, _free: true }));
    }
    S._recCurStage = stageId;          // 记录当前阶段（切换/收集草稿用）
    // 提交人提示（2026-10-09：不再让用户选「调试人」，服务端恒记当前登录账号）
    const me = currentUser() || {};
    const meName = me.full_name || me.username || '当前账号';
    // 🔴 2026-10-20（使用者指正）：原 blockedTip 恒说「提交时后端会拒绝（硬门禁）」——
    //    但 depend_mode 三档对「前置未通过」的处理**完全不同**（`hard` 拒；`soft` / `warn`
    //    都只要一次 `confirm_skip` 就能提交）⇒ 对 soft/warn 阶段这是**事实性误报**。
    //    实测场景：接口调试的前置=「单机调试」、依赖=软前置，提交本来就能过（弹一次确认）。
    //    ⚠️ 文案必须跟着 `depend_mode` 走，否则「待前置」这三个字会让人以为此路不通。
    const depBlockHow = {
      hard: '本阶段配置为「硬门禁」：提交会被后端拒绝，须先完成该前置阶段。',
      soft: '本阶段配置为「软提示」：仍可提交，提交时会再问一次是否跳过前置。',
      warn: '本阶段配置为「需确认」：仍可提交，提交时会再问一次是否跳过前置。'
    };
    const blockedTip = (stage && stage.state === 'blocked')
      ? '<div class="u-para u-cbad"><b>⚠️ 待前置</b>：该阶段的前置「' +
        esc(stage.prev_name || '') + '」尚未通过。' +
        esc(depBlockHow[stage.depend_mode] || depBlockHow.soft) + '</div>'
      : ((stage && stage.prev_inactive)
          ? '<div class="u-para muted"><b>ℹ️ 前置阶段已停用</b>：前置「' +
            esc(stage.sort_prev_name || '') + '」已停用，不再构成通过条件，本阶段可直接提交。</div>'
          : '');
    openModal('<h3>提交调试 · ' + esc(dev.code || '') + '</h3>' +
      blockedTip +
      '<div class="d-flex u-g14 u-fww">' +
      '<div class="cs-fcol"><label>调试阶段</label><select id="cs_rec_stage" data-act="Commissioning.stageSwitch" data-ev="change" data-args="[&quot;$value&quot;]">' + stOpts + '</select></div>' +
      '<div class="cs-fcol"><label>配合调试单位/人员（多个用「/」分隔）</label>' +
      '<input id="cs_rec_name" placeholder="如：XX 电气安装公司/张三/李四" value="' + escAttr(dr.performer_name || '') + '" /></div>' +
      '</div>' +
      '<div class="muted u-para u-fs12">提交人自动记录为当前登录账号：<b>' + esc(meName) + '</b>；' +
      '「配合调试单位/人员」为空表示无外部配合方。</div>' +
      // 🔴 2026-12-15（§7.3）：**实物码是本轮提交的前置**（后端 §6.4 二选一，无第三路）。
      //    放在阶段之后、逐项结果之前：顺序就是操作顺序（先定件 → 再逐项判）。
      _recAssetHtml(dev) +
      // ⚠️ 2026-10-09：**去掉「安装位置」输入框，且记录表已删该列**（位置是**设备属性**且固定，
      //   每阶段重填违背逻辑；抄进每轮记录只是重复存同一个字符串）。这里仅作一行**指向性说明**。
      (dev.install_location
        ? '<div class="muted u-para u-fs12">安装位置见设备台账：<b>' + esc(dev.install_location) + '</b>（位置固定，不随调试记录重复保存；要改请到设备台账改）。</div>'
        : '<div class="muted u-para u-fs12">该设备台账未填安装位置（不影响提交；建议到设备台账补上）。</div>') +
      (pres.length
        ? '<div class="u-para"><b>调试前置条件（先逐条确认，不计入通过判定）</b>' +
          pres.map((p, i) => {
            return '<div class="d-flex u-g8 u-aic cs-checkrow">' +
              '<span class="muted u-tar u-minw22">' + (i + 1) + '</span>' +
              '<span class="u-flex1">' + esc(p.name || ('前置' + (i + 1))) + (p.remark ? '<div class="muted u-fs11">' + esc(p.remark) + '</div>' : '') + '</span>' +
              '<label><input type="checkbox" class="libtag-ck u-wauto cs_pre_ck"' + (dr.preCk ? ' checked' : '') + ' /> 已确认</label></div>';
          }).join('') + '</div>'
        : '') +
      '<div class="u-para"><b>逐项结果</b>' +
      // 🔴 2026-10-20：行首「本轮调试」4 字被删（每行重复、无信息量、还把首轨撑到 66px），
      //    语义改由**这一行常驻说明**承担 —— 只说一次、说全，比每行重复 4 个字清楚。
      //    🔴 `R-0208`：措辞同步新口径 —— 取消勾选是「**本轮不提交**该项」，不是「沿用上一轮」。
      (freeForm
        ? // 🔴 2026-10-23（R-0213）：手工建档（无快照）⇒ 自由录入说明（与快照口径不同：
          //    没有「应调项全集」，项名逐行自报；阶段结论以**轮**为单元）。
          '<div class="muted u-fs12 u-m6hvar">该设备为<b>手工建档</b>（无调试项快照）：请按本轮实测' +
          '<b>逐行自报</b>调试项 —— 填项名、判通过/未过，可记录实测数据与需说明事项；' +
          '行可随时增删，<b>至少保留 1 行</b>。<br/>' +
          '阶段结论以<b>轮</b>为单位：<b>最新一轮全部通过</b>即「已完成」（自由录入的项号是每轮自报标签，不跨轮比对）。</div>'
        : '<div class="muted u-fs12 u-m6hvar">勾选行首方框 = <b>本轮提交</b>该项（可填实测数据、判通过/未过、写需说明事项）；' +
          '<b>不勾</b> = 该项<b>本轮不提交</b>，右侧输入框置灰。<br/>' +
          '本阶段<b>每一项都被提交过、且各自最新一次都通过</b>时，该阶段才算「已完成」—— ' +
          '所以<b>可以分多轮调</b>，不必一轮测完。</div>') +
      (lastRound
        ? '<div class="muted u-fs12 u-m6hvar">上次提交：<b>' + esc(lastRound.record_no) +
          '</b>（' + global.fmtDt(lastRound.performed_at) +
          '）。' + (freeForm
            // 🔴 2026-10-21（R-0214）：已按上一轮预填 ⇒ 文案从「重新填写」改为「重新判定」。
            ? '已按上一轮预填各调试项（名称/实测数据/备注沿用，行可增删），<b>结果请按本轮实测重新判定</b>。'
            : '上次已通过的项<b>默认不再提交</b>，需要复测可手动勾上。') + '</div>'
        : '') +
      (stageItems.length
        ? stageItems.map((it) => {
            // 🔴 P1-7（2026-10-03 修复）：原用阶段内序号 `i + 1`（**丢弃了 `_stageItemsOf`
            //    已算好的 `_no` = 设备 items 数组的 1-based 下标**）⇒ 提交时 `item_no` 与
            //    后端 `_items_of_stage` 的口径错配 ⇒ **多阶段设备恒 422**。
            //    ⚠️ 阶段内序号只在「该项在该阶段的子集里排第几」，而 item_no 是**设备全局**下标。
            const no = it._no;
            const r = dr.results && dr.results[no] ? dr.results[no] : {};
            const prev = prevMap[no];
            const prevPassed = !!(prev && prev.result === 'passed');
            // 🔴 2026-10-21（R-0214）：自由录入行的实测/备注默认值 = 草稿 > 预填（上一轮沿用）> 空。
            //   `it.test_data` / `it.note` 由重开预填写入 freeRows（快照行本无这两字段，
            //   走 `it._free` 分支不会误取）。
            const td0 = (r.test_data != null) ? r.test_data : (it._free ? (it.test_data || '') : '');
            const nt0 = (r.note != null) ? r.note : (it._free ? (it.note || '') : '');
            // 默认勾选口径（2026-10-09b）：上次没通过 / 从没测过 ⇒ **勾上**（本轮要测）；
            //   上次已通过 ⇒ **不勾**（本轮不提交），可手动勾上复测。
            // 🔴 2026-10-23（R-0213）：自由录入行**恒默认勾选** —— 行即本轮要报的项，
            //   没有「上轮已通过可跳过」可言（项号是每轮自报标签，不跨轮比对）。
            const ck = it._free ? (r.skip != null ? !r.skip : true)
              : ((r.skip != null) ? !r.skip : !prevPassed);
            const rv = r.result || (prevPassed ? 'passed' : 'passed');
            return '<div class="cs-itemrow">' +
              // 🔴 2026-10-20（使用者「把每行的『本轮调试』4 个字删了」）：**行首只剩方框**。
              //    理由：那 4 个字在每行重复 N 遍却不带信息量（勾选语义下方标题下已讲清），
              //    却把 `.cs-itemrow` 的首轨撑到 ~66px、把项名列整列左推 48px。
              //    ⚠️ 语义**不能丢**：`title`（悬停）+ `aria-label`（读屏）双挂，
              //    含义由下方「逐项结果」标题下的常驻说明承担（替代每行重复的那 4 个字）。
              '<label class="u-aic cs-itemck" title="本轮提交：勾选 = 这一项本轮提交并判定；' +
              '不勾 = 该项本轮不提交（此前若未通过，阶段还不能算已完成）">' +
              '<input type="checkbox" class="libtag-ck u-wauto cs_it_ck" data-no="' + no + '"' +
              ' aria-label="本轮提交" ' + (ck ? ' checked' : '') + ' /></label>' +
              // ⚠️ 2026-10-10：项名列**定宽 260px**（`.cs-itemrow` 的 grid 轨道）⇒
              //    各行的「通过 / 未过 / 备注」列才会上下对齐。项名不再用 `u-flex1`
              //    （右撑会让内容全推到左边、居中失效）。
              (it._free
                ? // 🔴 2026-10-23（R-0213）：自由录入行 —— 项名**可编辑** + 行尾「删」。
                  //   ⚠️ 删按钮放**项名轨**（260px）里，不进 `.cs-itemacts`：那是严格三轨
                  //     grid（实测/判定/备注），多一个子元素会落隐式轨把右组撑歪（见该处注释）。
                  '<span class="cs-itemname d-flex u-g6 u-aic">' +
                  '<input id="cs_fn_' + no + '" class="cs-fname" placeholder="调试项名称（如：电源上电）" value="' + escAttr(it.name || '') + '" />' +
                  '<button type="button" class="ghost sm u-p2x8 u-fx0a" title="删除本项" data-act="Commissioning.freeRowDel" data-args="' + escA(JSON.stringify([no])) + '">删</button></span>'
                : '<span class="cs-itemname">' + esc(it.name || ('项' + no)) +
                  (prev ? ' <span class="muted u-fs11">（上次' + (prevPassed ? '已通过' : '未过') + '）</span>' : '') +
                  // 🔴 2026-10-10：②「预期效果」随快照带到提交弹窗 —— 调试员要照着它实测。
                  //    ⚠️ 模板侧**不再有备注**（使用者定：实查存量，模板里那栏写的是判定标准、
                  //    与「预期效果」重复）；真正的备注在**本行的备注框**逐轮填。
                  //    ⚠️ 「通过/未过」「实测数据」也不归模板管 —— 前者是本行 radio（落 result），
                  //    后者是本行输入框（落 test_data）。
                  //    ⚠️ 存量快照无 `expected` 键 ⇒ 判空后不渲染空 div。
                  (it.expected ? '<div class="cs-itemspec"><b>预期效果：</b>' + esc(it.expected) + '</div>' : '') +
                  '</span>') +
              // 🔴 2026-10-10：右组三段**各自定宽**（`.cs-itemacts` 内改用 grid 轨道）。
              //    ⚠️ 此前是 flex + `gap:14px`，两个 `u-w210`（210+210=420px）把中间的
              //    「通过 / 未过」挤到只剩 ~90px ⇒ 文字被压成竖排（使用者截图「右边全挤在一起」）。
              //    ⇒ 判定区给**固定轨道**并 `white-space:nowrap`，**永不换行**。
              '<span class="cs-itemacts">' +
              '<input placeholder="实测数据（如 218V / 30 分钟）" class="cs-td" id="cs_td_' + no + '" value="' +
              escAttr(td0) + '" title="本轮实测读数（可空）" />' +
              // ⚠️ 判定区单独包一个 span：只有它需要「不换行 + 两枚 radio 水平并排」，
              //    包起来才能**独立于两侧输入框**定宽（flex 下做不到）。
              '<span class="cs-verdicts">' +
              '<label><input type="radio" class="libtag-ck u-wauto" name="cs_r_' + no + '" value="passed"' + (rv === 'passed' ? ' checked' : '') + ' /> 通过</label>' +
              '<label><input type="radio" class="libtag-ck u-wauto" name="cs_r_' + no + '" value="failed"' + (rv === 'failed' ? ' checked' : '') + ' /> 未过</label>' +
              '</span>' +
              // 🔴 备注语义（2026-10-10 使用者定义）：**该项在本次调试中需说明的其它事项**
              //    （如「第 2 次复测才通过，接触不良」「甲方代表在场确认」）。
              //    ⚠️ 刻意**不叫「备注」也不提示「填判定标准」** —— 判定标准归模板的「预期效果」，
              //    填错地方会导致两边内容不一致。placeholder 直接写清用途。
              '<input placeholder="本项需说明的其它事项（可空）" class="cs-note" id="cs_rn_' + no +
              '" value="' + escAttr(nt0) + '" title="该项在本次调试中需要说明的其它事项（不是判定标准）" />' +
              '</span></div>';
          }).join('')
        : '<div class="muted">该阶段在本设备无调试项快照。</div>') +
      // 🔴 2026-10-23（R-0213）：自由录入（手工建档）行加减 —— 行号 = 记录里的 item_no
      (freeForm
        ? '<div class="u-mt6"><button type="button" class="ghost sm" data-act="Commissioning.freeRowAdd">＋ 添加一项</button>' +
          '<span class="muted u-fs11 u-ml6">按行号记录（项1、项2…），可随时增删</span></div>'
        : '') + '</div>' +
      '<label>总结</label><textarea id="cs_rec_summary" placeholder="结论 / 遗留问题">' + esc(dr.summary || '') + '</textarea>' +
      '<div class="muted u-para u-fs12">该阶段<b>每一项都提交过、且各自最新一次都通过</b> → 「已完成」；' +
      '否则「进行中」（可继续提交，不算终态）。各阶段独立，互不阻塞。</div>' +
      // 🔴 2026-10-09b：勾选变化时实时显示「本轮提交 N 项」—— 提交项数会直接决定写入的
      //    明细与阶段能否收口，静默变化容易让人以为漏填。
      '<div class="muted u-fs12 u-mb8" id="cs_rec_counter"></div>' +
      // 🔴 2026-10-23：「打开调试指南」—— 与「取消」同行、**最左**（用户指定位置）。
      //    行尾两颗按钮靠 `fx1` 撑开保持右对齐；本按钮**初始置灰**，
      //    由 `_loadGuideBtn` 拉到指南后再解禁（无指南 ⇒ 保持置灰 + tooltip 说明去哪儿补传）。
      // ⚠️ 2026-12-16：`u-gap10` 只设 `--gap` 变量，只有 `.u-row*` 等类消费它；纯 `.d-flex` 上
      //    必须用 `u-g10`（直接 `gap:10px`）—— 否则 gap=0，「取消」与「提交本轮调试」紧贴。
      '<div class="d-flex u-g10 u-aic">' +
      '<button class="sm ghost" id="cs_guide_btn" disabled data-act="Commissioning.openGuide" data-args="' + escAttr(JSON.stringify([did])) + '">打开调试指南</button>' +
      '<span class="fx1"></span>' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitRecord" data-args="' + escAttr(JSON.stringify([did, stageItems.map(function(it){return it._no;}), stageId])) + '">提交本轮调试</button></div>', '860px');
    _loadGuideBtn(did);
    _recOnRowCkChange();
    // 机位空着 ⇒ 打开就把候选列表拉出来（默认不过滤、物料命中置顶）。
    // ⚠️ 只读态（已有在装件）不拉：那时列表没有可选的东西，拉一次纯属浪费请求。
    if (!((dev.asset_summary || {}).asset_code)) recAssetSearch('');
    document.querySelectorAll('.cs_it_ck').forEach(function (ck) {
      ck.addEventListener('change', _recOnRowCkChange);
    });
  }

  /** 逐项行「本轮调试」勾选变化后的**统一响应**（计数 + 右侧控件可编辑态）。
   *  ⚠️ 两件事绑在一个监听里、且**首次渲染也要调一次**（默认可能是不勾的「本轮不提交」态）——
   *     拆成两处调用迟早漏一处，表现为「打开弹窗时该灰的没灰」。
   */
  function _recOnRowCkChange() {
    _recUpdateCounter();
    _recSyncRowEnabled();
  }

  /** 🔴 2026-10-20（使用者）：未勾选的行 ⇒ **右侧控件一律不可编辑**。
   *
   *  语义依据（不是随手加的护栏）：`submitRecord` 只提交**勾选**的行（`R-0208` 起不再发
   *  `skip_item_nos`）⇒ 未勾的行右侧填什么都不写进记录，却看起来能填 ⇒ 白填一遍。
   *  置灰是把这个事实**提前说清**。
   *
   *  ⚠️ **禁用而不清值**：草稿（`_recDraft`）与切换阶段都靠读 `.value`，
   *     `disabled` 的 input 仍可读（只有表单提交不带 disabled 字段，而我们这里是前端 JS 取值）；
   *     清值会让「勾了填一半又取消勾选、再勾回来」丢数据。
   *  ⚠️ **只禁右侧，不禁行首方框本身** —— 否则取消勾选后就再也勾不回来。
   *  ⚠️ 选择器用 `.cs-td / .cs-note / .cs-verdicts input` 三个**语义类**，不靠位置下标
   *     （`children[n]` 那种写法一改结构就错位）。
   */
  function _recSyncRowEnabled() {
    document.querySelectorAll('.cs_it_ck').forEach(function (ck) {
      const row = ck.closest('.cs-itemrow');
      if (!row) return;
      const on = ck.checked;
      row.querySelectorAll('.cs-td, .cs-note, .cs-verdicts input').forEach(function (el) {
        el.disabled = !on;
      });
    });
  }

  /** 实时统计「本轮提交 / 不提交」项数，写进 `#cs_rec_counter`。 */
  function _recUpdateCounter() {
    const box = document.getElementById('cs_rec_counter');
    if (!box) return;
    const all = document.querySelectorAll('.cs_it_ck');
    let on = 0;
    all.forEach(function (ck) { if (ck.checked) on++; });
    const off = all.length - on;
    // ⚠️ 🔴 `R-0208`：措辞从「本轮实测 N 项，沿用上次结果 M 项」改为「**本轮不提交**」。
    //    旧措辞里的「沿用」是**首轮无意义**的概念（没有上一轮可沿用），且它正是使用者
    //    误解与后端 422 的源头；新口径下「不勾」= 这轮不提交该项，等后续轮次再补。
    box.textContent = off
      ? '本轮提交 ' + on + ' 项，其余 ' + off + ' 项本轮不提交（它们此前若未通过，阶段就还不能算「已完成」）。'
      : '本轮提交全部 ' + on + ' 项。';
  }

  /** 取该设备某项快照中属于 `stageId` 的子集（`stages` 含该 id；无标签则不算）。
   *  ⚠️ 与后端 `_items_of_stage` 同口径（数组 1-based 下标 = item_no）。 */
  function _stageItemsOf(items, stageId) {
    if (!Array.isArray(items)) return [];
    const out = [];
    items.forEach((it, i) => {
      if (!it || !Array.isArray(it.stages)) return;
      if (it.stages.indexOf(stageId) >= 0) out.push(Object.assign({}, it, { _no: i + 1 }));
    });
    return out;
  }

  /** 换阶段（下拉 change）：先存草稿，再就地重绘（A8 —— 不丢已填）。 */
  function stageSwitch(v) {
    const sid = parseInt(v, 10);
    if (!sid || isNaN(sid)) return;
    _recCollectDraft(S._recDid, S._recCurStage);
    _recRenderModal(sid);
  }

  /** 把当前弹窗里的已填内容收进草稿（切阶段/关闭前调用）。 */
  function _recCollectDraft(did, stageId) {
    if (did == null || stageId == null) return;
    // ⚠️ 2026-10-09：原判据是 `#cs_rec_loc`（安装位置输入框）—— 该框已删，
    //    改用**阶段下拉**（弹窗里恒存在的元素）判"弹窗是否还开着"。
    if (!$('#cs_rec_stage')) return;
    const dr = { summary: ($('#cs_rec_summary') || {}).value || '',
      performer_name: ($('#cs_rec_name') || {}).value || '',
      preCk: Array.prototype.every.call(document.querySelectorAll('.cs_pre_ck'), c => c.checked),
      results: {} };
    // ⚠️ 遍历**实际渲染出的** item_no（从 DOM 的 name 属性反解），而不是 `1..N`：
    //    ① item_no 是设备全局下标、可能不连续（如 [2, 5]）；
    //    ② 原实现「遇到第一个未 checked 就 break」依赖「每组 radio 必有一个 checked」
    //       这一隐式不变量 —— 将来加「未填项」选项态时会**提前 break 丢掉后续项的草稿**。
    const seen = {};
    Array.prototype.forEach.call(document.querySelectorAll('input[type="radio"][name^="cs_r_"]'), function (el) {
      const m = /^cs_r_(\d+)$/.exec(el.name);
      if (m) seen[m[1]] = true;
    });
    Object.keys(seen).forEach(function (k) {
      const sel = document.querySelector('input[name="cs_r_' + k + '"]:checked');
      const ck = document.querySelector('.cs_it_ck[data-no="' + k + '"]');
      // ⚠️ 2026-10-09b：连**勾选态**一起存 —— 否则切阶段回来会把用户手动勾上的
      //    「复测」项重置回默认（上次通过的又变成不勾）。
      dr.results[k] = { result: sel ? sel.value : 'passed',
        note: ($('#cs_rn_' + k) || {}).value || '',
        // 🔴 2026-10-10：实测数据一并进草稿（否则切阶段回来填的读数丢失）
        test_data: ($('#cs_td_' + k) || {}).value || '',
        skip: ck ? !ck.checked : false };
    });
    // 🔴 2026-10-23（R-0213）：自由录入行（手工建档）—— 项名 + 结果 + 实测 + 备注存
    //    `dr.free` 数组（与 `dr.results` 并存：快照路径读 results，自由路径读 free）。
    const freeInputs = document.querySelectorAll('.cs-fname');
    if (freeInputs.length) {
      dr.free = [];
      freeInputs.forEach(function (inp) {
        const k = inp.id.replace('cs_fn_', '');
        const sel = document.querySelector('input[name="cs_r_' + k + '"]:checked');
        dr.free.push({ name: inp.value,
          result: sel ? sel.value : 'passed',
          note: ($('#cs_rn_' + k) || {}).value || '',
          test_data: ($('#cs_td_' + k) || {}).value || '' });
      });
    }
    S._recDraft[did + ':' + stageId] = dr;
  }

  /** 🔴 2026-10-23（R-0213）：自由录入（手工建档）**加一行** —— 先收草稿再追加重绘，
   *    与 stageSwitch 同一套路（不丢已填）。 */
  function freeRowAdd() {
    _recCollectDraft(S._recDid, S._recCurStage);
    const key = S._recDid + ':' + S._recCurStage;
    const dr = S._recDraft[key] || {};
    dr.free = (dr.free || []).concat([{ name: '', result: 'passed', note: '', test_data: '' }]);
    S._recDraft[key] = dr;
    _recRenderModal(S._recCurStage);
  }
  /** 🔴 2026-10-23（R-0213）：自由录入**删一行**并重排为连续 1..N（项号是每轮自报的
   *    标签，连续更利阅读）；至少保留一行（后端 `items` min_length=1）。 */
  function freeRowDel(no) {
    _recCollectDraft(S._recDid, S._recCurStage);
    const key = S._recDid + ':' + S._recCurStage;
    const dr = S._recDraft[key] || {};
    const rows = (dr.free || []).filter((_, i) => i + 1 !== +no);
    if (!rows.length) { toast('至少保留一行调试项'); return; }
    dr.free = rows;
    S._recDraft[key] = dr;
    _recRenderModal(S._recCurStage);
  }

  // 🔴 审计 P4-6（2026-10-03 修复）：`submitRecord` / `submitRecordEdit` 原先**无防抖**
  //   ⇒ 双击「提交」会连发两次 POST ⇒ **第二次写入第二条同阶段记录**
  //   （后端按 `(device, stage, …)` 判重也不覆盖「同一阶段多轮记录」这一合法语义，
  //   所以这是**静默产生脏数据**，界面上看不出来）。
  //   ⚠️ 用模块级 `_submitLock` 而非禁用按钮：按钮禁用要改渲染逻辑，而弹窗是 openModal
  //   动态生成的；锁在**函数入口 + finally** 最不易漏（`return` 早退也会解锁）。
  let _submitLock = false;

  async function submitRecord(did, itemNos, stageId) {
    if (_submitLock) { toast('正在提交，请勿重复点击'); return; }
    _submitLock = true;
    try {
      await _submitRecordInner(did, itemNos, stageId);
    } finally {
      _submitLock = false;
    }
  }

  async function _submitRecordInner(did, itemNos, stageId) {
    // v2.4 门禁：有前置条件则必须逐条勾选「已确认」才可提交（纯确认，不进记录）
    const preCks = document.querySelectorAll('.cs_pre_ck');
    for (const ck of preCks) { if (!ck.checked) { toast('请先逐条确认全部调试前置条件'); return; } }
    const items = [];
    // 🔴 P1-7（2026-10-03 修复）：`itemNos` 由「阶段内数量」改为**实际的 item_no 列表**
    //    （= 设备 items 数组的 1-based 下标，见 `_stageItemsOf` 的 `_no`）。
    //    原实现 `for (let i = 1; i <= itemCount; i++)` 发的是**阶段内序号**，
    //    而后端 `_items_of_stage` 要的是**设备全局下标** ⇒ 多阶段设备恒 422。
    const nos = Array.isArray(itemNos) ? itemNos : [];
    // 🔴 2026-10-23（R-0213）：有 `.cs-fname` 输入框 = 自由录入弹窗（手工建档设备）
    const freeModal = !!document.querySelector('.cs-fname');
    // 🔴 2026-10-20（`R-0208`）语义改写：**取消勾选 = 本轮不提交该项**，不再发
    // `skip_item_nos`。旧语义是「沿用上一轮结果」，它要求该项在上一轮必须已通过 ——
    // 首轮没有任何可沿用的项 ⇒ 使用者想「这轮只调一部分」会被后端 422 拒绝
    // （真实案例：QSH-1 首轮只想调 1 项，被「以下项上一轮未通过，必须本轮重新调试」挡住）。
    // 新口径下「这轮不测这一项」是**合法且正常**的：该项只是**尚未达标**，
    // 阶段结论由后端按跨轮累积算（该项等后续轮次补上即可）。
    for (const i of nos) {
      const ck = document.querySelector('.cs_it_ck[data-no="' + i + '"]');
      // ⚠️ 找不到勾选框 = 老缓存/异常 DOM ⇒ 按"本轮调试"处理（保守：宁多测不少测）
      if (ck && !ck.checked) continue;
      const sel = document.querySelector('input[name="cs_r_' + i + '"]:checked');
      const note = ($('#cs_rn_' + i) || {}).value ? $('#cs_rn_' + i).value.trim() : '';
      // 🔴 2026-10-10（迁移 0078）：**实测数据**在调试端逐项录（模板里没有这个量）。
      const td = ($('#cs_td_' + i) || {}).value ? $('#cs_td_' + i).value.trim() : '';
      const row = { item_no: i, result: sel ? sel.value : 'passed',

                   note: note || null, test_data: td || null };
      if (freeModal) {
        // 🔴 R-0213：自由录入项名**必填** —— 后端缺名会退化存成「项N」，
        //    名称是自由录入项的唯一标识，静默退化等于白报。
        const nm = ($('#cs_fn_' + i) || {}).value ? $('#cs_fn_' + i).value.trim() : '';
        if (!nm) { toast('请填写第 ' + i + ' 行的调试项名称'); return; }
        row.name = nm;
      }
      items.push(row);
    }
    // ⚠️ 一行都不提交 ⇒ 后端 `items` min_length=1 会 422（Pydantic 原文，用户看不懂）⇒ 前端先拦
    if (!items.length) { toast('请至少勾选并提交一项调试结果'); return; }
    if (stageId == null || isNaN(stageId)) { toast('请选择调试阶段'); return; }
    // ⚠️ 2026-10-09：不发 `install_location` —— 安装位置已彻底移出调试记录（列已删）。
    //    理由：位置是**设备属性**且装好后固定，逐轮填/逐轮存都属冗余。
    const body = { stage_id: +stageId, items: items, summary: $('#cs_rec_summary').value.trim() || null };
    // ⚠️ **不再发 `skip_item_nos`**（`R-0208`）：该字段已被后端降级为兼容字段（忽略）。
    //    前端若继续发，会让旧版服务端按「沿用必须上一轮 passed」处理而拒（跨版本不兼容）。
    // 🔴 2026-10-09：不再发 `performed_by` —— 提交人由**服务端**从登录账号取（恒有值）。
    //    这里只发「配合调试单位/人员」，多个单位/人员必须用 `/` 分隔（后端 422 兜底校验）。
    const pname = $('#cs_rec_name').value.trim();
    if (pname) body.performer_name = pname;
    // 2026-12-15（用户二次拍板，推翻当天早些时候的 v1.6.2「选填」）：**严格二选一** ——
    //    机位空着时必须扫我方实物码（同事务装配并归属新段）或勾「非本公司采购」（标外部）；
    //    **都不选 / 都选**都在前端显式拦下，不再静默取舍（后端 schema 与路由另有兜底）。
    //    机位有件时这两个控件根本不渲染 ⇒ 一个字段都不发（后端写当前段）。
    const asmEl = $('#cs_rec_asset');
    const extEl = $('#cs_rec_ext');
    if (asmEl) {
      const asmCode = asmEl.value ? String(asmEl.value).trim() : '';
      const ext = !!(extEl && extEl.checked);
      if (asmCode && ext) { toast('实物码与「非本公司采购」只能二选一'); return; }
      if (!asmCode && !ext) { toast('请扫实物码，或勾选「非本公司采购（无实物码）」'); return; }
      if (asmCode) body.asset_code = asmCode;
      else body.external = true;
    }
    try {
      await api('/commissioning/devices/' + did + '/records', { method: 'POST', body: JSON.stringify(body) });
      toast('调试记录已提交', true);
      delete S._recDraft[did + ':' + stageId];   // 提交成功 ⇒ 清草稿
      closeModal();
      await refreshDevices();
    } catch (e) {
      // v3.0 跳阶段确认（R-0161 §12.9 A6 / 刀 4）：前置未通过时后端回 409 SKIP_CONFIRM_REQUIRED。
      // ⚠️ `soft` 与 `warn` 共用这一条路径（后端两者都要求 `confirm_skip`）；区别在于 `warn` 是
      //    显式配置的"需确认"语义、`soft` 是默认兜底 —— 前端文案按当前阶段的 depend_mode 区分。
      if (/SKIP_CONFIRM_REQUIRED/.test(e.message || '')) {
        // 🔴 2026-10-20（使用者指正，原渲染成「当前阶段「」」空名）：阶段名原先只从
        //    `S.stages` 取，而它是**模板页选项目时**才加载的阶段字典（`loadStages`）——
        //    从台账页直接点「提交调试」时 `S.projectId` 为空 ⇒ 该数组是空的 ⇒ 名字渲染成空。
        //    真源应是**本弹窗已经握在手里的进度数据** `S._recProg`（`/devices/{id}/stages`
        //    的行，自带 `name` / `depend_mode` / `prev_name`），`S.stages` 只当兜底。
        //    ⚠️ 注意两处 key 不同：进度行是 `stage_id`，阶段字典是 `id`。
        const st = ((S._recProg || {}).stages || []).find(x => x.stage_id === +stageId)
          || (S.stages || []).find(x => x.id === +stageId) || {};
        const stName = st.name || ('#' + stageId);   // 兜底到 id，别再渲染成空括号
        const prevTxt = st.prev_name ? ('前置阶段「' + st.prev_name + '」') : '前置阶段';
        const msg = '当前阶段「' + stName + '」的' + prevTxt + '尚未通过。' +
          (st.depend_mode === 'warn'
            ? '本阶段配置为「需确认」——确认要跳过前置阶段、直接提交本轮调试吗？'
            : '确认要跳过前置阶段、直接提交本轮调试吗？');
        const ok = await confirmOverlay(msg);
        if (!ok) return;
        try {
          await api('/commissioning/devices/' + did + '/records',
            { method: 'POST', body: JSON.stringify(Object.assign({}, body, { confirm_skip: true })) });
          toast('调试记录已提交（已确认跳阶段）', true);
          delete S._recDraft[did + ':' + stageId];
          closeModal();
          await refreshDevices();
        } catch (e2) { toast(e2.message); }
        return;
      }
      toast(e.message);
    }
  }

  /** 设备详情「更换历史」（§7.4，v1.5）：`第 1 件 → 码 A（装 / 卸，原因）`、`第 2 件 → 码 B（在装）`。
   *
   *  每行带「打印该件凭证」= 打印模块的独立入口（`scope=segments`，与资产页那个按钮
   *  **同一实现**）—— 这是换下件凭证的第二个发现入口：从台账找到这台机器，看它换过哪些件。
   *  ⚠️ 空历史**不渲染该区块**（没换过的设备上出现一个空表只会占位置）。
   *  ⚠️ 按钮权限与端点同口径（`require_any(:read, :report)`）：无 `commissioning:read`
   *     的人连这个弹窗都打不开（记录列表本身就要该权限），故不再额外判。 */
  async function _assetHistoryHtml(did) {
    let h;
    try { h = await api('/commissioning/devices/' + did + '/asset-history'); }
    catch (e) { return ''; }                       // 取不到就当没有（不阻断记录弹窗）
    const segs = (h && h.segments) || [];
    if (!segs.length) return '';
    return '<div class="u-para"><b>更换历史</b>' +
      (h.segment_count > 1 ? '<span class="muted u-fs12">（共 ' + h.segment_count + ' 件）</span>' : '') +
      '<div class="u-scroll"><table class="tbl"><thead><tr>' +
      '<th class="u-w90">件序</th><th>实物码</th><th>物料</th><th class="u-w160">装入</th>' +
      '<th class="u-w220">换下</th><th class="u-w120">操作</th></tr></thead><tbody>' +
      segs.map(sg => '<tr>' +
        '<td class="u-nowrap">第 ' + sg.seq + ' 件' + (sg.is_current ? ' <span class="pill ok">当前</span>' : '') + '</td>' +
        '<td class="u-nowrap">' + esc(sg.asset_code || '—') + '</td>' +
        '<td>' + esc([sg.material_code, sg.material_name].filter(Boolean).join(' ')) + '</td>' +
        '<td class="u-nowrap">' + esc(global.fmtDt(sg.installed_at)) +
          (sg.installed_by_name ? '<div class="muted u-fs11">' + esc(sg.installed_by_name) + '</div>' : '') + '</td>' +
        '<td class="u-fs12">' + (sg.removed_at
          ? esc(global.fmtDt(sg.removed_at)) + (sg.remove_reason ? '<div class="muted u-fs11">' + esc(sg.remove_reason) + '</div>' : '')
          : '<span class="muted">在装</span>') + '</td>' +
        '<td><button class="sm ghost" data-act="Commissioning.printSegments" data-args="' +
          escAttr(JSON.stringify([[sg.id]])) + '">打印该件凭证</button></td></tr>').join('') +
      '</tbody></table></div></div>';
  }

  /** 打开实物码详情（懒加载 asset.js 后再调，见 `_assetCell` 的注释）。 */
  async function openAssetDetail(aid) {
    try { await global.lazyLoad('/ui/js/asset.js'); }
    catch (e) { toast('实物码模块加载失败，请刷新页面后重试'); return; }
    if (global.Asset && global.Asset.openAsset) return global.Asset.openAsset(aid);
    toast('实物码模块未就绪（Asset.openAsset 不可用）');
  }

  /** 换下件凭证入口（§7.6 实现要点 B 第 8 条 ②）：交给打印模块的独立入口。
   *  ⚠️ 不另写渲染 —— 复用的就是资产页那个按钮的同一套（`CPrint.openSegments`），
   *     否则「取最新」的口径要修两遍、必漏一处。 */
  async function printSegments(ids) {
    const list = (ids || []).map(Number).filter(n => n > 0);
    if (!list.length) { toast('没有可打印的装配段'); return; }
    try { await global.lazyLoad('/ui/js/commissioning_print.js'); }
    catch (e) { toast('打印模块加载失败，请刷新页面后重试'); return; }
    if (!global.CPrint || !global.CPrint.openSegments) {
      toast('打印模块未就绪（CPrint.openSegments 不可用）');
      return;
    }
    await global.CPrint.openSegments(list, { mode: 'record' });
  }

  async function openRecords(did) {
    // 🔴 审计 P4-5（2026-10-03 修复）：`recs` 的 fetch 原先**无 try/catch**
    //   （而紧邻的 `prog` 有）⇒ 403/500 时抛错 ⇒ `openModal` 根本不执行
    //   ⇒ **弹窗不打开、界面无任何提示**（用户看到「点了没反应」）。
    //   ⚠️ 本函数是**弹窗入口**，失败时必须自己给可见提示（`prog` 那行是「可选增强」，
    //   拿不到就降级为空进度条，所以它可以静默 —— 两者性质不同，不能照抄）。
    let recs;
    // F3-08：记录翻页拉全（此前默认 200 条/页，更早轮次静默截断）
    try { recs = await apiAll('/commissioning/devices/' + did + '/records'); }
    catch (e) { toast('调试记录加载失败：' + ((e && e.message) || e)); return; }
    const dev = await deviceMeta(did);
    if (!dev) return;   // F3-07
    // v3.0：阶段进度条（A4 —— reopen 按阶段）。
    let prog = null;
    try { prog = await api('/commissioning/devices/' + did + '/stages'); } catch (e) { prog = null; }
    const stageBar = _stageBarHtml(prog, did, dev);
    const rows = (recs || []).map((r, idx) => {
      const isLatest = idx === 0;
      const it = (r.items || []).map(x => '<tr><td>' + x.item_no + '</td><td>' + esc(x.item_name) + '</td>' +
        // 🔴 2026-10-10：实测数据**独占一列**（迁移 0078）—— 它是「这次测到什么」的凭据，
        //    与「备注」（补充说明）不同列，混在一列会让读数被文字淹没。
        '<td>' + (x.test_data ? esc(x.test_data) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + (x.result === 'passed' ? '<span class="pill ok">通过</span>' : '<span class="pill bad">未过</span>') + '</td>' +
        '<td>' + esc(x.note || '') + '</td></tr>').join('');
      return '<div class="card u-mb10 u-p12">' +
        // 🔴 2026-10-21（R-0214，使用者：「更正、删除本轮两个按钮挨着下面表格的框了，
        //   不好看留点空隙」）：按钮行与下方总结/表格之间补 u-mb6 —— 无总结时按钮行
        //   原本直接贴 `.tbl-scroll` 表格顶边框。
        '<div class="d-flex u-g10 u-aic u-fww u-mb6">' +
        '<b>' + esc(r.record_no) + '</b>' + pill(r.result) +
        (r.stage_name ? '<span class="pill">' + esc(r.stage_name) + '</span>' : '') +
        '<span class="muted">' + esc(r.performer_display || r.performer_name || '') + '</span>' +
        '<span class="muted">' + esc(global.fmtDt(r.performed_at)) + '</span>' +
        // ⚠️ 2026-10-09：不再显示安装位置（记录表已删该列）—— 位置固定、是设备属性
        '<span class="fx1"></span>' +
        (canWrite() ? '<button class="sm ghost" data-act="Commissioning.openRecordEdit" data-args="' + escA(JSON.stringify([r.id, did])) + '">更正</button>' : '') +
        (canWrite() && isLatest ? '<button class="sm ghost" data-act="Commissioning.deleteRecord" data-args="' + escA(JSON.stringify([r.id, did])) + '">删除本轮</button>' : '') +
        '</div>' +
        // 🔴 2026-10-20（R-0209）：总结**醒目化**。数据链路本就通（提交弹窗有总结输入框、
        //    后端有存、GET 列表有回传，DB 实测 CR-007 端到端无误），但旧样式是 12px
        //    弱化灰字，使用者实机看不出「每轮的总结显示了」。改：带「总结」标签 +
        //    基准字号（u-fs13）+ u-prewrap 保留 textarea 里的换行
        //    （禁内联样式 ⇒ pre-wrap 走 index.css 的 .u-prewrap 工具类）。
        (r.summary ? '<div class="u-para u-fs13 u-prewrap u-m6hvar"><b class="muted">总结：</b>' +
          esc(r.summary) + '</div>' : '') +
        '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>#</th><th>调试项</th><th>实测数据</th><th>结果</th><th>备注</th></tr></thead><tbody>' +
        (it || '<tr><td colspan="5" class="muted">无明细</td></tr>') + '</tbody></table></div>' +
        '<div id="cs_att_' + r.id + '"></div>' +
        '<div id="cs_att_btn_' + r.id + '" class="u-mt6"><button class="ghost sm" data-act="Commissioning.loadRecordAtts" data-args="' +
          escA(JSON.stringify([r.id, did])) + '">查看附件</button></div></div>';
    }).join('');
    // 设备级「重开全部已通过阶段」保留（A4：不带 stage_id ⇒ 全重开）；
    // 阶段级重开在进度条每个 passed 阶段旁。
    const anyPassed = prog && (prog.stages || []).some(s => s.state === 'passed' && s.can_write);
    const asmHis = await _assetHistoryHtml(did);
    openModal('<h3>调试记录 · ' + esc(dev.code || '') + '（最新在前）</h3>' +
      stageBar + asmHis +
      (rows || '<div class="muted">暂无记录。状态待调试设备可从台账「调试」发起。</div>') +
      (canWrite() && anyPassed && !dev.is_frozen ?
        '<div class="u-mt8"><button class="sm" data-act="Commissioning.reopen" data-args="' + escA(JSON.stringify([did])) + '">重新打开全部已通过阶段（复测）</button></div>' : '') +
      '<div class="d-flex u-row-end u-gap10"><button class="ghost sm" data-act="closeModal">关闭</button></div>', '900px');
    // F3-08：附件区改为按需加载（点「查看附件」才请求）—— 不再打开弹窗就对每条记录各发一次请求（N+1）。
  }

  /** 阶段进度条（A4/A8/B8）：固定槽位、每阶段一小块（点 + 名 + 状态），
   *  `passed` 且 `can_write` 时旁边给「重开」。
   *  ⚠️ **不因状态文字长短改变列宽**：用 `.cs-stages` 容器 + 每块固定最小宽（B8/§4.3 同族）
   *      ⇒ 渲染两态（有/无重开按钮）都不会让相邻块跳动。 */
  function _stageBarHtml(prog, did, dev) {
    if (!prog || !(prog.stages || []).length) return '';
    // ⚠️ 六态文案（§12.10.1）：🔴 **「进行中」不要叫「失败」** —— 使用者心智里"调不通"
    //    是过程的一部分，"失败"字面像终态。⇒ `failed`（最近一轮未全通过）与
    //    `in_progress`（reopen 后待重填）**都显示「进行中」**，且都用 `warn` 黄
    //    （不用 `bad` 红 —— 红只留给真正的终态问题）。
    //    ⚠️ 库里仍存 `failed`（`ck_cr_result` 约束不可动）⇒ **只在文案层换词**。
    const stMap = { passed: ['ok', '已完成'], failed: ['warn', '进行中'], blocked: ['warn', '待前置'],
      ready: ['', '可调试'], in_progress: ['warn', '进行中'], skipped: ['', '已停用'] };
    const blocks = prog.stages.map(s => {
      const m = stMap[s.state] || ['', s.state];
      const reopen = (s.state === 'passed' && s.can_write)
        ? '<button class="ghost sm u-ml6" data-act="Commissioning.reopenStage" data-args="' +
          escA(JSON.stringify([did, s.stage_id])) + '" title="只重开该阶段">重开</button>' : '';
      // ⚠️ 前置已停用（§12.10.2）：不再构成通过条件 ⇒ 不会被"待前置"挡住。
      //    这里点明原因，避免用户对着"前置没过却能调"发呆。
      //    ⚠️ 用 `sort_prev_name`（**始终**回填）而非 `prev_name`（后端只在 `blocked`
      //       时才填 —— 停用后 state 已变 ready，`prev_name` 会是空，提示就丢了）。
      const pn = s.sort_prev_name;
      const prevTip = pn
        ? '（前置：' + pn + (s.prev_inactive ? ' · 已停用、不再阻挡' : '') + '）' : '';
      return '<span class="cs-stage-blk">' +
        '<span class="pill ' + m[0] + '">' + esc(m[1]) + '</span>' +
        '<span class="cs-stage-nm" title="' + escAttr(s.name) + escAttr(prevTip) + '">' + esc(s.name) + '</span>' +
        reopen + '</span>';
    }).join('');
    const hint = prog.no_stage_hint
      ? '<div class="muted u-fs12 u-mb6">' +
        // 🔴 2026-10-23（R-0213）：手工建档设备已可自由录入调试，别再显示「无阶段可调试」
        (_recIsFreeForm(dev)
          ? '该设备为手工建档（无调试项快照）：可从台账点「调试」按轮自由录入调试项。'
          : '该设备暂无阶段可调试（各启用阶段都无调试项）') + '</div>' : '';
    return hint + '<div class="cs-stages u-mb10">' + blocks + '</div>';
  }

  async function openRecordEdit(rid, did) {
    // 简化更正：整体替换 items（保留名称快照服务端处理）
    const rec = (await apiAll('/commissioning/devices/' + did + '/records')).find(x => x.id === rid);   // F3-08
    if (!rec) return;
    const it = (rec.items || []).map(x => '<div class="d-flex u-g8 u-aic mv6h">' +
      '<span class="u-flex1">' + esc(x.item_name) + '</span>' +
      // 🔴 2026-10-10：更正时也能改实测数据（整体替换 items）
      // ⚠️ 这里用 `.cs-td-fixed`（定宽）而不是 `.cs-td`（`width:100%`，为 grid 轨道而生）
      //    —— 本行是**单行 flex**，`width:100%` 会把整行撑破。
      '<input class="cs-td-fixed" id="cs_xtd_' + x.item_no + '" value="' + escAttr(x.test_data || '') +
      '" placeholder="实测数据" title="本轮实测读数（可空）" />' +
      '<label><input type="radio" name="cs_x_' + x.item_no + '" value="passed"' + (x.result === 'passed' ? ' checked' : '') + ' /> 通过</label>' +
      '<label><input type="radio" name="cs_x_' + x.item_no + '" value="failed"' + (x.result === 'failed' ? ' checked' : '') + ' /> 未过</label>' +
      '<input class="u-w170" id="cs_xn_' + x.item_no + '" value="' + escAttr(x.note) +
      '" placeholder="需说明的其它事项" title="该项需要说明的其它事项（不是判定标准）" /></div>').join('');
    openModal('<h3>更正调试记录 ' + esc(rec.record_no) + '</h3>' +
      '<div class="muted u-para u-fs12">修订留痕：整体替换调试项结果；若为最新一轮将同步刷新设备状态。</div>' +
      // ⚠️ 2026-10-09：安装位置**整块移除**（记录表已无该列）。位置固定、属设备属性，
      //    要改请到「设备台账 → 编辑设备台账」。
      it +
      '<label>总结</label><textarea id="cs_x_summary">' + esc(rec.summary || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitRecordEdit" data-args="' + escA(JSON.stringify([rid, did])) + '">保存更正</button></div>', '820px');
  }
  async function submitRecordEdit(rid, did) {
    if (_submitLock) { toast('正在提交，请勿重复点击'); return; }
    _submitLock = true;
    try {
      await _submitRecordEditInner(rid, did);
    } finally {
      _submitLock = false;
    }
  }

  async function _submitRecordEditInner(rid, did) {
    const items = [];
    document.querySelectorAll('input[name^="cs_x_"]:checked').forEach(r => {
      const no = +r.name.replace('cs_x_', '');
      const note = $('#cs_xn_' + no).value.trim();
      const td = $('#cs_xtd_' + no) ? $('#cs_xtd_' + no).value.trim() : '';
      items.push({ item_no: no, result: r.value, note: note || null, test_data: td || null });
    });
    items.sort((a, b) => a.item_no - b.item_no);
    // ⚠️ 2026-10-09：不发 `install_location`（该列已从记录表删除）
    const body = { items: items, summary: $('#cs_x_summary').value.trim() || null };
    try {
      await api('/commissioning/records/' + rid, { method: 'PATCH', body: JSON.stringify(body) });
      toast('已更正', true); closeModal();
      await refreshDevices();
    } catch (e) { toast(e.message); }
  }
  async function deleteRecord(rid, did) {
    const ok = await confirmOverlay('删除该设备最近一轮调试记录？\n删除后设备状态回退到前一轮；有附件的记录不可删。');
    if (!ok) return;
    try {
      const r = await api('/commissioning/records/' + rid, { method: 'DELETE' });
      toast('已删除，设备状态 → ' + (r.device_status || 'pending'), true);
      closeModal();
      await refreshDevices();
    } catch (e) { toast(e.message); }
  }

  // ---- 附件（owner_type=commissioning_record，Q2；读闸=记录→设备→节点 ACL 由后端把关）----
  /** F3-08：按需加载某条记录的附件区（并移除「查看附件」按钮）。 */
  async function loadRecordAtts(rid, did) {
    await loadAttSection(rid, did);
    const btn = $('#cs_att_btn_' + rid); if (btn) btn.remove();
  }
  async function loadAttSection(rid, did) {
    const box = $('#cs_att_' + rid); if (!box) return;
    try {
      const rows = await apiAll('/attachments?owner_type=commissioning_record&owner_id=' + rid);
      const list = (rows || []).map(a => {
        const del = canWrite()
          ? '<button class="sm ghost u-mla" data-act="Commissioning.delAttachment" data-args="' + escA(JSON.stringify([a.id, rid, did])) + '">删除</button>'
          : '';
        return '<div class="d-flex u-g8 u-aic u-fs12">' +
          '<a href="' + escA(up(a.url)) + '" target="_blank" rel="noopener">📎 ' + esc(a.original_name) + '</a>' +
          '<span class="muted">' + fmt(a.size) + ' B</span>' + del + '</div>';
      }).join('');
      box.innerHTML = (rows || []).length
        ? '<div class="u-para"><b>附件（' + (rows || []).length + '）</b></div>' + list +
          (canWrite() ? '<div class="u-mt6"><input type="file" multiple data-act="Commissioning.uploadAtts" data-ev="change" data-args="' + escA(JSON.stringify(['$el', rid, did])) + '"/></div>' : '')
        : (canWrite() ? '<div class="u-para u-fs12 u-cmuted"><b>附件</b>（无，可上传验收单/现场照片）' +
          '<div class="u-mt6"><input type="file" multiple data-act="Commissioning.uploadAtts" data-ev="change" data-args="' + escA(JSON.stringify(['$el', rid, did])) + '"/></div></div>' : '');
    } catch (e) { /* 附件区失败不阻断 */ }
  }
  async function uploadAtts(inp, rid, did) {
    const files = Array.from(inp.files || []);
    if (!files.length) return;
    // 一次选择 = 一个批次（2026-12-17）：逐文件请求共用批号（见后端 att_upload._resolve_batch_id）
    const qs = new URLSearchParams({ owner_type: 'commissioning_record', owner_id: rid, category: '调试记录', batch_id: global.newBatchId() }).toString();
    try {
      for (const f of files) await apiFile('/attachments?' + qs, f, 'files');
      toast('已上传 ' + files.length + ' 个附件', true);
      inp.value = '';
      loadAttSection(rid, did);
    } catch (e) { toast(e.message); }
  }
  async function delAttachment(aid, rid, did) {
    const ok = await confirmOverlay('删除该附件？');
    if (!ok) return;
    try { await api('/attachments/' + aid, { method: 'DELETE' }); toast('已删除', true); loadAttSection(rid, did); }
    catch (e) { toast(e.message); }
  }

  // ---- 设备调试指南（owner_type=commissioning_guide，2026-10-23）----
  // 归属口径：**指南挂在设备上**（owner_id = device.id）。批量生成时一个 PDF → 每台设备
  // 一条归属行；物理文件按 sha256 内容寻址**只存一份**（后端 D25），故同批 N 台不重复占盘。
  // 上传即自动挂来源标签「调试资料 / 调试指南」进资料库（后端 archive_tags 收口，前端不传 tags）。
  const _GUIDE_OWNER = 'commissioning_guide';
  const _guideUrl = {};   // deviceId -> 预览 url（会话级缓存；登出由 CommissioningReset 清空）
  function _isPdfName(f) { return !!f && /\.pdf$/i.test(String(f.name || '')); }
  function _fmtSize(n) {
    if (n == null) return '未知大小';
    if (n < 1024) return n + 'B';
    if (n < 1024 * 1024) return Math.round(n / 1024) + 'KB';
    return (n / 1024 / 1024).toFixed(1) + 'MB';
  }
  /** 当前弹窗选的指南方式：'none' / 'reuse' / 'upload'（radio 组 name = cs_<scope>_guide_mode）。 */
  function _guideMode(scope) {
    const el = document.querySelector('input[name="cs_' + scope + '_guide_mode"]:checked');
    return el ? el.value : 'none';
  }
  /** radio 切换联动：只有被选中的那个控件可用（避免"两个都填了"的歧义）。 */
  function guideMode(scope) {
    const m = _guideMode(scope);
    const pool = $('#cs_' + scope + '_guide_pool'), file = $('#cs_' + scope + '_guide');
    if (pool) pool.disabled = (m !== 'reuse');
    if (file) file.disabled = (m !== 'upload');
  }
  /** 填充「复用已有指南」下拉（后端按 storage_key 去重 ⇒ 同一份文件只出现一条）。
   *  ⚠️ 一次只取一页（2026-10-27 起端点支持 limit/offset）：此前不传 limit = 全表回包，
   *     池越大越慢。超出这页时补一条「另有 N 份」的提示，不再静默少项。
   *     后端按 id 倒序返回 ⇒ 被截掉的是**较早**的，最近上传的始终在。 */
  async function _fillGuidePool(selId) {
    const sel = $('#' + selId); if (!sel) return;
    try {
      const page = await apiPage('/attachments/pool?owner_type=' + _GUIDE_OWNER, { limit: 1000, offset: 0 });
      const list = page.rows || [];
      const more = Math.max(0, (page.total || 0) - list.length);
      sel.innerHTML = list.length
        ? list.map(function (a) {
            return '<option value="' + a.id + '">' + esc(String(a.original_name || ('指南#' + a.id))) +
                   '（' + _fmtSize(a.size) + '）</option>';
          }).join('') + (more > 0
            ? '<option value="" disabled>…另有 ' + more + ' 份较早的指南未列出</option>'
            : '')
        : '<option value="">（暂无可复用的指南）</option>';
      sel.disabled = true;   // 默认「不挂指南」，选中 reuse 时由 guideMode 解禁
    } catch (e) {
      // 池拉不到不影响建档：仍可上传新文件（不弹错，避免把一次无关失败挡在前面）
      sel.innerHTML = '<option value="">（暂无可复用的指南）</option>';
    }
  }
  /**
   * 为若干设备挂调试指南 —— **无论多少台都是一次请求**（2026-10-23 用户拍板）。
   *
   * - `poolId` 非空 ⇒ `POST /attachments/bind`：**零字节上传**，后端复制行 + 继承清洗结果；
   * - 否则 ⇒ 一次 `apiFile` 带 `owner_ids=全部设备 id`：字节只传一次，
   *   物理文件按内容寻址只存一份（`D25`），后端为每台各建一条归属行。
   *
   * ⚠️ 与"逐台上传"的旧实现区别：旧实现 N 台 = N 次全量 HTTP 上传 + N 次入队清洗。
   * @returns {number} 实际挂上的条数（0 = 未挂）
   */
  async function _bindGuide(devIds, file, poolId) {
    const ids = (devIds || []).filter(function (x) { return x != null; });
    if (!ids.length) return 0;
    if (poolId) {
      const rows = await api('/attachments/bind', {
        method: 'POST',
        body: JSON.stringify({
          source_attachment_id: +poolId, owner_type: _GUIDE_OWNER,
          owner_ids: ids, category: '调试指南',
        }),
      });
      return (rows || []).length;
    }
    if (!file) return 0;
    if (!_isPdfName(file)) { toast('调试指南只支持 PDF 文件'); return 0; }
    const qs = new URLSearchParams({
      owner_type: _GUIDE_OWNER, owner_ids: ids.join(','), category: '调试指南',
    }).toString();
    const rows = await apiFile('/attachments?' + qs, file, 'files');
    return (rows || []).length;
  }
  /** 调试窗口底行按钮：拉该设备的指南 → 有则解禁并缓存预览 url，无则保持置灰 + 说明。 */
  async function _loadGuideBtn(did) {
    const btn = $('#cs_guide_btn'); if (!btn) return;
    btn.disabled = true; btn.title = '正在检查调试指南…';
    try {
      const rows = await api('/attachments?owner_type=' + _GUIDE_OWNER + '&owner_id=' + did);
      const a = (rows && rows.length) ? rows[rows.length - 1] : null;
      if (a && a.url) {
        _guideUrl[did] = a.url;
        btn.disabled = false;
        btn.title = '打开《' + (a.original_name || '调试指南') + '》';
      } else {
        btn.disabled = true;
        btn.title = '该设备尚未上传调试指南（可在「批量生成设备 / 手工建档」时上传）';
      }
    } catch (e) { btn.disabled = true; btn.title = '调试指南加载失败'; }
  }
  function openGuide(did) {
    const url = _guideUrl[did];
    if (!url) { toast('该设备尚未上传调试指南'); return; }
    window.open(up(url), '_blank', 'noopener');
  }

  // ================= 模板与分类 =================
  // ---- 调试阶段字典（v3.0 A7 定案：放模板页签下，与模板/分类同类） ----
  /** 阶段字典卡（**含停用**，同 list_templates 口径；`stage_manage` 才能增删改）。 */
  function _stageDictHtml() {
    const list = (S.stages || []).filter(s => s.project_id === S.projectId);
    const canMng = isAdminUser() || hasPerm('commissioning:stage_manage');
    const body = list.length
      ? '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
        '<th>排序</th><th>阶段名</th><th>前置</th><th>依赖</th><th>状态</th><th>需调设备</th><th class="tac u-minw160">操作</th>' +
        '</tr></thead><tbody>' + list.map(s => {
          const depCN = { hard: '硬门禁', soft: '软提示', warn: '需确认' }[s.depend_mode] || s.depend_mode;
          const acts = canMng
            ? '<button class="ghost sm" data-act="Commissioning.openStageModal" data-args="' + escA(JSON.stringify([s.id])) + '">编辑</button>' +
              (s.is_active
                ? // ⚠️ 「停用」走**预检 + 警告**（§12.10.2 边界 ①②），不是直接 PATCH：
                  //    停用会连带影响下游（前置不成立）与"再无阶段可调"的设备，必须先让用户看到后果。
                  '<button class="ghost sm" data-act="Commissioning.deactivateStage" data-args="' + escA(JSON.stringify([s.id])) + '">停用</button>' +
                  '<button class="ghost sm u-cbad" data-act="Commissioning.deleteStage" data-args="' + escA(JSON.stringify([s.id])) + '">删除</button>'
                : '<button class="ghost sm" data-act="Commissioning.activateStage" data-args="' + escA(JSON.stringify([s.id])) + '">启用</button>')
            : '<span class="muted">—</span>';
          // 🔴 无前置 ⇒ 「依赖」列显示「—」（2026-10-20 使用者指正）：depend_mode 三档
          //    （硬门禁/软提示/需确认）语义全部以「前置未通过」为前提；sort_prev 为空时后端
          //    `_stage_prev_blocked` 首行即 return None ⇒ 依赖模式是死值，照显「软提示」属误导。
          const depCell = s.sort_prev
            ? '<td>' + esc(depCN) + '</td>'
            : '<td title="未设置前置阶段 ⇒ 依赖模式不生效">—</td>';
          return '<tr>' +
            '<td>' + s.sort_order + '</td>' +
            '<td>' + esc(s.name) + (s.remark ? '<div class="muted u-fs11">' + esc(s.remark) + '</div>' : '') + '</td>' +
            '<td>' + esc(s.sort_prev_name || '—') + '</td>' +
            depCell +
            '<td>' + (s.is_active ? '<span class="pill ok">启用</span>' : '<span class="pill">停用</span>') + '</td>' +
            '<td class="tac">' + (s.stage_needed != null ? s.stage_needed : '—') + '</td>' +
            '<td class="tac">' + acts + '</td></tr>';
        }).join('') + '</tbody></table></div>'
      : '<div class="muted u-para">该项目暂无调试阶段。' + (canMng ? '点右上「＋ 阶段」新建（新项目会自动建一个「单机调试」）。' : '') + '</div>';
    return '<div class="d-flex u-g8 u-aic u-fww u-mb10">' +
      '<span class="sec-title u-m0">调试阶段</span>' +
      '<span class="muted u-fs12">把调试拆成阶段（单机 → 联调 → 系统），各阶段独立结算、互不阻塞</span>' +
      '<span class="fx1"></span>' +
      (canMng && S.projectId ? '<button class="sm" data-act="Commissioning.openStageModal" data-args="[null]">＋ 阶段</button>' : '') +
      '<button class="sm ghost" data-act="Commissioning.reloadStages">刷新</button></div>' +
      body +
      '<div class="muted u-fs11 u-mt6">⚠️ 新建阶段<b>不会自动授权给任何人</b> —— 建完请到「用户与权限 → 资源授权 → 调试管理阶段」为使用者勾选。</div>';
  }

  async function loadStages(projectId) {
    if (!projectId) { S.stages = []; return; }
    try {
      const list = await api('/commissioning/stages?project_id=' + projectId);
      S.stages = Array.isArray(list) ? list : [];
    } catch (e) { S.stages = []; }
  }
  /** 只重渲阶段卡（编辑/删除后，不重建整页）。 */
  async function reloadStages() {
    await loadStages(S.projectId);
    const card = $('#cs_stg_card');
    if (card) { card.innerHTML = _stageDictHtml(); }
  }
  function openStageModal(sid) {
    const s = (S.stages || []).find(x => x.id === sid) || {};
    const others = (S.stages || []).filter(x => x.id !== sid);
    const prevOpts = '<option value="">（无前置）</option>' + others
      .filter(x => !sid || x.sort_order < s.sort_order)   // ⚠️ 只能选 sort_order 更小的（结构上杜绝环）
      .map(x => '<option value="' + x.id + '"' + (s.sort_prev === x.id ? ' selected' : '') + '>' + escAttr(x.name) + '</option>').join('');
    const depOpts = [['soft', '软提示（显示"待前置"，仍可提交）'], ['hard', '硬门禁（前置未过则拒绝提交）'], ['warn', '需确认（跳阶段要额外确认）']]
      .map(o => '<option value="' + o[0] + '"' + ((s.depend_mode || 'soft') === o[0] ? ' selected' : '') + '>' + o[1] + '</option>').join('');
    // 🔴 无前置时「依赖模式」整框禁用（2026-10-20 使用者指正）：三档语义均以「前置未通过」
    //    为前提，无前置时后端不读该值 ⇒ 死值。**禁用而非隐藏**：既保留「已存值可见」，
    //    又避免弹窗内元素显隐引发布局位移（DEV_CODING_GUIDE §4.3 硬要求）。
    const depOff = s.sort_prev ? '' : ' disabled title="未选择前置阶段时「依赖模式」不生效"';
    openModal('<h3>' + (sid ? '编辑阶段' : '新建调试阶段') + '</h3>' +
      '<div class="grid cols-2">' +
      '<div><label>阶段名</label><input id="cs_stg_name" value="' + escAttr(s.name || '') + '" placeholder="如：联调 / 系统调试" /></div>' +
      '<div><label>排序（越小越前）</label><input id="cs_stg_sort" type="number" value="' + (s.sort_order != null ? s.sort_order : '') + '" placeholder="留空自动递增" /></div>' +
      '</div>' +
      '<div class="grid cols-2">' +
      '<div><label>前置阶段</label><select id="cs_stg_prev" data-act="Commissioning.stagePrevChange" data-ev="change" data-args="[&quot;$value&quot;]">' + prevOpts + '</select></div>' +
      '<div><label>依赖模式</label><select id="cs_stg_dep"' + depOff + '>' + depOpts + '</select></div></div>' +
      (sid && !s.is_active ? '<label class="d-flex u-g8 u-aic"><input type="checkbox" class="libtag-ck u-wauto" id="cs_stg_active" checked /> 启用该阶段</label>' : '') +
      '<label>备注</label><textarea id="cs_stg_remark">' + esc(s.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitStageModal" data-args="' + escAttr(JSON.stringify([sid || null])) + '">保存</button></div>');
  }
  /** 前置下拉变化 ⇒ 联动「依赖模式」可用性（无前置时禁选，2026-10-20）。
   *  走委托层 `data-ev="change"`（inline_events.js）⇒ 零内联事件、重渲染天然免疫。 */
  function stagePrevChange(v) {
    const dep = $('#cs_stg_dep');
    if (!dep) return;
    dep.disabled = !v;
    if (v) dep.removeAttribute('title');
    else dep.title = '未选择前置阶段时「依赖模式」不生效';
  }
  async function submitStageModal(sid) {
    const name = $('#cs_stg_name').value.trim();
    if (!name) { toast('请填写阶段名'); return; }
    const sortRaw = $('#cs_stg_sort').value.trim();
    const prevVal = $('#cs_stg_prev').value;
    const body = {
      name: name,
      sort_prev: prevVal ? +prevVal : null,
      remark: $('#cs_stg_remark').value.trim() || null,
    };
    // ⚠️ 无前置时**不发** depend_mode：此时它是死值（后端 `_stage_prev_blocked` 不读），
    //    发了反而会把已存的 inert 值（如遗留的 hard）静默改成下拉值。新建时缺省由
    //    schema 落 'soft'（schemas/commissioning.py StageCreate.depend_mode）。
    if (prevVal) body.depend_mode = $('#cs_stg_dep').value || 'soft';
    // 🔴 P1-7（2026-10-03 修复）：编辑既有阶段且把下拉选成「（无前置）」时，
    //    必须额外发 `clear_sort_prev=true`。
    //
    //    后端**刻意**把 `sort_prev: null` 定义为 PATCH 惯例的「**不改**」
    //    （见 `app/schemas/commissioning.py:405-412` 的注释与
    //      `app/routers/commissioning.py:1159-1164` 的 `if clear_sort_prev: … elif sort_prev is not None: …`），
    //    清空前置**只能**走 `clear_sort_prev`。而 `grep clear_sort_prev frontend/js/commissioning.js`
    //    此前 = **0 命中** ⇒ 用户选「（无前置）」→ 存盘 → toast「已保存」→
    //    **前置原封不动**，下次打开编辑弹窗仍显示旧前置。
    //    这就是典型的「用户看到成功、实际没改」（PATCH 契约的静默失效）。
    //
    //    ⚠️ 新建分支不加该字段：新建时 `sort_prev` 本来就是「设值」语义，无歧���。
    // ⚠️ 字面形态被 tests/test_p1_frontend_contracts.js ③ 钉住（P1-7 回归守卫）——
    //    重构此行前先同步那条断言，别让「变量提取」把守卫打成假红。
    if (sid && !$('#cs_stg_prev').value) body.clear_sort_prev = true;
    if (sortRaw) body.sort_order = +sortRaw;
    try {
      if (sid) {
        const act = $('#cs_stg_active');
        if (act) body.is_active = act.checked;
        const r = await api('/commissioning/stages/' + sid, { method: 'PATCH', body: JSON.stringify(body) });
        if (r && r.fixed_prevs && r.fixed_prevs.length) {
          toast('已保存；因排序变化，以下阶段的"前置"被清空（避免非法引用）：' + r.fixed_prevs.join('、'));
        } else { toast('已保存', true); }
        closeModal();
      } else {
        body.project_id = S.projectId;
        const created = await api('/commissioning/stages', { method: 'POST', body: JSON.stringify(body) });
        closeModal();
        // R3：建阶段后弹一次性提示引导去授权（不自动授权）。
        const go = await confirmOverlay('阶段「' + name + '」已创建，但尚未授权给任何人。是否现在去「资源授权 → 调试管理阶段」配置授权？');
        if (go) { await jumpToAclStage(created && created.id); }
        else { toast('已创建', true); }
      }
      await reloadStages();
    } catch (e) { toast(e.message); }
  }
  /** 停用阶段：**先预检后果、再弹警告确认**（§12.10.2 边界 ①②，2026-09-30）。
   *
   *  ⚠️ 停用**不是删除**（历史照常可见）也**不做硬拦** —— 设计原文「给警告，不是硬拦」。
   *  ⚠️ 预检端点只读；失败（如无权限）时报错即返回，不静默改成直接 PATCH。
   */
  async function deactivateStage(sid) {
    const s = (S.stages || []).find(x => x.id === sid) || {};
    let pv = null;
    try { pv = await api('/commissioning/stages/' + sid + '/deactivate-preview'); }
    catch (e) { toast(e.message); return; }
    const warns = [];
    if (pv && pv.downstream_stages && pv.downstream_stages.length) {
      warns.push('【下游依赖】有 ' + pv.downstream_stages.length + ' 个阶段把它当「前置」：'
        + pv.downstream_stages.join('、')
        + '。停用后这些阶段不再被它挡住（前置停用视为不成立），可直接提交。');
    }
    if (pv && pv.devices_losing_all_stages > 0) {
      warns.push('【无阶段可调】有 ' + pv.devices_losing_all_stages + ' 台设备停用后将没有任何可提交的阶段'
        + (pv.sample_device_codes && pv.sample_device_codes.length
          ? '（如：' + pv.sample_device_codes.join('、') + ' 等）' : '')
        + '，这些设备将无法再提交任何调试记录。');
    }
    // ⚠️ `confirmOverlay` 内部对 msg 做 `esc()` ⇒ **不吃 HTML**（写了 `<b>` 会显示成字面量）。
    //    故警告一律用中文标记 + 换行符，不用标签。
    const msg = '停用阶段「' + (s.name || '') + '」？\n'
      + '停用 = 不再接受新提交，但历史记录与已产生的结论照常可见（可随时重新启用）。'
      + (warns.length ? '\n\n⚠️ 请注意后果：\n' + warns.join('\n\n') : '');
    const ok = await confirmOverlay(msg);
    if (!ok) return;
    try {
      await api('/commissioning/stages/' + sid, { method: 'PATCH', body: JSON.stringify({ is_active: false }) });
      toast('已停用阶段', true);
      await reloadStages();
    } catch (e) { toast(e.message); }
  }

  /** 启用阶段（停用的逆操作）。⚠️ 与模板同款：恢复为可提交候选，前置状态会按新状态重算。 */
  async function activateStage(sid) {
    const s = (S.stages || []).find(x => x.id === sid) || {};
    const ok = await confirmOverlay('重新启用阶段「' + (s.name || '') + '」？它将回到可提交候选。');
    if (!ok) return;
    try {
      await api('/commissioning/stages/' + sid, { method: 'PATCH', body: JSON.stringify({ is_active: true }) });
      toast('已启用阶段', true);
      await reloadStages();
    } catch (e) { toast(e.message); }
  }

  async function deleteStage(sid) {
    const s = (S.stages || []).find(x => x.id === sid) || {};
    const ok = await confirmOverlay('删除阶段「' + (s.name || '') + '」？有调试记录或结论的阶段不可删（只能停用，以保住历史）。');
    if (!ok) return;
    try {
      await api('/commissioning/stages/' + sid, { method: 'DELETE' });
      toast('已删除', true); await reloadStages();
    } catch (e) { toast(e.message); }
  }
  /** 跳到「用户与权限 → 资源授权 → 调试管理阶段」并选中该项目（R3 引导）。
   *  ⚠️ `Users.openAcl()` 返回 init 的 promise（`UsersAcl.init` 是异步的，要等它建好壳/数据
   *     之后才能对段内 DOM 操作）⇒ 这里 `await` 之后再 `chooseStageSeg`。 */
  async function jumpToAclStage(stageId) {
    try {
      if (global.Users && global.Users.openAcl) await global.Users.openAcl();
      if (global.UsersAcl && global.UsersAcl.chooseStageSeg) await global.UsersAcl.chooseStageSeg(stageId);
    } catch (e) { /* 引导失败不影响已建阶段 */ }
  }

  async function renderTemplates(main) {
    try {
      await loadNodes();
      const roots_ = roots();
      if (!roots_.length) { main.innerHTML = '<div class="muted u-para">尚无项目。请先在「调试台账」页新建项目。</div>'; return; }
      if (!S.projectId) S.projectId = roots_[0].id;
      if (!roots_.some(r => r.id === S.projectId)) S.projectId = roots_[0].id;
      await loadCats(S.projectId);
      // 选中分类可停留（含分支：查看加子层后滞留的模板）；仅当未选中/指向已删除时回退到叶子
      if (S.tplCatId == null || !S.cats.some(c => c.id === S.tplCatId)) {
        const leaves = catLeaves(S.cats);
        S.tplCatId = leaves.length ? leaves[0].id : null;
      }
      if (S.tplCatId) await loadTpls(S.tplCatId);
      await loadStages(S.projectId);      // v3.0 阶段字典（模板页签下的独立卡片）
      // v2.6 共享模板库：独立加载。⚠️ 它失败**不得**拖垮整个模板页 ——
      // 共享库只是「来源」，本项目自己的分类/模板管理应当照旧可用。
      try { await loadSharedTpls(); } catch (e) { S.sharedTpls = []; }
    } catch (e) {
      main.innerHTML = '<p class="err">' + esc(e.message) + '</p>';
      return;
    }
    const tplArea = await tplListHtml();
    main.innerHTML =
      '<div class="d-flex u-g8 u-aic u-fww u-mb10">' +
      '<span class="sec-title u-m0">模板与分类</span>' +
      '<label class="muted u-fs12" for="cs_tpl_project">项目</label><select id="cs_tpl_project" data-act="Commissioning.pickTplProject" data-ev="change" data-args="[&quot;$value&quot;]">' +
      roots().map(r => '<option value="' + r.id + '"' + (S.projectId === r.id ? ' selected' : '') + '>' + escAttr(r.name) + '</option>').join('') +
      '</select>' +
      (canWrite() ? '<button class="sm" data-act="Commissioning.openCatModal" data-args="[null]">＋ 顶级分类</button>' : '') +
      '<span class="fx1"></span><button class="sm ghost" data-act="Commissioning.renderTemplates" data-args="[&quot;$qs:#cs_main&quot;]">刷新</button></div>' +
      '<div class="grid aside u-aside380x460">' +
      catTreePanelHtml() +
      '<div class="card">' + tplArea + '</div></div>' +
      // v3.0 阶段字典（A7 定案：与模板/分类同类，放模板页签下）——独立卡片，含停用。
      '<div class="card u-mt12" id="cs_stg_card">' + _stageDictHtml() + '</div>' +
      // v2.6：共享模板库单独一块卡片 —— 它跨项目、不属任何项目，与「本项目的分类树 + 模板」是两个维度
      // R-0156：带 id ⇒ 勾选 / 全选时可以只重渲这一块（`renderSharedCard`），不必重建整页
      '<div class="card u-mt12" id="cs_sh_card">' + sharedListHtml() + '</div>';
    // 整页壳里嵌了分类树行（`catTreePanelHtml`）⇒ 写完统一落缩进（CSSOM，见 tree.js::applyIndent）。
    window.Tree.applyIndent(main);
    // 分类树盒高一次测到位（全展开高度）⇒ 之后折叠/展开/搜索只换行、不改盒高（见 catTreeFixHeight）。
    catTreeFixHeight();
  }
  async function pickTplProject(id) {
    S.projectId = +id; S.tplCatId = null; S.cats = []; S.tpls = []; S.catFold = {}; S.catQ = '';
    renderTemplates($('#cs_main'));
  }
  /** 分类树面板（外观对齐资料库「标签管理」：滚动树区 + 全部展开/折叠 + 搜索；行内 加子/改名/删）。 */
  function catTreePanelHtml() {
    return '<div class="card">' +
      '<div class="d-flex u-g8 u-aic u-fww u-mb6">' +
      '<b class="u-fs14">系统分类</b>' +
      '<span class="muted u-fs12">叶子挂模板/设备</span>' +
      '<span class="fx1"></span>' +
      '<button class="ghost sm" data-act="Commissioning.catFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm" data-act="Commissioning.catFoldAll" data-args="[true]">全部折叠</button>' +
      '</div>' +
      '<input type="search" id="cs_cat_q" class="libtag-q u-w100" placeholder="搜索分类…" value="' + escAttr(S.catQ) + '"' +
      ' data-act="Commissioning.catSearch" data-ev="input" data-args="[&quot;$value&quot;]">' +
      '<div id="cs_cat_tree" class="u-mt6 u-be u-r8 u-p6 u-mh520 u-oa">' + buildCatTreeRows() + '</div>' +
      '<div class="muted u-fs11 u-mt6">点分类名 = 选中（叶子分类可新建模板；分支分类可查看/迁移滞留模板）；' +
      (canWrite()
        ? '「＋子 / 改名 / 删」维护分类树；节点后「设备 N / 模板 M」为挂载量，有挂载时「删」置灰。'
        : '节点后「设备 N / 模板 M」为挂载量。') + '</div>' +
      '</div>';
  }
  /** foldMap/qRaw 显式传入仅服务「全展开高度」离屏测量（catTreeFixHeight 传 `{}` / `''`）；缺省 = 当前态。 */
  function buildCatTreeRows(foldMap, qRaw) {
    const q = ((qRaw == null ? S.catQ : qRaw) || '').trim();
    const rows = csRowsOf(S.cats, foldMap || S.catFold, q).map(row => {
      const c = row.n;
      const isRoot = c.parent_id == null;
      const isSel = S.tplCatId === c.id;   // 分支也可选中（浏览滞留模板）
      return csRowHtml(row, {
        q: q, sel: isSel, folded: !!S.catFold[c.id],
        tri: 'Commissioning.catToggle', onName: 'Commissioning.catNameClick',
        title: catPath(c.id) + (row.hasKids ? '' : '（叶子，可挂模板/设备）') +
               '　设备 ' + c.device_count + '/' + c.subtree_device_count + '，模板 ' + c.template_count + '/' + c.subtree_template_count,
        flag: n => isRoot ? '<span class="libtag-flag">顶级</span>' : '',
        nameExtra: n => {
          const b = [];
          if (n.device_count > 0)
            b.push('<span class="libtag-flag dev" title="本分类直接设备 ' + n.device_count + ' 台（含子树共 ' + n.subtree_device_count + ' 台）">设备 ' + n.device_count + '</span>');
          if (n.template_count > 0)
            b.push('<span class="libtag-flag tpl" title="本分类直接模板 ' + n.template_count + ' 个（含子树共 ' + n.subtree_template_count + ' 个）">模板 ' + n.template_count + '</span>');
          return b.length ? ' ' + b.join(' ') : '';
        },
        actions: n => canWrite()
          ? '<button class="ghost sm u-p2x8" title="在「' + escAttr(c.name) + '」下加子分类" data-act="Commissioning.openCatModal" data-args="' + escA(JSON.stringify([c.id])) + '">＋子</button>' +
            '<button class="ghost sm u-p2x8" title="改名 / 编辑分类" data-act="Commissioning.openCatEdit" data-args="' + escA(JSON.stringify([c.id])) + '">改名</button>' +
            (c.has_children || c.device_count > 0 || c.template_count > 0
              ? '<button class="ghost sm u-p2x8" disabled title="无法删除：' +
                  (c.has_children ? '含子分类；' : '') +
                  (c.device_count > 0 ? '挂有 ' + c.device_count + ' 台设备；' : '') +
                  (c.template_count > 0 ? '含 ' + c.template_count + ' 个模板；' : '') +
                  '请先清空后再删">删</button>'
              : '<button class="ghost sm u-p2x8" title="删除分类" data-act="Commissioning.deleteCat" data-args="' + escA(JSON.stringify([c.id])) + '">删</button>')
          : '',
      });
    }).join('');
    return rows || '<div class="muted u-p12">' + (q ? '无匹配分类' : '暂无分类，点上方「＋ 顶级分类」创建。') + '</div>';
  }
  /**
   * 树盒高度一次测到位（=「全部展开」后的自然高）⇒ 之后折叠/展开/搜索只换盒内行、不改盒高。
   * 否则盒高随内容塌/涨，所在卡片、同行另一栏与下方内容一起上下跳（2026-10-20 用户两处
   * 指出：模板页分类树、台账页项目树/系统分类树同一病灶，同一修法）。
   *
   * 测量：离屏探针（同 class、同宽、height:auto、max-height:none）渲染调用方给的
   * 「全展开、无搜索」树行，取 offsetHeight；落值：CSSOM 写容器 `style.height`
   * （`style-src` 不管 CSSOM，见 DEV_CODING_GUIDE §4.6；e2e 白名单对应放行这三个
   * 树盒 id 的 height —— test_commissioning_inline_style_zero.py ③）。
   * ⚠️ 探针同步建/同步删，任何审计都扫不到它；真容器上的 height 会随后续 rowsInto 保留
   * （innerHTML 只换子节点、不动容器自身属性）。
   * @param capPx 封顶（超出则盒内滚动，不把整页顶长）；@param floorPx 下限（空态/极少行也不塌）。
   * @return 写上的 px；未布局（隐藏态）返回 null —— 留给下次整页重渲再测。
   */
  function fixTreeBoxHeight(el, rowsHtml, capPx, floorPx) {
    if (!el || !el.clientWidth) return null;      // 未布局（隐藏态）⇒ 不测，留给下次整页重渲
    const probe = document.createElement('div');
    probe.className = el.className;                   // 同盒模型（padding/min-height/max-height）
    probe.style.position = 'absolute';
    probe.style.visibility = 'hidden';
    probe.style.top = '-9999px';
    probe.style.width = el.getBoundingClientRect().width + 'px';   // 同宽 ⇒ 行的换行谱系一致
    probe.style.height = 'auto';
    probe.style.maxHeight = 'none';
    probe.style.overflow = 'visible';
    (el.parentNode || document.body).appendChild(probe);
    window.Tree.rowsInto(probe, rowsHtml);
    const h = Math.round(probe.offsetHeight);
    probe.parentNode.removeChild(probe);
    const box = Math.max(Math.min(h, capPx), floorPx);
    el.style.height = box + 'px';
    return box;
  }
  /** 模板页分类树（#cs_cat_tree）：全展开高度、封顶 520（同原 `u-mh520`）、下限 120。 */
  function catTreeFixHeight() {
    const el = $('#cs_cat_tree'); if (!el) return;
    const h = fixTreeBoxHeight(el, buildCatTreeRows({}, ''), 520, 120);
    if (h != null) S.catTreeH = h;
  }
  function catToggle(cid) {
    if (S.catFold[cid]) delete S.catFold[cid]; else S.catFold[cid] = true;
    const el = $('#cs_cat_tree'); if (el) window.Tree.rowsInto(el, buildCatTreeRows());
  }
  function catSearch(v) {
    S.catQ = (v || '').trim();
    const el = $('#cs_cat_tree'); if (el) window.Tree.rowsInto(el, buildCatTreeRows());
  }
  function catFoldAll(collapse) {
    const kids = {};
    S.cats.forEach(c => { if (c.parent_id != null) (kids[c.parent_id] = kids[c.parent_id] || []).push(c); });
    S.cats.forEach(c => { if (kids[c.id]) { if (collapse) S.catFold[c.id] = true; else delete S.catFold[c.id]; } });
    const el = $('#cs_cat_tree'); if (el) window.Tree.rowsInto(el, buildCatTreeRows());
  }
  /** 点分类名：叶子正常管理模板；分支也可选中——用于查看/迁移「加子层后滞留」的模板。 */
  function catNameClick(cid) {
    const c = S.cats.find(x => x.id === cid); if (!c) return;
    pickCat(cid);
  }
  function pickCat(id) {
    S.tplCatId = id;
    loadTpls(id).then(() => renderTemplates($('#cs_main')));
  }
  // ---- 台账页：系统分类树（树形选择，用于筛选设备；复用 csRowsOf/csRowHtml）----
  function devCatTreeHtml() {
    return '<div class="lb-col-tree u-col1">' +
      '<div class="d-flex u-g8 u-aic u-fww u-mb8">' +
      '<b class="u-fs14">系统分类</b>' +
      '<span class="muted u-fs12">点名=按该分类筛设备</span>' +
      '<span class="fx1"></span>' +
      '<button class="ghost sm" data-act="Commissioning.devCatFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm" data-act="Commissioning.devCatFoldAll" data-args="[true]">全部折叠</button>' +
      '</div>' +
      '<input type="search" id="cs_dev_cat_q" class="libtag-q u-w100" placeholder="搜索分类…"' +
      ' data-act="Commissioning.devCatSearch" data-ev="input" data-args="[&quot;$value&quot;]" value="' + escAttr(S.catQ) + '">' +
      '<div id="cs_dev_cat_tree" class="u-mt6 u-oa u-treepane"></div>' +
      '<div class="muted u-fs11 u-mt6">点分类名 = 选中并筛选设备（再点一次取消）；节点后「设备 N / 模板 M」为挂载量。分类增删改请在「模板与分类」页操作。</div>' +
      '</div>';
  }
  /** 树行 HTML（foldMap/qRaw 缺省 = 当前态）——探针取「全展开、无搜索」行实测盒高用（见 fixTreeBoxHeight）。 */
  function buildDevCatTreeRows(foldMap, qRaw) {
    const fold = foldMap || S.catFold;
    const q = ((qRaw == null ? S.catQ : qRaw) || '').trim();
    const rows = csRowsOf(S.cats, fold, q).map(row => {
      const n = row.n;
      const isSel = S.catId === n.id;
      return csRowHtml(row, {
        q: q, sel: isSel, folded: !!fold[n.id],
        tri: 'Commissioning.devCatToggle', onName: 'Commissioning.devCatPick',
        title: catPath(n.id) + (row.hasKids ? '' : '（叶子，可挂模板/设备）') +
               '　设备 ' + n.device_count + '/' + n.subtree_device_count + '，模板 ' + n.template_count + '/' + n.subtree_template_count,
        flag: n => (n.parent_id == null) ? '<span class="libtag-flag">顶级</span>' : '',
        nameExtra: n => {
          const b = [];
          if (n.device_count > 0)
            b.push('<span class="libtag-flag dev" title="本分类直接设备 ' + n.device_count + ' 台（含子树共 ' + n.subtree_device_count + ' 台）">设备 ' + n.device_count + '</span>');
          if (n.template_count > 0)
            b.push('<span class="libtag-flag tpl" title="本分类直接模板 ' + n.template_count + ' 个（含子树共 ' + n.subtree_template_count + ' 个）">模板 ' + n.template_count + '</span>');
          return b.length ? ' ' + b.join(' ') : '';
        },
        // 台账页分类树仅用于筛选设备，不提供编辑（＋子 / 改名 / 删）；分类维护统一在「模板与分类」页
        actions: () => '',
      });
    }).join('');
    return rows || '<div class="muted u-p12">' + (q ? '无匹配分类' : '暂无分类，可在「模板与分类」页创建。') + '</div>';
  }
  function renderDevCatTree() {
    const el = $('#cs_dev_cat_tree'); if (el) window.Tree.rowsInto(el, buildDevCatTreeRows());
  }
  /** 台账页系统分类树（#cs_dev_cat_tree）盒高 = 全展开高度（封顶/下限同 #cs_tree）⇒ 右栏折叠/展开不跳变。 */
  function devCatTreeFixHeight() {
    const el = $('#cs_dev_cat_tree'); if (!el) return;
    fixTreeBoxHeight(el, buildDevCatTreeRows({}, ''), Math.round(window.innerHeight * 0.34), 160);
  }
  async function devCatPick(cid) {
    S.catId = (S.catId === cid) ? null : cid;   // 再点一次取消
    renderDevCatTree();
    await refreshDevices();
  }
  // ---- 台账页：位置树（树形选择，用于按位置子树筛选设备；2026-12-16）----
  function devLocTreeHtml() {
    return '<div class="lb-col-tree u-col1">' +
      '<div class="d-flex u-g8 u-aic u-fww u-mb8">' +
      '<b class="u-fs14">位置</b>' +
      '<span class="muted u-fs12">点名=按位置子树筛设备</span>' +
      '<span class="fx1"></span>' +
      '<button class="ghost sm" data-act="Commissioning.devLocFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm" data-act="Commissioning.devLocFoldAll" data-args="[true]">全部折叠</button>' +
      '</div>' +
      '<input type="search" id="cs_dev_loc_q" class="libtag-q u-w100" placeholder="搜索位置…"' +
      ' data-act="Commissioning.devLocSearch" data-ev="input" data-args="[&quot;$value&quot;]" value="' + escAttr(S.devLocQ) + '">' +
      '<div id="cs_dev_loc_tree" class="u-mt6 u-oa u-treepane"></div>' +
      '<div class="muted u-fs11 u-mt6">点位置名 = 选中并按该位置（含子层）筛选设备（再点一次取消）；位置维护在「位置」页签。</div>' +
      '</div>';
  }
  function buildDevLocTreeRows(foldMap, qRaw) {
    const fold = foldMap || S.devLocFold;
    const q = ((qRaw == null ? S.devLocQ : qRaw) || '').trim();
    const rows = csRowsOf(S.devLocs, fold, q).map(row => {
      const n = row.n;
      return csRowHtml(row, {
        q: q, sel: S.devLocId === n.id, folded: !!fold[n.id],
        tri: 'Commissioning.devLocToggle', onName: 'Commissioning.devLocPick',
        title: _locPickPath(S.devLocs, n.id) + (n.is_active ? '' : '（已停用）'),
        flag: n2 => (n2.parent_id == null) ? '<span class="libtag-flag">顶级</span>' : '',
        nameExtra: n2 => {
          const b = [];
          if (!n2.is_active) b.push('<span class="libtag-flag">停用</span>');
          if (n2.code) b.push('<span class="libtag-flag">' + esc(n2.code) + '</span>');
          return b.length ? ' ' + b.join(' ') : '';
        },
        actions: () => '',
      });
    }).join('');
    return rows || '<div class="muted u-p12">' + (q ? '无匹配位置'
      : (S.devLocs.length ? '暂无位置' : '该项目暂无位置（可在「位置」页签创建）')) + '</div>';
  }
  function renderDevLocTree() {
    const el = $('#cs_dev_loc_tree'); if (el) window.Tree.rowsInto(el, buildDevLocTreeRows());
  }
  function devLocTreeFixHeight() {
    const el = $('#cs_dev_loc_tree'); if (!el) return;
    fixTreeBoxHeight(el, buildDevLocTreeRows({}, ''), Math.round(window.innerHeight * 0.34), 160);
  }
  async function devLocPick(lid) {
    S.devLocId = (S.devLocId === lid) ? null : lid;   // 再点一次取消
    renderDevLocTree();
    await refreshDevices();
  }
  function devLocToggle(lid) {
    if (S.devLocFold[lid]) delete S.devLocFold[lid]; else S.devLocFold[lid] = true;
    renderDevLocTree();
  }
  function devLocSearch(v) {
    S.devLocQ = (v || '').trim();
    renderDevLocTree();
  }
  function devLocFoldAll(collapse) {
    const kids = {};
    S.devLocs.forEach(l => { if (l.parent_id != null) (kids[l.parent_id] = kids[l.parent_id] || []).push(l); });
    S.devLocs.forEach(l => { if (kids[l.id]) { if (collapse) S.devLocFold[l.id] = true; else delete S.devLocFold[l.id]; } });
    renderDevLocTree();
  }
  async function devLocClear() {
    S.devLocId = null;
    renderDevLocTree();
    await refreshDevices();
  }
  function devCatToggle(cid) {
    if (S.catFold[cid]) delete S.catFold[cid]; else S.catFold[cid] = true;
    renderDevCatTree();
  }
  function devCatSearch(v) {
    S.catQ = (v || '').trim();
    renderDevCatTree();
  }
  function devCatFoldAll(collapse) {
    const kids = {};
    S.cats.forEach(c => { if (c.parent_id != null) (kids[c.parent_id] = kids[c.parent_id] || []).push(c); });
    S.cats.forEach(c => { if (kids[c.id]) { if (collapse) S.catFold[c.id] = true; else delete S.catFold[c.id]; } });
    renderDevCatTree();
  }
  async function devCatClear() {
    S.catId = null;
    renderDevCatTree();
    await refreshDevices();
  }
  /** 分类增删改后，按当前 tab 重渲染（设备页/模板页通用）。 */
  async function afterCatMutation() {
    await loadCats(S.projectId);
    if (S.tab === 'templates') { renderTemplates($('#cs_main')); return; }
    if (S.catId != null && !S.cats.some(c => c.id === S.catId)) S.catId = null;
    renderDevices($('#cs_main'));
  }
  async function openCatModal(parentId) {
    // v2.3：分类加子层不冻结设备；只让其下直接模板变「滞留」（冻结不可生成，可迁移叶子恢复）
    let warn = '';
    if (parentId != null) {
      try {
        const tpls = await api('/commissioning/templates?category_id=' + parentId);
        if (Array.isArray(tpls) && tpls.length) {
          warn = '<div class="u-para cs-warnbox">⚠️ 该分类下现有 <b>' + tpls.length + '</b> 个调试模板（' +
            esc(tpls.map(t => t.name).join('、')) + '）：加子层后它们将<b>滞留冻结</b>（不可再用于生成设备，已生成设备不受影响）。' +
            '建议先「迁移」到其它叶子分类，或在建完子层后选中该分支对其做迁移/删除。</div>';
        }
      } catch (e) { /* 查询失败不阻塞弹窗 */ }
    }
    openModal('<h3>' + (parentId ? '在「' + esc(catPath(parentId)) + '」下加子分类' : '新建顶级分类（项目分类树根）') + '</h3>' +
      warn +
      '<label>分类名称</label><input id="cs_c_name" />' +
      '<label>排序</label><input id="cs_c_sort" type="number" value="0" />' +
      '<label>备注</label><textarea id="cs_c_remark"></textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitCat" data-args="' + escAttr(JSON.stringify([(parentId || null)])) + '">保存</button></div>');
  }
  async function submitCat(parentId) {
    const name = $('#cs_c_name').value.trim();
    if (!name) { toast('请填写分类名称'); return; }
    const body = {
      project_id: S.projectId,
      parent_id: parentId,
      name: name,
      sort_order: +$('#cs_c_sort').value || 0,
      remark: $('#cs_c_remark').value.trim() || null,
    };
    try {
      await api('/commissioning/categories', { method: 'POST', body: JSON.stringify(body) });
      toast('已创建分类', true); closeModal();
      await afterCatMutation();
      // 分类加子层：父分类下直接模板变「滞留」（冻结不可生成）；设备不冻结（v2.3）
      if (parentId != null) {
        try {
          const tpls = await api('/commissioning/templates?category_id=' + parentId);
          if (Array.isArray(tpls) && tpls.length) {
            toast('已创建分类：原分类下 ' + tpls.length + ' 个模板已成滞留模板（冻结不可生成），可在左侧选中该分类后迁移');
          }
        } catch (e2) { /* 计数失败不阻塞 */ }
      }
    } catch (e) { toast(e.message); }
  }
  function openCatEdit(cid) {
    const c = S.cats.find(x => x.id === cid); if (!c) return;
    openModal('<h3>编辑分类</h3>' +
      '<label>名称</label><input id="cs_ce_name" value="' + escAttr(c.name) + '" />' +
      '<div class="grid cols-2"><div><label>排序</label><input id="cs_ce_sort" type="number" value="' + (c.sort_order || 0) + '" /></div>' +
      '<div><label>启用</label><select id="cs_ce_active"><option value="true"' + (c.is_active ? ' selected' : '') + '>启用</option>' +
      '<option value="false"' + (c.is_active ? '' : ' selected') + '>停用</option></select></div></div>' +
      '<label>备注</label><textarea id="cs_ce_remark">' + esc(c.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitCatEdit" data-args="' + escA(JSON.stringify([cid])) + '">保存</button></div>');
  }
  async function submitCatEdit(cid) {
    // F3-06：分类名称必填（清空名称不再静默按 null=不改 提交造成「假成功」）
    const _cm = $('#cs_ce_name').value.trim();
    if (!_cm) { toast('分类名称不能为空'); return; }
    const body = {
      name: _cm,
      sort_order: +$('#cs_ce_sort').value || 0,
      is_active: $('#cs_ce_active').value === 'true',
      remark: $('#cs_ce_remark').value.trim() || null,
    };
    try {
      await api('/commissioning/categories/' + cid, { method: 'PATCH', body: JSON.stringify(body) });
      toast('已保存', true); closeModal();
      await afterCatMutation();
    } catch (e) { toast(e.message); }
  }
  async function deleteCat(cid) {
    const c = S.cats.find(x => x.id === cid); if (!c) return;
    const ok = await confirmOverlay('删除分类「' + c.name + '」？\n仅当无子分类、无模板且无设备时可删（分类删除不涉及设备冻结/解冻）。');
    if (!ok) return;
    try {
      await api('/commissioning/categories/' + cid, { method: 'DELETE' });
      toast('已删除', true);
      if (S.tplCatId === cid) S.tplCatId = null;
      await afterCatMutation();
    } catch (e) { toast(e.message); }
  }

  // ================= 安装位置选择浮层（2026-12-16：设备编辑 / 手工建档共用） =================
  // 点「安装位置」输入框 → 弹出当前项目的位置树（含**全部顶级根**，一个项目可有多个顶级
  // 位置根/多棵位置树；同系统分类树），可任选任意节点但只能单选一个。
  // 返回 Promise：{id, path} 选中 | {cleared:true} 清除 | null 取消。
  let _locPickCtl = null;
  function _locPickPath(list, lid) {
    const byId = new Map((list || []).map(x => [x.id, x]));
    const l = byId.get(lid);
    if (!l) return '#' + lid;
    const chain = [l.name];
    let cur = l, guard = 0;
    while (cur && cur.parent_id != null && guard < 100) {
      const p = byId.get(cur.parent_id);
      if (!p) break;
      chain.unshift(p.name);
      cur = p;
      guard++;
    }
    return chain.join(' / ');
  }
  function _locPickRowsHtml(list, selectedId, qRaw) {
    const q = (qRaw || '').trim();
    const rows = window.Tree.rowsOf(list, {
      sort: (a, b) => (a.sort_order || 0) - (b.sort_order || 0) || a.id - b.id,
      folded: () => false,
      q: q
    });
    if (!rows.length) {
      return '<div class="muted u-p12">' +
        (q ? '无匹配位置' : '该项目还没有位置节点，请先到「位置」页签创建。') + '</div>';
    }
    return rows.map(row => {
      const n = row.n;
      const sel = n.id === selectedId;
      return '<div class="libtag-row tall wrap' + (sel ? ' sel' : '') + '" data-lvl="' + (row.d + 1) + '"' +
        ' data-loc-id="' + n.id + '" data-locpick="pick" title="' + escAttr(_locPickPath(list, n.id)) + '">' +
        '<span class="libtag-blank"></span>' +
        window.Tree.dot(row.hasKids, row.hasKids ? '分支位置' : '叶子位置') +
        '<span class="libtag-namewrap fx1 d-flex u-aic u-g6 u-minw0">' +
        '<span class="libtag-name u-cp"><span class="libtag-name-txt">' + esc(n.name) + '</span></span></span>' +
        (n.is_active ? '' : '<span class="libtag-flag">停用</span>') +
        (n.code ? '<span class="libtag-flag">' + esc(n.code) + '</span>' : '') +
        (n.node_type ? '<span class="libtag-flag">' + esc(n.node_type) + '</span>' : '') +
        '</div>';
    }).join('');
  }
  async function openLocationPicker(projectRootId, selectedId) {
    if (projectRootId == null) { toast('无法确定设备所属项目'); return null; }
    let list;
    try {
      list = await api('/commissioning/locations?project_id=' + projectRootId);
    } catch (e) { toast(e.message); return null; }
    list = Array.isArray(list) ? list : [];
    if (_locPickCtl) _locPickCtl.finish(null);   // 单例：同时只允许一个选择浮层
    return new Promise(resolve => {
      const el = document.createElement('dialog');
      el.className = 'cf-modal';
      el.setAttribute('data-testid', 'loc-pick-overlay');
      el.innerHTML =
        '<div class="cf-box loc-pick-box">' +
        '<div class="d-flex u-g8 u-aic u-fww u-mb6"><b class="u-fs14">选择安装位置</b>' +
        '<span class="muted u-fs12">当前项目的位置树（可任选一个节点，单选）</span></div>' +
        '<input type="search" id="cs_locpick_q" class="libtag-q u-w100" placeholder="搜索位置…" autocomplete="off" />' +
        '<div id="cs_locpick_tree" class="loc-pick-tree"></div>' +
        '<div class="d-flex u-g8 u-aic u-mt10">' +
        '<button class="ghost sm" data-locpick="clear" type="button">清除位置</button>' +
        '<span class="fx1"></span>' +
        '<button class="ghost sm" data-locpick="cancel" type="button">取消</button></div></div>';
      const treeEl = el.querySelector('#cs_locpick_tree');
      const qEl = el.querySelector('#cs_locpick_q');
      const paint = () => window.Tree.rowsInto(treeEl, _locPickRowsHtml(list, selectedId, qEl.value));
      let done = false;
      const finish = v => {
        if (done) return;
        done = true;
        if (typeof el.close === 'function' && el.open) el.close(); else el.removeAttribute('open');
        el.remove();
        if (_locPickCtl && _locPickCtl.el === el) _locPickCtl = null;
        resolve(v);
      };
      el.addEventListener('close', () => { if (!done) finish(null); });
      el.addEventListener('click', e => {
        const t = e.target;
        const act = t && t.closest ? t.closest('[data-locpick]') : null;
        if (!act) return;
        const kind = act.getAttribute('data-locpick');
        if (kind === 'cancel') { finish(null); return; }
        if (kind === 'clear') { finish({ cleared: true }); return; }
        if (kind === 'pick') {
          const row = act.closest('[data-loc-id]');
          const id = row ? +row.getAttribute('data-loc-id') : null;
          const l = list.find(x => x.id === id);
          if (!l) return;
          if (!l.is_active) { toast('该位置已停用，不能选作安装位置'); return; }
          finish({ id: l.id, path: _locPickPath(list, l.id) });
        }
      });
      qEl.addEventListener('input', paint);
      document.body.appendChild(el);
      if (typeof el.showModal === 'function') el.showModal(); else el.setAttribute('open', '');
      _locPickCtl = { el, finish };
      paint();
      qEl.focus();
    });
  }
  /** 编辑设备台账：点击安装位置输入框 → 选当前设备所属项目的位置树节点（单选任意节点）。 */
  async function pickDeviceLoc(did) {
    const d = (S.devs || []).find(x => x.id === did);
    const inp = $('#cs_d_loc');
    if (!d || !inp) return;
    const rootId = rootOf(d.project_node_id);
    if (rootId == null) { toast('无法确定该设备所属项目'); return; }
    const curId = inp.dataset.locId ? +inp.dataset.locId : null;
    const res = await openLocationPicker(rootId, curId);
    if (!res) return;
    if (res.cleared) {
      inp.value = ''; inp.dataset.locId = ''; inp.dataset.touched = '1';
    } else {
      inp.value = res.path || ''; inp.dataset.locId = String(res.id); inp.dataset.touched = '1';
    }
  }
  /** 手工建档设备：按所选项目树叶子节点所属项目弹位置树。 */
  async function pickManualLoc() {
    const nodeSel = $('#cs_m_node');
    const inp = $('#cs_m_loc');
    if (!inp) return;
    const nid = nodeSel ? +nodeSel.value : null;
    if (!nid) { toast('请先选择项目树叶子节点'); return; }
    const rootId = rootOf(nid);
    if (rootId == null) { toast('无法确定所选节点所属项目'); return; }
    const curId = inp.dataset.locId ? +inp.dataset.locId : null;
    const res = await openLocationPicker(rootId, curId);
    if (!res) return;
    if (res.cleared) { inp.value = ''; inp.dataset.locId = ''; }
    else { inp.value = res.path || ''; inp.dataset.locId = String(res.id); }
  }

  // ================= 位置树（2026-12-16 新增：挂项目根下的第三棵树） =================
  /** 位置页：先选项目根（必选，未选不请求），再展示/维护该项目的位置树。
   *  布局与「模板与分类」页同款（左树右卡片）；行渲染复用 csRowsOf / csRowHtml。 */
  async function renderLocations(main) {
    try {
      await loadNodes();
    } catch (e) {
      main.innerHTML = '<p class="err">' + esc(e.message) + '</p>';
      return;
    }
    const roots_ = roots();
    if (S.locProjectId != null && !roots_.some(r => r.id === S.locProjectId)) S.locProjectId = null;
    if (S.locProjectId != null) {
      try {
        await loadLocs(S.locProjectId);
      } catch (e) {
        main.innerHTML = '<p class="err">' + esc(e.message) + '</p>';
        return;
      }
      if (S.locSel != null && !S.locs.some(l => l.id === S.locSel)) S.locSel = null;
    } else {
      S.locs = []; S.locSel = null;
    }
    main.innerHTML =
      '<div class="d-flex u-g8 u-aic u-fww u-mb10">' +
      '<span class="sec-title u-m0">位置</span>' +
      '<label class="muted u-fs12" for="cs_loc_project">项目</label>' +
      '<select id="cs_loc_project" data-act="Commissioning.pickLocProject" data-ev="change" data-args="[&quot;$value&quot;]">' +
      '<option value="">请选择项目</option>' +
      roots().map(r => '<option value="' + r.id + '"' + (S.locProjectId === r.id ? ' selected' : '') + '>' + escAttr(r.name) + '</option>').join('') +
      '</select>' +
      (S.locProjectId != null && canWrite()
        ? '<button class="sm" data-act="Commissioning.openLocModal" data-args="[null]">＋ 顶级位置</button>' : '') +
      '<span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Commissioning.renderLocations" data-args="[&quot;$qs:#cs_main&quot;]">刷新</button></div>' +
      (S.locProjectId == null
        ? '<div class="card"><div class="muted u-p12">请先选择一个项目（项目树根），再维护该项目的位置树。</div></div>'
        : '<div class="grid aside u-aside380x460">' +
          locTreePanelHtml() +
          '<div class="card" id="cs_loc_detail">' + locDetailHtml() + '</div></div>');
    window.Tree.applyIndent(main);
    locTreeFixHeight();
  }
  function pickLocProject(id) {
    S.locProjectId = id ? +id : null;
    S.locSel = null; S.locs = []; S.locFold = {}; S.locQ = '';
    renderLocations($('#cs_main'));
  }
  async function reloadLocations() {
    if (S.locProjectId != null) await loadLocs(S.locProjectId);
    await renderLocations($('#cs_main'));
  }
  function locPath(lid) {
    const l = S.locs.find(x => x.id === lid);
    if (!l) return '#' + lid;
    const chain = [l.name];
    let cur = l, guard = 0;
    while (cur && cur.parent_id != null && guard < 20) {
      const p = S.locs.find(x => x.id === cur.parent_id);
      if (!p) break;
      chain.unshift(p.name);
      cur = p;
      guard++;
    }
    return chain.join(' / ');
  }
  function locTreePanelHtml() {
    return '<div class="card">' +
      '<div class="d-flex u-g8 u-aic u-fww u-mb6">' +
      '<b class="u-fs14">位置树</b>' +
      '<span class="muted u-fs12">记录项目位置信息</span>' +
      '<span class="fx1"></span>' +
      '<button class="ghost sm" data-act="Commissioning.locFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm" data-act="Commissioning.locFoldAll" data-args="[true]">全部折叠</button>' +
      '</div>' +
      '<input type="search" id="cs_loc_q" class="libtag-q u-w100" placeholder="搜索位置…" value="' + escAttr(S.locQ) + '"' +
      ' data-act="Commissioning.locSearch" data-ev="input" data-args="[&quot;$value&quot;]">' +
      '<div id="cs_loc_tree" class="u-mt6 u-be u-r8 u-p6 u-mh520 u-oa">' + buildLocTreeRows() + '</div>' +
      '<div class="muted u-fs11 u-mt6">点位置名 = 查看详情；' +
      (canWrite()
        ? '「＋子 / 编辑 / 删」维护位置树；含子位置时「删」置灰。'
        : '当前账号为只读。') + '</div>' +
      '</div>';
  }
  function buildLocTreeRows(foldMap, qRaw) {
    const fold = foldMap || S.locFold;
    const q = ((qRaw == null ? S.locQ : qRaw) || '').trim();
    const rows = csRowsOf(S.locs, fold, q).map(row => {
      const n = row.n;
      const isSel = S.locSel === n.id;
      return csRowHtml(row, {
        q: q, sel: isSel, folded: !!fold[n.id],
        tri: 'Commissioning.locToggle', onName: 'Commissioning.locNameClick',
        title: locPath(n.id) + '　编码 ' + (n.code || '—') + '；类型 ' + (n.node_type || '—') +
               (n.is_active ? '' : '；已停用'),
        flag: n => (n.parent_id == null) ? '<span class="libtag-flag">顶级</span>' : '',
        nameExtra: n => {
          const b = [];
          if (n.code) b.push('<span class="libtag-flag" title="位置编码">' + esc(n.code) + '</span>');
          if (!n.is_active) b.push('<span class="libtag-flag" title="已停用：不能在其下新增子位置">停用</span>');
          return b.length ? ' ' + b.join(' ') : '';
        },
        actions: n => canWrite()
          ? (n.is_active
              ? '<button class="ghost sm u-p2x8" title="在「' + escAttr(n.name) + '」下加子位置" data-act="Commissioning.openLocModal" data-args="' + escA(JSON.stringify([n.id])) + '">＋子</button>'
              : '<button class="ghost sm u-p2x8" disabled title="该位置已停用，不能在其下新增子位置">＋子</button>') +
            '<button class="ghost sm u-p2x8" title="编辑位置" data-act="Commissioning.openLocEdit" data-args="' + escA(JSON.stringify([n.id])) + '">编辑</button>' +
            (n.has_children
              ? '<button class="ghost sm u-p2x8" disabled title="无法删除：含子位置，请先清空">删</button>'
              : '<button class="ghost sm u-p2x8" title="删除位置" data-act="Commissioning.deleteLoc" data-args="' + escA(JSON.stringify([n.id])) + '">删</button>')
          : '',
      });
    }).join('');
    return rows || '<div class="muted u-p12">' +
      (q ? '无匹配位置' : (canWrite() ? '暂无位置，点上方「＋ 顶级位置」创建。' : '暂无位置。')) + '</div>';
  }
  function locTreeFixHeight() {
    const el = $('#cs_loc_tree'); if (!el) return;
    fixTreeBoxHeight(el, buildLocTreeRows({}, ''), 520, 120);
  }
  function locToggle(lid) {
    if (S.locFold[lid]) delete S.locFold[lid]; else S.locFold[lid] = true;
    const el = $('#cs_loc_tree'); if (el) window.Tree.rowsInto(el, buildLocTreeRows());
  }
  function locSearch(v) {
    S.locQ = (v || '').trim();
    const el = $('#cs_loc_tree'); if (el) window.Tree.rowsInto(el, buildLocTreeRows());
  }
  function locFoldAll(collapse) {
    const kids = {};
    S.locs.forEach(l => { if (l.parent_id != null) (kids[l.parent_id] = kids[l.parent_id] || []).push(l); });
    S.locs.forEach(l => { if (kids[l.id]) { if (collapse) S.locFold[l.id] = true; else delete S.locFold[l.id]; } });
    const el = $('#cs_loc_tree'); if (el) window.Tree.rowsInto(el, buildLocTreeRows());
  }
  function locNameClick(lid) {
    // 选中即看详情（同模板页 catNameClick 口径：点已选中行不取消，避免详情卡莫名消失）
    S.locSel = lid;
    const el = $('#cs_loc_tree'); if (el) window.Tree.rowsInto(el, buildLocTreeRows());
    const d = $('#cs_loc_detail'); if (d) d.innerHTML = locDetailHtml();
  }
  function locDetailHtml() {
    const l = S.locSel != null ? S.locs.find(x => x.id === S.locSel) : null;
    if (!l) {
      return '<div class="muted u-para">' + (S.locs.length ? '点左侧位置名查看详情。' : '该项目尚无位置节点。') + '</div>';
    }
    const kidCnt = S.locs.filter(x => x.parent_id === l.id).length;
    return '<div class="d-flex u-g8 u-aic u-fww u-mb8">' +
      '<b class="u-fs14">' + esc(l.name) + '</b>' +
      '<span class="pill' + (l.is_active ? ' ok' : '') + '">' + (l.is_active ? '启用' : '停用') + '</span>' +
      '<span class="fx1"></span>' +
      (canWrite()
        ? (l.is_active ? '<button class="sm ghost" data-act="Commissioning.openLocModal" data-args="' + escA(JSON.stringify([l.id])) + '">＋子位置</button>' : '') +
          '<button class="sm ghost" data-act="Commissioning.openLocEdit" data-args="' + escA(JSON.stringify([l.id])) + '">编辑</button>' +
          (kidCnt
            ? '<button class="sm ghost" disabled title="含 ' + kidCnt + ' 个子位置，不能删除">删除</button>'
            : '<button class="sm ghost" data-act="Commissioning.deleteLoc" data-args="' + escA(JSON.stringify([l.id])) + '">删除</button>')
        : '') +
      '</div>' +
      '<div class="muted u-fs12 u-mb6" title="' + escAttr(locPath(l.id)) + '">路径：' + esc(locPath(l.id)) + '</div>' +
      '<div class="grid cols-2">' +
      '<div><div class="muted u-fs12">位置编码</div><div class="u-mb6">' + esc(l.code || '—') + '</div></div>' +
      '<div><div class="muted u-fs12">类型</div><div class="u-mb6">' + esc(l.node_type || '—') + '</div></div>' +
      '<div><div class="muted u-fs12">排序</div><div class="u-mb6">' + (l.sort_order || 0) + '</div></div>' +
      '<div><div class="muted u-fs12">子位置</div><div class="u-mb6">' + kidCnt + ' 个</div></div>' +
      '</div>' +
      '<div class="muted u-fs12">备注</div><div>' + (l.remark ? esc(l.remark) : '—') + '</div>';
  }
  /** 位置「类型」候选 = 本项目位置树已录入的 node_type（去重 + 自然排序；仿 materials.js
   *  「单位」组合框先例：候选来自已保存条目 ⇒ 首次为空，录入后下次自动出现，可继续输入新值）。 */
  function locTypeChoices() {
    return uniq(S.locs.map(l => l.node_type)).toSorted((a, b) => naturalCompare(a, b));
  }
  /** 绑定类型输入 + 下拉候选（.combo 结构与行为照抄 materials.js::bindCombos）：
   *  聚焦显示全部候选、输入按子串过滤、点选回填；不强制从候选中选（仍可输入新类型）。 */
  function bindLocTypeCombo(inputId, boxId) {
    const inp = $("#" + inputId), box = $("#" + boxId);
    if (!inp || !box) return;
    const choices = locTypeChoices();
    function render(q) {
      const list = (q ? choices.filter(o => o.toLowerCase().includes(q.toLowerCase())) : choices)
        .toSorted((a, b) => naturalCompare(a, b));
      if (!list.length) { box.style.display = "none"; return; }
      box.innerHTML = list.map(o => '<div class="combo-item" data-v="' + escAttr(o) + '">' + esc(o) + '</div>').join("");
      box.style.display = "block";
    }
    inp.addEventListener("focus", () => render(""));
    inp.addEventListener("input", () => render(inp.value || ""));
    box.addEventListener("mousedown", e => {
      const it = e.target.closest(".combo-item");
      if (it) { inp.value = it.getAttribute("data-v"); box.style.display = "none"; }
    });
  }
  function openLocModal(parentId) {
    openModal('<h3>' + (parentId != null ? '在「' + esc(locPath(parentId)) + '」下加子位置' : '新建顶级位置（位置树根）') + '</h3>' +
      '<label>位置名称</label><input id="cs_l_name" />' +
      '<div class="grid cols-2"><div><label>位置编码（可空）</label><input id="cs_l_code" /></div>' +
      '<div><label>类型（可空，选择或输入）</label><div class="combo"><input id="cs_l_type" class="combo-input" placeholder="选择或输入（可空）" autocomplete="off"><div id="cs_l_type_box" class="combo-list"></div></div></div></div>' +
      '<label>排序</label><input id="cs_l_sort" type="number" value="0" />' +
      '<label>备注</label><textarea id="cs_l_remark"></textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitLoc" data-args="' + escAttr(JSON.stringify([(parentId || null)])) + '">保存</button></div>');
    bindLocTypeCombo("cs_l_type", "cs_l_type_box");
  }
  async function submitLoc(parentId) {
    const name = $('#cs_l_name').value.trim();
    if (!name) { toast('请填写位置名称'); return; }
    const body = {
      project_id: S.locProjectId,
      parent_id: parentId,
      name: name,
      code: $('#cs_l_code').value.trim() || null,
      node_type: $('#cs_l_type').value.trim() || null,
      sort_order: +$('#cs_l_sort').value || 0,
      remark: $('#cs_l_remark').value.trim() || null,
    };
    try {
      await api('/commissioning/locations', { method: 'POST', body: JSON.stringify(body) });
      toast('已创建位置', true); closeModal();
      await reloadLocations();
    } catch (e) { toast(e.message); }
  }
  function openLocEdit(lid) {
    const l = S.locs.find(x => x.id === lid); if (!l) return;
    openModal('<h3>编辑位置</h3>' +
      '<label>名称</label><input id="cs_le_name" value="' + escAttr(l.name) + '" />' +
      '<div class="grid cols-2"><div><label>位置编码（可空）</label><input id="cs_le_code" value="' + escAttr(l.code || '') + '" /></div>' +
      '<div><label>类型（可空，选择或输入）</label><div class="combo"><input id="cs_le_type" class="combo-input" value="' + escAttr(l.node_type || '') + '" placeholder="选择或输入（可空）" autocomplete="off"><div id="cs_le_type_box" class="combo-list"></div></div></div></div>' +
      '<div class="grid cols-2"><div><label>排序</label><input id="cs_le_sort" type="number" value="' + (l.sort_order || 0) + '" /></div>' +
      '<div><label>启用</label><select id="cs_le_active"><option value="true"' + (l.is_active ? ' selected' : '') + '>启用</option>' +
      '<option value="false"' + (l.is_active ? '' : ' selected') + '>停用</option></select></div></div>' +
      '<label>备注</label><textarea id="cs_le_remark">' + esc(l.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitLocEdit" data-args="' + escA(JSON.stringify([lid])) + '">保存</button></div>');
    bindLocTypeCombo("cs_le_type", "cs_le_type_box");
  }
  async function submitLocEdit(lid) {
    // F3-06：位置名称必填（同 submitNodeEdit / submitCatEdit）
    const _lm = $('#cs_le_name').value.trim();
    if (!_lm) { toast('位置名称不能为空'); return; }
    const body = {
      name: _lm,
      code: $('#cs_le_code').value.trim() || null,
      node_type: $('#cs_le_type').value.trim() || null,
      sort_order: +$('#cs_le_sort').value || 0,
      is_active: $('#cs_le_active').value === 'true',
      remark: $('#cs_le_remark').value.trim() || null,
    };
    try {
      await api('/commissioning/locations/' + lid, { method: 'PATCH', body: JSON.stringify(body) });
      toast('已保存', true); closeModal();
      await reloadLocations();
    } catch (e) { toast(e.message); }
  }
  async function deleteLoc(lid) {
    const l = S.locs.find(x => x.id === lid); if (!l) return;
    const ok = await confirmOverlay('删除位置「' + l.name + '」？\n仅当无子位置时可删。');
    if (!ok) return;
    try {
      await api('/commissioning/locations/' + lid, { method: 'DELETE' });
      toast('已删除', true);
      if (S.locSel === lid) S.locSel = null;
      await reloadLocations();
    } catch (e) { toast(e.message); }
  }

  // ---- 模板 CRUD ----
  /** 列表页「调试项」列的内容：**只报数量**（完整清单进 `title` 悬停可见）。
   *
   *  🔴 2026-10-20 使用者订正：原写法把每个调试项**全文**列出来
   *     （「1. 1号泵手动启停；2. 2号泵手动启停；…」），一项模板有十几条时该列能撑到
   *     整屏宽 ⇒ 表格 `table-layout:auto` 把其余列挤扁 ⇒ **操作列按钮被压成两行**
   *     （截图里「迁移/编辑/共享/删除」竖排），看起来像"按钮样式变了"。
   *     ⇒ 列表只需回答「有几个」；要看内容点「编辑」进弹窗（那里是完整矩阵表）。
   *  ⚠️ **文案恒定同字数**（`前置N项 / 调试N项`，含 0）：两段都是「数字 + 项」，
   *     0 也照样出现 ⇒ 该列 max-content 只随**数字位数**变（1→2 位），不随「有无前置」跳变
   *     ⇒ 满足 §4.3 / `R-0159`「列宽与状态无关」。⚠️ 别改回「有前置才显示」——
   *     那会让 0↔非0 时整表横向重排（本仓已吃过一次，见 `tplListHtml` 状态列的长注释）。
   *  ⚠️ **不给这列写死宽**：`.tbl` 走全局 `table-layout:auto`，数量文案极短（≤12 字符），
   *     列宽由「状态」列与「操作」列（`u-minw190`）主导 ⇒ 写死反而会挤掉操作列。 */
  function tplItemsCell(t) {
    const list = t.items || [];
    const presN = (t.preconditions || []).filter(Boolean).length;
    const full = list.map((it, i) => (i + 1) + '. ' + (it.name || '')).join('\n') +
      (presN ? '\n前置条件：' + (t.preconditions || []).filter(Boolean).map(p => p.name || '').join('、') : '');
    return '<td class="u-nowrap" title="' + escAttr(full || '（无调试项）') + '">' +
      '<span class="muted">前置' + presN + '项</span> / 调试' + list.length + '项</td>';
  }

  /** 列表「名称」格：`u-minw300` 撑住长模板名不换行 + `title` 兜住超长名（悬停看全名）。
   *  ⚠️ 2026-10-20 使用者要求「名称列留宽点，长名也不换行」；2026-12-15 从 `u-minw280`
   *     提到 `u-minw300`：e2e 实测 minw280 在 1440 视口下名称列仅 295px，低于用例的
   *     ≥300px 判据（v1.17.0 tag CI 因此卡住镜像发布）。
   *  ⚠️ **为什么给 `min-width` 而不是 `width`**：`.tbl` 走全局 `table-layout:auto`，
   *     列宽 = 内容 max-content 与容器剩余空间的分配结果。写 `width:300px` 会**顶死**，
   *     名称短时也占 300px、把其它列挤掉；`min-width` 才是「至少这么宽，短名不浪费」。
   *  ⚠️ 模板名**可以很长**（「常规机电设备 · 给排水与消防 / 清水泵」这种），超过 min-width
   *     仍会换行 —— 此时 `title` 保证信息不丢（`u-ellip` 未加：换行可读性优于省略号，
   *     且 `.tbl` 是 auto 布局，强行 `nowrap`+省略号会让长名整段看不见）。 */
  /** 列表「适用物料」格（§7.1）：**只报数量**（「适用物料 N」），完整清单进 `title` 悬停可见。
   *  🔴 2026-12-16（使用者：物料多后列高撑高、按钮和状态被挤成两行）：与 `tplItemsCell` 同款取舍 ——
   *     原写法显示「前 2 个物料名 + 等 N 个」，名字一长（「M004 Codex单码测试设备、M005 演示编码器
   *     等 4 个」）在 `.tbl` 的 `table-layout:auto` 下把「状态」「操作」两列挤扁：状态 pill 折成
   *     2 行、操作按钮折成 2 行、整行 47px→69px（1440 视口实测）。列表只回答「有几个」；
   *     要看谁是「编辑」进弹窗的完整表格。⚠️ 名称是否已缓存都出**同一文案**（避免加载前后列宽跳）。
   *  ⚠️ **不要**在这里逐行请求物料（100 行 = 100 次查询）；清单只在打开编辑弹窗时取一次缓存到 `S._matName`。 */
  function tplMatCell(t) {
    const ids = t.material_ids || [];
    if (!ids.length) return '<td class="muted u-fs12 u-nowrap" title="未设适用物料：候选不按物料初筛/排序">未设</td>';
    const m = S._matName || {};
    const named = ids.map(id => m[id]).filter(Boolean);
    const tip = '共 ' + ids.length + ' 个：' + (named.join('、') || '（名称未加载）');
    return '<td class="u-fs12 u-nowrap" title="' + escAttr(tip) + '">适用物料 ' + ids.length + '</td>';
  }

  function tplNameCell(t) {
    return '<td class="u-minw300" title="' + escAttr(t.name || '') + '">' + esc(t.name) + '</td>';
  }

  async function tplListHtml() {
    const cat = S.cats.find(c => c.id === S.tplCatId);
    if (!cat) return '<div class="muted u-para">请先在左侧选择一个分类（叶子分类可新建模板；带滞留模板的分支分类可查看并迁移）。</div>';
    await loadTpls(cat.id);
    const isBranch = S.cats.some(x => x.parent_id === cat.id);
    const rows = S.tpls.map(t => {
      const ops =
        (canWrite() ? '<button class="sm ghost" data-act="Commissioning.openTplMove" data-args="' + escA(JSON.stringify([t.id])) + '" title="迁移到该项目其它叶子分类">迁移</button>' : '') +
        (!isBranch && canWrite() ? '<button class="sm ghost" data-act="Commissioning.openTplModal" data-args="' + escA(JSON.stringify([t.id])) + '">编辑</button>' : '') +
        // v2.6：放入共享模板库（**复制一份**进池）。⚠️ 只给叶子分类下的模板 ——
        // 滞留模板（分支分类下、已不可用于生成设备）不该被推广出去。
        (!isBranch && canWrite()
          // R-0158：停用的模板不得被推广出去 ⇒ 置 `disabled`（后端 /share 同样 400）。
          // ⚠️ 用 `disabled` 而不是隐藏：隐藏会让同列其它按钮左右横跳（§4.3 禁位移）。
          ? (t.is_active
            ? '<button class="sm ghost" data-act="Commissioning.shareTplToLibrary" data-args="' + escA(JSON.stringify([t.id])) + '" title="复制一份到共享模板库（放入后对所有登录用户可见）">共享</button>'
            : '<button class="sm ghost" disabled title="该模板已停用，不能放入共享模板库">共享</button>')
          : '') +
        (canWrite() ? '<button class="sm ghost" data-act="Commissioning.deleteTpl" data-args="' + escA(JSON.stringify([t.id])) + '">删除</button>' : '');
      return '<tr>' + tplNameCell(t) +
          tplItemsCell(t) +
          tplMatCell(t) +
        // 状态列**两态都出角标**（使用者 2026-09-27：原来「启用」渲染成空 `<td>`，看不出这列在说什么）。
        // ⚠️ 这不只是"好不好看"：`.tbl` 无自定义规则 ⇒ 走全局 `table{width:100%}` + **默认
        //    `table-layout:auto`** ⇒ 列宽由内容决定再拉伸到 100%。空单元格 ↔ 角标会让该列
        //    max-content 在「0」与「一个角标宽」之间跳，差额被**摊回其它列** ⇒ **整表横向重排**
        //    （实测切换一次：状态列宽 Δ21.05px、操作列左边缘 Δ9.7px，五列宽度全变）。
        // ⚠️ 所以两枚角标**必须同字数 + 同 `.pill` 基类**（`.pill.ok` 只改颜色、不动几何）。
        //    改文案（如「启用」→「已启用」）就会让这条不变量失效 ⇒ 守卫
        //    `tests/e2e/test_commissioning_shared_library.py::test_status_toggle_does_not_reflow_the_table`
        // 🔴 2026-12-16：状态列与操作列加 `u-nowrap` —— 防 `table-layout:auto` 在其它列内容变长时
        //    把这两列挤窄（pill/按钮文字折成两行、行高被撑高；使用者报「按钮和状态应该和单行一样」）。
        '<td class="u-nowrap">' + (t.is_active ? '<span class="pill ok">启用</span>' : '<span class="pill">停用</span>') + '</td>' +
        // ⚠️ 操作列的多枚按钮**必须包一层带 `gap` 的 flex**（2026-09-27 使用者报「按钮紧贴」）：
        //    按钮直接串在 `<td>` 里是**行内相邻**、彼此 0 间距，`ghost` 还各带 1px 边框 ⇒ 视觉上
        //    两枚按钮的边框贴在一起像一枚。零新增类 —— `u-g8` 是既有工具类（§4.5：先 grep 复用）。
        '<td class="u-minw190 u-nowrap"><div class="d-flex u-g8">' + ops + '</div></td></tr>';
    }).join('');
    const headLeft =
      '<span class="sec-title u-fs13 u-m0">模板（分类：' + esc(catPath(cat.id)) + '）</span>' +
      (!isBranch && canWrite() ? '<button class="sm" data-act="Commissioning.openTplModal" data-args="[null]">＋ 新建模板</button>' : '');
    // v2.3：分类加子层只「滞留」模板（不再冻结设备）；滞留=不可再用于生成设备，可迁移到叶子恢复
    const hint = isBranch
      ? (S.tpls.length
        ? '<div class="u-para cs-warnbox">⚠️ 该分类已加子层（非叶子），下面 <b>' + S.tpls.length + '</b> 个模板为<b>滞留模板</b>：冻结不可再用于生成设备（已生成设备不受影响）。可将它们「迁移」到叶子分类后继续使用，或删除（要恢复叶子需先删掉误加的子分类）。</div>'
        : '')
      : '<span class="muted u-fs11">模板只能挂在分类树叶子下；生成设备即复制该 items 快照</span>';
    const empty = isBranch
      ? '<tr><td colspan="6" class="muted">该分支分类下无模板（若加子层前挂有模板，此处会提示滞留并可迁移）</td></tr>'
      : '<tr><td colspan="6" class="muted">该分类暂无模板</td></tr>';
    return '<div class="d-flex u-aic u-g10 u-mb4 u-fww">' + headLeft + '</div>' + hint +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>名称</th><th>前置/调试项</th>' +
      '<th>适用物料</th><th>状态</th><th>操作</th></tr></thead>' +
      '<tbody>' + (rows || empty) + '</tbody></table></div>';
  }

  // ==================== v2.6 共享模板库（跨项目「来源」库） ====================
  //
  // 三条语义（与后端 v2.6 逐条对应，UI 文案也必须体现，否则使用者会按错的心智操作）：
  //   · 池内模板**不属任何项目** ⇒ 对**所有登录用户可见**（含无本项目权限者），
  //     但**不暴露**项目名 / 分类名（后端已把 category_name 固定成「共享模板库」）；
  //   · 池内模板**不能直接用于生成设备**（设备必须挂在某个项目节点 + 分类下）
  //     ⇒ 唯一使用路径是「复制到本项目」；
  //   · 复制是**值拷贝** ⇒ 源模板后续改动**不会**同步到已复制的模板。
  async function loadSharedTpls() {
    const list = await api('/commissioning/templates?scope=shared');
    S.sharedTpls = Array.isArray(list) ? list : [];
    // R-0156 勾选态修剪：只留「还挂在列表里」**且**「仍然启用」的 id。
    // ⚠️ 为什么必须修剪：勾选态是跨重渲染保存的（`S.sharedSel`），而池内模板可能被**别人**
    //    删掉 / 停用 ⇒ 留着已不可复制的 id，会让「已选 N 个」与实际能提交的清单不一致
    //    （表现为：勾了 3 个、提交 3 条、回来 1 条「模板已停用」）。
    const copyable = new Set(S.sharedTpls.filter(t => t.is_active).map(t => t.id));
    S.sharedSel = S.sharedSel.filter(id => copyable.has(id));
  }

  /** 只重渲共享库这一块卡片（勾选 / 全选后用）。
   *  ⚠️ 刻意**不**调 `renderTemplates(#cs_main)`：那会重建整页（含左侧分类树 + 上方项目下拉），
   *     勾一个复选框整页闪一次、滚动位置也会跳。卡片高度由行数决定 ⇒ 原地换 innerHTML 零位移。 */
  function renderSharedCard() {
    const el = document.getElementById('cs_sh_card');
    if (el) el.innerHTML = sharedListHtml();
  }

  /** 共享库卡片：勾选列 + 列表 + 工具区（批量复制 / 新建）+ 单条「复制到本项目」快捷路径。 */
  function sharedListHtml() {
    // ── v2.6 后续 §19.2：本区按钮显隐必须与**后端判据对齐**（使用者 2026-09-27 拍板）──
    // 后端 `_require_shared_write` = 「`user:manage` **或** `commissioning:write`」（**含 admin 直通**），
    // 而 `canWrite()` 只查 `commissioning:write`（**不含 admin**）⇒ 原写法「**前端比后端严**」：
    // admin 若恰无该码会**看不见按钮**、而后端其实是放行的。
    const canWriteShared = canWrite() || isAdminUser();
    // ⚠️ 但「复制到本项目」**不能**套这个判据：它只需**目标项目的 write**（后端在 `copy` 里校验），
    //    并**不需要**全局写码。若也要求全局码，就把「多数人」挡在门外了 —— 而复制恰恰是**高频的多数人动作**
    //    （编辑/删除才是少数人的维护动作）。这与「前端比后端严」是**同一类毛病**，故这里按**读权限**显示；
    //    真正的闸门在后端（目标项目 write + 叶子分类校验）。
    const canCopyOut = canRead();
    // R-0156：**可复制的项 = 启用态**（停用 = 冻结一切新用途，见 R-0158）。
    // 勾选列只在「能复制」时才渲染 —— 不能复制的人看到一排勾选框只会困惑。
    const selectable = S.sharedTpls.filter(t => t.is_active);
    const selSet = new Set(S.sharedSel);
    const allChecked = selectable.length > 0 && selectable.every(t => selSet.has(t.id));
    const rows = S.sharedTpls.map(t => {
      // 🔴 2026-10-20（R-0043）：「调试项」列只报数量、清单进 `title` —— 与 `tplListHtml`
      //   **共用同一函数** `tplItemsCell`。两处各写一遍必然分叉（文案/宽度/格式漂移），
      //   而共享库这张表列更多、更容易把操作列挤扁。
      // ⚠️ R-0158：停用项只能看、不能复制 —— 按钮置 `disabled`（后端同样返回 400，这是双保险）。
      // ⚠️ 用 `disabled` 而不是隐藏：隐藏会让同列其它按钮左右横跳（§4.3 禁位移）。
      const copyBtn = t.is_active
        ? '<button class="sm" data-act="Commissioning.openSharedCopy" data-args="' + escA(JSON.stringify([t.id])) + '" title="复制一份到本项目的分类叶子（共享模板不能直接生成设备）">复制到本项目</button>'
        : '<button class="sm" disabled title="该模板已停用，不能复制（可在「编辑 → 状态」里启用）">复制到本项目</button>';
      const ops =
        (canWriteShared ? '<button class="sm ghost" data-act="Commissioning.openSharedTplModal" data-args="' + escA(JSON.stringify([t.id])) + '">编辑</button>' : '') +
        (canCopyOut ? copyBtn : '') +
        (canWriteShared ? '<button class="sm ghost" data-act="Commissioning.deleteSharedTpl" data-args="' + escA(JSON.stringify([t.id])) + '">删除</button>' : '');
      // 停用项**不给**复选框（全选也只覆盖启用项）⇒ 批量结果里不会混进「已停用、已跳过」的噪声
      const pick = canCopyOut
        ? '<td>' + (t.is_active
          ? '<input type="checkbox" class="libtag-ck u-wauto" data-act="Commissioning.toggleSharedSel" data-ev="change" data-args="' +
            escAttr(JSON.stringify([t.id, '$checked'])) + '"' + (selSet.has(t.id) ? ' checked' : '') + ' />'
          : '') + '</td>'
        : '';
      return '<tr>' + pick + tplNameCell(t) +
        tplItemsCell(t) +
        // 同 `tplListHtml`：状态列**两态都出角标** + 两枚**同字数/同 `.pill` 基类** ——
        // 理由（列宽不变量）与实测读数见那里的长注释，别只挑一处改。
        '<td class="u-nowrap">' + (t.is_active ? '<span class="pill ok">启用</span>' : '<span class="pill">停用</span>') + '</td>' +
        // ⚠️ 同 `tplListHtml`：操作列多按钮必须包带 `gap` 的 flex，否则按钮紧贴（使用者 2026-09-27 报）。
        '<td class="u-minw190 u-nowrap"><div class="d-flex u-g8">' + ops + '</div></td></tr>';
    }).join('');
    return '<div class="d-flex u-aic u-g10 u-mb4 u-fww">' +
      '<span class="sec-title u-fs13 u-m0">共享模板库（跨项目）</span>' +
      // ⚠️ 「已选 N 个」**恒显**（不在 0 时消失）、靠右的控件组挂 `.u-mla`
      //    ⇒ 计数位数的变化被 `margin-left:auto` 吃掉，右侧按钮一个像素都不动；
      //    「批量复制」未选中时用 `disabled` 而不是隐藏，同理。
      //    两条都是 §4.3 的硬要求（提示文字显隐 / 长短变化不得导致页面位移）。
      '<span class="muted u-fs11">共 ' + S.sharedTpls.length + ' 个' +
      (canCopyOut ? ' · 已选 ' + S.sharedSel.length + ' 个' : '') + '</span>' +
      '<span class="u-mla d-flex u-g10">' +
      (canCopyOut ? '<button class="sm" data-act="Commissioning.openSharedBatchCopy"' +
        (S.sharedSel.length ? '' : ' disabled') + '>批量复制到本项目</button>' : '') +
      (canWriteShared ? '<button class="sm" data-act="Commissioning.openSharedTplModal" data-args="[null]">＋ 新建共享模板</button>' : '') +
      '</span></div>' +
      '<div class="u-para cs-warnbox">共享模板<b>不属任何项目</b>，所以<b>不能直接用于生成设备</b>' +
      '（设备必须挂在某个项目的节点 + 分类下）。要用就点「复制到本项目」，拷一份到本项目的分类叶子。' +
      '复制是<b>值拷贝</b>：之后改共享库里的这份，<b>不会</b>影响任何已复制的模板。</div>' +
      '<div class="tbl-scroll"><table class="tbl">' +
      '<thead><tr>' +
      (canCopyOut ? '<th class="u-minw22"><input type="checkbox" class="libtag-ck u-wauto" ' +
        'data-act="Commissioning.toggleAllShared" data-ev="change" data-args="[&quot;$checked&quot;]"' +
        (allChecked ? ' checked' : '') + ' title="全选可复制的模板（停用项不可选）" /></th>' : '') +
      '<th>名称</th><th>前置/调试项</th><th>状态</th><th>操作</th></tr></thead>' +
      '<tbody>' + (rows || '<tr><td colspan="' + (canCopyOut ? 5 : 4) +
        '" class="muted">共享模板库暂无模板</td></tr>') + '</tbody></table></div>';
  }

  /** 表单收集（调试项 + 前置条件）。
   *  ⚠️ 刻意**独立**于 `submitTpl` 里那段内联收集：不去动既有的「项目内模板提交」路径 ——
   *     那条路径已被大量用例覆盖，为「共享」这一个新功能改它有百害而无一利。
   *  🔴 v3.1 终态：调试项只收集**两要素**（`name` 调试内容 + `expected` 预期效果）——
   *     「通过判据 / 测试数据 / 备注」三次订正后全部移出模板（见 `_tplItemRow` 注释）。 */
  function collectTplForm() {
    const items = [];
    document.querySelectorAll('#cs_t_items .cs_ti_name').forEach(inp => {
      const name = inp.value.trim();
      if (!name) return;
      const row = inp.closest('.cs-ti-row') || inp.closest('.d-flex');
      // ⚠️ `stages` 缺省 = 不属于任何阶段（§12.1 #2）⇒ 不勾就写 []，**不是**"通用"
      items.push(Object.assign(_tiVals(row), { name: name, stages: _itemStageIds(row) }));
    });
    const pres = [];
    document.querySelectorAll('#cs_t_pres .cs_tp_name').forEach(inp => {
      const name = inp.value.trim();
      if (!name) return;
      const remEl = inp.closest('.d-flex').querySelector('.cs_tp_remark');
      pres.push({ name: name, remark: (remEl && remEl.value.trim()) || null });
    });
    return { items: items, pres: pres };
  }

  /** 取一行的要素（② 预期效果；`name` 由调用方单独给）。
   *  ⚠️ **不再收集 `remark`**（2026-10-10 使用者定）：模板侧「备注」已删 ——
   *    实查存量数据，它写的就是「指示灯状态正常」这类**判定标准**，与「预期效果」重复；
   *    而真正的备注（本轮实测要说明的其它事项）在**调试端**逐项填，落 `record_items.note`。
   *  ⚠️ 空串一律归一成 `null`（沿用既有口径）—— 免得 JSONB 里堆一串 `""`。
   *  ⚠️ **不写 `remark` 键**（而非写 null）：让存量模板重开时该项显示为空，
   *    提示使用者「该语义已并入预期效果」；写入 null 反而会让人以为填过。 */
  function _tiVals(row) {
    const el = row && row.querySelector('.cs_ti_expected');
    return { expected: (el && el.value.trim()) || null };
  }

  /** 新建 / 编辑**共享模板**（池内）。字段与项目内模板一致，但没有「所属分类」这一栏。 */
  function openSharedTplModal(tplId) {
    const t = tplId ? S.sharedTpls.find(x => x.id === tplId) : null;
    const items = t ? (t.items || []) : [];
    const pres = t ? (t.preconditions || []) : [];
    openModal('<h3>' + (t ? '编辑共享模板' : '新建共享模板') + '</h3>' +
      '<div class="u-para cs-warnbox">这里是<b>跨项目来源库</b>：模板不属任何项目、' +
      '<b>不能直接生成设备</b>，要用需复制到某个项目的分类叶子。</div>' +
      '<label>模板名称</label><input id="cs_t_name" value="' + escAttr(t && t.name) + '" placeholder="如：球机调试 · 通用" />' +
      '<label>描述</label><input id="cs_t_desc" value="' + escAttr(t && t.description) + '" />' +
      '<div class="u-para"><b>调试前置条件（0~n 可选）</b>' +
      '<div id="cs_t_pres">' + tplPresEditor(pres) + '</div>' +
      '<button class="sm ghost" data-act="Commissioning.tplPreAdd">＋ 添加前置条件</button></div>' +
      '<div class="u-para"><b>调试项（≥1）</b>' +
      // ⚠️ 共享模板**不设阶段归属**：阶段是**项目级字典**，而池内模板不属任何项目 ⇒
      //    这里没有可列出的候选。若强行允许勾选，存的会是某个项目的 stage_id，复制到别的项目
      //    就成了**悬空引用**（该项在任何阶段都不出现 —— 「静默丢弃」类事故）。
      //    ⇒ 阶段归属留到「复制到项目」之后、在项目内模板里逐项勾选（见下方提示）。
      // ⚠️ `u-mb4`：**与上方「＋ 添加前置条件」按钮对齐间距**（2026-10-20 使用者报障）。
      //    前置条件那侧的 4px 来自行容器的 `.st-010{margin:4px 0}`；调试项这侧是 `.tbl-scroll`
      //    （`margin:0`）⇒ 实测前 4px / 后 **0px**，按钮直接贴住表格边框，看起来两处松紧不一。
      //    🔴 对齐的是**按钮到上方内容的距离**，不是「两段之间的空白」—— 别用 `u-mtN` 加在按钮上，
      //    那会让两个按钮**各自**离自己的内容更远，反而更不一致（且 `.u-para` 的 `margin` 简写会盖掉）。
      '<div id="cs_t_items" class="u-mb4" data-with-stages="false">' + tplItemsEditor(items, 0, false) + '</div>' +
      '<button class="sm ghost" data-act="Commissioning.tplItemAdd">＋ 添加调试项</button>' +
      '<div class="muted u-fs11 u-mt6">⚠️ 共享模板不设「调试项所属阶段」——阶段是各项目自己的划分。' +
      '复制到某个项目后，请在该项目的模板里为每项勾选阶段。</div></div>' +
      (t ? '<label>状态</label><select id="cs_t_active"><option value="true"' + (t.is_active ? ' selected' : '') + '>启用</option>' +
        '<option value="false"' + (t.is_active ? '' : ' selected') + '>停用</option></select>' : '') +
      '<label>备注</label><textarea id="cs_t_remark">' + esc(t && t.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitSharedTpl" data-args="' + escAttr(JSON.stringify([(tplId || null)])) + '">保存</button></div>', '900px');
    // 与项目内弹窗同一条收口（此处无阶段列 ⇒ 内部查不到矩阵表，自动空转）：
    // 保持「弹窗渲染完就跑一次列头对齐」这个约定只有一处，将来共享模板若也加阶段不用补。
    _syncAllStageColHeads($('#cs_t_items'));
  }

  async function submitSharedTpl(tplId) {
    const form = collectTplForm();
    if (!form.items.length) { toast('模板至少包含 1 个调试项'); return; }
    // ⚠️ 池内模板**强制清空 stages**（§12.1 #2 的守卫）：阶段是项目级字典，池内模板不属任何项目
    //    ⇒ 任何 stage_id 在别的项目里都是悬空引用（该项会静默不出现在任何阶段）。
    //    这里清空是**双保险**（弹窗本就不渲染阶段控件；防的是直调 / 未来误加控件）。
    form.items.forEach(it => { it.stages = []; });
    const base = {
      name: $('#cs_t_name').value.trim(),
      description: $('#cs_t_desc').value.trim() || null,
      items: form.items,
      preconditions: form.pres,
      remark: $('#cs_t_remark').value.trim() || null,
    };
    if (!base.name) { toast('请填写模板名称'); return; }
    try {
      if (tplId) {
        const upd = Object.assign({}, base);
        upd.is_active = $('#cs_t_active').value === 'true';
        await api('/commissioning/templates/' + tplId, { method: 'PATCH', body: JSON.stringify(upd) });
      } else {
        await api('/commissioning/templates/shared', { method: 'POST', body: JSON.stringify(base) });
      }
      toast('共享模板已保存', true);
      closeModal();
      await loadSharedTpls();
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }

  /** 把**项目内**模板复制一份放进共享模板库（原模板不动）。 */
  async function shareTplToLibrary(tid) {
    const t = S.tpls.find(x => x.id === tid); if (!t) return;
    // R-0158：停用 = 冻结一切新用途 ⇒ 停用的模板不得被**推广**出去（后端同样 400）
    if (!t.is_active) { toast('该模板已停用，不能放入共享模板库'); return; }
    // ⚠️ 用 `confirmTyping`（逐字输入才解锁「确定」）而非 `confirmOverlay`：
    //    「放入共享库」是一次**可见性范围变更** —— 放入后它对所有登录用户可见（含无本项目权限者）。
    //    它虽然可撤销（删掉池内那份即可），但风险级别与「删自己项目里一个模板」不同：
    //    后者只影响自己，前者是**信息暴露**，一旦有人复制走就收不回来（§5.4 的口径）。
    // ⚠️ `confirmTyping` 的 msg **只能单段纯文本**（§5.4：走 esc() 且容器无 white-space ⇒
    //    换行与 `**` 都会原样失真）⇒ 这里刻意写成一段，不换行、不用 markdown 标记。
    const ok = await confirmTyping(
      '把「' + t.name + '」放入共享模板库 —— 放入后它对所有登录用户可见（含没有本项目权限的人），'
      + '只暴露模板本身（名称 / 调试项 / 前置条件），不会暴露项目名与分类名；原模板仍留在本项目、照旧可用。',
      '共享',
      '这是可见性范围变更：请输入「共享」二字以确认');
    if (!ok) return;
    try {
      await api('/commissioning/templates/' + tid + '/share', { method: 'POST' });
      toast('已放入共享模板库', true);
      await loadSharedTpls();
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }

  /** 把共享模板**复制到本项目**的某个叶子分类（= 使用它的唯一路径）。 */
  function openSharedCopy(id) {
    const t = S.sharedTpls.find(x => x.id === id); if (!t) return;
    // R-0158：停用 = 冻结一切新用途 ⇒ 前端先拦一道（按钮已 `disabled`，这里是防直调 / 键控）
    if (!t.is_active) { toast('该模板已停用，不能复制（可在「编辑 → 状态」里启用）'); return; }
    const leaves = catLeaves(S.cats);
    if (!leaves.length) { toast('本项目还没有叶子分类，请先在左侧把分类树建好'); return; }
    openModal('<h3>复制共享模板到本项目</h3>' +
      '<p class="u-para muted">将复制「' + esc(t.name) + '」（含 ' + (t.items || []).length +
      ' 个调试项）到本项目，生成一份<b>本项目自己的</b>模板 —— 之后共享库的改动<b>不会</b>同步过来。</p>' +
      '<label>目标分类（本项目叶子）</label>' +
      '<select id="cs_sc_cat">' + leaves.map(c => '<option value="' + c.id + '">' + escAttr(catPath(c.id)) + '</option>').join('') + '</select>' +
      '<label>模板名称（可改，避开目标分类下重名）</label><input id="cs_sc_name" value="' + escAttr(t.name) + '" />' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitSharedCopy" data-args="' + escAttr(JSON.stringify([id])) + '">复制</button></div>');
  }

  async function submitSharedCopy(id) {
    const cat = +$('#cs_sc_cat').value;
    const name = $('#cs_sc_name').value.trim();
    try {
      await api('/commissioning/templates/' + id + '/copy',
        { method: 'POST', body: JSON.stringify({ target_category_id: cat, name: name || null }) });
      toast('已复制到本项目', true);
      closeModal();
      S.tplCatId = cat;          // 切到目标分类，让使用者立刻看到复制结果
      await loadTpls(cat);
      await loadSharedTpls();
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }

  async function deleteSharedTpl(tid) {
    const t = S.sharedTpls.find(x => x.id === tid);
    const ok = await confirmOverlay(
      '从共享模板库删除「' + (t ? t.name : '') + '」？\n\n' +
      '已复制到各项目的模板不受影响（复制是值拷贝）。\n\n' +
      '提示：若只是暂时不想让人用，建议改用「编辑 → 状态：停用」—— 删除后各项目新建时就没得选了。');
    if (!ok) return;
    try {
      await api('/commissioning/templates/' + tid, { method: 'DELETE' });
      toast('已删除', true);
      await loadSharedTpls();
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }

  // ─────────────── R-0156：共享库勾选 / 全选 / 批量复制到本项目 ───────────────
  // 分工（与单条「复制到本项目」的关系）：
  //   · 单条 = 操作列里的**快捷路径**（点一下就走），保留不动；
  //   · 批量 = 勾选 N 条 → 工具区「批量复制到本项目」→ **一次弹窗只选一个目标分类**。
  // ⚠️ 勾选态存在 `S.sharedSel`（不是 DOM）：卡片会整块重渲（`renderSharedCard`），
  //    DOM 里的 checked 只是它的投影 —— 反过来读 DOM 会在重渲后丢状态。
  /** 勾选 / 取消一个共享模板（`$checked` 由委托层传元素当前态）。 */
  function toggleSharedSel(id, checked) {
    const t = S.sharedTpls.find(x => x.id === id);
    if (!t || !t.is_active) return;      // 停用项不可选（后端同样拒，这是前端双保险）
    const has = S.sharedSel.indexOf(id) >= 0;
    if (checked && !has) S.sharedSel.push(id);
    if (!checked && has) S.sharedSel = S.sharedSel.filter(x => x !== id);
    renderSharedCard();
  }

  /** 表头全选：只覆盖**可复制**的项。
   *  ⚠️ 刻意不把停用项也勾上 —— 否则使用者点一次「批量复制」，结果弹窗里一半是
   *     「未复制：模板已停用」的噪声，真正的失败反而被淹掉。 */
  function toggleAllShared(checked) {
    S.sharedSel = checked ? S.sharedTpls.filter(t => t.is_active).map(t => t.id) : [];
    renderSharedCard();
  }

  /** 批量复制弹窗：**只选一个目标分类**（使用者 2026-09-27 拍板）。 */
  function openSharedBatchCopy() {
    const tpls = S.sharedSel.map(id => S.sharedTpls.find(t => t.id === id)).filter(Boolean);
    if (!tpls.length) { toast('请先勾选要复制的共享模板'); return; }
    const leaves = catLeaves(S.cats);
    if (!leaves.length) { toast('本项目还没有叶子分类，请先在左侧把分类树建好'); return; }
    openModal('<h3>批量复制共享模板到本项目</h3>' +
      '<p class="u-para muted">把下面 <b>' + tpls.length + '</b> 个共享模板复制到所选的<b>同一个</b>分类叶子，' +
      '生成本项目自己的模板副本 —— 之后共享库的改动<b>不会</b>同步过来。</p>' +
      '<label>目标分类（本项目叶子）</label>' +
      '<select id="cs_sbc_cat">' +
      leaves.map(c => '<option value="' + c.id + '">' + escAttr(catPath(c.id)) + '</option>').join('') +
      '</select>' +
      '<div class="u-para muted u-fs12">目标分类下若有同名模板，会<b>自动加后缀</b>（如「球机-2」）—— 不会跳过、不会报错。' +
      '已停用的共享模板不会被复制，结果里会逐条说明。</div>' +
      '<div class="u-para"><b>将复制（' + tpls.length + '）</b>' +
      '<div class="u-fs12 muted">' + tpls.map(t => esc(t.name)).join('、') + '</div></div>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitSharedBatchCopy">复制</button></div>');
  }

  async function submitSharedBatchCopy() {
    const cat = +$('#cs_sbc_cat').value;
    const ids = S.sharedSel.slice();
    if (!ids.length) { toast('请先勾选要复制的共享模板'); return; }
    try {
      // 后端返回**逐条结果**（copied / renamed / rejected），前端照着渲染汇总弹窗。
      const r = await api('/commissioning/templates/batch-copy',
        { method: 'POST', body: JSON.stringify({ template_ids: ids, target_category_id: cat }) });
      S.sharedSel = [];          // 落库了 ⇒ 清空勾选（重渲后卡片与计数一起回到 0）
      S.tplCatId = cat;          // 切到目标分类，让使用者立刻看到复制结果
      await loadTpls(cat);
      await loadSharedTpls();
      renderTemplates($('#cs_main'));
      // ⚠️ 汇总**留在弹窗里**（替换弹窗内容 + 一个「关闭」出口），而不是 toast 一闪而过：
      //    批量动作可能一半成功一半被拒，使用者需要逐条看清「哪个改了名、哪个没进来」。
      sharedBatchSummary(r);
    } catch (e) { toast(e.message); }
  }

  /** 批量复制的结果汇总（渲染进弹窗）。`r` = `TemplateBatchCopyResult`。 */
  function sharedBatchSummary(r) {
    const tag = it => it.status === 'copied' ? '<span class="pill">已复制</span>'
      : it.status === 'renamed' ? '<span class="pill">改名后复制</span>'
        : '<span class="pill">未复制</span>';
    const rows = (r.items || []).map(it =>
      '<tr><td>' + esc(it.name || ('#' + it.template_id)) + '</td>' +
      '<td>' + tag(it) + '</td>' +
      '<td>' + esc(it.new_name || '—') + '</td>' +
      '<td class="muted">' + esc(it.reason || '') + '</td></tr>').join('');
    openModal('<h3>批量复制结果</h3>' +
      '<p class="u-para">目标分类：<b>' + esc(r.target_category_name || '') + '</b>　·　' +
      '共 <b>' + r.total + '</b> 个 —— 已复制 <b>' + r.copied + '</b>、' +
      '改名后复制 <b>' + r.renamed + '</b>、未复制 <b>' + r.rejected + '</b></p>' +
      '<div class="tbl-scroll"><table class="tbl">' +
      '<thead><tr><th>源模板</th><th>结果</th><th>落库名</th><th>说明</th></tr></thead>' +
      '<tbody>' + (rows || '<tr><td colspan="4" class="muted">（无条目）</td></tr>') + '</tbody></table></div>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="sm" data-act="closeModal">关闭</button></div>');
  }

  /** 模板项行里的「所属阶段」多选控件（`R-0161` 刀 5，2026-09-29）。
   *
   * 设计依据 §12.4.1：阶段勾选**复用项目里成熟的下拉复选框形态**（触发器 `▾` + 浮层值清单多选
   * + chip 展示已选 + 清除全部），**不新造组件**；`✓`「点浮层外部不关闭」与「接入
   * `App.closeAllColFilterPops()`」两条既有契约同样遵守。
   *
   * ⚠️ 与 `col_filter.js::ColFilter.scaffold` 的关系（**本任务最需要讲清的一点**）：
   *   `ColFilter` 面向的是「**整表按列**筛选」—— 一份 `filters` 映射 + `rows()/rowFields()`
   *   由调用方持有、模块只就地增删。而模板项的阶段是「**每一行各自一份**」的多选（行数不定、
   *   各行独立），**与 ColFilter 的数据模型不同构** ⇒ 强行塞进去要改共享模块的契约（
   *   而它被物资/采购/物资库三处共用，改它有连带风险）。
   *   ⇒ 这里**只复用它的视觉与交互词汇**（`.pop` / `.fbtn` / `.chip` 三个既有类）与收口函数，
   *     **不复用它的状态机**。⚠️ 这不是"两套实现"：它管的是列筛选、这里管的是行内字段值，
   *     两者职能不同（真正要防的"同一交互两套实现"是列筛选那种**逐行对称**的重复）。
   *
   * ⚠️ 状态存放 = **行 DOM 上的 `data-stages`**（逗号分隔 id），而不是一个 JS 侧 Map：
   *   行会被 `tplItemAdd` 动态插入、被 `tplItemDel` 直接 `remove()` ⇒ 若状态在 Map 里，
   *   删除行后要同步清理、插入行后要同步注册，两处都易漏（且 `tplItemDel` 是纯 DOM 删除、
   *   拿不到"哪一行"的稳定标识）。挂在 DOM 上则「行在状态在、行亡状态亡」，天然自洽。
   */
  function _itemStageIds(row) {
    const raw = (row && row.getAttribute('data-stages')) || '';
    return raw ? raw.split(',').map(x => +x).filter(x => x > 0) : [];
  }
  function _setItemStageIds(row, ids) {
    if (!row) return;
    row.setAttribute('data-stages', (ids || []).join(','));
  }
  // 🔴 2026-10-20：原 `_tiStageRow`（「当前正在编辑阶段归属的行」，供 ▾ 浮层回调用）已删除 ——
  //   阶段归属改为矩阵表内**就地勾选**，每个格子的 checkbox 自己 `closest('.cs-ti-row')` 找行，
  //   不再需要「记住当前行」这份跨调用的可变状态（少一个能忘的地方）。
  /** 本项目的阶段候选（编辑模板项归属用）——**含停用**，按 `sort_order` 排。
   *
   * ⚠️ 为什么**要**列停用阶段（2026-09-30 使用者订正，推翻本节上一版只列启用的做法）：
   *   阶段「停用」的语义是「**不再接受新的调试提交**」（§12.5，与模板/设备停用同族），
   *   它**不是**「把已有归属判为非法」。而模板项的阶段归属是**配置期**的字典勾选 ——
   *   停用某个阶段不该让配置界面「少一个选项」：使用者会以为阶段没了、或者以为
   *   某项归属被系统悄悄改掉了。⚠️ 已经勾了某停用阶段的项，**必须**仍能看见并取消它
   *   （否则那个 id 在 UI 上不可达 = 只能靠改库删）。
   *   ⇒ 全部列出，停用的加「停用」灰标（与阶段字典卡片 §`renderStages` 同一视觉词汇）。
   *   ⚠️ 与「提交弹窗步 1 只列启用」**不矛盾**：那里是**使用期**（要真提交，停用阶段确实
   *   不该出现，且候选由服务端 `/devices/{id}/stages` 按 is_active 下发）；这里是**配置期**。
   */
  function _stageChoices() {
    return (S.stages || [])
      .filter(s => s.project_id === S.projectId)
      .sort((a, b) => (a.sort_order || 0) - (b.sort_order || 0) || a.id - b.id);
  }
  // 🔴 2026-10-20：`_stageName(id)` / `_stageInactive(id)` 一并删除 —— 它们只服务于已删掉的
  //   行内 chip（chip 要显示名字、要判停用打灰标）。矩阵表里名字与停用态在**渲染那一刻**
  //   就从阶段字典取好了（表头竖排名 + `title` + `.off` 灰标），运行期不再需要按 id 反查。
  //   ⚠️ 阶段名仍完整可见：竖排名列 + `title` 全名（长名在竖排里被 `max-height` 截断也不丢信息）。

  /** 阶段 id 在候选字典里的序号（用于把 `data-stages` 排成稳定顺序）。
   *  ⚠️ 不在候选里的（阶段已被删）⇒ 排到末尾（返回大数），避免「已删阶段莫名跑到第一位」。
   *     UI 上是按阶段顺序读，不是按勾选先后。 */
  function _stageRank(id) {
    const i = _stageChoices().map(s => s.id).indexOf(id);
    return i < 0 ? 1e9 : i;
  }
  function _sortStageIds(ids) {
    // toSorted：与 `.slice().sort()` 等价但不额外分配中间数组。
    // 该 API 要求 Chromium 110 / Firefox 115 / Safari 16 —— 全部**低于**现基线
    // （Chromium 110 / Firefox 121 / Safari 16），见 docs/BROWSER_BASELINE.md。
    return (ids || []).toSorted((a, b) => _stageRank(a) - _stageRank(b));
  }

  /** 调试项区 = **矩阵勾选表**（2026-10-20 使用者选型，取代「行内 chips + ▾ 浮层」）。
   *
   *  🔴 为什么是矩阵：原形态把「已选阶段」以 chip 挤在行内固定 178px 里，**一个项勾 3 个以上
   *     阶段就换行**，行高逐行不同 ⇒ 整块看着乱（使用者原话「看着有点乱」）；而阶段数量
   *     不定，chip 形态无法给列宽 ⇒ 矩阵同时解决这两点：**行=调试项、列=阶段、格=勾选**，
   *     「哪一项在哪些阶段做」一眼可读，且行高恒定（列数只影响横向，不影响纵向）。
   *
   *  ⚠️ **横向滚动最小化**（使用者追加要求「尽量不要横向滚动」）：靠
   *     ① `table-layout:fixed` + **竖排表头**（阶段名 `writing-mode:vertical-rl`）
   *     ② 每个阶段列只占 28px —— 900px 弹窗内容宽 ~856px，扣掉序号/操作/两个输入列后
   *     可容纳 **10 个以上阶段**不滚动；阶段再多时列宽总和超出容器，由外层 `.tbl-scroll`
   *     兜底出横向滚动条（并挂 `ov-bar` 浮动指示条），不裁内容。
   *  ⚠️ 两个输入列**故意不给宽度**：fixed 布局下未声明宽的列平分剩余空间 ⇒ 阶段少时
   *     自动变宽（不浪费空白），阶段多时被压到 `min-width` 后触发滚动（而不是把格子挤没）。
   *
   *  🔴 **提交链路零改动**（本次改造的红线）：`.cs_ti_name` / `.cs_ti_expected` 类名不变、
   *     `data-stages` 仍挂在**行容器**上 ⇒ `collectTplForm` / `submitTpl` 只按这两个约定取值，
   *     不需要跟着改（`_itemStageIds(row)` 依旧成立，行容器从 `div` 变 `tr` 而已）。
   */
  function tplItemsEditor(items, baseNo, withStages) {
    const start = baseNo || 0;
    // `withStages` 缺省 = true（项目内模板：有阶段归属）；共享模板弹窗显式传 false（阶段是项目级字典）。
    const ws = withStages !== false;
    const list = items && items.length ? items : [{ name: '', remark: '' }, { name: '', remark: '' }];
    // 候选 = 本项目**全部**阶段（含停用，带「停用」灰标）—— 理由见 `_stageChoices` 的注释。
    const stages = ws ? _stageChoices() : [];
    return '<div class="tbl-scroll"><table class="tbl cs-ti-mtx">' +
      tplItemsCols(stages) +
      tplItemsHead(stages) +
      '<tbody>' + list.map((it, i) => _tplItemRow(it, start + i + 1, stages)).join('') + '</tbody>' +
      '</table></div>';
  }
  /** `<colgroup>`：列宽**全部写死**（`table-layout:fixed` 下这就是最终宽度）。
   *  ⚠️ 列宽只写在 `<col>` 的 class 上，**不用内联 style**（CSP `style-src 'self'` + 门禁 C4）。
   *  ⚠️🔴 **`<col>` 的个数必须与表头单元格个数逐个对齐**（序号 + 内容 + 预期 + N 个阶段 + 操作）。
   *     fixed 布局是**按序**把 `<col>` 挂到各列上的，少给一个就会整体错位：实测少给两个输入列的
   *     `<col>` 时，表头拿到的是 `[no=34, txt=30, txt=30, stg=30…]` ⇒ 阶段列实际宽度变成
   *     106/156/106（内容撑开），「窄列 + 竖排表头」整个前提失效。
   *     ⇒ 两个输入列**给 `<col>` 但不给 `width`**：fixed 布局把剩余宽度平分给它们
   *     （阶段少时自动变宽不浪费空白；阶段多时各自受 `.cs-ti-c-txt` 的 `min-width` 约束，
   *     再窄就由 `.tbl-scroll` 出横向滚动，而不是把格子挤没）。 */
  function tplItemsCols(stages) {
    return '<colgroup><col class="cs-ti-c-no" />' +
      '<col class="cs-ti-c-txt" /><col class="cs-ti-c-txt" />' +
      stages.map(() => '<col class="cs-ti-c-stg" />').join('') +
      '<col class="cs-ti-c-act" /></colgroup>';
  }
  /** 表头：固定三列 + 每个阶段一列（**列头 checkbox = 该阶段在所有项上都做**，
   *  名称竖排；停用阶段加灰标）。阶段为空 ⇒ 一列提示（不渲染阶段列）。
   *  ⚠️ 表头 checkbox 与行内 checkbox 是**同一交互的两个入口**（列全选 / 格勾选），
   *     状态由 `_syncStageColHead` 双向同步（含半选 `indeterminate`）。 */
  function tplItemsHead(stages) {
    if (!stages.length) {
      return '<thead><tr><th class="cs-ti-c-no">序</th><th class="cs-ti-c-txt">调试内容</th>' +
        '<th class="cs-ti-c-txt">预期效果</th>' +
        '<th class="cs-ti-c-act"></th></tr></thead>';
    }
    return '<thead><tr><th class="cs-ti-c-no">序</th><th class="cs-ti-c-txt">调试内容</th>' +
      '<th class="cs-ti-c-txt">预期效果</th>' +
      stages.map(s => {
        const off = s.is_active === false;
        return '<th class="cs-ti-c-stg" title="' + escAttr(s.name + (off ? '（停用：仍可勾选）' : '')) + '">' +
          '<label class="cs-ti-hcell">' +
          '<input type="checkbox" class="libtag-ck u-wauto cs-ti-ck" data-act="Commissioning.tplItemStageCol"' +
          ' data-ev="change" data-args="' + escAttr(JSON.stringify(['$el', '$value', '$checked'])) + '"' +
          ' value="' + s.id + '" />' +
          '<span class="cs-ti-vh' + (off ? ' off' : '') + '">' + esc(s.name) + '</span>' +
          '</label></th>';
      }).join('') +
      '<th class="cs-ti-c-act"></th></tr></thead>';
  }
  /** 单个调试项行（`tplItemAdd` 动态插入时复用同一渲染，防两处行形状分叉）。
   *  `stages` 为空 ⇒ 不渲染阶段格（共享模板弹窗 / 本项目尚无阶段）。
   *
   *  🔴 v3.1 终态：**单行两输入**（调试内容 + 预期效果）。
   *  🔴 当日晚两处订正：**不含「通过/不通过判断」**（使用者原话「通过与否不应该在模板里，
   *     应该是在调试阶段判定」⇒ 它是**运行时结论**，落 record_items.result，提交时逐项勾选），
   *     也**不含「测试数据」**（原话「测试数据也应是在测试中填写，不是在模板中」⇒ 它是
   *     **每次实测都不同的读数**，落 record_items.test_data，见 `_recRenderModal`）。
   *     两者都不是模板该持有的量 —— 判据：**「每次运行都不同」的量属调试端**。
   *  ⚠️ 行容器 class 仍是 `.cs-ti-row`、`data-stages` 仍挂在**行容器**上（`<tr>`）——
   *     阶段读写（`_itemStageIds` / `_setItemStageIds`）、增删行、提交取值，以及 e2e
   *     （`test_commissioning_tpl_item_stage_ui.py`）都锚在这上面，勿改名。
   *  ⚠️ 行首序号必须继续用 `span.muted.u-numcell`（`tplItemAdd` 取 max 编号就靠这个选择器）。 */
  function _tplItemRow(it, no, stages) {
    const ids = (it && Array.isArray(it.stages)) ? it.stages.filter(x => typeof x === 'number') : [];
    const fld = (cls, ph, val) =>
      '<input placeholder="' + escAttr(ph) + '" class="' + cls + '" value="' + escAttr(val) + '" />';
    const cells = (stages || []).map(s =>
      '<td class="cs-ti-c-stg">' +
      '<input type="checkbox" class="libtag-ck u-wauto cs-ti-ck"' +
      ' data-act="Commissioning.tplItemStageCell" data-ev="change" data-args="' +
      escAttr(JSON.stringify(['$el', '$value', '$checked'])) + '"' +
      ' value="' + s.id + '"' + (ids.indexOf(s.id) >= 0 ? ' checked' : '') +
      ' title="' + escAttr(s.name) + '" /></td>').join('');
    return '<tr class="cs-ti-row" data-stages="' + escAttr(ids.join(',')) + '">' +
      '<td class="cs-ti-c-no"><span class="muted u-numcell">' + no + '</span></td>' +
      '<td class="cs-ti-c-txt">' + fld('cs_ti_name', '调试内容（如：上电自检通过）', it && it.name) + '</td>' +
      '<td class="cs-ti-c-txt">' + fld('cs_ti_expected', '预期效果（如：指示灯全绿、无异响、无告警）', it && it.expected) + '</td>' +
      cells +
      '<td class="cs-ti-c-act"><button class="sm ghost" data-act="Commissioning.tplItemDel" data-args="[&quot;$el&quot;]">✕</button></td>' +
      '</tr>';
  }
  /** 勾选 / 取消**一个格子**（该调试项 × 该阶段）。`ck` = 触发的 checkbox（用它找行与所属表）。 */
  function tplItemStageCell(ck, val, on) {
    const row = ck && ck.closest('.cs-ti-row');
    if (!row) return;
    const id = +val;
    const ids = _itemStageIds(row);
    const at = ids.indexOf(id);
    if (on && at < 0) ids.push(id);
    if (!on && at >= 0) ids.splice(at, 1);
    _setItemStageIds(row, _sortStageIds(ids));
    // 该列的表头 checkbox 要跟着变（全选 / 半选 / 全不选）
    _syncStageColHead(ck.closest('table'), id);
  }
  /** 列头 checkbox = 该阶段在**所有**调试项上批量勾选 / 取消。 */
  function tplItemStageCol(ck, val, on) {
    const table = ck && ck.closest('table');
    if (!table) return;
    const id = +val;
    table.querySelectorAll('.cs-ti-row').forEach(row => {
      const ids = _itemStageIds(row);
      const at = ids.indexOf(id);
      if (on && at < 0) ids.push(id);
      if (!on && at >= 0) ids.splice(at, 1);
      _setItemStageIds(row, _sortStageIds(ids));
      const cell = row.querySelector('.cs-ti-c-stg .cs-ti-ck[value="' + id + '"]');
      if (cell) cell.checked = !!on;
    });
    ck.checked = !!on;
    ck.indeterminate = false;
  }
  /** 列头 checkbox 与列内勾选态对齐：全选 = checked，部分 = 半选（indeterminate），全不选 = 空。
   *  ⚠️ `indeterminate` 是**属性**不是 HTML 特性 ⇒ 只能走 DOM（`.indeterminate = true`），
   *     既不是内联 style 也不进 HTML 串，天然满足 CSP / 门禁 C4。 */
  function _syncStageColHead(table, stageId) {
    if (!table) return;
    const rows = table.querySelectorAll('.cs-ti-row');
    let on = 0;
    rows.forEach(r => { if (_itemStageIds(r).indexOf(stageId) >= 0) on++; });
    const head = table.querySelector('.cs-ti-c-stg .cs-ti-ck[value="' + stageId + '"]');
    if (!head) return;
    head.checked = rows.length > 0 && on === rows.length;
    head.indeterminate = on > 0 && on < rows.length;
  }
  /** 矩阵首屏渲染后对齐一次各列的表头勾选态（存量模板打开时行内已勾、列头要跟上）。 */
  function _syncAllStageColHeads(box) {
    if (!box) return;
    const table = box.querySelector('.cs-ti-mtx');
    if (!table) return;
    _stageChoices().forEach(s => _syncStageColHead(table, s.id));
  }

  /* 🔴 2026-10-20：原「▾ 行内浮层多选」整块删除（`tplItemStageOpen` / `tplItemStageListHtml` /
     `tplItemStageToggle` / `tplItemStageAll` / `tplItemStageOff` / `tplItemStageClose`），
     阶段归属改由上方**矩阵勾选表**承担（行=调试项 / 列=阶段 / 格=勾选，另有列头批量勾选）。
     删除理由：① chip 挤在 178px 固定宽里、勾 3 个阶段就换行 ⇒ 行高逐行不同（使用者的原始痛点）；
     ② 阶段数量不定 ⇒ chip 形态给不出稳定列宽；③ 本仓对「同一交互两套实现」零容忍，
     留浮层就等于同时存在两套阶段勾选 UI。
     ⇒ 连带清掉：`index.html` 的 `#cs_ti_stage_pop` 容器、`app.js::closeAllColFilterPops` 里的
     `tplItemStageClose()` 收口调用、`CommissioningReset` 里的浮层清理、以及 `index.css` 的
     `.cs-ti-stages` / `.cs-stage-chips` / `.cs-stage-pop` 三条规则。 */

  /** v2.4 调试前置条件行编辑器：与调试项同款行样式（序号 + 名称 + 备注 + ✕），独立容器/样式类。 */
  function tplPresEditor(pres, baseNo) {
    const start = baseNo || 0;
    const list = pres && pres.length ? pres : [{ name: '', remark: '' }];  // 空则默认 1 行空行（保存时跳过）
    return list.map((it, i) =>
      '<div class="d-flex u-g6 st-010 u-aic">' +
      '<span class="muted u-numcell">' + (start + i + 1) + '</span>' +
      '<input placeholder="前置条件名称（如：供电已就位 / 线缆核对完成）" class="cs_tp_name u-flex1" value="' + escAttr(it.name) + '" />' +
      '<input placeholder="备注（可空）" class="cs_tp_remark u-flex1" value="' + escAttr(it.remark) + '" />' +
      '<button class="sm ghost" data-act="Commissioning.tplPreDel" data-args="[&quot;$el&quot;]">✕</button></div>').join('');
  }
  // ---------------- 模板「适用物料」（§7.1，v1.6.1） ----------------
  /** 串号物料候选（**新建时只列** `tracking_mode='serial'`）。
   *
   *  ⚠️ **含停用**：配置期不隐藏、只加灰标 —— 与「阶段停用仍列出」同族理由，
   *     隐藏会让使用者以为物料没了、或以为已选中的归属被系统悄悄改掉。
   *  ⚠️ 数量物料**不作为新建候选**：它永远筛不出实物码，列进来只是噪音 —— 但
   *     **已被本模板绑定的 quantity 物料仍要在弹窗里列出**（`_tplMatBlock` 从
   *     `S._allMats` 补入、标「数量物料」灰标），否则存量归属不可见、且保存被静默删。
   *  ⚠️ 物料清单**非必选**（L1）：留空 = 候选不按物料初筛/排序，不是错误。
   *  一次取全量后缓存（`S._serialMats` / `S._allMats`）—— 不要按行懒加载，否则列表 100 行就是 100 次查询。 */
  async function _serialMats() {
    if (S._serialMats) return S._serialMats;
    let all = [];
    try {
      // WP1：纯调试账号没有 material:read，走跨模块最小候选（含停用/串号类型字段）
      all = await api('/materials/options?limit=1000&include_inactive=1');
    } catch (e) {
      // 不缓存空数组：保留错误原因供模板弹窗明确提示，下次可重试
      S._matsErr = (e && e.message) || '加载失败';
      throw e;
    }
    S._matsErr = null;
    // 🔴 2026-12-15：全量物料也缓存（`S._allMats`）—— 弹窗要把「已绑但非串号」的物料
    //    补一行（灰标「数量物料」），否则存量里 quantity 物料绑在模板上时，UI 看不到、
    //    却在「保存」时被全量替换静默删掉（列表显示 2、弹窗只显示 1 的根因）。
    // `_matName` 也改从**全量**建索引（原来只索引 serial）：存量绑了数量物料时列表格能显示
    //    其名字，而不是退化成「适用物料 N」只数不名。
    S._allMats = all || [];
    S._serialMats = S._allMats.filter(m => m && m.tracking_mode === 'serial');
    S._matName = {};
    S._allMats.forEach(m => { S._matName[m.id] = (m.code || '') + ' ' + (m.name || ''); });
    return S._serialMats;
  }

  /** 「适用物料」多选块（2026-12-15 重做交互）：搜索框输入即模糊初筛候选，点候选行切换选中，
   *  已选物料在上方以 chip 聚合展示（「、」分隔、× 逐个移除。选中态仍只存 DOM 的 `checked`
   *  上——真源唯一，`submitTpl` 与 chip 区都读它，省掉一处会忘同步的 JS 状态。 */
  function _tplMatBlock(selIds, mats) {
    const sel = new Set(selIds || []);
    if (S._matsErr) {
      return '<div class="u-para"><b>适用物料（可选）</b>' +
        '<div class="err u-fs12">物料候选加载失败：' + esc(S._matsErr) +
        '（模板仍可保存，适用物料暂为空）</div>' +
        '<button class="sm ghost u-mt6" data-act="Commissioning.tplMatsRetry">重试加载</button></div>';
    }
    // 🔴 候选 = 串号物料 ∪ 「本模板已绑的非串号物料」。存量 quantity 物料绑过就保留，
    //    否则那条归属 UI 不可达、保存即被全量替换静默删（同契约 ⑭「停用≠归属非法」）。
    const extra = (S._allMats || []).filter(m => m &&
      m.tracking_mode !== 'serial' && sel.has(m.id) && !mats.some(s => s.id === m.id));
    const shown = mats.concat(extra);
    if (!shown.length) {
      return '<div class="u-para"><b>适用物料（可选）</b>' +
        '<div class="muted u-fs12">本系统还没有串号类物料（实物码只对串号物料发放）。</div></div>';
    }
    // 候选行：照「调试提交实物码候选」的表格版式（编码按钮 / 物料 / 类型 / 状态）。
    // 整行可点（data-act=tplMatToggle），checkbox 是隐藏真源；行内 button 无 data-act，
    // 点击冒泡到 tr 触发同一次 toggle（不要加 data-stop，否则冒泡被截断）。
    const rows = shown.map(m => {
      const on = sel.has(m.id);
      const label = ((m.code || '') + ' ' + (m.name || '')).trim();
      return '<tr class="cs-tmat-row' + (on ? ' on' : '') + '" data-q="' +
        escAttr(label.toLowerCase()) + '" data-label="' + escAttr(label) + '" ' +
        'data-act="Commissioning.tplMatToggle" data-args="' + escAttr(JSON.stringify([m.id])) + '">' +
        '<td class="u-nowrap"><input type="checkbox" class="cs_t_mat hidden" value="' + m.id + '"' +
        (on ? ' checked' : '') + ' /><button class="sm ghost">' + esc(m.code || '') + '</button></td>' +
        '<td>' + esc(m.name || '') +
        (m.is_active === false ? ' <span class="pill u-ml6">停用</span>' : '') +
        (m.tracking_mode !== 'serial' ? ' <span class="pill u-ml6">数量物料</span>' : '') + '</td>' +
        '<td class="u-fs12">' + (m.tracking_mode !== 'serial' ? '数量物料' : '串号') + '</td>' +
        '<td class="u-nowrap"><span class="pill ok cs-tmat-on">已选</span>' +
        '<span class="muted u-fs12 cs-tmat-off">未选</span></td></tr>';
    }).join('');
    return '<div class="u-para"><b>适用物料（可选，非必选）</b>' +
      '<div class="muted u-fs11 u-mb6">已选物料只是调试选码时的<b>初筛与排序提示</b>（命中置顶打标），' +
      '<b>不限制</b>能装什么 —— 现场用非清单物料、临时替代件照样能装。数量物料筛不出实物码，' +
      '不作为新候选；已绑定的仍列出、可移除。</div>' +
      '<div class="cs-tmat-sel u-mb6" id="cs_t_mats_sel"></div>' +
      '<input id="cs_t_matq" autocomplete="off" placeholder="输入编码/名称筛选候选（可多选）" ' +
        'data-act="Commissioning.tplMatSearch" data-ev="input" data-args="[&quot;$value&quot;]" />' +
      '<div class="u-scroll u-mxh230 u-mt6" id="cs_t_mats"><table class="tbl"><thead>' +
      '<tr><th>物料编码</th><th>物料</th><th>类型</th><th>状态</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></div>' +
      '<button class="sm ghost u-mt6" data-act="Commissioning.tplMatClear">清空选择</button></div>';
  }

  /** 刷新「已选 chip」区：读 checkbox 真源，按「、」分隔，× 逐个移除。 */
  function _tplMatChips() {
    const box = document.getElementById('cs_t_mats_sel');
    if (!box) return;
    const sels = Array.from(document.querySelectorAll('#cs_t_mats .cs_t_mat'))
      .filter(ck => ck.checked);
    if (!sels.length) {
      box.innerHTML = '<span class="muted u-fs12">未选（不参与初筛）</span>';
      return;
    }
    box.innerHTML = sels.map((ck, i) => {
      const row = ck.closest('.cs-tmat-row');
      const txt = (row && row.getAttribute('data-label')) || ck.value;
      return (i ? '<span class="muted u-fs12 u-ml6">、</span>' : '') +
        '<span class="chip">' + esc(txt) +
        '<button class="x" title="移除该物料" data-act="Commissioning.tplMatRemove" ' +
        'data-args="' + escAttr(JSON.stringify([+ck.value])) + '">×</button></span>';
    }).join('');
  }

  /** 物料搜索：只做**行显隐**（不重建 DOM，勾选态自然保留）。 */
  function tplMatSearch(v) {
    const q = String(v || '').trim().toLowerCase();
    document.querySelectorAll('#cs_t_mats .cs-tmat-row').forEach(row => {
      const hit = !q || (row.getAttribute('data-q') || '').indexOf(q) >= 0;
      row.classList.toggle('hidden', !hit);
    });
  }

  /** 点候选行 ⇒ 切换该物料选中态（checkbox 真源 + 行高亮 + chip 区重绘）。 */
  function tplMatToggle(id) {
    const ck = document.querySelector('#cs_t_mats .cs_t_mat[value="' + id + '"]');
    if (!ck) return;
    ck.checked = !ck.checked;
    const row = ck.closest('.cs-tmat-row');
    if (row) row.classList.toggle('on', ck.checked);
    _tplMatChips();
  }

  function tplMatRemove(id) { tplMatToggle(id); }

  function tplMatClear() {
    document.querySelectorAll('#cs_t_mats .cs_t_mat').forEach(ck => { ck.checked = false; });
    document.querySelectorAll('#cs_t_mats .cs-tmat-row').forEach(r => r.classList.remove('on'));
    _tplMatChips();
  }

  async function tplMatsRetry() {
    S._serialMats = null; S._allMats = null; S._matsErr = null;
    await openTplModal(S._tplEditId || null);
  }

  async function openTplModal(tplId) {
    S._tplEditId = tplId || null;
    const t = tplId ? S.tpls.find(x => x.id === tplId) : null;
    const items = t ? (t.items || []) : [];
    const pres = t ? (t.preconditions || []) : [];
    // 适用物料候选（§7.1）：一次取全量、缓存；取不到不阻断建模板（可选项，不是前置），
    // 但必须把失败原因带给 _tplMatBlock 显示（不得静默空 → 误报「还没有串号类物料」）
    let mats = [];
    try { mats = await _serialMats(); } catch (e) { mats = []; }
    openModal('<h3>' + (t ? '编辑模板' : '新建模板') + '</h3>' +
      '<label>模板名称</label><input id="cs_t_name" value="' + escAttr(t && t.name) + '" placeholder="如：视频监控主机调试模板" />' +
      // v2.5：编号/命名参数不入模板保存，改到「批量生成设备」弹窗按次填写
      '<label>描述</label><input id="cs_t_desc" value="' + escAttr(t && t.description) + '" />' +
      // 🔴 2026-12-15（§7.1）：模板「适用物料」多选（**非必选**、M:N）。它只影响候选的初筛/排序，
      //    不构成「没有物料就不许调」的硬闸 —— 那是 L1 明确否掉的口径。
      _tplMatBlock(t ? (t.material_ids || []) : [], mats) +
      // v2.4 调试前置条件：置于调试项之前，行样式同调试项（0~n 可选）
      '<div class="u-para"><b>调试前置条件（0~n 可选；调试前逐条勾选确认，不计入通过判定）</b>' +
      '<div id="cs_t_pres">' + tplPresEditor(pres) + '</div>' +
      '<button class="sm ghost" data-act="Commissioning.tplPreAdd">＋ 添加前置条件</button></div>' +
      '<div class="u-para"><b>调试项（≥1，批量生成后每台设备一张表格）</b>' +
      // 🔴 2026-10-20：勾选说明随交互改成矩阵表口径（每列一个阶段、点格勾选、列头可整列勾）。
      //    空态口径（不勾 = 哪个阶段都不做）**一字不改** —— 那是 §12.1 #2 的语义硬约束。
      '<div class="muted u-fs11 u-mb6">在下方表格里按<b>列</b>勾选：每列是一个调试阶段，勾上 = 该项在这个阶段要做。' +
      '列头的方框可<b>整列</b>勾选/取消。' +
      '⚠️ 一个阶段都不勾 = 该调试项<b>哪个阶段都不做</b>（不是「通用」）。</div>' +
      // ⚠️ `u-mb4`：**与上方「＋ 添加前置条件」按钮对齐间距**（2026-10-20 使用者报障）。
      //    前置条件那侧的 4px 来自行容器的 `.st-010{margin:4px 0}`；调试项这侧是 `.tbl-scroll`
      //    （`margin:0`）⇒ 实测前 4px / 后 **0px**，按钮直接贴住表格边框，看起来两处松紧不一。
      //    🔴 对齐的是**按钮到上方内容的距离**，不是「两段之间的空白」—— 别用 `u-mtN` 加在按钮上，
      //    那会让两个按钮**各自**离自己的内容更远，反而更不一致（且 `.u-para` 的 `margin` 简写会盖掉）。
      '<div id="cs_t_items" class="u-mb4" data-with-stages="true">' + tplItemsEditor(items) + '</div>' +
      '<button class="sm ghost" data-act="Commissioning.tplItemAdd">＋ 添加调试项</button></div>' +
      (t ? '<label>状态</label><select id="cs_t_active"><option value="true"' + (t.is_active ? ' selected' : '') + '>启用</option>' +
        '<option value="false"' + (t.is_active ? '' : ' selected') + '>停用</option></select>' : '') +
      '<label>备注</label><textarea id="cs_t_remark">' + esc(t && t.remark || '') + '</textarea>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitTpl" data-args="' + escAttr(JSON.stringify([(tplId || null)])) + '">保存</button></div>', '900px');
    // 存量模板打开时行内已勾好的格子要把**列头**点亮/置灰（含半选）—— HTML 属性只能表达
    // 全不选/全选两种态，半选必须在 DOM 上补，故渲染完统一同步一次。
    _syncAllStageColHeads($('#cs_t_items'));
    _tplMatChips();            // 初始化「已选物料」chip 区（读 checkbox 真源）
  }
  /** 追加一个空调试项行（插到 `<tbody>` 末尾，**不是**容器末尾）。
   *  ⚠️ 「要不要带阶段列」由**容器上的 `data-with-stages`** 决定，而不是另加参数 ——
   *     两个弹窗（项目内 / 共享）都用同一个 `＋ 添加调试项` 按钮的同一 `data-act`，
   *     若靠入参区分，就得让按钮带上模式（多一处能忘的地方）。挂在容器上则
   *     「行形状」与「容器模式」永远同源。
   *  ⚠️ 行是 `<tr>` ⇒ 必须插进 `tbody`（往 `<table>`/`<div>` 里插 `<tr>` 会被浏览器丢弃）。
   *  ⚠️ 阶段列的候选仍取 `_stageChoices()`：同项目在一次弹窗会话内不变 ⇒ 新行的列数与
   *     表头 `<colgroup>` 必然对齐（真出现不一致时表头会少列，肉眼可见，不会静默错位）。 */
  function tplItemAdd() {
    const box = $('#cs_t_items');
    const ws = box.getAttribute('data-with-stages') !== 'false';
    const body = box.querySelector('tbody');
    if (!body) return;
    // 行首序号 = 当前最大编号 + 1（按 DOM 中已渲染序号取 max，防删除中间行后再加撞号）
    // ⚠️ 选择器只认行内的 `span.muted.u-numcell`，别退化成 `span.muted`（表头 `<th>` 里
    //    若日后出现 muted 文本会被当序号，`parseInt` 得 NaN 静默取 max=0 ⇒ 新行撞 1 号）。
    let max = 0;
    body.querySelectorAll('.cs-ti-row').forEach(row => {
      const s = row.querySelector('span.muted.u-numcell');
      const v = s ? parseInt(s.textContent, 10) : 0;
      if (v > max) max = v;
    });
    body.insertAdjacentHTML('beforeend', _tplItemRow({ name: '', remark: '', stages: [] }, max + 1, ws ? _stageChoices() : []));
    // 新行全不勾 ⇒ 各列仍是「原本的勾选比例」；但**行数变了**，列头的全选/半选判定要重算
    _syncAllStageColHeads(box);
  }
  function tplItemDel(btn) {
    const row = btn.closest('.cs-ti-row');
    if (!row) return;
    const box = row.closest('#cs_t_items');
    row.remove();
    // 删行改变分母 ⇒ 列头的「全选 / 半选」要重算（否则会停在一个已不成立的态）
    _syncAllStageColHeads(box);
  }
  function tplPreAdd() {
    const box = $('#cs_t_pres');
    let max = 0;
    box.querySelectorAll('.d-flex').forEach(row => {
      const s = row.querySelector('span.muted');
      const v = s ? parseInt(s.textContent, 10) : 0;
      if (v > max) max = v;
    });
    box.insertAdjacentHTML('beforeend', tplPresEditor([{ name: '', remark: '' }], max));
  }
  function tplPreDel(btn) { const row = btn.closest('.d-flex'); if (row) row.remove(); }
  async function submitTpl(tplId) {
    const items = [];
    let i = 0;
    document.querySelectorAll('#cs_t_items .cs_ti_name').forEach(inp => {
      i++;
      const name = inp.value.trim();
      if (!name) return;
      const row = inp.closest('.cs-ti-row') || inp.closest('.d-flex');
      // ⚠️ `stages` 缺省 = 不属于任何阶段（§12.1 #2）⇒ 不勾就写 []，**不是**"通用"
      items.push(Object.assign(_tiVals(row), { name: name, stages: _itemStageIds(row) }));
    });
    if (!items.length) { toast('模板至少包含 1 个调试项'); return; }
    // v2.4：前置条件 0~n，空行跳过（名称为空即忽略）
    const pres = [];
    document.querySelectorAll('#cs_t_pres .cs_tp_name').forEach(inp => {
      const name = inp.value.trim();
      if (!name) return;
      const remEl = inp.closest('.d-flex').querySelector('.cs_tp_remark');
      pres.push({ name: name, remark: (remEl && remEl.value.trim()) || null });
    });
    const base = {
      name: $('#cs_t_name').value.trim(),
      description: $('#cs_t_desc').value.trim() || null,
      // v2.5：编号/命名参数（no_prefix/no_start/no_length/device_name_pattern）不入模板
      items: items,
      preconditions: pres,
      remark: $('#cs_t_remark').value.trim() || null,
      // 🔴 2026-12-15（§7.1）：适用物料（可空数组）。**全量替换**语义 —— 勾掉就是取消，
      //    不是「没传就不改」；后端 `_set_template_materials` 按同一口径实现。
      material_ids: Array.from(document.querySelectorAll('#cs_t_mats .cs_t_mat'))
        .filter(ck => ck.checked).map(ck => +ck.value),
    };
    if (!base.name) { toast('请填写模板名称'); return; }
    try {
      if (tplId) {
        const upd = Object.assign({}, base);
        upd.is_active = $('#cs_t_active').value === 'true';
        await api('/commissioning/templates/' + tplId, { method: 'PATCH', body: JSON.stringify(upd) });
      } else {
        await api('/commissioning/templates', { method: 'POST', body: JSON.stringify(Object.assign({ category_id: S.tplCatId }, base)) });
      }
      toast('模板已保存', true);
      closeModal();
      await loadTpls(S.tplCatId);
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }
  async function deleteTpl(tid) {
    const ok = await confirmOverlay('删除该模板？\n已按该模板生成的设备不受影响（设备持有生成时的调试项快照，可照常调试）；删除后设备不再显示模板来源。');
    if (!ok) return;
    try {
      await api('/commissioning/templates/' + tid, { method: 'DELETE' });
      toast('已删除', true);
      await loadTpls(S.tplCatId);
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }
  /** 迁移模板到同项目其它叶子分类（含分支下滞留模板的“解冻”出路）。 */
  /** 弹窗内目标分类树形单选：复用 csRowsOf + padding 缩进，与页面树同一外观（2026-09-10 统一）；
   *  仅叶子可选（radio 整行 label 可点），分支灰显仅供查看层级。 */
  function catPickTreeHtml(exceptCatId, exceptCatIds, opts) {
    const _dis = (exceptCatIds && exceptCatIds.length) ? new Set(exceptCatIds) : null;
    const _name = (opts && opts.name) || 'cs_tm';
    const _sel = (opts && opts.selectedId) || null;
    const _chg = (opts && opts.change) || null;
    return csRowsOf(S.cats, {}, '').map(row => {
      const c = row.n;
      const leaf = !row.hasKids;
      const isCur = _dis ? _dis.has(c.id) : (c.id === exceptCatId);
      const lvl = row.d + 1;   // 行缩进层级（由 data-lvl 交给 Tree.applyIndent 落 padding-left）
      // 圆点已收敛到 Tree.dotBare（A 方案第三批 2026-09-10）：不带 title，保证零行为变化。
      // 注意语义方向：原变量 leaf = !row.hasKids，故传 row.hasKids（勿传 leaf，否则两态反转）。
      const dot = window.Tree.dotBare(row.hasKids);
      if (!leaf) {
        // 分支行：仅展示层级（不可作迁移目标）。
        // `muted` + `u-cmuted2`：前者沿用原类名，后者在后段定义 ⇒ 拿到 `--muted-2`（与原先内联等价）。
        return '<div class="libtag-row tall muted u-cmuted2" data-lvl="' + lvl + '">' +
          '<span class="libtag-tri u-cd">▶</span>' + dot +
          '<span class="libtag-name u-flex1">' +
          '<span class="libtag-name-txt u-ellip u-cd">' + esc(c.name) + '</span></span></div>';
      }
      // 叶子行：整行可点选中（label 包裹 radio）
      return '<label class="libtag-row tall u-cp" data-lvl="' + lvl + '">' +
        '<span class="libtag-blank"></span>' + dot +
        '<input type="radio" name="' + _name + '" class="libtag-ck u-wauto" value="' + c.id + '"' +
        (isCur ? ' disabled' : (_sel === c.id ? ' checked' : '')) + (_chg ? ' data-act="' + _chg.act + '" data-ev="change" data-args="' + escAttr(JSON.stringify(_chg.args || [])) + '"' : '') +
        ' />' +
        '<span class="libtag-name' + (isCur ? ' u-cmuted2' : '') + '">' +
        '<span class="libtag-name-txt u-ellip">' + esc(c.name) + (isCur ? '<span class="muted">' + (_dis ? '（当前分类）' : '（模板当前所在分类）') + '</span>' : '') +
        '</span></span></label>';
    }).join('');
  }
  /** 「项目节点」树形单选（叶子可点、分支灰显、当前/停用禁用）。镜像 catPickTreeHtml 风格。
      opts: { name: radio name（默认 cs_rn）, selectedId: 预选叶子节点 id（仅叶子+启用生效）,
              allNodes: true=全量树（含所有项目，台账同款）；缺省=仅当前项目（迁移弹窗语义）, change: onchange 片段 } */
  function nodePickTreeHtml(curNodeIds, opts) {
    const _dis = (curNodeIds && curNodeIds.length) ? new Set(curNodeIds) : null;
    const _name = (opts && opts.name) || 'cs_rn';
    const _sel = (opts && opts.selectedId) || null;
    const _chg = (opts && opts.change) || null;
    const _all = opts && opts.allNodes;
    const projNodes = _all ? S.nodes : S.nodes.filter(n => rootOf(n.id) === S.projectId);
    return csRowsOf(projNodes, {}, '').map(row => {
      const n = row.n;
      const leaf = !row.hasKids;
      const isCur = _dis ? _dis.has(n.id) : false;
      const inact = !n.is_active;
      const dis = isCur || inact;
      const lvl = row.d + 1;   // 行缩进层级（由 data-lvl 交给 Tree.applyIndent 落 padding-left）
      // 圆点已收敛到 Tree.dotBare（A 方案第三批 2026-09-10）：不带 title，保证零行为变化。
      // 注意语义方向：原变量 leaf = !row.hasKids，故传 row.hasKids（勿传 leaf，否则两态反转）。
      const dot = window.Tree.dotBare(row.hasKids);
      if (!leaf) {
        return '<div class="libtag-row tall muted u-cmuted2" data-lvl="' + lvl + '">' +
          '<span class="libtag-tri u-cd">▶</span>' + dot +
          '<span class="libtag-name u-flex1">' +
          '<span class="libtag-name-txt u-ellip u-cd">' + esc(n.name) + '</span></span></div>';
      }
      return '<label class="libtag-row tall' + (dis ? '' : ' u-cp') + '" data-lvl="' + lvl + '">' +
        '<span class="libtag-blank"></span>' + dot +
        '<input type="radio" name="' + _name + '" class="libtag-ck u-wauto" value="' + n.id + '"' +
        (dis ? ' disabled' : (_sel === n.id ? ' checked' : '')) + (_chg ? ' data-act="' + _chg.act + '" data-ev="change" data-args="' + escAttr(JSON.stringify(_chg.args || [])) + '"' : '') + ' />' +
        '<span class="libtag-name' + (dis ? ' u-cmuted2' : '') + '">' +
        '<span class="libtag-name-txt u-ellip">' + esc(n.name) +
        (isCur ? '<span class="muted">（当前节点）</span>' : (inact ? '<span class="muted">（停用）</span>' : '')) +
        '</span></span></label>';
    }).join('');
  }
  function openTplMove(tid) {
    const t = S.tpls.find(x => x.id === tid); if (!t) return;
    if (!catLeaves(S.cats).some(c => c.id !== t.category_id)) { toast('该项目暂无其它叶子分类可迁移'); return; }
    openModal('<h3>迁移模板</h3>' +
      '<div class="u-para u-fs12">将模板「<b>' + esc(t.name) + '</b>」从 <b>' + esc(catPath(t.category_id)) +
      '</b> 迁移到目标<b>叶子</b>分类（分支仅供查看层级，不可作目标）：</div>' +
      '<div class="u-oa u-r8 cs-pickpane">' +
      catPickTreeHtml(t.category_id) + '</div>' +
      '<div class="muted u-para u-fs12">点选一个叶子分类 → 迁移；迁移后模板即可恢复用于生成设备。</div>' +
      '<div class="d-flex u-row-end u-gap10">' +
      '<button class="ghost sm" data-act="closeModal">取消</button>' +
      '<button class="sm" data-act="Commissioning.submitTplMove" data-args="' + escA(JSON.stringify([t.id])) + '">迁移</button></div>', '620px');
  }
  async function submitTplMove(tid) {
    const sel = document.querySelector('input[name="cs_tm"]:checked');
    if (!sel) { toast('请先点选目标叶子分类'); return; }
    const catId = +sel.value;
    try {
      await api('/commissioning/templates/' + tid, { method: 'PATCH', body: JSON.stringify({ category_id: catId }) });
      toast('模板已迁移', true); closeModal();
      await loadTpls(S.tplCatId);
      renderTemplates($('#cs_main'));
    } catch (e) { toast(e.message); }
  }

  // ================= 统计（五栏筛选：项目树 / 分类树 / 状态 / 阶段 / 模板） =================
  const STAT_DIM_LABEL = { status: '状态', node: '项目节点', category: '系统分类', template: '模板', stage: '调试阶段', location: '位置' };
  // 🔴 2026-10-21（`R-0217`）：「状态」**降级为纯筛选**（不再是分组维度）⇒ 第三项是该状态的
  //    **精确定义**（悬浮说明用）。口径 = **设备最终状态**（`devices.status` 汇总位）：
  //    该设备**参与的**阶段全过才算「调试完成」；参与的阶段里有没过即「未通过」；其余为「待调试」。
  //    🔴「所有阶段」必须写清是**「该设备参与的」** —— 阶段是按**项**分配的（某阶段没项 ⇒
  //    该设备不参与该阶段），若写成「项目的所有阶段」，读者会以为「不参与全部阶段的设备永远
  //    算不上调试完成」⇒ 误以为筛选恒空（使用者 2026-10-21 当场提出的疑问 ⇒ 定义里钉死）。
  //    ⚠️ 与结果表里带「调试阶段」维度时的各状态列**不是一套口径** —— 那里是**该阶段自己的结论**；
  //    两套口径**不能同时用** ⇒ 「状态」栏与「调试阶段」栏互斥（见 `statsStatusToggle`）。
  const STAT_STATUS_META = [
    ['pending', '待调试', '设备最终状态：还没开始调试，或已开始但还有参与的阶段没有结论'],
    ['passed', '调试完成', '设备最终状态：该设备参与的阶段全部通过（不参与其它阶段）'],
    ['failed', '未通过', '设备最终状态：已开始调试，但参与的阶段里有没通过的'],
  ];

  /** 由四维勾选推导分组维度：选中节点 / 选中分类 / 勾选阶段 / 勾选模板 各自成为维度（可组合）。
   *  🔴 2026-10-21（`R-0217`）：**「状态」不再是分组维度**（使用者拍板「删状态列、保留筛选」）——
   *  原口径下它既是筛选（设备最终状态）又是行维度（带 stage 时实为该阶段结论），两套口径并存
   *  + 与右侧四列指标重复 ⇒ 歧义（使用者反馈「单机调试出现两行统计行」）。现在行里不再出现
   *  状态列，状态只由结果表各列体现；本栏勾选仅作筛选。
   *  🔴 2026-10-21（`R-0217` 续 · 使用者定调「两套统计不能同时有」）：
   *  **状态 ⟷ 阶段 互斥** —— 勾阶段 ⇒ 表格是「**分阶段统计**」（列 = 该阶段自己的结论）；
   *  勾状态 ⇒ 表格是「**按全阶段是否通过统计**」（列 = 设备整体结论）。
   *  两套口径同时出现 ⇒ 筛的是「整体结论」、看到的却是「阶段结论」⇒ 你筛的那一列恒为 0、
   *  观感上「筛不出东西」（2026-10-21 使用者提问，已在 `statsStatusToggle` 收口为互斥）。
   *  ⚠️ **兜底恒为 `['node']`**（各项目一行、设备级指标列 = 「按全阶段是否通过」口径）：
   *  若兜底成 `['stage']`，默认就落在「分阶段统计」上 ⇒ 状态口径永不可达（状态栏被锁死）。
   *  ⚠️ 后端 `group_by=status` 能力**保留**（API 兼容），只是前端不再发送。 */
  function statsDimsNow() {
    const dims = [];
    if (S.statsNodeId != null) dims.push('node');
    if (S.statsCatId != null) dims.push('category');
    if (S.statsLocId != null) dims.push('location');   // 2026-12-16：选位置=范围筛选(子树)+按具体位置分行
    if (S.statsStages.length) dims.push('stage');
    if (S.statsTpls.length) dims.push('template');
    return dims.length ? dims : ['node'];
  }

  /** 🔴 2026-10-21（`R-0218`）：统计**口径是否已选** —— 「状态」与「调试阶段」**必居其一**。
   *  R-0217 已定「两套统计不能同时有」（互斥）；本条再收紧一步：**也不能一个都没有** ——
   *  使用者原话：「状态和调试阶段两个维度的筛选框都没选的时候，筛选也是没有结果才对」。
   *  ⇒ 都不勾 = 两套口径都没选 = 没有可统计的口径 ⇒ **不出结果**（而不是"默认按某个口径算"）。
   *  ⚠️ 与「节点/分类/模板」不同：后三者是**范围收窄**（不选 = 全部），而这两个是**口径开关**
   *  （不选 = 无口径）⇒ 语义不同，UI 上也不同（结果区给明确提示而不是"没数据"）。
   *  🔴 2026-10-21（`R-0219`）：再收紧 —— **项目节点与系统分类也必选**（使用者：「项目节点/系统分类
   *  两个应该是必选」）。⚠️ 这两项此前是**范围筛选**（不选 = 全库）⇒ 现在与状态/阶段同级，
   *  都是「不选就不出结果」。返回结构保持布尔（`statsKouJingOk` 的语义就是"能不能查"），
   *  缺哪一项由 `statsOutHint()` 逐项点名。 */
  function statsKouJingOk() {
    return S.statsNodeId != null && S.statsCatId != null
      && (S.statsStatuses.length > 0 || S.statsStages.length > 0);
  }
  /** 结果区空态文案：**逐项点名**缺什么（节点/分类/口径三类）vs 都齐了（可查）。
   *  🔴 2026-10-21（`R-0219`）：从"只管口径"扩到"四项全查" —— 必选项变多后，一句笼统的
   *  「先选一套统计口径」已不能指出到底缺哪个 ⇒ 按缺项拼文案，使用者一眼知道该点哪里。 */
  function statsOutHint() {
    if (statsKouJingOk()) return '设置筛选后点查询。';
    const miss = [];
    if (S.statsNodeId == null) miss.push('<b>项目节点</b>');
    if (S.statsCatId == null) miss.push('<b>系统分类</b>');
    if (!S.statsStatuses.length && !S.statsStages.length) {
      miss.push('<b>统计口径</b>（<b>状态</b> 或 <b>调试阶段</b>，二选一）');
    }
    return '待完成必选：' + miss.join(' + ') + '<span class="muted">（在筛选卡片中点选/勾选）</span>';
  }
  /** 口径失效（刚被取消）⇒ **结果区作废**：换成口径提示，不留上一套口径的旧表。
   *  ⚠️ 与 R-0216「筛选改动不自动重查」不冲突：那条讲的是**筛选**；这里是**口径没了 ⇒ 旧表作废**。
   *  ⚠️ **不要清 `S.statsData` / `S.statsApplied`** ——
   *    ① `S.statsData` 是「最近一次查询结果」，口径切换（设备数量/调试点位）要靠它**本地重渲染**；
   *    ② R-0216 的「未应用标记」判据依赖 `S.statsData && S.statsApplied` ⇒ 一并清掉会让
   *    「改过筛选未查询」的标记**静默失效**（R-0216 用例就是这么红的）。
   *    ⇒ 只换结果区 DOM；真正"表该不该显示"由调用方用 `statsKouJingOk()` 判定。 */
  function statsClearOut() {
    const el = $('#cs_stats_out');
    if (el) el.innerHTML = '<div class="muted">' + statsOutHint() + '</div>';
    statsMarkQueryBtn();
  }
  /** 统计页状态栏与阶段栏是**口径开关**（R-0217 互斥 / R-0218 必选其一）⇒ 取消最后一个口径
   *  ⇒ 结果作废 ⇒ 清空结果区。
   *  🔴 2026-10-21（`R-0219`）：**项目树 / 分类树的点选也走这里** —— 两项改成必选后，
   *  「再点一次取消选中」同样会让必选集不完整 ⇒ 旧表必须当场作废（否则留下一张按已取消的
   *  范围算出来的表，正是 R-0218 要根治的那类误导）。 */
  function statsKouJingChanged() {
    if (!statsKouJingOk()) statsClearOut();
  }

  /** 🔴 2026-10-21（`R-0216`）：筛选状态快照（JSON 串）—— 与 `runStats` 成功时落下的
   *  `S.statsApplied` 比对，判断「改过筛选但还没点查询」。⚠️ 各数组 **排序后**再比：
   *  勾选顺序不影响语义（集合语义），否则同集合不同序会被误判为 dirty。 */
  function statsFilterSnapshot() {
    return JSON.stringify({
      s: S.statsStatuses.toSorted(), v: S.statsVoidKinds.toSorted(),
      t: S.statsTpls.toSorted(), g: S.statsStages.toSorted(),
      n: S.statsNodeId, c: S.statsCatId, l: S.statsLocId,
    });
  }
  /** 「查询」按钮的**未应用筛选**标记：改过筛选未查询 ⇒ 按钮转描边态 + 文案「查询 ●」。
   *  ⚠️ 为什么必须做：刷新统一固定在查询按钮上后，改筛选表格不会动 —— 没有这个标记，
   *  使用者改完看到表格没反应会以为功能坏了（本轮 bug 报告的成因正是这种预期不一致）。
   *  ⚠️ 只改按钮自身（class + textContent），不重建面板 DOM（会重建树、丢折叠态与焦点）。 */
  function statsMarkQueryBtn() {
    const btn = document.querySelector('button[data-act="Commissioning.runStats"]');
    if (!btn) return;
    // ⚠️ 2026-10-21（`R-0218`）：口径未选时**不显示**未应用标记 —— 无口径可查，
    //   标着「查询 ●」会让人以为点一下就有结果（点了只会再提示一次选口径）。
    const dirty = !!(S.statsData && S.statsApplied && statsKouJingOk()
      && statsFilterSnapshot() !== S.statsApplied);
    btn.classList.toggle('cs-stats-dirty', dirty);
    btn.textContent = dirty ? '查询 ●' : '查询';
  }

  async function loadStatsLocs(projectId) {
    try {
      const list = await api('/commissioning/locations?project_id=' + projectId);
      S.statsLocs = Array.isArray(list) ? list : [];
    } catch (e) { S.statsLocs = []; }
  }
  function statsLocRowsHtml() {
    const q = (S.statsLocQ || '').trim();
    return csRowsOf(S.statsLocs, S.statsLocFold, q).map(row => {
      const n = row.n;
      return csRowHtml(row, {
        q: q, sel: S.statsLocId === n.id, folded: !!S.statsLocFold[n.id],
        tri: 'Commissioning.statsLocToggle', onName: 'Commissioning.statsLocClick',
        title: _locPickPath(S.statsLocs, n.id) + (n.is_active ? '' : '（已停用）'),
        flag: nd => nd.parent_id == null ? '<span class="libtag-flag">顶级</span>' : '',
        nameExtra: nd => {
          const b = [];
          if (!nd.is_active) b.push('<span class="libtag-flag">停用</span>');
          if (nd.code) b.push('<span class="libtag-flag">' + esc(nd.code) + '</span>');
          return b.length ? ' ' + b.join(' ') : '';
        },
        actions: () => '',
      });
    }).join('') || '<div class="muted u-p12">' + (q ? '无匹配位置'
      : (S.statsLocs.length ? '暂无位置' : '当前项目暂无位置')) + '</div>';
  }
  function renderStatsLocRows() {
    const el = document.getElementById('cs_stats_loc_rows'); if (el) window.Tree.rowsInto(el, statsLocRowsHtml());
  }
  /** 当前项目的全量模板（category_id 归属当前项目分类）。 */
  function statsProjTpls() {
    const catIds = new Set(S.cats.map(c => c.id));
    return (S.statsAllTpls || []).filter(t => catIds.has(t.category_id));
  }
  /** 某分类子树（含自身）下的模板（当前项目内）。 */
  function statsTplsUnder(catId) {
    const kids = {}; S.cats.forEach(c => { if (c.parent_id != null) (kids[c.parent_id] = kids[c.parent_id] || []).push(c.id); });
    const sub = new Set([catId]);
    const st = [catId];
    while (st.length) {
      const cur = st.pop();
      (kids[cur] || []).forEach(cid => { if (!sub.has(cid)) { sub.add(cid); st.push(cid); } });
    }
    return statsProjTpls().filter(t => sub.has(t.category_id));
  }

  async function renderStats(main) {
    if (!hasPerm(RP) && !isAdminUser()) { main.innerHTML = '<div class="muted">需要 commissioning:report 权限</div>'; return; }
    await loadNodes();
    if (!S.nodes.length) { main.innerHTML = '<div class="muted u-para">暂无项目数据</div>'; return; }
    if (!S.nodes.some(n => rootOf(n.id) === S.projectId)) S.projectId = roots()[0].id;   // 直达本页且未选项目 → 默认第一个根项目
    if (!S.cats.length) await loadCats(S.projectId);
    await loadStatsLocs(S.projectId);   // 位置树（2026-12-16：位置筛选/统计维度）
    if (S.statsLocId != null && !S.statsLocs.some(l => l.id === S.statsLocId)) S.statsLocId = null;
    // v3.0 阶段字典（R-0161 刀 4）：统计页「调试阶段」栏的数据源；⚠️ loadStages 失败会置空
    //   `S.stages`（自身 try/catch 吞掉），栏位退化为「暂无启用中的阶段」，不会抛到本函数外。
    await loadStages(S.projectId);
    // 全量模板缓存（一次拉取、按项目失效；供模板复选列与分类树徽标使用）
    // ⚠️ 失败**不得**写入 `statsTplsProject`（2026-09-11 修）：旧写法 catch 里把 `[]` 与
    //    `S.statsTplsProject = S.projectId` **一起写死** → 之后 `statsAllTpls == null` 为假、
    //    项目号又相等 → **一次瞬时失败（网络抖动 / 5xx）会让模板复选列在整个会话里恒为空且不再重试**，
    //    用户只会看到「当前项目暂无模板」，极难自查。改法：失败时保留 `statsTplsProject = null`
    //    （与 projectId 必然不等）→ 下一次 renderStatsPanel 自动重试。
    if (S.statsAllTpls == null || S.statsTplsProject !== S.projectId) {
      try {
        S.statsAllTpls = await api('/commissioning/templates');
        S.statsTplsProject = S.projectId;          // 仅成功后才标记「该项目已缓存」
      } catch (e) {
        S.statsAllTpls = [];
        S.statsTplsProject = null;                 // ← 保持可重试
      }
      const projIds = new Set(statsProjTpls().map(t => t.id));
      S.statsTpls = S.statsTpls.filter(id => projIds.has(id));   // 项目上下文变化后丢弃不属当前项目的已选
    }
    main.innerHTML =
      '<div class="d-flex u-g8 u-aic u-mb10 u-fww">' +
      '<span class="sec-title u-m0">统计报表</span>' +
      // 🔴 2026-10-21（`R-0217`，使用者定调）：统计页有**两套统计口径**、**不能同时用** ——
      //    ①「调试阶段」= **分阶段统计**（每行一个阶段，列 = 该阶段自己的结论）；
      //    ②「状态」= **按全阶段是否通过统计**（每台设备看整体结论，可再筛）；
      //    两者互斥（勾一个自动取消另一个）⇒ 表格永远不会同时呈现两套口径。
      // 🔴 2026-10-21（`R-0218`，使用者续问）：两套口径**必居其一** —— 都未勾 = 无口径 =
      //    **不出结果**（不发请求、结果区给提示）⇒ 提示语同步改为「必居其一」。
      // 🔴 2026-10-21（`R-0219`）：再加两项必选（项目节点 / 系统分类）⇒ **四项必选**：
      //    ① 项目节点 ② 系统分类 ③「状态」或「调试阶段」二选一（互斥）。
      //    顺带写明「父节点只出汇总行」的新口径（后端 `rollup=1`）。
      // 2026-12-16（使用者：「统计报表页面还是感觉很拥挤」）：顶部长说明压成一行短提示（完整口径放 title 悬浮），
      //   保留「不能同时用」「不出结果」关键措辞（e2e 断言依赖可见文本）。
      '<span class="muted u-fs12" title="必选四项：点选项目节点与系统分类，再勾「调试阶段」（分阶段统计）'
      + '或「状态」（按全阶段是否通过统计）之一（两套统计口径不能同时用，也必须选一个）；缺一项即不出结果。'
      + '选中父节点时只出该节点的汇总行，不展开子节点">'
      + '必选：<b>项目节点</b> + <b>系统分类</b> + 「<b>调试阶段</b>」或「<b>状态</b>」二选一（<b>不能同时用</b>；'
      + '缺一项即<b>不出结果</b>）；父节点只出汇总行</span>' +
      '<span class="fx1"></span>' +
      // 2026-09-11（用户报「查询按钮没在最右边、统计口径下拉太长」）：
      //   ① `select` **必须显式限宽** —— `index.css:129` 有全局 `input,select,textarea{width:100%}`，
      //      不限宽时它按 `width:100%` 的 flex 基准吃掉整行剩余宽度，把「查询」按钮挤到下一行左侧；
      //   ② 「统计口径 + 下拉 + 查询」收进一个**嵌套 flex**：外层 `flex-wrap` 换行时整组一起走，
      //      组内不再拆散 → 按钮恒在同一行最右端；`fx1` 占位 + `u-mla` 双保险 ——
      //      ⚠️ 窄屏该组被换到下一行时 `fx1` 已留在上一行失效，**只有 `u-mla`（margin-left:auto）
      //      仍能把整组顶到行尾**，否则按钮会掉到下一行最左侧。
      //   ⚠️ 别用行内 style 属性控宽 —— 宽高一律用工具类（`u-w160` / `u-w92` / `u-w200` /
      //      `u-wauto`，见 `index.css:417-421`、`:521`）。**门禁 C4 的正则连注释里的示例都会被计入**
      //      （C4/C5 未做 `skip_comment` 豁免，写示例反而抬高计数），故本注释刻意不写出该字面量。
      '<div class="d-flex u-g8 u-aic u-mla">' +
      '<label class="muted u-fs12 u-m0" for="cs_stats_metric">统计口径</label>' +
      '<select id="cs_stats_metric" class="u-w160 u-m0" data-act="Commissioning.statsMetricSet" data-ev="change" data-args="[&quot;$value&quot;]">' +
      '<option value="device"' + (S.statsMetric === 'device' ? ' selected' : '') + '>设备数量</option>' +
      '<option value="points"' + (S.statsMetric === 'points' ? ' selected' : '') + '>调试点位</option></select>' +
      '<button class="sm u-m0" data-act="Commissioning.runStats">查询</button></div></div>' +
      '<div id="cs_stats_panel"></div>' +
      '<div id="cs_stats_out" class="u-mt10">' + (S.statsData && statsKouJingOk() ? statsTable(S.statsDimsUsed || ['node'], S.statsData) : '<div class="muted">' + statsOutHint() + '</div>') + '</div>';
    renderStatsPanel();
  }

  /** 统计页行区独立重绘：搜索 oninput 只刷行容器，不重建整面板（输入框固定渲染，
   *  防「输一个字就失焦」同类坑——DEV_CODING_GUIDE §4.3 / §6.1 D-09-07）。 */
  function statsProjRowsHtml() {
    const projQ = (S.statsTreeQ || '').trim();
    return csRowsOf(S.nodes, S.statsTreeFold, projQ).map(row => {
      const n = row.n;
      return csRowHtml(row, {
        q: projQ, sel: S.statsNodeId === n.id, folded: !!S.statsTreeFold[n.id],
        tri: 'Commissioning.statsTreeToggle', onName: 'Commissioning.statsTreeNodeClick',
        title: pathOf(n.id),
        flag: nd => nd.parent_id == null ? '<span class="libtag-flag">项目</span>' : '',
        actions: () => '',
      });
    }).join('') || '<div class="muted u-p12">' + (projQ ? '无匹配节点' : '暂无节点') + '</div>';
  }
  function statsCatRowsHtml() {
    const catQ = (S.statsCatQ || '').trim();
    return csRowsOf(S.cats, S.statsCatFold, catQ).map(row => {
      const n = row.n;
      const selN = statsTplsUnder(n.id).filter(t => S.statsTpls.indexOf(t.id) >= 0).length;
      const badge = (n.subtree_template_count > 0 || selN > 0)
        ? ' <span class="libtag-flag tpl" title="该分类子树下共 ' + n.subtree_template_count + ' 个模板，已勾选 ' + selN + ' 个">模板 ' + n.subtree_template_count + (selN ? ' · 选 ' + selN : '') + '</span>' : '';
      return csRowHtml(row, {
        q: catQ, sel: S.statsCatId === n.id, folded: !!S.statsCatFold[n.id],
        tri: 'Commissioning.statsCatToggle', onName: 'Commissioning.statsCatClick',
        title: catPath(n.id) + '　子树模板 ' + n.subtree_template_count + ' 个，已勾选 ' + selN + ' 个',
        flag: nd => nd.parent_id == null ? '<span class="libtag-flag">顶级</span>' : '',
        nameExtra: () => badge,
        actions: () => '',
      });
    }).join('') || '<div class="muted u-p12">' + (catQ ? '无匹配分类' : '暂无分类') + '</div>';
  }
  function renderStatsProjRows() {
    const el = document.getElementById('cs_stats_proj_rows'); if (el) window.Tree.rowsInto(el, statsProjRowsHtml());
  }
  function renderStatsCatRows() {
    const el = document.getElementById('cs_stats_cat_rows'); if (el) window.Tree.rowsInto(el, statsCatRowsHtml());
  }

  function renderStatsPanel() {
    const el = $('#cs_stats_panel'); if (!el) return;
    // ⚠️ 本函数必须**自闭合**（2026-09-11 修复）：此前只开出 div 不闭合，栏 1/栏 2 又忘了补 `</div>`，
    //    于是搜索框 + 树容器 + 按钮行全被吞成这个 flex-wrap 容器的子项，宽度由「块级撑满卡片」
    //    退化为「按内容收缩」—— 分类树容器实测只剩 194.92px（卡片内容区满宽 324.5px），
    //    纵向滚动条随之落在内容右缘而不是方框右缘，视觉上表现为「滚动条没靠最右、树被压窄」。
    //    extra 用于承载头部右侧附件（角标 / 清空按钮），保证它们仍留在同一 flex 行内。
    const colHead = (t, hint, extra) => '<div class="d-flex u-g8 u-aic u-fww u-mb6"><b class="u-fs14">' + t + '</b>' +
      '<span class="muted u-fs12">' + hint + '</span><span class="fx1"></span>' + (extra || '') + '</div>';
    // —— 1) 项目树 / 2) 分类树：行区由 renderStatsProjRows / renderStatsCatRows 独立填充 ——
    // —— 3) 状态复选（R-0217 起**纯筛选**，不再作分组维度）：勾选 = 按设备最终状态筛选 ——
    // 🔴 2026-10-21（`R-0217`）：每项挂**精确定义**的 title（使用者：「筛选框里的描述要写清楚……
    //    待调试是还没开始调试，调试完成应该是所有阶段都通过，未通过就是开始调了但不是所有阶段都通过」）。
    //    ⚠️ 「待调试」不止「还没开始」—— 调了一部分阶段、还剩阶段没结论的也是待调试（汇总位口径），
    //    故定义里补了「或已开始但还有阶段没有结论」（使用者原话的精确化）。
    // 🔴 2026-10-21（`R-0217`）：**状态 ⟷ 阶段 互斥**（使用者定调「两套统计不能同时有」）。
    //    阶段口径生效中（勾了阶段）⇒ 状态栏**整体置灰**（筛的是设备整体结论，看到的是阶段
    //    结论 ⇒ 你筛的那一列恒为 0）；反之状态口径生效中 ⇒ 阶段栏置灰。
    //    ⚠️ 置灰用原生 `disabled`（CSS `.libtag-ck:disabled` 已有 opacity:.4 表现，index.css:133）。
    const stageLocked = S.statsStages.length > 0;      // 阶段口径生效中 ⇒ 锁状态栏
    const statusLocked = S.statsStatuses.length > 0;    // 状态口径生效中 ⇒ 锁阶段栏
    const statusRows = STAT_STATUS_META.map(sv => {
      const on = S.statsStatuses.indexOf(sv[0]) >= 0;
      return '<label class="libtag-row u-cp" title="' + escAttr(sv[2]) + '">' +
        '<input type="checkbox" class="libtag-ck u-wauto"' + (on ? ' checked' : '') +
        (stageLocked ? ' disabled' : '') +
        ' data-act="Commissioning.statsStatusToggle" data-ev="change" data-args="[&quot;' + sv[0] + '&quot;]" />' +
        '<span class="libtag-name u-flex1"><span class="libtag-name-txt">' + sv[1] + '</span></span></label>';
    }).join('');
    // 互斥提示行（仅在被锁时出现，说明「为什么灰着、怎么解开」）
    const statusLockNote = stageLocked
      ? '<div class="muted u-fs11 u-mt6">已按「调试阶段」统计（每行一个阶段）⇒ 状态口径不适用；'
        + '取消阶段勾选后才能用。</div>'
      : '';
    const stageLockNote = statusLocked
      ? '<div class="muted u-fs11 u-mt6">已按「状态」统计（设备整体结论）⇒ 阶段口径不适用；'
        + '取消状态勾选后才能用。</div>'
      : '';
    // 🔴 2026-10-10：在册/启用状态筛选 —— 与上方「调试进度」正交。
    // ⚠️ 2026-10-10 二次订正（使用者）：**三项可任意组合勾选**（曾做成「启用不可取消」的
    //    强制勾选态，被订正 —— 「只统计停用设备」是完全合法的口径，不该被 UI 拦）。
    //    ⇒ 全部用同一套「勾了就在 statsVoidKinds 里」的心智；后端只收两个**放宽**参数，
    //    「都不勾」时**两个都不传**（= 默认口径：仅启用）。
    const STAT_VOID_KINDS = [
      ['active', '启用'], ['inactive', '停用'], ['void', '作废'],
    ];
    const voidKindRows = STAT_VOID_KINDS.map(kv => {
      const on = S.statsVoidKinds.indexOf(kv[0]) >= 0;
      return '<label class="libtag-row u-cp" title="' +
        escAttr(kv[0] === 'void' ? '已从台账划掉的设备（历史记录保留，不参与统计口径）'
          : (kv[0] === 'inactive' ? '暂时不用的设备（仍在册，默认不计入统计，勾它可纳入）'
            : '正常在册、在用的设备（默认口径）')) + '">' +
        '<input type="checkbox" class="libtag-ck u-wauto"' + (on ? ' checked' : '') +
        ' data-act="Commissioning.statsVoidKindToggle" data-ev="change" data-args="[&quot;' + kv[0] + '&quot;]" />' +
        '<span class="libtag-name u-flex1"><span class="libtag-name-txt">' + kv[1] + '</span></span></label>';
    }).join('');
    // —— 4) 模板复选：列所选分类子树下的模板（未选分类 = 当前项目全部），按顶级分类分组；跨顶级分类累积勾选 ——
    const ctxTpls = S.statsCatId != null ? statsTplsUnder(S.statsCatId) : statsProjTpls();
    const topOf = {};
    S.cats.forEach(c => {
      let cur = c;
      while (cur && cur.parent_id != null) cur = S.cats.find(x => x.id === cur.parent_id);
      if (cur) topOf[c.id] = cur.id;
    });
    const groups = S.cats.filter(c => c.parent_id == null).map(top => {
      const ts = ctxTpls.filter(t => topOf[t.category_id] === top.id);
      if (!ts.length) return '';
      // 2026-09-11：去掉遗留的 `padding-left:14px`（用户拍板不保留）——本栏是「按顶级分类分组」的
      // 扁平复选列表，**不是树**，不适用 §5.5 的缩进谱系；行沿用 .libtag-row 自带的 padding:0 6px。
      const rows = ts.map(t =>
        '<label class="libtag-row u-cp" title="' + escAttr(t.name) + '">' +
        '<input type="checkbox" class="libtag-ck u-wauto"' + (S.statsTpls.indexOf(t.id) >= 0 ? ' checked' : '') +
        ' data-act="Commissioning.statsTplToggle" data-ev="change" data-args="' + escA(JSON.stringify([t.id])) + '" />' +
        '<span class="libtag-name u-flex1"><span class="libtag-name-txt u-ellip">' + esc(t.name) + '</span></span></label>').join('');
      return '<div class="muted u-fs11 u-mv8-2">' + esc(top.name) + '</div>' + rows;
    }).join('');
    // 🔴 2026-10-21（`R-0216`）：「已选 N + 清空」从 colHead 行内移到**头部下方固定一行**
    //   （使用者：「清空按钮的位置固定留出来，不要让框内显示跳变」+「调试模板的清空按钮位置
    //    与调试阶段保持一致都放到下一行」）。此前 badge+按钮**只在有勾选时**渲染 ⇒ 勾选/清空时
    //   头部行内内容忽隐忽现（窄栏还会整行折行）⇒ 框内布局跳变。现在第二行**恒显**
    //   （N=0 时按钮 disabled，位置仍占住）⇒ 两栏形态一致、布局稳定。
    const colOps = (n, title, act, badgeCls) =>
      '<div class="d-flex u-g8 u-aic u-mb6"><span class="libtag-flag' + (badgeCls ? ' ' + badgeCls : '') +
      '" title="' + escAttr(title) + '">已选 ' + n + '</span>' +
      '<button class="ghost sm u-p2x8" data-act="' + act + '"' + (n ? '' : ' disabled') +
      ' title="' + (n ? '清空本栏已选' : '暂无已选') + '">清空</button></div>';
    // 2026-12-16（使用者反馈「项目节点、系统分类、位置三个板块的按钮排版外观跳变」）：
    //   这三栏的「取消选点」原本**按需**追加到底部「全部展开/全部折叠」同一行 ⇒ 选点后三键挤在一行窄栏里
    //   放不下、按钮文字被压成竖排（全部展/开），按钮行忽高忽矮、整卡外观跳变。
    //   ⇒ 照 `colOps` 定式改为头部下方**恒显一行**「已选/未选 + 取消选点（未选时 disabled 占位）」，
    //   底部恒为「全部展开/全部折叠」两键 ⇒ 选点前后零跳变（与调试模板/调试阶段栏同构）。
    const treeOps = (sel, act, curId) =>
      '<div class="d-flex u-g8 u-aic u-mb6"><span class="libtag-flag' + (sel ? ' excl' : '') +
      '" title="' + (sel ? '已选点（点名=选中；可点右侧取消）' : '尚未选点') + '">' + (sel ? '已选' : '未选') + '</span>' +
      '<button class="ghost sm u-p2x8" data-act="' + act + '" data-args="' + escA(JSON.stringify([curId])) + '"' +
      (sel ? '' : ' disabled') + ' title="' + (sel ? '取消选点' : '尚未选点') + '">取消选点</button></div>';
    const tplHead = colHead('调试模板', S.statsCatId != null ? '所选分类子树下' : '全部分类') +
      colOps(S.statsTpls.length, '跨分类累积的已选模板总数', 'Commissioning.statsTplsClear', 'tpl');
    // —— 5) 阶段复选（R-0161 刀 4）：勾选 = 筛选 + 分组维度；仅列当前项目启用中的阶段 ——
    // ⚠️ 与「状态」栏同构（扁平复选，非树）；阶段字典已按 sort_order 排序，此处沿用后端下发顺序。
    // 🔴 2026-10-21（`R-0217`）：状态口径生效中 ⇒ 阶段栏整体置灰（两套统计不能同时有）。
    const projStages = statsProjStages();
    const stageRows = projStages.map(s =>
      '<label class="libtag-row u-cp" title="' + escAttr(s.name) + '">' +
      '<input type="checkbox" class="libtag-ck u-wauto" name="stats_stage" aria-label="统计阶段"' + (S.statsStages.indexOf(s.id) >= 0 ? ' checked' : '') +
      (statusLocked ? ' disabled' : '') +
      ' data-act="Commissioning.statsStageToggle" data-ev="change" data-args="' + escA(JSON.stringify([s.id])) + '" />' +
      '<span class="libtag-name u-flex1"><span class="libtag-name-txt u-ellip">' + esc(s.name) + '</span></span></label>').join('');
    const stageHead = colHead('调试阶段', '勾选=按阶段统计') +
      colOps(S.statsStages.length, '已勾选的阶段数（= 分阶段统计口径）', 'Commissioning.statsStagesClear', '');
    el.innerHTML =
      // ⚠️ 必须写 `minmax(0, 1fr)`，不能写 `1fr`（2026-09-11 修复用户报「系统分类栏的垂直滚动条在中间、压了树的宽度」）：
      //    `1fr` 的隐含下限是 `auto` = 该项的 **min-content**（不是 0）。本页栏 1（项目节点）最长的树行
      //    「▼ ● 城轨A线综合监控系统集成（2026） 项目」min-content 实测 **231px**，容器加 padding 后 **237px**
      //    > 等分份额 236px → 栏 1 轨道被顶到 **279px**，其余三栏各被压到 **222px**（内容区仅 180px）
      //    → 栏 2 树容器随之变窄、纵向滚动条落在「半空」而不是方框最右缘。
      //    `minmax(0, 1fr)` 把下限拉到 0 → 四栏恒等宽（实测 236/236/236/236，两棵树容器横向溢出 0、无行溢出）。
      // ⚠️ 注意：这不是「名称控件没设 min-width:0」的锅 —— `.libtag-name` / `.libtag-namewrap` 都已有 `min-width:0`，
      //    是**栅格轨道下限缺省**导致；换任何长文本都会复现。
      // ⚠️ 全仓同类隐患：`index.css` 的 `.cols-4 / .cols-3 / .cols-2` 仍是 `repeat(N,1fr)`（用于 #dashboard 与弹窗表单），
      //    如需一并收紧要逐页核验（属独立改动，勿顺手带上）。
      '<div class="cs-stat-cols">' +
      // 栏 1：项目树
      '<div class="card">' + colHead('项目节点', '必选·点名=子树汇总') +
      treeOps(S.statsNodeId != null, 'Commissioning.statsTreeNodeClick', S.statsNodeId) +
      '<input type="search" id="cs_stats_tree_q" name="stats_node_q" aria-label="搜索统计节点" class="libtag-q u-w100" placeholder="搜索节点…" value="' + escAttr(S.statsTreeQ) + '"' +
      ' data-act="Commissioning.statsTreeSearch" data-ev="input" data-args="[&quot;$value&quot;]">' +
      '<div class="u-oa cs-treebox" id="cs_stats_proj_rows"></div>' +
      // 🔴 2026-10-21（R-0215）：`u-mt6` → `u-mta` —— 卡改纵向 flex 后按钮行 margin-top:auto
      //    贴卡片底缘（各卡被 stretch 拉高时，按钮不会悬在半空）。⚠️ 别与 `u-mt6` 叠用
      //    （同设 margin-top，同特异性下后定义者胜 ⇒ 静默失效，正是门禁 cascade 守卫抓的形态）。
      '<div class="d-flex u-g8 u-mta"><button class="ghost sm u-p2x8" data-act="Commissioning.statsTreeFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm u-p2x8" data-act="Commissioning.statsTreeFoldAll" data-args="[true]">全部折叠</button></div></div>' +
      // 栏 2：分类树
      '<div class="card">' + colHead('系统分类', '必选·点名=子树汇总') +
      treeOps(S.statsCatId != null, 'Commissioning.statsCatClick', S.statsCatId) +
      '<input type="search" id="cs_stats_cat_q" name="stats_cat_q" aria-label="搜索统计分类" class="libtag-q u-w100" placeholder="搜索分类…" value="' + escAttr(S.statsCatQ) + '"' +
      ' data-act="Commissioning.statsCatSearch" data-ev="input" data-args="[&quot;$value&quot;]">' +
      '<div class="u-oa cs-treebox" id="cs_stats_cat_rows"></div>' +
      '<div class="d-flex u-g8 u-mta"><button class="ghost sm u-p2x8" data-act="Commissioning.statsCatFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm u-p2x8" data-act="Commissioning.statsCatFoldAll" data-args="[true]">全部折叠</button></div></div>' +
      // 栏 3：位置树（2026-12-16）：可选；点选位置=按位置子树筛选 + 按具体位置分行（统计维度）
      '<div class="card">' + colHead('位置', '可选·点名=按位置子树筛+按位置分行') +
      treeOps(S.statsLocId != null, 'Commissioning.statsLocClick', S.statsLocId) +
      '<input type="search" id="cs_stats_loc_q" name="stats_loc_q" aria-label="搜索统计位置" class="libtag-q u-w100" placeholder="搜索位置…" value="' + escAttr(S.statsLocQ) + '"' +
      ' data-act="Commissioning.statsLocSearch" data-ev="input" data-args="[&quot;$value&quot;]">' +
      '<div class="u-oa cs-treebox" id="cs_stats_loc_rows"></div>' +
      '<div class="d-flex u-g8 u-mta"><button class="ghost sm u-p2x8" data-act="Commissioning.statsLocFoldAll" data-args="[false]">全部展开</button>' +
      '<button class="ghost sm u-p2x8" data-act="Commissioning.statsLocFoldAll" data-args="[true]">全部折叠</button></div></div>' +
      // 栏 4：状态复选（R-0217 起**纯筛选**，不再作分组维度；与「调试阶段」互斥）
      '<div class="card">' + colHead('状态', '按设备整体结论筛',
        S.statsStatuses.length ? '<span class="libtag-flag">已选 ' + S.statsStatuses.length + '</span>' : '') +
      '<div class="u-mt2">' + statusRows +
      // 🔴 2026-10-21（`R-0217`）：互斥提示行（仅在「阶段口径生效」时出现，说明怎么解开）。
      statusLockNote +
      // 🔴 2026-10-21（`R-0217`）：删掉原说明「不勾任何状态 = 统计全部状态（默认按状态分组）」——
      //    使用者：「不该有这样的东西，不勾就是都没选」。「不勾 = 不加这个筛选条件」本就是标准语义，
      //    无需解释；且「默认按状态分组」已随状态降级为纯筛选而不复存在（全空默认改按项目节点）。
      //    三个状态的精确定义改挂各自勾选框的 title（见 STAT_STATUS_META）。
      // 🔴 2026-10-10：在册状态（启用/停用/作废）**与调试进度正交** ⇒ 独立复选组，
      //    放在同一张卡里（用户指定），与上方状态组之间用一条分隔线避免视觉混作一列。
      //    ⚠️ 三项语义各不相同，勾选项要能同时存在：
      //      启用 = 正常计入（统计主体）；停用 = 暂时不用（默认排除，可勾选纳入）；
      //      作废 = 从台账划掉（默认排除，可勾选纳入以「看它们长什么样」）。
      '<div class="cs-void-sep"></div>' +
      // 🔴 2026-10-10：`u-mb6` → `u-mb6var`（组件旋钮）。本元素挂了 `.u-row-between`
      //    （定义更靠后、且把 margin-bottom 写成 var(--mb,0)）⇒ 同特异性下工具类 `u-mb6`
      //    被**静默盖掉**、6px 不生效（守卫 test_frontend_cascade_conflicts 判红）。
      //    设旋钮而非挪工具类顺序（后者波及全站）。
      '<div class="d-flex u-row-between u-aic u-mb6var"><b class="u-fs13">在册/启用状态</b>' +
      '<span class="muted u-fs11">' + (S.statsVoidKinds.length
        ? '已选 ' + S.statsVoidKinds.map(k => ({ active: '启用', inactive: '停用', void: '作废' })[k]).join('/')
        : '默认：仅启用') + '</span></div>' +
      voidKindRows +
      '<div class="muted u-fs11 u-mt8">勾选 = <b>只统计这几类</b>在册状态的设备；'
      + '取消「启用」并改勾其它即可只看某一类（如只统计停用设备）。</div>' +
      (S.statsExcluded && (S.statsExcluded.excluded_void || S.statsExcluded.excluded_inactive)
        ? '<div class="muted u-fs11 u-mt6">当前范围已排除 <b>' +
          (S.statsExcluded.excluded_void || 0) + '</b> 台作废设备、<b>' +
          (S.statsExcluded.excluded_inactive || 0) + '</b> 台停用设备。</div>' : '') +
      '</div></div>' +
      // 栏 4：阶段复选（R-0161 刀 4；与「状态」互斥）
      '<div class="card">' + stageHead +
      '<div class="u-oa cs-treebox">' +
      (stageRows || '<div class="muted u-p12">当前项目暂无启用中的阶段</div>') + '</div>' +
      // 🔴 2026-10-21（`R-0217`）：互斥提示行（仅在「状态口径生效」时出现）。
      stageLockNote + '</div>' +
      // 栏 5：模板复选
      '<div class="card">' + tplHead +
      '<div class="u-oa cs-treebox">' +
      (groups || '<div class="muted u-p12">' + (S.statsCatId != null ? '所选分类子树下暂无模板' : '当前项目暂无模板') + '</div>') + '</div></div>' +
      '</div>';
    renderStatsProjRows();
    renderStatsCatRows();
    renderStatsLocRows();
    statsMarkQueryBtn();   // R-0216：筛选改过未查询 ⇒ 「查询」按钮显示未应用标记
  }

  // ---- 统计页四栏交互 ----
  async function statsTreeNodeClick(nid) {
    const n = S.nodes.find(x => x.id === nid); if (!n) return;
    const root = rootOf(nid);
    S.statsNodeId = (S.statsNodeId === nid) ? null : nid;   // 再点一次取消
    if (root !== S.projectId) {
      S.projectId = root; S.statsCatId = null; S.cats = []; S.statsCatFold = {}; S.statsCatQ = '';
      S.statsLocId = null; S.statsLocs = []; S.statsLocFold = {}; S.statsLocQ = '';
      await loadCats(root);
      await loadStatsLocs(root);
      // 切项目后重拉模板；失败同样**不得**标记已缓存（理由见 renderStats 内注释）
      try {
        S.statsAllTpls = await api('/commissioning/templates');
        S.statsTplsProject = root;
      } catch (e) {
        S.statsAllTpls = [];
        S.statsTplsProject = null;
      }
      const projIds = new Set(statsProjTpls().map(t => t.id));
      S.statsTpls = S.statsTpls.filter(id => projIds.has(id));
      // 切项目 → 阶段字典同样要重拉，否则「调试阶段」栏还列着上个项目的阶段
      await loadStages(root);
      const stageIds = new Set(statsProjStages().map(s => s.id));
      S.statsStages = S.statsStages.filter(id => stageIds.has(id));
    }
    renderStatsPanel();
    // 🔴 R-0219：节点改必选 ⇒ 取消选点也会让必选集不完整 ⇒ 旧表作废（见 statsKouJingChanged 注记）
    statsKouJingChanged();
  }
  function statsTreeToggle(nid) {
    if (S.statsTreeFold[nid]) delete S.statsTreeFold[nid]; else S.statsTreeFold[nid] = true;
    renderStatsPanel();
  }
  function statsTreeSearch(v) { S.statsTreeQ = (v || '').trim(); renderStatsProjRows(); }
  function statsTreeFoldAll(collapse) {
    S.nodes.forEach(n => { if (childrenOf(n.id).length) { if (collapse) S.statsTreeFold[n.id] = true; else delete S.statsTreeFold[n.id]; } });
    renderStatsPanel();
  }
  function statsCatClick(cid) {
    S.statsCatId = (S.statsCatId === cid) ? null : cid;
    renderStatsPanel();
    statsKouJingChanged();   // 🔴 R-0219：分类改必选 ⇒ 取消选点同样让旧表作废
  }
  function statsCatToggle(cid) {
    if (S.statsCatFold[cid]) delete S.statsCatFold[cid]; else S.statsCatFold[cid] = true;
    renderStatsPanel();
  }
  function statsCatSearch(v) { S.statsCatQ = (v || '').trim(); renderStatsCatRows(); }
  function statsCatFoldAll(collapse) {
    const kids = {}; S.cats.forEach(c => { if (c.parent_id != null) (kids[c.parent_id] = kids[c.parent_id] || []).push(c); });
    S.cats.forEach(c => { if (kids[c.id]) { if (collapse) S.statsCatFold[c.id] = true; else delete S.statsCatFold[c.id]; } });
    renderStatsPanel();
  }
  function statsLocClick(lid) {
    S.statsLocId = (S.statsLocId === lid) ? null : lid;   // 再点一次取消（可选筛选；不自动查询）
    renderStatsPanel();
  }
  function statsLocToggle(lid) {
    if (S.statsLocFold[lid]) delete S.statsLocFold[lid]; else S.statsLocFold[lid] = true;
    renderStatsPanel();
  }
  function statsLocSearch(v) { S.statsLocQ = (v || '').trim(); renderStatsLocRows(); }
  function statsLocFoldAll(collapse) {
    const kids = {}; S.statsLocs.forEach(l => { if (l.parent_id != null) (kids[l.parent_id] = kids[l.parent_id] || []).push(l); });
    S.statsLocs.forEach(l => { if (kids[l.id]) { if (collapse) S.statsLocFold[l.id] = true; else delete S.statsLocFold[l.id]; } });
    renderStatsPanel();
  }
  function statsStatusToggle(v) {
    const i = S.statsStatuses.indexOf(v);
    if (i >= 0) S.statsStatuses.splice(i, 1);
    else {
      S.statsStatuses.push(v);
      // 🔴 2026-10-21（`R-0217`）：**与「调试阶段」互斥**（使用者定调「两套统计不能同时有」）。
      //    勾状态 = 选「按全阶段是否通过统计」这套口径 ⇒ 阶段统计必须让位：
      //    否则筛的是「设备整体结论」、看到的却是「该阶段自己的结论」⇒ 你筛的那一列恒为 0
      //    （例：设备整体「未通过」但 S1 已过 ⇒ 阶段行里它落在「调试完成」列，「未通过」列 = 0）。
      S.statsStages = [];        // 阶段栏同时被置灰（见 renderStatsPanel）
    }
    // 🔴 2026-10-21（`R-0218`）：取消最后一个口径 ⇒ **旧结果作废**（表里的列与当前口径已不是一回事）。
    statsKouJingChanged();
    renderStatsPanel();
  }
  /** 在册/启用状态复选（启用 / 停用 / 作废）。⚠️ **三项任意组合**（2026-10-10 二次订正：
   *  曾把「启用」做成不可取消的强制勾选态，被订正 —— 「只统计停用设备」是合法口径，UI 不该拦）。
   *  后端只收两个**放宽**参数（`include_inactive` / `include_void`）；取消勾选意味着
   *  「不统计它」，与「勾了但别的都没勾」不同 ⇒ 这条映射在 `_statsScope` 处显式收口。
   *  🔴 2026-10-21（`R-0216`）：本勾选**不再自动重查**（删掉原先多带的 `runStats()`）——
   *  使用者拍板「要么所有筛选都实时刷新，要不刷新就固定在查询按键上」⇒ 全页统一为
   *  **点「查询」才刷新**（此前只有本勾选实时重查、其他勾选/点选都只重渲面板，行为不一致）。
   *  「已排除 N 台」提示随之也只在查询时更新（`runStats` 内按排除量变化重渲面板）。 */
  function statsVoidKindToggle(v) {
    const i = S.statsVoidKinds.indexOf(v);
    if (i >= 0) S.statsVoidKinds.splice(i, 1); else S.statsVoidKinds.push(v);
    // 🔴 2026-10-21（`R-0218`，使用者：「默认仅启用时就应该把启用那个复选框选上」）：
    //    **默认口径 = 仅启用** ⇒ 「启用」框默认勾上（所见即所得）。
    //    ⚠️ 取消勾选后若**一项都不剩** ⇒ 这个状态等于「不加这个筛选条件」= 后端缺省「仅启用」
    //    （后端 `void_kinds` 空 ⇒ `kinds = {"active"}`）⇒ **UI 会与实际口径不符**（勾选框成摆设）。
    //    ⇒ 勾回「启用」（= 默认口径），并 toast 说明。
    //    ⚠️ 这**不是** 2026-10-10 那个被否的「启用不可取消」强制勾选：取消「启用」仍然允许
    //    （照样能表达「只统计停用」），这里只禁止**三项全空**这个无意义态。
    if (!S.statsVoidKinds.length) {
      S.statsVoidKinds.push('active');
      toast('已回到默认口径：仅统计启用设备');
    }
    renderStatsPanel();
  }
  function statsTplToggle(id) {
    const i = S.statsTpls.indexOf(id);
    if (i >= 0) S.statsTpls.splice(i, 1); else S.statsTpls.push(id);
    renderStatsPanel();
  }
  function statsTplsClear() { S.statsTpls = []; renderStatsPanel(); }
  /** 阶段复选（R-0161 刀 4）：勾选 = 筛选 + 分组维度 `stage`。⚠️ 仅列**当前项目启用中**的阶段。
   *  🔴 2026-10-21（`R-0217`）：**与「状态」互斥** —— 勾阶段 = 选「分阶段统计」这套口径
   *  ⇒ 状态筛选必须让位（理由与反例见 `statsStatusToggle` 的注记）。 */
  function statsStageToggle(id) {
    const i = S.statsStages.indexOf(id);
    if (i >= 0) S.statsStages.splice(i, 1);
    else {
      S.statsStages.push(id);
      // 🔴 2026-10-21（`R-0217`）：与「状态」互斥 ⇒ 勾阶段时清空状态勾选。
      S.statsStatuses = [];      // 状态栏同时被置灰（见 renderStatsPanel）
    }
    // 🔴 2026-10-21（`R-0218`）：取消最后一个口径 ⇒ 旧结果作废（见 statsStatusToggle）。
    statsKouJingChanged();
    renderStatsPanel();
  }
  function statsStagesClear() { S.statsStages = []; renderStatsPanel(); }
  /** 统计页可用阶段（当前项目 + 启用中）；与阶段字典同源 `S.stages`。 */
  function statsProjStages() {
    return (S.stages || []).filter(s => s.project_id === S.projectId && s.is_active !== false);
  }
  /** 统计口径开关：设备数量 | 调试点位（后端每行同时返回双口径 → 本地切换即时重渲染）。 */
  function statsMetricSet(m) {
    S.statsMetric = m;
    const el = $('#cs_stats_out');
    // 🔴 2026-10-21（`R-0217`）：兜底维度与 `renderStats` 初始渲染保持一致（`['node']`）——
    //    「状态」已降级为纯筛选、「调试阶段」与「状态」互斥，都不再可能作为兜底分组维度
    //    （见 `statsDimsNow` 的注记）。
    // 🔴 2026-10-21（`R-0218`）：**口径未选 ⇒ 不渲染旧表**（旧表是上一套口径的结果）。
    if (el && S.statsData && statsKouJingOk()) el.innerHTML = statsTable(S.statsDimsUsed || ['node'], S.statsData);
  }
  async function runStats() {
    // 🔴 2026-10-21（`R-0218`）：**口径未选 ⇒ 不出结果**（使用者：「状态和调试阶段两个维度的
    //    筛选框都没选的时候，筛选也是没有结果才对」）⇒ 这里**不发请求**，只把结果区换成
    //    口径提示（发请求会得到一张"没选口径"的表，反而更糊）。
    // 🔴 2026-10-21（`R-0219`）：必选项扩到四项（节点 + 分类 + 状态/阶段），未齐同样不发请求。
    if (!statsKouJingOk()) {
      statsClearOut();
      toast('请先完成必选：项目节点、系统分类，以及「状态」或「调试阶段」之一');
      return;
    }
    const dims = statsDimsNow();
    const q = ['group_by=' + dims.join(',')];
    if (S.statsNodeId != null) q.push('node_id=' + S.statsNodeId);
    // 🔴 2026-10-21（`R-0219`）：`rollup=1` —— 选中的节点/分类**只出一行汇总**，不铺开子级行
    //    （使用者：「如果选中的是父节点的时候，统计信息表里就以父节点汇总就行，不需要再出现
    //    子节点的统计信息」）。⚠️ 后端该参数**缺省 false**（保留逐层铺开的旧行为给既有调用方），
    //    所以前端必须**显式恒传** —— 否则父节点一选就退回旧形状。
    q.push('rollup=1');
    if (S.statsCatId != null) q.push('category_id=' + S.statsCatId);
    if (S.statsLocId != null) q.push('location_id=' + S.statsLocId);
    if (S.statsStatuses.length) q.push('status=' + S.statsStatuses.join(','));
    if (S.statsTpls.length) q.push('template_ids=' + S.statsTpls.join(','));
    if (S.statsStages.length) q.push('stage_ids=' + S.statsStages.join(','));
    // 🔴 2026-10-10：在册/启用状态复选 → **任意组合**（空 = 仅启用）。
    //    ⚠️ 显式列出**三个值**，取消「启用」也能表达（「只统计停用」是合法口径）。
    //    后端只收这一个参数（`void_kinds`），不再有「只放宽不排除」的 include_*。
    if (S.statsVoidKinds.length) q.push('void_kinds=' + S.statsVoidKinds.join(','));
    const el = $('#cs_stats_out'); if (!el) return;
    el.innerHTML = '<div class="muted">统计中…</div>';
    try {
      // 🔴 排除量走**独立端点**并行取（不塞进 /stats 返回体：那是历史形状，破坏契约）。
      const [data, excl] = await Promise.all([
        api('/commissioning/stats?' + q.join('&')),
        api('/commissioning/stats/excluded?' + [
          S.statsNodeId != null ? 'node_id=' + S.statsNodeId : '',
          S.statsCatId != null ? 'category_id=' + S.statsCatId : '',
          S.statsLocId != null ? 'location_id=' + S.statsLocId : '',
        ].filter(x => x).join('&')).catch(() => null),
      ]);
      S.statsData = data; S.statsDimsUsed = dims;
      S.statsExcluded = excl;
      S.statsApplied = statsFilterSnapshot();   // R-0216：落下「本次查询的筛选快照」
      el.innerHTML = statsTable(dims, data);
      statsMarkQueryBtn();
      // ⚠️ 排除量显示在**筛选面板**（状态栏下方）⇒ 取到后重渲面板（表格本身不重渲，避免闪）。
      //    ⚠️ 只在排除量**真的变化**时才重渲，否则每次勾选都会重建整个面板 DOM（含树）。
      if (excl && JSON.stringify(excl) !== JSON.stringify(S.statsExcludedShown)) {
        S.statsExcludedShown = excl;
        renderStatsPanel();
      }
    } catch (e) { el.innerHTML = '<p class="err">' + esc(e.message) + '</p>'; }
  }
  function statsTable(dims, data) {
    const M = S.statsMetric === 'points';
    const cols = M ? ['点位数', '待调试点位', '完成点位', '未通过点位', '冻结点位']
                   : ['设备数', '待调试', '调试完成', '未通过', '冻结'];
    // 脚注（§12.6 / §12.12 B9）：**「调试点位」口径的"加起来对不上"必须写明**，否则被当 bug 报上来。
    // ⚠️ `points` = 设备 items 快照的**去重项数**（同一项挂多阶段时**跨阶段各计一次**、**同一阶段内不重复计数**）
    //    ⇒ ① 按阶段分组时各阶段点位数**相加 ≠ 合计**（有的项只属一个阶段、有的属多个）；
    //       ② 与「设备数」口径**不可直接比**（一台设备可能有几十个点位）。
    // ⚠️ 「设备数」口径不附此脚注（它的各分组相加自有其含义，且不涉及跨阶段重复）。
    // ⚠️ 2026-10-21：脚注里的加重原写作 markdown 式 `**xx**`，但统计输出区**没有** markdown
    //    渲染（全前端无 `**` → `<b>` 处理）⇒ 浏览器里显示的是字面星号。顺手改 `<b>`
    //    （同一处用户可见文案，不扩大范围）。
    const FOOTNOTE = M
      ? '<div class="muted u-para u-fs11">口径说明：「调试点位」= 设备调试项快照里去重后的项数；'
        + '同一项若同时挂在多个阶段，会在各阶段<b>分别计入</b>（故按阶段分组时各行相加会大于合计，'
        + '此为有意口径、非漏算）；同一阶段内重复的项只计一次。</div>'
      : '';
    // 脚注 2（`R-0217`）：带「调试阶段」维度时，行内状态列是**该阶段自己的结论**
    // （后端 `_StageDevView.status`）⇒ 同一台设备可能出现在多个阶段行，各行不可相加。
    // 🔴 2026-10-21（`R-0217` 续）：**状态 ⟷ 阶段 互斥**（使用者定调「两套统计不能同时有」）
    //    ⇒ 本脚注出现时，「状态」筛选栏必然是**置灰**的（表格这会儿是「分阶段统计」那套口径）。
    const STAGE_FOOTNOTE = (dims.indexOf('stage') >= 0)
      ? '<div class="muted u-para u-fs11">口径说明：本表按<b>调试阶段</b>统计 —— 每行状态列统计的是'
        + '<b>该阶段下</b>的设备（取该阶段自己的结论）；同一台设备可能出现在多个阶段行，'
        + '各行之间不可相加。</div>'
      : '';
    const pick = (r, i) => M
      ? [r.points, r.pt_pending, r.pt_passed, r.pt_failed, r.pt_frozen][i]
      : [r.count, r.pending, r.passed, r.failed, r.frozen][i];
    // 多维度：每个维度一列（node 维度按树序缩进）；单维度：沿用名称列
    const rowHtml = (nameHtml, r, indent) => {
      let dimTds = '';
      if (dims.length > 1) {
        dims.forEach(dim => {
          const part = (r.dims || []).find(p => p.dim === dim);
          const ind = (dim === 'node' && indent) ? '　'.repeat(indent) : '';
          dimTds += '<td>' + ind + (part ? esc(part.name) : '—') + '</td>';
        });
      } else {
        dimTds = '<td>' + nameHtml + '</td>';
      }
      return '<tr>' + dimTds + [0, 1, 2, 3, 4].map(i => '<td>' + (pick(r, i) || 0) + '</td>').join('') + '</tr>';
    };
    const headCells = (dims.length > 1 ? dims.map(d => STAT_DIM_LABEL[d]) : ['维度'])
      .map(h => '<th>' + h + '</th>').join('');
    const head = '<table class="tbl"><thead><tr>' + headCells +
      cols.map(h => '<th>' + h + '</th>').join('') + '</tr></thead>';
    const wrap = tbody => '<div class="tbl-scroll">' + head + '<tbody>' + tbody + '</tbody></div>' + FOOTNOTE + STAGE_FOOTNOTE;
    const emptyRow = '<tr><td colspan="' + (dims.length + 5) + '" class="muted">无数据</td></tr>';

    // —— 单维度：历史形状 ——
    if (dims.length === 1 && dims[0] === 'status') {
      const z = k => (M ? (data['pt_' + k] || 0) : (data[k] || 0));
      const mk = k => (M ? { points: z(k), pt_pending: z(k) } : { count: z(k), pending: z(k) });
      const rows =
        rowHtml('待调试', mk('pending')) +
        rowHtml('调试完成', mk('passed')) +
        rowHtml('未通过', mk('failed')) +
        rowHtml('🔒 冻结（叠加计数）', M ? { points: z('frozen'), pt_frozen: z('frozen') } : { count: z('frozen'), frozen: z('frozen') });
      const total = M ? (data.points || 0) : ((data.pending || 0) + (data.passed || 0) + (data.failed || 0));
      return wrap(rows + rowHtml('<b>合计</b>', M ? { points: total } : { count: total }));
    }
    if (dims.length === 1 && dims[0] === 'template') {
      const rows = (data || []).map(x => rowHtml(esc(x.template_name || '(手工建档)'), x)).join('');
      return wrap(rows || emptyRow);
    }
    if (dims.length === 1 && dims[0] === 'category') {
      const rows = (data || []).map(x => rowHtml(esc(x.category_name || ('#' + x.category_id)), x)).join('');
      return wrap(rows || emptyRow);
    }
    if (dims.length === 1 && dims[0] === 'location') {
      const rows = (data || []).map(x => rowHtml(esc(x.location_name || '(未设置位置)'), x)).join('');
      return wrap(rows || emptyRow);
    }
    // 阶段单维（R-0161 刀 4）：一行 = 一阶段 + 紧随其后一行小计「本阶段需调试 N 台」（§12.9.1 方案 A）。
    // ⚠️ **不出现跨阶段总计** —— 同一台设备跨多阶段，count/points 叠加无意义（§9-B9）。
    // ⚠️ 小计行用 `stage_needed`（后端算的"该阶段有项的设备数"），**不是** `count`
    //    （`count` = 展开后仍留在该阶段视图里的设备数，受"阶段筛选/状态筛选"影响，两者会不等）。
    if (dims.length === 1 && dims[0] === 'stage') {
      const rows = (data || []).map(x => {
        const nm = esc(x.stage_name || ('#' + x.stage_id));
        const main = rowHtml(nm, x);
        const needed = (x.stage_needed != null) ? x.stage_needed : 0;
        const sub = '<tr class="cs-stage-sub"><td colspan="' + (dims.length + 5) + '" class="muted">' +
          '● ' + nm + ' · 本阶段需调试 <b>' + needed + '</b> 台</td></tr>';
        return main + sub;
      }).join('');
      return wrap(rows || emptyRow);
    }
    if (dims.length === 1) {
      // node：后端已按子树递归聚合（children 嵌套）→ 展平带缩进
      const flat = [];
      const walk = (arr, d) => (arr || []).forEach(x => {
        flat.push(Object.assign({}, x, { _d: d }));
        walk(x.children, d + 1);
      });
      walk(data, 0);
      const rows = flat.map(x => rowHtml('　'.repeat(x._d) + esc(nameOf(x.node_id)), x)).join('');
      return wrap(rows || emptyRow);
    }

    // —— 多维度交叉 ——
    const hasNode = dims.indexOf('node') >= 0;
    const rows = (data || []).slice();
    let indentOf = () => 0;
    if (hasNode) {
      const orderOf = {}; let oi = 0;
      const pre = arr => (arr || []).forEach(x => { orderOf[x.id] = oi++; pre(childrenOf(x.id)); });
      pre(S.nodes.filter(n => n.parent_id == null));
      const depth = id => { let d = 0, cur = S.nodes.find(x => x.id === id); while (cur && cur.parent_id != null) { d++; cur = S.nodes.find(x => x.id === cur.parent_id); } return d; };
      rows.sort((a, b) => {
        const na = (a.dims || []).find(p => p.dim === 'node') || {};
        const nb = (b.dims || []).find(p => p.dim === 'node') || {};
        const oa = orderOf[na.id] != null ? orderOf[na.id] : 1e9;
        const ob = orderOf[nb.id] != null ? orderOf[nb.id] : 1e9;
        if (oa !== ob) return oa - ob;
        return String(na.name || '').localeCompare(String(nb.name || ''));
      });
      indentOf = r => { const p = (r.dims || []).find(x => x.dim === 'node'); return p ? depth(p.id) : 0; };
      // 🔴 2026-10-21（`R-0219`）：`rollup` 下 node 维**恒为选中的那一个节点**（后端 `rollup=1`
      //    把 `scope_nodes` 收敛为 `[root]`）⇒ 不存在「父行 + 子行」的层级关系 ⇒ 缩进**恒 0**。
      //    ⚠️ 否则选中一个二级节点时，唯一的汇总行会被缩进两格，看着像"某个子节点的统计"，
      //    与使用者「就以父节点汇总就行」的意图相悖。
      if (S.statsNodeRollup) indentOf = () => 0;
    }
    const rowsHtml = rows.map(r => rowHtml(null, r, indentOf(r))).join('');
    // ⚠️ 含 `stage` 维时**不给合计**（R-0161 §9-B9：一台设备跨多阶段，叠加无意义），
    //    改为**每个阶段行**下方补一行小计（`needed` 由后端塞进 `dims[].needed`）。
    //    🔴 本分支必须在 `hasNode` 早返回**之前** —— 统计页选中项目后 `statsNodeId` 恒有值，
    //       ⇒ `group_by` 实为 `node,stage`（多维交叉）⇒ 若被 `hasNode` 抢答就永远渲染不出小计。
    //       （实测踩过：e2e `test_stats_no_cross_stage_total_row` 读出「小计行=0」。）
    if (dims.indexOf('stage') >= 0) {
      const withSub = rows.map(r => {
        const rHtml = rowHtml(null, r, indentOf(r));
        const p = (r.dims || []).find(x => x.dim === 'stage');
        if (!p) return rHtml;
        const needed = (p.needed != null) ? p.needed : 0;
        return rHtml + '<tr class="cs-stage-sub"><td colspan="' + (dims.length + 5) + '" class="muted">' +
          '● ' + esc(p.name || '') + ' · 本阶段需调试 <b>' + needed + '</b> 台</td></tr>';
      }).join('');
      return wrap(withSub || emptyRow);
    }
    // 🔴 2026-10-21（`R-0219`）：`rollup` 下 node 维**只有一个取值**（选中的那个节点）⇒
    //    「node 含子层聚合跨祖先行重复计数」这个不给合计的理由**不再成立** ⇒ 合计行可给。
    //    判据改成**按实际多值性**（而非「有没有 node 维」）：node 维多值（老口径，逐层铺开）
    //    才不给合计；单值（rollup）⇒ 可给（除含 stage 维外，见上）。
    const nodeDimVals = hasNode
      ? new Set(rows.map(r => { const p = (r.dims || []).find(x => x.dim === 'node'); return p ? p.id : null; }))
      : new Set();
    if (hasNode && nodeDimVals.size > 1) return wrap(rowsHtml || emptyRow);
    // ⚠️ 只有**一行**时不给合计 —— 否则「1 行数据 + 1 行合计」= 两行，正是 R-0218
    //    使用者截图报的现象（「为什么结果会有两行」）⇒ 单行时那行本身就是合计。
    if (rows.length <= 1) return wrap(rowsHtml || emptyRow);
    const total = { count: 0, pending: 0, passed: 0, failed: 0, frozen: 0, points: 0, pt_pending: 0, pt_passed: 0, pt_failed: 0, pt_frozen: 0 };
    rows.forEach(r => Object.keys(total).forEach(k => { total[k] += (r[k] || 0); }));
    // 🔴 2026-10-21（`R-0218`，使用者：「为什么结果会有两行」）：多维交叉下 `rowHtml(nameHtml,…)`
    //    **丢弃** nameHtml（多维时每个维度格渲染的是该维度的名，找不到就是「—」）⇒ 合计行变成
    //    「— | — | 3 | 0 | 0 | 3 | 0」，看着像"多了一行数据"（使用者实机截图：系统分类×模板交叉）。
    //    ⇒ 合计行**自己渲染**：维度格用 `colspan` 承载「合计」标签（总列数不变，标签明确）。
    const totalRow = '<tr><td colspan="' + dims.length + '"><b>合计</b></td>' +
      [0, 1, 2, 3, 4].map(i => '<td>' + (pick(total, i) || 0) + '</td>').join('') + '</tr>';
    return wrap(rowsHtml ? rowsHtml + totalRow : emptyRow);
  }

  // ⚠️ 2026-09-26（R-0135 ① 第三批）：「权限管理」页签已**整段撤除** ——
  //    节点级 ACL 的能力现在只在「首页 → 用户管理 → ③ 资源授权 → 调试管理节点」段（users_acl.js）。
  //    这里原先的 renderAcl / aclTreePanelHtml / aclTreeRows / aclTreeToggle / aclFoldAll /
  //    aclSearch / aclPickNode / aclToggle / nodeNameOfAcl 与状态 S.aclNodeId/S.aclFold/S.aclQ/S.matrix
  //    一并删除；**其余三页签与 canRead() 门槛未动**（本批只删入口）。
  // 出口：暴露
  global.Commissioning = {
    render, setTab, switchTab,
    // 台账
    setCat, setFrozen, setStatus, setActiveState, setVoidState, refreshDevices, renderDevices,
    devCatPick, devCatToggle, devCatSearch, devCatFoldAll, devCatClear, renderDevCatTree,
    devLocPick, devLocToggle, devLocSearch, devLocFoldAll, devLocClear, renderDevLocTree,
    treeSearch, treeToggle, treeFoldAll, treePick, renderTreeNodeRows,
    openNodeModal, submitNode, openNodeEdit, submitNodeEdit, deleteNode,
    openBatch, batchCatChange, batchNodeChange, submitBatch, batchPreview, openManual, submitManual,
    openRelocate, openRelocateOne, openRelocateModal, submitRelocate,
    openDeviceEdit, submitDeviceEdit, deleteDevice, reopen,
    openVoidDialog, submitVoid, openUnvoidDialog, submitUnvoid,
    openRecord, submitRecord, openRecords, openRecordEdit, submitRecordEdit, deleteRecord, loadRecordAtts,
    // 实物码（v1.6.1 §7.3）：弹窗内选码 / 候选 / 装配 / 拆下 —— 两个原子动作，无「换装」
    recAssetSearch, recAssetPick, recAssetAssemble, recAssetDetach, recAssetExtToggle,
    showContractHover, hideContractHover, recContractSearch,
    openAssetDetail, printSegments,
    stageSwitch, reopenStage, freeRowAdd, freeRowDel,
    uploadAtts, delAttachment,
    // 2026-10-23 设备调试指南（PDF）
    openGuide, guideMode,
    // 模板与分类
    renderTemplates, pickTplProject, pickCat,
    catToggle, catSearch, catFoldAll, catNameClick,
    openCatModal, submitCat, openCatEdit, submitCatEdit, deleteCat,
    // 位置树（2026-12-16）
    renderLocations, pickLocProject, reloadLocations, openLocModal, submitLoc,
    openLocEdit, submitLocEdit, deleteLoc, locToggle, locSearch, locFoldAll, locNameClick,
    // 设备安装位置选择浮层（2026-12-16）
    pickDeviceLoc, pickManualLoc,
    openTplModal, tplItemAdd, tplItemDel, tplPreAdd, tplPreDel, submitTpl, deleteTpl,
    tplMatSearch, tplMatToggle, tplMatRemove, tplMatClear, tplMatsRetry,
    // R-0161 刀 5：模板项「所属阶段」= 矩阵勾选表（行=调试项 / 列=阶段 / 格=勾选 + 列头批量）
    tplItemStageCell, tplItemStageCol,
    openTplMove, submitTplMove,
    // v3.0 调试阶段字典（模板页签下）
    loadStages, reloadStages, openStageModal, submitStageModal, stagePrevChange, deleteStage, jumpToAclStage,
    deactivateStage, activateStage,
    // v2.6 共享模板库
    openSharedTplModal, submitSharedTpl, shareTplToLibrary, openSharedCopy, submitSharedCopy,
    deleteSharedTpl,
    // R-0156 共享库勾选 / 批量复制
    toggleSharedSel, toggleAllShared, openSharedBatchCopy, submitSharedBatchCopy,
    // 统计
    renderStats, statsTreeNodeClick, statsTreeToggle, statsTreeSearch, statsTreeFoldAll,
    statsCatClick, statsCatToggle, statsCatSearch, statsCatFoldAll,
    statsLocClick, statsLocToggle, statsLocSearch, statsLocFoldAll, renderStatsLocRows,
    statsStatusToggle, statsTplToggle, statsTplsClear, statsMetricSet, runStats,
    statsStageToggle, statsStagesClear, statsVoidKindToggle,
  };
  // logout 兜底清理（auth.js 调）
  global.CommissioningReset = function () {
    if (_locPickCtl) _locPickCtl.finish(null);   // 安装位置浮层随登出/切视图收口
    Object.assign(S, { tab: 'devices', nodes: [], cats: [], tpls: [], sharedTpls: [], sharedSel: [], projectId: null, nodeId: null, catId: null, frozen: '', status: '', activeState: '', voidState: '', devSel: {}, treeQ: '', treeFold: {}, devLocs: [], devLocId: null, devLocFold: {}, devLocQ: '', catFold: {}, catQ: '', locProjectId: null, locs: [], locSel: null, locFold: {}, locQ: '', devs: [], stats: [], statsMetric: 'device', statsData: null, statsDimsUsed: null, statsNodeId: null, statsCatId: null, statsStatuses: [], statsTpls: [], statsAllTpls: null, statsTplsProject: null, statsTreeFold: {}, statsTreeQ: '', statsCatFold: {}, statsCatQ: '', statsLocs: [], statsLocId: null, statsLocFold: {}, statsLocQ: '', tplCatId: null, statsStages: [],
      // 🔴 2026-10-21（`R-0218`）：在册状态默认 = ['active']（=「仅启用」，与 UI 勾选态一致）。
      //    ⚠️ 顺带补齐三个**跨登录残留**字段（此前不在 reset 名单里 ⇒ 登出后残留给下一个用户）：
      //    `statsApplied`（R-0216 的未应用标记快照）/ `statsExcluded` / `statsExcludedShown`
      //    （上一位用户的排除量提示）。
      statsVoidKinds: ['active'], statsApplied: null, statsExcluded: null, statsExcludedShown: null });
    S._recDraft = {}; S._recDid = null; S._recProg = null; S._recCurStage = null;   // 刀3：提交弹窗阶段草稿清理
    S.stages = [];                                                                  // 刀3：阶段字典缓存清理
    S._serialMats = null; S._allMats = null; S._matsErr = null; S._tplEditId = null;   // WP1：物料候选失败态不跨账号残留
    // 2026-10-23：调试指南预览 url 缓存（会话级）随登出一并清空，避免跨账号残留
    Object.keys(_guideUrl).forEach(function (k) { delete _guideUrl[k]; });
    // 🔴 2026-10-20：原此处有 `tplItemStageClose()`（「▾ 阶段浮层收口」）—— 浮层随矩阵表改造
    //   整体删除后**不再有需要清理的跨弹窗悬浮态**：阶段归属是矩阵格子的即时勾选，
    //   状态存在弹窗 DOM 上，弹窗一关就随 DOM 一起销毁 ⇒ 无残留、无需 reset。
  };
})(window);
