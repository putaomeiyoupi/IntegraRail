"""合同级多维权限：枚举 + 请求级缓存 + effective 解析 + 依赖工厂。

本模块 **零改动** ``app/permissions.py`` 的 ``require_permission`` / ``require_any``
（80+ 调用点逐字不变），仅新增一套「合同级」依赖工厂，叠加在现有
「用户直连全局权限（users.permissions）」之上。

设计要点
--------
- 枚举 ``ContractType`` / ``PermissionEffect`` 仅定义于此，全项目从本文件引用（禁止第二份定义）。
- 请求级懒加载 + 缓存：仅合同级路由首次按 ``user_id`` 拉一次合同级权限行，
  挂 ``request.state``；同一请求后续调用直接命中，不跨请求、不入 JWT、不进全局变量。
- 合并算法：``effective = (全局 ∪ grant) − deny``。
- ``user:manage`` 管理员（super-admin）直通该类型全部码（运维/排障不被合同级拦截）。
- 空表时所有用户行为与原系统完全一致（仅依赖全局 ``users.permissions``）。

**不并入共享树形 ACL 引擎**（``app/acl_engine.py``，S8 归一化）：本模块是平铺
``(contract_type, contract_id, permission_code)`` 行 + effect 的集合运算语义
（``effective = (全局 ∪ grant) − deny``），无 parent/子树概念，缓存模型也不同
（请求级 ``request.state`` vs 进程级 TTL）——强行并入是反向适配，理由逐条见
``docs/spec_s8_acl_dedup_2026-09-09.md`` §2.4。
"""
import logging
from enum import Enum

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .database import get_db
from .deps import get_current_user
from .permissions import (
    ADMIN_CODE, READ_IMPLIED_BY, VALID_PERMISSION_CODES, has_permission,
)
from . import models

logger = logging.getLogger(__name__)

# 请求级缓存键（挂在 request.state 上，不跨请求、不入 JWT、不进全局变量）。
_CONTRACT_PERMS_KEY = "_contract_perms_cache"


class ContractType(str, Enum):
    """合同类型：供货 / 采购。

    采用 Python ``str, Enum`` 提供类型安全 + 数据库 ``String(20)`` 落地 + CHECK 约束
    （非原生 PG ENUM），规避迁移坑（详见 docs/contract-acl-task-decomposition.md §3.1）。
    """

    SUPPLY = "supply"
    PURCHASE = "purchase"


class PermissionEffect(str, Enum):
    """合同级作用：授予 / 拒绝。"""

    GRANT = "grant"   # 授予：在指定合同上拥有该码（含全局未拥有时追加）
    DENY = "deny"     # 拒绝：即便全局拥有，也在此合同上收回（覆盖全局）


def _warn_contract_code(where: str, code: str) -> None:
    """构造期软告警：合同级权限码若不在白名单内，启动时提示（不阻断启动）。

    权限码写错（如 ``supply:wirte``）会让该依赖对所有用户恒返回 403，且现象与
    「确实没授权」完全一致，线上极难定位，故在应用导入期就把它喊出来。
    """
    if code not in VALID_PERMISSION_CODES:
        logger.warning(
            "%s 引用了未在权限白名单中登记的权限码：%s —— 该依赖将对所有用户恒返回 403，"
            "请核对拼写或先在 permissions._CATALOG 中登记",
            where, code,
        )


# ------------------------- 权限行装载（聚合法单一真源） -------------------------
async def load_contract_perms(db: AsyncSession, user_id: int) -> dict:
    """装载某用户全部合同级权限行 → ``{(contract_type, contract_id): {code: effect}}``。

    **聚合法单一真源**：Web 侧 ``get_user_contract_perms``（请求级 ``request.state`` 缓存）
    与 MCP 侧 ``mcp/visible.py::_contract_visible``（MCP 无 Request，用调用级 ``memo`` 达到
    同等「一次检索装载一次」）共用本函数，避免出现第二套聚合口径（评审 §5.2 缺口 1 的
    修复要求：**对齐**而非另起判定）。

    只做装载、不做判定；判定一律走 ``effective_contract_codes`` / ``contract_is_visible``。
    """
    rows = (
        await db.execute(
            select(models.UserContractPermission).where(
                models.UserContractPermission.user_id == user_id
            )
        )
    ).scalars().all()
    perms: dict = {}
    for r in rows:
        key = (r.contract_type, r.contract_id)
        perms.setdefault(key, {})[r.permission_code] = r.effect
    return perms


