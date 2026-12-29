"""供货 · 供货移交（R-0336 4B：从 supply.py 按域拆出）。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import asset_service, models, schemas, number_checks, stock_reservation
from ..doc_void import mark_voided, revert_accum
from ..permissions import has_permission
from ..contract_acl import make_contract_dep
from ..helpers import fill_warehouse_names, paginate, require_warehouse
from .. import warehouse_links as links
from .. import warehouse_service as wh_service
from .. import warehouse_movement as wh_movement
from ..number_checks import supply_transfer_guard
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）

from .sup_shipment import _VoidTransferResult

router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])


@router.post("/{cid}/transfers", response_model=schemas.TransferRecordRead, summary="移交记录")
async def create_transfer(
    cid: int,
    payload: schemas.TransferRecordCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # 行锁：锁定本合同下目标到货单行（FOR UPDATE），使同一到货单的并发移交串行化。
    # 移交是「先读 SUM(transfer_records) 校验剩余可移交量 → 再 UPDATE 累加」，不加锁时两个
    # 并发移交会读到同一份累计量，双双通过 supply_transfer_guard，最终 transferred_qty 超过到货量。
    ship = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == payload.shipment_id,
            models.SupplyShipment.contract_id == cid,
        ).with_for_update()
    )).scalar_one_or_none()
    if not ship:
        raise HTTPException(status_code=400, detail="关联到的货单不存在或不属于本合同")
    if ship.voided_at is not None:  # B4-06：作废到货单不可再移交
        raise HTTPException(status_code=400, detail="该到货单已作废，不可移交")
    # v4 §3.2B：采购供货必须挂到货行；库存销售无到货，挂下单行
    if ship.kind != "arrive" and (ship.fulfillment or "purchase") != "stock":
        raise HTTPException(
            status_code=400,
            detail="移交记录只能关联到货单；库存销售（fulfillment=stock）可关联下单行",
        )
    # ⚠️ 数量必须大于 0：schema 仅 ge=0，qty=0 可穿透 guard（0 > 剩余可移交量 恒假 → 放行）落库，
    #    污染列表与打印。与 create_shipment 同口径前置拦截。
    if float(payload.qty) <= 1e-9:
        raise HTTPException(status_code=400, detail="移交数量必须大于 0")
    # 移交数量不得超过该到货单的剩余可移交量
    await supply_transfer_guard(db, payload.shipment_id, payload.qty)
    # 移交单号：系统按序号表顺序自动分配（TR- 前缀），保证并发下不重复
    transfer_no = await allocate_no(db, "TR", contract_no=contract.contract_no)
    data = payload.model_dump()
    data["contract_id"] = cid
    data["transfer_no"] = transfer_no
    data["created_by"] = current_user.id
    # 唯一性兜底（极端并发下）
    if await db.scalar(select(models.TransferRecord).where(models.TransferRecord.transfer_no == transfer_no)):
        raise HTTPException(status_code=400, detail="移交单号已存在，请重试")
    # ---------- v4 §3.3：源仓必填，目的仓只能是客户仓 ----------
    # 地址簿已退出业务链；调到自有仓请走仓库管理模块的调拨。
    # 2026-11-28 自愈：客户还没有仓时补建虚拟仓（与下单同一入口，
    # 否则采购供货"先入我方仓、后移交"的链路会在最后一步无解）。
    to_id = payload.to_warehouse_id
    if not to_id:
        cust_wh = await wh_service.ensure_party_warehouse(
            db, owner_type="customer", owner_id=int(contract.customer_id)
        )
        if cust_wh is None:
            raise HTTPException(400, "该客户没有可用仓：请到客户档案重新保存一次以生成虚拟仓")
        to_id = int(cust_wh.id)
        data["to_warehouse_id"] = to_id
    fw = await require_warehouse(db, payload.from_warehouse_id, field="源仓")
    tw = await require_warehouse(db, to_id, field="目的仓")
    if fw.owner_type != models.OWNER_SELF:
        raise HTTPException(status_code=400, detail="移交源仓必须是我方仓")
    if tw.owner_type != "customer":
        raise HTTPException(
            status_code=400,
            detail="移交只允许我方仓 → 客户仓；调到自有仓请走仓库管理模块的调拨",
        )
    if tw.id == fw.id:
        raise HTTPException(status_code=400, detail="调出仓与调入仓不能相同")
    if tw.owner_customer_id != contract.customer_id:
        raise HTTPException(status_code=400, detail="目的仓不属于该合同的客户")
    if (ship.fulfillment or "purchase") == "stock":
        if ship.from_warehouse_id or ship.kind == "order":
            # 走查 M-12：库存销售下单可分配多个我方源仓 —— 允许的源仓集合 = 分仓明细 ∪ from_warehouse_id
            from .. import supply_order_sources as _order_sources
            _allowed = await _order_sources.allowed_stock_source_ids(db, ship)
            if _allowed and int(payload.from_warehouse_id) not in _allowed:
                raise HTTPException(status_code=400, detail="库存销售移交的源仓必须等于下单的我方仓")
        if ship.to_warehouse_id and int(to_id) != int(ship.to_warehouse_id):
            raise HTTPException(status_code=400, detail="库存销售移交的目的仓必须等于下单的客户仓")
    t = models.TransferRecord(**data)
    db.add(t)
    # 同步更新明细的已移交数量（按本次移交数量计入，数据库内原子累加）；锁定该明细行避免
    # 与其它移交/发货操作交叉改写同一供货明细的累计量。
    item = (await db.execute(
        select(models.SupplyItem).where(models.SupplyItem.id == ship.item_id).with_for_update()
    )).scalar_one_or_none()
    # 0097（R-0232 复查 C2）：软删行 = 不存在，不得再累加移交量。
    # 当前 schema 下不可达（有移交即有 transferred_qty ⇒ 不允许软删），此处为纵深防御。
    if item and item.deleted_at is not None:
        raise HTTPException(status_code=400, detail="明细已删除，不能移交")
    if item:
        await db.execute(
            text("UPDATE supply_items SET transferred_qty = round(CAST(transferred_qty + :q AS NUMERIC), 4) WHERE id = :iid"),
            {"q": payload.qty, "iid": item.id},
        )
    await db.flush()  # 取 t.id
    # v7 P3：数量物料移交消耗该供货明细的 active 预留（一物一码由码绑定承担预留）
    if item is not None:
        mat = await db.get(models.Material, int(item.material_id))
        if mat is not None and (mat.tracking_mode or "quantity") != "serial":
            await stock_reservation.consume_for_transfer(
                db, t, supply_item_id=int(item.id), material_id=int(item.material_id),
                warehouse_id=int(payload.from_warehouse_id), qty=payload.qty,
            )
    # 0108：移交与草稿仓库单据**同一事务**；目标决定生成出库单（客户地址）还是调拨单（我方仓）。
    # 与到货同理：自动化只消灭「漏记」，过账/发出仍由人核对后执行。
    await wh_service.create_movement_from_transfer(db, t, current_user.id)
    await db.commit()
    await db.refresh(t)
    ret = schemas.TransferRecordRead.model_validate(t)
    await links.fill_live_docs(db, [ret], links.SOURCE_TRANSFER_RECORD)
    return ret


@router.post("/{cid}/transfers/{tid}/void", response_model=_VoidTransferResult,
             summary="作废移交记录（回退 transferred_qty；默认不冲销库存）")
async def void_transfer(
    cid: int,
    tid: int,
    payload: schemas.VoidRequest,
    reverse_stock: bool = Query(False, description="显式为 true 且具备 warehouse:post 时才冲销已过账库存并生成反向流水"),
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    """**作废**一条移交记录（R-0239）。

    移交是本项目**唯一没有删除端点**的单据类型（`transfer_records` 只有 POST）⇒
    作废是它唯一的撤销通道 —— 这块对业务最直接：以前移交录错了只能改库。

    **没有下游守卫**：`transfer_records` 不被任何表引用（采购签收 `purchase_signoffs`
    挂的是 `purchase_arrivals.arrival_id`，不是移交记录）⇒ 只需回退 `transferred_qty` 并置位。
    幂等：已作废直接返回，不再回退。
    """
    # H2：默认只作废业务单据、不动库存；仅显式请求且持有 warehouse:post 才冲销。
    want_reverse = bool(reverse_stock)
    can_post = has_permission(current_user, "warehouse:post")
    stock_reversed = False
    stock_reverse_note = ""
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    tr = await db.scalar(
        select(models.TransferRecord).where(
            models.TransferRecord.id == tid, models.TransferRecord.contract_id == cid
        ).with_for_update()
    )
    if not tr:
        raise HTTPException(status_code=404, detail="记录不存在")
    if tr.voided_at is not None:
        return _VoidTransferResult(
            **schemas.TransferRecordRead.model_validate(tr).model_dump(),
            stock_reversed=False, stock_note="单据此前已作废，本次未改动库存与流水",
        )
    # 0108：草稿出库/调拨单随移交一起作废（无库存影响）；已过账（在途）的必须先人工冲销
    await links.void_draft_live_doc(db, links.SOURCE_TRANSFER_RECORD, tid, reason=payload.reason)
    await links.assert_no_live_doc(db, links.SOURCE_TRANSFER_RECORD, tid)
    # H2：冲销移交移动单默认不执行；仅显式请求且持有 warehouse:post 才回滚
    # 已过账库存并写反向流水，否则只作废业务单据（库存与流水保持不变）。
    if want_reverse and can_post:
        rev = await wh_movement.void_movement_of_source(
            db, links.SOURCE_TRANSFER_RECORD, tid, current_user.id, payload.reason
        )
        stock_reversed = rev is not None
        if not stock_reversed:
            stock_reverse_note = (
                "该单据没有可冲销的已过账移动单（尚未生成或已作废），"
                "库存与流水保持不变"
            )
        else:
            # 2026-12-13：库存回滚了，码台账也必须回滚（否则码已 delivered、库存却回来了）。
            await asset_service.revert_assets_on_transfer_void(db, tr)
            # v7 P3：库存回来了，数量预留恢复为 active（未冲销则保持 consumed）。
            await stock_reservation.restore_for_transfer(db, int(tr.id))

    # 回退对象 = 关联到货单所属明细（create_transfer 累加的正是 ship.item_id）
    ship = await db.get(models.SupplyShipment, tr.shipment_id) if tr.shipment_id else None
    if ship is None:
        raise HTTPException(
            status_code=400,
            detail="移交记录关联的到货单不存在，无法确认回退对象，请先核对供货侧数据",
        )
    await revert_accum(
        db, table="supply_items", column="transferred_qty",
        item_id=ship.item_id, delta=tr.qty, label="作废移交",
    )
    await mark_voided(db, tr, tr.transfer_no,
                      reason=payload.reason, actor_id=current_user.id)
    await db.commit()
    await db.refresh(tr)
    ret = schemas.TransferRecordRead.model_validate(tr)
    stock_note = (
        "已按请求冲销库存并生成反向流水（warehouse:post 校验通过）"
        if stock_reversed else
        (stock_reverse_note if stock_reverse_note else
         ("请求冲销库存但缺少 warehouse:post 权限，业务单据已作废，库存与流水保持不变"
          if want_reverse and not can_post else
          "业务单据已作废，库存与流水保持不变（默认不自动冲销；如需冲销请显式传"
          " reverse_stock=true 并具备 warehouse:post）"))
    )
    return _VoidTransferResult(
        **ret.model_dump(), stock_reversed=stock_reversed, stock_note=stock_note,
    )


@router.get("/{cid}/transfers", response_model=List[schemas.TransferRecordRead],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_transfers(cid: int,
                         response: Response,
                         limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                         offset: int = Query(0, ge=0, description="偏移量"),
                         db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数；切片在富化前完成。"""
    transfers = await paginate(
        db,
        select(models.TransferRecord).where(models.TransferRecord.contract_id == cid)
        .order_by(models.TransferRecord.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    # 关联到的货单 → 取 item_id
    ship_ids = [t.shipment_id for t in transfers if t.shipment_id]
    ships = (
        {s.id: s for s in (await db.execute(
            select(models.SupplyShipment).where(models.SupplyShipment.id.in_(ship_ids))
        )).scalars().all()}
        if ship_ids else {}
    )
    # 关联到货单所属物资 → 物资编码（material_code 由 Material.code 派生，下单/到货 ORM 无此列）
    item_ids = {s.item_id for s in ships.values() if s.item_id}
    items = (
        {i.id: i for i in (await db.execute(
            select(models.SupplyItem).where(models.SupplyItem.id.in_(item_ids))
        )).scalars().all()}
        if item_ids else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    # 操作账号（username）
    creator_ids = {t.created_by for t in transfers if t.created_by is not None}
    creators = (
        {u.id: u.username for u in (await db.execute(
            select(models.User.id, models.User.username).where(models.User.id.in_(creator_ids))
        )).all()}
        if creator_ids else {}
    )
    out = []
    for t in transfers:
        d = schemas.TransferRecordRead.model_validate(t).model_dump()
        s = ships.get(t.shipment_id)
        d["item_id"] = s.item_id if s else None
        if s:
            it = items.get(s.item_id)
            d["material_code"] = mats[it.material_id].code if it and it.material_id in mats else None
        else:
            d["material_code"] = None
        d["creator"] = creators.get(t.created_by)
        out.append(d)
    # 0108：源仓/目标仓名（目标一律是客户仓，读仓名）
    class _Row:
        __slots__ = ("from_warehouse_id", "warehouse_id", "from_warehouse_name", "to_warehouse_name")
        def __init__(self, f, tw):
            self.from_warehouse_id, self.warehouse_id = f, tw
            self.from_warehouse_name = self.to_warehouse_name = None
    rows = [_Row(d.get("from_warehouse_id"), d.get("to_warehouse_id")) for d in out]
    await fill_warehouse_names(db, rows, fields=(
        ("from_warehouse_id", "from_warehouse_name"), ("warehouse_id", "to_warehouse_name"),
    ))
    for d, r in zip(out, rows):
        d["from_warehouse_name"] = r.from_warehouse_name
        d["to_warehouse_name"] = r.to_warehouse_name
    # 0108：移交保存时自动生成的仓库单据（out 是 dict，故直接按映射赋值而不是 setattr）
    docs = await links.live_doc_map(db, links.SOURCE_TRANSFER_RECORD, (t.id for t in transfers))
    for d in out:
        hit = docs.get(int(d["id"])) if d.get("id") else None
        d["wh_doc_id"] = hit[0] if hit else None
        d["wh_doc_no"] = hit[1] if hit else None
        d["wh_doc_status"] = hit[2] if hit else None
    return out


@router.get("/{cid}/arrivals-for-transfer", response_model=List[schemas.ArrivalForTransfer],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_arrivals_for_transfer(cid: int,
                                     response: Response,
                                     limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                                     offset: int = Query(0, ge=0, description="偏移量"),
                                     db: AsyncSession = Depends(get_db)):
    """可供新建移交记录选择的到货单：返回每个到货单的到货数量、已移交数量与剩余可移交量。
    前端据此仅展示「剩余可移交 > 0」（即已移交数量 < 到货数量）的到货单。

    S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数（切片在已移交聚合前完成）。
    """
    ships = await paginate(
        db,
        select(models.SupplyShipment).where(
            models.SupplyShipment.contract_id == cid,
            models.SupplyShipment.voided_at.is_(None),  # B4-07：作废到货/下单不进候选
            or_(
                models.SupplyShipment.kind == "arrive",
                and_(models.SupplyShipment.kind == "order",
                     models.SupplyShipment.fulfillment == "stock"),
            ),
        ),
        response=response, limit=limit, offset=offset,
    )
    if not ships:
        return []
    # v4 §3.3：只列「目的仓 = 我方仓」的到货（直供没有移交）
    parent_ids = {int(s.parent_shipment_id) for s in ships if s.parent_shipment_id}
    parents = {
        int(p.id): p for p in (await db.execute(
            select(models.SupplyShipment).where(models.SupplyShipment.id.in_(parent_ids))
        )).scalars().all()
    } if parent_ids else {}
    def _dest_wh(s) -> int:
        """到货的目的仓：直供用自己的 to_warehouse_id，联动到货继承父下单行的。

        ⚠️ R-0320：原来是 `parents.get(...).to_warehouse_id` —— 字典 get 返回
        `SupplyShipment | None`，父单被删时会 AttributeError（这段逻辑还重复了两遍）。
        """
        if s.to_warehouse_id:
            return int(s.to_warehouse_id)
        pid = int(s.parent_shipment_id) if s.parent_shipment_id else 0
        p = parents.get(pid)
        return int(p.to_warehouse_id or 0) if p is not None else 0

    dest_ids = {_dest_wh(s) for s in ships}
    whs = {
        int(w.id): w for w in (await db.execute(
            select(models.Warehouse).where(models.Warehouse.id.in_(dest_ids))
        )).scalars().all()
    } if dest_ids else {}
    ships = [s for s in ships if s.kind == "order" or (
        _dest_wh(s) in whs and whs[_dest_wh(s)].owner_type == models.OWNER_SELF)]
    if not ships:
        return []
    # 关联该合同的移交记录，按到货单聚合已移交数量
    rows = (
        await db.execute(
            text(
                "SELECT shipment_id, COALESCE(SUM(qty),0) FROM transfer_records "
                "WHERE contract_id = :cid AND voided_at IS NULL GROUP BY shipment_id"  # B4-07
            ),
            {"cid": cid},
        )
    ).all()
    sums = {r[0]: float(r[1]) for r in rows}
    item_ids = {s.item_id for s in ships}
    items = (
        {i.id: i for i in (await db.execute(
            select(models.SupplyItem).where(models.SupplyItem.id.in_(item_ids))
        )).scalars().all()}
        if ships else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    out = []
    for s in ships:
        transferred = sums.get(s.id, 0.0)
        remaining = round(float(s.qty) - transferred, 4)
        it = items.get(s.item_id)
        code = mats[it.material_id].code if it and it.material_id in mats else None
        _dest = _dest_wh(s)
        out.append(schemas.ArrivalForTransfer(
            id=s.id, shipment_no=s.shipment_no, qty=float(s.qty),
            transferred_qty=transferred, remaining=remaining, material_code=code,
            serial_numbers=s.serial_numbers,
            to_warehouse_id=_dest or None,
            to_warehouse_name=whs[_dest].name if _dest in whs else None,
        ))
    return out


