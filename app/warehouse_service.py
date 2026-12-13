"""业务单据 → 仓库单据的**生成**逻辑（与 `warehouse_links` 的判重/守卫配套）。

为什么要独立成模块
------------------
到货保存时要「同一事务」自动生成仓库单据。这份逻辑早期写在 `routers/warehouse.py`
的路由函数里，跨路由无法复用；抽成 service 之后：

- `routers/purchase.py` / `routers/supply.py` 在到货落库的**同一事务**里直接调用，
  到货与仓库单据一起成或一起败 —— 不存在「忘了点按钮」这一中间状态；
- `seed.py` 的演示数据走同一组入口，保证演示库与真实库的不变量一致。

⚠️ **不存在「手动生成仓库单据」的 HTTP 端点**：原 `from-*` 补偿入口已随 v4 删除
（2026-11-09 一并清掉其残留 schema `FromSourceIn`）。新增业务单据类型时，应在该业务
落库的事务内调用本模块，**不要**旁路插入移动单。

**本模块不 commit**：事务边界归调用方。service 只 `flush` 拿 id。
"""
from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from .domain_errors import InvalidError, NotFoundError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import TRANSFER_VOID
from . import warehouse_bom as bom
from . import warehouse_links as links
from . import warehouse_movement as movement
from .money import _d, r2, r4
from .number_checks import split_serial_lines

logger = logging.getLogger(__name__)

_ZERO = Decimal(0)
_Q6 = Decimal("0.000001")


def _q2(x) -> Decimal:
    return _d(r2(x))


def _q4(x) -> Decimal:
    return _d(r4(x))


def _q6(x) -> Decimal:
    return _d(x).quantize(_Q6, rounding=ROUND_HALF_UP)


async def _ensure_id(db: AsyncSession, obj) -> None:
    """调用方可能只 `db.add()` 还没 flush（业务路由末尾才唯一 commit），这里补一次。"""
    if getattr(obj, "id", None) is None:
        await db.flush()


# ============================== 共用解析 ==============================
async def material_has_bom(db: AsyncSession, material_id: Optional[int]) -> bool:
    """该物料是否是有启用 BOM 的成品（决定供货到货是否生成移动单）。"""
    return await bom.material_has_bom(db, material_id)


async def assert_supply_customer_warehouse(
    db: AsyncSession, contract: Optional[models.SupplyContract], wh: models.Warehouse
) -> None:
    """客户仓的货只能交付给该仓所有者。

    为什么必须硬拦：客户仓出库的 `to_customer_id` 按设计**留空**（客户由
    `warehouses.owner_customer_id` 推导）。若不校验，「给客户 A 的单从客户 B 的仓发出」
    不会报错 —— 货记到 B 名下、A 的交付统计缺失，而数据完全自洽，§4.5 的四组对账
    一组都抓不到。所以只能在这里拦。

    到货**保存**时也调用本函数（错误应当在「选仓」那一刻暴露，而不是等到点生成）。
    """
    if wh.owner_type != "customer":
        return
    if contract is not None and wh.owner_customer_id == contract.customer_id:
        return
    owner = await db.get(models.Customer, wh.owner_customer_id) if wh.owner_customer_id else None
    raise InvalidError(f"发货仓「{wh.name}」属于客户 {owner.name if owner else '（未绑定所有者）'}，" f"与本合同的客户不一致。客户仓的货只能交付给该仓所有者；" f"请改选自有仓，或改选本合同客户的仓")


