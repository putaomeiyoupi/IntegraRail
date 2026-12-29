"""仓库 · 客户/供应商统计（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import inventory_ledger as ledger, models, schemas
from ..constants import ASSET_DELIVERED, ASSET_SCRAPPED, ASSET_STATUSES
from ..database import get_db
from ..money import _d
from .warehouse import (
    _READ, _ZERO, _material_map,
)

router = APIRouter()


async def _customer_on_hand(db: AsyncSession, wh_ids: list[int]):
    """客户处现存：数量物料读客户仓余额 + 一物一码读资产台账（在仓状态，按仓×物料）。"""
    on_hand: dict[int, list[Decimal]] = {}
    by_wh: dict[int, list] = {wid: [0, _ZERO, _ZERO] for wid in wh_ids}
    if not wh_ids:
        return on_hand, by_wh

    def _acc(wid: int, mid: int, q: Decimal, a: Decimal) -> None:
        slot = on_hand.setdefault(mid, [_ZERO, _ZERO])
        slot[0] += q; slot[1] += a
        row = by_wh.setdefault(wid, [0, _ZERO, _ZERO])
        row[0] += 1; row[1] += q; row[2] += a

    rows = (await db.execute(text(
        "SELECT b.warehouse_id, b.material_id, SUM(b.qty) AS q, SUM(b.amount) AS a "
        "  FROM stock_balances b "
        "  JOIN materials m ON m.id = b.material_id "
        " WHERE b.warehouse_id = ANY(:ids) AND b.qty <> 0 "
        "   AND COALESCE(m.tracking_mode, 'quantity') <> 'serial' "
        " GROUP BY b.warehouse_id, b.material_id"
    ), {"ids": wh_ids})).all()
    for r in rows:
        _acc(int(r.warehouse_id), int(r.material_id), _d(r.q), _d(r.a))
    for wid, mid, q, a in await ledger.serial_warehouse_map(db, wh_ids):
        _acc(wid, mid, q, a)
    return on_hand, by_wh


async def _customer_delivered(db: AsyncSession, wh_ids: list[int], customer_id: int):
    """客户累计交付：数量物料读客户仓流水（净额）+ 一物一码读已交付且归属该客户的资产。"""
    delivered: dict[int, list[Decimal]] = {}
    if wh_ids:
        rows = (await db.execute(text(
            "SELECT v.material_id, SUM(v.qty_delta) AS q, SUM(v.amount_delta) AS a "
            "  FROM stock_moves v "
            "  JOIN materials m ON m.id = v.material_id "
            " WHERE v.warehouse_id = ANY(:ids) "
            "   AND COALESCE(m.tracking_mode, 'quantity') <> 'serial' "
            "   AND v.biz_type NOT IN ('out_sale','out_project','out_scrap','out_other','transfer_out') "
            " GROUP BY v.material_id"
        ), {"ids": wh_ids})).all()
        for r in rows:
            delivered[int(r.material_id)] = [_d(r.q), _d(r.a)]
    for mid, (q, a) in (await ledger.serial_asset_map(
        db, statuses=(ASSET_DELIVERED,), customer_id=customer_id
    )).items():
        acc = delivered.setdefault(mid, [_ZERO, _ZERO])
        acc[0] += q; acc[1] += a
    return delivered


# ============================== 客户交付统计 ==============================
@router.get("/customer-summary", response_model=schemas.CustomerSummary,
            dependencies=[Depends(_READ)])
async def customer_summary(customer_id: int = Query(..., description="客户 id"),
                           db: AsyncSession = Depends(get_db)):
    """客户处「现存多少 + 累计交付多少」（P3）。

    口径
    ----
    - **现存**：该客户名下所有客户仓的余额合计（quantity）+ 客户仓内 serial 资产件数（B5-24）；
    - **累计交付**：quantity = 客户仓入库流水净额；serial = 状态已交付且归属该客户的资产；
      作废单据不计入。
    """
    customer = await db.get(models.Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "客户不存在")

    whs = (await db.execute(
        select(models.Warehouse)
        .where(models.Warehouse.owner_customer_id == customer_id)
        .order_by(models.Warehouse.is_default.desc(), models.Warehouse.id)
    )).scalars().all()
    wh_ids = [int(w.id) for w in whs]

    on_hand, by_wh = await _customer_on_hand(db, wh_ids)
    delivered = await _customer_delivered(db, wh_ids, customer_id)

    mats = await _material_map(db, set(on_hand) | set(delivered))
    rows_out: list[schemas.CustomerSummaryRow] = []
    for mid in sorted(set(on_hand) | set(delivered)):
        m = mats.get(mid)
        oh = on_hand.get(mid, [_ZERO, _ZERO])
        dl = delivered.get(mid, [_ZERO, _ZERO])
        rows_out.append(schemas.CustomerSummaryRow(
            material_id=mid,
            material_code=m.code if m else None,
            material_name=m.name if m else None,
            unit=m.unit if m else None,
            on_hand_qty=float(oh[0]), on_hand_amount=float(oh[1]),
            delivered_qty=float(dl[0]), delivered_amount=float(dl[1]),
        ))

    wh_rows = [
        schemas.CustomerWarehouseRow(
            warehouse_id=int(w.id), warehouse_name=w.name, is_default=bool(w.is_default),
            sku_count=int(by_wh[int(w.id)][0]),
            on_hand_qty=float(by_wh[int(w.id)][1]),
            on_hand_amount=float(by_wh[int(w.id)][2]),
        )
        for w in whs
    ]
    return schemas.CustomerSummary(
        customer_id=customer_id, customer_name=customer.name,
        warehouses=wh_rows,
        on_hand_qty=float(sum((v[0] for v in on_hand.values()), _ZERO)),
        on_hand_amount=float(sum((v[1] for v in on_hand.values()), _ZERO)),
        delivered_qty=float(sum((v[0] for v in delivered.values()), _ZERO)),
        delivered_amount=float(sum((v[1] for v in delivered.values()), _ZERO)),
        rows=rows_out,
    )


# ============================== 供应商采购量统计 ==============================
@router.get("/supplier-summary", response_model=schemas.SupplierSummary,
            dependencies=[Depends(_READ)])
async def supplier_summary(supplier_id: int = Query(..., description="供应商 id"),
                           db: AsyncSession = Depends(get_db)):
    """供应商采购量 = 该供应商所有仓**负余额的绝对值**（v4 §2.4 / §6.2）。

    供应商仓是采购发出量台账：从 0 开始，采购一次减一次，余额为负；
    UI 取绝对值显示「采购量」。负数只可能来自采购出库，故无需再筛 biz_type。
    """
    supplier = await db.get(models.Supplier, supplier_id)
    if supplier is None:
        raise HTTPException(404, "供应商不存在")

    whs = (await db.execute(
        select(models.Warehouse)
        .where(models.Warehouse.owner_supplier_id == supplier_id)
        .order_by(models.Warehouse.is_default.desc(), models.Warehouse.id)
    )).scalars().all()
    wh_ids = [int(w.id) for w in whs]

    by_wh: dict[int, list] = {int(w.id): [0, _ZERO, _ZERO] for w in whs}
    by_mat: dict[int, list[Decimal]] = {}
    if wh_ids:
        rows = (await db.execute(text(
            "SELECT warehouse_id, material_id, SUM(qty) AS q, SUM(amount) AS a "
            "  FROM stock_balances WHERE warehouse_id = ANY(:ids) AND qty < 0 "
            " GROUP BY warehouse_id, material_id"
        ), {"ids": wh_ids})).all()
        for r in rows:
            q, a = -_d(r.q), -_d(r.a)   # 负余额 → 采购量取绝对值
            slot = by_wh.setdefault(int(r.warehouse_id), [0, _ZERO, _ZERO])
            slot[0] += 1
            slot[1] += q
            slot[2] += a
            acc = by_mat.setdefault(int(r.material_id), [_ZERO, _ZERO])
            acc[0] += q
            acc[1] += a

    # 一物一码采购量：不进供应商仓数量余额（B5-24）→ 按入库采购合同所属供应商从资产台账派生
    # （作废到货的资产已置 scrapped，不计入；其余状态都算「买过」）
    serial_statuses = tuple(st for st in ASSET_STATUSES if st != ASSET_SCRAPPED)
    for mid, (q, a) in (await ledger.serial_asset_map(
        db, statuses=serial_statuses, supplier_id=supplier_id
    )).items():
        acc = by_mat.setdefault(mid, [_ZERO, _ZERO])
        acc[0] += q; acc[1] += a
        if whs:
            home = next((w for w in whs if w.is_default), whs[0])
            slot = by_wh.setdefault(int(home.id), [0, _ZERO, _ZERO])
            slot[0] += 1; slot[1] += q; slot[2] += a

    mats = await _material_map(db, set(by_mat))
    rows_out = []
    for mid in sorted(by_mat):
        m = mats.get(mid)
        q, a = by_mat[mid]
        rows_out.append(schemas.SupplierSummaryRow(
            material_id=mid,
            material_code=m.code if m else None,
            material_name=m.name if m else None,
            unit=m.unit if m else None,
            purchase_qty=float(q), purchase_amount=float(a),
        ))
    wh_rows = [
        schemas.SupplierWarehouseRow(
            warehouse_id=int(w.id), warehouse_name=w.name,
            is_default=bool(w.is_default), is_virtual=bool(w.is_virtual),
            sku_count=int(by_wh[int(w.id)][0]),
            purchase_qty=float(by_wh[int(w.id)][1]),
            purchase_amount=float(by_wh[int(w.id)][2]),
        )
        for w in whs
    ]
    return schemas.SupplierSummary(
        supplier_id=supplier_id, supplier_name=supplier.name,
        warehouses=wh_rows,
        purchase_qty=float(sum((v[0] for v in by_mat.values()), _ZERO)),
        purchase_amount=float(sum((v[1] for v in by_mat.values()), _ZERO)),
        rows=rows_out,
    )

# ---- R-0336 4B：按域拆出的子路由 ----
# 延迟导入（放在文件末尾）：子模块反向引用本模块的常量/辅助函数，
# 必须等本模块执行完定义再导入，否则循环 import 拿不到符号。
from . import wh_overview  # noqa: E402
router.include_router(wh_overview.router)
from . import wh_master  # noqa: E402
router.include_router(wh_master.router)
from . import wh_stock  # noqa: E402
router.include_router(wh_stock.router)
from . import wh_pending  # noqa: E402  —— 数量物料待检量台账/检验放行（2026-12-28 M-15）
router.include_router(wh_pending.router)

from . import wh_inbound  # noqa: E402
router.include_router(wh_inbound.router)
from . import wh_outbound  # noqa: E402
router.include_router(wh_outbound.router)
from . import wh_transfer  # noqa: E402
router.include_router(wh_transfer.router)
from .wh_transfer import _transfer_read  # noqa: E402 —— 退回单端点（留父模块）复用
from . import wh_stocktake  # noqa: E402
router.include_router(wh_stocktake.router)
