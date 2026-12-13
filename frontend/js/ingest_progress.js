/* ingest_progress.js —— 标题栏「向量化进度」提示
 *
 * 承载 step 4/5 清洗管线的**前台可观测性**：后台 worker 异步跑，这里只负责展示。
 *
 * 轮询策略（**这是本模块最需要克制的地方** —— 别让提示本身变成负担）：
 *   · 有活动（pending + processing > 0）⇒ 每 3s 轮询；
 *   · **空闲 ⇒ 停止轮询**（`active=false` 时不再发请求），仅保留 8s 一次的低频探测，
 *     以免「别人上传的任务」永远不被发现；
 *   · 页面重新可见（visibilitychange）⇒ 立刻刷新一次（切回来就能看到最新进度）；
 *   · `IngestProgress.kick()` 供上传成功后立即触发（体验：上传完马上看到进度）。
 *
 * ⚠️ `pending` 与 `delayed` 是**互斥**的两个口径（见 app/routers/ingest.py）：
 *   · `pending` + `processing` = 正在干活的；
 *   · `delayed` = 重试退避期内、此刻**不会**被 worker 抢占的。
 *   两者分开显示，否则一次失败重试就会让标题栏一直显示「向量化中」，掩盖真实状态。
 *
 * ⚠️ 文案渲染口径（2026-09-18 收口）：本模块输出落在**蓝色标题栏**上，故
 *   ① 整块**统一字号**（继承 header 的 14px）—— 副信息用 `.ip-dim`（同字号、降不透明度），
 *      **禁止**复用 `.sub`（那是标题副行的 12px，句内换字号会让行盒/基线错位）；
 *   ② 蓝底上**禁止** `.muted`（灰，对比度约 1.6:1）与 `u-cbad`（红，约 1.9:1）——
 *      两者都糊成一团；警示走 `.ip-warn`（浅琥珀）。
 *   三个类的定义见 `index.css` 的 `#ingestProgress` 规则块。
 *
 * ⚠️ 与浏览器无关的事实（写给自己与后人）：任务跑在**服务端进程内**，
 * 关闭标签页 / 浏览器 / 登出都**不影响**它继续跑；重开页面时进度**从数据库状态**恢复。
 *
 * ⭐ **异常优先（P4，2026-09-20）**：`_render` 的**第一个**分支是「清洗服务异常」——
 *   服务死了 / 被卡住时，同一格改显提示（出了什么事 · 影响到什么 · 怎么办），
 *   正常才显示进度。判据来自后端 `worker`（心跳新鲜度），详见分支内注释。
 */
