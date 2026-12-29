"""供货 · 下单与到货（R-0336 4B：从 supply.py 按域拆出）。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy import func, select, text, update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from pydantic import ValidationError

from ..config import MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES, MAX_UPLOAD_TOTAL_BYTES
from ..constants import (
    ASSET_IN_STOCK, CLEAN_DONE, FULFILLMENT_PENDING, FULFILLMENT_PURCHASE, FULFILLMENT_STOCK,
)
from .. import supply_order_sources as order_sources, supply_sku_conversion, supply_stock_arrival
from ..database import get_db
from ..deps import get_current_user
from ..contract_rules import ensure_contract_open_by_id
from .. import models, schemas, number_checks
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
from ..helpers import fill_creator, fill_warehouse_names, paginate, require_warehouse
from .. import warehouse_links as links
from .. import warehouse_service as wh_service
from .. import warehouse_movement as wh_movement
from .. import asset_service, attachment_store, stock_reservation
from ..ingest import worker as ingest_worker
from ..arrival_reverse_db import release_sources_for_shipment  # v6：作废自动到货单时释放来源
from ..storage import (
    storage_key_for_content,
    sha256_hex,
    delete_by_key,
    open_bytes,
    save_bytes,
    exists as storage_exists,
    _ext_of,
)
from ..archive_tags import source_tag_for
from ..system_trees import resolve_attachment_biz_tags
from ..number_checks import supply_arrive_guard, purchase_order_guard, expected_date_guard
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）

from .supply import (
    logger,
)

router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])


@router.get("/{cid}/orders", response_model=List[schemas.SupplyOrderOption],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_orders(response: Response,
                      cid: int,
                      item_id: Optional[int] = None,
                      limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                      offset: int = Query(0, ge=0, description="偏移量"),
                      db: AsyncSession = Depends(get_db)):
    """某合同（可指定物资）的下单单号列表，含每个下单单号的剩余未到货数量。

    S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数（切片在剩余量聚合前完成）。
    """
    from collections import defaultdict
    cond = [models.SupplyShipment.contract_id == cid, models.SupplyShipment.kind == "order"]
    if item_id is not None:
        cond.append(models.SupplyShipment.item_id == item_id)
    orders = await paginate(db, select(models.SupplyShipment).where(*cond),
                            response=response, limit=limit, offset=offset)
    # 该合同下所有到货，按 parent_shipment_id 汇总**有效**到货数量。
    # ⚠️ 两个口径必须与 `supply_arrive_guard` 逐字一致，否则页面上「剩余 Y」大于后端
    #    实际允许量（用户按提示填数却被 400）：
    #    ① 按 **id** 而非 `order_no` 聚合 —— 单号只是展示快照；
    #    ② 排除**作废行** —— 作废后行仍在表里，算进来会让剩余量永远偏小。
    arrives = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.contract_id == cid,
            models.SupplyShipment.kind == "arrive",
            models.SupplyShipment.voided_at.is_(None),
        )
    )).scalars().all()
    sums: "defaultdict[int, Decimal]" = defaultdict(lambda: Decimal(0))
    for a in arrives:
        if a.parent_shipment_id:
            _pid = int(a.parent_shipment_id)
            sums[_pid] = round(sums[_pid] + a.qty, 4)
    # v6 复核补强：标出哪些下单已联动采购。前端据此把「纯供货手工到货」的下拉
    # 只留未联动的单；已联动的到货由采购到货自动反推，人工入口一律 400。
    linked_ids = {
        int(x) for x in (await db.execute(
            select(models.PurchaseOrder.supply_shipment_id).where(
                models.PurchaseOrder.supply_shipment_id.in_([int(o.id) for o in orders]),
                models.PurchaseOrder.voided_at.is_(None),
            )
        )).scalars().all() if x is not None
    } if orders else set()
    out = []
    for o in orders:
        arrived = sums.get(int(o.id), Decimal(0))
        out.append(schemas.SupplyOrderOption(
            id=o.id, shipment_no=o.shipment_no, item_id=o.item_id, qty=o.qty,
            arrived_qty=float(arrived), remaining=round(o.qty - arrived, 4),
            linked_purchase=int(o.id) in linked_ids,
        ))
    return out


def _ensure_purchase_write(
    user: models.User,
    perms_map: dict,
    purchase_contract_id: int,
) -> None:
    """跨合同联动写采购侧之前，校验当前用户在目标采购合同上拥有 effective ``purchase:write``。

    ``create_shipment`` 接口本身只校验了供货合同的 ``supply:write``，但联动会跨合同写入
    目标采购合同的 ``purchase_orders`` / ``purchase_items`` / ``purchase_arrivals`` /
    联动采购单。若不校验目标采购合同，拥有 ``supply:write`` 但无
    ``purchase:write`` 的用户可借此向任意采购合同注入数据，绕过采购合同级 ACL。

    合并语义与全项目一致：``effective = (全局 ∪ grant) − deny``；super-admin（``user:manage``）
    直通，不受该检查拦截（运维/排障不被合同级拦截）。
    """
    is_super = has_permission(user, ADMIN_CODE)
    effective = effective_contract_codes(
        user.permissions or [], perms_map, ContractType.PURCHASE,
        purchase_contract_id, is_super_admin=is_super,
    )
    if "purchase:write" not in effective:
        raise HTTPException(
            status_code=403,
            detail=contract_write_denied_detail(
                effective, ContractType.PURCHASE, purchase_contract_id,
                "purchase:write", action="跨合同联动写采购单",
            ),
        )


async def _sync_linked_purchase_orders(
    db: AsyncSession,
    ship: models.SupplyShipment,
    new_expected_date,
    current_user: models.User,
    perms_map: dict,
) -> None:
    """供货单改 expected_date 时，把它同步给仍处于派生状态的联动采购单（方案 D）。

    只同步「从未被单独编辑过」的采购单（``expected_date_edited_at IS NULL``）。已被单独
    编辑过的采购单不再同步：那一刻起它就是独立单据，一次编辑静默改两份独立数据正是
    ``schemas/logistics.py::ShipmentUpdate`` 当初要避免的事。

    定位联动关系走 ``auto_ship`` 供需匹配行（``purchase_order_id``），与
    ``create_shipment`` 写⑤、``delete_order`` 守卫 3 同源 —— 不能靠 ``supply_contract_no``
    反查：同一供货合同可多次联动，按合同号会张冠李戴到别的单。

    跨合同 ACL：这里改的是目标采购合同的数据，必须校验该合同 effective ``purchase:write``
    （与 create_shipment 的联动写同口径）。**不静默跳过** —— 宁可整次编辑失败，也不留下
    「供货侧改了、采购侧没改」的静默不一致。
    """
    # P2d-1a：联动关系优先按新外键取；没有时回退匹配行（历史单，P2d-2 删）
    orders = (
        await db.execute(
            select(models.PurchaseOrder).where(
                models.PurchaseOrder.supply_shipment_id == ship.id,
                models.PurchaseOrder.voided_at.is_(None),
            )
        )
    ).scalars().all()
    if not orders:
        # P2d-2：匹配表已删；无联动采购单即无可同步的供货到货
        return
    pending = [o for o in orders if o.expected_date_edited_at is None]
    if not pending:
        return
    for o in pending:
        # 同步会改写目标采购合同的数据，须先过该合同的 ACL
        _ensure_purchase_write(current_user, perms_map, o.contract_id)
        # 用**采购单自己的** order_date 复核下界，而不是沿用供货单的：两者理论上相等
        # （联动时 order_date = shipment_date），但供货单日期事后可能被单独改过，
        # 不能假设它们永远一致 —— 否则会被 DB CHECK（ck_purchase_orders_expected_ge_order）
        # 打成 500，错误信息还是 SQL 原文。
        expected_date_guard(o.order_date, new_expected_date)
        o.expected_date = new_expected_date


def _payload_purchase_ids(payload: schemas.SupplyShipmentCreate) -> List[int]:
    """下单 payload 的采购明细 id（新分配明细优先；兼容旧 purchase_item_ids / purchase_item_id）。"""
    if payload.purchase_allocations is not None:
        return [int(a.purchase_item_id) for a in payload.purchase_allocations]
    if payload.purchase_item_ids:
        return [int(x) for x in payload.purchase_item_ids]
    return [int(payload.purchase_item_id)] if payload.purchase_item_id else []


def _qty_text(v) -> str:
    """数量文案：去掉无意义的尾随 0（错误提示用）。"""
    s = format(Decimal(str(v or 0)).quantize(Decimal("0.0001")), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _shipment_qty_columns(kind: str, fulfillment: Optional[str]) -> tuple[str, ...]:
    """供货单据数量累计/回退的**同一份口径**（H5，2026-11-08；v7 收口）。

    - ``arrive``：只涉及 ``arrived_qty``（到货事实，含采购到货自动反推与「从库存到货」）；
    - 任意 ``order``（含 ``fulfillment=stock``）：只涉及 ``delivered_qty``。

    v7 §5.2（2026-12-15 收口）：库存销售并入「从库存到货」，下单不再预记可售量，
    实际到货由 `supply_stock_arrival.create_stock_arrival` 同额累加 ``arrived_qty``；
    旧列 ``sellable_qty`` 已退役（迁移 0037 清零），不再写入 / 回退 / 参与展示。
    ⚠️ 历史 stock 下单曾同额写 ``sellable_qty``（R-0267），存量已清零；
        ``fulfillment`` 形参保留仅为调用方签名兼容。

    下单写入与作废/删除回退必须共用本函数，避免再出现「写两列、退一列」。
    """
    # v6：arrive 的 arrived_qty 由三条路径累加 —— 自动反推在
    #     `app/arrival_reverse_db.py::auto_reverse_supply_arrival`（有采购来源）、
    #     `app/supply_stock_arrival.py::create_stock_arrival`（从库存到货），
    #     以及 create_shipment 的通用累加（无采购来源的历史手工到货）。
    #     **回退路径仍必须走本函数**（作废/删除要同额扣回），故 arrive 仍返回 ("arrived_qty",)。
    #     ⚠️ 不要让两条创建路径同时累加同一张单据（会双计）。
    cols = ["arrived_qty"] if kind == "arrive" else ["delivered_qty"]
    return tuple(dict.fromkeys(cols))


async def revert_supply_item_qty(db: AsyncSession, ship, *, label: str) -> None:
    """按 create_shipment 的同一份口径，回退供货单据累计过的**全部**列。

    作废 / 删除统一走这里；与创建共用 `_shipment_qty_columns`，保证写几列退几列。
    """
    for col in _shipment_qty_columns(ship.kind, ship.fulfillment):
        await revert_accum(
            db, table="supply_items", column=col,
            item_id=ship.item_id, delta=ship.qty, label=label,
        )


class _VoidShipmentResult(schemas.SupplyShipmentRead):
    """作废供货单据结果：在单据之外明确回告「是否已冲销库存」（H2）。"""
    stock_reversed: bool = False
    stock_note: str = ""


class _VoidTransferResult(schemas.TransferRecordRead):
    """作废移交记录结果：在单据之外明确回告「是否已冲销库存」（H2）。"""
    stock_reversed: bool = False
    stock_note: str = ""


def _shipment_check_serials(payload: schemas.SupplyShipmentCreate) -> Optional[str]:
    """序列号校验（选填）：与采购到货**同一口径**（``number_checks.validate_serials``）。

    ⚠️ 2026-12-12 一物一码接线时统一：原来这里自己 ``splitlines()`` 且**不查重复**，
    与采购到货侧（查重复 + 数量）构成两套口径 —— 同一串序列号在供货侧能过、采购侧被拒。
    """
    err = number_checks.validate_serials(payload.serial_numbers, payload.qty)
    if err:
        raise HTTPException(status_code=400, detail=err)
    return number_checks.clean_serials(payload.serial_numbers)


async def _shipment_resolve_place(
    db: AsyncSession,
    contract: models.SupplyContract,
    payload: schemas.SupplyShipmentCreate,
    data: dict,
    kind: str,
    ord_rec: models.SupplyShipment | None,
) -> None:
    """按 kind 补地点字段（下单：发货仓/目的仓 + 客户仓自愈；到货：复用父单引用）。"""
    # ---------- 0108 地点结构化 ----------
    # 下单行：发货仓 + 地址必填（DB CHECK `ck_ss_place_by_kind` 兜底，这里给中文原因）；
    # 到货行：**不复制**下单的地点，只记 parent_shipment_id，留空 = 继承（NULL 有语义）。
    if kind == "order":
        # v4：目的仓必填（我方仓 = 采购供货入库后移交；客户仓 = 直供）。
        if payload.fulfillment == "stock":
            # 走查 M-12：多仓下单会先把首个源仓写进 data（见 _create_shipment_core），
            # 历史单仓请求直接来自 payload.from_warehouse_id。
            _src_id = data.get("from_warehouse_id") or payload.from_warehouse_id
            if not _src_id:
                raise HTTPException(status_code=400, detail="库存销售必须选择我方源仓")
            src = await require_warehouse(db, int(_src_id), field="源仓")
            if src.owner_type != models.OWNER_SELF:
                raise HTTPException(status_code=400, detail="库存销售的源仓必须是我方仓")
            data["from_warehouse_id"] = int(_src_id)
            # 2026-11-28 自愈：库存销售的目的仓只能是客户仓，客户没有仓时在此补建虚拟仓。
            # 为什么不在前端让用户先去仓库管理建：下单者通常只有 supply:write、没有
            # warehouse:config，硬阻断等于流程走不下去；而"货权归本合同客户"是确定的，
            # 不存在猜货权的问题（与 require_warehouse 拒绝默认仓兜底的理由不同）。
            if not data.get("to_warehouse_id"):
                cust_wh = await wh_service.ensure_party_warehouse(
                    db, owner_type="customer", owner_id=int(contract.customer_id)
                )
                if cust_wh is None:
                    # R-0320：Optional 未判空 —— 客户没有可用仓时原来 AttributeError
                    raise HTTPException(400, "该客户没有可用仓：请到客户档案重新保存一次以生成虚拟仓")
                data["to_warehouse_id"] = int(cust_wh.id)
        else:
            # 采购供货：源仓由匹配行上的供应商仓决定，下单不选源仓
            data["from_warehouse_id"] = None
        to_id = data.get("to_warehouse_id")
        if not to_id:
            raise HTTPException(status_code=400, detail="请选择目的仓（我方仓或该客户的仓）")
        to_wh = await require_warehouse(db, to_id, field="目的仓")
        # v4 §3.2B：库存销售的货在我方仓，下单即从该仓直接交付客户 ⇒ 目的仓只能是
        # **本合同客户的仓**。前端已把候选收敛到客户仓，这里做服务端唯一守卫：
        # 直接调 API 传我方仓（或别家客户的仓）必须拦住，否则会写出「我方仓→我方仓」
        # 这种无意义的交付，或把货记到别的客户名下。
        if payload.fulfillment == "stock":
            if (to_wh.owner_type or "") != "customer" or to_wh.owner_customer_id is None \
                    or int(to_wh.owner_customer_id) != int(contract.customer_id):
                raise HTTPException(
                    status_code=400,
                    detail="库存销售的目的仓必须是该客户的仓（货从我方仓直接交付客户，不经我方其它仓）",
                )
        data["parent_shipment_id"] = None
    else:
        # 到货：父下单行已在函数入口的 `kind == "arrive"` 段解析并校验过（`ord_rec`），
        # 这里直接复用，不再二次查库。
        # ⚠️ 2026-11-09 删除「按订单号反查父单」的兼容分支：全仓客户端（SPA / 小程序）
        #    都提交 `parent_shipment_id`；单号字符串匹配遇空格/大小写会断链，本就只该一条路径。
        parent = ord_rec
        if parent is None:
            # R-0320：入口段解析失败时 ord_rec 可能是 None（原来直接 .id 会 AttributeError）
            raise HTTPException(400, "未找到父下单行，无法登记到货")
        data["parent_shipment_id"] = parent.id
        data["order_no"] = parent.shipment_no


async def _shipment_plan_purchase(
    db: AsyncSession,
    item: models.SupplyItem,
    payload: schemas.SupplyShipmentCreate,
    kind: str,
    current_user: models.User,
    perms_map: dict,
) -> tuple[list[dict], str]:
    """联动采购的完整前置校验：加锁 → BOM 换算 → 跨合同 ACL → 占用/余量 → 模式一致。

    必须在任何 ``db.add`` 之前完成；返回 ``(plan, po_mode)``。
    """
    # ---------- 联动前置校验（P3：多合同多明细；必须在任何 db.add 之前完成） ----------
    # 走查 M-12：新增 purchase_allocations（逐条数量，合计必须=下单数量），与旧入参互斥。
    if payload.purchase_allocations is not None and (payload.purchase_item_ids or payload.purchase_item_id):
        raise HTTPException(
            status_code=400,
            detail="请勿同时提交采购分配明细（purchase_allocations）与 purchase_item_id / purchase_item_ids",
        )
    if payload.purchase_item_ids and payload.purchase_item_id:
        raise HTTPException(status_code=400, detail="请勿同时提交 purchase_item_id 与 purchase_item_ids")
    alloc_qty: Optional[dict[int, Decimal]] = None
    if payload.purchase_allocations is not None:
        allocs = payload.purchase_allocations
        if not allocs:
            raise HTTPException(status_code=400, detail="采购合同分配明细不能为空")
        _raw_ids = [int(a.purchase_item_id) for a in allocs]
        if len(set(_raw_ids)) != len(_raw_ids):
            raise HTTPException(
                status_code=400, detail="同一采购明细不能重复选择，请合并为一条并填写采购数量",
            )
        alloc_qty = {
            int(a.purchase_item_id): Decimal(str(a.qty)).quantize(Decimal("0.0001"))
            for a in allocs
        }
        _total = sum(alloc_qty.values(), Decimal(0)).quantize(Decimal("0.0001"))
        _target = Decimal(str(payload.qty)).quantize(Decimal("0.0001"))
        if _total != _target:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"采购合同分配数量合计为 {_qty_text(_total)}，"
                    f"与本次下单数量 {_qty_text(_target)} 不一致，请调整各采购合同的下单数量"
                ),
            )
    # 去重 + 按 id 升序（加锁顺序硬规则，防交叉死锁）
    _pids = sorted({int(x) for x in _payload_purchase_ids(payload)})
    plan: list[dict] = []
    po_mode: str = "whole"
    if _pids:
        if kind != "order":
            raise HTTPException(status_code=400, detail="到货记录不能关联采购合同")
        # v7 P1b：联动采购必须同物料，不做 BOM 换算。散件请走独立采购下单 →
        # 仓库组装 → 成品“从库存到货”，不允许在单据层把散件折成成品。
        locked = []
        for pid in _pids:
            pi = await db.scalar(
                select(models.PurchaseItem).where(models.PurchaseItem.id == pid).with_for_update()
            )
            if pi is None or pi.deleted_at is not None:
                raise HTTPException(status_code=400, detail="所选采购明细不存在")
            if int(pi.material_id) != int(item.material_id):
                raise HTTPException(
                    status_code=400,
                    detail="供货与采购必须同物料，不支持组件换算；散件请走独立采购下单，"
                           "待仓库组装出成品后再做供货到货",
                )
            locked.append(pi)
        for pi in locked:
            _q_for = alloc_qty[int(pi.id)] if alloc_qty is not None else Decimal(str(payload.qty))
            _pc_no = await _shipment_check_purchase_item(
                db, pi, _q_for, current_user, perms_map,
            )
            plan.append({
                "p_item": pi, "qty": _q_for,
                "mode": "whole", "ratio": None, "pc_no": _pc_no,
            })
        po_mode = "whole"

    # 日期逻辑关系：预计到货日期不得早于下单日期（第 2 层防线）。
    # 放在联动分支**之外** —— 联动下单与采购合同页手工下单都必须受同一道闸，
    # 否则「不选采购合同」那条路径就能绕过。口径与前端 fieldRule('date') 一致，
    # 判据唯一实现在 app/number_checks.expected_date_guard。

    return plan, po_mode


async def _shipment_write_rows(
    db: AsyncSession,
    ship: models.SupplyShipment,
    item: models.SupplyItem,
    payload: schemas.SupplyShipmentCreate,
    kind: str,
    plan: list[dict],
    no: str,
    contract: models.SupplyContract,
    place_wh_id: Optional[int],
    current_user: models.User,
    *,
    bump_supply_qty: bool = True,
) -> bool:
    """写②（供货明细累加）与③④⑤（联动采购下单/累加/回指）；返回「无采购来源」标记。

    ⚠️ 本函数**不 commit**：提交点唯一留在 :func:`create_shipment` 末尾。
    ``bump_supply_qty=False`` 仅用于「待定下单后续定履约转采购同物料」：
    该下单创建时已累加过 supply_items 的已下单一列，不能重复累加，只补建联动采购单。
    """
    # 按同一份口径累计数量列（写②；与作废/删除回退共用 _shipment_qty_columns）
    # v6：这里只服务「纯供货手工录入」（无关联 PO）。有采购来源的到货由
    #     `purchase.create_arrival → auto_reverse_supply_arrival` 独立累加，
    #     那条路径不经过本函数 ⇒ 两条写入路径互不重叠，不会双计。
    if bump_supply_qty:
        for col in _shipment_qty_columns(kind, payload.fulfillment):
            await db.execute(
                text(f"UPDATE supply_items SET {col} = round(CAST({col} + :q AS NUMERIC), 4) WHERE id = :iid"),
                {"q": payload.qty, "iid": item.id},
            )

    if plan:
        # 来源采购合同号（多合同时逗号拼接，仅展示；采购单各自记自己的合同）
        _pc_nos = list(dict.fromkeys(p["pc_no"] for p in plan if p["pc_no"]))
        if _pc_nos:
            ship.purchase_contract_no = ",".join(_pc_nos)
        # 先把供货下单 flush 出 id —— 下面 `po_obj.supply_shipment_id` 必须写实值。
        await db.flush()
        _total = len(plan)
        for _idx, ent in enumerate(plan, 1):
            pi = ent["p_item"]
            po_no = await allocate_no(db, "PO", contract_no=ent["pc_no"])
            if await db.scalar(select(models.PurchaseOrder).where(models.PurchaseOrder.order_no == po_no)):
                raise HTTPException(status_code=400, detail="采购单号已存在，请重试")
            trace = (
                f"联动自供货下单 {no} / 物资 {item.name}（第 {_idx}/{_total} 条），系统自动生成"
            )
            po_obj = models.PurchaseOrder(
                contract_id=pi.contract_id,
                item_id=pi.id,
                order_no=po_no,
                qty=ent["qty"],
                order_date=payload.shipment_date,
                expected_date=payload.expected_date,
                remark=trace,
                supply_contract_no=contract.contract_no,
                deliver_to_warehouse_id=place_wh_id,
                created_by=current_user.id,
                supply_shipment_id=ship.id,
            )
            db.add(po_obj)
            await db.flush()
            res = await db.execute(
                text("UPDATE purchase_items SET ordered_qty = round(CAST(ordered_qty + :q AS NUMERIC), 4) WHERE id = :iid"),
                {"q": ent["qty"], "iid": pi.id},
            )
            if res.rowcount != 1:  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
                raise HTTPException(status_code=409, detail="采购明细数量更新失败，请重试")

    # v6：供货到货不再写认领两表（迁移 0012 已删表/模型/端点）。
    # 有采购来源的到货由 purchase.create_arrival → auto_reverse_supply_arrival
    # 在同一事务内生成；本函数只保留「纯供货（无关联 PO）」手工录入，
    # 且入口处已对联动下单一律 400。纯供货不写 supply_arrival_sources，
    # 只记发货事实；数量列累加走上方通用 _shipment_qty_columns。
    unmatched = bool(kind == 'arrive')   # 纯供货到货 ⇒ 标注「无采购来源」


    return unmatched


async def _shipment_validate_base(
    db: AsyncSession,
    cid: int,
    payload: schemas.SupplyShipmentCreate,
) -> tuple[models.SupplyContract, models.SupplyItem, str, models.SupplyShipment | None]:
    """入口基础校验：合同 / 明细行锁 / kind / 数量 / 父单 / 剩余量。

    全部校验都在任何 ``db.add`` 之前（快速失败，避免脏 session）。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # ⚠️ 行锁（SELECT ... FOR UPDATE）：下方 order 分支要「先读 planned_qty/delivered_qty 算余量
    #    → 再 UPDATE 累加」，arrive 分支同理（supply_arrive_guard 读剩余未到货量）。
    #    不加锁时两个并发请求会读到同一份余量，双双通过校验，最终把 delivered_qty 累加到超过
    #    planned_qty。此处锁住本明细行，使同一明细的下单/到货串行化。
    item = await db.scalar(
        select(models.SupplyItem).where(models.SupplyItem.id == payload.item_id).with_for_update()
    )
    # 0097：软删行不可再挂新单据（前端候选已过滤；此处拦直连 API）。
    if not item or item.contract_id != cid or item.deleted_at is not None:
        raise HTTPException(status_code=400, detail="明细不属于该合同")
    kind = (payload.kind or "order")
    ord_rec = None  # 仅 kind=arrive 时赋值；返回前统一给值，避免 UnboundLocalError
    # ⚠️ 数量必须大于 0：0 或负数数量的下单/到货是脏数据，且会绕过"剩余量"守卫
    #    （qty > remaining 时 0 > 0 为假 → 放行），故在此统一前置拦截。
    if float(payload.qty) <= 1e-9:
        raise HTTPException(status_code=400, detail="下单/到货数量必须大于 0")
    # 到货必须关联一个该合同下的下单行（`parent_shipment_id`；单号反查已于 2026-11-09 删除）
    if kind == "arrive":
        if not payload.parent_shipment_id:
            raise HTTPException(status_code=400, detail="到货必须选择对应的下单单号")
        ord_rec = await db.scalar(
            select(models.SupplyShipment).where(
                models.SupplyShipment.contract_id == cid,
                models.SupplyShipment.kind == "order",
                models.SupplyShipment.id == int(payload.parent_shipment_id),
            )
        )
        if not ord_rec:
            raise HTTPException(status_code=400, detail="对应的下单单号不存在")
        # v7：到货必须有实物来源（采购到货自动 / 从库存到货），手工到货一律停用。
        # 历史行 fulfillment_plan 为 NULL 的保持旧行为，仅禁新单。
        _fp = getattr(ord_rec, "fulfillment_plan", None)
        if _fp == FULFILLMENT_PENDING:
            raise HTTPException(
                status_code=400,
                detail="该供货下单还是「待定」：请先定履约方式（采购同物料/从库存到货），再到货",
            )
        if _fp == FULFILLMENT_PURCHASE:
            raise HTTPException(
                status_code=400,
                detail="采购供货的到货由采购到货自动生成，不能手工录入；请到采购合同页录入采购到货",
            )
        if _fp == FULFILLMENT_STOCK:
            raise HTTPException(
                status_code=400,
                detail="库存销售不需要到货：请直接从库存移交；后续版本将并入「从库存到货」",
            )
        # 到货明细必须与所选下单单号所属供货明细一致，否则会产生错位/孤儿联动数据
        if ord_rec.item_id != item.id:
            raise HTTPException(status_code=400, detail="到货明细与所选下单单号的物资不一致")
        # v6：已联动采购的供货下单，其到货由「采购到货自动反推」生成，
        # 人工录入会与自动单据重复消耗未到货额度 ⇒ 一律拒绝（设计稿 §3 / §6）。
        # 两次实测：单独接线 back 29 红、幂等返回兼容层 27 红，不存在过渡态。
        _linked = await db.scalar(
            select(func.count(models.PurchaseOrder.id)).where(
                models.PurchaseOrder.supply_shipment_id == ord_rec.id,
                models.PurchaseOrder.voided_at.is_(None),
            )
        )
        if _linked:
            raise HTTPException(
                status_code=400,
                detail="该供货下单已联动采购，供货到货由采购到货自动生成，无需人工录入；"
                       "请到采购合同页录入采购到货",
            )
        # 到货数量不得超过该下单单号的剩余未到货量（纯供货专用）
        await supply_arrive_guard(db, cid, ord_rec.id, payload.qty)
        # P2d-2：匹配表已删，到货归属只由 `parent_shipment_id`（下单单号）决定，
        # 不再接受/校验 match_id。
    # 下单数量不得超过该物资「未下单数量」（合同计划数量 - 已下单数量）；到货不受此限（受单个下单单号剩余约束）
    if kind == "order":
        planned = float(item.planned_qty or 0)
        remaining = round(planned - float(item.delivered_qty or 0), 4)
        if float(payload.qty) > remaining + 1e-9:
            raise HTTPException(
                status_code=400,
                detail=f"本次下单数量({payload.qty})已超过该物资未下单数量({remaining})，无法下单",
            )

    return contract, item, kind, ord_rec


