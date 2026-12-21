// common.js —— 公共工具层（阶段1 T01 抽取）
// 设计见 docs/system_design_frontend_modularization.md
// 所有工具同时挂到 window，保证尚未拆分的板块内联脚本零回归（老 onclick= 仍按全局名调用）。
(function (global) {
  'use strict';

  // ==================== 明细级分类层级容量（前端唯一真源） ====================
  // ⚠️ 后端真源 = `app/cate_levels.py::MAX_CATE_LEVEL`；**下面这行是它的前端镜像**。
  //    守卫用例 `tests/api/test_supply_cate_level.py::test_frontend_cate_level_matches_backend`
  //    会解析本行并与后端常量比对，不一致直接报红。**改这里之前先改后端。**
  // 放在 common.js（首个加载的模块）而非各业务模块：contracts_supply.js 与 matching.js 都要用，
  // 若各自定义就会出现「同一语义三处魔数」——正是本次 2026-09-12 改造要消除的形态。
  // 🔴 R-0317（2026-12-03）：**不再硬编码数字**。真源在后端 `app/cate_levels.py::MAX_CATE_LEVEL`，
  //   由 `/ui-config.js` 注入到 `window.__SSR_CONFIG__.cateLevels`。
  //   缺失时取 0（分类下拉会空 —— 这是**故意让它显眼失败**，而不是静默用旧值掩盖）。
  const CATE_LEVELS = Number((window.__SSR_CONFIG__ || {}).cateLevels) || 0;
  if (!CATE_LEVELS) {
    console.error("[config] /ui-config.js 未加载或 cateLevels 缺失：分类层级取 0，相关界面会为空");
  }
  // 列字段名（cate1..cateN）与中文层名（一级分类..N级分类）**全部派生**，勿手写展开：
  // 手写会在提高上限时静默漏项（少渲染一级下拉 / 判重少比一级 / 导出少一列）。
  const CATE_FIELDS = Array.from({length:CATE_LEVELS}, (_,i)=>"cate"+(i+1));
  const CATE_LABELS = ["一","二","三","四","五","六","七","八","九","十"]
    .slice(0, CATE_LEVELS).map(n=>n+"级分类");

  // 「未选」类**占位文本** —— 后端镜像 = `app/cate_levels.py::CATE_PLACEHOLDERS`
  // （守卫用例 `test_frontend_cate_placeholders_match_backend` 比对两侧集合）。
  // ⚠️ 为什么需要它（2026-09-12 实测的数据污染事故）：弹窗下拉的占位项是
  //    `<option value="">（未选）</option>`，而保存路径曾取 `option.text` 而非 `value`
  //    ⇒ 「不选分类」时字符串 `'（未选）'` 被当成分类值存进库，污染判重键。
  //    后端已在 API 入口归一（含读侧），这里是**前端侧的兜底与显示判据**。
  const CATE_PLACEHOLDERS = ["（未选）","(未选)","未选","（空）","(空)"];
  /** 分类值归一：`null` / 空白 / 占位文本 → `""`（前端统一用空串表示「未选」，与后端 None 等价）。 */
  function cateNorm(v){
    const s = (v==null ? "" : String(v)).trim();
    return (s && CATE_PLACEHOLDERS.indexOf(s) < 0) ? s : "";
  }

  // 默认 API 地址：优先取当前站点（同源部署——本地 127.0.0.1:8000、云端自动为公网地址）；
  // 直接以 file:// 打开页面时回退到本机地址，保证本地调试仍可用。
  function _defaultApiBase(){
    try{ const o=location.origin; if(o && o!=="null" && !o.startsWith("file:")) return o; }catch(e){}
    return "http://127.0.0.1:8000";
  }

  // 全局应用态（JWT / 当前用户 / 媒体令牌）。其它模块与内联脚本均通过 window.A 访问。
  const A = { base:_defaultApiBase(), token:null, user:null, mediaToken:null, mediaExp:0 };

  // DOM 快捷选择
  const $ = (s)=>document.querySelector(s);

  // HTML 转义（防 XSS）。**必须同时转义引号**（2026-11-21 复查修订）：
  //   本函数有 40+ 处落在**属性值**位置（`value="${esc(x)}"` / `title="${esc(x)}"`），
  //   旧实现只转 `& < >` ⇒ 值里出现一个 `"` 就能截断属性、注入伪造属性
  //   （实测可注入面：contracts_supply.js 序列号/收货方、library_arch.js 上传文件名）。
  //   文本节点里 `&quot;` / `&#39;` 会被解析器还原成 `"` / `'` ⇒ 对纯文本位零视觉变化。
  const esc = (s)=> (s==null?"":String(s)).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  // 属性值转义别名。esc 自 2026-11-21 起已覆盖引号 ⇒ 本别名保留仅为兼容既有调用点，
  // 以及 `DEV_CODING_GUIDE.md` §5 中「data-args 只许 ${escA(JSON.stringify([…]))}」的写法契约。
  const escA = esc;

  // 数字格式化（空值显示 -）
  function fmt(n){return (n==null?"-":Number(n).toLocaleString("zh-CN",{maximumFractionDigits:2}));}

  // 金额计算四舍五入保留两位小数（用于单价×数量等乘法，规避浮点误差）
  // 银行家舍入（四舍六入五成双，向最接近的偶数舍入），保留 2 位小数。
  // 细节：恰好处于中点(.5)时舍入到最接近的偶数；若 .5 之后还有非零小数则视为大于中点、进位。
  // 用 ±1e-9 容限吸收浮点误差，使真正的中点值稳定落入"五成双"分支（而非被误判为四舍或六入）。
  function round2(x){
    if(x==null||x===""||isNaN(x=Number(x))) return 0;
    const neg = x < 0;
    const ax = Math.abs(x);
    const scaled = ax * 100;            // 放大到"分"
    const floor = Math.floor(scaled);
    const frac = scaled - floor;        // 小数部分，落在 [0,1)
    let rounded;
    if (frac < 0.5 - 1e-9) {
      rounded = floor;                  // 四舍
    } else if (frac > 0.5 + 1e-9) {
      rounded = floor + 1;              // 六入（含 .5 之后仍有非零小数）
    } else {
      // 恰好 .5（浮点误差容限内）：五成双——舍入到最接近的偶数
      rounded = (floor % 2 === 0) ? floor : floor + 1;
    }
    let val = rounded / 100;
    val = Math.round(val * 100) / 100;  // 消除浮点残留，如 1.1400000000000001
    return neg ? -val : val;
  }

  function fmtMoney(v){ return '¥'+round2(v||0).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}); }

  // ==================== 时间格式化（**全站唯一入口**，R-0360） ====================
  // 🔴 收敛前全站至少 5 套写法，且分两派口径：
  //    · slice 派（`.replace('T',' ').slice(0,16)`）—— **直出后端 UTC 原文**；
  //    · new Date 派（`new Date(s)` + getHours()）—— **转本地时区**。
  //    后端 182 个时间列全是 `DateTime(timezone=True)`（UTC）⇒ 同一时刻在两派页面上**差 8 小时**。
  //    打印预览更糟：完全不格式化，直出 `2026-12-10T12:39:13.885869Z` 这类 ISO 原文。
  // 口径（2026-12-12 用户拍板）：**统一转本地时区**，格式 `YYYY-MM-DD HH:mm`（到秒 `HH:mm:ss`）。
  // ⚠️ `fmtDt` 返回**纯文本**，不含 HTML —— 调用方仍需自己 `esc()`（与既有写法一致）。
  // ⚠️ 入参可能是**纯日期**（`2026-12-10`）而非时间戳：那种值不带时区语义，
  //    `new Date("2026-12-10")` 会按 UTC 解析、再转本地 ⇒ 东八区会**倒退一天**。
  //    故纯日期原样返回（长度 10 且无 T），不做时区换算。
  // ⚠️ 无法解析时**回退原文**而不是空串：宁可露出原值让人发现数据异常，也不要静默吞成空白。
  function fmtDt(v, withSec){
    if(v===null||v===undefined||v==="") return "";
    const s=String(v).trim();
    if(!s) return "";
    if(/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;          // 纯日期：无时区语义，原样
    const d=new Date(s);
    if(isNaN(d.getTime())) return s;                     // 解析失败：回退原文，不静默吞空
    const p=n=>String(n).padStart(2,"0");
    const head=`${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
    return withSec ? `${head}:${p(d.getSeconds())}` : head;
  }

  // ==================== 业务状态常量（镜像 app/constants.py，R-0333） ====================
  // ⚠️ 这是**前端镜像**，真源 = `app/constants.py`。改这里之前先改后端。
  //    守卫用例 `tests/api/test_constants_parity.py` 会解析下面 `STATUS-PARITY` 块并逐项比对，
  //    不一致直接报红 —— 两处硬编码必然漂移，用例是唯一护栏。
  // 为什么不用 `/ui-config.js` 注入（`CATE_LEVELS` 的做法）：状态值是**代码契约**而不是部署配置，
  //    镜像 + CI 用例能在不起服务时就发现漂移；运行期注入要等页面加载后才暴露。
  // STATUS-PARITY-BEGIN
  const STATUS_VALUES = {
    "CONTRACT": ["draft", "active", "completed", "closed"],
    "DOC": ["draft", "posted", "void"],
    "TRANSFER": ["draft", "posted", "shipped", "received", "void"],
    "STOCKTAKE": ["draft", "counting", "recheck", "posted", "void"],
    "STOCKTAKE_DIFF": ["pending", "duplicate", "both_ok"],
    "ASSEMBLY": ["draft", "posted"],
    "ASSET": ["in_stock", "in_transit", "delivered", "consumed", "missing", "scrapped", "pending_inspection", "disassembled"],
    "LABEL": ["pending", "printed", "confirmed"],
    "COMMISSIONING": ["pending", "passed", "failed"],
    "CLEAN": ["pending", "processing", "done", "failed", "skipped"]
  };
  // STATUS-PARITY-END
  // 状态徽标中文（镜像后端 `constants.STATUS_ZH_ALL`，由 test_constants_parity 守漂移）。
  // 同形冲突值取通用词（如 pending = 待处理）⇒ 需要精确语义时**传族名**，见下面
  // `STATUS_ZH_BY_FAMILY` 的 `statusLabel(s, family)` / `statusPill(s, family)`。
  const STATUS_ZH = {
    "draft": "草稿", "active": "执行中", "completed": "已完成", "closed": "已关闭",
    "posted": "已过账", "void": "已作废", "shipped": "在途", "received": "已接收",
    "counting": "盘点中", "recheck": "复盘中",
    "in_stock": "在库", "in_transit": "在途", "delivered": "已交付", "consumed": "已耗用",
    "missing": "盘亏", "scrapped": "已报废", "pending_inspection": "待检", "disassembled": "已拆解",
    "printed": "已打印", "confirmed": "已确认",
    "passed": "调试完成",
    "running": "运行中", "success": "成功", "dry_run": "试运行",
    "pending": "待处理", "processing": "处理中", "done": "已完成", "failed": "失败",
    "counted": "已盘", "duplicate": "重复", "both_ok": "两处一致",
    "copied": "已复制", "renamed": "改重名后复制", "rejected": "被拒绝", "skipped": "已跳过"
  };
  // 族级精确语义（2026-12-13 落地）：镜像后端 `constants.STATUS_ZH_BY_FAMILY`，逐族一字不差，
  // 由 `test_constants_parity::test_frontend_status_zh_by_family_matches_backend` 守漂移。
  //
  // 为什么必须补这层：`STATUS_ZH` 是**合并表**，同形值只能取通用词 —— `pending` 在标签族是
  // 「待打印」，合并后显示「待处理」。实物码页面把标签状态从手写表改成查镜像时，这一列当场
  // 从「待打印」变成「待处理」（截图实测）⇒ 说明「共用一张合并表」对**多族同页面**的场景不够用。
  // ⚠️ 别退回去各页面写自己的标签表（那正是这次被删掉的第二套真源）。
  // STATUS-ZH-FAMILY-BEGIN
  const STATUS_ZH_BY_FAMILY = {
    contract: { draft: "草稿", active: "执行中", completed: "已完成", closed: "已关闭" },
    warehouse: { draft: "草稿", posted: "已过账", void: "已作废", shipped: "在途", received: "已接收" },
    stocktake: { draft: "草稿", counting: "盘点中", recheck: "复盘中", posted: "已过账", void: "已作废" },
    asset: {
      in_stock: "在库", in_transit: "在途", delivered: "已交付",
      consumed: "已耗用", missing: "盘亏", scrapped: "已报废",
      pending_inspection: "待检", disassembled: "已拆解"
    },
    label: { pending: "待打印", printed: "已打印", confirmed: "已确认" },
    commissioning: { pending: "待调试", passed: "调试完成", failed: "未通过" },
    clean: {
      pending: "待清洗", processing: "清洗中", done: "已清洗",
      failed: "清洗失败", skipped: "已跳过"
    },
    ingest: { pending: "等待中", processing: "处理中", done: "已完成", failed: "失败" },
    audit: { running: "运行中", success: "成功", failed: "失败", dry_run: "试运行" },
    template_copy: { copied: "已复制", renamed: "改重名后复制", rejected: "被拒绝" }
  };
  // STATUS-ZH-FAMILY-END
  // 徽标语义：ok 绿 / warn 黄 / bad 红（未登记的值用默认样式，只显示文字）
  const STATUS_PILL = {
    ok: ["active", "completed", "posted", "received", "in_stock", "printed", "confirmed",
         "passed", "done", "success", "both_ok", "copied", "counted"],
    warn: ["draft", "pending", "processing", "counting", "recheck", "running", "dry_run",
           "shipped", "in_transit", "pending_inspection", "renamed"],
    bad: ["void", "closed", "failed", "missing", "scrapped", "rejected", "skipped", "duplicate"]
  };
  const STATUS = {};
  Object.keys(STATUS_VALUES).forEach(function (k) {
    const obj = {};
    STATUS_VALUES[k].forEach(function (v) { obj[v.toUpperCase()] = v; });
    STATUS[k] = Object.freeze(obj);
  });
  global.STATUS = Object.freeze(STATUS);

  // 状态徽标（R-0331 / WP1 收尾）：中文与语义色都查镜像表，**不再硬编码 4 个合同状态**。
  // ⚠️ `family` 可选：给了就先查该族的精确中文（`statusLabel` 内部），没给沿用合并表
  //    ⇒ 多族同页（如实物码页的资产状态 + 标签状态）必须传族名，否则 `pending` 会显示「待处理」。
  function statusPill(s, family){
    const v = String(s || "");
    const label = statusLabel(v, family);
    let tone = "";
    if (STATUS_PILL.ok.indexOf(v) >= 0) tone = "ok";
    else if (STATUS_PILL.warn.indexOf(v) >= 0) tone = "warn";
    else if (STATUS_PILL.bad.indexOf(v) >= 0) tone = "bad";
    return `<span class="pill ${tone}">${esc(label)}</span>`;
  }

  /** 状态的**纯文本**中文（无徽标）。给下拉 `<option>` 文本用 —— `statusPill` 返回 HTML，
   *  塞进 option 会被当成字面文本（显示 "<span...>"）。
   *
   *  ⚠️ 与 statusPill 共用同一张 `STATUS_ZH` 镜像表（真源 = 后端 `constants.STATUS_ZH_ALL`，
   *  由 `test_constants_parity` 守漂移）⇒ 页面上「徽标里的字」与「下拉里的字」不可能不一致。
   *  这也是实物码页（2026-12-13 独立成模块）**删掉自己那份 6 值标签表**的原因：那张表既缺
   *  `pending_inspection` / `disassembled`，又与这里重复，属于典型的第二套真源。
   *
   *  `family`（asset / label / commissioning / ...）= 先查该族精确语义，缺省回落合并表。
   *  合并表的同形值只能取通用词，多族同页时必须传族名（否则 `pending` 一律显示「待处理」）。 */
  function statusLabel(s, family){
    const v = String(s || "");
    const fam = family ? STATUS_ZH_BY_FAMILY[String(family).toLowerCase()] : null;
    if (fam && Object.prototype.hasOwnProperty.call(fam, v)) return fam[v];
    return STATUS_ZH[v] || v;
  }

  // 状态徽标（严格口径，R-0359，2026-12-11）：与 statusPill 同款徽标、同张镜像表，
  // 差别只有一处 —— **未登记的枚举值不回退原文**，改显示 fallback（默认「未知」），空值显示「—」。
  //
  // 为什么不能直接用 statusPill：它对未知值是 `STATUS_ZH[v] || v`（原样露出后端枚举）。
  //   那是**既有约定**（warehouse.js 的「未登记的组名原样显示，不吞」同源），本函数不改它，
  //   免得顺手改掉别处依赖的行为；需要「不给用户看英文枚举」的位置显式改用本函数。
  // 判据用 hasOwnProperty 而不是 `STATUS_ZH[v]`：后者对 "toString"/"constructor" 这类
  //   原型链上的键会取到**函数**并被 esc 成源码文本 —— 未知值兜底必须先真的「不认识」。
  function statusPillStrict(s, fallback){
    const v = (s == null ? "" : String(s)).trim();
    let label;
    if (!v) label = "—";
    else if (Object.prototype.hasOwnProperty.call(STATUS_ZH, v)) label = STATUS_ZH[v];
    else label = (fallback == null ? "未知" : String(fallback));
    let tone = "";
    if (STATUS_PILL.ok.indexOf(v) >= 0) tone = "ok";
    else if (STATUS_PILL.warn.indexOf(v) >= 0) tone = "warn";
    else if (STATUS_PILL.bad.indexOf(v) >= 0) tone = "bad";
    return `<span class="pill ${tone}">${esc(label)}</span>`;
  }

  // ---- 清洗降级角标 / 提示块（D3，2026-09-21）------------------------------------
  // 「降级」= 清洗**成功**（clean_status=done）但过程中回落了较弱方式
  // （OCR 超时 / 缩放预处理回退 / 表格结构化失败 / 图生文、VLM 转写失败…）。
  // ⚠️ 它**不改变**清洗状态 ⇒ 只看状态列永远发现不了 —— 实锤：一次 VLM 掉线
  // ⇒ 150 张里 17 张静默降级，而任务全部报"成功"（与 D27 同一根因）。
  //
  // ⚠️ 判据一律读后端的 `att.degraded`（唯一实现 `app/ingest/notes.py::is_degraded`）。
  //    **禁止**在此用 `!!att.clean_note && att.clean_status==="done"` 自行复推 ——
  //    两端口径必然随时间漂移（本项目已有同类实锤：D27 的 problem 口径）。
  // 原因是后端 `notes.merge` 汇总好的短句（含环节名，如「图生文降级：超时」）。
  function degradedReason(att){
    return (att && att.clean_note) ? String(att.clean_note) : "";
  }
  /** 列表行角标（窄）：仅在降级时返回内容。`title` 承载完整原因（列宽有限会被截断）。 */
  function degradedBadge(att){
    if(!att || !att.degraded) return "";
    const why = degradedReason(att);
    return `<span class="pill warn" title="清洗时发生了降级（系统已自动回落较弱方式，内容仍可检索）`
      + (why ? "：" + escA(why) : "") + `">⚠ 降级</span>`;
  }
  /** 详情面板提示块（宽）：完整原因 + 影响 + 处置建议（角标塞不下这些）。 */
  function degradedNotice(att){
    if(!att || !att.degraded) return "";
    const why = degradedReason(att);
    return `<div class="degrade-note">
      ⚠️ 本次清洗发生了<b>降级</b>${why ? "：" + esc(why) : ""}<br>
      系统已自动回落为较弱的方式，<b>内容仍可检索</b>，但质量可能偏低。
      常见原因：OCR 超时、缩放预处理回退、表格结构化失败、图生文或转写失败。
      确认原因已消除后，可到「清洗状态」页勾选该文件并「重新清洗所选」重跑。
    </div>`;
  }

  // 轻量 toast 提示
  // 全局提示。**必须走 top layer**（2026-12-10）：主弹窗是 `<dialog>.showModal()`，
  // 它之上只有同样处于 top layer 的元素；纯 z-index 再高也画不上去。
  // 此前弹窗内的 4xx（出库 400、调试建档 422…）都调了 toast，但用户什么都看不到。
  // ⚠️ 兼容：无 popover 支持的浏览器上 `showPopover` 不存在 ⇒ 退化为原先的 z-index 行为。
  let __toastTimer = 0;
  function toast(msg,ok){
    const t=$("#toast");
    t.textContent=msg;t.className="toast show"+(ok?" ok":"");
    try{ if(t.showPopover && !t.matches(":popover-open")) t.showPopover(); }catch(e){}
    clearTimeout(__toastTimer);
    __toastTimer=setTimeout(()=>{
      t.className="toast";
      try{ if(t.hidePopover && t.matches(":popover-open")) t.hidePopover(); }catch(e){}
    },2200);
  }

  // 物资下拉候选标签：编码 | 名称 · 版本 | 型号规格（版本 / 规格为空时省略对应段）。
  // 供「添加物资明细」等 combo 候选/选中回显统一使用；HTML 拼接处须外包 esc()，value 赋值处直接使用。
  // P1 / B3b（方案 §4.4 第①层）：版本紧跟名称 —— 同名+同规格+同品牌的两代配比靠它区分，
  // 否则候选里两行看起来一模一样，用户只能靠编码猜。
  // ⚠️ 这是**纯文本**：既用于 `input.value` 回显，也是 comboSorted 的排序依据（comboSortKey 取第一段=编码）。
  //    带徽标的 HTML 渲染走 matComboLabelHtml（徽标**不进排序文本**）。
  const matComboLabel = (m)=> `${m.code} | ${m.name}` + (m.version_tag ? ` · ${m.version_tag}` : "")
    + (m.spec ? ` | ${m.spec}` : "");

  // 候选行 HTML：纯文本标签 + `BOM n项` 徽标（`bom_item_count > 0` 才显示）。
  // 徽标独立成 span，`data-bom` 供事件委托识别「点徽标看摘要」的点击目标。
  const matComboLabelHtml = (m)=>{
    const n = Number((m && m.bom_item_count) || 0);
    const badge = n > 0 ? ` <span class="combo-badge" data-bom="${m.id}">BOM ${n}项</span>` : "";
    return esc(matComboLabel(m)) + badge;
  };

  // 选中后的常驻回显（纯文本，写进 textContent）：`当前：{编码} | {名称} · {版本} | BOM {n}项`。
  // 为什么需要：候选一收起就看不见了，用户无法确认「选的是哪一版配比」（方案 §4.4 第③层）。
  // 版本为空省略 `·`；`bom_item_count` 为 0/缺失时省略 BOM 段。
  const matCurrentHint = (m)=>{
    if (!m) return "";
    const ver = m.version_tag ? ` · ${m.version_tag}` : "";
    const n = Number(m.bom_item_count || 0);
    const bom = n > 0 ? ` | BOM ${n}项` : "";
    return `当前：${m.code || ""} | ${m.name || ""}${ver}${bom}`;
  };

  // ---------- 物资 BOM 摘要：按需拉取 + 会话内缓存（P1 / B3b） ----------
  // 🔴 只在 hover / 点击时按**单个** material_id 拉，禁止列表渲染时批量预取（否则就是 N+1）。
  // 缓存 Promise 而不是结果：同一行连续 hover 不会打出重复请求。
  const __bomSummaryCache = new Map();
  function materialBomSummary(mid){
    const key = String(mid);
    if (!__bomSummaryCache.has(key)) {
      const req = api("/materials/options/bom-summary?mid=" + encodeURIComponent(mid))
        .then(d => ({ rows: (d && d.rows) || [] }))
        .catch(e => {
          __bomSummaryCache.delete(key);   // 失败不缓存，允许下次重试
          return { error: true, message: (e && e.message) || "加载失败", rows: [] };
        });
      __bomSummaryCache.set(key, req);
    }
    return __bomSummaryCache.get(key);
  }

  // ---------- 通用悬浮卡（单例挂 body） ----------
  // 与 matching.js::showCateHover 同款结构（单例 + 越界翻转 + 锚点 isConnected 失效即隐藏 +
  // mousemove 兜底），但**不复用它的 DOM**：那个带分类专用 id/文本，且其内容由 matching 独占。
  // ⚠️ 位置只写 `el.style.left/top/display`（属性赋值），**不写** `style="..."` / `cssText`（CSP 红线）。
  // 🔴 2026-12-16（使用者截图：提交调试弹窗里 hover 合同号什么都看不见）：主弹窗是
  //    `<dialog>.showModal()`（top layer），body 下普通 div 的 z-index 再高也压不过它
  //    （同 2026-12-10 toast 的坑）。给悬浮卡加 `popover="manual"` + `showPopover()` 进 top layer；
  //    不支持 popover 的浏览器 `showPopover` 不存在 ⇒ 退化为原 z-index 行为（与 toast 同款兼容）。
  //    `.hover-card` 已补 `inset:auto;margin:0` 抵消 popover UA 默认居中（见 index.css）。
  let __hoverCardEl = null, __hoverCardTimer = null;
  function _hoverCardNode(){
    if (__hoverCardEl && __hoverCardEl.isConnected) return __hoverCardEl;
    const el = document.createElement("div");
    el.id = "ssr_hover_card";
    el.className = "hover-card";
    el.setAttribute("popover", "manual");
    el.style.display = "none";
    document.body.appendChild(el);
    __hoverCardEl = el;
    return el;
  }
  function showHoverCard(anchor, html, ev){
    clearTimeout(__hoverCardTimer); __hoverCardTimer = null;
    const el = _hoverCardNode();
    el.innerHTML = html || "";
    el.style.display = "block";
    try { if (el.showPopover && !el.matches(":popover-open")) el.showPopover(); } catch (e) {}
    el.__anchor = (anchor && anchor.isConnected) ? anchor : null;
    // 先放到左上角再量尺寸：避免上一帧的 left/top 影响越界判断
    el.style.left = "0px"; el.style.top = "0px";
    const box = el.getBoundingClientRect();
    let x, y;
    if (ev && typeof ev.clientX === "number" && (ev.clientX || ev.clientY)) {
      x = ev.clientX + 12; y = ev.clientY + 16;
      if (y + box.height + 10 > window.innerHeight) y = ev.clientY - box.height - 10;
    } else if (anchor) {
      const r = anchor.getBoundingClientRect();
      x = r.left; y = r.bottom + 6;
      if (y + box.height + 6 > window.innerHeight) y = r.top - box.height - 6;
    } else { x = 12; y = 12; }
    if (x + box.width + 10 > window.innerWidth) x = window.innerWidth - box.width - 10;
    if (x < 4) x = 4;
    if (y < 4) y = 4;
    el.style.left = x + "px"; el.style.top = y + "px";
  }
  function hideHoverCard(){
    clearTimeout(__hoverCardTimer); __hoverCardTimer = null;
    __hoverSeq++;                      // 作废在途请求（迟到的响应不再弹）
    const el = __hoverCardEl;
    if (!el) return;
    el.style.display = "none";
    try { if (el.hidePopover && el.matches(":popover-open")) el.hidePopover(); } catch (e) {}
    el.__anchor = null;
  }
  function _bomSummaryHtml(payload){
    const rows = (payload && payload.rows) || [];
    const head = `套装组成（${rows.length} 项）`;
    if (payload && payload.error) return `<b>${esc(head)}</b>\n加载失败：${esc(payload.message || "请检查权限或网络后重试")}`;
    if (!rows.length) return `<b>${esc(head)}</b>\n无套装组成`;
    const lines = rows.map(r=>{
      const name = r.material_name || r.material_code || ("#" + r.material_id);
      const indent = Number(r.depth || 1) > 1 ? "└ " : "";
      const off = r.is_active === false ? "（已停用）" : "";
      return `${indent}${esc(name)} × ${esc(String(Number(r.qty_per)))}${off}`;
    });
    return `<b>${esc(head)}</b>\n` + lines.join("\n");
  }
  /** 悬停展开 BOM 摘要（默认 250ms 延迟；`immediate` 供点击徽标用）。 */
  let __hoverSeq = 0;
  function showBomHover(anchor, mid, ev, immediate){
    clearTimeout(__hoverCardTimer); __hoverCardTimer = null;
    const seq = ++__hoverSeq;
    const run = ()=>{
      materialBomSummary(mid).then(payload=>{
        if (seq !== __hoverSeq) return;              // 已被后续 hover / hideHoverCard 取消
        if (anchor && !anchor.isConnected) return;   // 拉取期间面板重建 ⇒ 不再弹
        showHoverCard(anchor, _bomSummaryHtml(payload), ev);
      });
    };
    if (immediate) run(); else __hoverCardTimer = setTimeout(run, 250);
  }
  // 兜底：锚点被面板重建销毁后自动隐藏（mouseleave 在重建时不会触发）
  document.addEventListener("mousemove", ()=>{
    const el = __hoverCardEl;
    if (!el || el.style.display === "none") return;
    const a = el.__anchor;
    if (!a || !a.isConnected) hideHoverCard();
  }, { passive: true });
  // Esc 关闭（触屏/键盘用户；悬停卡本身 pointer-events:none，点不到）
  document.addEventListener("keydown", (e)=>{ if (e && e.key === "Escape") hideHoverCard(); });

  // 通用实体下拉绑定（combo）——候选项与「选中后回填」共用同一套文本格式，保证两者风格一致。
  // 设计 API 契约别名：fmtQty ≈ fmt（数量/金额空值显示 -），escapeHtml ≈ esc（防 XSS）
  const fmtQty = fmt;
  const escapeHtml = esc;
  // 候选排序：按「下拉框里实际显示的那段文字」的自然顺序排，拼接标签以**第一个字段**为准。
  // 自然顺序 = 数字段按数值比较（M001 < M003 < M010 < M100），非数字段走中文习惯的 localeCompare；
  // 同首段时回落到整段文字，保证顺序稳定可预期。
  function naturalCompare(a, b){
    const ax = String(a==null?"":a).match(/\d+|\D+/g) || [];
    const bx = String(b==null?"":b).match(/\d+|\D+/g) || [];
    const n = Math.max(ax.length, bx.length);
    for (let i=0;i<n;i++){
      const x = ax[i], y = bx[i];
      if (x === undefined) return -1;
      if (y === undefined) return 1;
      const xn = /^\d+$/.test(x), yn = /^\d+$/.test(y);
      if (xn && yn){ if (+x !== +y) return +x - +y; continue; }
      const c = x.localeCompare(y, "zh-Hans-CN", { numeric: true, sensitivity: "base" });
      if (c) return c;
    }
    return 0;
  }
  // 拼接标签「A | B | C」的排序判据只取第一段；分隔符涵盖 | ｜ / 、 ; 等常见拼法。
  function comboSortKey(label){
    const s = String(label==null?"":label);
    const cut = s.split(/\s*[|｜/、;；]\s*|\s{2,}/)[0];
    return (cut || s).trim();
  }
  // 返回**新数组**（不改动调用点持有的原数组，避免连带影响别处的遍历顺序）。
  function comboSorted(list, labelOf){
    return (list||[]).toSorted((a,b)=>naturalCompare(comboSortKey(labelOf(a)), comboSortKey(labelOf(b)))
      || naturalCompare(labelOf(a), labelOf(b)));
  }
  global.naturalCompare = naturalCompare;
  global.comboSorted = comboSorted;
  global.comboSortKey = comboSortKey;

  function bindEntityCombo(inpId, boxId, items, placeholder, onSelect, itemText){
    const inp=$("#"+inpId), box=$("#"+boxId);
    if(!inp||!box) return;
    if(placeholder) inp.placeholder=placeholder;
    const txt = itemText || (m=>`${esc(m.code||'')} | ${esc(m.name||'')}`);
    function render(q){
      const list = comboSorted(q ? items.filter(m=>((m.code||"")+" "+(m.name||"")).toLowerCase().includes(q.toLowerCase())) : items, txt);
      if(!list.length){ box.style.display="none"; return; }
      box.innerHTML=list.map(m=>`<div class="combo-item" data-id="${m.id}">${txt(m)}</div>`).join("");
      box.style.display="block";
    }
    inp.addEventListener("focus",()=>render(""));
    inp.addEventListener("input",()=>{
      // 🔴 2026-12-11：用户**改了文字**就必须撤销「已选定」（`data-sel`）。
      //    此前只在 mousedown 选中候选时写 `data-sel`，输入框内容变化时从不撤销 ⇒
      //    调用方（`contracts_supply.js::submitSupply` 等）只读 `data-sel` 判必填 ⇒
      //    用户把客户名清空 / 改成别的字，校验照样通过，**用旧客户静默建了合同**。
      //    正确范式早已存在于 `trace.js::_tnMountCombo`，只是没下沉到本函数。
      //    ⚠️ 程序化赋值（`el.value=...`）不触发 `input` 事件 ⇒ 预填 + 写 `data-sel`
      //       的既有写法（`newSupply` / `newPurchase` 等）**行为不变**。
      if(inp.hasAttribute("data-sel")) inp.removeAttribute("data-sel");
      render(inp.value||"");
    });
    // 点击外部收起由 common.js 的统一 pointerdown 监听处理（见 bindComboOutsideClose），
    // 这里只在选中项或列表为空时隐藏。
    box.addEventListener("mousedown",e=>{
      const it=e.target.closest(".combo-item");
      if(it){ const id=+it.getAttribute("data-id"); const m=items.find(x=>x.id===id);
        // 回填**纯文本**：`txt()` 产出的是 HTML（供候选行 innerHTML 用），直接写进
        // `input.value` 会把 `&` 显示成 `&amp;`。需要正确回显的调用方给 item 加
        // `__label`（纯文本）；未提供的调用点行为不变（零影响）。
        inp.value=m?(m.__label!=null?m.__label:txt(m)):"";
        inp.setAttribute("data-sel", id); box.style.display="none";
        if(onSelect) onSelect(id, m); }
    });
  }

/* 统一收起所有候选下拉：点击 .combo 之外时关闭（2026-11-13）
 *
 * 历史背景：曾有「点击窗口外部保持打开」的需求，但实测形成死角 ——
 * 用户点开「单位」后不选任何项，下拉无法关闭，挡住表单其余字段。
 * 现在统一改为外部点击收起：
 *  - 用 pointerdown 捕获阶段，早于 input 的 focus / 条目自身的 mousedown；
 *  - 点在同一 .combo 内（输入框或列表）不收起，避免选中项前被抢关；
 *  - 只处理内联 `display:block` 的列表（render 的唯一可见态），空列表零开销；
 *  - 顺带收起 BOM 悬浮卡，避免它留在已关闭的下拉旁。
 */
if (!window.__comboOutsideCloseBound) {
  window.__comboOutsideCloseBound = true;
  document.addEventListener("pointerdown", (e) => {
    const t = e.target;
    const insideBox = t && t.closest ? t.closest(".combo-list") : null;
    document.querySelectorAll(".combo-list").forEach((box) => {
      if (box === insideBox) return;
      if (box.style.display !== "block") return;
      const wrap = box.closest(".combo");
      if (wrap && t && wrap.contains(t)) return;   // 同一 combo 的输入框：保持
      box.style.display = "none";
    });
    if (window.hideHoverCard) window.hideHoverCard();
  }, true);
}

function uniq(arr){
  const seen=new Set(), out=[];
  (arr||[]).forEach(x=>{const v=(x==null?"":String(x)).trim(); if(v && !seen.has(v)){seen.add(v); out.push(v);}});
  return out;
}

/* 上传批次号（2026-12-17，D26 补漏）：**一次用户动作生成一次**，同一动作的多个上传请求共用。
 * 后端 `POST /attachments?batch_id=…` 优先采用调用方传入值（缺省才新生成）⇒ 标题栏
 * 「已处理 a / 需处理 b」才能按「这次提交的几个文件」显示，而不是逐文件各成一批（分母恒 1）。
 * 优先 crypto.randomUUID（安全上下文：https / localhost）；不可用时退回 getRandomValues / Math.random 拼 v4。 */
function newBatchId(){
  try{
    if(global.crypto && typeof global.crypto.randomUUID === "function") return global.crypto.randomUUID();
  }catch(e){ /* 非安全上下文可能不可用 ⇒ 走兜底 */ }
  const hex = "0123456789abcdef";
  let s = "";
  try{
    if(global.crypto && global.crypto.getRandomValues){
      const b = new Uint8Array(16); global.crypto.getRandomValues(b);
      for(let i = 0; i < 16; i++) s += hex[(b[i] >> 4) & 15] + hex[b[i] & 15];
    }
  }catch(e){ s = ""; }
  if(s.length !== 32){
    s = "";
    for(let i = 0; i < 32; i++) s += hex[Math.floor(Math.random() * 16)];
  }
  return s.slice(0,8) + "-" + s.slice(8,12) + "-4" + s.slice(13,16) + "-a" + s.slice(17,20) + "-" + s.slice(20,32);
}

/* ---------- 表单字段校验（公共，2026-10）----------
 *
 * 存在的原因：`<input type="date">` 里输入非法内容（2026/13/45、20260230…）时，
 * 按 HTML 规范该 input 的 **value 会变成空串**（`validity.badInput === true`），
 * 于是旧代码 `$("#s_date").value` 拿到的是 `""`：
 *   - 必填校验形同虚设（`if(!date)` 判不出来，因为用户"明明填了"）；
 *   - 更糟的是把**空日期**发给后端，后端落 NULL / 丢弃 ⇒ 表现为「提交成功但数据没进去」，
 *     责任落在数据里，排查成本远高于当场拦下。
 *
 * 设计要点（三条，避免退化成又一处散抄的 if）：
 *  1) **规则可注册**：任何字段类型都能用 `fieldRule(kind, fn)` 追加规则；
 *     内置的合法性校验只是 `date` 的首批规则，**不是写死的特判**。
 *  2) **业务合理性是同一条路上的后续规则**，不用另开一条平行代码：
 *     如「预计到货日期不得早于下单日期」「签约日期不得晚于今天」，只需
 *     `fieldRule('date', (v, opt) => ...)` 按 opt 里的业务上下文返回错误文案。
 *  3) **只有一处负责「值从哪儿来」**：统一走 DOM 读值 + badInput 判定，调用方
 *     不再自己碰 `.value`（这正是 bug 的源头）。
 *
 * 规则函数签名：`(value, opt) => null` 表示通过，返回字符串表示该条不通过（作为错误文案）。
 * `opt` 由调用点传入的表单上下文（label / 业务基准日期 / 是否必填 等）。
 */
const FIELD_RULES = {};
/** 注册一条字段规则；同类规则按注册先后依次执行，第一条不通过即返回。 */
function fieldRule(kind, fn){
  (FIELD_RULES[kind] = FIELD_RULES[kind] || []).push(fn);
}

/** 通用字段校验内核：只吃「纯值 + 上下文」，不碰 DOM（便于同规则复用与单测）。 */
function checkField(kind, value, opt){
  const o = opt || {};
  const v = (value == null ? "" : String(value)).trim();
  // ⚠️ required 默认 **true**：业务表单里日期几乎都是必填，只有调用方显式写 required:false 才算选填。
  //   早前用 `!o.required` 判选填，而调用方常不传该参数 ⇒ undefined 被当 false ⇒ 必填日期留空被直接放行。
  const required = ("required" in o) ? !!o.required : true;
  if (!v && !required) return { ok: true, value: "" };   // 选填且留空：整体放行
  const rules = FIELD_RULES[kind] || [];
  for (const r of rules) {
    const msg = r(v, o);
    if (msg) return { ok: false, msg: msg };
  }
  return { ok: true, value: v };
}

// —— date 规则组之一：合法性（业务合理性见下方「之二」）——
const _DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
fieldRule('date', (v, o) => {
  const label = o.label || "日期";
  if (!v) return `请填写${label}`;
  const m = _DATE_RE.exec(v);
  if (!m) return `${label}格式不正确，应为 YYYY-MM-DD`;
  const y = +m[1], mo = +m[2], d = +m[3];
  const dt = new Date(y, mo - 1, d);
  // 关键：Date 会把 2026-02-30 自动进位成 03-02，必须回比三个分量才能判出「不存在的日子」
  if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d)
    return `${label}不存在（${v} 不是有效日期）`;
  if (o.min && v < o.min) return `${label}不能早于 ${o.min}`;
  if (o.max && v > o.max) return `${label}不能晚于 ${o.max}`;
  return null;
});

