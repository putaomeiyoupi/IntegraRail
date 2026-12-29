(function (global) {
  'use strict';
/* ---------- 物资库 ---------- */
// 渲染根（R-0291 P1-B）：物资页已是独立视图，不再写进合同主面板 #panel。
//   容器在 index.html 的 #materialView > #materialPanel；两视图不能共用 id。
function _matRoot(){ return document.getElementById("materialPanel") || document.getElementById("panel"); }
// 物资库列筛选（与「物资明细」「采购明细」同构）：每列标题 ▾ 下拉 → 值清单多选 + chip + 清除全部。
// 独立状态（_matFilters）与独立浮层（#matColFilterPop），不与既有两套筛选机制耦合。
let _matAll=[], _matFilters={}, _matFltVals={};  // 筛选态由 col_filter.js 就地增删，勿重新赋值
// 分页（2026-10-27）：客户端分页（listMaterials 用 apiAll 拉全，突破默认 200 条上限）。
// 列筛选变化时 `_matFltKey` 会变 ⇒ 自动回第 1 页（过滤集变了，旧页码无意义）。
let _matPage = 1;
let _matPs = (global.Pager ? global.Pager.size("materials", 50) : 50);
let _matFltKey = "";
const MAT_COLS=[
  {k:'code', t:'编码', ty:'text'},
  {k:'name', t:'名称', ty:'text'},
  {k:'spec', t:'型号规格', ty:'text'},
  {k:'brand', t:'品牌', ty:'text'},
  // 2026-12-28（走查 L-03/L-05）：版本标签（同名+同规格+同品牌的两代配比靠它共存），列表可筛。
  {k:'version_tag', t:'版本', ty:'text'},
  {k:'unit', t:'单位', ty:'text'},
  {k:'category', t:'类别', ty:'text'},
  // v6：逐编码的整件计量标志（由散件反推整件时决定移交数量是否取整）
  // ⚠️ 列是整表共享的，只能按行给值：有 BOM 的成品显示「整件/可拆」，其余显示「—」。
  //   值只对成品有意义（arrival_cover 反推套装数时决定要不要取整），叶子物料上它不起作用。
  {k:'is_whole_unit', t:'成品交付', ty:'text'},
  // R-0291：记账模式（serial=一物一码 / quantity=数量记账）。列表直接显示中文，
  //   避免出现 serial/quantity 这种只有开发看得懂的裸值。
  {k:'tracking_mode', t:'记账模式', ty:'text'},
  // 2026-12-28（走查 L-05）：停用状态列（此前停用与在用只能靠整行灰字混排辨识，无法只看在用/已停用）。
  {k:'is_active', t:'状态', ty:'text'},
];
/** 参考价手动刷新（R-0326）：只读缓存，不影响库存金额与均价。
 *
 *  🔴 R-0361：这是**写操作**（POST 会改写该物资的参考价），点一下就生效，没有任何拦截
 *     —— 摸排时点了一次就把 M001 的参考价从「—」改成了 16,950。成功提示原本就在
 *     （原摸排结论「无成功提示」有误），缺的是**二次确认**。
 *  ⚠️ 确认框必须写明「将改写参考价」与算法口径，否则用户以为只是重新拉取显示。
 *  ⚠️ 取消时**不得发起请求**（返回在 api() 之前），否则确认框形同虚设。 */
async function refreshRefPrice(mid){
  const m = (window.__matMap||{})[mid];
  const who = m ? `「${m.code||''} ${m.name||''}」` : '该物资';
  const ok = await confirmOverlay(
    `将**改写**${who}的参考价。\n` +
    `口径：按**近 90 天采购到货**数量加权计算；窗口内无到货则退到最近一次到货价，仍无则置空。\n` +
    `参考价只是**只读缓存**，不参与任何记账，不影响库存金额与均价。`);
  if(!ok) return;
  try{
    const r = await api(`/materials/${mid}/refresh-ref-price`,{method:'POST'});
    if(r.ref_price==null){ toast('该物资没有采购到货记录，无法算出参考价'); }
    else{ toast(`参考价已刷新：含税 ${fmt(r.ref_price)}（不含税 ${fmt(r.ref_price_base)}${r.tax_default?'，默认税率 13%':''}）`, true); }
    await listMaterials();
  }catch(e){ toast(e.message); }
}

async function listMaterials(){
  // 🔴 收口列筛选浮层（2026-10-25）：物资库是**单表页**，但重新进入同样会重建表格，
  //    而浮层是 body 直属 + `position:fixed` ⇒ 不主动关就会留在旧位置上。
  //    `switchTab` / `_showView` 已覆盖常规路径，这里是**直接调用**（如其它页面跳进来）的兜底。
  App.closeAllColFilterPops();
  // ⚠️ apiAll：/materials 默认 limit=200，单页拉取会让第 201 条之后的物资**静默消失**（2026-10-27 审计）。
  // 拉全后由 Pager 做客户端分页，列筛选也作用在完整集合上。
  let ms;
  try{ ms=await apiAll("/materials"); }
  catch(e){ toast("物资库加载失败："+(e&&e.message||e)); return; }
  window.__matMap={};ms.forEach(m=>window.__matMap[m.id]=m);
  _matAll=ms;
  let h=`<div class="card">
    <div class="d-flex u-row-between u-mb8var" >
      <div class="sec-title libtag-ck" >物资库</div>
      <div class="d-flex u-g8">
        <button class="sm" data-act="Common.exportXlsx" data-args="[&quot;/export/materials&quot;, &quot;物资库.xlsx&quot;]">导出Excel</button>
        ${(!global.canPerm || global.canPerm("material:write"))?`<button class="sm" data-act="Materials.openImportMaterials">导入Excel</button>
        <button class="sm" data-act="Materials.openMaterialForm">+ 新增物资</button>`:""}
      </div>
    </div>
    <div id="matActiveFilters" class="u-mb6"></div>
    <div class="tbl-scroll"><table class="wide"><thead id="matHead"></thead><tbody id="matBody"></tbody></table></div>
    <div id="mat_pager"></div></div>`;
  _matRoot().innerHTML=h;
  renderMatTable();
}
function matFltPass(m){
  for(const col of MAT_COLS){
    const flt=_matFilters[col.k];
    // `flt` 存在即已筛选 —— **空 Set 也算**（「全不选」= 无值通过）。
    // 旧判据 `flt.size` 把空 Set 当成"未筛选" ⇒「全不选」实际等于「清除」（2026-10-25 修）。
    if(flt){
      // bool 列按业务中文展示筛选，别让用户看到 "true"/"false"
      const v = col.k==='is_whole_unit'
        ? (m[col.k]===false ? '可分割' : '整件')
        : col.k==='is_active'
        ? (m[col.k]===false ? '已停用' : '在用')
        : (m[col.k]==null?'':String(m[col.k]));
      if(!flt.has(v)) return false;
    }
  }
  return true;
}
function matAttCell(atts){
  if(!atts||!atts.length) return "—";
  return atts.map(a=>{
    const isImg=(a.mime_type&&a.mime_type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(a.storage_key);
    return isImg
      ? `<a href="${up(esc(a.url))}" target="_blank"><img src="${up(esc(a.url))}" class="att-thumb sm40" alt="附件"></a>`
      : `<a href="${up(esc(a.url))}" target="_blank" class="pill u-m1" >${esc((a.original_name||'文件').slice(0,8))}</a>`;
  }).join("");
}
/** 列筛选指纹：用于判断「过滤集变了，页码该回第 1 页」 */
function _matFltKeyOf(){
  return Object.keys(_matFilters).sort()
    .map(k=>k+':'+Array.from(_matFilters[k]||[]).sort().join(','))
    .join('|');
}
function renderMatTable(){
  const visible=_matAll.filter(matFltPass);
  // 分页（2026-10-27）：列筛选变化回第 1 页；页码越界夹回末页
  const fk=_matFltKeyOf();
  if(fk!==_matFltKey){ _matFltKey=fk; _matPage=1; }
  if(global.Pager) _matPage=Pager.clampPage(_matPage, visible.length, _matPs);
  const pageRows=global.Pager ? Pager.slice(visible,_matPage,_matPs) : visible;
  let head='<tr>';
  for(const col of MAT_COLS){
    const flt=_matFilters[col.k];
    const active=!!flt;
    head+=`<th data-col="${col.k}"><div class="d-flex u-aic u-jcsb u-g4"><span>${col.t}</span><button class="fbtn ${active?'on':''}" title="筛选本列" data-act="Materials.openMatColFilter" data-args="${escA(JSON.stringify(['$event', '$el', ('' + (col.k))]))}">▾</button></div></th>`;
  }
  head+='<th>参考价</th><th>附件</th><th>操作</th></tr>';
  let body='';
  if(!visible.length){
    body=`<tr><td colspan="${MAT_COLS.length+3}" class="muted tac u-p18" >无匹配记录</td></tr>`;
  }else{
    const canW = !global.canPerm || global.canPerm("material:write");
    // 2026-12-28（走查 M-04）：被其它物资 supersedes_material_id 指向的旧码按规则不可再启用 —— 全集判定
    const supersededIds = new Set((_matAll || []).map(x => Number(x.supersedes_material_id)).filter(Boolean));
    pageRows.forEach(m=>{
      const _isSuperseded = supersededIds.has(Number(m.id));
      const writeBtns = canW
        ? `<button class="ghost sm" data-act="Materials.openMaterialForm" data-args="${escA(JSON.stringify([(m.id)]))}">编辑</button> <button class="ghost sm" data-act="Materials.materialBom" data-args="${escA(JSON.stringify([(m.id)]))}">套装组成</button> <button class="ghost sm" data-act="Materials.openCopyMaterialForm" data-args="${escA(JSON.stringify([(m.id)]))}" title="复制属性与直接子件，生成新编码（L2 下改配比的唯一出口）">复制为新编码</button> ${m.is_active===false
        ? (_isSuperseded
            ? `<button class="ghost sm" disabled title="该物资已被新编码替代，按规则不可再启用；如确需再用请新建物资">启用</button>`
            : `<button class="ghost sm" data-act="Materials.activateMaterial" data-args="${escA(JSON.stringify([(m.id)]))}">启用</button>`)
        : `<button class="sm u-btn-bad" data-act="Materials.deleteMaterial" data-args="${escA(JSON.stringify([(m.id)]))}">停用</button>`}`
        : "";
      // R-0366：停用行加**整行** class（mat-off），不再只靠名称列一行灰色小字 ——
      //   长列表扫视时那行小字极易漏看。名称列标记保留（无障碍/复制文本时仍有字面说明）。
      const offCls = m.is_active===false ? ' class="mat-off"' : '';
      body+=`<tr${offCls}><td>${esc(m.code)}</td><td>${esc(m.name)}${m.is_active===false?' <span class="muted u-fs12">（已停用）</span>':''}</td><td>${esc(m.spec)}</td><td>${esc(m.brand||'')}</td><td>${esc(m.version_tag||'—')}</td><td>${esc(m.unit)}</td><td>${esc(m.category)}</td><td>${m.has_bom?(m.is_whole_unit===false?'可拆':'整件'):'—'}</td><td>${m.tracking_mode==='serial'?'一物一码':'数量记账'}</td><td>${m.is_active===false?'<span class="muted">已停用</span>':'在用'}</td><td>${m.ref_price!=null?fmt(m.ref_price):'—'}</td><td>${matAttCell(m.attachments)}</td><td><button class="ghost sm" data-act="Materials.materialHistory" data-args="${escA(JSON.stringify([(m.id)]))}">过往统计</button> ${canW?`<button class="ghost sm" data-act="Materials.refreshRefPrice" data-args="${escA(JSON.stringify([(m.id)]))}" title="按近 90 天到货加权重算并写回参考价缓存（不影响记账）">刷参考价</button> `:''}${writeBtns}</td></tr>`;
    });
  }
  const he=$("#matHead"), bo=$("#matBody");
  if(he) he.innerHTML=head;
  if(bo) bo.innerHTML=body;
  _renderMatPager(visible.length);
  renderMatActiveFilters();
}
/** 渲染物资库分页条（控件只装在 #mat_pager，表体重绘不会把它冲掉） */
function _renderMatPager(total){
  const box=$("#mat_pager"); if(!box || !global.Pager) return;
  Pager.render(box,{
    page:_matPage, pageSize:_matPs, total, storageKey:"materials",
    onChange:function(v){ _matPage=v.page; _matPs=v.pageSize; renderMatTable(); },
  });
}
function renderMatActiveFilters(){
  const box=$("#matActiveFilters"); if(!box) return;
  const chips=[];
  for(const col of MAT_COLS){
    const flt=_matFilters[col.k];
    if(flt){
      // 空 Set = 用户点了「全不选」⇒ **必须给出 chip**，否则表格空了却找不到任何筛选痕迹。
      const vals = flt.size
        ? [...flt].map(v=>v===''?'（空）':v).join('、')
        : '<b>（未选任何值）</b>';
      chips.push(`<span class="chip">${col.t}: ${flt.size ? esc(vals) : vals} <button class="x" title="清除本列筛选" data-act="Materials.clearMatColFilter" data-args="${escA(JSON.stringify([('' + (col.k))]))}">×</button></span>`);
    }
  }
  box.innerHTML = chips.length ? `<span class="muted">筛选中：</span>${chips.join('')} <button class="ghost sm" data-act="Materials.clearAllMatColFilters">清除全部</button>` : '';
}
/* ---------- 列筛选浮层（实现已收敛到 col_filter.js —— 审计批次 G2，2026-09-11） ----------
   本页只留「同名薄壳 + 一处配置」。
   ⚠️ 与原实现**唯一有意保留的差异**：原 `matColFltListHtml` 没有 `col.ty==='num'`
      数值排序分支（物资库所有列都是 `ty:'text'`，行为本就等价），故 `numericSort:false`
      显式关掉，不顺手替它打开。
   ⚠️ 产出 HTML 由单行写法变为共享层的多行写法：`<label>` 内部标签间多出换行/缩进空白，
      但 `<label>` 是 `d-flex`（flex 容器，空白文本节点不成 flex item）→ **渲染等价**。 */
const _cf = window.ColFilter.scaffold({
  ns:'Materials',
  ids:{pop:'matColFilterPop', search:'matColFltSearch', list:'matColFltList'},
  cols:()=>MAT_COLS,
  rows:()=>_matAll,
  // v6/D3：列筛选的候选值与 `matFltPass` 必须同一口径（业务中文），
  // 否则浮层列 true/false、过滤集却按「整件 / 可分割」比对 ⇒ 一勾就空表。
  rowFields:m=>({...m, is_whole_unit: m.is_whole_unit===false ? '可分割' : '整件',
                 is_active: m.is_active===false ? '已停用' : '在用'}),
  filters:_matFilters, vals:_matFltVals,
  render:()=>{ renderMatTable(); renderMatActiveFilters(); },
  toggle:'toggleMatColFilter', clearOne:'clearMatColFilter', refresh:'refreshMatColFltList', all:'matColFltAll',
  numericSort:false,
});
function matColFltListHtml(k){ return _cf.listHtml(k); }
function openMatColFilter(ev,btn,k){ return _cf.open(ev,btn,k); }
function refreshMatColFltList(k){ return _cf.refresh(k); }
function toggleMatColFilter(k,val,on){ return _cf.toggle(k,val,on); }
function matColFltAll(k,on){ return _cf.all(k,on); }
function clearMatColFilter(k){ return _cf.clearOne(k); }
function clearAllMatColFilters(){ return _cf.clearAll(); }
function closeMatColFilterPop(){ return _cf.close(); }

/* ---------- 物资过往统计（物资库行内「过往统计」按钮） ----------
   整页切到卡片视图：分「供货」「采购」两部分，各自列出该物资在各合同中的历史记录
   （合同号 / 合同方 / 数量 / 单价）；全部只读。点「返回物资库」回到列表。 */
async function materialHistory(mid){
  App.closeAllColFilterPops();   // 离开表格视图，收掉可能悬空的筛选浮层
  _matRoot().innerHTML=`<div class="card"><div class="muted">加载中…</div></div>`;
  let d;
  try{ d=await api("/materials/"+mid+"/history"); }
  catch(e){ _matRoot().innerHTML=`<div class="card"><div class="u-cbad">加载失败：${esc(e.message)}</div><div class="u-mt10"><button class="ghost sm" data-act="Materials.listMaterials">返回物资库</button></div></div>`; return; }
  const mat=d.material||{};
  const head=`<div class="d-flex u-row-between u-mb8var" >
      <div class="sec-title libtag-ck" >物资过往统计</div>
      <button class="ghost sm" data-act="Materials.listMaterials">返回物资库</button>
    </div>
    <div class="muted u-mb14" >${esc(mat.code||'')}　<b>${esc(mat.name||'')}</b>${mat.spec?('　'+esc(mat.spec)):''}${mat.unit?('　'+esc(mat.unit)):''}</div>`;
  const metricBox=(label, val)=>`<div class="fx1 mat-metric">
      <div class="muted u-fs12">${label}</div>
      <div class="u-fs16 fw600 u-mt2">${val}</div>
    </div>`;
  const sec=(title, rows, totalQty, totalAmt)=>{
    let t=`<div class="sec-title u-mv16-6" >${title}（${rows.length}）</div>`;
    if(!rows.length){
      t+=`<div class="muted u-py12" >暂无记录</div>`;
    }else{
      const prices=rows.map(r=>Number(r.unit_price||0));
      const maxP=prices.length?Math.max(...prices):0;
      const minP=prices.length?Math.min(...prices):0;
      const avgP=prices.length?prices.reduce((a,b)=>a+b,0)/prices.length:0;
      const wAvg=totalQty>0?totalAmt/totalQty:0;   // 数量加权平均 = Σ(数量×单价)/Σ数量 = 金额(不含税)合计 / 数量合计
      t+=`<div class="d-flex u-tags-wrap u-mb10 u-gap10">
        ${metricBox("历史最高价(不含税)", fmt(maxP))}
        ${metricBox("历史最低价(不含税)", fmt(minP))}
        ${metricBox("平均价(不含税)", fmt(avgP))}
        ${metricBox("数量加权平均价(不含税)", fmt(wAvg))}
      </div>`;
      t+=`<div class="tbl-scroll"><table class="wide"><thead><tr>
        <th>合同号</th><th>合同方</th><th>数量</th><th>不含税单价</th><th>状态</th>
      </tr></thead><tbody>`;
      // R-0359（2026-12-11）：状态列原先是 `esc(r.status||'')` —— 直出后端枚举（draft/active…），
      //   与其它页面的「草稿/执行中」口径不一致。改走 common.js 的 statusPillStrict：
      //   已登记的值显示中文徽标；未登记的值显示「未知」而不是把英文枚举露给用户。
      rows.forEach(r=>{
        t+=`<tr>
          <td>${esc(r.contract_no||'')}</td>
          <td>${esc(r.party||'')}</td>
          <td>${fmt(r.qty)}</td>
          <td>${fmt(r.unit_price)}</td>
          <td>${statusPillStrict(r.status)}</td>
        </tr>`;
      });
      t+=`</tbody></table></div>`;
      t+=`<div class="muted u-sub-note">合计：数量 ${fmt(totalQty)}　金额(不含税) ${fmt(totalAmt)}</div>`;
    }
    return t;
  };
  const sq=d.supply.reduce((s,r)=>s+Number(r.qty||0),0);
  const sa=d.supply.reduce((s,r)=>s+Number(r.qty||0)*Number(r.unit_price||0),0);
  const pq=d.purchase.reduce((s,r)=>s+Number(r.qty||0),0);
  const pa=d.purchase.reduce((s,r)=>s+Number(r.qty||0)*Number(r.unit_price||0),0);
  _matRoot().innerHTML=`<div class="card">${head}
    ${sec("供货", d.supply||[], sq, sa)}
    ${sec("采购", d.purchase||[], pq, pa)}
  </div>`;
}

/* ---------- 套装组成（BOM）树形子表（2026-11-07） ----------
   入口：物资库行内「套装组成」→ 整页切到该物资的 BOM 树。
   任意节点下可加子件；缩进走 `data-lvl` + `Tree.rowsInto`（缩进机制的唯一范式）。
   后端的成环 / 深度校验会返回带路径的 400，前端直接展示该文案。 */
let _bomMid = 0, _bomData = null, _bomMats = [];
// 当前"给谁加子件"的父件 id（0 = 根成品）。点树行的「+ 子件」时改这里，
// 否则表单永远只能给根加 —— 那就成了"任意节点都能加"的假实现。
let _bomParentMid = 0;
async function materialBom(mid){
  App.closeAllColFilterPops();
  _matRoot().innerHTML=`<div class="card"><div class="muted">加载中…</div></div>`;
  try{
    const [d, mats] = await Promise.all([
      api("/materials/"+mid+"/bom"),
      // P1 / B3c：子件候选走瘦接口（与合同明细下拉同口径，不带附件/图片字段）
      apiAll("/materials/options"),
    ]);
    _bomMid = mid; _bomData = d; _bomMats = mats || []; _bomParentMid = 0;
  }catch(e){
    _matRoot().innerHTML=`<div class="card"><div class="u-cbad">加载失败：${esc(e.message)}</div>
      <div class="u-mt10"><button class="ghost sm" data-act="Materials.listMaterials">返回物资库</button></div></div>`;
    return;
  }
  renderBomView();
}
/** 当前**父件**的 BOM 编辑级别（P1 / B3c）。
 *  ⚠️ 锁是按「你要改的那个父件」判的，不是按根成品：根成品已下单（L2）时，
 *     它下面的子装配可能从未进过合同（L0）—— 点「+ 子件」进去后必须仍能改它的配方。
 *     后端 `BomTreeOut.edit_state` = 根；每行 `edit_state` = 该子件作为父件时的级别。 */
function currentBomState(){
  const d = _bomData || {};
  if(_bomParentMid){
    const row = (d.rows||[]).find(r=>Number(r.material_id)===Number(_bomParentMid));
    if(row && row.edit_state) return row.edit_state;
  }
  return d.edit_state || "L0";
}
function renderBomView(){
  const d = _bomData || {};
  // P1 / B3c：三级锁（判据真源在后端 `contract_rules.bom_edit_states`，由接口逐节点透出）。
  // L2 = 下单后永久锁定 ⇒ 表单与行内写按钮全部 disabled（不靠「点下去再报错」）。
  const state = currentBomState();
  const locked = state === "L2";
  const dis = locked ? "disabled" : "";
  const lockTitle = locked
    ? ' title="该物资已有下单记录，套装组成已锁定；如需改变配比，请用「复制为新编码」"' : "";
  const banner = state === "L2"
    ? `<div class="bom-lock bom-lock-bad">该物资已有下单记录，配比已锁定；如需改变配比，请用「复制为新编码」</div>`
    : (state === "L1"
        ? `<div class="bom-lock bom-lock-warn">该物资已进入合同：修改套装组成需填写原因</div>`
        : "");
  // 父件 = 当前选中节点（0 时回落到根成品）
  const parentMid = _bomParentMid || _bomMid;
  const prow = ((d.rows) || []).find(r => Number(r.material_id) === Number(_bomParentMid));
  const parentLabel = _bomParentMid
    ? (prow ? (prow.material_code || '') + ' · ' + (prow.material_name || '') : ('#' + _bomParentMid))
    : ((d.material_code || '') + ' · ' + (d.material_name || ''));
  const opts = (_bomMats||[]).filter(m=>m.id!==parentMid && m.is_active!==false)
    .map(m=>`<option value="${m.id}">${esc(m.code+' · '+m.name)}</option>`).join('');
  _matRoot().innerHTML=`<div class="card">
    ${banner}
    <div class="d-flex u-row-between u-mb8var">
      <div class="sec-title libtag-ck">套装组成（BOM）</div>
      <button class="ghost sm" data-act="Materials.listMaterials">返回物资库</button>
    </div>
    <div class="muted u-mb14">成品：<b>${esc(d.material_code||'')}</b>　${esc(d.material_name||'')}${d.unit?('　单位：'+esc(d.unit)):''}</div>
    <div class="d-flex u-g8 u-aic u-fww u-mb10">
      <span class="muted u-fs12">当前父件：<b>${esc(parentLabel)}</b></span>
      ${_bomParentMid ? `<button class="ghost sm" data-act="Materials.addBomChild" data-args="[0]">改回根成品</button>` : ''}
      <select id="bom_comp" class="u-w320"${dis}${lockTitle}><option value="">— 选择子件（物资）—</option>${opts}</select>
      <input id="bom_qty" type="number" step="0.0001" min="0.0001" class="u-w100" placeholder="每 1 单位用量"${dis}${lockTitle}>
      <button class="sm primary" data-act="Materials.addBom"${dis}${lockTitle}>+ 添加子件</button>
      <span class="muted u-fs12">任意节点下都可加子件（点行内「+ 子件」切换父件）；保存时会做成环与 10 层深度校验。</span>
    </div>
    <div class="tbl-scroll"><table class="wide"><thead><tr>
      <th>子件编码 / 名称</th><th class="u-tar">相对父件用量</th><th class="u-tar">相对成品用量</th>
      <th>层级</th><th>状态</th><th>操作</th>
    </tr></thead><tbody id="bomBody"></tbody></table></div>
    <div id="bom_err" class="err u-mt10"></div>
    <div class="muted u-para u-fs11">套装（BOM）只描述"1 个成品由多少组件组成"；成品本身<b>不落库存</b>，
      库存只记组件与"本来就有库存"的半成品。可配套数在「仓库管理 → 库存 → 可配套」查看。</div>
  </div>`;
  Tree.rowsInto($("#bomBody"), bomRowsHtml(d));
}
/** BOM 树行（唯一生产者：缩进层级写 `data-lvl`，由 Tree.rowsInto → CSSOM 落地） */
function bomRowsHtml(d){
  const rows = (d && d.rows) || [];
  // P1 / B3c：行内写按钮（改用量 / 停用 / 启用 / 删除）改的是「**该行父件** → 本子件」这条边
  // ⇒ 禁用必须按 `r.parent_edit_state` 判，**不能**用 `currentBomState()`（那是当前视图父件）。
  // 表格始终渲染整棵树：根 L2 时点「+ 子件」进到 L0 子装配，根直属行仍必须是锁定态。
  // 「+ 子件」只是切换当前父件（导航/查看），保持可用。
  const lockTtl = ' title="该物资已有下单记录，套装组成已锁定；如需改变配比，请用「复制为新编码」"';
  const rowDis = r => (r.parent_edit_state === "L2") ? "disabled" : "";
  const rowTtl = r => (r.parent_edit_state === "L2") ? lockTtl : "";
  if(!rows.length){
    return `<tr><td colspan="6" class="muted tac u-p18">暂无组成；请选择子件后点「添加子件」</td></tr>`;
  }
  return rows.map(r=>`<tr>
    <td data-lvl="${r.depth}">${esc(r.material_code||'')} · ${esc(r.material_name||'')}</td>
    <td class="u-tar">${fmt(r.qty_per)}</td>
    <td class="u-tar">${fmt(r.qty_total)}</td>
    <td class="muted u-fs12">${esc(r.path||'')}</td>
    <td>${r.is_active===false?'<span class="pill bad">停用</span>':'<span class="pill ok">启用</span>'}</td>
    <td>
      <button class="ghost sm" data-act="Materials.addBomChild" data-args="${escA(JSON.stringify([r.material_id]))}">+ 子件</button>
      <button class="ghost sm" data-act="Materials.editBomQty" data-args="${escA(JSON.stringify([(r.id), (r.qty_per)]))}"${rowDis(r)}${rowTtl(r)}>改用量</button>
      <button class="ghost sm" data-act="Materials.toggleBom" data-args="${escA(JSON.stringify([(r.id), (r.is_active===false)]))}"${rowDis(r)}${rowTtl(r)}>${r.is_active===false?'启用':'停用'}</button>
      <button class="sm u-btn-bad" data-act="Materials.delBom" data-args="${escA(JSON.stringify([(r.id)]))}"${rowDis(r)}${rowTtl(r)}>删除</button>
    </td></tr>`).join("");
}
/** L1 的强制原因（P1 / B2 后端要求，B3c 补前端入口）。
 *  返回 ""（L0 无需原因）/ 原因字符串 / null（用户取消或没填）。 */
async function bomReason(){
  // ⚠️ 用**当前父件**的级别（不是根成品）：改的是当前父件的配方。
  if(currentBomState() !== "L1") return "";
  const v = await promptDialog("修改套装组成的原因（必填）");
  if(v == null) return null;
  const t = String(v).trim();
  if(!t){ toast("必须填写原因，已取消本次修改"); return null; }
  return t;
}
/** 切换「给谁加子件」：mid=0 回到根成品。真正的成环/深度校验在服务端。 */
function addBomChild(mid){
  _bomParentMid = Number(mid) || 0;
  renderBomView();
}
async function addBom(){
  const err = $("#bom_err"); if(err) err.textContent="";
  const parentMid = _bomParentMid || _bomMid;
  const cid = +($("#bom_comp") && $("#bom_comp").value || 0);
  const qty = parseFloat($("#bom_qty") && $("#bom_qty").value);
  if(!cid){ err.textContent="请选择子件物资"; return; }
  if(!(qty>0)){ err.textContent="每 1 单位父件所需数量必须大于 0"; return; }
  const reason = await bomReason();       // L1 强制原因；L0 返回 ""；取消/空 → null
  if(reason === null) return;
  try{
    // ⚠️ 不要在非根节点操作后直接用响应渲染：`POST /materials/{parent}/bom` 返回的是
    // **以 parent 为根**的子树，直接赋给 _bomData 会让整棵树"缩水"成子树
    // （页头仍写成品 A、qty_total 却变成相对 B 的值）。
    // 与 delBom 保持一致：操作成功后一律重拉**根成品**的树。
    const body = {component_material_id: cid, qty_per: qty};
    if(reason) body.reason = reason;
    await api(`/materials/${parentMid}/bom`, {method:"POST", body: JSON.stringify(body)});
    _bomData = await api(`/materials/${_bomMid}/bom`);
    renderBomView();
    toast("已添加子件", true);
  }catch(e){ err.textContent=(e&&e.message)||String(e); }
}
async function toggleBom(rid, activate){
  const reason = await bomReason();       // L1 强制原因
  if(reason === null) return;
  try{
    const body = {is_active: !!activate};
    if(reason) body.reason = reason;
    await api(`/materials/bom-rows/${rid}`, {method:"PATCH", body: JSON.stringify(body)});
    _bomData = await api(`/materials/${_bomMid}/bom`);   // 同上：始终重拉根树
    renderBomView();
  }catch(e){ toast("操作失败："+(e&&e.message||e)); }
}
async function editBomQty(rid, old){
  const v = await promptDialog("每 1 单位父件所需数量", String(old==null?1:old));
  if(v===null) return;
  const qty = parseFloat(v);
  if(!(qty>0)){ toast("用量必须大于 0"); return; }
  const reason = await bomReason();       // L1 强制原因（改用量同样是「改配比」）
  if(reason === null) return;
  try{
    const body = {qty_per: qty};
    if(reason) body.reason = reason;
    await api(`/materials/bom-rows/${rid}`, {method:"PATCH", body: JSON.stringify(body)});
    _bomData = await api(`/materials/${_bomMid}/bom`);   // 同上：始终重拉根树
    renderBomView();
  }catch(e){ toast("保存失败："+(e&&e.message||e)); }
}
async function delBom(rid){
  const ok=await confirmOverlay("删除这条套装组成？\n历史单据（库存流水）不受影响。");
  if(!ok) return;
  const reason = await bomReason();       // L1 强制原因；DELETE 无 body ⇒ 走 query
  if(reason === null) return;
  try{
    const q = reason ? `?reason=${encodeURIComponent(reason)}` : "";
    await api(`/materials/bom-rows/${rid}${q}`, {method:"DELETE"});
    _bomData = await api(`/materials/${_bomMid}/bom`);
    renderBomView();
    toast("已删除", true);
  }catch(e){ toast("删除失败："+(e&&e.message||e)); }
}

/* ---------- 复制为新编码（含套装组成）—— P1 / B3c ----------
   方案 §4.1 第 4 条：L2 下改变配比的**唯一**出口。前端只负责填新码/版本/名称与
   「是否停用源」，其余（属性继承、直接子件复制、替代关系、留痕、单事务）全在后端。 */
function openCopyMaterialForm(mid){
  const m = (window.__matMap||{})[mid];
  if(!m){ toast("物资不存在，请刷新列表"); return; }
  const cur = m.version_tag ? ` · ${esc(m.version_tag)}` : "";
  openModal(`<div class="sec-title">复制为新编码（含套装组成）</div>
    <div class="muted u-fs12 u-mb10">源物资：<b>${esc(m.code)}</b> ${esc(m.name)}${cur}${m.is_active===false?'（已停用）':''}</div>
    <div class="muted u-fs12 u-mb10">新编码由系统按编号规则自动分配（无需手填）。</div>
    <label>版本（可选；同名同规格的两代配比靠它区分）</label>
    <input id="cp_vtag" maxlength="20" placeholder="如 B" autocomplete="off">
    <label>名称（默认与源物资相同）</label>
    <input id="cp_name" value="${esc(m.name||'')}">
    <label class="d-flex u-aic"><input type="checkbox" id="cp_deact" class="libtag-ck u-wauto"> 复制后停用源物资（旧码只退役、不回修；默认不停用）</label>
    <div id="cp_err" class="err"></div>
    <button class="u-mt14" data-act="Materials.saveCopyMaterial" data-args="${escA(JSON.stringify([mid]))}">复制</button>`);
}
async function saveCopyMaterial(mid){
  const err=$("#cp_err"); if(err) err.textContent="";
  const vtag=($("#cp_vtag").value||"").trim();
  const name=($("#cp_name").value||"").trim();
  const body={
    version_tag: vtag || null,
    name: name || null,
    deactivate_source: !!($("#cp_deact") && $("#cp_deact").checked),
  };
  try{
    const created = await api(`/materials/${mid}/copy`, {method:"POST", body: JSON.stringify(body)});
    toast(`已复制为 ${created.code}`, true);
    closeModal();
    await listMaterials();
    // 直接打开新物资的套装组成：让用户当场确认 BOM 已带过来（否则「复制成功」是看不见的）
    await materialBom(created.id);
  }catch(e){ if(err) err.textContent=(e&&e.message)||String(e); }
}

/* ---------- 物资 Excel 导入 ---------- */
function openImportMaterials(){
  openModal(`<div class="sec-title">导入物资（Excel）</div>
    <div class="muted u-fs12 u-mv6-10" >支持列：<b>名称</b>、<b>型号规格</b>、<b>品牌</b>、<b>单位</b>、<b>类别</b>、<b>版本（可选）</b>、<b>成品交付（可选，原「整件计量」）</b>、<b>停用状态（可选）</b>、<b>记账模式（可选）</b>。<b>名称 / 单位 / 类别</b>为必需列（模板缺这三列任一则整批无法导入）；<b>型号规格 / 品牌</b>缺失则该行记「失败」、其余行照常导入。「成品交付」填「是 / 否」（或 true / false、1 / 0），留空默认「是」＝由散件反推整件时数量只取整数；「否」允许小数；「停用状态」填「已停用」的行跳过不导入；「记账模式」填「一物一码 / 数量记账」，留空默认「数量记账」（填了无法识别的值该行记「失败」）。系统按「<b>名称 + 型号规格 + 品牌 + 版本</b>」<b>四元组</b>去重（忽略大小写与空格），新增物资自动编码。<b>请勿填写编码列</b>——若检测到编码列会忽略其内容并给出提示。</div>
    <div class="d-flex u-row-mb u-mb10var" >
      <button class="sm" data-act="Common.exportXlsx" data-args="[&quot;/export/materials-template&quot;, &quot;物资导入模板.xlsx&quot;]">下载导入模板</button>
      <span class="muted u-fs12">（按模板填写后上传）</span>
    </div>
    <input type="file" id="imp_file" accept=".xlsx">
    <div class="u-mt12 u-row u-df" >
      <button class="sm" data-act="Materials.importMaterials">开始导入</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>
    <div id="imp_err" class="err"></div>`);
}
async function importMaterials(){
  const f=$("#imp_file").files[0];
  if(!f){$("#imp_err").textContent="请先选择 Excel 文件";return;}
  $("#imp_err").textContent="导入中…";
  try{
    const res=await apiFile("/materials/import",f,"file");
    renderImportReport(res);
  }catch(e){$("#imp_err").textContent=e.message;}
}
function renderImportReport(r){
  const tag=it=>it==="created"?`<span class="pill ok">新增</span>`
    : it==="duplicate"?`<span class="pill warn">重复排除</span>`
    : `<span class="pill bad">失败</span>`;
  const rows=(r.log||[]).map(it=>`<tr><td>${it.row}</td><td>${esc(it.name||'')}</td><td>${esc(it.spec||'')}</td><td>${esc(it.brand||'')}</td><td>${tag(it.action)}</td><td>${esc(it.code||'')}</td><td class="muted u-fs12">${esc(it.reason||'')}</td></tr>`).join('');
  // 批 2-D：非致命提示（如检测到旧模板「编码」列被忽略）展示在汇总区上方
  const warns=(r.warnings||[]).map(w=>`<div class="err u-fs12 u-my2" >⚠ ${esc(w)}</div>`).join("");
  // 结果文件（原文件追加「导入结果 / 分配编码」两列，/uploads 鉴权通道下载）
  const dlBtn=r.result_file_url?`<button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + (esc(r.result_file_url))), '导入结果.xlsx']))}">下载结果文件</button>`:"";
  openModal(`<div class="sec-title">导入结果</div>
    <div class="d-flex u-tags-wrap u-my10 u-fs14 u-gap18">
      <div>总行数：<b>${r.total}</b></div>
      <div>新增：<b class="c-ok u-cwarn">${r.created}</b></div>
      <div>重复排除：<b >${r.duplicates}</b></div>
      <div>失败（缺必填字段）：<b class="c-bad">${r.failed}</b></div>
    </div>
    ${warns}
    <div class="u-scroll u-mxh340" ><table><thead><tr><th>行号</th><th>名称</th><th>型号规格</th><th>品牌</th><th>结果</th><th>分配编码</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="u-mt12 u-tags-wrap u-df" >
      <button class="sm" data-act="Materials.listMaterials">完成并刷新列表</button>
      <button class="ghost sm" data-act="Materials.openImportMaterials">继续导入</button>
      ${dlBtn}
    </div>`);
}

/* ---------- 供货明细 Excel 导入 ---------- */
async function openMaterialForm(id){
  const m = (id && window.__matMap) ? window.__matMap[id] : null;
  const mats = Object.values(window.__matMap||{});
  const brands = uniq(mats.map(x=>x.brand));
  const units = uniq(mats.map(x=>x.unit));
  const cats = uniq(mats.map(x=>x.category));
  // 批 2-A（Q7 选项甲）：编码由后端在保存时分配——新增弹窗不再显示编码行/不做前端取号；
  // 编辑时仅只读展示既有编码供参考（编码不在请求体中提交，PATCH 不携带即保持不变）。
  const codeRow = m ? `<label>物资编码（自动生成，不可修改）</label><input value="${esc(m.code)}" disabled>` : "";
  openModal(`<div class="sec-title u-cbad2 u-cbad2 u-cbad2">${id?"编辑":"新增"}物资</div>
    ${codeRow}
    <label>名称（设备名称）<span >*</span></label><input id="m_name" value="${m?esc(m.name):''}">
    <label>型号规格<span >*</span></label><input id="m_spec" value="${m?esc(m.spec):''}">
    <label>品牌（选择或输入新值）<span >*</span></label>
    <div class="combo"><input id="m_brand" class="combo-input" value="${m?esc(m.brand||''):''}" placeholder="选择或输入" autocomplete="off"><div id="m_brand_box" class="combo-list"></div></div>
    <label>版本（选填）</label>
    <input id="m_version" maxlength="20" value="${m?esc(m.version_tag||''):''}" placeholder="如 V1 / 2026 款；同名同规格同品牌的不同配比靠它区分">
    <label>单位（选择或输入新值）${id?"":"<span class=\"u-cbad2\">*</span>"}</label>
    <div class="combo"><input id="m_unit" class="combo-input" value="${m?esc(m.unit):''}" placeholder="选择或输入（必填）" autocomplete="off"><div id="m_unit_box" class="combo-list"></div></div>
    <label>类别（选择或输入新值）${id?"":"<span class=\"u-cbad2\">*</span>"}</label>
    <div class="combo"><input id="m_category" class="combo-input" value="${m?esc(m.category||''):''}" placeholder="选择或输入（必填）" autocomplete="off"><div id="m_cat_box" class="combo-list"></div></div>
    <div class="muted u-fs12 u-mt4">类别是<b>自由文本标签</b>（用于筛选/资料库「物资」树的一个叶子），<b>不会</b>按 <code>/</code> 或 <code>&gt;</code> 拆成层级——填「温室结构/覆盖系统」仍是一整个类别。要分层请用合同的四级分类（本字段与它是两套概念）。</div>
    <label class="d-flex u-aic"><input type="checkbox" id="m_whole" class="libtag-ck u-wauto" ${(!m || m.is_whole_unit!==false)?'checked':''}> 成品交付取整（仅对<b>套装成品</b>有效：到货散件反推「能组成几套」时取整；不勾选＝允许 3.5 套这类非整数交付）</label>
    <div class="muted u-fs12 u-mt4">对没有套装组成的物料（螺丝、线缆、耗材）这个开关<b>不起作用</b>——数量物料本来就能填小数。列表里也只有成品会显示「整件/可拆」，其余显示「—」。</div>
    <label>记账模式（R-0291：决定这件物资要不要一物一码）</label>
    <select id="m_tracking">
      <option value="quantity"${(!m || (m.tracking_mode||"quantity")==="quantity")?" selected":""}>数量记账（耗材 / 线缆：只记数量，不生成个体码）</option>
      <option value="serial"${(m && m.tracking_mode==="serial")?" selected":""}>一物一码（设备 / 整机：每件生成唯一实物码，可扫码追溯）</option>
    </select>
    <div class="muted u-fs12 u-mt4">改成「一物一码」后，入库时会按件生成编码（格式：物资编码-6位件号-校验位）；<b>已有库存或已建码时不能切换</b>，需先清零或停用后新建。</div>
    <label>附件（图片 / PDF，可多选）<span class="muted u-ml8">建议上传实体型号位置照片</span></label>
    <input type="file" id="m_files" multiple accept="image/*,.pdf" data-act="Attach.onMaterialFilesSelected" data-ev="change" data-args="[&quot;$el&quot;]">
    <div id="m_attach_zone" class="u-mt8"></div>
    <div class="muted u-fs12 u-mt4">支持同时上传多张照片与多个 PDF；列表项可单独移除。<b>附件不强制</b>：不传也能保存，但物资详情里将没有可供核对的位置照片。</div>
    <button class="u-mt14" data-act="Materials.saveMaterial" data-args="${escA(JSON.stringify([(id||0)]))}">保存</button><div id="m_err" class="err"></div>`);
  window.__mPendingAdd=[]; window.__mPendingRemove=[];
  if(!id) window.__mSavedMatId = 0;   // F6-04：新建弹窗重置「已创建但附件未完成」的幂等键
  window.__mExistingAtts = (m && m.attachments) ? m.attachments : [];
  Attach.renderMaterialAttachments();
  bindCombos([
    {input:"m_brand", box:"m_brand_box", choices:brands},
    {input:"m_unit", box:"m_unit_box", choices:units},
    {input:"m_category", box:"m_cat_box", choices:cats},
  ]);
}
function bindCombos(fields){
  fields.forEach(f=>{
    const inp=$("#"+f.input), box=$("#"+f.box);
    if(!inp||!box) return;
    const choices=(f.choices||[]).filter(v=>v!=null && String(v).trim()!=="");
    function render(q){
      // 品牌/单位/分类的候选是**纯字符串**（不是拼接标签），直接按整串自然顺序排；
      // 不走 comboSortKey —— 免得某个品牌名里真含「|」时被误截成半段。
      // `toSorted()` 同时承担"复制"与"排序"：两个分支都是数组，且都不改调用方持有的原数组。
      const list = (q ? choices.filter(o=>o.toLowerCase().includes(q.toLowerCase())) : choices)
        .toSorted((a,b)=>naturalCompare(a,b));
      if(!list.length){ box.style.display="none"; return; }
      box.innerHTML=list.map(o=>`<div class="combo-item" data-v="${esc(o)}">${esc(o)}</div>`).join("");
      box.style.display="block";
    }
    inp.addEventListener("focus",()=>render(""));
    inp.addEventListener("input",()=>render(inp.value||""));
    // 点击外部收起由 common.js 的统一 pointerdown 监听处理；
    // 这里只在选中项（mousedown）或列表为空时隐藏。
    box.addEventListener("mousedown",e=>{
      const it=e.target.closest(".combo-item");
      if(it){ inp.value=it.getAttribute("data-v"); box.style.display="none"; }
    });
  });
}
/* bindEntityCombo 已迁至 js/common.js（window.bindEntityCombo） */
async function saveMaterial(id){
  // F6-04：新建已成功但附件步骤失败 ⇒ 重试时按编辑（PATCH）处理，不再 POST 撞四元组查重
  if(!id && window.__mSavedMatId) id = window.__mSavedMatId;
  let createdNow = false;
  // 批 2-A：编码由后端分配——请求体不带 code（新增自动分配；编辑不提交即保持不变）
  const body={
    name:$("#m_name").value.trim(),
    spec:$("#m_spec").value.trim()||null,
    brand:$("#m_brand").value.trim()||null,
    // 2026-12-28（走查 L-03）：版本（查重第四维）——此前表单无入口，撞四元组只能改别的字段。
    version_tag:($("#m_version")?$("#m_version").value:"").trim()||null,
    unit:$("#m_unit").value.trim()||null,
    category:$("#m_category").value.trim()||null,
    // v6：逐编码的整件计量标志（新增与编辑都要提交，默认勾选＝True）
    is_whole_unit: !!($("#m_whole") && $("#m_whole").checked),
    // R-0291：记账模式（quantity=耗材 / serial=一物一码）
    tracking_mode: ($("#m_tracking") ? $("#m_tracking").value : "quantity"),
  };
  // 必填校验：新增时 名称/型号规格/品牌/单位/类别 全必填（与后端 create_material 400 校验同口径）；
  // 编辑允许保留既有空值（历史数据可能缺类别/单位），仅强制校验名称。
  // R-0352：改走 `formErr` —— 原来只写 `#m_err` 文案，而它是弹窗最后一个元素（在保存按钮之后），
  // 落在 `#modalBody` 滚动容器的折叠线以下 ⇒ 只露半行，且不会滚到出错字段。
  const _MISS_FIELD = { "型号规格":"#m_spec", "品牌":"#m_brand", "单位":"#m_unit", "类别":"#m_category" };
  if(!body.name){ formErr("#m_err","物资必填字段缺失：名称","#m_name"); return; }
  if(!id){const miss=[!body.spec?"型号规格":"",!body.brand?"品牌":"",!body.unit?"单位":"",!body.category?"类别":""].filter(Boolean);if(miss.length){formErr("#m_err","物资必填字段缺失："+miss.join("、"),_MISS_FIELD[miss[0]]);return;}}
  try{
    let mid=id;
    if(id){
      // 编辑：空值字段不提交（保留原值，避免把 NOT NULL 的单位清成 null）
      const patch={name:body.name};
      if(body.spec!==null) patch.spec=body.spec;
      if(body.brand!==null) patch.brand=body.brand;
      patch.version_tag=body.version_tag;   // L-03：编辑也可补填/清空版本（传 null = 清空）
      if(body.unit!==null) patch.unit=body.unit;
      if(body.category!==null) patch.category=body.category;
      patch.is_whole_unit=body.is_whole_unit;   // v6：编辑时同样允许逐编码改标志
      patch.tracking_mode=body.tracking_mode;   // R-0291：有库存/已建码时后端会 400
      await api(`/materials/${id}`,{method:"PATCH",body:JSON.stringify(patch)});
    }
    else{const created=await api("/materials",{method:"POST",body:JSON.stringify(body)});mid=created.id;id=mid;window.__mSavedMatId=mid;createdNow=true;}
    // 上传新增附件（多文件、按类型标记 category）；本次保存 = 一个批次（2026-12-17）
    const addBatchId = global.newBatchId();
    for(const f of [...(window.__mPendingAdd||[])]){
      const cat=((f.type&&f.type.startsWith("image/"))||/\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name))?"photo":"doc";
      await apiFile(`/attachments?owner_type=material&owner_id=${mid}&category=${cat}&batch_id=${encodeURIComponent(addBatchId)}`, f, "files");
      // F6-04：每成功一项立即从待办移除（失败重试不重复上传已成功项）
      const arr=window.__mPendingAdd||[]; const k=arr.indexOf(f); if(k>=0) arr.splice(k,1);
    }
    // 删除标记为移除的现有附件（单项 404 视为已删，继续后续项）
    for(const aid of [...(window.__mPendingRemove||[])]){
      try{ await api(`/attachments/${aid}`,{method:"DELETE"}); }
      catch(err){ const m=(err&&err.message)||""; if(!/404|不存在|not found/i.test(m)) throw err; }
      const arr=window.__mPendingRemove||[]; const k=arr.indexOf(aid); if(k>=0) arr.splice(k,1);
    }
    window.__mPendingAdd=[]; window.__mPendingRemove=[]; window.__mExistingAtts=[];
    toast("已保存",true);closeModal();listMaterials();
  }catch(e){
    $("#m_err").textContent=(createdNow?"物资已保存，但附件处理失败：":"")+e.message;
  }
}

  /* ---------- 停用物资（0097 / R-0232 / DEC-3）----------
   DELETE /materials/{mid} 已改为**停用**（行保留、编码永不回收、不物理删）：
   停用后仅从下拉候选消失（active=1 过滤），历史明细/物资历史照常富化；
   可随时「启用」恢复。附件与类别不再清理（行还在）。 */
async function deleteMaterial(mid){
  const m=(window.__matMap||{})[mid];
  if(!m){ toast("物资不存在或列表已刷新，请重新载入"); return; }
  const label=[m.code,m.name].filter(Boolean).join(" · ");
  const ok=await confirmOverlay(
    `停用物资「${label}」？\n` +
    `· 停用后从新增明细的物资下拉中消失（编码不复用）；\n` +
    `· 已有库存的出入库/调拨会被拦（请先清零库存）；\n` +
    `· 历史合同明细与过往统计不受影响；被新编码替代的旧码不可再启用，普通停用可再启用。`);
  if(!ok) return;
  try{
    await api("/materials/"+mid, {method:"DELETE"});
    toast("已停用", true);
  }catch(e){
    toast("停用失败："+(e&&e.message||e));
    return;
  }
  listMaterials();
}

async function activateMaterial(mid){
  try{
    await api("/materials/"+mid+"/activate", {method:"POST"});
    toast("已启用", true);
  }catch(e){
    toast("启用失败："+(e&&e.message||e));
    return;
  }
  listMaterials();
}

  // F6-11：登出复位（auth.logout 调用）—— 清列表/列筛选/分页/名称索引/BOM 态（跨账号残留）。
  function reset() {
    _matAll = [];
    Object.keys(_matFilters).forEach(k => { delete _matFilters[k]; });   // col_filter 约定：就地增删，勿重新赋值
    Object.keys(_matFltVals).forEach(k => { delete _matFltVals[k]; });
    _matPage = 1; _matFltKey = "";
    window.__matMap = {};
    _bomMid = 0; _bomData = null; _bomMats = []; _bomParentMid = 0;
  }

  global.Materials = {
    reset,
    refreshRefPrice,
    listMaterials,
    matFltPass,
    matAttCell,
    renderMatTable,
    renderMatActiveFilters,
    matColFltListHtml,
    openMatColFilter,
    refreshMatColFltList,
    toggleMatColFilter,
    matColFltAll,
    clearMatColFilter,
    clearAllMatColFilters,
    closeMatColFilterPop,
    materialHistory,
    materialBom,
    renderBomView,
    bomRowsHtml,
    addBom,
    addBomChild,
    toggleBom,
    editBomQty,
    delBom,
    openImportMaterials,
    importMaterials,
    renderImportReport,
    openCopyMaterialForm,
    saveCopyMaterial,
    openMaterialForm,
    bindCombos,
    saveMaterial,
    deleteMaterial,
    activateMaterial
  };
})(window);
