"""调试 · 项目树与分类（R-0336 4B：从 commissioning.py 按域拆出）。"""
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
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func, or_, ColumnElement
from sqlalchemy.exc import IntegrityError  # 审计 P3-3：delete_stage / delete_node 的库级 RESTRICT 兜底
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import CONTRACT_ACTIVE, CONTRACT_DRAFT
from ..database import get_db
from ..capacity import note as capacity_note  # B3：列表全表装载容量红线告警
from ..deps import get_current_user
from ..permissions import has_permission, require_permission, require_any





from .commissioning import (
    DEFAULT_STAGE_NAME, _build_node_tree, _cat_read, _cat_tree_with_counts,
    _dup_category, _dup_project_node, _freeze_direct_devices, _get_category,
    _get_node, _node_level_of, _node_read, _require_node_write,
    _set_subtree_contract, _thaw_direct_devices, _visible_node_ids,
)

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ============================== 1. 项目树 ==============================
@router.get("/nodes", response_model=List[schemas.ProjectNodeRead])
async def list_nodes(
    max_nodes: int = Query(2000, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """全树（扁平 + parent_id）。叶子判定 has_children=false；冻结计数标注。

    S9：树端点不做 offset 切片（保层级完整），仅硬上限 max_nodes 防全量拉爆，超出 400。"""
    vis = await _visible_node_ids(db, user)
    nodes = (await db.execute(select(models.ProjectNode).order_by(
        models.ProjectNode.sort_order, models.ProjectNode.id))).scalars().all()
    capacity_note("project_nodes", len(nodes))  # B3：全表装载越线告警（不改行为）
    if vis is not None:
        nodes = [n for n in nodes if n.id in vis]
    if len(nodes) > max_nodes:
        raise HTTPException(400, f"可见节点数 {len(nodes)} 超过单次上限 {max_nodes}，请收敛项目树规模")
    if not nodes:
        return []
    ids = [n.id for n in nodes]
    frozen_rows = (await db.execute(
        select(models.Device.project_node_id, func.count(models.Device.id))
        .where(models.Device.project_node_id.in_(ids), models.Device.frozen_node.is_(True))
        .group_by(models.Device.project_node_id)
    )).all()
    frozen_by_node = {r[0]: r[1] for r in frozen_rows}
    return _build_node_tree(list(nodes), frozen_by_node)


@router.get("/nodes/{node_id}/subtree", response_model=List[schemas.ProjectNodeRead])
async def get_node_subtree(
    node_id: int,
    max_nodes: int = Query(2000, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """某节点子树（含自身；权限/统计/联动下拉用）。

    S9：树端点不做 offset 切片（保层级完整），仅硬上限 max_nodes，超出 400。"""
    root = await _get_node(db, node_id)
    vis = await _visible_node_ids(db, user)
    all_nodes = (await db.execute(select(models.ProjectNode))).scalars().all()
    ids = {root.id}
    changed = True
    while changed:
        changed = False
        for n in all_nodes:
            if n.parent_id in ids and n.id not in ids:
                ids.add(n.id)
                changed = True
    nodes = [n for n in all_nodes if n.id in ids]
    if vis is not None:
        nodes = [n for n in nodes if n.id in vis]
    if not nodes:
        raise HTTPException(403, "无权查看该节点")
    if len(nodes) > max_nodes:
        raise HTTPException(400, f"子树节点数 {len(nodes)} 超过单次上限 {max_nodes}")
    frozen_rows = (await db.execute(
        select(models.Device.project_node_id, func.count(models.Device.id))
        .where(models.Device.project_node_id.in_(ids), models.Device.frozen_node.is_(True))
        .group_by(models.Device.project_node_id)
    )).all()
    frozen_by_node = {r[0]: r[1] for r in frozen_rows}
    return _build_node_tree(nodes, frozen_by_node)


@router.get("/contract-options")
async def contract_options(
    node_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission("commissioning:write")),
):
    """项目树「所属供货合同」下拉（R-0291 P3-B；R-0337 收口）。

    只有**树根**挂合同：子节点一律继承根（见 create_node / update_node），
    前端在子节点弹窗里不再显示这个下拉。

    候选 = 可建新项目的合同（draft + active）。已关闭/已完成不再接受新项目。
    编辑根时传 ``node_id``：把**当前合同**一并带回 —— 否则根的历史合同若已 closed，
    下拉里没有它，保存就会把关联改掉。

    为什么不复用 `GET /supply-contracts`：那需要 `supply:read`，而调试人员可能只有
    `commissioning:*`。项目与合同的关联是调试模块的输入，不该把合同域的读权限
    绑到调试岗位上。
    """
    # 显式标注：`in_()` 推为 BinaryExpression，`or_()` 返回更宽的 ColumnElement，
    # 不加标注 mypy 会判「窄变量接收宽值」（运行无问题，见 2026-12-07 类型归零）。
    cond: ColumnElement[bool] = models.SupplyContract.status.in_((CONTRACT_DRAFT, CONTRACT_ACTIVE))
    if node_id is not None:
        node = await db.get(models.ProjectNode, int(node_id))
        if node is not None and node.contract_id:
            cond = or_(cond, models.SupplyContract.id == int(node.contract_id))
    rows = (await db.execute(
        select(models.SupplyContract.id, models.SupplyContract.contract_no,
               models.Customer.name)
        .join(models.Customer, models.Customer.id == models.SupplyContract.customer_id)
        .where(cond)
        .order_by(models.SupplyContract.contract_no.desc())
        .limit(500)
    )).all()
    return [{"id": int(i), "contract_no": no, "customer_name": cname} for i, no, cname in rows]


@router.post("/nodes", response_model=schemas.ProjectNodeRead)
async def create_node(
    body: schemas.ProjectNodeCreate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """新建节点。加子层会冻结父节点直接设备（v2.3 项目树维度）：
    宿主叶子节点加子层 → 其直接设备 frozen_node（唯一冻结维度）；
    解冻 = 删子层恢复叶子或迁移到叶子节点。parent_id 缺省 = 建新树根（新项目）。

    ⚠️ v3.0（`R-0161` §11.1 规则 R2）：建**项目根**（`parent_id is None`）时，
    **同事务自动补建一个默认阶段**「单机调试」（`soft` / 启用），把"项目无阶段"的空窗
    从根上消掉。🔴 **只建阶段，不写任何 `user_project_stage_permission`** ——
    按规则 R1，阶段权限永不自动继承（含新用户/新项目），由「资源授权 → 调试管理阶段」显式勾。
    """
    if body.parent_id is not None:
        parent = await _get_node(db, body.parent_id, "父节点")
        if not parent.is_active:
            raise HTTPException(400, "父节点已停用，不能在其下新建")
        await _require_node_write(db, user, parent.id)
        # 子节点合同**继承父节点**（2026-12-03）：传了不一致的合同直接拒 ——
        #   子节点与父节点属于不同合同是数据矛盾，不能靠"最后写入"掩盖。
        # 父节点无合同（内部项目）时 contract_id 为 None：子节点同样无合同。
        if body.contract_id is not None and int(body.contract_id) != parent.contract_id:
            raise HTTPException(400, "子节点的合同必须与父节点一致")
        contract_id = parent.contract_id
    elif not has_permission(user, "commissioning:write"):
        # 新建项目根：无既有授权可依（授权只能覆盖已存在节点），须持全局写码
        raise HTTPException(403, "无权限执行该操作（新建项目需 commissioning:write）")
    else:
        # 合同可选（2026-12-13）：内部研发/改造/维保/框架外项目可以没有供货合同。
        # 给了就必须可用 —— 下拉只列 draft/active 还不够，直接调接口能绕过前端（R-0337）。
        contract_id = None
        if body.contract_id is not None:
            contract = await db.get(models.SupplyContract, int(body.contract_id))
            if contract is None:
                raise HTTPException(404, "供货合同不存在")
            if contract.status not in (CONTRACT_DRAFT, CONTRACT_ACTIVE):
                raise HTTPException(400, "该合同状态不可用于新项目（仅 draft / active）")
            contract_id = int(body.contract_id)
    if await _dup_project_node(db, body.parent_id, body.name.strip()):
        raise HTTPException(400, "同级下已存在同名节点")
    node = models.ProjectNode(
        contract_id=contract_id,
        parent_id=body.parent_id, name=body.name.strip(),
        node_type=body.node_type, code=body.code, sort_order=body.sort_order,
        remark=body.remark, created_by=user.id,
    )
    db.add(node)
    await db.flush()
    if body.parent_id is not None:
        await _freeze_direct_devices(db, body.parent_id)
    else:
        # R2：新项目 ⇒ 同事务建默认阶段（**不授权**，见 docstring）
        db.add(models.CommissioningStage(
            project_id=node.id, name=DEFAULT_STAGE_NAME, sort_order=1,
            depend_mode="soft", is_active=True, created_by=user.id))
    await db.commit()
    await db.refresh(node)
    children = (await db.execute(
        select(models.ProjectNode.id).where(models.ProjectNode.parent_id == node.id))).scalars().all()
    level = await _node_level_of(db, node.id)
    return _node_read(node, level, bool(children), 0)


@router.patch("/nodes/{node_id}", response_model=schemas.ProjectNodeRead)
async def update_node(
    node_id: int, body: schemas.ProjectNodeUpdate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    node = await _get_node(db, node_id)
    await _require_node_write(db, user, node.id)
    if body.name is not None and body.name.strip() != node.name:
        if await _dup_project_node(db, node.parent_id, body.name.strip(), exclude_id=node.id):
            raise HTTPException(400, "同级下已存在同名节点")
        node.name = body.name.strip()
    # 合同三态（2026-12-13）：不传 = 不改；传 null = 清空；传 id = 补挂/更换。
    # 只在树根承载（R-0337），改根级联整棵子树 —— 否则「子节点与根同合同」的不变量
    # 会被一次编辑打破。
    if "contract_id" in body.model_fields_set:
        new_cid = None if body.contract_id is None else int(body.contract_id)
        if new_cid != node.contract_id:
            if node.parent_id is not None:
                raise HTTPException(400, "子节点的合同由根项目决定，不能单独修改")
            if new_cid is not None:
                contract = await db.get(models.SupplyContract, new_cid)
                if contract is None:
                    raise HTTPException(404, "供货合同不存在")
                if contract.status not in (CONTRACT_DRAFT, CONTRACT_ACTIVE):
                    raise HTTPException(400, "该合同状态不可用于新项目（仅 draft / active）")
            await _set_subtree_contract(db, node.id, new_cid)
            await db.refresh(node)
    if body.node_type is not None:
        node.node_type = body.node_type
    if body.code is not None:
        node.code = body.code
    if body.sort_order is not None:
        node.sort_order = body.sort_order
    if body.is_active is not None:
        node.is_active = body.is_active
    if body.remark is not None:
        node.remark = body.remark
    await db.commit()
    await db.refresh(node)
    children = (await db.execute(
        select(models.ProjectNode.id).where(models.ProjectNode.parent_id == node.id))).scalars().all()
    frozen = await db.scalar(
        select(func.count(models.Device.id)).where(
            models.Device.project_node_id == node.id, models.Device.frozen_node.is_(True)))
    level = await _node_level_of(db, node.id)
    return _node_read(node, level, bool(children), frozen or 0)


@router.delete("/nodes/{node_id}")
async def delete_node(
    node_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """删节点：仅当无子节点、无设备且无授权配置时允许。
    被删节点是其父的唯一子节点时，父恢复叶子 → 其直接设备解冻（frozen_node 清空，
    is_frozen 随之清零；v2.3 起分类维度不再冻结设备）。"""
    node = await _get_node(db, node_id)
    await _require_node_write(db, user, node.id)
    has_child = (await db.scalar(
        select(func.count(models.ProjectNode.id)).where(models.ProjectNode.parent_id == node.id))) or 0
    if has_child:
        raise HTTPException(400, "该节点下有子节点，不能删除")
    dev_cnt = (await db.scalar(
        select(func.count(models.Device.id)).where(models.Device.project_node_id == node.id))) or 0
    if dev_cnt:
        raise HTTPException(400, "该节点下挂有设备，请先迁移或删除设备")
    if (await db.scalar(
        select(func.count(models.UserProjectPermission.id))
        .where(models.UserProjectPermission.node_id == node.id))) or 0:
        raise HTTPException(400, "该节点已有授权配置，请先在权限管理页收回授权")

    # 🔴 审计 P3-3（2026-10-03 修复）：上面只守了 3 张引用表，而实测该节点还有**两张**
    #   引用表、FK 都是 `ON DELETE RESTRICT`（`pg_constraint` 实测，见下）⇒
    #   `db.delete(node)` 撞库级 RESTRICT ⇒ **IntegrityError 冒到顶层 ⇒ 500**，
    #   且错误文案是数据库原文，对用户毫无意义。
    #     commissioning_categories.project_id   on delete RESTRICT   ← 原缺
    #     commissioning_stages.project_id       on delete RESTRICT   ← 原缺
    #   ⇒ 与 `delete_stage` 的既有做法对齐：**先查、给出可操作的 400**，而不是撞库。
    #   守卫用例钉住这两张表（新增引用表时守卫会变红，提醒同步补查）。
    cat_cnt = (await db.scalar(
        select(func.count(models.CommissioningCategory.id))
        .where(models.CommissioningCategory.project_id == node.id))) or 0
    if cat_cnt:
        raise HTTPException(400, "该节点下挂有调试分类，请先删除或迁移这些分类")
    stg_cnt = (await db.scalar(
        select(func.count(models.CommissioningStage.id))
        .where(models.CommissioningStage.project_id == node.id))) or 0
    if stg_cnt:
        raise HTTPException(400, "该节点下挂有调试阶段，请先删除或迁移这些阶段")
    # 位置树（2026-12-16）：表 FK 同款 ON DELETE RESTRICT，先查再删避免撞库 500。
    # 位置树只允许挂项目根（comm_location._require_project_root），这里按 project_id 全量计数兜底。
    loc_cnt = (await db.scalar(
        select(func.count(models.CommissioningLocation.id))
        .where(models.CommissioningLocation.project_id == node.id))) or 0
    if loc_cnt:
        raise HTTPException(400, "该节点下挂有位置树，请先删除这些位置")

    pid = node.parent_id
    try:
        await db.delete(node)
        await db.flush()
    except IntegrityError as e:  # 🔴 审计 P3-3：兜底把库级 RESTRICT 翻成可读的 409
        await db.rollback()
        raise HTTPException(
            409, f"节点「{node.name}」仍被其它数据引用，无法删除：{e.orig}"
        ) from e
    thawed = 0
    if pid is not None:
        # 父节点恢复叶子 → 解冻其直接设备（项目维度）
        still_child = (await db.scalar(
            select(func.count(models.ProjectNode.id))
            .where(models.ProjectNode.parent_id == pid))) or 0
        if not still_child:
            thawed = await _thaw_direct_devices(db, pid)
    await db.commit()
    return {"ok": True, "thawed_devices": thawed}


# ============================== 2. 系统分类树 ==============================
@router.get("/categories", response_model=List[schemas.CommissioningCategoryRead])
async def list_categories(
    project_id: int,
    max_nodes: int = Query(2000, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """某项目的一棵系统分类树（扁平 + parent_id + 直接/子树挂载计数）。

    S9：树端点不做 offset 切片（保层级完整），仅硬上限 max_nodes，超出 400。"""
    await _get_node(db, project_id, "项目")
    vis = await _visible_node_ids(db, user)
    if vis is not None and project_id not in vis:
        raise HTTPException(403, "无权查看该项目")
    tree = await _cat_tree_with_counts(db, project_id)
    if len(tree) > max_nodes:
        raise HTTPException(400, f"分类节点数 {len(tree)} 超过单次上限 {max_nodes}")
    return tree


@router.post("/categories", response_model=schemas.CommissioningCategoryRead)
async def create_category(
    body: schemas.CommissioningCategoryCreate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    await _get_node(db, body.project_id, "项目")
    await _require_node_write(db, user, body.project_id)
    if body.parent_id is not None:
        parent = await _get_category(db, body.parent_id)
        if parent.project_id != body.project_id:
            raise HTTPException(400, "父分类不属于该项目")
    if await _dup_category(db, body.project_id, body.parent_id, body.name.strip()):
        raise HTTPException(400, "同级下已存在同名分类")
    cat = models.CommissioningCategory(
        project_id=body.project_id, parent_id=body.parent_id, name=body.name.strip(),
        sort_order=body.sort_order, remark=body.remark, created_by=user.id,
    )
    db.add(cat)
    await db.commit()
    await db.refresh(cat)
    tree = await _cat_tree_with_counts(db, cat.project_id)
    return next((x for x in tree if x.id == cat.id),
                _cat_read(cat, 1 if cat.parent_id is None else 2, False))


@router.patch("/categories/{category_id}", response_model=schemas.CommissioningCategoryRead)
async def update_category(
    category_id: int, body: schemas.CommissioningCategoryUpdate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    cat = await _get_category(db, category_id)
    await _require_node_write(db, user, cat.project_id)
    if body.name is not None and body.name.strip() != cat.name:
        if await _dup_category(db, cat.project_id, cat.parent_id, body.name.strip(), exclude_id=cat.id):
            raise HTTPException(400, "同级下已存在同名分类")
        cat.name = body.name.strip()
    if body.sort_order is not None:
        cat.sort_order = body.sort_order
    if body.is_active is not None:
        cat.is_active = body.is_active
    if body.remark is not None:
        cat.remark = body.remark
    await db.commit()
    await db.refresh(cat)
    tree = await _cat_tree_with_counts(db, cat.project_id)
    return next((x for x in tree if x.id == cat.id),
                _cat_read(cat, 1 if cat.parent_id is None else 2, False))


@router.delete("/categories/{category_id}")
async def delete_category(
    category_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    cat = await _get_category(db, category_id)
    await _require_node_write(db, user, cat.project_id)
    if (await db.scalar(select(func.count(models.CommissioningCategory.id))
                        .where(models.CommissioningCategory.parent_id == cat.id))) or 0:
        raise HTTPException(400, "该分类下有子分类，不能删除")
    if (await db.scalar(select(func.count(models.CommissioningTemplate.id))
                        .where(models.CommissioningTemplate.category_id == cat.id))) or 0:
        raise HTTPException(400, "该分类下有调试模板，请先删除模板")
    if (await db.scalar(select(func.count(models.Device.id))
                        .where(models.Device.category_id == cat.id))) or 0:
        raise HTTPException(400, "该分类下挂有设备，请先迁移或删除设备")
    await db.delete(cat)
    await db.commit()
    # v2.3：分类加子层不再冻结设备（只滞留模板），删子层恢复叶子无设备可解冻
    return {"ok": True}


