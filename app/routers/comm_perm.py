"""调试 · 节点级权限（R-0336 4B：从 commissioning.py 按域拆出）。"""
"""调试管理 API（v2.4 调试前置条件 + v2.3 冻结单维化 + v2.1.2 模板快照，2026-09-08）

蓝图：docs/system_design_commissioning.md v2.1 + v2.2 + v2.3 + v2.4 变更块。关键语义速记：
- 双树：项目树 project_nodes（任意深度，根=项目）+ 每项目一棵系统分类树
  commissioning_categories（任意深度，叶子挂模板）。
- 设备 = 一张调试表格：挂 项目树叶子 × 该项目分类树叶子；status={pending,passed,failed}；
  passed=最近一次提交全项通过=调试完成（锁定）；reopen 可重开一轮。
- 模板快照（v2.1.2）：批量生成设备时复制模板 items 为设备 items 快照；此后模板增/改/删
  均不影响已生成设备（提交轮次/修订以设备快照为准）；删模板不再被设备引用阻断
  （devices.template_id FK ON DELETE SET NULL）。⚠️ 推翻 v2.1「模板 items 变更只影响后续
  提交轮次」的活引用设计（用户拍板 2026-09-08「生成即快照」）。
- 调试前置条件（v2.4）：模板 preconditions（JSONB [{name,remark?}]，0~n 可选，行样式同
  调试项）→ 批量生成设备时随快照复制（devices.preconditions）；调试提交时先逐条勾选
  「确认」（纯展示勾选，UI 门禁），**不计入「全项通过」推导、不随记录落库、不进历史明细**。
- 冻结/滞留（v2.3 单维，用户拍板 2026-09-08）：**各树只管自己的直接资源**——
  · 项目树：宿主叶子节点加子层 → 该节点直接设备冻结（frozen_node，唯一冻结维度），
    要求迁移设备；与生成这些设备的模板无关、与分类树无关；解冻 = 删子层恢复叶子 /
    relocate 迁到叶子节点（只清 frozen_node）。
  · 分类树：宿主叶子分类加子层 → 只**滞留该分类下的模板**（模板冻结：不可再用于生成，
    可迁移到叶子分类恢复）；**不再冻结设备**（原 `devices.frozen_cat` 列已随迁移 `0002` 删除）。
  ⚠️ 推翻 v2.2「双维度独立（分类维度也冻结设备）」与 v2.1.1「仅分类冻结设备」：
  冻结概念收窄到设备所在的项目树；模板侧用「滞留」表达（v2.1.1 起既有的提示机制）。
- 调试记录 = 一轮提交：逐调试项 result → commissioning_record_items（逐轮快照）；
  record.result 全项推导；devices.status 与最近一次记录同事务同步。
- 编号/命名（v2.5）：模板**不保存** no_prefix/no_start/no_length/device_name_pattern——
  设备 code/name 由「批量生成设备」入参即时生成（前缀必填、起始缺省 1、补零可空、
  名称规则 {SEQ}/{NO} 可空）；记录号 record_no 走 numbering "CR"。
- 权限：commissioning:read/write/report + 项目树节点级 ACL（任意节点+子树，
  app/commissioning_perm.py；super-admin 直通；未配置授权树开放）。
铁律（见 DEV_CODING_GUIDE §3.3）：写操作 commit 必须在其全部回写之后一次性执行。
"""
from typing import Any, cast, Dict, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..permissions import has_permission, require_permission, ADMIN_CODE





