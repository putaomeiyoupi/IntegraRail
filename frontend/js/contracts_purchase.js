(function (global) {
  'use strict';

/** 作废（R-0244）：确认框必须写明**不可撤销**；成功后刷新对应子页 + 看板。 */
async function voidOrder(cid, oid){
  const _reason = await askVoidReason("下单");
  if(_reason === null) return;
  try{
    await api(`/purchase-contracts/${cid}/orders/${oid}/void`, {method:"POST", body: JSON.stringify({reason: _reason})});
    toast("已作废", true); purSub("orders", cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message, false); }
}
async function voidArrival(cid, aid){
  // H2：到货会写库存 ⇒ 弹窗内可显式选择是否同时冲销（仅 warehouse:post 可见）。
  const _v = await askVoidReasonEx("到货", {allowReverse:true});
  if(!_v) return;
  try{
    const q = _v.reverse_stock ? "?reverse_stock=true" : "";
    const res = await api(`/purchase-contracts/${cid}/arrivals/${aid}/void${q}`, {method:"POST", body: JSON.stringify({reason: _v.reason})});
    toastVoidResult(res, _v.reverse_stock, "已作废；库存与流水未变动");
    purSub("arrivals", cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message, false); }
}
async function voidPayment(cid, pid){
  const _reason = await askVoidReason("付款");
  if(_reason === null) return;
  try{
    await api(`/purchase-contracts/${cid}/payments/${pid}/void`, {method:"POST", body: JSON.stringify({reason: _reason})});
    toast("已作废", true); purSub("payments", cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message, false); }
}

/** 作废标记（R-0242）：作废行**仍留在列表里**（可追溯、可解释），但必须一眼看出它不算数。 */
function voidTag(r){ return (r && r.voided_at) ? ' <span class="muted u-fs12">（已作废）</span>' : ''; }
// 从 index.html 内联区迁移的采购私有状态（原行 724 / 722）
let _curPayContract = null;  // 当前付款弹窗的合同数据（总额/明细，供金额上限提示与校验）
let _curPurPricingApplies = [];  // 当前付款弹窗对应的计价申请列表（供 onPurPaymentPricingApplyChange 判定整笔请款）
/* ---------- 采购明细：富表（采购已取消四级分类，故无 cate 列；供货 SI_COLS 仍保留 4 列） ---------- */
const PI_COLS = [
  {k:'material_code', t:'物资编码', ty:'text'},
  {k:'name', t:'设备名称', ty:'text'},
  {k:'material_brand', t:'品牌', ty:'text'},
  {k:'spec', t:'型号规格', ty:'text'},
  {k:'planned_qty', t:'计划量', ty:'num'},
  {k:'unit_price', t:'不含税单价', ty:'num'},
  {k:'ordered_qty', t:'已下单', ty:'num'},
  {k:'unorder', t:'未下单', ty:'num'},
  {k:'arrived_qty', t:'已到货', ty:'num'},
  {k:'unarrive', t:'未到货', ty:'num'},
  {k:'priced_qty', t:'已计价数量', ty:'num'},
  {k:'unpriced_qty', t:'未计价数量', ty:'num'},
  {k:'this_pricing', t:'本次申请数量', ty:'num', editable:true, pricingOnly:true},
  {k:'apply_amount', t:'申请金额（不含税）', ty:'num', pricingOnly:true},
  {k:'paid_amount', t:'已付金额', ty:'num'},
  {k:'creator', t:'创建人', ty:'text'},
  {k:'line_amount', t:'含税总价', ty:'num'},
];
let _purHidden = {creator:true};  // { key:true } 被隐藏的列；「创建人」默认隐藏（可在「列设置」重新勾选）
let _purFilters = {};       // { key:Set(允许的值字符串) }（col_filter.js 就地增删，勿重新赋值）
let _curPurData = null;     // 当前采购合同对象（含 items）
let _curPurMode = 'items';  // 物资明细表模式：'items'=含「调整数量」操作列；'pricing'=计价申请视图，无操作列
let _purPricingInput = {};  // { itemId: 数值 } 计价申请页「本次计价」用户编辑值
let _purPricingLogs = [];   // 计价申请记录列表（用于明细弹窗查询）
let _purPayments = [];      // 付款记录列表（用于分摊明细弹窗查询）
let _purFltVals = {};       // 当前打开筛选列的去重值 {值:计数}（col_filter.js 就地增删，勿重新赋值）
let _purMats = [];          // 物资库（添加物资弹窗用）
let _purSelMid = 0;
// 弹窗打开时的「当前物资」（新增 = 候选首项；编辑 = 当前物资，停用时为明细快照占位）
let _purMatCur = null;
let _curPurCid = null;
let _purCanWrite = true;  // 当前采购合同可否写（详情渲染时由后端 can_write 回填）

function piRowFields(i){
  const priced = (i.priced_qty==null?0:i.priced_qty);
  const thisPricing = (_purPricingInput[i.id]!==undefined) ? _purPricingInput[i.id] : ((i.arrived_qty||0)-priced);
  return {
    material_code:i.material_code, name:i.name, material_brand:i.material_brand||'', spec:i.spec,
    planned_qty:i.planned_qty, unit_price:i.unit_price,
    ordered_qty:i.ordered_qty, unorder:(i.planned_qty||0)-(i.ordered_qty||0),
    arrived_qty:i.arrived_qty, unarrive:(i.ordered_qty||0)-(i.arrived_qty||0),
    priced_qty:priced, unpriced_qty:(i.planned_qty||0)-priced,
    this_pricing:thisPricing,
    apply_amount:round2((i.unit_price||0)*thisPricing),
    paid_amount:i.paid_amount,
    line_amount:i.line_amount,
    creator:i.creator||'',
  };
}
/* ---------- 计价申请（实现已收敛到 pricing_apply.js —— 审计批次 G3，2026-09-11） ----------
   本页只留「同名薄壳 + 一处配置」。
   ⚠️ `_purPricingInput` 由共享层**就地增删**（不再重新赋值）；
      `_curPurData` / `_purPricingLogs` 在**本函数族之外**也会被重新赋值（`renderPurItemsTable`、
      计价申请记录页 `_purPricingLogs=await api(...)`），故必须走 getter/setter 而非共享引用。 */
const _pa = window.PricingApply.scaffold({
  ns:'ContractPurchase',
  api:'/purchase-contracts/',
  contractLabel:'采购合同',
  data:{get:()=>_curPurData, set:v=>{_curPurData=v;}},
  input:_purPricingInput,
  logs:{get:()=>_purPricingLogs, set:v=>{_purPricingLogs=v;}},
  render:()=>renderPurItemsTable(_curPurData),
  amtId:'purAmt-', liveId:'purPricingLive',
  submit:'submitPurPricing', lumpSubmit:'submitLumpPurPricing',
  lumpIds:{amt:'lumpPurAmt', period:'lumpPurPeriod', date:'lumpPurDate', err:'lumpPurErr'},
});
function setPurPricing(id,val){ return _pa.setPricing(id,val); }
function resetPurPricing(){ return _pa.resetPricing(); }
function _purPricingStats(){ return _pa.stats(); }
function openSubmitPurPricing(){ return _pa.openSubmitPricing(); }
async function submitPurPricing(){ return _pa.submitPricing(); }
async function openLumpPurPricing(){ return _pa.openLumpPricing(); }
async function submitLumpPurPricing(){ return _pa.submitLumpPricing(); }
function showPurPricingApplyDetail(id){ return _pa.showPricingApplyDetail(id); }
/* ---- 付款分摊明细弹窗（2026-10-18 落库，R-0202）----
   份额与 paid_amount 回写同事务写入 purchase_payment_shares；落库前的历史付款
   无份额行 ⇒ 显示「未记录分摊明细」，不反推（权重/cap 都是历史值，反推必错）。 */
function showPaymentShares(cid, pid){
  const rec=(_purPayments||[]).find(r=>r.id===pid);
  if(!rec){ toast('未找到该付款记录'); return; }
  const shares=rec.shares||[];
  const rows=shares.map(s=>{
    const pct=(+rec.amount)?((+s.share_amount||0)/(+rec.amount)*100).toFixed(1)+'%':'—';
    return `<tr><td>${esc(s.item_name||'—')}</td><td>${esc(s.item_spec||'—')}</td>`
      +`<td>${s.weight==null?'—':fmtMoney(s.weight)}</td><td>${fmtMoney(s.share_amount)}</td><td>${pct}</td></tr>`;
  }).join('');
  const sum=shares.reduce((t,s)=>t+(+s.share_amount||0),0);
  const body=shares.length
    ?`<div class="tbl-scroll u-scroll u-mxh66vh"><table><thead><tr><th>设备名称</th><th>型号规格</th><th>分摊权重</th><th>分摊金额</th><th>占本笔比例</th></tr></thead><tbody>${rows}</tbody></table></div>
      <div class="u-mt10 muted u-tar">共 ${shares.length} 台设备 · 分摊合计 ${fmtMoney(sum)} · 本笔 ${fmtMoney(rec.amount)}</div>`
    :`<div class="muted u-p18 tac">该付款创建于分摊明细落库之前，未记录分摊构成</div>`;
  // 🔴 同供货侧：作废单的 shares 是历史事实、要保留（解释回退金额的唯一证据），
  // 但必须标注「已作废 + 仅供追溯」，否则会被读成「设备还记着这笔已付款」。
  const _voidNote = rec.voided_at
    ? `<div class="muted u-fs12 u-mb8">本笔付款已作废（${esc(global.fmtDt(rec.voided_at))}）· 下列为<b>作废前</b>的分摊记录，仅供追溯：对应设备的已付款金额已扣回，不再计入任何统计</div>`
    : '';
  const h=`<div>
    <div class="sec-title u-mb10">付款分摊明细 · ${esc(rec.payment_no)} · ${esc(rec.pay_date)}</div>
    ${_voidNote}
    ${body}
    <div class="u-mt14 d-flex u-jcfe"><button class="sm" data-act="closeModal">关闭</button></div></div>`;
  openModal(h,"980px");
}
function piCell(col, f){
  const v=f[col.k];
  if(col.ty==='num'){ return col.k==='line_amount'||col.k==='paid_amount'||col.k==='apply_amount' ? fmtMoney(v) : fmt(v); }
  return esc(v==null?'':String(v));
}
function piPass(f){
  for(const col of PI_COLS){
    const flt=_purFilters[col.k];
    // `flt` 存在即已筛选 —— **空 Set 也算**（「全不选」= 无值通过）。
    // 旧判据 `flt.size` 把空 Set 当成"未筛选" ⇒「全不选」实际等于「清除」（2026-10-25 修）。
    if(flt){
      const v=(f[col.k]==null?'':String(f[col.k]));
      if(!flt.has(v)) return false;
    }
  }
  return true;
}
function renderPurItemsTable(c){
  _curPurData=c;
  const opCol = (_curPurMode!=='pricing');
  const all=c.items.map(i=>({i,f:piRowFields(i)}));
  const visible=all.filter(r=>piPass(r.f));
  let head='<tr>';
  let visN=0;
  for(const col of PI_COLS){
    if(_purHidden[col.k]) continue;
    if(col.pricingOnly && _curPurMode!=='pricing') continue;
    visN++;
    const flt=_purFilters[col.k];
    const active=!!flt;
    head+=`<th data-col="${col.k}"><div class="d-flex u-aic u-jcsb u-g4">
      <span>${col.t}</span>
      <button class="fbtn ${active?'on':''}" title="筛选本列" data-act="ContractPurchase.openPurColFilter" data-args="${escA(JSON.stringify(['$event', '$el', ('' + (col.k))]))}">▾</button>
    </div></th>`;
  }
  head += opCol ? '<th>操作</th></tr>' : '</tr>';
  let body='';
  if(!visible.length){
    body=`<tr><td colspan="${visN + (opCol?1:0)}" class="muted tac u-p18" >无匹配记录</td></tr>`;
  }else{
    visible.forEach(r=>{
      body+='<tr>';
      for(const col of PI_COLS){
        if(_purHidden[col.k]) continue;
        if(col.pricingOnly && _curPurMode!=='pricing') continue;
        if(col.editable && _curPurMode==='pricing'){
          const v=(r.f[col.k]==null?'':r.f[col.k]);
          body+=`<td><input class="si-edit u-w92" type="number" name="pricing_value" aria-label="计价金额" value="${v}" data-act="ContractPurchase.setPurPricing" data-write data-ev="input" data-args="${escA(JSON.stringify([(r.i.id), '$value']))}"></td>`;
        } else {
          body+=`<td${col.k==='apply_amount'?` id="purAmt-${r.i.id}"`:''}>${piCell(col,r.f)}</td>`;
        }
      }
      if(opCol) body+=`<td>${(r.i.edit_state||"draft")==="draft"?`<button class="ghost sm" data-act="ContractPurchase.editPurItem" data-write data-args="${escA(JSON.stringify([(r.i.id)]))}">编辑</button> `:""}<button class="ghost sm" data-act="ContractPurchase.adjustPurQty" data-write data-args="${escA(JSON.stringify([(r.i.id), (r.i.planned_qty), (r.i.tax_rate), (r.i.updated_at || null)]))}">改数量/税率</button> <button class="ghost sm u-btn-bad-ghost" data-act="ContractPurchase.delPurchaseItem" data-write data-args="${escA(JSON.stringify([(r.i.id)]))}">删除</button></td>`;
      body+='</tr>';
    });
  }
  $("#purItemsHead").innerHTML=head;
  $("#purItemsBody").innerHTML=body;
  renderPiActiveFilters();
  // 计价申请视图：随「本次申请数量」编辑实时刷新「拟申请金额（含税）」
  if(_curPurMode==='pricing'){
    const el=$("#purPricingLive");
    if(el){
      const s=_purPricingStats();
      el.innerHTML = `拟申请金额（含税）：${_pa.markChanged()}${fmtMoney(s.sumTax)}</b>元`;
    }
  }
}
function renderPiActiveFilters(){
  const box=$("#piActiveFilters"); if(!box) return;
  const chips=[];
  for(const col of PI_COLS){
    const flt=_purFilters[col.k];
    if(flt){
      // 空 Set = 用户点了「全不选」⇒ **必须给出 chip**，否则表格空了却找不到任何筛选痕迹。
      const vals = flt.size
        ? [...flt].map(v=>v===''?'（空）':v).join('、')
        : '<b>（未选任何值）</b>';
      chips.push(`<span class="chip">${col.t}: ${flt.size ? esc(vals) : vals} <button class="x" title="清除本列筛选" data-act="ContractPurchase.clearPurColFilter" data-args="${escA(JSON.stringify([('' + (col.k))]))}">×</button></span>`);
    }
  }
  box.innerHTML = chips.length
    ? `<span class="muted">筛选中：</span>${chips.join('')} <button class="ghost sm" data-act="ContractPurchase.clearAllPurColFilters">清除全部</button>`
    : '';
}
function openPurColVis(){
  const rows=PI_COLS.filter(col=>!(col.pricingOnly && _curPurMode!=='pricing')).map(col=>{
    const checked=_purHidden[col.k]?'':'checked';
    return `<tr>
      <td class="p78 u-bb-line" >${esc(col.t)}</td>
      <td class="p78 u-bb-line u-tac u-w90">
        <input class="u-wauto u-m0" type="checkbox" ${checked} data-act="ContractPurchase.togglePurColVis" data-ev="change" data-args="${escA(JSON.stringify([('' + (col.k)), '$checked']))}"></td>
    </tr>`;
  }).join('');
  const h=`<div class="sec-title">选择显示的列</div>
    <div class="muted u-fs12 u-mv2-8" >取消勾选可隐藏该列（「操作」列始终显示）</div>
    <table class="w100 u-bcol u-fs13">
      <thead><tr>
        <th class="u-tal u-p8 u-bgfa u-bb-line">列名称</th>
        <th class="tac u-p8 u-bgfa u-bb-line u-w90">显示</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="ContractPurchase.donePurItems">完成</button></div>`;
  openModal(h);
}
function togglePurColVis(k,on){
  if(on) delete _purHidden[k]; else _purHidden[k]=true;
  if(_curPurData) renderPurItemsTable(_curPurData);
}
/* ---------- 列筛选浮层（实现已收敛到 col_filter.js —— 审计批次 G2，2026-09-11） ----------
   本页只留「同名薄壳 + 一处配置」；浮层 HTML / 值清单 / 状态变更全在共享层。
   ⚠️ `_purFilters` / `_purFltVals` 改由共享层**就地增删**（不再重新赋值），
      故三处渲染消费点（L212/231/275 与 renderPurItemsTable / renderPiActiveFilters）
      读到的仍是同一个对象。 */
const _cf = window.ColFilter.scaffold({
  ns:'ContractPurchase',
  ids:{pop:'colFilterPopPur', search:'colFltSearchPur', list:'colFltListPur'},
  cols:()=>PI_COLS,
  rows:()=>_curPurData?_curPurData.items:[],
  rowFields:piRowFields,
  filters:_purFilters, vals:_purFltVals,
  render:()=>{ if(_curPurData) renderPurItemsTable(_curPurData); renderPiActiveFilters(); },
  toggle:'togglePurColFilter', clearOne:'clearPurColFilter', refresh:'refreshPurColFltList', all:'colFltAllPur',
  numericSort:true,
});
function colFltListHtmlPur(k){ return _cf.listHtml(k); }
function openPurColFilter(ev,btn,k){ return _cf.open(ev,btn,k); }
function refreshPurColFltList(k){ return _cf.refresh(k); }
function togglePurColFilter(k,val,on){ return _cf.toggle(k,val,on); }
function colFltAllPur(k,on){ return _cf.all(k,on); }
function clearPurColFilter(k){ return _cf.clearOne(k); }
function clearAllPurColFilters(){ return _cf.clearAll(); }
function closePurColFilterPop(){ return _cf.close(); }

/* ---------- 采购明细 Excel 导入（对齐供货导入） ---------- */
function openImportPurchaseItems(cid){
  openModal(`<div class="sec-title">导入采购明细（Excel）</div>
    <div class="muted u-fs12 u-mv6-10" >必须包含列：<b>设备名称</b>、<b>型号规格</b>、<b>单位</b>、<b>计划量</b>、<b>单价(不含税)</b>、<b>税率(%)</b>、<b>备注</b>。<b>「单位」必须与物料码的库存单位一致</b>（单位由物料码决定；按箱/托采购请先在物料主数据用整件或 BOM 表达包装），不一致的行会被拒绝。系统按「设备名称 + 型号规格」自动匹配物资库并填码；<b>只有全部行都能匹配到唯一物资时才导入</b>；若存在未匹配 / 匹配不唯一 / 数值非法，将生成「未匹配物资清单」供补全后重新导入。<b>同合同下同一物资视为重复而跳过。</b></div>
    <div class="d-flex u-row-mb u-mb10var" >
      <button class="sm" data-act="Common.exportXlsx" data-args="[&quot;/export/purchase-items-template&quot;, &quot;采购明细导入模板.xlsx&quot;]">下载导入模板</button>
      <span class="muted u-fs12">（按模板填写后上传）</span>
    </div>
    <input type="file" id="imp_pi_file" accept=".xlsx">
    <div class="u-mt12 u-row u-df" >
      <button class="sm" data-act="ContractPurchase.importPurchaseItems" data-write data-args="${escA(JSON.stringify([(cid)]))}">开始导入</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>
    <div id="imp_pi_err" class="err"></div>`);
}
async function importPurchaseItems(cid){
  const f=$("#imp_pi_file").files[0];
  if(!f){$("#imp_pi_err").textContent="请先选择 Excel 文件";return;}
  $("#imp_pi_err").textContent="导入中…";
  try{
    const res=await apiFile("/purchase-contracts/"+cid+"/items/import",f,"file");
    renderPurchaseImportReport(res,cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#imp_pi_err").textContent=e.message;}
}
function renderPurchaseImportReport(r,cid){
  const tag=it=>it==="imported"?`<span class="pill ok">已导入</span>`
    : it==="duplicate"?`<span class="pill warn">重复</span>`
    : it==="unmatched"?`<span class="pill bad">未匹配</span>`
    : it==="ambiguous"?`<span class="pill bad">匹配不唯一</span>`
    : `<span class="pill bad">数值非法</span>`;
  const rows=(r.log||[]).map(it=>`<tr><td>${it.row}</td><td>${esc(it.material_code||'')}</td><td>${esc(it.name||'')}</td><td>${esc(it.spec||'')}</td><td>${tag(it.action)}</td><td class="muted u-fs12">${esc(it.reason||'')}</td></tr>`).join('');
  const tplBtn=r.template_b64?`<button class="sm" data-act="ContractPurchase.downloadPurchaseCodeTemplate">下载未匹配物资清单（补全到物资库后重新导入）</button>`:"";
  window.__purchaseTpl=r.template_b64||null;
  openModal(`<div class="sec-title">导入结果</div>
    ${r.imported?`<div class="pill ok mv6h">全部匹配成功，已执行导入</div>`:`<div class="pill bad mv6h">存在未匹配 / 匹配不唯一 / 数值非法，未导入任何行</div>`}
    <div class="d-flex u-tags-wrap u-my10 u-fs14 u-gap18">
      <div>总行数：<b>${r.total}</b></div>
      <div>可导入：<b class="c-ok">${r.valid}</b></div>
      <div>未匹配：<b class="c-bad">${r.unmatched}</b></div>
      <div>匹配不唯一：<b class="c-bad">${r.ambiguous}</b></div>
      <div>数值非法：<b class="c-bad">${r.bad_value}</b></div>
      <div>已导入：<b class="c-ok u-cwarn">${r.imported_count}</b></div>
      <div>重复跳过：<b >${r.duplicate_count}</b></div>
    </div>
    <div class="u-scroll u-mxh340" ><table><thead><tr><th>行号</th><th>匹配编码</th><th>名称</th><th>型号规格</th><th>结果</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="u-mt12 u-tags-wrap u-df" >
      ${r.imported?`<button class="sm" data-act="ContractPurchase.donePurSub" data-args="${escA(JSON.stringify(['items', (cid)]))}">完成并刷新明细</button>`:tplBtn+`<button class="ghost sm" data-act="ContractPurchase.openImportPurchaseItems" data-write data-args="${escA(JSON.stringify([(cid)]))}">重新选择文件</button>`}
    </div>`);
}
function downloadPurchaseCodeTemplate(){
  const b64=window.__purchaseTpl;
  if(!b64){toast("没有可用的未匹配清单");return;}
  try{
    const bin=atob(b64);
    const arr=new Uint8Array(bin.length);
    for(let i=0;i<bin.length;i++)arr[i]=bin.charCodeAt(i);
    const blob=new Blob([arr],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
    const a=document.createElement("a");
    a.href=URL.createObjectURL(blob);a.download="采购明细_未匹配物资清单.xlsx";
    document.body.appendChild(a);a.click();a.remove();
    URL.revokeObjectURL(a.href);
    toast("已开始下载未匹配物资清单",true);
  }catch(e){toast("下载失败："+e.message);}
}

/* ---------- 采购明细批量调整（基于导出 Excel，末列追加「调整后数量」） ---------- */
function openBatchAdjustPurchase(cid){
  openModal(`<div class="sec-title">批量调整采购明细（Excel）</div>
    <div class="muted u-fs12 u-mv6-10" >基于「导出Excel」的列，在<b>末列追加「调整后数量」</b>后导入：系统按<b>物资编码</b>匹配本合同明细，将「计划量」改为「调整后数量」并记入调整日志。<b>只有全部行的编码都在本合同、且调整后数量合法时才执行</b>；编码不存在 / 编码缺失 / 数量非法的行将阻止本次调整并列出。<b>「调整后数量」留空视为不调整、跳过</b>。</div>
    <div class="d-flex u-row-mb u-mb10var" >
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + '/export/purchase-contracts/' + (cid) + '/adjust-template'), ('' + '采购明细_批量调整模板_' + (cid) + '.xlsx')]))}">下载批量调整模板</button>
      <span class="muted u-fs12">（基于导出清单，已预填当前计划量，改末列即可）</span>
    </div>
    <input type="file" id="imp_ba_file" accept=".xlsx">
    <div class="u-mt12">
      <label class="d-b u-mb4" >调整原因（本次所有项目的调整原因均使用此项）</label>
      <input id="imp_ba_reason" type="text" placeholder="请输入本次调整的原因" class="w100 u-bbb">
    </div>
    <div class="u-mt12 u-row u-df" >
      <button class="sm" data-act="ContractPurchase.importBatchAdjustPurchase" data-write data-args="${escA(JSON.stringify([(cid)]))}">开始调整</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>
    <div id="imp_ba_err" class="err"></div>`);
}
async function importBatchAdjustPurchase(cid){
  const f=$("#imp_ba_file").files[0];
  if(!f){$("#imp_ba_err").textContent="请先选择 Excel 文件";return;}
  const reason=$("#imp_ba_reason").value.trim();
  $("#imp_ba_err").textContent="调整中…";
  try{
    const res=await apiFile("/purchase-contracts/"+cid+"/items/adjust-batch",f,"file",{reason});
    renderBatchAdjustPurchaseReport(res,cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#imp_ba_err").textContent=e.message;}
}
function renderBatchAdjustPurchaseReport(r,cid){
  const tag=it=>it==="adjusted"?`<span class="pill ok">已调整</span>`
    : it==="no_change"?`<span class="pill warn">无变化</span>`
    : it==="not_found"?`<span class="pill bad">编码不在本合同</span>`
    : it==="missing_code"?`<span class="pill bad">缺编码</span>`
    : `<span class="pill bad">数量非法</span>`;
  const rows=(r.log||[]).map(it=>`<tr><td>${it.row}</td><td>${esc(it.material_code||'')}</td><td>${esc(it.name||'')}</td><td>${esc(it.spec||'')}</td><td>${fmt(it.old_qty)}</td><td>${fmt(it.new_qty)}</td><td>${tag(it.action)}</td><td class="muted u-fs12">${esc(it.reason||'')}</td></tr>`).join('');
  openModal(`<div class="sec-title">批量调整结果</div>
    ${r.adjusted?`<div class="pill ok mv6h">全部校验通过，已执行调整</div>`:`<div class="pill bad mv6h">存在编码不在本合同 / 编码缺失 / 数量非法，未改动任何行</div>`}
    <div class="d-flex u-tags-wrap u-my10 u-fs14 u-gap18">
      <div>总行数：<b>${r.total}</b></div>
      <div>已匹配：<b class="c-ok">${r.matched}</b></div>
      <div>编码不在本合同：<b class="c-bad">${r.not_found}</b></div>
      <div>缺编码：<b class="c-bad">${r.missing_code}</b></div>
      <div>数量非法：<b class="c-bad u-cwarn">${r.bad_value}</b></div>
      <div>无变化/跳过：<b >${r.no_change}</b></div>
      <div>已调整：<b class="c-ok">${r.adjusted_count}</b></div>
    </div>
    <div class="u-scroll u-mxh340" ><table><thead><tr><th>行号</th><th>物资编码</th><th>名称</th><th>型号规格</th><th>原数量</th><th>调整后</th><th>结果</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="u-mt12 u-tags-wrap u-df" >
      ${r.adjusted?`<button class="sm" data-act="ContractPurchase.donePurSub" data-args="${escA(JSON.stringify(['items', (cid)]))}">完成并刷新明细</button>`:`<button class="ghost sm" data-act="ContractPurchase.openBatchAdjustPurchase" data-write data-args="${escA(JSON.stringify([(cid)]))}">重新选择文件</button>`}
    </div>`);
}

/* ---------- 计价申请 Excel 导入（实现已收敛到 pricing_apply.js，本页只留同名薄壳） ----------
 * 与上方「明细批量调整」的关键差异：本链路**不写库** —— 后端只把 Excel 解析成一份编辑值，
 * 共享层用 bulkFill 回填「本次申请数量」列，与用户在页面上逐行敲数字完全等价
 * （含「未保存更改」的绿色提示与「重置」按钮）。落库出口仍只有工具栏的「提交」。
 * ⚠️ 与 setPurPricing/resetPurPricing 同款薄壳，不要在本页再写第二份实现。
 */
function openPricingImport(cid){ return _pa.openImport(cid); }
async function importPricingApply(cid){ return _pa.runImport(cid); }

/* ---------- 采购添加物资明细 ---------- */
/* 添加 / 编辑采购明细 —— **同一个弹窗**（编辑入口只对 draft 明细渲染，弹窗内无需置灰分支）。
   `itemId` 省略 = 新增（POST，行为不变）；传了 = 编辑（PATCH，只发真正改动的字段）。 */
async function addPurchaseItem(cid, taxRate, itemId){
  /* 采购已取消四级分类：此处刻意不再请求 /categories、不再渲染分类下拉（供货 addSupplyItem 仍保留）。 */
  const it = itemId ? ((_curPurData&&_curPurData.items)||[]).find(x=>x.id===itemId) : null;
  let mats=[];
  // 0097（R-0232 复查）：候选改 apiAll —— 原 `limit=1000` 在物资超过 1000 条时会静默丢候选。
  // P1 / B3b：改走**瘦接口** `/materials/options`（不带 attachments/photo/doc，带 version_tag 与
  // BOM 计数）—— 与供货侧同口径，别退回 `/materials?active=true`。
  try{mats=await apiAll("/materials/options");}catch(e){mats=[];}
  _purMats=mats;
  // 🔴 2026-12-10：新增时**不预选**第一项。此前默认 `mats[0].id` 并把名称回填进输入框，
  //    跨合同再打开时看起来就像"残留了上一份合同的物资"（实际是每次都默认第一项），
  //    用户直接点保存就会错加。编辑态仍按明细的物资回显。
  _purSelMid = it ? it.material_id : 0;
  // 0097（R-0232 复查）：编辑的明细若其物资已停用（候选里没有它），用明细快照拼「当前值」
  // 占位 —— 否则只读框名/规格/单位留空，保存时被静默刷空（与供货侧同款修复）。
  _purMatCur = it
    ? (mats.find(x=>x.id===it.material_id)
        || {id:it.material_id, code:it.material_code||"", name:it.name||"",
            spec:it.spec||"", unit:it.unit||"", inactive:true})
    : null;
  const _m = _purMatCur;
  const _mLabel = _m
    ? (_m.inactive
        ? `${_m.code? _m.code+" | ":""}${_m.name||""}${_m.spec? " | "+_m.spec:""}（已停用物资）`
        : matComboLabel(_m))
    : "";
  openModal(`<div class="sec-title">${it?"编辑物资明细":"添加物资明细"}</div>
    ${mats.length? "" : '<div class="muted u-mb8">（暂无物资，请先到门户「物资主数据」中添加）</div>'}
    <label>选择物资</label><div class="combo"><input id="pi_material" class="combo-input" placeholder="输入编码/名称/版本搜索…" autocomplete="off" value="${escA(_mLabel)}" ${mats.length?"":"disabled"}><div id="pi_material_box" class="combo-list"></div></div>
    <div id="pi_mat_hint" class="combo-hint"></div>
    <label>设备名称</label><input id="pi_name" readonly class="u-fill-muted">
    <label>型号规格</label><input id="pi_spec" readonly class="u-fill-muted">
    <label>单位</label><input id="pi_unit" readonly class="u-fill-muted" value="${it?escA(it.unit||""):""}">
    <div class="muted u-fs12">单位由物料码决定（采购 / 供货 / 仓储同一口径）；如按箱/托采购，请在物料主数据用整件或 BOM 表达包装。</div>
    <label>计划量</label><input id="pi_qty" type="number" min="0" step="any" value="${it?it.planned_qty:1}">
    <label>不含税单价</label><input id="pi_price" type="number" min="0" step="0.01" value="${it?it.unit_price:0}">
    <label>税率(%)</label><input id="pi_tax" type="number" min="0" step="0.01" value="${it?(it.tax_rate*100).toFixed(2):(taxRate*100).toFixed(2)}">
    <label>备注</label><input id="pi_remark" value="${it?escA(it.remark||""):""}">
    <div id="pi_err" class="err"></div>
    <button class="u-mt14" data-act="ContractPurchase.savePurchaseItem" data-write data-args="${escA(JSON.stringify([(cid), (itemId||0)]))}">保存</button>`);
  if(mats.length){ bindPurMatCombo(); }
  // fillPurFromMat 不随候选为空跳过：编辑已停用物资时（候选可能全空）仍需回填只读框
  fillPurFromMat();
}
function bindPurMatCombo(){
  const inp=$("#pi_material"), box=$("#pi_material_box");
  if(!inp||!box) return;
  // 搜索覆盖 编码/名称/规格/版本（P1 / B3b：版本也要能搜）
  const kwOf=m=>`${m.code||""} ${m.name||""} ${m.spec||""} ${m.version_tag||""}`.toLowerCase();
  function render(q){
    const list = comboSorted(q ? _purMats.filter(m=>kwOf(m).includes(q.toLowerCase())) : _purMats, matComboLabel);
    if(!list.length){ box.style.display="none"; hideHoverCard(); return; }
    // 徽标由 matComboLabelHtml 追加（独立 span，不进 comboSorted 的排序文本）
    box.innerHTML=list.map(m=>`<div class="combo-item" data-id="${m.id}">${matComboLabelHtml(m)}</div>`).join("");
    box.style.display="block";
  }
  inp.addEventListener("focus",()=>render(""));
  inp.addEventListener("input",()=>render(inp.value||""));
  // 点击外部收起由 common.js 的统一 pointerdown 监听处理；
  // 这里只在选中项（mousedown）或列表为空时隐藏。
  // P1 / B3b：hover 250ms 展示 BOM 摘要（按单条物料拉取，带缓存；不预取）
  box.addEventListener("mouseover",e=>{
    const it=e.target.closest(".combo-item");
    if(it) showBomHover(it, +it.getAttribute("data-id"), e);
  });
  // ⚠️ 只在**真的离开该行**时收起（从条目移到它自己的徽标也会触发 mouseout，只看 e.target 会闪）
  box.addEventListener("mouseout",e=>{
    const it=e.target.closest(".combo-item");
    if(!it) return;
    const to=e.relatedTarget;
    if(to && it.contains(to)) return;
    hideHoverCard();
  });
  // 触屏/无 hover：点徽标展开（徽标在 .combo-item 内部，不触发选中）
  box.addEventListener("click",e=>{
    const b=e.target.closest(".combo-badge");
    if(!b) return;
    const it=b.closest(".combo-item");
    if(it) showBomHover(it, +it.getAttribute("data-id"), e, true);
  });
  box.addEventListener("mousedown",e=>{
    // ⚠️ mousedown 先于 click：点徽标不能走「选中」（否则下拉立刻关闭，摘要看不到）
    if(e.target.closest(".combo-badge")){ e.preventDefault(); return; }
    const it=e.target.closest(".combo-item");
    if(it){ const id=+it.getAttribute("data-id"); const m=_purMats.find(x=>x.id===id);
      inp.value=m?matComboLabel(m):""; _purSelMid=id; fillPurFromMat(); box.style.display="none"; hideHoverCard(); }
  });
}
function fillPurFromMat(){
  // 0097（R-0232 复查）：编辑已停用物资的明细时回落到「当前值」占位（否则只读框留空）
  const m=_purMats.find(x=>x.id===_purSelMid)
    || (_purMatCur && _purMatCur.id===_purSelMid ? _purMatCur : null);
  // 选中回显（P1 / B3b）：常驻显示「当前：编码 | 名称 · 版本 | BOM n项」
  const hint=$("#pi_mat_hint");
  if(hint) hint.textContent=matCurrentHint(m);
  if(!m) return;
  $("#pi_name").value=m.name||"";
  $("#pi_spec").value=m.spec||"";
  // 单位 = 物料码库存单位（终局 A）：换物资即换单位，只读展示，不参与提交前的自由编辑
  const _unitInput=$("#pi_unit");
  if(_unitInput) _unitInput.value=m.unit||"件";
}
async function savePurchaseItem(cid, itemId){
  const it = itemId ? ((_curPurData&&_curPurData.items)||[]).find(x=>x.id===itemId) : null;
  const mid=_purSelMid;
  if(!mid){$("#pi_err").textContent="请选择物资";return;}
  // 前端重复预校验（与后端双重保障）：采购仅以「物资编码」判定；编辑时要排除自己。
  const m=_purMats.find(x=>x.id===mid)
    || (_purMatCur && _purMatCur.id===mid ? _purMatCur : null);
  const code=m?m.code:"";
  const dup=(_curPurData&&_curPurData.items||[]).find(x=>
    (!it || x.id!==it.id) && (x.material_code||"")===code);
  if(dup){
    $("#pi_err").textContent=`禁止添加重复明细：该采购合同已存在物资编码「${code}」的明细，不可重复添加。`;
    return;
  }
  const body={
    material_id:mid,
    name:$("#pi_name").value.trim(),
    spec:$("#pi_spec").value.trim()||null,
    unit:($("#pi_unit").value.trim())||(m?m.unit:"件"),
    planned_qty:(+$("#pi_qty").value)||0,
    unit_price:(+$("#pi_price").value)||0,
    tax_rate:(+$("#pi_tax").value||0)/100,
    remark:$("#pi_remark").value.trim()||null,
  };
  try{
    if(it){
      // 编辑：只发真正改动的字段（空 ⇒ 关弹窗，与后端「空集放行」一致）。
      const patch={};
      for(const k of Object.keys(body)){
        const nv=body[k], ov=it[k];
        const same = (typeof nv==="number") ? Math.abs(nv-(+ov||0))<1e-9
                   : ((nv==null? "" : String(nv)) === (ov==null? "" : String(ov)));
        if(!same) patch[k]=nv;
      }
      if(!Object.keys(patch).length){ toast("没有需要保存的修改"); closeModal(); return; }
      patch.expected_updated_at = it.updated_at || undefined;
      await api(`/purchase-contracts/items/${it.id}`,{method:"PATCH",body:JSON.stringify(patch)});
      toast("已保存",true);closeModal();purSub("items",cid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
      return;
    }
    await api(`/purchase-contracts/${cid}/items`,{method:"POST",body:JSON.stringify(body)});
    toast("已添加物资明细",true);closeModal();purSub("items",cid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#pi_err").textContent=e.message;}
}
/* 采购侧「调整」弹窗（2026-10-17 原「调整采购数量」扩建）—— 与供货侧 adjustQty 同构，
   两行提交（数量/税率），pa_ 前缀 id；共用 ContractSupply.renderAdjHist 与维度单元格。 */
let _adjCurP = { qty: 0, taxPct: 0, updatedAt: null };
async function adjustPurQty(itemId, curQty, curTax, curUpdatedAt){
  _adjCurP = { qty:+curQty||0, taxPct:Math.round((+curTax||0)*10000)/100, updatedAt: curUpdatedAt || null };  // 税率百分数两位小数，规避 0.13*100 浮点尾差
  openModal(`<div class="sec-title">修改明细数量与税率</div>
    <div class="adj-grid u-mt12 u-fs13">
      <span class="muted">当前数量</span><b id="pa_q_cur" class="u-cink2">${_adjCurP.qty.toFixed(2)}</b>
      <label for="pa_qty" class="u-wn">调整后数量</label>
      <input id="pa_qty" type="number" step="0.01" min="0" class="u-w120" value="${_adjCurP.qty}">
      <span class="muted">调整量</span><b id="pa_q_delta" class="u-cink2">+0.00</b>
      <span class="muted">当前税率</span><b id="pa_t_cur" class="u-cink2">${_adjCurP.taxPct.toFixed(2)}%</b>
      <label for="pa_tax" class="u-wn">调整后税率</label>
      <input id="pa_tax" type="number" step="0.01" min="0" max="100" class="u-w120" value="${_adjCurP.taxPct}">
      <span class="muted">调整量</span><b id="pa_t_delta" class="u-cink2">+0.00%</b>
    </div>
    <label class="u-mt12">原因</label><input id="pa_reason">
    <div id="pa_err" class="err"></div>
    <button class="u-mt14" data-act="ContractPurchase.submitPurAdjust" data-write data-args="${escA(JSON.stringify([(itemId)]))}">保存</button>
    <div id="pa_hist"></div>`);
  $("#pa_qty").addEventListener("input",function(){ContractSupply._adjBindDelta(this,_adjCurP.qty,$("#pa_q_delta"),false);});
  $("#pa_tax").addEventListener("input",function(){ContractSupply._adjBindDelta(this,_adjCurP.taxPct,$("#pa_t_delta"),true);});
  ContractSupply.renderAdjHist('pa_hist', itemId, '/purchase-contracts');}
async function submitPurAdjust(itemId){
  const q=parseFloat($("#pa_qty").value), t=parseFloat($("#pa_tax").value);
  const err=$("#pa_err");
  if(isNaN(q)||q<0){err.textContent="请输入有效的调整后数量（不小于 0）";return;}
  if(isNaN(t)||t<0||t>100){err.textContent="请输入 0~100 之间的调整后税率";return;}
  const body={reason:$("#pa_reason").value.trim()};
  // 乐观并发（B2）：回传打开弹窗时看到的版本（原样字符串，不经过 new Date()）。
  if(_adjCurP.updatedAt) body.expected_updated_at = _adjCurP.updatedAt;
  if(q!==_adjCurP.qty) body.new_qty=q;
  if(t!==_adjCurP.taxPct) body.new_tax_rate=t/100;
  if(body.new_qty===undefined&&body.new_tax_rate===undefined){err.textContent="数量与税率均无变化";return;}
  try{await api(`/purchase-contracts/items/${itemId}/adjust`,{method:"POST",body:JSON.stringify(body)});
    toast("已调整",true);closeModal();
    purSub("items",_curPurCid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}
  catch(e){err.textContent=e.message;}}

/* 采购已取消物资四级分类：原「采购分类主数据」入口（addPurCategory / delPurCategory）已删除。
   分类主数据本身与 /categories 接口保留，供货侧的 showCatAdd / saveCatChild / delCategory 仍在使用。 */
async function purSaveTaxRate(id){
  const pct=parseFloat($("#tax_input").value);
  if(isNaN(pct)||pct<0||pct>100){$("#tax_err").textContent="请输入 0~100 之间的税率";return;}
  const rate=pct/100;
  const applyAll=$("#tax_apply_items").checked;
  try{
    // 2026-10-28 并发审计 B4：与供货侧 saveTaxRate 同口径 —— 勾选同步时走单端点，
    // 由后端一条 UPDATE 改完全部明细（单事务），不再循环逐条 PATCH。
    // B2：带上打开弹窗时的合同版本，别人已改过 => 409。
    const body={tax_rate:rate};
    if(_curPurData && _curPurData.id===id && _curPurData.updated_at) body.expected_updated_at=_curPurData.updated_at;
    const saved=await api(`/purchase-contracts/${id}${applyAll ? "/tax-rate" : ""}`,
      {method:"PATCH", body:JSON.stringify(body)});
    if(saved && _curPurData && _curPurData.id===id) _curPurData=saved;   // 刷新版本标记
    toast(applyAll ? "已更新合同税率并同步到所有物资明细" : "已更新合同税率", true);
    purchaseDetail(id);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){
    $("#tax_err").textContent = (e && e.message) || "保存失败，请重试";
  }
}

/* ---------- 采购合同 ---------- */
// 列表分页状态（2026-10-27）：模块级保存 ⇒ 翻页 / 重绘不丢；每页条数按列表记忆
let _purPage = 1;
let _purPs = (global.Pager ? global.Pager.size("contract_purchase", 50) : 50);
// 服务端搜索词（2026-10-27，后端 `?q=`）：跨全部页匹配，不是「只筛当前页」
let _purQ = "";
let _purSeq = 0;          // 请求序号：输入连发/翻页并发时，先发的慢响应不得覆盖后发结果
let _purQTimer = null;    // 搜索防抖

/** 取一页采购合同（带搜索词）。`q` 走 URL，apiPage 会再拼 `&limit=&offset=`。 */
function _fetchPurchasePage(){
  const path = _purQ ? "/purchase-contracts?q=" + encodeURIComponent(_purQ) : "/purchase-contracts";
  return apiPage(path, { limit: _purPs, offset: Pager.offset(_purPage, _purPs) });
}
/** 表体行（含空态文案：搜不到 ≠ 一份都没有，文案要区分）。 */
function _purRowsHtml(list){
  if (!list || !list.length) {
    return `<tr><td colspan="7" class="muted u-tac">${_purQ ? "没有匹配的合同（换个关键词试试）" : "暂无合同"}</td></tr>`;
  }
  let h = "";
  // 写入口按**本合同** can_write 显隐（后端 = 全局码 ∪ 本合同 GRANT − 本合同 DENY）；
  // 旧响应无该字段时回退全局码。硬拦截仍在后端。
  const gw = !global.canPerm || global.canPerm("purchase:write");
  list.forEach(c=>{
    const canW = (typeof c.can_write === "boolean") ? c.can_write : gw;
    const writeBtns = canW
      ? `${c.status==="draft"?`<button class="ghost sm" data-act="ContractPurchase.editPurchaseContract" data-write data-args="${escA(JSON.stringify([(c.id)]))}">编辑</button> `:""}<button class="ghost sm" data-act="ContractPurchase.adjustPurchaseStatus" data-write data-args="${escA(JSON.stringify([(c.id), ('' + (c.status))]))}">改状态</button> ${(c.status==="draft"||c.status==="closed")?`<button class="sm u-btn-bad" data-act="ContractPurchase.delPurchase" data-write data-args="${escA(JSON.stringify([(c.id)]))}">删除</button>`:""}`
      : "";
    h+=`<tr><td>${esc(c.contract_no)}</td><td>${esc(c.external_no)||"—"}</td><td>${esc(c.supplier_name)}</td><td>${esc(c.sign_date)}</td>
    <td>${statusPill(c.status)}</td><td>${fmtMoney(c.total_amount)}</td>
    <td><button class="ghost sm" data-act="ContractPurchase.purchaseDetail" data-args="${escA(JSON.stringify([(c.id)]))}">详情</button> ${writeBtns}</td></tr>`;});
  return h;
}
function _renderPurPager(total){
  Pager.render($("#pur_pager"), {
    page: _purPage,
    pageSize: _purPs,
    total: total,
    storageKey: "contract_purchase",
    // 翻页只换表体（不重建整页）⇒ 搜索框里的词与光标都不丢
    onChange: function (v) { _purPage = v.page; _purPs = v.pageSize; _loadPurchase(false); },
  });
}
/**
 * 拉取并渲染。
 * @param {boolean} rebuildShell true=重建整张卡片（首次进入 / 回列表 / 新建后）；false=只换表体+Pager
 */
async function _loadPurchase(rebuildShell){
  const seq = ++_purSeq;
  let page;
  try{
    page = await _fetchPurchasePage();
  }catch(e){
    if (seq === _purSeq) toast("采购合同加载失败："+(e&&e.message||e));
    return;
  }
  if (seq !== _purSeq) return;                     // 过期响应：已有更新的请求在途
  const lastPage = Pager.pages(page.total, _purPs);
  if (_purPage > lastPage) { _purPage = lastPage; return _loadPurchase(rebuildShell); }
  if (rebuildShell) {
    // 切页签竞态（2026-12-22）：同 _loadSupply —— 当前 active 页签已不是采购页就丢弃，
    //   避免迟到响应覆盖 trace / printmanage 等新页签的 #panel。
    const actTab = document.querySelector("#mainView .tab.active");
    if (actTab && actTab.dataset.tab !== "purchase") return;
    $("#panel").innerHTML = `<div class="card"><div class="d-flex u-row-between">
      <b>采购合同（面向供应商）</b>${(!global.canPerm || global.canPerm("purchase:write"))?`<button data-act="ContractPurchase.newPurchase" data-write>+ 新建采购合同</button>`:""}</div>
      <div class="d-flex u-g8 u-aic u-mb8">
        <input id="pur_q" class="u-m0 u-mw320" type="text" autocomplete="off"
          placeholder="搜索：合同编号 / 外部编号 / 供应商名称" value="${escA(_purQ)}"
          data-act="ContractPurchase.onSearch" data-ev="input">
        <span class="muted u-fs12">输入即搜，匹配全部页（服务端过滤）</span>
      </div>
      <table><thead><tr><th>编号</th><th>外部编号</th><th>供应商</th><th>签约日期</th><th>状态</th><th>金额(含税)</th><th></th></tr></thead>
      <tbody id="pur_rows">${_purRowsHtml(page.rows)}</tbody></table>
      <div id="pur_pager"></div></div>`;
    _renderPurPager(page.total);
    return;
  }
  const bo = $("#pur_rows");
  if (!bo) return;                                 // 视图已切走（详情/别的菜单）⇒ 丢弃，别抢 #panel
  bo.innerHTML = _purRowsHtml(page.rows);
  _renderPurPager(page.total);
}
/**
 * 搜索框输入（data-ev="input"）：防抖后走服务端搜索并回第 1 页。
 * ⚠️ 只换表体、不重建卡片 —— 重建会让输入框失焦、中文输入法被打断。
 */
function onSearch(){
  const el = $("#pur_q"); if (!el) return;
  _purQ = el.value.trim();
  _purPage = 1;
  if (_purQTimer) clearTimeout(_purQTimer);
  _purQTimer = setTimeout(function(){ _purQTimer = null; _loadPurchase(false); }, 250);
}

async function listPurchase(reset){
  // 浏览器历史（2026-12-02）：与供货侧同构 —— 回列表修正当前条目而非新增。
  try{ global.Nav && global.Nav.clearSub(); }catch(e){}
  // 回到列表：解除详情只读态
  document.body.classList.remove("ro-contract");
  // reset===true = 新建成功后回列表：回第 1 页**并清空搜索**（新合同未必命中旧关键字）
  if (reset === true) { _purPage = 1; _purQ = ""; }
  // 🔴 收口列筛选浮层（2026-10-25）：「回到采购合同列表」时浮层仍钉在上一份合同的明细表头
  //    （`.pop` 是 body 直属 + `position:fixed`，不随 `#panel` 重建消失）。
  //    ⚠️ 只在 `_showView` 收口不够 ——「详情 ↔ 列表」是同一视图内切换，不经过它。
  App.closeAllColFilterPops();
  await _loadPurchase(true);
}
// 调整采购合同状态：与供货侧 ContractSupply.adjustSupplyStatus 同构（同一状态机与终态守卫）。
// 后端 PATCH /purchase-contracts/{cid} 经 ensure_contract_write 硬拦 closed→*（400），
// 前端先把路堵上，不让用户点了「保存」才吃一个报错（体验层，后端守卫必须保留）。
function adjustPurchaseStatus(cid, cur){
  const opts=[["draft","草稿"],["active","执行中"],["completed","已完成"],["closed","已关闭"]];
  if(cur==="closed"){
    openModal(`<div class="sec-title">修改采购合同状态</div>
      <div class="muted u-fs12 u-mv6-10" >当前状态：${statusPill(cur)}</div>
      <div class="muted u-fs13 u-lh16">合同已关闭，状态不可再变更。关闭是终态 —— 如需继续该笔业务，请由管理员在合同详情点「重新打开」（恢复为执行中），或新建合同。</div>
      <div class="u-mt14 u-row u-df" >
        <button class="ghost sm" data-act="closeModal">知道了</button>
      </div>`);
    return;
  }
  const sel=opts.map(o=>`<option value="${o[0]}" ${o[0]===cur?"selected":""}>${o[1]}</option>`).join("");
  openModal(`<div class="sec-title">修改采购合同状态</div>
    <div class="muted u-fs12 u-mv6-10" >当前状态：${statusPill(cur)}</div>
    <label>新状态</label>
    <select id="adj_st">${sel}</select>
    <div id="adj_st_err" class="err"></div>
    <div class="u-mt14 u-row u-df" >
      <button class="sm" data-act="ContractPurchase.savePurchaseStatus" data-write data-args="${escA(JSON.stringify([(cid)]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function savePurchaseStatus(cid){
  const st=$("#adj_st").value;
  $("#adj_st_err").textContent="保存中…";
  // 乐观并发（B2）：带上打开弹窗时的版本；成功后写回内存，避免下一次保存假 409。
  const body={status:st};
  if(_curPurData && _curPurData.id===cid && _curPurData.updated_at) body.expected_updated_at=_curPurData.updated_at;
  try{
    const saved=await api("/purchase-contracts/"+cid,{method:"PATCH",body:JSON.stringify(body)});
    if(saved && _curPurData && _curPurData.id===cid) _curPurData=saved;
    toast("状态已更新");
    closeModal();
    listPurchase();
  }catch(e){$("#adj_st_err").textContent=e.message;}
}
/* ==================== P3 编辑边界（R-0231）：改，而不是删 ====================
   与供货侧 ContractSupply 同构：允许表只在后端（app/contract_rules.py，方案 §6.2）。
   ⚠️ **入口只对 draft 渲染**（不做「显示了再置灰」）；明细编辑复用 addPurchaseItem 弹窗。
   ⚠️ 不在前端重算阈值；真正的拦截始终在后端。 */
let _ecCur = null;

/* 合同头编辑（**仅 draft 有入口**）：只放供应商 / 外部编号 / 备注。
   状态走「调整」弹窗；税率走「合同税率」子页；签约日期本步不给落点。 */
async function editPurchaseContract(cid){
  let c=null, suppliers=[];
  try{ c=await api("/purchase-contracts/"+cid); }catch(e){ toast("加载合同失败："+(e&&e.message||e)); return; }
  try{ suppliers=await apiAll("/purchase-contracts/options/suppliers"); }
  catch(e){ toast("供应商候选加载失败：" + ((e&&e.message)||"加载失败")); return; }
  // 0097（R-0232 复查）：当前供应商若已停用，补「已停用」占位项 —— 否则 select 无
  // selected、浏览器默认选第一项 ⇒ 只改备注也会把供应商静默换掉（与供货侧同款修复）。
  if(c.supplier_id && !suppliers.some(x=>x.id===c.supplier_id)){
    suppliers=[{id:c.supplier_id, name:(c.supplier_name||("供应商 #"+c.supplier_id))+"（已停用）"}, ...suppliers];
  }
  _ecCur=c;
  // 草稿 + 已有下游 ⇒ 供应商仍锁定（与后端 ensure_contract_edit 同一判据）。
  const subjDis = !!c.has_downstream;
  const supOpts = suppliers.map(x=>`<option value="${x.id}" ${x.id===c.supplier_id?"selected":""}>${esc(x.name)}</option>`).join("");
  const hint = subjDis
    ? `<div class="muted u-fs12 u-mv6-10" >本合同已有下游单据：供应商不可再换（历史单据挂在原供应商上）；外部编号与备注可改。</div>`
    : "";
  openModal(`<div class="sec-title">编辑采购合同 ${esc(c.contract_no)}</div>
    ${hint}
    <label>供应商</label><select id="ec_supplier" ${subjDis?"disabled":""}>${supOpts}</select>
    <label>外部编号</label><input id="ec_ext" value="${escA(c.external_no||"")}" maxlength="120">
    <label>备注</label><input id="ec_remark" value="${escA(c.remark||"")}">
    <div id="ec_err" class="err"></div>
    <div class="u-mt14 u-row u-g8">
      <button class="sm" data-act="ContractPurchase.savePurchaseContract" data-args="${escA(JSON.stringify([(cid)]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}

async function savePurchaseContract(cid){
  const c=_ecCur; const err=$("#ec_err");
  if(!c){ err.textContent="页面已刷新，请重新打开"; return; }
  const val=id=>{ const el=$("#"+id); return el?el.value:""; };
  const disd=id=>{ const el=$("#"+id); return !!(el&&el.disabled); };
  const body={};
  if(!disd("ec_supplier") && +val("ec_supplier")!==c.supplier_id) body.supplier_id=+val("ec_supplier");
  const ext=val("ec_ext").trim()||null;
  if(ext!==(c.external_no||null)) body.external_no=ext;
  const rm=val("ec_remark").trim()||null;
  if(rm!==(c.remark||null)) body.remark=rm;
  if(!Object.keys(body).length){ toast("没有需要保存的修改"); closeModal(); return; }
  if(c.updated_at) body.expected_updated_at=c.updated_at;
  err.textContent="保存中…";
  try{
    await api("/purchase-contracts/"+cid,{method:"PATCH",body:JSON.stringify(body)});
    toast("已保存",true); closeModal(); listPurchase();
  }catch(e){ err.textContent=e.message; }
}

/* 已关闭合同「编辑基本信息」（2026-12-29 复核 H-07）：**仅开放备注**。
   后端 contract_rules 允许表对 closed 仍放行 备注 / 外部编号 / 三个日期，
   前端暂只放开备注（外部编号与日期不提供入口，避免关闭后合同关键信息被改）。 */
async function editClosedInfo(cid){
  let c=null;
  try{ c=await api("/purchase-contracts/"+cid); }catch(e){ toast("加载合同失败："+((e&&e.message)||e)); return; }
  if(c.status!=="closed"){ toast("合同状态已变化，请刷新后再试"); return; }
  openModal(`<div class="sec-title">编辑基本信息 ${esc(c.contract_no)}</div>
    <div class="muted u-fs12 u-mv6-10">已关闭合同仅可更正备注；供应商、状态、明细等保持只读。</div>
    <label>备注</label><textarea id="eci_remark" rows="3" maxlength="2000">${esc(c.remark||"")}</textarea>
    <div id="eci_err" class="err"></div>
    <div class="u-mt14 u-row u-g8">
      <button class="sm" data-act="ContractPurchase.saveClosedInfo" data-args="${escA(JSON.stringify([(cid)]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function saveClosedInfo(cid){
  const el=$("#eci_remark"), err=$("#eci_err");
  if(!el||!err){ toast("页面已刷新，请重新打开"); return; }
  const remark=(el.value||"").trim()||null;
  err.textContent="保存中…";
  try{
    await api("/purchase-contracts/"+cid,{method:"PATCH",body:JSON.stringify({remark})});
    closeModal(); toast("已保存",true); purchaseDetail(cid);
  }catch(e){ err.textContent=e.message; }
}

/* ⚠️ 明细编辑**不另写弹窗**：复用 addPurchaseItem(cid, taxRate, itemId)。 */
function editPurItem(itemId){
  const c=_curPurData;
  const it=(c&&c.items||[]).find(x=>x.id===itemId);
  if(!it){ toast("明细已变化，请刷新后重试"); return; }
  if((it.edit_state||"draft")!=="draft"){ toast("该明细已有下游单据，不能直接编辑"); return; }
  return addPurchaseItem(c.id, c.tax_rate||0.13, it.id);
}

async function delPurchase(id){
  // R-0364：收敛到统一确认入口（不再手写 openModal）。文案与原弹窗逐字一致。
  const ok = await confirmOverlay(
    "确定删除该采购合同吗？仅「草稿 / 已关闭」且未打印、无关联下单/到货/签收/付款/计价记录的合同可删，否则将被拒绝。此操作不可撤销。",
    { okText: "删除", danger: true });
  if(!ok) return;
  await doDelPurchase(id);
}
async function doDelPurchase(id){
  // ⚠️ R-0364：同 doDelSupply —— 确认框自行关闭，这里不再 closeModal()。
  try{ await api("/purchase-contracts/"+id,{method:"DELETE"}); toast("采购合同已删除"); listPurchase(); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e)); }
  catch(e){ toast("删除失败："+e.message); }
}
// 采购明细删除（0097 软删语义）：二次确认 + 必须键入确认文案；后端做 DEC-4 守卫
function delPurchaseItem(itemId){
  const c=_curPurData;
  const it=(c&&c.items||[]).find(x=>x.id===itemId);
  const label=it?`「${esc(it.name||'')}」（${esc(it.material_code||'')}）`:`ID ${itemId}`;
  openModal(`<div class="sec-title">删除采购明细</div>
    <div class="muted u-mv10-6" >确定要删除该物资明细 ${label} 吗？</div>
    <div class="muted u-mb0-12" >删除为<b>软删</b>：明细将从合同与导出中消失，同一物资随后可重新添加；历史记录仍可追溯。仅当「已下单 / 已到货 / 已计价数量 / 已付金额」均为 0 且无关联流转记录时才允许删除。</div>
    <label>请输入 <b class="u-cbad">确认删除该项条目</b> 以继续</label>
    <input id="del_pur_text" class="w100" autocomplete="off" data-act="ContractSupply.onDelInput" data-ev="input" data-args="[&quot;del_pur_text&quot;, &quot;del_pur_btn&quot;]">
    <div id="del_pur_err" class="err"></div>
    <div class="d-flex u-row u-mt6" >
      <button id="del_pur_btn" class="sm u-btn-bad" disabled data-act="ContractPurchase.doDelPurchaseItem" data-write data-args="${escA(JSON.stringify([(itemId)]))}">确认删除</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
  setTimeout(()=>{const el=document.getElementById('del_pur_text'); if(el) el.focus();},60);
}
async function doDelPurchaseItem(itemId){
  const btn=document.getElementById('del_pur_btn');
  if(btn && btn.disabled) return;   // 二次确认未通过，拦截
  try{ await api("/purchase-contracts/items/"+itemId,{method:"DELETE"}); toast("明细已删除",true); closeModal(); purSub("items",_curPurCid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e)); }
  catch(e){ const el=document.getElementById('del_pur_err'); if(el) el.textContent="删除失败："+e.message; }
}
async function purchaseDetail(id){
  // 浏览器历史（2026-12-02）：与供货侧同构 —— 详情压一条 sub 条目，后退回列表。
  try{ global.Nav && global.Nav.pushSub('contract'); }catch(e){}
  // 🔴 收口列筛选浮层（2026-10-25）：换合同时浮层里的 `vals`/计数仍是上一份的 ⇒ 必须关。
  App.closeAllColFilterPops();
  _curPurCid = id;
  const c=await api("/purchase-contracts/"+id);
  // 本合同是否可写（后端 purchase:write 的合同级判定）—— 用法与供货侧同构。
  _purCanWrite = (typeof c.can_write === "boolean") ? c.can_write : (!global.canPerm || global.canPerm("purchase:write"));
  // 2026-12-28（H-07 口径 A：关闭 = 完全冻结，仅管理员可重新打开）：同供货侧。
  const _purClosed = c.status === "closed";
  const _purAdmin = !!(global.isAdminUser && global.isAdminUser());
  // 2026-12-29（H-07 复核）：已关闭合同补「编辑基本信息」入口（仅备注；无 data-write ⇒ 不被 ro-contract 隐藏）
  const _purCanEditHead = _purCanWrite && _purClosed;
  _purCanWrite = _purCanWrite && !_purClosed;
  document.body.classList.toggle("ro-contract", !_purCanWrite);
  let h=`<div class="card"><div class="d-flex u-jcsb" ><b>采购合同 ${esc(c.contract_no)}</b>
    <span class="d-flex u-g8">${_purCanEditHead ? `<button class="sm" data-act="ContractPurchase.editClosedInfo" data-args="${escA(JSON.stringify([(id)]))}">编辑基本信息</button>` : ""}${_purClosed && _purAdmin ? `<button class="sm" data-act="ContractPurchase.reopenPurchase" data-args="${escA(JSON.stringify([(id)]))}">重新打开</button>` : ""}
    <button class="ghost sm" data-act="ContractPurchase.listPurchase">返回列表</button></span></div>
    ${_purClosed ? `<div class="u-fs13 u-mt8"><span class="pill warn">已关闭</span> 合同已关闭：只读（仍可查看、打印、导出与追溯）。${_purAdmin ? "管理员可点「重新打开」恢复为执行中。" : "如需继续该笔业务，请联系管理员重新打开，或新建合同。"}</div>` : ""}
    <div class="kv-cols u-mt8"><b>合同外部编号</b><span>${esc(c.external_no)||"—"}</span>
      <b>供应商</b><span>${esc(c.supplier_name)}</span>
      <b>签约日期</b><span>${esc(c.sign_date)}</span><b>状态</b><span>${statusPill(c.status)}</span>
      <b>签订金额</b><span class="a" id="purSignedAmount">${fmtMoney(c.signed_amount)}</span>
      <b>执行金额</b><span class="a" id="purTotalAmount">${fmtMoney(c.total_amount)}</span>
      <b>合同税率</b><span class="a">${(c.tax_rate*100).toFixed(2)}%</span>
      <b>已下单金额</b><span class="a" id="purOrderedAmount">${fmtMoney(c.ordered_amount)}</span>
      <b>已计价金额</b><span class="a" id="purPricedAmount">${fmtMoney(c.priced_amount)}</span>
      <b>已申请金额</b><span class="a" id="purAppliedAmount">${fmtMoney(c.applied_amount)}</span>
      <b>已付款金额</b><span class="a" id="purPaidAmount">${fmtMoney(c.paid_amount)}</span></div>
    <div class="subtabs">
      <div class="subtab active" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['items', (id)]))}">物资明细</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['orders', (id)]))}">下单</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['arrivals', (id)]))}">到货</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['signoffs', (id)]))}">签收</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['pricing', (id)]))}">计价申请</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['pricingLogs', (id)]))}">计价申请记录</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['payments', (id)]))}">付款</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['adjust', (id)]))}">数量/税率调整日志</div>
      <div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['taxrate', (id)]))}">合同税率</div>
      ${(global.isAdminUser && global.isAdminUser())?`<div class="subtab" data-act="ContractPurchase.purSub" data-args="${escA(JSON.stringify(['acl', (id)]))}">权限</div>`:""}
    </div><div id="purSub"></div></div>`;
  $("#panel").innerHTML=h;purSub("items",id);
}
/* 合同详情页签分页（2026-10-27）：与供货侧 _supPg 同构。
   采购四个页签都是独立端点，但同一合同内行数有界（数百级）⇒ 统一「apiAll 拉全 + 客户端分页」，
   与供货侧保持同一实现；代价是每次翻页重跑一次 purSub（1 个请求）。
   待数据量真正上千时，可整体切到 apiPage（端点已支持 limit/offset + X-Total-Count）。 */
const _purPg = {};
function _purPgState(kind){
  if(!_purPg[kind]) _purPg[kind] = { page: 1, ps: (global.Pager ? Pager.size("pur_" + kind, 50) : 50) };
  return _purPg[kind];
}
function _purPgSlice(kind, list){
  const st = _purPgState(kind);
  if(global.Pager) st.page = Pager.clampPage(st.page, list.length, st.ps);
  return { st: st, rows: global.Pager ? Pager.slice(list, st.page, st.ps) : list };
}
function _purPgRender(kind, id, total){
  const box = $("#pur_pg_" + kind);
  if(!box || !global.Pager) return;
  const st = _purPgState(kind);
  Pager.render(box, {
    page: st.page, pageSize: st.ps, total: total, storageKey: "pur_" + kind,
    onChange: function(v){ st.page = v.page; st.ps = v.pageSize; purSub(kind, id); },
  });
}

/** 用一次合同读数刷新「详情头部」的五个金额 + `_curPurData`（2026-12-10）。
 *
 *  为什么需要：新增/编辑/删除明细后只调 `purSub('items')` 重渲染子区，
 *  头部金额与 `_curPurData` 都没变 ⇒ 合同金额仍显示旧值（新增后恒 ¥0.00，必须重进页面），
 *  连带「禁止重复明细」的预校验读的也是旧 items。
 *  `purSub('items')` 本来就会 GET 一次合同，直接复用那份读数，不额外发请求。 */
function _applyPurSummary(c){
  if(!c) return;
  _curPurData = c;
  const set=(id,v)=>{const el=document.getElementById(id); if(el) el.textContent=v;};
  set('purSignedAmount', fmtMoney(c.signed_amount));
  set('purTotalAmount', fmtMoney(c.total_amount));
  set('purOrderedAmount', fmtMoney(c.ordered_amount));
  set('purPricedAmount', fmtMoney(c.priced_amount));
  set('purAppliedAmount', fmtMoney(c.applied_amount));
  set('purPaidAmount', fmtMoney(c.paid_amount));
}

async function purSub(kind,id){
  App.closeAllColFilterPops();
  const _tabs=document.querySelectorAll(".subtab");
  _tabs.forEach(t=>t.classList.remove("active"));
  // 🔴 P1-7（2026-10-03 修复）：原先读 `getAttribute("onclick")`，而内联事件已全量退役
  //    ⇒ 恒 null ⇒ 高亮恒失效（点任一非首个子页签，所有子页签高亮消失）。改读 data-args。
  const _t=[..._tabs].find(t=>{try{return JSON.parse(t.dataset.args||"[]")[0]===kind;}catch(_){return false;}});
  if(_t) _t.classList.add("active");
  const box=$("#purSub");
  if(kind==="items"){
    const c=await api("/purchase-contracts/"+id);
    _applyPurSummary(c);   // 头部金额 + _curPurData 同源刷新（2026-12-10，P1-2）
    let h=`<div class="d-flex u-tags-wrap u-mb12 u-gap10">
      <button class="sm" data-act="ContractPurchase.addPurchaseItem" data-write data-args="${escA(JSON.stringify([(id), (c.tax_rate||0.13)]))}">+ 添加物资</button>
      <button class="sm" data-act="ContractPurchase.openImportPurchaseItems" data-write data-args="${escA(JSON.stringify([(id)]))}">导入Excel</button>
      <button class="sm" data-act="ContractPurchase.openBatchAdjustPurchase" data-write data-args="${escA(JSON.stringify([(id)]))}">批量调整</button>
      <button class="sm" data-act="ContractPurchase.newOrder" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 下单</button>
      <button class="sm" data-act="ContractPurchase.newArrival" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 到货</button>
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + '/export/purchase-contracts/' + (id)), ('' + '采购合同物资清单_' + (id) + '.xlsx')]))}">导出Excel</button>
      <button class="sm" data-act="ContractPurchase.openPurColVis">⊙ 列显示设置</button></div>
      <div id="piActiveFilters" class="u-mb6"></div>
      <div class="tbl-scroll"><table class="wide"><thead id="purItemsHead"></thead><tbody id="purItemsBody"></tbody></table></div>`;
    box.innerHTML=h;
    _curPurMode='items';
    renderPurItemsTable(c);
  }else if(kind==="acl"){
    Users.contractAclTab("purchase", id, "#purSub");
  }else if(kind==="orders"){
    const list=await apiAll(`/purchase-contracts/${id}/orders`);
    const c=await api('/purchase-contracts/'+id); const pim=Object.fromEntries((c.items||[]).map(i=>[i.id,i]));
    window._purOrders=list;  // 缓存供删除弹窗读取下单信息；保持全量，勿换成分页行
    const pageRows=_purPgSlice("orders", list).rows;
    let h=`<button class="sm" data-act="ContractPurchase.newOrder" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 下单</button><table><thead><tr><th>单号</th><th>物资编码</th><th>设备名称</th><th>品牌</th><th>规格</th><th>数量</th><th>日期</th><th>预计到货日期</th><th>供货合同编号</th><th>操作</th></tr></thead><tbody>`;
    pageRows.forEach(o=>{
      // 联动单被单独调整过到货日期时，给出可见标记（方案 D）：否则两个各自合法的日期
      // 静默并存，采购页看自己的、供货页看自己的，谁也不知道该信哪个。
      const forked = o.expected_date_edited_at ? `<div class="muted u-sub-note">已单独调整，不再随供货单同步</div>` : "";
      // 与供货侧对称的「🔒 联动」标记：这张单不是手工下的，而是由供货合同联动生成的。
      // 必须显式标出，否则用户看不出「删它会连带删掉供货侧那张单」——
      // 该级联见 purchase.py::delete_order 守卫 4 与级联步骤②（回退 supply_items.delivered_qty）。
      const linked = o.supply_contract_no
        ? ' <span class="d-ib sup-linked" title="联动下单：由该供货合同的下单自动生成，删除会一并清除该供货下单与联动关系">🔒 联动</span>'
        : '';
      h+=`<tr><td>${esc(o.order_no)}${voidTag(o)}</td><td>${esc(o.material_code||'')}</td><td>${esc((pim[o.item_id]||{}).name||'')}</td><td>${esc((pim[o.item_id]||{}).material_brand||'')}</td><td>${esc((pim[o.item_id]||{}).spec||'')}</td><td>${fmt(o.qty)}</td><td>${esc(o.order_date)}</td><td>${esc(o.expected_date||'—')}${forked}</td><td>${esc(o.supply_contract_no||'')}${linked}</td><td>${o.voided_at?'':'<button class="ghost sm" data-act="ContractPurchase.voidOrder" data-write data-args="'+escA(JSON.stringify([(id), (o.id)]))+'">作废</button> '}${o.voided_at?'':`<button class="ghost sm" data-act="ContractPurchase.editOrder" data-write data-args="${escA(JSON.stringify([(id), (o.id)]))}">编辑</button><button class="ghost sm" data-act="ContractSupply.deletePurchaseOrder" data-write data-args="${escA(JSON.stringify([(id), (o.id)]))}">删除</button>`}</td></tr>`;
    });
    box.innerHTML=h+`</tbody></table><div id="pur_pg_orders"></div>`;
    _purPgRender("orders", id, list.length);
  }else if(kind==="arrivals"){
    const list=await apiAll(`/purchase-contracts/${id}/arrivals`);
    const c=await api('/purchase-contracts/'+id); const pim=Object.fromEntries((c.items||[]).map(i=>[i.id,i]));
    window._purArrivals=list;  // 缓存供「序列号 查看/编辑」弹窗读取；保持全量
    const pageRows=_purPgSlice("arrivals", list).rows;
    const canGotoWh = (typeof global.hasPerm === 'function' && global.hasPerm('warehouse:read')) || (typeof global.isAdminUser === 'function' && global.isAdminUser());
    let h=`<button class="sm" data-act="ContractPurchase.newArrival" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 到货</button><table><thead><tr><th>单号</th><th>对应下单单号</th><th>物资编码</th><th>设备名称</th><th>品牌</th><th>规格</th><th>数量</th><th>日期</th><th>供货合同编号</th><th>仓库</th><th>序列号</th><th>仓库单号</th><th>附件</th></tr></thead><tbody>`;
    pageRows.forEach(a=>{h+=`<tr><td>${esc(a.arrival_no)}${voidTag(a)}</td><td>${esc(a.order_no||'—')}</td><td>${esc(a.material_code||'')}</td><td>${esc((pim[a.item_id]||{}).name||'')}</td><td>${esc((pim[a.item_id]||{}).material_brand||'')}</td><td>${esc((pim[a.item_id]||{}).spec||'')}</td><td>${fmt(a.qty)} ${esc(a.unit||'')}</td><td>${esc(a.arrival_date)}</td><td>${esc(a.supply_contract_no||'')}</td><td>${esc(a.warehouse_name||'—')}</td><td>${a.serial_numbers?`<span class="muted u-fs12">已录入</span>`:'<span class="muted u-fs12">—</span>'}<button class="ghost sm u-ml6"  data-act="ContractSupply.editSerials" data-args="${escA(JSON.stringify(['arrival', (id), (a.id)]))}">查看/编辑</button></td><td>${a.voided_at?'':(a.wh_doc_no
          ? (canGotoWh ? `<button class="ghost sm" data-act="App.gotoWarehouseDoc" data-args="${escA(JSON.stringify(['transfer', a.wh_doc_id]))}">${esc(a.wh_doc_no)} · ${a.wh_doc_status==='draft'?'待过账':'已过账'}</button> `
            : `<span class="muted u-fs12" title="无仓库查看权限（warehouse:read），不能跳转">${esc(a.wh_doc_no)} · ${a.wh_doc_status==='draft'?'待过账':'已过账'}</span> `)
          : '<span class="muted u-fs12">—</span> ')
          + `<button class="ghost sm" data-act="ContractPurchase.voidArrival" data-write data-args="${escA(JSON.stringify([(id), (a.id)]))}">作废</button> `}<button class="ghost sm" data-act="Attach.viewArrivalAttachments" data-args="${escA(JSON.stringify(['purchase_arrival', (a.id), (id), !!_purCanWrite]))}">查看/编辑</button></td></tr>`;});
    box.innerHTML=h+`</tbody></table><div id="pur_pg_arrivals"></div>`;
    _purPgRender("arrivals", id, list.length);
  }else if(kind==="signoffs"){
    // 采购签收（镜像供货侧 transfers）：关联采购到货单签收，签收量受该到货单剩余可签收量约束
    const list=await apiAll(`/purchase-contracts/${id}/signoffs`);
    const c=await api('/purchase-contracts/'+id); const im=Object.fromEntries((c.items||[]).map(i=>[i.id,i]));
    // 缓存供打印函数使用（打印单需读取完整签收数据 + 合同 + 物资明细）；保持全量
    window._purchaseSignoffs=list; window._purchaseContract=c; window._purchaseItemMap=im;
    const pageRows=_purPgSlice("signoffs", list).rows;
    // M10：v4 签收已改为单列 warehouse_name（数据行 10 td），表头同步收敛到 10 th，空态行 colspan 一并改 10。
    // R-0297 D8：签收语义显式化 —— 它是交接凭证，不进计价与付款。
    //   不写这句时，现场会拿签收单当"已结算"的依据，财务再按到货单算一次就重复了。
    let h=`<div class="muted u-fs12 u-mb8">交接凭证：签收只确认「货已交到现场」，<b>不参与计价与付款</b> —— 金额以到货单与计价申请为准。</div><button class="sm" data-act="ContractPurchase.newSignoff" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 签收</button><table><thead><tr><th>签收单号</th><th>仓库</th><th>设备名称</th><th>品牌</th><th>规格</th><th>数量</th><th>日期</th><th>经手人</th><th>附件</th><th>操作</th></tr></thead><tbody>`;
    if(!list.length){ h+=`<tr><td colspan="10" class="muted">暂无签收记录</td></tr>`; }
    pageRows.forEach(t=>{const it=t.item_id?im[t.item_id]:null;h+=`<tr><td>${esc(t.signoff_no||"—")}</td><td>${esc(t.warehouse_name||("仓#"+(t.warehouse_id||"—")))}</td><td>${esc(it?it.name:"—")}</td><td>${esc(it?it.material_brand:"—")}</td><td>${esc(it?it.spec:"—")}</td><td>${fmt(t.qty)}</td><td>${esc(t.signoff_date)}</td><td>${esc(t.handler)}</td><td><button class="ghost sm" data-act="Attach.viewArrivalAttachments" data-args="${escA(JSON.stringify(['purchase_signoff', (t.id), (id), !!_purCanWrite]))}">查看/编辑</button></td><td><button class="sm" data-act="Print.gotoPrint" data-args="${escA(JSON.stringify(['purchase', 'signoff', (id), (t.id)]))}">打印</button></td></tr>`;});
    box.innerHTML=h+`</tbody></table><div id="pur_pg_signoffs"></div>`;
    _purPgRender("signoffs", id, list.length);
  }else if(kind==="payments"){
    const list=await apiAll(`/purchase-contracts/${id}/payments`);
    _purPayments=list;   // 分摊弹窗/打印按 id 回查，保持全量
    const pageRows=_purPgSlice("payments", list).rows;
    let h=`<button class="sm" data-act="ContractPurchase.newPayment" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 付款</button><table><thead><tr><th>单号</th><th>金额</th><th>日期</th><th>收款方</th><th>方式</th><th>分摊</th></tr></thead><tbody>`;
    pageRows.forEach(p=>{h+=`<tr><td>${esc(p.payment_no)}${voidTag(p)}</td><td>${fmtMoney(p.amount)}</td><td>${esc(p.pay_date)}</td><td>${esc(p.payee)}</td><td>${esc(p.method)}</td>`
      +`<td>${p.voided_at?'':'<button class="ghost sm" data-act="ContractPurchase.voidPayment" data-write data-args="'+escA(JSON.stringify([(id), (p.id)]))+'">作废</button> '}<button class="ghost sm" data-act="ContractPurchase.showPaymentShares" data-args="${escA(JSON.stringify([(id), (p.id)]))}">分摊</button></td></tr>`;});
    box.innerHTML=h+`</tbody></table><div id="pur_pg_payments"></div>`;
    _purPgRender("payments", id, list.length);
  }else if(kind==="pricing"){
    const c=await api("/purchase-contracts/"+id);
    _curPurMode='pricing';
    let h=`<div class="d-flex u-row-mb u-fww u-gap10 u-mb12var">
      <button class="sm" data-act="ContractPurchase.openPurColVis">⊙ 列显示设置</button>
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + '/export/purchase-contracts/' + (id)), ('' + '采购合同计价申请_' + (id) + '.xlsx')]))}">导出Excel</button>
      <button class="sm" data-act="ContractPurchase.openPricingImport" data-write data-args="${escA(JSON.stringify([(id)]))}">导入Excel</button>
      <button class="sm ghost" data-act="ContractPurchase.resetPurPricing" data-write>重置</button>
      <button class="sm primary" data-act="ContractPurchase.openSubmitPurPricing" data-write>提交</button>
      <button class="sm" data-act="ContractPurchase.openLumpPurPricing" data-write>无具体项目请款</button>
      <div id="purPricingLive" class="si-pricing-live">拟申请金额（含税）：${_pa.markChanged()}${fmtMoney(_purPricingStats().sumTax)}</b>元</div></div>
    <div id="piActiveFilters" class="u-mb6"></div>
    <div class="tbl-scroll"><table class="wide"><thead id="purItemsHead"></thead><tbody id="purItemsBody"></tbody></table></div>`;
    box.innerHTML=h;
    renderPurItemsTable(c);
  }else if(kind==="pricingLogs"){
    _purPricingLogs=await apiAll(`/purchase-contracts/${id}/pricing-applies`);
    let h=`<div class="muted u-mb10">每次提交计价申请在此留痕，按提交时间倒序。</div>`;
    if(!_purPricingLogs.length){
      h+=`<div class="muted u-p18 tac">暂无计价申请记录</div>`;
    }else{
      const pageRows=_purPgSlice("pricingLogs", _purPricingLogs).rows;
      h+=`<div class="tbl-scroll"><table class="wide"><thead><tr><th>计价期数</th><th>计价日期</th><th>项目数</th><th>申请金额(不含税)</th><th>含税申请金额</th><th>核销金额</th><th>已付款金额</th><th>待付款金额</th><th>提交时间</th><th>提交人</th><th>明细</th></tr></thead><tbody>`;
      pageRows.forEach(r=>{
        const t=global.fmtDt(r.created_at,true);
        const lumpTag = r.is_lump_sum ? '<span class="tag tag-auto lump">整笔请款</span>' : '';
        // 核销金额（R-0203）：一列两义 —— 普通（清单）行 = 本笔启用的核销额；
        // 无项目（整笔）行 = 该笔累计被核销额。两者对同一笔核销必然相等（守恒）。
        // 表头刻意用方向中性的「核销」而非「抵扣」（与 FIFO 核销实现同词）。0 显示 —（无噪音）。
        const dedV = r.is_lump_sum ? (+r.lump_deducted_amount||0) : (+r.deducted_amount||0);
        const dedCell = dedV>1e-9 ? fmtMoney(dedV) : '<span class="muted">—</span>';
        h+=`<tr><td>${esc(r.period)}${lumpTag}${voidTag(r)}</td><td>${esc(r.apply_date)}</td><td>${r.count}</td>`
          +`<td>${fmtMoney(r.amount_no_tax)}</td><td>${fmtMoney(r.amount_with_tax)}</td>`
          +`<td>${dedCell}</td>`
          +`<td>${fmtMoney(r.received_amount)}</td><td>${fmtMoney(r.pending_amount)}</td>`
          +`<td>${esc(t)}</td>`
          +`<td>${esc(r.creator||'—')}</td>`
          +`<td><button class="ghost sm" data-act="ContractPurchase.showPurPricingApplyDetail" data-args="${escA(JSON.stringify([(r.id)]))}">明细</button></td></tr>`;
      });
      h+=`</tbody></table></div><div id="pur_pg_pricingLogs"></div>`;
    }
    box.innerHTML=h;
    // 计价申请记录也是长清单（按提交时间累积）：与其它页签同口径分页
    _purPgRender("pricingLogs", id, _purPricingLogs.length);
  }else if(kind==="adjust"){
    /* 数量/税率调整日志（2026-10-17：原「数量调整日志」，税率维度并入同一张审计表）。
       只列有调整流水的物资；一行可含数量变更、税率变更或两者（单元格按 is not None 判别）。 */
    try {
      const c=await api("/purchase-contracts/"+id);
      let rows="";
      for(const i of c.items){
        const logs=await api(`/purchase-contracts/items/${i.id}/adjustments?limit=500`).catch(()=>[]);
        /* 调整人优先显示账号名；老接口/缓存无 adjusted_by_username 时降级显示 user_id */
        logs.forEach(l=>{rows+=`<tr><td>${esc(i.name)}</td><td>${ContractSupply.adjQtyCell(l)}</td><td>${ContractSupply.adjTaxCell(l)}</td><td>${esc(l.reason)}</td><td>${esc(l.adjusted_by_username || l.adjusted_by)}</td></tr>`;});
      }
      box.innerHTML = rows
        ? `<table><thead><tr><th>物资</th><th>数量调整</th><th>税率调整</th><th>原因</th><th>调整人</th></tr></thead><tbody>${rows}</tbody></table>`
        : `<div class="muted u-para u-fs12 u-tac">暂无调整记录</div>`;
    } catch (error) {
      console.error('加载调整日志失败:', error);
      box.innerHTML=`<div class="err u-tac u-para">加载调整日志失败: ${error.message}</div>`;
    }
  }else if(kind==="taxrate"){
    const c=await api("/purchase-contracts/"+id);
    const pct=(c.tax_rate*100).toFixed(2);
    box.innerHTML=`<div>
      <div class="kv"><b>当前合同税率</b><span class="a">${(c.tax_rate*100).toFixed(2)}%</span></div>
      <div class="u-row-center u-gap10 u-mt12">
        <label for="tax_input" class="u-m0 u-wn">调整税率（%）：</label>
        <input id="tax_input" type="number" step="0.01" min="0" max="100" value="${pct}" class="u-w120">
      </div>
      <label class="d-flex u-row-center u-mt10 u-gap6 u-fw400">
        <input type="checkbox" id="tax_apply_items" class="libtag-ck u-wauto"> 同时更新本合同下所有物资明细的税率
      </label>
      <div id="tax_err" class="err"></div>
      <button class="sm u-mt12" data-act="ContractPurchase.purSaveTaxRate" data-write data-args="${escA(JSON.stringify([(id)]))}">保存调整</button>
    </div>`;
  }
  await ContractSupply.refreshPurchaseAmounts(id);  // 子列表刷新后同步刷新顶部金额汇总
}
async function newPurchase(){
  const _d=new Date();
  const today=_d.getFullYear()+"-"+String(_d.getMonth()+1).padStart(2,"0")+"-"+String(_d.getDate()).padStart(2,"0");
  let list=[];
  let loadErr='';
  try{const ss=await apiAll("/purchase-contracts/options/suppliers");
    list=ss.map(s=>({id:s.id, code:s.code||'', name:s.name||''}));
  }catch(e){ loadErr=(e&&e.message)||"加载失败"; }
  openModal(`<div class="sec-title">新建采购合同</div>
  ${loadErr ? `<div class="err">供应商候选加载失败：${esc(loadErr)}</div>` : ""}
  <label>合同外部编号</label><input id="p_external_no" placeholder="选填，如供应商侧合同号">
  <label>供应商名称</label><div class="combo"><input id="p_supplier_id" class="combo-input" autocomplete="off" ${list.length?"":"disabled"}><div id="p_supplier_box" class="combo-list"></div></div>
  <label>签约日期</label>${dateInputHtml({id:"p_sign_date", value:today})}
  <label>状态</label><select id="p_status"><option value="draft">草稿</option><option value="active">执行中</option><option value="completed">已完成</option></select>
  <button class="u-mt14" data-act="ContractPurchase.submitPurchase" data-write>保存</button><div id="p_err" class="err"></div>`);
  bindEntityCombo("p_supplier_id","p_supplier_box",list,"输入供应商编码或名称搜索…（必选）");
  // 2026-12-28（走查 M-08）：不再默认预选第一个供应商
  if(loadErr){ $("#p_supplier_id").placeholder="供应商候选加载失败，请重试"; }
  else if(!list.length){ $("#p_supplier_id").placeholder="（暂无供应商，请先在往来单位中新增供应商）"; }
  else { $("#p_supplier_id").placeholder="输入供应商编码或名称搜索…（必选）"; }
  // 批 2（Q7 选项甲）：合同号预览端点已下线——合同编号由后端在保存时分配（A2 契约：编号不进请求体）。
  // 2026-10-14：弹窗内只读「合同编号」展示栏一并移除（编号不可编辑，无需在新建弹窗占位；保存成功 toast 已显示实际编号）。
}
async function submitPurchase(){
  const sid=$("#p_supplier_id").getAttribute("data-sel");
  if(!sid){$("#p_err").textContent="请先选择供应商名称";return;}
  const _psd = checkDateField("p_sign_date", { label: "签约日期", errId: "p_err" });
  if(!_psd.ok) return;
  // ⚠️ body 中**不得**出现 contract_no：编号由服务端分配（理由同 submitSupply）。
  const body={external_no:$("#p_external_no").value.trim()||null,supplier_id:+sid,
  sign_date:_psd.value,status:$("#p_status").value};
  try{
    const r=await api("/purchase-contracts",{method:"POST",body:JSON.stringify(body)});
    toast("已创建 "+((r&&r.contract_no)||""),true);closeModal();listPurchase(true); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#p_err").textContent=e.message;}}
// ---------- 仓库下拉（0108：地点改为纯外键，必须选真仓库）----------
let _whCache = null;
let _arrWhAll = null;  // 采购到货弹窗的「实际到仓」全量候选（按货权过滤前的原始列表）
/** 仓库候选：采购侧只可能是「入自有仓（自用/备货）」或「入客户仓（直发）」，
 *  供应商仓与「其他」仓出现在目录里没有正确用法，直接排除。
 *  采购单没有客户字段（可能自用、也可能为客户备货）⇒ 不按客户过滤，
 *  客户由所选客户仓隐含；选错会在供货侧出库时被库存拦住。 */
async function whList(mode, supplierId){
  // 只拉一次；仓库是低频主数据，切页不重取。
  // 2026-11-28：改走 `/warehouse/options`（档案最小字段），合同页不再需要
  // warehouse:read —— 否则只有合同权限的账号会因 403 卡在“加载中…”而无法下单。
  if(!_whCache) _whCache = await api('/warehouse/options');
  const rows = (_whCache||[]).filter(w=>w.is_active!==false);
  if(mode === 'purchase'){
    return rows.filter(w=>{ const t=w.owner_type||'self'; return t==='self'||t==='customer'; });
  }
  if(mode === 'supplier'){
    return rows.filter(w=>w.owner_type==='supplier'
      && (!supplierId || String(w.owner_supplier_id)===String(supplierId)));
  }
  return rows;
}
function whLabel(w){
  // owner_type !== 'self' 为非自有：带所有者前缀，提醒「出入库不影响我方库存」
  return (w.owner_type && w.owner_type!=='self') ? ((w.owner_label||w.owner_type)+'·'+w.name) : w.name;
}
function whDefaultId(list){
  // 预选默认仓：默认仓 > 第一个自有仓 > 第一个。**只是预选**，用户可改；
  // 服务端仍然要求显式提交，不做任何兜底（猜错会把货记到别的仓）。
  const rows = list || [];
  const hit = rows.find(w=>w.is_default) || rows.find(w=>(w.owner_type||'self')==='self') || rows[0];
  return hit ? hit.id : '';
}

function whOptionsHtml(list, sel){
  return '<option value="">— 请选择仓库 —</option>' +
    list.map(w=>`<option value="${w.id}"${String(sel)===String(w.id)?' selected':''}>${esc(whLabel(w))}</option>`).join('');
}

async function newOrder(id){
  const c=await api("/purchase-contracts/"+id);
  const list=(c.items||[]).map(i=>({id:i.id, code:i.material_code||'', name:i.name, spec:i.spec||'', unorder: Math.round((Number(i.planned_qty||0)-Number(i.ordered_qty||0))*10000)/10000}));
  openModal(`<div class="sec-title">采购下单</div>
  <label for="o_item">物资（按物资编码选择）</label><div class="combo"><input id="o_item" class="combo-input" autocomplete="off" ${list.length?"":"disabled"}><div id="o_item_box" class="combo-list"></div></div>
  <input id="o_unorder" type="hidden">
  <div id="o_item_remain_hint" class="muted u-sub-note u-mt4var" ></div>
  <div id="o_unorder_warn" class="err u-dn"></div>
  <label for="o_qty">数量</label><input id="o_qty" type="number" step="0.01" data-act="ContractPurchase.checkPurchaseOrderQty" data-ev="input">
  <label for="o_from_wh">供应商发货仓（源仓，选填）</label><select id="o_from_wh"><option value="">加载中…</option></select>
  <label for="o_wh">收货仓（目的仓，必选）</label><select id="o_wh"><option value="">加载中…</option></select>
  <div class="muted u-sub-note">源仓 = 供应商仓（采购发出量台账）；留空则到货时自动创建该供应商的虚拟仓。目的仓我方 = 入库，客户 = 直供</div>
  <label for="o_date">日期</label>${dateInputHtml({id:"o_date"})}
  <label for="o_expected">预计到货日期</label>${dateInputHtml({id:"o_expected"})}
  <button class="u-mt14" data-act="ContractPurchase.submitOrder" data-write data-args="${escA(JSON.stringify([(id)]))}">保存</button><div id="o_err" class="err"></div>`);
  { const _wl = await whList('purchase');
    $("#o_wh").innerHTML = whOptionsHtml(_wl, whDefaultId(_wl));
    const _sl = await whList('supplier', c.supplier_id);
    // 供应商无仓不再死锁：留空保存，到货时由后端补建虚拟仓（2026-11-28 自愈）。
    $("#o_from_wh").innerHTML = _sl.length
      ? whOptionsHtml(_sl, whDefaultId(_sl))
      : '<option value="">— 该供应商暂无仓库，到货时自动创建虚拟仓 —</option>'; }
  const _od=new Date(); $("#o_date").value=_od.getFullYear()+'-'+String(_od.getMonth()+1).padStart(2,'0')+'-'+String(_od.getDate()).padStart(2,'0');
  // 物资下拉与回填文案附带「未下单」数量提示；选中首个物资时也带未下单量
  // 选中物资时把「未下单数量」写入隐藏域 #o_unorder（对齐供货侧 #s_remain_order 模式），供提交时硬拦截
  bindEntityCombo("o_item","o_item_box",list,"输入物资编码或名称搜索…", (mid, m)=>{
    setPurchaseOrderRemain(list, mid);
  }, (m)=>`${esc(m.code||'')} | ${esc(m.name||'')}${m.spec?(' | '+esc(m.spec)):''} | 未下单 ${fmt(m.unorder||0)}`);
  if(list.length){ const f=list[0]; const el=$("#o_item"); el.value=`${f.code} | ${f.name}${f.spec?(' | '+f.spec):''} | 未下单 ${fmt(f.unorder||0)}`; el.setAttribute("data-sel", f.id); setPurchaseOrderRemain(list, f.id); }
  else { $("#o_item").placeholder="（该合同暂无物资明细）"; }
  // 批 2（Q7 选项甲）：采购单号不再预填/提交——由后端在保存时分配（PO 模板），保存成功 toast 显示实际单号。
}
// 选中物资时写入「未下单数量」隐藏域并刷新提示行（对齐供货侧 setOrderRemain 模式）
function setPurchaseOrderRemain(list, mid){
  const el=$("#o_unorder"); if(!el) return;
  const it=list.find(x=>x.id==mid);
  const rem = it ? Math.round((Number(it.unorder||0))*10000)/10000 : 0;
  el.value = rem;
  const hint=$("#o_item_remain_hint");
  if(hint) hint.textContent = it ? `所选物资：${it.code} | ${it.name}${it.spec?(' | '+it.spec):''} | 未下单 ${fmt(rem)}` : "";
  checkPurchaseOrderQty();
}
// 下单数量超过「未下单数量」时给出提示（提交时会硬性拦截，口径与后端 purchase_order_guard 一致）
function checkPurchaseOrderQty(){
  const remEl=$("#o_unorder"), warn=$("#o_unorder_warn"), qEl=$("#o_qty");
  if(!remEl||!warn||!qEl) return;
  const rem=parseFloat(remEl.value), q=parseFloat(qEl.value);
  if(!isNaN(rem)&&!isNaN(q)&&q>rem+1e-9){ warn.style.display="block"; warn.textContent=`本次下单数量(${q})已超过该物资未下单数量(${rem})`; }
  else { warn.style.display="none"; warn.textContent=""; }
}
async function submitOrder(id){
  const qty=parseFloat($("#o_qty").value);
  if(!(qty>0)){ $("#o_err").textContent="数量必须大于 0"; return; }
  // 硬性拦截：本次下单不得超过未下单数量（计划量-已下单），与后端 purchase_order_guard 同口径
  const remEl=$("#o_unorder");
  const rem=remEl?parseFloat(remEl.value):NaN;
  if(!isNaN(rem)&&!isNaN(qty)&&qty>rem+1e-9){ $("#o_err").textContent=`本次下单数量(${qty})已超过该物资未下单数量(${rem})，无法下单`; return; }
  // 批 2（Q7 选项甲）：单号由后端分配（PO 模板），请求体不带 order_no
  // 预计到货日期：选填（不填则不下发该字段，后端按 NULL 落库），与供货下单弹窗 #s_expected 同语义
  const _od = checkDateField("o_date", { label: "下单日期", errId: "o_err" });
  if(!_od.ok) return;
  const _oe = checkDateField("o_expected", { label: "预计到货日期", errId: "o_err", required: false,
      notBeforeField: "o_date", notBeforeLabel: "下单日期" });
  if(!_oe.ok) return;
  const whId=+($("#o_wh").value||0);
  if(!whId){ $("#o_err").textContent="请选择收货仓（必选）"; return; }
  const fromWhId=+($("#o_from_wh").value||0);
  const body={item_id:+$("#o_item").getAttribute("data-sel")||0,qty:qty,order_date:_od.value,
    deliver_to_warehouse_id:whId};
  // 源仓选填：留空 ⇒ 到货时按供应商仓解析/补建（不再因供应商没建仓而无法下单）
  if(fromWhId) body.from_warehouse_id=fromWhId;
  if(_oe.value) body.expected_date=_oe.value;
  try{const r=await api(`/purchase-contracts/${id}/orders`,{method:"POST",body:JSON.stringify(body)});
    toast(`已下单${(r&&r.order_no)?("，单号 "+r.order_no):""}`,true);closeModal();purSub("orders",id); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}catch(e){$("#o_err").textContent=e.message;}}
// 编辑采购下单：只开放 expected_date / remark。联动单的到货日期还受「不得晚于供货单
// 到货日期」的上界约束 —— 该基准在**供货侧**，不在本弹窗 DOM 里，故只写提示文案，
// 真判据在后端 app/number_checks.linked_expected_date_guard（第 2 层）。
async function editOrder(cid, oid){
  const o=(window._purOrders||[]).find(x=>x.id==oid);
  if(!o){ toast("未找到该采购下单，请刷新后重试"); return; }
  const forked=!!o.expected_date_edited_at;
  const hint = o.supply_contract_no
    ? (forked
        ? `<div class="muted u-sub-note">本单为联动生成，已被单独调整过预计到货日期；此后供货单再改日期不会同步到本单。</div>`
        : `<div class="muted u-sub-note">本单为联动生成：目前预计到货日期仍跟随供货单，一旦在此单独修改即脱离跟随，且不得晚于供货单的预计到货日期。</div>`)
    : `<div class="muted u-sub-note">手工采购单，无对应供货单约束。</div>`;
  openModal(`<div class="sec-title">编辑采购下单 ${esc(o.order_no||"")}</div>
  <div class="muted u-sub-note">下单日期：${esc(o.order_date||"")}（不可改）｜供货合同：${esc(o.supply_contract_no||"手工下单")}</div>
  ${hint}
  <label>预计到货日期（选填）</label>${dateInputHtml({id:"oe_expected"})}
  <label>备注</label><input id="oe_remark">
  <button class="u-mt14" data-act="ContractPurchase.submitEditOrder" data-write data-args="${escA(JSON.stringify([(cid), (oid)]))}">保存</button><div id="oe_err" class="err"></div>`);
  if(o.expected_date) $("#oe_expected").value=o.expected_date;
  if(o.remark) $("#oe_remark").value=o.remark;
}
async function submitEditOrder(cid, oid){
  const _ee = checkDateField("oe_expected", { label: "预计到货日期", errId: "oe_err", required: false });
  if(!_ee.ok) return;
  const body={expected_date:_ee.value||null, remark:$("#oe_remark").value};
  try{ await api(`/purchase-contracts/${cid}/orders/${oid}`,{method:"PATCH",body:JSON.stringify(body)});
    toast("已保存",true);closeModal();purSub("orders",cid);}catch(e){ $("#oe_err").textContent=e.message; }}
async function newArrival(id){
  const c=await api("/purchase-contracts/"+id);
  // 采购到货：物资候选项 = 明细级未到货数量（ordered_qty − arrived_qty）> 0 的明细，
  // 已全部到账的物资不出现在物资下拉里。
  // ⚠️ 选定物资后的「下单单号」下拉用的是**按单** remaining
  // （purchase.py::list_orders：order.qty − Σ本单未作废到货），
  // 与 purchase_arrival_guard 的按单校验同口径；两者不要混为一级。
  const list=(c.items||[]).map(i=>({id:i.id, code:i.material_code||'', name:i.name, spec:i.spec||'', unit:i.unit||'',
    unarrive: Math.round((Number(i.ordered_qty||0)-Number(i.arrived_qty||0))*10000)/10000}))
    .filter(i=>i.unarrive>1e-9);
  openModal(`<div class="sec-title">采购到货</div>
  <label for="ar_item">物资（按物资编码选择）</label><div class="combo"><input id="ar_item" class="combo-input" autocomplete="off" ${list.length?"":"disabled"}><div id="ar_item_box" class="combo-list"></div></div>
  <label for="ar_order_no">对应下单单号（必选）</label><select id="ar_order_no" data-act="ContractPurchase.onArrOrderChange" data-ev="change" disabled><option>请先选择物资</option></select>
  <label for="ar_qty">数量（物料单位）</label><input id="ar_qty" type="number" step="any">
  <label for="ar_date">日期</label>${dateInputHtml({id:"ar_date"})}
  <label for="ar_from_wh">供应商发货仓（源仓，选填）</label><select id="ar_from_wh"><option value="">加载中…</option></select>
  <label for="ar_wh">实际到仓（目的仓，必选）</label><select id="ar_wh"><option value="">加载中…</option></select>
  <div class="muted u-sub-note">源仓 = 供应商仓；留空则由下单源仓 / 供应商仓自动解析（无仓时补建虚拟仓）。目的仓默认带出下单仓，允许改到<b>同一货权</b>的其它仓（我方仓之间可换；客户仓须同一客户）。</div>
  <label for="ar_serials">设备序列号（选填，每台一行，数量须与到货数量一致）</label><textarea id="ar_serials" rows="4" data-act="ContractSupply.validatePurchaseArrivalSerials" data-ev="input" placeholder="每台到货设备一行，例如：&#10;SN-001&#10;SN-002"></textarea><div id="ar_serial_dup"></div>
  <label for="ar_files">附件（图片 / PDF，可多选）</label>
  <input type="file" id="ar_files" multiple accept="image/*,.pdf" data-act="Attach.onArrFilesSelected" data-ev="change" data-args="[&quot;$el&quot;]">
  <div id="ar_attach_zone" class="mv6h"></div>
  <button class="u-mt14" data-act="ContractPurchase.submitArrival" data-write data-args="${escA(JSON.stringify([(id)]))}">保存</button><div id="ar_err" class="err"></div>`);
  { _arrWhAll = await whList('purchase');
    $("#ar_wh").innerHTML = whOptionsHtml(_arrWhAll, whDefaultId(_arrWhAll));
    const _sl = await whList('supplier', c.supplier_id);
    $("#ar_from_wh").innerHTML = _sl.length
      ? whOptionsHtml(_sl, whDefaultId(_sl))
      : '<option value="">— 该供应商暂无仓库，保存时自动创建虚拟仓 —</option>'; }
  window.__arrPendingAdd=[];
  window.__arrCreated=null;   // F2-08：重开弹窗清空「已建单」锚点
  bindEntityCombo("ar_item","ar_item_box",list,"输入物资编码或名称搜索…", (selId)=>{ loadPurchaseArriveOrders(id, selId); }, (m)=>`${esc(m.code||'')} | ${esc(m.name||'')}${m.spec?(' | '+esc(m.spec)):''} | 未到货 ${fmt(m.unarrive)} ${esc(m.unit||'')}`);
  const arItem=$("#ar_item");
  if(list.length){ const f=list[0]; arItem.value=`${f.code} | ${f.name}${f.spec?(' | '+f.spec):''} | 未到货 ${fmt(f.unarrive)} ${f.unit}`; arItem.setAttribute("data-sel", f.id); loadPurchaseArriveOrders(id, f.id); }
  else { arItem.placeholder = (c.items||[]).length ? "（没有未到货的物资，可能已全部到账）" : "（该合同暂无物资明细）"; }
  // 日期默认填当前日期（按本地时区取，避免 UTC 跨天偏差）
  const _n=new Date();
  const _t=_n.getFullYear()+'-'+String(_n.getMonth()+1).padStart(2,'0')+'-'+String(_n.getDate()).padStart(2,'0');
  const _dz=$("#ar_date"); if(_dz) _dz.value=_t;
  // 批 2（Q7 选项甲）：到货单号不再预填/提交——由后端在保存时分配（AR 模板），保存成功 toast 显示实际单号。
}
// 拉取本合同内「该物资」的采购下单单号，填充采购到货弹窗的「对应下单单号」下拉（参照供货到货「到货跟踪」显示方式，必选）
async function loadPurchaseArriveOrders(id, itemId){
  const sel=$("#ar_order_no"); if(!sel || !itemId) return;
  try{
    const orders=await api(`/purchase-contracts/${id}/orders?limit=500`);
    const forItem=(orders||[]).filter(o=>String(o.item_id)===String(itemId));
    // 已全部到货的下单不再出现在下拉里（remaining 已改为**按单**口径）。
    // 否则用户会选到「剩余 0」的单、填任何数量都被后端 guard 400。
    const matched=forItem.filter(o=>Number(o.remaining)>1e-9);
    if(matched.length){
      sel.disabled=false;
      sel.innerHTML='<option value="">— 请选择对应下单单号 —</option>'+
        matched.map(o=>`<option value="${esc(o.order_no)}" data-rem="${o.remaining}" data-dest="${o.deliver_to_warehouse_id||''}">${esc(o.order_no)}（下单 ${fmt(o.qty)} / 剩余 ${fmt(o.remaining)}）</option>`).join("");
    }else if(forItem.length){
      sel.disabled=true; sel.innerHTML='<option>该物资的下单已全部到货</option>';
    }else{
      sel.disabled=true; sel.innerHTML='<option>该物资暂无下单单号</option>';
    }
  }catch(e){ sel.innerHTML='<option>加载失败</option>'; }
}
/** 到货仓候选按下单收货仓的**货权**过滤（2026-11-08）。
 *  界线：我方仓之间可以换仓；客户仓必须是同一个客户。
 *  服务端 purchase.py::create_arrival 有同口径硬校验，这里只是让用户选不到非法项。 */
function onArrOrderChange(){
  const sel=document.getElementById("ar_order_no"), box=document.getElementById("ar_wh");
  if(!sel || !box || !_arrWhAll) return;
  const opt=sel.selectedOptions && sel.selectedOptions[0];
  const destId=opt ? (+opt.getAttribute("data-dest")||0) : 0;
  const dest=(_arrWhAll||[]).find(w=>String(w.id)===String(destId));
  if(!dest) return;   // 未选下单 / 取不到目的仓 ⇒ 保持全量候选，服务端仍会拦
  const owner=dest.owner_type||"self";
  const list=(_arrWhAll||[]).filter(w=>{
    const t=w.owner_type||"self";
    if(t!==owner) return false;
    return owner!=="customer" || String(w.owner_customer_id)===String(dest.owner_customer_id);
  });
  box.innerHTML=whOptionsHtml(list, destId);
}
async function submitArrival(id){const orderNo=$("#ar_order_no")?$("#ar_order_no").value.trim():"";
  if(!orderNo){ $("#ar_err").textContent="请先选择对应下单单号（必选）"; return; }
  const itemId=+$("#ar_item").getAttribute("data-sel");
  if(!itemId){ $("#ar_err").textContent="请先选择物资"; return; }
  const qty=parseFloat($("#ar_qty").value);
  if(!(qty>0)){ $("#ar_err").textContent="数量必须大于 0"; return; }
  // 硬性拦截：本次到货不得超过所选下单单号的剩余未到货数量（与后端 purchase_arrival_guard 同口径）
  const aSel=$("#ar_order_no");
  const aOpt=aSel&&aSel.selectedOptions&&aSel.selectedOptions[0];
  const arem=aOpt?parseFloat(aOpt.getAttribute("data-rem")):NaN;
  if(!isNaN(arem)&&!isNaN(qty)&&qty>arem+1e-9){ $("#ar_err").textContent=`本次到货数量(${qty})已超过该下单单号剩余未到货数量(${arem})，无法到货`; return; }
  // 序列号：选填；填写时非空行数须与到货数量一致（数量即物料单位），且不得重复
  const serEl=$("#ar_serials");
  const serialRaw=serEl?serEl.value.trim():"";
  let serialNumbers="";
  if(serialRaw){
    const serCheck=ContractSupply.validatePurchaseArrivalSerials();
    if(!serCheck.ok){ $("#ar_err").textContent="序列号存在重复，请修正后再保存"; return; }
    const cnt=serialRaw.split("\n").map(x=>x.trim()).filter(Boolean).length;
    if(Math.abs(qty-cnt)>1e-9){ $("#ar_err").textContent=`序列号数量(${cnt})与到货数量(${qty})不一致`; return; }
    serialNumbers=serialRaw;
  }
  const _ard = checkDateField("ar_date", { label: "到货日期", errId: "ar_err" });
  if(!_ard.ok) return;
  // 批 2（Q7 选项甲）：到货单号由后端分配（AR 模板），请求体不带 arrival_no；order_no 为所选的对应下单单号
  const whId=+($("#ar_wh").value||0);
  if(!whId){ $("#ar_err").textContent="请选择实际到仓（必选）"; return; }
  const fromWhId=+($("#ar_from_wh").value||0);
  const body={item_id:itemId,qty:qty,arrival_date:_ard.value,warehouse_id:whId,
    order_no:orderNo};
  // 源仓选填：留空 ⇒ 后端按「下单源仓 → 供应商仓（无则补建）」解析
  if(fromWhId) body.from_warehouse_id=fromWhId;
  if(serialNumbers) body.serial_numbers=serialNumbers;
  // F2-08：建单与附件拆两段容错 —— 建单成功即锁定（存 __arrCreated，重试只补剩余附件，不重复建单）；
  //        已成功的附件逐个从待传列表移除，失败项保留可续传。
  const _aBtn = document.querySelector('#modalBody button[data-act="ContractPurchase.submitArrival"]');
  if (_aBtn) { if (_aBtn.disabled) return; _aBtn.disabled = true; }
  try{
    let r = window.__arrCreated;
    if (!r) {
      r = await api(`/purchase-contracts/${id}/arrivals`,{method:"POST",body:JSON.stringify(body)});
      window.__arrCreated = r;   // 建单成功锚点
    }
    const pending = window.__arrPendingAdd || [];
    if(r && r.id && pending.length){
      // 本次到货提交 = 一个批次（2026-12-17）：多个附件逐文件请求共用批号
      const batchId = global.newBatchId();
      const failed = [];
      for(const f of pending){
        const cat=((f.type&&f.type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name))?"photo":"doc";
        try{
          await apiFile(`/attachments?owner_type=purchase_arrival&owner_id=${r.id}&category=${cat}&batch_id=${encodeURIComponent(batchId)}`, f, "files");
          window.__arrPendingAdd = (window.__arrPendingAdd||[]).filter(x => x !== f);
        }catch(err){
          failed.push((f.name || "附件") + "：" + ((err && err.message) || err));
        }
      }
      if (window.Attach && window.Attach.renderArrAttachments) window.Attach.renderArrAttachments();
      if (failed.length){
        $("#ar_err").textContent = `到货单已创建${(r&&r.arrival_no)?("（单号 "+r.arrival_no+"）"):""}，但部分附件上传失败：${failed.join("；")}。请再次点「保存」继续上传（不会重复建单）。`;
        return;   // 不关弹窗、不清已建单锚点
      }
    }
    window.__arrPendingAdd=[];
    window.__arrCreated=null;
    toast(`已到货${(r&&r.arrival_no)?("，单号 "+r.arrival_no):""}；已生成仓库入库草稿单，请到「仓库管理」核对并过账`,true);closeModal();purSub("arrivals",id); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){
    $("#ar_err").textContent = window.__arrCreated
      ? `到货单已创建，但保存未完成：${e.message}。请再次点「保存」继续（不会重复建单）。`
      : e.message;
  } finally { if (_aBtn && _aBtn.isConnected) _aBtn.disabled = false; }}
// 采购签收：镜像供货侧 newTransfer（ContractSupply.newTransfer）——
// 关联到货单必选（仅列剩余可签收 > 0 的），数量受该到货单剩余可签收量约束
// （后端 purchase_signoff_guard 同口径），序列号从到货单已录序列号中勾选子集。
async function newSignoff(id){
  // 当前日期（本地时区），用于「日期」输入框默认值为今天
  const _d = new Date();
  const today = _d.getFullYear() + "-" + String(_d.getMonth()+1).padStart(2,"0") + "-" + String(_d.getDate()).padStart(2,"0");
  openModal(`<div class="sec-title">签收</div>
  <label>关联到货单（仅显示未签收完的到货单，必选）</label><select id="sg_arr"><option value="">加载中…</option></select>
  <label>到货目的仓（签收不选仓，自动继承）</label><div id="sg_dest" class="muted u-sub-note" title="">—</div>
  <label>数量</label><input id="sg_qty" type="number" step="0.01">
  <label>日期</label>${dateInputHtml({id:"sg_date", value:today})}
  <label>经手人</label><input id="sg_h" >
  <div id="sg_serials_box"></div>
  <button class="u-mt14" data-act="ContractPurchase.submitSignoff" data-write data-args="${escA(JSON.stringify([(id)]))}">保存</button><div id="sg_err" class="err"></div>`);
  // 签收单号不再预填/提交——由后端在保存时分配（PS 模板），保存成功 toast 显示实际单号。
  try{
    const arr=await api(`/purchase-contracts/${id}/arrivals-for-signoff?limit=500`);
    const sel=$("#sg_arr");
    const avail=(arr||[]).filter(s=>s.remaining>1e-9);  // 仅显示仍有未签收余量的到货单（已签收数量 < 到货数量）
    window._signoffArrivals = avail;  // 缓存供 change 渲染序列号使用（含 serial_numbers）
    if(!avail.length){
      if(!(arr||[]).length){ sel.innerHTML='<option value="">（该合同暂无到货单，请先在「到货」中登记到货）</option>'; }
      else { sel.innerHTML='<option value="">（所有到货单均已签收完毕，无可签收余量）</option>'; }
      sel.disabled=true;
    }
    else {
      sel.innerHTML='<option value="">— 请选择到货单 —</option>'+avail.map(s=>`<option value="${s.id}">${esc(s.arrival_no)}${s.material_code?("（"+esc(s.material_code)+"）"):""} 到货${fmt(s.qty)} / 已签收${fmt(s.signed_qty)} / 剩余${fmt(s.remaining)}</option>`).join("");
    }
    sel.addEventListener("change", renderSignoffSerials);  // 切换到货单时渲染序列号勾选区
  }catch(e){ $("#sg_err").textContent=e.message; }
}
async function submitSignoff(id){
  const arrEl=$("#sg_arr");
  const arrId=arrEl?arrEl.value:"";
  if(!arrId){ $("#sg_err").textContent="请选择关联到货单（必选）"; return; }
  const q=parseFloat($("#sg_qty").value);
  if(!(q>0)){ $("#sg_err").textContent="签收数量必须大于 0，禁止保存"; return; }
  const _sd = checkDateField("sg_date", { label: "签收日期", errId: "sg_err" });
  if(!_sd.ok) return;
  // v4 §3.5：签收不选仓、不动库存；仓由服务端继承到货目的仓
  const body={arrival_id:+arrId,qty:+$("#sg_qty").value,
    signoff_date:_sd.value,handler:$("#sg_h").value.trim()};
  // 序列号勾选校验：勾选数量须严格等于签收数量（不多不少）方可保存（同供货移交口径）
  const arr2=(window._signoffArrivals||[]).find(s=>String(s.id)===String(arrId));
  const sraw=arr2&&arr2.serial_numbers?arr2.serial_numbers.trim():"";
  const haveSerials = sraw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean).length>0;
  if(haveSerials){
    const checked=[...document.querySelectorAll(".sg_serial_cb:checked")].map(c=>c.value);
    if(Math.abs(checked.length - q) > 1e-9){
      $("#sg_err").textContent="勾选的序列号数量("+checked.length+")必须等于签收数量("+q+")，不可多也不可少"; return;
    }
    body.serial_numbers=checked.join("\n");
  }
  try{const r=await api(`/purchase-contracts/${id}/signoffs`,{method:"POST",body:JSON.stringify(body)});
    toast(`已签收${(r&&r.signoff_no)?("，单号 "+r.signoff_no):""}`,true);closeModal();purSub("signoffs",id);}catch(e){$("#sg_err").textContent=e.message;}}
// 签收弹窗的序列号勾选区渲染：镜像供货侧 renderTransferSerials（布局算法逐字同款，
// 仅 DOM id 前缀与复选框类名改为 sg_ —— 两个弹窗不会同时打开，类名各异便于静态检索）。
function renderSignoffSerials(){
  const box=$("#sg_serials_box"); if(!box) return;
  const sel=$("#sg_arr"); const sid=sel?sel.value:"";
  const arr=window._signoffArrivals||[];
  const ship=arr.find(s=>String(s.id)===String(sid));
  const dest=$("#sg_dest");
  if(dest) dest.textContent = ship ? ("仓："+(ship.warehouse_name||("仓#"+(ship.warehouse_id||"—")))) : "—";
  const raw=ship&&ship.serial_numbers?ship.serial_numbers.trim():"";
  if(!raw){ box.innerHTML='<div class="muted u-fs12 u-mt6">该到货单未录入序列号，无需勾选</div>'; return; }
  const serials=raw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  if(!serials.length){ box.innerHTML='<div class="muted u-fs12 u-mt6">该到货单未录入序列号，无需勾选</div>'; return; }
  // 整体自动排布：依据序列号数量与最大长度决定 1/2/3 列（与供货移交同算法）。
  const boxW = box.clientWidth || 360;
  const maxLen = Math.max.apply(null, serials.map(s=>[...s].length));
  const itemW = 22 + 14 + maxLen*8 + 6;        // 复选框(~22) + 1em 间距(~14) + 文字 + 内边距
  let cols = Math.max(1, Math.floor((boxW + 16) / (itemW + 16)));
  cols = Math.min(cols, serials.length);    // 不超过实际数量
  let h='<label>序列号（勾选数量须等于签收数量）</label>'
      +'<div class="sup-serialgrid">';
  serials.forEach(sn=>{ h+=`<label class="t-serialitem" title="${esc(sn)}"><input type="checkbox" class="sg_serial_cb" value="${esc(sn)}">${esc(sn)}</label>`; });
  h+='</div><div id="sg_serial_cnt" class="muted u-fs12 u-mt4"></div>';
  box.innerHTML=h;
  // 列数由 JS 按可用宽度与最长序列号算 ⇒ 走 CSSOM 设旋钮（静态部分在 `.sup-serialgrid`）
  const _sg=box.querySelector(".sup-serialgrid");
  if(_sg) _sg.style.setProperty("--cols", String(cols));
  box.querySelectorAll(".sg_serial_cb").forEach(cb=>cb.addEventListener("change", ()=>{ const n=box.querySelectorAll(".sg_serial_cb:checked").length; const c=$("#sg_serial_cnt"); if(c) c.textContent="已勾选 "+n+" 个"; }));
}
async function newPayment(id){
  // 「对应请款」必选；下拉待选项 = 本合同计价申请中 待付款金额 > 0 的期数（已全额付款的不出现）
  let applies = [];
  try { applies = await apiAll(`/purchase-contracts/${id}/pricing-applies`); }
  catch(e){ openModal(`<div class="sec-title">错误</div><div class="err">加载计价申请记录失败: ${esc(e.message)}</div>`); return; }
  // ⚠️ 缓存到模块级 let 供 onPurPaymentPricingApplyChange 判定「无具体项目请款」（不再挂 window）
  _curPurPricingApplies = applies || [];
  let options = '<option value="" selected disabled>请选择对应请款</option>';
  // F2-07：作废的计价申请不可再被选为「对应请款」（与后端 B4-05 同步）
  const livePurApplies = (_curPurPricingApplies).filter(a => !a.voided_at);
  const open = livePurApplies.filter(a => (a.pending_amount || 0) > 0);
  if(applies && applies.length>0){
    if(open.length>0){
      // 申请金额显示**净额请款额**（R-0203）：普通申请 = 含税 − 本笔抵扣，无项目请款按全额
      //   —— 与下拉里的「待付款金额」同口径，避免出现「申请 10 万却只待付 8 万」的矛盾展示。
      const netAmt=(a)=> a.is_lump_sum ? (+a.amount_with_tax||0) : ((+a.amount_with_tax||0) - (+a.deducted_amount||0));
      options += open.map(a=>`<option value="${escA(a.id)}">期数 ${esc(a.period)} | 请款金额 ${fmtMoney(netAmt(a))} | 待付款金额 ${fmtMoney(a.pending_amount)}</option>`).join('');
    }else if(livePurApplies.length === 0){
      options += '<option value="" disabled>该合同计价申请均已作废</option>';
    }else{
      options += '<option value="" disabled>该合同计价申请均已全额付款</option>';
    }
  }else{
    options += '<option value="" disabled>暂无计价申请记录</option>';
  }

  let items=[];
  let payContract=null;
  try{ const c=await api(`/purchase-contracts/${id}`); items=(c&&c.items)||[]; payContract=c; }catch(e){ console.warn("加载采购明细失败",e); }
  // ⚠️ 缓存合同数据供 onPurPaymentPricingApplyChange 计算金额上限（总额/明细已付）
  _curPayContract = payContract;
  const opts=`<option value="">（不指定，按所选请款期数对应设备的本期请款金额占比分摊）</option>`+
    items.map(it=>`<option value="${it.id}">${esc(it.name||'')}${it.spec?(' '+esc(it.spec)):''} ｜ 含税 ${fmtMoney(it.line_amount)} ｜ 已付 ${fmtMoney(it.paid_amount)}</option>`).join('');
  openModal(`<div class="sec-title">供应商付款</div>
    <label>对应请款</label><select id="py_pricing_apply" data-act="ContractPurchase.onPurPaymentPricingApplyChange" data-ev="change">${options}</select>
    <label>归属明细</label><select id="py_item">${opts}</select>
    <div id="py_hint" class="u-cmuted3 u-fs12 u-mv-4-10">选择设备则付款计入该设备；不选择则按所选请款期数对应设备的本期请款金额在本期请款总金额中的占比分摊（仅该期对应设备，非全合同所有设备）。</div>
    <label>金额</label><input id="py_amt" type="number" step="0.01" placeholder="上限：选择对应请款后自动计算">
    <label>日期</label>${dateInputHtml({id:"py_date"})}
    <label>收款方</label><input id="py_payee">
    <label>方式</label><input id="py_method" placeholder="电汇">
    <button class="u-mt14" data-act="ContractPurchase.submitPayment" data-write data-args="${escA(JSON.stringify([(id)]))}">保存</button><div id="py_err" class="err"></div>`);
  const _pd=new Date(); $("#py_date").value=_pd.getFullYear()+'-'+String(_pd.getMonth()+1).padStart(2,'0')+'-'+String(_pd.getDate()).padStart(2,'0');}
// 选择「对应请款」时，若该请款为「无具体项目请款」，则归属明细不可选（固定在「不指定」），
// 付款将在全合同范围内按各设备金额占比分摊（与供货侧 onCollectionPricingApplyChange 对称）。
// 计算「供应商付款」金额上限 = min(所选期数待付款金额, 合同总额 − 已付总额)。
// 分摊与指定归属明细都受此约束；返回 null 表示暂无上限（未选请款或数据缺失）。
function paymentCap(){
  const sel=document.getElementById('py_pricing_apply');
  if(!sel || !sel.value) return null;
  const pa=(_curPurPricingApplies||[]).find(a=>String(a.id)===String(sel.value));
  if(!pa || pa.pending_amount==null) return null;
  const pending = +(pa.pending_amount||0);
  const ct=_curPayContract;
  if(!ct) return pending;
  const total = +ct.total_amount || 0;
  const paid = (ct.items||[]).reduce((s,it)=> s + (+(it.paid_amount||0)||0), 0);
  return Math.min(pending, Math.max(total - paid, 0));
}
function onPurPaymentPricingApplyChange(){
  const sel=document.getElementById('py_pricing_apply');
  const itemSel=document.getElementById('py_item');
  const hint=document.getElementById('py_hint');
  if(!sel || !itemSel) return;
  const id=sel.value;
  const pa=(_curPurPricingApplies||[]).find(a=>String(a.id)===String(id));
  if(pa && pa.is_lump_sum){
    itemSel.disabled=true; itemSel.value="";
    if(hint) hint.textContent='该请款为「无具体项目请款」，不支持指定归属明细；本笔付款将在全合同范围内按各设备含税金额占比分摊。';
  }else{
    itemSel.disabled=false;
    if(hint) hint.textContent='选择设备则付款计入该设备；不选择则按所选请款期数对应设备的本期请款金额在本期请款总金额中的占比分摊（仅该期对应设备，非全合同所有设备）。';
  }
  // 金额上限提示：随请款选择动态刷新（保存时 submitPayment 再强校验一次）
  const amtInput=document.getElementById('py_amt');
  if(amtInput){
    const cap=paymentCap();
    amtInput.placeholder = (cap==null) ? '请先选择对应请款' : `金额上限 ${fmtMoney(cap)}`;
    amtInput.max = (cap==null) ? '' : String(cap);
  }
}
async function submitPayment(id){
  const pItemId=$("#py_item").value? +$("#py_item").value : null;
  // 金额上限强校验（前端提前拦截，后端 purchase_payment_guard 兜底）
  const amtVal=+$("#py_amt").value;
  if(isNaN(amtVal) || amtVal<=0){
    $("#py_err").textContent = "请输入有效的付款金额";
    return;
  }
  const cap=paymentCap();
  if(cap!=null && amtVal>cap+1e-9){
    $("#py_err").textContent = `本次付款金额（${fmtMoney(amtVal)}）超过上限 ${fmtMoney(cap)}（待付或合同未付，取小者），请调低金额`;
    return;
  }
  const _pyd = checkDateField("py_date", { label: "付款日期", errId: "py_err" });
  if(!_pyd.ok) return;
  // 付款单号由后端在保存时自动分配（PY 模板），请求体不带 payment_no
  const body={
    contract_id:id,                // 必填（schema 要求）
    purchase_item_id:pItemId,      // 指定归属明细；null 则按比例分摊
    pricing_apply_id:null,         // 由下方「对应请款必选」校验后填充
    amount:amtVal,
    pay_date:_pyd.value,
    payee:$("#py_payee").value.trim(),
    method:$("#py_method").value.trim()
  };
  // 对应请款必选
  const pricingApplyId = $("#py_pricing_apply").value;
  if(!pricingApplyId || pricingApplyId === ""){
    $("#py_err").textContent = "请选择对应请款";
    return;
  }
  body.pricing_apply_id = +pricingApplyId;
  try{const r=await api(`/purchase-contracts/${id}/payments`,{method:"POST",body:JSON.stringify(body)});
    toast(`已付款${(r&&r.payment_no)?("，单号 "+r.payment_no):""}`,true);closeModal();purSub("payments",id); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}catch(e){$("#py_err").textContent=e.message;}}


function donePurItems(){ closeModal(); renderPurItemsTable(_curPurData); }

/** 「完成并刷新明细」：关弹窗后**切回**物资明细子页签（与 donePurItems 的区别是后者只刷新
 *  当前表、不切页签）。收 cid = 打开弹窗时那个合同 id，故不依赖 `_cur*` 内部状态。
 *  为什么单独成函数（R-0043）：原写法是内联 onclick 里的**两条语句**
 *  （先 closeModal、再 purSub）—— 委托层只能表达单次调用，故收敛成本函数
 *  （与 contracts_supply.js 的 doneOrders / doneArrivals 同构）。 */
function donePurSub(kind, cid){ closeModal(); purSub(kind, cid); }

    /** 重新打开已关闭的采购合同（仅管理员；2026-12-28 H-07 口径 A）。成功后重渲染详情。 */
    async function reopenPurchase(cid){
      const ok = await confirmOverlay("合同已关闭。重新打开后状态回到「执行中」，可继续下单/到货/付款等操作；本次操作会记入审计。", {okText:"重新打开"});
      if(!ok) return;
      try{
        await api(`/purchase-contracts/${cid}/reopen`, {method:"POST"});
        toast("已重新打开（执行中）", true);
        purchaseDetail(cid);
      }catch(e){ toast(e.message, false); }
    }
    global.ContractPurchase = {
    reopenPurchase,
    voidOrder,
    voidArrival,
    voidPayment,
    editPurchaseContract,
    savePurchaseContract,
    editClosedInfo,
    saveClosedInfo,
    editPurItem,
    piRowFields,
    setPurPricing,
    resetPurPricing,
    _purPricingStats,
    openPricingImport,
    importPricingApply,
    openSubmitPurPricing,
    submitPurPricing,
    openLumpPurPricing,
    submitLumpPurPricing,
    showPurPricingApplyDetail,
    showPaymentShares,
    piCell,
    piPass,
    renderPurItemsTable,
    renderPiActiveFilters,
    openPurColVis,
    togglePurColVis,
    colFltListHtmlPur,
    openPurColFilter,
    refreshPurColFltList,
    togglePurColFilter,
    colFltAllPur,
    clearPurColFilter,
    clearAllPurColFilters,
    closePurColFilterPop,
    openImportPurchaseItems,
    importPurchaseItems,
    renderPurchaseImportReport,
    downloadPurchaseCodeTemplate,
    openBatchAdjustPurchase,
    importBatchAdjustPurchase,
    renderBatchAdjustPurchaseReport,
    addPurchaseItem,
    bindPurMatCombo,
    fillPurFromMat,
    savePurchaseItem,
    adjustPurQty,
    submitPurAdjust,
    purSaveTaxRate,
    listPurchase,
    onSearch,
    adjustPurchaseStatus,
    savePurchaseStatus,
    delPurchase,
    doDelPurchase,
    delPurchaseItem,
    doDelPurchaseItem,
    purchaseDetail,
    purSub,
    newPurchase,
    submitPurchase,
    newOrder,
    setPurchaseOrderRemain,
    checkPurchaseOrderQty,
    submitOrder,
    editOrder,
    submitEditOrder,
    newArrival,
    onArrOrderChange,
    loadPurchaseArriveOrders,
    submitArrival,
    newSignoff,
    submitSignoff,
    renderSignoffSerials,
    newPayment,
    paymentCap,
    onPurPaymentPricingApplyChange,
    submitPayment,
    donePurItems,
    donePurSub
  };
})(window);
