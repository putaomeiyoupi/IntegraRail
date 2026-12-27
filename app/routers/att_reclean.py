"""/attachments · 重新清洗（R-0338：从 attachments.py 按域拆出）。"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import CLEAN_PENDING, INGEST_JOB_PENDING, INGEST_JOB_PROCESSING
from ..database import get_db
from ..deps import get_current_user
from ..helpers import fill_creator
from ..ingest import worker as ingest_worker

from .attachments import _ensure_attachment_access, _to_read

router = APIRouter(prefix="/attachments", tags=["附件"])


async def _reclean_core(
    db: AsyncSession,
    att: models.Attachment,
    actor_id: Optional[int] = None,
    *,
    mode: str = ingest_worker.JOB_MODE_FULL,
    batch_id: Optional[str] = None,
) -> str:
    """把附件放回清洗队列的**唯一实现** —— 单条端点与批量端点共用，**勿各写一份**。

    返回结果码：``"queued"``（本次已入队）/ ``"already_active"``（已有活跃任务，幂等命中）。

    ``actor_id`` = **发起重洗的操作人**（`users.id`，写入 ``IngestJob.created_by``）。
    用途只有一个：让「向量化进度」能按人过滤（admin 看全库、其他人只看自己的）。
    ⚠️ 用**操作人**而不是 ``att.created_by`` —— 后者是"谁上传的文件"，重洗别人的文件时会指错人。

    ``batch_id``（2026-09-20 迁移 `0058`；`D26`）= **批次标识**，写入 ``IngestJob.batch_id``。

    ⚠️ **调用方必须在"一次用户动作"的最外层生成一次并全程复用**
    （生成器：`ingest_worker.new_batch_id()`）—— 批量的 N 条共用**同一个** id，
    这样标题栏的「已处理 a / b」才反映**用户动作**，而不是"某一条任务"。
    ⚠️ 默认 ``None`` ⇒ 该行 `batch_id` 为 NULL，读取方**回落**旧的
    `created_at == max(created_at)` 口径（**fail-soft**：忘传只会让口径退化，不会报错）。

    ``mode`` = **粒度**（迁移 0056；常量真源 ``worker.JOB_MODE_*``）：

    - ``full``：把状态镜像重置为 ``pending`` + 入队 ⇒ worker 走**完整管线**；
    - ``vectors_only``：**只重算向量**（读回已有块重新编码，文本一字不变）⇒
      ⚠️ **刻意不改 ``clean_status``** —— 文本没变，清洗状态本就该保持 ``done``；
      若也置 ``pending``，界面会显示"排队中"而实际**不会**重新抽取，属误导。

    ⚠️ **刻意不 commit**：事务边界交给调用方 —— 批量入口能把 N 条收在**一个事务**里提交，
    既省 N 次 commit，也避免"入了一半"的中间态。
    ⚠️ **不在此检查权限，也不检查入队开关**：权限要区分 403/404（批量需分别归类），
    开关要"整批同做同不做" —— 两者都是调用方的语义，不属于本条核心。
    """
    active = await db.scalar(
        select(models.IngestJob.id)
        .where(
            models.IngestJob.attachment_id == att.id,
            models.IngestJob.status.in_((INGEST_JOB_PENDING, INGEST_JOB_PROCESSING)),
        )
        .limit(1)
    )
    if active is not None:
        return "already_active"
    # 🔴 审计 P6 A-4（迁移 0072）：上面那个「先查后插」**结构上防不住并发** ——
    #   两个并发请求可同时通过 SELECT（都读到「还没有」）⇒ 双双 INSERT。
    #   而本函数 docstring 所在端点的注释承诺「重复点击 / 并发点击都安全」⇒ 注释与实现不符。
    # ⇒ DB 层加**部分唯一索引**（同一附件至多一个活跃任务）兜住并发窗口。
    # ⚠️ 先记下原值：冲突回滚后要把状态镜像**还原**（见下方 except 分支的说明）。
    prev_clean_status = att.clean_status
    prev_clean_error = att.clean_error
    # 与上传入队同构：状态镜像 + 队列表行，交给调用方在同一事务里提交（杜绝孤儿）。
    # ⚠️ 只有全流程才重置状态镜像：`vectors_only` 不改 `clean_status`（见 docstring）。
    if mode == ingest_worker.JOB_MODE_FULL:
        att.clean_status = CLEAN_PENDING
        att.clean_error = None
    db.add(models.IngestJob(
        attachment_id=att.id, created_by=actor_id, mode=mode, batch_id=batch_id,
    ))
    # ⚠️ **必须在函数内 flush**：唯一冲突在 flush 时才抛，而本函数**刻意不 commit**
    #   （事务边界归调用方，批量要 N 条收在一个事务里）⇒ 不在这里 flush，
    #   冲突会一路冒到调用方的 commit，那时就**无法**再翻成幂等语义了（只能 500）。
    # ⚠️⚠️ 用 **SAVEPOINT** 而不是整事务 rollback：批量路径在**同一事务**里
    #    已为前面若干附件插了 job，一次整事务 rollback 会把那些**一并丢掉**
    #    （用户看到「这批都没排上」）。savepoint 只回滚本条 INSERT。
    sp = f"sp_reclean_{att.id}"
    await db.execute(text(f"SAVEPOINT {sp}"))
    try:
        await db.flush()
    except IntegrityError as e:
        diag = getattr(getattr(e, "orig", None), "diag", None)
        name = getattr(diag, "constraint_name", None) or ""
        await db.execute(text(f"ROLLBACK TO SAVEPOINT {sp}"))
        if name != "uq_ingest_jobs_active_attachment":
            raise                                     # 别的约束冲突：原样上抛
        # 已被并发请求抢先入队 ⇒ 转成幂等命中（语义与上面的 `already_active` 一致）。
        # ⚠️ 必须**显式还原状态镜像**：事务虽已回滚到 savepoint，但**内存里**的
        #    ORM 对象仍带着刚设的 `clean_status="pending"` ⇒ 不还原的话，
        #    调用方随后 commit 会把「排队中」这个**假状态**写进库。
        if mode == ingest_worker.JOB_MODE_FULL:
            att.clean_status = prev_clean_status
            att.clean_error = prev_clean_error
        return "already_active"
    return "queued"
def _ensure_enqueue_enabled() -> None:
    """入队开关的**唯一判定入口**（单条与批量共用）—— `SSR_INGEST_ENQUEUE=0` 时 503。

    ⚠️ 与上传路径的判定同源（`ingest_worker.ingest_enqueue_enabled()`）；
    刻意"明确报错"而不是静默成功 —— 否则调用方会以为"已排队"。
    """
    if not ingest_worker.ingest_enqueue_enabled():
        raise HTTPException(
            status_code=503,
            detail="清洗入队已关闭（SSR_INGEST_ENQUEUE=0），无法重新清洗",
        )

@router.post("/{att_id}/reclean", response_model=schemas.AttachmentRead)
async def reclean_attachment(
    att_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """把附件**放回清洗队列**（2026-09-18 新增）—— 用于能力增强后重跑历史附件。

    ⚠️ **为什么需要它**：`clean_status` 的 `skipped` 是**终态**（`_mark_skipped` 不重试），
    而 worker 只捞 `pending` ⇒ **抽取 / OCR 能力补齐后，早先被判 skipped 的附件永远不会
    被重跑**，只能删了重传。实测案例：3 个扫描件 PDF 在「扫描件 PDF OCR」落地前被判
    「无可抽取的文本内容」；能力补齐后手工重抽可得 541 字，但库里仍停在 `skipped`。

    **幂等**：已有 `pending` / `processing` 的 job 时**不重复入队**，直接返回当前状态
    （重复点击 / 并发点击都安全）—— 判定在 `_reclean_core`，单条与批量同源。
    **入队开关**：`_ensure_enqueue_enabled()`，`SSR_INGEST_ENQUEUE=0` 时明确 503。

    权限 = 业务侧归属写闸（`_ensure_attachment_access(need_write=True)`）：library 桶即
    `library:write`，业务附件按其合同域判定（与列表 / 编辑同源，不另立权限）。
    """
    att = await db.get(models.Attachment, att_id)
    if not att:
        raise HTTPException(status_code=404, detail="附件不存在")
    await _ensure_attachment_access(
        request, current_user, db, att.owner_type, att.owner_id, need_write=True,
        attachment=att,
    )
    _ensure_enqueue_enabled()

    # 单条重洗 = 一次用户动作 ⇒ 也生成**一个批次**（哪怕只含 1 个任务）。
    # ⚠️ 新任务恒有 batch_id；读侧（`routers/ingest.py::get_progress`）**只认 batch_id**，
    #    已无 NULL 回落分支（2026-11-09 清理）。漏传会被 AST 守卫直接判红。
    if await _reclean_core(
        db, att, current_user.id, batch_id=ingest_worker.new_batch_id()
    ) == "queued":
        await db.commit()
        await db.refresh(att)

    read = _to_read(att)
    await fill_creator(db, [read])
    return read
#: 批量重新清洗的单次上限（防一次点爆队列，也防前端误传超大数组）
_MAX_RECLEAN_BATCH = 500
@router.post("/reclean-batch", response_model=schemas.AttachmentRecleanBatchOut)
async def reclean_batch(
    payload: schemas.AttachmentRecleanBatchIn,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """**批量**把附件放回清洗队列（2026-09-18 新增）——「清洗状态」页的批量重洗入口。

    ⚠️ **部分成功 + 明细回报（本端点最重要的语义）**：某一条无权 / 不存在 / 已在队列
    **都不会**让整批失败 —— 否则前端「全选」只要碰到一个无权限文件就整批报废，
    用户被迫手工逐条排查。调用方按返回的四组分别提示即可。

    - 权限**逐条**校验（业务附件各归其合同域）⇒ 无写权限的只进 ``forbidden``；
    - 入队开关在**循环前**统一判定 ⇒ 关闭时整批 503，**不做"部分入队"**；
    - 入队核心复用 `_reclean_core`（与单条端点同一份实现）；
    - 只在**确有入队**时 commit 一次（批量事务边界）。
    """
    _ensure_enqueue_enabled()

    ids = list(dict.fromkeys(payload.ids))  # 去重且保序（重复 id 不该被算两次）
    if not ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")
    if len(ids) > _MAX_RECLEAN_BATCH:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多 {_MAX_RECLEAN_BATCH} 条（本次 {len(ids)} 条）",
        )

    ok: list[int] = []
    already: list[int] = []
    forbidden: list[int] = []
    missing: list[int] = []
    queued_any = False
    # 一次批量动作 = **一个批次**（D26）：循环内 N 条共用同一个 id ——
    # 否则标题栏会把"我这次勾的 10 个"算成 10 个互不相干的批（分母恒 1）。
    batch_id = ingest_worker.new_batch_id()
    for aid in ids:
        att = await db.get(models.Attachment, aid)
        if att is None:
            missing.append(aid)
            continue
        try:
            await _ensure_attachment_access(
                request, current_user, db, att.owner_type, att.owner_id, need_write=True,
                attachment=att,
            )
        except HTTPException:
            forbidden.append(aid)
            continue
        if await _reclean_core(
            db, att, current_user.id, batch_id=batch_id
        ) == "queued":
            ok.append(aid)
            queued_any = True
        else:
            already.append(aid)

    if queued_any:
        await db.commit()

    return schemas.AttachmentRecleanBatchOut(
        ok=ok,
        already_active=already,
        forbidden=forbidden,
        not_found=missing,
    )
