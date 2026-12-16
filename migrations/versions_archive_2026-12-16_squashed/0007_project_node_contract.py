# -*- coding: utf-8 -*-
"""项目节点关联供货合同（R-0291 P3-B）。

业务前提（用户 2026-12-02 定调）：**一定是有合同才会有项目**；一个项目可能对应
多个客户（联合体），但**只对应一份合同**。

用途：`project_out`（项目领用）出库时由项目节点带出合同 → 合同带出客户 → 资产记
合同/客户快照。没有合同就归集不了成本与客户，因此 `contract_id` 在 DB 层就 **NOT NULL**。

⚠️ 与「可空 + 应用层必填」的取舍：用户已明确接受丢弃调试演示数据，
   而当时 `project_nodes` 为 0 行，故直接 NOT NULL，不留空值后门。
   若某个环境已有无合同节点，本迁移会 **显式失败** 并提示人工处理，而不是静默删除数据。

Revision ID: 0007_project_node_contract
Revises: 0006_inventory_assets
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_project_node_contract"
down_revision: Union[str, None] = "0006_inventory_assets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE project_nodes ADD COLUMN IF NOT EXISTS contract_id INTEGER"))

    # 有存量行但无法确定合同时，明确失败（不猜、不删）
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM project_nodes WHERE contract_id IS NULL) THEN
                RAISE EXCEPTION
                    '存在未关联供货合同的项目节点（% 行），请先人工补齐 contract_id 后重跑迁移',
                    (SELECT count(*) FROM project_nodes WHERE contract_id IS NULL);
            END IF;
        END $$;
    """))

    op.execute(sa.text("ALTER TABLE project_nodes ALTER COLUMN contract_id SET NOT NULL"))
    op.execute(sa.text("""
        ALTER TABLE project_nodes
        DROP CONSTRAINT IF EXISTS fk_pn_contract
    """))
    op.execute(sa.text("""
        ALTER TABLE project_nodes
        ADD CONSTRAINT fk_pn_contract FOREIGN KEY (contract_id)
        REFERENCES supply_contracts (id) ON DELETE RESTRICT
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_pn_contract ON project_nodes (contract_id)"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE project_nodes DROP CONSTRAINT IF EXISTS fk_pn_contract"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_pn_contract"))
    op.execute(sa.text("ALTER TABLE project_nodes DROP COLUMN IF EXISTS contract_id"))
