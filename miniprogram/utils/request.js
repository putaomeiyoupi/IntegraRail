// HTTP 请求封装：自动附带 JWT、统一错误处理、401 跳登录。
const { API_BASE_URL, STORAGE_KEY_API_BASE_URL } = require('../config.js');

/**
 * 当前生效的后端地址（方案 C，2026-08-31）。
 * 优先级：storage 覆盖值（登录页可改）> config.js 默认值；每次请求动态读取，不缓存，
 * 用户登录页修改后即时生效。空值 / 非法 storage 值一律回落默认。
 */
function getBaseUrl() {
  const saved = wx.getStorageSync(STORAGE_KEY_API_BASE_URL);
  if (saved && typeof saved === 'string') {
    const t = saved.trim().replace(/\/+$/, '');
    if (t) return t;
  }
  return API_BASE_URL;
}

function getToken() {
  return wx.getStorageSync('token') || '';
}

/**
 * 从错误响应体里取可读文案。
 * ⚠️ 取不到时返回**空串**，不要返回「请求失败」这类固定文案 —— 调用方统一写
 * `extractDetail(body) || '兜底文案'`，返回非空值会让兜底永远失效
 * （403 会显示「请求失败」而不是「无权限执行该操作」，2026-10-26 审计）。
 */
function extractDetail(body) {
  if (!body) return '';
  const d = body.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x) => (x.msg || x.loc || '')).join('；');
  if (d && typeof d === 'object') return JSON.stringify(d);
  return '';
}

/**
 * 通用请求。
 * @param {string} path 例如 '/supply-contracts'
 * @param {string} method GET/POST/PUT/PATCH/DELETE
 * @param {*} data 请求体（对象；form=true 时按 urlencoded 处理）
 * @param {object} opts { auth=true, form=false, silent401=false, raw=false }
 *   silent401=true 时：401 不清 token、不跳登录，仅以 { status:401 } reject，
 *   供启动期 /auth/me 等「失败不应强制登出」的场景使用（P1-21）。
 *   raw=true 时：resolve 原始响应 { data, headers }，供分页场景读取
 *   X-Total-Count 等响应头（P2：小程序列表分页接入）。
 */
const _inflight = {};

function request(path, method = 'GET', data = null, opts = {}) {
  const { auth = true, form = false, silent401 = false, raw = false } = opts;
  // 写请求在途去重（2026-10-28 并发审计 B5）：与 Web 端 http.js 同口径。
  // 小程序里「点一下没反应再点一下」很常见，而后端创建类接口无幂等键 ⇒ 会重复建单。
  // 只合并**同一时刻在途**的相同请求，settle 后立即释放，不影响连续两次真实提交。
  const key = method === 'GET' ? '' : (method + ' ' + path + ' ' + JSON.stringify(data || null));
  if (key && _inflight[key]) return _inflight[key];
  const p = new Promise((resolve, reject) => {
    const header = {};
    header['content-type'] = form
      ? 'application/x-www-form-urlencoded'
      : 'application/json';
    if (auth) {
      const t = getToken();
      if (t) header['Authorization'] = 'Bearer ' + t;
    }
    wx.request({
      url: getBaseUrl() + path,
      method,
      data,
      header,
      timeout: 30000, // P2：默认 60s 太久，弱网/后端挂起时用户等待感强；30s 为合理上限
      success(res) {
        const { statusCode, data: body } = res;
        if (statusCode >= 200 && statusCode < 300) {
          if (raw) return resolve({ data: body, headers: res.header || {} });
          return resolve(body);
        }
        if (statusCode === 401) {
          if (silent401) {
            return reject({ status: 401, detail: '登录已过期，请重新登录' });
          }
          wx.removeStorageSync('token');
          wx.removeStorageSync('user');
          wx.reLaunch({ url: '/pages/login/login' });
          return reject({ detail: '登录已过期，请重新登录' });
        }
        if (statusCode === 403) {
          // 透传后端返回的具体权限提示（如「当前账户无该采购合同相应权限，请联系管理员」），
          // 兜底仍用通用文案，保证未带 detail 的 403 也有友好提示。
          return reject({ detail: extractDetail(body) || '无权限执行该操作' });
        }
        if (statusCode === 429) {
          // 登录频控：P1 登录锁 DB 化后，IP 级或账户级触发频控/锁定会返回 429（detail 为后端拒绝文案）。
          // 透传后端提示，避免向用户展示「错误码 429」这类不友好文案。
          return reject({ detail: extractDetail(body) || '操作过于频繁，请稍后再试' });
        }
        reject({ detail: extractDetail(body) || '错误码 ' + statusCode });
      },
      fail(err) {
        reject({ detail: (err && err.errMsg) || '网络异常，请确认后端服务已启动' });
      },
    });
  });
  if (key) {
    _inflight[key] = p;
    p.then(() => { delete _inflight[key]; }, () => { delete _inflight[key]; });
  }
  return p;
}

const api = {
  get: (p, opts) => request(p, 'GET', null, opts),
  post: (p, d, opts) => request(p, 'POST', d, opts),
  put: (p, d, opts) => request(p, 'PUT', d, opts),
  patch: (p, d, opts) => request(p, 'PATCH', d, opts),
  del: (p, opts) => request(p, 'DELETE', null, opts),
};

/**
 * 登录：OAuth2 密码模式，form-urlencoded 提交 username/password。
 * 成功返回 { access_token, token_type }。
 */
function login(username, password) {
  const body =
    'username=' +
    encodeURIComponent(username) +
    '&password=' +
    encodeURIComponent(password);
  return new Promise((resolve, reject) => {
    wx.request({
      url: getBaseUrl() + '/auth/login',
      method: 'POST',
      header: { 'content-type': 'application/x-www-form-urlencoded' },
      data: body,
      timeout: 30000, // P2：与通用请求一致
      success(res) {
        if (res.statusCode === 200) return resolve(res.data);
        if (res.statusCode === 401)
          return reject({ detail: (res.data && res.data.detail) || '用户名或密码错误' });
        reject({ detail: extractDetail(res.data) || '登录失败' });
      },
      fail(err) {
        reject({ detail: (err && err.errMsg) || '网络异常，请确认后端已启动' });
      },
    });
  });
}

module.exports = { api, login, getToken, getBaseUrl, extractDetail };
