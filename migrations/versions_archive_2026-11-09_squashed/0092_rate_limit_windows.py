"""0092 固定窗口限流表（`rate_limit_windows`）

背景（2026-10-29）
-----------------
`app/ratelimit.py` 原本是**进程内内存**滑动窗口：N 个 worker / N 个实例就有 N 份独立计数，
实际额度变成 N 倍，而且没有任何现象提示限流已失效（审计 C4）。这是「将来多进程部署」的
唯一硬阻塞 —— `run.py` 因此对 `SSR_WEB_WORKERS>1` 直接拒启。

本迁移建一张小表，把计数落到库里：每次请求执行一条
``INSERT ... ON CONFLICT (bucket, window_start) DO UPDATE SET count = count + 1 RETURNING count``
——单语句原子，跨进程/跨实例天然一致，不需要额外锁。

为什么是**固定窗口**而不是滑动窗口
---------------------------------
滑动窗口要「插入一行再 count」，两条语句之间存在 TOCTOU（与登录 IP 频控当年同一个坑，
那边是用 advisory lock 解的）。固定窗口把「计数」压成**一行**，一次 upsert 就完成
「+1 并读到新值」，判定与写入不可分割。代价是窗口边界处最多可过 2× 额度（标准取舍），
对二维码这类「已登录、低频、纯 CPU」端点完全够用。

表结构
------
- 粒度：``(bucket, window_start)``；``window_start`` 由 **数据库时钟** 按窗口长度向下取整
  （``app/ratelimit.py`` 里用 ``statement_timestamp()`` 计算，避免多机时钟漂移）。
- ``window_seconds`` 随行存：清理时按「本行自己的窗口 × 2」判断过期，不写死全局常数
  （将来若加入小时级窗口，清理逻辑无需改动）。
- ``ix_rate_limit_windows_start`` 只为清理服务：主键前缀是 bucket，范围删用不上。

幂等：``checkfirst`` 式判断（表已存在则跳过）；downgrade 删索引与表。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c4e08b7d1f35"  # 0092
down_revision: Union[str, None] = "b7d41c6a9e02"  # 0091 qty chain deferred triggers
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("rate_limit_windows"):
        return
    op.create_table(
        "rate_limit_windows",
        sa.Column("bucket", sa.String(length=120), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("bucket", "window_start", name="rate_limit_windows_pkey"),
    )
    op.create_index("ix_rate_limit_windows_start", "rate_limit_windows", ["window_start"])


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("rate_limit_windows"):
        return
    op.drop_index("ix_rate_limit_windows_start", table_name="rate_limit_windows")
    op.drop_table("rate_limit_windows")
