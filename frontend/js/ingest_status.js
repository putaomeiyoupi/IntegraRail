/* ingest_status.js —— 资料库「清洗状态」页（2026-09-18 新增）
 *
 * 用途：让用户**自己**看到清洗异常并就地修复。在此之前，`clean_status` 的 `skipped`
 * 是**终态**（worker 只捞 pending）⇒ 抽取 / OCR 能力补齐后，老附件永远停在"未抽取"，
 * 页面上也**看不到任何迹象**（前端此前零处使用该字段）。
 *
 * ⚠️ 数据源是 `GET /ingest/files`，它与标题栏用的 `GET /ingest/progress` **口径不同**：
 *   前者**只含当前用户可见的附件**（summary 也按可见范围算），后者是全量计数。
 *   不要用本页数字去对全库总数 —— 那正是设计意图（看不到的文件不该被感知到）。
 *
 * ⚠️ 交互相对于普通列表的特殊之处：**勾选不得重建列表**。
 *   勾选处理器只改 `S.sel` 并局部同步按钮/全选框文案；一旦整体 innerHTML 重建，
 *   复选框会闪、滚动位置会跳，连续勾选体验直接崩掉（DEV_CODING_GUIDE §4.3 的同类坑）。
 */
'use strict';
(function (global) {
  // 清洗状态 → 展示（⚠️ 刻意不用 common.js 的 statusPill：
  // 它的映射表只覆盖业务单据状态 active/completed/closed/draft，
  // 传清洗状态进去会原样输出英文原文，等于没做。）
  const ST = {
    done:       { cls: "ok",   label: "已清洗" },
    pending:    { cls: "",     label: "排队中" },
    processing: { cls: "warn", label: "清洗中" },
    failed:     { cls: "bad",  label: "清洗失败" },
    skipped:    { cls: "warn", label: "未抽取" },
  };
  const OWNER = {
    library: "资料库",
    supply_shipment: "供货到货",
    purchase_arrival: "采购到货",
    supply_transfer: "供货移交",
    purchase_signoff: "采购签收",
    material: "物资库",
    // F5-05：对齐后端 archive_tags.SOURCE_LABEL_BY_OWNER（8 类）—— 此前缺这三类显示英文枚举
    asset: "资产交付佐证",
    commissioning_record: "调试记录",
    commissioning_guide: "调试指南",
  };
  // 「需要人工处理」的判据 —— ⚠️ 状态那一半与后端同口径，**降级那一半由后端算好**
  // （`items[].degraded`，真源 `app/ingest/notes.py::is_degraded` ——
  //  ⚠️ 2026-09-21 该判据已从 `routers/ingest.py` 上移到 `notes.py`，因为附件列表/
  //  详情抽屉也要用它，留在 router 会让 `routers/attachments.py` 反向依赖 router），
  // 前端**不复推**。
  // 2026-09-20（D27）修正：原先 `const PROBLEM = ["skipped","failed"]`，而**降级附件的
  // clean_status 仍是 done** ⇒ 「只看需处理」（默认视图）看不到它们、下方汇总条恒为 0，
  // 与本文件 `_degradeNoticeHtml` 自述的设计意图（"只看状态列永远发现不了"）直接冲突。
  // 现与后端 `_in_problem` 对齐 = 状态 ∈ {skipped,failed} **∪** 降级。
  const PROBLEM_STATUS = ["skipped", "failed"];
  function _isProblem(it) {
    return PROBLEM_STATUS.includes(it.clean_status) || !!it.degraded;
  }
  const POLL_MS = 3000;

  const S = {
    items: [], summary: {}, total: 0, chunks: 0, truncated: false,
    degraded: 0,             // 降级附件数（后端 `degraded_total`，**全可见范围**口径）
    worker: null,            // worker 存活快照（后端 `worker`）：答"排队中的文件为什么不动"
    filter: "problem",       // problem（默认，只看需处理）| all
    sel: new Set(),          // 选中附件 id
    busy: false,             // 提交中，防重复点击
    timer: null,
  };

  // 当前挂载的内容容器引用。⚠️ 用它判「是否还在本页」，**不要**用 `#ingest_rows` 是否存在：
  // 那个节点是 _renderShell() 才创建的，首次进入时必然不存在 ⇒ 会把首次加载也一起 return 掉，
  // 页面就永远停在「加载中…」（2026-09-18 实机踩到）。切页签时 library.js 会整体换掉
  // #lib_tab_body ⇒ 旧节点 isConnected 变 false，据此停手既准确又不会误伤首屏。
  let _body = null;

  // 2026-12-17：下一次 `refresh()` 重绘后是否回到列表顶部。
  //   · 首次进入 / 切筛选 ⇒ true（用户要看新筛选结果的开头）；
  //   · 轮询刷新（每 3s）/ 提交后刷新 ⇒ false，**保留滚动位置** ——
  //     `_renderShell` 会整体重写 body.innerHTML（`#ingest_rows` 滚动容器被重建 ⇒
  //     scrollTop 归零），不恢复的话用户查看长列表时每 3s 被弹回顶部（实机反馈）。
  let _resetScroll = true;
  // 上次渲染的数据签名（2026-12-17）：轮询拿到的数据**一字未变**时直接跳过重绘 ——
  // 既不会动滚动条，也不会重置悬停 title / 文本选区 / 焦点（否则每 3s 闪一次）。
  let _lastSig = null;

  function _pill(st) {
    const v = ST[st] || { cls: "", label: st };
    return `<span class="pill ${v.cls}">${global.esc(v.label)}</span>`;
  }

  function _ownerLabel(t) { return OWNER[t] || t; }

  /** 是否有"在跑"的任务 —— 决定要不要继续轮询（跑完就停，别空转）。 */
  function _hasActive() {
    return (S.summary.pending || 0) + (S.summary.processing || 0) > 0;
  }

  function _schedule() {
    if (S.timer) { clearTimeout(S.timer); S.timer = null; }
    if (!_hasActive()) return;
    S.timer = setTimeout(() => { S.timer = null; refresh(); }, POLL_MS);
  }

  /** 只读提示条（**不含任何操作控件**）：讲清「本页数字的边界」与「整库重洗去哪儿」。
   *
   * ⚠️ 按**可见范围**分两态，不能只写一句通用说明：本页数据源 `GET /ingest/files` 的口径是
   *    「当前用户逐条 ACL 可见」，能发起整库重洗的人（`settings:manage`，即能看到「清洗设置」
   *    页签的人）与看不到该页签的人，需要知道的**去向**完全不同 —— 对后者说"去清洗设置页点一下"
   *    是死路（那个页签对他根本不存在）。
   * ⚠️ 纯提示、不放按钮：入口操作一律留在各自页面，避免两处各有一套「全库重洗」控件
   *    （权限码虽是同一个，但两套 UI 必然随时间漂移）。
   */
  function _noticeHtml() {
    const canGlobal = global.hasPerm && global.hasPerm("settings:manage");
    const body = canGlobal
      ? `本页数字的上限 = <b>你能看到的文件</b>（管理员即全库）。要按换模型后的产物整库重算向量、`
        + `或换切分规则后整库重跑，请用<b>「清洗设置」页的「全量重清洗」</b>；`
        + `本页的「重新清洗所选」只处理你勾选的那几个文件。`
      : `本页数字的上限 = <b>你能看到的文件</b> —— 看不到的文件不计入上方任何数字。`
        + `整库级重洗（例如换了向量模型之后）由管理员在<b>「清洗设置」页</b>发起；`
        + `本页可对你勾选的文件重跑清洗。`;
    return `<div class="u-note">${body}</div>`;
  }

  // 降级汇总提示（T2 可观测性 2026-09-19；**口径 2026-09-20 D27 修正**）。
  // ⚠️ **为什么必须显著**：降级时该页**回落较弱方式**（如 VLM 转写失败 ⇒ 回落 OCR 原文），
  //    而清洗**照常成功**（clean_status 仍为 done）⇒ 只看状态列**永远发现不了**
  //    （实测一次 LM Studio 掉线 ⇒ 150 张里 17 张静默降级，任务全部报成功）。
  // ⚠️ **口径 = 后端 `degraded_total`（全可见范围）**，不再是 `S.items.filter(...)`：
  //    后者只算"当前列表里显示的条目"，而默认视图（problem）原本**不含**降级项（状态是 done）
  //    ⇒ 提示条**恒为 0**，等于这条可观测性从未生效（D27）。
  //    改用后端聚合值后，**不论当前筛选是什么都看得见**，且判据只有后端一处实现。
  // ⚠️ 文案：2026-09-20（D17）起 `clean_note` 已扩为**全链路**降级上报（OCR 超时、
  //    扫描件只 OCR 前 N 页、表格结构化失败、图生文失败…），**不止 VLM 转写** ⇒ 措辞已同步。
  function _degradeNoticeHtml() {
    const n = S.degraded | 0;
    if (!n) return "";
    return `<div class="u-fs12 u-cwarn u-mb12">
      ⚠️ 有 <b>${n}</b> 个文件清洗时发生了<b>降级</b>（如 OCR 超时、缩放预处理回退、
      VLM 转写失败、表格结构化失败）：系统已自动回落为较弱的方式，<b>内容仍可检索</b>，
      但质量可能偏低。⚠️ 它们的<b>状态列仍显示「已清洗」</b>（降级不改变状态），
      但已一并列入「只看需处理」；悬停行内黄色说明可看具体原因，
      确认原因已消除后勾选「重新清洗所选」即可重跑。
    </div>`;
  }

  /** 「**有活要干、却干不了**」的原因（2026-09-20 补；D1 演练暴露的可见性缺口）。
   *
   * 背景：worker 未运行、或依赖服务掉线被暂停时，任务会**永远停在 `pending`** ——
   * 而本页原本只显示「排队中」，与"正常忙碌"**长得一模一样** ⇒ 用户把它读成"卡死"。
   *
   * ⚠️ **只在确实有活时提示**（`pending + processing > 0`）：空闲时 worker 没在跑是**正常**的，
   *    提示它纯属噪声（与标题栏"空闲时死掉不提示"是同一取舍）。
   * ⚠️ 判据字段（`alive` / `state` / `detail`）与标题栏**同源**（后端 `worker_health()`），
   *    不在此另立一套；`S.worker` 为 `null`（快照读不到）⇒ **静默**，不要把"未知"渲染成"未运行"。
   * ⚠️ 措辞必须给出**"任务不会丢"**：否则用户会去重新提交，而任务其实一直在队列里。
   */
  function _workerNoticeHtml() {
    const busy = (S.summary.pending || 0) + (S.summary.processing || 0);
    if (!busy) return "";
    const w = S.worker || {};
    let msg = "";
    if (w.alive === false) {
      msg = `清洗服务未在运行 ⇒ 这 <b>${busy}</b> 个文件目前不会有人处理。`
        + `启动服务后会自动继续，<b>无需重新提交</b>。`;
    } else if (w.state === "blocked") {
      msg = `清洗已暂停 ⇒ 这 <b>${busy}</b> 个文件暂时不会被处理：`
        + `${global.esc(w.detail || "依赖服务不可用")}。`
        + `依赖恢复后会自动继续，<b>无需重新提交</b>。`;
    }
    if (!msg) return "";
    return `<div class="u-fs12 u-cwarn u-mb12">⚠️ ${msg}</div>`;
  }

  function _summaryHtml() {
    const d = S.summary;
    const bits = [
      ["done", d.done || 0], ["pending", d.pending || 0], ["processing", d.processing || 0],
      ["failed", d.failed || 0], ["skipped", d.skipped || 0],
    ];
    return `<div class="d-flex u-g8 u-aic u-fww u-mb8">
      <b>清洗状态</b>
      <span class="muted u-fs12">仅统计你能看到的文件</span>
      <span class="fx1"></span>
      <span class="muted u-fs12">可检索块 ${S.chunks}</span>
    </div>
    <div class="d-flex u-g8 u-aic u-fww u-mb12">
      ${bits.map(([k, n]) => `<span class="u-fs12">${_pill(k)} <b>${n}</b></span>`).join("")}
      ${S.degraded ? `<span class="u-fs12 u-cwarn" title="降级不改变清洗状态：这些文件的 clean_status 仍是「已清洗」，因此已经统计在上面的「已清洗」里 —— 本项是正交维度，不与状态计数相加。">⚠ 降级 <b>${S.degraded}</b></span>` : ""}
    </div>
    ${_degradeNoticeHtml()}
    ${_workerNoticeHtml()}
    <div class="muted u-fs12 u-lh17 u-bgf6 u-bn u-r8 u-p8x12 u-mb12">
      共 ${S.total} 个可见文件${S.truncated ? "（列表已截断，仅显示前若干条）" : ""}。
      清洗是后台异步进行的：点「重新清洗」只是把文件放回队列，稍后由后台完成；
      已清洗过的文件也可以重跑（会先删旧内容块再重建）。
    </div>
    ${_noticeHtml()}`;
  }

  function _actionsHtml() {
    const canWrite = global.hasPerm("library:write");
    // 选择类按钮在「无行可选」时一并禁用 —— 空列表下点全选/反选是无意义操作
    const canPick = canWrite && S.items.length > 0;
    const n = S.sel.size;
    const dis = canPick ? "" : "disabled";
    return `<div class="d-flex u-g8 u-aic u-fww u-mb8">
      <button class="${S.filter === "problem" ? "sm" : "ghost sm"}"
        data-act="IngestStatus.setFilter" data-args="[&quot;problem&quot;]">只看需处理</button>
      <button class="${S.filter === "all" ? "sm" : "ghost sm"}"
        data-act="IngestStatus.setFilter" data-args="[&quot;all&quot;]">全部文件</button>
      <span class="fx1"></span>
      <button class="ghost sm" data-act="IngestStatus.selectAll" data-args="[true]" ${dis}>全选</button>
      <button class="ghost sm" data-act="IngestStatus.selectAll" data-args="[false]" ${dis}>全不选</button>
      <button class="ghost sm" data-act="IngestStatus.invert" ${dis}>反选</button>
      <button class="ghost sm" data-act="IngestStatus.selectProblem" ${dis}>只选需处理</button>
      <button class="sm primary u-mla" id="ingest_batch_btn" data-act="IngestStatus.submit"
        ${(canWrite && n) ? "" : "disabled"}>重新清洗所选（${n}）</button>
    </div>
    ${canWrite ? "" : `<div class="muted u-fs12 u-mb8">你没有「重新清洗」权限（需要 library:write），下面的条目仅供查看。</div>`}`;
  }

  // 清洗明细的键 → 中文标签（D20a，2026-09-20）。
  // ⚠️ 后端键名**真源**：`headers_removed` / `dup_paragraphs` / `pii_<name>` 来自
  //    `clean.CleanResult.stats`；`raw_chars` / `chunks` 由 `pipeline._clean_detail_json` 补。
  //    PII 种类名真源 = `clean.PII_RULES` 的 `name`（id_card / bank_card / phone / tel / email）。
  const DETAIL_LABEL = {
    headers_removed: "去页眉",
    dup_paragraphs: "去重段落",
    pii_id_card: "脱敏身份证",
    pii_bank_card: "脱敏银行卡",
    pii_phone: "脱敏手机号",
    pii_tel: "脱敏固话",
    pii_email: "脱敏邮箱",
  };

  // 抽取**路径**事实（D20b，2026-09-21）—— `clean_detail.path` 子键。
  // ⚠️ 取值真源 = `app/ingest/trace.py`（`PATH_*` / `STATE_*` / `PATH_LABEL`）；
  //    这里是**前端镜像**（与 `common.js::CATE_LEVELS` 同类的约定）：后端改了取值/标签，
  //    这里必须同步，否则会出现「后端写了新路径、界面显示成原始英文」。
  const PATH_LABEL = {
    text: "文本层", pdf_text: "PDF 文本层", pdf_ocr: "扫描件 OCR",
    ocr: "图片 OCR", struct: "结构化解析",
  };
  const STATE_LABEL = { ok: "生效", miss: "未命中" };
  // 键 → 中文名；⚠️ 用**固定顺序**而不是 `Object.keys`：后者会把「来源」排到最后，
  // 每次扫列表都要读到行尾才知道这份文件是不是扫描件。
  const PATH_KEYS = [
    ["extract_path", "来源"], ["ocr_pages", "OCR 页数"], ["crosspage", "跨页拼接"],
    ["table_struct", "表格结构化"], ["transcribe", "VLM 转写"], ["vision", "图生文"],
  ];

  /** 路径事实 → 紧凑文本。⚠️ `off`（未启用 / 未触发）**刻意不渲染**：
   *  它是默认态、不提供信息，逐行显示会把明细区淹掉（"表格结构化未启用" 对每个非表格文件都成立）。
   *  ⇒ 只有 `ok`（真的做了）与 `miss`（启用了但这次没命中）才值得占位置。 */
  function _pathText(p) {
    if (!p || typeof p !== "object") return "";
    const bits = [];
    PATH_KEYS.forEach(([k, label]) => {
      const v = p[k];
      if (v == null || v === "") return;
      if (k === "extract_path") {
        if (PATH_LABEL[v]) bits.push(PATH_LABEL[v]);
        return;
      }
      if (k === "ocr_pages") {
        if (Number.isFinite(v) && v) bits.push(`${label} ${v}`);
        return;
      }
      // 跨页拼接（D7）：值是**自由文本**（"第 1-2 页"），不是 ok/miss 枚举 ⇒ 单独一支。
      // ⚠️ 少了这一支，它会被下面的 `STATE_LABEL` 兜底**静默丢掉**
      //    （后端写了事实、界面永远不显示 —— 实测踩到，由守卫 ⑫b 钉住）。
      if (k === "crosspage") {
        bits.push(`${label} ${v}`);
        return;
      }
      if (STATE_LABEL[v]) bits.push(`${label}${STATE_LABEL[v]}`);
    });
    return bits.join(" · ");
  }

  /** 清洗明细 → 一行紧凑文本（D20a：「这个文件到底怎么清洗的」）。
   *
   * ⚠️ 没有明细 ⇒ 返回 ""，**不要**编造「抽取 0 字」：未清洗 / 清洗失败时库里就是 NULL，
   *    「没有数据」与「数据是 0」必须可分 —— 否则用户会拿一个假数字去判断"要不要重洗"。
   * ⚠️ 计数为 0 的项**不显示**（`去页眉 0 处` 是纯噪音，且这一列本来就窄）。
   * ⚠️ 顺序固定（字数 → 块数 → 已知标签 → 未知键字典序），**不依赖后端 JSON 的键顺序**：
   *    对象键序在 JS 引擎/序列化路径间不保证稳定，依赖它会让同一份数据两次渲染不一致。
   * ⚠️ **未知键原样露出**（而非忽略）：后端将来新增统计项时界面自动显示，
   *    不会出现"后端加了、界面永远不显示"的静默缺口。
   */
  function _detailText(it) {
    const d = it.clean_detail;
    if (!d) return "";
    const bits = [];
    // 路径事实排**最前**（D20b）：回答"这个文件是怎么被读进来的"比"洗掉了几处页眉"更
    // 直接决定「要不要重洗」（例：扫描件 OCR ⇒ 质量天生受限，重洗也未必更好；
    // 表格结构化未命中 ⇒ 可能是参数没调对，重洗有意义）。列宽有限会被省略号截断，
    // 故把最要紧的放前面（完整文本仍由 title 承载）。
    const p = _pathText(d.path);
    if (p) bits.push(p);
    if (Number.isFinite(d.raw_chars)) bits.push(`抽取 ${d.raw_chars} 字`);
    if (Number.isFinite(d.chunks)) bits.push(`切 ${d.chunks} 块`);
    Object.keys(DETAIL_LABEL).forEach(k => {
      const n = d[k];
      if (Number.isFinite(n) && n) bits.push(`${DETAIL_LABEL[k]} ${n} 处`);
    });
    Object.keys(d).sort().forEach(k => {
      if (k === "raw_chars" || k === "chunks" || DETAIL_LABEL[k]) return;
      const n = d[k];
      if (Number.isFinite(n) && n) bits.push(`${k} ${n}`);
    });
    return bits.join(" · ");
  }

  /** 表头（2026-09-21 新增）。
   *
   * ⚠️ 为什么必须加：原先无表头 ⇒ 列表里的「资料库 / 已清洗 / 6 块 / 抽取 347 字 · 切 6 块」
   *    用户**不知道各列是什么**（用户实测截图反馈「界面太丑」的直接原因之一）。
   *
   * ⚠️ 列名**刻意不含**「降级」二字，也不出现「数字 + 字/块」的形态 ——
   *    验证脚本 ③⑦ 拿**整页文本**做反向断言（`scripts/verify_ingest_status.js`），
   *    表头文字会一并被匹配到，写错就会假红。
   * ⚠️ 列宽/列序的真源在 `index.css` 的 `.ing-c-*`，本函数只出结构 —— **两处必须同名同序**。
   */
  function _headHtml() {
    return `<div class="ing-head">
      <span class="ing-c-ck"></span>
      <span class="ing-c-name">文件名</span>
      <span class="ing-c-owner">来源</span>
      <span class="ing-c-status">状态</span>
      <span class="ing-c-chunks">内容块</span>
      <span class="ing-c-detail">清洗过程</span>
    </div>`;
  }

  function _rowHtml(it) {
    const canWrite = global.hasPerm("library:write");
    const checked = S.sel.has(it.id) ? "checked" : "";
    // ⚠️ 两列语义不同、**互斥展示**（T2 可观测性，2026-09-19）：
    //    · `clean_error` = 清洗**失败**原因 ⇒ 红字（`.ing-c-detail.bad`）；
    //    · `clean_note`  = 清洗**成功但发生了降级**（如 OCR 超时 / VLM 转写失败 ⇒ 回落较弱方式）
    //      ⇒ **警告色**（`.warn`）+ ⚠️ 前缀 —— "任务成功"与"内容降级"必须一眼可分，
    //      因为降级**不改变 `clean_status`**（仍是 done），只看状态列永远发现不了。
    //    两者都进 `title` 承载全文（列宽有限，正文会被截断）。
    //    ⚠️ 「是不是降级」一律读后端的 `it.degraded`，**不在前端用 `!!it.clean_note` 复推**
    //    （D27：判据只许一处实现，否则两端口径必然漂移）。
    const _detail = it.clean_error || it.clean_note || "";
    const _degraded = !it.clean_error && !!it.degraded;
    const _detailPre = _degraded ? "⚠️ " : "";
    // 清洗明细（D20a）：**没有异常时**直接显示 —— 这正是"这个文件到底怎么清洗的"；
    // 有异常时让位给原因（异常更要紧），但仍**合并进 title** ⇒ 两件事都查得到。
    const _dline = _detailText(it);
    const _tail = _detail || _dline;
    const _title = [_detail, _dline].filter(Boolean).join(" ｜ ");
    const err = _title ? ` title="${global.esc(_title)}"` : "";
    const noChunk = it.clean_status !== "done" && !it.chunks
      ? ` <span class="muted">搜不到</span>` : "";
    const dcls = it.clean_error ? "bad" : (_degraded ? "warn" : "");
    // ⚠️ **交互契约（勿改）：点文件名也要能勾选。**
    //    2026-09-18 的教训是「文件名必须放在 `.libtag-pick` 内部」——那时行是
    //    「名字区 flex:1 + 其余列贴右」，名字若在容器外会被弹性占位顶到右缘（实测相隔 532px）。
    //    2026-09-21 改成**真正的多列布局**（名字独占一列、不再整块可点）后，
    //    用 `<label for>` 把名字列关联到左侧复选框来保住这条契约 ⇒ `id` 必须唯一（带附件 id）。
    //    ⚠️ 也不要把复选框挪进名字列 —— 那会让它跑到行中间。
    return `<div class="ing-row">
      <span class="ing-c-ck"><input type="checkbox" class="libtag-ck u-wauto" id="ing_ck_${it.id}"
        data-att="${it.id}" ${checked}
        ${canWrite ? "" : "disabled"}
        data-act="IngestStatus.toggle" data-ev="change" data-args="${escA(JSON.stringify([(it.id), '$checked']))}"></span>
      <label class="ing-c-name" for="ing_ck_${it.id}"
        title="${global.esc(it.original_name || "")}">${global.esc(it.original_name || "（无文件名）")}</label>
      <span class="ing-c-owner">${global.esc(_ownerLabel(it.owner_type))}</span>
      <span class="ing-c-status">${_pill(it.clean_status)}</span>
      <span class="ing-c-chunks">${it.chunks} 块${noChunk}</span>
      <span class="ing-c-detail ${dcls}"${err}>${_detailPre}${global.esc(_tail)}</span>
    </div>`;
  }

  function _rowsHtml() {
    if (!S.items.length) {
      return `<div class="ing-empty">${S.filter === "problem"
        ? "没有需要处理的文件 —— 清洗状态都正常。"
        : "没有可见的文件。"}</div>`;
    }
    return S.items.map(_rowHtml).join("");
  }

  /** 局部同步按钮与全选框（**不重建列表** —— 见文件头注释）。 */
  function _syncActions() {
    const btn = global.$("#ingest_batch_btn");
    if (btn) {
      btn.textContent = `重新清洗所选（${S.sel.size}）`;
      btn.disabled = !global.hasPerm("library:write") || !S.sel.size;
    }
  }

  function _renderShell(body, keepTop) {
    // ⚠️ `id="ingest_rows"` 由外层容器持有（`_syncChecks()` 靠它查复选框）——
    //    2026-09-21 起它同时是**表格外框**（`.ing-wrap`，带边框圆角 + 斑马纹作用域）。
    body.innerHTML = _summaryHtml() + _actionsHtml()
      + `<div class="ing-wrap" id="ingest_rows">${_headHtml()}${_rowsHtml()}</div>`;
    // 2026-12-17：把刷新前的滚动位置写回新容器（仅同筛选刷新；`keepTop=0` 即从顶部开始）。
    const wrap = body.querySelector ? body.querySelector("#ingest_rows") : null;
    if (wrap && keepTop > 0) wrap.scrollTop = keepTop;
    _syncActions();
  }

  // 并发去重：同一时刻只允许一个刷新在飞（setFilter 连点 / 轮询撞车）
  let _refreshing = false;
  let _refreshPending = false;   // 在飞期间被挡下的刷新（F5-06：结束后补跑，不再丢调用）
  let _refreshSeq = 0;           // 单调序号：旧响应晚到不得覆盖新筛选结果

  async function refresh() {
    // ⚠️ **不要在这里判 `S.busy`**（2026-09-18 实机 bug 的根因）：`submit()` 会先置
    //    `S.busy = true` 再调 `refresh()`，而 `S.busy` 的语义是「提交中，防重复点击」——
    //    拿它当刷新守卫会让**提交后的那次刷新被自己挡掉**，于是列表不重渲染、
    //    勾选残留在 DOM 上，而 `S.sel` 已清空 ⇒ 按钮显示（0）且禁用（用户报障形态）。
    if (_refreshing) { _refreshPending = true; return; }
    const body = _body;
    // 已离页（节点被 library.js 换掉 ⇒ 脱离文档）则停手，避免往废弃节点写内容
    if (!body || !body.isConnected) return;
    _refreshing = true;
    const my = ++_refreshSeq;
    const filter = S.filter;
    try {
      const d = await global.api(`/ingest/files?status=${filter}`);
      // F5-06：已被更新请求/新筛选/新挂载取代 ⇒ 丢弃旧响应
      if (my !== _refreshSeq || filter !== S.filter) return;
      if (_body !== body || !body.isConnected) return;
      S.items = d.items || [];
      S.summary = d.summary || {};
      S.total = d.total_visible || 0;
      S.chunks = d.chunks_total || 0;
      // 计数缺失按 0 显示（不出现 undefined）；worker 快照为 null 时提示条静默，
      // ⚠️ 「读不到」与「确实没跑」是两回事 ⇒ 只有后端明确回 running=false 才告警。
      S.degraded = d.degraded_total || 0;
      S.worker = d.worker || null;
      S.truncated = !!d.truncated;
      // 只保留仍在本页的选中项（筛选切换后旧勾选不该"隐身生效"）
      const ids = new Set(S.items.map(x => x.id));
      Array.from(S.sel).forEach(id => { if (!ids.has(id)) S.sel.delete(id); });
      // 2026-12-17：轮询数据未变 ⇒ 不重绘（滚动条/悬停/选区/焦点都保持原样）；
      // 数据变了才重绘，并把刷新前的滚动位置写回新容器（切筛选时 _resetScroll=true ⇒ 回顶部）。
      const sig = JSON.stringify([
        S.filter, S.summary, S.degraded, S.worker, S.chunks, S.total, S.truncated, S.items,
      ]);
      const hasWrap = !!(body.querySelector && body.querySelector("#ingest_rows"));
      if (!_resetScroll && hasWrap && sig === _lastSig) {
        _schedule();
        return;
      }
      _lastSig = sig;
      const prevWrap = body.querySelector ? body.querySelector("#ingest_rows") : null;
      const keepTop = (!_resetScroll && prevWrap) ? (prevWrap.scrollTop || 0) : 0;
      _resetScroll = false;
      _renderShell(body, keepTop);
      _schedule();
    } catch (e) {
      if (my === _refreshSeq && body.isConnected) {
        body.innerHTML = `<div class="muted u-p20">清洗状态加载失败：${global.esc(e && e.message || e)}</div>`;
      }
    } finally {
      _refreshing = false;
      if (_refreshPending) { _refreshPending = false; refresh(); }   // F5-06：补跑被合并的刷新
    }
  }

  /** 页签入口：由 library.js::renderLibrary 的 'clean' 分支调用。 */
  async function render(body) {
    if (!body) return;
    _body = body;
    _resetScroll = true;   // 首次进入从顶部开始
    _lastSig = null;       // 新挂载必须重绘（即使数据与上次相同）
    body.innerHTML = `<div class="muted u-p20">加载中…</div>`;
    await refresh();
  }

  // ---------------------------------------------------------------- 交互入口
  // ⚠️ 全部为**同步**函数（inline 事件里只允许单一调用）；需要网络的只有 submit()。

  function setFilter(f) {
    if (S.filter === f) return;
    S.filter = f;
    S.sel.clear();
    _resetScroll = true;   // 切筛选 ⇒ 回到顶部（与"同筛选刷新保留滚动位置"相对）
    refresh();
  }

  function toggle(id, checked) {
    if (checked) S.sel.add(id); else S.sel.delete(id);
    _syncActions();
  }

  function selectAll(checked) {
    if (checked) S.items.forEach(it => S.sel.add(it.id));
    else S.sel.clear();
    _syncChecks();
  }

  function invert() {
    const next = new Set();
    S.items.forEach(it => { if (!S.sel.has(it.id)) next.add(it.id); });
    S.sel = next;
    _syncChecks();
  }

  function selectProblem() {
    S.sel = new Set(S.items.filter(_isProblem).map(it => it.id));
    _syncChecks();
  }

  /** 同步复选框 DOM（只改 .checked，不动结构）。 */
  function _syncChecks() {
    const box = global.$("#ingest_rows");
    if (box) {
      box.querySelectorAll("input[data-att]").forEach(el => {
        const id = Number(el.getAttribute("data-att"));
        el.checked = S.sel.has(id);
      });
    }
    _syncActions();
  }

  async function submit() {
    if (S.busy) return;
    const ids = Array.from(S.sel);
    if (!ids.length) return;
    const doneCount = S.items.filter(it => S.sel.has(it.id) && it.clean_status === "done").length;
    // ⚠️ confirmDialog 内部是 `${esc(msg)}` + 无 white-space 规则 ⇒ 换行与 markdown 都会失真，
    // 只用单段纯文本（2026-09-18 实机看到 `**` 被原样显示后才改的）。
    const extra = doneCount
      ? `其中 ${doneCount} 个已清洗过：会先删除其现有内容块再重建，重跑期间该文件暂时搜不到。`
      : "";
    const ok = await global.confirmDialog(`确定重新清洗选中的 ${ids.length} 个文件？${extra}`);
    if (!ok) return;

    S.busy = true;
    _syncActions();
    try {
      const r = await global.api("/attachments/reclean-batch", {
        method: "POST",
        body: JSON.stringify({ ids }),
      });
      const parts = [];
      if (r.ok && r.ok.length) parts.push(`已入队 ${r.ok.length}`);
      if (r.already_active && r.already_active.length) parts.push(`已在队列 ${r.already_active.length}`);
      if (r.forbidden && r.forbidden.length) parts.push(`无权限 ${r.forbidden.length}`);
      if (r.not_found && r.not_found.length) parts.push(`不存在 ${r.not_found.length}`);
      global.toast("重新清洗：" + (parts.join(" · ") || "无变化"), !!(r.ok && r.ok.length));
      // ⚠️ 顺序与写法都是刻意的（2026-09-18 修 bug）：
      //   ① `S.sel.clear()` 只改内部状态，**不会动 DOM** ⇒ 必须紧接着 `_syncChecks()`
      //      把复选框同步掉，否则出现"勾选还在、按钮却显示（0）"的自相矛盾态（用户报障）；
      //   ② `_syncChecks()` 必须**先于** `refresh()`：这样即使刷新失败（网络/接口异常），
      //      勾选也已经被清干净 —— 不让 UI 正确性依赖一次成功的网络往返。
      S.sel.clear();
      _syncChecks();
      await refresh();
    } catch (e) {
      global.toast("重新清洗失败：" + (e && e.message || e));
    } finally {
      S.busy = false;
      _syncActions();
    }
  }

  /** 登出 / 切视图时清状态（含停轮询）—— 由 auth.js 的登出路径调用。 */
  function reset() {
    if (S.timer) { clearTimeout(S.timer); S.timer = null; }
    S.items = []; S.summary = {}; S.total = 0; S.chunks = 0; S.degraded = 0;
    S.worker = null;
    S.sel = new Set(); S.filter = "problem"; S.busy = false;
    _body = null;
    _resetScroll = true;
    _lastSig = null;
    _refreshing = false;
  }

  global.IngestStatus = {
    render, reset, refresh,
    setFilter, toggle, selectAll, invert, selectProblem, submit,
  };
})(window);
