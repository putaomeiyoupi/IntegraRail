const { api } = require('../../utils/request.js');
const { num, fmtDate, money } = require('../../utils/format.js');
const { scanToRecord } = require('../../utils/qr.js');

// 匹配子单据类型：下单优先、其次到货、否则发货（用 helper 替代嵌套三元，2026-10-26 审计）
function subKind(s) {
  if (s.order_no) return '下单';
  if (s.arrival_no) return '到货';
  return '发货';
}

Page({
  data: {
    type: '', // 'supply' | 'purchase'
    contracts: [],
    contractIndex: 0,
    items: [],
    itemIndex: 0,
    result: null,
    loading: false,
    tracing: false,
  },

  /** 扫码定位 + 防伪验签（详见 utils/qr.js）。 */
  scanCode() {
    scanToRecord();
  },

  onType(e) {
    const type = e.currentTarget.dataset.t;
    if (type === this.data.type) return;    this.setData({
      type,
      contracts: [],
      contractIndex: 0,
      items: [],
      itemIndex: 0,
      result: null,
    });
    this.loadContracts(type);
  },

  async loadContracts(type) {
    // 竞态闸门（2026-10-26 审计）：供货/采购来回切时，先发的慢响应不得覆盖后发结果
    const seq = (this._contractsSeq = (this._contractsSeq || 0) + 1);
    this.setData({ loading: true });
    try {
      // limit 必须显式给：后端列表默认 200 条，超出的合同不会出现在选择器里（2026-10-26 审计）。
      // 原生 picker 无法远程搜索（没有输入框）⇒ 1000 是上限；超上限时**显式提示**，不再静默少项。
      // （列表页已改服务端 q，能搜全；这里只做「有多少就没显示」的告知。）
      const { data: list, headers } = await api.get(
        (type === 'supply' ? '/supply-contracts' : '/purchase-contracts') + '?limit=1000&offset=0',
        { raw: true }
      );
      if (seq !== this._contractsSeq) return;
      const total = parseInt(headers['x-total-count'] || headers['X-Total-Count'] || '0', 10);
      list.forEach((c) => {
        const party = type === 'supply' ? c.customer_name : c.supplier_name;
        c.label = c.contract_no + (party ? ' · ' + party : '');
      });
      this.setData({ contracts: list, loading: false });
      if (!Number.isNaN(total) && total > list.length) {
        wx.showToast({
          title: '共 ' + total + ' 份，仅载入前 ' + list.length + ' 份',
          icon: 'none',
          duration: 2500,
        });
      }
    } catch (e) {
      if (seq !== this._contractsSeq) return;
      wx.showToast({ title: (e && e.detail) || '加载合同失败', icon: 'none' });
      this.setData({ loading: false });
    }
  },

  async onContract(e) {
    const idx = Number(e.detail.value);
    // 竞态闸门（2026-10-26 审计）：快速连切合同时，先发的慢响应不得覆盖后发明细
    const seq = (this._itemsSeq = (this._itemsSeq || 0) + 1);
    this.setData({ contractIndex: idx, items: [], itemIndex: 0, result: null });
    const c = this.data.contracts[idx];
    this.setData({ loading: true });
    try {
      const detail = await api.get(
        (this.data.type === 'supply' ? '/supply-contracts/' : '/purchase-contracts/') + c.id
      );
      if (seq !== this._itemsSeq) return;
      const items = (detail.items || []).map((it) => ({
        id: it.id,
        label: it.name + (it.material_code ? ' (' + it.material_code + ')' : ''),
        name: it.name,
        material_code: it.material_code,
        planned_qty: it.planned_qty,
        unit: it.unit,
      }));
      this.setData({ items, loading: false });
    } catch (e) {
      if (seq !== this._itemsSeq) return;
      wx.showToast({ title: (e && e.detail) || '加载明细失败', icon: 'none' });
      this.setData({ loading: false });
    }
  },

  onItem(e) {
    this.setData({ itemIndex: Number(e.detail.value), result: null });
  },

  async doTrace() {
    const item = this.data.items[this.data.itemIndex];
    if (!item) {
      wx.showToast({ title: '请先选择物资明细', icon: 'none' });
      return;
    }
    this.setData({ tracing: true });
    try {
      const path = '/traceability/' + this.data.type + '-item/' + item.id;
      const d = await api.get(path);
      const n = this.normalize(d);
      if (!n) {
        wx.showToast({ title: '未查询到该明细的追溯数据', icon: 'none' });
        this.setData({ result: null, tracing: false });
        return;
      }
      this.setData({ result: n, tracing: false });
    } catch (e) {
      wx.showToast({ title: (e && e.detail) || '追溯失败', icon: 'none' });
      this.setData({ tracing: false });
    }
  },

  normalize(d) {
    const isSupply = this.data.type === 'supply';
    const central = isSupply ? d.supply_item : d.purchase_item;
    if (!central) return null; // P2：明细可能已被删除，缺失时优雅降级而非 undefined.map 崩溃
    const centralView = {
      name: central.name,
      code: central.material_code || '',
      qty: num(central.planned_qty) + ' ' + (central.unit || ''),
      price: money(central.unit_price),
    };
    // P1-22：整体加括号再兜底 || []，避免三元优先级把「供货侧 matched_purchases 缺失」漏成 undefined.map
    const matches = ((isSupply ? d.matched_purchases : d.matched_supplies) || []).map((m) => {
      const counter = isSupply ? m.purchase_item : m.supply_item;
      const subs = isSupply
        ? (m.orders || []).concat(m.arrivals || [])
        : m.shipments || [];
      return {
        party: isSupply ? m.supplier_name : m.customer_name,
        counterContract: isSupply ? m.purchase_contract_no : m.supply_contract_no,
        matchQty: num(m.match_qty),
        note: m.note || '',
        counterName: counter ? counter.name : '—',
        subs: subs.map((s) => ({
          no: s.order_no || s.arrival_no || s.shipment_no || '',
          qty: num(s.qty),
          date: fmtDate(s.order_date || s.arrival_date || s.shipment_date),
          kind: subKind(s),
        })),
      };
    });
    const flows = isSupply
      ? (d.shipments || []).map((s) => ({
          no: s.shipment_no,
          kind: s.kind === 'arrive' ? '到货' : '发货',
          qty: num(s.qty),
          date: fmtDate(s.shipment_date),
        })).concat(
          (d.transfers || []).map((t) => ({
            no: t.transfer_no || '移交#' + t.id,
            kind: '移交',
            qty: num(t.qty),
            date: fmtDate(t.transfer_date),
          }))
        )
      : (d.orders || []).map((o) => ({
          no: o.order_no,
          kind: '下单',
          qty: num(o.qty),
          date: fmtDate(o.order_date),
        })).concat(
          (d.arrivals || []).map((a) => ({
            no: a.arrival_no,
            kind: '到货',
            qty: num(a.qty),
            date: fmtDate(a.arrival_date),
          })),
          (d.payments || []).map((p) => ({
            no: p.payment_no,
            kind: '付款',
            qty: money(p.amount),
            date: fmtDate(p.pay_date),
          }))
        );
    return { isSupply, centralView, matches, flows };
  },
});
