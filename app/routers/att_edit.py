"""/attachments · 元数据编辑与删除（R-0338：从 attachments.py 按域拆出）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import attachment_store, models, schemas
from ..database import get_db
from ..archive_tags import ARCHIVE_OWNER_TYPES
from ..deps import get_current_user
from ..helpers import fill_creator

from .attachments import (
    LIB_OWNER_TYPES,
    _ensure_attachment_access,
    _require_file_tag_access,
    _to_read,
    _validate_tag_set,
)

router = APIRouter(prefix="/attachments", tags=["附件"])


@router.patch(
    "/{att_id}",
    response_model=schemas.AttachmentRead,
)
async def update_attachment(
    att_id: int,
    payload: schemas.AttachmentUpdate,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """更新附件元数据（标签整体替换 + 标题/描述编辑，D-18）。

    - tags：None=不动标签（向后兼容：旧调用方始终传 tags）；列表=整体替换（既有语义）。
      LIB_OWNER_TYPES（library）：资料库文件，标签语义照旧；
      ARCHIVE_OWNER_TYPES（material/supply_shipment/purchase_arrival，D-17）：已归档
      业务附件，供资料库「归档管理」页改标（含移除来源标签后从资料库摘除）。
      其余 owner_type 拒绝（无标签语义）。
    - title/description：资料库桶（library）与已归档业务附件（ARCHIVE_OWNER_TYPES，
      D-18 补充：打归档标签进入资料库的文件同样有资料信息语义，预览抽屉可编辑）可写；
      其余 owner_type 拒绝。strip 后空串按 NULL 落库。
    删除附件上的标签不影响标签树本身（attachment_tags 行删除）。
    写权限双重把关：业务侧归属写闸（_ensure_attachment_access need_write）+ 标签级
    ACL 写（_require_file_tag_access，目标标签须有 library 写授权）。"""
    att = await db.get(models.Attachment, att_id)
    if not att:
        raise HTTPException(status_code=404, detail="附件不存在")
    await _ensure_attachment_access(
        request, current_user, db, att.owner_type, att.owner_id, need_write=True
    )
    if payload.tags is not None:
        if att.owner_type not in LIB_OWNER_TYPES and att.owner_type not in ARCHIVE_OWNER_TYPES:
            raise HTTPException(status_code=400, detail="仅资料库附件或已归档的业务附件可设置标签")
        old_ids = [t.id for t in (att.tags or [])]
        tag_ids = sorted(set(payload.tags))
        # 标签级 ACL：旧标签须有读权（不可改看不见的文件）+ 新标签须有写权（防越权换区）
        await _require_file_tag_access(
            db, current_user, owner_type=att.owner_type,
            read_tags=old_ids, write_tags=tag_ids, action="改标签",
        )
        att.tags = await _validate_tag_set(db, tag_ids)
    if payload.title is not None or payload.description is not None:
        if att.owner_type not in LIB_OWNER_TYPES and att.owner_type not in ARCHIVE_OWNER_TYPES:
            raise HTTPException(
                status_code=400,
                detail="仅资料库附件或已归档业务附件支持标题/描述编辑",
            )
        if payload.title is not None:
            att.title = payload.title.strip() or None
        if payload.description is not None:
            att.description = payload.description.strip() or None
    await db.commit()
    await db.refresh(att)
    read = _to_read(att)
    await fill_creator(db, [read])
    return read
@router.delete(
    "/{att_id}",
    response_model=schemas.AttachmentRead,
)
async def delete_attachment(
    att_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """删除单条附件（同时删除物理文件）。权限按附件归属动态校验。

    标签级 ACL 写闸（D7=A / WP8，与 `update_attachment` 改标签同口径）：
    - `LIB_OWNER_TYPES`（library）与 `ARCHIVE_OWNER_TYPES`（material / supply_shipment /
      purchase_arrival 等已归档业务附件）均须对文件每个标签有写授权；
    - 未打标签的业务附件不进入标签 ACL 分支（沿用开放语义），仍受业务侧归属写闸约束。
    """
    att = await db.get(models.Attachment, att_id)
    if not att:
        raise HTTPException(status_code=404, detail="附件不存在")
    await _ensure_attachment_access(
        request, current_user, db, att.owner_type, att.owner_id, need_write=True
    )
    if att.owner_type in LIB_OWNER_TYPES or att.owner_type in ARCHIVE_OWNER_TYPES:
        # 标签级 ACL（写）：删除须对文件每个标签有写授权（防删除看不见/无写权的归档文件）
        await _require_file_tag_access(
            db, current_user, owner_type=att.owner_type,
            read_tags=[t.id for t in (att.tags or [])],
            write_tags=[t.id for t in (att.tags or [])], action="删除",
        )
    # ⚠️ D25（2026-09-21）：**顺序不能反**。内容寻址下同一物理文件可能被**多条记录**引用，
    # 故必须「先删自己这行（并 commit，让后续 count 看得见）→ 再按引用计数决定是否删文件」。
    # 原实现是「先 `delete_by_key` 再 `db.delete(att)`」⇒ 会**误删别人还在用的文件**
    # （对方的附件随后变成 404，且**不报错**，属静默数据损坏）。
    key = att.storage_key        # ⚠️ 先取出：commit 后对象可能已 expired
    await db.delete(att)
    await db.commit()
    await attachment_store.delete_file_if_unreferenced(db, key)
    read = _to_read(att)
    await fill_creator(db, [read])
    return read