# ------------------------- 请求级缓存加载 -------------------------
async def get_user_contract_perms(
    request: Request,
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """请求级懒加载 + 缓存：首次按 ``user_id`` 拉全部合同级权限行并缓存。

    返回 ``{(contract_type, contract_id): {permission_code: effect}}``。
    非合同级路由不会调用本函数 → 零额外 SQL（除本次）。同一请求后续调用直接命中。

    缓存语义（务必保持）：键挂在 ``request.state``，每个请求首次加载，同请求后续调用
    直接返回缓存；不跨请求、不入 JWT、不进全局变量（避免并发串号）。
    """
    cached = getattr(request.state, _CONTRACT_PERMS_KEY, None)
    if cached is not None:
        return cached
    perms = await load_contract_perms(db, user.id)
    setattr(request.state, _CONTRACT_PERMS_KEY, perms)
    return perms


# ------------------------- effective 合并算法 -------------------------
def effective_contract_codes(
    global_codes: list,
    perms_map: dict,
    contract_type: ContractType,
    contract_id: int,
    *,
    is_super_admin: bool = False,
) -> set:
    """合同级有效权限 = (全局 ∪ grant) − deny，再按「有写必有读」做闭包。

    - super-admin（``user:manage``）直接返回该类型全部码（``code`` 以
      ``contract_type.value + ':'`` 开头），跳过全局/合同计算（运维直通）。
    - 普通用户：``scoped = perms_map.get((contract_type.value, contract_id), {})``；
      ``granted = {c for c,e if e==GRANT}``；``denied = {c for c,e if e==DENY}``；
      返回 ``(set(global) ∪ granted) − denied``。
    - 🔴 **闭包（2026-11-13，`R-0147` 在合同级的落点）**：上面算出的集合若含
      ``X:write`` 而不含 ``X:read``，则把 ``X:write`` 去掉。理由：全局层由
      ``permissions.assert_read_implied`` **禁止**建出「有写无读」的账号（400），
      合同级若不做同一收口，管理员一次「拒绝读」就能造出「看不见却能改」——
      实测 ``GET /supply-contracts/{id}`` 403、``POST .../shipments`` 422
      （＝权限已通过）。「不让看」要成立，就必须连写一起挡住，否则隐藏形同虚设。
      闭包放在**这一个函数**里（不是 UI 联动、也不是 apply 校验）⇒ ``can_write``、
      所有写端点、列表可见性自动同口径，且**绕不过 API**。

    ⚠️ 闭包是**单向**的：只删「没有读的写」，不会凭空补读，也不会影响读本身
    （「拒绝读」的语义仍是「这份合同对他不可见」，只是不可见即不可改）。
    """
    if is_super_admin:
        prefix = contract_type.value + ":"
        return {c for c in VALID_PERMISSION_CODES if c.startswith(prefix)}
    scoped = perms_map.get((contract_type.value, contract_id), {}) or {}
    granted = {c for c, e in scoped.items() if e == PermissionEffect.GRANT.value}
    denied = {c for c, e in scoped.items() if e == PermissionEffect.DENY.value}
    codes = (set(global_codes or []) | granted) - denied
    # 有写必有读：写码在、读码不在 ⇒ 写码不生效
    codes -= {w for w, r in READ_IMPLIED_BY.items() if w in codes and r not in codes}
    return codes


def contract_explicitly_denied(
    perms_map: dict,
    contract_type: ContractType,
    contract_id: int,
    code: str,
) -> bool:
    """该合同上是否**显式 DENY** 了 ``code``（与"没有该码"区分开）。

    用途：`logistics:read` 的下单操作者本来就没有 `purchase:read`，若用
    ``contract_is_visible`` 判可见性会把他自己的候选全部滤掉（实测 200 + 空列表）。
    故这类旁路只在"**没有显式 DENY**"时放行 —— DENY 优先级高于任何全局码，
    与本项目 ACL 的一贯语义一致。
    """
    scoped = perms_map.get((contract_type.value, contract_id), {}) or {}
    return scoped.get(code) == PermissionEffect.DENY.value


def contract_has_code(
    user,
    perms_map: dict,
    contract_type: ContractType,
    contract_id: int,
    code: str,
) -> bool:
    """该用户在某合同上是否拥有 ``code``（= 后端各写端点的真实判据）。

    与 ``require_contract_permission`` 的 checker **逐字同源**（都走
    ``effective_contract_codes`` + super-admin 直通），供读模型派生
    ``can_write`` —— 前端据此显隐按钮，避免「全局码有但本合同被 DENY」
    或「全局码无但本合同被 GRANT」两类误判。
    """
    effective = effective_contract_codes(
        user.permissions or [], perms_map, contract_type, contract_id,
        is_super_admin=has_permission(user, ADMIN_CODE),
    )
    return code in effective


def contract_write_denied_detail(
    effective: set,
    contract_type: ContractType,
    contract_id: int,
    code: str,
    *,
    action: str,
) -> str:
    """跨合同联动写被拒时的 **403 文案**：点名缺哪个码，并解释「有写必有读」。

    为什么不能只回一句「无相应权限」（2026-11-13）：合同级落地闭包后，
    「授了写但读无效」与「压根没授写」在 ``effective`` 上是**同一个结果**。
    只说「无权限」，运维会以为授权没生效、或去查错的地方；而这个坑恰恰是
    「已经授了写，但没授读」——必须直接说出来。

    Args:
        effective: 已算好的有效码集合（调用方通常刚算过，避免重复查）。
        contract_type / contract_id: 被跨合同写入的目标合同。
        code: 本应生效的写码（如 ``purchase:write``）。
        action: 业务动作描述（进文案，如「联动下单」「删除联动单」）。

    Returns:
        可直接作为 ``HTTPException(detail=...)`` 的中文说明。
    """
    read_code = READ_IMPLIED_BY.get(code)
    kind = {"supply": "供货", "purchase": "采购"}.get(contract_type.value, contract_type.value)
    if read_code and read_code not in effective:
        return (
            f"无权限执行「{action}」：它会写入{kind}合同 #{contract_id}，而当前账号在该合同上"
            f"没有 {read_code}（查看权限）。按「有写必有读」（可见是写的前提），"
            f"只授 {code} 而不授 {read_code} 时写不生效；"
            f"请联系管理员在「用户管理 → 资源授权 → 合同级」同时授予该合同的查看与编辑。"
        )
    return (
        f"无权限执行「{action}」：它会写入{kind}合同 #{contract_id}，而当前账号在该合同上"
        f"缺 {code}（编辑权限）。请联系管理员在「用户管理 → 资源授权 → 合同级」授予该合同的编辑。"
    )


# ------------------------- 依赖工厂 -------------------------
def require_contract_permission(code: str, contract_type: ContractType):
    """返回一个 FastAPI 依赖：当前用户在指定合同上是否拥有 ``code``。

    构造期校验 ``code`` 非空且以 ``contract_type.value + ':'`` 开头（否则
    ``ValueError`` 启动即失败，仿 ``require_permission`` 防呆——空码/错前缀会让该接口
    对所有用户恒返回 403，排查时毫无线索）。

    绑定路径参数 ``cid``（与 supply / purchase 路由的 ``{cid}`` 同名），仅当
    ``code ∈ effective`` 放行，否则 403。
    """
    if not code or not str(code).strip():
        raise ValueError(
            "require_contract_permission() 的权限码不能为空：空码会使该接口对所有用户恒返回 403。"
            "若某接口本就只需「已登录」，请直接依赖 get_current_user。"
        )
    if not str(code).startswith(contract_type.value + ":"):
        raise ValueError(
            f"require_contract_permission({code!r}) 的权限码前缀必须匹配合同类型 "
            f"{contract_type.value!r}（应为 {contract_type.value}: 开头），"
            f"否则该接口对所有用户恒返回 403。"
        )
    _warn_contract_code(f"require_contract_permission({code})", code)

    async def checker(
        cid: int,
        user: models.User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
        perms_map: dict = Depends(get_user_contract_perms),
    ) -> models.User:
        is_super_admin = has_permission(user, ADMIN_CODE)
        effective = effective_contract_codes(
            user.permissions or [], perms_map, contract_type, cid,
            is_super_admin=is_super_admin,
        )
        if code in effective:
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"无权限执行该操作（缺少 {code}，合同范围 {contract_type.value}:{cid}）",
        )

    return checker


