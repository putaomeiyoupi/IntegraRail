"""0108 货物地点结构化：party_addresses + 仓库所有者/合同 + 六处单据地点字段（2026-11-06）

设计见 `docs/system_design_goods_location_2026-11-05.md` v3.3（P1）。

前置：**本迁移假设五张物流单据表为空**。地点字段从自由文本改为 `NOT NULL` 外键，
历史文本（「主仓 / 一号仓 / 仓库1」并存）无法可靠映射 ⇒ 使用者 2026-11-06 决定
（Q4）dev 直接清空，清理走独立脚本 `scripts/purge_logistics_p1.py --yes`。
迁移内**不做 TRUNCATE**（会在新库/重放/CI 误删真实数据）；表非空时直接 fail-loud。

本迁移做四件事
--------------
1. `party_addresses`：客户/供应商多地址簿（互斥双 FK + 每主体一个默认地址的两条部分唯一索引）；
2. `warehouses`：所有者（`owner_type` + 三选一标识）+ 可选合同（供货/采购二选一）+ 默认仓；
   ⚠️ **没有 `is_owned`**：`owner_type='self'` 即自有（v3.2 去冗余）；
3. 六处单据地点改结构化纯 FK（采购下单/到货/签收、供货下单/到货、移交）；
4. 仓库单据补来源与客户维度（出库/调拨的 `source_*`、出库的收货地址与客户）。

三个必须解释的取舍
------------------
1. **供货到货不复制下单地点**：同一事实存两份必然漂移。改为 `parent_shipment_id` 自引用 FK，
   到货行留空 = 继承下单，非空 = 实际偏离；地址快照只在下单行存一次。
2. **`to_display` 只在客户地址目标下非空**：目标是自有仓时实时读 `warehouses.name`，
   否则仓改名后历史移交单会显示旧名（`ck_tr_display_external` 钉死）。
3. **客户仓出库不填 `to_customer_id`**：客户由 `warehouses.owner_customer_id` 推导，
   报表走 `v_outbound_customer`。跨表条件 CHECK 写不出来 ⇒ 应用层 + 对账守住。

幂等：全部 `IF NOT EXISTS` 语义（列用 `ADD COLUMN IF NOT EXISTS`，索引/约束用
`DO $$ ... IF NOT EXISTS`），重放安全。downgrade 反向删除新增列并恢复文本列（数据已清空，
恢复的是**结构**，不是内容）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f2b7d3c9e614"
down_revision: Union[str, None] = "d4e18c6f2a95"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 必须清空的物流表（表非空就不能上 NOT NULL）
_PLACE_TABLES = (
    "purchase_orders",
    "purchase_arrivals",
    "purchase_signoffs",
    "supply_shipments",
    "transfer_records",
)


def _assert_empty(bind) -> None:
    bad = []
    for t in _PLACE_TABLES:
        n = int(bind.execute(sa.text(f"SELECT count(*) FROM {t}")).scalar() or 0)
        if n:
            bad.append(f"{t}={n}")
    if bad:
        raise RuntimeError(
            "0108 前置检查失败：以下物流表非空，无法把地点字段收紧为 NOT NULL —— "
            + "，".join(bad)
            + "。请先运行 `python scripts/purge_logistics_p1.py --yes`（会清空这些单据，"
              "不可逆，务必先备份），或改为设计期初建账方案。"
        )


def _add_fk(bind, table: str, name: str, col: str, ref_table: str, ondelete: str) -> None:
    """幂等添加**显式命名**的外键。

    ⚠️ 必须显式命名：本项目要求「FK 两侧 name= 逐字一致」，且对象差分守卫会把
    自动名（`<表>_<列>_fkey`）与模型声明的不一致当成漂移。
    """
    if _constraint_exists(bind, name):
        return
    bind.execute(sa.text(
        f"ALTER TABLE {table} ADD CONSTRAINT {name} "
        f"FOREIGN KEY ({col}) REFERENCES {ref_table}(id) ON DELETE {ondelete}"
    ))


def _constraint_exists(bind, name: str) -> bool:
    return bool(bind.execute(sa.text(
        "SELECT 1 FROM pg_constraint WHERE conname = :n"
    ), {"n": name}).scalar())


def upgrade() -> None:
    bind = op.get_bind()
    _assert_empty(bind)

    # ---------------------------------------------------------------- ① 地址簿
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS party_addresses (
            id           SERIAL PRIMARY KEY,
            customer_id  INTEGER,
            supplier_id  INTEGER,
            label        VARCHAR(40)  NOT NULL DEFAULT '收货地址',
            address      VARCHAR(255) NOT NULL,
            contact      VARCHAR(50),
            phone        VARCHAR(40),
            is_default   BOOLEAN NOT NULL DEFAULT false,
            is_active    BOOLEAN NOT NULL DEFAULT true,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """))
    _add_fk(bind, "party_addresses", "fk_pa_customer", "customer_id", "customers", "CASCADE")
    _add_fk(bind, "party_addresses", "fk_pa_supplier", "supplier_id", "suppliers", "CASCADE")
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_pa_one_party') THEN
                ALTER TABLE party_addresses ADD CONSTRAINT ck_pa_one_party CHECK (
                    (customer_id IS NOT NULL AND supplier_id IS NULL)
                 OR (customer_id IS NULL AND supplier_id IS NOT NULL)
                );
            END IF;
        END $$;
    """))
    # ⚠️ 默认地址唯一**必须拆两条**：单条 (customer_id, supplier_id) 在另一列为 NULL 时
    #    PG 的 NULLS DISTINCT 不判重，同一客户两条默认地址可以并存。
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_pa_customer_default "
        "ON party_addresses (customer_id) WHERE is_default AND customer_id IS NOT NULL"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_pa_supplier_default "
        "ON party_addresses (supplier_id) WHERE is_default AND supplier_id IS NOT NULL"
    ))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_pa_customer ON party_addresses (customer_id)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_pa_supplier ON party_addresses (supplier_id)"))

    # ---------------------------------------------------------------- ② 仓库：所有者 + 合同
    for col, ddl in (
        ("owner_type", "VARCHAR(20) NOT NULL DEFAULT 'self'"),
        ("owner_customer_id", "INTEGER"),
        ("owner_supplier_id", "INTEGER"),
        ("owner_name", "VARCHAR(150)"),
        ("supply_contract_id", "INTEGER"),
        ("purchase_contract_id", "INTEGER"),
        ("is_default", "BOOLEAN NOT NULL DEFAULT false"),
    ):
        op.execute(sa.text(f"ALTER TABLE warehouses ADD COLUMN IF NOT EXISTS {col} {ddl}"))

    for name, col, ref, act in (
        ("fk_wh_owner_customer", "owner_customer_id", "customers", "RESTRICT"),
        ("fk_wh_owner_supplier", "owner_supplier_id", "suppliers", "RESTRICT"),
        ("fk_wh_supply_contract", "supply_contract_id", "supply_contracts", "SET NULL"),
        ("fk_wh_purchase_contract", "purchase_contract_id", "purchase_contracts", "SET NULL"),
    ):
        _add_fk(bind, "warehouses", name, col, ref, act)

    # 单个 CHECK 同时保证「类型合法」与「标识列一一对应」，杜绝「非自有却没有所有者」
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_warehouses_owner') THEN
                ALTER TABLE warehouses ADD CONSTRAINT ck_warehouses_owner CHECK (
                    (owner_type = 'self'     AND owner_customer_id IS NULL     AND owner_supplier_id IS NULL     AND owner_name IS NULL)
                 OR (owner_type = 'customer' AND owner_customer_id IS NOT NULL AND owner_supplier_id IS NULL     AND owner_name IS NULL)
                 OR (owner_type = 'supplier' AND owner_customer_id IS NULL     AND owner_supplier_id IS NOT NULL AND owner_name IS NULL)
                 OR (owner_type = 'other'    AND owner_customer_id IS NULL     AND owner_supplier_id IS NULL     AND owner_name IS NOT NULL)
                );
            END IF;
        END $$;
    """))
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_warehouses_one_contract') THEN
                ALTER TABLE warehouses ADD CONSTRAINT ck_warehouses_one_contract
                    CHECK (supply_contract_id IS NULL OR purchase_contract_id IS NULL);
            END IF;
        END $$;
    """))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_warehouses_default_owned "
        "ON warehouses (is_default) WHERE is_default AND owner_type = 'self'"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_warehouses_default_customer "
        "ON warehouses (owner_customer_id) WHERE is_default AND owner_customer_id IS NOT NULL"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_warehouses_default_supplier "
        "ON warehouses (owner_supplier_id) WHERE is_default AND owner_supplier_id IS NOT NULL"
    ))

    # ---------------------------------------------------------------- ③ 六处单据地点
    # 采购下单：下单即定收货仓（入自有仓或客户仓）
    op.execute(sa.text(
        "ALTER TABLE purchase_orders ADD COLUMN IF NOT EXISTS deliver_to_warehouse_id INTEGER"
    ))
    _add_fk(bind, "purchase_orders", "fk_po_deliver_to_wh",
            "deliver_to_warehouse_id", "warehouses", "RESTRICT")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_po_deliver_to_wh ON purchase_orders (deliver_to_warehouse_id)"
    ))

    # 采购到货：实际到仓（事实），删掉自由文本列
    op.execute(sa.text(
        "ALTER TABLE purchase_arrivals ADD COLUMN IF NOT EXISTS warehouse_id INTEGER"
    ))
    _add_fk(bind, "purchase_arrivals", "fk_parr_warehouse", "warehouse_id", "warehouses", "RESTRICT")
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_pa_warehouse ON purchase_arrivals (warehouse_id)"))
    op.execute(sa.text("ALTER TABLE purchase_arrivals DROP COLUMN IF EXISTS warehouse"))

    # 采购签收：删掉 from_party/to_party 自由文本
    op.execute(sa.text(
        "ALTER TABLE purchase_signoffs ADD COLUMN IF NOT EXISTS warehouse_id INTEGER"
    ))
    _add_fk(bind, "purchase_signoffs", "fk_pso_warehouse", "warehouse_id", "warehouses", "RESTRICT")
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_pso_warehouse ON purchase_signoffs (warehouse_id)"))
    for col in ("from_party", "to_party"):
        op.execute(sa.text(f"ALTER TABLE purchase_signoffs DROP COLUMN IF EXISTS {col}"))

    # 供货：parent_shipment_id 取代 order_no 字符串匹配；地点留空 = 继承下单
    op.execute(sa.text(
        "ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS parent_shipment_id INTEGER"
    ))
    _add_fk(bind, "supply_shipments", "fk_ss_parent",
            "parent_shipment_id", "supply_shipments", "CASCADE")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ss_parent ON supply_shipments (parent_shipment_id)"
    ))
    # ⚠️ 顺序：**先加列，再加外键**（外键引用尚不存在的列会直接 UndefinedColumn）
    for col, ddl in (
        ("from_warehouse_id", "INTEGER"),
        ("to_customer_address_id", "INTEGER"),
    ):
        op.execute(sa.text(f"ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS {col} {ddl}"))
    _add_fk(bind, "supply_shipments", "fk_ss_from_warehouse",
            "from_warehouse_id", "warehouses", "RESTRICT")
    _add_fk(bind, "supply_shipments", "fk_ss_to_customer_address",
            "to_customer_address_id", "party_addresses", "RESTRICT")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ss_from_warehouse ON supply_shipments (from_warehouse_id)"
    ))

    # 移交：源仓必填，目标二选一
    for col, ddl in (
        ("from_warehouse_id", "INTEGER"),
        ("to_customer_address_id", "INTEGER"),
        ("to_warehouse_id", "INTEGER"),
        ("to_display", "VARCHAR(200)"),
    ):
        op.execute(sa.text(f"ALTER TABLE transfer_records ADD COLUMN IF NOT EXISTS {col} {ddl}"))
    _add_fk(bind, "transfer_records", "fk_tr_from_warehouse",
            "from_warehouse_id", "warehouses", "RESTRICT")
    _add_fk(bind, "transfer_records", "fk_tr_to_customer_address",
            "to_customer_address_id", "party_addresses", "RESTRICT")
    _add_fk(bind, "transfer_records", "fk_tr_to_warehouse",
            "to_warehouse_id", "warehouses", "RESTRICT")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_tr_from_warehouse ON transfer_records (from_warehouse_id)"
    ))
    for col in ("from_party", "to_party"):
        op.execute(sa.text(f"ALTER TABLE transfer_records DROP COLUMN IF EXISTS {col}"))

    # ---------------------------------------------------------------- ④ 收紧为 NOT NULL（表已空）
    for tbl, col in (
        ("purchase_orders", "deliver_to_warehouse_id"),
        ("purchase_arrivals", "warehouse_id"),
        ("purchase_signoffs", "warehouse_id"),
        ("transfer_records", "from_warehouse_id"),
    ):
        op.execute(sa.text(f"ALTER TABLE {tbl} ALTER COLUMN {col} SET NOT NULL"))

    # 供货下单行必填地点；到货行留空 = 继承（NULL 有语义，不是「漏填」）
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_ss_place_by_kind') THEN
                ALTER TABLE supply_shipments ADD CONSTRAINT ck_ss_place_by_kind CHECK (
                    kind <> 'order'
                 OR (from_warehouse_id IS NOT NULL AND delivery_address IS NOT NULL)
                );
            END IF;
        END $$;
    """))
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_tr_one_target') THEN
                ALTER TABLE transfer_records ADD CONSTRAINT ck_tr_one_target CHECK (
                    (to_customer_address_id IS NOT NULL AND to_warehouse_id IS NULL)
                 OR (to_customer_address_id IS NULL AND to_warehouse_id IS NOT NULL)
                );
            END IF;
        END $$;
    """))
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_tr_display_external') THEN
                ALTER TABLE transfer_records ADD CONSTRAINT ck_tr_display_external CHECK (
                    (to_warehouse_id IS NOT NULL AND to_display IS NULL)
                 OR (to_customer_address_id IS NOT NULL)
                );
            END IF;
        END $$;
    """))

    # ---------------------------------------------------------------- ⑤ 仓库单据：来源与客户
    for tbl in ("wh_outbound_orders", "wh_transfer_orders"):
        for col, ddl in (
            ("source_type", "VARCHAR(30)"),
            ("source_id", "INTEGER"),
            ("source_no", "VARCHAR(60)"),
        ):
            op.execute(sa.text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col} {ddl}"))
    op.execute(sa.text(
        "ALTER TABLE wh_outbound_orders ADD COLUMN IF NOT EXISTS delivery_address VARCHAR(255)"
    ))
    op.execute(sa.text(
        "ALTER TABLE wh_outbound_orders ADD COLUMN IF NOT EXISTS to_customer_id INTEGER"
    ))
    _add_fk(bind, "wh_outbound_orders", "fk_woo_to_customer",
            "to_customer_id", "customers", "SET NULL")

    # 幂等：一张源单只能生成一张**未作废**的仓库单据。
    # ⚠️ 用部分唯一索引（status <> 'void'）：普通唯一索引会让作废后的单据永久占位，
    #    用户无法重新生成。
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_wio_source_live "
        "ON wh_inbound_orders (source_type, source_id) "
        "WHERE source_id IS NOT NULL AND status <> 'void'"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_woo_source_live "
        "ON wh_outbound_orders (source_type, source_id) "
        "WHERE source_id IS NOT NULL AND status <> 'void'"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_wto_source_live "
        "ON wh_transfer_orders (source_type, source_id) "
        "WHERE source_id IS NOT NULL AND status <> 'void'"
    ))

    # ---------------------------------------------------------------- ⑥ 审计触发器
    op.execute(sa.text(
        "DROP TRIGGER IF EXISTS trg_audit_change ON party_addresses"
    ))
    op.execute(sa.text(
        "CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON party_addresses "
        "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))
    op.execute(sa.text(
        "COMMENT ON TABLE party_addresses IS "
        "'往来单位地址簿（客户/供应商多地址；互斥双 FK + 每主体一个默认地址）。2026-11-06 / 0108'"
    ))


def downgrade() -> None:
    # 反向：先删引用，后删被引用（**不要 reversed 整个列表** —— 0106 已踩过）
    op.execute(sa.text("DROP INDEX IF EXISTS uq_wto_source_live"))
    op.execute(sa.text("DROP INDEX IF EXISTS uq_woo_source_live"))
    op.execute(sa.text("DROP INDEX IF EXISTS uq_wio_source_live"))
    for col in ("to_customer_id", "delivery_address", "source_no", "source_id", "source_type"):
        op.execute(sa.text(f"ALTER TABLE wh_outbound_orders DROP COLUMN IF EXISTS {col}"))
    for col in ("source_no", "source_id", "source_type"):
        op.execute(sa.text(f"ALTER TABLE wh_transfer_orders DROP COLUMN IF EXISTS {col}"))

    for name in ("ck_tr_display_external", "ck_tr_one_target", "ck_ss_place_by_kind"):
        op.execute(sa.text(f"ALTER TABLE {('transfer_records' if name.startswith('ck_tr') else 'supply_shipments')} "
                           f"DROP CONSTRAINT IF EXISTS {name}"))

    # 供货：恢复文本列，去掉新列
    op.execute(sa.text("ALTER TABLE supply_shipments ALTER COLUMN delivery_address DROP NOT NULL"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS to_customer_address_id"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS from_warehouse_id"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS parent_shipment_id"))

    # 移交：恢复 from_party/to_party
    op.execute(sa.text("ALTER TABLE transfer_records ADD COLUMN IF NOT EXISTS from_party VARCHAR(150)"))
    op.execute(sa.text("ALTER TABLE transfer_records ADD COLUMN IF NOT EXISTS to_party VARCHAR(150)"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP COLUMN IF EXISTS to_display"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP COLUMN IF EXISTS to_warehouse_id"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP COLUMN IF EXISTS to_customer_address_id"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP COLUMN IF EXISTS from_warehouse_id"))

    # 签收：恢复 from_party/to_party
    op.execute(sa.text("ALTER TABLE purchase_signoffs ADD COLUMN IF NOT EXISTS from_party VARCHAR(150)"))
    op.execute(sa.text("ALTER TABLE purchase_signoffs ADD COLUMN IF NOT EXISTS to_party VARCHAR(150)"))
    op.execute(sa.text("ALTER TABLE purchase_signoffs DROP COLUMN IF EXISTS warehouse_id"))

    # 到货：恢复自由文本
    op.execute(sa.text("ALTER TABLE purchase_arrivals ADD COLUMN IF NOT EXISTS warehouse VARCHAR(100)"))
    op.execute(sa.text("ALTER TABLE purchase_arrivals DROP COLUMN IF EXISTS warehouse_id"))

    op.execute(sa.text("ALTER TABLE purchase_orders DROP COLUMN IF EXISTS deliver_to_warehouse_id"))

    for idx in ("uq_warehouses_default_supplier", "uq_warehouses_default_customer",
                "uq_warehouses_default_owned"):
        op.execute(sa.text(f"DROP INDEX IF EXISTS {idx}"))
    for name in ("ck_warehouses_one_contract", "ck_warehouses_owner"):
        op.execute(sa.text(f"ALTER TABLE warehouses DROP CONSTRAINT IF EXISTS {name}"))
    for col in ("is_default", "purchase_contract_id", "supply_contract_id",
                "owner_name", "owner_supplier_id", "owner_customer_id", "owner_type"):
        op.execute(sa.text(f"ALTER TABLE warehouses DROP COLUMN IF EXISTS {col}"))

    op.execute(sa.text("DROP TABLE IF EXISTS party_addresses"))
