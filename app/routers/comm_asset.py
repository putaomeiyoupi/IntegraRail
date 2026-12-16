"""调试 · 实物码装配（件级装配段 / 候选 / 装配 / 拆下 / 更换历史）

对应方案 `docs/PLAN_asset_commissioning_2026-12-14.md` v1.6.1：
- §4  候选硬约束（H1 同项目根 / H1b 移交件按合同兜底 / H2 只认已交付 / H3 未占用 / H4 可解析）
- §5  装配段生命周期、外部设备（⚠️ §5.5「序列号只校验不带出」已被 2026-12-16 R-0416 取代：
      绑定期间名称/型号/序列号以实物码为唯一真源、实时派生；装配覆盖设备列，详见
      `app/commissioning_device_fields.py`）
- §6.2 / §6.3 / §6.3b  候选、装配、拆下
- §8.1 / §8.4  设备读闸 + 候选行级 ACL 收窄（同项目兄弟子树不得越权可见）

🔴 **两个原子动作，没有第三个**（2026-12-15 用户定）：
   机位只有「有件 / 空着」两态。「装配」建段、「拆下」关段。
   业务上说的**换装 = 先拆下、再装新件**，接口层**没有** `/asset/swap`。
   ⇒ 不要把「装」写成「有件时也能改东西」（v1.2 的「原地替换」已撤销），
     那会让状态机回到三态、并重新需要「更换原因 vs 拆下原因」两套语义。

⚠️ 「当前件」= 该设备 **`seq` 最大**的那一段，**不是** `removed_at IS NULL`：
   设备作废会关闭最后一段（`remove_reason='设备作废'`），此时没有在装段，但当前件仍在。
   两个判据各有用途，别互换（开段判据用 `removed_at IS NULL`，当前件判据用 `max(seq)`）。

铁律（DEV_CODING_GUIDE §3.3）：写操作 `commit` 必须在其全部回写之后一次性执行。
"""
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..acl_engine import ACCESS_READ
from ..asset_code import normalize_material_code, verify_asset_code
from ..commissioning_device_fields import (
    apply_bound_fields, bound_fields_map, sync_device_from_asset,
)
from ..commissioning_perm import build_project_acl_from_db
from ..constants import ASSET_DELIVERED
from ..database import get_db
from ..permissions import has_permission, require_any

from ..commissioning_asset_views import (
    _asset_map, _build_candidate_items, _candidate_maps, _candidate_pool,
    _commissioning_segments_out, _filter_contract_q, _material_map,
    _resolve_exact_asset, _user_name_map,
)
from ..commissioning_candidates import (
    _asset_blockers, _material_match_set, _subtree_node_ids,
)
from .commissioning import (
    _get_device, _is_admin, _project_root_of, _recompute_device_status, _require_node_write,
)

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ============================== 装配段：共享取数 ==============================
async def _current_segment(db: AsyncSession, device_id: int) -> Optional[models.CommissioningDeviceAsset]:
    """**当前件** = 该设备 `seq` 最大的段（含已拆下/已作废设备，见模块 docstring）。"""
    return await db.scalar(
        select(models.CommissioningDeviceAsset)
        .where(models.CommissioningDeviceAsset.device_id == device_id)
        .order_by(models.CommissioningDeviceAsset.seq.desc())
        .limit(1)
    )


async def _open_segment(db: AsyncSession, device_id: int) -> Optional[models.CommissioningDeviceAsset]:
    """**在装段** = `removed_at IS NULL`（每设备至多一条，`uq_cda_device_open` 兜底）。"""
    return await db.scalar(
        select(models.CommissioningDeviceAsset).where(
            models.CommissioningDeviceAsset.device_id == device_id,
            models.CommissioningDeviceAsset.removed_at.is_(None),
        )
    )


async def _segment_open_by_asset(db: AsyncSession, asset_id: int) -> Optional[models.CommissioningDeviceAsset]:
    """该实物当前被哪个位置占着（`uq_cda_asset_open` 意义上「同时只在一个位置」）。"""
    return await db.scalar(
        select(models.CommissioningDeviceAsset).where(
            models.CommissioningDeviceAsset.asset_id == asset_id,
            models.CommissioningDeviceAsset.removed_at.is_(None),
        )
    )


