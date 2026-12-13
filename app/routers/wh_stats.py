"""仓库 · 客户/供应商统计（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..money import _d
from .warehouse import (
    _READ, _ZERO, _material_map,
)

router = APIRouter()


# ============================== 客户交付统计 ==============================
@router.get("/customer-summary", response_model=schemas.CustomerSummary,
            dependencies=[Depends(_READ)])
async def customer_summary(customer_id: int = Query(..., description="客户 id"),
                           db: AsyncSession = Depends(get_db)):
    """客户处「现存多少 + 累计交付多少」（P3）。

    口径
    ----
    - **现存**：该客户名下所有客户仓的余额合计（非自有仓 ⇒ 不计入我方库存）；
    - **累计交付**：从客户仓出库的 + 自有仓直发该客户的（`to_customer_id`），**只算已过账**；
      作废单据不计入（`status = 'posted'` 已排除 draft / void）。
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

    # ① 现存（余额按物料汇总 + 按仓汇总）
    on_hand: dict[int, list[Decimal]] = {}
    by_wh: dict[int, list] = {int(w.id): [0, _ZERO, _ZERO] for w in whs}
    if wh_ids:
        rows = (await db.execute(text(
            "SELECT warehouse_id, material_id, SUM(qty) AS q, SUM(amount) AS a "
            "FROM stock_balances WHERE warehouse_id = ANY(:ids) AND qty <> 0 "
            "GROUP BY warehouse_id, material_id"
        ), {"ids": wh_ids})).all()
        for r in rows:
            mid = int(r.material_id)
            q, a = _d(r.q), _d(r.a)
            acc = on_hand.setdefault(mid, [_ZERO, _ZERO])
            acc[0] += q; acc[1] += a
            slot = by_wh.setdefault(int(r.warehouse_id), [0, _ZERO, _ZERO])
            slot[0] += 1; slot[1] += q; slot[2] += a

    # ② 累计交付（v4：客户仓的入库 = 直供入库 + 移交入库；作废移动的冲销行会抵消）
    #    - 客户仓上的所有流水，排除「从客户仓再发出」的类别（那些不改变累计交付）
    delivered: dict[int, list[Decimal]] = {}
    if wh_ids:
        rows = (await db.execute(text(
            "SELECT material_id, SUM(qty_delta) AS q, SUM(amount_delta) AS a "
            "  FROM stock_moves "
            " WHERE warehouse_id = ANY(:ids) "
            "   AND biz_type NOT IN ('out_sale','out_project','out_scrap','out_other','transfer_out') "
            " GROUP BY material_id"
        ), {"ids": wh_ids})).all()
        for r in rows:
            delivered[int(r.material_id)] = [_d(r.q), _d(r.a)]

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

from . import wh_inbound  # noqa: E402
router.include_router(wh_inbound.router)
from . import wh_outbound  # noqa: E402
router.include_router(wh_outbound.router)
from . import wh_transfer  # noqa: E402
router.include_router(wh_transfer.router)
from .wh_transfer import _transfer_read  # noqa: E402 —— 退回单端点（留父模块）复用
from . import wh_stocktake  # noqa: E402
router.include_router(wh_stocktake.router)