def require_contract_any(*codes: str, contract_type: ContractType):
    """同构合同级版本：拥有任一码即在指定合同上放行；空 codes 或前缀不符启动即 ``ValueError``。"""
    if not codes:
        raise ValueError(
            "require_contract_any() 必须至少传入一个权限码：不传会使该接口对所有用户恒返回 403。"
        )
    for code in codes:
        if not code or not str(code).strip():
            raise ValueError(
                "require_contract_any() 的权限码不能为空：空码会使该接口对所有用户恒返回 403。"
            )
        if not str(code).startswith(contract_type.value + ":"):
            raise ValueError(
                f"require_contract_any({code!r}) 的权限码前缀必须匹配合同类型 "
                f"{contract_type.value!r}（应为 {contract_type.value}: 开头），"
                f"否则该接口对所有用户恒返回 403。"
            )
        _warn_contract_code(f"require_contract_any({code})", code)

    async def checker(
        cid: int,
        user: models.User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
        perms_map: dict = Depends(get_user_contract_perms),
    ) -> models.User:
        is_super_admin = has_permission(user, ADMIN_CODE)
        effective = effective_contract_codes(
            user.permissions or [], perms_map, contract_type, cid,
            is_super_admin=is_super_admin,
        )
        if set(codes) & effective:
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"无权限执行该操作（需要以下合同级权限之一：{', '.join(codes)}，"
            f"合同范围 {contract_type.value}:{cid}）",
        )

    return checker


