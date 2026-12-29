(function (global) {
  'use strict';
/* 打印模板画布色板（2026-09-07 收编）。canvas API 不支持 CSS 变量，
   故留 hex；与 frontend/index.css :root 变量值保持一一对应。 */
const PCOLOR = {
  panel:    "#fff",        // --panel
  ink2:     "#334155",     // --ink-2
  muted2:   "#94a3b8",     // --muted-2
  muted3:   "#475569",     // --ink-3
  surface2: "#f1f5f9",     // --surface-2
  muted:    "#64748b"      // 灰文字（canvas 不支持 var，与 --muted-4 同值）
};
// `closePrintModal` 的实现在 **common.js**（首屏常驻）—— 2026-12-10 从本文件迁走：
// 资产台账不加载 print.js 却也用 `#printModal`，关闭逻辑留在这里就等于「浮层关不掉」。
// 这里只保留一个委托，避免本文件内 10+ 处裸调用 `closePrintModal()` 改签名。
const closePrintModal = global.closePrintModal || function () {
  const m = $("#printModal");
  if (m) m.classList.remove("show");
};

async function printSupplyOrder(sid){
  // 从缓存的下单列表中按 id 取出本条完整记录
  const orders = window._supplyOrders || [];
  const s = orders.find(o => o.id === sid);
  if(!s){ toast("未找到该下单记录"); return; }
  const c = window._supplyContract || {};
  const im = window._supplyItemMap || {};
  const it = im[s.item_id] || {};
  // 二维码（同源端点，需登录；up() 附加 ?token= 兼容 <img> 不带 Authorization 头）
  const qr = up("/api/qr/order/" + encodeURIComponent(s.shipment_no));
  // ⚠️ 这两行的样式串已改为类（`R-0043`）：`.pri-th` / `.pri-td` 定义在 `frontend/index.css`。
  //    样式串拼进属性时，CSP 的 `style-src` 与门禁 C4 都按内联样式算 —— 且机械脚本扫不到（不是标签）。
  const row = (label,val) => `<tr><th class="pri-th">${label}</th><td class="pri-td">${val}</td></tr>`;
  const html = `
    <div class="d-flex u-jcsb u-aifs lb-meta-edit">
      <div>
        <h2 >供货下单单</h2>
        <div class="u-cink3 u-fs13">合同号：${esc(c.contract_no||'')}</div>
      </div>
      <img class="u-w120 u-h120 u-b2" src="${qr}" alt="二维码" />
    </div>
    <table class="w100 u-bcol u-mt8"><tbody>
      ${row("单号", esc(s.shipment_no))}
      ${row("合同号", esc(c.contract_no||''))}
      ${row("客户/甲方", esc(c.customer_name||''))}
      ${row("物资编码", esc(s.material_code||''))}
      ${row("设备名称", esc(it.name||''))}
      ${row("品牌", esc(it.material_brand||''))}
      ${row("规格", esc(it.spec||''))}
      ${row("数量", fmt(s.qty))}
      ${row("下单日期", esc(s.shipment_date))}
      ${row("预计到货日期", esc(s.expected_date||'—'))}
      ${row("收货方", esc(s.receiver||''))}
      ${row("备注", esc(s.remark||''))}
      ${row("下单账号", esc(s.creator||''))}
      ${row("下单时间", esc(global.fmtDt(s.created_at)))}
    </tbody></table>`;
  $("#printArea").innerHTML = html;
  $("#printModal").classList.add("show");
}

async function printTransfer(tid){
  const list=window._supplyTransfers||[];
  const t=list.find(x=>x.id===tid);
  if(!t){ toast("未找到该移交记录"); return; }
  const c=window._supplyContract||{}; const im=window._supplyItemMap||{};
  const it=im[t.item_id]||{};
  const qr=up("/api/qr/transfer/"+encodeURIComponent(t.transfer_no));
  const row=(label,val)=>`<tr><th class="pri-th">${label}</th><td class="pri-td">${val}</td></tr>`;
  const serialArr=(t.serial_numbers||"").split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const serialHtml = serialArr.length ? '<div class="d-flex u-tags-wrap u-gap4-18" >'+serialArr.map(s=>'<span class="u-mono u-wn">'+esc(s)+'</span>').join("")+'</div>' : "—";
  const html=`
    <div class="d-flex u-jcsb u-aifs lb-meta-edit">
      <div><h2 >供货移交单</h2><div class="u-cink3 u-fs13">合同号：${esc(c.contract_no||'')}</div></div>
      <img class="u-w120 u-h120 u-b2" src="${qr}" alt="二维码" />
    </div>
    <table class="w100 u-bcol u-mt8"><tbody>
      ${row("单号", esc(t.transfer_no||''))}
      ${row("合同号", esc(c.contract_no||''))}
      ${row("客户/甲方", esc(c.customer_name||''))}
      ${row("物资编码", esc(t.material_code||''))}
      ${row("设备名称", esc(it.name||''))}
      ${row("品牌", esc(it.material_brand||''))}
      ${row("规格", esc(it.spec||''))}
      ${row("数量", fmt(t.qty))}
      ${row("移交日期", esc(t.transfer_date))}
      ${row("源仓", esc(t.from_warehouse_name||'—'))}
      ${row("目标", esc(t.to_warehouse_name||'—'))}
      ${row("经手人", esc(t.handler||''))}
      ${row("备注", esc(t.remark||''))}
      ${row("所选序列号", serialHtml)}
      ${row("操作账号", esc(t.creator||''))}
      ${row("操作时间", esc(global.fmtDt(t.created_at)))}
    </tbody></table>`;
  $("#printArea").innerHTML=html;
  $("#printModal").classList.add("show");
}

async function printSignoff(tid){
  const list=window._purchaseSignoffs||[];
  const t=list.find(x=>x.id===tid);
  if(!t){ toast("未找到该签收记录"); return; }
  const c=window._purchaseContract||{}; const im=window._purchaseItemMap||{};
  const it=im[t.item_id]||{};
  const qr=up("/api/qr/signoff/"+encodeURIComponent(t.signoff_no));
  const row=(label,val)=>`<tr><th class="pri-th">${label}</th><td class="pri-td">${val}</td></tr>`;
  const serialArr=(t.serial_numbers||"").split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const serialHtml = serialArr.length ? '<div class="d-flex u-tags-wrap u-gap4-18" >'+serialArr.map(s=>'<span class="u-mono u-wn">'+esc(s)+'</span>').join("")+'</div>' : "—";
  const html=`
    <div class="d-flex u-jcsb u-aifs lb-meta-edit">
      <div><h2 >采购签收单</h2><div class="u-cink3 u-fs13">合同号：${esc(c.contract_no||'')}</div></div>
      <img class="u-w120 u-h120 u-b2" src="${qr}" alt="二维码" />
    </div>
    <table class="w100 u-bcol u-mt8"><tbody>
      ${row("单号", esc(t.signoff_no||''))}
      ${row("合同号", esc(c.contract_no||''))}
      ${row("供应商", esc(c.supplier_name||''))}
      ${row("物资编码", esc(t.material_code||''))}
      ${row("设备名称", esc(it.name||''))}
      ${row("品牌", esc(it.material_brand||''))}
      ${row("规格", esc(it.spec||''))}
      ${row("数量", fmt(t.qty))}
      ${row("签收日期", esc(t.signoff_date))}
      ${row("源仓", esc(t.from_warehouse_name||'—'))}
      ${row("目标", esc(t.to_warehouse_name||'—'))}
      ${row("经手人", esc(t.handler||''))}
      ${row("备注", esc(t.remark||''))}
      ${row("所选序列号", serialHtml)}
      ${row("操作账号", esc(t.creator||''))}
      ${row("操作时间", esc(global.fmtDt(t.created_at)))}
    </tbody></table>`;
  $("#printArea").innerHTML=html;
  $("#printModal").classList.add("show");
}

/* ================= 打印管理（阶段②：打印子页，2026-08-25） ================= */
let _printTab = "print";  // print | edit
let _pr = { form:"supply", cid:null, content:"order", recordId:null, tplId:"default",
  contracts:[], contractsForm:null, contract:null, records:[], recordIds:[], recLabels:[], recQ:"", cidQ:"",
  page:1, pageTotal:1, templates:[], data:{}, pendingNav:null };

const PRINT_DEFS = {
  supply: {
    order: { label:"下单", title:"供货下单单", nok:"shipment_no", shared:["contract_no","customer_name"],
      fields:[["shipment_no","单号"],["contract_no","合同号"],["customer_name","客户/甲方"],["material_code","物资编码"],["name","设备名称"],["material_brand","品牌"],["spec","规格"],["qty","数量"],["shipment_date","下单日期"],["expected_date","预计到货日期"],["receiver","收货方"],["remark","备注"],["creator","下单账号"],["created_at","下单时间"]],
      list: cid=>apiAll(`/supply-contracts/${cid}/shipments`).then(l=>(l||[]).filter(s=>s.kind!=="arrive")) },
    arrival: { label:"到货", title:"供货到货单", nok:"shipment_no", shared:["contract_no","customer_name"],
      fields:[["shipment_no","到货单号"],["order_no","对应下单单号"],["contract_no","合同号"],["customer_name","客户/甲方"],["material_code","物资编码"],["name","设备名称"],["spec","规格"],["qty","数量"],["shipment_date","到货日期"],["receiver","收货方"],["serial_numbers","序列号"],["creator","操作账号"],["created_at","操作时间"]],
      list: cid=>apiAll(`/supply-contracts/${cid}/shipments`).then(l=>(l||[]).filter(s=>s.kind==="arrive")) },
    // ⚠️ shared = **合同级**字段（一张单只写一次，来源是合同本身）；其余字段一律「每条记录独有」
    //    （分组依据 R-0168 · 2026-09-28 拍板：from/to/date/handler 等**不共享** —— 要打就指明从哪条记录取）。
    transfer: { label:"移交", title:"供货移交单", nok:"transfer_no", shared:["contract_no","customer_name"],
      fields:[["transfer_no","移交单号"],["contract_no","合同号"],["customer_name","客户/甲方"],["material_code","物资编码"],["name","设备名称"],["spec","规格"],["qty","数量"],["transfer_date","移交日期"],["from_warehouse_name","源仓"],["to_warehouse_name","目标"],["handler","经手人"],["remark","备注"],["serial_numbers","所选序列号"],["creator","操作账号"],["created_at","操作时间"]],
      list: cid=>apiAll(`/supply-contracts/${cid}/transfers`) },
    pricing_log: { label:"计价申请记录", title:"供货计价申请单", nok:"period", shared:[],
      fields:[["period","计价期数"],["apply_date","计价日期"],["count","项目数"],["amount_no_tax","申请金额(不含税)"],["amount_with_tax","含税申请金额"],["creator","提交人"],["created_at","提交时间"]],
      list: cid=>apiAll(`/supply-contracts/${cid}/pricing-applies`) },
    collection: { label:"收款", title:"甲方收款单", nok:"collection_no", shared:["contract_no","customer_name"],
      fields:[["collection_no","收款单号"],["contract_no","合同号"],["customer_name","客户/甲方"],["amount","金额"],["collect_date","收款日期"],["payer","付款方"],["method","方式"],["remark","备注"],["creator","操作账号"],["created_at","操作时间"]],
      list: cid=>apiAll(`/supply-contracts/${cid}/collections`) },
    qty_adjust: { label:"数量调整日志", title:"供货数量调整单", nok:"label", shared:["contract_no"],
      fields:[["contract_no","合同号"],["name","设备名称"],["spec","规格"],["old_qty","原数量"],["new_qty","新数量"],["reason","原因"],["adjusted_by","调整人"],["created_at","调整时间"]],
      list: cid=>_loadQtyAdjustList(cid,"supply") },
  },
  purchase: {
    order: { label:"下单", title:"采购下单单", nok:"order_no", shared:["contract_no","supplier_name","supply_contract_no"],
      fields:[["order_no","下单编号"],["contract_no","合同号"],["supplier_name","供应商"],["material_code","物资编码"],["name","设备名称"],["spec","规格"],["qty","数量"],["order_date","下单日期"],["expected_date","预计到货日期"],["supply_contract_no","供货合同编号"],["creator","下单账号"],["created_at","下单时间"]],
      list: cid=>apiAll(`/purchase-contracts/${cid}/orders`) },
    arrival: { label:"到货", title:"采购到货单", nok:"arrival_no", shared:["contract_no","supplier_name","supply_contract_no"],
      fields:[["arrival_no","到货单号"],["order_no","对应下单单号"],["contract_no","合同号"],["supplier_name","供应商"],["material_code","物资编码"],["name","设备名称"],["spec","规格"],["qty","数量"],["arrival_date","到货日期"],["supply_contract_no","供货合同编号"],["warehouse_name","仓库"],["serial_numbers","序列号"],["creator","操作账号"],["created_at","操作时间"]],
      list: cid=>apiAll(`/purchase-contracts/${cid}/arrivals`) },
    // 采购签收（镜像供货 transfer）：shared = 合同级字段（来源合同本身）；其余每条记录独有（R-0168）
    signoff: { label:"签收", title:"采购签收单", nok:"signoff_no", shared:["contract_no","supplier_name"],
      fields:[["signoff_no","签收单号"],["contract_no","合同号"],["supplier_name","供应商"],["material_code","物资编码"],["name","设备名称"],["spec","规格"],["qty","数量"],["signoff_date","签收日期"],["warehouse_name","签收仓"],["handler","经手人"],["remark","备注"],["serial_numbers","所选序列号"],["creator","操作账号"],["created_at","操作时间"]],
      list: cid=>apiAll(`/purchase-contracts/${cid}/signoffs`) },
    payment: { label:"付款", title:"供应商付款单", nok:"payment_no", shared:["contract_no","supplier_name"],
      fields:[["payment_no","付款单号"],["contract_no","合同号"],["supplier_name","供应商"],["amount","金额"],["pay_date","付款日期"],["payee","收款方"],["method","方式"],["remark","备注"],["creator","操作账号"],["created_at","操作时间"]],
      list: cid=>apiAll(`/purchase-contracts/${cid}/payments`) },
    pricing_log: { label:"计价申请记录", title:"采购计价申请单", nok:"period", shared:[],
      fields:[["period","计价期数"],["apply_date","计价日期"],["count","项目数"],["amount_no_tax","申请金额(不含税)"],["amount_with_tax","含税申请金额"],["creator","提交人"],["created_at","提交时间"]],
      list: cid=>apiAll(`/purchase-contracts/${cid}/pricing-applies`) },
    qty_adjust: { label:"数量调整日志", title:"采购数量调整单", nok:"label", shared:["contract_no"],
      fields:[["contract_no","合同号"],["name","设备名称"],["spec","规格"],["old_qty","原数量"],["new_qty","新数量"],["reason","原因"],["adjusted_by","调整人"],["created_at","调整时间"]],
      list: cid=>_loadQtyAdjustList(cid,"purchase") },
  },
};

async function _loadQtyAdjustList(cid, form){
  const c = await api(`/${form}-contracts/${cid}`);
  const out = [];
  for(const it of (c.items||[])){
    const logs = await apiAll(`/${form}-contracts/items/${it.id}/adjustments`).catch(()=>[]);
    logs.forEach((l, i)=>{
      // 2026-10-17：一行调整可只含税率维度（old_qty 为 null）⇒ 不属于「数量调整单」打印面，跳过
      if(l.old_qty == null) return;
      out.push({ id:`${it.id}_${i}`, label:(it.name||"")+" · "+global.fmtDt(l.created_at),
        data:{ name:it.name, spec:it.spec, old_qty:l.old_qty, new_qty:l.new_qty, reason:l.reason, adjusted_by:l.adjusted_by_username||l.adjusted_by, created_at:l.created_at } });
    });
  }
  return out;
}

/* 税率调整流水（2026-10-17 新增维度）：与 _loadQtyAdjustList 同构，只取含税率维度的行
   （old_tax_rate 非空）。消费方 = 审计页「税率调整」页签（audit.js）。 */
async function _loadTaxAdjustList(cid, form){
  const c = await api(`/${form}-contracts/${cid}`);
  const out = [];
  for(const it of (c.items||[])){
    const logs = await apiAll(`/${form}-contracts/items/${it.id}/adjustments`).catch(()=>[]);
    logs.forEach((l, i)=>{
      if(l.old_tax_rate == null) return;
      out.push({ id:`${it.id}_${i}`, label:(it.name||"")+" · "+global.fmtDt(l.created_at),
        data:{ name:it.name, spec:it.spec, old_tax_rate:l.old_tax_rate, new_tax_rate:l.new_tax_rate,
               reason:l.reason, adjusted_by:l.adjusted_by_username||l.adjusted_by, created_at:l.created_at } });
    });
  }
  return out;
}

function _printData(def, rec, contract){
  const c = contract || {};
  /** 合同级（共享）字段：**取值来源是合同本身**，不是这条记录（`R-0168` 的 `def.shared` 清单）。
   *  🔴 `R-0169` 修正：原先这里是两处 `def.key === "order" || …` 分支，而 `PRINT_DEFS` 的每个
   *     content **都没有 `key` 属性**、全文件也无处赋值 ⇒ 这两处**从未执行**（死代码）⇒
   *     任何**直接**用 `_printData` 的消费者都拿不到 customer_name / supplier_name
   *     （2026-09-28 实测：矩阵 0/7；当时唯一消费者 `_pfRecBrief` 不读这两个字段，故暂无可见症状 —— 属**潜伏缺陷**）。
   *     现改为由 `shared` 清单驱动 ⇒ 与 `_printDataMulti` **同一条真源**，新增/调整共享字段只改 `PRINT_DEFS` 一处。
   *  ⚠️ **合同值覆盖记录同名键**：合同才是合同级字段的真源，与 `_printDataMulti` 的口径一致。 */
  const fillShared = d=>{
    (_ptShared(def) || []).forEach(k=>{ const v = c[k]; d[k] = (v === undefined || v === null) ? "" : v; });
    return d;
  };
  if(def.nok === "label"){ return fillShared(Object.assign({}, rec.data, { contract_no: c.contract_no || "" })); }
  const d = fillShared(Object.assign({}, rec, { contract_no: c.contract_no || "" }));
  if(rec.item_id && c.items){
    const it = c.items.find(x=>x.id === rec.item_id);
    if(it){ d.name = it.name; d.spec = it.spec; d.material_brand = it.material_brand; }
  }
  return d;
}
/** 多记录套打的数据组装（R-0163）。三件事：
 *  ① **无前缀键 = 第 1 条**记录 —— 存量模板（区域无 grp）与旧行为逐字一致；
 *  ② g{k}__字段 = 第 k 条记录（grp>=1 的**组**取它）；
 *  ③ **合同级字段**（def.shared）在任何组里都取合同本身的值（一张单只写一次，R-0168）。
 *  ⚠️ 刻意**不动** `_printData`：它是「单条记录取数」，与多记录无关。
 */
function _printDataMulti(def, recs, contract){
  const out = {};
  const sh = _ptShared(def) || [];
  const once = (k, v)=>{ if(out[k] === undefined) out[k] = (v === undefined || v === null) ? "" : v; };
  sh.forEach(k=>once(k, (contract || {})[k]));
  (recs || []).forEach((rec, i)=>{
    const d = _printData(def, rec, contract || {});
    const p = "g" + (i + 1) + "__";
    Object.keys(d).forEach(k=>{ out[p + k] = (d[k] === undefined || d[k] === null) ? "" : d[k]; once(k, d[k]); });
    sh.forEach(k=>{ out[p + k] = out[k]; });        // 合同级字段：任何组里都取合同值
  });
  return out;
}

async function renderPrintManage(){
  _ptDraftRestored = false;   // 每次（重新）进入本页 ⇒ 允许在「模板编辑」里恢复一次草稿；页内 re-render 不再恢复
  const canEdit = (myPerms()||[]).includes("print_template_edit");
  const sub = (_printTab === "edit" && canEdit) ? "edit" : "print";
  // 与其他一级菜单一致：先取数、再一次渲染，避免「框架→子区异步填充」两段式闪烁
  try{
    if(sub === "edit"){
      await ptRefreshTpls();
    } else {
      const form = _pr.form;
      if(_pr.contractsForm !== form || !_pr.contracts.length){
        _pr.contracts = await apiAll(`/${form==="supply"?"supply":"purchase"}-contracts`);   // F5-08：合同下拉拉全（不再只到前 200 份）
        _pr.contractsForm = form;
      }
    }
  }catch(e){
    $("#panel").innerHTML = `<div class="card"><div class="sec-title">打印管理</div>
      <div class="err">加载失败：${esc(e&&e.message?e.message:String(e))}</div></div>`;
    return;
  }
  // ⚠️ 顶部动作按钮「生成打印件」**两个页签下都常驻**（不随页签出现/消失）—— 使用者 2026-09-28：
  //    「不喜欢界面的跳变」。非打印页签下只置灰（disabled ⇒ 不派发 click，事件委托自然不触发），
  //    文案/内边距都不变 ⇒ 宽度与位置**恒定**、整行零位移；为什么点不了写进 title。
  $("#panel").innerHTML = `<div class="card">
    <div class="d-flex u-row-mb u-gap12 u-mb14var">
      <b class="u-fs15">打印管理</b>
      <span class="pm-tabs">
        <span class="pm-tab ${sub==="print"?"on":""}" data-act="Print.setPrintTab" data-args="[&quot;print&quot;]">打印</span>
        ${canEdit?`<span class="pm-tab ${sub==="edit"?"on":""}" data-act="Print.setPrintTab" data-args="[&quot;edit&quot;]">模板编辑</span>`:""}
      </span>
      ${(myPerms()||[]).includes("user:manage") ? `<button class="ghost sm" data-act="Print.openPrintLogs" title="查看打印批次与打印记录（位于「用户管理 → 审计查询 → 打印日志」）">打印记录</button>` : ""}
      <button class="pm-tab ok" data-act="Print.doPrintCurrent"${sub === "print" ? "" : " disabled"} title="${sub === "print" ? "生成带二维码的打印件并打开打印窗口" : "切到「打印」页签后可生成打印件"}">生成打印件</button>
    </div>
    <div id="printSub"></div>
  </div>`;
  if(sub === "edit"){ renderPrintTemplateEdit(); } else { renderPrintSub(); }
}
function setPrintTab(t){ _printTab = t; renderPrintManage(); syncTabCurrent(); }

/** 2026-12-28（走查 L-06）：打印管理 →「打印记录」跳转。
 *  打印批次/记录页实际挂在「用户管理 → 审计查询 → 打印日志」（仅 user:manage 可见）；
 *  此前打印管理页没有任何入口，用户找不到自己的打印记录。 */
function openPrintLogs(){
  if(global.Audit && global.Audit.openPrintLog){
    if(global.App && global.App.closeAllColFilterPops) global.App.closeAllColFilterPops();
    global.Audit.openPrintLog();
    return;
  }
  toast("打印记录位于「用户管理 → 审计查询 → 打印日志」（需管理员权限）");
}

/* ---------- 审计查询中心（仅管理员可见，2026-09-01） ---------- */
/* 二级菜单按审计表分列：权限变更/舍入补差为 /audits/* 新 API；
   打印日志复用 /print/logs；计价申请、数量调整复用合同维度现有 API。 */
/** 合同下拉的 <option> 串（支持按搜索词过滤）。
 *  ⚠️ 过滤时**必须保留当前已选中的那一条**，否则 <select> 的选中态会丢（表现成「选好了又变空」）。
 *  ⚠️ 为什么不自己造一个"可搜索下拉组件"：① 原生 select **自带滚动条**，「候选太多」在这里的真痛点是"找不到"，
 *     过滤后只剩几条就已解决；② 项目里已有一份 `.csel` 自定义下拉（matching.js），再造第二份违反
 *     「同类逻辑只应有一份实现」；那份又绑在 Matching 的数据流上，而 print.js 是懒加载模块 ⇒ 不宜跨模块借用。
 *     若将来要收敛：应把 `.csel`（含搜索）提到 `common.js`，让 matching 与 print 一起改用。 */
function _pfCidOpts(){
  const terms = String(_pr.cidQ || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  const hay = c=>((c.contract_no || "") + " " + (c.customer_name || c.supplier_name || "")).toLowerCase();
  const list = _pr.contracts.filter(c=>terms.every(t=>hay(c).indexOf(t) >= 0) || String(c.id) === String(_pr.cid));
  if(!_pr.contracts.length) return "";
  if(!list.length) return `<option value="">（没有匹配的合同）</option>`;
  return list.map(c=>`<option value="${c.id}" ${c.id===_pr.cid?"selected":""}>${esc(c.contract_no)} ${esc(c.customer_name||c.supplier_name||"")}</option>`).join("");
}
async function renderPrintSub(){
  const box = $("#printSub");
  if(!box) return;
  // ⚠️ pendingNav 必须在**渲染两个下拉之前**应用（2026-10-17 实测修复）：
  //    原实现是「先用旧 form 渲染 options、末尾再 `.value = 新 content`」—— 跨 form 跳转
  //    （如从采购合同点「签收」的打印）时旧 options 里没有该 key，`.value` 赋值落到空串
  //    ⇒ 预览/{数据}全对，但「合同类型」「打印内容」两个下拉显示的是供货侧的默认项。
  //    （同一处还会用旧 form 去拉合同清单 ⇒ 合同下拉也错侧；提前后一并修正。）
  const _pn = _pr.pendingNav; _pr.pendingNav = null;
  if(_pn){ _pr.form = _pn.form; _pr.content = _pn.content; _pr.cid = _pn.cid; }
  const form = _pr.form;
  if(_pr.contractsForm !== form || !_pr.contracts.length){
    _pr.contracts = await apiAll(`/${form==="supply"?"supply":"purchase"}-contracts`);   // F5-08：合同下拉拉全（不再只到前 200 份）
    _pr.contractsForm = form;
  }
  const defs = PRINT_DEFS[form];
  if(!defs[_pr.content]) _pr.content = Object.keys(defs)[0];
  const cidOpts = _pfCidOpts();
  box.innerHTML = `<div class="pf-row">
      <label for="pf_form">合同类型</label><select id="pf_form" data-act="Print.pfFormChange" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="supply" ${form==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${form==="purchase"?"selected":""}>采购合同</option></select>
      <label for="pf_cidq">合同编号</label>
      <input type="search" id="pf_cidq" class="u-w160" placeholder="搜索合同…" value="${escA(_pr.cidQ || "")}" title="按合同号 / 单位模糊过滤右侧列表；清空即显示全部">
      <select id="pf_cid" data-act="Print.pfCidChange" data-ev="change" data-args="[&quot;$value&quot;]"><option value="">— 请选择 —</option>${cidOpts}</select>
      <label for="pf_content">打印内容</label><select id="pf_content" data-act="Print.pfContentChange" data-ev="change" data-args="[&quot;$value&quot;]">${Object.keys(defs).map(k=>`<option value="${k}" ${k===_pr.content?"selected":""}>${defs[k].label}</option>`).join("")}</select>
      <label for="pf_tpl">模板</label><select id="pf_tpl" data-act="Print.pfTplChange" data-ev="change" data-args="[&quot;$value&quot;]"><option value="default">系统默认</option></select>
    </div>
    <div class="pf-main">
      <div class="pf-main-prev">
        <div class="pf-pager">
          <button class="sm ghost" id="pf_prev" disabled>‹ 上一页</button>
          <span class="u-fs12 u-wn" id="pf_pageInfo">第 1 / 1 页</span>
          <button class="sm ghost" id="pf_next" disabled>下一页 ›</button>
        </div>
        <div id="printPreview" class="pt-preview">
          <div class="muted u-tac u-py80">选择合同、打印内容与单号后，此处实时预览<br><span class="u-fs12">模板默认为该类内容的「默认模板」，也可切换其他模板或「系统默认」</span></div>
        </div>
      </div>
      <div class="pf-pick">
        <input type="search" id="pf_recq" class="pf-pick-q" placeholder="搜索单号 / 设备名称 / 规格 / 物资编码" value="${escA(_pr.recQ || "")}">
        <div class="pf-recmeta" id="pf_recCount" title="">已选 0 条 · 模板 0 组</div>
        <div class="u-row-center u-gap6 u-mb8">
          <button class="sm ghost" data-act="Print.pfRecAll">全选</button>
          <button class="sm ghost" data-act="Print.pfRecNone">清空</button>
        </div>
        <div class="pf-pick-body" id="pf_recs"></div>
        <div class="pf-pick-note" id="pf_recmsg" title=""></div>
      </div>
    </div>`;
  const _q = document.getElementById("pf_recq");
  if(_q){   // ⚠️ 搜索只重建**下面的列表**，输入框本身不重建 ⇒ 连续输入不失焦（DEV_CODING_GUIDE §4.3）
    _q.addEventListener("input", function(e){ _pr.recQ = e.target.value; _pfRecList(); });
  }
  const _cq = document.getElementById("pf_cidq");
  if(_cq){  // 同上：只重建 <select> 的 options，输入框本身不重建 ⇒ 连续输入不失焦
    _cq.addEventListener("input", function(e){
      _pr.cidQ = e.target.value;
      const sel = document.getElementById("pf_cid");
      if(sel) sel.innerHTML = '<option value="">— 请选择 —</option>' + _pfCidOpts();
    });
  }
  const _pv = document.getElementById("pf_prev"), _nx = document.getElementById("pf_next");
  if(_pv) _pv.addEventListener("click", function(){ _pfPage(-1); });   // 分页：左右翻页（R-0172）
  if(_nx) _nx.addEventListener("click", function(){ _pfPage(1); });
  if(_pn){
    // form/content/cid 已在本函数**开头**应用（两个下拉即按新 form 渲染），
    // 这里只负责「把记录带入选中态」。⚠️ 不要再回头给下拉赋值 —— 那是本 bug 的旧形态。
    _pr.recordIds = _pn.recordId ? [String(_pn.recordId)] : [];
    if(_pr.cid){
      const rid = _pn.recordId;  // ⚠️ pfCidChange 内部会清空 recordIds，必须先保存
      await pfCidChange(_pr.cid);
      pfRecSelect(rid);
    }
  } else if(_pr.cid){
    $("#pf_cid").value = _pr.cid;
    await pfCidChange(_pr.cid);
  }
}
async function pfFormChange(v){
  _pr.form = v; _pr.cid = null; _pr.content = Object.keys(PRINT_DEFS[v])[0];
  _pr.recordIds = []; _pr.recQ = ""; _pr.cidQ = ""; _pr.tplId = "default"; _pr.contracts = []; _pr.contractsForm = null;
  renderPrintSub();
}
async function pfCidChange(v){
  _pr.cid = v ? +v : null; _pr.recordIds = []; _pr.recQ = ""; _pr.tplId = "default"; _pr.contract = null;
  // 选完就**清掉合同搜索词**并恢复完整列表 —— 否则下一回想挑别的合同时，下拉里只剩刚才那一条，容易困惑
  if(_pr.cidQ){
    _pr.cidQ = "";
    const _ci = document.getElementById("pf_cidq"); if(_ci) _ci.value = "";
  }
  const _csel = document.getElementById("pf_cid");
  if(_csel) _csel.innerHTML = '<option value="">— 请选择 —</option>' + _pfCidOpts();
  const def = PRINT_DEFS[_pr.form][_pr.content];
  // R-0242：**作废单不进打印候选**（打印即外发，作废单的纸面无法解释）。
  // 后端 `/print/qr-code` 也会按单号反查并 400（防直调/旧缓存），这里负责“让用户看不见”，
  // 并把被排除的条数说清楚 —— 否则用户会以为“单子丢了”。
  const _all = _pr.cid ? (await def.list(_pr.cid)) : [];
  _pr.voidedCount = _all.filter(r=>r && r.voided_at).length;
  _pr.records = _all.filter(r=>!(r && r.voided_at));
  // 合同详情（含物资明细/客户/供应商），供套打数据组装（列表接口不带明细）
  _pr.contract = _pr.cid ? (await api(`/${_pr.form}-contracts/${_pr.cid}`)) : null;
  _pfRecList();
  _pr.templates = _pr.cid ? (await api(`/print-templates?form=${_pr.form}&print_content=${_pr.content}`)) : [];
  const defTpl = _pr.templates.find(t=>t.is_default);
  const tplOpts = _pr.templates.map(t=>`<option value="${t.id}" ${t===defTpl?"selected":""}>${esc(t.name)}${t.is_default?"（默认）":""}</option>`).join("");
  $("#pf_tpl").innerHTML = '<option value="default">系统默认</option>' + tplOpts;
  if(defTpl){ _pr.tplId = defTpl.id; } else { _pr.tplId = "default"; }
  renderPrintPreview();
}
function _pfRecKey(r, def){ return String(r.id !== undefined ? r.id : r[def.nok]); }
/** 已勾选的记录，**按勾选先后**排序（`_pr.recordIds` 是 push 进来的 ⇒ 天然就是点选次序）。
 *  ⚠️ 这里**不能**用 `_pr.records.filter(...)` —— 那会按**列表顺序**还原，与「勾选顺序即组序」不符
 *  （使用者 2026-09-28 拍板：第 k 组读第 k 个**勾选**的记录）。 */
function _pfRecsPicked(def){
  const m = {};
  _pr.records.forEach(r=>{ m[_pfRecKey(r, def)] = r; });
  return _pr.recordIds.map(k=>m[k]).filter(Boolean);
}
/** 一条候选单号的**摘要**（选择区每行显示）＝ 单号 + 日期 + 一行要点。
 *  要点取「物资编码 / 设备名称 / 规格 / 数量」中**有值**的项 —— 跨打印内容通用（没有的自动省略）。
 *  ⚠️ 数据来自 `_printData(def, r, contract)`（与预览/打印**同一套取数**）⇒ 显示的正是将要打上去的内容。 */
function _pfRecBrief(def, r){
  const d = _printData(def, r, _pr.contract || {});
  const raw = (d[def.nok] !== undefined) ? d[def.nok] : r[def.nok];
  const dk = (def.fields || []).map(f=>f[0]).find(k=>/_date$/.test(k) || k === "created_at");
  const dv = dk ? d[dk] : "";
  const info = ["material_code", "name", "spec", "qty"]
    .map(k=>d[k]).filter(v=>v !== undefined && v !== null && String(v) !== "").join(" · ");
  return {
    no: String(raw === undefined || raw === null || raw === "" ? "(无单号)" : raw),
    date: global.fmtDt(dv),
    info: info || "—"
  };
}
/** 单号勾选区（多记录套打 R-0163）。⚠️ 勾选**不重建列表**（只更新角标/状态/预览），
    否则刚点的那一下会丢焦点（DEV_CODING_GUIDE §4.3）—— 故用 `_pr.recLabels` 留住每行的引用。 */
function _pfRecList(){
  const box = $("#pf_recs");
  if(!box) return;
  box.replaceChildren();
  const def = PRINT_DEFS[_pr.form][_pr.content];
  _pr.recLabels = [];
  if(!_pr.records.length){
    const e = document.createElement("div");
    e.className = "muted u-fs12";
    e.textContent = "请先选择合同编号";
    box.appendChild(e);
    _pfRecMeta();
    return;
  }
  // 模糊搜索：按空白切词、词与词之间是「与」；命中范围 = 单号 + 日期 + 要点行（大小写不敏感）
  const terms = String(_pr.recQ || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  // R-0242：把「被排除掉的作废单」明说 —— 静默过滤会让人以为单据丢了（实测这类误报最耗时间）
  if(_pr.voidedCount > 0){
    const tip = document.createElement("div");
    tip.className = "muted u-fs12";
    tip.textContent = `已排除 ${_pr.voidedCount} 条已作废单据（作废单不可打印）`;
    box.appendChild(tip);
  }
  const rows = _pr.records.map(r=>{
    const key = _pfRecKey(r, def);
    const b = _pfRecBrief(def, r);
    return { key:key, b:b, hay:(b.no + " " + b.date + " " + b.info).toLowerCase() };
  }).filter(o=>terms.every(t=>o.hay.indexOf(t) >= 0));
  if(!rows.length){
    const e = document.createElement("div");
    e.className = "muted u-fs12";
    e.textContent = terms.length ? "没有匹配的单号" : "该合同下没有可选单号";
    box.appendChild(e);
    _pfRecMeta();
    return;
  }
  rows.forEach(o=>{
    const key = o.key, b = o.b;
    const on = _pr.recordIds.indexOf(key) >= 0;
    const lb = document.createElement("label");
    lb.className = "pf-ri" + (on ? " on" : "");
    lb.innerHTML =
      `<input type="checkbox" ${on ? "checked" : ""}>` +
      `<span class="pf-ri-main">` +
        `<span class="pf-ri-l1">${esc(b.no)}<span class="dt">${esc(b.date)}</span></span>` +
        `<span class="pf-ri-l2">${esc(b.info)}</span>` +
      `</span>` +
      `<span class="pf-rectag"></span>`;
    _pr.recLabels.push({ key:key, tag:lb.querySelector(".pf-rectag"), el:lb });
    lb.querySelector("input").addEventListener("change", function(e){
      const i = _pr.recordIds.indexOf(key);
      if(e.target.checked){ if(i < 0) _pr.recordIds.push(key); }
      else if(i >= 0){ _pr.recordIds.splice(i, 1); }
      _pfRecMeta(); renderPrintPreview();
    });
    box.appendChild(lb);
  });
  _pfRecMeta();
}
function _prZones(){
  const tpl = _pr.templates.find(t=>String(t.id) === String(_pr.tplId)) || null;
  return (tpl && tpl.config && tpl.config.zones) || [];
}
/** 模板里**有几组**（按唯一组号计）＝ 这张模板能承载几条记录。未分组 ⇒ 0（不做容量提示）。
    「系统默认」（无 zones）同样是 0。 */
function _prGrpCount(){
  const s = [];
  _prZones().forEach(z=>{ const g = Number(z.grp) || 0; if(g > 0 && s.indexOf(g) < 0) s.push(g); });
  return s.length;
}
/* ---------- 自动分页套打（R-0172）----------
   场景：模板每页只有 N 个组位，却勾了 M 条记录（M > N）⇒ 自动排成 ceil(M/N) 页，依次往后排。
   · 每页组数 = 模板里的**唯一组号个数**（与渲染口径一致：组号有空洞也按序号算）⇒ **无需新增配置项**；
   · 第 p 页的第 g 组 = 第 (p-1)*N+g 条勾选记录（保持「勾选顺序 = 组序」）；末页不足则剩余格位留空；
   · 共享字段（合同级）与二维码：每页各出现一次 —— 共享字段每页重打（第 2 页起没有合同号就像废纸），
     二维码**每页同一枚**（同一次打印 = 同一个批次 payload ⇒ 每页都能独立扫码验真，且**后端零改动**）。 */
/** 每页能放几条记录；0 = 模板未分组（此时不分页，只打第 1 条） */
function _prPerPage(){ return _prGrpCount(); }
/** 勾选 n 条时的总页数（未分组 ⇒ 恒 1 页） */
function _prPageCount(n){
  const per = _prPerPage();
  if(!per || n <= per) return 1;
  return Math.ceil(n / per);
}
/** 当前页要套打的记录（按勾选顺序切片；未分组 ⇒ 只取第 1 条，与旧行为一致） */
function _prPageRecs(def, recs){
  const all = recs || _pfRecsPicked(def);
  const per = _prPerPage();
  if(!per) return all.slice(0, 1);
  const s = ((_pr.page || 1) - 1) * per;
  return all.slice(s, s + per);
}
/** 预览翻页：范围外不动；只重渲预览（不动选择区，避免勾选态/搜索词被重置） */
function _pfPage(delta){
  const t = _pr.pageTotal || 1;
  const p = Math.min(t, Math.max(1, (_pr.page || 1) + delta));
  if(p === _pr.page) return;
  _pr.page = p;
  renderPrintPreview();
}
/** 计数 + 每条勾选项的「**第 P 页 · 第 g 组**」角标 + 分页信息（R-0172 自动分页）。
 *  三点都走**固定槽位**（恒占位 / 单行省略 / 完整文案进 title），挂在**稳定行**里
 *  ⇒ 出现或消失都**不顶动**任何元素（DEV_CODING_GUIDE §4.3）。
 *  ⚠️ 分页后不再有「超出不打印」这回事（多出来的自动排到下一页）⇒ 提示改成**信息性**的
 *     「已选 N 条 · 每页 M 组 ⇒ 共 K 页」；每条勾选项直接标出它会落在第几页第几组
 *     ⇒ 不必读提示文字也能对上版。模板未分组（M=0）时才仍提示「多选只打第 1 条」。 */
function _pfRecMeta(){
  const n = _pr.recordIds.length;
  const per = _prPerPage();                       // 每页组数；0 = 模板未分组（不分页）
  const pages = _prPageCount(n);
  _pr.pageTotal = pages;
  const cnt = $("#pf_recCount");
  if(cnt){
    let t = "已选 " + n + " 条";
    t += per ? (" · 每页 " + per + " 组 ⇒ 共 " + pages + " 页") : " · 模板未分组";
    if(String(_pr.recQ || "").trim()) t += " · 匹配 " + ((_pr.recLabels || []).length) + " 项";
    cnt.textContent = t;
    cnt.title = per
      ? ("第 p 页第 g 组 = 第 [(p-1)×" + per + "+g] 条勾选的记录；合同信息与二维码每页各出现一次")
      : "当前模板没有分组（或用的是「系统默认」）⇒ 多选只会打印第 1 条";
    cnt.classList.remove("c-bad");                 // 分页后不再有「超出不打印」⇒ 不再用告警色
  }
  (_pr.recLabels || []).forEach(o=>{
    const i = _pr.recordIds.indexOf(o.key);
    if(o.el) o.el.classList.toggle("on", i >= 0);
    o.tag.classList.remove("c-bad");
    if(i < 0){ o.tag.textContent = ""; o.tag.title = ""; return; }
    if(!per){                                      // 未分组：只有第 1 条会打
      o.tag.textContent = (i === 0) ? "仅打这一条" : "不会打印";
      o.tag.title = "模板未分组 ⇒ 多选只打印第 1 条";
      if(i > 0) o.tag.classList.add("c-bad");
      return;
    }
    const p = Math.floor(i / per) + 1, g = (i % per) + 1;
    o.tag.textContent = "第" + p + "页·" + g + "组";
    o.tag.title = "第 " + p + " 页的第 " + g + " 组（每页 " + per + " 组）";
  });
  // 预览翻页条（恒占位；单页时两个按钮都 disabled ⇒ 不跳变）
  const info = $("#pf_pageInfo");
  if(info){
    info.textContent = "第 " + (_pr.page || 1) + " / " + pages + " 页";
    const bp = $("#pf_prev"), bn = $("#pf_next");
    if(bp) bp.disabled = ((_pr.page || 1) <= 1);
    if(bn) bn.disabled = ((_pr.page || 1) >= pages);
  }
  const msg = $("#pf_recmsg");
  if(!msg) return;
  const parts = [];
  if(n > 1 && !per){
    parts.push("当前模板没有分组（或用的是「系统默认」），多选的记录只会打印第 1 条 —— 请到「模板编辑」勾选同一个格子的区域并「归为一组」");
  } else if(per && n > per){
    parts.push("将打印 " + pages + " 页（每页 " + per + " 组）：合同信息与二维码每页各出现一次");
  }
  if(n > 1 && per && _prZones().some(z=>z.field === "_qr")){
    parts.push("二维码每页重复同一枚（同一次打印 = 同一个批次号）");
  }
  const t = parts.join("；");
  msg.textContent = t;
  msg.title = t;
}
function pfRecSelect(rid){
  _pr.recordIds = (rid === null || rid === undefined || rid === "") ? [] : [String(rid)];
  _pr.page = 1;                       // 选择变了 ⇒ 回第 1 页（R-0172）
  _pfRecList(); renderPrintPreview();
}
function pfContentChange(v){ _pr.content = v; _pr.recordIds = []; _pr.recQ = ""; _pr.tplId = "default"; if(_pr.cid){ pfCidChange(_pr.cid); } else { renderPrintSub(); } }
function pfRecAll(){
  const def = PRINT_DEFS[_pr.form][_pr.content];
  _pr.recordIds = _pr.records.map(r=>_pfRecKey(r, def));
  _pr.page = 1;
  _pfRecList(); renderPrintPreview();
}
function pfRecNone(){ _pr.recordIds = []; _pr.page = 1; _pfRecList(); renderPrintPreview(); }
function pfTplChange(v){ _pr.tplId = v; _pr.page = 1; _pfRecMeta(); renderPrintPreview(); }

async function renderPrintPreview(){
  const box = $("#printPreview");
  if(!box) return;
  const def = PRINT_DEFS[_pr.form][_pr.content];
  const recs = _pfRecsPicked(def);
  if(!_pr.cid || !recs.length){
    _pr.page = 1; _pr.pageTotal = 1; _pr.data = {};
    box.innerHTML = `<div class="muted u-tac u-py60">请选择合同编号、打印内容与单号（单号可多选）</div>`;
    _pfRecMeta();
    _pfSyncPrintBtn();
    return;
  }
  const contract = _pr.contract || _pr.contracts.find(c=>c.id === _pr.cid) || {};
  // 分页（R-0172）：预览**只渲染当前页**；打印时逐页渲染全部（见 doPrintCurrent）。
  // ⚠️ 页码越界只 **clamp、不重置** —— 勾第 5 条时不该把视图跳回第 1 页。
  _pr.pageTotal = _prPageCount(recs.length);
  if(!(_pr.page >= 1)) _pr.page = 1;
  if(_pr.page > _pr.pageTotal) _pr.page = _pr.pageTotal;
  const data = _printDataMulti(def, _prPageRecs(def, recs), contract);
  _pr.data = data;
  _pfRecMeta();
  const tpl = _pr.templates.find(t=>String(t.id) === String(_pr.tplId)) || null;
  if(tpl && tpl.config && tpl.config.zones && tpl.config.zones.length){
    box.innerHTML = overlayHtml(data, tpl);
    applyZoneStyles(box, tpl.config.zones);      // 逐区位置/字号走 CSSOM（见该函数注释）
  } else {
    box.innerHTML = defaultHtml(def, data);
  }
  _pfSyncPrintBtn();
}
/** 把每个填写区的**位置/字号/对齐**落到 DOM（CSSOM；`data-z` = 该区在 zones 里的下标）。

 *  ⚠️ 为什么走 CSSOM 而不是 class：这三样都是**逐区数据**（拖拽出来的坐标、逐区字号），
 *  做不成静态 class（「一值一类」等于把内联搬进 CSS）。
 *  ⚠️ 为什么**不能**沿用「先拼内联样式串、再写 innerHTML」：`style` 属性一旦经 HTML 解析
 *  （含 `el.innerHTML = other.innerHTML` 这种**往返**）就会被 CSP 的 `style-src` 拦掉；
 *  而 CSSOM 赋值不受 CSP 管（实测：`scripts/probe_csp_style_semantics.py`）。
 */
function applyZoneStyles(root, zones){
  if(!root || !zones || !zones.length) return;
  root.querySelectorAll('.ov-z[data-z]').forEach(el=>{
    const z = zones[parseInt(el.getAttribute('data-z'), 10)];
    if(!z) return;
    el.style.left = z.x + '%';
    el.style.top = z.y + '%';
    el.style.width = z.w + '%';
    el.style.height = z.h + '%';
    if(!el.classList.contains('qr-ph')){        // 二维码占位只有位置，没有字号/对齐
      if(z.fontSize != null) el.style.fontSize = z.fontSize + 'pt';
      if(z.align) el.style.textAlign = z.align;
    }
  });
}

function overlayHtml(data, tpl){
  const cfg = tpl.config || {};
  const orient = (cfg.paper||{}).orientation === "landscape" ? " landscape" : "";
  // 组号 → 组序（R-0163）：**显示侧与打印侧同一套序号规则**（组号升序、忽略空洞）
  // ⇒ 组号不连续（删掉过某一组）也不会错位。
  const _gs = [];
  (cfg.zones||[]).forEach(z=>{ const g0 = Number(z.grp) || 0; if(g0 > 0 && _gs.indexOf(g0) < 0) _gs.push(g0); });
  _gs.sort((a, b)=>a - b);
  let h = `<div class="ov-page${orient}">`;
  if(cfg.printBg && tpl.bg_url){ h += `<img class="ov-bg" src="${up(tpl.bg_url)}" data-ev="error" data-act="hideSelf" data-args="[&quot;$el&quot;]" alt="底图">`; }
  (cfg.zones||[]).forEach((z, zi)=>{
    if(z.field === "_qr"){
      // 二维码内容固定为「合同号|单号|打印账号|打印时间|随机数」并带 HMAC 签名，打印时
      // 由服务端生成（POST /print/qr-code，同时落打印日志）；预览阶段显示占位。
      h += `<span class="ov-z qr-ph" data-z="${zi}"><span class="d-flex u-aic u-jcc u-h100p u-fs11 csel-ph u-tac">二维码<br>（打印时生成）</span></span>`;
    } else if(z.field === "_text"){
      h += `<span class="ov-z" data-z="${zi}">${esc(z.text||"")}</span>`;
    } else {
      // 组序前缀（R-0163）：第 m 组 ⇒ 取第 m 条勾选记录（数据里是 g{m}__字段）；
      // 未分组（grp = 0）⇒ 不加前缀 = 第 1 条。
      const _m = _grpSeqOf(z, _gs);
      const v = data[(_m ? ("g" + _m + "__") : "") + z.field];
      h += `<span class="ov-z" data-z="${zi}">${esc(v!==undefined?v:"")}</span>`;
    }
  });
  return h + "</div>";
}
/** 区域 → 组序（1 起）；未分组或不在序列里返回 0（= 取第 1 条 / 不加前缀） */
function _grpSeqOf(z, seq){
  const g = Number(z.grp) || 0;
  const i = g ? seq.indexOf(g) : -1;
  return i >= 0 ? (i + 1) : 0;
}
function defaultHtml(def, data){
  const rows = def.fields.map(([k,l])=>`<tr><th>${esc(l)}</th><td>${esc(data[k]!==undefined?data[k]:"")}</td></tr>`).join("");
  // 2026-12-28（走查 M-18）：系统默认模板内置二维码区（.qr-ph）——此前默认模板没有二维码区，
  // 「生成带二维码的打印件」用默认模板时其实什么都不生成、也不落打印批次。
  return `<div class="ov-page"><div class="ov-title">${esc(def.title)}</div><div class="ov-sub">${esc(data.contract_no||"")}</div><table class="ov-tbl"><tbody>${rows}</tbody></table><span class="qr-ph ov-def-qr"></span></div>`;
}

/** 2026-12-28（走查 M-18）：按当前模板是否含二维码区，更新「生成打印件」按钮 title（文案按能力显示）。 */
function _pfSyncPrintBtn(){
  const btn = document.querySelector('button[data-act="Print.doPrintCurrent"]');
  if(!btn) return;
  if(_printTab !== "print"){ btn.title = "切到「打印」页签后可生成打印件"; return; }
  const tpl = (_pr.templates||[]).find(t=>String(t.id)===String(_pr.tplId)) || null;
  const hasQr = !tpl || ((tpl.config||{}).zones||[]).some(z=>z && z.field==="_qr");
  btn.title = hasQr ? "生成带二维码的打印件并打开打印窗口"
    : "生成打印件并打开打印窗口（当前模板未配置二维码区：不生成二维码，仍记录打印批次）";
}
async function doPrintCurrent(){
  const prev = $("#printPreview");
  const def = PRINT_DEFS[_pr.form][_pr.content];
  const recs = _pfRecsPicked(def);
  if(!prev || !prev.innerHTML || !recs.length){
    toast("请先选择要打印的记录"); return;
  }
  // 提交**全部勾选项**（按勾选顺序 ⇒ 第 k 条 ↔ 模板第 k 组）；服务端据此建批次并返回整单唯一的那枚码。
  const nos = recs.map(r=>String(r[def.nok] !== undefined ? r[def.nok] : "")).filter(Boolean);
  const tpl = _pr.templates.find(t=>String(t.id) === String(_pr.tplId)) || null;
  // ⚠️ **不要** `$("#printArea").innerHTML = prev.innerHTML`：预览里每个区的位置/字号是 **CSSOM**
  //    写上去的，序列化进 innerHTML 就是「内联 style 属性」，再解析一次会被 CSP 的 `style-src`
  //    拦掉（实测见 `scripts/probe_csp_style_semantics.py`）⇒ 打印件会**丢版式**。
  //    改为**从同一份数据重建**（与 renderPrintPreview 同一分支逻辑）。
  const area = $("#printArea");
  const contract = _pr.contract || _pr.contracts.find(c=>c.id === _pr.cid) || {};
  const useTpl = !!(tpl && tpl.config && tpl.config.zones && tpl.config.zones.length);
  // 分页（R-0172）：**逐页渲染全部页** —— 预览只渲染当前页，所以这里必须自己按「每页 N 组」切片。
  // 每页的数据都独立组装（`_printDataMulti` 把该页第 1 条放无前缀键、第 k 条放 `g{k}__`）
  // ⇒ 渲染层零特殊处理：每页就是"一份普通的一页数据"。
  const per = _prPerPage();
  const total = _prPageCount(recs.length);
  let html = "";
  for(let p = 1; p <= total; p++){
    const chunk = per ? recs.slice((p - 1) * per, (p - 1) * per + per) : recs.slice(0, 1);
    const d = _printDataMulti(def, chunk, contract);
    html += useTpl ? overlayHtml(d, tpl) : defaultHtml(def, d);
  }
  area.innerHTML = html;
  // 逐区样式：每页的 zones 相同、`data-z` 也都是 0..n-1 ⇒ **一次调用即可覆盖所有页**
  if(useTpl) applyZoneStyles(area, tpl.config.zones);
  const qrSpans = area.querySelectorAll(".qr-ph");
  // 2026-12-28（走查 M-18）：**无论模板有无二维码区**都调 /print/qr-code 落批次+打印记录；
  // 有二维码区才回填二维码图（此前模板无 .qr-ph 时接口都不调 ⇒ 打印记录丢失）。
  let qrText = null, batchNo = "";
  try{
    const r = await api("/print/qr-code", { method:"POST", body: JSON.stringify({
      form: _pr.form, contract_id: _pr.cid, print_content: _pr.content,
      record_no: nos[0] || "",   // 兼容字段（服务端优先用 record_nos）
      record_nos: nos,           // 多条合并套打：按勾选顺序（第 k 条 ↔ 模板第 k 组）
      template_id: tpl ? tpl.id : null }) });
    qrText = r.qr_text; batchNo = r.batch_no || "";
  }catch(e){ toast("打印批次生成失败：" + (e.message||e)); return; }
  if(qrSpans.length){
    const qrUrl = up("/api/qr?text=" + encodeURIComponent(qrText) + "&size=4");
    qrSpans.forEach(sp=>{ sp.innerHTML = `<img src="${qrUrl}" class="w100 u-h100p u-ofc" alt="二维码">`; });
    toast("已生成二维码：批次 " + (batchNo || "—") + "，共 " + nos.length + " 条", true);
  } else {
    toast("已记录打印批次 " + (batchNo || "—") + "（当前模板未配置二维码区，未生成二维码）", true);
  }
  $("#printModal").classList.add("show");
}
function gotoPrint(form, content, cid, rid){
  _printTab = "print";
  _pr.pendingNav = { form, content, cid, recordId: rid };
  App.switchTab("printmanage");
}
/* ============ 模板编辑（阶段③：可视化设计器移植，2026-08-25） ============ */
let _pt = { form:"supply", content:"order", tpls:[], tplKey:null, id:null, name:"", is_default:false,
  orientation:"portrait", printBg:false, bg:null, bgChanged:false, bgClear:false,
  zones:[], sel:null, multi:[], zoom:1, grid:0,
  bgSnap:true, bgLines:null, bgKey:"" };   // 吸底稿格线（R-0173）：开关 / 检测结果 / 底图指纹
let ptDrag = null;

/* ---------- 套打「多记录」= **分组**（R-0163；交互按使用者 2026-09-28 复查意见重做） ----------
   ⚠️ 分组是**纯粹的组织动作**：勾选几个区域 →「归为一组」→ 这一组就产生了。
      它**与字段绑定无关** —— 同一组里的区域本来就**绑不同字段**（一个格子里的单号/设备/数量各不同），
      所以「组号」既不放在字段下拉旁边、也不由使用者手选：新建组一律取「当前最大组号 + 1」。
   打印时：**按组号升序，第 m 个组读第 m 条勾选的记录**（顺序 = 列表顺序，不是勾选先后）。
   未分组的区域（grp = 0）→ 取第 1 条 ⇒ **存量模板行为逐字不变**。
   ⚠️ 组数**不设上限**：能有几组，由使用者在底图上画几个格子决定。
 */
function _ptGrp(z){ return Number((z && z.grp) || 0); }
/** 合同级字段清单（取值来源是合同本身，不是某条记录）—— 只用于**组装数据**，不参与字段下拉过滤 */
function _ptShared(def){
  const d = def || (PRINT_DEFS[_pt.form] && PRINT_DEFS[_pt.form][_pt.content]);
  return (d && Array.isArray(d.shared)) ? d.shared : [];
}
function _ptAllFields(){
  const def = PRINT_DEFS[_pt.form] && PRINT_DEFS[_pt.form][_pt.content];
  return ((def && def.fields) || []).map(([k,l])=>({ key:k, label:l }));
}
/** 已有组号（升序）。「第几组」在**显示与打印两侧都按它的序号**算 ⇒ 组号有空洞也不会错位。 */
function _ptGrpList(){
  const s = [];
  _pt.zones.forEach(z=>{ const g = _ptGrp(z); if(g > 0 && s.indexOf(g) < 0) s.push(g); });
  return s.sort((a, b)=>a - b);
}
/** 显示用组序（1 起）；未分组返回 0 */
function _ptGrpIndex(z){
  const g = _ptGrp(z);
  return g ? (_ptGrpList().indexOf(g) + 1) : 0;
}
/** 新建组的组号 = 当前最大组号 + 1 */
function _ptNextGrp(){ const l = _ptGrpList(); return l.length ? (l[l.length - 1] + 1) : 1; }
/** 区域显示名：带组序前缀（防错位的可见抓手；未分组则不加前缀） */
function _ptZoneTag(z){
  const f = _ptAllFields().find(x=>x.key === z.field);
  const nm = f ? f.label : z.field;
  const i = _ptGrpIndex(z);
  return i ? ("第" + i + "组 · " + nm) : nm;
}
function _ptSampleVal(key){
  const S = { shipment_no:"SO-2026-0042", transfer_no:"TR-2026-0031", contract_no:"HT-2026-0018",
    order_no:"PO-2026-0001", arrival_no:"PA-2026-0001", collection_no:"RC-001", payment_no:"PY-001",
    period:"第1期", qty:"2", amount:"100.00", name:"设备名称示例", spec:"规格示例", material_brand:"品牌示例",
    customer_name:"某某客户", supplier_name:"某某供应商", receiver:"张三", from_warehouse_name:"主仓", to_warehouse_name:"客户仓", handler:"李四" };
  return S[key] !== undefined ? S[key] : "";
}

async function renderPrintTemplateEdit(){
  ptRestoreDraft();  // 恢复上次未保存的编辑草稿（须在渲染下拉之前，保证 form/content 选中态一致）
  $("#printSub").innerHTML = `
    <div class="pt-toolbar">
      <label class="u-fs12 u-cmuted" >合同类型</label>
      <select id="pt_form" data-act="Print.ptFormChange" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="supply" ${_pt.form==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${_pt.form==="purchase"?"selected":""}>采购合同</option></select>
      <label class="u-fs12 u-cmuted" >打印内容</label>
      <select id="pt_content" data-act="Print.ptContentChange" data-ev="change" data-args="[&quot;$value&quot;]">${Object.keys(PRINT_DEFS[_pt.form]).map(k=>`<option value="${k}" ${k===_pt.content?"selected":""}>${PRINT_DEFS[_pt.form][k].label}</option>`).join("")}</select>
      <label class="u-fs12 u-cmuted" >模板</label>
      <select id="pt_tpl" data-act="Print.ptTplLoad" data-ev="change" data-args="[&quot;$value&quot;]"><option value="">— 选择已有模板 —</option></select>
      <button class="sm ghost" data-act="Print.ptNew">新建</button>
      <button class="sm primary" data-act="Print.ptSave">保存</button>
      <button class="sm ghost" data-act="Print.ptPreview">预览</button>
      <button class="sm ghost" id="pt_toggle" data-act="Print.ptToggleActive">停用</button>
      <label class="u-fs12 c-muted u-row-center u-gap4"><input type="checkbox" id="pt_default" class="pt-ck14"> 设为默认</label>
    </div>
    <div class="d-flex u-row-mb u-fww u-gap10 u-mb10var">
      <label for="ptFile" class="pt-filebtn">上传底图</label>
      <input type="file" id="ptFile" accept="image/*" class="u-dn" data-act="Print.ptLoadBg" data-ev="change" data-args="[&quot;$event&quot;]">
      <button class="sm ghost" data-act="Print.ptClearBg">清空底图</button>
      <button class="sm ghost" data-act="Print.ptRotateBg">旋转 90°</button>
      <button class="sm ghost" data-act="Print.ptSampleBg" data-args="[&quot;portrait&quot;]">示例·竖版</button>
      <button class="sm ghost" data-act="Print.ptSampleBg" data-args="[&quot;landscape&quot;]">示例·横版</button>
      <span class="u-fs12 u-cmuted" >纸张：</span>
      <span class="pt-seg" id="pt_paper"><span data-p="portrait" class="on">A4 纵向</span><span data-p="landscape">A4 横向</span></span>
      <span class="u-fs12 u-cmuted" >打印底图：</span>
      <span class="pt-seg" id="pt_pbg"><span data-pb="off" class="on">不打印（套打）</span><span data-pb="on">连底图打印</span></span>
      <span class="u-fs12 u-cmuted" >缩放：</span>
      <span class="pt-seg" id="pt_zoom"><span data-z="1" class="on">100%</span><span data-z="1.5">150%</span><span data-z="2">200%</span></span>
      <span class="u-fs12 u-cmuted" >画框网格吸附：</span>
      <span class="pt-seg" id="pt_grid"><span data-g="0" class="on">关</span><span data-g="2">2mm</span><span data-g="5">5mm</span><span data-g="10">10mm</span></span>
      <span class="u-fs12 u-cmuted" >吸附底稿格线：</span>
      <span class="pt-seg" id="pt_bgsnap"><span data-bs="on" class="on">开</span><span data-bs="off">关</span></span>
    </div>
    <div class="pt-edit">
      <div class="card u-p10" >
        <div class="u-fs12 c-muted u-mb8">已画区域（点区域行即勾选，不必点中小方框；勾 2 个以上可「归为一组」）</div>
        <div class="u-row-center u-gap6 u-mb8">
          <span class="u-fs12 c-muted u-wn" id="pt_selCount">已选 0 个</span>
          <button class="sm ghost" id="pt_grpNew" title="把勾选的区域归为同一组：同一组 = 打印时从同一条单据读">归为一组</button>
          <button class="sm ghost" id="pt_grpOut" title="把勾选的区域移出分组（打印时按第 1 条）">移出分组</button>
          <button class="sm ghost" data-act="Print.clearMulti">取消多选</button>
        </div>
        <div id="pt_zoneList"></div>
        <div class="muted u-fs12 u-mt8 u-lh17">在图上<b>按住拖拽</b>画填写区；拖动虚线框移动、拖右下角小方块缩放（自动吸附对齐）。</div>
      </div>
      <div class="card u-p12 pt-stage-wrap" >
        <div id="ptStage" class="pt-stage portrait u-onone" tabindex="0" ><div class="muted u-absinset u-df u-aic u-jcc u-tac u-fs13 u-p20">请先「上传底图」（或加载已有模板），再在图上拖拽画填写区域</div></div>
      </div>
      <div class="card u-p10" >
        <div class="u-fs12 c-muted u-mb8">区域属性</div>
        <div id="ptProps"><div class="muted u-fs12">拖拽画框或点击已画区域后，在此编辑字段绑定、字号与对齐。</div></div>
      </div>
    </div>`;
  ptSegSync();
  ptSegBind();
  ptStageEvents();
  // 分组操作挂在**区域列表**那一块（与字段绑定分开；见 ptGroupSelected 注释）
  const grpNewBtn = document.getElementById("pt_grpNew");
  if(grpNewBtn) grpNewBtn.addEventListener("click", function(){ ptGroupSelected(); });
  const grpOutBtn = document.getElementById("pt_grpOut");
  if(grpOutBtn) grpOutBtn.addEventListener("click", function(){ ptUngroup(); });

  await ptRefreshTpls();
  renderPtStage(); renderPtList(); renderPtProps();
}
async function ptRefreshTpls(force){
  const key = `${_pt.form}|${_pt.content}`;
  if(force || _pt.tplKey !== key){
    // 2026-12-28（走查 M-18）：编辑器要看到停用项（以便重新启用）⇒ include_inactive=1
    _pt.tpls = await api(`/print-templates?form=${_pt.form}&print_content=${_pt.content}&include_inactive=1`);
    _pt.tplKey = key;
  }
  const sel = document.getElementById("pt_tpl");
  if(sel){
    const cur = _pt.id ? String(_pt.id) : "";
    sel.innerHTML = '<option value="">— 选择已有模板 —</option>' + _pt.tpls.map(t=>`<option value="${t.id}" ${String(t.id)===cur?"selected":""}>${esc(t.name)}${t.is_default?"（默认）":""}${t.is_active===false?"（已停用）":""}</option>`).join("");
  }
  _ptSyncToggleBtn();
}
/** 2026-12-28（走查 M-18）：模板「停用/启用」按钮文案随当前所选模板状态切换。 */
function _ptSyncToggleBtn(){
  const b = document.getElementById("pt_toggle");
  if(!b) return;
  b.disabled = !_pt.id;
  b.textContent = (_pt.id && _pt.is_active === false) ? "启用" : "停用";
}
function ptTplLoad(v){
  const t = _pt.tpls.find(x=>String(x.id)===String(v));
  if(!t) return;
  const cfg = t.config || {};
  _pt.id = t.id; _pt.name = t.name; _pt.is_default = !!t.is_default; _pt.is_active = t.is_active !== false;
  _pt.orientation = (cfg.paper||{}).orientation === "landscape" ? "landscape" : "portrait";
  _pt.printBg = !!cfg.printBg;
  _pt.zones = Array.isArray(cfg.zones) ? cfg.zones.map(z=>Object.assign({ text:"", qrFroms:Array.isArray(z.qrFroms)?z.qrFroms:null, fontSize:z.fontSize||12, align:z.align||"left" }, z, { grp:Number(z.grp) || 0 })) : [];
  _pt.bg = t.bg_url || null; _pt.bgChanged = false; _pt.bgClear = false;
  _pt.sel = null; _pt.multi = [];
  const d = document.getElementById("pt_default"); if(d) d.checked = _pt.is_default;
  ptSegSync(); renderPtStage(); renderPtList(); renderPtProps(); _ptSyncToggleBtn();
  toast("已加载模板：" + t.name + (t.is_active === false ? "（已停用）" : ""));
}
async function ptNew(){
  // 审计 P6 D-1：原生 confirm() → confirmDialog（全项目标准，10+ 处调用点）。
  if(_pt.zones.length && !(await confirmDialog("新建将清空当前编辑内容（未保存改动会丢失），继续？"))) return;
  _pt.id = null; _pt.name = ""; _pt.is_default = false; _pt.is_active = true; _pt.bg = null; _pt.bgChanged = false; _pt.bgClear = false;
  _pt.zones = []; _pt.sel = null; _pt.multi = []; _pt.orientation = "portrait"; _pt.printBg = false;
  ptClearDraft();  // 新建即弃旧草稿
  const s = document.getElementById("pt_tpl"); if(s) s.value = "";
  const d = document.getElementById("pt_default"); if(d) d.checked = false;
  ptSegSync(); renderPtStage(); renderPtList(); renderPtProps();
  toast("已新建空白模板，请上传底图并画区域");
}
async function ptSave(){
  // 审计 P6 D-1：原生 prompt() → promptDialog（common.js 的输入型弹窗）。
  // ⚠️ 返回 **null** 表示「取消/关窗」（与「确定但留空」可区分），故判 null 而非 !name。
  const name = await promptDialog("模板名称：", _pt.name || (PRINT_DEFS[_pt.form][_pt.content].label + "模板"));
  if(name==null) return;
  const config = { paper:{ size:"A4", orientation:_pt.orientation }, printBg:_pt.printBg,
    zones:_pt.zones.map(z=>({ x:z.x, y:z.y, w:z.w, h:z.h, grp:_ptGrp(z), field:z.field, text:z.text||null,
      qrFroms:Array.isArray(z.qrFroms)?z.qrFroms:null, fontSize:z.fontSize, align:z.align })) };
  const body = { name, config, is_default: !!(document.getElementById("pt_default")||{}).checked };
  try{
    if(_pt.id){
      if(_pt.bgClear) body.clear_bg = true;
      else if(_pt.bgChanged && _pt.bg) body.bg = _pt.bg;
      const r = await api(`/print-templates/${_pt.id}`, { method:"PUT", body:JSON.stringify(body) });
      _pt.id = r.id; _pt.name = r.name; _pt.is_default = !!r.is_default; _pt.is_active = r.is_active !== false; _pt.bgChanged = false; _pt.bgClear = false;
      if(r.bg_url && !_pt.bgClear) _pt.bg = r.bg_url;  // 编辑器切换到已存文件（带 token 渲染）
    }else{
      body.form = _pt.form; body.print_content = _pt.content;
      if(_pt.bgChanged && _pt.bg) body.bg = _pt.bg;
      const r = await api("/print-templates", { method:"POST", body:JSON.stringify(body) });
      _pt.id = r.id; _pt.name = r.name; _pt.is_default = !!r.is_default; _pt.bgChanged = false; _pt.bgClear = false;
      if(r.bg_url) _pt.bg = r.bg_url;
    }
    toast("模板已保存", true);
    ptClearDraft();  // 已保存到后端，清除本地草稿
    await ptRefreshTpls(true);
    const s = document.getElementById("pt_tpl"); if(s && _pt.id) s.value = _pt.id;
  }catch(e){ toast(e.message); }
}
async function ptDelete(){
  // 兼容保留（UI 已改用「停用/启用」）：后端 DELETE 已改软停用，此处仍做错误提示不做静默
  if(!_pt.id){ toast("请先选择或保存一个模板"); return; }
  if(!(await confirmDialog(`确认停用模板「${_pt.name || ""}」？`))) return;
  try{
    await api(`/print-templates/${_pt.id}`, { method:"DELETE" });
    toast("已停用", true);
  }catch(e){ toast("停用失败：" + ((e && e.message) || e)); }
  _pt.is_active = false; _pt.is_default = false;
  await ptRefreshTpls(true);
  _ptSyncToggleBtn();
}
/** 2026-12-28（走查 M-18）：停用/启用当前模板（软停用，保留历史打印引用）。 */
async function ptToggleActive(){
  if(!_pt.id){ toast("请先选择或保存一个模板"); return; }
  const target = _pt.is_active === false;   // 当前停用 ⇒ 启用；否则停用
  if(!target && !(await confirmDialog(`确认停用模板「${_pt.name || ""}」？停用后打印页不再可选它（历史打印记录保留），可随时重新启用。`))) return;
  try{
    const r = await api(`/print-templates/${_pt.id}`, { method:"PUT", body: JSON.stringify({ is_active: target }) });
    _pt.is_active = r.is_active !== false; _pt.is_default = !!r.is_default;
    toast(target ? "模板已启用" : "模板已停用（打印页不再可选）", true);
    await ptRefreshTpls(true);
    _ptSyncToggleBtn();
  }catch(e){ toast("操作失败：" + ((e && e.message) || e)); }
}
/** 切换合同类型：**先丢掉旧草稿** —— 它属于旧内容，留着会在 renderPrintTemplateEdit 里被恢复、
 *  把刚做的切换覆盖回去（2026-09-28 实测的「切内容没反应」）。
 *  ⚠️ 区域会被清空（原有行为不变），故用 toast **明确告知**，不静默。 */
async function ptFormChange(v){
  if(v === _pt.form) return;
  ptClearDraft();
  _pt.form = v; _pt.content = Object.keys(PRINT_DEFS[v])[0]; _pt.id = null; _pt.zones = []; _pt.bg = null; _pt.sel = null; _pt.multi = [];
  await renderPrintTemplateEdit();
  toast("已切到" + (v === "supply" ? "供货合同" : "采购合同") + " · 区域已清空");
}
/** 切换打印内容：同上（丢旧草稿 + 明确告知清空）。 */
async function ptContentChange(v){
  if(v === _pt.content) return;
  ptClearDraft();
  _pt.content = v; _pt.id = null; _pt.zones = []; _pt.bg = null; _pt.sel = null; _pt.multi = [];
  await renderPrintTemplateEdit();
  toast("已切到「" + PRINT_DEFS[_pt.form][v].label + "」· 区域已清空");
}

function ptLoadBg(ev){
  const f = ev.target.files && ev.target.files[0];
  if(!f) return;
  const rd = new FileReader();
  rd.onload = function(){
    // 先让 Image 解码校验（HEIC/TIFF/损坏图 <img> 解不了会静默失败）→ 提示换图
    const img = new Image();
    img.onload = function(){
      let out = rd.result, scaled = false;
      const MAXD = 1800, MAXLEN = 1500000;
      const w = img.width, h = img.height;
      if(Math.max(w, h) > MAXD || rd.result.length > MAXLEN){
        const scale = MAXD / Math.max(w, h);
        const nw = Math.max(1, Math.round(w * scale)), nh = Math.max(1, Math.round(h * scale));
        const cv = document.createElement("canvas");
        cv.width = nw; cv.height = nh;
        const g = cv.getContext("2d");
        g.fillStyle = PCOLOR.panel; g.fillRect(0, 0, nw, nh);
        g.drawImage(img, 0, 0, nw, nh);
        out = cv.toDataURL("image/jpeg", 0.88);
        scaled = true;
      }
      _pt.bg = out; _pt.bgChanged = true; _pt.bgClear = false;
      renderPtStage();
      toast("已载入底图" + (scaled ? "（已压缩至最长边1800px）" : ""));
    };
    img.onerror = function(){ toast("图片无法解析，请换成 PNG / JPG 图片（不支持 HEIC/TIFF）"); };
    img.src = rd.result;
  };
  rd.readAsDataURL(f);
  ev.target.value = "";
}
function ptClearBg(){ if(_pt.bg){ _pt.bg = null; _pt.bgChanged = false; _pt.bgClear = true; renderPtStage(); } }
function ptRotateBg(){
  if(!_pt.bg){ toast("请先上传或选择底图"); return; }
  const img = new Image();
  img.onload = function(){
    const cv = document.createElement("canvas");
    cv.width = img.height; cv.height = img.width;  // 90° 旋转交换宽高
    const g = cv.getContext("2d");
    g.translate(cv.width/2, cv.height/2);
    g.rotate(90 * Math.PI/180);
    g.drawImage(img, -img.width/2, -img.height/2);
    _pt.bg = cv.toDataURL("image/jpeg", 0.92);
    _pt.bgChanged = true; _pt.bgClear = false;  // 旋转即新底图，保存时随模板上传
    renderPtStage();
    toast("底图已旋转 90°");
  };
  img.onerror = function(){ toast("底图旋转失败，请重试"); };
  // 已存模板的底图是 /uploads/... 路径（需 ?token=），新上传/已旋转的是 dataURL（不过鉴权）
  img.src = String(_pt.bg).startsWith("/") ? up(_pt.bg) : _pt.bg;
}
// 示例底图：优先 fetch `/ui/samples/*.png`（由 `scripts/gen_sample_bg.py` 生成的高质量空白单，
// 字体用 **OFL 开放授权**的 Noto Sans SC —— 原先那两张是微软雅黑渲染的，属商业字体产物）。
// ⚠️ 要改底图的样式/文字，**改 `scripts/gen_sample_bg.py` 的常量后重跑**，不要直接改图。
// 🔴 **必须走 `/ui`（应用自己的静态树，所有环境都挂）而 `不是` `/tools/*`**：`/tools` 是**开发工具面**
//    （`print-designer*.html` 原型设计器），2026-09-24 起**与生产剥离**（`static_ui.register(dev_tools=)`
//    ⇒ 生产环境不挂载）。原先这里 fetch `/tools/samples/*.png` ⇒ 生产下必然 404、**静默**降级成
//    canvas 画的粗糙底图（功能没坏、也没报错，只是底图变丑 —— 极难发现的那类缺陷）。
// fetch 失败（旧部署 / 资源缺失）时仍降级为 canvas 绘制（ptSampleBgFallback）。
function ptSampleBg(mode){
  const portrait = mode === "portrait";
  fetch(portrait ? "/ui/samples/supply-order-portrait.png" : "/ui/samples/transfer-landscape.png")
    .then(function(r){ if(!r.ok) throw 0; return r.blob(); })
    .then(function(b){
      const rd = new FileReader();
      rd.onload = function(){
        _pt.bg = rd.result; _pt.bgChanged = true; _pt.bgClear = false; _pt.orientation = mode;
        ptSegSync(); renderPtStage();
        toast("已载入" + (portrait ? "竖版" : "横版") + "示例底图（可再上传真实扫描件替换）");
      };
      rd.readAsDataURL(b);
    })
    .catch(function(){ ptSampleBgFallback(mode); });
}
function ptSampleBgFallback(mode){
  const portrait = mode === "portrait";
  const W = portrait ? 1240 : 1754, H = portrait ? 1754 : 1240;
  const cv = document.createElement("canvas"); cv.width = W; cv.height = H;
  const g = cv.getContext("2d");
  g.fillStyle = PCOLOR.panel; g.fillRect(0, 0, W, H);
  g.strokeStyle = PCOLOR.muted2; g.lineWidth = 3; g.fillStyle = PCOLOR.ink2;
  g.textAlign = "center"; g.font = "bold 58px sans-serif";
  g.fillText(portrait ? "供货下单单" : "供货移交单", W/2, portrait ? 100 : 90);
  g.font = "30px sans-serif"; g.fillStyle = PCOLOR.muted;
  g.fillText("合同号：＿＿＿＿＿＿", W/2, portrait ? 160 : 148);
  const qs = 120, qx = W - (portrait ? 90 : 80) - qs, qy = portrait ? 70 : 58;
  g.strokeRect(qx, qy, qs, qs); g.strokeRect(qx+6, qy+6, qs-12, qs-12);
  g.fillStyle = PCOLOR.muted2; g.font = "26px sans-serif"; g.fillText("二维码", qx+qs/2, qy+qs/2);
  if(portrait){
    const M = 90, L1 = 150, y0 = 250, rh = 78;
    const rows = ["单号","合同号","客户/甲方","物资编码","设备名称","品牌","规格","数量","下单日期","收货方","收货地址","备注"];
    let y = y0;
    rows.forEach((r, i)=>{
      const h = i === rows.length-1 ? 150 : rh;
      g.fillStyle = PCOLOR.surface2; g.fillRect(M, y, L1, h); g.strokeRect(M, y, L1, h);
      g.strokeRect(M+L1, y, W-M*2-L1, h);
      g.fillStyle = PCOLOR.muted3; g.font = "32px sans-serif"; g.textAlign = "left";
      g.fillText(r, M+24, y+h/2+10);
      y += h;
    });
  }else{
    const M = 80, y0 = 210, rh = 80;
    const cols = [["物资编码",150],["设备名称",340],["品牌",150],["规格",250],["数量",110],["序列号",200]];
    for(let i = 0; i < 5; i++){
      let x = M;
      cols.forEach(([name, w])=>{
        g.fillStyle = i === 0 ? PCOLOR.surface2 : PCOLOR.panel;
        g.fillRect(x, y0+rh*i, w, rh); g.strokeRect(x, y0+rh*i, w, rh);
        if(i === 0){ g.fillStyle = PCOLOR.muted3; g.font = "30px sans-serif"; g.textAlign = "left"; g.fillText(name, x+16, y0+rh/2+10); }
        x += w;
      });
    }
    const kv = [["移交日期",""],["从",""],["到",""],["经手人",""]];
    let ky = y0 + rh*5 + 30;
    kv.forEach(([name])=>{
      g.fillStyle = PCOLOR.surface2; g.fillRect(M, ky, 240, 70); g.strokeRect(M, ky, 240, 70);
      g.strokeRect(M+240, ky, 400, 70);
      g.fillStyle = PCOLOR.muted3; g.font = "30px sans-serif"; g.textAlign = "left";
      g.fillText(name, M+20, ky+35+10);
      ky += 90;
    });
  }
  _pt.bg = cv.toDataURL("image/jpeg", 0.9);
  _pt.bgChanged = true; _pt.bgClear = false; _pt.orientation = mode;
  ptSegSync(); renderPtStage();
  toast("已载入" + (portrait ? "竖版" : "横版") + "示例底图（降级绘制版）");
}
// 模板内预览打印：用示例数据叠印当前模板（二维码区显示占位，真实码在打印时生成）
function ptPreview(){
  if(!_pt.zones.length){ toast("请先画至少一个填写区域再预览"); return; }
  const orient = _pt.orientation === "landscape" ? " landscape" : "";
  let h = `<div class="ov-page${orient}">`;
  if(_pt.printBg && _pt.bg){
    const src = String(_pt.bg).startsWith("/") ? up(_pt.bg) : _pt.bg;
    h += `<img class="ov-bg" src="${src}" data-ev="error" data-act="hideSelf" data-args="[&quot;$el&quot;]" alt="底图">`;
  }
  _pt.zones.forEach((z, zi)=>{
    if(z.field === "_qr"){
      h += `<span class="ov-z qr-ph" data-z="${zi}"><span class="d-flex u-aic u-jcc u-h100p u-fs11 csel-ph u-tac">二维码<br>（打印时生成）</span></span>`;
    }else if(z.field === "_text"){
      h += `<span class="ov-z" data-z="${zi}">${esc(z.text||"")}</span>`;
    }else{
      h += `<span class="ov-z" data-z="${zi}">${esc(_ptSampleVal(z.field))}</span>`;
    }
  });
  h += "</div>";
  $("#printArea").innerHTML = h;
  applyZoneStyles($("#printArea"), _pt.zones);   // 逐区位置/字号走 CSSOM
  $("#printModal").classList.add("show");
}
// ---- 未保存草稿自动留存（localStorage，防抖） ----
const _PT_DRAFT_KEY = "ssr_pt_draft";
let _ptDraftTimer = null;
let _ptDraftRestored = false;   // 「本次进入模板编辑是否已恢复过草稿」——见 ptRestoreDraft 的注释
function ptDraft(){
  clearTimeout(_ptDraftTimer);
  _ptDraftTimer = setTimeout(function(){
    try{
      localStorage.setItem(_PT_DRAFT_KEY, JSON.stringify({
        form: _pt.form, content: _pt.content, orientation: _pt.orientation, printBg: _pt.printBg,
        bg: (_pt.bg && _pt.bg.length < 1500000) ? _pt.bg : null,  // 超大底图不存草稿（localStorage 5MB 限制）
        zones: _pt.zones, name: _pt.name || "", id: _pt.id || null, is_default: !!_pt.is_default,
      }));
    }catch(e){ /* 存储满等异常静默 */ }
  }, 600);
}
function ptClearDraft(){
  clearTimeout(_ptDraftTimer);
  try{ localStorage.removeItem(_PT_DRAFT_KEY); }catch(e){}
}
function ptRestoreDraft(){
  // ⚠️ 每次**进入「模板编辑」**只恢复一次。原先每次 renderPrintTemplateEdit 都恢复 ⇒
  //    切换「合同类型 / 打印内容」时，刚设好的 form/content/zones 会被**旧草稿**覆盖回去，
  //    表现为「切换打印内容页面没反应」（2026-09-28 使用者实测）。标志位在 renderPrintManage 里复位。
  if(_ptDraftRestored) return;
  _ptDraftRestored = true;
  try{
    const raw = localStorage.getItem(_PT_DRAFT_KEY);
    if(!raw) return;
    const d = JSON.parse(raw);
    if(!d || !d.form || !Array.isArray(d.zones)) return;
    _pt.form = d.form; _pt.content = d.content || _pt.content;
    _pt.orientation = d.orientation || "portrait"; _pt.printBg = !!d.printBg;
    _pt.bg = d.bg || null; _pt.zones = d.zones; _pt.name = d.name || "";
    _pt.id = d.id || null; _pt.is_default = !!d.is_default;
    _pt.sel = null; _pt.multi = [];
    toast("已恢复上次未保存的模板编辑草稿");
  }catch(e){}
}
function ptSegSync(){
  document.querySelectorAll("#pt_paper span").forEach(s=>s.classList.toggle("on", s.dataset.p === _pt.orientation));
  document.querySelectorAll("#pt_pbg span").forEach(s=>s.classList.toggle("on", s.dataset.pb === (_pt.printBg?"on":"off")));
  document.querySelectorAll("#pt_zoom span").forEach(s=>s.classList.toggle("on", Number(s.dataset.z) === Number(_pt.zoom || 1)));
  document.querySelectorAll("#pt_grid span").forEach(s=>s.classList.toggle("on", Number(s.dataset.g) === Number(_pt.grid || 0)));
  // 吸附底稿格线（R-0173）：开关**默认开**，故只把「关」当成显式值
  document.querySelectorAll("#pt_bgsnap span").forEach(s=>s.classList.toggle("on", s.dataset.bs === (_pt.bgSnap === false ? "off" : "on")));
}
function ptSegBind(){
  document.querySelectorAll("#pt_paper span").forEach(s=>s.addEventListener("click", function(){ _pt.orientation = s.dataset.p; ptSegSync(); renderPtStage(); }));
  document.querySelectorAll("#pt_pbg span").forEach(s=>s.addEventListener("click", function(){ _pt.printBg = s.dataset.pb === "on"; ptSegSync(); }));
  // 缩放：只改**显示尺寸**（区域存的百分比坐标不动 ⇒ 放大不改变套打位置）
  document.querySelectorAll("#pt_zoom span").forEach(s=>s.addEventListener("click", function(){
    _pt.zoom = Number(s.dataset.z) || 1; ptSegSync(); renderPtStage();
  }));
  // 画框网格吸附（mm；0 = 关）。⚠️ 它是**第二级**吸附，不改变原有的「页边/居中/区域边」吸附。
  document.querySelectorAll("#pt_grid span").forEach(s=>s.addEventListener("click", function(){
    _pt.grid = Number(s.dataset.g) || 0; ptSegSync();
  }));
  // 吸附底稿格线（R-0173）：与「网格吸附」并列的**独立**开关。
  //   ⚠️ 格线是**硬候选**（与页边/居中/区域边同级、比网格优先）⇒ 关掉它只是不再吸底稿，
  //      既有吸附与网格照旧；打开时若底图还没检测过 ⇒ 立刻补一次检测（否则要等下次重绘才生效）。
  document.querySelectorAll("#pt_bgsnap span").forEach(s=>s.addEventListener("click", function(){
    _pt.bgSnap = s.dataset.bs !== "off"; ptSegSync();
    if(_pt.bgSnap) ptEnsureBgLines();
  }));
}

/* ---- 画布：绘制/移动/缩放/吸附 ---- */
function ptStageEvents(){
  const st = document.getElementById("ptStage");
  if(!st) return;
  st.addEventListener("mousedown", function(e){
    const t = e.target;
    if(t && t.closest && t.closest(".pt-zone")) return;
    // 🔴 必须 `preventScroll`：`#ptStage` 带 `tabindex="0"`，而 `focus()` **默认会把元素滚进视野** ——
    //    放大（100%/150%/200%）后画布超出容器、出现滚动条 ⇒ 第一次点击时浏览器把整块画布滚进
    //    视野，观感就是「页面一飘」（使用者 2026-09-28 实测，且只在**第一次**点击时出现：聚焦后不再滚）。
    //    焦点仍要拿到（随后按 Delete/Backspace 删区域依赖它），只是不要顺带滚动。
    st.focus({ preventScroll: true });
    e.preventDefault();  // 阻止原生图片拖拽（底图 <img> 拖出拖影+禁止光标），保留自定义画框
    const r = st.getBoundingClientRect();
    const x = (e.clientX-r.left)/r.width*100, y = (e.clientY-r.top)/r.height*100;
    // 🔴 起点也要吸。使用者要的原话是「选好格子的左上角、再选右下角，**两个点**都自动吸附到底稿的格子点」——
    //    只在松手时吸的话，起点仍是手指落点 ⇒ 整个框带着偏差，放大后才看得出来。
    const o = _pt.zones.slice();                 // 拖拽期间区域集合不变 ⇒ 候选算一次即可
    const sx0 = ptSnapEdge(x, "x", o), sy0 = ptSnapEdge(y, "y", o);
    ptDrag = { type:"new", sx:e.clientX, sy:e.clientY, x:sx0, y:sy0, w:0, h:0, others:o, last:null };
    const g = document.createElement("div");
    g.className = "pt-zone"; g.style.cssText = `left:${sx0}%;top:${sy0}%;width:0;height:0`;
    st.appendChild(g); ptDrag.el = g;
    window.addEventListener("mousemove", ptOnMove);
    window.addEventListener("mouseup", ptOnUp);
  });
}
function startPtDrag(type, z, e){
  e.preventDefault(); e.stopPropagation();
  ptDrag = { type:type, z:z, sx:e.clientX, sy:e.clientY, o:{x:z.x,y:z.y,w:z.w,h:z.h} };
  window.addEventListener("mousemove", ptOnMove);
  window.addEventListener("mouseup", ptOnUp);
}
function ptOnMove(e){
  if(!ptDrag) return;
  const st = document.getElementById("ptStage");
  if(!st) return;
  const r = st.getBoundingClientRect();
  const dx = (e.clientX-ptDrag.sx)/r.width*100, dy = (e.clientY-ptDrag.sy)/r.height*100;
  if(ptDrag.type === "new"){
    // 四个角各吸一次（含底稿格线）⇒ 边拖边看到「吸附后」的结果，松手即定稿
    const cx = (e.clientX-r.left)/r.width*100, cy = (e.clientY-r.top)/r.height*100;
    const q = ptSnapNewRect(ptDrag.x, ptDrag.y, cx, cy, ptDrag.others);
    ptDrag.el.style.left = q.x+"%"; ptDrag.el.style.top = q.y+"%";
    ptDrag.el.style.width = q.w+"%"; ptDrag.el.style.height = q.h+"%";
    ptDrag.last = q;
  }else{
    const z = ptDrag.z, o = ptDrag.o;
    const others = _pt.zones.filter(x=>x !== z);
    if(ptDrag.type === "move"){
      z.x = ptSnap(clampP(o.x+dx), ptCands(z, others, "x"));
      z.y = ptSnap(clampP(o.y+dy), ptCands(z, others, "y"));
    }else{
      const w2 = clampP(o.w+dx);
      z.w = Math.max(1.5, ptSnap(z.x+w2, [100].concat(ptEdges(others,"x"), ptBgCands("x"))) - z.x);
      const h2 = clampP(o.h+dy);
      z.h = Math.max(1.5, ptSnap(z.y+h2, [100].concat(ptEdges(others,"y"), ptBgCands("y"))) - z.y);
    }
    renderPtStage();
  }
}
function ptOnUp(){
  if(ptDrag && ptDrag.type === "new"){
    const el = ptDrag.el;
    // 松手优先用**拖拽过程中已吸附**的结果（四角各吸一次，含底稿格线）；
    // 只点一下没拖动 ⇒ `last` 为空、DOM 里的宽高为 0 ⇒ 与改造前一致地被丢弃。
    const q = ptDrag.last || (function(){
      const f = v => parseFloat(v) || 0;
      return { x:f(el.style.left), y:f(el.style.top), w:f(el.style.width), h:f(el.style.height) };
    })();
    if(q.w >= 1.5 && q.h >= 1.5){
      const f = _ptAllFields()[0];
      // ⚠️ 保留**两位**小数：吸到底稿格线时坐标本身就是 2 位精度，只留 1 位等于把吸附结果又改掉了
      const s1 = v => Math.round(v * 100) / 100;
      const z = { field: f ? f.key : "_text", grp:0, text:"", qrFroms:null, fontSize:12, align:"left",
        x:s1(q.x), y:s1(q.y), w:s1(q.w), h:s1(q.h) };
      _pt.zones.push(z); _pt.sel = z; _pt.multi = [];
    }
    if(el && el.parentNode) el.parentNode.removeChild(el);
  }
  ptDrag = null;
  window.removeEventListener("mousemove", ptOnMove);
  window.removeEventListener("mouseup", ptOnUp);
  renderPtStage(); renderPtList(); renderPtProps();
}
function clampP(v){ return Math.max(0, Math.min(100, v)); }
/** 吸附容差（百分比，相对页面宽/高）—— 与既有实现一致，**不改手感**（使用者 2026-09-28：现有吸附不变）。 */
const PT_SNAP_TOL = 0.5;
/** 「画框网格吸附」步长（百分比）＝ 毫米 ÷ 页宽(mm) × 100；`_pt.grid` 为 0 时返回 0（关）。
    ⚠️ 用**页宽**换算（竖版 210mm / 横版 297mm）⇒ 选「5mm」时横、竖两向都真的是 5mm。 */
function ptGridStep(){
  const mm = Number(_pt.grid) || 0;
  if(mm <= 0) return 0;
  return mm / (_pt.orientation === "landscape" ? 297 : 210) * 100;
}
/** 单轴吸附：① 先走**原有的**硬候选（页边 / 居中 / 其它区域的边 / **底稿格线**）—— 命中即用，行为与改造前**逐字一致**；
    ② 全都没命中时才吸到**均匀网格**（`_pt.grid`，默认「关」⇒ 与改造前完全等价）。
    ⚠️ 顺序不可反：网格等距，任何位置距最近网格都 ≤ 半格 ⇒ 若先网格，「区域↔区域 / 区域↔格线」将永不生效。
    ⚠️ 用 `hit` 标志而不是比容差：候选距离**恰好等于容差**时（`d <= bd`）也算命中 —— 与旧实现一致。 */
function ptSnap(v, cands){
  let b = v, bd = PT_SNAP_TOL, hit = false;
  (cands || []).forEach(function(c){ const d = Math.abs(v - c); if(d <= bd){ bd = d; b = c; hit = true; } });
  if(hit) return b;
  const g = ptGridStep();
  if(g > 0){
    const t = Math.round(v / g) * g;
    if(Math.abs(v - t) <= g * 0.5) return Math.round(t * 100) / 100;
  }
  return b;
}
/* ---------- 吸附到底稿格线（R-0173，使用者要的是这个）----------
   要的效果：画填充区时「点左上角 → 再点右下角」，**两个角都自动吸到底稿上的格线交点**。
   底图是位图 ⇒ 从像素里**检测表格线**，位置换算成**百分比**缓存起来（`_pt.bgLines`）；
   吸附时它们与页边/居中/区域边是**同级硬候选**（同一容差内比距离、最近者胜）
   ⇒ 既吸得到底稿，又**不废弃原有吸附**。
   ⚠️ 检测只在**底图 / 纸张方向变化时**才跑（按指纹判），不在每次重绘时跑。

   🔴 「什么算一条线」的三重判据（缺一不可，2026-09-28 用真实底图像素标定过）：
     ① 占比：该列/行的"墨"像素 ≥ PT_BGLINE_MIN —— 线得**够长**；
     ② 簇宽：相邻命中列/行合成一条后，这一簇 ≤ PT_BGLINE_MAXW —— 线得**够细**
        （色块、实心方块、大号文字块一定很宽 ⇒ 被它挡掉）；
     ③ 连通：峰值处**最长连续**"墨"段 ≥ PT_BGLINE_RUN —— 线得**贯穿**
        （文字笔画是断续的短段，逐个都能过①，只有这一条能挡掉；少了它，表格里每个字
         都会变成一条竖向吸附线）。
   ⚠️ 阈值「多暗算墨」**不能写死**：本仓示例底图的线亮度实测 **167~189**（是浅灰细线，不是黑线），
      早先写死 160 会把它们**全部滤掉** ⇒ 检测为空、吸附静默失效 —— 正是使用者报的
      「加了吸附但测不出来」。改用 **Otsu 自动阈值**（见 `ptOtsu`）后白纸黑字、浅灰线、
      深色扫描件都吃得下，且不依赖具体灰度。 */
const PT_BGLINE_MIN = 0.05;    // ① 线长下限：暗像素占该轴 ≥5%
const PT_BGLINE_RUN = 0.08;    // ③ 最长连续暗段占该轴 ≥8%
const PT_BGLINE_MAXW = 1.2;    // ② 单条线最大宽度（占该轴百分比）
const PT_BGLINE_MAXN = 60;     // 兜底上限：照片类底图可能"到处都是线"，只留最密的若干条
const PT_LUM_CAP = [60, 220];  // Otsu 结果钳位：防病态图把"墨"判成全体 / 判成空集
const PT_DETECT_W = 700;       // 检测前把底图缩到这个宽度：提速，且 700px/210mm ≈ 3.3px/mm 足够定位

/** Otsu 自动阈值：把 256 级亮度直方图二分成"纸"与"墨"，使两类间方差最大。
    ⚠️ 不要换成「固定亮度阈值」或「最小值的一半」—— 前者吃不下浅色线（本仓示例底图实测踩过），
       后者遇到反色/深底图会整页判成墨。 */
function ptOtsu(hist){
  let total = 0, sumAll = 0;
  for(let i = 0; i < 256; i++){ total += hist[i]; sumAll += i * hist[i]; }
  if(!total) return 128;
  let wB = 0, sumB = 0, best = -1, th = 128;
  for(let t = 0; t < 256; t++){
    wB += hist[t];
    if(!wB) continue;
    const wF = total - wB;
    if(!wF) break;
    sumB += t * hist[t];
    const mB = sumB / wB, mF = (sumAll - sumB) / wF, dv = mB - mF;
    const v = wB * wF * dv * dv;
    if(v > best){ best = v; th = t; }
  }
  return th;
}
/** 0/1 序列里最长的连续 1 段长度 */
function ptRunLen(flags){
  let best = 0, cur = 0;
  for(let i = 0; i < flags.length; i++){ cur = flags[i] ? cur + 1 : 0; if(cur > best) best = cur; }
  return best;
}
/** 从「占比序列 + 最长连续段序列」里挑线（判据见上方注释）：
    相邻命中取**峰值**位置（线宽 1~3px 会被合成一条），宽度超限或不够贯穿的整簇丢弃。 */
function ptPickLines(scores, runs){
  const n = scores.length, keep = [];
  let i = 0;
  while(i < n){
    if(scores[i] >= PT_BGLINE_MIN){
      let j = i, best = i;
      while(j + 1 < n && scores[j + 1] >= PT_BGLINE_MIN){ if(scores[j + 1] > scores[best]) best = j + 1; j++; }
      const w = (j - i + 1) / n * 100;
      if(w <= PT_BGLINE_MAXW && (!runs || runs[best] >= PT_BGLINE_RUN)) keep.push({ p: (best + 0.5) / n, s: scores[best] });
      i = j + 1;
    } else i++;
  }
  if(keep.length > PT_BGLINE_MAXN){
    keep.sort(function(a, b){ return b.s - a.s; });
    keep.length = PT_BGLINE_MAXN;
    keep.sort(function(a, b){ return a.p - b.p; });
  }
  return keep.map(function(o){ return Math.round(o.p * 10000) / 100; });
}
/** 底图指纹：只要它不变就不重算检测。
    ⚠️ 必须**含纸张方向** —— 检测结果落库时已换算成「画面（A4 页框）百分比」，
       而竖/横版的画面长宽比不同 ⇒ 同一张底图换个方向换算基准就变了（不重算必然吸偏）。 */
function ptBgFingerprint(){
  const s = String(_pt.bg || "");
  return s ? (s.length + "|" + (_pt.orientation || "portrait") + "|" + s.slice(0, 48) + "|" + s.slice(-32)) : "";
}
/** 确保「底稿格线」已按当前底图检测过（幂等、可反复调用） */
function ptEnsureBgLines(){
  const fp = ptBgFingerprint();
  if(fp === _pt.bgKey && _pt.bgLines) return;          // 同一张底图 + 同一方向 ⇒ 用缓存
  _pt.bgKey = fp;
  _pt.bgLines = { xs: [], ys: [] };
  if(!fp) return;
  const im = new Image();
  im.onload = function(){
    try{
      const iw = im.naturalWidth || PT_DETECT_W, ih = im.naturalHeight || 1;
      // 检测用的小图：按宽度缩到 PT_DETECT_W 以内（提速；判线只看占比，与分辨率无关）
      const w = Math.max(1, Math.min(PT_DETECT_W, iw));
      const h = Math.max(1, Math.round(ih * w / iw));
      const cv = document.createElement("canvas");
      cv.width = w; cv.height = h;
      const ctx = cv.getContext("2d");
      ctx.drawImage(im, 0, 0, w, h);
      const d = ctx.getImageData(0, 0, w, h).data;
      const np = w * h;
      // ① 亮度直方图 → Otsu 定「多暗算墨」（不写死阈值，见上方注释）
      const lum = new Uint8Array(np), hist = new Array(256).fill(0);
      for(let p = 0, i = 0; p < np; p++, i += 4){
        const v = (0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]) | 0;
        lum[p] = v; hist[v]++;
      }
      const th = Math.max(PT_LUM_CAP[0], Math.min(PT_LUM_CAP[1], ptOtsu(hist)));
      const ink = new Uint8Array(np);
      for(let p = 0; p < np; p++) ink[p] = lum[p] < th ? 1 : 0;
      // ② 逐列 / 逐行算「墨占比」与「最长连续墨段」
      const colS = new Array(w).fill(0), colR = new Array(w).fill(0);
      const rowS = new Array(h).fill(0), rowR = new Array(h).fill(0);
      const seg = new Uint8Array(Math.max(w, h));
      for(let x = 0; x < w; x++){
        let c = 0;
        for(let y = 0; y < h; y++){ const v = ink[y * w + x]; seg[y] = v; c += v; }
        colS[x] = c / h; colR[x] = ptRunLen(seg.subarray(0, h)) / h;
      }
      for(let y = 0; y < h; y++){
        let c = 0, base = y * w;
        for(let x = 0; x < w; x++){ const v = ink[base + x]; seg[x] = v; c += v; }
        rowS[y] = c / w; rowR[y] = ptRunLen(seg.subarray(0, w)) / w;
      }
      // 🔴 检测出的是**底图自身**的百分比，而区域存的是**画面（A4 页框）**的百分比。
      //    底图以 `object-fit:contain` 装进页框 ⇒ 只有长宽比相同时两者才相等。
      //    必须按 contain 的留边换算：扫描件长宽比只要不是标准 A4，吸到的位置就**整体偏移**，
      //    偏移量能超过 0.5% 的吸附容差 ⇒ 使用者看到的就是「吸不准 / 吸不到」。
      const SW = _pt.orientation === "landscape" ? 297 : 210;
      const SH = _pt.orientation === "landscape" ? 210 : 297;
      const sc = Math.min(SW / iw, SH / ih);
      const dw = iw * sc, dh = ih * sc;
      const ox = (SW - dw) / 2, oy = (SH - dh) / 2;
      const toPgX = p => Math.round((ox + p / 100 * dw) / SW * 10000) / 100;
      const toPgY = p => Math.round((oy + p / 100 * dh) / SH * 10000) / 100;
      _pt.bgLines = { xs: ptPickLines(colS, colR).map(toPgX),
                      ys: ptPickLines(rowS, rowR).map(toPgY) };
    }catch(e){ _pt.bgLines = { xs: [], ys: [] }; }   // 取像素失败（跨域/异常图）⇒ 退化为"检测不到"
  };
  im.onerror = function(){ _pt.bgLines = { xs: [], ys: [] }; };   // 底图取不到 ⇒ 同样退化为"检测不到"
  im.src = String(_pt.bg).startsWith("/") ? up(_pt.bg) : _pt.bg;
}
/** 底稿线候选（按轴）。开关关掉 / 没检测到 ⇒ 返回空数组（吸附行为回到改造前） */
function ptBgCands(axis){
  if(_pt.bgSnap === false) return [];
  const g = _pt.bgLines || { xs: [], ys: [] };
  return axis === "x" ? g.xs : g.ys;
}
/** 「画新框」的单轴吸附：候选 = 页边(0/100) + 其它区域边 + **底稿格线**，结果钳进 [0,100]。
    与既有 `ptCands` 的差别：**不做「居中」候选** —— 画新框时宽高还没定，「居中」没有参照尺寸，
    列进去会让松手点莫名跳到 50%；页边与其它区域的边在改造前不参与画新框，这里补上是为了
    「精确对准底稿」+「与邻框对齐」，都属于加候选、不动原有手感。 */
function ptSnapEdge(v, axis, others){
  return clampP(ptSnap(v, [0, 100].concat(ptEdges(others || [], axis), ptBgCands(axis))));
}
/** 画新框：**四个角各吸一次** —— 拖拽起点（左上）与当前位置（右下）都吸到底稿格线交点 */
function ptSnapNewRect(x0, y0, x1, y1, others){
  const ax = ptSnapEdge(x0, "x", others), bx = ptSnapEdge(x1, "x", others);
  const ay = ptSnapEdge(y0, "y", others), by = ptSnapEdge(y1, "y", others);
  return { x: Math.min(ax, bx), y: Math.min(ay, by), w: Math.abs(bx - ax), h: Math.abs(by - ay) };
}
function ptCands(z, others, axis){ const size = axis==="x"?z.w:z.h; const c=[0, 100-size, (100-size)/2]; ptEdges(others, axis).forEach(v=>c.push(v)); ptBgCands(axis).forEach(v=>c.push(v)); return c; }
function ptEdges(zs, axis){ const a=[]; zs.forEach(o=>{ a.push(axis==="x"?o.x:o.y); a.push(axis==="x"?o.x+o.w:o.y+o.h); }); return a; }

function renderPtStage(){
  const st = document.getElementById("ptStage");
  if(!st) return;
  st.className = "pt-stage " + _pt.orientation;
  // 缩放档位走 `data-zoom` 属性（CSS 按属性选择器调 max-width）——只改**显示尺寸**，
  // 区域存的仍是百分比坐标 ⇒ 放大**不改变套打位置**，也**不影响保存的模板**。
  st.dataset.zoom = String(_pt.zoom || 1);
  // ⚠️ 重建前先记住滚动位置：放大后画布要滚动才能看全，而 `innerHTML = ""` 会让内容**瞬间塌陷**
  //    ⇒ 滚动位置可能被钳回 0，观感同样是「页面一飘」（2026-09-28 与 focus 那条一起修）。
  const _wrap = st.closest(".pt-stage-wrap");
  const _sl = _wrap ? _wrap.scrollLeft : 0, _stt = _wrap ? _wrap.scrollTop : 0;
  st.replaceChildren();
  // 底稿格线检测：只在**底图 / 纸张方向变化**时真跑（见 ptEnsureBgLines 的指纹守卫）⇒ 可放心每次重绘都调。
  // ⚠️ 必须**无条件**调用（包括「清空底图」）：否则 `_pt.bgLines` 会留着上一张底图的线，吸附继续往空气里吸。
  ptEnsureBgLines();
  if(_pt.bg){
    const im = document.createElement("img");
    // 已存模板的底图是 /uploads/... 路径（需 ?token= 鉴权）；刚上传的是 dataURL（不过鉴权）
    im.src = String(_pt.bg).startsWith("/") ? up(_pt.bg) : _pt.bg;
    im.className = "pt-bg"; im.alt = "底图";
    im.onerror = function(){ im.style.display = "none"; };
    st.appendChild(im);
  }
  _pt.zones.forEach(z=>st.appendChild(makePtZone(z)));
  if(_wrap){ _wrap.scrollLeft = _sl; _wrap.scrollTop = _stt; }   // 还原滚动位置（见上方注释）
  ptDraft();  // 任何画布重绘即视为有改动 → 防抖保存未保存草稿
}
function makePtZone(z){
  const el = document.createElement("div");
  el.className = "pt-zone" + (z === _pt.sel || _pt.multi.indexOf(z) >= 0 ? " sel" : "");
  el.style.cssText = `left:${z.x}%;top:${z.y}%;width:${z.w}%;height:${z.h}%`;
  let tag, body;
  if(z.field === "_qr"){
    tag = "二维码";
    body = `<span class="zt u-fs11">固定内容·打印时生成</span>`;
  }else if(z.field === "_text"){
    tag = z.text || "自定义";
    body = `<span class="zt">${esc(z.text||"")}</span>`;
  }else{
    tag = _ptZoneTag(z);   // 带归属前缀（如「记录2 · 数量」）—— 防错位的**可见抓手**
    body = `<span class="zt">${esc(_ptSampleVal(z.field))}</span>`;
  }
  // 序号（与左侧区域列表同号）—— 解决「多个区域字段同名时，列表行与画布上哪一个对不上」的问题
  el.innerHTML = `<span class="zn">${_pt.zones.indexOf(z) + 1} · ${esc(tag)}</span>${body}<span class="zr"></span>`;
  // 逐区字号/对齐是数据（见 applyZoneStyles 的注释）⇒ 走 CSSOM，不拼内联 style
  const _zt = el.querySelector(".zt");
  if(_zt && z.field !== "_qr"){
    if(z.fontSize != null) _zt.style.fontSize = z.fontSize + "pt";
    if(z.align) _zt.style.textAlign = z.align;
  }
  el.addEventListener("mousedown", function(e){
    if(e.target.classList.contains("zr")) return;
    // 在画布上点某个区域 = **只选它**（勾选态与之一致；避免「列表里勾了 8 个、顺手点一下画布，
    // 属性面板突然从批量跳成单区」这种来回跳）
    _pt.sel = z; _pt.multi = [z]; renderPtList(); renderPtProps();
    startPtDrag("move", z, e);
  });
  el.querySelector(".zr").addEventListener("mousedown", function(e){ startPtDrag("resize", z, e); });
  return el;
}

/* ---- 区域列表 ---- */
function renderPtList(){
  const box = document.getElementById("pt_zoneList");
  if(!box) return;
  box.replaceChildren();
  const grps = _ptGrpList();
  const mk = (z, i)=>{
    let tag;
    if(z.field === "_qr") tag = "二维码·固定";
    else if(z.field === "_text") tag = z.text || "自定义文本";
    else { tag = _ptZoneTag(z); }
    const d = document.createElement("div");
    d.className = "pt-zitem" + (z === _pt.sel || _pt.multi.indexOf(z) >= 0 ? " on" : "");
    d.innerHTML = `<span class="ix">${i + 1}</span><input type="checkbox" class="chk" ${_pt.multi.indexOf(z)>=0?"checked":""}><span class="nm">${esc(tag)}</span><span class="del" title="删除">×</span>`;
    d.addEventListener("click", function(e){
      if(e.target.classList.contains("del")){
        _pt.zones.splice(i,1);
        if(_pt.sel === z) _pt.sel = null;
        const mi = _pt.multi.indexOf(z); if(mi >= 0) _pt.multi.splice(mi,1);
        renderPtStage(); renderPtList(); renderPtProps(); return;
      }
      // 点**整行任意位置**即切换勾选 —— 不必精确点中那个小复选框（使用者 2026-09-28 反馈「太难了」）。
      // 属性面板跟着走：勾 ≥2 个出批量设置，勾 1 个/点谁就编辑谁。
      const mi = _pt.multi.indexOf(z);
      if(mi >= 0) _pt.multi.splice(mi, 1); else _pt.multi.push(z);
      _pt.sel = z;
      renderPtList(); renderPtProps();
    });
    box.appendChild(d);
  };
  // **按组分段**显示（未分组在最前）：这样「这几个是一组」一眼可见，也正是使用者要的心智模型。
  const rows = _pt.zones.map((z, i)=>({ z, i }));
  const seg = (title, list)=>{
    if(!list.length) return;
    const h = document.createElement("div");
    h.className = "pt-grp-h";
    h.textContent = title;
    box.appendChild(h);
    list.forEach(r=>mk(r.z, r.i));
  };
  seg("未分组（打印时按第 1 条）", rows.filter(r=>_ptGrp(r.z) === 0));
  grps.forEach(g=>{
    const list = rows.filter(r=>_ptGrp(r.z) === g);
    seg("第 " + (grps.indexOf(g) + 1) + " 组 · " + list.length + " 个区域", list);
  });
  const cnt = document.getElementById("pt_selCount");
  if(cnt) cnt.textContent = "已选 " + _pt.multi.length + " 个";
}

/* ---- 属性面板 ---- */
function renderPtProps(){
  const box = document.getElementById("ptProps");
  if(!box) return;
  if(_pt.multi && _pt.multi.length >= 2){ ptBatchProps(box); return; }
  if(_pt.multi && _pt.multi.length === 1) _pt.sel = _pt.multi[0];
  if(!_pt.sel){
    box.innerHTML = `<div class="muted u-fs12">在底图上拖拽画区域，或点左侧列表里的区域行，在此编辑字段绑定、字号与对齐。<br>左侧勾选 2 个以上区域可<b>批量设置</b>。</div>`;
    return;
  }
  const z = _pt.sel;
  let opts = _ptAllFields().map(f=>`<option value="${f.key}" ${z.field===f.key?"selected":""}>${esc(f.label)}</option>`).join("");
  opts += `<option value="_text" ${z.field==="_text"?"selected":""}>自定义文本（固定内容）</option>`;
  opts += `<option value="_qr" ${z.field==="_qr"?"selected":""}>二维码（固定内容，打印时生成）</option>`;
  const customOn = z.field === "_text";
  const _gi = _ptGrpIndex(z);
  box.innerHTML = `
    <div class="u-mb8"><label class="u-fs12 c-muted d-b u-mb4">绑定字段</label>
      <select id="ptf_field" class="w100">${opts}</select></div>
    <div class="u-fs12 c-muted u-mb8">分组：<b>${_gi ? ("第 " + _gi + " 组") : "未分组（打印时按第 1 条）"}</b>
      —— 分组在左侧「已画区域」里<b>勾选后</b>操作，与字段绑定无关</div>
    <div class="lb-meta-edit u-dn" id="ptf_text"><label class="u-fs12 c-muted d-b u-mb4">固定文本内容</label>
      <input type="text" id="ptf_textin" value="${escA(z.text||"")}" class="w100 u-bbb"></div>
    <div class="lb-meta-edit u-dn" id="ptf_qr"><label class="u-fs12 c-muted d-b u-mb4">二维码内容（系统固定）</label>
      <div class="u-fs12 u-lh16 c-muted">合同号 ｜ 单号 ｜ 打印账号 ｜ 打印时间 ｜ 随机码<br>带防伪签名，打印时自动生成并记录日志</div></div>
    ${z.field === "_qr" ? "" : `
    <div class="d-flex u-row-center u-fs12 u-my8"><span>字号(pt)</span>
      <input type="range" id="ptf_font" min="6" max="36" step="1" class="fx1" value="${z.fontSize}"><span id="ptf_fontv">${z.fontSize}pt</span></div>
    <div class="u-fs12 c-muted u-mv6-4" >对齐</div>
    <div class="pt-seg" id="ptf_align"><span data-a="left">左</span><span data-a="center">中</span><span data-a="right">右</span></div>`}
    <div class="d-flex u-row u-mt10 u-gap6">
      <button class="sm ghost c-bad" data-act="Print.ptDelZone">删除区域</button>
      <button class="sm ghost" data-act="Print.ptCopyZone">复制区域</button></div>
    <div class="muted u-fs11 u-mt8 u-lh16">位置 ${Math.round(z.x*10)/10}%,${Math.round(z.y*10)/10}%；尺寸 ${Math.round(z.w*10)/10}×${Math.round(z.h*10)/10}%。拖动虚线框移动、拖右下角小方块缩放（自动吸附对齐）。</div>`;
  // 渲染后显式控制显隐（避免内联三元产出重复 style 属性导致 display 失效）
  document.getElementById("ptf_text").style.display = customOn ? "" : "none";
  document.getElementById("ptf_qr").style.display = z.field === "_qr" ? "" : "none";
  document.getElementById("ptf_field").addEventListener("change", function(e){
    z.field = e.target.value;
    renderPtProps(); renderPtStage(); renderPtList();
  });
  document.getElementById("ptf_textin").addEventListener("input", function(e){ z.text = e.target.value; renderPtStage(); renderPtList(); });
  if(z.field !== "_qr"){  // 二维码区域无字号/对齐（按区域铺满），不渲染相关控件
    document.querySelectorAll("#ptf_align span").forEach(s=>s.classList.toggle("on", s.dataset.a === z.align));
    document.getElementById("ptf_font").addEventListener("input", function(e){ z.fontSize = +e.target.value; document.getElementById("ptf_fontv").textContent = z.fontSize+"pt"; renderPtStage(); });
    document.querySelectorAll("#ptf_align span").forEach(s=>s.addEventListener("click", function(){ z.align = s.dataset.a; renderPtProps(); renderPtStage(); }));
  }
}
function ptBatchProps(box){
  const n = _pt.multi.length, f = _pt.multi[0];
  let opts = _ptAllFields().map(x=>`<option value="${x.key}" ${f.field===x.key?"selected":""}>${esc(x.label)}</option>`).join("");
  opts += `<option value="_text" ${f.field==="_text"?"selected":""}>自定义文本</option>`;
  opts += `<option value="_qr" ${f.field==="_qr"?"selected":""}>二维码</option>`;
  box.innerHTML = `
    <div class="u-fs12 u-my8">已选中 <b>${n}</b> 个区域，以下设置应用到全部选中区域。</div>
    <div ><label class="u-fs12 c-muted d-b u-mb4">批量绑定字段</label>
      <select id="ptb_field" class="w100">${opts}</select></div>
    <div class="d-flex u-row-center u-fs12 u-my8"><span>字号(pt)</span>
      <input type="range" id="ptb_font" min="6" max="36" step="1" class="fx1" value="${f.fontSize}"><span id="ptb_fontv">${f.fontSize}pt</span></div>
    <div class="u-fs12 c-muted u-mv6-4" >对齐</div>
    <div class="pt-seg" id="ptb_align"><span data-a="left">左</span><span data-a="center">中</span><span data-a="right">右</span></div>
    <button class="sm ghost u-mt10" data-act="Print.clearMulti">取消多选</button>`;
  document.querySelectorAll("#ptb_align span").forEach(s=>s.classList.toggle("on", s.dataset.a === f.align));
  const apply = fn=>{ _pt.multi.forEach(z=>fn(z)); renderPtStage(); renderPtList(); };
  document.getElementById("ptb_field").addEventListener("change", function(e){
    apply(z=>{ z.field = e.target.value; });
  });
  document.getElementById("ptb_font").addEventListener("input", function(e){
    const v = +e.target.value; document.getElementById("ptb_fontv").textContent = v+"pt";
    apply(z=>z.fontSize = v);
  });
  document.querySelectorAll("#ptb_align span").forEach(s=>s.addEventListener("click", function(){
    apply(z=>z.align = s.dataset.a);
    document.querySelectorAll("#ptb_align span").forEach(x=>x.classList.toggle("on", x.dataset.a === s.dataset.a));
  }));
}
function ptDelZone(){
  if(_pt.multi.length){
    _pt.multi.forEach(z=>{ const i=_pt.zones.indexOf(z); if(i>=0) _pt.zones.splice(i,1); });
    _pt.multi = [];
  }else if(_pt.sel){
    const i = _pt.zones.indexOf(_pt.sel); if(i>=0) _pt.zones.splice(i,1);
    _pt.sel = null;
  }
  renderPtStage(); renderPtList(); renderPtProps();
}
function ptCopyZone(){
  if(!_pt.sel) return;
  // structuredClone：区域对象是纯数据（字段/坐标/字号/对齐，见 ptAddZone 的字面量），
  // 用原生深拷贝替代 JSON 往返。⚠️ 若将来往 zone 上挂 DOM 节点或函数，这里会抛 DataCloneError
  // （JSON 往返则会**静默**丢掉它们）—— 那属于设计变更，必须同时改这里。
  const c = structuredClone(_pt.sel);
  c.x = Math.min(95, c.x+3); c.y = Math.min(95, c.y+3);
  _pt.zones.push(c); _pt.sel = c; _pt.multi = [];
  renderPtStage(); renderPtList(); renderPtProps();
}
// 模板编辑：Delete/Backspace 删除选中（或多选）区域。
// 注意：keydown 的 e.target 是「当前焦点元素」而非鼠标最后点击的元素；画布 div 不可聚焦，
// 点击画布后焦点常停留在之前操作过的 select/input 上。故用 activeElement 判断，
// 只在真正打字输入（INPUT/TEXTAREA）时拦截；select 不消费 Delete 键，放行安全。
document.addEventListener("keydown", function(e){
  if(e.key !== "Delete" && e.key !== "Backspace") return;
  const st = document.getElementById("ptStage");
  if(!st) return;  // 仅模板编辑可见时生效
  const ae = document.activeElement;
  if(ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" || ae.isContentEditable)) return;
  if(_pt.sel || _pt.multi.length){ e.preventDefault(); ptDelZone(); }
});
// 方向键**微调**（R-0173）：选中区域后 ← → ↑ ↓ 精确移动 **0.1%**，按住 Shift 移 1% ——
// 「精确对准底稿」时比鼠标拖稳得多（拖拽受手抖与屏幕像素限制）。
// ⚠️ 与上一段同款防护：焦点在输入框/文本域里时**不拦**，否则在搜索框里按方向键会挪动画布上的框。
document.addEventListener("keydown", function(e){
  const AXIS = { ArrowLeft: ["x", -1], ArrowRight: ["x", 1], ArrowUp: ["y", -1], ArrowDown: ["y", 1] };
  const a = AXIS[e.key];
  if(!a) return;
  const st = document.getElementById("ptStage");
  if(!st) return;                                        // 仅模板编辑可见时生效
  const ae = document.activeElement;
  if(ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" || ae.isContentEditable)) return;
  const targets = _pt.multi.length ? _pt.multi.slice() : (_pt.sel ? [_pt.sel] : []);
  if(!targets.length) return;
  e.preventDefault();
  const d = (e.shiftKey ? 1 : 0.1) * a[1];
  targets.forEach(z=>{ z[a[0]] = Math.round(clampP(z[a[0]] + d) * 10) / 10; });
  renderPtStage(); renderPtList(); renderPtProps();
});

// ESC 关闭打印弹窗的监听已随 `closePrintModal` 迁到 common.js（同一份约定：
// 仅 × / 关闭 / 打印 / ESC 可关闭，点击遮罩不关闭）—— 此处不再重复注册，避免两套实现漂移。
// ⚠️ 这里原先有一行「自实现的确认弹窗（Promise 化），替代原生 confirm()」的注释，
//   但**下面并没有任何函数** —— 迁移意图写了、代码从未落地。
//   ⇒ 审计 P6 D-1（2026-10-03）改用**全项目标准** `confirmDialog` / `promptDialog`
//     （common.js，10+ 处调用点；其中 `promptDialog` 是本次为替换 `prompt()` 新增的）。
//   ⇒ 不要再在 print.js 里另起一套弹窗实现。

/** 把**勾选的区域**归为一组（新建一组，组号 = 当前最大组号 + 1）。
    ⚠️ 这是**纯组织动作**，与字段绑定无关 —— 同一组里的区域本来就绑不同字段（一个格子里的单号/设备/数量各不同）。
    至少要勾 2 个：单个区域成组没有意义（它自己就取第 1 条）。 */
function ptGroupSelected(){
  const sel = _pt.multi.slice();
  if(sel.length < 2){ toast("请先在左侧勾选 2 个以上区域，再点「归为一组」"); return; }
  const g = _ptNextGrp();
  sel.forEach(z=>{ z.grp = g; });
  _pt.multi = []; _pt.sel = null;
  renderPtStage(); renderPtList(); renderPtProps();
  toast("已归为第 " + _ptGrpIndex({ grp: g }) + " 组（" + sel.length + " 个区域）", true);
}
/** 把勾选（或当前选中）的区域**移出分组** —— 该区域回到「未分组」，打印时按第 1 条取数 */
function ptUngroup(){
  const sel = _pt.multi.length ? _pt.multi.slice() : (_pt.sel ? [_pt.sel] : []);
  if(!sel.length){ toast("请先勾选要移出分组的区域"); return; }
  sel.forEach(z=>{ z.grp = 0; });
  _pt.multi = []; _pt.sel = null;
  renderPtStage(); renderPtList(); renderPtProps();
  toast("已移出分组", true);
}
function clearMulti(){ _pt.multi = []; renderPtProps(); renderPtList(); }

  /* ============================== 仓库单据打印（R-0264，2026-11-08） ==============================
   合同域的到货/移交/签收都有打印入口，仓库作业现场同样需要纸单据（收货单、领料单、
   调拨单、盘点表）签字留档 —— 此前 warehouse.js 里 Print 相关调用零命中。

   口径：
   - **与过账后数据一致**：直接打 `GET /warehouse/.../{id}` 的当前值，不另算；
     草稿也能打（预览用），但抬头会标明状态，避免把草稿当已过账凭证。
   - 复用 `#printModal` + `#printArea` 与既有 `pri-*` 机制；明细表用 `wpri-*`
     （`.pri-th` 写死 110px 宽，套多列会变形）。
   - 签字栏用全角下划线（打印稳定，不依赖额外样式）。
*/
const _WH_DOC_TITLE = {
  inbound: "入库单", outbound: "出库单", transfer: "调拨单", stocktake: "盘点表",
};
const _WH_DOC_STATUS = {
  draft: "草稿", posted: "已过账", void: "已作废",
  shipped: "在途", received: "已接收",
  counting: "初盘中", recheck: "待复盘",
};
function _whDt(v){ return v ? global.fmtDt(v) : "—"; }
/** 仓库枚举字典（业务类型标签）——懒加载一次，失败不影响打印（回落原始值）。 */
let _whMetaCache = null;
async function _whMeta(){
  if(_whMetaCache) return _whMetaCache;
  try { _whMetaCache = await api("/warehouse/meta"); } catch(e){ _whMetaCache = null; }
  return _whMetaCache;
}
function _whLabel(meta, key, val){
  const hit = ((meta && meta[key]) || []).find(x => x.value === val);
  return hit ? hit.label : (val || "");
}
function _whQty(v){ return (v == null || v === "") ? "—" : Number(v).toLocaleString("zh-CN",{maximumFractionDigits:4}); }
function _whMoney(v){ return "¥" + Number(v||0).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2}); }
const _WH_BLANK = "＿＿＿＿＿＿";

/** 明细表的统一外壳：表头数组 + 行数组（每行已是 `<td>` 串）。 */
function _whTable(headers, rows){
  return `<table class="w100 u-bcol u-mt8"><thead><tr>` +
    headers.map(h=>`<th class="wpri-h">${esc(h)}</th>`).join("") +
    `</tr></thead><tbody>${rows || `<tr><td class="wpri-c" colspan="${headers.length}">（无明细）</td></tr>`}</tbody></table>`;
}

async function printWarehouseDoc(kind, id){
  const url = {
    inbound: `/warehouse/inbound/${id}`,
    outbound: `/warehouse/outbound/${id}`,
    transfer: `/warehouse/transfers/${id}`,
    stocktake: `/warehouse/stocktakes/${id}`,
  }[kind];
  if(!url){ toast("不支持的仓库单据类型"); return; }
  let d;
  try { d = await api(url); } catch(e){ toast("单据加载失败：" + e.message); return; }

  const title = _WH_DOC_TITLE[kind] || "仓库单据";
  const st = _WH_DOC_STATUS[d.status] || d.status || "";
  const meta = await _whMeta();
  const bizLabel = _whLabel(meta, kind === "outbound" ? "outbound_biz_types" : "inbound_biz_types", d.biz_type);
  // 信息表固定 4 列（label/value/label/value）：只有一对时用 colspan=3 补齐，
  // 否则表格会按内容自适应、右边留一排空边框（实测很丑）。
  const metaRow = (label, val, label2, val2) => `<tr><th class="pri-th">${label}</th>` +
    (label2
      ? `<td class="pri-td">${val}</td><th class="pri-th">${label2}</th><td class="pri-td">${val2}</td>`
      : `<td class="pri-td" colspan="3">${val}</td>`) + `</tr>`;
  const head = `
    <div class="wpri-doc">${esc(title)}</div>
    <table class="w100 u-bcol"><tbody>
      ${metaRow("单号", esc(d.order_no || ""), "状态", esc(st))}
      ${metaRow("仓库", esc(kind === "transfer"
          ? ((d.from_warehouse_name || "") + " → " + (d.to_warehouse_name || ""))
          : (d.warehouse_name || "")))}
      ${metaRow("日期", esc(kind === "stocktake" ? _whDt(d.counted_at || d.created_at)
          : kind === "transfer" ? _whDt(d.shipped_at || d.created_at)
          : _whDt(d.posted_at || d.created_at)))}
      ${kind === "inbound" ? metaRow("业务 / 供应商",
          esc(bizLabel || d.biz_type || "") + " · " + esc(d.supplier_name || "—") +
          (d.source_no ? " · 来源 " + esc(d.source_no) : "")) : ""}
      ${kind === "outbound" ? metaRow("业务 / 领用人",
          esc(bizLabel || d.biz_type || "") + " · " + esc(d.recipient || "—") +
          (d.to_customer_name ? " · 客户 " + esc(d.to_customer_name) : "") +
          (d.delivery_address ? " · 送至 " + esc(d.delivery_address) : "")) : ""}
      ${kind === "transfer" ? metaRow("类型 / 来源单号",
          esc({ procurement: "采购入库", delivery: "供货移交", transfer: "仓库调拨" }[d.movement_type] ||
              d.movement_type || "调拨") + " · " + esc(d.source_no || "—")) : ""}
      ${kind === "stocktake" ? metaRow("范围", d.scope_type === "all" ? "全仓" : "按物料") : ""}
    </tbody></table>`;

  let table = "";
  if(kind === "inbound" || kind === "outbound"){
    const priceLabel = kind === "inbound" ? "单价" : "成本单价";
    const rows = (d.items || []).map((x, i) => `<tr>
      <td class="wpri-c">${i + 1}</td>
      <td class="wpri-c">${esc(x.material_code || "")}</td>
      <td class="wpri-c">${esc(x.material_name || "")}</td>
      <td class="wpri-c">${esc(x.location_code || "—")}</td>
      <td class="wpri-c u-tar">${_whQty(x.qty)} ${esc(x.unit || "")}</td>
      <td class="wpri-c u-tar">${_whMoney(x[priceLabel === "单价" ? "unit_price" : "unit_cost"])}</td>
      <td class="wpri-c u-tar">${_whMoney(x.amount)}</td>
      <td class="wpri-c">${esc(x.remark || "")}</td></tr>`).join("");
    table = _whTable(["#","物资编码","设备名称","库位","数量",priceLabel,"金额","备注"], rows);
  } else if(kind === "transfer"){
    const rows = (d.items || []).map((x, i) => `<tr>
      <td class="wpri-c">${i + 1}</td>
      <td class="wpri-c">${esc(x.material_code || "")}</td>
      <td class="wpri-c">${esc(x.material_name || "")}</td>
      <td class="wpri-c">${esc(x.from_location_code || "—")}</td>
      <td class="wpri-c">${esc(x.to_location_code || "—")}</td>
      <td class="wpri-c u-tar">${_whQty(x.qty)} ${esc(x.unit || "")}</td>
      <td class="wpri-c u-tar">${_whMoney(x.amount)}</td>
      <td class="wpri-c">${esc(x.remark || "")}</td></tr>`).join("");
    table = _whTable(["#","物资编码","设备名称","调出库位","调入库位","数量","成本金额","备注"], rows);
  } else {
    // 盘点表（2026-12-03 R-0291 P3）：库里没有「实盘数量 / 实盘编码」两列 ——
    //   现场核对时必须能手写这两项，否则打印出来的单子只能看、不能记。
    //   ⚠️ 这两列**刻意留空**，不要填系统值：填了现场就没地方写，且会让人误以为已经盘过。
    const rows = (d.items || []).map((x, i) => `<tr>
      <td class="wpri-c">${i + 1}</td>
      <td class="wpri-c">${esc(x.material_code || "")}</td>
      <td class="wpri-c">${esc(x.material_name || "")}</td>
      <td class="wpri-c">${esc(x.location_code || "—")}</td>
      <td class="wpri-c u-tar">${_whQty(x.book_qty)}</td>
      <td class="wpri-c"></td>
      <td class="wpri-c"></td>
      <td class="wpri-c u-tar">${_whQty(x.count_qty)}</td>
      <td class="wpri-c u-tar">${_whQty(x.recheck_qty)}</td>
      <td class="wpri-c u-tar">${_whQty(x.final_qty)}</td>
      <td class="wpri-c u-tar">${(Number(x.diff_qty) > 0 ? "+" : "") + _whQty(x.diff_qty)}</td>
      <td class="wpri-c u-tar">${_whMoney(x.diff_amount)}</td>
      <td class="wpri-c">${esc(x.diff_reason || "")}</td></tr>`).join("");
    table = _whTable(
      ["#","物资编码","设备名称","库位","账面","实盘量","实盘编码","初盘","复盘","最终","差异","差异金额","原因"],
      rows
    );
  }

  const total = kind === "stocktake"
    ? `共 ${(d.items || []).length} 项 · 差异 ${(d.items || []).filter(x => Number(x.diff_qty) !== 0).length} 项`
    : `合计数量 ${_whQty(d.total_qty)} · 合计金额 ${_whMoney(d.total_amount)}`;
  // 签字栏：四列等分（单行拼起来在 780px 里会被挤成两段，实测很难看）
  const signCols = kind === "outbound" ? ["制单人", "仓管员", "领用人/收货人", "日期"]
    : kind === "transfer" ? ["制单人", "调出仓管", "调入仓管", "日期"]
      : kind === "stocktake" ? ["盘点人", "复盘人", "仓管审核", "日期"]
        : ["制单人", "仓管员", "交货人", "日期"];
  const sign = `<table class="w100"><tbody><tr>` +
    signCols.map(c => `<td class="u-fs12">${c}：${_WH_BLANK}</td>`).join("") +
    `</tr></tbody></table>`;

  $("#printArea").innerHTML = head +
    `<div class="muted u-fs12 u-mt8">${esc(total)}</div>` +
    table +
    (d.remark ? `<div class="u-fs12 u-mt6">备注：${esc(d.remark)}</div>` : "") +
    `<div class="wpri-sign u-mt12">${sign}</div>`;  $("#printModal").classList.add("show");
}

  // F5-10：登出复位（auth.logout 调用）—— 打印管理/模板编辑会话态 + localStorage 模板草稿（跨账号残留）。
  global.PrintReset = function () {
    _printTab = "print";
    _pr = { form:"supply", cid:null, content:"order", recordId:null, tplId:"default",
      contracts:[], contractsForm:null, contract:null, records:[], recordIds:[], recLabels:[], recQ:"", cidQ:"",
      page:1, pageTotal:1, templates:[], data:{}, pendingNav:null };
    _pt = { form:"supply", content:"order", tpls:[], tplKey:null, id:null, name:"", is_default:false,
      orientation:"portrait", printBg:false, bg:null, bgChanged:false, bgClear:false,
      zones:[], sel:null, multi:[], zoom:1, grid:0,
      bgSnap:true, bgLines:null, bgKey:"" };
    _ptDraftRestored = false;
    ptClearDraft();
  };

  global.Print = {
    closePrintModal,
    printSupplyOrder,
    printTransfer,
    printSignoff,
    printWarehouseDoc,     // R-0264：仓库单据（入库/出库/调拨/盘点）
    _WH_DOC_TITLE,
    _loadQtyAdjustList,
    _loadTaxAdjustList,
    _printData,
    _printDataMulti,
    PRINT_DEFS,           // 打印内容定义表（字段/标题/单号键/shared 清单）—— 供 e2e 断言取用
    renderPrintManage,
    openPrintLogs,
    setPrintTab,
    renderPrintSub,
    pfFormChange,
    pfCidChange,
    pfRecSelect,
    pfContentChange,
    pfRecAll,
    pfRecNone,
    pfTplChange,
    renderPrintPreview,
    overlayHtml,
    defaultHtml,
    doPrintCurrent,
    gotoPrint,
    _ptAllFields,
    _ptSampleVal,
    renderPrintTemplateEdit,
    ptRefreshTpls,
    ptTplLoad,
    ptNew,
    ptSave,
    ptDelete,
    ptToggleActive,
    _pfSyncPrintBtn,
    ptFormChange,
    ptContentChange,
    ptLoadBg,
    ptClearBg,
    ptRotateBg,
    ptSampleBg,
    ptSampleBgFallback,
    ptPreview,
    ptDraft,
    ptClearDraft,
    ptRestoreDraft,
    ptSegSync,
    ptSegBind,
    ptStageEvents,
    startPtDrag,
    ptOnMove,
    ptOnUp,
    clampP,
    ptSnap,
    ptCands,
    ptEdges,
    ptPickLines,
    ptOtsu,
    ptRunLen,
    ptEnsureBgLines,
    ptBgCands,
    ptSnapEdge,
    ptSnapNewRect,
    renderPtStage,
    makePtZone,
    renderPtList,
    renderPtProps,
    ptBatchProps,
    ptDelZone,
    ptCopyZone,
    ptGroupSelected,
    ptUngroup,
    clearMulti
  };
})(window);
