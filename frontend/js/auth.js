// auth.js —— 登录 / 登出 / 当前用户态（阶段1 T01 抽取）
// 设计见 docs/system_design_frontend_modularization.md
// 依赖 common.js（window.A / window.$ / window._defaultApiBase）、http.js（window.api / window.renewMediaToken）。
// enterApp 来自 app.js（namespace App.enterApp）；hideNumberingBanner 来自 numbering.js。
(function (global) {
  'use strict';

  async function doLogin(){
    const _raw = global.$("#apiUrl").value.trim().replace(/\/$/, "");
    const A = global.A;
    A.base = _raw || global._defaultApiBase();
    const u = global.$("#username").value.trim(), p = global.$("#password").value;
    global.$("#loginErr").textContent = "";
    // v2.6 S5c（评审 §1.2 感知卡顿）：登录按钮立即 loading 态，消除 ~200ms「点了没反应」
    // 的感官卡顿（bcrypt 193ms + 冷启动开销 ~200ms 期间用户视觉上无反馈）。
    // 取触发本函数的按钮（document.activeElement = 点击的「登录」按钮），按需可被内联
    // `data-act="doLogin"` / `addEventListener` 两种入口触发。try/finally 保证恢复——
    // 异常 / 401 / 网络错误都会恢复按钮（不能因登录失败把按钮永久锁死）。
    const _btn = document.activeElement;
    const _btnWasDisabled = _btn && _btn.tagName === "BUTTON" ? _btn.disabled : false;
    const _btnOrigText = _btn && _btn.tagName === "BUTTON" ? _btn.textContent : "";
    if (_btn && _btn.tagName === "BUTTON") {
      _btn.disabled = true;
      _btn.textContent = "登录中…";
    }
    try{
      const res = await fetch(A.base + "/auth/login", { method:"POST",
        headers:{ "Content-Type":"application/x-www-form-urlencoded" },
        body: new URLSearchParams({ username:u, password:p }) });
      if(!res.ok){
        // 按状态码分流（2026-10-28 审计 A4）：此前任何非 2xx 都显示「用户名或密码错误」——
        // 429（IP 频控）被说成密码错，用户会继续重试，把窗口越拖越长。
        let detail = "";
        try{ const b = await res.json(); detail = (b && b.detail) || ""; }catch(e){ /* 非 JSON 响应 */ }
        if(res.status === 401) global.$("#loginErr").textContent = "用户名或密码错误";
        else if(res.status === 429) global.$("#loginErr").textContent = detail || "登录尝试过于频繁，请稍后再试";
        else if(res.status === 422) global.$("#loginErr").textContent = detail || "请输入用户名与密码";
        else if(res.status >= 500) global.$("#loginErr").textContent = "服务暂时不可用，请稍后重试";
        else global.$("#loginErr").textContent = detail || ("登录失败（" + res.status + "）");
        return;
      }
      const j = await res.json(); A.token = j.access_token;
      // 同标签页刷新保持登录（2026-10-28 多端审计 A6）：令牌放 **sessionStorage** 而非
      // localStorage —— 刷新/前进后退不掉线，关掉标签页即失效，且**不跨标签页共享**
      // （共享电脑上两个标签登录不同账号不会互相串号，这是原先「只放内存」唯一的优点，
      //  必须保留）。⚠️ 不要改成 localStorage：那会引入跨标签串号 + 关浏览器仍长期驻留。
      try{ sessionStorage.setItem("ssr_token", A.token); }catch(e){ /* 隐私模式禁用存储：退化为原行为 */ }
      // 方案 B：保存媒体令牌并立即换发一枚新鲜的（登录响应自带，无需额外请求）
      if(j.media_token){ A.mediaToken = j.media_token; A.mediaExp = Date.now() + (j.media_expires_in || 300) * 1000; }
      else global.renewMediaToken();
      A.user = await global.api("/auth/me");
      global.App.enterApp();
      // R-0146 A1：「上次登录」提示 —— 这是能让人**发现"不是我登的"**的最直接信息，
      // 所以登录成功就当面说一次，而不是藏在某个页面里等人去翻。
      // ⚠️ `prev_login_at` 是**本次之前**那一次（服务端在覆盖前取出）；首次登录为 null，
      //    要单独说"首次登录"，否则会显示成 1970 或空白。
      try{
        if(j.prev_login_at){
          const t = global.fmtDt(j.prev_login_at, true);
          global.toast("上次登录：" + t + (j.prev_login_ip ? " · " + j.prev_login_ip : ""));
        }else{
          global.toast("首次登录：此前没有该账号的登录记录");
        }
      }catch(e){ /* 提示失败不影响登录 */ }
    }catch(e){ global.$("#loginErr").textContent = "登录失败：" + e.message; }
    finally {
      if (_btn && _btn.tagName === "BUTTON" && !_btnWasDisabled) {
        _btn.disabled = false;
        _btn.textContent = _btnOrigText || "登录";
      }
    }
  }

  /* ---------- 登出 ----------
   * 审计 P2-#1 把「登出」拆成两层，**两者不可互相替代**：
   *   - logout()  = 纯本地同步清理（清 A.token / 页面级缓存 / 视图复位）。所有
   *                 401 处理器（common.js / http.js）与 requireLogin() 用的都是它——
   *                 那些时刻令牌已失效，再发请求毫无意义且会制造噪音。
   *   - doLogout() = 用户主动点「退出」的入口：先请后端作废令牌，再走 logout()。
   * 按钮/入口一律接 doLogout；只有「令牌已经不能用」的路径才直接调 logout()。
   */

  /** 服务端登出：请求后端把本账号全部已签发令牌作废，然后清本地态。
   *
   *  JWT 无状态 ⇒ 只清本地时，那枚令牌在有效期内（默认 480 分钟）仍然可用：
   *  共享电脑上「退出」后下一位使用者、或被复制/被日志泄露的令牌都还能继续访问。
   *  POST /auth/logout 会让 users.token_version +1（**全端下线**，含小程序与其他浏览器），
   *  使该账号所有旧令牌立即失效。
   *
   *  ⚠️ 这里刻意不用 api()：api() 遇 401 会 toast 再调 logout()，而本函数本就可能在
   *  「令牌已失效」时被调用（如令牌过期后用户手动点退出）→ 会冒出多余的
   *  「登录已失效」提示、并让控制流被吞。故直接 fetch，且**吞掉一切异常**：
   *  服务端登出是尽力而为，本地清理必须无条件执行，否则后端一挂用户就永远退不出去
   *  （只能去清浏览器缓存，体验上比不做这功能更差）。
   */
  async function doLogout(){
    const A = global.A;
    // 2026-10-28 多端审计 A5：`users.token_version` 是**全局单一版本号**，本端点会让该账号
    // 所有已签发令牌立即失效 —— 含微信小程序与其他浏览器。这是刻意的安全取舍（零迁移、
    // 被盗时一键全端下线），但必须在点下去之前讲清楚，否则用户会以为「只退了这台设备」。
    try{
      if(global.confirmOverlay && !(await global.confirmOverlay(
        "退出登录会同时退出该账号在【所有设备】上的登录（含微信小程序与其他浏览器），是否继续？"
      ))) return;
    }catch(e){ /* 确认框不可用（模块未加载）：不阻断退出，本地清理仍必须执行 */ }
    try{
      if(A.token){
        await fetch(A.base + "/auth/logout", { method:"POST",
          headers:{ "Authorization": "Bearer " + A.token } });
      }
    }catch(e){ /* 尽力而为：网络/后端异常不阻断本地清理 */ }
    finally { logout(); }
  }

  /** 本地登出（**不碰服务端**）：清令牌、页面级缓存与视图复位，同步返回。
   *
   *  ⚠️ 这是 401 处理器与 requireLogin() 的专线，**不是**「退出」按钮该调的函数：
   *  它不会作废服务端令牌（见上方 doLogout 的说明）。按钮入口请接 doLogout()。
   */
  function logout(){
    const A = global.A;
    A.token = null; A.user = null; A.mediaToken = null; A.mediaExp = 0;
    try{ sessionStorage.removeItem("ssr_token"); }catch(e){ /* 存储不可用：忽略 */ }
    // 清空用户与权限页的页面级缓存，避免换账号登录后残留上一个账号的数据。
    global._uUsers = []; global._uSelId = null; global._uSearch = ""; global._uStatus = "all";
    global._mpUsers = []; global._mpQ = ""; global._mpStatus = "all";
    global._libTags = []; global._libTagCollapsed = {}; global._libTagQ = ""; global._libTab = "files"; global._libBrowseSel = null;
    // 资料库上传页会话态 + 浏览页筛选/列表/抽屉 + 归档页态，登出即弃
    if(global.LibraryUp && global.LibraryUp.reset) global.LibraryUp.reset();
    if(global.LibraryBrowse && global.LibraryBrowse.reset) global.LibraryBrowse.reset();
    if(global.LibraryArch && global.LibraryArch.reset) global.LibraryArch.reset();
    if(global.IngestStatus && global.IngestStatus.reset) global.IngestStatus.reset();
    // ⚠️ 原 LibraryAcl.reset() 随 library_acl.js 退役一并删除（2026-09-26，R-0134 ①）——
    //    资料库标签 ACL 现在由 users_acl.js（UsersAcl.reset）承担。
    if(global.UsersAcl && global.UsersAcl.reset) global.UsersAcl.reset();
    if(global.Users && global.Users.reset) global.Users.reset();
    // 调试管理页会话态（v2.1），登出即弃
    if(global.CommissioningReset) global.CommissioningReset();
    // WP-08 登出复位（F3-05 / F4-08 / F5-10 / F6-11）：打印 / 仓库 / 实物码 / 打印管理 / 审计 / 往来 / 物资
    if(global.CPrintReset) global.CPrintReset();
    if(global.WarehouseReset) global.WarehouseReset();
    if(global.AssetReset) global.AssetReset();
    if(global.PrintReset) global.PrintReset();
    if(global.AuditReset) global.AuditReset();
    if(global.Parties && global.Parties.reset) global.Parties.reset();
    if(global.Materials && global.Materials.reset) global.Materials.reset();
    // 浏览器历史（2026-12-02）：复位历史集成并把 hash 归零。
    // ⚠️ 必须归零：否则「进主界面 → 登出 → 再登录」会因 hash 残留直接跳主界面，
    //    违背「每次登录先见门户」(Q1)。Nav 未加载时静默跳过（不影响登出）。
    try{ global.Nav && global.Nav.reset(); }catch(e){ /* 忽略 */ }
    // F1-02：按 `_showView` 同一份 9 视图清单统一隐藏（此前漏 warehouseView/materialView/assetView
    //   ⇒ 在仓库/物资/实物码页点退出或 401 后，登录页底下还压着上一账号的页面内容）。
    const views = (global.App && global.App.VIEW_IDS)
      || ["loginView","portalView","mainView","libraryView","userManageView","commissioningView","warehouseView","materialView","assetView"];
    views.forEach(v => {
      const el = global.$("#" + v);
      if (el && v !== "loginView") el.classList.add("hidden");
    });
    global.$("#loginView").classList.remove("hidden");
    global.$("#userbox").classList.add("hidden");
  }

  /* ---------- 权限门禁（唯一数据源：GET /auth/me 返回的 permissions 数组） ---------- */
  /** 当前登录用户的权限码数组（永远返回数组，未登录时为空数组）。 */
  function myPerms(){ const A = global.A; return (A.user && Array.isArray(A.user.permissions)) ? A.user.permissions : []; }
  /** 当前用户是否拥有指定权限码。 */
  function hasPerm(code){ return myPerms().indexOf(code) >= 0; }
  /** 管理员判定：拥有 user:manage 即为管理员（与后端 ADMIN_CODE 一致，系统已无角色概念）。 */
  function isAdminUser(){ return hasPerm("user:manage"); }
  /** 写操作可见性：有该权限码或本身是管理员。前端只做**入口显隐**，硬拦截仍在后端。 */
  function canPerm(code){ return hasPerm(code) || isAdminUser(); }

  /** 依据 A.user 刷新右上角身份徽标与管理员专属 tab 的显隐。权限变更后需重新调用。 */
  function applyUserBadge(){
    const A = global.A;
    if(!A.user) return;
    const n = myPerms().length, adm = isAdminUser();
    global.$("#uname").textContent = A.user.full_name || A.user.username;
    const el = global.$("#urole");
    el.className = "pill" + (adm ? " ok" : "");
    el.textContent = (adm ? "管理员 · " : "") + "权限 " + n + " 项";
    // ⚠️ `#tab-users`（用户与权限）与 `#tab-contract-acl`（合同权限）均已撤除：
    //    前者随 R-0132（2026-09-26）、后者随 R-0142 ①（2026-09-26 第三批）。
    //    两者的配置入口统一在门户「用户管理」（user:manage 卡片 → 四个子页签）。
    // ⚠️ `#tab-audit`（审计查询）同已于 2026-09-26 **迁入「用户管理」子页签**（放在「权限模板」左侧）
    //    ⇒ 这里不再有它 —— 它的可见性由「用户管理」入口本身继承（门户卡片受 `user:manage` 管），
    //    不要再加回一行 toggle（那会引用一个已不存在的 id ⇒ TypeError 打断后续初始化）。
    global.$("#tab-numbering").classList.toggle("hidden", !adm);
    // 「往来单位」页签的读端点要求 party:read（/customers、/suppliers、/party-addresses）
    // ⇒ 没有该码的账号（如 finance）点进去只会拿到 403 空页。这里按读权限隐藏页签，
    // 避免「能点但必失败」的入口。
    // ⚠️ 2026-12-02（R-0291 P1-B）：物资库已从合同页签拆成**独立门户卡片**，
    //    显隐由 `module:material` 控制（见 app.js::showPortal），此处不再有 material 页签。
    try {
      const canPartyRead = myPerms().indexOf("party:read") >= 0 || adm;
      global.document.querySelectorAll('.tab[data-tab="party"]')
        .forEach(t => t.classList.toggle("hidden", !canPartyRead));
    } catch (e) { console.warn("往来页签显隐失败", e); }
    // 清洗设置（embedding 向量化配置）：用**独立权限码 settings:manage** 判定，
    // 而不是 adm —— 该码可单独授予非管理员（与「只有 admin 能改设置」不同）。
    // ⚠️ 该页签已从「合同管理 → 系统设置」**迁至资料库**（`#lib_tab_rag`）。
    try {
      const canSettings = myPerms().indexOf("settings:manage") >= 0;
      const el = global.$("#lib_tab_rag");
      if (el) el.classList.toggle("hidden", !canSettings);
    } catch (e) { console.warn("清洗设置 tab 显隐失败", e); }
    if(!adm) Numbering.hideNumberingBanner();   // 非管理员绝不留存编号规则横幅（防换号登录后残留可见）
  }

  /** 重新拉取 /auth/me 并刷新徽标（本人权限被管理员改动后即时同步，无需重登）。 */
  async function refreshMe(){
    try{ global.A.user = await global.api("/auth/me"); applyUserBadge(); }
    catch(e){ console.warn("刷新当前用户失败", e); }
  }

  // 设计 API 契约补充（薄封装，与现有 A.user / hasPerm 等价）
  function currentUser(){ return global.A.user; }
  function requireLogin(){ if(!global.A.token){ global.logout(); return false; } return true; }

  // 暴露到 window，保证老内联代码零回归
  global.doLogin = doLogin;
  global.logout = logout;
  global.doLogout = doLogout;
  global.myPerms = myPerms;
  global.hasPerm = hasPerm;
  global.isAdminUser = isAdminUser;
  global.canPerm = canPerm;
  global.applyUserBadge = applyUserBadge;
  global.refreshMe = refreshMe;
  global.currentUser = currentUser;
  global.requireLogin = requireLogin;
})(window);
