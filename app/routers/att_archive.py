"""/attachments · 归档聚合（R-0338：从 attachments.py 按域拆出）。"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..archive_tags import ARCHIVE_OWNER_TYPES
from ..capacity import note as capacity_note
from ..deps import get_current_user
from ..helpers import fill_creator, paginate_rows
from ..library_perm import ACCESS_READ, build_acl_from_db
from ..permissions import ADMIN_CODE, has_permission

from .attachments import (
    _apply_q_filter,
    _apply_tag_filters,
    _archive_visible_rows,
    _ensure_attachment_access,
    _to_read,
)

router = APIRouter(prefix="/attachments", tags=["附件"])


#: 归档聚合视图里每条文件的「引用归属」展示上限（R-0285）——一份指南挂几百台设备时
#: 不该把响应撑爆；超出部分由 `ref_owners_truncated=True` 标记，前端显示「等 N 处」。
REF_OWNERS_CAP = 50


def _group_archive_rows(rows):
    """把归档行按 ``storage_key`` 聚合（R-0285）。

    返回 ``[(代表行, [全部引用行...]), ...]``；顺序 = 代表行在入参中的先后（入参已按 id 升序，
    故代表行 = 最早上传那条）。**聚合必须在全部可见性过滤之后、分页之前** ——
    先分页再聚合会把同一内容拆到两页，同一份文件在列表里出现两次。
    """
    buckets: dict = {}
    order: List[str] = []
    for r in rows:
        if r.storage_key not in buckets:
            buckets[r.storage_key] = []
            order.append(r.storage_key)
        buckets[r.storage_key].append(r)
    return [(buckets[k][0], buckets[k]) for k in order]


@router.get("/archive", response_model=List[schemas.AttachmentRead])
async def list_archive_attachments(
    request: Request,
    response: Response,
    limit: int = Query(200, ge=1, le=1000, description="每页条数（S9：默认 200，最大 1000）"),
    offset: int = Query(0, ge=0, description="偏移量"),
    tag_id: Optional[int] = Query(default=None),
    tags: Optional[str] = Query(default=None, description="资料库多选过滤：逗号分隔的标签 id，跨标签取「且」（每个标签各自含全部子孙；文件须在每个集合中都命中至少 1 个）。"),
    q: Optional[str] = Query(default=None, max_length=100, description="关键字全文搜索（D-18）：匹配 title 或原始文件名（ILIKE 包含）。"),
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """资料库「归档管理 / 文件浏览并入」数据源（D-17）：跨桶列出已进资料库管理的业务附件。

    纳入条件与可见性（双重校验，2026-09-06 用户拍板「更严」）：
    1. 行本身须带 ≥1 个资料库标签（无标签业务附件不进入资料库——「归档」以标签为界）；
    2. 模块级 library:read（本端点是资料库表面，业务入口仍走原 /attachments?owner_type=）；
    3. 业务侧可读闸门：material→party:read，supply_shipment/purchase_arrival→所属合同
       合同级 ACL（_archive_visible_rows 逐行静默剔除，杜绝越权枚举）；
    4. 标签级 ACL：文件全部标签须对当前账号放行读（file_allowed；未配置授权的树开放）。

    tag_id/tags 过滤语义与 /attachments 完全一致（继承子孙检索、多选 AND）。
    S9 分页（评审 §5）：业务/标签双层可见性过滤在 Python 层，``limit/offset`` 在
    **过滤后**切片；``X-Total-Count`` 返回过滤后总数。"""
    if not has_permission(current_user, "library:read"):
        raise HTTPException(status_code=403, detail="无权限查看归档附件（缺少 library:read）")
    stmt = (
        select(models.Attachment)
        .where(models.Attachment.owner_type.in_(ARCHIVE_OWNER_TYPES))
        .order_by(models.Attachment.id)
    )
    if tags is not None or tag_id is not None:
        # 带标签筛选时由 _apply_tag_filters 保证「有标签」语义（匹配即含标签）
        stmt = await _apply_tag_filters(db, stmt, tags=tags, tag_id=tag_id)
    else:
        # 无过滤：只取带 ≥1 个资料库标签的业务附件（D-17 归档定义：以「已打标」为界）。
        # ⚠️ 不可与 tag_id 的 JOIN 路径共存（同表 EXISTS 与 JOIN 同查询会歧义 500）。
        stmt = stmt.where(
            select(1)
            .where(models.AttachmentTag.attachment_id == models.Attachment.id)
            .exists()
        )
    stmt = _apply_q_filter(stmt, q)
    rows = (await db.execute(stmt)).scalars().all()
    capacity_note("attachments_archive", len(rows))  # B3：全表装载越线告警（不改行为）
    # 双重校验之①：业务侧可读闸门（admin 直通；逐行静默剔除防枚举）
    rows = await _archive_visible_rows(request, current_user, db, rows)
    # 双重校验之②：标签级 ACL 读（非 super-admin 且存在授权配置时才收窄）
    if not has_permission(current_user, ADMIN_CODE):
        ctx = await build_acl_from_db(db)
        if ctx.configured_roots:
            rows = [r for r in rows
                    if ctx.file_allowed(current_user.id, [t.id for t in (r.tags or [])], ACCESS_READ)]
    # R-0285：按 storage_key 聚合 —— 同一内容物理只存 1 份、N 个归属 = N 行；
    # 聚合在**过滤后、分页前**，保证同一份文件不会跨页重复出现，X-Total-Count 因此变成「文件数」。
    groups = _group_archive_rows(rows)
    page_groups = paginate_rows(groups, response=response, limit=limit, offset=offset)
    # 归属 label 批量回填：调试指南 → 设备编号 + 名称（只查本页涉及的 owner_id，不逐行查）
    guide_ids = {m.owner_id for _rep, members in page_groups for m in members
                 if m.owner_type == "commissioning_guide"}
    dev_labels: dict = {}
    if guide_ids:
        dev_rows = (await db.execute(
            select(models.Device.id, models.Device.code, models.Device.name)
            .where(models.Device.id.in_(guide_ids))
        )).all()
        dev_labels = {i: (f"{c} {n}" if n else c) for i, c, n in dev_rows}
    # F6-07：逐代表行判定「当前账号可否编辑」（改标签/移出归档需业务写权 + 标签写权）。
    #   只对本页（page_groups）判定，memo 复用标签/合同 ACL 上下文，避免逐行全量装载。
    edit_memo: dict = {}

    async def _can_edit_rep(att: models.Attachment) -> bool:
        try:
            await _ensure_attachment_access(
                request, current_user, db, att.owner_type, att.owner_id,
                need_write=True, memo=edit_memo, attachment=att,
            )
            return True
        except HTTPException:
            return False

    reads = []
    for rep, members in page_groups:
        rd = _to_read(rep)
        rd.can_edit = await _can_edit_rep(rep)
        rd.ref_count = len(members)
        rd.ref_owners = [
            schemas.AttachmentRefOwner(
                attachment_id=m.id, owner_type=m.owner_type, owner_id=m.owner_id,
                label=dev_labels.get(m.owner_id) if m.owner_type == "commissioning_guide" else None,
            )
            for m in members[:REF_OWNERS_CAP]
        ]
        rd.ref_owners_truncated = len(members) > REF_OWNERS_CAP
        reads.append(rd)
    await fill_creator(db, reads)
    return reads
