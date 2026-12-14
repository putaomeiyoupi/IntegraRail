"""数字逻辑关系校验：确保数量 / 金额之间的层级与累计关系不被破坏。

本模块集中所有「改数字时」必须做的检查，供各路由在写入前调用；任何违反都会抛
HTTPException(400) 并带清晰中文说明，前端会原样 toast 出来。

核心不变量
==========
供货侧 SupplyItem：
  delivered_qty(已下单)   <= planned_qty(计划量)
  arrived_qty(已到货)     <= delivered_qty(已下单)
  transferred_qty(已移交) <= arrived_qty(已到货)
  priced_qty(已计价)      <= planned_qty(计划量)
  line_amount = planned_qty * unit_price * (1 + tax_rate)   [派生，始终一致]
合同级： Σ collection.amount <= Σ line_amount  (累计收款 <= 合同含税总额)

采购侧 PurchaseItem：
  ordered_qty(已下单)  <= planned_qty(计划量)
  arrived_qty(已到货)  <= ordered_qty(已下单)
  priced_qty(已计价)   <= planned_qty(计划量)
  paid_amount(已付款)  <= line_amount  (单明细) 且 Σ paid_amount <= Σ line_amount (合同级)
  line_amount = planned_qty * unit_price * (1 + tax_rate)   [派生，始终一致]

匹配侧：
  供需匹配 supply_qty / purchase_qty <= 各自明细可匹配余量（双列各自校验；
  展示用 matched_qty = min(supply_qty, purchase_qty) 派生，仅作展示）
  资金匹配 matched_amount <= min(收款可匹配余量, 付款可匹配余量)
"""
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select, func, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .money import r2
from .rounding import _exact_total, display_line_amount
from .schemas import MAX_AMOUNT, MAX_QTY, MAX_TAX_RATE

EPS = 1e-6


async def lock_contract_money(db: AsyncSession, ctype: str, cid: int) -> None:
    """抢占某合同的「资金口径」互斥锁（事务级 advisory lock，commit/rollback 即释放）。

    2026-10-28 审计 B6 的**逻辑收口**。收款 / 付款 / 计价申请的共同形态是：
    对**子表**求 SUM（已收款 / 已请款 / 待抵扣）→ 与合同总额比较 → 往子表 INSERT。

    行锁只能锁住**已存在**的行，锁不住 INSERT 产生的**幻影行**：READ COMMITTED 下，
    两条并发事务可以各自读到同一份余量、各自通过校验、各自插入。
    原先靠 `SELECT ... FOR UPDATE` 锁 `supply_items` / `purchase_items` 之所以有效，
    是因为**所有**写路径都先锁它 —— 那是**约定**，换张表、换个顺序就失效。

    本函数把互斥显式化为「按合同 id 的命名锁」：不管算的是哪张子表、语句怎么排，
    同一合同的资金计算与写入都串行 ⇒ 正确性不再依赖「锁了哪张表」。

    ⚠️ 必须在**任何**用于校验的读取之前调用（含 SUM 查询本身）。
    """
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k)::bigint)"),
        {"k": f"money:{ctype}:{cid}"},
    )


def _r(x) -> float:
    try:
        return round(float(x or 0), 4)
    except (TypeError, ValueError):
        return 0.0


# ------------------------- 序列号：重复 + 数量一致（到货/移交通用） -------------------------
def split_serial_lines(serial_numbers: Optional[str]) -> list[str]:
    """把序列号文本拆成非空行（已 strip）。空 / 全空白 → 空列表。

    校验（validate_serials）、规整（clean_serials）、建码分配（`asset_service`）必须共用
    同一拆分口径，否则会出现「校验通过但落库内容不同」的隐式不一致，故抽成单一实现
    （审计 P4-1；2026-12-12 一物一码接线时**公开**，建码侧不再自己 splitlines）。
    """
    raw = (serial_numbers or "").strip()
    if not raw:
        return []
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


