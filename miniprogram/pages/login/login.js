const { login, api, getToken } = require('../../utils/request.js');
const { setUser, clearUser } = require('../../utils/auth.js');
const { DEMO_LOGIN_ENABLED, API_BASE_URL, STORAGE_KEY_API_BASE_URL } = require('../../config.js');

// P1-20：演示账号一键填充仅在 DEMO_LOGIN_ENABLED=true（本地联调/演示）时注入；
// 发布/体验版在 config.js 关闭该开关，生产构建不携带明文演示凭据。
const DEMO_ACCOUNTS = [
  { user: 'admin', pwd: 'admin123', label: 'admin / admin123（全部权限）' },
  { user: 'demo1', pwd: 'demo1123', label: 'demo1 / demo1123' },
  { user: 'demo2', pwd: 'demo2123', label: 'demo2 / demo2123' },
  { user: 'demo3', pwd: 'demo3123', label: 'demo3 / demo3123' },
  { user: 'demo4', pwd: 'demo4123', label: 'demo4 / demo4123' },
];

// 方案 C（2026-08-31）：后端地址动态化。
// 读取当前生效地址：storage 覆盖值（去尾斜杠）> config.js 默认值。
function savedBaseUrl() {
  const saved = wx.getStorageSync(STORAGE_KEY_API_BASE_URL);
  if (saved && typeof saved === 'string') {
    const t = saved.trim().replace(/\/+$/, '');
    if (t) return t;
  }
  return API_BASE_URL;
}

Page({
  data: {
    username: '',
    password: '',
    baseUrl: '',
    defaultBaseUrl: API_BASE_URL,
    loading: false,
    error: '',
    demo: DEMO_LOGIN_ENABLED ? DEMO_ACCOUNTS : [],
  },

  onLoad() {
    // 回显上次使用的地址（含默认值），便于用户确认/修改
    this.setData({ baseUrl: savedBaseUrl() });
  },

  /**
   * 冷启动免登录（2026-10-26）：token 仍有效时直接进看板。
   *
   * 复用 app.js 启动期的 /auth/me 结果（globalData.authReady），只有它确认成功才跳：
   * - 401：app.js 已清 token 并 reLaunch 回本页，此时留在登录页；
   * - 网络异常：token 保留但不跳 —— 让用户仍能改服务器地址重试，而不是被丢进一个
   *   什么都加载不出来的看板。
   */
  onShow() {
    if (this._redirecting || !getToken()) return;
    const app = getApp();
    const ready = app && app.globalData ? app.globalData.authReady : null;
    if (!ready || typeof ready.then !== 'function') {
      // 兜底（如热重载丢了启动期结果）：直接进；真失效由后续 401 统一兜底
      this._goHome();
      return;
    }
    ready.then((u) => {
      if (u) this._goHome();
    });
  },

  _goHome() {
    if (this._redirecting) return;
    this._redirecting = true;
    wx.switchTab({
      url: '/pages/dashboard/dashboard',
      fail: () => {
        this._redirecting = false;
      },
    });
  },

  onInputUser(e) {
    this.setData({ username: e.detail.value });
  },
  onInputPwd(e) {
    this.setData({ password: e.detail.value });
  },
  onInputBaseUrl(e) {
    this.setData({ baseUrl: e.detail.value });
  },

  // 恢复默认：清掉 storage 覆盖值，回落 config.js 默认地址
  resetBaseUrl() {
    wx.removeStorageSync(STORAGE_KEY_API_BASE_URL);
    this.setData({ baseUrl: API_BASE_URL, error: '' });
  },

  fillDemo(e) {
    const d = e.currentTarget.dataset.d;
    this.setData({ username: d.user, password: d.pwd });
  },

  // 归一化输入：去首尾空白/尾斜杠；缺协议时自动补 http://；空值回落默认
  normalizeBaseUrl(raw) {
    let t = (raw || '').trim().replace(/\/+$/, '');
    if (!t) return API_BASE_URL;
    if (!/^https?:\/\//i.test(t)) t = 'http://' + t;
    return t;
  },

  async onLogin() {
    const { username, password } = this.data;
    if (!username || !password) {
      this.setData({ error: '请输入用户名和密码' });
      return;
    }

    // 方案 C：校验并持久化服务器地址；地址变更时清掉旧环境的登录态，避免串环境
    const next = this.normalizeBaseUrl(this.data.baseUrl);
    if (!/^https?:\/\/[^\s/]+(?::\d+)?$/.test(next)) {
      this.setData({ error: '服务器地址格式不正确，示例：http://192.168.1.100:8000' });
      return;
    }
    const prev = savedBaseUrl();
    if (prev !== next) {
      clearUser();
    }
    if (next === API_BASE_URL) {
      wx.removeStorageSync(STORAGE_KEY_API_BASE_URL);
    } else {
      wx.setStorageSync(STORAGE_KEY_API_BASE_URL, next);
    }

    this.setData({ loading: true, error: '' });
    try {
      const r = await login(username, password);
      wx.setStorageSync('token', r.access_token);
      const me = await api.get('/auth/me');
      setUser(me);
      wx.showToast({ title: '登录成功', icon: 'success' });
      setTimeout(() => {
        wx.switchTab({ url: '/pages/dashboard/dashboard' });
      }, 600);
    } catch (e) {
      this.setData({ error: (e && e.detail) || '登录失败' });
    } finally {
      this.setData({ loading: false });
    }
  },
});
