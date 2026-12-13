// 通用格式化工具
function money(n) {
  const v = Number(n || 0);
  return (
    '¥' +
    v.toLocaleString('zh-CN', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
  );
}

function num(n, d = 2) {
  const v = Number(n || 0);
  return v.toLocaleString('zh-CN', {
    minimumFractionDigits: 0,
    maximumFractionDigits: d,
  });
}

// 取日期部分 yyyy-mm-dd（兼容 '2026-08-16T...' / Date 对象）
function fmtDate(s) {
  if (!s) return '';
  if (s instanceof Date) {
    const p = (x) => (x < 10 ? '0' + x : '' + x);
    return s.getFullYear() + '-' + p(s.getMonth() + 1) + '-' + p(s.getDate());
  }
  return ('' + s).slice(0, 10);
}

function todayStr() {
  const d = new Date();
  const p = (x) => (x < 10 ? '0' + x : '' + x);
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}

// 状态标签样式类
// 合同状态枚举须与后端 CONTRACT_STATUSES=(draft,active,completed,closed) 及 Web 端 statusPill 保持一致。
function statusClass(status) {
  switch ((status || '').toLowerCase()) {
    case 'draft':
      return 'tag-draft';
    case 'active':
      return 'tag-active';
    case 'completed':
      return 'tag-completed';
    case 'closed':
      return 'tag-closed';
    default:
      return 'tag-default';
  }
}

function statusText(status) {
  switch ((status || '').toLowerCase()) {
    case 'draft':
      return '草稿';
    case 'active':
      return '执行中';
    case 'completed':
      return '已完成';
    case 'closed':
      return '已关闭';
    default:
      return status || '未知';
  }
}

module.exports = { money, num, fmtDate, todayStr, statusClass, statusText };
