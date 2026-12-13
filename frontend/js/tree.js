// ============================================================================
// tree.js —— 通用树「纯函数层」（A 方案，2026-09-10）
// ----------------------------------------------------------------------------
// 目标：把散落在 12+ 处树实现里的**纯计算**与**HTML 片段**收敛到一处，先消除
//       `ancLast / indent / depth` 一类重复（`ancLast` 已随引导线实现一并删除，
//       缩进改由 `Tree.indent` 单点给出）；**不包含任何交互与状态**——折叠展开、
//       选中态、勾选、删除门禁、懒加载等一律留在各页面（沿用各页自己的命名空间）。
// 边界（重要，防止退化成「配置地狱」）：
//   · 无外部依赖（不引用 common.js 的 esc/escA）——名称转义由调用方负责；
//   · 不读全局态、不写 DOM、不发请求；
//   · 新能力请「新增函数」，不要给现有函数堆 option。
// 加载顺序：紧跟 common.js 之后（index.html），必须先于 library.js / commissioning.js。
// 参考实现来源：library.js::tagNodeRows 与 commissioning.js::csRowsOf
//   （两者逐行等价，本次合并；调用方行为不变）。
//
// 缩进规范（2026-09-10 定稿，2026-09-24 改 CSSOM 落地，详见 docs/DEV_CODING_GUIDE.md §5.5）：
//   树行一律用 **padding 缩进**、不使用引导线 SVG。
//   `level` 为后端下发字段（如 `t.level`）；行来自本层 rowsOf 时传 `row.d + 1`。
//   旧引导线实现的占位宽度按深度算（根叶子 0px / 根分支 16px）→ **同级节点错位 16px**；
//   padding 式只由 level 决定：同级恒对齐、子级恒递增 22px。
//   ⚠️ 2026-09-24（R-0043）：缩进**不再写进内联 `style=`**（CSP 的 `style-src` 去掉
//   `'unsafe-inline'` 后内联 style 属性整体失效，而缩进是逐行不同的数值、做不成静态 class）。
//   现在写法 = 行上写 `data-lvl="N"`，写进容器后由 `applyIndent(容器)` 用 **CSSOM** 落
//   `padding-left`（CSP 只管 HTML 源里的 `style=` 与 `<style>`，不管 CSSOM）。
// 用法：
//   const rows = Tree.rowsOf(list, { sort, folded: id => !!foldMap[id], q });
//   html = rows.map(r => '<div class="libtag-row" data-lvl="' + (r.d + 1) + '">' +
//                        Tree.tri(...) + Tree.dot(...) + ... + '</div>');
//   Tree.rowsInto(el, html);        // = el.innerHTML = html + applyIndent(el)（别只写前半句）
// ============================================================================
(function () {
  'use strict';

  /** 有序可见行：扁平 list → 折叠剪枝 + 关键字过滤（显示命中节点 + 其祖先链，祖先强制展开）。
   *  @param {Array} list 元素需含 id / parent_id / name，可含 sort_order
   *  @param {Object} [o] { sort?: (a,b)=>number, folded?: (id)=>boolean, q?: string }
   *  @returns {Array} row = { n, t, d, hasKids }
   *      · n 与 t 同指该节点（兼容 commissioning 的 n / library 的 t 两套既有命名，调用方零改动）
   *      · d = 深度（根 = 0）；行缩进写 `data-lvl="row.d + 1"`（由 `applyIndent` 落地）
   *      ⚠️ 2026-09-10：原先还返回 `isLast` / `ancLast`，其唯一消费者是引导线实现
   *      （用于判断竖线是否贯穿整行）。引导线已删除 → 两字段一并移除（全仓无其它引用）。
   */
  function rowsOf(list, o) {
    o = o || {};
    const sort = o.sort || function (a, b) { return a.id - b.id; };
    const folded = o.folded || function () { return false; };
    const roots = [], children = {};
    (list || []).forEach(function (t) {
      if (t.parent_id == null) roots.push(t);
      else (children[t.parent_id] = children[t.parent_id] || []).push(t);
    });
    roots.sort(sort);
    Object.keys(children).forEach(function (k) { children[k].sort(sort); });
    const q = (o.q || '').trim().toLowerCase();
    const subHit = {};
    if (q) {
      // 后序标记：自身或某后代命中（树为单亲无环，递归安全）
      const mark = function (t) {
        let r = ((t.name || '').toLowerCase().indexOf(q) >= 0);
        (children[t.id] || []).forEach(function (c) { if (mark(c)) r = true; });
        subHit[t.id] = r;
        return r;
      };
      roots.forEach(mark);
    }
    const rows = [];
    const walk = function (arr, d) {
      arr.forEach(function (t) {
        if (q && !subHit[t.id]) return;            // 搜索：非命中/非祖先链整棵跳过
        const kids = children[t.id] || [];
        rows.push({ n: t, t: t, d: d, hasKids: kids.length > 0 });
        if (kids.length && (q || !folded(t.id))) walk(kids, d + 1);   // 搜索时祖先链强制展开
      });
    };
    walk(roots, 0);
    return rows;
  }

  // ---- 树行缩进（2026-09-10 定稿的唯一范式；2026-09-24 `R-0043` 改为 CSSOM 落地）----
  // 这两个常数是**全仓唯一来源**：门禁 C8 会拒绝其它任何地方再写 `* 22 + 4`。
  const INDENT_STEP = 22;   // 步长：等于 .libtag-tri 的固定宽度，使三角列与父级名称成视觉阶梯
  const INDENT_BASE = 4;    // 基准：根行（level=1）的内缩量

  /** 树行缩进**像素数**：`(level - 1) * 22 + 4`。
   *  @param {number} level 1 起的层级；后端下发字段（如 `t.level`）直接传，rowsOf 的行传 `row.d + 1`。
   *  @returns {number} px 数值。
   *  ⚠️ 只写 `padding-left`、**不要写 `padding` 简写**：后者会连带覆盖 `.libtag-row` 的右侧 6px。
   *  ⚠️ `level` 非正数（undefined / 0 / 负数）一律按 1 处理；旧写法会产出 `padding-left:NaNpx`
   *      （无效声明被浏览器忽略 → 回落 6px），本函数改为确定性的 4px。
   *  ⚠️ **本函数返回数字、不再返回样式片段**（2026-09-24 有意改的）：片段形态一旦被拼回
   *      内联样式属性，就又踩回 CSP 红线（CSP 的 `style-src` 去掉 `'unsafe-inline'` 后内联
   *      样式属性整体失效，且 hash 对属性无效）；而数字被误拼只会产出一条无效声明
   *      （属性值写成裸数字、缺单位）—— 前者是**静默**失效，后者页面上立刻看得出来。
   *      调用方一律用 `applyIndent` / `rowsInto`，别把数字往 HTML 里拼。
   */
  function indentPx(level) {
    const lv = (typeof level === 'number' && level > 0) ? level : 1;
    return (lv - 1) * INDENT_STEP + INDENT_BASE;
  }

  /** 把容器内所有 `[data-lvl]` 行的左侧缩进落成 `padding-left`（**CSSOM 赋值**，CSP 不过问）。
   *  @param {Element} root 刚写完树行 HTML 的容器（也可传任意祖先节点）。
   *  · 只认 `[data-lvl]`，其它元素一概不碰（同一容器里混排的非树行不受影响）⇒ 幂等；
   *  · `data-lvl` 缺失/非数字/非正数一律按 1（与旧 `indent()` 口径逐字一致，= 4px）。
   */
  function applyIndent(root) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    const rows = root.querySelectorAll('[data-lvl]');
    for (let i = 0; i < rows.length; i++) {
      const el = rows[i];
      if (!el || !el.style) continue;
      el.style.paddingLeft = indentPx(parseInt(el.getAttribute('data-lvl'), 10)) + 'px';
    }
  }

  /** 树行落容器：`el.innerHTML = html` 与 `applyIndent(el)` **一起做**（原子，拆不开）。
   *  ⚠️ 为什么不分成两句写：漏掉后半句的后果是「整棵树失去缩进」——页面上挺明显，但静态检查
   *     全绿（`libtag-row` 仍在、`data-lvl` 仍在）。所以凡是「树行 HTML → 容器」一律走本函数；
   *     守卫 `tests/api/test_frontend_tree_indent_contract.py` 会拒绝把树行生产者直接赋给 `innerHTML`。
   *  ⚠️ 若容器里除树行外还有别的 HTML（如整页/弹窗外壳），用 `el.innerHTML = …; applyIndent(el)`。
   */
  function rowsInto(el, html) {
    if (!el) return;
    el.innerHTML = html;
    applyIndent(el);
  }

  /** 折叠三角按钮；无子节点（或搜索态，调用方传 hasKids=false）→ 同宽占位 span。
   *  `act` / `args` 为**委托层属性**（`data-act` 点分路径 + 实参数组），由调用方给出 ——
   *  本层不做命名空间决策（A 方案边界：交互仍归各页）。
   *
   *  ⚠️ 2026-09-23（R-0043）：本函数原先收的是**完整内联表达式字符串**
   *  （`'Commissioning.treeToggle(12)'`），直接拼进 onclick 属性。CSP 的 `script-src`
   *  去掉 `'unsafe-inline'` 后这类属性整体失效 ⇒ 改为属性 + 实参数组，
   *  由 `inline_events.js` 统一委托派发（`args` 会 JSON 序列化后写进 `data-args`）。 */
  function tri(folded, hasKids, act, args, title) {
    if (!hasKids) return '<span class="libtag-blank"></span>';
    return '<button class="libtag-tri" data-act="' + act + '" data-args="' +
      escA(JSON.stringify(args || [])) + '" title="' +
      (title || ((folded ? '展开' : '折叠') + '子级')) + '">' + (folded ? '▶' : '▼') + '</button>';
  }

  /** 分支/叶子圆点。title 由调用方给（各页文案不同：分支节点 / 分类节点 / 叶子标签…）。 */
  function dot(hasKids, title) {
    return '<span class="libtag-dot' + (hasKids ? '' : ' leaf') + '" title="' +
      (title || (hasKids ? '分支节点' : '叶子节点')) + '"></span>';
  }

  /** **不带 `title`** 的圆点（A 方案·第三批 2026-09-10）：供「原实现本就没有 title」的调用点使用，
   *  以保证收敛后**零行为变化**（不会凭空多出 hover 提示）。
   *  extraCls 追加到 class 末尾（如 'u-bgsl'）；⚠️ 注意 CSS 特异性 ——
   *  `.u-bgsl`(0,1,0) 会被 `.libtag-dot.leaf`(0,2,0) 压过，故与叶子态同用时以 leaf 为准（此时不该传 extraCls）。 */
  function dotBare(hasKids, extraCls) {
    return '<span class="libtag-dot' + (hasKids ? '' : ' leaf') +
      (extraCls ? ' ' + extraCls : '') + '"></span>';
  }

  window.Tree = {
    rowsOf: rowsOf, indentPx: indentPx, applyIndent: applyIndent, rowsInto: rowsInto,
    tri: tri, dot: dot, dotBare: dotBare
  };
})();
