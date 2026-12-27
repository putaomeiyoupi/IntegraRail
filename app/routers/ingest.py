"""清洗进度（供前端**标题栏**轮询的轻量聚合）。

设计要点
--------
- **计数按人过滤**（2026-09-18 A7 起）：`admin` 看全库、其他账号只看**自己入的队**，
  返回里的 `scope`（`all`/`mine`）供前端在文案上标明「全库 / 我的」。
  ⚠️ 早先此处写的是「不按用户过滤」—— 那会导致两账号同时重洗时，先提交者看到**对方**的批次数字。
  权限口径仍与附件端点一致：**登录即可**（读路径无专门权限码）。
- **本模块不发任何外部请求**（不探 embedding、不读配置以外的库）⇒ 高频轮询无副作用。
  ⚠️ 2026-09-20（P4）起它**多读一个本地文件** = worker 心跳（`worker.worker_health()`），
  用于把「清洗服务是否在跑」随进度一起对外暴露；仍是本地读、几十字节、不发网络请求。
- ``active`` 字段让前端**自己决定是否继续轮询**：空闲时停掉，不给服务端添无谓负载。
"""
import json
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..deps import get_current_user, get_db
from ..ingest import embed as embed_mod
from ..ingest import notes as notes_mod
from ..constants import (
    CLEAN_DONE,
    CLEAN_FAILED,
    CLEAN_PENDING,
    CLEAN_SKIPPED,
    CLEAN_STATUS_PRIORITY,
    CLEAN_STATUSES,
    INGEST_JOB_DONE,
    INGEST_JOB_FAILED,
    INGEST_JOB_PENDING,
    INGEST_JOB_PROCESSING,
)
from ..ingest import worker as ingest_worker  # worker 存活快照的唯一来源（心跳读取）
from ..logging_utils import get_logger
from ..permissions import ADMIN_CODE, has_permission, require_permission

# ⚠️ 用 `get_logger` 而非 `logging.getLogger`：后者在 uvicorn 下（root 无 handler）
#    INFO 会被**静默丢弃**（详见 `app/logging_utils.get_logger`）—— 本模块的
#    「全量重清洗由 X 发起：目标 N 附件 / M 块 ⇒ 入队 …」是一行关键的运维审计日志。
logger = get_logger("app.routers.ingest")

router = APIRouter(prefix="/ingest", tags=["清洗进度"])