// —— date 规则组之二：业务合理性（首批规则）——
// 「本日期不得早于另一个日期」。opt 契约：
//   notBefore     基准日期（YYYY-MM-DD 纯值，由 checkDateField 从 DOM 解析后传入）
//   notBeforeLabel 基准日期的中文名，用于错误文案
// 三条设计约束：
//   1) **基准缺失/非法时不误拦** —— 到货日期本身可能选填，或基准框还没填；
//      此时这条规则没有判断依据，静默放行，把错误留到基准字段自己校验时再报。
//   2) 基准用**字符串比较**而非 Date：两者都已过 YYYY-MM-DD 格式校验，定长且字典序即时间序。
//   3) **必须在合法性规则之后**（注册顺序即执行顺序），否则拿非法日期来比较会得出错误结论。
fieldRule('date', (v, o) => {
  const base = o && o.notBefore;
  if (!base) return null;                       // 依据缺失 ⇒ 不拦（见约束 1）
  if (!v) return null;                          // 本字段选填且留空 ⇒ 无从比较
  if (v < base) return `${(o.label || "日期")}不能早于${o.notBeforeLabel || "基准日期"}（${base}）`;
  return null;
});

/** 取本地时区的 YYYY-MM-DD（不使用 toISOString，避免 UTC 跨天拿到昨天）。 */
function todayStr(){
  const n = new Date();
  return n.getFullYear() + "-" + String(n.getMonth() + 1).padStart(2, "0") + "-" + String(n.getDate()).padStart(2, "0");
}