# ============================== 往来单位仓（自愈） ==============================
async def ensure_party_warehouse(
    db: AsyncSession,
    *,
    owner_type: str,
    owner_id: Optional[int],
    require_active: bool = True,
    create_if_missing: bool = True,
) -> Optional[models.Warehouse]:
    """返回客户/供应商名下**可用的仓**；没有仓时按需补建虚拟仓（**不 commit**）。

    这是「往来单位无仓」的唯一自愈入口 —— 档案建立时的自动建仓、采购到货的供应商仓
    解析、供货下单/移交的目的仓解析全部走这里，避免三处各写一遍而口径漂移。

    口径（2026-11-28，配合「仓库 × 合同」复核）：
    - 查询**不过滤启用状态**，按「启用 > 默认 > id」取第一行 ⇒ 停用的仓不会被同码重建
      （旧实现只看启用仓，停用后按 `SUP-V{id}` 重建会撞 `uq_wh_code`，整条到货 500）；
    - 有仓但**全部停用** ⇒ `require_active=True` 时 400 且点名是「已停用」，
      **不自动补建第二个**（否则同一客户两份台账，交付统计被拆散）；
    - 完全没有仓 ⇒ 建一个 `CUS-V{id}` / `SUP-V{id}` 虚拟仓（与建档时同码同语义）；
    - `create_if_missing=False` 时返回 None，供"只查不建"的调用方使用。

    Raises:
        DomainError: 往来单位不存在 / 其仓已全部停用（`require_active=True`）时 400。
    """
    if owner_type not in ("customer", "supplier"):
        raise ValueError(f"ensure_party_warehouse 只服务客户/供应商，收到 {owner_type!r}")
    if not owner_id:
        raise InvalidError(f"{'客户' if owner_type == 'customer' else '供应商'}信息缺失，无法确定仓库")

    cond = (
        models.Warehouse.owner_customer_id == owner_id
        if owner_type == "customer"
        else models.Warehouse.owner_supplier_id == owner_id
    )
    rows = (await db.execute(
        select(models.Warehouse)
        .where(models.Warehouse.owner_type == owner_type, cond)
        .order_by(models.Warehouse.is_active.desc(),
                  models.Warehouse.is_default.desc(),
                  models.Warehouse.id)
    )).scalars().all()
    if rows:
        chosen = rows[0]
        if not chosen.is_active and require_active:
            label = "客户" if owner_type == "customer" else "供应商"
            names = "、".join(w.name for w in rows if not w.is_active)
            raise InvalidError(f"{label}名下的仓已全部停用（{names}），不能用于新单据；" f"请到「仓库管理」启用其中一个（不会自动新建，以免同一{label}出现两份台账）")
        return chosen

    if not create_if_missing:
        return None

    party = await db.get(models.Customer if owner_type == "customer" else models.Supplier, owner_id)
    if party is None:
        raise InvalidError(f"{'客户' if owner_type == 'customer' else '供应商'}不存在，无法确定仓库")
    prefix = "CUS" if owner_type == "customer" else "SUP"
    base = f"{prefix}-V{owner_id}"[:40]
    code = base
    # 编码唯一：同 owner 无仓时仍可能与"换过所有者的历史仓"撞码（uq_wh_code）。
    # 逐级加后缀，避免因一个历史脏行让整条到货/下单 500。
    for i in range(2, 10):
        if not await db.scalar(select(models.Warehouse.id).where(models.Warehouse.code == code)):
            break
        code = f"{base}-{i}"[:40]
    wh = models.Warehouse(
        code=code,
        # R-0320：party 是 Customer|Supplier 联合（动态类型），getattr 表达"两者都有 name"
        name=f"{getattr(party, 'name', '')}-虚拟仓"[:120],
        warehouse_type="temp",
        owner_type=owner_type,
        owner_customer_id=owner_id if owner_type == "customer" else None,
        owner_supplier_id=owner_id if owner_type == "supplier" else None,
        is_virtual=True,
        is_default=True,
        is_active=True,
        remark="往来单位无仓时自动创建的虚拟仓（合同流程兜底；可在仓库管理改名/另建实体仓）",
    )
    db.add(wh)
    await db.flush()
    return wh


# ============================== 采购到货 → 移动单（供应商仓 → 目的仓） ==============================
async def _supplier_warehouse(db: AsyncSession, supplier_id: Optional[int]) -> int:
    """取供应商仓（委托 `ensure_party_warehouse`，保留本函数仅为调用点语义清晰）。

    M5 的教训已收进 `ensure_party_warehouse`：查仓不过滤启用状态（避免同码重建撞
    `uq_wh_code`）；但"复用停用仓"并**不能**让到货通过 —— 建移动单时
    `warehouse_movement._warehouse()` 会拒绝停用仓。故这里改为**显式 400**，
    文案直接说「已全部停用，请启用」，不再留下"日志里说复用、用户看到失败"的假自愈。
    """
    if not supplier_id:
        raise InvalidError("供应商信息缺失，无法确定供应商仓")
    wh = await ensure_party_warehouse(db, owner_type="supplier", owner_id=supplier_id)
    if wh is None:
        # R-0320：返回类型是 Optional —— 供应商没有可用仓时这里原来会 AttributeError
        raise InvalidError(
            f"供应商 #{supplier_id} 没有可用仓：请到供应商档案重新保存一次以生成虚拟仓"
        )
    return int(wh.id)


