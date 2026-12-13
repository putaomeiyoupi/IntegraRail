"""0027 供货明细增加已收款金额列（2026-09-03）

背景（P0 回归修复）
------------------
0026 把「甲方收款」的累计口径从「按合同汇总 SUM(supply_collections.amount)」
改成了「按明细累计 supply_items.received_amount」（复刻采购端
purchase_items.paid_amount 的归属明细玩法）。但 supply_items 表**从未有过**
received_amount 列（模型未声明、无迁移、DB 无列），而：

- ``number_checks.supply_collection_guard`` 读 ``i.received_amount`` → AttributeError
- ``routers.supply.create_collection`` 执行
  ``UPDATE supply_items SET received_amount = ...`` → column does not exist

两者都会让**收款接口直接 500**。本迁移补上该列并回填历史收款，
使守卫的「累计不超过合同/明细含税总额」校验重新成立。

口径约定
--------
- 列：NUMERIC(14,2) NOT NULL DEFAULT 0，与 PurchaseItem.paid_amount 对称。
- 回填严格复刻 ``create_collection`` 的分摊算法（权重/分摊口径）：
  * 指定 supply_item_id 的收款 → 全额计入该明细；
  * 未指定的收款 → 按各设备 line_amount 权重比例分摊（运行期整笔请款同款口径），
    **最大余数法**保证 Σ 分摊额 == 收款金额且每份额 ≥ 0（修正末条差额法末条变负的缺陷）。
  * 无明细 / 权重全为 0 → 等额均分（最大余数法兜底）。
- 不回填会让守卫少算历史收款，从而允许超额收款，故回填是修复的必要组成部分。
"""
from decimal import Decimal, ROUND_HALF_UP

import sqlalchemy as sa
from alembic import op

revision = "f2a3b4c5d6e7"
down_revision = "e1f2a3b4c5d6"  # 0027 挂在 0026 之后
branch_labels = None
depends_on = None


def _largest_remainder(amt_dec: Decimal, weights):
    """最大余数法：把 amt_dec（Decimal，2dp）按 weights 分摊为若干 2dp 份额，
    保证 Σ 份额 == amt_dec 且每份额 >= 0（避免末条差额法在大量小权重时末条变负）。"""
    n = len(weights)
    if n == 0:
        return []
    amt_cents = int((amt_dec * 100).to_integral_value(rounding=ROUND_HALF_UP))
    total_w = sum(weights)
    if total_w <= 0:
        base = [amt_cents // n] * n
        rem = amt_cents - base[0] * n
        cents = base[:]
        for i in range(max(rem, 0)):
            cents[i] += 1
        return [Decimal(c) / Decimal(100) for c in cents]
    exact_cents = [Decimal(amt_cents) * w / total_w for w in weights]
    floor_cents = [int(c) for c in exact_cents]
    rem = max(0, amt_cents - sum(floor_cents))
    # 按小数部分从大到小分配剩余分：Σ == amt_cents 且每份额 >= 0
    order = sorted(range(n), key=lambda i: (exact_cents[i] - floor_cents[i]), reverse=True)
    cents = floor_cents[:]
    for i in order[:rem]:
        cents[i] += 1
    return [Decimal(c) / Decimal(100) for c in cents]


def _backfill_unassigned(conn) -> None:
    """回填「未指定归属明细」的历史收款。
    权重用各设备 line_amount（与运行期整笔请款分摊口径一致；此迁移执行时 is_lump_sum
    列尚未由 0028 加入，无法区分整笔/普通，统一按 line_amount 权重）。分摊用最大余数法
    （见 _largest_remainder）保证 Σ==收款额且每份额≥0（修正原末条差额法末条变负的缺陷）。"""
    rows = conn.execute(
        sa.text(
            """
            SELECT id, contract_id, amount
            FROM supply_collections
            WHERE supply_item_id IS NULL
            ORDER BY id
            """
        )
    ).fetchall()

    for _cid, contract_id, amount in rows:
        items = conn.execute(
            sa.text(
                "SELECT id, COALESCE(line_amount, 0)::numeric AS w "
                "FROM supply_items WHERE contract_id = :cid ORDER BY id"
            ),
            {"cid": contract_id},
        ).fetchall()
        if not items:
            continue

        amt = Decimal(str(amount or 0))
        weights = [Decimal(str(it[1])) for it in items]
        shares = _largest_remainder(amt, weights)

        for it, share in zip(items, shares):
            conn.execute(
                sa.text(
                    "UPDATE supply_items SET received_amount = round(received_amount + :s, 2) "
                    "WHERE id = :iid"
                ),
                {"s": str(share), "iid": it[0]},
            )


def upgrade():
    op.add_column(
        "supply_items",
        sa.Column(
            "received_amount",
            sa.Numeric(14, 2),
            nullable=False,
            # ⚠️ 用字符串而非 sa.text("0")：模型侧声明的是 server_default="0"，
            # create_all 会渲染成 DEFAULT '0'::numeric；若这里用 sa.text("0") 会
            # 渲染成裸片段 DEFAULT 0，数值等价但文本不同，会让
            # test_alembic_vs_init_db_schema_no_diff 判定结构不一致。
            server_default="0",
        ),
    )

    conn = op.get_bind()

    # 0) 补建 b0cab51822fa（0026 之前的分支迁移）遗漏的索引：该迁移只加了
    #    pricing_apply_id 列与外键，未建索引，而模型声明了 index=True，
    #    导致 alembic check 报 add_index。放在 0027 里补，对新库同样生效
    #    （0027 的 down_revision 链保证它在 b0cab51822fa 之后执行）。
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_supply_collections_pricing_apply_id "
            "ON supply_collections (pricing_apply_id)"
        )
    )

    # 1) 指定明细的历史收款：全额计入该明细
    conn.execute(
        sa.text(
            """
            UPDATE supply_items si
            SET received_amount = round(si.received_amount + agg.s, 2)
            FROM (
                SELECT supply_item_id AS iid, SUM(amount) AS s
                FROM supply_collections
                WHERE supply_item_id IS NOT NULL
                GROUP BY supply_item_id
            ) agg
            WHERE si.id = agg.iid
            """
        )
    )

    # 2) 未指定明细的历史收款：按比例分摊
    _backfill_unassigned(conn)


def downgrade():
    # 幂等：该索引由 0027 的 upgrade 补建，若历史库上本就不存在（例如 0027 首次
    # 执行时尚未加入补建逻辑），DROP 会抛错并卡住整个 downgrade，故用 IF EXISTS。
    op.execute("DROP INDEX IF EXISTS ix_supply_collections_pricing_apply_id")
    op.drop_column("supply_items", "received_amount")