/* ---------- 掩码日期输入框（公共，2026-10）----------
 *
 * 存在的原因：原生 `<input type="date">` 的年份段**允许输 6 位**（HTML 日期能表示
 * 9999 年以上），光标要收满 6 位或等你按下 `-` 才跳到月份段。实测手感很差：用户想打
 * 「2026-10-16」却变成「202611/11/日」这种半截状态。原生控件的分段光标与跳段逻辑
 * **不暴露给 JS**，业界没有可靠办法在第 4 位后强制跳转 ⇒ 只能自建掩码。
 *
 * 交互契约（3 条）：
 *  1) 输完 4 位年自动补「-」并跳月；输满 2 位月自动跳日；输满 2 位日就地定格。
 *  2) 只收数字，自动裁到 YYYY-MM-DD 的最大长度 10；已完整的日期再输入则**整体重开**
 *     （从第一位重写），符合「重填」直觉。
 *  3) 值形态与原生一致（YYYY-MM-DD），所以 checkField / 后端契约**零改动**；
 *     合法性判断改由掩码完整性承担：日期框不再有 badInput（见 bindDateInput 的注释）。
 *
 * ⚠️ 与 badInput 的关系：改成 type=text 后 `validity.badInput` 恒为 false，
 *   「填了非法内容」不再被浏览器吞成空串，而是**原样留在 value 里**，由 date 合法性
 *   规则（回比年月日三分量）当场拒绝 —— 这正是掩码相对原生控件的优势，提示更准。
 */
