// 小程序全局配置（**开源发布版**；同步脚本会用本文件覆盖 miniprogram/config.js）
//
// ⚠️ dev 仓库内的同名文件带有联调用的内网地址与演示账号开关，**不随开源发布**。
//
// 用法：
// 1) 开发者工具里勾选「详情 → 本地设置 → 不校验合法域名、TLS 版本以及 HTTPS 证书」
//    （project.config.json 已默认把 urlCheck 设为 false，通常无需手动勾）。
// 2) 本机调试：API_BASE_URL 用 http://127.0.0.1:8000（开发者工具与后端同机）。
// 3) 手机真机预览 / 体验版：改成你的局域网 IP 或公网域名，并把该地址加入微信公众平台
//    「开发管理 → 开发设置 → 服务器域名 → request 合法域名」。
//    正式发布版域名须 HTTPS + ICP 备案且入白名单（端口精确匹配）；局域网 IP 官方豁免。
//
// 动态后端地址：登录页可输入后端地址并持久化到 STORAGE_KEY_API_BASE_URL；
// 请求层每次动态读取，优先级：storage 覆盖值 > 本文件默认值（兜底）。
module.exports = {
  // 请改成你自己的后端地址（本地开发示例：http://127.0.0.1:8000）
  API_BASE_URL: 'http://127.0.0.1:8000',
  STORAGE_KEY_API_BASE_URL: 'api_base_url',
  APP_NAME: '项目助手',
  // 拍照「文字」识别依赖微信「服务市场」的 OCR 服务（如腾讯云 OCR / OcrAllInOne）。
  // ⚠️ 仅「拍照文字」模式用到：需在你的公众平台「服务市场」开通后，填入实际 service ID；
  //    未开通时调用会失败（代码内已做友好提示，不影响其他功能）。
  //    条码 / 二维码识别走 camera 原生 mode="scanCode" + bindscancode，无需开通任何服务。
  OCR_SERVICE_ID: '',
  // 演示账号一键填充：开源仓库默认关闭。
  // 生产环境不得暴露任何明文演示凭据（演示数据由 `python -m app.seed` 灌入开发库）。
  DEMO_LOGIN_ENABLED: false,
};
