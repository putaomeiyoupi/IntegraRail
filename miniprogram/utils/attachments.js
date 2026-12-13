// 附件读写：列表、上传、选图。
//
// 后端契约（app/routers/attachments.py）：
//   GET  /attachments?owner_type=&owner_id=&limit=&offset=&q=&tag_id=&tags=
//   POST /attachments?owner_type=&owner_id=   （multipart，字段名 **files**）
//
// owner_type 支持的业务桶（与本模块调用方对应）：
//   supply_shipment  供货下单/到货（同一张表，kind 区分）
//   supply_transfer  供货移交
//   purchase_arrival 采购到货
//   purchase_signoff 采购签收
//   library          资料库单桶（owner_id 约定为 1，与 Web 端一致）
// 权限由后端按归属反查合同后校验（读需 :read、写需 :write），前端不重复判定。
const { api, getBaseUrl, getToken } = require('./request.js');
const { decorate } = require('./files.js');

const LIBRARY_OWNER_ID = 1; // 资料库无业务实体；Web 端硬编码 1，此处保持一致

function totalOf(headers) {
  const h = headers || {};
  return parseInt(h['x-total-count'] || h['X-Total-Count'] || '0', 10) || 0;
}

/**
 * 列出某对象的附件。
 * @param {string} ownerType 业务桶
 * @param {number} ownerId 业务对象 id
 * @param {object} opts { limit, offset, q, tagId, tags }
 */
async function list(ownerType, ownerId, opts) {
  const o = opts || {};
  const qs = [
    'owner_type=' + encodeURIComponent(ownerType),
    'owner_id=' + ownerId,
    'limit=' + (o.limit || 50),
    'offset=' + (o.offset || 0),
  ];
  if (o.q) qs.push('q=' + encodeURIComponent(o.q));
  if (o.tagId) qs.push('tag_id=' + o.tagId);
  if (o.tags) qs.push('tags=' + encodeURIComponent(o.tags));
  const r = await api.get('/attachments?' + qs.join('&'), { raw: true });
  return {
    items: (r.data || []).map(decorate),
    total: totalOf(r.headers),
  };
}

/** 列出已归档的业务附件（跨桶，需 library:read）。 */
async function listArchive(opts) {
  const o = opts || {};
  const qs = ['limit=' + (o.limit || 20), 'offset=' + (o.offset || 0)];
  if (o.q) qs.push('q=' + encodeURIComponent(o.q));
  if (o.tagId) qs.push('tag_id=' + o.tagId);
  const r = await api.get('/attachments/archive?' + qs.join('&'), { raw: true });
  return {
    items: (r.data || []).map(decorate),
    total: totalOf(r.headers),
  };
}

/** 资料库标签树（扁平列表，前端自行筛 level）。 */
function listTags() {
  return api.get('/library-tags');
}

/** 单文件上传。wx.uploadFile 一次只能带一个文件，多选由 upload() 顺序处理。 */
function uploadOne(ownerType, ownerId, filePath) {
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url:
        getBaseUrl() +
        '/attachments?owner_type=' + encodeURIComponent(ownerType) +
        '&owner_id=' + ownerId,
      filePath,
      name: 'files',
      header: { Authorization: 'Bearer ' + getToken() },
      timeout: 60000,
      success(res) {
        let body = null;
        try {
          body = JSON.parse(res.data || '[]');
        } catch (e) {
          body = null;
        }
        if (res.statusCode >= 200 && res.statusCode < 300) {
          return resolve((body || []).map(decorate));
        }
        const detail = body && body.detail;
        reject({ detail: typeof detail === 'string' ? detail : '上传失败（' + res.statusCode + '）' });
      },
      fail(err) {
        reject({ detail: (err && err.errMsg) || '上传失败' });
      },
    });
  });
}

/**
 * 批量上传：顺序执行（微信并发上限 10，且顺序便于显示进度）。
 * 单张失败不中断其余 —— 现场网络抖动时，能上去几张算几张，最后统一报失败数。
 */
async function upload(ownerType, ownerId, filePaths) {
  const ok = [];
  const failed = [];
  for (let i = 0; i < filePaths.length; i++) {
    wx.showLoading({ title: '上传 ' + (i + 1) + '/' + filePaths.length, mask: true });
    try {
      const rows = await uploadOne(ownerType, ownerId, filePaths[i]);
      rows.forEach((r) => ok.push(r));
    } catch (e) {
      failed.push((e && e.detail) || '上传失败');
    }
  }
  wx.hideLoading();
  return { ok, failed };
}

/** 选图：现场拍照 + 相册。compressed 优先（原图常超 10MB 上限，且留证看清单据足够）。 */
function chooseImages(count) {
  return new Promise((resolve) => {
    wx.chooseMedia({
      count: count || 9,
      mediaType: ['image'],
      sourceType: ['camera', 'album'],
      sizeType: ['compressed'],
      success: (res) => resolve(((res && res.tempFiles) || []).map((f) => f.tempFilePath)),
      fail: () => resolve([]),
    });
  });
}

module.exports = { LIBRARY_OWNER_ID, list, listArchive, listTags, upload, uploadOne, chooseImages };