async def _shipment_commit(db: AsyncSession, ship: models.SupplyShipment, cid: int) -> None:
    """唯一提交点 + 完整性约束降级（原子端点共用；提交后刷新 ship）。"""
    try:
        await db.commit()
    except IntegrityError as exc:
        # 加锁已消除「自动分配」的竞态；此处兜底覆盖仍可能撞唯一键的残余场景：
        # 模板变更中间态 / 跨表手工号并发写入等（批 2 起已无 preferred 手填通道）。
        # 目的是把 500 降级为可读的 400，而不是把 IntegrityError 抛给用户。
        # ⚠️ 必须按 SQLSTATE 区分：本 except 覆盖 5 处写入的**所有**完整性约束错误
        # （NOT NULL / 外键 / CHECK 等），一律回「单号冲突」会把无关故障误导成单号问题。
        await db.rollback()
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if sqlstate == "23505":  # unique_violation
            raise HTTPException(status_code=400, detail="单号冲突，请重试")
        logger.exception("创建下单/到货记录违反数据库约束（sqlstate=%s, contract_id=%s）", sqlstate, cid)
        raise HTTPException(status_code=400, detail="数据不满足数据库约束，写入被拒绝，请检查填写内容后重试")
    await db.refresh(ship)


async def _shipment_read_after_commit(
    db: AsyncSession,
    ship: models.SupplyShipment,
    unmatched: bool,
) -> schemas.SupplyShipmentRead:
    """提交后读回填充（creator / 自动出库单 / unmatched）。"""
    ret = schemas.SupplyShipmentRead.model_validate(ship)
    await order_sources.fill_stock_sources(db, [ret])
    if ship.created_by is not None:
        username = await db.scalar(
            select(models.User.username).where(models.User.id == ship.created_by)
        )
        ret.creator = username
    await links.fill_live_docs(db, [ret], links.SOURCE_SUPPLY_ARRIVAL)  # 自动生成的出库单
    ret.unmatched = unmatched
    return ret


