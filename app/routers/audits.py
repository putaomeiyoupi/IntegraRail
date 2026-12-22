"""审计查询中心 API（仅管理员，只读，2026-09-01 新增）。

- GET /audits/contract-permissions  合同级权限变更审计（contract_permission_audit）
- GET /audits/rounding-adjustments  尾差补差审计（rounding_adjustments）
- GET /audits/numbering-templates   编号模板格式变更审计（numbering_template_audit，批 1）
- GET /audits/commissioning-permissions  调试管理节点授权变更审计
  （commissioning_permission_audit，v2.1 Q8；仅管理员）
- GET /audits/user-admin  用户管理操作审计（user_admin_audit，审计 P2-#2，2026-09-11；
  建号/改权/重置密码/签发 MCP 令牌/删号 全程留痕）
- GET /audits/mcp-search  MCP 检索/取内容审计（mcp_search_audit，`R-0041`，2026-09-23；
  五个「读内容」工具全程留痕：谁在什么时候查了什么、命中多少、是否走了明文）
- GET /audits/mcp-read  MCP 业务只读工具审计（mcp_read_audit，2026-12-22 · PLAN WP2；
  业务只读工具每次调用落一行：谁、何时、哪个工具、参数摘要、目标 id、结果、耗时）
- GET /audits/commissioning-stages  调试阶段变更审计（commissioning_stage_audit，
  `R-0161` §12.10.3 读法甲，2026-09-30；建/改/排序/前置/停用/删/跳阶段/重开 全程留痕）

审计查询中心覆盖的另外三张表已有 API，前端直接复用：
- 打印日志  print_logs            -> GET /print/logs
- 计价申请  pricing_applies / purchase_pricing_applies -> GET .../pricing-applies
- 数量/税率调整  supply/purchase_qty_adjustments -> GET .../items/{id}/adjustments
  （2026-10-17 起同一张明细调整审计表承载两个维度：数量变更与税率变更，
  一行可含其一或两者，读取侧按列是否为 NULL 判别）

权限：本模块所有端点**仅管理员**（ADMIN_CODE=user:manage）可查——
审计信息敏感，不向普通用户开放（即便其拥有合同 ACL）。与前端
「审计查询」菜单（仅管理员可见）口径一致。
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..deps import get_current_user
from ..numbering import KIND_KEYS
from ..permissions import ADMIN_CODE, has_permission

router = APIRouter(prefix="/audits", tags=["审计查询"])

_VALID_OWNER = ("supply", "purchase")
_VALID_ACTION = ("grant", "revoke", "cascade_delete")
# 用户管理审计的 action 白名单（与 models.UserAdminAudit 的 ck_user_admin_audit_action 同口径；
# 加新动作时**两处都要改**，否则合法值会被本端点以 400 挡掉）。
_VALID_USER_ADMIN_ACTION = (
    "create_user",
    "update_user",
    "reset_password",
    "issue_mcp_token",
    "delete_user",
)
# MCP 审计的工具白名单：**直接引用模型侧真源、不在此处另抄一份**。
# 抄一份的后果是静默漂移 —— 模型加了新工具、端点仍按旧名单挡 400（而 DB 的
# CheckConstraint 是跟着真源走的，于是「能写进去却查不出来」）。
_VALID_MCP_TOOL = models.MCP_AUDIT_TOOLS
# MCP 业务只读审计的白名单也**直接引用模型侧唯一真源**（理由同上）。
_VALID_MCP_READ_TOOL = models.MCP_READ_AUDIT_TOOLS
_VALID_MCP_READ_OUTCOME = models.MCP_READ_AUDIT_OUTCOMES


def _admin_only(current_user: models.User) -> None:
    if not has_permission(current_user, ADMIN_CODE):
        raise HTTPException(status_code=403, detail="审计查询仅管理员可用")


def _page_clause(page: int, size: int) -> tuple[int, int]:
    """与 print_logs 同口径：size 上限 100，page 从 1 起。"""
    limit = min(max(size, 1), 100)
    return limit, max(page - 1, 0) * limit


async def _fill_user_names(db: AsyncSession, reads: list, id_attr: str, name_attr: str) -> None:
    """把 reads 上 id_attr 对应的用户 id 批量解析为 username，写入 name_attr（避免 N+1）。"""
    ids = {getattr(r, id_attr) for r in reads if getattr(r, id_attr) is not None}
    if not ids:
        return
    names = {
        u.id: u.username
        for u in (
            await db.execute(select(models.User).where(models.User.id.in_(ids)))
        ).scalars()
    }
    for r in reads:
        setattr(r, name_attr, names.get(getattr(r, id_attr)))


@router.get(
    "/contract-permissions",
    response_model=list[schemas.ContractPermissionAuditRead],
    summary="合同权限变更审计（仅管理员）",
)
async def list_contract_permission_audits(
    contract_type: Optional[str] = None,
    contract_id: Optional[int] = None,
    action: Optional[str] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    stmt = select(models.ContractPermissionAudit).order_by(
        models.ContractPermissionAudit.id.desc()
    )
    if contract_type:
        if contract_type not in _VALID_OWNER:
            raise HTTPException(status_code=400, detail="contract_type 仅支持 supply/purchase")
        stmt = stmt.where(models.ContractPermissionAudit.contract_type == contract_type)
    if contract_id is not None:
        stmt = stmt.where(models.ContractPermissionAudit.contract_id == contract_id)
    if action:
        if action not in _VALID_ACTION:
            raise HTTPException(status_code=400, detail="action 仅支持 grant/revoke/cascade_delete")
        stmt = stmt.where(models.ContractPermissionAudit.action == action)
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.ContractPermissionAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    await _fill_user_names(db, rets, "target_user_id", "target_user_name")
    return rets


@router.get(
    "/rounding-adjustments",
    response_model=list[schemas.RoundingAdjustmentRead],
    summary="尾差补差审计（仅管理员）",
)
async def list_rounding_adjustments(
    owner_type: Optional[str] = None,
    owner_id: Optional[int] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    stmt = select(models.RoundingAdjustment).order_by(
        models.RoundingAdjustment.id.desc()
    )
    if owner_type:
        if owner_type not in _VALID_OWNER:
            raise HTTPException(status_code=400, detail="owner_type 仅支持 supply/purchase")
        stmt = stmt.where(models.RoundingAdjustment.owner_type == owner_type)
    if owner_id is not None:
        stmt = stmt.where(models.RoundingAdjustment.owner_id == owner_id)
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.RoundingAdjustmentRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "created_by", "creator")
    return rets


@router.get(
    "/commissioning-permissions",
    response_model=list[schemas.CommissioningPermissionAuditRead],
    summary="调试管理节点授权变更审计（仅管理员）",
)
async def list_commissioning_permission_audits(
    node_id: Optional[int] = None,
    stage_id: Optional[int] = None,
    action: Optional[str] = None,
    access: Optional[str] = None,
    target_user_id: Optional[int] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """调试管理授权变更（commissioning_permission_audit，append-only）。

    - 过滤：node_id / stage_id / action(grant|revoke|clear_all) / access(read|write) /
      target_user_id，均可选组合；
      ⚠️ 节点级与阶段级授权**共用本表**：``node_id`` 与 ``stage_id`` **互斥**
      （节点级填 node_id、阶段级填 stage_id），故传 ``stage_id`` 只回阶段级行、反之亦然；
    - node_name / stage_name 尽力回填：目标已删（审计不建 FK）时显示 None；
    - 分页口径与其余审计端点一致（size≤100，page 从 1 起）。
    """
    _admin_only(current_user)
    if action and action not in ("grant", "revoke", "clear_all"):
        raise HTTPException(status_code=400, detail="action 仅支持 grant/revoke/clear_all")
    if access and access not in ("read", "write"):
        raise HTTPException(status_code=400, detail="access 仅支持 read/write")
    stmt = select(models.CommissioningPermissionAudit).order_by(
        models.CommissioningPermissionAudit.id.desc()
    )
    if node_id is not None:
        stmt = stmt.where(models.CommissioningPermissionAudit.node_id == node_id)
    if stage_id is not None:
        stmt = stmt.where(models.CommissioningPermissionAudit.stage_id == stage_id)
    if action:
        stmt = stmt.where(models.CommissioningPermissionAudit.action == action)
    if access:
        stmt = stmt.where(models.CommissioningPermissionAudit.access == access)
    if target_user_id is not None:
        stmt = stmt.where(models.CommissioningPermissionAudit.target_user_id == target_user_id)
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.CommissioningPermissionAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    await _fill_user_names(db, rets, "target_user_id", "target_user_name")
    nids = sorted({r.node_id for r in rets if r.node_id is not None})
    if nids:
        names = {
            n.id: n.name for n in (
                await db.execute(select(models.ProjectNode).where(
                    models.ProjectNode.id.in_(nids)))
            ).scalars()
        }
        for r in rets:
            if r.node_id is not None:
                r.node_name = names.get(r.node_id)
    sids = sorted({r.stage_id for r in rets if r.stage_id is not None})
    if sids:
        snames = {
            s.id: s.name for s in (
                await db.execute(select(models.CommissioningStage).where(
                    models.CommissioningStage.id.in_(sids)))
            ).scalars()
        }
        for r in rets:
            if r.stage_id is not None:
                r.stage_name = snames.get(r.stage_id)
    return rets


@router.get(
    "/numbering-templates",
    response_model=list[schemas.NumberingTemplateAuditRead],
    summary="编号模板格式变更审计（仅管理员）",
)
async def list_numbering_template_audits(
    template_key: Optional[str] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """编号规则历史：谁、何时、把哪类的格式从什么改成什么（append-only）。

    template_key 过滤可选（SC/PC/…/MATERIAL，非法值 400）。
    """
    _admin_only(current_user)
    stmt = select(models.NumberingTemplateAudit).order_by(
        models.NumberingTemplateAudit.id.desc()
    )
    if template_key:
        if template_key not in KIND_KEYS:
            raise HTTPException(status_code=400, detail=f"未知的编号类型：{template_key}")
        stmt = stmt.where(models.NumberingTemplateAudit.template_key == template_key)
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.NumberingTemplateAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    return rets


@router.get(
    "/user-admin",
    response_model=list[schemas.UserAdminAuditRead],
    summary="用户管理操作审计（仅管理员）",
)
async def list_user_admin_audits(
    action: Optional[str] = None,
    target_user_id: Optional[int] = None,
    target_username: Optional[str] = None,
    actor_id: Optional[int] = None,
    only_admin_grant: bool = False,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """用户管理操作历史：谁、何时、对哪个账号做了建号/改权/重置密码/签发令牌/删号。

    审计 P2-#2 补齐的追溯入口。此前用户管理**全程无审计** —— 一个持 ``user:manage``
    的账号可以给自己加满权限、把别人降权、或重置任意账号密码（等价接管），
    事后库中毫无痕迹。

    - 过滤：``action`` 五选一（非法值 400）/ ``target_user_id`` / ``target_username``
      （包含匹配，走快照列）/ ``actor_id`` / ``only_admin_grant``，可组合；
    - ``only_admin_grant=true``（R-0146 B2）：只返回**管理员码被授予或移除**的行 ——
      判据是 ``detail.escalation`` 标记（由 ``update_user`` 写入 grant_admin / revoke_admin）。
      提权是本表里最该被看见的动作，但默认列表里它会和"改个邮箱"混在一起 ⇒ 给它一条专用查询路径；
    - ⚠️ 该筛选**必须**在后端做：前端本地过滤只能覆盖当前那一页，会漏（分页 20 条）。
    - ``target_username`` 是**冗余快照**，删号后依然可读；``target_user_id`` 会被
      FK 的 ON DELETE SET NULL 置空，故**查「某个已删账号」只能按 username 快照**；
    - 分页口径与其余审计端点一致（size≤100，page 从 1 起）。
    """
    _admin_only(current_user)
    if action and action not in _VALID_USER_ADMIN_ACTION:
        raise HTTPException(
            status_code=400,
            detail="action 仅支持 create_user/update_user/reset_password/"
                   "issue_mcp_token/delete_user",
        )
    stmt = select(models.UserAdminAudit).order_by(models.UserAdminAudit.id.desc())
    if action:
        stmt = stmt.where(models.UserAdminAudit.action == action)
    if target_user_id is not None:
        stmt = stmt.where(models.UserAdminAudit.target_user_id == target_user_id)
    if target_username and target_username.strip():
        # 转义 LIKE 元字符后再做包含匹配：否则用户输入的 % 会被当成通配符，
        # 「搜 '%' 返回全部」这种反直觉行为在审计查询里尤其容易被误读成有记录。
        q = (
            target_username.strip()
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        stmt = stmt.where(models.UserAdminAudit.target_username.ilike(f"%{q}%", escape="\\"))
    if actor_id is not None:
        stmt = stmt.where(models.UserAdminAudit.actor_id == actor_id)
    if only_admin_grant:
        # ⚠️ 必须用 ``op("->>")``，**不能**写 ``detail["escalation"].astext`` —— 后者只对 SQLAlchemy 的
        #    ``JSONB`` 比较器可用；而本列声明是 ``JSON().with_variant(JSONB(), "postgresql")``
        #    （**类型层面仍是 JSON**），索引得到的是 BinaryExpression，直接抛
        #    `AttributeError: ... has no attribute 'astext'` ⇒ 整个端点 500（2026-09-26 实测踩到）。
        #    `->>` 在 PG 上对 json/jsonb 都成立，且不依赖方言比较器。
        stmt = stmt.where(models.UserAdminAudit.detail.op("->>")("escalation").isnot(None))
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.UserAdminAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    return rets


@router.get(
    "/mcp-search",
    response_model=list[schemas.McpSearchAuditRead],
    summary="MCP 检索/取内容审计（仅管理员）",
)
async def list_mcp_search_audits(
    tool: Optional[str] = None,
    actor_id: Optional[int] = None,
    actor_username: Optional[str] = None,
    include_plaintext: Optional[bool] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """MCP「读内容」调用留痕：谁、何时、查了什么、命中多少、是否走了明文。

    `R-0041`（发布前待办册 ⑤）补齐的追溯入口。此前 MCP 侧对知识库的检索与取正文
    **零留痕** —— 一个持 MCP 令牌的账号可以把整个资料库的内容拉走，事后库中毫无痕迹。

    - 覆盖 5 个读内容工具（`kb_search` / `kb_search_chunks` / `kb_resolve_entity` /
      `kb_get_file` / `kb_get_chunk`）。`kb_health` / `kb_list_trees` 不读内容 ⇒ 不记；
    - 过滤：``tool`` 五选一（非法值 400）/ ``actor_id`` / ``actor_username``
      （包含匹配，走 users 表的**现行**用户名）/ ``include_plaintext``，可组合；
    - ``include_plaintext`` 是审计里最该有的一项（**明文访问面**）：
      ``true`` = 只看走过明文模式的调用，``false`` = 只看脱敏模式；
    - 📌 **只记检索词与计数，不记命中内容** —— 内容的可见性仍由 attachments /
      清洗块的既有 ACL 决定，审计表不复制一份内容出去；
    - 分页口径与其余审计端点一致（size≤100，page 从 1 起）。
    """
    _admin_only(current_user)
    if tool and tool not in _VALID_MCP_TOOL:
        raise HTTPException(
            status_code=400,
            detail="tool 仅支持 " + " / ".join(_VALID_MCP_TOOL),
        )
    stmt = select(models.McpSearchAudit).order_by(models.McpSearchAudit.id.desc())
    if tool:
        stmt = stmt.where(models.McpSearchAudit.tool == tool)
    if actor_id is not None:
        stmt = stmt.where(models.McpSearchAudit.actor_id == actor_id)
    if actor_username and actor_username.strip():
        # 转义 LIKE 元字符（同 user-admin 端点）：否则输入 "%" 会返回全部，
        # 在一个"证明某人没查过"的场景里，这种假阳性最容易被误读成有记录。
        q = (
            actor_username.strip()
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        stmt = stmt.join(
            models.User, models.McpSearchAudit.actor_id == models.User.id
        ).where(models.User.username.ilike(f"%{q}%", escape="\\"))
    if include_plaintext is not None:
        # 显式 is_(True/False) 而非 `== bool`：该列非空，两种写法等价，
        # 但 is_() 生成的 SQL 更直白（且不会因驱动把 bool 转成 0/1 而出意外）。
        stmt = stmt.where(models.McpSearchAudit.include_plaintext.is_(include_plaintext))
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.McpSearchAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    return rets


@router.get(
    "/mcp-read",
    response_model=list[schemas.McpReadAuditRead],
    summary="MCP 业务只读工具审计（仅管理员）",
)
async def list_mcp_read_audits(
    tool: Optional[str] = None,
    actor_id: Optional[int] = None,
    actor_username: Optional[str] = None,
    outcome: Optional[str] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """MCP 业务只读工具调用留痕（`mcp_read_audit`，PLAN WP2 / 设计 §6）。

    覆盖业务只读工具（当前登记 `contract_list` / `contract_get`，随 WP5–WP7 扩展；
    工具白名单唯一真源 = `models.MCP_READ_AUDIT_TOOLS`）。

    - 过滤：``tool``（非法值 400）/ ``actor_id`` / ``actor_username``（包含匹配，
      走 users 表的**现行**用户名，LIKE 元字符已转义）/ ``outcome``
      （``ok`` / ``denied`` / ``error``；``denied`` 仅指已通过令牌鉴权后被权限码 /
      行级 ACL / 参数校验拒绝；鉴权失败不写本表），可组合；
    - 返回按 ``id DESC`` 排序，`actor_name` 批量回填（不落库）；
    - 分页口径与其余审计端点一致（size≤100，page 从 1 起）；
    - 📌 只记参数摘要与计数，**不记返回内容**；业务工具不做脱敏（无 `include_plaintext` 列）。
    """
    _admin_only(current_user)
    if tool and tool not in _VALID_MCP_READ_TOOL:
        raise HTTPException(
            status_code=400,
            detail="tool 仅支持 " + " / ".join(_VALID_MCP_READ_TOOL),
        )
    if outcome and outcome not in _VALID_MCP_READ_OUTCOME:
        raise HTTPException(
            status_code=400,
            detail="outcome 仅支持 " + " / ".join(_VALID_MCP_READ_OUTCOME),
        )
    stmt = select(models.McpReadAudit).order_by(models.McpReadAudit.id.desc())
    if tool:
        stmt = stmt.where(models.McpReadAudit.tool == tool)
    if actor_id is not None:
        stmt = stmt.where(models.McpReadAudit.actor_id == actor_id)
    if actor_username and actor_username.strip():
        # 转义 LIKE 元字符（同 mcp-search / user-admin 端点）
        q = (
            actor_username.strip()
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        stmt = stmt.join(
            models.User, models.McpReadAudit.actor_id == models.User.id
        ).where(models.User.username.ilike(f"%{q}%", escape="\\"))
    if outcome:
        stmt = stmt.where(models.McpReadAudit.outcome == outcome)
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.McpReadAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    return rets


@router.get(
    "/commissioning-stages",
    response_model=list[schemas.StageAuditRead],
    summary="调试阶段变更审计（仅管理员，R-0161 §12.10.3 读法甲）",
)
async def list_commissioning_stage_audits(
    project_id: Optional[int] = None,
    stage_id: Optional[int] = None,
    device_id: Optional[int] = None,
    action: Optional[str] = None,
    actor_id: Optional[int] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """调试阶段**变更审计**（`commissioning_stage_audit`，append-only）。

    ⚠️ **本端点是该审计表此前唯一的读出口**（`R-0161` 对账发现的缺口：表只写不读、
    `schemas.StageAuditRead` 曾是零消费的死 schema）。设计伪代码 §6 原写
    `GET /commissioning/stages/audit` 且自标「谁来查？未定」—— 此处**按本仓既有约定**定夺：
    审计查询统一在 `/audits/*` 下、**仅管理员**（与 `commissioning-permissions` 同口径）。

    - 过滤：`project_id` / `stage_id` / `device_id` / `action` / `actor_id`，均可选组合；
      ⚠️ `device_id` 只对 `skip`（跳阶段提交）与 `reopen`（按阶段重开）事件有意义
      （其余事件是按阶段/项目发生的、`device_id` 为 NULL）；
    - `action` 封闭枚举：`sort|depend|create|update|deactivate|skip|delete|reopen`；
    - `snapshot_json`（读法甲）= 改排序/前置/依赖模式时**当场算的派生结果快照**，
      ⚠️ 只作留痕、**永不参与业务判定**；
    - 名称回填尽力而为：阶段/设备/项目**已删除**时对应 name 为 None（审计表刻意不建 FK，
      历史须可读）。
    """
    _admin_only(current_user)
    _ACTIONS = ("sort", "depend", "create", "update", "deactivate", "skip", "delete", "reopen")
    if action and action not in _ACTIONS:
        raise HTTPException(
            status_code=400, detail="action 仅支持 " + "/".join(_ACTIONS)
        )
    stmt = select(models.CommissioningStageAudit).order_by(
        models.CommissioningStageAudit.id.desc()
    )
    if project_id is not None:
        stmt = stmt.where(models.CommissioningStageAudit.project_id == project_id)
    if stage_id is not None:
        stmt = stmt.where(models.CommissioningStageAudit.stage_id == stage_id)
    if device_id is not None:
        stmt = stmt.where(models.CommissioningStageAudit.device_id == device_id)
    if action:
        stmt = stmt.where(models.CommissioningStageAudit.action == action)
    if actor_id is not None:
        stmt = stmt.where(models.CommissioningStageAudit.actor_id == actor_id)
    limit, offset = _page_clause(page, size)
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    rets = [schemas.StageAuditRead.model_validate(r) for r in rows]
    await _fill_user_names(db, rets, "actor_id", "actor_name")
    # 阶段名回填（已删 → None）
    sids = sorted({r.stage_id for r in rets if r.stage_id is not None})
    if sids:
        snames = {
            s.id: s.name for s in (
                await db.execute(select(models.CommissioningStage).where(
                    models.CommissioningStage.id.in_(sids)))
            ).scalars()
        }
        for r in rets:
            if r.stage_id is not None:
                r.stage_name = snames.get(r.stage_id)
    # 设备编号回填（已删 → None）
    dids = sorted({r.device_id for r in rets if r.device_id is not None})
    if dids:
        dcodes = {
            d.id: d.code for d in (
                await db.execute(select(models.Device).where(models.Device.id.in_(dids)))
            ).scalars()
        }
        for r in rets:
            if r.device_id is not None:
                r.device_code = dcodes.get(r.device_id)
    return rets
