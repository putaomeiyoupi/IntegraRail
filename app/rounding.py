"""合同级尾差对账（2026-08-31 排期 A-1 形态 2 落地）。

背景：明细行金额 ``line_amount`` 由 DB 逐行 ``round(qty*price*(1+tax), 2)``（PG HALF_UP）
生成；而合同总额取数学正确的 ``round(Σ 精确金额, 2)``（HALF_UP，见 ``_exact_total``）。
两者在 .5 分边界可能差 ±0.01（如两行各 0.015 → 行各 0.02、合计 0.04，总额 round(0.03)=0.03）。

对策（形态 2）：``reconcile_rounding`` 在每次改变行金额的写路径后调用——
把尾差落库到**末行**（id 最大）的 ``rounding_adj`` 列，并 INSERT 一条
``rounding_adjustments`` 审计记录；展示金额 = ``line_amount + rounding_adj``，
从而保证 Σ(明细展示) == 合同总额，收款/付款上限与前端显示完全一致。

实现要点：
- 行锁（SELECT ... FOR UPDATE）本合同全部明细：写路径本身已在做「读→写」，
  对账在此之上追加「读余量 → 写末行」，锁住明细使同合同的对账串行化，防并发双写 adj；
- 增量语义：diff = 总额 − Σ(当前展示金额)，末行 rounding_adj += diff。多次调用幂等，
  且对历史补差自动修正（如明细增删后尾差方向改变）；diff == 0 时无动作、不写审计；
- 金额合成全程 Decimal（ORM 列即 Decimal），最后才 quantize，杜绝 float 误差。
"""
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .money import _d  # 统一 Decimal 化：ORM 列是 Decimal，但 identity map 复用时属性可能被赋成 float

_TOTAL_Q = Decimal("0.01")


def _exact_total(items) -> Decimal:
    """合同总额 = round(Σ(qty × price × (1+tax)) 精确, 2)（HALF_UP，数学正确口径）。

    ⚠️ 与 app/models/ 的 line_amount Computed（PG round=HALF_UP）同向；
       与逐行 line_amount 的 Σ 可能差 ±0.01，正是 reconcile 要补的尾差。
    ⚠️ 每个操作数都必须经 _d() 转 Decimal：PATCH/调整路径经 identity map 复用对象时，
       被赋值的属性（如 planned_qty=0.5）是 float，与 Decimal 列值相乘会 TypeError。
    """
    exact = sum(
        (_d(it.planned_qty) * _d(it.unit_price) * (1 + _d(it.tax_rate)) for it in items),
        Decimal(0),  # 空明细时 sum() 返回 int 0，无 .quantize —— 必须给 Decimal 初值
    )
    return exact.quantize(_TOTAL_Q, rounding=ROUND_HALF_UP)


def display_line_amount(it) -> float:
    """明细展示金额 = DB line_amount + rounding_adj（补差后），与 Σ == 合同总额 一致。

    ⚠️ 同 _exact_total：经 _d() 防御 float/Decimal 混合（内存属性可能是 float）。
    """
    return float(_d(it.line_amount) + _d(it.rounding_adj))


async def lock_contract_items(db: AsyncSession, ctype: str, cid: int) -> None:
    """按 **id 升序** 锁住某合同全部明细（``SELECT ... FOR UPDATE``），供写路径加锁。

    为什么不是「先锁目标行、再让 reconcile 锁全表」：那会形成**不一致的加锁顺序**——
    A 先拿 item 5、再要 3；B 先拿 item 3、再要 5 ⇒ 互等死锁（40P01）。
    统一从「全表按 id 升序」这一个入口进锁，与 :func:`reconcile_rounding` 内部顺序一致。

    典型用法（数量调整 / 明细编辑）::

        item = await db.get(Item, item_id)        # 先读归属（不加锁）
        await lock_contract_items(db, "supply", item.contract_id)
        await db.refresh(item)                    # 锁内重读，拿到最新累计量
        ...guard...                               # 守卫与写入都在锁内

    Args:
        db: 数据库会话。
        ctype: ``'supply'`` | ``'purchase'``。
        cid: 合同 id。
    """
    item_cls = models.SupplyItem if ctype == "supply" else models.PurchaseItem
    await db.execute(
        select(item_cls.id)
        .where(item_cls.contract_id == cid)
        .order_by(item_cls.id.asc())
        .with_for_update()
    )


