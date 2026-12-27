(function (global) {
  'use strict';
// 物资「各级分类」hover 浮动框（单例，挂 body）：显示指针所指 combo 候选项的分类路径。
// 位置默认在指针右下，越界自动翻到上方/左侧；无分类时显示「未设置」。
// ⚠️ 分类字段按**全局 CATE_FIELDS** 遍历（层级容量唯一真源见 common.js），且必须过 `cateNorm`：
//    物资候选/materials 直读 ORM 拼装，不经 `SupplyItemRead` 的归一化校验器，
//    历史脏值（占位文本 '（未选）'）会原样透出 ⇒ 前端这层兜底是必需的。
let __cateHoverEl=null;
function showCateHover(m,e){
  const parts=CATE_FIELDS.map(f=>cateNorm(m&&m[f])).filter(Boolean);
  const text=parts.length?("分类："+parts.join(" / ")):"分类：未设置";
  let el=__cateHoverEl;
  if(!el){
    el=document.createElement("div"); el.id="ssr_hover_cate";
    el.style.cssText="position:fixed;display:none;pointer-events:none;z-index:99999;background:var(--panel);color:var(--ink);border:1px solid var(--tip-line);border-radius:6px;padding:5px 9px;font-size:12px;line-height:1.45;max-width:340px;box-shadow:0 6px 18px rgba(15,23,42,.16);white-space:nowrap;overflow:hidden;text-overflow:ellipsis";
    document.body.appendChild(el); __cateHoverEl=el;
  }
  el.textContent=text; el.style.display="block";
  // 记录**锚点**（触发本次悬停的那个元素）：它一旦被面板重建销毁，提示框就没有意义了。
  // 由下面的全局 mousemove 兜底与 `App._showView` 收口共同判断（2026-10-25）。
  el.__anchor=(e && e.target && e.target.isConnected) ? e.target : null;
  let x=e.clientX+12, y=e.clientY+16;
  const r=el.getBoundingClientRect();
  if(y+r.height+10>window.innerHeight) y=e.clientY-r.height-10;
  if(x+r.width+10>window.innerWidth) x=window.innerWidth-r.width-10;
  if(x<4) x=4; if(y<4) y=4;
  el.style.left=x+"px"; el.style.top=y+"px";
}
function hideCateHover(){ const el=__cateHoverEl; if(el) el.style.display="none"; }

// 🔴 兜底隐藏（2026-10-25）：本提示框挂 `body`、**只靠调用方的 `mouseleave` 收起**。
//   而面板重建（轮询刷新 / 保存后重渲染 / 切页签）时 `mouseleave` **不会触发**
//   ⇒ 提示框留在屏幕上，内容还是已销毁那一行的分类路径（与列筛选浮层同一类缺陷）。
//    判据用「锚点是否还在 DOM 里」：`isConnected === false` 就说明那一行已经没了。
//    ⚠️ 只在鼠标移动时校验（`passive`，成本仅两次属性读取）——
//    覆盖"用户发现不对、动一下鼠标"的路径；"切页面"由 `_showView` 统一收口。
document.addEventListener("mousemove", ()=>{
  const el=__cateHoverEl;
  if(!el || el.style.display==="none") return;
  const a=el.__anchor;
  if(!a || !a.isConnected) hideCateHover();
}, { passive:true });
/* ---------- P2d-2：供需匹配段已删除（表随迁移 0007 DROP）；保留资金匹配与 hover 工具 ---------- */
// 资金匹配写入口判定：match:write（后端 POST/PUT/DELETE /payment-matches 与
// /payment-matches/auto 统一要求）。只读角色只能看列表，不能新建/改/删/自动匹配。
function _pmCanWrite(){ return !global.canPerm || global.canPerm("match:write"); }
let _pmPage = 1;
let _pmPs = (global.Pager ? global.Pager.size("payment_matches", 50) : 50);

/* ---------- 资金匹配 ---------- */
async function listPayMatch(reset){
  if (reset === true) _pmPage = 1;
  // 审计 P1-3：拉取失败给出可见提示（旧写法裸 await → 静默未处理拒绝）
  let list;
  // ⚠️ apiAll：/payment-matches 默认 limit=200，单页拉取会丢记录（2026-10-27 审计）
  try{ list=await apiAll("/payment-matches"); }
  catch(e){ toast("资金匹配加载失败："+(e&&e.message||e)); return; }
  if(global.Pager) _pmPage = Pager.clampPage(_pmPage, list.length, _pmPs);
  const pageRows = global.Pager ? Pager.slice(list, _pmPage, _pmPs) : list;
  let h=`<div class="card"><div class="d-flex u-row-between u-mb10var">
    <b>资金匹配（收款冲付款）</b>
    <span>${_pmCanWrite()?`<button data-act="Matching.autoPayMatch">⚡ 一键自动匹配</button> <button data-act="Matching.newPayMatch">+ 新建资金匹配</button>`:'<span class="muted u-fs12">只读（需要 match:write 才能新建/调整）</span>'}</span></div>
    <table><thead><tr><th>ID</th><th>收款（单号/甲方/金额）</th><th>付款（单号/供应商/金额）</th><th>匹配金额</th><th>说明</th><th>操作</th></tr></thead><tbody>`;
  if(!list.length)h+=`<tr><td colspan="6" class="muted">暂无资金匹配记录</td></tr>`;
  pageRows.forEach(m=>{h+=`<tr>
    <td>${m.id}</td>
    <td>${esc(m.collection.no||"")} / ${esc(m.collection.payer||"")} / ${fmtMoney(m.collection.amount||0)}</td>
    <td>${esc(m.payment.no||"")} / ${esc(m.payment.payee||"")} / ${fmtMoney(m.payment.amount||0)}</td>
    <td>${fmtMoney(m.matched_amount)}</td>
    <td>${esc(m.note||"")}</td>
    <td>${_pmCanWrite()?`<button class="sm" data-act="Matching.editPayMatch" data-args="${escA(JSON.stringify([(m.id), (m.matched_amount), (m.note||'')]))}">编辑</button> <button class="sm danger" data-act="Matching.delPayMatch" data-args="${escA(JSON.stringify([(m.id)]))}">删除</button>`:'<span class="muted u-fs12">—</span>'}</td>
  </tr>`;});
  h+=`</tbody></table><div id="pm_pager"></div></div>`;$("#panel").innerHTML=h;
  if(global.Pager) Pager.render($("#pm_pager"), {
    page: _pmPage, pageSize: _pmPs, total: list.length, storageKey: "payment_matches",
    onChange: function(v){ _pmPage=v.page; _pmPs=v.pageSize; listPayMatch(); },
  });
}
async function newPayMatch(){
  // F2-06：合同与收/付款全部 `apiAll` 翻页拉全（不再默认 limit=200 只到前 200 份合同），
  //   且各合同的收/付款并发取数（不再逐合同串行 N+1；单个合同失败不影响其余）。
  const [cs,pc]=await Promise.all([apiAll("/supply-contracts"),apiAll("/purchase-contracts")]);
  let collOpts="",payOpts="";
  const collLists = await Promise.all((cs||[]).map(c =>
    apiAll(`/supply-contracts/${c.id}/collections`).then(rows => ({c, rows})).catch(() => ({c, rows: []}))));
  const payLists = await Promise.all((pc||[]).map(c =>
    apiAll(`/purchase-contracts/${c.id}/payments`).then(rows => ({c, rows})).catch(() => ({c, rows: []}))));
  // F2-07：作废收款/付款不作为可匹配选项（后端 `POST /payment-matches` 亦拒绝作废记录）
  for(const {c, rows} of collLists){(rows||[]).filter(x=>!x.voided_at).forEach(x=>collOpts+=`<option value="${x.id}">${esc(c.contract_no)} | ${esc(x.collection_no)} | ${fmtMoney(x.amount)}</option>`);}
  for(const {c, rows} of payLists){(rows||[]).filter(x=>!x.voided_at).forEach(x=>payOpts+=`<option value="${x.id}">${esc(c.contract_no)} | ${esc(x.payment_no)} | ${fmtMoney(x.amount)}</option>`);}
  openModal(`<div class="sec-title">新建资金匹配</div>
    <label>收款记录</label><select id="pm_c">${collOpts}</select>
    <label>付款记录</label><select id="pm_p">${payOpts}</select>
    <label>匹配金额</label><input id="pm_a" type="number" step="0.01" value="1">
    <label>说明</label><input id="pm_n">
    <div id="pm_err" class="err"></div>
    <div class="u-mt14"><button data-act="Matching.submitPayMatch">保存</button></div>`);
}
async function submitPayMatch(){
  const body={collection_id:+$("#pm_c").value,payment_id:+$("#pm_p").value,matched_amount:+$("#pm_a").value,note:$("#pm_n").value.trim()};
  try{await api("/payment-matches",{method:"POST",body:JSON.stringify(body)});toast("已匹配",true);closeModal();listPayMatch(); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}catch(e){$("#pm_err").textContent=e.message;}
}
function editPayMatch(id,a,note){
  // F2-05：回填原备注，避免仅改金额时把说明静默清空
  openModal(`<div class="sec-title">修改资金匹配 #${id}</div>
    <label>匹配金额</label><input id="pm_a" type="number" step="0.01" value="${a}">
    <label>说明</label><input id="pm_n" value="${escA(note||"")}">
    <div id="pm_err" class="err"></div>
    <div class="u-mt14"><button data-act="Matching.submitPayMatchEdit" data-args="${escA(JSON.stringify([(id)]))}">保存</button></div>`);
}
async function submitPayMatchEdit(id){
  const body={matched_amount:+$("#pm_a").value,note:$("#pm_n").value.trim()};
  try{await api(`/payment-matches/${id}`,{method:"PUT",body:JSON.stringify(body)});toast("已更新",true);closeModal();listPayMatch();}catch(e){$("#pm_err").textContent=e.message;}
}
async function delPayMatch(id){
  if(!(await confirmDialog(`确定删除资金匹配 #${id} 吗？此操作不可撤销。`)))return;
  try{await api(`/payment-matches/${id}`,{method:"DELETE"});toast("已删除",true);listPayMatch(); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}catch(e){toast(e.message,false);}
}
async function autoPayMatch(){
  if(!(await confirmDialog("将按收款/付款顺序自动冲抵未匹配金额，确定继续？")))return;
  try{const r=await api("/payment-matches/auto",{method:"POST"});toast(`自动匹配完成，新增 ${r.created} 条`,true);listPayMatch(); Kanban.loadDashboard().catch(e=>console.warn("看板刷新失败",e));}catch(e){toast(e.message,false);}
}

/* ---------- 往来单位 ---------- */

  global.Matching = {
    showCateHover,
    hideCateHover,
    listPayMatch,
    newPayMatch,
    submitPayMatch,
    editPayMatch,
    submitPayMatchEdit,
    delPayMatch,
    autoPayMatch
  };
})(window);
