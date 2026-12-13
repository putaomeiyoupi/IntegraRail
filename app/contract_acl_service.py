"""合同级多维权限 service 层（T3）。

平铺模块（原 ``app/services/``，S15 ADR 收敛，2026-09-10）。

职责
----
- grant / revoke / 批量 apply / 列表 / effective_users / 级联删除 / 冲突检测 / 审计写入。
- 本层**不做鉴权**（鉴权在 routers/contract_acl.py 的 Depends 里完成），只负责数据一致性与审计留痕。
- 事务边界由路由层持有：本层函数接收 ``db: AsyncSession``，在路由的同一事务内提交/回滚。

设计要点
--------
- ``effective = (全局 ∪ grant) − deny`` 的合并算法统一复用 ``app.contract_acl.effective_contract_codes``，
  与鉴权依赖工厂同口径，杜绝「鉴权用一个算法、列表又用另一个」的漂移。
- 写操作（grant/revoke/apply）均为 **UPSERT / 幂等**：grant 同 (user,type,id,code) 重复调用只更新 effect，
  不抛 409；revoke 同码无行直接视为成功（ok=False），便于前端反复提交。
- 所有变更落 ``contract_permission_audit``（source ∈ matrix | contract_tab | api）。
"""
import logging
from typing import Optional

from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .contract_acl import ContractType, PermissionEffect, effective_contract_codes
from .permissions import VALID_PERMISSION_CODES, ADMIN_CODE, has_permission

logger = logging.getLogger(__name__)


# ------------------------- 内部工具 -------------------------
def _prefix_ok(contract_type: ContractType, permission_code: str) -> bool:
    """权限码必须以对应合同类型前缀开头（如 supply 合同的码以 'supply:' 开头）。"""
    return str(permission_code).startswith(contract_type.value + ":")


def _norm_code(permission_code: str) -> str:
    return str(permission_code).strip()


async def _fetch_contract(
    db: AsyncSession, contract_type: ContractType, contract_id: int
) -> object:
    """返回合同 ORM 对象（supply_contracts / purchase_contracts），不存在则 None。

    两类合同 id 不全局唯一，必须按 contract_type 到对应表查。
    """
    table = models.SupplyContract if contract_type == ContractType.SUPPLY else models.PurchaseContract
    return await db.get(table, contract_id)


async def _fetch_user(db: AsyncSession, user_id: int) -> Optional[models.User]:
    return await db.get(models.User, user_id)


async def write_audit(
    db: AsyncSession,
    *,
    actor_id: int,
    target_user_id: int,
    contract_type: ContractType,
    contract_id: int,
    permission_code: Optional[str],
    action: str,
    effect: Optional[str] = None,
    source: Optional[str] = None,
) -> models.ContractPermissionAudit:
    """写一条审计记录（不单独提交，由调用方事务统一提交）。"""
    rec = models.ContractPermissionAudit(
        actor_id=actor_id,
        target_user_id=target_user_id,
        contract_type=contract_type.value,
        contract_id=contract_id,
        permission_code=permission_code,
        action=str(action),
        effect=effect,
        source=source,
    )
    db.add(rec)
    return rec


# ------------------------- grant / revoke -------------------------
async def grant_contract_permission(
    db: AsyncSession,
    *,
    user_id: int,
    contract_type: ContractType,
    contract_id: int,
    permission_code: str,
    effect: PermissionEffect = PermissionEffect.GRANT,
    granted_by: int,
    source: Optional[str] = None,
) -> tuple[models.UserContractPermission, bool]:
    """授予/拒绝某用户在指定合同上的权限码（UPSERT 幂等，无 409）。

    Args:
        effect: GRANT（追加/开放）或 DENY（即便全局拥有也在此合同收回）。
        granted_by: 操作人（审计 actor）。

    Returns:
        (row, created) —— created=True 表示新建行，False 表示更新既有行 effect。
    """
    code = _norm_code(permission_code)
    if not _prefix_ok(contract_type, code):
        raise ValueError(
            f"权限码 {code!r} 必须以 '{contract_type.value}:' 开头（合同类型 {contract_type.value}）"
        )
    if code not in VALID_PERMISSION_CODES:
        raise ValueError(f"权限码 {code!r} 不在白名单 VALID_PERMISSION_CODES 中")
    effect_val = effect.value if isinstance(effect, PermissionEffect) else str(effect)

    existing = (
        await db.execute(
            select(models.UserContractPermission).where(
                models.UserContractPermission.user_id == user_id,
                models.UserContractPermission.contract_type == contract_type.value,
                models.UserContractPermission.contract_id == contract_id,
                models.UserContractPermission.permission_code == code,
            )
        )
    ).scalars().first()

    created = False
    if existing is None:
        row = models.UserContractPermission(
            user_id=user_id,
            contract_type=contract_type.value,
            contract_id=contract_id,
            permission_code=code,
            effect=effect_val,
            granted_by=granted_by,
        )
        db.add(row)
        created = True
    else:
        row = existing
        row.effect = effect_val
        row.granted_by = granted_by

    await write_audit(
        db, actor_id=granted_by, target_user_id=user_id,
        contract_type=contract_type, contract_id=contract_id,
        permission_code=code, action="grant", effect=effect_val, source=source,
    )
    await db.flush()
    return row, created


