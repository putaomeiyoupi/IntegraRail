"""0105 预置审计归档配置的单行（修 GH CI「共享库还原未收敛」）

背景
----
`audit_archive_config` 是**单行表**（`CHECK (id = 1)`），但 `0100` 建表时**没有预置那一行** ——
开发库那 1 行是某次运行归档设置时顺手 INSERT 出来的。

后果（2026-10-30 实测，`v1.6.0` tag 构建被它整片打挂）：

1. 测试库从迁移建好后该表**为空** ⇒ 任何用例保存一次归档设置，就是 **INSERT 新行**；
2. teardown 的共享库还原器按「删 id > 水位线」清理 ⇒ 命中 `0100` 的
   **不可逆守卫**（`trg_audit_archive_config_guard`，BEFORE DELETE 直接 raise
   「审计归档配置不可删除」）⇒ 还原器判定「未收敛」并抛错；
3. `shard 2/2` 整个 job 失败 ⇒ 后续 `Build and push *.image` 全 **skipped** ⇒ tag 事件的镜像不构建。

这跟「守卫太严」无关：**单行配置表本就该恒有一行**（前端读的是「那一行」，
不是「有没有行」；`hot_days` 等列也都有默认值，空表在语义上就是脏的）。
补上那一行，测试就只会 UPDATE，还原器根本不需要删 —— 守卫保持原样，不放宽。

幂等：`ON CONFLICT (id) DO NOTHING`，开发库已有那行时是 no-op。
不可逆：**downgrade 刻意不删**（删了就被守卫拒；且旧代码会读到空表）。
⚠️ 与 `init_db` 的历史库自愈同步（`app/database.py` 里同一句），改一边必须改另一边。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e9b3c6a4d275"  # 0105
down_revision: Union[str, None] = "d7a2b5e8f143"  # 0104 void_reason
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ⚠️ 只插 id：其余列全有默认值（hot_days=180 / updated_at=now()），
    #    且 BEFORE INSERT 没有守卫（守卫是 BEFORE UPDATE OR DELETE，0100）。
    op.execute(
        "INSERT INTO audit_archive_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING"
    )


def downgrade() -> None:
    # 刻意不删：① 被不可逆守卫拒绝（这是设计）；② 删了旧代码会读到空表。
    # 回滚本迁移 = 保留这一行，无副作用。
    pass