async def _purchase_order_of_arrival(
    db: AsyncSession, arrival: models.PurchaseArrival
) -> Optional[models.PurchaseOrder]:
    if not arrival.order_no:
        return None
    return await db.scalar(
        select(models.PurchaseOrder)
        .where(
            models.PurchaseOrder.order_no == arrival.order_no,
            models.PurchaseOrder.contract_id == arrival.contract_id,
        )
        .limit(1)
    )


async def create_movement_from_purchase_arrival(
    db: AsyncSession,
    arrival: models.PurchaseArrival,
    user_id: Optional[int],
    *,
    remark: Optional[str] = None,
) -> models.WhTransferOrder:
    """采购到货 → 移动单（供应商仓出、目的仓入；一步；**不 commit**）。

    - 源仓：到货单 `from_warehouse_id` → 采购下单的供应商仓 → 供应商默认仓；
    - 目的仓：到货单 `warehouse_id`；
    - v6 起**采购到货是唯一实物事实**：供货到货由它自动反推派生、不再生成供货侧
      移动单，也不再「共用同一张移动单」。`arrival.supply_shipment_id` 只是旧反向
      联动留下的展示快照，不参与本函数的判重/复用。
    """
    await _ensure_id(db, arrival)
    if arrival.voided_at is not None:
        raise InvalidError("该到货单已作废，不能生成移动单")

    existing = await movement.movement_of_source(
        db, links.SOURCE_PURCHASE_ARRIVAL, arrival.id
    )
    if existing is not None:
        return existing

    p_item = await db.get(models.PurchaseItem, arrival.item_id)
    if p_item is None:
        raise NotFoundError("采购明细不存在，无法生成移动单")
    contract = await db.get(models.PurchaseContract, arrival.contract_id)
    supplier_id = contract.supplier_id if contract is not None else None

    to_wh_id = int(arrival.warehouse_id)
    from_wh_id = arrival.from_warehouse_id
    if not from_wh_id:
        po = await _purchase_order_of_arrival(db, arrival)
        from_wh_id = po.from_warehouse_id if po is not None else None
    if not from_wh_id:
        from_wh_id = await _supplier_warehouse(db, supplier_id)

    qty = _q4(arrival.qty)
    # 到货录入的厂商序列号（选填，行数必须 = qty，由 pur_arrival 的 validate_serials 保证）。
    # 一路传到建码处写入 InventoryAsset.vendor_serial —— 不落移动单，避免第三套真源。
    serials = split_serial_lines(arrival.serial_numbers)
    item = {
        "material_id": p_item.material_id,
        "qty": qty,
        "unit_cost": _d(p_item.unit_price),
    }

    # ---------- 复用已有移动单：只在「同一次收货被两边各描述一次」时 ----------
    # P2c：判据改为**直接外键链**（`arrival.supply_shipment_id` → 该供货到货的移动单），
    # 不再读 `match_row.movement_id`（匹配行在 P2d 会整表删除，读路径不能继续依赖它）。
    #
    # ⚠️ 不要退回旧判据「匹配行已有 movement_id 就复用」：手工录入的第二批到货
    #    （supply_shipment_id 为空）会被当成「已经记过账」，只挂链接、不生成移动单
    #    ⇒ 单据显示到货、库存没动，且对账查不出来（移动单链接是存在的）。
    #    实测：AR-005 到备用仓 1 台、AR-006 到主仓 1 台，两张都被吞掉，采购侧已到货
    #    7 台而库存只有 5 台。见 docs/VERIFY_contract_flow_2026-11-08.md 问题 2。
    if arrival.supply_shipment_id is not None:
        mv = await movement.movement_of_source(
            db, links.SOURCE_SUPPLY_ARRIVAL, int(arrival.supply_shipment_id)
        )
        if mv is not None and mv.status != TRANSFER_VOID:
            # 联动到货与供货到货是同一次收货，目的仓必须一致；不一致说明有人改了单据，
            # 继续挂上去就会把货记到别的仓，宁可拒绝。
            if int(mv.to_warehouse_id) != to_wh_id:
                raise InvalidError(f"该到货由供货到货联动生成，实际到仓必须与关联移动单 {mv.order_no} 的" f"目的仓一致；如需入其它仓请改供货到货的目的仓后重录")
            await movement.link_source(
                db, mv, links.SOURCE_PURCHASE_ARRIVAL, arrival.id, arrival.arrival_no
            )
            return mv

        # ---------- ①b 直供流（API 可达）：复用「同 PO 下同批次的手工采购到货移动单」 ----------
        # 场景（实测）：下单 12（带 purchase_item）→ 先**手工**录采购到货 6（移动单 A，无供货外键）
        # → 再录供货到货 6。供货到货会反向联动再写一条采购到货 6（带 `supply_shipment_id`），
        # 它此刻找不到供货到货的移动单；若直接新建，就会产出第二张移动单 B ⇒ 供应商仓扣 12、
        # 库存翻倍（实物只有 6）。故先找 A：同 PO、**同数量**、同目的仓、且未被任何供货到货占用。
        # 「数量一致」是批次判据：部分数量不同（先到 6、本次 5）视为不同批次，**有意不复用**，
        # 避免把两笔实收合并成一张移动单。
        # ⚠️ 只在本分支（`arrival.supply_shipment_id` 非空，即反向联动生成的到货）执行；
        #    手工到货一律各自生成移动单（AR-005/AR-006 教训不能动）。
        po_for_reuse = await _purchase_order_of_arrival(db, arrival)
        if po_for_reuse is not None:
            cands = (await db.execute(
                select(models.PurchaseArrival)
                .where(
                    models.PurchaseArrival.purchase_order_id == po_for_reuse.id,
                    models.PurchaseArrival.id != arrival.id,
                    models.PurchaseArrival.voided_at.is_(None),
                )
                .order_by(models.PurchaseArrival.id)
            )).scalars().all()
            reusable: list[models.WhTransferOrder] = []
            for cand in cands:
                if abs(_q4(cand.qty) - _q4(arrival.qty)) > 1e-9:
                    continue
                mv_c = await movement.movement_of_source(
                    db, links.SOURCE_PURCHASE_ARRIVAL, cand.id
                )
                if mv_c is None or mv_c.status == TRANSFER_VOID:
                    continue
                if int(mv_c.to_warehouse_id) != to_wh_id:
                    continue
                taken = await db.scalar(
                    select(models.WhMovementLink.id)
                    .where(
                        models.WhMovementLink.source_type == links.SOURCE_SUPPLY_ARRIVAL,
                        models.WhMovementLink.movement_id == mv_c.id,
                    )
                    .limit(1)
                )
                if taken is not None:
                    continue
                reusable.append(mv_c)
            if len(reusable) > 1:
                raise InvalidError("本次到货有多张候选移动单，无法确定归属")
            if len(reusable) == 1:
                mv = reusable[0]
                await movement.link_source(
                    db, mv, links.SOURCE_PURCHASE_ARRIVAL, arrival.id, arrival.arrival_no
                )
                return mv

    mv = await movement.create_movement(
        db,
        movement_type="procurement", mode="one_step",
        from_warehouse_id=int(from_wh_id), to_warehouse_id=to_wh_id,
        items=[item], user_id=user_id,
        source_type=links.SOURCE_PURCHASE_ARRIVAL,
        source_id=arrival.id, source_no=arrival.arrival_no,
        remark=remark or f"采购到货 {arrival.arrival_no} 自动过账",
        # 本函数只造一个 item ⇒ row_no 恒为 1
        item_serials={1: serials} if serials else None,
    )
    await movement.link_source(
        db, mv, links.SOURCE_PURCHASE_ARRIVAL, arrival.id, arrival.arrival_no
    )
    if not arrival.from_warehouse_id:
        arrival.from_warehouse_id = mv.from_warehouse_id
    await db.flush()
    return mv


