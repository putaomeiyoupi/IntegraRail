"""0034 附件资料库元数据列（D-18，2026-09-06）

背景
----
资料库设计文档 v1.0（docs/system_design_library.md）规划的元数据缺口补齐：
- ``attachments.created_by``：上传人（users.id）。列形态与流水表同款 ——
  ``Integer`` **不加 FK**、可空、``index=True``（与 0015 supply_items/purchase_items
  等既有 created_by 完全一致；加 FK 会与 init_db 裸 DDL 路径不一致导致 alembic 漂移）。
- ``attachments.title``：资料标题（可空，VARCHAR(200)）——用户可重命名，不依赖原始文件名。
- ``attachments.description``：描述（可空，TEXT）。

约定：
- **可空不回填**：历史行（含业务桶附件）三列全 NULL，零回归；
- title/description 仅资料库桶（owner_type ∈ {library, project}）有业务语义，
  API 层只对资料库桶写入（业务桶上传/改标路径不触碰）；
- 搜索（GET /attachments?q=、GET /attachments/archive?q=）匹配
  ``title ILIKE %q% OR original_name ILIKE %q%``（全文搜索端点，设计文档 §3.2.1）。

init_db 裸 DDL 路径同步补列（app/database.py「通用列补充」与「流水表操作人列」两块），
保证 create_all/历史自愈库与 Alembic 三方收敛到同一 schema。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c7d2e9f4a6b8"
down_revision: Union[str, None] = "9f3e7c1a5b8d"  # 0033 library tag permissions
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 上传人：与流水表 created_by 同款（Integer 无 FK、可空、索引）
    op.add_column("attachments", sa.Column("created_by", sa.Integer(), nullable=True))
    op.create_index("ix_attachments_created_by", "attachments", ["created_by"])
    # 资料标题 / 描述：可空，历史行 NULL 零回归
    op.add_column("attachments", sa.Column("title", sa.String(length=200), nullable=True))
    op.add_column("attachments", sa.Column("description", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("attachments", "description")
    op.drop_column("attachments", "title")
    op.drop_index("ix_attachments_created_by", table_name="attachments")
    op.drop_column("attachments", "created_by")
