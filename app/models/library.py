"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：library

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing import Optional

# pgvector：清洗块向量列类型（app/models/library.py::AttachmentCleanChunk.embedding）。
# 与 PG 端 `CREATE EXTENSION vector` 是两回事；缺包时本模块 import 失败，
# 故 requirements.txt 已正式声明（2026-09-13）。
from pgvector.sqlalchemy import Vector

# 向量维度：与迁移 0050 的 EMBED_DIM、以及所选模型稠密维度一致（bge-m3=1024）。
# ⚠️ 与 app/ingest/embed.py 的实现选择必须同步；改模型需同时改此处 + 0050 迁移 + 重建索引。
EMBED_DIM = 1024

# ------------------------- 通用附件（物资 / 资料库 / 业务归档 等） -------------------------
class Attachment(Base):
    """通用附件表：与业务对象解耦，通过 owner_type + owner_id 关联。

    - owner_type: 业务类型。取值集合见 `routers/attachments.py` 的 `LIB_OWNER_TYPES`
                  （library）与 `ARCHIVE_OWNER_TYPES`（业务附件，归档后可入资料库）。
                  早期的 'project' 已废弃，不要再使用。
    - owner_id:   业务对象主键。
    - category:   业务侧分类（photo/doc/other），仅用于前端图标/分组，不影响存储。
    - storage_key:相对 uploads/ 根的逻辑键（如 'attachments/material/1/uuid.png'）；
                  下载统一走 /uploads/{storage_key}，将来切换对象存储只改 storage 层。
    - original_name / mime_type / size: 元信息（展示与校验）。
    """
    __tablename__ = "attachments"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_type: Mapped[str] = mapped_column(String(40))
    owner_id: Mapped[int] = mapped_column(Integer)
    category: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    storage_key: Mapped[str] = mapped_column(String(400))
    original_name: Mapped[Optional[str]] = mapped_column(String(300), default=None)
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), default=None)
    size: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )
    # 资料库元数据（D-18，2026-09-06）：上传人 + 可编辑标题/描述。列形态与流水表
    # created_by 同款（Integer 不加 FK、可空、index），历史行 NULL 零回归；
    # title/description 仅资料库桶（library/project）有业务语义，业务桶恒 NULL。
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)
    title: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    description: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # D-18 全文检索：可抽取文本类/PDF/OOXML 附件的正文快照（可空；抽取失败或
    # 不可抽取类型为 NULL）。q 搜索 ILIKE 匹配本列；仅入库时抽取一次，PATCH 不更新。
    content_text: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 上传后自动清洗管线（0050，docs/INGEST_CLEANING_PLAN.md）：清洗状态镜像列。
    # 真源是 ingest_jobs 队列表的 status；本两列仅作 UI / MCP 的**只读展示**，
    # 由 worker 在 pipeline 各阶段回写（pending → processing → done / failed）。
    # - clean_status: 'pending' | 'processing' | 'done' | 'failed' | 'skipped'
    # - clean_error:  失败原因（成功/未跑时 NULL）
    # server_default='pending' 与迁移 0050 逐字一致；存量行由 ADD COLUMN 补 'pending'。
    clean_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'"), default="pending", index=True
    )
    clean_error: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # **非致命的降级说明**（2026-09-19 T2 可观测性）：与 `clean_error` **严格分开** ——
    # - `clean_error` = 清洗**失败**原因（且**成功时会被置 None**，见 `pipeline.py`）；
    # - `clean_note`  = 清洗**成功但过程中发生了降级**（目前唯一来源 = VLM 转写
    #   失败/超时/判废 ⇒ 该页回落 OCR 原文）。没有它，用户无法察觉「本该转写的页面
    #   静默变成纯 OCR」（实测一次 VLM 掉线 ⇒ 17/150 张静默降级而任务全"成功"）。
    #   ⚠️ 2026-09-20（D17）起来源已扩为**全链路**（OCR 超时 / 表格结构化失败 / 图生文失败…），
    #   真源 `app/ingest/notes.py`，不再只是 VLM 转写。
    # ⚠️ 清空时机与 `clean_error` 一致：**每次清洗开始时清空**，成功时按需写入。
    clean_note: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # **清洗过程明细**（2026-09-20 D20a）："这个文件到底怎么清洗的"的**结构化摘要**，
    # 供用户判断是否值得重洗。形态 = **JSON 文本**（⚠️ 与 `attachment_clean_chunks.meta_json`
    # 同构，本项目既有 JSON 列都是 TEXT 存 JSON，**刻意不用 JSONB** —— 别引第二套约定）。
    # 内容（键名稳定，前端按名字渲染）：`raw_chars`（抽取字符数）/ `chunks`（切块数）/
    # `headers_removed` / `pii_<种类>` / `dup_paragraphs`（= `clean.CleanResult.stats` 原样透传）。
    # ⚠️ 这些数**此前只进日志**（`pipeline.py` 的 `logger.info`）⇒ 落库是**零新增埋点**。
    # ⚠️ 形态（2026-09-21 D20b 起）：**计数类键平铺在顶层**（`raw_chars` / `chunks` /
    #    `headers_removed` / `pii_*` / `dup_paragraphs`），**路径事实收在 `path` 子键**下
    #    （`extract_path` / `ocr_pages` / `table_struct` / `transcribe` / `vision`，
    #    键名与取值真源 = `app/ingest/trace.py`）。
    #    刻意**嵌套**：路径取值是**字符串**（`pdf_ocr` / `miss`），与"计数"混同一层会让
    #    "哪些是数、哪些是状态"要靠猜；嵌套也让只渲染数值键的前端自然忽略它。
    # ⚠️ 清空时机与 `clean_note` 一致：每次清洗开始时清空。
    clean_detail: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 资料库标签（多对多）：标签树全局共享，文件可挂多个标签；仅 owner_type 在
    # 资料库场景使用（material 等既有附件的 tags 恒为空集，零回归）。
    tags: Mapped[list["LibraryTag"]] = relationship(
        secondary="attachment_tags",
        back_populates="attachments",
        lazy="selectin",
    )
    __table_args__ = (
        Index("ix_attachments_owner", "owner_type", "owner_id"),
    )