# ============================== 供货到货 → 同一张移动单 ==============================
async def create_movement_from_supply_arrival(
    db: AsyncSession,
    ship: models.SupplyShipment,
    user_id: Optional[int],
    *,
    remark: Optional[str] = None,
) -> Optional[models.WhTransferOrder]:
    """【v6 已停用】供货到货 → **与采购到货共享同一张移动单**（旧 P4b 之前的语义）。

    🔴 供需匹配 v6（迁移 0012）取消认领后，**生产 API 不再调用本函数**：
    供货到货由采购到货自动反推生成，采购到货是唯一实物事实，供货侧不生成移动单。
    保留函数仅因两个历史消费方：`scripts/backfill_wh_docs.py`（旧库补偿）与
    `tests/test_wh_audit_ops.py` 的函数名守卫。**新增业务路径禁止调用**。

    先录采购到货或先录供货到货都行：第二边只挂 `wh_movement_links`，不重复扣供应商仓。
    不再生成出库单（v4 §3.2 / §8）。

    P2c/P2d-2 起归属**全部走新外键**（匹配表已删）：
      ① 本次到货已反向联动生成采购到货 → 复用那张到货的移动单（同一次收货）；
      ② 否则按 `PurchaseOrder.supply_shipment_id ∈ {本单, 父单}`（未作废）定位联动采购下单：
         恰好 1 张 → 用它确定源仓与物资；多张 → 400（过渡行为，P4 认领功能替换）；
         0 张 → 不生成移动单（返回 None，与「无匹配不生成」同语义）。
    P2d-2 起匹配兼容写已随两列一起删除：本函数不再读写匹配行，归属只按上面两条判据。
    """
    await _ensure_id(db, ship)
    if (ship.kind or "order") != "arrive":
        raise InvalidError("只有「到货」记录能生成移动单；下单记录请先做到货")
    if ship.voided_at is not None:
        raise InvalidError("该到货记录已作废，不能生成移动单")

    existing = await movement.movement_of_source(db, links.SOURCE_SUPPLY_ARRIVAL, ship.id)
    if existing is not None:
        return existing

    qty = _q4(ship.qty)
    s_item = await db.get(models.SupplyItem, ship.item_id)
    # ---------- 套装（BOM）成品：只确认到货事实，**不生成移动单**（设计 §5.2）----------
    # 货已由采购到货按**组件**入库（反向联动写的那批采购到货各自生成移动单）；
    # 成品 A 不落库存，若再为 A 生成一张移动单会凭空多出一份库存。
    if s_item is not None and await bom.material_has_bom(db, int(s_item.material_id)):
        # 成品不动库存（组件到货各自生成移动单）；匹配表已删，不再做匹配级回写。
        return None

    # M4：目的仓解析提前到「复用移动单」之前 —— 复用分支也要比对目的仓。
    to_wh_id = ship.to_warehouse_id
    if not to_wh_id and ship.parent_shipment_id:
        parent = await db.get(models.SupplyShipment, ship.parent_shipment_id)
        to_wh_id = parent.to_warehouse_id if parent is not None else None
    if not to_wh_id:
        raise InvalidError("该供货到货没有目的仓（下单行也没填），无法生成移动单")

    # ---------- ① 本次到货已反向联动生成采购到货 → 复用那张采购到货的移动单 ----------
    # 同一次实物收货，两套单据共用一张移动单；这样「先录采购到货 / 先录供货到货」两种顺序
    # 都收敛到同一结果。
    linked_arr = await db.scalar(
        select(models.PurchaseArrival)
        .where(
            models.PurchaseArrival.supply_shipment_id == ship.id,
            models.PurchaseArrival.voided_at.is_(None),
        )
        .order_by(models.PurchaseArrival.id)
        .limit(1)
    )
    if linked_arr is not None:
        mv = await movement.movement_of_source(
            db, links.SOURCE_PURCHASE_ARRIVAL, linked_arr.id
        )
        if mv is not None and mv.status != TRANSFER_VOID:
            # M4：与采购侧同口径 —— 复用已有移动单时目的仓必须一致，
            # 否则「货记到一个仓、单据显示另一个仓」（只挂链接就返回会静默吞掉差异）。
            if int(mv.to_warehouse_id) != int(to_wh_id):
                raise InvalidError(f"该供货到货复用的移动单 {mv.order_no} 目的仓与本次到货的目的仓不一致；" f"如需入其它仓请改到货的目的仓后重录")
            await movement.link_source(
                db, mv, links.SOURCE_SUPPLY_ARRIVAL, ship.id, ship.shipment_no
            )
            return mv

    # ---------- ② 按新外键定位联动采购下单（不再看匹配行） ----------
    ship_ids = [int(x) for x in (ship.id, ship.parent_shipment_id) if x]
    pos = (await db.execute(
        select(models.PurchaseOrder)
        .where(
            models.PurchaseOrder.supply_shipment_id.in_(ship_ids),
            models.PurchaseOrder.voided_at.is_(None),
        )
        .order_by(models.PurchaseOrder.id)
    )).scalars().all()
    if len(pos) > 1:
        # P4b（收窄）：原先是 400「多张采购单不支持自动生成移动单」。但反向联动删除后，
        # 1:N（P3 起合法）会**真的**走到这里 —— 400 会把正常的 1:N 到货挡在门外。
        # 过渡处置：不生成移动单（返回 None ⇒ 调用方置 unmatched=True「库存未记」），
        # 交付腿的统一归属在 P4c 收敛到「移交」。
        return None
    if not pos:
        # 0 张：无联动采购单（历史/手工到货且未生成反向采购到货）⇒ 只记录到货事实，
        # 不产生移动单（返回 None，调用方会置 `unmatched=True` 提示「库存未记」）。
        #    反向联动生成的采购到货带 `supply_shipment_id`，会在上面的 ① 被复用。
        return None
    po = pos[0]
    p_item = await db.get(models.PurchaseItem, po.item_id)
    if p_item is None:
        raise NotFoundError("关联的采购明细不存在，无法生成移动单")
    material_id = p_item.material_id
    if s_item is not None and int(s_item.material_id) != int(material_id):
        raise InvalidError("供货明细与匹配的采购明细物资不一致（如需卖成品请先维护套装组成 BOM）")

    from_wh_id = po.from_warehouse_id
    if not from_wh_id:
        contract = await db.get(models.PurchaseContract, p_item.contract_id)
        from_wh_id = await _supplier_warehouse(
            db, contract.supplier_id if contract is not None else None
        )

    # ---------- ②b 直供流：复用「同一采购下单下已有的、尚未归属的采购到货移动单」 ----------
    # 「先手工录采购到货（`supply_shipment_id` 为 NULL）→ 后录供货到货」是直供的真实顺序，
    # 上面的 ① 认不出它（① 只认反向联动写入的外键）⇒ 不做这一段就会为同一次实收再建一张
    # 移动单、库存翻倍（P2c 首版回归，见 CHANGELOG）。
    # 判据三条：非 void、目的仓一致、**尚未被任何供货到货占用**（占用即已被别的到货复用）。
    reusable: list[models.WhTransferOrder] = []
    cands = (await db.execute(
        select(models.PurchaseArrival)
        .where(
            models.PurchaseArrival.purchase_order_id == po.id,
            models.PurchaseArrival.voided_at.is_(None),
        )
        .order_by(models.PurchaseArrival.id)
    )).scalars().all()
    for cand in cands:
        # 「数量一致」是批次判据：部分数量不同（同 PO 先到 6、本次 5）视为**不同批次**，
        # 有意不复用 —— 合并会把两笔实收记成一张移动单。
        if abs(_q4(cand.qty) - _q4(ship.qty)) > 1e-9:
            continue
        mv_c = await movement.movement_of_source(
            db, links.SOURCE_PURCHASE_ARRIVAL, cand.id
        )
        if mv_c is None or mv_c.status == TRANSFER_VOID:
            continue
        if int(mv_c.to_warehouse_id) != int(to_wh_id):
            continue
        taken = await db.scalar(
            select(models.WhMovementLink.id)
            .where(
                models.WhMovementLink.source_type == links.SOURCE_SUPPLY_ARRIVAL,
                models.WhMovementLink.movement_id == mv_c.id,
            )
            .limit(1)
        )
        if taken is not None:
            continue
        reusable.append(mv_c)
    if len(reusable) > 1:
        raise InvalidError("该采购下单下有多张未归属的到货移动单，无法确定本次到货归属")
    if reusable:
        mv = reusable[0]
        await movement.link_source(
            db, mv, links.SOURCE_SUPPLY_ARRIVAL, ship.id, ship.shipment_no
        )
        if not ship.to_warehouse_id:
            ship.to_warehouse_id = int(to_wh_id)
        if not ship.from_warehouse_id:
            ship.from_warehouse_id = mv.from_warehouse_id
        await db.flush()
        return mv

    mv = await movement.create_movement(
        db,
        movement_type="procurement", mode="one_step",
        from_warehouse_id=int(from_wh_id), to_warehouse_id=int(to_wh_id),
        items=[{
            "material_id": material_id, "qty": qty,
            "unit_cost": _d(p_item.unit_price),
        }],
        user_id=user_id,
        source_type=links.SOURCE_SUPPLY_ARRIVAL,
        source_id=ship.id, source_no=ship.shipment_no,
        remark=remark or f"供货到货 {ship.shipment_no} 自动过账",
    )
    await movement.link_source(
        db, mv, links.SOURCE_SUPPLY_ARRIVAL, ship.id, ship.shipment_no
    )
    if not ship.to_warehouse_id:
        ship.to_warehouse_id = int(to_wh_id)
    if not ship.from_warehouse_id:
        ship.from_warehouse_id = mv.from_warehouse_id
    await db.flush()
    return mv


