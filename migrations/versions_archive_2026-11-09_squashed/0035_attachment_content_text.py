"""0035 附件内容文本列（D-18 全文检索，2026-09-06）

背景
----
q 搜索原只匹配 title / original_name（元数据）。用户反馈「全文搜索」应能搜到
**文件内容** —— 本迁移为 ``attachments`` 增加 ``content_text``（可空 TEXT），
存可抽取类型附件的正文快照，q 的 ILIKE 匹配扩展到该列。

抽取范围（app/text_extract.py，失败/超限/不可抽取类型均为 NULL，绝不阻断上传）：
- .txt / .md / .csv（解码）；.pdf（pypdf，可选依赖）；.docx/.pptx（stdlib zipfile
  抓 OOXML 文本节点）；.xlsx（openpyxl）。.xls/图片/压缩包不抽取。

约定：
- 可空不回填（历史行 NULL 零回归）；存量回填走
  ``scripts/backfill_attachment_content_text.py``（幂等，只补 NULL）；
- content_text 仅上传时抽取一次（PATCH 标题/描述不触碰）；文件内容不可变
  （附件不支持改内容），无失效风险；
- 暂不做 GIN/trgm 索引：资料库规模小（百行级）顺序 ILIKE 足够，将来量大再加
  pg_trgm 扩展与表达式索引。

init_db 裸 DDL 路径同步补列（app/database.py「通用列补充」块）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d6b4f8a2c9e1"
down_revision: Union[str, None] = "c7d2e9f4a6b8"  # 0034 attachment library meta
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("attachments", sa.Column("content_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("attachments", "content_text")
