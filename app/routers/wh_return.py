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
    TRANSFER_DRAFT, TRANSFER_POSTED,
)
from .. import asset_service
from ..numbering_alloc import allocate_no
from ..warehouse_movement import apply_in as _apply_in, apply_out_normal as _apply_out, lock_balances_sorted as _lock_balances_sorted, set_balance as _set_balance
from ..deps import get_current_user
from .warehouse import (
    _customer_default_warehouse, _d, _supplier_default_warehouse,
    _WRITE, _POST, _ZERO, _assert_materials, _assert_self_warehouse,
    _ensure_balance_rows, _get_warehouse, _lock_balance, _now,
    _q2, _q4, _q6, _write_move,
)

router = APIRouter()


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
    mats = await _assert_materials(db, [i.material_id for i in payload.items])

    items = payload.items
    await _ensure_balance_rows(db, fw.id, [(i.material_id, None) for i in items])
    await _ensure_balance_rows(db, sw.id, [(i.material_id, None) for i in items])
    # 同一把钥匙两处用（fw / sw），必须按 (warehouse, material) 排序预锁，防交叉单死锁
    await _lock_balances_sorted(
        db, [(w, int(i.material_id), None) for i in items for w in (fw.id, sw.id)]
    )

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
        sbal = await _lock_balance(db, sw.id, row.material_id, None)
        net_purchase = abs(_d(sbal.qty))     # 供应商仓余额为负，绝对值即净采购量
        if qty > net_purchase + _ZERO:
            raise HTTPException(
                400,
                f"「{mat.name}」退货量 {qty} 超过净采购量 {net_purchase}（到货 − 已退），"
                "不能退超过买过的量",
            )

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

        # 自有仓扣减
        bal = await _lock_balance(db, fw.id, row.material_id, None)
        out_amount, nq, na = _apply_out(bal, qty, mat.name)
        _set_balance(bal, nq, na)
        it.unit_cost = _q6(out_amount / qty) if qty else _ZERO
        it.amount = out_amount
        await _write_move(
            db, warehouse_id=fw.id, location_id=None, material_id=row.material_id,
            biz_type="out_purchase_return", qty_delta=-qty, amount_delta=-out_amount,
            unit_cost=it.unit_cost, balance_qty=nq, balance_amount=na,
            user_id=user.id, doc_type="transfer", doc_id=order.id, doc_no=order.order_no,
            doc_item_id=it.id, remark=f"采购退货 {order.order_no}（自有仓扣减）",
        )
        # 供应商仓增加（向 0 靠近）
        sbal = await _lock_balance(db, sw.id, row.material_id, None)
        sq = _q4(_d(sbal.qty) + qty)
        sa = _q2(_d(sbal.amount) + out_amount)
        _set_balance(sbal, sq, sa)
        await _write_move(
            db, warehouse_id=sw.id, location_id=None, material_id=row.material_id,
            biz_type="in_purchase_return", qty_delta=qty, amount_delta=out_amount,
            unit_cost=it.unit_cost, balance_qty=sq, balance_amount=sa,
            user_id=user.id, doc_type="transfer", doc_id=order.id, doc_no=order.order_no,
            doc_item_id=it.id, remark=f"采购退货 {order.order_no}（供应商仓增加）",
        )
        total_qty += qty
        total_amount += out_amount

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

    两种处置（用户 2026-12-03 定调）：
    - `usable`  → 资产回 `in_stock`，可直接再发；
    - `inspect` → 资产进 `pending_inspection`，**不可被出库/调拨选中**，
      必须先检验放行（否则 FIFO 会把待检件当好的发出去）。

    必须逐件指定资产：退回是售后行为，要能回答「退回来的是哪一台」。
    """
    tw = await _get_warehouse(db, payload.to_warehouse_id, must_active=True)
    _assert_self_warehouse(tw, "客户退回")
    cwh = await _customer_default_warehouse(db, payload.customer_id)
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
            if row.disposition == "inspect":
                # 「待检」靠资产状态表达（pending_inspection），数量物料没有个体行，
                #   静默当可用会把待检货混进可用库存 —— 宁可拒绝并指路。
                raise HTTPException(
                    400,
                    f"「{mat.name}」没有个体码，无法标记「待检退回」；"
                    "请按「可用退回」登记，或该物料改为一物一码后再退",
                )

        # 客户仓扣减
        await _ensure_balance_rows(db, int(cwh.id), [(row.material_id, None)])
        src = await _lock_balance(db, int(cwh.id), row.material_id, None)
        _mat = mats.get(int(row.material_id))
        if _mat is None:
            raise HTTPException(400, f"物资不存在：#{row.material_id}")
        out_amount, sq, sa = _apply_out(src, qty, _mat.name)
        _set_balance(src, sq, sa)
        # 金额口径：一物一码用资产账面成本；数量记账用客户仓当前均价（货在那儿，账也在那儿）
        it.amount = amount if amount is not None else _q2(out_amount)
        it.unit_cost = _q6(it.amount / qty) if qty else _ZERO
        await _write_move(
            db, warehouse_id=int(cwh.id), location_id=None, material_id=row.material_id,
            biz_type="out_return", qty_delta=-qty, amount_delta=-out_amount,
            unit_cost=it.unit_cost, balance_qty=sq, balance_amount=sa,
            user_id=user.id, doc_type="transfer", doc_id=order.id, doc_no=order.order_no,
            doc_item_id=it.id, remark=f"客户退回 {order.order_no}（客户仓扣减）",
        )
        # 自有仓入库
        # ⚠️ 必须先铺余额行：新物料首次退回时自有仓可能从未有过该物料的余额，
        #   直接 lock 会 500（2026-12-03 e2e 抓到；dev 库因主仓早有余额才没暴露）。
        await _ensure_balance_rows(db, tw.id, [(row.material_id, None)])
        tgt = await _lock_balance(db, tw.id, row.material_id, None)
        tq, ta = _apply_in(tgt, qty, out_amount)
        _set_balance(tgt, tq, ta)
        await _write_move(
            db, warehouse_id=tw.id, location_id=None, material_id=row.material_id,
            biz_type="in_return", qty_delta=qty, amount_delta=out_amount,
            unit_cost=it.unit_cost, balance_qty=tq, balance_amount=ta,
            user_id=user.id, doc_type="transfer", doc_id=order.id, doc_no=order.order_no,
            doc_item_id=it.id, remark=f"客户退回 {order.order_no}（入库）",
        )
        target_status = ASSET_IN_STOCK if row.disposition == "usable" else ASSET_PENDING_INSPECTION
        for a in assets:
            a.status = target_status
            a.warehouse_id = tw.id
            a.location_id = None
            a.customer_id = None
        await asset_service.bind_doc_assets(
            db, doc_type="transfer", doc_id=order.id, doc_item_id=it.id, asset_ids=ids,
        )
        total_amount += out_amount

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


