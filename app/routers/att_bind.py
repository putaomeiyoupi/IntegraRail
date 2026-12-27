"""/attachments · 绑定复用（R-0338：从 attachments.py 按域拆出）。"""
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..archive_tags import ARCHIVE_OWNER_TYPES, source_tag_for
from ..constants import CLEAN_DONE
from ..deps import get_current_user
from ..helpers import fill_creator, paginate_rows
from ..ingest import worker as ingest_worker
from ..system_trees import resolve_attachment_biz_tags

from .attachments import (
    REUSE_CLEAN_NOTE,
    _copy_clean_chunks,
    _ensure_attachment_access,
    _find_clean_source,
    _parse_owner_targets,
    _to_read,
)

router = APIRouter(prefix="/attachments", tags=["附件"])


async def _bind_targets_acl(
    request: Request, current_user: models.User, db: AsyncSession,
    body: schemas.AttachmentBindIn, src: models.Attachment, targets: List[int],
) -> List[models.Attachment]:
    """绑定前的权限闸（源读 + 每个目标写）+ 幂等筛选；返回 `existing` 行。

    幂等：已绑过的目标不再重复建行（同 owner + 同 storage_key），由调用方跳过。
    """
    # 源：读权限（无权即 403，不做静默跳过 —— 用户是显式指定这个文件的）
    await _ensure_attachment_access(
        request, current_user, db, src.owner_type, src.owner_id, need_write=False,
        attachment=src,
    )
    acl_memo: dict = {}
    for _t in targets:
        await _ensure_attachment_access(
            request, current_user, db, body.owner_type, _t, need_write=True, memo=acl_memo
        )
    existing = (await db.execute(
        select(models.Attachment).where(
            models.Attachment.owner_type == body.owner_type,
            models.Attachment.owner_id.in_(targets),
            models.Attachment.storage_key == src.storage_key,
        )
    )).scalars().all()
    return list(existing)


