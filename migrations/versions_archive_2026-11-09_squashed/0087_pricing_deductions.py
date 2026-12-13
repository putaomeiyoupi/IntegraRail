"""0087 计价申请抵扣无项目请款明细表（supply_pricing_deductions / purchase_pricing_deductions）

背景
----
合同可有无项目请款（is_lump_sum=true 的整笔预支）与普通计价申请（按清单）
两条请款流。2026-10-18 用户需求（R-0203）：普通计价申请提交时可声明「本次
金额中 X 元核销历史无项目请款」，四个数字同屏体现（本笔含税申请额 / 本次
抵扣 / 实际申请=含税−抵扣 / 剩余待抵扣）。

口径（用户三轮追问拍板「净额入账」）：
  已请款 = Σ普通(含税 − 本笔抵扣) + Σ无项目全额
  未请款 = 合同含税总额 − 已请款
  待抵扣 = Σ无项目 − Σ已抵扣
普通申请加净额校验（含税−抵扣 ≤ 未请款余额）⇒ 永不超；恒等式
「剩余清单 − 池剩 = 未请款余额 ≥ 0」⇒ 最后一步必能吞下整个池 ⇒
抵光之时恰好请满（论证过程见 R-0203）。

本迁移做什么
-----------
新建两张对称的抵扣子表（列/索引/FK 与 ``app/models/contract.py`` 的
SupplyPricingDeduction / PurchasePricingDeduction 逐字对应，对象差分守卫
会比对），并补 ``updated_at`` 的 BEFORE UPDATE 触发器（与 0013/0084/0086
同手法——create_all 不建触发器，迁移库必须在此补齐）。

设计要点：
- FIFO 分配：提交时按无项目请款 id 升序消化本次抵扣额（可跨多笔，
  Σ == 本次抵扣额，由 0 ≤ d ≤ 待抵扣池 保证可分完）；
- 抵扣记录与普通申请记录**同事务**写入（commit 前），失败整体回滚；
- 计价申请无删除端点（只增不改）⇒ 本表无需回滚路径；
- 两个 FK 同指计价申请表：pricing_apply_id=抵扣方（普通申请），
  lump_pricing_apply_id=被核销方（无项目请款），均 CASCADE。

幂等性
-------
两表各自 inspector 预检，已存在即跳过（新建库已由 init_db create_all 建好），
可反复 upgrade。

与 `init_db` 的双真源
--------------------
新建库由 ``init_db`` 的 ``create_all`` 依 models 定义建表（含全部索引）；
本迁移只服务存量迁移库。触发器侧：``app/database.py::_AUDIT_UPDATED_AT_TABLES``
已加两表 ⇒ create_all 库同样拿到 ``trg_*_updated_at``。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "59ac9ce6f15e"  # 0087（uuid 生成，杜绝手编撞号）
down_revision: Union[str, None] = "d8e9f0a1b2c3"  # 0086 收/付款分摊明细表
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = {
    "supply_pricing_deductions": {
        "fk_apply": "fk_supply_pricing_deductions_pricing_apply_id",
        "fk_lump": "fk_supply_pricing_deductions_lump_pricing_apply_id",
        "parent": "pricing_applies",
    },
    "purchase_pricing_deductions": {
        "fk_apply": "fk_purchase_pricing_deductions_pricing_apply_id",
        "fk_lump": "fk_purchase_pricing_deductions_lump_pricing_apply_id",
        "parent": "purchase_pricing_applies",
    },
}


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    for table, spec in TABLES.items():
        if table in insp.get_table_names():
            continue  # 幂等：新建库已由 init_db 建好，存量库才走下面
        op.create_table(
            table,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("pricing_apply_id", sa.Integer(), nullable=False),
            sa.Column("lump_pricing_apply_id", sa.Integer(), nullable=False),
            sa.Column("amount", sa.NUMERIC(precision=14, scale=2, asdecimal=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.ForeignKeyConstraint(["pricing_apply_id"], [f"{spec['parent']}.id"], name=spec["fk_apply"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["lump_pricing_apply_id"], [f"{spec['parent']}.id"], name=spec["fk_lump"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f(f"ix_{table}_pricing_apply_id"), table, ["pricing_apply_id"], unique=False)
        op.create_index(op.f(f"ix_{table}_lump_pricing_apply_id"), table, ["lump_pricing_apply_id"], unique=False)
        # updated_at 的 BEFORE UPDATE 触发器（set_updated_at() 函数由 0013 创建，此处只建触发器）
        op.execute(
            f"CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )


def downgrade() -> None:
    for table, spec in reversed(list(TABLES.items())):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_updated_at ON {table}")
        op.drop_index(op.f(f"ix_{table}_lump_pricing_apply_id"), table_name=table)
        op.drop_index(op.f(f"ix_{table}_pricing_apply_id"), table_name=table)
        op.drop_table(table)
