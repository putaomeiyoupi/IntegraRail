"""仓库 · 元数据与概览（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import inventory_ledger as ledger, models, schemas
from ..constants import CONTRACT_ACTIVE, CONTRACT_DRAFT, DOC_DRAFT, TRANSFER_SHIPPED
from ..database import get_db
from ..deps import get_current_user
from ..money import _d
from .warehouse import (
    _CONFIG, _DOC_STATUS_LABELS, _INBOUND_LABELS, _LIKE_ESCAPE, _MOVE_BIZ_LABELS,
    _OUTBOUND_LABELS, _READ, _STOCKTAKE_STATUS_LABELS, _TRANSFER_STATUS_LABELS,
    _WAREHOUSE_TYPE_LABELS, _owned_warehouse_ids, escape_like,
)

router = APIRouter()


# ============================== 元数据 / 概览 ==============================
@router.get("/meta", response_model=schemas.WarehouseMeta)
async def warehouse_meta(user: models.User = Depends(get_current_user)):
    """枚举字典（前端下拉与筛选标签的唯一来源）。

    ⚠️ 只要求**登录**、不要求 warehouse:read：它是纯静态字典（无业务数据），
    但**绝不能不鉴权** —— `test_route_auth_guard` 钉住「每个业务路由都要 auth」。
    """
    def _pairs(pairs):
        return [{"value": v, "label": lb} for v, lb in pairs]
    return {
        "warehouse_types": _pairs(_WAREHOUSE_TYPE_LABELS),
        "inbound_biz_types": _pairs(_INBOUND_LABELS),
        "outbound_biz_types": _pairs(_OUTBOUND_LABELS),
        # 库存流水筛选（R-0262）：按 MOVE_BIZ_TYPES 的声明顺序，标签缺失时回落原值
        "move_biz_types": [{"value": v, "label": _MOVE_BIZ_LABELS.get(v, v)} for v in models.MOVE_BIZ_TYPES],
        "doc_statuses": _pairs(_DOC_STATUS_LABELS),
        "transfer_statuses": _pairs(_TRANSFER_STATUS_LABELS),
        "stocktake_statuses": _pairs(_STOCKTAKE_STATUS_LABELS),
    }


@router.get("/options/materials", dependencies=[Depends(_READ)])
async def option_materials(
    q: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """入库选物料的候选（**不依赖 party:read**：仓库操作员通常没有往来单位查看权）。

    ⚠️ 这里**不排除**有 BOM 的成品：入库允许录成品（盘盈退回、样机入库），
    排除会让这类真实场景无法录入。出库侧的排除在 `stock_material_options`。
    """
    stmt = select(models.Material).where(models.Material.is_active.is_(True)).order_by(models.Material.code).limit(limit)
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.Material.code.ilike(kw, escape=_LIKE_ESCAPE), models.Material.name.ilike(kw, escape=_LIKE_ESCAPE),
                             models.Material.spec.ilike(kw, escape=_LIKE_ESCAPE)))
    rows = (await db.execute(stmt)).scalars().all()
    return [{"id": m.id, "code": m.code, "name": m.name, "spec": m.spec, "unit": m.unit} for m in rows]


@router.get("/options/managers", dependencies=[Depends(_CONFIG)])
async def option_managers(db: AsyncSession = Depends(get_db)):
    """仓库负责人候选（**不依赖 user:manage**：仓库配置员通常不是系统管理员）。"""
    rows = (await db.execute(
        select(models.User).where(models.User.is_active.is_(True)).order_by(models.User.username)
    )).scalars().all()
    return [{"id": u.id, "name": (u.full_name or u.username)} for u in rows]


@router.get("/options/customers", dependencies=[Depends(_READ)])
async def customer_options(q: Optional[str] = Query(None), db: AsyncSession = Depends(get_db)):
    """客户候选（仓库「所有者=客户」时用；只返回启用中的）。"""
    stmt = select(models.Customer).where(models.Customer.is_active.is_(True)).order_by(models.Customer.code)
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.Customer.code.ilike(kw, escape=_LIKE_ESCAPE), models.Customer.name.ilike(kw, escape=_LIKE_ESCAPE)))
    rows = (await db.execute(stmt)).scalars().all()
    return [{"id": c.id, "code": c.code, "name": c.name} for c in rows]


@router.get("/options/customer-contracts", dependencies=[Depends(_READ)])
async def customer_contract_options(customer_id: int, db: AsyncSession = Depends(get_db)):
    """该客户**执行中**（draft/active）的供货合同号 —— 给「销售出库 = 非合同销售」做防错提示。

    销售出库不挂合同（合同交付必须走「供货合同 → 移交」，否则供货移交量与计价会漏）。
    但仓管在仓库页看不到合同，选错客户就走完出库的情况很常见；这里只回单号，够前端
    弹一句「该客户有执行中合同 SC-xxx，合同货请走移交」，不返回金额/明细（最小暴露）。

    ⚠️ 权限用 `warehouse:read`：提示属于仓库作业的一部分，不要求 `supply:read`
       （仓管岗位通常没有合同域权限）。
    """
    rows = (await db.execute(
        select(models.SupplyContract.id, models.SupplyContract.contract_no)
        .where(
            models.SupplyContract.customer_id == int(customer_id),
            models.SupplyContract.status.in_((CONTRACT_DRAFT, CONTRACT_ACTIVE)),
        )
        .order_by(models.SupplyContract.contract_no.desc())
        .limit(50)
    )).all()
    return [{"id": int(i), "contract_no": no} for i, no in rows]


@router.get("/options/suppliers", dependencies=[Depends(_READ)])
async def option_suppliers(
    q: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.Supplier).where(models.Supplier.is_active.is_(True)).order_by(models.Supplier.code).limit(limit)
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.Supplier.code.ilike(kw, escape=_LIKE_ESCAPE), models.Supplier.name.ilike(kw, escape=_LIKE_ESCAPE)))
    rows = (await db.execute(stmt)).scalars().all()
    return [{"id": s.id, "code": s.code, "name": s.name} for s in rows]


@router.get("/overview", response_model=schemas.WarehouseOverview, dependencies=[Depends(_READ)])
async def warehouse_overview(db: AsyncSession = Depends(get_db)):
    """仓库概览（R-0327 口径说明）。

    ⚠️ `amount` 与 `qty` 是**自有仓余额汇总**，混合了两种记账口径：
    serial（个别计价）与 quantity（移动加权平均）。这个总数**只能用于了解体量**，
    不能与「Σ个体成本」或「销售额」比较。逐行口径见 `GET /warehouse/stock` 的
    `tracking_mode` 字段；完整口径表见 `docs/REPORT_BASIS.md`。

    本接口 = 数量物料余额汇总 + 一物一码资产台账派生（B5-24 方案 C′ 后 serial 不再写余额），
    两者**按物料口径互斥**（serial 只看资产、quantity 只看余额），不会重复相加。
    """
    owned = await _owned_warehouse_ids(db)
    # B5-24 方案 C′：一物一码不进数量余额 —— 概览 = 数量物料余额汇总 + 资产台账派生
    serial_sku, serial_qty, serial_amt, serial_low = await ledger.serial_overview(db, owned or [0])
    total_wh = await db.scalar(select(func.count()).select_from(models.Warehouse)) or 0
    active_wh = await db.scalar(
        select(func.count()).select_from(models.Warehouse).where(models.Warehouse.is_active.is_(True))
    ) or 0
    # 0108：**只统计自有仓**（客户仓/供应商仓的货不是我方库存）
    sku = await db.scalar(
        select(func.count()).select_from(models.StockBalance)
        .where(models.StockBalance.qty > 0, models.StockBalance.warehouse_id.in_(owned or [0]))
    ) or 0
    qty_sum = await db.scalar(
        select(func.coalesce(func.sum(models.StockBalance.qty), 0)).select_from(models.StockBalance)
        .where(models.StockBalance.warehouse_id.in_(owned or [0]))
    )
    amt_sum = await db.scalar(
        select(func.coalesce(func.sum(models.StockBalance.amount), 0)).select_from(models.StockBalance)
        .where(models.StockBalance.warehouse_id.in_(owned or [0]))
    )
    transit_qty = await db.scalar(
        select(func.coalesce(func.sum(models.WhTransferItem.qty), 0))
        .select_from(models.WhTransferItem)
        .join(models.WhTransferOrder, models.WhTransferOrder.id == models.WhTransferItem.order_id)
        .where(models.WhTransferOrder.status == TRANSFER_SHIPPED,
               models.WhTransferOrder.from_warehouse_id.in_(owned or [0]))
    )
    transit_amt = await db.scalar(
        select(func.coalesce(func.sum(models.WhTransferItem.amount), 0))
        .select_from(models.WhTransferItem)
        .join(models.WhTransferOrder, models.WhTransferOrder.id == models.WhTransferItem.order_id)
        .where(models.WhTransferOrder.status == TRANSFER_SHIPPED,
               models.WhTransferOrder.from_warehouse_id.in_(owned or [0]))
    )
    # 低库存：现有量 >0 且 ≤ 10 的 SKU 数（阈值固定 10，仅作概览提示；不引入预警表）
    low = await db.scalar(
        select(func.count()).select_from(models.StockBalance)
        .where(models.StockBalance.qty > 0, models.StockBalance.qty <= 10,
               models.StockBalance.warehouse_id.in_(owned or [0]))
    ) or 0
    # 待过账：自动生成后没人过账的单据。这是「提醒」的数据源 —— 自动生成只消灭漏记，
    # 不解决漏过账，必须让人在不进仓库页时也能看到这个数字。
    pending_in = await db.scalar(
        select(func.count()).select_from(models.WhInboundOrder)
        .where(models.WhInboundOrder.status == DOC_DRAFT)
    ) or 0
    pending_out = await db.scalar(
        select(func.count()).select_from(models.WhOutboundOrder)
        .where(models.WhOutboundOrder.status == DOC_DRAFT)
    ) or 0
    return {
        "warehouse_count": int(total_wh),
        "active_warehouse_count": int(active_wh),
        "sku_count": int(sku) + int(serial_sku),
        "total_qty": float(_d(qty_sum) + serial_qty),
        "total_amount": float(_d(amt_sum) + serial_amt),
        "transit_qty": float(_d(transit_qty)),
        "transit_amount": float(_d(transit_amt)),
        "low_stock_count": int(low) + int(serial_low),
        "pending_inbound": int(pending_in),
        "pending_outbound": int(pending_out),
    }


