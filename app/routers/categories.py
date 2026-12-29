"""供货合同分类接口（合同级；2026-09-01 树形化：单亲树 + 跨父同名，按供货合同隔离）。

数据归属 = 供货合同子树（`categories.contract_id` 必填），不是全局物资主数据。
权限 = 合同级 `supply:read`（查询）/ `supply:write`（增改删）+ 合同级 ACL（`_ensure_contract_scope`）；
**不依赖 `party:*`**（WP3 收口）。

分类主数据从「全局共享」下沉为「合同级」（contract_id），再树形化（parent_id 自引用）：
- 每个下级有且只有一个上级：parent_id 单值结构天然满足；
- level(1~MAX_CATE_LEVEL) 由父级推导（NULL 父=一级，父级 level+1），不再由前端指定；
  ⚠️ 上限由 ``app/cate_levels.py::MAX_CATE_LEVEL``（**单一真源**）决定，2026-09-12 起为 6
  （原硬编码 4 ⇒ 改为常量引用，勿再写死数字）。
- 同一合同内同一父级下名称唯一（409）；不同父级下可同名（用户拍板）；
- 禁止删除仍有子级的分类（400），DB 层 FK ON DELETE RESTRICT 兜底；
- 所有端点按 contract_id 定位，并校验合同存在 + 合同级 read/write 可见性
  （与明细子资源同一套 effective 语义，super-admin 直通）。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from ..database import get_db
from ..permissions import has_permission, ADMIN_CODE
from ..contract_acl import ContractType, get_user_contract_perms, effective_contract_codes
from ..deps import get_current_user
from ..cate_levels import MAX_CATE_LEVEL, CATE_LABELS  # 分类层级容量「单一真源」
from .. import models, schemas

from ..contract_rules import ensure_contract_open_by_id
router = APIRouter(prefix="/categories", tags=["供货合同分类"])


async def _ensure_contract_scope(db: AsyncSession, request: Request, user: models.User,
                                 cid: int, need_write: bool = False) -> None:
    """校验供货合同存在，且当前用户具备该合同的 read / write 权限（合同级 ACL）。"""
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    perms_map = await get_user_contract_perms(request, user, db)
    is_super = has_permission(user, ADMIN_CODE)
    codes = effective_contract_codes(
        user.permissions or [], perms_map, ContractType.SUPPLY, cid, is_super_admin=is_super
    )
    need = "supply:write" if need_write else "supply:read"
    if need not in codes:
        raise HTTPException(status_code=403, detail=f"无权访问该供货合同的分类（缺 {need}）")
    if need_write:
        await ensure_contract_open_by_id(db, side="supply", contract_id=cid, action="维护合同分类")


@router.get("", response_model=List[schemas.CategoryRead])
async def list_categories(request: Request,
                          contract_id: int,
                          level: Optional[int] = None,
                          max_nodes: int = Query(2000, ge=1, le=2000),
                          user: models.User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    """列出某供货合同的分类主数据；可传 ?level=1~MAX_CATE_LEVEL 仅取某一级别。

    树形化后返回全量节点（含 parent_id），前端按 parent_id 自行组织树；
    默认按 (level, parent_id, name) 排序便于展示。

    S9：树端点不做 offset 切片（保层级完整），仅硬上限 max_nodes 防全量拉爆，超出 400。
    """
    if level is not None and level not in range(1, MAX_CATE_LEVEL + 1):
        raise HTTPException(status_code=400, detail=f"level 必须为 1~{MAX_CATE_LEVEL}")
    await _ensure_contract_scope(db, request, user, contract_id)
    stmt = select(models.Category).where(models.Category.contract_id == contract_id)
    if level is not None:
        stmt = stmt.where(models.Category.level == level)
    stmt = stmt.order_by(models.Category.level, models.Category.parent_id, models.Category.name)
    rows = (await db.execute(stmt)).scalars().all()
    if len(rows) > max_nodes:
        raise HTTPException(
            status_code=400,
            detail=f"分类节点数 {len(rows)} 超过单次上限 {max_nodes}，请收敛该合同的分类树规模",
        )
    return rows


@router.post("", response_model=schemas.CategoryRead)
async def create_category(
    request: Request,payload: schemas.CategoryCreate,

                          user: models.User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    """新增一条分类（树形：parent_id 定位父级，level 由父级推导）。

    约束：父分类须存在且属于同一合同；同一父级下名称不可重复（跨父可同名）；
    分类最多 ``MAX_CATE_LEVEL`` 级，不能给最深一级分类再加子级。
    """
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="分类名称不能为空")
    await _ensure_contract_scope(db, request, user, payload.contract_id, need_write=True)
    # 父级校验与 level 推导
    parent_id = payload.parent_id
    if parent_id is not None:
        parent = await db.get(models.Category, parent_id)
        if not parent:
            raise HTTPException(status_code=404, detail="父分类不存在")
        if parent.contract_id != payload.contract_id:
            raise HTTPException(status_code=400, detail="父分类不属于该供货合同")
        if parent.level >= MAX_CATE_LEVEL:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"分类最多 {MAX_CATE_LEVEL} 级（最深到「{CATE_LABELS[-1]}」），"
                    f"不能在 {parent.level} 级分类下继续添加子级"
                ),
            )
        level = parent.level + 1
    else:
        level = 1
    # 同父同名查重（显式查询：PG 唯一约束对 parent_id NULL 不去重，顶级重复须业务层拦截）
    dup = (await db.execute(
        select(models.Category.id).where(
            models.Category.contract_id == payload.contract_id,
            models.Category.name == name,
            models.Category.parent_id.is_not_distinct_from(parent_id),
        )
    )).first()
    if dup:
        raise HTTPException(status_code=409, detail="该父分类下已存在同名分类")
    cat = models.Category(contract_id=payload.contract_id, parent_id=parent_id,
                          level=level, name=name)
    db.add(cat)
    try:
        await db.commit()
        await db.refresh(cat)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="该父分类下已存在同名分类")
    return cat


@router.patch("/{cat_id}", response_model=schemas.CategoryRead)
async def update_category(
    request: Request,cat_id: int, payload: schemas.CategoryUpdate,

                          user: models.User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    """修改分类名称（仅限所属合同；同一父级下不可与他人重名）。"""
    cat = await db.get(models.Category, cat_id)
    if not cat:
        raise HTTPException(status_code=404, detail="分类不存在")
    await _ensure_contract_scope(db, request, user, cat.contract_id, need_write=True)
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="分类名称不能为空")
    if name != cat.name:
        dup = (await db.execute(
            select(models.Category.id).where(
                models.Category.contract_id == cat.contract_id,
                models.Category.name == name,
                models.Category.parent_id.is_not_distinct_from(cat.parent_id),
                models.Category.id != cat.id,
            )
        )).first()
        if dup:
            raise HTTPException(status_code=409, detail="该父分类下已存在同名分类")
        cat.name = name
        try:
            await db.commit()
            await db.refresh(cat)
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="该父分类下已存在同名分类")
    return cat


@router.delete("/{cat_id}")
async def delete_category(
    request: Request,cat_id: int,

                          user: models.User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    """删除一条分类（仅移除主数据，不影响明细上已绑定的分类文字）。

    树形守卫：仍有子级的分类禁止删除（先删子级再删本级）；DB 层 FK
    ON DELETE RESTRICT 兜底并发窗口。
    """
    cat = await db.get(models.Category, cat_id)
    if not cat:
        raise HTTPException(status_code=404, detail="分类不存在")
    await _ensure_contract_scope(db, request, user, cat.contract_id, need_write=True)
    child = (await db.execute(
        select(models.Category.id).where(models.Category.parent_id == cat_id).limit(1)
    )).first()
    if child:
        raise HTTPException(status_code=400, detail="该分类下存在子分类，请先删除子分类")
    await db.delete(cat)
    await db.commit()
    return {"ok": True, "deleted": cat_id}
