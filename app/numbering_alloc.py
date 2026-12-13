"""编号分配引擎（S15 连带下沉，原 routers/supply.py，2026-09-10）。

分配下一个单号 / 编码：按当前编号模板渲染 scope 静态段，抢「按 scope 行锁」后，
在锁内**读登记表**（number_allocations）取号（R-0229 / P1，2026-10-29）。
回收是显式状态转移；已打印即外发 ⇒ 永不回收；回收范围按静态段过滤 ⇒ 不跨年。

本模块从 routers/supply.py 逐字平移（S15 连带任务，2026-09-10）：allocate_no 原寄居
supply.py 却被 purchase/parties/commissioning 三处跨 router import，现平铺为共享模块，
消除 router→router 依赖；一行逻辑未改。

铁律（务必保持）：分配号与调用方最终 commit() 之间**不得有任何额外的
commit()/rollback()**，否则行锁提前释放、互斥失效（见 _lock_no_prefix 注释）。
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, numbering


# 各前缀对应的「编号列」注册表：分配时按该列扫描已用编号，自动复用被删除的号。
# 覆盖由系统自动编号的实体：单据号 9 类（SO/SA=供货物流下单·到货，TR=移交记录，
# PO=采购下单，AR=采购到货，SC/PC=供货/采购合同号，RC=收款，PY=付款）
# 与三类编码（CUSTOMER/SUPPLIER/MATERIAL，批 2 起后端生成）。
#
# ⚠️ 本表及 allocate_no 已被 routers/purchase.py / parties.py 复用（单向依赖 supply，
#    无循环依赖），改动前请同步检查采购侧与往来单位侧调用点。
#
# ⚠️ "PO" 必须在此注册：否则 _used_numbers 返回空集，allocate_no("PO") 恒定返回
#    "PO-001"，联动/手工下单第 2 次必然撞 purchase_orders.order_no 的 unique 约束。
#    注册后，系统内同格式历史号也会被纳入占用集合，两者不会互撞。
#
# ⚠️ "SC"/"PC" 同理必须注册，且是**两个**效果：
#    ① _used_numbers 能扫到已用合同号，否则 allocate_no 恒返回 SC-001、第二次创建必撞 unique；
#    ② 行锁（shipment_no_seq）才真正被加。
#    历史遗留的 SC-2026-001 在 _used_numbers 里数字段解析失败被忽略、
#    且与 SC-001 字符串不等，新旧格式共存安全。
#
# ⚠️ 2026-09-02（批 1 模板化）后，扫描范围不再由「前缀字面」决定，而是由**当前模板的
#    渲染静态段**决定（numbering.get_format + render_static）：默认模板下静态段 ==
#    "{prefix}-"，与旧行为逐字等价（存量断言零漂移）；自定义模板（含 {DATE}/{CONTRACT}
#    槽）时按 scope 分组扫描、分组锁，互不干扰。本表仍负责「键 → 编号列」的映射。
_NO_COLUMNS = {
    # ⚠️ 每 scope **独立计数**：_used_numbers 按渲染静态段 ilike 过滤，
    #    SO 与 SA 的数字段可重叠并存（SO-005 与 SA-005 同时存在属正常，靠前缀区分，
    #    到货单用 order_no 列溯源、不依赖单号数字）。shipment_no_seq 行锁也按 scope 分行。
    "SO": models.SupplyShipment.shipment_no,   # 供货下单（kind=order）
    "SA": models.SupplyShipment.shipment_no,   # 供货到货（kind=arrive）
    "TR": models.TransferRecord.transfer_no,
    "PS": models.PurchaseSignoff.signoff_no,   # 采购签收单号（镜像 TR，独立 scope 计数）
    "PO": models.PurchaseOrder.order_no,
    "AR": models.PurchaseArrival.arrival_no,    # 采购到货单号（反向联动写采购到货自动分配）
    "SC": models.SupplyContract.contract_no,    # 供货合同号
    "PC": models.PurchaseContract.contract_no,  # 采购合同号
    "RC": models.SupplyCollection.collection_no,   # 收款单号（后端自动分配）
    "PY": models.PurchasePayment.payment_no,       # 付款单号（后端自动分配）
    "CR": models.CommissioningRecord.record_no,    # 调试记录号（0037，独立列 unique）
    # 仓库管理（2026-11-05）：四类单据号 + 仓库编码
    "WI": models.WhInboundOrder.order_no,
    "WO": models.WhOutboundOrder.order_no,
    "WT": models.WhTransferOrder.order_no,
    "WS": models.WhStocktakeOrder.order_no,
    "AS": models.AssemblyOrder.order_no,   # 组装/拆解单（R-0291 P4）
    # ---- 批 2：三类编码收编后端生成（C/S/M 前缀由模板 prefix 列决定）----
    "CUSTOMER": models.Customer.code,
    "SUPPLIER": models.Supplier.code,
    "MATERIAL": models.Material.code,
    "WAREHOUSE": models.Warehouse.code,
}


def _like_escape(s: str) -> str:
    """转义 LIKE 通配符（% _ \），使静态段按字面匹配。"""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _used_numbers(db: AsyncSession, prefix: str, static: str) -> set:
    """返回某 scope（= 模板渲染静态段）下已被占用的序号集合。

    匹配规则：列值以 static **字面**开头（ilike 匹配候选 + upper() 严格复核），
    且剩余部分为纯数字（如 "SC-2026-001" 的剩余 "2026-001" 非纯数字 → 忽略，
    历史遗留格式与模板格式共存安全，与旧机制行为一致）。
    """
    col = _NO_COLUMNS.get(prefix)
    if col is None:
        return set()
    like = _like_escape(static) + "%"
    res = await db.execute(select(col).where(col.ilike(like, escape="\\")))
    used = set()
    st = static.upper()
    for (val,) in res.all():
        if (
            isinstance(val, str)
            and len(val) > len(static)
            and val.upper().startswith(st)
            and val[len(static):].isdigit()
        ):
            used.add(int(val[len(static):]))
    return used


async def allocate_no(
    db: AsyncSession,
    prefix: str,
    *,
    contract_no: Optional[str] = None,
    date: Optional[datetime] = None,
) -> str:
    """分配下一个单号 / 编码（批 2 起同时服务 9 类单据号 + 客户/供应商/物资三类编码）。

    语义（纯方案 b，2026-09-02 批 1/批 2 定稿，见 deliverables/numbering_decisions_2026-09-02.md）：
    - 按当前模板（numbering_templates 表，缺行回退默认格式）渲染 scope 静态段，
      先抢「按 scope 渲染静态段」的排他行锁，再在锁内**读登记表**：优先取
      「已回收且未打印」的最小号，否则取该静态段的最大序号 + 1；
    - 号只在 `release_no` 里被显式回收（未打印才允许），不再由「业务行是否存在」隐式决定；
      **已打印即外发 ⇒ 永不回收**（B1），宁可跳号；回收按 `static_prefix` 过滤 ⇒ **不跨年**（B2）；
      模板含 {CONTRACT} 时调用方必须传 contract_no（单据直接所属合同号 / 编码类不得含
      {CONTRACT} 槽，保存校验已拦）。
    - 批 2 起不再有 preferred 手填通道（A2/F21 收编）：一切编号/编码由本函数在锁内分配，
      前端弹窗不再显示/提交任何单号（Q7 选项甲），API 契约随之收紧。

    并发安全：加锁后竞争者被阻塞在锁上，直到持锁者提交，从而必然能看到其写入结果、
    算出下一个号。**不需要提升事务隔离级别**。

    铁律（务必保持）：
      - 分配号与调用方最终 commit() 之间**不得有任何额外 commit()/rollback()**，
        否则行锁提前释放、互斥失效（见 _lock_no_prefix 注释）；
      - 锁键/扫描前缀都取自「同一份模板渲染」，一次取号内模板不一致不可能发生。
    """
    if prefix not in _NO_COLUMNS:
        raise ValueError(f"未注册的自动编号类型：{prefix}")
    # {PREFIX} 槽取「模板定义的前缀」，而非模板键 key：单据号类两者相同（SC→SC），
    # 编码类不同（key=CUSTOMER / prefix=C，见 numbering.TEMPLATE_DEFS）——若误用 key，
    # 编码会渲染成 CUSTOMER001 而 DB 模板/存量 seed（C001）按 C+序号 契约，二者分裂。
    # numbering 侧校验（validate_format / column_share_conflict）同样以模板 prefix 渲染。
    slot_prefix = numbering.DEF_BY_KEY[prefix].prefix
    fmt = await numbering.get_format(db, prefix)
    d = date.date() if date else datetime.now().date()
    static = numbering.render_static(fmt, prefix=slot_prefix, date=d, contract_no=contract_no)
    await _lock_no_prefix(db, static)
    # 锁内取号：优先回收号，否则 max+1。唯一性由「行锁 + 登记表」保证，
    # 但**业务列仍要探一次**——seed / 历史 / 直连 SQL 写进去的号登记表不一定知道，
    # 探到就补登记并跳过，避免撞业务列上的 unique 约束（表现为 500）。
    for _ in range(64):
        seq, from_recycled = await _pick_seq(db, static)
        rendered = numbering.render_full(fmt, prefix=slot_prefix, date=d, contract_no=contract_no, seq=seq)
        taken = await _taken_in_business(db, prefix, rendered)
        # 无论「回收号被复用」还是「业务列已存在需补登记」，都归一到 live
        await _upsert_live(db, prefix, static, seq, rendered)
        if not taken:
            return rendered
    raise RuntimeError(f"编号分配失败：scope={static} 连续 64 次候选均被占用（登记表与业务列可能不一致）")


# 编号分配的互斥：PostgreSQL 走「按 scope 行锁」路径（本项目仅支持 PostgreSQL）。
# 「原子地确保行存在 + 拿到该 prefix 行的排他锁」的一条式 upsert（PostgreSQL 惯用法）。
#
# `DO UPDATE SET last_value = shipment_no_seq.last_value` 是一个**刻意的空更新**：
# 它的作用不是改值，而是让冲突路径也走 UPDATE，从而对该行加上排他行锁；
# 行不存在时走 INSERT（同样持锁）。两条路径都以「当前事务持有该 prefix 行的排他锁」结束。
#
# ⚠️ 不能写成「先 SELECT ... FOR UPDATE，查不到再 INSERT」——那本身又是一个 TOCTOU。
_LOCK_NO_PREFIX_SQL = text(
    "INSERT INTO shipment_no_seq (prefix, last_value) VALUES (:prefix, 0) "
    "ON CONFLICT (prefix) DO UPDATE SET last_value = shipment_no_seq.last_value"
)


async def _lock_no_prefix(db: AsyncSession, lock_key: str) -> None:
    """抢占某 scope 的编号分配互斥锁（PostgreSQL 行锁）。

    lock_key = 当前模板渲染出的**静态段**（含 {DATE}/{CONTRACT} 渲染结果），
    同一 scope 的并发取号互斥、不同 scope 并行（互不等待，无死锁新增面）。

    锁生命周期 = 当前事务：SQLAlchemy 2.0 async session 是 autobegin 的，本语句执行时隐式
    BEGIN，行锁一直持有到调用方显式 commit()（create_shipment 的唯一提交点）为止，
    恰好覆盖「扫描已用号 -> INSERT 新单据 -> 提交」全过程，TOCTOU 竞态被彻底消除。

    ⚠️ 因此调用链上**严禁**在 allocate_no 与最终 commit() 之间插入任何额外的 commit()，
       那会提前释放行锁、使本方案失效。
    """
    await db.execute(_LOCK_NO_PREFIX_SQL, {"prefix": lock_key})


# ============================ 登记表读写（R-0229 / P1） ============================
# 占用状态的**唯一真源**是 number_allocations；业务列只是「这个号长什么样」的物化。
# 状态机：live --release_no--> recycled --分配时复用--> live
#         live --作废--> voided（永久占位，不复活；B3）
# 已打印（printed_at 有值）⇒ 永不停留在 recycled（CHECK 约束兜住 B1）。


async def _pick_seq(db: AsyncSession, static: str) -> tuple:
    """返回 (候选序号, 是否来自回收池)。

    按 `static_prefix` 等值过滤 —— 这就是 B2「回收不跨年」的实现：
    2025 年回收的号不会被 2026 年的 `SO-2026-` scope 取到。
    """
    recycled = await db.scalar(
        select(func.min(models.NumberAllocation.seq)).where(
            models.NumberAllocation.static_prefix == static,
            models.NumberAllocation.state == "recycled",
            models.NumberAllocation.printed_at.is_(None),
        )
    )
    if recycled:
        return int(recycled), True
    maxseq = await db.scalar(
        select(func.max(models.NumberAllocation.seq)).where(
            models.NumberAllocation.static_prefix == static
        )
    )
    return int(maxseq or 0) + 1, False


async def _taken_in_business(db: AsyncSession, prefix: str, rendered: str) -> bool:
    """业务列里这个号是否已存在（走 unique 索引，单次索引探针）。

    ⚠️ 这一步是**护栏**不是主逻辑：seed / 历史 / 直连 SQL 写进去的号登记表不一定知道，
    不探就会撞业务列的 unique 约束（表现为 500）。探到后由 `_upsert_live` 补登记。
    """
    col = _NO_COLUMNS[prefix]
    return (await db.scalar(select(col).where(col == rendered).limit(1))) is not None


async def _upsert_live(db: AsyncSession, prefix: str, static: str, seq: int, rendered: str) -> None:
    """确保登记行存在且为 live。

    ⚠️ **只有 recycled 会被改回 live**：`voided` 不得复活（B3），`live` 保持不变。
       这正是「作废是终态」在登记表上的落点。
    """
    row = (
        await db.execute(
            select(models.NumberAllocation).where(models.NumberAllocation.rendered_no == rendered)
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(
            models.NumberAllocation(
                template_key=prefix,
                rendered_no=rendered,
                static_prefix=static,
                seq=seq,
                state="live",
            )
        )
    elif row.state == "recycled":
        row.state = "live"
        row.recycled_at = None


async def release_no(db: AsyncSession, rendered_no: str) -> bool:
    """显式回收一个号。返回是否真的回收。

    只允许 `live` 且**未打印**：B1 已定「打印即外发」，纸张离开系统后不可控，
    宁可跳号也不能重号。已打印/已作废/不存在都返回 False（调用方据此决定是否提示）。
    """
    row = (
        await db.execute(
            select(models.NumberAllocation)
            .where(models.NumberAllocation.rendered_no == rendered_no)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.state != "live" or row.printed_at is not None:
        return False
    row.state = "recycled"
    row.recycled_at = datetime.now(timezone.utc)
    return True


async def void_no(db: AsyncSession, rendered_no: str) -> bool:
    """作废一个号：`live` -> `voided`（永久占位，不复活；B3）。

    与 `release_no` 的分工（两者别混）：

    | 场景 | 函数 | 转移 | 号能不能再发出去 |
    |---|---|---|---|
    | **删除**单据（错误录入、未打印） | `release_no` | live → recycled | 能，下次分配优先复用 |
    | **作废**单据（业务撤销） | 本函数 | live → voided | 不能，永久占位、进作废簿 |

    ⚠️ **允许对已打印的号作废**：作废是业务撤销，纸已经外发了才更需要解释「这张不算数」。
    B1 禁止的是「回收已打印的号」（会导致纸面重号），不是「标注它作废」——
    两者方向相反，别把 `release_no` 的 `printed_at` 前置条件抄到这里。

    返回是否真的完成了转移（幂等调用 / 找不到登记行 ⇒ False）。
    """
    row = (
        await db.execute(
            select(models.NumberAllocation)
            .where(models.NumberAllocation.rendered_no == rendered_no)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.state != "live":
        return False
    row.state = "voided"
    row.voided_at = datetime.now(timezone.utc)   # 0103 / R-0243：作废簿要能回答「什么时候作废的」
    return True


async def mark_printed(db: AsyncSession, rendered_nos) -> int:
    """标记这些号已打印（= 已外发，永不回收）。返回新标记的条数。"""
    nums = [n for n in rendered_nos if n]
    if not nums:
        return 0
    res = await db.execute(
        update(models.NumberAllocation)
        .where(
            models.NumberAllocation.rendered_no.in_(nums),
            models.NumberAllocation.printed_at.is_(None),
        )
        .values(printed_at=datetime.now(timezone.utc))
    )
    return res.rowcount or 0  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）


async def register_number(db: AsyncSession, rendered_no: str, *, doc_type: str, static_prefix: str) -> None:
    """登记「不参与 seq 分配」的号（B4：套打批次号进册，只登记 live/voided）。"""
    exists = await db.scalar(
        select(models.NumberAllocation.id).where(models.NumberAllocation.rendered_no == rendered_no)
    )
    if exists:
        return
    db.add(
        models.NumberAllocation(
            template_key=doc_type,
            rendered_no=rendered_no,
            static_prefix=static_prefix,
            seq=None,
            doc_type=doc_type,
            state="live",
        )
    )
