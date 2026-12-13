/* 内联事件的外置委托层（`R-0043`，2026-09-23）
 * ============================================================================
 * 为什么需要它
 * ------------
 * CSP 的 `script-src` 一旦去掉 `'unsafe-inline'`，**所有** `onclick="…"` 类内联事件
 * 立即失效（规范上 nonce/hash 对 inline event handlers **无效**，见 W3C CSP3 §6.7.3.3）
 * —— 表现就是「/ui 整页点不动」。所以必须把事件从 HTML 属性里搬出来。
 *
 * 为什么是**委托**而不是逐个 `addEventListener`
 * --------------------------------------------
 * 本项目是零构建 SPA，几乎全部界面由 `el.innerHTML = \`…\`` 重渲染。逐个绑定意味着
 * **每个渲染入口都要记得重绑**，漏一处就是静默失效（点了没反应、也不报错）。
 * 委托只在 document 上挂固定几个监听器，重渲染天然免疫。
 *
 * 用法（由 codemod 从 `onclick="App.save(1)"` 机械生成）
 * ----------------------------------------------------
 *     <button data-act="App.save" data-args="[1]">保存</button>
 *     <select data-ev="change" data-act="Users.setSubTab"
 *             data-args="['accounts']">
 *     <input  data-ev="input"  data-act="M.f" data-args="['$value']">
 *
 *   · `data-act`  必填。点分路径，自 `window` 起解析（如 `App.save` / `Users.x`）；
 *                 也允许裸函数名（如 `doLogout` ⇒ `window.doLogout`）。
 *   · `data-ev`   可选，事件名；**缺省 = `click`**。取值须在下方 SUPPORTED 内。
 *   · `data-args` 可选，**JSON 数组**（单个值会被包成单元素数组）。
 *                 元素若为下列**字符串令牌**，则在运行时替换成实时值：
 *                   `"$el"`      → 触发元素本身（原 `this`）
 *                   `"$value"`   → 元素的 value（原 `this.value`）
 *                   `"$checked"` → 元素的 checked（原 `this.checked`）
 *                   `"$id"`      → 元素的 id
 *                   `"$event"`   → 事件对象
 *                   `"$attr:xxx"`→ 元素的 xxx 属性
 *                   `"$qs:#sel"` → `document.querySelector('#sel')`（DOM 元素实参 ——
 *                                  JSON 无法序列化 DOM，只能这样传；原写法是调用方直接
 *                                  内联 `document.getElementById('cs_main')`）
 *   · `data-stop` 可选；存在则调用后执行 `event.stopPropagation()`。
 *
 * 行为契约
 * --------
 * 1. **找不到目标就喊出来**：`data-act` 解析不到函数时 `console.error` 一条含元素与
 *    路径的明细（**绝不静默**）—— 迁移期最容易出的错就是「属性名拼错」，静默会让它
 *    变成"点了没反应"的幽灵 bug。
 * 2. **`false` ⇒ `preventDefault()`**：与原内联属性语义一致（`onclick="return false"`）。
 * 3. **参数 JSON 解析失败也喊出来**，且**不调用**目标（避免拿半截参数去改数据）。
 * 4. 令牌只在**字符串全等**时替换（`"$el"` 是令牌；`"$elx"` 不是）⇒ 普通字符串参数
 *    不会意外被当成令牌。
 */
