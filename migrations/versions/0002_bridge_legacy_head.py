# -*- coding: utf-8 -*-
"""桥接迁移：保留压平前的**已发布**旧 head `0037_retire_sellable_qty` 作为一个空操作节点。

为什么是 0037 而不是 0040（2026-12-16 三次压平 + v1.19.0 发版）
----------------------------------------------------------------
三次压平把 `0003`~`0037` 的净效果并进 `0001_squashed`（`0038`~`0040` 是 v1.18.0 之后新增、
尚未发布的迁移，保留为正常迁移，确保 v1.18.0 已部署库从 0037 原地升级建出位置树等对象）。
已部署的 v1.17.x / v1.18.0 库 `alembic_version` 停在 `0037_retire_sellable_qty`：

- **老库**（version = `0037_retire_sellable_qty`）：本文件为 no-op → 再跑 `0038`→`0039`→`0040`
  正常迁移 → 收敛到 head `0040_location_code_unique`；
- **新库**：`0001_squashed`（schema 含至 0037）→ 本文件（空）→ `0038`~`0040`（幂等）→ 同一 head；
- dev 库已停在 `0040_location_code_unique` ⇒ `upgrade head` 直接 no-op（无需重建）。

⚠️ 本文件**永远不许写 DDL/DML** —— 它是版本号占位，不是补丁。schema 的唯一真源是
   `0001_squashed` + 正常迁移；等价性由 `scripts/squash_migrations.py verify` 的
   `pg_dump --schema-only` diff=0 证明。
⚠️ 早于 `0037_retire_sellable_qty` 的中间版本库不支持直接升级，需逐级升级或重建。

Revision ID: 0037_retire_sellable_qty
Revises: 0001_squashed
Create Date: 2026-12-16
"""
from typing import Sequence, Union

revision: str = "0037_retire_sellable_qty"
down_revision: Union[str, None] = "0001_squashed"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """空操作：只是把已发布旧 head 的版本号接回链上（其后 0038~0040 为正常迁移）。"""


def downgrade() -> None:
    """空操作：回退到压平基线（schema 不变）。"""
