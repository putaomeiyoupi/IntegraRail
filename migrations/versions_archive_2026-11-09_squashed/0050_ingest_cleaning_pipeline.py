"""0050 上传后自动清洗管线：pgvector 扩展 + 清洗状态列 + 队列表 + 清洗块表

背景
----
`docs/INGEST_CLEANING_PLAN.md`（09-07 拍板 9 项决策）落地第一步：为「上传落盘」与
「MCP 对外读取」之间插入异步清洗管线准备 schema。管线本身（worker / extract / clean /
chunk / embed）**不在本迁移范围**，后续步骤实现。

本迁移做什么
------------
1. ``CREATE EXTENSION IF NOT EXISTS vector`` —— pgvector（PostgreSQL 端）。
2. ``attachments`` 增 ``clean_status`` / ``clean_error`` 两列 + 状态索引
   （UI / MCP 只读展示；真源是 ``ingest_jobs.status``）。
3. 新建 ``ingest_jobs``：独立 worker 用 ``FOR UPDATE SKIP LOCKED`` 抢占的队列表。
4. 新建 ``attachment_clean_chunks``：清洗后文本块 + 向量列。
5. HNSW 余弦索引 ``ix_clean_chunks_embedding``（边写边查首选；ivfflat 需先有数据）。

环境前置（2026-09-13 已具备）
---------------------------
- 本机 PG 18.4 已安装 pgvector 扩展 **0.8.6**（``ssr`` 建 vector 列 / HNSW 索引实测通过）。
- Python 包 ``pgvector`` **0.5.0** 已入项目 venv 并写入 ``requirements.txt``。
- ⚠️ ``CREATE EXTENSION`` 本身需超级用户；本机已由 ``postgres`` 执行完毕，本迁移内该语句
  为幂等 no-op（``IF NOT EXISTS``）。生产新库需保证角色有建扩展权限，否则此步报权限错误。

幂等性
------
- 扩展：``IF NOT EXISTS``。
- 加列：``op.add_column`` 对已存在列会报错，故用 ``IF NOT EXISTS`` 裸 DDL（PG 原生支持）。
- 建表/索引：``create_table`` / ``create_index`` 一次成功；重复执行整体报「已存在」——
  本迁移设计为**只跑一次**（alembic 正常语义），幂等性靠 alembic 版本表保证，
  不依赖可重入（与 0048/0049 一致）。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应 init_db 侧同步补：
① ``CREATE EXTENSION IF NOT EXISTS vector``（**必须在 create_all 之前**，仿 pg_trgm 位置）；
② ``attachments`` 补 clean_status / clean_error 列 + 索引；
③ ``ingest_jobs`` / ``attachment_clean_chunks`` 由 ``create_all`` 建（模型已落地）。
一致性由 ``tests/api/test_alembic_migration.py``（12 类对象差分）钉住。

⚠️ 索引命名与模型 `index=True` 的对应关系
-----------------------------------------
SQLAlchemy 对 `index=True` 的**自动命名规则 = `ix_{表名}_{列名}`**（不是 `ix_{短名}_{列名}`）：
- ``Attachment.clean_status`` (index=True) → ``ix_attachments_clean_status``
- ``IngestJob.attachment_id`` (index=True) → ``ix_ingest_jobs_attachment_id``
- ``AttachmentCleanChunk.attachment_id`` (index=True) → **``ix_attachment_clean_chunks_attachment_id``**
  （表名长，**勿简写成** `ix_clean_chunks_attachment_id` —— 首次落地实测：短名会让
   ``alembic check`` 报「removed index ix_clean_chunks_attachment_id / added index
   ix_attachment_clean_chunks_attachment_id」，双真源分叉。）
若名称不一致，``alembic check`` 会报告索引差异（D1 对账同类坑，见 0044）。

⚠️ HNSW 向量索引为何在模型里显式声明
------------------------------------
``ix_clean_chunks_embedding`` 是 **HNSW + vector_cosine_ops** 表达式索引，SQLAlchemy 的
``index=True`` **无法表达**（默认 btree）。两条路径都必须显式建：
- 迁移侧：本文件 ``op.execute("CREATE INDEX ... USING hnsw ...")``。
- 模型侧：``AttachmentCleanChunk.__table_args__`` 里显式 ``Index(..., postgresql_using="hnsw",
  postgresql_ops={"embedding": "vector_cosine_ops"})``。
**缺模型侧声明**的后果（首次落地实测）：``alembic check`` 报该索引「应被删除」——
因为 autogenerate 只比对元数据与库，元数据不知道的索引一律视为多余。
"""
from typing import Union

