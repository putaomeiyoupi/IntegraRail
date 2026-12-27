// library_arch.js —— 资料库「归档管理」页（D-17 阶段2，2026-09-06）
//
// 背景：合同业务附件（物资 / 供货到货 / 采购到货）上传即自动挂「业务附件」来源标签
// 进入资料库（见 app/archive_tags.py 与 app/routers/attachments.py）。本页是对这些
// 已归档业务附件的统一管理面：
//   - 数据源 GET /attachments/archive（双重校验：业务侧可读 AND 标签级 ACL，后端已过滤）
//   - 行级「改标签」= 整体替换（清空全部标签 = 从资料库摘除，业务侧文件不受影响）
//   - 批量「移出归档」= 对所选行清空全部标签（同一语义）
//   - 页面门槛 library:write（renderArch 与 library.js 双重把关）
// 资料库内文件的「打标签」规则与上传页同口径：同链只保最深一层；互斥树内单选；
// 跨树可多选；折叠偏好与标签管理/浏览/上传页共用（Library.foldMap/setCollapsed）。
// 依赖：common/http.js（global.$ / esc / api / up / toast / openModal / closeModal /
//   confirmDialog）、auth.js（hasPerm）、library.js（Library 折叠共享）。
(function (global) {
  'use strict';

  let $ = global.$;
  let esc = global.esc;
  let api = global.api;
  let apiAll = global.apiAll;
  let Pager = global.Pager;

  // F6-05：对齐后端 archive_tags.SOURCE_LABEL_BY_OWNER（8 类）—— 此前缺 3 类显示英文枚举
  let OWNER_LABEL = {
    material: "物资附件",
    asset: "资产交付佐证",
    supply_shipment: "供货到货",
    purchase_arrival: "采购到货",
    supply_transfer: "供货移交",
    purchase_signoff: "采购签收",
    commissioning_record: "调试记录",
    commissioning_guide: "调试指南",
  };
  // 树渲染用（每 render 拉一次全量标签树，供名称/path 展示与编辑勾选）
  let S = {
    host: null,
    tags: [], byId: {}, children: {}, roots: [],
    list: [],        // archive 全量行
    kw: "",          // 文件名搜索
    owner: "all",    // 来源筛选
    pick: new Set(), // 批量选中（附件 id）
    // 分页（2026-10-27）：内存分页（_reload 用 apiAll 拉全），每页条数按列表记忆
    page: 1,
    pageSize: (global.Pager ? global.Pager.size("lib_arch", 50) : 50),
    // —— 改标签弹窗草稿态 ——
    mAtt: null,      // 当前编辑的附件
    mIds: new Set(), // 草稿标签集（提交前）
    mQ: "",          // 弹窗内树搜索
    err: "",         // D9：归档列表加载失败原因（失败态不冒充空集）
  };

  // ---------------------------------------------------------- 工具
  function _idx() {
    // ⚠️ D24b：索引构建收敛到 `TagRules.build`。
    //    ⭐ 与本页旧实现的**关键差别**：旧版只建 `byId`/`children`/`roots`，
    //    缺 `ancOf`/`rootOf` ⇒ 弹窗只能每次现场重建（见下方已删除的 `_mHitDescendants`）。
    let ix = global.TagRules.build(S.tags);
    S.byId = ix.byId; S.children = ix.children; S.roots = ix.roots;
    S.rootOf = ix.rootOf; S.rootExcl = ix.rootExcl; S.ancOf = ix.ancOf;
  }
  function _name(id) { return global.TagRules.name(S, id); }
  function _pathName(id) {
    return global.TagRules.pathName(S, id);
  }
  function _extOf(name) { let m = /(\.[A-Za-z0-9]+)$/.exec(name || ""); return m ? m[1].toLowerCase() : ""; }
  function _fmtSize(n) {
    if (n == null) return "";
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }
  function _fmtDT(s) { return global.fmtDt(s); }
  function _tile(att) {
    let ext = _extOf(att.original_name || att.storage_key).slice(1) || "file";
    return `<span class="pill u-bgii u-cb">${esc(ext.slice(0, 4).toUpperCase())}</span>`;
  }
  function _srcTags(att) {
    return (att.tags || []).map(function (tid) {
      return `<span class="libtag-flag u-bgii u-cb u-bci"
        title="${esc(_pathName(tid))}">${esc(_name(tid))}</span>`;
    }).join("");
  }
  function _foldMap() { return (global.Library && global.Library.foldMap) ? global.Library.foldMap() : {}; }
  function _setCollapsed(tid, v) { if (global.Library && global.Library.setCollapsed) global.Library.setCollapsed(tid, v); }

  // ---------------------------------------------------------- 主渲染
  async function renderArch(container) {
    S.host = container;
    if (!global.hasPerm("library:write")) {
      container.innerHTML = `<div class="muted u-p24">无权限管理归档（需要 library:write）</div>`;
      return;
    }
    try { S.tags = (await api("/library-tags")) || []; } catch (e) { S.tags = []; }
    _idx();
    container.innerHTML = shellHtml();
    await _reload();
    _redraw();
  }

  function shellHtml() {
    return `
      <div class="st-013">
        <div class="d-flex u-g8 u-aic u-fww u-mb10">
          <b class="u-fs14">业务附件归档（<span id="arch_cnt">0</span>）</b>
          <span class="muted u-fs12">物资/供货到货/采购到货/供货移交/采购签收上传的附件已自动纳入资料库；在此统一改标签或移出归档。</span>
          <span class="fx1"></span>
          <select id="arch_owner" class="libtag-q u-wauto" data-act="LibraryArch.setOwner" data-ev="change" data-args="[&quot;$value&quot;]">
            <option value="all">全部来源</option>
            <option value="material">物资附件</option>
            <option value="asset">资产交付佐证</option>
            <option value="supply_shipment">供货到货</option>
            <option value="purchase_arrival">采购到货</option>
            <option value="supply_transfer">供货移交</option>
            <option value="purchase_signoff">采购签收</option>
            <option value="commissioning_record">调试记录</option>
            <option value="commissioning_guide">调试指南</option>
          </select>
          <input type="search" id="arch_kw" class="libtag-q u-w220" placeholder="标题 / 文件名 / 内容…"
            value="${esc(S.kw)}" data-act="LibraryArch.setKw" data-ev="input" data-args="[&quot;$value&quot;]">
          <span class="muted u-fs11 u-ellip u-mw200" title="匹配资料标题、原始文件名或文档内容（文本/PDF/Office）；来源下拉为本地过滤">🔍 全文搜索</span>
          <button class="ghost sm" data-act="LibraryArch.refresh">刷新</button>
          <button class="ghost sm" data-act="LibraryArch.goUp" title="到「文件上传」上传资料库文件">去上传资料</button>
        </div>
        <div id="arch_hint" class="muted u-fs12 u-lh17 u-mb8"></div>
        <div id="arch_head" class="d-flex u-g8 u-aic u-mb6">
          <label class="u-df u-g6 u-aic u-fs13 u-cp u-fw400">
            <input type="checkbox" id="arch_selall" data-act="LibraryArch.pickAll" data-ev="change" data-args="[&quot;$checked&quot;]" class="u-wauto">
            全选当前筛选
          </label>
          <span class="muted u-fs12">勾选后可用上方工具条批量操作</span>
        </div>
        <div id="arch_bulk" class="d-flex u-g8 u-aic u-fww u-mb8 u-dn">
          <span id="arch_bulkcnt" class="muted u-fs12"></span>
          <button class="ghost sm u-cbad" data-act="LibraryArch.bulkClear">批量移出归档（清空所选标签）</button>
          <button class="ghost sm" data-act="LibraryArch.pickAll" data-args="[false]">取消全选</button>
        </div>
        <div id="arch_list" class="muted u-fs13"></div>
        <div id="arch_pager"></div>
        <div class="muted st-003">
          说明：业务附件在业务模块删除后随之移出资料库；此处「改标签/移出归档」只影响资料库可见性，不删除业务文件。
          移出归档（清空标签）后仍可在原业务模块附件中看到该文件。
        </div>
      </div>`;
  }

  let _archSeq = 0;   // F6-09：归档列表请求序号（旧关键字/旧刷新响应不得覆盖新结果）

  async function _reload() {
    const my = ++_archSeq;
    const kw = (S.kw || "").trim();
    try {
      // D-18：服务端 q 搜索（匹配 title / original_name；空关键字=全量）
      let qs = kw ? "?q=" + encodeURIComponent(kw) : "";
      // ⚠️ 必须 apiAll（按 offset 循环拉全）：/attachments/archive 默认 limit=200，
      //    单页拉取会让第 201 条之后的归档**静默消失**（2026-10-27 审计）。
      //    列表侧由 Pager 做内存分页，二者配合才能既看得到全部、又不用一次渲染几千行。
      let rows = (await apiAll("/attachments/archive" + qs)) || [];
      if (my !== _archSeq || (S.kw || "").trim() !== kw) return;   // 已被更新请求取代
      S.list = Array.isArray(rows) ? rows : [];
      S.err = "";
    } catch (e) {
      if (my !== _archSeq || (S.kw || "").trim() !== kw) return;
      S.list = [];
      S.err = "加载归档列表失败：" + ((e && e.message) || e);
      global.toast(S.err);
    }
  }

  function _visible() {
    // kw 非空时服务端 /attachments/archive?q= 已按 title/original_name/content_text 全字段过滤，
    // 本地只按来源 owner 二次筛选（不再按文件名过滤——否则会误杀「仅内容命中」的文件，D-18 回归）。
    return S.list.filter(function (a) {
      if (S.owner !== "all" && a.owner_type !== S.owner) return false;
      return true;
    });
  }

  function _redraw() {
    let cnt = $("#arch_cnt"); if (cnt) cnt.textContent = S.list.length;
    let rows = _visible();
    let hint = $("#arch_hint");
    const BIZ_TAG_ACL_HINT = "仅展示你同时具备业务查看权限（物资/供货合同/采购等）的归档附件；无业务查看权限的文件不会显示。";
    if (hint) {
      hint.innerHTML = S.err
        ? `<span class="u-cbad">${esc(S.err)}</span>`
        : (S.list.length
          ? `已归档 <b>${S.list.length}</b> 个业务附件；来源/名称已筛选后显示 ${rows.length} 个。
             勾选行后可「批量移出归档」。每行「改标签」支持整体替换（含清空）。<br>${BIZ_TAG_ACL_HINT}`
          : `暂无已归档业务附件（${BIZ_TAG_ACL_HINT}）—— 物资库、供货到货、采购到货上传附件后会自动归档于此；未打标的业务附件不会出现在资料库。`);
    }
    let bulk = $("#arch_bulk");
    if (bulk) bulk.style.display = S.pick.size ? "flex" : "none";
    let bc = $("#arch_bulkcnt");
    if (bc) bc.textContent = `已选 ${S.pick.size} 个`;
    // 全选框（表头）
    let selall = $("#arch_selall");
    if (selall) {
      selall.checked = rows.length > 0 && rows.every(function (a) { return S.pick.has(a.id); });
      selall.indeterminate = !selall.checked && rows.some(function (a) { return S.pick.has(a.id); });
    }
    let el = $("#arch_list"); if (!el) return;
    if (!S.list.length) {
      el.innerHTML = S.err
        ? `<div class="card lb-empty err">${esc(S.err)}</div>`
        : `<div class="card lb-empty">暂无已归档业务附件。<br><span class="muted u-fs12">${BIZ_TAG_ACL_HINT}</span></div>`;
      _renderPager(0);
      return;
    }
    if (!rows.length) {
      el.innerHTML = `<div class="card lb-empty">无匹配当前来源/关键字的归档附件。</div>`;
      _renderPager(0);
      return;
    }
    // 内存分页：先夹页码再切片，避免筛选后停在已不存在的页
    if (Pager) S.page = Pager.clampPage(S.page, rows.length, S.pageSize);
    let pageRows = Pager ? Pager.slice(rows, S.page, S.pageSize) : rows;
    el.innerHTML = pageRows.map(function (a) {
      let biz = OWNER_LABEL[a.owner_type] ? OWNER_LABEL[a.owner_type] : a.owner_type;
      let tags = _srcTags(a) || `<span class="muted u-fs11">未打标</span>`;
      let u = global.up(a.url || "");
      return `<div class="lib-b-row lx-file-row">
        <input type="checkbox" class="arch-ck u-wauto" name="arch_file" data-aid="${a.id}" ${S.pick.has(a.id) ? "checked" : ""}
          ${a.can_edit === false ? 'disabled title="缺少该附件所属业务的写权限，只能查看"' : ''}
          data-act="LibraryArch.pickOne" data-ev="change" data-args="${escA(JSON.stringify([(a.id), '$checked']))}">
        ${_tile(a)}
        <span class="u-flex1 u-minw0">
          <span class="u-ellip13b"
            title="${esc(a.original_name || a.storage_key)}">${esc(a.original_name || a.storage_key)}</span>
          <span class="muted u-fs12">${global.degradedBadge(a)}来源 ${esc(biz)}（${esc(a.owner_type)}#${a.owner_id}） · ${_fmtSize(a.size)} · ${_fmtDT(a.created_at)}${a.creator ? " · 上传人 " + esc(a.creator) : ""}</span>
        </span>
        <span class="u-df u-g4 u-fww u-jcfe u-mw42">${tags}</span>
        <a class="ghost sm" href="${esc(u)}" target="_blank" rel="noopener" title="浏览器新标签打开">打开</a>
        <a class="ghost sm" href="${esc(u)}" download="${esc(a.original_name || "")}" title="下载">下载</a>
        ${a.can_edit === false
          ? '<span class="muted u-fs11" title="缺少该附件所属业务的写权限，只能查看">只读</span>'
          : '<button class="ghost sm" data-act="LibraryArch.editTags" data-args="' + escA(JSON.stringify([(a.id)])) + '">改标签</button>'}
      </div>`;
    }).join("");
    _renderPager(rows.length);
  }

  /** 渲染分页条。控件只装在 #arch_pager：列表重绘不会把它冲掉（见 pager.js 顶部约束） */
  function _renderPager(total) {
    let box = $("#arch_pager");
    if (!box || !Pager) return;
    Pager.render(box, {
      page: S.page,
      pageSize: S.pageSize,
      total: total,
      storageKey: "lib_arch",
      onChange: function (v) {
        S.page = v.page;
        S.pageSize = v.pageSize;
        _redraw();
      },
    });
  }

  function setOwner(v) { S.owner = v || "all"; S.page = 1; _redraw(); }
  // D-18：关键字搜索 = 服务端 q（title/original_name/content_text）→ 防抖后整表重查。
  // 无本地即时过滤（本地按文件名过滤会误杀「仅正文命中」的归档行）。
  let _kwTimer = null;
  function setKw(v) {
    S.kw = (v || "");
    if (_kwTimer) clearTimeout(_kwTimer);
    _kwTimer = setTimeout(function () { _kwTimer = null; S.page = 1; _reload().then(_redraw); }, 120);
  }
  async function refresh() {
    try { S.tags = (await api("/library-tags")) || []; } catch (e) { S.tags = []; }
    _idx();
    S.pick = new Set();
    S.page = 1;
    await _reload();
    _redraw();
  }
  function goUp() { if (global.Library) global.Library.setTab("up"); }

  // ---------------------------------------------------------- 批量
  function pickOne(id, checked) {
    const row = S.list.find(function (x) { return x.id === id; });
    if (checked && row && row.can_edit === false) { global.toast("该附件缺少所属业务的写权限，只能查看", false); _redraw(); return; }
    if (checked) S.pick.add(id); else S.pick.delete(id);
    _redraw();
  }
  function pickAll(checked) {
    let rows = _visible().filter(function (a) { return a.can_edit !== false; });   // F6-07：只选可编辑行
    S.pick = new Set();
    if (checked) rows.forEach(function (a) { S.pick.add(a.id); });
    _redraw();
  }
  async function bulkClear() {
    if (!S.pick.size) return;
    let names = S.list.filter(function (a) { return S.pick.has(a.id) && a.can_edit !== false; });   // F6-07：跳过只读行
    if (!names.length) { global.toast("选中的附件都无编辑权限（缺少所属业务的写权限）", false); return; }
    let ok = await global.confirmDialog(
      `将 ${names.length} 个业务附件清空全部标签并移出资料库归档？业务侧文件不受影响（仍可在原业务模块附件中查看）。`);
    if (!ok) return;
    let done = 0, failed = 0;
    const errs = [];   // F6-07：失败原因必须可见（此前 catch 只 failed++，文案指向不存在的日志）
    for (let a of names) {
      try {
        await api(`/attachments/${a.id}`, { method: "PATCH", body: JSON.stringify({ tags: [] }) });
        done++;
      } catch (e) {
        failed++;
        const reason = (e && e.message) || "失败";
        console.warn("[LibraryArch] 移出归档失败", a.id, reason);
        errs.push((a.original_name || ("#" + a.id)) + "：" + reason);
      }
    }
    if (failed) {
      global.toast(`完成：移出 ${done} 个 / 失败 ${failed} 个。失败原因：${errs.slice(0, 3).join("；")}${errs.length > 3 ? " 等" : ""}`, false);
    } else {
      global.toast(`已移出归档 ${done} 个`, true);
    }
    S.pick = new Set();
    await _reload();
    _redraw();
  }

  // ---------------------------------------------------------- 行级改标签（整体替换弹窗）
  async function editTags(id) {
    let att = S.list.find(function (x) { return x.id === id; });
    if (!att) return;
    if (att.can_edit === false) {
      global.toast("缺少该附件所属业务的写权限，不能改标签（后端会拒绝）", false);
      return;
    }
    S.mAtt = att;
    S.mIds = new Set(att.tags || []);
    S.mQ = "";
    let biz = OWNER_LABEL[att.owner_type] || att.owner_type;
    global.openModal(`
      <div class="sec-title">设置归档标签（整体替换）</div>
      <div class="muted st-006">
        文件：${esc(att.original_name || att.storage_key)}（来源 ${esc(biz)}）
        <br>规则与上传一致：同链只保<b>最深一层</b>；互斥（单选）树内只选其一；可跨多棵树组合。
        <br><b>全部取消勾选后保存 = 移出归档</b>（清空标签；业务侧文件不受影响）。
      </div>
      <div class="d-flex u-g8 u-aic u-mb6">
        <input type="search" id="arch_mq" class="libtag-q" placeholder="搜索标签…"
          data-act="LibraryArch.mQ" data-ev="input" data-args="[&quot;$value&quot;]">
        <span class="fx1"></span>
        <button class="ghost sm" data-act="LibraryArch.mClearAll" title="清空全部勾选（=移出归档）">清空</button>
      </div>
      <div id="arch_mtree" class="u-mh340 u-oa u-bn u-r8 u-p8"></div>
      <div id="arch_mchips" class="d-flex u-g4 u-fww u-mt8 u-aic"></div>
      <div class="d-flex u-g10 u-mt12">
        <button class="sm primary" data-act="LibraryArch.mSave">保存</button>
        <button class="ghost sm" data-act="closeModal">取消</button>
      </div>
      <div id="arch_merr" class="err"></div>`);
    _drawModalTree();
    _drawModalChips();
  }

  function _mVisibleRows() {
    let cm = _foldMap();
    let q = (S.mQ || "").trim().toLowerCase();
    if (q) {
      let subHit = {};
      let mark = function (t) {
        let r = (t.name || "").toLowerCase().indexOf(q) >= 0;
        (S.children[t.id] || []).forEach(function (c) { if (mark(c)) r = true; });
        subHit[t.id] = r; return r;
      };
      S.roots.forEach(mark);
      let out = [];
      let walkQ = function (list) {
        list.forEach(function (t) {
          if (!subHit[t.id]) return;
          out.push(t);
          let k = S.children[t.id]; if (k && k.length) walkQ(k);
        });
      };
      walkQ(S.roots);
      return out;
    }
    let out = [];
    let walk = function (list) {
      list.forEach(function (t) {
        out.push(t);
        let k = S.children[t.id];
        if (k && k.length && !cm[t.id]) walk(k);
      });
    };
    walk(S.roots);
    return out;
  }

  function _drawModalTree() {
    let tree = $("#arch_mtree"); if (!tree) return;
    if (!S.tags.length) { tree.innerHTML = `<div class="muted u-p10">暂无标签树，先到「标签管理」建树。</div>`; return; }
    let cm = _foldMap();
    let q = (S.mQ || "").trim();
    let rows = _mVisibleRows();
    if (!rows.length) {
      window.Tree.rowsInto(tree, q ? `<div class="muted u-p10">无匹配「${esc(q)}」的标签。</div>` : `<div class="muted u-p10">（全部子树已折叠）</div>`);
      return;
    }
    window.Tree.rowsInto(tree, rows.map(function (t) {
      let hasKids = (t.child_count || 0) > 0;
      let folded = !q && hasKids && !!cm[t.id];
      let isRoot = t.parent_id == null;
      let excl = isRoot && t.exclusive;
      // F6-07：无该标签子树写授权的节点置灰禁选（否则勾了保存才 403）
      let ro = (t.can_write === false);
      let flag = excl ? `<span class="libtag-flag excl">单选</span>` : "";
      // 三角已收敛到 Tree.tri（A 方案第二批 2026-09-10）；搜索态/叶子返回同宽占位 span。
      let triSlot = window.Tree.tri(folded, hasKids && !q, 'LibraryArch.mFold', [t.id], `${folded ? "展开" : "折叠"}子标签`);
      return `<div class="libtag-row${ro ? ' u-op55' : ''}" data-lvl="${t.level}">
        ${triSlot}<label class="libtag-pick" title="${ro ? '无该标签子树的写授权（只读），不能选择' : '点击文字或复选框均可勾选/取消'}"><input type="checkbox" class="libtag-ck u-wauto" name="lib_tag" data-tid="${t.id}" ${S.mIds.has(t.id) ? "checked" : ""} ${ro ? 'disabled' : ''}
          data-act="LibraryArch.mToggle" data-ev="change" data-args="${escA(JSON.stringify([(t.id), '$checked']))}">
        ${window.Tree.dotBare(hasKids)}
        <span class="libtag-name-txt u-ellip"
          title="${esc(_pathName(t.id))}">${esc(t.name)}<span class="muted u-fs11">(${t.file_count}文件)</span></span>${flag}</label>
      </div>`;
    }).join(""));
  }

  function _drawModalChips() {
    let el = $("#arch_mchips"); if (!el) return;
    if (!S.mIds.size) {
      el.innerHTML = `<span class="muted u-fs12">未勾选任何标签 —— 保存后将从资料库移出该文件（业务侧保留）。</span>`;
      return;
    }
    // ⚠️ `S.mIds` 是 **Set**：`Set.prototype` 上没有 `toSorted()`，直接调用会 TypeError。
    //    `[...set].sort()` 里的展开是**必需的数组转换**，不是可省的冗余拷贝
    //    （2026-11-21 复查已核：静态扫描会把这里误报成「复制后再排序」）。
    el.innerHTML = [...S.mIds].sort(function (a, b) { return a - b; }).map(function (tid) {
      return `<span class="chip u-cp" title="${esc(_pathName(tid))}"
        data-act="LibraryArch.mRemove" data-args="${escA(JSON.stringify([(tid)]))}">${esc(_name(tid))} ✕</span>`;
    }).join("");
  }

  /* ⚠️ D24b（2026-09-21）：`_mHitDescendants()` **已删除**，不要再加回来。
     它存在的唯一原因是本页 `_idx()` 当时只建了 byId/children/roots（缺 ancOf/rootOf），
     弹窗只能每次调用时现场重建祖先集 —— 属「索引不完整逼出的第二份实现」。
     现在索引由 `TagRules.build` 统一提供，规则由 `TagRules.apply` 统一处理。 */

  function mToggle(tid, checked) {
    // ⚠️ D24b：规则收敛到 `TagRules.apply`；就地更新 `S.mIds`（保持 Set 对象身份）。
    //    ⚠️ 错误提示的清理时机必须与旧实现一致：**取消勾选时不清错误行**（只有勾选成功才清）。
    const tgMeta = (S.tags || []).find(function (x) { return x.id === tid; });
    if (checked && tgMeta && tgMeta.can_write === false) {
      _mErr("无该标签子树的写授权，不能选择只读标签；请让管理员在「资料库权限管理」中开通");
      _drawModalTree();
      return;
    }
    let r = global.TagRules.apply(S, [...S.mIds], tid, checked);
    if (r.rejected != null) {
      // F6-12：_mErr 是 textContent 写入（不转义）—— 传原文，此前传 esc() 会让 & 显示成 &amp;
      _mErr("「" + _name(r.rejected) + "」是其子孙标签且已勾选（下级隐含上级）。取消子标签后再勾本节点。");
      _drawModalTree();
      return;
    }
    S.mIds.clear();
    r.ids.forEach(function (x) { S.mIds.add(x); });
    if (checked) _mErr("");
    _afterMChange();
  }
  function mRemove(tid) { S.mIds.delete(tid); _afterMChange(); }
  function mClearAll() { S.mIds.clear(); _mErr(""); _drawModalTree(); _drawModalChips(); }
  function mFold(tid) {
    let cm = _foldMap();
    _setCollapsed(tid, !cm[tid]);
    _drawModalTree();
  }
  function mQ(v) { S.mQ = (v || ""); _drawModalTree(); }
  function _afterMChange() { _drawModalTree(); _drawModalChips(); }
  function _mErr(msg) {
    let el = $("#arch_merr");
    if (el) { el.textContent = msg || ""; el.style.display = msg ? "block" : "none"; }
  }
  async function mSave() {
    if (!S.mAtt) return;
    if (S.mAtt.can_edit === false) { _mErr("缺少该附件所属业务的写权限，不能保存标签（后端会拒绝）"); return; }   // F6-07
    // 同上方：`S.mIds` 是 Set，`[...]` 是必需的转换。
    let ids = [...S.mIds].sort(function (a, b) { return a - b; });
    try {
      await api(`/attachments/${S.mAtt.id}`, { method: "PATCH", body: JSON.stringify({ tags: ids }) });
      global.closeModal();
      global.toast(ids.length ? "归档标签已保存" : "已移出归档（业务侧文件保留）", true);
      S.mAtt = null; S.mIds = new Set();
      await _reload();
      _redraw();
    } catch (e) { _mErr((e && e.message) || e); }
  }

  // ---------------------------------------------------------- 登出清理（auth.js logout 调用；本页为无状态渲染）
  function reset() {
    S.host = null; S.tags = []; S.list = [];
    S.kw = ""; S.owner = "all"; S.pick = new Set();
    if (_kwTimer) { clearTimeout(_kwTimer); _kwTimer = null; }  // 撤销挂起的搜索重查
    S.mAtt = null; S.mIds = new Set(); S.mQ = "";
  }

  global.LibraryArch = {
    renderArch,
    setOwner, setKw, refresh, goUp,
    pickOne, pickAll, bulkClear,
    editTags, mToggle, mRemove, mClearAll, mFold, mQ, mSave,
    reset,
  };
})(window);
