"""/commissioning · 设备在册状态（作废 / 恢复 / 迁移 / 重开）（R-0341：从 comm_device.py 拆出）。"""
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError  # 审计 P3-3：库级 RESTRICT 兜底
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..commissioning_perm import stage_write_reason
from ..commissioning_device_fields import sync_device_from_asset
from ..constants import COMMISSIONING_PASSED, COMMISSIONING_PENDING
from ..database import get_db
from ..deps import get_current_user

from .commissioning import (
    _cat_leaf,
    _get_category,
    _get_device,
    _get_node,
    _get_stage,
    _project_root_of,
    _recompute_device_status,
    _require_node_write,
    _stage_audit,
    _stages_of_project,
)
from .comm_device import _host_leaf

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ---- 作废 / 恢复在册（2026-10-10）----
# 🔴 **作废是物理删除带记录设备的唯一替代出口**（`records.device_id` 是 ON DELETE CASCADE，
#    删设备会**静默销毁**记录 + 逐项明细 + 阶段状态）⇒ 作废只改「可见性 / 口径」，
#    **历史记录一行不动**。
async def _void_audit(db, user_id, dev, action, project_id, reason):
    db.add(_stage_audit(user_id, project_id, action, device_id=dev.id,
                        after={"is_void": dev.is_void, "reason": reason}))