async def reconcile_rounding(
    db: AsyncSession,
    ctype: str,
    cid: int,
    created_by: Optional[int] = None,
) -> Decimal:
    """对账合同级尾差：diff ≠ 0 时末行补差并写审计，返回本次补差量（0 = 无变化）。

    Args:
        ctype: 'supply' | 'purchase'（决定明细表与表名）。
        cid: 合同 id。
        created_by: 触发写路径的用户 id（审计 created_by），可空。

    Returns:
        本次补差量（Decimal，范围通常 ±0.01）；0 表示无需调整。
    """
    item_cls = models.SupplyItem if ctype == "supply" else models.PurchaseItem
    # R-0320：item_cls 是动态类参数，mypy 只能推断到 Base（没有 line_amount/rounding_adj）。
    #   运行时一定是具体模型，cast 表达这一点，而不是给每行加 type: ignore。
    items = cast("list[Any]", (await db.execute(
        select(item_cls)
        .where(item_cls.contract_id == cid)
        # ⚠️ 0097（R-0232）：软删行（deleted_at IS NOT NULL）不再参与合同尾差对账 ——
        #   「合同总额 vs Σ明细展示」的口径必须与读侧过滤一致，否则软删一条明细后
        #   末行会被错误补差（把已删行的金额又摊回来）。
        .where(item_cls.deleted_at.is_(None))
        .order_by(item_cls.id.asc())
        .with_for_update()
    )).scalars().all())
    if not items:
        return Decimal(0)

    total = _exact_total(items)
    lines_sum = sum(
        _d(it.line_amount) + _d(it.rounding_adj) for it in items
    )
    diff = total - lines_sum  # 需要末行调整量（含对历史补差的修正）
    if diff == 0:
        return Decimal(0)

    last = items[-1]
    last.rounding_adj = _d(last.rounding_adj) + diff
    db.add(models.RoundingAdjustment(
        owner_type=ctype,
        owner_id=cid,
        line_table=item_cls.__tablename__,
        line_id=last.id,
        total_amount=total,
        lines_sum=lines_sum,
        diff=diff,
        adjusted_amount=_d(last.line_amount) + _d(last.rounding_adj),
        created_by=created_by,
    ))
    return diff