const _DATE_RE_MASK = /^(\d{4})-(\d{2})-(\d{2})$/;

/**
 * 生成一个掩码日期输入框的 HTML（文本框 + 日历按钮 + 藏在后面的原生 date 控件）。
 * @param o { id, value, placeholder, cls, disabled } —— value 为 '' 表示留空
 */
let _dpSeq = 0;   // 无 id 的日期框也要给原生控件一个唯一 id（见 dateInputHtml）
function dateInputHtml(o){
  const q = o || {};
  const cls = q.cls ? (" " + q.cls) : "";
  const id = escA(q.id);
  const dis = q.disabled ? " disabled" : "";
  return `<span class="u-datewrap">`
    + `<input id="${id}" type="text" class="u-datemask${cls}" inputmode="numeric"`
    + ` placeholder="${escA(q.placeholder || "YYYY-MM-DD")}"`
    + ` value="${escA(q.value || "")}" maxlength="10" autocomplete="off"${dis}>`
    // 原生 date 控件不直接显示，只作为**日历选择器**：手打走掩码，点 📅 走它。
    // 它不可省 —— type=text 没有 showPicker()，且替代不了原生日期选择器的体验。
    // ⚠️ 即使 aria-hidden，Chromium 仍会因「无 id/name」记一条 Issues（FormEmptyIdAndName）。
    //    补 `id/name` 只为消音，不影响交互：它 tabindex=-1、不参与表单提交（本仓无 form）。
    + `<input id="${id ? id + '_native' : ('dpn_' + (++_dpSeq))}" name="${id || 'date_native'}"
        type="date" class="u-datepick-native" tabindex="-1" aria-hidden="true"${dis}>`
    + `<button type="button" class="u-datepick" title="选择日期" data-datepick="${id}"${dis}>📅</button>`
    + `</span>`;
}

/**
 * 把弹窗内所有掩码日期框接上自动跳段 + 日历按钮。
 * 在 openModal() 渲染完 HTML 后调用即可（幂等：已绑定的元素会打标记跳过）。
 */
function bindDateInputs(root){
  const scope = root || document;
  if (!scope || typeof scope.querySelectorAll !== "function") return;
  scope.querySelectorAll("input.u-datemask").forEach(bindOneDateInput);
  // 日历按钮用事件委托：弹窗内容会被整体重绘，逐个绑定会漏。
  if (scope.__datePickBound) return;
  scope.__datePickBound = true;
  scope.addEventListener("click", (e)=>{
    const btn = e.target && e.target.closest && e.target.closest("[data-datepick]");
    if (!btn) return;
    const id = btn.getAttribute("data-datepick");
    const wrap = btn.closest(".u-datewrap");
    const native = wrap && wrap.querySelector("input.u-datepick-native");
    const inp = document.getElementById(id);
    if (!native) { if (inp) inp.focus(); return; }
    // 把当前掩码值同步给原生控件，它才知道日历该停在哪天。
    if (inp && /^\d{4}-\d{2}-\d{2}$/.test(inp.value || "")) native.value = inp.value;
    if (typeof native.showPicker === "function") {
      try { native.showPicker(); return; } catch (_) { /* 不支持则落回 focus */ }
    }
    native.focus();
  });
  // 原生控件选完 → 写回掩码框。用 change 事件委托，同样躲得过重绘。
  scope.addEventListener("change", (e)=>{
    const native = e.target;
    if (!native || !native.classList || !native.classList.contains("u-datepick-native")) return;
    const wrap = native.closest(".u-datewrap");
    const inp = wrap && wrap.querySelector("input.u-datemask");
    if (inp && native.value) inp.value = native.value;
  });
}

function bindOneDateInput(inp){
  if (!inp || inp.__dateBound) return;
  inp.__dateBound = true;

  // 只取数字，并按「年 4 位 / 月 2 位 / 日 2 位」的固定容量就地装填。
  // ⚠️ 分隔符必须**当场**补：输满 4 位年这一拍就要显示 "2026-"、光标落到月位，
  //    不能等下一次按键才补 —— 那正是原生控件「202611/11/日」那种半截观感的同源问题。
  const commit = (raw)=>{
    const d = String(raw || "").replace(/\D/g, "").slice(0, 8);
    if (d.length === 0) return "";
    if (d.length <= 4) return d.length === 4 ? d + "-" : d;
    if (d.length <= 6) return d.slice(0, 4) + "-" + d.slice(4) + (d.length === 6 ? "-" : "");
    return d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6);
  };

  // 按「段」直接拼（不用 commit 的「抽数字再装填」）：删除某段时必须让后面字段**原地不动**，
  //   若走数字流删就会前移错位（"2026-10-16" 删掉月份变成 "2026-16"，日变 16、月变 16）。
  //   段位置固定（年 0-4 / 月 5-7 / 日 8-10），所以空段表现为 "2026--16"，光标下标始终对得上。
  // 删除后只保留「完整日期的前缀」：值永远是合法形态（"" / "2026" / "2026-10" / "2026-10-16"），
  //   不出现 "2026--1" 这种占位串，也不用维护分隔符占位。
  //   代价是删掉月会把日一起清掉 —— 与原生分段控件「往回改就重打后面几段」一致，可预期。
  const commitPrefix = (segs)=>{
    const out = [];
    for (const s of segs){ if (!s) break; out.push(s); }
    return out.join("-");
  };
  // 按掩码的**位置**拆段（不先剥数字：那样空段会被吃掉、后面字段往前挤一段）。
  const slotsOf = (str)=>{
    const s = String(str || "");
    if (s.charAt(0) === "-") return ["", s.slice(1, 3), s.slice(4, 6)];
    return [s.slice(0, 4), s.slice(5, 7), s.slice(8, 10)];
  };

  // ── 删除与跨段（用户 m03285 定的逻辑 A：先退段，再逐位删）─────────────────
  // 规则一句话：**光标左边是分隔符就只退回上一段末尾（值不变）；否则删掉左边那一位，
  //   本段内数字左移补位；本段被删空时，后面几段一并清掉（要重打）—— 与原生分段控件一致。
  //
  // 关键前提：分隔符位置固定（年 4 / 月 7），所以删任一段里的一位**只影响本段**，
  // 后面几段的数字不会往前挤 —— 不需要为年份单开「整段清空」规则，年份与月/日完全同构。
  //
  // ⚠️ 不能走「剥掉全局数字再重排」的路子：那样删月份首位会把日的数字顶上来，
  //   "2026-10-16" 删掉月的 0 会变成 "2026-101-6"（实测踩过）。
  //   必须按段取（segsOf），在段内 slice，段后截断。
  //
  // 值恒为「完整日期的前缀」：改动任一段，后面几段会一起清掉（要重打），
  // 这与原生分段控件「往回改就重打后面几段」一致，也是唯一能杜绝数字前移的做法。
  const segsOf = (v)=>{
    const d = String(v || "").replace(/\D/g, "");
    return [d.slice(0, 4), d.slice(4, 6), d.slice(6, 8)];
  };
  // 第 k 位数字在掩码里的**起点**下标（k 为 0 基；跨过 4、6 两位各多一个分隔符）
  const posOfDigit = (k)=> k + (k >= 4 ? 1 : 0) + (k >= 6 ? 1 : 0);
  // 停在第 k 位数字**之后**（退段 / 删完一位后光标该在的地方）
  const afterDigit = (k)=> posOfDigit(k) + 1;
  // 第 di 位数字落在哪一段的哪个位置（{ seg: 0年/1月/2日, within }）
  const slotOf = (di)=> di < 4
    ? { seg: 0, within: di }
    : di < 6 ? { seg: 1, within: di - 4 } : { seg: 2, within: di - 6 };
  const digitsBefore = (v, pos)=> (String(v || "").slice(0, pos).match(/\d/g) || []).length;
  // 只保留到第一个空段为止
  const joinSegs = (segs)=>{
    const out = [];
    for (const s of segs){ if (!s) break; out.push(s); }
    return out.join("-");
  };
  const placeCaret = (n)=>{
    const p = Math.max(0, Math.min(n, inp.value.length));
    try { inp.setSelectionRange(p, p); } catch (_) {}
  };
  // 删掉「数字流里的第 di 位」；di 为 -1 表示退段（只挪光标，值不变）
  const eraseDigit = (di)=>{
    const val = inp.value;
    if (di < 0){
      // 退段：光标左边是分隔符 ⇒ 退回上一段数字末尾
      const k = digitsBefore(val, inp.selectionStart) - 1; // 左边最后一个数字的序号
      if (k < 0) return false;
      placeCaret(afterDigit(k));
      return true;
    }
    if (di < 0) return false; // 光标左边没有任何数字可删（框最左端）
    const at = slotOf(di); // { seg, within }
    const segs = segsOf(val);
    segs[at.seg] = segs[at.seg].slice(0, at.within) + segs[at.seg].slice(at.within + 1);
    inp.value = joinSegs(segs);
    // 光标停在「刚删掉的那一位」原来的下标：后面数字整体左移一格，所以**下标不变**。
    //   本段被删空时后面几段会一并截掉、掩码变短，由 placeCaret 夹到新值末尾（= 本段末尾）。
    placeCaret(posOfDigit(di));
    return true;
  };
  inp.addEventListener("keydown", (ev)=>{
    const k = ev && ev.key;
    if (k === "Backspace"){
      // 一律自己处理并阻止默认：浏览器默认删的是「光标左边那个字符」，
      // 而那个字符在段首时恰好是分隔符 ⇒ 第一下等于只删了个横杠（用户 m03285 反馈的现象）。
      ev.preventDefault();
      const pos = inp.selectionStart;
      if (pos !== inp.selectionEnd || !inp.value) return;
      const leftIsSep = inp.value.charAt(pos - 1) === "-";
      eraseDigit(leftIsSep ? -1 : digitsBefore(inp.value, pos) - 1);
      return;
    }
    if (k === "Delete"){
      const pos = inp.selectionStart;
      if (pos !== inp.selectionEnd || !inp.value) return;
      if (inp.value.charAt(pos) === "-"){
        // 光标右侧是分隔符 ⇒ 直接跨到下一段第一位（与 Backspace 的退段对称）
        ev.preventDefault();
        const nxt = digitsBefore(inp.value, pos);
        placeCaret(posOfDigit(nxt));
        return;
      }
      if (pos >= inp.value.length){ ev.preventDefault(); return; }
      ev.preventDefault();
      const at = slotOf(digitsBefore(inp.value, pos));
      const segs = segsOf(inp.value);
      if (at.within >= segs[at.seg].length) return;
      segs[at.seg] = segs[at.seg].slice(0, at.within) + segs[at.seg].slice(at.within + 1);
      inp.value = joinSegs(segs);
      placeCaret(pos);
      return;
    }
    // 左右方向键：落在分隔符上时一次跨过整段，不用一格一格挪。
    if (k === "ArrowLeft" || k === "ArrowRight"){
      const pos = inp.selectionStart;
      if (pos !== inp.selectionEnd || !inp.value) return;
      const d = digitsBefore(inp.value, pos);
      const ch = k === "ArrowLeft" ? inp.value.charAt(pos - 1) : inp.value.charAt(pos);
      if (ch !== "-") return; // 不在段边界，交给浏览器原生移动
      ev.preventDefault();
      // 左：退到左边那个数字的末尾；右：进到右边那个数字的开头
      placeCaret(k === "ArrowLeft" ? afterDigit(d - 1) : posOfDigit(d));
    }
  });
  // ⚠️ 兜底分支要取「按键前的值」，必须在 beforeinput 里存（到 input 事件时浏览器已把字符删掉，
  //   再从 value 反推删的是哪一位并不可靠：首字符被删 / 整段被删都无从分辨）。
  inp.addEventListener("beforeinput", ()=>{
    inp.__datePre = inp.value;
    inp.__dateCaret = typeof inp.selectionStart === "number" ? inp.selectionStart : inp.value.length;
  });
  inp.addEventListener("input", (ev)=>{
    // ⚠️ 整体重开的判据必须用**按键前**的值。浏览器里 input 事件触发时新字符已经插进去了，
    //   此时 value 就是完整的 "2026-10-16"，直接拿它判会连「刚输完第 8 位」这一拍也误判成重填
    //   ⇒ 每输满 8 位就自己清空自己（实测踩过）。
    //   正确做法：按 inputType 区分插入/删除，插入时用 e.data.length 从当前值尾部还原旧值。
    const it = ev && ev.inputType;
    const cur = inp.value;
    if (it === "insertText" && ev.data && cur.length > ev.data.length) {
      const prev = cur.slice(0, cur.length - ev.data.length);
      if (_DATE_RE_MASK.test(prev)) { inp.value = ""; return; }
    }
    // 删除类 inputType 的兜底：Backspace/Delete 已在 keydown 里 preventDefault 并自行处理，
    //   能走到这里的只有「剪切 / 拖选删除 / 右键删除」等浏览器自己发起的情形。
    //   同样要杜绝数字前移（"2026-10-16" 删掉月的首位会得到 "2026-01-6"），
    //   所以按 __datePre 里的「按键前」值定位被删的那一位，删完再装填。
    if (typeof it === "string" && it.indexOf("delete") === 0){
      const pre = inp.__datePre;
      inp.__datePre = null;
      if (pre == null || !pre) { inp.value = commit(cur); return; }
      const p = typeof inp.__dateCaret === "number" ? inp.__dateCaret : pre.length;
      const digits = pre.replace(/\D/g, "");
      // Backspace 删左边那一位（段首时退段，不删数字）；其余按删左边一位处理
      const leftIsSep = pre.charAt(p - 1) === "-";
      const di = leftIsSep ? digitsBefore(pre, p) : digitsBefore(pre, p) - 1;
      if (di < 0){ inp.value = commit(pre); placeCaret(p); return; }
      const at = slotOf(di);
      const segs = segsOf(pre);
      segs[at.seg] = segs[at.seg].slice(0, at.within) + segs[at.seg].slice(at.within + 1);
      inp.value = joinSegs(segs);
      // 光标按「删掉的是哪一位」落到对应掩码位置
      placeCaret(leftIsSep ? posOfDigit(di) : afterDigit(di - 1));
      return;
    }
    inp.value = commit(cur);
    // 光标停在刚输入完那一位的后面 —— 「自动跳段」的手感全在这里。
    const n = inp.value.length;
    try { inp.setSelectionRange(n, n); } catch (_) { /* 少数输入类型不支持 */ }
  });

  // 失焦时按 8 位数字补全（用户可能粘贴了 "2026/1/6" 这类非标准分隔符）。
  inp.addEventListener("blur", ()=>{
    const digits = (inp.value || "").replace(/\D/g, "");
    if (digits.length === 8) inp.value = commit(digits);
  });
}

