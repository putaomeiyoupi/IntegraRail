"""实物码 × 调试：件级装配与调试历史归集（方案 v1.6.1 §3.4）

三张 DDL 变更 + 两张表：
1. `commissioning_template_materials` —— 模板 ↔ 物料（M:N、可空，仅作候选初筛）；
2. `commissioning_device_assets`     —— 装配段（设备位置 × 实物 × 在装区间）；
3. `devices.asset_external`          —— 非自采（无我方码）标记；
4. `commissioning_records.device_asset_id` —— 记录归属到「哪一件实物在装的那一段」。

设计要点（改之前先读方案对应段落）：
- **不建 `devices.asset_id` 单列**（v1.1 的写法）：单列只能记住最后一次，换装后旧实物的
  记录会被错误归到新实物名下；装配段表才留得住「装过几件、每件为什么换」（§2.3 / §3.3）。
- **不加 `records.asset_id` / `material_id` / `vendor_serial`**：都是段的派生值，抄进来 = 快照双轨（§2.3）。
- **两条部分唯一索引**（`WHERE removed_at IS NULL`）：一个位置同时只装一件、一件实物同时只在一个位置；
  **跨时间允许**先后装配（返修再调 / 换装），历史全留（§3.2）。
- **不扩 `ck_csa_action`**（§5.6）：装配段的 `installed_by/at`、`removed_by/at`、`remove_reason`
  已是一等留痕，再往审计表写一条属「同类信息两个出口」；行级流水由通用 `change_log` 触发器记录。
- **无数据回填**（第 13 步）：哪台设备对应哪件实物属事实，系统不能猜。

⚠️ 两张新表必须挂 `trg_audit_change`：漏了**不报错、不告警**，只有
   `tests/api/test_alembic_migration.py::test_all_business_tables_have_audit_trigger` 判红
   （`app/audit.py:96-104`：启动期自动补齐已删除，触发器完全由迁移链负责）。

⚠️ 回滚必须**拒绝**而不是静默丢数据（`docs/contracts/schema-sync.md:136` 的 0065 惯例）：
   段表有任何行、或 `records.device_asset_id` 非空时，`downgrade` 直接 raise。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0036_asset_commissioning_binding"
down_revision: Union[str, None] = "0035_drop_po_component_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_fk(table: str, name: str, column: str, target: str, ondelete: str) -> None:
    """幂等加外键（`ALTER TABLE ADD CONSTRAINT` 不支持 IF NOT EXISTS，故查 pg_constraint）。"""
    op.execute(sa.text(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
                ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column})
                    REFERENCES {target} (id) ON DELETE {ondelete};
            END IF;
        END $$;
    """))


