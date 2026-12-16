"""调试 · 实物码候选与资产页调试历史的**视图取数辅助**（§4 / §6.2 / §6.5）

从 `routers/comm_asset.py` 拆出（2026-12-15）：拆分端点主体后 helper 增多，原文件撞
`C16 单文件 >800 行` 门禁（只降不升）。本模块无路由、无副作用 —— 端点仍在 `comm_asset.py`。
"""
from typing import Dict, List, Optional, Set, Tuple

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, schemas
from .acl_engine import ACCESS_READ
from .asset_code import normalize_material_code, verify_asset_code
from .commissioning_candidates import _asset_blockers, _occupancy_map
from .commissioning_device_fields import bound_fields_map
from .constants import ASSET_DELIVERED, COMMISSIONING_PASSED


async def _asset_map(db: AsyncSession, asset_ids: List[int]) -> Dict[int, models.InventoryAsset]:
    if not asset_ids:
        return {}
    rows = (await db.execute(
        select(models.InventoryAsset).where(models.InventoryAsset.id.in_(asset_ids))
    )).scalars().all()
    return {a.id: a for a in rows}


async def _material_map(db: AsyncSession, material_ids: Set[int]) -> Dict[int, models.Material]:
    if not material_ids:
        return {}
    rows = (await db.execute(
        select(models.Material).where(models.Material.id.in_(list(material_ids)))
    )).scalars().all()
    return {m.id: m for m in rows}


async def _user_name_map(db: AsyncSession, user_ids: Set[int]) -> Dict[int, str]:
    ids = [i for i in user_ids if i]
    if not ids:
        return {}
    rows = (await db.execute(
        select(models.User.id, models.User.username).where(models.User.id.in_(ids))
    )).all()
    return {uid: uname for uid, uname in rows}


def _asset_in_project(a: models.InventoryAsset, subtree: Set[int],
                      root_contract_id: Optional[int]) -> bool:
    """H1 / H1b：去向在本项目子树，或**供货移交**件按合同兜底。

    移交交付的码只写 status/warehouse/customer/contract，不写 `project_node_id`
    （唯一写入点是领用过账）—— 只按 H1 会把这类现场设备全部漏掉。
    """
    if a.project_node_id is not None:
        return a.project_node_id in subtree
    return root_contract_id is not None and a.contract_id == root_contract_id


async def _resolve_exact_asset(db: AsyncSession, code: str) -> models.InventoryAsset:
    """精确扫码：格式不是 422 就是 404，绝不「查不到就当没有」静默成功。"""
    norm = normalize_material_code(code)
    if not verify_asset_code(norm):
        raise HTTPException(422, "实物码格式不正确（校验位不符）")
    asset = await db.scalar(
        select(models.InventoryAsset).where(models.InventoryAsset.asset_code == norm)
    )
    if asset is None:
        raise HTTPException(404, "未找到该实物码")
    return asset


async def _candidate_pool(
    db: AsyncSession, *, code: Optional[str], q: Optional[str],
    asset: Optional[models.InventoryAsset], subtree: Set[int],
    root_contract_id: Optional[int],
) -> Tuple[List[models.InventoryAsset], List[models.InventoryAsset]]:
    """候选池 = 已交付 ∧（去向在本项目子树 ∨ 移交件按合同兜底）。

    精确码**不按状态/项目预筛**，让它带着 blockers 回来 —— 使用者扫错码
    （未交付 / 跨项目 / 被占用）时必须看到**具体原因**（§11.4 第 2 条）。
    返回 `(pool, display_rows)`：统计口径用 `pool`（归属筛后），展示用 `display_rows`。
    """
    if code:
        pool_rows = [asset] if (asset is not None and asset.status == ASSET_DELIVERED) else []
    else:
        stmt = select(models.InventoryAsset).where(
            models.InventoryAsset.status == ASSET_DELIVERED)
        if q:
            # 2026-12-15（用户指正）：搜索/筛选按**实物码档案记录的物料**匹配 —— 不只按码面
            # 文本（码面恰好带物料码段只因人眼可读设计，物料改名/替代后就对不上，且
            # 「筛选物料」本应看记录里的 material_id → 物料档案）。
            kw = f"%{q.strip()}%"
            mat_ids = select(models.Material.id).where(or_(
                models.Material.code.ilike(kw),
                models.Material.name.ilike(kw),
            ))
            stmt = stmt.where(or_(
                models.InventoryAsset.asset_code.ilike(kw),          # 扫码/码面片段
                models.InventoryAsset.material_code_snapshot.ilike(kw),  # 建档时记录的物料码
                models.InventoryAsset.material_id.in_(mat_ids),      # 物料档案（当前物料码/名称）
            ))
        pool_rows = list((await db.execute(
            stmt.order_by(models.InventoryAsset.asset_code))).scalars().all())
    pool = [a for a in pool_rows if _asset_in_project(a, subtree, root_contract_id)]
    display_rows = [asset] if (code and asset is not None) else pool
    return pool, display_rows