async def _segment_reads(db: AsyncSession, segs: List[models.CommissioningDeviceAsset],
                         current_id: Optional[int]) -> List[schemas.DeviceAssetRead]:
    """把段行补成可展示形态（实物码/物料/操作人姓名 + 当前件标记）。

    ⚠️ 一次批量取，不要逐段查库（一件实物可能装过很多次）。
    """
    amap = await _asset_map(db, [s.asset_id for s in segs])
    mmap = await _material_map(db, {a.material_id for a in amap.values()})
    umap = await _user_name_map(
        db, {u for s in segs for u in (s.installed_by, s.removed_by) if u}
    )
    out: List[schemas.DeviceAssetRead] = []
    for s in segs:
        d = schemas.DeviceAssetRead.model_validate(s)
        a = amap.get(s.asset_id)
        if a is not None:
            d.asset_code = a.asset_code
            d.material_id = a.material_id
            m = mmap.get(a.material_id)
            d.material_code = (m.code if m else None) or a.material_code_snapshot
            d.material_name = m.name if m else None
            d.vendor_serial = a.vendor_serial
        d.installed_by_name = umap.get(s.installed_by or 0)
        d.removed_by_name = umap.get(s.removed_by or 0)
        d.is_current = (s.id == current_id)
        d.is_open = s.removed_at is None
        out.append(d)
    return out


async def _asset_summary(db: AsyncSession, dev: models.Device) -> Optional[schemas.AssetSummaryRead]:
    """设备台账「实物码」列：**当前在装件**的码 + 第几件 / 共几件（§7.3 / §7.4）。

    ⚠️ 这里判的是「有没有在装件」（`removed_at IS NULL`），**不是**「当前件」（`max(seq)`）：
       拆下后机位空着（§5.1「设备回未装」）⇒ 必须返回 `None`，前端才会给选码框 / 台账显示
       「未装」；若按 `max(seq)` 返回已关段，弹窗会显示「当前实物」而永远没有装配入口。
       「当前件」（含作废设备最后一段）只用于打印与更换历史的 `is_current`，两者别互换。
    """
    segs = (await db.execute(
        select(models.CommissioningDeviceAsset)
        .where(models.CommissioningDeviceAsset.device_id == dev.id)
        .order_by(models.CommissioningDeviceAsset.seq)
    )).scalars().all()
    if not segs or segs[-1].removed_at is not None:
        return None
    cur = segs[-1]
    amap = await _asset_map(db, [cur.asset_id])
    mmap = await _material_map(db, {a.material_id for a in amap.values()})
    a = amap.get(cur.asset_id)
    m = mmap.get(a.material_id) if a is not None else None
    return schemas.AssetSummaryRead(
        asset_id=cur.asset_id,
        asset_code=a.asset_code if a else None,
        material_code=((m.code if m else None) or (a.material_code_snapshot if a else None)),
        material_name=m.name if m else None,
        vendor_serial=a.vendor_serial if a else None,
        segment_id=cur.id,
        segment_seq=cur.seq,
        segment_count=len(segs),
        installed_at=cur.installed_at,
    )


async def _device_lite(db: AsyncSession, dev: models.Device) -> schemas.DeviceReadLite:
    rd = schemas.DeviceReadLite(
        id=dev.id, code=dev.code, name=dev.name, status=dev.status,
        serial_no=dev.serial_no, asset_external=dev.asset_external,
        asset_summary=await _asset_summary(db, dev),
    )
    # 2026-12-16（R-0416）：在装期间名称/型号/序列号实时取自实物码（唯一真源）
    bf = (await bound_fields_map(db, [dev.id])).get(dev.id)
    apply_bound_fields(rd, bf)
    return rd


