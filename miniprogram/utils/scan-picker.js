// 扫码 / 拍照识别序列号 —— 公共逻辑（供货到货、采购到货共用）
//
// 两个交互要求：
//   1) 镜头中同时出现多个条码 / 二维码时，不直接写入，先收集成候选列表，由用户勾选要导入哪一个（可多选）
//   2) 任何一次识别结果（扫码 / OCR）都必须先弹确认窗，用户点「确认导入」后才写入序列号输入框
//
// 用法：
//   const { withScanPicker } = require('../../utils/scan-picker.js');
//   Page(withScanPicker({ ...原页面配置 }));
// 页面需提供：
//   serialPath()          返回序列号字段路径，如 'arriveForm.serial_numbers'
//   checkArriveSerials()  刷新序列号校验提示（两页已有）
//
// 注意：微信 <camera mode="scanCode"> 的 bindscancode 每次回调只带一个结果，
// 多码场景依赖"连续多次回调累积"；同一个码会被高频重复回调，故按 value 去重。
// 收集不设时限：由用户扫完整页后点「确认导入」结束（早期版本的自动弹窗计时已移除）。

const mixin = {
  data: {
    scanCandidates: [],   // [{ value, typeText, checked }] 本次会话已识别、尚未导入的候选
    showScanPicker: false,
    scanPickerTitle: '',
    scanPickerHint: '',
    scanPickedCount: 0,
  },

  // ---------------- 子类钩子 ----------------
  // 页面覆盖：序列号字段在 data 中的路径
  serialPath() {
    return 'arriveForm.serial_numbers';
  },

  // ---------------- 读取当前序列号 ----------------
  getSerialText() {
    const path = this.serialPath();
    return String(path.split('.').reduce((o, k) => (o == null ? '' : o[k]), this.data) || '');
  },
  getSerialList() {
    return this.getSerialText().split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
  },

  // ---------------- 扫码回调 ----------------
  // 相机 scanCode 模式实时回调：只收集候选，不直接写入
  onCameraScan(e) {
    if (this.data.showScanPicker) return; // 确认窗打开期间暂停识别
    const ed = e.detail || {};
    const value = String(ed.result || '').trim();
    if (!value) return;
    // 微信 <camera mode="scanCode"> 的 bindscancode 回调只返回 result、不提供 scanType，
    // 无法可靠区分码制（旧逻辑会把所有码误标成「条码」误导）。这里不再标注类型；
    // 需要类型的来源（wx.scanCode 官方扫码 / OCR）各自显式传入 typeText。
    const typeText = '';
    this._collectCandidates([{ value, typeText }], 'scan');
  },

  // OCR 结果同样走确认窗（一次性列出所有识别行，供勾选）
  collectOcrLines(lines) {
    this._collectCandidates((lines || []).map((v) => ({ value: v, typeText: '文字' })), 'ocr');
  },

  // ---------------- 候选收集 ----------------
  _collectCandidates(items, source) {
    this._scanSource = source; // 'scan' | 'ocr'，用于「重新扫描」时决定要不要重开相机
    const existSet = new Set(this.getSerialList());
    const list = (this.data.scanCandidates || []).slice();
    let added = 0;
    items.forEach((it) => {
      const v = String((it && it.value) || '').trim();
      if (!v) return;
      if (existSet.has(v)) {
        this._toastDup(v);
        return;
      }
      if (list.some((c) => c.value === v)) return;
      list.push({ value: v, typeText: (it && it.typeText) || '', checked: true });
      added += 1;
    });
    if (!added) {
      if (source === 'ocr') wx.showToast({ title: '未识别到新的序列号', icon: 'none' });
      return;
    }
    this.setData({ scanCandidates: list, scanPickedCount: list.filter((c) => c.checked).length });
    if (source === 'ocr') {
      // 拍照文字：一次性给出结果，直接弹确认窗
      this.openScanPicker('识别结果确认');
      return;
    }
    // 扫码：持续累积，不再自动弹窗。
    // 微信 bindscancode 每次回调只返回一个码，一页多码必须靠镜头移动逐个扫；
    // 原先「静默 800ms / 从第一个码起最多 2 秒就自动弹确认窗」会频繁打断收集，
    // 且弹窗期间 onCameraScan 直接 return 暂停识别，形成「扫→弹窗→确认→重扫」的低效循环。
    // 改为：识别到的码实时累加进下方候选列表（底部实时显示已识别数量），
    // 用户把整页扫完后点「确认导入」再一次性结束。
    // 轻震动给「扫到了」的即时反馈：持续扫描时用户在看镜头，未必注意到底部列表数量变化
    try { wx.vibrateShort({ type: 'light' }); } catch (err) {}
  },

  _toastDup(v) {
    // 用 Set 而非对象：序列号可能是 constructor / toString 这类原型链键，对象会误判为「已提示」
    if (!this._dupToasted) this._dupToasted = new Set();
    if (this._dupToasted.has(v)) return;
    this._dupToasted.add(v);
    wx.showToast({ title: '该序列号已录入', icon: 'none' });
  },

  resetScanState() {
    this.setData({ scanCandidates: [], showScanPicker: false, scanPickedCount: 0, scanPickerHint: '' });
  },

  // ---------------- 确认窗 ----------------
  // 既能被 bindtap 直接调用（首个参数是事件对象），也能被代码传标题调用
  openScanPicker(title) {
    const list = this.data.scanCandidates || [];
    if (!list.length) return;
    const head = typeof title === 'string' && title ? title : '识别结果确认';
    this.setData({
      showScanPicker: true,
      scanPickerTitle: head,
      scanPickerHint: list.length > 1
        ? '镜头中识别到 ' + list.length + ' 个码，勾选需要的后再导入'
        : '确认无误后导入到序列号',
      scanPickedCount: list.filter((c) => c.checked).length,
    });
  },
  closeScanPicker() {
    this.setData({ showScanPicker: false });
  },
  toggleScanCandidate(e) {
    const i = Number(e.currentTarget.dataset.i);
    const list = (this.data.scanCandidates || []).slice();
    if (!list[i]) return;
    list[i].checked = !list[i].checked;
    this.setData({ scanCandidates: list, scanPickedCount: list.filter((c) => c.checked).length });
  },
  toggleScanAll() {
    const list = this.data.scanCandidates || [];
    const allOn = list.length > 0 && list.every((c) => c.checked);
    const next = list.map((c) => ({ value: c.value, typeText: c.typeText, checked: !allOn }));
    this.setData({ scanCandidates: next, scanPickedCount: next.filter((c) => c.checked).length });
  },
  clearScanCandidates() {
    this.setData({ scanCandidates: [], showScanPicker: false, scanPickedCount: 0 });
  },
  // 重新扫描：丢弃本次未导入的候选，回到相机继续扫
  rescanScan() {
    const fromOcr = this._scanSource === 'ocr';
    this.setData({ scanCandidates: [], showScanPicker: false, scanPickedCount: 0 });
    // 拍照文字流程里相机已经关掉了，重新扫描要把它开回来
    if (fromOcr && typeof this.openCamera === 'function') this.openCamera();
  },
  confirmScanImport() {
    const list = this.data.scanCandidates || [];
    const picked = list.filter((c) => c.checked).map((c) => c.value);
    if (!picked.length) {
      wx.showToast({ title: '请至少勾选一个', icon: 'none' });
      return;
    }
    const merged = this.getSerialList().concat(picked);
    const patch = {};
    patch[this.serialPath()] = merged.join('\n');
    patch.scanCandidates = [];
    patch.showScanPicker = false;
    patch.scanPickedCount = 0;
    patch.scanPickerHint = '';
    this.setData(patch);
    if (typeof this.checkArriveSerials === 'function') this.checkArriveSerials();
    wx.showToast({ title: '已导入 ' + picked.length + ' 条', icon: 'none' });
  },

};

function withScanPicker(page) {
  // 无 mixin 级清理项，直接合并（页面自身若定义 onUnload，Object.assign 会原样保留）
  const merged = Object.assign({}, mixin, page);
  merged.data = Object.assign({}, mixin.data, page.data);
  return merged;
}

module.exports = { withScanPicker };