async def revoke_contract_permission(
    db: AsyncSession,
    *,
    user_id: int,
    contract_type: ContractType,
    contract_id: int,
    permission_code: str,
    operator_id: int,
    source: Optional[str] = None,
) -> Optional[models.UserContractPermission]:
    """撤销某用户在指定合同上的权限码（幂等：无此行直接返回 None，不报错）。"""
    code = _norm_code(permission_code)
    if not _prefix_ok(contract_type, code):
        raise ValueError(
            f"权限码 {code!r} 必须以 '{contract_type.value}:' 开头（合同类型 {contract_type.value}）"
        )
    row = (
        await db.execute(
            select(models.UserContractPermission).where(
                models.UserContractPermission.user_id == user_id,
                models.UserContractPermission.contract_type == contract_type.value,
                models.UserContractPermission.contract_id == contract_id,
                models.UserContractPermission.permission_code == code,
            )
        )
    ).scalars().first()
    if row is None:
        return None
    await write_audit(
        db, actor_id=operator_id, target_user_id=user_id,
        contract_type=contract_type, contract_id=contract_id,
        permission_code=code, action="revoke", effect=row.effect, source=source,
    )
    await db.delete(row)
    await db.flush()
    return row


async def apply_contract_permissions(
    db: AsyncSession,
    *,
    user_id: int,
    contract_type: ContractType,
    contract_id: int,
    grants: dict[str, str],
    operator_id: int,
    source: Optional[str] = None,
) -> dict:
    """批量落库：把某用户在指定合同的权限设为 ``grants``（{code: 'grant'|'deny'}）。

    与现有行做 diff：期望集内且 effect 不同/缺失 → grant/deny；现有但不在期望集 → revoke。
    """
    # 规范化期望集：过滤非法前缀 / 非法码，统一 effect 取值
    desired: dict[str, str] = {}
    for raw_code, raw_eff in (grants or {}).items():
        code = _norm_code(raw_code)
        eff = str(raw_eff).strip().lower()
        if eff not in ("grant", "deny"):
            continue
        if not _prefix_ok(contract_type, code) or code not in VALID_PERMISSION_CODES:
            continue
        desired[code] = eff

    current = (
        await db.execute(
            select(models.UserContractPermission).where(
                models.UserContractPermission.user_id == user_id,
                models.UserContractPermission.contract_type == contract_type.value,
                models.UserContractPermission.contract_id == contract_id,
            )
        )
    ).scalars().all()
    current_map = {r.permission_code: r for r in current}

    granted: list[str] = []
    revoked: list[str] = []
    # 1) 期望集内的码：缺失或 effect 不同 → 写
    for code, eff in desired.items():
        if code not in current_map or current_map[code].effect != eff:
            await grant_contract_permission(
                db, user_id=user_id, contract_type=contract_type, contract_id=contract_id,
                permission_code=code, effect=PermissionEffect(eff),
                granted_by=operator_id, source=source,
            )
            granted.append(code)
    # 2) 现有但不在期望集 → 撤销
    for code, row in current_map.items():
        if code not in desired:
            await revoke_contract_permission(
                db, user_id=user_id, contract_type=contract_type, contract_id=contract_id,
                permission_code=code, operator_id=operator_id, source=source,
            )
            revoked.append(code)
    return {"granted": sorted(granted), "revoked": sorted(revoked)}


# ------------------------- 列表 -------------------------
async def list_contract_permissions(
    db: AsyncSession, contract_type: ContractType, contract_id: int
) -> list[models.UserContractPermission]:
    """列出某合同上的全部合同级权限行（按用户聚合，便于矩阵展示）。"""
    rows = (
        await db.execute(
            select(models.UserContractPermission)
            .where(
                models.UserContractPermission.contract_type == contract_type.value,
                models.UserContractPermission.contract_id == contract_id,
            )
            .order_by(models.UserContractPermission.user_id, models.UserContractPermission.permission_code)
        )
    ).scalars().all()
    return list(rows)


