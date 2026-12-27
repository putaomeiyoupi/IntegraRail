"""调试 · 阶段配置（R-0336 4B：从 commissioning.py 按域拆出）。"""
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
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func, delete as sa_delete
from sqlalchemy.exc import IntegrityError  # 审计 P3-3：delete_stage / delete_node 的库级 RESTRICT 兜底
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import COMMISSIONING_PENDING
from ..commissioning_perm import project_node_write_reason, stage_write_reason
from ..database import get_db
from ..permissions import require_permission, require_any





from .commissioning import (
    _derive_stage_snapshot, _dup_stage_name, _get_node, _get_stage,
    _items_of_stage, _project_root_of, _require_node_write, _stage_action_of,
    _stage_audit, _stage_diff, _stage_read, _stage_snapshot,
    _stages_of_project, _stages_touched_by_items, _subtree_ids, _validate_all_prevs,
    _validate_stage_prev, _visible_node_ids,
)


router = APIRouter(prefix="/commissioning", tags=["调试管理"])


@router.get("/stages", response_model=List[schemas.StageRead])
async def list_stages(
    project_id: Optional[int] = Query(
        None, description="项目根节点 id；缺省 = 可见的全部项目的阶段（前端一般只取当前项目）",
    ),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """阶段列表（**含停用** —— 停用要能看见才能恢复，同 list_templates 口径）。

    每行带 ⭐ `can_write`（A9 定案）：**服务端**按 `stage_write_reason` 判定该用户能否对本阶段
    提交/reopen。⚠️ 前端**不复刻权限逻辑**，一律读本字段（`can_write=False` ⇒ 禁按钮）。

    `stage_needed`（A10）= 该阶段下「**有项的**设备数」（统计小计行的分母）：
    ⚠️ 只在**指定 project_id** 时计算（否则 0）—— 它要求扫全项目设备的 items 快照，是 O(设备数) 的。
    """
    if project_id is not None:
        await _get_node(db, project_id, "项目")
        if await _project_root_of(db, project_id) != project_id:
            raise HTTPException(422, "project_id 必须是项目根节点")
        vis = await _visible_node_ids(db, user)
        if vis is not None and project_id not in vis:
            raise HTTPException(403, "无权查看该项目")

    stmt = select(models.CommissioningStage)
    if project_id is not None:
        stmt = stmt.where(models.CommissioningStage.project_id == project_id)
    # ⚠️ 不过滤 is_active（同 list_templates）：停用的也要能看见才能恢复
    rows = list((await db.execute(
        stmt.order_by(models.CommissioningStage.project_id,
                      models.CommissioningStage.sort_order,
                      models.CommissioningStage.id)
    )).scalars().all())

    # 可见性收敛（无 project_id 时）：非 admin 且存在配置树 ⇒ 只留可见项目的阶段
    if project_id is None:
        vis = await _visible_node_ids(db, user)
        if vis is not None:
            rows = [s for s in rows if s.project_id in vis]

    if not rows:
        return []

    # ---- 名称回填（sort_prev_name）----
    name_by_id = {s.id: s.name for s in rows}
    # ⚠️ 前置可能指向本项目内**更早**的阶段；若它被可见性过滤掉则回退查库，避免名字空白
    missing_prev_ids = {s.sort_prev for s in rows if s.sort_prev and s.sort_prev not in name_by_id}
    if missing_prev_ids:
        extra = (await db.execute(
            select(models.CommissioningStage.id, models.CommissioningStage.name)
            .where(models.CommissioningStage.id.in_(missing_prev_ids))
        )).all()
        name_by_id.update({r[0]: r[1] for r in extra})

    # ---- has_conclusion：有记录或有阶段态痕迹 ⇒ 只能停用不能删（§12.9 C-7 推论）----
    ids = [s.id for s in rows]
    rec_stage_ids = set((await db.execute(
        select(models.CommissioningRecord.stage_id).where(
            models.CommissioningRecord.stage_id.in_(ids)).distinct()
    )).scalars().all())
    state_stage_ids = set((await db.execute(
        select(models.CommissioningDeviceStageState.stage_id).where(
            models.CommissioningDeviceStageState.stage_id.in_(ids)).distinct()
    )).scalars().all())
    concluded = rec_stage_ids | state_stage_ids

    # ---- stage_needed：该阶段「有项的设备数」（仅指定 project_id 时算，A10）----
    needed_by_stage: Dict[int, int] = {}
    if project_id is not None:
        devices = (await db.execute(select(models.Device.items).where(
            models.Device.project_node_id.in_(
                await _subtree_ids(db, project_id))))).scalars().all()
        active_ids = {s.id for s in rows if s.is_active}
        for items in devices:
            touched = {st for st in _stages_touched_by_items(items) if st in active_ids}
            for st in touched:
                needed_by_stage[st] = needed_by_stage.get(st, 0) + 1

    # ---- can_write：逐阶段跑真源判定（同一 memo ⇒ 授权表只查一次）----
    memo: dict = {}
    out: List[schemas.StageRead] = []
    for s in rows:
        # 无设备上下文 ⇒ 用项目根作为"设备宿主"（阶段权限只看 stage 授权 + 项目可写，
        # 与具体设备无关；project_node_write_reason 在根节点上的结论对整棵树一致）
        reason = await stage_write_reason(db, user, _StageProbe(s.project_id), s.id, memo=memo)
        out.append(_stage_read(
            s, can_write=(reason is None),
            stage_needed=needed_by_stage.get(s.id, 0),
            has_conclusion=s.id in concluded,
            sort_prev_name=name_by_id.get(s.sort_prev) if s.sort_prev else None,
        ))
    return out


class _StageProbe:
    """`stage_write_reason` 需要「设备」只为取 `project_node_id` ⇒ 传项目根即可。

    ⚠️ 为什么能这么做：阶段写闸 = 项目写闸 ∧ 阶段授权，而授权是**用户 × 阶段**二维、
    **不含设备维**（§12.5「有哪个阶段的授权就能干哪个阶段的调试」）。
    故 `list_stages` 无设备可用时用项目根作探针。

    🔴 审计 P3-5（2026-10-03 修复）：**探针的项目闸口径**原先与逐设备判定不一致 ——
    授权覆盖集是**向下展开**的（授权挂子节点时不含祖先），拿项目根问 `granted` 会得 False，
    而 `create_record` 传真实设备宿主节点会得 True ⇒ 同一阶段两个入口结论相反、
    前端禁用了实际可用的按钮。运行时已实证（授权挂 leaf / 挂 branch 均复现）。
    ⇒ `_is_stage_probe=True` 让 `stage_write_reason` 改走
      `project_scope_write_reason`（判「项目内**任一节点**有写权限」），
      与逐设备判定必然一致。

    ⚠️ **勿删这个标记**：删掉会让本探针退回到「问项目根单节点」的旧口径（矛盾复现）。
    """
    __slots__ = ("project_node_id",)

    #: 供 `stage_write_reason` 分派闸门口径（见上）。用类属性而非实例属性：
    #: `__slots__` 的实例放不下，但类属性可读且不占实例空间。
    _is_stage_probe = True

    def __init__(self, project_node_id: int) -> None:
        self.project_node_id = project_node_id






# ---- 多调试阶段（R-0161）· 运行时：项过滤 / 阶段结论 / 汇总位 / 前置门禁 ----






















@router.post("/stages", response_model=schemas.StageRead, status_code=201)
async def create_stage(
    body: schemas.StageCreate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission("commissioning:stage_manage")),
):
    """新建阶段。⚠️ **不自动授权给任何人**（§11.1 规则 R1/R3，使用者 2026-09-29 拍板）——
    前端建完弹一次性提示引导去「资源授权 → 调试管理阶段」显式勾选。"""
    await _get_node(db, body.project_id, "项目")
    if await _project_root_of(db, body.project_id) != body.project_id:
        raise HTTPException(422, "project_id 必须是项目根节点")
    await _require_node_write(db, user, body.project_id)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "阶段名称不能为空")
    if await _dup_stage_name(db, body.project_id, name):
        raise HTTPException(400, "该项目下已存在同名阶段")

    # ⚠️ 先算 sort_order 再校验前置：新建路径没有"自己"的持久化行，若先校验就无从比较
    #    ⇒ 会放进「前置排序 ≥ 自己」的脏行（§12.3 环检测前提失效）。
    siblings = await _stages_of_project(db, body.project_id)
    sort_order = body.sort_order
    if not sort_order:
        sort_order = (max((s.sort_order for s in siblings), default=0) + 1)

    prev = await _get_stage(db, body.sort_prev) if body.sort_prev else None
    _validate_stage_prev(None, prev, body.project_id, own_sort_order=sort_order)

    stage = models.CommissioningStage(
        project_id=body.project_id, name=name, code=body.code,
        sort_order=sort_order, is_active=True, sort_prev=body.sort_prev,
        depend_mode=body.depend_mode, remark=body.remark, created_by=user.id,
    )
    db.add(stage)
    await db.flush()
    db.add(_stage_audit(user.id, body.project_id, "create", stage_id=stage.id,
                        after={"name": name, "sort_order": sort_order,
                               "sort_prev": body.sort_prev, "depend_mode": body.depend_mode},
                        snapshot=_stage_snapshot(stage)))
    await db.commit()
    await db.refresh(stage)
    return _stage_read(stage, can_write=True,
                       sort_prev_name=prev.name if prev else None)


