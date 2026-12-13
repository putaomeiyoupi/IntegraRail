"""0032 标签树级互斥属性 exclusive（2026-09-05）

背景
----
标签体系语义收敛（用户 2026-09-05 多轮确认）：
- 系统可有多棵标签树（每个 parent_id IS NULL 的顶级节点 = 一棵树的根），
  典型用例：项目树（叶子=各项目）、资料类别树。
- 每棵树由根节点的 exclusive 字段声明是否**互斥（单选）**：
  exclusive=true  → 该树内一个文件至多贴 1 个标签（后贴替换旧贴）；
  exclusive=false → 该树内可跨分支并存（同一条祖先链仍只保留最深，由 API 校验）。
- 一个文件可挂多个标签（跨树/跨分支组合）；可贴中间层（检索父含子孙，继承语义）。

仅加一列，无数据搬移；只读端（GET /library-tags 树视图）会返回 exclusive。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, None] = "e5f6a7b8c9d0"  # 0031 资料库标签体系
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 树级互斥标记：仅根标签（parent_id IS NULL）有业务意义；默认 false（非互斥）。
    op.add_column(
        "library_tags",
        sa.Column("exclusive", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("library_tags", "exclusive")
