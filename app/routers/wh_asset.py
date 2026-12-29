"""仓库 · 资产与一物一码（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import asset_ownership, models, schemas
from .. import warehouse_links as links
from ..database import get_db
from ..constants import ASSET_DELIVERED, CONTRACT_ACTIVE, CONTRACT_DRAFT, DOC_ASSET_ROLE_ZH, LABEL_PENDING
from ..deps import get_current_user
from ..inventory_actions import stock_in
from .warehouse import (
    _customer_default_warehouse,
    _POST, _READ, _WRITE, _now,
)
# 资产详情里的「调试历史」段（跨域只读取数，见 comm_asset 的同名函数 docstring）
from .comm_asset import asset_commissioning_block

router = APIRouter()

#: doc_type → 单据模型名。资产表只存 `(doc_type, doc_id)`，单号**现查**，
#: 不在资产上冗余存一份（存了就会与单据表漂移，且改单号不会同步）。
_DOC_MODEL_BY_TYPE = {
    "movement": "WhTransferOrder",
    "inbound": "WhInboundOrder",
    "outbound": "WhOutboundOrder",
    "assembly": "AssemblyOrder",
    "stocktake": "WhStocktakeOrder",
    # 2026-12-13：移交现在会更新码台账，详情页要能点回那张移交单
    "transfer_record": "TransferRecord",
    # B5-33：退回/一步调拨写 doc_type="transfer"（WhTransferOrder）；供货到货写 "supply_arrival"
    "transfer": "WhTransferOrder",
    "supply_arrival": "SupplyShipment",
}

# 单号列名不统一：仓库单据是 `order_no`，移交记录是 `transfer_no`，供货到货是 `shipment_no`。
_DOC_NO_ATTR = {"transfer_record": "transfer_no", "supply_arrival": "shipment_no"}


async def _doc_no_map(db: AsyncSession, keys) -> dict:
    """批量取 `(doc_type, doc_id) → 单号`。按类型分组查，避免 N+1。"""
    by_type: dict = {}
    for doc_type, doc_id in keys:
        if doc_type and doc_id:
            by_type.setdefault(doc_type, set()).add(int(doc_id))
    out: dict = {}
    for doc_type, ids in by_type.items():
        model_name = _DOC_MODEL_BY_TYPE.get(doc_type)
        cls = getattr(models, model_name, None) if model_name else None
        if cls is None:
            # 未知 doc_type 不报错：历史数据可能来自已下线的单据种类，
            # 详情页显示「单据 #id」总比整页 500 好。
            continue
        no_col = getattr(cls, _DOC_NO_ATTR.get(doc_type, "order_no"))
        for rid, no in (await db.execute(
            select(cls.id, no_col).where(cls.id.in_(list(ids)))
        )).all():
            out[(doc_type, int(rid))] = no
    return out


def _doc_ref(doc_type: Optional[str], doc_id: Optional[int], no_map: dict,
             *, role: Optional[str] = None, at=None) -> Optional[schemas.AssetDocRef]:
    if not doc_type or not doc_id:
        return None
    return schemas.AssetDocRef(
        doc_type=doc_type,
        doc_type_label=links.doc_label(doc_type),
        doc_id=int(doc_id),
        doc_no=no_map.get((doc_type, int(doc_id))),
        role=role,
        role_label=DOC_ASSET_ROLE_ZH.get(role) if role else None,
        at=at,
    )


@router.post("/assets/{aid}/label-first-print", response_model=schemas.AssetReprintRead,
             dependencies=[Depends(_WRITE)])
async def mark_asset_label_first_printed(
    aid: int,
    db: AsyncSession = Depends(get_db),
):
    """首次打印实物标签（走查 L-07）：只推进标签状态，**不写补打记录、不计补打次数**。

    与补打（``/reprint``）的区别：补打的留痕是给「异常高频补打」做审计线索的，
    首打只是正常流程节点；此前首打也走 ``/reprint``，历史里多出一条「首次打印」，
    补打次数从 1 起跑（第 1 次补打显示成第 2 次）。
    确认贴标仍只靠扫码（本接口只把 pending → printed）。
    """
    a = await db.get(models.InventoryAsset, aid)
    if a is None:
        raise HTTPException(404, "实物不存在")
    if a.label_status == LABEL_PENDING:
        a.label_status = "printed"
        await db.commit()
        await db.refresh(a)
    cnt = await db.scalar(
        select(func.count()).select_from(models.AssetLabelReprint)
        .where(models.AssetLabelReprint.asset_id == a.id)
    )
    return schemas.AssetReprintRead(
        asset_id=int(a.id), asset_code=a.asset_code, label_status=a.label_status,
        reprint_count=int(cnt or 0), reprinted_at=_now(),
    )


@router.post("/assets/{aid}/reprint", response_model=schemas.AssetReprintRead,
             dependencies=[Depends(_WRITE)])
async def reprint_asset_label(
    aid: int, payload: schemas.AssetReprintIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """补打实物标签（R-0322）：**补打同一个码，绝不生成新码**。

    实物码终身不变 —— 换码会让已经贴出去的那张标签指向一个不存在的码，追溯链断掉。
    记录补打次数只为留线索：异常高频可能意味着标签被撕、打印机故障，或有人在掩盖什么；
    次数本身不阻断（阻断会让现场为了打出一张纸去造假数据）。
    """
    a = await db.get(models.InventoryAsset, aid)
    if a is None:
        raise HTTPException(404, "实物不存在")
    db.add(models.AssetLabelReprint(
        asset_id=a.id, reprinted_by=user.id, note=payload.note,
    ))
    # 补打后仍是 printed —— 「确认贴标」只能靠现场扫码，不能靠打印次数
    if a.label_status == LABEL_PENDING:
        a.label_status = "printed"
    await db.commit()
    await db.refresh(a)
    cnt = await db.scalar(
        select(func.count()).select_from(models.AssetLabelReprint)
        .where(models.AssetLabelReprint.asset_id == a.id)
    )
    return schemas.AssetReprintRead(
        asset_id=int(a.id), asset_code=a.asset_code, label_status=a.label_status,
        reprint_count=int(cnt or 0), reprinted_at=_now(),
    )


@router.get("/assets", response_model=List[schemas.InventoryAssetRead], dependencies=[Depends(_READ)])
async def list_assets(
    response: Response,
    material_id: Optional[int] = Query(None),
    warehouse_id: Optional[int] = Query(None),
    customer_id: Optional[int] = Query(None, description="按客户过滤（退回场景：列该客户已交付的件）"),
    status: Optional[str] = Query(None),
    code: Optional[str] = Query(None, description="按实物编码精确查（扫码）"),
    q: Optional[str] = Query(None, description="模糊搜：实物码 / 厂商序列号（片段，不区分大小写）"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """个体台账查询（R-0291 P2）。

    - `code`：扫码查询单件（**精确**），用于出库/移交扫码与售后追溯；
    - `q`：手输片段（只记得后几位、或扫厂商序列号），实物码与厂商序列号都参与匹配；
    - 其余条件可组合；默认按 id 倒序（最新入库在前）。
    """
    conds = []
    if code:
        conds.append(models.InventoryAsset.asset_code == code.strip().upper())
    if q:
        # ilike 用 `%...%`：手输时记不全很常见（标签磨损、只抄后 6 位）。
        # 序列号也参与匹配 —— 现场扫的往往就是设备上的厂商条码，不是我们的标签。
        kw = "%" + q.strip() + "%"
        conds.append(or_(
            models.InventoryAsset.asset_code.ilike(kw),
            models.InventoryAsset.vendor_serial.ilike(kw),
        ))
    if material_id:
        conds.append(models.InventoryAsset.material_id == material_id)
    if warehouse_id:
        conds.append(models.InventoryAsset.warehouse_id == warehouse_id)
    if customer_id:
        # R-0309：客户退回时列「该客户已交付的件」。客户靠 asset.customer_id 记，
        #   不靠仓 —— 交付后资产仍在客户虚拟仓，两者口径可能不同步，以资产上的快照为准。
        conds.append(models.InventoryAsset.customer_id == customer_id)
    if status:
        conds.append(models.InventoryAsset.status == status)
    # F4-07：回 X-Total-Count 供实物码页分页（此前前端只能 limit=500 并把返回数当总数）
    total = int((await db.scalar(
        select(func.count()).select_from(models.InventoryAsset).where(*conds)
    )) or 0)
    response.headers["X-Total-Count"] = str(total)  # paginate-exempt：SQL 侧 limit/offset，helpers 只做内存切片
    stmt = (
        select(models.InventoryAsset, models.Material.name, models.Warehouse.name)
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .outerjoin(models.Warehouse, models.Warehouse.id == models.InventoryAsset.warehouse_id)
        .where(*conds)
        .order_by(models.InventoryAsset.id.desc()).limit(limit).offset(offset)
    )
    rows = (await db.execute(stmt)).all()
    out = []
    for a, mname, wname in rows:
        item = schemas.InventoryAssetRead.model_validate(a)
        item.material_name = mname
        item.warehouse_name = wname
        out.append(item)
    return out


@router.post("/assets/{aid}/confirm-delivery", response_model=schemas.InventoryAssetRead,
             dependencies=[Depends(_POST)])
async def confirm_asset_delivery(
    aid: int, payload: schemas.AssetConfirmIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """交付确认：现场装机 → 客户仓（R-0291 P3-B）。

    业务事实：设备发到项目现场装机，客户验收后才算签收。本动作把资产正式落进客户仓，
    并记录确认人与备注；佐证附件走通用 `/attachments`（owner_type='asset'）。

    权限用 `warehouse:post` 而非 `write`：它改变客户交付统计与资产归属，与过账同级
    （制单与确认分离）。
    """
    a = await db.get(models.InventoryAsset, aid, with_for_update=True)
    if a is None:
        raise HTTPException(404, "资产不存在")
    if a.status != ASSET_DELIVERED:
        raise HTTPException(400, f"资产状态为 {a.status}，只有「已交付」的资产能确认")
    if a.delivery_confirmed_at is not None:
        raise HTTPException(400, "该资产已确认过交付，不能重复确认")
    if a.warehouse_id is not None:
        raise HTTPException(400, "该资产已在仓内（可能已确认或走了移交），无需再次确认")
    if a.project_node_id is None:
        raise HTTPException(400, "该资产不是「现场装机」状态（没有项目节点），无需确认")
    if a.customer_id is None:
        raise HTTPException(400, "该资产没有客户归属，无法确定要转入哪个客户仓")

    cwh = await _customer_default_warehouse(db, int(a.customer_id))
    # B5-24 方案 C′：确认交付 = 一次「入库到客户仓」的统一入库动作
    # （资产归属 + 客户仓事件流水 + 确认信息，同一事务；不再只改资产字段的特例路径）。
    await stock_in(
        db, warehouse=cwh, location_id=None, material_id=int(a.material_id), qty=1,
        amount=a.unit_cost, unit_cost=a.unit_cost, biz_type="in_sale",
        doc_type="asset", doc_id=int(a.id), user_id=int(user.id), entry_origin="auto",
        remark=f"现场装机交付确认（资产 {a.asset_code} → 客户仓「{cwh.name}」）",
        assets=[a],
        asset_attrs={
            "status": ASSET_DELIVERED, "warehouse_id": int(cwh.id), "location_id": None,
            "delivery_confirmed_at": _now(), "delivery_confirmed_by": int(user.id),
            "delivery_note": payload.note,
        },
    )
    await db.commit()
    await db.refresh(a)
    return schemas.InventoryAssetRead.model_validate(a)


@router.get("/assets/ownership-options", response_model=List[schemas.AssetOwnershipParty],
            dependencies=[Depends(_READ)])
async def ownership_options(db: AsyncSession = Depends(get_db)):
    """可接收归属的供货合同（草稿/执行中）**最小候选**（合同号/客户），供实物码编辑弹窗用。

    ⚠️ 不回合同签订/执行金额：本端点只认 `warehouse:read`，金额属供货合同域，
    需 `supply:read` 走 `/supply-contracts/{id}` 查看（WP2 / H4）。
    """
    rows = (await db.execute(
        select(models.SupplyContract, models.Customer.name)
        .join(models.Customer, models.Customer.id == models.SupplyContract.customer_id)
        .where(models.SupplyContract.status.in_((CONTRACT_DRAFT, CONTRACT_ACTIVE)))
        .order_by(models.SupplyContract.contract_no.desc())
        .limit(300)
    )).all()
    return [schemas.AssetOwnershipParty(
        contract_id=int(c.id), contract_no=c.contract_no,
        customer_id=int(c.customer_id), customer_name=cname,
    ) for c, cname in rows]


@router.get("/assets/{aid}/ownership-preview", response_model=schemas.AssetOwnershipPreview,
            dependencies=[Depends(_READ)])
async def ownership_preview(aid: int, contract_id: Optional[int] = Query(None),
                            db: AsyncSession = Depends(get_db)):
    """调整前预览：改到哪份合同、成本怎么挪、清单是否可动、被什么挡住。"""
    a = await db.get(models.InventoryAsset, aid)
    if a is None:
        raise HTTPException(404, "资产不存在")
    return await asset_ownership.preview(db, a, contract_id)


@router.post("/assets/{aid}/ownership", response_model=schemas.InventoryAssetRead,
             dependencies=[Depends(_POST)])
async def change_ownership(aid: int, payload: schemas.AssetOwnershipChange,
                           db: AsyncSession = Depends(get_db),
                           user: models.User = Depends(get_current_user)):
    """调整实物码归属（只允许在库；同步 A −1 / B +1 清单数量并留痕）。"""
    a = (await db.execute(
        select(models.InventoryAsset).where(models.InventoryAsset.id == aid).with_for_update()
    )).scalar_one_or_none()
    if a is None:
        raise HTTPException(404, "资产不存在")
    await asset_ownership.apply(
        db, a, payload.contract_id, reason=payload.reason.strip(), user_id=int(user.id),
    )
    await db.commit()
    await db.refresh(a)
    item, _nm = await _asset_display_fields(db, a)
    return item


@router.get("/assets/{aid}", response_model=schemas.AssetDetailRead,
            dependencies=[Depends(_READ)])
async def get_asset_detail(aid: int, db: AsyncSession = Depends(get_db),
                           user: models.User = Depends(get_current_user)):
    """单条实物码的完整视图 —— 「以码为线索」查一台设备。

    这里刻意做成**一个**接口而不是让前端拼六个：一条码的信息来源分散
    （资产行 / 单据链接 / 成本史 / 补打史 / 父子件），分开取会出现
    「查的时候入库单还在、刷新时已作废」这类中间态不一致，也难保证一次看完。

    ⚠️ 路由顺序：`/assets`（固定）必须在前，本路由只匹配**两段**路径，
       与 `/assets/{aid}/reprint` 等三段路径互不吞。
    """
    a = await db.get(models.InventoryAsset, aid)
    if a is None:
        raise HTTPException(404, "资产不存在")

    # ---- 单据链接（带角色：产出/交付/耗用/退回）----
    link_rows = (await db.execute(
        select(models.WhDocAsset)
        .where(models.WhDocAsset.asset_id == aid)
        .order_by(models.WhDocAsset.id.desc())
    )).scalars().all()

    keys = {(l.doc_type, int(l.doc_id)) for l in link_rows}
    if a.inbound_doc_type and a.inbound_doc_id:
        keys.add((a.inbound_doc_type, int(a.inbound_doc_id)))
    if a.outbound_doc_type and a.outbound_doc_id:
        keys.add((a.outbound_doc_type, int(a.outbound_doc_id)))
    no_map = await _doc_no_map(db, keys)

    # ---- 资产行 + 展示名 + 合同号 ----
    item, nm = await _asset_display_fields(db, a)

    # ---- 父子件（组装关系）----
    parent = None
    if a.parent_asset_id:
        p = await db.get(models.InventoryAsset, int(a.parent_asset_id))
        if p is not None:
            parent = schemas.AssetPeerRef(
                id=p.id, asset_code=p.asset_code,
                material_code_snapshot=p.material_code_snapshot,
                material_name=await db.scalar(
                    select(models.Material.name).where(models.Material.id == p.material_id)),
                status=p.status,
            )
    child_rows = (await db.execute(
        select(models.InventoryAsset, models.Material.name)
        .outerjoin(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(models.InventoryAsset.parent_asset_id == aid)
        .order_by(models.InventoryAsset.id)
    )).all()

    costs = (await db.execute(
        select(models.AssetCostChange)
        .where(models.AssetCostChange.asset_id == aid)
        .order_by(models.AssetCostChange.id.desc())
    )).scalars().all()
    reprints = (await db.execute(
        select(models.AssetLabelReprint)
        .where(models.AssetLabelReprint.asset_id == aid)
        .order_by(models.AssetLabelReprint.id.desc())
    )).scalars().all()

    return schemas.AssetDetailRead(
        asset=item,
        location_name=nm["location"],
        customer_name=nm["customer"],
        project_node_name=nm["project_node"],
        delivery_confirmed_by_name=nm["confirmed_by"],
        supply_contract_no=nm["supply_no"],
        inbound_purchase_contract_no=nm["in_purchase_no"],
        allocated_supply_contract_no=nm["alloc_supply_no"],
        remark=a.remark,
        inbound=_doc_ref(a.inbound_doc_type, a.inbound_doc_id, no_map, at=a.inbound_at),
        outbound=_doc_ref(a.outbound_doc_type, a.outbound_doc_id, no_map, at=a.outbound_at),
        docs=[r for l in link_rows
              if (r := _doc_ref(l.doc_type, l.doc_id, no_map, role=l.role, at=l.created_at)) is not None],
        parent=parent,
        children=[schemas.AssetPeerRef(
            id=c.id, asset_code=c.asset_code,
            material_code_snapshot=c.material_code_snapshot,
            material_name=mname, status=c.status,
        ) for c, mname in child_rows],
        cost_changes=[schemas.AssetCostChangeRead.model_validate(c) for c in costs],
        reprints=[schemas.AssetReprintLogRead.model_validate(r) for r in reprints],
        # 调试历史：`None` = 无权限（含无节点读）；`{segments: []}` = 有权限但无记录。
        # ⚠️ 不在这里判 `warehouse:read` —— 端点级依赖已判过；这里只判调试域的口径。
        commissioning=await asset_commissioning_block(db, aid, user),
    )


async def _asset_display_fields(db: AsyncSession, a) -> tuple:
    """资产行的展示名与合同号。

    列表接口（`list_assets`）也是逐项补 `material_name` / `warehouse_name`，
    口径必须一致 —— 两处各补一套，迟早出现「列表有名字、详情是空」。
    """
    item = schemas.InventoryAssetRead.model_validate(a)
    item.material_name = await db.scalar(
        select(models.Material.name).where(models.Material.id == a.material_id))
    if a.warehouse_id:
        item.warehouse_name = await db.scalar(
            select(models.Warehouse.name).where(models.Warehouse.id == a.warehouse_id))
    nm = {
        "customer": await _scalar_name(db, models.Customer, a.customer_id),
        "location": await _scalar_name(db, models.WarehouseLocation, a.location_id),
        "project_node": await _scalar_name(db, models.ProjectNode, a.project_node_id),
        "confirmed_by": await _scalar_name(db, models.User, a.delivery_confirmed_by),
        "supply_no": await _contract_no(db, models.SupplyContract, a.contract_id),
        "in_purchase_no": await _contract_no(
            db, models.PurchaseContract, a.inbound_purchase_contract_id),
        "alloc_supply_no": await _contract_no(
            db, models.SupplyContract, a.allocated_supply_contract_id),
    }
    item.customer_name = nm["customer"]
    item.project_node_name = nm["project_node"]
    return item, nm


async def _scalar_name(db: AsyncSession, model, pk, *, field: str = "name") -> Optional[str]:
    """按主键取一个展示名；pk 为空返回 None。"""
    if not pk:
        return None
    return await db.scalar(select(getattr(model, field)).where(model.id == int(pk)))


async def _contract_no(db: AsyncSession, model, pk) -> Optional[str]:
    if not pk:
        return None
    return await db.scalar(select(model.contract_no).where(model.id == int(pk)))