def upgrade() -> None:
    # ---- 1~4：模板 ↔ 物料 ------------------------------------------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS commissioning_template_materials (
            id          SERIAL       NOT NULL,
            template_id INTEGER      NOT NULL,
            material_id INTEGER      NOT NULL,
            created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT commissioning_template_materials_pkey PRIMARY KEY (id)
        )
    """))
    _add_fk("commissioning_template_materials", "fk_ctm_template",
            "template_id", "commissioning_templates", "CASCADE")
    _add_fk("commissioning_template_materials", "fk_ctm_material",
            "material_id", "materials", "RESTRICT")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ctm_material "
        "ON commissioning_template_materials (material_id)"
    ))
    # 唯一约束（模型侧是 UniqueConstraint，迁移侧也必须是 CONSTRAINT；写成 unique index
    # 会与 `alembic check` 的对象差分对不上，且与下面的 ADD CONSTRAINT 撞同名索引）
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_ctm_pair') THEN
                ALTER TABLE commissioning_template_materials
                    ADD CONSTRAINT uq_ctm_pair UNIQUE (template_id, material_id);
            END IF;
        END $$;
    """))

    # ---- 5~9：装配段 -----------------------------------------------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS commissioning_device_assets (
            id            SERIAL       NOT NULL,
            device_id     INTEGER      NOT NULL,
            asset_id      INTEGER      NOT NULL,
            seq           INTEGER      NOT NULL,
            installed_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            installed_by  INTEGER      NOT NULL,
            removed_at    TIMESTAMPTZ,
            removed_by    INTEGER,
            remove_reason TEXT,
            note          TEXT,
            created_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT commissioning_device_assets_pkey PRIMARY KEY (id)
        )
    """))
    _add_fk("commissioning_device_assets", "fk_cda_device",
            "device_id", "devices", "CASCADE")
    _add_fk("commissioning_device_assets", "fk_cda_asset",
            "asset_id", "inventory_assets", "RESTRICT")
    _add_fk("commissioning_device_assets", "fk_cda_installed_by",
            "installed_by", "users", "RESTRICT")
    _add_fk("commissioning_device_assets", "fk_cda_removed_by",
            "removed_by", "users", "RESTRICT")
    # 同一设备内序号不重复
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_cda_seq') THEN
                ALTER TABLE commissioning_device_assets
                    ADD CONSTRAINT uq_cda_seq UNIQUE (device_id, seq);
            END IF;
        END $$;
    """))
    # 一个位置同时只装一件 / 一件实物同时只在一个位置（只在「同时」维度上唯一）
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_cda_device_open "
        "ON commissioning_device_assets (device_id) WHERE removed_at IS NULL"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_cda_asset_open "
        "ON commissioning_device_assets (asset_id) WHERE removed_at IS NULL"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_cda_device "
        "ON commissioning_device_assets (device_id, seq)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_cda_asset "
        "ON commissioning_device_assets (asset_id, installed_at)"
    ))

    # ---- 10：devices.asset_external -------------------------------------
    op.execute(sa.text(
        "ALTER TABLE devices ADD COLUMN IF NOT EXISTS asset_external "
        "BOOLEAN NOT NULL DEFAULT false"
    ))

    # ---- 11：records.device_asset_id ------------------------------------
    op.execute(sa.text(
        "ALTER TABLE commissioning_records "
        "ADD COLUMN IF NOT EXISTS device_asset_id INTEGER"
    ))
    # SET NULL 而不是 RESTRICT：设备物理删除时 `devices → records` 与 `devices → 段`
    # 两条 CASCADE 的先后不可控；而记录本身也随之被删，置空无害（§3.2）。
    _add_fk("commissioning_records", "fk_cr_device_asset",
            "device_asset_id", "commissioning_device_assets", "SET NULL")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_cr_device_asset "
        "ON commissioning_records (device_asset_id)"
    ))

    # ---- 12：两张新表的审计触发器（漏了是静默无审计）--------------------
    for t in ("commissioning_template_materials", "commissioning_device_assets"):
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_audit_change ON {t}"))
        op.execute(sa.text(
            f"CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        ))

    # 13：**无数据回填** —— 哪台设备对应哪件实物属事实，系统不能猜。


def downgrade() -> None:
    """拒绝静默丢装配历史：有数据就 raise，由人先清理/导出再降级。"""
    conn = op.get_bind()
    seg_rows = conn.execute(
        sa.text("SELECT count(*) FROM commissioning_device_assets")
    ).scalar() or 0
    if seg_rows:
        raise RuntimeError(
            f"commissioning_device_assets 还有 {seg_rows} 行装配段（真实业务历史），"
            "拒绝降级。请先导出/确认数据，再手工清空该表后重试。"
        )
    bound = conn.execute(
        sa.text("SELECT count(*) FROM commissioning_records WHERE device_asset_id IS NOT NULL")
    ).scalar() or 0
    if bound:
        raise RuntimeError(
            f"commissioning_records 还有 {bound} 行记录归属到装配段，拒绝降级。"
            "请先导出/确认数据后重试。"
        )

    conn.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON commissioning_device_assets"))
    conn.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON commissioning_template_materials"))
    conn.execute(sa.text("DROP INDEX IF EXISTS ix_cr_device_asset"))
    op.execute(sa.text(
        "ALTER TABLE commissioning_records DROP CONSTRAINT IF EXISTS fk_cr_device_asset"
    ))
    op.execute(sa.text(
        "ALTER TABLE commissioning_records DROP COLUMN IF EXISTS device_asset_id"
    ))
    op.execute(sa.text("ALTER TABLE devices DROP COLUMN IF EXISTS asset_external"))
    op.execute(sa.text("DROP TABLE IF EXISTS commissioning_device_assets"))
    op.execute(sa.text("DROP TABLE IF EXISTS commissioning_template_materials"))