# ============================== 供货移交 → 移动单（我方仓 → 客户仓） ==============================
async def _material_of_transfer(db: AsyncSession, tr: models.TransferRecord) -> Optional[int]:
    """移交记录 → 物料 id（移交挂在供货到货行上，物料要从供货明细取）。"""
    if not tr.shipment_id:
        return None
    ship = await db.get(models.SupplyShipment, tr.shipment_id)
    if ship is None:
        return None
    s_item = await db.get(models.SupplyItem, ship.item_id)
    return int(s_item.material_id) if s_item is not None else None


async def _should_assemble_for_transfer(db, ship, material_id: int) -> bool:
    """v6：移交是否走「组装」分支，判据是**入库形态**，不是「成品有没有 BOM」。

    - 有自动反推来源（`supply_arrival_sources`）且关联采购模式 = `component`
      ⇒ 采购到货入的是散件/组件，成品没有单独入库 ⇒ 必须递归耗用组件组装出成品。
    - 有来源但 `whole`（整件采购成品）⇒ 成品本身已随采购到货入库 ⇒ 走普通
      delivery。**不能**因为成品有 BOM 就组装，否则组件库存被凭空重复耗用
      （v5 §7.5 点名的成本链断点）。
    - 无来源（纯供货手工录入 / 库存销售）⇒ 没有采购形态可判，沿用
      `material_has_bom` 的旧口径，保持兼容。
    """
    if ship is None:
        return await bom.material_has_bom(db, material_id)
    src = await db.scalar(
        select(models.SupplyArrivalSource.id).where(
            models.SupplyArrivalSource.supply_shipment_id == ship.id
        ).limit(1)
    )
    if src is None:
        return await bom.material_has_bom(db, material_id)
    order_ship_id = ship.parent_shipment_id or ship.id
    modes = (await db.execute(
        select(models.PurchaseOrder.procurement_mode).where(
            models.PurchaseOrder.supply_shipment_id == order_ship_id,
            models.PurchaseOrder.voided_at.is_(None),
        ).distinct()
    )).scalars().all()
    return any(m == "component" for m in modes)