/**
 * 校验弹窗里的一个日期输入框 —— **业务侧的唯一入口**。
 *
 * @param id    input 的 id
 * @param opt   { label, required=true, errId, min, max, toast=false,
 *                notBeforeField, notBeforeLabel, ...规则透传 }
 * @return { ok, value, msg }；ok=false 时已按 opt.errId / toast 回显错误，调用方直接 return。
 *
 * ⚠️ 判 `validity.badInput` 是**不可省略**的一半：用户在 date 框里敲了非法内容时，
 *   value 是空串，只看 value 无法区分「没填」与「填错了」，前者会给出误导性的提示。
 */
function checkDateField(id, opt){
  const o = opt || {};
  const el = document.getElementById(id);
  if (!el) return { ok: true, value: "", msg: "" };
  const label = o.label || "日期";
  // 「不得早于另一个日期字段」：**基准值在 DOM 层解析**再作为纯值传进内核，
  // 这样 checkField 保持不碰 DOM（规则函数仍可脱离 DOM 单测），而 DOM 只在这一处被读。
  let ro = o;
  if (o.notBeforeField) {
    const baseEl = document.getElementById(o.notBeforeField);
    const baseV = (baseEl && !baseEl.validity?.badInput) ? String(baseEl.value || "").trim() : "";    ro = Object.assign({}, o, { notBefore: baseV, notBeforeLabel: o.notBeforeLabel || "基准日期" });
  }
  let msg = null;
  if (el.validity && el.validity.badInput) {
    // badInput：框内有无法解析成合法日期的输入。此时 value 必为空串（原生 type=date 专有）。
    msg = `${label}不合法，请重新选择（如 ${todayStr()}）`;
  } else {
    // 掩码框的半截输入（如 "2026-10" / "2026"）**不是**合法日期，规则内核会直接判「格式」
    // 错误。这里给一句更贴近操作的提示：缺的是日。
    const raw = String(el.value || "").trim();
    const isMask = el.classList && el.classList.contains("u-datemask");
    if (isMask && raw && !_DATE_RE_MASK.test(raw) && !/^\d{4}-\d{2}$/.test(raw)) {
      const digits = raw.replace(/\D/g, "");
      msg = digits.length >= 5
        ? `${label}不完整，请补全「日」（如 ${todayStr()}）`
        : `${label}不合法，请重新输入（如 ${todayStr()}）`;
    } else {
      const r = checkField("date", raw, ro);
      msg = r.ok ? null : r.msg;
      if (r.ok) return { ok: true, value: r.value, msg: "" };
    }
  }
  const box = o.errId ? document.getElementById(o.errId) : null;
  if (box) box.textContent = msg;
  else toast(msg);
  return { ok: false, value: "", msg: msg };
}

async function exportXlsx(url,filename){
  try{
    const r=await fetch(A.base+url,{headers:{Authorization:"Bearer "+A.token}});
    // P2：401 与 api() 一致跳登录，避免「提示导出失败」却不知道已掉线
    if(r.status===401){toast("登录已失效，请重新登录");logout();return;}
    if(!r.ok){toast("导出失败：HTTP "+r.status);return;}
    const blob=await r.blob();
    const a=document.createElement("a");
    a.href=URL.createObjectURL(blob);a.download=filename;
    document.body.appendChild(a);a.click();a.remove();
    URL.revokeObjectURL(a.href);
    toast("已开始下载",true);
  }catch(e){toast("导出失败："+e.message);}
}

/* ---------- 页签「当前项」的语义（R-0288，2026-11-21） ---------- */
/** 把每组的「当前页签」暴露给辅助技术：`.active` 的加 `aria-current="true"`，其余移除。
 *
 *  为什么是 `aria-current` 而不是 `role="tab"` + `aria-selected`：
 *  标准 tabs 模式要求 `tablist → tab → tabpanel` 一一对应，而本项目的页签**不满足**这个前提 ——
 *  用户管理的 5 个页签共用 `#um_main` 外加 4 个独立 section，调试/仓库的页签各自重绘内容区，
 *  没有稳定的「一个 tab 对应一个 panel」关系。硬套 tabs 语义会造出"tab 指向的 panel 对不上"
 *  的假语义，比不标更糟。`aria-current` 只表达「集合中的当前项」，不要求 panel 关联，正合这里。
 *
 *  ⚠️ 每组页签各自最多一个 `.active`；本函数按**类**同步，不推断分组 ——
 *     所以任何切页签的入口都必须在自己改完 `.active` 之后调一次（6 处，见各模块 setTab）。
 */
function syncTabCurrent(){
  document.querySelectorAll(".tab").forEach(el=>{
    if(el.classList.contains("active")) el.setAttribute("aria-current","true");
    else el.removeAttribute("aria-current");
  });
}

/* ---------- 弹窗 ---------- */
/** 打开一个 `<dialog>`（2026-11-21 批次 2）。
 *  优先原生 `showModal()` —— 焦点陷阱、Esc 关闭、关闭后焦点归还都由浏览器提供，这三件事以前要么没做、
 *  要么各写一遍。老浏览器没有 `showModal` 时退化为 `open` 属性：`dialog.modal[open]` 与
 *  `.modal.show` 两套选择器都能把它显示出来（此时顶部的基线横幅已经在提示升级）。 */
function _openDlg(dlg){
  if(!dlg) return;
  if(typeof dlg.showModal === "function"){ if(!dlg.open) dlg.showModal(); }
  else{ dlg.setAttribute("open",""); }
}
function _closeDlg(dlg){
  if(!dlg) return;
  if(typeof dlg.close === "function" && dlg.open) dlg.close();
  else dlg.removeAttribute("open");
}

// maxWidth：可选，指定本次弹窗宽度（宽表格传 "1180px"）；不传则还原 CSS 默认 620px。
// 每次 openModal 都重设，避免上一次加宽残留到后续弹窗（× / 遮罩关闭不会走业务侧的还原逻辑）。
function openModal(html,maxWidth){
  App.closeAllColFilterPops();
  const box=document.querySelector("#modal .box");
  if(box) box.style.maxWidth = maxWidth || "";
  const dlg=$("#modal");
  $("#modalBody").innerHTML=html;
  // `show` 保留为**兼容标记**：既有 e2e 选择器 `.modal.show` 仍按它定位；
  // 可见性真源已改为 `[open]`（见 index.css 的 `dialog.modal[open]`）。两者由下面的
  // `close` 监听同步，不会出现"类还在、窗已关"的漂移。
  if(dlg) dlg.classList.add("show");
  _openDlg(dlg);
  // 弹窗内容里可能嵌树行（如「批量生成」的节点/分类单选树、迁移模板的分类树）——缩进靠
  // `data-lvl` + CSSOM 落地，故写完统一后处理一次；只认 `[data-lvl]`，对无树的弹窗是空操作。
  // ⚠️ 用 `window.Tree &&`：tree.js 在 index.html 里排在 common.js **之后**（见 tree.js 文件头），
  //    静态检查/单元脚本也可能只装 common.js 而不装 tree.js，直接调用会抛。
  if(window.Tree && window.Tree.applyIndent) window.Tree.applyIndent($("#modalBody"));
  // 掩码日期框统一接自动跳段（2026-10）：写在 openModal 里，业务弹窗无需各自调用。
  // 已绑定的元素带 __dateBound 标记，重复调用是空操作；日历按钮走事件委托。
  bindDateInputs(document);
  // 焦点落点（2026-11-21）：**不**直接聚焦第一个输入框 —— 实测踩过：
  // 本项目的组合框（`.combo-input`）在 `focus` 时就会渲染候选列表，自动聚焦等于
  // "弹窗一打开就凭空展开一个下拉"，用户以为误触；e2e 里再点一次反而把它收起（假失败）。
  // 也不能放任焦点停在 ×：它现在是真实的 `<button>`，回车即关闭弹窗，手快的人会误关。
  // ⇒ 落在**面板容器**（`.box[tabindex=-1]`）上：Tab 才进入 × / 字段，回车不触发任何动作。
  // 内容若显式声明 `autofocus`，以它为准。
  if(dlg && dlg.open){
    const auto = dlg.querySelector("[autofocus]");
    if(auto && typeof auto.focus === "function") auto.focus();
    else{
      const box = dlg.querySelector(".box");
      if(box && typeof box.focus === "function") box.focus();
    }
  }
}
/* ===== 打印预览浮层（`#printModal`，页面级常驻结构，见 index.html） =====
   🔴 2026-12-10（使用者实测：点「打标签 / 补打」→ 系统打印框 → 取消后整页卡死，只能刷新）：
   关闭逻辑原先只写在 **懒加载的 print.js** 里（`Print.closePrintModal` + ESC 监听）。
   而「资产台账」永远不加载 print.js ⇒ 预览浮层一旦弹出就**关不掉**：
   ① × / 关闭 两个按钮的 `data-act="Print.closePrintModal"` 解析不到函数（Print 未定义），点了没反应；
   ② ESC 监听同样没注册；
   ③ 浮层是 `.modal{position:fixed;inset:0;z-index:10000}` 的全屏遮罩 ⇒ 页面看得见点不动。
   三者相乘 = 使用者描述的「卡死」。⇒ 收口到这里（common.js 首屏常驻），并给 `afterprint` 兜底：
   打印结束（无论成功还是取消）都自动收起，绝不把遮罩留在屏上。 */
function closePrintModal(){
  // ⚠️ 用 `$("#id")` 选择器而不是 `document.getElementById('id')`：门禁 C12 会把**新写的**
  //    getElementById 字面量当成「新增 DOM id」，而这两个 id 是 index.html 里的存量 camelCase
  //    （`printModal` / `printArea`），不值得为它们改 id（print.js 里 20+ 处也按选择器取）。
  const m = $("#printModal");
  if(!m) return;
  m.classList.remove("show");
  // 清内容：条码标签一次可能几百个 <i>，留着白占内存，也会让下次预览闪到旧内容
  const area = $("#printArea");
  if(area) area.innerHTML = "";
}
global.closePrintModal = closePrintModal;
document.addEventListener('keydown', e => {
  if(e.key !== "Escape") return;
  const m = $("#printModal");
  if(m && m.classList.contains("show")) closePrintModal();
});
global.addEventListener("afterprint", () => {
  const m = $("#printModal");
  if(m && m.classList.contains("show")) closePrintModal();
});

let _confirmResolve=null;
function closeModal(){
  if(_confirmResolve){ const r=_confirmResolve; _confirmResolve=null; r(false); }
  const dlg=$("#modal");
  if(!dlg) return;
  dlg.classList.remove("show");
  _closeDlg(dlg);
}

