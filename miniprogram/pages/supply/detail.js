const { api } = require('../../utils/request.js');
const { hasPerm } = require('../../utils/auth.js');
const { money, num, fmtDate, todayStr, statusClass, statusText } = require('../../utils/format.js');
const { OCR_SERVICE_ID } = require('../../config.js');
const { withScanPicker } = require('../../utils/scan-picker.js');
const attApi = require('../../utils/attachments.js');
const whs = require('../../utils/warehouses.js');
const { open: openFile } = require('../../utils/files.js');

// 供货单据 kind → 展示文案（用查表替代嵌套三元，2026-10-26 审计）
const SHIPMENT_KIND_TEXT = { order: '下单', arrive: '到货' };

Page(withScanPicker({
  data: {
    id: null,
    contract: null,
    items: [],
    orders: [],
    arrivals: [],
    transfers: [],
    tab: 'items',
    // 0108：发货仓/源仓/目标都是纯外键，必须先选真仓库（服务端不再兜底）
    whOptions: [],
    // §4.7：移交源仓专用候选（只留自有仓），与全量 whOptions 分开，避免选到客户仓被后端 400
    selfWhOptions: [],
    customerWhOptions: [],
    canWrite: false,
    searchKey: '',
    filteredItems: [],
    submitting: false,
    // 扫码定位（2026-10-25）：由 utils/qr.js 跳转时带上 tab + 单号，加载完成后高亮并滚动到该条
    focusNo: '',
    focusTab: '',

    // 下单表单
    showOrder: false,
    materialOptions: [],
    purchaseOptions: [],
    orderWarn: '',
    orderErr: '',
    orderForm: {
      itemIndex: 0, item_id: null, purchase_item_id: null, pIndex: 0, pLabel: '', qty: '',
      shipment_date: '', expected_date: '', receiver: '', remark: '',
      whIndex: 0, from_warehouse_id: null,
    },

    // 到货表单
    showArrival: false,
    arrivalMaterialOptions: [],
    orderOptions: [],
    arriveWarn: '',
    arriveErr: '',
    arriveSerialList: [],
    arriveSerialWarn: '',
    // 所选下单单号的原始剩余量（数值，未格式化）。⚠️ 与 arriveForm.orderRemaining 分开存：
    // 后者是 num() 千分位后的展示串，≥1000 会变 "1,234.5"，Number() 反算是 NaN（2026-10-26 审计）。
    arriveRemainRaw: null,
    showCamera: false,
    ocrLoading: false,
    cameraError: '',
    cameraMode: 'scanCode',
    arriveForm: { itemIndex: 0, item_id: null, orderIndex: 0, order_no: '', parent_shipment_id: 0, orderLabel: '', orderRemaining: '', qty: '', shipment_date: '', receiver: '', serial_numbers: '' },
    // 移交表单
    showTransfer: false,
    transferShipOptions: [],
    transferRemainText: '',
    transferSerials: [],
    transferChecked: [],
    transferCheckedCount: 0,
    transferErr: '',
    transferForm: {
      shipIndex: 0, shipment_id: null, transferShipLabel: '',
      // v4：移交固定为 我方仓 → 客户仓（调到自有仓请走仓库管理模块的调拨）
      whIndex: 0, from_warehouse_id: null,
      toWhIndex: 0, to_warehouse_id: null,
      qty: '', transfer_date: '', handler: '',
    },
  },

  onLoad(options) {
    // 扫码进入时带 tab + focus（单号）：focus 在 navigateTo 时已 encodeURIComponent，
    // 微信一般会自动解一次；再解一次对纯单号无害，解失败则原样使用（容错）。
    const raw = options.focus || '';
    let focus = raw;
    try {
      focus = decodeURIComponent(raw);
    } catch (e) {
      focus = raw;
    }
    this.setData({
      id: Number(options.id),
      focusNo: focus,
      focusTab: options.tab || '',
    });
  },

  onShow() {
    this.setData({ canWrite: hasPerm('supply:write') });
    this.load();
  },

  async load() {
    const cid = this.data.id;
    try {
      const whOptions = await whs.list();
      const [contract, shipments, transfers] = await Promise.all([
        api.get('/supply-contracts/' + cid),
        api.get('/supply-contracts/' + cid + '/shipments'),
        api.get('/supply-contracts/' + cid + '/transfers'),
      ]);
      contract.statusClass = statusClass(contract.status);
      contract.statusText = statusText(contract.status);
      contract.signDate = fmtDate(contract.sign_date);
      contract.amountText = money(contract.total_amount);
      contract.taxRateText = (Number(contract.tax_rate || 0) * 100).toFixed(2) + '%';
      contract.orderedAmountText = money(contract.ordered_amount);
      contract.pricedAmountText = money(contract.priced_amount);
      contract.appliedAmountText = money(contract.applied_amount);
      contract.receivedAmountText = money(contract.received_amount);
      (contract.items || []).forEach((it) => {
        it.amountText = money(it.line_amount);
        it.plannedText = num(it.planned_qty) + ' ' + (it.unit || '');
        it.priceText = money(it.unit_price);
        it.deliveredText = num(it.delivered_qty);
        it.arrivedText = num(it.arrived_qty);
        it.transferredText = num(it.transferred_qty);
        it.pricedText = num(it.priced_qty);
        it.unorder = Math.round((Number(it.planned_qty || 0) - Number(it.delivered_qty || 0)) * 10000) / 10000;
        it.unarrive = Math.round((Number(it.delivered_qty || 0) - Number(it.arrived_qty || 0)) * 10000) / 10000;
      });
      const sList = (shipments || []).map((s) => ({
        ...s,
        dateText: fmtDate(s.shipment_date),
        kindText: SHIPMENT_KIND_TEXT[s.kind] || s.kind,
        qtyText: num(s.qty),
      }));
      const orders = sList.filter((s) => s.kind === 'order');
      const arrivals = sList.filter((s) => s.kind === 'arrive');
      (transfers || []).forEach((t) => {
        t.dateText = fmtDate(t.transfer_date);
        t.qtyText = num(t.qty);
      });
      this.setData({
        whOptions,
        contract, items: contract.items || [], orders, arrivals, transfers,
      });
      this.applyFilter();
      this.applyFocus();
    } catch (e) {
      wx.showToast({ title: (e && e.detail) || '加载失败', icon: 'none' });
    }
  },

  /** 扫码定位：切到目标 tab、给命中行打 hl 标记、滚动到可视区。
   *
   * 只在首次加载后执行一次（执行完清空 focusNo）——否则从其它页返回本页时
   * onShow 会重新 load，又把人拽回同一行，用户想继续看别的记录时体验很差。
   */
  applyFocus() {
    const no = this.data.focusNo;
    if (!no) return;
    const tab = this.data.focusTab;
    const keyByTab = { order: 'orders', arrive: 'arrivals', transfer: 'transfers' };
    const key = keyByTab[tab];
    const match = (x) => String(x.shipment_no || '') === no || String(x.transfer_no || '') === no;
    const mark = (arr) => (arr || []).map((x) => Object.assign({}, x, { hl: match(x) }));

    const patch = {
      orders: mark(this.data.orders),
      arrivals: mark(this.data.arrivals),
      transfers: mark(this.data.transfers),
      focusNo: '',
    };
    if (key) patch.tab = tab;
    this.setData(patch);

    const hit = key ? (patch[key] || []).filter(match)[0] : null;
    if (!hit) return;
    // 等 setData 渲染完成再量位置；tab 切换后目标节点此时才真正存在
    setTimeout(() => {
      wx.pageScrollTo({
        selector: '#row-' + key + '-' + hit.id,
        offsetTop: -80,
        duration: 300,
      });
    }, 350);
  },

  switchTab(e) {
    this.setData({ tab: e.currentTarget.dataset.t });
  },

  /** 引导条：从明细跳到「到货」（最常用的凭证 tab）。 */
  goVoucher() {
    this.setData({ tab: 'arrive' });
  },

  // ---------- 物资明细关键字过滤 ----------
  onSearchInput(e) {
    this.setData({ searchKey: e.detail.value });
    this.applyFilter();
  },
  clearSearch() {
    this.setData({ searchKey: '' });
    this.applyFilter();
  },
  applyFilter() {
    const key = (this.data.searchKey || '').trim().toLowerCase();
    const items = this.data.items || [];
    const filtered = key
      ? items.filter((it) =>
          [it.name, it.spec, it.material_code]
            .filter(Boolean)
            .some((v) => String(v).toLowerCase().includes(key))
        )
      : items.slice();
    this.setData({ filteredItems: filtered });
  },

  // ---------------- 供货下单 ----------------
  async openOrder() {
    if (!this.data.items.length) {
      wx.showToast({ title: '该合同暂无物资明细', icon: 'none' });
      return;
    }
    const materialOptions = (this.data.items || []).map((it) => ({
      id: it.id,
      material_id: it.material_id,
      label: (it.material_code || '') + ' | ' + it.name + ' | 未下单 ' + num(it.unorder),
    }));
    const first = this.data.items[0];
    this.setData({
      showOrder: true,
      materialOptions,
      purchaseOptions: [{ purchase_item_id: 0, label: '不选择（仅供货下单）' }],
      orderWarn: '',
      orderErr: '',
      orderForm: {
        itemIndex: 0,
        item_id: first.id,
        purchase_item_id: null,
        pIndex: 0,
        pLabel: '不选择（仅供货下单）',
        qty: '',
        shipment_date: todayStr(),
        expected_date: '',
        receiver: '',
        whIndex: whs.indexOf(this.data.whOptions, whs.defaultId(this.data.whOptions)),
        from_warehouse_id: whs.defaultId(this.data.whOptions),
        remark: '',
      },
    });
    this.loadPurchaseCandidates(first.material_id, this.data.id);
  },
  onOrderItem(e) {
    const idx = Number(e.detail.value);
    const it = this.data.materialOptions[idx];
    this.setData({
      'orderForm.itemIndex': idx,
      'orderForm.item_id': it.id,
      'orderForm.purchase_item_id': null,
      'orderForm.pIndex': 0,
      'orderForm.pLabel': '不选择（仅供货下单）',
      purchaseOptions: [{ purchase_item_id: 0, label: '不选择（仅供货下单）' }],
      orderWarn: '',
      orderErr: '',
    });
    this.loadPurchaseCandidates(it.material_id, this.data.id);
  },
  async loadPurchaseCandidates(materialId, supplyContractId) {
    // 竞态闸门（2026-10-26 审计）：快速切换物资时，先发的慢响应不得覆盖后发结果，
    // 否则下拉里会残留上一个物料的采购项，余量口径随之错位。
    const seq = (this._purchaseOptSeq = (this._purchaseOptSeq || 0) + 1);
    if (!materialId) {
      this.setData({ purchaseOptions: [{ purchase_item_id: 0, label: '该物资未关联物资库（仅供货下单）' }] });
      return;
    }
    try {
      const arr = await api.get(
        '/purchase-contracts/candidate-items?material_id=' + materialId + '&supply_contract_id=' + supplyContractId
      );
      if (seq !== this._purchaseOptSeq) return;
      const opts = [{ purchase_item_id: 0, label: '不选择（仅供货下单）' }].concat(
        (arr || []).map((x) => ({
          purchase_item_id: x.purchase_item_id,
          remaining_qty: x.remaining_qty,
          label: x.contract_no + ' | ' + x.name + ' | 未下单 ' + num(x.remaining_qty),
        }))
      );
      this.setData({ purchaseOptions: opts });
    } catch (e) {
      if (seq !== this._purchaseOptSeq) return;
      this.setData({ purchaseOptions: [{ purchase_item_id: 0, label: '加载失败（仅供货下单）' }] });
    }
  },
  onOrderPItem(e) {
    const idx = Number(e.detail.value);
    const opt = this.data.purchaseOptions[idx];
    this.setData({
      'orderForm.pIndex': idx,
      'orderForm.purchase_item_id': opt.purchase_item_id || null,
      'orderForm.pLabel': opt.label,
      orderWarn: '',
      orderErr: '',
    });
    this.checkOrderQty();
  },
  onOrderField(e) {
    const f = e.currentTarget.dataset.f;
    this.setData({ ['orderForm.' + f]: e.detail.value });
    if (f === 'qty') this.checkOrderQty();
  },
  onOrderWh(e) {
    const idx = Number(e.detail.value);
    const w = this.data.whOptions[idx];
    this.setData({ 'orderForm.whIndex': idx, 'orderForm.from_warehouse_id': w ? w.id : null });
  },
  checkOrderQty() {
    const f = this.data.orderForm;
    const q = Number(f.qty);
    const it = this.data.items[f.itemIndex];
    const rem = it ? Number(it.unorder) || 0 : 0;
    let warn = '';
    if (q > 0 && q > rem + 1e-9) warn = '本次下单数量(' + q + ')已超过该物资未下单数量(' + rem + ')';
    if (!warn && f.purchase_item_id) {
      const opt = this.data.purchaseOptions[f.pIndex];
      const prem = opt ? Number(opt.remaining_qty) || 0 : 0;
      if (q > 0 && q > prem + 1e-9) warn = '本次数量(' + q + ')超过所选采购合同该物资的未下单数量(' + prem + ')';
    }
    this.setData({ orderWarn: warn });
  },
  async submitOrder() {
    if (this.data.submitting) return; // 防连点重复下单（P1-24）
    const f = this.data.orderForm;
    const q = Number(f.qty);
    if (!f.item_id) {
      this.setData({ orderErr: '请选择物资' });
      return;
    }
    if (!(q > 0)) {
      this.setData({ orderErr: '数量必须大于 0' });
      return;
    }
    const it = this.data.items[f.itemIndex];
    const rem = it ? Number(it.unorder) || 0 : 0;
    if (q > rem + 1e-9) {
      this.setData({ orderErr: '本次下单数量(' + q + ')已超过该物资未下单数量(' + rem + ')，无法下单' });
      return;
    }
    if (f.purchase_item_id) {
      const opt = this.data.purchaseOptions[f.pIndex];
      const prem = opt ? Number(opt.remaining_qty) || 0 : 0;
      if (q > prem + 1e-9) {
        this.setData({ orderErr: '本次数量(' + q + ')超过所选采购合同该物资的未下单数量(' + prem + ')，无法下单' });
        return;
      }
    } else {
      const ok = await new Promise((res) =>
        wx.showModal({
          title: '提示',
          content: '未选择对应的采购合同，确定不选择对应的采购合同下单吗？',
          success: res,
        })
      );
      if (!ok.confirm) return;
    }
    if (!f.from_warehouse_id) {
      this.setData({ orderErr: '请选择目的仓（必选）' });
      return;
    }
    this.setData({ submitting: true, orderErr: '' });
    const body = {
      item_id: f.item_id,
      qty: q,
      shipment_date: f.shipment_date,
      receiver: f.receiver || '',
      // 发货仓必填：自有仓出库 = 库存减少；客户仓出库 = 货已在客户处（后端按所有者判定）
      to_warehouse_id: f.from_warehouse_id,
      kind: 'order',
    };
    if (f.purchase_item_id) {
      body.purchase_item_id = f.purchase_item_id;
      if (f.expected_date) body.expected_date = f.expected_date;
    }
    if (f.remark) body.remark = f.remark;
    try {
      await api.post('/supply-contracts/' + this.data.id + '/shipments', body);
      wx.showToast({ title: f.purchase_item_id ? '已下单，并同步采购下单与供需匹配' : '已记录下单', icon: 'success' });
      this.setData({ showOrder: false });
      this.load();
    } catch (e) {
      this.setData({ orderErr: (e && e.detail) || '保存失败' });
    } finally {
      this.setData({ submitting: false });
    }
  },
  closeSheet() {
    this.setData({ showOrder: false });
  },

  // ---------------- 供货到货 ----------------
  async openArrival() {
    if (!this.data.items.length) {
      wx.showToast({ title: '该合同暂无物资明细', icon: 'none' });
      return;
    }
    // 到货跟踪：物资候选项 = 未到货数量 > 0 的明细（已全部到账的不出现）。
    // 供货到货强制关联下单项号（后端 create_shipment 校验）⇒ 明细级
    // delivered-arrived 恒等于「Σ 各下单剩余」，与「对应下单项号」下拉同口径。
    const pending = (this.data.items || []).filter((it) => (Number(it.unarrive) || 0) > 1e-9);
    if (!pending.length) {
      wx.showToast({ title: '没有未到货的物资，可能已全部到账', icon: 'none' });
      return;
    }
    const arrivalMaterialOptions = pending.map((it) => ({
      id: it.id,
      material_id: it.material_id,
      label: (it.material_code || '') + ' | ' + it.name + ' | 未到货 ' + num(it.unarrive),
    }));
    const first = pending[0];
    this.setData({
      showArrival: true,
      arrivalMaterialOptions,
      orderOptions: [{ shipment_no: '', label: '请选择对应下单单号', remaining: '' }],
      arriveWarn: '',
      arriveErr: '',
      arriveSerialList: [],
      arriveSerialWarn: '',
      arriveRemainRaw: null,
      arriveForm: {
        itemIndex: 0,
        item_id: first.id,
        orderIndex: 0,
        order_no: '',
        orderLabel: '请选择对应下单单号',
        orderRemaining: '',
        qty: '',
        shipment_date: todayStr(),
        receiver: '',
        serial_numbers: '',
      },
    });
    this.loadArriveOrders(first.id);
  },
  onArriveItem(e) {
    const idx = Number(e.detail.value);
    const it = this.data.arrivalMaterialOptions[idx];
    this.setData({
      'arriveForm.itemIndex': idx,
      'arriveForm.item_id': it.id,
      'arriveForm.orderIndex': 0,
      'arriveForm.order_no': '',
      'arriveForm.orderLabel': '请选择对应下单单号',
      'arriveForm.orderRemaining': '',
      arriveRemainRaw: null,
      orderOptions: [{ shipment_no: '', label: '请选择对应下单单号', remaining: '' }],
      arriveWarn: '',
      arriveErr: '',
    });
    this.loadArriveOrders(it.id);
  },
  async loadArriveOrders(itemId) {
    // 竞态闸门（2026-10-26 审计）：同 loadPurchaseCandidates，避免切物资后下拉仍是上一个物资的单号
    const seq = (this._arriveOrderSeq = (this._arriveOrderSeq || 0) + 1);
    const cid = this.data.id;
    try {
      const orders = await api.get('/supply-contracts/' + cid + '/orders?item_id=' + itemId);
      if (seq !== this._arriveOrderSeq) return;
      if ((orders || []).length) {
        const opts = [{ shipment_no: '', label: '请选择对应下单单号', remaining: '' }].concat(
          (orders || []).map((o) => ({
            id: o.id,
            shipment_no: o.shipment_no,
            remaining: o.remaining,
            label: o.shipment_no + '（下单 ' + num(o.qty) + ' / 剩余 ' + num(o.remaining) + '）',
          }))
        );
        this.setData({ orderOptions: opts });
      } else {
        this.setData({ orderOptions: [{ shipment_no: '', label: '该物资暂无下单单号', remaining: '' }] });
      }
    } catch (e) {
      if (seq !== this._arriveOrderSeq) return;
      this.setData({ orderOptions: [{ shipment_no: '', label: '加载失败，请重试', remaining: '' }] });
    }
  },
  onArriveOrder(e) {
    const idx = Number(e.detail.value);
    const opt = this.data.orderOptions[idx];
    // 展示串走 num()（千分位），算术用原始数值另存 —— 两者必须分开，见 arriveRemainRaw 注释
    const rawRem = opt.remaining === null || opt.remaining === undefined || opt.remaining === ''
      ? null
      : Number(opt.remaining);
    this.setData({
      'arriveForm.orderIndex': idx,
      'arriveForm.order_no': opt.shipment_no || '',
      'arriveForm.parent_shipment_id': opt.id || 0,
      'arriveForm.orderLabel': opt.label,
      'arriveForm.orderRemaining': rawRem === null ? '' : num(rawRem),
      arriveRemainRaw: rawRem,
      arriveWarn: '',
      arriveErr: '',
    });
    this.checkArriveQty();
  },
  onArriveField(e) {
    const f = e.currentTarget.dataset.f;
    this.setData({ ['arriveForm.' + f]: e.detail.value });
    if (f === 'qty') this.checkArriveQty();
    if (f === 'qty' || f === 'serial_numbers') this.checkArriveSerials();
  },
  checkArriveQty() {
    const f = this.data.arriveForm;
    const q = Number(f.qty);
    // ⚠️ 取原始数值，不要反算展示串：f.orderRemaining 经 num() 千分位后（≥1000）Number() 得 NaN，
    //    超量提示会静默消失（2026-10-26 审计）。
    const raw = this.data.arriveRemainRaw;
    const rem = raw === null || raw === undefined ? NaN : Number(raw);
    let warn = '';
    if (!isNaN(rem) && q > 0 && q > rem + 1e-9) {
      warn = '本次到货数量(' + q + ')已超过本单剩余未到货数量(' + rem + ')，请核对';
    }
    this.setData({ arriveWarn: warn });
  },
  async submitArrival() {
    if (this.data.submitting) return; // 防连点重复到货（P1-24）
    const f = this.data.arriveForm;
    const q = Number(f.qty);
    if (!f.item_id) {
      this.setData({ arriveErr: '请选择物资' });
      return;
    }
    if (!f.order_no) {
      this.setData({ arriveErr: '请选择对应的下单单号' });
      return;
    }
    if (!(q > 0)) {
      this.setData({ arriveErr: '数量必须大于 0' });
      return;
    }
    // 序列号：选填；填写时非空行数须与到货数量一致，且不得重复
    const serials = (f.serial_numbers || '')
      .split('\n')
      .map((x) => x.trim())
      .filter(Boolean);
    if (serials.length) {
      if (Math.abs(q - serials.length) > 1e-9) {
        this.setData({ arriveErr: '序列号数量(' + serials.length + ')与到货数量(' + q + ')不一致' });
        return;
      }
      // 用 Set 而非对象：序列号可能是 constructor / toString 这类原型链键，对象键会误判重复
      const seen = new Set();
      let dup = false;
      for (const s of serials) {
        if (seen.has(s)) { dup = true; break; }
        seen.add(s);
      }
      if (dup) {
        this.setData({ arriveErr: '设备序列号存在重复，请修正后再保存' });
        return;
      }
    }
    this.setData({ submitting: true, arriveErr: '' });
    const body = {
      item_id: f.item_id,
      qty: q,
      shipment_date: f.shipment_date,
      receiver: f.receiver || '',
      parent_shipment_id: f.parent_shipment_id,
      kind: 'arrive',
    };
    if (serials.length) body.serial_numbers = serials.join('\n');
    try {
      await api.post('/supply-contracts/' + this.data.id + '/shipments', body);
      wx.showToast({ title: '已记录到货', icon: 'success' });
      this.setData({ showArrival: false });
      this.load();
    } catch (e) {
      this.setData({ arriveErr: (e && e.detail) || '保存失败' });
    } finally {
      this.setData({ submitting: false });
    }
  },
  // 实时校验序列号：重复项红底高亮 + 数量一致性提示（对齐 web 端 oninput 校验）
  checkArriveSerials() {
    const f = this.data.arriveForm;
    const raw = (f.serial_numbers || '').trim();
    if (!raw) {
      this.setData({ arriveSerialList: [], arriveSerialWarn: '' });
      return;
    }
    const list = raw.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    // Map 计数而非对象：避免 constructor / toString 等原型链键污染判断
    const seen = new Map();
    list.forEach((s) => {
      seen.set(s, (seen.get(s) || 0) + 1);
    });
    const dup = Array.from(seen.keys()).filter((s) => seen.get(s) > 1);
    const dupSet = new Set(dup);
    const serialList = list.map((s) => ({ s, dup: dupSet.has(s) }));
    const q = Number(f.qty);
    let warn = '';
    if (dup.length) warn = '序列号存在重复（' + dup.length + ' 个）：' + dup.join('、');
    if (q > 0 && Math.abs(q - list.length) > 1e-9) {
      warn = (warn ? warn + '；' : '') + '序列号数量(' + list.length + ')与到货数量(' + q + ')不一致';
    }
    this.setData({ arriveSerialList: serialList, arriveSerialWarn: warn });
  },
  closeArrival() {
    this.setData({ showArrival: false });
  },

  // ---------------- 拍照识别序列号 ----------------
  openCamera() {
    const open = () => {
      this.resetScanState();
      this.setData({ showCamera: true, cameraError: '', cameraMode: 'scanCode' });
    };
    wx.getSetting({
      success: (res) => {
        if (res.authSetting['scope.camera']) {
          open();
        } else {
          wx.authorize({
            scope: 'scope.camera',
            success: open,
            fail: () => {
              wx.showModal({
                title: '需要相机权限',
                content: '拍照识别序列号需要相机权限，请在设置中开启',
                confirmText: '去设置',
                success: (m) => { if (m.confirm) wx.openSetting(); },
              });
            },
          });
        }
      },
      fail: open,
    });
  },
  closeCamera() {
    this.setData({ showCamera: false, cameraError: '', cameraMode: 'scanCode', showScanPicker: false });
  },
  switchCameraMode(e) {
    const m = e.currentTarget.dataset.m;
    if (m === this.data.cameraMode) return;
    this.setData({ cameraMode: m, cameraError: '', showScanPicker: false });
  },
  // onCameraScan / 候选列表 / 确认导入 见 utils/scan-picker.js（扫码结果先入候选，确认后才写入）
  onCameraError() {
    this.setData({ showCamera: false, cameraError: '相机启动失败，请检查权限或手动输入' });
    wx.showModal({
      title: '相机不可用',
      content: '无法访问相机，请到系统设置中开启相机权限，或手动输入序列号。',
      showCancel: false,
    });
  },
  takePhoto() {
    const cameraCtx = wx.createCameraContext();
    cameraCtx.takePhoto({
      quality: 'high',
      success: (res) => {
        this.setData({ showCamera: false });
        this.doOcr(res.tempImagePath);
      },
      fail: (err) => {
        this.setData({ cameraError: '拍照失败：' + ((err && err.errMsg) || '未知错误') });
        wx.showToast({ title: '拍照失败，请重试', icon: 'none' });
      },
    });
  },
  doOcr(tempFilePath) {
    // 服务市场 API 依赖「服务市场」开通与基础库能力：缺失时 invokeService 是同步 TypeError，
    // 会绕过 complete 回调，让 ocrLoading 永久为 true（页面卡在 loading，2026-10-26 审计）。
    if (!wx.serviceMarket || typeof wx.serviceMarket.invokeService !== 'function') {
      wx.showModal({
        title: '识别不可用',
        content: '当前微信环境不支持服务市场 OCR，请手动输入序列号，或改用扫码模式。',
        showCancel: false,
      });
      return;
    }
    this.setData({ ocrLoading: true });
    try {
      wx.serviceMarket.invokeService({
        service: OCR_SERVICE_ID,
        api: 'OcrAllInOne',
        data: {
          img_url: new wx.serviceMarket.CDN({ type: 'filePath', filePath: tempFilePath }),
          data_type: 3,
          ocr_type: 8,
        },
        success: (res) => {
          const lines = this.extractOcrLines(res);
          if (!lines.length) {
            wx.showToast({ title: '未识别到文字，请手动输入', icon: 'none' });
            return;
          }
          // 不直接写入：先进入候选确认窗，用户勾选后再导入
          this.collectOcrLines(lines);
        },
        fail: (err) => {
          wx.showModal({
            title: '识别失败',
            content: 'OCR 服务调用失败（' + ((err && err.errMsg) || '未知错误') + '）。请确认已在微信公众平台服务市场开通 OCR 服务（正式 AppID），或使用游客号时改用手动输入。',
            showCancel: false,
          });
        },
        complete: () => this.setData({ ocrLoading: false }),
      });
    } catch (err) {
      // 同步抛错（如 CDN 构造失败）：必须自己收尾，否则 loading 卡死
      this.setData({ ocrLoading: false });
      wx.showModal({
        title: '识别不可用',
        content: 'OCR 调用异常（' + ((err && err.message) || '未知错误') + '），请改用手动输入。',
        showCancel: false,
      });
    }
  },
  // 鲁棒解析：服务市场返回结构因服务商而异，尝试多种常见路径
  extractOcrLines(res) {
    let data = res && res.data;
    if (typeof data === 'string') {
      try { data = JSON.parse(data); } catch (e) { data = null; }
    }
    if (!data) return [];
    const texts = [];
    const pushArr = (arr) => {
      if (!Array.isArray(arr)) return;
      arr.forEach((it) => {
        if (it == null) return;
        const t =
          it.text || it.DetectedText || it.itemstring || it.word || (typeof it === 'string' ? it : '');
        if (t) texts.push(String(t));
      });
    };
    if (data.Result) {
      const r = data.Result;
      if (r.TextDetections) pushArr(r.TextDetections);
      if (r.items) pushArr(r.items);
      if (typeof r === 'string') texts.push(r);
    }
    if (data.ocr_res) {
      if (data.ocr_res.TextDetections) pushArr(data.ocr_res.TextDetections);
      if (data.ocr_res.items) pushArr(data.ocr_res.items);
    }
    if (data.TextDetections) pushArr(data.TextDetections);
    if (data.items) pushArr(data.items);
    if (typeof data.result === 'string') texts.push(data.result);
    if (typeof data.text === 'string') texts.push(data.text);
    const raw = texts.join('\n');
    const lines = raw
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean)
      .flatMap((s) => s.split(/[\s,，;；\t]+/))
      .map((s) => s.trim())
      .filter(Boolean);
    return lines;
  },

  // ---------------- 供货移交 ----------------
  async openTransfer() {
    let shipOptions = [];
    let remainTip = '';
    try {
      const arr = await api.get('/supply-contracts/' + this.data.id + '/arrivals-for-transfer');
      const avail = (arr || []).filter((s) => s.remaining > 1e-9);
      if (!avail.length) {
        remainTip = (arr && arr.length) ? '所有到货单均已移交完毕，无可移交余量' : '该合同暂无到货单，请先登记到货';
      }
      shipOptions = avail.map((s) => ({
        id: s.id,
        shipment_no: s.shipment_no,
        material_code: s.material_code,
        remaining: s.remaining,
        serial_numbers: s.serial_numbers || '',
        label: s.shipment_no + (s.material_code ? '（' + s.material_code + '）' : '') +
          ' 到货' + num(s.qty) + ' / 已移交' + num(s.transferred_qty) + ' / 剩余' + num(s.remaining),
      }));
    } catch (e) {
      remainTip = '到货单加载失败，请重试';
    }
    // 默认选中首个到货单（2026-10-26 审计）：picker 的 value/label 必须与实际提交的 shipment_id 同源。
    // 原实现把 label 填成首项、shipment_id 却留 null ⇒「看着已选中、点保存报必选」；
    // 序列号候选与剩余提示也要一并对齐，否则默认选中单的序列号约束会被整段跳过。
    const first = shipOptions.length ? shipOptions[0] : null;
    // §4.7：与后端 create_transfer 同口径收口下拉 —— 源仓只留自有仓
    //       （fw.owner_type != OWNER_SELF ⇒ 400），目标只留「本合同客户」名下的客户仓
    //       （tw.owner_customer_id != contract.customer_id ⇒ 400）。
    const selfWhs = (this.data.whOptions || []).filter((w) => w.owner_type === 'self');
    const customerId = Number(this.data.contract && this.data.contract.customer_id);
    const customerWhs = (this.data.whOptions || []).filter((w) =>
      w.owner_type === 'customer' && Number(w.owner_customer_id) === customerId);
    const defaultSelfId = whs.defaultId(selfWhs);
    const firstSerials = first && first.serial_numbers
      ? first.serial_numbers.split(/\r?\n/).map((x) => x.trim()).filter(Boolean)
      : [];
    this.setData({
      showTransfer: true,
      transferShipOptions: shipOptions,
      selfWhOptions: selfWhs,
      customerWhOptions: customerWhs,
      transferRemainText: first ? ('该到货单剩余可移交 ' + num(first.remaining)) : remainTip,
      transferSerials: firstSerials,
      transferChecked: [],
      transferCheckedCount: 0,
      transferErr: '',
      transferForm: {
        shipIndex: 0,
        shipment_id: first ? first.id : null,
        transferShipLabel: first ? first.label : '请选择到货单',
        // v4：移交固定为 我方仓 → 客户仓；调到自有仓请走仓库管理模块的调拨
        whIndex: whs.indexOf(selfWhs, defaultSelfId),
        from_warehouse_id: defaultSelfId,
        toWhIndex: 0,
        to_warehouse_id: (customerWhs[0] || {}).id || null,
        qty: '',
        transfer_date: todayStr(),
        handler: '',
      },
    });
  },
  onTransferShip(e) {
    const idx = Number(e.detail.value);
    const opt = this.data.transferShipOptions[idx];
    const serials = opt && opt.serial_numbers
      ? opt.serial_numbers.split(/\r?\n/).map((x) => x.trim()).filter(Boolean)
      : [];
    this.setData({
      'transferForm.shipIndex': idx,
      'transferForm.shipment_id': opt ? opt.id : null,
      'transferForm.transferShipLabel': opt ? opt.label : '请选择到货单',
      transferSerials: serials,
      transferChecked: [],
      transferCheckedCount: 0,
      transferRemainText: opt ? ('该到货单剩余可移交 ' + num(opt.remaining)) : '',
    });
  },
  onTransferWh(e) {
    const idx = Number(e.detail.value);
    // §4.7：源仓 picker 现在挂在 selfWhOptions 上，索引必须同源，不能再去全量 whOptions 取
    const w = (this.data.selfWhOptions || [])[idx];
    this.setData({ 'transferForm.whIndex': idx, 'transferForm.from_warehouse_id': w ? w.id : null });
  },
  /** 目标类型：warehouse=我方仓（调拨）/ customer=客户地址（出库）。 */
  onTransferToWh(e) {
    const idx = Number(e.detail.value);
    const w = (this.data.customerWhOptions || [])[idx];
    this.setData({ 'transferForm.toWhIndex': idx, 'transferForm.to_warehouse_id': w ? w.id : null });
  },
  onTransferField(e) {
    const f = e.currentTarget.dataset.f;
    this.setData({ ['transferForm.' + f]: e.detail.value });
  },
  onTransferSerialCheck(e) {
    const checked = e.detail.value || [];
    this.setData({ transferChecked: checked, transferCheckedCount: checked.length });
  },
  async submitTransfer() {
    if (this.data.submitting) return; // 防连点重复移交（P1-24）
    const f = this.data.transferForm;
    const q = Number(f.qty);
    if (!f.shipment_id) {
      this.setData({ transferErr: '请选择关联到货单（必选）' });
      return;
    }
    if (!(q > 0)) {
      this.setData({ transferErr: '移交数量必须大于 0，禁止保存' });
      return;
    }
    const serials = this.data.transferSerials || [];
    if (serials.length) {
      const checked = this.data.transferChecked || [];
      if (Math.abs(checked.length - q) > 1e-9) {
        this.setData({ transferErr: '勾选的序列号数量(' + checked.length + ')必须等于移交数量(' + q + ')，不可多也不可少' });
        return;
      }
    }
    if (!f.from_warehouse_id) {
      this.setData({ transferErr: '请选择源仓（必选）' });
      return;
    }
    if (!f.to_warehouse_id) {
      this.setData({ transferErr: '请选择客户仓（移交目的只能是客户仓）' });
      return;
    }
    this.setData({ submitting: true, transferErr: '' });
    const body = {
      shipment_id: f.shipment_id,
      from_warehouse_id: f.from_warehouse_id,
      qty: q,
      transfer_date: f.transfer_date,
      handler: f.handler || '',
    };
    // v4：移交 = 我方仓 → 客户仓（失去所有权）；调到自有仓请走仓库管理模块的调拨
    body.to_warehouse_id = f.to_warehouse_id;
    if (serials.length) body.serial_numbers = (this.data.transferChecked || []).join('\n');
    try {
      await api.post('/supply-contracts/' + this.data.id + '/transfers', body);
      wx.showToast({ title: '已记录移交', icon: 'success' });
      this.setData({ showTransfer: false });
      this.load();
    } catch (err) {
      this.setData({ transferErr: (err && err.detail) || '保存失败' });
    } finally {
      this.setData({ submitting: false });
    }
  },
  closeTransfer() {
    this.setData({ showTransfer: false });
  },

  // ---------------- 现场照片（到货 / 移交） ----------------
  // ⚠️ 懒加载：默认不发请求，展开某一条时才拉它的附件。
  //    合同下几十条到货记录时，进页面就并发拉全部附件会瞬间打满微信 10 并发上限。
  // ⚠️ 上传成功后只 append 到该条记录，**不整页 load()** —— 否则用户刚滑到的位置会被重置。
  _rowIndex(listKey, id) {
    return (this.data[listKey] || []).findIndex((x) => x.id === id);
  },

  async toggleAtt(e) {
    const ds = e.currentTarget.dataset;
    const listKey = ds.list;
    const idx = this._rowIndex(listKey, Number(ds.id));
    if (idx < 0) return;
    const row = this.data[listKey][idx];
    if (row.attLoaded) {
      this.setData({ [`${listKey}[${idx}].attOpen`]: !row.attOpen });
      return;
    }
    try {
      const { items } = await attApi.list(ds.ownerType, Number(ds.id), { limit: 100 });
      this.setData({
        [`${listKey}[${idx}].attachments`]: items,
        [`${listKey}[${idx}].attLoaded`]: true,
        [`${listKey}[${idx}].attOpen`]: true,
      });
    } catch (err) {
      wx.showToast({ title: (err && err.detail) || '附件加载失败', icon: 'none' });
    }
  },

  openAtt(e) {
    const ds = e.currentTarget.dataset;
    const idx = this._rowIndex(ds.list, Number(ds.id));
    if (idx < 0) return;
    const row = this.data[ds.list][idx];
    const att = (row.attachments || [])[Number(ds.ai)];
    if (att) openFile(att);
  },

  async addAtt(e) {
    const ds = e.currentTarget.dataset;
    const listKey = ds.list;
    const ownerId = Number(ds.id);
    const idx = this._rowIndex(listKey, ownerId);
    if (idx < 0) return;
    const paths = await attApi.chooseImages(9);
    if (!paths.length) return;
    const { ok, failed } = await attApi.upload(ds.ownerType, ownerId, paths);
    if (ok.length) {
      const row = this.data[listKey][idx];
      this.setData({
        [`${listKey}[${idx}].attachments`]: (row.attachments || []).concat(ok),
        [`${listKey}[${idx}].attLoaded`]: true,
        [`${listKey}[${idx}].attOpen`]: true,
      });
      wx.showToast({ title: '已上传 ' + ok.length + ' 张', icon: 'success' });
    }
    if (failed.length) {
      wx.showModal({
        title: '部分上传失败',
        content: failed.slice(0, 3).join('；') + (failed.length > 3 ? '（共 ' + failed.length + ' 条失败）' : ''),
        showCancel: false,
      });
    }
  },

  // 序列号字段路径（扫码候选导入用，见 utils/scan-picker.js）
  serialPath() {
    return 'arriveForm.serial_numbers';
  },
}));