@router.get("/stages/{stage_id}/deactivate-preview",
            response_model=schemas.StageDeactivatePreview)
async def stage_deactivate_preview(
    stage_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission("commissioning:stage_manage")),
):
    """**停用阶段前**的只读后果预检（§12.10.2 的两个「必须拦住的边界」① ②）。

    ⚠️ **不做任何拦截**：停用是允许的（`R-0158` 语义 = 冻结新用途），本端点只把后果讲清楚，
    由前端弹警告让用户确认 —— 设计原文明确「给警告，**不是**硬拦」。
    ⚠️ 只对**启用中**的阶段有意义（已停用 ⇒ 无新增后果，两个计数按现状返回）。

    两个后果：
    1. **下游阶段**（①）：把本阶段当 ``sort_prev`` 的阶段名 —— 停用后它们不再被本阶段的
       门禁挡住（前置停用 = 前置不成立 §12.3），用户要知道有谁挂在它后面；
    2. **会失去全部可提交阶段的设备数**（②）：逐设备算「除本阶段外，是否还有别的
       **启用且有项**的阶段」——没有 ⇒ 停用后该设备**一个可提交阶段都不剩**。
    """
    stage = await _get_stage(db, stage_id)
    await _require_node_write(db, user, stage.project_id)

    stages = await _stages_of_project(db, stage.project_id)
    # ① 直接下游（单级 sort_prev，结构上不会成环 ⇒ 不需要递归）
    downstream = [s.name for s in stages if s.sort_prev == stage.id and s.is_active]

    # ② 停用后「再无任何可提交阶段」的设备数
    #    ⚠️ 「可提交阶段」判据 = 该阶段**启用** 且 该设备**有项**（`_items_of_stage` 非空）；
    #       与 `_recompute_device_status` 的 relevant 判据**同源**（有项 或 有结论），
    #       但这里刻意**不含「仅有结论行」** —— 只有结论、没项的阶段本就无法再提交新记录
    #       （提交时 `items` 快照子集为空 ⇒ 无项可填），故它不构成"可提交"。
    other_active = [s for s in stages if s.is_active and s.id != stage.id]
    device_items = (await db.execute(select(models.Device.id, models.Device.code, models.Device.items).where(
        models.Device.project_node_id.in_(await _subtree_ids(db, stage.project_id))
    ))).all()
    losing = 0
    sample: List[str] = []
    for _did, code, items in device_items:
        has_other = any(_items_of_stage(items, s.id) for s in other_active)
        if not has_other:
            losing += 1
            if len(sample) < 6:
                sample.append(code)

    return schemas.StageDeactivatePreview(
        stage_id=stage.id, stage_name=stage.name, is_active=stage.is_active,
        downstream_stages=downstream,
        devices_losing_all_stages=losing,
        sample_device_codes=sample,
    )