def validate_serials(serial_numbers: Optional[str], qty, *, qty_label: str = "到货数量") -> Optional[str]:
    """校验序列号文本：选填，填写时按行拆分后不得重复、行数须与数量一致。

    供货到货 / 采购到货 / 移交共用同一口径（前端 chips 实时校验只是体验，服务端必须兜底）：
      - 空 / 纯空白 → 视为未填写，返回 None（允许）；
      - 有重复行 → 返回错误信息；
      - 非空行数 != qty → 返回错误信息；
      - 通过 → 返回 None。

    ``qty_label`` 只改报错文案（采购到货传的是**折合库存单位数量**，不是采购数量，
    文案里再写「到货数量」会让用户拿采购数量去核对，越对越错）。
    """
    lines = split_serial_lines(serial_numbers)
    if not lines:
        return None
    if len(set(lines)) != len(lines):
        return "序列号存在重复，请修正后再保存"
    if abs(float(qty) - len(lines)) > 1e-9:
        return f"设备序列号数量({len(lines)})与{qty_label}({qty})不一致，请每行填写一个序列号"
    return None


def clean_serials(serial_numbers: Optional[str]) -> Optional[str]:
    """按与 validate_serials 相同的口径规整序列号文本：空 → None，否则换行拼接非空行。"""
    lines = split_serial_lines(serial_numbers)
    return "\n".join(lines) if lines else None


# ------------------------- 日期关系：预计到货日期 ≥ 下单日期 -------------------------
def expected_date_guard(order_date, expected_date, order_label="下单日期", expected_label="预计到货日期"):
    """预计到货日期不得早于下单日期。

    为什么必须落在后端（而非只在前端）：前端校验只是 UI 层的即时提示，
    任何绕过它的路径（直接调 API、脚本、导入、将来的定时任务）都能写进
    ``expected_date < order_date`` 的脏数据。前端见 ``frontend/js/common.js``
    的 ``fieldRule('date', ...)`` + ``notBeforeField``，两端口径必须一致
    （规范见 ``docs/validation_cross_end_convention.md``）。

    为什么判据不在这一个函数里而另加 DB CHECK：日期关系是**同一行两列的确定
    关系**，适合下沉为第 3 层防线。本函数是第 2 层（可读的 400），
    DB 约束是第 3 层（连脚本也绕不过）。两层都要，不是重复。

    Args:
        order_date: 下单日期（date / datetime / ISO 字符串）；None 表示未填，不校验。
        expected_date: 预计到货日期；None 表示未填（该字段可空），不校验。
        order_label / expected_label: 错误文案里的字段名。

    Raises:
        HTTPException(400): 预计到货日期早于下单日期。
    """
    # 任一为空都不校验：空值由 schema / NOT NULL 约束负责，
    # 这里只管「两个都有值时的相互关系」，避免把「没填」误报成「填错」。
    if order_date is None or expected_date is None:
        return
    # 容忍 datetime 与 date 混用：只取日期部分比较（供货侧 payload 可能带来 datetime）。
    _o = order_date.date() if hasattr(order_date, "date") else order_date
    _e = expected_date.date() if hasattr(expected_date, "date") else expected_date
    if _e < _o:
        raise HTTPException(
            status_code=400,
            detail=f"{expected_label}（{_e}）不能早于{order_label}（{_o}）",
        )


def _as_date(v):
    """把 date / datetime / ISO 字符串统一成可比较的日期值（与 expected_date_guard 同口径）。"""
    return v.date() if hasattr(v, "date") else v