# ------------------------- 资料库标签树（全局共享，多对多关联文件） -------------------------
class LibraryTag(Base):
    """资料库标签：树形组织（单亲，parent_id 自引用），全局共享，支持多棵树。

    语义（2026-09-05 用户多轮收敛）：
    - 「树」= 一个顶级节点（parent_id IS NULL）及其全部子孙；系统可有多棵树，
      每棵树的顶层即其根（根标签）。例：项目树（叶子=各项目）、资料类别树。
    - 每棵树由根标签的 exclusive 字段声明是否**互斥（单选）**：exclusive=true
      表示一个文件在该树内至多贴 1 个标签（后贴替换旧贴）；false 表示可跨分支
      并存（同一条祖先链仍只保留最深——由 API 层校验禁止祖先+后代并存）。
    - 一个文件可挂多个标签（跨树/跨分支组合）；允许贴中间层标签（检索父标签
      命中其全部子孙——继承语义），UI 仅作「叶子=项目」引导，不硬性禁止。
    - 唯一约束 (parent_id, name)：同父不重名，跨父可同名。
    - level / root 关系由 API 层按父级推导（1 起），不落库（树规模小）。
    """
    __tablename__ = "library_tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[Optional[int]] = mapped_column(  # 父标签 id；NULL=顶级（该树之根）
        ForeignKey("library_tags.id", name="fk_library_tags_parent_id",
                   ondelete="RESTRICT"), index=True, default=None)
    name: Mapped[str] = mapped_column(String(80), index=True)
    exclusive: Mapped[bool] = mapped_column(  # 树级互斥（仅根节点有意义）：该树内文件是否单选
        Boolean, nullable=False, server_default=text("false"), default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )
    # ⚠️ lazy="raise"（2026-09-10 定 `lazy="noload"`；2026-12-22 SQLAlchemy 2.1 弃用 noload
    #   ——「返回 None 产生错误结果」，改 `lazy="raise"` 显式禁止加载/访问）：
    #   本集合**全仓无读用点**（已核：无任何 `tag.attachments` 访问；标签下的文件数走
    #   `AttachmentTag` GROUP BY 聚合，见 routers/library_tags.py `_tree_view`）。
    #   此前与 `Attachment.tags` 构成**双向 lazy="selectin"**：任何 `select(LibraryTag)`
    #   都会额外触发一条 JOIN attachment_tags 的全量查询（含未请求的关联行）。
    #   `lazy="raise"` 从**模型层**一次性关掉（不加载；若误访问直接抛 InvalidRequestError），
    #   使所有装载点（library_tags / attachments / mcp / system_trees / archive_tags /
    #   library_acl）都受益，也防止将来新增装载点重犯。
    #   需要按标签取文件时请显式 JOIN AttachmentTag，勿改回 selectin。
    attachments: Mapped[list["Attachment"]] = relationship(
        secondary="attachment_tags",
        back_populates="tags",
        lazy="raise",
    )
    __table_args__ = (
        UniqueConstraint("parent_id", "name", name="uq_library_tags_parent_name"),
    )