def apportion_with_cap(
    amount: Decimal,
    weights: list,
    caps: list,
) -> list:
    """按权重分摊金额，且每份不超过对应上限（最大余数法 + 逐轮封顶）。

    Args:
        amount: 本次收款/付款金额（Decimal）。
        weights: 各设备比例权重（line_amount 或本期请款金额），与 caps 等长。
        caps: 各设备分摊上限（未付额 = 含税总价 − 已收/已付，0 表示已满剔除）。

    Returns:
        与 weights 等长的分摊份额列表（Decimal，每份 ≤ 对应 cap 且 ≥ 0，Σ == amount）。

    ⚠️ 逐轮封顶：权重法可能让某设备「分摊前未满、分摊后超」——先按最大余数法算比例份额，
       超上限的截断到 cap，差额汇集后按剩余权重继续分给未触顶设备；重复直至全部分配。
       每轮保证 Σ 守恒且每份非负；若剩余额度不足以承接全部金额（Σ caps < amount）报 ValueError。
    """
    if len(weights) != len(caps) or not weights:
        raise ValueError("apportion_with_cap: weights 与 caps 长度必须一致且非空")
    amount_cents = int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))
    n = len(weights)
    caps_cents = [max(int((Decimal(c) * 100).to_integral_value(rounding=ROUND_HALF_UP)), 0) for c in caps]
    if sum(caps_cents) < amount_cents:
        raise ValueError(
            f"apportion_with_cap: 各设备可分摊额度合计 {sum(caps_cents) / 100:.2f} 小于本次金额 {amount:.2f}"
        )

    cents = [0] * n
    remaining = amount_cents
    active = [i for i in range(n) if caps_cents[i] > 0]  # 可分摊的设备（cap=0 已满剔除）
    # 权重全 0 或全非正：退化为均分
    w = [Decimal(x) for x in weights]
    if sum(w) <= 0:
        w = [Decimal(1)] * n

    # 逐轮：比例分配 → 余数按小数部分分配 → 截顶 → 差额进下一轮。
    # active 每轮过滤掉已触顶设备，故轮数 ≤ n，必收敛。
    while remaining > 0 and active:
        active = [i for i in active if caps_cents[i] > cents[i]]
        if not active:
            break
        total_w = sum(Decimal(w[i]) for i in active)
        if total_w <= 0:
            # 防御性均分（权重全 0 时）：每份 ≤ cap，直接分完
            for i in active:
                alloc = min(remaining, caps_cents[i] - cents[i])
                cents[i] += alloc
                remaining -= alloc
            break
        exact = {i: remaining * Decimal(w[i]) / total_w for i in active}
        floor_sum = 0
        for i in active:
            f = int(exact[i])
            cents[i] += f
            floor_sum += f
        rem = remaining - floor_sum
        order = sorted(active, key=lambda i: exact[i] - int(exact[i]), reverse=True)
        for i in order:
            if rem <= 0:
                break
            if caps_cents[i] > cents[i]:
                cents[i] += 1
                rem -= 1
        # 🔴 截顶：超出 cap 的部分回流为 remaining，下一轮再分。
        #
        # ⚠️⚠️ **`rem` 也必须一起回流**（2026-10-03 审计 P0-1 修复）：上面「余数按小数部分分配」
        # 是**每份只加 1 分**的一轮分配；当本轮所有 active 设备都恰好顶到 cap 时（`caps_cents[i] > cents[i]`
        # 全部不成立），它一个都分不出去 ⇒ **`rem` 残值原样滞留**。
        # 原写法 `remaining = overflow` 只回收了「截顶溢出」，**丢掉了这部分残值** ⇒
        # 返回的 Σ 份额 < 本次金额 ⇒ 调用方（收款/付款）写库后
        # 「单据金额 > Σ明细 received_amount/paid_amount」，两边永久对不上、合同级上限校验失真。
        #
        # 实测复现（修复前）：apportion_with_cap(0.05, [1,1,1], [0.01,0.01,100])
        #   → shares=[0.01, 0.01, 0.02]，Σ=0.04，**丢 1 分**。
        overflow = 0
        for i in active:
            if cents[i] > caps_cents[i]:
                overflow += cents[i] - caps_cents[i]
                cents[i] = caps_cents[i]
        # `rem > 0` 意味着本轮一分都没分出去 ⇒ 这些额度必须留给下一轮，否则凭空消失。
        remaining = overflow + max(rem, 0)
    if remaining > 0:
        # 全部触顶仍有余量（Σ caps < amount 时本已拒绝，此处为防御兜底）
        for i in range(n):
            if caps_cents[i] > cents[i] and remaining > 0:
                alloc = min(remaining, caps_cents[i] - cents[i])
                cents[i] += alloc
                remaining -= alloc
    # 守恒是本函数对调用方的**硬承诺**（docstring「Σ == amount」）：宁可显式炸掉，
    # 也不能返回一份「少分了钱」的份额列表让上层安静地写进库（那会让明细与单据永久对不上）。
    # 走到这里 remaining 必为 0（Σ caps ≥ amount 已在开头校验），非 0 说明上面还有漏洞。
    if remaining > 0:  # pragma: no cover —— 防御性断言，正常路径不可达
        raise ValueError(
            f"apportion_with_cap: 内部错误——应有 {amount_cents / 100:.2f} 可分摊，"
            f"实际仅分出 {(amount_cents - remaining) / 100:.2f}（缺口 {remaining / 100:.2f}）"
        )
    return [Decimal(c) / Decimal(100) for c in cents]