def linked_expected_date_guard(
    order_date,
    expected_date,
    supply_expected_date,
    order_label="下单日期",
    expected_label="预计到货日期",
    supply_label="供货单预计到货日期",
):
    """联动采购下单单独调整到货日期时的**双重**约束。

    背景（方案 D，2026-10-16）：联动生成的采购下单，其 ``expected_date`` 起初是供货单
    的**派生值**（见 ``app/routers/supply.py`` 的 ``create_shipment`` 联动分支）。因此：

      - 采购侧**从未单独编辑**过 ⇒ 供货单改日期时**同步**过去（保持派生关系）；
      - 采购侧**已单独编辑**过 ⇒ 不再同步，但此刻起采购单是独立单据，两侧日期可能分叉。

    分叉不能放任，否则两侧各自合法却彼此矛盾（供货写 10-21、采购写 10-25，且采购
    仍满足「不早于下单日」，三层防线**一个都拦不住** —— 差异在两行之间，不在行内）。
    故采购侧单独编辑时按业务约定收敛成一条区间：

        采购单下单日期 ≤ 采购单预计到货日期 ≤ 供货单预计到货日期

    上界理由：采购是供货的下游，采购到货不可能晚于供货到货；否则会出现「货已按采购
    单日期到货，供货单却写着更晚的日期」这种对不上的状态。

    为什么这条**没有** DB CHECK：它是**跨表**关系（要按 supply_shipment_id 查到另一行
    的日期），CHECK 只能表达同行两列的确定关系，不查表是其定义上的前提。跨表关系只做
    第 2 层（见 ``docs/validation_cross_end_convention.md`` 的适用边界表），并在
    两侧写入口都调用本函数以缩小绕过面。

    Args:
        order_date: 采购单下单日期；None 表示未填，不校验。
        expected_date: 采购单预计到货日期；None 表示未填（该字段可空），不校验。
        supply_expected_date: 对应供货单的预计到货日期；None 表示供货侧未填或不是联动单，
            此时上界不适用（不能因为供货侧没填就拒绝采购侧填）。

    Raises:
        HTTPException(400): 早于采购单下单日期，或晚于对应供货单的预计到货日期。
    """
    # 先复用同一下界判据，保证「不能早于下单日期」这条只有一份实现
    # （联动侧与手工下单侧同一口径）。
    expected_date_guard(order_date, expected_date, order_label, expected_label)
    if expected_date is None or supply_expected_date is None:
        return
    _e = _as_date(expected_date)
    _se = _as_date(supply_expected_date)
    if _e > _se:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{expected_label}（{_e}）不能晚于{supply_label}（{_se}）"
                f"——采购到货不应晚于供货到货"
            ),
        )


# ------------------------- Excel 导入数值复核（绕过 schema 的路径专用） -------------------------
def check_import_numbers(qty, price, tax=None) -> Optional[str]:
    """校验 Excel 导入行的数量/单价/税率是否落在合法区间。

    Excel 导入路径直接构造 ORM（``models.SupplyItem(...)`` / ``models.PurchaseItem(...)``），
    完全绕过 ``*ItemCreate`` 上的 ``ge=0`` / ``le=...`` 约束，因此负数与超精度值会静默落库：
    负单价会把合同含税总额算小、负数量会污染「未下单量」等所有派生统计，且事后极难发现。
    此处以与 schema 完全相同的口径复核，把问题拦在写库之前。

    Args:
        qty: 计划数量，None 表示该行未填（由调用方自行判空）。
        price: 单价，None 表示该行未填。
        tax: 税率（小数形式，如 0.13）；None 表示沿用合同税率，不校验。

    Returns:
        校验不通过时返回中文原因（可直接写入导入日志的 reason）；通过返回 None。
    """
    if qty is not None:
        if qty < -EPS:
            return f"计划量不能为负数（当前 {qty}）"
        if qty > MAX_QTY:
            return f"计划量超出允许范围（最大 {MAX_QTY}）"
    if price is not None:
        if price < -EPS:
            return f"单价不能为负数（当前 {price}）"
        if price > MAX_AMOUNT:
            return f"单价超出允许范围（最大 {MAX_AMOUNT}）"
    if tax is not None:
        if tax < -EPS:
            return f"税率不能为负数（当前 {tax}）"
        if tax > MAX_TAX_RATE:
            return f"税率超出允许范围（最大 {MAX_TAX_RATE}）"
    return None