class AttachmentTag(Base):
    """文件-标签多对多关联表。

    - attachment_id ON DELETE CASCADE：附件删除自动清关联（无孤儿）。
    - tag_id ON DELETE RESTRICT：有文件挂载的标签不可删（防悬空引用），
      与 API 层「删除有挂载的标签返回 400」守卫互为兜底。
    - 联合主键 (attachment_id, tag_id) 天然去重（同一文件同一标签只挂一次）。
    """
    __tablename__ = "attachment_tags"

    attachment_id: Mapped[int] = mapped_column(
        ForeignKey("attachments.id", name="fk_attachment_tags_attachment_id",
                   ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("library_tags.id", name="fk_attachment_tags_tag_id",
                   ondelete="RESTRICT"), primary_key=True)
    __table_args__ = (
        Index("ix_attachment_tags_tag_id", "tag_id"),
    )


class UserLibraryPermission(Base):
    """资料库标签级权限行：某用户在某标签上的读/写授权（2026-09-05 标签 ACL 收敛）。

    语义（用户拍板：任意节点+子孙作用域 / 文件所有标签须通过 / 读写分开）：
    - **作用域 = 子树**：授权挂到任意标签节点，覆盖该节点及其全部子孙（与文件浏览
      按父标签继承检索的口径一致）。例：给「线路A」授权 → 其下各项目叶子全含。
    - **access**：'read'= 该子树内文件可见/预览/下载；'write'= 上传到该范围、改/删文件
      标签、以及在该子树内管理标签（建子/改名/删除）。
    - **文件判定（所有标签须通过）**：文件每个标签都须对用户放行才可见/可改；无标签的
      文件不参与判定（保持开放，兼容历史）。
    - **树级开关**：某树内只要出现任何授权行 → 该树即进入「授权白名单」模式（未配置
      授权的树保持现状：有全局 library:read/write 即可访问），保证零配置零影响。
    - 仅存 grant（开通范围），收回 = 删行；不留 deny（范围收窄由「未授权即不可见」
      表达，v1 不引入 deny 的复杂性）。super-admin 恒直通。
    - 行级 `updated_at` 保留便于审计对账；审计明细走 library_permission_audit。

    ⚠️ **外键一律显式 `name=`，且必须与迁移 `0033` 逐字一致**（`fk_ulp_user_id` /
    `fk_ulp_tag_id` / `fk_ulp_granted_by`）。理由：本项目存在「迁移链」与
    「ORM 元数据」两份声明；DB 端约束**不会**按 `__tablename__` 自动
    派生命名约定 —— 只写 `ForeignKey("users.id")` 时 autogenerate 会走 PostgreSQL 的
    默认命名（`user_library_permission_user_id_fkey`），而迁移侧写的是 `fk_ulp_user_id`，
    两边就此产出**同名约束的两个不同名字**（D1 对账实测，见
    `docs/d1_schema_reconcile_2026-09-11.md` §3-①-2）。语义虽相同，但会让
    `alembic check` 会报约束漂移、`op.drop_constraint("fk_ulp_user_id", ...)` 也会找不到。
    同类已命名的表：`user_project_permission`(`fk_upp_*`)、
    `commissioning_permission_audit`(`fk_cpa_*`)。
    """
    __tablename__ = "user_library_permission"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_ulp_user_id", ondelete="CASCADE"), index=True
    )
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("library_tags.id", name="fk_ulp_tag_id",
                   ondelete="RESTRICT"), index=True
    )
    access: Mapped[str] = mapped_column(String(8), default="read")  # 'read' | 'write'
    granted_by: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_ulp_granted_by"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        # 同一用户在同一标签上的同一种操作只允许一行（重复授权 = 幂等 no-op）。
        UniqueConstraint("user_id", "tag_id", "access", name="uq_ulp_triple"),
        CheckConstraint("access IN ('read', 'write')", name="ck_ulp_access"),
    )