async def effective_users_for_contract(
    db: AsyncSession, contract_type: ContractType, contract_id: int, code: str
) -> list[dict]:
    """返回在某合同上某权限码 effective 命中的全部用户（含是否管理员直通、合同级 effect）。

    Returns:
        list of dict: {user_id, username, is_super_admin, global_codes, contract_effect, effective}
    """
    code = _norm_code(code)
    # 该合同上全部合同级行，按 user_id 聚合
    rows = (
        await db.execute(
            select(models.UserContractPermission).where(
                models.UserContractPermission.contract_type == contract_type.value,
                models.UserContractPermission.contract_id == contract_id,
            )
        )
    ).scalars().all()
    perms_by_user: dict[int, dict] = {}
    for r in rows:
        perms_by_user.setdefault(r.user_id, {})[r.permission_code] = r.effect

    users = (await db.execute(select(models.User))).scalars().all()
    out: list[dict] = []
    for u in users:
        is_admin = has_permission(u, ADMIN_CODE)
        # 注意：effective_contract_codes 期望 perms_map 以 (contract_type, contract_id)
        # 为键（与 get_user_contract_perms 同口径）；本函数已按当前合同过滤出
        # perms_by_user[user_id] = {code: effect}，需再包一层 (type, id) 键。
        perms_map = {(contract_type.value, contract_id): perms_by_user.get(u.id, {})}
        effective = effective_contract_codes(
            u.permissions or [], perms_map,
            contract_type, contract_id, is_super_admin=is_admin,
        )
        if code in effective:
            out.append({
                "user_id": u.id,
                "username": u.username,
                "is_super_admin": is_admin,
                "global_codes": list(u.permissions or []),
                "contract_effect": perms_by_user.get(u.id, {}).get(code),
                "effective": True,
            })
    return out


# ------------------------- 级联删除 -------------------------
async def delete_contract_cascade_permissions(
    db: AsyncSession, contract_type: ContractType, contract_id: int, operator_id: int
) -> int:
    """删除某合同时，清空该合同上的全部合同级权限行（显式级联，因无原生 FK）。

    Returns:
        被清空的行数。
    """
    rows = (
        await db.execute(
            select(models.UserContractPermission).where(
                models.UserContractPermission.contract_type == contract_type.value,
                models.UserContractPermission.contract_id == contract_id,
            )
        )
    ).scalars().all()
    for r in rows:
        await write_audit(
            db, actor_id=operator_id, target_user_id=r.user_id,
            contract_type=contract_type, contract_id=contract_id,
            permission_code=r.permission_code, action="cascade_delete", effect=r.effect,
        )
        await db.delete(r)
    await db.flush()
    return len(rows)


# ------------------------- 冲突检测 -------------------------
async def detect_conflicts(db: AsyncSession) -> list[dict]:
    """检测合同级权限配置中的「隐患」（不影响运行，但可能导致管理员误判 effective 结果）。

    当前识别两类：
    - ``deny_on_superadmin``：对拥有 user:manage 的用户设了合同级 DENY；因 super-admin 直通，
      该 DENY 永不生效，等于无效配置。
    - ``deny_without_global``：用户全局权限中并无该码，却对此码设了 DENY；DENY 收的是「本就
      没有的能力」，属 no-op，多半是配置笔误。

    Returns:
        list of conflict dict（可能为空）。
    """
    rows = (await db.execute(select(models.UserContractPermission))).scalars().all()
    users = {
        u.id: u for u in (await db.execute(select(models.User))).scalars().all()
    }
    conflicts: list[dict] = []
    for r in rows:
        u = users.get(r.user_id)
        if u is None:
            continue
        if r.effect == PermissionEffect.DENY.value:
            is_admin = has_permission(u, ADMIN_CODE)
            if is_admin:
                conflicts.append({
                    "type": "deny_on_superadmin",
                    "user_id": r.user_id,
                    "contract_type": r.contract_type,
                    "contract_id": r.contract_id,
                    "permission_code": r.permission_code,
                    "note": "目标用户为管理员（user:manage），合同级 DENY 对其不生效（super-admin 直通），该配置无效。",
                })
            if r.permission_code not in (u.permissions or []):
                conflicts.append({
                    "type": "deny_without_global",
                    "user_id": r.user_id,
                    "contract_type": r.contract_type,
                    "contract_id": r.contract_id,
                    "permission_code": r.permission_code,
                    "note": "用户全局权限中并无该码，DENY 为无效降权（no-op），可能是配置笔误。",
                })
    return conflicts
