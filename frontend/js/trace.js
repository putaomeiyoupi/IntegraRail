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
        <button id="tn_btn" class="sm primary" data-act="Trace.doTrace">物资追溯</button></div>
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
    // limit 必须显式给：后端列表默认 200 条，超出的合同搜不到（2026-10-27）
    const list=await api((kind==="supply"? "/supply-contracts":"/purchase-contracts")+"?limit=1000&offset=0");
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
async function doTrace(){
  const kind=$("#tn_type").value;
  const id=+$("#tn_item").value;
  if(!id){ toast("请选择物资明细"); return; }
  try{
    const d=await api(`/traceability/${kind}-item/${id}`);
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
  h+=`<div class="card"><div class="sec-title">⑤ 付款记录（${pays.length}）</div>`;
  h+= pays.length? _traceTable(pays.map(p=>[esc(p.payment_no||"—"),fmtMoney(p.amount),esc((p.pay_date||"").slice(0,10)),esc(p.creator||"—")]), ["付款单号","金额","付款日期","操作账号"]) : `<div class="muted">无</div>`;
  h+=`</div>`;
  return h;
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
    _traceSupplyView,
    _tracePurchaseView
  };
})(window);
