"""采购 · 采购到货（R-0336 4B：从 purchase.py 按域拆出）。"""
"""采购合同管理：合同/明细 CRUD、下单、到货跟踪、支付管理、数量调整、计价管理。"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Response, Query
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas
from ..doc_void import mark_voided, revert_accum
from ..permissions import has_permission
from ..contract_acl import make_contract_dep
from ..helpers import fill_creator, fill_warehouse_names, paginate, require_warehouse
from .. import warehouse_links as links
from .. import warehouse_service as wh_service
from .. import warehouse_movement as wh_movement
from .. import asset_service
from ..number_checks import (
    purchase_arrival_guard, EPS, _r, validate_serials, clean_serials, split_serial_lines,
)
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）
from ..arrival_reverse_db import (  # v6：采购到货 ↔ 供货到货自动反推与作废回退
    auto_reverse_supply_arrival, rollback_reverse_for_purchase_arrival,
)
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。


from .purchase import _assert_supplier_source_warehouse

router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])


@router.post("/{cid}/arrivals", response_model=schemas.PurchaseArrivalRead, summary="采购到货")
async def create_arrival(
    cid: int,
    payload: schemas.PurchaseArrivalCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 🔴 审计 P5 A-3（2026-10-03 修复 TOCTOU）：本次到货**若带 `order_no`**，
    #   必须把**那一条下单行**也锁住 —— 因为 `delete_order` 的守卫 2 判的正是
    #   「本下单是否已有到货」。**P2b 起该守卫按 `PurchaseArrival.purchase_order_id`
    #   统计**（不再按 order_no 字符串），但互斥所需的仍是「同一条 order 行」：
    #   本函数下面会 INSERT 一条 `purchase_order_id = locked_order.id` 的到货，
    #   它与 delete_order 锁的是同一行 ⇒ 两侧串行，不会出现「刚判完无到货、随即插入」。
    #   ⚠️ 锁的仍是 `order` 行（不是 `item`）：对侧 `delete_order` 先锁 order，
    #     本函数也必须先锁 order，锁顺序一致才不会交叉锁死。
    # ⚠️ `order_no` 是可选的（不传即「不关联下单」）⇒ 只在**有值**时加锁。
    if payload.order_no:
        locked_order = await db.scalar(
            select(models.PurchaseOrder).where(
                models.PurchaseOrder.contract_id == cid,
                models.PurchaseOrder.order_no == payload.order_no,
            ).with_for_update()
        )
        if locked_order is None:
            raise HTTPException(status_code=400, detail=f"下单单号「{payload.order_no}」在本合同下不存在")
    # 到货是「先读 arrived_qty/ordered_qty 校验余额 → 再 UPDATE 累加」，不加锁时两个并发
    # 到货会读到同一份 arrived_qty，双双通过 purchase_arrival_guard，最终 arrived_qty 超过已下单量。
    item = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.id == payload.item_id,
            models.PurchaseItem.contract_id == cid,
        ).with_for_update()
    )).scalar_one_or_none()
    # 0097：软删行不可再挂新单据（拦直连 API）。
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=400, detail="明细不属于该合同")
    # B4-04：下单行必须属于该明细且未作废（否则按单余量/反推供货到货会挂到别的明细上）
    if payload.order_no and locked_order is not None:
        if locked_order.voided_at is not None:
            raise HTTPException(
                status_code=400, detail=f"下单单号「{payload.order_no}」已作废，不能登记到货")
        if int(locked_order.item_id) != int(item.id):
            raise HTTPException(
                status_code=400, detail=f"下单单号「{payload.order_no}」与到货明细不一致")
    # ⚠️ 数量必须大于 0：与 create_order 同口径（schema 仅 ge=0，qty=0 会穿透 guard 落库）
    if float(payload.qty) <= 1e-9:
        raise HTTPException(status_code=400, detail="到货数量必须大于 0")
    # 数字逻辑关系检查：本次到货不得超过未到货数量(已下单 - 已到货)
    await purchase_arrival_guard(item, payload.qty)
    # v6 复核补强：带下单单号时再加一道**按单**上限 —— 明细级聚合允许
    # 「PO1 超收、PO2 未收」互相抵消，与到货弹窗「下单 X / 剩余 Y」的展示口径不符。
    # 锁序：下单行已在上面 FOR UPDATE 锁住，同单并发到货在此串行。
    if payload.order_no and locked_order is not None:
        assert locked_order is not None  # mypy：上面的 not None 只在同一条件内收窄
        _arrived_on_order = await db.scalar(
            select(func.coalesce(func.sum(models.PurchaseArrival.qty), 0)).where(
                models.PurchaseArrival.purchase_order_id == locked_order.id,
                models.PurchaseArrival.voided_at.is_(None),
            )
        )
        _order_remaining = round(_r(locked_order.qty) - _r(_arrived_on_order), 4)
        if _r(payload.qty) > _order_remaining + EPS:
            raise HTTPException(
                status_code=400,
                detail=f"本次到货数量({_r(payload.qty)})超过下单单号 {locked_order.order_no} "
                       f"的剩余未到货量({_order_remaining})，无法到货",
            )
    # 单号：批 2（Q7 选项甲）起由后端按 AR 模板在锁内分配（最小未用号 + 行锁互斥），
    # 客户端不再预填/提交单号（旧「到货单号不能为空」强校验随收编一并删除）。
    # 0108：实际到仓必填（**事实**）。允许与下单仓不同（供应商送错仓、分批进不同仓），
    # 但**货权不能变** —— 见下方校验：我方仓之间可换，客户仓必须是同一个客户。
    arr_wh = await require_warehouse(db, payload.warehouse_id, field="实际到仓")
    # v7 §5.1.1：该物料有「未到货的联动采购下单」时，采购到货必须挂对应下单单号；
    # 否则自动反推不会触发，供货侧永远不到货，而供货手工到货已被禁。
    if not payload.order_no:
        linked = await db.scalar(
            select(models.PurchaseOrder.id)
            .join(models.SupplyShipment,
                  models.SupplyShipment.id == models.PurchaseOrder.supply_shipment_id)
            .join(models.PurchaseItem, models.PurchaseItem.id == models.PurchaseOrder.item_id)
            .where(
                models.PurchaseItem.material_id == int(item.material_id),
                models.PurchaseOrder.voided_at.is_(None),
                models.SupplyShipment.voided_at.is_(None),
                (models.PurchaseOrder.deliver_to_warehouse_id == arr_wh.id)
                | (models.PurchaseOrder.deliver_to_warehouse_id.is_(None)),
            )
            .limit(1)
        )
        if linked is not None:
            raise HTTPException(
                status_code=400,
                detail="该物料有供货联动，请选择对应采购下单，否则供货到货无法生成",
            )
    # 源仓可选：留空 = 到货时按「下单源仓 → 供应商仓（无则补建虚拟仓）」解析；
    # 给了就必须是本合同供应商的仓（与下单同口径，别家供应商的仓会把采购量记错人）。
    if payload.from_warehouse_id:
        await _assert_supplier_source_warehouse(
            db, payload.from_warehouse_id, contract.supplier_id, field="供应商发货仓")
    # 2026-11-08（核对 R-0250 同批）：到货仓此前完全自由，可以下单填我方仓、到货填客户仓，
    # 等于把「自购」悄悄改成「直供」（或反过来）——而匹配那关已经用下单仓校验过了，
    # 库存、成本归属、对账口径全跟着变，且事后无法从单据上看出来。
    # 界线：**货权不可改，具体仓位可改**。
    if payload.order_no:
        assert locked_order is not None, "order_no 已校验存在（上面 404）"
        # Low（2026-11-08）：历史单据的 deliver_to_warehouse_id 可能为 NULL，
        # 直接 int(None) 会 500；此时无从比对货权，跳过该守卫，只按到货仓校验。
        order_wh = None
        if locked_order.deliver_to_warehouse_id is not None:
            order_wh = await db.get(models.Warehouse, int(locked_order.deliver_to_warehouse_id))
        if order_wh is not None:
            same_owner = arr_wh.owner_type == order_wh.owner_type
            if same_owner and order_wh.owner_type == "customer":
                same_owner = arr_wh.owner_customer_id == order_wh.owner_customer_id
            if not same_owner:
                raise HTTPException(
                    status_code=400,
                    detail=f"实际到仓「{arr_wh.name}」与下单收货仓「{order_wh.name}」货权不同。"
                           "我方仓之间可以换仓；客户仓必须是同一客户。"
                           "要改货权请改下单仓，或到货入我方仓后走调拨",
                )
    arrival_no = await allocate_no(db, "AR", contract_no=contract.contract_no)
    data = payload.model_dump()
    arr = models.PurchaseArrival(
        contract_id=cid, created_by=current_user.id, arrival_no=arrival_no, **data,
        # P2b 双写：带 order_no 时直接写外键（上面已 FOR UPDATE 锁到那一行），
        # `order_no` 仍作为展示快照原样写入（决策 3）。
        purchase_order_id=(locked_order.id if (payload.order_no and locked_order is not None) else None),
    )
    db.add(arr)
    await db.execute(
        text("UPDATE purchase_items SET arrived_qty = round(CAST(arrived_qty + :q AS NUMERIC), 4) WHERE id = :iid"),
        {"q": payload.qty, "iid": item.id},
    )
    await db.flush()  # 取 arr.id（自动生成入库单要用）
    # 0108：到货与草稿入库单**同一事务** —— 「忘了点按钮」不再是一个可能的状态。
    # 生成失败（如仓库已停用）会连同到货一起回滚：错误在正确的位置暴露，而不是静默漏账。
    await wh_service.create_movement_from_purchase_arrival(db, arr, current_user.id)
    # v6：采购到货自动反推供货到货（同一事务；手工采购单在 helper 内跳过）。
    # 生成失败会随本次到货一起回滚，不会留下「到货已录、供货到货缺失」的半成品。
    await auto_reverse_supply_arrival(db, int(arr.id), current_user.id)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if sqlstate == "23505":
            raise HTTPException(status_code=400, detail="到货单号冲突，请重试")
        raise HTTPException(status_code=400, detail="数据不满足数据库约束，写入被拒绝，请检查填写内容后重试")
    await db.refresh(arr)
    ret = schemas.PurchaseArrivalRead.model_validate(arr)
    await _fill_arrival_unit(db, ret)
    await fill_creator(db, [ret])  # 回填操作账号（username），供前端展示
    await fill_warehouse_names(db, [ret])  # 0108：回填仓名（打印/列表直接用）
    await links.fill_live_docs(db, [ret], links.SOURCE_PURCHASE_ARRIVAL)  # 自动生成的入库单
    return ret


async def _fill_arrival_unit(db: AsyncSession, ret: schemas.PurchaseArrivalRead) -> None:
    """回填单位（= 物料码库存单位；终局 A 下这是唯一数量口径）。

    `unit` 是 schema-only 派生字段，漏回填时前端只显示数字没有单位，
    「3」到底是 3 箱还是 3 个只能靠记忆（2026-12-13 复核发现作废/改序列号响应漏过）。
    """
    item = await db.get(models.PurchaseItem, int(ret.item_id))
    if item is None:
        return
    mat = await db.get(models.Material, item.material_id)
    ret.unit = mat.unit if mat is not None else None


class _VoidArrivalResult(schemas.PurchaseArrivalRead):
    """作废采购到货结果：在单据之外明确回告「是否已冲销库存」（H2）。"""
    stock_reversed: bool = False
    stock_note: str = ""


@router.post("/{cid}/arrivals/{aid}/void", response_model=_VoidArrivalResult,
             summary="作废采购到货（回退 arrived_qty，单号永久占位；默认不冲销库存）")
async def void_arrival(
    cid: int,
    aid: int,
    payload: schemas.VoidRequest,
    reverse_stock: bool = Query(False, description="显式为 true 且具备 warehouse:post 时才冲销已过账库存并生成反向流水"),
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    """**作废**一条采购到货（R-0239）。与「删除」是两套机制，见 `app/doc_void.py`。

    守卫顺序（任一不满足 → 400/404/409，不作废）：
      1. 合同存在；到货行存在且属本合同（FOR UPDATE）；
      2. v4 §3.5：签收只是确认、不写库存 ⇒ 作废到货时签收记录**随之删除**（不再
         400 拦截「已签收不能作废」），避免「签收锁死到货」的死路。货权/库存变动由
         统一移动单承载，不在这个端点静默回滚。
      3. 明细行锁 + `arrived_qty >= qty` 才回退（不足 → 409 而非静默跳过）。

    H2（2026-11-08）库存冲销口径：**默认只作废业务单据，库存与流水保持不变**。
      仅当请求显式 `reverse_stock=true` **且**当前用户持有 `warehouse:post` 时，
      才调用 `void_movement_of_source` 冲销已过账库存并写反向流水；响应以
      `stock_reversed` / `stock_note` 明确回告是否冲销。不新增权限码、不改同步点。

    权限：`purchase:write` + 合同级 ACL（**不新增权限码** —— 作废是编辑语义，
    新增码会进前端勾选矩阵造成"可勾但不生效"，与 `payment:*` 已移除的口径一致）。

    幂等：`voided_at` 非空 ⇒ 直接返回当前行，**不再回退累加列**（否则重复调用会减两次）。
    """
    want_reverse = bool(reverse_stock)
    can_post = has_permission(current_user, "warehouse:post")
    stock_reversed = False
    stock_reverse_note = ""
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 锁序：到货行 → 明细行 → 编号登记行。与 create_arrival（下单行 → 明细行 → 编号）
    # 在「明细行」上相交，但两者不锁同一张主表，冲突面仅剩明细行本身。
    arr = await db.scalar(
        select(models.PurchaseArrival).where(
            models.PurchaseArrival.id == aid,
            models.PurchaseArrival.contract_id == cid,
        ).with_for_update()
    )
    if not arr:
        raise HTTPException(status_code=404, detail="记录不存在")

    if arr.voided_at is None:
        # v4 §3.5：签收只是确认、不写库存 ⇒ 到货作废时签收记录**随之删除**，
        # 避免「签收锁死到货」的死路（旧规则是 400 拦截）。
        signoffs = (await db.execute(
            select(models.PurchaseSignoff).where(models.PurchaseSignoff.arrival_id == aid)
        )).scalars().all()
        for sg in signoffs:
            await db.delete(sg)
        if signoffs:
            await db.flush()
        # 0108 双单强制一对一：自动生成的**草稿**入库单随源单一起作废（它没有库存影响，
        # 且用户从没做过「建这张单」的决定）；已过账的仍要拦 —— 否则会留下
        # 「到货作废、库存却已入账」的孤儿单据（库里没有指向业务单的 FK 能拦住）。
        await links.void_draft_live_doc(db, links.SOURCE_PURCHASE_ARRIVAL, aid, reason=payload.reason)
        await links.assert_no_live_doc(db, links.SOURCE_PURCHASE_ARRIVAL, aid)
        # H2：冲销统一移动单（供应商仓加回、目的仓扣回）默认**不执行** ——
        # 只有显式请求且持有 warehouse:post 时才回滚已过账库存并写反向流水；
        # 否则仅作废业务单据，库存与流水保持不变（业务单据状态与仓库状态解耦）。
        if want_reverse and can_post:
            rev = await wh_movement.void_movement_of_source(
                db, links.SOURCE_PURCHASE_ARRIVAL, aid, current_user.id, payload.reason
            )
            stock_reversed = rev is not None
            if not stock_reversed:
                stock_reverse_note = (
                    "该单据没有可冲销的已过账移动单（尚未生成或已作废），"
                    "库存与流水保持不变"
                )
        await db.scalar(
            select(models.PurchaseItem.id)
            .where(models.PurchaseItem.id == arr.item_id)
            .with_for_update()
        )
        # v6：采购到货已被自动反推消费 ⇒ 回退其派生的供货到货单与数量链。
        # 已移交 / 已计价由 helper 先查后拦抛 400（R-0239：下游未作废时拒绝），
        # 不静默级联作废用户创建的单据。与本次作废共享同一事务。
        await rollback_reverse_for_purchase_arrival(
            db, aid, current_user.id, payload.reason or "作废采购到货"
        )
        await revert_accum(
            db, table="purchase_items", column="arrived_qty",
            item_id=arr.item_id, delta=arr.qty, label="作废采购到货",
        )
        await mark_voided(db, arr, arr.arrival_no,
                      reason=payload.reason, actor_id=current_user.id)
        await db.commit()
        await db.refresh(arr)

    ret = schemas.PurchaseArrivalRead.model_validate(arr)
    await _fill_arrival_unit(db, ret)
    await fill_creator(db, [ret])
    stock_note = (
        "已按请求冲销库存并生成反向流水（warehouse:post 校验通过）"
        if stock_reversed else
        (stock_reverse_note if stock_reverse_note else
         ("请求冲销库存但缺少 warehouse:post 权限，业务单据已作废，库存与流水保持不变"
          if want_reverse and not can_post else
          "业务单据已作废，库存与流水保持不变（默认不自动冲销；如需冲销请显式传"
          " reverse_stock=true 并具备 warehouse:post）"))
    )
    return _VoidArrivalResult(
        **ret.model_dump(), stock_reversed=stock_reversed, stock_note=stock_note,
    )


@router.patch("/{cid}/arrivals/{aid}", response_model=schemas.PurchaseArrivalRead,
              summary="采购到货序列号查看/编辑")
async def update_arrival_serials(
    cid: int,
    aid: int,
    payload: schemas.SerialsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    """编辑采购到货的序列号（到货列表「序列号」列 → 查看/编辑）。

    服务端兜底校验与前端 chips 校验同口径：选填；填写时行数须等于到货数量、不得重复。

    ⚠️ **同步回填已建码的实物**：到货一创建就入库建码，而序列号常常是事后补录的
    （先收货、后抄机身号）。只改单据会变成「单据一套、实物一套」，故这里顺带把
    该到货生成的移动单所产出资产的 `vendor_serial` 按 id 顺序对齐。
    """
    if not await db.get(models.PurchaseContract, cid):
        raise HTTPException(status_code=404, detail="采购合同不存在")
    arr = await db.scalar(
        select(models.PurchaseArrival).where(
            models.PurchaseArrival.id == aid, models.PurchaseArrival.contract_id == cid
        ).with_for_update()
    )
    if not arr:
        raise HTTPException(status_code=404, detail="到货记录不存在")
    if arr.voided_at is not None:  # B4-13：作废是终态，不可再编辑
        raise HTTPException(status_code=400, detail="该到货单已作废，不可编辑")
    err = validate_serials(payload.serial_numbers, arr.qty)
    if err:
        raise HTTPException(status_code=400, detail=err)
    cleaned = clean_serials(payload.serial_numbers)
    arr.serial_numbers = cleaned

    mv = await wh_movement.movement_of_source(db, links.SOURCE_PURCHASE_ARRIVAL, arr.id)
    if mv is not None:
        p_item = await db.get(models.PurchaseItem, arr.item_id)
        if p_item is not None:
            await asset_service.sync_vendor_serials_for_doc(
                db, doc_type="movement", doc_id=int(mv.id),
                material_id=int(p_item.material_id),
                serials=split_serial_lines(cleaned),
            )
    await db.commit()
    await db.refresh(arr)
    ret = schemas.PurchaseArrivalRead.model_validate(arr)
    await _fill_arrival_unit(db, ret)
    await fill_creator(db, [ret])
    return ret


@router.get("/{cid}/arrivals", response_model=List[schemas.PurchaseArrivalRead],
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def list_arrivals(cid: int,
                        response: Response,
                        limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                        offset: int = Query(0, ge=0, description="偏移量"),
                        db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数；切片在富化前完成。"""
    arrs = await paginate(
        db,
        select(models.PurchaseArrival).where(models.PurchaseArrival.contract_id == cid)
        .order_by(models.PurchaseArrival.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    items = (
        {i.id: i for i in (await db.execute(
            select(models.PurchaseItem).where(models.PurchaseItem.id.in_({a.item_id for a in arrs}))
        )).scalars().all()}
        if arrs else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    out = []
    for a in arrs:
        arr = schemas.PurchaseArrivalRead.model_validate(a)
        it = items.get(a.item_id)
        arr.material_code = mats[it.material_id].code if it and it.material_id in mats else None
        arr.unit = mats[it.material_id].unit if it and it.material_id in mats else None
        out.append(arr)
    await fill_creator(db, out)  # 批量回填操作账号（username）
    await fill_warehouse_names(db, out)  # 0108：回填仓名（打印/列表直接用）
    await links.fill_live_docs(db, out, links.SOURCE_PURCHASE_ARRIVAL)  # 自动生成的入库单号/状态
    return out


# ------------------------- 签收（采购到货的签收跟踪；供货侧 TransferRecord 的镜像）-------------------------