def _filter_contract_q(items: List[schemas.AssetCandidateItem],
                       contract_q: Optional[str]) -> List[schemas.AssetCandidateItem]:
    """合同信息模糊筛（2026-12-16 使用者：候选表右上角合同筛选）。

    按行内展示的合同号/外部编号/甲方名称做忽略大小写片段匹配；空/缺省原样返回。
    只过滤展示列表（同 `material_only`），**不是**归属判据，也不改 `blockers`。
    """
    cq = (contract_q or "").strip().lower()
    if not cq:
        return items
    return [it for it in items
            if cq in " ".join(filter(None, (
                it.contract_no, it.contract_external_no, it.contract_customer_name,
            ))).lower()]


async def _contract_map(db: AsyncSession, contract_ids: Set[int]
                        ) -> Dict[int, Tuple[str, Optional[str], Optional[str]]]:
    """候选行展示用：合同 id → (合同号, 外部编号, 甲方名称)（2026-12-16 新增，纯展示）。

    与 `contract_same` 无关 —— 合同不参与候选筛选/能否装（H1b 移交件兜底仍在 `_asset_in_project`）。
    只给有合同的资产展示「合同号 + 外部编号 + 甲方」，无合同（备库/无合同领用）三字段为 None。
    """
    ids = [i for i in contract_ids if i]
    if not ids:
        return {}
    rows = (await db.execute(
        select(models.SupplyContract.id, models.SupplyContract.contract_no,
               models.SupplyContract.external_no, models.Customer.name)
        .join(models.Customer, models.Customer.id == models.SupplyContract.customer_id)
        .where(models.SupplyContract.id.in_(ids))
    )).all()
    return {cid: (no, ext, cust) for cid, no, ext, cust in rows}


async def _candidate_maps(db: AsyncSession, display_rows: List[models.InventoryAsset]):
    """候选行的占用 / 物料 / 节点名 / 合同信息一次批量取数（避免逐行 N+1）。"""
    occ = await _occupancy_map(db, [a.id for a in display_rows])
    occ_dev_ids = {s.device_id for s in occ.values()}
    occ_devs: Dict[int, models.Device] = {}
    if occ_dev_ids:
        occ_devs = {d.id: d for d in (await db.execute(
            select(models.Device).where(models.Device.id.in_(list(occ_dev_ids)))
        )).scalars().all()}
    mmap = await _material_map(db, {a.material_id for a in display_rows})
    node_ids = {a.project_node_id for a in display_rows if a.project_node_id is not None}
    nmap: Dict[int, str] = {}
    if node_ids:
        nmap = {nid: nname for nid, nname in (await db.execute(
            select(models.ProjectNode.id, models.ProjectNode.name).where(
                models.ProjectNode.id.in_(list(node_ids)))
        )).all()}
    cmap = await _contract_map(db, {a.contract_id for a in display_rows if a.contract_id})
    return occ, occ_devs, mmap, nmap, cmap


def _build_candidate_items(
    *, display_rows: List[models.InventoryAsset], ctx, user: models.User,
    match_set: Set[int], root_contract_id: Optional[int],
    root_node: Optional[models.ProjectNode], subtree: Set[int],
    nmap: Dict[int, str], mmap: Dict[int, models.Material],
    occ: Dict[int, models.CommissioningDeviceAsset], occ_devs: Dict[int, models.Device],
    cmap: Dict[int, Tuple[str, Optional[str], Optional[str]]],
) -> Tuple[List[schemas.AssetCandidateItem], int]:
    """逐行装配候选（含行级 ACL 剔除计数 `out_of_acl`）。"""
    items: List[schemas.AssetCandidateItem] = []
    out_of_acl = 0
    for a in display_rows:
        # 行级 ACL：项目树里可能只授了设备所在子树，兄弟子树的资产不得出现在候选里
        if a.project_node_id is not None and not ctx.node_allowed(
                user.id, a.project_node_id, ACCESS_READ):
            out_of_acl += 1
            continue
        seg = occ.get(a.id)
        occ_dev = occ_devs.get(seg.device_id) if seg is not None else None
        m = mmap.get(a.material_id)
        in_project = _asset_in_project(a, subtree, root_contract_id)
        # 2026-12-16：展示资产**自己的**当前归属合同（合同号/外部编号/甲方），不做一致判断。
        cinfo = cmap.get(a.contract_id) if a.contract_id else None
        items.append(schemas.AssetCandidateItem(
            asset_id=a.id,
            asset_code=a.asset_code,
            material_id=a.material_id,
            material_code=(m.code if m else None) or a.material_code_snapshot,
            material_name=m.name if m else None,
            vendor_serial=a.vendor_serial,
            project_node_id=a.project_node_id,
            project_node_name=nmap.get(a.project_node_id or 0),
            status=a.status,
            installed_device_id=occ_dev.id if occ_dev else (seg.device_id if seg else None),
            installed_device_code=occ_dev.code if occ_dev else None,
            contract_no=cinfo[0] if cinfo else None,
            contract_external_no=cinfo[1] if cinfo else None,
            contract_customer_name=cinfo[2] if cinfo else None,
            material_match=(a.material_id in match_set),
            material_mismatch_reason=(
                None if a.material_id in match_set else
                (f"该码属于物料 {((m.code if m else None) or a.material_code_snapshot)}，"
                 "本模板适用物料不含它")
            ),
            source="project_out" if (in_project and a.project_node_id is not None) else "transfer",
            blockers=_asset_blockers(
                asset=a,
                project_root_name=(nmap.get(a.project_node_id or 0) if a.project_node_id else None),
                device_root_name=(root_node.name if root_node else None),
                in_project=in_project,
                occupied_device=occ_dev,
            ),
        ))
    return items, out_of_acl


