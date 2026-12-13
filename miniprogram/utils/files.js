// 文件通用工具：类型判定、大小格式化、带鉴权下载、预览/打开。
//
// ⚠️ 为什么不用 `<image src="{{url}}?token=...">`：
//   `/uploads` 需要令牌，主 JWT 拼进 URL 会落到访问日志与 Referer。项目为此专门做了
//   「媒体令牌」方案（scope=media、5 分钟、`/auth/media-token` 续期）。小程序这边改走
//   `wx.downloadFile` + Authorization 头 —— 令牌不出现在 URL 里，且下载得到的本地
//   临时路径可以直接交给 previewImage / openDocument，一条路覆盖图片与文档。
const { getBaseUrl, getToken } = require('./request.js');

const IMG_EXTS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'heic', 'heif', 'tif', 'tiff', 'avif'];
const DOC_EXTS = ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'];
const TEXT_EXTS = ['txt', 'md', 'csv'];
const ARCHIVE_EXTS = ['zip', 'rar', '7z'];

const KIND_LABEL = {
  image: '图片',
  pdf: 'PDF',
  doc: '文档',
  text: '文本',
  archive: '压缩包',
  other: '文件',
};

// wx.openDocument 支持的 fileType（传错或传空会静默失败，故显式映射）
const OPEN_DOC_TYPE = { pdf: 'pdf', doc: 'doc', docx: 'docx', xls: 'xls', xlsx: 'xlsx', ppt: 'ppt', pptx: 'pptx' };

function extOf(name) {
  const s = String(name || '');
  const i = s.lastIndexOf('.');
  return i >= 0 ? s.slice(i + 1).toLowerCase() : '';
}

/** 判定文件类别。优先用原始文件名，其次标题；att 为空时归 other（旧写法会读 att.url 抛 TypeError）。 */
function kindOf(att) {
  if (!att) return 'other';
  const ext = extOf(att.original_name || att.title || att.url || '');
  if (IMG_EXTS.indexOf(ext) >= 0) return 'image';
  if (ext === 'pdf') return 'pdf';
  if (DOC_EXTS.indexOf(ext) >= 0) return 'doc';
  if (TEXT_EXTS.indexOf(ext) >= 0) return 'text';
  if (ARCHIVE_EXTS.indexOf(ext) >= 0) return 'archive';
  return 'other';
}

function sizeText(bytes) {
  const n = Number(bytes || 0);
  if (!n) return '';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + ' KB';
  return (n / 1024 / 1024).toFixed(1) + ' MB';
}

/** 补齐列表渲染所需字段（名称/类别/大小），不改变后端原字段。 */
function decorate(att) {
  const kind = kindOf(att);
  return Object.assign({}, att, {
    kind,
    kindText: KIND_LABEL[kind] || '文件',
    name: att.title || att.original_name || ('附件#' + att.id),
    sizeText: sizeText(att.size),
  });
}

function download(att) {
  return new Promise((resolve, reject) => {
    wx.downloadFile({
      url: getBaseUrl() + att.url,
      header: { Authorization: 'Bearer ' + getToken() },
      timeout: 60000,
      success(res) {
        if (res.statusCode === 200) return resolve(res.tempFilePath);
        if (res.statusCode === 401) return reject({ detail: '登录已过期，请重新登录' });
        if (res.statusCode === 403) return reject({ detail: '无权限查看该文件' });
        reject({ detail: '下载失败（' + res.statusCode + '）' });
      },
      fail(err) {
        reject({ detail: (err && err.errMsg) || '下载失败' });
      },
    });
  });
}

/**
 * 打开一个附件：图片走大图预览，PDF/Office 走 openDocument，文本降级为前 2000 字，
 * 压缩包等不支持的类型如实告知（不假装成功）。
 */
async function open(att) {
  const d = decorate(att);
  wx.showLoading({ title: '打开中', mask: true });
  let path;
  try {
    path = await download(att);
  } catch (e) {
    wx.hideLoading();
    wx.showToast({ title: (e && e.detail) || '下载失败', icon: 'none' });
    return;
  }
  wx.hideLoading();

  if (d.kind === 'image') {
    wx.previewImage({ urls: [path], current: path });
    return;
  }

  if (d.kind === 'pdf' || d.kind === 'doc') {
    const ext = extOf(att.original_name || att.title || '');
    wx.openDocument({
      filePath: path,
      fileType: OPEN_DOC_TYPE[ext] || undefined,
      showMenu: true,
      fail: () => {
        wx.showModal({
          title: '无法直接打开',
          content: '微信不支持预览该格式（或文件已损坏）。可在 Web 端查看：' + d.name,
          showCancel: false,
        });
      },
    });
    return;
  }

  if (d.kind === 'text') {
    wx.getFileSystemManager().readFile({
      filePath: path,
      encoding: 'utf8',
      success: (r) => {
        const s = String(r.data || '');
        const clipped = s.length > 2000;
        wx.showModal({
          title: d.name,
          content: s.slice(0, 2000) + (clipped ? '\n\n（仅显示前 2000 字，完整内容请在 Web 端查看）' : ''),
          showCancel: false,
          confirmText: '知道了',
        });
      },
      fail: () => wx.showToast({ title: '读取失败，请到 Web 端查看', icon: 'none' }),
    });
    return;
  }

  wx.showModal({
    title: '暂不支持预览',
    content: '「' + d.name + '」是' + d.kindText + '，小程序内无法直接打开，请在 Web 端查看。',
    showCancel: false,
  });
}

module.exports = { extOf, kindOf, decorate, sizeText, download, open, KIND_LABEL };
