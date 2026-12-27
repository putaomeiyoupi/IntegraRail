// users_acl.js —— 用户管理 ·「资源授权」子页签（R-0131 第 2 批：R-0134 / R-0135 / R-0142；v3.0 加第 4 段）
//
// 四段统一为**资源轴**：左选资源 → 右给用户开权限。
// （2026-09-25 使用者拍板「两个标签下的选择逻辑统一」；依据是后端 `app/acl_engine.py` 里
//   两处树形 ACL 共用同一个判定核、唯一差异只是外键列名 `tag_id` / `node_id`。）
//
//   ① 资料库标签     左标签树     → 右「用户 × 读/写」    保存 = PATCH /library-tag-permissions（diff 批量）
//   ② 调试管理节点   左项目节点树 → 右「用户 × 读/写」    保存 = POST  /commissioning/perm/save（**即时**）
//   ②b 调试管理阶段  左项目列表   → 右「用户 × 阶段」（写） 保存 = POST  /commissioning/perm/stage-save（**即时**）
//   ③ 合同级         左合同平铺   → 右「用户 × 权限码」三态 保存 = POST /contract-permissions/apply（按用户 diff）
//
// ⚠️ 四段**形状不同、组件不共用**（R-0142 ④）：①②是树（有子树继承、无 DENY），
//    ②b 是「用户 × 阶段」的**布尔格**（勾=授予写、无继承、无三态），
//    ③ 是平铺 `(类型, 合同号, 权限码)` + `effect ∈ {grant, deny}`（无继承、有 DENY）。
//    硬套同一套组件 = 让界面假装有继承 / 假装没有 DENY ⇒ 两边都会说谎。
//    ⚠️ ②b 与 ② **口径必须一致**（同页签、要能横向看）：用户都取 `matrix.users`（活跃非 admin）。
// ⚠️ 门槛 = `user:manage`（四段门槛重合：`isAdminUser()` 就是 `hasPerm("user:manage")`）。
//    故 R-0134「资料库段**刻意不要求** library:read」与 R-0135「调试段原为仅 admin、不得放宽」
//    同时成立 —— 本页既不校验 `library:read`，也没有比 `user:manage` 更松的门。
// ⚠️ **保存语义与用户列表口径逐段保持原样**（迁移批次不顺手改交互/口径）：
//    ① 批量 diff + 保存按钮，取 `/users`（非 admin、**含停用** → 可筛选、可清空该用户）；
//    ② ②b 点一下即时生效，取 matrix.users（后端只下发活跃非 admin）；
//    ③ 批量 diff + 保存按钮。差异已记入 DEV_CODING_GUIDE §5.10。
// ⚠️ **第 2 批期间故意与旧实现并存**：`commissioning.js` / `users.js` 的旧 ACL 代码在第 3 批
//    （R-0135 ① / R-0142 ① / R-0136）随旧入口一并撤除。此处不做「提前删旧」，避免迁移期出现窗口。
'use strict';
(function (global) {
  const $ = global.$;
  const esc = global.esc;
  const escA = global.escA;
  const api = global.api;
  const bindEntityCombo = global.bindEntityCombo;

  const SEGS = [
    { k: 'lib', label: '资料库标签' },
    { k: 'cs', label: '调试管理节点' },
    { k: 'cst', label: '调试管理阶段' },
    { k: 'ct', label: '合同级（逐份授权 · 可单独拒绝）' },
  ];
  const ACCS = ['read', 'write'];
  const ACC_CN = { read: '读', write: '写' };

  const S = {
    host: null,
    seg: 'lib',
    rowOpts: {},             // 当前段的用户行选项（writeGate / clearUser / unit）
    uq: '',                  // 用户搜索（两段共用一份会话态；切段保留）
    ust: 'all',              // 用户状态过滤 all / active / inactive
    msg: '',                 // 段内错误/提示行
    // ---- ① 资料库 ----
    lib: { tags: [], ix: null, grants: {}, pend: {}, rid: null, tq: '' },
    // ---- ② 调试管理 ----
    cs: { nodes: [], grants: {}, rid: null, tq: '', fold: {} },
    // ---- ②b 调试管理阶段（A7 定案：资源授权第 3 子段；左=项目→阶段，右=用户 × 阶段）----
    //   ⚠️ 与 ② 的差别：② 是**树 + 读/写两列**（作用域含子树）；本段是**项目→阶段两层 + 单列勾选**
    //      （阶段无父子继承，只有「授予写权限 / 不授予」两态，故不需要"由祖先涵盖"那一态）。
    cst: { stages: [], grants: {}, pid: null, tq: '', fold: {}, pend: {} },
    // ---- ③ 合同级 ----
    ct: { type: 'supply', contracts: [], loadedType: '', cid: null, rows: [], grants: {}, tq: '' },
    // 三段的「可授权用户」**各持一份**（F5-02）：原先共用 S.users 被 ②/②b 覆写
    //   ⇒ ① 的停用账号消失、③ 行随访问顺序变化。③ 的行直接取 S.ct.rows（后端全量含停用）。
    libUsers: [],            // ① 资料库：/users（非 admin、含停用）
    csUsers: [],             // ② 调试管理节点：/commissioning/perm/matrix.users（活跃非 admin）
    cstUsers: [],            // ②b 调试管理阶段：/commissioning/perm/stage-matrix.users
  };

  const ekey = (uid, rid, acc) => `${uid}:${rid}:${acc}`;
  /** 渲染序号：`_renderSeg` 每次 +1。
   *  🔴 2026-10-21（v1.3.0 发版判绿时发现）：**旧渲染覆盖新渲染**的竞态防护。
   *    场景：点开「用户管理 → 资源授权」⇒ `setSubTab('acl')` 触发 `UsersAcl.init()`，
   *    它**不被 await**（`users.js::setSubTab` 只把 promise 存进 `_umAclInitP`）⇒ init 在后台渲染
   *    默认的「资料库标签」段（要等 `/library-tag-permissions/matrix` + `/library-tags` 两个慢请求）。
   *    若此时用户（或 e2e）**立刻切到「合同级」段** ⇒ 合同级表先画好，随后 lib 的慢请求返回、
   *    `_renderSeg` 把 `body.innerHTML` 整块换成资料库段 ⇒ **合同级的 `#ua_ct_rows` 消失**，
   *    读数是「三态单元格 0 个」，页面看上去像"合同级没有权限码"。
   *    ⇒ 每次渲染取一个序号，写 DOM 前先比一次：不是最新 ⇒ 本次渲染作废（**只作废写 DOM**，
   *      装载到的状态照常留在 S 里，不回滚）。
   */
  let _renderSeq = 0;
  /** 归一化用户（两段的来源不同，形状统一到这一份）。 */
  const normUser = u => ({
    id: u.user_id != null ? u.user_id : u.id,
    username: u.username || '',
    full_name: u.full_name || '',
    is_active: u.is_active !== false,
    global_read: !!u.global_read,
    global_write: !!u.global_write,
  });
  const nameOf = u => u.full_name || u.username;
  const labelOf = u => esc(nameOf(u)) + (u.full_name && u.full_name !== u.username
    ? `<span class="muted u-fs11">（${esc(u.username)}）</span>` : '');

  /* ---------------------------------------------------------------- 壳 */

  /** 整页渲染（四段共用一个壳：标题 + 规则说明 + 分段标签 + 段体）。 */
  function _shell() {
    const host = S.host;
    if (!host) return;
    host.innerHTML = `
      <div class="card u-mb0">
        <div class="d-flex u-row-center u-fww u-gap10 u-mb8">
          <b>资源授权</b>
          <span class="muted u-fs12">按「资源」配权限：先在左边选一样资源，再在右边决定谁能用它。</span>
        </div>
        <div class="muted u-fs12 u-lh17 u-bgf6 u-bn u-r8 u-p8x12 u-mb12">
          <b>四段为什么长在一起</b>：它们都是「某个资源的授权」（四段的门槛都是 <b>user:manage</b>）。
          <br><b>但四段的判定不同，所以组件不共用</b>：
          资料库标签 / 调试管理节点是<b>树</b> —— 授权粒度是树节点、作用域含<b>整棵子树</b>，<b>没有「拒绝」</b>
          （本级取消不掉来自上级的授权，要改只能去上级节点）；
          调试管理阶段是<b>布尔格</b>「用户 × 阶段」（勾 = 授予该阶段的<b>写</b>权限，无继承、无三态，
          且<b>必须先有项目写权限</b>才生效）；
          合同级是<b>按合同逐份</b>设置的「合同类型 + 合同号 + 权限码」，<b>没有继承</b>，但每格有<b>三态</b>：
          未设置 / 允许 / <b>拒绝</b> —— 拒绝能压过全局权限。
        </div>
        <div class="subtabs" id="ua_segs">
          ${SEGS.map(s => `<div class="subtab${s.k === S.seg ? ' active' : ''}" data-k="${s.k}"
            data-act="UsersAcl.setSeg" data-args="${escA(JSON.stringify([s.k]))}">${esc(s.label)}</div>`).join('')}
        </div>
      </div>
      <div id="ua_body"></div>`;
  }

  /* ------------------------------------------------------- 通用小组件 */

  /** 用户搜索 + 状态过滤行（两段共用；输入框固定渲染，只刷列表容器）。 */
  function _userBar(cntId) {
    const opt = [['all', '全部状态'], ['active', '仅启用'], ['inactive', '仅停用']]
      .map(o => `<option value="${o[0]}"${o[0] === S.ust ? ' selected' : ''}>${o[1]}</option>`).join('');
    return `<div class="d-flex u-g8 u-aic u-fww u-mb6">
      <input type="search" id="ua_uq" class="libtag-q u-w160" placeholder="搜索用户名 / 姓名"
        value="${escA(S.uq)}" autocomplete="off"
        data-act="UsersAcl.userQ" data-ev="input" data-args="[&quot;$value&quot;]">
      <select id="ua_ust" class="u-m0 u-mw140"
        data-act="UsersAcl.userSt" data-ev="change" data-args="[&quot;$value&quot;]">${opt}</select>
      <span class="fx1"></span>
      <span class="muted u-fs11" id="${cntId}"></span>
    </div>`;
  }

  /** 用户列表行：`用户 / 全局码 / 读 / 写`（树形两段共用）。
   *  access 的三种态（与 §5.10 的说明一致）：
   *    own  → 本节点有显式行：可勾可取消；
   *    byAnc→ 由祖先节点涵盖（引擎无 DENY）⇒ 显示为已勾但**不可在本节点取消**；
   *    none → 未授。
   *  ⚠️ 资料库段（`opts.writeGate === 'and'`）要对**没有全局 library:write** 的用户，在「写」那一格
   *     **就地**打标：资料库写权限 = 全局写码 **AND** 标签授权 ⇒ 这种勾选是**静默无效**的。
   *     提示必须落在**那一行那一格**：换成资源轴后，同时可能有多行处于这种状态，
   *     按「当前选中用户」给一句总提示指不准（旧页是用户轴，才那么写）。 */
  function _userRows(stateOf, opts) {
    opts = opts || {};
    const list = _filteredUsers();
    if (!list.length) return `<tr><td colspan="4" class="muted u-p12">没有符合条件的可授权用户</td></tr>`;
    return list.map(u => {
      const acts = ACCS.map(acc => {
        const st = stateOf(u.id, acc);
        const dis = st.byAnc;
        const gate = (acc === 'write' && opts.writeGate === 'and' && !u.global_write && (st.own || st.byAnc))
          ? '<i class="ua-warn" title="该用户没有全局 library:write：这一格勾了也不会生效（静默无效）。资料库写权限 = 全局写权限且标签授权，两者缺一不可；调试管理那段只需其一。">⚠</i>'
          : '';
        const tip = st.byAnc
          ? '由上级节点授权涵盖（授权作用域含整棵子树）；本级取消不掉，要改请到上级节点'
          : (st.own ? '点一下收回本级授权' : '点一下在本节点授权（作用域含整棵子树）');
        const cls = 'lib-acl-ck' + (dis ? ' u-cna u-op45' : ' u-cp');
        return `<td class="tac"><label class="${cls}" title="${tip}">
          <input type="checkbox" class="u-wauto" name="acl_perm" ${st.own || st.byAnc ? 'checked' : ''} ${dis ? 'disabled' : ''}
            data-act="UsersAcl.toggle" data-ev="change"
            data-args="${escA(JSON.stringify([u.id, acc, '$checked']))}">${ACC_CN[acc]}${gate}</label></td>`;
      }).join('');
      const notes = [];
      if (!u.global_read) notes.push('无全站读权限');
      if (!u.global_write) notes.push('无全站写权限');
      if (!u.is_active) notes.push('已停用');
      const clearCell = opts.clearUser
        ? `<td class="tac"><button class="ghost sm" data-act="UsersAcl.clearUser"
            data-args="${escA(JSON.stringify([u.id]))}"
            title="收回该用户在${esc(opts.unit || '本段')}上的全部授权">清空</button></td>` : '';
      return `<tr>
        <td>${labelOf(u)}${notes.length ? `<div class="muted u-fs11">${notes.join(' / ')}</div>` : ''}</td>
        <td class="muted u-fs11">${u.global_read ? '读 ✓' : '读 —'} / ${u.global_write ? '写 ✓' : '写 —'}</td>
        ${acts}${clearCell}</tr>`;
    }).join('');
  }

  /** 当前段的用户集（F5-02：三段各持一份，互不覆写）。 */
  function _segUsers() {
    if (S.seg === 'lib') return S.libUsers;
    if (S.seg === 'cs') return S.csUsers;
    if (S.seg === 'cst') return S.cstUsers;
    return [];
  }
  /** 用户过滤（搜索 + 状态；树形两段共用）。 */
  function _filteredUsers() {
    const q = (S.uq || '').trim().toLowerCase();
    const all = _segUsers();
    return all.filter(u => {
      if (S.ust === 'active' && !u.is_active) return false;
      if (S.ust === 'inactive' && u.is_active) return false;
      if (!q) return true;
      return u.username.toLowerCase().indexOf(q) >= 0 || (u.full_name || '').toLowerCase().indexOf(q) >= 0;
    });
  }
  function _userCount() { return `${_filteredUsers().length} / ${_segUsers().length}`; }

  /* ------------------------------------------------ ①② 树形两段 */

  /** 树行 HTML（**与 §5.5 同范式**：`data-lvl` 落缩进，行内不放任何内联样式）。
   *  o = { row, sel, folded, onPick, onFold, badge(n), extra(n), title } */
  function _treeRowHtml(o) {
    const n = o.row.n, hasKids = o.row.hasKids;
    const tri = global.Tree.tri(o.folded, hasKids && !o.q, o.onFold, [n.id],
      `${o.folded ? '展开' : '折叠'}子级`);
    // ⚠️ 别给名字挂 `u-wno`：`.u-wno` = `white-space:normal`（允许换行），而 `.libtag-name-txt` 自带
    //    `nowrap + ellipsis` —— 两者**同属性**，`.u-wno` 在 index.css 里更靠后 ⇒ 静默覆盖，长名字
    //    真的会换行；行又是 `.libtag-row{height:30px}` 固定高、`align-items:center` 不拉伸 ⇒ 换行后的
    //    文字**上下都溢出**，压到相邻行上（使用者 2026-09-26 截图报的「文字重叠」就是这个）。
    //    ⇒ 一律走 `.libtag-name-txt` 自带的「单行 + 省略号」，全文进 `title`（同 `contracts_supply.js` 的写法）。
    const name = `<span class="libtag-name-txt" title="${escA(n.name)}">${esc(n.name)}</span>`;
    return `<div class="libtag-row${o.sel ? ' sel' : ''}" data-rid="${n.id}" data-lvl="${o.row.d + 1}">
      ${tri}${global.Tree.dotBare(hasKids, hasKids ? 'u-bgsl' : '')}
      <span class="libtag-name u-cp" title="${escA(o.title)}"
        data-act="UsersAcl.pick" data-args="${escA(JSON.stringify([n.id]))}">${name}</span>
      ${o.extra ? o.extra(n) : ''}<span class="fx1"></span>${o.badge ? o.badge(n) : ''}</div>`;
  }

  /** 段体（两段共用一份模板，只有左边的树数据与右上角的按钮不同）。
   *  ⚠️ 2026-09-26：外层补 `.card`（与 ③ 合同级同款白色底框）。早前只有 ③ 有卡、①② 是两栏"裸"排，
   *     同一页里两段长得不像一家人（使用者截图反馈）⇒ 三段一律「一个完整的白色底框 + 内容在框内」。
   *     左侧那句标题（「标签树（点标签名选作用域）」/「项目节点（点节点名选作用域）」）已按反馈删除：
   *     它说的是"点名字选作用域"，而右侧 `#ua_hint` 首句已经在讲「作用域 = X 及全部子标签」——
   *     重复，且白占树区顶上第一行；逐行的 `title`（悬停提示）保留不动（见 `_treeRowHtml`）。 */
  function _treeSegHtml(cfg) {
    const info = cfg.info || '';
    /* 树上方那行（搜索框 + 两个折叠按钮）—— 2026-09-26 使用者要求「按钮与树右对齐、搜索框同步加长」：
       · 搜索框用 `u-flex1min`（`flex:1; min-width:0`）吃掉全部余量 ⇒ 两个按钮被顶到最右，与树的右缘齐平；
       · 第一个按钮再加 `u-mla`（`margin-left:auto`）兜住「万一这行以后允许换行」的情形 ——
         `fx1` 那种弹性占位在换行时会留在上一行、起不到右推作用（同 §4.3 的既有注释）。
       ⚠️ 不要再写回 `u-w160`：`.libtag-q` 自带 `width:200px`，两个类都声明 width = **同属性双类**
         （门禁 C5 抓的正是这种静默覆盖）；现在主尺寸由 flex-basis 决定。
       ⚠️ 本注释**必须留在 JS 注释里**，不能做成模板字符串里的 HTML 注释：反引号会**截断模板字符串**
         （踩实过一次）。 */
    return `<div class="card u-mb0"><div class="d-flex u-g12 u-aifs">
      <div class="lib-acl-side">
        <div class="d-flex u-g8 u-mb8">
          <input type="search" id="ua_treeq" class="libtag-q u-flex1min" placeholder="${escA(cfg.ph)}"
            value="${escA(cfg.tq)}" autocomplete="off"
            data-act="UsersAcl.treeQ" data-ev="input" data-args="[&quot;$value&quot;]">
          <button class="ghost sm u-mla" data-act="UsersAcl.foldAll" data-args="[false]">全部展开</button>
          <button class="ghost sm" data-act="UsersAcl.foldAll" data-args="[true]">全部折叠</button>
        </div>
        <div id="ua_tree" class="u-b3 u-r8 u-p8 u-mh440 u-oa"></div>
        <div class="muted u-fs11 u-mt6" id="ua_treeinfo">${info}</div>
      </div>
      <div class="fx1 u-minw0">
        <div class="muted u-fs12 u-lh17 u-bgf6 u-bn u-r8 u-p8x12 u-mb12" id="ua_hint">${cfg.hint}</div>
        ${_userBar('ua_ucnt')}
        <div class="tbl-scroll"><table class="tbl"><thead><tr>
          <th>用户</th><th>全局码</th><th class="tac">读</th><th class="tac">写</th>
          ${cfg.extraCol ? `<th class="tac">${esc(cfg.extraCol)}</th>` : ''}
        </tr></thead><tbody id="ua_rows"></tbody></table></div>
        <div class="d-flex u-g10 u-mt12 save-bar">
          ${cfg.actions}
          <span class="inline-msg" id="ua_msg">${esc(S.msg)}</span>
          <span class="fx1"></span>
        </div>
      </div></div></div>`;
  }

  /** 树行落容器（**一律走 rowsInto**：缩进由行上的 data-lvl 经 CSSOM 落地，见 §5.5 / 门禁 C8）。 */
  function _paintTree(cfg) {
    const el = S.host && S.host.querySelector('#ua_tree');
    if (!el) return;
    global.Tree.rowsInto(el, _treeRowsHtml(cfg));
    const info = S.host.querySelector('#ua_treeinfo');
    if (info) info.innerHTML = cfg.info || '';
  }

  /** 只刷用户列表容器（输入框所在区域**绝不重建**，否则输入第一个字符就失焦，见 §4.3）。 */
  function _paintUsers(stateOf) {
    const host = S.host;
    if (!host) return;
    const tb = host.querySelector('#ua_rows');
    if (tb) tb.innerHTML = _userRows(stateOf, S.rowOpts);
    const cnt = host.querySelector('#ua_ucnt');
    if (cnt) cnt.textContent = _userCount();
    _syncSaveBtn();
  }
  function _paintMsg() {
    // ⚠️ 槽是 `.inline-msg`（**单行 + 省略号**，挂在按钮行里 ⇒ 出现不改变行高）；被省略号截掉的
    //    部分靠 `title` 悬停读全 ⇒ 每次写入必须**同时同步 title**（否则长文案就真的看不全了）。
    const el = S.host && S.host.querySelector('#ua_msg');
    if (!el) return;
    const s = S.msg || '';
    el.textContent = s;
    el.title = s;
  }
  function _syncSaveBtn() {
    const b = S.host && S.host.querySelector('#ua_save');
    if (!b) return;
    const n = _pendCount();
    b.disabled = n === 0;
    // ⚠️ 文案要**按段**取：合同级那段的按钮本来叫「保存矩阵」（`_ctSegHtml` 里就是这么写的），
    //    早前这里无条件写成「保存授权改动（N 项）」⇒ 一渲染就把模板里的字**覆盖**掉，
    //    合同级永远显示资料库段的措辞（实测截图发现；e2e 原来只断言"可点"、没断言文字 ⇒ 漏网）。
    const base = (S.seg === 'ct') ? '保存矩阵' : '保存授权改动';
    b.textContent = n ? `${base}（${n} 项）` : base;
  }

  /* ------------------------------------------------ ① 资料库标签 */

  function _libCfg() {
    const L = S.lib;
    const sel = L.rid;
    return {
      ph: '搜索标签名…',
      tq: L.tq,
      info: L.tq
        ? `搜索「${esc(L.tq)}」：显示命中标签 + 其祖先链（折叠偏好未改，清空关键字恢复整树）。`
        : '',
      hint: sel == null
        ? '请先在左边选一个标签。'
        : `作用域 = <b>${esc(_libNameOf(sel))}</b> 及<b>全部子标签</b>。
           文件须<b>每个标签都放行</b>才可见；从未配置授权的树保持<b>开放</b>
           （有全局 <span class="um-mono">library:read</span> 即可访问），
           首次为某树授权即切换为<b>白名单</b>（未授权的用户将看不到该树）。
           <br><span class="u-cbad">⚠️ 资料库的「写」需要<b>两项同时具备</b>：全局写权限
           <b>加上</b>本标签的授权，缺一不生效。
           给没有全局写权限的人勾「写」<b>不会生效</b>（该行会打 ⚠，见右表）。</span>`,
      extraCol: '操作',
      rowOpts: { writeGate: 'and', clearUser: true, unit: '资料库标签' },
      actions: `<button class="sm primary" id="ua_save" data-act="UsersAcl.save">保存授权改动</button>
        <button class="ghost sm" data-act="UsersAcl.reload">刷新</button>`,
    };
  }
  function _libNameOf(id) {
    const t = S.lib.ix && S.lib.ix.byId[id];
    return t ? t.name : `#${id}`;
  }
  /** 该树是否已配置（orig 或 pending 里有该树的任何行）→ 根行打「白名单 / 开放」徽标。 */
  function _libCfgTrees() {
    const L = S.lib, cfg = new Set();
    const add = k => {
      const p = k.split(':');
      const root = p.length === 3 && L.ix ? L.ix.rootOf[+p[1]] : null;
      if (root != null) cfg.add(root);
    };
    Object.keys(L.grants).forEach(add);
    Object.keys(L.pend).forEach(k => { if (L.pend[k]) add(k); });
    return cfg;
  }
  function _libStateOf(uid, rid, acc) {
    const L = S.lib, k = ekey(uid, rid, acc);
    // ⚠️ `pend` 必须**显式记 false**（不能"取消勾选就删键"）：收回已有授权时若删键，
    //    `_libSave` 只遍历 pend 的键 ⇒ 那条 diff 会**静默丢掉**（勾了半天保存后没变化）。
    const p = L.pend[k];
    const own = (p === undefined) ? !!L.grants[k] : !!p;
    const byAnc = [...(L.ix.ancOf[rid] || [])].some(a => !!L.grants[ekey(uid, a, acc)]);
    return { own: own, byAnc: byAnc };   // 注意：byAnc 只看服务端行（祖先的 pending 不存在于本轴）
  }
  function _treeRowsHtml(cfg) {
    if (S.seg === 'lib') {
      const L = S.lib;
      if (!L.tags.length) return '<div class="muted u-p12">暂无标签树，先到「资料库 → 标签管理」建树后再授权</div>';
      const rows = global.Tree.rowsOf(L.tags, {
        sort: (a, b) => (a.sort_order || 0) - (b.sort_order || 0) || a.id - b.id,
        folded: id => !!(global.Library.foldMap() || {})[id],
        q: L.tq,
      });
      if (!rows.length) return '<div class="muted u-p12">无匹配标签</div>';
      const cfgTrees = _libCfgTrees();
      return rows.map(row => _treeRowHtml({
        row: row, sel: L.rid === row.n.id, folded: !!(global.Library.foldMap() || {})[row.n.id],
        q: L.tq, onFold: 'UsersAcl.fold', title: `选中「${row.n.name}」为授权作用域`,
        // ⚠️ 2026-09-26 按使用者要求**删掉行内的「(N文件)」计数**：它是标签树的**内容统计**，
        //    在「给谁授权」这页里既不参与判断、又把名字挤短（本页要读的是标签名与层级）。
        //    要看每个标签下有多少文件，去「资料库 → 标签管理」。
        badge: n => n.parent_id == null
          ? (cfgTrees.has(n.id)
            ? '<span class="libtag-flag excl" title="该树已配置授权：仅授权用户可见/可写">白名单</span>'
            : '<span class="libtag-flag" title="该树未配置任何授权：有全局权限即可访问">开放</span>')
          : '',
      })).join('');
    }
    // ② 调试管理节点
    const C = S.cs;
    if (!C.nodes.length) return '<div class="muted u-p12">暂无项目节点</div>';
    const rows = global.Tree.rowsOf(C.nodes, {
      sort: (a, b) => (a.sort_order || 0) - (b.sort_order || 0) || a.id - b.id,
      folded: id => !!C.fold[id],
      q: C.tq,
    });
    if (!rows.length) return '<div class="muted u-p12">无匹配节点</div>';
    return rows.map(row => _treeRowHtml({
      row: row, sel: C.rid === row.n.id, folded: !!C.fold[row.n.id], q: C.tq,
      onFold: 'UsersAcl.fold', title: `选中「${row.n.name}」为授权作用域`,
      badge: n => n.parent_id == null ? '<span class="libtag-flag">项目</span>' : '',
    })).join('');
  }
  function _csStateOf(uid, rid, acc) {
    const C = S.cs;
    const own = C.grants[ekey(uid, rid, acc)] === 'own';
    const byAnc = C.grants[ekey(uid, rid, acc)] === 'anc';
    return { own: own, byAnc: byAnc };
  }

  /* ------------------------------------------------ ②b 调试管理阶段（A7 定案） */

  /** 阶段授权段的用户行 × 阶段列**矩阵**。
   *
   *  ⚠️ **为什么不复用 `_treeSegHtml`**：那个模板的右侧是「用户 × 读/写」两列 (`_userRows`)，
   *     或最多一个固定 `extraCol`；阶段是**变长**的列集（每项目阶段数不同）⇒ 需要真正的
   *     「用户行 × N 列」矩阵。这里按 ③ 合同级段（`_ctSegHtml`）的矩阵写法来做，**不新造组件范式**。
   *  ⚠️ **只有两态**（勾 = 授予写 / 不勾 = 未授）：阶段**无父子继承、无 DENY**（`user_project_stage_permission`
   *     仅存 grant，收回 = 删行）⇒ 不存在 ② 段那种"由祖先涵盖"的中间态。
   *  ⚠️ **保存语义沿用 ② 段的「即时」**（`R-0161` §11.2 定论：同页签相邻段，交互不该跳变）——
   *     勾一下立即 `POST /commissioning/perm/stage-save`，**没有**保存按钮。
   */
  function _cstSegHtml() {
    const C = S.cst;
    // 左栏：项目列表（项目根）→ 展开为该项目各阶段（两层，项目为父、阶段为子）。
    // ⚠️ 只列「有阶段的项目」——没有阶段的项目点进去右栏会是空表，不如不列。
    const props = _cstProjects();
    const pidOpt = props.length
      ? props.map(p => `<option value="${p.id}"${p.id === C.pid ? ' selected' : ''}>${esc(p.name)}（${p.n} 个阶段）</option>`).join('')
      : '<option value="" disabled selected>（暂无含阶段的项目）</option>';
    const stages = C.stages.filter(s => s.project_id === C.pid);
    const rows = S.cstUsers.length
      ? S.cstUsers.map(u => `<tr>
          <td>${labelOf(u)}</td>
          <td class="muted u-fs12">${u.global_write ? '写 ✓' : '写 —'}</td>
          ${stages.map(s => `<td class="tac">${_cstCell(u.id, s.id)}</td>`).join('')}</tr>`).join('')
      : '<tr><td class="muted u-p12" colspan="3">没有可授权用户</td></tr>';
    return `<div class="card u-mb0">
      <div class="d-flex u-g8 u-aic u-fww u-mb8">
        <span class="muted u-fs12">项目</span>
        <select class="u-m0 u-mw320" data-act="UsersAcl.cstPickProject" data-ev="change"
          data-args="[&quot;$value&quot;]">${pidOpt}</select>
        <span class="fx1"></span>
        <span class="muted u-fs11">${stages.length ? `本项目 ${stages.length} 个阶段` : ''}</span>
      </div>
      <div class="muted u-fs12 u-lh17 u-bgf6 u-bn u-r8 u-p8x12 u-mb12">
        <b>阶段授权规则</b>：阶段授权是<b>写权限的特化</b> —— 用户必须先有该项目的<b>写权限</b>，
        这里再勾上<b>具体阶段</b>，才能对该阶段提交调试记录 / 重开。
        <br>⚠️ <b>未勾 = 无该阶段权限</b>（<b>不继承</b>项目写权限，也<b>不继承</b>同项目其他阶段）：
        <b>每个阶段都要单独勾</b>。<b>读侧不受影响</b>（设备/记录/统计仍只看全局读权限）。
        <br><b>管理员</b>（user:manage）恒直通全部阶段，不参与本表。
      </div>
      ${stages.length
        ? `<div class="tbl-scroll"><table class="tbl"><thead><tr>
            <th>用户</th><th>全局写码</th>
            ${stages.map(s => `<th class="tac" data-sid="${s.id}">${esc(s.name)}${s.is_active ? '' : '（已停用）'}</th>`).join('')}
          </tr></thead><tbody id="ua_cst_rows">${rows}</tbody></table></div>`
        : '<div class="muted u-p12">该项目暂无调试阶段 —— 先到「调试管理 → 阶段」建阶段后再授权。</div>'}
      <div class="d-flex u-g10 u-mt12">
        <button class="ghost sm" data-act="UsersAcl.reload">刷新</button>
        <span class="inline-msg" id="ua_msg">${esc(S.msg)}</span>
        <span class="fx1"></span>
        <span class="muted u-fs11">勾选<b>即时生效</b>（无保存按钮）。</span>
      </div></div>`;
  }
  /** 左栏项目列表（从阶段反推：只列有阶段的项目根；名字取 ② 段已装载的节点表）。 */
  function _cstProjects() {
    const seen = {}; const out = [];
    S.cst.stages.forEach(s => { seen[s.project_id] = (seen[s.project_id] || 0) + 1; });
    Object.keys(seen).forEach(pid => {
      out.push({ id: +pid, n: seen[pid], name: _csNameOf(+pid) });
    });
    out.sort((a, b) => a.id - b.id);
    return out;
  }
  /** 阶段格：勾 = 授予写（`grant:true`）/ 不勾 = 未授（`grant:false`）。
   *  ⚠️ 与 ② 段同款 `.lib-acl-ck` 复选框外观，但**无 disabled 态**（阶段无继承）。 */
  function _cstCell(uid, sid) {
    const on = !!S.cst.grants[ekey(uid, sid, 'write')];
    return `<label class="lib-acl-ck u-cp" title="${on ? '点一下收回该阶段授权' : '点一下授予该阶段写权限（需该用户已有项目写权限才生效）'}">
      <input type="checkbox" class="u-wauto" name="acl_stage" ${on ? 'checked' : ''}
        data-act="UsersAcl.cstToggle" data-ev="change"
        data-args="${escA(JSON.stringify([uid, sid, '$checked', '$el']))}">授</label>`;
  }
  /** 加载阶段授权矩阵（`GET /commissioning/perm/stage-matrix`）。
   *  ⚠️ 用户来自 matrix.users（后端只下发活跃非 admin，同 ② 段口径）⇒ **不调 `_loadUsers`**
   *     （那个取 `/users` 会把 ② 段"含停用"的口径混进来；本段与 ② 同页签，口径须一致）。 */
  async function _loadCst() {
    const m = await api('/commissioning/perm/stage-matrix');
    const C = S.cst;
    C.stages = m.stages || [];
    C.grants = {};
    (m.grants || []).forEach(g => { C.grants[ekey(g.user_id, g.stage_id, g.access || 'write')] = true; });
    S.cstUsers = (m.users || []).map(normUser);
    const props = _cstProjects();
    C.pid = C.pid != null && props.some(p => p.id === C.pid)
      ? C.pid : (props.length ? props[0].id : null);
  }
  /** 单格即时保存（沿用 ② 段语义：一次一格，无保存按钮）。 */
  async function _cstSaveOne(uid, sid, grant, el) {
    try {
      await api('/commissioning/perm/stage-save', {
        method: 'POST',
        body: JSON.stringify({ items: [{ user_id: uid, stage_id: sid, access: 'write', grant: grant }] }),
      });
      (grant ? global.toast('已授权', true) : global.toast('已收回', true));
      await _loadCst();
      if (S.seg === 'cst') _renderSeg();   // 重绘（右栏格子态回到服务端真值）
    } catch (e) {
      S.msg = (e && e.message) || String(e);
      if (el) el.checked = !grant;         // F5-03：失败回退被点的复选框
      _paintMsg();
    }
  }

  /* ------------------------------------------------ ③ 合同级 */

  /** 该合同类型下可用于合同级授权的**全部**码（按目录前缀取，不写死清单）。
   *  ⚠️ 权限目录在 `users.js` 里是**模块私有**的（`_permCatalog` 没有挂到 window）⇒ 只能走它导出的
   *     `Users.permGroups()` 取（`permLabel()` 同理）。早前写成 `global._permCatalog` 拿到的是
   *     `undefined` ⇒ 合同级段渲染出一张**没有码的空表**（页面不报错、只是没格子）。 */
  function _ctCodes() {
    const pre = S.ct.type + ':';
    const out = [];
    (global.Users ? global.Users.permGroups() : []).forEach(g => {
      g.items.forEach(p => { if (String(p.code).indexOf(pre) === 0) out.push(p.code); });
    });
    return out;
  }
  function _ctLabel(code) {
    return (global.Users && global.Users.permLabel) ? global.Users.permLabel(code) : code;
  }
  function _ctEffect(uid, code) {
    const r = S.ct.rows.find(x => x.user_id === uid);
    return (r && r.contract_effects && r.contract_effects[code]) || '';
  }
  /** 单码「是否已授」= (全局 ∪ 本合同 GRANT) − 本合同 DENY，**不含**读写闭包。 */
  function _ctHas(uid, code) {
    const r = S.ct.rows.find(x => x.user_id === uid) || {};
    if (r.is_super_admin) return true;
    const eff = (r.contract_effects || {})[code] || '';
    if (eff === 'deny') return false;
    if (eff === 'grant') return true;
    return (r.global_codes || []).indexOf(code) >= 0;
  }
  /** 合同级**有效**码（与后端 `effective_contract_codes` 逐字同口径）：
   *  `(全局 ∪ GRANT) − DENY`，再按「有写必有读」做闭包 —— 写码在、读码不在 ⇒ 写不生效。
   *  ⚠️ 闭包必须**两边都有**：这里少做一步，界面就会显示「写还亮着」，与后端 403 打架。 */
  function _ctEffective(uid, code) {
    if (!_ctHas(uid, code)) return false;
    if (/:write$/.test(code) && !_ctHas(uid, code.replace(/:write$/, ':read'))) return false;
    return true;
  }
  /** `R-0147`「有写必有读」在**合同级**的提示（⚠，**只提示、不拦保存**）。
   *
   *  语义（2026-11-13 使用者定调）：**「拒绝读」＝这份合同对他不可见**。
   *  既已不可见，就不该还能改 —— 否则「隐藏」只是视觉上的，知道合同 ID 照样提交。
   *  故后端在 `effective_contract_codes` 里做闭包：`X:write` 在、`X:read` 不在 ⇒ 写不生效
   *  （与全局层 `assert_read_implied` 禁止「有写无读」同一条原则）。
   *
   *  前端只负责把两种**配了也没用**的情况标出来（不拦保存）：
   *   - 写格＝授予、但读无效 ⇒ 这条授予被闭包取消，当前不生效；
   *   - 读格＝拒绝、且**同一份合同上还授予了写** ⇒ 那条写授予会被一并取消（白配）。
   *  全局写 + 拒绝读 是**正常**操作（＝隐藏这份合同，连带停写），不在此打标，
   *  语义写在规则说明区。全局本身不自洽（历史数据）同样不标 —— 那改矩阵治不好。
   *  ⚠️ 类名用 `ua-warn`（不是 `ua-mark`）：`ua-mark` 已被「补授/覆盖全局/无效降权」
   *     的 e2e 逐格对账占用，混用会让那组断言把 ⚠ 当成标注。 */
  function _ctRwWarn(uid, code) {
    const isWrite = /:write$/.test(code);
    const isRead = /:read$/.test(code);
    if (!isWrite && !isRead) return '';
    const pair = isWrite ? code.replace(/:write$/, ':read') : code.replace(/:read$/, ':write');
    const eff = _ctEffect(uid, code);
    if (isWrite && eff === 'grant' && !_ctEffective(uid, code)) {
      return '<i class="ua-warn" title="这条「授予写」当前不生效：本合同对他是「不可见」'
        + '（读无效），而后端按「有写必有读」把写一并取消（不可见即不可改）。'
        + '要让它生效，请同时授予读；否则这条授予可以删掉。">⚠</i>';
    }
    if (isRead && eff === 'deny' && _ctEffect(uid, pair) === 'grant') {
      return '<i class="ua-warn" title="同一份合同上还「授予」了写：读被拒绝后写会被一并取消'
        + '（不可见即不可改），那条写授予是白配。建议把写改回「无」，或同时恢复读。">⚠</i>';
    }
    return '';
  }
  /** 三态格（复用 `.acl3` 家族；只切 `on` 类，颜色由 CSS 按 `data-v` 给）。 */
  function _ctCell(uid, code, locked) {
    const eff = _ctEffect(uid, code);
    const st = eff === 'grant' ? 'grant' : (eff === 'deny' ? 'deny' : 'none');
    const row = S.ct.rows.find(x => x.user_id === uid) || {};
    const glob = (row.global_codes || []).indexOf(code) >= 0;
    let mark = '';
    if (st === 'grant' && !glob) mark = '<i class="ua-mark">补授</i>';
    if (st === 'deny') mark = glob ? '<i class="ua-mark">覆盖全局</i>' : '<i class="ua-mark">无效降权</i>';
    if (locked) return `<span class="acl3"><button class="acl3-btn" disabled>直通</button></span>`;
    const mk = (v, txt) => `<button class="acl3-btn${st === v ? ' on' : ''}" data-v="${v}"
      data-act="UsersAcl.ctSet" data-args="${escA(JSON.stringify([uid, code, v, '$el']))}">${txt}</button>`;
    return `<span class="acl3">${mk('none', '无')}${mk('grant', '授予')}${mk('deny', '拒绝')}${mark}${_ctRwWarn(uid, code)}</span>`;
  }
  /** 三态一变，同一行的「有效读/写」就跟着变 ⇒ **该行 ⚠ 必须重算**，
   *  否则提示会滞留在已经不成立的格子上（比没有提示更误导）。 */
  function _refreshCtWarn(uid) {
    const tr = S.host && S.host.querySelector(`#ua_ct_rows tr[data-uid="${uid}"]`);
    if (!tr) return;
    tr.querySelectorAll("td[data-code]").forEach(td => {
      const span = td.querySelector(".acl3");
      if (!span) return;
      const html = _ctRwWarn(uid, td.getAttribute("data-code"));
      const cur = span.querySelector(".ua-warn");
      if (html && !cur) span.insertAdjacentHTML("beforeend", html);
      else if (html && cur) cur.outerHTML = html;
      else if (!html && cur) cur.remove();
    });
  }
  function _ctSegHtml() {
    const C = S.ct;
    const typeOpt = [['supply', '供货合同'], ['purchase', '采购合同']]
      .map(o => `<option value="${o[0]}"${o[0] === C.type ? ' selected' : ''}>${o[1]}</option>`).join('');
    // 合同下拉 = 可搜索 combo（2026-10-27）：合同量上千时原生 select 无法按合同号/单位搜，
    // 只能从头滚。候选行与回显共用 `text`；回显走 `__label`（纯文本）避免 `&` 变 `&amp;`。
    const curCt = C.contracts.find(c => c.id === C.cid);
    const ctCombo = `<div class="combo u-w320"><input id="ua_ct_cid" class="combo-input" autocomplete="off"
        value="${curCt ? escA(curCt.text) : ''}"${curCt ? ` data-sel="${curCt.id}"` : ''}
        placeholder="${C.contracts.length ? '输入合同号或客户/供应商搜索…' : '（无可用合同）'}"
        ${C.contracts.length ? '' : 'disabled'}><div id="ua_ct_cid_box" class="combo-list"></div></div>`;
    const codes = _ctCodes();
    // F5-02：合同级行取后端矩阵 rows（全量含停用），不再依赖被其它段覆写的共用用户集。
    const ctUsers = S.ct.rows.map(r => ({
      id: r.user_id, username: r.username || '', full_name: r.full_name || '',
      is_active: r.is_active !== false, is_super_admin: !!r.is_super_admin,
    }));
    const rows = ctUsers.length
      ? ctUsers.map(u => `<tr data-uid="${u.id}">
          <td>${labelOf(u)}${u.is_active ? '' : ' <span class="pill bad u-fs11">停用</span>'}
            ${u.is_super_admin ? ' <span class="pill ok u-fs11">管理员直通</span>' : ''}</td>
          <td class="muted u-fs12">${_ctGlobalText(u.id)}</td>
          ${codes.map(c => `<td data-code="${esc(c)}">${_ctCell(u.id, c, u.is_super_admin)}</td>`).join('')}</tr>`).join('')
      : '<tr><td class="muted u-p12" colspan="4">没有可授权用户</td></tr>';
    return `<div class="card u-mb0">
      <div class="d-flex u-g8 u-aic u-fww u-mb8">
        <span class="muted u-fs12">合同类型</span>
        <select class="u-m0 u-mw140" data-act="UsersAcl.ctType" data-ev="change"
          data-args="[&quot;$value&quot;]">${typeOpt}</select>
        <span class="muted u-fs12">合同</span>
        ${ctCombo}
        <span class="fx1"></span>
        <span id="ua_ctstate" class="muted u-fs11"></span>
      </div>
      <div class="muted u-fs12 u-lh17 u-bgf6 u-bn u-r8 u-p8x12 u-mb12">
        <b>合同级授权规则</b>：按<b>每份合同</b>单独设置「合同类型 + 合同号 + 权限码」，<b>没有父子、没有继承</b>。
        每格<b>三态</b>：<b>未设置</b>＝不表态 ⇒ 该合同上沿用他的全局权限；<b>授予</b>＝在这份合同上追加；
        <b>拒绝</b>＝在这份合同上收回（<b>能压过全局权限</b>）。
        <br>⚠️ 关键一句：<b>「未设置」≠「拒绝」</b> —— 只有拒绝能压过全局权限，未设置压不过。
        <br>⚠️ <b>「拒绝读」＝这份合同对他不可见，也就不可改</b>（R-0147）：本段先按
        「全局 ∪ 授予 − 拒绝」算<b>有效集</b>，再做<b>有写必有读</b>闭包 —— 写码在、读码不在 ⇒
        写不生效。所以拒绝读会连带停掉他的写（否则「隐藏」只是视觉上的：知道合同 ID 照样能提交）。
        <br>配了也没用的格子旁会标 <i class="ua-warn">⚠</i>（授予写但读无效 / 同一合同既授予写又拒绝读），
        鼠标悬停看处置建议；<b>只提示，不拦保存</b>。
      </div>
      <div class="tbl-scroll"><table class="tbl"><thead><tr>
        <th>用户</th><th>全局权限（本类型）</th>
        ${codes.map(c => `<th>${esc(_ctLabel(c))}<div class="muted u-fs11">${esc(c)}</div></th>`).join('')}
      </tr></thead><tbody id="ua_ct_rows">${rows}</tbody></table></div>
      <div class="d-flex u-g10 u-mt12 save-bar">
        <button class="sm primary" id="ua_save" data-act="UsersAcl.save">保存矩阵</button>
        <button class="ghost sm" data-act="UsersAcl.reload">刷新</button>
        <span class="inline-msg" id="ua_msg">${esc(S.msg)}</span>
        <span class="fx1"></span>
        <span class="muted u-fs11">管理员（user:manage）在本类型上<b>直通全部权限</b>，不参与合同级配置。</span>
      </div></div>`;
  }
  function _ctGlobalText(uid) {
    const r = S.ct.rows.find(x => x.user_id === uid) || {};
    const pre = S.ct.type + ':';
    const got = (r.global_codes || []).filter(c => String(c).indexOf(pre) === 0);
    return got.length ? got.map(c => esc(_ctLabel(c))).join('、') : '—';
  }

  /* ---------------------------------------------------------- 保存 */

  /** 待提交改动数（①③ 用；② 是即时保存，恒 0）。 */
  function _pendCount() {
    if (S.seg === 'lib') return Object.keys(S.lib.pend).filter(k => {
      const want = S.lib.pend[k];
      return want !== !!S.lib.grants[k];
    }).length;
    if (S.seg === 'ct') return _ctChanges().length;
    return 0;
  }
  function _ctChanges() {
    const out = [];
    S.ct.rows.forEach(r => {
      if (r.is_super_admin) return;
      const codes = _ctCodes();
      const cur = {};
      codes.forEach(c => { const e = (r.contract_effects || {})[c]; if (e) cur[c] = e; });
      const orig = S.ct.orig[r.user_id] || {};
      if (JSON.stringify(cur) !== JSON.stringify(orig)) out.push({ user_id: r.user_id, grants: cur });
    });
    return out;
  }

  async function save() {
    S.msg = '';
    let done = false;
    try {
      if (S.seg === 'lib') done = await _libSave();
      else if (S.seg === 'ct') done = await _ctSave();
    } catch (e) {
      S.msg = (e && e.message) || String(e);
    }
    if (done) await _renderSeg();          // 保存成功 = 重新装载（orig/pend 归位、徽标同步）
    else { _paintMsg(); _syncSaveBtn(); }
  }

  /** ① 资料库：diff → 一次 PATCH（幂等；grant=false 对不存在的行是 no-op）。 */
  async function _libSave() {
    const L = S.lib, changes = [];
    Object.keys(L.pend).forEach(k => {
      const p = k.split(':'), want = L.pend[k], has = !!L.grants[k];
      if (want === has) return;
      changes.push({ user_id: +p[0], tag_id: +p[1], access: p[2], grant: want });
    });
    if (!changes.length) { S.msg = '没有需要保存的改动'; return false; }
    const r = await api('/library-tag-permissions', { method: 'PATCH', body: JSON.stringify({ changes: changes }) });
    global.toast(`已保存：授权 ${r.granted} 项 / 收回 ${r.revoked} 项`, true);
    await _loadLib(S.lib.rid);
    return true;
  }
  /** ③ 合同级：按用户 diff → 每人一次 apply；管理员行跳过（后端亦拒绝）。
   *  保存前做**冲突检测**：拒绝对管理员无效、无全局码时「拒绝」是无效降权（可能是笔误）。 */
  async function _ctSave() {
    const changes = _ctChanges();
    if (!changes.length) { S.msg = '没有需要保存的改动'; return; }
    const bad = [];
    changes.forEach(ch => {
      const r = S.ct.rows.find(x => x.user_id === ch.user_id) || {};
      Object.keys(ch.grants).forEach(code => {
        if (ch.grants[code] !== 'deny') return;
        if (r.is_super_admin) bad.push(`「${r.username}」是管理员：合同级「拒绝」对其不生效（直通），该格无效。`);
        else if ((r.global_codes || []).indexOf(code) < 0) {
          bad.push(`「${r.username}」全局权限里没有「${_ctLabel(code)}」：「拒绝」是无效降权，可能是笔误。`);
        }
      });
    });
    if (bad.length) { S.msg = '保存不通过，检测到 ' + bad.length + ' 处冲突：' + bad.join('；'); return false; }
    const C = S.ct;
    await Promise.all(changes.map(ch => api('/contract-permissions/apply', {
      method: 'POST',
      body: JSON.stringify({
        user_id: ch.user_id, contract_type: C.type, contract_id: C.cid,
        grants: ch.grants, source: 'matrix',
      }),
    })));
    global.toast(`已保存 ${changes.length} 个用户的合同级授权`, true);
    await _loadCt(C.cid);
    return true;
  }
  /** ② 调试管理：单格即时保存（该段原有语义，保持不动）。 */
  async function _csSaveOne(uid, rid, acc, grant) {
    try {
      await api('/commissioning/perm/save', {
        method: 'POST',
        body: JSON.stringify({ items: [{ user_id: uid, node_id: rid, access: acc, grant: grant }] }),
      });
      global.toast(grant ? '已授权' : '已收回', true);
      await _loadCs(rid);
      // F5-03：保存成功必须重绘用户表 —— 祖先授权/收回后子孙行的「已勾+禁用(涵盖)」态要跟着变
      if (S.seg === 'cs') _paintUsers((u2, a2) => _csStateOf(u2, S.cs.rid, a2));
    } catch (e) {
      S.msg = (e && e.message) || String(e);
      _paintMsg();
      // 失败回退被点的复选框（按服务端真值重绘）
      if (S.seg === 'cs') _paintUsers((u2, a2) => _csStateOf(u2, S.cs.rid, a2));
    }
  }

  /* ---------------------------------------------------------- 装载 */

  /** ① 资料库段专用用户集：每次进入**重新取** `/users`（非 admin、含停用）。
   *  F5-02：不再 `if (length) return` 缓存（新建/停用账号不重登也能看到）；也不再与 ②/②b 共用。 */
  async function _loadLibUsers() {
    const all = await api('/users');
    S.libUsers = (Array.isArray(all) ? all : [])
      .filter(u => u && !(u.permissions || []).includes('user:manage'))
      .map(u => normUser({
        user_id: u.id, username: u.username, full_name: u.full_name, is_active: u.is_active,
        global_read: (u.permissions || []).includes('library:read'),
        global_write: (u.permissions || []).includes('library:write'),
      }));
  }
  /** ① 装载：权限矩阵 + 标签树（+ 用户表）。 */
  async function _loadLib(rid) {
    await _loadLibUsers();
    const [m, tags] = await Promise.all([
      api('/library-tag-permissions/matrix'),
      api('/library-tags'),
    ]);
    const L = S.lib;
    L.tags = Array.isArray(tags) ? tags : [];
    L.ix = global.TagRules.build(L.tags);
    L.grants = {};
    (m.grants || []).forEach(g => { L.grants[ekey(g.user_id, g.tag_id, g.access)] = true; });
    L.pend = {};
    L.rid = rid != null ? rid : (L.rid != null && L.ix.byId[L.rid] ? L.rid : (L.ix.roots[0] ? L.ix.roots[0].id : null));
    L.uid = L.uid != null && S.libUsers.some(u => u.id === L.uid) ? L.uid : (S.libUsers[0] ? S.libUsers[0].id : null);
  }
  /** ② 装载：权限矩阵（后端已给出 users / nodes / grants）。 */
  async function _loadCs(rid) {
    const m = await api('/commissioning/perm/matrix');
    const C = S.cs;
    C.nodes = m.nodes || [];
    C.grants = {};
    (m.grants || []).forEach(g => { C.grants[ekey(g.user_id, g.node_id, g.access)] = 'own'; });
    // 继承态：自己没行、但某祖先有行 ⇒ 'anc'（该段同样「授权即涵盖子树、无 DENY」）
    const parentOf = {}, hasGrant = {};
    C.nodes.forEach(n => { if (n.parent_id != null) parentOf[n.id] = n.parent_id; });
    Object.keys(C.grants).forEach(k => {
      const p = k.split(':');
      hasGrant[p[0] + ':' + p[1] + ':' + p[2]] = true;
    });
    Object.keys(hasGrant).forEach(k => {
      const p = k.split(':');
      let cur = parentOf[+p[1]];
      while (cur != null) {
        const kk = p[0] + ':' + cur + ':' + p[2];
        if (k === kk) break;
        if (hasGrant[kk]) { C.grants[k] = 'anc'; break; }
        cur = parentOf[cur];
      }
    });
    S.csUsers = (m.users || []).map(normUser);
    C.rid = rid != null ? rid : (C.rid != null && C.nodes.some(n => n.id === C.rid)
      ? C.rid : (C.nodes.length ? C.nodes[0].id : null));
  }
  /** ③ 装载：合同列表（按类型）或某合同的矩阵。
   *  ⚠️ 同一类型已加载过就复用：合同集合不因「换一份合同」而变，而 `_renderSeg` 每次点选都会跑，
   *     不缓存等于每选一份合同重拉 1000 条（limit 放大后代价明显）。刷新按钮会显式清缓存。 */
  async function _loadCtContracts(type) {
    if (S.ct.loadedType === type && S.ct.contracts.length) {
      S.ct.cid = S.ct.contracts.some(c => c.id === S.ct.cid)
        ? S.ct.cid : (S.ct.contracts.length ? S.ct.contracts[0].id : null);
      return;
    }
    const path = type === 'purchase' ? '/purchase-contracts' : '/supply-contracts';
    // limit 必须显式给：列表默认 200 条 ⇒ 第 201 份合同不进候选（静默缺项）。
    // 1000 = 后端上限；破千需改远程搜索，而不是继续加大 limit。
    const list = await api(path + '?limit=1000&offset=0');
    S.ct.contracts = (Array.isArray(list) ? list : []).map(c => {
      const party = ((type === 'purchase' ? c.supplier_name : c.customer_name) || '');
      const no = c.contract_no || '';
      return {
        id: c.id,
        no,
        // 检索语料：合同号 + 往来单位 + 合同 id（下拉首列显示 `#id`，用户会照它搜）
        party: party + ' #' + c.id,
        text: `#${c.id} ${no}` + (party ? ` · ${party}` : ''),
      };
    });
    S.ct.loadedType = type;
    S.ct.cid = S.ct.contracts.some(c => c.id === S.ct.cid)
      ? S.ct.cid : (S.ct.contracts.length ? S.ct.contracts[0].id : null);
  }

  /** 合同下拉：可搜索（合同号 / 往来单位 / 合同 id），沿用全局 combo 范式。
   *  卡片每次渲染都重建 DOM ⇒ 每次渲染重新绑定，天然不会叠监听。 */
  function _bindCtCombo() {
    const inp = document.getElementById('ua_ct_cid');
    if (!inp || inp.disabled) return;
    const items = S.ct.contracts.map(c => ({ id: c.id, code: c.no, name: c.party, __label: c.text }));
    bindEntityCombo('ua_ct_cid', 'ua_ct_cid_box', items, '输入合同号或客户/供应商搜索…',
      (id) => { ctPick(id); }, (m) => esc(m.__label));
    // 聚焦清空搜索词、失焦回填「当前真正选中的那份」：卡片/矩阵是按 `S.ct.cid` 渲染的，
    // 框里若留着上次没选完的搜索词，看起来像已选中另一份合同 —— 会让人误判在编辑哪份。
    inp.addEventListener('focus', () => { inp.value = ''; });
    inp.addEventListener('blur', () => {
      const cur = S.ct.contracts.find(c => c.id === S.ct.cid);
      inp.value = cur ? cur.text : '';
    });
  }
  async function _loadCt(cid) {
    if (cid == null || !S.ct.contracts.length) { S.ct.rows = []; S.ct.orig = {}; return; }
    const m = await api(`/contract-permissions/matrix?contract_type=${S.ct.type}&contract_id=${cid}`);
    S.ct.rows = m.rows || [];
    S.ct.orig = {};
    S.ct.rows.forEach(r => {
      const codes = _ctCodes(), cur = {};
      codes.forEach(c => { const e = (r.contract_effects || {})[c]; if (e) cur[c] = e; });
      S.ct.orig[r.user_id] = cur;
    });
  }

  /* ---------------------------------------------------------- 渲染 */

  async function _renderSeg() {
    const host = S.host;
    if (!host) return;
    const body = host.querySelector('#ua_body');
    if (!body) return;
    // 🔴 渲染序号（见 `_renderSeq` 处的说明）：本次渲染的"身份证"。
    //    写 DOM 前必须比一次 —— 不是最新 ⇒ 已有更新的渲染在途 ⇒ 本次**只装载状态、不写 DOM**，
    //    否则旧段（如后台的「资料库标签」段）会把新段（如合同级）已经画好的表整块覆盖掉。
    const seq = ++_renderSeq;
    const seg = S.seg;                 // 本次渲染对应的段（取发起时的值，不取 await 之后的）
    S.msg = '';
    /** 本次渲染是否已过期（期间有更新的渲染发起）⇒ 过期就别写 DOM 了。 */
    const stale = () => seq !== _renderSeq;
    try {
      if (seg === 'lib') {
        await _loadLib();
        if (stale()) return;
        const cfg = _libCfg();
        S.rowOpts = cfg.rowOpts || {};
        body.innerHTML = _treeSegHtml(cfg);
        _paintTree(cfg);
        _paintUsers((uid, acc) => _libStateOf(uid, S.lib.rid, acc));
      } else if (seg === 'cs') {
        await _loadCs();
        if (stale()) return;
        S.rowOpts = { writeGate: 'or' };
        body.innerHTML = _treeSegHtml({
          ph: '搜索节点…', tq: S.cs.tq,
          info: S.cs.tq ? `搜索「${esc(S.cs.tq)}」：命中节点 + 祖先链。` : '',
          hint: `作用域 = <b>${esc(_csNameOf(S.cs.rid))}</b> 及<b>全部子孙</b>。
            <br><b>授权即能力</b>（满足其一即可）：勾「写」立即生效，<b>不要求</b>用户具备全局
            <span class="um-mono">commissioning:write</span>（仅需 <span class="um-mono">commissioning:read</span>）
            —— 与资料库那段「两者缺一不可」相反。
            <br>未配置授权行的项目树保持<b>开放</b>（有全局权限即可访问）。`,
          actions: `<button class="ghost sm" data-act="UsersAcl.reload">刷新</button>`,
        });
        _paintTree({});
        _paintUsers((uid, acc) => _csStateOf(uid, S.cs.rid, acc));
      } else if (seg === 'cst') {
        // ②b 阶段授权：先取节点表（左栏项目名用），再取阶段矩阵。
        await _loadCs();                       // 只为拿到节点名（_csNameOf 依赖 S.cs.nodes）
        await _loadCst();
        if (stale()) return;
        body.innerHTML = _cstSegHtml();
        _syncSaveBtn();
      } else {
        await _loadCtContracts(S.ct.type);
        await _loadCt(S.ct.cid);
        if (stale()) return;
        body.innerHTML = _ctSegHtml();
        _bindCtCombo();
        const st = host.querySelector('#ua_ctstate');
        if (st) st.textContent = S.ct.cid == null ? '（无可用合同）' : `本类型的码：${_ctCodes().length} 个`;
        _syncSaveBtn();
      }
    } catch (e) {
      if (stale()) return;            // 过期渲染的报错也别贴到页面上（会把新段的表盖成错误页）
      body.innerHTML = `<div class="err u-p16">加载失败：${esc((e && e.message) || e)}</div>`;
    }
  }
  function _csNameOf(id) {
    const n = S.cs.nodes.find(x => x.id === id);
    return n ? n.name : `#${id}`;
  }

  /* ---------------------------------------------------------- 交互 */

  async function init() {
    if (!S.host) S.host = document.getElementById('um_acl');
    if (!S.host) return;
    if (!global.hasPerm || !global.hasPerm('user:manage')) {
      S.host.innerHTML = '<div class="card u-mb0"><div class="err u-p16">无权限访问：本页需要「用户与权限管理」（user:manage）。</div></div>';
      return;
    }
    if (!S.segLoaded) { _shell(); S.segLoaded = true; }
    // ⚠️ 合同级段的码清单来自 `GET /permissions`（`_permCatalog`）。若管理员**直接**点进本页、
    //    没先去过「权限」页签，目录就还是空的 ⇒ 合同级会渲染出一张没有码的表（看着像"没数据"）。
    //    `loadPermCatalog()` 自带缓存，重复调用不打请求。
    if (global.Users && global.Users.loadPermCatalog) {
      try { await global.Users.loadPermCatalog(); } catch (e) { /* 失败则合同级段会是空表 */ }
    }
    await _renderSeg();
  }
  /** 切段：只重绘段体（壳里的分段标签只切 active）。 */
  async function setSeg(k) {
    if (!SEGS.some(s => s.k === k) || k === S.seg) return;
    S.seg = k;
    S.msg = '';
    if (S.host) {
      S.host.querySelectorAll('#ua_segs .subtab').forEach(el => {
        el.classList.toggle('active', el.dataset.k === k);
      });
    }
    await _renderSeg();
  }
  async function reload() {
    // 刷新按钮 = 显式重拉：清掉合同候选缓存（其它段不受影响，它们没有这份缓存）
    S.ct.loadedType = '';
    await _renderSeg();
  }

  /** 选中资源（两段共用）。 */
  async function pick(rid) {
    if (S.seg === 'lib') {
      if (S.lib.rid === rid) return;
      S.lib.rid = rid;
      // 选中变化只重绘树选中态 + 右侧（作用域变了 ⇒ 用户格的 own/byAnc 都要重算）
      _paintTree(_libCfg());
      const hint = S.host.querySelector('#ua_hint');
      if (hint) hint.innerHTML = _libCfg().hint;
      _paintUsers((uid, acc) => _libStateOf(uid, S.lib.rid, acc));
    } else if (S.seg === 'cs') {
      if (S.cs.rid === rid) return;
      S.cs.rid = rid;
      await _renderSeg();
    }
  }
  function treeQ(v) {
    if (S.seg === 'lib') { S.lib.tq = String(v == null ? '' : v); } else { S.cs.tq = String(v == null ? '' : v); }
    _paintTree(S.seg === 'lib' ? _libCfg() : {});
  }
  function fold(rid) {
    if (S.seg === 'lib') {
      const cur = !!(global.Library.foldMap() || {})[rid];
      global.Library.setCollapsed(rid, !cur);
    } else {
      if (S.cs.fold[rid]) delete S.cs.fold[rid]; else S.cs.fold[rid] = true;
    }
    _paintTree(S.seg === 'lib' ? _libCfg() : {});
  }
  function foldAll(collapse) {
    if (S.seg === 'lib') global.Library.foldAll(S.lib.tags, !!collapse);
    else {
      const C = S.cs, kids = {};
      C.nodes.forEach(n => { if (n.parent_id != null) (kids[n.parent_id] = kids[n.parent_id] || []).push(n); });
      C.nodes.forEach(n => {
        if (kids[n.id]) { if (collapse) C.fold[n.id] = true; else delete C.fold[n.id]; }
      });
    }
    _paintTree(S.seg === 'lib' ? _libCfg() : {});
  }
  function userQ(v) { S.uq = String(v == null ? '' : v); _paintUsers(_stateOfForSeg()); }
  function userSt(v) { S.ust = String(v || 'all'); _paintUsers(_stateOfForSeg()); }
  function _stateOfForSeg() {
    if (S.seg === 'lib') return (uid, acc) => _libStateOf(uid, S.lib.rid, acc);
    if (S.seg === 'cs') return (uid, acc) => _csStateOf(uid, S.cs.rid, acc);
    return null;
  }

  /** 树形两段的读/写切换。① 记 pending（批量保存）；② 即时保存。 */
  async function toggle(uid, acc, checked) {
    if (S.seg === 'lib') {
      const L = S.lib, k = ekey(uid, L.rid, acc);
      L.pend[k] = !!checked;            // ⚠️ 两个方向都要记（含 false），否则收回授权不会进 diff
      // ⚠️ 这里**不重建用户列表**：勾选框本身就是当前意图的显示，且重建会把表的内部滚动位置清回顶部
      //    （§4.3 同族）。要变的只有「保存」按钮的计数与可点状态。
      _syncSaveBtn();
    } else if (S.seg === 'cs') {
      await _csSaveOne(uid, S.cs.rid, acc, !!checked);
    }
  }
  /** 清空**某个用户**在资料库段的全部标签授权（旧页原有的能力；资源轴下按行给入口）。
   *  ⚠️ 这是跨资源的批量收回 ⇒ 必须二次确认（白名单树里收回会立刻失效）。 */
  async function clearUser(uid) {
    if (S.seg !== 'lib' || uid == null) return;
    const u = S.libUsers.find(x => x.id === uid);
    if (!u) return;
    const changes = Object.keys(S.lib.grants)
      .filter(k => k.indexOf(uid + ':') === 0)
      .map(k => { const p = k.split(':'); return { user_id: +p[0], tag_id: +p[1], access: p[2], grant: false }; });
    if (!changes.length) { global.toast(`「${nameOf(u)}」当前没有任何标签授权`); return; }
    if (!await global.confirmDialog(
      `确定收回「${nameOf(u)}」的全部标签授权（${changes.length} 项）？他在白名单树内的访问将立即失效。`)) return;
    try {
      await api('/library-tag-permissions', { method: 'PATCH', body: JSON.stringify({ changes: changes }) });
      global.toast(`已收回 ${changes.length} 项`, true);
      await _loadLib(S.lib.rid);
      await _renderSeg();
    } catch (e) { S.msg = (e && e.message) || String(e); _paintMsg(); }
  }

  /** ③ 合同级：类型切换 / 选合同 / 三态循环。 */
  async function ctType(v) {
    S.ct.type = v === 'purchase' ? 'purchase' : 'supply';
    S.ct.cid = null;
    S.ct.loadedType = '';       // 换类型必须重拉（候选集合不同）
    await _renderSeg();
  }
  async function ctPick(v) {
    const id = parseInt(v, 10);
    if (!id || isNaN(id)) return;
    // 🔴 必须写回 S.ct.cid：`_renderSeg` 按 `S.ct.cid` 装载矩阵与下拉回显，
    //    只调 `_loadCt(id)` 不赋值 ⇒ 选完立刻跳回上一份合同（表与下拉都不是刚选的那份）。
    //    写回后也不必在此处自己再 `_loadCt` —— `_renderSeg` 会按新 cid 装载，避免同一矩阵请求两遍。
    S.ct.cid = id;
    await _renderSeg();
  }
  /** ②b 阶段授权：切项目（左栏选择，重绘右栏矩阵）。 */
  async function cstPickProject(v) {
    const id = parseInt(v, 10);
    if (!id || isNaN(id) || S.cst.pid === id) return;
    S.cst.pid = id;
    await _renderSeg();
  }
  /** ②b 阶段授权：单格即时保存（勾 = 授予，取消 = 收回）。 */
  async function cstToggle(uid, sid, checked, el) {
    await _cstSaveOne(uid, sid, !!checked, el);
  }
  /** 跨模块引导入口（R3）：从「调试管理 → 模板 → 阶段」建完阶段后跳到本段并选中其项目。
   *  ⚠️ 本函数**自己**负责把段切到 `cst`（调用方不必先 setSeg）；`stageId` 只用于
   *     反查 project_id 并让该列高亮（**不自动授权**，授权仍须人工勾选）。 */
  async function chooseStageSeg(stageId) {
    try {
      // 阶段归属的项目从 stage-matrix 的 stages 里查（需要先加载过一次）
      if (!S.cst.stages.length) { try { await _loadCst(); } catch (e) { /* 无数据则只切段 */ } }
      const s = (S.cst.stages || []).find(x => x.id === stageId);
      if (s && s.project_id != null) S.cst.pid = s.project_id;
      // ⚠️ `_loadCst` 只在 pid 仍属该项目时保留它 ⇒ 先设 pid 再让它加载/重绘。
      if (S.seg !== 'cst') { S.seg = 'cst'; S.msg = ''; }
      await _renderSeg();                    // 统一走这里（无论切段与否都会重建壳标签态需自处理）
      if (S.host) {
        S.host.querySelectorAll('#ua_segs .subtab').forEach(el => {
          el.classList.toggle('active', el.dataset.k === 'cst');
        });
      }
      // 高亮目标阶段列（纯视觉提示；列头有 `data-sid`）
      if (stageId != null && S.host) {
        S.host.querySelectorAll('th[data-sid]').forEach(el => {
          el.classList.toggle('ua-col-hl', String(el.getAttribute('data-sid')) === String(stageId));
        });
      }
    } catch (e) { /* 引导失败不影响已建阶段 */ }
  }
  function ctSet(uid, code, val, btn) {
    const span = btn.parentNode;
    span.querySelectorAll('button[data-v]').forEach(b => {
      b.classList.toggle('on', b.getAttribute('data-v') === val);
    });
    const row = S.ct.rows.find(r => r.user_id === uid);
    if (!row) return;
    if (!row.contract_effects) row.contract_effects = {};
    if (val === 'none') delete row.contract_effects[code];
    else row.contract_effects[code] = val;
    _syncSaveBtn();
    _refreshCtWarn(uid);
  }

  function reset() {
    S.host = null;
    S.segLoaded = false;
    S.uq = ''; S.ust = 'all'; S.msg = '';
    S.lib = { tags: [], ix: null, grants: {}, pend: {}, rid: null, tq: '' };
    S.rowOpts = {};
    S.cs = { nodes: [], grants: {}, rid: null, tq: '', fold: {} };
    S.cst = { stages: [], grants: {}, pid: null, tq: '', fold: {}, pend: {} };
    S.ct = { type: 'supply', contracts: [], loadedType: '', cid: null, rows: [], grants: {}, tq: '' };
    S.libUsers = []; S.csUsers = []; S.cstUsers = [];
  }

  global.UsersAcl = {
    init, setSeg, reload, reset,
    pick, treeQ, fold, foldAll, userQ, userSt, toggle, clearUser, save,
    ctType, ctPick, ctSet,
    cstPickProject, cstToggle,
    chooseStageSeg,
  };
})(window);