@router.post("/bind", response_model=List[schemas.AttachmentRead])
async def bind_attachments(
    body: schemas.AttachmentBindIn,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """把**已存在的附件**复制绑定到多个 owner —— **零字节上传**（2026-10-23）。

    用途：第二批（乃至第 N 批）设备仍用同一份调试指南时，前端下拉里选一下即可，
    **浏览器不再传文件**。这正是"用户前台觉得没区别、后台其实也没重跑"的落地形态：

    - 物理文件：内容寻址共享（老机制 `D25`）⇒ 只是多一条 `attachments` 行；
    - 清洗结果：源已 `done` ⇒ 新行**继承**正文快照 + 清洗块 + 向量，**不进队列**。

    ⚠️ **幂等**：同一目标已有同 `storage_key` 的行 ⇒ 跳过（返回时一并返回，前端据此报数）。
    ⚠️ **权限双重校验**：源要**读**权限、每个目标要**写**权限（与上传同一真源）。
    ⚠️ `owner_type` 现只允许 `commissioning_guide`（见 schema docstring：不开通用后门）。
    """
    if body.owner_type != "commissioning_guide":
        raise HTTPException(status_code=400, detail="当前仅支持绑定 commissioning_guide（调试指南）")
    targets = _parse_owner_targets(None, None, body.owner_ids)
    src = await db.get(models.Attachment, body.source_attachment_id)
    if src is None:
        raise HTTPException(status_code=404, detail="源附件不存在")
    if src.owner_type != body.owner_type:
        raise HTTPException(status_code=400, detail="源附件类型与目标不一致，无法复用")
    existing = await _bind_targets_acl(request, current_user, db, body, src, targets)
    done_ids = {a.owner_id for a in existing}
    todo = [t for t in targets if t not in done_ids]
    source_tag = (
        await source_tag_for(db, body.owner_type)
        if body.owner_type in ARCHIVE_OWNER_TYPES
        else None
    )
    # 复用判据与上传路径**同一函数**：源自己没洗完就去库里找另一条同内容已完成的
    src_clean = src if src.clean_status == CLEAN_DONE else await _find_clean_source(db, src.storage_key)
    created: List[models.Attachment] = []
    copy_pairs: List[tuple] = []
    enqueue_rows: List[models.Attachment] = []
    for _t in todo:
        _biz = await resolve_attachment_biz_tags(db, body.owner_type, _t)
        att = models.Attachment(
            owner_type=body.owner_type,
            owner_id=_t,
            category=body.category if body.category is not None else src.category,
            storage_key=src.storage_key,
            original_name=src.original_name,
            mime_type=src.mime_type,
            size=src.size,
            created_by=current_user.id,
        )
        if src_clean is not None:
            att.content_text = src_clean.content_text
            att.clean_status = CLEAN_DONE
            att.clean_error = None
            att.clean_note = REUSE_CLEAN_NOTE
            att.clean_detail = src_clean.clean_detail
        if source_tag is not None:
            att.tags = [source_tag] + _biz
        db.add(att)
        created.append(att)
        if src_clean is None:
            enqueue_rows.append(att)
        else:
            copy_pairs.append((att, src_clean.id))
    await db.flush()
    for _att, _sid in copy_pairs:
        await _copy_clean_chunks(db, _att.id, _sid)
    if enqueue_rows and ingest_worker.ingest_enqueue_enabled():
        batch_id = ingest_worker.new_batch_id()
        db.add_all([
            models.IngestJob(
                attachment_id=a.id, created_by=current_user.id, batch_id=batch_id,
            )
            for a in enqueue_rows
        ])
    await db.commit()
    for a in created:
        await db.refresh(a)
    # R-0320：Sequence 不支持 +（只有 list/tuple 可以），先并成 list
    reads = [_to_read(a) for a in (list(existing) + list(created))]
    await fill_creator(db, reads)
    return reads
@router.get("/pool", response_model=List[schemas.AttachmentRead])
async def list_attachment_pool(
    request: Request,
    response: Response,
    owner_type: str = Query("commissioning_guide"),
    limit: int = Query(200, ge=1, le=1000, description="每页条数（去重 + 读权限过滤之后切片）"),
    offset: int = Query(0, ge=0, description="跳过条数"),
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """「可复用的已有附件」池（2026-10-23，调试指南专用）：供前端下拉**选一份已有的**。

    **按 `storage_key` 去重** —— 同一份文件挂了 100 台设备也只是 100 行、1 个 key，
    下拉里只出现**一条**（取最早那条作代表），否则用户会在 100 个同名条目里挑。

    ⚠️ 逐行做**读**权限过滤（无权静默剔除，与 `/archive` 同取向：防越权枚举）。

    - 分页（2026-10-27）：此前**无 limit**，一次回全表 —— 池越大响应越慢（且前端拿不到
      「还有多少」）。现按 `paginate_rows` 统一口径：去重 + 读权限过滤**之后**计数，
      `X-Total-Count` = 可复用的总份数，再按 `limit/offset` 切片。
    - ⚠️ 排序 = `id` **倒序**（最新的在前）：截断只可能发生在尾页，若按正序则被截掉的
      恰是最近上传的指南 —— 而「复用」场景要的通常就是最近那份。
    """
    if owner_type != "commissioning_guide":
        raise HTTPException(status_code=400, detail="当前仅支持 commissioning_guide 的复用池")
    rows = (
        await db.execute(
            select(models.Attachment)
            .where(models.Attachment.owner_type == owner_type)
            .order_by(models.Attachment.id)
        )
    ).scalars().all()
    by_key: dict[str, models.Attachment] = {}
    for r in rows:
        by_key.setdefault(r.storage_key, r)
    memo: dict = {}
    visible: List[models.Attachment] = []
    for r in by_key.values():
        try:
            await _ensure_attachment_access(
                request, current_user, db, owner_type, r.owner_id, need_write=False, memo=memo,
                attachment=r,
            )
        except HTTPException:
            continue  # 无权的设备其指南不进池（静默剔除，不报错）
        visible.append(r)
    # 去重代表仍是「最早那条」（by_key.setdefault），但**展示顺序**倒序：截断时留下的是最新的。
    visible.sort(key=lambda a: a.id, reverse=True)
    page = paginate_rows(visible, response=response, limit=limit, offset=offset,
                         capacity_name="attachments_pool")
    reads = [_to_read(r) for r in page]
    await fill_creator(db, reads)
    return reads
