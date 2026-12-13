/* 浏览器基线守卫（2026-11-21）
 * ============================================================================
 * 为什么需要它
 * ------------
 * 本项目是零构建、无转译、无 polyfill 的单页应用 —— 写进源码的 API 必须被浏览器**原生支持**，
 * 低版本不会优雅降级，而是在某次点击后抛 TypeError、页面停在半渲染状态，且**没有任何提示**。
 * 基线真源 = `docs/BROWSER_BASELINE.md`（Chromium ≥ 110 / Firefox ≥ 121 / Safari ≥ 16.0）。
 *
 * 🔴 为什么这个文件刻意写成 ES5（var / function / 字符串拼接 / 无箭头函数）
 * --------------------------------------------------------------------
 * 它是全站**唯一**必须能在「跑不动其它任何模块」的浏览器上执行的文件：
 *   · 360 / QQ / 搜狗「兼容模式」= IE 内核；
 *   · 「极速模式」内置的 Chromium 可能落后主流数年（且 UA 版本号常被伪装）。
 * 而 IE11 遇到 `const` / `=>` / 模板字符串是**语法错误** ⇒ 整个文件不执行 ⇒ 守卫静默失效，
 * 用户只看到白屏。所以本文件的语法级别**不能升级**，改它时别顺手"现代化"。
 *
 * 只做提示、不阻断（用户可能只是要切一下浏览器模式，直接挡住反而更难自救）。
 * ============================================================================ */
(function () {
  "use strict";

  // 只探测**代码里真的在用**的能力；不要求 Object.groupBy（基线明确禁用）。
  var CHECKS = [
    ["Array.prototype.toSorted", function () {
      return typeof Array.prototype.toSorted === "function";
    }],
    ["AbortSignal.timeout", function () {
      return typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function";
    }],
    ["Element.replaceChildren", function () {
      return typeof Element !== "undefined" && typeof Element.prototype.replaceChildren === "function";
    }],
    ["structuredClone", function () {
      return typeof structuredClone === "function";
    }],
    ["dialog.showModal", function () {
      var d = document.createElement("dialog");
      return !!d && typeof d.showModal === "function";
    }]
  ];

  function missing() {
    var out = [];
    for (var i = 0; i < CHECKS.length; i++) {
      try {
        if (!CHECKS[i][1]()) out.push(CHECKS[i][0]);
      } catch (e) {
        out.push(CHECKS[i][0]);   // 探测本身抛错（如 Element 未定义）= 不支持
      }
    }
    return out;
  }

  function render(names) {
    if (!document.body || document.getElementById("browserGuard")) return;
    var bar = document.createElement("div");
    bar.id = "browserGuard";
    bar.className = "browser-guard";
    bar.setAttribute("role", "alert");
    bar.appendChild(document.createTextNode(
      "当前浏览器版本过低，部分功能将无法使用（缺少：" + names.join("、") + "）。" +
      "请升级到 Chrome / Edge 110+、Firefox 121+ 或 Safari 16+。"
    ));
    document.body.appendChild(bar);
  }

  function run() {
    var names = missing();
    if (names.length) render(names);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", run);
  } else {
    run();
  }
})();
