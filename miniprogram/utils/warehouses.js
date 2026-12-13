/**
 * 仓库候选（小程序侧，0108 起所有单据地点都是纯外键，必须选真仓库）。
 *
 * 为什么集中到一个 util：
 * - 采购下单/到货/签收、供货下单/移交 五处都要选仓，各写一份 `api.get` 会各自漏改；
 * - 标签口径必须一处：非自有仓要带所有者前缀（提醒「出入库不影响我方库存」）。
 */
const { api } = require('./request.js');

let _cache = null;

/** 展示名：非自有仓前缀「客户:名字」，避免用户把客户仓当自有仓用。 */
function label(w) {
  const owned = !w.owner_type || w.owner_type === 'self';
  if (owned) return w.name;
  return (w.owner_label || w.owner_type) + '·' + w.name;
}

/** 取启用中的仓库（会话内缓存；失败返回空数组但不写缓存，调用方需自己拦「没仓库」）。
 *  2026-11-28：改用 `/warehouse/options` —— 合同页只需档案最小字段，
 *  不应要求小程序账号同时持有 warehouse:read（那会连带放行库存/流水/单据）。 */
async function list(force) {
  if (_cache && !force) return _cache;
  try {
    const rows = await api.get('/warehouse/options');
    _cache = (rows || [])
      .filter((w) => w.is_active !== false)
      .map((w) => ({
        id: w.id,
        name: w.name,
        owner_type: w.owner_type || 'self',
        owner_label: w.owner_label || '',
        // §4.7：客户仓要按合同 customer_id 过滤（后端 WarehouseRead 含 owner_customer_id）
        owner_customer_id: w.owner_customer_id == null ? null : Number(w.owner_customer_id),
        is_default: !!w.is_default,
        label: label(w),
      }));
  } catch (e) {
    // M11：[] 是 truthy，失败时写 [] 会让本会话后续 list() 恒返回空下拉；置 null 允许下次重试。
    _cache = null;
  }
  return _cache || [];
}

/** 默认选中项：优先默认仓，其次自有仓，最后第一个。 */
function defaultId(options) {
  const rows = options || [];
  const pick = rows.find((w) => w.is_default) ||
    rows.find((w) => w.owner_type === 'self') || rows[0];
  return pick ? pick.id : null;
}

function indexOf(options, id) {
  const i = (options || []).findIndex((w) => w.id === id);
  return i < 0 ? 0 : i;
}

module.exports = { list, label, defaultId, indexOf };
