"""仓库 · 采购退货与客户退回（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations


from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from .wh_transfer import _transfer_read
from ..constants import (
    ASSET_DELIVERED, ASSET_IN_STOCK, ASSET_PENDING_INSPECTION,
    DOC_ASSET_DELIVER, TRANSFER_DRAFT, TRANSFER_POSTED,
)
from ..numbering_alloc import allocate_no
from ..inventory_actions import (
    lock_balances_sorted as _lock_balances_sorted, pending_in, stock_in, stock_out,
)
from ..deps import get_current_user
from .warehouse import (
    _customer_default_warehouse, _d, _supplier_default_warehouse,
    _WRITE, _POST, _ZERO, _assert_materials, _assert_self_warehouse,
    _ensure_balance_rows, _get_warehouse, _lock_balance, _now,
    _q2, _q4,
)

router = APIRouter()



async def _check_purchase_return_totals(db, sw, mats, items) -> None:
    """采购退货：按物料汇总本次总量后与供应商仓净采购量比对（B5-26，重复行不得绕过）。"""
    need_by_mat: dict = {}
    for row in items:
        mat = mats[int(row.material_id)]
        if getattr(mat, "tracking_mode", "quantity") == "serial":
            raise HTTPException(
                400,
                f"「{mat.name}」是一物一码物料，退供应商会让我方失去处分权，"
                "暂不支持（需新增 returned_to_supplier 状态）。请先走报废/拆解流程。",
            )
        qty = _q4(row.qty)
        if not (qty > 0):
            raise HTTPException(400, "退货数量必须大于 0")
        mid = int(row.material_id)
        need_by_mat[mid] = need_by_mat.get(mid, _ZERO) + qty
    for mid, total_qty in need_by_mat.items():
        mat = mats[mid]
        sbal = await _lock_balance(db, sw.id, mid, None)
        net_purchase = abs(_d(sbal.qty))     # 供应商仓余额为负，绝对值即净采购量
        if total_qty > net_purchase + _ZERO:
            raise HTTPException(
                400,
                f"「{mat.name}」退货合计 {total_qty} 超过净采购量 {net_purchase}（到货 − 已退），"
                "不能退超过买过的量",
            )


@router.post("/purchase-returns", response_model=schemas.TransferRead,
             dependencies=[Depends(_WRITE), Depends(_POST)])
async def create_purchase_return(
    payload: schemas.PurchaseReturnCreate, db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """采购退货：自有仓 → 供应商仓，一步过账（R-0325）。

    权限 = `warehouse:write`（建单）+ `warehouse:post`（一步过账）；缺任一码 403。

    供应商仓余额是「累计销售额」（负），退货让它向 0 靠近 —— 这是它**唯一能增加**的路径。
    校验：本次退货量 ≤ 该供应商该物料的**净采购量**（= 供应商仓余额绝对值），
    与客户退回「累计退回不超过原移交」同构。

    ⚠️ 一物一码物料暂不支持：退货后我方已无处分权，需要一个独立状态
    （`returned_to_supplier`），加状态要动 CHECK 约束与前端渲染，另开节点。
    """
    fw = await _get_warehouse(db, payload.from_warehouse_id, must_active=True)
    _assert_self_warehouse(fw, "采购退货")
    sw = await _supplier_default_warehouse(db, payload.supplier_id)
    if fw.location_enabled or sw.location_enabled:  # B5-29：退回暂不支持库位（明确 400，不再静默记无库位行）
        raise HTTPException(400, "采购退货暂不支持库位管理仓库（启用/目标仓已开启库位管理）；请先关闭库位管理")
    mats = await _assert_materials(db, [i.material_id for i in payload.items])

    items = payload.items
    await _ensure_balance_rows(db, fw.id, [(i.material_id, None) for i in items])
    await _ensure_balance_rows(db, sw.id, [(i.material_id, None) for i in items])
    # 同一把钥匙两处用（fw / sw），必须按 (warehouse, material) 排序预锁，防交叉单死锁
    await _lock_balances_sorted(
        db, [(w, int(i.material_id), None) for i in items for w in (fw.id, sw.id)]
    )

    await _check_purchase_return_totals(db, sw, mats, items)  # B5-26

    order = models.WhTransferOrder(
        order_no=await allocate_no(db, "WT"),
        from_warehouse_id=fw.id, to_warehouse_id=sw.id,
        movement_type="return", mode="one_step", status=TRANSFER_POSTED,
        total_qty=_ZERO, total_amount=_ZERO, created_by=user.id, remark=payload.remark,
    )
    db.add(order)
    await db.flush()

    total_qty = total_amount = _ZERO
    for idx, row in enumerate(items, start=1):
        mat = mats[int(row.material_id)]
        qty = _q4(row.qty)
        it = models.WhTransferItem(
            order_id=order.id, row_no=idx, material_id=row.material_id,
            qty=qty, remark=row.remark,
        )
        db.add(it)
        await db.flush()

        # 自有仓出库（统一出库动作） → 供应商仓入库（统一入库动作：向 0 靠近的台账）
        res_out = await stock_out(
            db, warehouse=fw, location_id=None, material_id=int(row.material_id), qty=qty,
            biz_type="out_purchase_return", doc_type="transfer", doc_id=order.id,
            doc_no=order.order_no, doc_item_id=it.id, user_id=user.id,
            remark=f"采购退货 {order.order_no}（自有仓扣减）",
        )
        it.unit_cost, it.amount = res_out.unit_cost, res_out.amount
        await stock_in(
            db, warehouse=sw, location_id=None, material_id=int(row.material_id), qty=qty,
            amount=res_out.amount, unit_cost=res_out.unit_cost, biz_type="in_purchase_return",
            doc_type="transfer", doc_id=order.id, doc_no=order.order_no, doc_item_id=it.id,
            user_id=user.id, remark=f"采购退货 {order.order_no}（供应商仓增加）",
        )
        total_qty += qty
        total_amount += res_out.amount

    order.total_qty, order.total_amount = total_qty, total_amount
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)


@router.post("/returns", response_model=schemas.TransferRead,
             dependencies=[Depends(_WRITE), Depends(_POST)])
async def create_return(
    payload: schemas.ReturnCreate, db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """客户退回：客户仓 → 自有仓，一步完成（R-0291 P3）。

    权限 = `warehouse:write`（建单）+ `warehouse:post`（一步过账）；缺任一码 403。

    两种处置（用户 2026-12-03 定调；2026-12-28 走查 M-15 扩展到数量记账物料）：
    - `usable`  → 一物一码资产回 `in_stock` / 数量物料入可用库存，可直接再发；
    - `inspect` → 一物一码资产进 `pending_inspection`（不可被出库/调拨选中）；
      数量记账物料进入「待检量」台账（`pending_qty/pending_amount`，同样不可被消耗，
      须在仓库库存总览「检验放行」后才转入可用库存）。

    一物一码必须逐件指定资产：退回是售后行为，要能回答「退回来的是哪一台」。
    """
    tw = await _get_warehouse(db, payload.to_warehouse_id, must_active=True)
    _assert_self_warehouse(tw, "客户退回")
    cwh = await _customer_default_warehouse(db, payload.customer_id)
    if cwh.location_enabled or tw.location_enabled:  # B5-29：退回暂不支持库位
        raise HTTPException(400, "客户退回暂不支持库位管理仓库（客户仓/目标仓已开启库位管理）；请先关闭库位管理")
    mats = await _assert_materials(db, [i.material_id for i in payload.items])

    order = models.WhTransferOrder(
        order_no=await allocate_no(db, "WT"),
        from_warehouse_id=int(cwh.id), to_warehouse_id=tw.id,
        movement_type="return", mode="one_step", status=TRANSFER_DRAFT,
        total_qty=_ZERO, total_amount=_ZERO, created_by=user.id, remark=payload.remark,
    )
    db.add(order)
    await db.flush()

    objs = []
    for idx, row in enumerate(payload.items, start=1):
        objs.append(models.WhTransferItem(
            order_id=order.id, row_no=idx, material_id=row.material_id,
            qty=_q4(_d(row.qty)), remark=row.remark,
        ))
    db.add_all(objs)
    await db.flush()

    total_amount = _ZERO
    for row, it in zip(payload.items, objs):
        qty = _q4(_d(row.qty))
        mat = mats[int(row.material_id)]
        serial = (mat.tracking_mode or "quantity") == "serial"
        ids = [int(x) for x in (row.asset_ids or [])]
        assets: list[models.InventoryAsset] = []
        amount = None
        if serial:
            if not ids:
                raise HTTPException(
                    400, f"「{mat.name}」是一物一码，退回必须逐件指定实物码（要能回答退回的是哪一台）",
                )
            if len(ids) != int(qty):
                raise HTTPException(
                    400, f"退回件数（{len(ids)}）与数量（{int(qty)}）不一致；一物一码必须逐件指定"
                )
            assets = list((await db.execute(
                select(models.InventoryAsset).where(models.InventoryAsset.id.in_(ids)).with_for_update()
            )).scalars().all())
            if len(assets) != len(ids):
                raise HTTPException(404, "退回的资产中有不存在的件")
            for a in assets:
                if int(a.material_id) != int(row.material_id):
                    raise HTTPException(400, f"资产 {a.asset_code} 不属于该物料")
                if a.status != ASSET_DELIVERED:
                    raise HTTPException(400, f"资产 {a.asset_code} 状态为 {a.status}，只有「已交付」的能退回")
                if a.customer_id is None or int(a.customer_id) != int(payload.customer_id):
                    raise HTTPException(400, f"资产 {a.asset_code} 不属于该客户")
            amount = _q2(sum((_d(a.unit_cost) for a in assets), _ZERO))
        else:
            # 数量记账物料：按数量退回，不存在「哪一件」。传了资产码要拒绝 ——
            #   否则前端以为指定了件、系统却按数量走，两边口径不一致。
            if ids:
                raise HTTPException(
                    400, f"「{mat.name}」是数量记账（不建个体码），退回请按数量登记，不要指定实物码",
                )
            # 2026-12-28（走查 M-15）：数量记账物料也可选「待检」—— 不再拒绝，
            # 退回到「待检量」台账（pending_qty），检验放行后才转入可用库存。
            # 见下方 pending_in 分支；待检量不计入可用，不会被出库/调拨/组装消耗。

        target_status = ASSET_IN_STOCK if row.disposition == "usable" else ASSET_PENDING_INSPECTION
        # 客户仓出库（统一出库动作；一物一码真源是资产台账 → 只写事件流水 + 改件归属）
        res_out = await stock_out(
            db, warehouse=cwh, location_id=None, material_id=int(row.material_id), qty=qty,
            amount=amount, biz_type="out_return", doc_type="transfer", doc_id=order.id,
            doc_no=order.order_no, doc_item_id=it.id, user_id=user.id,
            remark=f"客户退回 {order.order_no}（客户仓扣减）",
            assets=assets or None,
            asset_attrs=({"status": target_status, "warehouse_id": int(tw.id),
                          "location_id": None, "customer_id": None} if serial else None),
            # B5-24：一物一码退回件挂到退回单（与本单入库明细关联）
            doc_link=("transfer", int(order.id), int(it.id), DOC_ASSET_DELIVER) if serial else None,
        )
        # 金额口径：一物一码用资产账面成本；数量记账用客户仓当前均价（货在那儿，账也在那儿）
        it.amount, it.unit_cost = res_out.amount, res_out.unit_cost
        if serial:
            # 自有仓入库（统一入库动作；一物一码按抵达状态回库/待检）
            await stock_in(
                db, warehouse=tw, location_id=None, material_id=int(row.material_id), qty=qty,
                amount=res_out.amount, unit_cost=res_out.unit_cost, biz_type="in_return",
                doc_type="transfer", doc_id=order.id, doc_no=order.order_no, doc_item_id=it.id,
                user_id=user.id, remark=f"客户退回 {order.order_no}（入库）",
            )
        elif row.disposition == "inspect":
            # 数量物料待检退回：进待检量台账（不计入可用库存，不可出库/调拨/组装/预留）
            await pending_in(
                db, warehouse=tw, material_id=int(row.material_id), qty=qty,
                amount=res_out.amount, unit_cost=res_out.unit_cost,
                biz_type="in_return_pending", doc_type="transfer", doc_id=order.id,
                doc_no=order.order_no, doc_item_id=it.id, user_id=user.id,
                remark=f"客户退回 {order.order_no}（待检）",
            )
        else:
            # 自有仓入库（可用）
            await stock_in(
                db, warehouse=tw, location_id=None, material_id=int(row.material_id), qty=qty,
                amount=res_out.amount, unit_cost=res_out.unit_cost, biz_type="in_return",
                doc_type="transfer", doc_id=order.id, doc_no=order.order_no, doc_item_id=it.id,
                user_id=user.id, remark=f"客户退回 {order.order_no}（入库）",
            )
        total_amount += res_out.amount

    order.status = TRANSFER_POSTED
    order.total_qty = _q4(sum((_d(i.qty) for i in objs), _ZERO))
    order.total_amount = _q2(total_amount)
    order.shipped_by = user.id
    order.shipped_at = _now()
    order.received_by = user.id
    order.received_at = _now()
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)


