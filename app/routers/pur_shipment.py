"""采购 · 采购下单（R-0336 4B：从 purchase.py 按域拆出）。"""
"""采购合同管理：合同/明细 CRUD、下单、到货跟踪、支付管理、数量调整、计价管理。"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Response, Query
from sqlalchemy import func, select, text, update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas
from ..doc_void import mark_voided, revert_accum
from ..permissions import has_permission, ADMIN_CODE
from ..contract_acl import (
    ContractType,
    make_contract_dep,
    get_user_contract_perms,
    effective_contract_codes,
    contract_write_denied_detail,
)
from ..print_guard import refuse_if_printed
from ..helpers import fill_creator, paginate, require_warehouse
from ..number_checks import (
    purchase_order_guard,
    _r,
    expected_date_guard,
    linked_expected_date_guard,
)
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。


from .purchase import _assert_supplier_source_warehouse

router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])


@router.post("/{cid}/orders", response_model=schemas.PurchaseOrderRead, summary="采购下单")
async def create_order(
    cid: int,
    payload: schemas.PurchaseOrderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 行锁：锁定本合同下目标明细行（FOR UPDATE），使并发下单串行化。
    # 下单是「先读 ordered_qty 校验余额 → 再 UPDATE 累加」，不加锁时两个并发下单会读到
    # 同一份 ordered_qty，双双通过 purchase_order_guard，最终 ordered_qty 超过计划量。
    item = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.id == payload.item_id,
            models.PurchaseItem.contract_id == cid,
        ).with_for_update()
    )).scalar_one_or_none()
    # 0097：软删行不可再挂新单据（拦直连 API）。
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=400, detail="明细不属于该合同")
    # ⚠️ 数量必须大于 0：schema 仅 ge=0，qty=0 可穿透 guard（0 > 剩余量 恒假 → 放行）落库，
    #    污染列表与打印。与 supply.create_shipment 同口径前置拦截。
    if float(payload.qty) <= 1e-9:
        raise HTTPException(status_code=400, detail="下单数量必须大于 0")
    # 数字逻辑关系检查：本次下单不得超过未下单数量(计划量 - 已下单)
    await purchase_order_guard(item, payload.qty)
    # 日期逻辑关系：预计到货日期不得早于下单日期（第 2 层防线）。
    # 前端 fieldRule('date') + notBeforeField 是同一口径的即时提示（第 1 层），
    # 绕过前端直接打 API 时靠这里拦下；DB CHECK 是第 3 层。规范见 docs/validation_cross_end_convention.md
    expected_date_guard(payload.order_date, payload.expected_date)
    # 0108：收货仓必填且必须是存在的启用仓（schema 已强制必填；这里挡「不存在的 id」）
    await require_warehouse(db, payload.deliver_to_warehouse_id, field="收货仓")
    # 源仓可选：留空 = 到货时按供应商仓自动解析/补建（无仓供应商不阻塞下单）；
    # 一旦给了就必须是该供应商的仓，防止直连 API 把采购量记到别家/我方名下。
    if payload.from_warehouse_id:
        await _assert_supplier_source_warehouse(
            db, payload.from_warehouse_id, contract.supplier_id, field="供应商发货仓")
    # 单号：批 2（Q7 选项甲）起由后端按 PO 模板在锁内分配（最小未用号 + 行锁互斥），
    # 客户端不再预填/提交单号；分配号唯一性由行锁保证，IntegrityError 23505 兜底仍保留。
    order_no = await allocate_no(db, "PO", contract_no=contract.contract_no)
    data = payload.model_dump()
    order = models.PurchaseOrder(contract_id=cid, created_by=current_user.id, order_no=order_no, **data)
    db.add(order)
    await db.execute(
        text("UPDATE purchase_items SET ordered_qty = round(CAST(ordered_qty + :q AS NUMERIC), 4) WHERE id = :iid"),
        {"q": payload.qty, "iid": item.id},
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        # 兜底：用户手填号并发提交或跨表手工号并发写入可能撞唯一键，把 500 降级为可读 400。
        await db.rollback()
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if sqlstate == "23505":
            raise HTTPException(status_code=400, detail="订单号冲突，请重试")
        raise HTTPException(status_code=400, detail="数据不满足数据库约束，写入被拒绝，请检查填写内容后重试")
    await db.refresh(order)
    ret = schemas.PurchaseOrderRead.model_validate(order)
    await fill_creator(db, [ret])  # 回填下单账号（username），供前端展示
    return ret


@router.get("/{cid}/orders", response_model=List[schemas.PurchaseOrderRead],
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def list_orders(cid: int,
                      response: Response,
                      limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                      offset: int = Query(0, ge=0, description="偏移量"),
                      db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数；切片在富化前完成。"""
    orders = await paginate(
        db,
        select(models.PurchaseOrder).where(models.PurchaseOrder.contract_id == cid)
        .order_by(models.PurchaseOrder.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    items = (
        {i.id: i for i in (await db.execute(
            select(models.PurchaseItem).where(models.PurchaseItem.id.in_({o.item_id for o in orders}))
        )).scalars().all()}
        if orders else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    out = []
    # v6 复核补强：`remaining` 改为**按单**（本单 qty − 本单未作废到货合计）。
    # 旧口径用明细级 ordered_qty − arrived_qty，同一物资的多张下单会显示同一个
    # 「剩余」（PO qty=2 也显示剩余 9）⇒ 到货弹窗提示与 create_arrival 的按单守卫
    # 不一致，用户按提示填数会被 400。
    arrived_by_order = {
        int(pid): _r(qty)
        for pid, qty in (await db.execute(
            select(
                models.PurchaseArrival.purchase_order_id,
                func.coalesce(func.sum(models.PurchaseArrival.qty), 0),
            ).where(
                models.PurchaseArrival.purchase_order_id.in_([int(o.id) for o in orders]),
                models.PurchaseArrival.voided_at.is_(None),
            ).group_by(models.PurchaseArrival.purchase_order_id)
        )).all() if pid is not None  # 联动单必有 PO，NULL 仅为类型收窄（供 mypy 门禁）
    } if orders else {}
    for o in orders:
        orr = schemas.PurchaseOrderRead.model_validate(o)
        it = items.get(o.item_id)
        orr.material_code = mats[it.material_id].code if it and it.material_id in mats else None
        orr.remaining = round(_r(o.qty) - arrived_by_order.get(int(o.id), 0), 4)
        out.append(orr)
    await fill_creator(db, out)  # 批量回填下单账号（username）
    return out


@router.patch("/{cid}/orders/{oid}", response_model=schemas.PurchaseOrderRead,
              summary="编辑采购下单（联动单到货日期受双重约束）")
async def update_order(
    cid: int,
    oid: int,
    payload: schemas.PurchaseOrderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    """编辑一条采购下单的安全字段（当前仅 expected_date / remark）。

    方案 D（2026-10-16）：联动生成的采购单，其 expected_date 起初是供货单的**派生值**。
    采购侧**第一次**单独编辑它的那一刻，派生关系终止 —— 此后它成为独立单据，
    供货单再改日期**不再**同步过来（由 ``expected_date_edited_at`` 记账）。
    为避免两侧分叉后无人收敛，联动单的到货日期额外受**上界**约束：
    不得晚于对应供货单的预计到货日期（采购是供货下游）。
    判据唯一实现在 ``number_checks.linked_expected_date_guard``，此处只调用不复制。

    守卫顺序（任一不满足 → 400）：
      1. 合同存在；记录存在、归属本合同（FOR UPDATE 行锁，与 delete_order 同口径）；
      2. 未提供任何字段 → 400；
      3. 联动单的日期关系校验（顺带要求本单日期不早于下单日期）。

    ⚠️ 不做跨合同 ACL 校验：本端点**只写本采购合同的数据**，不改供货侧任何字段
    （同步方向是供货 → 采购，在 supply.update_shipment 侧，那边已做 _ensure_purchase_write）。
    """
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    order = await db.scalar(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.id == oid, models.PurchaseOrder.contract_id == cid
        ).with_for_update()
    )
    if not order:
        raise HTTPException(status_code=404, detail="记录不存在")
    if order.voided_at is not None:  # B4-13：作废是终态，不可再编辑
        raise HTTPException(status_code=400, detail="该下单记录已作废，不可编辑")
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="未提供任何要修改的字段")

    # 生效后的组合值（新值优先，未提供的字段沿用库中原值）——与 supply.update_shipment 同口径。
    eff_expected = data.get("expected_date", order.expected_date)

    # 联动单才需要上界：手工采购单（supply_contract_no IS NULL）没有对应的供货单。
    supply_expected = None
    if order.supply_contract_no is not None:
        # 联动关系的事实来源是 auto_ship 供需匹配行（create_shipment 写⑤ 同款定位口径），
        # 不能靠 supply_contract_no 反查 —— 同一供货合同可多次联动，靠合同号会张冠李戴。
        # P2d-2：联动关系只认新外键（匹配表已删）
        linked_id = order.supply_shipment_id
        if linked_id is None:
            raise HTTPException(
                status_code=400,
                detail="联动采购下单缺少关联的供货下单，无法确认联动关系，请先核对供货侧数据",
            )
        linked = await db.get(models.SupplyShipment, int(linked_id))
        if linked is not None:
            supply_expected = linked.expected_date

    linked_expected_date_guard(
        order.order_date, eff_expected, supply_expected,
    )

    for k, v in data.items():
        setattr(order, k, v)
    # 只在**首次**单独编辑时记账（时间戳保持「最后一次」语义；派生期间恒为 NULL）。
    if "expected_date" in data and order.expected_date_edited_at is None:
        order.expected_date_edited_at = func.now()
    order.updated_at = func.now()
    await db.commit()
    await db.refresh(order)
    ret = schemas.PurchaseOrderRead.model_validate(order)
    await fill_creator(db, [ret])
    return ret


def _ensure_supply_write(
    user: models.User,
    perms_map: dict,
    supply_contract_id: int,
) -> None:
    """跨合同联动写供货侧之前，校验当前用户在目标供货合同上拥有 effective ``supply:write``。

    ``delete_order`` 接口本身只校验了采购合同的 ``purchase:write``，但删除联动生成的采购
    下单会跨合同删除目标供货合同的 ``supply_shipments`` 并回退 ``supply_items.delivered_qty``。
    若不校验目标供货合同，拥有 ``purchase:write`` 但无 ``supply:write`` 的用户可借删除
    联动单跨合同改供货数据，绕过供货合同级 ACL。与 ``supply._ensure_purchase_write`` 对称。

    合并语义与全项目一致：``effective = (全局 ∪ grant) − deny``；super-admin（``user:manage``）
    直通，不受该检查拦截（运维/排障不被合同级拦截）。
    """
    is_super = has_permission(user, ADMIN_CODE)
    effective = effective_contract_codes(
        user.permissions or [], perms_map, ContractType.SUPPLY,
        supply_contract_id, is_super_admin=is_super,
    )
    if "supply:write" not in effective:
        raise HTTPException(
            status_code=403,
            detail=contract_write_denied_detail(
                effective, ContractType.SUPPLY, supply_contract_id,
                "supply:write", action="跨合同联动改供货单",
            ),
        )


@router.delete("/{cid}/orders/{oid}", response_model=schemas.PurchaseOrderRead,
               summary="删除采购下单（联动单级联清除供货侧联动数据）")
async def delete_order(
    cid: int,
    oid: int,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """删除一条采购下单，并按业务规则级联清理联动生成的数据。

    守卫顺序（任一不满足 → 400/404，不删）：
      1. 合同存在；记录存在、归属本合同（FOR UPDATE 行锁）；
      2. 本下单已有采购到货（`purchase_arrivals.purchase_order_id == order.id`）→ 400 引导先删到货；
         ⚠️ P2b 起判据是**外键**，不再按 `order_no` 字符串（空格/大小写会静默断链）；
         已作废到货（`voided_at IS NOT NULL`）不算，且删单前会把它们的外键解链（见级联块上方）；
      3. 供需匹配引用：source != 'auto_ship' 的匹配引用本单 → 400 引导先在匹配页移除；
         source == 'auto_ship' 的匹配 → 进入级联删除；
      4. 联动下单（supply_contract_no 非空）：从 auto_ship 匹配取 supply_shipment_id →
         对应供货记录必须为供货下单（kind='order'），且其下不得已有供货到货
         （同合同 kind='arrive' order_no == 供货单号）→ 400 引导先处理供货到货。

    跨合同 ACL（联动时必做）：删联动单会删除供货下单并回退 supply_items.delivered_qty，
    须校验 effective supply:write（_ensure_supply_write），否则拥有 purchase:write 但无
    目标供货合同权限的用户可借删除跨合同改数据。

    级联执行（同一事务，末尾单次 commit，与 supply.delete_shipment 同口径）：
      ① 删 auto_ship 匹配行；
      ② 删联动供货下单 + UPDATE supply_items SET delivered_qty = delivered_qty - qty
         （加 WHERE delivered_qty >= qty 防御；守卫 4 已挡到货，正常路径必成立；
         rowcount==0 即 400，不静默丢回退）；
      ③ UPDATE purchase_items SET ordered_qty = ordered_qty - qty
         （守卫 2 已保证删除合法，正常路径必成立；rowcount==0 即 400）；
      ④ 删 purchase order；
      ⑤ commit()。
    """
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    order = await db.scalar(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.id == oid, models.PurchaseOrder.contract_id == cid
        ).with_for_update()
    )
    if not order:
        raise HTTPException(status_code=404, detail="记录不存在")
    # 守卫 -1（2026-12-28 走查 H-02）：作废行不可再删除 —— 作废已回退 ordered_qty 并作废联动供货单，
    # 再删会二次扣减并二次删/解链联动单。作废即终态。
    if order.voided_at is not None:
        raise HTTPException(status_code=400,
                            detail="该采购下单已作废，不能再删除（作废时已回退已下单数量）")
    # 守卫 0（P0/R-0228）：已打印的下单不允许删除（号会被重新分配，纸面重号）。
    await refuse_if_printed(db, label=f"采购下单 {order.order_no}", record_no=order.order_no)

    # 守卫 2：采购到货引用（按下单单号）
    # 🔴 审计 P5 A-3（2026-10-03 修复 TOCTOU）：**两侧必须锁同一行**才互斥。
    #   本函数已锁**本下单行**（上面 `with_for_update`）；对侧 `create_arrival`
    #   在 `order_no` 有值时**也锁同一条下单行**（见该函数注释）⇒ 删单与建到货串行。
    #   ⚠️ 修复前两侧锁**不同的行**（本函数锁 order、对侧锁 item）⇒ 不构成互斥：
    #      本函数刚判完「无到货」，对侧随即 INSERT ⇒ **到货成了孤儿**（指向已删下单号）。
    #   ⚠️ `count()` 聚合**不能**加 FOR UPDATE（PG 不允许对聚合结果加锁）⇒
    #      互斥只能靠「锁到货所引用的那条下单行」，这正是对侧现在做的事。
    pa_cnt = await db.scalar(
        select(func.count(models.PurchaseArrival.id)).where(
            # P2b：按新外键统计本单到货（原按 order_no 字符串，空格/大小写差异会静默断链）
            models.PurchaseArrival.purchase_order_id == order.id,
            # 🔴 R-0239：已作废的到货**不再**阻断删单 —— 作废行保留在表里，
            #    不排除它会让「作废一张到货」永久锁死这张下单的删除路径。
            models.PurchaseArrival.voided_at.is_(None),
        )
    )
    if pa_cnt:
        raise HTTPException(
            status_code=400,
            detail="该采购下单已有采购到货，请先删除对应到货后再删除下单",
        )

    # 守卫 3：P2d-2 匹配表已删，不再有手工匹配引用需要拦截

    # 守卫 4：联动下单 → 对应供货记录须为供货下单且不得已有供货到货
    linked_ship = None
    _siblings: list = []
    if order.supply_contract_no is not None:
        # P2d-2：联动关系只认新外键（匹配表已删）
        linked_ship_id = order.supply_shipment_id
        if linked_ship_id is None:
            raise HTTPException(
                status_code=400,
                detail="联动采购下单缺少关联的供货下单，无法确认联动关系，请先核对供货侧数据",
            )
        linked_ship = await db.get(models.SupplyShipment, int(linked_ship_id))
        if linked_ship is not None and linked_ship.kind != "order":
            raise HTTPException(
                status_code=400,
                detail="联动采购下单关联的供货记录类型异常，无法安全删除，请先核对供货侧数据",
            )
        if linked_ship is not None:
            # P3：siblings = 除本单外仍挂同一 ship 的未作废 PO；非空 ⇒ 只解链不回退 ship
            _siblings = list((await db.execute(
                select(models.PurchaseOrder.id).where(
                    models.PurchaseOrder.supply_shipment_id == linked_ship.id,
                    models.PurchaseOrder.id != order.id,
                    models.PurchaseOrder.voided_at.is_(None),
                )
            )).scalars().all())
        else:
            _siblings = []
        if linked_ship is not None and not _siblings:
            # 守卫 0（P0/R-0228）：本删除会级联删掉这张联动供货下单 —— 它打印过就必须拦。
            await refuse_if_printed(
                db, label=f"联动供货单据 {linked_ship.shipment_no}", record_no=linked_ship.shipment_no
            )
            arrived = await db.scalar(
                select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
                    models.SupplyShipment.contract_id == linked_ship.contract_id,
                    models.SupplyShipment.kind == "arrive",
                    models.SupplyShipment.order_no == linked_ship.shipment_no,
                    # R-0239：已作废的供货到货不计入「已有到货」（否则作废后仍永久锁死删单）
                    models.SupplyShipment.voided_at.is_(None),
                )
            )
            if Decimal(arrived or 0) > 0:
                raise HTTPException(
                    status_code=400,
                    detail="该联动下单对应的供货下单已有供货到货，请先处理供货到货后再删除",
                )

    # 跨合同 ACL：只有真删联动供货下单时才改写供货侧数据（1:N 时 ship 保留）
    if linked_ship is not None and not _siblings:
        _ensure_supply_write(current_user, perms_map, linked_ship.contract_id)

    # 构造返回（删除前快照，避免 delete+commit 后实例失效导致 refresh/model_validate 失败）
    ret = schemas.PurchaseOrderRead.model_validate(order)
    await fill_creator(db, [ret])

    # P2a（迁移 0005）：解链**已作废**到货的外键，再删本单。
    # 守卫 2 只数 `voided_at IS NULL` 的到货（R-0239：作废不应永久锁死删单），但新 FK
    # `fk_parr_purchase_order ON DELETE RESTRICT` 不认 voided_at ⇒ 作废行仍指向本单时
    # DB 会拒绝删除（23503 → 500）。故只把作废行的 `purchase_order_id` 置 NULL，
    # `order_no` 快照原样保留；未作废到货仍被守卫 2 挡住，语义严格不变。
    # 同一解链也加在 `supply.delete_shipment`（删联动采购单前），两处都是物理删点。
    # ⚠️ 另有一个**不同**的约束留到 P2b：`purchase_orders.supply_shipment_id` 双写后会令
    #   删供货单撞 `fk_po_supply_shipment`，届时需在同一路径再解链一次。
    await db.execute(
        sa_update(models.PurchaseArrival)
        .where(
            models.PurchaseArrival.purchase_order_id == order.id,
            models.PurchaseArrival.voided_at.is_not(None),
        )
        .values(purchase_order_id=None)
    )

    # 级联执行（同一事务，末尾单次 commit）
    # P3：siblings 非空 ⇒ 只解本单外键（FK RESTRICT 前必须置空），ship/delivered_qty/号都不动
    if linked_ship is not None and _siblings:
        order.supply_shipment_id = None
    elif linked_ship is not None:
        res_ship = await db.execute(
            text(
                "UPDATE supply_items SET delivered_qty = round(CAST(delivered_qty - :q AS NUMERIC), 4) "
                "WHERE id = :iid AND delivered_qty >= :q"
            ),
            {"q": linked_ship.qty, "iid": linked_ship.item_id},
        )
        # 审计 P1-8：带 AND 守卫的 UPDATE 必须校验影响行数——条件不成立时影响 0 行，
        # 若不检查会静默丢弃回退继续删除，delivered_qty 与 Σ supply_shipments.qty 永久对不上。
        if res_ship.rowcount == 0:  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
            raise HTTPException(
                status_code=400,
                detail="供货明细累计量不足，无法回退删除，请先核对供货侧数据",
            )
        # 登记表（R-0229）：联动供货下单被级联删除 ⇒ 显式回收它的号
        if linked_ship.shipment_no:
            await release_no(db, linked_ship.shipment_no)
        # P2b：本单的 `supply_shipment_id` 正指向即将删除的联动供货单（`fk_po_supply_shipment`
        # ON DELETE RESTRICT）⇒ 必须先解链，否则删供货单会撞 FK 报 500。
        # 本单马上也要被删，置空不改变任何业务语义。
        order.supply_shipment_id = None
        await db.delete(linked_ship)
    res_item = await db.execute(
        text(
            "UPDATE purchase_items SET ordered_qty = round(CAST(ordered_qty - :q AS NUMERIC), 4) "
            "WHERE id = :iid AND ordered_qty >= :q"
        ),
        {"q": order.qty, "iid": order.item_id},
    )
    # 审计 P1-8（同 supply.delete_shipment）：守卫 2 已挡到货，正常路径必成立；
    # rowcount==0 只可能出现在历史脏数据（累计量 < 单据量），此时拒绝删除。
    if res_item.rowcount == 0:  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
        raise HTTPException(
            status_code=400,
            detail="采购明细已下单量不足，无法回退删除，请先核对采购侧数据",
        )
    # 登记表（R-0229）：显式回收本单的号（已打印则静默不回收）
    if order.order_no:
        await release_no(db, order.order_no)
    await db.delete(order)
    await db.commit()
    return ret


@router.post("/{cid}/orders/{oid}/void", response_model=schemas.PurchaseOrderRead,
             summary="作废采购下单（回退 ordered_qty；联动供货下单同事务一并作废）")
async def void_order(
    cid: int,
    oid: int,
    payload: schemas.VoidRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """**作废**一条采购下单（R-0239）。通用语义见 `app/doc_void.py`、设计见方案 §13。

    与 `delete_order` 的三处实质差别（不是把 delete 改个名字）：
      1. **行保留、单号 `live→voided`**（永久占位，纸面可解释）；删除是 `live→recycled`（可复用）。
      2. **「下游已存在」判据必须排除已作废行** —— 作废行仍在表里，不排除会让
         「作废一张到货」永久锁死这张下单（本函数与 `delete_order` 两处都按此口径）。
      3. **联动供货下单同事务一并作废**：它与本单是一对一（`auto_ship` 至多一条），
         留一侧在用会让 `supply_items.delivered_qty` 被一张已取消的单永久占住。
         这是「一对一伙伴」，不是 V3 说的「级联一串」，所以不适用「先作废下游」。
    """
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    order = await db.scalar(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.id == oid, models.PurchaseOrder.contract_id == cid
        ).with_for_update()
    )
    if not order:
        raise HTTPException(status_code=404, detail="记录不存在")
    # 幂等：已作废直接返回，**不再回退 ordered_qty**
    if order.voided_at is not None:
        ret = schemas.PurchaseOrderRead.model_validate(order)
        await fill_creator(db, [ret])
        return ret

    # 守卫 1：仍有未作废的采购到货引用本单
    pa_cnt = await db.scalar(
        select(func.count(models.PurchaseArrival.id)).where(
            # P2b：与 delete_order 守卫 2 同口径，改按新外键
            models.PurchaseArrival.purchase_order_id == order.id,
            models.PurchaseArrival.voided_at.is_(None),
        )
    )
    if pa_cnt:
        raise HTTPException(
            status_code=400,
            detail="该采购下单仍有未作废的采购到货，请先作废对应到货",
        )

    # 守卫 2：回退不得把 ordered_qty 压到已到货量以下（DB 不变量 ordered ≥ arrived）。
    # 🔴 这是守卫 1 的兜底：`purchase_arrivals.order_no` **可空**（手工到货不关联下单），
    #    按单号匹配不到时，若不在这里预判，就会落成通用的 409 一致性错误 ——
    #    文案读不出「其实是有到货没作废」，用户只能去猜。判据与 DB 触发器同源。
    item_locked = await db.scalar(
        select(models.PurchaseItem)
        .where(models.PurchaseItem.id == order.item_id)
        .with_for_update()
    )
    if item_locked is not None and (
        float(item_locked.ordered_qty or 0) - float(order.qty)
        < float(item_locked.arrived_qty or 0) - 1e-6
    ):
        raise HTTPException(
            status_code=400,
            detail="该明细仍有未作废的到货（回退已下单量后会低于已到货量），请先作废对应到货",
        )

    # 守卫 3：P2d-2 匹配表已删，不再有手工匹配引用需要拦截

    # 守卫 4：联动供货下单（须为 kind=order，且其下不得有未作废的供货到货）
    linked_ship = None
    _siblings: list = []
    if order.supply_contract_no is not None:
        # P2d-2：联动关系只认新外键（匹配表已删）
        linked_ship_id = order.supply_shipment_id
        if linked_ship_id is None:
            raise HTTPException(
                status_code=400,
                detail="联动采购下单缺少关联的供货下单，无法确认联动关系，请先核对供货侧数据",
            )
        linked_ship = await db.get(models.SupplyShipment, int(linked_ship_id))
        if linked_ship is not None and linked_ship.kind != "order":
            raise HTTPException(
                status_code=400,
                detail="联动采购下单关联的供货记录类型异常，无法安全作废，请先核对供货侧数据",
            )
        _siblings = []
        if linked_ship is not None:
            _siblings = list((await db.execute(
                select(models.PurchaseOrder.id).where(
                    models.PurchaseOrder.supply_shipment_id == linked_ship.id,
                    models.PurchaseOrder.id != order.id,
                    models.PurchaseOrder.voided_at.is_(None),
                )
            )).scalars().all())
        if linked_ship is not None and linked_ship.voided_at is None and not _siblings:
            arrived = await db.scalar(
                select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
                    models.SupplyShipment.contract_id == linked_ship.contract_id,
                    models.SupplyShipment.kind == "arrive",
                    models.SupplyShipment.order_no == linked_ship.shipment_no,
                    models.SupplyShipment.voided_at.is_(None),
                )
            )
            if Decimal(arrived or 0) > 0:
                raise HTTPException(
                    status_code=400,
                    detail="该联动下单对应的供货下单仍有未作废的供货到货，请先作废供货到货",
                )
            # 跨合同 ACL：作废联动供货下单会改写供货侧数据（与 delete_order 同口径）
            _ensure_supply_write(current_user, perms_map, linked_ship.contract_id)

    # 回退 + 置位（先采购侧、再联动供货侧，与 delete_order 的执行顺序一致）
    await revert_accum(
        db, table="purchase_items", column="ordered_qty",
        item_id=order.item_id, delta=order.qty, label="作废采购下单",
    )
    await mark_voided(db, order, order.order_no,
                      reason=payload.reason, actor_id=current_user.id)
    if linked_ship is not None and linked_ship.voided_at is None and not _siblings:
        await revert_accum(
            db, table="supply_items", column="delivered_qty",
            item_id=linked_ship.item_id, delta=linked_ship.qty, label="作废联动供货下单",
        )
        await mark_voided(db, linked_ship, linked_ship.shipment_no,
                          reason=f"随{order.order_no}作废：{payload.reason}"[:200],
                          actor_id=current_user.id)
    await db.commit()
    await db.refresh(order)
    ret = schemas.PurchaseOrderRead.model_validate(order)
    await fill_creator(db, [ret])
    return ret


# ------------------------- 到货跟踪 -------------------------
