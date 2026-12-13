"""0051 供货明细新增「原表格行号」列（src_row_no）

背景
----
「供货合同 → 物资明细」的导入模板来自外部「工程设备清单 / 设备清单价格表」，
用户在导入后发现明细与源表**对不上位**：导入后只剩「设备名称 + 型号规格」，
无法回答「这条明细来自源表第几行」，出问题时难以回溯。

2026-09-13 用户拍板：在导入模板「备注」列右侧新增「原表格行号」列，
并把该值**真正落库**（不是仅作模板透传），使明细页可长期展示。

本迁移做什么
------------
``supply_items`` 增 ``src_row_no INTEGER NULL`` —— 源表物理行号（1-based）。

设计要点
--------
- **可空**：手工新建明细 / 批量调整回导 / 历史存量数据都没有源表行号语义，
  一律 NULL。**刻意不给 server_default=0** —— 0 会被误读成「源表第 0 行」这种
  不存在的行，属静默误导（与 `app/export_xlsx.py` 写模板时「无值写空串」同一口径）。
- 非 FK、非业务键、不参与去重键（``_cate_key``）与任何金额计算，纯溯源。
- 无索引：按行号检索不是已知访问模式，加索引是零收益的写放大。

幂等性
------
``ADD COLUMN IF NOT EXISTS``（PG 原生支持，重复执行是 no-op）。
不依赖可重入的其余部分为空，故本迁移整体幂等。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
``app/database.py::init_db`` 侧同步补一条 ``ADD COLUMN IF NOT EXISTS``
（存量库只跑过 create_all 时兜底，否则明细 INSERT 会 UndefinedColumnError）。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "d5e6f7a8b9c0"
down_revision: Union[str, None] = "af317704502b"  # 0050 上传清洗管线（pgvector + 队列表 + 块表）
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # 裸 DDL + IF NOT EXISTS：op.add_column 无幂等能力，重复执行会报错。
    op.execute("ALTER TABLE supply_items ADD COLUMN IF NOT EXISTS src_row_no INTEGER")


def downgrade() -> None:
    op.execute("ALTER TABLE supply_items DROP COLUMN IF EXISTS src_row_no")
