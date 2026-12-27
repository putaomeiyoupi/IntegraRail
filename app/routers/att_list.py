"""/attachments · 列表与块详情（R-0338：从 attachments.py 按域拆出）。"""
from typing import List, Optional

from sqlalchemy import select
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..capacity import note as capacity_note
from ..deps import get_current_user
from ..helpers import fill_creator, paginate, paginate_rows
from ..ingest import chunk as ingest_chunk
from ..library_perm import ACCESS_READ, build_acl_from_db
from ..permissions import ADMIN_CODE, has_permission

from .attachments import (
    ARCHIVE_OWNER_TYPES,
    LIB_OWNER_TYPES,
    _apply_q_filter,
    _apply_tag_filters,
    _ensure_attachment_access,
    _to_read,
)

router = APIRouter(prefix="/attachments", tags=["附件"])


@router.get("", response_model=List[schemas.AttachmentRead])
async def list_attachments(
    request: Request,
    response: Response,
    owner_type: str = Query(...),
    owner_id: int = Query(...),
    limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，单对象附件量级放宽上限）"),
    offset: int = Query(0, ge=0, description="偏移量"),
    tag_id: Optional[int] = Query(default=None),
    tags: Optional[str] = Query(default=None, description="资料库多选过滤：逗号分隔的标签 id，跨标签取「且」（每个标签各自含全部子孙；文件须在每个集合中都命中至少 1 个）。"),
    q: Optional[str] = Query(default=None, max_length=100, description="关键字全文搜索（D-18）：匹配 title 或原始文件名（ILIKE 包含，大小写不敏感）；与 tags/tag_id 叠加时取交集。"),
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """列出某业务对象的所有附件。需登录，且按附件归属做合同级/域级鉴权。

    tag_id：可选，资料库场景按单个标签过滤（返回挂有该标签或其子孙的附件）。
    tags：可选，资料库场景按多个标签取「且」（跨树组合检索，父节点含其全部子孙）。
    q：可选，关键字全文搜索（D-18，设计文档 §3.2.1 /library/items?q= 的落地形态：
    直接扩展在 /attachments 上，匹配 title / original_name）。"""
    await _ensure_attachment_access(
        request, current_user, db, owner_type, owner_id, need_write=False
    )
    stmt = (
        select(models.Attachment)
        .where(
            models.Attachment.owner_type == owner_type,
            models.Attachment.owner_id == owner_id,
        )
        .order_by(models.Attachment.id)
    )
    if tags is not None or tag_id is not None:
        stmt = await _apply_tag_filters(db, stmt, tags=tags, tag_id=tag_id)
    stmt = _apply_q_filter(stmt, q)
    rows = (await db.execute(stmt)).scalars().all()
    capacity_note("attachments", len(rows))  # B3：全表装载越线告警（不改行为）
    # 标签级 ACL（读）：资料库文件与**归档业务附件**均须「所有标签放行」才可见（B5-36）；
    # 未配置授权的树保持开放。
    if (owner_type in LIB_OWNER_TYPES or owner_type in ARCHIVE_OWNER_TYPES) \
            and not has_permission(current_user, ADMIN_CODE):
        ctx = await build_acl_from_db(db)
        if ctx.configured_roots:
            rows = [r for r in rows
                    if ctx.file_allowed(current_user.id, [t.id for t in (r.tags or [])], ACCESS_READ)]
    # S9 分页：标签级 ACL 过滤已在 Python 层完成 → 此处只做计数 + 切片；
    # X-Total-Count 返回过滤后总数（业务桶 owner_type/owner_id 已限定，量级 <500）。
    reads = [_to_read(r) for r in paginate_rows(rows, response=response, limit=limit, offset=offset)]
    await fill_creator(db, reads)
    return reads
@router.get("/{attachment_id}/chunks", response_model=List[schemas.AttachmentChunkRead])
async def list_attachment_chunks(
    attachment_id: int,
    request: Request,
    response: Response,
    limit: int = Query(200, ge=1, le=1000, description="每页条数（S9：默认 200，最大 1000）"),
    offset: int = Query(0, ge=0, description="偏移量"),
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """列出某附件的**清洗块**（含块级元信息 + **归一化坐标**）—— `F5b`，2026-09-22。

    用途两件：① 界面上「在预览图里定位」（点块 → 在图片上画框）；
    ② 人工核对"系统从这张图里到底读出了什么"（比看纯文本直观）。

    鉴权：与列表端点**同一套归属鉴权**（`need_write=False`）—— 能看这个附件就能看它的块。
    ⚠️ 内容取 `attachment_clean_chunks.content`（**已脱敏**那一轨），与内部全文检索用的
    `attachments.content_text`（**未脱敏**）**不同源** —— 见 `TOPICS_contracts.md` 契约 ④；
    对外只给脱敏轨是**有意**的（与 MCP 供料面同一取向），不要"顺手统一"。
    ⚠️ `bbox` 为 `None` 就是**没有可信坐标**（不是"位置未知"）：前端不得画框。
    """
    att = await db.get(models.Attachment, attachment_id)
    if att is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    await _ensure_attachment_access(
        request, current_user, db, att.owner_type, att.owner_id, need_write=False,
        attachment=att,
    )
    # 🔴 审计 P6 B-1（2026-10-03）：原先**无分页无 limit** ⇒ 多页扫描件单响应体无界
    #   （每块带 `content` + `bbox`，100 页扫描件可达数千块 ⇒ 几十万字符一次性回传）。
    # ⇒ 加 S9 分页，走 `helpers.paginate`（**门禁 R3 强制**：禁止手写 X-Total-Count）。
    #   ⚠️ 用 **DB 版 `paginate`** 而非 `paginate_rows`：本端点**无需 Python 侧过滤**
    #   （归属鉴权在前面已按附件整体做掉，块行没有独立 ACL 维度）⇒ 计数口径 = stmt 总行数。
    rows = await paginate(
        db,
        select(models.AttachmentCleanChunk)
        .where(models.AttachmentCleanChunk.attachment_id == attachment_id)
        .order_by(models.AttachmentCleanChunk.seq),
        response=response,
        limit=limit,
        offset=offset,
        capacity_name="attachment_chunks",
    )
    out: List[schemas.AttachmentChunkRead] = []
    for r in rows:
        # ⚠️ 两个派生字段都走**唯一解析处**（`chunk.parse_block_meta` / `parse_geom_meta`），
        #    不要在此手写 `json.loads` —— 那会让"未知"回落成默认值（本项目已栽过多次）。
        b_type, b_table = ingest_chunk.parse_block_meta(r.meta_json)
        bbox, page = ingest_chunk.parse_geom_meta(r.meta_json)
        content = r.content or ""
        out.append(schemas.AttachmentChunkRead(
            seq=r.seq,
            content=content,
            chars=len(content),
            tokens=r.tokens,
            heading_path=r.heading_path,
            block_type=b_type,
            is_table=b_table,
            bbox=list(bbox) if bbox else None,
            page=page,
        ))
    return out
