// library_browse.js —— 资料库「文件浏览」两栏页（D-12）
// 依赖 library.js（window.Library：共享折叠态 foldMap/setCollapsed/foldAll）、
// common/http.js（window.$ / window.esc / window.api / window.up / window.toast / window.confirmDialog）。
// 交互口径与上传页（library_upload.js）一致：跨树多选「且」；父节点勾选=含其全部子孙；
// 同链保最深（勾祖先含子时提示拒绝 / 勾更深子标签自动退掉祖先）；互斥（单选）树内仅其一。

/* 文件类型图标色板（2026-09-07 收编为主题变量；2026-09-24 `R-0043` 第五步第十批**搬进 CSS**）。
   原先这里是 `ICON_BG` / `ICON_FG` 两张 JS 表，`_tile()` 拼成内联样式属性 ⇒ 严格 CSP 下色块全白。
   现在行上只留 `data-k="<类型>"`，配色真源 = `frontend/index.css` 的 `.lib-b-tile[data-k="…"]`
   （取值闭集，8 个：img / pdf / doc / xls / ppt / txt / zip / other）。 */
(function (global) {
  'use strict';

  let esc = global.esc, $ = global.$;

  let IMG_EXT = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp"]);
  let OFFICE_EXT = new Set(["doc", "docx", "xls", "xlsx", "ppt", "pptx"]);
  let TXT_EXT = new Set(["txt"]);
  let PDF_EXT = new Set(["pdf"]);
  let PREVIEW_TXT_MAX = 512 * 1024;   // txt 页内预览上限；超出仅提示下载

  // 状态（页面级；登出经 reset() 清空，防跨账号残留）
  let S = {
    tags: [], byId: {}, children: {}, roots: [], rootOf: {}, rootExcl: {}, ancOf: {},
    sel: new Set(),          // 已勾选标签 id（空=全部文件）
    q: "",                   // 左树搜索词
    kw: "",                  // 右列表文件名搜索词
    list: [],                // 当前筛选结果（AttachmentRead）
    // 分页（2026-10-27）：客户端分页（_reload 用 apiAll 拉全）；筛选/搜索变化回第 1 页
    page: 1,
    ps: (global.Pager ? global.Pager.size("library_browse", 50) : 50),
    listBy: {},              // id -> att（行点击/抽屉用）
    cur: null,               // 预览中的附件
    chunks: [],              // 预览中附件的清洗块（含 bbox；F5b）
    host: null,
  };
  let LIST_EL = "lib_b_list", TREE_EL = "lib_b_tree", KW_EL = "lib_b_kw";

  // ---------------------------------------------------------- 树索引/工具
  function _idx() {
    // ⚠️ D24b：索引构建收敛到 `TagRules.build`（字段名逐字保持，其余代码零改动）
    let ix = global.TagRules.build(S.tags);
    S.byId = ix.byId; S.children = ix.children; S.roots = ix.roots;
    S.rootOf = ix.rootOf; S.rootExcl = ix.rootExcl; S.ancOf = ix.ancOf;
  }
  function _name(id) { return global.TagRules.name(S, id); }
  /** 全路径名（根→叶，/ 连接），chips/工具提示用。 */
  function _pathName(id) {
    return global.TagRules.pathName(S, id);
  }
  function _foldMap() { return (global.Library && global.Library.foldMap) ? global.Library.foldMap() : {}; }
  function _setCollapsed(tid, v) { if (global.Library && global.Library.setCollapsed) global.Library.setCollapsed(tid, v); }

  function _extOf(name) { let m = /(\.[A-Za-z0-9]+)$/.exec(name || ""); return m ? m[1].toLowerCase() : ""; }
  function _fmtSize(n) {
    if (n == null) return "";
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }
  function _fmtDT(s) { return global.fmtDt(s); }
  /** 扩展名 → 色板键（**闭集**，与 `index.css` 的 `.lib-b-tile[data-k=…]` 一一对应）。
   *  原先是 `ICON_BG/ICON_FG` 两张表逐分支取色 ⇒ 改成只算一个键，配色归 CSS。 */
  function _tileKey(ext) {
    if (IMG_EXT.has(ext)) return "img";
    if (PDF_EXT.has(ext)) return "pdf";
    if (ext === "doc" || ext === "docx") return "doc";
    if (ext === "xls" || ext === "xlsx") return "xls";
    if (ext === "ppt" || ext === "pptx") return "ppt";
    if (TXT_EXT.has(ext)) return "txt";
    if (ext === "zip" || ext === "rar" || ext === "7z") return "zip";
    return "other";
  }
  /** 类型图标（色块 + 大写扩展名短标）。 */
  function _tile(att) {
    let ext = _extOf(att.original_name || att.storage_key).slice(1);
    let label = (ext || "file").toUpperCase().slice(0, 4);
    return `<span class="lib-b-tile" data-k="${_tileKey(ext)}">${label}</span>`;
  }
  function _canPreview(att) {
    let ext = _extOf(att.original_name || att.storage_key).slice(1);
    return IMG_EXT.has(ext) || PDF_EXT.has(ext) || TXT_EXT.has(ext);
  }

  // ---------------------------------------------------------- 左树可见行（折叠/搜索/勾选）
  function _visibleRows() {
    return global.TagRules.visibleRows(S, S.q, _foldMap());
  }
  function _hl(name) {
    return global.TagRules.hl(name, S.q, esc);
  }

  // ---------------------------------------------------------- 主渲染
  async function renderBrowse(container) {
    S.host = container;
    // 标签管理页跳转预置的单选（tagSelect）
    if (global._libBrowseSel && global._libBrowseSel.size) {
      S.sel = global._libBrowseSel; global._libBrowseSel = null;
      // F6-08：`_ensureVisible` 依赖 `S.byId`（由下面的 `_idx()` 建好）⇒ 展开动作移到 _idx() 之后
    }
    if (!global.hasPerm("library:read")) {
      // R-0138 ①：可见提示要把"缺什么 + 找谁"说清（旧文案只说「无权限」，不知下一步该做什么）
      container.innerHTML = `<div class="muted u-p24">缺少查看资料库的权限，因此看不到文件。请联系管理员为你的账号开通后再试。</div>`;
      return;
    }
    try { S.tags = (await global.api("/library-tags")) || []; }
    catch (e) { S.tags = []; }
    _idx();
    if (S.sel && S.sel.size) S.sel.forEach(_ensureVisible);
    container.innerHTML = shellHtml();
    await _reload();
    _redrawAll();
  }

  function shellHtml() {
    return `
      <div class="d-flex u-g12 u-aifs u-mt4">
        <div class="lb-col-tree">
          <div class="d-flex u-g8 u-aic u-mb8 u-fww">
            <b class="u-fs14">标签筛选</b>
            <span id="lib_b_seln" class="muted u-fs12"></span>
            <span class="fx1"></span>
            <button class="ghost sm" data-act="LibraryBrowse.clearSel" title="清空勾选，回到全部文件">清空</button>
          </div>
          <input type="search" id="lib_b_q" class="libtag-q" placeholder="搜索标签…"
            title="只显示名字含关键字的标签及其祖先链" data-act="LibraryBrowse.treeQ" data-ev="input" data-args="[&quot;$value&quot;]">
          <div id="lib_b_tree" class="u-mt6 u-mh600 u-oa"></div>
          <div class="muted u-hint">
            勾选 = 跨树「且」组合（如「标段A + 甲方合同」只显示同时属于两者的文件）。
            <br>勾父节点自动含其全部子标签；同链取最深；单选树一文件只居其一。
          </div>
        </div>
        <div class="u-flex1 u-minw0">
          <div id="lib_b_tool" class="d-flex u-g8 u-aic u-fww u-mb8"></div>
          <div id="lib_b_archhint" class="muted u-fs12 u-mb6">归档业务附件仅显示你同时具备业务查看权限（物资 / 合同 / 采购等）的文件；无业务查看权限的不会显示。</div>
          <div id="lib_b_list" class="muted u-fs13"></div>
          <div id="lib_b_pager"></div>
        </div>
      </div>`;
  }

  function toolHtml() {
    let chips = "";
    S.sel.forEach(function (id) {
      let n = _name(id);
      // R-0368：chip 上的 ✕ =「去掉这个标签筛选」（可随时重选，无数据损失），
      //   刻意与「从资料库删除」的入口区分 —— 后者是不可逆的数据操作，不能长同一个样。
      chips += `<span class="chip u-cp" title="${esc(_pathName(id))}（点击去掉该标签筛选，不会删除任何文件）"
        data-act="LibraryBrowse.toggle" data-args="${escA(JSON.stringify([(id), false]))}">${esc(n)} <span class="lb-chip-x" aria-label="去掉该标签筛选">✕</span></span>`;
    });
    if (!chips) chips = `<span class="chip" title="当前不过滤标签">全部文件</span>`;
    return `
      <b class="u-fs14">文件（<span id="lib_b_cnt">${S.list.length}</span>）</b>
      <span class="u-dif u-g4 u-fww">${chips}</span>
      ${S.sel.size ? `<button class="ghost sm" data-act="LibraryBrowse.clearSel">清除筛选</button>` : ""}
      <span class="fx1"></span>
      <span class="muted u-fs12" title="匹配资料标题、原始文件名或文档内容（文本/PDF/Office）">🔍 全文搜索</span>
      <input type="search" id="${KW_EL}" class="libtag-q u-w220" placeholder="标题 / 文件名 / 内容…"
        value="${esc(S.kw)}" data-act="LibraryBrowse.kw" data-ev="input" data-args="[&quot;$value&quot;]">`;
  }

  // ---------------------------------------------------------- 数据加载
  /** 资料库文件是否业务桶行（owner_type != library/project；D-17 自动归档来源）。
   *  业务行由业务侧负责删除，文件浏览里不提供「从资料库删除」按钮。 */
  function _isBiz(att) {
    let o = att && att.owner_type;
    return o !== "library" && o !== "project";
  }
  /** 业务桶中文标签（与后端 archive_tags 的 SOURCE_LABEL_BY_OWNER 同源；用于行内注释）。 */
  function _ownerLabel(o) {
    return o === "material" ? "物资附件"
      : o === "supply_shipment" ? "供货到货"
      : o === "purchase_arrival" ? "采购到货"
      : o === "supply_transfer" ? "供货移交"
      : o === "purchase_signoff" ? "采购签收" : (o || "");
  }
  // 🔴 审计 P4-4（2026-10-03 修复）：`_reload` 原先**无 in-flight 去重** ⇒ 快速切筛选 /
  //   连点标签时并发多次拉取，**响应乱序到达**时旧结果会覆盖新结果
  //   （表现为「筛了 A 却显示 B」）。同仓 `ingest_status.js::refresh` 早有 `_refreshing`
  //   守卫（2026-09-18 实机 bug 的修法），此处照抄该口径。
  //   ⚠️ **不要用 `S.busy` 当守卫**（`ingest_status.js:388-391` 记着原因：
  //      `submit()` 会先置 `S.busy=true` 再调 reload，拿它当守卫会让提交后的那次刷新
  //      **被自己挡掉** ⇒ 列表不重渲染、勾选残留而 `S.sel` 已清空）。
  let _reloading = false;
  let _reloadPending = false;   // F6-01：在飞期间又来了新筛选/搜索 ⇒ 本次返回后立即补跑

  async function _reload() {
    if (_reloading) { _reloadPending = true; return; }
    _reloading = true;
    try {
      do {
        _reloadPending = false;
        let selArr = [];
        if (S.sel.size) selArr = [...S.sel].sort(function (a, b) { return a - b; });
        let tags = selArr.length ? "&tags=" + selArr.join(",") : "";
        let arcTags = selArr.length ? "?tags=" + selArr.join(",") : "";
        let kw = (S.kw || "").trim();
        let qLib = kw ? "&q=" + encodeURIComponent(kw) : "";
        let qArc = kw ? (arcTags ? "&" : "?") + "q=" + encodeURIComponent(kw) : "";
        let lib = [], arc = [];
        try {
          lib = await global.apiAll(`/attachments?owner_type=library&owner_id=1${tags}${qLib}`) || [];
        } catch (e) {
          lib = [];
          global.toast("加载文件失败：" + ((e && e.message) || e));
        }
        S.arcErr = "";
        try {
          arc = await global.apiAll(`/attachments/archive${arcTags}${qArc}`) || [];
        } catch (e) {
          arc = [];
          S.arcErr = "归档业务附件加载失败：" + ((e && e.message) || e);
        }
        // F6-01：请求期间条件又变了 ⇒ 丢弃本次结果（不写 S.list），立即按最新 S.sel/S.kw 补跑
        if (_reloadPending) continue;
        let seen = {}, merged = [];
        (Array.isArray(lib) ? lib : []).concat(Array.isArray(arc) ? arc : []).forEach(function (a) {
          if (!seen[a.id]) { seen[a.id] = 1; merged.push(a); }
        });
        merged.sort(function (a, b) { return a.id - b.id; });
        S.list = merged;
        S.listBy = {};
        S.list.forEach(function (a) { S.listBy[a.id] = a; });
        if (S.cur && !S.listBy[S.cur.id]) { closePrev(); }
      } while (_reloadPending);
    } finally {
      _reloading = false;
    }
  }

  // ---------------------------------------------------------- 红绘（树 / 工具行 / 列表）
  function _redrawAll() {
    _redrawTree();
    let tool = $("#lib_b_tool");
    if (tool) tool.innerHTML = toolHtml();
    _redrawList();
    let sn = $("#lib_b_seln");
    if (sn) sn.textContent = S.sel.size ? `已选 ${S.sel.size}` : "";
  }
  function _redrawList() {
    let el = $(`#${LIST_EL}`); if (!el) return;
    // kw 非空时服务端 /attachments?q= / /attachments/archive?q= 已按
    // title/original_name/content_text/清洗块 全字段过滤 → 本地不再二次按文件名过滤
    // （否则会误杀「仅正文命中」的文件，D-18 回归：hermes.txt 搜内容词被本地滤掉）。
    let rows = S.list;
    let cnt = $("#lib_b_cnt"); if (cnt) cnt.textContent = S.list.length;
    if (!S.list.length) {
      let arcErrHtml = S.arcErr ? `<div class="err u-mb6">${esc(S.arcErr)}</div>` : "";
      let bizHint = "归档业务附件仅显示你同时具备业务查看权限（物资 / 合同 / 采购等）的文件；无业务权限的归档文件不会显示。";
      el.innerHTML = arcErrHtml + (S.sel.size
        ? `<div class="card lb-empty">
            该筛选条件下暂无文件 —— 试试减少勾选，或先到「文件上传」给文件打上对应标签。
            <div class="muted u-fs12 u-mt6">${bizHint}</div></div>`
        : `<div class="card lb-empty">
            资料库暂无文件 —— 资料库文件请到「文件上传」上传打标；合同业务附件（物资图档 /
            供货到货 / 采购到货）在业务侧上传后会自动纳入资料库并显示于此。
            <div class="muted u-fs12 u-mt6">${bizHint}</div></div>`);
      _renderPager(0);
      return;
    }
    if (!rows.length) {
      el.innerHTML = `<div class="card lb-empty">无匹配「${esc(S.kw)}」的文件。</div>`;
      _renderPager(0);
      return;
    }
    // 分页（2026-10-27）：客户端分页；页码越界夹回末页
    if (global.Pager) S.page = Pager.clampPage(S.page, rows.length, S.ps);
    let pageRows = global.Pager ? Pager.slice(rows, S.page, S.ps) : rows;
    let canWrite = global.hasPerm("library:write");
    el.innerHTML = (S.arcErr ? `<div class="err u-mb6">${esc(S.arcErr)}</div>` : "") + pageRows.map(function (a) {
      let biz = _isBiz(a);
      let tags = (a.tags || []).map(function (tid) {
        return `<span class="libtag-flag u-bgii u-cb u-bci"
          title="${esc(_pathName(tid))}">${esc(_name(tid))}</span>`;
      }).join("");
      let pv = _canPreview(a) ? `<span class="u-cb u-fs12 u-wn">预览 ↗</span>`
        : `<span class="muted u-fs12 u-wn">仅下载</span>`;
      // D-17：业务附件行加来源角标（便于区分「资料库文件」与「合同业务附件自动归档」）
      let bizChip = biz
        ? `<span class="pill u-bgpf u-cp2 u-wn"
             title="合同业务附件（owner=${esc(a.owner_type)}#${a.owner_id}），业务侧上传后自动纳入资料库">归档 · ${esc(_ownerLabel(a.owner_type))}</span>`
        : "";
      // R-0285：同一内容（storage_key）被多处引用时，归档端点已按文件聚合，这里给出引用数并
      // 提供展开入口——否则使用者会以为「一份调试指南挂 3 台设备」是存了 3 份。
      let refChip = (a.ref_count && a.ref_count > 1)
        ? `<span class="pill u-bgpf u-cp2 u-wn" title="同一份文件被 ${a.ref_count} 处引用；物理只存 1 份（内容寻址）"><a
             class="u-cb" data-stop data-act="LibraryBrowse.showRefs" data-args="${escA(JSON.stringify([(a.id)]))}">被 ${a.ref_count} 处引用</a></span>`
        : "";
      return `<div class="lib-b-row lb-file-row" data-act="LibraryBrowse.open" data-args="${escA(JSON.stringify([(a.id)]))}"
       >
        ${_tile(a)}
        <span class="u-flex1 u-minw0">
          <span class="u-ellip13b"
            title="${esc((a.original_name || a.storage_key))}${biz ? "（" + a.owner_type + "#" + a.owner_id + "）" : ""}">${esc(a.title || a.original_name || a.storage_key)}</span>
          <span class="muted u-fs12">${global.degradedBadge(a)}${_fmtSize(a.size)} · ${_fmtDT(a.created_at)}${a.creator ? " · 上传人 " + esc(a.creator) : ""}${bizChip}${refChip}</span>
        </span>
        <span class="lu-tags-right">${tags || `<span class="muted u-fs11">未打标</span>`}</span>
        ${canWrite && !biz ? `<button class="ghost sm u-cbad" title="从资料库删除该文件（不可撤销）"
          data-stop data-act="LibraryBrowse.delAsk" data-args="${escA(JSON.stringify([(a.id)]))}">删除</button>` : ""}
        ${pv}
      </div>`;
    }).join("");
    _renderPager(rows.length);
  }

  /** 渲染文件列表分页条（控件只装在 #lib_b_pager，列表重绘不会把它冲掉） */
  function _renderPager(total) {
    let box = $("#lib_b_pager");
    if (!box || !global.Pager) return;
    Pager.render(box, {
      page: S.page,
      pageSize: S.ps,
      total: total,
      storageKey: "library_browse",
      onChange: function (v) { S.page = v.page; S.ps = v.pageSize; _redrawList(); },
    });
  }

  function _redrawTree() {
    let tree = $(`#${TREE_EL}`); if (!tree) return;
    let q = (S.q || "").trim();
    if (!S.tags.length) {
      window.Tree.rowsInto(tree, `<div class="muted u-p12">暂无标签树，先到「标签管理」建树。</div>`);
      return;
    }
    let rows = _visibleRows();
    if (!rows.length) {
      window.Tree.rowsInto(tree, q ? `<div class="muted u-p12">无匹配「${esc(q)}」的标签；换个关键字或清空搜索。</div>`
        : `<div class="muted u-p12">（当前全部子树已折叠）</div>`);
      return;
    }
    window.Tree.rowsInto(tree, rows.map(function (t) {
      let cm = _foldMap();
      let hasKids = (t.child_count || 0) > 0;
      let folded = !q && hasKids && !!cm[t.id];
      // 三角已收敛到 Tree.tri（A 方案第二批 2026-09-10）；搜索态/叶子返回同宽占位 span。
      let triSlot = window.Tree.tri(folded, hasKids && !q, 'LibraryBrowse.tri', [t.id], `${folded ? "展开" : "折叠"}子标签`);
      let isRoot = t.parent_id == null;
      let excl = isRoot && S.rootExcl[t.id];
      let flag = excl ? `<span class="libtag-flag excl" title="互斥（单选）树：一个文件只能选其一">单选</span>` : "";
      let checked = S.sel.has(t.id);
      let ck = `<input type="checkbox" class="libtag-ck u-wauto" name="lib_tag" data-tid="${t.id}" ${checked ? "checked" : ""}
        data-act="LibraryBrowse.toggle" data-ev="change" data-args="${escA(JSON.stringify([(t.id), '$checked']))}">`;
      return `<div class="libtag-row" data-lvl="${t.level}">
        ${triSlot}<label class="libtag-pick" title="点击文字或复选框均可勾选/取消">${ck}${window.Tree.dotBare(hasKids)}
        <span class="libtag-name-txt u-ellip" title="${esc(_pathName(t.id))}">${_hl(t.name)}
          <span class="muted u-fs11">(${t.file_count}文件)</span></span>${flag}</label></div>`;
    }).join(""));
  }

  // ---------------------------------------------------------- 交互
  /** 标签勾选规则引擎（与上传页同口径）。 */
  function toggle(tid, checked) {
    // ⚠️ D24b：规则收敛到 `TagRules.apply`。⚠️ 就地更新 `S.sel`（`clear` + `add`）
    //    而**不是** `S.sel = new Set(...)` —— 后者会**换掉对象身份**，
    //    任何缓存过该 Set 的代码都会静默失效（skill §11 记过这个坑）。
    let r = global.TagRules.apply(S, [...S.sel], tid, checked);
    if (r.rejected != null) {
      global.toast("「" + _name(r.rejected) + "」是其子孙标签且已选中（父节点勾选含全部子标签，无需重复）。取消子标签后再勾父级。");
      _redrawTree();
      return;
    }
    S.sel.clear();
    r.ids.forEach(function (x) { S.sel.add(x); });
    _afterSelChange();
  }
  function _ensureVisible(tid) {
    // 预置单选时把祖先链展开，保证节点可见
    let cur = S.byId[tid] ? S.byId[tid].parent_id : null, guard = 0;
    while (cur != null && guard < 200) {
      if (_foldMap()[cur]) _setCollapsed(cur, false);
      cur = S.byId[cur] ? S.byId[cur].parent_id : null; guard++;
    }
  }
  function clearSel() { S.sel = new Set(); _afterSelChange(); }
  function _afterSelChange() {
    S.page = 1; // 换筛选集 ⇒ 回第 1 页
    _redrawAll();
    (async function () { await _reload(); _redrawAll(); })();
  }
  function tri(tid) {
    let cm = _foldMap();
    _setCollapsed(tid, !cm[tid]);
    _redrawTree();
  }
  function treeQ(v) { S.q = (v || ""); _redrawTree(); }
  let _kwTimer = null;
  function kw(v) {
    S.kw = (v || "");
    // 无本地即时过滤：全文搜索（含 content_text 正文）只能由服务端 q 完成，
    // 本地按文件名过滤会误杀「仅正文命中」的文件。输入后防抖 120ms 走服务端。
    if (_kwTimer) clearTimeout(_kwTimer);
    _kwTimer = setTimeout(function () { _kwTimer = null; S.page = 1; _reload().then(_redrawList); }, 120);
  }

  // ---------------------------------------------------------- 预览抽屉
  function open(id) {
    let att = S.listBy[id];
    if (!att) return;
    S.cur = att;
    let prev = $("#lib_b_prev");
    if (!prev) {
      prev = document.createElement("div");
      prev.id = "lib_b_prev";
      prev.className = "lb-prev-mask";
      prev.addEventListener("click", function (e) { if (e.target === prev) closePrev(); });
      document.body.appendChild(prev);
    }
    prev.style.display = "flex";
    renderDrawer(att);
  }
  function _drawerBody(att) {
    let biz = _isBiz(att);
    let bizMeta = biz
      ? `<span class="muted u-fs12"> · 合同业务附件（${esc(_ownerLabel(att.owner_type))}，owner=${esc(att.owner_type)}#${att.owner_id}；删除请到原业务模块）</span>`
      : "";
    return `
      <div class="lb-drawer">
        <div class="lb-drawer-hd">
          ${_tile(att)}
          <div class="u-flex1 u-minw0">
            <div class="lb-drawer-tt" title="${esc(att.original_name || "")}">${esc(att.title || att.original_name || att.storage_key)}</div>
            <div class="muted u-fs12">${_fmtSize(att.size)} · ${_fmtDT(att.created_at)}${att.creator ? " · 上传人 " + esc(att.creator) : ""}${bizMeta}</div>
          </div>
          ${_previewTagChips(att)}
          <a class="ghost sm" href="${esc(global.up(att.url || ""))}" download="${esc(att.original_name || "")}" data-stop>下载</a>
          <a class="ghost sm" href="${esc(global.up(att.url || ""))}" target="_blank" rel="noopener" data-stop>新标签 ↗</a>
          ${global.hasPerm("library:write") && !biz ? `<button class="ghost sm u-cbad" title="从资料库删除该文件（不可撤销）" data-act="LibraryBrowse.delAsk" data-args="${escA(JSON.stringify([(att.id)]))}">删除</button>` : ""}
          <button class="ghost sm" data-act="LibraryBrowse.closePrev" title="关闭预览面板">关闭</button>
        </div>
        ${global.degradedNotice(att)}
        <div id="lib_b_prevbody" class="lb-drawer-bd"></div>
      </div>`;
  }
  /** D-18：资料信息编辑卡（标题/描述）。资料库文件与已归档业务附件均可编辑
   *  （后端对 LIB ∪ ARCHIVE 放行；文件浏览两栏只出现这两类行）。 */
  function _metaEditHtml(att) {
    return `<div class="card lb-meta-edit">
      <div class="d-flex u-g8 u-aic u-fww">
        <b class="u-fs13">资料信息</b>
        <span id="lib_b_meta_msg" class="muted u-fs12"></span>
      </div>
      <label>标题（留空则显示原始文件名）</label>
      <input id="lib_b_meta_title" maxlength="200" value="${esc(att.title || "")}" placeholder="如：XX 项目验收报告">
      <label>描述（可选）</label>
      <textarea id="lib_b_meta_desc" rows="2" placeholder="补充说明、来源、用途…">${esc(att.description || "")}</textarea>
      <div class="u-mt6"><button class="sm primary" data-act="LibraryBrowse.saveMeta" data-args="${escA(JSON.stringify([(att.id)]))}">保存资料信息</button></div>
    </div>`;
  }
  function _previewTagChips(att) {
    let arr = (att.tags || []).map(function (tid) {
      return `<span class="libtag-flag u-bgii u-cb u-bci"
        title="${esc(_pathName(tid))}">${esc(_name(tid))}</span>`;
    });
    return `<span class="u-df u-g4 u-fww u-mw200 u-jcfe">${arr.join("") || `<span class="muted u-fs11">未打标</span>`}</span>`;
  }
  function renderDrawer(att) {
    let prev = $("#lib_b_prev");
    if (!prev) return;
    S.chunks = [];                 // 换附件即清空块的坐标镜像（防串到上一个附件）
    prev.innerHTML = _drawerBody(att);
    let body = $("#lib_b_prevbody");
    if (!body) return;
    let ext = _extOf(att.original_name || att.storage_key).slice(1);
    let u = global.up(att.url || "");
    // F6-07：资料信息编辑额外要求该行可编辑（归档业务行还可能受业务写权/标签写权限制；后端回 can_edit）
    let editCard = (global.hasPerm("library:write") && att.can_edit !== false) ? _metaEditHtml(att) : "";
    if (IMG_EXT.has(ext)) {
      body.innerHTML = editCard + `<div class="u-tac u-p6">
        <div class="lb-bbox-wrap" data-bbox="1" id="lb_bbox_wrap">
          <img src="${esc(u)}" alt="${esc(att.original_name || "")}" class="lb-prev-img">
          <span class="lb-bbox-box" id="lb_bbox_box" hidden></span>
        </div>
        <div class="muted u-fs12 u-mt8">图片预览 · 可「新标签 ↗」查看原图</div>
      </div>
      <div id="lb_bbox_list" class="u-fs12 u-mt10 muted">正在读取内容块…</div>`;
      loadChunks(att);
    } else if (PDF_EXT.has(ext)) {
      body.innerHTML = editCard + `
        <div class="lb-thumb">
          <iframe src="${esc(u)}" class="lb-prev-frame" title="PDF 预览"></iframe>
        </div>
        <div class="muted u-fs12 u-mt6">PDF 由浏览器原生阅读器渲染（可翻页/缩放/打印）；异常时用「下载」或「新标签 ↗」查看。</div>`;
    } else if (TXT_EXT.has(ext)) {
      body.innerHTML = editCard + `<div class="muted u-p12">正在读取文本…</div>`;
      _loadTxtPreview(body, att, u);
    } else {
      let office = OFFICE_EXT.has(ext) ? "Office 文档需在本地 Office / WPS 中打开，浏览器不支持页内渲染（在线预览器要求公网可达地址，本系统私有部署不适用）。"
        : (ext === "zip" || ext === "rar" || ext === "7z" ? "压缩包请下载后解压查看。"
          : "该文件类型暂不支持页内预览。");
      body.innerHTML = editCard + `<div class="u-tac u-p46x20">
        ${_tile(att)}
        <div class="u-fs14 u-fw600 u-mt14">该类型不支持页内预览</div>
        <div class="muted st-005">${esc(office)}</div>
        <div class="u-df u-g8 u-jcc u-mt16">
          <a class="sm primary" href="${esc(u)}" download="${esc(att.original_name || "")}">下载文件</a>
          <a class="ghost sm" href="${esc(u)}" target="_blank" rel="noopener">新标签打开</a>
        </div></div>`;
    }
  }
  // ---------------------------------------------------------- 内容块定位（F5b，2026-09-22）
  // 预览图上按**归一化坐标**框出"这段内容取自图上哪一块区域"。
  // ⚠️ 三条纪律（同后端 `geometry.py` 的"宁可缺席不可猜错"）：
  //   ① `bbox` 为 null ⇒ **不画框**、也不给点击（拿默认框冒充定位比不定位更糟）；
  //   ② 接口失败 ⇒ 只提示，**不猜任何坐标**；
  //   ③ 只有**图片**能叠加（PDF 走 `<iframe>` 原生阅读器，无法在其上定位）——
  //      故 PDF 分支刻意不接本功能。
  let CHUNK_PREVIEW_LEN = 60;

  /** 拉取并渲染该附件的内容块列表（仅图片预览调用）。已导出 ⇒ 守卫可驱动同一条真实路径。 */
  async function loadChunks(att) {
    let host = $("#lb_bbox_list");
    if (!host || !att) return;
    const curId = att.id;
    // F6-10：响应回来时校验「当前预览仍是该附件且列表容器未被重建」，否则丢弃 ——
    //   此前 A 图迟到响应会覆盖 S.chunks，点 B 图内容块按 A 的坐标框 B 图。
    const stillCurrent = () => S.cur && S.cur.id === curId && $("#lb_bbox_list") === host;
    try {
      let rows = await global.api("/attachments/" + att.id + "/chunks");
      if (!stillCurrent()) return;
      S.chunks = rows || [];
      host.innerHTML = _chunkListHtml(S.chunks);
    } catch (e) {
      if (!stillCurrent()) return;
      S.chunks = [];
      host.innerHTML = `<span class="muted">内容块读取失败（不影响预览）：`
        + `${esc((e && e.message) || e)}</span>`;
    }
  }

  /** 块列表 HTML。带坐标的块可点（去图片上定位）；不带的明确标「无坐标」。 */
  function _chunkListHtml(rows) {
    if (!rows || !rows.length) {
      return `<span class="muted">暂无内容块（可能尚未清洗完成）。</span>`;
    }
    let withBox = rows.filter(function (r) { return !!r.bbox; }).length;
    let note = withBox
      ? `点带坐标的块 → 在上方图片里框出它来自哪一块区域。`
      : `本附件没有可用坐标：<b>文本层 PDF / Office 文档天然没有坐标</b>，`
        + `或该页被表格结构化、VLM 转写<b>替换</b>过（转写结果本身不含坐标）。`;
    let items = rows.map(function (r) {
      let flat = String(r.content || "").replace(/\s+/g, " ").trim();
      let prev = flat.length > CHUNK_PREVIEW_LEN ? flat.slice(0, CHUNK_PREVIEW_LEN) + "…" : flat;
      let page = r.page || 1;
      let tag = r.bbox
        ? `<span class="muted u-fs11">第 ${page} 页</span>`
        : `<span class="muted u-fs11">无坐标</span>`;
      let attr = r.bbox
        ? ` data-bbox="1" data-act="LibraryBrowse.locateChunk" data-args="${escA(JSON.stringify([(r.seq)]))}"`
        : ``;
      return `<div class="lb-bbox-row" data-seq="${r.seq}"${attr}>`
        + `<span class="muted u-fs11">#${r.seq}</span> ${esc(prev)} ${tag}</div>`;
    }).join("");
    return `<div><b>内容块</b>`
      + `<span class="muted u-fs11"> 共 ${rows.length} 块，其中 <b>${withBox}</b> 块带坐标</span></div>`
      + `<div class="muted u-fs11 u-mt4">${note}</div>`
      + `<div class="u-mt6">${items}</div>`;
  }

  /** 把某个块的归一化坐标画到预览图上（无坐标则什么都不做 —— 不猜）。 */
  function locateChunk(seq) {
    let r = (S.chunks || []).filter(function (x) { return x.seq === seq; })[0];
    let box = $("#lb_bbox_box");
    if (!r || !r.bbox || !box || r.bbox.length !== 4) return;
    let b = r.bbox;
    box.style.left = (b[0] * 100) + "%";
    box.style.top = (b[1] * 100) + "%";
    box.style.width = ((b[2] - b[0]) * 100) + "%";
    box.style.height = ((b[3] - b[1]) * 100) + "%";
    box.hidden = false;
    _markActiveRow(seq);
  }

  function _markActiveRow(seq) {
    let rows = document.querySelectorAll("#lb_bbox_list .lb-bbox-row");
    for (let i = 0; i < rows.length; i++) {
      let on = Number(rows[i].getAttribute("data-seq")) === Number(seq);
      rows[i].className = "lb-bbox-row" + (on ? " on" : "");
    }
  }

  /** D-18：保存标题/描述（PATCH /attachments/{id}；资料库桶与已归档业务附件均可）。 */
  async function saveMeta(id) {
    let cur = S.listBy[id] || S.cur;
    let msg = $("#lib_b_meta_msg");
    let title = (($("#lib_b_meta_title") || {}).value || "").trim();
    let desc = (($("#lib_b_meta_desc") || {}).value || "").trim();
    try {
      let r = await global.api("/attachments/" + id, {
        method: "PATCH",
        body: JSON.stringify({ title: title, description: desc }),
      });
      if (S.listBy[id]) {
        S.listBy[id].title = r.title;
        S.listBy[id].description = r.description;
        if (r.creator) S.listBy[id].creator = r.creator;
      }
      if (msg) msg.textContent = "已保存 ✓";
      _redrawList();
      if (S.cur && S.cur.id === id) renderDrawer(S.listBy[id] || S.cur);
    } catch (e) {
      if (msg) msg.textContent = "保存失败：" + ((e && e.message) || e);
      global.toast("保存资料信息失败：" + ((e && e.message) || e));
    }
  }
  async function _loadTxtPreview(body, att, u) {
    try {
      if (att.size != null && att.size > PREVIEW_TXT_MAX) {
        body.innerHTML = `<div class="card u-tac u-p40x16 u-cs">
          文本文件超过 ${PREVIEW_TXT_MAX / 1024} KB，为避免页面卡顿不做内嵌预览 —— 请「下载」或「新标签 ↗」查看。</div>`;
        return;
      }
      let resp = await fetch(u);
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      let text = await resp.text();
      body.innerHTML = `<pre class="lb-prev-txt">${esc(text)}</pre>`;
    } catch (e) {
      body.innerHTML = `<div class="card u-tac u-p36x16 u-cs">
        文本读取失败（${esc((e && e.message) || e)}）—— 请改用「下载」或「新标签 ↗」查看。</div>`;
    }
  }
  function closePrev() {
    let prev = $("#lib_b_prev");
    if (prev) { prev.style.display = "none"; prev.replaceChildren(); }
    S.cur = null;
  }
  /** 删除确认（列表行内「删除」与抽屉内「删除」共用）。
   *  确认弹窗（openModal）无独立 z-index，会落在预览抽屉遮罩（z-index:900）之下被拦截，
   *  故弹确认前先临时隐藏抽屉，取消则原样恢复。 */
  /** R-0285：「被 N 处引用」展开——列出同一 storage_key 的各条业务归属。
   *  数据来自 /attachments/archive 的 ref_owners（已按 storage_key 聚合，代表行带全部归属），
   *  不另发请求；截断时按 ref_owners_truncated 提示只列了前若干条。 */
  function showRefs(attId) {
    let a = S.listBy[attId];
    if (!a) { global.toast("未找到该文件"); return; }
    let owners = a.ref_owners || [];
    let rows = owners.map(function (o) {
      let lab = o.label || (o.owner_type + " #" + o.owner_id);
      return "<tr><td>" + esc(lab) + "</td>" +
        "<td class='muted u-fs12'>" + esc(o.owner_type) + "</td>" +
        "<td class='muted u-fs12'>#" + o.owner_id + "</td>" +
        "<td class='muted u-fs12'>附件 #" + o.attachment_id + "</td></tr>";
    }).join("");
    openModal("<h3>「" + esc(a.title || a.original_name || a.storage_key) + "」的引用归属</h3>" +
      "<div class='muted u-fs12 u-mb8'>物理只存 1 份（按内容寻址）；下面 " +
      (a.ref_count || owners.length) + " 处是它的业务归属" +
      (a.ref_owners_truncated ? "（当前仅列前 " + owners.length + " 条）" : "") + "。</div>" +
      "<div class='tbl-scroll'><table class='tbl wide'><thead><tr>" +
      "<th>归属</th><th>类型</th><th>对象 ID</th><th>附件行</th></tr></thead><tbody>" +
      (rows || "<tr><td colspan='4' class='muted'>无归属数据（该数据源未聚合）</td></tr>") +
      "</tbody></table></div>" +
      "<div class='d-flex u-row-end u-mt10'><button class='ghost sm' data-act='closeModal'>关闭</button></div>", "720px");
  }

  async function delAsk(id) {
    let att = S.listBy[id];
    if (!att) return;
    let prev = $("#lib_b_prev");
    let hadDrawer = !!(prev && prev.style.display !== "none");
    if (prev) prev.style.display = "none";
    let ok = false;
    try {
      ok = await global.confirmDialog(`确认从资料库删除「${att.original_name || att.storage_key}」？删除后不可恢复。`);   // F6-12
    } catch (e) { ok = false; }
    if (!ok) {
      if (prev && hadDrawer) { prev.style.display = "flex"; renderDrawer(att); }
      return;
    }
    try {
      await global.api(`/attachments/${id}`, { method: "DELETE" });
      global.toast("文件已删除", true);
      closePrev();
      // 刷新文件列表 + 标签树计数（(N文件) 回落）
      try { S.tags = (await global.api("/library-tags")) || []; _idx(); } catch (e) { /* 忽略 */ }
      await _reload();
      _redrawAll();
    } catch (e) { global.toast("删除失败：" + ((e && e.message) || e)); }
  }

  /** 登出清理（auth.js logout 调用）：丢弃筛选/列表/抽屉，防跨账号残留。 */
  function reset() {
    S.tags = []; S.sel = new Set(); S.q = ""; S.kw = "";
    S.list = []; S.listBy = {}; S.cur = null;
    if (_kwTimer) { clearTimeout(_kwTimer); _kwTimer = null; }  // D-18：撤销挂起的搜索重查
    closePrev();
  }

  global.LibraryBrowse = {
    renderBrowse: renderBrowse,
    toggle: toggle, clearSel: clearSel, tri: tri,
    treeQ: treeQ, kw: kw,
    open: open, closePrev: closePrev, delAsk: delAsk,
    showRefs: showRefs,             // R-0285：「被 N 处引用」展开
    saveMeta: saveMeta,
    locateChunk: locateChunk,      // F5b：按块坐标在预览图上定位（守卫直接调它）
    loadChunks: loadChunks,        // F5b：读取并渲染内容块列表（守卫驱动同一条真实路径）
    reset: reset,
  };
})(window);
