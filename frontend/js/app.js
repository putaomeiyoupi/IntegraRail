/* app.js —— 入口装配
   按设计文档 §7.10：所有「DOMContentLoaded 后启动」的逻辑集中于此，板块文件顶层不写 document.addEventListener。
   此处承载：enterApp / showPortal / showMain / showLibrary / showUserManage / closeAllColFilterPops / switchTab（原内联入口）+ 悬浮滚动条初始化。 */
(function (global) {
  'use strict';
async function enterApp(){
  // 登录成功后：默认进入门户页（Q1：每次登录先见门户）
  $("#loginView").classList.add("hidden");
  $("#userbox").classList.remove("hidden");
  applyUserBadge();
  showPortal();
  // 🔴 浏览器历史集成（2026-12-02）：**必须**在 showPortal 之后。
  //    `Nav.init()` 内部会读 hash 做一次性恢复（刷新时若 hash 指向主界面/资料库，
  //    这里会再切一次视图）；放在之前会被随后的 showPortal 覆盖掉。
  //    失败不得影响登录流程 —— 历史集成是体验增强，不是登录前置条件。
  try{ global.Nav && global.Nav.init(); }catch(e){ console.warn("历史集成初始化失败", e); }
}

/** 隐藏所有顶层视图，仅显示指定者（视图级路由）。
 *
 *  `opts.fromNav === true` = 由浏览器历史恢复调用（nav_history.js::restore）：
 *  此时不再写历史，否则「后退」会变成「后退 + 新压一条」，历史栈无限增长。 */
/** 顶层视图 ID 全量清单（F1-02）：`_showView` 与 `auth.logout()` 共用一份 ——
 *  此前两处各写一份清单，登出漏隐藏 warehouseView/materialView/assetView。 */
const VIEW_IDS = ["loginView","portalView","mainView","libraryView","userManageView","commissioningView","warehouseView","materialView","assetView"];

function _showView(id, opts){
  // ⚠️ 新增独立视图必须登记到 VIEW_IDS，否则 _showView 只显示目标、不隐藏旧视图 ⇒ 两页叠加
  VIEW_IDS.forEach(v=>{
    const el=document.getElementById(v); if(el) el.classList.add("hidden");
  });
  const el=document.getElementById(id); if(el) el.classList.remove("hidden");
  // 合同详情只读态（body.ro-contract 隐藏 [data-write]）不得跨视图残留：
  // 从只读合同详情切到门户/资料库/仓库后，别处按钮不能继续被吃掉。
  document.body.classList.remove("ro-contract");
  // 「返回门户」按钮：仅非门户视图时显示（门户内隐藏，避免冗余）
  const homeBtn=document.getElementById("btn-gohome");
  if(homeBtn) homeBtn.classList.toggle("hidden", id==="portalView");
  // 🔴 视图切换**统一收口**列筛选浮层（2026-10-25 用户实报：从合同明细切到资料库后浮层残留）。
  //    根因：三个浮层是 `index.html` 里 body 直属的 `<div class="pop">`，
  //    **不随面板 innerHTML 重建而消失**；此前只有 `switchTab` 收口，
  //    `showLibrary` / `showPortal` / `showMain` / 门户卡片这些入口**全部漏掉**。
  //    ⇒ 收口下沉到本函数（一切视图切换的公共出口），不再要求每个入口自己记得调。
  //    ⚠️ 必须 try/catch：三个模块可能尚未懒加载，抛错会把整个视图切换带崩。
  try{ closeAllColFilterPops(); }catch(e){}
  // 🔴 同理收口确认浮层（2026-10-25）：`confirmOverlay` 挂 body、不随视图重建消失。
  //    强制关闭时内部按「取消」resolve(false)，保证 `await confirmOverlay(...)` 的调用方
  //    不会永远挂起（否则删除流程会静默卡死，且没有任何日志）。
  try{ global.Common && global.Common.closeConfirm && global.Common.closeConfirm(); }catch(e){}
  // 🔴 同理收口分类悬停提示（2026-10-25）：它挂 body、只靠 `mouseleave` 收起，
  //    切视图时鼠标不会触发那个事件 ⇒ 提示框会留在新页面上。
  try{ global.Matching && global.Matching.hideCateHover && global.Matching.hideCateHover(); }catch(e){}
  // 视图中不含滚动条容器时仍重建页面级悬浮滚动条（内容超长可滚）
  try{ ovMountAll(); }catch(e){} 
  // 🔴 浏览器历史（2026-12-02）：视图切换写 history.state —— 这是「后退不再被踢出应用」的
  //    唯一收口点。放在函数末尾是因为前面任何一步抛错都不该吞掉历史记录（否则界面已切换、
  //    历史还停在旧视图，后退会错乱）。见 nav_history.js 文件头。
  try{ if(!(opts && opts.fromNav) && global.Nav) global.Nav.onView(id); }catch(e){}
}

/** 门户页：渲染四个模块入口按钮（按模块级权限显隐）。 */
function showPortal(){
  _showView("portalView");
  const perms=myPerms();
  const has=code=>perms.indexOf(code)>=0;
  // 顺序（2026-12-16 用户定）：3 列 × 3 行 —— 合同、调试、资料 / 仓库、物资、实物 / 用户。
  const cards=[
    // 合同管理：有任一模块级权限即可进（一级权限）；实际进入后由二级权限控制操作
    { code:"module:contract", label:"合同管理", desc:"供货/采购合同 · 匹配 · 往来 · 物资 · 追溯", icon:"📑",
      act:()=>{ showMain(); } },
    // 调试管理（v2.1）：双树台账 + 模板 + 统计 + 节点级 ACL
    { code:"module:commissioning", label:"调试管理", desc:"项目台账 · 逐项调试 · 模板 · 统计 · 授权", icon:"🔧",
      act:()=>{ showCommissioning(); } },
    { code:"module:library", label:"资料库", desc:"项目资料 · 文档管理 · 标签检索", icon:"📚",
      act:()=>{ _showView("libraryView"); Library.renderLibrary(); } },
    // 仓库管理（2026-11-05）：库存台账 + 出入库 + 调拨 + 盘点 + 仓库档案
    { code:"module:warehouse", label:"仓库管理", desc:"库存总览 · 出入库 · 调拨 · 盘点 · 仓库档案", icon:"🏬",
      badge:"warehouse", act:()=>{ showWarehouse(); } },
    // 物资主数据（2026-12-02，R-0291 P1-B）：从合同页签拆出的独立入口。
    //   判据是 module:material（第 31 码），与其余四模块同构；不再借用 module:contract。
    //   ⚠️ desc 只写**本模块内**的功能：编码规则在「编号规则」页（tab-numbering，contract 主视图内，
    //      仅管理员可见），不在物资主数据里 —— 写在这里会让用户进来找不到（R-0365）。
    { code:"module:material", label:"物资主数据", desc:"物料档案 · 套件组成 · 导入导出", icon:"📦",
      act:()=>{ showMaterial(); } },
    // 实物码（2026-12-13，R-0375）：从「仓库管理」的页签提升为独立模块。
    //   它查的不是单据而是**一台设备**：采购来源 → 入库 → 出库 → 交付 →（将来）调试。
    //   🔴 准入码刻意用 `warehouse:read`（= 页面数据真正的闸门，`/warehouse/assets*` 就是它），
    //      不新造 `module:asset` / `asset:read`：那两个码此刻没有任何独立闸门可守，
    //      加进目录只会变成「可勾但不生效」的误导项（与 2026-09-11 撤掉 payment:* 同一判据）。
    //      等调试侧真的有了「按码关联调试记录」的端点、并且出现了「只有调试权限」的用户，
    //      再把它拆成 module:asset + asset:read（届时闸门 = require_any(asset:read, warehouse:read)），
    //      那才是真正的第二道门，不是现在先占位。
    { code:"warehouse:read", label:"实物码", desc:"扫码查一台 · 全生命周期 · 标签打印", icon:"🔖",
      act:()=>{ showAsset(); } },
    // 用户管理：仅 admin（user:manage）。承载账号资料 / 权限 / 资源授权 / 权限模板四个子页签。
    //   ⚠️ 合同管理侧的「用户与权限」入口已随 R-0132 收口撤除 ⇒ 本卡片是权限配置的**唯一**入口。
    { code:"user:manage", label:"用户管理", desc:"账号 · 权限 · 资源授权 · 模板", icon:"👥",
      act:()=>{ showUserManage(); } },
  ];
  const html=cards.filter(c=>has(c.code)).map(c=>`
    <div class="card portal-card"
         data-act="App._portalAct" data-args="[&quot;$el&quot;]" data-idx="${cards.indexOf(c)}">
      <div class="portal-ico">${c.icon}</div>
      ${c.badge ? `<span class="portal-badge" data-badge="${c.badge}"></span>` : ""}
      <div class="u-mt10 fw600 u-fs15">${c.label}</div>
      <div class="muted u-sub-note">${c.desc}</div>
    </div>`).join("");
  document.getElementById("portalGrid").innerHTML=html;
  // 存卡片动作表，供 _portalAct 分发（避免在 HTML 里内联复杂函数引用）
  global.__portalActs=cards;
  // 仓库卡片角标：待过账草稿总数。自动生成只消灭「漏记」，不解决「漏过账」，
  // 所以必须在门户上就能看见，而不是等人主动进仓库页才发现。
  if(has("module:warehouse")) fillWarehouseBadge();
}
async function fillWarehouseBadge(){
  try{
    const ov = await api("/warehouse/overview");
    const n = (ov.pending_inbound||0) + (ov.pending_outbound||0);
    const el = document.querySelector('[data-badge="warehouse"]');
    if(el && n) el.textContent = String(n);
  }catch(e){ /* 无权限 / 网络失败：不显示角标即可，不打扰用户 */ }
}
/** 门户卡片点击分发（由 onclick 触发，取 data-act 下标执行对应动作）。 */
function _portalAct(el){
  const i=+(el.getAttribute("data-idx")||"-1");
  const acts=global.__portalActs||[];
  const a=acts[i]; if(a&&a.act) a.act();
}

/** 主界面（合同管理）：从门户进入。 */
function showMain(){
  _showView("mainView");
  // 看板：**不在这里 try/catch**（R-0139，2026-09-26）—— `loadDashboard` 是 async，
  // 这里的 try 抓不到它的异步失败（此前那句 `console.warn` 实际只在**同步**抛错时才响，
  // 而 `await api()` 的失败是异步的 ⇒ 等于从没提示过）。失败状态由 kanban.js 自己写进 `#dashboard`。
  Kanban.loadDashboard();
  if(isAdminUser()) Numbering.maybeShowNumberingBanner();
  switchTab("supply");
}

/** 资料库独立页（门户→资料库进入；非合同管理界面的 tab）。 */
function showLibrary(){
  _showView("libraryView");
  Library.renderLibrary();
}

/** 调试管理独立页（门户→调试管理进入；v2.1）。
 *  v2.6 S10：commissioning.js（121KB）首屏不下载，进入本页时由 common.js 的 lazyLoad
 *  动态加载并 await；与 IIFE 全局命名空间 + 加载顺序即依赖顺序约束兼容（被依赖的
 *  users / users_acl 等模块已同步就绪）。onclick 调 App.showCommissioning
 *  不 await → fire-and-forget OK。 */
async function showCommissioning(){
  _showView("commissioningView");
  // 审计 P1-4：懒加载失败时给出可见提示并中止（旧写法会继续调 Commissioning.render() → 白屏）
  try{ await global.lazyLoad("/ui/js/commissioning.js"); }
  catch(e){ toast("调试管理模块加载失败，请检查网络后重试"); return; }
  await Commissioning.render();   // F3-03：等首个页签渲染落定再返回（防与后续 setTab('print') 竞态）
}

/** 用户管理页（门户→用户管理进入；仅 admin 即 user:manage 可见入口）。
 *  四个子页签：① 账号管理（账号资料 / 启停 / 改密 / 删除）
 *             ② 权限（逐用户两层权限 + 按模板填充，Users.up* / ed* 系列）
 *             ③ 资源授权（三段资源级 ACL，UsersAcl）
 *             ④ 权限模板（模板本体，与 ② 共用同一套两层编辑器）
 *  ⚠️ 四处旧入口已**全部撤除**（R-0132 + 第三批 R-0142 ① / R-0134 ① / R-0135 ①，均 2026-09-26）
 *     ⇒ 权限配置只有本页一个入口；后端端点与权限码一字未动。 */
function showUserManage(){
  _showView("userManageView");
  // 进入用户管理时默认切回「账号管理」页签（避免上次的权限页签残留）
  if(Users.setSubTab) Users.setSubTab("accounts");
  Users.listUsers();
}

/** 关闭三处列筛选浮层。
 *
 *  ⚠️ **自 2026-10-25 起本函数已降级为「双保险」，不再是必需的一环**：
 *  浮层节点改为挂进 `#panel` 内（`col_filter.js::_popEl`）⇒ **面板一重建、浮层就随之销毁**，
 *  这是结构性保证，不依赖任何调用点。
 *  ⇒ **新增页面 / 新增入口时不需要再往这里补调用**；也不要按"枚举收口点"的旧范式继续加
 *  （用户 2026-10-25 明确否决过这种改法：「6 个会不会变成 7 个 8 个」）。
 *  现存调用点保留是为了覆盖"面板内容不重建、但浮层不该继续显示"的边缘情况，幂等且零成本。 */
function closeAllColFilterPops(){
  // ⚠️ 逐个判存在 + try/catch（2026-10-25）：三个模块**可能尚未懒加载**。
  //    本函数现在挂在 `_showView` 上（每次视图切换都跑）⇒ 裸调用一旦抛 TypeError，
  //    会让整次页面切换失败（比"浮层残留"严重得多）。
  try{ ContractSupply && ContractSupply.closeColFilterPop && ContractSupply.closeColFilterPop(); }catch(e){}
  try{ ContractPurchase && ContractPurchase.closePurColFilterPop && ContractPurchase.closePurColFilterPop(); }catch(e){}
  try{ Materials && Materials.closeMatColFilterPop && Materials.closeMatColFilterPop(); }catch(e){}
  // 🔴 2026-10-20：原此处还收口「模板项所属阶段多选浮层」（`Commissioning.tplItemStageClose`）
  //   —— 阶段归属改成矩阵勾选表后该浮层已删除，这里**不再有调试模块的悬浮层**。
  //   ⚠️ 别把裸调用加回来：三处列筛选浮层各有归属，本函数只管它们。
}
async function switchTab(tab){
  // 🔴 浏览器历史（2026-12-02）：tab 也进历史 ⇒ 后退能从「采购」回到「供货」。
  //    与 `_showView('mainView')` 的写入由 nav_history.js 的微任务合并成一条记录，
  //    不会压出「tab=null」的垃圾条目。
  try{ global.Nav && global.Nav.onTab(tab); }catch(e){}
  closeAllColFilterPops();
  // 合同详情的只读态不得跨页签残留（详见 index.css 的 body.ro-contract 规则）
  document.body.classList.remove("ro-contract");
  // ⚠️ 作用域限定 `#mainView`（R-0288 顺带修）：原先是全文档 `.tab` ——
  //    会把**资料库 / 用户管理的页签** active 一并抹掉（它们没有 `data-tab`），
  //    表现为"切一次主模块、回到那些页面高亮全丢"。做 aria-current 同步前必须先算对当前项。
  document.querySelectorAll("#mainView .tab").forEach(t=>t.classList.toggle("active",t.dataset.tab===tab));
  syncTabCurrent();
  if(tab==="supply")return ContractSupply.listSupply();
  if(tab==="purchase")return ContractPurchase.listPurchase();
  if(tab==="paymatch")return Matching.listPayMatch();
  if(tab==="party")return Parties.listParties();
  if(tab==="trace")return Trace.showTrace();
  // v2.6 S10：print.js（57KB）首屏不下载；进入「打印模板管理」tab 时再付。async 函数
  //   可在 if 内 await（与后续 return 分两行），调用方不 await 也能正常工作。
  if(tab==="printmanage"){
    // 审计 P1-4：同上，懒加载失败给出可见提示而非白屏
    try{ await global.lazyLoad("/ui/js/print.js"); }
    catch(e){ toast("打印模板模块加载失败，请检查网络后重试"); return; }
    return Print.renderPrintManage();
  }
  // ⚠️ 「审计查询」不再是本视图的页签 —— 2026-09-26 已迁入「用户管理 → 审计查询」子页签
  //    （`users.js::setSubTab` → `Audit.renderAuditCenter("#um_audit")`）。原 `#tab-audit` 页签与
  //    这里的 `switchTab("audit")` 分支一并撤除；**勿加回**（加了会渲染进 `#panel`，与那页的实际容器不符）。
  if(tab==="numbering")return Numbering.renderNumberingPage();
  // ⚠️ 原「系统设置」（embedding 服务配置）tab 已**迁至资料库**页签 —— 见 index.html 的
  //    `#lib_tab_rag` + `Library.setTab('rag')`（它属资料库域，不属合同管理）。
}

  /** 物资主数据独立页（门户→物资主数据进入；2026-12-02 从合同页签拆出，R-0291 P1-B）。
   *  与仓库同款：materials.js 首屏不下载，进入本页时动态加载并 await。
   *  ⚠️ 渲染目标是 `#materialPanel`（见 index.html 与 materials.js::_matRoot），
   *     不能复用合同主面板 `#panel` —— 两个视图的 id 不能重复。 */
  async function showMaterial(){
    _showView("materialView");
    try{ await global.lazyLoad("/ui/js/materials.js"); }
    catch(e){ toast("物资主数据模块加载失败，请检查网络后重试"); return; }
    await Materials.listMaterials();
  }

  /** 仓库管理独立页（门户→仓库管理进入；2026-11-05）。
   *  与调试管理同款懒加载：warehouse.js 首屏不下载，进入本页时动态加载并 await。
   *  `tab` 可选：传了就直落该页签（合同页跳单据详情用），省掉默认页的一次多余渲染。 */
  async function showWarehouse(tab){
    _showView("warehouseView");
    try{ await global.lazyLoad("/ui/js/warehouse.js"); }
    catch(e){ toast("仓库管理模块加载失败，请检查网络后重试"); return; }
    // H8：带页签直跳也要先走和 render() 相同的初始化（canRead + ensureBase），
    //     否则从合同页首次跳转时仓库/物资/库位基础数据未加载、下拉为空。
    if(tab && typeof Warehouse.setTab === "function"){
      if(typeof Warehouse.ensureReady === "function" && await Warehouse.ensureReady()){
        return await Warehouse.setTab(tab);
      }
      return;
    }
    await Warehouse.render();
  }

  /** 实物码独立页（门户→实物码进入；2026-12-13 从「仓库管理 → 实物码台账」页签拆出，R-0375）。
   *
   *  `pre` 可选 = `{ material_id, warehouse_id, code }` —— 仓库页里「按这件物资看它的码」跳过来时
   *  带着预筛条件，省掉用户重新选物料/仓库这一步。
   *  懒加载口径与仓库页一致：asset.js 首屏不下载，进本页时再付。
   *  ⚠️ 失败必须 toast 后中止（同 commissioning/warehouse）：否则 Asset 未定义 → 白屏。 */
  async function showAsset(pre){
    _showView("assetView");
    try{ await global.lazyLoad("/ui/js/asset.js"); }
    catch(e){ toast("实物码模块加载失败，请检查网络后重试"); return; }
    await global.Asset.render(pre);
  }

  /** 从合同页跳到某张仓库单据的详情（**常驻入口**）。
   *
   *  ⚠️ 为什么放在 App 而不是 `Warehouse.gotoDoc`：`warehouse.js` 是懒加载的，
   *  合同页首次打开时 `Warehouse` 命名空间还不存在，`data-act="Warehouse.xxx"`
   *  会被 inline-events 判成「目标不存在」而**静默失败**（控制台一条 error，界面无反应）。
   *  这正是「仓库单号」列长期恒为空却没人发现跳转是坏的的原因 —— 空值让按钮根本不渲染。
   *  常驻模块负责先 `showWarehouse()`（内部已经 await 懒加载），再委派给 Warehouse。
   */
  async function gotoWarehouseDoc(tab, id){
    await showWarehouse(tab);
    if(!id) return;
    const W = global.Warehouse;
    const opener = W && {
      inbound: W.openInboundDetail,
      outbound: W.openOutboundDetail,
      transfer: W.openTransferDetail,
    }[tab];
    if(typeof opener === "function") await opener(id);
  }

  // `_showView` 导出给 nav_history.js::restore 用（按历史重建视图；不对外称作 API，
  // 前缀下划线即"仅限内部调用"——业务代码请走 showMain/showLibrary 等具名入口）。
  global.App = { VIEW_IDS, enterApp, showPortal, showMain, showLibrary, showCommissioning, showWarehouse, showMaterial, showAsset, showUserManage, gotoWarehouseDoc, _portalAct, closeAllColFilterPops, switchTab, _showView };

  /** 版本提示（2026-10-24）：header 副标题显示**当前运行中后端**的版本号。
   *
   *  数据源 = `GET /healthz` 的 `version` 字段（运行时真源）。
   *  ⚠️ **禁止在前端硬编码版本号**：发版时 `VERSION` 与 `app/main.py` 两处由 version_gate
   *     钉齐，前端再抄一份必然漂移（本仓对「双真源」的既有教训）。而且这里要显示的正是
   *     「这台服务器跑的是哪版」—— 部署诊断场景下，前端静态值反而是错的答案。
   *  ⚠️ 用**同源裸 fetch**，不走 `api()` 封装：后者会注入 JWT 并在 401 时 toast + 登出，
   *     登录页（尚未登录）不适用。失败静默保持「—」，绝不让版本提示影响登录流程。
   *  ⚠️ `/healthz` 刻意不返回 environment 等运行形态信息（P2 安全口径），故这里只显示版本。 */
  function fmtAppVersion(v){
    // 2026-12-17：内部修订号 `X.Y.ZrN` 在 UI 上显示为 `X.Y.Z rN`（rN 前补空格，避免拥挤）；
    // 只改展示，VERSION / app/main.py / /healthz 仍保持 `X.Y.ZrN`（version_gate 解析口径不变）。
    // ⚠️ 正则刻意不用捕获组（`/r\d+$/i` 而非 `/r(\d+)$/i`）：tests/test_wh_audit_ui.py 的词法
    //    投影器不解析正则，body 出现 `r(` 会被当成 `ident(` 调用形态触发 fail-loud 守卫。
    const s = String(v == null ? "" : v).trim();
    if(!s) return "";
    const m = s.match(/r\d+$/i);
    return m ? "v" + s.slice(0, m.index) + " " + m[0] : "v" + s;
  }
  function showAppVersion(){
    const el = document.getElementById("appVersion");
    if(!el) return;
    fetch("/healthz", { headers: { "Accept": "application/json" } })
      .then(r => (r.ok ? r.json() : null))
      .then(d => { const t = fmtAppVersion(d && d.version); if(t) el.textContent = t; })
      .catch(() => {});
  }

  /** 刷新后恢复登录态（2026-10-28 多端审计 A6）。
   *
   *  令牌存 sessionStorage（见 auth.js doLogin）：同标签页刷新/前进后退保持登录，关标签即失效。
   *  恢复时必须**先验证再进主界面** —— 否则过期令牌会把用户带进一个处处 401 的空壳页面。
   *  ⚠️ 用裸 fetch 而非 api()：api() 的 401 分支会 toast「登录已失效」并 logout，
   *     在页面刚打开、用户并未操作时弹这句是噪音，也会与登录页抢焦点。
   *  ⚠️ 媒体令牌不持久化（5 分钟短效），恢复后立即换一枚新的，避免 <img> 回落到主令牌进 URL。
   */
  async function tryRestoreSession(){
    let t = "";
    try{ t = sessionStorage.getItem("ssr_token") || ""; }catch(e){ return; }  // 隐私模式禁用存储：保持原行为（显示登录页）
    if(!t) return;
    const A = global.A;
    A.token = t;
    try{
      const r = await fetch(A.base + "/auth/me", { headers:{ "Authorization":"Bearer " + t } });
      if(!r.ok) throw new Error("401");
      A.user = await r.json();
    }catch(e){
      // 只把「令牌不可用」当作失败；网络抖动也按未登录处理（与登录页语义一致，不残留假登录态）。
      A.token = null; A.user = null;
      try{ sessionStorage.removeItem("ssr_token"); }catch(_e){}
      return;
    }
    // ⚠️ 进主界面单独 try：UI 装配异常不该反过来把刚验证通过的令牌清掉
    //    （否则一次前端渲染报错会把用户反复踢回登录页，且看不出原因）。
    try{ global.renewMediaToken && global.renewMediaToken(); }catch(e){}
    try{ enterApp(); }catch(e){ console.warn("进入主界面失败", e); }
  }

  function boot() {
    // 原内联脚本尾部两行顶层语句，迁移到入口统一执行（此时 document.body 已就绪）
    if (typeof ovMountAll === "function") ovMountAll();
    try{ showAppVersion(); }catch(e){ console.warn("版本提示填充失败", e); }
    // 刷新恢复登录态（异步、失败静默回到登录页）：必须放在 DOM 就绪之后。
    try{ tryRestoreSession(); }catch(e){ console.warn("登录态恢复失败", e); }
    try {
      // P2-1（review_perf_login §4 P2）：MutationObserver 回调直接是 ovMountAll，而
      // ovMountAll 对每个 .tbl-scroll 做 querySelectorAll + 触碰滚动几何（强制同步重排）。
      // 表格页 innerHTML 重建会在一帧内产生**多次** childList 变更（清空 + 逐段插入），
      // 每次都同步重排 → 布局抖动（长表格渲染时更明显）。
      // 修法：rAF 合并——一帧内多次变更只跑一次 ovMountAll；先注册 observer、在回调里
      // 置 pending 标志，rAF 回调再清标志执行，天然合并同帧变更。
      let _ovPending = false;
      const _ovSchedule = () => {
        if (_ovPending) return;
        _ovPending = true;
        requestAnimationFrame(() => { _ovPending = false; ovMountAll(); });
      };
      new MutationObserver(_ovSchedule).observe(document.body, { childList: true, subtree: true });
    } catch (e) { console.warn("ovMountAll observer 注册失败", e); }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(window);
