/* 配色主题（浅色 / 深色）—— 2026-10-22
 * ============================================================================
 * 为什么单独一个文件、且必须在 `<head>` 里先行加载
 * ------------------------------------------------------------
 * 主题是「渲染前就必须定下来」的状态：等 body 末尾的脚本跑完再切，会先闪一帧浅色
 * （FOUC —— 深色用户每次刷新都闪一下白）。所以本文件挂在 `index.html` 的 `<head>`
 * 里、紧跟着 CSS 执行，只做两件事：读 localStorage → 写 `data-theme`。
 *
 * 真源分工（**本文件不写任何色值**）
 * ----------------------------------
 * · 颜色取值：`frontend/index.css` 的 `:root` 与 `[data-theme="dark"]`
 * · 选中态　：菜单项上的 `data-theme-opt`（值 = 主题名），本文件只切 `.on` / `aria-checked`
 * · 持久化　：localStorage `ssr_theme`（使用者 2026-10-22 定：先本地，不做后端偏好字段）
 *
 * 入口
 * ----
 * header `#userbox` 末尾的「配色 ▾」按钮（`data-act="Theme.toggleMenu"`）+ `#themePop` 菜单，
 * 菜单项写 `data-act="Theme.set" data-args="['dark']"`（由 `inline_events.js` 委托分发）。
 *
 * ⚠️ 浅色 = **移除** `data-theme` 属性，而不是设成 `"light"`：CSS 里只有 dark 块，
 *    少维护一种"属性值存在但等于默认"的状态。
 * ⚠️ 事件顺序：本文件的 document 监听器在 head 阶段注册，**早于** body 末尾的
 *    `inline_events.js` 委托层 ⇒ 点按钮时我们这层先跑，那时菜单还没开（`isOpen()` 为假），
 *    所以不会「开了立刻被自己关掉」。别把下面的守卫逻辑改成 `if (!e.target.closest(...))`
 *    之类的写法 —— 语义一样，但会在事件顺序变化时变脆。
 */
(function (global) {
  'use strict';

  let KEY = 'ssr_theme';
  let DARK = 'dark';
  let LIGHT = 'light';

  function _norm(t) { return t === DARK ? DARK : LIGHT; }

  /** 读偏好。隐私模式/禁用存储时 `localStorage` 会抛 ⇒ 回落浅色（本文件任何情况都不抛）。 */
  function _read() {
    try { return _norm(localStorage.getItem(KEY)); }
    catch (e) { return LIGHT; }
  }

  /** 写偏好。写不进去不影响本次生效（只是下次打开回到浅色）。 */
  function _write(t) {
    try { localStorage.setItem(KEY, t); } catch (e) { /* 忽略 */ }
  }

  /** 当前生效主题 —— **以 DOM 为准**（而不是以内存变量为准），这样多标签页/手改属性都不会错。 */
  function current() {
    return document.documentElement.getAttribute('data-theme') === DARK ? DARK : LIGHT;
  }

  /** 同步菜单选中态。菜单可能还没解析出来（head 阶段首调），此时直接返回。 */
  function _sync(t) {
    let pop = document.getElementById('themePop');
    if (!pop) return;
    let opts = pop.querySelectorAll('[data-theme-opt]');
    for (let i = 0; i < opts.length; i++) {
      let on = opts[i].getAttribute('data-theme-opt') === t;
      opts[i].classList.toggle('on', on);
      opts[i].setAttribute('aria-checked', on ? 'true' : 'false');
    }
  }

  /** 应用主题（纯展示，不落盘）—— 供首屏初始化复用。 */
  function apply(t) {
    t = _norm(t);
    if (t === DARK) document.documentElement.setAttribute('data-theme', DARK);
    else document.documentElement.removeAttribute('data-theme');
    _sync(t);
    return t;
  }

  /** 切换并持久化（菜单项点击走这里）。 */
  function set(t) {
    t = apply(t);
    _write(t);
    close();
    return t;
  }

  function toggle() { return set(current() === DARK ? LIGHT : DARK); }

  function isOpen() {
    let pop = document.getElementById('themePop');
    return !!pop && pop.classList.contains('show');
  }

  function open() {
    let pop = document.getElementById('themePop');
    let btn = document.getElementById('btn-theme');
    if (!pop) return;
    _sync(current());          // 打开时按当前主题重刷一次，防止别处改过属性
    pop.classList.add('show');
    if (btn) btn.setAttribute('aria-expanded', 'true');
  }

  function close() {
    let pop = document.getElementById('themePop');
    let btn = document.getElementById('btn-theme');
    if (pop) pop.classList.remove('show');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }

  function toggleMenu() { if (isOpen()) close(); else open(); }

  /* 点菜单外 / 按 Esc 关闭。按钮与菜单都在 `#themeMenu` 内 ⇒ 这两处交回 inline_events 分发。 */
  document.addEventListener('click', function (e) {
    let menu = document.getElementById('themeMenu');
    if (!menu || !isOpen()) return;
    if (menu.contains(e.target)) return;
    close();
  });
  document.addEventListener('keydown', function (e) {
    if ((e.key === 'Escape' || e.key === 'Esc') && isOpen()) close();
  });

  global.Theme = {
    set: set, get: current, toggle: toggle, toggleMenu: toggleMenu, close: close
  };

  /* ① 立刻应用（head 阶段执行 ⇒ 首帧就是对的主题，不闪） */
  apply(_read());
  /* ② 菜单在 body 里，DOM 就绪后再同步一次选中态 */
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { _sync(current()); });
  } else {
    _sync(current());
  }
})(window);
