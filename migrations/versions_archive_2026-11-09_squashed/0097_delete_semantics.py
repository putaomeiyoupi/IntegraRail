"""0097 删除语义四分类 + 软删基础设施（P2 / R-0232）

设计见 `docs/DELETE_LEDGER_PLAN_2026-10-29.md` §6 P2 与 `app/delete_guards.py`。

内容（五块，全部幂等）：
  ① 加列：materials/customers/suppliers.is_active；supply_items/purchase_items.deleted_at；
     8 张单据表.voided_at（本轮 void 端点只接 shipments/orders，其余列预留）。
  ② dedup 唯一索引改**部分唯一** `WHERE deleted_at IS NULL`（P2-3 去重类；先建新、再删旧。
     ⚠️ 单号/编码类唯一索引**一律不动**（D1 红线：加 WHERE 会让作废号被复用）；
     ⚠️ materials.code 按 DEC-3 永不回收，**不改**（收口条件中该句已被 DEC-3 推翻）。
     本机/开发库数据量小用普通 CREATE；生产部署若表大应改
     `CREATE UNIQUE INDEX CONCURRENTLY`（Alembic 需 autocommit_block，届时再换）。
  ③ 表注释：主语义逐表 COMMENT（真源 = app.delete_guards.TABLE_COMMENTS）。
  ④ 兜底触发器：明细脏删 / 合同下游 / 已打印单据（真源 = app.delete_guards.guard_sqls）。

与 `init_db` 双真源：init_db 侧同步补列（ADD COLUMN IF NOT EXISTS）、
部分唯一索引重建与触发器挂接（复用本模块同一函数），对象差分守卫（test_alembic_migration）抓漂移。
"""
from typing import Sequence, Union

from alembic import op

from app.delete_guards import comment_sqls, guard_sqls

revision: str = "e8b2f6a4c1d9"  # 0097
down_revision: Union[str, None] = "b3f7d1c8e264"  # 0096 audit_layer
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (表, 列, 类型) —— 与 init_db 的补列清单逐字一致（双真源）
_NEW_COLUMNS = (
    # 停用（DEC-3）
    ("materials", "is_active", "BOOLEAN NOT NULL DEFAULT true"),
    ("customers", "is_active", "BOOLEAN NOT NULL DEFAULT true"),
    ("suppliers", "is_active", "BOOLEAN NOT NULL DEFAULT true"),
    # 软删（DEC-4）
    ("supply_items", "deleted_at", "TIMESTAMP WITH TIME ZONE"),
    ("purchase_items", "deleted_at", "TIMESTAMP WITH TIME ZONE"),
    # 作废（B3 单向；8 张单据表）
    ("supply_shipments", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("purchase_orders", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("purchase_arrivals", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("transfer_records", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("supply_collections", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("purchase_payments", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("pricing_applies", "voided_at", "TIMESTAMP WITH TIME ZONE"),
    ("purchase_pricing_applies", "voided_at", "TIMESTAMP WITH TIME ZONE"),
)

# P2-3 去重类唯一索引：重建为部分唯一（软删行让位）。键与 0071 **逐字一致**
# （裸 cate 列 + NULLS NOT DISTINCT；勿改 coalesce 表达式 —— 索引定义与模型侧
#  Index(postgresql_where) 必须两边同构，对象差分守卫抓漂移）。
_SUPPLY_DEDUP = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_supply_items_dedup "
    "ON supply_items (contract_id, material_id, "
    "cate1, cate2, cate3, cate4, cate5, cate6) "
    "NULLS NOT DISTINCT WHERE deleted_at IS NULL"
)
_PURCHASE_DEDUP = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_items_dedup "
    "ON purchase_items (contract_id, material_id) "
    "WHERE deleted_at IS NULL"
)


def upgrade() -> None:
    # ① 加列（ADD COLUMN IF NOT EXISTS 天然幂等）
    for tbl, col, typ in _NEW_COLUMNS:
        op.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col} {typ}")
    # ② dedup 部分唯一重建：先建新、再删旧（P2-3；新名带 _partial 后缀避免同名互斥）
    op.execute(_SUPPLY_DEDUP.replace("uq_supply_items_dedup", "uq_supply_items_dedup_partial"))
    op.execute(_PURCHASE_DEDUP.replace("uq_purchase_items_dedup", "uq_purchase_items_dedup_partial"))
    op.execute("DROP INDEX IF EXISTS uq_supply_items_dedup")
    op.execute("DROP INDEX IF EXISTS uq_purchase_items_dedup")
    op.execute(
        "ALTER INDEX uq_supply_items_dedup_partial RENAME TO uq_supply_items_dedup"
    )
    op.execute(
        "ALTER INDEX uq_purchase_items_dedup_partial RENAME TO uq_purchase_items_dedup"
    )
    # ③ 表注释
    for sql in comment_sqls():
        op.execute(sql)
    # ④ 兜底触发器
    for sql in guard_sqls():
        op.execute(sql)


def downgrade() -> None:
    # 兜底触发器**不回滚**（幂等重建、保留兜底更安全；downgrade 只回滚结构）。
    # 反向：索引退回普通唯一（⚠️ 若已有软删行，重建普通唯一会失败 —— fail loudly）
    op.execute("DROP INDEX IF EXISTS uq_supply_items_dedup")
    op.execute("DROP INDEX IF EXISTS uq_purchase_items_dedup")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_supply_items_dedup "
        "ON supply_items (contract_id, material_id, "
        "cate1, cate2, cate3, cate4, cate5, cate6) NULLS NOT DISTINCT"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_items_dedup "
        "ON purchase_items (contract_id, material_id)"
    )
    for tbl, col, _typ in reversed(_NEW_COLUMNS):
        op.execute(f"ALTER TABLE {tbl} DROP COLUMN IF EXISTS {col}")
