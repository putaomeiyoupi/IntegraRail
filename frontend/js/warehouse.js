// warehouse.js —— 仓库管理板块（2026-11-05）
// 口径：仓库+物料（库位可选） / 移动加权平均 / 一键入库 / 标准档调拨与盘点。
// 依赖 common.js（$ / esc / escAttr / api / apiAll / toast / openModal / closeModal /
//                 confirmOverlay / promptDialog / fmt / fmtMoney / statusPill / lazyLoad）、
//      auth.js（hasPerm / isAdminUser）
// 入口：门户卡片 → App.showWarehouse()（懒加载本文件）→ Warehouse.render()
// 页面：index.html #warehouseView / #wh_tabs / #wh_main
(function (global) {
  'use strict';

  const R = 'warehouse:read', W = 'warehouse:write', A = 'warehouse:adjust', C = 'warehouse:config';
  // R-0261：过账单独一档（制单与过账分离）
  const P = 'warehouse:post';

  const S = {
    tab: 'stock',          // stock | inbound | outbound | transfer | stocktake | settings
    meta: null,
    ov: null,              // 概览（待过账角标用；进入页面时拉一次）
    whs: [],               // 仓库（含停用，设置页用）
    whId: '',              // 库存/单据筛选：仓库
    // 组装/拆解：**单仓视角**，不复用 whId —— 那个值会被别的页签的筛选改掉，
    // 曾导致「在库存总览筛了客户仓，回来组装就组进别的仓且界面上看不出来」。
    asmWh: '',
    asmAvail: null,         // 候选缓存（弹窗内的「能做几台」靠它，切换整机不重复请求）
    asPage: 1, asPs: (global.Pager ? global.Pager.size('warehouse_assembly', 20) : 20), asTotal: 0,
    // 「实物码台账」不再是本页页签（2026-12-13 拆为独立模块，R-0375）：
    // 预筛条件直接由 `App.showAsset({material_id, warehouse_id})` 带过去，本页不存第二份状态。
    stock: [],
    stockQ: '',
    onlyNonzero: true,
    // 库存 tab 内的二级切换（2026-11-07）：overview=库存总览 / kits=可配套（派生视图）
    stockView: 'overview',
    kits: [], kitsQ: '', kitsWh: '', kitsNonzero: true,
    kitsPage: 1, kitsPs: (global.Pager ? global.Pager.size('warehouse_kits', 50) : 50),
    kitsOpen: {},           // 展开看树：{ product_material_id: true }
    // 库存列表走服务端分页（Pager + apiPage）：原来写死 limit=500 且只显示本页行数，
    // 超过 500 条会**静默截断**且「共 N 行」看起来像总数。
    stockPage: 1,
    stockPs: (global.Pager ? global.Pager.size('warehouse_stock', 50) : 50),
    stockTotal: 0,
    // 三个查询弹窗：数据已全量在内存（聚合结果，上界 = 单客户/单供应商的物料种类），
    // 用**客户端分页**，翻页不重新请求。
    csPage: 1, csPs: (global.Pager ? global.Pager.size('warehouse_customer_summary', 50) : 50),
    ssPage: 1, ssPs: (global.Pager ? global.Pager.size('warehouse_supplier_summary', 50) : 50),
    trAll: false,   // R-0297 D7：含自动移动单（procurement/delivery/transfer）
    rcPage: 1, rcPs: (global.Pager ? global.Pager.size('warehouse_reconcile', 50) : 50),
    rcGroup: '',
    moves: [],
    // 库存流水页签（R-0262）：筛选 + 服务端分页
    mvWh: '', mvQ: '', mvBiz: '', mvDocNo: '', mvFrom: '', mvTo: '', mvExt: false,
    moveRows: [],
    mvPage: 1, mvPs: (global.Pager ? global.Pager.size('warehouse_moves', 50) : 50), mvTotal: 0,
    inbound: [], ibStatus: '', ibQ: '',
    ibPage: 1, ibPs: (global.Pager ? global.Pager.size('warehouse_inbound', 50) : 50), ibTotal: 0,
    outbound: [], obStatus: '', obQ: '',
    obPage: 1, obPs: (global.Pager ? global.Pager.size('warehouse_outbound', 50) : 50), obTotal: 0,
    transfers: [], trStatus: '', trQ: '',
    trPage: 1, trPs: (global.Pager ? global.Pager.size('warehouse_transfer', 50) : 50), trTotal: 0,
    transit: [],
    stocktakes: [], stStatus: '',
    stPage: 1, stPs: (global.Pager ? global.Pager.size('warehouse_stocktake', 50) : 50), stTotal: 0,
    locSelWh: null,        // 设置页：当前展开库位的仓库
    locs: [],
    // 弹窗内的临时明细（form state）
    form: null,
    busy: false,
  };

  // ------------------------------ 小工具 ------------------------------
  // `escAttr` 不是全局函数（common.js 只导出 esc / escA）—— commissioning.js 也是本地定义一份。
  function escAttr(s) { return escA(s == null ? '' : s); }

  function canRead() { return hasPerm(R) || isAdminUser(); }
  function canWrite() { return hasPerm(W) || isAdminUser(); }
  function canPost() { return hasPerm(P) || isAdminUser(); }
  function canAdjust() { return hasPerm(A) || isAdminUser(); }
  function canConfig() { return hasPerm(C) || isAdminUser(); }

  function qn(v) { return (v == null || v === '') ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 4 }); }
  function qm(v) { return '¥' + Number(v || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function dts(v) { return v ? global.fmtDt(v) : '—'; }

  const ST_PILL = {
    draft: ['warn', '草稿'], posted: ['ok', '已过账'], void: ['bad', '已作废'],
    shipped: ['warn', '在途'], received: ['ok', '已接收'],
    counting: ['warn', '初盘中'], recheck: ['warn', '待复盘'],
  };
  function stPill(s) {
    const m = ST_PILL[s] || ['', s];
    return '<span class="pill ' + m[0] + '">' + esc(m[1]) + '</span>';
  }

  function whName(id) {
    const w = S.whs.find(x => Number(x.id) === Number(id));
    return w ? w.name : ('#' + id);
  }
  // excludeLoc（2026-12-28 走查 H-09）：排除启用库位管理的仓（退回后端硬拒该仓）
  function whOpts(sel, onlyActive, selfOnly, excludeId, excludeLoc) {
    const list = (S.whs || []).filter(w => (!onlyActive || w.is_active)
      && (!selfOnly || (w.owner_type || 'self') === 'self')
      && (!excludeId || Number(w.id) !== Number(excludeId))
      && (!excludeLoc || !w.location_enabled));
    let html = list.map(w => '<option value="' + w.id + '"' + (String(sel) === String(w.id) ? ' selected' : '') + '>' +
      esc(w.code + ' · ' + w.name) + (w.is_active ? '' : '（停用）') + '</option>').join('');
    // 当前值被过滤掉时（例如历史草稿挂在客户仓/供应商仓，而手工单只允许自有仓）：
    // 保留一个占位项，否则浏览器会悄悄选中首项 ⇒ 保存时把单据改到了另一个仓。
    if (sel && !list.some(w => String(sel) === String(w.id))) {
      const cur = (S.whs || []).find(w => String(w.id) === String(sel));
      if (cur) {
        html = '<option value="' + cur.id + '" selected>' + esc(cur.code + ' · ' + cur.name) +
          '（当前单，非自有仓）</option>' + html;
      }
    }
    return html;
  }

  /** 默认仓：**自有 + 启用**里标了 `is_default` 的那个。
   *
   *  ⚠️ 必须叠加 `owner_type='self'`：`is_default` 是「**每个所有者**各一个默认仓」
   *     （建表时按 owner 分列建了三个唯一索引），实测库里有 3 个 `is_default=true`
   *     （CUS-V1 / SUP-V1 / WH001）。只用 `is_default` 会随机选中客户/供应商虚拟仓。
   *  ⚠️ 也不能取列表首项：列表按 id 升序，首个是 CUS-V1，而手工出入库**只允许自有仓**
   *     （`_assert_self_warehouse` 硬拦 400）——这正是"新建单据默认选中客户虚拟仓"的根因。
   */
  function defaultSelfWhId() {
    const all = S.whs || [];
    const selfs = all.filter(w => w.is_active && (w.owner_type || 'self') === 'self');
    const pick = selfs.find(w => w.is_default) || selfs[0] || all.find(w => w.is_active) || all[0];
    return pick ? pick.id : undefined;
  }

  /** 表单初始仓：显式传入 > 库存页筛选（**仅当它是自有仓**）> 默认自有仓。 */
  function initialWhId(preWh) {
    if (preWh) return preWh;
    const cur = S.whId ? (S.whs.find(w => Number(w.id) === Number(S.whId)) || {}) : {};
    if (cur.id && (cur.owner_type || 'self') === 'self') return cur.id;
    return defaultSelfWhId();
  }
  function metaOpts(key, sel, withAll) {
    const list = (S.meta && S.meta[key]) || [];
    const all = withAll ? '<option value="">全部</option>' : '';
    return all + list.map(o => '<option value="' + escAttr(o.value) + '"' +
      (String(sel) === String(o.value) ? ' selected' : '') + '>' + esc(o.label) + '</option>').join('');
  }
  function metaLabel(key, val) {
    const o = ((S.meta && S.meta[key]) || []).find(x => x.value === val);
    return o ? o.label : (val || '—');
  }

  async function ensureBase() {
    if (!S.meta) S.meta = await api('/warehouse/meta');
    // 仓库列表要含停用（设置页需要；表单里按 onlyActive 过滤）
    S.whs = await api('/warehouse/warehouses?limit=500');
    // 待过账角标：失败不阻断页面（无 warehouse:read 时本就进不来）
    try { S.ov = await api('/warehouse/overview'); } catch (e) { S.ov = null; }
  }

  // ------------------------------ 渲染入口 ------------------------------
  // R-0297 D7：移动单类型的可读标签（含自动单时必须能区分来源）
  const _MOVE_TYPE_LABELS = { procurement: '采购', delivery: '供货', transfer: '调拨', return: '退回' };

  const TABS = [
    ['stock', '库存总览'], ['moves', '库存流水'], ['inbound', '入库'], ['outbound', '出库'],
    ['transfer', '调拨'], ['returns', '客户退回'], ['stocktake', '盘点'],
    ['assembly', '组装/拆解'], ['settings', '仓库设置'],
  ];

  function renderTabs() {
    // 待过账角标：自动生成只见「有单」，过账仍要人做 —— 不给数字就等于没提醒。
    const pend = { inbound: (S.ov && S.ov.pending_inbound) || 0,
                   outbound: (S.ov && S.ov.pending_outbound) || 0 };
    document.getElementById('wh_tabs').innerHTML = TABS.map(t =>
      '<button class="tab' + (S.tab === t[0] ? ' active' : '') + '" data-act="Warehouse.setTab" data-args="' +
      escAttr(JSON.stringify([t[0]])) + '">' + t[1] +
      (pend[t[0]] ? ' <span class="tab-badge">' + pend[t[0]] + '</span>' : '') + '</button>').join('');
  }

  /** H8：render() 与「带页签直跳」（App.showWarehouse(tab)）共用的初始化入口。
   *  集中 canRead() 兜底 + ensureBase()，避免直跳 setTab() 时仓库/物资/库位基础数据未加载。
   *  失败时已就地写入提示，返回是否允许继续渲染。 */
  async function ensureReady() {
    const main = document.getElementById('wh_main');
    if (!canRead()) {
      main.innerHTML = '<div class="muted u-p16">你没有仓库查看权限（warehouse:read）。</div>';
      return false;
    }
    try {
      await ensureBase();
    } catch (e) {
      main.innerHTML = '<div class="muted u-p16">仓库基础数据加载失败：' + esc(e.message) + '</div>';
      return false;
    }
    return true;
  }

  async function render() {
    if (!await ensureReady()) return;
    renderTabs();
    await setTab(S.tab);
  }

  async function setTab(tab) {
    S.tab = tab;
    renderTabs();
    syncTabCurrent();   // R-0288：renderTabs 重建按钮并标 active，重建后同步 aria-current
    const main = document.getElementById('wh_main');
    main.innerHTML = '<div class="muted u-p16">加载中…</div>';
    try {
      if (tab === 'stock') return await renderStock();
      if (tab === 'moves') return await renderMoves();
      if (tab === 'inbound') return await renderInbound();
      if (tab === 'outbound') return await renderOutbound();
      if (tab === 'transfer') return await renderTransfer();
      if (tab === 'stocktake') return await renderStocktake();
      if (tab === 'assembly') return await renderAssembly();
      if (tab === 'returns') return await renderReturns();
      if (tab === 'settings') return await renderSettings();
    } catch (e) {
      main.innerHTML = '<div class="muted u-p16">加载失败：' + esc(e.message) + '</div>';
    }
  }

  // ============================== 库存总览 ==============================
  async function loadStock() {
    const p = new URLSearchParams();
    if (S.whId) p.set('warehouse_id', S.whId);
    if (S.stockQ.trim()) p.set('q', S.stockQ.trim());
    p.set('only_nonzero', S.onlyNonzero ? 'true' : 'false');
    const qs = p.toString();
    const page = await apiPage('/warehouse/stock' + (qs ? '?' + qs : ''), {
      limit: S.stockPs, offset: Pager.offset(S.stockPage, S.stockPs),
    });
    // 筛选/过账后总页数变少：页码夹回末页再取一次（必然收敛，避免停在空页）
    const last = Pager.pages(page.total, S.stockPs);
    if (S.stockPage > last) { S.stockPage = last; return loadStock(); }
    S.stock = page.rows;
    S.stockTotal = page.total;
  }

  async function loadOverview() {
    try { return await api('/warehouse/overview'); } catch (e) { return null; }
  }

  async function renderStock() {
    if (S.stockView === 'kits') return renderKits();
    const main = document.getElementById('wh_main');
    const [ov] = await Promise.all([loadOverview(), loadStock()]);
    if (ov) { S.ov = ov; renderTabs(); }  // 过账后回到库存页，角标随之刷新
    const cards = ov ? [
      ['仓库', ov.active_warehouse_count + ' / ' + ov.warehouse_count, '启用 / 全部'],
      ['在库 SKU', ov.sku_count, '现有量 > 0'],
      ['库存总量', qn(ov.total_qty), '跨仓合计'],
      ['库存金额', qm(ov.total_amount), '移动加权平均'],
      ['在途', qn(ov.transit_qty) + ' / ' + qm(ov.transit_amount), '已发出未接收'],
      ['低库存', ov.low_stock_count, '现有量 ≤ 10'],
    ] : [];

    const rows = S.stock.map(x => {
      // v4 §2.4：供应商仓 = 采购发出量台账（余额为负），UI 取绝对值并标「采购量」
      const isSup = x.owner_type === 'supplier';
      const isCust = x.owner_type === 'customer';
      const qty = isSup ? Math.abs(Number(x.qty) || 0) : x.qty;
      const amount = isSup ? Math.abs(Number(x.amount) || 0) : x.amount;
      const tag = (x.is_virtual ? ' <span class="pill">虚拟仓</span>' : '') +
        (isCust ? ' <span class="pill">客户库存</span>' : '') +
        (isSup ? ' <span class="pill">采购发出量</span>' : '');
      // 2026-12-28（走查 M-15）：数量物料余额分「可用 / 待检」两栏（待检不计入可用、不可消耗）
      const pend = Number(x.pending_qty) || 0;
      const canRelease = x.tracking_mode !== 'serial' && pend > 0;
      const canRel = canWrite() && canPost();
      return '<tr>' +
      '<td>' + esc(x.warehouse_name) + tag + '</td>' +
      '<td>' + esc(x.location_code || '—') + '</td>' +
      '<td>' + esc(x.material_code) + '</td>' +
      '<td>' + esc(x.material_name) + (x.spec ? '<div class="muted u-fs11">' + esc(x.spec) + '</div>' : '') + '</td>' +
      '<td class="u-tar">' + qn(qty) + '</td>' +
      '<td class="u-tar">' + (x.tracking_mode === 'serial' ? '<span class="muted">—</span>'
        : (pend > 0 ? '<b class="u-cbad" title="' + escAttr('待检金额 ' + qm(Number(x.pending_amount) || 0)) + '">' + qn(pend) + '</b>' : '<span class="muted">0</span>')) + '</td>' +
      '<td class="u-tar">' + esc(x.unit || '') + '</td>' +
      '<td class="u-tar">' + qm(Math.abs(Number(x.avg_cost) || 0)) + '</td>' +
      '<td class="u-tar">' + qm(amount) + '</td>' +
      // R-0327：口径列 —— serial 是个别计价、quantity 是移动加权。
      //   同一张表里可以看，但**金额跨口径相加比较没有意义**，标注是为了让人别这么比。
      '<td class="u-fs11' + (x.tracking_mode === 'serial' ? '' : ' muted') + '">' +
        (x.tracking_mode === 'serial' ? '个别计价' : '移动加权') + '</td>' +
      '<td class="muted u-fs11">' + dts(x.updated_at) + '</td>' +
      '<td class="u-nowrap">' +
        (canRelease
          ? '<button class="sm ' + (canRel ? 'primary' : 'ghost') + '" data-act="Warehouse.openPendingRelease" data-args="' +
            escAttr(JSON.stringify([x.warehouse_id, x.material_id])) + '" title="' +
            escAttr(canRel ? '待检量检验放行（转可用库存）' : '查看待检台账流水') + '">' +
            (canRel ? '检验放行' : '待检台账') + '</button> '
          : '') +
        (x.tracking_mode === 'serial'
          // 🔴 2026-12-10（使用者：实物码应该有一个能直接看的地方，不是打印时才看到）：
          //   库存总览本来就是「这个仓有什么」，一物一码的行直接给入口，点开就是逐件的码。
          ? '<button class="sm ghost" data-act="Warehouse.openAssetCodes" data-args="' +
            escAttr(JSON.stringify([x.material_id, x.warehouse_id])) + '">实物码</button> '
          : '') +
        '<button class="sm ghost" data-act="Warehouse.openMoves" data-args="' +
        escAttr(JSON.stringify([x.warehouse_id, x.material_id])) + '">流水</button></td>' +
      '</tr>';
    }).join('') || '<tr><td colspan="11" class="muted">暂无库存记录</td></tr>';

    main.innerHTML =
      stockSwitchHtml() +
      (cards.length ? '<div class="grid cols-3 u-mb12">' + cards.map(c =>
        '<div class="card u-p12"><div class="muted u-fs12">' + esc(c[0]) + '</div>' +
        '<div class="u-fs16 fw600">' + esc(String(c[1])) + '</div>' +
        '<div class="muted u-fs11">' + esc(c[2]) + '</div></div>').join('') + '</div>' : '') +
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="wh_f_wh" class="u-w200">' + '<option value="">全部仓库</option>' + whOpts(S.whId, false) + '</select>' +
      '<input id="wh_f_q" class="u-w220" placeholder="物料编码 / 名称 / 规格" value="' + escAttr(S.stockQ) + '">' +
      '<label class="d-flex u-g6 u-aic wsnp"><input type="checkbox" class="libtag-ck u-wauto" id="wh_f_nz"' + (S.onlyNonzero ? ' checked' : '') + '> 仅看有库存</label>' +
      '<button class="sm primary" data-act="Warehouse.applyStockFilter">查询</button>' +
      '<button class="sm ghost" data-act="Warehouse.openCustomerSummary">客户交付</button>' +
      '<button class="sm ghost" data-act="Warehouse.openSupplierSummary">供应商采购量</button>' +
      '<button class="sm ghost" data-act="Warehouse.openReconcile">账实对账</button>' +
      '<button class="sm ghost" data-act="Warehouse.exportStock">导出 Excel</button>' +
      // C1：期初导入是过账级动作，按钮按 warehouse:post 控制（后端端点同步提升为 _POST）
      (canPost() ? '<button class="sm ghost" data-act="Warehouse.openStockImport">期初导入</button>' : '') +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>仓库</th><th>库位</th><th>物料编码</th><th>名称/规格</th><th class="u-tar">可用量</th><th class="u-tar">待检量</th><th class="u-tar">单位</th>' +
      '<th class="u-tar">加权单价</th><th class="u-tar">金额</th><th>口径</th><th>更新时间</th><th>操作</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_stock_pager"></div>' +
      '<div class="muted u-para u-fs11">库存只由「过账」动作变动；每笔变动均可在「流水」中逐条追溯。' +
      '清仓（数量归零）的行不会删除，取消「仅看有库存」即可看到。' +
      '<br><b>口径</b>：「个别计价」的金额来自实物台账（一物一码逐件成本）；「移动加权」按批次均价。' +
      '两者金额<b>不可相加后比较</b>（口径不同），报表需分列看。' +
      '<br><b>待检量</b>（数量物料）：客户退回处置选「待检」的实物 —— 已在我方仓、检验放行前<b>不计入可用量</b>，' +
      '不能出库 / 调拨 / 组装 / 预留；在行内点「检验放行」按数量转入可用库存（成本按待检均价结转）。' +
      '待检量不进入盘点账面（检验放行后才计入可用并参与盘点）。' +
      '<br><b>非自有仓</b>：「客户仓」是客户处的货（货权已转移，不是我方可用库存）；' +
      '「供应商仓」是<b>我方的采购发出量台账</b>——余额为<b>负数属正常</b>（表示累计已发出），' +
      '页面按绝对值显示，既不表示欠货，也不表示可继续出库。' +
      '手工入库/出库单只能操作自有仓（非自有仓由移交/到货/退回等业务单据驱动）。</div>';

    // 服务端分页（既有机制）：总数取 X-Total-Count，不再写死 500 截断
    if (global.Pager) Pager.render($('#wh_stock_pager'), {
      page: S.stockPage, pageSize: S.stockPs, total: S.stockTotal,
      storageKey: 'warehouse_stock',
      onChange: function (v) { S.stockPage = v.page; S.stockPs = v.pageSize; renderStock(); },
    });
  }

  /** 库存 tab 的二级切换（不是新 tab —— 可配套是库存的派生视角，跟着仓库筛选走）。 */
  function stockSwitchHtml() {
    const btn = (v, label) => '<button class="sm ' + (S.stockView === v ? 'primary' : 'ghost') +
      '" data-act="Warehouse.setStockView" data-args="[&quot;' + v + '&quot;]">' + label + '</button>';
    return '<div class="d-flex u-g8 u-aic u-mb10">' + btn('overview', '库存总览') +
      btn('kits', '可配套') +
      '<span class="muted u-fs11">可配套按 BOM 递归计算，含中间层尚可加工的数量，非当前立即可组装的套数；实际组装须在「组装/拆解」中逐层产出。</span></div>';
  }

  function setStockView(v) {
    S.stockView = v === 'kits' ? 'kits' : 'overview';
    renderStock();
  }

  function kitsWhId() {
    // 默认跟随库存页的仓库筛选；没选则取第一个启用的我方仓
    if (S.kitsWh) return S.kitsWh;
    if (S.whId) { S.kitsWh = String(S.whId); return S.kitsWh; }
    const w = (S.whs || []).find(x => x.is_active && (x.owner_type || 'self') === 'self');
    S.kitsWh = w ? String(w.id) : '';
    return S.kitsWh;
  }

  async function loadKits() {
    const wid = kitsWhId();
    if (!wid) { S.kits = []; return; }
    const p = new URLSearchParams({ warehouse_id: wid });
    if (S.kitsQ.trim()) p.set('q', S.kitsQ.trim());
    S.kits = await apiAll('/warehouse/kits?' + p.toString());
  }

  /** 可配套视图：成品编码 / 名称 / 可配套数 / 卡点物料（含路径）/ 展开看树。 */
  async function renderKits() {
    const main = document.getElementById('wh_main');
    try { await loadKits(); }
    catch (e) {
      main.innerHTML = stockSwitchHtml() + '<div class="muted u-p16">可配套数加载失败：' + esc(e.message) + '</div>';
      return;
    }
    const selfWhs = (S.whs || []).filter(w => w.is_active && (w.owner_type || 'self') === 'self');
    const wid = kitsWhId();
    const head = stockSwitchHtml() +
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="wh_k_wh" class="u-w220">' +
      selfWhs.map(w => '<option value="' + w.id + '"' + (String(w.id) === String(wid) ? ' selected' : '') + '>' +
        esc(w.code + ' · ' + w.name) + '</option>').join('') + '</select>' +
      '<input id="wh_k_q" class="u-w220" placeholder="成品编码 / 名称 / 规格" value="' + escAttr(S.kitsQ) + '">' +
      '<label class="d-flex u-g6 u-aic wsnp"><input type="checkbox" class="libtag-ck u-wauto" id="wh_k_nz"' +
        (S.kitsNonzero ? ' checked' : '') + '> 仅看可配套 > 0</label>' +
      '<button class="sm primary" data-act="Warehouse.applyKitsFilter">查询</button>' +
      '</div>';

    if (!selfWhs.length) {
      main.innerHTML = head + '<div class="muted u-p16">暂无启用的我方仓；可配套数只统计我方仓。</div>';
      return;
    }

    // 🔴 2026-12-10（使用者：换个仓之后满屏 0，「按仓库筛选好像没生效」）：
    //   可配套**列的是「有 BOM 的物料」全集**，换到没库存的仓时每行都是 0 —— 数据是对的，
    //   但看起来像筛选失效。默认只显示「可配套 > 0」的行（与库存总览「仅看有库存」同一套语义），
    //   取消勾选才看全量。过滤放在**分页之前**，否则页码和总数会对不上。
    const shown = S.kitsNonzero ? S.kits.filter(x => Math.floor(Number(x.available_qty) || 0) > 0) : S.kits;

    // 客户端分页：可配套数是派生结果（成品数量 = 有 BOM 的物料数），一次性算完再翻页
    if (global.Pager) S.kitsPage = Pager.clampPage(S.kitsPage, shown.length, S.kitsPs);
    const pageRows = global.Pager ? Pager.slice(shown, S.kitsPage, S.kitsPs) : shown;

    const rows = pageRows.map(x => {
      const open = !!S.kitsOpen[x.product_material_id];
      const avail = Number(x.available_qty) || 0;
      const bn = x.bottleneck || {};
      const bnHtml = bn.material_name
        ? esc(bn.material_name) + ' <span class="muted u-fs11">（库存 ' + qn(bn.stock_qty) +
          ' / 每套需 ' + qn(bn.qty_per) + '）</span><div class="muted u-fs11">' + esc(bn.path || '') + '</div>'
        : '—';
      return '<tr>' +
        '<td>' + esc(x.material_code || '') + '</td>' +
        '<td>' + esc(x.material_name || '') + '</td>' +
        '<td class="u-tar" title="精确值 ' + escAttr(String(avail)) + '">' + qn(Math.floor(avail)) + '</td>' +
        '<td>' + bnHtml + '</td>' +
        '<td><button class="sm ghost" data-act="Warehouse.toggleKitTree" data-args="' +
        escAttr(JSON.stringify([x.product_material_id])) + '">' + (open ? '收起' : '展开看树') + '</button></td>' +
        '</tr>' +
        (open ? '<tr><td colspan="5"><div id="kit_tree_' + x.product_material_id + '" class="u-py6"></div></td></tr>' : '');
    }).join('') || ('<tr><td colspan="5" class="muted">' +
        (S.kits.length
          ? '本仓这 ' + S.kits.length + ' 个套装<b>都配不出 1 套</b>（零件库存不够）：取消「仅看可配套 &gt; 0」可看它们各自卡在哪颗料。'
          : '暂无套装成品（请先在物资档案维护「套装组成」）') + '</td></tr>');

    main.innerHTML = head +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>成品编码</th><th>名称</th><th class="u-tar">可配套数</th><th>卡点物料（含路径）</th><th>展开</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_kits_pager"></div>' +
      '<div class="muted u-para u-fs11">可配套数按 4 位向下取整（3.9 套只显示 3 套），不做跨产品分配；' +
      '同组件被多个成品共用时，各成品的可配套数独立计算，合计可能大于实际。</div>';

    if (global.Pager) Pager.render($('#wh_kits_pager'), {
      page: S.kitsPage, pageSize: S.kitsPs, total: shown.length,
      storageKey: 'warehouse_kits',
      onChange: function (v) { S.kitsPage = v.page; S.kitsPs = v.pageSize; renderKits(); },
    });

    // 展开的树：行 HTML 落到 `#kit_tree_*`，缩进走 data-lvl + Tree.rowsInto（唯一范式）
    pageRows.forEach(x => {
      if (!S.kitsOpen[x.product_material_id]) return;
      const box = $('#kit_tree_' + x.product_material_id);
      if (box) Tree.rowsInto(box, kitTreeRows(x));
    });
  }

  /** 可配套的展开树（唯一生产者：data-lvl 由 Tree.rowsInto 落成 padding-left）。 */
  function kitTreeRows(row) {
    const tree = row.tree || [];
    if (!tree.length) return '<div class="muted u-fs12">无子件</div>';
    return tree.map(n => '<div class="libtag-row" data-lvl="' + n.depth + '">' +
      '<span class="u-fs12">' + esc(n.material_code || '') + ' · ' + esc(n.material_name || '') + '</span>' +
      '<span class="muted u-fs12 u-ml8">相对父件 ' + qn(n.qty_per) + ' / 相对成品 ' + qn(n.qty_total) +
      ' / 库存 ' + qn(n.stock_qty) + ' / 自身可供 ' + qn(n.available_by_this) + '</span>' +
      '</div>').join('');
  }

  function toggleKitTree(pid) {
    S.kitsOpen[pid] = !S.kitsOpen[pid];
    renderKits();
  }

  async function applyKitsFilter() {
    S.kitsWh = $('#wh_k_wh').value;
    S.kitsQ = $('#wh_k_q').value;
    S.kitsNonzero = !!($('#wh_k_nz') || {}).checked;
    S.kitsPage = 1;
    await renderKits();
  }

  // ============================== 待检量台账 / 检验放行（2026-12-28 走查 M-15） ==============================
  function _pendingRow(warehouseId, materialId) {
    return (S.stock || []).find(x => Number(x.warehouse_id) === Number(warehouseId) &&
      Number(x.material_id) === Number(materialId)) || null;
  }
  async function openPendingRelease(warehouseId, materialId) {
    const row = _pendingRow(warehouseId, materialId);
    if (!row) return toast('库存行不存在或已刷新，请重新载入');
    const canRel = canWrite() && canPost();
    const pend = Number(row.pending_qty) || 0;
    const pendAmt = Number(row.pending_amount) || 0;
    let logs = [];
    try {
      logs = await api('/warehouse/stock/pending/logs?warehouse_id=' + warehouseId +
        '&material_id=' + materialId + '&limit=50');
    } catch (e) { logs = []; }
    const logRows = (logs || []).map(x => '<tr>' +
      '<td class="muted u-fs11">' + dts(x.occurred_at) + '</td>' +
      '<td>' + esc(x.biz_label || x.biz_type) + '</td>' +
      '<td class="u-tar ' + (Number(x.qty_delta) < 0 ? 'u-cbad' : 'c-ok') + '">' +
        (Number(x.qty_delta) > 0 ? '+' : '') + qn(x.qty_delta) + '</td>' +
      '<td class="u-tar">' + qm(x.amount_delta) + '</td>' +
      '<td class="u-tar">' + qn(x.balance_qty) + '</td>' +
      '<td class="u-tar">' + qm(x.balance_amount) + '</td>' +
      '<td>' + esc(x.doc_no || '—') + '</td>' +
      '<td class="muted u-fs11">' + esc(x.remark || '') + '</td>' +
      '</tr>').join('') || '<tr><td colspan="8" class="muted">暂无待检流水</td></tr>';
    const formHtml = canRel
      ? '<div class="d-flex u-g10 u-aic u-fww u-mt12">' +
        '<label class="u-fs12">放行数量</label>' +
        '<input id="pr_qty" class="u-w120" type="number" min="0.0001" step="0.0001" value="' + escAttr(String(pend)) + '">' +
        '<label class="u-fs12">备注</label>' +
        '<input id="pr_remark" class="u-w320" maxlength="200" placeholder="选填，如：检验合格 / 检验单号">' +
        '<button class="sm primary" data-act="Warehouse.submitPendingRelease" data-args="' +
          escAttr(JSON.stringify([warehouseId, materialId])) + '">检验放行</button>' +
        '<span class="muted u-fs12">放行后计入可用库存（按待检均价结转成本）</span></div>'
      : '<div class="muted u-fs12 u-mt12">只读：检验放行需要仓库制单（warehouse:write）与仓库过账（warehouse:post）权限。</div>';
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>待检量 · ' + esc(row.material_code + ' ' + row.material_name) + '</b>' +
      '<span class="muted u-fs12">' + esc(row.warehouse_name) + '</span><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="u-mb8">待检量：<b>' + qn(pend) + '</b> ' + esc(row.unit || '') +
        '<span class="muted u-fs12">（待检金额 ' + qm(pendAmt) + '；可用量 ' + qn(row.qty) +
        '，待检不计入可用，不能出库/调拨/组装）</span></div>' +
      formHtml +
      '<div class="fw600 u-mt12 u-mb6">待检台账流水</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>时间</th><th>业务</th><th class="u-tar">待检数量</th><th class="u-tar">待检金额</th>' +
      '<th class="u-tar">待检结存数量</th><th class="u-tar">待检结存金额</th><th>单据</th><th>备注</th>' +
      '</tr></thead><tbody>' + logRows + '</tbody></table></div>', '980px');
  }
  async function submitPendingRelease(warehouseId, materialId) {
    if (!canWrite() || !canPost()) return toast('检验放行需要仓库制单（warehouse:write）与仓库过账（warehouse:post）权限');
    const el = $('#pr_qty');
    const qty = Number(el ? el.value : NaN);
    if (!(qty > 0)) return toast('放行数量必须大于 0');
    const row = _pendingRow(warehouseId, materialId);
    const pend = row ? (Number(row.pending_qty) || 0) : 0;
    if (!row || pend <= 0) return toast('当前没有待检量可放行，请刷新后重试');
    if (qty > pend + 1e-9) return toast('放行数量不能超过待检量 ' + qn(pend));
    const ok = await confirmOverlay('确认将「' + row.material_code + ' ' + row.material_name + '」的待检量 ' +
      qn(qty) + ' 检验放行？\n放行后计入可用库存（可出库/调拨/组装），并写入待检台账与库存流水。');
    if (!ok) return;
    const remark = (($('#pr_remark') || {}).value || '').trim() || null;
    try {
      const r = await api('/warehouse/stock/pending/release', {
        method: 'POST',
        body: JSON.stringify({ warehouse_id: warehouseId, material_id: materialId, qty: qty, remark: remark }),
      });
      toast('已检验放行 ' + qn(r.released_qty) + '，转入可用库存', true);
      closeModal();
      await renderStock();
    } catch (e) { toast('放行失败：' + ((e && e.message) || e)); }
  }

  async function applyStockFilter() {
    S.whId = $('#wh_f_wh').value;
    S.stockQ = $('#wh_f_q').value;
    S.onlyNonzero = $('#wh_f_nz').checked;
    // 可配套是库存的派生视角 ⇒ 跟着库存的仓库筛选走。
    // 🔴 之前 `kitsWhId()` 是「S.kitsWh 有值就永远优先」，进过一次可配套就再也不跟库存筛选，
    //    表现为「在库存总览换了仓，切到可配套还是老仓」。
    S.kitsWh = S.whId;
    S.stockPage = 1;   // 换筛选条件必须回第一页，否则会停在空页
    await renderStock();
  }

  /** 库存总览导出（R-0260）：与屏幕上的筛选条件**同一套**参数。 */
  function stockParams() {
    const p = new URLSearchParams();
    if (S.whId) p.set('warehouse_id', S.whId);
    if (S.stockQ.trim()) p.set('q', S.stockQ.trim());
    p.set('only_nonzero', S.onlyNonzero ? 'true' : 'false');
    return p;
  }
  function exportStock() {
    exportXlsx('/warehouse/stock/export?' + stockParams().toString(), '库存总览.xlsx');
  }

  /** 期初库存导入（R-0260）：模板 → 上传 → 逐行结果（未匹配清单单独列）。
   *  C1：入口按 warehouse:post 收口，杜绝绕过按钮直接触发 data-act。 */
  function openStockImport() {
    if (!canPost()) { toast('你没有期初导入权限（warehouse:post）'); return; }
    openModal('<div class="sec-title">期初库存导入（Excel）</div>' +
      '<div class="muted u-fs12 u-mv6-10">模板列：<b>仓库编码</b>、仓库名称、<b>库位编码</b>、' +
      '<b>物资编码</b>、<b>数量</b>、金额、备注。<b>数量填的是目标结存数，不是增量</b> —— ' +
      '重复导入同一份表不会叠加（差额为 0 就不写流水）。' +
      '仓库/物资都必须按<b>编码精确匹配</b>（不做名称模糊匹配：期初建账错配比不导更危险）；' +
      '启用了库位管理的仓库必须填库位编码。金额留空按 0 计，会让加权单价被拉低，建议填成本金额。</div>' +
      '<div class="d-flex u-row-mb u-mb10var">' +
      '<button class="sm" data-act="Common.exportXlsx" ' +
        'data-args="[&quot;/warehouse/stock/import-template&quot;, &quot;期初库存导入模板.xlsx&quot;]">下载导入模板</button>' +
      '<span class="muted u-fs12">（模板里附带「仓库清单 / 物资清单」两张参考表，不用去猜编码）</span></div>' +
      '<input type="file" id="stk_imp_file" accept=".xlsx">' +
      '<div class="u-mt12 u-row u-df">' +
      '<button class="sm primary" data-act="Warehouse.doStockImport">开始导入</button>' +
      '<button class="ghost sm" data-act="Common.closeModal">取消</button></div>' +
      '<div id="stk_imp_msg" class="err"></div>', '760px');
  }

  async function doStockImport() {
    // C1：data-act 可被直接触发，不能只靠按钮隐藏 —— 提交入口同样按 warehouse:post 收口。
    if (!canPost()) { const m = $('#stk_imp_msg'); if (m) m.textContent = '你没有期初导入权限（warehouse:post）'; return; }
    const f = $('#stk_imp_file') && $('#stk_imp_file').files[0];
    const msg = $('#stk_imp_msg');
    if (!f) { if (msg) msg.textContent = '请先选择 Excel 文件'; return; }
    // 二次确认摘要：前端零构建、无 xlsx 解析库 ⇒ 待导入行数 / 涉及仓 / 净增减量额
    // 无法在提交前算出，逐项列出并标明由导入结果页给出；至少给出文件名与文件规模。
    const kb = f.size ? (f.size / 1024).toFixed(1) + ' KB' : '未知大小';
    const summary = '期初库存导入会把目标结存数直接写入任意仓任意物料的数量与金额（过账级动作，需 warehouse:post）：' +
      '文件：' + f.name + '（' + kb + '）；' +
      '待导入行数：前端不解析 Excel，提交前无法预计算，导入结果页会列出「写入流水 / 无变化 / 未匹配或失败」行数；' +
      '涉及的仓：同上，结果页按仓库编码逐行给出；' +
      '净增减数量与金额：期初导入是「目标结存数覆盖写」，差额流水由服务端计算，结果页给出写入流水数。' +
      '请核对模板列与编码精确匹配后再继续，确认导入？';
    if (!await confirmOverlay(summary)) return;
    if (msg) msg.textContent = '导入中…';
    let res;
    try { res = await apiFile('/warehouse/stock/import', f, 'file'); }
    catch (e) { if (msg) msg.textContent = '导入失败：' + e.message; return; }
    renderStockImportReport(res);
  }

  function renderStockImportReport(r) {
    const bad = [].concat(
      (r.unmatched || []).map(x => ({ ...x, kind: '未匹配' })),
      (r.failed || []).map(x => ({ ...x, kind: '失败' })),
    );
    const rows = bad.map(x => '<tr><td>' + esc(x.row) + '</td>' +
      '<td><span class="pill ' + (x.kind === '未匹配' ? 'warn' : 'bad') + '">' + esc(x.kind) + '</span></td>' +
      '<td>' + esc(x.warehouse_code || '') + '</td>' +
      '<td>' + esc(x.material_code || '') + '</td>' +
      '<td class="muted u-fs12">' + esc(x.reason || '') + '</td></tr>').join('') ||
      '<tr><td colspan="5" class="muted">没有未匹配或失败的行</td></tr>';
    openModal('<div class="sec-title">期初导入结果</div>' +
      '<div class="grid cols-3 u-mb12">' +
      [['写入流水', r.created], ['无变化（跳过）', r.unchanged],
       ['未匹配 / 失败', (r.unmatched_count || 0) + (r.failed_count || 0)]].map(c =>
        '<div class="card u-p12"><div class="muted u-fs12">' + esc(c[0]) + '</div>' +
        '<div class="u-fs16 fw600">' + esc(String(c[1])) + '</div></div>').join('') +
      '</div>' +
      '<div class="muted u-fs12 u-mb6">「无变化」= 该行目标数与当前结存一致，<b>不会</b>重复写流水（幂等）。</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>Excel 行号</th><th>类型</th><th>仓库编码</th><th>物资编码</th><th>原因</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div class="u-mt12 d-flex u-jcfe u-g8">' +
      '<button class="ghost sm" data-act="Common.closeModal">关闭</button>' +
      '<button class="sm primary" data-act="Warehouse.afterStockImport">查看库存</button></div>', '860px');
  }

  async function afterStockImport() {
    closeModal();
    S.stockPage = 1;
    await renderStock();
  }

  /**
   * 客户交付统计：现存 = 该客户名下所有客户仓的余额；累计交付 = 已过账出库
   * （客户仓出库 + 自有仓直发该客户）。
   *
   * 为什么要单列这个入口：客户仓是非自有仓，**不进我方库存**，所以库存总览里看不到它；
   * 但业务上必须能回答「客户那儿还有多少、历史上给了多少」。
   */
  async function openSupplierSummary() {
    let ss = [];
    try { ss = await api('/warehouse/options/suppliers'); }
    catch (e) { toast('供应商列表加载失败：' + (e && e.message || e)); return; }
    openModal('<div class="sec-title">供应商采购量</div>' +
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="ss_sup" class="u-w320"><option value="">— 请选择供应商 —</option>' +
      (ss || []).map(x => '<option value="' + x.id + '">' + esc(x.code || '') + ' ' + esc(x.name) + '</option>').join('') +
      '</select>' +
      '<button class="sm primary" data-act="Warehouse.loadSupplierSummary">查询</button>' +
      // R-0297 D10：必须说明「含非合同采购」—— 余额是混合池（合同采购与独立采购混在一行），
      //   按来源拆分需要批次台账，代价远大于收益（方案 §13 明确不做）。
      '<span class="muted u-fs12">采购量 = 供应商仓负余额的绝对值，<b>含非合同采购</b>' +
      '（余额是混合池，无法按合同拆分）</span></div>' +
      '<div id="ss_body" class="muted">选择供应商后点「查询」</div>', '980px');
  }

  let _ssData = null;   // 供应商采购量：最近一次查询结果（翻页只重渲染）

  async function loadSupplierSummary() {
    const sid = Number((document.getElementById('ss_sup') || {}).value || 0);
    if (!sid) { toast('请选择供应商'); return; }
    const box = document.getElementById('ss_body');
    box.className = 'muted'; box.textContent = '查询中…';
    let d;
    try { d = await api('/warehouse/supplier-summary?supplier_id=' + sid); }
    catch (e) { box.textContent = '查询失败：' + (e && e.message || e); return; }
    _ssData = d;
    S.ssPage = 1;
    renderSupplierBody();
  }

  function renderSupplierBody() {
    const d = _ssData;
    const box = document.getElementById('ss_body');
    if (!d || !box) return;
    const all = d.rows || [];
    const page = Pager.clampPage(S.ssPage, all.length, S.ssPs);
    S.ssPage = page;

    const whs = (d.warehouses || []).map(w =>
      '<tr><td>' + esc(w.warehouse_name) + (w.is_virtual ? ' <span class="pill">虚拟仓</span>' : '') +
      (w.is_default ? ' <span class="pill ok">默认</span>' : '') + '</td>' +
      '<td class="u-tar">' + w.sku_count + '</td>' +
      '<td class="u-tar">' + qn(w.purchase_qty) + '</td>' +
      '<td class="u-tar">' + qm(w.purchase_amount) + '</td></tr>').join('') ||
      '<tr><td colspan="4" class="muted">该供应商还没有仓</td></tr>';
    const rows = Pager.slice(all, page, S.ssPs).map(r =>
      '<tr><td>' + esc(r.material_code || '') + '</td><td>' + esc(r.material_name || '') + '</td>' +
      '<td>' + esc(r.unit || '') + '</td>' +
      '<td class="u-tar">' + qn(r.purchase_qty) + '</td>' +
      '<td class="u-tar">' + qm(r.purchase_amount) + '</td></tr>').join('') ||
      '<tr><td colspan="5" class="muted">暂无采购记录</td></tr>';

    box.className = '';
    box.innerHTML = '<div class="grid cols-2 u-mb10">' +
      '<div class="card u-p12"><div class="muted u-fs12">采购量合计</div><div class="u-fs16 fw600">' + qn(d.purchase_qty) + '</div></div>' +
      '<div class="card u-p12"><div class="muted u-fs12">采购金额合计</div><div class="u-fs16 fw600">' + qm(d.purchase_amount) + '</div></div></div>' +
      '<div class="sec-title u-fs13">按仓</div><div class="tbl-scroll"><table class="tbl"><thead><tr><th>仓库</th><th class="u-tar">物料数</th><th class="u-tar">采购量</th><th class="u-tar">采购金额</th></tr></thead><tbody>' + whs + '</tbody></table></div>' +
      '<div class="sec-title u-fs13 u-mt12">按物料</div><div class="tbl-scroll"><table class="tbl"><thead><tr><th>编码</th><th>名称</th><th>单位</th><th class="u-tar">采购量</th><th class="u-tar">采购金额</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="ss_rows_pager"></div>';

    if (global.Pager) Pager.render($('#ss_rows_pager'), {
      page: page, pageSize: S.ssPs, total: all.length,
      storageKey: 'warehouse_supplier_summary',
      onChange: function (v) { S.ssPage = v.page; S.ssPs = v.pageSize; renderSupplierBody(); },
    });
  }

  async function openCustomerSummary() {
    let cs = [];
    try { cs = await api('/warehouse/options/customers'); }
    catch (e) { toast('客户列表加载失败：' + (e && e.message || e)); return; }
    openModal('<div class="sec-title">客户交付统计</div>' +
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="cs_cust" class="u-w320"><option value="">— 请选择客户 —</option>' +
      (cs || []).map(c => '<option value="' + c.id + '">' + esc(c.code || '') + ' ' + esc(c.name) + '</option>').join('') +
      '</select>' +
      '<button class="sm primary" data-act="Warehouse.loadCustomerSummary">查询</button>' +
      '<span class="muted u-fs12">留存 = 客户仓余额；交付 = 已过账出库</span></div>' +
      '<div id="cs_body" class="muted">选择客户后点「查询」</div>', '980px');
  }

  let _csData = null;   // 客户交付：最近一次查询结果（翻页只重渲染，不重复请求）

  async function loadCustomerSummary() {
    const cid = Number((document.getElementById('cs_cust') || {}).value || 0);
    if (!cid) { toast('请选择客户'); return; }
    const box = document.getElementById('cs_body');
    box.className = 'muted';
    box.textContent = '查询中…';
    let d;
    try { d = await api('/warehouse/customer-summary?customer_id=' + cid); }
    catch (e) { box.textContent = '查询失败：' + (e && e.message || e); return; }
    _csData = d;
    S.csPage = 1;          // 换客户必须回第一页，否则可能停在空页
    renderCustomerBody();
  }

  function renderCustomerBody() {
    const d = _csData;
    const box = document.getElementById('cs_body');
    if (!d || !box) return;
    const all = d.rows || [];
    const page = Pager.clampPage(S.csPage, all.length, S.csPs);
    S.csPage = page;

    const cards = [
      ['客户处现存数量', qn(d.on_hand_qty)],
      ['客户处现存金额', qm(d.on_hand_amount)],
      ['累计交付数量', qn(d.delivered_qty)],
      ['累计交付金额', qm(d.delivered_amount)],
    ];
    const whs = (d.warehouses || []).map(w =>
      '<tr><td>' + esc(w.warehouse_name) + (w.is_default ? ' <span class="pill ok">默认</span>' : '') + '</td>' +
      '<td class="u-tar">' + w.sku_count + '</td>' +
      '<td class="u-tar">' + qn(w.on_hand_qty) + '</td>' +
      '<td class="u-tar">' + qm(w.on_hand_amount) + '</td></tr>').join('') ||
      '<tr><td colspan="4" class="muted">该客户还没有客户仓（可在「仓库设置」新建，所有者选客户）</td></tr>';
    const rows = Pager.slice(all, page, S.csPs).map(r =>
      '<tr><td>' + esc(r.material_code || '') + '</td><td>' + esc(r.material_name || '') + '</td>' +
      '<td>' + esc(r.unit || '') + '</td>' +
      '<td class="u-tar">' + qn(r.on_hand_qty) + '</td>' +
      '<td class="u-tar">' + qm(r.on_hand_amount) + '</td>' +
      '<td class="u-tar">' + qn(r.delivered_qty) + '</td>' +
      '<td class="u-tar">' + qm(r.delivered_amount) + '</td></tr>').join('') ||
      '<tr><td colspan="7" class="muted">暂无数据</td></tr>';

    box.className = '';
    box.innerHTML =
      '<div class="grid cols-4 u-mb12">' + cards.map(c =>
        '<div class="card u-p12"><div class="muted u-fs12">' + esc(c[0]) + '</div>' +
        '<div class="u-fs16 fw600">' + esc(String(c[1])) + '</div></div>').join('') + '</div>' +
      '<div class="fw600 u-mb6">各客户仓现存</div>' +
      '<div class="tbl-scroll u-mb12"><table class="tbl"><thead><tr>' +
      '<th>客户仓</th><th>SKU</th><th>数量</th><th>金额</th></tr></thead><tbody>' + whs + '</tbody></table></div>' +
      '<div class="fw600 u-mb6">按物资（现存 / 累计交付）</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>物料编码</th><th>名称</th><th>单位</th><th>现存数量</th><th>现存金额</th>' +
      '<th>交付数量</th><th>交付金额</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="cs_rows_pager"></div>';

    if (global.Pager) Pager.render($('#cs_rows_pager'), {
      page: page, pageSize: S.csPs, total: all.length,
      storageKey: 'warehouse_customer_summary',
      onChange: function (v) { S.csPage = v.page; S.csPs = v.pageSize; renderCustomerBody(); },
    });
  }

  async function openMoves(warehouseId, materialId) {
    const p = new URLSearchParams({ warehouse_id: warehouseId });
    if (materialId) p.set('material_id', materialId);
    let rows = [], total = 0;
    try {
      // F4-07：用 apiPage 取总数，超出一页给出明确说明（不再把 200 条当全部）
      const pg = await apiPage('/warehouse/stock/moves?' + p.toString(), { limit: 200, offset: 0 });
      rows = pg.rows || []; total = pg.total || rows.length;
    }
    catch (e) { return toast('流水加载失败：' + e.message); }
    const tr = rows.map(x => '<tr>' +
      '<td class="muted u-fs11">' + dts(x.occurred_at) + '</td>' +
      '<td>' + esc(x.material_code + ' ' + x.material_name) + '</td>' +
      '<td>' + esc(x.biz_label || x.biz_type) + '</td>' +
      '<td class="u-tar ' + (Number(x.qty_delta) < 0 ? 'c-red' : 'c-green') + '">' +
        (Number(x.qty_delta) > 0 ? '+' : '') + qn(x.qty_delta) + '</td>' +
      '<td class="u-tar">' + qm(x.amount_delta) + '</td>' +
      '<td class="u-tar">' + qm(x.balance_amount) + '</td>' +
      '<td class="muted">' + esc(x.doc_no || x.source_no || '—') + '</td>' +
      '</tr>').join('') || '<tr><td colspan="7" class="muted">暂无流水</td></tr>';
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>库存流水</b>' +
      '<span class="muted u-fs12">' + esc(whName(warehouseId)) + '</span><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>时间</th><th>物料</th><th>业务</th><th class="u-tar">数量</th><th class="u-tar">金额</th><th class="u-tar">结存金额</th><th>单据</th>' +
      '</tr></thead><tbody>' + tr + '</tbody></table></div>' +
      (total > rows.length
        ? '<div class="muted u-fs12 u-mt6">共 ' + total + ' 条，此处仅显示最近 ' + rows.length + ' 条；更早流水请到「库存流水」页签按条件筛选/分页查看。</div>'
        : '') , '980px');
  }

  // ============================== 库存流水（R-0262） ==============================
  // 独立页签：跨物料 / 按期间 / 按单号查流水。原来是「库存行末的流水按钮」，
  // 只能单物料逐个点开，审计与月度核对没法一次看全。
  function mvParams() {
    const p = new URLSearchParams();
    if (S.mvWh) p.set('warehouse_id', S.mvWh);
    if (S.mvQ.trim()) p.set('q', S.mvQ.trim());
    if (S.mvBiz) p.set('biz_type', S.mvBiz);
    if (S.mvDocNo.trim()) p.set('doc_no', S.mvDocNo.trim());
    if (S.mvFrom) p.set('date_from', S.mvFrom);
    if (S.mvTo) p.set('date_to', S.mvTo);
    if (S.mvExt) p.set('include_external', 'true');
    return p;
  }

  async function loadMoves() {
    const qs = mvParams().toString();
    const page = await apiPage('/warehouse/stock/moves' + (qs ? '?' + qs : ''), {
      limit: S.mvPs, offset: Pager.offset(S.mvPage, S.mvPs),
    });
    const last = Pager.pages(page.total, S.mvPs);
    if (S.mvPage > last) { S.mvPage = last; return loadMoves(); }
    S.moveRows = page.rows; S.mvTotal = page.total;
  }

  /** 流水 → 来源单据（能跳的就给按钮；期初导入等没有单据的显示「—」）。 */
  function moveDocCell(x) {
    const t = x.doc_type, id = x.doc_id, no = x.doc_no || x.source_no;
    if (!no) return '<span class="muted">—</span>';
    const act = { inbound: 'Warehouse.openInboundDetail', outbound: 'Warehouse.openOutboundDetail',
                  transfer: 'Warehouse.openTransferDetail', movement: 'Warehouse.openTransferDetail',
                  stocktake: 'Warehouse.openStocktakeDetail' }[t];
    // `doc_type=movement` 的 doc_id 也是 wh_transfer_orders.id（移动单就是升级后的调拨单）
    if (!act || !id) return esc(no);
    return '<button class="sm ghost" data-act="' + act + '" data-args="' +
      escAttr(JSON.stringify([id])) + '">' + esc(no) + '</button>';
  }

  async function renderMoves() {
    const main = document.getElementById('wh_main');
    try { await loadMoves(); }
    catch (e) {
      main.innerHTML = '<div class="muted u-p16">库存流水加载失败：' + esc(e.message) + '</div>';
      return;
    }
    const rows = (S.moveRows || []).map(x => '<tr>' +
      '<td class="muted u-fs11">' + dts(x.occurred_at) + '</td>' +
      '<td>' + esc(x.warehouse_name || '') + '</td>' +
      '<td>' + esc(x.location_code || '—') + '</td>' +
      '<td>' + esc(x.material_code) + '</td>' +
      '<td>' + esc(x.material_name) + '</td>' +
      '<td>' + esc(x.biz_label || x.biz_type) + '</td>' +
      '<td class="u-tar ' + (Number(x.qty_delta) < 0 ? 'c-red' : 'c-green') + '">' +
        (Number(x.qty_delta) > 0 ? '+' : '') + qn(x.qty_delta) + '</td>' +
      '<td class="u-tar">' + qm(x.amount_delta) + '</td>' +
      '<td class="u-tar">' + qn(x.balance_qty) + '</td>' +
      '<td class="u-tar">' + qm(x.balance_amount) + '</td>' +
      '<td>' + moveDocCell(x) + '</td>' +
      '<td class="muted">' + esc(x.operator_name || '—') + '</td>' +
      '<td class="muted u-fs11">' + esc(x.remark || '') + '</td>' +
      '</tr>').join('') ||
      '<tr><td colspan="13" class="muted">没有符合条件的流水</td></tr>';

    main.innerHTML =
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="mv_wh" class="u-w200"><option value="">全部仓库</option>' + whOpts(S.mvWh, false) + '</select>' +
      '<input id="mv_q" class="u-w160" placeholder="物料编码 / 名称 / 规格" value="' + escAttr(S.mvQ) + '">' +
      '<select id="mv_biz" class="u-w120">' + metaOpts('move_biz_types', S.mvBiz, true) + '</select>' +
      '<input id="mv_doc" class="u-w160" placeholder="单据号" value="' + escAttr(S.mvDocNo) + '">' +
      // 掩码日期框的外层 `.u-datewrap` 是 width:100% ⇒ 必须由**外层 span** 定宽（flex 项会被 blockify）
      '<span class="u-w160">' + Common.dateInputHtml({ id: 'mv_from', value: S.mvFrom }) + '</span>' +
      '<span class="muted">至</span>' +
      '<span class="u-w160">' + Common.dateInputHtml({ id: 'mv_to', value: S.mvTo }) + '</span>' +
      '<label class="d-flex u-g6 u-aic wsnp"><input type="checkbox" class="libtag-ck u-wauto" id="mv_ext"' +
        (S.mvExt ? ' checked' : '') + '> 含客户/供应商仓</label>' +
      '<button class="sm primary" data-act="Warehouse.applyMovesFilter">查询</button>' +
      '<span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Warehouse.exportMoves">导出 Excel</button>' +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl wide"><thead><tr>' +
      '<th>时间</th><th>仓库</th><th>库位</th><th>物资编码</th><th>名称</th><th>业务</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">金额</th><th class="u-tar">结存数量</th>' +
      '<th class="u-tar">结存金额</th><th>单据</th><th>经手人</th><th>备注</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_mv_pager"></div>' +
      '<div class="muted u-para u-fs11">流水是<b>只增不改</b>的账：每笔库存变动都有一行，' +
      '结存列是该次变动后的余额快照。默认只看我方仓（客户仓/供应商仓的进出不算我方库存），' +
      '勾上「含客户/供应商仓」才一并列出。期初导入的流水没有来源单据。</div>';

    bindDateInputs(main);
    if (global.Pager) Pager.render($('#wh_mv_pager'), {
      page: S.mvPage, pageSize: S.mvPs, total: S.mvTotal,
      storageKey: 'warehouse_moves',
      onChange: function (v) { S.mvPage = v.page; S.mvPs = v.pageSize; renderMoves(); },
    });
  }

  async function applyMovesFilter() {
    S.mvWh = $('#mv_wh').value;
    S.mvQ = $('#mv_q').value;
    S.mvBiz = $('#mv_biz').value;
    S.mvDocNo = $('#mv_doc').value;
    S.mvFrom = $('#mv_from').value;
    S.mvTo = $('#mv_to').value;
    S.mvExt = $('#mv_ext').checked;
    S.mvPage = 1;
    await renderMoves();
  }

  function exportMoves() {
    const qs = mvParams().toString();
    exportXlsx('/warehouse/stock/moves/export' + (qs ? '?' + qs : ''), '库存流水.xlsx');
  }

  // ============================== 入库 ==============================
  async function loadInbound() {
    const p = new URLSearchParams();
    if (S.whId) p.set('warehouse_id', S.whId);
    if (S.ibStatus) p.set('status', S.ibStatus);
    if (S.ibQ.trim()) p.set('q', S.ibQ.trim());
    const qs = p.toString();
    const page = await apiPage('/warehouse/inbound' + (qs ? '?' + qs : ''), {
      limit: S.ibPs, offset: Pager.offset(S.ibPage, S.ibPs),
    });
    const last = Pager.pages(page.total, S.ibPs);
    if (S.ibPage > last) { S.ibPage = last; return loadInbound(); }
    S.inbound = page.rows; S.ibTotal = page.total;
  }

  async function renderInbound() {
    const main = document.getElementById('wh_main');
    await loadInbound();
    const rows = S.inbound.map(o => '<tr>' +
      '<td>' + esc(o.order_no) + '</td>' +
      '<td>' + esc(o.warehouse_name || '') + '</td>' +
      '<td>' + esc(metaLabel('inbound_biz_types', o.biz_type)) + '</td>' +
      '<td class="muted">' + esc(o.source_no || '—') + '</td>' +
      '<td>' + esc(o.supplier_name || '—') + '</td>' +
      '<td class="u-tar">' + qn(o.total_qty) + '</td>' +
      '<td class="u-tar">' + qm(o.total_amount) + '</td>' +
      '<td>' + stPill(o.status) + '</td>' +
      '<td class="muted u-fs11">' + dts(o.posted_at) + '</td>' +
      '<td class="">' +
        '<button class="sm ghost" data-act="Warehouse.openInboundDetail" data-args="' + escAttr(JSON.stringify([o.id])) + '">详情</button> ' +
        '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
          escAttr(JSON.stringify(['inbound', o.id])) + '">打印</button> ' +
        // R-0261：过账按钮按 warehouse:post 显隐（与「编辑草稿」的 write 分离）
        (o.status === 'draft' && canPost() ?
          '<button class="sm primary" data-act="Warehouse.postInbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">过账</button> ' : '') +
        (o.status === 'draft' && canWrite() && !o.source_id
          // 自动生成的草稿单不可单独删除（生命周期跟随源单，去源单作废即可）
          ? '<button class="sm ghost" data-act="Warehouse.delInbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">删除</button> ' : '') +
        // 已过账不可作废：单据一旦过账即不可逆，退货/返修或录错都用反向单据冲抵
        '' +
      '</td></tr>').join('') || '<tr><td colspan="10" class="muted">暂无入库单</td></tr>';

    main.innerHTML = '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="wh_f_wh" class="u-w200"><option value="">全部仓库</option>' + whOpts(S.whId, false) + '</select>' +
      '<select id="wh_f_st" class="u-w120">' + metaOpts('doc_statuses', S.ibStatus, true) + '</select>' +
      '<input id="wh_f_q" class="u-w200" placeholder="单号 / 来源单号" value="' + escAttr(S.ibQ) + '">' +
      '<button class="sm" data-act="Warehouse.applyInboundFilter">查询</button>' +
      '<span class="fx1"></span>' +
      (canWrite() ?                     '<button class="sm primary" data-act="Warehouse.openInboundForm">新建入库单</button>' : '') +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>单号</th><th>仓库</th><th>业务类型</th><th>来源单号</th><th>供应商</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">金额</th><th>状态</th><th>过账时间</th><th>操作</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_ib_pager"></div>' +
      '<div class="muted u-para u-fs11">手工入库用于盘盈、样品、其他无来源入库；采购到货 / 供货到货由<b>移动单</b>自动过账，不在这里生成草稿入库单。</div>';

    if (global.Pager) Pager.render($('#wh_ib_pager'), {
      page: S.ibPage, pageSize: S.ibPs, total: S.ibTotal,
      storageKey: 'warehouse_inbound',
      onChange: function (v) { S.ibPage = v.page; S.ibPs = v.pageSize; renderInbound(); },
    });
  }

  async function applyInboundFilter() {
    S.whId = $('#wh_f_wh').value; S.ibStatus = $('#wh_f_st').value; S.ibQ = $('#wh_f_q').value;
    S.ibPage = 1;
    await renderInbound();
  }

  /** 打印仓库单据（R-0264）：print.js 是懒加载模块，第一次打印时再拉（≈57KB）。 */
  async function printDoc(kind, id) {
    try { await global.lazyLoad('/ui/js/print.js'); }
    catch (e) { return toast('打印模块加载失败：' + e.message); }
    if (!global.Print || !global.Print.printWarehouseDoc) return toast('打印模块不可用，请刷新后重试');
    await global.Print.printWarehouseDoc(kind, id);
  }

  async function openInboundDetail(id) {
    let o;
    try { o = await api('/warehouse/inbound/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    const items = o.items.map((x, i) => '<tr><td>' + (i + 1) + '</td><td>' + esc(x.material_code + ' ' + x.material_name) +
      '</td><td>' + esc(x.location_code || '—') + '</td><td class="u-tar">' + qn(x.qty) + '</td>' +
      '<td class="u-tar">' + qm(x.unit_price) + '</td><td class="u-tar">' + qm(x.amount) + '</td>' +
      '<td class="muted">' + esc(x.remark || '') + '</td></tr>').join('');
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + esc(o.order_no) + '</b>' + stPill(o.status) +
      '<span class="muted">' + esc(o.warehouse_name || '') + '</span><span class="fx1"></span>' +
      (o.status === 'draft' && canWrite()
        ? '<button class="sm" data-act="Warehouse.editInbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">编辑</button> ' : '') +
      (o.status === 'draft' && canPost()
        ? '<button class="sm primary" data-act="Warehouse.postInbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">过账</button> ' : '') +
      '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
        escAttr(JSON.stringify(['inbound', o.id])) + '">打印</button> ' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="muted u-mb10">业务：' + esc(metaLabel('inbound_biz_types', o.biz_type)) +
      ' · 供应商：' + esc(o.supplier_name || '—') + ' · 来源：' + esc(o.source_no || '—') +
      (o.void_reason ? ' · 作废原因：' + esc(o.void_reason) : '') + '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>#</th><th>物料</th><th>库位</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">单价</th><th class="u-tar">金额</th><th>备注</th></tr></thead><tbody>' +
      items + '</tbody></table></div>', '900px');
  }

  /** 编辑草稿入库单：自动生成的单只放开仓库/库位/备注，明细则锁定。 */
  async function editInbound(id) {
    let o;
    try { o = await api('/warehouse/inbound/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    closeModal();
    await openInboundForm({
      id: o.id, locked: !!o.source_id,
      warehouse_id: o.warehouse_id, biz_type: o.biz_type, supplier_id: o.supplier_id,
      source_type: o.source_type, source_id: o.source_id, source_no: o.source_no,
      remark: o.remark,
      items: (o.items || []).map(x => ({
        material_id: x.material_id, qty: x.qty, unit_price: x.unit_price,
        location_id: x.location_id, remark: x.remark,
      })),
    });
  }

  // ---- 入库表单 ----
  function blankIbRow() { return { material_id: null, qty: '', unit_price: '', location_id: null, remark: '' }; }

  async function openInboundForm(pre) {
    pre = pre || {};
    if (!S.whs || !S.whs.length) {
      try { await ensureBase(); } catch (e) { S.whs = S.whs || []; }
    }
    S.form = {
      kind: 'inbound',
      id: pre.id || null,          // 非空 = 编辑草稿
      locked: !!pre.locked,        // 自动生成的单：明细锁定，只允许改仓库/库位/备注
      warehouse_id: initialWhId(pre.warehouse_id),
      biz_type: pre.biz_type || 'other_in',
      supplier_id: pre.supplier_id || null,
      source_type: pre.source_type || null,
      source_id: pre.source_id || null,
      source_no: pre.source_no || null,
      remark: pre.remark || '',
      rows: (pre.items && pre.items.length) ? pre.items : [blankIbRow()],
      locs: [], locationEnabled: false, mats: [],
    };
    await hydrateInboundFormContext();
    renderInboundForm();
  }

  async function hydrateInboundFormContext() {
    if (!S.form.mats.length) S.form.mats = await api('/warehouse/options/materials?limit=500');
    if (!global.__whSups) {
      try { global.__whSups = await api('/warehouse/options/suppliers?limit=500'); } catch (e) { global.__whSups = []; }
    }
    const w = S.whs.find(x => Number(x.id) === Number(S.form.warehouse_id));
    S.form.locationEnabled = !!(w && w.location_enabled);
    S.form.locs = S.form.locationEnabled && w
      ? await api('/warehouse/locations?warehouse_id=' + w.id + '&active=true&limit=500') : [];
  }

  function matOpts(sel) {
    // F4-02：编辑草稿时原物料若已停用/不在候选（候选只含启用且 limit=500），
    //   必须保留占位项把原 material_id 带回去 —— 否则下拉落空 ⇒ collectIbRows 得 null ⇒
    //   保存时该行被 filter 静默丢弃。
    const has = !!sel && S.form.mats.some(m => Number(m.id) === Number(sel));
    const keep = (sel && !has)
      ? '<option value="' + sel + '" selected>物料 #' + sel + '（已停用或不在候选，保留原值）</option>'
      : '';
    return '<option value="">— 选择物料 —</option>' + keep + S.form.mats.map(m =>
      '<option value="' + m.id + '"' + (Number(sel) === Number(m.id) ? ' selected' : '') + '>' +
      esc(m.code + ' · ' + m.name + (m.spec ? ' / ' + m.spec : '')) + '</option>').join('');
  }
  function locOpts(sel) {
    return '<option value="">—</option>' + S.form.locs.map(l =>
      '<option value="' + l.id + '"' + (Number(sel) === Number(l.id) ? ' selected' : '') + '>' +
      esc(l.code + (l.name ? ' · ' + l.name : '')) + '</option>').join('');
  }

  function renderInboundForm() {
    const f = S.form;
    const dis = f.locked ? ' disabled' : '';
    const rows = f.rows.map((r, i) => '<tr data-row="' + i + '">' +
      '<td><select class="ib-mat u-w320" name="ib_material" aria-label="物料"' + dis + '>' + matOpts(r.material_id) + '</select></td>' +
      '<td><input class="ib-qty u-w100" name="ib_qty" aria-label="数量" type="number" step="0.0001" min="0" value="' + escAttr(r.qty) + '"' + dis + '></td>' +
      '<td><input class="ib-price u-w120" name="ib_price" aria-label="单价" type="number" step="0.000001" min="0" value="' + escAttr(r.unit_price) + '"' + dis + '></td>' +
      (f.locationEnabled ? '<td><select class="ib-loc u-w160">' + locOpts(r.location_id) + '</select></td>' : '') +
      '<td><input class="ib-rm u-w160" name="ib_remark" aria-label="备注" value="' + escAttr(r.remark || '') + '"></td>' +
      '<td>' + (f.locked ? '' : '<button class="sm ghost" title="删除本行" data-act="Warehouse.delIbRow" data-args="' + escAttr(JSON.stringify([i])) + '">删</button>') + '</td>' +
      '</tr>').join('');

    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + (f.id ? '编辑入库单' : '新建入库单') + '</b><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.saveInbound">保存草稿</button></div>' +
      '<div class="d-flex u-g10 u-fww u-mb10">' +
      '<label class="d-flex u-g6 u-aic">仓库 <select id="ib_wh" class="u-w200" data-ev="change" data-act="Warehouse.onIbWarehouseChange">' +
        whOpts(f.warehouse_id, true, true) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">业务 <select id="ib_biz" class="u-w160"' + (f.id ? ' disabled title="业务类型保存后不可修改"' : '') + '>' + metaOpts('inbound_biz_types', f.biz_type) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">供应商 <select id="ib_sup" class="u-w200"><option value="">—</option>' +
        ((global.__whSups || []).map(s => '<option value="' + s.id + '"' + (Number(f.supplier_id) === Number(s.id) ? ' selected' : '') + '>' +
          esc(s.name) + '</option>').join('')) + '</select></label>' +
      '</div>' +
      '<div class="d-flex u-g10 u-aic u-mb10">' +
      '<span class="muted u-fs12">来源单号</span><input id="ib_src" class="u-w200" value="' + escAttr(f.source_no || '') + '" placeholder="可空"' + (f.id ? ' disabled' : '') + '>' +
      '<span class="fx1"></span>' + (f.locked ? '' : '<button class="sm ghost" data-act="Warehouse.addIbRow">添加明细行</button>') + '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>物料</th><th class="u-w120">数量</th>' +
      '<th class="u-w120">单价</th>' + (f.locationEnabled ? '<th class="u-w160">库位</th>' : '') +
      '<th class="u-w160">备注</th><th class="u-w90"></th></tr></thead><tbody id="ib_items">' + rows + '</tbody></table></div>' +
      '<div class="muted u-para u-fs11">' + (f.locked
        ? '本单由业务单据自动生成：物料/数量/单价锁定；可调整仓库' + (f.locationEnabled ? '、库位' : '') + '与备注；整笔变化请作废来源单据后重录。'
        : '保存为草稿后可再修改；过账才写库存，过账后不可撤销。库位仅在仓库启用库位管理时可选。' + (f.id ? '业务类型保存后不可改。' : '')) + '</div>', '980px');
  }

  function collectIbRows() {
    const trs = Array.from(document.querySelectorAll('#ib_items tr[data-row]'));
    S.form.rows = trs.map(tr => ({
      material_id: Number(tr.querySelector('.ib-mat').value) || null,
      qty: tr.querySelector('.ib-qty').value,
      unit_price: tr.querySelector('.ib-price').value,
      location_id: tr.querySelector('.ib-loc') ? (Number(tr.querySelector('.ib-loc').value) || null) : null,
      remark: tr.querySelector('.ib-rm').value,
    }));
    S.form.supplier_id = Number($('#ib_sup').value) || null;
    S.form.source_no = $('#ib_src').value || null;
    S.form.biz_type = $('#ib_biz').value;
    S.form.warehouse_id = Number($('#ib_wh').value) || null;
  }

  async function onIbWarehouseChange() {
    collectIbRows();
    await hydrateInboundFormContext();
    renderInboundForm();
  }
  function addIbRow() { collectIbRows(); S.form.rows.push(blankIbRow()); renderInboundForm(); }
  function delIbRow(i) { collectIbRows(); S.form.rows.splice(i, 1); if (!S.form.rows.length) S.form.rows.push(blankIbRow()); renderInboundForm(); }

  async function saveInbound() {
    collectIbRows();
    const items = S.form.rows.filter(r => r.material_id).map(r => ({
      material_id: r.material_id, qty: Number(r.qty), unit_price: Number(r.unit_price || 0),
      location_id: r.location_id, remark: r.remark || null,
    }));
    if (!S.form.warehouse_id) return toast('请选择仓库');
    if (!items.length) return toast('至少填写一行明细');
    if (items.some(x => !(x.qty > 0))) return toast('明细数量必须大于 0');
    try {
      if (S.form.id) {
        // 编辑草稿：来源字段不可变；自动生成的单也提交 items（物料/数量/单价由后端比对锁定，库位可改；2026-12-29 H-05 复核）
        const body = {
          warehouse_id: S.form.warehouse_id, supplier_id: S.form.supplier_id,
          remark: S.form.remark || null, items,
        };
        await api('/warehouse/inbound/' + S.form.id, { method: 'PATCH', body: JSON.stringify(body) });
        closeModal(); toast('已保存', true);
      } else {
        await api('/warehouse/inbound', {
          method: 'POST',
          body: JSON.stringify({
            warehouse_id: S.form.warehouse_id, biz_type: S.form.biz_type,
            supplier_id: S.form.supplier_id, source_type: S.form.source_type,
            source_id: S.form.source_id, source_no: S.form.source_no,
            remark: S.form.remark || null, items,
          }),
        });
        closeModal(); toast('入库单已保存为草稿', true);
      }
      await renderInbound();
    } catch (e) { toast('保存失败：' + e.message); }
  }

  async function postInbound(id) {
    if (!await confirmOverlay('确认过账这张入库单？过账后将写入库存，不能再修改明细。')) return;
    try { await api('/warehouse/inbound/' + id + '/post', { method: 'POST' }); toast('已过账', true); await renderInbound(); }
    catch (e) { toast('过账失败：' + e.message); }
  }
  async function delInbound(id) {
    if (!await confirmOverlay('删除这张草稿入库单？')) return;
    try { await api('/warehouse/inbound/' + id, { method: 'DELETE' }); toast('已删除', true); await renderInbound(); }
    catch (e) { toast('删除失败：' + e.message); }
  }

  /** 账实对账：列出六组差异。
   *
   *  差异**应当为空**。若出现条目，说明有未覆盖的数据写入路径（脚本、迁移、直接改库）
   *  或某次操作中断 —— 这是需要排查的信号，不提供「一键补齐」这类日常按钮：
   *  临时补上只会掩盖原因，下一次还会出现。
   */
  // 分组可读名（与后端 ReconcileIssue.group 对应；未登记的组名原样显示，不吞）
  const RC_GROUP_LABEL = {
    arrival_vs_wh_doc: '单据↔移动单',
    movement_legs: '移动单两腿守恒',
    balance_vs_moves: '余额↔流水',
    balance_snapshot: '流水余额快照',
    arrived_qty: '采购已到货数',
    delivered_qty: '供货已下单数',
    transferred_qty: '供货已移交数',
  };

  let _rcData = null;          // 最近一次对账结果（切分组/翻页只重渲染）

  async function openReconcile() {
    openModal('<div id="rc_body"><div class="muted">查询中…</div></div>', '1000px');
    await loadReconcile();
  }

  async function loadReconcile() {
    const box = document.getElementById('rc_body');
    if (box) { box.className = 'muted'; box.textContent = '查询中…'; }
    let r;
    try { r = await api('/warehouse/reconcile'); }
    catch (e) {
      if (box) { box.className = 'muted'; box.textContent = '对账失败：' + (e && e.message || e); }
      return;
    }
    _rcData = r;
    S.rcPage = 1;
    renderReconcileBody();
  }

  /** 疑似重复核实（R-0328）：只提示、不阻断；确认重复需人工开反向单冲减。 */
  async function openOverlap() {
    let data;
    try { data = await api('/warehouse/overlap-candidates?limit=100'); }
    catch (e) { return toast(e.message); }
    const rows = (data.rows || []).filter(function (x) { return x.status === 'pending'; });
    const body = rows.length
      ? '<div class="muted u-fs12 u-mb8">判据：同仓 + 同物料 + 一自动一手工 + 数量相同 + 时间差 ≤ ' +
        data.window_days + ' 天。<b>确认重复</b>后请到调拨页开反向单冲减（本页不代开）。</div>' +
        '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>仓库</th><th>物料</th><th class="u-tar">数量</th>' +
        '<th>自动单</th><th>手工单</th><th class="u-w160">操作</th></tr></thead><tbody>' +
        rows.map(function (x) {
          return '<tr><td>' + esc(x.warehouse_name || '') + '</td><td>' + esc(x.material_name || '') + '</td>' +
            '<td class="u-tar">' + qn(x.qty) + '</td><td>' + esc(x.auto_doc_no || '—') + '</td>' +
            '<td>' + esc(x.manual_doc_no || '—') + '</td>' +
            '<td><button class="sm ghost" data-act="Warehouse.reviewOverlap" data-args="' +
              escAttr(JSON.stringify([x.auto_move_id, x.manual_move_id, 'duplicate'])) + '">确认重复</button> ' +
            '<button class="sm ghost" data-act="Warehouse.reviewOverlap" data-args="' +
              escAttr(JSON.stringify([x.auto_move_id, x.manual_move_id, 'both_ok'])) + '">确认两批</button></td></tr>';
        }).join('') + '</tbody></table></div>'
      : '<div class="muted">没有待核实的疑似重复。</div>';
    openModal('<div class="sec-title">疑似重复核实</div>' + body +
      '<div class="d-flex u-row-end u-mt10"><button class="ghost sm" data-act="Common.closeModal">关闭</button></div>', '980px');
  }

  async function reviewOverlap(aid, mid, status) {
    try {
      await api('/warehouse/overlap-candidates/' + aid + '/' + mid + '/review',
        { method: 'POST', body: JSON.stringify({ status: status }) });
      toast(status === 'duplicate' ? '已标记「确认重复」——请开反向单冲减' : '已标记「确认是两批」', true);
      // 2026-12-28（走查 M-21）：保留弹窗；2026-12-29 复核补：疑似重复弹窗内没有 #rc_body，
      //   此时改为重开疑似重复弹窗以刷新列表（已核实项消失），有对账体时才刷新对账体。
      if (document.getElementById('rc_body')) { await loadReconcile(); } else { await openOverlap(); }
    } catch (e) { toast(e.message); }
  }

  async function applyReconcileGroup() {
    const el = document.getElementById('rc_group');
    S.rcGroup = el ? el.value : '';
    S.rcPage = 1;
    renderReconcileBody();
  }

  function renderReconcileBody() {
    const r = _rcData;
    const box = document.getElementById('rc_body');
    if (!r || !box) return;
    const issues = r.issues || [];
    // 观察项（不是差异）：到货仓 ≠ 下单收货仓 的比例。同一条明细分批到不同仓是允许的业务，
    // 这里只给数据，用来判断是否值得收紧成硬约束（见 R-0250 后续）。
    const dd = r.arrival_dest_deviation || null;
    // R-0328：疑似重复（quantity 的 D2 兜底）—— 独立于 issues，它不表示账不平
    const opLine = (Number(r.overlap_pending) || 0) > 0
      ? '<div class="u-mb6"><span class="u-fs12">疑似重复 <b>' + r.overlap_pending +
        '</b> 条待核实</span> <button class="sm ghost" data-act="Warehouse.openOverlap">查看并核实</button></div>'
      : '';
    const ddLine = (dd && dd.total > 0)
      ? '<span class="muted u-fs12">观察项：到货仓≠下单仓 ' + (Number(dd.deviated) || 0) + ' / ' +
        (Number(dd.total) || 0) + ' 笔（' + Math.round((Number(dd.deviated) || 0) * 100 / Number(dd.total)) + '%）' +
        ((Number(dd.unlinked) || 0) ? '；另有 ' + dd.unlinked + ' 笔未关联下单，未计入' : '') + '</span>'
      : '';

    // 分组下拉：只列**实际出现**的组（避免一堆 0 条的选项）
    const groups = [];
    issues.forEach(function (x) { if (groups.indexOf(x.group) < 0) groups.push(x.group); });
    // 切换「含历史」后原来选中的组可能整组消失 ⇒ 不清掉会显示「无差异」，看起来像真的没差异
    if (S.rcGroup && groups.indexOf(S.rcGroup) < 0) S.rcGroup = '';
    const groupFilter = groups.length > 1
      ? '<select id="rc_group" class="u-w200">' +
        '<option value="">全部分组（' + issues.length + '）</option>' +
        groups.map(function (g) {
          const n = issues.filter(function (x) { return x.group === g; }).length;
          return '<option value="' + escAttr(g) + '"' + (S.rcGroup === g ? ' selected' : '') + '>' +
            esc(RC_GROUP_LABEL[g] || g) + '（' + n + '）</option>';
        }).join('') + '</select>' +
        '<button class="sm ghost" data-act="Warehouse.applyReconcileGroup">筛选</button>'
      : '';

    const filtered = S.rcGroup ? issues.filter(function (x) { return x.group === S.rcGroup; }) : issues;
    const page = Pager.clampPage(S.rcPage, filtered.length, S.rcPs);
    S.rcPage = page;
    const rows = Pager.slice(filtered, page, S.rcPs).map(x => '<tr>' +
      '<td class="muted u-fs12">' + esc(RC_GROUP_LABEL[x.group] || x.group) + '</td>' +
      '<td>' + esc(x.key) + '</td>' +
      '<td class="u-tar">' + esc(String(x.expected)) + '</td>' +
      '<td class="u-tar">' + esc(String(x.actual)) + '</td>' +
      '<td class="muted u-fs12">' + esc(x.note || '') + '</td></tr>').join('')
      || '<tr><td colspan="5" class="muted">无差异</td></tr>';

    box.className = '';
    box.innerHTML =
      '<div class="d-flex u-g10 u-aic u-fww u-mb10"><b>账实对账</b>' +
      '<span class="muted u-fs12">检查于 ' + esc(dts(r.checked_at)) + ' · 共 ' + issues.length + ' 条差异' +
      (S.rcGroup ? '（当前筛选 ' + filtered.length + ' 条）' : '') + '</span>' +
      opLine + ddLine +
      '<span class="fx1"></span>' + groupFilter +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>分组</th><th>定位</th><th class="u-tar">应有</th><th class="u-tar">实际</th><th>说明</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="rc_pager"></div>' +
      '<div class="muted u-para u-fs11">差异应为空。出现差异说明有数据绕过了正常写入路径（脚本 / 迁移 / 直接改库），' +
      '请连同「说明」列反馈管理员排查，不要手工补单。</div>';

    if (global.Pager) Pager.render($('#rc_pager'), {
      page: page, pageSize: S.rcPs, total: filtered.length,
      storageKey: 'warehouse_reconcile',
      onChange: function (v) { S.rcPage = v.page; S.rcPs = v.pageSize; renderReconcileBody(); },
    });
  }

  // ============================== 出库 ==============================
  async function loadOutbound() {
    const p = new URLSearchParams();
    if (S.whId) p.set('warehouse_id', S.whId);
    if (S.obStatus) p.set('status', S.obStatus);
    if (S.obQ.trim()) p.set('q', S.obQ.trim());
    const qs = p.toString();
    const page = await apiPage('/warehouse/outbound' + (qs ? '?' + qs : ''), {
      limit: S.obPs, offset: Pager.offset(S.obPage, S.obPs),
    });
    const last = Pager.pages(page.total, S.obPs);
    if (S.obPage > last) { S.obPage = last; return loadOutbound(); }
    S.outbound = page.rows; S.obTotal = page.total;
  }

  async function renderOutbound() {
    const main = document.getElementById('wh_main');
    await loadOutbound();
    const rows = S.outbound.map(o => '<tr>' +
      '<td>' + esc(o.order_no) + '</td>' +
      '<td>' + esc(o.warehouse_name || '') + '</td>' +
      '<td>' + esc(metaLabel('outbound_biz_types', o.biz_type)) + '</td>' +
      '<td>' + esc(o.recipient || '—') +
        (o.to_customer_name ? '<div class="muted u-fs11">→ ' + esc(o.to_customer_name) + '</div>' : '') + '</td>' +
      '<td class="u-tar">' + qn(o.total_qty) + '</td>' +
      '<td class="u-tar">' + qm(o.total_amount) + '</td>' +
      '<td>' + stPill(o.status) + '</td>' +
      '<td class="muted u-fs11">' + dts(o.posted_at) + '</td>' +
      '<td class="">' +
        '<button class="sm ghost" data-act="Warehouse.openOutboundDetail" data-args="' + escAttr(JSON.stringify([o.id])) + '">详情</button> ' +
        '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
          escAttr(JSON.stringify(['outbound', o.id])) + '">打印</button> ' +
        // R-0261：过账按钮按 warehouse:post 显隐（与「编辑草稿」的 write 分离）
        (o.status === 'draft' && canPost() ?
          '<button class="sm primary" data-act="Warehouse.postOutbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">过账</button> ' : '') +
        (o.status === 'draft' && canWrite() && !o.source_id
          ? '<button class="sm ghost" data-act="Warehouse.delOutbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">删除</button> ' : '') +
        // 已过账不可作废：退货/返修或录错都用反向单据冲抵
        '' +
      '</td></tr>').join('') || '<tr><td colspan="9" class="muted">暂无出库单</td></tr>';

    main.innerHTML = '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="wh_f_wh" class="u-w200"><option value="">全部仓库</option>' + whOpts(S.whId, false) + '</select>' +
      '<select id="wh_f_st" class="u-w120">' + metaOpts('doc_statuses', S.obStatus, true) + '</select>' +
      '<input id="wh_f_q" class="u-w200" placeholder="单号 / 领用人" value="' + escAttr(S.obQ) + '">' +
      '<button class="sm" data-act="Warehouse.applyOutboundFilter">查询</button>' +
      '<span class="fx1"></span>' +
      (canWrite() ? '<button class="sm primary" data-act="Warehouse.openOutboundForm">新建出库单</button>' : '') +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>单号</th><th>仓库</th><th>业务类型</th><th>领用人/收货方</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">成本金额</th><th>状态</th><th>过账时间</th><th>操作</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_ob_pager"></div>' +
      '<div class="muted u-para u-fs11">出库成本由服务端按移动加权平均自动计算，前端不填单价；库存不足时过账会被拒绝。</div>';

    if (global.Pager) Pager.render($('#wh_ob_pager'), {
      page: S.obPage, pageSize: S.obPs, total: S.obTotal,
      storageKey: 'warehouse_outbound',
      onChange: function (v) { S.obPage = v.page; S.obPs = v.pageSize; renderOutbound(); },
    });
  }

  async function applyOutboundFilter() {
    S.whId = $('#wh_f_wh').value; S.obStatus = $('#wh_f_st').value; S.obQ = $('#wh_f_q').value;
    S.obPage = 1;
    await renderOutbound();
  }

  async function openOutboundDetail(id) {
    let o;
    try { o = await api('/warehouse/outbound/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    const items = o.items.map((x, i) => '<tr><td>' + (i + 1) + '</td><td>' + esc(x.material_code + ' ' + x.material_name) +
      '</td><td>' + esc(x.location_code || '—') + '</td><td class="u-tar">' + qn(x.qty) + '</td>' +
      '<td class="u-tar">' + qm(x.unit_cost) + '</td><td class="u-tar">' + qm(x.amount) + '</td>' +
      '<td class="muted">' + esc(x.remark || '') + '</td></tr>').join('');
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + esc(o.order_no) + '</b>' + stPill(o.status) +
      '<span class="muted">' + esc(o.warehouse_name || '') + '</span><span class="fx1"></span>' +
      (o.status === 'draft' && canWrite()
        ? '<button class="sm" data-act="Warehouse.editOutbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">编辑</button> ' : '') +
      (o.status === 'draft' && canPost()
        ? '<button class="sm primary" data-act="Warehouse.postOutbound" data-args="' + escAttr(JSON.stringify([o.id])) + '">过账</button> ' : '') +
      '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
        escAttr(JSON.stringify(['outbound', o.id])) + '">打印</button> ' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="muted u-mb10">业务：' + esc(metaLabel('outbound_biz_types', o.biz_type)) +
      ' · 领用人：' + esc(o.recipient || '—') +
      ' · 客户：' + esc(o.to_customer_name || '—') +
      (o.delivery_address ? ' · 收货地址：' + esc(o.delivery_address) : '') +
      ' · 项目节点：' + esc(o.project_node_name || '—') +
      (o.void_reason ? ' · 作废原因：' + esc(o.void_reason) : '') + '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>#</th><th>物料</th><th>库位</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">成本单价</th><th class="u-tar">成本金额</th><th>备注</th></tr></thead><tbody>' +
      items + '</tbody></table></div>', '900px');
  }

  /** 编辑草稿出库单：自动生成的单只放开仓库/库位/领用人/备注，明细则锁定。 */
  async function editOutbound(id) {
    let o;
    try { o = await api('/warehouse/outbound/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    closeModal();
    const labels = {};
    (o.items || []).forEach(x => {
      labels[x.material_id] = (x.material_code || '') + ' ' + (x.material_name || '') + ' × ' + qn(x.qty);
    });
    await openOutboundForm({
      id: o.id, locked: !!o.source_id, materials: labels,
      warehouse_id: o.warehouse_id, biz_type: o.biz_type, recipient: o.recipient, remark: o.remark,
      to_customer_id: o.to_customer_id, delivery_address: o.delivery_address,
      project_node_id: o.project_node_id,
      items: (o.items || []).map(x => ({
        material_id: x.material_id, qty: x.qty, location_id: x.location_id, remark: x.remark,
        asset_ids: x.asset_ids || [],
      })),
    });
  }

  function blankObRow() { return { material_id: null, qty: '', location_id: null, remark: '', asset_ids: [] }; }

  async function openOutboundForm(pre) {
    pre = pre || {};
    // ⚠️ 仓库列表必须已加载：空列表时 `initialWhId()` 返回 undefined，
    //    随后 `stock/materials?warehouse_id=undefined` 会被后端判 422
    //    「warehouse_id: 必须是整数」—— 用户看到的是一句字段名，而不是「还没有仓库」。
    if (!S.whs || !S.whs.length) {
      try { await ensureBase(); } catch (e) { S.whs = S.whs || []; }
    }
    S.form = {
      kind: 'outbound',
      id: pre.id || null,
      locked: !!pre.locked,          // 自动生成的单：明细锁定，只允许改仓库/库位/备注/领用人
      materials: pre.materials || {}, // 锁定态用文本显示物料（不重新拉可用量，避免「可用 0」误导）
      warehouse_id: initialWhId(pre.warehouse_id),
      biz_type: pre.biz_type || 'project_out',
      project_node_id: pre.project_node_id || null,
      recipient: pre.recipient || '',
      to_customer_id: pre.to_customer_id || null,
      delivery_address: pre.delivery_address || '',
      remark: pre.remark || '',
      rows: (pre.items && pre.items.length) ? pre.items : [blankObRow()],
      avail: [], locs: [], locationEnabled: false,
    };
    await hydrateOutboundContext();
    renderOutboundForm();
  }

  async function hydrateOutboundContext() {
    const w = (S.whs || []).find(x => Number(x.id) === Number(S.form.warehouse_id));
    S.form.locationEnabled = !!(w && w.location_enabled);
    // 无仓库（空库或全部停用）：不发明细请求 —— 带 undefined 去请求只会得到
    // 「warehouse_id: 必须是整数」这种用户读不懂的 422。
    S.form.noWarehouse = !S.form.warehouse_id;
    if (S.form.noWarehouse) {
      S.form.avail = [];
      S.form.locs = [];
      return;
    }
    // 出库排除有启用 BOM 的成品：成品无库存行，应走供货移交（设计 §12 / §14.3）
    S.form.avail = await api('/warehouse/stock/materials?warehouse_id=' + S.form.warehouse_id + '&limit=1000&exclude_kits=true');
    S.form.locs = S.form.locationEnabled
      ? await api('/warehouse/locations?warehouse_id=' + S.form.warehouse_id + '&active=true&limit=500') : [];
    // R-0263：客户候选（自有仓直发客户时用）。失败不阻断表单 —— 少个下拉不该让人开不了出库单
    if (!global.__whCusts) {
      try { global.__whCusts = await api('/warehouse/options/customers'); } catch (e) { global.__whCusts = []; }
    }
    // 销售出库 = 非合同销售：已选客户时预取其执行中合同，用于「合同货请走移交」的提示。
    if (S.form.biz_type === 'sale_out' && S.form.to_customer_id) {
      await ensureCustContracts(S.form.to_customer_id);
    }
    // 项目节点候选（仅「项目领用」用得到）。同样失败不阻断表单，但要把原因带进空态。
    if (!global.__whProjNodes) {
      try {
        global.__whProjNodes = await api('/warehouse/options/project-nodes');
        global.__whProjNodesWhy = '';
      } catch (e) {
        global.__whProjNodes = [];
        global.__whProjNodesWhy = (e && e.status === 403)
          ? '无权加载项目节点候选（需仓库建单 warehouse:write 或过账 warehouse:post 权限）'
          : ('项目节点候选加载失败：' + ((e && e.message) || e));
      }
    }
  }

  function custOpts(sel) {
    return '<option value="">— 不指定客户（领用 / 报废）—</option>' +
      (global.__whCusts || []).map(c =>
        '<option value="' + c.id + '"' + (Number(sel) === Number(c.id) ? ' selected' : '') + '>' +
        esc((c.code ? c.code + ' · ' : '') + c.name) + '</option>').join('');
  }

  /** 项目节点候选（「项目领用」必填）。
   *  节点带出所属合同与客户 —— 后端据此把资产归集到项目上；不选就出库会得到
   *  「已出库、不知去向」的设备，故后端是硬拦（400），前端这里也前置拦一次。
   *  ⚠️ WP5：改走仓库专用最小候选 `/warehouse/options/project-nodes`（节点 ACL 过滤），
   *     纯仓库岗无需 commissioning:read；失败给出可看懂的原因。 */
  function nodeOpts(sel) {
    const nodes = global.__whProjNodes || [];
    if (!nodes.length) {
      const why = global.__whProjNodesWhy
        || '项目树为空，请先到「调试管理 → 项目树」建节点';
      return '<option value="">（' + esc(why) + '）</option>';
    }
    // 2026-12-13：项目可以没有合同，但领用出库必须有（成本要按合同归集）。
    // 无合同项目**保留在列表里但禁用** —— 直接隐藏会让「为什么我的项目不见了」无从回答。
    return '<option value="">— 选择项目节点 —</option>' + nodes.map(n => {
      const noContract = !n.contract_id;
      return '<option value="' + n.id + '"' + (noContract ? ' disabled' : '') +
        (Number(sel) === Number(n.id) ? ' selected' : '') + '>' +
        esc('　'.repeat(Math.max(0, (Number(n.level) || 1) - 1)) + (n.code ? n.code + ' · ' : '') + n.name) +
        (noContract ? '（未关联合同，不能领用）' : '') +
        '</option>';
    }).join('');
  }

  function availOpts(sel) {
    const avail = S.form.avail || [];
    // ⚠️ 字段名是 `material_id`，不是 `id`（`GET /warehouse/stock/materials` 的返回）。
    // 曾误用 `m.id` ⇒ 所有 option 的 value 变成字符串 "undefined"、选中后 material_id 为空，
    // 出库单保存一律报「至少填写一行明细」，手工出库整条路径不可用。
    // v4 §2.4 + R-0281：供应商仓的余额是「采购发出量台账」（负数）。库存总览早已按此口径
    // 取绝对值 + 标「采购发出量」，但这里直接渲染 m.qty ⇒ 同一余额总览 17kg、下拉显示 -17kg。
    // 现与总览对齐：取绝对值并改称呼（不是「可用」——从供应商仓出库是继续发出，余额会更负）。
    const _supWh = S.whs.find(x => Number(x.id) === Number(S.form.warehouse_id));
    const _isSup = !!(_supWh && _supWh.owner_type === 'supplier');
    let html = '<option value="">— 选择物料 —</option>' + avail.map(m =>
      '<option value="' + m.material_id + '" data-loc="' + (m.location_id || '') + '"' +
      ' data-serial="' + (m.tracking_mode === 'serial' ? '1' : '0') + '"' +
      (Number(sel) === Number(m.material_id) ? ' selected' : '') + '>' +
      esc(m.code + ' · ' + m.name + (_isSup
        ? '（采购发出量 ' + qn(Math.abs(Number(m.qty) || 0)) + (m.unit || '') + '）'
        : '（可用 ' + qn(m.qty) + (m.unit || '') + '）')) + '</option>').join('');
    // 编辑草稿时原物料可能已不在候选中（无余额 / 被 exclude_kits 排除）：
    // 补一个占位项保住 material_id，避免保存时整行被静默丢弃
    if (sel && !avail.some(m => Number(m.material_id) === Number(sel))) {
      html += '<option value="' + sel + '" selected>' +
        esc((S.form.materials || {})[sel] || ('物料 #' + sel)) + '（不可选）</option>';
    }
    return html;
  }

  function renderOutboundForm() {
    const f = S.form;
    if (f.noWarehouse) {
      openModal('<div class="sec-title">新建出库单</div>' +
        '<div class="muted u-para u-fs13">还没有可用仓库，无法做出库。<br>' +
        '请先到「仓库设置」新建一个<b>自有仓</b>（并启用），再回来制单。</div>' +
        '<div class="d-flex u-row-end u-gap10 u-mt14">' +
        '<button class="ghost sm" data-act="closeModal">关闭</button></div>', '520px');
      return;
    }
    const dis = f.locked ? ' disabled' : '';
    // R-0281：供应商仓按「采购发出量」口径展示，与库存总览的取绝对值 + 标签保持一致
    const _obWh = S.whs.find(x => Number(x.id) === Number(f.warehouse_id));
    const _obIsSup = !!(_obWh && _obWh.owner_type === 'supplier');
    // 一物一码行必须**逐件指定**（后端 `_validate_asset_picks`：len(asset_ids) 必须 == qty），
    // 所以该行的数量由「选码」结果派生、不给手填 —— 手填出来的数字没有对应实物，过账必被拒。
    const _serialSet = new Set((f.avail || [])
      .filter(x => x.tracking_mode === 'serial').map(x => Number(x.material_id)));
    const rows = f.rows.map((r, i) => {
      const _isSerial = !f.locked && _serialSet.has(Number(r.material_id));
      const _picked = (r.asset_ids || []).length;
      const qtyCell = _isSerial
        ? '<td><input class="ob-qty u-w92" name="ob_qty" aria-label="数量" type="number" value="' + _picked +
          '" readonly title="一物一码：数量由所选实物码决定"> ' +
          '<button class="sm ghost" data-act="Warehouse.pickObAssets" data-args="' +
          escAttr(JSON.stringify([i])) + '">选码（' + _picked + '）</button></td>'
        : '<td><input class="ob-qty u-w100" name="ob_qty" aria-label="数量" type="number" step="0.0001" min="0" value="' +
          escAttr(r.qty) + '"' + dis + '></td>';
      return '<tr data-row="' + i + '">' +
      (f.locked
        ? '<td>' + esc(f.materials[r.material_id] || ('物料 #' + r.material_id)) + '</td>'
        : '<td><select class="ob-mat u-w320" name="ob_material" aria-label="物料" data-ev="change"' +
          ' data-act="Warehouse.onObMaterial" data-args="' + escAttr(JSON.stringify([i])) + '">' +
          availOpts(r.material_id) + '</select></td>') +
      qtyCell +
      (f.locationEnabled ? '<td><select class="ob-loc u-w160" name="ob_location" aria-label="库位">' + locOpts(r.location_id) + '</select></td>' : '') +
      '<td><input class="ob-rm u-w160" name="ob_remark" aria-label="备注" value="' + escAttr(r.remark || '') + '"></td>' +
      '<td>' + (f.locked ? '' : '<button class="sm ghost" title="删除本行" data-act="Warehouse.delObRow" data-args="' + escAttr(JSON.stringify([i])) + '">删</button>') + '</td>' +
      '</tr>';
    }).join('');

    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + (f.id ? '编辑出库单' : '新建出库单') + '</b><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.saveOutbound">保存草稿</button></div>' +
      '<div id="ob_err" class="err u-mb6"></div>' +
      '<div class="d-flex u-g10 u-fww u-mb10">' +
      '<label class="d-flex u-g6 u-aic">仓库 <select id="ob_wh" class="u-w200" data-ev="change" data-act="Warehouse.onObWarehouseChange">' +
        whOpts(f.warehouse_id, true, true) + '</select></label>' +
      // 2026-12-28（走查 H-06）：业务类型只在新建时可选（后端 OutboundUpdate 不接受 biz_type）。
      '<label class="d-flex u-g6 u-aic">业务 <select id="ob_biz" class="u-w160"' + (f.id ? ' disabled title="业务类型保存后不可修改"' : '') + ' data-ev="change" data-act="Warehouse.onObBizChange">' + metaOpts('outbound_biz_types', f.biz_type) + '</select></label>' +
      // 🔴 2026-12-10：项目领用必须选项目节点（后端 400 硬拦），此前表单**没有这个控件** ⇒
      //    "项目领用"这条业务类型没有任何成功路径。仅在选中该业务类型时出现，避免干扰其他出库。
      (f.biz_type === 'project_out'
        ? '<label class="d-flex u-g6 u-aic">项目节点 <select id="ob_node" class="u-w320">' + nodeOpts(f.project_node_id) + '</select></label>'
        : '') +
      '<label class="d-flex u-g6 u-aic">领用人 <input id="ob_rcpt" class="u-w160" value="' + escAttr(f.recipient) + '"></label>' +
      '<label class="d-flex u-g6 u-aic">客户 <select id="ob_cust" class="u-w200" data-ev="change" data-act="Warehouse.onObCustomerChange">' + custOpts(f.to_customer_id) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">收货地址 <input id="ob_addr" class="u-w220" value="' + escAttr(f.delivery_address) + '"></label>' +
      '</div>' +
      _custContractHint(f) +
      '<div class="d-flex u-g10 u-aic u-mb10"><span class="fx1"></span>' +
      (f.locked ? '' : '<button class="sm ghost" data-act="Warehouse.addObRow">添加明细行</button>') + '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>' + (_obIsSup ? '物料（含采购发出量）' : '物料（含可用量）') + '</th><th class="u-w120">数量</th>' +
      (f.locationEnabled ? '<th class="u-w160">库位</th>' : '') +
      '<th class="u-w160">备注</th><th class="u-w90"></th></tr></thead><tbody id="ob_items">' + rows + '</tbody></table></div>' +
      '<div class="muted u-para u-fs11">' + (f.locked
        ? '本单由业务单据自动生成：物料、数量锁定；可调整仓库、领用人、客户' + (f.locationEnabled ? '、库位' : '') + '与备注；整笔变化请作废来源单据后重录。'
        : '出库成本由服务端按移动加权平均回填；库存不足会在过账时被拒绝，过账后不可撤销。成品无库存行，请走供货移交。' +
          '<br><b>选了客户</b> = 卖给/送给该客户：过账时货权转移，同时写客户仓入库（客户处库存与累计交付都会增加）；' +
          '<b>不选客户</b> = 内部领用 / 报废，只减我方库存。' +
          (_obIsSup ? '<br><b>本仓为供应商仓</b>：余额记录「采购发出量」（负数台账）；从本仓出库 = 继续向供应商发出，余额会继续变负，不会被库存不足拦截。' : '')) + '</div>', '1120px');
  }

  /** 该客户执行中的供货合同（缓存）：销售出库是**非合同销售**，合同货必须走移交。
   *  只取合同号、不取金额/明细 —— 仓管通常没有 supply:read，提示不该变成数据出口。 */
  function _custContracts(custId) {
    return (global.__whCustContracts && global.__whCustContracts[custId]) || [];
  }

  function _custContractHint(f) {
    if (f.biz_type !== 'sale_out' || !f.to_customer_id) return '';
    const list = _custContracts(f.to_customer_id);
    if (!list.length) return '';
    const nos = list.map(x => esc(x.contract_no || ('#' + x.id))).join('、');
    return '<div class="muted u-fs12 u-mb8">该客户有执行中供货合同：<b>' + nos + '</b>。' +
      '合同货请走「供货合同 → 移交」；<b>销售出库（非合同）</b>不会累计供货移交量、也不进入计价。</div>';
  }

  async function ensureCustContracts(cid) {
    if (!cid) return [];
    if (!global.__whCustContracts) global.__whCustContracts = {};
    if (!global.__whCustContracts[cid]) {
      try {
        global.__whCustContracts[cid] =
          await api('/warehouse/options/customer-contracts?customer_id=' + cid);
      } catch (e) { global.__whCustContracts[cid] = []; }
    }
    return global.__whCustContracts[cid];
  }

  async function onObCustomerChange() {
    collectObRows();
    await ensureCustContracts(S.form.to_customer_id);
    renderOutboundForm();
  }

  function collectObRows() {
    const trs = Array.from(document.querySelectorAll('#ob_items tr[data-row]'));
    S.form.rows = trs.map((tr, i) => ({
      material_id: tr.querySelector('.ob-mat')
        ? (Number(tr.querySelector('.ob-mat').value) || null)
        : ((S.form.rows[i] || {}).material_id || null),
      qty: tr.querySelector('.ob-qty').value,
      location_id: tr.querySelector('.ob-loc') ? (Number(tr.querySelector('.ob-loc').value) || null) : null,
      remark: tr.querySelector('.ob-rm').value,
      // 实物码不在 DOM 里（弹窗选择结果），必须原样带住；否则任何一次重渲染都会把码丢掉
      asset_ids: ((S.form.rows[i] || {}).asset_ids || []),
    }));
    S.form.biz_type = $('#ob_biz').value;
    // 节点下拉只在「项目领用」时存在：切走时保留原值（切回来不丢），但不清空 ——
    // 后端对非 project_out 不要求该字段，留着不影响。
    if ($('#ob_node')) S.form.project_node_id = Number($('#ob_node').value) || null;
    S.form.recipient = $('#ob_rcpt').value;
    S.form.to_customer_id = Number($('#ob_cust').value) || null;
    S.form.delivery_address = $('#ob_addr').value;
    S.form.warehouse_id = Number($('#ob_wh').value) || null;
  }

  async function onObWarehouseChange() {
    collectObRows();
    await hydrateOutboundContext();
    renderOutboundForm();
  }
  /** 切换业务类型：只有「项目领用」需要项目节点，切换后必须重渲染才能出现/隐藏该下拉。 */
  function onObBizChange() {
    collectObRows();
    renderOutboundForm();
  }
  function addObRow() { collectObRows(); S.form.rows.push(blankObRow()); renderOutboundForm(); }
  function delObRow(i) { collectObRows(); S.form.rows.splice(i, 1); if (!S.form.rows.length) S.form.rows.push(blankObRow()); renderOutboundForm(); }

  /** 换物料：该行已选的实物码属于旧物料，必须清空（否则后端报「资产不属于该物料」）。 */
  function onObMaterial(i) {
    collectObRows();
    if (S.form.rows[i]) S.form.rows[i].asset_ids = [];
    renderOutboundForm();
  }

  /** 一物一码出库的「选码」弹窗：只列**本仓 + 在库**的件。
   *  为什么必须逐件选：`_validate_asset_picks` 要求 len(asset_ids) == qty ——
   *  设备发哪台要留痕，售后问「那台去哪了」必须答得出，故不做 FIFO 代选。 */
  async function pickObAssets(i) {
    collectObRows();
    const row = S.form.rows[i];
    if (!row || !row.material_id) return _obErr('请先选择物料');
    let assets = [];
    try {
      assets = await api('/warehouse/assets?warehouse_id=' + S.form.warehouse_id +
        '&material_id=' + row.material_id + '&status=in_stock&limit=1000');
    } catch (e) { return _obErr('加载实物码失败：' + e.message); }
    if (!assets || !assets.length) return _obErr('该物料在本仓没有「在库」实物码，无法出库');
    const chosen = new Set(row.asset_ids || []);
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>选择实物码</b>' +
      '<span class="muted">勾几件就出几件（数量由所选码决定）</span><span class="fx1"></span>' +
      '<span class="muted">已选 <b id="ob_pick_n">' + chosen.size + '</b> 件</span></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th class="u-w40"></th><th>实物码</th>' +
      '<th>物料</th><th class="u-tar">成本单价</th><th>入库日期</th></tr></thead><tbody>' +
      assets.map(a => '<tr><td><input class="libtag-ck u-wauto ob-pick" type="checkbox" value="' + a.id + '"' +
        (chosen.has(Number(a.id)) ? ' checked' : '') +
        ' aria-label="选择 ' + escAttr(a.asset_code) + '"></td>' +
        '<td class="u-nowrap">' + esc(a.asset_code) + '</td>' +
        '<td>' + esc(a.material_code_snapshot || '') + ' ' + esc(a.material_name || '') + '</td>' +
        '<td class="u-tar">' + qm(a.unit_cost) + '</td>' +
        '<td>' + esc((a.inbound_at || '').slice(0, 10)) + '</td></tr>').join('') +
      '</tbody></table></div>' +
      '<div class="d-flex u-row-end u-gap10 u-mt12">' +
      '<button class="sm ghost" data-act="Warehouse.cancelObAssets">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.confirmObAssets" data-args="' +
      escAttr(JSON.stringify([i])) + '">确定</button></div>', '820px');
    // 勾选计数（纯显示，减少"我选了几件"的来回数）
    document.querySelectorAll('.ob-pick').forEach(cb => cb.addEventListener('change', () => {
      const n = document.getElementById('ob_pick_n');
      if (n) n.textContent = String(document.querySelectorAll('.ob-pick:checked').length);
    }));
  }

  function confirmObAssets(i) {
    // ⚠️ 不能再调 collectObRows()：此刻 #ob_items 已被选码弹窗替换，读到空表会把 S.form.rows 清空。
    const ids = Array.from(document.querySelectorAll('.ob-pick:checked'))
      .map(x => Number(x.value)).filter(Boolean);
    const row = S.form.rows[i];
    if (!row) return closeModal();
    row.asset_ids = ids;
    row.qty = ids.length;      // 数量 = 选了几件，与后端校验口径一致
    closeModal();
    renderOutboundForm();
  }

  function cancelObAssets() { closeModal(); renderOutboundForm(); }

  /** 出库单弹窗的字段级报错（2026-12-10）。弹窗内的 toast 曾被 `<dialog>` 遮住，
   *  用户看到的是"点保存没反应"；字段级红字不依赖层级。 */
  function _obErr(msg) {
    const box = document.getElementById('ob_err');
    if (box) { box.textContent = msg || ''; return; }
    if (msg) toast(msg);
  }

  async function saveOutbound() {
    collectObRows();
    const items = S.form.rows.filter(r => r.material_id).map(r => ({
      material_id: r.material_id, qty: Number(r.qty), location_id: r.location_id, remark: r.remark || null,
      asset_ids: (r.asset_ids && r.asset_ids.length) ? r.asset_ids : null,
    }));
    if (!S.form.warehouse_id) {
      return _obErr((S.whs && S.whs.length)
        ? '请选择仓库'
        : '还没有仓库：请先到「仓库设置」新建一个自有仓（并启用），再做出入库');
    }
    if (!items.length) return _obErr('至少填写一行明细');
    if (items.some(x => !(x.qty > 0))) return _obErr('明细数量必须大于 0');
    // R-0291 P3-B：项目领用必须选节点（服务端 400 兜底，这里先拦是为了给出可读的原因）
    if (S.form.biz_type === 'project_out' && !S.form.project_node_id) {
      return _obErr('「项目领用」必须选择项目节点 —— 节点带出所属合同与客户，否则货出了账无法归集');
    }
    // 合同 = 成本归集依据：项目可以无合同开工，但领用出库必须有（服务端 400 兜底）
    if (S.form.biz_type === 'project_out' && S.form.project_node_id) {
      const _node = (global.__whProjNodes || []).find(
        n => Number(n.id) === Number(S.form.project_node_id));
      if (_node && !_node.contract_id) {
        return _obErr('该项目未关联供货合同，无法归集成本：请先到「调试 → 项目树」为项目根补挂合同');
      }
    }
    // 一物一码行必须逐件指定（后端 _validate_asset_picks 同口径）；数量由选码派生，缺码必然被拒
    const _serialSet = new Set((S.form.avail || [])
      .filter(x => x.tracking_mode === 'serial').map(x => Number(x.material_id)));
    const _missing = S.form.rows.find(r => r.material_id && _serialSet.has(Number(r.material_id))
      && !(r.asset_ids && r.asset_ids.length));
    if (_missing) {
      const m = (S.form.avail || []).find(x => Number(x.material_id) === Number(_missing.material_id)) || {};
      return _obErr('「' + (m.name || ('物料 #' + _missing.material_id)) + '」是一物一码：请点「选码」逐件指定出哪几台');
    }
    // R-0263：自有仓「销售出库」必须选客户（服务端同口径兜底；这里先拦是为了少一次往返）
    const w = S.whs.find(x => Number(x.id) === Number(S.form.warehouse_id));
    if (S.form.biz_type === 'sale_out' && !S.form.to_customer_id && w && (w.owner_type || 'self') === 'self') {
      return _obErr('销售出库（非合同）请选择客户；内部领用请把业务类型改成「项目领用」');
    }
    // 合同货误走销售出库 = 供货移交量与计价永久漏记；这里给一次明确确认（不硬拦：
    // 同一客户完全可能既买合同货、又买备件，硬拦会把正常业务挡死）。
    if (S.form.biz_type === 'sale_out' && S.form.to_customer_id) {
      const cid = S.form.to_customer_id;
      const list = await ensureCustContracts(cid);
      if (list.length) {
        const ok = await confirmOverlay(
          '该客户有执行中供货合同：' + list.map(x => x.contract_no || ('#' + x.id)).join('、') +
          '。\n\n合同货请走「供货合同 → 移交」；走销售出库不会累计供货移交量、也不进入计价。\n\n' +
          '确认按「非合同销售」继续出库？');
        if (!ok) return;
      }
    }
    _obErr('');
    try {
      if (S.form.id) {
        const body = {
          warehouse_id: S.form.warehouse_id,
          recipient: S.form.recipient || null, remark: S.form.remark || null,
          to_customer_id: S.form.to_customer_id,
          delivery_address: S.form.delivery_address.trim() || null,
          project_node_id: S.form.project_node_id || null,
          items,
        };
        await api('/warehouse/outbound/' + S.form.id, { method: 'PATCH', body: JSON.stringify(body) });
        closeModal(); toast('已保存', true);
      } else {
        await api('/warehouse/outbound', {
          method: 'POST',
          body: JSON.stringify({
            warehouse_id: S.form.warehouse_id, biz_type: S.form.biz_type,
            recipient: S.form.recipient || null, remark: S.form.remark || null,
            to_customer_id: S.form.to_customer_id,
            project_node_id: S.form.project_node_id || null,
            delivery_address: S.form.delivery_address.trim() || null, items,
          }),
        });
        closeModal(); toast('出库单已保存为草稿', true);
      }
      await renderOutbound();
    } catch (e) { _obErr('保存失败：' + e.message); }
  }

  async function postOutbound(id) {
    if (!await confirmOverlay('确认过账这张出库单？过账后将扣减库存，不能再修改。')) return;
    try { await api('/warehouse/outbound/' + id + '/post', { method: 'POST' }); toast('已过账', true); await renderOutbound(); }
    catch (e) { toast('过账失败：' + e.message); }
  }
  async function delOutbound(id) {
    if (!await confirmOverlay('删除这张草稿出库单？')) return;
    try { await api('/warehouse/outbound/' + id, { method: 'DELETE' }); toast('已删除', true); await renderOutbound(); }
    catch (e) { toast('删除失败：' + e.message); }
  }

  // ============================== 调拨 ==============================
  /** R-0297 D7：切换「含自动移动单」。默认关 —— 自动单（到货/移交生成）与人工调拨混着看容易误判。 */
  function toggleTrAll(el) {
    S.trAll = !!el.checked;
    S.trPage = 1;
    renderTransfer();
  }

  async function loadTransfer() {
    const p = new URLSearchParams();
    if (S.trStatus) p.set('status', S.trStatus);
    if (S.whId) p.set('warehouse_id', S.whId);
    if (S.trQ.trim()) p.set('q', S.trQ.trim());
    if (S.trAll) p.set('movement_type', 'all');   // R-0297 D7：默认只看人工调拨
    const qs = p.toString();
    const page = await apiPage('/warehouse/transfers' + (qs ? '?' + qs : ''), {
      limit: S.trPs, offset: Pager.offset(S.trPage, S.trPs),
    });
    const last = Pager.pages(page.total, S.trPs);
    if (S.trPage > last) { S.trPage = last; return loadTransfer(); }
    S.transfers = page.rows; S.trTotal = page.total;
  }

  async function renderTransfer() {
    const main = document.getElementById('wh_main');
    await loadTransfer();
    const rows = S.transfers.map(o => '<tr>' +
      '<td>' + esc(o.order_no) + '</td>' +
      // R-0297 D7：含自动单时要能区分来源，否则会把到货/移交生成的单当人工调拨看
      (S.trAll ? '<td class="u-fs11">' + esc(_MOVE_TYPE_LABELS[o.movement_type] || o.movement_type || '') + '</td>' : '') +
      '<td>' + esc(o.from_warehouse_name || '') + ' → ' + esc(o.to_warehouse_name || '') + '</td>' +
      '<td class="u-tar">' + qn(o.total_qty) + '</td>' +
      '<td class="u-tar">' + qm(o.total_amount) + '</td>' +
      '<td>' + stPill(o.status) + '</td>' +
      '<td class="muted u-fs11">' + dts(o.shipped_at) + '</td>' +
      '<td class="muted u-fs11">' + dts(o.received_at) + '</td>' +
      '<td class="">' +
        '<button class="sm ghost" data-act="Warehouse.openTransferDetail" data-args="' + escAttr(JSON.stringify([o.id])) + '">详情</button> ' +
        '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
          escAttr(JSON.stringify(['transfer', o.id])) + '">打印</button> ' +
        // H3：发运/签收会改动库存，按钮按 warehouse:post 控制（后端端点同步提升为 _POST）；
        //     删除草稿只改单据，仍按 warehouse:write，二者拆开避免误挡删除入口。
        (o.status === 'draft' && canPost() ?
          '<button class="sm primary" data-act="Warehouse.shipTransfer" data-args="' + escAttr(JSON.stringify([o.id])) + '">发出</button> ' : '') +
        (o.status === 'draft' && canWrite() && !o.source_id ?
          '<button class="sm ghost" data-act="Warehouse.delTransfer" data-args="' + escAttr(JSON.stringify([o.id])) + '">删除</button> ' : '') +
        // 2026-12-28（走查 M-13）：草稿补齐「编辑 / 作废」（与删除同为草稿可写，权限同 canWrite）
        (o.status === 'draft' && canWrite() && !o.source_id ?
          '<button class="sm ghost" data-act="Warehouse.openTransferForm" data-args="' + escAttr(JSON.stringify([o.id])) + '">编辑</button> ' +
          '<button class="sm ghost" data-act="Warehouse.voidTransfer" data-args="' + escAttr(JSON.stringify([o.id])) + '">作废</button> ' : '') +
        // 已发出/已接收不可作废：撤销请创建反向调拨单
        (o.status === 'shipped' && canPost() ?
          '<button class="sm primary" data-act="Warehouse.receiveTransfer" data-args="' + escAttr(JSON.stringify([o.id])) + '">接收</button> ' : '') +
      '</td></tr>').join('') || '<tr><td colspan="8" class="muted">暂无调拨单</td></tr>';

    main.innerHTML = '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="wh_f_wh" class="u-w200"><option value="">全部仓库</option>' + whOpts(S.whId, false) + '</select>' +
      '<select id="wh_f_st" class="u-w120">' + metaOpts('transfer_statuses', S.trStatus, true) + '</select>' +
      '<input id="wh_f_q" class="u-w200" placeholder="调拨单号" value="' + escAttr(S.trQ) + '">' +
      '<label class="d-flex u-aic u-g4 u-fs12"><input type="checkbox" class="libtag-ck u-wauto"' +
      (S.trAll ? ' checked' : '') + ' data-act="Warehouse.toggleTrAll" data-ev="change" data-args="[&quot;$el&quot;]"> 含自动单</label>' +
      '<button class="sm" data-act="Warehouse.applyTransferFilter">查询</button>' +
      '<span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Warehouse.openTransit">在途明细</button>' +
      (canWrite() ? '<button class="sm primary" data-act="Warehouse.openTransferForm">新建调拨单</button>' : '') +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>单号</th>' + (S.trAll ? '<th>类型</th>' : '') +
      '<th>调出 → 调入</th><th class="u-tar">数量</th><th class="u-tar">成本金额</th>' +
      '<th>状态</th><th>发出时间</th><th>接收时间</th><th>操作</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_tr_pager"></div>' +
      '<div class="muted u-para u-fs11">标准档：发出后货物进入「在途」（源仓已扣、目标仓未加）；接收后才计入目标仓。已接收的调拨单不可作废，需反向调拨。</div>';

    if (global.Pager) Pager.render($('#wh_tr_pager'), {
      page: S.trPage, pageSize: S.trPs, total: S.trTotal,
      storageKey: 'warehouse_transfer',
      onChange: function (v) { S.trPage = v.page; S.trPs = v.pageSize; renderTransfer(); },
    });
  }

  async function applyTransferFilter() {
    S.whId = $('#wh_f_wh').value; S.trStatus = $('#wh_f_st').value; S.trQ = $('#wh_f_q').value;
    S.trPage = 1;
    await renderTransfer();
  }

  // 移动单类型标签：合同页的「仓库单号」会跳到任意类型（采购入库/交付出库/调拨/组装），
  // 而本页签默认叫「调拨」——不标出来，用户会以为打开错了单。
  const MV_TYPE_LABEL = { transfer: "调拨", procurement: "采购入库", delivery: "交付出库", assembly: "组装" };

  async function openTransferDetail(id) {
    let o;
    try { o = await api('/warehouse/transfers/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    const items = o.items.map((x, i) => '<tr><td>' + (i + 1) + '</td><td>' + esc(x.material_code + ' ' + x.material_name) +
      '</td><td>' + esc(x.from_location_code || '—') + ' → ' + esc(x.to_location_code || '—') + '</td>' +
      '<td class="u-tar">' + qn(x.qty) + '</td><td class="u-tar">' + qm(x.unit_cost) + '</td>' +
      '<td class="u-tar">' + qm(x.amount) + '</td></tr>').join('');
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + esc(o.order_no) + '</b>' +
      (MV_TYPE_LABEL[o.movement_type] ? '<span class="muted">' + MV_TYPE_LABEL[o.movement_type] + '</span>' : '') +
      stPill(o.status) +
      '<span class="muted">' + esc((o.from_warehouse_name || '') + ' → ' + (o.to_warehouse_name || '')) + '</span>' +
      '<span class="fx1"></span><button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
        escAttr(JSON.stringify(['transfer', o.id])) + '">打印</button>' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      (o.void_reason ? '<div class="muted u-mb10">作废原因：' + esc(o.void_reason) + '</div>' : '') +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>#</th><th>物料</th><th>库位</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">成本单价</th><th class="u-tar">成本金额</th></tr></thead><tbody>' +
      items + '</tbody></table></div>', '880px');
  }

  async function openTransit() {
    let rows = [], total = 0;
    try {
      const pg = await apiPage('/warehouse/transit', { limit: 500, offset: 0 });
      rows = pg.rows || []; total = pg.total || rows.length;
    } catch (e) { return toast('加载失败：' + e.message); }
    const tr = rows.map(x => '<tr><td>' + esc(x.order_no) + '</td>' +
      '<td>' + esc(x.from_warehouse_name + ' → ' + x.to_warehouse_name) + '</td>' +
      '<td>' + esc(x.material_code + ' ' + x.material_name) + '</td>' +
      '<td class="u-tar">' + qn(x.qty) + '</td><td class="u-tar">' + qm(x.amount) + '</td>' +
      '<td class="muted u-fs11">' + dts(x.shipped_at) + '</td></tr>').join('')
      || '<tr><td colspan="6" class="muted">当前没有在途货物</td></tr>';
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>在途明细</b><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>调拨单</th><th>路径</th><th>物料</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">成本金额</th><th>发出时间</th></tr></thead><tbody>' + tr + '</tbody></table></div>' +
      (total > rows.length
        ? '<div class="muted u-fs12 u-mt6">共 ' + total + ' 条在途，此处仅显示前 ' + rows.length + ' 条。</div>'
        : ''), '980px');
  }

  function blankTrRow() { return { material_id: null, qty: '', from_location_id: null, to_location_id: null, remark: '' }; }

  async function openTransferForm(id) {
    S.form = {
      kind: 'transfer', id: null,
      from_warehouse_id: (S.whs.find(w => w.is_active && (w.owner_type || 'self') === 'self') || {}).id,
      to_warehouse_id: (S.whs.filter(w => w.is_active && (w.owner_type || 'self') === 'self')[1] || {}).id,
      remark: '', rows: [blankTrRow()],
      avail: [], fromLocs: [], toLocs: [], fromLocEnabled: false, toLocEnabled: false,
    };
    // 2026-12-28（走查 M-13）：传 id = 编辑草稿调拨单（后端 PATCH /warehouse/transfers/{id} 早已支持）
    if (id) {
      try {
        const o = await api('/warehouse/transfers/' + id);
        S.form = {
          kind: 'transfer', id: o.id,
          from_warehouse_id: o.from_warehouse_id, to_warehouse_id: o.to_warehouse_id,
          remark: o.remark || '',
          rows: (o.items && o.items.length ? o.items.map(x => ({
            material_id: x.material_id, qty: x.qty,
            from_location_id: x.from_location_id || null, to_location_id: x.to_location_id || null,
            remark: x.remark || '',
          })) : [blankTrRow()]),
          avail: [], fromLocs: [], toLocs: [], fromLocEnabled: false, toLocEnabled: false,
        };
      } catch (e) { return toast('加载失败：' + e.message); }
    }
    await hydrateTransferContext();
    renderTransferForm();
  }

  async function hydrateTransferContext() {
    const f = S.form;
    const fw = S.whs.find(x => Number(x.id) === Number(f.from_warehouse_id));
    const tw = S.whs.find(x => Number(x.id) === Number(f.to_warehouse_id));
    f.fromLocEnabled = !!(fw && fw.location_enabled);
    f.toLocEnabled = !!(tw && tw.location_enabled);
    f.avail = fw ? await api('/warehouse/stock/materials?warehouse_id=' + fw.id + '&limit=1000') : [];
    f.fromLocs = f.fromLocEnabled ? await api('/warehouse/locations?warehouse_id=' + fw.id + '&active=true&limit=500') : [];
    f.toLocs = f.toLocEnabled ? await api('/warehouse/locations?warehouse_id=' + tw.id + '&active=true&limit=500') : [];
  }

  function renderTransferForm() {
    const f = S.form;
    const rows = f.rows.map((r, i) => '<tr data-row="' + i + '">' +
      '<td><select class="tr-mat u-w320" name="tr_material" aria-label="物料">' + availOpts(r.material_id) + '</select></td>' +
      '<td><input class="tr-qty u-w100" name="tr_qty" aria-label="数量" type="number" step="0.0001" min="0" value="' + escAttr(r.qty) + '"></td>' +
      (f.fromLocEnabled ? '<td><select class="tr-floc u-w120" name="tr_from_location" aria-label="调出库位">' + srcLocOpts(r.from_location_id) + '</select></td>' : '') +
      (f.toLocEnabled ? '<td><select class="tr-tloc u-w120" name="tr_to_location" aria-label="调入库位">' + dstLocOpts(r.to_location_id) + '</select></td>' : '') +
      '<td><input class="tr-rm u-w160" name="tr_remark" aria-label="备注" value="' + escAttr(r.remark || '') + '"></td>' +
      '<td><button class="sm ghost" title="删除本行" data-act="Warehouse.delTrRow" data-args="' + escAttr(JSON.stringify([i])) + '">删</button></td>' +
      '</tr>').join('');

    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + (f.id ? '编辑调拨单' : '新建调拨单') + '</b><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.saveTransfer">保存草稿</button></div>' +
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<label class="d-flex u-g6 u-aic">调出 <select id="tr_fw" class="u-w200" data-ev="change" data-act="Warehouse.onTransferWarehouseChange">' +
        whOpts(f.from_warehouse_id, true, true) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">调入 <select id="tr_tw" class="u-w200" data-ev="change" data-act="Warehouse.onTransferWarehouseChange">' +
        // 调入排除调出仓（2026-12-10）：同仓调拨保存时必被拒，列出来只是让人白选一次
        whOpts(f.to_warehouse_id, true, true, f.from_warehouse_id) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">备注 <input id="tr_remark" class="u-w220" value="' + escAttr(f.remark || '') + '"></label>' +
      '<span class="fx1"></span><button class="sm ghost" data-act="Warehouse.addTrRow">添加明细行</button></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>物料（源仓可用量）</th><th class="u-w120">数量</th>' +
      (f.fromLocEnabled ? '<th class="u-w120">调出库位</th>' : '') +
      (f.toLocEnabled ? '<th class="u-w120">调入库位</th>' : '') +
      '<th class="u-w160">备注</th><th class="u-w90"></th></tr></thead><tbody id="tr_items">' + rows + '</tbody></table></div>' +
      '<div class="muted u-para u-fs11">成本随货走：发出时按源仓加权单价锁定，接收时按同一金额入目标仓。</div>', '980px');
  }

  function srcLocOpts(sel) {
    return '<option value="">—</option>' + (S.form.fromLocs || []).map(l =>
      '<option value="' + l.id + '"' + (Number(sel) === Number(l.id) ? ' selected' : '') + '>' + esc(l.code) + '</option>').join('');
  }
  function dstLocOpts(sel) {
    return '<option value="">—</option>' + (S.form.toLocs || []).map(l =>
      '<option value="' + l.id + '"' + (Number(sel) === Number(l.id) ? ' selected' : '') + '>' + esc(l.code) + '</option>').join('');
  }

  function collectTrRows() {
    const trs = Array.from(document.querySelectorAll('#tr_items tr[data-row]'));
    S.form.rows = trs.map(tr => ({
      material_id: Number(tr.querySelector('.tr-mat').value) || null,
      qty: tr.querySelector('.tr-qty').value,
      from_location_id: tr.querySelector('.tr-floc') ? (Number(tr.querySelector('.tr-floc').value) || null) : null,
      to_location_id: tr.querySelector('.tr-tloc') ? (Number(tr.querySelector('.tr-tloc').value) || null) : null,
      remark: tr.querySelector('.tr-rm').value,
    }));
    S.form.from_warehouse_id = Number($('#tr_fw').value) || null;
    S.form.to_warehouse_id = Number($('#tr_tw').value) || null;
    if ($('#tr_remark')) S.form.remark = $('#tr_remark').value;
  }

  async function onTransferWarehouseChange() {
    collectTrRows();
    await hydrateTransferContext();
    renderTransferForm();
  }
  function addTrRow() { collectTrRows(); S.form.rows.push(blankTrRow()); renderTransferForm(); }
  function delTrRow(i) { collectTrRows(); S.form.rows.splice(i, 1); if (!S.form.rows.length) S.form.rows.push(blankTrRow()); renderTransferForm(); }

  async function saveTransfer() {
    collectTrRows();
    const f = S.form;
    if (!f.from_warehouse_id || !f.to_warehouse_id) return toast('请选择调出与调入仓库');
    if (Number(f.from_warehouse_id) === Number(f.to_warehouse_id)) return toast('调出与调入仓库不能相同');
    const items = f.rows.filter(r => r.material_id).map(r => ({
      material_id: r.material_id, qty: Number(r.qty),
      from_location_id: r.from_location_id, to_location_id: r.to_location_id, remark: r.remark || null,
    }));
    if (!items.length) return toast('至少填写一行明细');
    if (items.some(x => !(x.qty > 0))) return toast('明细数量必须大于 0');
    try {
      const payload = { from_warehouse_id: f.from_warehouse_id, to_warehouse_id: f.to_warehouse_id, remark: f.remark || null, items };
      if (f.id) {
        await api('/warehouse/transfers/' + f.id, { method: 'PATCH', body: JSON.stringify(payload) });
        closeModal(); toast('调拨单已保存', true);
      } else {
        await api('/warehouse/transfers', { method: 'POST', body: JSON.stringify(payload) });
        closeModal(); toast('调拨单已保存（草稿）；点「发出」后进入在途', true);
      }
      await renderTransfer();
    } catch (e) { toast('保存失败：' + e.message); }
  }

  async function shipTransfer(id) {
    if (!canPost()) { toast('你没有过账权限（warehouse:post）'); return; }
    if (!await confirmOverlay('确认发出？发出后源仓立即扣减，货物进入在途。')) return;
    try { await api('/warehouse/transfers/' + id + '/ship', { method: 'POST' }); toast('已发出，货物在途', true); await renderTransfer(); }
    catch (e) { toast('发出失败：' + e.message); }
  }
  async function receiveTransfer(id) {
    if (!canPost()) { toast('你没有过账权限（warehouse:post）'); return; }
    if (!await confirmOverlay('确认接收？接收后货物计入目标仓。')) return;
    try { await api('/warehouse/transfers/' + id + '/receive', { method: 'POST' }); toast('已接收', true); await renderTransfer(); }
    catch (e) { toast('接收失败：' + e.message); }
  }
  async function voidTransfer(id) {
    const reason = await promptDialog('作废原因（必填）');
    if (reason == null) return;
    if (!String(reason).trim()) return toast('作废原因不能为空');
    try { await api('/warehouse/transfers/' + id + '/void', { method: 'POST', body: JSON.stringify({ reason: String(reason).trim() }) }); toast('已作废', true); await renderTransfer(); }
    catch (e) { toast('作废失败：' + e.message); }
  }
  async function delTransfer(id) {
    if (!await confirmOverlay('删除这张草稿调拨单？')) return;
    try { await api('/warehouse/transfers/' + id, { method: 'DELETE' }); toast('已删除', true); await renderTransfer(); }
    catch (e) { toast('删除失败：' + e.message); }
  }

  // ============================== 盘点 ==============================
  async function loadStocktake() {
    const p = new URLSearchParams();
    if (S.whId) p.set('warehouse_id', S.whId);
    if (S.stStatus) p.set('status', S.stStatus);
    const qs = p.toString();
    const page = await apiPage('/warehouse/stocktakes' + (qs ? '?' + qs : ''), {
      limit: S.stPs, offset: Pager.offset(S.stPage, S.stPs),
    });
    const last = Pager.pages(page.total, S.stPs);
    if (S.stPage > last) { S.stPage = last; return loadStocktake(); }
    S.stocktakes = page.rows; S.stTotal = page.total;
  }

  async function renderStocktake() {
    const main = document.getElementById('wh_main');
    await loadStocktake();
    const rows = S.stocktakes.map(o => '<tr>' +
      '<td>' + esc(o.order_no) + '</td>' +
      '<td>' + esc(o.warehouse_name || '') + '</td>' +
      '<td>' + (o.scope_type === 'all' ? '全仓' : '按范围') + '</td>' +
      '<td class="u-tar">' + o.total_items + '</td>' +
      '<td class="u-tar">' + o.diff_items + '</td>' +
      '<td>' + stPill(o.status) + '</td>' +
      '<td class="muted u-fs11">' + dts(o.counted_at) + '</td>' +
      '<td class="muted u-fs11">' + dts(o.posted_at) + '</td>' +
      '<td class="">' +
        '<button class="sm ghost" data-act="Warehouse.openStocktakeDetail" data-args="' + escAttr(JSON.stringify([o.id])) + '">详情</button> ' +
        '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
          escAttr(JSON.stringify(['stocktake', o.id])) + '">打印</button> ' +
        '<button class="sm ghost" data-act="Warehouse.exportStocktake" data-args="' + escAttr(JSON.stringify([o.id])) + '">导出</button> ' +
        ((o.status === 'draft' || o.status === 'counting' || o.status === 'recheck') && canWrite() ?
          '<button class="sm primary" data-act="Warehouse.openStocktakeWorkbench" data-args="' +
            escAttr(JSON.stringify([o.id])) + '">盘点工作台</button> ' : '') +
        ((o.status === 'counting' || o.status === 'recheck') && canWrite() ?
          '<button class="sm ghost" data-act="Warehouse.openCountForm" data-args="' + escAttr(JSON.stringify([o.id, o.status])) + '">' +
            (o.status === 'counting' ? '按物料录数' : '复盘录数') + '</button> ' : '') +
        ((o.status === 'counting' || o.status === 'recheck') && canAdjust() ?
          '<button class="sm primary" data-act="Warehouse.postStocktake" data-args="' + escAttr(JSON.stringify([o.id])) + '">审核调账</button> ' : '') +
        ((o.status === 'counting' || o.status === 'recheck') && canWrite() ?
          '<button class="sm ghost" data-act="Warehouse.voidStocktake" data-args="' + escAttr(JSON.stringify([o.id])) + '">作废</button> ' : '') +
      '</td></tr>').join('') || '<tr><td colspan="9" class="muted">暂无盘点单</td></tr>';

    main.innerHTML = '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
      '<select id="wh_f_wh" class="u-w200"><option value="">全部仓库</option>' + whOpts(S.whId, false) + '</select>' +
      '<select id="wh_f_st" class="u-w120">' + metaOpts('stocktake_statuses', S.stStatus, true) + '</select>' +
      '<button class="sm" data-act="Warehouse.applyStocktakeFilter">查询</button>' +
      '<span class="fx1"></span>' +
      (canWrite() ? '<button class="sm primary" data-act="Warehouse.openStocktakeForm">发起盘点</button>' : '') +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>单号</th><th>仓库</th><th>范围</th><th class="u-tar">盘点项</th><th class="u-tar">差异项</th>' +
      '<th>状态</th><th>初盘时间</th><th>调账时间</th><th>操作</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div id="wh_st_pager"></div>' +
      '<div class="muted u-para u-fs11">启动盘点即冻结账面快照；调账前会校验当前库存是否仍等于快照，期间若发生出入库会拒绝调账（防静默覆盖）。</div>';

    if (global.Pager) Pager.render($('#wh_st_pager'), {
      page: S.stPage, pageSize: S.stPs, total: S.stTotal,
      storageKey: 'warehouse_stocktake',
      onChange: function (v) { S.stPage = v.page; S.stPs = v.pageSize; renderStocktake(); },
    });
  }

  async function applyStocktakeFilter() {
    S.whId = $('#wh_f_wh').value; S.stStatus = $('#wh_f_st').value;
    S.stPage = 1;
    await renderStocktake();
  }

  /** 盘点表导出（R-0260）：明细 + 单头两张表，用于线下签字留档。 */
  function exportStocktake(id) {
    exportXlsx('/warehouse/stocktakes/' + id + '/export', '盘点表.xlsx');
  }

  async function openStocktakeDetail(id) {
    let o;
    try { o = await api('/warehouse/stocktakes/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    const items = o.items.map((x, i) => '<tr><td>' + (i + 1) + '</td><td>' + esc(x.material_code + ' ' + x.material_name) +
      '</td><td>' + esc(x.location_code || '—') + '</td>' +
      '<td class="u-tar">' + qn(x.book_qty) + '</td><td class="u-tar">' + qn(x.count_qty) + '</td>' +
      '<td class="u-tar">' + qn(x.recheck_qty) + '</td><td class="u-tar">' + qn(x.final_qty) + '</td>' +
      '<td class="u-tar ' + (Number(x.diff_qty) < 0 ? 'c-red' : (Number(x.diff_qty) > 0 ? 'c-green' : '')) + '">' +
        (Number(x.diff_qty) > 0 ? '+' : '') + qn(x.diff_qty) + '</td>' +
      '<td class="u-tar">' + qm(x.diff_amount) + '</td>' +
      '<td class="muted">' + esc(x.diff_reason || '') + '</td></tr>').join('');
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + esc(o.order_no) + '</b>' + stPill(o.status) +
      '<span class="muted">' + esc(o.warehouse_name || '') + ' · ' + (o.scope_type === 'all' ? '全仓' : '按范围') + '</span>' +
      '<span class="fx1"></span><button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
        escAttr(JSON.stringify(['stocktake', o.id])) + '">打印</button>' +
      '<button class="sm ghost" data-act="Warehouse.exportStocktake" data-args="' +
        escAttr(JSON.stringify([o.id])) + '">导出 Excel</button>' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>#</th><th>物料</th><th>库位</th>' +
      '<th class="u-tar">账面</th><th class="u-tar">初盘</th><th class="u-tar">复盘</th><th class="u-tar">最终</th>' +
      '<th class="u-tar">差异</th><th class="u-tar">差异金额</th><th>原因</th></tr></thead><tbody>' + items + '</tbody></table></div>', '1120px');
  }

  let _stMats = [];
  async function openStocktakeForm() {
    // F4-06：盘点只能盘我方实体仓（自有 + 非虚拟 + 启用；与组装/组装下拉同口径）
    const active = _assemblyWhList();
    if (!active.length) return toast('没有可盘点的我方实体仓（需为自有、非虚拟且已启用）');
    _stMats = [];
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>发起盘点</b><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.createStocktake">启动盘点</button></div>' +
      '<div class="d-flex u-g10 u-fww u-mb10">' +
      '<label class="d-flex u-g6 u-aic">仓库 <select id="st_wh" class="u-w200" data-ev="change" data-act="Warehouse.onStWarehouseChange">' +
        _assemblyWhOpts((active[0] || {}).id) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">范围 <select id="st_scope" class="u-w160" data-ev="change" data-act="Warehouse.onStScopeChange">' +
        '<option value="all">全仓</option><option value="partial">按物料</option></select></label>' +
      '</div><div id="st_mats_box" class="hidden u-mb10">' +
      '<div class="muted u-fs12 u-mb6">只盘选中的物料（不选则等于全仓）</div>' +
      '<select id="st_mats" multiple size="6" class="w100"></select></div>' +
      '<div class="muted u-para u-fs11">启动后立即冻结账面快照，此后发生的出入库不会改变本单差异口径；但调账时会校验库存是否被改动。</div>', '720px');
    await loadStMaterials();
  }

  async function loadStMaterials() {
    const wid = $('#st_wh') ? $('#st_wh').value : '';
    if (!wid) return;
    try { _stMats = await api('/warehouse/stock/materials?warehouse_id=' + wid + '&limit=1000'); } catch (e) { _stMats = []; }
    const sel = document.getElementById('st_mats');
    if (sel) {
      const seen = {};
      sel.innerHTML = _stMats.filter(m => { if (seen[m.material_id]) return false; seen[m.material_id] = 1; return true; })
        .map(m => '<option value="' + m.material_id + '">' + esc(m.code + ' · ' + m.name + '（' + qn(m.qty) + '）') + '</option>').join('');
    }
  }
  function onStWarehouseChange() { loadStMaterials(); }
  function onStScopeChange() {
    const p = $('#st_scope').value === 'partial';
    document.getElementById('st_mats_box').classList.toggle('hidden', !p);
  }

  async function createStocktake() {
    const wid = Number($('#st_wh').value) || null;
    const scope = $('#st_scope').value;
    if (!wid) return toast('请选择仓库');
    const mats = scope === 'partial'
      ? Array.from(document.getElementById('st_mats').selectedOptions).map(o => Number(o.value)) : null;
    if (scope === 'partial' && (!mats || !mats.length)) return toast('按物料盘点时请至少选择一个物料');
    try {
      // WP13-A：单请求原子发起（校验全在写前；失败不留草稿、弹窗保持原输入）
      const st = await api('/warehouse/stocktakes/quick-start', {
        method: 'POST',
        body: JSON.stringify({ warehouse_id: wid, scope_type: scope, material_ids: mats }),
      });
      closeModal(); toast('盘点已启动，请录入实盘数', true);
      await openCountForm(st.id, 'counting');
    } catch (e) { toast('发起失败：' + ((e && e.message) || '未知错误')); }
  }




  // ============================== 客户退回（R-0309） ==============================
  // 后端：POST /warehouse/returns（客户仓 → 自有仓，一步过账，单据是 transfer/return）。
  // 两种物料：一物一码逐件选（必须是该客户已交付的件）；
  // 数量记账按数量填：处置「可用」直接入可用库存，「待检」入待检量台账（检验放行后才可用，2026-12-28 M-15）。
  // kind = 'customer'（客户退回：客户仓→自有仓）| 'supplier'（采购退货：自有仓→供应商仓，R-0325）
  let _ret = null;   // { kind, party_id, wh_id, rows:[{material_id, qty, asset_ids:[]}], remark }
  let _retMatErrShown = false;   // 物料候选加载失败只 toast 一次（行内仍保留错误项）

  async function renderReturns() {
    if (!_ret) {
      _ret = {
        kind: 'customer',
        customer_id: null,
        supplier_id: null,
        to_warehouse_id: S.whId ? Number(S.whId) : ((S.whs.find(w => w.owner_type === 'self' && !w.is_virtual) || {}).id),
        rows: [blankRetRow()], remark: '',
      };
    }
    const isSup = _ret.kind === 'supplier';
    // 2026-12-28（走查 H-09）：目标仓若启用库位管理（或停用/非自有）不能用于退回 —— 清空重选
    if (_ret.to_warehouse_id) {
      const _rw = (S.whs || []).find(w => Number(w.id) === Number(_ret.to_warehouse_id));
      if (!_rw || !_rw.is_active || (_rw.owner_type || 'self') !== 'self' || _rw.location_enabled) {
        _ret.to_warehouse_id = null;
      }
    }
    let parties = [];
    let partyErr = '';
    try {
      parties = await api(isSup ? '/warehouse/options/suppliers' : '/warehouse/options/customers');
    } catch (e) { partyErr = (e && e.message) || '加载失败'; }
    const cur = Number(isSup ? _ret.supplier_id : _ret.customer_id) || 0;
    const custOpts = parties.map(c => '<option value="' + c.id + '"' + (cur === c.id ? ' selected' : '') + '>' +
      esc((c.code || '') + ' ' + (c.name || '')) + '</option>').join('');
    const rowHtml = _ret.rows.map((r, i) => _retRowHtml(r, i)).join('');
    $('#wh_main').innerHTML =
      '<div class="card u-p12">' +
        '<div class="d-flex u-g10 u-aic u-mb6">' +
          '<span class="sec-title u-mb0">' + (isSup ? '采购退货' : '客户退回') + '</span>' +
          '<button class="sm ' + (isSup ? 'ghost' : 'primary') + '" data-act="Warehouse.switchRetKind" data-args="[&quot;customer&quot;]">客户退回</button>' +
          '<button class="sm ' + (isSup ? 'primary' : 'ghost') + '" data-act="Warehouse.switchRetKind" data-args="[&quot;supplier&quot;]">采购退货</button>' +
        '</div>' +
        '<div class="muted u-fs12 u-mb8">' + (isSup
          ? '采购退货：自有仓扣减 → 供应商仓增加（供应商仓余额是累计销售额，退货让它向 0 靠近）。'
          + '只支持数量记账物料；一物一码退供应商需先走报废/拆解。'
          : '退回单立即过账：客户仓扣减 → 目的仓入库（或待检量）。'
          + '一物一码物料必须逐件选择（只能选该客户已交付的件）；数量物料按数量登记：'
          + '处置「可用」直接进可用库存，处置「待检」进入待检量台账（不计入可用，需在库存总览「检验放行」后才可出库/调拨/组装）。') + '</div>' +
        (partyErr
          ? '<div class="err u-mb6">' + (isSup ? '供应商' : '客户') + '候选加载失败：' + esc(partyErr) +
            ' <button class="sm ghost" data-act="Warehouse.renderReturns">重试</button></div>'
          : '') +
        '<div class="d-flex u-g10 u-aic u-fww">' +
          '<label class="u-fs12">' + (isSup ? '供应商' : '客户') + '</label><select id="rt_cust" class="u-w220"' +
            ' data-act="Warehouse.onRetCustomer" data-ev="change" data-args="[&quot;$el&quot;]">' +
            '<option value="">' + (partyErr ? '加载失败' : (isSup ? '请选择供应商' : '请选择客户')) + '</option>' + custOpts + '</select>' +
          '<label class="u-fs12">' + (isSup ? '退货出库仓' : '退回入库仓') + '</label><select id="rt_wh" class="u-w200"' +
            ' data-act="Warehouse.onRetWh" data-ev="change" data-args="[&quot;$el&quot;]">' +
            (whOpts(_ret.to_warehouse_id, true, true, null, true) ||
              '<option value="">（无可用仓库：启用了库位管理的仓库不支持退回，请先关闭库位管理）</option>') + '</select>' +
        '</div>' +
        '<div class="u-mt10"><table class="tbl"><thead><tr>' +
          '<th class="u-w320">物资</th><th class="u-w120">数量</th><th>实物码（一物一码必选）</th>' +
          '<th class="u-w120">处置</th><th class="u-w90"></th></tr></thead><tbody id="rt_rows">' + rowHtml + '</tbody></table></div>' +
        '<div class="d-flex u-g10 u-mt10 u-aic">' +
          '<button class="sm ghost" data-act="Warehouse.addRetRow">+ 加一行</button>' +
          '<span class="fx1"></span>' +
          '<label class="u-fs12">备注</label><input id="rt_remark" class="u-w320" value="' + escAttr(_ret.remark || '') + '">' +
          ((canWrite() && canPost())
            ? '<button class="sm primary" data-act="Warehouse.submitReturn">提交退回</button>'
            : '<button class="sm primary" disabled title="' + escAttr(!canWrite() ? '还需：仓库制单权限（warehouse:write）' : '还需：仓库过账权限（warehouse:post）') + '">提交退回</button>' +
              '<span class="muted u-fs12">' + (!canWrite() ? '还需：仓库制单权限（warehouse:write）' : '退货一步过账需要仓库过账权限（warehouse:post）') + '</span>') +
        '</div>' +
      '</div>';
    await Promise.all(_ret.rows.map((_, i) => loadRetRowOptions(i)));
  }

  // 选客户不重渲染（只记状态）：重渲染会重建下拉，把用户刚选的客户丢掉。
  function onRetCustomer(el) {
    if (_ret.kind === 'supplier') _ret.supplier_id = Number(el.value) || null;
    else _ret.customer_id = Number(el.value) || null;
  }

  function switchRetKind(k) {
    if (_ret.kind === k) return;
    _ret.kind = k;
    _ret.customer_id = null;
    _ret.supplier_id = null;
    renderReturns();
  }
  // 同理记住目的仓：选物资会重渲染（否则客户会丢），重渲染时仓库也会被重建回默认值
  function onRetWh(el) { _ret.to_warehouse_id = Number(el.value) || null; }
  function onRetDisp(el) {
    // F4-09：处置选择写回行模型 —— 此前只存在于 DOM，选物资/加行重渲染后丢回默认「可用」
    const tr = el.closest('tr'); const i = tr ? Number(tr.getAttribute('data-ri')) : -1;
    if (_ret && _ret.rows[i]) _ret.rows[i].disposition = (el.value === 'inspect') ? 'inspect' : 'usable';
  }

  function blankRetRow() { return { material_id: null, qty: 1, asset_ids: [], disposition: 'usable' }; }

  function _retRowHtml(r, i) {
    const isSup = _ret.kind === 'supplier';
    const dis = (r.disposition === 'inspect') ? 'inspect' : 'usable';
    // F4-09：采购退货按数量退（无「客户已交付码」可选）⇒ 隐藏选码与处置列；客户退回的处置值按行模型回显
    const codeCell = isSup
      ? '<span class="muted u-fs12" title="采购退货按数量退回，不需要选实物码">—</span>'
      : '<span class="rt-codes muted u-fs12">' + (r.asset_ids && r.asset_ids.length ? esc(r.asset_ids.join(', ')) : '—') + '</span> ' +
        '<button class="sm ghost" data-act="Warehouse.pickReturnAssets" data-args="' +
          escAttr(JSON.stringify([i])) + '">选码</button>';
    const dispCell = isSup
      ? '<span class="muted u-fs12" title="采购退货不区分处置">—</span>'
      : '<select class="rt-disp u-w100" data-act="Warehouse.onRetDisp" data-ev="change" data-args="[&quot;$el&quot;]">' +
        '<option value="usable"' + (dis === 'usable' ? ' selected' : '') + '>可用</option>' +
        '<option value="inspect"' + (dis === 'inspect' ? ' selected' : '') + '>待检</option></select>';
    return '<tr data-ri="' + i + '">' +
      '<td><select class="rt-mat u-w320" data-act="Warehouse.onRetMaterial" data-ev="change" data-args="[&quot;$el&quot;]"></select></td>' +
      '<td><input class="rt-qty u-w100" type="number" min="0" step="0.0001" value="' + escAttr(String(r.qty)) + '"' +
        (r.asset_ids && r.asset_ids.length ? ' readonly title="按所选实物码计数"' : '') + '></td>' +
      '<td>' + codeCell + '</td>' +
      '<td>' + dispCell + '</td>' +
      '<td><button class="sm ghost" data-act="Warehouse.delRetRow" data-args="' +
        escAttr(JSON.stringify([i])) + '">删除</button></td></tr>';
  }

  async function loadRetRowOptions(i) {
    const sel = document.querySelectorAll('.rt-mat')[i];
    if (!sel) return;
    let all = [];
    let err = null;
    try { all = await api('/materials/options?limit=1000&include_inactive=1'); }
    catch (e) { err = (e && e.message) || '加载失败'; }
    if (err) {
      sel.innerHTML = '<option value="">物料候选加载失败：' + esc(err) + '</option>';
      if (!_retMatErrShown) { _retMatErrShown = true; toast('物料候选加载失败：' + err); }
      return;
    }
    const r = _ret.rows[i];
    sel.innerHTML = '<option value="">请选择物资</option>' + all.map(m =>
      '<option value="' + m.id + '"' + (Number(r.material_id) === m.id ? ' selected' : '') + '>' +
      esc((m.code || '') + ' ' + (m.name || '') + (m.tracking_mode === 'serial' ? '（一物一码）' : '') +
        (m.is_active === false ? '（停用）' : '')) + '</option>').join('');
  }

  function onRetMaterial(el) {
    const i = Number(el.closest('tr').getAttribute('data-ri'));
    _ret.rows[i].material_id = el.value ? Number(el.value) : null;
    _ret.rows[i].asset_ids = [];
    renderReturns();
  }

  function addRetRow() { _ret.rows.push(blankRetRow()); renderReturns(); }
  function delRetRow(i) { _ret.rows.splice(i, 1); if (!_ret.rows.length) _ret.rows.push(blankRetRow()); renderReturns(); }

  async function pickReturnAssets(i) {
    // F4-09：采购退货模式不走「客户已交付选码」（此前把供应商 id 当 customer_id 查 → 恒空）
    if (_ret.kind === 'supplier') return toast('采购退货按数量退回，不需要选实物码');
    const r = _ret.rows[i];
    const custId = Number($('#rt_cust').value) || _ret.customer_id;
    if (!custId) return toast('请先选择客户');
    if (!r.material_id) return toast('请先选择物资');
    const list = await api('/warehouse/assets?customer_id=' + custId + '&material_id=' + r.material_id + '&status=delivered&limit=500')
      .catch(() => []);
    if (!list.length) return toast('该客户没有这件物资的已交付实物（不可退）');
    const rows = list.map(a => '<label class="d-flex u-aic u-g4 u-mb4">' +
      '<input type="checkbox" class="rt-ck libtag-ck u-wauto" value="' + a.id + '"' +
      (r.asset_ids.includes(a.id) ? ' checked' : '') + '> ' + esc(a.asset_code) +
      '<span class="muted u-fs11">' + esc(a.material_name || '') + '</span></label>').join('');
    openModal('<div class="sec-title">选择要退回的实物（' + list.length + ' 件已交付）</div>' +
      '<div class="u-scroll">' + rows + '</div>' +
      '<div class="d-flex u-row-end u-gap10 u-mt10">' +
      '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.confirmReturnAssets" data-args="' +
        escAttr(JSON.stringify([i, custId])) + '">确定</button></div>');
  }

  function confirmReturnAssets(i, custId) {
    const ids = Array.from(document.querySelectorAll('.rt-ck:checked')).map(x => Number(x.value));
    _ret.rows[i].asset_ids = ids;
    _ret.rows[i].qty = ids.length || _ret.rows[i].qty;
    _ret.customer_id = Number(custId);
    closeModal();
    renderReturns();
  }

  async function submitReturn() {
    if (!canWrite()) return toast('还需要：仓库制单权限（warehouse:write）');
    if (!canPost()) return toast('退货一步过账需要仓库过账权限（warehouse:post）');
    const partyId = Number($('#rt_cust').value);
    const whId = Number($('#rt_wh').value);
    const isSup = _ret.kind === 'supplier';
    if (!partyId) return toast(isSup ? '请选择供应商' : '请选择客户');
    if (!whId) return toast(isSup ? '请选择退货出库仓' : '请选择退回入库仓');
    const items = [];
    for (let i = 0; i < _ret.rows.length; i++) {
      const r = _ret.rows[i];
      const qtyEl = document.querySelectorAll('.rt-qty')[i];
      const dispEl = document.querySelectorAll('.rt-disp')[i];
      if (!r.material_id) continue;
      const qty = r.asset_ids.length || Number(qtyEl.value) || 0;
      if (!(qty > 0)) return toast('第 ' + (i + 1) + ' 行数量必须大于 0');
      // F4-09：采购退货不发 disposition / asset_ids（只按数量退回）
      const item = { material_id: r.material_id, qty: qty };
      if (!isSup) item.disposition = (r.disposition === 'inspect') ? 'inspect' : (dispEl ? dispEl.value : 'usable');
      if (!isSup && r.asset_ids.length) item.asset_ids = r.asset_ids;
      items.push(item);
    }
    if (!items.length) return toast('请至少填写一行退回明细');
    try {
      // 采购退货：自有仓 → 供应商仓（R-0325）；客户退回：客户仓 → 自有仓
      const path = isSup ? '/warehouse/purchase-returns' : '/warehouse/returns';
      const body = isSup
        ? { supplier_id: partyId, from_warehouse_id: whId,
            remark: $('#rt_remark').value.trim() || null, items: items }
        : { customer_id: partyId, to_warehouse_id: whId,
            remark: $('#rt_remark').value.trim() || null, items: items };
      const res = await api(path, { method: 'POST', body: JSON.stringify(body) });
      _ret = null;
      toast('已退回，单号 ' + (res.order_no || ''), true);
      await renderReturns();
    } catch (e) { toast(e.message); }
  }

  // ============================== 同合同 SKU 转换（D8=B：入口在仓库组装/拆解页） ==============================
  // 权限双闸：warehouse:post（全局过账）+ 合同级 supply:write（按合同 can_write，兼容 GRANT-only）。
  // 后端仍独立校验；这里只做前端提示层，缺码禁用/明确原因，不静默空。
  function _skuContractOpts(list, sel, writableOnly){
    return list.map(c=>{
      const ok = c.can_write === true;
      return '<option value="'+c.id+'"'+(Number(sel)===Number(c.id)?' selected':'')+
        (ok?'':' disabled')+'>'+esc((c.contract_no||('#'+c.id))+(c.customer_name?' · '+c.customer_name:''))+
        (ok?'':'（无本合同编辑权限）')+'</option>';
    }).join('');
  }

  async function openSkuConversion(){
    if(!canPost()){ toast('还需：仓库过账权限（warehouse:post）'); return; }
    let list=[], loadErr='';
    try{ list = await api('/supply-contracts?limit=1000'); }
    catch(e){ loadErr = (e&&e.message)||'加载失败'; }
    if(loadErr){
      openModal('<div class="sec-title">同合同 SKU 转换</div>'+
        '<div class="err">供货合同列表加载失败：'+esc(loadErr)+'</div>'+
        '<div class="d-flex u-row-end u-mt12"><button class="ghost sm" data-act="Common.closeModal">关闭</button></div>','620px');
      return;
    }
    list = Array.isArray(list) ? list : [];
    const writable = list.filter(c=>c.can_write === true);
    window._skuContracts = list;
    const sel = writable.length ? writable[0].id : (list.length ? list[0].id : '');
    openModal('<div class="sec-title">同合同 SKU 转换</div>'+
      '<div class="muted u-fs12 u-mb8">子件已到货 → 仓库组装 → 成品到货；只允许同一份供货合同内，不调签订金额。'+
      '权限：仓库过账（warehouse:post）+ 合同级供货合同编辑（supply:write）。</div>'+
      '<label>供货合同</label><select id="sku_contract" data-act="Warehouse.onSkuContract" data-ev="change" data-args="[&quot;$el&quot;]">'+
        (list.length ? _skuContractOpts(list, sel) : '<option value="">（没有可见的供货合同）</option>')+'</select>'+
      '<div id="sku_body"></div>'+
      '<div id="sku_err" class="err"></div>'+
      '<div class="d-flex u-g10 u-mt14"><span class="fx1"></span>'+
        '<button class="ghost sm" data-act="Common.closeModal">取消</button>'+
        '<button class="sm ghost" data-act="Warehouse.openSkuConversions" id="sku_rec_btn"'+(sel?'':' disabled')+'>转换记录</button>'+
        '<button class="sm primary" data-act="Warehouse.submitSkuConversion" id="sku_submit_btn"'+((writable.length&&sel)?'':' disabled')+'>确认转换</button></div>','720px');
    if(!list.length){
      const b = document.getElementById('sku_body');
      if(b) b.innerHTML = '<div class="muted u-para u-mt8">没有可见的供货合同（需合同级 supply:read / 本合同编辑授权）。</div>';
      return;
    }
    if(!writable.length){
      const b = document.getElementById('sku_body');
      if(b) b.innerHTML = '<div class="err u-para u-mt8">没有可编辑的供货合同（需合同级 supply:write 授权 / GRANT）。'+
        '可查看转换记录，但不能在此转换。</div>';
      return;
    }
    await onSkuContract();
  }

  async function onSkuContract(){
    const sel = $('#sku_contract');
    const cid = sel ? Number(sel.value) : 0;
    const body = $('#sku_body'), err = $('#sku_err'), btn = $('#sku_submit_btn'), rec = $('#sku_rec_btn');
    window._skuC = null; window._skuCan = false;
    if(err) err.textContent = '';
    if(rec) rec.disabled = !cid;
    const c = (window._skuContracts||[]).find(x=>Number(x.id)===cid);
    if(!cid || !c){
      if(body) body.innerHTML = '';
      if(btn) btn.disabled = true;
      return;
    }
    if(c.can_write !== true){
      if(body) body.innerHTML = '<div class="err u-para u-mt8">没有本合同编辑权限（合同级 supply:write），不能转换。</div>';
      if(btn) btn.disabled = true;
      return;
    }
    if(!body) return;
    body.innerHTML = '<div class="muted u-p12">加载合同明细中…</div>';
    let detail;
    try{ detail = await api('/supply-contracts/'+cid); }
    catch(e){
      body.innerHTML = '<div class="err u-para u-mt8">合同明细加载失败：'+esc((e&&e.message)||'加载失败')+'</div>';
      if(btn) btn.disabled = true;
      return;
    }
    if(detail.can_write !== true){
      window._skuC = null;
      body.innerHTML = '<div class="err u-para u-mt8">没有本合同编辑权限（合同级 supply:write），不能转换。</div>';
      if(btn) btn.disabled = true;
      return;
    }
    window._skuC = detail;
    if(btn) btn.disabled = false;
    const opts = (detail.items || []).map(i => `<option value="${i.id}">${esc(i.name || '')} · ${esc(i.spec || '')}（计划 ${fmt(i.planned_qty)} / 已到 ${fmt(i.arrived_qty)}）</option>`).join("");
    body.innerHTML = '<label>子件明细（已到货）</label><select id="sku_from" data-act="Warehouse.loadSkuAssets" data-ev="change">'+opts+'</select>'+
      '<label>成品明细（BOM 上层）</label><select id="sku_to" data-act="Warehouse.previewSkuConversion" data-ev="change">'+opts+'</select>'+
      '<label>转换套数</label><input id="sku_qty" type="number" min="1" step="1" value="1" data-act="Warehouse.onSkuQtyInput" data-ev="input">'+
      '<div id="sku_preview" class="u-mt8 u-fs12"></div>'+
      '<div id="sku_assets" class="u-mt8"></div>'+
      '<label>备注</label><input id="sku_remark" maxlength="200" placeholder="选填">';
    await loadSkuAssets();
  }

  let _skuQtyTimer = null;
  /** F4-05：改套数只做（250ms 防抖的）预检，不再重写实物码列表 —— 否则每敲一键清空已勾选。 */
  function onSkuQtyInput(){
    if(_skuQtyTimer) clearTimeout(_skuQtyTimer);
    _skuQtyTimer = setTimeout(() => { _skuQtyTimer = null; previewSkuConversion(); }, 250);
  }

  async function loadSkuAssets(){
    const box = $('#sku_assets');
    if(!box || !window._skuC) return;
    const fromId = Number(($('#sku_from')||{}).value);
    const it = (window._skuC.items || []).find(x => Number(x.id) === fromId);
    const keep = new Set(Array.from(box.querySelectorAll('.sku-asset-ck:checked')).map(x => x.value));
    await previewSkuConversion();
    if(!it){ box.innerHTML = '<span class="muted">请选择子件</span>'; return; }
    box.innerHTML = '<span class="muted">加载中…</span>';
    try{
      const assets = await api(`/warehouse/assets?material_id=${it.material_id}&status=in_stock&limit=500`);
      const mine = (assets || []).filter(a => Number(a.contract_id) === Number(window._skuC.id));
      if(!mine.length){ box.innerHTML = '<span class="muted">该子件在本合同下没有在库实物码（需先到货）</span>'; return; }
      box.innerHTML = '<div class="tbl-scroll"><table class="wide"><thead><tr><th>选</th><th>实物码</th><th>序列号</th><th>仓库</th></tr></thead><tbody>'+
        mine.map(a => `<tr><td><input type="checkbox" class="sku-asset-ck" value="${a.id}"${keep.has(String(a.id)) ? ' checked' : ''}></td>
          <td>${esc(a.asset_code)}</td><td>${esc(a.vendor_serial || '—')}</td><td>${esc(a.warehouse_name || ('仓#' + a.warehouse_id))}</td></tr>`).join('')+
        '</tbody></table></div><div class="muted u-fs12 u-mt4">需选数量 = 套数 × BOM 用量（后端校验）。</div>';
    }catch(e){
      box.innerHTML = '<span class="err">'+esc((e&&e.message)||'实物码加载失败')+'</span>';
    }
  }

  async function previewSkuConversion(){
    const box = $('#sku_preview');
    if(!box) return false;
    const c = window._skuC;
    const cid = c ? c.id : 0;
    const fromId = Number(($('#sku_from')||{}).value), toId = Number(($('#sku_to')||{}).value);
    const qty = Number(($('#sku_qty')||{}).value);
    if(!cid || !fromId || !toId || !(qty > 0)){ box.innerHTML = ''; window._skuCan = false; return false; }
    box.innerHTML = '<span class="muted">校验中…</span>';
    try{
      const p = await api(`/supply-contracts/${cid}/sku-conversions/preview?from_item_id=${fromId}&to_item_id=${toId}&qty=${qty}`);
      window._skuCan = !!p.can_convert;
      box.innerHTML = p.can_convert
        ? `<span class="ok">可转换：需 ${p.required_assets} 个子件实物码</span>`
        : `<span class="err">不可转换：${esc(p.reason || '')}</span>`;
    }catch(e){
      window._skuCan = false;
      box.innerHTML = '<span class="err">'+esc((e&&e.message)||'预检失败')+'</span>';
    }
    return window._skuCan;
  }

  async function submitSkuConversion(){
    const err = $('#sku_err');
    if(!canPost()){ if(err) err.textContent = '还需：仓库过账权限（warehouse:post）'; return; }
    const cid = Number(($('#sku_contract')||{}).value);
    const c = window._skuC;
    if(!cid || !c || Number(c.id) !== cid){ if(err) err.textContent = '请先选择有编辑权限的供货合同并加载明细'; return; }
    if(c.can_write !== true){ if(err) err.textContent = '没有本合同编辑权限（合同级 supply:write），不能转换'; return; }
    const ok = await previewSkuConversion();
    if(!ok){ if(err) err.textContent = '请先满足预检条件（同合同/BOM/到货/下单）'; return; }
    const ids = [...document.querySelectorAll('#sku_assets input[type=checkbox]:checked')].map(x => Number(x.value));
    if(!ids.length){ if(err) err.textContent = '请选择子件实物码'; return; }
    let first;
    try{ first = (await api(`/warehouse/assets/${ids[0]}`)).asset || {}; }
    catch(e){ if(err) err.textContent = '实物码详情加载失败：'+((e&&e.message)||'加载失败'); return; }
    try{
      await api(`/supply-contracts/${cid}/sku-conversions`, { method: 'POST', body: JSON.stringify({
        from_item_id: Number($('#sku_from').value), to_item_id: Number($('#sku_to').value),
        qty: Number($('#sku_qty').value), asset_ids: ids,
        warehouse_id: Number(first.warehouse_id), arrival_date: global.todayStr(),   // F4-04：本地日期
        remark: ($('#sku_remark').value || '').trim() || null,
      })});
      toast('同合同转换完成', true);
      closeModal();
      await renderAssembly();
    }catch(e){ if(err) err.textContent = (e&&e.message)||'转换失败'; }
  }

  async function openSkuConversions(cidArg){
    const sel = $('#sku_contract');
    const cid = Number(cidArg || (sel && sel.value) || 0);
    if(!cid){ toast('请先选择供货合同'); return; }
    let rows = [], c;
    try{ [rows, c] = await Promise.all([api(`/supply-contracts/${cid}/sku-conversions`), api('/supply-contracts/'+cid)]); }
    catch(e){ toast('转换记录加载失败：'+((e&&e.message)||'加载失败')); return; }
    const names = Object.fromEntries((c.items || []).map(i => [i.id, (i.name || '') + ' ' + (i.spec || '')]));
    const writable = (c.can_write === true) && canPost();
    const canVoid = writable;
    const body = (rows || []).map(r => {
      let act;
      if(r.voided_at) act = esc(fmtDt(r.voided_at));
      else if(canVoid) act = `<input id="sku_vr_${r.id}" maxlength="200" placeholder="作废原因" class="u-w120"> <button class="ghost sm" data-act="Warehouse.voidSkuConversion" data-args="${escA(JSON.stringify([(cid), r.id]))}">作废</button>`;
      else act = `<span class="muted u-fs12">${c.can_write===true ? '需仓库过账权限（warehouse:post）' : '无本合同编辑权限（supply:write），不能作废'}</span>`;
      return `<tr>
        <td>${r.id}</td>
        <td>${esc(names[r.from_item_id] || ('#' + r.from_item_id))} → ${esc(names[r.to_item_id] || ('#' + r.to_item_id))}</td>
        <td>${fmt(r.from_qty)} → ${fmt(r.to_qty)}</td>
        <td>${r.status === 'voided' ? '已作废' : '已完成'}</td>
        <td>${act}</td></tr>`;
    }).join('');
    openModal(`<div class="sec-title">转换记录</div>
      <div class="muted u-fs12 u-mb8">权限：查看需合同读；作废需 warehouse:post + 合同级 supply:write。</div>
      <div class="tbl-scroll"><table class="wide"><thead><tr><th>#</th><th>子件 → 成品</th><th>数量</th><th>状态</th><th>操作 / 作废时间</th></tr></thead><tbody>
      ${body || '<tr><td colspan="5" class="muted">暂无转换记录</td></tr>'}</tbody></table></div>
      <div id="sku_err" class="err"></div>
      <div class="d-flex u-g10 u-mt14"><span class="fx1"></span>
        <button class="ghost sm" data-act="Common.closeModal">关闭</button>
        <button class="sm ghost" data-act="Warehouse.openSkuConversion">返回转换</button></div>`, '760px');
  }

  async function voidSkuConversion(cid, rid){
    const err = $('#sku_err');
    if(!canPost()){ if(err) err.textContent = '还需：仓库过账权限（warehouse:post）'; return; }
    const el = document.getElementById('sku_vr_' + rid);
    const reason = (el && el.value || '').trim();
    if(reason.length < 2){ if(err) err.textContent = '请填写作废原因（至少 2 个字）'; return; }
    try{
      await api(`/supply-contracts/${cid}/sku-conversions/${rid}/void`, {
        method: 'POST', body: JSON.stringify({ reason }),
      });
      toast('转换已作废（成品出、子件回）', true);
      await renderAssembly();
      await openSkuConversions(cid);
    }catch(e){ if(err) err.textContent = (e&&e.message)||'作废失败'; }
  }

  // ============================== 组装 / 拆解（R-0291 P4） ==============================
  // 原则：出入库不组装/拆分（按什么采购就按什么入库），只在这里显式组装/拆解。
  // 组装产出新码，拆解旧码置 disassembled；拆解会按当前均价重估零件成本并留痕。
  const AS_KIND = { assemble: '组装', disassemble: '拆解' };

  async function renderAssembly() {
    const main = $('#wh_main');
    const wh = _asmWhNow();
    let rows = [], total = 0;
    try {
      // F4-07：服务端分页（后端已补 X-Total-Count / offset），不再固定 limit=100 静默截断
      const pg = await apiPage('/warehouse/assemblies' + (wh ? '?warehouse_id=' + wh : ''), {
        limit: S.asPs, offset: (S.asPage - 1) * S.asPs,
      });
      rows = pg.rows || []; total = pg.total || rows.length;
    } catch (e) { rows = []; }
    S.asTotal = total;
    if (!rows.length && S.asPage > 1 && total > 0) { S.asPage = 1; return renderAssembly(); }
    const body = rows.map(o => '<tr>' +
      '<td>' + esc(o.order_no) + '</td>' +
      '<td>' + (o.assembly_type === 'assemble' ? '<span class="u-cg">组装</span>' : '<span class="u-cbad2">拆解</span>') + '</td>' +
      '<td>' + esc(o.product_name || '') + '</td>' +
      '<td class="u-nowrap">' + esc(o.warehouse_name || '—') + '</td>' +
      '<td class="u-tar">' + qn(o.qty) + '</td>' +
      '<td class="u-tar">' + qn(o.total_cost) + '</td>' +
      '<td class="u-tar">' + (Number(o.cost_diff_amount) ? (Number(o.cost_diff_amount) > 0 ? '+' : '') + qn(o.cost_diff_amount) : '—') + '</td>' +
      '<td class="muted u-fs11">' + dts(o.posted_at) + '</td>' +
      '<td><button class="sm ghost" data-act="Warehouse.openAssemblyDetail" data-args="' +
        escAttr(JSON.stringify([o.id])) + '">详情</button></td></tr>').join('')
      || '<tr><td colspan="9" class="muted">该仓暂无组装/拆解单</td></tr>';
    main.innerHTML =
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
        '<select id="wh_as_f" class="u-w200">' + _assemblyWhOpts(wh) + '</select>' +
        '<button class="sm" data-act="Warehouse.applyAssemblyFilter">查询</button>' +
        '<span class="fx1"></span>' +
        (canPost()
          ? '<button class="sm primary" data-act="Warehouse.openAssemblyForm">组装</button> ' +
            '<button class="sm ghost" data-act="Warehouse.openDisassemblyForm">拆解</button> ' +
            '<button class="sm ghost" data-act="Warehouse.openSkuConversion">SKU 转换</button>'
          : '<button class="sm primary" disabled title="需要仓库过账权限（warehouse:post）">组装</button> ' +
            '<button class="sm ghost" disabled title="需要仓库过账权限（warehouse:post）">拆解</button> ' +
            '<button class="sm ghost" disabled title="需要仓库过账权限（warehouse:post）">SKU 转换</button> ' +
            '<span class="muted u-fs12">还需：仓库过账权限（warehouse:post）</span>') +
      '</div>' +
      '<div class="muted u-fs12 u-mb8">按什么采购就按什么入库；成品在这里显式组出来，出入库过程不拆分。' +
      '<b>组装/拆解只在上面选定的一个仓内完成</b>（零件从该仓扣、整机与码产出到该仓，跨仓请先走「调拨」）。</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>单号</th><th>类型</th><th>整机</th><th class="u-w170">仓库</th><th class="u-tar">数量</th><th class="u-tar">投入成本</th>' +
      '<th class="u-tar">差额</th><th>时间</th><th>操作</th></tr></thead><tbody>' + body + '</tbody></table></div>' +
      '<div id="wh_as_pager"></div>' +
      '<div class="muted u-para u-fs11">差额 = 整机成本 − 零件按当前均价合计；正数拆亏、负数说明零件比整机贵（拆赚）。' +
      '拆解会重估零件成本，每次变化都记在资产上（成本变更历史）。</div>';
    if (global.Pager) Pager.render($('#wh_as_pager'), {
      page: S.asPage, pageSize: S.asPs, total: total, storageKey: 'warehouse_assembly',
      onChange: function (v) { S.asPage = v.page; S.asPs = v.pageSize; renderAssembly(); },
    });
  }

  async function applyAssemblyFilter() {
    S.asmWh = ($('#wh_as_f') || {}).value ? Number($('#wh_as_f').value) : null;
    S.asPage = 1;
    await renderAssembly();
  }

  /** 可参与组装/拆解的仓：我方 + 实体（非虚拟）+ 启用。
   *  ⚠️ 组装/拆解**只能单仓完成**：`assembly_service.assemble/disassemble` 把零件扣减、
   *  整机产出全部作用在同一个 `warehouse_id` 上，拆解还会硬校验
   *  「资产不在本仓 ⇒ 400」。所以本页用**页签级仓库下拉**（与库存/入库/盘点同款）把这个仓
   *  摆在明面上，弹窗里只**只读复述**它，不再隐式继承 `S.whId`（别的页签会改那个值）。 */
  function _assemblyWhList() {
    return (S.whs || []).filter(w => (w.owner_type || 'self') === 'self'
      && !w.is_virtual && w.is_active !== false);
  }

  function _assemblyWhOpts(sel) {
    const list = _assemblyWhList();
    if (!list.length) return '<option value="">没有可用的我方实体仓</option>';
    return list.map(w => '<option value="' + w.id + '"' +
      (String(sel) === String(w.id) ? ' selected' : '') + '>' +
      esc(w.code + ' · ' + w.name) + '</option>').join('');
  }

  /** 本页当前仓：`S.asmWh`（页面下拉框写的）→ 顶部筛选 → 第一个自有实体仓。 */
  function _asmWhNow() {
    const list = _assemblyWhList();
    if (!list.length) return null;
    const pick = S.asmWh || S.whId;
    const hit = pick && list.find(w => String(w.id) === String(pick));
    return hit ? Number(hit.id) : Number(list[0].id);
  }

  /** 仓名（弹窗里只读复述用）：找不到时退回 id，避免显示空白让人以为"没选仓"。 */
  function _asmWhLabel(id) {
    const w = (S.whs || []).find(x => String(x.id) === String(id));
    return w ? (w.code + ' · ' + w.name) : ('#' + id);
  }

  /** 弹窗候选：**能做的才列**，并给「能做几台」。
   *  口径来自 `/assemblies/availability`（组装=一层直接子件取最小；拆解=本仓在库码数/余额），
   *  不是 `/kits` 的递归「可配套数」—— 后者会把「现做中间层」算进来，组装根本做不到。
   *  结果缓存在 `S.asmAvail`，切换整机时只读缓存、不再请求。 */
  async function _asmAvail() {
    const wid = _asmWhNow();
    if (!wid) return null;
    try {
      const av = await api('/warehouse/assemblies/availability?warehouse_id=' + wid);
      av._wid = wid;
      S.asmAvail = av;
      return av;
    } catch (e) { S.asmAvail = null; return null; }
  }

  function _asmPick(kind, mid) {
    const av = S.asmAvail;
    const list = (av && av[kind]) || [];
    return list.find(x => String(x.material_id) === String(mid)) || null;
  }

  function _asmLabel(r) {
    const code = (r.material_code || '').trim();
    const nm = (r.material_name || '').trim();
    return (code ? code + ' ' : '') + nm;
  }

  /** 组装弹窗：整机下拉里带「可组装 N 台」，选中后给瓶颈行，并把数量上限压到 N。 */
  function onAsProduct() {
    const sel = $('#as_product'), box = $('#as_hint'), qty = $('#as_qty');
    if (!sel) return;
    const r = _asmPick('assemble', sel.value);
    if (!r) return;
    const bn = r.bottleneck;
    let html = '本仓可组装 <b>' + qn(r.can_qty) + '</b> 台' +
      (r.in_stock > 0 ? '；成品已有 ' + qn(r.in_stock) + ' 台' : '');
    if (bn) {
      html += '<br>瓶颈：' + esc(_asmLabel(bn)) + ' 现有 ' + qn(bn.stock) +
        '，每台需 ' + qn(bn.need_per) + (bn.has_bom ? '（半成品，需先组出中间层）' : '');
    }
    if (box) box.innerHTML = html;
    if (qty) {
      qty.max = String(Math.max(r.can_qty, 1));
      if (Number(qty.value || 0) > r.can_qty) qty.value = String(Math.max(r.can_qty, 1));
    }
  }

  async function openAssemblyForm() {
    if (!canPost()) { toast('还需：仓库过账权限（warehouse:post）'); return; }
    const wh = _asmWhNow();
    if (!wh) return toast('没有可用的我方实体仓：请先在「仓库设置」里建一个自有仓');
    const av = await _asmAvail();
    if (!av) return toast('加载候选失败：请重试');
    if (!(av.assemble || []).length) {
      return toast('没有配了 BOM 的整机：请先在物资里维护套装组成');
    }
    // 🔴 只列「本仓现在真的能组出来」的整机（can_qty > 0）。
    //    0 的那些留给空态解释原因，否则用户会选中一个「0 台」再被后端以「库存不足」打回。
    const rows = (av.assemble || []).filter(x => x.can_qty > 0);
    if (!rows.length) {
      const top = (av.assemble || []).slice(0, 3).map(x => {
        const bn = x.bottleneck;
        return '<div>· ' + esc(_asmLabel(x)) + '：' +
          (bn ? '缺 ' + esc(_asmLabel(bn)) + '（现有 ' + qn(bn.stock) + '，每台需 ' + qn(bn.need_per) + '）' : '无 BOM') +
          '</div>';
      }).join('');
      return openModal('<div class="sec-title">组装（零件 → 整机）</div>' +
        '<div>仓库：<b>' + esc(_asmWhLabel(wh)) + '</b></div>' +
        '<div class="muted u-mt8"><b>本仓现在一台都组不出来</b>：零件的现有量不足以组出任何整机。' +
        '要么先入库/调拨零件，要么先组出半成品。</div>' +
        '<div class="muted u-fs12 u-mt6">' + top + '</div>' +
        '<div class="d-flex u-row-end u-mt10"><button class="sm" data-act="Common.closeModal">关闭</button></div>');
    }
    const opts = rows.map(r => '<option value="' + r.material_id + '">' +
      esc(_asmLabel(r)) + ' · 可组装 ' + qn(r.can_qty) + ' 台</option>').join('');
    openModal('<div class="sec-title">组装（零件 → 整机）</div>' +
      '<div class="u-mb8">仓库：<b>' + esc(_asmWhLabel(wh)) + '</b>' +
      '<span class="muted u-fs12">（本单只在该仓内完成，换仓请先回上一页改仓库）</span></div>' +
      '<div class="muted u-fs12 u-mb8">零件从该仓扣减、整机与新的实物码产出到该仓；' +
      '<b>不能跨仓组装</b>（零件在别的仓，请先「调拨」到本仓）。' +
      '<button class="sm ghost" data-act="Warehouse.openAssetBook">查看本仓实物码台账</button></div>' +
      '<label>整机（只列本仓现在组得出来的）</label>' +
      '<select id="as_product" data-act="Warehouse.onAsProduct" data-ev="change" data-args="[&quot;$el&quot;]">' + opts + '</select>' +
      '<div id="as_hint" class="muted u-fs12 u-mt6"></div>' +
      '<label>数量（台）</label><input id="as_qty" type="number" min="1" step="1" value="1" class="u-w160">' +
      '<div class="muted u-fs12 u-mt8">组装会逐台生成新的实物码；被消耗的零件保留码并挂到对应的成品上，可追溯「这台用了哪些零件」。' +
      '数量物料（线缆等）按余额扣减，不产出码。<b>只组装一层</b>：多级 BOM 需先组出中间层（如半成品），再组成品。</div>' +
      '<label>加工费（整单）</label><input id="as_labor" type="number" min="0" step="0.01" value="0" class="u-w160" placeholder="0">' +
      '<div class="muted u-fs12">加工费计入成品成本（成品成本 = 零件成本之和 + 加工费），按产出数量摊到每台。</div>' +
      '<label>加工费说明</label><input id="as_labor_note" placeholder="如：外协装配 / 人工工时">' +
      '<label>备注</label><input id="as_remark">' +
      '<div class="d-flex u-row-end u-gap10 u-mt10">' +
      '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.submitAssembly">组装</button></div>');
    onAsProduct();
  }

  /** 拆解弹窗：整机下拉带「本仓可拆 N 台」，数量上限同步；实物码在下方逐台列出。 */
  function onDsProduct() {
    const sel = $('#ds_product'), box = $('#ds_hint'), qty = $('#ds_qty');
    if (!sel) return;
    const r = _asmPick('disassemble', sel.value);
    if (!r) return;
    const serial = r.tracking_mode === 'serial';
    if (box) {
      box.innerHTML = '本仓可拆 <b>' + qn(r.can_qty) + '</b> 台' +
        (serial ? '（一物一码：逐台勾选下面的实物码）' : '（数量记账：没有实物码，直接填数量）') +
        ' · <button class="sm ghost" data-act="Warehouse.openAssetBook">查看本仓实物码台账</button>';
    }
    if (qty) {
      qty.max = String(Math.max(r.can_qty, 1));
      qty.placeholder = serial ? '选码时留空' : '1~' + Math.max(r.can_qty, 1);
      if (Number(qty.value || 0) > r.can_qty) qty.value = String(Math.max(r.can_qty, 1));
    }
    // 🔴 2026-12-10（使用者：弹窗让我「输入实物码」，可系统里找不到码在哪看）：
    //   数量记账的整机**本来就没有码**，旧文案却一直让人「选码」。按跟踪方式分流：
    //   serial → 列码；quantity → 整块换成一句说明，不再出现「实物码」字样。
    const block = $('#ds_codes_block');
    if (block && !serial) {
      block.innerHTML = '<div class="muted u-fs12">本整机在物资档案里是<b>数量记账</b>，没有逐台的实物码，' +
        '按数量拆即可。要逐台拆/追溯，需把该物资的跟踪方式改成「一物一码」（已入库的存量不会补码，只对新入库生效）。</div>';
    } else {
      // 从「数量记账」切回「一物一码」时，上面的整块被替换过 ⇒ 先把码容器装回去再加载
      if (block && !$('#ds_assets')) {
        block.innerHTML = '<label>要拆的整机（本仓在库实物码，逐台勾选）</label>' +
          '<div id="ds_assets" class="u-mt4 muted u-fs12">加载中…</div>';
      }
      loadDisassemblyAssets();
    }
  }

  /** 实物码的入口（**跳转到独立页**，2026-12-13 R-0375）。
   *
   *  为什么不再在本页开弹窗列码：同一份「这件物资有哪些码」以前有两个渲染（台账页签 +
   *  库存总览的行内弹窗），字段一改就要改两处，而且弹窗里的「打标签/补打」还得再造一份。
   *  现在实物码只有一个入口（`App.showAsset`），带上物料 + 仓库预筛，跳过去就是同一份列表。
   *  ⚠️ 走 App 而不是 `Asset.xxx`：asset.js 是懒加载的，本页首次点击时 `window.Asset`
   *     可能还不存在 ⇒ `data-act` 会被委托层判成「目标不存在」而静默失败（仓库单据跳转踩过同一坑）。 */
  async function gotoAssetBook(mid, wid) {
    closeModal();
    await global.App.showAsset({
      material_id: mid ? Number(mid) : undefined,
      warehouse_id: wid ? Number(wid) : undefined,
    });
  }

  /** 组装/拆解弹窗里的「查看本仓实物码台账」：取当前整机 + 当前仓。 */
  async function openAssetBook() {
    const mid = (($('#ds_product') || {}).value) || (($('#as_product') || {}).value) || '';
    await gotoAssetBook(mid, _asmWhNow());
  }

  /** 库存总览行内「实物码」：这个仓里这件物资的每一枚码 → 落到实物码页（预筛物料 + 仓库）。 */
  async function openAssetCodes(mid, wid) {
    await gotoAssetBook(mid, wid);
  }

  async function openDisassemblyForm() {
    if (!canPost()) { toast('还需：仓库过账权限（warehouse:post）'); return; }
    const wh = _asmWhNow();
    if (!wh) return toast('没有可用的我方实体仓：请先在「仓库设置」里建一个自有仓');
    const av = await _asmAvail();
    if (!av) return toast('加载候选失败：请重试');
    if (!(av.disassemble || []).length) {
      return toast('没有配了 BOM 的整机：请先在物资里维护套装组成');
    }
    // 🔴 只列「本仓有货可拆」的整机 —— 旧版把所有 BOM 整机都列出来，
    //    选中后才发现本仓没有码（或要等后端报「资产不在本仓」）。
    const rows = (av.disassemble || []).filter(x => x.can_qty > 0);
    if (!rows.length) {
      return openModal('<div class="sec-title">拆解（整机 → 零件）</div>' +
        '<div>仓库：<b>' + esc(_asmWhLabel(wh)) + '</b></div>' +
        '<div class="muted u-mt8"><b>本仓没有可拆的整机</b>：这些整机在本仓既没有在库实物码、也没有数量余额。' +
        '如果整机在别的仓，请先在「调拨」里调进本仓再拆。</div>' +
        '<div class="d-flex u-row-end u-mt10"><button class="sm" data-act="Common.closeModal">关闭</button></div>');
    }
    const opts = rows.map(r => '<option value="' + r.material_id + '">' +
      esc(_asmLabel(r)) + ' · 本仓可拆 ' + qn(r.can_qty) + ' 台</option>').join('');
    openModal('<div class="sec-title">拆解（整机 → 零件）</div>' +
      '<div class="u-mb8">仓库：<b>' + esc(_asmWhLabel(wh)) + '</b>' +
      '<span class="muted u-fs12">（本单只在该仓内完成，换仓请先回上一页改仓库）</span></div>' +
      '<div class="muted u-fs12">整机从该仓拆、零件回该仓；<b>不能跨仓拆</b> —— 整机在别的仓，请先「调拨」到本仓。' +
      '下方清单里灰掉的码就是「不在本仓」的，选不了。</div>' +
      '<label>整机（只列本仓有货可拆的）</label>' +
      '<select id="ds_product" data-act="Warehouse.onDsProduct" data-ev="change" data-args="[&quot;$el&quot;]">' + opts + '</select>' +
      '<div id="ds_hint" class="muted u-fs12 u-mt6"></div>' +
      '<div id="ds_codes_block">' +
        '<label>要拆的整机（本仓在库实物码，逐台勾选）</label>' +
        '<div id="ds_assets" class="u-mt4 muted u-fs12">加载中…</div>' +
      '</div>' +
      '<label>数量</label><input id="ds_qty" type="number" min="1" step="1" class="u-w160" placeholder="选码时留空">' +
      '<div class="muted u-fs12 u-mt8">旧码会置为「已拆解」留痕；零件优先恢复原来挂在这台整机上的码，' +
      '并按当前均价重估成本（变化记在该码的成本变更历史里）。</div>' +
      '<label>备注</label><input id="ds_remark">' +
      '<div class="d-flex u-row-end u-gap10 u-mt10">' +
      '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.submitDisassembly">拆解</button></div>');
    onDsProduct();
  }

  async function loadDisassemblyAssets() {
    const box = $('#ds_assets');
    if (!box) return;
    const mid = ($('#ds_product') || {}).value;
    const wid = _asmWhNow();
    if (!mid) { box.textContent = '请选择整机'; return; }
    box.textContent = '加载中…';
    try {
      const list = await api('/warehouse/assets?material_id=' + mid + '&status=in_stock&limit=200');
      if (!list.length) {
        const r = _asmPick('disassemble', mid);
        box.innerHTML = '<span class="muted">该整机没有实物码（数量记账）' +
          (r && r.can_qty ? '：本仓在库 ' + qn(r.can_qty) + ' 台' : '') + '，请在上面填数量</span>';
        return;
      }
      // 跨仓的码照样列出来（否则用户会以为「这仓没有这台机器」，实际是没调拨过来），
      // 但置灰不可选 + 标注所在仓 ⇒ 与后端「资产不在本仓」的硬校验对齐。
      const here = list.filter(a => wid && Number(a.warehouse_id) === wid);
      let html = here.map(a => '<label class="d-flex u-aic u-g4 u-mb4">' +
        '<input type="checkbox" class="ds-ck libtag-ck u-wauto" value="' + a.id + '"> ' +
        esc(a.asset_code) + '<span class="muted u-fs11">' + esc(a.warehouse_name || '') + '</span></label>').join('');
      const away = list.filter(a => !wid || Number(a.warehouse_id) !== wid);
      if (away.length) {
        html += away.map(a => '<label class="d-flex u-aic u-g4 u-mb4 muted">' +
          '<input type="checkbox" class="libtag-ck u-wauto" disabled> ' +
          esc(a.asset_code) + '<span class="u-fs11">' + esc(a.warehouse_name || '别的仓') +
          ' · 不在本仓，需先调拨</span></label>').join('');
      }
      if (!here.length) {
        html = '<div class="muted u-mb4">本仓没有该整机的在库实物码：先在「调拨」里把这些码调进本仓，或改选上面的仓库。</div>' + html;
      }
      box.innerHTML = html;
    } catch (e) { box.textContent = '加载失败：' + e.message; }
  }

  async function submitAssembly() {
    if (!canPost()) { toast('还需：仓库过账权限（warehouse:post）'); return; }
    const mid = Number($('#as_product').value);
    const wid = _asmWhNow();
    if (!wid) return toast('请选择仓库');
    const qty = Number($('#as_qty').value);
    if (!mid || !qty || qty <= 0) return toast('请选择整机并填写数量');
    if (qty !== Math.floor(qty)) return toast('组装数量必须为整数');
    const remark = $('#as_remark').value.trim() || null;
    const laborEl = $('#as_labor');
    const labor = laborEl ? Number(laborEl.value || 0) : 0;
    if (labor < 0) return toast('加工费不能为负');
    const laborNote = ($('#as_labor_note') || {}).value ? $('#as_labor_note').value.trim() : null;
    try {
      const r = await api('/warehouse/assemblies', {
        method: 'POST',
        body: JSON.stringify({ assembly_type: 'assemble', warehouse_id: wid, product_material_id: mid, qty: qty, remark: remark,
          labor_cost: labor, labor_note: laborNote }),
      });
      closeModal();
      toast('已组装 ' + qn(r.qty) + ' 台，成本 ' + qn(r.total_cost) + (labor > 0 ? '（含加工费 ' + qn(labor) + '）' : ''), true);
      await renderAssembly();
    } catch (e) { toast(e.message); }
  }

  async function submitDisassembly() {
    if (!canPost()) { toast('还需：仓库过账权限（warehouse:post）'); return; }
    const mid = Number($('#ds_product').value);
    const wid = _asmWhNow();
    if (!wid) return toast('请选择仓库');
    const ids = Array.from(document.querySelectorAll('.ds-ck:checked')).map(x => Number(x.value));
    const qtyEl = $('#ds_qty');
    const typed = qtyEl && qtyEl.value ? Number(qtyEl.value) : 0;
    if (!mid) return toast('请选择整机');
    if (!ids.length && !typed) return toast('请选择实物码，或填写拆解数量');
    const remark = $('#ds_remark').value.trim() || null;
    const body = { assembly_type: 'disassemble', warehouse_id: wid, product_material_id: mid,
      qty: ids.length || typed, asset_ids: ids.length ? ids : null };
    try {
      // 先预检：算清每个零件的单价来源与「未分摊成本」，缺价的必须人工填
      const pv = await api('/warehouse/assemblies/preview', { method: 'POST', body: JSON.stringify(body) });
      renderDisassemblyPreview(pv, body, remark);
    } catch (e) { toast(e.message); }
  }

  // 预检结果 → 填价面板。核心：**实时显示还有多少整机成本没摊出去**
  // （用户 2026-12-03：算出来是负数也照实展示，那说明零件比整机贵）。
  function renderDisassemblyPreview(pv, body, remark) {
    const rows = pv.components.map(c => {
      const pre = c.unit_cost != null ? c.unit_cost
        : (c.suggested_unit_cost != null ? c.suggested_unit_cost : '');
      const src = c.price_source === 'avg' ? '当前均价'
        : c.price_source === 'last_inbound' ? '最近入库价' : '无历史价，请填';
      return '<tr>' +
        '<td>' + esc(c.material_code || '') + ' ' + esc(c.material_name || '') + '</td>' +
        '<td class="u-tar">' + qn(c.need) + ' ' + esc(c.unit || '') + '</td>' +
        '<td><input class="ds-price u-w120" type="number" step="0.000001" min="0" data-mid="' + c.material_id +
          '" data-need="' + c.need + '" value="' + escAttr(String(pre)) + '"></td>' +
        '<td class="u-fs11 muted">' + src + '</td>' +
        '<td class="u-tar ds-amt">—</td></tr>';
    }).join('');

    openModal('<div class="sec-title">拆解预检 · ' + esc(pv.product_name || '') + ' × ' + qn(pv.qty) + '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>零件</th><th class="u-tar">用量</th>' +
      '<th>单价</th><th>来源</th><th class="u-tar">金额</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div class="d-flex u-g14 u-mt10 u-fs13">' +
        '<span>整机成本：<b>' + qn(pv.total_cost) + '</b></span>' +
        '<span>已分摊：<b id="ds_alloc">—</b></span>' +
        '<span>未分摊：<b id="ds_unalloc">—</b></span>' +
      '</div>' +
      '<div class="muted u-fs12 u-mt6">未分摊 = 整机成本 − Σ(单价×用量)。为负数说明零件按此价合计已超过整机成本' +
      '（拆赚），照实入账；为正数说明还有成本没摊到零件上。只有一个缺价零件时会预填「全摊」的建议价，可改。</div>' +
      '<div class="d-flex u-row-end u-gap10 u-mt12">' +
      '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.confirmDisassembly" data-args="' +
        escAttr(JSON.stringify([JSON.stringify(body), remark || ''])) + '">确认拆解</button></div>',
      '760px');

    const recalc = () => {
      let alloc = 0;
      document.querySelectorAll('.ds-price').forEach(inp => {
        const v = Number(inp.value) || 0;
        const need = Number(inp.getAttribute('data-need')) || 0;
        const amt = v * need;
        const cell = inp.closest('tr').querySelector('.ds-amt');
        if (cell) cell.textContent = amt ? qn(amt) : '—';
        alloc += amt;
      });
      const un = Number(pv.total_cost) - alloc;
      const a = $('#ds_alloc'), u = $('#ds_unalloc');
      if (a) a.textContent = qn(alloc);
      if (u) {
        u.textContent = (un > 0 ? '' : un < 0 ? '−' : '') + qn(Math.abs(un)) + (un < 0 ? '（零件更贵）' : '');
        u.style.color = un < 0 ? 'var(--bad, #c53030)' : '';
      }
    };
    document.querySelectorAll('.ds-price').forEach(inp => inp.addEventListener('input', recalc));
    recalc();
  }

  async function confirmDisassembly(bodyJson, remark) {
    const body = JSON.parse(bodyJson);
    const prices = {};
    document.querySelectorAll('.ds-price').forEach(inp => {
      const v = inp.value;
      if (v !== '') prices[inp.getAttribute('data-mid')] = Number(v);
    });
    body.component_prices = Object.keys(prices).length ? prices : null;
    if (remark) body.remark = remark;
    try {
      const r = await api('/warehouse/assemblies', { method: 'POST', body: JSON.stringify(body) });
      closeModal();
      toast('已拆解 ' + qn(r.qty) + '，差额 ' + qn(r.cost_diff_amount), true);
      await renderAssembly();
    } catch (e) { toast(e.message); }
  }

  async function openAssemblyDetail(id) {
    let o;
    try { o = await api('/warehouse/assemblies/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    const rows = (o.lines || []).map(l => '<tr>' +
      '<td>' + (l.direction === 'out' ? '消耗' : '产出') + '</td>' +
      '<td>' + esc((l.material_code || '') + ' ' + (l.material_name || '')) + '</td>' +
      '<td>' + esc(l.asset_code || '（数量）') + '</td>' +
      '<td class="u-tar">' + qn(l.qty) + '</td>' +
      '<td class="u-tar">' + qn(l.amount) + '</td></tr>').join('');
    openModal('<div class="sec-title">' + esc(o.order_no) + ' · ' + esc(o.doc_title || AS_KIND[o.assembly_type]) + '</div>' +
      '<div class="muted u-mb8">' + esc(o.warehouse_name || '—') + ' · ' + esc(o.product_name || '') + ' × ' + qn(o.qty) +
      ' · 投入 ' + qn(o.total_cost) + ' · 差额 ' + qn(o.cost_diff_amount) + '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>方向</th><th>物资</th><th>实物码</th>' +
      '<th class="u-tar">数量</th><th class="u-tar">金额</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      (o.remark ? '<div class="muted u-fs12 u-mt8">备注：' + esc(o.remark) + '</div>' : '') +
      '<div class="d-flex u-row-end u-mt10"><button class="sm" data-act="Common.closeModal">关闭</button></div>',
      '720px');
  }

  // ============================== 盘点工作台（R-0291 P3） ==============================
  // 独立页面（不是弹窗）：扫码/人工录入 + 已录入清单 + 问题清单（五分类+两异常）+ 逐条处理。
  // 与 openCountForm 的分工：那个是「按物料行录数量」（数量物料），本页是「一物一码」的
  // 逐件核对。两者结果都进同一张盘点单。
  const ST_KIND = {
    location: "库位不符", warehouse: "仓库不符", status: "状态不符",
    missing: "账有实无", unknown: "实有账无", duplicate: "一物多码", material: "物料不符",
  };

  async function openStocktakeWorkbench(id) {
    S.stWbId = id;
    await renderStocktakeWorkbench();
  }

  async function renderStocktakeWorkbench() {
    const main = $("#wh_main");
    const id = S.stWbId;
    if (!id) return renderStocktake();
    let o, issues = [], scans = [];
    try {
      const rs = await Promise.all([
        api("/warehouse/stocktakes/" + id),
        api("/warehouse/stocktakes/" + id + "/issues"),
        api("/warehouse/stocktakes/" + id + "/scans"),
      ]);
      o = rs[0]; issues = rs[1]; scans = rs[2];
    } catch (e) { toast("加载失败：" + e.message); return; }
    S.stWbIssues = issues;
    S.stWbWh = Number(o.warehouse_id) || null;   // F4-01：库位问题处理必须用盘点单自己的仓

    // 2026-12-28（走查 H-10）：recheck（待复盘）只能走「复盘录数」；工作台 scan/resolve 后端只认 draft/counting
    const editable = ["draft", "counting"].indexOf(o.status) >= 0 && canWrite();
    // 库位下拉（仅该仓启用库位时）
    let locOpts = "";
    if (o.location_enabled) {
      try {
        const locs = await api("/warehouse/locations?warehouse_id=" + o.warehouse_id + "&active=true&limit=500");
        locOpts = '<option value="">未指定库位</option>' + locs.map(l =>
          '<option value="' + l.id + '">' + esc(l.code || "") + "</option>").join("");
      } catch (e) { locOpts = ""; }
    }

    const issueRows = issues.map((x, i) => {
      const act = !editable ? "" : (x.resolved
        ? '<span class="muted u-fs11">已处理</span>'
        : '<button class="sm" data-act="Warehouse.openIssueResolve" data-args="' +
          escAttr(JSON.stringify([i])) + '">处理</button>');
      return "<tr>" +
        "<td>" + esc(ST_KIND[x.kind] || x.kind) + "</td>" +
        "<td>" + esc(x.asset_code || x.code || "—") + "</td>" +
        "<td>" + esc(x.material_name || "") + "</td>" +
        "<td>" + esc(x.location_name || "—") + "</td>" +
        '<td class="u-fs12">' + esc(x.detail || "") + "</td>" +
        '<td class="u-fs12 muted">' + esc(x.suggested || "") + "</td>" +
        '<td class="u-tac">' + act + "</td></tr>";
    }).join("") || '<tr><td colspan="7" class="muted">暂无问题（或尚未录入）</td></tr>';

    const scanRows = scans.slice().reverse().slice(0, 200).map(x => "<tr>" +
      "<td>" + esc(x.scanned_code) + "</td>" +
      "<td>" + esc(x.asset_code || "—") + "</td>" +
      "<td>" + esc(x.material_name || "") + "</td>" +
      '<td class="u-fs11 muted">' + (x.scan_method === "manual" ? "人工" : "扫码") + "</td>" +
      "<td>" + esc(x.resolved_action || "") + "</td></tr>").join("")
      || '<tr><td colspan="5" class="muted">尚未录入</td></tr>';

    main.innerHTML =
      '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
        '<button class="sm ghost" data-act="Warehouse.closeStocktakeWorkbench">← 返回列表</button>' +
        "<b>" + esc(o.order_no) + "</b>" +
        '<span class="muted">' + esc(o.warehouse_name || "") + " · " + stPill(o.status) + "</span>" +
        '<span class="fx1"></span>' +
        '<button class="sm ghost" data-act="Warehouse.printDoc" data-args="' +
          escAttr(JSON.stringify(["stocktake", o.id])) + '">打印盘点单</button>' +
      "</div>" +
      (editable ?
        '<div class="card u-mb10"><div class="d-flex u-g10 u-aic u-fww">' +
          '<input id="st_scan_code" class="u-w320" placeholder="扫码枪扫描 / 手输实物编码后回车" autocomplete="off">' +
          (locOpts ? '<select id="st_scan_loc" class="u-w160">' + locOpts + "</select>" : "") +
          '<button class="sm primary" data-act="Warehouse.scanStocktake">录入</button>' +
          '<span class="muted u-fs11">未匹配的码也会记录，进入右侧「实有账无」</span>' +
        "</div></div>" : "") +
      '<div class="card u-mb10"><div class="u-mb6 fw600">问题清单（' + issues.length + '）</div>' +
        '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>类型</th><th>编码</th><th>物料</th>' +
        '<th>位置</th><th>说明</th><th>建议</th><th class="u-tac">操作</th></tr></thead><tbody>' +
        issueRows + "</tbody></table></div></div>" +
      '<div class="card"><div class="u-mb6 fw600">已录入（' + scans.length + '）</div>' +
        '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>现场编码</th><th>系统码</th>' +
        '<th>物料</th><th>方式</th><th>处理</th></tr></thead><tbody>' + scanRows +
        "</tbody></table></div></div>";

    const inp = $("#st_scan_code");
    if (inp) { inp.focus(); inp.addEventListener("keydown", ev => { if (ev.key === "Enter") scanStocktake(); }); }
  }

  async function closeStocktakeWorkbench() {
    S.stWbId = null;
    S.stWbWh = null;
    await renderStocktake();
  }

  async function scanStocktake() {
    const id = S.stWbId;
    const el = $("#st_scan_code");
    if (!id || !el) return;
    const code = el.value.trim();
    if (!code) return toast("请输入或扫描编码");
    const locEl = $("#st_scan_loc");
    try {
      const r = await api("/warehouse/stocktakes/" + id + "/scan", {
        method: "POST",
        body: JSON.stringify({
          code: code, method: "scan",
          location_id: locEl && locEl.value ? Number(locEl.value) : null,
        }),
      });
      if (!r.matched) toast("系统里没有这个码，已记为「实有账无」");
      else if (r.duplicated) toast("该码已录入过（未重复记录）");
      else toast("已录入：" + (r.asset_code || code), true);
      await renderStocktakeWorkbench();
    } catch (e) { toast(e.message); }
  }

  async function openIssueResolve(idx) {
    const x = (S.stWbIssues || [])[idx];
    if (!x) return;
    const code = x.asset_code || x.code;
    const head = '<div class="u-mb10"><b>' + esc(ST_KIND[x.kind] || x.kind) + "</b> · " +
      esc(code || "") + '<div class="muted u-fs12 u-mt4">' + esc(x.detail || "") + "</div></div>";

    if (x.kind === "location") {
      const stWh = Number(S.stWbWh) || 0;
      if (!stWh) { toast("缺少盘点单仓库信息，请返回列表重新进入工作台"); return; }
      const locs = await api("/warehouse/locations?warehouse_id=" + stWh + "&active=true&limit=500");
      openModal(head + "<label>目标库位</label><select id=\"st_rs_loc\">" +
        '<option value="">请选择</option>' +
        locs.map(l => '<option value="' + l.id + '">' + esc(l.code || "") + "</option>").join("") +
        "</select>" +
        '<div class="d-flex u-row-end u-gap10 u-mt10">' +
        '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
        '<button class="sm primary" data-act="Warehouse.doResolve" data-args="' +
        escAttr(JSON.stringify([code, "move_location"])) + '">挪库位</button></div>');
      return;
    }
    if (x.kind === "unknown") {
      let mats = [];
      try { mats = await api("/warehouse/options/materials?limit=500"); } catch (e) { mats = []; }
      openModal(head + "<label>物料（将按此物料重新生成新码，不沿用现场码）</label>" +
        '<select id="st_rs_mat"><option value="">请选择</option>' +
        mats.map(m => '<option value="' + m.id + '">' + esc((m.code || "") + " " + (m.name || "")) + "</option>").join("") +
        "</select>" +
        '<div class="d-flex u-row-end u-gap10 u-mt10">' +
        '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
        '<button class="sm ghost" data-act="Warehouse.doResolve" data-args="' +
        escAttr(JSON.stringify([code, "ignore"])) + '">忽略</button>' +
        '<button class="sm primary" data-act="Warehouse.doResolve" data-args="' +
        escAttr(JSON.stringify([code, "adopt"])) + '">建码补入库</button></div>');
      return;
    }
    if (x.kind === "missing") {
      openModal(head + '<div class="muted u-mb10">确认后该设备置为「盘亏」，不再计入可用库存。</div>' +
        "<label>备注（可选）</label><input id=\"st_rs_note\">" +
        '<div class="d-flex u-row-end u-gap10 u-mt10">' +
        '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
        '<button class="sm primary" data-act="Warehouse.doResolve" data-args="' +
        escAttr(JSON.stringify([code, "missing"])) + '">确认盘亏</button></div>');
      return;
    }
    // warehouse / status / duplicate：动作不在这里做，只留痕并指路
    openModal(head + '<div class="muted u-mb10">' + esc(x.suggested || "") + "</div>" +
      "<label>备注</label><input id=\"st_rs_note\" placeholder=\"如：已开调拨单 WT-0007\" >" +
      '<div class="d-flex u-row-end u-gap10 u-mt10">' +
      '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.doResolve" data-args="' +
      escAttr(JSON.stringify([code, "handle_elsewhere"])) + '">标记已转出处理</button></div>');
  }

  async function doResolve(code, action) {
    const id = S.stWbId;
    if (!id) return;
    const body = { code: code, action: action };
    const loc = $("#st_rs_loc"); if (loc && loc.value) body.location_id = Number(loc.value);
    const mat = $("#st_rs_mat"); if (mat && mat.value) body.material_id = Number(mat.value);
    const note = $("#st_rs_note"); if (note && note.value) body.note = note.value;
    if (action === "move_location" && !body.location_id) return toast("请选择目标库位");
    if (action === "adopt" && !body.material_id) return toast("请选择物料");
    try {
      const r = await api("/warehouse/stocktakes/" + id + "/issues/resolve", {
        method: "POST", body: JSON.stringify(body),
      });
      closeModal();
      toast(r.asset_code ? "已处理：" + r.asset_code : "已处理", true);
      await renderStocktakeWorkbench();
    } catch (e) { toast(e.message); }
  }

  async function openCountForm(id, status) {
    let o;
    try { o = await api('/warehouse/stocktakes/' + id); } catch (e) { return toast('加载失败：' + e.message); }
    const isRecheck = status === 'recheck';
    const rows = o.items.map(x => '<tr data-row="' + x.id + '">' +
      '<td>' + esc(x.material_code + ' ' + x.material_name) + '</td>' +
      '<td>' + esc(x.location_code || '—') + '</td>' +
      '<td class="u-tar">' + qn(x.book_qty) + '</td>' +
      '<td class="u-tar">' + qn(isRecheck ? (x.count_qty == null ? x.book_qty : x.count_qty) : null) + '</td>' +
      '<td><input class="st-qty u-w100" type="number" step="0.0001" min="0" value="' +
        escAttr(isRecheck ? (x.recheck_qty == null ? '' : x.recheck_qty) : (x.count_qty == null ? '' : x.count_qty)) + '"></td>' +
      '<td><input class="st-rsn u-w200" value="' + escAttr(x.diff_reason || '') + '"></td></tr>').join('');
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + esc(o.order_no) + '</b>' +
      '<span class="muted">' + esc(o.warehouse_name || '') + ' · ' + (isRecheck ? '复盘' : '初盘') + '</span>' +
      '<span class="fx1"></span><button class="sm ghost" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.saveCount" data-args="' + escAttr(JSON.stringify([id, isRecheck ? 'recheck' : 'count'])) + '">提交</button></div>' +
      '<div class="muted u-mb10">留空表示该行未盘（审核时默认会被拒绝；可确认按账面数处理）。</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>物料</th><th>库位</th>' +
      '<th class="u-tar">账面数</th><th class="u-tar">' + (isRecheck ? '初盘数' : '') + '</th>' +
      '<th class="u-w120">' + (isRecheck ? '复盘数' : '实盘数') + '</th><th class="u-w200">差异原因</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>', '980px');
  }

  async function saveCount(id, mode) {
    const trs = Array.from(document.querySelectorAll('#modalBody tr[data-row]'));
    const rows = trs.map(tr => {
      const v = tr.querySelector('.st-qty').value;
      return {
        item_id: Number(tr.getAttribute('data-row')),
        count_qty: v === '' ? null : Number(v),
        recheck_qty: v === '' ? null : Number(v),
        diff_reason: tr.querySelector('.st-rsn').value || null,
      };
    });
    const payload = mode === 'count'
      ? { rows: rows.map(r => ({ item_id: r.item_id, count_qty: r.count_qty, diff_reason: r.diff_reason })) }
      : { rows: rows.filter(r => r.recheck_qty != null) .map(r => ({ item_id: r.item_id, recheck_qty: r.recheck_qty, diff_reason: r.diff_reason })) };
    if (mode === 'recheck' && !payload.rows.length) return toast('请至少填写一行复盘数');
    try {
      await api('/warehouse/stocktakes/' + id + '/' + mode, { method: 'POST', body: JSON.stringify(payload) });
      closeModal(); toast('已提交', true); await renderStocktake();
    } catch (e) { toast('提交失败：' + e.message); }
  }

  async function postStocktake(id) {
    if (!await confirmOverlay('确认审核调账？将按实盘数调整库存，此操作不可撤销（已过账的盘点单不能作废）。')) return;
    try {
      await api('/warehouse/stocktakes/' + id + '/post', { method: 'POST' });
      toast('已过账', true); await renderStocktake();
    } catch (e) {
      if (String(e.message).indexOf('未录入') >= 0) {
        if (await confirmOverlay(e.message + '\n\n是否确认「未录入的行按账面数处理」并继续调账？')) {
          try {
            await api('/warehouse/stocktakes/' + id + '/post?allow_unlisted=true', { method: 'POST' });
            toast('已过账（未录入行按账面数）', true); await renderStocktake();
          } catch (e2) { toast('调账失败：' + e2.message); }
        }
      } else { toast('调账失败：' + e.message); }
    }
  }

  async function voidStocktake(id) {
    const reason = await promptDialog('作废原因（必填）');
    if (reason == null) return;
    if (!String(reason).trim()) return toast('作废原因不能为空');
    try { await api('/warehouse/stocktakes/' + id + '/void', { method: 'POST', body: JSON.stringify({ reason: String(reason).trim() }) }); toast('已作废', true); await renderStocktake(); }
    catch (e) { toast('作废失败：' + e.message); }
  }

  // ============================== 仓库设置 ==============================
  async function renderSettings() {
    const main = document.getElementById('wh_main');
    S.whs = await api('/warehouse/warehouses?limit=500');
    const rows = S.whs.map(w => '<tr>' +
      '<td>' + esc(w.code) + '</td>' +
      '<td>' + esc(w.name) + '</td>' +
      '<td>' + esc(w.owner_label || '自有') + (w.is_default ? ' <span class="pill ok">默认</span>' : '') + '</td>' +
      '<td>' + esc(metaLabel('warehouse_types', w.warehouse_type)) + '</td>' +
      '<td>' + esc(w.manager_name || '—') + '</td>' +
      '<td>' + (w.location_enabled ? '<span class="pill ok">已启用</span>' : '<span class="pill">未启用</span>') + '</td>' +
      '<td>' + (w.is_active ? '<span class="pill ok">在用</span>' : '<span class="pill bad">停用</span>') + '</td>' +
      '<td class="u-tar">' + w.sku_count + '</td>' +
      '<td class="u-tar">' + qn(w.total_qty) + '</td>' +
      '<td class="u-tar">' + qm(w.total_amount) + '</td>' +
      '<td class="">' +
        (canConfig() ?
          '<button class="sm ghost" data-act="Warehouse.openWarehouseForm" data-args="' + escAttr(JSON.stringify([w.id])) + '">编辑</button> ' +
          '<button class="sm ghost" data-act="Warehouse.toggleWarehouse" data-args="' + escAttr(JSON.stringify([w.id, !w.is_active])) + '">' +
            (w.is_active ? '停用' : '启用') + '</button> ' +
          (w.location_enabled
            ? '<button class="sm ghost" data-act="Warehouse.openLocationForm" data-args="' + escAttr(JSON.stringify([w.id])) + '">库位</button> '
            : '<button class="sm ghost" disabled title="该仓库未启用库位管理，请先在「编辑」中开启">库位</button> ') +
          '<button class="sm ghost" data-act="Warehouse.delWarehouse" data-args="' + escAttr(JSON.stringify([w.id])) + '">删除</button>' : '') +
      '</td></tr>').join('') || '<tr><td colspan="11" class="muted">还没有仓库，先新建一个</td></tr>';

    main.innerHTML = '<div class="d-flex u-g10 u-aic u-mb10">' +
      '<span class="muted u-fs12">仓库编码由系统按「编号规则 → 仓库编码」自动分配</span><span class="fx1"></span>' +
      (canConfig() ? '<button class="sm primary" data-act="Warehouse.openWarehouseForm">新建仓库</button>' : '') +
      '</div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr>' +
      '<th>编码</th><th>名称</th><th>所有者</th><th>类型</th><th>负责人</th><th>库位管理</th><th>状态</th>' +
      '<th class="u-tar">SKU</th><th class="u-tar">总数量</th><th class="u-tar">总金额</th><th>操作</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<div class="muted u-para u-fs11">仓库有库存或单据时不能删除，请改为停用。库位管理开关在已有库位库存/流水后不可再切换。</div>';
  }

  async function openWarehouseForm(id) {
    let w = { name: '', warehouse_type: 'main', address: '', manager_user_id: null, location_enabled: false, remark: '' };
    if (id) { try { w = await api('/warehouse/warehouses/' + id); } catch (e) { return toast('加载失败：' + e.message); } }
    let mgrs = [];
    try { mgrs = await api('/warehouse/options/managers'); } catch (e) { mgrs = []; }
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>' + (id ? '编辑仓库' : '新建仓库') + '</b><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">取消</button>' +
      '<button class="sm primary" data-act="Warehouse.saveWarehouse" data-args="' + escAttr(JSON.stringify([id || null])) + '">保存</button></div>' +
      '<div class="d-flex u-g10 u-fww u-mb10">' +
      '<label class="d-flex u-g6 u-aic">名称 <input id="whf_name" class="u-w220" value="' + escAttr(w.name) + '"></label>' +
      '<label class="d-flex u-g6 u-aic">类型 <select id="whf_type" class="u-w160">' + metaOpts('warehouse_types', w.warehouse_type) + '</select></label>' +
      '<label class="d-flex u-g6 u-aic">负责人 <select id="whf_mgr" class="u-w200"><option value="">—</option>' +
        mgrs.map(m => '<option value="' + m.id + '"' + (Number(w.manager_user_id) === Number(m.id) ? ' selected' : '') + '>' +
          esc(m.name) + '</option>').join('') + '</select></label>' +
      '</div>' +
      '<div class="d-flex u-g10 u-fww u-mb10">' +
      // 2026-12-28（走查 H-11）：后端 v4 起不再接受「其他」所有者（必 400）⇒ 下拉只留三类；
      // 存量「其他」仓只读回显一个禁用项（不提供再选入口）。
      '<label class="d-flex u-g6 u-aic">所有者 <select id="whf_owner" class="u-w160">' +
        (w.owner_type==='other' ? '<option value="other" selected disabled>其他（历史存量，不可再选）</option>' : '') +
        [['self','自有'],['customer','客户'],['supplier','供应商']].map(([v,t])=>
          '<option value="'+v+'"'+(w.owner_type===v?' selected':'')+'>'+t+'</option>').join('') +
      '</select></label>' +
      '<label class="d-flex u-g6 u-aic u-dn" id="whf_cust_box">客户 <select id="whf_cust" class="u-w200"></select></label>' +
      '<label class="d-flex u-g6 u-aic u-dn" id="whf_sup_box">供应商 <select id="whf_sup" class="u-w200"></select></label>' +
      '<label class="d-flex u-g6 u-aic u-dn" id="whf_name_box">所有者名称 <input id="whf_oname" class="u-w200" value="' + escAttr(w.owner_name || '') + '"></label>' +
      '<label class="d-flex u-g6 u-aic wsnp"><input type="checkbox" class="libtag-ck u-wauto" id="whf_def"' + (w.is_default ? ' checked' : '') + '> 设为默认仓</label>' +
      '</div>' +
      '<div class="d-flex u-g10 u-fww u-mb10">' +
      '<label class="d-flex u-g6 u-aic">地址 <input id="whf_addr" class="u-w320" value="' + escAttr(w.address || '') + '"></label>' +
      '<label class="d-flex u-g6 u-aic wsnp"><input type="checkbox" class="libtag-ck u-wauto" id="whf_loc"' + (w.location_enabled ? ' checked' : '') + '> 启用库位管理</label>' +
      '</div>' +
      '<label class="d-flex u-g6 u-aic u-mb10">备注 <input id="whf_rm" class="w100" value="' + escAttr(w.remark || '') + '"></label>' +
      '<div class="muted u-para u-fs11">库位管理一旦产生库位库存/流水就不能再关闭（避免既有库位账变成孤儿）。' +
      '非自有仓的出入库<b>不影响我方库存</b>（只记录货在哪）。</div>', '820px');
    // 所有者联动：类型决定显示哪个标识输入
    const syncOwner = () => {
      const t = $('#whf_owner').value;
      $('#whf_cust_box').classList.toggle('u-dn', t !== 'customer');
      $('#whf_sup_box').classList.toggle('u-dn', t !== 'supplier');
      $('#whf_name_box').classList.toggle('u-dn', t !== 'other');
    };
    $('#whf_owner').addEventListener('change', syncOwner);
    try { const cs = await api('/warehouse/options/customers');
      $('#whf_cust').innerHTML = '<option value="">— 请选择客户 —</option>' + cs.map(x =>
        '<option value="' + x.id + '"' + (Number(w.owner_customer_id) === Number(x.id) ? ' selected' : '') + '>' +
        esc(x.name) + '</option>').join('');
    } catch (e) { /* 客户下拉失败不阻断表单，保存时后端会报明确原因 */ }
    try { const ss = await api('/warehouse/options/suppliers');
      $('#whf_sup').innerHTML = '<option value="">— 请选择供应商 —</option>' + ss.map(x =>
        '<option value="' + x.id + '"' + (Number(w.owner_supplier_id) === Number(x.id) ? ' selected' : '') + '>' +
        esc(x.name) + '</option>').join('');
    } catch (e) { /* 同上 */ }
    syncOwner();
  }

  async function saveWarehouse(id) {
    const ownerType = $('#whf_owner').value;
    const body = {
      name: $('#whf_name').value.trim(),
      warehouse_type: $('#whf_type').value,
      owner_type: ownerType,
      owner_customer_id: ownerType === 'customer' ? (Number($('#whf_cust').value) || null) : null,
      owner_supplier_id: ownerType === 'supplier' ? (Number($('#whf_sup').value) || null) : null,
      owner_name: ownerType === 'other' ? ($('#whf_oname').value.trim() || null) : null,
      is_default: $('#whf_def').checked,
      manager_user_id: Number($('#whf_mgr').value) || null,
      address: $('#whf_addr').value.trim() || null,
      location_enabled: $('#whf_loc').checked,
      remark: $('#whf_rm').value.trim() || null,
    };
    if (!body.name) return toast('请填写仓库名称');
    try {
      if (id) await api('/warehouse/warehouses/' + id, { method: 'PATCH', body: JSON.stringify(body) });
      else await api('/warehouse/warehouses', { method: 'POST', body: JSON.stringify(body) });
      closeModal(); toast('已保存', true);
      S.whs = await api('/warehouse/warehouses?limit=500');
      await renderSettings();
    } catch (e) { toast('保存失败：' + e.message); }
  }

  async function toggleWarehouse(id, active) {
    if (!await confirmOverlay(active ? '启用该仓库？' : '停用该仓库？停用后不能继续出入库作业（历史数据保留）。')) return;
    try {
      await api('/warehouse/warehouses/' + id, { method: 'PATCH', body: JSON.stringify({ is_active: active }) });
      toast('已更新', true); await renderSettings();
    } catch (e) { toast('操作失败：' + e.message); }
  }

  async function delWarehouse(id) {
    if (!await confirmOverlay('删除该仓库？仅在无库存、无单据、无库位时允许；否则请改为停用。')) return;
    try { await api('/warehouse/warehouses/' + id, { method: 'DELETE' }); toast('已删除', true); await renderSettings(); }
    catch (e) { toast('删除失败：' + e.message); }
  }

  async function openLocationForm(wid) {
    const wh = S.whs.find(x => Number(x.id) === Number(wid));
    // 双保险：按钮在未启用时已 disabled，这里再拦一道（避免旧页面缓存 / 程序化调用绕过）
    if (wh && !wh.location_enabled) {
      return toast('该仓库未启用库位管理：请先点「编辑」勾选「启用库位管理」并保存');
    }
    let locs = [];
    try { locs = await api('/warehouse/locations?warehouse_id=' + wid + '&limit=500'); }
    catch (e) { return toast('库位加载失败：' + e.message); }
    const rows = locs.map(l => '<tr><td>' + esc(l.code) + '</td><td>' + esc(l.name) + '</td>' +
      '<td>' + esc(l.zone || '—') + '</td><td class="u-tar">' + qn(l.qty) + '</td>' +
      '<td>' + (l.is_active ? '在用' : '停用') + '</td>' +
      '<td><button class="sm ghost" data-act="Warehouse.delLocation" data-args="' + escAttr(JSON.stringify([l.id, wid])) + '">删除</button></td></tr>').join('')
      || '<tr><td colspan="6" class="muted">暂无库位</td></tr>';
    openModal('<div class="d-flex u-g10 u-aic u-mb10"><b>库位管理</b>' +
      '<span class="muted">' + esc(whName(wid)) + '</span><span class="fx1"></span>' +
      '<button class="sm ghost" data-act="Common.closeModal">关闭</button></div>' +
      '<div class="d-flex u-g10 u-aic u-mb10">' +
      '<input id="loc_code" class="u-w120" placeholder="编码">' +
      '<input id="loc_name" class="u-w160" placeholder="名称">' +
      '<input id="loc_zone" class="u-w120" placeholder="库区（可空）">' +
      '<button class="sm primary" data-act="Warehouse.saveLocation" data-args="' + escAttr(JSON.stringify([wid])) + '">新增库位</button></div>' +
      '<div class="tbl-scroll"><table class="tbl"><thead><tr><th>编码</th><th>名称</th><th>库区</th>' +
      '<th class="u-tar">库存</th><th>状态</th><th></th></tr></thead><tbody>' + rows + '</tbody></table></div>', '820px');
  }

  async function saveLocation(wid) {
    const code = $('#loc_code').value.trim(), name = $('#loc_name').value.trim();
    if (!code || !name) return toast('库位编码与名称必填');
    try {
      await api('/warehouse/locations', {
        method: 'POST',
        body: JSON.stringify({ warehouse_id: wid, code, name, zone: $('#loc_zone').value.trim() || null }),
      });
      toast('已新增', true); await openLocationForm(wid);
    } catch (e) { toast('新增失败：' + e.message); }
  }
  async function delLocation(id, wid) {
    if (!await confirmOverlay('删除该库位？有库存或流水时不允许。')) return;
    try { await api('/warehouse/locations/' + id, { method: 'DELETE' }); toast('已删除', true); await openLocationForm(wid); }
    catch (e) { toast('删除失败：' + e.message); }
  }

  /** 从合同页跳到某张仓库单据：先切页签，再打开详情。
   *  到货行显示的是「入库单 WI-xxx · 草稿」，点它应直达那张单，而不是只落到列表。 */
  // ⚠️ 「跳转到某张单据详情」不在这里：warehouse.js 是懒加载的，合同页首次打开时
  //    本命名空间还不存在，`data-act="Warehouse.xxx"` 会被判成目标不存在而静默失败。
  //    入口统一放在常驻的 `App.gotoWarehouseDoc(tab, id)`（见 app.js）。

  // F4-08：登出复位（auth.logout 调用）—— 清页面会话态、弹窗表单、查询缓存与下拉候选缓存（跨账号残留）。
  global.WarehouseReset = function () {
    S.tab = 'stock'; S.meta = null; S.ov = null; S.whs = [];
    S.whId = ''; S.asmWh = ''; S.asmAvail = null;
    S.stock = []; S.stockQ = ''; S.onlyNonzero = true; S.stockView = 'overview';
    S.kits = []; S.kitsQ = ''; S.kitsWh = ''; S.kitsNonzero = true; S.kitsOpen = {};
    S.moves = []; S.moveRows = []; S.mvWh = ''; S.mvQ = ''; S.mvBiz = ''; S.mvDocNo = ''; S.mvFrom = ''; S.mvTo = ''; S.mvExt = false;
    S.inbound = []; S.ibStatus = ''; S.ibQ = '';
    S.outbound = []; S.obStatus = ''; S.obQ = '';
    S.transfers = []; S.trStatus = ''; S.trQ = ''; S.transit = [];
    S.stocktakes = []; S.stStatus = '';
    S.locSelWh = null; S.locs = [];
    S.form = null; S.busy = false;
    _ssData = null; _csData = null; _rcData = null;
    _stMats = []; _ret = null; _retMatErrShown = false;
    if (_skuQtyTimer) { clearTimeout(_skuQtyTimer); _skuQtyTimer = null; }
    global.__whSups = null; global.__whCusts = null; global.__whCustContracts = null;
    global.__whProjNodes = null; global.__whProjNodesWhy = null;
    global._skuC = null; global._skuCan = false; global._skuContracts = [];
  };

  global.Warehouse = {
    renderReturns,
    render, ensureReady, setTab, applyStockFilter, openMoves,
    applyMovesFilter, exportMoves,
    exportStock, openStockImport, doStockImport, afterStockImport, exportStocktake, printDoc,
    openPendingRelease, submitPendingRelease,
    setStockView, applyKitsFilter, toggleKitTree,
    openReconcile, applyReconcileGroup,
    openCustomerSummary, loadCustomerSummary,
    openSupplierSummary, loadSupplierSummary,
    applyInboundFilter, openInboundForm, openInboundDetail, addIbRow, delIbRow, onIbWarehouseChange, saveInbound,
    editInbound, postInbound, delInbound,
    applyOutboundFilter, openOutboundForm, openOutboundDetail, editOutbound, addObRow, delObRow, onObWarehouseChange, onObBizChange, onObCustomerChange,
    onObMaterial, pickObAssets, confirmObAssets, cancelObAssets, saveOutbound,
    postOutbound, delOutbound,
    applyTransferFilter, openTransferDetail, openTransit, openTransferForm, addTrRow, delTrRow,
    onTransferWarehouseChange, saveTransfer, shipTransfer, receiveTransfer, voidTransfer, delTransfer,
    applyStocktakeFilter, openStocktakeDetail, openStocktakeForm, onStWarehouseChange, onStScopeChange,
    openStocktakeWorkbench, closeStocktakeWorkbench, scanStocktake, openIssueResolve, doResolve,
    openAssemblyForm, openDisassemblyForm, loadDisassemblyAssets, submitAssembly, submitDisassembly,
    openSkuConversion, onSkuContract, loadSkuAssets, onSkuQtyInput, previewSkuConversion, submitSkuConversion,
    openSkuConversions, voidSkuConversion,
    applyAssemblyFilter, onAsProduct, onDsProduct, openAssetBook,
    openAssetCodes, gotoAssetBook,
    confirmDisassembly,
    openAssemblyDetail,
    switchRetKind,
    openOverlap, reviewOverlap, toggleTrAll,
    addRetRow, delRetRow, onRetMaterial, onRetCustomer, onRetWh, onRetDisp, pickReturnAssets, confirmReturnAssets, submitReturn,
    createStocktake, openCountForm, saveCount, postStocktake, voidStocktake,
    openWarehouseForm, saveWarehouse, toggleWarehouse, delWarehouse, openLocationForm, saveLocation, delLocation,
  };
})(window);
