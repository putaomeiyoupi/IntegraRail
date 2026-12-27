"""/commissioning · 设备阶段进度（阶段汇总 / 单设备阶段视图）（R-0341：从 comm_device.py 拆出）。"""
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..permissions import require_any

from .comm_location import location_subtree_ids
from .commissioning import (
    _get_category,
    _get_device,
    _get_node,
    _get_template,
    _project_root_of,
    _recompute_device_status,
    _relevant_stages_for_device,
    _stage_rows_for_device,
    _stage_states_of_device,
    _stages_of_project,
    _submitted_stages_of_device,
    _submitted_stages_of_devices,
    _visible_node_ids,
)

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


@router.get("/devices/stage-summary", response_model=List[schemas.DeviceStageSummaryItem])
async def devices_stage_summary(
    node_id: Optional[int] = None,
    category_id: Optional[int] = None,
    template_id: Optional[int] = None,
    location_id: Optional[int] = None,   # 安装位置子树筛选（与 list_devices 同口径，B5-12）
    frozen: Optional[int] = None,
    status: Optional[str] = None,
    active_state: Optional[str] = None,   # active|inactive|all（空=全部）
    void_state: Optional[str] = None,     # registered|void|all（空=全部）
    include_subtree: bool = False,
    limit: int = 200,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """**设备列表页**每行「阶段进度点串」的批量数据源（§12.10.1 / §12.12 B8）。

    与 `GET /commissioning/devices` **同一套过滤参数**（node_id/category_id/template_id/
    frozen/status/include_subtree/limit/offset）⇒ 前端「列表」与「点串」两次请求用相同
    查询串即可对齐，不会出现"列表 20 台、点串 18 条"的错位。
    ⚠️ 若逐台请求 `/{id}/stages` 就是 **N+1**（默认 200 台 × 1 往返）⇒ 本端点存在的唯一理由
    就是**一次批量**把 N 台 × N 阶段的派生态算出来（**复用 `_stage_rows_for_device`**，
    与详情页同一函数、不可能分叉）。

    权限：读侧只要 `commissioning:read`（与 `/{id}/stages` 同口径：阶段授权是**写**权限的
    特化，读不受约束 §12.5 红线）。⚠️ 因此**不返回** `can_write`（那是详情页提交弹窗才要的
    能力提示，列表点串不需要）。
    """
    if node_id is None and category_id is None and template_id is None and location_id is None:
        raise HTTPException(422, "请至少按 节点/分类/模板/位置 之一过滤")
    if limit < 1 or limit > 1000:
        raise HTTPException(422, "limit 应在 1..1000 之间")
    if offset < 0:
        raise HTTPException(422, "offset 不能为负")
    # ── 复刻 list_devices 的过滤（保持两请求结果集一致）──
    vis = await _visible_node_ids(db, user)
    ids = None
    if node_id is not None:
        await _get_node(db, node_id)
        if vis is not None and node_id not in vis:
            raise HTTPException(403, "无权查看该节点")
        if include_subtree:
            all_pairs = (await db.execute(
                select(models.ProjectNode.id, models.ProjectNode.parent_id)
            )).all()
            children_of: dict[int, list[int]] = {}
            for nid, pid in all_pairs:
                if pid is not None:
                    children_of.setdefault(pid, []).append(nid)
            ids = set()
            stack = [node_id]
            while stack:
                cur = stack.pop()
                if cur in ids:
                    continue
                ids.add(cur)
                stack.extend(children_of.get(cur, []))
    stmt = select(models.Device).order_by(models.Device.id)
    if node_id is not None:
        stmt = stmt.where(models.Device.project_node_id.in_(ids or {node_id}))
    if category_id is not None:
        await _get_category(db, category_id)
        stmt = stmt.where(models.Device.category_id == category_id)
    if template_id is not None:
        await _get_template(db, template_id)
        stmt = stmt.where(models.Device.template_id == template_id)
    if location_id is not None:
        loc_ids = await location_subtree_ids(db, location_id)
        stmt = stmt.where(models.Device.location_id.in_(loc_ids))
    # B5-11：可见性下推 SQL（与 list_devices 同构）—— 先分页后 Python 过滤会让受限账号某页缺行
    if vis is not None:
        stmt = stmt.where(models.Device.project_node_id.in_(vis))
    if frozen is not None:
        stmt = stmt.where(models.Device.is_frozen.is_(bool(frozen)))
    if status is not None:
        stmt = stmt.where(models.Device.status == status)
    # 🔴 2026-10-10：停用位 / 在册位两个**正交**筛选。
    # ⚠️ **默认不过滤**（空 = 全部）：列表是台账视图，要看全量才不漏；
    #    「默认排除作废/停用」只施加在**统计**上（口径必须干净）⇒ 这个区别是有意的，勿对齐。
    if active_state is not None:
        if active_state == "active":
            stmt = stmt.where(models.Device.is_active.is_(True))
        elif active_state == "inactive":
            stmt = stmt.where(models.Device.is_active.is_(False))
        elif active_state != "all":
            raise HTTPException(422, "active_state 仅支持 active|inactive|all")
    if void_state is not None:
        if void_state == "registered":
            stmt = stmt.where(models.Device.is_void.is_(False))
        elif void_state == "void":
            stmt = stmt.where(models.Device.is_void.is_(True))
        elif void_state != "all":
            raise HTTPException(422, "void_state 仅支持 registered|void|all")
    stmt = stmt.limit(limit).offset(offset)
    rows = (await db.execute(stmt)).scalars().all()
    if not rows:
        return []
    dev_ids = [d.id for d in rows]
    # ── 批量装载：结论行 + 已提交阶段集合（**一次查全**，不 per-device 查）──
    states_by_dev: Dict[int, Dict[int, str]] = {}
    for r in (await db.execute(
        select(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id.in_(dev_ids))
    )).scalars().all():
        states_by_dev.setdefault(r.device_id, {})[r.stage_id] = r.status
    submitted_by_dev = await _submitted_stages_of_devices(db, dev_ids)
    # ── 阶段按项目根分组（**每项目根只需查一次阶段**，别 per-device 查）──
    root_of_node: Dict[int, int] = {}
    stages_by_root: Dict[int, List] = {}
    out: List[schemas.DeviceStageSummaryItem] = []
    memo: dict = {}   # 阶段授权 memo 跨设备复用（本请求内装载一次即可）
    for d in rows:
        if d.project_node_id not in root_of_node:
            root_of_node[d.project_node_id] = await _project_root_of(db, d.project_node_id)
        root = root_of_node[d.project_node_id]
        if root not in stages_by_root:
            stages_by_root[root] = await _stages_of_project(db, root)   # 含停用
        stages = stages_by_root[root]
        states = states_by_dev.get(d.id, {})
        full = await _stage_rows_for_device(
            db, d, stages, states, submitted_by_dev.get(d.id, set()), user, memo)
        relevant = _relevant_stages_for_device(d, stages, states)
        out.append(schemas.DeviceStageSummaryItem(
            device_id=d.id,
            no_stage_hint=not relevant,
            stages=[schemas.DeviceStageSummaryRow(
                stage_id=r.stage_id, name=r.name, sort_order=r.sort_order,
                is_active=r.is_active, state=r.state, needed=r.needed,
            ) for r in full],
        ))
    return out


@router.get("/devices/{device_id}/stages", response_model=schemas.DeviceStageProgressOut)
async def device_stage_progress(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """该设备的**阶段进度**（刀 3 前端进度条 / 按阶段重开的数据源，§11.3 A4/A9）。

    ⚠️ **读侧**：只要求 ``commissioning:read``（或 report / admin）—— 阶段授权是**写**权限的
    特化，**读不受约束**（§12.5 红线：读本端点不因"没授某阶段"而 403）。每个阶段的
    ``can_write`` 是**服务端**判定后附上的**能力提示**（A9：前端不复刻权限逻辑）。
    ⚠️ **六态派生**（§12.10.1）**当场算、不落库**：
      ``passed``/``failed`` 读 ``stage_states``；无行（或行还在 ``pending``）时按
      **是否已提交过** + 前置是否通过分 ``in_progress`` / ``blocked``（待前置）/ ``ready``；
      停用阶段 ⇒ ``skipped``。
      🔴 **B5「已提交过 ⇒ 优先自身结论」**：某阶段已提交过记录（有 ``records`` 行），但
      ``stage_states`` 行是 ``pending``（典型来源 = **按阶段 reopen** 把结论清回 pending）⇒
      判为 ``in_progress``（"调过一轮、未全通过"），**不再显示** ``ready``/"未开始"，
      否则用户会以为"我之前填的东西没了"。⚠️ 只有当该阶段**从未提交过**时才去看前置
      （``blocked`` / ``ready``）。
    ⚠️ **门禁判据与提交侧一致**（复用 ``_stage_prev_blocked``）⇒ 前端看到的 ``blocked``
      与后端提交时的 409 判据**同源**，不会出现"UI 说能提交、后端拒"。
    ⚠️ ``no_stage_hint``：该设备在任何启用阶段都**无项且无结论** ⇒ 前端显示 §9-A3 兜底文案
      （手工建档 / 存量未回填设备会命中）。
    """
    dev = await _get_device(db, device_id)
    # B5-10：与同域 `list_device_records` 同口径的节点 ACL 读闸（缺失时跨项目可读阶段进度）。
    vis = await _visible_node_ids(db, user)
    if vis is not None and dev.project_node_id not in vis:
        raise HTTPException(403, "无权查看该设备")
    project_id = await _project_root_of(db, dev.project_node_id)
    stages = await _stages_of_project(db, project_id)          # 含停用（skipped 要显示）
    states = await _stage_states_of_device(db, dev.id)
    submitted_stages = await _submitted_stages_of_device(db, dev.id)
    memo: dict = {}   # 阶段授权单请求 memo（N 次判定 → 1 次装载，同 build_stage_perm_rows 手法）
    out = await _stage_rows_for_device(db, dev, stages, states, submitted_stages, user, memo)
    relevant = _relevant_stages_for_device(dev, stages, states)
    return schemas.DeviceStageProgressOut(
        device_id=dev.id,
        device_status=await _recompute_device_status(db, dev),
        stages=out,
        no_stage_hint=not relevant,
    )