router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ============================== 7. 权限管理（节点级 ACL） ==============================
@router.get("/perm/matrix", response_model=schemas.CommissioningMatrixRead)
async def permission_matrix(
    max_grants: int = Query(1000, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """权限矩阵载荷（对齐资料库 ACL widget；前端按用户勾选节点读/写）。

    - users：活跃且非 admin 用户（admin 恒直通无需授权行，同 library_acl）；
      附 global_read/global_write（是否持 commissioning:read/write 模块码）供管理员判断；
    - nodes：全量项目树（扁平 + level/has_children/frozen 标注）；
    - grants：现存授权行（前端以此做格子初始态，保存时 diff 出 grant=True/False）。

    S9：矩阵载荷是**单值复合对象**，grants 是前端 diff 保存的初始态——切片会导致
    页外授权行在下次保存时被静默 revoke（数据丢失），故不做 offset 切片，仅以
    max_grants 硬上限兜底，超出 400（与树端点同口径）。
    """
    users = (await db.execute(
        select(models.User).where(models.User.is_active.is_(True))
        .order_by(models.User.id))).scalars().all()
    nodes = (await db.execute(select(models.ProjectNode).order_by(
        models.ProjectNode.sort_order, models.ProjectNode.id))).scalars().all()
    grants = (await db.execute(select(models.UserProjectPermission))).scalars().all()
    if len(grants) > max_grants:
        raise HTTPException(
            400, f"授权行数 {len(grants)} 超过单次上限 {max_grants}，矩阵载荷需全量，请收敛授权规模")
    child_map: dict[int, list] = {}
    for n in nodes:
        if n.parent_id is not None:
            child_map.setdefault(n.parent_id, []).append(n.id)
    frozen_by_node = {}
    drow = (await db.execute(
        select(models.Device.project_node_id, func.count(models.Device.id))
        .where(models.Device.is_frozen.is_(True)).group_by(models.Device.project_node_id))).all()
    for r in drow:
        frozen_by_node[r[0]] = r[1]
    level_of = {}
    stack = [(n.id, 1) for n in nodes if n.parent_id is None]
    while stack:
        nid, lv = stack.pop()
        level_of[nid] = lv
        for c in child_map.get(nid, []):
            stack.append((c, lv + 1))
    uname = {u.id: u.username for u in users}
    return schemas.CommissioningMatrixRead(
        users=[{
            "id": u.id, "username": u.username, "full_name": u.full_name,
            "global_read": "commissioning:read" in (u.permissions or []),
            "global_write": "commissioning:write" in (u.permissions or []),
        } for u in users if not has_permission(u, ADMIN_CODE)],
        nodes=[schemas.ProjectNodeRead(
            id=n.id, contract_id=n.contract_id,
            parent_id=n.parent_id, name=n.name, node_type=n.node_type,
            level=level_of.get(n.id, 1), has_children=n.id in child_map,
            frozen_device_count=frozen_by_node.get(n.id, 0)) for n in nodes],
        grants=[schemas.CommissioningPermRowRead(
            id=g.id, user_id=g.user_id, username=uname.get(g.user_id),
            node_id=g.node_id, access=cast('Literal["read", "write"]', g.access)) for g in grants],
    )


async def _apply_perm_diff(
    db: AsyncSession,
    actor: models.User,
    items: list,
    *,
    key_attr: str,
    # R-0320：原来标 `type` —— mypy 认为它是内置 type，`model.user_id` 就报 attr-defined。
    #   实际传的是 SQLAlchemy 模型类（动态），Any 才对。
    model: Any,
    audit_model: Any,
    audit_target_column: str,
    target_label: str,
    validate_target,
    forbid_admin_msg: str,
) -> tuple:
    """**节点级 ACL 与阶段级授权共用的 diff 应用器**（`R-0161` §9-B10 拍板）。

    ⚠️ **为什么抽象**：`/perm/save`（`node_id`）与 `/perm/stage-save`（`stage_id`）的保存语义
    **逐字相同**（幂等 grant/revoke、no-op 不重复审计、前置校验用户合法），只有「目标」这一维
    不同。拍板要求 **新端点 + 抽公共函数**，而非「复用加 `target_type` 字段」（会让形状变得含混），
    也**不是复制 60 行**（两份 diff 逻辑必然漂移）。

    参数化点全部集中在「目标」：
    - `key_attr` / `model` / `audit_target_column`：目标 id 的字段名、授权表、审计表列名；
    - `validate_target`：目标合法性校验（节点存在 / 阶段存在且属本项目）；
    - `forbid_admin_msg`：误给 admin 授权时的文案（措辞因目标不同而不同）。

    ⚠️ **审计**：`grant` 建行时写 `action='grant'`、`revoke` 删行时写 `action='revoke'`；
    已存在（或本就不存在）⇒ **no-op 且不重复审计**（幂等）。`source` 两个端点各传 `'matrix'`。
    ⚠️ **`audit_target_column` 必须与目标维一致**（节点级=`node_id` / 阶段级=`stage_id`）——
    2026-09-29 给 `commissioning_permission_audit` 补了 `stage_id` 列，**不再用 node_id 占位**
    （占位会让「阶段授权给了谁」在审计里查不出来）。两列互斥、无 FK，语义由非空列决定。
    ⚠️ **`access` 阶段侧恒 `'write'`**（由 `StagePermSaveItem` 默认值保证），本函数照单存，不做特判。
    """
    granted, revoked = 0, 0
    if not items:
        return granted, revoked
    seen_users: Dict[int, models.User] = {}
    target_ids = sorted({getattr(i, key_attr) for i in items})
    targets = await validate_target(db, target_ids)
    for it in items:
        tid = getattr(it, key_attr)
        u = seen_users.get(it.user_id)
        if u is None:
            u = await db.get(models.User, it.user_id)
            if u is None:
                raise HTTPException(400, f"授权目标用户不存在（id={it.user_id}）")
            if not u.is_active:
                raise HTTPException(400, f"用户「{u.username}」已停用，不能授权")
            if has_permission(u, ADMIN_CODE):
                raise HTTPException(400, forbid_admin_msg.format(username=u.username))
            seen_users[it.user_id] = u
        if tid not in targets:
            raise HTTPException(400, f"{target_label}不存在（id={tid}）")
        existing = (await db.execute(
            select(model).where(
                model.user_id == it.user_id,
                getattr(model, key_attr) == tid,
                model.access == it.access,
            )
        )).scalars().first()
        if it.grant:
            if existing is None:
                db.add(model(
                    user_id=it.user_id, **{key_attr: tid},
                    access=it.access, granted_by=actor.id))
                db.add(audit_model(
                    actor_id=actor.id, target_user_id=it.user_id,
                    **{audit_target_column: tid},
                    access=it.access, action="grant", source="matrix"))
                granted += 1
        else:
            if existing is not None:
                db.add(audit_model(
                    actor_id=actor.id, target_user_id=it.user_id,
                    **{audit_target_column: tid},
                    access=it.access, action="revoke", source="matrix"))
                await db.delete(existing)
                revoked += 1
    return granted, revoked


@router.post("/perm/save", response_model=schemas.CommissioningPermSaveResult)
async def save_permissions(
    body: schemas.CommissioningPermSaveRequest,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """应用矩阵 diff（幂等，完全对齐资料库 library_acl.py 的保存语义）。

    items 每条 {user_id, node_id, access, grant}：
    - grant=True：行不存在则建并审计 grant；已存在则 no-op（不重复审计）；
    - grant=False：行存在则删并审计 revoke；不存在则 no-op。
    前置校验：目标用户存在、活跃、非 admin；目标节点存在。

    ⚠️ diff 逻辑已抽到 ``_apply_perm_diff``（与 ``/perm/stage-save`` 共用，§9-B10）。
    """

    async def _load_nodes(db_, ids):
        if not ids:
            return {}
        return {
            n.id: n for n in (await db_.execute(
                select(models.ProjectNode).where(models.ProjectNode.id.in_(ids))
            )).scalars().all()
        }

    granted, revoked = await _apply_perm_diff(
        db, user, body.items,
        key_attr="node_id",
        model=models.UserProjectPermission,
        audit_model=models.CommissioningPermissionAudit,
        audit_target_column="node_id",
        target_label="授权目标节点",
        validate_target=_load_nodes,
        forbid_admin_msg="用户「{username}」为管理员，super-admin 恒直通，无需节点授权",
    )
    await db.commit()
    return schemas.CommissioningPermSaveResult(granted=granted, revoked=revoked)


# ---------------- 阶段级授权矩阵（A7 定案：资源授权 → 调试管理节点下第三个子段） ----------------
@router.get("/perm/stage-matrix", response_model=schemas.StageMatrixRead)
async def stage_permission_matrix(
    max_grants: int = Query(2000, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """阶段授权矩阵载荷（左=项目列表→阶段，右=用户 × 阶段）。

    - ``users``：活跃用户（admin 除外 —— 恒直通，同节点级矩阵口径）；
    - ``stages``：**全部阶段**（含停用；带 ``project_id`` 供左栏按项目分组）。
      ⚠️ 用 ``StageRead`` 但**不做** ``can_write`` / ``stage_needed`` 计算 —— 那是给
      「调试页」看的视图字段，授权矩阵只需 id/name/project_id/排序信息，省一轮全项目统计；
    - ``grants``：现存授权行（格子初始态，前端 diff 出 grant=True/False）。

    ⚠️ **不做 offset 切片**（同节点级矩阵 S9 定论）：切片会让页外授权行在下次保存时被
    静默 revoke ⇒ 只以 ``max_grants`` 硬上限兜底。
    """
    users = (await db.execute(
        select(models.User).where(models.User.is_active.is_(True))
        .order_by(models.User.id))).scalars().all()
    stages = (await db.execute(select(models.CommissioningStage).order_by(
        models.CommissioningStage.project_id,
        models.CommissioningStage.sort_order,
        models.CommissioningStage.id))).scalars().all()
    grants = (await db.execute(select(models.UserProjectStagePermission))).scalars().all()
    if len(grants) > max_grants:
        raise HTTPException(
            400, f"授权行数 {len(grants)} 超过单次上限 {max_grants}，矩阵载荷需全量，请收敛授权规模")
    uname = {u.id: u.username for u in users}
    return schemas.StageMatrixRead(
        users=[{
            "id": u.id, "username": u.username, "full_name": u.full_name,
            "global_write": "commissioning:write" in (u.permissions or []),
        } for u in users if not has_permission(u, ADMIN_CODE)],
        stages=[schemas.StageRead(
            id=s.id, project_id=s.project_id, name=s.name, code=s.code,
            sort_order=s.sort_order, is_active=s.is_active, sort_prev=s.sort_prev,
            depend_mode=cast('Literal["hard", "soft", "warn"]', s.depend_mode), remark=s.remark,
        ) for s in stages],
        grants=[schemas.StagePermRowRead(
            id=g.id, user_id=g.user_id, username=uname.get(g.user_id),
            stage_id=g.stage_id, access=cast('Literal["read", "write"]', g.access)) for g in grants],
    )


@router.post("/perm/stage-save", response_model=schemas.CommissioningPermSaveResult)
async def save_stage_permissions(
    body: schemas.StagePermSaveRequest,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """应用阶段授权矩阵 diff（幂等；与 ``/perm/save`` **共用** ``_apply_perm_diff``）。

    items 每条 {user_id, stage_id, access, grant}：
    - grant=True：行不存在则建并审计 grant；已存在则 no-op（不重复审计）；
    - grant=False：行存在则删并审计 revoke；不存在则 no-op。
    前置校验：目标用户存在、活跃、非 admin；目标**阶段**存在。

    ⚠️ **`access` 恒 ``'write'``**（前端不传时默认）—— 阶段授权是写权限特化，读侧不受约束。
    ⚠️ 权限为 ``user:manage``（**无第二权限码**，§11.5 定论）；阶段本身的增删改仍走
    ``commissioning:stage_manage``。
    ⚠️ **不写入 ``stage_audit``**：本表是「调整动作 + 派生快照」审计，授权变更走
    ``commissioning_permission_audit``（同类信息一个出口）。
    """

    async def _load_stages(db_, ids):
        if not ids:
            return {}
        return {
            s.id: s for s in (await db_.execute(
                select(models.CommissioningStage).where(models.CommissioningStage.id.in_(ids))
            )).scalars().all()
        }

    granted, revoked = await _apply_perm_diff(
        db, user, body.items,
        key_attr="stage_id",
        model=models.UserProjectStagePermission,
        audit_model=models.CommissioningPermissionAudit,
        audit_target_column="stage_id",
        target_label="授权目标阶段",
        validate_target=_load_stages,
        forbid_admin_msg="用户「{username}」为管理员，super-admin 恒直通，无需阶段授权",
    )
    await db.commit()
    return schemas.CommissioningPermSaveResult(granted=granted, revoked=revoked)