@router.get("/progress", response_model=schemas.IngestProgressOut, summary="向量化进度")
async def get_progress(
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """返回向量化任务的状态计数与块总数。

    ⚠️ 计数**按人过滤**（不按时间窗裁剪）：`admin` 看全库，其他账号只看自己入的队
    （见下方「按人过滤」段）。前端只在 ``active`` 为真时展示进度，
    结束后短暂提示再隐藏 ⇒ 历史累积的大数字不会误导用户。

    ``pending`` 与 ``delayed`` **互斥**：前者是已到执行时刻、真正排队中的；
    后者是重试退避期内的。``active`` 只看前者 + ``processing``
    —— 否则一次失败重试就会让标题栏常驻「向量化中」。

    ⚠️ **按人过滤（2026-09-18 定稿）**：`admin`（`user:manage`）看**全库**任务、`scope="all"`；
    其他账号只看**自己入的队**、`scope="mine"`。前端据 `scope` 在文案上明确区分
    （「全库」/「我的」）—— 否则两个账号同时重洗时，先提交的人会看到**对方**的批次数字
    （实测：甲提交 3 条、乙提交 2 条 ⇒ 甲看到 2/2，自己的 3 条完全不见）。
    过滤依据 = `IngestJob.created_by`（**入队人**，迁移 `0054`），**不是** `attachments.created_by`
    （那是"谁上传的文件"，重洗别人的文件时它会指错人）。
     ⚠️ **块数也走批次口径**（`batch_chunks`，2026-09-18 修正）：它统计**本批次中已完成任务的
     附件**当前的清洗块数。原实现是 `count(*) from attachment_clean_chunks`（**全库裸计数、
     无任何过滤**）—— 与同行的 `已处理 a/b`（本次批次）不同层级，量级差可以很悬殊
     （实测「需处理 2」旁边写「已入库 1163 块」），会被读成"这次要处理 1163 块"；
     且不按可见范围过滤 ⇒ 普通用户看到的是**别人文件**的块数（当时靠前端隐藏遮住，
     属于"遮住"而非"修好"）。「库里有 N 块」属 `GET /ingest/files` 的 `chunks_total`
     （**可见范围**口径），本端点不再提供全库块数。
     """
    now = datetime.now(timezone.utc)
    # 「已到执行时刻」⇒ 与 worker 的抢占条件**同源**（worker.py::_claim_batch）。
    # ⚠️ 两处若不同步，进度会把「退避等待中」误报成「排队中」。
    _ready = (models.IngestJob.next_run_at.is_(None)) | (
        models.IngestJob.next_run_at <= now
    )

    # 作用域：admin 全库；其他人只看自己入的队（空元组 = 不加条件，见下方 `*_who` 展开）
    is_global = has_permission(current_user, ADMIN_CODE)
    scope = "all" if is_global else "mine"
    _who = () if is_global else (models.IngestJob.created_by == current_user.id,)

    rows = (
        await db.execute(
            select(models.IngestJob.status, func.count())
            .where(*_who)
            .group_by(models.IngestJob.status)
        )
    ).all()
    by_status = {status: n for status, n in rows}
    pending_total = by_status.get(INGEST_JOB_PENDING, 0)
    processing = by_status.get(INGEST_JOB_PROCESSING, 0)

    pending = (
        await db.execute(
            select(func.count())
            .select_from(models.IngestJob)
            .where(models.IngestJob.status == INGEST_JOB_PENDING, _ready, *_who)
        )
    ).scalar() or 0
    delayed = max(0, pending_total - pending)

    # 队列最久等待时长（借鉴 pgqueuer 的「Time in Queue」，便于发现积压）
    oldest = (
        await db.execute(
            select(func.min(models.IngestJob.created_at)).where(
                models.IngestJob.status == INGEST_JOB_PENDING, _ready, *_who
            )
        )
    ).scalar()
    oldest_seconds = None
    if oldest is not None:
        # created_at 是 timezone-aware（TIMESTAMPTZ）；防御性地兼容 naive 值
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        oldest_seconds = max(0.0, (datetime.now(timezone.utc) - oldest).total_seconds())

    # 标题栏「已处理 a / 需处理 b」用的**本次批次**口径。
    # ⚠️ 不要用上面的 `by_status`（`ingest_jobs` **全部行**）：那是按**入队次数**累积的，
    #    同一个附件重跑两次就计 2 ⇒ 分子既虚高、又会在重跑时反常增长。
    # ⚠️ 也不要用「附件当前状态」（全库口径）：用户明确要求标题栏只反映**他这次提交的那几个**，
    #    全库「几个文件已清洗」归「清洗状态」页（`GET /ingest/files`）。
    #
    # 圈定「本次批次」= **最近一次用户动作**入队的那组任务，唯一判据是 `batch_id`：
    #   **`batch_id`（迁移 0058 起）** —— 一次上传 / 一次单条重洗 / 一次批量重洗 /
    #   一次全量重洗各自生成一个 UUID 并写在**该次全部任务**上 ⇒ 与"前端怎么发请求"解耦。
    #   ⚠️ 为什么必须显式化（D26 实测）：上传路径是**逐文件发请求**（`library_upload.js`），
    #   一次选 N 个文件 = N 个独立事务 ⇒ 若拿"同事务时间"当批次标识会产生 N 个"批"，
    #   标题栏分母恒为 1。
    #   ⚠️ 2026-11-09 删除「`batch_id IS NULL` 回落 `created_at`」的历史分支：那服务的是
    #   0058 之前入队的存量任务；首次正式部署前存量清零，新库不存在无批号的行。
    # ⚠️ **隔离主防线就在这里**：`latest` 必须按 `_who` 取（我的/全库的最近一次提交）。
    #    它下面的所有批次查询（`batch_total` / `batch_done` / `batch_chunks`）都用同一组
    #    `_bcond` 圈定 ⇒ 一旦这里放开了、而下面的条件没收，结果是
    #    **`batch_total = 0`（数字全空）**，而不是"看到别人的"（实测形态，见
    #    `test_progress_scope_mine_excludes_other_users_jobs`）。这组条件**必须同源**。
    latest = (
        await db.execute(
            select(models.IngestJob.batch_id)
            .where(*_who)
            # 按事务时间取"最近一次入队"，同时间戳再按 id（同批的 batch_id 相同，取哪条都一样）
            .order_by(models.IngestJob.created_at.desc(), models.IngestJob.id.desc())
            .limit(1)
        )
    ).first()
    batch_total = 0
    batch_done = 0
    batch_chunks = 0
    batch_degraded = 0
    if latest is not None:
        # `batch_id` 是入队必填（AST 守卫 `test_all_enqueue_points_pass_batch_id` 钉住）。
        # ⚠️ 若 `latest.batch_id` 为 None，`== None` 会生成 `IS NULL`，只会圈到 NULL 行、
        #    不会串到别的批 —— 那是"入队点漏传"的 bug 信号，不该被静默兜成看似正常的分母。
        _bcond = (models.IngestJob.batch_id == latest.batch_id, *_who)
        _brows = (
            await db.execute(
                select(models.IngestJob.status, func.count())
                .where(*_bcond)
                .group_by(models.IngestJob.status)
            )
        ).all()
        _b = {st: n for st, n in _brows}
        batch_total = sum(_b.values())
        batch_done = _b.get(INGEST_JOB_DONE, 0)

        # 批次块数：**只算本批次中已 `done` 的任务**对应附件的当前块数。
        # ⚠️ 为什么只算 done：
        #   ① 落库顺序是「先算向量 → 校验条数 → 删旧块 + 插新块」（见 `pipeline.py`），
        #      未完成的附件其块**尚未重建**（重跑时旧块还在，甚至刚被删空）⇒ 把它算进来会让
        #      数字"先掉到 0 再跳回"，或把**旧版本**的块冒充成本次产出；
        #   ② 只算 done ⇒ 该数**只增不减**，且每个块都确实是本次批次产出的。
        # ⚠️ 用子查询而非 join：同一批次内一个附件只有一条任务（对活跃任务幂等），但 join 一旦
        #    出现重复行就会把块数放大 —— 子查询从结构上排除这种可能。
        if batch_done:
            batch_chunks = (
                await db.execute(
                    select(func.count())
                    .select_from(models.AttachmentCleanChunk)
                    .where(
                        models.AttachmentCleanChunk.attachment_id.in_(
                            # ⚠️ `_bcond` 已同时含「批次圈定」与「`_who` 人隔离」两件事，
                            #    故此处**不再**重复写 `_who`（重复条件是冗余，不是防线）。
                            select(models.IngestJob.attachment_id).where(
                                *_bcond,
                                models.IngestJob.status == INGEST_JOB_DONE,
                            )
                        )
                    )
                )
            ).scalar() or 0

            # 本批**降级**数（D3b，2026-09-21）：判据 = `notes.is_degraded`
            # （`clean_status='done'` **且** `clean_note` 非空）。
            # ⚠️ 这里用 **SQL 复述**该判据，而不是把本批附件行拉回来逐条调 Python 函数：
            #    本端点被**标题栏每 3s 轮询**，而「全量重清洗」一批可能有上千条 ⇒ 拉行会连带
            #    `tags`（`selectin`）一起查出来，代价与轮询频率不相称。
            # ⚠️ **复述就有漂移风险** ⇒ 配一条**一致性守卫用例**
            #    （`tests/api/test_ingest_batch_id.py::test_batch_degraded_matches_python_judge`）：
            #    在真实行上（含 `clean_note=''` 这种边界）断言 SQL 口径与 `notes.is_degraded`
            #    **逐条一致** ⇒ 改任一侧都会立刻变红。
            # ⚠️ `!= ""` 不能省：`is_degraded` 用 `bool(clean_note)`，空串是**假**；
            #    只写 `isnot(None)` 会把空串算成降级（虽线上不该出现，但守卫用例会造出来验它）。
            batch_degraded = (
                await db.execute(
                    select(func.count())
                    .select_from(models.Attachment)
                    .where(
                        models.Attachment.id.in_(
                            select(models.IngestJob.attachment_id).where(
                                *_bcond,
                                models.IngestJob.status == INGEST_JOB_DONE,
                            )
                        ),
                        models.Attachment.clean_status == CLEAN_DONE,
                        models.Attachment.clean_note.isnot(None),
                        models.Attachment.clean_note != "",
                    )
                )
            ).scalar() or 0

    # embedding 是否启用（未启用时前端应提示「未开启向量化」而非一直转圈）
    cfg = await embed_mod.resolve_config(db)

    # ⭐ **worker 存活快照（P4，2026-09-20）**：本端点由**标题栏**高频轮询 ⇒ 放在这里
    #    用户无需额外请求就能看到「清洗服务是否在跑」。代价 = 读一个几十字节的 JSON 文件。
    #    ⚠️ 判据是**心跳新鲜度**，不是"有没有 pending"（空闲时无任务 ⇒ 后者会假报死）。
    health = ingest_worker.worker_health()

    return schemas.IngestProgressOut(
        pending=pending,
        processing=processing,
        delayed=delayed,
        failed=by_status.get(INGEST_JOB_FAILED, 0),
        done=by_status.get(INGEST_JOB_DONE, 0),
        batch_total=batch_total,
        batch_done=batch_done,
        batch_chunks=batch_chunks,
        batch_degraded=batch_degraded,
        scope=scope,
        oldest_pending_seconds=oldest_seconds,
        active=(pending + processing) > 0,
        embedding_enabled=cfg.enabled,
        worker=schemas.WorkerHealthOut(**health),
    )


#: 「清洗状态」页单次返回的可见附件上限（防一次拉全表 + 逐行鉴权过重）
_MAX_STATUS_FILES = 500
#: 列表排序的状态优先级：**需要人工处理的排最前**（失败 → 未抽取 → 排队 → 处理中 → 已完成）
# 真源 = app/constants.py（R-0333）：清洗状态排序权重。
_STATUS_PRIORITY = CLEAN_STATUS_PRIORITY
#: 「需要人工处理」的**状态**集合（`status=problem` 的基础项；属 `attachments.clean_status` 族）
_PROBLEM_STATUS = {CLEAN_SKIPPED, CLEAN_FAILED}


def _is_degraded(att: models.Attachment) -> bool:
    """降级判定 —— 保留此名以便调用点零改动；**实现已收敛到 `notes.is_degraded`**
    （2026-09-21 D3：判据要给「清洗状态页」**与**附件列表/详情抽屉共用，
    ⚠️ 留在本 router 会让 `routers/attachments.py` 反向依赖 router ⇒ 故上移到
    `app/ingest/notes.py`，那里是「降级」这个概念的归属模块，且不依赖 DB/ORM）。

    语义提醒（勿改）：降级 = 清洗**成功**（`done`）但 `clean_note` 非空；
    ⚠️ 它**不改变** `clean_status` ⇒ 这正是 `D27` 的成因（只看状态列永远发现不了）。
    """
    return notes_mod.is_degraded(att)


def _in_problem(att: models.Attachment) -> bool:
    """`status=problem` 的成员判据 = 状态属于 `_PROBLEM_STATUS` **或** 降级。

    ⚠️ 2026-09-20（`D27`）：降级项**必须**纳入 —— 否则「只看需处理」（默认视图）
    看不到它们，而它们在语义上确属"需要人工看一眼（多半该重洗）"，
    与该页黄字提示自述的设计意图直接冲突。
    """
    return (att.clean_status or CLEAN_PENDING) in _PROBLEM_STATUS or _is_degraded(att)


def _parse_clean_detail(raw: Optional[str]) -> Optional[dict]:
    """把 `attachments.clean_detail`（**JSON 文本**）解析成对象；坏数据 ⇒ ``None``（不抛）。

    ⚠️ **刻意不信任库里的内容**：该列是人可读的 JSON 文本，历史数据 / 人工改库 / 未来的
    格式演进都可能留下解析不了的值；本端点是列表端点（单次可达 500 条），
    一个附件的坏元数据**不该让整页 500**。
    ⚠️ 非对象（如 `"[1,2]"` / `"3"`）一律按 `None` 处理 —— schema 声明的是
    ``Optional[dict]``，放行会让前端拿到意外类型。
    """
    if not raw:
        return None
    try:
        got = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return got if isinstance(got, dict) else None


@router.get("/files", response_model=schemas.IngestFilesOut, summary="清洗状态（按可见范围）")
async def list_ingest_files(
    request: Request,
    status: str = Query(
        "problem",
        description=(
            "problem(默认,=skipped+failed+降级) | all | done | pending | processing "
            "| skipped | failed"
        ),
    ),
    limit: int = Query(200, ge=1, le=_MAX_STATUS_FILES),
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """「清洗状态」页的数据源（2026-09-18 新增）。

    ⚠️ **与 `GET /ingest/progress` 的本质区别 = 可见范围**：
    本端点**只统计与返回当前用户能看到的附件**；标题栏用的那个是**全量口径**（只有计数、
    不含单文件）。两者不可混用 —— 若这里返回全量，等于告诉用户「你看不到的文件里有 N 个失败」。

    可见性口径**与文件列表同源**：直接复用 `routers/attachments.py::_can_read_attachment`
    与 `_ensure_attachment_access`，因此资料库标签 ACL、业务合同域 ACL、凭据隔离等规则
    自动生效，**不在此另写一份判定**（项目戒律：不存第二份实现）。

    `status` 取值：`problem`（默认 = `skipped` + `failed` + **降级**，即「需要人工处理」）/
    `all` / `done` / `pending` / `processing` / `skipped` / `failed`。

    ⚠️ **2026-09-20（`D27`）修正**：`problem` 原先只有 `skipped` + `failed`，而
    **降级附件的 `clean_status` 仍是 `done`** ⇒ 默认视图**看不到**它们，前端那条
    汇总提示（口径 = 当前可见条目）在默认视图下**恒为 0** —— 与该提示自身的
    设计意图（"清洗照常成功 ⇒ 只看状态列永远发现不了"）直接冲突。
    现判据 = `_in_problem()`（状态集合 ∪ 降级），判据只有这一处实现。
    平级新增顶层字段 ``degraded_total``（**不放进 `summary`**，理由见 `schemas.IngestFilesOut`）。
    """
    # 局部导入：既避免模块级循环依赖，也让「可见性真源在哪」一眼可见
    from .attachments import _can_read_attachment, _ensure_attachment_access

    # 1) 取全部附件（只用于鉴权与汇总，不直接返回）
    #    ⚠️ 鉴权是**逐行语义**（标签 ACL / 合同域 / 归属类型各不同），先取再筛比写 SQL 更不易漏规则。
    rows = (await db.execute(select(models.Attachment))).scalars().all()

    memo: dict = {}  # 单请求内 ACL 上下文复用（把逐行 N 次全量装载压成 1 次）
    visible: list[tuple[models.Attachment, bool]] = []
    for att in rows:
        if not await _can_read_attachment(request, current_user, db, att, memo):
            continue
        try:
            await _ensure_attachment_access(
                request, current_user, db, att.owner_type, att.owner_id,
                need_write=True, memo=memo, attachment=att,
            )
            can_write = True
        except HTTPException:
            can_write = False
        visible.append((att, can_write))

    # 2) 汇总（**只算可见范围** —— 这是本端点最重要的安全约定）
    summary = {k: 0 for k in CLEAN_STATUSES}
    #: 降级计数（正交维度，**不进 `summary`** —— 见 `schemas.IngestFilesOut.degraded_total`）
    degraded_total = 0
    for att, _ in visible:
        st = att.clean_status or CLEAN_PENDING
        summary[st] = summary.get(st, 0) + 1
        if _is_degraded(att):
            degraded_total += 1

    visible_ids = [a.id for a, _ in visible]
    chunks_total = (
        await db.execute(
            select(func.count())
            .select_from(models.AttachmentCleanChunk)
            .where(models.AttachmentCleanChunk.attachment_id.in_(visible_ids or [0]))
        )
    ).scalar() or 0

    # 3) 过滤 + 排序 + 截断
    #    ⚠️ `problem` 走**谓词**（状态集合 ∪ 降级，见 `_in_problem`），不能写成集合成员判定；
    #       其余两态语义不变（具体某状态 / 全量）。
    if status == "problem":
        picked = [(a, w) for a, w in visible if _in_problem(a)]
    elif status == "all":
        picked = list(visible)
    else:
        picked = [(a, w) for a, w in visible if (a.clean_status or CLEAN_PENDING) == status]
    picked.sort(key=lambda p: (
        _STATUS_PRIORITY.get(p[0].clean_status or CLEAN_PENDING, 9),
        # 同状态内：降级的排前面（问题项优先暴露；`done` 组内即"降级 → 正常"）
        0 if _is_degraded(p[0]) else 1,
        -p[0].id,
    ))
    truncated = len(picked) > limit
    picked = picked[:limit]

    # 4) 块数：一次 group by 取回，避免逐行查询
    ids = [a.id for a, _ in picked]
    chunk_map: dict[int, int] = {}
    if ids:
        for aid, n in (
            await db.execute(
                select(models.AttachmentCleanChunk.attachment_id, func.count())
                .where(models.AttachmentCleanChunk.attachment_id.in_(ids))
                .group_by(models.AttachmentCleanChunk.attachment_id)
            )
        ).all():
            chunk_map[aid] = n

    return schemas.IngestFilesOut(
        summary=summary,
        degraded_total=degraded_total,
        chunks_total=chunks_total,
        total_visible=len(visible),
        truncated=truncated,
        # worker 存活快照（2026-09-20 补）：本页要回答「排队中的文件为什么一动不动」——
        # 名单里一堆 `pending` 而 worker 未运行 / 已被暂停时，不说明原因就等于让用户
        # 把"没人干活"读成"卡死"。判据与标题栏**同源**（`worker_health()`）。
        worker=schemas.WorkerHealthOut(**ingest_worker.worker_health()),
        items=[
            schemas.IngestFileItem(
                id=a.id,
                original_name=a.original_name,
                owner_type=a.owner_type,
                clean_status=a.clean_status or CLEAN_PENDING,
                clean_error=a.clean_error,
                clean_note=a.clean_note,
                degraded=_is_degraded(a),
                clean_detail=_parse_clean_detail(a.clean_detail),
                chunks=chunk_map.get(a.id, 0),
                created_at=a.created_at,
                can_write=w,
            )
            for a, w in picked
        ],
    )


@router.post(
    "/reclean-all",
    response_model=schemas.RecleanAllOut,
    summary="全量重清洗（两种粒度）",
)
async def reclean_all(
    payload: schemas.RecleanAllIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """把**整库**放回清洗队列 —— 换模型 / 换切分规则后的系统级补救（管理员）。

    两种粒度（``mode``，常量真源 ``app/ingest/worker.py::JOB_MODE_*``）：

    - **``vectors_only``（默认，快）**：**只重算向量** —— 读回已有块重新编码，**文本一字不变**。
      只挑「**过期**块」（有向量、但模型未知或 ≠ 当前配置），判定与 ``fingerprint.py`` **同源**。
      仅换 embedding 模型时用它（跳过 OCR / 解析）。
      ⚠️ **无向量的块不在范围内** —— 那是"从未编码"（曾未启用 embedding），请用 ``full``。
    - **``full``（慢）**：走完整管线 ``extract → clean → chunk → embed``（含 OCR）。
      换了切分规则、或怀疑抽取本身有问题时用。

    ⚠️ **两种粒度都只「入队」，不在请求里跑**：大库重新编码要数分钟，同步跑必然超时；
    入队后由 worker 消费，并直接复用标题栏的**批次进度**与失败退避重试（理由见迁移 0056）。

    ``dry_run=true`` ⇒ 只返回影响范围（供界面二次确认显示"将影响 N 个附件 / M 块"）。

    权限 = ``settings:manage``（系统级、跨权限边界）⇒ **不逐条做附件可见性判定**（有意为之：
    这个入口的语义就是"整库"，逐条 ACL 会让它无法达成目的）。
    """
    # 函数内导入：ingest 与附件路由模块互相引用这两个私有件，
    # 模块级导入会形成顺序依赖（项目既有惯例，见 /files 端点）。
    # R-0338（2026-12-07）：重洗核心已随端点拆到 att_reclean，按函数归属改指。
    from ..ingest import worker as ingest_worker
    from .att_reclean import _ensure_enqueue_enabled, _reclean_core

    if payload.mode not in (
        ingest_worker.JOB_MODE_FULL,
        ingest_worker.JOB_MODE_VECTORS_ONLY,
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"未知粒度：{payload.mode!r}"
                f"（可选 {ingest_worker.JOB_MODE_FULL} / {ingest_worker.JOB_MODE_VECTORS_ONLY}）"
            ),
        )
    cfg = await embed_mod.resolve_config(db)
    chunk = models.AttachmentCleanChunk

    if payload.mode == ingest_worker.JOB_MODE_VECTORS_ONLY:
        # ⚠️ 口径与 `app/ingest/fingerprint.py::compute` **必须一致**，否则
        #    「界面说到期 N 块」与「实际入队重算的块」会分叉。
        cond = (
            chunk.embedding.is_not(None),
            or_(chunk.embedding_model.is_(None), chunk.embedding_model != cfg.model),
        )
        chunks = (
            await db.execute(select(func.count()).select_from(chunk).where(*cond))
        ).scalar() or 0
        att_ids = list(
            (await db.execute(select(chunk.attachment_id).where(*cond).distinct()))
            .scalars()
            .all()
        )
    else:
        chunks = (
            await db.execute(select(func.count()).select_from(chunk))
        ).scalar() or 0
        att_ids = list((await db.execute(select(models.Attachment.id))).scalars().all())

    result = schemas.RecleanAllOut(
        mode=payload.mode,
        dry_run=payload.dry_run,
        attachments=len(att_ids),
        chunks=int(chunks),
    )
    # ⚠️ **无目标 ⇒ 提前成功返回（200）**，且**不做开关判定** —— 语义有意如此：
    #    「没有需要重洗的东西」是一个正常结果（界面据此显示"无需重洗"），
    #    不该因为"入队开关关着"而被报成 503；开关只约束**真的要入队**这件事。
    #    （与 `dry_run` 同理：纯查询 / 无操作都不该被入队开关拦住。）
    if payload.dry_run or not att_ids:
        return result

    # 与单条 / 批量重洗**同源**的开关判定：关闭时明确 503，而不是"看起来成功其实没入队"。
    # ⚠️ 刻意放在 `dry_run` **之后**：纯查询不该被入队开关拦住 ——
    #    开关关着时用户仍应能预览影响范围，只有真要入队时才必须是"开"。
    _ensure_enqueue_enabled()

    atts = (
        await db.execute(
            select(models.Attachment).where(models.Attachment.id.in_(att_ids))
        )
    ).scalars().all()
    # 一次「全量重清洗」= **一个批次**（D26）：整库几百条共用同一 id，
    # 否则标题栏的「已处理 a / b」会退化成"最后一条任务"（分母恒 1）。
    batch_id = ingest_worker.new_batch_id()
    for att in atts:
        if await _reclean_core(
            db, att, operator.id, mode=payload.mode, batch_id=batch_id
        ) == "queued":
            result.queued += 1
        else:
            result.already_active += 1
    if result.queued:
        await db.commit()
    logger.info(
        "[ingest] 全量重清洗（%s，批次 %s）由 %s 发起：目标 %d 附件 / %d 块 ⇒ 入队 %d、已在队列 %d",
        payload.mode, batch_id[:8], operator.username, result.attachments, result.chunks,
        result.queued, result.already_active,
    )
    return result
