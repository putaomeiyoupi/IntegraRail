(function (global) {
  'use strict';

/** 作废（R-0244 / R-0247）：弹窗必须写明**不可撤销**并要求填原因；成功后刷新对应子页 + 看板。
 *  ⚠️ 按钮只在未作废时渲染（已作废行只显示标记，不给二次入口）。
 *  🔴 `tab` 是**单据 kind**（`order` / `arrive`），而 `supSub` 的 kind 是**列表键**
 *     （`orders` / `arrivals`）—— 两者必须映射，直接传会让 `supSub` 找不到匹配分支：
 *     子页签高亮全丢 + 列表不刷新（看起来像「点了作废没反应」，其实后端已作废）。
 *     2026-10-30 截图验收时实锤；采购侧三个动作是硬编码常量，没这个问题。 */
/**
 * 供货到货 → 出库单（0108）。幂等：重复点击返回同一张单（后端按来源查活单据）。
 *
 * 出库仓 = 到货的实际发货仓（到货行留空则继承下单行）；该仓是否自有决定「库存是否减少」，
 * 由后端按 `owner_type` 判定，前端不做分支 —— 前端判会让口径分叉。
 */
async function voidShipment(cid, sid, tab){
  // H2：只有「到货」会写库存（下单不写）；到下货才提示可同时冲销，且仅 warehouse:post 可见。
  const _v = await askVoidReasonEx("单据", {allowReverse: tab === "arrive"});
  if(!_v) return;
  try{
    const q = _v.reverse_stock ? "?reverse_stock=true" : "";
    const res = await api(`/supply-contracts/${cid}/shipments/${sid}/void${q}`, {method:"POST", body: JSON.stringify({reason: _v.reason})});
    toastVoidResult(res, _v.reverse_stock, tab === "arrive" ? "已作废；库存与流水未变动" : "已作废");
    supSub(tab === "arrive" ? "arrivals" : "orders", cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message, false); }
}
/** 供需匹配 v6：展示一张供货到货由哪些采购到货自动反推而来（纯只读）。
 *  有采购来源 ⇒ 每行一张来源单，含本次消费件数与每套用量快照；
 *  纯供货（无采购来源）⇒ 返回空列表，界面要说明白，不能显示成空白。 */
async function openArrivalSources(cid, sid){
  try{
    const rows = await api(`/supply-contracts/${cid}/shipments/${sid}/arrival-sources`);
    if(!rows || !rows.length){
      openModal(`<div class="sec-title">到货来源</div><div class="muted u-p12">本次到货无采购来源（纯供货），由人工录入，只记发货事实。</div>`);
      return;
    }
    const trs = rows.map(r=>`<tr>
      <td>${esc(r.purchase_contract_no||'')}</td>
      <td>${esc(r.arrival_no||'')}</td>
      <td>${esc(r.material_code||'')}</td>
      <td>${esc(r.name||'')}</td>
      <td>${esc(r.spec||'')}</td>
      <td>${fmt(r.qty_pieces)} ${esc(r.unit||'')}</td>
      <td>${fmt(r.qty_per_snapshot)}</td>
    </tr>`).join('');
    openModal(`<div class="sec-title">到货来源</div>
      <div class="muted u-fs12 u-mb8">本张供货到货由采购到货自动反推生成；下表是本次消费的采购到货件数与每套用量快照。</div>
      <div class="tbl-scroll"><table class="wide"><thead><tr>
        <th>采购合同号</th><th>采购到货单号</th><th>物资编码</th><th>设备名称</th><th>规格</th><th>本次消费</th><th>每套用量</th>
      </tr></thead><tbody>${trs}</tbody></table></div>`);
  }catch(e){ toast(e.message, false); }
}
async function voidTransfer(cid, tid){
  // H2：移交会写库存 ⇒ 可显式选择同时冲销（仅 warehouse:post 可见）。
  const _v = await askVoidReasonEx("移交", {allowReverse:true});
  if(!_v) return;
  try{
    const q = _v.reverse_stock ? "?reverse_stock=true" : "";
    const res = await api(`/supply-contracts/${cid}/transfers/${tid}/void${q}`, {method:"POST", body: JSON.stringify({reason: _v.reason})});
    toastVoidResult(res, _v.reverse_stock, "已作废；库存与流水未变动");
    supSub("transfers", cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message, false); }
}
async function voidCollection(cid, colid){
  const _reason = await askVoidReason("收款");
  if(_reason === null) return;
  try{
    await api(`/supply-contracts/${cid}/collections/${colid}/void`, {method:"POST", body: JSON.stringify({reason: _reason})});
    toast("已作废", true); supSub("collections", cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message, false); }
}

/** 作废标记（R-0242）：作废行**仍留在列表里**（可追溯、可解释），但必须一眼看出它不算数。 */
function voidTag(r){ return (r && r.voided_at) ? ' <span class="muted u-fs12">（已作废）</span>' : ''; }
// 明细级分类层级容量常量（CATE_LEVELS / CATE_FIELDS / CATE_LABELS）由 common.js 提供**全局**定义，
// 本模块靠全局引用使用、**不再重复声明** —— 同一语义只允许一处前端真源（见 common.js 顶部注释）。
/** 本合同分类树的**实际最大深度**（1..CATE_LEVELS）；无分类时为 0。
 *  「浮动层级」的核心判据：树只有 2 级就只渲染 2 个下拉，不给用户一堆空框。 */
function cateTreeDepth(cats){
  const byId=new Map((cats||[]).map(c=>[c.id,c]));
  let d=0;
  (cats||[]).forEach(c=>{
    let n=1, p=c.parent_id, guard=0;
    while(p && byId.has(p) && guard++<50){ n++; p=byId.get(p).parent_id; }
    if(n>d) d=n;
  });
  return Math.min(d, CATE_LEVELS);
}
// 列表分页状态（2026-10-27）：模块级保存 ⇒ 翻页 / 重绘不丢；每页条数按列表记忆
let _supPage = 1;
let _supPs = (global.Pager ? global.Pager.size("contract_supply", 50) : 50);
// 服务端搜索词（2026-10-27，后端 `?q=`）：跨全部页匹配，不是「只筛当前页」
let _supQ = "";
let _supSeq = 0;          // 请求序号：输入连发/翻页并发时，先发的慢响应不得覆盖后发结果
let _supQTimer = null;    // 搜索防抖

/** 取一页供货合同（带搜索词）。`q` 走 URL，apiPage 会再拼 `&limit=&offset=`。 */
function _fetchSupplyPage(){
  const path = _supQ ? "/supply-contracts?q=" + encodeURIComponent(_supQ) : "/supply-contracts";
  return apiPage(path, { limit: _supPs, offset: Pager.offset(_supPage, _supPs) });
}
/** 表体行（含空态文案：搜不到 ≠ 一份都没有，文案要区分，否则用户以为数据被删了）。 */
function _supRowsHtml(list){
  if (!list || !list.length) {
    return `<tr><td colspan="7" class="muted u-tac">${_supQ ? "没有匹配的合同（换个关键词试试）" : "暂无合同"}</td></tr>`;
  }
  let h = "";
  // 写入口按**本合同** can_write 显隐（后端 = 全局码 ∪ 本合同 GRANT − 本合同 DENY）；
  // 旧响应没有该字段时回退全局码（防御：老缓存/半升级）。硬拦截仍在后端。
  const gw = !global.canPerm || global.canPerm("supply:write");
  list.forEach(c=>{
    const canW = (typeof c.can_write === "boolean") ? c.can_write : gw;
    const writeBtns = canW
      ? `${c.status==="draft"?`<button class="ghost sm" data-act="ContractSupply.editSupplyContract" data-write data-args="${escA(JSON.stringify([(c.id)]))}">编辑</button> `:""}<button class="ghost sm" data-act="ContractSupply.openSkuConversions" data-args="${escA(JSON.stringify([(c.id)]))}">转换记录</button> <button class="ghost sm" data-act="ContractSupply.adjustSupplyStatus" data-write data-args="${escA(JSON.stringify([(c.id), ('' + (c.status))]))}">改状态</button> ${(c.status==="draft"||c.status==="closed")?`<button class="sm u-btn-bad" data-act="ContractSupply.delSupply" data-write data-args="${escA(JSON.stringify([(c.id)]))}">删除</button>`:""}`
      : "";
    h+=`<tr><td>${esc(c.contract_no)}</td><td>${esc(c.external_no)||"—"}</td><td>${esc(c.customer_name)}</td><td>${esc(c.sign_date)}</td>
    <td>${statusPill(c.status)}</td><td>${fmtMoney(c.total_amount)}</td>
    <td><button class="ghost sm" data-act="ContractSupply.supplyDetail" data-args="${escA(JSON.stringify([(c.id)]))}">详情</button> ${writeBtns}</td></tr>`;});
  return h;
}
function _renderSupPager(total){
  Pager.render($("#sup_pager"), {
    page: _supPage,
    pageSize: _supPs,
    total: total,
    storageKey: "contract_supply",
    // 翻页只换表体（不重建整页）⇒ 搜索框里的词与光标都不丢
    onChange: function (v) { _supPage = v.page; _supPs = v.pageSize; _loadSupply(false); },
  });
}
/**
 * 拉取并渲染。
 * @param {boolean} rebuildShell true=重建整张卡片（首次进入 / 回列表 / 新建后）；false=只换表体+Pager
 */
async function _loadSupply(rebuildShell){
  const seq = ++_supSeq;
  let page;
  try{
    page = await _fetchSupplyPage();
  }catch(e){
    if (seq === _supSeq) toast("供货合同加载失败："+(e&&e.message||e));
    return;
  }
  if (seq !== _supSeq) return;                     // 过期响应：已有更新的请求在途
  const lastPage = Pager.pages(page.total, _supPs);
  if (_supPage > lastPage) { _supPage = lastPage; return _loadSupply(rebuildShell); }
  if (rebuildShell) {
    // 切页签竞态（2026-12-22）：showMain→switchTab("supply") 的首次请求未回时，
    //   用户/测试可能已切到 trace / printmanage 等页签；迟到的响应不得重建 #panel 盖掉新页
    //   （与下方「表体渲染前判 #sup_rows 是否存在」同一防守思路）。
    const actTab = document.querySelector("#mainView .tab.active");
    if (actTab && actTab.dataset.tab !== "supply") return;
    $("#panel").innerHTML = `<div class="card"><div class="d-flex u-row-between">
      <b>供货合同（面向甲方/客户）</b>${(!global.canPerm || global.canPerm("supply:write"))?`<button data-act="ContractSupply.newSupply" data-write>+ 新建供货合同</button>`:""}</div>
      <div class="d-flex u-g8 u-aic u-mb8">
        <input id="sup_q" class="u-m0 u-mw320" type="text" autocomplete="off"
          placeholder="搜索：合同编号 / 外部编号 / 客户名称" value="${escA(_supQ)}"
          data-act="ContractSupply.onSearch" data-ev="input">
        <span class="muted u-fs12">输入即搜，匹配全部页（服务端过滤）</span>
      </div>
      <table><thead><tr><th>编号</th><th>外部编号</th><th>客户</th><th>签约日期</th><th>状态</th><th>金额(含税)</th><th></th></tr></thead>
      <tbody id="sup_rows">${_supRowsHtml(page.rows)}</tbody></table>
      <div id="sup_pager"></div></div>`;
    _renderSupPager(page.total);
    return;
  }
  const bo = $("#sup_rows");
  if (!bo) return;                                 // 视图已切走（详情/别的菜单）⇒ 丢弃，别抢 #panel
  bo.innerHTML = _supRowsHtml(page.rows);
  _renderSupPager(page.total);
}
/**
 * 搜索框输入（data-ev="input"）：防抖后走服务端搜索并回第 1 页。
 * ⚠️ 只换表体、不重建卡片 —— 重建会让输入框失焦、中文输入法被打断。
 */
function onSearch(){
  const el = $("#sup_q"); if (!el) return;
  _supQ = el.value.trim();
  _supPage = 1;
  if (_supQTimer) clearTimeout(_supQTimer);
  _supQTimer = setTimeout(function(){ _supQTimer = null; _loadSupply(false); }, 250);
}

async function listSupply(reset){
  // 浏览器历史（2026-12-02）：从详情回列表时**修正**当前条目（replace），不再压新条目。
  try{ global.Nav && global.Nav.clearSub(); }catch(e){}
  // 回到列表：详情页的只读态必须解除，否则列表按钮也被 data-write 规则吃掉
  document.body.classList.remove("ro-contract");
  // reset===true = 新建成功后回列表：回第 1 页**并清空搜索**（新合同未必命中旧关键字，
  // 留着会让人以为"刚建的没保存"）。
  if (reset === true) { _supPage = 1; _supQ = ""; }
  // 🔴 收口列筛选浮层（2026-10-25）：本函数 = 「回到合同列表」，而浮层仍钉在**上一份合同的
  //    明细表头**上（`.pop` 是 body 直属 + `position:fixed`，不随 `#panel` 重建消失）。
  //    ⚠️ 只在 `_showView` 收口不够 —— 「详情 ↔ 列表」是**同一视图内**的切换，不经过它。
  App.closeAllColFilterPops();
  await _loadSupply(true);
}
function adjustSupplyStatus(cid, cur){
  const opts=[["draft","草稿"],["active","执行中"],["completed","已完成"],["closed","已关闭"]];
  // 审计 P2-#6：closed 是终态，后端 ensure_contract_write 会硬拦 closed→*（400）。
  // 前端先把路堵上，不让用户点了「保存」才吃一个报错 —— 错误提示再清楚，
  // 也不如一开始就不给这个操作（但后端守卫必须保留，前端只是体验层）。
  if(cur==="closed"){
    openModal(`<div class="sec-title">修改供货合同状态</div>
      <div class="muted u-fs12 u-mv6-10" >当前状态：${statusPill(cur)}</div>
      <div class="muted u-fs13 u-lh16">合同已关闭，状态不可再变更。关闭是终态 —— 如需继续该笔业务，请由管理员在合同详情点「重新打开」（恢复为执行中），或新建合同。</div>
      <div class="u-mt14 u-row u-df" >
        <button class="ghost sm" data-act="closeModal">知道了</button>
      </div>`);
    return;
  }
  const sel=opts.map(o=>`<option value="${o[0]}" ${o[0]===cur?"selected":""}>${o[1]}</option>`).join("");
  openModal(`<div class="sec-title">修改供货合同状态</div>
    <div class="muted u-fs12 u-mv6-10" >当前状态：${statusPill(cur)}</div>
    <label>新状态</label>
    <select id="adj_st">${sel}</select>
    <div id="adj_st_err" class="err"></div>
    <div class="u-mt14 u-row u-df" >
      <button class="sm" data-act="ContractSupply.saveSupplyStatus" data-write data-args="${escA(JSON.stringify([(cid)]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function saveSupplyStatus(cid){
  const st=$("#adj_st").value;
  $("#adj_st_err").textContent="保存中…";
  // 乐观并发（B2）：带上打开弹窗时的版本，别人已改过就 409 而不是静默覆盖。
  const body={status:st};
  if(_curSupplyData && _curSupplyData.id===cid && _curSupplyData.updated_at) body.expected_updated_at=_curSupplyData.updated_at;
  try{
    const saved=await api("/supply-contracts/"+cid,{method:"PATCH",body:JSON.stringify(body)});
    // 关键：把新版本写回内存，否则下一次「改税率」会拿着旧 updated_at 假 409。
    if(saved && _curSupplyData && _curSupplyData.id===cid) _curSupplyData=saved;
    toast("状态已更新");
    closeModal();
    listSupply();
  }catch(e){$("#adj_st_err").textContent=e.message;}
}
async function delSupply(id){
  // R-0364：收敛到统一确认入口（不再手写 openModal）。文案与原弹窗逐字一致，
  //   按钮文案显式指定为「删除」+ 红色 —— 原手写框正是「取消 / 删除」，语义不变。
  const ok = await confirmOverlay(
    "确定删除该供货合同吗？仅「草稿 / 已关闭」且未打印、无关联物流/收款/移交/计价记录的合同可删，否则将被拒绝。此操作不可撤销。",
    { okText: "删除", danger: true });
  if(!ok) return;
  await doDelSupply(id);
}
async function doDelSupply(id){
  // ⚠️ R-0364：确认框已由 `confirmOverlay` 自行关闭，这里**不能再** closeModal() ——
  //   那会连带关掉与本次删除无关的底层弹窗（列表页无弹窗时无害，详情页里点删除就会误关详情）。
  try{ await api("/supply-contracts/"+id,{method:"DELETE"}); toast("供货合同已删除"); listSupply(); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e)); }
  catch(e){ toast("删除失败："+e.message); }
}
// 供货明细删除（0097 软删语义）：二次确认 + 必须键入确认文案；后端做 DEC-4 守卫
function delSupplyItem(itemId){
  const c=_curSupplyData;
  const it=(c&&c.items||[]).find(x=>x.id===itemId);
  const label=it?`「${esc(it.name||'')}」（${esc(it.material_code||'')}）`:`ID ${itemId}`;
  openModal(`<div class="sec-title">删除供货明细</div>
    <div class="muted u-mv10-6" >确定要删除该物资明细 ${label} 吗？</div>
    <div class="muted u-mb0-12" >删除为<b>软删</b>：明细将从合同与导出中消失，同一物资+分类随后可重新添加；历史记录仍可追溯。仅当「已下单 / 已到货 / 已移交 / 已计价数量 / 已收款金额」均为 0 且无关联流转记录时才允许删除。</div>
    <label>请输入 <b class="u-cbad">确认删除该项条目</b> 以继续</label>
    <input id="del_sup_text" class="w100" autocomplete="off" data-act="ContractSupply.onDelInput" data-ev="input" data-args="[&quot;del_sup_text&quot;, &quot;del_sup_btn&quot;]">
    <div id="del_sup_err" class="err"></div>
    <div class="d-flex u-row u-mt6" >
      <button id="del_sup_btn" class="sm u-btn-bad" disabled data-act="ContractSupply.doDelSupplyItem" data-write data-args="${escA(JSON.stringify([(itemId)]))}">确认删除</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
  setTimeout(()=>{const el=document.getElementById('del_sup_text'); if(el) el.focus();},60);
}
function onDelInput(textId, btnId){
  const v=(document.getElementById(textId).value||'').trim();
  const btn=document.getElementById(btnId);
  if(btn) btn.disabled = (v!=='确认删除该项条目');
}
async function doDelSupplyItem(itemId){
  const btn=document.getElementById('del_sup_btn');
  if(btn && btn.disabled) return;   // 二次确认未通过，拦截
  try{ await api("/supply-contracts/items/"+itemId,{method:"DELETE"}); toast("明细已删除",true); closeModal(); supSub("items",_curSupplyCid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e)); }
  catch(e){ const el=document.getElementById('del_sup_err'); if(el) el.textContent="删除失败："+e.message; }
}
/* 添加 / 编辑物资明细 —— **同一个弹窗**（P3/R-0231：编辑入口只对 draft 明细渲染，
   因此弹窗内不需要任何「置灰」分支：draft 的 7 个字段组本来就全部可改）。

   `itemId` 省略 = 新增（POST，行为与改造前逐字一致）；
   传了 = 编辑（PATCH `items/{id}`，只提交**真正改动**的字段，未改动直接放行）。 */
async function addSupplyItem(cid, taxRate, itemId){
  const it = itemId ? ((_curSupplyData&&_curSupplyData.items)||[]).find(x=>x.id===itemId) : null;
  let mats=[], cats=[];
  // 0097（R-0232 复查）：候选改 apiAll —— 原 `limit=1000` 在物资超过 1000 条时会把
  // 第 1001 条起**静默丢出候选**（materials.js 早踩过同一坑并已改 apiAll）。
  // P1 / B3b：改走**瘦接口** `/materials/options` —— 候选只需 id/编码/名称/规格/版本/整件/BOM 计数，
  // 不需要 attachments/photo/doc（附件是 payload 的大头，每条约 250–300 B）。
  try{mats=await apiAll("/materials/options");}catch(e){mats=[];}
  // 分类主数据按合同隔离（2026-09-01）：拉取本合同全量分类树，级联下拉逐级展开
  try{cats=await api("/categories?contract_id="+cid);}catch(e){cats=[];}
  _supMats=mats;
  // 🔴 2026-12-10：新增时不预选第一项（此前默认 mats[0] 并回填名称，跨合同再打开
  //    看起来像"残留上一份合同的物资"，直接点保存就会错加）。编辑态仍按明细物资回显。
  _selMid = it ? it.material_id : 0;
  // 0097（R-0232 复查）：编辑的明细若其物资已停用（active=true 候选里没有它），
  // 用明细自带快照拼一个「当前值」占位 —— 否则 `_m` 为 undefined，只读框
  // 名称/规格/单位被清空，保存时把这三列**静默刷空**（真实数据损坏路径）。
  _supMatCur = it
    ? (mats.find(x=>x.id===it.material_id)
        || {id:it.material_id, code:it.material_code||"", name:it.name||"",
            spec:it.spec||"", unit:it.unit||"", inactive:true})
    : null;
  // 树形化后级联：一级下拉=顶级（parent_id NULL），下级=选中父级的 children；未选父级时下级为空
  _curCats=cats;
  const catTree=new Map();
  cats.forEach(c=>{const p=c.parent_id||0; if(!catTree.has(p))catTree.set(p,[]); catTree.get(p).push(c);});
  catTree.forEach(a=>a.sort((x,y)=>x.name.localeCompare(y.name,"zh")));
  const catOpts=(parentId)=>`<option value="">（未选）</option>`
    +(catTree.get(parentId)||[]).map(c=>`<option value="${c.id}">${esc(c.name)}</option>`).join("");
  // ⚠️「浮动层级」的核心：分类下拉按本合同树的**实际深度**渲染 —— 树 2 级就 2 个、6 级就 6 个。
  //    旧实现固定渲染 4 个，树只有 2 级时后两个恒为空框（用户被迫看无意义的空下拉）。
  const _cateDepth=cateTreeDepth(cats);
  const cateBlock = _cateDepth
    ? Array.from({length:_cateDepth},(_,i)=>
        `<label>${CATE_LABELS[i]}</label><select id="si_cate${i+1}">${catOpts(i===0?0:-1)}</select>`
      ).join("")
    : `<div class="muted u-fs12 u-mb8">本合同暂无分类主数据。可先到「分类」页建树，再回来按「${CATE_LABELS[0]} → …」级联选择；也可以不选分类直接保存。</div>`;
  const _m = _supMatCur;
  const _mLabel = _m
    ? (_m.inactive
        ? `${_m.code? _m.code+" | ":""}${_m.name||""}${_m.spec? " | "+_m.spec:""}（已停用物资）`
        : matComboLabel(_m))
    : "";
  openModal(`<div class="sec-title">${it?"编辑物资明细":"添加物资明细"}</div>
    ${mats.length? "" : '<div class="muted u-mb8">（暂无物资，请先在「物资库」中添加）</div>'}
    <label>选择物资</label><div class="combo"><input id="si_material" class="combo-input" placeholder="输入编码/名称/版本搜索…" autocomplete="off" value="${escA(_mLabel)}" ${mats.length?"":"disabled"}><div id="si_material_box" class="combo-list"></div></div>
    <div id="si_mat_hint" class="combo-hint"></div>
    <label>设备名称</label><input id="si_name" readonly class="u-fill-muted">
    <label>型号规格</label><input id="si_spec" readonly class="u-fill-muted">
    <label>单位</label><input id="si_unit" readonly class="u-fill-muted">
    ${cateBlock}
    <label>计划量</label><input id="si_qty" type="number" min="0" step="1" value="${it?it.planned_qty:1}">
    <label>不含税单价</label><input id="si_price" type="number" min="0" step="0.01" value="${it?it.unit_price:0}">
    <label>税率(%)</label><input id="si_tax" type="number" min="0" step="0.01" value="${it?(it.tax_rate*100).toFixed(2):(taxRate*100).toFixed(2)}">
    <label>备注</label><input id="si_remark" value="${it?escA(it.remark||""):""}">
    <div id="si_err" class="err"></div>
    <button class="u-mt14" data-act="ContractSupply.saveSupplyItem" data-write data-args="${escA(JSON.stringify([(cid), (itemId||0)]))}">保存</button>`);
  if(mats.length){ bindMatCombo(); }
  // fillSiFromMat 不随候选为空跳过：编辑已停用物资时（候选可能全空）仍需回填只读框
  fillSiFromMat();
  bindCateCascade();
  if(it) _applyCatePath(cats, CATE_FIELDS.map(f=>cateNorm(it[f])));
}
// 树形级联下拉：上级变化 → 清空并重填下级（选项值为分类 id，提交时取文本）。
// ⚠️ 下拉个数由弹窗**实际渲染了几个**决定（见 addSupplyItem 的 cateBlock），故此处按存在性收集，
//    **不假设固定级数** —— 若写死 4 级，提高上限后新增的下拉不会绑定级联。
function bindCateCascade(){
  const sels=CATE_FIELDS.map((f,i)=>document.getElementById("si_cate"+(i+1))).filter(Boolean);
  if(!sels.length) return;
  const tree=new Map();
  _curCats.forEach(c=>{const p=c.parent_id||0; if(!tree.has(p))tree.set(p,[]); tree.get(p).push(c);});
  tree.forEach(a=>a.sort((x,y)=>x.name.localeCompare(y.name,"zh")));
  const fill=(sel,parentId)=>{
    const kids=parentId==null?[]:(tree.get(parentId)||[]);
    sel.innerHTML='<option value="">（未选）</option>'+kids.map(c=>`<option value="${c.id}">${esc(c.name)}</option>`).join("");
  };
  const selId=(sel)=>{const o=sel.options[sel.selectedIndex]; return o&&o.value?+o.value:null;};
  const empty=()=>'<option value="">（未选）</option>';
  sels.forEach((sel,idx)=>{
    sel.addEventListener("change",()=>{
      for(let j=idx+1;j<sels.length;j++) sels[j].innerHTML=empty();  // 先清空全部更深级
      if(sels[idx+1]) fill(sels[idx+1], selId(sel));                 // 再填充紧邻下一级
    });
  });
  // 最深一级无子级，循环天然到此为止
}
function bindMatCombo(){
  const inp=$("#si_material"), box=$("#si_material_box");
  if(!inp||!box) return;
  // 搜索覆盖 编码/名称/规格/版本（版本也要能搜 —— 用户常按「B」找第二代配比）
  const kwOf=m=>`${m.code||""} ${m.name||""} ${m.spec||""} ${m.version_tag||""}`.toLowerCase();
  function render(q){
    const list = comboSorted(q ? _supMats.filter(m=>kwOf(m).includes(q.toLowerCase())) : _supMats, matComboLabel);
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
  // ⚠️ 只在**真的离开该行**时收起：从条目移到它自己的徽标（子元素）也会触发 mouseout，
  //    只看 e.target 会闪一下（与 matching.js::showCateHover 同款 relatedTarget 判定）。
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
    // ⚠️ mousedown 先于 click：点徽标时若继续走「选中」，下拉会被立刻关掉，
    //    触屏「点徽标看摘要」等于不可用。故在选中逻辑之前先拦掉徽标上的按下。
    if(e.target.closest(".combo-badge")){ e.preventDefault(); return; }
    const it=e.target.closest(".combo-item");
    if(it){ const id=+it.getAttribute("data-id"); const m=_supMats.find(x=>x.id===id);
      inp.value=m?matComboLabel(m):""; _selMid=id; fillSiFromMat(); box.style.display="none"; hideHoverCard(); }
  });
}
function fillSiFromMat(){
  // 0097（R-0232 复查）：编辑已停用物资的明细时，候选里没有它 —— 回落到弹窗打开时
  // 拼的「当前值」占位（否则本函数提前 return，三个只读框留空 → 保存时被刷空）。
  const m=_supMats.find(x=>x.id===_selMid)
    || (_supMatCur && _supMatCur.id===_selMid ? _supMatCur : null);
  // 选中回显（P1 / B3b）：候选一收起就看不见了，这里常驻显示「当前：编码 | 名称 · 版本 | BOM n项」。
  // 编辑已停用物资时 `m` 是快照占位（无 version_tag / bom_item_count）⇒ 只显示编码与名称。
  const hint=$("#si_mat_hint");
  if(hint) hint.textContent=matCurrentHint(m);
  if(!m) return;
  $("#si_name").value=m.name||"";
  $("#si_spec").value=m.spec||"";
  $("#si_unit").value=m.unit||"";
  // 分类已不属于物资主数据，仅由用户在「分类」主数据下拉中选择；不在此从物资带出
}
async function saveSupplyItem(cid, itemId){
  const it = itemId ? ((_curSupplyData&&_curSupplyData.items)||[]).find(x=>x.id===itemId) : null;
  const mid=_selMid;
  if(!mid){$("#si_err").textContent="请选择物资";return;}
  // 前端重复预校验（与后端双重保障）：供货以「各级分类 + 物资编码」组合判定。
  // ⚠️ 口径必须与后端 _check_supply_item_duplicate / _cate_key 一致（遍历同一份 CATE_FIELDS）。
  // ⚠️ 编辑模式要**排除自己**（否则原样保存会被自己判成重复）。
  const m=_supMats.find(x=>x.id===mid)
    || (_supMatCur && _supMatCur.id===mid ? _supMatCur : null);
  const code=m?m.code:"";
  // 树形级联后 option 的 value 是分类 id，提交值取选中项的**文本**（cateN 存文本快照）；
  // 树深度不足时更深级没有渲染下拉 ⇒ 取不到元素 ⇒ 记为 ""，与后端 None/"" 等价语义一致。
  // ⚠️ 必须先用 `o.value` 判「是否占位项」再取 text —— 占位项是 `<option value="">（未选）</option>`，
  //    只取 text 会把「（未选）」这个**占位符文本本身**当成分类值提交入库
  //    （2026-09-12 实测的数据污染事故：supply_items.cate1~4 被写进 '（未选）'，
  //     导致判重键把它当「有值」，与真 NULL 的同一物资判不出重复）。
  const _optText=(el)=>{const o=el&&el.options[el.selectedIndex]; return (o&&o.value)?o.text.trim():"";};
  const cateVals=CATE_FIELDS.map((f,i)=>cateNorm(_optText($("#si_cate"+(i+1)))));
  const dup=(_curSupplyData&&_curSupplyData.items||[]).find(x=>
    (!it || x.id!==it.id)
    && CATE_FIELDS.every((f,i)=>cateNorm(x[f])===cateVals[i]) && (x.material_code||"")===code);
  if(dup){
    const picked=CATE_FIELDS.map((f,i)=>`${CATE_LABELS[i]}「${cateVals[i]||'（空）'}」`).join("、");
    $("#si_err").textContent=`禁止添加重复明细：物资编码「${code}」与 ${picked} 的组合已存在，请勿重复添加。`;
    return;
  }
  const body={
    material_id:mid,
    name:$("#si_name").value.trim(),
    spec:$("#si_spec").value.trim()||null,
    unit:$("#si_unit").value.trim()||"件",
    planned_qty:(+$("#si_qty").value)||0,
    unit_price:(+$("#si_price").value)||0,
    tax_rate:(+$("#si_tax").value||0)/100,
    remark:$("#si_remark").value.trim()||null,
    // 各级分类：空串统一转 null（与后端 None 等价语义对齐）
    ...Object.fromEntries(CATE_FIELDS.map((f,i)=>[f, cateVals[i]||null])),
  };
  try{
    if(it){
      // 编辑：只发**真正改动**的字段（未改动 ⇒ 空 body ⇒ 关弹窗，与后端「空集放行」一致）。
      const patch={};
      for(const k of Object.keys(body)){
        const nv=body[k], ov=it[k];
        const same = (typeof nv==="number") ? Math.abs(nv-(+ov||0))<1e-9
                   : ((nv==null? "" : String(nv)) === (ov==null? "" : String(ov)));
        if(!same) patch[k]=nv;
      }
      if(!Object.keys(patch).length){ toast("没有需要保存的修改"); closeModal(); return; }
      patch.expected_updated_at = it.updated_at || undefined;
      await api(`/supply-contracts/items/${it.id}`,{method:"PATCH",body:JSON.stringify(patch)});
      toast("已保存",true);closeModal();supSub("items",cid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
      return;
    }
    await api(`/supply-contracts/${cid}/items`,{method:"POST",body:JSON.stringify(body)});
    toast("已添加物资明细",true);closeModal();supSub("items",cid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#si_err").textContent=e.message;}
}

// 实时刷新合同详情顶部的金额汇总（已下单/已计价/已申请/已收款/已付款）。
// 子操作（下单/计价/收款/付款/删除等）刷新子列表时，supSub/purSub 末尾会调用本函数，
// 重新拉取合同对象并更新对应 span，避免金额停留在打开详情时的旧值。
async function refreshSupplyAmounts(id){
  try{
    const c=await api("/supply-contracts/"+id);
    const set=(eid,v)=>{const el=document.getElementById(eid); if(el) el.textContent=fmtMoney(v);};
    set("supOrderedAmount",c.ordered_amount);
    set("supPricedAmount",c.priced_amount);
    set("supAppliedAmount",c.applied_amount);
    set("supReceivedAmount",c.received_amount);
  }catch(e){ /* 非关键刷新，失败静默忽略 */ }
}
async function refreshPurchaseAmounts(id){
  try{
    const c=await api("/purchase-contracts/"+id);
    const set=(eid,v)=>{const el=document.getElementById(eid); if(el) el.textContent=fmtMoney(v);};
    set("purOrderedAmount",c.ordered_amount);
    set("purPricedAmount",c.priced_amount);
    set("purAppliedAmount",c.applied_amount);
    set("purPaidAmount",c.paid_amount);
  }catch(e){ /* 非关键刷新，失败静默忽略 */ }
}
async function supplyDetail(id){
  // 浏览器历史（2026-12-02）：详情压一条 sub 条目 ⇒ 后退回到列表而不是直接退出主界面。
  // 幂等（同一详情重复渲染不重复压栈），见 nav_history.js::pushSub。
  try{ global.Nav && global.Nav.pushSub('contract'); }catch(e){}
  // 🔴 收口列筛选浮层（2026-10-25）：进入**另一份合同**的明细时，浮层里仍是上一份的
  //    `vals`（值列表/计数）与位置 ⇒ 留着比关掉更误导。见 `listSupply` 同款注释。
  App.closeAllColFilterPops();
  _curSupplyCid = id;
  const c=await api("/supply-contracts/"+id);
  // 本合同是否可写：**后端算好的 **（全局 supply:write ∪ 本合同 GRANT − 本合同 DENY），
  // 不能用全局码代替 —— 「全局有码但本合同被 DENY」「全局无码但本合同被 GRANT」都会错。
  // 置 body 类 `ro-contract` ⇒ index.css 统一隐藏 `[data-write]`（含后续反复重渲染的行内按钮）。
  _supCanWrite = (typeof c.can_write === "boolean") ? c.can_write : (!global.canPerm || global.canPerm("supply:write"));
  // 2026-12-28（H-07 口径 A：关闭 = 完全冻结，仅管理员可重新打开）：
  // 已关闭合同一律只读 —— 置 ro-contract 隐藏全部 [data-write] 写入口；后端 ensure_contract_open_by_id 兜底。
  const _supClosed = c.status === "closed";
  const _supAdmin = !!(global.isAdminUser && global.isAdminUser());
  // 2026-12-29（H-07 复核）：已关闭合同补「编辑基本信息」入口（仅备注；无 data-write ⇒ 不被 ro-contract 隐藏）
  const _supCanEditHead = _supCanWrite && _supClosed;
  _supCanWrite = _supCanWrite && !_supClosed;
  document.body.classList.toggle("ro-contract", !_supCanWrite);
  let h=`<div class="card"><div class="d-flex u-jcsb" ><b>供货合同 ${esc(c.contract_no)}</b>
    <span class="d-flex u-g8">${_supCanEditHead ? `<button class="sm" data-act="ContractSupply.editClosedInfo" data-args="${escA(JSON.stringify([(id)]))}">编辑基本信息</button>` : ""}${_supClosed && _supAdmin ? `<button class="sm" data-act="ContractSupply.reopenSupply" data-args="${escA(JSON.stringify([(id)]))}">重新打开</button>` : ""}
    <button class="ghost sm" data-act="ContractSupply.listSupply">返回列表</button></span></div>
    ${_supClosed ? `<div class="u-fs13 u-mt8"><span class="pill warn">已关闭</span> 合同已关闭：只读（仍可查看、打印、导出与追溯）。${_supAdmin ? "管理员可点「重新打开」恢复为执行中。" : "如需继续该笔业务，请联系管理员重新打开，或新建合同。"}</div>` : ""}
    <div class="kv-cols u-mt8">
      <b>合同外部编号</b><span>${esc(c.external_no)||"—"}</span>
      <b>客户</b><span>${esc(c.customer_name)}</span>
      <b>签约日期</b><span>${esc(c.sign_date)}</span>
      <b>状态</b><span>${statusPill(c.status)}</span>
      <b>签订金额</b><span class="a" id="supSignedAmount">${fmtMoney(c.signed_amount)}</span>
      <b>执行金额</b><span class="a" id="supTotalAmount">${fmtMoney(c.total_amount)}</span>
      <b>合同税率</b><span class="a">${(c.tax_rate*100).toFixed(2)}%</span>
      <b>已下单金额</b><span class="a" id="supOrderedAmount">${fmtMoney(c.ordered_amount)}</span>
      <b>已计价金额</b><span class="a" id="supPricedAmount">${fmtMoney(c.priced_amount)}</span>
      <b>已申请金额</b><span class="a" id="supAppliedAmount">${fmtMoney(c.applied_amount)}</span>
      <b>已收款金额</b><span class="a" id="supReceivedAmount">${fmtMoney(c.received_amount)}</span></div>
    <div class="subtabs">
      <div class="subtab active" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['items', (id)]))}">物资明细</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['orders', (id)]))}">下单</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['arrivals', (id)]))}">到货</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['transfers', (id)]))}">移交</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['pricing', (id)]))}">计价申请</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['pricingLogs', (id)]))}">计价申请记录</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['collections', (id)]))}">收款</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['adjust', (id)]))}">数量/税率调整日志</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['taxrate', (id)]))}">合同税率</div>
      <div class="subtab" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['categories', (id)]))}">分类</div>
      ${(global.isAdminUser && global.isAdminUser())?`<div class="subtab u-cg" data-act="ContractSupply.supSub" data-args="${escA(JSON.stringify(['acl', (id)]))}">权限</div>`:""}
    </div><div id="supSub"></div></div>`;
  $("#panel").innerHTML=h;supSub("items",id);
}
// ---------------- 物资明细：列显隐 + 列标题下拉筛选 ----------------
const SI_COLS = [
  // 「原表格行号」置**最左**（2026-09-13 用户拍板）：它是导入溯源的第一定位信息，
  // 排在明细最前便于「对着源表找行」。可空（手工新建的明细无源表语义 ⇒ 显示 '—'）。
  {k:'src_row_no', t:'原表格行号', ty:'num'},
  // 各级分类列由 CATE_FIELDS 派生（层级容量镜像常量）—— **勿手写** cate1..cateN：
  // 手写会在提高上限时漏列，且每个列都参与「列显隐 / 列筛选」，漏了是静默的功能缺失。
  ...CATE_FIELDS.map((f,i)=>({k:f, t:CATE_LABELS[i], ty:'text'})),
  {k:'material_code', t:'物资编码', ty:'text'},
  {k:'name', t:'设备名称', ty:'text'},
  {k:'material_brand', t:'品牌', ty:'text'},
  {k:'spec', t:'型号规格', ty:'text'},
  {k:'planned_qty', t:'计划量', ty:'num'},
  {k:'unit_price', t:'不含税单价', ty:'num'},
  {k:'delivered_qty', t:'已下单', ty:'num'},
  {k:'undelivered', t:'未下单', ty:'num'},
  {k:'arrived_qty', t:'已到货', ty:'num'},
  {k:'unarrived', t:'未到货', ty:'num'},
  {k:'transferred_qty', t:'已移交', ty:'num'},
  {k:'untransferred', t:'未移交', ty:'num'},
  {k:'priced_qty', t:'已计价数量', ty:'num'},
  {k:'unpriced_qty', t:'未计价数量', ty:'num'},
  {k:'this_pricing', t:'本次申请数量', ty:'num', editable:true, pricingOnly:true},
  {k:'apply_amount', t:'申请金额（不含税）', ty:'num', pricingOnly:true},
  {k:'creator', t:'创建人', ty:'text'},
  {k:'line_amount', t:'含税总价', ty:'num'},
  // 「备注」置**最右**（2026-09-13 用户拍板）：备注是长文本，放末尾不挤压数值列。
  // 来源 = 导入模板「备注」列（SupplyItem.remark），与「原表格行号」同属溯源信息。
  {k:'remark', t:'备注', ty:'text'},
];
//: 分类列 key 集合（判「某列是否分类列」的唯一入口，勿在别处手写 cate1..cateN）
const _CATE_COL_KEYS = new Set(CATE_FIELDS);

/** 本表分类列的**实际使用深度**（1..CATE_LEVELS；完全没用分类 = 0）。
 *
 * 用户拍板口径（2026-09-12）：**从某一级开始没有信息，则该级及其之后的所有分类列隐藏不显示**。
 * 依据用**本合同的全部明细**（不是当前筛选结果）—— 否则一筛选列数就跳，反而更难用。
 * ⚠️ 只看**归一化后**的值：脏数据 '（未选）' 不算「有信息」，否则列会被脏值顶出来。
 */
function cateUsedDepth(items){
  let d=0;
  (items||[]).forEach(it=>{
    for(let i=CATE_FIELDS.length-1;i>=0;i--){
      if(cateNorm(it[CATE_FIELDS[i]])){ if(i+1>d) d=i+1; break; }
    }
  });
  return d;
}

/** 该列是否因「超出分类实际使用深度」被裁剪（非分类列恒 false）。
 *
 * 单列成函数是为了让**显示**（siShownCols）与**口径**（siPass / 筛选 chips）共用同一判据 ——
 * 二者必须一致，否则会出现「列看不见但仍在过滤行」的静默误导。
 * 注意与「用户手动隐藏列」区分：手动隐藏**不**改变筛选行为（历史语义，勿动）。
 */
function cateColPruned(col, cateD){
  const ci=CATE_FIELDS.indexOf(col.k);
  return ci>=0 && ci+1>cateD;
}

/** 当前模式下**实际渲染**的列 = 列显隐设置 ∩ 分类列按实际深度裁剪 ∩ pricingOnly 过滤。
 *
 * 表头 / 表体 / 空态 colspan / 「列显示设置」弹窗共用本函数，避免口径漂移。
 */
function siShownCols(cateD){
  return SI_COLS.filter(col=>{
    if(_siHidden[col.k]) return false;
    if(col.pricingOnly && _curSiMode!=='pricing') return false;
    return !cateColPruned(col, cateD);
  });
}

/** 当前合同数据下的分类使用深度（渲染与「列显示设置」共用）。 */
function _curCateDepth(){
  return cateUsedDepth((_curSupplyData||{}).items);
}
// 供货「下单」记录表列定义（supSub('orders') 专用）：列显隐设置（openOrderColVis）按此渲染；
// 该表不做列筛选（无 ty 字段）；「操作」列不在此列、始终显示。
const ORDER_COLS = [
  {k:'shipment_no', t:'单号'},
  {k:'material_code', t:'物资编码'},
  {k:'name', t:'设备名称'},
  {k:'material_brand', t:'品牌'},
  {k:'spec', t:'规格'},
  {k:'cate', t:'分类'},
  {k:'qty', t:'数量'},
  {k:'shipment_date', t:'日期'},
  {k:'expected_date', t:'预计到货日期'},
  {k:'receiver', t:'收货方'},
  {k:'purchase_contract_no', t:'采购合同编号'},
];
let _orderHidden = {};  // { key:true } 被隐藏的列；「分类」默认显示，用户可在列设置中关闭
// 供货「到货」记录表列定义（supSub('arrivals') 专用）：列显隐设置（openArrColVis）按此渲染；
// 「序列号」「附件」两列含操作按钮（查看/编辑），始终显示、不参与显隐。
const ARR_COLS = [
  {k:'shipment_no', t:'单号'},
  {k:'order_no', t:'对应下单单号'},
  {k:'material_code', t:'物资编码'},
  {k:'name', t:'设备名称'},
  {k:'material_brand', t:'品牌'},
  {k:'spec', t:'规格'},
  {k:'cate', t:'分类'},
  {k:'qty', t:'数量'},
  {k:'arrival_date', t:'日期'},
  {k:'receiver', t:'收货方'},
];
let _arrHidden = {};  // { key:true } 被隐藏的列；「分类」默认显示，用户可在列设置中关闭
let _siHidden = {creator:true};  // { key:true } 被隐藏的列；「创建人」默认隐藏（可在「列设置」重新勾选）
let _siFilters = {};       // { key:Set(允许的值字符串) }（col_filter.js 就地增删，勿重新赋值）
let _curSupplyData = null; // 当前供货合同对象（含 items）
let _curSiMode = 'items';    // 物资明细表模式：'items'=含「调整数量」操作列；'pricing'=计价申请视图，无操作列
let _pricingInput = {};      // { itemId: 数值 } 计价申请页「本次计价」用户编辑值，未编辑则用默认公式
let _lastPricingSubmit = null; // 最近一次计价申请提交数据（待后端接口对接时上传）
let _pricingLogs = [];        // 计价申请记录列表（用于明细弹窗查询）
let _supplyCollections = [];  // 收款记录列表（用于分摊明细弹窗查询）
let _curPricingApplies = [];  // 当前收款弹窗对应的计价申请列表（供 onCollectionPricingApplyChange 判定整笔请款）
let _curColContract = null;  // 当前收款弹窗的合同数据（总额/明细，供金额上限提示与校验）
let _colFltVals = {};      // 当前打开筛选列的去重值 {值:计数}（col_filter.js 就地增删，勿重新赋值）

function siRowFields(i){
  const priced = (i.priced_qty==null?0:i.priced_qty);
  // v7（2026-12-15）：库存销售并入「从库存到货」，已到货只取 arrived_qty
  // （采购自动反推与从库存到货都累加这一列）；旧列 sellable_qty 已退役
  // （迁移 0037 清零），不再参与已到货/未到货/未移交/计价默认量口径。
  const arrivedAll = (i.arrived_qty||0);
  const thisPricing = (_pricingInput[i.id]!==undefined) ? _pricingInput[i.id] : (arrivedAll-priced);
  return {
    // ⚠️ 分类值必须过 cateNorm：历史脏数据里有把占位文本 '（未选）' 当分类值存的（见 common.js 说明）。
    //    归一化后「脏值」与「真 NULL」在渲染 / 筛选 / 深度裁剪 / 判重预检四处**口径完全一致**。
    ...Object.fromEntries(CATE_FIELDS.map(f=>[f, cateNorm(i[f])])),
    // 「原表格行号」（2026-09-13）：源表物理行号，来自导入模板末列 / SupplyItem.src_row_no。
    // 手工新建的明细没有源表语义 ⇒ 后端为 null ⇒ 走 siCell 的 '—' 兜底。
    src_row_no:i.src_row_no,
    remark:i.remark||'',
    material_code:i.material_code, name:i.name, material_brand:i.material_brand||'', spec:i.spec,
    planned_qty:i.planned_qty, unit_price:i.unit_price,
    delivered_qty:i.delivered_qty, undelivered:(i.planned_qty||0)-(i.delivered_qty||0),
    arrived_qty:arrivedAll, unarrived:(i.delivered_qty||0)-arrivedAll,
    transferred_qty:i.transferred_qty, untransferred:arrivedAll-(i.transferred_qty||0),
    priced_qty:priced, unpriced_qty:(i.planned_qty||0)-priced,
    this_pricing:thisPricing,
    apply_amount:round2((i.unit_price||0)*thisPricing),
    line_amount:i.line_amount,
    creator:i.creator||'',
  };
}
/* ---------- 计价申请（实现已收敛到 pricing_apply.js —— 审计批次 G3，2026-09-11） ----------
   本页只留「同名薄壳 + 一处配置」。
   ⚠️ `_pricingInput` 由共享层**就地增删**（不再重新赋值）；
      `_curSupplyData` / `_pricingLogs` 在**本函数族之外**也会被重新赋值（`renderItemsTable`、
      计价申请记录页 `_pricingLogs=await api(...)`），故必须走 getter/setter 而非共享引用。
/* fmtMoney 已迁至 js/common.js（window.fmtMoney） */
const _pa = window.PricingApply.scaffold({
  ns:'ContractSupply',
  api:'/supply-contracts/',
  contractLabel:'供货合同',
  data:{get:()=>_curSupplyData, set:v=>{_curSupplyData=v;}},
  input:_pricingInput,
  logs:{get:()=>_pricingLogs, set:v=>{_pricingLogs=v;}},
  render:()=>renderItemsTable(_curSupplyData),
  amtId:'siAmt-', liveId:'siPricingLive',
  submit:'submitPricing', lumpSubmit:'submitLumpPricing',
  lumpIds:{amt:'lumpAmt', period:'lumpPeriod', date:'lumpDate', err:'lumpErr'},
});
function setPricing(id,val){ return _pa.setPricing(id,val); }
function resetPricing(){ return _pa.resetPricing(); }
function _pricingStats(){ return _pa.stats(); }
function openSubmitPricing(){ return _pa.openSubmitPricing(); }
async function submitPricing(){ return _pa.submitPricing(); }
async function openLumpPricing(){ return _pa.openLumpPricing(); }
async function submitLumpPricing(){ return _pa.submitLumpPricing(); }
function showPricingApplyDetail(id){ return _pa.showPricingApplyDetail(id); }
/* ---- 收款分摊明细弹窗（2026-10-18 落库，R-0202）----
   份额与 received_amount 回写同事务写入 supply_collection_shares；落库前的历史收款
   无份额行 ⇒ 显示「未记录分摊明细」，不反推（权重/cap 都是历史值，反推必错）。 */
function showCollectionShares(cid, rid){
  const rec=(_supplyCollections||[]).find(r=>r.id===rid);
  if(!rec){ toast('未找到该收款记录'); return; }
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
    :`<div class="muted u-p18 tac">该收款创建于分摊明细落库之前，未记录分摊构成</div>`;
  // 🔴 R-0242 复查（用户 2026-10-30 反馈）：作废单的 shares **是历史事实、要保留** ——
  // 它是「这笔钱当时分给了哪台设备」的唯一证据（`amount_events` 只记总额差分，不记分给谁），
  // 删掉就再也解释不清回退的 11000 是怎么算出来的。但不标注会让人以为「设备还记着这笔已收款」
  // ⇒ 弹窗必须说清「已作废 + 仅供追溯」。
  const _voidNote = rec.voided_at
    ? `<div class="muted u-fs12 u-mb8">本笔收款已作废（${esc(global.fmtDt(rec.voided_at))}）· 下列为<b>作废前</b>的分摊记录，仅供追溯：对应设备的已收款金额已扣回，不再计入任何统计</div>`
    : '';
  const h=`<div>
    <div class="sec-title u-mb10">收款分摊明细 · ${esc(rec.collection_no)} · ${esc(rec.collect_date)}</div>
    ${_voidNote}
    ${body}
    <div class="u-mt14 d-flex u-jcfe"><button class="sm" data-act="closeModal">关闭</button></div></div>`;
  openModal(h,"980px");
}
function siCell(col, f){
  const v=f[col.k];
  if(col.ty==='num'){ return col.k==='line_amount' ? fmtMoney(v) : fmt(v); }
  const s=v==null?'':String(v);
  // 分类列的空值统一显示为弱化占位符 —— 用户 2026-09-12 反馈「六个级别在没有信息时
  // 显示方式不一致」（成因是历史脏数据：前几级存了占位文本 '（未选）'，后几级是真 NULL）。
  // 口径与全站其它表格的空值一致（`—` + muted），且**只作用于分类列**，不动其余列。
  if(!s && _CATE_COL_KEYS.has(col.k)) return '<span class="muted">—</span>';
  return esc(s);
}
function siPass(f, cateD){
  // 只跳过**因分类深度被裁剪**的列：那些列的筛选条件不再参与判定 ——
  // 否则会出现「列都看不见了，行却在被悄悄过滤」的静默误导（本项目明令禁止的形态）。
  // ⚠️ 用户**手动隐藏**的列不走这条：手动隐藏不禁用筛选（历史语义，勿改）。
  const d=(cateD==null ? _curCateDepth() : cateD);
  for(const col of SI_COLS){
    if(cateColPruned(col, d)) continue;
    const flt=_siFilters[col.k];
    // `flt` 存在即已筛选 —— **空 Set 也算**（「全不选」= 无值通过）。
    // 旧判据 `flt.size` 把空 Set 当成"未筛选" ⇒「全不选」实际等于「清除」（2026-10-25 修）。
    if(flt){
      const v=(f[col.k]==null?'':String(f[col.k]));
      if(!flt.has(v)) return false;
    }
  }
  return true;
}
function renderItemsTable(c){
  _curSupplyData=c;
  const opCol = (_curSiMode!=='pricing');
  // 分类列按**实际使用深度**裁剪（用户拍板 2026-09-12）：某级起无信息 ⇒ 该级及之后不显示。
  const cateD = cateUsedDepth(c.items);
  const shownCols = siShownCols(cateD);
  const all=c.items.map(i=>({i,f:siRowFields(i)}));
  const visible=all.filter(r=>siPass(r.f, cateD));
  let head='<tr>';
  const visN=shownCols.length;
  for(const col of shownCols){
    const flt=_siFilters[col.k];
    const active=!!flt;
    head+=`<th data-col="${col.k}"><div class="d-flex u-aic u-jcsb u-g4">
      <span>${col.t}</span>
      <button class="fbtn ${active?'on':''}" title="筛选本列" data-act="ContractSupply.openColFilter" data-args="${escA(JSON.stringify(['$event', '$el', ('' + (col.k))]))}">▾</button>
    </div></th>`;
  }
  head += opCol ? '<th>操作</th></tr>' : '</tr>';
  let body='';
  if(!visible.length){
    body=`<tr><td colspan="${visN + (opCol?1:0)}" class="muted tac u-p18" >无匹配记录</td></tr>`;
  }else{
    visible.forEach(r=>{
      body+='<tr>';
      for(const col of shownCols){
        if(col.editable && _curSiMode==='pricing'){
          const v=(r.f[col.k]==null?'':r.f[col.k]);
          body+=`<td><input class="si-edit u-w92" type="number" name="pricing_value" aria-label="计价金额" value="${v}" data-act="ContractSupply.setPricing" data-write data-ev="input" data-args="${escA(JSON.stringify([(r.i.id), '$value']))}"></td>`;
        } else {
          body+=`<td${col.k==='apply_amount'?` id="siAmt-${r.i.id}"`:''}>${siCell(col,r.f)}</td>`;
        }
      }
      if(opCol) body+=`<td>${(r.i.edit_state||"draft")==="draft"?`<button class="ghost sm" data-act="ContractSupply.editSupItem" data-write data-args="${escA(JSON.stringify([(r.i.id)]))}">编辑</button> `:""}<button class="ghost sm" data-act="ContractSupply.adjustQty" data-write data-args="${escA(JSON.stringify([(r.i.id), (r.i.planned_qty), (r.i.tax_rate), (r.i.updated_at || null)]))}">改数量/税率</button> <button class="ghost sm u-btn-bad-ghost" data-act="ContractSupply.delSupplyItem" data-write data-args="${escA(JSON.stringify([(r.i.id)]))}">删除</button></td>`;
      body+='</tr>';
    });
  }
  $("#supItemsHead").innerHTML=head;
  $("#supItemsBody").innerHTML=body;
  renderSiActiveFilters();
  // 计价申请视图：随「本次申请数量」编辑实时刷新「拟申请金额（含税）」
  if(_curSiMode==='pricing'){
    const el=$("#siPricingLive");
    if(el){
      const s=_pricingStats();
      el.innerHTML = `拟申请金额（含税）：${_pa.markChanged()}${fmtMoney(s.sumTax)}</b>元`;
    }
  }
}
function renderSiActiveFilters(){
  const box=$("#siActiveFilters"); if(!box) return;
  const chips=[];
  // 被分类深度裁剪掉的列不出筛选 chip —— 它的筛选已被 siPass 停用，
  // 再显示 chip 会让人误以为行正在被它过滤（筛选条件本身保留在内存，数据长回来后自动恢复生效）。
  const _d=_curCateDepth();
  for(const col of SI_COLS){
    if(cateColPruned(col, _d)) continue;
    const flt=_siFilters[col.k];
    if(flt){
      // 空 Set = 用户点了「全不选」⇒ **必须给出 chip**，否则表格空了却找不到任何筛选痕迹。
      const vals = flt.size
        ? [...flt].map(v=>v===''?'（空）':v).join('、')
        : '<b>（未选任何值）</b>';
      chips.push(`<span class="chip">${col.t}: ${flt.size ? esc(vals) : vals} <button class="x" title="清除本列筛选" data-act="ContractSupply.clearColFilter" data-args="${escA(JSON.stringify([('' + (col.k))]))}">×</button></span>`);
    }
  }
  box.innerHTML = chips.length
    ? `<span class="muted">筛选中：</span>${chips.join('')} <button class="ghost sm" data-act="ContractSupply.clearAllColFilters">清除全部</button>`
    : '';
}
function openColVis(){
  const _d=_curCateDepth();
  const rows=SI_COLS.filter(col=>!(col.pricingOnly && _curSiMode!=='pricing')).map(col=>{
    const checked=_siHidden[col.k]?'':'checked';
    // 超出分类实际使用深度的列：勾选状态**保留**（用户的列偏好不丢），但显式标注「暂不显示」——
    // 否则用户会困惑「我明明勾了，为什么表里没有这一列」。
    const tag=cateColPruned(col,_d)?' <span class="muted u-fs11">（当前无数据，暂不显示）</span>':'';
    return `<tr>
      <td class="p78 u-bb-line" >${esc(col.t)}${tag}</td>
      <td class="p78 u-bb-line u-tac u-w90">
        <input class="u-wauto u-m0" type="checkbox" ${checked} data-act="ContractSupply.toggleColVis" data-ev="change" data-args="${escA(JSON.stringify([('' + (col.k)), '$checked']))}"></td>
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
      <button class="sm" data-act="ContractSupply.doneItems">完成</button></div>`;
  openModal(h);
}
function toggleColVis(k,on){
  if(on) delete _siHidden[k]; else _siHidden[k]=true;
  if(_curSupplyData) renderItemsTable(_curSupplyData);
}
// 供货「下单」记录表列显隐（与物资明细表 openColVis 同构，独立状态 _orderHidden）：
// 「操作」列不参与显隐、始终显示；勾选即时重渲染当前 tab。
function openOrderColVis(){
  const rows=ORDER_COLS.map(col=>{
    const checked=_orderHidden[col.k]?'':'checked';
    return `<tr>
      <td class="p78 u-bb-line" >${esc(col.t)}</td>
      <td class="p78 u-bb-line u-tac u-w90">
        <input class="u-wauto u-m0" type="checkbox" ${checked} data-act="ContractSupply.toggleOrderColVis" data-ev="change" data-args="${escA(JSON.stringify([('' + (col.k)), '$checked']))}"></td>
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
      <button class="sm" data-act="ContractSupply.doneOrders">完成</button></div>`;
  openModal(h);
}
function toggleOrderColVis(k,on){
  if(on) delete _orderHidden[k]; else _orderHidden[k]=true;
  if(_curSupplyCid) supSub('orders',_curSupplyCid);
}
// 供货「到货」记录表列显隐（与下单表 openOrderColVis 同构，独立状态 _arrHidden）：
// 「序列号」「附件」列（含操作按钮）不参与显隐、始终显示。
function openArrColVis(){
  const rows=ARR_COLS.map(col=>{
    const checked=_arrHidden[col.k]?'':'checked';
    return `<tr>
      <td class="p78 u-bb-line" >${esc(col.t)}</td>
      <td class="p78 u-bb-line u-tac u-w90">
        <input class="u-wauto u-m0" type="checkbox" ${checked} data-act="ContractSupply.toggleArrColVis" data-ev="change" data-args="${escA(JSON.stringify([('' + (col.k)), '$checked']))}"></td>
    </tr>`;
  }).join('');
  const h=`<div class="sec-title">选择显示的列</div>
    <div class="muted u-fs12 u-mv2-8" >取消勾选可隐藏该列（「序列号」「附件」列始终显示）</div>
    <table class="w100 u-bcol u-fs13">
      <thead><tr>
        <th class="u-tal u-p8 u-bgfa u-bb-line">列名称</th>
        <th class="tac u-p8 u-bgfa u-bb-line u-w90">显示</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="u-mt14 u-row-end u-df" >
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm" data-act="ContractSupply.doneArrivals">完成</button></div>`;
  openModal(h);
}
function toggleArrColVis(k,on){
  if(on) delete _arrHidden[k]; else _arrHidden[k]=true;
  if(_curSupplyCid) supSub('arrivals',_curSupplyCid);
}
/* ---------- 列筛选浮层（实现已收敛到 col_filter.js —— 审计批次 G2，2026-09-11） ----------
   本页只留「同名薄壳 + 一处配置」；浮层 HTML / 值清单 / 状态变更全在共享层。
   ⚠️ `_siFilters` / `_colFltVals` 改由共享层**就地增删**（不再重新赋值），
      故三处渲染消费点（L508/527/571 与 renderItemsTable / renderSiActiveFilters）
      读到的仍是同一个对象。 */
const _cf = window.ColFilter.scaffold({
  ns:'ContractSupply',
  ids:{pop:'colFilterPop', search:'colFltSearch', list:'colFltList'},
  cols:()=>SI_COLS,
  rows:()=>_curSupplyData?_curSupplyData.items:[],
  rowFields:siRowFields,
  filters:_siFilters, vals:_colFltVals,
  render:()=>{ if(_curSupplyData) renderItemsTable(_curSupplyData); renderSiActiveFilters(); },
  toggle:'toggleColFilter', clearOne:'clearColFilter', refresh:'refreshColFltList', all:'colFltAll',
  numericSort:true,
});
function colFltListHtml(k){ return _cf.listHtml(k); }
function openColFilter(ev,btn,k){ return _cf.open(ev,btn,k); }
function refreshColFltList(k){ return _cf.refresh(k); }
function toggleColFilter(k,val,on){ return _cf.toggle(k,val,on); }
function colFltAll(k,on){ return _cf.all(k,on); }
function clearColFilter(k){ return _cf.clearOne(k); }
function clearAllColFilters(){ return _cf.clearAll(); }
function closeColFilterPop(){ return _cf.close(); }
// 需求变更：点击窗口外部不再自动关闭列筛选浮层（colFilterPop / colFilterPopPur），浮层保持打开。
// 关闭仍通过浮层内的显式控件（清除/全选等调用 closeColFilterPop / closePurColFilterPop）进行。
// document.addEventListener('click', function(e){
//   for(const pid of ["colFilterPop","colFilterPopPur"]){
//     const p=$("#"+pid); if(!p||p.style.display!=='block') continue;
//     if(p.contains(e.target)) continue;
//     if(e.target.closest && e.target.closest('.fbtn')) continue;
//     if(pid==="colFilterPop") closeColFilterPop(); else closePurColFilterPop();
//   }
// });

/* 合同详情页签分页（2026-10-27）
   为什么是客户端分页而不是 apiPage：
   - 「下单 / 到货」两个页签共用 `/shipments`（同表，靠 kind 区分），服务端没有 kind 过滤参数
     ⇒ 真分页会把两类混进同一页，前端再过滤就会出现「某页行数变少、总数对不上」。
   - 其余页签虽为独立端点，但同一合同内行数有界（数百级），拉全再分页实现统一、无需后端配合。
   代价：每次翻页会重跑一次 supSub（重新 apiAll）。合同级数据量下 1~2 个请求，可接受。 */
const _supPg = {};
function _supPgState(kind){
  if(!_supPg[kind]) _supPg[kind] = { page: 1, ps: (global.Pager ? Pager.size("sup_" + kind, 50) : 50) };
  return _supPg[kind];
}
function _supPgSlice(kind, list){
  const st = _supPgState(kind);
  if(global.Pager) st.page = Pager.clampPage(st.page, list.length, st.ps);
  return { st: st, rows: global.Pager ? Pager.slice(list, st.page, st.ps) : list };
}
function _supPgRender(kind, id, total){
  const box = $("#sup_pg_" + kind);
  if(!box || !global.Pager) return;
  const st = _supPgState(kind);
  Pager.render(box, {
    page: st.page, pageSize: st.ps, total: total, storageKey: "sup_" + kind,
    onChange: function(v){ st.page = v.page; st.ps = v.pageSize; supSub(kind, id); },
  });
}

/** 用一次合同读数刷新「详情头部」的五个金额 + `_curSupplyData`（2026-12-10，与采购侧同构）。
 *  新增/编辑/删除明细后只重渲染子区，头部金额与缓存都会停在旧值 ⇒ 合同金额恒显示旧数。 */
function _applySupSummary(c){
  if(!c) return;
  _curSupplyData = c;
  const set=(id,v)=>{const el=document.getElementById(id); if(el) el.textContent=v;};
  set('supSignedAmount', fmtMoney(c.signed_amount));
  set('supTotalAmount', fmtMoney(c.total_amount));
  set('supOrderedAmount', fmtMoney(c.ordered_amount));
  set('supPricedAmount', fmtMoney(c.priced_amount));
  set('supAppliedAmount', fmtMoney(c.applied_amount));
  set('supReceivedAmount', fmtMoney(c.received_amount));
}

async function supSub(kind,id){
  App.closeAllColFilterPops();
  _curSupplyCid = id;
  const _tabs=document.querySelectorAll(".subtab");
  _tabs.forEach(t=>t.classList.remove("active"));
  // 🔴 P1-7（2026-10-03 修复）：原先读 `getAttribute("onclick")` 判高亮，
  //    而内联事件已于 2026-09-23 全量退役（`grep -rn 'onclick="' frontend/` 只命中注释）
  //    ⇒ 该属性**恒为 null** ⇒ `indexOf(...)` 恒 -1 ⇒ `_t` 恒 undefined。
  //    而上一行已把所有 `.subtab` 的 active 全部 remove、之后无任何补回
  //    ⇒ **点任一非首个子页签，所有子页签高亮全部消失**。
  //    现改读 `data-args`（`dataset.args` 由浏览器自动解 HTML 实体，无需手写解码）。
  const _t=[..._tabs].find(t=>{try{return JSON.parse(t.dataset.args||"[]")[0]===kind;}catch(_){return false;}});
  if(_t) _t.classList.add("active");
  const box=$("#supSub");
  if(kind==="items"){
    const c=await api("/supply-contracts/"+id);
    _applySupSummary(c);   // 头部金额 + _curSupplyData 同源刷新（2026-12-10）
    let h=`<div class="d-flex u-tags-wrap u-mb12 u-gap10">
      <button class="sm" data-act="ContractSupply.addSupplyItem" data-write data-args="${escA(JSON.stringify([(id), (c.tax_rate||0.13)]))}">+ 添加物资</button>
      <button class="sm" data-act="ContractSupply.openImportSupplyItems" data-write data-args="${escA(JSON.stringify([(id)]))}">导入Excel</button>
      <button class="sm" data-act="ContractSupply.openBatchAdjust" data-write data-args="${escA(JSON.stringify([(id)]))}">批量调整</button>
      <button class="sm" data-act="ContractSupply.newShipment" data-write data-args="${escA(JSON.stringify([(id), 'order']))}">+ 下单</button>
      <button class="sm" data-act="ContractSupply.newShipment" data-write data-args="${escA(JSON.stringify([(id), 'arrive']))}">+ 到货（纯供货）</button>
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + '/export/supply-contracts/' + (id)), ('' + '供货合同物资清单_' + (id) + '.xlsx')]))}">导出Excel</button>
      <button class="sm" data-act="ContractSupply.openColVis">⊙ 列显示设置</button></div>
      <div id="siActiveFilters" class="u-mb6"></div>
      <div class="tbl-scroll"><table class="wide"><thead id="supItemsHead"></thead><tbody id="supItemsBody"></tbody></table></div>`;
    box.innerHTML=h;
    _curSiMode='items';
    renderItemsTable(c);
  }else if(kind==="acl"){
    Users.contractAclTab("supply", id, "#supSub");
  }else if(kind==="orders"){
    // ⚠️ 见文件头 _supPg 注释：/shipments 同表混「下单/到货」两类，只能拉全后过滤再客户端分页
    //    （原 `?limit=500` 会让第 501 条起静默消失）。
    const list=await apiAll(`/supply-contracts/${id}/shipments`);
    const c=await api('/supply-contracts/'+id); const im=Object.fromEntries((c.items||[]).map(i=>[i.id,i]));
    const orders=(list||[]).filter(s=>s.kind!=="arrive");
    // 缓存供打印函数使用（打印单需读取完整下单数据 + 合同 + 物资明细）
    window._supplyOrders=orders; window._supplyContract=c; window._supplyItemMap=im;
    // 分页只影响渲染；上述缓存必须保留**全量**（打印/编辑弹窗按 id 回查跨页记录）
    const pageRows=_supPgSlice("orders", orders).rows;
    // 列显隐（openOrderColVis）：ORDER_COLS 定义列，_orderHidden 记录隐藏项；「操作」列始终显示
    const visCols=ORDER_COLS.filter(col=>!_orderHidden[col.k]);
    const ths=visCols.map(col=>`<th>${esc(col.t)}</th>`).join('')+`<th>操作</th>`;
    let h=`<div class="d-flex u-row u-mb8" >
      <button class="sm" data-act="ContractSupply.newShipment" data-write data-args="${escA(JSON.stringify([(id), 'order']))}">+ 下单</button>
      <button class="sm" data-act="ContractSupply.openOrderColVis">⊙ 列显示设置</button></div>
      <div class="tbl-scroll"><table class="wide"><thead><tr>${ths}</tr></thead><tbody>`;
    if(!orders.length){ h+=`<tr><td colspan="${visCols.length+1}" class="muted">暂无下单记录</td></tr>`; }
    pageRows.forEach(s=>{
      const it=im[s.item_id]||{};
      const linked=!!s.purchase_contract_no;
      // 分类列：单元格显示末级分类（有值的最末一级），完整层级路径放 title hover 查看；超长省略
      // （路径由 CATE_FIELDS 派生，自动适配 MAX_CATE_LEVEL）
      const catParts=CATE_FIELDS.map(f=>cateNorm(it[f])).filter(Boolean);
      const catCell=catParts.length
        ? `<span title="${escA(catParts.join(' / '))}" class="d-ib u-ellip u-mxw130 u-vab">${esc(catParts[catParts.length-1])}</span>`
        : `<span class="muted">—</span>`;
      const tds=visCols.map(col=>{
        switch(col.k){
          case 'shipment_no': return `<td>${esc(s.shipment_no)}${voidTag(s)}</td>`;
          case 'material_code': return `<td>${esc(s.material_code||'')}</td>`;
          case 'name': return `<td>${esc(it.name||'')}</td>`;
          case 'material_brand': return `<td>${esc(it.material_brand||'')}</td>`;
          case 'spec': return `<td>${esc(it.spec||'')}</td>`;
          case 'cate': return `<td>${catCell}</td>`;
          case 'qty': return `<td>${fmt(s.qty)}</td>`;
          case 'shipment_date': return `<td>${esc(s.shipment_date)}</td>`;
          case 'expected_date': {
            // 联动采购单被单独调整过且与本单不一致时，明确标出来（方案 D）：否则两个各自
            // 合法的日期各自静默显示，采购页/供货页看到的是两个值，无人知道该信哪个。
            const forked = s.linked_purchase_expected_date
              ? `<div class="muted u-sub-note">采购侧已单独调整为 ${esc(s.linked_purchase_expected_date)}</div>`
              : "";
            return `<td>${esc(s.expected_date||'—')}${forked}</td>`;
          }
          case 'receiver': return `<td>${esc(s.receiver)}</td>`;
          case 'purchase_contract_no': return `<td>${esc(s.purchase_contract_no||'')}${linked?' <span class="d-ib sup-linked" title="联动下单：删除会一并清除系统生成的采购下单与联动关系">🔒 联动</span>':''}</td>`;
        }
        return '';
      }).join('');
      h+=`<tr>${tds}<td>${s.voided_at?'':'<button class="ghost sm" data-act="ContractSupply.voidShipment" data-write data-args="'+escA(JSON.stringify([(id), (s.id), 'order']))+'">作废</button> '}${(!s.voided_at && s.fulfillment_plan==="pending")?`<button class="ghost sm" data-act="ContractSupply.openFulfillDialog" data-write data-args="${escA(JSON.stringify([(id), (s.id)]))}">定履约</button> `:''}${(!s.voided_at && s.fulfillment_plan==="stock")?`<button class="ghost sm" data-act="ContractSupply.openStockArrival" data-write data-args="${escA(JSON.stringify([(id), (s.id)]))}">从库存到货</button> `:''}<button class="sm" data-act="Print.gotoPrint" data-args="${escA(JSON.stringify(['supply', 'order', (id), (s.id)]))}">打印</button> ${s.voided_at?'':`<button class="ghost sm" data-act="ContractSupply.editShipment" data-write data-args="${escA(JSON.stringify([(s.id)]))}">编辑</button> <button class="ghost sm" data-act="ContractSupply.deleteShipment" data-write data-args="${escA(JSON.stringify([(s.id)]))}">删除</button>`}</td></tr>`;
    });
    box.innerHTML=h+`</tbody></table></div><div id="sup_pg_orders"></div>`;
    _supPgRender("orders", id, orders.length);
  }else if(kind==="arrivals"){
    // ⚠️ 同 orders：/shipments 同表混两类，只能拉全后过滤再客户端分页（原 limit=500 会丢第 501 条起）。
    const list=await apiAll(`/supply-contracts/${id}/shipments`);
    const c=await api('/supply-contracts/'+id); const im=Object.fromEntries((c.items||[]).map(i=>[i.id,i]));
    const arr=(list||[]).filter(s=>s.kind==="arrive");
    // v6：只有「未联动采购」的下单才允许人工录到货。全部已联动时不再给入口，
    // 避免点开表单选完才发现后端 400（到货本就由采购到货自动反推）。
    const allOrders=(list||[]).filter(s=>s.kind!=="arrive");
    const hasPure=allOrders.some(o=>!o.purchase_contract_no);
    window._supArrivals=arr;  // 缓存供「序列号 查看/编辑」弹窗读取（含 serial_numbers）；保持全量，勿换成分页行
    const pageRows=_supPgSlice("arrivals", arr).rows;
    const canGotoWh = (typeof global.hasPerm === 'function' && global.hasPerm('warehouse:read')) || (typeof global.isAdminUser === 'function' && global.isAdminUser());
    // 列显隐（openArrColVis）：ARR_COLS 定义列，_arrHidden 记录隐藏项；「序列号」「附件」列始终显示
    const visCols=ARR_COLS.filter(col=>!_arrHidden[col.k]);
    const ths=visCols.map(col=>`<th>${esc(col.t)}</th>`).join('')+`<th>序列号</th><th>仓库单号</th><th>附件</th>`;
    let h=`<div class="d-flex u-row u-mb8" >
      ${hasPure
        ? `<button class="sm" data-act="ContractSupply.newShipment" data-write data-args="${escA(JSON.stringify([(id), 'arrive']))}">+ 到货（纯供货）</button>`
        : `<span class="muted u-fs12">全部下单已联动采购：到货由采购到货自动生成，无需人工录入</span>`}
      <button class="sm" data-act="ContractSupply.openArrColVis">⊙ 列显示设置</button></div>
      <div class="tbl-scroll"><table class="wide"><thead><tr>${ths}</tr></thead><tbody>`;
    if(!arr.length){ h+=`<tr><td colspan="${visCols.length+3}" class="muted">暂无到货记录</td></tr>`; }
    pageRows.forEach(s=>{
      const it=im[s.item_id]||{};
      // 分类列：单元格显示末级分类（有值的最末一级），完整层级路径放 title hover 查看；超长省略
      // （路径由 CATE_FIELDS 派生，自动适配 MAX_CATE_LEVEL）
      const catParts=CATE_FIELDS.map(f=>cateNorm(it[f])).filter(Boolean);
      const catCell=catParts.length
        ? `<span title="${escA(catParts.join(' / '))}" class="d-ib u-ellip u-mxw130 u-vab">${esc(catParts[catParts.length-1])}</span>`
        : `<span class="muted">—</span>`;
      const tds=visCols.map(col=>{
        switch(col.k){
          case 'shipment_no': return `<td>${esc(s.shipment_no)}${voidTag(s)}</td>`;
          case 'order_no': return `<td>${esc(s.order_no||'')}</td>`;
          case 'material_code': return `<td>${esc(s.material_code||'')}</td>`;
          case 'name': return `<td>${esc(it.name||'')}</td>`;
          case 'material_brand': return `<td>${esc(it.material_brand||'')}</td>`;
          case 'spec': return `<td>${esc(it.spec||'')}</td>`;
          case 'cate': return `<td>${catCell}</td>`;
          case 'qty': return `<td>${fmt(s.qty)}</td>`;
          case 'arrival_date': return `<td>${esc(s.shipment_date)}</td>`;
          case 'receiver': return `<td>${esc(s.receiver)}</td>`;
        }
        return '';
      }).join('');
      h+=`<tr>${tds}<td>${s.serial_numbers?`<span class="muted u-fs12">已录入</span>`:'<span class="muted u-fs12">—</span>'}<button class="ghost sm u-ml6"  data-act="ContractSupply.editSerials" data-write data-args="${escA(JSON.stringify(['shipment', (id), (s.id)]))}">查看/编辑</button></td><td>${s.voided_at?'':(s.wh_doc_no
          ? (canGotoWh ? `<button class="ghost sm" data-act="App.gotoWarehouseDoc" data-args="${escA(JSON.stringify(['transfer', s.wh_doc_id]))}">${esc(s.wh_doc_no)} · ${s.wh_doc_status==='draft'?'待过账':'已过账'}</button> `
            : `<span class="muted u-fs12" title="无仓库查看权限（warehouse:read），不能跳转">${esc(s.wh_doc_no)} · ${s.wh_doc_status==='draft'?'待过账':'已过账'}</span> `)
          : '<span class="muted u-fs12">—</span> ')
          + `<button class="ghost sm" data-act="ContractSupply.voidShipment" data-write data-args="${escA(JSON.stringify([(id), (s.id), 'arrive']))}">作废</button> `}<button class="ghost sm" data-act="ContractSupply.openArrivalSources" data-args="${escA(JSON.stringify([(id), (s.id)]))}">到货来源</button> <button class="ghost sm" data-act="Attach.viewArrivalAttachments" data-args="${escA(JSON.stringify(['supply_shipment', (s.id), (id), !!_supCanWrite]))}">查看/编辑</button></td></tr>`;
    });
    box.innerHTML=h+`</tbody></table></div><div id="sup_pg_arrivals"></div>`;
    _supPgRender("arrivals", id, arr.length);
  }else if(kind==="transfers"){
    const list=await apiAll(`/supply-contracts/${id}/transfers`);
    const c=await api('/supply-contracts/'+id); const im=Object.fromEntries((c.items||[]).map(i=>[i.id,i]));
    // 缓存供打印函数使用（打印单需读取完整移交数据 + 合同 + 物资明细）；保持全量
    window._supplyTransfers=list; window._supplyContract=c; window._supplyItemMap=im;
    const pageRows=_supPgSlice("transfers", list).rows;
    const canGotoWh = (typeof global.hasPerm === 'function' && global.hasPerm('warehouse:read')) || (typeof global.isAdminUser === 'function' && global.isAdminUser());
    let h=`<button class="sm" data-act="ContractSupply.newTransfer" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 移交</button><table><thead><tr><th>移交单号</th><th>从</th><th>到</th><th>设备名称</th><th>品牌</th><th>规格</th><th>数量</th><th>日期</th><th>经手人</th><th>仓库单号</th><th>附件</th><th>操作</th></tr></thead><tbody>`;
    if(!list.length){ h+=`<tr><td colspan="12" class="muted">暂无移交记录</td></tr>`; }
    pageRows.forEach(t=>{const it=t.item_id?im[t.item_id]:null;h+=`<tr><td>${esc(t.transfer_no||"—")}${voidTag(t)}</td><td>${esc(t.from_warehouse_name||("-"))}</td><td>${esc(t.to_warehouse_name||"-")}</td><td>${esc(it?it.name:"—")}</td><td>${esc(it?it.material_brand:"—")}</td><td>${esc(it?it.spec:"—")}</td><td>${fmt(t.qty)}</td><td>${esc(t.transfer_date)}</td><td>${esc(t.handler)}</td><td>${t.voided_at?'':(t.wh_doc_no
          ? (canGotoWh ? `<button class="ghost sm" data-act="App.gotoWarehouseDoc" data-args="${escA(JSON.stringify(['transfer', t.wh_doc_id]))}">${esc(t.wh_doc_no)} · ${t.wh_doc_status==='posted'?'已过账':(t.wh_doc_status==='shipped'?'在途':(t.wh_doc_status==='received'?'已接收':'待发出'))}</button> `
            : `<span class="muted u-fs12" title="无仓库查看权限（warehouse:read），不能跳转">${esc(t.wh_doc_no)} · ${t.wh_doc_status==='posted'?'已过账':(t.wh_doc_status==='shipped'?'在途':(t.wh_doc_status==='received'?'已接收':'待发出'))}</span> `)
          : '<span class="muted u-fs12">—</span> ')
          + `<button class="ghost sm" data-act="ContractSupply.voidTransfer" data-write data-args="${escA(JSON.stringify([(id), (t.id)]))}">作废</button> `}<button class="ghost sm" data-act="Attach.viewArrivalAttachments" data-args="${escA(JSON.stringify(['supply_transfer', (t.id), (id), !!_supCanWrite]))}">查看/编辑</button></td><td><button class="sm" data-act="Print.gotoPrint" data-args="${escA(JSON.stringify(['supply', 'transfer', (id), (t.id)]))}">打印</button></td></tr>`;});
    box.innerHTML=h+`</tbody></table><div id="sup_pg_transfers"></div>`;
    _supPgRender("transfers", id, list.length);
  }else if(kind==="pricing"){
    const c=await api("/supply-contracts/"+id);
    _curSiMode='pricing';
    let h=`<div class="d-flex u-row-mb u-fww u-gap10 u-mb12var">
      <button class="sm" data-act="ContractSupply.openColVis">⊙ 列显示设置</button>
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + '/export/supply-contracts/' + (id)), ('' + '供货合同计价申请_' + (id) + '.xlsx')]))}">导出Excel</button>
      <button class="sm" data-act="ContractSupply.openPricingImport" data-write data-args="${escA(JSON.stringify([(id)]))}">导入Excel</button>
      <button class="sm ghost" data-act="ContractSupply.resetPricing" data-write>重置</button>
      <button class="sm primary" data-act="ContractSupply.openSubmitPricing" data-write>提交</button>
      <button class="sm" data-act="ContractSupply.openLumpPricing" data-write>无具体项目请款</button>
      <div id="siPricingLive" class="si-pricing-live">拟申请金额（含税）：${_pa.markChanged()}${fmtMoney(_pricingStats().sumTax)}</b>元</div></div>
    <div id="siActiveFilters" class="u-mb6"></div>
    <div class="tbl-scroll"><table class="wide"><thead id="supItemsHead"></thead><tbody id="supItemsBody"></tbody></table></div>`;
    box.innerHTML=h;
    renderItemsTable(c);
  }else if(kind==="pricingLogs"){
    try {
      _pricingLogs=await apiAll(`/supply-contracts/${id}/pricing-applies`);
      let h=`<div class="muted u-mb10">每次提交计价申请在此留痕，按提交时间倒序。</div>`;
      if(!_pricingLogs.length){
        h+=`<div class="muted u-p18 tac">暂无计价申请记录</div>`;
      }else{
        const pageRows=_supPgSlice("pricingLogs", _pricingLogs).rows;
        h+=`<div class="tbl-scroll"><table class="wide"><thead><tr><th>计价期数</th><th>计价日期</th><th>项目数</th><th>申请金额(不含税)</th><th>含税申请金额</th><th>核销金额</th><th>已收款金额</th><th>待收款金额</th><th>提交时间</th><th>提交人</th><th>明细</th></tr></thead><tbody>`;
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
            +`<td><button class="ghost sm" data-act="ContractSupply.showPricingApplyDetail" data-args="${escA(JSON.stringify([(r.id)]))}">明细</button></td></tr>`;
        });
        h+=`</tbody></table></div><div id="sup_pg_pricingLogs"></div>`;
      }
      box.innerHTML=h;
      // 计价申请记录也是长清单（按提交时间累积）：与其它页签同口径分页
      _supPgRender("pricingLogs", id, _pricingLogs.length);
    } catch (error) {
      console.error('加载计价申请记录失败:', error);
      box.innerHTML=`<div class="err u-p18 tac">加载计价申请记录失败: ${error.message}</div>`;
    }
  }else if(kind==="collections"){
    try {
      const list=await apiAll(`/supply-contracts/${id}/collections`);
      _supplyCollections=list;   // 分摊弹窗/打印按 id 回查，保持全量
      const pageRows=_supPgSlice("collections", list).rows;
      let h=`<button class="sm" data-act="ContractSupply.newCollection" data-write data-args="${escA(JSON.stringify([(id)]))}">+ 收款</button><table><thead><tr><th>单号</th><th>金额</th><th>日期</th><th>付款方</th><th>方式</th><th>分摊</th></tr></thead><tbody>`;
      pageRows.forEach(c=>{h+=`<tr><td>${esc(c.collection_no)}${voidTag(c)}</td><td>${fmtMoney(c.amount)}</td><td>${esc(c.collect_date)}</td><td>${esc(c.payer)}</td><td>${esc(c.method)}</td>`
        +`<td>${c.voided_at?'':'<button class="ghost sm" data-act="ContractSupply.voidCollection" data-write data-args="'+escA(JSON.stringify([(id), (c.id)]))+'">作废</button> '}<button class="ghost sm" data-act="ContractSupply.showCollectionShares" data-args="${escA(JSON.stringify([(id), (c.id)]))}">分摊</button></td></tr>`;});
      box.innerHTML=h+`</tbody></table><div id="sup_pg_collections"></div>`;
      _supPgRender("collections", id, list.length);
    } catch (error) {
      console.error('加载收款记录失败:', error);
      box.innerHTML=`<div class="err u-p18 tac">加载收款记录失败: ${error.message}</div>`;
    }
  }else if(kind==="adjust"){
    /* 数量/税率调整日志（2026-10-17：原「数量调整日志」，税率维度并入同一张审计表）。
       只列有调整流水的物资；一行可含数量变更、税率变更或两者（单元格按 is not None 判别）。 */
    try {
      const c=await api("/supply-contracts/"+id);
      let rows="";
      for(const i of c.items){
        const logs=await api(`/supply-contracts/items/${i.id}/adjustments?limit=500`).catch(()=>[]);
        /* 调整人优先显示账号名；老接口/缓存无 adjusted_by_username 时降级显示 user_id */
        logs.forEach(l=>{rows+=`<tr><td>${esc(i.name)}</td><td>${adjQtyCell(l)}</td><td>${adjTaxCell(l)}</td><td>${esc(l.reason)}</td><td>${esc(l.adjusted_by_username || l.adjusted_by)}</td></tr>`;});
      }
      box.innerHTML = rows
        ? `<table><thead><tr><th>物资</th><th>数量调整</th><th>税率调整</th><th>原因</th><th>调整人</th></tr></thead><tbody>${rows}</tbody></table>`
        : `<div class="muted u-para u-fs12 u-tac">暂无调整记录</div>`;
    } catch (error) {
      console.error('加载调整日志失败:', error);
      box.innerHTML=`<div class="err u-tac u-para">加载调整日志失败: ${error.message}</div>`;
    }
  }else if(kind==="taxrate"){
    const c=await api("/supply-contracts/"+id);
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
      <button class="sm u-mt12" data-act="ContractSupply.saveTaxRate" data-write data-args="${escA(JSON.stringify([(id)]))}">保存调整</button>
    </div>`;
  }else if(kind==="categories"){
    // 分类主数据按合同隔离（2026-09-01）；2026-09-06 D-15 展示层镜像资料库的行式树（原参照「权限管理」页，
    // 该页已于 2026-09-26 撤除 ⇒ 现在同一外观的范例是「资料库 → 标签管理」）：
    // 行内 折叠三角+层级缩进+点号，页顶 搜索（命中+祖先链）+全部展开/折叠；交互函数见 _catXxx 一组
    _catErr="";
    try{ _catList=await api("/categories?contract_id="+id); }
    catch(e){ _catList=[]; _catErr=(e&&e.message)||"加载失败"; }
    _catDrawPage(id);
  }
  await refreshSupplyAmounts(id);  // 子列表刷新后同步刷新顶部金额汇总
}
/* ================= 分类树行式展示（2026-09-06 D-15：镜像资料库的行式树；范例页见「标签管理」） ================= */
const LS_CAT_FOLD = "sup_cat_fold_v1";  // 分类折叠偏好：id -> true（localStorage 持久化）
let _catList = [];   // 当前合同分类全量（扁平，含 parent_id/level；分类页渲染/折叠/搜索的本地数据源）
let _catErr = "";    // 分类加载失败原因（WP3：权限不足/网络错显式提示，不静默空树）
/** 分类树写入口判定（WP3）：分类属于供货合同子树，写权限 = 当前合同 can_write
 *  （后端 = 全局 supply:write ∪ 本合同 GRANT − 本合同 DENY），不再判 party:write。 */
function _catCanWrite(){
  if(_curSupplyData && _curSupplyData.status === "closed") return false;   // 已关闭：分类同样冻结（2026-12-28 H-07）
  if(_curSupplyData && typeof _curSupplyData.can_write === "boolean") return _curSupplyData.can_write;
  if(typeof _supCanWrite === "boolean") return _supCanWrite;
  return !global.canPerm || global.canPerm("supply:write");
}
let _catFold = {};   // 折叠态：分类 id -> true 折叠
let _catQ = "";      // 分类树搜索关键字（本会话级；切合同/刷新保留）
(function hydrateCatFold(){
  try{
    const s = localStorage.getItem(LS_CAT_FOLD);
    if(s){ const o = JSON.parse(s); if(o && typeof o === "object") _catFold = o; }
  }catch(e){ /* localStorage 不可用时退化为会话内存态 */ }
})();
function _catSaveFold(){
  try{ localStorage.setItem(LS_CAT_FOLD, JSON.stringify(_catFold || {})); }catch(e){ /* 忽略 */ }
}
/** 构造 父->子 索引（parent_id null/0 视为根），子按名称拼音排序（与原实现一致）。 */
function _catIndex(){
  const byId=new Map(), byParent=new Map();
  (_catList||[]).forEach(c=>{
    byId.set(c.id,c);
    const p=c.parent_id||0;
    if(!byParent.has(p)) byParent.set(p,[]);
    byParent.get(p).push(c);
  });
  byParent.forEach(a=>a.sort((x,y)=>(x.name||"").localeCompare(y.name||"","zh")));
  return {byId,byParent,roots:byParent.get(0)||[]};
}
/** 分类名搜索命中高亮（逐段转义防注入；样式复用资料库 libtag-hl）。 */
function _catHlName(name){
  const q=(_catQ||"").trim();
  if(!q) return esc(name);
  const lc=name.toLowerCase(), ql=q.toLowerCase();
  const out=[]; let i=0,p;
  while((p=lc.indexOf(ql,i))>=0){
    out.push(esc(name.slice(i,p)),`<mark class="libtag-hl">`,esc(name.slice(p,p+ql.length)),`</mark>`);
    i=p+ql.length;
  }
  out.push(esc(name.slice(i)));
  return out.join("");
}
/** 全量重绘分类页（壳 + 工具栏 + 行区；折叠/搜索只调 _catFillRows 以保住搜索框焦点）。 */
function _catDrawPage(cid){
  const box=$("#supSub"); if(!box) return;
  const hasKids=_catList.some(c=>c.parent_id!=null);
  const rootAdd=(_catAddFor && _catAddFor.id===0)
    ? `<div class="d-flex u-row-center u-mv2-8 u-gap6">
        <input id="cat_in_child" placeholder="输入一级分类名称" class="fx1 u-mxw320" >
        <button class="sm" data-act="ContractSupply.saveCatChild">保存</button>
        <button class="ghost sm" data-act="ContractSupply.cancelCatAdd">取消</button></div>`:"";
  box.innerHTML=`
    <div class="d-flex u-jcsb u-aic u-fww u-g8 u-mb6">
      <div class="sec-title libtag-ck" >分类树（本合同独立主数据）</div>
      <span class="d-flex u-row-center">
        <span class="muted u-fs11">共 ${_catList.length} 个分类</span>
        ${_catCanWrite()?`<button class="sm" data-act="ContractSupply.showCatAdd" data-args="[0]">+ 添加一级分类</button>`:""}
      </span></div>
    <div class="d-flex u-row-mb u-fww u-mb6var">
      <input type="search" id="cat_q" class="libtag-q" value="${esc((_catQ||"").trim())}" placeholder="搜索分类名…"
        title="只显示名字含关键字的分类及其父级链" data-act="ContractSupply.catQ" data-ev="input" data-args="[&quot;$value&quot;]">
      ${hasKids?`<button class="ghost sm" data-act="ContractSupply.catFoldAll" data-args="[false]" title="展开全部子分类">全部展开</button>
      <button class="ghost sm" data-act="ContractSupply.catFoldAll" data-args="[true]" title="折叠全部子分类">全部折叠</button>`:""}
      <span id="cat_qinfo" class="muted u-fs11"></span>
    </div>
    ${rootAdd}
    ${_catErr ? `<div class="err u-mb6">分类加载失败：${esc(_catErr)} <button class="sm ghost" data-act="ContractSupply.catRetry">重试</button></div>` : ""}
    <div id="cat_tree" class="cat-treepane"></div>
    <div class="muted u-sub-note u-lh17 u-mt8var">分类为<b>本合同</b>的独立主数据，树形组织（每个下级有且只有一个上级，最多 <b>${CATE_LEVELS}</b> 级），供本合同添加物资明细时<b>级联选择</b>（明细页的分类下拉按本树<b>实际深度</b>渲染，不用到的层级不会出现）。同一父级下名称不可重复，不同父级下可同名；仅可删除无子级的分类；删除不影响已绑定到物资的分类文字。</div>`;
  _catFillRows();
}
/** 只刷新 #cat_tree 行区与 #cat_qinfo（搜索输入框位于壳内，重绘后保持焦点）。 */
function _catFillRows(){
  const tree=$("#cat_tree"); const info=$("#cat_qinfo");
  if(!tree) return;
  if(!_catList.length){
    tree.innerHTML=`<div class="muted u-p10-8" >暂无分类，点击「+ 添加一级分类」开始建立</div>`;
    if(info) info.textContent="";
    return;
  }
  const ix=_catIndex();
  const q=(_catQ||"").trim().toLowerCase();
  const rows=[];   // 扁平行顺序
  if(q){
    // 搜索模式：只保留「名字含 q 的节点 + 全部祖先」（祖先链强制展开，子孙不附带）
    const subHit={};
    const mark=t=>{ let r=((t.name||"").toLowerCase().indexOf(q)>=0);
      (ix.byParent.get(t.id)||[]).forEach(ch=>{ if(mark(ch)) r=true; });
      subHit[t.id]=r; return r; };
    ix.roots.forEach(mark);
    const walkQ=list=>list.forEach(t=>{
      if(!subHit[t.id]) return;
      rows.push(t);
      walkQ(ix.byParent.get(t.id)||[]);
    });
    walkQ(ix.roots);
  }else{
    // 普通浏览：折叠剪枝（折叠节点自身保留、子孙隐藏）
    const walk=list=>list.forEach(t=>{
      rows.push(t);
      const kids=ix.byParent.get(t.id)||[];
      if(kids.length && !_catFold[t.id]) walk(kids);
    });
    walk(ix.roots);
  }
  const html=rows.map(t=>{
    const kids=ix.byParent.get(t.id)||[];
    const hasK=kids.length>0;
    const folded=!!_catFold[t.id];
    const lvl=t.level||1;
    // 三角按钮已收敛到通用纯函数层 Tree.tri（A 方案第二批 2026-09-10）；
    // title 必须显式传「子分类」（Tree.tri 默认文案是「子级」）。
    const tri=window.Tree.tri(folded, hasK && !q, 'ContractSupply.catFold', [t.id], `${folded?"展开":"折叠"}子分类`);
    // 圆点已收敛到 Tree.dotBare（A 方案第三批 2026-09-10）：不带 title，保证零行为变化。
    const dot=window.Tree.dotBare(hasK);
    const nm=`<span class="libtag-name"><span class="libtag-name-txt" title="${escA(t.name||"")}">${_catHlName(t.name||"")}</span>
        <span class="muted u-fs11 u-fx0a u-ml6">L${lvl}</span></span>`;
    // ⚠️ 「添加子级」按钮的可见性上限**必须派生**自 CATE_LEVELS（层级容量单一真源的前端镜像），
    //    勿写死数字：2026-09-12 实测漏改过一处 `lvl<4`，表现为「建到 4 级就没有添加子级按钮了」，
    //    且**不报错**（用户只能自己去猜为什么按钮消失）。守卫用例见 tests/api/test_supply_cate_level.py。
    const acts=`<span class="d-flex u-row-center u-gap6 u-fx0a">
        ${(_catCanWrite() && lvl<CATE_LEVELS)?`<button class="ghost sm" data-act="ContractSupply.showCatAdd" data-args="${escA(JSON.stringify([(t.id)]))}">添加子级</button>`:""}
        ${(_catCanWrite() && !hasK)?`<button class="ghost sm u-cbad"  data-act="ContractSupply.delCategory" data-args="${escA(JSON.stringify([(t.id)]))}">删除</button>`:""}</span>`;
    let r=`<div class="libtag-row" data-cid="${t.id}" data-lvl="${lvl}">${tri}${dot}${nm}
        <span class="fx1"></span>${acts}</div>`;
    // 行内「添加子级」输入框：紧跟父行下方、与子级同缩进（缩进同样走 data-lvl + CSSOM）
    if(_catAddFor && _catAddFor.id===t.id){
      r+=`<div class="d-flex u-g6 u-aic sup-childrow" data-lvl="${lvl + 1}">
        <input id="cat_in_child" placeholder="输入${lvl+1}级分类名称" class="fx1 u-mxw320" >
        <button class="sm" data-act="ContractSupply.saveCatChild" data-args="${escA(JSON.stringify([(t.id)]))}">保存</button>
        <button class="ghost sm" data-act="ContractSupply.cancelCatAdd">取消</button></div>`;
    }
    return r;
  }).join("");
  const qtext=esc((_catQ||"").trim());
  if(!html){
    window.Tree.rowsInto(tree, `<div class="muted u-p10-8" >无匹配「${qtext}」的分类；换个关键字或清空搜索。</div>`);
    if(info) info.innerHTML=`搜索「${qtext}」无匹配。`;
    return;
  }
  // 树行必须走 rowsInto（= innerHTML + applyIndent）：缩进由行上的 data-lvl 经 CSSOM 落地。
  window.Tree.rowsInto(tree, html);
  if(info) info.innerHTML=q?`搜索「${qtext}」：显示 ${rows.length} 行（命中节点 + 祖先链）。折叠偏好未改变，清空关键字后恢复整树。`:"";
}
/** 折叠/展开某分类（localStorage 持久化，与资料库树一致）。 */
function catFold(id){
  if(_catFold[id]) delete _catFold[id]; else _catFold[id]=true;
  _catSaveFold();
  _catFillRows();
}
/** 全部展开(false)/全部折叠(true)。 */
function catRetry(){
  if(_curSupplyCid) supSub("categories", _curSupplyCid);
}

function catFoldAll(collapse){
  const ix=_catIndex();
  ix.byParent.forEach((kids,p)=>{
    if(p===0 || !kids.length) return;   // 根哨兵 / 无子节点不参与
    if(collapse) _catFold[p]=true; else delete _catFold[p];
  });
  _catSaveFold();
  _catFillRows();
}
/** 分类树搜索：只刷新行区（保搜索框焦点）。 */
function catQ(v){
  _catQ=(v||"");
  _catFillRows();
}
function showCatAdd(parentId){
  _catAddFor={id:parentId};
  _catDrawPage(_curSupplyCid);
}
function cancelCatAdd(){
  _catAddFor=null;
  _catDrawPage(_curSupplyCid);
}
async function saveCatChild(parentId){
  const inp=$("#cat_in_child");
  if(!inp) return;
  const name=(inp.value||"").trim();
  if(!name){toast("请输入分类名称");return;}
  try{
    // 树形：parentId 为空则建一级（parent_id=null）；否则挂到该父级下（level 由后端推导）
    const body={contract_id:_curSupplyCid,name};
    if(parentId) body.parent_id=parentId;
    await api("/categories",{method:"POST",body:JSON.stringify(body)});
    toast("已添加",true);
    _catAddFor=null;
    if(parentId){ delete _catFold[parentId]; _catSaveFold(); }  // 展开父级让新子分类立即可见
    supSub("categories",_curSupplyCid);
  }catch(e){toast(e.message,false);}
}
async function delCategory(id){
  if(!(await confirmDialog("确认删除该分类？"))) return;
  try{
    await api("/categories/"+id,{method:"DELETE"});
    delete _catFold[id];
    _catSaveFold();
    toast("已删除",true);
    supSub("categories",_curSupplyCid);
  }catch(e){toast(e.message,false);}
}
async function saveTaxRate(id){
  const pct=parseFloat($("#tax_input").value);
  if(isNaN(pct)||pct<0||pct>100){$("#tax_err").textContent="请输入 0~100 之间的税率";return;}
  const rate=pct/100;
  const applyAll=$("#tax_apply_items").checked;
  try{
    // 2026-10-28 并发审计 B4：勾选「同步全部明细」时改走**单端点** —— 后端用一条 UPDATE
    // 改完全部明细 + 一次尾差对账 + 单事务提交。此前是循环逐条 PATCH：N 条明细 = N 次请求，
    // 每条都触发全合同 FOR UPDATE（O(N²)），且中途失败会留下「合同头已改、明细只改一半」。
    // B2：同时带上打开弹窗时的合同版本，别人已改过 => 409。
    const body={tax_rate:rate};
    if(_curSupplyData && _curSupplyData.id===id && _curSupplyData.updated_at) body.expected_updated_at=_curSupplyData.updated_at;
    const saved=await api(`/supply-contracts/${id}${applyAll ? "/tax-rate" : ""}`,
      {method:"PATCH", body:JSON.stringify(body)});
    if(saved && _curSupplyData && _curSupplyData.id===id) _curSupplyData=saved;   // 刷新版本标记
    toast(applyAll ? "已更新合同税率并同步到所有物资明细" : "已更新合同税率", true);
    supplyDetail(id);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){
    $("#tax_err").textContent = (e && e.message) || "保存失败，请重试";
  }
}
async function newSupply(){
  const _d=new Date();
  const today=_d.getFullYear()+"-"+String(_d.getMonth()+1).padStart(2,"0")+"-"+String(_d.getDate()).padStart(2,"0");
  let opts='';
  let list=[];
  let loadErr='';
  try{const cs=await apiAll("/supply-contracts/options/customers");
    list=cs.map(c=>({id:c.id, code:c.code||'', name:c.name||''}));
  }catch(e){ loadErr=(e&&e.message)||"加载失败"; }
  openModal(`<div class="sec-title">新建供货合同</div>
  ${loadErr ? `<div class="err">客户候选加载失败：${esc(loadErr)}</div>` : ""}
  <label>合同外部编号</label><input id="f_external_no" placeholder="选填，如客户/甲方侧合同号">
  <label>客户名称</label><div class="combo"><input id="f_customer_id" class="combo-input" autocomplete="off" ${list.length?"":"disabled"}><div id="f_customer_box" class="combo-list"></div></div>
  <label>签约日期</label>${dateInputHtml({id:"f_sign_date", value:today})}
  <label>状态</label><select id="f_status"><option value="draft">草稿</option><option value="active">执行中</option><option value="completed">已完成</option></select>
  <button class="u-mt14" data-act="ContractSupply.submitSupply" data-write>保存</button><div id="f_err" class="err"></div>`);
  bindEntityCombo("f_customer_id","f_customer_box",list,"输入客户编码或名称搜索…（必选）");
  // 2026-12-28（走查 M-07）：不再默认预选第一个客户（不选直接保存会错落到第一个客户名下）
  if(loadErr){ $("#f_customer_id").placeholder="客户候选加载失败，请重试"; }
  else if(!list.length){ $("#f_customer_id").placeholder="（暂无客户，请先在往来单位中新增客户）"; }
  else { $("#f_customer_id").placeholder="输入客户编码或名称搜索…（必选）"; }
  // 批 2（Q7 选项甲）：合同号预览端点已下线——合同编号由后端在保存时分配（A2 契约：编号不进请求体）。
  // 2026-10-14：弹窗内只读「合同编号」展示栏一并移除（编号不可编辑，无需在新建弹窗占位；保存成功 toast 已显示实际编号）。
}
async function submitSupply(){
  const cid=$("#f_customer_id").getAttribute("data-sel");
  if(!cid){$("#f_err").textContent="请先选择客户名称";return;}
  const _fsd = checkDateField("f_sign_date", { label: "签约日期", errId: "f_err" });
  if(!_fsd.ok) return;
  // ⚠️ body 中**不得**出现 contract_no：编号由服务端分配（后端 schema 已移除该字段，
  //    硬传也会被 Pydantic 静默丢弃，留着只会误导后人以为前端还能控制编号）。
  const body={external_no:$("#f_external_no").value.trim()||null,customer_id:+cid,
    sign_date:_fsd.value,status:$("#f_status").value};
  try{
    const r=await api("/supply-contracts",{method:"POST",body:JSON.stringify(body)});
    toast("已创建 "+((r&&r.contract_no)||""),true);closeModal();listSupply(true); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }
  catch(e){$("#f_err").textContent=e.message;}
}
// ===== 走查 M-12：供货下单「多来源分配」状态（库存销售多仓 / 采购多合同逐条数量） =====
let _shipStockOpts = [];    // 库存销售可选我方源仓：{warehouse_id, warehouse_code, warehouse_name, qty, unit}
let _shipPurchOpts = [];    // 采购合同候选：PurchaseCandidateItem
let _shipStockRows = [];    // [{warehouse_id, qty}]
let _shipPurchRows = [];    // [{purchase_item_id, qty}]
let _shipStockOptsErr = "";
let _shipPurchOptsErr = "";
function _shipResetSrcRows(){
  _shipStockOpts = []; _shipPurchOpts = [];
  _shipStockOptsErr = ""; _shipPurchOptsErr = "";
  _shipStockRows = [{ warehouse_id: 0, qty: "" }];
  _shipPurchRows = [{ purchase_item_id: 0, qty: "" }];
}

window.__shipBom = { mid: 0, children: [] };
/** v7 P1b：BOM 组件换算已下线（联动采购只允许同物料）——保留函数签名供调用方/导出使用。 */
function applyModeBox(){ const box=$("#s_mode_box"); if(box) box.classList.add("u-dn"); }
async function syncBomMode(){ window.__shipBom={mid:0, children:[]}; applyModeBox(); updateComponentPreview(); }

async function newShipment(id, kind){
  const isArrive = kind === "arrive";
  // 当前日期（本地时区），用于「日期」输入框默认值为今天
  const _d = new Date();
  const today = _d.getFullYear() + "-" + String(_d.getMonth()+1).padStart(2,"0") + "-" + String(_d.getDate()).padStart(2,"0");
  const c=await api("/supply-contracts/"+id);
  // material 为物资库 id，用于「对应采购合同」下拉按同物资筛选采购明细（缺它则无法筛选）
  let list=(c.items||[]).map(i=>({id:i.id, code:i.material_code||'', name:i.name, spec:i.spec||'', planned:i.planned_qty||0, delivered:i.delivered_qty||0, arrived:Number(i.arrived_qty||0), material:i.material_id, ...Object.fromEntries(CATE_FIELDS.map(f=>[f, cateNorm(i[f])])), unorder: Math.round((Number(i.planned_qty||0)-Number(i.delivered_qty||0))*10000)/10000, unarrive: Math.round((Number(i.delivered_qty||0)-Number(i.arrived_qty||0))*10000)/10000}));
  // 到货跟踪：物资候选项 = 下单表中未到货数量 > 0 的明细（已全部到账的不出现在下拉里）。
  // 供货到货强制关联下单项号（后端 create_shipment 校验 parent_shipment_id 必填且逐单防超收）⇒
  // 明细级 delivered-arrived 恒等于「Σ 该明细各下单剩余」，与「对应下单项号」下拉同口径。
  // 下单跟踪（kind=order）不受影响：仍列全量明细，按「未下单」量展示。
  if(isArrive) list=list.filter(i=>i.unarrive>1e-9);
  if(!isArrive) window.__shipCtx={cid:id, list};
  openModal(`<div class="sec-title">${isArrive?"到货跟踪":"下单跟踪"}</div>
  <label for="s_item_id">物资（按物资编码选择）</label><div class="combo"><input id="s_item_id" class="combo-input" autocomplete="off" ${list.length?"":"disabled"}><div id="s_item_box" class="combo-list"></div></div>
  ${isArrive?`<label for="s_order_no">对应下单单号（必选）</label><select id="s_order_no" disabled><option>请先选择物资</option></select>
  <div class="muted u-sub-note">若该物资是套装成品（已在物资档案维护「套装组成」），到货只确认到货事实，库存记在组件上。</div>
  <div id="s_remain_warn" class="err u-dn"></div>
  <label for="s_qty">到货数量</label><input id="s_qty" type="number" step="0.01" data-act="ContractSupply.onShipQtyInput" data-ev="input">`:`<label for="s_qty">下单数量</label><input id="s_qty" type="number" step="0.01" data-act="ContractSupply.onShipQtyInput" data-ev="input">
  <input id="s_remain_order" type="hidden">
  <div id="s_item_remain_hint" class="muted u-sub-note u-mt4var" ></div>
  <div id="s_remain_order_warn" class="err u-dn"></div>
  <div id="s_comp_preview" class="muted u-sub-note u-dn"></div>
  <label for="s_fulfillment">履约方式</label><select id="s_fulfillment" data-act="ContractSupply.onFulfillmentChange" data-ev="change"><option value="purchase">采购同物料（联动采购下单）</option><option value="pending">待定（先承诺，后定履约）</option><option value="stock">库存销售（从现有库存出）</option></select>
  <div id="s_pending_hint" class="muted u-sub-note u-dn">待定：先承诺、后定履约方式，暂不选择采购合同或库存源仓。</div>
  <div id="s_purchase_src_box">
    <div class="field-label">对应采购合同（同物料，可多个；每个输入采购数量）</div>
    <div id="s_pitem_list" class="pitem-list u-col-gap"><div class="muted u-sub-note">— 请先选择物资 —</div></div>
    <div id="s_pitem_total" class="muted u-sub-note u-dn"></div>
    <div id="s_pitem_hint" class="muted u-sub-note u-mt4var" ></div>
    <div id="s_pitem_warn" class="err u-dn"></div>
  </div>
  <div id="s_stock_src_box" class="u-dn">
    <div class="field-label">我方源仓（库存销售，可多个仓库；每个输入出库数量）</div>
    <div id="s_stock_src_list" class="u-col-gap"><div class="muted u-sub-note">— 请先选择物资 —</div></div>
    <div id="s_stock_src_total" class="muted u-sub-note u-dn"></div>
    <div id="s_stock_src_warn" class="err u-dn"></div>
  </div>`}
  <label for="s_date">日期</label>${dateInputHtml({id:"s_date", value:today})}
  ${isArrive?"":`<label for="s_expected">预计到货日期</label>${dateInputHtml({id:"s_expected"})}`}
  ${isArrive?"":`<label for="s_wh">目的仓（必选）</label><select id="s_wh"><option value="">加载中…</option></select>
  <div class="muted u-sub-note">目的仓我方 = 到货后移交；目的仓客户 = 直供，不经过我方仓</div>`}
  <label for="s_receiver">${isArrive?"到货方":"收货方"}</label><input id="s_receiver">
  ${isArrive?`<label for="s_serials">设备序列号（选填，每台一行，数量须与到货数量一致）</label><textarea id="s_serials" rows="4" data-act="ContractSupply.validateArriveSerials" data-write data-ev="input" placeholder="每台到货设备一行，例如：&#10;SN-001&#10;SN-002"></textarea><div id="s_serial_dup"></div>`:""}
  ${isArrive?`<label for="s_files">附件（图片 / PDF，可多选）</label>
  <input type="file" id="s_files" multiple accept="image/*,.pdf" data-act="Attach.onShipFilesSelected" data-ev="change" data-args="[&quot;$el&quot;]">
  <div id="s_attach_zone" class="mv6h"></div>`:""}
  <button id="s_submit" class="u-mt14" data-act="ContractSupply.submitShipment" data-write data-args="${escA(JSON.stringify([(id), (kind||'order')]))}">保存</button><div id="s_err" class="err"></div>`);
  if(isArrive) window.__shipPendingAdd=[];
  if(!isArrive){
    _shipResetSrcRows();
    const cid = (await api("/supply-contracts/"+id)).customer_id || null;
    // 目的仓候选取决于履约方式：库存销售只能交客户仓（货从源仓直接交付客户），
    // 采购供货可选我方仓（到货后移交）或客户仓（直供）。cid 供联动时重载用。
    $("#s_wh").dataset.cid = cid || "";
    const _wl = await whList('purchase', cid);
    $("#s_wh").innerHTML = whOptionsHtml(_wl, whDefaultId(_wl));
    await applyFulfillmentUI();   // 初态按默认「采购供货」把无关字段置灰
  }
  bindEntityCombo("s_item_id","s_item_box",list,"输入物资编码或名称搜索…", async (mid)=>{
    if(isArrive){ await loadSupplyOrders(id, mid); }
    else {
      setOrderRemain(list, mid);
      await syncBomMode((list.find(x=>x.id==mid)||{}).material);
      await Promise.all([loadPurchaseCandidates(mid, list, id), loadStockSourceOptions(mid, id)]);
      updatePurchaseSummary(); updateStockSummary();
    }
  }, (m)=>`${esc(m.code||'')} | ${esc(m.name||'')}${m.spec?(' | '+esc(m.spec)):''} | ${isArrive?'未到货':'未下单'} ${fmt((isArrive? m.unarrive : m.unorder)||0)}`);
  if(list.length){ const f=list[0]; const el=$("#s_item_id"); el.value=`${f.code} | ${f.name}${f.spec?(' | '+f.spec):''} | ${isArrive?'未到货':'未下单'} ${fmt((isArrive? f.unarrive : f.unorder)||0)}`; el.setAttribute("data-sel", f.id);
    if(isArrive) await loadSupplyOrders(id, f.id); else {
      setOrderRemain(list, f.id); await syncBomMode(f.material);
      await Promise.all([loadPurchaseCandidates(f.id, list, id), loadStockSourceOptions(f.id, id)]);
      updatePurchaseSummary(); updateStockSummary();
    } }
  else { $("#s_item_id").placeholder = (isArrive && (c.items||[]).length) ? "（没有未到货的物资，可能已全部到账）" : "（该合同暂无物资明细）"; }
  // hover 显示候选物资的各级分类浮动框：委托到列表容器（innerHTML 重建不失效），
  // 指针默认显示在右下，越界自动翻转；选中（mousedown）即隐藏。
  const hoverBox=$("#s_item_box");
  if(hoverBox){
    hoverBox.addEventListener("mouseover",e=>{
      const t=e.target; if(!(t instanceof Element)) return;
      const it=t.closest(".combo-item");
      if(!it){ Matching.hideCateHover(); return; }
      const m=list.find(x=>x.id===+it.getAttribute("data-id"));
      if(m) Matching.showCateHover(m,e); else Matching.hideCateHover();
    });
    hoverBox.addEventListener("mouseout",e=>{
      // mouseout 的 target 是「移出的元素」（可能正是 .combo-item），
      // 须判断 relatedTarget（新进入元素）是否仍落在候选区内。
      const rt=e.relatedTarget;
      if(!(rt instanceof Element) || !rt.closest(".combo-item")) Matching.hideCateHover();
    });
    hoverBox.addEventListener("mousedown",Matching.hideCateHover,true);
  }
  const sel=$("#s_order_no"); if(sel) sel.addEventListener("change", onArriveOrderChange);
  // 兜底：弹窗挂载完成后按当前 BOM/模式再刷一次（异步初始化可能早于 DOM）
  applyModeBox();
  updateComponentPreview();
  // 批 2（Q7 选项甲）：单号输入框取消显示、预览端点下线——单号由后端在保存时分配，
  // 保存成功 toast 显示实际单号。
}
// 拉取某物资的下单单号选项，填充到货弹窗的「对应下单单号」下拉（仅选项，不可新增）
// ⚠️ option.value 是**下单行 id**（提交用的 `parent_shipment_id`），单号放在 data-no ——
//    2026-11-09 起后端只认 id，按单号反查的兼容分支已删除。
// ⚠️ v6：本弹窗只服务「纯供货（无联动采购）」的人工到货录入；已联动采购的供货下单
//    其到货由采购到货自动反推生成，后端 create_shipment 会 400 并提示去采购合同页录到货。
async function loadSupplyOrders(cid, itemId){
  const sel=$("#s_order_no"); if(!sel) return;
  try{
    // 2026-12-29（第二轮复核遗留）：下单候选改 apiAll 翻页拉全 —— 原固定 limit=500
    //   会在同物资下单超 500 条时静默缺项（与 M-17⑤/M-18③ 同方案）。
    const orders=await apiAll(`/supply-contracts/${cid}/orders?item_id=${itemId}`);
    // v6：已联动采购的下单不进入人工到货下拉 —— 它们由采购到货自动反推，
    // 后端也会 400。这里过滤是「不给入口」，不是靠后端兜底。
    // 同时剔除「剩余 0」的纯供货单，避免选了之后填任何数量都被 guard 拒绝。
    const all=(orders||[]);
    // 2026-12-28（走查 H-08）：只放行「纯供货」（履约方式为空的历史行）；pending/stock 履约方式
    // 的单后端 _shipment_validate_base 一律 400，此前只滤 linked_purchase，下拉里选中必失败。
    const pure=all.filter(o=>!o.linked_purchase && !o.fulfillment_plan && Number(o.remaining)>1e-9);
    if(pure.length){
      sel.disabled=false;
      sel.innerHTML='<option value="">— 请选择对应下单单号（仅纯供货） —</option>'+
        pure.map(o=>`<option value="${esc(o.id)}" data-no="${esc(o.shipment_no)}" data-rem="${o.remaining}">${esc(o.shipment_no)}（下单 ${o.qty} / 剩余 ${o.remaining}）</option>`).join("");
    }else if(all.some(o=>!o.linked_purchase)){
      sel.disabled=true;
      sel.innerHTML='<option value="">该物资没有可录入「纯供货到货」的下单（均已到货，或为待定/库存销售履约）</option>';
    }else if(all.length){
      sel.disabled=true;
      sel.innerHTML='<option value="">该物资的下单均已联动采购 —— 到货由采购到货自动生成，请到采购合同页录入</option>';
    }else{
      sel.disabled=false;
      sel.innerHTML='<option value="">该物资暂无下单单号</option>';
    }
  }catch(e){ sel.innerHTML='<option>加载失败</option>'; }
  onArriveOrderChange();
}
// 切换下单单号后刷新超限软提示（剩余量直接取所选选项 data-rem，不再有独立只读框——
// 与选项文本「（下单 X / 剩余 Y）」重复的展示字段已于 2026-09-06 移除，同下单模式先例）
function onArriveOrderChange(){
  checkArriveQty();
}
// 当输入到货数量超过所选下单单号剩余未到货数量时给出提示（不阻断保存；硬拦截在后端）
function checkArriveQty(){
  const sel=$("#s_order_no"), warn=$("#s_remain_warn"), qEl=$("#s_qty");
  if(!sel||!warn||!qEl) return;
  const opt=sel.selectedOptions&&sel.selectedOptions[0];
  const rem=(opt&&opt.value)?parseFloat(opt.getAttribute("data-rem")):NaN;
  const q=parseFloat(qEl.value);
  if(!isNaN(rem)&&!isNaN(q)&&q>rem){ warn.style.display="block"; warn.textContent=`本次到货数量(${q})已超过该单号剩余未到货数量(${rem})`; }
  else { warn.style.display="none"; warn.textContent=""; }
}
// 设置「未下单数量」（下单模式）：合同计划数量 - 已下单数量。
// 该值不再用独立只读输入框作主显示（已改为隐藏域 s_remain_order，仅供 checkOrderQty / submitShipment
// 做数量超限硬拦截），而是参考「对应采购合同」下拉的呈现方式，直接显示在所选物资下方的提示行。
function setOrderRemain(list, mid){
  const el=$("#s_remain_order"); if(!el) return;
  const it=list.find(x=>x.id==mid);
  const rem = it ? Math.round((Number(it.planned||0) - Number(it.delivered||0))*10000)/10000 : 0;
  el.value = rem;
  const hint=$("#s_item_remain_hint");
  if(hint) hint.textContent = it ? `所选物资：${it.code} | ${it.name}${it.spec?(' | '+it.spec):''} | 未下单 ${fmt(rem)}` : "";
  checkOrderQty();
}
// 下单数量超过「未下单数量」时给出提示（提交时会硬性拦截）
function checkOrderQty(){
  const remEl=$("#s_remain_order"), warn=$("#s_remain_order_warn"), qEl=$("#s_qty");
  if(!remEl||!warn||!qEl) return;
  const rem=parseFloat(remEl.value), q=parseFloat(qEl.value);
  if(!isNaN(rem)&&!isNaN(q)&&q>rem){ warn.style.display="block"; warn.textContent=`本次下单数量(${q})已超过该物资未下单数量(${rem})`; }
  else { warn.style.display="none"; warn.textContent=""; }
}
// 加载「对应采购合同」下拉：按当前所选供货物资的 material_id 实时拉取候选采购明细。
// 注意：每次打开弹窗 / 每次切换物资都重新拉取，**不做缓存** ——
// 下单会改变 ordered_qty，缓存必然导致「未下单量」显示陈旧、误导用户。
// contractId = 当前供货合同 id：服务端据此做「上下文收敛」校验（该物资必须在本合同明细内），
// 属必传参数（后端开关 SSR_CAND_SCOPE=1 时不传会 400）。调用方在 newShipment(id,...) 内，手里就有它。
async function loadPurchaseCandidates(supplyItemId, list, contractId){
  _shipPurchOpts = []; _shipPurchOptsErr = "";
  _shipPurchRows = [{ purchase_item_id: 0, qty: "" }];
  const box=$("#s_pitem_list"); if(!box) return;
  const it=(list||[]).find(x=>x.id==supplyItemId);
  const mat=it?it.material:null;
  if(!mat){ _shipPurchOptsErr="— 该物资未关联物资库（仅供货下单）—"; renderPurchaseRows(); return; }
  box.innerHTML='<div class="muted u-sub-note">— 加载中… —</div>';
  try{
    const arr=await apiAll(`/purchase-contracts/candidate-items?material_id=${mat}&supply_contract_id=${contractId}`);
    _shipPurchOpts=(arr||[]);
  }catch(e){ _shipPurchOptsErr="— 加载失败（仅供货下单）—"; }
  renderPurchaseRows();
}
/** 采购合同候选项文本（与下单物资选择同风格：编码/名称/规格/未下单数量，前拼合同号）。 */
function _pcLabel(x){
  // 2026-12-29：同物料可能对应多张不同单价的采购合同 —— 候选中一并展示含税单价，便于选择
  const _pt = (x.unit_price_with_tax != null && !isNaN(Number(x.unit_price_with_tax)))
    ? ` | 含税单价 ${fmtMoney(x.unit_price_with_tax)}` : "";
  return `${x.contract_no||''} | ${x.material_code||''} | ${x.name||''}${x.spec?(' | '+x.spec):''} | 未下单 ${fmt(x.remaining_qty)}${_pt}`;
}
function _syncPurchRowsFromDom(){
  const box=$("#s_pitem_list"); if(!box) return;
  box.querySelectorAll("[data-prow]").forEach(row=>{
    const i=Number(row.getAttribute("data-prow"));
    if(!_shipPurchRows[i]) return;
    const sel=row.querySelector("select"), inp=row.querySelector('input[type="number"]');
    _shipPurchRows[i].purchase_item_id = sel ? (Number(sel.value)||0) : 0;
    _shipPurchRows[i].qty = inp ? inp.value : "";
  });
}
function renderPurchaseRows(){
  const box=$("#s_pitem_list"); if(!box) return;
  if(!_shipPurchRows.length) _shipPurchRows=[{ purchase_item_id: 0, qty: "" }];
  const used=new Set(_shipPurchRows.map(r=>Number(r.purchase_item_id)||0).filter(Boolean));
  box.innerHTML=_shipPurchRows.map((r,i)=>{
    const cur=Number(r.purchase_item_id)||0;
    const opts=_shipPurchOpts.map(x=>{
      const pid=Number(x.purchase_item_id);
      return `<option value="${pid}"${pid===cur?" selected":""}${(used.has(pid)&&pid!==cur)?" disabled":""}>${esc(_pcLabel(x))}</option>`;
    }).join("");
    const opt=_shipPurchOpts.find(x=>Number(x.purchase_item_id)===cur);
    const ph=opt?`采购数量（≤${fmt(opt.remaining_qty)}）`:"采购数量";
    return `<div class="d-flex u-g8 u-aic u-mb4" data-prow="${i}">`+
      `<select class="u-w320" data-act="ContractSupply.onPurchRowSelect" data-ev="change" data-args="[&quot;$el&quot;]">`+
      `<option value="">— 请选择采购合同 —</option>${opts}</select>`+
      `<input type="number" class="u-w120" data-role="qty" min="0" step="0.0001" placeholder="${escA(ph)}" value="${escA(String(r.qty==null?"":r.qty))}" data-act="ContractSupply.onPurchRowQty" data-ev="input" data-args="[&quot;$el&quot;]">`+
      `<button type="button" class="ghost sm" data-act="ContractSupply.addPurchRow" data-args="[&quot;$el&quot;]" title="增加一个采购合同">＋</button>`+
      `<button type="button" class="ghost sm" data-act="ContractSupply.delPurchRow" data-args="[&quot;$el&quot;]" title="移除该采购合同">－</button>`+
      `</div>`;
  }).join("");
  updatePurchaseSummary();
}
function _pRowIdx(el){ const row=el&&el.closest?el.closest("[data-prow]"):null; return row?Number(row.getAttribute("data-prow")):-1; }
function onPurchRowSelect(el){
  _syncPurchRowsFromDom();
  const i=_pRowIdx(el);
  if(_shipPurchRows[i]){
    _shipPurchRows[i].purchase_item_id=Number(el.value)||0;
    _shipPurchRows[i].qty=_shipPurchRows[i].qty==null?"":_shipPurchRows[i].qty;
  }
  renderPurchaseRows();
}
function onPurchRowQty(el){ _syncPurchRowsFromDom(); updatePurchaseSummary(); }
function addPurchRow(el){ _syncPurchRowsFromDom(); const i=_pRowIdx(el); const at=i>=0?i+1:_shipPurchRows.length; _shipPurchRows.splice(at,0,{ purchase_item_id: 0, qty: "" }); renderPurchaseRows(); }
function delPurchRow(el){
  _syncPurchRowsFromDom(); const i=_pRowIdx(el); if(i<0) return;
  if(_shipPurchRows.length<=1) _shipPurchRows=[{ purchase_item_id: 0, qty: "" }];
  else _shipPurchRows.splice(i,1);
  renderPurchaseRows();
}
function _pickedPurchRows(){
  return _shipPurchRows.map((r,i)=>{
    const pid=Number(r.purchase_item_id)||0;
    return { i, pid, q: parseFloat(r.qty), opt: pid ? _shipPurchOpts.find(x=>Number(x.purchase_item_id)===pid) : null };
  });
}
function updatePurchaseSummary(){
  const hint=$("#s_pitem_hint"), totalEl=$("#s_pitem_total"), warn=$("#s_pitem_warn");
  const qv=parseFloat(($("#s_qty")||{}).value);
  const rows=_pickedPurchRows().filter(x=>x.pid);
  const msgs=[]; let sum=0;
  rows.forEach(x=>{
    if(!x.opt) msgs.push(`第 ${x.i+1} 行采购合同不在可选范围`);
    if(!(x.q>0)) msgs.push(`第 ${x.i+1} 行请填写采购数量`);
    else {
      sum+=x.q;
      if(x.opt && x.q>Number(x.opt.remaining_qty)+1e-9){
        msgs.push(`采购合同「${x.opt.contract_no}」未下单数量 ${fmt(x.opt.remaining_qty)}，第 ${x.i+1} 行采购数量 ${fmt(x.q)} 超出该合同未下单数量`);
      }
    }
  });
  if(rows.length && qv>0 && Math.abs(sum-qv)>1e-6){
    msgs.push(`各采购合同下单数量合计 ${fmt(sum)} 与本次下单数量 ${fmt(qv)} 不一致`);
  }
  if(totalEl){
    if(rows.length){ totalEl.classList.remove("u-dn"); totalEl.textContent=`已选 ${rows.length} 个采购合同 · 下单数量合计 ${fmt(sum)}`; }
    else { totalEl.classList.add("u-dn"); totalEl.textContent=""; }
  }
  if(hint){
    const noCand = !_shipPurchOpts.length
      ? (_shipPurchOptsErr || "当前没有满足条件的采购合同（需同物料且该合同未下单数量大于 0）")
      : "";
    hint.textContent = rows.length
      ? `各采购合同下单数量合计须等于本次下单数量（${isNaN(qv)?"未填":fmt(qv)}）`
      : (noCand ? `${noCand}；保存将按「待定」处理（会二次确认）` : "未选择采购合同时保存按「待定」处理（会二次确认）");
  }
  if(warn){ if(msgs.length){ warn.style.display="block"; warn.textContent=msgs.join("；"); } else { warn.style.display="none"; warn.textContent=""; } }
}
async function loadStockSourceOptions(supplyItemId, contractId){
  _shipStockOpts=[]; _shipStockOptsErr="";
  _shipStockRows=[{ warehouse_id: 0, qty: "" }];
  const box=$("#s_stock_src_list"); if(!box) return;
  box.innerHTML='<div class="muted u-sub-note">— 加载中… —</div>';
  try{
    const arr=await api(`/supply-contracts/${contractId}/stock-source-options?item_id=${supplyItemId}`);
    _shipStockOpts=(arr||[]);
  }catch(e){ _shipStockOptsErr=(e&&e.message)||"加载失败"; }
  renderStockSourceRows();
}
/** 我方源仓候选项文本：仓库编码 | 仓库名 | 现有数量（拼接方法同下单物资选择）。 */
function _stockLabel(w){
  return `${w.warehouse_code||''} | ${w.warehouse_name||''} | 现有 ${fmt(w.qty)}${w.unit?(' '+w.unit):''}`;
}
function _syncStockRowsFromDom(){
  const box=$("#s_stock_src_list"); if(!box) return;
  box.querySelectorAll("[data-srow]").forEach(row=>{
    const i=Number(row.getAttribute("data-srow"));
    if(!_shipStockRows[i]) return;
    const sel=row.querySelector("select"), inp=row.querySelector('input[type="number"]');
    _shipStockRows[i].warehouse_id = sel ? (Number(sel.value)||0) : 0;
    _shipStockRows[i].qty = inp ? inp.value : "";
  });
}
function renderStockSourceRows(){
  const box=$("#s_stock_src_list"); if(!box) return;
  if(!_shipStockRows.length) _shipStockRows=[{ warehouse_id: 0, qty: "" }];
  const used=new Set(_shipStockRows.map(r=>Number(r.warehouse_id)||0).filter(Boolean));
  box.innerHTML=_shipStockRows.map((r,i)=>{
    const cur=Number(r.warehouse_id)||0;
    const opts=_shipStockOpts.map(w=>{
      const wid=Number(w.warehouse_id);
      return `<option value="${wid}"${wid===cur?" selected":""}${(used.has(wid)&&wid!==cur)?" disabled":""}>${esc(_stockLabel(w))}</option>`;
    }).join("");
    const w=_shipStockOpts.find(x=>Number(x.warehouse_id)===cur);
    const ph=w?`出库数量（≤${fmt(w.qty)}）`:"出库数量";
    return `<div class="d-flex u-g8 u-aic u-mb4" data-srow="${i}">`+
      `<select class="u-w320" data-act="ContractSupply.onStockRowSelect" data-ev="change" data-args="[&quot;$el&quot;]">`+
      `<option value="">${_shipStockOpts.length ? "— 请选择我方源仓 —" : "— 无可选我方源仓 —"}</option>${opts}</select>`+
      `<input type="number" class="u-w120" data-role="qty" min="0" step="0.0001" placeholder="${escA(ph)}" value="${escA(String(r.qty==null?"":r.qty))}" data-act="ContractSupply.onStockRowQty" data-ev="input" data-args="[&quot;$el&quot;]">`+
      `<button type="button" class="ghost sm" data-act="ContractSupply.addStockSrcRow" data-args="[&quot;$el&quot;]" title="增加一个源仓">＋</button>`+
      `<button type="button" class="ghost sm" data-act="ContractSupply.delStockSrcRow" data-args="[&quot;$el&quot;]" title="移除该源仓">－</button>`+
      `</div>`;
  }).join("");
  updateStockSummary();
}
function _sRowIdx(el){ const row=el&&el.closest?el.closest("[data-srow]"):null; return row?Number(row.getAttribute("data-srow")):-1; }
function onStockRowSelect(el){
  _syncStockRowsFromDom();
  const i=_sRowIdx(el);
  if(_shipStockRows[i]){
    _shipStockRows[i].warehouse_id=Number(el.value)||0;
    _shipStockRows[i].qty=_shipStockRows[i].qty==null?"":_shipStockRows[i].qty;
  }
  renderStockSourceRows();
}
function onStockRowQty(el){ _syncStockRowsFromDom(); updateStockSummary(); }
function addStockSrcRow(el){ _syncStockRowsFromDom(); const i=_sRowIdx(el); const at=i>=0?i+1:_shipStockRows.length; _shipStockRows.splice(at,0,{ warehouse_id: 0, qty: "" }); renderStockSourceRows(); }
function delStockSrcRow(el){
  _syncStockRowsFromDom(); const i=_sRowIdx(el); if(i<0) return;
  if(_shipStockRows.length<=1) _shipStockRows=[{ warehouse_id: 0, qty: "" }];
  else _shipStockRows.splice(i,1);
  renderStockSourceRows();
}
function updateStockSummary(){
  const totalEl=$("#s_stock_src_total"), warn=$("#s_stock_src_warn");
  const qv=parseFloat(($("#s_qty")||{}).value);
  const picked=_shipStockRows.filter(r=>Number(r.warehouse_id));
  const msgs=[]; let sum=0;
  _shipStockRows.forEach((r,i)=>{
    const wid=Number(r.warehouse_id)||0; const q=parseFloat(r.qty);
    const w=wid ? _shipStockOpts.find(x=>Number(x.warehouse_id)===wid) : null;
    if(wid && !w) msgs.push(`第 ${i+1} 行源仓不在可选范围`);
    if(wid && !(q>0)) msgs.push(`第 ${i+1} 行请填写出库数量`);
    if(wid && w && q>0){
      sum+=q;
      if(q>Number(w.qty)+1e-9){
        msgs.push(`仓库「${w.warehouse_name}」现有 ${fmt(w.qty)}，第 ${i+1} 行出库数量 ${fmt(q)} 超出该仓现有数量`);
      }
    }
  });
  if(picked.length && qv>0 && Math.abs(sum-qv)>1e-6){
    msgs.push(`各仓库出库数量合计 ${fmt(sum)} 与本次下单数量 ${fmt(qv)} 不一致`);
  }
  if(!_shipStockOpts.length){
    msgs.unshift(_shipStockOptsErr
      ? `我方源仓候选加载失败：${_shipStockOptsErr}`
      : "没有可选的我方源仓：需为启用中的自有非虚拟仓，且该物资在该仓现有可用量大于 0（请先入库或检查仓库）");
  }
  if(totalEl){
    if(picked.length){ totalEl.classList.remove("u-dn"); totalEl.textContent=`已选 ${picked.length} 个仓库 · 出库数量合计 ${fmt(sum)}`; }
    else { totalEl.classList.add("u-dn"); totalEl.textContent=""; }
  }
  if(warn){ if(msgs.length){ warn.style.display="block"; warn.textContent=msgs.join("；"); } else { warn.style.display="none"; warn.textContent=""; } }
}
// 兼容旧导出名：统一刷新两套来源的即时校验（BOM 换算已下线，恒无派生行）
function updateComponentPreview(){ updatePurchaseSummary(); updateStockSummary(); }
function onPItemToggle(){ updatePurchaseSummary(); }
function checkPurchaseQty(){ updatePurchaseSummary(); }
function selectedPItems(){ return _shipPurchRows.filter(r=>Number(r.purchase_item_id)).map(r=>({id:Number(r.purchase_item_id), qty:parseFloat(r.qty)})); }
function onModeChange(){ updateComponentPreview(); }
function onShipQtyInput(){ checkArriveQty(); checkOrderQty(); updatePurchaseSummary(); updateStockSummary(); }
/* 履约方式 → 字段可用性。
   - 采购同物料：显示「对应采购合同」多行（选合同 + 填采购数量，合计=下单数量）；
   - 待定：仅提示，不显示来源选择；
   - 库存销售：显示「我方源仓」多行（选自有仓 + 填出库数量，合计=下单数量），
     目的仓只能是该客户的仓，预计到货日期置灰。 */
async function applyFulfillmentUI(){
  const sel=document.getElementById("s_fulfillment"); if(!sel) return;
  const mode=sel.value; const stock=mode==="stock";
  const wh=document.getElementById("s_wh");
  if(wh){
    const cid=wh.dataset.cid||null;
    if(stock){
      const all = await whList('customer', cid, true);
      const active = all.filter(w=>w.is_active!==false);
      if(!active.length){
        const off = all.filter(w=>w.is_active===false);
        wh.innerHTML = off.length
          ? `<option value="">— 该客户的仓已停用（${off.map(w=>esc(w.name)).join('、')}），请到「仓库管理」启用 —</option>`
          : '<option value="">— 该客户还没有仓库，保存时自动创建虚拟仓 —</option>';
      }else{
        const keep=wh.value;
        wh.innerHTML=whOptionsHtml(active, active.some(w=>String(w.id)===String(keep))?keep:whDefaultId(active));
      }
    }else{
      const list=await whList('purchase', cid);
      const keep=wh.value;
      wh.innerHTML=whOptionsHtml(list, list.some(w=>String(w.id)===String(keep))?keep:whDefaultId(list));
    }
  }
  const pbox=document.getElementById("s_purchase_src_box");
  const sbox=document.getElementById("s_stock_src_box");
  const phint=document.getElementById("s_pending_hint");
  if(pbox) pbox.classList.toggle("u-dn", mode!=="purchase");
  if(sbox) sbox.classList.toggle("u-dn", !stock);
  if(phint) phint.classList.toggle("u-dn", mode!=="pending");
  if(stock) renderStockSourceRows(); else if(mode==="purchase") renderPurchaseRows();
  updatePurchaseSummary(); updateStockSummary();
  const exp=document.getElementById("s_expected");
  if(exp){ exp.disabled=stock; if(stock) exp.value=""; }
  applyModeBox();
}
function onFulfillmentChange(){ applyFulfillmentUI(); }
/** WP13-B：供货下单/到货 + 附件原子提交（multipart：payload JSON + files[]）。 */
async function _postShipmentWithFiles(cid, body, files){
  const A = global.A || {};
  const headers = {};
  if(A.token) headers["Authorization"] = "Bearer " + A.token;
  const fd = new FormData();
  fd.append("payload", JSON.stringify(body));
  for(const f of files) fd.append("files", f, f.name || "file");
  // F2-09：与 apiFile 同口径挂 360s 超时（半开网络不再让 Promise 永久挂起）；超时给可读中文
  let r;
  try {
    r = await fetch(A.base + `/supply-contracts/${cid}/shipments/with-files`, {
      method: "POST", headers, body: fd, signal: AbortSignal.timeout(360000) });
  } catch (e) {
    if (e && (e.name === "TimeoutError" || e.name === "AbortError")) {
      const te = new Error("上传超时（附件较大或网络较慢），请重试"); te.timeout = true; throw te;
    }
    throw e;
  }
  if(r.status === 401){ if(global.toast) global.toast("登录已失效，请重新登录"); if(global.logout) global.logout(); throw new Error("401"); }
  let data = null;
  try{ data = await r.json(); }catch(e){}
  if(!r.ok){
    const d = data && data.detail;
    const msg = (typeof d === "string") ? d : (d ? JSON.stringify(d) : ("HTTP " + r.status));
    const err = new Error(msg); err.status = r.status; err.raw = data; throw err;
  }
  return data;
}

/** 供货到货同步采购附件（非阻断辅助步骤；失败返回可读原因，由调用方显式提示）。 */
async function _syncShipmentPurchaseAttachments(cid, sid){
  try{
    await api(`/supply-contracts/${cid}/shipments/${sid}/sync-purchase-attachments`, { method: "POST" });
    return "";
  }catch(e){ return (e && e.message) || "同步失败"; }
}

async function submitShipment(id, kind){
  const isArrive = kind === "arrive";
  const setErr = (m)=>{ const e=document.getElementById("s_err"); if(e) e.textContent=m; };
  if(isArrive){
    const orderNoEl=document.getElementById("s_order_no");
    if(!orderNoEl || !orderNoEl.value){ setErr("请选择对应的下单单号（必选）"); return; }
  }
  const qv = parseFloat($("#s_qty").value);
  if (!(qv > 0)) { setErr("数量必须大于 0"); return; }
  let fulfill = "purchase";
  let fplan = "pending";
  let purchRows = [];
  let stockRows = [];
  if(!isArrive){
    fplan = ($("#s_fulfillment")&&$("#s_fulfillment").value)||"purchase";
    const remEl=$("#s_remain_order");
    const rem=remEl?parseFloat(remEl.value):NaN;
    if(!isNaN(rem)&&qv>rem+1e-9){ setErr(`本次下单数量(${qv})已超过该物资未下单数量(${rem})，无法下单`); return; }
    if(fplan === "stock"){
      _syncStockRowsFromDom();
      for(let i=0;i<_shipStockRows.length;i++){
        const r=_shipStockRows[i]; const wid=Number(r.warehouse_id)||0; const q=parseFloat(r.qty);
        if(!wid && !(q>0)) continue;
        if(!wid){ setErr(`第 ${i+1} 行请选择我方源仓`); return; }
        if(!(q>0)){ setErr(`第 ${i+1} 行请填写出库数量（大于 0）`); return; }
        const w=_shipStockOpts.find(x=>Number(x.warehouse_id)===wid);
        if(!w){ setErr(`第 ${i+1} 行源仓不在可选范围，请重新选择`); return; }
        if(q>Number(w.qty)+1e-9){ setErr(`仓库「${w.warehouse_name}」现有可用数量 ${fmt(w.qty)}，第 ${i+1} 行出库数量 ${fmt(q)} 超出该仓现有数量`); return; }
        if(stockRows.some(x=>x.warehouse_id===wid)){ setErr(`同一仓库不能重复选择（第 ${i+1} 行）`); return; }
        stockRows.push({ warehouse_id: wid, qty: q });
      }
      if(!stockRows.length){ setErr("库存销售必须至少选择一个我方源仓并填写出库数量"); return; }
      const sum=stockRows.reduce((a,x)=>a+x.qty,0);
      if(Math.abs(sum-qv)>1e-6){ setErr(`各仓库出库数量合计 ${fmt(sum)} 与本次下单数量 ${fmt(qv)} 不一致，请调整各仓库出库数量`); return; }
    } else if(fplan === "purchase"){
      _syncPurchRowsFromDom();
      for(let i=0;i<_shipPurchRows.length;i++){
        const r=_shipPurchRows[i]; const pid=Number(r.purchase_item_id)||0; const q=parseFloat(r.qty);
        if(!pid && !(q>0)) continue;
        if(!pid){ setErr(`第 ${i+1} 行请选择采购合同`); return; }
        if(!(q>0)){ setErr(`第 ${i+1} 行请填写采购数量（大于 0）`); return; }
        const opt=_shipPurchOpts.find(x=>Number(x.purchase_item_id)===pid);
        if(!opt){ setErr(`第 ${i+1} 行采购合同不在可选范围，请重新选择`); return; }
        if(q>Number(opt.remaining_qty)+1e-9){ setErr(`采购合同「${opt.contract_no}」未下单数量 ${fmt(opt.remaining_qty)}，第 ${i+1} 行采购数量 ${fmt(q)} 超出该合同未下单数量`); return; }
        if(purchRows.some(x=>x.purchase_item_id===pid)){ setErr(`同一采购合同不能重复选择（第 ${i+1} 行）`); return; }
        purchRows.push({ purchase_item_id: pid, qty: q });
      }
      if(purchRows.length){
        const sum=purchRows.reduce((a,x)=>a+x.qty,0);
        if(Math.abs(sum-qv)>1e-6){ setErr(`各采购合同下单数量合计 ${fmt(sum)} 与本次下单数量 ${fmt(qv)} 不一致，请调整各采购合同的下单数量`); return; }
      } else {
        if(!(await confirmOverlay("未选择对应的采购合同：将保存为「待定」，之后可再定履约方式。继续吗？"))) return;
        fplan = "pending";
      }
    } else {
      fplan = "pending";
    }
    fulfill = fplan === "stock" ? "stock" : "purchase";
  }
  const orderNoEl=document.getElementById("s_order_no");
  const expEl=document.getElementById("s_expected");
  // 日期合法性统一走 checkDateField（2026-10）：date 框输入非法内容时 value 会变空串
  const _sd = checkDateField("s_date", { label: "日期", errId: "s_err" });
  if (!_sd.ok) return;
  const _se = expEl ? checkDateField("s_expected", { label: "预计到货日期", errId: "s_err", required: false,
      notBeforeField: "s_date", notBeforeLabel: "下单日期" }) : { ok: true, value: "" };
  if (!_se.ok) return;
  const body={item_id:+$("#s_item_id").getAttribute("data-sel")||0,
    qty:+$("#s_qty").value, shipment_date:_sd.value, receiver:$("#s_receiver").value.trim(),
    kind: kind||"order"};
  if(isArrive){
    // 到货只认 `parent_shipment_id`（下拉 value 即下单行 id）；单号由服务端补写
    body.parent_shipment_id = orderNoEl && orderNoEl.value ? Number(orderNoEl.value) : null;
  } else {
    body.fulfillment_plan = fplan;
    const toWh = +($("#s_wh")&&$("#s_wh").value||0);
    if(!toWh && fulfill !== "stock"){ setErr("请选择目的仓（必选）"); return; }
    body.fulfillment = fulfill;
    body.to_warehouse_id = toWh || null;
    if(fulfill === "stock"){
      body.stock_sources = stockRows;             // 走查 M-12：多仓出库数量（合计=下单数量）
    } else if(purchRows.length){
      body.purchase_allocations = purchRows;      // 走查 M-12：采购合同逐条数量（合计=下单数量）
    }
  }
  const serEl = document.getElementById("s_serials");
  if (isArrive && serEl) {
    const raw = serEl.value.trim();
    if (raw) {
      const serCheck = validateArriveSerials();
      if (!serCheck.ok) { $("#s_err").textContent = "序列号存在重复，请修正后再保存"; return; }
      const cnt = raw.split("\n").map(x => x.trim()).filter(Boolean).length;
      const q = parseFloat($("#s_qty").value);
      if (Math.abs(q - cnt) > 1e-9) { $("#s_err").textContent = `序列号数量(${cnt})与到货数量(${q})不一致`; return; }
      body.serial_numbers = raw;
    }
  }
  if(_se.value) body.expected_date = _se.value;   // 预计到货日期落 supply_shipments.expected_date
  const pendingFiles = isArrive ? (window.__shipPendingAdd || []) : [];
  if (pendingFiles.length) {
    const attRe = /\.(png|jpe?g|gif|webp|bmp|tiff?|heic|heif|avif|cr2|cr3|nef|arw|dng|raf|orf|rw2|pef|sr2|raw|pdf)$/i;
    if (pendingFiles.length > 20) { $("#s_err").textContent = "单次最多上传 20 个附件"; return; }
    let totalSize = 0;
    // 大小上限真源 = 后端 `config.MAX_UPLOAD_BYTES` / `MAX_UPLOAD_TOTAL_BYTES`，经 `/ui-config.js`
    // 注入（2026-12-17：此前这里硬编码 64MB/256MB，后端放宽到 100MB 后会把合法文件误拦）。
    const _cfg = window.__SSR_CONFIG__ || {};
    const maxOne = Number(_cfg.maxUploadBytes) || 100 * 1024 * 1024;
    const maxTotal = Number(_cfg.maxUploadTotalBytes) || 256 * 1024 * 1024;
    for (const f of pendingFiles) {
      if (!attRe.test(f.name || "")) {
        $("#s_err").textContent = `附件类型不允许：${f.name || "未命名"}（供货到货仅支持图片/PDF）`;
        return;
      }
      if ((f.size || 0) > maxOne) {
        $("#s_err").textContent = `附件过大：${f.name}（单个附件不得超过 ${Math.round(maxOne / 1048576)}MB）`;
        return;
      }
      totalSize += (f.size || 0);
    }
    if (totalSize > maxTotal) {
      $("#s_err").textContent = `单次上传附件总大小不得超过 ${Math.round(maxTotal / 1048576)}MB`;
      return;
    }
  }
  // F2-09：在途去重（防双击发两单）+ 提交期间禁用按钮（finally 恢复；弹窗关掉则不再碰）
  const _sBtn = document.getElementById("s_submit");
  if (_sBtn) { if (_sBtn.disabled) return; _sBtn.disabled = true; }
  try{
    let r = null;
    let syncErr = "";
    if (pendingFiles.length) {
      // 原子提交：主单 + 附件同一事务；失败不关弹窗、不清已选附件
      const res = await _postShipmentWithFiles(id, body, pendingFiles);
      r = (res && res.shipment) || res;
      window.__shipPendingAdd = [];
      // v6：人工录入的供货到货只可能是纯供货（无采购来源），不会有目标单据；
      // 有采购来源的到货由采购到货自动反推生成、不经过本弹窗。保留显式失败提示，不静默吞。
      if (!(r && r.unmatched)) {
        syncErr = await _syncShipmentPurchaseAttachments(id, r.id);
      }
    } else {
      r = await api(`/supply-contracts/${id}/shipments`, { method: "POST", body: JSON.stringify(body) });
    }
    // 批 2（Q7 选项甲）：单号不再预填/提交，保存成功 toast 显示后端实际分配的单号
    const noTxt=(r&&r.shipment_no)?`，单号 ${r.shipment_no}`:"";
    if (syncErr) {
      toast("已保存到货，但同步采购到货附件失败：" + syncErr + "（请到到货记录重试）", false);
    } else if(isArrive && r && r.unmatched){
      // v6：unmatched = **无采购来源**（纯供货手工录入，是合法形态）。
      // 已联动采购的下单其到货由采购到货自动生成，不会走到这里。
      // R-0297 D9：从 toast 升级为**阻断式提示** —— toast 会被后面的操作冲掉，
      //   而「这批货没进库存」是个必须知道的事实（否则月底对账才发现少货）。
      toast("已记录到货"+noTxt+"：本次到货无采购来源（纯供货），仅记发货事实", false);
    }else{
      toast((isArrive?("已记录到货"+noTxt):(purchRows.length?("已记录下单，并已同步生成采购下单"+noTxt):("已记录下单"+noTxt))),true);
    }
    closeModal();supSub(isArrive?"arrivals":"orders",id);
    // R-0297 D9：无采购来源的到货必须让人看见「没进库存」，不能只靠一条会被冲掉的 toast
    if(isArrive && r && r.unmatched){
      openModal('<div class="sec-title">该到货没有采购来源</div>' +
        '<div class="u-mb10">系统无法把它关联到任何采购单，因此这条到货<b>不会计入库存</b>，' +
        '也不会生成库存移动单。</div>' +
        '<div class="muted u-fs12 u-mb10">· 如果这批货确实来自采购合同：请到「采购合同」补录到货，系统会反推并计入库存；<br>' +
        '· 如果确实是纯供货（本来就没有采购来源）：它只是一条发货事实记录，无需处理。</div>' +
        '<div class="d-flex u-row-end"><button class="ghost sm" data-act="Common.closeModal">知道了</button></div>',
        '620px');
    }
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));  // 联动写入了下单，刷新顶部看板统计
  }catch(e){$("#s_err").textContent=e.message;}
  finally { if (_sBtn && _sBtn.isConnected) _sBtn.disabled = false; }}

// 到货跟踪：保存前对序列号做重复性校验；发现重复时高亮显示重复项（红底）并阻止保存
function validateArriveSerials(){
  const serEl=document.getElementById("s_serials");
  const box=document.getElementById("s_serial_dup");
  if(!serEl||!box) return {ok:true,dup:[]};
  const raw=serEl.value.trim();
  if(!raw){ box.replaceChildren(); return {ok:true,dup:[]}; }
  const list=raw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const seen={}; list.forEach(s=>{ seen[s]=(seen[s]||0)+1; });
  const dup=Object.keys(seen).filter(s=>seen[s]>1);
  const dupSet=new Set(dup);
  const chips=list.map(s=>{ const d=dupSet.has(s);
    return `<span class="d-ib sup-chip ${d?'is-bad':'is-ok'}">${esc(s)}${d?' ⚠':''}</span>`; }).join('');
  box.innerHTML='<div class="u-mt6 u-lh19">'+chips+'</div>'+
    (dup.length?`<div class="err u-mt4" >序列号存在重复（${dup.length} 个），请修正后再保存</div>`:'');
  return {ok:dup.length===0,dup};
}
// 采购到货序列号实时校验（重复高亮），与供货到货 validateArriveSerials 对齐
function validatePurchaseArrivalSerials(){
  const serEl=document.getElementById("ar_serials");
  const box=document.getElementById("ar_serial_dup");
  if(!serEl||!box) return {ok:true,dup:[]};
  const raw=serEl.value.trim();
  if(!raw){ box.replaceChildren(); return {ok:true,dup:[]}; }
  const list=raw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const seen={}; list.forEach(s=>{ seen[s]=(seen[s]||0)+1; });
  const dup=Object.keys(seen).filter(s=>seen[s]>1);
  const dupSet=new Set(dup);
  const chips=list.map(s=>{ const d=dupSet.has(s);
    return `<span class="d-ib sup-chip ${d?'is-bad':'is-ok'}">${esc(s)}${d?' ⚠':''}</span>`; }).join('');
  box.innerHTML='<div class="u-mt6 u-lh19">'+chips+'</div>'+
    (dup.length?`<div class="err u-mt4" >序列号存在重复（${dup.length} 个），请修正后再保存</div>`:'');
  return {ok:dup.length===0,dup};
}

// 到货序列号「查看/编辑」弹窗（供货到货 / 采购到货共用；type='shipment'|'arrival'）
function editSerials(type,cid,id){
  const rows=type==='shipment'?(window._supArrivals||[]):(window._purArrivals||[]);
  const row=rows.find(x=>x.id===id);
  if(!row){ toast("未找到该到货记录，请刷新后重试"); return; }
  const qty=row.qty, cur=(row.serial_numbers||"");
  openModal(`<div class="sec-title">${type==='shipment'?'供货到货':'采购到货'} · 序列号（查看/编辑）</div>
  <div class="muted u-fs12 u-mb8">到货数量 ${fmt(qty)}：每台设备一行，行数须与到货数量一致，不可重复；清空全部后保存即移除序列号。</div>
  <textarea id="es_input" rows="6" data-act="ContractSupply.esValidate" data-write data-ev="input" data-args="${escA(JSON.stringify([(qty)]))}" placeholder="每台设备一行，例如：&#10;SN-001&#10;SN-002">${esc(cur)}</textarea>
  <div id="es_dup"></div>
  <div id="es_err" class="err"></div>
  <button class="u-mt14" data-act="ContractSupply.esSave" data-write data-args="${escA(JSON.stringify([('' + (type)), (cid), (id), (qty)]))}">保存</button>`);
  esValidate(qty);
}
function esValidate(qty){
  const el=document.getElementById("es_input");
  const box=document.getElementById("es_dup");
  if(!el||!box) return {ok:true,dup:[],lines:[]};
  const raw=el.value.trim();
  if(!raw){ box.replaceChildren(); return {ok:true,dup:[],lines:[]}; }
  const list=raw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  const seen={}; list.forEach(s=>{ seen[s]=(seen[s]||0)+1; });
  const dup=Object.keys(seen).filter(s=>seen[s]>1);
  const dupSet=new Set(dup);
  const chips=list.map(s=>{ const d=dupSet.has(s);
    return `<span class="d-ib sup-chip ${d?'is-bad':'is-ok'}">${esc(s)}${d?' ⚠':''}</span>`; }).join('');
  box.innerHTML='<div class="u-mt6 u-lh19">'+chips+'</div>'+
    (dup.length?`<div class="err u-mt4" >序列号存在重复（${dup.length} 个），请修正后再保存</div>`:'');
  return {ok:dup.length===0,dup,lines:list};
}
async function esSave(type,cid,id,qty){
  const errBox=document.getElementById("es_err");
  if(!errBox) return;
  const showErr=m=>{ errBox.textContent=m; };
  const chk=esValidate(qty);
  if(!chk.ok){ showErr("序列号存在重复，请修正后再保存"); return; }
  if(chk.lines.length && Math.abs(chk.lines.length-qty)>1e-9){ showErr(`序列号数量(${chk.lines.length})与到货数量(${qty})不一致`); return; }
  const serial_numbers=chk.lines.length?chk.lines.join("\n"):null;
  const ep=type==='shipment'?`/supply-contracts/${cid}/shipments/${id}`:`/purchase-contracts/${cid}/arrivals/${id}`;
  try{
    await api(ep,{method:"PATCH",body:JSON.stringify({serial_numbers})});
    closeModal();
    if(type==='shipment') supSub('arrivals',cid); else ContractPurchase.purSub('arrivals',cid);
  }catch(e){ showErr(e.message||"保存失败，请重试"); }
}

// ---------- 供货下单「编辑 / 删除」（限定安全字段；数量/采购关联只读，需删除重下） ----------
function editShipment(sid){
  const orders=window._supplyOrders||[];
  const s=orders.find(x=>x.id===sid);
  if(!s){ toast("未找到该下单记录，请刷新后重试"); return; }
  const linked=!!s.purchase_contract_no;
  openModal(`<div class="sec-title">编辑下单 · ${esc(s.shipment_no)}</div>
  <div class="muted u-fs12 u-mb8">仅可修改以下安全字段；数量与采购关联不可在此修改，需删除后重新下单。</div>
  <label>单号（只读）</label><input value="${esc(s.shipment_no)}" readonly>
  <label>数量（只读）</label><input value="${fmt(s.qty)}" readonly>
  ${linked?`<label>采购合同编号（只读）</label><input value="${esc(s.purchase_contract_no)}" readonly>`:''}
  <label>收货方</label><input id="eship_receiver" value="${esc(s.receiver||'')}" maxlength="100">
  <label>下单日期</label>${dateInputHtml({id:"eship_date", value:s.shipment_date||''})}
  <label>预计到货日期</label>${dateInputHtml({id:"eship_expected", value:s.expected_date||''})}
  ${(s.linked_purchase_expected_date
    ? `<div class="muted u-sub-note">联动采购单已被单独调整，其预计到货日期为 ${esc(s.linked_purchase_expected_date)}；修改此处不会同步过去（采购侧已脱离跟随）。</div>`
    : (linked?`<div class="muted u-sub-note">修改此处会同步到联动生成的采购单（该单尚未被单独调整过，仍跟随本单）。</div>`:''))}
  <label>备注</label><textarea id="eship_remark" rows="3">${esc(s.remark||'')}</textarea>
  <div id="eship_err" class="err"></div>
  <button class="u-mt14" data-act="ContractSupply.submitEditShipment" data-write data-args="${escA(JSON.stringify([(s.id)]))}">保存</button>`);
}
async function submitEditShipment(sid){
  const errBox=$("#eship_err"); if(errBox) errBox.textContent="";
  // 日期：DB 不可为空，但**留空=保留原值**属合法意图；非法输入(badInput)则必须拦下。
  const _ed = checkDateField("eship_date", { label: "下单日期", errId: "eship_err", required: false });
  if(!_ed.ok) return;
  const _ee = checkDateField("eship_expected", { label: "预计到货日期", errId: "eship_err", required: false,
    notBeforeField: "eship_date", notBeforeLabel: "下单日期" });
  if(!_ee.ok) return;
  const body={
    receiver:($("#eship_receiver").value||"").trim(),
    remark:($("#eship_remark").value||"").trim()||null
  };
  if(_ed.value) body.shipment_date=_ed.value;  // 日期 DB 不可为空，留空则保留原值
  body.expected_date=_ee.value||null;           // 可清空：null = 未填写（后端按 NULL 落库）
  const cid=_curSupplyCid;  // 注：_curSupplyCid 为顶层 let 词法变量（不挂 window），读取须用裸变量名，用 window._curSupplyCid 恒为 undefined → 422
  try{
    await api(`/supply-contracts/${cid}/shipments/${sid}`,{method:"PATCH",body:JSON.stringify(body)});
    closeModal(); toast("已保存修改",true); supSub("orders",cid);
  }catch(e){ if(errBox) errBox.textContent=e.message; }
}
async function deleteShipment(sid){
  const orders=window._supplyOrders||[];
  const s=orders.find(x=>x.id===sid);
  if(!s){ toast("未找到该下单记录，请刷新后重试"); return; }
  const linked=!!s.purchase_contract_no;
  let msg=`确定删除下单「${s.shipment_no}」（数量 ${fmt(s.qty)}）吗？此操作不可撤销。`;
  if(linked) msg+="该下单为联动下单，删除将一并清除系统自动生成的采购下单与联动关系。";
  msg+="若存在到货或移交引用，将拒绝删除并提示先清理。";
  if(!(await confirmOverlay(msg))) return;
  const cid=_curSupplyCid;  // 注：_curSupplyCid 为顶层 let 词法变量（不挂 window），读取须用裸变量名，用 window._curSupplyCid 恒为 undefined → 422
  try{
    await api(`/supply-contracts/${cid}/shipments/${sid}`,{method:"DELETE"});
    toast("已删除下单",true);
    supSub("orders",cid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message||"删除失败"); }
}
async function deletePurchaseOrder(cid, oid){
  // 注：cid/oid 均由 onclick 显式传参（数字字面量），不依赖任何全局变量，规避
  // window 属性混用陷阱（见 _curSupplyCid bug 注释）。
  const orders=window._purOrders||[];
  const o=orders.find(x=>x.id===oid);
  if(!o){ toast("未找到该下单记录，请刷新后重试"); return; }
  const linked=!!o.supply_contract_no;
  let msg=`确定删除采购下单「${o.order_no}」（数量 ${fmt(o.qty)}）吗？此操作不可撤销。`;
  if(linked) msg+="该下单为联动下单（由供货下单自动生成），删除将一并清除对应供货下单与联动关系。";
  msg+="若存在采购到货引用，将拒绝删除并提示先清理。";
  if(!(await confirmOverlay(msg))) return;
  try{
    await api(`/purchase-contracts/${cid}/orders/${oid}`,{method:"DELETE"});
    toast("已删除下单",true);
    ContractPurchase.purSub("orders",cid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){ toast(e.message||"删除失败"); }
}

async function newTransfer(id){
  window.__kitsCache = {};   // 每次打开都重新拉（组装/入库会立刻改变可配套数，不能跨弹窗缓存）
  // 当前日期（本地时区），用于「日期」输入框默认值为今天
  const _d = new Date();
  const today = _d.getFullYear() + "-" + String(_d.getMonth()+1).padStart(2,"0") + "-" + String(_d.getDate()).padStart(2,"0");
  openModal(`<div class="sec-title">移交</div>
  <label for="t_ship">关联到货单（仅显示未移交完的到货单，必选）</label><select id="t_ship"><option value="">加载中…</option></select>
  <label for="t_from">源仓（我方仓，必选）</label><select id="t_from"><option value="">加载中…</option></select>
  <div id="t_avail_hint" class="muted u-sub-note"></div>
  <label for="t_to">目的仓（该客户的仓，必选）</label><select id="t_to"></select>
  <div class="muted u-sub-note">移交只允许我方仓 → 客户仓；调到自有仓请到「仓库管理」做调拨</div>
  <label for="t_qty">数量</label><input id="t_qty" type="number" step="0.01">
  <label for="t_date">日期</label>${dateInputHtml({id:"t_date", value:today})}
  <label for="t_h">经手人</label><input id="t_h" >
  <div id="t_serials_box"></div>
  <button class="u-mt14" data-act="ContractSupply.submitTransfer" data-write data-args="${escA(JSON.stringify([(id)]))}">保存</button><div id="t_err" class="err"></div>`);
  // 批 2（Q7 选项甲）：移交单号不再预填/提交——由后端在保存时分配（TR 模板），保存成功 toast 显示实际单号。
  // 源仓 + 目标下拉（目标类型切换时重填 #t_to）
  const _tcid = (await api("/supply-contracts/"+id)).customer_id || null;
  const selfWhs = await whList('self');
  const custAll = await whList('customer', _tcid, true);
  const custWhs = custAll.filter(w=>w.is_active!==false);
  $("#t_from").innerHTML = whOptionsHtml(selfWhs);
  if(!custWhs.length){
    // 与下单弹窗同口径：区分「已停用」与「还没有仓」。
    // 后者留空保存 ⇒ 服务端补建虚拟仓；前者必须先启用（否则会出两份台账）。
    const off = custAll.filter(w=>w.is_active===false);
    $("#t_to").innerHTML = off.length
      ? `<option value="">— 该客户的仓已停用（${off.map(w=>esc(w.name)).join('、')}），请到「仓库管理」启用 —</option>`
      : '<option value="">— 该客户还没有仓库，保存时自动创建虚拟仓 —</option>';
  }else{
    $("#t_to").innerHTML = whOptionsHtml(custWhs);
  }
  try{
    const arr=await api(`/supply-contracts/${id}/arrivals-for-transfer?limit=500`);
    const sel=$("#t_ship");
    const avail=(arr||[]).filter(s=>s.remaining>1e-9);  // 仅显示仍有未移交余量的到货单（已移交数量 < 到货数量）
    window._transferArrivals = avail;  // 缓存供 change 渲染序列号使用（含 serial_numbers）
    if(!avail.length){
      if(!(arr||[]).length){ sel.innerHTML='<option value="">（该合同暂无到货单，请先在下单/到货中登记到货）</option>'; }
      else { sel.innerHTML='<option value="">（所有到货单均已移交完毕，无可移交余量）</option>'; }
      sel.disabled=true;
    }
    else {
      sel.innerHTML='<option value="">— 请选择到货单 —</option>'+avail.map(s=>`<option value="${s.id}">${esc(s.shipment_no)}${s.material_code?("（"+esc(s.material_code)+"）"):""} 到货${fmt(s.qty)} / 已移交${fmt(s.transferred_qty)} / 剩余${fmt(s.remaining)}</option>`).join("");
    }
    sel.addEventListener("change", renderTransferSerials);  // 切换到货单时渲染序列号勾选区
    // 套装可配套数提示（2026-11-07 批 4）：源仓 + 到货物资确定后实时查，不足时前端先拦
    window.__transferAvail = null;
    const _fromEl = $("#t_from");
    if (_fromEl) _fromEl.addEventListener("change", refreshTransferAvail);
    sel.addEventListener("change", refreshTransferAvail);
    const _qtyEl = $("#t_qty");
    if (_qtyEl) _qtyEl.addEventListener("input", refreshTransferAvail);
    refreshTransferAvail();
  }catch(e){ $("#t_err").textContent=e.message; }
}
/** 移交表单：显示"可配套数 / 本次移交后剩余"；无 BOM 的物资不显示该概念。 */
async function refreshTransferAvail(){
  const hint = document.getElementById("t_avail_hint");
  const sel = document.getElementById("t_ship");
  const fromEl = document.getElementById("t_from");
  const qtyEl = document.getElementById("t_qty");
  if(!hint) return;
  window.__transferAvail = null;
  const sid = sel ? sel.value : "";
  const fromWh = fromEl ? fromEl.value : "";
  const ship = (window._transferArrivals||[]).find(x=>String(x.id)===String(sid));
  const code = ship ? ship.material_code : "";
  if(!sid || !fromWh || !code){ hint.textContent = ""; return; }
  try{
    window.__kitsCache = window.__kitsCache || {};
    const key = String(fromWh);
    if(!window.__kitsCache[key]){
      window.__kitsCache[key] = await apiAll(`/warehouse/kits?warehouse_id=${encodeURIComponent(key)}`);
    }
    const row = (window.__kitsCache[key]||[]).find(x=>x.material_code === code);
    if(!row){ hint.textContent = "该物资没有套装组成，按现有库存直接移交（不受可配套数限制）。"; return; }
    const avail = Number(row.available_qty)||0;
    window.__transferAvail = avail;
    // R-0259：把卡点一起带出来。`/warehouse/kits` 本来就返回 bottleneck（最深卡点的完整路径
    // + 该组件库存 + 每套用量），前端只用 available_qty 等于把它扔了 —— 用户知道「不够」，
    // 却不知道是哪个组件不够，还得自己跑去「可配套」视图查。
    const bn = row.bottleneck || null;
    const bnTxt = bn && bn.path
      ? `卡在「${bn.path}」：库存 ${fmt(bn.stock_qty)}${bn.unit || ""}，每套需 ${fmt(bn.qty_per)}${bn.unit || ""}。`
      : "";
    window.__transferBottleneck = bnTxt;
    const q = qtyEl ? (parseFloat(qtyEl.value)||0) : 0;
    const left = Math.max(0, Math.floor(avail) - q);
    hint.textContent = `可配套 ${Math.floor(avail)} 套；本次移交 ${q||0} 套后剩余 ${left} 套（向下取整，不做跨产品分配）。` +
      (bnTxt ? " " + bnTxt : "");
    if(q > avail + 1e-9){ hint.textContent += " ⚠ 本次数量超过可配套数，保存会被服务端拒绝。"; }
  }catch(e){ hint.textContent = "可配套数加载失败：" + ((e && e.message) || "网络错误"); }
}
// ---------- 仓库 / 地址簿下拉（0108：地点为纯外键）----------
let _whCache = null;
/** 仓库候选：前端按场景收窄，后端仍硬校验（两处口径必须一致，见 warehouse_service）。
 *  mode='sale'   ：自有仓 + 本合同客户仓（给 A 的单不能从 B 的仓发）；
 *  mode='self'   ：仅自有仓（调拨目标 / 内部作业）；
 *  mode='purchase'：自有仓 + 客户仓（采购可能直发，客户由所选仓隐含）。
 *  仓库是低频主数据，全量已缓存在 `_whCache` ⇒ 在内存过滤，不再多打一个候选端点。 */
async function whList(mode, customerId, includeInactive){
  // 2026-11-28：改走 `/warehouse/options` —— 合同页只需要「选哪个仓」，
  // 不该为此持有 warehouse:read（会连带放行库存/流水/单据）。options 端点只回
  // 档案最小字段，闸门 = warehouse:read 或 supply:read 或 purchase:read。
  // `includeInactive`：要区分「没有仓」与「有仓但已停用」时必须带上停用行。
  if(!_whCache) _whCache = await api('/warehouse/options');
  const rows = (_whCache||[]).filter(w=> includeInactive ? true : w.is_active!==false);
  const owner = w => w.owner_type || 'self';
  if(mode === 'self') return rows.filter(w=>owner(w)==='self');
  if(mode === 'sale') return rows.filter(w=>owner(w)==='self'
    || (owner(w)==='customer' && (!customerId || String(w.owner_customer_id)===String(customerId))));
  if(mode === 'purchase') return rows.filter(w=>owner(w)==='self' || owner(w)==='customer');
  if(mode === 'customer') return rows.filter(w=>owner(w)==='customer'
    && (!customerId || String(w.owner_customer_id)===String(customerId)));
  return rows;
}
function whLabel(w){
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
async function submitTransfer(id){
  const shipEl=$("#t_ship");
  const shipId=shipEl?shipEl.value:"";
  if(!shipId){ $("#t_err").textContent="请选择关联到货单（必选）"; return; }
  const q=parseFloat($("#t_qty").value);
  if(!(q>0)){ $("#t_err").textContent="移交数量必须大于 0，禁止保存"; return; }
  if(typeof window.__transferAvail === "number" && q > window.__transferAvail + 1e-9){
    // R-0259：拦截文案要和服务端 400 的第二行同口径（带最深卡点），
    // 否则请求没发出去，用户永远看不到「卡在哪个组件」。
    $("#t_err").textContent=`可配套不足：本次移交 ${q} 套，当前仅可配 ${Math.floor(window.__transferAvail)} 套。` +
      (window.__transferBottleneck ? "\n" + window.__transferBottleneck : "");
    return;
  }
  const _td = checkDateField("t_date", { label: "移交日期", errId: "t_err" });
  if(!_td.ok) return;
  const fromWh = +($("#t_from").value||0);
  if(!fromWh){ $("#t_err").textContent="请选择源仓（必选）"; return; }
  const toId = +($("#t_to").value||0);
  // 目的仓留空 = 该客户还没有仓 ⇒ 服务端补建虚拟仓（2026-11-28 自愈）；
  // 若只是“已停用”，留空保存会得到后端的明确 400，不会静默记错。
  const body={shipment_id:+shipId, from_warehouse_id:fromWh,
    to_warehouse_id: toId || null,
    qty:+$("#t_qty").value, transfer_date:_td.value, handler:$("#t_h").value.trim()};
  // 序列号勾选校验：勾选数量须严格等于移交数量（不多不少）方可保存
  const shipEl2=$("#t_ship"); const sid2=shipEl2?shipEl2.value:"";
  const ship2=(window._transferArrivals||[]).find(s=>String(s.id)===String(sid2));
  const sraw=ship2&&ship2.serial_numbers?ship2.serial_numbers.trim():"";
  const haveSerials = sraw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean).length>0;
  if(haveSerials){
    const checked=[...document.querySelectorAll(".t_serial_cb:checked")].map(c=>c.value);
    if(Math.abs(checked.length - q) > 1e-9){
      $("#t_err").textContent="勾选的序列号数量("+checked.length+")必须等于移交数量("+q+")，不可多也不可少"; return;
    }
    body.serial_numbers=checked.join("\n");
  }
  try{const r=await api(`/supply-contracts/${id}/transfers`,{method:"POST",body:JSON.stringify(body)});
    toast(`已记录移交${(r&&r.transfer_no)?("，单号 "+r.transfer_no):""}；已生成仓库草稿单，请到「仓库管理」核对并过账`,true);closeModal();supSub("transfers",id);}catch(e){$("#t_err").textContent=e.message;}}
function renderTransferSerials(){
  const box=$("#t_serials_box"); if(!box) return;
  const sel=$("#t_ship"); const sid=sel?sel.value:"";
  const arr=window._transferArrivals||[];
  const ship=arr.find(s=>String(s.id)===String(sid));
  const raw=ship&&ship.serial_numbers?ship.serial_numbers.trim():"";
  if(!raw){ box.innerHTML='<div class="muted u-fs12 u-mt6">该到货单未录入序列号，无需勾选</div>'; return; }
  const serials=raw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  if(!serials.length){ box.innerHTML='<div class="muted u-fs12 u-mt6">该到货单未录入序列号，无需勾选</div>'; return; }
  // 整体自动排布：依据序列号数量与最大长度决定 1/2/3 列。
  // 每个【复选框 + 序列号】为一个整体单元：序列号紧邻复选框，间距固定 1em（当前字号≈1个中文字符宽）。
  // 单元按内容自然宽度左对齐排布（max-content + justify-content:start），不再按列均分间距。
  const boxW = box.clientWidth || 360;
  const maxLen = Math.max.apply(null, serials.map(s=>[...s].length));
  const itemW = 22 + 14 + maxLen*8 + 6;        // 复选框(~22) + 1em 间距(~14) + 文字 + 内边距
  let cols = Math.max(1, Math.floor((boxW + 16) / (itemW + 16)));
  cols = Math.min(cols, serials.length);    // 不超过实际数量（不再封顶列数）
  let h='<label>序列号（勾选数量须等于移交数量）</label>'
      +'<div class="sup-serialgrid">';
  serials.forEach(sn=>{ h+=`<label class="t-serialitem" title="${esc(sn)}"><input type="checkbox" class="t_serial_cb" value="${esc(sn)}">${esc(sn)}</label>`; });
  h+='</div><div id="t_serial_cnt" class="muted u-fs12 u-mt4"></div>';
  box.innerHTML=h;
  // 列数由 JS 按可用宽度与最长序列号算 ⇒ 走 CSSOM 设旋钮（静态部分在 `.sup-serialgrid`）
  const _sg=box.querySelector(".sup-serialgrid");
  if(_sg) _sg.style.setProperty("--cols", String(cols));
  box.querySelectorAll(".t_serial_cb").forEach(cb=>cb.addEventListener("change", ()=>{ const n=box.querySelectorAll(".t_serial_cb:checked").length; const c=$("#t_serial_cnt"); if(c) c.textContent="已勾选 "+n+" 个"; }));
}
async function newCollection(id){
  // 「对应请款」必选；下拉待选项 = 本合同计价申请中 待收款金额 > 0 的期数（已全额收款的不出现）
  let applies = [];
  try { applies = await apiAll(`/supply-contracts/${id}/pricing-applies`); }
  catch(e){ openModal(`<div class="sec-title">错误</div><div class="err">加载计价申请记录失败: ${esc(e.message)}</div>`); return; }
  // ⚠️ 缓存到模块级 let 供 onCollectionPricingApplyChange 判定「无具体项目请款」（不再挂 window）
  _curPricingApplies = applies || [];
  let options = '<option value="" selected disabled>请选择对应请款</option>';
  // F2-07：作废的计价申请不可再被选为「对应请款」（与后端 B4-05 同步）
  const liveApplies = (_curPricingApplies).filter(a => !a.voided_at);
  const open = liveApplies.filter(a => (a.pending_amount || 0) > 0);
  if(applies && applies.length>0){
    if(open.length>0){
      // 申请金额显示**净额请款额**（R-0203）：普通申请 = 含税 − 本笔抵扣，无项目请款按全额
      //   —— 与下拉里的「待收款金额」同口径，避免出现「申请 10 万却只待收 8 万」的矛盾展示。
      const netAmt=(a)=> a.is_lump_sum ? (+a.amount_with_tax||0) : ((+a.amount_with_tax||0) - (+a.deducted_amount||0));
      options += open.map(a=>`<option value="${escA(a.id)}">期数 ${esc(a.period)} | 请款金额 ${fmtMoney(netAmt(a))} | 待收款金额 ${fmtMoney(a.pending_amount)}</option>`).join('');
    }else if(liveApplies.length === 0){
      options += '<option value="" disabled>该合同计价申请均已作废</option>';
    }else{
      options += '<option value="" disabled>该合同计价申请均已全额收款</option>';
    }
  }else{
    options += '<option value="" disabled>暂无计价申请记录</option>';
  }

  // 获取供货明细列表
  let contract = null;
  try { contract = await api(`/supply-contracts/${id}`); }
  catch(e){ openModal(`<div class="sec-title">错误</div><div class="err">加载供货明细失败: ${esc(e.message)}</div>`); return; }
  // ⚠️ 缓存合同数据供 onCollectionPricingApplyChange 计算金额上限（总额/明细已收）
  _curColContract = contract;
  // 首项「不指定」= 按所选请款期数对应设备的本期请款金额占比分摊（与采购付款 newPayment 同款）；
  // ⚠️ 字段名对齐 SupplyItemRead：spec / line_amount / received_amount（原写法用了不存在的 specification/brand）
  let itemOptions = '<option value="">（不指定，按所选请款期数对应设备的本期请款金额占比分摊）</option>';
  if(contract && contract.items && contract.items.length>0){
    itemOptions += contract.items.map(item=>`<option value="${escA(item.id)}">${esc(item.name||'')}${item.spec?(' '+esc(item.spec)):''} ｜ 含税 ${fmtMoney(item.line_amount)} ｜ 已收 ${fmtMoney(item.received_amount)}</option>`).join('');
  }

  openModal(`<div class="sec-title">甲方收款</div>
    <label>对应请款</label><select id="c_pricing_apply" data-act="ContractSupply.onCollectionPricingApplyChange" data-ev="change">${options}</select>
    <label>归属明细</label><select id="c_supply_item">${itemOptions}</select>
    <div id="c_hint" class="u-cmuted3 u-fs12 u-mv-4-10">选择设备则收款计入该设备；不选择则按所选请款期数对应设备的本期请款金额在本期请款总金额中的占比分摊（仅该期对应设备，非全合同所有设备）。</div>
    <label>金额</label><input id="c_amt" type="number" step="0.01" placeholder="上限：选择对应请款后自动计算">
    <label>日期</label>${dateInputHtml({id:"c_date"})}
    <label>付款方</label><input id="c_payer">
    <label>方式</label><input id="c_method" placeholder="电汇">
    <button class="u-mt14" data-act="ContractSupply.submitCollection" data-write data-args="${escA(JSON.stringify([(id)]))}">保存</button><div id="c_err" class="err"></div>`);
  const _cd=new Date(); $("#c_date").value=_cd.getFullYear()+'-'+String(_cd.getMonth()+1).padStart(2,'0')+'-'+String(_cd.getDate()).padStart(2,'0');
}
// 选择「对应请款」时，若该请款为「无具体项目请款」，则归属明细不可选（固定在「不指定」），
// 收款将在全合同范围内按各设备金额占比分摊（需求 3）。
// 计算「甲方收款」金额上限 = min(所选期数待收款金额, 合同总额 − 已收总额)。
// 分摊与指定归属明细都受此约束；返回 null 表示暂无上限（未选请款或数据缺失）。
function collectionCap(){
  const sel=document.getElementById('c_pricing_apply');
  if(!sel || !sel.value) return null;
  const pa=(_curPricingApplies||[]).find(a=>String(a.id)===String(sel.value));
  if(!pa || pa.pending_amount==null) return null;
  const pending = +(pa.pending_amount||0);
  const ct=_curColContract;
  if(!ct) return pending;
  const total = +ct.total_amount || 0;
  const recv = (ct.items||[]).reduce((s,it)=> s + (+(it.received_amount||0)||0), 0);
  return Math.min(pending, Math.max(total - recv, 0));
}
function onCollectionPricingApplyChange(){
  const sel=document.getElementById('c_pricing_apply');
  const itemSel=document.getElementById('c_supply_item');
  const hint=document.getElementById('c_hint');
  if(!sel || !itemSel) return;
  const id=sel.value;
  const pa=(_curPricingApplies||[]).find(a=>String(a.id)===String(id));
  if(pa && pa.is_lump_sum){
    itemSel.disabled=true; itemSel.value="";
    if(hint) hint.textContent='该请款为「无具体项目请款」，不支持指定归属明细；本笔收款将在全合同范围内按各设备含税金额占比分摊。';
  }else{
    itemSel.disabled=false;
    if(hint) hint.textContent='选择设备则收款计入该设备；不选择则按所选请款期数对应设备的本期请款金额在本期请款总金额中的占比分摊（仅该期对应设备，非全合同所有设备）。';
  }
  // 金额上限提示：随请款选择动态刷新（保存时 submitCollection 再强校验一次）
  const amtInput=document.getElementById('c_amt');
  if(amtInput){
    const cap=collectionCap();
    amtInput.placeholder = (cap==null) ? '请先选择对应请款' : `金额上限 ${fmtMoney(cap)}`;
    amtInput.max = (cap==null) ? '' : String(cap);
  }
}
async function submitCollection(id){
  // 批 2（Q7 选项甲）：收款单号由后端在保存时自动分配（RC 模板），请求体不带 collection_no
  // 金额上限强校验（前端提前拦截，后端 supply_collection_guard 兜底）
  const amtVal=+$("#c_amt").value;
  if(isNaN(amtVal) || amtVal<=0){
    $("#c_err").textContent = "请输入有效的收款金额";
    return;
  }
  const cap=collectionCap();
  if(cap!=null && amtVal>cap+1e-9){
    $("#c_err").textContent = `本次收款金额（${fmtMoney(amtVal)}）超过上限 ${fmtMoney(cap)}（待收或合同未收，取小者），请调低金额`;
    return;
  }
  const _cd2 = checkDateField("c_date", { label: "收款日期", errId: "c_err" });
  if(!_cd2.ok) return;
  const body={amount:amtVal,
  collect_date:_cd2.value,payer:$("#c_payer").value.trim(),method:$("#c_method").value.trim()};
  // 对应请款必选
  const pricingApplyId = $("#c_pricing_apply").value;
  if(!pricingApplyId || pricingApplyId === ""){
    $("#c_err").textContent = "请选择对应请款";
    return;
  }
  body.pricing_apply_id = +pricingApplyId;
  // 添加归属明细ID（如果选择了）
  const supplyItemId = $("#c_supply_item").value;
  if(supplyItemId && supplyItemId !== ""){
    body.supply_item_id = +supplyItemId;
  }
  try{const r=await api(`/supply-contracts/${id}/collections`,{method:"POST",body:JSON.stringify(body)});
    toast(`已记录收款${(r&&r.collection_no)?("，单号 "+r.collection_no):""}`,true);closeModal();supSub("collections",id); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}catch(e){$("#c_err").textContent=e.message;}}
/* ================= 明细「调整」弹窗（2026-10-17 原「调整数量」扩建） =================
 * 两行提交：第一行数量、第二行税率，各含 当前值（库中读取，随明细行 data-args 传入，
 * 与 addSupplyItem 传 tax_rate 同款模式）/ 调整后值（用户输入）/ 调整量（自动计算）。
 * 保存时只提交实际发生变化的维度；后端对「均无变化」返回 400。
 * 供货与采购两侧同构（采购侧用 pa_ 前缀 id），共用下方 adjQtyCell/adjTaxCell/renderAdjHist。 */
let _adjCur = { qty: 0, taxPct: 0, updatedAt: null };   // 当前弹窗的库中现值 + 打开时的版本标记（B2 乐观并发）
function _adjBindDelta(inp, cur, out, pct){
  const v=parseFloat(inp.value);
  const d=isNaN(v)?0:(v-cur);
  out.textContent=(d>0?"+":"")+d.toFixed(2)+(pct?"%":"");
}
async function adjustQty(itemId, curQty, curTax, curUpdatedAt){
  _adjCur = { qty:+curQty||0, taxPct:Math.round((+curTax||0)*10000)/100, updatedAt: curUpdatedAt || null };  // 税率百分数两位小数，规避 0.13*100 浮点尾差
  openModal(`<div class="sec-title">修改明细数量与税率</div>
    <div class="adj-grid u-mt12 u-fs13">
      <span class="muted">当前数量</span><b id="a_q_cur" class="u-cink2">${_adjCur.qty.toFixed(2)}</b>
      <label for="a_qty" class="u-wn">调整后数量</label>
      <input id="a_qty" type="number" step="0.01" min="0" class="u-w120" value="${_adjCur.qty}">
      <span class="muted">调整量</span><b id="a_q_delta" class="u-cink2">+0.00</b>
      <span class="muted">当前税率</span><b id="a_t_cur" class="u-cink2">${_adjCur.taxPct.toFixed(2)}%</b>
      <label for="a_tax" class="u-wn">调整后税率</label>
      <input id="a_tax" type="number" step="0.01" min="0" max="100" class="u-w120" value="${_adjCur.taxPct}">
      <span class="muted">调整量</span><b id="a_t_delta" class="u-cink2">+0.00%</b>
    </div>
    <label class="u-mt12">原因</label><input id="a_reason">
    <div id="a_err" class="err"></div>
    <button class="u-mt14" data-act="ContractSupply.submitAdjust" data-write data-args="${escA(JSON.stringify([(itemId)]))}">保存</button>
    <div id="a_hist"></div>`);
  $("#a_qty").addEventListener("input",function(){_adjBindDelta(this,_adjCur.qty,$("#a_q_delta"),false);});
  $("#a_tax").addEventListener("input",function(){_adjBindDelta(this,_adjCur.taxPct,$("#a_t_delta"),true);});
  renderAdjHist('a_hist', itemId, '/supply-contracts');}
async function submitAdjust(itemId){
  const q=parseFloat($("#a_qty").value), t=parseFloat($("#a_tax").value);
  const err=$("#a_err");
  if(isNaN(q)||q<0){err.textContent="请输入有效的调整后数量（不小于 0）";return;}
  if(isNaN(t)||t<0||t>100){err.textContent="请输入 0~100 之间的调整后税率";return;}
  const body={reason:$("#a_reason").value.trim()};
  // 乐观并发（2026-10-28 审计 B2）：回传**打开弹窗时**看到的版本（原样字符串，不经过 new Date()）。
  // 服务端发现已被他人修改会回 409，这里照常走 catch 显示文案，用户刷新后重来。
  if(_adjCur.updatedAt) body.expected_updated_at = _adjCur.updatedAt;
  if(q!==_adjCur.qty) body.new_qty=q;
  if(t!==_adjCur.taxPct) body.new_tax_rate=t/100;
  if(body.new_qty===undefined&&body.new_tax_rate===undefined){err.textContent="数量与税率均无变化";return;}
  try{await api(`/supply-contracts/items/${itemId}/adjust`,{method:"POST",body:JSON.stringify(body)});
    toast("已调整",true);closeModal();
    supSub("items",_curSupplyCid); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}
  catch(e){err.textContent=e.message;}}

/* 调整日志行的两个维度单元格（供货/采购、弹窗历史/合同级日志/审计页共用）。
   ⚠️ 一行可只含数量、只含税率、或两者：按 is not None 判别，勿把 NULL 当 0。 */
function adjQtyCell(l){ return l.old_qty!=null ? `${fmt(l.old_qty)} → ${fmt(l.new_qty)}` : "—"; }
function adjTaxCell(l){ return l.old_tax_rate!=null ? `${(l.old_tax_rate*100).toFixed(2)}% → ${(l.new_tax_rate*100).toFixed(2)}%` : "—"; }

/* 在「调整」弹窗底部渲染该物资的数量/税率调整记录（时间/数量调整/税率调整/原因/调整人）。
   供货与采购共用；basePath 区分两套端点。 */
function fmtDt(s){
  if(!s) return "—";
  const d=new Date(s);
  if(isNaN(d.getTime())) return String(s);
  const p=n=>String(n).padStart(2,"0");
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
async function renderAdjHist(divId, itemId, basePath){
  const el=document.getElementById(divId);
  if(!el) return;
  try{
    const logs=await api(`${basePath}/items/${itemId}/adjustments?limit=500`);
    if(!logs || !logs.length){
      el.innerHTML=`<div class="muted u-mt16 u-fs12">暂无调整记录</div>`;
      return;
    }
    const rows=logs.map(l=>`<tr>
      <td class="qa-td">${fmtDt(l.adjusted_at)}</td>
      <td class="qa-td">${adjQtyCell(l)}</td>
      <td class="qa-td">${adjTaxCell(l)}</td>
      <td class="qa-td">${esc(l.reason||"—")}</td>
      <td class="qa-td">${esc(l.adjusted_by_username||"—")}</td>
    </tr>`).join("");
    el.innerHTML=`<div class="u-mt16 fw600 u-fs13 u-cink2">数量/税率调整记录（${logs.length}）</div>
      <table class="w100 u-bgf9 u-bcol u-mt6">
      <thead><tr >
      <th class="qa-th">时间</th><th class="qa-th">数量调整</th><th class="qa-th">税率调整</th>
      <th class="qa-th">原因</th><th class="qa-th">调整人</th></tr></thead>
      <tbody>${rows}</tbody></table>`;
  }catch(e){
    el.innerHTML=`<div class="muted u-mt16 u-fs12">调整记录加载失败</div>`;
  }
}
let _supMats = [];
let _selMid = 0;
// 弹窗打开时的「当前物资」（新增 = 候选首项；编辑 = 当前物资，停用时为明细快照占位）
let _supMatCur = null;
let _curSupplyCid = null;
let _supCanWrite = true;   // 当前供货合同可否写（详情渲染时由后端 can_write 回填；列表页恒 true）
let _curCats = [];        // 当前合同的分类树全量（含 parent_id，供明细级联下拉）
let _catAddFor = null;    // 分类页「添加子级」当前定位的父节点 {id, level}；id=0 表示顶级
function openImportSupplyItems(cid){
  openModal(`<div class="sec-title">导入供货明细（Excel）</div>
    <div class="muted u-fs12 u-mv6-10" >必须包含列：<b>设备名称</b>、<b>型号规格</b>、<b>单位</b>、<b>计划量</b>、<b>单价(不含税)</b>、<b>税率(%)</b>、<b>备注</b>。<b>「单位」必须与物料码的库存单位一致</b>（采购 / 供货 / 仓储同一口径；不一致的行会被拒绝并提示）。可选列（位于表格最左侧）：<b>一级分类</b>~<b>${CATE_LEVELS}级分类</b>（填写后随导入同步到该合同的「分类」主数据，仅新增不存在的项；超出 ${CATE_LEVELS} 级的分类列会被<b>直接拒绝并报错</b>，不会静默忽略）。<b>无需填写物资编码</b>——系统会按「设备名称 + 型号规格」自动匹配物资库已有物资并填码。<b>只有全部行都能匹配到唯一物资时才导入</b>；若有未匹配 / 匹配不唯一 / 数值非法，将生成「未匹配物资清单」供补全到物资库后重新导入。<b>同合同下「同一物资 + 同一各级分类组合」视为重复而跳过，分类组合不同的同一物资将作为独立明细导入。</b></div>
    <div class="d-flex u-row-mb u-mb10var" >
      <button class="sm" data-act="Common.exportXlsx" data-args="[&quot;/export/supply-items-template&quot;, &quot;供货明细导入模板.xlsx&quot;]">下载导入模板</button>
      <span class="muted u-fs12">（按模板填写后上传）</span>
    </div>
    <input type="file" id="imp_si_file" accept=".xlsx">
    <div class="u-mt12 u-row u-df" >
      <button class="sm" data-act="ContractSupply.importSupplyItems" data-write data-args="${escA(JSON.stringify([(cid)]))}">开始导入</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>
    <div id="imp_si_err" class="err"></div>`);
}
async function importSupplyItems(cid){
  const f=$("#imp_si_file").files[0];
  if(!f){$("#imp_si_err").textContent="请先选择 Excel 文件";return;}
  $("#imp_si_err").textContent="导入中…";
  try{
    const res=await apiFile("/supply-contracts/"+cid+"/items/import",f,"file");
    renderSupplyImportReport(res,cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#imp_si_err").textContent=e.message;}
}
function renderSupplyImportReport(r,cid){
  const tag=it=>it==="imported"?`<span class="pill ok">已导入</span>`
    : it==="duplicate"?`<span class="pill warn">重复</span>`
    : it==="unmatched"?`<span class="pill bad">未匹配</span>`
    : it==="ambiguous"?`<span class="pill bad">匹配不唯一</span>`
    : `<span class="pill bad">数值非法</span>`;
  const rows=(r.log||[]).map(it=>`<tr><td>${it.row}</td><td>${esc(it.material_code||'')}</td><td>${esc(it.name||'')}</td><td>${esc(it.spec||'')}</td><td>${tag(it.action)}</td><td class="muted u-fs12">${esc(it.reason||'')}</td></tr>`).join('');
  const tplBtn=r.template_b64?`<button class="sm" data-act="ContractSupply.downloadSupplyCodeTemplate">下载未匹配物资清单（补全到物资库后重新导入）</button>`:"";
  window.__supplyTpl=r.template_b64||null;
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
      ${r.synced_categories?`<div>同步分类：<b class="c-ok">${r.synced_categories}</b></div>`:""}
    </div>
    <div class="u-scroll u-mxh340" ><table><thead><tr><th>行号</th><th>匹配编码</th><th>名称</th><th>型号规格</th><th>结果</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="u-mt12 u-tags-wrap u-df" >
      ${r.imported?`<button class="sm" data-act="ContractSupply.doneSupSub" data-args="${escA(JSON.stringify(['items', (cid)]))}">完成并刷新明细</button>`:tplBtn+`<button class="ghost sm" data-act="ContractSupply.openImportSupplyItems" data-write data-args="${escA(JSON.stringify([(cid)]))}">重新选择文件</button>`}
    </div>`);
}
function downloadSupplyCodeTemplate(){
  const b64=window.__supplyTpl;
  if(!b64){toast("没有可用的未匹配清单");return;}
  try{
    const bin=atob(b64);
    const arr=new Uint8Array(bin.length);
    for(let i=0;i<bin.length;i++)arr[i]=bin.charCodeAt(i);
    const blob=new Blob([arr],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
    const a=document.createElement("a");
    a.href=URL.createObjectURL(blob);a.download="供货明细_未匹配物资清单.xlsx";
    document.body.appendChild(a);a.click();a.remove();
    URL.revokeObjectURL(a.href);
    toast("已开始下载未匹配物资清单",true);
  }catch(e){toast("下载失败："+e.message);}
}

/* ---------- 供货明细批量调整（基于导出 Excel，末列追加「调整后数量」） ---------- */
function openBatchAdjust(cid){
  openModal(`<div class="sec-title">批量调整供货明细（Excel）</div>
    <div class="muted u-fs12 u-mv6-10" >基于「导出Excel」的列，在<b>末列追加「调整后数量」</b>后导入：系统按<b>物资编码</b>匹配本合同明细，将「计划量」改为「调整后数量」并记入调整日志。<b>只有全部行的编码都在本合同、且调整后数量合法时才执行</b>；编码不存在 / 编码缺失 / 数量非法的行将阻止本次调整并列出。<b>「调整后数量」留空视为不调整、跳过</b>。</div>
    <div class="d-flex u-row-mb u-mb10var" >
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + '/export/supply-contracts/' + (cid) + '/adjust-template'), ('' + '供货明细_批量调整模板_' + (cid) + '.xlsx')]))}">下载批量调整模板</button>
      <span class="muted u-fs12">（基于导出清单，已预填当前计划量，改末列即可）</span>
    </div>
    <input type="file" id="imp_ba_file" accept=".xlsx">
    <div class="u-mt12">
      <label class="d-b u-mb4" >调整原因（本次所有项目的调整原因均使用此项）</label>
      <input id="imp_ba_reason" type="text" placeholder="请输入本次调整的原因" class="w100 u-bbb">
    </div>
    <div class="u-mt12 u-row u-df" >
      <button class="sm" data-act="ContractSupply.importBatchAdjust" data-write data-args="${escA(JSON.stringify([(cid)]))}">开始调整</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>
    <div id="imp_ba_err" class="err"></div>`);
}
async function importBatchAdjust(cid){
  const f=$("#imp_ba_file").files[0];
  if(!f){$("#imp_ba_err").textContent="请先选择 Excel 文件";return;}
  const reason=$("#imp_ba_reason").value.trim();
  $("#imp_ba_err").textContent="调整中…";
  try{
    const res=await apiFile("/supply-contracts/"+cid+"/items/adjust-batch",f,"file",{reason});
    renderBatchAdjustReport(res,cid);
    Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));
  }catch(e){$("#imp_ba_err").textContent=e.message;}
}
function renderBatchAdjustReport(r,cid){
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
      ${r.adjusted?`<button class="sm" data-act="ContractSupply.doneSupSub" data-args="${escA(JSON.stringify(['items', (cid)]))}">完成并刷新明细</button>`:`<button class="ghost sm" data-act="ContractSupply.openBatchAdjust" data-write data-args="${escA(JSON.stringify([(cid)]))}">重新选择文件</button>`}
    </div>`);
}

/* ---------- 计价申请 Excel 导入（实现已收敛到 pricing_apply.js，本页只留同名薄壳） ----------
 * 与上方「明细批量调整」的关键差异：本链路**不写库** —— 后端只把 Excel 解析成一份编辑值，
 * 共享层用 bulkFill 回填「本次申请数量」列，与用户在页面上逐行敲数字完全等价
 * （含「未保存更改」的绿色提示与「重置」按钮）。落库出口仍只有工具栏的「提交」。
 * ⚠️ 与 setPricing/resetPricing 同款薄壳，不要在本页再写第二份实现。
 */
function openPricingImport(cid){ return _pa.openImport(cid); }
async function importPricingApply(cid){ return _pa.runImport(cid); }

/* ---------- 追溯 ---------- */


function doneItems(){ closeModal(); renderItemsTable(_curSupplyData); }
function doneOrders(){ closeModal(); supSub('orders', _curSupplyCid); }
function doneArrivals(){ closeModal(); supSub('arrivals', _curSupplyCid); }

/** 「完成并刷新明细」：关弹窗后切回**物资明细**子页签，收 cid = 打开弹窗时那个合同 id。
 *  与 doneItems（只刷新当前表、不切页签）不同；与 doneOrders/doneArrivals 同构。
 *  为什么单独成函数（R-0043）：原写法是内联 onclick 里的**两条语句**
 *  （先 closeModal、再 supSub）—— 多语句处理器，委托层只能表达单次调用。 */
function doneSupSub(kind, cid){ closeModal(); supSub(kind, cid); }

/* ==================== P3 编辑边界（R-0231）：改，而不是删 ====================
   允许表**只在后端**（app/contract_rules.py，方案 §6.2）；本页只读两个下发字段：
     · 合同头 `status` / `has_downstream`
     · 明细   `edit_state`（draft / flowed / closed）
   ⚠️ **入口只对 draft 渲染**（不做「显示了再置灰」）：flowed / closed 的合同与明细
      根本没有「编辑」按钮 —— 它们要么走「调整」（数量/税率，留痕），要么新建。
      前端**不许自行重算**阈值（例如「已下单量 > 0 就算有下游」）：重算就是第二份口径。
   ⚠️ 提交时只发**真正改动**的字段：避免把界面上的旧值当成用户意图写回库。 */

// 合同编辑弹窗的「打开时快照」：只回传**真正改动**的字段（幂等放行由后端兜底，但别发脏值）。
let _ecCur = null;

/* 合同头编辑（**仅 draft 有入口**）。只放「允许表里有落点」的字段：
   客户 / 外部编号 / 备注。状态走既有「调整」弹窗；税率走「合同税率」子页；
   `sign_date`/`effective_date`/`expiry_date` 后端放行但本步不给 UI 落点（见方案 §6.2 注⑦）。 */
async function editSupplyContract(cid){
  let c=null, customers=[];
  try{ c=await api("/supply-contracts/"+cid); }catch(e){ toast("加载合同失败："+(e&&e.message||e)); return; }
  try{ customers=await apiAll("/supply-contracts/options/customers"); }
  catch(e){ toast("客户候选加载失败：" + ((e&&e.message)||"加载失败")); return; }
  // 0097（R-0232 复查）：当前客户若已停用（active=true 里没有它），补一个「已停用」占位项。
  // 否则 select 没有任何 selected ⇒ 浏览器默认选中第一项 ⇒ 只改备注也会把客户**静默换掉**。
  if(c.customer_id && !customers.some(x=>x.id===c.customer_id)){
    customers=[{id:c.customer_id, name:(c.customer_name||("客户 #"+c.customer_id))+"（已停用）"}, ...customers];
  }
  _ecCur=c;
  // 草稿 + 已有下游 ⇒ 主体仍锁定（其余字段照常）；这条与后端 ensure_contract_edit 同一判据。
  const subjDis = !!c.has_downstream;
  const custOpts = customers.map(x=>`<option value="${x.id}" ${x.id===c.customer_id?"selected":""}>${esc(x.name)}</option>`).join("");
  const hint = subjDis
    ? `<div class="muted u-fs12 u-mv6-10" >本合同已有下游单据：客户不可再换（历史单据挂在原客户上）；外部编号与备注可改。</div>`
    : "";
  openModal(`<div class="sec-title">编辑供货合同 ${esc(c.contract_no)}</div>
    ${hint}
    <label>客户</label><select id="ec_customer" ${subjDis?"disabled":""}>${custOpts}</select>
    <label>外部编号</label><input id="ec_ext" value="${escA(c.external_no||"")}" maxlength="120">
    <label>备注</label><input id="ec_remark" value="${escA(c.remark||"")}">
    <div id="ec_err" class="err"></div>
    <div class="u-mt14 u-row u-g8">
      <button class="sm" data-act="ContractSupply.saveSupplyContract" data-write data-args="${escA(JSON.stringify([(cid)]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}

async function saveSupplyContract(cid){
  const c=_ecCur; const err=$("#ec_err");
  if(!c){ err.textContent="页面已刷新，请重新打开"; return; }
  const val=id=>{ const el=$("#"+id); return el?el.value:""; };
  const disd=id=>{ const el=$("#"+id); return !!(el&&el.disabled); };
  const body={};
  if(!disd("ec_customer") && +val("ec_customer")!==c.customer_id) body.customer_id=+val("ec_customer");
  const ext=val("ec_ext").trim()||null;
  if(ext!==(c.external_no||null)) body.external_no=ext;
  const rm=val("ec_remark").trim()||null;
  if(rm!==(c.remark||null)) body.remark=rm;
  if(!Object.keys(body).length){ toast("没有需要保存的修改"); closeModal(); return; }
  // 乐观并发：带打开弹窗时的版本（后端不一致会 409，不静默覆盖别人的修改）。
  if(c.updated_at) body.expected_updated_at=c.updated_at;
  err.textContent="保存中…";
  try{
    await api("/supply-contracts/"+cid,{method:"PATCH",body:JSON.stringify(body)});
    toast("已保存",true); closeModal(); listSupply();
  }catch(e){ err.textContent=e.message; }
}

/* 已关闭合同「编辑基本信息」（2026-12-29 复核 H-07）：**仅开放备注**。
   后端 contract_rules 允许表对 closed 仍放行 备注 / 外部编号 / 三个日期，
   前端暂只放开备注（外部编号与日期不提供入口，避免关闭后合同关键信息被改）。 */
async function editClosedInfo(cid){
  let c=null;
  try{ c=await api("/supply-contracts/"+cid); }catch(e){ toast("加载合同失败："+((e&&e.message)||e)); return; }
  if(c.status!=="closed"){ toast("合同状态已变化，请刷新后再试"); return; }
  openModal(`<div class="sec-title">编辑基本信息 ${esc(c.contract_no)}</div>
    <div class="muted u-fs12 u-mv6-10">已关闭合同仅可更正备注；客户、状态、明细等保持只读。</div>
    <label>备注</label><textarea id="eci_remark" rows="3" maxlength="2000">${esc(c.remark||"")}</textarea>
    <div id="eci_err" class="err"></div>
    <div class="u-mt14 u-row u-g8">
      <button class="sm" data-act="ContractSupply.saveClosedInfo" data-args="${escA(JSON.stringify([(cid)]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function saveClosedInfo(cid){
  const el=$("#eci_remark"), err=$("#eci_err");
  if(!el||!err){ toast("页面已刷新，请重新打开"); return; }
  const remark=(el.value||"").trim()||null;
  err.textContent="保存中…";
  try{
    await api("/supply-contracts/"+cid,{method:"PATCH",body:JSON.stringify({remark})});
    closeModal(); toast("已保存",true); supplyDetail(cid);
  }catch(e){ err.textContent=e.message; }
}

// 分类级联的路径回填：按 cate1..cateN 的**文本**在树里逐级找同名节点（同步建树保证存在）。
// 找不到就停在上一级 —— 不静默清空已有值（清空 = 用户打开编辑就丢了分类）。
function _applyCatePath(cats, vals){
  let parent=0;
  for(let i=0;i<CATE_FIELDS.length;i++){
    const sel=document.getElementById("si_cate"+(i+1));
    if(!sel) break;
    const want=cateNorm(vals[i]);
    if(!want) break;
    const node=(cats||[]).find(c=>c.name===want && (c.parent_id||0)===parent);
    if(!node){
      // F2-01：存量分类文本已不在当前树（节点被删）⇒ 保留原值占位（选项文本=原文本，
      //   保存时 `_optText` 取到原文本 ⇒ 与 it[f] 相同 ⇒ 不进入 PATCH，编辑其它字段不丢分类）。
      if(want){
        const o=document.createElement("option");
        o.value="__keep__"; o.dataset.keep="1"; o.textContent=vals[i];
        sel.insertBefore(o, sel.firstElementChild);
        sel.value="__keep__";
      }
      break;
    }
    sel.value=String(node.id);
    sel.dispatchEvent(new Event("change"));  // 触发下一级填充（bindCateCascade 已绑定）
    parent=node.id;
  }
}

/* ⚠️ 明细编辑**不另写弹窗**：复用上面的 addSupplyItem(cid, taxRate, itemId)（同一个弹窗、
   同一份分类级联与判重预校验）。这里只保留「编辑」按钮的入口包装，保证 data-act 名字稳定。 */
function editSupItem(itemId){
  const c=_curSupplyData;
  const it=(c&&c.items||[]).find(x=>x.id===itemId);
  if(!it){ toast("明细已变化，请刷新后重试"); return; }
  if((it.edit_state||"draft")!=="draft"){ toast("该明细已有下游单据，不能直接编辑"); return; }
  return addSupplyItem(c.id, c.tax_rate||0.13, it.id);
}


  // ---------------------- v7：从库存确认到货（含待定「定履约」库存分支复用） ----------------------
  async function _buildStockArrivalHtml(cid, orderId) {
    let info;
    try { info = await api(`/supply-contracts/${cid}/stock-arrival-info?order_id=${orderId}`); }
    catch (e) { return { ok:false, msg: e.message || "加载失败" }; }
    window._stkInfo = info;
    window._stkMode = (info.tracking_mode === "serial") ? "serial" : "quantity";
    const today = global.todayStr();   // F2-04：本地日期（旧 toISOString 为 UTC，凌晨为昨天）
    if (window._stkMode === "quantity") {
      const whs = (info.warehouses || []).filter(w => Number(w.available) > 0);
      if (!whs.length) return { ok:false, msg:"没有可用库存：该物料在自有仓无余额或全部被供货预留" };
      const opts = whs.map(w => `<option value="${w.warehouse_id}">${esc(w.warehouse_name || ("仓#" + w.warehouse_id))}（可用 ${fmt(w.available)}${w.unit_cost != null ? "，均价 " + fmtMoney(w.unit_cost) : ""}）</option>`).join("");
      const html = `<div class="muted u-fs12 u-mb8">该物料按数量记账：确认后占用可用量（库存预留），库存不移动；剩余未到货 ${fmt(info.remaining)}。同一物料在不同仓库的均价可能不同，按选项显示的均价选择（有仓库权限时显示）。</div>
        <label>仓库</label><select id="stk_wh">${opts}</select>
        <label>到货数量</label><input id="stk_qty" type="number" step="0.0001" min="0" value="${Math.min(Number(info.remaining), Number(whs[0].available))}">
        <label>到货日期</label><input id="stk_date" type="date" value="${today}">
        <label>备注</label><input id="stk_remark" maxlength="200" placeholder="选填">
        <div id="stk_err" class="err"></div>
        <div class="d-flex u-g10 u-mt14"><span class="fx1"></span>
          <button class="ghost sm" data-act="Common.closeModal">取消</button>
          <button class="sm" data-act="ContractSupply.submitStockArrival" data-write data-args="${escA(JSON.stringify([(cid), (orderId)]))}">确认到货</button></div>`;
      return { ok:true, html };
    }
    let cands;
    try { cands = await api(`/supply-contracts/${cid}/stock-arrival-candidates?order_id=${orderId}`); }
    catch (e) { return { ok:false, msg: e.message || "加载失败" }; }
    if (!cands.length) return { ok:false, msg:"没有可选的实物码：需同物料、在库、且供货合同为空" };
    window._stkCands = cands;
    const whs = [...new Map(cands.map(a => [a.warehouse_id, a.warehouse_name || ("仓#" + a.warehouse_id)])).entries()];
    const whOpts = whs.map(([wid, name]) =>
      `<option value="${wid}">${esc(name)}（${cands.filter(a => a.warehouse_id === wid).length} 台可选）</option>`).join("");
    const html = `<div class="muted u-fs12 u-mb8">只选「同物料、在库、供货合同为空」的实物码；确认后码绑定本合同，库存不移动。同一物料不同实物码的入库成本可能不同，按所选码的实际成本（表内「成本」列）计入。</div>
      <label>仓库</label><select id="stk_wh" data-act="ContractSupply.renderStockAssets" data-ev="change">${whOpts}</select>
      <div id="stk_assets" class="u-mt8"></div>
      <label>到货日期</label><input id="stk_date" type="date" value="${today}">
      <label>备注</label><input id="stk_remark" maxlength="200" placeholder="选填">
      <div id="stk_err" class="err"></div>
      <div class="d-flex u-g10 u-mt14"><span class="fx1"></span>
        <button class="ghost sm" data-act="Common.closeModal">取消</button>
        <button class="sm" data-act="ContractSupply.submitStockArrival" data-write data-args="${escA(JSON.stringify([(cid), (orderId)]))}">确认到货</button></div>`;
    return { ok:true, html };
  }

  async function openStockArrival(cid, orderId) {
    window._stkCtx = { cid: cid, orderId: orderId, backTab: "arrivals" };
    const r = await _buildStockArrivalHtml(cid, orderId);
    if (!r.ok) return toast(r.msg, false);
    const title = window._stkMode === "quantity" ? "从库存确认到货（数量）" : "从库存确认到货";
    openModal(`<div class="sec-title">${title}</div>` + r.html, "660px");
    if (window._stkMode === "serial") renderStockAssets();
  }

  // ---------------------- 待定下单「定履约」：采购同物料 / 库存销售 同一入口 ----------------------
  async function openFulfillDialog(cid, orderId) {
    let c = (window._supplyContract && Number(window._supplyContract.id) === Number(cid)) ? window._supplyContract : null;
    if (!c) { try { c = await api("/supply-contracts/" + cid); } catch (e) { return toast("加载合同失败：" + ((e && e.message) || e)); } }
    const orders = window._supplyOrders || [];
    const o = orders.find(x => Number(x.id) === Number(orderId));
    if (!o) return toast("下单记录已变化，请刷新后重试");
    const it = (c.items || []).find(x => Number(x.id) === Number(o.item_id)) || {};
    if (!it.material_id) return toast("该供货明细未关联物资库，无法定履约");
    const qty = Number(o.qty || 0);
    if (!(qty > 0)) return toast("下单数量异常，无法定履约");
    window._ffCtx = { cid: Number(cid), orderId: Number(orderId), itemId: Number(o.item_id), materialId: Number(it.material_id), qty: qty, shipmentNo: o.shipment_no };
    _shipResetSrcRows();
    openModal(`<div class="sec-title">定履约 · ${esc(o.shipment_no || "")}</div>
      <div class="muted u-fs12 u-mb8">物资：${esc(it.material_code || "")} | ${esc(it.name || "")}${it.spec ? " | " + esc(it.spec) : ""} · 下单数量 ${fmt(qty)} · 当前履约方式：待定（先承诺、未定履约路径）</div>
      <label>履约方式（必选）</label>
      <select id="ff_mode" data-act="ContractSupply.onFulfillModeChange" data-ev="change">
        <option value="">— 请选择履约方式 —</option>
        <option value="purchase">采购同物料（选择采购合同，生成联动采购下单）</option>
        <option value="stock">库存销售（从现有库存确认到货）</option>
      </select>
      <input type="hidden" id="s_qty" value="${escA(String(qty))}">
      <div id="ff_purchase_box" class="u-dn u-mt8">
        <div class="field-label">对应采购合同（同物料，可多个；每个输入采购数量，合计须等于下单数量）</div>
        <div id="s_pitem_list" class="pitem-list u-col-gap"></div>
        <div id="s_pitem_total" class="muted u-sub-note u-dn"></div>
        <div id="s_pitem_hint" class="muted u-sub-note u-mt4var"></div>
        <div id="s_pitem_warn" class="err u-dn"></div>
        <div class="d-flex u-g10 u-mt10"><span class="fx1"></span>
          <button class="sm" data-act="ContractSupply.submitFulfillPurchase" data-write data-args="${escA(JSON.stringify([Number(cid), Number(orderId)]))}">确认转采购同物料</button>
        </div>
      </div>
      <div id="ff_stock_box" class="u-dn u-mt8"></div>
      <div id="ff_err" class="err"></div>`, "760px");
  }

  async function onFulfillModeChange() {
    const ctx = window._ffCtx; const sel = $("#ff_mode");
    if (!ctx || !sel) return;
    const mode = sel.value || "";
    const pbox = $("#ff_purchase_box"), sbox = $("#ff_stock_box"), err = $("#ff_err");
    if (err) err.textContent = "";
    if (pbox) pbox.classList.toggle("u-dn", mode !== "purchase");
    if (sbox) sbox.classList.toggle("u-dn", mode !== "stock");
    if (mode === "purchase") {
      if (pbox) pbox.dataset.loaded = "1";
      await loadPurchaseCandidates(ctx.itemId, [{ id: ctx.itemId, material: ctx.materialId }], ctx.cid);
      updatePurchaseSummary();
    } else if (mode === "stock") {
      if (sbox) sbox.innerHTML = '<div class="muted u-sub-note">— 加载中… —</div>';
      window._stkCtx = { cid: ctx.cid, orderId: ctx.orderId, backTab: "orders" };
      const r = await _buildStockArrivalHtml(ctx.cid, ctx.orderId);
      if (!r.ok) { if (sbox) sbox.innerHTML = `<div class="err">${esc(r.msg)}</div>`; return; }
      if (sbox) sbox.innerHTML = `<div class="field-label">库存销售 · 从现有库存确认到货</div>` + r.html;
      if (window._stkMode === "serial") renderStockAssets();
    }
  }

  async function submitFulfillPurchase(cid, orderId) {
    const ctx = window._ffCtx; const err = $("#ff_err");
    if (!ctx) return;
    _syncPurchRowsFromDom();
    const rows = [];
    for (let i = 0; i < _shipPurchRows.length; i++) {
      const r = _shipPurchRows[i]; const pid = Number(r.purchase_item_id) || 0; const q = parseFloat(r.qty);
      if (!pid && !(q > 0)) continue;
      if (!pid) { if (err) err.textContent = `第 ${i + 1} 行请选择采购合同`; return; }
      if (!(q > 0)) { if (err) err.textContent = `第 ${i + 1} 行请填写采购数量（大于 0）`; return; }
      const opt = _shipPurchOpts.find(x => Number(x.purchase_item_id) === pid);
      if (!opt) { if (err) err.textContent = `第 ${i + 1} 行采购合同不在可选范围，请重新选择`; return; }
      if (q > Number(opt.remaining_qty) + 1e-9) { if (err) err.textContent = `采购合同「${opt.contract_no}」未下单数量 ${fmt(opt.remaining_qty)}，第 ${i + 1} 行采购数量 ${fmt(q)} 超出该合同未下单数量`; return; }
      if (rows.some(x => x.purchase_item_id === pid)) { if (err) err.textContent = `同一采购合同不能重复选择（第 ${i + 1} 行）`; return; }
      rows.push({ purchase_item_id: pid, qty: q });
    }
    if (!rows.length) { if (err) err.textContent = "采购同物料必须至少选择一个采购合同并填写采购数量"; return; }
    const sum = rows.reduce((a, x) => a + x.qty, 0);
    if (Math.abs(sum - ctx.qty) > 1e-6) { if (err) err.textContent = `各采购合同下单数量合计 ${fmt(sum)} 与本次下单数量 ${fmt(ctx.qty)} 不一致，请调整各采购合同的下单数量`; return; }
    if (err) err.textContent = "提交中…";
    try {
      await api(`/supply-contracts/${cid}/shipments/${orderId}/convert-purchase`, { method: "POST", body: JSON.stringify({ purchase_allocations: rows }) });
      toast("已转为采购同物料，并生成联动采购下单", true);
      closeModal(); supSub("orders", cid);
      if (global.Kanban && Kanban.loadDashboard) Kanban.loadDashboard().catch(e => console.warn("看板刷新失败", e));
    } catch (e) { if (err) err.textContent = e.message; }
  }

  function renderStockAssets() {
    const box = $("#stk_assets"), sel = $("#stk_wh");
    if (!box || !sel) return;
    const wid = Number(sel.value);
    const rows = (window._stkCands || []).filter(a => Number(a.warehouse_id) === wid);
    box.innerHTML = `<div class="tbl-scroll"><table class="wide"><thead><tr>
      <th><input type="checkbox" data-act="ContractSupply.toggleStockAll" data-ev="change" data-args="[&quot;$checked&quot;]"></th>
      <th>实物码</th><th>厂商序列号</th><th>入库时间</th><th>成本</th></tr></thead><tbody>` +
      rows.map(a => `<tr><td><input type="checkbox"  value="${a.id}"></td>
        <td>${esc(a.asset_code)}</td><td>${esc(a.vendor_serial || "—")}</td>
        <td>${esc(fmtDt(a.inbound_at))}</td><td>${a.unit_cost == null ? "—" : fmtMoney(a.unit_cost)}</td></tr>`).join("") +
      `</tbody></table></div><div class="muted u-fs12 u-mt4">当前仓可选 ${rows.length} 台。</div>`;
  }

  // F2-03：inline 事件传 `$checked` 布尔（此前函数签名收 ev 且模板未传参 ⇒ ev undefined 恒抛错）
  function toggleStockAll(checked) {
    document.querySelectorAll("#stk_assets tbody input[type=checkbox]").forEach(x => { x.checked = !!checked; });
  }

  async function submitStockArrival(cid, orderId) {
    const err = $("#stk_err");
    const wid = Number($("#stk_wh").value);
    const d = $("#stk_date").value;
    if (!err) return;
    if (!d) { err.textContent = "请选择到货日期"; return; }
    let body;
    if (window._stkMode === "quantity") {
      const qty = Number($("#stk_qty").value);
      if (!(qty > 0)) { err.textContent = "请填写到货数量"; return; }
      body = { order_id: orderId, qty: qty, warehouse_id: wid, arrival_date: d,
        remark: ($("#stk_remark").value || "").trim() || null };
    } else {
      const ids = [...document.querySelectorAll("#stk_assets input[type=checkbox]:checked")].map(x => Number(x.value));
      if (!ids.length) { err.textContent = "请至少选择一个实物码"; return; }
      body = { order_id: orderId, asset_ids: ids, warehouse_id: wid, arrival_date: d,
        remark: ($("#stk_remark").value || "").trim() || null };
    }
    try {
      await api(`/supply-contracts/${cid}/stock-arrivals`, { method: "POST", body: JSON.stringify(body) });
      toast(window._stkMode === "quantity" ? "已确认到货并占用库存" : "已确认到货并绑定实物码", true);
      const backTab = (window._stkCtx && window._stkCtx.backTab) || "arrivals";
      closeModal();
      supSub(backTab, cid);
    } catch (e) { err.textContent = e.message; }
  }

  // ---------------------- v7 P4：转换记录（只读；写入入口已迁仓库组装/拆解页，D8=B） ----------------------
  async function openSkuConversions(cid) {
    let rows = [], c;
    try { [rows, c] = await Promise.all([api(`/supply-contracts/${cid}/sku-conversions`), api('/supply-contracts/' + cid)]); }
    catch (e) { return toast(e.message); }
    const names = Object.fromEntries((c.items || []).map(i => [i.id, (i.name || '') + ' ' + (i.spec || '')]));
    const body = (rows || []).map(r => `<tr>
      <td>${r.id}</td>
      <td>${esc(names[r.from_item_id] || ('#' + r.from_item_id))} → ${esc(names[r.to_item_id] || ('#' + r.to_item_id))}</td>
      <td>${fmt(r.from_qty)} → ${fmt(r.to_qty)}</td>
      <td>${r.status === 'voided' ? '已作废' : '已完成'}</td>
      <td>${r.voided_at ? esc(fmtDt(r.voided_at)) : '—'}</td>
    </tr>`).join('');
    openModal(`<div class="sec-title">转换记录（只读）</div>
      <div class="muted u-fs12 u-mb8">同合同 SKU 转换的写入/作废入口在「仓库管理 → 组装/拆解」。本页仅查看记录。</div>
      <div class="tbl-scroll"><table class="wide"><thead><tr><th>#</th><th>子件 → 成品</th><th>数量</th><th>状态</th><th>作废时间</th></tr></thead><tbody>
      ${body || '<tr><td colspan="5" class="muted">暂无转换记录</td></tr>'}</tbody></table></div>
      <div class="d-flex u-mt14"><span class="fx1"></span><button class="ghost sm" data-act="Common.closeModal">关闭</button></div>`, '760px');
  }

    /** 重新打开已关闭的供货合同（仅管理员；2026-12-28 H-07 口径 A）。成功后重渲染详情。 */
  async function reopenSupply(cid){
    const ok = await confirmOverlay("合同已关闭。重新打开后状态回到「执行中」，可继续下单/到货/收款等操作；本次操作会记入审计。", {okText:"重新打开"});
    if(!ok) return;
    try{
      await api(`/supply-contracts/${cid}/reopen`, {method:"POST"});
      toast("已重新打开（执行中）", true);
      supplyDetail(cid);
    }catch(e){ toast(e.message, false); }
  }
  global.ContractSupply = {
    reopenSupply,
    voidShipment,
    openSkuConversions,
    openStockArrival, renderStockAssets, toggleStockAll, submitStockArrival,
    openFulfillDialog, onFulfillModeChange, submitFulfillPurchase,
    openArrivalSources,
    voidTransfer,
    voidCollection,
    listSupply,
    onSearch,
    editSupplyContract,
    saveSupplyContract,
    editClosedInfo,
    saveClosedInfo,
    editSupItem,
    adjustSupplyStatus,
    saveSupplyStatus,
    delSupply,
    doDelSupply,
    delSupplyItem,
    onDelInput,
    doDelSupplyItem,
    addSupplyItem,
    bindCateCascade,
    bindMatCombo,
    fillSiFromMat,
    saveSupplyItem,
    refreshSupplyAmounts,
    refreshPurchaseAmounts,
    supplyDetail,
    siRowFields,
    setPricing,
    resetPricing,
    _pricingStats,
    openPricingImport,
    importPricingApply,
    openSubmitPricing,
    submitPricing,
    openLumpPricing,
    submitLumpPricing,
    showPricingApplyDetail,
    showCollectionShares,
    siCell,
    siPass,
    renderItemsTable,
    renderSiActiveFilters,
    openColVis,
    toggleColVis,
    openOrderColVis,
    toggleOrderColVis,
    openArrColVis,
    toggleArrColVis,
    colFltListHtml,
    openColFilter,
    refreshColFltList,
    toggleColFilter,
    colFltAll,
    clearColFilter,
    clearAllColFilters,
    closeColFilterPop,
    supSub,
    // 只读入口：当前供货合同 id。`_curSupplyCid` 是本 IIFE 内的词法变量、**不挂 window**
    // （见 supSub 上方注释），外部（e2e 的 page.evaluate / 控制台）够不到 → 走这个函数读。
    curSupplyCid: () => _curSupplyCid,
    showCatAdd,
    cancelCatAdd,
    saveCatChild,
    delCategory,
    catFold,
    catRetry,
    catFoldAll,
    catQ,
    saveTaxRate,
    newSupply,
    submitSupply,
    newShipment,
    onModeChange,
    loadSupplyOrders,
    onArriveOrderChange,
    checkArriveQty,
    setOrderRemain,
    checkOrderQty,
    loadPurchaseCandidates,
    loadStockSourceOptions,
    onPurchRowSelect, onPurchRowQty, addPurchRow, delPurchRow,
    onStockRowSelect, onStockRowQty, addStockSrcRow, delStockSrcRow,
    onPItemToggle,
    checkPurchaseQty,
    onShipQtyInput,
    onFulfillmentChange,
    submitShipment,
    validateArriveSerials,
    validatePurchaseArrivalSerials,
    editSerials,
    esValidate,
    esSave,
    editShipment,
    submitEditShipment,
    deleteShipment,
    deletePurchaseOrder,
    newTransfer,
    submitTransfer,
    renderTransferSerials,
    newCollection,
    collectionCap,
    onCollectionPricingApplyChange,
    submitCollection,
    adjustQty,
    submitAdjust,
    fmtDt,
    renderAdjHist,
    adjQtyCell,          // 调整日志「数量调整」单元格（采购侧/审计页共用）
    adjTaxCell,          // 调整日志「税率调整」单元格（采购侧/审计页共用）
    _adjBindDelta,       // 弹窗「调整量」实时计算（采购侧共用）
    openImportSupplyItems,
    importSupplyItems,
    renderSupplyImportReport,
    downloadSupplyCodeTemplate,
    openBatchAdjust,
    importBatchAdjust,
    renderBatchAdjustReport,
    doneItems, doneOrders, doneArrivals, doneSupSub
  };
})(window);