/* ---------- 弹窗错误提示：完整可见 + 定位首个出错字段（R-0352，2026-12-11） ----------
   🔴 缺陷现场（UI 摸排 #4）：新增物资空表单点保存 → `#m_err` 写「物资必填字段缺失：名称」，
      但该元素是弹窗 HTML 的**最后一个**（在保存按钮之后），而 `#modal #modalBody` 是
      `max-height + overflow-y:auto` 的滚动容器 ⇒ 提示落在折叠线以下，**只露出半行**；
      且全仓没有任何「滚到出错字段」的动作，用户既看不到完整报错，也不知道该改哪一格。
   修法分两层，**缺一不可**：
     ① `formErr(el, msg, fieldEl)` —— 显式入口：写文案 + 滚到提示 + 高亮并滚到首个出错字段。
     ② `_errWatch` —— 兜底观察器：全仓 74 处 `$("#x_err").textContent=…` 仍是裸赋值，
        不可能逐个改；故用 MutationObserver 盯 `#modalBody` 内的 `.err`，文本由空变非空
        即自动滚到可见。**只保证「看得见」，不猜字段**（猜字段必错：文案与字段无稳定映射）。
   ⚠️ 刻意**不 focus** 出错字段：本项目的 `.combo-input` 一 focus 就展开候选列表
      （见 `openModal` 焦点落点注释），自动聚焦等于「报错时凭空弹一个下拉」，用户以为误触。
      只做滚动 + 描边高亮，焦点仍由用户自己掌控。
   ⚠️ 滚动一律 `block:"nearest"`：已经可见就**不动**，避免把用户正在看的位置拽走。 */
function _errScrollIntoView(el){
  if(!el || typeof el.scrollIntoView!=="function") return;
  try{ el.scrollIntoView({block:"nearest", inline:"nearest"}); }catch(e){ /* 老浏览器忽略 */ }
}
/** 清掉上一次 `formErr` 留下的字段高亮（重试保存时必须先清，否则旧标记残留成"幽灵报错"）。 */
function _errClearMarks(scope){
  (scope||document).querySelectorAll(".err-field-mark").forEach(n=>n.classList.remove("err-field-mark"));
}
/** 弹窗报错统一入口。
 *  @param errEl   错误提示元素（或 `#id` 选择器）
 *  @param msg     文案；传 "" / null 表示清除
 *  @param fieldEl 首个出错字段（元素或 `#id`），可省略 —— 省略时只保证提示可见
 *
 *  🔴 为什么不能只靠两次 `scrollIntoView`：出错字段在表单**顶部**、提示元素在**底部**时，
 *     两次滚动互相打架 —— 后一次会把前一次滚出视口，结果是「看见提示却找不到字段」或反之。
 *     ⇒ 提示框改为 **sticky 钉在滚动容器底边**（`.err-pinned`），字段再滚到视口内：
 *     两者同时可见，且不再依赖它们在 DOM 里的先后顺序。 */
function formErr(errEl, msg, fieldEl){
  const box = (typeof errEl==="string") ? $(errEl) : errEl;
  if(!box) return;
  _errClearMarks(box.closest("#modalBody") || document);
  const text = (msg==null) ? "" : String(msg);
  box.textContent = text;
  box.classList.toggle("err-pinned", !!text);
  if(!text) return;                       // 清空：不钉、不滚、不标
  const fld = (typeof fieldEl==="string") ? $(fieldEl) : fieldEl;
  if(fld){
    fld.classList.add("err-field-mark");
    _errScrollIntoView(fld);
  }
  _errScrollIntoView(box);                // 未钉住时（如 `.err` 不在滚动容器内）仍兜底滚一次
}
/** 兜底：盯 `#modalBody` 里 `.err` 的文本变化，非空时自动滚到**完整可见**。
 *  ⚠️ 全仓 74 处 `$("#x_err").textContent=…` 仍是裸赋值，逐个改不现实 ⇒ 这里统一兜住。
 *  ⚠️ 兜底**只滚不钉**（不擅自改布局）：`.err-pinned` 吸底态只由 `formErr` 显式启用 ——
 *     吸底会把「排在表单中间」的错误框也挪到视口底边，那是布局改动，不该由兜底逻辑替业务决定。
 *  ⚠️ 只观察 `childList/characterData`，**不观察 attributes** ⇒ 回调里不会自我触发，无死循环。 */
let __errWatchOn = false;
function _errWatch(){
  if(__errWatchOn) return;
  const host = $("#modalBody");
  if(!host || typeof MutationObserver!=="function") return;
  __errWatchOn = true;
  const mark = (box)=>{
    if(box && box.classList && box.classList.contains("err") && (box.textContent||"").trim()){
      _errScrollIntoView(box);
    }
  };
  new MutationObserver(muts=>{
    for(const m of muts){
      const t = m.target;
      mark((t && t.nodeType===1) ? t : (t && t.parentElement));
      // `openModal` 整块写 innerHTML 时，`.err` 随父节点一起进来（target 不是它自己）
      if(m.type==="childList" && m.addedNodes){
        m.addedNodes.forEach(n=>{
          if(n.nodeType!==1) return;
          mark(n);
          if(n.querySelectorAll) n.querySelectorAll(".err").forEach(mark);
        });
      }
    }
  }).observe(host, {subtree:true, childList:true, characterData:true});
}
_errWatch();

// 原生 `<dialog>` 的 Esc（以及任何外部 `close()`）只会触发 `close` 事件，**不会**走上面
// `closeModal` 的收尾 ⇒ 必须在这里补一次：否则挂起的 `_confirmResolve` 永不结算，
// `await confirmDialog(...)` / `promptDialog(...)` 的调用方会永远挂着（比如作废流程卡在"等你确认"，
// 页面却已经因为 Esc 关掉了）——这与 `closeConfirm` 必须 `resolve(false)` 是同一条纪律。
(function(){
  const dlg=document.getElementById("modal");
  if(!dlg) return;
  dlg.addEventListener("close", ()=>{
    dlg.classList.remove("show");
    if(_confirmResolve){ const r=_confirmResolve; _confirmResolve=null; r(false); }
  });
})();

function confirmDialog(msg, opts){
  // R-0364：与 `confirmOverlay` 同口径 —— 按钮文案由调用方显式指定，默认「取消 / 确定」。
  const okText = (opts && opts.okText) || "确定";
  const cancelText = (opts && opts.cancelText) || "取消";
  const danger = !!(opts && opts.danger);
  return new Promise(resolve=>{
    _confirmResolve=resolve;
    const h=`<div class="u-mxw440"><p class="u-para">${esc(msg)}</p>
      <div class="d-flex u-row-end u-gap10">
        <button class="ghost sm" data-act="__confirmCancel">${esc(cancelText)}</button>
        <button class="sm${danger ? " u-btn-bad" : ""}" data-act="__confirmOk">${esc(okText)}</button>
      </div></div>`;
    openModal(h);
  });
}
function __confirmOk(){ const r=_confirmResolve; _confirmResolve=null; closeModal(); if(r)r(true); }
function __confirmCancel(){ const r=_confirmResolve; _confirmResolve=null; closeModal(); if(r)r(false); }

/** 「输入一段文字」型弹窗（Promise 化）—— **`confirmDialog` 的输入版**，
 *  用来替换原生 ``prompt()``（审计 P6 D-1：原生弹窗与本项目 UI 语言不一致、
 *  且门禁 C2 只把它当存量基线）。
 *
 *  ⚠️ 与 `confirmDialog` / `confirmTyping` **同源**（同一个 `_confirmResolve` + `openModal`）
 *    ⇒ 同样会覆盖 `#modalBody`，也**不要**在未保存的业务表单弹窗里用它。
 *  ⚠️ resolve 值是 **string 或 null**（取消 / 关窗 ⇒ ``null``，**不是空串**）：
 *    「点确定但留空」与「取消」必须可区分 —— 调用方据此决定「用默认值」还是「中止」。
 *  ⚠️ 空输入的处理**刻意从宽**：确定时空白 ⇒ 返回 ``defaultVal || ""``（而不是 null），
 *    免得用户「想用默认名」却被迫先敲一个字。
 *  ⚠️ 不新增 inline style / cssText（门禁 C4/C6 是只降不升的基线比对）。
 *  ⚠️ inline 钩子名用**双下划线**开头（门禁 C3 的正则要求下划线后紧跟字母）。
 */
function promptDialog(msg, defaultVal){
  return new Promise(resolve=>{
    // ⚠️ `v===false` 也按「取消」处理（返回 null）：`closeModal()` / Esc 收尾统一传 `false`，
    //    若不拦，`String(false).trim()` 会让取消变成字符串 "false" —— 调用方会当成用户填了值。
    _confirmResolve=(v)=>resolve((v==null||v===false)?null:(String(v).trim() || (defaultVal==null?"":defaultVal)));
    const h=`<div class="u-mxw440"><p class="u-para">${esc(msg)}</p>
      <input id="__pd_in" autocomplete="off" value="${escA(defaultVal==null?"":defaultVal)}">
      <div class="u-row-end u-mt14">
        <button class="ghost sm" data-act="__pdCancel">取消</button>
        <button class="sm" data-act="__pdOk">确定</button>
      </div></div>`;
    openModal(h);
  });
}
function __pdOk(){
  const el=$("#__pd_in"), v=el?el.value:"";
  const exMode=!!$("#__vd_mode");
  const rev=$("#__vd_rev");
  // 「同时冲销库存」弹窗里原因必填：留在弹窗内提示，避免关掉后用户还得重新点作废。
  if(exMode && !String(v).trim()){
    toast("作废原因不能为空（它是日后唯一能解释这张单为什么不算数的记录）", false);
    return;
  }
  const r=_confirmResolve; _confirmResolve=null; closeModal();
  if(r) r(exMode
    ? {reason:String(v).trim(), reverse_stock:!!(rev && rev.checked)}
    : v);
}
function __pdCancel(){ const r=_confirmResolve; _confirmResolve=null; closeModal(); if(r)r(null); }

/** 作废原因输入（0104 / R-0247）—— 6 个作废动作共用。
 *
 *  返回原因字符串；**取消或空白 ⇒ null**（调用方据此中止，不发请求）。
 *  ⚠️ 空白刻意**不兜底成默认值**：作废不可恢复，没写原因等于半年后没人能解释这张单
 *    为什么不算数（方案 P2-6 对作废簿的四项要求里，「原因 / 谁」就是这次补的两项）。
 *  文案写在 `promptDialog` 里而不是先 confirm 再 prompt：一步说清后果 + 填原因，
 *  两步确认只会让人更快地点「确定」。
 */
async function askVoidReason(what){
  const v = await promptDialog(
    `作废后该${what}不再参与数量/金额统计与对账，单号永久占位且不可复用；此操作不可恢复。请填写作废原因：`, "");
  if(v === null) return null;
  const s = String(v).trim();
  if(!s){ toast("作废原因不能为空（它是日后唯一能解释这张单为什么不算数的记录）", false); return null; }
  return s;
}

/** 作废 +「是否同时冲销库存」一窗完成（H2，2026-11-09）。
 *
 *  只用于**会写库存**的单据作废（采购到货 / 供货到货 / 供货移交）。返回
 *  `{reason, reverse_stock}`；取消 / 关窗 ⇒ `null`。
 *
 *  - 有 `warehouse:post`：显示勾选框；勾选后调用方带 `reverse_stock=true`，
 *    由后端生成反向流水（同时再校验权限）。
 *  - 无该权限：**不显示勾选项**，但明确告知「只能作废单据，库存与流水保持不变」，
 *    避免旧文案「不再参与对账」让人误以为库存也被撤销。
 *  - 复用 `promptDialog` 的 `#__pd_in` / `__pdOk`：调用方与既有 e2e 选择器不变；
 *    `#__vd_mode` 只用于让 `__pdOk` 返回对象而不是字符串。
 */
async function askVoidReasonEx(what, opts){
  const stockAware = !!(opts && opts.allowReverse);
  if(!stockAware){
    const r = await askVoidReason(what);
    return r === null ? null : {reason:r, reverse_stock:false};
  }
  const canReverse = typeof global.hasPerm === "function" && global.hasPerm("warehouse:post");
  const revBox = canReverse
    ? `<label class="u-row u-mt10 u-fs13"><input type="checkbox" class="libtag-ck u-wauto" id="__vd_rev"> <span>同时冲销已过账库存（生成反向流水，需 warehouse:post）</span></label>`
    : `<div class="muted u-fs12 u-mt6">当前账号无 warehouse:post：只能作废业务单据，库存与流水保持不变。</div>`;
  return new Promise(resolve=>{
    _confirmResolve=(v)=>{
      if(v === false || v == null) return resolve(null);
      resolve({reason:String(v.reason||"").trim(), reverse_stock:!!v.reverse_stock});
    };
    const h=`<div class="u-mxw440">
      <p class="u-para">作废后该${esc(what)}不再参与数量/金额统计，单号永久占位且不可复用；此操作不可恢复。</p>
      <div class="muted u-fs12 u-mt6">若该单据已过账库存：默认只作废单据，库存与流水保持不变；勾选下方选项可同时冲销（生成反向流水，冲销不可撤销）。</div>
      <input id="__pd_in" autocomplete="off" placeholder="填写作废原因（必填）">
      <input type="hidden" id="__vd_mode" value="1">
      ${revBox}
      <div class="u-row-end u-mt14">
        <button class="ghost sm" data-act="__pdCancel">取消</button>
        <button class="sm" data-act="__pdOk">确定</button>
      </div></div>`;
    openModal(h);
  });
}

/** 作废接口回告的统一 toast（H2）：后端用 stock_reversed / stock_note 明确是否冲销。 */
function toastVoidResult(res, wantReverse, fallback){
  if(res && res.stock_reversed) return toast("已作废，并已冲销库存", true);
  if(wantReverse) return toast((res && res.stock_note) || "已作废，但库存未冲销", false);
  return toast(fallback || "已作废", true);
}

