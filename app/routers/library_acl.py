"""资料库标签级权限管理端点（2026-09-05）。

- 门槛：``user:manage``（与合同级权限 / 模块权限页同门槛；super-admin 直通由
  ``require_permission`` 覆盖——admin 通常拥有 user:manage）。
- 语义：授权行 = (user, tag, access)，作用域 = 该标签**及其全部子孙**（子树）；
  判定算法单一真源在 ``app/library_perm.py``（本路由只做存取与审计，不自行判定）。
- 矩阵保存 = 前端 diff：grant=True → UPSERT（幂等）；grant=False → 删行（幂等 no-op）。
  所有变更落 ``library_permission_audit``（source='matrix'）。
"""
from typing import Literal, cast, List

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..deps import get_current_user
from ..library_perm import invalidate_acl_cache
from ..permissions import has_permission, require_permission, ADMIN_CODE

router = APIRouter(
    prefix="/library-tag-permissions",
    tags=["资料库标签权限"],
    dependencies=[Depends(require_permission(ADMIN_CODE))],
)

_ACCESSES = ("read", "write")


#: 单次提交的权限变更条数上限（审计 P6 B-3，2026-10-03）。
#: 与 matrix 读端点的 ``max_grants`` 默认值/上限（1000）**取同一数字** ——
#: 否则会出现「读最多返回 1000 条，却能写进任意条」的不对称。
_MAX_PERMISSION_CHANGES = 1000


async def _load_user_or_400(db: AsyncSession, user_id: int) -> models.User:
    u = await db.get(models.User, user_id)
    if not u:
        raise HTTPException(status_code=400, detail=f"用户不存在（id={user_id}）")
    if has_permission(u, ADMIN_CODE):
        raise HTTPException(
            status_code=400,
            detail=f"用户「{u.username}」为管理员（user:manage），super-admin 恒直通，无需标签授权",
        )
    return u


@router.get("/matrix", response_model=schemas.LibraryPermissionMatrix)
async def library_permission_matrix(
    max_grants: int = Query(1000, ge=1, le=1000),
    current: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """返回矩阵：可授权用户（活跃且非 admin）+ 现有授权行（扁平）。

    前端自行拉 /library-tags 组树铺格；本响应只给「格子内容」。

    S9：矩阵载荷是**单值复合对象**，grants 是前端 diff 保存的初始态——切片会导致
    页外授权行在下次保存时被静默 revoke（数据丢失），故不做 offset 切片，仅以
    max_grants 硬上限兜底，超出 400（与树端点同口径）。
    """
    users = (await db.execute(
        select(models.User).where(models.User.is_active.is_(True))
        .order_by(models.User.id)
    )).scalars().all()
    grant_rows = (await db.execute(
        select(models.UserLibraryPermission).order_by(
            models.UserLibraryPermission.user_id,
            models.UserLibraryPermission.tag_id,
            models.UserLibraryPermission.access,
        )
    )).scalars().all()
    if len(grant_rows) > max_grants:
        raise HTTPException(
            status_code=400,
            detail=f"授权行数 {len(grant_rows)} 超过单次上限 {max_grants}，矩阵载荷需全量，请收敛授权规模",
        )

    out_users: List[schemas.LibraryPermMatrixUser] = []
    for u in users:
        if has_permission(u, ADMIN_CODE):
            continue  # admin 无需行（恒直通），矩阵不展示以免误配
        perms = set(u.permissions or [])
        out_users.append(schemas.LibraryPermMatrixUser(
            user_id=u.id,
            username=u.username,
            full_name=u.full_name or "",
            global_read="library:read" in perms,
            global_write="library:write" in perms,
        ))
    grants = [
        schemas.LibraryTagPermissionRead(
            id=r.id, user_id=r.user_id, tag_id=r.tag_id,
            access=cast('Literal["read", "write"]', r.access), granted_by=r.granted_by,
            created_at=r.created_at,
        )
        for r in grant_rows
    ]
    return schemas.LibraryPermissionMatrix(users=out_users, grants=grants)


@router.patch("", response_model=schemas.LibraryPermissionSaveResult)
async def save_library_permissions(
    payload: schemas.LibraryPermissionSaveRequest,
    current: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """应用矩阵 diff（幂等）。

    changes 里每个 {user_id, tag_id, access, grant}：
    - grant=True：不存在则建行；已存在则 no-op（不重复审计同一动作）；
    - grant=False：存在则删行并审计 revoke；不存在则 no-op。

    🔴 审计 P6 B-3（2026-10-03）：`changes` **原先无条数上限**
      ⇒ 每条要 1 次用户加载 + 1 次标签校验 + 1 次存在性查询
      ⇒ 一次请求可打满 DB（与 matrix 读端点的 `max_grants` 上限不对称：
        **读得到 1000 条，却能写进任意条**）。
      ⇒ 加上限，取值与 matrix 的 `max_grants` 默认/上限（1000）**一致**。
    """
    if len(payload.changes) > _MAX_PERMISSION_CHANGES:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多提交 {_MAX_PERMISSION_CHANGES} 条权限变更"
                   f"（本次 {len(payload.changes)} 条）",
        )
    granted = 0
    revoked = 0
    # 批量校验参数，先全查（少一次一次 DB round trip）
    seen_users: dict[int, models.User] = {}
    tag_ids = sorted({c.tag_id for c in payload.changes})
    tags = {} if not tag_ids else {
        t.id: t for t in (await db.execute(
            select(models.LibraryTag).where(models.LibraryTag.id.in_(tag_ids))
        )).scalars().all()
    }
    for ch in payload.changes:
        if ch.access not in _ACCESSES:
            raise HTTPException(status_code=400, detail=f"access 必须为 read/write（收到 {ch.access!r}）")
        u = seen_users.get(ch.user_id)
        if u is None:
            u = await _load_user_or_400(db, ch.user_id)
            seen_users[ch.user_id] = u
        if ch.tag_id not in tags:
            raise HTTPException(status_code=400, detail=f"标签不存在（id={ch.tag_id}）")
        existing = (await db.execute(
            select(models.UserLibraryPermission).where(
                models.UserLibraryPermission.user_id == ch.user_id,
                models.UserLibraryPermission.tag_id == ch.tag_id,
                models.UserLibraryPermission.access == ch.access,
            )
        )).scalars().first()
        if ch.grant:
            if existing is None:
                db.add(models.UserLibraryPermission(
                    user_id=ch.user_id, tag_id=ch.tag_id,
                    access=ch.access, granted_by=current.id,
                ))
                db.add(models.LibraryPermissionAudit(
                    actor_id=current.id, target_user_id=ch.user_id,
                    tag_id=ch.tag_id, access=ch.access, action="grant", source="matrix",
                ))
                granted += 1
        else:
            if existing is not None:
                db.add(models.LibraryPermissionAudit(
                    actor_id=current.id, target_user_id=ch.user_id,
                    tag_id=ch.tag_id, access=ch.access, action="revoke", source="matrix",
                ))
                await db.delete(existing)
                revoked += 1
    await db.commit()
    invalidate_acl_cache()  # S2：授权行变更 → grant_map 失效 → 下次请求重建
    return schemas.LibraryPermissionSaveResult(granted=granted, revoked=revoked)
