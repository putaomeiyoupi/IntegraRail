(function (global) {
  'use strict';
// 分页（2026-10-27）：客户端分页（listParties 用 apiAll 拉全，突破 1000 条上限）。
// 两张表各自独立页码/每页条数；搜索改为**内存过滤后重绘 tbody**（不再用 data-q 逐行 u-dn 切换），
// 这样过滤集与分页总数一致，且重绘不碰输入框 ⇒ 不丢焦点/输入法。
let _ptCusAll = [], _ptSupAll = [];
let _ptCusPage = 1, _ptSupPage = 1;
let _ptPsCus = (global.Pager ? global.Pager.size("parties_customer", 50) : 50);
let _ptPsSup = (global.Pager ? global.Pager.size("parties_supplier", 50) : 50);
// 写入口判定：party:write（后端 /customers、/suppliers、/materials、/party-addresses
// 的写端点统一要求该码）。只读角色（sales/purchase/viewer 均只有 party:read）只看不改。
// 前端只做入口显隐，硬拦截仍在后端。
function _ptCanWrite(){ return !global.canPerm || global.canPerm("party:write"); }
// 2026-12-28（走查 L-01）：同名提示。往来单位名称**不做硬唯一**（同名主体可能确为不同公司），
// 但同名极易混淆 ⇒ 新建/改名撞上已有同名（含已停用行）时先二次确认。
function _sameNameOther(list, name, selfId){
  const key = String(name || "").trim().toLowerCase();
  if(!key) return null;
  return (list || []).find(x => Number(x.id) !== Number(selfId || 0)
    && String(x.name || "").trim().toLowerCase() === key) || null;
}
function _ptQStr(o){
  return [o.code, o.name, o.contact, o.phone, o.address]
    .map(v => String(v == null ? "" : v)).join(" ").toLowerCase();
}
function _ptFiltered(all){
  const kw = (window.__ptQuery || "").toLowerCase();
  return kw ? all.filter(o => _ptQStr(o).indexOf(kw) >= 0) : all;
}
function _ptRowsHtml(list, isCus){
  const form = isCus ? "openCustomerForm" : "openSupplierForm";
  const del = isCus ? "delCustomer" : "delSupplier";
  const act = isCus ? "activateCustomer" : "activateSupplier";
  // 0097（R-0232 / DEC-3）：主数据「删除」= 停用（行保留、编码不回收）。
  // 停用行：名称带「已停用」标记，操作按钮换「启用」；在用行按钮文案「停用」。
  const canW = _ptCanWrite();
  return list.map(o => {
    const off = (o.is_active === false);
    const nameCell = off ? `${esc(o.name)} <span class="muted u-fs12">（已停用）</span>` : esc(o.name);
    const btn = !canW ? ""
      : off ? `<button class="ghost sm" data-act="Parties.${act}" data-args="${escA(JSON.stringify([(o.id)]))}">启用</button>`
      : `<button class="sm u-btn-bad" data-act="Parties.${del}" data-args="${escA(JSON.stringify([(o.id)]))}">停用</button>`;
    const editBtn = canW ? ` <button class="ghost sm" data-act="Parties.${form}" data-args="${escA(JSON.stringify([(o.id)]))}">编辑</button>` : "";
    const paType = isCus ? "customer" : "supplier";
    return `<tr data-q="${esc(_ptQStr(o))}"><td>${esc(o.code)}</td><td>${nameCell}</td><td>${esc(o.contact)}</td><td>${esc(o.phone)}</td><td class="wsnp"><button class="ghost sm" data-act="Parties.openAddressBook" data-args="${escA(JSON.stringify([paType, (o.id)]))}">地址簿</button>${editBtn} ${btn}</td></tr>`;
  }).join("");
}
function _ptEmptyRow(text){
  return `<tr><td colspan="5" class="muted u-tac u-p18">${text}</td></tr>`;
}
function renderPartyTables(){
  const cus = _ptFiltered(_ptCusAll), sup = _ptFiltered(_ptSupAll);
  if (global.Pager) {
    _ptCusPage = Pager.clampPage(_ptCusPage, cus.length, _ptPsCus);
    _ptSupPage = Pager.clampPage(_ptSupPage, sup.length, _ptPsSup);
  }
  const cusPage = global.Pager ? Pager.slice(cus, _ptCusPage, _ptPsCus) : cus;
  const supPage = global.Pager ? Pager.slice(sup, _ptSupPage, _ptPsSup) : sup;
  const ct = $("#pt_cus_tbody");
  if (ct) ct.innerHTML = cus.length ? _ptRowsHtml(cusPage, true) : _ptEmptyRow(window.__ptQuery ? "无匹配记录" : "暂无客户");
  const st = $("#pt_sup_tbody");
  if (st) st.innerHTML = sup.length ? _ptRowsHtml(supPage, false) : _ptEmptyRow(window.__ptQuery ? "无匹配记录" : "暂无供应商");
  if (global.Pager) {
    Pager.render($("#pt_cus_pager"), {
      page: _ptCusPage, pageSize: _ptPsCus, total: cus.length, storageKey: "parties_customer",
      onChange: function (v) { _ptCusPage = v.page; _ptPsCus = v.pageSize; renderPartyTables(); },
    });
    Pager.render($("#pt_sup_pager"), {
      page: _ptSupPage, pageSize: _ptPsSup, total: sup.length, storageKey: "parties_supplier",
      onChange: function (v) { _ptSupPage = v.page; _ptPsSup = v.pageSize; renderPartyTables(); },
    });
  }
  const hint = $("#pt_q_hint");
  if (hint) {
    const raw = window.__ptQuery || "";
    hint.textContent = raw ? `「${raw}」匹配：客户 ${cus.length} 条 / 供应商 ${sup.length} 条` : "";
  }
}

// 统一模糊查找：一个入口同时过滤「客户」「供应商」两张表，匹配 编码/名称/联系人/电话/地址。
// 就地过滤已加载数据集（不额外请求后端）；查询词存 window.__ptQuery，listParties 重渲染后自动重放。
function onPartySearch(){
  const el=$("#pt_q"); if(!el) return;
  window.__ptQuery=el.value.trim();
  applyPartyFilter();
}
function applyPartyFilter(){
  // 搜索词变化 = 过滤集变化 ⇒ 两表都回第 1 页，然后整体重绘 tbody + 分页条
  _ptCusPage = 1; _ptSupPage = 1;
  renderPartyTables();
}
async function listParties(){
  // 审计 P1-3：拉取失败给出可见提示（旧写法整页静默空白）
  let cs, ss;
  // ⚠️ apiAll：/customers、/suppliers 默认 limit=200（原代码传 limit=1000 仍属硬上限），
  //    单页拉取会让超出的往来单位静默消失（2026-10-27 审计）。拉全后由 Pager 客户端分页。
  try{ [cs,ss]=await Promise.all([apiAll("/customers"),apiAll("/suppliers")]); }
  catch(e){ toast("往来单位加载失败："+(e&&e.message||e)); return; }
  _ptCusAll = Array.isArray(cs) ? cs : [];
  _ptSupAll = Array.isArray(ss) ? ss : [];
  // 渲染层不再二次排序：后端 /customers、/suppliers 已用 _code_natural_order 自然序返回
  window.__cusMap={};_ptCusAll.forEach(c=>window.__cusMap[c.id]=c);
  window.__supMap={};_ptSupAll.forEach(s=>window.__supMap[s.id]=s);
  let h=`<div class="card">
    <div class="u-mb10">
      <input id="pt_q" class="w100 u-bbb" type="text" autocomplete="off" placeholder="统一模糊查找：编码 / 名称 / 联系人 / 电话 / 地址（客户 + 供应商）" data-act="Parties.onPartySearch" data-ev="input">
      <div id="pt_q_hint" class="muted u-fs12 u-mt4"></div>
    </div>
    <div class="d-flex u-row-between u-mb8var">
      <div class="sec-title u-m0">客户（甲方）</div>
      ${_ptCanWrite()?`<button class="sm" data-act="Parties.openCustomerForm">+ 新增客户</button>`:""}
    </div>
    <table class="pt-table"><thead><tr><th>编码</th><th>名称</th><th>联系人</th><th>电话</th><th>操作</th></tr></thead><tbody id="pt_cus_tbody">`;
  h+=`</tbody></table>
    <div id="pt_cus_pager"></div>
    <div class="d-flex u-row-between u-mt14 u-mb8var">
      <div class="sec-title u-m0">供应商</div>
      ${_ptCanWrite()?`<button class="sm" data-act="Parties.openSupplierForm">+ 新增供应商</button>`:""}
    </div>
    <table class="pt-table"><thead><tr><th>编码</th><th>名称</th><th>联系人</th><th>电话</th><th>操作</th></tr></thead><tbody id="pt_sup_tbody">`;
  h+=`</tbody></table>
    <div id="pt_sup_pager"></div></div>`;$("#panel").innerHTML=h;
  // 重渲染后重放既有查询词（新增/编辑/删除会重建列表）；表格与分页条由 renderPartyTables 统一绘制
  if(window.__ptQuery){ const el=$("#pt_q"); if(el) el.value=window.__ptQuery; }
  renderPartyTables();
}

async function delCustomer(id){
  const c=window.__cusMap[id];
  // 0097：DELETE = 停用（DEC-3 一律停用、不物理删、编码永不回收）
  openModal(`<div class="sec-title">停用客户</div>
    <div class="muted u-mv10-14">确定停用客户「${esc(c?c.name:'')}」（${esc(c?c.code:'')}）吗？停用后从下拉候选消失，编码不复用；历史合同与物资历史不受影响，可随时重新启用。</div>
    <div class="d-flex u-g8">
      <button class="sm u-btn-bad" data-act="Parties.doDelCustomer" data-args="${escA(JSON.stringify([(id)]))}">停用</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function doDelCustomer(id){
  try{ await api("/customers/"+id,{method:"DELETE"}); toast("客户已停用"); closeModal(); listParties(); }
  catch(e){ toast("停用失败："+e.message); closeModal(); }
}
async function activateCustomer(id){
  try{ await api("/customers/"+id+"/activate",{method:"POST"}); toast("客户已启用"); listParties(); }
  catch(e){ toast("启用失败："+e.message); }
}
async function delSupplier(id){
  const s=window.__supMap[id];
  openModal(`<div class="sec-title">停用供应商</div>
    <div class="muted u-mv10-14">确定停用供应商「${esc(s?s.name:'')}」（${esc(s?s.code:'')}）吗？停用后从下拉候选消失，编码不复用；历史合同不受影响，可随时重新启用。</div>
    <div class="d-flex u-g8">
      <button class="sm u-btn-bad" data-act="Parties.doDelSupplier" data-args="${escA(JSON.stringify([(id)]))}">停用</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>`);
}
async function doDelSupplier(id){
  try{ await api("/suppliers/"+id,{method:"DELETE"}); toast("供应商已停用"); closeModal(); listParties(); }
  catch(e){ toast("停用失败："+e.message); closeModal(); }
}
async function activateSupplier(id){
  try{ await api("/suppliers/"+id+"/activate",{method:"POST"}); toast("供应商已启用"); listParties(); }
  catch(e){ toast("启用失败："+e.message); }
}
function openCustomerForm(id){
  const c = (id && window.__cusMap) ? window.__cusMap[id] : null;
  // 批 2-A：编码由后端在保存时分配——新增弹窗不再显示编码行/不做前端取号；
  // 编辑时仅只读展示既有编码供参考（编码不在请求体中提交，PATCH 不携带即保持不变）。
  const codeRow = c ? `<label>客户编码（自动生成，不可修改）</label><input value="${esc(c.code)}" disabled>` : "";
  openModal(`<div class="sec-title">${c?"编辑客户":"新增客户"}</div>
    ${codeRow}
    <label>名称<span class="u-cbad2">*</span></label><input id="cu_name" value="${c?esc(c.name):''}">
    <label>联系人</label><input id="cu_contact" value="${c?esc(c.contact||''):''}">
    <label>电话</label><input id="cu_phone" value="${c?esc(c.phone||''):''}">
    <label>地址</label><input id="cu_address" value="${c?esc(c.address||''):''}">
    <button class="u-mt14" data-act="Parties.submitCustomer" data-args="${escA(JSON.stringify([(c?id:0)]))}">保存</button><div id="cu_err" class="err"></div>`);
}
async function submitCustomer(id){
  const body={
    name:$("#cu_name").value.trim(),
    contact:$("#cu_contact").value.trim()||null,
    phone:$("#cu_phone").value.trim()||null,
    address:$("#cu_address").value.trim()||null,
  };
  if(!body.name){$("#cu_err").textContent="名称必填";return;}
  const dupCus = _sameNameOther(_ptCusAll, body.name, id);
  if(dupCus){
    const ok = await confirmOverlay(
      `已存在同名客户「${dupCus.name}」（编码 ${dupCus.code}${dupCus.is_active===false?'，已停用':''}）。\n` +
      `同名会造成记录混淆；若确为不同主体，建议在名称中加以区分。仍要保存吗？`);
    if(!ok) return;
  }
  try{
    if(id){await api(`/customers/${id}`,{method:"PATCH",body:JSON.stringify(body)});}
    else{await api("/customers",{method:"POST",body:JSON.stringify(body)});}
    toast("已保存",true);closeModal();listParties();
  }catch(e){$("#cu_err").textContent=e.message;}
}
function openSupplierForm(id){
  const s = (id && window.__supMap) ? window.__supMap[id] : null;
  // 批 2-A：编码由后端在保存时分配——新增弹窗不再显示编码行/不做前端取号；
  // 编辑时仅只读展示既有编码供参考（编码不在请求体中提交，PATCH 不携带即保持不变）。
  const codeRow = s ? `<label>供应商编码（自动生成，不可修改）</label><input value="${esc(s.code)}" disabled>` : "";
  openModal(`<div class="sec-title">${s?"编辑供应商":"新增供应商"}</div>
    ${codeRow}
    <label>名称<span class="u-cbad2">*</span></label><input id="su_name" value="${s?esc(s.name):''}">
    <label>联系人</label><input id="su_contact" value="${s?esc(s.contact||''):''}">
    <label>电话</label><input id="su_phone" value="${s?esc(s.phone||''):''}">
    <label>地址</label><input id="su_address" value="${s?esc(s.address||''):''}">
    <button class="u-mt14" data-act="Parties.submitSupplier" data-args="${escA(JSON.stringify([(s?id:0)]))}">保存</button><div id="su_err" class="err"></div>`);
}
async function submitSupplier(id){
  const body={
    name:$("#su_name").value.trim(),
    contact:$("#su_contact").value.trim()||null,
    phone:$("#su_phone").value.trim()||null,
    address:$("#su_address").value.trim()||null,
  };
  if(!body.name){$("#su_err").textContent="名称必填";return;}
  const dupSup = _sameNameOther(_ptSupAll, body.name, id);
  if(dupSup){
    const ok = await confirmOverlay(
      `已存在同名供应商「${dupSup.name}」（编码 ${dupSup.code}${dupSup.is_active===false?'，已停用':''}）。\n` +
      `同名会造成记录混淆；若确为不同主体，建议在名称中加以区分。仍要保存吗？`);
    if(!ok) return;
  }
  try{
    if(id){await api(`/suppliers/${id}`,{method:"PATCH",body:JSON.stringify(body)});}
    else{await api("/suppliers",{method:"POST",body:JSON.stringify(body)});}
    toast("已保存",true);closeModal();listParties();
  }catch(e){$("#su_err").textContent=e.message;}
}

  // ===================== 地址簿（0108 / P2） =====================
  // 交互：往来单位列表 → 行内「地址簿」→ 弹窗内增删改与设默认。
  // 口径：删除 = 停用（历史单据通过外键引用地址，物理删会被 RESTRICT 拦）；
  //       停用时后端会一并清 is_default，否则「每主体一个默认」的唯一索引位被占用。
  let _paParty = null;   // {type:'customer'|'supplier', id, name}
  let _paRows = [];      // 当前主体的地址（弹窗内缓存，避免每次操作都重取）

  async function openAddressBook(type, pid){
    const map = type === "customer" ? window.__cusMap : window.__supMap;
    const p = (map || {})[pid] || {};
    _paParty = { type: type, id: pid, name: p.name || ("#" + pid) };
    await reloadAddressBook();
  }

  async function reloadAddressBook(){
    const q = _paParty.type === "customer"
      ? "customer_id=" + encodeURIComponent(_paParty.id)
      : "supplier_id=" + encodeURIComponent(_paParty.id);
    try{ _paRows = await api("/party-addresses?" + q); }
    catch(e){ _paRows = []; toast("地址簿加载失败：" + (e && e.message || e)); }
    renderAddressBook();
  }

  function renderAddressBook(){
    const rows = _paRows || [];
    const body = rows.length ? rows.map(a => {
      const off = a.is_active === false;
      const tag = (a.is_default ? ' <span class="pill ok">默认</span>' : '')
        + (off ? ' <span class="muted u-fs12">（已停用）</span>' : '');
      const ops = !_ptCanWrite() ? '<span class="muted u-fs12">只读</span>'
        : off
        ? `<button class="ghost sm" data-act="Parties.enableAddress" data-args="${escA(JSON.stringify([(a.id)]))}">启用</button>`
        : `<button class="ghost sm" data-act="Parties.openAddressForm" data-args="${escA(JSON.stringify([(a.id)]))}">编辑</button>`
          + (a.is_default ? '' : ` <button class="ghost sm" data-act="Parties.setDefaultAddress" data-args="${escA(JSON.stringify([(a.id)]))}">设默认</button>`)
          + ` <button class="ghost sm u-btn-bad" data-act="Parties.disableAddress" data-args="${escA(JSON.stringify([(a.id)]))}">停用</button>`;
      return `<tr><td>${esc(a.label)}${tag}</td><td>${esc(a.address)}</td>`
        + `<td>${esc(a.contact || "—")}</td><td>${esc(a.phone || "—")}</td><td class="wsnp">${ops}</td></tr>`;
    }).join('') : `<tr><td colspan="5" class="muted u-tac u-p18">${_ptCanWrite() ? "还没有地址，先新增一条（首条会自动成为默认）" : "还没有地址"}</td></tr>`;
    openModal(`<div class="sec-title">地址簿 · ${esc(_paParty.name)}</div>
      <div class="muted u-fs12 u-mb10">地址簿用于记录往来单位的联系/收货地址，供对照查询；下单与移交不再引用地址簿，单据上的收货信息请在制单时直接填写。</div>
      <table><thead><tr><th>标签</th><th>地址</th><th>联系人</th><th>电话</th><th>操作</th></tr></thead><tbody>${body}</tbody></table>
      <div class="d-flex u-g8 u-mt12">
        ${_ptCanWrite()?`<button class="sm" data-act="Parties.openAddressForm" data-args="${escA(JSON.stringify([0]))}">+ 新增地址</button>`:""}
        <button class="ghost sm" data-act="closeModal">关闭</button>
      </div>`, "820px");
  }

  function openAddressForm(aid){
    const a = (aid ? (_paRows || []).find(x => x.id === aid) : null) || {};
    const isNew = !aid;
    openModal(`<div class="sec-title">${isNew ? "新增地址" : "编辑地址"}</div>
      <div class="d-flex u-g10 u-fww">
        <label class="d-flex u-g6 u-aic">标签 <input id="pa_label" class="u-w160" maxlength="40" value="${escA(a.label || "收货地址")}" placeholder="收货地址 / 注册地 / 开票地"></label>
        <label class="d-flex u-g6 u-aic">联系人 <input id="pa_contact" class="u-w160" maxlength="50" value="${escA(a.contact || "")}"></label>
        <label class="d-flex u-g6 u-aic">电话 <input id="pa_phone" class="u-w160" maxlength="40" value="${escA(a.phone || "")}"></label>
      </div>
      <div class="d-flex u-g10 u-mt10">
        <label class="d-flex u-g6 u-aic fx1">地址 <input id="pa_addr" class="w100" maxlength="255" value="${escA(a.address || "")}" placeholder="省 / 市 / 区 / 街道门牌"></label>
      </div>
      <label class="d-flex u-g6 u-aic u-mt10 wsnp"><input type="checkbox" class="libtag-ck u-wauto" id="pa_default"${a.is_default ? " checked" : ""}> 设为该${_paParty.type === "customer" ? "客户" : "供应商"}的默认地址</label>
      <div class="muted u-fs12 u-mt6">每个往来单位需保留一个默认地址：当前默认地址不能直接取消勾选；要更换请到地址簿把另一条设为默认。停用默认地址时系统会自动把另一条启用地址升为默认。</div>
      <div class="u-mt12 d-flex u-g8">
        <button class="sm" data-act="Parties.submitAddress" data-args="${escA(JSON.stringify([(aid || 0)]))}">保存</button>
        <button class="ghost sm" data-act="Parties.openAddressBookBack">返回</button>
      </div>`, "820px");
  }

  async function submitAddress(aid){
    const label = ($("#pa_label").value || "").trim() || "收货地址";
    const address = ($("#pa_addr").value || "").trim();
    if(!address){ toast("请填写地址"); return; }
    const body = {
      label: label, address: address,
      contact: ($("#pa_contact").value || "").trim() || null,
      phone: ($("#pa_phone").value || "").trim() || null,
      is_default: $("#pa_default").checked,
    };
    try{
      if(aid){ await api("/party-addresses/" + aid, {method:"PATCH", body: JSON.stringify(body)}); }
      else{
        body[_paParty.type === "customer" ? "customer_id" : "supplier_id"] = _paParty.id;
        await api("/party-addresses", {method:"POST", body: JSON.stringify(body)});
      }
      toast("已保存", true);
      await reloadAddressBook();
    }catch(e){ toast("保存失败：" + (e && e.message || e)); }
  }

  async function setDefaultAddress(aid){
    try{ await api("/party-addresses/" + aid, {method:"PATCH", body: JSON.stringify({is_default:true})});
      toast("已设为默认", true); await reloadAddressBook(); }
    catch(e){ toast("设置失败：" + (e && e.message || e)); }
  }

  async function disableAddress(aid){
    try{ await api("/party-addresses/" + aid, {method:"DELETE"});
      toast("已停用", true); await reloadAddressBook(); }
    catch(e){ toast("停用失败：" + (e && e.message || e)); }
  }

  async function enableAddress(aid){
    try{ await api("/party-addresses/" + aid, {method:"PATCH", body: JSON.stringify({is_active:true})});
      toast("已启用", true); await reloadAddressBook(); }
    catch(e){ toast("启用失败：" + (e && e.message || e)); }
  }

  function openAddressBookBack(){ renderAddressBook(); }

  // F6-11：登出复位（auth.logout 调用）—— 清查询词/分页/名称索引/地址簿缓存（跨账号残留）。
  function reset() {
    _ptCusAll = []; _ptSupAll = [];
    _ptCusPage = 1; _ptSupPage = 1;
    _paParty = null; _paRows = [];
    window.__ptQuery = "";
    window.__cusMap = {}; window.__supMap = {};
    const q = document.getElementById("pt_q");
    if (q) q.value = "";
  }

  global.Parties = {
    reset,
    listParties,
    onPartySearch,
    applyPartyFilter,
    delCustomer,
    doDelCustomer,
    // F6-03（2026-12-27）：停用行「启用」按钮 data-act="Parties.activateCustomer / activateSupplier" ——
    //   这两个函数必须在导出表里，否则 inline_events 解析不到目标、点击无任何反应（停用后无法恢复）。
    activateCustomer,
    delSupplier,
    doDelSupplier,
    activateSupplier,
    openCustomerForm,
    submitCustomer,
    openSupplierForm,
    submitSupplier,
    openAddressBook,
    openAddressForm,
    submitAddress,
    setDefaultAddress,
    disableAddress,
    enableAddress,
    openAddressBookBack
  };
})(window);
