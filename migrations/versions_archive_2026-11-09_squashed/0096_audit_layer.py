"""0096 审计层：audit_tx + change_log + 通用行级触发器（P4a / R-0230）

设计见 `app/audit.py` 模块注释与方案 §6 P4a。要点：

- **零业务改动**：业务代码不写审计。上下文由会话依赖放进事务级 GUC
  （`app.actor_id` / `app.action` / `app.request_id`），触发器读 GUC 后写两行；
- `change_log` 存 before/after **整行 JSONB** —— 它回答「改前是什么」，
  这是金额/数量的差额事件做不到的（差额只说明变了多少）；
- **整表排除**敏感与运行态表（理由见 `app.audit.EXCLUDED_TABLES`）。

幂等：建表 `IF NOT EXISTS`；触发器 `DROP IF EXISTS` + `CREATE`。
函数体与排除清单**直接复用 `app.audit`**，避免迁移与运行期两处 SQL 漂移。
"""
from typing import Sequence, Union

from alembic import op

from app.audit import EXCLUDED_TABLES, _FN_SQL

revision: str = "b3f7d1c8e264"  # 0096
down_revision: Union[str, None] = "c5b8e2f4a917"  # 0095 number_allocations
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _attach_sql() -> str:
    excluded = ", ".join("'" + t.replace("'", "''") + "'" for t in sorted(EXCLUDED_TABLES))
    return f"""
    DO $$
    DECLARE r record;
    BEGIN
        FOR r IN
            SELECT tablename FROM pg_tables
             WHERE schemaname = 'public' AND tablename NOT IN ({excluded})
        LOOP
            EXECUTE format('DROP TRIGGER IF EXISTS trg_audit_change ON %I', r.tablename);
            EXECUTE format(
                'CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON %I '
                'FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()', r.tablename);
        END LOOP;
    END $$;
    """


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_tx (
            txid       BIGINT PRIMARY KEY,
            actor_id   INTEGER,
            action     VARCHAR(120),
            request_id VARCHAR(64),
            started_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_audit_tx_actor_id ON audit_tx (actor_id)")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS change_log (
            id         BIGSERIAL PRIMARY KEY,
            txid       BIGINT NOT NULL,
            table_name VARCHAR(64) NOT NULL,
            row_key    VARCHAR(64),
            op         VARCHAR(8) NOT NULL,
            before     JSONB,
            after      JSONB,
            at         TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_change_log_txid ON change_log (txid)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_change_log_at ON change_log (at)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_change_log_table_row ON change_log (table_name, row_key)"
    )

    op.execute(_FN_SQL)
    op.execute(_attach_sql())


def downgrade() -> None:
    # 先摘触发器，再删函数与表：顺序反了会因为函数依赖报错
    op.execute(
        """
        DO $$
        DECLARE r record;
        BEGIN
            FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public'
            LOOP
                EXECUTE format('DROP TRIGGER IF EXISTS trg_audit_change ON %I', r.tablename);
            END LOOP;
        END $$;
        """
    )
    op.execute("DROP FUNCTION IF EXISTS ssr_audit_change()")
    op.execute("DROP TABLE IF EXISTS change_log")
    op.execute("DROP TABLE IF EXISTS audit_tx")
