// tag_rules.js —— 标签树「建索引 + 打标规则 + 树渲染小工具」的**单一真源**（D24b，2026-09-21）
//
// 为什么要有它（合并前的事实，均有行号与实测支撑）：
//   · 建索引 `_idx` 有 **3 份**（`library_upload` / `library_arch` / `library_browse`）。
//     原第 4 份在 `library_acl.js`（资料库「权限管理」页），该页已于 2026-09-26 撤除、文件退役。
//     ⚠️ `library_arch` 那份**只建了 `byId`/`children`/`roots`**，缺 `ancOf`/`rootOf`/`rootExcl`
//     ⇒ 这正是它的弹窗不得不写 `_mHitDescendants()` **每次调用现场重建祖先集**的原因。
//     **索引不完整 ⇒ 逼出第二份规则实现**，这是本次合并的最大动机。
//   · 打标规则（同链只保最深一层 / 互斥树单选）有 **3 份**逐条同构的实现
//     （`library_upload::_applyTag` / `library_browse::toggle` / `library_arch::mToggle`）。
//   · `_hl`（关键字高亮）与 `_visibleRows`（折叠剪枝 + 搜索命中祖先链）各 **2 份**，
//     逐字同构（仅 ES5/ES6 写法差异）。
//
// ⚠️ **本模块是纯函数层**（skill `frontend-refactor-equivalence-check` §0 的先决条件）：
//    不读全局态、不写 DOM、不发请求。凡依赖外部的一律**注入参数**：
//      `esc`（转义在 `common.js`）/ `q`（各页自己的搜索词）/ `cm`（折叠偏好快照）。
//    ⇒ 这样它才能被 Node 直接装载做等价性比对，也才不会反过来绑死页面状态。
//
// ⚠️ **刻意不收**：`_fmtSize` / `_extOf` / `_fmtDT` / `_tile` / `_ownerLabel`（文件展示类格式化）。
//    它们不属于「标签树」领域，重复度低（1~7 行）、收敛收益小，收进来只会让本模块职责混杂。
//    真要收敛，应另立 `file_fmt.js` 或并入 `common.js` —— 属独立一批。
//
// ⚠️ **迁入原则 = 逐字搬运**：所有函数体从原实现**原样搬来**（含 `[...set].forEach` 这种
//    "先展开再遍历"的写法 —— 它是有意的：`Set.forEach` 边遍历边删可能漏掉未访问元素）。
//    只把 `S.xxx` 换成参数 ⇒ 保证「同一输入下输出必然相同」。
(function (global) {
  'use strict';

  /** 建树索引（纯函数）。
   *
   *  ⚠️ **字段必须与旧实现逐字一致**（`roots`/`children[k]` 的 id 升序排序、`ancOf` 为 Set、
   *  `rootExcl` 以**根 id** 为键）—— 调用方还有大量代码直接读这些字段，任何顺序或形状变化
   *  都会变成"看起来没改、实际行为变了"。
   *
   *  @returns {{byId: object, children: object, roots: any[], ancOf: object,
   *             rootOf: object, rootExcl: object}}
   */
  function build(tags) {
    const byId = {}, children = {}, roots = [];
    (tags || []).forEach(t => {
      byId[t.id] = t;
      if (t.parent_id == null) roots.push(t);
      else (children[t.parent_id] = children[t.parent_id] || []).push(t);
    });
    // 根按 id 序；子按 id 序
    roots.sort((a, b) => a.id - b.id);
    Object.keys(children).forEach(k => children[k].sort((a, b) => a.id - b.id));
    const ancOf = {}, rootOf = {}, rootExcl = {};
    (tags || []).forEach(t => {
      const anc = new Set();
      let cur = t.parent_id, guard = 0;
      while (cur != null && guard < 200) {
        anc.add(cur);
        cur = byId[cur] ? byId[cur].parent_id : null;
        guard++;
      }
      ancOf[t.id] = anc;
      let root = t.id;
      while (byId[root] && byId[root].parent_id != null) root = byId[root].parent_id;
      rootOf[t.id] = root;
      rootExcl[root] = !!byId[root].exclusive;
    });
    return { byId, children, roots, ancOf, rootOf, rootExcl };
  }

  /** 应用一次「勾选 / 取消」（纯函数，**不就地修改传入的 ids**）。
   *
   *  规则（与后端 `attachments._validate_tag_set` 同口径）：
   *   ① **同一条祖先链不可并存**：勾更深的自动退掉已选祖先；若已选**子孙**则**拒绝**勾祖先
   *      （子孙隐含祖先，并存属冗余）；② **互斥树**（根 `exclusive=true`）内至多 1 个，后勾的顶掉先勾的。
   *
   *  ⚠️ 返回**纯值**而不是就地改：批量场景下各元素的既有标签不同 ⇒ 同一个标签对甲可加、
   *  对乙会被规则拒绝 ⇒ **必须逐元素结算、由调用方汇总汇报**，
   *  否则会出现"界面显示勾上了、实际没生效"（静默失败）。
   *
   *  ⚠️ `[...set].forEach` **不可改成 `set.forEach`**：后者在遍历中删除**未访问**元素会跳过它，
   *  这里是"边遍历边删"的语义，必须先在快照上遍历。
   *
   *  @returns {{ids: number[], replaced: number|null, rejected: number|null, unchanged: boolean}}
   *    `replaced` = 因互斥被顶掉的旧标签；`rejected` = 因已选更深子孙而拒绝（**ids 不变**）；
   *    `unchanged` = 取消勾选时该标签本就不在（仅供调用方准确计数，**不是失败**）。
   */
  function apply(idx, ids, tid, checked) {
    const set = new Set(ids || []);
    if (!checked) {
      const had = set.delete(tid);
      return { ids: [...set], replaced: null, rejected: null, unchanged: !had };
    }
    // 已选其子孙 ⇒ 子孙更深、隐含本节点 ⇒ 拒绝勾选上级（避免语义冗余）
    let hit = null;
    [...set].forEach(x => { if (idx.ancOf[x] && idx.ancOf[x].has(tid)) hit = x; });
    if (hit != null) return { ids: [...set], replaced: null, rejected: hit, unchanged: false };
    // 移除已选的祖先（本节点更深，保最深一层）
    [...set].forEach(x => { if (idx.ancOf[tid] && idx.ancOf[tid].has(x)) set.delete(x); });
    // 互斥树单选：同一根下其他选中项被替换
    const rt = idx.rootOf[tid];
    let replaced = null;
    if (idx.rootExcl[rt]) {
      [...set].forEach(x => { if (idx.rootOf[x] === rt) { set.delete(x); replaced = x; } });
    }
    set.add(tid);
    return { ids: [...set], replaced, rejected: null, unchanged: false };
  }

  /** 标签名（找不到时回落 `#id`）。 */
  function name(idx, tid) {
    const t = idx.byId[tid];
    return t ? t.name : ("#" + tid);
  }

  /** 标签的完整路径名（`A / B / C`），用于 tooltip。 */
  function pathName(idx, id) {
    const parts = [];
    let cur = id, guard = 0;
    while (cur != null && guard < 200) {
      const t = idx.byId[cur];
      if (!t) break;
      parts.unshift(t.name);
      cur = t.parent_id;
      guard++;
    }
    return parts.join(" / ");
  }

  /** 关键字高亮：把名字里命中 `rawQ` 的片段包成 `<mark class="libtag-hl">`。
   *
   *  ⚠️ `esc` **必须由调用方注入**（本项目转义实现在 `common.js`）—— 本模块不碰全局。
   *  ⚠️ 若把 `esc` 写成"模块内自带一份"，会出现**两套转义**，其中一套迟早漂移。
   *  ⚠️ 大小写不敏感匹配，但**回填的是原文切片**（保持原大小写）。
   */
  function hl(nm, rawQ, esc) {
    const q = (rawQ || "").trim();
    if (!q) return esc(nm);
    const lc = nm.toLowerCase(), ql = q.toLowerCase();
    const out = [];
    let i = 0, p;
    while ((p = lc.indexOf(ql, i)) >= 0) {
      out.push(esc(nm.slice(i, p)), `<mark class="libtag-hl">`, esc(nm.slice(p, p + q.length)), `</mark>`);
      i = p + q.length;
    }
    out.push(esc(nm.slice(i)));
    return out.join("");
  }

  /** 树的可视行（扁平的节点数组）：折叠剪枝 + 搜索时保留命中节点及其祖先链。
   *
   *  ⚠️ 描述符两态语义不同，改动时别混：
   *   · **有搜索词** ⇒ 折叠偏好**被忽略**（命中即展开，否则搜到的东西看不见）；
   *   · **无搜索词** ⇒ 按 `cm`（折叠偏好）剪枝。
   *  ⚠️ 搜索态下"祖先链保留"是靠 `subHit` 自下而上回填实现的（子命中 ⇒ 祖先也命中），
   *  不是单独一条向上遍历 —— 改写成"先找命中再补祖先"必须保证**顺序与层级都一致**。
   *
   *  @param ix  `build()` 的结果（只读 `children` / `roots`）
   *  @param rawQ 原始搜索词（本函数内部 trim + 小写化）
   *  @param cm  折叠偏好快照（`Library.foldMap()`）
   */
  function visibleRows(ix, rawQ, cm) {
    const q = (rawQ || "").trim().toLowerCase();
    if (q) {
      const subHit = {};
      const mark = t => {
        let r = (t.name || "").toLowerCase().indexOf(q) >= 0;
        (ix.children[t.id] || []).forEach(c => { if (mark(c)) r = true; });
        subHit[t.id] = r;
        return r;
      };
      ix.roots.forEach(mark);
      const out = [];
      const walkQ = list => list.forEach(t => {
        if (!subHit[t.id]) return;
        out.push(t);
        const k = ix.children[t.id];
        if (k && k.length) walkQ(k);
      });
      walkQ(ix.roots);
      return out;
    }
    const out = [];
    const walk = list => list.forEach(t => {
      out.push(t);
      const k = ix.children[t.id];
      if (k && k.length && !cm[t.id]) walk(k);
    });
    walk(ix.roots);
    return out;
  }

  global.TagRules = { build, apply, name, pathName, hl, visibleRows };
})(window);