async def _commissioning_segments_out(
    db: AsyncSession,
    visible: List[models.CommissioningDeviceAsset],
    devs: Dict[int, models.Device],
    umap: Dict[int, str],
    node_names: Dict[int, str],
) -> List[schemas.AssetCommissioningSegmentRead]:
    """把可见段补成资产页「调试历史」：记录按段分组、项通过数一次聚合。"""
    seg_ids = [s.id for s in visible]
    recs = (await db.execute(
        select(models.CommissioningRecord)
        .where(models.CommissioningRecord.device_asset_id.in_(seg_ids))
        .order_by(models.CommissioningRecord.performed_at.desc(),
                  models.CommissioningRecord.id.desc())
    )).scalars().all()
    rec_ids = [r.id for r in recs]
    # 项通过数：一次聚合（逐条 count 就是 N+1）
    passed_map: Dict[int, tuple] = {}
    if rec_ids:
        for rid, total, passed in (await db.execute(
            select(models.CommissioningRecordItem.record_id,
                   func.count(models.CommissioningRecordItem.id),
                   func.count(models.CommissioningRecordItem.id).filter(
                       models.CommissioningRecordItem.result == COMMISSIONING_PASSED))
            .where(models.CommissioningRecordItem.record_id.in_(rec_ids))
            .group_by(models.CommissioningRecordItem.record_id)
        )).all():
            passed_map[rid] = (int(passed or 0), int(total or 0))
    stage_names: Dict[int, str] = {}
    sid_set = {r.stage_id for r in recs if r.stage_id}
    if sid_set:
        stage_names = {sid: sname for sid, sname in (await db.execute(
            select(models.CommissioningStage.id, models.CommissioningStage.name).where(
                models.CommissioningStage.id.in_(list(sid_set)))
        )).all()}
    rec_user_names = await _user_name_map(db, {r.performed_by for r in recs if r.performed_by})

    by_seg: Dict[int, List[schemas.AssetCommissioningRecordRead]] = {}
    for r in recs:
        if r.device_asset_id is None:   # 查询已 .in_(seg_ids) 过滤；仅为类型收窄
            continue
        p, t = passed_map.get(r.id, (0, 0))
        by_seg.setdefault(int(r.device_asset_id), []).append(
            schemas.AssetCommissioningRecordRead(
                record_id=r.id, record_no=r.record_no,
                stage_name=stage_names.get(r.stage_id) if r.stage_id else None,
                performed_at=r.performed_at,
                performed_by_name=rec_user_names.get(r.performed_by or 0),
                performer_name=r.performer_name,
                result=r.result, items_passed=p, items_total=t,
            ))

    # 2026-12-16（R-0416）：设备名在装实物码期间取自实物码（物料名，实时派生）
    bound_fields = await bound_fields_map(db, [s.device_id for s in visible])
    out: List[schemas.AssetCommissioningSegmentRead] = []
    for s in visible:
        d = devs[s.device_id]
        bf = bound_fields.get(d.id)
        out.append(schemas.AssetCommissioningSegmentRead(
            segment_id=s.id, seq=s.seq,
            installed_at=s.installed_at,
            installed_by_name=umap.get(s.installed_by or 0),
            removed_at=s.removed_at,
            removed_by_name=umap.get(s.removed_by or 0),
            remove_reason=s.remove_reason,
            device=schemas.AssetCommissioningDeviceRead(
                device_id=d.id, device_code=d.code, device_name=(bf.get("name") if bf else d.name),
                project_node_name=node_names.get(d.project_node_id),
                status=d.status, is_void=d.is_void, voided_at=d.voided_at,
            ),
            records=by_seg.get(s.id, []),
        ))
    return out


