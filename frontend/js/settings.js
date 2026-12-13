/* settings.js —— 清洗设置：embedding（向量化）+ 图生文（step 8）
 *
 * ⚠️ **本页挂在「资料库」页签**（`#lib_tab_rag`，`Library.setTab('rag')`）—— 清洗/向量化/图生文
 * 属资料库域，**不是**合同管理的「系统设置」。历史：原先误挂在合同管理 tab 行，已迁出。
 *
 * 承载「使用者自行切换 AI 服务」的界面（本机 LM Studio ↔ 群晖 TEI ↔ 云端），
 * 无需改 compose 并重启容器 —— 保存后 worker 下一轮即用新配置。
 *
 * 配置**优先级**（界面逐字段标注来源，避免「改了不生效」的困惑）：
 *     DB（本页保存在 app_settings 表） > 环境变量 > 内置默认
 * ⚠️ **清空某字段 = 清除它的 DB 覆盖**（回落环境变量/默认），不是「设为空值」。
 *
 * 实现约定（与项目既有页面一致）：**渲染到调用方传入的容器**（资料库给的是 `#lib_tab_body`）、
 * 用全局 `api/$/escA/esc/toast`、沿用 `<div class="grid cols-2"><div><label>…</label><input>…</div>` 的表单结构。
 */