class LibraryPermissionAudit(Base):
    """资料库标签级权限变更审计：grant / revoke / clear_all 全程留痕。

    - tag_id 刻意**不建 FK**（合同审计同款策略）：标签删除后历史审计仍可读，
      不会因标签被清而丢操作痕迹。
    - append-only：只 insert，无更新/删除端点。
    """
    __tablename__ = "library_permission_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_lpa_actor"))
    target_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_lpa_target"))
    tag_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)  # clear_all 时为 None
    access: Mapped[Optional[str]] = mapped_column(String(8), default=None)  # 'read' | 'write'
    action: Mapped[str] = mapped_column(String(20))  # 'grant' | 'revoke' | 'clear_all'
    source: Mapped[Optional[str]] = mapped_column(String(20), default="matrix")  # 'matrix' | 'api'
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("action IN ('grant', 'revoke', 'clear_all')", name="ck_lpa_action"),
        CheckConstraint("source IN ('matrix', 'api')", name="ck_lpa_source"),
        CheckConstraint("access IS NULL OR access IN ('read', 'write')", name="ck_lpa_access"),
    )


# ------------------------- 上传后自动清洗管线（0050，docs/INGEST_CLEANING_PLAN.md） -------------------------
class IngestJob(Base):
    """清洗任务队列表：独立 worker 轮询抢占（``SELECT ... FOR UPDATE SKIP LOCKED``）。

    为什么用队列表而非仅 ``attachments.clean_status`` 列：worker 需要「抢占 + 重试
    + 失败归因」语义，SKIP LOCKED 天然支持多 worker 并发且不重复处理；
    ``attachments.clean_status`` 仅作状态镜像，供 UI / MCP 展示。

    流转：``pending`` →（被 worker 抢占）``processing`` → ``done``；
    失败则 ``attempts+1``，未超阈值**按指数退避**回 ``pending`` 重试（见 ``next_run_at``），
    超阈值置 ``failed`` 并写 ``error``。

    另外两条**必须由 worker 实现**的兜底（据 2026-09-17 调研，见
    ``deliverables/2026-09-17-ingest管线前置调研-可移植做法与源码位置.md`` §九）：
      - **启动时立即回收**：把 ``worker`` 属于本机且仍为 ``processing`` 的任务置回 ``pending``
        —— 刚重启的进程不可能还有活 worker，故这些必是死任务（零等待，不依赖超时）；
      - **运行期超时回收**：``processing`` 且 ``started_at`` 超时（15 分钟）的任务回收为
        ``pending`` —— 兜住「worker 卡死但进程还活着」与其它实例崩溃。
    两者叠加**优雅停机**（shutdown 段等当前任务跑完）⇒ 正常重启**零重跑**。

    - attachment_id ON DELETE CASCADE：附件删除自动清任务（无孤儿）。
    - 入队点：``routers/attachments.py`` 上传循环内与 ``db.add(att)`` **同一事务**提交，
      杜绝孤儿（见方案文档 §3）。
    """
    __tablename__ = "ingest_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    attachment_id: Mapped[int] = mapped_column(
        ForeignKey("attachments.id", name="fk_ingest_jobs_attachment_id",
                   ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'"), default="pending"
    )
    #: **任务粒度**（迁移 0056）：
    #: - ``full``（默认）= 走完整管线 ``extract → clean → chunk → embed``；
    #: - ``vectors_only`` = **只重算向量**（读回**已有**块重新编码，文本一字不变）——
    #:   仅换 embedding 模型时用，跳过 OCR/解析，快得多。
    #: ⚠️ 存量行由 server_default 补齐为 ``full``，语义正确（迁移前的任务都是全流程）。
    #: 常量真源见 ``app/ingest/worker.py::JOB_MODE_*`` —— **勿在此硬编码字符串**。
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'full'"), default="full"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    error: Mapped[Optional[str]] = mapped_column(Text, default=None)
    worker: Mapped[Optional[str]] = mapped_column(String(64), default=None)  # 抢占者标识（主机名/PID）
    # 退避调度时刻（2026-09-17 增，据 pgqueuer 的 `execute_after` 做法，见调研 §九）：
    #   NULL = **立即可跑**；失败回 pending 时置为 `now() + 指数退避`
    #   ⇒ 取任务 SQL 必须带条件 `(next_run_at IS NULL OR next_run_at <= now())`。
    # ⚠️ 刻意**不给 server_default**：NULL 才是「立即可跑」的准确语义；
    #    若默认 now()，新建任务会被写成「已在过去」，语义含混且难以区分「已排期」与「未排期」。
    next_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    #: **入队时的操作人**（`users.id`；2026-09-18 增，迁移 0054）。
    #: 用途只有一个：让「向量化进度」能按人过滤（admin 看全库，其他人只看自己入的队）。
    #: ⚠️ **不要**改用 `attachments.created_by` —— 那是「谁上传的文件」，
    #:    重洗别人的文件时它会指错人（详见迁移 0054 docstring）。
    #: ⚠️ **刻意可空、无 FK**：与 `attachments.created_by` 同构；用户被删时队列**不应**级联删除
    #:    （任务还得跑完），存量行为 NULL ⇒ 老任务不算任何人的「我的任务」。
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #: **批次标识**（2026-09-20 迁移 `0058`；`D26`）—— 一次**用户动作**（一次上传 / 一次单条重洗 /
    #: 一次批量重洗 / 一次全量重洗）入队的**全部任务共享同一个 UUID**。
    #: 用途只有一个：让「向量化进度」的批次口径（`batch_total` / `batch_done` / `batch_chunks`）
    #: **不再依赖「同事务 ⇒ 同 `created_at`」这一隐含假设**。
    #: ⚠️ 为什么必须显式化：前者在**批量重洗**路径上成立（一次事务 + `add_all`），
    #:    但**上传路径是逐文件发请求**（`frontend/js/library_upload.js`）⇒ 一次选 N 个文件
    #:    会产生 N 个独立事务、N 个"批"，标题栏分母恒为 1。显式批号与"前端怎么发请求"解耦。
    #: ⚠️ **列仍可空，但已无合法 NULL 状态**：2026-11-09 删除了读侧「NULL 回落
    #:    `created_at == max(created_at)`」的历史分支。所有入队点都由 AST 守卫
    #:    （`test_all_enqueue_points_pass_batch_id`）强制传 `batch_id=`。
    #:    列的可空性是 0058 迁移留下的，改 NOT NULL 属 schema 变更，随迁移链压平一并处理。
    #: ⚠️ 长度 36 = 标准 UUID 字符串（`uuid4()` 带连字符）—— **刻意不用 hex(32)**：
    #:    该值会在日志/界面里被人眼比对，连字符能显著降低看错概率。
    batch_id: Mapped[Optional[str]] = mapped_column(
        String(36), default=None, index=True
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)

    __table_args__ = (
        # 🔴 P2 索引（审计 2026-10-02 的 P2 清单 / 迁移 0070）：worker 的**最热查询**
        # （`worker.py::_claim_batch` / `_has_pending`）是
        #   WHERE status='pending' AND (next_run_at IS NULL OR next_run_at <= now())
        #   ORDER BY created_at LIMIT n FOR UPDATE SKIP LOCKED
        # 而本表此前**只有 2 个索引**（attachment_id / batch_id）⇒ 过滤列 status /
        # next_run_at 与排序列 created_at **三列均无索引** ⇒ 队列积压到数千行后
        # 每次抢占退化为全表 Seq Scan + Sort（worker 是长驻进程、抢占频率高）。
        #
        # ⚠️ 用**部分索引**（postgresql_where）而非全列复合索引：状态机有
        #   pending/processing/done/failed 四态，而热查询**只关心 pending**。
        # 🔴 **列序由 EXPLAIN 实测确定（迁移 0070 docstring 有对照表），不是推测**：
        #   首版写成 `(next_run_at, created_at)` ⇒ 规划器**根本不用**（8 万行 pending 下
        #   仍 Seq Scan + Sort）。原因是 pending 行的 `next_run_at` 几乎全 NULL（未排期），
        #   索引首列大量重复 ⇒ btree 提供不了有序性 ⇒ PG 认为「反正要 Sort」。
        #   排序列 `created_at` 放首位才能让 `ORDER BY created_at LIMIT n` 走索引有序性
        #   （实测 Index Scan，**Sort 节点消失**）。`next_run_at` 退化为 Filter 即可。
        # ⚠️ 部分索引的谓词必须与 `worker._pending_cond()` 的**字面值**一致；
        #   改状态名时这里要同步改，否则索引静默失效（谓词不匹配 ⇒ 优化器直接不用它）。
            Index(
                "ix_ingest_jobs_pending",
                "created_at",
                postgresql_where=text("status = 'pending'"),
            ),
            # 🔴 审计 P6 A-4（迁移 0072）：「同一附件至多一个**活跃**任务」下沉为
            #   **部分唯一索引**。`_reclean_core`（att_reclean.py，R-0338 拆出）是「先查后插」，
            #   并发点击会为同一附件插**两条** pending ⇒ worker 重复清洗同一附件。
            # ⚠️ 必须是**部分**索引（`WHERE status IN ('pending','processing')`）：
            #   「至多一个」只约束活跃态；done/failed 的历史行**必须允许重复**
            #   （同一附件被重洗多次是正常业务，`reclean` 端点就是干这个的）
            #   ⇒ 若建成 UNIQUE(attachment_id)，第二次重洗会因历史行而**永远失败**。
            # ⚠️ 谓词字面值须与迁移 0072 一致（同 ix_ingest_jobs_pending 的纪律）。
            Index(
                "uq_ingest_jobs_active_attachment",
                "attachment_id",
                unique=True,
                postgresql_where=text("status IN ('pending', 'processing')"),
            ),
        )


