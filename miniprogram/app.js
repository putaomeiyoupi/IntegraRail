// 小程序入口：初始化登录态。有 token 则拉取 /auth/me 刷新用户信息/权限；无则跳转登录。
const { api, getToken } = require('./utils/request.js');
const { setUser } = require('./utils/auth.js');

App({
  globalData: {
    // 启动期 /auth/me 的 Promise（2026-10-26）：登录页 onShow 复用它判断「已有 token 能否直接进主页」。
    // 只有它 resolve 出用户对象才算登录态确认，否则（401 / 网络异常）留登录页 —— 避免
    // 「跳看板 → 401 → 弹回登录」的来回闪。无 token 时置为已 resolve 的 null。
    // 当前用户信息以 utils/auth.js 的 storage 为准（getUser），此处不另存副本。
    authReady: null,
  },

  onLaunch() {
    const token = getToken();
    this._lastMeAt = Date.now();   // A7：onShow 紧随 onLaunch 触发，先占位避免重复拉取
    if (!token) {
      this.globalData.authReady = Promise.resolve(null);
      wx.reLaunch({ url: '/pages/login/login' });
      return;
    }
    // 用已有 token 拉取最新用户与权限（权限不进 JWT，每次现读）。
    // silent401（P1-21）：仅令牌失效（401）才清登录态跳登录；网络异常保留 token，
    // 避免后端未启动/弱网时把「暂时连不上」误判成「登录过期」强制登出。
    this.globalData.authReady = api
      .get('/auth/me', { silent401: true })
      .then((u) => {
        setUser(u);
        return u; // 供登录页判断可直接进主页
      })
      .catch((e) => {
        if (e && e.status === 401) {
          wx.removeStorageSync('token');
          wx.removeStorageSync('user');
          wx.reLaunch({ url: '/pages/login/login' });
        } else {
          wx.showToast({ title: '网络异常，未能同步账号信息', icon: 'none' });
        }
        return null; // 401 / 网络异常都不自动进主页
      });
  },

  onShow() {
    // 2026-10-28 多端审计 A7：权限不进 JWT、后端每请求现读 DB，但小程序此前**只在 onLaunch**
    // 拉 /auth/me ⇒ 应用在后台挂一天后管理员改了权限，界面入口仍按旧权限渲染（后端仍会拦，
    // 属体验问题，不会越权）。回前台时补一次，5 分钟节流，避免每次切前后台都打接口。
    // ⚠️ 仍用 silent401：401 由 request.js 的通用分支处理；网络异常必须保留登录态，
    //    否则弱网下切后台再回来会把用户踢到登录页。
    if (!getToken()) return;
    const now = Date.now();
    if (this._lastMeAt && now - this._lastMeAt < 5 * 60 * 1000) return;
    this._lastMeAt = now;
    api.get('/auth/me', { silent401: true })
      .then((u) => { setUser(u); })
      .catch(() => { /* 保留旧值，等下次回前台再试 */ });
  },
});