async def asset_summary_map(db: AsyncSession, device_ids: List[int]
                            ) -> Dict[int, schemas.AssetSummaryRead]:
    """批量版 `_asset_summary`（设备台账列表用）。

    ⚠️ **一次聚合**取全部设备的段 + 一次取资产/物料：台账 200 行若逐行查就是 600 次查询
    （本仓对「列表懒加载」有过明确教训）。
    """
    if not device_ids:
        return {}
    segs = (await db.execute(
        select(models.CommissioningDeviceAsset)
        .where(models.CommissioningDeviceAsset.device_id.in_(device_ids))
        .order_by(models.CommissioningDeviceAsset.device_id,
                  models.CommissioningDeviceAsset.seq)
    )).scalars().all()
    if not segs:
        return {}
    by_dev: Dict[int, List[models.CommissioningDeviceAsset]] = {}
    for s in segs:
        by_dev.setdefault(s.device_id, []).append(s)
    amap = await _asset_map(db, [s.asset_id for s in segs])
    mmap = await _material_map(db, {a.material_id for a in amap.values()})
    out: Dict[int, schemas.AssetSummaryRead] = {}
    for did, seg_list in by_dev.items():
        cur = seg_list[-1]                      # 已按 seq 升序 ⇒ 末条即当前件
        if cur.removed_at is not None:          # 机位空着 ⇒ 台账显示「未装」/「外部」（同 `_asset_summary`）
            continue
        a = amap.get(cur.asset_id)
        m = mmap.get(a.material_id) if a is not None else None
        out[did] = schemas.AssetSummaryRead(
            asset_id=cur.asset_id,
            asset_code=a.asset_code if a else None,
            material_code=((m.code if m else None) or (a.material_code_snapshot if a else None)),
            material_name=m.name if m else None,
            vendor_serial=a.vendor_serial if a else None,
            segment_id=cur.id,
            segment_seq=cur.seq,
            segment_count=len(seg_list),
            installed_at=cur.installed_at,
        )
    return out


@router.get("/devices/{device_id}/asset-candidates",
            response_model=schemas.AssetCandidateList)
