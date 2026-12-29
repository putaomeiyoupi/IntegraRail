// asset.js —— 实物码（一物一码）独立页面（2026-12-13，R-0375）
// ============================================================================
// 为什么单独一个模块，而不是仓库管理的一个页签
// ------------------------------------------
// 实物码是**一台设备**的终身身份，不是仓库单据的附属字段：
//   采购到货（建码） → 入库 → 出库/调拨/盘点 → 交付客户 →（将来的）调试 → 报废/耗用
// 它横跨采购、仓库、调试三个域。挂在「仓库管理」下面有两个硬伤：
//   ① 视角错了：仓库页关心的是「单据与库存」，本页关心的是「这一台设备」；
//   ② 权限错了：将来调试人员要按码查这台机器，就得先拿到仓库读权限 —— 而仓库读能看全部单据。
// ⇒ 本页是「以码为线索」的**唯一**入口：扫码/输片段 → 一台设备的全生命周期。
//
// 权限口径（刻意不新造权限码）
// ----------------------------
// 本页数据全部来自 `/warehouse/assets*`，其闸门是 `warehouse:read` ⇒ 门户卡片的准入码就是
// `warehouse:read`（见 app.js 注释）。**不**新增 `module:asset` / `asset:read`：此刻没有任何
// 端点会认它们，加进目录只会变成「可勾但不生效」的误导项。等调试侧真有了按码关联的端点、
// 且出现「只有调试权限」的用户，再拆码 —— 那才是第二道门。
//
// 依赖：common.js（$ / esc / api / toast / openModal / closeModal / fmt / fmtDt /
//                  statusPill / statusLabel / hasPerm / isAdminUser / lazyLoad）
// 入口：门户卡片 → App.showAsset(pre)（懒加载本文件）→ Asset.render(pre)
// 页面：index.html #assetView / #asset_main
// ============================================================================
(function (global) {
  'use strict';

  const R = 'warehouse:read';

  const S = {
    q: '', mat: '', wh: '', st: '',
    rows: [],
    mats: null,     // 物料下拉候选（首屏拉一次，重进页面复用）
    whs: null,      // 仓库下拉候选
    busy: false,
  };

  function escAttr(s) { return escA(s == null ? '' : s); }
  function canRead() { return hasPerm(R) || isAdminUser(); }
  /** F4-10：打印/补打标签是写操作（后端 reprint 依赖 warehouse:write）—— 只读账号不渲染写入口。 */
  function canWriteAsset() { return hasPerm('warehouse:write') || isAdminUser(); }

  /** 状态枚举的**唯一来源** = `common.js` 镜像的 `STATUS.ASSET`（真源 = 后端 `constants.ASSET_STATUSES`，
   *  由 `test_constants_parity` 守漂移）。
   *  ⚠️ 2026-12-13 迁移时顺手修掉一处真 bug：原仓库页手写的标签表只有 6 个值，
   *     缺 `pending_inspection`（待检）与 `disassembled`（已拆解）⇒ 这两种状态的设备
   *     **在下拉里筛不出来**，且列表里显示英文枚举。现在值取自 `STATUS.ASSET`、中文取自
   *     `statusLabel`，两处同源，不可能再漂。 */
  function assetStatusOpts(sel) {
    const vals = Object.values(global.STATUS.ASSET);   // 后端声明顺序
    return '<option value="">全部</option>' + vals.map(v =>
      '<option value="' + escAttr(v) + '"' + (String(sel) === String(v) ? ' selected' : '') + '>' +
      esc(statusLabel(v, 'asset')) + '</option>').join('');
  }

  // ------------------------------ 渲染入口 ------------------------------
  /** `pre` = `{ material_id?, warehouse_id?, code? }`：从仓库页/组装弹窗跳来时带预筛条件。 */
  async function render(pre) {
    const box = $('#asset_main');
    if (!box) return;
    if (!canRead()) {
      box.innerHTML = '<div class="muted u-p16">你没有实物码查看权限（warehouse:read）。</div>';
      return;
    }
    S.q = (pre && pre.code) ? String(pre.code) : '';
    S.mat = (pre && pre.material_id) ? String(pre.material_id) : '';
    S.wh = (pre && pre.warehouse_id) ? String(pre.warehouse_id) : '';
    S.st = '';
    try {
      // WP1：实物码页只认 warehouse:read，用跨模块最小候选（含停用以便筛选存量）
      if (!S.mats) S.mats = await api('/materials/options?limit=1000&include_inactive=1');
      if (!S.whs) S.whs = await api('/warehouse/warehouses');
    } catch (e) {
      box.innerHTML = '<div class="muted u-p16">基础数据加载失败：' + esc(e.message) + '</div>';
      return;
    }
    box.innerHTML = _shellHtml();
    await loadAssets();
  }

  function _shellHtml() {
    const mats = S.mats || [], whs = S.whs || [];
    return '<div class="card u-p12">' +
        // 主路径排在筛选之前：现场扫一下码就走这条路，不该先让人选物料。
        '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
          '<label class="u-fs12" for="as_q">实物码 / 序列号</label>' +
          '<input id="as_q" class="u-w320" autocomplete="off" value="' + escAttr(S.q) + '"' +
            ' placeholder="扫码或输入片段，回车查询"' +
            ' data-ev="keydown" data-act="Asset.onQueryKey" data-args="[&quot;$event&quot;]">' +
          '<button class="sm primary" data-act="Asset.loadAssets">查询</button>' +
          '<span class="fx1"></span>' +
          (canWriteAsset() ? '<button class="sm primary" data-act="Asset.printAssetLabels">打印选中标签</button>' : '') +
        '</div>' +
        '<div class="d-flex u-g10 u-aic u-fww u-mb10">' +
          '<label class="u-fs12">物料</label><select id="as_mat" class="u-w220"' +
            ' data-ev="change" data-act="Asset.loadAssets">' +
            '<option value="">全部</option>' +
            mats.map(m => '<option value="' + m.id + '"' +
              (String(m.id) === String(S.mat) ? ' selected' : '') + '>' +
              esc((m.code || '') + ' ' + m.name) + '</option>').join('') +
          '</select>' +
          '<label class="u-fs12">仓库</label><select id="as_wh" class="u-w160"' +
            ' data-ev="change" data-act="Asset.loadAssets">' +
            '<option value="">全部</option>' +
            whs.map(w => '<option value="' + w.id + '"' +
              (String(w.id) === String(S.wh) ? ' selected' : '') + '>' +
              esc(w.name) + '</option>').join('') +
          '</select>' +
          '<label class="u-fs12">状态</label><select id="as_status" class="u-w120"' +
            ' data-ev="change" data-act="Asset.loadAssets">' + assetStatusOpts(S.st) + '</select>' +
          '<button class="sm ghost" data-act="Asset.clearFilters">清空筛选</button>' +
        '</div>' +
        '<div class="muted u-fs12 u-mb8">实物码与<b>厂商序列号</b>都参与匹配（不区分大小写）；' +
          '输入完整码回车直接打开详情。补打只补打<b>同一个码</b> —— 换码会让已贴出的标签指向不存在的码。</div>' +
        '<div id="as_list"><div class="muted">加载中…</div></div>' +
        '<div id="as_pager"></div>' +
      '</div>';
  }

  // ------------------------------ 列表 ------------------------------
  // F4-07：服务端分页（后端已回 X-Total-Count）；此前 limit=500 且把 rows.length 当「共 N 件」。
  let _asPage = 1;
  let _asPs = (global.Pager ? global.Pager.size("asset_assets", 50) : 50);
  let _asFltKey = "";

  function _filterParams() {
    const q = new URLSearchParams();
    const mid = ($('#as_mat') || {}).value, wid = ($('#as_wh') || {}).value, st = ($('#as_status') || {}).value;
    const kw = ((($('#as_q') || {}).value) || '').trim();
    if (mid) q.set('material_id', mid);
    if (wid) q.set('warehouse_id', wid);
    if (st) q.set('status', st);
    if (kw) q.set('q', kw);
    return { qs: q.toString(), mid: mid, kw: kw };
  }

  let _asSeq = 0;   // F4-10：请求序号（旧响应晚到不得覆盖新查询）；不再用 S.busy 丢请求
  async function loadAssets() {
    const seq = ++_asSeq;
    const f = _filterParams();
    if (f.qs !== _asFltKey) { _asFltKey = f.qs; _asPage = 1; }   // 筛选变化回第 1 页
    let rows = [], total = 0, loadErr = null;
    try {
      const pg = await apiPage('/warehouse/assets?' + f.qs, { limit: _asPs, offset: (_asPage - 1) * _asPs });
      rows = pg.rows || []; total = pg.total || rows.length;
    }
    catch (e) { loadErr = (e && e.message) || '加载失败'; }
    if (seq !== _asSeq) return;   // 已被更新的查询取代
    const box = $('#as_list');
    if (!box) return;
    if (loadErr) {
      // F4-10：加载失败必须显式报错 + 可重试（此前吞错显示成「没有符合条件的实物」）
      const pg = $('#as_pager'); if (pg) pg.innerHTML = '';
      box.innerHTML = '<div class="err u-p8">实物码加载失败：' + esc(loadErr) +
        ' <button class="ghost sm" data-act="Asset.loadAssets">重试</button></div>';
      return;
    }
    S.rows = rows;
    if (!rows.length) {
      const pg = $('#as_pager'); if (pg) pg.innerHTML = '';
      if (_asPage > 1 && total > 0) { _asPage = 1; return loadAssets(); }   // 末页被删空 ⇒ 回第 1 页
      // 2026-12-10：数量记账的物料在台账里永远是空的（它不是没入库，而是「没有逐台码」）
      box.innerHTML = '<div class="muted u-p8">没有符合条件的实物' +
        (f.mid ? '；若该物料是「数量记账」，本来就没有实物码（只有「一物一码」才有）' : '') + '</div>';
      return;
    }
    box.innerHTML =
      '<div class="u-scroll"><table class="tbl"><thead><tr>' +
        '<th class="u-w40"><input type="checkbox" id="as_all" class="libtag-ck u-wauto"' +
          ' data-act="Asset.toggleAll" data-ev="change" data-args="[&quot;$el&quot;]"></th>' +
        '<th class="u-w170">实物码</th><th class="u-w180">序列号</th><th>物料</th>' +
        '<th class="u-w120">仓库</th><th class="u-w90">状态</th>' +
        '<th class="u-w90">成本</th><th class="u-w92">标签</th><th class="u-w160">操作</th>' +
      '</tr></thead><tbody>' +
      rows.map(a =>
        '<tr data-aid="' + a.id + '">' +
          '<td><input type="checkbox" class="as-ck libtag-ck u-wauto" value="' + a.id + '"></td>' +
          '<td class="u-nowrap"><button class="sm ghost" data-act="Asset.openAsset" data-args="' +
            escAttr(JSON.stringify([a.id])) + '">' + esc(a.asset_code) + '</button></td>' +
          '<td class="u-nowrap">' + (a.vendor_serial ? esc(a.vendor_serial) : '<span class="muted">—</span>') + '</td>' +
          '<td>' + esc((a.material_code_snapshot || '') + ' ' + (a.material_name || '')) + '</td>' +
          '<td>' + esc(a.warehouse_name || '—') + '</td>' +
          '<td>' + statusPill(a.status, 'asset') + '</td>' +
          '<td>' + fmt(a.unit_cost) + '</td>' +
          '<td>' + esc(statusLabel(a.label_status, 'label')) + '</td>' +
          '<td class="u-nowrap">' + (canWriteAsset()
            ? '<button class="sm ghost" data-act="Asset.printAssetLabels" data-args="' +
                escAttr(JSON.stringify([a.id])) + '">打标签</button> ' +
              '<button class="sm ghost" data-act="Asset.reprintAsset" data-args="' +
                escAttr(JSON.stringify([a.id])) + '">补打</button>'
            : '<span class="muted u-fs12" title="需要仓库写权限（warehouse:write）">只读</span>') + '</td>' +
        '</tr>').join('') +
      '</tbody></table></div>' +
      '<div class="muted u-fs12 u-mt6">共 ' + total + ' 件' + (total > rows.length ? '（当前第 ' + _asPage + ' 页，每页 ' + _asPs + ' 件）' : '') + '</div>';
    if (global.Pager) Pager.render($('#as_pager'), {
      page: _asPage, pageSize: _asPs, total: total, storageKey: "asset_assets",
      onChange: function (v) { _asPage = v.page; _asPs = v.pageSize; loadAssets(); },
    });
    // 输入的就是**完整码**且唯一命中 ⇒ 直接打开详情。
    // 这就是「以码为线索」的主路径：扫码枪输完即回车，不该让人再点一次。
    // 片段则留在列表里让用户挑（片段可能命中多件，自动开详情会挑错）。
    if (f.kw && rows.length === 1 && total === 1
        && String(rows[0].asset_code).toUpperCase() === f.kw.toUpperCase()) {
      // 只有**唯一命中**（total===1）才自动开详情 —— 分页下一行 ≠ 全局唯一
      openAsset(rows[0].id);
    }
  }

  function toggleAll(el) {
    document.querySelectorAll('.as-ck').forEach(c => { c.checked = !!el.checked; });
  }

  /** 码查询框回车即查 —— 扫码枪的行为就是「输完自动回车」。 */
  function onQueryKey(ev) {
    if (ev && ev.key === 'Enter') {
      ev.preventDefault();
      loadAssets();
    }
  }

  /** 清空所有筛选（含码框）：列表回到「全量最近」状态。 */
  async function clearFilters() {
    ['#as_q', '#as_mat', '#as_wh', '#as_status'].forEach(sel => {
      const el = $(sel); if (el) el.value = '';
    });
    await loadAssets();
  }

  // ------------------------------ 详情 ------------------------------
  /** 详情的一行「标签 + 值」。`value` 必须是**已转义**的 HTML，null/空显示破折号。 */
  function _kv(label, value) {
    const v = (value === null || value === undefined || value === '')
      ? '<span class="muted">—</span>' : value;
    return '<div class="d-flex u-g10 u-mb6">' +
      '<span class="muted u-fs12 u-w120">' + esc(label) + '</span>' +
      '<span class="fx1">' + v + '</span></div>';
  }

  function _sec(title) {
    return '<div class="u-mt10 u-mb6"><b>' + esc(title) + '</b></div>';
  }

  function _docCell(r) {
    if (!r) return null;
    return esc(r.doc_type_label) + ' <b>' + esc(r.doc_no || ('#' + r.doc_id)) + '</b>';
  }

  function _peerTable(rows) {
    return '<div class="u-scroll"><table class="tbl"><thead><tr>' +
      '<th>实物码</th><th>物料</th><th class="u-w90">状态</th></tr></thead><tbody>' +
      rows.map(r => '<tr>' +
        '<td class="u-nowrap"><button class="sm ghost" data-act="Asset.openAsset" data-args="' +
          escAttr(JSON.stringify([r.id])) + '">' + esc(r.asset_code) + '</button></td>' +
        '<td>' + esc((r.material_code_snapshot || '') + ' ' + (r.material_name || '')) + '</td>' +
        '<td>' + statusPill(r.status, 'asset') + '</td>' +
      '</tr>').join('') + '</tbody></table></div>';
  }

  /** 生命周期时间线：只列**已发生**的节点，按发生顺序（采购入库 → 出库 → 交付 → 当前）。
   *  ⚠️ 全部由后端真实字段派生（`inbound_at` / 出库单据 `at` / `delivery_confirmed_at`），
   *     没有的节点**不占位** —— 空行会让人以为「该节点执行了但没记录」。 */
  function _timeline(d) {
    const a = d.asset || {};
    const out = [];
    const push = (t, node, html) => {
      out.push('<tr><td class="u-nowrap">' + (t ? esc(fmtDt(t)) : '<span class="muted">—</span>') + '</td>' +
        '<td class="u-nowrap">' + esc(node) + '</td><td>' + html + '</td></tr>');
    };
    if (d.inbound || a.inbound_at) {
      push(a.inbound_at, '采购入库',
        _docCell(d.inbound) + (a.warehouse_name ? ' · ' + esc(a.warehouse_name) : ''));
    }
    if (d.outbound) {
      push(d.outbound.at, '出库',
        _docCell(d.outbound) + (d.customer_name ? ' · ' + esc(d.customer_name) : ''));
    }
    if (a.delivery_confirmed_at) {
      push(a.delivery_confirmed_at, '交付确认',
        (d.customer_name ? esc(d.customer_name) : '—') +
        (d.delivery_confirmed_by_name ? ' · 确认人 ' + esc(d.delivery_confirmed_by_name) : ''));
    }
    // 当前态：不按时间排序（它是「现在」），单独一行垫底
    const where = a.warehouse_name ? ('仓库 ' + esc(a.warehouse_name))
      : (d.customer_name ? ('客户 ' + esc(d.customer_name)) : '—');
    out.push('<tr><td class="u-nowrap muted">当前</td><td class="u-nowrap">状态</td><td>' +
      statusPill(a.status, 'asset') + ' · ' + where + '</td></tr>');
    return '<div class="u-scroll"><table class="tbl"><thead><tr>' +
      '<th class="u-w160">时间</th><th class="u-w120">节点</th><th>内容</th></tr></thead><tbody>' +
      out.join('') + '</tbody></table></div>';
  }

  /** 调试历史（§7.5，**只读**）：按**装配段**渲染 —— 一段 = 这件实物在某台设备上的一次在装。
   *
   *  ⚠️ 这里**不加任何写按钮**：实物码是独立模块，`module:asset` 零强制是刻意设计。
   *     段头的「打印此件调试记录」属**只读导出**，因此不破这条约束。
   *  ⚠️ `null`（无权限 / 无节点读）⇒ **整块不渲染**；`{segments: []}`（有权但没装过）⇒ 渲染空态。
   *     两者可区分是后端刻意留的（§8.6）—— 无权限者不该从「有没有这块」反推该件是否被调试过。
   *  ⚠️ 按钮权限 = 端点口径 `require_any(:read, :report)`：**不按 `:report` 单独收紧**
   *     （否则只有 `:read` 的人看得见按钮却调不了接口，「界面比接口严」最后会被当 bug 报）。 */
  function _commissioningHtml(c) {
    if (!c) return '';                                  // 无权限：整块不出现
    const segs = c.segments || [];
    const canPrint = hasPerm('commissioning:read') || hasPerm('commissioning:report') || isAdminUser();
    let html = _sec('调试历史');
    if (!segs.length) {
      return html + '<div class="muted u-fs12 u-mb6">该件尚未装配到任何设备（无调试记录）</div>';
    }
    html += segs.map(sg => {
      const dev = sg.dev || {};
      const head = '第 ' + sg.seq + ' 件 · ' +
        (sg.removed_at
          ? '已于 ' + esc(fmtDt(sg.removed_at)) + ' 换下' + (sg.remove_reason ? '（' + esc(sg.remove_reason) + '）' : '')
          : '在装') +
        ' · ' + esc(dev.device_code || '') + (dev.device_name ? ' ' + esc(dev.device_name) : '') +
        (dev.project_node_name ? ' · ' + esc(dev.project_node_name) : '') +
        (dev.is_void ? ' · <span class="muted">设备已作废</span>' : '');
      const rows = (sg.records || []).map(r =>
        '<tr><td class="u-nowrap">' + esc(fmtDt(r.performed_at)) + '</td>' +
        '<td class="u-nowrap">' + esc(r.record_no) + '</td>' +
        '<td class="u-nowrap">' + esc(r.stage_name || '—') + '</td>' +
        '<td class="u-nowrap">' + statusPill(r.result === 'passed' ? 'passed' : 'failed', 'commissioning') + '</td>' +
        '<td class="u-nowrap">' + r.items_passed + ' / ' + r.items_total + '</td>' +
        '<td class="u-nowrap">' + esc(r.performed_by_name || r.performer_name || '—') + '</td></tr>').join('');
      return '<div class="u-mb10">' +
        '<div class="d-flex u-g10 u-mb6"><span class="fx1"><b>' + head + '</b></span>' +
          (canPrint
            ? '<button class="sm ghost" data-act="Asset.printSegments" data-args="' +
              escAttr(JSON.stringify([[sg.segment_id]])) + '">打印此件调试记录</button>'
            : '') +
        '</div>' +
        (rows
          ? '<div class="u-scroll"><table class="tbl"><thead><tr>' +
            '<th class="u-w160">时间</th><th class="u-w160">记录编号</th><th>阶段</th>' +
            '<th class="u-w90">结果</th><th class="u-w90">通过项</th><th>提交人</th>' +
            '</tr></thead><tbody>' + rows + '</tbody></table></div>'
          : '<div class="muted u-fs12">该段无调试记录</div>') +
        '</div>';
    }).join('');
    return html;
  }

  /** 段头「打印此件调试记录」→ 打印模块的独立入口（§7.6 实现要点 B 第 8 条 ①）。
   *
   *  ⚠️ **不另写渲染**：直接复用 `window.CPrint`（按模块懒加载），只把「按装配段」这个范围
   *     交给它 —— 结论口径只允许存在一处，写第二套必然分叉。
   *  ⚠️ 默认 `mode=record`（打**记录**）：入口语义是「这件实物的调试记录凭证」；
   *     要打报告得自己有 `commissioning:report`，由端点 403 并原样显示提示。 */
  async function printSegments(ids) {
    const list = (ids || []).map(Number).filter(n => n > 0);
    if (!list.length) { toast('没有可打印的装配段'); return; }
    try {
      await global.lazyLoad('/ui/js/commissioning_print.js');
    } catch (e) {
      toast('打印模块加载失败，请刷新页面后重试');
      return;
    }
    if (!global.CPrint || !global.CPrint.openSegments) {
      toast('打印模块未就绪（CPrint.openSegments 不可用）');
      return;
    }
    await global.CPrint.openSegments(list, { mode: 'record' });
  }

  function _detailHtml(d) {
    const a = d.asset || {};
    let html = '<div class="sec-title">实物码详情</div>' +
      '<div class="u-mb10"><b>' + esc(a.asset_code || '') + '</b> ' + statusPill(a.status, 'asset') +
        ' <span class="muted u-fs12">标签 ' + esc(statusLabel(a.label_status, 'label')) + '</span></div>';

    html += _kv('物料', esc((a.material_code_snapshot || '') + ' ' + (a.material_name || '')));
    html += _kv('厂商序列号', a.vendor_serial ? esc(a.vendor_serial) : null);

    html += _sec('生命周期');
    html += _timeline(d);

    html += _sec('来源');
    html += _kv('采购合同', d.inbound_purchase_contract_no ? esc(d.inbound_purchase_contract_no) : null);
    html += _kv('供货合同',
      d.allocated_supply_contract_no ? esc(d.allocated_supply_contract_no)
        : (d.supply_contract_no ? esc(d.supply_contract_no) : null));

    html += _sec('位置与归属');
    html += _kv('仓库', esc(a.warehouse_name || '（不在仓内）'));
    html += _kv('库位', d.location_name ? esc(d.location_name) : null);
    html += _kv('客户', d.customer_name ? esc(d.customer_name) : null);
    html += _kv('项目节点', d.project_node_name ? esc(d.project_node_name) : null);
    html += _kv('成本', fmt(a.unit_cost));
    html += _kv('备注', d.remark ? esc(d.remark) : null);
    html += _kv('交付备注', a.delivery_note ? esc(a.delivery_note) : null);

    html += _sec('关联单据');
    html += (d.docs && d.docs.length)
      ? '<div class="u-scroll"><table class="tbl"><thead><tr>' +
          '<th class="u-w90">角色</th><th class="u-w120">单据</th><th>单号</th><th class="u-w160">时间</th>' +
        '</tr></thead><tbody>' +
        d.docs.map(r => '<tr>' +
          '<td>' + esc(r.role_label || '—') + '</td>' +
          '<td>' + esc(r.doc_type_label) + '</td>' +
          '<td class="u-nowrap">' + esc(r.doc_no || ('#' + r.doc_id)) + '</td>' +
          '<td class="u-nowrap">' + esc(r.at ? fmtDt(r.at) : '—') + '</td>' +
        '</tr>').join('') + '</tbody></table></div>'
      : '<div class="muted u-fs12 u-mb6">无单据关联记录</div>';

    html += _sec('结构关系（组装 / 拆解）');
    html += _kv('所属成品', d.parent
      ? '<button class="sm ghost" data-act="Asset.openAsset" data-args="' +
        escAttr(JSON.stringify([d.parent.id])) + '">' + esc(d.parent.asset_code) + '</button> ' +
        esc(d.parent.material_name || '')
      : null);
    if (d.children && d.children.length) {
      html += '<div class="muted u-fs12 u-mb6">由以下 ' + d.children.length + ' 件组成：</div>' +
        _peerTable(d.children);
    } else {
      html += _kv('组成件', null);
    }

    html += _sec('成本变更历史');
    html += (d.cost_changes && d.cost_changes.length)
      ? '<div class="u-scroll"><table class="tbl"><thead><tr>' +
          '<th class="u-w160">时间</th><th class="u-w160">变化</th><th>依据</th>' +
        '</tr></thead><tbody>' +
        d.cost_changes.map(c => '<tr>' +
          '<td class="u-nowrap">' + esc(c.changed_at ? fmtDt(c.changed_at) : '—') + '</td>' +
          '<td class="u-nowrap">' + fmt(c.old_cost) + ' → ' + fmt(c.new_cost) + '</td>' +
          '<td>' + esc(c.source_no || c.source_type || '—') + '</td>' +
        '</tr>').join('') + '</tbody></table></div>'
      : '<div class="muted u-fs12 u-mb6">无（成本未重估过）</div>';

    html += _sec('标签补打');
    html += (d.reprints && d.reprints.length)
      ? '<div class="u-scroll"><table class="tbl"><thead><tr>' +
          '<th class="u-w160">时间</th><th>备注</th>' +
        '</tr></thead><tbody>' +
        d.reprints.map(r => '<tr>' +
          '<td class="u-nowrap">' + esc(fmtDt(r.reprinted_at)) + '</td>' +
          '<td>' + (r.note ? esc(r.note) : '<span class="muted">—</span>') + '</td>' +
        '</tr>').join('') + '</tbody></table></div>'
      : '<div class="muted u-fs12 u-mb6">无（补打不换码，只留痕）</div>';

    html += _commissioningHtml(d.commissioning);

    // 靠右用 `.fx1` 占位，而不是 `.u-row-end` —— 后者在多声明组件类里带 `gap`，
    // 会静默盖掉 `.u-g10`（cascade 守卫实测报过）。
    html += '<div class="d-flex u-g10 u-mt10"><span class="fx1"></span>' +
      (canWriteAsset()
        ? '<button class="sm ghost" data-act="Asset.printAssetLabels" data-args="' +
            escAttr(JSON.stringify([a.id])) + '">打标签</button>' +
          '<button class="sm ghost" data-act="Asset.reprintAsset" data-args="' +
            escAttr(JSON.stringify([a.id])) + '">补打</button>'
        : '') +
      ((hasPerm('warehouse:post') || isAdminUser()) && a.status === STATUS.ASSET.IN_STOCK
        ? '<button class="sm ghost" data-act="Asset.openOwnership" data-args="' +
          escAttr(JSON.stringify([a.id])) + '">调整归属</button>' : '') +
      '<button class="sm" data-act="Common.closeModal">关闭</button>' +
      '</div>';
    return html;
  }

  /** 单条实物码详情 —— 「以码为线索」查询的落点。本版**只读**（编辑另行设计）。 */
  async function openAsset(aid) {
    let d;
    try { d = await api('/warehouse/assets/' + aid); }
    catch (e) { toast(e.message); return; }
    openModal(_detailHtml(d), '760px');
  }

  // ---------------------- 归属调整（改供货合同） ----------------------
  /** v7：归属=到货。未分配码在这里选目标合同 → 生成供货到货并绑定；
   *  已归属码不允许直接改（需先作废对应到货）。 */
  async function openOwnership(aid) {
    let d, opts;
    try {
      d = await api('/warehouse/assets/' + aid);
      opts = await api('/warehouse/assets/ownership-options');
    } catch (e) { return toast(e.message); }
    const a = d.asset || {};
    const cur = opts.find(o => Number(o.contract_id) === Number(a.contract_id));
    const list = opts.filter(o => Number(o.contract_id) !== Number(a.contract_id));
    const copts = '<option value="">请选择目标合同（需有未到货的待定/库存销售下单）</option>' + list.map(o =>
      '<option value="' + o.contract_id + '">' + esc(o.contract_no) + ' · ' +
      esc(o.customer_name || '') + '</option>').join('');
    openModal('<div class="sec-title">确认到货并绑定 · ' + esc(a.asset_code || '') + '</div>' +
      '<div class="muted u-fs12 u-mb8">当前：' +
        (cur ? esc(cur.contract_no) + ' · ' + esc(cur.customer_name || '') : '未分配') +
        '；确认后生成一张供货到货并把码绑定到目标合同，库存不移动。</div>' +
      '<label>目标合同</label><select id="ow_target" data-ev="change" data-act="Asset.previewOwnership" ' +
        'data-args="' + escAttr(JSON.stringify([aid])) + '">' + copts + '</select>' +
      '<label>备注</label><input id="ow_reason" maxlength="200" placeholder="如：确认交付客户 / 到货备注">' +
      '<div id="ow_preview" class="u-mt8 u-fs12 muted"></div>' +
      '<div id="ow_err" class="err"></div>' +
      '<div class="d-flex u-g10 u-mt14"><span class="fx1"></span>' +
        '<button class="ghost sm" data-act="Common.closeModal">取消</button>' +
        '<button class="sm" data-act="Asset.submitOwnership" data-write ' +
          'data-args="' + escAttr(JSON.stringify([aid])) + '">确认到货</button></div>', '620px');
    await previewOwnership(aid);
  }

  async function previewOwnership(aid) {
    const box = $('#ow_preview'); if (!box) return;
    const cid = $('#ow_target').value ? +$('#ow_target').value : null;
    box.innerHTML = '<span class="muted">计算中…</span>';
    let p;
    try { p = await api('/warehouse/assets/' + aid + '/ownership-preview?contract_id=' +
      (cid == null ? '' : cid)); }
    catch (e) { box.innerHTML = '<span class="err">' + esc(e.message) + '</span>'; return; }
    const tgt = p.target;
    let h = '<div>目标：' + (tgt ? esc(tgt.contract_no) + ' · ' + esc(tgt.customer_name || '') : '未选择') + '</div>';
    h += '<div class="u-mt4">' + esc(p.amount_note) + '</div>';
    if (p.blocked_reason) h += '<div class="err u-mt6">' + esc(p.blocked_reason) + '</div>';
    box.innerHTML = h;
  }

  async function submitOwnership(aid) {
    const err = $('#ow_err'), reason = ($('#ow_reason').value || '').trim();
    const cid = $('#ow_target').value ? +$('#ow_target').value : null;
    if (cid == null) { err.textContent = '请选择目标合同'; return; }
    if (reason.length < 2) { err.textContent = '请填写备注（至少 2 个字）'; return; }
    const pv = await api('/warehouse/assets/' + aid + '/ownership-preview?contract_id=' +
      (cid == null ? '' : cid));
    if (!pv.can_change) { err.textContent = pv.blocked_reason || '当前不可调整'; return; }
    try {
      await api('/warehouse/assets/' + aid + '/ownership', {
        method: 'POST', body: JSON.stringify({ contract_id: cid, reason: reason }),
      });
      toast('已确认到货并绑定实物码', true);
      closeModal();
      await openAsset(aid);
    } catch (e) { err.textContent = e.message; }
  }

  // ------------------------------ 标签打印 ------------------------------
  async function reprintAsset(aid) {
    try {
      const r = await api('/warehouse/assets/' + aid + '/reprint', {
        method: 'POST', body: JSON.stringify({ note: null }),
      });
      toast('已补打 ' + r.asset_code + '（第 ' + r.reprint_count + ' 次，码不变）', true);
      await printAssetLabels(aid, true);
    } catch (e) { toast(e.message); }
  }

  // Code39：43 字符表（n=窄 w=宽，每字符 9 元素 5 条 4 空）。vendor 为空，不引第三方。
  const _C39 = {
    '0': 'nnnwwnwnn', '1': 'wnnwnnnnw', '2': 'nnwwnnnnw', '3': 'wnwwnnnnn', '4': 'nnnwwnnnw',
    '5': 'wnnwwnnnn', '6': 'nnwwwnnnn', '7': 'nnnwnnwnw', '8': 'wnnwnnwnn', '9': 'nnwwnnwnn',
    'A': 'wnnnnwnnw', 'B': 'nnwnnwnnw', 'C': 'wnwnnwnnn', 'D': 'nnnnwwnnw', 'E': 'wnnnwwnnn',
    'F': 'nnwnwwnnn', 'G': 'nnnnnwwnw', 'H': 'wnnnnwwnn', 'I': 'nnwnnwwnn', 'J': 'nnnnwwwnn',
    'K': 'wnnnnnnww', 'L': 'nnwnnnnww', 'M': 'wnwnnnnwn', 'N': 'nnnnwnnww', 'O': 'wnnnwnnwn',
    'P': 'nnwnwnnwn', 'Q': 'nnnnnnwww', 'R': 'wnnnnnwwn', 'S': 'nnwnnnwwn', 'T': 'nnnnwnwwn',
    'U': 'wwnnnnnnw', 'V': 'nwwnnnnnw', 'W': 'wwwnnnnnn', 'X': 'nwnnwnnnw', 'Y': 'wwnnwnnnn',
    'Z': 'nwwnwnnnn', '-': 'nwnnnnwnw', '.': 'wwnnnnwnn', ' ': 'nwwnnnwnn', '$': 'nwnwnwnnn',
    '/': 'nwnwnnnwn', '+': 'nwnnnwnwn', '%': 'nnnwnwnwn', '*': 'nwnnwnwnn',
  };

  /** 生成 Code39 条码的 DOM 片段（**不用 SVG**：C8 门禁禁止 frontend/js 出现 `<svg`，
      那是树引导线的历史包袱；条码改用 <i> + CSS 宽度，打印一样清晰且不用改门禁）。 */
  function _code39Bars(text) {
    const seq = '*' + String(text).toUpperCase() + '*';
    let html = '';
    for (let i = 0; i < seq.length; i++) {
      const pat = _C39[seq[i]];
      if (!pat) continue;
      for (let j = 0; j < 9; j++) {
        const wide = pat[j] === 'w';
        const isBar = j % 2 === 0;   // 偶数位是条，奇数是空
        // ⚠️ 类名必须是**完整字面量**：写成 'al-' + 'w' 会让类名扫描器把 "al-" 当成类名（已踩）。
        html += wide
          ? (isBar ? '<i class="al-el al-w"></i>' : '<i class="al-el al-w al-sp"></i>')
          : (isBar ? '<i class="al-el al-n"></i>' : '<i class="al-el al-n al-sp"></i>');
      }
      if (i < seq.length - 1) html += '<i class="al-el al-n al-sp"></i>';   // 字符间隔
    }
    return '<span class="al-bars" role="img" aria-label="条码 ' + esc(text) + '">' + html + '</span>';
  }

  async function printAssetLabels(one, skipAsk) {
    const ids = one
      ? [Number(one)]
      : Array.from(document.querySelectorAll('.as-ck:checked')).map(x => Number(x.value));
    if (!ids.length) return toast('请先勾选要打印的实物');
    // F4-07：按 id 逐条取（当前页已有直接用 S.rows；弹窗里的单件走详情端点）——
    //   不再拉全仓 limit=1000（超 1000 件时勾选靠后的件会取不到）。
    const byId = new Map((S.rows || []).map(a => [Number(a.id), a]));
    const rows = [];
    const bad = [];   // 2026-12-29（走查 H-04 加固）：取不到 / 信息不完整的行记下，不再静默跳过或画空标签
    for (const id of ids) {
      let a = byId.get(Number(id)) || null;
      if (!a) {
        try {
          // 2026-12-28（走查 H-04）：详情端点回 `{asset, docs, ...}` 包裹，必须解包成扁平行；
          // 此前直接 push 包裹 ⇒ asset_code/material_name/label_status 全 undefined（空白标签 + UNDEFINED 条码）。
          const d = await api('/warehouse/assets/' + id);
          const raw = (d && d.asset) || d;
          if (raw && typeof raw === 'object') a = raw;
        } catch (e) { /* 记入 bad，下方统一提示，不再静默吞掉 */ }
      }
      // 缺 id 或缺 asset_code（结构异常/数据损坏）⇒ 不渲染这张，否则又会画出空白标签
      if (!a || !a.id || !String(a.asset_code || '').trim()) { bad.push('#' + id); continue; }
      rows.push(a);
    }
    if (!rows.length) {
      return toast('取不到实物数据' + (bad.length ? '：' + bad.join('、') : '') + '，未生成标签');
    }
    if (bad.length) {
      toast('以下实物码取不到或信息不完整，未生成对应标签：' + bad.join('、'), false);
    }
    if (!skipAsk) {
      const labelErrs = [];   // F4-10：首次打印的状态更新失败不得静默（此前 .catch(()=>null) 吞掉）
      for (const a of rows) {
        // 判据用镜像常量而不是 "pending" 字面量：标签状态族有 3 个值，散写必然漂
        if (a.label_status === global.STATUS.LABEL.PENDING) {
          // 首次打印（2026-12-28 走查 L-07）：走独立首打端点 —— 只推标签状态，
          // 不写补打记录、不计补打次数（补打留痕只用于异常高频审计）。
          try {
            await api('/warehouse/assets/' + a.id + '/label-first-print', {
              method: 'POST',
            });
          } catch (e) {
            labelErrs.push(a.asset_code + '：' + ((e && e.message) || '状态更新失败'));
          }
        }
      }
      if (labelErrs.length) {
        toast('部分标签状态未更新（不影响预览/打印，可稍后补打）：' + labelErrs.join('；'), false);
      }
    }
    $('#printArea').innerHTML =
      '<div class="al-grid">' + rows.map(a =>
        '<div class="al-cell">' +
          '<div class="al-code">' + esc(a.asset_code) + '</div>' +
          _code39Bars(a.asset_code) +
          '<div class="al-name">' + esc(a.material_name || '') + '</div>' +
        '</div>').join('') + '</div>';
    $('#printModal').classList.add('show');
    // 🔴 2026-12-10（使用者实测：点「打标签/补打」后浏览器自己弹出打印框，取消后整页卡死只能刷新）：
    //   这里是**全站唯一**用 `setTimeout` 异步替用户按「打印」的地方 —— 两个后果：
    //     ① 预览刚弹出 `350ms` 就被系统打印框盖住，用户没机会核对；
    //     ② `window.print()` 不在用户手势里，Chrome 在部分打印驱动下返回时会与合成器/弹窗状态打架，
    //        表现就是取消打印后遮罩层留屏、页面点不动（"卡死"）。
    //   ⇒ 改为**只出预览**，打印一律由用户在预览里点「打印」（`data-act="window.print"`，真手势），
    //     并在 `print.js` 注册 `afterprint` 兜底收掉浮层。
    await loadAssets();   // 首次打印会把 pending→printed，状态列立刻刷新（原来只有批量才刷）
    // 补打链路（skipAsk=true）已经在 `reprintAsset` 里报过「码不变」，这里不再覆盖那条 toast
    if (!skipAsk && rows.length) toast('已生成 ' + rows.length + ' 张标签预览：核对无误后点「打印」', true);
  }

  // F4-08：登出复位（auth.logout 调用）—— 清筛选/列表与候选缓存。
  global.AssetReset = function () {
    S.q = ''; S.mat = ''; S.wh = ''; S.st = '';
    S.rows = []; S.mats = null; S.whs = null; S.busy = false;
  };

  global.Asset = {
    render, loadAssets, toggleAll, onQueryKey, clearFilters,
    openAsset, printAssetLabels, reprintAsset, printSegments,
    openOwnership, previewOwnership, submitOwnership,
  };
})(window);
