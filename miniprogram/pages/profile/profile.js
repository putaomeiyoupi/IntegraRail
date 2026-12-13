const { getUser, clearUser, isSuper } = require('../../utils/auth.js');
const { api } = require('../../utils/request.js');

Page({
  data: {
    user: null,
    isSuper: false,
    permOpen: false, // 权限码默认折叠，避免把功能入口挤出首屏
  },

  onShow() {
    const user = getUser();
    this.setData({ user, isSuper: isSuper() });
  },

  togglePerm() {
    this.setData({ permOpen: !this.data.permOpen });
  },

  /** 物资查询（2026-10-25 从「往来单位」独立：物资不是往来单位，且需要搜索）。 */
  goMaterial() {
    wx.navigateTo({ url: '/pages/material/material' });
  },

  /** 往来单位（此前是孤儿页：已实现但 tabBar / 看板 / 我的三处均无入口）。 */
  goParties() {
    wx.navigateTo({ url: '/pages/parties/parties' });
  },

  goLibrary() {
    wx.navigateTo({ url: '/pages/library/library' });
  },

  /** 退出登录（审计 P2-#1）：先请后端作废该账号全部令牌，再清本地态并回登录页。
   *
   *  silent401：令牌若已过期，不该由本调用再触发一次 request.js 的 reLaunch 跳转
   *  （我们下面自己会 reLaunch），否则会跳两次。服务端登出是尽力而为——网络失败
   *  也要继续清本地态，否则用户会卡在「点了退出但退不出去」。
   */
  logout() {
    wx.showModal({
      title: '退出登录',
      content: '确定要退出当前账号吗？（将退出该账号的全部设备）',
      success: (r) => {
        if (!r.confirm) return;
        const finish = () => {
          clearUser();
          wx.reLaunch({ url: '/pages/login/login' });
        };
        api
          .post('/auth/logout', null, { silent401: true })
          .then(finish)
          .catch(finish);
      },
    });
  },
});
