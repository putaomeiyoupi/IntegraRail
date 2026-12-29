(function (global) {
  'use strict';
function _traceItemLabel(it, contractNo){
  if(!it) return "—";
  return `#${it.id} · ${esc(contractNo||"—")} · ${esc(it.material_code||"—")} ${esc(it.name||"—")} · 计划${fmt(it.planned_qty)}${esc(it.unit||"—")}`;
}
function _traceTable(rows, headers){
  let h=`<table><thead><tr>${headers.map(x=>`<th>${esc(x)}</th>`).join("")}</tr></thead><tbody>`;
  rows.forEach(r=>{h+=`<tr>${r.map(c=>`<td>${c}</td>`).join("")}</tr>`;});
  h+=`</tbody></table>`;
  return h;
}
function _traceKv(k,v){return `<b>${esc(k)}</b><span>${v}</span>`;}
// 物资追溯：三级级联下拉（合同类型 → 合同编号 → 物资明细）+ 物资追溯按钮
async function showTrace(){
  $("#panel").innerHTML=`<div class="card">
    <div class="sec-title">物资追溯</div>
    <div class="d-flex u-row-center u-fww u-gap12">
      <div class="u-minw160"><label for="tn_type">合同类型</label>
        <select id="tn_type" data-act="Trace.tnOnType" data-ev="change">
          <option value="">（请选择合同类型）</option>
          <option value="supply">供货合同</option>
          <option value="purchase">采购合同</option>
        </select></div>
      <div class="u-w320"><label for="tn_cid">合同编号</label>
        <div class="combo" id="tn_cid_wrap"><input id="tn_cid" class="combo-input" autocomplete="off" disabled><div id="tn_cid_box" class="combo-list"></div></div></div>
      <div class="u-minw280"><label for="tn_item">物资明细</label>
        <select id="tn_item"><option value="">（请先选择合同）</option></select></div>
      <div class="d-flex u-fdc"><div class="field-label">&nbsp;</div>
        <div class="d-flex u-g8"><button id="tn_btn" class="sm primary" data-act="Trace.doTrace">物资追溯</button>
        <button class="sm ghost" data-act="Trace.exportTrace">导出</button></div></div>
    </div>
    <div id="traceOutNew" class="u-mt16"></div></div>`;
  tnOnType();
}
let _tnContracts=[];
let _tnSeq=0;   // 合同候选的请求序号（切换合同类型时先发的慢响应不得覆盖后发结果）

/** 重建「合同编号」可搜索下拉。
 *  ⚠️ 必须**重建 input/box 节点**再绑定：`bindEntityCombo` 把监听挂在节点上，
 *     复用旧节点反复绑定会叠监听（点一次候选触发多次 onSelect）。
 *  @param {Array|null} items 候选；null/空 = 不可选（缺前置 / 加载中 / 失败）
 *  @param {string} ph 占位文案
 */
function _tnMountCombo(items, ph){
  const wrap=$("#tn_cid_wrap");
  if(!wrap) return;
  wrap.innerHTML=`<input id="tn_cid" class="combo-input" autocomplete="off"><div id="tn_cid_box" class="combo-list"></div>`;
  const inp=$("#tn_cid");
  if(!items || !items.length){ inp.disabled=true; inp.placeholder=ph||""; return; }
  let selLabel="";
  bindEntityCombo("tn_cid","tn_cid_box",items,ph,
    (id,m)=>{ selLabel=(m&&m.__label)||""; tnOnContract(id); inp.blur(); },
    (m)=>esc(m.code)+(m.name?(" · "+esc(m.name)):""));
  // 聚焦清空搜索词：否则框里带着上一份合同的名称，再输入就成了「旧文字 + 新关键字」，
  // 永远搜不到（用户会以为搜索坏了）。失焦时把**真正选中的**那份回填回来。
  inp.addEventListener("focus",()=>{ inp.value=""; });
  inp.addEventListener("blur",()=>{
    if(inp.getAttribute("data-sel")!=null && !inp.value) inp.value=selLabel;
  });
  // 改了文字就撤销「已选定」：否则用户改完没点候选，追溯仍按上一份合同取明细
  // —— 界面上看到的文字和实际查的合同不是同一份，属静默错口径。
  // ⚠️ 2026-12-11：`data-sel` 的撤销已下沉到 `bindEntityCombo`（common.js），
  //    且它的 `input` 监听**先于**本监听注册 ⇒ 到这里时 `data-sel` 已被移除。
  //    因此**不能再用 `data-sel == null` 提前 return**，否则明细下拉不会被重置。
  //    这里只负责本页专属副作用：把物资下拉打回「请先选择合同」。
  inp.addEventListener("input",()=>{
    $("#tn_item").innerHTML=`<option value="">（请先选择合同）</option>`;
  });
}

async function tnOnType(){
  const kind=$("#tn_type").value;
  const itemSel=$("#tn_item");
  const seq=++_tnSeq;
  itemSel.innerHTML=`<option value="">（请先选择合同）</option>`;
  if(!kind){
    _tnContracts=[];
    _tnMountCombo(null, "（请先选择合同类型）");
    return;
  }
  _tnMountCombo(null, "（加载中…）");
  try{
    // 2026-12-29（走查 M-17⑤ 复核）：合同列表改 apiAll 翻页拉全 —— 原固定一千条上限在合同更多时会静默缺项
    const list=await apiAll((kind==="supply"? "/supply-contracts":"/purchase-contracts"));
    if(seq!==_tnSeq) return;
    _tnContracts=Array.isArray(list)?list:[];
    const items=_tnContracts.map(c=>{
      const party=((kind==="supply"? c.customer_name : c.supplier_name)||"");
      const no=(c.contract_no||"");
      return { id:c.id, code:no, name:party, __label:no+(party?(" · "+party):"") };
    });
    _tnMountCombo(items, items.length? "输入合同号或客户/供应商搜索…" : "（暂无合同）");
  }catch(e){
    if(seq!==_tnSeq) return;
    _tnContracts=[];
    _tnMountCombo(null, "（加载失败，请重试）");
    toast("合同列表加载失败："+(e.message||e));
  }
}
function tnOnContract(cid){
  const sel=$("#tn_cid");
  // 兼容两种来源：combo 的 onSelect 直接给 id；无参时读回填在 input 上的 data-sel
  const id=Number(cid!=null && cid!=="" ? cid : (sel?sel.getAttribute("data-sel"):0))||0;
  const itemSel=$("#tn_item");
  const c=(_tnContracts||[]).find(x=>x.id===id);
  if(!c){ itemSel.innerHTML=`<option value="">（请先选择合同）</option>`; return; }
  let opts=`<option value="">（请选择物资明细）</option>`;
  (c.items||[]).forEach(it=>{ opts+=`<option value="${it.id}">${_traceItemLabel(it,c.contract_no)}</option>`; });
  if(!(c.items||[]).length) opts=`<option value="">（该合同暂无明细）</option>`;
  itemSel.innerHTML=opts;
}
let _lastTrace=null;   // 最近一次追溯结果（导出用；2026-12-28 走查 M-17 ④）
async function doTrace(){
  const kind=$("#tn_type").value;
  const id=+$("#tn_item").value;
  if(!id){ toast("请选择物资明细"); return; }
  try{
    const d=await api(`/traceability/${kind}-item/${id}`);
    _lastTrace={kind, id, data:d};
    $("#traceOutNew").innerHTML = kind==="supply"? _traceSupplyView(d):_tracePurchaseView(d);
  }catch(e){
    toast("追溯失败："+(e.message||e));
    $("#traceOutNew").innerHTML=`<div class="card"><div class="sec-title">追溯结果</div><div class="err">未找到明细 #${id} 或接口异常。</div></div>`;
  }
}
function _traceSupplyView(d){
  const si=d.supply_item||{};
  let h=`<div class="card u-mt14">
    <div class="sec-title">① 供货明细概览</div>
    <div class="kv">
      ${_traceKv("明细ID",fmt(si.id))}
      ${_traceKv("合同号",esc(d.supply_contract_no||"—"))}
      ${_traceKv("客户",esc(d.customer_name||"—"))}
      ${_traceKv("物资编码",esc(si.material_code||"—"))}
      ${_traceKv("名称",esc(si.name||"—"))}
      ${_traceKv("规格",esc(si.spec||"—"))}
      ${_traceKv("品牌",esc(si.material_brand||"—"))}
      ${_traceKv("单位",esc(si.unit||"—"))}
      ${_traceKv("计划量",fmt(si.planned_qty)+esc(si.unit||""))}
      ${_traceKv("单价",fmtMoney(si.unit_price))}
      ${_traceKv("含税金额",fmtMoney(si.line_amount))}
      ${_traceKv("创建人",esc(si.creator||"—"))}
      ${_traceKv("已发运",fmt(si.delivered_qty))}
      ${_traceKv("已到货",fmt(si.arrived_qty))}
      ${_traceKv("已移交",fmt(si.transferred_qty))}
    </div></div>`;
  // ② 匹配采购明细
  const mps=d.matched_purchases||[];
  h+=`<div class="card"><div class="sec-title">② 匹配采购明细（${mps.length}）</div>`;
  if(mps.length===0){h+=`<div class="muted">无</div>`;}
  else{
    mps.forEach(m=>{
      const pi=m.purchase_item||{};
      h+=`<div class="kv kv-sep">
        ${_traceKv("匹配量",fmt(m.match_qty)+(pi.unit?esc(pi.unit):""))}
        ${_traceKv("备注",esc(m.note||"—"))}
        ${_traceKv("采购合同号",esc(m.purchase_contract_no||"—"))}
        ${_traceKv("供应商",esc(m.supplier_name||"—"))}
        ${_traceKv("物资",esc(pi.material_code||"—")+" "+esc(pi.name||"—")+" "+esc(pi.spec||"—"))}
        ${_traceKv("数量×单价",fmt(pi.planned_qty)+esc(pi.unit||"")+" × "+fmtMoney(pi.unit_price))}
      </div>`;
      const ords=m.orders||[];
      h+=`<div class="muted st-010">关联下单（${ords.length}）</div>`;
      h+= ords.length? _traceTable(ords.map(o=>[esc(o.order_no||"—"),fmt(o.qty),esc((o.order_date||"").slice(0,10)),esc(o.creator||"—")]), ["下单单号","数量","下单日期","下单账号"]) : `<div class="muted">无</div>`;
      const arrs=m.arrivals||[];
      h+=`<div class="muted st-010">关联到货（${arrs.length}）</div>`;
      h+= arrs.length? _traceTable(arrs.map(a=>[esc(a.arrival_no||"—"),fmt(a.qty),esc((a.arrival_date||"").slice(0,10)),esc(a.creator||"—")]), ["到货单号","数量","到货日期","操作账号"]) : `<div class="muted">无</div>`;
    });
  }
  h+=`</div>`;
  // ③ 发运记录
  const ships=d.shipments||[];
  h+=`<div class="card"><div class="sec-title">③ 发运记录（${ships.length}）</div>`;
  h+= ships.length? _traceTable(ships.map(s=>[global.SHIP_KIND[s.kind]||esc(s.kind||"—"),esc(s.shipment_no||"—"),fmt(s.qty),esc((s.shipment_date||"").slice(0,10)),esc(s.receiver||"—")]), ["类型","单号","数量","日期","收货人"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  // ④ 移交记录
  const trans=d.transfers||[];
  h+=`<div class="card"><div class="sec-title">④ 移交记录（${trans.length}）</div>`;
  // §4.7 / v4：TransferRecordRead 只带 from_warehouse_id / from_warehouse_name、
  // to_warehouse_id / to_warehouse_name（0116 已删 from_party / to_party / to_display 旧列）。
  // 追溯端点用 model_validate 直接序列化、不回填派生仓名 ⇒ 用 v4 名 + 外键 id 兜底，
  // 避免整列恒显示「— → —」；将来后端补 fill_warehouse_names 会自动升级为仓名。
  h+= trans.length? _traceTable(trans.map(t=>[
    esc(t.transfer_no||"—"),
    esc(t.from_warehouse_name || (t.from_warehouse_id!=null ? "仓#"+t.from_warehouse_id : "—")) + " → " +
      esc(t.to_warehouse_name || (t.to_warehouse_id!=null ? "仓#"+t.to_warehouse_id : "—")),
    fmt(t.qty),
    esc((t.transfer_date||"").slice(0,10)),
    esc(t.handler||"—")
  ]), ["单号","源仓→目的仓","数量","日期","经手人"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  // ⑤ 收款记录（资金段 —— 2026-12-28 走查 M-17 ③）：本合同未作废收款 + 本明细按分摊已收
  const cols=d.collections||[];
  h+=`<div class="card"><div class="sec-title">⑤ 收款记录（${cols.length}）</div>`+
    `<div class="muted u-mb6">本明细分摊已收（按收款分摊明细）：<b>${fmtMoney(d.item_received_amount||0)}</b></div>`;
  h+= cols.length? _traceTable(cols.map(c=>[esc(c.collection_no||"—"),fmtMoney(c.amount),esc((c.collect_date||"").slice(0,10)),esc(c.payer||"—"),esc(c.creator||"—")]), ["收款单号","金额","收款日期","付款方","操作账号"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  return h;
}
function _tracePurchaseView(d){
  const pi=d.purchase_item||{};
  let h=`<div class="card u-mt14">
    <div class="sec-title">① 采购明细概览</div>
    <div class="kv">
      ${_traceKv("明细ID",fmt(pi.id))}
      ${_traceKv("合同号",esc(d.purchase_contract_no||"—"))}
      ${_traceKv("供应商",esc(d.supplier_name||"—"))}
      ${_traceKv("物资编码",esc(pi.material_code||"—"))}
      ${_traceKv("名称",esc(pi.name||"—"))}
      ${_traceKv("规格",esc(pi.spec||"—"))}
      ${_traceKv("品牌",esc(pi.material_brand||"—"))}
      ${_traceKv("单位",esc(pi.unit||"—"))}
      ${_traceKv("计划量",fmt(pi.planned_qty)+esc(pi.unit||""))}
      ${_traceKv("单价",fmtMoney(pi.unit_price))}
      ${_traceKv("金额",fmtMoney(pi.line_amount))}
      ${_traceKv("创建人",esc(pi.creator||"—"))}
      ${_traceKv("已下单",fmt(pi.ordered_qty))}
      ${_traceKv("已到货",fmt(pi.arrived_qty))}
      ${_traceKv("已付款",fmtMoney(pi.paid_amount))}
    </div></div>`;
  // ② 匹配供货明细
  const mss=d.matched_supplies||[];
  h+=`<div class="card"><div class="sec-title">② 匹配供货明细（${mss.length}）</div>`;
  if(mss.length===0){h+=`<div class="muted">无</div>`;}
  else{
    mss.forEach(m=>{
      const sm=m.supply_item||{};
      h+=`<div class="kv kv-sep">
        ${_traceKv("匹配量",fmt(m.match_qty)+(sm.unit?esc(sm.unit):""))}
        ${_traceKv("备注",esc(m.note||"—"))}
        ${_traceKv("供货合同号",esc(m.supply_contract_no||"—"))}
        ${_traceKv("客户",esc(m.customer_name||"—"))}
        ${_traceKv("物资",esc(sm.material_code||"—")+" "+esc(sm.name||"—")+" "+esc(sm.spec||"—"))}
        ${_traceKv("数量×单价",fmt(sm.planned_qty)+esc(sm.unit||"")+" × "+fmtMoney(sm.unit_price))}
      </div>`;
      const shs=m.shipments||[];
      h+=`<div class="muted st-010">对应发运（${shs.length}）</div>`;
      h+= shs.length? _traceTable(shs.map(s=>[global.SHIP_KIND[s.kind]||esc(s.kind||"—"),esc(s.shipment_no||"—"),fmt(s.qty),esc((s.shipment_date||"").slice(0,10)),esc(s.receiver||"—")]), ["类型","单号","数量","日期","收货人"]) : `<div class="muted">无</div>`;
    });
  }
  h+=`</div>`;
  // ③ 采购下单
  const ords=d.orders||[];
  h+=`<div class="card"><div class="sec-title">③ 采购下单（${ords.length}）</div>`;
  h+= ords.length? _traceTable(ords.map(o=>[esc(o.order_no||"—"),fmt(o.qty),esc((o.order_date||"").slice(0,10))]), ["下单单号","数量","下单日期"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  // ④ 采购到货
  const arrs=d.arrivals||[];
  h+=`<div class="card"><div class="sec-title">④ 采购到货（${arrs.length}）</div>`;
  h+= arrs.length? _traceTable(arrs.map(a=>[esc(a.arrival_no||"—"),fmt(a.qty),esc((a.arrival_date||"").slice(0,10))]), ["到货单号","数量","到货日期"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  // ⑤ 付款记录
  const pays=d.payments||[];
  h+=`<div class="card"><div class="sec-title">⑤ 付款记录（${pays.length}）</div>`+
    `<div class="muted u-mb6">本明细分摊已付（按付款分摊明细）：<b>${fmtMoney(d.item_paid_amount||0)}</b></div>`;
  h+= pays.length? _traceTable(pays.map(p=>[esc(p.payment_no||"—"),fmtMoney(p.amount),esc((p.pay_date||"").slice(0,10)),esc(p.creator||"—")]), ["付款单号","金额","付款日期","操作账号"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  return h;
}

/** 导出当前追溯结果为 CSV（UTF-8 BOM，Excel 可直接打开）—— 2026-12-28 走查 M-17 ④。 */
function exportTrace(){
  if(!_lastTrace){ toast("请先点「物资追溯」生成结果再导出"); return; }
  const {kind,id,data:d}=_lastTrace;
  const rows=[];
  const q=v=>`"${String(v==null?"":v).replace(/"/g,"\"\"")}"`;
  const line=arr=>rows.push(arr.map(q).join(","));
  if(kind==="supply"){
    const si=d.supply_item||{};
    line(["物资追溯（供货）",`明细#${si.id}`,`合同 ${d.supply_contract_no||""}`,d.customer_name||""]);
    line(["字段","值"]);
    [["物资编码",si.material_code],["名称",si.name],["规格",si.spec],["品牌",si.material_brand],["单位",si.unit],
     ["计划量",si.planned_qty],["单价",si.unit_price],["含税金额",si.line_amount],["已发运",si.delivered_qty],
     ["已到货",si.arrived_qty],["已移交",si.transferred_qty],["本明细分摊已收",d.item_received_amount]].forEach(x=>line(x));
    line([]); line(["② 匹配采购明细"]);
    line(["采购合同号","供应商","物资","匹配量","数量","单价"]);
    (d.matched_purchases||[]).forEach(m=>{const pi=m.purchase_item||{};line([m.purchase_contract_no,m.supplier_name,`${pi.material_code||""} ${pi.name||""}`,m.match_qty,pi.planned_qty,pi.unit_price]);});
    line([]); line(["③ 发运记录","单号","类型","数量","日期","收货人"]);
    (d.shipments||[]).forEach(s=>line([(global.SHIP_KIND&&global.SHIP_KIND[s.kind])||s.kind,s.shipment_no,s.qty,s.shipment_date,s.receiver]));
    line([]); line(["④ 移交记录","单号","源仓","目的仓","数量","日期","经手人"]);
    (d.transfers||[]).forEach(t=>line([t.transfer_no,t.from_warehouse_name||t.from_warehouse_id,t.to_warehouse_name||t.to_warehouse_id,t.qty,t.transfer_date,t.handler]));
    line([]); line(["⑤ 收款记录","收款单号","金额","日期","付款方","操作账号"]);
    (d.collections||[]).forEach(c=>line([c.collection_no,c.amount,c.collect_date,c.payer,c.creator]));
  }else{
    const pi=d.purchase_item||{};
    line(["物资追溯（采购）",`明细#${pi.id}`,`合同 ${d.purchase_contract_no||""}`,d.supplier_name||""]);
    line(["字段","值"]);
    [["物资编码",pi.material_code],["名称",pi.name],["规格",pi.spec],["品牌",pi.material_brand],["单位",pi.unit],
     ["计划量",pi.planned_qty],["单价",pi.unit_price],["金额",pi.line_amount],["已下单",pi.ordered_qty],
     ["已到货",pi.arrived_qty],["已付款",pi.paid_amount],["本明细分摊已付",d.item_paid_amount]].forEach(x=>line(x));
    line([]); line(["② 匹配供货明细","供货合同号","客户","物资","匹配量"]);
    (d.matched_supplies||[]).forEach(m=>{const sm=m.supply_item||{};line(["",m.supply_contract_no,m.customer_name,`${sm.material_code||""} ${sm.name||""}`,m.match_qty]);});
    line([]); line(["③ 采购下单","单号","数量","下单日期"]);
    (d.orders||[]).forEach(o=>line([o.order_no,o.qty,o.order_date]));
    line([]); line(["④ 采购到货","单号","数量","到货日期"]);
    (d.arrivals||[]).forEach(a=>line([a.arrival_no,a.qty,a.arrival_date]));
    line([]); line(["⑤ 付款记录","付款单号","金额","付款日期","操作账号"]);
    (d.payments||[]).forEach(p=>line([p.payment_no,p.amount,p.pay_date,p.creator]));
  }
  const csv="\ufeff"+rows.join("\r\n");
  const blob=new Blob([csv],{type:"text/csv;charset=utf-8"});
  const a=document.createElement("a");
  a.href=URL.createObjectURL(blob);
  a.download=`物资追溯_${kind==="supply"?"供货":"采购"}_${id}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(a.href), 5000);
  toast("追溯结果已导出", true);
}

/* ==================== 用户与权限（去角色化：权限直接挂在用户上） ====================
 * 数据源约定：
 *   - 权限目录（code / 中文标签 / 分组）唯一来源 = GET /permissions，**前端零硬编码权限码与中文**；
 *   - 当前用户权限唯一来源 = GET /auth/me 的 permissions 数组（门禁 isAdminUser() 即由它派生）；
 *   - 管理接口（/users*）全部要求 user:manage，前端隐藏入口，后端 403 兜底。
 * ------------------------------------------------------------------------------- */

/** 拉取并缓存权限目录。整个会话只请求一次，失败时抛出交由调用方展示。 */

  global.Trace = {
    _traceItemLabel,
    _traceTable,
    _traceKv,
    showTrace,
    tnOnType,
    tnOnContract,
    doTrace,
    exportTrace,
    _traceSupplyView,
    _tracePurchaseView
  };
})(window);
