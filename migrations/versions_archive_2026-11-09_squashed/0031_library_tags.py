"""0031 资料库标签体系：标签树 + 文件-标签多对多（2026-09-05）

背景
----
资料库三原则（用户 2026-09-05 拍板）：
1. 文件查找与权限管理都基于「标签」；
2. 标签按树形构架组织管理；
3. 每个文件可有多个标签。

两张新表：
- library_tags：标签树（全局共享，不按项目隔离）。单亲树，parent_id 自引用
  （NULL=顶级），ON DELETE RESTRICT：有子节点禁止删除，与 API 层守卫互为兜底。
  唯一约束 (parent_id, name)：同一父级下不重名，跨父可同名（与 categories 同款）。
  level 由父级推导（1 起），仅作查询/展示，不落库冗余维护（由 API 层计算）。
- attachment_tags：文件-标签多对多。attachment_id ON DELETE CASCADE（附件删除
  自动清关联）；tag_id ON DELETE RESTRICT（有文件挂载的标签不可删，防悬空引用）。
  联合主键 (attachment_id, tag_id) 天然去重。

标签全局共享（用户拍板）：跨项目文件可按同一标签检索；与物资分类（合同级隔离）
刻意不同——分类是合同维度的录入候选，标签是资料库维度的检索/权限维度。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, None] = "d4e5f6a7b8c9"  # 0030 供应商付款对应请款
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1) 标签树表
    op.create_table(
        "library_tags",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey(
            "library_tags.id", name="fk_library_tags_parent_id",
            ondelete="RESTRICT"), nullable=True, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("parent_id", "name", name="uq_library_tags_parent_name"),
    )
    # 模型声明 index=True 的列（alembic 自动模式比较依赖迁移显式建索引）
    op.create_index("ix_library_tags_name", "library_tags", ["name"])

    # 2) 文件-标签多对多
    op.create_table(
        "attachment_tags",
        sa.Column("attachment_id", sa.Integer(), sa.ForeignKey(
            "attachments.id", name="fk_attachment_tags_attachment_id",
            ondelete="CASCADE"), primary_key=True),
        sa.Column("tag_id", sa.Integer(), sa.ForeignKey(
            "library_tags.id", name="fk_attachment_tags_tag_id",
            ondelete="RESTRICT"), primary_key=True),
    )

    # 3) 复合索引：按标签反查文件列表 + 标签下文件计数常用
    op.create_index("ix_attachment_tags_tag_id", "attachment_tags", ["tag_id"])


def downgrade() -> None:
    op.drop_index("ix_attachment_tags_tag_id", table_name="attachment_tags")
    op.drop_index("ix_library_tags_name", table_name="library_tags")
    op.drop_table("attachment_tags")
    op.drop_table("library_tags")