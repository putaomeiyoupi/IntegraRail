"""仓库 · 出库单（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from .. import asset_service, models, schemas, stock_reservation
from ..constants import ASSET_DELIVERED, ASSET_IN_STOCK, ASSET_SCRAPPED, DOC_DRAFT, DOC_POSTED, DOC_VOID
from ..database import get_db
from sqlalchemy import delete as sa_delete
from ..helpers import paginate
from ..numbering_alloc import allocate_no
from ..deps import get_current_user
from ..money import _d
from ..permissions import ADMIN_CODE, has_permission
from ..commissioning_perm import ACCESS_READ, build_project_acl_from_db
from ..inventory_actions import (
    lock_balances_sorted as _lock_balances_sorted,
    stock_in, stock_out,
)

from .warehouse import (
    _LIKE_ESCAPE, _POST, _READ, _WRITE,
    _ZERO, _assert_doc_follows_source, _assert_location_scope,
    _assert_materials, _assert_non_empty, _assert_outbound_customer, _assert_self_warehouse,
    _customer_default_warehouse, _ensure_balance_rows, _get_outbound, _get_warehouse,
    _lock_balance, _material_map, _name_map, _now,
 _q4,
    _recalc_totals, _sync_doc_assets, _validate_asset_picks,
    escape_like,
)

router = APIRouter()




async def _assert_project_node_for_outbound(
    db: AsyncSession, user: models.User, node_id: int | None, *, require_contract: bool,
) -> models.ProjectNode | None:
    """出库（项目领用）项目节点统一校验（WP5）：存在/启用/节点 ACL/合同。

    - 404 不存在；400 停用；403 节点 ACL 拒绝（admin 直通，未配置树默认开放）；
    - `require_contract=True`（project_out）时还要求节点带 `contract_id`（成本归集）。
    """
    if not node_id:
        if require_contract:
            raise HTTPException(400, "项目领用必须选择项目节点（它带出所属合同与客户）")
        return None
    node = await db.get(models.ProjectNode, int(node_id))
    if node is None:
        raise HTTPException(404, "项目节点不存在")
    if not node.is_active:
        raise HTTPException(400, "项目节点已停用，不能用于领用出库")
    if not has_permission(user, ADMIN_CODE):
        ctx = await build_project_acl_from_db(db)
        if not ctx.node_allowed(user.id, int(node.id), ACCESS_READ):
            raise HTTPException(403, "无权使用该项目节点（未获该节点/项目的读授权）")
    if require_contract and not node.contract_id:
        raise HTTPException(
            400,
            "该项目未关联供货合同：项目领用出库必须能归集成本。"
            "请先到「调试 → 项目树」为项目根补挂合同，再回来领用（可先存草稿）",
        )
    return node


# ============================== 出库单 ==============================
async def _outbound_read(db: AsyncSession, o: models.WhOutboundOrder, *, with_items: bool = True) -> schemas.OutboundRead:
    item = schemas.OutboundRead.model_validate(o)
    wh = await db.get(models.Warehouse, o.warehouse_id)
    item.warehouse_name = wh.name if wh else None
    if o.to_customer_id:
        c = await db.get(models.Customer, o.to_customer_id)
        item.to_customer_name = c.name if c else None
    if o.project_node_id:
        node = await db.get(models.ProjectNode, o.project_node_id)
        item.project_node_name = node.name if node else None
    if o.posted_by:
        u = await db.get(models.User, o.posted_by)
        item.posted_by_name = u.full_name if u else None
    if with_items:
        rows = (await db.execute(
            select(models.WhOutboundItem).where(models.WhOutboundItem.order_id == o.id)
            .order_by(models.WhOutboundItem.row_no, models.WhOutboundItem.id)
        )).scalars().all()
        mats = await _material_map(db, (r.material_id for r in rows))
        locs = await _name_map(db, models.WarehouseLocation, (r.location_id for r in rows), attr="code")
        # 一物一码行已绑的件（2026-12-10）：草稿再编辑要靠它回填，否则一保存就被判「只选了 0 件」。
        # 一次 IN 查完（按 doc_item_id 归并），不为每行单发一条。
        binds = (await db.execute(
            select(models.WhDocAsset.doc_item_id, models.WhDocAsset.asset_id)
            .where(models.WhDocAsset.doc_type == "outbound",
                   models.WhDocAsset.doc_id == int(o.id))
            .order_by(models.WhDocAsset.asset_id)
        )).all()
        assets_by_item: dict[int, list[int]] = {}
        for did, aid in binds:
            if did is not None:
                assets_by_item.setdefault(int(did), []).append(int(aid))
        item.items = []
        for r in rows:
            m = mats.get(int(r.material_id))
            item.items.append(schemas.OutboundItemRead(
                id=r.id, row_no=r.row_no, material_id=r.material_id,
                material_code=m.code if m else None, material_name=m.name if m else None,
                unit=m.unit if m else None,
                location_id=r.location_id, location_code=locs.get(int(r.location_id)) if r.location_id else None,
                qty=float(_d(r.qty)), unit_cost=float(_d(r.unit_cost)), amount=float(_d(r.amount)),
                remark=r.remark, asset_ids=assets_by_item.get(int(r.id), []),
            ))
    return item


@router.get("/outbound", response_model=List[schemas.OutboundRead], dependencies=[Depends(_READ)])
async def list_outbound(
    response: Response,
    warehouse_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    biz_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.WhOutboundOrder).order_by(models.WhOutboundOrder.id.desc())
    if warehouse_id:
        stmt = stmt.where(models.WhOutboundOrder.warehouse_id == warehouse_id)
    if status:
        stmt = stmt.where(models.WhOutboundOrder.status == status)
    if biz_type:
        stmt = stmt.where(models.WhOutboundOrder.biz_type == biz_type)
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.WhOutboundOrder.order_no.ilike(kw, escape=_LIKE_ESCAPE),
                             models.WhOutboundOrder.recipient.ilike(kw, escape=_LIKE_ESCAPE)))
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset, capacity_name="wh_outbound")
    wh = await _name_map(db, models.Warehouse, (o.warehouse_id for o in rows))
    usr = await _name_map(db, models.User, (o.posted_by for o in rows), attr="full_name")
    nodes = await _name_map(db, models.ProjectNode, (o.project_node_id for o in rows))
    # R-0263：列表也要显示「发给哪个客户」—— 原先只有详情 `_outbound_read` 填了这个字段，
    # 列表直接 model_validate(o) ⇒ `to_customer_name` 恒为 None，前端那列永远不出现。
    custs = await _name_map(db, models.Customer, (o.to_customer_id for o in rows))
    out = []
    for o in rows:
        it = schemas.OutboundRead.model_validate(o)
        it.warehouse_name = wh.get(int(o.warehouse_id))
        it.posted_by_name = usr.get(int(o.posted_by)) if o.posted_by else None
        it.project_node_name = nodes.get(int(o.project_node_id)) if o.project_node_id else None
        it.to_customer_name = custs.get(int(o.to_customer_id)) if o.to_customer_id else None
        out.append(it)
    return out



async def _collect_outbound_pairs(
    db: AsyncSession, order: models.WhOutboundOrder, wh: models.Warehouse,
    rows, objs, node,
) -> list[tuple[int, Optional[int], int]]:
    """逐行校验一物一码选件并构建 (doc_item_id, asset_id) 关联对（创建与改单共用，B5-23）。"""
    pairs: list[tuple[int, Optional[int], int]] = []
    for row, item in zip(rows, objs):
        picked = await _validate_asset_picks(
            db, warehouse_id=wh.id, material_id=row.material_id,
            qty=_q4(_d(row.qty)), asset_ids=row.asset_ids, doc_label=order.order_no,
        )
        if order.biz_type == "sale_out":
            bound = next((a for a in picked if a.contract_id), None)
            if bound is not None:
                raise HTTPException(
                    400,
                    f"实物码 {bound.asset_code} 入库时已绑定供货合同（#{bound.contract_id}），"
                    "不能走销售出库：请到「供货合同 → 移交」发货，否则供货移交量与计价会漏记",
                )
        if order.biz_type == "project_out" and node is not None:
            want = node.contract_id
            bad = next((a for a in picked if a.contract_id and
                        (not want or int(a.contract_id) != int(want))), None)
            if bad is not None:
                raise HTTPException(
                    400,
                    f"实物码 {bad.asset_code} 已归属供货合同 #{bad.contract_id}，"
                    f"不能用于本项目（合同 {('#' + str(want)) if want else '未关联'}）："
                    "请先调整归属，或改从对应合同的项目领用",
                )
        pairs.extend((int(item.id), int(a.id), 0) for a in picked)
    return pairs


@router.post("/outbound", response_model=schemas.OutboundRead, dependencies=[Depends(_WRITE)])
async def create_outbound(payload: schemas.OutboundCreate, db: AsyncSession = Depends(get_db),
                          user: models.User = Depends(get_current_user)):
    wh = await _get_warehouse(db, payload.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "手工出库")
    _assert_non_empty(payload.items)
    await _assert_materials(db, (i.material_id for i in payload.items))
    await _assert_location_scope(db, wh, [(payload.warehouse_id, i.location_id) for i in payload.items])
    # R-0291 P3-B：项目领用必须选项目节点 —— 节点带出合同/客户，资产才能归集；
    #   WP5：存在/启用/节点 ACL/合同统一由 helper 校验（纯仓库岗也可用）。
    node = await _assert_project_node_for_outbound(
        db, user, payload.project_node_id,
        require_contract=(payload.biz_type == "project_out"),
    )
    await _assert_outbound_customer(db, wh, payload.to_customer_id)
    # R-0263：**自有仓**销售出库必须指明客户 —— 否则货出了账，客户处既没有库存也没有交付记录。
    # ⚠️ 非自有仓（客户仓/供应商仓）的 sale_out 不适用本规则：那里的"客户/供应商"由
    #    `warehouses.owner_*` 唯一确定，单据上再填客户会被 `_assert_outbound_customer` 拦掉。
    if (payload.biz_type == "sale_out" and not payload.to_customer_id
            and wh.owner_type == models.OWNER_SELF):
        raise HTTPException(
            400,
            "销售出库必须选择客户（过账时按客户仓入账、货权转移）；"
            "内部领用请选「项目领用」，报废请选「报废出库」",
        )
    order = models.WhOutboundOrder(
        order_no=await allocate_no(db, "WO"),
        warehouse_id=payload.warehouse_id, biz_type=payload.biz_type,
        recipient=payload.recipient, project_node_id=payload.project_node_id,
        source_type=payload.source_type, source_id=payload.source_id, source_no=payload.source_no,
        delivery_address=payload.delivery_address, to_customer_id=payload.to_customer_id,
        status=DOC_DRAFT, total_qty=_ZERO, total_amount=_ZERO,
        applicant_id=user.id, created_by=user.id, remark=payload.remark,
    )
    db.add(order)
    await db.flush()
    objs = []
    for idx, row in enumerate(payload.items, start=1):
        objs.append(models.WhOutboundItem(
            order_id=order.id, row_no=idx, material_id=row.material_id, location_id=row.location_id,
            qty=_q4(_d(row.qty)), remark=row.remark,
        ))
    db.add_all(objs)
    await db.flush()   # 拿 item.id 才能挂 wh_doc_assets
    pairs = await _collect_outbound_pairs(db, order, wh, payload.items, objs, node)
    await _sync_doc_assets(db, doc_type="outbound", doc_id=order.id, pairs=pairs)
    _recalc_totals(order, objs)
    await db.commit()
    await db.refresh(order)
    return await _outbound_read(db, order)


@router.get("/outbound/{oid}", response_model=schemas.OutboundRead, dependencies=[Depends(_READ)])
async def get_outbound(oid: int, db: AsyncSession = Depends(get_db)):
    return await _outbound_read(db, await _get_outbound(db, oid))


@router.patch("/outbound/{oid}", response_model=schemas.OutboundRead, dependencies=[Depends(_WRITE)])
async def update_outbound(oid: int, payload: schemas.OutboundUpdate, db: AsyncSession = Depends(get_db),
                          user: models.User = Depends(get_current_user)):
    # M8：带 FOR UPDATE 读取并在锁后二次断言草稿态，避免并发改写已过账单据的明细
    order = (await db.execute(
        select(models.WhOutboundOrder).where(models.WhOutboundOrder.id == oid).with_for_update()
    )).scalar_one_or_none()
    if order is None:
        raise HTTPException(404, "出库单不存在")
    if order.status != DOC_DRAFT:
        raise HTTPException(400, "只有草稿状态的出库单可以修改")
    data = payload.model_dump(exclude_unset=True)
    # 草稿可改仓（同入库单）：改到客户仓时 to_customer_id 必须为空，故先解析仓再校验客户
    new_wh = None
    if data.get("warehouse_id") and data["warehouse_id"] != order.warehouse_id:
        new_wh = await _get_warehouse(db, data["warehouse_id"], must_active=True)
    wh = new_wh or await _get_warehouse(db, order.warehouse_id)
    _assert_self_warehouse(wh, "手工出库")
    # H7：改仓后必须按「最终生效仓 + 最终生效客户」重跑客户字段规则。
    # 只改仓、不带客户字段时旧代码会跳过校验 ⇒ 自有仓已选客户的草稿改成客户仓后能保存，
    # 过账就成了同仓先扣后加。库位归属由下面 items / new_wh 两个分支的
    # _assert_location_scope 用 wh.id 重校验，改仓路径均覆盖。
    if new_wh is not None or "to_customer_id" in data:
        await _assert_outbound_customer(db, wh, data.get("to_customer_id", order.to_customer_id))
    # WP5：改项目节点（或项目领用单改其它字段）时统一复核 存在/启用/节点 ACL/合同
    if order.biz_type == "project_out" or "project_node_id" in data:
        await _assert_project_node_for_outbound(
            db, user, data.get("project_node_id", order.project_node_id),
            require_contract=(order.biz_type == "project_out"),
        )
    for k in ("recipient", "project_node_id", "delivery_address", "to_customer_id", "remark"):
        if k in data:
            setattr(order, k, data[k])
    items = data.get("items")
    if items is not None:
        rows = [schemas.OutboundItemIn(**x) for x in items]
        _assert_non_empty(rows)
        if order.source_id:
            cur = (await db.execute(
                select(models.WhOutboundItem).where(models.WhOutboundItem.order_id == oid)
            )).scalars().all()
            old_sig = sorted((int(i.material_id), str(_q4(i.qty))) for i in cur)
            new_sig = sorted((int(r.material_id), str(_q4(_d(r.qty)))) for r in rows)
            if old_sig != new_sig:
                raise HTTPException(
                    400,
                    "该出库单由业务单据自动生成：物料与数量必须与来源一致，不能修改；"
                    "可调整仓库、库位与备注，整笔变化请作废来源单据后重录",
                )
        await _assert_materials(db, [r.material_id for r in rows])
        await _assert_location_scope(db, wh, [(wh.id, r.location_id) for r in rows])
        await db.execute(sa_delete(models.WhOutboundItem).where(models.WhOutboundItem.order_id == oid))
        objs = []
        for idx, row in enumerate(rows, start=1):
            objs.append(models.WhOutboundItem(
                order_id=oid, row_no=idx, material_id=row.material_id, location_id=row.location_id,
                qty=_q4(_d(row.qty)), remark=row.remark,
            ))
        db.add_all(objs)
        await db.flush()   # 拿新 item.id 才能挂 wh_doc_assets（B5-23）
        # B5-23：重传明细后按创建同款流程校验实物码并重建单据↔资产关联
        #   （_sync_doc_assets 按 doc_id 全删再插，旧 item 的关联一并清掉）——
        #   否则过账时按 doc_item_id 找不到件（400），且 wh_doc_assets 留旧 item_id 孤儿。
        node = (await db.get(models.ProjectNode, int(order.project_node_id))
                if order.project_node_id else None)
        pairs = await _collect_outbound_pairs(db, order, wh, rows, objs, node)
        await _sync_doc_assets(db, doc_type="outbound", doc_id=oid, pairs=pairs)
        _recalc_totals(order, objs)
    elif new_wh is not None:
        existing = (await db.execute(
            select(models.WhOutboundItem).where(models.WhOutboundItem.order_id == oid)
        )).scalars().all()
        await _assert_location_scope(db, wh, [(wh.id, i.location_id) for i in existing])
    if new_wh is not None:
        order.warehouse_id = new_wh.id
    await db.commit()
    await db.refresh(order)
    return await _outbound_read(db, order)



async def _precheck_outbound_quantities(db, order, wh, items, names) -> None:
    """数量物料出库前置校验（预留占用 / 外部仓余额不足的指路文案；一物一码看资产台账）。"""
    for it in items:
        mat = await db.get(models.Material, int(it.material_id))
        if mat is not None and (mat.tracking_mode or "quantity") == "serial":
            continue   # 一物一码真源是资产台账，库存校验在过账时逐件做
        qty = _q4(it.qty)
        if wh.owner_type == models.OWNER_SELF:
            # v7 P3：数量物料被供货承诺预留的部分不可被其它出库吃掉
            avail = await stock_reservation.available_qty(
                db, int(it.material_id), int(order.warehouse_id)
            )
            if avail + _ZERO < qty:
                raise HTTPException(
                    400,
                    f"可用库存不足：{names.get(int(it.material_id), '物料')} 需出 {qty}，"
                    f"扣除供货预留后仅 {avail}；如确需出库请先处理对应供货到货/移交",
                )
        elif wh.owner_type != "supplier":
            bal = await _lock_balance(db, order.warehouse_id, it.material_id, it.location_id)
            if _d(bal.qty) < qty:
                # 非自有仓没有余额时，_apply_out 只会说「库存不足」，使用者看不出是「仓选错了」还是「真的没货」。
                # 这里换成能指路的文案（v4：客户仓库存 = 客户库存，没有寄售；入库一律走移动单）。
                raise HTTPException(
                    400,
                    f"「{wh.name}」没有可用库存：{names.get(int(it.material_id), '物料')} "
                    f"当前 {float(_d(bal.qty)):g}，本次需出 {float(qty):g}。"
                    f"该仓不属于我方；客户仓库存为客户库存，若需出库请确认采购直供/供货移交是否已入库，"
                    f"或检查目的仓是否选错",
                )


async def _outbound_serial_plan(db, order, it, mat, cwh, node, contract):
    """一物一码出库行：取本行绑定的件并校验；返回 (件列表, 统一出库的资产变更 attrs)。"""
    picked = list((await db.execute(
        select(models.InventoryAsset)
        .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
        .where(
            models.WhDocAsset.doc_type == "outbound",
            models.WhDocAsset.doc_id == order.id,
            models.WhDocAsset.doc_item_id == it.id,
        )
    )).scalars().all())
    n = int(_d(it.qty))
    if len(picked) != n:
        raise HTTPException(
            400,
            f"物资「{mat.name}」数量 {n}，但只关联了 {len(picked)} 件；"
            "一物一码物料必须逐件指定",
        )
    for a in picked:
        if a.status != ASSET_IN_STOCK:
            raise HTTPException(409, f"资产 {a.asset_code} 当前状态为 {a.status}，不能出库")
        if a.warehouse_id is None or int(a.warehouse_id) != int(order.warehouse_id):
            raise HTTPException(409, f"资产 {a.asset_code} 不在本仓，不能过账")
        # v7 不变量：已绑合同的码必须有供货到货记录（历史“绑而无到货”在出库/领用前拦住）
        await asset_service.assert_asset_has_supply_arrival(db, a)
    attrs = {
        "outbound_doc_type": "outbound", "outbound_doc_id": int(order.id),
        "outbound_at": _now(),
    }
    if order.biz_type == "scrap_out":
        attrs["status"] = ASSET_SCRAPPED
        return picked, attrs
    attrs["status"] = ASSET_DELIVERED
    if order.biz_type == "sale_out":
        attrs["customer_id"] = order.to_customer_id
        attrs["warehouse_id"] = int(cwh.id) if cwh is not None else None
    elif order.biz_type == "project_out":
        attrs["project_node_id"] = order.project_node_id
        if node is not None:
            # 无合同项目（内部研发/改造/维保）只落项目节点：客户与合同快照留空，这是事实而非缺数据
            attrs["contract_id"] = node.contract_id
            attrs["customer_id"] = contract.customer_id if contract else None
        attrs["warehouse_id"] = None
        attrs["location_id"] = None
    else:
        attrs["warehouse_id"] = None
        attrs["location_id"] = None
    return picked, attrs


async def _post_outbound_item(db, *, order, it, wh, user, cwh, node, contract, biz_type):
    """过账单行：自有仓出库（统一动作）+ 指定客户时的客户仓入库/货权事件（统一动作）。"""
    mat = await db.get(models.Material, int(it.material_id))
    serial = mat is not None and (mat.tracking_mode or "quantity") == "serial"
    picked, attrs = ([], None)
    if serial:
        picked, attrs = await _outbound_serial_plan(db, order, it, mat, cwh, node, contract)
    res = await stock_out(
        db, warehouse=wh, location_id=it.location_id, material_id=int(it.material_id),
        qty=_q4(it.qty), biz_type=biz_type, doc_type="outbound", doc_id=order.id,
        doc_no=order.order_no, doc_item_id=it.id, user_id=user.id,
        remark=f"出库单 {order.order_no} 过账",
        assets=picked or None, asset_attrs=attrs,
    )
    if cwh is not None:
        await stock_in(
            db, warehouse=cwh, location_id=None, material_id=int(it.material_id),
            qty=_q4(it.qty), amount=res.amount, unit_cost=res.unit_cost, biz_type="in_sale",
            doc_type="outbound", doc_id=order.id, doc_no=order.order_no, doc_item_id=it.id,
            user_id=user.id,
            remark=f"出库单 {order.order_no} 直发客户，货权转入「{cwh.name}」",
        )
    return res


@router.post("/outbound/{oid}/post", response_model=schemas.OutboundRead, dependencies=[Depends(_POST)])
async def post_outbound(oid: int, db: AsyncSession = Depends(get_db),
                        user: models.User = Depends(get_current_user)):
    """过账（R-0261：闸门 = ``warehouse:post``，与制单的 ``warehouse:write`` 分离）。"""
    order = await db.get(models.WhOutboundOrder, oid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "出库单不存在")
    if order.status != DOC_DRAFT:
        raise HTTPException(400, f"当前状态（{order.status}）不能过账")
    items = (await db.execute(
        select(models.WhOutboundItem).where(models.WhOutboundItem.order_id == oid)
        .order_by(models.WhOutboundItem.row_no, models.WhOutboundItem.id)
    )).scalars().all()
    _assert_non_empty(items, "出库明细")
    wh = await _get_warehouse(db, order.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "手工出库")
    # 项目领用：草稿建好后合同可能被清空、节点可能停用/收回 ACL ⇒ 过账前统一复核
    #   （WP5：存在/启用/节点 ACL/合同，与建单同源）。
    if order.biz_type == "project_out" or order.project_node_id:
        await _assert_project_node_for_outbound(
            db, user, order.project_node_id,
            require_contract=(order.biz_type == "project_out"),
        )
    # R-0263：本规则上线前建的 sale_out 草稿可能没填客户 —— 过账前拦下，别让货权凭空消失
    if (order.biz_type == "sale_out" and not order.to_customer_id
            and wh.owner_type == models.OWNER_SELF):
        raise HTTPException(
            400,
            "销售出库未选择客户：请先编辑草稿补上客户（过账时要把货权转入该客户的客户仓），"
            "或把业务类型改成「项目领用 / 报废出库」",
        )
    await _assert_materials(db, (i.material_id for i in items))
    await _assert_location_scope(db, wh, [(order.warehouse_id, i.location_id) for i in items])

    # 销售出库（非合同）：草稿建好后码的合同归属可能被改（例如补录了供货合同）⇒ 过账前复核。
    if order.biz_type == "project_out" and order.project_node_id:
        _node = await db.get(models.ProjectNode, int(order.project_node_id))
        _want = _node.contract_id if _node is not None else None
        cond = (
            models.InventoryAsset.contract_id.is_not(None)
            if not _want
            else (models.InventoryAsset.contract_id.is_not(None)
                  & (models.InventoryAsset.contract_id != int(_want)))
        )
        bad_no = await db.scalar(
            select(models.InventoryAsset.asset_code)
            .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
            .where(
                models.WhDocAsset.doc_type == "outbound",
                models.WhDocAsset.doc_id == order.id,
                cond,
            )
            .limit(1)
        )
        if bad_no:
            raise HTTPException(
                400,
                f"实物码 {bad_no} 的供货合同归属与本项目不一致："
                "请先调整归属，或改从对应合同的项目领用后再过账",
            )
    if order.biz_type == "sale_out":
        bound_no = await db.scalar(
            select(models.InventoryAsset.asset_code)
            .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
            .where(
                models.WhDocAsset.doc_type == "outbound",
                models.WhDocAsset.doc_id == order.id,
                models.InventoryAsset.contract_id.is_not(None),
            )
            .limit(1)
        )
        if bound_no:
            raise HTTPException(
                400,
                f"实物码 {bound_no} 已绑定供货合同：销售出库只能发非合同货，"
                "请作废本单并改走「供货合同 → 移交」",
            )

    await _ensure_balance_rows(db, order.warehouse_id, [(i.material_id, i.location_id) for i in items])
    # M3：按 (warehouse_id, material_id, location_id) 排序预锁，防并发交叉单死锁
    await _lock_balances_sorted(
        db, [(order.warehouse_id, int(i.material_id), i.location_id) for i in items]
    )
    names = {int(k): v.name for k, v in (await _material_map(db, [i.material_id for i in items])).items()}
    await _precheck_outbound_quantities(db, order, wh, items, names)
    cwh = None
    if order.to_customer_id:
        # H7：货权转移只允许「自有仓 → 客户仓」。客户仓/供应商仓带客户时不得凭空
        # 在两个客户仓之间搬运货权（movement_legs 只查 doc_type='movement'，现有对账查不出来）。
        if wh.owner_type != models.OWNER_SELF:
            raise HTTPException(
                400,
                f"货权转移只允许从自有仓出库：「{wh.name}」不是自有仓，"
                f"不能把货权转入客户仓（客户仓出库请留空客户字段）",
            )
        cwh = await _customer_default_warehouse(db, int(order.to_customer_id))
        await _ensure_balance_rows(db, int(cwh.id), [(it.material_id, None) for it in items])
        # M3：货权转移同样按 key 排序预锁客户仓库存行
        await _lock_balances_sorted(
            db, [(int(cwh.id), int(it.material_id), None) for it in items]
        )
    biz_map = {"project_out": "out_project", "sale_out": "out_sale",
               "scrap_out": "out_scrap", "other_out": "out_other"}
    node = await db.get(models.ProjectNode, int(order.project_node_id)) if order.project_node_id else None
    contract = (await db.get(models.SupplyContract, int(node.contract_id))
                if node is not None and node.contract_id else None)
    for it in items:
        res = await _post_outbound_item(
            db, order=order, it=it, wh=wh, user=user, cwh=cwh, node=node, contract=contract,
            biz_type=biz_map.get(order.biz_type, "out_other"),
        )
        it.unit_cost = res.unit_cost
        it.amount = res.amount

    order.status = DOC_POSTED
    order.posted_by = user.id
    order.posted_at = _now()
    _recalc_totals(order, items)
    await db.commit()
    await db.refresh(order)
    return await _outbound_read(db, order)


@router.post("/outbound/{oid}/void", response_model=schemas.OutboundRead, dependencies=[Depends(_WRITE)])
async def void_outbound(oid: int, payload: Optional[dict] = None,
                        db: AsyncSession = Depends(get_db)):
    """作废：**仅草稿**。

    已过账的出库单不可撤销：退货 / 返修走反向入库；录错了也用反向单据冲抵后重录 ——
    盘点调整只处理账实差异，不是纠错手段。
    """
    order = await db.get(models.WhOutboundOrder, oid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "出库单不存在")
    if order.status == DOC_VOID:
        raise HTTPException(400, "该单已作废")
    if order.status != DOC_DRAFT:
        raise HTTPException(
            400,
            "只有草稿可以作废；已过账的出库单不可撤销 —— "
            "退货/返修请开反向入库单；录错了同样用反向单据冲抵后重新录入"
            "（盘点只处理账实差异，不用于纠正录错）",
        )
    _assert_doc_follows_source(order, "出库单")
    order.status = DOC_VOID
    order.voided_at = _now()
    order.void_reason = (payload or {}).get("reason")
    await db.commit()
    await db.refresh(order)
    return await _outbound_read(db, order)


@router.delete("/outbound/{oid}", dependencies=[Depends(_WRITE)])
async def delete_outbound(oid: int, db: AsyncSession = Depends(get_db)):
    order = await _get_outbound(db, oid)
    if order.status != DOC_DRAFT:
        raise HTTPException(400, "只有草稿可以删除；已过账不能作废或删除，请用反向单据冲抵后重新录入")
    _assert_doc_follows_source(order, "出库单")
    # B5-32：多态关联无外键不级联 —— 删草稿单必须同步清 wh_doc_assets，否则留孤儿（资产详情多一条空单号）
    await db.execute(sa_delete(models.WhDocAsset).where(
        models.WhDocAsset.doc_type == "outbound", models.WhDocAsset.doc_id == oid))
    await db.delete(order)
    await db.commit()
    return {"ok": True}