@router.patch("/stages/{stage_id}", response_model=schemas.StageRead)
async def update_stage(
    stage_id: int, body: schemas.StageUpdate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission("commissioning:stage_manage")),
):
    """改阶段（改名/排序/前置/依赖模式/停用）。

    ⚠️ 改 `sort_order` 后**全项目重跑前置校验**，非法者 `sort_prev=NULL`，
    响应回 `fixed_prevs`（§12.3 / B1）—— 否则会留下「前置排序 ≥ 自己」的脏行。
    """
    stage = await _get_stage(db, stage_id)
    await _require_node_write(db, user, stage.project_id)
    before = _stage_snapshot(stage)

    if body.name is not None and body.name.strip() != stage.name:
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "阶段名称不能为空")
        if await _dup_stage_name(db, stage.project_id, name, exclude_id=stage.id):
            raise HTTPException(400, "该项目下已存在同名阶段")
        stage.name = name
    if body.code is not None:
        stage.code = body.code
    if body.depend_mode is not None:
        stage.depend_mode = body.depend_mode
    if body.is_active is not None:
        stage.is_active = body.is_active
    if body.remark is not None:
        stage.remark = body.remark

    # ---- 排序列：sort_order / sort_prev 变化要在**应用排序后**再校验前置 ----
    order_changed = body.sort_order is not None and body.sort_order != stage.sort_order
    if body.sort_order is not None:
        stage.sort_order = body.sort_order
    if body.clear_sort_prev:
        stage.sort_prev = None
    elif body.sort_prev is not None:
        prev = await _get_stage(db, body.sort_prev)
        _validate_stage_prev(stage, prev, stage.project_id)
        stage.sort_prev = body.sort_prev

    fixed_prevs: List[str] = []
    if order_changed:
        # ⚠️ flush 让新 sort_order 落进 session，再全项目重校验（别人可能因此变非法）
        await db.flush()
        fixed_prevs = await _validate_all_prevs(db, stage.project_id)

    after = _stage_snapshot(stage)
    b_diff, a_diff = _stage_diff(before, after)
    if b_diff or a_diff:
        # 🔴 读法甲（§12.10.3）：`snapshot_json` 存**派生结果快照**，不是字段快照。
        #    ⚠️ 只在**结构变化**时算（sort_order / sort_prev / depend_mode）—— 只有这些会
        #       改「各设备各阶段派生态」；改名/备注白扫全项目设备纯浪费。
        #    ⚠️ 其余场景回 `after`（字段快照）作兼容占位：审计表列不可空、且无派生变化时
        #       "改了哪个字段"本身仍是有效留痕。
        structural = any(k in b_diff or k in a_diff
                         for k in ("sort_order", "sort_prev", "depend_mode"))
        snap = await _derive_stage_snapshot(db, stage.project_id) if structural else after
        db.add(_stage_audit(user.id, stage.project_id, _stage_action_of(before, after),
                            stage_id=stage.id, before=b_diff, after=a_diff,
                            snapshot=snap))
    await db.commit()
    await db.refresh(stage)

    prev_name = None
    if stage.sort_prev:
        p = await db.get(models.CommissioningStage, stage.sort_prev)
        prev_name = p.name if p else None
    return _stage_read(stage, can_write=True, sort_prev_name=prev_name).model_copy(
        update={"fixed_prevs": fixed_prevs})