# ------------------------- 统一依赖工厂（A-AC8 防遗漏的核心封装） -------------------------
def _contract_type_from_code(code: str) -> "ContractType":
    """从权限码前缀自动推导 ``ContractType``（防止 code 前缀与 ContractType 不匹配）。

    约定（全项目单一真源，见 docs/contract-acl-task-decomposition.md §3）：
      - ``supply:`` 前缀 → ``ContractType.SUPPLY``
      - ``purchase:`` 前缀 → ``ContractType.PURCHASE``

    Returns:
        对应的 ``ContractType``。

    Raises:
        ValueError: 码前缀无法映射到任一合同类型（启动期即失败，防「恒 403」笔误）。
    """
    for ct in ContractType:
        if code.startswith(ct.value + ":"):
            return ct
    raise ValueError(
        f"无法从权限码 {code!r} 推导合同类型：前缀必须为 'supply:' 或 'purchase:'"
    )


def make_contract_dep(code: str):
    """返回 FastAPI 依赖：在某合同上校验 ``code``，ContractType 由 code 前缀自动推导。

    用法（drop-in 替换现有 ``require_permission``）：
      - 列表外子资源：``dependencies=[Depends(make_contract_dep("supply:read"))]``
      - 写端点需要 user 对象：``current: models.User = Depends(make_contract_dep("supply:write"))``

    返回的 checker 签名与 ``require_contract_permission`` 一致（绑定 cid / user / db /
    perms_map，放行返回 ``models.User``），因此既可用于 ``dependencies=[]`` 也可用于内联
    参数。返回的 checker 上打 ``acl_scope="contract"`` 标记，供 A-AC8 护栏识别。

    零新增算法：内部直接复用 ``require_contract_permission`` + ``_contract_type_from_code``，
    合并逻辑仍只在 ``effective_contract_codes`` 一处。
    """
    ct = _contract_type_from_code(code)
    base = require_contract_permission(code, ct)

    async def checker(
        cid: int,
        user: models.User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
        perms_map: dict = Depends(get_user_contract_perms),
    ) -> models.User:
        await base(cid, user, db, perms_map)
        # 2026-12-28（H-07 口径 A）：合同级**写**依赖统一挡「已关闭」合同 ——
        # closed 只读，恢复走管理员 reopen（POST /{side}-contracts/{cid}/reopen）。
        # 单点收口：所有 downstream 写端点都挂本依赖，新增写端点自动受保护。
        if code.endswith(":write"):
            from .contract_rules import ensure_contract_open_by_id
            await ensure_contract_open_by_id(
                db, side=ct.value, contract_id=cid, action="执行该写操作"
            )
        return user

    # 给内部 closure 打标记（FastAPI 把 closure 存为 Depends.dependency 可反射），
    # A-AC8 路由扫描护栏据此识别「合同级依赖」。
    try:
        setattr(checker, "acl_scope", "contract")
        setattr(checker, "acl_code", code)
        setattr(checker, "acl_contract_type", ct.value)
    except Exception:  # noqa: BLE001 -- 极少数情况下闭包不可写属性时忽略，不影响鉴权
        pass
    return checker