(function (global) {
  'use strict';

  /**
   * **配置组真源**：两组（embedding / 图生文）共用同一套渲染、收集、来源标注实现。
   *
   * ⚠️ 这是本模块最重要的一条复用约定 —— 新增配置项**只需在对应组的 `fields` 加一行**。
   * 若改成「渲染写一处、收集写一处、来源标写一处」，三份清单必然随时间漂移
   * （某天加了字段却忘了收集 ⇒ 界面上改了保存无效，且极难发现）。
   *
   * ⚠️ **两组必须有各自的 `prefix`**：两组的字段名高度重合（`model` / `api_key` /
   * `timeout_seconds` / `api_base` / `enabled`），若共用前缀，DOM id 会互相覆盖 ——
   * 表现为「改 A 组却写进了 B 组」，且页面上看不出异常。
   *
   * `ph` 可为函数（用于依赖其它配置值的动态占位符，如 api_key 的掩码提示）；
   * `type` 取 `password` / `select` / `checkbox`（省略即普通文本框）；
   * `hint` 是字段下方的补充说明（可省略）。
   */
  const EMBEDDING = {
    id: "embedding",
    order: 10,          // 卡片顺序（D28/P1-b：唯一真源=后端注册表，见 params.py）
    prefix: "emb",
    path: "/settings/embedding",
    hasTest: true,
    title: "embedding 服务",
    subtitle: "向量化（内容语义检索）所用的模型服务",
    note: `配置优先级：<b>界面配置</b> &gt; 环境变量 &gt; 内置默认；每个字段右侧标注当前<b>生效来源</b>。<br>
        <b>清空</b>某字段并保存 = <b>清除它的界面配置</b>（回落到环境变量或内置默认），并非「设为空值」。<br>
        ⚠️ 更换模型会使<b>已入库的向量失效</b>（不同模型的向量空间不可比），需全量重算后才能正常检索。`,
    fields: [
      {
        key: "api_base",
        label: "服务地址（OpenAI 兼容 /v1）",
        ph: "http://127.0.0.1:18080/v1",
        hint: "群晖部署可填 TEI 地址，如 http://<群晖IP>:18080/v1",
      },
      {
        key: "model",
        label: "模型 ID",
        ph: "text-embedding-bge-m3",
        hint: "⚠️ LM Studio 用 text-embedding-bge-m3；TEI 用 HF 名 BAAI/bge-m3",
      },
      {
        key: "api_key",
        label: "API Key（可留空）",
        type: "password",
        ph: (cfg) => (cfg.has_api_key ? "已设置（留空则不修改）" : "未设置（本地服务通常无需）"),
      },
      {
        key: "timeout_seconds",
        label: "超时（秒）",
        ph: "30",
        cls: "u-w92",
        hint: "首次调用含模型加载（约 3 秒），不宜过小",
      },
      {
        key: "batch_size",
        label: "批量条数",
        ph: "32",
        cls: "u-w92",
        hint: "越大吞吐越高（实测 32 条约 12ms/条）",
      },
      {
        key: "enabled",
        label: "启用向量化",
        type: "checkbox",
        ckLabel: "上传后自动排队向量化",
        // ⚠️ 本地声明的组拿不到注册表下发的 `default` ⇒ 手写一份，供「默认：X」提示用。
        //    真源 = `app/ingest/embed.py::resolve_config` 里 `pick(...)` 的**第 4 个实参**（"1"）。
        default: true,
      },
    ],
  };


  /** 本文件**只声明尚未搬进注册表的组**（渲染顺序由各组的 `order` 决定，见 `params.py`）。
   *  ⚠️ 阅读顺序（LAYOUT）排在 RERANK **之前**：两者都服务于「检索质量」，
   *  但 layout 作用在**抽取阶段**（更上游，改了要重洗），rerank 作用在**检索瞬间**（改了立即生效）。
   */
  const LAYOUT = {
    id: "layout",
    order: 30,          // 卡片顺序（D28/P1-b：唯一真源=后端注册表，见 params.py）
    prefix: "lay",
    path: "/settings/layout",
    hasTest: false,   // 纯本地几何算法：没有服务可连、没有凭据可测 ⇒ 无「测试连接」按钮
    title: "OCR 阅读顺序",
    subtitle: "把多栏文档（论文 / 说明书 / 报纸）被逐行交替的 OCR 顺序还原成「按栏读」",
    note: `配置优先级同 embedding（<b>界面配置</b> &gt; 环境变量 &gt; 内置默认）。<br>
        ⚠️ <b>默认开启</b>（与检索重排刻意相反）：它是<b>纯本地几何换算</b> —— 不联网、不发送任何数据，
        也<b>不增加算力</b>（只对已识别出的行做一次下标置换，不重跑 OCR）。<br>
        ⚠️ <b>只影响走 OCR 的文件</b>（图片 / 无文本层的扫描件 PDF）。有文本层的 PDF 与 Office 文档，
        行序由文件自身决定，与本配置<b>无关</b>。<br>
        ⚠️ 阅读顺序在<b>抽取阶段</b>就固化进文本 ⇒ <b>存量附件不会自动变</b>，
        需<b>重跑清洗</b>才会用上新策略。<br>
        ⚠️ 实测（OmniDocBench demo 18 页）：多栏页「段落被打断」15.8% → <b>6.5%</b>、
        「顺序错乱」14.9% → <b>6.7%</b>，完整连续率 21.6% → <b>34.5%</b>；
        <b>单栏页与全部 18 页零变差</b>。样本量有限，遇到<b>反例版面</b>可切到
        <code>xonly</code> 或 <code>none</code>（改完仍需重洗）。<br>
        <b>推荐组合</b>
        <table class="u-note-tbl">
          <tr><th>设置</th><th>建议</th><th>说明</th></tr>
          <tr><td>启用阅读顺序重排</td><td>开（默认）</td>
              <td>多栏页把被逐行交替的段落还原；单栏页零变化</td></tr>
          <tr><td>切分策略</td><td><code>xy</code>（默认）</td>
              <td>遇到反例版面（如三栏报纸）再切 <code>xonly</code> 或 <code>none</code></td></tr>
          <tr><td>版面区域检测</td><td><b>开</b>（默认，按页自动）</td>
              <td>检测到<b>没有表格区</b>的页自动跳过（纯文本页行为不变）；含表页才按区域路由，
                  混合页正文不再被整页替换。每页多约 0.11 秒。
                  实测混合页占比：合同 1/18、年鉴类 57/78</td></tr>
        </table>`,
    fields: [
      {
        key: "strategy",
        label: "切分策略",
        type: "select",
        cls: "u-w200",
        options: [
          { value: "xy", label: "纵横交替（默认）" },
          { value: "xonly", label: "只按栏切分（保守）" },
          { value: "none", label: "不重排（= 接入前行为）" },
        ],
        hint: "xy = 先纵切再横切、某轴切不动即换轴；单栏页两种策略都不会改动行序",
      },
      {
        key: "x_gap_ratio",
        label: "栏缝阈值（占页宽）",
        ph: "0.010",
        cls: "u-w92",
        hint: "相邻框的水平间隔超过它才算「栏缝」（允许 0.002–0.05）；调大更容易判为多栏",
      },
      {
        key: "y_gap_ratio",
        label: "段间阈值（占页高）",
        ph: "0.008",
        cls: "u-w92",
        hint: "同上，用于纵向切分（允许 0.002–0.05）；调大可能把单栏页切碎，非必要勿动",
      },
      {
        key: "enabled",
        label: "启用阅读顺序重排",
        type: "checkbox",
        ckLabel: "抽取时按版面几何还原多栏文档的阅读顺序",
        // 真源 = `app/ingest/layout.py::resolve_config`（`pick(..., "1")`，**默认开**）
        default: true,
      },
      {
        key: "regions",
        label: "版面区域检测",
        type: "checkbox",
        ckLabel: "对表格/图区做版面检测（混合页正文不再被整页替换；每页多约 0.11 秒）",
        // 真源 = `app/ingest/layout.py::resolve_config`（`pick(..., "1")`，**默认开**）
        // ⚠️ 按页自动：**没有表格区的页等同未检测**（不路由、不进候选 A），纯文本页行为不变
        default: true,
      },
    ],
  };



  const RERANK = {
    id: "rerank",
    order: 60,          // 卡片顺序（D28/P1-b：唯一真源=后端注册表，见 params.py）
    prefix: "rrc",
    path: "/settings/rerank",
    hasTest: true,
    title: "检索重排（rerank）",
    subtitle: "对向量召回的候选按语义相关性重新排序，让 Agent 拿到更靠前的正确段落",
    note: `配置优先级同 embedding（<b>界面配置</b> &gt; 环境变量 &gt; 内置默认）。<br>
        ⚠️ <b>默认关闭</b>。开启后，每次<b>块级检索</b>都会把<b>查询语句 + 候选段落</b>发送到所配服务
        （段落取自清洗块，<b>已做 PII 脱敏</b>，不是原文快照）。<br>
        ⚠️ 调用很便宜（本机 8B 实测 ≈0.5 秒／次），但结果是<b>生成式</b>的。本项目已加两道护栏：
<b>输出完整率检查</b>（没排完即<b>判废</b>，退回原顺序）与 <b>token 硬上限</b>（防重复循环）。<br>
        ⚠️ 任何失败都<b>不阻断检索</b>：退回向量原顺序，并在结果里标注 <code>rerank="none"</code> 与原因。<br>
        ⚠️ 重排<b>不改动向量库</b>，启用 / 停用都不需要重洗。<br>
        ⚠️ 与清洗类各项不同：本项内容在<b>每次检索</b>时发送；其地址已列在本页顶部
        「数据是否离开本机」（候选为已脱敏的清洗块，仍计入「是否离开本机」）。`,
    fields: [
      {
        key: "api_base",
        label: "服务地址（OpenAI 兼容 /v1）",
        ph: "http://127.0.0.1:18080/v1",
        hint: "与本机 embedding 共用同一个 LM Studio 端口",
      },
      {
        key: "model",
        label: "模型 ID",
        ph: "qwen3-vl-8b-instruct",
        hint: "⚠️ 本机 LM Studio 没有 /v1/rerank 端点（会返回「假 200」），故复用已加载的模型做 listwise 重排",
      },
      {
        key: "api_key",
        label: "API Key（可留空）",
        type: "password",
        ph: (cfg) => (cfg.has_api_key ? "已设置（留空则不修改）" : "未设置（本地服务通常无需）"),
      },
      {
        key: "timeout_seconds",
        label: "超时（秒）",
        ph: "120",
        cls: "u-w92",
        hint: "与图生文一致取 120：客户端先掐断会让 LM Studio 中止引擎，下次还得重新加载",
      },
      {
        key: "max_tokens",
        label: "输出上限（token）",
        ph: "200",
        cls: "u-w92",
        hint: "只需输出候选编号 ⇒ 很小即可；这是防「生成式重复循环」的硬护栏，勿调大",
      },
      {
        key: "top_n",
        label: "重排候选数",
        ph: "10",
        cls: "u-w92",
        hint: "每次最多送几条候选进模型（上限 50）。调大能提高「正确段被召回」的概率，线性增加耗时",
      },
      {
        key: "max_chars",
        label: "单候选字符上限",
        ph: "400",
        cls: "u-w92",
        hint: "每条候选送进提示词的截断长度（上限 1200），防上下文爆炸",
      },
      {
        key: "enabled",
        label: "启用检索重排",
        type: "checkbox",
        ckLabel: "块级检索时按语义相关性重排候选（候选段落会发送到上面的服务）",
        // 真源 = `app/ingest/rerank.py::resolve_config`（`pick(..., "0")`，**默认关**）
        // ⚠️ 当前 DB 里存的是 '1' ⇒ 界面会显示「默认：关」，正是「被界面配置打开」的如实提示。
        default: false,
      },
    ],
  };

  // ⚠️ **本地声明的组**（字段清单仍在本文件）。**注册表驱动的组**（如 `transcribe`）
  //    由后端 `app/ingest/params.py` 声明、经 `GET /settings/schema` 下发，在
  //    `_syncGroupsFromSchema()` 里**原地并入本数组**（同 id 覆盖本地声明）。
  //    ⇒ 加参数只改注册表一处；**不得**在本文件再手工列一份注册表组的字段（必然漂移）。
  const GROUPS = [EMBEDDING, LAYOUT, RERANK];

  // ---- 注册表驱动的配置组（**D28 / P1-b**，2026-09-22）--------------------------
  //: 注册表类型 → 本文件渲染器认的类型（`text`/`int`/`float` ⇒ 普通文本框，故不列）
  const _REG_TYPE = { password: "password", select: "select", bool: "checkbox" };
  /** `**粗` → `<b>粗</b>`：注册表的说明按 Markdown 习惯写，这里统一转 HTML。
   *  ⚠️ `_fieldHtml` 里 hint 是**原样插入**（不 `esc`）⇒ 转换后能当 HTML 用。
   *  ⚠️ R-0354（2026-12-11）：`_mdBold` 只能用在**不转义**的插入位；
   *     走 `esc()` 的位置必须用 `_mdText`（**先 esc 再转粗体**），否则会把 `<b>` 本身转义成字面文本。
   *     顺序反过来会把用户数据里的 `<` 当标签解析（XSS）——与 common.js 的 `_cfMsg` 同一条纪律。 */
  const _mdBold = (s) => String(s == null ? "" : s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
  const _mdText = (s) => _mdBold(esc(s == null ? "" : String(s)));
  let _schemaLoaded = false;
  let _schemaErr = null;

  /** 注册表字段 → 本文件既有的字段描述符
   *  （渲染器只认 `{key,label,type,ckLabel,options,ph,cls,hint}`）。 */
  function _fieldFromSchema(f) {
    const out = {
      key: f.key,
      label: f.label,
      type: _REG_TYPE[f.type] || "",
      ph: f.ph || "",
      cls: f.cls || "",
      hint: _mdBold(f.hint),
    };
    // ⚠️ `api_key` 的占位符是**动态**的（要读 `cfg.has_api_key` 才能说"已设置/未设置"）
    //    ⇒ 注册表**装不下函数字面量**，由前端按 key 补 —— 与 `_fieldHtml` 里对 `api_key`
    //    的既有特判同源（那里也在按 key 分支：取空值、加"清除已存 Key"勾选）。
    if (!out.ph && f.key === "api_key") {
      out.ph = (cfg) => (cfg.has_api_key ? "已设置（留空则不修改）" : "未设置（本地服务通常无需）");
    }
    if (f.ck_label) out.ckLabel = f.ck_label;
    if (f.options && f.options.length) out.options = f.options;
    // ⚠️ `default` 必须**接住**：后端注册表一直在下发（`params.ui_fields` 的 `"default"`），
    //    此前漏接 ⇒ 用户看不到「当前值 vs 内置默认」的差异，把「界面配置把默认开的项关掉」
    //    读成「默认就是关」，或反过来以为 UI 没生效（2026-10-25 用户报
    //    「提示说默认开启、复选框却没勾」正是此因）。`_fieldHtml` 用它出「默认：X」提示。
    if (f.default !== undefined) out.default = f.default;
    // 风险等级（`low/mid/high`）：注册表**一直在下发**，此前前端零消费 ⇒ `high` 的项
    // 在界面上和 `low` 长得一模一样（注释说"供界面分级提示；high 的项调错代价大"）。
    // 2026-10-25 接住并在 label 旁出标记，只标 `high`（`mid/low` 不标，避免满屏徽标）。
    if (f.risk) out.risk = f.risk;
    // 「可填范围 / 建议值」由注册表**机械**补出 —— 免得每个 hint 手抄一遍范围（抄必漂移）
    if (f.min !== undefined && f.min !== null && f.max !== undefined && f.max !== null) {
      out.hint += ` <b>可填 ${f.min}–${f.max}</b>`;
      // 同时**保留数值边界**供 `_collect` 保存前钳制（只钳值、**不碰 DOM**）——
      // ⚠️ 刻意不往 `<input>` 上加 `type="number"` / `min` / `max`：会引入 spinner、
      //    改变窄输入框（u-w92 等）的宽度 ⇒ 界面跳变/不对称（2026-10-25 用户明确要求）。
      out.min = f.min;
      out.max = f.max;
    }
    if (f.recommended !== undefined && f.recommended !== null) {
      out.hint += `（建议 ${f.recommended}）`;
    }
    return out;
  }

  /** 拉 `/settings/schema`，把注册表里的组**原地并入** `GROUPS`（同 id 覆盖本地声明）。
   *  ⚠️ 失败**不吞**：置 `_schemaErr`，由渲染方出**可见的错误卡片** ——
   *  静默少一张卡会让人以为"该功能没了"，而不是"元数据没拉回来"。 */
  async function _syncGroupsFromSchema() {
    if (_schemaLoaded) return;
    _schemaLoaded = true;
    let list = [];
    try {
      const r = await api("/settings/schema");
      list = (r || {}).groups || [];
    } catch (e) {
      _schemaErr = e;
      return;
    }
    for (const sg of list) {
      const g = {
        id: sg.id, prefix: sg.prefix, path: sg.path, hasTest: !!sg.has_test,
        title: sg.title, subtitle: sg.subtitle, note: sg.note || "",
        order: sg.order === undefined ? 100 : sg.order,
        fields: (sg.fields || []).map(_fieldFromSchema),
      };
      const i = GROUPS.findIndex((x) => x.id === sg.id);
      if (i >= 0) GROUPS.splice(i, 1, g);   // 原地替换 —— 保住对外导出的**同一个数组引用**
      else GROUPS.push(g);
    }
    // ⚠️ **必须按 `order` 排序**（P1-b 首版把注册表组 `push` 到末尾 ⇒ 「VLM 文档转写」
    //    卡片从第 4 位跑到了最后，属**无人察觉的 UI 回归**）。`order` 的真源在后端注册表；
    //    本地组的 `order` 是迁移期的临时脚手架（P3/P4 搬完后即可删）。
    GROUPS.sort((a, b) => (a.order || 100) - (b.order || 100));
  }

  const _SRC_LABEL = { db: "界面配置", env: "环境变量", default: "内置默认" };
  const _SRC_CLASS = { db: "pill ok", env: "pill warn", default: "pill" };

  const _cfg = {};      // 各组配置缓存：path → cfg
  let _host = null;     // 最近一次渲染的容器 —— 保存后重渲染必须用同一个（否则会渲染到别处/丢空白）
  //: 最近一次 `_collect` 因超出 `min/max` 被**就地钳制**的字段（供 `saveCfg` 如实告知）。
  //: ⚠️ 只钳「将提交的值」，不改输入框 —— 见 `_collect` 里的注释。
  let _clamped = [];

  // ---- 板块标签（2026-09-25，用户要求把纵向堆叠的卡片改成标签页）------------------
  //  `_activeTab` / `_tabKeys` 用**组前缀**作键（`emb` / `vis` / …），重清洗块用 `RC_TAB`。
  //  ⚠️ 用前缀而非 `order` 或位置下标：`GROUPS` 会随 `/settings/schema` 变化（组可能增删、
  //      `order` 可能被后端改），而下标一旦错位就会"切 A 显示 B"且看不出异常。
  let _activeTab = null;      // 当前板块键；不在 `_tabKeys` 里时由渲染回落第一个
  let _tabKeys = [];          // 本次渲染的板块键（顺序同标签栏），供切显隐时遍历
  //: 板块键 → **标题**（含「全量重清洗」块）。提示条那行结论要按板块点名，而标题只在
  //  渲染时才能算出来（重清洗块的标题不来自 `GROUPS`）⇒ 存一份，避免在这里硬编码字符串。
  let _tabTitles = {};
  //: 最近一次 `/settings/data-egress` 的响应；`null` = 拿不到（⇒ 提示条不渲染，见 `_egressHtml`）。
  let _egressData = null;

  const _group = (gid) => GROUPS.find((g) => g.id === gid);
  /** 按**组前缀**取组（标签键就是前缀）—— 注意与 `_group`（按 id）不是一回事：
   *  `table` 组的 id 是 `table`、前缀是 `tbl`，混用会取到 `undefined`。 */
  const _groupByPrefix = (px) => GROUPS.find((g) => g.prefix === px);
  /** 取字段元素：**必须带组前缀**，否则两组同名字段会互相取到对方的输入框。 */
  const _el = (g, key) => $("#" + g.prefix + "_" + key);

  async function fetchCfg(gid, force) {
    const g = _group(gid);
    if (!g) throw new Error("未知配置组：" + gid);
    if (_cfg[g.path] && !force) return _cfg[g.path];
    _cfg[g.path] = await api(g.path);
    return _cfg[g.path];
  }

  /** 来源徽标（每个字段旁显示「当前生效来源」）。 */
  function _srcBadge(cfg, field) {
    const s = (cfg.sources || {})[field] || "default";
    return `<span class="${_SRC_CLASS[s] || "pill"}">${esc(_SRC_LABEL[s] || s)}</span>`;
  }

  /** 控件本体（按 `type` 分派）。
   *  ⚠️ 行内 checkbox 必须带 `libtag-ck u-wauto`：全局 `input{width:100%}` 会把复选框撑满整行。
   *  ⚠️ select / 窄输入框按项目约定限宽（`u-w92/160/200`）。 */
  function _controlHtml(cfg, g, f, val) {
    const id = `${g.prefix}_${f.key}`;
    if (f.type === "checkbox") {
      return `<div class="u-mt6"><label class="u-dib u-m0">
        <input type="checkbox" class="libtag-ck u-wauto" id="${id}" ${val ? "checked" : ""}> ${_mdText(f.ckLabel || "")}
      </label></div>`;
    }
    if (f.type === "select") {
      const opts = (f.options || []).map((o) =>
        `<option value="${escA(o.value)}" ${o.value === val ? "selected" : ""}>${esc(o.label)}</option>`
      ).join("");
      return `<select id="${id}" class="${f.cls || "u-w200"}">${opts}</select>`;
    }
    const ph = typeof f.ph === "function" ? f.ph(cfg) : (f.ph || "");
    const attrs = [
      `id="${id}"`,
      f.type ? `type="${f.type}"` : "",
      f.cls ? `class="${f.cls}"` : "",
      `value="${escA(val)}"`,
      `placeholder="${escA(ph)}"`,
    ].filter(Boolean).join(" ");
    return `<input ${attrs}>`;
  }

  /** 单个字段的 DOM（结构与项目既有表单一致：label + 控件 + 小字说明）。 */
  function _fieldHtml(cfg, g, f) {
    // checkbox 是布尔量：由后端回的是 true/false，不能当字符串填进 value
    const isCk = f.type === "checkbox";
    const val = f.key === "api_key" ? "" : (isCk ? !!cfg[f.key] : String(cfg[f.key] ?? ""));
    // 「默认值」提示（2026-10-25）：**只在「界面配置覆盖」且「与默认不同」时**显示 ——
    // 让「默认开 / 当前关」这个差异可见，消除「提示条写默认开启、复选框却是空」的自相矛盾。
    // ⚠️ 本地声明的组（EMBEDDING / LAYOUT / RERANK）没带 `default` ⇒ 自然不显示，不必特判。
    // ⚠️ `api_key` 跳过：空值代表"不修改"，与默认的空串比较无意义。
    const src = (cfg.sources || {})[f.key] || "default";
    const d = f.default;
    let defHint = "";
    if (src === "db" && d !== undefined && d !== null && f.key !== "api_key") {
      const same = isCk ? !!d === !!val : String(d) === String(val);
      if (!same) {
        const dTxt = esc(isCk ? (d ? "开" : "关") : String(d));
        const vTxt = esc(isCk ? (val ? "开" : "关") : String(val));
        // ⚠️ 只写「默认：开」会被读成**「默认开却没生效 = bug」**（2026-10-25 用户就同一处问了两次）
        //    ⇒ 必须把「当前实际值」一并说出，"默认 ≠ 当前"这个因果才闭合。
        //    来源徽标已显示「界面配置」，这里不再重复来源。
        defHint = `　内置默认 <b>${dTxt}</b>，当前 <b>${vTxt}</b>`;
      }
    }
    const hint = f.hint ? `　<span class="muted">${f.hint}</span>` : "";
    // 风险标记（2026-10-25）：只标 `high`。语义 = **调错代价大**（会送出数据 / 改清洗行为），
    // **不是"当前有错"** ⇒ 用 warn（黄）而非 bad（红），否则会被读成故障。
    // `mid/low` 不标 —— 满屏徽标等于没有徽标。
    const riskTag = f.risk === "high" ? `<span class="pill warn u-ml6">高风险</span>` : "";
    // api_key 特有：已设置过则给「清除」勾选（勾上会禁用输入框，见 renderSettingsPage 尾部）
    const extra = (f.key === "api_key" && cfg.has_api_key)
      ? `　<label class="u-dib u-m0"><input type="checkbox" class="libtag-ck u-wauto" id="${g.prefix}_clear_key"> 清除已存 Key</label>`
      : "";
    return `<div>
      <label for="${g.prefix}_${f.key}">${esc(f.label)}${riskTag}</label>
      ${_controlHtml(cfg, g, f, val)}
      <div class="u-fs12 muted u-mt6">当前来源：${_srcBadge(cfg, f.key)}${defHint}${hint}${extra}</div>
    </div>`;
  }

  /** 单张配置卡片。`testLabel` 为空白则不渲染「测试连接」按钮。 */
  function _cardHtml(cfg, g) {
    const overridden = (cfg.db_overridden || []).length
      ? `<span class="u-fs12 muted">当前由界面接管：${esc(cfg.db_overridden.join(" / "))}</span>`
      : "";
    const testBtn = g.hasTest
      ? `<button class="sm ghost" data-act="Settings.testCfg" data-args="${escA(JSON.stringify([('' + (g.id))]))}">测试连接</button>` : "";
    return `<div class="card">
      <div class="d-flex u-jcsb u-aic u-fww u-g8">
        <b class="u-fs15">${esc(g.title)}</b>
        <span class="muted u-fs12">${_mdText(g.subtitle)}</span>
      </div>

      <div class="u-note">${_mdBold(g.note)}</div>

      <div class="grid cols-2 u-g14 u-mt14">
        ${g.fields.map((f) => _fieldHtml(cfg, g, f)).join("")}
      </div>

      <div class="u-mt14 u-row d-flex u-g8 u-aic">
        <button class="sm primary" data-act="Settings.saveCfg" data-args="${escA(JSON.stringify([('' + (g.id))]))}">保存</button>
        ${testBtn}
        <span class="fx1"></span>
        ${overridden}
      </div>
      <div id="${g.prefix}_test_result" class="u-mt10 u-fs13"></div>
    </div>`;
  }

  // ================================================== 「数据是否离开本机」提示条
  /** 取一次 `/settings/data-egress`（**只取数**，渲染在同步的 `_egressHtml()` 里）。
   *
   *  为什么需要这条提示：图生文 / VLM 转写 / 表格结构化**改为默认开启**后，内容会被送到所配服务。
   *  提示的判据**由后端给**（`ai_service.is_loopback`）—— 前端**不得**自己解析 host：
   *  判据分成两份的后果是"后端改了规则、界面还在说不会出境"，
   *  而那是**安全叙事**错误（把会出境的说成不出境），比普通 bug 严重。
   *
   *  ⚠️ 取数失败 ⇒ `_egressData = null` ⇒ 提示条**不渲染**（本页其余板块照常渲染）——
   *     与对各组配置的容错策略一致：拿不到数据就不猜。
   *  ⚠️ 取数与渲染**刻意分开**：切板块时要原地重绘提示条，而切板块是纯前端动作，
   *     不该再打一次网络（该接口只在保存配置后才可能变，而 `saveCfg` 本来就会整页重渲染并重新取数）。
   */
  async function _fetchEgress() {
    let d = null;
    try {
      d = await api("/settings/data-egress");
    } catch (e) {
      d = null;
    }
    _egressData = (d && Array.isArray(d.services)) ? d : null;
  }

  //: 设置板块（按**组 id**）→ 出境清单里的服务 key。
  //  ⚠️ 未列入的板块（`layout` / `ocr` / `chunk`）**仍在结论行里点名**，只是说"没有服务地址配置"——
  //     刻意**不**替它们断言"不会外发"（那是**假保证**）。判据用**配置表面**（该组有没有
  //     `api_base` 字段）而不是硬编码名单：硬编码会在后端加字段后静默过期。
  //  ⚠️ `rerank` **2026-09-25 起已纳入**（`R-0127`）：它把候选块正文 + 查询语发往所配地址，
  //     此前不在清单里 ⇒ 重排指向公网时提示条照旧全显「本机」（把会出境的说成不出境）。
  const _EGRESS_BY_GROUP = {
    embedding: "embedding", vision: "vision", transcribe: "transcribe", table: "transcribe",
    rerank: "rerank",
  };

  /** 「当前板块的内容会发往哪里」——**一行结论，且在所有板块下都渲染**。
   *
   *  🔴 **必须恒占一行**（哪怕是"本板块没有服务地址配置"）—— 2026-09-25 实测缺陷：
   *  早先只在有出境服务的板块渲染 ⇒ 卡片高度随标签**差一行** ⇒ 下面整页内容**跳变**。
   *  ⚠️ 修法是"让每个分支都渲染一行"，**不是**给容器留固定空高：留空高在文案换行
   *  （窄窗口 / 长地址）时照样会跳，而分支定型是结构性的。
   *
   *  三个分支（都只看**事实**，不做保证）：
   *  ① 该板块有对应服务 ⇒ 如实报"内容会发往 <地址> — 本机/非本机（未启用…）"；
   *  ② 该板块有 `api_base` 字段却**不在清单里** ⇒ 大声报**缺口**（静默失效必须变成可见）；
   *  ③ 其余（没有地址字段，含「全量重清洗」块）⇒ "本板块没有 AI 服务地址配置，不在上面的清单内"。
   */
  function _egressTabLine() {
    const g = _groupByPrefix(_activeTab);
    const name = esc(_tabTitles[_activeTab] || (_activeTab === RC_TAB ? RC_TITLE : ""));
    const key = g ? _EGRESS_BY_GROUP[g.id] : "";
    const s = key ? (_egressData.services || []).find((x) => x.key === key) : null;
    if (s) {
      const mark = s.loopback ? `<span class="muted">本机</span>` : `<b class="err">非本机</b>`;
      // ⚠️ 用词与下面的服务清单**逐字一致**（「未启用，不会有内容发往它」）：
      //    两处各写一套，早晚会出现"清单说没启用、结论行说会发"的自相矛盾。
      // ⚠️ **刻意不用 `⇒` 之类的数学/箭头符号**（2026-09-25 实测）：该字形来自**回退字体**，
      //    字形盒比本行 strut 高 ⇒ 整行高度从 16px 变成 17px ⇒ 卡片高度随板块变化、
      //    下面整页内容跳 1px（真机 e2e 量出来的）。换成 CJK 措辞后高度恒定，
      //    也顺带去掉「容器/CI 上未必有这个字形」的字体依赖。
      const off = s.enabled ? "" : ` <span class="muted">（未启用，不会有内容发往它）</span>`;
      return `<div class="u-fs12 u-mt10">当前板块「<b>${name}</b>」的内容会发往
        <span class="muted">${esc(s.api_base)}</span> — ${mark}${off}</div>`;
    }
    if (g && (g.fields || []).some((f) => /api_base/.test(f.key))) {
      // 有地址配置却没被纳入清单 ⇒ 这是**缺口**，不能悄悄放过
      return `<div class="u-fs12 u-mt10">⚠️ 当前板块「<b>${name}</b>」有 AI 服务地址配置，
        <b class="err">却未列入上面的清单</b> —— 请人工核对它是否会把内容发出去。</div>`;
    }
    return `<div class="u-fs12 u-mt10">当前板块「<b>${name}</b>」：本板块没有 AI 服务地址配置，
      不在上面的清单内。</div>`;
  }

  /** 提示条 HTML（**同步、可重复调用** —— 切板块后原地重绘的就是它）。 */
  function _egressHtml() {
    if (!_egressData) return "";
    const d = _egressData;
    const rows = d.services.map((s) => {
      const mark = s.loopback ? `<span class="muted">本机</span>` : `<b class="err">非本机</b>`;
      // ⚠️ 与结论行**逐字一致**，且同样避开 `⇒`（字形回退会让行高多 1px，见 `_egressTabLine` 的注释）
      const off = s.enabled ? "" : ` <span class="muted">（未启用，不会有内容发往它）</span>`;
      return `<div class="u-fs12 u-mt6"><b>${esc(s.label)}</b>：<span class="muted">${esc(s.api_base)}</span> — ${mark}${off}</div>`;
    }).join("");
    // ⚠️ `data-egress="1"` 是给守卫用的**结构标识**（`scripts/verify_data_egress_hint.js`）：
    //    不能用文案判据 —— 各配置卡的 note 里也写着"见本页顶部「数据是否离开本机」"，
    //    按文案断言会**同时**产生假绿（① 断言通过）与假红（③ 反向断言失败）。
    return `<div class="card" data-egress="1">
      <b class="u-fs15">数据是否离开本机</b>
      <div class="muted u-fs12 u-mt6">清洗与检索会把内容发给下面这些 AI 服务。地址是
        <b>127.0.0.1 / localhost</b> 时内容不出本机；指向其它地址（局域网或公网），
        相应内容就会发往该地址。⚠️ 向量化与三个增强在<b>清洗时</b>发送；检索重排在
        <b>每次检索时</b>发送（候选为已脱敏的清洗块）。</div>
      ${_egressTabLine()}
      ${rows}
      ${d.warning ? `<div class="err u-mt6">${esc(d.warning)}</div>` : ""}
    </div>`;
  }

  /** 原地重绘提示条（用**已缓存的**响应 —— 切板块不该再打一次网络，见 `_fetchEgress`）。 */
  function refreshEgress() {
    const box = $("#rag_egress");
    if (box) box.innerHTML = _egressHtml();
  }

  // ============================================================ 板块标签与渲染
  /** 标签切换：**只切显隐**，绝不重建面板 DOM。
   *  ⚠️ 重建会让正在编辑的输入框丢值失焦、并清空「测试连接」的结果盒（§4.3 的同一条纪律）。 */
  function _applyTab() {
    for (const k of _tabKeys) {
      const t = $("#rag_tab_" + k);
      if (t) t.classList.toggle("active", k === _activeTab);
      const p = $("#rag_panel_" + k);
      if (p) p.classList.toggle("hidden", k !== _activeTab);
    }
  }

  /** 切换到某个设置板块（`data-act="Settings.setTab"`，`data-args` 传**组前缀**或 `RC_TAB`）。
   *  键不存在 ⇒ 什么都不做（别把页面切成空白）。 */
  function setTab(key) {
    const k = String(key == null ? "" : key);
    if (k === _activeTab || _tabKeys.indexOf(k) < 0) return;
    _activeTab = k;
    _applyTab();
    // 提示条里那行「当前板块「X」的内容会发往…」读的就是 `_activeTab` ⇒ 随板块刷新
    refreshEgress();
  }

  /** 渲染清洗设置页：**「数据是否离开本机」提示条（置顶常驻）+ 标签栏 + 当前板块**。
   *
   *  @param {HTMLElement} [container] 目标容器；省略时回落上次用过的容器，再回落 `#lib_main`。
   *  ⚠️ 本页现挂**资料库**页签（`#lib_tab_rag`），不再渲染到合同管理的 `#panel`。
   *
   *  ⚠️ **布局约定（2026-09-25，用户要求）**：提示条与标签栏**都排在面板之外** ——
   *  切板块只换面板，提示条不随之消失（它是"内容会不会出境"的唯一入口，被切没了就没人看）。
   *  各板块的卡片 HTML（`_cardHtml`）**一个字没改**，只是被收进各自的（隐藏）面板。
   *  ⚠️ 面板**一次全部渲染、靠 `hidden` 类切显隐**：好处有三 —— ① 切板块不重建 DOM，
   *  输入值/结果盒不丢；② 后端注册表下发的字段与卡片顺序仍在同一份 HTML 里，守卫
   *  （`verify_settings_schema_driven.js` 的「字段集合等于 schema」「卡片顺序 = order 升序」）
   *  继续有效；③ 保存后整页重渲染时输入框被重建，但那时本来就该刷新为后端返回值。
   */
  async function renderSettingsPage(container) {
    const host = container || _host || $("#lib_main");
    if (!host) return;
    _host = host;

    // 配置字段元数据来自后端注册表（D28/P1-b）—— 必须在遍历 GROUPS **之前**同步完，
    // 否则注册表驱动的组（transcribe / vision / table / chunk / ocr）会缺字段。
    await _syncGroupsFromSchema();
    // 提示条数据：拿不到 ⇒ `_egressHtml()` 返回 ""，**不阻塞**本页其余板块（容错口径见其注释）。
    await _fetchEgress();

    // ① 先把「板块清单」建出来 —— 标签栏与面板由**同一份**清单生成，杜绝两者漂移
    const panels = [];
    let embCfg = null;   // embedding 组响应（供「全量重清洗」卡片展示指纹）
    // ⚠️ 逐组各自容错：一组读失败不该让整页空白（否则其余组连配置都看不到）
    for (const g of GROUPS) {
      try {
        const cfg = await fetchCfg(g.id, true);
        if (g.id === "embedding") embCfg = cfg;
        panels.push({ key: g.prefix, title: g.title, html: _cardHtml(cfg, g) });
      } catch (e) {
        panels.push({ key: g.prefix, title: g.title,
          html: `<div class="card"><b class="u-fs15">${esc(g.title)}</b>
            <div class="err u-mt6">加载配置失败：${esc(e.message)}</div></div>` });
      }
    }
    // 「全量重清洗」：系统级操作，权限码与 /settings/* 同源（settings:manage）。
    // ⚠️ 这里再判一次是**兜底**（library.js 已在进入 rag 页签时判过）—— 本页也可能被
    //    其它入口直接渲染，权限判定不能只活在调用方。
    if (global.hasPerm && global.hasPerm("settings:manage")) {
      panels.push({ key: RC_TAB, title: RC_TITLE, html: _recleanCardHtml(embCfg) });
    }
    // 标签键可能因 schema 变化而消失（后端摘掉某组）⇒ 回落第一个：否则页面会只剩一条提示条，
    // 看着像"设置全没了"（比渲染错更难查）。
    _tabKeys = panels.map((p) => p.key);
    // ⚠️ 提示条那行结论要按**板块标题**点名（含「全量重清洗」块）⇒ 标题在这里存档，
    //    而不是在 `_egressTabLine` 里硬编码字符串（硬编码必与标签栏漂移）。
    _tabTitles = {};
    for (const p of panels) _tabTitles[p.key] = p.title;
    if (_tabKeys.indexOf(_activeTab) < 0) _activeTab = _tabKeys.length ? _tabKeys[0] : null;

    // ② 顺序：提示条 → （元数据失败卡）→ 标签栏 → 面板。
    //    ⚠️ 元数据失败卡刻意留在标签栏**之上**：它是页级故障，藏进某个面板就等于没有。
    const schemaErr = _schemaErr
      ? `<div class="card u-mt12"><b class="u-fs15">配置元数据加载失败</b>
        <div class="err u-mt6">GET /settings/schema 失败：${esc(_schemaErr.message)}<br>
        受影响的配置组（字段清单由后端注册表提供，如「VLM 文档转写」）本页暂不可编辑。</div></div>`
      : "";
    const tabs = panels.map((p) => `<div class="subtab${p.key === _activeTab ? " active" : ""}"
      id="rag_tab_${escA(p.key)}" data-act="Settings.setTab"
      data-args="${escA(JSON.stringify([p.key]))}">${esc(p.title)}</div>`).join("");
    const bodies = panels.map((p) => `<div id="rag_panel_${escA(p.key)}"
      data-panel="${escA(p.key)}"${p.key === _activeTab ? "" : ' class="hidden"'}>${p.html}</div>`).join("");

    host.innerHTML = `<div id="rag_egress">${_egressHtml()}</div>${schemaErr}
      <div class="subtabs" id="rag_tabs">${tabs}</div>
      <div id="rag_panels">${bodies}</div>`;

    // ⚠️ 事件必须在 innerHTML 插入**之后**挂（元素此前不存在）。
    //    勾「清除已存 Key」后禁用输入框，避免「勾了清除又填了值」的语义打架。
    for (const g of GROUPS) {
      const clearBox = _el(g, "clear_key");
      if (!clearBox) continue;
      clearBox.addEventListener("change", (ev) => {
        const ki = _el(g, "api_key");
        if (ki) { ki.disabled = ev.target.checked; if (ev.target.checked) ki.value = ""; }
      });
    }
  }

  /** 按**同一份字段表**收集表单值（与渲染同源，杜绝「加了字段忘收集」）。
   *  ⚠️ 元素不存在 ⇒ **跳过该字段**（不改动），而不是写空串 —— 后者等于「清除 DB 覆盖」，
   *  一旦某字段未渲染（异常/权限变化）就会把已存配置误清掉。 */
  function _collect(g) {
    const body = { clear_api_key: !!(_el(g, "clear_key") || {}).checked };
    _clamped = [];
    for (const f of g.fields) {
      const el = _el(g, f.key);
      if (!el) continue;
      if (f.type === "checkbox") body[f.key] = el.checked ? "1" : "0";
      else {
        let v = el.value.trim();
        // 范围钳制（2026-10-25）：**只钳提交值，不动 DOM** —— 不在 `<input>` 上加
        // `type=number`/`min`/`max`（会引入 spinner、改宽度 ⇒ 跳变/不对称）。
        // 后端本就在**解析处**钳（`params.clamp`，因为 DB 可被绕过界面直接改），但那是静默的：
        // 用户输 100、保存后页面显示 50，只会以为"输入没生效" ⇒ 这里提前钳并**显式告知**。
        if (v !== "" && f.min != null && f.max != null) {
          const n = Number(v);
          if (Number.isFinite(n)) {
            const c = Math.min(Math.max(n, f.min), f.max);
            if (c !== n) { v = String(c); _clamped.push(`${f.label} ${n} → ${c}`); }
          }
        }
        body[f.key] = v;
      }
    }
    return body;
  }

  async function saveCfg(gid) {
    const g = _group(gid);
    if (!g) return;
    const body = _collect(g);
    // api_key 留空且未勾选清除 ⇒ 不提交该字段（保持原值，避免误清）
    if (!body.api_key && !body.clear_api_key) delete body.api_key;
    try {
      _cfg[g.path] = await api(g.path, { method: "PUT", body: JSON.stringify(body) });
      // 钳制过就**说清楚**（否则用户会以为输入被吞了 —— 见 `_collect`）
      const adj = _clamped.length ? `；已按可填范围调整：${_clamped.join("；")}` : "";
      toast(`${g.title} 配置已保存（后台任务下一轮即生效）${adj}`, true);
      renderSettingsPage(_host);   // 必须传回同一容器（本页在资料库页签内，不传会渲染到别处）
    } catch (e) {
      toast("保存失败：" + e.message);
    }
  }

  /** 用**当前表单值**测试（后端按临时覆盖处理、**不落库**）⇒ 支持「先测后存」。 */
  async function testCfg(gid) {
    const g = _group(gid);
    if (!g) return;
    const box = $("#" + g.prefix + "_test_result");
    if (!box) return;
    const body = _collect(g);
    if (!body.api_key) delete body.api_key;
    delete body.clear_api_key;
    box.innerHTML = `<span class="muted">测试中…</span>`;
    try {
      const r = await api(g.path + "/test", { method: "POST", body: JSON.stringify(body) });
      const opts = (r.models || []).length
        ? `<div class="u-fs12 muted u-mt6">该服务可用模型：${esc(r.models.join(" / "))}</div>` : "";
      box.innerHTML = r.ok
        ? `<span class="u-cg">✅ 连接正常</span>　耗时 ${r.latency_ms} ms${_extraOk(g, r)}${opts}`
        : `<span class="u-cbad">⚠️ 不可用</span><div class="u-fs12 u-mt6">${esc(r.error || "未知错误")}</div>${opts}`;
    } catch (e) {
      box.innerHTML = `<span class="u-cbad">测试请求失败：</span>${esc(e.message)}`;
    }
  }

  /** 各组的「成功时的额外信息」。
   *
   *  ⚠️ **必须按后端返回的字段渲染，不能按组名特判**（2026-09-22 修）：
   *  原实现是「`g.id !== "vision"` 就只回 `dim`」⇒ 后端为 `/transcribe/test` 与
   *  `/rerank/test` **算好的 `model_found` 被静默丢掉** ⇒ 模型 id 写错时界面照样显示
   *  「✅ 连接正常」。而"核对模型 id 是否写错"正是这两个端点存在的理由（`D6`）——
   *  事实写了、没人显示，等于没有（与「占位文本会变成数据」「后端写了 frontend 不显示」
   *  同族的**静默失效**，本项目已多次实锤）。
   *
   *  三条渲染纪律：
   *  ① `model_found` = **后端判据**，凡返回了就必须显示（真 ⇒ 在清单中；假 ⇒ 明确警示）；
   *  ② **不触发推理**的两组（图生文 / 转写只探 `GET /models`）必须如实说明局限，
   *     否则使用者会把「测试通过」当成「该功能可用」——实际首次推理要加载整个模型
   *     （本机约 5.8 GiB 显存），可能因 context 过大而失败；
   *  ③ `dim`（嵌入维度）与 `order`（重排示例）是**真的跑过一次推理**的证据，也要展示。
   */
  //: 只探 `GET /models`、**不触发推理**的两组 ⇒ 需附加局限说明（重排与嵌入会真跑一次）。
  const NO_INFERENCE_GROUPS = ["vision", "transcribe"];
  function _extraOk(g, r) {
    const bits = [];
    if (r.dim !== undefined && r.dim !== null) {
      bits.push(`　返回维度 <b>${r.dim}</b>`);
    }
    if (r.model_found === true) {
      bits.push(`　模型 <b>${esc(r.model || "")}</b> 在服务清单中`);
    } else if (r.model_found === false) {
      // ⚠️ 只在**明确 false** 时警示：`null`/缺席（如嵌入组、或探测不到清单）
      //    属"没这项判据"，报出来就是**假警报**（本项目对降级/警报噪声有同一条纪律）。
      bits.push(`　<span class="u-cbad">⚠️ 目标模型不在服务清单中</span>`
        + `（可能未下载，或模型 ID 写成了仓库名）`);
    }
    if (Array.isArray(r.order) && r.order.length) {
      bits.push(`　示例重排结果 <b>[${esc(r.order.join(","))}]</b>（已真实推理一次）`);
    }
    if (NO_INFERENCE_GROUPS.includes(g.id)) {
      bits.push(`<div class="u-fs12 muted u-mt6">
        本测试<b>只探服务与模型清单，不触发推理</b> —— 模型能否真正加载出结果，需在真实清洗任务中体现
        （失败会走降级，在「清洗状态」页可见）。
      </div>`);
    }
    return bits.join("");
  }

  // ================================================================ 全量重清洗
  // 「清洗设置」页的第三个区块 —— ⚠️ 它**刻意不属于 `GROUPS`**：配置组有「保存」语义
  // （写入 DB、下一轮生效），而本块是**执行**语义（立刻入队）。两者混在一个渲染循环里，
  // 早晚会有人给重洗控件接上 `_collect()` 而当配置提交出去。
  //
  // ⚠️ 为什么入口放在这里、而不是「清洗状态」页：本操作是**系统级、跨附件可见性边界**的
  // （整库重算），权限码 = `settings:manage`，与 `/settings/*` 同源；而「清洗状态」页的门槛
  // 是 `library:read` + 逐文件可见性。两者混在一页会让「我能重洗全库吗」变得含糊 ——
  // 「清洗状态」页只放一条**只读提示条**把去向讲清楚（见 `ingest_status.js`）。
  const RC_VECTORS = "vectors_only";   // 粒度 A：只重算向量（用户拍板为默认）
  const RC_FULL = "full";              // 粒度 B：完整重跑（含 OCR）
  //: 本块的**标签键**（2026-09-25）：它不是配置组（刻意不进 `GROUPS`，理由见上），
  //  但同样占一个标签 —— 否则它又变回堆在标签栏下面的一张大卡，页面照样长。
  const RC_TAB = "rc";
  //: 本块的**标题**（提示条那行结论要按板块点名，而它不来自 `GROUPS` ⇒ 单点定义）
  const RC_TITLE = "全量重清洗";
  const RC_LABEL = { vectors_only: "只重算向量", full: "完整重跑" };
  // 二次确认要求**逐字输入**的文字：越危险的粒度要求越长 —— 完整重跑会连抽取/OCR 一起重来，
  // 若源文件解析能力退化，已有内容块会被新的（可能更差的）结果替换，而「只重算向量」不动文本。
  const RC_WORD = { vectors_only: "重算", full: "全量重洗" };

  let _rcMode = RC_VECTORS;   // 当前粒度（默认 A）
  let _rcBusy = false;        // 提交中（防重复点击 / 防确认框叠加）

  /** 库内向量指纹（数据 = `GET /settings/embedding` 的 `applied`，与后端重洗判定**同源**）。
   *  ⚠️ 它按**块**统计（`attachment_clean_chunks.embedding_model`）：单文件重洗会产生
   *  「部分块新模型、部分块老模型」的混合态，所以这里如实列出**库内出现的所有模型**，
   *  而不是只显示一个「已应用模型」——后者在这种情形下必然撒谎。 */
  function _fingerprintHtml(emb) {
    const fp = (emb && emb.applied) || null;
    if (!fp) {
      return `<div class="muted u-fs12 u-lh17">未能读取库内向量指纹（后端未返回 applied 字段）。</div>`;
    }
    const models = (fp.models || []).length ? fp.models.join(" / ") : "（无指纹记录）";
    const stale = fp.stale_chunks || 0;
    // ⚠️ 「指纹未知」与「模型不一致」必须**分开说** —— 两者都落进 `stale_chunks`，但成因完全不同。
    //    只写「模型不一致」会与上一行的「库内已应用 = 当前配置模型」**自相矛盾**：
    //    实测本库 1163 块**全部**是当前模型，却报 1162 块需要重算 —— 真因是这些块在
    //    **向量指纹功能上线前**入库、`embedding_model` 为 NULL，被**保守**判为可能过期
    //    （口径见 `app/ingest/fingerprint.py`：有向量但模型未知 ⇒ 算过期；无向量**不算**）。
    const unknown = fp.unknown_chunks || 0;
    const mismatch = Math.max(0, stale - unknown);
    const why = [];
    if (mismatch) why.push(`${mismatch} 块模型不一致`);
    if (unknown) why.push(`${unknown} 块指纹未知（向量指纹功能上线前入库）`);
    const consistent = (fp.models || []).length === 1 && fp.models[0] === fp.current_model
      && !unknown;
    const verdict = stale > 0
      ? `<span class="u-cbad">⚠️ ${stale} 块需要重算</span>`
        + `<span class="muted"> · ${why.join("；") || "成因未明"} —— 建议执行「只重算向量」</span>`
      : (consistent
        ? `<span class="u-cg">✅ 库内向量与当前配置一致</span><span class="muted">（无需重算）</span>`
        : `<span class="muted">无需重算</span>`);
    return `<div class="u-fs12 u-lh17">
      <div>当前配置模型：<b>${esc(fp.current_model || "")}</b></div>
      <div>库内已应用：${esc(models)}
        <span class="muted">（${fp.embedded_chunks || 0} / ${fp.total_chunks || 0} 块带向量）</span></div>
      <div>${verdict}</div>
    </div>`;
  }

  function _rcModeHtml() {
    const opt = (m, title, desc) => `<div class="u-mb10">
      <label class="u-dib">
        <input type="radio" class="libtag-ck u-wauto" name="rc_mode" value="${m}"
          ${_rcMode === m ? "checked" : ""} data-act="Settings.setRecleanMode" data-ev="change" data-args="${escA(JSON.stringify([('' + (m))]))}">
        <b>${esc(title)}</b>
      </label>
      <div class="muted u-fs12 u-lh17">${desc}</div>
    </div>`;
    return `<div class="u-mt14">
      <div class="field-label">粒度</div>
      ${opt("vectors_only", "只重算向量（快 · 默认）",
        "读回<b>已有</b>的文本块重新编码，<b>文本内容一字不变</b>；跳过 OCR 与解析。"
        + "仅在更换 embedding 模型时用它。")}
      ${opt("full", "完整重跑（慢）",
        "重走 <code>抽取 → 清洗 → 切块 → 向量化</code> 全流程（含 OCR）。"
        + "换了切分规则、或怀疑抽取本身有问题时用它。")}
    </div>`;
  }

  function _rcResultHtml(r, dry) {
    const mode = RC_LABEL[r.mode] || r.mode;
    if (dry) {
      if (!r.attachments) {
        return `<span class="muted">粒度「${esc(mode)}」：没有需要重洗的内容。</span>`;
      }
      return `<span class="u-cbad">粒度「${esc(mode)}」：将影响 <b>${r.attachments}</b> 个附件 / <b>${r.chunks}</b> 块。</span>`;
    }
    const bits = [];
    if (r.queued) bits.push(`已入队 ${r.queued} 个`);
    if (r.already_active) bits.push(`已在队列 ${r.already_active} 个`);
    return `<span class="u-cg">粒度「${esc(mode)}」：${bits.join(" · ") || "无变化"}</span>`;
  }

  /** 「全量重清洗」卡片（`_recleanCardHtml` 的入参 = embedding 组配置，供指纹展示）。 */
  function _recleanCardHtml(emb) {
    return `<div class="card">
      <div class="d-flex u-aic u-fww u-g8">
        <b class="u-fs15">全量重清洗</b>
        <span class="fx1"></span>
        <span class="muted u-fs12">换模型 / 换切分规则后的系统级补救</span>
      </div>

      <div class="u-note">
        把<b>整库</b>放回清洗队列 —— 不新增任何文件，只重建已有附件的可检索内容。<br>
        两种粒度只差「跑多少步」：向量化只在<b>换 embedding 模型</b>时需要，其余场景走完整重跑。<br>
        ⚠️ 重跑期间该附件<b>暂时搜不到</b>（落库顺序是「先算向量 → 校验条数 → 删旧块 + 插新块」）。<br>
        ⚠️ <b>没有向量的块不在「只重算向量」范围内</b> —— 那是「从未编码」（当年未启用向量化），须用完整重跑。
      </div>

      ${_fingerprintHtml(emb)}
      ${_rcModeHtml()}

      <div class="d-flex u-aic u-fww u-g8 u-mt14">
        <button class="sm primary" id="rc_run" data-act="Settings.runReclean">开始重洗</button>
        <button class="ghost sm" data-act="Settings.previewReclean">预览影响范围</button>
        <span class="fx1"></span>
        <span class="muted u-fs12">任务进入后台队列，可关闭本页</span>
      </div>
      <div id="rc_result" class="u-mt10 u-fs13"></div>
    </div>`;
  }

  /** 切换粒度：同步 radio 选中态 + 清掉上一次的结果（数字与粒度绑定，留着会让人把 A 的目标数当成 B 的）。
   *  ⚠️ 这里必须**同时改 DOM**：`checked` 只在渲染时写过一次，用户点 radio 时浏览器自己会改选中态，
   *  但本函数也可能被**程序化**调用（脚本 / 将来的「一键按场景选粒度」）⇒ 不同步就会出现
   *  「界面显示只重算向量、实际按完整重跑执行」这种最难查的不一致（实测探针先踩到）。 */
  function setRecleanMode(m) {
    if (m !== RC_VECTORS && m !== RC_FULL) return;
    _rcMode = m;
    document.querySelectorAll('input[name="rc_mode"]').forEach((el) => {
      el.checked = (el.value === m);
    });
    const box = $("#rc_result");
    if (box) box.replaceChildren();
  }

  /** 预览影响范围：`dry_run=true` ⇒ 后端**只统计、不入队**，且刻意不受入队开关拦截。 */
  async function previewReclean() {
    if (_rcBusy) return;
    const box = $("#rc_result");
    if (box) box.innerHTML = `<span class="muted">统计中…</span>`;
    try {
      const r = await api("/ingest/reclean-all", {
        method: "POST",
        body: JSON.stringify({ mode: _rcMode, dry_run: true }),
      });
      if (box) box.innerHTML = _rcResultHtml(r, true);
    } catch (e) {
      if (box) box.innerHTML = `<span class="u-cbad">统计失败：</span>${esc(e.message)}`;
    }
  }

  /** 执行全量重清洗。
   *  ⚠️ **先取一次当下的影响范围**（`dry_run`）再弹确认 —— 确认框里的数字必须是此刻真实的，
   *  不能拿上一次「预览」留下的旧数字糊弄（中间可能已被别的账号重洗过）。
   *  ⚠️ 二次确认用 `confirmTyping`（要求逐字输入）而非 `confirmDialog`：本操作影响整库、
   *  且不可撤销，一个顺手点击不该能触发它。 */
  async function runReclean() {
    if (_rcBusy) return;
    const box = $("#rc_result");
    _rcBusy = true;
    const btn = $("#rc_run");
    if (btn) btn.disabled = true;
    try {
      const pre = await api("/ingest/reclean-all", {
        method: "POST",
        body: JSON.stringify({ mode: _rcMode, dry_run: true }),
      });
      if (!pre.attachments) {
        if (box) box.innerHTML = _rcResultHtml(pre, true);
        toast("没有需要重洗的内容", true);
        return;
      }
      const label = RC_LABEL[_rcMode] || _rcMode;
      const word = RC_WORD[_rcMode] || "重洗";
      // ⚠️ confirmTyping 内部是 `${esc(msg)}` + 无 white-space 规则 ⇒ 换行与 markdown 都会失真，
      //    因此本节文案必须是**单段纯文本**（`**` 会原样显示成星号）。
      const msg = `确认对全库发起「${label}」？将影响 ${pre.attachments} 个附件 / ${pre.chunks} 块；`
        + `任务进入后台队列后由服务端继续执行，可关闭本页。`;
      const hint = `此操作不可撤销。请输入「${word}」以确认：`;
      if (!(await global.confirmTyping(msg, word, hint))) return;

      const r = await api("/ingest/reclean-all", {
        method: "POST",
        body: JSON.stringify({ mode: _rcMode }),
      });
      if (box) box.innerHTML = _rcResultHtml(r, false);
      toast(`已发起重清洗（${label}）：入队 ${r.queued} 个`, true);
      // 让标题栏立刻出现进度（否则要等下一次空闲探测，最长 8s）
      try { if (global.IngestProgress) global.IngestProgress.kick(); } catch (e) { /* 提示性功能，失败无碍 */ }
    } catch (e) {
      // ⚠️ 如实显示后端报错：入队开关关闭时后端返 503 + 明确说明，
      //    绝不能吞掉它（那会变成"看起来成功其实没入队"）。
      if (box) box.innerHTML = `<span class="u-cbad">发起失败：</span>${esc(e.message)}`;
    } finally {
      _rcBusy = false;
      const b = $("#rc_run");
      if (b) b.disabled = false;
    }
  }

  global.Settings = {
    renderSettingsPage, saveCfg, testCfg, fetchCfg,
    setTab, refreshEgress,
    GROUPS,
    setRecleanMode, previewReclean, runReclean,
    // 兼容旧引用：原先是单组数组，指向 embedding 组
    FIELDS: EMBEDDING.fields,
  };
})(window);