# ------------------------- 链式不变量（计划量下调 / 手工改累计量） -------------------------
async def supply_chain_guard(planned, delivered, arrived, transferred, priced):
    """供货明细字段组合必须满足 计划量 ≥ 已下单 ≥ 已到货 ≥ 已移交，且 已计价 ≤ 计划量，且均非负。

    ⚠️ 纯计算：本函数不触库、不加锁。**调用方负责在写入前加行锁**
    （SELECT ... FOR UPDATE），否则并发请求会读到同一份余量、双双通过校验。
    2026-09-02：移除签名中未使用的 ``db`` 参数——它曾误导维护者以为本函数
    已触库或已加锁，实为纯比较（审计 P2-1）。
    """
    planned, delivered, arrived, transferred, priced = (
        _r(planned), _r(delivered), _r(arrived), _r(transferred), _r(priced)
    )
    if min(planned, delivered, arrived, transferred, priced) < -EPS:
        raise HTTPException(status_code=400, detail="数量不能为负数")
    if delivered > planned + EPS:
        raise HTTPException(status_code=400, detail=f"已下单数量({delivered})不能大于计划数量({planned})")
    if arrived > delivered + EPS:
        raise HTTPException(status_code=400, detail=f"已到货数量({arrived})不能大于已下单数量({delivered})")
    if transferred > arrived + EPS:
        raise HTTPException(status_code=400, detail=f"已移交数量({transferred})不能大于已到货数量({arrived})")
    if priced > planned + EPS:
        raise HTTPException(status_code=400, detail=f"已计价数量({priced})不能大于计划数量({planned})")


async def purchase_chain_guard(planned, ordered, arrived, priced):
    """采购明细字段组合必须满足 计划量 ≥ 已下单 ≥ 已到货，且 已计价 ≤ 计划量，且均非负。

    ⚠️ 纯计算：不触库、不加锁，调用方负责在写入前加行锁（同 supply_chain_guard）。
    2026-09-02：移除未使用的 ``db`` 参数（审计 P2-1）。
    """
    planned, ordered, arrived, priced = (_r(planned), _r(ordered), _r(arrived), _r(priced))
    if min(planned, ordered, arrived, priced) < -EPS:
        raise HTTPException(status_code=400, detail="数量不能为负数")
    if ordered > planned + EPS:
        raise HTTPException(status_code=400, detail=f"已下单数量({ordered})不能大于计划数量({planned})")
    if arrived > ordered + EPS:
        raise HTTPException(status_code=400, detail=f"已到货数量({arrived})不能大于已下单数量({ordered})")
    if priced > planned + EPS:
        raise HTTPException(status_code=400, detail=f"已计价数量({priced})不能大于计划数量({planned})")


# ------------------------- 供货：到货 / 移交 剩余量 -------------------------
async def supply_arrive_guard(db: AsyncSession, cid: int, parent_id: int, qty):
    """到货数量不得超过对应下单行的剩余未到货量。

    ⚠️ 2026-11-09 起入参是**下单行 id**（`parent_shipment_id`），不是单号字符串：
    按单号反查的兼容分支已删除。聚合同样走 `parent_shipment_id` —— 单号是展示快照，
    大小写/空格差异会让「同一次到货」被算成两笔，直接从金额/数量口径上断链。
    """
    ord_rec = await db.scalar(
        select(models.SupplyShipment).where(
            models.SupplyShipment.contract_id == cid,
            models.SupplyShipment.kind == "order",
            models.SupplyShipment.id == int(parent_id),
        )
    )
    if ord_rec is None:
        raise HTTPException(status_code=400, detail="对应的下单行不存在")
    used = (await db.execute(
        select(func.coalesce(func.sum(models.SupplyShipment.qty), 0.0)).where(
            models.SupplyShipment.contract_id == cid,
            models.SupplyShipment.voided_at.is_(None),  # R-0239 V4：作废行不算数
            models.SupplyShipment.kind == "arrive",
            models.SupplyShipment.parent_shipment_id == ord_rec.id,
        )
    )).scalar()
    remaining = round(_r(ord_rec.qty) - _r(used), 4)
    if _r(qty) > remaining + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次到货数量({_r(qty)})超过下单单号 {ord_rec.shipment_no} 的剩余未到货量({remaining})，无法到货",
        )


