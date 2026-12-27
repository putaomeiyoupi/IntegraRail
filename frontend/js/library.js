// library.js —— 资料库板块（阶段2：复用 Attachment 体系，横向扩展）
// 设计见 docs/system_design_library.md
// 依赖 common.js（window.$ / window.esc / window.api / window.toast / window.openModal / window.confirmOverlay）、
//        auth.js（window.hasPerm / window.isAdminUser）、attachments.js（window.Attach，上传 widget 复用）。
// 入口装配：app.js 的 switchTab 分发 `Library.renderLibrary()`。
// 2026-09-05 新增：标签树管理页（library_tags 三原则：查找/权限基于标签、树形组织、多标签）。
(function (global) {
  'use strict';

  // 页面级缓存（与 users.js 的 _u* 同风格：跨切换保留，logout 后由 auth.js 清理）
  global._libTags = [];         // 标签树（扁平列表，含 level/parent_id/child_count/file_count）
  global._libTagCollapsed = {}; // 折叠状态：tagId -> true 折叠（localStorage 持久化；标签管理与浏览/上传/归档页共用）
  global._libTagQ = "";         // 标签管理页树搜索关键字（会话级，logout 由 auth.js 清空）
  global._libBrowseSel = null;  // 浏览页预置标签集合（标签管理点击 → 文件浏览预置过滤；Set，用完即清）
  global._libTab = "files";     // 当前页签：files=文件浏览 / arch=归档管理 / up=文件上传 / tags=标签管理 / clean=清洗状态 / rag=清洗设置
                                // ⚠️ 原 `acl=权限管理` 已于 2026-09-26 撤除（R-0134 ①）⇒ 迁移到「用户管理 → 资源授权 → 资料库标签」段

  // ---------- 大树支持：折叠存储（两页共用一份偏好，localStorage 持久化） ----------
  const LS_FOLD = "lib_tag_collapsed_v1";
  // 启动/刷新时恢复折叠态（同一棵树在各资料库页看到同一折叠形态）
  (function hydrateFold(){
    try{
      const s = localStorage.getItem(LS_FOLD);
      if(s){ const o = JSON.parse(s); if(o && typeof o === "object") global._libTagCollapsed = o; }
    }catch(e){ /* localStorage 不可用时忽略，退化为会话内存态 */ }
  })();
  function saveFold(){
    try{ localStorage.setItem(LS_FOLD, JSON.stringify(global._libTagCollapsed || {})); }catch(e){ /* 忽略 */ }
  }
  /** 设置单节点折叠态并持久化（不渲染；由各页按自身需要重绘）。 */
  function setCollapsed(id, collapsed){
    if(collapsed) global._libTagCollapsed[id] = true; else delete global._libTagCollapsed[id];
    saveFold();
  }
  /** 全部展开(collapse=false)/全部折叠(collapse=true)：作用于传入列表里所有有子节点的标签。 */
  function foldAll(tags, collapse){
    (tags || []).forEach(t=>{
      if((t.child_count||0) > 0){
        if(collapse) global._libTagCollapsed[t.id] = true; else delete global._libTagCollapsed[t.id];
      }
    });
    saveFold();
  }

  // ---------- 标签树 ----------
  /** 加载标签树（GET /library-tags）。 */
  async function loadTags(){
    try{
      const list = await global.api("/library-tags");
      global._libTags = Array.isArray(list) ? list : [];
      global._libPermErr = "";        // 成功 ⇒ 清掉缺权限提示
    }catch(e){
      global._libTags = [];
      // 🔴 R-0138 ①（2026-09-26）：**不再静默吞掉原因**。
      //   后端把话说得很清楚（`GET /library-tags` 缺码 ⇒ 403 detail「无权限查看标签树（缺少 library:read）」），
      //   而老代码把它换成空数组 ⇒ 标签树渲染成「暂无标签树，点击「+ 新建树（根标签）」创建」——
      //   **比沉默更糟：它在说错话**（明明有树，只是这个人不能看；还顺带邀请他做一个没权限做的操作）。
      //   ⇒ 只识别 **403**（无权限）这一类；其它失败维持原样（空树 + 不提示），别把网络抖动也说成权限问题。
      global._libPermErr = (e && e.status === 403)
        ? "缺少查看资料库的权限，因此这里看不到文件与标签。" : "";
    }
    // ⚠️ 必须在这里刷新提示条：`libNotice()` 在 `renderLibrary()` 开头就调过一次，那时**还没有**
    //    这个结果（数据是随后才请求的）⇒ 不在这里补一次，提示条永远是空的（真机实测踩到）。
    libNotice();
    return global._libTags;
  }

  /** 资料库页顶部的**权限提示条**（R-0138 ①）。
   *  ⚠️ 文案面向使用者：不写权限码/文件名，只说"缺什么 + 找谁开"，也不描述"现状多糟"。
   *  ⚠️ 它由**数据请求的结果**驱动（`_libPermErr`），不靠页签判断 —— 谁真撞了 403 谁就有提示。 */
  function libNotice(){
    const el = global.$("#lib_notice");
    if(!el) return;
    const t = global._libPermErr || "";
    el.innerHTML = t
      ? `<div class="um-warn">⚠️ ${esc(t)}<br>请联系管理员为你的账号开通「查看资料库」后再试。</div>`
      : "";
  }

  /** 构建有序扁平行（id 升序）：折叠剪枝 + 关键字过滤（命中节点 + 其祖先链，祖先无视折叠强制展开）。
   *  q 空 = 普通浏览（折叠隐藏子孙）；q 非空 = 只显示「名字含 q 的节点 + 其全部祖先」。
   *  算法已上移到通用纯函数层 `Tree.rowsOf`（A 方案 2026-09-10）；行 = { n, t, d, hasKids }。 */
  function tagNodeRows(){
    return window.Tree.rowsOf(global._libTags, {
      sort: (a,b)=>a.id-b.id,
      folded: id => !!global._libTagCollapsed[id],
      q: global._libTagQ
    });
  }


  // 树行缩进规范（2026-09-10 定稿 → 2026-09-24 改 CSSOM，见 docs/DEV_CODING_GUIDE.md §5.5）：
  // 行上写 `data-lvl`（本页的行来自 rowsOf，故 level = r.d + 1），容器渲染统一走 Tree.rowsInto，
  // 由 Tree.applyIndent 用 CSSOM 落 padding-left；**不再写内联 style**（CSP 不用 'unsafe-inline'），
  // 也不用引导线 SVG。

  /** 渲染标签管理面板（树形 + 新建 + 重命名 + 删除 + 折叠）。 */
  /** 页签高亮同步：文件浏览/归档管理/文件上传/标签管理按钮在 libraryView 按钮行
   *  （index.html 静态），这里只切 active。归档管理（library:write）对只读用户隐藏按钮。
   *  ⚠️ 2026-09-26：「权限管理」页签已撤除（R-0134 ①），对应的按钮与高亮分支一并删除。 */
  function syncTabButtons(){
    const canWrite = global.hasPerm("library:write");
    const f = document.getElementById("lib_tab_files");
    const ar = document.getElementById("lib_tab_arch");
    const u = document.getElementById("lib_tab_up");
    const t = document.getElementById("lib_tab_tags");
    const cl = document.getElementById("lib_tab_clean");  // 清洗状态（显隐按 library:read，与文件列表同门槛）
    const rg = document.getElementById("lib_tab_rag");   // 清洗设置（显隐由 settings:manage 控制，见 auth.js）
    if(f) f.classList.toggle("active", global._libTab === "files");
    if(cl){
      // 清洗状态页展示的是「可见文件的进度」⇒ 与文件浏览同门槛（library:read）；
      // 「重新清洗」按钮另有 library:write 门槛，在本页内单独禁用，不隐藏整页。
      cl.classList.toggle("hidden", !global.hasPerm("library:read"));
      cl.classList.toggle("active", global._libTab === "clean");
    }
    if(ar){
      ar.classList.toggle("hidden", !canWrite);          // D-17：归档管理需 library:write
      ar.classList.toggle("active", global._libTab === "arch");
    }
    if(u) u.classList.toggle("active", global._libTab === "up");
    if(t) t.classList.toggle("active", global._libTab === "tags");
    if(rg) rg.classList.toggle("active", global._libTab === "rag");
  }

  /** 内容区骨架（页签按钮已上移至 libraryView 按钮行，卡片内不再渲染页签栏）。
   *  ⚠️ 顶部那个 `#lib_notice` 是**权限提示条的宿主**（R-0138 ①）—— 恒存在、内容由 `libNotice()`
   *     按数据请求结果填；放在这里是因为它对**所有页签**都成立（缺权限时四页都看不到东西）。 */
  function tabsHtml(){
    return `<div id="lib_notice"></div><div id="lib_tab_body"></div>`;
  }

  function renderTagPanel(){
    const main = global.$("#lib_main");
    if(!main) return;
    // 页签栏缺失时先重建（首次进入/外部直接调用时），再只填内容区
    if(!main.querySelector("#lib_tab_body")) main.innerHTML = tabsHtml();
    const body = main.querySelector("#lib_tab_body");
    if(!body) return;
    const canWrite = global.hasPerm("library:write");
    libNotice();
    const q = global._libTagQ || "";
    body.innerHTML = `
      <div class="d-flex u-g8 u-aic u-fww u-mb8">
        <b>标签管理</b>
        <span class="muted u-fs12">多棵标签树 · 根可设「单选」 · 一文件可挂多标签（跨树）</span>
        <span class="fx1"></span>
        <input type="search" id="lib_tag_q" class="libtag-q" value="${global.esc(q)}"
          placeholder="搜索标签名…" title="只显示名字含关键字的标签及其祖先链" data-act="Library.tagSearch" data-ev="input" data-args="[&quot;$value&quot;]">
        <button class="ghost sm" data-act="Library.tagFoldAll" data-args="[false]" title="展开全部子标签">全部展开</button>
        <button class="ghost sm" data-act="Library.tagFoldAll" data-args="[true]" title="折叠全部子标签">全部折叠</button>
        ${canWrite ? `<button class="sm primary" data-act="Library.tagAddRoot">+ 新建树（根标签）</button>` : ""}
      </div>
      <div id="lib_tag_qinfo" class="muted u-fs12 u-mb6"></div>
      <div class="muted u-fs12 u-mb6">灰底行 = <b>系统管理树</b>（由合同 / 物资 / 附件业务自动维护，不能手动增删改）；白底行 = 自建标签。</div>
      <div id="lib_tag_tree" class="u-be u-r8 u-p10 u-mh520 u-oa"></div>
      <div class="muted u-mt10 u-fs12">点击标签名可筛选资料列表；「+子」在树下建分类/项目叶子；圆点 ● = 叶子（可挂文件），○ = 分类节点。</div>`;
    renderTagRows();
  }

  /** 只重绘树区行（搜索输入/折叠后调用 → 工具栏与输入框不重建，保持焦点）。 */
  function renderTagRows(){
    const tree = global.$("#lib_tag_tree");
    if(!tree) return;
    const rows = tagNodeRows();
    const canWrite = global.hasPerm("library:write");
    const q = (global._libTagQ || "").trim();
    const rowsHtml = rows.map(r=>{
      const t = r.t;
      const hasKids = t.child_count > 0;
      const isRoot = t.parent_id == null;
      const collapsed = global._libTagCollapsed[t.id] && hasKids;
      const flag = isRoot
        ? `<span class="libtag-flag ${t.exclusive ? "excl" : ""}">${t.exclusive ? "单选" : "多选"}</span>`
        : "";
      const dotTitle = hasKids ? "分类节点" : "叶子标签（可挂文件，如具体项目）";
      // 搜索时折叠三角隐藏（祖先链强制展开，折叠无意义且会误导）
      const triSlot = window.Tree.tri(collapsed, hasKids && !q, 'Library.tagToggle', [t.id], `${collapsed ? "展开" : "折叠"}子标签`);
      return `
        <div class="libtag-row${t.system ? " libtag-sys" : ""}" data-tid="${t.id}" data-lvl="${r.d + 1}">
          ${triSlot}
          ${window.Tree.dot(hasKids, dotTitle)}
          <span class="libtag-name" title="${global.esc(t.name)}">
            <span class="libtag-name-txt" data-act="Library.tagSelect" data-args="${escA(JSON.stringify([(t.id)]))}">${hlName(t.name)}
              <span class="muted u-fs11">(${t.file_count}文件)</span></span>
          </span>
          ${flag}
          ${canWrite && !t.system ? `
          <button class="ghost sm u-p2x8" data-act="Library.tagAddChild" data-args="${escA(JSON.stringify([(t.id)]))}">+子</button>
          <button class="ghost sm u-p2x8" data-act="Library.tagRename" data-args="${escA(JSON.stringify([(t.id)]))}">改名</button>
          <button class="ghost sm u-p2x8" title="删除标签（子标签或已挂文件时会被拒绝）" data-act="Library.tagDelete" data-args="${escA(JSON.stringify([(t.id)]))}">删</button>` : ""}
        </div>`;
    }).join("");
    // ⚠️ 树行必须走 `Tree.rowsInto`（= innerHTML + applyIndent）—— 缩进由行上的 `data-lvl`
    //    经 CSSOM 落 `padding-left`；只写 `tree.innerHTML = …` 会让整棵树丢掉缩进。
    window.Tree.rowsInto(tree, rowsHtml || (q
      ? `<div class="muted u-p12">无匹配「${global.esc(q)}」的标签；换个关键字或清空搜索。</div>`
      // ⚠️ R-0138 ①：空树有两种成因，**必须分开说**。「暂无标签树…点击创建」只在
      //    "真的没有数据"时才对；缺权限时它是一句**错话**，还邀请人做没权限做的操作。
      : (global._libPermErr
          ? `<div class="muted u-p12">看不到标签树（缺少查看资料库的权限）。</div>`
          : `<div class="muted u-p12">暂无标签树，点击「+ 新建树（根标签）」创建</div>`)));
    const info = global.$("#lib_tag_qinfo");
    if(info){
      info.innerHTML = q
        ? `搜索「${global.esc(q)}」：显示 ${rows.length} 行（命中节点 + 祖先链）。折叠偏好未改变，清空关键字后恢复整树。`
        : "";
    }
  }

  /** 标签名命中高亮（先按命中断点切分再逐段转义，防注入）。 */
  function hlName(name){
    const q = (global._libTagQ || "").trim();
    if(!q) return global.esc(name);
    const lc = name.toLowerCase(), ql = q.toLowerCase();
    const out = []; let i = 0, p;
    while((p = lc.indexOf(ql, i)) >= 0){
      out.push(global.esc(name.slice(i, p)));
      out.push(`<mark class="libtag-hl">`, global.esc(name.slice(p, p + q.length)), `</mark>`);
      i = p + q.length;
    }
    out.push(global.esc(name.slice(i)));
    return out.join("");
  }

  /** 折叠/展开某标签的子节点（持久化到 localStorage，仅重绘树区）。 */
  function tagToggle(id){
    setCollapsed(id, !global._libTagCollapsed[id]);
    renderTagRows();
  }

  /** 树搜索：只重绘行，输入框保持焦点不重建。 */
  function tagSearch(v){
    global._libTagQ = (v || "");
    renderTagRows();
  }

  /** 全部展开/折叠（标签管理页按钮；作用于当前已加载的整棵标签森林）。 */
  function tagFoldAll(collapse){
    foldAll(global._libTags, collapse);
    renderTagRows();
  }

  /** 选中标签：切到「文件浏览」并按该标签过滤（预置单选；含其子孙）。 */
  function tagSelect(id){
    global._libBrowseSel = new Set([id]);
    global._libTab = "files";
    renderLibrary();
  }

  // ---- 标签命名弹窗（统一 openModal 风格：新建树根/分类/叶子 + 改名共用；不用浏览器原生 prompt） ----
  // _tagNameCtx = { mode:'create'|'rename', parent_id?, tag_id?, title, init, isRoot, exclusive }
  let _tagNameCtx = null;

  /** 新建树（根标签）。 */
  function tagAddRoot(){
    openTagNameModal({ mode:"create", parent_id:null, isRoot:true, exclusive:false,
      title:"新建标签树（根）", init:"", placeholder:"输入树名，如：项目" });
  }

  /** 在指定父标签下新建子标签。 */
  function tagAddChild(parentId){
    openTagNameModal({ mode:"create", parent_id:parentId, isRoot:false, exclusive:false,
      title:"新建子标签", init:"", placeholder:"分类层输入分组名；叶子输入具体项目名" });
  }

  /** 重命名标签。 */
  function tagRename(id){
    const t = (global._libTags||[]).find(x=>x.id===id);
    if(!t) return;
    openTagNameModal({ mode:"rename", tag_id:id, isRoot: t.parent_id == null,
      exclusive: !!t.exclusive, title:"重命名标签", init:t.name, placeholder:"" });
  }

  function openTagNameModal(ctx){
    _tagNameCtx = ctx;
    // 树级互斥（单选）= 建树时一次决定、创建后锁定（后端 PATCH 变更返回 400）。
    // 「新建树」可勾选；「重命名（根）」只读回显当前状态，避免误导可再切换。
    const exclNewRoot = ctx.isRoot && ctx.mode === "create";
    const exclHint = ctx.isRoot
      ? (exclNewRoot
          ? "⚠️ 单选/多选选定后不可更改，如需变更请重建该树"
          : `⚠️ 该树创建时已定为${ctx.exclusive ? "单选" : "多选"}，不可更改；如需变更请重建该树`)
      : "";
    const exclBlock = ctx.isRoot ? `
      <div class="u-mt12">
        <label class="u-df u-aic u-g8 u-fw400 ${exclNewRoot ? "u-cp" : "u-cna"}">
          <input type="checkbox" id="lib_tagexcl_ck" ${ctx.exclusive ? "checked" : ""} ${exclNewRoot ? "" : "disabled"} class="u-wauto">
          互斥（单选）树：一个文件在该树内只能挂一个标签（适合「项目树」——叶子=各项目）
        </label>
        <div class="libtag-lockhint">${exclHint}</div>
      </div>` : "";
    global.openModal(`<div class="sec-title">${global.esc(ctx.title)}</div>
      <label>标签名称</label>
      <input id="lib_tagname_input" maxlength="80" value="${global.esc(ctx.init||"")}"
             placeholder="${global.esc(ctx.placeholder||"")}" class="u-w100 u-bbb">
      ${exclBlock}
      <div class="d-flex u-g10 u-mt14">
        <button class="sm" data-act="Library.tagNameSave">保存</button>
        <button class="ghost sm" data-act="closeModal">取消</button>
      </div>
      <div id="lib_tagname_err" class="err"></div>`);
    const inp = global.$("#lib_tagname_input");
    if(inp){ inp.focus(); inp.select(); }
  }

  /** 命名弹窗的保存：按 _tagNameCtx 模式走 POST（新建）或 PATCH（改名）。 */
  async function tagNameSave(){
    const ctx = _tagNameCtx;
    if(!ctx) return;
    const errEl = global.$("#lib_tagname_err");
    const inp = global.$("#lib_tagname_input");
    const ck = global.$("#lib_tagexcl_ck");
    const name = (inp ? inp.value : "").trim();
    if(!name){ if(errEl) errEl.textContent = "名称不能为空"; return; }
    const exclusive = ctx.isRoot ? !!(ck && ck.checked) : undefined;
    try{
      if(ctx.mode === "rename"){
        // exclusive 创建后锁定：改名仅提交 name（根节点 checkbox 只读回显，不再参与提交）。
        if(name === ctx.init){ global.closeModal(); return; }
        await global.api("/library-tags/"+ctx.tag_id, { method:"PATCH", body: JSON.stringify({ name }) });
        global.toast("已保存", true);
      }else{
        const body = { name, parent_id: ctx.parent_id };
        if(exclusive !== undefined) body.exclusive = exclusive;   // 仅建根时携带
        await global.api("/library-tags", { method:"POST", body: JSON.stringify(body) });
        global.toast("标签已创建", true);
      }
      global.closeModal();
      await loadTags();
      renderTagPanel();
    }catch(e){ if(errEl) errEl.textContent = e.message || e; }
  }

  /** 删除标签（统一 confirmDialog 确认）。 */
  async function tagDelete(id){
    const t = (global._libTags||[]).find(x=>x.id===id);
    if(!t) return;
    const ok = await global.confirmDialog(`删除标签「${t.name}」？有子标签或被文件使用将被拒绝。`);   // F6-12：confirmDialog 内部已 esc，勿二次转义
    if(!ok) return;
    try{
      await global.api("/library-tags/"+id, { method:"DELETE" });
      global.toast("标签已删除", true);
      delete global._libTagCollapsed[id];   // 清理折叠残留
      saveFold();
      await loadTags();
      renderTagPanel();
    }catch(e){ global.toast("删除失败：" + (e.message || e)); }
  }

  // ---------- 文件浏览 ----------
  /** 资料库主入口：同步按钮行页签高亮 + 渲染内容区（#lib_tab_body）。 */
  async function renderLibrary(){
    const main = global.$("#lib_main");
    if(!main) return;
    syncTabButtons();
    main.innerHTML = tabsHtml();
    libNotice();          // R-0138 ①：把上次数据请求的结果（缺权限？）先铺出来
    // 清洗设置页（原「合同管理 → 系统设置」的 embedding 向量化配置）：门槛 settings:manage，
    // 与服务端 /settings/embedding 的权限码一致。⚠️ **刻意放在 library:read 门槛之前** ——
    // 「能否改清洗配置」与「能否读资料库」是两件事（与 acl 页同理）。
    if(global._libTab === "rag"){
      const body = main.querySelector("#lib_tab_body");
      if(!global.hasPerm("settings:manage")){
        if(body) body.innerHTML = `<div class="muted u-p24">无权限修改清洗设置（需要 settings:manage）</div>`;
        return;
      }
      if(body && global.Settings && global.Settings.renderSettingsPage){
        await global.Settings.renderSettingsPage(body);
      }else{
        if(body) body.innerHTML = `<div class="muted u-p20">设置模块未加载（settings.js）</div>`;
      }
      return;
    }
    // ⚠️ 2026-09-26（R-0134 ① 第三批）：「权限管理」页签已撤除，配置入口 = 用户管理 → ③ 资源授权
    //    （原分支调 LibraryAcl.renderAcl；library_acl.js 已退役删除）。
    //    资料库侧**保留**「不要求 library:read」这一门槛口径 —— 它现在由 users_acl.js 承担。
    // 文件上传页：门槛 library:write（模块内判；标签树读取走 library 可见性）
    if(global._libTab === "up"){
      const body = main.querySelector("#lib_tab_body");
      if(body && global.LibraryUp && global.LibraryUp.renderUp){
        await global.LibraryUp.renderUp(body);
      }else{
        if(body) body.innerHTML = `<div class="muted u-p20">上传模块未加载（library_upload.js）</div>`;
      }
      return;
    }
    // 归档管理页（D-17）：门槛 library:write（library_arch.js 内再判一次兜底）
    if(global._libTab === "arch"){
      const body = main.querySelector("#lib_tab_body");
      if(!global.hasPerm("library:write")){
        if(body) body.innerHTML = `<div class="muted u-p24">无权限管理归档（需要 library:write）</div>`;
        return;
      }
      if(body && global.LibraryArch && global.LibraryArch.renderArch){
        await global.LibraryArch.renderArch(body);
      }else{
        if(body) body.innerHTML = `<div class="muted u-p20">归档管理模块未加载（library_arch.js）</div>`;
      }
      return;
    }
    if(!global.hasPerm("library:read")){
      // 🔴 R-0138 ①（2026-09-26）：这里是**页面级**真门槛 —— 四类读页签（文件浏览 / 标签管理 /
      //    清洗状态 / 归档）都要 `library:read`，所以缺它时统一在这里说清。
      //    ⚠️ 事实更正：这道门槛**一直存在**，所以"标签页显示成「暂无标签树…点击创建」"那条路
      //       **本来就到不了**（见 R-0138 备注）。本次真正补的是**文案**（"缺什么 + 找谁"，
      //       旧文案只有「无权限访问资料库」，看完仍不知道该做什么）+ 把它同时铺到顶部提示条
      //       （页签切换后仍在，不会被下一次渲染冲掉）。
      global._libPermErr = "缺少查看资料库的权限，因此这里看不到文件与标签。";
      libNotice();
      const body = main.querySelector("#lib_tab_body");
      if(body) body.innerHTML = `<div class="muted u-p24">当前账号没有查看资料库的权限。</div>`;
      return;
    }
    // 清洗状态页（2026-09-18）：门槛 library:read —— 与服务端同源（/ingest/files 只返回
    // 当前用户可见的附件，且汇总也按可见范围算）。「重新清洗」需 library:write，页内单独禁用。
    if(global._libTab === "clean"){
      const body = main.querySelector("#lib_tab_body");
      if(body && global.IngestStatus && global.IngestStatus.render){
        await global.IngestStatus.render(body);
      }else{
        if(body) body.innerHTML = `<div class="muted u-p20">清洗状态模块未加载（ingest_status.js）</div>`;
      }
      return;
    }
    if(global._libTab === "tags"){
      await loadTags();
      renderTagPanel();
      return;
    }
    // 文件浏览（默认页签）：左标签树多选 + 右文件列表 + 预览抽屉（library_browse.js）
    const body = main.querySelector("#lib_tab_body");
    if(!body) return;
    if(global.LibraryBrowse && global.LibraryBrowse.renderBrowse){
      await global.LibraryBrowse.renderBrowse(body);
    }else{
      body.innerHTML = `<div class="muted u-p20">浏览模块未加载（library_browse.js）</div>`;
    }
  }

  function setTab(tab){
    global._libTab = tab;
    renderLibrary();
    syncTabCurrent();   // R-0288：`.active` 由 renderLibrary 逐 id 切换，这里统一同步 aria-current
  }

  global.Library = { renderLibrary, setTab, libNotice,
    loadTags, renderTagPanel, renderTagRows, tagToggle, tagSearch, tagFoldAll,
    tagSelect, tagAddRoot, tagAddChild, tagRename,
    tagNameSave, tagDelete,
    // 大树支持：折叠存储对上传页/浏览页/归档页也开放，各页共用同一份偏好
    foldMap: () => global._libTagCollapsed, setCollapsed, foldAll };
})(window);