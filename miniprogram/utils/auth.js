// 登录态与权限判断（与后端去角色化权限模型一致：users.permissions 为权限码数组）。
function getUser() {
  return wx.getStorageSync('user') || null;
}

function setUser(u) {
  wx.setStorageSync('user', u);
}

function clearUser() {
  wx.removeStorageSync('token');
  wx.removeStorageSync('user');
}

function hasPerm(code) {
  const u = getUser();
  if (!u || !Array.isArray(u.permissions)) return false;
  return u.permissions.indexOf(code) >= 0;
}

// 超级管理员标记（后端 ADMIN_CODE = 'user:manage'）
function isSuper() {
  return hasPerm('user:manage');
}

module.exports = { getUser, setUser, clearUser, hasPerm, isSuper };