async def supply_transfer_guard(db: AsyncSession, shipment_id: int, qty):
    """移交数量不得超过对应到货单的剩余可移交量。"""
    ship = await db.get(models.SupplyShipment, shipment_id)
    if ship is None:
        raise HTTPException(status_code=400, detail="关联到的货单不存在")
    used = (await db.execute(
        select(func.coalesce(func.sum(models.TransferRecord.qty), 0.0)).where(
            models.TransferRecord.shipment_id == shipment_id,
            models.TransferRecord.voided_at.is_(None),  # R-0239 V4：作废行不算数
        )
    )).scalar()
    remaining = round(_r(ship.qty) - _r(used), 4)
    if _r(qty) > remaining + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次移交数量({_r(qty)})超过到货单 {ship.shipment_no} 的剩余可移交量({remaining})，无法移交",
        )


async def purchase_signoff_guard(db: AsyncSession, arrival_id: int, qty):
    """签收数量不得超过对应采购到货单的剩余可签收量（镜像 supply_transfer_guard）。"""
    arr = await db.get(models.PurchaseArrival, arrival_id)
    if arr is None:
        raise HTTPException(status_code=400, detail="关联到的采购到货单不存在")
    used = (await db.execute(
        select(func.coalesce(func.sum(models.PurchaseSignoff.qty), 0.0)).where(
            models.PurchaseSignoff.arrival_id == arrival_id
        )
    )).scalar()
    remaining = round(_r(arr.qty) - _r(used), 4)
    if _r(qty) > remaining + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次签收数量({_r(qty)})超过到货单 {arr.arrival_no} 的剩余可签收量({remaining})，无法签收",
        )


# ------------------------- 计价：不超过未计价数量 -------------------------
async def purchase_order_guard(item, qty):
    """本次下单数量不得超过未下单数量(计划量 - 已下单)。

    ⚠️ 纯计算：不触库、不加锁，调用方负责在写入前加行锁（同 supply_chain_guard）。
    2026-09-02：移除未使用的 ``db`` 参数（审计 P2-1）。
    """
    remaining = round(_r(item.planned_qty) - _r(item.ordered_qty), 4)
    if _r(qty) > remaining + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次下单数量({_r(qty)})超过未下单数量(计划量 {_r(item.planned_qty)} "
                   f"- 已下单 {_r(item.ordered_qty)} = {remaining})，无法下单",
        )


async def purchase_arrival_guard(item, qty):
    """本次到货数量不得超过未到货数量(已下单 - 已到货)。

    ⚠️ 纯计算：不触库、不加锁，调用方负责在写入前加行锁（同 supply_chain_guard）。
    2026-09-02：移除未使用的 ``db`` 参数（审计 P2-1）。
    """
    remaining = round(_r(item.ordered_qty) - _r(item.arrived_qty), 4)
    if _r(qty) > remaining + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次到货数量({_r(qty)})超过未到货数量(已下单 {_r(item.ordered_qty)} "
                   f"- 已到货 {_r(item.arrived_qty)} = {remaining})，无法到货",
        )