class AttachmentCleanChunk(Base):
    """清洗后的文本块（混合切分产物 + 向量）。

    - ``seq`` 在单个附件内自增，与 ``attachment_id`` 构成唯一约束（重传时先删后插，
      行数稳定 = 幂等）。
    - ``heading_path``：标题面包屑（如「第一章 > 1.2 付款条款」），供检索结果展示与
      上下文补全；无结构文档为 NULL。
    - ``meta_json``：块级元信息的 JSON 文本快照。**现有键**（2026-09-21 F5a）：
      ``block_type``（``paragraph`` / ``list`` / ``table``，取值真源 ``ingest/chunk.py::BLOCK_*``）、
      ``is_table``（与 ``block_type == "table"`` 恒等），含图生文描述时另有
      ``source="vision"`` + ``model``。读取侧统一走 ``chunk.parse_block_meta``。
      ⚠️ **没有页号 / 坐标** —— 几何信息在**抽取阶段**就丢了（切块发生在清洗后的纯文本上），
      那是 `bbox` 做不了的原因（另立 F5b），别把这里当"迟早会有坐标"的承诺。
    - ``embedding``：**pgvector** 向量列（维度与所选 embedding 模型一致，
      bge-m3 = 1024）。依赖 PG 端 ``vector`` 扩展（迁移 0050 首句即
      ``CREATE EXTENSION IF NOT EXISTS vector``）。
      ⚠️ 向量必须在 ``clean.py`` 完成 **PII 脱敏之后**才编码 —— 脏数据永不进向量。
    - 检索走 HNSW 余弦索引 ``ix_clean_chunks_embedding``（迁移内建）。
    """
    __tablename__ = "attachment_clean_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    attachment_id: Mapped[int] = mapped_column(
        ForeignKey("attachments.id", name="fk_clean_chunks_attachment_id",
                   ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    tokens: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    heading_path: Mapped[Optional[str]] = mapped_column(String(500), default=None)
    meta_json: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # pgvector 类型；缺包（未装 pgvector python 包）时本模块无法 import。
    # EMBED_DIM=1024 与迁移 0050 的常量、以及所选模型（bge-m3）稠密维度一致。
    embedding: Mapped[Optional[list[float]]] = mapped_column(Vector(EMBED_DIM), default=None)
    #: **生成该向量的 embedding 模型名**（迁移 0055）。用途：换模型后判断库内向量是否需要重洗 ——
    #: 不同模型的向量**不在同一向量空间**，混用会让检索**静默不准**（不报错，只是结果错乱）。
    #: - **写入点都在 `app/ingest/pipeline.py`**：① 全流程落块（`process_attachment`）、
    #:   ② 只重算向量（`reembed_attachment`，迁移 0056 起）；两者都写当次实际使用的 `cfg.model`；
    #: - `NULL` 有**两种成因，靠 `embedding` 列区分**：① 本块无向量（未启用 embedding / 未编码）
    #:   ⇒ `embedding IS NULL`；② **指纹未知**（该功能上线前入库的块）⇒ `embedding IS NOT NULL`，
    #:   读取方对 ② 按「可能过期」处理（保守），见 `app/ingest/fingerprint.py`；
    #: - **刻意不存维度**：维度由上面的 `vector(EMBED_DIM)` 列类型 + 启动自检钉死，无法静默漂移。
    embedding_model: Mapped[Optional[str]] = mapped_column(String(64), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("attachment_id", "seq", name="uq_clean_chunks_att_seq"),
        # ⚠️ HNSW 向量索引必须**显式声明**：SQLAlchemy 的 `index=True` 只能表达默认 btree，
        #    无法表达 `USING hnsw (embedding vector_cosine_ops)`。两处都必须有（双真源）：
        #    迁移 0050 用 op.execute 裸 DDL 建；模型侧也必须声明，否则 autogenerate 视为多余索引。
        #    **缺此处声明的后果**（首次落地实测）：alembic check 报该索引「应被删除」——
        #    autogenerate 只比对元数据与库，元数据不知道的索引一律视为多余。
        #    名称/算子类必须与迁移 0050 逐字一致。
        Index(
            "ix_clean_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