async def _shipment_commit_and_read(
    db: AsyncSession,
    ship: models.SupplyShipment,
    cid: int,
    unmatched: bool,
) -> schemas.SupplyShipmentRead:
    """纯 JSON 创建路径：唯一提交点 + 读回填充。"""
    await _shipment_commit(db, ship, cid)
    return await _shipment_read_after_commit(db, ship, unmatched)


async def _shipment_check_purchase_item(
    db: AsyncSession,
    pi: models.PurchaseItem,
    q: Decimal,
    current_user: models.User,
    perms_map: dict,
) -> Optional[str]:
    """单条采购明细的联动守卫：跨合同 ACL / 已匹配占用 / 未下单余量；返回采购合同号。"""
    # 逐条 ACL（跨合同）与占用守卫
    _ensure_purchase_write(current_user, perms_map, pi.contract_id)
    # 2026-12-29（H-07 复核）：目标采购合同已关闭 ⇒ 拒绝联动采购下单（与 closed 完全冻结同口径）
    await ensure_contract_open_by_id(
        db, side="purchase", contract_id=int(pi.contract_id), action="新增联动采购下单")
    occupied = await db.scalar(
        select(models.PurchaseOrder.id)
        .where(
            models.PurchaseOrder.item_id == pi.id,
            models.PurchaseOrder.supply_shipment_id.is_not(None),
            models.PurchaseOrder.voided_at.is_(None),
        )
        .limit(1)
    )
    if occupied is not None:
        raise HTTPException(
            status_code=400,
            detail="该采购明细已匹配给其它供货（一条采购只能属于一条供货），不能重复联动下单；"
                   "如需调整请先删除原匹配，或拆分采购明细",
        )
    await purchase_order_guard(pi, q)
    _pc_no = await db.scalar(
        select(models.PurchaseContract.contract_no).where(
            models.PurchaseContract.id == pi.contract_id
        )
    )

    return _pc_no


def _resolve_fulfillment_plan(payload: schemas.SupplyShipmentCreate, kind: str) -> Optional[str]:
    """v7 履约方式三态：pending / purchase / stock（到货行为 None）。

    - 不传按推导：选采购明细 → purchase；fulfillment=stock → stock；否则 pending；
    - purchase 必须真有采购明细；pending 不能带采购明细；stock 必须用库存方式。
    """
    if kind != "order":
        return None
    pids = _payload_purchase_ids(payload)
    fp: Optional[str] = payload.fulfillment_plan
    if fp is None:
        fp = FULFILLMENT_PURCHASE if pids else (
            FULFILLMENT_STOCK if payload.fulfillment == FULFILLMENT_STOCK else FULFILLMENT_PENDING)
    if fp == FULFILLMENT_PURCHASE and not pids:
        raise HTTPException(
            status_code=400,
            detail="采购供货必须先选择同物料的采购明细；暂不采购请选择「待定」，先建需求后补采购",
        )
    if fp == FULFILLMENT_PENDING and pids:
        raise HTTPException(status_code=400, detail="已选择采购明细，履约方式不能是「待定」")
    if fp == FULFILLMENT_STOCK and payload.fulfillment != FULFILLMENT_STOCK:
        raise HTTPException(status_code=400, detail="库存销售的履约方式必须是「库存销售」")
    return fp