async def _pricing_guard(db: AsyncSession, item_cls, cid: int, rows) -> None:
    """计价余量校验通用实现：累计计价数量不得超过各明细的未计价数量(计划量 - 已计价)。

    供 ``supply_pricing_guard`` / ``purchase_pricing_guard`` 共用。两者原为逐行复制
    粘贴的 42 行重复代码，仅明细模型类不同——2026-09-02 审计 P2-2 合并至此，
    避免后续修复只改一侧、导致两侧行为分叉。

    Args:
        db: 数据库会话。
        item_cls: 明细模型类（``models.SupplyItem`` 或 ``models.PurchaseItem``）。
        cid: 合同 id。
        rows: 计价申请行，每行含 ``item_id`` 与 ``qty``。

    Raises:
        HTTPException: 400 —— item_id 不属于本合同，或某明细申请量超过其未计价数量。
    """
    items = (await db.execute(
        select(item_cls).where(
            item_cls.contract_id == cid,
            # 0097（R-0232 复查）：软删行不是计价对象——与调用方「item_map 只含在用行」
            # 同一口径。历史计价申请引用的明细按 DEC-4 不可能已被软删（有计价即禁删），
            # 故此过滤不会让合法回看失效。
            item_cls.deleted_at.is_(None),
        )
    )).scalars().all()
    item_map = {it.id: it for it in items}
    req: dict[int, float] = {}
    for r in rows:
        req[r.item_id] = _r(req.get(r.item_id, 0)) + _r(r.qty)
    for iid, q in req.items():
        it = item_map.get(iid)
        if it is None:
            # 2026-09-02 审计 P3-2：原为 ``continue`` 静默跳过——名为 guard 却放行，
            # 越界 item_id 只能依赖调用方拦截（深度防御缺失）。改为显式拒绝。
            # 文案与调用方 supply.py / purchase.py 保持一致，故对外行为不变。
            raise HTTPException(
                status_code=400,
                detail=f"明细行 item_id={iid} 不属于本合同或不存在",
            )
        unpriced = round(_r(it.planned_qty) - _r(it.priced_qty), 4)
        if q > unpriced + EPS:
            raise HTTPException(
                status_code=400,
                detail=f"明细「{it.name}」本次申请计价数量({q})超过未计价数量(计划量 {_r(it.planned_qty)} "
                       f"- 已计价 {_r(it.priced_qty)} = {unpriced})",
            )


async def supply_pricing_guard(db: AsyncSession, cid: int, rows) -> None:
    """供货侧计价余量校验（``_pricing_guard`` 薄包装，明细表 = supply_items）。"""
    await _pricing_guard(db, models.SupplyItem, cid, rows)


async def purchase_pricing_guard(db: AsyncSession, cid: int, rows) -> None:
    """采购侧计价余量校验（``_pricing_guard`` 薄包装，明细表 = purchase_items）。"""
    await _pricing_guard(db, models.PurchaseItem, cid, rows)


# ------------------------- 收付款：不超过合同含税总额 -------------------------
async def supply_collection_guard(db: AsyncSession, cid: int, amount, target_item_id: Optional[int] = None):
    """累计收款不得超过合同含税总额；若指定归属明细，该明细已收款也不得超过其含税总价。

    ⚠️ 行锁（SELECT ... FOR UPDATE）：唯一调用方 ``supply.create_collection`` 是典型的
    「先读 received_amount 校验余额 → 再 UPDATE 累加」。不加锁时两个并发收款会读到同一份
    ``received_sum``，双双通过校验，最终累计收款超过合同总额。锁住本合同全部明细行
    （正是下方按比例分摊时会 UPDATE 的那批行），使同一合同的收款串行化。
    """
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            # 0097（R-0232 复查）：**合同含税总额口径必须与展示侧一致**（build_*_contract_read
            # 与 reconcile_rounding 都只算在用明细）。不过滤 ⇒ 软删一条明细后展示总额变小、
            # 而本 guard 仍按旧总额放行 ⇒ 收款可超过页面显示的合同总额（金额闸门与展示分叉）。
            models.SupplyItem.deleted_at.is_(None),
        ).with_for_update()
    )).scalars().all()
    # 合同总额口径（A-1 形态 2，2026-08-31）：round(Σ精确,2)（HALF_UP），
    # 与 build_*_contract_read.total_amount 及 reconcile_rounding 完全一致
    total = _exact_total(items)
    received_sum = r2(sum(_r(i.received_amount) for i in items))
    if received_sum + _r(amount) > _r(total) + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次收款({_r(amount)})将使累计收款({received_sum})超过合同含税总额({total})，无法收款",
        )
    if target_item_id:
        it = next((i for i in items if i.id == target_item_id), None)
        if it is None:
            raise HTTPException(
                status_code=400,
                detail="收款归属的供货明细不存在或不属于本合同",
            )
        # 明细含税总价 = line_amount + rounding_adj（展示金额，含尾差补差，A-1 形态 2）
        it_total = display_line_amount(it)
        if _r(it.received_amount) + _r(amount) > it_total + EPS:
            raise HTTPException(
                status_code=400,
                detail=f"该明细已收款({_r(it.received_amount)}) + 本次({_r(amount)}) 超过明细含税总价({it_total})，无法收款",
            )