from alembic import op
import sqlalchemy as sa

try:
    from pgvector.sqlalchemy import Vector
except ImportError as e:  # pragma: no cover
    raise RuntimeError(
        "缺少 pgvector python 包（提供 Vector 类型）—— 请先 pip install pgvector，"
        "它已在 requirements.txt 声明。"
    ) from e

revision: str = "af317704502b"
down_revision: Union[str, None] = "c2d3e4f5a6b7"  # 0049 按明细分类文字回填分类主数据树
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

# 与 embedding 模型稠密维度对齐：bge-m3=1024。
# ⚠️ 真源 = app/models/library.py::EMBED_DIM；改值需同时改两处 + 重建 HNSW 索引。
# 此处**刻意冻结内联**（迁移须冻结当时语义，同 0045/0049 纪律）。
EMBED_DIM = 1024


def upgrade() -> None:
    # 1) pgvector 扩展（幂等；需 SUPERUSER/CREATE EXT 权限，本机已由 postgres 执行）
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 2) attachments 清洗状态（默认 pending；worker 处理后改 done/failed）
    #    ⚠️ 用裸 DDL + IF NOT EXISTS：op.add_column 无幂等能力，重复执行会报错。
    op.execute(
        "ALTER TABLE attachments ADD COLUMN IF NOT EXISTS clean_status "
        "VARCHAR(16) NOT NULL DEFAULT 'pending'"
    )
    op.execute(
        "ALTER TABLE attachments ADD COLUMN IF NOT EXISTS clean_error TEXT"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_attachments_clean_status "
        "ON attachments (clean_status)"
    )

    # 3) 清洗任务队列表（独立 worker 用 SELECT ... FOR UPDATE SKIP LOCKED 抢占）
    op.create_table(
        "ingest_jobs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "attachment_id", sa.Integer,
            sa.ForeignKey("attachments.id", name="fk_ingest_jobs_attachment_id",
                          ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer, server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("worker", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    # 与模型 index=True 同名（alembic check 依赖名称逐字一致）
    op.create_index("ix_ingest_jobs_attachment_id", "ingest_jobs", ["attachment_id"])

    # 4) 清洗后文本块（混合切分产物 + 向量）
    op.create_table(
        "attachment_clean_chunks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "attachment_id", sa.Integer,
            sa.ForeignKey("attachments.id", name="fk_clean_chunks_attachment_id",
                          ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("tokens", sa.Integer, nullable=True),
        sa.Column("heading_path", sa.String(500), nullable=True),
        sa.Column("meta_json", sa.Text, nullable=True),
        sa.Column("embedding", Vector(EMBED_DIM), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("attachment_id", "seq", name="uq_clean_chunks_att_seq"),
    )
    op.create_index(
        "ix_attachment_clean_chunks_attachment_id", "attachment_clean_chunks", ["attachment_id"]
    )

    # 5) 向量索引：HNSW 适合边写边查；ivfflat 需先有数据再建。余弦距离。
    op.execute(
        "CREATE INDEX ix_clean_chunks_embedding "
        "ON attachment_clean_chunks USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_clean_chunks_embedding")
    op.drop_index("ix_attachment_clean_chunks_attachment_id", table_name="attachment_clean_chunks")
    op.drop_table("attachment_clean_chunks")
    op.drop_index("ix_ingest_jobs_attachment_id", table_name="ingest_jobs")
    op.drop_table("ingest_jobs")
    op.execute("DROP INDEX IF EXISTS ix_attachments_clean_status")
    op.execute("ALTER TABLE attachments DROP COLUMN IF EXISTS clean_error")
    op.execute("ALTER TABLE attachments DROP COLUMN IF EXISTS clean_status")
    # vector 扩展一般不卸载（可能影响其他对象），保留。
