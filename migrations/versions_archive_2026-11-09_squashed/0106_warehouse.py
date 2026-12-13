"""0106 仓库管理板块：12 张表 + 审计触发器 + 编号模板 + 管理员权限回填（2026-11-05）

范围（与 `app/models/warehouse.py` 逐列对齐）
------------------------------------------
主数据：warehouses（仓库）/ warehouse_locations（库位，可选启用）
库存：  stock_balances（当前账，两条**部分唯一索引**：有无库位各一条）
        stock_moves（append-only 流水）
单据：  wh_inbound_orders/items、wh_outbound_orders/items、
        wh_transfer_orders/items、wh_stocktake_orders/items

三个必须解释的取舍
------------------
1. **部分唯一索引**：`(warehouse_id, material_id, location_id)` 三元唯一约束在
   `location_id IS NULL` 时挡不住重复行（PG 认为 NULL 互不相等）⇒ 必须拆成
   `uq_sb_wh_mat_loc`（有库位）+ `uq_sb_wh_mat_noloc`（无库位）两条。
2. **审计触发器**：`init_db` 侧由 `ensure_audit_triggers` 自动挂，迁移侧必须显式补，
   否则对象差分守卫（tests/api/test_alembic_migration.py）会红。
   ⚠️ `stock_moves` **刻意不挂**（`app/audit.py::EXCLUDED_TABLES` 同口径）：
   它是 append-only 证据表，再记一份 change_log 只会把业务变更淹没。
3. **编号模板**：`numbering_templates` 是按行读取的（前端「编号规则」页读 DB 行），
   不加行则新单据类型在该页**不可见**；`allocate_no` 虽能靠缺行回退默认格式工作，
   但那会让「配置页看不到、单号却在生成」形成双口径。
   ⚠️ 迁移只 INSERT 缺行，`ON CONFLICT DO NOTHING` ⇒ 不覆盖管理员已改的格式。

幂等：建表用 `IF NOT EXISTS` 语义的 alembic op（本仓约定迁移只跑一次，但重放安全），
模板行 `ON CONFLICT DO NOTHING`，权限回填用 `@>` 前置判断。
downgrade：删表 + 删模板行 + **不回滚权限**（与 0046/0062/0068 同纪律：权限只增不减）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7d2e9f4a163"  # 0106
down_revision: Union[str, None] = "e9b3c6a4d275"  # 0105 audit_archive_config seed row
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_AUDITED_TABLES = (
    "warehouses", "warehouse_locations", "stock_balances",
    "wh_inbound_orders", "wh_inbound_items",
    "wh_outbound_orders", "wh_outbound_items",
    "wh_transfer_orders", "wh_transfer_items",
    "wh_stocktake_orders", "wh_stocktake_items",
    # stock_moves 刻意不挂：append-only 证据表（见模块头 ②）
)

_TABLE_COMMENTS = {
    "warehouses": "删除语义=停用(is_active)。有库存/单据/库位/流水的仓库不物理删（业务层 400）。",
    "warehouse_locations": "删除语义=停用(is_active)。有库存(qty!=0)或流水不物理删。",
    "stock_balances": "当前账，随过账更新；不删（清零保留行）。唯一性=两条部分唯一索引（有无库位各一条）。",
    "stock_moves": "append-only 库存流水，不删不改；库存变动的唯一证据源。",
    "wh_inbound_orders": "删除语义=作废(voided_at，单向)。已过账作废须写反向流水冲销，禁删流水。",
    "wh_inbound_items": "随单头 DELETE CASCADE；单头已过账时不可删单头。",
    "wh_outbound_orders": "删除语义=作废(voided_at，单向)。已过账作废回补库存并写反向流水。",
    "wh_outbound_items": "随单头 DELETE CASCADE；单头已过账时不可删单头。",
    "wh_transfer_orders": "删除语义=作废(voided_at，单向)。draft 可直接作废；shipped 先回补源仓；received 不可作废。",
    "wh_transfer_items": "随单头 DELETE CASCADE；成本在发出时锁定。",
    "wh_stocktake_orders": "删除语义=作废(voided_at，单向)。已调账(posted)不可作废，须反向盘点。",
    "wh_stocktake_items": "随单头 DELETE CASCADE；book_* 为启动时冻结的账面快照。",
}

_NUMBERING_ROWS = (
    ("WI", "入库单号", "WI", "{PREFIX}-{SEQ:3}"),
    ("WO", "出库单号", "WO", "{PREFIX}-{SEQ:3}"),
    ("WT", "调拨单号", "WT", "{PREFIX}-{SEQ:3}"),
    ("WS", "盘点单号", "WS", "{PREFIX}-{SEQ:3}"),
    ("WAREHOUSE", "仓库编码", "WH", "{PREFIX}{SEQ:3}"),
)

# 2026-11-05 目录全量快照：22 码（0068 快照）+ 仓库 5 码 = 27 码。
# ⚠️ 内联快照是**有意**的（语义冻结，勿 import app.permissions）。
_FULL_CATALOG: tuple[str, ...] = (
    "module:contract",
    "module:library",
    "module:commissioning",
    "module:warehouse",
    "dashboard:view",
    "supply:read",
    "supply:write",
    "purchase:read",
    "purchase:write",
    "logistics:write",
    "match:write",
    "party:read",
    "party:write",
    "user:manage",
    "print_template_edit",
    "settings:manage",
    "mcp:plaintext",
    "library:read",
    "library:write",
    "commissioning:read",
    "commissioning:write",
    "commissioning:report",
    "commissioning:stage_manage",
    "warehouse:read",
    "warehouse:write",
    "warehouse:adjust",
    "warehouse:config",
)
_CODES_JSON = "[" + ", ".join(f'"{c}"' for c in _FULL_CATALOG) + "]"


def upgrade() -> None:
    # ---------------- 仓库 / 库位 ----------------
    op.create_table(
        "warehouses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("warehouse_type", sa.String(30), nullable=False, server_default=sa.text("'main'")),
        sa.Column("address", sa.String(255), nullable=True),
        sa.Column("manager_user_id", sa.Integer(), nullable=True),
        sa.Column("location_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["manager_user_id"], ["users.id"], name="fk_wh_manager", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_wh_created_by", ondelete="SET NULL"),
        sa.UniqueConstraint("code", name="uq_wh_code"),
    )
    op.create_index("ix_warehouses_name", "warehouses", ["name"])

    op.create_table(
        "warehouse_locations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("zone", sa.String(60), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], name="fk_whl_warehouse", ondelete="RESTRICT"),
        sa.UniqueConstraint("warehouse_id", "code", name="uq_whl_wh_code"),
    )
    op.create_index("ix_warehouse_locations_warehouse_id", "warehouse_locations", ["warehouse_id"])

    # ---------------- 库存 ----------------
    op.create_table(
        "stock_balances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
        sa.Column("amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("avg_cost", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], name="fk_sb_warehouse", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["warehouse_locations.id"], name="fk_sb_location", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], name="fk_sb_material", ondelete="RESTRICT"),
    )
    op.create_index(
        "uq_sb_wh_mat_loc", "stock_balances",
        ["warehouse_id", "material_id", "location_id"],
        unique=True, postgresql_where=sa.text("location_id IS NOT NULL"),
    )
    op.create_index(
        "uq_sb_wh_mat_noloc", "stock_balances",
        ["warehouse_id", "material_id"],
        unique=True, postgresql_where=sa.text("location_id IS NULL"),
    )
    op.create_index("ix_sb_warehouse_material", "stock_balances", ["warehouse_id", "material_id"])

    op.create_table(
        "stock_moves",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("biz_type", sa.String(30), nullable=False),
        sa.Column("qty_delta", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("amount_delta", sa.NUMERIC(18, 2), nullable=False),
        sa.Column("unit_cost", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("balance_qty", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("balance_amount", sa.NUMERIC(18, 2), nullable=False),
        sa.Column("doc_type", sa.String(20), nullable=True),
        sa.Column("doc_id", sa.Integer(), nullable=True),
        sa.Column("doc_no", sa.String(60), nullable=True),
        sa.Column("doc_item_id", sa.Integer(), nullable=True),
        sa.Column("source_type", sa.String(30), nullable=True),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("source_no", sa.String(60), nullable=True),
        sa.Column("operator_id", sa.Integer(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], name="fk_sm_warehouse", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["warehouse_locations.id"], name="fk_sm_location", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], name="fk_sm_material", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["operator_id"], ["users.id"], name="fk_sm_operator", ondelete="SET NULL"),
    )
    op.create_index("ix_sm_wh_mat_time", "stock_moves", ["warehouse_id", "material_id", "occurred_at"])
    op.create_index("ix_sm_doc", "stock_moves", ["doc_type", "doc_id"])
    op.create_index("ix_sm_source", "stock_moves", ["source_type", "source_id"])

    # ---------------- 入库单 ----------------
    op.create_table(
        "wh_inbound_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_no", sa.String(60), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("biz_type", sa.String(30), nullable=False, server_default=sa.text("'other_in'")),
        sa.Column("source_type", sa.String(30), nullable=True),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("source_no", sa.String(60), nullable=True),
        sa.Column("supplier_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'draft'")),
        sa.Column("total_qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
        sa.Column("total_amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("applicant_id", sa.Integer(), nullable=True),
        sa.Column("posted_by", sa.Integer(), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], name="fk_wio_warehouse", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], name="fk_wio_supplier", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["applicant_id"], ["users.id"], name="fk_wio_applicant", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["posted_by"], ["users.id"], name="fk_wio_posted_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_wio_created_by", ondelete="SET NULL"),
        sa.UniqueConstraint("order_no", name="uq_wio_order_no"),
    )
    op.create_index("ix_wh_inbound_orders_warehouse_id", "wh_inbound_orders", ["warehouse_id"])
    op.create_index("ix_wio_status_created", "wh_inbound_orders", ["status", "created_at"])

    op.create_table(
        "wh_inbound_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("row_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("qty", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("unit_price", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["order_id"], ["wh_inbound_orders.id"], name="fk_wii_order", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], name="fk_wii_material", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["warehouse_locations.id"], name="fk_wii_location", ondelete="RESTRICT"),
    )
    op.create_index("ix_wh_inbound_items_order_id", "wh_inbound_items", ["order_id"])

    # ---------------- 出库单 ----------------
    op.create_table(
        "wh_outbound_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_no", sa.String(60), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("biz_type", sa.String(30), nullable=False, server_default=sa.text("'other_out'")),
        sa.Column("recipient", sa.String(120), nullable=True),
        sa.Column("project_node_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'draft'")),
        sa.Column("total_qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
        sa.Column("total_amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("applicant_id", sa.Integer(), nullable=True),
        sa.Column("posted_by", sa.Integer(), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], name="fk_woo_warehouse", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_node_id"], ["project_nodes.id"], name="fk_woo_project_node", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["applicant_id"], ["users.id"], name="fk_woo_applicant", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["posted_by"], ["users.id"], name="fk_woo_posted_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_woo_created_by", ondelete="SET NULL"),
        sa.UniqueConstraint("order_no", name="uq_woo_order_no"),
    )
    op.create_index("ix_wh_outbound_orders_warehouse_id", "wh_outbound_orders", ["warehouse_id"])
    op.create_index("ix_woo_status_created", "wh_outbound_orders", ["status", "created_at"])

    op.create_table(
        "wh_outbound_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("row_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("qty", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("unit_cost", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["order_id"], ["wh_outbound_orders.id"], name="fk_woi_order", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], name="fk_woi_material", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["warehouse_locations.id"], name="fk_woi_location", ondelete="RESTRICT"),
    )
    op.create_index("ix_wh_outbound_items_order_id", "wh_outbound_items", ["order_id"])

    # ---------------- 调拨单 ----------------
    op.create_table(
        "wh_transfer_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_no", sa.String(60), nullable=False),
        sa.Column("from_warehouse_id", sa.Integer(), nullable=False),
        sa.Column("to_warehouse_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'draft'")),
        sa.Column("total_qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
        sa.Column("total_amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("shipped_by", sa.Integer(), nullable=True),
        sa.Column("shipped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_by", sa.Integer(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["from_warehouse_id"], ["warehouses.id"], name="fk_wto_from_wh", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["to_warehouse_id"], ["warehouses.id"], name="fk_wto_to_wh", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["shipped_by"], ["users.id"], name="fk_wto_shipped_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["received_by"], ["users.id"], name="fk_wto_received_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_wto_created_by", ondelete="SET NULL"),
        sa.UniqueConstraint("order_no", name="uq_wto_order_no"),
    )
    op.create_index("ix_wh_transfer_orders_from_warehouse_id", "wh_transfer_orders", ["from_warehouse_id"])
    op.create_index("ix_wh_transfer_orders_to_warehouse_id", "wh_transfer_orders", ["to_warehouse_id"])
    op.create_index("ix_wto_status_created", "wh_transfer_orders", ["status", "created_at"])

    op.create_table(
        "wh_transfer_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("row_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("from_location_id", sa.Integer(), nullable=True),
        sa.Column("to_location_id", sa.Integer(), nullable=True),
        sa.Column("qty", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("unit_cost", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["order_id"], ["wh_transfer_orders.id"], name="fk_wti_order", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], name="fk_wti_material", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["from_location_id"], ["warehouse_locations.id"], name="fk_wti_from_loc", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["to_location_id"], ["warehouse_locations.id"], name="fk_wti_to_loc", ondelete="RESTRICT"),
    )
    op.create_index("ix_wh_transfer_items_order_id", "wh_transfer_items", ["order_id"])

    # ---------------- 盘点单 ----------------
    op.create_table(
        "wh_stocktake_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_no", sa.String(60), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'draft'")),
        sa.Column("scope_type", sa.String(20), nullable=False, server_default=sa.text("'all'")),
        sa.Column("total_items", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("diff_items", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("counted_by", sa.Integer(), nullable=True),
        sa.Column("counted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recheck_by", sa.Integer(), nullable=True),
        sa.Column("recheck_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_by", sa.Integer(), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], name="fk_wso_warehouse", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["counted_by"], ["users.id"], name="fk_wso_counted_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["recheck_by"], ["users.id"], name="fk_wso_recheck_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["posted_by"], ["users.id"], name="fk_wso_posted_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_wso_created_by", ondelete="SET NULL"),
        sa.UniqueConstraint("order_no", name="uq_wso_order_no"),
    )
    op.create_index("ix_wh_stocktake_orders_warehouse_id", "wh_stocktake_orders", ["warehouse_id"])
    op.create_index("ix_wso_status_created", "wh_stocktake_orders", ["status", "created_at"])

    op.create_table(
        "wh_stocktake_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("location_id", sa.Integer(), nullable=True),
        sa.Column("book_qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
        sa.Column("book_amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("book_avg_cost", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("count_qty", sa.NUMERIC(18, 4), nullable=True),
        sa.Column("recheck_qty", sa.NUMERIC(18, 4), nullable=True),
        sa.Column("final_qty", sa.NUMERIC(18, 4), nullable=True),
        sa.Column("diff_qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
        sa.Column("diff_amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("diff_reason", sa.Text(), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["order_id"], ["wh_stocktake_orders.id"], name="fk_wsi_order", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], name="fk_wsi_material", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["location_id"], ["warehouse_locations.id"], name="fk_wsi_location", ondelete="RESTRICT"),
    )
    op.create_index("ix_wh_stocktake_items_order_id", "wh_stocktake_items", ["order_id"])

    # ---------------- 表注释（与 app/delete_guards.TABLE_COMMENTS 同文本） ----------------
    for tbl, cmt in _TABLE_COMMENTS.items():
        op.execute(f"COMMENT ON TABLE {tbl} IS '{cmt.replace(chr(39), chr(39) * 2)}'")

    # ---------------- 审计触发器（stock_moves 除外） ----------------
    for tbl in _AUDITED_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_audit_change ON {tbl}")
        op.execute(
            f"CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON {tbl} "
            f"FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        )

    # ---------------- 编号模板（只补缺行，不覆盖已改格式） ----------------
    for key, label, prefix, fmt in _NUMBERING_ROWS:
        op.execute(
            sa.text(
                "INSERT INTO numbering_templates (template_key, label, prefix, format, is_default) "
                "VALUES (:k, :l, :p, :f, true) ON CONFLICT (template_key) DO NOTHING"
            ).bindparams(k=key, l=label, p=prefix, f=fmt)
        )

    # ---------------- 管理员权限回填（幂等，非破坏） ----------------
    bind = op.get_bind()
    bind.execute(sa.text(
        f"""
        UPDATE users
           SET permissions = COALESCE((
                 SELECT jsonb_agg(DISTINCT elem ORDER BY elem)
                   FROM (
                         SELECT jsonb_array_elements_text(
                                    COALESCE(users.permissions, '[]'::jsonb)) AS elem
                         UNION
                         SELECT jsonb_array_elements_text('{_CODES_JSON}'::jsonb)
                        ) AS merged
               ), '[]'::jsonb)
         WHERE username = 'admin'
           AND NOT (COALESCE(permissions, '[]'::jsonb) @> '{_CODES_JSON}'::jsonb)
        """
    ))
    missing = bind.execute(sa.text(
        f"""
        SELECT COUNT(*) FROM users
         WHERE username = 'admin'
           AND NOT (COALESCE(permissions, '[]'::jsonb) @> '{_CODES_JSON}'::jsonb)
        """
    )).scalar_one()
    if missing:
        raise RuntimeError("[0106] 自检失败：内置管理员仍未包含目录全量快照中的某些码 —— 迁移已整体回滚。")


def downgrade() -> None:
    """删表 + 删模板行；**权限不回滚**（与 0046/0062/0068 同纪律）。"""
    # ⚠️ **不要 reversed**：下面的顺序本身就是「子先于父」，reversed 会先 DROP warehouses
    #    而被 8 条 FK 拦住（test_derole_migration 的 downgrade 用例实测会炸）。
    for tbl in (
        "wh_stocktake_items", "wh_stocktake_orders",
        "wh_transfer_items", "wh_transfer_orders",
        "wh_outbound_items", "wh_outbound_orders",
        "wh_inbound_items", "wh_inbound_orders",
        "stock_moves", "stock_balances", "warehouse_locations", "warehouses",
    ):
        op.drop_table(tbl)
    for key, _l, _p, _f in _NUMBERING_ROWS:
        op.execute(sa.text("DELETE FROM numbering_templates WHERE template_key = :k").bindparams(k=key))
