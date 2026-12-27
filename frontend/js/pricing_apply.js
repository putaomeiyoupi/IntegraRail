(function (global) {
  'use strict';
/* ---------- 计价申请（共享实现，审计 §6.2 → 批次 G3，2026-09-11） ----------
 *
 * 「供货合同 / 采购合同」两侧的计价申请此前各写一份 ~150 行的对称实现：
 * 函数名与 DOM id 按页面加前缀（`pur` / `si`），其余**逐行对称**（实测规范化命名后
 * 结构相似度 96.1%、逐行完全相同 146/153 行，两侧独有仅 7+4 行，且独有行基本是注释）。
 * 本模块收敛为一份实现，差异全部走 `scaffold(cfg)` 注入。
 *
 * ⚠️ 三条硬约束（改本文件前必读）：
 *   1. `cfg.input`（本次申请数量编辑值）是**调用方持有的对象**，本模块**只就地增删、绝不重新赋值**
 *      —— 调用方在行渲染 `xxxRowFields()` 与「实时金额」两处仍直接读同一对象。
 *   2. `cfg.data` / `cfg.logs` **必须走 getter/setter，不能共享引用** —— 因为这两个变量在
 *      **本函数族之外**也会被重新赋值（`renderItemsTable` 里 `_curSupplyData=c;`；
 *      计价记录页里 `_pricingLogs=await api(...)`），引用共享会读到旧对象。
 *      —— 判据：**「是否在本函数族之外被重新赋值」**；是 → getter/setter，否 → 引用 + 就地清空。
 *   3. 产出 HTML **逐字保留** 原模板（含标签间空白）。
 *
 * ⚠️ 曾有的**唯一真实 HTML 差异**（不是命名差异）：实时金额行的加粗标签
 *   —— 供货侧 `<b >`，采购侧 `<b  class="u-cg">`（多一个 class + 多一个空格）。
 *   **2026-09-12 已收敛**：两侧改为共用 `markChanged()` 单点定义，按「用户是否编辑过本次申请数量」
 *   决定 `<b class="u-cg">`（品牌绿，提示「有未保存的更改」）还是 `<b>`（深色）。
 *   ⚠️ **不要再引入 `liveOpen` 之类的「按侧注入开标签」配置** —— 那就是这个差异的成因。
 *
 * ⚠️ 「是否更改过」的判据 = `input`（本次申请数量编辑值）**非空**，不看金额是否为 0
 *   —— 因为未编辑时默认公式 `(arrived_qty - priced_qty)` 本身就可能算出非零金额，
 *   用「金额 ≠ 0」会把「没动过」误判成「改过」。清空入口只有 `resetPricing()` 与提交成功两处，
 *   两者都会走 `clearInput()` ⇒ 颜色自动回落深色（工具栏由 `render` 尾部那段重写）。
 *
 * ⚠️ 金额口径差异（供货=已收/收款，采购=已付/付款）**不在本函数族内**，而在
 *   `onCollectionPricingApplyChange` / `onPurPaymentPricingApplyChange`，本次刻意不动。
 *
 * ⚠️ **抵扣无项目请款（R-0203，2026-10-18）**：提交弹窗在合同**有待抵扣金额**时
 *   （后端合同详情下发 `pending_deduct_amount`）追加四行 —— 待抵扣只读 / 本次抵扣输入
 *   （默认 0）/ 实际申请金额实时 / 剩余待抵扣实时；**无待抵扣时界面零变化**（用户拍板）。
 *   输入走 `setDeduct`（openSubmitPricing 里直接 addEventListener，随弹窗生灭）：
 *   非法值**即时钳制**到 [0, min(待抵扣, 含税)] 并回写输入框，提交以钳制后的值为准
 *   （后端同一口径再校验）。`_deductCtx` 是弹窗打开时的快照（含税 + 待抵扣）——
 *   弹窗打开期间底层表格被遮罩挡着改不了，关窗重开即刷新，故无需监听表格变化。
 *   净额口径（后端同）：本笔请款额 = 含税 − 本笔抵扣 ⇒ 待收款/待付款、收款上限同步变小。
 */

  /**
   * @param {object} cfg
   *   ns          命名空间名（生成 inline onclick 用），如 'ContractSupply'
   *   api         合同 API 基路径，如 '/supply-contracts/'（注意带尾斜杠）
   *   contractLabel 合同类型中文名（弹窗文案与模板文件名用），如 '供货合同'
   *   data        { get, set } 当前合同对象（含 items）
   *   input       调用方持有的「本次申请数量」编辑值对象（就地增删）
   *   logs        { get, set } 计价申请记录列表
   *   render      () => void，重渲染当前「计价申请」页
   *   amtId       行金额单元格 id 前缀，如 'siAmt-' / 'purAmt-'
   *   liveId      「拟申请金额（含税）」实时元素 id
   *   submit      提交按钮 onclick 暴露的函数名
   *   lumpSubmit  整笔请款提交按钮 onclick 暴露的函数名
   *   lumpIds     { amt, period, date, err } 整笔请款弹窗的四个 DOM id
   */
  function scaffold(cfg) {
    const input = cfg.input;
    const amtId = cfg.amtId, liveId = cfg.liveId, apiBase = cfg.api;

    function clearInput() { Object.keys(input).forEach((k) => delete input[k]); }

    /* ---- 「有过更改」提示（2026-09-12 两侧统一；单点定义，三处写点共用） ----
     * 返回实时金额「拟申请金额（含税）：」后面的**加粗开标签**：
     *   用户编辑过本次申请数量 → `<b class="u-cg">`（品牌绿 = 有未保存的更改）
     *   未编辑 / 已重置 / 已提交   → `<b>`（继承容器 `color:var(--ink-strong)` 深色）
     * ⚠️ 关闭标签固定为 `</b>`，三处写点拼接时必须与 `</b>元` 对齐，不要漏。
     * ⚠️ 判据是 `input` 非空，不是金额非零（理由见文件头注释）。 */
    function markChanged() { return Object.keys(input).length ? '<b class="u-cg">' : '<b>'; }

    /* ---- 本次申请统计（逐字对齐两侧原实现） ---- */
    function stats() {
      const c = cfg.data.get(); if (!c) return { count: 0, sumNoTax: 0, sumTax: 0 };
      let count = 0, sumNoTax = 0, sumTax = 0;
      (c.items || []).forEach((it) => {
        const priced = (it.priced_qty == null ? 0 : it.priced_qty);
        const tp = (input[it.id] !== undefined) ? input[it.id] : ((it.arrived_qty || 0) - priced);
        // F2-02：与后端 sup_pricing/pur_payment 同口径 —— 逐行**不提前舍入**，先精确累加，末尾统一 round2
        if (Math.abs(tp) > 1e-9) {
          const amt = (it.unit_price || 0) * tp;
          count++; sumNoTax += amt; sumTax += amt * (1 + (it.tax_rate || 0));
        }
      });
      return { count, sumNoTax: round2(sumNoTax), sumTax: round2(sumTax) };
    }

    /* ---- 行内编辑：实时刷新该行金额 + 底部「拟申请金额」 ---- */
    function setPricing(id, val) {
      const n = parseFloat(val);
      if (isNaN(n)) delete input[id]; else input[id] = n;
      const c = cfg.data.get();
      if (!c) return;
      // P2：oninput 实时刷新——只更新当前行金额与底部合计，不重建整表（重建会使输入框失焦）
      const it = c.items.find((x) => x.id === id);
      if (it) {
        const rowEl = $("#" + amtId + id);
        if (rowEl) {
          const priced = (it.priced_qty == null ? 0 : it.priced_qty);
          const tp = (input[id] !== undefined) ? input[id] : ((it.arrived_qty || 0) - priced);
          rowEl.textContent = fmtMoney(round2((it.unit_price || 0) * tp));
        }
      }
      const el = $("#" + liveId);
      if (el) {
        const s = stats();
        el.innerHTML = `拟申请金额（含税）：${markChanged()}${fmtMoney(s.sumTax)}</b>元`;
      }
    }

    function resetPricing() {
      clearInput();
      if (cfg.data.get()) cfg.render();
    }

    /* ---- Excel 导入后**批量**回填「本次申请数量」（2026-09-16 新增） ----
     * 与 setPricing 的唯一区别是**粒度**：这里写完后只重渲染一次。
     * 逐行调 setPricing 会在每次调用里重跑一遍 stats()（O(N²)），几百行明细时明显卡顿。
     * ⚠️ 仍严格遵守本文件硬约束 1：`input` **只就地增删、绝不重新赋值**
     *    （调用方 `siRowFields` / `piRowFields` 与实时金额都直接读同一对象）。
     * ⚠️ 传空对象时也是合法调用（等价于「本次没有任何行需要回填」），
     *    但调用方应避免这种情况下的无谓重渲染 —— 判断放在调用方，本函数不做吞并。
     */
    function bulkFill(map) {
      const m = map || {};
      Object.keys(m).forEach((k) => { input[k] = m[k]; });
      if (cfg.data.get()) cfg.render();
    }

    /* ---- 提交弹窗「抵扣无项目请款」上下文（R-0203） ----
     * openSubmitPricing 打开时写快照：本笔含税申请额 + 合同待抵扣余额。
     * setDeduct 只更新「实际申请金额 / 剩余待抵扣」两个展示位并钳制输入值，
     * 不重建弹窗（重建会使输入框失焦，与 setPricing 同 rationale）。 */
    let _deductCtx = { sumTax: 0, pending: 0 };

    /* ---- 本次抵扣金额输入（R-0203）：openSubmitPricing 里 addEventListener('input') ----
     * 非法拦截 = 钳制：空/NaN/负值 → 0；超 min(待抵扣, 含税) → 上限并回写输入框
     *（用户看到的就是最终会提交的值）。空串**不回写**（用户可能正在删了重输，
     * 语义上等同默认 0，提交时由 submitPricing 统一归一）。返回归一后的数值。 */
    function setDeduct(val) {
      const ctx = _deductCtx;
      let n = parseFloat(val);
      if (isNaN(n) || n < 0) n = 0;
      const cap = Math.min(ctx.pending, ctx.sumTax);
      let clamped = false;
      if (n > cap + 1e-9) { n = cap; clamped = true; }
      const inp = $("#pzDeduct");
      if (inp && inp.value !== '' && String(parseFloat(inp.value)) !== String(n)) inp.value = n;
      const netEl = $("#pzNet");
      if (netEl) netEl.textContent = fmtMoney(round2(ctx.sumTax - n));
      const leftEl = $("#pzDeductLeft");
      if (leftEl) leftEl.textContent = fmtMoney(round2(ctx.pending - n));
      const hintEl = $("#pzDeductHint");
      if (hintEl) hintEl.textContent = clamped
        ? `已调整为可抵上限 ${fmtMoney(round2(cap))}（待抵扣 ${fmtMoney(round2(ctx.pending))} 与本次含税申请额 ${fmtMoney(round2(ctx.sumTax))} 的较小者）`
        : '';
      return n;
    }

    /* ---- 提交计价申请（按明细行） ---- */
    function openSubmitPricing() {
      const c = cfg.data.get(); if (!c) { toast('请先打开计价申请页'); return; }
      const s = stats();
      // 待抵扣金额（R-0203）：取后端合同详情真值；>0 才渲染抵扣区（无则界面零变化）
      const pending = +c.pending_deduct_amount || 0;
      _deductCtx = { sumTax: s.sumTax, pending: pending };
      const deductBlock = pending > 1e-9 ? `
    <div class="u-mt16 u-info-card">
      <div>待抵扣金额（无项目请款余额）：<b>${fmtMoney(pending)}</b></div>
      <label class="d-flex u-info-col u-mt8">本次抵扣金额（默认 0）
        <input id="pzDeduct" type="number" step="0.01" min="0" value="0" class="w100"></label>
      <div class="u-fs12 muted">可抵上限 = 待抵扣金额与本次含税申请额的较小者；实际申请金额 = 含税申请金额 − 本次抵扣金额。</div>
      <div class="u-mt8">实际申请金额（含税）：<b id="pzNet">${fmtMoney(s.sumTax)}</b></div>
      <div>剩余待抵扣金额：<b id="pzDeductLeft">${fmtMoney(pending)}</b></div>
      <div id="pzDeductHint" class="u-fs12 c-bad u-mt4"></div>
    </div>` : '';
      const h = `<div class="w100">
    <div class="sec-title u-mb14" >提交计价申请</div>
    <div class="d-flex u-col-gap">
      <label class="d-flex u-info-col">计价期数
        <input id="pzPeriod" placeholder="如 2026-08 第1期" class="w100"></label>
      <label class="d-flex u-info-col">计价日期
        ${dateInputHtml({id:"pzDate", cls:"w100" })}</label>
    </div>
    <div class="u-mt16 u-info-card">
      <div>本次提请申请计价项目数：<b>${s.count}</b> 项</div>
      <div>本次申请金额（不含税）：<b>${fmtMoney(s.sumNoTax)}</b></div>
      <div>含税申请金额：<b>${fmtMoney(s.sumTax)}</b></div>
    </div>${deductBlock}
    <div class="u-row-end u-mt18 u-gap10">
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm primary" data-act="${cfg.ns}.${cfg.submit}" data-write>确认提交</button>
    </div></div>`;
      openModal(h);
      // 计价日期默认填当前日期（按本地时区取，避免 UTC 跨天偏差）
      const _now = new Date();
      const _today = _now.getFullYear() + '-' + String(_now.getMonth() + 1).padStart(2, '0') + '-' + String(_now.getDate()).padStart(2, '0');
      const _dz = $("#pzDate"); if (_dz) _dz.value = _today;
      // 本次抵扣金额：oninput 钳制 + 实时刷新（随弹窗生灭，无需委托层）
      const _dd = $("#pzDeduct"); if (_dd) _dd.addEventListener("input", () => setDeduct(_dd.value));
    }

    async function submitPricing() {
      const period = ($("#pzPeriod") ? ($("#pzPeriod").value || '').trim() : '');
      if (!period) { toast('请填写计价期数'); return; }
      // 日期合法性（2026-10）：date 框输入非法内容时 value 变空串，
      // 只用 if(!date) 判不出「填错」与「没填」的区别 ⇒ 会把空日期发给后端。
      const _dr = checkDateField('pzDate', { label: '计价日期' });
      if (!_dr.ok) return;
      const date = _dr.value;
      const c = cfg.data.get();
      const s = stats();
      const rows = [];
      (c.items || []).forEach((it) => {
        const priced = (it.priced_qty == null ? 0 : it.priced_qty);
        const tp = (input[it.id] !== undefined) ? input[it.id] : ((it.arrived_qty || 0) - priced);
        if (Math.abs(tp) > 1e-9) { rows.push({ item_id: it.id, qty: tp }); }
      });
      if (!rows.length) { toast('没有可申请的明细（本次申请数量均为0）'); return; }
      // 本次抵扣金额（R-0203）：仅当弹窗渲染了抵扣区才读取/携带（无待抵扣时请求体与旧版一致）；
      // setDeduct 返回钳制后的值，与后端 0 ≤ d ≤ min(待抵扣, 含税) 同口径。
      const dEl = $("#pzDeduct");
      const deduct = dEl ? setDeduct(dEl.value) : 0;
      let rec = null;
      try {
        const body = { period, apply_date: date, rows };
        if (dEl) body.deduct_amount = deduct;
        rec = await api(`${apiBase}${c.id}/pricing-applies`, { method: "POST", body: JSON.stringify(body) });
      } catch (e) { toast('提交失败：' + (e && e.message || e)); return; }
      // F2-10：POST 成功后的刷新独立容错 —— 刷新失败不得报成「提交失败」（否则用户重试撞期数唯一约束）
      try {
        const nc = await api(`${apiBase}${c.id}`);
        cfg.data.set(nc);
        clearInput();   // 本期申请已提交：本次申请数量归位默认，避免重复提交累加
        try { cfg.logs.set(await apiAll(`${apiBase}${c.id}/pricing-applies`)); } catch (e) { }
        cfg.render();   // 刷新当前「计价申请」页（已申请数量随之更新）
      } catch (e) {
        closeModal();
        toast('计价申请已提交，但列表刷新失败：' + ((e && e.message) || e) + '；请手动刷新页面查看最新数据', false);
        return;
      }
      closeModal();
      // 10 / 8 / 2 三数入 toast（R-0203）：含税申请额、实际申请额（净额）、抵扣额
      const dedPart = deduct > 0
        ? `，抵扣无项目请款${fmtMoney(deduct)}，实际申请（含税）${fmtMoney(round2(s.sumTax - deduct))}`
        : '';
      toast(`计价申请已提交（${rec.count}项，不含税${fmtMoney(rec.amount_no_tax)}${dedPart}）。已申请数量已更新，可在「物资明细」查看；本次记录已存入「计价申请记录」。`, true);
    }

    /* ---- 无具体项目请款申请（整笔请款） ----
       只填一个含税金额，不挂明细。
       未请款金额 = 合同含税总额 − 已请款合计，两者**直接取后端真值**（2026-10-18 R-0199，
       用户指出「前端为什么不直接用后端的值、少算一遍」）：合同详情响应早已下发
       total_amount（后端 _exact_total = round(Σ 精确, 2)）与 applied_amount（R-0203
       起为**净额口径**：Σ普通(含税−本笔抵扣) + Σ无项目全额，与提交校验
       create_pricing_apply 的 applied 同源同式）——前端不再自算一遍，也不再为此
       拉全量计价申请列表。 */
    async function openLumpPricing() {
      const c = cfg.data.get(); if (!c) { toast('请先打开计价申请页'); return; }
      const contractTotal = +c.total_amount || 0;
      const requested = +c.applied_amount || 0;
      const unrequested = Math.max(0, contractTotal - requested);
      const L = cfg.lumpIds;
      const h = `<div class="w100">
    <div class="sec-title u-mb14" >无具体项目请款申请</div>
    <div class="d-flex u-col-gap">
      <label class="d-flex u-info-col">请款金额（含税）
        <input id="${L.amt}" type="number" step="0.01" placeholder="须 ≤ 未请款金额 ${fmtMoney(unrequested)}" class="w100"></label>
      <label class="d-flex u-info-col">计价期数
        <input id="${L.period}" placeholder="如 2026-08 第1期" class="w100"></label>
      <label class="d-flex u-info-col">计价日期
        ${dateInputHtml({id:L.date, cls:"w100" })}</label>
    </div>
    <div class="u-mt16 u-info-card u-cg">
      <div>合同含税总额：<b>${fmtMoney(contractTotal)}</b></div>
      <div>已请款金额（含税）：<b>${fmtMoney(requested)}</b></div>
      <div>未请款金额：<b >${fmtMoney(unrequested)}</b></div>
    </div>
    <div id="${L.err}" class="err u-mt8"></div>
    <div class="u-row-end u-mt18 u-gap10">
      <button class="ghost sm" data-act="closeModal">取消</button>
      <button class="sm primary u-mxw560" data-act="${cfg.ns}.${cfg.lumpSubmit}" data-write>确认提交</button>
    </div></div>`;
      openModal(h);
      const _now = new Date();
      const _today = _now.getFullYear() + '-' + String(_now.getMonth() + 1).padStart(2, '0') + '-' + String(_now.getDate()).padStart(2, '0');
      const _dz = $("#" + L.date); if (_dz) _dz.value = _today;
    }

    async function submitLumpPricing() {
      const L = cfg.lumpIds;
      const c = cfg.data.get(); if (!c) { toast('请先打开计价申请页'); return; }
      const amt = parseFloat($("#" + L.amt).value);
      const period = ($("#" + L.period) ? ($("#" + L.period).value || '').trim() : '');
      const errEl = $("#" + L.err); if (errEl) errEl.textContent = '';
      if (!period) { toast('请填写计价期数'); return; }
      const _dr = checkDateField(L.date, { label: '计价日期', errId: L.err });
      if (!_dr.ok) return;
      const date = _dr.value;
      if (isNaN(amt) || amt <= 0) { if (errEl) errEl.textContent = '请填写请款金额（含税）'; return; }
      // 前端即时校验 ≤ 未请款金额（后端也会校验，避免无谓请求）；
      // 基数同弹窗展示，取后端真值 total_amount/applied_amount（R-0199）。
      const contractTotal = +c.total_amount || 0;
      const requested = +c.applied_amount || 0;
      const unrequested = Math.max(0, contractTotal - requested);
      if (amt > unrequested + 1e-9) { if (errEl) errEl.textContent = '请款金额（含税）超过该合同未请款金额 ' + fmtMoney(unrequested) + '，无法提交'; return; }
      let rec = null;
      try {
        rec = await api(`${apiBase}${c.id}/pricing-applies`, { method: "POST", body: JSON.stringify({ period, apply_date: date, rows: [], is_lump_sum: true, amount_with_tax: amt }) });
      } catch (e) { if (errEl) errEl.textContent = (e && e.message || e); return; }
      // F2-10：POST 成功后刷新独立容错（同普通申请）
      try {
        const nc = await api(`${apiBase}${c.id}`); cfg.data.set(nc);
        try { cfg.logs.set(await apiAll(`${apiBase}${c.id}/pricing-applies`)); } catch (e) { }
      } catch (e) {
        closeModal();
        toast('无具体项目请款已提交，但列表刷新失败：' + ((e && e.message) || e) + '；请手动刷新页面', false);
        return;
      }
      closeModal();
      toast(`无具体项目请款已提交（含税 ${fmtMoney(rec.amount_with_tax)}）。已存入「计价申请记录」。`, true);
    }

    /* ---- 计价申请明细弹窗 ---- */
    // ⚠️ 布局口径（2026-10-18，用户实测反馈「窗口太小、列显示不全只能横滑、行多看不全」）：
    //   ① openModal 第二参 1180px —— 默认 620px 容不下 5 列；供货/采购两个入口
    //      （ContractSupply.showPricingApplyDetail / ContractPurchase.showPurPricingApplyDetail）
    //      共用本函数，改一处即两侧生效。
    //   ② 弃用 table.wide + .tbl-scroll：前者的 min-width:1280px 会把表格强行撑出容器，
    //      窄弹窗里只剩「横向滑动逐列看」；改用普通 table（width:100% + 自动列宽 +
    //      td 可换行）⇒ 5 列全部可见，与下方「导入结果」弹窗（renderImportReport）同 pattern。
    //   ③ u-scroll + u-mxh66vh —— 行多时在表格区内滚动（原生滚动条可见），
    //      标题/汇总/按钮固定在滚动区外，不随行数滚走。
    function showPricingApplyDetail(id) {
      const rec = (cfg.logs.get() || []).find((r) => r.id === id); if (!rec) { toast('未找到该申请记录'); return; }
      const rows = (rec.items || []).map((it) => `<tr><td>${esc(it.name || '')}</td><td>${esc(it.spec || '')}</td>`
        + `<td>${fmt(it.unit_price)}</td><td>${fmt(it.qty)}</td><td>${fmtMoney(it.amount)}</td></tr>`).join('');
      // R-0203：普通行展示「本笔抵扣 + 实际申请（净额）」（10/8/2 三数齐）；
      // 无项目行展示「累计被后续申请核销」——两条互斥出现，都没有则行不渲染。
      const ded = +(rec.deducted_amount || 0);
      const lumpDed = +(rec.lump_deducted_amount || 0);
      const dedLine = ded > 1e-9
        ? `<div class="u-mt10 muted u-tar" >本次抵扣无项目请款 ${fmtMoney(ded)} · 实际申请金额（含税）${fmtMoney(round2((rec.amount_with_tax || 0) - ded))}</div>`
        : (rec.is_lump_sum && lumpDed > 1e-9
          ? `<div class="u-mt10 muted u-tar" >累计被后续计价申请抵扣 ${fmtMoney(lumpDed)}</div>` : '');
      const h = `<div >
    <div class="sec-title u-mb10">计价申请明细 · ${esc(rec.period)} · ${esc(rec.apply_date)}</div>
    <div class="u-scroll u-mxh66vh"><table><thead><tr><th>设备名称</th><th>型号规格</th><th>不含税单价</th><th>申请数量</th><th>金额(不含税)</th></tr></thead>
    <tbody>${rows || '<tr><td colspan="5" class="muted tac u-p12">无明细</td></tr>'}</tbody></table></div>
    <div class="u-mt10 muted u-tar" >共 ${rec.count} 项 · 不含税 ${fmtMoney(rec.amount_no_tax)} · 含税 ${fmtMoney(rec.amount_with_tax)}</div>${dedLine}
    <div class="u-mt14 d-flex u-jcfe"><button class="sm" data-act="closeModal">关闭</button></div></div>`;
      openModal(h, "1180px");
    }

    /* ---- Excel 导入「本次申请数量」（2026-09-16） ----
     * 与「提交」的根本区别：**本链路不写库**。后端只把 Excel 解析成一份编辑值，
     * 这里用 bulkFill 回填到页面输入框 —— 与用户在页面上逐行敲数字完全等价，
     * 包括「未保存更改」的绿色提示（markChanged 判据 = input 非空）与「重置」。
     * 落库出口仍然只有 `submitPricing` / `submitLumpPricing` 两个。
     *
     * ⚠️ 两条文案红线（后续改动勿踩）：
     *   1. 禁止出现「已导入 / 已提交 / 已生成记录」这类措辞 —— 用户会以为记录已落库；
     *   2. 「末列留空」与「填 0」语义**不同**（留空 = 沿用默认值继续申请；0 = 本条不申请），
     *      两者都必须在弹窗里写明，否则留空会被误解成「不申请」而实际提交了默认量。
     */
    function importTag(a) {
      return a === 'will_fill' ? '<span class="pill ok">已回填</span>'
        : a === 'blank' ? '<span class="pill warn">留空跳过</span>'
        : a === 'over_unpriced' ? '<span class="pill bad">超过未计价数量</span>'
        : a === 'not_found' ? '<span class="pill bad">未匹配到明细</span>'
        : a === 'ambiguous' ? '<span class="pill bad">匹配不唯一</span>'
        : '<span class="pill bad">数量非法</span>';
    }

    function openImport(cid) {
      const label = cfg.contractLabel || '';
      // 模板下载地址 = /export + 合同 API 基路径（全站导出统一挂 /export 前缀）
      const tplUrl = '/export' + apiBase + cid + '/pricing-template';
      const tplName = label + '计价申请导入模板_' + cid + '.xlsx';
      openModal(`<div class="sec-title">导入计价申请（Excel）</div>
    <div class="muted u-fs12 u-mv6-10" >基于「导出Excel」的列，在<b>末列「本次申请数量」</b>填写后导入：系统按<b>物资编码</b>匹配本合同明细（未填编码的行改按「设备名称 + 型号规格」匹配），把数量<b>回填到页面输入框</b>。<b>导入不会生成计价申请记录</b> —— 请核对「拟申请金额」后再点「提交」。</div>
    <div class="muted u-fs12 u-mv6-10" >末列<b>留空</b>的行视为「未编辑」，提交时沿用默认值（已到货 − 已计价）；想排除某行请显式填 <b>0</b>。</div>
    <div class="d-flex u-row-mb u-mb10var" >
      <button class="sm" data-act="Common.exportXlsx" data-args="${escA(JSON.stringify([('' + (tplUrl)), ('' + (tplName))]))}">下载导入模板</button>
      <span class="muted u-fs12">（列与「导出Excel」一致，末列已预填默认申请数量）</span>
    </div>
    <input type="file" id="imp_pa_file" accept=".xlsx">
    <div class="u-mt12 u-row u-df" >
      <button class="sm" data-act="${cfg.ns}.importPricingApply" data-write data-args="${escA(JSON.stringify([(cid)]))}">开始导入</button>
      <button class="ghost sm" data-act="closeModal">取消</button>
    </div>
    <div id="imp_pa_err" class="err"></div>`);
    }

    async function runImport(cid) {
      const fileEl = $("#imp_pa_file");
      const errEl = $("#imp_pa_err");
      const f = fileEl && fileEl.files ? fileEl.files[0] : null;
      if (!f) { if (errEl) errEl.textContent = '请先选择 Excel 文件'; return; }
      if (errEl) errEl.textContent = '解析中…';
      try {
        const res = await apiFile(`${apiBase}${cid}/pricing-applies/import-excel`, f, 'file');
        renderImportReport(res, cid);
      } catch (e) {
        if (errEl) errEl.textContent = (e && e.message) || String(e);
      }
    }

    function renderImportReport(r, cid) {
      const rows = (r.log || []).map((it) => `<tr><td>${it.row}</td><td>${esc(it.material_code || '')}</td>`
        + `<td>${esc(it.name || '')}</td><td>${esc(it.spec || '')}</td>`
        + `<td>${it.qty == null ? '<span class="muted">—</span>' : fmt(it.qty)}</td>`
        + `<td>${importTag(it.action)}</td><td class="muted u-fs12">${esc(it.reason || '')}</td></tr>`).join('');
      // 先回填、再弹结果：结果弹窗描述的必须是「已经发生」的事。顺序反过来会出现
      // 「弹窗说回填了 12 行，但下面的表格还没刷新」的瞬时不一致（用户会截图留档）。
      if (r.parsed && (r.rows || []).length) {
        const m = {};
        r.rows.forEach((x) => { m[x.item_id] = x.qty; });
        bulkFill(m);
      }
      openModal(`<div class="sec-title">计价申请导入结果</div>
    ${r.parsed ? '<div class="pill ok mv6h">解析通过，数量已回填到页面的「本次申请数量」列，请核对金额后点「提交」</div>'
      : '<div class="pill bad mv6h">存在未匹配 / 匹配不唯一 / 数量非法的行，未回填任何行</div>'}
    <div class="d-flex u-tags-wrap u-mv10-6 u-fs14 u-gap4-18">
      <div>总行数：<b>${r.total}</b></div>
      <div>已回填：<b class="c-ok">${r.filled}</b></div>
      <div>留空跳过：<b >${r.blank}</b></div>
      <div>未匹配到明细：<b class="c-bad">${r.not_found}</b></div>
      <div>匹配不唯一：<b class="c-bad">${r.ambiguous}</b></div>
      <div>数量非法：<b class="c-bad u-cwarn">${r.bad_value}</b></div>
      <div>超过未计价数量：<b class="c-bad">${r.over_unpriced}</b></div>
    </div>
    <div class="u-scroll u-mxh340" ><table><thead><tr><th>行号</th><th>物资编码</th><th>设备名称</th><th>型号规格</th><th>本次申请数量</th><th>结果</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="u-mt12 u-tags-wrap u-df" >
      ${r.parsed ? '<button class="sm" data-act="closeModal">关闭，去核对并提交</button>'
        : `<button class="ghost sm" data-act="${cfg.ns}.openPricingImport" data-args="${escA(JSON.stringify([(cid)]))}">重新选择文件</button>`}
    </div>`);
    }

    return { setPricing, bulkFill, resetPricing, markChanged, stats, openSubmitPricing, submitPricing, openLumpPricing, submitLumpPricing, showPricingApplyDetail, openImport, runImport };
  }

  global.PricingApply = { scaffold };
})(window);