// 「输入指定文字」型二次确认（Promise 化）—— 用于**影响面大且不可撤销**的操作
// （如全库重洗）：靠「手打一遍目标文字」阻断顺手点确定。
//
// ⚠️ 与 confirmDialog **同源**（同一个 `_confirmResolve` + `openModal`）⇒ 同样会覆盖 `#modalBody`，
//    因此**不要**在未保存的业务表单弹窗里用它（那类场景见 confirmOverlay 的说明）。
//    复用同一个 resolve 槽是刻意的：`closeModal()` 里「关窗即 resolve(false)」的兜底
//    （点 × / 遮罩关闭）对两者一并生效，不会漏掉一条退出路径。
// ⚠️ 不新增任何 inline style / cssText —— 门禁 C4/C6 是「只降不升」的基线比对。
//    宽度走 `openModal(html, maxWidth)` 的第二参数。
// ⚠️ 本函数与 `__ctCheck` 的 inline 钩子名都是**双下划线开头**：门禁 C3 的正则
//    `(?<![.\w])_[a-zA-Z]` 要求下划线后紧跟**字母**，`__` 开头的名字天然不命中
//    （单下划线开头则会被判为「inline 引用私有变量」而报 ERROR）。
let _typingExpect = "";
function confirmTyping(msg, expect, hint){
  return new Promise(resolve=>{
    _typingExpect = String(expect || "");
    _confirmResolve = resolve;
    const h = `<div>
      <p class="u-para">${esc(msg)}</p>
      ${hint ? `<div class="muted u-fs12 u-mb8">${esc(hint)}</div>` : ""}
      <input id="__ct_in" autocomplete="off" placeholder="${escA(_typingExpect)}" data-act="__ctCheck" data-ev="input">
      <div class="u-row-end u-mt14">
        <button class="ghost sm" data-act="__confirmCancel">取消</button>
        <button class="sm" id="__ct_ok" disabled data-act="__confirmOk">确定</button>
      </div></div>`;
    // 460：比 confirmDialog 的 440 略宽，容纳「请输入 xxx 以确认」这类较长提示
    openModal(h, 460);
  });
}
/** `confirmTyping` 输入框的 oninput 钩子：**逐字等于**目标文字才解锁「确定」。 */
function __ctCheck(){
  const el = $("#__ct_in"), btn = $("#__ct_ok");
  if(el && btn) btn.disabled = el.value.trim() !== _typingExpect;
}
// 二级确认浮层（Promise 化）：**不要**用 confirmDialog 代替。
// confirmDialog 内部调 openModal()，而 openModal 是 $("#modalBody").innerHTML=html —— 会把
// 底层正在填写的业务表单整个覆盖销毁；__confirmOk/__confirmCancel 还会 closeModal()。
// 本函数独立挂载到 body（z-index 9999），关闭后底层业务弹窗与用户已填内容原样保留。

//: 当前打开的确认浮层控制柄（**单例**，2026-10-25）。见 `confirmOverlay` / `closeConfirm`。
let __confirmCtl=null;

/** 确认浮层文案 → HTML（2026-12-11，R-0350）。
 *  🔴 此前是裸 `esc(msg)` 纯文本插入：调用方按 Markdown 习惯写的 `**覆盖**` / `**移除**`
 *     会**原样显示成裸星号**（users.js 三处保存前二次确认、commissioning.js 重开调试确认）。
 *     这类文案出现在「保存/覆盖」的关键确认框里，用户看到裸星号会怀疑系统出错。
 *  ⚠️ 顺序不能反：**先 `esc` 再替换** —— 反过来会把用户数据里的 `<` 当标签解析（XSS）。
 *     `esc` 之后星号不受影响，且 `(.+?)` 不跨行（`.` 不匹配 `\n`）⇒ 不会误吞整段。
 *  ⚠️ 刻意只认 `**粗体**` 一种标记：浮层是确认框，不是富文本编辑器。 */
