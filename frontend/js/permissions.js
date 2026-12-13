// permissions.js —— 权限码字典加载 / 按钮可见性（阶段1 T01 抽取）
// 设计见 docs/system_design_frontend_modularization.md
// 依赖 auth.js（window.hasPerm）。权限码目录 _permCatalog 由内联「用户与权限」页 loadPermCatalog() 拉取并常驻。
(function (global) {
  'use strict';

  // 设计 API 契约：hasPermission(code) 等价于现有 hasPerm(code)
  function hasPermission(code){ return global.hasPerm ? global.hasPerm(code) : false; }

  // 依据 data-perm 属性批量控制按钮 / 入口显隐（新增能力，当前未强制接线；老代码仍走 applyUserBadge）。
  // 用法：<button data-perm="user:manage">管理</button>；调用 applyButtonVisibility() 统一刷新。
  function applyButtonVisibility(root){
    const scope = root || document;
    const els = scope.querySelectorAll("[data-perm]");
    els.forEach(el => {
      const code = el.getAttribute("data-perm");
      const ok = global.hasPerm ? global.hasPerm(code) : true;
      el.classList.toggle("hidden", !ok);
    });
  }

  // 暴露到 window
  global.hasPermission = hasPermission;
  global.applyButtonVisibility = applyButtonVisibility;
})(window);
