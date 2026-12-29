(function (global) {
  'use strict';
let _audit = { tab:"perm", page:1, ct:"", act:"", ownerType:"", cform:"supply", cid:0, ntKey:"", uaAct:"", uaQ:"", uaGrant:false, maTool:"", maActor:"", maPlain:"", mrTool:"", mrOutcome:"", mrActor:"", sgAct:"", sgActor:"", sgStage:"", box:"#um_audit" };
const AUDIT_TABS = [
  ["perm","权限变更"],["rounding","舍入补差"],["printlog","打印日志"],
  ["pricing","计价申请"],["qtyadj","数量调整"],["taxadj","税率调整"],["ntpl","编号规则"],
  ["usradmin","用户管理"],["mcpaudit","MCP检索"],["mcpread","MCP数据读取"],["stgaudit","调试阶段"],["archive","归档设置"],
];
function _ctName(t){ return t==="purchase"?"采购":"供货"; }
function _dt(s){ return global.fmtDt(s,true)||"—"; }
function _auditBar(hasNext){
  const p=_audit;
  return `<div class="u-mt10 u-row-center u-df u-gap10">
    <button class="ghost sm" ${p.page<=1?"disabled":""} data-act="Audit.auditPage" data-args="${escA(JSON.stringify([(p.page-1)]))}">上一页</button>
    <span class="muted u-fs12">第 ${p.page} 页（每页 20 条）</span>
    <button class="ghost sm" ${hasNext?"":"disabled"} data-act="Audit.auditPage" data-args="${escA(JSON.stringify([(p.page+1)]))}">下一页</button>
  </div>`;
}
function auditPage(pg){ _audit.page=pg; renderAuditCenter(); }
function _auditEmpty(){ return `<div class="muted u-tac u-py30">暂无记录</div>`; }

/** 渲染整页（内部页签行 + 内容区）。
 *
 *  ⚠️ **容器由调用方指定**：本页 2026-09-26 从「合同管理 → 审计查询」页签**迁入
 *     「用户管理 → 审计查询」子页签**（使用者要求，位置在「权限模板」左侧）
 *     ⇒ 现在渲染进 `#um_audit`（由 `users.js::setSubTab` 传入）。
 *     传入后记在 `_audit.box` 上 —— 之后切内部页签 / 翻页都只调本函数**且不传参**，
 *     仍须写回同一个容器（不记的话会退回默认值、渲染到别的页面去）。
 *  ⚠️ 容器不存在时**直接返回**，不静默改渲染到 `#panel`：那会变成"在用户管理页上把
 *     合同管理的主面板写掉"，是本项目最典型的一类隐性错渲染。 */
async function renderAuditCenter(sel){
  if(sel) _audit.box = sel;
  const tab=_audit.tab;
  const root=$( _audit.box );
  if(!root) return;
  root.innerHTML=`<div class="card">
    <div class="d-flex u-row-mb u-fww u-gap12 u-mb14var">
      <b class="u-fs15">审计查询</b>
      <span class="pm-tabs">${AUDIT_TABS.map(t=>`<span class="pm-tab ${t[0]===tab?"on":""}" data-act="Audit.setAuditTab" data-args="${escA(JSON.stringify([('' + (t[0]))]))}">${t[1]}</span>`).join("")}</span>
    </div>
    <div id="auditSub"></div>
  </div>`;
  if(tab==="perm")return renderAuditPerm();
  if(tab==="rounding")return renderAuditRounding();
  if(tab==="printlog")return renderAuditPrintLog();
  if(tab==="pricing")return renderAuditPricing();
  if(tab==="qtyadj")return renderAuditQtyAdj();
  if(tab==="taxadj")return renderAuditTaxAdj();
  if(tab==="ntpl")return renderAuditNtpl();
  if(tab==="usradmin")return renderAuditUsrAdmin();
  if(tab==="mcpaudit")return renderAuditMcpSearch();
  if(tab==="mcpread")return renderAuditMcpRead();
  if(tab==="stgaudit")return renderAuditStageAudit();
  if(tab==="archive")return renderAuditArchive();
}
function setAuditTab(t){ _audit.tab=t; _audit.page=1; renderAuditCenter(); }

/** 2026-12-28（走查 L-06）：跨模块引导 —— 打印管理页「打印记录」→ 用户管理 → 审计查询 → 打印日志。 */
function openPrintLog(){
  _audit.tab = "printlog"; _audit.page = 1;
  if(global.App && global.App.showUserManage) global.App.showUserManage();
  if(global.Users && global.Users.setSubTab) global.Users.setSubTab("audit");
  else renderAuditCenter("#um_audit");
}

/* ① 权限变更（contract_permission_audit） */
async function renderAuditPerm(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.ct) qs.set("contract_type",p.ct);
  if(p.act) qs.set("action",p.act);
  let rows=[]; try{ rows=await api("/audits/contract-permissions?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const actMap={grant:"授予",revoke:"撤销",cascade_delete:"级联删除"};
  const effMap={grant:"授权",deny:"拒绝"};
  // ⚠️ 三个来源值**都还在产生**（2026-09-26 复核，勿"清理"）：
  //    matrix       ← 用户管理 → ③ 资源授权 → 合同级段（users_acl.js）
  //    contract_tab ← 合同详情页的「权限」subtab（users.js::contractAclTab，**不随任何页签撤除而消失**）
  //    api          ← 直接调 `/contract-permissions/apply` 的脚本/外部调用
  //  ⚠️ `R-0142 ⑤` 当初的前提是「独立页签撤除 ⇒ `contract_tab` 不再产生」——该前提**不成立**
  //    （详情页 subtab 一直在传它）。故本映射**不得**删 `contract_tab`。
  const srcMap={matrix:"权限矩阵",contract_tab:"合同页",api:"接口"};
  const head=`<div class="pf-row">
      <label for="audit_perm_ct">合同类型</label><select id="audit_perm_ct" data-act="Audit.permCt" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.ct===""?"selected":""}>全部</option>
        <option value="supply" ${p.ct==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${p.ct==="purchase"?"selected":""}>采购合同</option></select>
      <label for="audit_perm_act">动作</label><select id="audit_perm_act" data-act="Audit.permAct" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.act===""?"selected":""}>全部</option>
        ${Object.entries(actMap).map(([k,v])=>`<option value="${k}" ${p.act===k?"selected":""}>${v}</option>`).join("")}
      </select>
    </div>`;
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>操作人</th><th>被操作人</th><th>合同类型</th><th>合同ID</th><th>权限码</th><th>动作</th><th>效果</th><th>来源</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td>${_dt(r.created_at)}</td><td>${esc(r.actor_name||r.actor_id)}</td><td>${esc(r.target_user_name||r.target_user_id)}</td>
        <td>${_ctName(r.contract_type)}</td><td>${r.contract_id}</td><td>${esc(r.permission_code)||"—"}</td>
        <td>${actMap[r.action]||esc(r.action)}</td><td>${effMap[r.effect]||esc(r.effect)||"—"}</td><td>${srcMap[r.source]||esc(r.source)||"—"}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}

/* ② 舍入补差（rounding_adjustments） */
async function renderAuditRounding(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.ownerType) qs.set("owner_type",p.ownerType);
  let rows=[]; try{ rows=await api("/audits/rounding-adjustments?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const head=`<div class="pf-row">
      <label for="audit_rounding_owner">合同类型</label><select id="audit_rounding_owner" data-act="Audit.roundingOwnerType" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.ownerType===""?"selected":""}>全部</option>
        <option value="supply" ${p.ownerType==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${p.ownerType==="purchase"?"selected":""}>采购合同</option></select>
    </div>`;
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>合同类型</th><th>合同ID</th><th>明细ID</th><th>合同总额</th><th>明细合计</th><th>补差</th><th>调整后</th><th>触发人</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td>${_dt(r.created_at)}</td><td>${_ctName(r.owner_type)}</td><td>${r.owner_id}</td><td>${r.line_id}</td>
        <td>${fmtMoney(r.total_amount)}</td><td>${fmtMoney(r.lines_sum)}</td>
        <td><span class="pill ${Number(r.diff)<0?"bad":Number(r.diff)>0?"ok":""}">${fmtMoney(r.diff)}</span></td>
        <td>${fmtMoney(r.adjusted_amount)}</td><td>${esc(r.creator||"—")}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}

/* ③ 打印日志（print_logs，复用 GET /print/logs） */
async function renderAuditPrintLog(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const form=p.cform==="purchase"?"purchase":"supply";
  let list; try{ list=await _auditContracts(); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const opts=list.map(c=>`<option value="${c.id}" ${c.id===p.cid?"selected":""}>${esc(c.contract_no)} ${esc(c.customer_name||c.supplier_name||"")}</option>`).join("");
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.cid){ qs.set("contract_type",form); qs.set("contract_id",p.cid); }
  let rows=[]; try{ rows=await api("/print/logs?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const head=`<div class="pf-row">
      <label for="audit_print_cform">合同类型</label><select id="audit_print_cform" data-act="Audit.printLogCform" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="supply" ${form==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${form==="purchase"?"selected":""}>采购合同</option></select>
      <label>合同</label><select data-act="Audit.printLogCid" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="0">— 请选择 —</option>${opts}</select>
    </div>`;
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>合同类型</th><th>合同ID</th><th>打印内容</th><th>单号 / 条数</th><th>二维码内容</th><th>打印人</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td>${_dt(r.created_at)}</td><td>${_ctName(r.contract_type)}</td><td>${r.contract_id}</td>
        <td>${esc(r.print_content)}</td><td title="${escA(r.batch_no||"")}">${r.record_count>1 ? `（${r.record_count} 条合打）` : (esc(r.record_no)||"—")}</td>
        <td class="u-ellip u-mxw220" title="${escA(r.qr_content)}">${esc(r.qr_content)}</td>
        <td>${esc(r.creator)||"—"}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}

/* ④ 计价申请（pricing_applies / purchase_pricing_applies） */
async function _auditContracts(){
  const p=_audit;
  const form=p.cform==="purchase"?"purchase":"supply";
  const list=await apiAll(`/${form}-contracts`);   // F5-08：合同下拉拉全（不再只到前 200 份）
  if(p.cid && !list.some(c=>c.id===p.cid)) p.cid=0;
  return list;
}
async function renderAuditPricing(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const form=p.cform==="purchase"?"purchase":"supply";
  let list; try{ list=await _auditContracts(); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const opts=list.map(c=>`<option value="${c.id}" ${c.id===p.cid?"selected":""}>${esc(c.contract_no)} ${esc(c.customer_name||c.supplier_name||"")}</option>`).join("");
  let body="";
  if(p.cid){
    const rows=await apiAll(`/${form}-contracts/${p.cid}/pricing-applies`).catch(()=>[]);
    if(rows.length){
      body=`<table><thead><tr><th>时间</th><th>计价期数</th><th>计价日期</th><th>项目数</th><th>金额(不含税)</th><th>含税金额</th><th>提交人</th></tr></thead><tbody>`+
        rows.map(r=>`<tr><td>${_dt(r.created_at)}</td><td>${esc(r.period)}</td><td>${esc(r.apply_date)||"—"}</td><td>${r.count}</td>
          <td>${fmtMoney(r.amount_no_tax)}</td><td>${fmtMoney(r.amount_with_tax)}</td><td>${esc(r.creator)||"—"}</td></tr>`).join("")+
        `</tbody></table>`;
    } else { body=_auditEmpty(); }
  } else { body=`<div class="muted u-tac u-py30">请先选择合同</div>`; }
  box.innerHTML=`<div class="pf-row">
      <label for="audit_pricing_cform">合同类型</label><select id="audit_pricing_cform" data-act="Audit.pricingCform" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="supply" ${form==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${form==="purchase"?"selected":""}>采购合同</option></select>
      <label>合同</label><select data-act="Audit.pricingCid" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="0">— 请选择 —</option>${opts}</select>
    </div>`+body;
}

/* ⑤ 数量调整（supply/purchase_qty_adjustments 的数量维度，复用 _loadQtyAdjustList）
   ⑥-B 税率调整（同一张审计表的税率维度，2026-10-17 新增页签，复用 _loadTaxAdjustList）——
   两个页签共用合同类型/合同选择状态（p.cform/p.cid），与计价申请页签同款口径。 */
async function renderAuditQtyAdj(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const form=p.cform==="purchase"?"purchase":"supply";
  let list; try{ list=await _auditContracts(); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const opts=list.map(c=>`<option value="${c.id}" ${c.id===p.cid?"selected":""}>${esc(c.contract_no)} ${esc(c.customer_name||c.supplier_name||"")}</option>`).join("");
  let body="";
  if(p.cid){
    // 🔴 审计 P4-2（2026-10-03 修复）：`print.js` 是**懒加载**的（`app.js:131`，
    //   仅进「打印模板管理」tab 时才下载）⇒ 用户**没先进过**那个页面时
    //   全局 `Print` 是 `undefined` ⇒ `Print._loadQtyAdjustList(...)` 抛
    //   **同步 TypeError**（读 undefined 的属性）⇒ 该 `.catch(()=>[])` **接不住**
    //   ⇒ 整个「打印日志」页签渲染中断、**且不显示任何错误**（白屏/半截表格）。
    //   ⚠️ 与 P1-4 同款问题（懒加载失败要有可见提示），此处是「懒加载压根没发生」。
    // ⇒ 显式先确保模块已加载，并在拿不到时给可见提示而非静默。
    try{ await global.lazyLoad("/ui/js/print.js"); }
    catch(e){ box.innerHTML=`<div class="err">打印模块加载失败，请刷新后重试（${esc(e.message||"")}）</div>`; return; }
    let recs;
    try{ recs=await Print._loadQtyAdjustList(p.cid, form); }
    catch(e){ recs=[]; box.innerHTML=`<div class="err">数量调整记录加载失败：${esc(e.message||e)}</div>`; return; }
    if(recs.length){
      body=`<table><thead><tr><th>时间</th><th>设备名称</th><th>规格</th><th>原数量</th><th>新数量</th><th>原因</th><th>调整人</th></tr></thead><tbody>`+
        recs.map(r=>`<tr><td>${_dt(r.data.created_at)}</td><td>${esc(r.data.name)}</td><td>${esc(r.data.spec)||"—"}</td>
          <td>${esc(r.data.old_qty)}</td><td>${esc(r.data.new_qty)}</td><td>${esc(r.data.reason)||"—"}</td>
          <td>${esc(r.data.adjusted_by)||"—"}</td></tr>`).join("")+
        `</tbody></table>`;
    } else { body=_auditEmpty(); }
  } else { body=`<div class="muted u-tac u-py30">请先选择合同</div>`; }
  box.innerHTML=`<div class="pf-row">
      <label for="audit_qty_cform">合同类型</label><select id="audit_qty_cform" data-act="Audit.qtyAdjCform" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="supply" ${form==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${form==="purchase"?"selected":""}>采购合同</option></select>
      <label>合同</label><select data-act="Audit.qtyAdjCid" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="0">— 请选择 —</option>${opts}</select>
    </div>`+body;
}

/* ⑥-B 税率调整审计（2026-10-17）：与 ⑤ 数量调整同表不同维度。
   一行调整可只改税率、只改数量、或两者同改 ⇒ 本页签只列含税率维度的行
   （old_tax_rate 非空，由 Print._loadTaxAdjustList 过滤）。 */
async function renderAuditTaxAdj(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const form=p.cform==="purchase"?"purchase":"supply";
  let list; try{ list=await _auditContracts(); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const opts=list.map(c=>`<option value="${c.id}" ${c.id===p.cid?"selected":""}>${esc(c.contract_no)} ${esc(c.customer_name||c.supplier_name||"")}</option>`).join("");
  let body="";
  if(p.cid){
    // 与 ⑤ 同款：print.js 懒加载，未加载过时显式确保并给可见提示（P4-2 教训）。
    try{ await global.lazyLoad("/ui/js/print.js"); }
    catch(e){ box.innerHTML=`<div class="err">打印模块加载失败，请刷新后重试（${esc(e.message||"")}）</div>`; return; }
    let recs;
    try{ recs=await Print._loadTaxAdjustList(p.cid, form); }
    catch(e){ recs=[]; box.innerHTML=`<div class="err">税率调整记录加载失败：${esc(e.message||e)}</div>`; return; }
    if(recs.length){
      const _pct=v=>v==null?"—":(v*100).toFixed(2)+"%";
      body=`<table><thead><tr><th>时间</th><th>设备名称</th><th>规格</th><th>原税率</th><th>新税率</th><th>原因</th><th>调整人</th></tr></thead><tbody>`+
        recs.map(r=>`<tr><td>${_dt(r.data.created_at)}</td><td>${esc(r.data.name)}</td><td>${esc(r.data.spec)||"—"}</td>
          <td>${_pct(r.data.old_tax_rate)}</td><td>${_pct(r.data.new_tax_rate)}</td><td>${esc(r.data.reason)||"—"}</td>
          <td>${esc(r.data.adjusted_by)||"—"}</td></tr>`).join("")+
        `</tbody></table>`;
    } else { body=_auditEmpty(); }
  } else { body=`<div class="muted u-tac u-py30">请先选择合同</div>`; }
  box.innerHTML=`<div class="pf-row">
      <label for="audit_tax_cform">合同类型</label><select id="audit_tax_cform" data-act="Audit.taxAdjCform" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="supply" ${form==="supply"?"selected":""}>供货合同</option>
        <option value="purchase" ${form==="purchase"?"selected":""}>采购合同</option></select>
      <label>合同</label><select data-act="Audit.taxAdjCid" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="0">— 请选择 —</option>${opts}</select>
    </div>`+body;
}
function taxAdjCform(v){_audit.cform=v;_audit.cid=0;renderAuditTaxAdj();}
function taxAdjCid(v){_audit.cid=Number(v)||0;renderAuditTaxAdj();}

/* ================= 编号规则（2026-09-02 批 1：设置页 + 首登横幅 + 审计二级菜单⑥） ================= */
async function renderAuditNtpl(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  let kinds=[]; try{ kinds=await Numbering.ntFetch(); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const opts=kinds.map(k=>`<option value="${k.template_key}" ${p.ntKey===k.template_key?"selected":""}>${esc(k.template_key)} · ${esc(k.label)}</option>`).join("");
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.ntKey) qs.set("template_key",p.ntKey);
  let rows=[]; try{ rows=await api("/audits/numbering-templates?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const head=`<div class="pf-row">
      <label>编号类型</label><select data-act="Audit.ntplKey" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="">全部</option>${opts}</select>
      <span class="muted u-fs12">编号格式的每次修改记录（append-only，不可删改）</span>
    </div>`;
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>操作人</th><th>类型</th><th>旧格式</th><th>新格式</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td class="wsnp">${_dt(r.created_at)}</td><td>${esc(r.actor_name||r.actor_id)}</td>
        <td class="wsnp">${Numbering._ntMono(r.template_key)}</td><td>${Numbering._ntMono(r.old_format)}</td><td>${Numbering._ntMono(r.new_format)}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}


/* ⑦ 用户管理操作审计（user_admin_audit，审计 P2-#2）
 * 建号 / 改权 / 重置密码 / 签发 MCP 令牌 / 删号 全程留痕。
 * ⚠️ 「被操作账号」列一律取 target_username（快照）而非 target_user_id：
 *    账号被删后 id 会被 DB 置空（FK ON DELETE SET NULL），只有快照还能显示是谁。 */
async function renderAuditUsrAdmin(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const actMap={create_user:"建号",update_user:"改资料/权限",reset_password:"重置密码",
                issue_mcp_token:"签发MCP令牌",delete_user:"删号"};
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.uaAct) qs.set("action",p.uaAct);
  if(p.uaQ) qs.set("target_username",p.uaQ);
  // R-0146 B2：「仅看提权」必须在**后端**筛 —— 本地过滤只能覆盖当前这一页（20 条），会漏。
  if(p.uaGrant) qs.set("only_admin_grant","true");
  let rows=[]; try{ rows=await api("/audits/user-admin?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  // ⚠️ 那枚复选框的 `libtag-ck u-wauto` 必须挂在 **input 本身**（本仓约定，另 10 处都这么写）：
  //    全局 `input,select,textarea{width:100%}`（index.css:184）会把复选框撑成整行宽 —— 实测它宽 61px、
  //    而 label 盒也只有 61px ⇒ 文字「仅看提权」被挤出盒外、**正好叠在右边的「被操作账号」上**
  //    （2026-09-26 使用者截图里那串「仅看提权账号」就是两串文字叠印）。已知坑，见 commissioning.js:692。
  //    ⚠️ 别改成 `<label class="libtag-ck">`（类挂错元素 ⇒ 复选框宽度就没人管了）。
  //    ⚠️ 本注释**不能**写进下面的模板字符串里：那里用反引号包类名会**截断字符串**（本项目踩过）。
  //
  // ⚠️⚠️ 下面两条是使用者**第二轮**反馈（同一枚复选框）踩出来的，**都是静默失败**：
  //  ① `data-args` 里写 `"$el.checked"` ⇒ **它不是合法令牌**！`inline_events.readArgs` 的令牌表只有
  //     `$el` / `$value` / `$checked` / `$id` / `$event` / `$attr:x` / `$qs:x`，且**只在字符串全等时替换**
  //     ⇒ `"$el.checked"` 被**原样当字符串传下去** ⇒ `usrAdminGrant` 收到非空字符串 ⇒ `!!v` **恒为 true**
  //     ⇒ **勾上就再也取消不掉**（实测点击序列 False → True → **True**）。正确令牌 = `$checked`。
  //  ② `label` 必须带 `d-flex u-aic` —— 否则 label 内是 **inline 布局**，复选框按
  //     `vertical-align:baseline` 对齐 ⇒ 复选框中心比文字中心高 **1.5px**
  //     （实测 ck.cy=227 / 文字 cy=228.5，窄 1067 与宽 1440 两个视口完全一致）
  //     ⇒ 观感就是「文字没有与复选框中间对齐」。改成 flex+center 后实测差值 = **0**（同一套量法）。
  const head=`<div class="pf-row">
      <label for="audit_user_admin_act">动作</label><select id="audit_user_admin_act" data-act="Audit.usrAdminAct" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.uaAct===""?"selected":""}>全部</option>
        ${Object.entries(actMap).map(([k,v])=>`<option value="${k}" ${p.uaAct===k?"selected":""}>${v}</option>`).join("")}
      </select>
      <label class="d-flex u-aic"><input type="checkbox" class="libtag-ck u-wauto" ${p.uaGrant?"checked":""}
        data-act="Audit.usrAdminGrant" data-ev="change" data-args="[&quot;$checked&quot;]">仅看提权</label>
      <label>被操作账号</label><input id="uaQ" value="${escA(p.uaQ)}" placeholder="按用户名搜索（含已删账号）" class="u-w200">
      <button class="ghost sm" data-act="Audit.usrAdminSearch">查询</button>
      <span class="muted u-fs12">管理动作不可删改；账号删除后仍可按用户名快照追溯</span>
    </div>`;
  const _detail = (r)=>{
    const d=r.detail||{};
    if(r.action==="create_user")return `权限 ${(d.permissions||[]).length} 项 · ${d.is_active?"启用":"停用"}`;
    if(r.action==="update_user"){
      const ch=(d.changed||[]).map(k=>_uaField(k)).join("、")||"—";
      let extra="";
      if((d.changed||[]).indexOf("is_active")>=0) extra=`（启用 ${d.before.is_active?"是":"否"} → ${d.after.is_active?"是":"否"}）`;
      else if((d.changed||[]).indexOf("permissions")>=0) extra=`（权限 ${(d.before.permissions||[]).length} → ${(d.after.permissions||[]).length} 项）`;
      return `改 ${ch}${extra}`;
    }
    if(r.action==="reset_password")return "旧令牌与 MCP 令牌已全部作废";
    if(r.action==="issue_mcp_token")return `有效期 ${d.expires_days||"—"} 天`;
    if(r.action==="delete_user")return `删前：权限 ${(d.permissions||[]).length} 项 · ${d.is_active?"启用":"停用"} · ${esc(d.full_name||"—")}`;
    return "—";
  };
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>操作人</th><th>被操作账号</th><th>动作</th><th>摘要</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td class="wsnp">${_dt(r.created_at)}</td><td>${esc(r.actor_name||r.actor_id)}</td>
        <td>${esc(r.target_username)}${r.target_user_id==null?"（已删除）":""}</td>
        <td>${actMap[r.action]||esc(r.action)}${_escTag(r)}</td><td>${_detail(r)}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}
function _uaField(k){
  return ({full_name:"姓名",email:"邮箱",is_active:"启用状态",permissions:"权限"})[k]||k;
}
/** R-0146 B2：给「提权 / 降权」行打一个**醒目标签**。
 *  理由：这类动作在默认列表里和"改了邮箱"长得一模一样 —— 而它恰恰是最该被看见的动作。
 *  判据是后端 `update_user` 写进 `detail` 的 `escalation`（grant_admin / revoke_admin），
 *  所以前端**不需要**自己去比 before/after 的权限数组（那既易错、也和后端判据可能漂移）。 */
function _escTag(r){
  const e=((r.detail||{}).escalation);
  if(e==="grant_admin") return ' <span class="pill warn">新增管理员</span>';
  if(e==="revoke_admin") return ' <span class="pill warn">移除管理员</span>';
  return "";
}

/* ⑧ MCP 检索 / 取内容审计（mcp_search_audit，R-0041）
 * 五个「读内容」工具全程留痕：谁在什么时候查了什么、命中多少、是否走了明文。
 * ⚠️ 审计 ≠ 内容副本：本页只展示检索词与计数，**不落也不显示命中内容**
 *    （内容可见性仍由 attachments / 清洗块的既有 ACL 决定）。 */
const MCP_TOOL_NAMES = {
  kb_search:"检索文件", kb_search_chunks:"检索块", kb_resolve_entity:"实体解析",
  kb_get_file:"取文件正文", kb_get_chunk:"取块正文",
};
async function renderAuditMcpSearch(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.maTool) qs.set("tool",p.maTool);
  if(p.maActor) qs.set("actor_username",p.maActor);
  if(p.maPlain) qs.set("include_plaintext",p.maPlain);
  let rows=[]; try{ rows=await api("/audits/mcp-search?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const head=`<div class="pf-row">
      <label>工具</label><select data-act="Audit.mcpTool" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.maTool===""?"selected":""}>全部</option>
        ${Object.entries(MCP_TOOL_NAMES).map(([k,v])=>`<option value="${k}" ${p.maTool===k?"selected":""}>${v}</option>`).join("")}
      </select>
      <label>明文</label><select data-act="Audit.mcpPlain" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.maPlain===""?"selected":""}>全部</option>
        <option value="true" ${p.maPlain==="true"?"selected":""}>仅明文</option>
        <option value="false" ${p.maPlain==="false"?"selected":""}>仅脱敏</option>
      </select>
      <label>操作人</label><input id="maQ" value="${escA(p.maActor)}" placeholder="按用户名搜索" class="u-w200">
      <button class="ghost sm" data-act="Audit.mcpSearch">查询</button>
      <span class="muted u-fs12">只记检索词与命中数，不记命中内容；记录不可删改</span>
    </div>`;
  const _targetText=(r)=>{
    if(r.tool==="kb_get_file"||r.tool==="kb_get_chunk"){
      const seq=(r.target_seq==null?"":` · 块 #${r.target_seq}`);
      return `文件 #${r.target_file_id==null?"—":r.target_file_id}${seq}`;
    }
    return r.query_text||"—";
  };
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>操作人</th><th>工具</th><th>检索词 / 目标</th><th>过滤</th><th>命中</th><th>明文</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td class="wsnp">${_dt(r.created_at)}</td><td>${esc(r.actor_name||r.actor_id)}</td>
        <td class="wsnp">${MCP_TOOL_NAMES[r.tool]||esc(r.tool)}</td>
        <td class="u-ellip u-mxw260" title="${escA(_targetText(r))}">${esc(_targetText(r))}</td>
        <td class="u-ellip u-mxw180" title="${escA(r.filters)}">${esc(r.filters)||"—"}</td>
        <td>${r.hit_count==null?"—":r.hit_count}</td>
        <td>${r.include_plaintext?'<span class="pill bad">明文</span>':'<span class="muted">脱敏</span>'}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}

/* ⑧b MCP 业务只读工具审计（mcp_read_audit，2026-12-22 · PLAN WP2/WP8）
 * 12 个业务只读工具每次调用落一行：谁、何时、哪个工具、参数摘要、目标 id、命中数、结果、耗时。
 * ⚠️ 只记参数与计数，**不记返回内容**；业务字段不做脱敏（无「明文」列，kb_* 仍看「MCP检索」）。 */
const MCP_READ_TOOL_NAMES = {
  contract_list:"找合同", contract_get:"看合同详情",
  party_search:"查往来单位", material_search:"找物资", material_get:"看物资详情",
  warehouse_stock:"查库存", warehouse_doc_search:"找仓库单据", warehouse_doc_get:"看仓库单据",
  asset_search:"找实物", asset_get:"看实物详情",
  commissioning_device_search:"找调试设备", commissioning_device_get:"看设备档案",
};
const MCP_READ_OUTCOME_NAMES = { ok:"成功", denied:"拒绝", error:"错误" };
async function renderAuditMcpRead(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.mrTool) qs.set("tool",p.mrTool);
  if(p.mrOutcome) qs.set("outcome",p.mrOutcome);
  if(p.mrActor) qs.set("actor_username",p.mrActor);
  let rows=[]; try{ rows=await api("/audits/mcp-read?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const head=`<div class="pf-row">
      <label>工具</label><select data-act="Audit.mcpReadTool" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.mrTool===""?"selected":""}>全部</option>
        ${Object.entries(MCP_READ_TOOL_NAMES).map(([k,v])=>`<option value="${k}" ${p.mrTool===k?"selected":""}>${v}</option>`).join("")}
      </select>
      <label>结果</label><select data-act="Audit.mcpReadOutcome" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.mrOutcome===""?"selected":""}>全部</option>
        ${Object.entries(MCP_READ_OUTCOME_NAMES).map(([k,v])=>`<option value="${k}" ${p.mrOutcome===k?"selected":""}>${v}</option>`).join("")}
      </select>
      <label>操作人</label><input id="mrQ" value="${escA(p.mrActor)}" placeholder="按用户名搜索" class="u-w200">
      <button class="ghost sm" data-act="Audit.mcpReadSearch">查询</button>
      <span class="muted u-fs12">只记参数摘要与计数，不记返回内容；记录不可删改</span>
    </div>`;
  const _outcomePill=(o)=>{
    if(o==="ok") return '<span class="pill ok">成功</span>';
    if(o==="denied") return '<span class="pill warn">拒绝</span>';
    if(o==="error") return '<span class="pill bad">错误</span>';
    return esc(o);
  };
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>操作人</th><th>工具</th><th>参数</th><th>目标</th><th>命中</th><th>结果</th><th>耗时</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td class="wsnp">${_dt(r.created_at)}</td><td>${esc(r.actor_name||r.actor_id)}</td>
        <td class="wsnp">${MCP_READ_TOOL_NAMES[r.tool]||esc(r.tool)}</td>
        <td class="u-ellip u-mxw260" title="${escA(r.params)}">${esc(r.params)||"—"}</td>
        <td>${r.target_id==null?"—":r.target_id}</td>
        <td>${r.hit_count==null?"—":r.hit_count}</td>
        <td>${_outcomePill(r.outcome)}</td>
        <td>${r.duration_ms==null?"—":r.duration_ms+" ms"}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}

/* ⑨ 调试阶段变更审计（commissioning_stage_audit，R-0161 §12.10.3 读法甲，2026-09-30）
 * 建/改/排序/前置/停用/删/跳阶段/重开 全程留痕；`snapshot_json` 存"改结构时当场算的
 * 派生结果快照"（只留痕、永不参与业务判定）。⚠️ 本页只读展示，不提供任何修改入口。 */
const STAGE_ACTION_NAMES = {
  create:"建阶段", update:"改名", sort:"改排序", depend:"改前置/依赖",
  deactivate:"停用", skip:"跳阶段提交", delete:"删阶段", reopen:"按阶段重开",
};
async function renderAuditStageAudit(){
  const box=$("#auditSub"); if(!box) return;
  const p=_audit;
  const qs=new URLSearchParams({page:p.page,size:20});
  if(p.sgAct) qs.set("action",p.sgAct);
  // ⚠️ stage_id / actor_id 是**整数**参数：空串不能塞进 URLSearchParams（会变 "stage_id=" ⇒ 422）
  //    ⇒ 只在解析出正整数时才 set（与 printLogCid 的 `Number(v)||0` 同款防御）。
  const sid=Number(p.sgStage)||0, aid=Number(p.sgActor)||0;
  if(sid>0) qs.set("stage_id",sid);
  if(aid>0) qs.set("actor_id",aid);
  let rows=[]; try{ rows=await api("/audits/commissioning-stages?"+qs.toString()); }catch(e){ box.innerHTML=`<div class="err">${esc(e.message)}</div>`; return; }
  const head=`<div class="pf-row">
      <label for="audit_stage_act">动作</label><select id="audit_stage_act" data-act="Audit.stageAct" data-ev="change" data-args="[&quot;$value&quot;]">
        <option value="" ${p.sgAct===""?"selected":""}>全部</option>
        ${Object.entries(STAGE_ACTION_NAMES).map(([k,v])=>`<option value="${k}" ${p.sgAct===k?"selected":""}>${v}</option>`).join("")}
      </select>
      <label>阶段 ID</label><input id="sgStage" value="${escA(p.sgStage)}" placeholder="按阶段 id 过滤" class="u-w120">
      <label>操作人 ID</label><input id="sgActor" value="${escA(p.sgActor)}" placeholder="按用户 id 过滤" class="u-w120">
      <button class="ghost sm" data-act="Audit.stageSearch">查询</button>
      <span class="muted u-fs12">只读留痕；「快照」列是改排序/前置时当场算的派生结果，仅供追因</span>
    </div>`;
  // 「快照」列有**两种现行形态**，都不是遗留分支，别当死代码删掉：
  //   ① 结构变更（sort_order / sort_prev / depend_mode）⇒ 服务端 `_derive_stage_snapshot`
  //      写 {devices:[{device_code, stages:[{stage_name,state}]}]} ⇒ 显示台数 / 阶段态数；
  //   ② 仅改名、改备注等非结构变更 ⇒ 服务端写阶段**字段**快照（`_stage_snapshot`），
  //      没有派生意义，只说明「这行改的是字段」。
  // 服务端实现见 `routers/commissioning.py::update_stage`（snapshot=snap 那一行）。
  const _snapText=(r)=>{
    if(!r.snapshot_json) return "—";
    let o;
    try{ o=JSON.parse(r.snapshot_json); }
    catch(e){ return "快照无法解析"; }   // 只可能是库内数据被外部改坏
    if(o && Array.isArray(o.devices)){
      const n=o.devices.length;
      const st=o.devices.reduce((a,d)=>a+((d.stages||[]).length),0);
      return `派生快照：${n} 台 / ${st} 个阶段态`;
    }
    return "字段快照（非结构变更）";
  };
  let body="";
  if(rows.length){
    body=`<table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>阶段</th><th>设备</th><th>变更</th><th>快照</th></tr></thead><tbody>`+
      rows.map(r=>`<tr><td class="wsnp">${_dt(r.created_at)}</td><td>${esc(r.actor_name||r.actor_id)}</td>
        <td class="wsnp">${STAGE_ACTION_NAMES[r.action]||esc(r.action)}</td>
        <td>${esc(r.stage_name||("阶段 #"+(r.stage_id==null?"—":r.stage_id)))}</td>
        <td>${esc(r.device_code||(r.device_id==null?"—":("设备 #"+r.device_id)))}</td>
        <td class="u-ellip u-mxw260" title="${escA((r.before_json||"")+" → "+(r.after_json||""))}">${esc(r.before_json||"—")} → ${esc(r.after_json||"—")}</td>
        <td class="wsnp">${esc(_snapText(r))}</td></tr>`).join("")+
      `</tbody></table>`;
  } else { body=_auditEmpty(); }
  box.innerHTML=head+body+_auditBar(rows.length===20);
}

function permCt(v){_audit.ct=v;_audit.page=1;renderAuditPerm();}
function permAct(v){_audit.act=v;_audit.page=1;renderAuditPerm();}
function roundingOwnerType(v){_audit.ownerType=v;_audit.page=1;renderAuditRounding();}
function printLogCform(v){_audit.cform=v;_audit.cid=0;_audit.page=1;renderAuditPrintLog();}
function printLogCid(v){_audit.cid=Number(v)||0;_audit.page=1;renderAuditPrintLog();}
function pricingCform(v){_audit.cform=v;_audit.cid=0;renderAuditPricing();}
function pricingCid(v){_audit.cid=Number(v)||0;renderAuditPricing();}
function qtyAdjCform(v){_audit.cform=v;_audit.cid=0;renderAuditQtyAdj();}
function qtyAdjCid(v){_audit.cid=Number(v)||0;renderAuditQtyAdj();}
function ntplKey(v){_audit.ntKey=v||undefined;_audit.page=1;renderAuditNtpl();}
function usrAdminAct(v){_audit.uaAct=v;_audit.page=1;renderAuditUsrAdmin();}
/** R-0146 B2：「仅看提权」开关。
 *  ⚠️ 取值**只能**用 `$checked` 令牌 —— 曾写成 `$el.checked`，那**不是合法令牌**
 *     （会被原样当字符串传进来）⇒ `!!v` **恒 true** ⇒ 开关**勾上就取消不掉**
 *     （2026-09-26 使用者反馈；令牌表与替换规则见 `inline_events.js::readArgs`，
 *      模板侧的完整说明在 `renderAuditUsrAdmin` 上方注释）。 */
function usrAdminGrant(v){_audit.uaGrant=!!v;_audit.page=1;renderAuditUsrAdmin();}
function usrAdminSearch(){_audit.uaQ=(($("#uaQ")||{}).value||"").trim();_audit.page=1;renderAuditUsrAdmin();}
function mcpTool(v){_audit.maTool=v||"";_audit.page=1;renderAuditMcpSearch();}
function mcpPlain(v){_audit.maPlain=v||"";_audit.page=1;renderAuditMcpSearch();}
function mcpSearch(){_audit.maActor=(($("#maQ")||{}).value||"").trim();_audit.page=1;renderAuditMcpSearch();}
function mcpReadTool(v){_audit.mrTool=v||"";_audit.page=1;renderAuditMcpRead();}
function mcpReadOutcome(v){_audit.mrOutcome=v||"";_audit.page=1;renderAuditMcpRead();}
function mcpReadSearch(){_audit.mrActor=(($("#mrQ")||{}).value||"").trim();_audit.page=1;renderAuditMcpRead();}
function stageAct(v){_audit.sgAct=v||"";_audit.page=1;renderAuditStageAudit();}
function stageSearch(){
  _audit.sgStage=(($("#sgStage")||{}).value||"").trim();
  _audit.sgActor=(($("#sgActor")||{}).value||"").trim();
  _audit.page=1;renderAuditStageAudit();
}

  
/* ===================== 归档设置（P4a-5 / R-0240） =====================
   三条不变式（与后端 models/audit.py::AuditArchiveConfig 一致，UI 文案不得简化）：
     ① 启用不可撤销（只能暂停）；
     ② 冷库【库名】启用后冻结（台账的坐标基准；迁移请保持同名库）；
     ③ 【连接地址可改】（迁移/换实例/备份恢复都需要），但改完必须「校验冷库」
        通过才能继续归档（后端以 conn_changed_at / verified_at 把关）。
   ⚠️ 所有设置项【常显】——未启用也显示，统一由「保存设置」提交（不即时生效）；
      「启用归档」是独立动作（不可逆，需勾选确认）。
   ⚠️ 密码永不回显：只显示「已设置/未设置」，留空 = 不修改。 */
let _arcCfg = null;

function _arcPill(cfg){
  if(!cfg.enabled) return '<span class="pill">未启用</span>';
  if(cfg.paused) return '<span class="pill warn">已暂停</span>';
  if(cfg.needs_verify) return '<span class="pill warn">待校验</span>';
  return '<span class="pill ok">运行中</span>';
}

/** 收集表单（不校验，调用方判断）。注意 `$("#x")` 可能不存在（区块未渲染）。 */
function _arcCollect(){
  const sel=document.querySelector('input[name="arc_mode"]:checked');
  const mode=(sel&&sel.value)||"same_instance";
  const v=(id)=>{ const el=$(id); return el? String(el.value||"").trim() : ""; };
  const port=v("#arc_port");
  const pwd=$("#arc_pwd")? String($("#arc_pwd").value||"") : "";
  return {
    cold_mode: mode,
    cold_db_name: v("#arc_db")||null,
    cold_host: mode==="remote" ? (v("#arc_host")||null) : null,
    cold_port: mode==="remote" && port ? +port : null,
    cold_user: mode==="remote" ? (v("#arc_user")||null) : null,
    cold_password: pwd||null,
    hot_days: +v("#arc_days")||180,
    auto_enabled: !!($("#arc_auto")&&$("#arc_auto").checked),
    auto_hour: +v("#arc_auto_hour")||0,
  };
}

/** 本次保存是否改了「连接类」字段（已启用时须二次确认 + 重新校验）。 */
function _arcConnChanged(b){
  const c=_arcCfg||{};
  if(b.cold_mode !== (c.cold_mode||"same_instance")) return true;
  if(b.cold_mode==="remote"){
    if((b.cold_host||"") !== (c.cold_host||"")) return true;
    if((+b.cold_port||0) !== (+c.cold_port||0)) return true;
    if((b.cold_user||"") !== (c.cold_user||"")) return true;
    if(b.cold_password) return true;   // 填了新密码 = 改连接
  }
  return false;
}

function arcMode(v){
  const box=$("#arc_remote_box"); if(!box) return;
  if(v==="remote") box.classList.remove("hidden"); else box.classList.add("hidden");
}

async function renderAuditArchive(){
  const box = $("#auditSub"); if(!box) return;
  box.innerHTML = '<div class="muted u-fs12">加载中…</div>';
  let cfg;
  try{ cfg = await api("/audits/archive/config"); }
  catch(e){ box.innerHTML = `<div class="err">加载失败：${esc((e&&e.message)||e)}</div>`; return; }
  _arcCfg = cfg;

  const en = !!cfg.enabled;
  const mode = cfg.cold_mode || "same_instance";
  const remote = mode === "remote";
  const days = (cfg.hot_days_choices||[90,180,360])
    .map(d=>`<option value="${d}" ${d===cfg.hot_days?"selected":""}>${d} 天</option>`).join("");
  const hours = Array.from({length:24},(_,h)=>
    `<option value="${h}" ${h===cfg.auto_hour?"selected":""}>${String(h).padStart(2,"0")}:00</option>`).join("");

  // 密码框提示：已设置且可读 ⇒ 留空不修改；已设置但读不开（JWT_SECRET 变了）⇒ 必须重填
  const pwdHint = !cfg.password_set ? "未设置，请填写"
    : (cfg.password_readable ? "已设置（留空 = 不修改）" : "密文已失效（密钥变更/开发环境重启），请重新输入");
  const pwdCls = (cfg.password_set && !cfg.password_readable) ? "err" : "muted";

  const envTip = cfg.env_override
    ? `<div class="u-fs12 u-mv6-10"><span class="pill warn">环境变量生效中</span>
       检测到 <code>${esc(cfg.cold_url_env)}</code>：
       当前实际连接由它覆盖，下面的地址设置<b>暂不生效</b>（运维兜底）。如需改用本页配置，请先移除该环境变量。</div>`
    : "";

  box.innerHTML = `
  <div class="card u-mt10">
    <div class="d-flex u-row-between u-aic">
      <b class="u-fs14">审计归档（冷库）</b>${_arcPill(cfg)}
    </div>
    <div class="muted u-fs12 u-mv6-10">
      把超过保留期的审计数据搬到<b>另一个 database</b>（可与主库同实例，也可在独立实例）。
      <br>① <b>启用后不可撤销</b>，只能「暂停归档」；② <b>冷库库名启用后冻结</b>；
      ③ <b>连接地址可以改</b>（迁移/换机器/备份恢复），但改完必须「校验冷库」通过才能继续归档。
      ${en?`<br>启用时间：<b>${esc(_dt(cfg.enabled_at))}</b>`:""}
    </div>
    ${envTip}

    <div class="u-fs13 u-mt12"><b>① 冷库位置</b></div>
    <div class="pf-row u-mt6">
      <label class="libtag-pick u-wauto"><input type="radio" class="libtag-ck" name="arc_mode" value="same_instance"
        ${remote?"":"checked"} data-act="Audit.arcMode" data-ev="change" data-args="[&quot;$value&quot;]"
        ${en?"disabled":""}> <span>同实例（复用当前连接与账号，只填库名）</span></label>
      <label class="libtag-pick u-wauto"><input type="radio" class="libtag-ck" name="arc_mode" value="remote"
        ${remote?"checked":""} data-act="Audit.arcMode" data-ev="change" data-args="[&quot;$value&quot;]"
        ${en?"disabled":""}> <span>独立实例（自己填地址与账号）</span></label>
    </div>
    ${en?'<div class="muted u-fs12 u-mb8">形态与地址可在启用后调整（改完需重新校验）；<b>库名不可改</b>。</div>':""}
    <div class="pf-row">
      <label>冷库名</label>
      <input id="arc_db" value="${escA(cfg.cold_db_name||cfg.default_cold_db||"sunshinerose_audit_cold")}"
             maxlength="63" ${en?"disabled":""} placeholder="sunshinerose_audit_cold">
    </div>
    <div id="arc_remote_box" class="${remote?"":"hidden"}">
      <div class="pf-row">
        <label>主机</label><input id="arc_host" value="${escA(cfg.cold_host||"")}" placeholder="例如 10.0.0.12 或 db.example.com">
        <label>端口</label><input id="arc_port" type="number" min="1" max="65535" class="u-wauto"
             value="${cfg.cold_port||5432}">
      </div>
      <div class="pf-row">
        <label>用户名</label><input id="arc_user" value="${escA(cfg.cold_user||"")}" maxlength="63" placeholder="例如 ssr_audit">
        <label>密码</label><input id="arc_pwd" type="password" autocomplete="new-password" class="u-wauto"
             placeholder="${escA(pwdHint)}">
      </div>
      <div class="${pwdCls} u-fs12 u-mb8">${esc(pwdHint)}（密码加密存储，永不回显）</div>
    </div>

    <div class="u-fs13 u-mt12"><b>② 归档策略</b></div>
    <div class="pf-row u-mt6">
      <label>热数据保留期</label>
      <select id="arc_days" class="u-wauto">${days}</select>
      <label class="libtag-pick u-wauto"><input type="checkbox" class="libtag-ck" id="arc_auto"
        ${cfg.auto_enabled?"checked":""}> <span>每天自动归档</span></label>
      <select id="arc_auto_hour" class="u-wauto">${hours}</select>
    </div>
    <div class="muted u-fs12 u-mb8">保留期只影响<b>后续批次</b>的截止线，不动已归档数据；自动归档默认关闭，未启用时保存也不会执行。</div>

    <div class="u-row u-g8 u-mt12 u-aic">
      <button class="sm primary" data-act="Audit.arcSave">保存设置</button>
      <span class="muted u-fs12">设置改动需点此保存（不会自动生效）</span>
    </div>
    <div id="arc_msg" class="u-mt10"></div>
  </div>

  <div class="card u-mt10">
    <div class="d-flex u-row-between u-aic">
      <b class="u-fs14">归档操作</b>
      <span class="muted u-fs12">最近归档：${esc(_dt(cfg.last_run_at))} · 最近自动：${esc(_dt(cfg.last_auto_at))} · 最近校验：${esc(_dt(cfg.verified_at))}</span>
    </div>
    ${cfg.needs_verify?`<div class="u-fs12 u-mv6-10">
      <span class="pill warn">待校验</span> 冷库连接配置已于 ${esc(_dt(cfg.conn_changed_at))} 变更且尚未校验通过 ——
      <b>归档与自动归档都会被拒绝</b>，请先点「校验冷库」。</div>`:""}
    <div class="u-mt10">
      当前目标：<b>${esc((cfg.cold_target&&cfg.cold_target.host)||"—")} / ${esc((cfg.cold_target&&cfg.cold_target.database)||"—")}</b>
      <span class="muted u-fs12">（${cfg.cold_target&&cfg.cold_target.source==="env"?"环境变量覆盖":
        (cfg.cold_target&&cfg.cold_target.source==="remote"?"独立实例":"同实例")}）</span>
    </div>
    <div class="u-row u-g8 u-mt12 u-fww u-aic">
      <button class="sm ghost" ${en?"":"disabled"} data-act="Audit.arcTogglePause">${cfg.paused?"继续归档":"暂停归档"}</button>
      <button class="sm ghost" ${en?"":"disabled"} data-act="Audit.arcRun" data-args="[true]">预演</button>
      <button class="sm" ${en?"":"disabled"} data-act="Audit.arcRun" data-args="[false]">立即归档</button>
      <button class="sm ghost" ${en?"":"disabled"} data-act="Audit.arcVerify">校验冷库</button>
      <span class="muted u-fs12">${en?"":"（先启用后才能操作）"}</span>
    </div>
    ${en?"":`<div class="u-row u-g8 u-mt12 u-aic u-fww">
      <label class="libtag-pick u-wauto"><input type="checkbox" class="libtag-ck" id="arc_confirm">
        <span>我确认：启用后<b>不可撤销</b>（只能暂停），冷库库名也不再可改</span></label>
      <button class="sm primary" data-act="Audit.arcEnable">启用归档</button>
    </div>`}
    <div id="arc_op_msg" class="u-mt10"></div>
  </div>

  <div id="arc_runs" class="u-mt10"></div>`;

  arcLoadRuns();
}

/** 保存设置（统一入口）。已启用且改连接 ⇒ 二次确认 + 后端要求 confirm_conn_change。 */
async function arcSave(){
  const msg=$("#arc_msg");
  const body=_arcCollect();
  if(!body.cold_db_name){
    if(msg) msg.innerHTML='<span class="err">请填写冷库名</span>'; return;
  }
  if(body.cold_mode==="remote" && !body.cold_host){
    if(msg) msg.innerHTML='<span class="err">独立实例模式请填写主机地址</span>'; return;
  }
  if(_arcCfg && _arcCfg.enabled && _arcConnChanged(body)){
    const ok=await confirmDialog(
      "已启用归档：修改冷库连接配置后，必须先「校验冷库」通过才能继续归档（避免把新批次写到连错的库）。确认保存？");
    if(!ok) return;
    body.confirm_conn_change=true;
  }
  if(msg) msg.textContent="保存中…";
  try{
    await api("/audits/archive/settings", { method:"PUT", body: JSON.stringify(body) });
    toast("归档设置已保存");
    renderAuditArchive();
  }catch(e){ if(msg) msg.innerHTML=`<span class="err">${esc((e&&e.message)||e)}</span>`; }
}

/** 启用（不可逆）：先落设置，再启用。失败不写 enabled_at（后端保证）。 */
async function arcEnable(){
  const msg=$("#arc_op_msg");
  if(!$("#arc_confirm") || !$("#arc_confirm").checked){
    if(msg) msg.innerHTML='<span class="err">必须勾选「启用后不可撤销」才能启用</span>'; return;
  }
  const body=_arcCollect();
  if(!body.cold_db_name){
    if(msg) msg.innerHTML='<span class="err">请先填写冷库名</span>'; return;
  }
  if(body.cold_mode==="remote" && (!body.cold_host || !body.cold_user)){
    if(msg) msg.innerHTML='<span class="err">独立实例模式需填写主机与用户名</span>'; return;
  }
  if(msg) msg.textContent="启用中（校验并准备冷库后，一次性保存设置并启用）…";
  try{
    // WP13-C：单请求原子启用（设置 + enabled_at 同一事务；失败不改任何配置）
    await api("/audits/archive/enable-atomic", {
      method: "POST", body: JSON.stringify(Object.assign({}, body, { confirm: true })),
    });
    toast("审计分库已启用（不可撤销，只能暂停）");
    renderAuditArchive();
  }catch(e){ if(msg) msg.innerHTML=`<span class="err">${esc((e&&e.message)||e)}</span>`; }
}

async function arcTogglePause(){
  const msg=$("#arc_op_msg"); const paused=!!(_arcCfg&&_arcCfg.paused);
  try{
    await api(`/audits/archive/${paused?"resume":"pause"}`, { method:"POST" });
    toast(paused?"已继续归档":"已暂停归档（数据不搬回、不丢）");
    renderAuditArchive();
  }catch(e){ if(msg) msg.innerHTML=`<span class="err">${esc((e&&e.message)||e)}</span>`; }
}

async function arcRun(dry){
  const msg=$("#arc_op_msg");
  if(msg) msg.textContent = dry ? "统计中…" : "归档中（请勿关闭页面）…";
  try{
    const r = await api("/audits/archive/run", { method:"POST", body: JSON.stringify({ dry_run:!!dry }) });
    if(msg) msg.textContent = dry
      ? `预演：将归档 ${r.would_archive_change_log} 行（事务头 ${r.would_archive_audit_tx}），截止 ${_dt(r.cutoff)}`
      : `已归档 ${r.rows_change_log} 行（${(r.batches||[]).length} 批）`;
    arcLoadRuns();
  }catch(e){ if(msg) msg.innerHTML=`<span class="err">${esc((e&&e.message)||e)}</span>`; }
}

async function arcVerify(){
  const msg=$("#arc_op_msg");
  if(msg) msg.textContent="校验中…";
  // F5-07：先算好结果文案，再整块重渲（渲染会重建 #arc_op_msg 空槽 —— 此前先写后被冲掉），
  //   重渲后把结果写回新槽；失败同时 toast 摘要。
  let html = "", plain = "", isErr = false;
  try{
    const r = await api("/audits/archive/verify", { method:"POST", body: JSON.stringify({ limit:50 }) });
    if (r.ok) {
      plain = `校验通过：${r.checked} 个批次与台账一致${r.checked?"":"（当前无可校验批次，连接已探活）"}`;
      html = `<span class="muted">${esc(plain)}</span>`;
    } else {
      plain = `校验失败：${r.mismatches.length} 个批次不一致${r.probe_error?"；连接错误："+r.probe_error:""}（先暂停归档再补数据）`;
      html = `<span class="err">${esc(plain)}</span>`;
      isErr = true;
    }
  }catch(e){
    plain = (e && e.message) || String(e);
    html = `<span class="err">${esc(plain)}</span>`;
    isErr = true;
  }
  await renderAuditArchive();
  const box2=$("#arc_op_msg");
  if(box2) box2.innerHTML = html;
  if(isErr && global.toast) global.toast("冷库校验失败：" + plain, false);
}

async function arcLoadRuns(){
  const box=$("#arc_runs"); if(!box) return;
  let rows=[]; try{ rows = await api("/audits/archive/runs?limit=20"); }catch(e){ return; }
  if(!rows.length){ box.innerHTML='<div class="muted u-fs12">暂无归档记录</div>'; return; }
  box.innerHTML = `<div class="tbl-scroll"><table><thead><tr>
      <th>#</th><th>开始</th><th>状态</th><th>方式</th><th>行数</th><th>id 区间</th><th>冷库</th><th>checksum</th>
    </tr></thead><tbody>${rows.map(r=>`<tr>
      <td>${r.id}</td>
      <td class="wsnp">${esc(_dt(r.started_at))}</td>
      <td>${r.dry_run?'<span class="pill">预演</span>':(r.status==="success"?'<span class="pill ok">成功</span>':(r.status==="failed"?'<span class="pill warn">失败</span>':esc(r.status)))}</td>
      <td>${r.dry_run?"—":(r.auto?"自动":"手动")}</td>
      <td>${r.rows_change_log}</td>
      <td class="wsnp">${r.range_min??"—"}–${r.range_max??"—"}</td>
      <td class="wsnp">${esc((r.cold_host||"")+" / "+(r.cold_db_name||""))}</td>
      <td class="wsnp muted u-fs12">${esc((r.checksum||"—").slice(0,12))}</td>
    </tr>`).join("")}</tbody></table></div>`;
}

  // F5-10：登出复位（auth.logout 调用）—— 审计页签/筛选回默认，归档配置缓存清空。
  global.AuditReset = function () {
    _audit = { tab:"perm", page:1, ct:"", act:"", ownerType:"", cform:"supply", cid:0, ntKey:"", uaAct:"", uaQ:"", uaGrant:false, maTool:"", maActor:"", maPlain:"", mrTool:"", mrOutcome:"", mrActor:"", sgAct:"", sgActor:"", sgStage:"", box:"#um_audit" };
    _arcCfg = null;
  };

  global.Audit = {
    _ctName,
    _dt,
    _auditBar,
    auditPage,
    _auditEmpty,
    renderAuditCenter,
    setAuditTab,
    openPrintLog,
    renderAuditPerm,
    renderAuditRounding,
    renderAuditPrintLog,
    _auditContracts,
    renderAuditPricing,
    renderAuditQtyAdj,
    renderAuditTaxAdj,
    renderAuditNtpl,
    renderAuditUsrAdmin,
    renderAuditMcpSearch,
    renderAuditMcpRead,
    renderAuditStageAudit,
    permCt, permAct, roundingOwnerType,
    printLogCform, printLogCid,
    pricingCform, pricingCid,
    qtyAdjCform, qtyAdjCid, taxAdjCform, taxAdjCid, ntplKey,
    usrAdminAct, usrAdminGrant, usrAdminSearch,
    mcpTool, mcpPlain, mcpSearch,
    mcpReadTool, mcpReadOutcome, mcpReadSearch,
    stageAct, stageSearch,
    renderAuditArchive, arcMode, arcSave, arcEnable, arcTogglePause, arcRun, arcVerify, arcLoadRuns,
  };
})(window);
