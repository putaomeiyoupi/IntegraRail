// 扫码定位 + 防伪验签（2026-10-25）
//
// 后端 GET /api/qr/resolve 统一识别三种码形态：
//   1) URL 码：https://.../order/<shipment_no>（由 /api/qr/order/* 生成，无签名）
//   2) 纯单号：用户手输或旧标签
//   3) 打印签名码：合同号|单号|账号|时间|随机|HMAC（由打印模板生成）
// 小程序只负责「扫 → 调一次 → 按 kind 跳转」，形态判断不在这里重复实现。
//
// 返回的 verified 是**三态**，必须区分（见 schemas.QrResolveResult）：
//   null  = 该码不带签名，未做验签（普通 URL 码）
//   true  = 验签通过
//   false = 验签不匹配 —— 疑似伪造/篡改，**必须拦截，不得跳转**
const { api } = require('./request.js');

/** 调起扫码。支持从相册选图（现场光线差时有用）。 */
function scan() {
  return new Promise((resolve, reject) => {
    wx.scanCode({
      onlyFromCamera: false,
      scanType: ['qrCode', 'barCode'],
      success: resolve,
      fail: reject,
    });
  });
}

/** 按解析结果跳转到对应单据详情，并把单号与 tab 带过去用于高亮定位。 */
function goTarget(r) {
  // 后端若未带回 contract_id，不要拼出 id=undefined —— 那会请求 /xxx-contracts/NaN
  // 并只弹一条通用错误。这里提前判非法，让调用方走「未能定位单据」的明确提示。
  const cid = Number(r && r.contract_id);
  if (!Number.isInteger(cid) || cid <= 0) return false;
  const no = encodeURIComponent((r && r.record_no) || '');
  if (r.kind === 'shipment') {
    // 供货下单/到货同表，kind 决定落在哪个 tab
    const tab = r.shipment_kind === 'arrive' ? 'arrive' : 'order';
    wx.navigateTo({ url: '/pages/supply/detail?id=' + cid + '&tab=' + tab + '&focus=' + no });
    return true;
  }
  if (r.kind === 'transfer') {
    wx.navigateTo({ url: '/pages/supply/detail?id=' + cid + '&tab=transfer&focus=' + no });
    return true;
  }
  if (r.kind === 'signoff') {
    wx.navigateTo({ url: '/pages/purchase/detail?id=' + cid + '&tab=signoffs&focus=' + no });
    return true;
  }
  return false;
}

/**
 * 扫一扫并直达单据。看板 / 追溯页的入口都调这一个。
 * 内部已处理：用户取消、解析失败、验签失败、定位失败（各自给出对应提示）。
 */
async function scanToRecord() {
  let res;
  try {
    res = await scan();
  } catch (e) {
    // 用户主动取消不提示（扫码面板关闭会走 fail）
    if (!/cancel/i.test((e && e.errMsg) || '')) {
      wx.showToast({ title: '扫码失败，请重试', icon: 'none' });
    }
    return;
  }
  const code = String((res && res.result) || '').trim();
  if (!code) return;

  wx.showLoading({ title: '解析中', mask: true });
  let r;
  try {
    r = await api.get('/api/qr/resolve?code=' + encodeURIComponent(code));
  } catch (e) {
    wx.hideLoading();
    wx.showToast({ title: (e && e.detail) || '解析失败', icon: 'none' });
    return;
  }
  wx.hideLoading();

  // 防伪失败优先于一切：不暴露任何单据信息，也不跳转
  if (r.verified === false) {
    wx.showModal({
      title: '二维码校验未通过',
      content: r.message || '该二维码不是本系统打印，或内容已被篡改，请勿据此核对单据。',
      showCancel: false,
      confirmText: '知道了',
    });
    return;
  }

  if (!goTarget(r)) {
    wx.showModal({
      title: '未能定位单据',
      content: r.message || '该二维码不含可定位的单据号。',
      showCancel: false,
      confirmText: '知道了',
    });
    return;
  }

  // 只有签名码才提示验签结果；普通 URL 码（verified=null）不打扰
  if (r.verified === true) {
    wx.showToast({ title: '验签通过', icon: 'success' });
  }
}

module.exports = { scanToRecord };