(function (global) {
  'use strict';

  const POLL_ACTIVE_MS = 3000;   // 有活动时的轮询间隔
  // 空闲时的低频探测：**兜「新上传的任务」**（否则用户上传后要等下次进入才见进度）。
  // 取 8s 的权衡：本接口只做几个 DB 计数（**不发任何外部请求**）⇒ 成本极低；
  // 换来「上传后最多 8s 出现进度」。⚠️ 真正的即时体验靠 `kick()`（上传成功处可调用）。
  const POLL_IDLE_MS = 8000;
  const DONE_SHOW_MS = 6000;     // 「已完成」提示的停留时长

  let _timer = null;             // 当前定时器
  let _inflight = false;         // 并发去重（kick 可能与定时器撞车）
  // 上一轮**未收尾**的任务数 = busy + delayed + failed。
  // 用「未收尾」而非「busy」：否则「等待重试 → 全部完成」这一步因中间轮次 busy 恒为 0，
  // 不会触发「已完成」提示（体验缺口）。
  let _lastOpen = 0;
  let _shownDone = false;        // 本次活动周期内是否已提示过完成

  const _el = () => $("#ingestProgress");

  function _hide() { const el = _el(); if (el) el.classList.add("hidden"); }

  function _schedule(ms) {
    if (_timer) clearTimeout(_timer);
    _timer = setTimeout(() => { _timer = null; refresh(); }, ms);
  }

  /** 渲染进度。失败/等待重试用警示色；纯文本才上色（项目前端规则：颜色类不叠按钮）。 */
  function _render(d) {
    const el = _el();
    if (!el) return;

    // ⭐⭐ **最高优先级分支：清洗服务异常 ⇒ 用提示「替换掉」进度**（P4，2026-09-20）
    //
    // 口径（用户原话）：「**正常就显示进度信息，不正常就显示提示信息**」——不是取消进度，
    // 而是**同一格**在异常时改显提示。
    //
    // ⚠️ 本分支必须排在**所有进度分支之前**，两个理由缺一不可：
    //   ① worker 死后 `pending` 会**长期挂着**（任务排队却无人处理）⇒ 若先判 busy，就会显示
    //      「⏳ 向量化中」，把"服务已死"**伪装成"正在干活"** —— 这是最坏的一种误导；
    //   ② **空闲时死掉更糟**：队列里没有 pending ⇒ 原逻辑直接走到 `_hide()`，用户**什么都看不到**。
    // ⚠️ `d.worker` 缺失（后端未更新）时**不进本分支** —— 宁可漏报，不可假报。
    // ⚠️ 用户要求「核心是让用户知道有问题了，**还能给出解决方案**」⇒ 三段必须齐全：
    //    出了什么事 · 影响到什么 · 怎么办。
    // ⚠️ 文案**不得写死 LM Studio**（用户明确：LMS 只是本地调试用，真正部署不一定是 LMS）
    //    ⇒ 处置一律指向「系统设置 → AI 服务」这个**配置位置**。
    const wh = d.worker;
    const workerDown = !!wh && wh.alive === false;
    const workerPaused = !!wh && wh.alive === true && wh.state === "blocked";
    if (workerDown || workerPaused) {
      const stuck = (d.pending || 0) + (d.processing || 0) + (d.delayed || 0);
      const impact = stuck > 0
        ? `<span class="ip-dim">· <b>${stuck}</b> 个文件排队中，不会自动完成</span>`
        : `<span class="ip-dim">· 新上传的文件将不会被清洗</span>`;
      const advice = workerPaused
        ? `<span class="ip-dim">· 请在「系统设置 → AI 服务」检查配置</span>`
        : `<span class="ip-dim">· 请重启服务</span>`;
      el.classList.remove("hidden");
      el.innerHTML = `<span class="ip-warn">⚠️ ${workerPaused ? "清洗已暂停" : "清洗服务未运行"}</span> `
        + impact + " " + advice;
      el.title = workerPaused
        ? `${(wh && wh.detail) || "清洗依赖的 AI 服务不可用"}；可在「系统设置 → AI 服务」检查配置`
        : "清洗服务（后台进程）未在运行：新上传的文件不会被清洗、也不会进入全文索引。"
          + "请重启服务（或联系管理员）。";
      // 恢复正常后提示要能自动消失 ⇒ 保持低频轮询（本接口只做计数 + 读一个心跳文件，很轻）
      _schedule(POLL_IDLE_MS);
      return;
    }

    const busy = (d.pending || 0) + (d.processing || 0);
    const delayed = d.delayed || 0;
    const failed = d.failed || 0;
    // 「已处理 a / 需处理 b」——**本次批次口径**（后端 `batch_done` / `batch_total`
    // = 最近一次入队事务写入的那组任务）。⚠️ 三条口径**归属不同，勿混用**：
    //   · 标题栏「我这次提交的几个」= `batch_*`（本行用的）；
    //   · `d.done` = `ingest_jobs` **全部行**数（按入队次数累积，只表达"后台一共干完多少"）；
    //   · 「库里几个文件已清洗」= 附件当前状态，归**「清洗状态」页**，不在这儿显示。
    // ⚠️ 四条口径**归属不同，勿混用**（2026-09-21 补第 4 条）：
    //   · `d.done` = `ingest_jobs` **全部行**数（按入队次数累积）；
    //   · `batch_done`/`batch_total` = **本次批次**（标题栏分子分母）；
    //   · `batch_chunks` = 本批**已完成**任务的附件块数（与 `batch_done` 同批次同源）；
    //   · `batch_degraded` = 本批中**发生降级**的附件数 —— ⚠️ 与 `batch_done` **正交**：
    //     降级附件的状态仍是 `done`（已计在分子里）⇒ 文案只能写「**其中** N 个降级」。
    // 批次为空（aTotal = 0）或字段缺失 ⇒ 退回「N 个待处理」，避免「已处理 undefined」/ 0/0。
    const aDone = d.batch_done;
    const aTotal = d.batch_total;
    const hasRatio = Number.isFinite(aDone) && Number.isFinite(aTotal) && aTotal > 0;
    const ratio = `${aDone}/${aTotal}`;
    // **统计作用域**（后端 `scope` 字段，迁移 0054 配套）：admin = 全库任务、其他账号 = 我的任务。
    // ⚠️ 用户要求**必须显式写出来** —— 否则两个账号同时重洗时，先提交的人会把**对方**的批次
    //    数字当成自己的（实测：甲提交 3 条、乙提交 2 条 ⇒ 甲看到 2/2）。
    // 字段缺失时不加标签，避免出现"（undefined）"。
    const hasScope = d.scope === "all" || d.scope === "mine";
    const scopeTag = hasScope ? `（${d.scope === "all" ? "全库" : "我的"}）` : "";
    const scopeTip = hasScope ? (d.scope === "all" ? "全库任务" : "我的任务") : "";
    // 「本次入库 N 块」= **本批次中已完成任务**的附件块数（后端 `batch_chunks`，与 `batch_done` 同源）。
    // ⚠️ 原用 `chunks_total`（**全库裸计数**、无任何过滤）⇒ 与同行的「需处理 2」不同层级（量级差可
    //    很悬殊，会被读成"这次要处理 1163 块"），且不按可见范围过滤 ⇒ 普通用户看到的是**别人文件**
    //    的块数（当时靠"只给 admin 显示"遮住，属遮住而非修好）。2026-09-18 改名 + 改批次口径。
    // 批次口径**天然随 `scope` 隔离**（后端已按入队人过滤）⇒ 不再需要按 admin 屏蔽。
    // 字段缺失或为 0 时不显示该段（避免「本次入库 undefined 块」）。
    const batchChunks = d.batch_chunks;
    // 文案随视角微调（admin 与普通用户要有区分）：admin 的"最近批次"是**全库最近一批**
    // （可能是**别人**提交的）⇒ 用「本批」，避免被读成"我这次提交的"；普通用户看的就是
    // 自己那次提交 ⇒ 用「本次」。
    const chunksWord = d.scope === "all" ? "本批" : "本次";
    const chunksBit = (Number.isFinite(batchChunks) && batchChunks > 0)
      ? ` · <span class="ip-dim">${chunksWord}入库 ${batchChunks} 块</span>` : "";

    // 本批**降级**数（D3b，2026-09-21）：回答「我这次提交的这批**质量**怎么样」。
    // ⚠️ 与「已处理 a / 需处理 b」**正交、不相加**：降级附件的状态**仍是 `done`**
    //    （已经计在分子里了）⇒ 文案必须写「**其中** N 个降级」；写成「另有 N 个」是**错的**。
    // ⚠️ 蓝底上只能用 `.ip-warn`（浅琥珀）：`.muted`（灰）与 `u-cbad`（红）在蓝底上对比度
    //    约 1.6~1.9:1，糊成一团（本文件顶部那条文案纪律，勿破例）。
    // ⚠️ 字段缺失或为 0 ⇒ 不显示（避免出现「其中 undefined 个降级」）。
    const batchDegraded = d.batch_degraded;
    const degradedBit = (Number.isFinite(batchDegraded) && batchDegraded > 0)
      ? ` · <span class="ip-warn">其中 ${batchDegraded} 个降级</span>` : "";

    if (busy > 0) {
      _shownDone = false;
      el.classList.remove("hidden");
      el.innerHTML = (hasRatio
        ? `⏳ 向量化中${scopeTag}：已处理 <b>${aDone}</b> / 需处理 <b>${aTotal}</b>`
        : `⏳ 向量化中${scopeTag}：<b>${busy}</b> 个待处理`)
        + degradedBit + chunksBit;
      el.title = hasRatio
        ? `${scopeTip}：共 ${aTotal} 个，已处理 ${aDone} 个（含未抽取与失败）` : "";
      return;
    }

    if (failed > 0 || delayed > 0) {
      // 失败需人工关注、退避等待会自行重试 ⇒ 常驻提示（不自动隐藏）。
      // ⚠️ 本分支必须排在「已完成」之前：否则「部分失败 + 部分完成」会被误报成全部完成。
      el.classList.remove("hidden");
      const parts = [];
      if (failed > 0) {
        parts.push(`<span class="ip-warn">⚠️ 向量化失败 ${failed} 个${scopeTag}</span>`);
      }
      if (delayed > 0) parts.push(`<span class="ip-dim">${delayed} 个等待重试</span>`);
      if (hasRatio) parts.push(`<span class="ip-dim">已处理 ${aDone} / 需处理 ${aTotal}</span>`);
      el.innerHTML = parts.join(" · ");
      el.title = "向量化依赖 embedding 服务（系统设置 → embedding 服务）"
        + (failed > 0 ? "；失败的附件可在其详情处重试" : "");
      _schedule(POLL_IDLE_MS);
      return;
    }

    // 无未收尾 ⇒ 若刚从「有未收尾」变为收尾，短暂提示「已完成」再隐藏
    if (_lastOpen > 0 && !_shownDone) {
      _shownDone = true;
      el.classList.remove("hidden");
      // 全部处理完 ⇒ a 必然等于 b，这里把比值显式写出来（用户口径：完成时 a=b）
      el.innerHTML = (hasRatio
        ? `✅ 向量化完成${scopeTag}：已处理 <b>${aDone}</b> / 需处理 <b>${aTotal}</b>`
        : `✅ 向量化完成${scopeTag}`)
        + degradedBit   // ⭐ 收尾这一刻最该看到「这批质量如何」——降级不失败，只有这里说得出
        + chunksBit;   // 与处理中分支同一口径、同一文案（批次块数）
      el.title = hasRatio ? `${scopeTip} ${ratio} 已全部处理完` : "";
      if (_timer) clearTimeout(_timer);
      _timer = setTimeout(() => { _timer = null; _hide(); _schedule(POLL_IDLE_MS); }, DONE_SHOW_MS);
      return;
    }

    // 未启用 embedding：只在配置缺失时提示一次，避免刷屏式打扰
    if (d.embedding_enabled === false) {
      el.classList.remove("hidden");
      el.innerHTML = `<span class="ip-dim">向量化未启用</span>`;
      el.title = "可在「系统设置 → embedding 服务」中开启";
      _schedule(POLL_IDLE_MS);
      return;
    }

    _hide();
    _schedule(POLL_IDLE_MS);
  }

  /** 拉一次进度并渲染（并发去重；**失败静默** —— 提示性功能不该弹错误打扰用户）。 */
  async function refresh() {
    if (_inflight) return;
    // 未登录 / 未进主界面时不打扰
    if (!global.A || !global.A.token) { _hide(); return; }
    _inflight = true;
    try {
      const d = await api("/ingest/progress");
      const busy = (d.pending || 0) + (d.processing || 0);
      _render(d);
      _lastOpen = busy + (d.delayed || 0) + (d.failed || 0);
      // 有活动 ⇒ 快轮询；等待重试/空闲 ⇒ 由 _render 内部安排低频探测
      if (busy > 0) _schedule(POLL_ACTIVE_MS);
    } catch (e) {
      // 静默：进度提示失败不影响任何业务操作（避免网络抖动时反复弹 toast）
      console.warn("进度拉取失败", e);
      _schedule(POLL_IDLE_MS);
    } finally {
      _inflight = false;
    }
  }

  /** 外部触发（上传成功后立即调用，让进度立刻出现）。 */
  function kick() {
    if (_timer) { clearTimeout(_timer); _timer = null; }
    refresh();
  }

  /** 登录/进入主界面后启动（幂等）。 */
  function start() {
    _lastOpen = 0;
    _shownDone = false;
    refresh();
  }

  /** 登出时清理（避免带着无效 token 空转）。 */
  function stop() {
    if (_timer) { clearTimeout(_timer); _timer = null; }
    _lastOpen = 0;
    _hide();
  }

  // 页面重新可见时立刻刷新（切回标签页即见最新进度）
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });

  global.IngestProgress = { start, stop, kick, refresh };
})(window);
