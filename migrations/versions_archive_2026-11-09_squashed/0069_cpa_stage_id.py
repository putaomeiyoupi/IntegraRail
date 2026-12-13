"""0069 权限审计加 `stage_id` 列（阶段级授权可追溯；`R-0161` 刀 3，2026-09-29）

背景（为什么必须加这一列）
--------------------------
`R-0161` 刀 3 引入了**阶段级授权保存端点** `POST /commissioning/perm/stage-save`
（`R-0161` §9-B10 拍板：新端点 + 抽公共 diff 函数）。它写入的审计表是
``commissioning_permission_audit``（同类信息一个出口 ⇒ **不为阶段授权另建审计表**）。

⚠️ **不补会怎样**：该表原本**只有 `node_id`**。阶段授权行若把 ``node_id`` 填 NULL，
「**谁**在**什么时候**被授予/收回了**哪个阶段**」在审计里就只剩 actor/target/时间，
**追不出目标阶段** —— 等于阶段授权变更没有可用的审计轨迹（本仓对「审计留痕不完整」零容忍，
同 `R-0161` A1 给 `commissioning_stage_audit` 加 `device_id` 的动机与判据）。

实现要点
--------
- **幂等**：``ADD COLUMN IF NOT EXISTS`` ⇒ 已加过的库零副作用、可安全重放；
- **非破坏**：仅加可空列 + 一条索引，**不动任何既有行**；
- **无 FK**（对齐 ``node_id`` 策略）：阶段删除后历史审计仍须可读；
- **两列互斥语义**：节点级授权行填 ``node_id``（``stage_id`` NULL）；阶段级授权行填
  ``stage_id``（``node_id`` NULL）。语义由「哪列非空」决定，**不设 DB 层互斥约束**
  —— 留将来「一个动作同时涉及节点与阶段」的可能，且约束会挡住历史数据的清洗自由度；
- **索引**：``ix_cpa_stage_time (stage_id, created_at)``（同 ``ix_cpa_node_time`` 口径，
  供「某阶段授权变更历史」按时间查）。

downgrade：**真删列**（本迁移是纯结构增量，无数据回填 ⇒ 可安全回退）。
⚠️ 回退会丢弃阶段授权审计的目标列；已有阶段授权**行**（``user_project_stage_permission``）
**不受影响**（那是另一张表）。
"""
import sqlalchemy as sa
from alembic import op

revision: str = "d5e6f7a8b9c1"
down_revision: str = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE commissioning_permission_audit "
        "ADD COLUMN IF NOT EXISTS stage_id INTEGER"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_cpa_stage_time "
        "ON commissioning_permission_audit (stage_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_cpa_stage_time")
    op.execute(
        "ALTER TABLE commissioning_permission_audit DROP COLUMN IF EXISTS stage_id"
    )