async def purchase_payment_guard(db: AsyncSession, cid: int, amount, target_item_id: Optional[int] = None):
    """累计付款不得超过合同含税总额；若指定归属明细，该明细已付款也不得超过其含税总价。

    ⚠️ 行锁（SELECT ... FOR UPDATE）：唯一调用方 ``purchase.create_payment`` 是典型的
    「先读 paid_amount 校验余额 → 再 UPDATE 累加」。不加锁时两个并发付款会读到同一份
    ``paid_sum``，双双通过校验，最终累计付款超过合同总额。锁住本合同全部明细行
    （正是下方按比例分摊时会 UPDATE 的那批行），使同一合同的付款串行化。
    """
    items = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            # 0097（R-0232 复查）：同供货侧——含税总额口径必须与展示侧一致（只算在用明细）。
            models.PurchaseItem.deleted_at.is_(None),
        ).with_for_update()
    )).scalars().all()
    # 合同总额口径（A-1 形态 2，2026-08-31）：round(Σ精确,2)（HALF_UP），
    # 与 build_*_contract_read.total_amount 及 reconcile_rounding 完全一致
    total = _exact_total(items)
    paid_sum = r2(sum(_r(i.paid_amount) for i in items))
    if paid_sum + _r(amount) > _r(total) + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"本次付款({_r(amount)})将使累计付款({paid_sum})超过合同含税总额({total})，无法付款",
        )
    if target_item_id:
        it = next((i for i in items if i.id == target_item_id), None)
        if it is None:
            raise HTTPException(
                status_code=400,
                detail="付款归属的采购明细不存在或不属于本合同",
            )
        # 明细含税总价 = line_amount + rounding_adj（展示金额，含尾差补差，A-1 形态 2）
        it_total = display_line_amount(it)
        if _r(it.paid_amount) + _r(amount) > it_total + EPS:
            raise HTTPException(
                status_code=400,
                detail=f"该明细已付款({_r(it.paid_amount)}) + 本次({_r(amount)}) 超过明细含税总价({it_total})，无法付款",
            )


# ------------------------- 匹配：可匹配余量 -------------------------
async def payment_match_guard(
    db: AsyncSession, collection_id: int, payment_id: int, amount, exclude_id: Optional[int] = None
):
    """资金匹配金额不得超过收款 / 付款各自的可匹配余量。"""
    coll = await db.get(models.SupplyCollection, collection_id)
    pay = await db.get(models.PurchasePayment, payment_id)
    if coll is None or pay is None:
        raise HTTPException(status_code=400, detail="收款/付款记录不存在")
    # 同上：exclude_id 以 conds 展开，不用裸布尔（审计 P3-1）
    c_conds = [models.PaymentMatch.collection_id == collection_id]
    p_conds = [models.PaymentMatch.payment_id == payment_id]
    if exclude_id is not None:
        c_conds.append(models.PaymentMatch.id != exclude_id)
        p_conds.append(models.PaymentMatch.id != exclude_id)
    c_matched = (await db.execute(
        select(func.coalesce(func.sum(models.PaymentMatch.matched_amount), 0.0)).where(*c_conds)
    )).scalar()
    p_matched = (await db.execute(
        select(func.coalesce(func.sum(models.PaymentMatch.matched_amount), 0.0)).where(*p_conds)
    )).scalar()
    c_rem = round(_r(coll.amount) - _r(c_matched), 4)
    p_rem = round(_r(pay.amount) - _r(p_matched), 4)
    if _r(amount) > c_rem + EPS or _r(amount) > p_rem + EPS:
        raise HTTPException(
            status_code=400,
            detail=f"匹配金额({_r(amount)})超过可匹配余量（收款余量 {c_rem} / 付款余量 {p_rem}）",
        )
