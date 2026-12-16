# -*- coding: utf-8 -*-
"""桥接迁移：保留压平前的旧 head `d5a1b7c9f2e4` 作为**无操作**节点。

为什么需要它（2026-11-29）
--------------------------
二次压平把 `0002`–`0014` 并进 `0001_squashed` 后，**已部署库**的 `alembic_version`
仍停在旧 head `d5a1b7c9f2e4`。此时链上找不到该 revision ⇒ `alembic upgrade head`
直接报 `Can't locate revision identified by 'd5a1b7c9f2e4'`；而 `app/lifespan.py`
对迁移失败是 **raise（拒绝启动）** ⇒ 老库升级后应用起不来，且用户无从下手。

把旧 head 保留成一个空迁移即可让两条路径都成立：

- **老库**（version = `d5a1b7c9f2e4`）：它已经是 head ⇒ `upgrade head` 为 no-op，正常启动；
- **新库**：`0001_squashed`（全量 schema）→ 本文件（空操作）⇒ 最终版本号与老库一致，
  两边收敛到同一个 `alembic_version`，以后加迁移不会分叉。

⚠️ 本文件**永远不许写 DDL/DML** —— 它是版本号占位，不是补丁。schema 的唯一真源是
   `0001_squashed`；两边等价性已由「原 14 迁移建库 vs 新基线建库 `pg_dump -s` diff = 0 行」证明。
⚠️ 等所有部署都升级到 ≥ 1.11 之后，可删掉本文件（届时需同步把 `0001_squashed` 的
   后继关系说明更新），删除前先确认没有任何环境的 `alembic_version` 仍是 `d5a1b7c9f2e4`。

Revision ID: d5a1b7c9f2e4
Revises: 0001_squashed
Create Date: 2026-11-29
"""
from typing import Sequence, Union

revision: str = "d5a1b7c9f2e4"
down_revision: Union[str, None] = "0001_squashed"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """空操作：只是把旧 head 的版本号接回链上。"""


def downgrade() -> None:
    """空操作：回退到压平基线（schema 不变）。"""
