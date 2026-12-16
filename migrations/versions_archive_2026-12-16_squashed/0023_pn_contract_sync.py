"""项目树合同一致性回填（`R-0337`）。

规则变更：合同只由**树根**承载，根以下节点必须与根同合同。
应用层已保证增量一致（create_node 拒绝不一致 / update_node 拒绝子节点改合同 /
根改合同级联整棵子树）；本迁移只处理历史数据，且**幂等**——只改不一致的行。

⚠️ 不用触发器：项目现有迁移没有业务触发器先例，且「应用层 + 一条回填」足以覆盖；
   未来若出现绕过 ORM 的裸写，再由门禁/测试兜（当前无此路径）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0023_pn_contract_sync"
down_revision: Union[str, None] = "0022_audit_overlap_reviews"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        WITH RECURSIVE tree AS (
            SELECT id, id AS root_id FROM project_nodes WHERE parent_id IS NULL
            UNION ALL
            SELECT n.id, t.root_id FROM project_nodes n JOIN tree t ON n.parent_id = t.id
        )
        UPDATE project_nodes p
        SET contract_id = r.contract_id
        FROM tree t
        JOIN project_nodes r ON r.id = t.root_id
        WHERE p.id = t.id AND p.contract_id <> r.contract_id
    """))


def downgrade() -> None:
    # 数据回填不可逆（原值未留档）；降级只回退 schema 变更，本迁移没有 schema 变更。
    pass
