const { api } = require('../../utils/request.js');
const { hasPerm } = require('../../utils/auth.js');
const { money, num, fmtDate, todayStr, statusClass, statusText } = require('../../utils/format.js');
const { OCR_SERVICE_ID } = require('../../config.js');
const { withScanPicker } = require('../../utils/scan-picker.js');
const attApi = require('../../utils/attachments.js');
const whs = require('../../utils/warehouses.js');
const { open: openFile } = require('../../utils/files.js');

Page(withScanPicker({
  data: {
    id: null,
    contract: null,
    items: [],
    orders: [],
    arrivals: [],
    tab: 'items',
    canWrite: false,
    searchKey: '',
    filteredItems: [],
    // 0108：地点是纯外键，必须先选真仓库（服务端不再有「唯一自有仓」默认兜底）
    whOptions: [],

    showOrder: false,
    orderForm: {
      itemIndex: 0, item_id: null, qty: '', order_date: '', expected_date: '', remark: '',
      whIndex: 0, warehouse_id: null,
    },

    showArrival: false,
    arrivalMaterialOptions: [],
    arrivalOrders: [],
    arrivalForm: {
      itemIndex: 0, item_id: null, qty: '', arrival_date: '', orderIndex: 0, order_no: '',
      remark: '', serial_numbers: '', whIndex: 0, warehouse_id: null,
    },
    arriveSerialList: [],
    arriveSerialWarn: '',
    showCamera: false,
    cameraMode: 'scanCode',
    cameraError: '',
    ocrLoading: false,

    // 采购签收（2026-10-25）：字段与供货「移交」同构，后端 schema 亦镜像（arrival_id ↔ shipment_id）
    signoffs: [],
    showSignoff: false,
    signoffArrivalOptions: [],
    signoffRemainText: '',
    // §4.7：当前到货单的目的仓（只读展示，v4 签收不选仓）
    signoffWarehouseName: '',
    signoffSerials: [],
    signoffChecked: [],
    signoffCheckedCount: 0,
    signoffErr: '',
    signoffForm: {
      arrivalIndex: 0,
      arrival_id: null,
      arrivalLabel: '',
      qty: '',
      signoff_date: '',
      handler: '',
    },
    // 扫码定位：由 utils/qr.js 跳转时带上 tab + 单号
    focusNo: '',
    focusTab: '',

    submitting: false,
  },

  onLoad(options) {
    // 扫码进入时带 tab + focus（单号）：focus 已 encodeURIComponent，微信一般自动解一次；
    // 再解一次对纯单号无害，解失败则原样使用（容错）。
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
    this.setData({ canWrite: hasPerm('purchase:write') });
    this.load();
  },

  async load() {
    const cid = this.data.id;
    try {
      const whOptions = await whs.list();
      const [contract, orders, arrivals, signoffs] = await Promise.all([
        api.get('/purchase-contracts/' + cid),
        api.get('/purchase-contracts/' + cid + '/orders'),
        api.get('/purchase-contracts/' + cid + '/arrivals'),
        api.get('/purchase-contracts/' + cid + '/signoffs'),
      ]);
      contract.statusClass = statusClass(contract.status);
      contract.statusText = statusText(contract.status);
      contract.signDate = fmtDate(contract.sign_date);
      contract.amountText = money(contract.total_amount);
      contract.taxRateText = (Number(contract.tax_rate || 0) * 100).toFixed(2) + '%';
      contract.orderedAmountText = money(contract.ordered_amount);
      contract.pricedAmountText = money(contract.priced_amount);
      contract.appliedAmountText = money(contract.applied_amount);
      contract.paidAmountText = money(contract.paid_amount);
      (contract.items || []).forEach((it) => {
        it.amountText = money(it.line_amount);
        it.plannedText = num(it.planned_qty) + ' ' + (it.unit || '');
        it.priceText = money(it.unit_price);
        it.orderedText = num(it.ordered_qty);
        it.arrivedText = num(it.arrived_qty);
        it.pricedText = num(it.priced_qty);
      });
      (orders || []).forEach((o) => {
        o.qtyText = num(o.qty);
        o.dateText = fmtDate(o.order_date);
        o.remainingText = num(o.remaining);
      });
      (arrivals || []).forEach((a) => {
        a.qtyText = num(a.qty);
        a.dateText = fmtDate(a.arrival_date);
      });
      (signoffs || []).forEach((s) => {
        s.qtyText = num(s.qty);
        s.dateText = fmtDate(s.signoff_date);
      });
      this.setData({
        whOptions,
        contract,
        items: contract.items || [],
        orders,
        arrivals,
        signoffs,
      });
      this.applyFilter();
      this.applyFocus();
    } catch (e) {
      wx.showToast({ title: (e && e.detail) || '加载失败', icon: 'none' });
    }
  },

  /** 扫码定位：切 tab、高亮命中行并滚动到可视区（只执行一次，见供货详情的同源说明）。 */
  applyFocus() {
    const no = this.data.focusNo;
    if (!no) return;
    const tab = this.data.focusTab;
    const keyByTab = { orders: 'orders', arrivals: 'arrivals', signoffs: 'signoffs' };
    const key = keyByTab[tab];
    const match = (x) => String(x.signoff_no || '') === no || String(x.order_no || '') === no ||
      String(x.arrival_no || '') === no;
    const mark = (arr) => (arr || []).map((x) => Object.assign({}, x, { hl: match(x) }));

    const patch = {
      orders: mark(this.data.orders),
      arrivals: mark(this.data.arrivals),
      signoffs: mark(this.data.signoffs),
      focusNo: '',
    };
    if (key) patch.tab = tab;
    this.setData(patch);

    const hit = key ? (patch[key] || []).filter(match)[0] : null;
    if (!hit) return;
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

  /** 引导条：从明细跳到「到货」（到货本身也能挂照片，签收同理）。 */
  goVoucher() {
    this.setData({ tab: 'arrivals' });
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

  // ---------------- 采购下单 ----------------
  async openOrder() {
    if (!this.data.items.length) {
      wx.showToast({ title: '该合同暂无物资明细', icon: 'none' });
      return;
    }
    const first = this.data.items[0];
    this.setData({
      showOrder: true,
      orderForm: {
        itemIndex: 0,
        item_id: first.id,
        qty: '',
        order_date: todayStr(),
        expected_date: '',
        remark: '',
        whIndex: whs.indexOf(this.data.whOptions, whs.defaultId(this.data.whOptions)),
        warehouse_id: whs.defaultId(this.data.whOptions),
      },
    });
  },
  onOrderItem(e) {
    const idx = Number(e.detail.value);
    this.setData({ 'orderForm.itemIndex': idx, 'orderForm.item_id': this.data.items[idx].id });
  },
  onOrderField(e) {
    const f = e.currentTarget.dataset.f;
    this.setData({ ['orderForm.' + f]: e.detail.value });
  },
  onOrderWh(e) {
    const idx = Number(e.detail.value);
    const w = this.data.whOptions[idx];
    this.setData({ 'orderForm.whIndex': idx, 'orderForm.warehouse_id': w ? w.id : null });
  },
  async submitOrder() {
    if (this.data.submitting) return; // 防连点重复下单（P1-24）
    const f = this.data.orderForm;
    const qty = Number(f.qty);
    if (!f.item_id || !qty || qty <= 0) {
      wx.showToast({ title: '请选择物资并填写有效数量', icon: 'none' });
      return;
    }
    // 硬性拦截：本次下单不得超过未下单数量(计划量-已下单)，与后端 purchase_order_guard 同口径
    const it = this.data.items[f.itemIndex];
    const unorder = it ? Math.round((Number(it.planned_qty || 0) - Number(it.ordered_qty || 0)) * 10000) / 10000 : 0;
    if (qty > unorder + 1e-9) {
      wx.showToast({ title: '本次下单数量(' + qty + ')已超过该物资未下单数量(' + unorder + ')，无法下单', icon: 'none' });
      return;
    }
    this.setData({ submitting: true });
    try {
      if (!f.warehouse_id) {
        wx.showToast({ title: '请选择收货仓（必选）', icon: 'none' });
        return;
      }
      await api.post('/purchase-contracts/' + this.data.id + '/orders', {
        item_id: f.item_id,
        qty,
        order_date: f.order_date,
        expected_date: f.expected_date || null,
        remark: f.remark || null,
        // 入自有仓 = 我方库存增加；入客户仓 = 直发，不动我方库存（由仓库所有者决定）
        deliver_to_warehouse_id: f.warehouse_id,
      });
      wx.showToast({ title: '下单成功', icon: 'success' });
      this.setData({ showOrder: false });
      this.load();
    } catch (e) {
      wx.showToast({ title: (e && e.detail) || '保存失败', icon: 'none' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  // ---------------- 采购到货 ----------------
  async openArrival() {
    if (!this.data.items.length) {
      wx.showToast({ title: '该合同暂无物资明细', icon: 'none' });
      return;
    }
    // 采购到货：物资候选项 = 明细级未到货数量（已下单 − 已到货）> 0 的明细，已全部到账的不出现。
    // 选定物资后的「下单单号」按**按单** remaining 过滤（v6：order.qty − Σ本单未作废到货）。
    const pending = (this.data.items || []).filter(
      (it) => Math.round((Number(it.ordered_qty || 0) - Number(it.arrived_qty || 0)) * 10000) / 10000 > 1e-9
    );
    if (!pending.length) {
      wx.showToast({ title: '没有未到货的物资，可能已全部到账', icon: 'none' });
      return;
    }
    const arrivalMaterialOptions = pending.map((it) => ({
      id: it.id,
      label: (it.material_code || '') + ' | ' + it.name + ' | 未到货 ' +
        num(Math.round((Number(it.ordered_qty || 0) - Number(it.arrived_qty || 0)) * 10000) / 10000),
    }));
    const first = pending[0];
    const arrivalOrders = this.ordersForItem(first.id);
    this.setData({
      showArrival: true,
      arrivalMaterialOptions,
      // 上次到货残留的序列号校验态必须清掉，否则重开弹层会带着旧的红底高亮
      arriveSerialList: [],
      arriveSerialWarn: '',
      arrivalForm: {
        itemIndex: 0,
        item_id: first.id,
        qty: '',
        arrival_date: todayStr(),
        whIndex: whs.indexOf(this.data.whOptions, whs.defaultId(this.data.whOptions)),
        warehouse_id: whs.defaultId(this.data.whOptions),
        orderIndex: 0,
        order_no: arrivalOrders.length ? arrivalOrders[0].order_no : '',
        remark: '',
        // ⚠️ 必须显式给：整体替换 arrivalForm 时漏掉这个键，textarea 的 value 会变成 undefined
        serial_numbers: '',
      },
      arrivalOrders,
    });
  },
  /**
   * 某明细可关联的下单单号（仅列仍有未到货余量的单）。
   *
   * v6 复核补强（2026-11-12）：`PurchaseOrderRead.remaining` 已改为**按单**
   *    （`order.qty − Σ本单未作废采购到货`），与 `create_arrival` 的按单守卫同口径。
   *    标签写「该单剩余」，并过滤 `remaining <= 0` 的单，避免选到必被拒的单。
   */
  ordersForItem(itemId) {
    return (this.data.orders || [])
      .filter((o) => o.item_id === itemId && Number(o.remaining) > 1e-9)
      .map((o) => ({
        order_no: o.order_no,
        remaining: o.remaining,
        label: o.order_no + '（下单 ' + num(o.qty) + ' · 该单剩余 ' + num(o.remaining) + '）',
      }));
  },
  onArrivalItem(e) {
    const idx = Number(e.detail.value);
    const item = this.data.arrivalMaterialOptions[idx];
    const arrivalOrders = this.ordersForItem(item.id);
    this.setData({
      'arrivalForm.itemIndex': idx,
      'arrivalForm.item_id': item.id,
      'arrivalForm.orderIndex': 0,
      'arrivalForm.order_no': arrivalOrders.length ? arrivalOrders[0].order_no : '',
      arrivalOrders,
    });
  },
  onArrivalOrder(e) {
    const idx = Number(e.detail.value);
    this.setData({
      'arrivalForm.orderIndex': idx,
      'arrivalForm.order_no': this.data.arrivalOrders[idx].order_no,
    });
  },
  onArrivalField(e) {
    const f = e.currentTarget.dataset.f;
    this.setData({ ['arrivalForm.' + f]: e.detail.value });
    if (f === 'qty' || f === 'serial_numbers') this.checkArriveSerials();
  },
  onArrivalWh(e) {
    const idx = Number(e.detail.value);
    const w = this.data.whOptions[idx];
    this.setData({ 'arrivalForm.whIndex': idx, 'arrivalForm.warehouse_id': w ? w.id : null });
  },
  async submitArrival() {
    if (this.data.submitting) return; // 防连点重复到货（P1-24）
    const f = this.data.arrivalForm;
    const qty = Number(f.qty);
    if (!f.item_id || !qty || qty <= 0) {
      wx.showToast({ title: '请选择物资并填写有效数量', icon: 'none' });
      return;
    }
    if (!this.data.arrivalOrders.length) {
      wx.showToast({ title: '该明细的下单已全部到货', icon: 'none' });
      return;
    }
    if (!f.order_no) {
      wx.showToast({ title: '请选择对应下单单号（必选）', icon: 'none' });
      return;
    }
    // 硬性拦截：本次到货不得超过**所选下单单号**的剩余未到货量。
    // v6：`PurchaseOrderRead.remaining` = order.qty − Σ本单未作废到货（按单），
    //     与后端 create_arrival 的按单守卫同口径。
    const orderOpt = this.data.arrivalOrders[f.orderIndex];
    const rem = orderOpt && orderOpt.remaining != null ? Number(orderOpt.remaining) : NaN;
    if (!isNaN(rem) && qty > rem + 1e-9) {
      wx.showToast({ title: '本次到货数量(' + qty + ')已超过该下单单号剩余未到货数量(' + rem + ')，无法到货', icon: 'none' });
      return;
    }
    // 序列号：选填；填写时非空行数须与到货数量一致，且不得重复
    const serials = (f.serial_numbers || '')
      .split('\n')
      .map((x) => x.trim())
      .filter(Boolean);
    if (serials.length) {
      if (Math.abs(qty - serials.length) > 1e-9) {
        wx.showToast({ title: '序列号数量(' + serials.length + ')与到货数量(' + qty + ')不一致', icon: 'none' });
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
        wx.showToast({ title: '设备序列号存在重复，请修正后再保存', icon: 'none' });
        return;
      }
    }
    this.setData({ submitting: true });
    try {
      if (!f.warehouse_id) {
        wx.showToast({ title: '请选择实际到仓（必选）', icon: 'none' });
        this.setData({ submitting: false });
        return;
      }
      const body = {
        item_id: f.item_id,
        qty,
        arrival_date: f.arrival_date,
        // 实际到仓（事实）：前端默认带出默认仓，但必须显式提交（服务端不再兜底）
        warehouse_id: f.warehouse_id,
        order_no: f.order_no,
        remark: f.remark || null,
      };
      if (serials.length) body.serial_numbers = serials.join('\n');
      await api.post('/purchase-contracts/' + this.data.id + '/arrivals', body);
      wx.showToast({ title: '到货成功', icon: 'success' });
      this.setData({ showArrival: false });
      this.load();
    } catch (e) {
      wx.showToast({ title: (e && e.detail) || '保存失败', icon: 'none' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  closeSheet() {
    this.setData({ showOrder: false, showArrival: false });
  },

  // ---------------- 采购签收 ----------------
  // 后端：GET /{cid}/arrivals-for-signoff 只返回「剩余可签收 > 0」的到货单；
  //       POST /{cid}/signoffs 带行锁 + purchase_signoff_guard，客户端这里同口径先拦一次。
  splitSerials(raw) {
    return String(raw || '')
      .split(/\r?\n/)
      .map((x) => x.trim())
      .filter(Boolean);
  },

  async openSignoff() {
    let opts = [];
    let tip = '';
    try {
      const arr = await api.get('/purchase-contracts/' + this.data.id + '/arrivals-for-signoff');
      const avail = (arr || []).filter((a) => Number(a.remaining) > 1e-9);
      if (!avail.length) {
        tip = (arr && arr.length) ? '所有到货单均已签收完毕，无可签收余量' : '该合同暂无到货单，请先登记到货';
      }
      opts = avail.map((a) => ({
        id: a.id,
        remaining: a.remaining,
        serial_numbers: a.serial_numbers || '',
        // §4.7：v4 签收不选仓，弹层只读展示到货目的仓（ArrivalForSignoff.warehouse_name）
        warehouse_name: a.warehouse_name || '',
        label: a.arrival_no + (a.material_code ? '（' + a.material_code + '）' : '') +
          ' 到货' + num(a.qty) + ' / 已签收' + num(a.signed_qty) + ' / 剩余' + num(a.remaining),
      }));
    } catch (e) {
      tip = '到货单加载失败，请重试';
    }
    const first = opts[0];
    this.setData({
      showSignoff: true,
      signoffArrivalOptions: opts,
      signoffRemainText: tip,
      signoffWarehouseName: first ? (first.warehouse_name || '') : '',
      signoffSerials: first ? this.splitSerials(first.serial_numbers) : [],
      signoffChecked: [],
      signoffCheckedCount: 0,
      signoffErr: '',
      signoffForm: {
        arrivalIndex: 0,
        arrival_id: first ? first.id : null,
        arrivalLabel: first ? first.label : '请选择到货单',
        qty: '',
        signoff_date: todayStr(),
        handler: '',
      },
    });
  },

  onSignoffArrival(e) {
    const idx = Number(e.detail.value);
    const opt = this.data.signoffArrivalOptions[idx];
    this.setData({
      'signoffForm.arrivalIndex': idx,
      'signoffForm.arrival_id': opt ? opt.id : null,
      'signoffForm.arrivalLabel': opt ? opt.label : '请选择到货单',
      signoffSerials: this.splitSerials(opt && opt.serial_numbers),
      signoffChecked: [],
      signoffCheckedCount: 0,
      signoffErr: '',
      signoffRemainText: opt ? ('该到货单剩余可签收 ' + num(opt.remaining)) : '',
      signoffWarehouseName: opt ? (opt.warehouse_name || '') : '',
    });
  },

  onSignoffField(e) {
    const f = e.currentTarget.dataset.f;
    this.setData({ ['signoffForm.' + f]: e.detail.value });
  },

  onSignoffSerialCheck(e) {
    const checked = e.detail.value || [];
    this.setData({ signoffChecked: checked, signoffCheckedCount: checked.length });
  },

  async submitSignoff() {
    if (this.data.submitting) return; // 防连点重复签收
    const f = this.data.signoffForm;
    const qty = Number(f.qty);
    if (!f.arrival_id) {
      this.setData({ signoffErr: '请选择关联到货单（必选）' });
      return;
    }
    if (!(qty > 0)) {
      this.setData({ signoffErr: '签收数量必须大于 0，禁止保存' });
      return;
    }
    if (!f.signoff_date) {
      this.setData({ signoffErr: '请填写签收日期（yyyy-mm-dd）' });
      return;
    }
    const opt = this.data.signoffArrivalOptions[f.arrivalIndex];
    const rem = opt ? Number(opt.remaining) || 0 : 0;
    if (qty > rem + 1e-9) {
      this.setData({ signoffErr: '本次签收数量(' + qty + ')已超过该到货单剩余可签收量(' + rem + ')，无法签收' });
      return;
    }
    // 到货单录了序列号时，签收必须精确勾选对应数量（与供货移交同一口径）
    const serials = this.data.signoffSerials || [];
    if (serials.length) {
      const checked = this.data.signoffChecked || [];
      if (Math.abs(checked.length - qty) > 1e-9) {
        this.setData({ signoffErr: '勾选的序列号数量(' + checked.length + ')必须等于签收数量(' + qty + ')，不可多也不可少' });
        return;
      }
    }
    // H9 + v4 §3.5：签收不选仓 —— 后端 PurchaseSignoffCreate.warehouse_id 可空，
    // create_signoff 里 data["warehouse_id"] = arr.warehouse_id 覆盖客户端值，故这里不再有
    // 「签收仓」必填校验，也就不会再出现在 submitting 置位后提前 return、绕过 finally 的锁死路径。
    // 所有必填校验都在 submitting 置位之前完成（失败直接返回，按钮从未被禁用）；
    // 提交段整体包进 try/finally，网络/服务端异常由 finally 复位 submitting。
    this.setData({ submitting: true, signoffErr: '' });
    try {
      const body = {
        arrival_id: f.arrival_id,
        qty,
        signoff_date: f.signoff_date,
        handler: f.handler || '',
      };
      if (serials.length) body.serial_numbers = (this.data.signoffChecked || []).join('\n');
      await api.post('/purchase-contracts/' + this.data.id + '/signoffs', body);
      wx.showToast({ title: '已记录签收', icon: 'success' });
      this.setData({ showSignoff: false });
      this.load();
    } catch (err) {
      this.setData({ signoffErr: (err && err.detail) || '保存失败' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  closeSignoff() {
    this.setData({ showSignoff: false });
  },

  // ---------------- 现场照片（到货 / 签收） ----------------
  // 懒加载 + 上传后只 append，不整页 load()（同供货详情，原因见那边的注释）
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

  // 实时校验序列号：重复项红底高亮 + 数量一致性提示（对齐供货到货）
  checkArriveSerials() {
    const f = this.data.arrivalForm;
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

  // ---------------- 拍照识别序列号（与供货到货一致） ----------------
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

  // 序列号字段路径（扫码候选导入用，见 utils/scan-picker.js）
  serialPath() {
    return 'arrivalForm.serial_numbers';
  },
}));