function _cfMsg(s){ return esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>"); }

function confirmOverlay(msg, opts){
  // 🔴 单例（2026-10-25）：此前**无任何互斥** —— 连续两次调用会叠出两层遮罩，
  //   下面那层再也关不掉（它的 `finish` 只绑在自己那组按钮上，而那组按钮被盖住了）；
  //   视图切换时也不清理 ⇒ 遮罩残留到别的页面（与列筛选浮层同一类"靠约定清理"的缺陷）。
  //    已有实例 ⇒ 先按「取消」收掉：`resolve(false)` 保证上一个调用方**不会永远挂起**。
  if(__confirmCtl) __confirmCtl.finish(false);
  // R-0364：按钮文案**由调用方显式指定**，不再各处手写整块 openModal 确认框。
  //   默认仍是「取消 / 确定」，故既有 40+ 调用点零改动；危险操作用 `danger:true` 换成
  //   「删除」等动词 + 红色，让「这个确定是删东西」在按钮上就看得见（原来全是「确定」）。
  const okText = (opts && opts.okText) || "确定";
  const cancelText = (opts && opts.cancelText) || "取消";
  const danger = !!(opts && opts.danger);
  return new Promise(resolve=>{
    // 二级确认浮层改用**原生 `<dialog>`**（2026-11-21 批次 2）。这不是"更现代"，是**必须**：
    // 主弹窗 `#modal` 已用 `showModal()` 进入 top layer，普通层元素无论 z-index 多高都压不过它 ——
    // 沿用原来的 `div{z-index:10001}` 会让下单弹窗里的二次确认被整个盖住（真故障，不是理论风险）。
    // 遮罩/居中改由 `.cf-modal` 类承担（index.css，含 `::backdrop{background:transparent}`），
    // 这里**不再写任何内联样式**，顺带把门禁 C6 的 cssText 用量从 4 降到 3。
    const el=document.createElement("dialog");
    el.className="cf-modal";
    // data-testid：e2e 测试用的稳定选择器。纯属性新增，不参与任何样式/行为逻辑，
    // 删除它只会让 e2e 失效、不影响功能。
    el.setAttribute("data-testid","confirm-overlay");
    el.innerHTML=`<div class="cf-box">
      <p class="u-para">${_cfMsg(msg)}</p>
      <div class="d-flex u-row-end u-gap10">
        <button class="ghost sm" data-confirm="no" data-testid="confirm-no">${esc(cancelText)}</button>
        <button class="sm${danger ? " u-btn-bad" : ""}" data-confirm="yes" data-testid="confirm-yes">${esc(okText)}</button>
      </div></div>`;
    let done=false;
    const finish=v=>{
      if(done)return;
      done=true;
      _closeDlg(el);
      el.remove();
      if(__confirmCtl && __confirmCtl.el===el) __confirmCtl=null;
      resolve(v);
    };
    // Esc：原生 dialog 会先 `cancel` 后 `close`，不会走 finish ⇒ 必须在这里兜一次，
    // 否则 `await confirmOverlay(...)` 的调用方永远挂起（同上一条纪律：关闭必须 resolve）。
    el.addEventListener("close", ()=>{ if(!done) finish(false); });
    el.addEventListener("click",e=>{
      const a=e.target&&e.target.getAttribute?e.target.getAttribute("data-confirm"):null;
      if(a==="yes")finish(true);
      else if(a==="no")finish(false);   // 需求变更：点击遮罩空白处不再取消，仅“取消”按钮可关闭
    });
    document.body.appendChild(el);
    _openDlg(el);
    __confirmCtl={el,finish};
  });
}

/** 关闭当前确认浮层（按**取消**处理）。供视图切换统一收口调用 —— 见 `app.js::_showView`。
 *  ⚠️ 必须 `resolve(false)` 而不是只 `remove()`：否则 `await confirmOverlay(...)` 的调用方
 *  会永远挂起（比如删除流程卡在"等你确认"，页面却已经切走了）。 */
function closeConfirm(){ if(__confirmCtl) __confirmCtl.finish(false); }
// 需求变更：点击遮罩层（窗口外部）不再自动关闭弹窗，弹出窗口保持打开。
// 关闭仍通过显式控件（× 关闭按钮、取消/确定/完成按钮）进行。
// window.onclick=(e)=>{if(e.target.id==="modal")closeModal();};

/* ============ overlay 浮动滚动条（浮动在内容之上、自动隐藏） ============
 * 原生滚动条已由 CSS 隐藏（不占布局宽度 → 切换菜单时页面不再左右晃动）。
 * 本组件自绘细条指示器，覆盖在内容上层：
 *   - 显示时机：容器滚动时 / 鼠标悬停容器或滚动条位置时；
 *   - 隐藏时机：停止滚动约 1.3s 后自动淡出；
 *   - 支持拖动指示条滚动（原生条已隐藏，拖动需自实现）。
 * scope：滚动容器；dir：'v' 垂直（页面级 fixed）| 'h' 横向（容器级 absolute）。
 */
function ovScroll(scope, dir){
  if(!scope || scope.__ov) return;
  const isPage=(scope===document.scrollingElement||scope===document.documentElement||scope===document.body);
  const bar=document.createElement("div");
  bar.className="ov-bar "+(dir==="h"?"h":"v")+(isPage?" page-"+dir:"");
  // 条挂容器内（absolute 子元素）：容器被 innerHTML 重建时随容器一起销毁，无孤儿残留。
  // 注意：absolute 子元素会随容器滚动一起移动（视觉位置 = style.left - scrollLeft），
  // 因此 update() 写入位置时必须做滚动补偿（style.left = 视觉位置 + scrollLeft），
  // 否则拖动/滚动时条会被内容带走（表现为「内容滚了但条不动/消失」）。
  // 页面级条挂 body（fixed 定位，不随页面滚动，无需补偿）。
  (isPage?document.body:scope).appendChild(bar);
  const st={bar,dir,isPage,timer:null};
  scope.__ov=st;
  const el=()=> isPage? document.scrollingElement : scope;
  // 标题栏占位高：**只有页面级垂直条**需要扣掉（容器级条画在容器内、横向条在视口底，均与标题栏无关）。
  // 统一从这里取，保证 `update()`（画条）与 `pointerdown`（拖动换算）用的是**同一个数值**。
  const hdrH=()=>{
    if(dir==="h" || !isPage) return 0;
    const h=document.querySelector("body > header");
    return h?h.offsetHeight:0;
  };
  // 轨道长 = 指示条可移动的像素跨度（= 拖动换算的分母）。
  // ⚠️ 必须与 update() 画条所用轨道一致，否则「条拖到轨道尽头」与「内容滚到尽头」不重合
  //    —— 2026-09-11 实测：只改画条位置不改此处，页面 2446px 可滚，条拖满行程只滚到 2234px（拖不到底）。
  const trackLen=()=>{
    const e=el();
    const base=(dir==="h")?e.clientWidth:e.clientHeight;
    return Math.max(1, base-hdrH());
  };
  const show=()=>{ bar.classList.add("show"); clearTimeout(st.timer); st.timer=setTimeout(()=>bar.classList.remove("show"),1300); };
  const update=()=>{
    const e=el(),cw=e.clientWidth,ch=e.clientHeight,sw=e.scrollWidth,sh=e.scrollHeight;
    if(dir==="h"){
      if(sw<=cw+1){bar.style.display="none";return;}
      bar.style.display="";
      const len=Math.max(40,Math.round(cw*cw/sw));
      bar.style.width=len+"px";
      // 滚动补偿：absolute 子元素视觉位置 = style.left - scrollLeft，写入时加回 scrollLeft
      bar.style.left=Math.round((cw-len)*(e.scrollLeft/(sw-cw)) + e.scrollLeft)+"px";
    }else{
      if(sh<=ch+1){bar.style.display="none";return;}
      bar.style.display="";
      // 2026-09-11（用户要求「把那根 6px 半透明细条放到标题栏下面，滚上去也看不到」）：
      //   标题栏改 sticky 后常驻视口顶部（高 hdrH），而本条的轨道原为**整视口**（0 → ch），
      //   故 scrollTop 较小时细条会压在标题栏右端的空 padding 区上（不压文字但可见）。
      //   轨道改为「标题栏底 → 视口底」：起始 top = hdrH，可移动距离 = track - len。
      //   ⚠️ 这里只是**视觉位移**，不参与拖动换算 —— 见下方 pointerdown 里的 `track`：
      //      那是「指针位移 → 内容位移」的映射比例，与条画在屏幕哪个位置无关，
      //      给它加 header 偏移会让拖动行程与内容行程错配（拖到底/拖不到底）。
      //   ⚠️ 条长同比例换算到新轨道（`track²/(sh-hdrH)` ≡ 可见占比 × 轨道长）。
      //      若沿用旧的 `ch²/sh`：页面仅轻微超高时它会 > track → 位移区间为负、条被钉死在顶部不跟随。
      //   ⚠️ 非页面级（容器级）条：`hdrH()` 恒返回 0 → 本分支退化为**与改动前逐字等价**的
      //      `len=max(36,ch²/sh)` 与 `top=(ch-len)·ratio`，零回归（容器内没有常驻标题栏可压）。
      const hH=hdrH();                          // ⚠️ 在本分支写 style 之前读（避免强制同步布局）
      const track=trackLen();
      const len=Math.min(track,Math.max(36,Math.round(track*track/Math.max(1,sh-hH))));
      bar.style.height=len+"px";
      // 页面级为 fixed（不随滚动），无需补偿
      bar.style.top=Math.round(hH+(track-len)*(e.scrollTop/(sh-ch)))+"px";
    }
  };
  (isPage?window:scope).addEventListener("scroll",()=>{update();show();},{passive:true});
  window.addEventListener("resize",update);
  if(isPage){
    // 页面级：鼠标移到视口右边缘附近即显示垂直滚动条
    document.addEventListener("mousemove",ev=>{ if(dir==="v" && ev.clientX>innerWidth-12) show(); });
  }else{
    const wrap=scope;
    wrap.addEventListener("mouseenter",show);
    wrap.addEventListener("mouseleave",()=>bar.classList.remove("show"));
    // 容器级：鼠标移到容器底部边缘附近即显示横向滚动条
    wrap.addEventListener("mousemove",ev=>{
      if(dir==="h" && ev.clientY>wrap.getBoundingClientRect().bottom-14) show();
    });
  }
  // 拖动指示条（原生条已隐藏）
  // 注意：拖动中必须同步刷新条位置（st.update），不能只依赖 scroll 事件的异步派发——
  // 浏览器在连续 scrollLeft 赋值时会合并/延迟 scroll 事件，导致内容已滚动而条未跟上。
  // 事件挂在 document 级并配合 setPointerCapture，规避指针移出条元素后事件丢失。
  bar.addEventListener("pointerdown",ev=>{
    ev.preventDefault();
    try{ bar.setPointerCapture(ev.pointerId); }catch(e){}
    const e=el(),isH=dir==="h";
    const start=isH?ev.clientX:ev.clientY;
    const startScroll=isH?e.scrollLeft:e.scrollTop;
    const range=isH?(e.scrollWidth-e.clientWidth):(e.scrollHeight-e.clientHeight);
    const barLen=isH?parseFloat(bar.style.width):parseFloat(bar.style.height);
    // ⚠️ 用统一的 `trackLen()`（页面级垂直条已扣掉标题栏高）：与条的**可视行程**一致，
    //    否则把条拖到行程尽头时内容并没滚到尽头（详见 trackLen 定义处注释）。
    const track=trackLen();
    const mv=ev2=>{
      const d=(isH?ev2.clientX:ev2.clientY)-start;
      const t=startScroll+d*(range/Math.max(1,(track-barLen)));
      if(isH)e.scrollLeft=t; else e.scrollTop=t;
      st.update();      // 同步条位置（scroll 事件可能被合并/延迟，不能等它）
      show();
    };
    const up=()=>{
      document.removeEventListener("pointermove",mv);
      document.removeEventListener("pointerup",up);
      document.removeEventListener("pointercancel",up);
    };
    document.addEventListener("pointermove",mv);
    document.addEventListener("pointerup",up);
    document.addEventListener("pointercancel",up);
  });
  update();
  st.update=update;
}
function ovMountAll(){
  ovScroll(document.scrollingElement||document.documentElement,"v");
  // #panel 由 innerHTML 动态重建：条挂在容器内随容器一起销毁，无孤儿残留；
  // 挂载前先清掉容器内可能残留的条（如以「复制现有 DOM」方式重建时被克隆的条），再挂新条。
  document.querySelectorAll(".tbl-scroll").forEach(el=>{
    if(!el.__ov){
      el.querySelectorAll(":scope > .ov-bar").forEach(b=>b.remove());
      ovScroll(el,"h");
    }
  });
}
// #panel 由 innerHTML 动态重建：MutationObserver 自动为新出现的 .tbl-scroll 挂载；
// 旧容器整体替换时指示条随子元素一起回收，无泄漏（挂载有 __ov 标记防重复）。

  // 暴露到 window，保证老内联代码零回归

  global.A = A;
  // 明细级分类层级容量（前端唯一真源，镜像 app/cate_levels.py::MAX_CATE_LEVEL）
  global.CATE_LEVELS = CATE_LEVELS;
  global.CATE_FIELDS = CATE_FIELDS;
  global.CATE_LABELS = CATE_LABELS;
  global.CATE_PLACEHOLDERS = CATE_PLACEHOLDERS;
  global.cateNorm = cateNorm;
  global._defaultApiBase = _defaultApiBase;
  global.$ = $;
  global.esc = esc;
  global.escA = escA;
  global.fmt = fmt;
  global.fmtQty = fmtQty;
  global.escapeHtml = escapeHtml;
  global.round2 = round2;
  global.fmtMoney = fmtMoney;
  global.fmtDt = fmtDt;                    // R-0360：全站唯一时间格式化入口
  global.statusPill = statusPill;
  global.statusPillStrict = statusPillStrict;   // R-0359：未知枚举值兜底，不回退原文
  global.statusLabel = statusLabel;             // 纯文本中文（下拉 use；与徽标同一张镜像表）
  global.STATUS_ZH_BY_FAMILY = STATUS_ZH_BY_FAMILY;   // 族级中文镜像（statusLabel 的第二参）
  global.degradedBadge = degradedBadge;      // D3：列表行降级角标（唯一实现）
  global.degradedNotice = degradedNotice;    // D3：详情面板降级提示块（唯一实现）
  global.degradedReason = degradedReason;    // D3：降级原因原文（供 title / 自定义渲染）
  global.toast = toast;
  // S9 分页截断提示：列表达到服务端默认页大小（200）时提示可能未展示完。
  // 完整分页 UI（无限滚动/页码）属 S9 批次 3，落地前以此兜底防「误以为全量」。
  function truncHint(list, pageSz) {
    pageSz = pageSz || 200;
    if (Array.isArray(list) && list.length >= pageSz) {
      return `<tr><td colspan="24" class="muted u-fs12 tac u-p8">⚠ 已显示前 ${pageSz} 条（服务端分页上限）——数据可能未完全展示，后续完整分页控件规划中</td></tr>`;
    }
    return "";
  }
  global.truncHint = truncHint;
  global.matComboLabel = matComboLabel;
  // P1 / B3b：候选行 HTML（含 BOM 徽标）、按需 BOM 摘要、通用悬浮卡
  // 裸全局暴露：contracts_supply / contracts_purchase 的调用点是**裸标识符**
  // （与 checkDateField 同款教训 —— 只挂 Common 命名空间会在弹窗里 ReferenceError）。
  global.matComboLabelHtml = matComboLabelHtml;
  global.matCurrentHint = matCurrentHint;
  global.materialBomSummary = materialBomSummary;
  global.showBomHover = showBomHover;
  global.showHoverCard = showHoverCard;
  global.hideHoverCard = hideHoverCard;
  global.bindEntityCombo = bindEntityCombo;
  global.uniq = uniq;
  global.newBatchId = newBatchId;   // 上传批次号（一次用户动作一个；见函数注释）
  global.exportXlsx = exportXlsx;
  global.syncTabCurrent = syncTabCurrent;
  global.openModal = openModal;
  global.closeModal = closeModal;
  global.formErr = formErr;                 // R-0352：弹窗报错统一入口（写文案 + 滚到可见 + 标首个出错字段）
  global.confirmDialog = confirmDialog;
  global.confirmOverlay = confirmOverlay;
  global.confirmTyping = confirmTyping;
  global.promptDialog = promptDialog;
  global.askVoidReason = askVoidReason;   // 0104 / R-0247：6 个作废动作共用（IIFE 内必须显式挂窗）
  global.askVoidReasonEx = askVoidReasonEx; // H2：会写库存的单据作废，附「同时冲销」选项
  global.toastVoidResult = toastVoidResult; // H2：按 stock_reversed / stock_note 回告
  global.__pdOk = __pdOk;
  global.__pdCancel = __pdCancel;
  global.__confirmOk = __confirmOk;
  global.__confirmCancel = __confirmCancel;
  global.__ctCheck = __ctCheck;
  global.ovScroll = ovScroll;
  global.ovMountAll = ovMountAll;

  /** 隐藏元素自身 —— 原写法是内联 onerror 属性（把 `display` 设为 `none`，图载失败即隐藏），
   *  由 R-0043 外置为 `data-ev="error" data-act="hideSelf" data-args="[&quot;$el&quot;]"`。
   *  走 **CSSOM** 赋值 ⇒ CSP 的 `style-src` **不拦**（它只管 HTML 里的 `style=` 与 `<style>`）。 */
  function hideSelf(el) { if (el) el.style.display = 'none'; }
  global.hideSelf = hideSelf;
  // v2.6 S10（评审 §3.5 首屏懒加载）：动态加载 /ui/js/*.js，已加载则秒返；未加载则
  //   insert <script> 等 onload。被懒加载的模块（commissioning.js 121KB、print.js 57KB）
  //   不在首屏下载，进入对应 tab 才付代价——首屏 684KB → ~510KB（节省约 174KB 传输，
  //   gzip 后约 50KB）。维护「加载顺序即依赖顺序」（DEV_CODING_GUIDE §1.2）：被懒加载的
  //   模块若依赖其他模块，那些依赖必须在首次 lazyLoad 前已就绪（当前懒的两块只依赖更早
  //   的同步模块，依赖顺序天然成立）。
  const _lazyScriptCache = {};
  function lazyLoad(src) {
    if (_lazyScriptCache[src]) return _lazyScriptCache[src];
    // ⚠️ 审计 P1-4：加载失败必须 reject（旧写法只 resolve()）—— 否则调用方会在模块
    //    根本不存在的情况下继续执行 Commissioning.render() / Print.renderPrintManage()
    //    → TypeError 白屏且用户看不到任何提示。
    //    同时删除缓存条目，使下次进入该 tab 能真正重试（与「拉取失败不得写已缓存标记」同族）。
    _lazyScriptCache[src] = new Promise((resolve, reject) => {
      if (document.querySelector('script[src="' + src + '"]')) return resolve();
      const s = document.createElement("script");
      s.src = src;
      s.onload = () => resolve();
      // ⚠️ 失败时除删缓存外，还必须把 <script> 元素移出 DOM —— 上面那条 querySelector 守卫
      //    只判「元素是否存在」，残留的失败元素会让下次重试**直接 resolve()**，
      //    模块仍不存在 → 调用方照样 TypeError。两步缺一不可。
      s.onerror = () => {
        delete _lazyScriptCache[src];
        s.remove();
        reject(new Error("模块加载失败：" + src));
      };
      document.head.appendChild(s);
    });
    return _lazyScriptCache[src];
  }
  global.lazyLoad = lazyLoad;

  /* ============ 懒加载模块的「外部入口占位」（2026-10-17 修） ============
   * 事故现象：供货「移交」、采购「签收」页签的「打印」按钮点击无反应。
   * 根因：print.js 是懒加载模块（v2.6 S10，**不在首屏脚本里**，只有切到「打印管理」
   *   页/审计页才加载）。合同页按钮写的是 `data-act="Print.gotoPrint"`，派发器自
   *   window 解析 `Print.gotoPrint` —— 在 print.js 加载前它**不存在**，派发器只往
   *   console 报一条「data-act 指向的目标不存在」⇒ 用户端就是「点了没反应」。
   * 修法：预建 `window.Print` 占位命名空间，`gotoPrint` 先 lazyLoad 再委派真身。
   * ⚠️ print.js 加载完会**整体替换** `window.Print`（其导出即 `global.Print = {...}`）
   *    ⇒ 占位自动退役；**若将来把 print.js 的导出改成「合并」写法，本段会与真身互撞**。
   * ⚠️ 判据是 `!global.Print`：已加载过（例如先进过打印管理页）则本段完全不介入。 */
  const _printEntryGotoPrint = function printEntryGotoPrint(form, content, cid, rid) {
    const fail = function (msg) {
      try { console.error("[print-entry] " + msg); } catch (e) { /* console 不可用也要继续 */ }
      try { if (typeof global.toast === "function") global.toast(msg); } catch (e) { /* toast 不可用也要继续 */ }
    };
    lazyLoad("/ui/js/print.js").then(function () {
      const fn = global.Print && global.Print.gotoPrint;
      // 自引用守卫：若 print.js 的导出形态变了（未替换命名空间），避免无限递归。
      if (typeof fn === "function" && fn !== _printEntryGotoPrint) fn(form, content, cid, rid);
      else fail("打印模块已加载但入口缺失（Print.gotoPrint）");
    }, function () {
      fail("打印模块加载失败，请检查网络后重试");
    });
  };
  if (!global.Print) global.Print = { gotoPrint: _printEntryGotoPrint };

  // 跨模块共享状态：原内联「全局 let」，因被多个模块读写而提升为全局属性
  // （_u* 由 auth.js 的 logout() 重置、users.js 读写；SHIP_KIND 被 trace.js 使用）
  // 阶段1 收紧：Common 命名空间（所有 inline `Common.xxx(...)` 通过该对象调用）
  // 保留 global.X = X 单值暴露不动（基础设施层，window.A / window.fmt 仍可用）
  global.Common = {
    _defaultApiBase, fmt, fmtQty, escapeHtml, round2, fmtMoney, fmtDt,
    statusPill, statusPillStrict, statusLabel, toast, matComboLabel, bindEntityCombo, uniq,
    matComboLabelHtml, matCurrentHint, materialBomSummary, showBomHover, showHoverCard, hideHoverCard,
    esc, escA, $, A,
    openModal, closeModal, formErr, confirmDialog, confirmOverlay, closeConfirm, confirmTyping, hideSelf,
    __confirmOk, __confirmCancel, __ctCheck, ovScroll, ovMountAll,
    // 表单字段校验（公共，2026-10）：规则可注册，业务合理性校验是同一条路上的后续规则
    fieldRule, checkField, checkDateField, todayStr, FIELD_RULES,
    dateInputHtml, bindDateInputs,
    exportXlsx, SHIP_KIND: global.SHIP_KIND
  };

  global.SHIP_KIND = { order: "下单", arrive: "到货" };

  // 表单字段校验内核同时**单值暴露**为全局（与 fmt/toast/openModal 同口径，基础设施层）：
  // contracts_supply / contracts_purchase / pricing_apply 的调用点是**裸标识符**
  // `checkDateField("s_date", …)`，不是 `Common.checkDateField(...)`。只挂 Common 命名空间
  // 时那些调用点会 ReferenceError「checkDateField is not defined」，整条下单/签约保存全废
  // （2026-10-16 实测：供货合同下单弹窗保存直接报「操作失败：checkDateField is not defined」）。
  global.fieldRule = fieldRule;
  global.checkField = checkField;
  global.checkDateField = checkDateField;
  global.todayStr = todayStr;
  global.dateInputHtml = dateInputHtml;
  global.bindDateInputs = bindDateInputs;

  global._uUsers = []; global._uSelId = null; global._uSearch = ""; global._uStatus = "all";
})(window);
