(function (global) {
  'use strict';
/** 看板统计（合同管理主界面顶部那 4 列卡）—— 门槛 `dashboard:view`（后端 `GET /dashboard`）。
 *
 *  ⚠️ 本函数**永不 reject**、也**永不静默**（R-0139 ②③，2026-09-26）：
 *     此前唯一的失败处理在 `app.js::showMain()` 的 `catch` 里 `console.warn` ⇒
 *     没权限的人看到的是**一块空白**，分不清"没有数据"和"没权限"（正是 R-0137 那族"静默"）。
 *     ⇒ 现在两种失败都在 `#dashboard` 里**写出可见状态**：403 说清是权限问题，其它说加载失败。
 *  ⚠️ 判据用 `e.status`（`http.js::api` 2026-09-26 起把状态码挂到错误上），**不靠文案匹配**。 */
async function loadDashboard(){
  const box = $("#dashboard");
  if(!box) return;
  try{
    const d=await api("/dashboard");
    const c=d.counts,a=d.amounts;
    // P4e：补齐后端**已经返回但没画**的 4 张卡（客户/供应商/物资/毛利）。
    // 之前只画 4 计数 + 4 金额 ⇒ `/dashboard` 里这 4 个键长期无人消费，
    // 用户看到的「统计」其实是残缺的（且没人能从界面发现）。
    const cards=[
      {l:"供货合同",n:c.supply_contracts},{l:"采购合同",n:c.purchase_contracts},
      {l:"客户",n:c.customers},{l:"供应商",n:c.suppliers},
      {l:"物资",n:c.materials},
      // v6：供需未匹配卡下线（匹配在下单/到货联动时解决；手工采购单是合法形态）
      {l:"资金匹配",n:c.payment_matches},
      {l:"供货合同总额",n:"¥"+fmt(a.supply_contract_total),m:1},
      {l:"采购合同总额",n:"¥"+fmt(a.purchase_contract_total),m:1},
      {l:"毛利（供货−采购）",n:"¥"+fmt(a.gross_margin),m:1},
      {l:"累计收款",n:"¥"+fmt(a.collections_total),m:1},
      {l:"累计付款",n:"¥"+fmt(a.payments_total),m:1},
    ];
    box.innerHTML=cards.map(x=>`<div class="stat ${x.m?"money":""}"><div class="n">${x.n}</div><div class="l">${x.l}</div></div>`).join("");
    // 2026-12-28（走查 M-20 拍板）：口径说明 —— 不含草稿、含已关闭；总额=明细含税合计；毛利含税；主数据按已挂合同去重
    let _dn=document.getElementById("dash_caliber");
    if(!_dn){ _dn=document.createElement("div"); _dn.id="dash_caliber"; _dn.className="muted u-fs12 u-mt6";
      box.insertAdjacentElement("afterend", _dn); }
    _dn.textContent="口径：合同数与金额不含草稿、含已关闭；合同总额＝明细含税合计；毛利＝供货含税−采购含税；客户/供应商/物资按「已挂合同」关联去重（未挂合同的主数据不计数）。";
  }catch(e){
    box.innerHTML = (e && e.status === 403)
      ? `<div class="muted u-p12">你没有「查看看板/统计」的权限，因此这里不显示统计数据。`
        + `如需查看，请联系管理员为你的账号开通。</div>`
      : `<div class="err u-p12">统计数据加载失败：${esc((e && e.message) || e)}</div>`;
  }
}

// 统一收口：关闭全部列筛选浮层（供货 colFilterPop / 采购 colFilterPopPur / 物资库 matColFilterPop）。
// 用于切换页面或打开其它弹窗时，避免遗留的筛选浮层悬在其它视图之上。

  global.Kanban = {
    loadDashboard
  };
})(window);
