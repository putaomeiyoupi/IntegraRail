// pager.js —— 全站统一分页控件（2026-10-27）
//
// 目的：把「长清单」的分页从各页各写一套，收敛成一处。控件提供：
//   ① 首页 / 上一页 / 下一页 / 末页；② 每页条数可选（默认 20/50/100/200，可按列表记忆）；
//   ③ 「共 N 条 · 当前 a–b · 第 x/y 页」。
//
// 两种用法（同一个列表只用其中一种）：
//
//   A) 服务端分页 —— 数据量大时必须用；总数由后端 X-Total-Count 提供（见 http.js::apiPage）
//      let page = 1, ps = Pager.size("contract_supply", 50);
//      async function reload() {
//        const r = await apiPage("/supply-contracts", { limit: ps, offset: Pager.offset(page, ps) });
//        renderTable(r.rows);
//        Pager.render($("#list_pager"), {
//          page, pageSize: ps, total: r.total, storageKey: "contract_supply",
//          onChange: (v) => { page = v.page; ps = v.pageSize; reload(); },
//        });
//      }
//
//   B) 客户端分页 —— 数据已在内存（apiAll 拉全 / 本地筛选后）
//      const rows = Pager.slice(all, page, ps);       // 自动把越界页码夹回有效范围
//      Pager.render(el, { page, pageSize: ps, total: all.length, onChange: ... });
//
// ⚠️ 显隐策略（2026-10-27 调整）：**只有 total === 0 才隐藏**，非空列表恒定占位。
//    早期版本「一页装得下就隐藏」会在筛选把条数压到一页以内时让控件突然消失，
//    其下方内容整体上移（调试设备表尾两行说明就被顶过一次）⇒ 视觉跳变。
//    恒定占位后：单页时四个按钮置灰、仍显示「共 N 条 · 第 1/1 页」，位置与高度不变。
//
// ⚠️ 渲染容器必须**只装分页控件**：每次 render 会覆盖容器 innerHTML 并重新绑定事件。
//    如果把分页按钮拼进整页大字符串里，列表重绘会连按钮一起销毁（表现：点了没反应）。
// ⚠️ `onChange` 里请更新自己的 page/pageSize 状态再重新取数；控件本身不持有数据，只负责算页码。
(function (global) {
  "use strict";

  let SIZES = [20, 50, 100, 200];
  let LS_PREFIX = "ssr.pager.size.";

  function _int(v, d) {
    let n = parseInt(v, 10);
    return isFinite(n) ? n : d;
  }

  /** 总页数（至少 1，便于显示「第 1/1 页」） */
  function pages(total, pageSize) {
    let ps = Math.max(1, _int(pageSize, 50));
    return Math.max(1, Math.ceil(Math.max(0, _int(total, 0)) / ps));
  }

  /** 把页码夹到 [1, 总页数]，防止筛选后页码越界取到空页 */
  function clampPage(page, total, pageSize) {
    return Math.min(Math.max(1, _int(page, 1)), pages(total, pageSize));
  }

  /** 页码 → 后端 offset */
  function offset(page, pageSize) {
    let ps = Math.max(1, _int(pageSize, 50));
    return (Math.max(1, _int(page, 1)) - 1) * ps;
  }

  /** 客户端切片（页码自动夹取） */
  function slice(all, page, pageSize) {
    let list = Array.isArray(all) ? all : [];
    let ps = Math.max(1, _int(pageSize, 50));
    let p = clampPage(page, list.length, ps);
    let start = (p - 1) * ps;
    return list.slice(start, start + ps);
  }

  /** 读该列表上次选择的每页条数（无记录/隐私模式 → fallback） */
  function size(key, fallback) {
    let d = Math.max(1, _int(fallback, 50));
    if (!key) return d;
    try {
      let v = _int(global.localStorage.getItem(LS_PREFIX + key), 0);
      return v > 0 ? Math.min(v, 1000) : d;
    } catch (e) {
      return d;
    }
  }

  function setSize(key, n) {
    if (!key) return;
    let v = Math.min(Math.max(1, _int(n, 50)), 1000);
    try {
      global.localStorage.setItem(LS_PREFIX + key, String(v));
    } catch (e) {
      /* 隐私模式 / 存储被禁用：不记偏好即可 */
    }
  }

  /**
   * 渲染并绑定分页控件。
   * @param {Element|string} el 容器（`#id` 或 DOM）
   * @param {object} opts
   *   page       当前页（1 起）
   *   pageSize   每页条数
   *   total      总条数（服务端取自 X-Total-Count，客户端取数组长度）
   *   sizes      可选，默认 [20,50,100,200]
   *   storageKey 可选，传了就记忆「每页条数」（建议用列表名）
   *   always     可选，true = 空列表（total=0）也显示控件；默认空列表隐藏
   *   onChange   ({ page, pageSize, offset, limit }) => void
   */
  function render(el, opts) {
    if (typeof el === "string") el = global.document.querySelector(el);
    if (!el) return;
    let o = opts || {};
    let sizes = (Array.isArray(o.sizes) && o.sizes.length ? o.sizes : SIZES).slice();
    let ps = Math.max(1, _int(o.pageSize, o.storageKey ? size(o.storageKey, 50) : 50));
    if (sizes.indexOf(ps) < 0) {
      sizes.push(ps);
      sizes.sort(function (a, b) { return a - b; });
    }
    let total = Math.max(0, _int(o.total, 0));
    let p = clampPage(o.page, total, ps);
    let n = pages(total, ps);

    // 只有「一条数据都没有」才隐藏：非空列表恒定占位，避免筛选后分页条忽隐忽现造成排布跳变。
    // （`always:true` 用于空列表也要显示的场景，如固定版式的后台表格。）
    // 无数据且未要求常驻占位 ⇒ 原子清空（不经过 HTML 解析器，严格 CSP 下也安全）。
    if (total <= 0 && !o.always) {
      el.replaceChildren();
      return;
    }

    let from = total ? (p - 1) * ps + 1 : 0;
    let to = Math.min(total, p * ps);
    let dis = function (on) { return on ? " disabled" : ""; };

    el.innerHTML =
      '<div class="pager">' +
        '<span class="pager-info">共 <b>' + total + '</b> 条' +
          (total ? ' · 当前 ' + from + '–' + to : '') +
          ' · 第 <b>' + p + '</b>/' + n + ' 页</span>' +
        // 一体化控件（2026-10-27 改版）：四个跳转 + 每页条数**共用一个外框**，
        // 段间用分隔线而不是各自描边 —— 否则右侧像"一堆独立按钮 + 一个下拉"，
        // 与左侧表格按钮的视觉语言不一致（使用者原话：看起来得是一个控件）。
        '<div class="pager-ctl">' +
          '<button class="pager-btn" type="button" data-pg="first"' + dis(p <= 1) + '>&laquo; 首页</button>' +
          '<button class="pager-btn" type="button" data-pg="prev"' + dis(p <= 1) + '>&lsaquo; 上一页</button>' +
          '<button class="pager-btn" type="button" data-pg="next"' + dis(p >= n) + '>下一页 &rsaquo;</button>' +
          '<button class="pager-btn" type="button" data-pg="last"' + dis(p >= n) + '>末页 &raquo;</button>' +
          // ⚠️ 整段 `white-space:nowrap`：窄容器下"每页"曾被压成竖排两行（实测截图）。
          '<span class="pager-size-cell">每页' +
            '<select class="pager-size" name="page_size" data-pg="size" aria-label="每页条数">' +
              sizes.map(function (s) {
                return '<option value="' + s + '"' + (s === ps ? " selected" : "") + ">" + s + "</option>";
              }).join("") +
            "</select>条</span>" +
        "</div>" +
      "</div>";

    function emit(np, ns) {
      let nextPage = clampPage(np, total, ns);
      if (nextPage === p && ns === ps) return;
      if (typeof o.onChange !== "function") return;
      o.onChange({ page: nextPage, pageSize: ns, offset: offset(nextPage, ns), limit: ns });
    }

    Array.prototype.forEach.call(el.querySelectorAll("[data-pg]"), function (node) {
      let act = node.getAttribute("data-pg");
      if (act === "size") {
        node.addEventListener("change", function () {
          let ns = Math.max(1, _int(node.value, ps));
          if (o.storageKey) setSize(o.storageKey, ns);
          emit(1, ns); // 改每页条数一律回第 1 页，否则页码会指向不存在的区间
        });
        return;
      }
      node.addEventListener("click", function () {
        if (act === "first") emit(1, ps);
        else if (act === "prev") emit(p - 1, ps);
        else if (act === "next") emit(p + 1, ps);
        else if (act === "last") emit(n, ps);
      });
    });
  }

  global.Pager = {
    SIZES: SIZES,
    pages: pages,
    clampPage: clampPage,
    offset: offset,
    slice: slice,
    size: size,
    setSize: setSize,
    render: render,
  };
})(window);
