"""0025 编号/编码模板配置表（2026-09-02 批 1）

编号/编码自定义（纯方案 b：扫描取号）的配置底座，与 app/numbering.py::TEMPLATE_DEFS
及 models.NumberingTemplate / NumberingTemplateAudit 严格一致：

- numbering_templates：12 类编号/编码格式配置（9 单据号 + 客户/供应商/物资编码），
  每类一行；出厂预置默认行 = **现状格式**（SC-001 / C001…），升级零感知。
  - prefix = {PREFIX} 槽取值（系统内置键位，不可随格式编辑）；label 中文名；
  - is_default：出厂后未被改动过（首登横幅「仍为默认」判定依据）；
  - updated_by 纯整数溯源、**不建 FK**——本表保留在 seed --reset 清空清单之外
    （与 categories/print_templates 同为用户配置），建 FK→users 会被 TRUNCATE
    users CASCADE 连带清空，违背保留语义。
- numbering_template_audit：格式变更审计（append-only），actor_id FK→users。
- shipment_no_seq.prefix 由 VARCHAR(20) 加宽至 VARCHAR(200)：批 1 起该列承载
  「scope 锁键」= 模板渲染静态段（可能含合同号/日期段），最坏长度超过 20。
"""
from alembic import op
import sqlalchemy as sa

revision = "c9d0e1f2a3b4"
down_revision = "b8a9c0d1e2f3"  # 0024 分类树形化
branch_labels = None
depends_on = None

# 12 类默认模板行 = app/numbering.py::TEMPLATE_DEFS 的出厂快照（key, label, prefix, format）
_DEFAULT_ROWS = [
    # 单据号（默认 = 现状 allocate_no 输出 f"{prefix}-{n:03d}"）
    ("SC", "供货合同号", "SC", "{PREFIX}-{SEQ:3}"),
    ("PC", "采购合同号", "PC", "{PREFIX}-{SEQ:3}"),
    ("SO", "供货下单号", "SO", "{PREFIX}-{SEQ:3}"),
    ("SA", "供货到货号", "SA", "{PREFIX}-{SEQ:3}"),
    ("TR", "移交单号", "TR", "{PREFIX}-{SEQ:3}"),
    ("PO", "采购下单单号", "PO", "{PREFIX}-{SEQ:3}"),
    ("AR", "采购到货单号", "AR", "{PREFIX}-{SEQ:3}"),
    ("RC", "收款单号", "RC", "{PREFIX}-{SEQ:3}"),
    ("PY", "付款单号", "PY", "{PREFIX}-{SEQ:3}"),
    # 编码（批 2 接入后端生成；此处先建行）
    ("CUSTOMER", "客户编码", "C", "{PREFIX}{SEQ:3}"),
    ("SUPPLIER", "供应商编码", "S", "{PREFIX}{SEQ:3}"),
    ("MATERIAL", "物资编码", "M", "{PREFIX}{SEQ:3}"),
]


def upgrade() -> None:
    # 1) 配置表 + 默认 12 行
    nt = op.create_table(
        "numbering_templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("template_key", sa.String(20), nullable=False),
        sa.Column("label", sa.String(50), nullable=False),
        sa.Column("prefix", sa.String(20), nullable=False),
        sa.Column("format", sa.String(120), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("template_key", name="uq_nt_template_key"),
        sa.CheckConstraint("format <> ''", name="ck_nt_format_nonempty"),
    )
    op.bulk_insert(nt, [
        {"template_key": k, "label": lb, "prefix": p, "format": f}
        for k, lb, p, f in _DEFAULT_ROWS
    ])

    # 2) 格式变更审计表（append-only）
    op.create_table(
        "numbering_template_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("template_key", sa.String(20), nullable=False),
        sa.Column("old_format", sa.String(120), nullable=False),
        sa.Column("new_format", sa.String(120), nullable=False),
        sa.Column(
            "actor_id", sa.Integer(),
            sa.ForeignKey("users.id", name="fk_numbering_template_audit_actor_users"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    # 审计查询中心按 (模板类, id desc) 过滤的主模式索引
    op.create_index("ix_nta_template_id", "numbering_template_audit", ["template_key", "id"])

    # 3) scope 锁键加宽
    op.alter_column("shipment_no_seq", "prefix", type_=sa.String(200), existing_nullable=False)


def downgrade() -> None:
    op.drop_index("ix_nta_template_id", table_name="numbering_template_audit")
    op.drop_table("numbering_template_audit")
    op.drop_table("numbering_templates")
    # 尽力回退锁键宽度（若升级期间产生超长 scope 键会失败，属预期——downgrade 非数据恢复路径）
    op.alter_column("shipment_no_seq", "prefix", type_=sa.String(20), existing_nullable=False)
