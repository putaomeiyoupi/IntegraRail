"""合同级多维权限路由（T3）。

全部端点均要求 ``user:manage``（管理员）；非管理员调用写接口 / 读接口均 403。
错误码约定（与 docs/contract-acl-task-decomposition.md 一致）：
- 400：非法权限码 / 参数越界 / 对「活跃合同」误操作
- 403：非管理员 / 无合同级权限（非 super-admin）
- 404：用户或合同不存在
- 422：输入越界（复用 app/main.py 的 DBAPIError handler）
- 不使用 409（UPSERT 幂等）

审计 source ∈ {matrix, contract_tab, api}：矩阵界面传 matrix，合同详情「权限」subtab 传 contract_tab，
其余 API 调用传 api（缺省）。
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..helpers import paginate, paginate_rows
from ..permissions import require_permission, has_permission, ADMIN_CODE, VALID_PERMISSION_CODES
from .. import models, schemas
from ..contract_acl import ContractType, PermissionEffect
from ..contract_acl_service import (
    grant_contract_permission,
    revoke_contract_permission,
    apply_contract_permissions,
    list_contract_permissions,
    effective_users_for_contract,
    delete_contract_cascade_permissions,
    detect_conflicts,
    _fetch_user,
    _fetch_contract,
)

router = APIRouter(prefix="/contract-permissions", tags=["contract-permissions"])


# ------------------------- 内部辅助 -------------------------
def _resolve_ct(raw: str) -> ContractType:
    """把字符串合同类型解析为 ContractType；非法值抛 400。"""
    try:
        return ContractType(str(raw).strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"非法的 contract_type：{raw!r}（仅支持 supply / purchase）",
        )


# ------------------------- 1) 授予 / 拒绝（单码 UPSERT） -------------------------
@router.post("/grant", response_model=dict)
async def grant_permission(
    payload: schemas.ContractPermissionGrant,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission(ADMIN_CODE)),
):
    ct = _resolve_ct(payload.contract_type)
    if str(payload.effect).strip().lower() not in ("grant", "deny"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="effect 必须为 grant 或 deny")
    # 入口即校验权限码前缀 + 白名单，非法码直接 400（避免 service 抛 ValueError 变 500）。
    _code = str(payload.permission_code).strip()
    if not _code.startswith(ct.value + ":"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"权限码 {_code!r} 必须以 '{ct.value}:' 开头",
        )
    if _code not in VALID_PERMISSION_CODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"权限码 {_code!r} 不在白名单 VALID_PERMISSION_CODES 中",
        )
    if (await _fetch_user(db, payload.user_id)) is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if (await _fetch_contract(db, ct, payload.contract_id)) is None:
        raise HTTPException(status_code=404, detail=f"{ct.value} 合同不存在：{payload.contract_id}")
    row, created = await grant_contract_permission(
        db,
        user_id=payload.user_id,
        contract_type=ct,
        contract_id=payload.contract_id,
        permission_code=payload.permission_code,
        effect=PermissionEffect(str(payload.effect).strip().lower()),
        granted_by=current.id,
        source=payload.source,
    )
    await db.commit()
    return {
        "ok": True,
        "created": created,
        "permission": schemas.UserContractPermissionRead.model_validate(row).model_dump(),
    }


# ------------------------- 2) 撤销（单码，幂等） -------------------------
@router.post("/revoke", response_model=dict)
async def revoke_permission(
    payload: schemas.ContractPermissionRevoke,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission(ADMIN_CODE)),
):
    ct = _resolve_ct(payload.contract_type)
    # 入口即校验权限码前缀 + 白名单，非法码直接 400（避免 service 抛 ValueError 变 500）。
    _code = str(payload.permission_code).strip()
    if not _code.startswith(ct.value + ":"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"权限码 {_code!r} 必须以 '{ct.value}:' 开头",
        )
    if _code not in VALID_PERMISSION_CODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"权限码 {_code!r} 不在白名单 VALID_PERMISSION_CODES 中",
        )
    if (await _fetch_user(db, payload.user_id)) is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if (await _fetch_contract(db, ct, payload.contract_id)) is None:
        raise HTTPException(status_code=404, detail=f"{ct.value} 合同不存在：{payload.contract_id}")
    row = await revoke_contract_permission(
        db,
        user_id=payload.user_id,
        contract_type=ct,
        contract_id=payload.contract_id,
        permission_code=payload.permission_code,
        operator_id=current.id,
        source=payload.source,
    )
    await db.commit()
    return {"ok": True, "revoked": row is not None}


# ------------------------- 3) 批量落库（矩阵「保存」） -------------------------
@router.post("/apply", response_model=schemas.ContractPermissionApplyResult)
async def apply_permissions(
    payload: schemas.ContractPermissionUpdate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission(ADMIN_CODE)),
):
    ct = _resolve_ct(payload.contract_type)
    if (await _fetch_user(db, payload.user_id)) is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if (await _fetch_contract(db, ct, payload.contract_id)) is None:
        raise HTTPException(status_code=404, detail=f"{ct.value} 合同不存在：{payload.contract_id}")
    res = await apply_contract_permissions(
        db,
        user_id=payload.user_id,
        contract_type=ct,
        contract_id=payload.contract_id,
        grants=payload.grants,
        operator_id=current.id,
        source=payload.source,
    )
    # 保存前强制冲突检测（后端纵深防御）：仅校验本合同、本用户的拟提交状态
    conflicts = await detect_conflicts(db)
    mine = [
        c
        for c in conflicts
        if c["contract_type"] == ct.value
        and c["contract_id"] == payload.contract_id
        and c["user_id"] == payload.user_id
    ]
    if mine:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="权限冲突，保存被拒绝：" + "；".join(c["note"] for c in mine),
        )
    await db.commit()
    return schemas.ContractPermissionApplyResult(**res)


# ------------------------- 4) 列表（支持过滤） -------------------------
@router.get("", response_model=list[schemas.UserContractPermissionRead])
async def list_permissions(
    response: Response,
    user_id: Optional[int] = Query(default=None),
    contract_type: Optional[str] = Query(default=None),
    contract_id: Optional[int] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """S9 分页：默认 200 条/页，X-Total-Count 回传过滤后全量数。"""
    q = select(models.UserContractPermission)
    if user_id is not None:
        q = q.where(models.UserContractPermission.user_id == user_id)
    if contract_type is not None:
        q = q.where(models.UserContractPermission.contract_type == str(contract_type).strip())
    if contract_id is not None:
        q = q.where(models.UserContractPermission.contract_id == contract_id)
    q = q.order_by(
        models.UserContractPermission.contract_type,
        models.UserContractPermission.contract_id,
        models.UserContractPermission.user_id,
        models.UserContractPermission.permission_code,
    )
    rows = await paginate(db, q, response=response, limit=limit, offset=offset)
    return [schemas.UserContractPermissionRead.model_validate(r) for r in rows]


# ------------------------- 5) 矩阵视图（用户 × 码，按合同聚合） -------------------------
@router.get("/matrix", response_model=schemas.ContractPermissionMatrix)
async def permission_matrix(
    contract_type: str = Query(..., description="'supply' | 'purchase'"),
    contract_id: int = Query(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(require_permission(ADMIN_CODE)),
):
    ct = _resolve_ct(contract_type)
    if (await _fetch_contract(db, ct, contract_id)) is None:
        raise HTTPException(status_code=404, detail=f"{ct.value} 合同不存在：{contract_id}")
    rows = await list_contract_permissions(db, ct, contract_id)
    effects_by_user: dict[int, dict] = {}
    for r in rows:
        effects_by_user.setdefault(r.user_id, {})[r.permission_code] = r.effect
    users = (await db.execute(select(models.User).order_by(models.User.id))).scalars().all()
    matrix_rows = [
        schemas.ContractPermissionMatrixRow(
            user_id=u.id,
            username=u.username,
            full_name=u.full_name,
            is_active=bool(u.is_active),
            is_super_admin=has_permission(u, ADMIN_CODE),
            global_codes=list(u.permissions or []),
            contract_effects=effects_by_user.get(u.id, {}),
        )
        for u in users
    ]
    return schemas.ContractPermissionMatrix(
        contract_type=ct.value, contract_id=contract_id, rows=matrix_rows
    )


# ------------------------- 6) 某合同某码 effective 命中用户 -------------------------
@router.get(
    "/contract/{contract_type}/{contract_id}/effective-users",
    response_model=list[schemas.EffectiveUserItem],
)
async def effective_users(
    contract_type: ContractType,
    contract_id: int,
    response: Response,
    code: str = Query(..., description="权限码，必须以 contract_type + ':' 开头"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """S9 分页：默认 200 条/页，X-Total-Count 回传全量数（上限受用户数约束，量小）。"""
    if (await _fetch_contract(db, contract_type, contract_id)) is None:
        raise HTTPException(status_code=404, detail=f"{contract_type.value} 合同不存在：{contract_id}")
    if not str(code).startswith(contract_type.value + ":"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"权限码 {code!r} 必须以 '{contract_type.value}:' 开头",
        )
    result = await effective_users_for_contract(db, contract_type, contract_id, code)
    page = paginate_rows(result, response=response, limit=limit, offset=offset)
    return [schemas.EffectiveUserItem(**r) for r in page]


# ------------------------- 7) 冲突检测 -------------------------
@router.get("/conflicts", response_model=list)
async def conflicts(
    response: Response,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """S9 分页：冲突行量小（通常 <20），默认 200 条兜底；X-Total-Count 回传全量数。"""
    rows = await detect_conflicts(db)
    return paginate_rows(rows, response=response, limit=limit, offset=offset)


# ------------------------- 8) 级联清空某合同权限（合同删除时调用 / 手工清理） -------------------------
@router.post("/contract/{contract_type}/{contract_id}/cascade-delete", response_model=dict)
async def cascade_delete(
    contract_type: ContractType,
    contract_id: int,
    source: Optional[str] = Query(default="api"),
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission(ADMIN_CODE)),
):
    # 不校验合同是否存在：合同已删除后仍需可清理残留权限行（幂等）。
    deleted = await delete_contract_cascade_permissions(
        db, contract_type, contract_id, current.id
    )
    await db.commit()
    return {"ok": True, "contract_type": contract_type.value, "contract_id": contract_id, "deleted": deleted}