async def _create_shipment_core(
    db: AsyncSession,
    cid: int,
    payload: schemas.SupplyShipmentCreate,
    current_user: models.User,
    perms_map: dict,
) -> tuple[models.SupplyShipment, bool]:
    """创建供货下单/到货的**校验 + 落库（不提交）** 核心（原子附件端点共用）。

    事务约束：全函数**不 commit**；调用方在唯一提交点提交。
    所有校验在任何 ``db.add`` 之前完成（快速失败，避免脏 session）。
    """
    contract, item, kind, ord_rec = await _shipment_validate_base(db, cid, payload)
    plan, po_mode = await _shipment_plan_purchase(
        db, item, payload, kind, current_user, perms_map,
    )
    # 走查 M-12：库存销售分仓计划校验（须在任何写之前完成）。
    stock_plan: list[dict] = []
    if payload.stock_sources is not None:
        if kind != "order" or payload.fulfillment != FULFILLMENT_STOCK:
            raise HTTPException(status_code=400, detail="只有「库存销售」下单可以提交分仓来源（stock_sources）")
        stock_plan = await order_sources.plan_stock_sources(db, item=item, payload=payload)
    expected_date_guard(payload.shipment_date, payload.expected_date, "下单日期")
    # 单号：由系统按序号表顺序分配（kind=order -> SO- / kind=arrive -> SA-；供货物流前缀
    # 统一为 S*，与采购到货 AR- 区分）。批 2（Q7 选项甲）起弹窗不再预填/提交单号，
    # 手填 preferred 通道已随 allocate_no 一并删除，分配号以保存返回值为准。
    no = await allocate_no(db, "SO" if kind == "order" else "SA", contract_no=contract.contract_no)
    # 唯一性兜底（极端并发下）
    if await db.scalar(select(models.SupplyShipment).where(models.SupplyShipment.shipment_no == no)):
        raise HTTPException(status_code=400, detail="单号已存在，请重试")
    data = payload.model_dump()
    # v4 §3.2：下单**必须**显式定目的仓（我方仓或该客户的仓），由客户端提交。
    # ⚠️ 2026-11-09 删除 `to_warehouse_id` 回落 `from_warehouse_id` 的兼容分支：
    #    它服务的是"只传发货仓的客户端"，而全仓唯一客户端（SPA + 小程序）都显式传。
    #    删后漏传不会静默把货记到发货仓，而是下方 `if not to_id` 明确 400「请选择目的仓」。
    # ⚠️ purchase_item_id 不是 supply_shipments 的表列，仅用于联动创建采购下单，
    #    必须先剔除，否则 SupplyShipment(**data) 会抛 TypeError。
    #    expected_date 自 2026-10-15 起已是真实列（不论是否联动都落供货下单自身），
    #    故**不再** pop；联动时下方写③ 还会把它一并写入 PurchaseOrder.expected_date。
    data.pop("purchase_item_id", None)
    data.pop("purchase_item_ids", None)
    data.pop("purchase_allocations", None)
    data.pop("stock_sources", None)
    # ---------- v7：履约方式三态 ----------
    data["fulfillment_plan"] = _resolve_fulfillment_plan(payload, kind)
    if stock_plan:
        # 兼容旧字段：from_warehouse_id 记首个源仓（明细在 supply_shipment_stock_sources）
        data["from_warehouse_id"] = int(stock_plan[0]["warehouse_id"])
    # ---------- 序列号校验（选填）----------
    data["serial_numbers"] = _shipment_check_serials(payload)
    # 用上方归一化后的 kind 覆盖原始值：全函数的分支判断都基于局部变量 kind
    # (`payload.kind or "order"`)，若落库仍用 payload.kind，一旦 schema 将来放宽为
    # Optional[str]，就会出现「按 order 校验、却写入 NULL」的分裂，并撞 NOT NULL 约束。
    data["kind"] = kind
    await _shipment_resolve_place(db, contract, payload, data, kind, ord_rec)
    # 兼容历史/单仓请求：未显式提交 stock_sources 的库存销售，按 from_warehouse_id 回填一行分仓记录
    if (kind == "order" and data.get("fulfillment_plan") == FULFILLMENT_STOCK
            and not stock_plan):
        stock_plan = [{
            "warehouse_id": int(data["from_warehouse_id"]),
            "qty": Decimal(str(payload.qty)).quantize(Decimal("0.0001")),
        }]
    data["shipment_no"] = no
    # 0108：联动的采购单据要写「实际到仓」。**到货行 from_warehouse_id 为空是设计**（继承下单），
    # 所以这里先解析出真实地点：下单行取自身，到货行取父单的仓。
    # 必须读 data（已由 resolve_place_warehouse 兜底填过），不能读 payload（可能为 None）
    place_wh_id = data.get("to_warehouse_id")
    if kind == "arrive" and not place_wh_id:
        parent_row = await db.get(models.SupplyShipment, data.get("parent_shipment_id"))
        place_wh_id = parent_row.to_warehouse_id if parent_row is not None else None
    if place_wh_id:
        # 客户仓只能交付给该仓所有者：在「选仓」这一步就报错，而不是等到点生成 / 过账。
        await wh_service.assert_supply_customer_warehouse(
            db, contract, await require_warehouse(db, place_wh_id, field="目的仓"))
    data["created_by"] = current_user.id
    ship = models.SupplyShipment(contract_id=cid, **data)  # 写①
    db.add(ship)
    unmatched = await _shipment_write_rows(
        db, ship, item, payload, kind, plan, no, contract, place_wh_id, current_user,
    )
    if stock_plan:
        await db.flush()   # 取 ship.id（只 flush 不 commit，提交点仍唯一在末尾）
        await order_sources.add_stock_source_rows(
            db, shipment_id=int(ship.id), plan=stock_plan,
        )
    # 全流程唯一提交点。allocate_no 在此之前抢到的「按前缀行锁」也在这一刻释放。
    # ⚠️ 严禁在此之前插入任何额外 commit()，否则会提前放锁、使 #1 的并发方案失效。
    return ship, unmatched




@router.post("/{cid}/shipments", response_model=schemas.SupplyShipmentRead, summary="下单/到货跟踪")
async def create_shipment(
    cid: int,
    payload: schemas.SupplyShipmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """下单/到货跟踪（kind=order 计入已下单，kind=arrive 计入已到货）。

    当 payload.purchase_item_id 非空时，额外在**同一个事务**内联动写入：
      ③ purchase_orders          新增一条采购下单（单号 PO-xxx 自动分配）
      ④ purchase_items.ordered_qty  原子累加
      ⑤ purchase_orders.supply_shipment_id 写联动关系（匹配表已删）

    事务约束（务必保持）：
      - 全函数**只有末尾一次提交**（`_shipment_commit_and_read`）；
      - 所有校验都在任何 db.add 之前完成（`_create_shipment_core`）；
      - 并发/完整性错误回滚并降级为 400（`_shipment_commit`）。
    """
    ship, unmatched = await _create_shipment_core(
        db, cid, payload, current_user, perms_map,
    )
    return await _shipment_commit_and_read(db, ship, cid, unmatched)


async def _validate_shipment_uploads(uploads: list[UploadFile]) -> list[tuple[str, Optional[str], str, bytes]]:
    """供货到货附件预检（**无写副作用**）：数量/大小/扩展名/魔数全部先于任何落盘。"""
    if len(uploads) > MAX_UPLOAD_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多上传 {MAX_UPLOAD_FILES} 个文件（本次 {len(uploads)} 个）",
        )
    from .attachments import _validate_head  # 局部导入，避免 router 顶层互引

    prepared: list[tuple[str, Optional[str], str, bytes]] = []
    total_bytes = 0
    for f in uploads:
        ext = _ext_of(f.filename or "")
        data = await _read_ship_upload(f)
        total_bytes += len(data)
        if total_bytes > MAX_UPLOAD_TOTAL_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"单次上传总大小不得超过 {MAX_UPLOAD_TOTAL_BYTES // (1024 * 1024)}MB",
            )
        _validate_head(data[:16], ext, "supply_shipment")
        prepared.append((f.filename or "file", f.content_type or None, ext, data))
    return prepared


async def _read_ship_upload(f: UploadFile) -> bytes:
    """读入单个上传文件并校验单文件大小上限（不落盘）。"""
    data = await f.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件过大，单个附件不得超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
        )
    return data


async def _stage_shipment_attachments(
    db: AsyncSession,
    ship_id: int,
    prepared: list[tuple[str, Optional[str], str, bytes]],
    current_user: models.User,
    new_keys: list[str],
) -> list[dict]:
    """把已预检的附件落盘并建行（不 commit；新落盘键收集进 new_keys 供失败清理）。"""
    source_tag = await source_tag_for(db, "supply_shipment")
    biz_tags = await resolve_attachment_biz_tags(db, "supply_shipment", int(ship_id))
    created: list[models.Attachment] = []
    copy_pairs: list[tuple[models.Attachment, int]] = []
    enqueue_rows: list[models.Attachment] = []
    for name, mime, ext, data in prepared:
        key = storage_key_for_content(sha256_hex(data), ext)
        if storage_exists(key):
            size = len(data)
        else:
            size = save_bytes(key, data)
            new_keys.append(key)
        src = await attachment_store.find_clean_source(db, key)
        att = models.Attachment(
            owner_type="supply_shipment", owner_id=int(ship_id), category=None,
            storage_key=key, original_name=name, mime_type=mime, size=size,
            created_by=current_user.id,
        )
        if src is not None:
            att.content_text = src.content_text
            att.clean_status = CLEAN_DONE
            att.clean_error = None
            att.clean_note = attachment_store.REUSE_CLEAN_NOTE
            att.clean_detail = src.clean_detail
            copy_pairs.append((att, int(src.id)))
        else:
            enqueue_rows.append(att)
        if source_tag is not None:
            att.tags = [source_tag] + biz_tags
        db.add(att)
        created.append(att)
    await db.flush()
    for att, src_id in copy_pairs:
        await attachment_store.copy_clean_chunks(db, int(att.id), src_id)
    if enqueue_rows and ingest_worker.ingest_enqueue_enabled():
        batch_id = ingest_worker.new_batch_id()
        db.add_all([
            models.IngestJob(attachment_id=a.id, created_by=current_user.id, batch_id=batch_id)
            for a in enqueue_rows
        ])
    return [{
        "id": int(a.id), "original_name": a.original_name, "mime_type": a.mime_type,
        "size": int(a.size or 0), "storage_key": a.storage_key,
    } for a in created]