@router.delete("/stages/{stage_id}")
async def delete_stage(
    stage_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_permission("commissioning:stage_manage")),
):
    """删阶段。⚠️ **有记录/有结论 ⇒ 只能停用**（§12.9 C-7 推论）。

    ⚠️ 删前**显式清 `commissioning_device_stage_states` 痕迹**（§9-B3）：业务判据是
    「有记录/有结论」，而 FK 是 `ON DELETE RESTRICT` —— 只有 `pending` 行的懒创建痕迹
    会让业务说"能删"、DB 说"不能"。先清痕迹 ⇒ 两套判据一致。
    ⚠️ 下游阶段的 `sort_prev` 指向它时：**拦住**（不静默 SET NULL）—— 悄悄改别人的前置
    是数据静默变更，用户应显式改。
    """
    stage = await _get_stage(db, stage_id)
    await _require_node_write(db, user, stage.project_id)

    if (await db.scalar(select(func.count(models.CommissioningRecord.id))
                        .where(models.CommissioningRecord.stage_id == stage.id))) or 0:
        raise HTTPException(400, "该阶段已有调试记录，不能删除（可停用）")
    if (await db.scalar(select(func.count(models.CommissioningDeviceStageState.id))
                        .where(models.CommissioningDeviceStageState.stage_id == stage.id,
                               models.CommissioningDeviceStageState.status
                               != COMMISSIONING_PENDING))) or 0:
        raise HTTPException(400, "该阶段已有设备结论，不能删除（可停用）")
    dependents = (await db.execute(
        select(models.CommissioningStage.name)
        .where(models.CommissioningStage.sort_prev == stage.id))).scalars().all()
    if dependents:
        raise HTTPException(
            400, f"阶段「{'、'.join(dependents)}」以本阶段为前置，请先改掉它们的前置再删除")

    snapshot = _stage_snapshot(stage)
    # 清阶段授权（阶段没了，授权行无意义；FK 是 RESTRICT ⇒ 必须先清）
    await db.execute(sa_delete(models.UserProjectStagePermission)
                     .where(models.UserProjectStagePermission.stage_id == stage.id))
    await db.execute(sa_delete(models.CommissioningDeviceStageState)
                     .where(models.CommissioningDeviceStageState.stage_id == stage.id))
    db.add(_stage_audit(user.id, stage.project_id, "delete", stage_id=stage.id,
                        before=snapshot, snapshot=None))
    await db.delete(stage)
    # 🔴 审计 P3-3（2026-10-03）：上面的守卫 + 清理已覆盖**当前** 5 条 RESTRICT
    #   （records / device_stage_states / sort_prev / stage_permission，pg_constraint 实测），
    #   但**将来**若新增一张引用表而忘了加守卫，这里就会撞库级 RESTRICT ⇒ 500。
    #   ⇒ 兜底：把 IntegrityError 翻成 409（FK 冲突）+ 阶段名，而不是让 DB 原文冒到用户面前。
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        raise HTTPException(
            409,
            f"阶段「{snapshot.get('name') or stage_id}」仍被其它数据引用，无法删除：{e.orig}"
            if snapshot.get("name") else
            f"阶段 #{stage_id} 仍被其它数据引用，无法删除：{e.orig}",
        ) from e
    return {"ok": True}