async def list_asset_candidates(
    device_id: int,
    code: Optional[str] = Query(None, description="完整实物码（精确命中；扫码枪主路径）"),
    q: Optional[str] = Query(None, description="片段搜索（人找码，不做绑定判据）"),
    exact: int = Query(0, ge=0, le=1, description="1 = 按 code 取单条（不存在 404）"),
    material_only: bool = Query(False, description="只看命中模板适用物料的件（默认不过滤）"),
    contract_q: Optional[str] = Query(
        None,
        description="按合同信息模糊筛选候选（合同号/外部编号/甲方名称，忽略大小写片段匹配；仅列表过滤、不是归属判据）",
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """候选实物码（§4 / §6.2）。

    - **硬约束**：同项目根（H1）、或移交件按合同兜底（H1b）、状态已交付（H2）、未被占用（H3）；
    - **初筛只剩物料一维**：命中模板清单（含替代链）的排前打标，默认**不过滤** ——
      硬拦会把非自采 / 临时替代 / 规格变更的设备挡死（L1「模板物料非必选」）；
    - **合同不参与筛选/判断**：只做 H1b 兜底认定；行内仅**展示**资产自身合同（合同号/外部编号/甲方名称）。
      2026-12-16 删除 `contract_same`（「合同一致/不一致」）：项目根可不挂合同、一项目可多合同，
      该比较无可靠语义（根无合同时恒 False ⇒ 误报「不一致」）；无合同的三字段为 None；
    - **合同信息模糊筛 `contract_q`**（2026-12-16 使用者：候选表右上角加合同筛选）：可选，
      按行内展示的合同号/外部编号/甲方名称做**忽略大小写片段匹配**；同 `material_only` 只是
      过滤展示列表（不改归属/能否装判据），空/缺省不过滤；
    - **ACL 逐行收窄**（§8.4）：项目 ACL 的授权粒度是子树，同项目兄弟子树的资产不得出现。
    """
    dev = await _get_device(db, device_id)
    ctx = await build_project_acl_from_db(db, memo={})
    # ⚠️ super-admin **不参与**项目 ACL 判定（与 `commissioning._visible_node_ids` 同一口径）：
    #    授权树一旦进入白名单模式，`device_allowed` 对管理员也会返回 False ——
    #    漏了这层旁路，管理员会被自己的配置挡在门外（调试台账/打印都放行，只有这里 403）。
    if not (_is_admin(user) or ctx.device_allowed(user.id, dev, ACCESS_READ)):
        raise HTTPException(403, "无权查看该设备的实物码候选")

    root_id = await _project_root_of(db, dev.project_node_id)
    root_node = await db.get(models.ProjectNode, root_id)
    root_contract_id = root_node.contract_id if root_node else None
    subtree = await _subtree_node_ids(db, root_id)
    match_set = await _material_match_set(db, dev.template_id)

    asset = await _resolve_exact_asset(db, code) if code else None
    pool, display_rows = await _candidate_pool(
        db, code=code, q=q, asset=asset, subtree=subtree, root_contract_id=root_contract_id)

    # ---- 统计分母（口径写在后端，前端不再自己算）----
    project_total, project_status_excluded = (await db.execute(
        select(
            func.count(models.InventoryAsset.id),
            func.count(models.InventoryAsset.id).filter(
                models.InventoryAsset.status != ASSET_DELIVERED),
        ).where(models.InventoryAsset.project_node_id.in_(list(subtree)))
    )).one()
    delivered_total = await db.scalar(
        select(func.count(models.InventoryAsset.id)).where(
            models.InventoryAsset.status == ASSET_DELIVERED)
    ) or 0
    # 已交付但**不属本项目**的件（帮助解释「我的码不见了」，§4.2）：
    # 减的是通过项目归属筛之后的 `pool`；精确扫码场景只看一件，不适用（置 0）。
    out_of_project = 0 if code else max(int(delivered_total) - len(pool), 0)

    occ, occ_devs, mmap, nmap, cmap = await _candidate_maps(db, display_rows)
    items, out_of_acl = _build_candidate_items(
        display_rows=display_rows, ctx=ctx, user=user, match_set=match_set,
        root_contract_id=root_contract_id, root_node=root_node, subtree=subtree,
        nmap=nmap, mmap=mmap, occ=occ, occ_devs=occ_devs, cmap=cmap,
    )

    # 排序：物料命中优先（只是排序，不是过滤），其余按码稳定排序
    items.sort(key=lambda it: (0 if it.material_match else 1, it.asset_code))
    if material_only:
        items = [it for it in items if it.material_match]
    # 合同信息模糊筛（2026-12-16 使用者：候选表右上角合同筛选，规则在 views 单点）
    items = _filter_contract_q(items, contract_q)

    # 统计基于完整 items（含占用件）：occupied / excluded.other_device 是
    # 「我的码去哪了」的唯一诊断计数，即使列表不列占用件也不能丢。
    stats = schemas.AssetCandidateStats(
        project_total=int(project_total or 0),
        candidate=sum(1 for it in items if not it.blockers),
        occupied=sum(1 for it in items if it.installed_device_id is not None),
        material_match=sum(1 for it in items if it.material_match),
        excluded=schemas.AssetCandidateExcluded(
            other_device=sum(1 for it in items if it.installed_device_id is not None),
            out_of_project=out_of_project,
            status=int(project_status_excluded or 0),
            out_of_acl=out_of_acl,
        ),
    )
    # 列表 = 可选项：已装到其它设备的件不列出（一件实物码只能装一台设备）。
    # ⚠️ 精确扫码（code=）是诊断路径，跳过此过滤：_candidate_pool 的 code 分支本就
    #    跳过占用预筛，必须让它带 blockers 回来才能解释「已装在设备 XXX」。
    selectable = items if code else [it for it in items if it.installed_device_id is None]
    total = len(selectable)
    page = selectable[offset: offset + limit]
    if exact and total == 0:
        # 码存在但被 ACL 剔除 ⇒ 同样报「未找到」，不泄露「存在但不给你看」（§8.4）
        raise HTTPException(404, "未找到该实物码")
    return schemas.AssetCandidateList(items=page, stats=stats)


# ============================== 装配（§6.3）==============================
async def assemble_asset(db: AsyncSession, dev: models.Device, user: models.User,
                         asset_code: str, override_reason: Optional[str] = None
                         ) -> models.CommissioningDeviceAsset:
    """**装配核心**（不 commit）：建段 `seq = max+1`，并回填存量未归属记录。

    调用方负责：前置状态（无在装件 / 非外部）、事务与 commit。
    两个调用点必须**共用本函数**（否则「同一套码校验」会写成两份，迟早漂移）：
      ① `POST /devices/{id}/asset`（先装后调）；
      ② `POST /devices/{id}/records` 同事务首轮装配（§6.4）。

    ⚠️ `seq` **不能硬写 1**：设备作废后恢复在册会留下 `seq=1` 的已关闭段，
       再装配若仍写 1 会撞 `uq_cda_seq (device_id, seq)` —— 变成不可读的 500。
    """
    code = normalize_material_code(asset_code)
    if not verify_asset_code(code):
        raise HTTPException(422, "实物码格式不正确（校验位不符）")
    asset = await db.scalar(
        select(models.InventoryAsset).where(models.InventoryAsset.asset_code == code)
    )
    if asset is None:
        raise HTTPException(404, "未找到该实物码")

    # ---- 装配子校验（§5.2 的 3.3 / 3.4 / 3.5 / 3.7；3.6「物料不匹配」**不拦**）----
    root_id = await _project_root_of(db, dev.project_node_id)
    root_node = await db.get(models.ProjectNode, root_id)
    subtree = await _subtree_node_ids(db, root_id)
    in_project = (
        (asset.project_node_id in subtree) if asset.project_node_id is not None
        else (root_node is not None and root_node.contract_id is not None
              and asset.contract_id == root_node.contract_id)
    )
    occ = await _segment_open_by_asset(db, asset.id)
    occ_dev = await db.get(models.Device, occ.device_id) if occ is not None else None
    blockers = _asset_blockers(
        asset=asset,
        project_root_name=(await db.scalar(select(models.ProjectNode.name).where(
            models.ProjectNode.id == asset.project_node_id))) if asset.project_node_id else None,
        device_root_name=root_node.name if root_node else None,
        in_project=in_project,
        occupied_device=occ_dev,
    )
    if blockers:
        # 占用单独给 409（「先拆下」是可执行的下一步）；其余是 400（参数/状态事实）
        raise HTTPException(409 if occ is not None else 400, blockers[0])
    # 🔴 2026-12-16（R-0416，使用者拍板）：**绑定期间以实物码为唯一真源** ——
    #    撤销原 §5.5「序列号只校验、不带出」：装配时直接用实物码三项覆盖设备列
    #    （名称←物料名 / 型号←物料规格 / 序列号←实物码出厂序列号），因此不再做
    #    「设备序列号≠实物码序列号 → 400」校验（换装：拆下后再绑新件时，设备列还
    #    留着上一件的旧序列号，旧校验必然误拦）。读取侧在装期间实时派生（见
    #    `commissioning_device_fields`），此处写入是未绑定态的兜底快照。
    next_seq = (await db.scalar(
        select(func.coalesce(func.max(models.CommissioningDeviceAsset.seq), 0)).where(
            models.CommissioningDeviceAsset.device_id == dev.id)
    )) or 0
    seg = models.CommissioningDeviceAsset(
        device_id=dev.id, asset_id=asset.id, seq=int(next_seq) + 1,
        installed_by=user.id, note=(override_reason or None),
    )
    db.add(seg)
    await db.flush()
    await sync_device_from_asset(db, dev, asset)
    # 存量补录（§5.3 第 2 行）：**首次装配且设备已有记录** ⇒ 把 `device_asset_id IS NULL`
    # 的历史记录一并回填到本段，码页立刻能看到这些历史（只允许一次：段一旦存在就不回填）。
    if int(next_seq) == 0:
        await db.execute(
            update(models.CommissioningRecord)
            .where(
                models.CommissioningRecord.device_id == dev.id,
                models.CommissioningRecord.device_asset_id.is_(None),
            )
            .values(device_asset_id=seg.id)
        )
    else:
        # 2026-12-15（用户拍板）：**拆下后重新装配，无论装回的是不是同一件，调试流程一律从头
        # 开始** —— 新段成立时该设备既有阶段结论行必须清零（拆下时已清过一次；这里兜住
        # 「拆下后先在无码/外部态提交过几轮再装件」：那批结论属于空机位，不能带进新件）。
        await _clear_stage_states(db, dev.id)
        await db.flush()
        dev.status = await _recompute_device_status(db, dev)
    dev.asset_external = False
    return seg


def _assemble_conflict(exc: IntegrityError) -> HTTPException:
    """把装配段的**库级唯一冲突**翻成可读 409（不是 500）。

    三个索引各对应一种真实并发场景，判断依据是 `orig` 里的索引名（PG 会原样带出）：
      · `uq_cda_asset_open` —— 这件实物刚刚被**别的设备**装上；
      · `uq_cda_device_open` —— 这台设备刚刚被**别人装上**了别的实物；
      · `uq_cda_seq` —— 同一设备并发装配撞了序号（罕见，但同样不能 500）。
    认不出的一律按 409「装配冲突」处理：路径只有装配会走到这里，
    给使用者一个「刷新重试」永远比给运维一个请求编号有用。
    """
    msg = str(getattr(exc, "orig", exc))
    if "uq_cda_asset_open" in msg:
        return HTTPException(409, "该实物码刚刚已被其它设备装配，请刷新后重试")
    if "uq_cda_device_open" in msg:
        return HTTPException(409, "该设备刚刚已装上其它实物，请刷新后重试")
    if "uq_cda_seq" in msg:
        return HTTPException(409, "装配序号冲突（并发装配），请刷新后重试")
    return HTTPException(409, "装配冲突，请刷新后重试")


@router.post("/devices/{device_id}/asset", response_model=schemas.AssetBindOut)
async def bind_device_asset(
    device_id: int,
    body: schemas.AssetBindIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:write")),
):
    """装配 / 标记外部 / 清除外部标记（三语义按字段组合判，顺序不可换）。

    前置判断**顺序固定**（v1.6.1 阻断 B-8-1 的修法）：
      ① 在装件**恰好就是这个码** ⇒ 200 幂等（`changed=false`，不新增段）；
      ② 有在装件、但不是这个码 ⇒ 400（先拆下、填原因，再装新件）；
      ③ 无在装件 ⇒ 继续装配。
    把 ② 放在 ① 前面会让「重复装同一码」被拦成 400 —— 同一请求两种结果。
    """
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    if dev.is_void:
        raise HTTPException(400, "设备已作废，不能装配实物")
    if dev.is_frozen:
        raise HTTPException(400, "设备已冻结（宿主节点已加子层），请先迁移到叶子节点")

    if body.asset_code is not None and body.external:
        raise HTTPException(400, "实物码与「非本公司采购」互斥，只能选其一")

    open_seg = await _open_segment(db, dev.id)

    # ---- 语义 2/3：无码 ----
    if body.asset_code is None:
        if body.external:
            # 标外部：不变式「外部 ⇒ 必须没有在装段」
            if open_seg is not None:
                a = (await _asset_map(db, [open_seg.asset_id])).get(open_seg.asset_id)
                raise HTTPException(
                    400,
                    f"该设备当前装着实物码 {a.asset_code if a else open_seg.asset_id}，"
                    "不能标记为非自采；请先『拆下』",
                )
            changed = not dev.asset_external
            dev.asset_external = True
            await db.commit()
            await db.refresh(dev)
            return schemas.AssetBindOut(
                device=await _device_lite(db, dev), segment=None, changed=changed)
        # 无码 + external=false ⇒ **只清除「非自采」标记**，不建段（§6.3 第三分支）
        if dev.asset_external:
            dev.asset_external = False
            await db.commit()
            await db.refresh(dev)
            return schemas.AssetBindOut(
                device=await _device_lite(db, dev), segment=None, changed=True)
        raise HTTPException(400, "请提供实物码，或勾选「非本公司采购（无实物码）」")

    # ---- 语义 1：装码 ----
    code = normalize_material_code(body.asset_code)
    if open_seg is not None:
        cur_asset = await db.get(models.InventoryAsset, open_seg.asset_id)
        same = cur_asset is not None and cur_asset.asset_code == code
        if same:
            # ① 幂等：在装件正是这个码
            seg_reads = await _segment_reads(db, [open_seg], open_seg.id)
            return schemas.AssetBindOut(
                device=await _device_lite(db, dev), segment=seg_reads[0], changed=False)
        # ② 有件但不同码 ⇒ 必须先拆下（不允许「本轮顺带换」）
        raise HTTPException(
            400,
            f"该设备已装有实物码 {cur_asset.asset_code if cur_asset else open_seg.asset_id}；"
            "如需更换，请先『拆下』并填写原因，再装新件",
        )

    if dev.asset_external:
        raise HTTPException(400, "该设备已标记为「非本公司采购」；请先清除该标记，再装配实物")

    # 🔴 2026-12-15（§12 风险表 / T17）：前置 `open_seg` 是**不加锁**的读，
    #    两台设备同时抢同一码时两个请求都会把它读成「空着」，真正兜底的是两条部分唯一索引
    #    （`uq_cda_asset_open` / `uq_cda_device_open`）与 `uq_cda_seq`。
    #    `commit()` 原本没有捕获 IntegrityError ⇒ 并发抢码会冒到顶层变成**不可读的 500**，
    #    而使用者该看到的是一句「刚刚被占了，刷新后重试」。故在此翻成 409。
    try:
        seg = await assemble_asset(db, dev, user, body.asset_code, body.override_reason)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise _assemble_conflict(exc) from exc
    await db.refresh(seg)
    seg_reads = await _segment_reads(db, [seg], seg.id)
    return schemas.AssetBindOut(
        device=await _device_lite(db, dev), segment=seg_reads[0], changed=True)


# ============================== 拆下（§6.3b）==============================
async def _clear_stage_states(db: AsyncSession, device_id: int) -> None:
    """删该设备**全部**阶段结论行（结论 = 当前装配的进度缓存，不是历史；§5.3）。

    替代方案「把 `reopen_from` 设为拆下时刻」会把 status 算成 `failed`
    （无基线后记录 ⇒ 累积判定返回失败），界面显示「调试未通过」——
    与「刚装上还没调」不是一回事，故用删行（与「懒创建：未开始 = 无行」同语义）。
    """
    await db.execute(
        delete(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id == device_id)
    )


@router.post("/devices/{device_id}/asset/detach", response_model=schemas.AssetBindOut)
async def detach_device_asset(
    device_id: int,
    body: schemas.AssetDetachIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:write")),
):
    """拆下（不装新件）：关当前段 + 清阶段结论 + 重算设备汇总位，**不建新段**。

    存在理由（§13.6）：实物送修/退库后设备的件仍占着 `uq_cda_asset_open`，
    不拆下就永远装不到别处；而「强行换装到另一件」在现场常常没有替代件。
    - 不碰 `asset_external`（拆下 ≠ 非自采，两个事实分开表达）；
    - 不构成绕过口：提交调试仍要求「装码 or 勾非自采」（§6.4）。
    """
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    seg = await _open_segment(db, dev.id)
    if seg is None:
        raise HTTPException(400, "该设备当前没有装配实物")
    seg.removed_at = func.now()
    seg.removed_by = user.id
    seg.remove_reason = body.reason.strip()
    if body.note:
        seg.note = body.note
    # 2026-12-16（R-0416）：拆下前把「最后一件」的名称/型号/序列号固化进设备列 ——
    # 关段后在装判据消失，读取落回设备列 ⇒ 台账不空白且恢复可编辑。
    asset = await db.get(models.InventoryAsset, seg.asset_id)
    if asset is not None:
        await sync_device_from_asset(db, dev, asset)
    await _clear_stage_states(db, dev.id)
    await db.flush()
    dev.status = await _recompute_device_status(db, dev)
    await db.commit()
    await db.refresh(seg)
    seg_reads = await _segment_reads(db, [seg], None)
    return schemas.AssetBindOut(
        device=await _device_lite(db, dev), segment=seg_reads[0], changed=True)


# ============================== 资产页调试历史（§6.5）==============================
async def asset_commissioning_block(db: AsyncSession, asset_id: int, user: models.User
                                    ) -> Optional[schemas.AssetCommissioningRead]:
    """实物码详情里的「调试历史」段 —— **按装配段分组**，只读。

    返回值的两种「空」**语义不同**（§8.6）：
    - `None` = 无权限（模块码或节点读任一不满足）⇒ 前端不渲染该区块；
    - `{segments: []}` = 有权限但该码没有任何调试记录 ⇒ 前端显示「尚无调试记录」。
    无权限者拿不到 `None` 以外的任何结构，因此**无法判断该实物是否被调试过**。

    ⚠️ 归集用 `records JOIN 段 ON records.device_asset_id = 段.id WHERE 段.asset_id = ?`，
       **不按 `asset_code` 反查资产**（码可能被解析错，且无索引友好性）。
    ⚠️ 一件实物可以出现在**多台设备**上（返修再调），各成一段，全部保留；
       设备已作废的段要标「设备已作废」（否则会被误读成在装）。
    """
    if not (has_permission(user, "commissioning:read")
            or has_permission(user, "commissioning:report")):
        return None
    segs = (await db.execute(
        select(models.CommissioningDeviceAsset)
        .where(models.CommissioningDeviceAsset.asset_id == asset_id)
        .order_by(models.CommissioningDeviceAsset.installed_at.desc(),
                  models.CommissioningDeviceAsset.id.desc())
    )).scalars().all()
    if not segs:
        return schemas.AssetCommissioningRead(segments=[])

    ctx = await build_project_acl_from_db(db, memo={})
    dev_ids = list({s.device_id for s in segs})
    devs = {d.id: d for d in (await db.execute(
        select(models.Device).where(models.Device.id.in_(dev_ids)))).scalars().all()}
    # 设备级读闸：无权的段**整段不出现**（不是逐字段脱敏 —— 脱敏仍会泄露「装过」）
    vis_all = _is_admin(user)          # 管理员旁路，同上
    visible = [s for s in segs
               if (devs.get(s.device_id) is not None
                   and (vis_all or ctx.device_allowed(user.id, devs[s.device_id], ACCESS_READ)))]
    if not visible:
        return None

    umap = await _user_name_map(
        db, {u for s in visible for u in (s.installed_by, s.removed_by) if u})
    node_names: Dict[int, str] = {}
    node_ids = {d.project_node_id for d in devs.values() if d.id in {s.device_id for s in visible}}
    if node_ids:
        node_names = {nid: nname for nid, nname in (await db.execute(
            select(models.ProjectNode.id, models.ProjectNode.name).where(
                models.ProjectNode.id.in_(list(node_ids)))
        )).all()}
    out = await _commissioning_segments_out(db, visible, devs, umap, node_names)
    return schemas.AssetCommissioningRead(segments=out)


# ============================== 更换历史（§6.1 / §7.4）==============================
@router.get("/devices/{device_id}/asset-history",
            response_model=schemas.DeviceAssetHistoryOut)
async def device_asset_history(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """设备详情「更换历史」：第 1 件 → 第 2 件 …（含已拆下与作废，一条不删）。

    读闸与设备读同口径：`require_any(commissioning:read, commissioning:report)` + 设备读 ACL，
    否则「报表岗在这条链路上突然无权限」（§8.1）。
    """
    dev = await _get_device(db, device_id)
    ctx = await build_project_acl_from_db(db, memo={})
    if not (_is_admin(user) or ctx.device_allowed(user.id, dev, ACCESS_READ)):
        raise HTTPException(403, "无权查看该设备的装配历史")
    segs = (await db.execute(
        select(models.CommissioningDeviceAsset)
        .where(models.CommissioningDeviceAsset.device_id == dev.id)
        .order_by(models.CommissioningDeviceAsset.seq)
    )).scalars().all()
    cur = segs[-1] if segs else None
    return schemas.DeviceAssetHistoryOut(
        device_id=dev.id, device_code=dev.code, asset_external=dev.asset_external,
        segment_count=len(segs),
        segments=await _segment_reads(db, list(segs), cur.id if cur else None),
    )
