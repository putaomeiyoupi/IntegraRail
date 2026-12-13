"""清洗管线 schema —— 进度 / 文件 / 重建（R-0336 4C：从 ingest.py 按域拆出）。"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class WorkerHealthOut(BaseModel):
    """清洗 worker 的存活快照（P4，2026-09-20）。

    ⚠️ **为什么必须对外暴露**：worker 是**独立进程**后，「它死了」对 web 侧完全不可见 ——
    用户看到「上传成功、排队中」然后**永远不动**（又一类静默失败）。
    ⚠️ 判据必须是**心跳新鲜度**，**不能**是"有没有 pending 任务"：
    空闲时队列本来就没有任务，用任务数判会**假报死**（"服务好好的却提示未运行"）。
    """

    alive: bool = Field(description="心跳新鲜且未处于 stopped ⇒ True")
    state: Optional[str] = Field(
        default=None,
        description='worker 自报状态："starting"|"idle"|"busy"|"blocked"|"stopped"；无心跳 ⇒ null',
    )
    detail: Optional[str] = Field(
        default=None, description='state="blocked" 时的**原因**（供界面给"怎么办"）'
    )
    age_seconds: Optional[float] = Field(default=None, description="心跳距今秒数；无心跳 ⇒ null")
    in_process: Optional[bool] = Field(
        default=None, description="True ⇒ worker 跑在 **web 进程内**（in-process 形态）"
    )


class IngestProgressOut(BaseModel):
    """向量化进度（前端标题栏轮询；**轻量聚合**，不发外部请求）。"""

    pending: int = Field(description="待处理**且已到执行时刻**（真正排队中的）")
    processing: int = Field(description="正在处理")
    #: ⚠️ 与 pending **互斥**：这些任务处于重试退避期（`next_run_at` 在未来），
    #: 此刻**不会**被 worker 抢占。分开计数是为了让前端区分「正在算」与「在等重试」——
    #: 若混入 pending，一次失败重试就会让标题栏常驻「向量化中」，掩盖真实状态。
    delayed: int = Field(default=0, description="退避等待中（已排期、尚未到执行时刻）")
    failed: int = Field(description="已失败（需人工关注）")
    done: int = Field(description="已完成总数（含 skipped）")
    #: 标题栏「已处理 a / 需处理 b」的分子分母 —— **本次批次口径**（2026-09-18 定稿）。
    #: ⚠️ 三条口径**故意并存、各有归属，勿互相替代**：
    #:   · `done` = `ingest_jobs` **全部行**数（按入队次数累积，只表达"后台一共干完多少活"）；
    #:   · `batch_done` / `batch_total` = **最近一次入队批次**（标题栏用，见下）；
    #:   · 全库「几个文件已清洗」= 附件当前状态，归**「清洗状态」页**（`GET /ingest/files`），
    #:     **不要**搬到这里来（用户明确要求标题栏只反映"我这次提交的那几个"）。
    #:
    #: 「本次批次」= **最近一次入队事务**写入的那组任务：`created_at` 用 Postgres `now()`
    #: （**事务时间**）⇒ 一次提交里的 N 条共享**同一时间戳**。实测一次重洗 2 个文件得到
    #: `created_at` 相同、`count = 2` 的一组，故取 `max(created_at)` 即可精确圈定。
    #: 这也天然覆盖"一次多文件上传"（上传路径用 `add_all`，同事务 ⇒ 同时间戳）。
    batch_total: int = Field(default=0, description="最近一次入队批次的任务数（标题栏「需处理」= 分母）")
    batch_done: int = Field(default=0, description="该批次中已 `done` 的任务数（标题栏「已处理」= 分子）")
    #: 本批中**发生降级**的附件数（`D3b`，2026-09-21）—— 判据与「清洗状态」页**同源**
    #: （`notes.is_degraded`：`clean_status='done'` **且** `clean_note` 非空）。
    #: ⚠️ 与 `batch_done` **正交**，**不相加**：降级附件的状态仍是 `done` ⇒ 已经计在
    #: `batch_done` 里了。前端文案必须写成「其中 N 个降级」而不是「另有 N 个」。
    #: ⚠️ 它回答的是「我这次提交的这批**质量**如何」—— 降级**不改变状态**、也不失败，
    #: 只看 `batch_done`/`failed` 永远发现不了（这正是 T2/D27 那条线要解决的事）。
    batch_degraded: int = Field(default=0, description="该批次中发生降级的附件数（与 batch_done 正交）")
    #: 本响应的**统计作用域**（2026-09-18 增）：
    #:   · ``"all"``  = 全库任务（**admin**：`user:manage`）；
    #:   · ``"mine"`` = 仅当前用户**入队**的任务（其他账号）。
    #: 前端**必须**据它区分文案（「全库」/「我的」）—— 否则两个账号同时重洗时，
    #: 先提交的人会把对方的数字当成自己的（实测过：甲 3 条 / 乙 2 条 ⇒ 甲看到 2/2）。
    scope: str = Field(default="mine", description='统计作用域："all"（全库，admin）| "mine"（我的）')
    #: 本次批次中**已完成**任务的附件 → 其当前清洗块数之和。与 `batch_done` **同批次同源**，
    #: 供标题栏显示「本次入库 N 块」。
    #: ⚠️ **不是全库块数**。历史遗留问题（2026-09-18 修正）：本字段原为
    #: `chunks_total = count(*) from attachment_clean_chunks`（**全库裸计数、无任何过滤**），
    #: 与同行的 `已处理 a/b`（本次批次）**不在同一层级** —— 量级差悬殊（如「需处理 2」旁边写
    #: 「已入库 1163 块」），极易被误读成"这次要处理 1163 块"；且它不按用户可见范围过滤，
    #: 普通用户会看到别人文件的块数。故改名为 `batch_chunks` 并改为批次口径。
    #: 「库里有 N 块」属 `GET /ingest/files` 的 `chunks_total`（**可见范围**口径）—— 两者
    #: **同名不同义**的隐患已随本次改名消除（本端点不再提供全库块数）。
    batch_chunks: int = Field(
        default=0, description="本次批次已入库的清洗块数（只算该批次中已完成任务的附件）"
    )
    #: 队列中最久等待秒数（借鉴 pgqueuer 的「Time in Queue」指标，供运维发现积压）
    oldest_pending_seconds: Optional[float] = Field(default=None)
    #: 是否有活动任务 —— 前端据此决定**继续轮询还是停下**（空闲时不打扰服务端）。
    #: 只算「可立即执行的」：`delayed` 不计入，否则等待期会一直转圈。
    active: bool = Field(description="pending + processing > 0（不含 delayed）")
    #: embedding 是否已启用/就绪（未就绪时前端可给出提示而非一直转圈）
    embedding_enabled: bool = Field(default=True)
    #: **清洗 worker 的存活快照**（P4，2026-09-20）。
    #: ⚠️ 前端标题栏据此把**进度换成异常提示**（正常仍显进度）—— 见
    #: `frontend/js/ingest_progress.js` 的**最高优先级分支**。
    #: ``None`` = 后端未提供（旧版本）⇒ 前端**不显示**异常提示（宁可漏报，不可假报）。
    worker: Optional[WorkerHealthOut] = Field(default=None)


class VectorFingerprintOut(BaseModel):
    """库内向量的**指纹**（迁移 0055）—— 判断「是否需要因换模型而重洗」。

    ⚠️ 这是**块级统计**（按 `attachment_clean_chunks.embedding_model` 聚合），不是单个全局标记：
    系统允许**单文件重新清洗** ⇒ 存在「部分块是新模型、部分是老模型」的混合态，
    全局标记在这种情形下必然撒谎（见 `app/ingest/fingerprint.py` 的说明）。
    """

    #: 当前配置的 embedding 模型 —— 全部分子的对照基线
    current_model: str
    #: 库内实际出现的模型（去重、排序）；空列表 = 一块向量都没有或全部指纹未知
    models: list[str] = Field(default_factory=list)
    #: **有向量**的块数（`embedding IS NOT NULL`）
    embedded_chunks: int = 0
    #: 有向量但**模型未知**的块数（指纹功能上线前入库的老块）⇒ 保守视为可能过期
    unknown_chunks: int = 0
    #: 块总数（含未编码/无向量的块）
    total_chunks: int = 0
    #: 需要重算的块数 = 模型未知 + 模型与当前配置不一致
    stale_chunks: int = 0
    #: 是否需要重洗（= `stale_chunks > 0`）；一块向量都没有时为 `False`
    stale: bool = False


class IngestFileItem(BaseModel):
    """「清洗状态」页的单行（2026-09-18 新增）。

    ⚠️ **只会出现当前用户可见范围内的附件** —— 可见性口径与文件列表**同源**
    （`routers/attachments.py::_can_read_attachment`）。看不到的附件既不进 ``items``，
    也**不计入** ``summary``：否则等于泄露「不可见文件里有 N 个失败」。

    ``chunks`` 是该附件当前已入库的清洗块数（0 = 没有任何可检索内容，
    常见于 ``skipped`` / 尚未清洗）。
    """

    id: int
    original_name: Optional[str] = None
    #: 归属类型（`library` = 资料库；业务附件为 `supply_shipment` / `purchase_arrival` 等）
    owner_type: str
    #: `pending` / `processing` / `done` / `failed` / `skipped`
    clean_status: str
    clean_error: Optional[str] = None
    #: **非致命降级说明**（2026-09-19 T2）：清洗成功但过程中发生降级时的说明。
    #: 2026-09-20（D17）起**已扩为全链路上报** —— OCR（超时/超护栏/引擎缺失/像素超限/
    #: 解压炸弹/识别异常/预处理回退）、扫描件 PDF 只 OCR 前 N 页、表格结构化真失败、
    #: 图生文失败、抽取配置解析失败，**不止** VLM 转写。真源 `app/ingest/notes.py`。
    #: ⚠️ 与 `clean_error` **严格分开**：后者是"清洗**失败**原因"。
    clean_note: Optional[str] = None
    #: **是否降级**（2026-09-20 `D27` 新增）= `clean_status == "done" and clean_note 非空`。
    #: ⚠️ **由后端判、前端只读**：判据只此一处（`routers/ingest.py::_is_degraded`），
    #: 前端不得自己拿 `clean_note` 复推 —— 否则两端口径必然漂移（本项目已多次栽在此）。
    degraded: bool = False
    #: **清洗过程明细**（2026-09-20，`D20a`）——「这个文件到底怎么清洗的」，供用户判断
    #: 是否值得重洗。键名稳定（前端按名字渲染）：`raw_chars`（抽取字符数）/ `chunks`（切块数）
    #: / `headers_removed` / `pii_<种类>` / `dup_paragraphs`。
    #: ⚠️ 库里存的是 **JSON 文本**（与 `attachment_clean_chunks.meta_json` 同构），
    #: **API 层负责反序列化成对象** —— 若把 JSON 字符串直接给前端，等于把"存储格式"
    #: 泄漏成"接口契约"，日后改存储（TEXT→JSONB）就会连带破坏前端。
    #: ⚠️ 脏数据/解析失败 ⇒ `None`，**绝不 500**（本端点是列表端点，一次返回数百条,
    #: 一个附件的坏元数据不该打掉整页）。
    #: ⚠️ 未清洗过（`pending` / `processing`）或清洗失败时为 `None` —— 前端应据此显示"暂无明细"，
    #: 而不是把 `0 字符` 当成事实（**"没有数据"与"数据是 0"语义不同**）。
    clean_detail: Optional[dict] = None
    chunks: int = 0
    created_at: datetime
    #: 当前用户能否对该附件执行「重新清洗」（写权限）—— 前端据此禁用复选框，
    #: 避免「勾完才吃 403」。
    can_write: bool = False


class IngestFilesOut(BaseModel):
    """「清洗状态」页的**可见范围**汇总 + 明细。

    ⚠️ ``summary`` / ``chunks_total`` / ``total_visible`` **全部按可见范围计算**，
    不是全库口径（标题栏用的 `GET /ingest/progress` 只统计**本次批次** —— 它的 `batch_chunks`
    是批次口径，两者**不要混用**；同名 `chunks_total` 仅存在于本模型）。
    """

    #: 各状态计数：`pending` / `processing` / `done` / `failed` / `skipped`
    summary: dict[str, int] = Field(default_factory=dict)
    #: ⚠️ **降级附件数**（2026-09-20 `D27` 新增）**刻意放在顶层、不放进 `summary`**：
    #: `summary` 是**互斥**的状态分区（各键之和恒等于 `total_visible`，有契约用例钉住），
    #: 而"降级"是**正交**维度 —— 它的成员 `clean_status` 仍是 `done`，塞进 `summary`
    #: 会把同一个附件数两遍、破坏"之和 == 总数"这条不变量。口径 = 可见范围内
    #: 「`done` 且有 `clean_note`」的附件数（与 `items[].degraded` 同一判据）。
    #: 前端汇总条用它（**不随 `status` 筛选变化**，故默认视图下也看得见）。
    degraded_total: int = 0
    #: 可见附件的清洗块总数
    chunks_total: int = 0
    #: 可见附件总数
    total_visible: int = 0
    #: 可见附件数超过上限而被截断（前端应提示「仅显示前 N 条」）
    truncated: bool = False
    #: **worker 存活快照**（2026-09-20 补；D1 演练暴露的可见性缺口）。
    #: 用途单一但关键：回答本页最刺眼的那句疑问 —— 「**排队中的文件为什么一动不动**」。
    #: ⚠️ 与 `IngestProgressOut.worker` **同源**（都是 `worker.worker_health()`，判据只此一处），
    #: 但**本页确实需要它**：标题栏只给一句结论，而用户在这一页是**逐文件**看状态的，
    #: 「一堆 `pending` 却毫无动静」在这里最容易被误读成"卡死"。
    #: `None` = 旧后端不返回该字段（前端应静默，不要误报「未运行」）。
    worker: Optional[WorkerHealthOut] = None
    items: list[IngestFileItem] = Field(default_factory=list)


class RecleanAllIn(BaseModel):
    """「全量重清洗」请求（`POST /ingest/reclean-all`）。

    ⚠️ ``mode`` 的合法值真源 = ``app/ingest/worker.py::JOB_MODE_*``（路由做校验）；
    此处刻意**不写 Literal 枚举** —— 那会把同一事实复制成两份，将来加第三种粒度必然漏改一处。
    """

    #: 粒度：`full`（全流程，含 OCR，慢）/ `vectors_only`（只重算向量，快）
    mode: str = Field(default="vectors_only", description="full | vectors_only")
    #: 只统计不执行 —— 供界面在二次确认里显示"将影响 N 个附件 / M 块"
    dry_run: bool = Field(default=False, description="true 则只返回影响范围、不入队")


class RecleanAllOut(BaseModel):
    """「全量重清洗」的影响范围与入队结果。"""

    mode: str
    dry_run: bool = False
    #: 目标附件数（`full` = 全部附件；`vectors_only` = 含过期块的附件）
    attachments: int = 0
    #: 目标块数（`full` = 当前块总数；`vectors_only` = **过期块数**）
    chunks: int = 0
    #: 本次入队数（`dry_run=true` 时恒 0）
    queued: int = 0
    #: 因**已有活跃任务**而跳过（幂等命中，不重复入队）
    already_active: int = 0


