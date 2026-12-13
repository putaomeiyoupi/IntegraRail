"""用户权限模板 CRUD（2026-08-31 新增）。

模板语义为**快照**：新建用户时前端选中模板 → 把模板 permissions 填充进用户权限，
提交后与模板再无关联（无引用关系）。因此：
- 删除模板**无需**检查引用（没有任何用户「绑定」模板）；
- 修改模板**不影响**已建用户；
- 与「去角色化、权限即时生效」的架构一致，模板只是「快捷填充」，不是角色。

内置模板（is_system=True，seed 预置 4 条）：
- 不可删除、不可改名（防误删系统基准）；
- 权限数组可编辑（管理员可调整内置模板默认值）。

写路径统一走 ``normalize_permissions()``：去重 + 白名单校验（非法码 400 列出全部）+ 字典序，
与 users.permissions 完全同口径。
⚠️ 2026-09-26 起它还校验「模块准入 ↔ 模块内权限」的组合自洽（R-0141）⇒ **模板也不许存不自洽的
组合**（例如含 ``library:read`` 却不含 ``module:library``）：否则应用该模板时会造出
「库里有权限、界面上看不见」的账号。
"""
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..helpers import paginate
from ..permissions import require_permission, normalize_permissions, ADMIN_CODE

router = APIRouter(
    prefix="/permission-templates",
    tags=["权限模板"],
)


@router.get(
    "",
    response_model=List[schemas.PermissionTemplateRead],
    summary="权限模板列表",
    dependencies=[Depends(require_permission(ADMIN_CODE))],
)
async def list_templates(response: Response,
                         limit: int = Query(default=100, ge=1, le=100),
                         offset: int = Query(default=0, ge=0),
                         db: AsyncSession = Depends(get_db)):
    """按 id 升序返回权限模板（含内置与自定义）。

    S9 分页：主数据量小（内置 4 + 少量自定义），默认 100 条、上限 100 兜底；
    X-Total-Count 回传全量数。
    """
    rows = await paginate(db, select(models.PermissionTemplate).order_by(models.PermissionTemplate.id),
                          response=response, limit=limit, offset=offset)
    return [schemas.PermissionTemplateRead.model_validate(t) for t in rows]


@router.post(
    "",
    response_model=schemas.PermissionTemplateRead,
    status_code=status.HTTP_201_CREATED,
    summary="新建权限模板",
)
async def create_template(
    payload: schemas.PermissionTemplateCreate,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """新建自定义权限模板（is_system=False）。name 唯一，重名 400。"""
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="模板名称不能为空")
    if await db.scalar(
        select(models.PermissionTemplate).where(models.PermissionTemplate.name == name)
    ):
        raise HTTPException(status_code=400, detail="模板名称已存在")

    tpl = models.PermissionTemplate(
        name=name,
        description=payload.description.strip(),
        permissions=normalize_permissions(payload.permissions),
        is_system=False,
        created_by=operator.id,
    )
    db.add(tpl)
    try:
        await db.commit()
    except IntegrityError:
        # 并发重名，唯一索引兜底
        await db.rollback()
        raise HTTPException(status_code=400, detail="模板名称已存在")
    await db.refresh(tpl)
    return schemas.PermissionTemplateRead.model_validate(tpl)


@router.patch(
    "/{template_id}",
    response_model=schemas.PermissionTemplateRead,
    summary="编辑权限模板（名称 / 描述 / 权限）",
)
async def update_template(
    template_id: int,
    payload: schemas.PermissionTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """PATCH 语义：不传的字段不动；permissions 整体替换。

    内置模板（is_system=True）不可改名，但权限数组可调整。
    """
    tpl = await db.get(models.PermissionTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="模板不存在")

    data = payload.model_dump(exclude_unset=True)

    if "name" in data:
        if tpl.is_system:
            raise HTTPException(
                status_code=400, detail="系统内置模板不可改名（可调整权限数组）"
            )
        new_name = data["name"].strip()
        if not new_name:
            raise HTTPException(status_code=400, detail="模板名称不能为空")
        if new_name != tpl.name and await db.scalar(
            select(models.PermissionTemplate).where(models.PermissionTemplate.name == new_name)
        ):
            raise HTTPException(status_code=400, detail="模板名称已存在")
        tpl.name = new_name

    if "description" in data:
        tpl.description = (data["description"] or "").strip()
    if "permissions" in data:
        # 整体重新赋值：JSONB 非 Mutable 类型，原地改动不会被标脏。
        tpl.permissions = normalize_permissions(data["permissions"])

    try:
        await db.commit()
    except IntegrityError:
        # 并发重名
        await db.rollback()
        raise HTTPException(status_code=400, detail="模板名称已存在")
    await db.refresh(tpl)
    return schemas.PermissionTemplateRead.model_validate(tpl)


@router.delete(
    "/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除权限模板",
)
async def delete_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """删除自定义模板。内置模板（is_system=True）拒绝删除。

    模板为快照语义、无用户引用，删除无需检查引用关系。
    """
    tpl = await db.get(models.PermissionTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="模板不存在")
    if tpl.is_system:
        raise HTTPException(status_code=400, detail="系统内置模板不可删除")

    await db.delete(tpl)
    await db.commit()
    return None
