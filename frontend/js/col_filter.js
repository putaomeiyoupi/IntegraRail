(function (global) {
  'use strict';
/* ---------- 列筛选浮层（共享实现，审计 §6.2 → 批次 G2，2026-09-11） ----------
 *
 * 「物资明细 / 采购明细 / 物资库」三处此前各写一份 ~65 行的列筛选浮层：
 * 函数名、DOM id、状态变量名按页面加前缀，其余**逐行对称**。本模块收敛为一份实现，
 * 差异（命名空间 / DOM id / 列定义 / 行取值 / 渲染回调）全部走 `scaffold(cfg)` 注入。
 *
 * ⚠️ 两条硬约束（改本文件前必读）：
 *   1. `cfg.filters` / `cfg.vals` 是**调用方持有的对象**，本模块**只就地增删、绝不重新赋值**
 *      —— 调用方在「行渲染」与「chips 渲染」两处仍直接读同一对象（如 `_siFilters`），
 *      一旦在这里重新赋值，那两处就会读到旧对象（筛选静默失效）。
 *   2. 产出 HTML **逐字保留** 原模板（含标签间的换行与缩进），供「逐字等价」回归比对。
 *      唯一例外：物资库原为单行写法，与另两处多行写法**渲染等价但字节不同**（见 `.miora` 之外的说明：
 *      CHANGELOG「批次 G2」的等价判据 = 标签结构逐字相同 + 标签间空白归一后相等）。
 *
 * ⚠️ `numericSort`：物资明细 / 采购明细原实现按 `col.ty==='num'` 做数值排序，
 *    **物资库原实现没有这个分支**。当前物资库所有列都是 `ty:'text'`，两者行为恰好一致，
 *    但本模块仍以配置显式区分（`false` 表示「保持物资库原行为」），不顺手替它打开。
 */

  /**
   * @param {object} cfg
   *   ns          命名空间名（生成 inline onclick 用），如 'ContractSupply'
   *   ids         { pop, search, list } 三个 DOM id
   *   cols        () => 列定义数组（[{k, t, ty}]）
   *   rows        () => 当前数据行数组
   *   rowFields   (row) => 该行的「列值字典」（物资库传恒等函数）
   *   filters     调用方持有的「列 → Set(选中值)」对象（就地增删）
   *   vals        调用方持有的「值 → 计数」对象（就地增删）
   *   render      () => void，筛选变化后的重渲染（含行表 + chips）
   *   toggle / clearOne / refresh / all  暴露到 ns 上的四个函数名
   *   numericSort 是否按 col.ty==='num' 做数值排序
   */
  function scaffold(cfg) {
    const ids = cfg.ids, filters = cfg.filters, vals = cfg.vals;
    let key = null;  // 当前打开的筛选列（原 _colFltKey / _purFltKey / _matFltKey）

    function _searchQ() {
      const el = $("#" + ids.search);
      return (el ? (el.value || '') : '').toLowerCase();
    }

    function listHtml(k) {
      const col = cfg.cols().find(c => c.k === k);
      // ⚠️ 未筛选（`filters[k]` 不存在）= **不过滤 = 全部通过** ⇒ 复选框必须**全勾**。
      //    修复前这里是 `new Set()` ⇒ UI 显示「一个都没选」、实际却是「全都要」，
      //    与真实语义**相反**（2026-10-25：与「默认值不显示」同源的一类不一致）。
      //    ⚠️ 空 Set（用户点了「全不选」）才是「没有值通过」⇒ 两者必须能区分：
      //    前者 = 不限，后者 = 空表。由 `toggle` / `all` 维持这个不变量。
      const sel = filters[k] || new Set(Object.keys(vals));
      const q = _searchQ();
      const ordered = Object.keys(vals).filter(v => v.toLowerCase().includes(q)).sort((a, b) => {
        if (cfg.numericSort && col.ty === 'num') { return (parseFloat(a) || 0) - (parseFloat(b) || 0); }
        return a.localeCompare(b, 'zh');
      });
      if (!ordered.length) return `<div class="muted u-py6" >无匹配值</div>`;
      return ordered.map(v => `<label class="d-flex u-row-center u-fw400 u-py3 u-gap6">
    <input class="u-wauto u-m0 u-fx0a" type="checkbox" ${sel.has(v) ? 'checked' : ''} data-act="${cfg.ns}.${cfg.toggle}" data-ev="change" data-args="${escA(JSON.stringify([('' + (k)), '$value', '$checked']))}" value="${esc(v)}">
    <span class="u-ellip cf-val">${v === '' ? '（空）' : esc(v)}</span>
    <span class="muted u-fx0a" >(${vals[v]})</span></label>`).join('');
    }

    // 🔴 定位锚点：必须用**触发按钮**元素，不能用 `ev.currentTarget`。
    //   事件经 `inline_events.js` 在 **document 上委托**派发（`_fire` 里 `fn.apply(null, args)`），
    //   那一刻 `ev.currentTarget === document`，`document.getBoundingClientRect()` 得到
    //   all-zero ⇒ 浮层被定位到 (0,0) 附近的文档角上（多在视口外）⇒ 表现为「点了没反应」。
    //   调用方一律以 `['$event','$el',列键]` 传参，`btn` 即该 ▾ 按钮。
    function open(ev, btn, k) {
      ev.stopPropagation();
      // 「再点同一个 ▾」= 收起（2026-10-25）：此前是重新渲染一遍 ⇒ 用户没有关闭手段
      //（点外部关闭已被此前的产品决策去掉，只能点「清除」或切页面，详见下方被注释的历史实现）。
      const _p0 = document.getElementById(ids.pop);
      if (key === k && _p0 && _p0.style.display === 'block') { close(); return; }
      key = k;
      Object.keys(vals).forEach(x => delete vals[x]);
      cfg.rows().forEach(i => {
        const f = cfg.rowFields(i);
        let v = f[k];
        v = (v == null ? '' : String(v));
        vals[v] = (vals[v] || 0) + 1;
      });
      const col = cfg.cols().find(c => c.k === k);
      const pop = _popEl(btn);
      pop.innerHTML = `<div class="cf-pop">
    <div class="d-flex u-row-between u-mb6var" >
      <b>筛选：${col.t}</b>
      <button class="ghost sm" data-act="${cfg.ns}.${cfg.clearOne}" data-args="${escA(JSON.stringify([('' + (k))]))}">清除</button></div>
    <input id="${ids.search}" placeholder="搜索值…" class="w100 u-mb6"  data-act="${cfg.ns}.${cfg.refresh}" data-ev="input" data-args="${escA(JSON.stringify([('' + (k))]))}">
    <div id="${ids.list}" class="u-scroll u-mxh230" >${listHtml(k)}</div>
    <div class="u-mt8 u-row u-df" >
      <button class="ghost sm" title="全部通过（= 不限，等价于「清除」）" data-act="${cfg.ns}.${cfg.all}" data-args="${escA(JSON.stringify([('' + (k)), true]))}">全选</button>
      <button class="ghost sm" title="一个都不选 ⇒ 该列没有任何值通过，表格为空" data-act="${cfg.ns}.${cfg.all}" data-args="${escA(JSON.stringify([('' + (k)), false]))}">全不选</button>
    </div></div>`;
      const rect = (btn || {}).getBoundingClientRect
        ? btn.getBoundingClientRect()
        : { left: 8, bottom: 8, top: 8 };
      pop.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 256)) + 'px';
      pop.style.display = 'block';
      // ⚠️ 必须先 `display:block` 再量 `offsetHeight`（隐藏时恒为 0），同一帧内写回 top，
      //    浏览器不会绘出中间态 ⇒ 不会有可见闪烁。
      // 🔴 下方放不下就**向上弹**（2026-10-25）：此前只限了左边界，表格靠近页面底部时
      //    浮层（约 300px 高）会整个掉出视口，用户点了 ▾ 却什么也看不到。
      const ph = pop.offsetHeight;
      let top = rect.bottom + 6;
      if (top + ph > window.innerHeight - 8) {
        top = Math.max(8, (rect.top || 8) - ph - 6);
      }
      pop.style.top = top + 'px';
      _bindAutoClose();
    }

    function refresh(k) { const el = $("#" + ids.list); if (el) el.innerHTML = listHtml(k); }

    function toggle(k, val, on) {
      // ⚠️ 未筛选 = 全部通过 ⇒ **必须先物化成全量集合再增删**。
      //    否则「取消一个」会把 `undefined` 直接变成只含 1 个元素（不是"全部减一"）的集合 ⇒
      //    勾一个反而把其余值全排除了（本函数 2026-10-25 引入"未筛选=全勾"后必须同步改这里）。
      if (!filters[k]) filters[k] = new Set(Object.keys(vals));
      if (on) filters[k].add(val); else filters[k].delete(val);
      cfg.render();
    }

    /** 「全选」= **不限**（等价于「清除」，两者都回到 `undefined`）；
     *  「全不选」= **空集**（真的没有值通过 ⇒ 空表）。
     *  ⚠️ 修复前两者都写成 `delete filters[k]` ⇒ 两个按钮一个行为，
     *  文案却暗示不同结果（2026-10-25 修）。 */
    function all(k, on) {
      if (on) { delete filters[k]; }
      else { filters[k] = new Set(); }
      refresh(k);
      cfg.render();
    }

    function clearOne(k) {
      delete filters[k];
      close();
      cfg.render();
    }

    function clearAll() {
      Object.keys(filters).forEach(x => delete filters[x]);
      close();
      cfg.render();
    }

    /** 自动关闭（2026-10-25）：**滚动 / 窗口尺寸变化**时关掉浮层。
     *
     *  为什么必须做：`.pop` 是 `position:fixed`（index.css:508），`open()` 时按触发按钮
     *  算一次 `left/top` 就固定住了 —— 页面一滚，表头走了、浮层留在原地 ⇒
     *  看起来"浮层飘在无关内容上"，也分不清它在筛哪一列。
     *
     *  ⚠️ 用 `capture: true` 绑 `scroll`：**scroll 不冒泡**，只有捕获阶段能收到
     *  **任意元素**的滚动（本项目页面滚动未必发生在 window 上）。
     *  ⚠️ 浮层**自己**的候选列表滚动不能关（用户正在里面翻值）⇒ 判 `pop.contains(target)`。
     *  ⚠️ 只绑一次：三个实例各绑一个，`key === null` 时直接返回（无浮层时零开销）。
     */
    function _bindAutoClose() {
      if (cfg.__autoCloseBound) return;
      cfg.__autoCloseBound = true;
      document.addEventListener("scroll", (e) => {
        if (key === null) return;
        const pop = document.getElementById(ids.pop);
        const t = e.target;
        if (pop && t && t.nodeType === 1 && pop.contains(t)) return;
        close();
      }, true);
      window.addEventListener("resize", () => { if (key !== null) close(); });
      // ESC 收起（2026-10-25）：点外部关闭被产品决策去掉后，键盘成了唯一"取消"手段。
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && key !== null) close();
      });
    }

    /** 取（必要时**重建**）浮层节点，并把它**挂进触发按钮所在的面板**（宿主见 `_hostOf`）。
     *
     *  🔴 2026-12-11 修：宿主**不能再硬编码 `#panel`**。物资库在 2026-12-02（R-0291 P1-B）
     *     拆成独立视图 `#materialView > #materialPanel`，此时合同主面板 `#mainView > #panel`
     *     带 `.hidden`（`display:none`）⇒ 浮层被 append 进不可见祖先 ⇒ 渲染 0×0 ⇒
     *     表现为「点了表头 ▾ 完全没反应」（UI 摸排实测，属回归）。同一份实现在合同明细里正常，
     *     只因那时 `#mainView` 可见 —— 故障只在物资库出现。
     *
     *  🔴 为什么必须挂进面板而不是 body 直属（2026-10-25，用户追问「6 个收口点会不会变成 7 个 8 个」）：
     *  浮层原本是 `index.html` 里 **body 直属**的静态节点 ⇒ 面板重建（换合同 / 返回列表 /
     *  切 tab）时它**不会消失**，只能靠在每个入口手工调 `closeAllColFilterPops()`
     *  —— **枚举式**做法，入口一多必然漏（已经漏过两轮）。
     *  挂进面板后，「**面板重建 ⇒ 浮层随之被销毁**」成为**结构性保证**，
     *  不再依赖任何调用点；新增页面/入口无需记得收口。
     *
     *  ⚠️ 表格**局部**重绘（`#supItemsHead` / `#supItemsBody` / `#matHead` / `#matBody` 等）
     *  不会碰到它 —— 那正是「勾一个筛选值」时浮层必须保持打开的场景。
     *  ⚠️ 定位仍是 `position:fixed`（`.pop`）：两块面板上都没有任何 `transform`/`filter`/
     *  `perspective`，不会成为 fixed 的包含块 ⇒ 现有坐标计算完全不变。
     *  ⚠️ 浮层若还挂在**旧宿主**上（如从合同视图遗留），`open()` 会把它搬到当前宿主。
     *  ⚠️ 被 `innerHTML` 销毁后下次 `open()` 会自动重建 —— 所以**不能**再假设
     *  `index.html` 里那个静态节点永远在。
     */
    /** 浮层宿主：优先取**触发按钮所在面板**（`#materialPanel` / `#panel`）；
     *  `btn` 缺失或无 `closest`（旧调用点、沙箱探针）时退回 `#panel`，行为与修复前一致。 */
    function _hostOf(btn) {
      const byBtn = (btn && typeof btn.closest === "function")
        ? btn.closest("#materialPanel, #panel")
        : null;
      return byBtn || document.getElementById("panel");
    }

    function _popEl(btn) {
      let p = document.getElementById(ids.pop);
      const host = _hostOf(btn);
      if (!p) {
        p = document.createElement("div");
        p.id = ids.pop;
        p.className = "pop";
      }
      if (host && p.parentElement !== host) host.appendChild(p);
      return p;
    }

    function close() { const p = document.getElementById(ids.pop); if (p) p.style.display = 'none'; key = null; }

    return { open, refresh, toggle, all, clearOne, clearAll, close, listHtml };
  }

  global.ColFilter = { scaffold };
})(window);