@router.post("/{cid}/shipments/with-files", summary="下单/到货 + 附件原子提交（WP13-B）")
async def create_shipment_with_files(
    cid: int,
    payload: str = Form(..., description="SupplyShipmentCreate 的 JSON 字符串"),
    files: List[UploadFile] = File(default=[]),
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """供货下单/到货 + 附件**单请求单事务**提交（P2 修复）。

    先完成全部校验（JSON、文件数量/大小/扩展名/魔数、主单业务）再写；成功唯一 commit，
    失败回滚 DB 并删除本批新落盘文件；返回 `{"shipment": ..., "attachments": [...]}`。
    """
    try:
        payload_obj = schemas.SupplyShipmentCreate.model_validate_json(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"请求体校验失败：{exc.errors()[:3]}") from exc
    prepared = await _validate_shipment_uploads(files or [])

    new_keys: list[str] = []
    try:
        ship, unmatched = await _create_shipment_core(
            db, cid, payload_obj, current_user, perms_map,
        )
        await db.flush()  # 取 ship.id（附件 owner_id）
        att_out = (await _stage_shipment_attachments(
            db, int(ship.id), prepared, current_user, new_keys)
            if prepared else [])
        await _shipment_commit(db, ship, cid)
    except HTTPException:
        await db.rollback()
        for k in new_keys:
            delete_by_key(k)
        raise
    except IntegrityError:
        await db.rollback()
        for k in new_keys:
            delete_by_key(k)
        raise HTTPException(status_code=400, detail="数据不满足数据库约束，写入被拒绝，请检查填写内容后重试")
    except Exception:
        await db.rollback()
        for k in new_keys:
            delete_by_key(k)
        raise
    ret = await _shipment_read_after_commit(db, ship, unmatched)
    return {"shipment": ret, "attachments": att_out}



async def _make_arrival_copy_attachment(
    db: AsyncSession, *, pa, att, data: bytes, key: str, size: int,
    tags: Optional[list], user_id: int,
):
    """构造同步到采购到货的附件行（B4-09：复用已清洗来源或入清洗队列）。返回 (cp, 来源id|None)。"""
    cp = models.Attachment(
        owner_type="purchase_arrival", owner_id=pa.id, category=att.category,
        storage_key=key, original_name=att.original_name, mime_type=att.mime_type,
        size=size, created_by=user_id,
    )
    src_clean = await attachment_store.find_clean_source(db, key)
    if src_clean is not None:
        cp.content_text = src_clean.content_text
        cp.clean_status = CLEAN_DONE
        cp.clean_error = None
        cp.clean_note = attachment_store.REUSE_CLEAN_NOTE
        cp.clean_detail = src_clean.clean_detail
    if tags is not None:
        cp.tags = tags
    db.add(cp)
    return cp, (int(src_clean.id) if src_clean is not None else None)


@router.post(
    "/{cid}/shipments/{sid}/sync-purchase-attachments",
    summary="将供货到货附件同步到联动生成的采购到货",
)
async def sync_shipment_attachments_to_purchase(
    cid: int,
    sid: int,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """把某条供货到货(supply_shipment)的附件，复制到其联动生成的采购到货(purchase_arrival)上。

    - 仅当该供货到货确实联动生成了采购到货（purchase_arrivals.supply_shipment_id == sid）才复制；
    - 复制是幂等的：对每条采购到货，已存在（original_name + size 相同）的附件跳过，可重复调用不重复；
    - 物理文件按 owner_type=purchase_arrival 重新落盘（新 storage_key），不跨 owner 共享引用。
    前端在「供货到货上传附件后」调用一次即可完成同步。
    """
    ship = await db.get(models.SupplyShipment, sid)
    if ship is None or ship.contract_id != cid:
        raise HTTPException(status_code=404, detail="供货到货记录不存在")
    # 联动生成的采购到货
    pas = (
        await db.execute(
            select(models.PurchaseArrival).where(
                models.PurchaseArrival.supply_shipment_id == sid,
                models.PurchaseArrival.voided_at.is_(None),  # B4-09：作废采购到货不复制附件
            )
        )
    ).scalars().all()
    if not pas:
        return {"synced": 0, "detail": "该供货到货未联动生成采购到货"}
    # 源附件（本条供货到货的所有附件）
    srcs = (
        await db.execute(
            select(models.Attachment)
            .where(
                models.Attachment.owner_type == "supply_shipment",
                models.Attachment.owner_id == sid,
            )
            .order_by(models.Attachment.id)
        )
    ).scalars().all()
    if not srcs:
        return {"synced": 0, "detail": "该供货到货暂无附件"}
    copied = 0
    # D-17：复制出的 purchase_arrival 附件按统一规则自动挂「采购到货」来源标签
    # （幂等；若来源树缺失会自动补齐）。整批预取一次，避免逐条重复查/建。
    pa_source_tag = await source_tag_for(db, "purchase_arrival")
    copy_pairs: list[tuple[models.Attachment, int]] = []
    enqueue_rows: list[models.Attachment] = []
    for pa in pas:
        # B4-09：跨合同写目标采购合同数据须有 effective purchase:write
        _ensure_purchase_write(current_user, perms_map, int(pa.contract_id))
        # D-19：复制出的采购到货附件 → 合同树「采购合同/{contract_no}」叶 + 物资树类别叶（能推则挂）
        pa_biz_tags = await resolve_attachment_biz_tags(db, "purchase_arrival", pa.id)
        # 已存在该采购到货的附件（按 original_name + size 去重，避免重复同步）
        existing = (
            await db.execute(
                select(models.Attachment).where(
                    models.Attachment.owner_type == "purchase_arrival",
                    models.Attachment.owner_id == pa.id,
                )
            )
        ).scalars().all()
        exist_keys = {(a.original_name, a.size) for a in existing}
        for att in srcs:
            if (att.original_name, att.size) in exist_keys:
                continue
            ext = _ext_of(att.original_name or "") or _ext_of(att.storage_key or "")
            data = open_bytes(att.storage_key)
            # ⚠️ D25（2026-09-21）：改为**内容寻址** ⇒ 同一份字节（且同扩展名）在全库共用
            # 同一个物理文件。于是这里"复制附件"**退化为只建数据库行**（不再重复占盘）——
            # 这正是用户要的「条目各存各、实体文件只保留一个」。
            key = storage_key_for_content(sha256_hex(data), ext)
            size = len(data)
            if not storage_exists(key):
                size = save_bytes(key, data)
            # B4-09：同内容已清洗行复用，否则入清洗队列（原实现不写清洗字段也不入队）
            tags = ([pa_source_tag] + pa_biz_tags) if pa_source_tag is not None else None
            cp, src_id = await _make_arrival_copy_attachment(
                db, pa=pa, att=att, data=data, key=key, size=size,
                tags=tags, user_id=int(current_user.id),
            )
            if src_id is not None:
                copy_pairs.append((cp, src_id))
            else:
                enqueue_rows.append(cp)
            copied += 1
    await db.flush()
    for cp, src_id in copy_pairs:
        await attachment_store.copy_clean_chunks(db, int(cp.id), src_id)
    if enqueue_rows and ingest_worker.ingest_enqueue_enabled():
        batch_id = ingest_worker.new_batch_id()
        db.add_all([
            models.IngestJob(attachment_id=a.id, created_by=current_user.id, batch_id=batch_id)
            for a in enqueue_rows
        ])
    await db.commit()
    return {"synced": copied}


@router.post("/{cid}/shipments/{order_id}/convert-purchase", response_model=schemas.SupplyShipmentRead,
             summary="待定供货下单 → 采购同物料（定履约，生成联动采购下单）")
async def convert_pending_shipment_to_purchase(
    cid: int,
    order_id: int,
    payload: schemas.FulfillmentPurchaseIn,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """把「待定」的供货下单转为「采购同物料」：逐条选择采购合同与数量（合计=下单数量），
    同事务生成联动采购下单（回链本供货下单）并累加采购明细 ordered_qty。

    与下单页直接选「采购同物料」同口径：沿用 `_shipment_plan_purchase` 的跨合同 ACL /
    占用 / 未下单余量校验与 `_shipment_write_rows` 的采购下单生成；
    区别是**不再**累加 supply_items 的已下单一列（待定下单创建时已累加过）。"""
    contract = await db.get(models.SupplyContract, cid)
    if contract is None:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    order = await db.scalar(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == int(order_id),
            models.SupplyShipment.contract_id == cid,
        ).with_for_update()
    )
    if order is None:
        raise HTTPException(status_code=404, detail="供货下单不存在")
    if (order.kind or "") != "order":
        raise HTTPException(status_code=400, detail="只有供货下单可以定履约")
    if order.voided_at is not None:
        raise HTTPException(status_code=400, detail="该供货下单已作废，不能定履约")
    if order.fulfillment_plan != FULFILLMENT_PENDING:
        raise HTTPException(status_code=400, detail="只有「待定」的供货下单可以转为采购同物料")
    item = await db.scalar(
        select(models.SupplyItem).where(
            models.SupplyItem.id == int(order.item_id),
            models.SupplyItem.deleted_at.is_(None),   # 软删明细不得参与定履约（守卫：test_deleted_at_read_guard）
        ).with_for_update()
    )
    if item is None or int(item.contract_id) != cid:
        raise HTTPException(status_code=400, detail="供货明细不存在或不属于本合同")
    arrived = await db.scalar(
        select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
            models.SupplyShipment.parent_shipment_id == order.id,
            models.SupplyShipment.kind == "arrive",
            models.SupplyShipment.voided_at.is_(None),
        )
    )
    if float(arrived or 0) > 1e-9:
        raise HTTPException(status_code=400, detail="该下单已有到货记录，不能转为采购同物料")
    if not payload.purchase_allocations:
        raise HTTPException(status_code=400, detail="请选择采购合同并填写采购数量（合计须等于下单数量）")
    shim = schemas.SupplyShipmentCreate(
        item_id=int(order.item_id), qty=float(order.qty), shipment_date=order.shipment_date,
        expected_date=order.expected_date, kind="order", fulfillment="purchase",
        to_warehouse_id=order.to_warehouse_id,
        purchase_allocations=payload.purchase_allocations,
    )
    plan, _po_mode = await _shipment_plan_purchase(db, item, shim, "order", current_user, perms_map)
    if not plan:
        raise HTTPException(status_code=400, detail="请选择采购合同并填写采购数量")
    await _shipment_write_rows(
        db, order, item, shim, "order", plan, order.shipment_no, contract,
        order.to_warehouse_id, current_user, bump_supply_qty=False,
    )
    order.fulfillment_plan = FULFILLMENT_PURCHASE
    order.fulfillment = "purchase"
    await db.flush()
    return await _shipment_commit_and_read(db, order, cid, unmatched=False)


@router.get("/{cid}/stock-arrival-candidates", response_model=List[schemas.StockArrivalCandidate])
async def list_stock_arrival_candidates(
    cid: int, order_id: int, db: AsyncSession = Depends(get_db),
    user: models.User = Depends(make_contract_dep("supply:read")),
):
    """该供货下单可选的实物码：同物料、在库、供货合同为空（含仓库名）。

    成本最小化（WP6 / D5=A）：`unit_cost` 仅当用户持 `warehouse:read`（或 admin）时返回；
    纯合同只读账号为 null。数量可用量（`stock-arrival-info`）仍返回（选仓必需，不含金额）。
    """
    order = await db.get(models.SupplyShipment, int(order_id))
    if order is None or order.contract_id != cid or (order.kind or "") != "order":
        raise HTTPException(404, "供货下单不存在")
    item = await db.get(models.SupplyItem, order.item_id)
    if item is None:
        raise HTTPException(400, "供货明细不存在")
    whs = {w.id: w.name for w in (await db.execute(select(models.Warehouse))).scalars().all()}
    rows = (await db.execute(
        select(models.InventoryAsset)
        .where(
            models.InventoryAsset.material_id == int(item.material_id),
            models.InventoryAsset.status == ASSET_IN_STOCK,
            models.InventoryAsset.contract_id.is_(None),
        )
        .order_by(models.InventoryAsset.id.desc())
        .limit(500)
    )).scalars().all()
    show_cost = has_permission(user, "warehouse:read") or has_permission(user, ADMIN_CODE)
    return [schemas.StockArrivalCandidate(
        id=int(a.id), asset_code=a.asset_code,
        warehouse_id=int(a.warehouse_id) if a.warehouse_id else None,
        warehouse_name=whs.get(int(a.warehouse_id)) if a.warehouse_id else None,
        vendor_serial=a.vendor_serial, inbound_at=a.inbound_at,
        unit_cost=(float(a.unit_cost or 0) if show_cost else None),
    ) for a in rows]


@router.get("/{cid}/stock-source-options", response_model=List[schemas.StockSourceWarehouseOption],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_stock_source_options(cid: int, item_id: int, db: AsyncSession = Depends(get_db)):
    """库存销售下单页「我方源仓」候选（走查 M-12）。

    只返回：启用、自有、非虚拟仓中，该物资**现有可用数量 > 0** 的仓；
    数量物料可用量 = 余额 − 有效预留（不含待检量），一物一码 = 在库且未归属任何供货合同的件数。
    """
    item = await db.get(models.SupplyItem, int(item_id))
    if item is None or int(item.contract_id) != int(cid) or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="供货明细不存在或不属于本合同")
    rows = await order_sources.stock_source_warehouses(db, item)
    return [schemas.StockSourceWarehouseOption(**r) for r in rows]


@router.get("/{cid}/stock-arrival-info", response_model=schemas.StockArrivalInfo,
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def stock_arrival_info(cid: int, order_id: int, db: AsyncSession = Depends(get_db),
                             user: models.User = Depends(get_current_user)):
    """从库存到货信息：物料跟踪方式、剩余未到货量、各仓可用量（扣预留）。"""
    order = await db.get(models.SupplyShipment, int(order_id))
    if order is None or order.contract_id != cid or (order.kind or "") != "order":
        raise HTTPException(404, "供货下单不存在")
    item = await db.get(models.SupplyItem, order.item_id)
    mat = await db.get(models.Material, item.material_id) if item else None
    if item is None or mat is None:
        raise HTTPException(400, "供货明细/物资不存在")
    arrived = await db.scalar(
        select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
            models.SupplyShipment.parent_shipment_id == order.id,
            models.SupplyShipment.kind == "arrive",
            models.SupplyShipment.voided_at.is_(None),
        )
    )
    remaining = max(0.0, float(order.qty or 0) - float(arrived or 0))
    whs = (await db.execute(
        select(models.Warehouse).where(models.Warehouse.is_active.is_(True)).order_by(models.Warehouse.id)
    )).scalars().all()
    show_cost = has_permission(user, "warehouse:read") or has_permission(user, ADMIN_CODE)
    opts = []
    if (mat.tracking_mode or "quantity") != "serial":
        for w in whs:
            if (w.owner_type or "") != models.OWNER_SELF:
                continue
            bal = await stock_reservation.balance_qty(db, int(mat.id), int(w.id))
            res = await stock_reservation.reserved_qty(db, int(mat.id), int(w.id))
            if bal <= 0:
                continue
            uc = None
            if show_cost:
                amt = await db.scalar(
                    select(func.coalesce(func.sum(models.StockBalance.amount), 0)).where(
                        models.StockBalance.material_id == int(mat.id),
                        models.StockBalance.warehouse_id == int(w.id),
                    )
                )
                if bal > 0:
                    uc = float((Decimal(str(amt or 0)) / Decimal(str(bal))).quantize(Decimal("0.000001")))
            opts.append(schemas.StockArrivalWarehouseOption(
                warehouse_id=int(w.id), warehouse_name=w.name,
                qty=float(bal), reserved=float(res), available=float(bal - res),
                unit_cost=uc,
            ))
    return schemas.StockArrivalInfo(
        material_id=int(mat.id), material_name=mat.name,
        tracking_mode=mat.tracking_mode, remaining=remaining, warehouses=opts,
    )


@router.get("/{cid}/sku-conversions", response_model=List[schemas.SkuConversionRead],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_sku_conversions(cid: int, db: AsyncSession = Depends(get_db)):
    return (await db.execute(
        select(models.SupplySkuConversion)
        .where(models.SupplySkuConversion.contract_id == cid)
        .order_by(models.SupplySkuConversion.id.desc())
        .limit(200)
    )).scalars().all()


@router.get("/{cid}/sku-conversions/preview", response_model=schemas.SkuConversionPreview,
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def preview_sku_conversion(
    cid: int, from_item_id: int, to_item_id: int, qty: float,
    db: AsyncSession = Depends(get_db),
):
    contract = await db.get(models.SupplyContract, cid)
    f_it = await db.get(models.SupplyItem, int(from_item_id))
    t_it = await db.get(models.SupplyItem, int(to_item_id))
    if contract is None or f_it is None or t_it is None:
        raise HTTPException(404, "合同或明细不存在")
    return await supply_sku_conversion.preview_convert(
        db, contract=contract, from_item=f_it, to_item=t_it, qty=qty,
    )


@router.post("/{cid}/sku-conversions/{rid}/void", response_model=schemas.SkuConversionRead,
             summary="作废同合同 SKU 转换（反向组装 + 到货回退）")
async def void_sku_conversion(
    cid: int, rid: int, payload: schemas.VoidRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    if not has_permission(current_user, "warehouse:post"):
        raise HTTPException(403, "作废转换需要仓库过账权限（warehouse:post）")
    contract = await db.get(models.SupplyContract, cid)
    if contract is None:
        raise HTTPException(404, "供货合同不存在")
    rec = await db.scalar(
        select(models.SupplySkuConversion).where(
            models.SupplySkuConversion.id == int(rid),
            models.SupplySkuConversion.contract_id == cid,
        ).with_for_update()
    )
    if rec is None:
        raise HTTPException(404, "转换记录不存在")
    await supply_sku_conversion.void_conversion(
        db, contract=contract, rec=rec, reason=payload.reason,
        user_id=int(current_user.id),
    )
    await db.commit()
    await db.refresh(rec)
    return rec


@router.post("/{cid}/sku-conversions", response_model=schemas.SkuConversionRead,
             summary="同合同 SKU 转换（v7 P4）")
async def create_sku_conversion(
    cid: int, payload: schemas.SkuConversionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    """子件已到货 → 仓库组装 → 成品到货；仅限同一份供货合同。"""
    if not has_permission(current_user, "warehouse:post"):
        raise HTTPException(403, "同合同转换需要仓库过账权限（warehouse:post）")
    contract = await db.get(models.SupplyContract, cid)
    if contract is None:
        raise HTTPException(404, "供货合同不存在")
    f_it = await db.get(models.SupplyItem, int(payload.from_item_id))
    t_it = await db.get(models.SupplyItem, int(payload.to_item_id))
    if f_it is None or t_it is None:
        raise HTTPException(400, "子件/成品明细不存在")
    rec = await supply_sku_conversion.convert(
        db, contract=contract, from_item=f_it, to_item=t_it, qty=payload.qty,
        asset_ids=payload.asset_ids, warehouse_id=int(payload.warehouse_id),
        arrival_date=payload.arrival_date, user_id=int(current_user.id),
        remark=payload.remark,
    )
    await db.commit()
    await db.refresh(rec)
    return rec


@router.post("/{cid}/stock-arrivals", response_model=schemas.SupplyShipmentRead,
             summary="从库存确认供货到货（v7 P2）")
async def create_stock_arrival_endpoint(
    cid: int,
    payload: schemas.StockArrivalCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    """选同物料、在库、未分配的实物码 → 生成供货到货并绑定合同（不产生库存移动）。"""
    contract = await db.get(models.SupplyContract, cid)
    if contract is None:
        raise HTTPException(404, "供货合同不存在")
    order = await db.scalar(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == int(payload.order_id),
            models.SupplyShipment.contract_id == cid,
        ).with_for_update()
    )
    if order is None:
        raise HTTPException(404, "供货下单不存在")
    item = await db.get(models.SupplyItem, order.item_id)
    if item is None or item.contract_id != cid:
        raise HTTPException(400, "供货下单的明细不属于本合同")
    ship = await supply_stock_arrival.create_stock_arrival(
        db, contract=contract, item=item, order=order,
        asset_ids=payload.asset_ids,
        qty=(Decimal(str(payload.qty)) if payload.qty is not None else None),
        arrival_date=payload.arrival_date,
        warehouse_id=int(payload.warehouse_id), user_id=int(current_user.id),
        remark=payload.remark,
    )
    return await _shipment_commit_and_read(db, ship, cid, unmatched=False)


@router.get("/{cid}/shipments", response_model=List[schemas.SupplyShipmentRead],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_shipments(cid: int,
                         response: Response,
                         limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                         offset: int = Query(0, ge=0, description="偏移量"),
                         db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数；切片在富化前完成。"""
    ships = await paginate(
        db,
        select(models.SupplyShipment).where(models.SupplyShipment.contract_id == cid)
        .order_by(models.SupplyShipment.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    items = (
        {i.id: i for i in (await db.execute(
            select(models.SupplyItem).where(models.SupplyItem.id.in_({s.item_id for s in ships}))
        )).scalars().all()}
        if ships else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    # 一次性查回 created_by 对应的用户名（避免 N+1），供打印单据展示「下单账号」
    creator_ids = {s.created_by for s in ships if s.created_by is not None}
    creators = (
        {u.id: u.username for u in (await db.execute(
            select(models.User.id, models.User.username).where(models.User.id.in_(creator_ids))
        )).all()}
        if creator_ids else {}
    )
    out = []
    for s in ships:
        sr = schemas.SupplyShipmentRead.model_validate(s)
        it = items.get(s.item_id)
        sr.material_code = mats[it.material_id].code if it and it.material_id in mats else None
        sr.creator = creators.get(s.created_by)  # 下单账号（无则 None）
        out.append(sr)
    # 联动采购单分叉可见性（方案 D）：把「已被单独编辑过」的联动采购单日期查回来。
    # 只在**与本单确实不同**时回填 —— 若采购侧改后又改回同一个值，两侧其实一致，
    # 显示一句多余的「采购侧已单独调整」反而是噪声。
    _sids = [s.id for s in ships]
    if _sids:
        # P2d-1a：优先按新外键取联动采购单；再并入历史匹配行（P2d-2 删）
        _rows = (await db.execute(
            select(models.PurchaseOrder.id, models.PurchaseOrder.supply_shipment_id,
                   models.PurchaseOrder.expected_date)
            .where(
                models.PurchaseOrder.supply_shipment_id.in_(_sids),
                models.PurchaseOrder.expected_date_edited_at.isnot(None),
                models.PurchaseOrder.voided_at.is_(None),  # B4-10：作废联动采购单不参与回填
            ).order_by(models.PurchaseOrder.id)
        )).all()
        # 1:N（多张联动采购单）时按 id 升序「后者覆盖」= 取最新 id 的未作废单（B4-10 明确取值规则）
        _edited = {sid: ed for _oid, sid, ed in _rows if ed is not None}
        _by_ship = {s.id: s for s in ships}
        for sr in out:
            ed = _edited.get(sr.id)
            if ed is None:
                continue
            src = _by_ship.get(sr.id)
            # 到货记录（kind='arrive'）本身无 expected_date，语义上不参与联动比对
            if src is not None and src.kind == "order" and ed != src.expected_date:
                sr.linked_purchase_expected_date = ed
    # 0108：发货仓名（到货行 from_warehouse_id 为空 = 继承下单，前端显示「同下单」）
    await fill_warehouse_names(db, out, fields=(("from_warehouse_id", "from_warehouse_name"),))
    await order_sources.fill_stock_sources(db, out)   # 走查 M-12：分仓来源明细
    for sr in out:
        if sr.kind == "arrive" and not sr.from_warehouse_name:
            parent = next((x for x in out if x.id == sr.parent_shipment_id), None)
            sr.from_warehouse_name = parent.from_warehouse_name if parent else None
            if parent is not None:
                sr.receiver = sr.receiver or parent.receiver
    # 0108：到货自动生成的出库单号/状态（下单行为 None）
    await links.fill_live_docs(db, out, links.SOURCE_SUPPLY_ARRIVAL)
    return out


@router.patch("/{cid}/shipments/{sid}", response_model=schemas.SupplyShipmentRead,
              summary="编辑供货下单/到货记录（限定安全字段）")
async def update_shipment(
    cid: int,
    sid: int,
    payload: schemas.ShipmentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """编辑供货下单/到货记录的「安全字段」，不改数量、不改采购关联。

    可改（仅列在 ShipmentUpdate 内的字段）：serial_numbers / remark / receiver /
    shipment_date / expected_date。
    不可改（保持 immutable）：qty / purchase_item_id / purchase_contract_no / kind /
    item_id / shipment_no —— 改数量或改采购关联唯一路径是「删除重下」。

    - serial_numbers 沿用既有校验（行数须等于到货数量、不得重复）；若该记录联动生成了
      采购到货则同步更新其序列号（溯源一致，不新增记录、不改数量，故不追加采购合同 ACL）。
    - expected_date 走方案 D：本身受「不早于下单日期」校验，并同步给仍处于派生状态的
      联动采购单（未被单独编辑过的），同步跨合同写采购侧，故需要目标采购合同的
      effective purchase:write（依赖 perms_map）。
    - 其余字段为文本/日期，零级联、不影响任何余量链，即便已到货也能改。
    - 仅写入「实际提供」的字段（model_dump(exclude_unset=True)），未提供的字段原样保留。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    ship = await db.scalar(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == sid, models.SupplyShipment.contract_id == cid
        ).with_for_update()
    )
    if not ship:
        raise HTTPException(status_code=404, detail="记录不存在")
    if ship.voided_at is not None:  # B4-13：作废是终态，不可再编辑
        raise HTTPException(status_code=400, detail="该下单/到货记录已作废，不可编辑")
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="未提供任何要修改的字段")
    # serial_numbers 单独校验 + 联动同步（与其余安全字段走不同逻辑）
    if "serial_numbers" in data:
        err = number_checks.validate_serials(payload.serial_numbers, ship.qty)
        if err:
            raise HTTPException(status_code=400, detail=err)
        clean = number_checks.clean_serials(payload.serial_numbers)
        ship.serial_numbers = clean
        await db.execute(
            text("UPDATE purchase_arrivals SET serial_numbers = :s WHERE supply_shipment_id = :sid"),
            {"s": clean, "sid": sid},
        )
        # 联动到货的序列号变了，已建码的实物必须跟着变 —— 否则「采购侧单据一套、实物一套」。
        # 链路与采购到货编辑端点同一收口（asset_service），这里不写第二套资产规则。
        linked = (await db.execute(
            select(models.PurchaseArrival.id, models.PurchaseArrival.item_id)
            .where(models.PurchaseArrival.supply_shipment_id == sid)
        )).all()
        for arr_id, item_id in linked:
            mv = await wh_movement.movement_of_source(
                db, links.SOURCE_PURCHASE_ARRIVAL, int(arr_id)
            )
            if mv is None:
                continue
            p_item = await db.get(models.PurchaseItem, item_id)
            if p_item is None:
                continue
            await asset_service.sync_vendor_serials_for_doc(
                db, doc_type="movement", doc_id=int(mv.id),
                material_id=int(p_item.material_id),
                serials=number_checks.split_serial_lines(clean),
            )
        data.pop("serial_numbers")
    # 仅写提供了的安全字段（qty/kind/... 不在 schema 内，无法传入）
    # 方案 D（2026-10-16）：expected_date 现在**同步**给仍处于派生状态的联动采购单 ——
    # 采购侧从未单独编辑过（expected_date_edited_at IS NULL）时，它是本单的派生值，
    # 跟着走；已被单独编辑过的采购单是独立单据，不再被同步（避免一次编辑静默改两份
    # 已独立的业务数据），其差异由供货侧列表展示「采购侧已单独调整为 X」让分叉可见。
    # 跨合同 ACL：同步会写目标采购合同数据，须有该合同 effective purchase:write。
    # ⚠️ 校验必须用**生效后的组合值**（新值优先，未提供的字段沿用库中原值）：
    #    只改 expected_date 而不改 shipment_date 时，基准是库里的下单日期；
    #    只改 shipment_date 而不改 expected_date 时，基准是新下单日期 —— 两条路径都要拦。
    eff_ship = data.get("shipment_date", ship.shipment_date)
    eff_expected = data.get("expected_date", ship.expected_date)
    expected_date_guard(eff_ship, eff_expected, "下单日期")
    if "expected_date" in data:
        await _sync_linked_purchase_orders(
            db, ship, eff_expected, current_user, perms_map,
        )
    for k, v in data.items():
        setattr(ship, k, v)
    ship.updated_at = func.now()
    await db.commit()
    await db.refresh(ship)
    ret = schemas.SupplyShipmentRead.model_validate(ship)
    await fill_creator(db, [ret])
    return ret


@router.delete("/{cid}/shipments/{sid}", response_model=schemas.SupplyShipmentRead,
               summary="删除供货下单/到货记录（级联清除联动生成的数据）")
async def delete_shipment(
    cid: int,
    sid: int,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """删除一条供货下单/到货记录，并按业务规则级联清理联动生成的数据。

    守卫顺序（任一不满足 → 400，不删）：
      1. 记录存在、归属本合同；
      2a. 本下单已有供货到货（按本单号 order_no）→ 400 引导先删到货；
      2b. 本到货已有移交记录（transfer_records.shipment_id）→ 400 引导先删移交；
      2c. 本到货已联动生成采购到货（purchase_arrivals.supply_shipment_id）→ 400 引导先处理；
      3. 供需匹配引用：source != 'auto_ship' 的匹配引用本单 → 400 引导先在匹配页移除；
          source == 'auto_ship' 的匹配 → 进入级联删除；
      4. 联动采购到货：从 auto_ship 匹配取 purchase_order_id → 对应采购下单 order_no
         已有采购到货 → 400 引导先处理采购到货。

    跨合同 ACL（联动时必做）：删联动生成的采购下单会改写目标采购合同数据，须校验
    effective purchase:write（_ensure_purchase_write），否则拥有 supply:write 但无
    目标采购合同权限的用户可借删除跨合同改数据。

    级联执行（同一事务，末尾单次 commit，与 create_shipment 同口径）：
      ① 删 auto_ship 匹配行；
      ② 删联动 PurchaseOrder；
      ③ UPDATE purchase_items SET ordered_qty = ordered_qty - po.qty WHERE id == po.item_id
         （加 WHERE ordered_qty >= po.qty 防御；因第 4 步已挡到货，此处必成立；rowcount==0 即 400）；
      ④ 按 kind 回退 supply_items 累计量（delivered_qty/arrived_qty —— create_shipment 写② 的逆操作；
         守卫已保证删除合法，正常路径必成立；rowcount==0 即 400，不静默丢回退）；
      ⑤ 删 ship；
      ⑥ commit()。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    ship = await db.scalar(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == sid, models.SupplyShipment.contract_id == cid
        ).with_for_update()
    )
    if not ship:
        raise HTTPException(status_code=404, detail="记录不存在")
    # 守卫 -1（2026-12-28 走查 H-02）：作废行不可再删除 —— 作废时已回退过累计量，
    # 再删会二次扣减 delivered_qty / arrived_qty（并二次删联动采购单）。作废即终态。
    if ship.voided_at is not None:
        raise HTTPException(status_code=400,
                            detail="该下单/到货已作废，不能再删除（作废时已回退累计量）")
    # 守卫 0（P0/R-0228）：已打印的单据不允许删除 —— 删了号会被重新分配，与纸面单据冲突。
    # ⚠️ 必须在任何写操作之前：下面的级联会真删行。
    await refuse_if_printed(db, label=f"单据 {ship.shipment_no}", record_no=ship.shipment_no)

    # 守卫 0b（0108）：草稿出库单随源单一起作废（无库存影响）；已过账的仍拦 ——
    #   直接删会留下指向不存在单据的库存流水（`wh_outbound_orders.source_id` 是纯 int，没有 FK 能拦住）。
    if ship.kind == "arrive":
        await links.void_draft_live_doc(db, links.SOURCE_SUPPLY_ARRIVAL, sid, reason="源到货删除")
        await links.assert_no_live_doc(db, links.SOURCE_SUPPLY_ARRIVAL, sid, action="删除")

    # 守卫 2a/2b/2c：按 kind 分流
    if ship.kind == "order":
        arrived = await db.scalar(
            select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
                models.SupplyShipment.contract_id == cid,
                models.SupplyShipment.voided_at.is_(None),  # R-0239 V4：作废行不算数
                models.SupplyShipment.kind == "arrive",
                models.SupplyShipment.order_no == ship.shipment_no,
            )
        )
        if Decimal(arrived or 0) > 0:
            raise HTTPException(
                status_code=400,
                detail=f"该下单已有供货到货（{Decimal(arrived or 0)}），请先删除对应到货后再删除下单",
            )
    else:  # arrive
        tr = await db.scalar(
            select(func.count(models.TransferRecord.id)).where(
                models.TransferRecord.shipment_id == sid,
                models.TransferRecord.voided_at.is_(None),  # R-0239 V4：作废行不算数
            )
        )
        if tr:
            raise HTTPException(
                status_code=400,
                detail="该到货记录已有关联移交，请先删除移交记录后再删除到货",
            )
        pa = await db.scalar(
            select(func.count(models.PurchaseArrival.id)).where(
                models.PurchaseArrival.supply_shipment_id == sid,
                models.PurchaseArrival.voided_at.is_(None),  # R-0239 V4：作废行不算数
            )
        )
        if pa:
            raise HTTPException(
                status_code=400,
                detail="该到货记录已联动生成采购到货，请先处理对应采购到货后再删除",
            )

    # 守卫 3：P2d-2 匹配表已删，不再有手工匹配引用需要拦截

    # 守卫 4：联动采购到货（P3：1:N 逐张级联）
    linked_pos = (await db.execute(
        select(models.PurchaseOrder)
        .where(
            models.PurchaseOrder.supply_shipment_id == sid,
            models.PurchaseOrder.voided_at.is_(None),
        )
        .order_by(models.PurchaseOrder.id)
    )).scalars().all()
    for lp in linked_pos:
        # 守卫 0（P0/R-0228）：级联删除的联动采购单打印过就必须拦
        await refuse_if_printed(
            db, label=f"联动采购下单 {lp.order_no}", record_no=lp.order_no
        )
        pa_cnt = await db.scalar(
            select(func.count(models.PurchaseArrival.id)).where(
                models.PurchaseArrival.purchase_order_id == lp.id,
                models.PurchaseArrival.voided_at.is_(None),
            )
        )
        if pa_cnt:
            raise HTTPException(
                status_code=400,
                detail="该下单联动生成的采购下单已存在采购到货，请先处理采购到货后再删除",
            )
        # 跨合同 ACL：逐张校验目标采购合同
        _ensure_purchase_write(current_user, perms_map, lp.contract_id)

    # 构造返回（删除前快照，避免 delete+commit 后实例失效导致 refresh/model_validate 失败）
    ret = schemas.SupplyShipmentRead.model_validate(ship)
    await fill_creator(db, [ret])

    # 级联执行（同一事务，末尾单次 commit）：逐张回退 + 回收号 + 解链作废到货 + 删除
    for lp in linked_pos:
        res_po = await db.execute(
            text(
                "UPDATE purchase_items SET ordered_qty = round(CAST(ordered_qty - :q AS NUMERIC), 4) "
                "WHERE id = :iid AND ordered_qty >= :q"
            ),
            {"q": lp.qty, "iid": lp.item_id},
        )
        if res_po.rowcount == 0:  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
            raise HTTPException(
                status_code=400,
                detail="采购明细已下单量不足，无法回退删除，请先核对采购侧数据",
            )
        if lp.order_no:
            await release_no(db, lp.order_no)
        await db.execute(
            sa_update(models.PurchaseArrival)
            .where(
                models.PurchaseArrival.purchase_order_id == lp.id,
                models.PurchaseArrival.voided_at.is_not(None),
            )
            .values(purchase_order_id=None)
        )
        await db.delete(lp)

    # 审计 P0-2 + H5：按 create_shipment 的同一份口径回退供货明细累计过的**全部**列
    # （v7 起每张单据只累计一列：order→delivered_qty、arrive→arrived_qty，写几列退几列）。
    # ⚠️ 本端点**不走** revert_supply_item_qty：它内部经 revert_accum 固定抛 409，
    #    而删除的既有契约要求「累计量不足」返回 400 +「供货明细累计量不足」。
    #    数量列口径仍由 _shipment_qty_columns 统一提供（与下单写入、作废回退同源）；
    #    void_shipment 及其余 revert_accum 调用方仍为 409。
    for col in _shipment_qty_columns(ship.kind, ship.fulfillment):
        res_item = await db.execute(
            text(
                f"UPDATE supply_items SET {col} = round(CAST({col} - :q AS NUMERIC), 4) "
                f"WHERE id = :iid AND {col} >= :q"
            ),
            {"q": ship.qty, "iid": ship.item_id},
        )
        if res_item.rowcount == 0:  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
            raise HTTPException(
                status_code=400,
                detail="供货明细累计量不足，无法回退删除，请先核对供货侧数据",
            )
    # 登记表（R-0229）：显式回收本单的号。已打印的在守卫 0（P0）处已被拒，这里再兜一层
    if ship.shipment_no:
        await release_no(db, ship.shipment_no)
    if ship.kind == "arrive":
        # v7 P3：到货删除 → 释放数量物料预留（无预留则 0 行）
        await stock_reservation.release_shipment(db, ship.id)
    await db.delete(ship)
    await db.commit()
    return ret


@router.post("/{cid}/shipments/{sid}/void", response_model=_VoidShipmentResult,
             summary="作废供货下单/到货（默认不冲销库存；回退累计量；联动采购单同事务一并作废）")
async def void_shipment(
    cid: int,
    sid: int,
    payload: schemas.VoidRequest,
    reverse_stock: bool = Query(False, description="显式为 true 且具备 warehouse:post 时才冲销已过账库存并生成反向流水"),
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """**作废**一条供货下单/到货（R-0239）。通用语义见 `app/doc_void.py`、设计见方案 §13。

    与 `delete_shipment` 的关键差别（同 `void_order` 的三条，另加一条本表特有的）：
      · 行保留、单号 `live→voided`；删除是 `live→recycled`。
      · **所有「下游已存在」判据排除已作废行**（V4）：作废的到货/移交/采购到货不得再阻断开单作废，
        否则「作废掉下游」会把上游永久锁死。
      · **联动采购下单同事务一并作废**（一对一伙伴单；留一侧会让 `purchase_items.ordered_qty`
        被一张已取消的单永久占住）。
      · ⚠️ 本表 `kind` 两态共用一个 `voided_at`，回退列按 kind 分流：
        `order → delivered_qty`、`arrive → arrived_qty`（与 `create_shipment` 的累加镜像）。
    """
    # H2：默认只作废业务单据、不动库存；仅显式请求且持有 warehouse:post 才冲销。
    want_reverse = bool(reverse_stock)
    can_post = has_permission(current_user, "warehouse:post")
    stock_reversed = False
    stock_reverse_note = ""
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    ship = await db.scalar(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == sid, models.SupplyShipment.contract_id == cid
        ).with_for_update()
    )
    if not ship:
        raise HTTPException(status_code=404, detail="记录不存在")
    # 幂等：已作废直接返回，不再回退累计量、也不再冲销库存
    if ship.voided_at is not None:
        ret = schemas.SupplyShipmentRead.model_validate(ship)
        await fill_creator(db, [ret])
        return _VoidShipmentResult(
            **ret.model_dump(), stock_reversed=False,
            stock_note="单据此前已作废，本次未改动库存与流水",
        )

    # 守卫 1a/1b/1c：按 kind 分流（全部排除已作废行）
    if ship.kind == "order":
        arrived = await db.scalar(
            select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
                models.SupplyShipment.contract_id == cid,
                models.SupplyShipment.kind == "arrive",
                models.SupplyShipment.order_no == ship.shipment_no,
                models.SupplyShipment.voided_at.is_(None),
            )
        )
        if Decimal(arrived or 0) > 0:
            raise HTTPException(
                status_code=400,
                detail=f"该下单仍有未作废的供货到货（{Decimal(arrived or 0)}），请先作废对应到货",
            )
    else:  # arrive
        tr = await db.scalar(
            select(func.count(models.TransferRecord.id)).where(
                models.TransferRecord.shipment_id == sid,
                models.TransferRecord.voided_at.is_(None),
            )
        )
        if tr:
            raise HTTPException(
                status_code=400,
                detail="该到货记录仍有未作废的移交记录，请先作废对应移交",
            )
        pa = await db.scalar(
            select(func.count(models.PurchaseArrival.id)).where(
                models.PurchaseArrival.supply_shipment_id == sid,
                models.PurchaseArrival.voided_at.is_(None),
            )
        )
        if pa:
            raise HTTPException(
                status_code=400,
                detail="该到货记录仍联动生成了未作废的采购到货，请先作废对应采购到货",
            )

    # 守卫 1d（0108）：草稿出库单随源单一起作废；已过账的必须先人工冲销。
    #   到货 → 出库单；下单行本身不生成仓库单据，故只对到货分支校验。
    if ship.kind == "arrive":
        # v7 P3：到货作废 → 释放该到货的数量预留
        await stock_reservation.release_shipment(db, sid)
        await links.void_draft_live_doc(db, links.SOURCE_SUPPLY_ARRIVAL, sid, reason=payload.reason)
        await links.assert_no_live_doc(db, links.SOURCE_SUPPLY_ARRIVAL, sid)
        # H2：冲销统一移动单默认不执行；仅显式请求且持有 warehouse:post 才回滚
        # 已过账库存并写反向流水，否则只作废业务单据（库存与流水保持不变）。
        if want_reverse and can_post:
            rev = await wh_movement.void_movement_of_source(
                db, links.SOURCE_SUPPLY_ARRIVAL, sid, current_user.id, payload.reason
            )
            stock_reversed = rev is not None
            if not stock_reversed:
                stock_reverse_note = (
                    "该单据没有可冲销的已过账移动单（尚未生成或已作废），"
                    "库存与流水保持不变"
                )

    # 守卫 2：P2d-2 匹配表已删，不再有手工匹配引用需要拦截

    # 守卫 3：联动采购下单（P3：1:N 逐张校验/回退）
    linked_pos = (await db.execute(
        select(models.PurchaseOrder)
        .where(
            models.PurchaseOrder.supply_shipment_id == sid,
            models.PurchaseOrder.voided_at.is_(None),
        )
        .order_by(models.PurchaseOrder.id)
    )).scalars().all()
    for lp in linked_pos:
        pa_cnt = await db.scalar(
            select(func.count(models.PurchaseArrival.id)).where(
                models.PurchaseArrival.purchase_order_id == lp.id,
                models.PurchaseArrival.voided_at.is_(None),
            )
        )
        if pa_cnt:
            raise HTTPException(
                status_code=400,
                detail="该下单联动生成的采购下单仍有未作废的采购到货，请先作废采购到货",
            )
        _ensure_purchase_write(current_user, perms_map, lp.contract_id)

    # v6：作废自动反推生成的供货到货单时释放来源行，让采购到货件数回到池中
    # （设计稿 §3）；数量链回退由下方 revert_supply_item_qty 承担。
    # 纯供货手工到货单没有 sources ⇒ helper 返回 0，行为不变。
    if ship.kind == "arrive":
        await release_sources_for_shipment(db, int(ship.id))
    # 回退 + 置位（先本单、再逐张联动采购单）
    await revert_supply_item_qty(
        db, ship, label=f"作废供货{'到货' if ship.kind == 'arrive' else '下单'}",
    )
    await mark_voided(db, ship, ship.shipment_no,
                      reason=payload.reason, actor_id=current_user.id)
    for lp in linked_pos:
        await revert_accum(
            db, table="purchase_items", column="ordered_qty",
            item_id=lp.item_id, delta=lp.qty, label="作废联动采购下单",
        )
        await mark_voided(db, lp, lp.order_no,
                          reason=f"随{ship.shipment_no}作废：{payload.reason}"[:200],
                          actor_id=current_user.id)
    await db.commit()
    await db.refresh(ship)
    ret = schemas.SupplyShipmentRead.model_validate(ship)
    await fill_creator(db, [ret])
    return ret


# ------------------------- 移交记录 -------------------------