# ------------------------- 明细级依赖工厂（路径为 /items/{item_id}/... 的子资源） -------------------------
def make_contract_item_dep(code: str, *, item_model, block_if_closed: bool = False):
    """返回 FastAPI 依赖：在某合同**明细**上校验 ``code``，ContractType 由 code 前缀自动推导。

    用于「明细级」路由（路径形如 ``/items/{item_id}/...`` 或 ``/items/{item_id}``，
    **没有** 合同级 ``{cid}`` 路径参数）。``make_contract_dep`` 的 checker 绑定 ``cid: int``，
    对这类路由会因缺 ``{cid}`` 而被 FastAPI 当成必填 query 参数（导致 422），故此处专门：
    先按 ``item_id`` 查出明细、取其 ``contract_id``，再复用 ``effective_contract_codes``
    做合同级校验。合并算法仍只在 ``effective_contract_codes`` 一处（单一真源）。

    Args:
        code: 权限码，如 ``"supply:write"`` / ``"purchase:read"``（前缀决定 ContractType）。
        item_model: 明细 ORM 模型（``models.SupplyItem`` / ``models.PurchaseItem``），
            必须含 ``contract_id`` 字段。

    Returns:
        一个 FastAPI 依赖（async checker），签名绑定 ``item_id / user / db / perms_map``，
        放行返回 ``models.User``，因此既可用于 ``dependencies=[]`` 也可用于内联参数
        ``current: models.User = Depends(make_contract_item_dep(...))``。

    标记的 ``acl_scope="contract"`` / ``acl_kind="item"`` 供 A-AC8 护栏识别（与
    ``make_contract_dep`` 同口径，仅 ``acl_kind`` 区分命中维度）。
    """
    ct = _contract_type_from_code(code)
    _warn_contract_code(f"make_contract_item_dep({code})", code)

    async def checker(
        item_id: int,
        user: models.User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
        perms_map: dict = Depends(get_user_contract_perms),
    ) -> models.User:
        item = await db.get(item_model, item_id)
        if item is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="明细不存在",
            )
        contract_id = getattr(item, "contract_id", None)
        if contract_id is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="明细未关联合同，无法定位合同级权限",
            )
        is_super_admin = has_permission(user, ADMIN_CODE)
        effective = effective_contract_codes(
            user.permissions or [], perms_map, ct, contract_id,
            is_super_admin=is_super_admin,
        )
        if code in effective:
            # 2026-12-28（H-07 口径 A）：删除/调整明细这类「纯写」端点由调用方置
            # block_if_closed=True ⇒ 合同已关闭时 400；改备注（update 明细）刻意不加，
            # 关闭后仍允许按编辑边界只改备注（已由 ensure_item_edit 限定）。
            if block_if_closed:
                from .contract_rules import ensure_contract_open_by_id
                await ensure_contract_open_by_id(
                    db, side=ct.value, contract_id=contract_id, action="修改或删除该明细"
                )
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"无权限执行该操作（缺少 {code}，明细所属合同 {ct.value}:{contract_id}）",
        )

    try:
        setattr(checker, "acl_scope", "contract")
        setattr(checker, "acl_kind", "item")
        setattr(checker, "acl_code", code)
        setattr(checker, "acl_contract_type", ct.value)
    except Exception:  # noqa: BLE001 -- 极少数情况下闭包不可写属性时忽略，不影响鉴权
        pass
    return checker


# ------------------------- 列表过滤辅助（Q3=(i) 仅修安全） -------------------------
def contract_is_visible(
    global_codes,
    perms_map: dict,
    contract_type: "ContractType",
    contract_id: int,
    *,
    is_super_admin: bool = False,
) -> bool:
    """该用户能否在列表看到该合同（effective 含 ``{type}:read`` 即可）。

    直接复用 ``effective_contract_codes``（合并算法单一真源）：``effective = (全局 ∪ grant) − deny``
      - super-admin（``is_super_admin=True``）→ 返回该类型全部码，恒可见；
      - 普通用户：被 DENY 的 ``{type}:read`` 排除；仅有 GRANT（无全局 read）也纳入。

    列表端点据此过滤：DENY 的合同不出现，GRANT-only 用户的被授权合同出现，
    与子资源 gate 复用同一套 effective 语义，消除绕过（F-001）。
    """
    return (contract_type.value + ":read") in effective_contract_codes(
        global_codes or [], perms_map, contract_type, contract_id,
        is_super_admin=is_super_admin,
    )