async def _assert_product_stock_for_transfer(
    db: AsyncSession, *, warehouse_id: int, material_id: int, qty,
) -> None:
    """套装成品移交前：源仓必须已有足够的**成品**（组装产出，有码或有数量）。

    2026-12-03（R-0291 P4）：移交不再现场组装，所以成品必须在库里。
    这里按余额判断（数量记账成品）——一物一码成品的余额同样由组装加进来，
    件数校验在后续发码环节完成。
    """
    bal = await db.scalar(
        select(models.StockBalance.qty).where(
            models.StockBalance.warehouse_id == int(warehouse_id),
            models.StockBalance.material_id == int(material_id),
        )
    )
    have = Decimal(str(bal or 0))
    need = Decimal(str(qty))
    if have + Decimal("0.0001") < need:
        raise InvalidError(f"该物资（id={material_id}）是套装成品，但源仓（id={warehouse_id}）库存不足" f"（现有 {have:g}，本次移交 {need:g}）。" "请先到「仓库 → 组装」按 BOM 组装出成品，再到合同里移交。" "2026-12-03 起不再在移交时现场组装 —— 成品必须先在库中有码，才能盘点与追溯零件来源。")


async def create_movement_from_transfer(
    db: AsyncSession,
    tr: models.TransferRecord,
    user_id: Optional[int],
    *,
    remark: Optional[str] = None,
) -> Optional[models.WhTransferOrder]:
    """供货移交 → 移动单（我方仓出、客户仓入；一步；**不 commit**）。

    v4 §3.3：移交只发生在「目的仓 = 我方仓」的到货；目的是客户仓。
    直供没有移交；调到自有仓属于仓库模块的调拨，不出现在供货合同里。
    """
    await _ensure_id(db, tr)
    if tr.voided_at is not None:
        raise InvalidError("该移交记录已作废，不能生成移动单")
    if not tr.to_warehouse_id:
        raise InvalidError("移交的目的必须是客户仓（v4 起地址簿不再用于业务单据，收货地址写备注）；" "调到自有仓请走仓库管理模块的调拨")

    existing = await movement.movement_of_source(db, links.SOURCE_TRANSFER_RECORD, tr.id)
    if existing is not None:
        return existing

    material_id = await _material_of_transfer(db, tr)
    if material_id is None:
        raise InvalidError("该移交记录缺少关联的供货明细，无法生成移动单")
    contract = await db.get(models.SupplyContract, tr.contract_id)
    tw = await db.get(models.Warehouse, tr.to_warehouse_id)
    if tw is None:
        raise InvalidError("移交的目的仓不存在")

    # v4 §3.3：移交只发生在「目的仓 = 我方仓」的到货；直供没有移交
    if tw.owner_type != "customer":
        raise InvalidError("移交只允许我方仓 → 客户仓；调到自有仓请走仓库管理模块的调拨")
    ship = await db.get(models.SupplyShipment, tr.shipment_id) if tr.shipment_id else None
    if ship is not None:
        if (ship.fulfillment or "purchase") == "stock":
            # §3.3：库存销售的源仓就是下单时选的我方仓，移交不得改从别的仓出
            if ship.from_warehouse_id and int(tr.from_warehouse_id) != int(ship.from_warehouse_id):
                raise InvalidError("库存销售移交的源仓必须等于下单的我方仓")
        else:
            dest = ship.to_warehouse_id
            if not dest and ship.parent_shipment_id:
                parent = await db.get(models.SupplyShipment, ship.parent_shipment_id)
                dest = parent.to_warehouse_id if parent is not None else None
            if dest:
                dest_wh = await db.get(models.Warehouse, int(dest))
                if dest_wh is not None and dest_wh.owner_type != models.OWNER_SELF:
                    raise InvalidError("该到货的目的仓不是我方仓（直供）：货已直接到客户处，没有移交环节")
                # §3.3：只有「目的仓 = 我方仓」的到货才能移交，且必须从该仓出
                if int(tr.from_warehouse_id) != int(dest):
                    raise InvalidError("移交源仓必须是该到货入库的我方仓")
    await assert_supply_customer_warehouse(db, contract, tw)

    qty = _q4(tr.qty)
    if await _should_assemble_for_transfer(db, ship, int(material_id)):
        # 🔴 2026-12-03（R-0291 P4，用户定调）：**废弃移交时现场组装**。
        #   原逻辑：成品不落库存 → 递归耗用组件 → 现场组装出 A → 直接发客户。
        #   问题：a 从未以实物存在于库存，因此没有码、不能盘点、无法回答「这台用了哪些零件」。
        #   新规则：成品必须先组装（有码/有数量），移交直接发库存。
        #   ⚠️ 但**库存里已有成品时必须放行** —— 否则组出来的成品永远发不出去
        #   （2026-12-03 e2e 抓到：无条件 raise 会把正常路径也拦死）。
        await _assert_product_stock_for_transfer(
            db, warehouse_id=int(tr.from_warehouse_id),
            material_id=int(material_id), qty=qty,
        )
    # 统一走普通 delivery：从库存发（有成品就发成品，没有成品已在上面拒绝）
    mv = await movement.create_movement(
        db, movement_type="delivery", mode="one_step",
        from_warehouse_id=int(tr.from_warehouse_id), to_warehouse_id=int(tr.to_warehouse_id),
        items=[{"material_id": material_id, "qty": qty}], user_id=user_id,
        source_type=links.SOURCE_TRANSFER_RECORD,
        source_id=tr.id, source_no=tr.transfer_no,
        remark=remark or f"移交记录 {tr.transfer_no} 自动过账",
    )
    await movement.link_source(
        db, mv, links.SOURCE_TRANSFER_RECORD, tr.id, tr.transfer_no
    )
    # P2d-2：匹配表已删，移交后不再回填匹配计数
    await db.flush()
    return mv