(function (global) {
  'use strict';

  /** 支持的事件名：委托监听的目标。`error`/`load` 不冒泡 ⇒ 用捕获相位。 */
  let BUBBLING = ['click', 'change', 'input', 'submit', 'reset', 'keydown', 'keyup',
                  'keypress', 'focusin', 'focusout', 'mouseover', 'mouseout',
                  'mousedown', 'mouseup', 'contextmenu', 'scroll', 'paste'];
  let CAPTURE = ['error', 'load'];

  let TOKEN_ATTR_PREFIX = '$attr:';
  let TOKEN_QS_PREFIX = '$qs:';

  function _report(msg, detail) {
    // ⚠️ 关键字段**拼进消息本身**（而不是只放进第二个参数）：控制台里一眼可见、可直接 Ctrl+F，
    //    不必展开对象。排障时「点了没反应」要能立刻看到是哪个 data-act 没解析到。
    let extra = '';
    if (detail) {
      if (detail.act) extra += ' | data-act=' + detail.act;
      if (detail.event) extra += ' | event=' + detail.event;
      if (detail.sqlstate) extra += ' | sqlstate=' + detail.sqlstate;
      if (detail.args) extra += ' | data-args=' + detail.args;
    }
    try {
      console.error('[inline-events] ' + msg + extra, detail);
    } catch (e) { /* console 不可用也要继续 */ }
  }

  /** 自 `window` 起按点分路径取值；任一层缺失返回 `undefined`（不抛）。
   *
   * 两处特判（都是**原内联属性里真实出现过**的写法）：
   *   · 前导 `window.` ⇒ 去掉（`window.print` 里 `window` 就是全局对象本身）；
   *   · 前导 `this.`   ⇒ 不在全局找，改由调用方在**元素上**取方法（见 _fire）。
   */
  function resolve(path) {
    if (!path) return undefined;
    let p = String(path);
    if (p.indexOf('window.') === 0) p = p.slice(7);
    if (p.indexOf('this.') === 0) return undefined;   // 由 _fire 走元素方法
    let cur = global, parts = p.split('.');
    for (let i = 0; i < parts.length; i++) {
      if (cur == null) return undefined;
      cur = cur[parts[i]];
    }
    return cur;
  }

  /** 把 `data-args` 的 JSON 文本解析成实参数组，并替换令牌。 */
  function readArgs(el, event) {
    let raw = el.getAttribute('data-args');
    if (raw == null || raw === '') return [];
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (e) {
      _report('data-args 不是合法 JSON，本次不执行（避免用半截参数改数据）',
              { act: el.getAttribute('data-act'), args: raw, element: el });
      return null;
    }
    if (!Array.isArray(parsed)) parsed = [parsed];
    return parsed.map(function (a) {
      if (typeof a !== 'string') return a;
      if (a === '$el') return el;
      if (a === '$value') return el.value;
      if (a === '$checked') return el.checked;
      if (a === '$id') return el.id;
      if (a === '$event') return event;
      if (a.indexOf(TOKEN_QS_PREFIX) === 0) {
        // DOM 元素实参：JSON 无法序列化 DOM，故用选择器令牌传（原写法是调用方内联
        // `document.getElementById('cs_main')` 这类表达式）。
        try {
          return document.querySelector(a.slice(TOKEN_QS_PREFIX.length));
        } catch (e) {
          _report('$qs: 选择器非法', { act: el.getAttribute('data-act'), args: a });
          return null;
        }
      }
      if (a.indexOf(TOKEN_ATTR_PREFIX) === 0) return el.getAttribute(a.slice(TOKEN_ATTR_PREFIX.length));
      return a;
    });
  }

  /** 在元素上派发一次 `data-act` 调用；返回 `false` 表示「停止继续向上」。 */
  function _fire(el, act, event) {
    let fn;
    if (act.indexOf('this.') === 0) {
      // `this.select()` 这类：`this` 是元素本身（原内联语义），方法直接取在元素上。
      let m = act.slice(5);
      if (typeof el[m] === 'function') fn = el[m].bind(el);
    } else {
      fn = resolve(act);
    }
    if (typeof fn !== 'function') {
      _report('data-act 指向的目标不存在（属性名拼错？模块没加载？）',
              { act: act, event: event.type, element: el });
      return true;
    }
    let args = readArgs(el, event);
    if (args === null) return true;
    let ret;
    try {
      ret = fn.apply(null, args);
    } catch (e) {
      _report('data-act 目标执行抛错', { act: act, element: el, error: e });
      throw e;
    }
    // 🔴 审计 P4-3（2026-10-03 修复）：本函数原先**不 await** 也不看返回值 ⇒
    //   `data-act` 指向的处理器只要是 **async**，其内部任何 `await api(...)` 的失败
    //   （403 / 500 / 网络断）都会变成 **unhandledrejection**：
    //     · 上面的 try/catch **抓不到**（它只抓同步抛错，async 失败在微任务里）；
    //     · `_report` 也不会被调用 ⇒ **控制台无痕迹、界面无提示**（点击像"没反应"）。
    //   实测：全仓 41 处 `await api(...)` 不在自己 try/catch 里（审计原估 6 处，
    //   实为 41 处）—— **逐个包 try/catch 不可行**（改动面大、且漏一个就漏一个）。
    //   ⇒ 根治放在**唯一的派发点**：把返回的 thenable 接上，成功/失败都落到可见通道。
    //   ⚠️ 失败一律走 `_report` + `toast`（若可用）⇒ 用户至少看到提示，不会"点了没反应"。
    //   ⚠️ **不 rethrow**：派发器在冒泡链里逐层调用，抛出会中断后续层派发
    //     （而这正是内联事件时代的既有行为：多个 handler 都会跑）。
    if (ret && typeof ret.then === 'function') {
      ret.then(null, function (e) {
        _report('data-act 目标(async)执行失败', { act: act, element: el, error: e });
        try {
          if (typeof global.toast === 'function') {
            global.toast('操作失败：' + ((e && e.message) || e));
          }
        } catch (t) { /* toast 不可用也要继续 */ }
      });
    }
    if (ret === false) event.preventDefault();
    return !el.hasAttribute('data-stop');
  }

  /** 事件入口：自 `event.target` 向上逐层找 `[data-act]`，**只派发事件类型相符的那些**。
   *
   * ⚠️ 为什么不能"遇到第一个 `[data-act]` 就 return"：嵌套结构（表格行 `data-ev="click"`
   *    里套着 `select data-ev="change"`）下，点 select 时会先撞上内层元素 —— 若就此返回，
   *    行的 click 处理器**永远不会触发**，而旧的内联属性是随冒泡两层都会触发的（行为回归）。
   *    故这里保持「自内向外、逐层派发」的旧语义；`data-stop` 用于显式中断向上。
   */
  function dispatch(event) {
    let type = event.type;
    let el = event.target;
    let chain = [];
    while (el && el !== document) {
      if (el.getAttribute) {
        let act = el.getAttribute('data-act');
        // 只收「事件类型相符的 data-act」与「仅有 data-stop 的元素」（后者也要能中断冒泡）
        if (act) {
          if ((el.getAttribute('data-ev') || 'click') === type) chain.push({ el: el, act: act });
        } else if (el.hasAttribute('data-stop')) {
          chain.push({ el: el, act: null });
        }
      }
      el = el.parentNode;
    }
    for (let i = 0; i < chain.length; i++) {          // 自内向外
      let item = chain[i];
      if (item.act) _fire(item.el, item.act, event);
      // ⚠️ include: 'data-stop' 与 'data-act' 同处一个元素时也要能中断 ——
      //    不能靠 _fire 的返回值来 break（那样根本走不到这里，冒烟测试实测踩过）。
      if (item.el.hasAttribute('data-stop')) { event.stopPropagation(); break; }
    }
  }

  function install() {
    BUBBLING.forEach(function (t) { document.addEventListener(t, dispatch, false); });
    CAPTURE.forEach(function (t) { document.addEventListener(t, dispatch, true); });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', install);
  } else {
    install();
  }

  global.InlineEvents = { install: install, dispatch: dispatch, resolve: resolve };
})(window);
