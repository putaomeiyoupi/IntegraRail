(function (global) {
  'use strict';
/* ---- 用户管理页状态（GET /permissions 目录全局缓存 + 页面筛选/选中态） ---- */
let _permCatalog = null;   // [{code,label,group}]，首次进页时拉取后常驻缓存

// 合同级权限矩阵（T4）状态 —— ⚠️ 现在**只服务合同详情页的「权限」subtab**（`Users.contractAclTab`）：
//    独立页「合同管理 → 合同权限」已于 2026-09-26 撤除（R-0142 ①）。
//    ⚠️ `_aclSource` 的两个取值都还在产生：详情页 subtab 传 `contract_tab`、③ 资源授权·合同级段传 `matrix`
//       ⇒ 审计查询页的来源映射（`audit.js` 的 srcMap）**不得删 `contract_tab`**（R-0142 ⑤ 的旧前提不成立，见真源 note）。
let _aclCt = "supply";        // 当前选中的合同类型（supply | purchase）
let _aclCid = null;           // 当前选中的合同 id
let _aclMatrix = null;        // 最近一次加载的 ContractPermissionMatrix
let _aclOriginal = {};        // 加载时的快照 {user_id: {code: effect}}，用于保存时 diff
let _aclBoxSel = null;        // 矩阵渲染目标容器（唯一赋值点：contractAclTab 传入详情页的子页容器）
let _aclSource = "matrix";    // 审计来源：matrix | contract_tab | api
let _tpls = [];            // GET /permission-templates 结果（权限模板，缓存复用）

async function loadPermCatalog(){
  if(!_permCatalog){
    const res=await api("/permissions");
    _permCatalog=Array.isArray(res)?res:[];
  }
  return _permCatalog;
}

/** 权限码 → 中文标签（目录未收录时回退显示原始码）。 */
function permLabel(code){
  const c=String(code==null?"":code), cat=_permCatalog||[];
  for(let i=0;i<cat.length;i++){ if(cat[i] && cat[i].code===c) return cat[i].label||c; }
  return c;
}

/** 按目录里 group 的首次出现顺序分组，返回 [{t:分组名, items:[{code,label,group}]}]。 */
function permGroups(){
  const cat=_permCatalog||[], order=[], map={};
  cat.forEach(p=>{
    if(!p || !p.code) return;
    const g=String(p.group||"其他");
    if(!map[g]){ map[g]=[]; order.push(g); }
    map[g].push(p);
  });
  return order.map(g=>({t:g, items:map[g]}));
}

/** 单个只读权限卡片：中文标签 + 原始权限码（供「我的权限」摘要复用）。 */
function _permCard(code){
  const c=String(code==null?"":code);
  return `<div class="perm-card"><div class="t">${esc(permLabel(c)||c||"—")}</div><div class="c">${esc(c||"—")}</div></div>`;
}

/* ---------- 权限勾选矩阵：读取本页各处勾选（目前只有「新建用户」弹窗的 module:* 勾选墙用 np 前缀）。
   ⚠️ 2026-09-26（R-0132 收口）**删掉了 `permCheckboxes()` / `permSetAll()` / `permSetGroup()` / `permCount()`
   一族**：它们唯一的使用点是「合同管理 → 用户与权限」的右侧面板与权限模板弹窗 —— 两者已随本页收口撤除。
   留着就是「没人敢删的死代码」：一个渲染器若不再被任何地方调用，它的"全选/清空/锁定"行为也无法被验证。
   `.perm-check` / `.perm-grid` 这套**类**仍然在用（`myPermsCardHtml` 的只读权限卡片墙 + 新建用户弹窗），
   所以删的是函数，不是样式。 */
/** 读取矩阵中已勾选的权限码数组。 */
function permCollect(prefix){
  const out=[];
  document.querySelectorAll("."+prefix+"-chk").forEach(el=>{ if(el.checked) out.push(el.getAttribute("data-code")); });
  return out;
}
/* ---------- 用户管理·子页签（账号管理 / 权限 / 资源授权 / 审计查询 / 权限模板） ---------- */
// 门户「用户管理」入口页内的五个子页签，默认 accounts。**顺序即使用者给的顺序**：
//   ② 权限（某个人的两层权限）→ ③ 资源授权（资源级 ACL 三段）→ ④ 审计查询 → ⑤ 权限模板（模板本体）。
//   ⚠️ 权限模板最初放在 ② 里做「用户 / 模板」主体切换，2026-09-26 使用者拍板**提级为独立页签**：
//      正文两份实例各持一份草稿（保存端点不同），从而「在权限页改一半跑去看模板、回来改动仍在」。
//   ⚠️ 2026-09-26：审计查询**从合同管理页签迁入本页**（使用者要求，放在「权限模板」左侧）——
//      它的正文由 `audit.js` 渲染，容器由本页注入（`Audit.renderAuditCenter("#um_audit")`）。
//      动机：审计与用户/权限同域（`user_admin_audit` 等表都在这一域），入口集中在「用户管理」。
//      原 `#tab-audit` 页签与 `App.switchTab("audit")` 分支**已随之撤除**（勿加回）。
// ⚠️ 「资源授权」的实现在 `users_acl.js`（UsersAcl）—— 三段资源级 ACL，体量大，独立成模块。
let _umSubTab = "accounts";
/** 子页签 → 容器 id 的**唯一映射**（setSubTab 只认这一份，不再逐页签写 if）。 */
const UM_TABS = { accounts: "um_main", perm: "um_perm", acl: "um_acl", audit: "um_audit", tpl: "um_tpl" };

/** 切换子页签。⚠️ **不负责账号管理的数据加载** —— `App.showUserManage()` 紧跟一句
 *  `Users.listUsers()`，这里再拉一次就是重复请求；本函数只按需初始化其余三个页签。 */
function setSubTab(tab){
  if(!UM_TABS[tab]) tab = "accounts";
  _umSubTab = tab;
  Object.keys(UM_TABS).forEach(k=>{
    const btn = document.getElementById("um_tab_" + k);
    if(btn) btn.classList.toggle("active", k === tab);
    const el = document.getElementById(UM_TABS[k]);
    if(el) el.classList.toggle("hidden", k !== tab);
  });
  syncTabCurrent();   // R-0288：上面按 id 切完 active，这里统一同步 aria-current
  if(tab === "perm"){
    // ⚠️ **有未保存改动时不重进** —— 重进会重新拉 /users 并按服务端值重建面板，
    //    等于把使用者改了一半的东西冲掉（而 ② 与 ④ 各持草稿正是"提级成两个页签"的意义）。
    //    干净的时候才重进，顺便让左栏用户列表保持新鲜（账号页刚建的人这里要能看到）。
    if(!global._umInited || !edDirty("up")) upInit();
    else edSync("up");
  }
  if(tab === "acl" && global.UsersAcl) global._umAclInitP = global.UsersAcl.init();
  // 审计查询（2026-09-26 从合同管理迁入）：每次进入都重渲染 —— 它的数据是**追加式审计流水**，
  // "重进即刷新"正是期望行为（与 ②③ 的草稿语义相反：那两页怕冲掉未保存改动，这页没有草稿）。
  if(tab === "audit" && global.Audit) global.Audit.renderAuditCenter("#um_audit");
  if(tab === "tpl"){
    if(!global._tplInited || !edDirty("tp")) tplTabInit();
    else edSync("tp");
  }
}
/** 跨模块引导入口（R3）：从「调试管理 → 模板 → 阶段」建完阶段后，打开本页并切到「资源授权」页签。
 *  ⚠️ 本函数只负责"进到这一页"并**返回 init 的 promise**（`UsersAcl.init()` 是异步的）——
 *     调用方（`Commissioning.jumpToAclStage`）须 `await` 它之后才能去操作段内 DOM/状态。 */
function openAcl(){
  if(global.App && global.App.showUserManage) global.App.showUserManage();   // 会先切回 accounts
  setSubTab("acl");                                                          // 再覆盖为 acl（触发 UsersAcl.init）
  return global._umAclInitP || Promise.resolve();                            // init 的 promise（见 setSubTab）
}
/* ---------- 合同级权限矩阵（T4） ----------
   ⚠️ 2026-09-26（R-0142 ① 第三批）：**独立页签撤除** ——
      原「合同管理 → 合同权限」有一整套"选合同类型 / 选合同 ID / 加载矩阵"的入口（`showContractAcl` +
      `aclLoad` + `aclLoadContracts` + `aclOnCt` + `#aclCt/#aclCid/#aclLoadBtn`），随页签一并删除。
      配置入口现在只有一处：**首页 → 用户管理 → ③ 资源授权 → 合同级**（`users_acl.js`）。
   ⚠️ **但本文件剩下这几个函数仍在用**：合同详情页的「权限」subtab 走 `contractAclTab()`，
      它与独立页共用 `aclFetchAndRender/aclRenderInto/aclCell/aclSet/aclRefresh/aclSave`。
      ⇒ **这些不能删**（删了合同详情页的权限子页就空了）。
   ⚠️ 模块级状态 `_aclCt/_aclCid/_aclMatrix/_aclOriginal/_aclBoxSel` 同样由 `contractAclTab` 使用。 */
async function aclFetchAndRender(){
  const ct=_aclCt, cid=_aclCid, box=_aclBoxSel;
  if(!box || !$(box)) return;                       // 没有目标容器（唯一入口 contractAclTab 会先设置）
  if(!cid||cid<=0){ $(box).innerHTML=`<span class="muted">请输入有效的合同 ID</span>`; return; }
  try{
    _aclMatrix=await api(`/contract-permissions/matrix?contract_type=${ct}&contract_id=${cid}`);
  }catch(e){ $(box).innerHTML=`<span class="muted">加载失败：${esc(e.message)}</span>`; return; }
  _aclOriginal={};
  (_aclMatrix.rows||[]).forEach(r=>{ _aclOriginal[r.user_id]={...((r.contract_effects)||{})}; });
  aclRenderInto(box);
}
function aclRenderInto(boxSel){
  const m=_aclMatrix; if(!m) return;
  const codes=(_permCatalog||[]).filter(p=>String(p.code).startsWith(m.contract_type+":")).map(p=>p.code);
  let h=`<div class="card u-mt10">
    <div class="muted u-mb6">合同 <b>${esc(m.contract_type)}:${esc(m.contract_id)}</b> · 共 ${(m.rows||[]).length} 名用户。单元格：<b>无</b>=不设置 / <b>授予</b>=合同级 grant / <b>拒绝</b>=合同级 deny（覆盖全局权限）。</div>
    <div class="tbl-scroll"><table class="wide"><thead><tr><th>用户</th><th>全局权限</th>${codes.map(c=>`<th>${esc(permLabel(c))}<br><span class="u-fs11 u-cmuted4" >${esc(c)}</span></th>`).join("")}</tr></thead><tbody>`;
  (m.rows||[]).forEach(r=>{
    h+=`<tr><td>${esc(r.username)}${r.is_super_admin?' <span class="pill ok u-fs11">管理员直通</span>':''}</td>`;
    h+=`<td class="muted u-fs12">${((r.global_codes||[]).filter(c=>c.startsWith(m.contract_type+":"))).map(c=>permLabel(c)).join("、")||"—"}</td>`;
    codes.forEach(c=>{ h+=`<td>${aclCell(r.user_id,c,(r.contract_effects||{})[c]||"",!!r.is_super_admin)}</td>`; });
    h+=`</tr>`;
  });
  h+=`</tbody></table></div>
    <div class="u-mt10 u-row-between u-df" >
      <button class="ghost" id="aclRefreshBtn" data-act="Users.aclRefresh">刷新</button>
      <button class="sm" id="aclSaveBtn" data-act="Users.aclSave">保存矩阵</button>
    </div></div>`;
  $(boxSel).innerHTML=h;
}
function aclCell(uid,code,eff,locked){
  // 三态按钮的**外观全部在 index.css**（`.acl3` / `.acl3-btn` / `.acl3-btn.on` + `[data-v=…]` 分色）；
  // 这里只决定「初始有没有 .on」。选中色按 data-v 分（none/grant/deny），故 mk() 不再收颜色参数。
  if(locked){
    return `<span class="acl3" data-uid="${uid}" data-code="${escA(code)}"><button type="button" class="acl3-btn" disabled>授予</button></span>`;
  }
  const st=eff==='grant'?'grant':(eff==='deny'?'deny':'none');
  const mk=(v,txt)=>`<button type="button" class="acl3-btn${st===v?' on':''}" data-v="${v}" data-act="Users.aclSet" data-args="${escA(JSON.stringify([('' + (uid)), ('' + (escA(code))), ('' + (v)), '$el']))}">${txt}</button>`;
  return `<span class="acl3" data-uid="${uid}" data-code="${escA(code)}">${mk('none','无')}${mk('grant','授予')}${mk('deny','拒绝')}</span>`;
}
function aclSet(uid,code,val,btn){
  const span=btn.parentNode;
  // ⚠️ 只切 `on` 类（颜色由 CSS 按 `data-v` 给）：旧实现写 `b.style.background/color`，
  //    会在按钮上留下**内联**颜色，之后再改 `.acl3-btn` 的样式会被它静默盖掉。
  span.querySelectorAll('button[data-v]').forEach(b=>{
    b.classList.toggle('on', b.getAttribute('data-v')===val);
  });
  const row=(_aclMatrix&&_aclMatrix.rows||[]).find(r=>r.user_id==uid);
  if(!row) return;
  if(!row.contract_effects) row.contract_effects={};
  if(val==='none') delete row.contract_effects[code];
  else row.contract_effects[code]=val;
}
async function aclRefresh(){
  if(!_aclMatrix) return;
  const btn=$("#aclRefreshBtn");
  if(btn){ btn.disabled=true; btn.textContent="刷新中…"; }
  try{ await aclFetchAndRender(); toast("已重置为数据库当前状态", true); }
  catch(e){ toast("刷新失败："+e.message); }
  finally{ if(btn){ btn.disabled=false; btn.textContent="刷新"; } }
}
/** 合同级权限矩阵的两份 effect 映射是否等价（**按值**比较，不看键集合——F5-01：
 *  同一权限码 `grant ⇄ deny` 切换时键集不变，旧实现会误判「未改动」而静默丢弃）。 */
function _aclEffectsEqual(a, b){
  const ak=Object.keys(a||{}).filter(k=>a[k]), bk=Object.keys(b||{}).filter(k=>b[k]);
  if(ak.length!==bk.length) return false;
  ak.sort();
  for(let i=0;i<ak.length;i++){ if(ak[i]!==bk[i] || a[ak[i]]!==b[bk[i]]) return false; }
  return true;
}
async function aclSave(){
  if(!_aclMatrix) return;
  const ct=_aclMatrix.contract_type, cid=_aclMatrix.contract_id, src=_aclSource||"matrix";
  // —— 保存前强制冲突检测（前端）：基于拟提交状态，仅检查有改动的用户 ——
  const conflicts=[];
  (_aclMatrix.rows||[]).forEach(r=>{
    const desired={...((r.contract_effects)||{})};
    const orig=_aclOriginal[r.user_id]||{};
    if(_aclEffectsEqual(desired, orig)) return; // 未改动（按值比较），跳过
    Object.keys(desired).forEach(code=>{
      if(desired[code]!=='deny') return;
      if(r.is_super_admin){
        conflicts.push({user:r.username||r.user_id, code, note:"目标用户为管理员，合同级「拒绝」对其不生效（管理员直通全部合同），该配置无效。"});
      } else if(!(r.global_codes||[]).includes(code)){
        conflicts.push({user:r.username||r.user_id, code, note:"该用户本来就没有这项权限，此处「拒绝」不会产生任何效果，可能是配置笔误。"});
      }
    });
  });
  if(conflicts.length){
    const box = _aclBoxSel ? $(_aclBoxSel) : null;   // ⚠️ 不能再写死 #aclBody（那是已撤的独立页容器）
    const card=`<div class="card u-mv6-18 acl-conflict"><b>保存不通过：检测到 ${conflicts.length} 处合同级权限冲突</b>
      <ul >${conflicts.map(x=>`<li>${esc(x.note)} <span class="muted">(${esc(x.code)} user=${esc(String(x.user))})</span></li>`).join("")}</ul></div>`;
    if(box) box.insertAdjacentHTML("afterbegin",card);
    toast("保存不通过：存在权限冲突", false);
    return; // 保留当前选择，不重新拉取、不保存
  }
  // —— 无冲突，执行保存（原有 diff 逻辑，跳过管理员行）——
  const btn=$("#aclSaveBtn");
  if(btn){ btn.disabled=true; btn.textContent="保存中…"; }
  const tasks=[];
  (_aclMatrix.rows||[]).forEach(r=>{
    if(r.is_super_admin) return;
    const desired={};
    Object.keys(r.contract_effects||{}).forEach(code=>{ desired[code]=r.contract_effects[code]; });
    const orig=_aclOriginal[r.user_id]||{};
    if(!_aclEffectsEqual(desired, orig)){
      tasks.push(api("/contract-permissions/apply",{method:"POST",body:JSON.stringify({
        user_id:r.user_id, contract_type:ct, contract_id:cid, grants:desired, source:src
      })}).catch(e=>{ throw new Error(`用户 ${r.username||r.user_id}: ${e.message}`, { cause: e }); }));
    }
  });
  if(tasks.length===0){ if(btn){btn.disabled=false;btn.textContent="保存矩阵";} toast("没有需要保存的变更"); return; }
  try{ await Promise.all(tasks); toast("保存成功", true); await aclFetchAndRender(); }
  catch(e){ toast("保存失败："+e.message); }
  finally{ if(btn){ btn.disabled=false; btn.textContent="保存矩阵"; } }
}
async function contractAclTab(ct, cid, boxSel){
  if(!isAdminUser()){ $(boxSel).innerHTML=`<span class="muted">需要管理员权限（user:manage）</span>`; return; }
  await loadPermCatalog();
  _aclCt=ct; _aclCid=cid; _aclBoxSel=boxSel; _aclSource="contract_tab";
  aclFetchAndRender();
}

/** 密码框明文 / 密文切换（R-22）。 */
function pwdToggle(id, btn){
  const el=document.getElementById(id);
  if(!el) return;
  const toText=(el.type==="password");
  el.type=toText?"text":"password";
  if(btn) btn.textContent=toText?"隐藏":"显示";
}

/* ---------- 页面入口（门户「用户管理」· ① 账号管理 子页签） ---------- */
/**
 * 门户「用户管理 → 账号管理」页（`App.showUserManage()` → 本函数）。
 * - 有 user:manage：账号 CRUD / 启停 / 改密 / 删除（权限与模板在另外三个子页签）；
 * - 无 user:manage：只读「我的权限」卡片 + 「修改我的密码」入口（Q6 / R-17 / R-18）。
 *
 * ⚠️ 2026-09-26（R-0132 收口）：本函数原来还兼任「合同管理 → 用户与权限」那一页
 *    （`usersPageMode()` 按 `#userManageView` 是否可见切 contract / portal 两种模式）。
 *    该入口已随权限能力全部迁入本页而撤除 ⇒ 只剩一种场景，`usersPageMode()` 一并删除。
 *    撤掉的**不是**论证：当初分两种模式是因为「建号收归门户、权限配置留在合同模块」，
 *    现在权限配置也搬过来了，那份分叉就没有存在理由了。
 */
async function listUsers(){
  const box = "#um_main";
  const title = '用户管理';
  // 与其他一级菜单一致：先取数、再一次渲染，避免「加载中→内容」两段式闪烁
  try{
    await loadPermCatalog();
  }catch(e){
    $(box).innerHTML=`<div class="card"><div class="sec-title">${title}</div>
      <div class="err">权限目录加载失败：${esc(e&&e.message?e.message:String(e))}</div></div>`;
    return;
  }
  if(!isAdminUser()){ $(box).innerHTML=myPermsCardHtml(false); return; }
  try{
    const res=await api("/users");
    global._uUsers=Array.isArray(res)?res:[];
  }catch(e){
    $(box).innerHTML=`<div class="card"><div class="sec-title">${title}</div>
      <div class="err">用户列表加载失败：${esc(e&&e.message?e.message:String(e))}</div></div>`;
    return;
  }
  if(global._uSelId!=null && !global._uUsers.some(u=>u.id===global._uSelId)) global._uSelId=null;
  renderUsersPage();
}

/** ① 账号管理 整页渲染（工具条 + 用户表）。筛选只重绘表格，避免输入框失焦。
 *  本页只管**账号本身**（资料 / 启停 / 改密 / 删除）；权限、资源授权、权限模板分别在
 *  ② ③ ④ 三个子页签里 —— 这一拆分是 R-0132 的收口结果（原来权限能力在合同管理侧）。 */
function renderUsersPage(){
  const stOpt=[["all","全部状态"],["active","仅启用"],["inactive","仅停用"]]
    .map(o=>`<option value="${o[0]}" ${o[0]===global._uStatus?"selected":""}>${o[1]}</option>`).join("");
  const hint = `本页统一负责账号管理（新建 / 启停 / 改密 / 删除）。
    <b>权限分配在「权限」页签</b>（第 1 层模块准入 + 第 2 层模块内权限）、
    <b>资源级授权在「资源授权」页签</b>、<b>权限模板在「权限模板」页签</b>。`;
  $("#um_main").innerHTML=`
  <div class="card">
    <div class="d-flex u-row-center u-fww u-gap10">
      <b>用户管理</b>
      <input id="u_q" placeholder="搜索用户名 / 中文名" autocomplete="off" class="u-m0 u-mw230"
        value="${escA(global._uSearch)}" data-act="Users.uOnSearch" data-ev="input" data-args="[&quot;$value&quot;]">
      <select id="u_st" class="u-m0 u-mw140" data-act="Users.uOnStatus" data-ev="change" data-args="[&quot;$value&quot;]">${stOpt}</select>
      <span class="fx1"></span>
      <button data-act="Users.uNewUser">+ 新建用户</button>
      <button class="ghost" data-act="Users.openChangePwd">修改我的密码</button>
    </div>
    <div class="muted u-mt8 u-fs12">${hint}</div>
  </div>
  <div class="card u-mb0"><div id="u_tbl">${userTableHtml()}</div></div>`;
}

/** 搜索框输入：只重绘表格。 */
function uOnSearch(v){ global._uSearch=String(v==null?"":v); const el=$("#u_tbl"); if(el) el.innerHTML=userTableHtml(); }
/** 状态筛选：只重绘表格。 */
function uOnStatus(v){ global._uStatus=String(v||"all"); const el=$("#u_tbl"); if(el) el.innerHTML=userTableHtml(); }

/** 按搜索关键字 + 状态筛选后的用户列表。 */
function filteredUsers(){
  const q=String(global._uSearch||"").trim().toLowerCase();
  return (global._uUsers||[]).filter(u=>{
    if(global._uStatus==="active" && !u.is_active) return false;
    if(global._uStatus==="inactive" && u.is_active) return false;
    if(!q) return true;
    return String(u.username||"").toLowerCase().indexOf(q)>=0
        || String(u.full_name||"").toLowerCase().indexOf(q)>=0;
  });
}

/** 账号表 HTML。行内只放**账号侧**动作；权限相关一律去 ② ③ ④ 页签。 */
function userTableHtml(){
  const list=filteredUsers();
  let h=`<div class="d-flex u-row-between u-mb8var" >
    <b>用户列表</b><span class="muted u-fs12">共 ${fmt(list.length)} / ${fmt((global._uUsers||[]).length)} 个账号</span></div>
    <div class="tbl-scroll"><table><thead><tr>
      <th>用户名</th><th>中文名</th><th>邮箱</th><th>状态</th><th>权限数</th><th>操作</th>
    </tr></thead><tbody>`;
  if(list.length===0){
    h+=`<tr><td colspan="6" class="muted tac u-p22" >没有符合条件的用户</td></tr>`;
  }
  list.forEach(u=>{
    const n=Array.isArray(u.permissions)?u.permissions.length:0;
    const adm=Array.isArray(u.permissions)&&u.permissions.indexOf("user:manage")>=0;
    h+=`<tr class="${u.id===global._uSelId?"u-sel":""}">
      <td><b>${esc(u.username)}</b>${adm?` <span class="pill ok u-fs11">管理员</span>`:""}</td>
      <td>${esc(u.full_name)||"—"}</td>
      <td>${esc(u.email)||"—"}</td>
      <td>${u.is_active?`<span class="pill ok">启用</span>`:`<span class="pill bad">停用</span>`}</td>
      <td>${fmt(n)}</td>
      <td class="wsnp">
        <button class="ghost sm" data-act="Users.uEditUser" data-args="${escA(JSON.stringify([(u.id)]))}">编辑姓名/邮箱</button>
        <button class="ghost sm" data-act="Users.uResetPwd" data-args="${escA(JSON.stringify([(u.id)]))}">重置密码</button>
        <button class="ghost sm" ${u.is_active?"":"disabled"} data-act="Users.uMcpToken" data-args="${escA(JSON.stringify([(u.id)]))}"
           title="${u.is_active?"签发/重置 MCP 只读服务令牌（外部 Agent 检索资料库用）":"账号已停用，无法签发 MCP 令牌"}">MCP令牌</button>
        <button class="ghost sm" data-act="Users.uToggleActive" data-args="${escA(JSON.stringify([(u.id)]))}">${u.is_active?"停用":"启用"}</button>
        <button class="sm danger" data-act="Users.uDelUser" data-args="${escA(JSON.stringify([(u.id)]))}">删除</button>
      </td></tr>`;
  });
  h+=`</tbody></table></div>`;
  return h;
}

/** 编辑账号资料（中文名 / 邮箱）。
 *  ⚠️ 这个弹窗是**撤掉合同管理「用户与权限」页的配套前置**（R-0132 ②）：那一页的右侧面板
 *     原本承担「改中文名 / 邮箱」，能力必须在本页逐项可用，否则收口就是净损失。
 *     权限不在这里改（去 ② 权限页签），也**不**改启停（行内已有「停用 / 启用」按钮）。 */
function uEditUser(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  if(!u) return;
  openModal(`<div class="sec-title">编辑账号 · ${esc(u.username)}</div>
    <div class="muted u-fs12 u-mv2-8" >仅账号资料；权限在「权限」页签里配置。</div>
    <div class="row">
      <div><label>中文名</label><input id="ue_full" value="${escA(u.full_name||"")}" placeholder="真实姓名"></div>
      <div><label>邮箱</label><input id="ue_email" value="${escA(u.email||"")}" placeholder="选填"></div>
    </div>
    <div id="ue_err" class="err"></div>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="Users.uDoEditUser" data-args="${escA(JSON.stringify([(u.id)]))}">保存</button>
    </div>`);
}
async function uDoEditUser(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  const err=$("#ue_err");
  if(!u) return;
  const full=$("#ue_full").value.trim();
  if(!full){ err.textContent="请填写中文名"; return; }
  err.textContent="保存中…";
  try{
    await api("/users/"+id,{method:"PATCH",body:JSON.stringify({
      full_name: full,
      email: ($("#ue_email").value.trim()||null)
    })});
    toast("已保存",true);
    closeModal();
    await listUsers();
  }catch(e){ err.textContent=(e&&e.message)||"保存失败"; }
}


/** 行内启用 / 停用切换。停用属危险操作，需二次确认（R-20）。 */
async function uToggleActive(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  if(!u) return;
  const next=!u.is_active;
  if(!next && !await confirmOverlay(`确定停用账号「${u.username}」？停用后该账号将无法登录。`)) return;
  try{
    await api("/users/"+id,{method:"PATCH",body:JSON.stringify({is_active:next})});
    toast(next?"已启用":"已停用",true);
    if(A.user && id===A.user.id) await refreshMe();
    await listUsers();
  }catch(e){ toast((e&&e.message)||"操作失败"); }
}

/* ---------- 权限模板管理（快照语义：仅作新建用户时的快捷填充，与用户无绑定） ---------- */
/** 拉取权限模板列表并缓存到 _tpls。 */
async function tplLoad(){
  const res=await api("/permission-templates");
  _tpls=Array.isArray(res)?res:[];
  return _tpls;
}
/* ---------- 新建用户 ---------- */
// 门户→用户管理·新建用户弹窗：分配模块级权限（一级权限 module:*）。
// ⚠️ F5-11：模块清单**从后端派生**（`umModList()` —— /permissions/modules 的键，
//    或回落 /permissions 的 module:* 目录），不再硬编码；后端新增模块自动多一项。
//    后端 /users 创建时从空集合起步，前端提交所勾选的模块权限码，
//    模块内细粒度权限在「用户管理 → 权限」页签（本文件 up* 系列）再补。
async function uNewUser(){
  const mods = umModList();
  openModal(`<div class="sec-title">新建用户</div>
    <div class="row">
      <div><label>用户名 *</label><input id="nu_name" placeholder="登录名，如 zhangsan" autocomplete="off"></div>
      <div><label>中文名 *</label><input id="nu_full" placeholder="真实姓名"></div>
    </div>
    <div class="row">
      <div><label>邮箱</label><input id="nu_email" placeholder="选填"></div>
      <div><label>初始密码 *（至少 8 位）</label>
        <div class="d-flex u-row-center u-gap6" >
          <input id="nu_pwd" type="password" placeholder="至少 8 位" autocomplete="new-password">
          <button type="button" class="ghost sm wsnp" data-act="Users.pwdToggle" data-args="[&quot;nu_pwd&quot;, &quot;$el&quot;]">显示</button>
        </div></div>
    </div>
    <label class="sw"><input type="checkbox" id="nu_active" checked><span>创建后立即启用</span></label>
    <div class="sec-title u-mt14">模块权限分配</div>
    <div class="muted u-fs12 u-mv2-8" >勾选该用户可访问的模块（门户入口显隐由此决定）。模块内细粒度操作权限请保存后到「首页 → 用户管理 → 权限」页签里配置。</div>
    <div class="perm-grid" id="nu_modules">
      ${mods.map(m=>`<label class="perm-check">
        <input type="checkbox" class="np-chk" name="nu_module" data-code="${escA(m.code)}">
        <span><span class="t">${esc(m.name)}</span><span class="c">${esc(m.code)}</span></span>
      </label>`).join("")}
    </div>
    <div class="muted u-fs11 u-mt6">单模块账号可独立使用对应模块；供需匹配岗需同时授予供货/采购读权限（supply:read / purchase:read）。</div>
    <div id="nu_err" class="err"></div>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="Users.uCreateUser">创建</button>
    </div>`);
}
async function uCreateUser(){
  const err=$("#nu_err");
  const username=$("#nu_name").value.trim();
  const full=$("#nu_full").value.trim();
  const pwd=$("#nu_pwd").value;
  if(!username){ err.textContent="请填写用户名"; return; }
  if(!full){ err.textContent="请填写中文名"; return; }
  if(!pwd || pwd.length<8){ err.textContent="初始密码至少 8 位"; return; }
  const body={
    username, full_name:full,
    email:($("#nu_email").value.trim()||null),
    password:pwd,
    is_active:$("#nu_active").checked,
    permissions:permCollect("np")
  };
  err.textContent="创建中…";
  try{
    const r=await api("/users",{method:"POST",body:JSON.stringify(body)});
    toast("已创建用户 "+username,true);
    closeModal();
    if(r && r.id) global._uSelId=r.id;
    await listUsers();
  }catch(e){ err.textContent=(e&&e.message)||"创建失败"; }
}

/* ---------- 管理员重置他人密码 ---------- */
function uResetPwd(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  if(!u) return;
  openModal(`<div class="sec-title">重置密码 · ${esc(u.username)}</div>
    <div class="muted u-fs12 u-mv6-4" >将直接把「${esc(u.username)}」的密码改为下方新值，无需其原密码。</div>
    <label>新密码（至少 8 位）</label>
    <div class="d-flex u-row-center u-gap6" >
      <input id="rp_a" type="password" autocomplete="new-password">
      <button type="button" class="ghost sm wsnp" data-act="Users.pwdToggle" data-args="[&quot;rp_a&quot;, &quot;$el&quot;]">显示</button>
    </div>
    <label>确认新密码</label>
    <div class="d-flex u-row-center u-gap6" >
      <input id="rp_b" type="password" autocomplete="new-password">
      <button type="button" class="ghost sm wsnp" data-act="Users.pwdToggle" data-args="[&quot;rp_b&quot;, &quot;$el&quot;]">显示</button>
    </div>
    <div id="rp_err" class="err"></div>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="Users.uDoResetPwd" data-args="${escA(JSON.stringify([(u.id)]))}">确认重置</button>
    </div>`);
}
async function uDoResetPwd(id){
  const err=$("#rp_err");
  const a=$("#rp_a").value, b=$("#rp_b").value;
  if(!a || a.length<8){ err.textContent="新密码至少 8 位"; return; }
  if(a!==b){ err.textContent="两次输入的新密码不一致"; return; }
  err.textContent="提交中…";
  try{
    await api(`/users/${id}/reset-password`,{method:"POST",body:JSON.stringify({new_password:a})});
    toast("密码已重置",true);
    closeModal();
  }catch(e){ err.textContent=(e&&e.message)||"重置失败"; }
}

/* ---------- MCP 只读服务令牌（签发/重置，D-20） ---------- */
function uMcpToken(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  if(!u) return;
  if(!u.is_active){ toast("账号已停用，无法签发 MCP 令牌"); return; }
  // 内容模式（0053）：默认脱敏 —— 检索与正文都只给清洗后的文本。
  // ⚠️ 开启明文需**目标账号已具备 mcp:plaintext 权限**（后端双重判定的一半），
  //    否则接口 400；故此处直接禁用复选框并说明原因，避免「勾了却存不上」的困惑。
  const canPlain = ((u.permissions||[]).indexOf("mcp:plaintext") >= 0);
  const plainHint = canPlain
    ? "改动<b>即时生效</b>，无需重签令牌（同一枚令牌即可切换）。"
    : `<span class="u-cbad">该账号未获「MCP 令牌读取明文」权限 —— 请先到「首页 → 用户管理 → 权限」页签选中该账号、勾选该项并保存，再回到这里打开本开关（顺序反了会报 400）。</span>`;
  openModal(`<div class="sec-title">MCP 只读服务令牌 · ${esc(u.username)}</div>
    <div class="muted u-fs12 u-para u-lh17var u-m6-0-4var">
      签发供外部 Agent（MCP 客户端）检索资料库用的只读令牌。<br>
      ⚠️ 本次操作会<b>作废该账号此前签发的全部令牌</b>（含主/媒体/MCP）——签发与重置二合一。
    </div>
    <label>内容模式</label>
    <div class="muted u-fs12 u-para u-lh17var u-m2-0-6var">
      默认<b>脱敏</b>：检索与正文都只给清洗后的文本（PII 显示为 [手机号] 等占位符）。<br>
      ${plainHint}
    </div>
    <label><input type="checkbox" class="libtag-ck u-wauto" id="mc_plain"
      ${u.mcp_allow_plaintext ? "checked" : ""} ${canPlain ? "" : "disabled"}> 允许读取明文（含 PII）</label>
    <div class="u-mt8 u-row-end u-df">
      <button class="sm primary" data-act="Users.uSaveMcpPlain" data-args="${escA(JSON.stringify([(u.id)]))}"
        ${canPlain ? "" : "disabled"}>保存内容模式</button>
    </div>
    <label>令牌范围</label>
    <select id="mc_scope" class="u-w100">
      <option value="mcp_kb:read" selected>资料库检索 · mcp_kb:read（默认）</option>
      <option value="mcp:read">资料库 + 业务数据只读 · mcp:read</option>
    </select>
    <label>有效期</label>
    <select id="mc_days" class="u-w100">
      <option value="30">30 天</option>
      <option value="90" selected>90 天（默认）</option>
      <option value="180">180 天</option>
      <option value="365">365 天</option>
    </select>
    <div id="mc_err" class="err"></div>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="Users.uDoMcpToken" data-args="${escA(JSON.stringify([(u.id)]))}">签发令牌</button>
    </div>`);
}
async function uDoMcpToken(id){
  const err=$("#mc_err");
  if(!err) return;
  const days=parseInt(($("#mc_days")||{}).value||"90",10);   // 兜底与后端默认一致（90d，R-0146 A2）
  const scope=($("#mc_scope")||{}).value||"mcp_kb:read";     // 默认资料库只读，不静默扩权
  err.textContent="签发中…";
  try{
    const r=await api(`/users/${id}/mcp-token`,{method:"POST",body:JSON.stringify({expires_days:days,scope})});
    const modal=$("#modalBody")||document.body;
    // 一次性展示令牌（服务端不存明文）：只读输入框 + 复制按钮 + 醒目警告
    modal.innerHTML=`<div class="sec-title">MCP 令牌已签发 · 仅此一次展示</div>
      <div class="muted u-fs12 u-para u-lh17var u-m6-0-4var">
        范围 <b>${esc(scope)}</b> · 有效期 <b>${esc(r.expires_days)} 天</b>。<span class="u-cbad">请立即复制并保存到 MCP 客户端配置
        （stdio 写环境变量 MCP_TOKEN；HTTP 配 Authorization: Bearer 头）；关闭本窗口后无法再次查看，遗失需重新签发（会作废旧令牌）。</span>
      </div>
      <textarea id="mc_out" readonly class="u-w100 mc-token-out"
        data-act="this.select">${esc(r.mcp_token)}</textarea>
      <div class="u-mt14 u-row-end u-df" >
        <button class="sm" data-act="Users.mcCopy">复制令牌</button>
        <button class="ghost sm" data-act="closeModal">完成</button>
      </div>`;
  }catch(e){ err.textContent=(e&&e.message)||"签发失败"; }
}
function mcCopy(){
  const el=$("#mc_out");
  if(!el) return;
  el.select();
  let ok=false;
  try{ ok=document.execCommand("copy"); }catch(_){}
  // 现代 Clipboard API 兜底
  if(!ok && navigator.clipboard){ navigator.clipboard.writeText(el.value).then(()=>toast("已复制",true)).catch(()=>{}); return; }
  toast(ok?"已复制":"请手动复制",ok);
}

/* 保存「MCP 明文读取」开关（0053）：**即时生效，不需要重签令牌**
 * —— 判定在每次 MCP 调用时读 DB（app/mcp/auth.py::plaintext_allowed），
 *    所以手上那枚令牌字符串不变也能立刻切换明文/脱敏。
 * ⚠️ 后端还要求目标账号已具备 mcp:plaintext 权限，否则 400；
 *    复选框在无权限时已被禁用，此处仍如实展示接口报错。 */
async function uSaveMcpPlain(id){
  const el=$("#mc_plain"), err=$("#mc_err");
  if(!el) return;
  if(err) err.textContent="保存中…";
  try{
    const r=await api(`/users/${id}/mcp-plaintext`,{method:"PUT",body:JSON.stringify({allow:!!el.checked})});
    if(err) err.textContent="";
    // 回写列表缓存：列表当前不展示该字段，但**下次打开本弹窗要读到新值**，
    // 否则复选框会显示成改动前的状态（静默误导）。
    const cached=(global._uUsers||[]).find(x=>x.id===id);
    if(cached) cached.mcp_allow_plaintext=r.mcp_allow_plaintext;
    toast(r.mcp_allow_plaintext ? "已开启明文读取（即时生效）" : "已切回脱敏模式（即时生效）", true);
  }catch(e){ if(err) err.textContent=(e&&e.message)||"保存失败"; }
}

/* ---------- 删除用户（展示用户名防误删 + 二次确认，R-20） ---------- */
async function uDelUser(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  if(!u) return;
  // R-0364：原为「手写 openModal 确认框 + 点删除后再弹 confirmOverlay」**双重确认**，
  //   收敛为统一入口的**单次**确认（文案含账号名与不可撤销说明，信息量不减）。
  //   ⚠️ 这里刻意不再写 `**粗体**`：账号名走 esc 后是纯文本，交给 _cfMsg 反而会被当标记。
  const who = u.full_name ? `${u.username}（${u.full_name}）` : u.username;
  const ok = await confirmOverlay(
    `即将删除账号：${who}\n此操作不可撤销。若该账号已产生业务数据（合同 / 单据 / 数量调整等），后端将拒绝删除，届时请改为「停用」。`,
    { okText: "删除", danger: true });
  if(!ok) return;
  await uDoDelUser(id);
}
async function uDoDelUser(id){
  const u=(global._uUsers||[]).find(x=>x.id===id);
  if(!u) return;
  // ⚠️ R-0364：确认已上移到 `uDelUser`（统一入口、单次）。这里再确认一次就退回了双重确认，
  //   且 `#du_err` 宿主已随手写弹窗一起消失 ⇒ 错误统一走 toast。
  //   ⚠️ 不再 closeModal()：同上，会误关无关的底层弹窗。
  try{
    await api("/users/"+id,{method:"DELETE"});
    toast("用户已删除",true);
    if(global._uSelId===id) global._uSelId=null;
    await listUsers();
  }catch(e){
    toast((e&&e.message)||"删除失败");
  }
}

/* ---------- 我的账号：只读权限摘要 + 本人改密（所有登录用户可用，R-17/R-18） ---------- */
/**
 * 「我的权限」只读卡片。
 * @param {boolean} bare true = 弹窗内使用（不套 .card 外框）
 */
function myPermsCardHtml(bare){
  const perms=myPerms();
  const own={}; perms.forEach(p=>{ own[String(p)]=true; });
  const known={}; (_permCatalog||[]).forEach(p=>{ if(p&&p.code) known[p.code]=true; });
  let body="";
  permGroups().forEach(g=>{
    const hit=g.items.filter(p=>own[p.code]===true);
    if(hit.length===0) return;
    const isAll=(g.items.length>1 && hit.length===g.items.length);
    body+=`<div class="perm-group">
      <div class="perm-group-title">${esc(g.t)}${isAll?` <span class="pill ok u-fs11">全部</span>`:""}</div>
      <div class="perm-grid">${hit.map(p=>_permCard(p.code)).join("")}</div></div>`;
  });
  const others=perms.filter(p=>known[p]!==true);
  if(others.length>0){
    body+=`<div class="perm-group"><div class="perm-group-title">其他</div>
      <div class="perm-grid">${others.map(_permCard).join("")}</div></div>`;
  }
  if(!body) body=`<div class="muted u-mt8">当前账号暂未分配任何业务权限，请联系管理员开通。</div>`;
  const u=A.user||{};
  const inner=`<div class="perm-head u-jcsb" >
      <div class="sec-title libtag-ck" >我的权限</div>
      <button class="ghost sm" data-act="Users.openChangePwd">修改我的密码</button>
    </div>
    <div class="kv u-mv12-6" >
      <b>用户名</b><span>${esc(u.username)}</span>
      <b>中文名</b><span>${esc(u.full_name)||"—"}</span>
      <b>权限项数</b><span>${fmt(perms.length)} / ${fmt((_permCatalog||[]).length)}${isAdminUser()?` <span class="pill ok u-fs11">管理员</span>`:""}</span>
    </div>
    <div class="muted u-fs12 u-mb4" >权限由管理员在「首页 → 用户管理 → 权限」页分配，如需调整请联系管理员。</div>
    ${body}`;
  return bare? `<div>${inner}</div>` : `<div class="card">${inner}</div>`;
}

/** 顶栏「我的账号」：任何登录用户都能查看自己的权限并改密。 */
async function openMyAccount(){
  try{ await loadPermCatalog(); }
  catch(e){ toast("权限目录加载失败："+((e&&e.message)||"")); return; }
  await refreshMe();
  openModal(`<div class="u-scroll u-mxh66vh" >${myPermsCardHtml(true)}</div>
    <div class="u-mt14 d-flex u-jcfe"><button class="sm" data-act="closeModal">关闭</button></div>`);
}

/** 本人修改密码弹窗（POST /auth/change-password，需原密码）。 */
function openChangePwd(){
  openModal(`<div class="sec-title">修改我的密码</div>
    <label>原密码</label>
    <div class="d-flex u-row-center u-gap6" >
      <input id="cp_old" type="password" autocomplete="current-password">
      <button type="button" class="ghost sm wsnp" data-act="Users.pwdToggle" data-args="[&quot;cp_old&quot;, &quot;$el&quot;]">显示</button>
    </div>
    <label>新密码（至少 8 位，且不能与原密码相同）</label>
    <div class="d-flex u-row-center u-gap6" >
      <input id="cp_new" type="password" autocomplete="new-password">
      <button type="button" class="ghost sm wsnp" data-act="Users.pwdToggle" data-args="[&quot;cp_new&quot;, &quot;$el&quot;]">显示</button>
    </div>
    <label>确认新密码</label>
    <div class="d-flex u-row-center u-gap6" >
      <input id="cp_new2" type="password" autocomplete="new-password">
      <button type="button" class="ghost sm wsnp" data-act="Users.pwdToggle" data-args="[&quot;cp_new2&quot;, &quot;$el&quot;]">显示</button>
    </div>
    <div id="cp_err" class="err"></div>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="Users.doChangePwd">保存</button>
    </div>`);
}
async function doChangePwd(){
  const err=$("#cp_err");
  const o=$("#cp_old").value, n=$("#cp_new").value, n2=$("#cp_new2").value;
  if(!o){ err.textContent="请输入原密码"; return; }
  if(!n || n.length<8){ err.textContent="新密码至少 8 位"; return; }
  if(n===o){ err.textContent="新密码不能与原密码相同"; return; }
  if(n!==n2){ err.textContent="两次输入的新密码不一致"; return; }
  err.textContent="提交中…";
  try{
    await api("/auth/change-password",{method:"POST",body:JSON.stringify({old_password:o,new_password:n})});
    toast("密码已修改",true);
    closeModal();
  }catch(e){ err.textContent=(e&&e.message)||"修改失败"; }
}

/* ---------- 物资库编辑表单 ---------- */


    /* ==================== 「权限」/「权限模板」两个子页签共用的两层权限编辑器 ====================
   两个实例（`up_` = 某个人 / `tp_` = 某个权限模板）**共用同一套渲染与联动逻辑**，
   只有「左侧列表 + 保存去处」不同（PATCH /users/{id} ↔ POST|PATCH /permission-templates）。
   为什么复用而不是各写一套（R-0132 的定位决策，2026-09-25）：两者的 permissions 是**同一个形状**
   （同一份目录、同一个白名单、同一个写入函数 normalize_permissions），各用一套界面早晚出现
   「模板里能配的、用户那儿配不到」或反过来。

   ⚠️ 三条硬约定（改这里之前先读）：
   ① DOM id 一律带**实例前缀**（`up_l1cnt` / `tp_l1cnt`），实例内的查询一律 `edRoot(pfx)` 限定作用域。
      两个实例的 DOM **会同时存在**于文档中（各自藏在各自的 section）⇒ 用全局 id / 全局选择器
      查询会命中另一个实例（原型期真机实测过：探针按 document.querySelector 取到的是隐藏实例，
      断言看着全绿，其实什么都没验到）。
   ② 两实例**各持一份草稿**（保存端点不同）⇒ 在权限页改一半、跑去模板页看、再回来**改动仍在**，
      所以切子页签**不需要**拦截。拦截只留给会丢改动的动作：换人 / 换模板 / 套用模板 / 新建 / 删除。
   ③ 🔗 **准入是模块内权限的前提**（使用者 2026-09-26 定的规则）：
      模块未准入 ⇒ 其名下权限**一律取消勾选**；关闭准入时把该模块下已勾的项**记住**，
      重新打开准入时**原样恢复**（未保存的改动不算数，只有点保存才会真正落库）。
      实现三处：`umNormalize()`（落面板时收起）/ `umCascadeOff|On()`（交互时收 / 恢复）/
      `edCollect()`（保存路径再兜一次底，不指望界面）。

   ⚠️ 零内联样式 / 零内联事件（§4.5 / §4.6）：颜色走 CSS 变量，交互走 data-act 委托。 */

/** 模块访问码的**显示文案**（品牌名 + 一句说明）—— 只是文案，不是清单真源。
 *  ⚠️ F5-11：**模块清单与顺序**由 `umModList()` 从 `GET /permissions/modules`
 *     （后端 `MODULE_SCOPE` 的键）派生，失败时回落 `GET /permissions` 的 `module:*` 目录；
 *     后端新增模块 ⇒ 界面自动多一行，未登记文案时名称回落权限码/目录标签。
 *     「实际闸门 + 所属分组」一律来自 `/permissions/modules`（唯一真源）。 */
const UM_MODULE_META = {
  "module:contract":      { name:"合同管理",   desc:"供货 / 采购 / 物流 / 匹配 / 往来单位" },
  "module:library":       { name:"资料库",     desc:"项目资料 / 文档管理 / 标签检索" },
  "module:commissioning": { name:"调试管理",   desc:"项目台账 / 逐项调试 / 模板 / 统计" },
  "module:warehouse":     { name:"仓库管理",   desc:"库存台账 / 出入库 / 调拨 / 盘点 / 仓库档案" },
  "module:material":      { name:"物资主数据", desc:"物料档案 / 套件组成 / 导入导出" }
};

/** 模块清单（F5-11 单真源）：顺序 = `/permissions/modules` 键序；加载失败时回落 `/permissions` 的
 *  `module:*` 目录项。返回 [{code, name, desc}] —— 后端新增模块码时界面自动多一项。 */
function umModList(){
  const sc = global._moduleScope || {};
  let codes = Object.keys(sc);
  if(!codes.length){
    (_permCatalog||[]).forEach(p=>{
      const c = String((p && p.code) || "");
      if(c.indexOf("module:") === 0 && codes.indexOf(c) < 0) codes.push(c);
    });
  }
  return codes.map(c=>{
    const mt = UM_MODULE_META[c] || {};
    return { code: c, name: mt.name || permLabel(c) || c, desc: mt.desc || "" };
  });
}

global._moduleScope = null;   // {module 码: {gates:[...], groups:[...]}}，懒加载缓存
global._permBundles = null;   // {modules:{mod:{read,operate,sensitive}}, system:[], sensitive:[]}，懒加载缓存
global._umMemo = {};          // pfx -> {模块准入码: [因它关闭而被取消勾选的权限码]}（未保存的"暂存"）
global._umOrig = { up: [], tp: [] };      // 进入时的**界面值**快照（脏标记基准）
global._umRaw  = { up: [], tp: [] };      // 服务端原值（保存前提示「会一并移除 N 项」用）
global._umMeta = { name: "", desc: "" };  // 模板实例的名称/描述草稿
global._umMetaSnap = { name: "", desc: "" };
global._edLocked = {};                    // pfx -> 整体锁定（admin 账号）

async function loadModuleScope(){
  if(global._moduleScope) return global._moduleScope;
  let r = null;
  try{ r = await api("/permissions/modules"); }
  catch(e){
    // F5-09：失败**不缓存**空对象（此前存 {} ⇒ 本会话永不重试，准入提示静默缺失）；给可见提示
    console.warn("[users] 模块口径加载失败（准入表会退化为无闸门提示）", e);
    if (global.toast) global.toast("权限模块口径加载失败：模块准入提示暂不可用，请稍后重试", false);
    return null;
  }
  global._moduleScope = (r && typeof r === "object") ? r : {};
  return global._moduleScope;
}

async function loadPermissionBundles(){
  if(global._permBundles) return global._permBundles;
  let r = null;
  try{ r = await api("/permissions/bundles"); }
  catch(e){ console.warn("[users] 模块包数据加载失败，回退为逐项权限表", e); }
  global._permBundles = (r && typeof r === "object" && r.modules) ? r : null;
  return global._permBundles;
}

/** 某模块三态按钮的 HTML（data-um-bstate 供 e2e/同步使用；码/包组成全部来自接口）。 */
function umBundleBtnHtml(mod, st, txt){
  return `<button type="button" class="um-segbtn" data-um-bstate="${escA(st)}"
    data-act="Users.edBundleClick" data-args="${escA(JSON.stringify([mod, st, '$el']))}">${esc(txt)}</button>`;
}

/** 模块权限包（三态 + 敏感动作 + 系统管理）：只用接口返回的包组成，不写死层-2码。 */
function edBundleHtml(pfx, perms, locked){
  const pb = global._permBundles;
  if(!pb) return "";
  const has = c => (perms||[]).indexOf(c) >= 0;
  const cards = umModList().map(m=>{
    const b = (pb.modules||{})[m.code] || {read:[],operate:[],sensitive:[]};
    const sens = (b.sensitive||[]).map(c=>`<label class="um-sensrow">
        <input type="checkbox" data-um-sens="${escA(c)}" ${has(c)?"checked":""} ${locked?"disabled":""}
          ${has(m.code)?"":"disabled"} aria-label="敏感动作 ${escA(permLabel(c))}"
          data-act="Users.edSensitiveClick" data-ev="change" data-args="[&quot;$el&quot;]">
        <span class="um-sens-txt">⚠ ${esc(permLabel(c))} <span class="um-mono">${esc(c)}</span></span></label>`).join("");
    return `<div class="um-bundle" data-um-bundle="${escA(m.code)}">
      <div class="um-bundle-hd"><b>${esc(m.name)}</b>
        <span class="muted u-fs12">${esc(m.desc)}</span>
        <span class="fx1"></span>
        <span class="pill ${has(m.code)?"ok":"warn"}" data-um-bsum-pill="${escA(m.code)}"></span>
      </div>
      <div class="um-seg" role="group" aria-label="${escA(m.name)}权限包">
        ${umBundleBtnHtml(m.code,"none","不可见")}
        ${umBundleBtnHtml(m.code,"read","只读")}
        ${umBundleBtnHtml(m.code,"operate","可操作")}
        <span class="um-bsum" data-um-bsum="${escA(m.code)}"></span>
      </div>
      <div class="um-sens" data-um-sensbox="${escA(m.code)}">
        <span class="um-sens-hd">敏感动作（需单独勾选，不随「可操作」自动授予）：</span>
        ${sens || '<span class="muted u-fs12">无</span>'}
        <span class="muted u-fs12 um-senshint" data-um-senshint="${escA(m.code)}"></span>
      </div>
    </div>`;
  }).join("");
  const sysRows = (pb.system||[]).map(c=>`<label class="um-sysrow">
      <input type="checkbox" data-um-system="${escA(c)}" ${has(c)?"checked":""} ${locked?"disabled":""}
        aria-label="${escA(permLabel(c))}" data-act="Users.edSystemClick" data-ev="change" data-args="[&quot;$el&quot;]">
      <span>${esc(permLabel(c))} <span class="um-mono">${esc(c)}</span></span></label>`).join("");
  return `<div class="um-layer"><span class="um-num">0</span><b>模块权限包 —— 选模块就能用（默认按需授权，未授即不可见）</b>
      <span class="fx1"></span>${locked?'<span class="pill warn">系统内置·不可编辑</span>':""}</div>
    <p class="muted u-fs12 u-lh17 u-mb8">「可操作」只给该模块的常规功能；<b>过账 / 调账 / 档案 / 阶段编排 / 系统管理</b>默认不打包，需在下方单独勾选。
      底层仍存现有细粒度权限码（无迁移、后端判定不变）；权限不足时既有请求仍会被后端 403 拦截。
      <br><b>单模块账号可独立使用对应模块全部功能</b>（跨模块只读走最小候选接口）；<b>供需匹配岗</b>（match:write）需同时授予供货/采购读权限（supply:read / purchase:read）。</p>
    <div class="um-bundles">${cards}</div>
    <div class="um-sysbox"><b>系统管理（独立显式勾选，不进任何模块包）</b>
      <div class="um-sysrows">${sysRows || '<span class="muted u-fs12">无</span>'}</div></div>`;
}

/** 旧两层表（准入 + 逐项权限）：收进「高级」折叠区；无模块包数据时直接展开作为回退。 */
function edAdvancedHtml(pfx, perms, locked){
  const body = edL1Html(pfx, perms, locked) + edL2Html(pfx, perms, locked);
  if(!global._permBundles){
    return `<div class="err u-mb8">模块包数据加载失败，已回退为逐项权限表。</div>${body}`;
  }
  return `<details class="um-adv"><summary>高级：逐项权限（专业）</summary>${body}</details>`;
}

/** 分组名 -> 模块访问码（供下半表把「模块未准入」的分组压暗）。 */
function umGroupModule(name){
  const sc = global._moduleScope || {};
  const ms = Object.keys(sc);
  for(let i=0;i<ms.length;i++){
    const gs = (sc[ms[i]] && sc[ms[i]].groups) || [];
    if(gs.indexOf(name) >= 0) return ms[i];
  }
  return null;
}

/** 权限码 -> 所属模块访问码；**系统级码**（dashboard / settings / user:manage / mcp:plaintext…
 *  这些不属于任何模块分组）返回 null ⇒ 它们**永不**受准入规则牵连。 */
function umCodeModule(code){
  const c = String(code==null?"":code);
  if(c.indexOf("module:") === 0) return null;    // 准入码自己不算"模块内权限"
  const cat = _permCatalog || [];
  for(let i=0;i<cat.length;i++){
    if(cat[i] && cat[i].code === c) return umGroupModule(String(cat[i].group||"其他"));
  }
  return null;
}

/** 某模块准入码名下的**全部**层-2 权限码（按目录顺序；不写死清单）。 */
function umModCodes(modCode){
  const out = [];
  (_permCatalog||[]).forEach(p=>{ if(p && p.code && umCodeModule(p.code) === modCode) out.push(p.code); });
  return out;
}

/** 层-2 权限码总数（不含 module:* 准入码）—— 用于「已勾 N / M 个码」。 */
/** 第 2 层要展示的分组：**排除「模块访问」那一组**（该组的码是否全是 module: 码，由后端的模块口径判定）。
 *  ⚠️ 判定真源是 `GET /permissions/modules`（后端 `MODULE_SCOPE`），不是"码前缀"写法。
 *  ⚠️ `edL2Html` 与 `umTotalCodes()` **必须共用本函数** —— 各写一份的话，模块口径加载失败（`{}`）时
 *     表格会多渲染一组（准入组），计数却仍按前缀排除 ⇒ 出现「已勾 3 / 0 个码」这种自相矛盾。 */
function edL2Groups(){
  const sc = global._moduleScope || {};
  return permGroups().filter(g => !g.items.every(p => !!sc[p.code]));
}

/** 层-2 权限码总数（不含 module:* 准入码）—— 用于「已勾 N / M 个码」。
 *  ⚠️ 与 `edL2Html` 用**同一个分组来源**，保证分母 = 实际渲染出来的行数。 */
function umTotalCodes(){
  let n = 0;
  edL2Groups().forEach(g=>{ n += g.items.length; });
  return n;
}

/** 实例 → 右栏容器 id（两个实例各自的落点）。 */
function edHost(pfx){ return pfx === "tp" ? "um_tpl_panel" : "um_perm_panel"; }
function edRoot(pfx){ return document.getElementById(edHost(pfx)); }

/** 写"行内消息"（错误/提示）：同时把全文写进 `title`。
 *  ⚠️ 2026-09-26（使用者要求把红字挪进按钮行）：槽用 `.inline-msg`（**单行 + 省略号**）
 *     ⇒ 文案再长也不改变行高（行高由同行的按钮决定）⇒ 出现/消失不再顶动页面；
 *     被省略号截掉的部分靠 `title` 悬停读全，所以**每次写入都要同步 title**。 */
function edMsg(id, txt){
  const el = document.getElementById(id);
  if(!el) return;
  const s = txt || "";
  el.textContent = s;
  el.title = s;
}
/** 事件源元素 → 它属于哪个实例。
 *  ⚠️ 必须用 `closest(容器)` 反推，**不能**用 document.querySelector**（两实例同时在文档里）。 */
function edPfxOf(el){
  if(!el || !el.closest) return null;
  if(el.closest("#um_tpl_panel")) return "tp";
  if(el.closest("#um_perm_panel")) return "up";
  return null;
}

/** 落面板前把「未准入模块名下的权限」收起，并把收起的项记进 memo（供重开准入时恢复）。
 *  ⚠️ 只在**渲染**面板时调用（`upPanelHtml` / `tplPanelHtml` 各一次），**不要**放进 `edSync()` ——
 *     否则交互里刚打开准入勾上的项会被下一轮 sync 又收走（勾了立刻弹回去，看起来像坏了）。
 *  @return 收起后的权限数组（界面初始勾选 = 这个） */
function umNormalize(pfx, perms){
  const memo = global._umMemo[pfx] = {};
  const keep = [];
  (perms||[]).forEach(c=>{
    const mod = umCodeModule(c);
    if(mod && (perms||[]).indexOf(mod) < 0){
      if(!memo[mod]) memo[mod] = [];
      if(memo[mod].indexOf(c) < 0) memo[mod].push(c);
      return;
    }
    keep.push(c);
  });
  return keep;
}

/** 关闭某模块准入 ⇒ 它名下已勾的权限**取消勾选并记住**（用户 2026-09-26 的便捷要求）。
 *  ⚠️ 只动界面（草稿），**不落库** —— 重新打开准入即可原样恢复。 */
function umCascadeOff(pfx, modCode){
  const p = edRoot(pfx);
  if(!p) return;
  const memo = global._umMemo[pfx] || (global._umMemo[pfx] = {});
  const got = [];
  umModCodes(modCode).forEach(c=>{
    const el = p.querySelector('[data-um-code="'+c+'"]');
    if(el && el.checked){ el.checked = false; got.push(c); }
  });
  memo[modCode] = got;
}
/** 重新打开某模块准入 ⇒ 把上次因它关闭而取消的权限**原样恢复**（然后清空这份记忆）。 */
function umCascadeOn(pfx, modCode){
  const p = edRoot(pfx);
  if(!p) return;
  const memo = global._umMemo[pfx] || (global._umMemo[pfx] = {});
  (memo[modCode]||[]).forEach(c=>{
    const el = p.querySelector('[data-um-code="'+c+'"]');
    if(el) el.checked = true;
  });
  delete memo[modCode];
}

/** 「写类码 ⇒ 隐含要求的读类码」的**显式**那一半（其余由 `X:write` 前缀自动派生）。
 *  ⚠️ 与后端 `app/permissions.py::_READ_IMPLIED_EXPLICIT` **逐字一致** ——
 *     守卫 `tests/api/test_module_admission_contract.py::test_js_read_implied_mirror_matches_backend`
 *     会核对两份，**别只改一边**（只改后端 ⇒ 界面不联动、保存时莫名报红字；
 *     只改前端 ⇒ 后端不拦，绕过界面照样能配出不自洽的组合）。
 *  ⚠️ 判据（2026-11-28 复核）：凡「改数据用这个码、看数据用另一个码」就必须登记；
 *     `warehouse:adjust` / `warehouse:config` / `commissioning:stage_manage` 此前漏配 ⇒ 已补。
 *     `match:write` 的读侧是合同级 supply:read / purchase:read，不在此表（非 1:1）。 */
const UM_READ_IMPLIED_EXPLICIT = {
  "commissioning:report": "commissioning:read",
  "commissioning:stage_manage": "commissioning:read",
  "warehouse:post": "warehouse:read",
  "warehouse:adjust": "warehouse:read",
  "warehouse:config": "warehouse:read"
};

/** 某权限码隐含要求哪个读码（R-0147）。派生规则与后端同源：`X:write` → `X:read`（该读码存在时）。
 *  @return 需要一并勾上的读码；没有则返回 "" */
function umReadImplied(code){
  if(code && code.slice(-6) === ":write"){
    const read = code.slice(0, -6) + ":read";
    if((_permCatalog||[]).some(c=>c.code === read)) return read;
  }
  return UM_READ_IMPLIED_EXPLICIT[code] || "";
}

/** 一致性提醒的**唯一生成处**（准入表 3 行共用；两个实例也共用）。
 *  ⚠️ 措辞面向使用者：不提方位词（"左侧/下方"会被读成另一个位置）、不出现文件名/函数名/状态码、
 *     也不描述"现状的坏处"—— 只说「他进去之后会发生什么」+「怎么消掉这条提醒」。
 *  ⚠️ 2026-09-26 起**只剩一个方向**：反方向「给了查看权限却关着入口」已由新规则消灭 ——
 *     模块未准入时，它名下的权限会被 `umNormalize()` 一并取消勾选 ⇒ 闸门恒为 0，
 *     那个分支永远不会命中。**不是**因为它错了才删（它当时是对的），而是规则变了。
 *     若日后放宽「未准入也允许保留权限」，这个分支要连同文案一起加回来。 */
function upWarnHtml(on, gateOn, name){
  if(on && !gateOn){
    return `<div class="um-warn">⚠️ 已允许进入「${esc(name)}」，但没有任何<b>能查看内容</b>的权限：他进得去，却什么都看不到。`
      + `<br>⇒ 要让内容可见，请在<b>第 2 层</b>里勾上对应的「查看…」权限（这一列的提示会随之变绿）。</div>`;
  }
  return "";
}

/** 第 1 层：模块准入表（模块 / 权限码 / 说明 / 实际闸门 / 准入）。 */
function edL1Html(pfx, perms, locked){
  const has = c => perms.indexOf(c) >= 0;
  const sc = global._moduleScope || {};
  const memo = global._umMemo[pfx] || {};
  const rows = umModList().map(m=>{
    const gates = (sc[m.code] && sc[m.code].gates) || [];
    let gateOn = 0;
    const chips = gates.map(g=>{
      const got = has(g);
      if(got) gateOn++;
      return `<span class="um-gt${got?" on":""}" data-um-gate="${escA(g)}">${esc(permLabel(g))}</span>`;
    }).join("") || `<span class="muted u-fs12">（后端未声明闸门）</span>`;
    const warn = upWarnHtml(has(m.code), gateOn, m.name);
    const n = (memo[m.code]||[]).length;
    return `<tr>
      <td><b>${esc(m.name)}</b></td>
      <td class="um-mono">${esc(m.code)}</td>
      <td class="muted u-fs12">${esc(m.desc)}</td>
      <td>${chips}</td>
      <td class="um-acc">
        <input type="checkbox" class="um-sw" name="um_module" data-um-mod="${escA(m.code)}" ${has(m.code)?"checked":""} ${locked?"disabled":""}
          aria-label="允许进入${escA(m.name)}" data-act="Users.edOnChange" data-ev="change" data-args="[&quot;$el&quot;]">
        <span class="um-memo" data-um-memo="${escA(m.code)}">${n?("已收起 "+n+" 项 · 重开即恢复"):""}</span>
      </td></tr>
    <tr class="${warn?"":"hidden"}" data-um-warn="${escA(m.code)}"><td colspan="5">${warn}</td></tr>`;
  }).join("");
  return `<div class="um-layer"><span class="um-num">1</span><b>模块准入 —— 他能不能进这个模块</b>
      <span class="fx1"></span>
      ${locked?`<span class="pill warn">系统内置·不可编辑</span>`:""}
      <span class="pill" id="${pfx}_l1cnt"></span></div>
    <p class="muted u-fs12 u-lh17 u-mb8">每个开关对应门户上的一张卡片（一个模块入口）。
      本表由后端的<b>「模块访问」权限码</b>生成：后端新增一个模块码，这里就自动多一行。
      （门户上的「用户管理」卡片属系统管理权限 <span class="um-mono">user:manage</span>，不在本表。）</p>
    <div class="um-hint u-mb8">🔗 <b>模块准入是它名下权限的前提</b>：关掉某个模块的准入，该模块里<b>已勾的权限会一并取消勾选</b>
      （这时还没保存）；把准入重新打开，刚才取消的那些会<b>自动恢复</b>。
      要真正移除这些权限，关闭准入后点<b>保存</b>即可。</div>
    <div class="tbl-scroll u-mb8"><table><colgroup class="um-l1col">
        <col><col><col><col><col></colgroup><thead><tr>
      <th>模块</th><th>权限码</th><th>说明</th>
      <th>实际闸门（决定他看得见内容）</th><th class="um-acch">准入</th>
    </tr></thead><tbody>${rows}</tbody></table></div>
    <div class="um-hint u-mb12">🔎 <b>「进得去」≠「看得见」</b>：上面的<b>准入</b>只决定首页上那张卡片显不显示；
      真正决定他能不能看到内容的，是同一行的<b>「实际闸门」</b>。两边对不上时本页会<b>当场提醒</b>。</div>`;
}

/** 第 2 层：模块内权限表（按目录分组排成一张表；准入那 3 个码不在这里重复）。
 *  ⚠️ 「哪些组属于准入层」由**后端口径**判定（该组的码是否全是 module: 码），不硬编码分组名。 */
function edL2Html(pfx, perms, locked){
  const has = c => perms.indexOf(c) >= 0;
  const gs = edL2Groups();
  const body = gs.map(g=>{
    const mod = umGroupModule(g.t);
    const off = !!(mod && !has(mod));
    const n = g.items.filter(p=>has(p.code)).length;
    const head = `<tr class="um-grp"><td colspan="3">${esc(g.t)}
      <span class="pill" data-um-gc="${escA(g.t)}">已勾 ${n} / ${g.items.length}</span>
      ${mod?`<span class="pill warn${off?"":" hidden"}" data-um-off="${escA(g.t)}">模块未准入</span>`:""}</td></tr>`;
    const rows = g.items.map(p=>`<tr class="${off?"um-off":""}" data-um-row="${escA(g.t)}">
      <td class="tac"><input type="checkbox" class="u-wauto" name="um_perm" data-um-code="${escA(p.code)}"
        ${has(p.code)?"checked":""} ${(locked||off)?"disabled":""} aria-label="${escA(p.label||p.code)}"
        data-act="Users.edOnChange" data-ev="change" data-args="[&quot;$el&quot;]"></td>
      <td>${esc(p.label||p.code)}</td>
      <td class="um-mono">${esc(p.code)}</td></tr>`).join("");
    return head + rows;
  }).join("");
  return `<div class="um-layer"><span class="um-num">2</span><b>模块内权限 —— 进去之后他能做什么</b>
      <span class="fx1"></span><span class="pill" id="${pfx}_l2cnt"></span></div>
    <p class="muted u-fs12 u-lh17 u-mb8">按后端给的 <span class="um-mono">group</span> 分 ${gs.length} 组排成一张表，
      超了<b>表内滚动</b>（组标题吸顶）。准入那 ${umModList().length} 行在上半，不在这里重复。</p>
    <div class="um-tblbox"><table><tbody>${body}</tbody></table></div>
    <div class="muted u-fs12 u-mt8">灰底 + 点不动 = 该组所属模块没准入（打开上面那个模块的准入即可勾选，被自动取消的项会原样恢复）。</div>
    <div class="muted u-fs12 u-mt6" id="${pfx}_tip"></div>`;
}

/** 收集当前勾选（按目录顺序，保证与后端存储顺序稳定可比）。
 *  ⚠️ **保存路径的兜底**：未准入模块名下的码一律剔除 —— 界面上它们已是未勾 + 点不动，
 *     但保存不能只指望界面（§「凡绕过 schema 的取数点都要单列覆盖」的同族教训）。 */
function edCollect(pfx){
  const p = edRoot(pfx);
  if(!p) return [];
  const out = [];
  (_permCatalog||[]).forEach(item=>{
    const el = p.querySelector('[data-um-code="'+item.code+'"]') || p.querySelector('[data-um-mod="'+item.code+'"]');
    if(el && el.checked) out.push(item.code);
  });
  return out.filter(c=>{
    const mod = umCodeModule(c);
    return !mod || out.indexOf(mod) >= 0;
  });
}

/** 脏标记：**按值**比对（勾了再取消不算改动；模板实例还要比名称/描述）。 */
function edDirty(pfx){
  if(pfx === "tp"){
    if(String(global._umMeta.name||"") !== String(global._umMetaSnap.name||"")) return true;
    if(String(global._umMeta.desc||"") !== String(global._umMetaSnap.desc||"")) return true;
  }
  const now = edCollect(pfx).toSorted().join(",");
  const prev = (global._umOrig[pfx]||[]).toSorted().join(",");
  return now !== prev;
}

/** 脏标记落到界面（未保存徽标 + 保存/撤销可用性）。 */
function edSyncDirty(pfx){
  const d = edDirty(pfx);
  const b = document.getElementById(pfx+"_dirty");
  const s = document.getElementById(pfx+"_save");
  const r = document.getElementById(pfx+"_reset");
  if(b) b.classList.toggle("hidden", !d);
  if(s) s.disabled = !d;
  if(r) r.disabled = !d;
}

/** 任一处勾选变化后：刷新派生视图 + 计数 + 脏标记。
 *  ⚠️ 只改**派生部分**（闸门标签 / 提醒 / 灰显 / 禁用态 / 计数 / 提示），**不重建整块面板** ——
 *     面板里有 input，整体 innerHTML 重建会让正在点的勾选框失焦（§4.3）。 */
function edSync(pfx){
  const p = edRoot(pfx);
  if(!p) return;
  const locked = !!global._edLocked[pfx];
  const memo = global._umMemo[pfx] || (global._umMemo[pfx] = {});
  const sc = global._moduleScope || {};
  const box = c => { const el = p.querySelector('[data-um-code="'+c+'"]'); return !!(el && el.checked); };
  const swOn = c => { const el = p.querySelector('[data-um-mod="'+c+'"]'); return !!(el && el.checked); };
  const mods = umModList();
  let open = 0;
  mods.forEach(m=>{
    const on = swOn(m.code);
    if(on) open++;
    const gates = (sc[m.code] && sc[m.code].gates) || [];
    let gateOn = 0;
    gates.forEach(g=>{
      const got = box(g);
      if(got) gateOn++;
      const chip = p.querySelector('[data-um-gate="'+g+'"]');
      if(chip) chip.classList.toggle("on", got);
    });
    const wr = p.querySelector('[data-um-warn="'+m.code+'"]');
    if(wr){
      const html = upWarnHtml(on, gateOn, m.name);
      wr.classList.toggle("hidden", !html);
      const cell = wr.querySelector("td");
      if(cell && cell.innerHTML !== html) cell.innerHTML = html;
    }
    // 便捷功能的**可见性**：被收起的项数必须显示出来，否则使用者不知道「重开即恢复」这回事
    // ⚠️ 2026-09-26（使用者反馈"很讨厌这种导致页面跳变的问题"）：**只写文本、绝不 toggle 显隐** ——
    //    `um-memo` 是**恒占位的槽**（CSS 给了固定宽度 + 单行省略）。早前它是 `display:none` 切换的块元素，
    //    出现时把行高 42→60、第 2 层表上边界跟着 +18px，同时列宽 82→172 让整表横向重排（实测）⇒ 整页跳。
    const memoEl = p.querySelector('[data-um-memo="'+m.code+'"]');
    if(memoEl){
      const txt = (memo[m.code]||[]).length ? ("已收起 " + (memo[m.code]||[]).length + " 项 · 重开即恢复") : "";
      if(memoEl.textContent !== txt) memoEl.textContent = txt;
    }
  });
  const l1 = document.getElementById(pfx+"_l1cnt");
  if(l1) l1.textContent = "已开 " + open + " / " + mods.length;

  // 下半：组计数 + 未准入灰显 + **行级禁用**（规则：模块未准入 ⇒ 其下权限不可勾选）
  let sel = 0, rows = 0;
  p.querySelectorAll("[data-um-row]").forEach(tr=>{
    rows++;
    const mod = umGroupModule(tr.getAttribute("data-um-row"));
    const off = !!(mod && !swOn(mod));
    tr.classList.toggle("um-off", off);
    const ck = tr.querySelector("input[data-um-code]");
    if(ck){
      ck.disabled = locked || off;
      if(ck.checked) sel++;
    }
  });
  p.querySelectorAll("[data-um-gc]").forEach(el=>{
    const gname = el.getAttribute("data-um-gc");
    const rs = p.querySelectorAll('[data-um-row="'+gname+'"]');
    let n = 0;
    rs.forEach(tr=>{ const c = tr.querySelector("input[data-um-code]"); if(c && c.checked) n++; });
    el.textContent = "已勾 " + n + " / " + rs.length;
    // 组头「模块未准入」徽标同样按**当前开关态**同步：初始渲染只算对进场那一刻，
    // 交互里关/开准入必须跟着显隐（2026-12-16：只开调试管理时仍停在「只有资料库未准入」的旧态）。
    const pill = p.querySelector('[data-um-off="'+gname+'"]');
    if(pill){
      const mod = umGroupModule(gname);
      pill.classList.toggle("hidden", !(mod && !swOn(mod)));
    }
  });
  const l2 = document.getElementById(pfx+"_l2cnt");
  if(l2) l2.textContent = "已勾 " + sel + " / " + umTotalCodes() + " 个码";

  // 溢出提示：**量出来**，不按行数硬编码（面板隐藏时 clientHeight 恒 0 ⇒ 切换页签处会补跑一次）
  const tip = document.getElementById(pfx+"_tip");
  const sb = p.querySelector(".um-tblbox");
  if(tip && sb){
    tip.textContent = sb.scrollHeight > sb.clientHeight + 1
      ? (mods.length + " 个准入开关在上半（不滚动）· 下面这 " + rows + " 项在本区内滚动") : "";
  }
  edBundleSync(pfx);
  edSyncDirty(pfx);
}

/** 按底层 checkbox 派生模块包三态/摘要/敏感可用性（只更新派生 DOM，不重建面板）。 */
function edBundleSync(pfx){
  const p = edRoot(pfx);
  const pb = global._permBundles;
  if(!p || !pb) return;
  const locked = !!global._edLocked[pfx];
  const box = c => { const el = p.querySelector('[data-um-code="'+c+'"]'); return !!(el && el.checked); };
  const swOn = c => { const el = p.querySelector('[data-um-mod="'+c+'"]'); return !!(el && el.checked); };
  umModList().forEach(m=>{
    const card = p.querySelector('[data-um-bundle="'+m.code+'"]');
    if(!card) return;
    const b = (pb.modules||{})[m.code] || {read:[],operate:[],sensitive:[]};
    const read = b.read||[], operate = b.operate||[], sensitive = b.sensitive||[];
    const members = read.concat(operate, sensitive);
    const owned = members.filter(box);
    const modOn = swOn(m.code);
    const sensOn = sensitive.filter(box);
    let state = "none";
    if(modOn || owned.length){
      if(operate.some(box)) state = "operate";
      else if(read.some(box) || modOn) state = "read";
      else state = "read";
    }
    const std = state === "operate" ? new Set(read.concat(operate)) : (state === "read" ? new Set(read) : new Set());
    let partial = false;
    if(state !== "none"){
      if(!modOn || owned.length !== std.size) partial = true;
      else { for(const c of std){ if(!box(c)){ partial = true; break; } } }
    }
    card.querySelectorAll("[data-um-bstate]").forEach(btn=>{
      const st = btn.getAttribute("data-um-bstate");
      btn.classList.toggle("on", st === state);
      btn.disabled = locked;
    });
    const pill = card.querySelector("[data-um-bsum-pill]");
    if(pill){
      const zh = state === "operate" ? "可操作" : (state === "read" ? "只读" : "不可见");
      pill.textContent = zh + (partial ? " · 部分/自定义" : "") + (sensOn.length ? " · 敏感 " + sensOn.length + " 项" : "");
      pill.className = "pill " + (state === "none" ? "warn" : (partial || sensOn.length ? "" : "ok"));
    }
    const sum = card.querySelector("[data-um-bsum]");
    if(sum){
      const stxt = owned.length ? ("已选：" + owned.map(c=>permLabel(c)).join("、")) : "未选任何权限";
      sum.textContent = stxt;
      sum.title = stxt;
    }
    card.querySelectorAll("[data-um-sens]").forEach(ck=>{
      const c = ck.getAttribute("data-um-sens");
      ck.checked = box(c);
      ck.disabled = locked || !modOn;
    });
    const hint = card.querySelector("[data-um-senshint]");
    if(hint) hint.textContent = (state === "none" && sensitive.length) ? "先选「只读」或「可操作」才能勾选敏感动作" : "";
  });
  p.querySelectorAll("[data-um-system]").forEach(ck=>{
    const c = ck.getAttribute("data-um-system");
    ck.checked = box(c);
    ck.disabled = locked;
  });
}

/** 模块三态按钮：确定性写入目标集（不可见=清空含敏感；只读=准入+只读包；可操作=准入+只读+操作包，敏感保持现状）。 */
function edBundleClick(mod, target, el){
  const pfx = edPfxOf(el);
  if(!pfx) return;
  if(global._edLocked[pfx]) return;
  const p = edRoot(pfx);
  const pb = global._permBundles;
  const b = pb && pb.modules && pb.modules[mod];
  if(!p || !b) return;
  // 注意：这里**不能**因 `disabled` 跳过 —— 模块切到可见前其成员码行是禁用态（derived 禁用），
  // 若只改 module 开关就会留下「准入开了但读/操作码没勾」的半截包；locked 已在上面挡住。
  const set = (sel, v) => { const el2 = p.querySelector(sel); if(el2) el2.checked = v; };
  const wantMod = target !== "none";
  set('[data-um-mod="'+mod+'"]', wantMod);
  (b.read||[]).forEach(c=>set('[data-um-code="'+c+'"]', target === "read" || target === "operate"));
  (b.operate||[]).forEach(c=>set('[data-um-code="'+c+'"]', target === "operate"));
  if(target !== "operate"){
    (b.sensitive||[]).forEach(c=>set('[data-um-code="'+c+'"]', false));
  }
  const memo = global._umMemo[pfx] || (global._umMemo[pfx] = {});
  memo[mod] = [];
  edSync(pfx);
}

/** 敏感动作开关：直接改底层 checkbox（先保证准入与隐含读码存在）。 */
function edSensitiveClick(el){
  const pfx = edPfxOf(el);
  if(!pfx) return;
  const p = edRoot(pfx);
  const mod = el.closest ? el.closest("[data-um-bundle]") : null;
  const modCode = mod ? mod.getAttribute("data-um-bundle") : null;
  const c = el.getAttribute("data-um-sens");
  const box = p && p.querySelector('[data-um-code="'+c+'"]');
  if(!box) return;
  if(el.checked){
    if(modCode){ const sw = p.querySelector('[data-um-mod="'+modCode+'"]'); if(sw) sw.checked = true; }
    const read = umReadImplied(c);
    if(read){ const r = p.querySelector('[data-um-code="'+read+'"]'); if(r) r.checked = true; }
  }
  box.checked = !!el.checked;
  edSync(pfx);
}

/** 系统管理码开关：镜像到底层 checkbox。 */
function edSystemClick(el){
  const pfx = edPfxOf(el);
  if(!pfx) return;
  const p = edRoot(pfx);
  const c = el.getAttribute("data-um-system");
  const box = p && p.querySelector('[data-um-code="'+c+'"]');
  if(box) box.checked = !!el.checked;
  edSync(pfx);
}

/** 任一处勾选 / 开关变化后的统一入口。
 *  ⚠️ 必须存在且**导出**：面板里的 input 都挂 `data-act="Users.edOnChange"`，
 *     委托层取不到这个函数时点击会**静默无反应**（守卫 test_frontend_inline_events_contract 拦这个）。
 *  ⚠️ 只有它知道"这次改动是谁发起的"，所以准入联动放在这里，而不是放在 edSync 里。 */
function edOnChange(el){
  const pfx = edPfxOf(el);
  if(!pfx) return;
  const mod = el.getAttribute ? el.getAttribute("data-um-mod") : null;
  if(mod){
    if(el.checked) umCascadeOn(pfx, mod);   // 重开准入 ⇒ 恢复上次被一并取消的权限
    else umCascadeOff(pfx, mod);            // 关闭准入 ⇒ 该模块名下权限一并取消（记住，可恢复）
  }
  // R-0147（使用者 2026-09-26 要求）：勾上「编辑」⇒ **同时勾上同组的「查看」**。
  //   ⚠️ 反方向**刻意不动**：取消「编辑」时**保留**已勾的「查看」—— 只读账号是正当配置。
  //     别"顺手"做成双向联动（那会让人没法退回只读）。后端同向拒绝「有写无读」，
  //     所以这里联动到位才不会让使用者保存时撞红字。
  const code = el.getAttribute ? el.getAttribute("data-um-code") : null;
  if(code && el.checked){
    const read = umReadImplied(code);
    if(read){
      const p = edRoot(pfx);
      const rEl = p && p.querySelector('[data-um-code="'+read+'"]');
      if(rEl && !rEl.checked && !rEl.disabled) rEl.checked = true;
    }
  }
  // R-0147 **第三个方向**（使用者 2026-09-26 二次指出，我第一版漏了）：
  //   先勾「编辑」（自动带出「查看」）→ 再**手动取消「查看」** ⇒ 就会剩下"有写无读"，
  //   保存时才被后端以「组合不自洽」拦下。⇒ 取消「查看」时**连带取消那些隐含要求它的编辑权限**，
  //   把这种组合在界面上就消灭掉（后端那道 400 保留为兜底，不是唯一防线）。
  //   ⚠️ 只对**读码**生效，且只取消"确实勾着"的隐含者；取消「查看」而没有任何编辑权限依赖它时，
  //     什么也不做（纯只读账号照常可以取消到空）。
  if(code && !el.checked){
    const p = edRoot(pfx);
    umImpliersOf(code).forEach(w=>{
      const wEl = p && p.querySelector('[data-um-code="'+w+'"]');
      if(wEl && wEl.checked && !wEl.disabled) wEl.checked = false;
    });
  }
  edSync(pfx);
}

/** 哪些权限码**隐含要求**某个读码（`umReadImplied` 的反查，**派生**、不维护第二份清单）。
 *  用于「取消查看 ⇒ 连带取消依赖它的编辑权限」（R-0147 第三个方向）。 */
function umImpliersOf(readCode){
  const out = [];
  (_permCatalog||[]).forEach(c=>{
    if(c.code !== readCode && umReadImplied(c.code) === readCode) out.push(c.code);
  });
  return out;
}

/* ==================== ② 权限：某个人的两层权限 ==================== */

/** 进入「权限」子页签：拉目录 + 模块口径 + 用户列表 + 模板清单（「按模板填充」要用），然后渲染。 */
async function upInit(){
  const box = document.getElementById("um_perm");
  if(!box) return;
  if(!isAdminUser()){
    box.innerHTML = `<div class="card u-mb0"><div class="err">无权限访问：本页需要「用户与权限管理」（user:manage）。</div></div>`;
    return;
  }
  box.innerHTML = `<div class="card u-mb0"><div class="muted u-p12">加载中…</div></div>`;
  try{
    await loadPermCatalog();
    await loadModuleScope();
    await loadPermissionBundles();
    const res = await api("/users");
    global._uUsers = Array.isArray(res) ? res : [];
  }catch(e){
    box.innerHTML = `<div class="card u-mb0"><div class="err">加载失败：${esc(e&&e.message?e.message:String(e))}</div></div>`;
    return;
  }
  // 模板清单：模板页签与「按模板填充」共用同一份缓存（失败降级为空，功能退化为"无模板可选"）
  try{ await tplLoad(); }catch(e){ console.warn("[users] 模板列表加载失败", e); _tpls = []; }
  if(global._uSelId!=null && !global._uUsers.some(u=>u.id===global._uSelId)) global._uSelId=null;
  upRender();
  global._umInited = true;     // 见 setSubTab：已初始化过的页签不再"重进即重建"（保草稿）
}

/** 整页渲染（左列表 + 右面板）。筛选/选中只重绘局部，避免输入框失焦（§4.3）。 */
function upRender(){
  const box = document.getElementById("um_perm");
  if(!box) return;
  const opts = [["all","全部状态"],["active","仅启用"],["inactive","仅停用"]]
    .map(o=>`<option value="${o[0]}" ${global._uStatus===o[0]?"selected":""}>${o[1]}</option>`).join("");
  box.innerHTML = `<div class="um-wrap">
    <div class="card u-mb0">
      <div class="d-flex u-row-between u-mb8var">
        <b>用户列表</b>
        <span class="muted u-fs12">共 ${fmt(filteredUsers().length)} / ${fmt((global._uUsers||[]).length)} 个账号</span>
      </div>
      <div class="d-flex u-g8 u-mb8">
        <input id="up_q" class="u-w160" placeholder="搜索用户名 / 姓名" autocomplete="off"
          value="${escA(global._uSearch||"")}" data-act="Users.upOnSearch" data-ev="input" data-args="[&quot;$value&quot;]">
        <select id="up_st" class="u-w92" data-act="Users.upOnStatus" data-ev="change" data-args="[&quot;$value&quot;]">${opts}</select>
      </div>
      <div id="up_tbl">${upTableHtml()}</div>
      <div class="muted u-fs12 u-mt8">已停用的账号照常列出（要能给他配权限），仅置灰打标。</div>
    </div>
    <div id="um_perm_panel">${upPanelHtml()}</div>
  </div>`;
  edSync("up");
}

/** 左栏用户列表（窄栏 → 3 列；整行可点，避免每行一个按钮）。
 *  ⚠️ 2026-12-15 使用者要求「加宽左栏 + 信息尽量不换行」：
 *     `.um-wrap` 左轨 300→380px，并且这里给 `.tbl-scroll` 挂 `wsnp`（`white-space:nowrap`
 *     可继承到 td / `.pill`），列宽不够时由 `.tbl-scroll` 横向滚动兜底，不再把
 *     「系统管理员 / 演示账号 1 / 启用」挤成多行。 */
function upTableHtml(){
  const list = filteredUsers();
  if(!list.length) return `<div class="muted u-fs12 u-p12">没有符合条件的用户</div>`;
  const rows = list.map(u=>{
    const adm = Array.isArray(u.permissions) && u.permissions.indexOf("user:manage")>=0;
    return `<tr class="u-cp ${u.id===global._uSelId?"u-sel":""}"
        data-act="Users.upSelect" data-args="${escA(JSON.stringify([(u.id)]))}">
      <td><b>${esc(u.username)}</b>${adm?` <span class="pill u-fs11">管理员</span>`:""}</td>
      <td>${esc(u.full_name)||"—"}</td>
      <td>${u.is_active?`<span class="pill ok">启用</span>`:`<span class="pill bad">停用</span>`}</td>
    </tr>`;
  }).join("");
  return `<div class="tbl-scroll wsnp"><table><thead><tr><th>用户名</th><th>姓名</th><th>状态</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

/** 右栏面板：未选用户时给引导文案；选中后 = 顶部主体条 + 模板填充 + 两层编辑器 + 一个保存。 */
function upPanelHtml(){
  const u = (global._uUsers||[]).find(x=>x.id===global._uSelId);
  if(!u){
    global._umOrig.up = []; global._umRaw.up = []; global._umMemo.up = {}; global._edLocked.up = false;
    return `<div class="card u-mb0"><div class="sec-title">权限配置</div>
      <div class="muted u-tac u-py24">请从左侧选择用户</div></div>`;
  }
  const raw = Array.isArray(u.permissions) ? u.permissions.slice() : [];
  // 🔗 规则：未准入模块名下的权限不勾选（收起的项记进 memo，重开准入即可恢复）
  const perms = umNormalize("up", raw);
  const hidden = raw.length - perms.length;
  // ⚠️ **原文快照必须在渲染面板时落**：脏标记是「收集值 vs 快照」比较出来的，
  //    快照缺席时首次进入就显示「未保存的更改」+ 保存可点（真机截图抓到过）。
  //    保存成功与「撤销」都走这里 ⇒ 快照始终 = 服务端当前值（再按上面的规则收起）。
  global._umOrig.up = perms.slice();
  global._umRaw.up = raw.slice();
  const locked = (u.username === "admin");   // 后端亦整体拒绝编辑（含"清空"）
  global._edLocked.up = locked;
  const tplList = Array.isArray(_tpls) ? _tpls : [];
  const tplSel = `<select id="up_tpl" class="u-m0 u-mw200" ${locked||!tplList.length?"disabled":""}
      aria-label="按权限模板填充" data-act="Users.upOnTplPick" data-ev="change" data-args="[&quot;$value&quot;]">
      <option value="">${tplList.length ? "按模板填充…" : "（暂无权限模板）"}</option>
      ${tplList.map(t=>`<option value="${escA(t.id)}">${esc(t.name)}</option>`).join("")}
    </select>
    <button type="button" class="ghost sm wsnp" data-act="Users.setSubTab" data-args="[&quot;tpl&quot;]">管理模板</button>`;
  /* 🔎 顶部「固定提示槽」（2026-09-26 使用者反馈后改的形态）：
     提示的**有无与长短随选中的账号变化**（admin 的锁定说明 3 行 / 普通账号没有；未准入收起说明 1~2 行），
     原先它们跟在头部下面 ⇒ 换一个账号整块内容就上下跳一次（实测：admin ↔ sales 差 ~60px）。
     ⇒ 固定成头部行里的一格（模板下拉框**左边**，位置恒定）+ **单行 + 省略号**，
       完整文字进 `title`（鼠标悬停可读全）。⚠️ 必须保持单行：一换行就又让行高变化，等于没修。
     ⚠️ 文案里的关键词有守卫盯着（e2e 断言锁定态必须解释"为什么点不动"+"去哪改"），改文案要一起改断言。 */
  const noteText = locked
    ? "🔒 系统内置 · 整体不可编辑 —— 勾选框是灰的即因此（要改请选中那个账号）"
    : (hidden ? `⚠️ 有 ${fmt(hidden)} 项权限因所属模块未准入已取消勾选（重开准入即恢复）` : "");
  const noteTitle = locked
    ? "admin 的权限由系统内置、整体不可编辑（避免误改把自己锁在门外，后端同样拒绝）"
      + "⇒ 下面所有勾选框都是灰的、点不动，保存与撤销也一并停用 —— 这正是「点不动」的原因，"
      + "与「有没有这项权限」无关。要让某个账号获得某项权限（例如「MCP 令牌读取明文」），"
      + "请先在左侧选中那个账号，再在右侧勾选并保存。"
    : (hidden ? `该账号原有 ${fmt(hidden)} 项权限属于未准入的模块，已按规则取消勾选`
      + " —— 把对应模块的准入重新打开即可原样恢复；若就这样保存，这些权限会真正移除。" : "");
  return `<div class="card u-mb0">
    <div class="d-flex u-row-center u-g8 u-mb14 um-head">
      <div class="sec-title u-m0">权限配置</div>
      <span class="muted u-fs12 u-wno">${esc(u.full_name||u.username)}（${esc(u.username)}）</span>
      <span class="fx1"></span>
      <span class="um-headnote${(!locked && hidden) ? " warn" : ""}" id="up_note"
        title="${escA(noteTitle)}">${esc(noteText)}</span>
      ${tplSel}
    </div>
    ${edBundleHtml("up", perms, locked)}
    ${edAdvancedHtml("up", perms, locked)}
    <div class="d-flex u-row-center u-g8 u-mt12 save-bar">
      <span class="pill warn hidden" id="up_dirty">未保存的更改</span>
      <span class="inline-msg" id="up_err"></span>
      <span class="fx1"></span>
      <button class="ghost sm" id="up_reset" ${locked?"disabled":""} data-act="Users.upReset">撤销</button>
      <button class="sm primary" id="up_save" ${locked?"disabled":""} data-act="Users.upSave">保存</button>
    </div>
    <div class="um-hint u-mt12">🔑 <b>为什么只有一个保存按钮</b>：准入与模块内权限改的是<b>同一份数据</b>（<span class="um-mono">users.permissions</span>），
      而保存接口是把<b>整个权限数组整体替换</b>。若两者各留草稿、各点一次保存，<b>后一次会把前一次的结果整段覆盖掉</b>
      （使用者会看到「刚勾的模块权限莫名没了」）⇒ 共用一个草稿、一个保存。</div>
  </div>`;
}

/** 选中左栏某用户：只重绘左列表 + 右面板。
 *  ⚠️ 脏的时候先问一句 —— 换人 = 丢掉当前这份未保存的草稿（静默丢改动是本项目最忌讳的一类问题）。 */
async function upSelect(id){
  if(global._uSelId != null && id !== global._uSelId && edDirty("up")){
    if(!await confirmOverlay("当前有未保存的权限改动，换人就会丢掉它们。确定继续？")) return;
  }
  global._uSelId = id;
  const t = document.getElementById("up_tbl"); if(t) t.innerHTML = upTableHtml();
  const p = document.getElementById("um_perm_panel"); if(p) p.innerHTML = upPanelHtml();
  edSync("up");
}
function upOnSearch(v){ global._uSearch = String(v==null?"":v); const el = document.getElementById("up_tbl"); if(el) el.innerHTML = upTableHtml(); }
function upOnStatus(v){ global._uStatus = String(v||"all"); const el = document.getElementById("up_tbl"); if(el) el.innerHTML = upTableHtml(); }

/** 撤销：丢掉界面改动，回到服务端当前状态（不重建左列表）。 */
function upReset(){
  const p = document.getElementById("um_perm_panel");
  const u = (global._uUsers||[]).find(x=>x.id===global._uSelId);
  if(p && u){ p.innerHTML = upPanelHtml(); edSync("up"); toast("已撤销未保存的更改", true); }
}

/** 「按模板填充」：把模板的权限**整体覆盖**当前勾选（不是叠加）。
 *  🔴 必须**覆盖两层**：模板的权限数组**含 module:* 准入码**（后端内置的 4 条取自
 *     DEFAULT_USER_PERMISSIONS，逐字核对过）⇒ 只填第 2 层会把准入码**静默丢掉**，
 *     表现为「按模板填完了，首页上还是进不去那个模块」。
 *  ⚠️ 分两步做（先开关、后勾选）：准入开关会决定下面那些行能不能勾（未准入的行是禁用的），
 *     所以必须先按模板改完开关、让 edSync 放开对应行，再落勾选。 */
async function upOnTplPick(v){
  const u = (global._uUsers||[]).find(x=>x.id===global._uSelId);
  const sel = document.getElementById("up_tpl");
  if(sel) sel.value = "";            // 回到占位项，免得看起来"选中了某个模板"
  if(!u || !v) return;
  const t = (_tpls||[]).find(x=>String(x.id)===String(v));
  if(!t){ toast("模板已失效，请重新选择"); return; }
  if(edDirty("up") && !await confirmOverlay(`按模板填充会**覆盖**当前未保存的改动，确定继续？`)) return;
  const p = edRoot("up");
  const perms = Array.isArray(t.permissions) ? t.permissions.slice() : [];
  const norm = umNormalize("up", perms);     // 模板自身若"有权限无准入"也按规则收起；顺带重置记忆
  /* ⚠️ **必须两段式**，顺序不能反（真机抓到过）：
     ① 先**无条件清空两层**（含未准入模块里残留的勾）—— 不能靠"跳过 disabled"来避免误改：
        模板不含 module:library 时，下面第 ② 步会把 library 准入关掉 ⇒ 该组立刻变 disabled，
        那些勾就**再也清不掉**了（表现为"按模板填充后多出一项 library:read"，与模板对不上）；
     ② 再按模板落两层：先落准入开关（它决定下面哪些行可勾）⇒ edSync ⇒ 再落模块内权限。 */
  (_permCatalog||[]).forEach(item=>{
    const sw = p.querySelector('[data-um-mod="'+item.code+'"]');
    if(sw && !sw.disabled) sw.checked = false;
    const ck = p.querySelector('[data-um-code="'+item.code+'"]');
    if(ck) ck.checked = false;
  });
  umModList().forEach(m=>{
    const el = p.querySelector('[data-um-mod="'+m.code+'"]');
    if(el && !el.disabled) el.checked = norm.indexOf(m.code) >= 0;
  });
  edSync("up");                              // 先让准入生效 ⇒ 对应行解除禁用
  (_permCatalog||[]).forEach(item=>{
    const el = p.querySelector('[data-um-code="'+item.code+'"]');
    if(el && !el.disabled) el.checked = norm.indexOf(item.code) >= 0;
  });
  edSync("up");
  toast(`已按模板「${t.name}」填充 ${norm.length} 项，可微调后保存`, true);
}

/** 保存：把两层收集出的权限数组**整体替换**（PATCH /users/{id}）。
 *  ⚠️ 只发 permissions —— 账号资料（姓名/邮箱/启停）由「账号管理」页签负责，
 *     免得这一页顺手把别处的字段一起覆盖。 */
async function upSave(){
  const u = (global._uUsers||[]).find(x=>x.id===global._uSelId);
  if(!u){ toast("请先选择用户"); return; }
  const perms = edCollect("up").toSorted();
  const had = (global._umOrig.up||[]).indexOf("user:manage") >= 0;
  const keep = perms.indexOf("user:manage") >= 0;
  // 危险操作二次确认（与「用户与权限」原面板同口径）
  if(had && !keep){
    if(!await confirmOverlay(`确定移除「${u.username}」的「用户与权限管理」权限？移除后该账号将无法再进入本页。`)) return;
  }
  // R-0146 B1：**给他人**授予「用户与权限管理」= 管理员扩容。这是本页权限层级最高的一次改动，
  //   且会不可逆地扩大对方的权力面（他拿到后能再改任何人），所以要显式确认一次。
  //   ⚠️ 只对"他人"确认：给自己加是 **no-op** —— 能打开本页就已经持有该码（路由依赖
  //      `require_permission("user:manage")`），为它弹窗只会训练出"无脑点确定"的习惯。
  const isSelf = !!(global.A && A.user && u.id === A.user.id);
  if(!had && keep && !isSelf){
    if(!await confirmOverlay(
      `你正在把「${u.username}」提升为管理员。\n` +
      `他将能查看并修改所有用户的权限、重置任意账号密码。确定继续？`)) return;
  }
  // 🔗 因「模块未准入」被一并移除的权限：这是**成组消失**的改动，必须显式确认一次
  //    （使用者看不到"少了哪些"，只看到自己没动过那些勾选框 ⇒ 不确认就是静默丢数据）。
  const raw = global._umRaw.up || [];
  const byMod = {};
  raw.forEach(c=>{
    if(perms.indexOf(c) >= 0) return;
    const mod = umCodeModule(c);
    if(mod && perms.indexOf(mod) < 0){ byMod[mod] = (byMod[mod]||0) + 1; }
  });
  const modNames = Object.keys(byMod).map(m=>{
    const it = umModList().filter(x=>x.code===m)[0];
    return (it?it.name:m) + " " + byMod[m] + " 项";
  });
  if(modNames.length){
    if(!await confirmOverlay(`保存将**移除**未准入模块名下的权限：${modNames.join("、")}。\n（这些权限在模块没有准入时无法生效；要保留请先打开对应模块的准入。）确定保存？`)) return;
  }
  edMsg("up_err", "保存中…");
  try{
    await api("/users/"+u.id, { method:"PATCH", body: JSON.stringify({ permissions: perms }) });
    u.permissions = perms;
    toast("已保存", true);
    if(global.A && A.user && u.id===A.user.id){ try{ await refreshMe(); applyUserBadge(); }catch(e){} }
    edMsg("up_err", "");
    upRender();          // 重建面板 ⇒ 原文快照同步为"刚保存的值"，脏标记归位
  }catch(e){
    /* ⚠️ 只报一次：红字就在刚点的「保存」按钮右边（同一行、常驻），再弹一个 toast 是**同一句话报两遍**
       —— 使用者 2026-09-26 看到气泡问"这是什么"。
       口径统一：另三处保存失败（④ 模板 `tp_err`、③ 资源授权两段 `ua_msg`）本来就只有行内红字、不弹 toast。 */
    edMsg("up_err", (e&&e.message)||"操作失败");
  }
}

/* ==================== ④ 权限模板：模板本体（两层权限与用户同源） ====================
   访问端点：GET/POST /permission-templates、PATCH/DELETE /permission-templates/{id}，门槛同为 user:manage。
   语义：模板是权限的**快照** —— 套用到某人之后与该用户再无关联（改/删模板不影响已配好的用户）。 */

global._tplSelId = null;    // 选中的模板 id
global._tplNew = false;     // true = 正在新建（还没落库）
global._tplQ = "";          // 左列表搜索词

/** 进入「权限模板」子页签：目录 + 模块口径 + 模板清单，然后渲染。 */
async function tplTabInit(){
  const box = document.getElementById("um_tpl");
  if(!box) return;
  if(!isAdminUser()){
    box.innerHTML = `<div class="card u-mb0"><div class="err">无权限访问：本页需要「用户与权限管理」（user:manage）。</div></div>`;
    return;
  }
  box.innerHTML = `<div class="card u-mb0"><div class="muted u-p12">加载中…</div></div>`;
  try{
    await loadPermCatalog();
    await loadModuleScope();
    await loadPermissionBundles();
    await tplLoad();
  }catch(e){
    box.innerHTML = `<div class="card u-mb0"><div class="err">加载失败：${esc(e&&e.message?e.message:String(e))}</div></div>`;
    return;
  }
  const list = _tpls || [];
  if(global._tplSelId!=null && !list.some(t=>String(t.id)===String(global._tplSelId))) global._tplSelId = null;
  if(global._tplSelId==null && !global._tplNew && list.length) global._tplSelId = list[0].id;
  if(!list.length && !global._tplNew) global._tplNew = true;   // 一个模板都没有 ⇒ 直接进"新建"形态
  tplRender();
  global._tplInited = true;
}

function tplFiltered(){
  const q = String(global._tplQ||"").trim().toLowerCase();
  return (_tpls||[]).filter(t=>{
    if(!q) return true;
    return String(t.name||"").toLowerCase().indexOf(q)>=0
        || String(t.description||"").toLowerCase().indexOf(q)>=0;
  });
}

/** 整页渲染（左模板列表 + 右模板编辑器）。 */
function tplRender(){
  const box = document.getElementById("um_tpl");
  if(!box) return;
  const list = tplFiltered();
  box.innerHTML = `<div class="um-wrap">
    <div class="card u-mb0">
      <div class="d-flex u-row-between u-mb8var">
        <b>权限模板</b>
        <span class="muted u-fs12">共 ${fmt(list.length)} / ${fmt((_tpls||[]).length)} 个</span>
      </div>
      <div class="d-flex u-g8 u-mb8">
        <input id="tp_q" class="u-w160" placeholder="搜索模板名称 / 描述" autocomplete="off"
          value="${escA(global._tplQ||"")}" data-act="Users.tplOnSearch" data-ev="input" data-args="[&quot;$value&quot;]">
        <button class="ghost sm wsnp" data-act="Users.tplNew">+ 新建模板</button>
      </div>
      <div id="tp_list">${tplTableHtml()}</div>
      <div class="muted u-fs12 u-mt8">内置模板不可改名 / 删除，但<b>权限数组可调整</b>（后端同样只禁改名与删除）；自定义模板可改名 / 删除。</div>
    </div>
    <div id="um_tpl_panel">${tplPanelHtml()}</div>
  </div>`;
  edSync("tp");
}

/** 左栏模板列表。 */
function tplTableHtml(){
  const list = tplFiltered();
  if(!list.length) return `<div class="muted u-fs12 u-p12">没有符合条件的模板</div>`;
  const rows = list.map(t=>{
    const n = Array.isArray(t.permissions) ? t.permissions.length : 0;
    const on = !global._tplNew && String(t.id)===String(global._tplSelId);
    return `<tr class="u-cp ${on?"u-sel":""}" data-act="Users.tplSelect" data-args="${escA(JSON.stringify([(t.id)]))}">
      <td class="u-nowrap"><b>${esc(t.name)}</b>${t.is_system?` <span class="pill ok u-fs11">内置</span>`:""}</td>
      <td class="muted u-fs12">${esc(t.description||"—")}</td>
      <td class="tac">${fmt(n)}</td>
    </tr>`;
  }).join("");
  return `<div class="tbl-scroll"><table><thead><tr><th>模板名称</th><th>描述</th><th class="tac">权限数</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

/** 右栏模板编辑器：与「权限」页签**同一套两层组件**（同一个 edL1Html/edL2Html），
 *  只多出名称/描述/删除；保存去处改成 /permission-templates。 */
function tplPanelHtml(){
  const isNew = !!global._tplNew;
  const t = isNew ? null : (_tpls||[]).find(x=>String(x.id)===String(global._tplSelId));
  const box = document.getElementById("um_tpl_panel");
  if(!isNew && !t){
    global._umOrig.tp = []; global._umRaw.tp = []; global._umMemo.tp = {}; global._edLocked.tp = false;
    global._umMeta = { name:"", desc:"" }; global._umMetaSnap = { name:"", desc:"" };
    return `<div class="card u-mb0"><div class="sec-title">模板编辑</div>
      <div class="muted u-tac u-py24">请从左侧选择模板，或点「+ 新建模板」</div></div>`;
  }
  const raw = isNew ? [] : (Array.isArray(t.permissions) ? t.permissions.slice() : []);
  const perms = umNormalize("tp", raw);
  const hidden = raw.length - perms.length;
  const locked = false;                     // 模板没有"整体锁定"这一说（内置只锁名字与删除）
  global._edLocked.tp = locked;
  global._umOrig.tp = perms.slice();
  global._umRaw.tp = raw.slice();
  const sys = !!(t && t.is_system);
  global._umMeta = { name: isNew ? "" : (t.name||""), desc: isNew ? "" : (t.description||"") };
  global._umMetaSnap = { name: global._umMeta.name, desc: global._umMeta.desc };
  /* 🔎 与 ② 权限页**同一个「固定提示槽」**（头部行里、模板操作按钮左边）：
     理由同 `upPanelHtml` —— 提示随选中的模板变（内置说明 / 未准入收起说明），
     跟着内容流走会让切换模板时整块内容跳；固定成单行 + 完整文字进 title。 */
  const noteText = sys
    ? "🔒 内置模板：名称不可改，权限数组可调整"
    : (hidden ? `⚠️ 有 ${fmt(hidden)} 项权限因所属模块未准入已取消勾选（重开准入即恢复）` : "");
  const noteTitle = sys
    ? "系统内置模板：名称不可修改、不可删除（后端同样拒绝），但下面的权限数组可以调整。"
    : (hidden ? `该模板原有 ${fmt(hidden)} 项权限属于未准入的模块，已按规则取消勾选`
      + " —— 打开对应模块的准入即可原样恢复；就这样保存则会真正移除。" : "");
  return `<div class="card u-mb0">
    <div class="d-flex u-row-center u-g8 u-mb12 um-head">
      <div class="sec-title u-m0">模板编辑</div>
      <span class="muted u-fs12 u-wno">${isNew?"（尚未保存的新模板）":esc(t.name)}</span>
      <span class="fx1"></span>
      <span class="um-headnote${(!sys && hidden) ? " warn" : ""}" id="tp_note"
        title="${escA(noteTitle)}">${esc(noteText)}</span>
      ${isNew?`<span class="pill">新建模板</span>`
        :(sys?`<span class="pill ok">内置 · 不可改名 / 删除</span>`
              :`<button class="sm danger" data-act="Users.tplDelete">删除模板</button>`)}
    </div>
    <div class="d-flex u-g8 u-mb14">
      <div class="fx1"><label for="tp_name">模板名称 *</label>
        <input id="tp_name" value="${escA(global._umMeta.name)}" ${sys?'readonly class="u-fill-muted"':""}
          placeholder="如：项目经理" data-act="Users.tplOnMeta" data-ev="input" data-args="[&quot;name&quot;,&quot;$value&quot;]"></div>
      <div class="fx1"><label for="tp_desc">描述</label>
        <input id="tp_desc" value="${escA(global._umMeta.desc)}" placeholder="选填，说明适用场景"
          data-act="Users.tplOnMeta" data-ev="input" data-args="[&quot;desc&quot;,&quot;$value&quot;]"></div>
    </div>
    ${edBundleHtml("tp", perms, locked)}
    ${edAdvancedHtml("tp", perms, locked)}
    <div class="d-flex u-row-center u-g8 u-mt12">
      <span class="pill warn hidden" id="tp_dirty">未保存的更改</span>
      <span class="inline-msg" id="tp_err"></span>
      <span class="fx1"></span>
      <button class="ghost sm" id="tp_reset" disabled data-act="Users.tplReset">撤销</button>
      <button class="sm primary" id="tp_save" disabled data-act="Users.tplSavePanel">${isNew?"创建模板":"保存模板"}</button>
    </div>
    <div class="um-hint u-mt12">🧩 模板是权限的<b>快照</b>：套用到某个用户之后与该用户<b>再无关联</b> —— 改模板、删模板都<b>不影响</b>已配好的用户。
      它的权限数组与用户权限<b>同源</b>（同一份目录、同一套两层），所以中间这两块与「权限」页签里长得一样。</div>
  </div>`;
}

/** 换模板 / 新建：脏的时候先问一句（换掉 = 丢掉未保存的草稿）。 */
async function tplGuard(msg){
  if(!edDirty("tp")) return true;
  return await confirmOverlay(msg || "当前模板有未保存的改动，继续会丢掉它们。确定继续？");
}
async function tplSelect(id){
  if(!global._tplNew && String(id)===String(global._tplSelId)) return;
  if(!await tplGuard("当前模板有未保存的改动，切换到另一个模板会丢掉它们。确定继续？")) return;
  global._tplNew = false;
  global._tplSelId = id;
  const l = document.getElementById("tp_list"); if(l) l.innerHTML = tplTableHtml();
  const p = document.getElementById("um_tpl_panel"); if(p) p.innerHTML = tplPanelHtml();
  edSync("tp");
}
async function tplNew(){
  if(!global._tplNew && !await tplGuard("当前模板有未保存的改动，新建会丢掉它们。确定继续？")) return;
  global._tplNew = true;
  global._tplSelId = null;
  global._tplQ = "";
  const l = document.getElementById("tp_list"); if(l) l.innerHTML = tplTableHtml();
  const p = document.getElementById("um_tpl_panel"); if(p) p.innerHTML = tplPanelHtml();
  edSync("tp");
}
/** 名称 / 描述草稿（走 input 事件，逐键更新；只重算脏标记，不重建面板 ⇒ 不失焦）。 */
function tplOnMeta(k, v){
  global._umMeta[k] = String(v==null?"":v);
  edSyncDirty("tp");
}
function tplOnSearch(v){ global._tplQ = String(v==null?"":v); const l = document.getElementById("tp_list"); if(l) l.innerHTML = tplTableHtml(); }
function tplReset(){
  const p = document.getElementById("um_tpl_panel");
  if(p){ p.innerHTML = tplPanelHtml(); edSync("tp"); toast("已撤销未保存的更改", true); }
}
/** 保存模板：新建 POST / 编辑 PATCH（内置不发 name —— 后端会 400 拒绝改名）。
 *  ⚠️ permissions 同样是**整体替换**；未准入模块名下的码已被 edCollect 兜底剔除。 */
async function tplSavePanel(){
  const isNew = !!global._tplNew;
  const t = isNew ? null : (_tpls||[]).find(x=>String(x.id)===String(global._tplSelId));
  if(!isNew && !t) return;
  const sys = !!(t && t.is_system);
  const nameEl = document.getElementById("tp_name");
  const descEl = document.getElementById("tp_desc");
  const name = nameEl ? String(nameEl.value||"").trim() : "";
  if(!name){ edMsg("tp_err", "请填写模板名称"); return; }
  const body = {
    permissions: edCollect("tp"),
    description: descEl ? String(descEl.value||"").trim() : ""
  };
  if(!sys) body.name = name;
  // 因「模块未准入」被一并移除的权限：成组消失，保存前确认一次（与权限页签同口径）
  const raw = global._umRaw.tp || [];
  const dropped = raw.filter(c=>body.permissions.indexOf(c) < 0 && (umCodeModule(c) && body.permissions.indexOf(umCodeModule(c)) < 0));
  if(dropped.length && !await confirmOverlay(`保存将**移除**未准入模块名下的 ${dropped.length} 项权限。\n（要保留请先打开对应模块的准入。）确定保存？`)) return;
  edMsg("tp_err", "保存中…");
  try{
    let r = null;
    if(isNew) r = await api("/permission-templates", { method:"POST", body:JSON.stringify(body) });
    else r = await api("/permission-templates/"+t.id, { method:"PATCH", body:JSON.stringify(body) });
    await tplLoad();
    if(isNew && r && r.id!=null){ global._tplNew = false; global._tplSelId = r.id; }
    toast(isNew ? "模板已创建" : "模板已保存", true);
    tplRender();
  }catch(e){ edMsg("tp_err", (e&&e.message)||"保存失败"); }
}
/** 删除自定义模板（内置不可删；快照语义 ⇒ 无需检查引用，只确认操作本身）。 */
async function tplDelete(){
  const t = (_tpls||[]).find(x=>String(x.id)===String(global._tplSelId));
  if(!t || global._tplNew) return;
  if(t.is_system){ toast("内置模板不可删除"); return; }
  if(!await confirmOverlay(`确定删除权限模板「${t.name}」？已按它配好的用户不受影响（模板只是快照）。`)) return;
  try{
    await api("/permission-templates/"+t.id, { method:"DELETE" });
    await tplLoad();
    global._tplSelId = (_tpls||[]).length ? _tpls[0].id : null;
    global._tplNew = !(_tpls||[]).length;
    toast("已删除模板「"+t.name+"」", true);
    tplRender();
  }catch(e){ toast((e&&e.message)||"删除失败"); }
}

/** 登出复位：清掉用户管理页（四个子页签）的页面级状态 —— 含两个草稿快照、准入记忆、
 *  模板选中态，以及「已初始化」标记。
 *  ⚠️ 少了这一步，换账号登录会看到上一个账号的选中项与草稿；更隐蔽的是 `_umInited` 仍为 true
 *     ⇒ 那个页签**不会再重新取数**，于是"界面看着正常、数据是别人的"。 */
function reset(){
  global._uUsers = []; global._uSelId = null; global._uSearch = ""; global._uStatus = "all";
  global._umOrig = { up: [], tp: [] };
  global._umRaw = { up: [], tp: [] };
  global._umMemo = {};
  global._umMeta = { name: "", desc: "" };
  global._umMetaSnap = { name: "", desc: "" };
  global._edLocked = {};
  global._moduleScope = null;
  global._tpls = []; _tpls = [];
  global._tplSelId = null; global._tplNew = false; global._tplQ = "";
  global._umInited = false; global._tplInited = false;
  _umSubTab = "accounts";
}

global.Users = {
    loadPermCatalog,
    permLabel,
    permGroups,
    _permCard,
    permCollect,
    setSubTab,
    openAcl,
    loadModuleScope,
    loadPermissionBundles,
    edBundleClick,
    edSensitiveClick,
    edSystemClick,
    umCodeModule,
    umModCodes,
    edL2Groups,
    edMsg,
    edL1Html,
    edL2Html,
    edCollect,
    edSync,
    edDirty,
    edOnChange,
    edRoot,
    edPfxOf,
    upInit,
    upRender,
    upTableHtml,
    upPanelHtml,
    upSelect,
    upOnSearch,
    upOnStatus,
    upOnTplPick,
    upReset,
    upSave,
    tplTabInit,
    tplRender,
    tplTableHtml,
    tplPanelHtml,
    tplSelect,
    tplNew,
    tplOnMeta,
    tplOnSearch,
    tplReset,
    tplSavePanel,
    tplDelete,
    aclFetchAndRender,
    aclRenderInto,
    aclCell,
    aclSet,
    aclRefresh,
    aclSave,
    contractAclTab,
    pwdToggle,
    listUsers,
    renderUsersPage,
    uOnSearch,
    uOnStatus,
    filteredUsers,
    userTableHtml,
    uEditUser,
    uDoEditUser,
    uToggleActive,
    tplLoad,
    uNewUser,
    uCreateUser,
    uResetPwd,
    uDoResetPwd,
    uMcpToken,
    uDoMcpToken,
    mcCopy,
    uSaveMcpPlain,
    uDelUser,
    uDoDelUser,
    reset,
    myPermsCardHtml,
    openMyAccount,
    openChangePwd,
    doChangePwd,
  };
})(window);