@router.post("/devices/{device_id}/void", response_model=dict)
async def void_device(
    device_id: int,
    body: schemas.DeviceVoidIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """**作废**一台设备：从台账划掉（不参与统计口径），**历史记录完整保留**。

    🔴 **不变式：`is_void=True ⇒ is_active=False`** ——
       「停用」的前提是**设备还在册、只是暂时不用**；作废是**从册子上划掉**
       ⇒ 一台不存在的设备谈不上启用/停用 ⇒ 作废后「启用」是**不可达状态**。
    ⚠️ 刻意**不做 DB CheckConstraint**：那会把「先作废、再直调改 is_active」
       变成 IntegrityError 500，而这里拦 + 400 能给出可读理由。
    ⚠️ `reason` **必填**（schema 层 min_length=1）：无原因作废 = 静默藏数据，
       与「审计要可解释」冲突。
    ⚠️ **允许作废带记录的设备** —— 这正是作废的目的（物理删除被 CASCADE 挡住）。
       作废**不清任何历史**：记录 / 逐项明细 / 阶段状态全部原样保留可查。
    🔴 2026-12-15（方案 v1.6.1 §5.3 第 5 行）：作废必须**关闭当前在装段**
       （`removed_at/by` + `remove_reason='设备作废'`）—— 那台设备已经不在了，
       实物当然不在它上面。关闭后 `uq_cda_asset_open` 不再命中 ⇒ **码立刻可装到别处**
       （这正是「作废」而不是「停用」的实际含义，不关段就把码永久锁死在报废机上）。
       ⚠️ 与「拆下」的差别：拆下要**删结论行**（结论是当前装配的进度缓存），
          作废**不删**（本函数的承诺是「历史一行不动」，作废设备的成果要留着可查）。
    """
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    if dev.is_void:
        raise HTTPException(400, "该设备已作废，无需重复作废")
    project_id = await _project_root_of(db, dev.project_node_id)
    before = {"is_active": dev.is_active}
    dev.is_void = True
    dev.is_active = False          # ← 不变式：作废必然停用
    dev.void_reason = body.reason
    dev.voided_at = func.now()
    # §5.3：关闭当前在装段（释放实物码）。不建新段、不删结论行、不动记录。
    open_seg = await db.scalar(
        select(models.CommissioningDeviceAsset).where(
            models.CommissioningDeviceAsset.device_id == dev.id,
            models.CommissioningDeviceAsset.removed_at.is_(None),
        )
    )
    if open_seg is not None:
        # 2026-12-16（R-0416）：作废同样关闭在装段 ⇒ 关段前把该件三项固化进设备列
        #  （在装期间读取是实时派生的；关段后落回设备列，避免信息变回旧值/空白）。
        asset = await db.get(models.InventoryAsset, open_seg.asset_id)
        if asset is not None:
            await sync_device_from_asset(db, dev, asset)
        open_seg.removed_at = func.now()
        open_seg.removed_by = user.id
        open_seg.remove_reason = "设备作废"
    await _void_audit(db, user.id, dev, "void", project_id, body.reason)
    await db.commit()
    await db.refresh(dev)
    return {"ok": True, "is_void": dev.is_void, "is_active": dev.is_active,
            "was_active": before["is_active"]}


@router.post("/devices/{device_id}/unvoid", response_model=dict)
async def unvoid_device(
    device_id: int,
    body: schemas.DeviceUnvoidIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """**恢复在册**（作废的逆操作）。

    🔴 **恢复在册 ≠ 恢复启用** —— 恢复后 `is_active=False`（停用），
       需人**再明确点一次启用**才回到工作序列。
    ⚠️ 刻意**不还原**作废前的状态：作废期间项目情况可能已变（这台设备常正是因为
       方案推翻才作废的），自动启用会让一台刚恢复的设备**立刻计入
       「本阶段需调试 N 台」而无人注意** ⇒ 多一次点击换一个「不静默的状态变化」。
    ⚠️ `note` **必填**（schema 层）：恢复会**重新把设备放回统计口径**（基数变大），
       必须留下「为什么当初作废、现在又回来」的说明，与作废原因对称。
    """
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    if not dev.is_void:
        raise HTTPException(400, "该设备未作废，无需恢复在册")
    project_id = await _project_root_of(db, dev.project_node_id)
    dev.is_void = False
    dev.is_active = False          # ← 恒为停用；不还原作废前状态
    dev.void_reason = None
    dev.voided_at = None
    await _void_audit(db, user.id, dev, "unvoid", project_id, body.note)
    await db.commit()
    await db.refresh(dev)
    return {"ok": True, "is_void": dev.is_void, "is_active": dev.is_active}


async def _refresh_relocate_frozen(
    db: AsyncSession, changed: List[models.Device],
) -> Tuple[int, int]:
    """v2.3 单维重算：冻结仅来自项目树维度（宿主节点非叶子 → `frozen_node`）。

    目标侧已保证新节点为叶子；未变更节点按实时叶子性判定；
    仍非叶子的设备保持冻结（需先在项目树删子层或再迁移）。
    返回 `(thawed, still_frozen)`。
    """
    node_ids = {d.project_node_id for d in changed}
    branch_node_ids = {r[0] for r in (await db.execute(
        select(models.ProjectNode.parent_id).where(
            models.ProjectNode.parent_id.in_(node_ids)))).all()}
    thawed = still_frozen = 0
    for dev in changed:
        fn = dev.project_node_id in branch_node_ids   # 项目维度仍非叶子 → 保持冻结
        dev.frozen_node = fn
        dev.is_frozen = fn
        if fn:
            still_frozen += 1
        else:
            dev.frozen_at = None
            thawed += 1
    return thawed, still_frozen


@router.post("/devices/relocate", response_model=dict)
async def relocate_devices(
    body: schemas.DeviceRelocateIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """冻结设备迁移：改宿主到新叶子 → 自动解冻（v2.3 单维：冻结仅来自项目树）。

    - 目标至少给一项；均给时目标节点与目标分类必须同属一个项目树；
    - 设备只能在项目树内迁移（换叶子/换分类）：跨项目迁移需先删除重建；
    - 写权限按节点判定：源设备宿主、目标节点均须放行（分类归属项目，随节点校验）。
    - 解冻：迁到叶子节点 → 清 frozen_node（is_frozen 随之清零）；目标分类仅是常规
      换分类宿主（分类维度不再冻结设备，v2.3）。返回 moved / thawed（解冻数）/
      still_frozen（迁移后宿主节点仍非叶子而保持冻结数）。
    """
    if body.target_node_id is None and body.target_category_id is None:
        raise HTTPException(422, "至少指定目标节点或目标分类之一")
    tnode_root = None
    if body.target_node_id is not None:
        tnode = await _get_node(db, body.target_node_id, "目标节点")
        if not await _host_leaf(db, tnode.id):
            raise HTTPException(400, "目标节点非叶子，不能作为迁移目标")
        if not tnode.is_active:
            raise HTTPException(400, "目标节点已停用")
        await _require_node_write(db, user, tnode.id)
        tnode_root = await _project_root_of(db, tnode.id)
    tcat_project = None
    if body.target_category_id is not None:
        tcat = await _get_category(db, body.target_category_id)
        if not await _cat_leaf(db, tcat.id):
            raise HTTPException(400, "目标分类非叶子，不能作为迁移目标")
        if not tcat.is_active:
            raise HTTPException(400, "目标分类已停用")
        tcat_project = tcat.project_id
        if tnode_root is not None and tnode_root != tcat_project:
            raise HTTPException(400, "目标节点与目标分类须属于同一项目")

    moved = 0
    changed = []
    for did in dict.fromkeys(body.device_ids):
        # 🔴 审计 P3-4（2026-10-03 修复）：原先用 `db.get`（无锁）⇒ 两个并发 relocate
        #    可以同时通过下面的 code 冲突预检（都读到「目标位置没有同名设备」），
        #    然后**双双 commit**，由 DB 的 `UNIQUE(project_node_id, category_id, code)`
        #    （`app/models/commissioning.py` Device 类 docstring 的 Q1 拍板）拦下
        #    ⇒ `IntegrityError` 冒到顶层 = **500**。
        #   ⇒ 加 `FOR UPDATE` 行锁，让「预检 + 改」在**同一把锁**下串行：
        #     后到的请求会看到前一个已提交的改动 ⇒ 预检命中 ⇒ 400 可读文案。
        #     ⚠️ 锁只在本事务内有效，提交后立即释放（这是预期：本端点不是长事务编排）。
        dev = (await db.execute(
            select(models.Device).where(models.Device.id == did)
            .with_for_update()
        )).scalar_one_or_none()
        if dev is None:
            raise HTTPException(404, "设备不存在")
        if not dev.is_frozen:
            raise HTTPException(400, f"设备 {dev.code} 未冻结，无需迁移（改台账请用编辑）")
        await _require_node_write(db, user, dev.project_node_id)  # 源宿主须放行
        dev_root = await _project_root_of(db, dev.project_node_id)
        if tnode_root is not None and tnode_root != dev_root:
            raise HTTPException(400, f"设备 {dev.code} 与目标节点不属于同一项目（跨项目迁移需重建设备）")
        if tcat_project is not None and tcat_project != dev_root:
            raise HTTPException(400, f"设备 {dev.code} 与目标分类不属于同一项目（跨项目迁移需重建设备）")
        new_node = body.target_node_id if body.target_node_id is not None else dev.project_node_id
        new_cat = body.target_category_id if body.target_category_id is not None else dev.category_id
        # 新(节点,分类)下 code 冲突预检（DB 唯一约束兜底）
        if (await db.scalar(select(models.Device.id).where(
                models.Device.project_node_id == new_node,
                models.Device.category_id == new_cat,
                models.Device.code == dev.code,
                models.Device.id != dev.id))) is not None:
            raise HTTPException(400, f"设备 {dev.code} 在目标(节点,分类)下编号冲突")
        dev.project_node_id = new_node
        dev.category_id = new_cat
        changed.append(dev)
        moved += 1
    thawed, still_frozen = await _refresh_relocate_frozen(db, changed)
    # 🔴 审计 P3-4：上面的预检在**并发**下不绝对可靠（两个事务可同时通过预检），
    #    真正兜底的是 DB 的 UNIQUE 约束 —— 而 `commit()` 原本**没有**捕获 IntegrityError
    #    ⇒ 撞约束时 500（注释写的「DB 唯一约束兜底」**不成立**）。
    #   ⇒ 补兜底：把 IntegrityError 翻成 409 + 可读原因（哪个 code 冲突）。
    try:
        await db.commit()
    except IntegrityError as e:  # noqa: PERF203
        await db.rollback()
        codes = "、".join(d.code for d in changed[:5]) + ("…" if len(changed) > 5 else "")
        raise HTTPException(
            409,
            f"设备迁移失败：目标(节点,分类)下编号冲突（涉及 {codes}），"
            "可能是并发迁移所致，请刷新后重试或改用其它编号",
        ) from e
    return {"ok": True, "moved": moved, "thawed": thawed, "still_frozen": still_frozen}


@router.post("/devices/{device_id}/reopen")
async def reopen_device(
    device_id: int,
    body: Optional[schemas.ReopenIn] = None,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """重开调试（v3.0 **按阶段**）：``passed`` 阶段 → ``pending``，历史记录保留。

    ⚠️ body 带 ``stage_id`` ⇒ 只重开该阶段；**不带** ⇒ 重开该设备**全部已通过阶段**
    （设备级按钮的语义，§11.3 A4）。⚠️ 结论**设 pending 而非删行**（§11.3 A5）：
    删行会让「调过又重开」退化成「未开始」，且丢 ``updated_at`` 痕迹；设 pending
    保留行 ⇒ 阶段的「已提交过」事实仍在（这正是 A6 门禁的判据）。
    ⚠️ 每个被重开的阶段写一条 ``action='reopen'`` 审计（带 ``device_id``，A1）。
    """
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    if dev.is_frozen:
        raise HTTPException(400, "设备已冻结，请先迁移解冻")

    project_id = await _project_root_of(db, dev.project_node_id)
    states = (await db.execute(
        select(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id == dev.id,
            models.CommissioningDeviceStageState.status == COMMISSIONING_PASSED,
        )
    )).scalars().all()
    if body is not None and body.stage_id is not None:
        stage = await _get_stage(db, body.stage_id)
        if stage.project_id != project_id:
            raise HTTPException(422, "阶段与设备不属于同一项目")
        reason = await stage_write_reason(db, user, dev, stage.id)
        if reason:
            raise HTTPException(403, reason)
        states = [s for s in states if s.stage_id == stage.id]
        if not states:
            raise HTTPException(400, "该阶段未处于“已完成(passed)”状态，无需重开")
    else:
        # 设备级：重开**全部已通过阶段** ⇒ 逐阶段判写权限（无权限者跳过，不整单拒绝）
        memo: dict = {}
        allowed = []
        n_denied = 0
        denied_names: List[str] = []
        all_names = {s.id: s.name for s in await _stages_of_project(db, project_id)}
        for s in states:
            if await stage_write_reason(db, user, dev, s.stage_id, memo=memo):
                n_denied += 1
                denied_names.append(all_names.get(s.stage_id) or f"#{s.stage_id}")
            else:
                allowed.append(s)
        states = allowed
        if not states:
            # 🔴 审计 P3-2（2026-10-03 修复）：原先两种**成因不同**的情况共用一句
            #    「该设备没有可重开的阶段（无已通过阶段，或无对应阶段授权）」⇒
            #    用户看到「无已通过阶段」却真实原因是「**全部阶段都没授权**」，
            #    会去查阶段状态、而真因是权限 ⇒ 排查方向被带偏。
            #    阶段级分支（上面的 403）本来就把「无权限」单独报，这里口径应一致。
            if n_denied:
                names_str = "、".join(denied_names[:5]) + ("…" if n_denied > 5 else "")
                raise HTTPException(
                    403,
                    f"该设备已通过的 {n_denied} 个阶段均无「调试记录」写权限，无法重开：{names_str}"
                    f"（如确需操作，请联系项目管理员在「资源授权 → 调试管理阶段」中授权）",
                )
            raise HTTPException(400, "该设备没有处于“已完成(passed)”状态的阶段，无需重开")

    names = {s.id: s.name for s in await _stages_of_project(db, project_id)}
    reopened: List[str] = []
    for s in states:
        s.status = COMMISSIONING_PENDING
        # 🔴 2026-10-20（`R-0208`，迁移 0088）：重开 = **记复测窗口基线** `reopen_from`。
        #   阶段结论已改「跨轮累积」（每个项都要在基线后被调试过且最新为通过）⇒ 若只把
        #   `status` 置回 pending 而**不记基线**，下一次任意一次提交时，历史里"已经全过"会
        #   让阶段**立刻又**被判 completed ⇒ 重开形同无效。
        #   ⚠️ 用 `func.now()`（**DB 时钟**）而非 Python 时钟：`performed_at` 是 `func.now()`，
        #      两个时钟源不一致会让基线比较出现偏差。
        s.reopen_from = func.now()
        db.add(_stage_audit(user.id, project_id, "reopen", stage_id=s.stage_id,
                            device_id=dev.id,
                            after={"stage": names.get(s.stage_id), "to": "pending",
                                   "reopen_from": "now（复测窗口基线）"}))
        reopened.append(names.get(s.stage_id) or f"#{s.stage_id}")
    dev.status = await _recompute_device_status(db, dev)
    await db.commit()
    await db.refresh(dev)
    return {"ok": True, "reopened": reopened, "device_status": dev.status}
