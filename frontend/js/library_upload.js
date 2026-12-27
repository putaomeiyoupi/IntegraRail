// library_upload.js —— 资料库「文件上传」页（2026-09-05 D-11）
//
// 语义（与后端 app/routers/attachments.py 同口径）：
// - 资料库文件 = 单桶附件 owner_type=library & owner_id=1，文件按标签组织（无项目实体）。
// - 逐文件分别打标；强制打标（每个待传文件至少 1 个标签）。
// - 前端规则引擎先行拦截，后端校验作为兜底：
//   ① 同一条祖先链不可并存（只保留最深一层）；② 互斥树（根 exclusive=true）内至多 1 个标签（单选）。
// - 标签级 ACL：所选标签对当前账号须有 write（未配置树自动放行）；403 由后端返回并展示。
// - 折叠偏好与标签管理/浏览/归档页共用（Library.foldMap/setCollapsed/foldAll，localStorage 持久化）。
//
// ⭐ **D24（2026-09-21）：批量打标** —— 文件行可勾选（`S.pick`），左侧标签树随之变**三态**，
//    勾选/取消即**一次作用于全部勾选文件**（逐文件各跑一遍规则引擎）。
//    **作用域规则（唯一判据 = `_scope()`）**：
//      · 有勾选 ⇒ 作用于**勾选集**（`S.cur` 被忽略）；
//      · 无勾选 ⇒ 作用于当前点选的那个文件（原行为，逐字未变）。
//    ⚠️ **点文件行 = 清空勾选**（切回单文件打标）—— 否则"想单独调一个"会误改整批，
//       而反向（勾选被保留）只丢勾选、不动标签，损失不对称。
//    ⚠️ 勾选只是**上传前的暂存意图**，不落库：上传时仍逐文件把 `tags=` 带给后端。
//       故**不需要后端批量端点**（已上传文件的批量改标签是另一件事，未做）。
//    ⚠️ **D24b（2026-09-21）已统一**：规则引擎 / 建索引 / 高亮 / 可见行 全部收敛到
//       `frontend/js/tag_rules.js`（本项目前端曾有 4 份 `_idx` + 3 份同口径规则实现）。
//       本文件只保留**本页特有**的东西：作用域（`_scope`）、三态渲染、勾选集与文案。
// 依赖 common/http.js（global.$ / esc / api / apiFile / up / toast / confirmDialog）、
//       auth.js（hasPerm）、library.js（Library 折叠共享、加载于其后的渲染路由分发）。
(function (global) {
  'use strict';

  const $ = global.$;
  const esc = global.esc;
  const api = global.api;
  const apiFile = global.apiFile;

  const LIB_EXT = new Set([".png",".jpg",".jpeg",".gif",".webp",".bmp",".pdf",
    ".doc",".docx",".xls",".xlsx",".ppt",".pptx",".txt",".zip",".rar",".7z"]);
  const IMG_EXT = new Set([".png",".jpg",".jpeg",".gif",".webp",".bmp"]);
  const S = {
    host: null,
    tags: [],          // 标签树（后端扁平，含 level/child_count/file_count）
    byId: {}, children: {}, roots: [],
    rootOf: {},        // node id -> 根 id
    rootExcl: {},      // 根 id -> exclusive
    ancOf: {},         // node id -> 祖先 id 集合
    files: [],         // { f:File, tags:[id], status:'pick'|'run'|'ok'|'fail', msg:'', att:null }
    cur: -1,           // 当前打标目标（files 下标）。⚠️ **仅在「无勾选」时生效**（见 `_scope()`）
    pick: new Set(),   // 批量打标：勾选的待上传文件（**存对象引用**，不存下标 —— splice 后下标会移位）
    q: "",             // 树搜索词
    done: [],          // 已上传成功记录 {id,name,size,tags,url}
  };

  // ---------------------------------------------------------- 索引/树计算
  function _idx() {
    // ⚠️ D24b（2026-09-21）：索引构建收敛到 `TagRules.build`（**字段名逐字保持**，其余代码零改动）
    const ix = global.TagRules.build(S.tags);
    S.byId = ix.byId; S.children = ix.children; S.roots = ix.roots;
    S.rootOf = ix.rootOf; S.rootExcl = ix.rootExcl; S.ancOf = ix.ancOf;
  }

  function _name(id){ return global.TagRules.name(S, id); }
  function _fmtSize(n){
    if(n == null) return "";
    if(n < 1024) return n + " B";
    if(n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }
  function _extOf(name){ const m = /(\.[A-Za-z0-9]+)$/.exec(name || ""); return m ? m[1].toLowerCase() : ""; }
  function _tagIdsCsv(it){ return (it.tags || []).join(","); }

  /** 该文件当前可否打标：待上传，或**上传失败待重试**。
   *
   *  ⚠️ 判据必须与 `_redrawTree` 的可用性、`_syncUi` 的待上传计数**同源**：
   *  修 D24 之前 `pick()` 允许点选失败行、而 `toggle()` 只认 `pick` ⇒
   *  点得进去、但标签勾不动（既有不一致，本次借批量改造一并统一为「pick|fail 都可打标」）。 */
  function _canTag(it){ return !!it && (it.status === "pick" || it.status === "fail"); }

  /** ⭐ 批量打标的**作用域**（唯一判据，勿在他处复推）：
   *  有勾选 ⇒ 勾选集（且仅其中仍可打标的）；无勾选 ⇒ 当前点选的那个文件。 */
  function _scope() {
    const picked = S.files.filter(it => S.pick.has(it) && _canTag(it));
    if (picked.length) return picked;
    const cur = S.files[S.cur];
    return _canTag(cur) ? [cur] : [];
  }

  // ⚠️ D24b（2026-09-21）：原地的 `_applyTag()` **已删除** —— 规则实现（同链只保最深一层 /
  //    互斥树单选）连同其契约说明一并收敛到 `frontend/js/tag_rules.js::apply`。
  //    ⚠️ **不要再在本文件重建一份**：判据只许一处实现，两处必然随时间漂移
  //    （本项目已有 3 份同口径实现并存的历史教训，见 D24b 的成因）。

  // ---------------------------------------------------------- 主渲染
  async function renderUp(container) {
    S.host = container;
    if (!global.hasPerm("library:write")) {
      container.innerHTML = `<div class="muted u-p24">
        无权限上传资料（需要 library:write）；如有疑问请联系管理员。</div>`;
      return;
    }
    try { S.tags = (await api("/library-tags")) || []; }
    catch (e) { S.tags = []; }
    _idx();
    container.innerHTML = shellHtml();
    _redrawAll();
  }

  function shellHtml() {
    const canUp = global.hasPerm("library:write");
    return `
      <div class="d-flex u-g12 u-aifs u-mt4">
        <div class="lu-col-tree">
          <div class="d-flex u-g8 u-aib u-mb8 u-fww">
            <b class="u-fs14">标签</b>
            <span class="muted u-fs12" id="lib_up_treectx"></span>
          </div>
          <input type="search" id="lib_up_q" class="libtag-q" placeholder="搜索标签名…"
            title="只显示名字含关键字的标签及其祖先链" data-act="LibraryUp.q" data-ev="input" data-args="[&quot;$value&quot;]">
          <div id="lib_up_tree" class="u-mt6 u-mh58v u-oa"></div>
          <div class="muted u-hint">
            流程：选择文件 → 勾选<b>至少 1 个</b>标签 → 上传。
            <br><b>单文件</b>：点文件行（行高亮）→ 左侧勾标签；<b>批量</b>：用行首复选框勾选多个文件 →
            左侧勾标签（<b>一次作用于全部勾选项</b>）。点文件行会取消批量勾选、切回单文件。
            <br>规则：同链只保<b>最深一层</b>；互斥（单选）树内一个文件只能选其一；支持跨多棵树组合。
            <br>⚠️ 批量勾标签时，个别文件若已选<b>更深的子标签</b>会被跳过（下方提示条会报数量）。
          </div>
        </div>
        <div class="lu-col-done">
          <div class="d-flex u-g8 u-aic u-fww">
            <b class="u-fs14">待上传文件</b>
            <span class="fx1"></span>
            <button type="button" class="ghost sm" data-act="LibraryUp.pickFile"
              title="可多选（白名单：图片 / 文档 / PDF / 压缩包等）">选择文件</button>
            ${canUp ? `<button class="sm primary" id="lib_up_go" data-act="LibraryUp.go">上传</button>
            <button class="ghost sm" data-act="LibraryUp.clearAll">清空已选</button>` : ""}
          </div>
          <input type="file" id="lib_up_input" multiple class="u-dn"
            accept="${[...LIB_EXT].join(",")}" data-act="LibraryUp.addFiles" data-ev="change" data-args="[&quot;$el&quot;]">
          <div id="lib_up_selinfo" class="muted st-007">已选 0 个文件，待上传/可重试 0 个</div>
          <div class="d-flex u-g8 u-aic u-fww st-007">
            <span id="lib_up_pickinfo" class="u-fs11"></span>
            <span class="fx1"></span>
            <button type="button" class="ghost sm" id="lib_up_pickall" data-act="LibraryUp.pickAll" data-args="[true]"
              title="勾选全部待上传文件；之后左侧标签的勾选/取消将同时作用于这些文件">全选待上传</button>
            <button type="button" class="ghost sm" id="lib_up_picknone" data-act="LibraryUp.pickAll" data-args="[false]"
              title="取消全部勾选，切回单文件打标（点文件行选择目标）">取消勾选</button>
          </div>
          <!-- lib_up_files 2026-12-17：加 u-mh58v u-oa（最大高度 + 纵向滚动；文件多时不再无限拉高） -->
          <div id="lib_up_files" class="muted u-fs13 u-mh58v u-oa"></div>
          <div id="lib_up_tip" class="muted st-008"></div>
        </div>
        <div class="lu-col-mid">
          <div class="d-flex u-g6 u-aib u-mb6">
            <b class="u-fs14">执行结果</b>
            <span class="muted u-fs11">本次会话（刷新清空；删除仅影响对应文件）</span>
            <span class="fx1"></span>
            <span id="lib_up_donecnt" class="muted u-fs12"></span>
          </div>
          <div id="lib_up_done" class="muted u-fs13 u-mh58v u-oa"></div>
        </div>
      </div>`;
  }

  // ---------------------------------------------------------- 文件列表
  function _redrawAll() { _redrawFiles(); _redrawTree(); _redrawDone(); _syncUi(); }

  function _redrawFiles() {
    const el = $("#lib_up_files"); if (!el) return;
    const fs = S.files;
    if (!fs.length) {
      el.innerHTML = `<div class="lu-drop-empty">
        尚未选择文件 —— 点上方「选择文件」按钮添加；选中文件行后，在左侧标签树为其打标。</div>`;
      return;
    }
    el.innerHTML = fs.map((it, i) => {
      const ext = _extOf(it.f.name);
      const name = it.f.name;
      const isImg = IMG_EXT.has(ext);
      let thumb = isImg ? `<span class="pill u-bgbb u-cb2">🖼</span>`
        : `<span class="pill">${esc(ext ? ext.slice(1).toUpperCase() : "文件")}</span>`;
      const tagChips = it.tags.length
        ? it.tags.map(id => `<span class="libtag-flag u-bgii u-cb u-bci">${esc(_name(id))}</span>`).join("")
        : `<span class="u-cbad u-fs12">⚠ 未打标</span>`;
      const st = it.status === "ok" ? `<span class="u-cg u-fs12">✔ 已上传</span>`
        : it.status === "fail"
          ? `<span class="u-cbad u-fs12" title="${esc(it.msg || "上传失败")}">✘ 失败</span>`
          : it.status === "run" ? `<span class="u-cb u-fs12">⏳ 上传中…</span>` : "";
      const active = S.cur === i && !S.pick.size;
      // ⚠️ 高亮只在「单文件打标」态出现：批量勾选时作用域是**勾选集**，
      //    再给某一行描边会让人以为"只改这一行"（与实际作用域矛盾）。
      const errLine = it.status === "fail" && it.msg
        ? `<div class="st-004">✘ ${esc(it.msg)}</div>`
        : "";
      // ⭐ D24：行首批量勾选框。⚠️ 行本身 onclick=LibraryUp.pick(i) ⇒ 必须
      //    `event.stopPropagation()`，否则点复选框会连带把作用域切回单文件。
      //    ⚠️ 已上传/上传中的行也渲染**同宽占位列**，否则名字列左缘对不齐。
      const ck = _canTag(it)
        ? `<span class="lu-pick"><input type="checkbox" class="libtag-ck u-wauto" name="lib_upload_pick" data-pick="${i}"
            ${S.pick.has(it) ? "checked" : ""} title="勾选后可与其它勾选项一起批量打标（左侧标签一次作用于全部勾选项）"
            data-stop
            data-act="LibraryUp.pickOne" data-ev="change" data-args="${escA(JSON.stringify([(i), '$checked']))}"></span>`
        : `<span class="lu-pick"></span>`;
      return `<div class="st-010">
        <div class="libtag-row u-cp u-hauto u-p6 u-m0 ${active ? "up-sel" : ""}" data-i="${i}" data-act="LibraryUp.pick" data-args="${escA(JSON.stringify([(i)]))}">
          ${ck}
          ${thumb}
          <span class="u-grel13"
            title="${esc(name)}">${esc(name)} <span class="muted u-fs11">${_fmtSize(it.f.size)}</span></span>
          <span class="lu-tags-left">${tagChips}</span>
          ${st}
          ${it.status === "ok" || it.status === "run" ? "" : `<button class="ghost sm u-p1x6" data-stop data-act="LibraryUp.removeFile" data-args="${escA(JSON.stringify([(i)]))}">✕</button>`}
        </div>${errLine}</div>`;
    }).join("");
  }

  function pick(i) {
    if (!S.files[i]) return;
    if (!_canTag(S.files[i])) { _setTip("该文件已上传或上传中，不能再次打标", "warn"); return; }
    // ⭐ D24：点行 = **切回单文件打标**（清空勾选）。
    // ⚠️ 为什么必须清：否则"想单独调这一个"会连带改掉整批 —— 反向（勾选被保留）
    //    只丢勾选、不动任何标签，两种误操作的代价不对称，故取清空这一侧。
    S.pick = new Set();
    S.cur = i;
    _redrawAll();
    _setTip(`已切回单文件打标：「${esc(S.files[i].f.name)}」。要对多个文件统一打标，请用行首复选框勾选。`, "ok");
  }

  /** 勾选 / 取消勾选一个待上传文件（批量打标的作用域来源）。 */
  function pickOne(i, checked) {
    const it = S.files[i];
    if (!_canTag(it)) return;
    if (checked) S.pick.add(it); else S.pick.delete(it);
    // ⚠️ 不整页重绘 files：行内复选框刚被用户操作、状态已正确，重绘会丢滚动位置与焦点；
    //    但**必须重绘树**（三态随作用域变化）并同步计数。
    _redrawTree(); _syncUi();
  }

  /** 全选 / 取消全选**待上传（含失败待重试）**的文件。
   *  ⚠️ 已上传成功的行不进勾选集 —— 它们既不能再打标，也不参与上传。 */
  function pickAll(checked) {
    S.pick = new Set();
    if (checked) S.files.forEach(it => { if (_canTag(it)) S.pick.add(it); });
    _redrawAll();
    _setTip(checked
      ? `已勾选全部待上传文件（${S.pick.size} 个）—— 左侧标签将同时作用于这些文件。`
      : "已取消勾选，切回单文件打标（点文件行选择目标）。", checked ? "ok" : "");
  }

  function removeFile(i) {
    if (S.files[i] && S.files[i].status === "run") return;
    // ⚠️ `S.pick` 存的是**对象引用** ⇒ 删行必须同步移除，否则它会一直挂在勾选集里，
    //    造成"勾选计数虚高"（`_scope()` 会把它过滤掉 ⇒ 显示的数字与实际作用域不符）。
    S.pick.delete(S.files[i]);
    S.files.splice(i, 1);
    if (S.cur >= S.files.length) S.cur = S.files.length - 1;
    if (S.cur === i) S.cur = Math.min(S.cur, S.files.length - 1);
    _redrawAll();
  }

  /** 「选择文件」按钮：触发隐藏 file input（button 元素才能吃到 button.ghost/sm 样式）。 */
  function pickFile() {
    const i = $("#lib_up_input");
    if (i) i.click();
  }

  function addFiles(input) {
    const arr = Array.from(input.files || []);
    input.value = "";
    if (!arr.length) return;
    const bad = arr.filter(f => !LIB_EXT.has(_extOf(f.name)));
    if (bad.length) {
      _setTip(`以下文件类型不在资料库白名单：${bad.map(f=>esc(f.name)).join("、")}（支持 ${[...LIB_EXT].join(" ")}）`, "warn");
      arr = arr.filter(f => LIB_EXT.has(_extOf(f.name)));
    }
    if (!arr.length) return;
    arr.forEach(f => S.files.push({ f, tags: [], status: "pick", msg: "", att: null }));
    S.cur = S.files.length - arr.length;   // 聚焦第一个新文件，可直接开始打标
    _redrawAll();
  }

  function _syncUi() {
    const go = $("#lib_up_go"); if (!go) return;
    // ⚠️ 待上传判据统一走 `_canTag`（pick|fail）—— 原先此处手写两遍 `status === "pick" || "fail"`，
    //    与 `toggle` 的 `!== "pick"` 不一致（点得进失败行、却勾不动标签）。见 `_canTag` 注释。
    const pend = S.files.filter(_canTag);
    const pending = pend.length;
    const total = S.files.length;
    const untagged = pend.filter(it => !it.tags.length).length;
    const sel = $("#lib_up_selinfo"); if (sel) sel.textContent = `已选 ${total} 个文件，待上传/可重试 ${pending} 个`;
    go.textContent = S.busy ? "上传中…" : (pending ? `上传（${pending}）` : "上传");
    go.disabled = !!S.busy || pending === 0 || untagged > 0;   // F6-02：上传中禁用
    go.title = untagged > 0 ? `还有 ${untagged} 个文件未打标（强制打标）` : "";
    // 勾选工具条（D24）
    const np = S.pick.size;
    const pi = $("#lib_up_pickinfo");
    if (pi) {
      pi.textContent = np ? `☑ 已勾选 ${np} 个：左侧标签的勾选/取消将同时作用于这 ${np} 个文件` : "";
      pi.style.color = np ? "var(--brand)" : "";
    }
    const pa = $("#lib_up_pickall"); if (pa) pa.disabled = pending === 0;
    const pn = $("#lib_up_picknone"); if (pn) pn.disabled = np === 0;
    // 作用域提示（判据唯一真源 = `_scope()`，**勿在此复推**，否则两边必然漂移）
    const cur = $("#lib_up_treectx");
    if (cur) {
      const scope = _scope();
      if (np) cur.textContent = `正在为 ${np} 个勾选文件打标（可跨树组合）`;
      else if (scope.length) cur.textContent = `为「${scope[0].f.name}」勾选标签（可跨树组合）`;
      else cur.textContent = S.files.length
        ? "先点选待上传文件行，或勾选多个文件做批量打标"
        : "选择文件后即可打标";
    }
  }

  // ---------------------------------------------------------- 标签树（折叠/搜索/勾选）
  function _visibleRows() {
    const cm = global.Library && global.Library.foldMap ? global.Library.foldMap() : {};
    return global.TagRules.visibleRows(S, S.q, cm);
  }

  function _hl(name) {
    return global.TagRules.hl(name, S.q, esc);
  }

  function _redrawTree() {
    const tree = $("#lib_up_tree"); if (!tree) return;
    const cm = global.Library && global.Library.foldMap ? global.Library.foldMap() : {};
    const q = (S.q || "").trim();
    // ⭐ D24：勾选态由**作用域**推导（不再只看 `S.cur`）—— 三态：
    //    全有 ⇒ 选中；部分有 ⇒ indeterminate（点一下 = 给全部加上）；全无 ⇒ 未选。
    const scope = _scope();
    const nScope = scope.length;
    const owned = {};   // tid -> 作用域内拥有该标签的文件数
    scope.forEach(it => (it.tags || []).forEach(id => { owned[id] = (owned[id] || 0) + 1; }));
    const rows = _visibleRows();
    if (!S.tags.length) {
      window.Tree.rowsInto(tree, `<div class="muted u-p12">暂无标签树，先到「标签管理」建树；上传须打标，暂无可用标签时无法上传。</div>`);
    } else if (!rows.length) {
      window.Tree.rowsInto(tree, q ? `<div class="muted u-p12">无匹配「${esc(q)}」的标签；换个关键字或清空搜索。</div>`
        : `<div class="muted u-p12">（当前全部子树已折叠）</div>`);
    } else {
      window.Tree.rowsInto(tree, rows.map(t => {
        const hasKids = (t.child_count || 0) > 0;
        const folded = !q && hasKids && !!cm[t.id];
        // 三角已收敛到 Tree.tri（A 方案第二批 2026-09-10）；搜索态/叶子返回同宽占位 span。
        const triSlot = window.Tree.tri(folded, hasKids && !q, 'LibraryUp.fold', [t.id], `${folded ? "展开" : "折叠"}子标签`);
        const isRoot = t.parent_id == null;
        const excl = isRoot && S.rootExcl[t.id];
        const flag = excl ? `<span class="libtag-flag excl" title="互斥（单选）树：一个文件只能选其一">单选</span>` : "";
        const n = owned[t.id] || 0;
        const checked = nScope > 0 && n === nScope;
        const partial = nScope > 0 && n > 0 && n < nScope;     // 半选（仅批量下可能）
        // F6-07：无该标签子树写授权的节点置灰（后端上传/改标签会 403）
        const ro = (t.can_write === false);
        const disabled = nScope === 0 || ro;
        const ckTitle = ro
          ? `title="无该标签子树的写授权（只读），不能选择"`
          : (partial
            ? `title="已勾选的 ${nScope} 个文件中有 ${n} 个带此标签 —— 点一下即给全部 ${nScope} 个加上"`
            : (checked && nScope > 1 ? `title="全部 ${nScope} 个勾选文件都有此标签 —— 点一下即从全部移除"` : ""));
        // ⚠️ `indeterminate` **不能写成 HTML 属性**（浏览器忽略）⇒ 用 data 标记、渲染后 DOM 后处理。
        const ck = `<input type="checkbox" class="libtag-ck u-wauto" name="lib_upload_tag" data-tid="${t.id}"
          ${checked ? "checked" : ""} ${partial ? `data-indet="1"` : ""} ${disabled ? "disabled" : ""} ${ckTitle}
          data-act="LibraryUp.toggle" data-ev="change" data-args="${escA(JSON.stringify([(t.id), '$checked']))}">`;
        return `<div class="libtag-row ${disabled ? "u-op55" : ""}" data-lvl="${t.level}">
          ${triSlot}<label class="libtag-pick" title="点击文字或复选框均可勾选/取消">${ck}${window.Tree.dotBare(hasKids)}
          <span class="libtag-name-txt u-ellip">${_hl(t.name)}
            <span class="muted u-fs11">(${t.file_count}文件)</span></span>${flag}</label></div>`;
      }).join(""));
      // ⚠️ 每次 innerHTML 重建都会丢 indeterminate ⇒ 必须每次渲染后重设（它只是视觉态）。
      tree.querySelectorAll('input[data-indet="1"]').forEach(x => { x.indeterminate = true; });
    }
    // ⚠️ 此处**曾**向 `#lib_up_qinfo` 写「搜索「x」：显示 N 行（命中节点 + 祖先链）」——
    //    但该元素**从未被渲染**（`shellHtml()` 里根本没有它）⇒ `$()` 返回 null、
    //    `if (info)` 静默短路 ⇒ 这条提示**从来没有显示过**。2026-09-21 确认为死代码并删除。
    //    ⚠️ 若将来要恢复该提示，**必须先补上 `id="lib_up_qinfo"` 的元素**，
    //       否则会重演"看着有代码、其实永远不生效"（这类静默失效不会报错，很难发现）。
  }

  /** 左侧标签树的勾选 → 应用到**整个作用域**（逐文件各跑一遍共享层的 `TagRules.apply`）。
   *
   *  ⚠️ 为什么不能简单 `set.add(tid)`：批量下各文件既有标签不同，同一标签对甲可加、
   *  对乙会被规则拒绝（已选更深子孙）⇒ 必须**逐文件结算并汇报**，
   *  否则会"界面看着勾上了、实际没生效"（静默失败）。
   *  ⚠️ 三态 checkbox 的天然语义：`indeterminate` 时 HTML 的 checked 实为 false，
   *  点一下变 true ⇒ 传入的 `checked=true`，正好是"部分有 → 全部加上"。整数无需特判。
   *  ⚠️ D24b：规则实现在 `frontend/js/tag_rules.js`（**返回 `ids` 而非 `tags`** —— 它不知道
   *  调用方把标签集存在哪个字段上，刻意用中性名）。此处不要再包一层改名的壳，
   *  否则又会出现"两套字段名"（本轮实测踩到：漏改字段名 ⇒ `it.tags = undefined` ⇒ 渲染崩）。 */
  function toggle(tid, checked) {
    const scope = _scope();
    if (!scope.length) return;
    // F6-07：只读标签不允许勾选（置灰之外再加一道逻辑闸，防键盘/脚本绕过）
    const _tg = (S.tags || []).find(x => x.id === tid);
    if (checked && _tg && _tg.can_write === false) {
      _setTip("无该标签子树的写授权，不能选择只读标签；请让管理员在「资料库权限管理」中开通", "warn");
      _redrawAll();
      return;
    }
    let applied = 0, nRejected = 0, nReplaced = 0, nUnchanged = 0;
    let firstRejected = null, firstReplaced = null;
    scope.forEach(it => {
      const r = global.TagRules.apply(S, it.tags, tid, checked);
      if (r.rejected != null) {          // ⚠️ 拒绝 ⇒ **该文件标签集不变**，不计入 applied
        nRejected++;
        if (firstRejected == null) firstRejected = r.rejected;
        return;
      }
      if (r.replaced != null) { nReplaced++; if (firstReplaced == null) firstReplaced = r.replaced; }
      if (r.unchanged) nUnchanged++;
      it.tags = r.ids;
      applied++;
    });
    const name = esc(_name(tid));
    let html, kind = "ok";
    if (checked && applied === 0 && nRejected > 0) {
      // 全被规则拒绝：单文件说清"为什么"、批量还要说清"多少个都没动"
      kind = "warn";
      const why = `「${esc(_name(firstRejected))}」是其子孙标签且已选中（下级已隐含本节点）；`
                + `要换成上级请先在子标签上取消勾选。`;
      html = scope.length === 1 ? why : `未做任何改动：${nRejected} 个勾选文件都命中同一条规则 —— ` + why;
    } else if (!checked) {
      const n = applied - nUnchanged;
      html = scope.length === 1
        ? (n ? `已取消「${name}」` : `该文件本就没有「${name}」（未改动）`)
        : `已从 <b>${n}</b> 个文件取消「${name}」`
          + (nUnchanged ? `（另 ${nUnchanged} 个本就没有该标签）` : "");
    } else if (scope.length === 1) {
      html = nReplaced
        ? `「${esc(_name(S.rootOf[tid]))}」为互斥（单选）树：已改选「${name}」`
          + `（原选「${esc(_name(firstReplaced))}」已取消）。`
        : `已为文件勾选「${name}」。可继续勾选其他树的标签组合。`;
    } else {
      html = `已为 <b>${applied}</b> 个勾选文件加上「${name}」`;
      if (nReplaced) html += `（其中 <b>${nReplaced}</b> 个的互斥树原选被替换）`;
      if (nRejected) html += `；<b>${nRejected}</b> 个因已选更深的子标签而跳过`;
      html += "。";
    }
    _setTip(html, kind);
    _redrawAll();
  }

  function fold(tid) {
    const cm = global.Library && global.Library.foldMap ? global.Library.foldMap() : {};
    const collapsed = !cm[tid];
    if (global.Library && global.Library.setCollapsed) global.Library.setCollapsed(tid, collapsed);
    _redrawTree();
  }
  function q(v) { S.q = (v || ""); _redrawTree(); }

  // ---------------------------------------------------------- 上传执行
  async function go() {
    if (S.busy) return;                    // F6-02：重入锁（连点/上传中再点不得并行第二条循环）
    const pending = S.files.filter(_canTag);
    if (!pending.length) return;
    if (pending.some(it => !it.tags.length)) {
      _setTip("尚有文件未打标（强制打标）：请先为每个待上传文件至少勾选 1 个标签。", "warn");
      return;
    }
    S.busy = true; _redrawAll();
    try {
    let okN = 0, failN = 0;
    // 一次「上传」点击 = 一个批次（2026-12-17）：本页逐文件发请求，若批号在请求内生成，
    // N 个文件会变成 N 个各含 1 条任务的批 ⇒ 标题栏分母恒 1。批号在此生成一次、全程共用。
    const batchId = global.newBatchId();
    for (const it of pending) {
      if (!_canTag(it) || it.status === "run" || it.status === "ok") continue;  // F6-02：防御
      it.status = "run"; it.msg = ""; _redrawAll();
      const ext = _extOf(it.f.name);
      const cat = IMG_EXT.has(ext) ? "photo" : "doc";
      try {
        const url = `/attachments?owner_type=library&owner_id=1&category=${cat}&tags=${_tagIdsCsv(it)}&batch_id=${encodeURIComponent(batchId)}`;
        const list = await apiFile(url, it.f, "files");
        const att = (Array.isArray(list) && list[0]) || null;
        it.status = "ok"; it.att = att; okN++;
        S.pick.delete(it);   // 已上传 ⇒ 不再属于批量打标作用域（否则计数会虚高）
        if (att) S.done.unshift({ id: att.id, name: att.original_name || it.f.name,
                                  size: it.f.size, tags: it.tags.slice(), url: att.url || "" });
      } catch (e) {
        it.status = "fail"; it.msg = (e && e.message) || e; failN++;
      }
      _redrawAll();
    }
    // 上传完成后刷新标签树统计（重新拉取 file_count）——树内「(N文件)」即时反映本次上传
    if (okN > 0) {
      try { S.tags = (await api("/library-tags")) || []; _idx(); } catch (e) { /* 刷新失败不阻断提示 */ }
    }
    // ⭐ **D18（2026-09-20）：上传完成 = 文件已落盘**，不再在上传请求里跑抽取/OCR
    //    （原实现会对每张图同步 OCR 一遍，超时即把上传请求卡 ≥30s，批量传大图时尤其明显）。
    //    代价 = **上传成功 ≠ 立刻能全文搜到**（口径由用户拍板接受）⇒ 必须**如实告知**，
    //    否则用户会以为"搜索坏了"。见 `docs/INGEST_PROCESS_SPLIT_PLAN.md` §4.3。
    const idxNote = okN > 0
      ? `<br>文件已保存；<b>内容索引（全文检索）由后台清洗完成</b>，通常几秒到几十秒后即可搜到。`
      : "";
    _setTip((failN
      ? `完成：成功 ${okN} 个 / 失败 ${failN} 个。具体原因见各失败文件行下方<b>红字</b>；
        调整标签或文件后可再点「上传」重试失败项（已成功的不重复上传）。`
      : `全部上传成功（${okN} 个），见右侧「执行结果」。`) + idxNote, okN ? "ok" : "warn");
    } finally {
      S.busy = false;
      _redrawAll();
    }
  }

  async function clearAll() {
    const pending = S.files.filter(_canTag).length;
    if (pending !== S.files.length && !(await global.confirmDialog("将清空所有待上传与已上传成功的文件记录（已上传文件保留在资料库，不删除）。继续？"))) return;
    S.files = []; S.cur = -1; S.pick = new Set();
    _redrawAll();
  }

  function _redrawDone() {
    const el = $("#lib_up_done"); if (!el) return;
    const c = $("#lib_up_donecnt"); if (c) c.textContent = S.done.length ? `${S.done.length} 个` : "";
    if (!S.done.length) { el.innerHTML = `<div class="st-014">暂无记录</div>`; return; }
    el.innerHTML = S.done.map((d, i) => {
      const tags = (d.tags || []).map(id => `<span class="libtag-flag u-bgii u-cb u-bci">${esc(_name(id))}</span>`).join("");
      return `<div class="d-flex st-001">
        <span class="u-grel" title="${esc(d.name)}">${esc(d.name)}
          <span class="muted u-fs11">${_fmtSize(d.size)}</span></span>
        <span class="u-df u-g4 u-fww">${tags || `<span class="muted u-fs11">（无标签）</span>`}</span>
        <a class="ghost sm" href="${up0(d)}" target="_blank" rel="noopener">打开</a>
        <button class="ghost sm u-cbad" data-act="LibraryUp.delDone" data-args="${escA(JSON.stringify([(d.id), (i)]))}">删除</button>
      </div>`;
    }).join("");
  }
  function up0(d) {
    // 附件 url 已带 /uploads 前缀；media 令牌由 up() 统一加 query（与附件区一致）
    return global.up ? global.up(d.url || "") : (d.url || "#");
  }

  async function delDone(id, i) {
    if (!(await global.confirmDialog("确认从资料库删除该文件？删除后不可恢复。"))) return;
    try {
      await api(`/attachments/${id}`, { method: "DELETE" });
      S.done.splice(i, 1);
      try { S.tags = (await api("/library-tags")) || []; _idx(); } catch (e) { /* 忽略 */ }
      _redrawAll();
      global.toast("文件已删除", true);
    } catch (e) { global.toast("删除失败：" + ((e && e.message) || e)); }
  }

  function _setTip(html, kind) {
    const el = $("#lib_up_tip");
    if (!el) return;
    el.innerHTML = html;
    el.style.color = kind === "warn" ? "var(--warn)" : kind === "ok" ? "var(--ok)" : "var(--muted)";
  }

  /** 登出清理（auth.js logout 调用）：丢弃待传文件句柄与会话记录，避免跨账号残留。 */
  function reset() {
    S.files = []; S.done = []; S.cur = -1; S.q = "";
    // ⚠️ `S.pick` 存**对象引用** ⇒ 必须一并清空：否则前一个账号的文件对象仍被这个 Set 持有
    //    （跨账号残留 + 内存泄漏）。
    S.pick = new Set();
    S.tags = []; S.host = null;
  }

  global.LibraryUp = {
    renderUp,
    addFiles, pickFile, pick, removeFile,
    pickOne, pickAll,
    toggle, fold, q,
    go, clearAll, delDone,
    reset,
  };
})(window);
