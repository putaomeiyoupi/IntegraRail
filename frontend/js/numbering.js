(function (global) {
  'use strict';
let _ntRows = null;            // GET /numbering-templates 缓存（注册顺序 14 行）
let _ntLoading = null;         // 并发去重（横幅与页面可能同时首拉）
// 单据号类（与 app/numbering.py::TEMPLATE_DEFS 的 sub_doc=False 编码类互补）；
// 2026-10-17 补 PS（签收单号）——连同 0037 起漏登记的 CR（调试记录号）一并补回，
// 否则这两行会落进下方「编码」区（codeRows = 不在本清单的行）。
const NT_DOC_KEYS = ["SC","PC","SO","SA","TR","PS","PO","AR","RC","PY","CR"];  // 单据号 11 类
const NT_SUB_KEYS = ["SO","SA","TR","PS","PO","AR","RC","PY","CR"];            // 子单据：{CONTRACT} 槽可用（= 后端 sub_doc=True）
const NT_BANNER_LS = "ssr_nt_banner_closed";   // 横幅「不再提醒」localStorage 键
function _ntMono(s){ return `<code class="nt-code">${esc(s)}</code>`; }

async function ntFetch(force){
  if(_ntRows && !force) return _ntRows;
  if(_ntLoading) return _ntLoading;
  _ntLoading=(async()=>{ _ntRows=await api("/numbering-templates"); return _ntRows; })();
  try{ return await _ntLoading; } finally { _ntLoading=null; }
}

/* ---- 设置页（tab-numbering，仅管理员可见/可入） ---- */
async function renderNumberingPage(){
  const h=[`<div class="card"><div class="d-flex u-jcsb u-aic u-fww u-g8">
      <b class="u-fs15">编号规则</b>
      <span class="muted u-fs12">保存后立即对之后自动生成的编号生效；已有单号不变</span></div>`];
  h.push(`<div class="u-note fs12">
    格式槽位：
    <b>{PREFIX}</b> 本类固定前缀（系统内置，随类型固定，如 SC）·
    <b>{DATE:格式}</b> 服务器本地日期（strftime 写法，如 %Y%m%d；不写则默认 %Y%m%d）·
    <b>{CONTRACT}</b> 单据直接所属的合同号（仅子单据类型可用；🔴 CR 调试记录号例外：取<b>设备编号</b>，每台设备独立编号）·
    <b>{SEQ:位数}</b> 顺序号补零宽度 1~12，必须恰好一个（如 {SEQ:3} → 001）。<br>
    大小写规则：槽位名<b>不区分大小写</b>（{prefix} 与 {PREFIX} 等价，保存时自动规范为大写）；
    <b>槽位外的字面必须使用大写</b>——小写会造成单号大小写分裂（如 so-001 与 SO-001 会被视为同号），保存将被拒绝；
    {DATE:格式} 参数内的小写属于 strftime 指令、不算字面，日期格式本身区分大小写（%y=2 位年 / %Y=4 位年、%m=月 / %M=分）。<br>
    例：<b>{PREFIX}-{DATE:%Y%m}-{SEQ:4}</b> → SC-202609-0001</div>`);
  let rows; try{ rows=await ntFetch(); }catch(e){ $("#panel").innerHTML=h.join("")+`<div class="err">${esc(e.message)}</div>`; return; }
  const docRows=rows.filter(r=>NT_DOC_KEYS.indexOf(r.template_key)>=0);
  const codeRows=rows.filter(r=>NT_DOC_KEYS.indexOf(r.template_key)<0);
  const rowTpl=r=>`<tr>
      <td class="wsnp">${_ntMono(r.template_key)} <span class="muted u-fs12">${esc(r.label)}</span></td>
      <td>${_ntMono(r.format)}</td>
      <td class="wsnp">${r.is_default?`<span class="pill ok">默认</span>`:`<span class="pill warn">已自定义</span>`}</td>
      <td class="muted u-fs12 u-wn">${r.is_default?"—":Audit._dt(r.updated_at)}</td>
      <td class="wsnp"><button class="ghost sm" data-act="Numbering.openNtEdit" data-args="${escA(JSON.stringify([('' + (r.template_key))]))}">编辑</button></td></tr>`;
  const tbl=sec=>`<div class="tbl-scroll u-mv8-18"><table><thead><tr>
      <th>类型</th><th>当前格式</th><th>状态</th><th>最近修改</th><th></th></tr></thead>
      <tbody>${sec.map(rowTpl).join("")}</tbody></table></div>`;
  h.push(`<b class="u-fs13 u-cmuted">单据号（11 类，系统自动分配）</b>`);
  h.push(tbl(docRows));
  h.push(`<b class="u-fs13 u-cmuted">编码（3 类：客户 / 供应商 / 物资）</b>
    <span class="muted u-fs12">新增客户 / 供应商 / 物资时编码由系统按本规则自动分配，无需手填；已有记录不重新编排</span>`);
  h.push(tbl(codeRows));
  // 作废簿（0097 / R-0232 P2-6）：被作废/回收的编号台账，解释「为什么跳号」。
  h.push(`<div class="d-flex u-row-between u-aic u-mt14 u-mb8var">
      <b class="u-fs13 u-cmuted">作废簿（作废 / 已回收的编号）</b>
      <span class="muted u-fs12">已打印的号永不回收（宁可跳号）；此处列出作废与回收记录</span>
    </div>
    <div id="voided_ledger_box" class="muted u-fs12">加载中…</div>`);
  $("#panel").innerHTML=h.join("");
  _loadVoidedLedger();
}

async function _loadVoidedLedger(){
  const box=$("#voided_ledger_box"); if(!box) return;
  let rows;
  try{ rows=await api("/numbering-templates/voided-ledger?limit=50"); }
  catch(e){ box.innerHTML=`<span class="muted">作废簿加载失败：${esc(e.message)}</span>`; return; }
  if(!rows.length){ box.innerHTML=`<span class="muted">暂无作废 / 回收记录</span>`; return; }
  const statePill = s => s==="voided" ? `<span class="pill warn">作废</span>` : `<span class="pill ok">已回收</span>`;
  // 0104 / R-0247：补「作废时间 / 原因 / 操作人」—— 方案 P2-6 的四项要求到此齐了
  // （哪些号 / 何时 / 谁 / 为什么）。原因与操作人走单据表反查，查不到就不编造（显示 —）。
  box.innerHTML=`<div class="tbl-scroll"><table><thead><tr>
      <th>编号</th><th>类型</th><th>状态</th><th>作废原因</th><th>作废人</th><th>打印时间</th><th>回收/登记时间</th></tr></thead>
      <tbody>${rows.map(r=>`<tr>
        <td class="wsnp">${_ntMono(r.rendered_no)}</td>
        <td class="wsnp">${esc(r.template_key)}</td>
        <td>${statePill(r.state)}${r.voided_at?`<div class="muted u-fs12 u-wn">${Audit._dt(r.voided_at)}</div>`:""}</td>
        <td class="u-fs12">${r.void_reason?esc(r.void_reason):'<span class="muted">—</span>'}</td>
        <td class="wsnp u-fs12">${r.voided_by_name?esc(r.voided_by_name):'<span class="muted">—</span>'}</td>
        <td class="muted u-fs12 u-wn">${r.printed_at?Audit._dt(r.printed_at):"—"}</td>
        <td class="muted u-fs12 u-wn">${r.recycled_at?Audit._dt(r.recycled_at):(r.created_at?Audit._dt(r.created_at):"—")}</td>
      </tr>`).join("")}</tbody></table></div>
    <div class="muted u-fs12 u-mt6">仅显示最近 50 条（按登记时间倒序）</div>`;
}

async function openNtEdit(key){
  let rows; try{ rows=await ntFetch(); }catch(e){ toast("加载失败："+e.message); return; }
  const r=rows.find(x=>x.template_key===key); if(!r) return;
  const isSub=NT_SUB_KEYS.indexOf(key)>=0, isDoc=NT_DOC_KEYS.indexOf(key)>=0;
  // 示例必须由后端按「当前格式」实时渲染（sample 字段，含今天日期），保证与上方
  // 「当前格式」永远一致——不再前端硬编码 C-202609-0001（与默认 {PREFIX}{SEQ:3} 不符）。
  let tip="";
  if(isDoc&&!isSub) tip=`「${esc(r.label)}」为顶层单据，没有直接所属合同，不能使用 {CONTRACT} 槽位。`;
  // 🔴 2026-10-20（R-0209）：CR 的 {CONTRACT} 槽取**设备编号**而非合同号 ——
  //    每台设备独立编号（新记录形如 CR-QSH-2-001，该设备从 001 起算；此前的
  //    CR-xxx 全库拉通形式编号不变，新旧按字面前缀共存）。
  else if(key==="CR") tip=`「${esc(r.label)}」：{CONTRACT} 取<b>设备编号</b>——每台设备独立编号（新记录形如 CR-QSH-2-001，该设备从 001 起算；此前的 CR-xxx 旧形式编号不变）。`;
  else if(isSub) tip=`「${esc(r.label)}」为子单据：{CONTRACT} 取该单据直接所属合同号（供货子单据取供货合同号，采购子单据取采购合同号）。`;
  else tip=`「${esc(r.label)}」示例（按当前格式渲染）：${_ntMono(r.sample||"—")}`;
  if(key==="SO"||key==="SA") tip+="　⚠️ 供货下单（SO）与供货到货（SA）共用同一单号列，两者的格式必须能彼此区分，否则保存会被拒绝。";
  openModal(`<div class="sec-title">编辑${esc(r.label)}（${esc(r.template_key)}）</div>
    <div class="u-fs12 c-muted u-para u-lh18var u-m6-0-2var">当前格式：${_ntMono(r.format)}</div>
    <div class="u-fs12 c-muted u-lh18 u-mb2">${tip}</div>
    <label>新格式</label>
    <input id="nt_fmt" value="${escA(r.format)}" placeholder="{PREFIX}-{SEQ:3}" class="nt-fmt-input">
    <div id="nt_err" class="err"></div>
    <div class="u-mt14 u-row u-df">
      <button class="sm" data-act="Numbering.saveNtEdit" data-args="${escA(JSON.stringify([('' + (key))]))}">保存</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function saveNtEdit(key){
  const errEl=$("#nt_err"); if(!errEl) return;
  const v=$("#nt_fmt").value.trim();
  if(!v){ errEl.textContent="编号格式不能为空"; return; }
  if((v.split("{").length-1)!==(v.split("}").length-1)){ errEl.textContent="花括号不配对，请检查槽位写法（如 {SEQ:3}）"; return; }
  if((v.match(/\{SEQ:(\d+)\}/gi)||[]).length!==1){ errEl.textContent="必须且只能包含一个 {SEQ:n} 序号槽位（n 为 1~12 的补零位数）"; return; }
  const literal=v.replace(/\{([A-Za-z]+)(?::[^{}]*)?\}/g,"");
  if(/[a-z]/.test(literal)){ errEl.textContent="槽位外的字面部分请使用大写字母（小写会造成单号大小写分裂）"; return; }
  errEl.textContent="保存中…";
  try{
    const upd=await api("/numbering-templates/"+key,{method:"PUT",body:JSON.stringify({format:v})});
    const rows=await ntFetch(true);            // 服务端为准：刷新缓存（含 is_default/updated_at）；ntFetch 已返回最新对象，无需再合并
    closeModal();
    toast(`「${upd.label}」格式已更新：${upd.format}`,true);
    if(rows.some(x=>!x.is_default)) hideNumberingBanner();   // 已非全默认 → 撤下首登横幅
    await renderNumberingPage();   // 2026-12-28（走查 M-19）：保存后重绘列表，否则表格停在旧格式
  }catch(e){ errEl.textContent=e.message; }
}

/* ---- 首登横幅（管理员、可关闭、localStorage；全默认才出现） ---- */
function hideNumberingBanner(){ const el=document.getElementById("ntBanner"); if(el) el.remove(); }
function dismissNumberingBanner(){ try{ localStorage.setItem(NT_BANNER_LS,"1"); }catch(e){} hideNumberingBanner(); }
async function maybeShowNumberingBanner(){
  if(!isAdminUser()) return;
  try{ if(localStorage.getItem(NT_BANNER_LS)==="1") return; }catch(e){ return; }
  let rows=null; try{ rows=await ntFetch(); }catch(e){ return; }   // 拉取失败静默（横幅属提示性功能）
  if(!rows || !rows.length || rows.some(r=>!r.is_default)) return;  // 已自定义过 → 不再提示
  if(document.getElementById("ntBanner")) return;
  const mv=document.getElementById("mainView"); if(!mv) return;
  mv.insertAdjacentHTML("afterbegin",
    `<div id="ntBanner" class="d-flex nt-banner">
      <span class="fx1 u-cp"  data-act="App.switchTab" data-args="[&quot;numbering&quot;]">编号规则为系统默认，可在「编号规则」页自定义</span>
      <button class="ghost sm wsnp u-btn-info-ghost" data-act="App.switchTab" data-args="[&quot;numbering&quot;]">前往设置</button>
      <span title="关闭（不再提醒）" class="nt-close" data-act="Numbering.dismissNumberingBanner">×</span>
    </div>`);
}

/* ⑥ 编号规则（numbering_template_audit：格式变更审计） */

  global.Numbering = {
    _ntMono,
    ntFetch,
    renderNumberingPage,
    openNtEdit,
    saveNtEdit,
    hideNumberingBanner,
    dismissNumberingBanner,
    maybeShowNumberingBanner
  };
})(window);
