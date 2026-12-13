"""0094 挂靠字段收紧为 NOT NULL（DEC-8 / R-0236）

背景
----
`transfer_records.shipment_id`（移交单 → 到货单）与 `purchase_signoffs.arrival_id`
（签收单 → 到货单）在**接口层早已必填**（弹窗标「必选」、schema 为 `int` 无默认），
但数据库列仍可空 ⇒ 直连 SQL 或将来新写的端点可以写出「游离在明细之外」的单据：
台账里凭空消失，对账脚本也看不见它。

本迁移把两列在 DB 层收紧为 NOT NULL。

为什么不用一句 SET NOT NULL
----------------------------
`SET NOT NULL` 会**扫描整表**并在扫描期间持 `ACCESS EXCLUSIVE`，大表上等于停机。
PG 18 支持把 NOT NULL 拆成两步（本机 18.4 实测）：

1. `ADD CONSTRAINT <t>_<col>_not_null NOT NULL <col> NOT VALID`
   —— 只改元数据、**不扫表**，但**立刻拦截新写入的 NULL**（实测报 23502）；
2. `VALIDATE CONSTRAINT <同名>`
   —— 只取 `SHARE UPDATE EXCLUSIVE`，**不挡读写**。

最终形态与 `SET NOT NULL` / `create_all` 完全一致（`attnotnull = true` + 约束
`convalidated = true`，且约束名沿用 PG 自动命名 `<表>_<列>_not_null`），
所以 alembic 与 init_db 两侧不会产生对象差分。回滚只需 `DROP CONSTRAINT`，
实测 `attnotnull` 会随之回到 false。

存量处置
--------
DEC-8 明确要求：**先查存量 NULL，有则中止并报告数量**，不静默强转、不删行。
故升级第一步就是体检；只有两列都干净才继续。

幂等：`DROP CONSTRAINT IF EXISTS` + 重新 ADD。
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "a7c41f9e2b03"  # 0094
down_revision: Union[str, None] = "d9a3f5c71b62"  # 0093 print record_no index
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (表, 列) —— 约束名沿用 PG 自动命名规则，与 create_all 产物一致
_TARGETS = (
    ("transfer_records", "shipment_id"),
    ("purchase_signoffs", "arrival_id"),
)


def _cname(tbl: str, col: str) -> str:
    return f"{tbl}_{col}_not_null"


def upgrade() -> None:
    conn = op.get_bind()

    # ① 存量体检：有 NULL 就中止（不静默强转、不删行）
    bad = {}
    for tbl, col in _TARGETS:
        n = conn.execute(text(f"SELECT count(*) FROM {tbl} WHERE {col} IS NULL")).scalar_one()
        if n:
            bad[f"{tbl}.{col}"] = n
    if bad:
        detail = "、".join(f"{k}={v} 行" for k, v in bad.items())
        raise RuntimeError(
            f"0094 中止：挂靠字段存在 NULL（{detail}）。"
            f"这些行游离在明细之外，直接加 NOT NULL 会失败。"
            f"请先人工确认并按业务补齐（或按 DEC-2 走作废/物理删），再重跑本迁移。"
        )

    # ② 不锁表加 NOT NULL：NOT VALID（不扫表）→ VALIDATE（不挡读写）
    #    lock_timeout 兜底：拿不到锁就失败重试，而不是排在长事务后面堵住后续请求。
    conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    for tbl, col in _TARGETS:
        ck = _cname(tbl, col)
        conn.execute(text(f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {ck}"))
        conn.execute(text(f"ALTER TABLE {tbl} ADD CONSTRAINT {ck} NOT NULL {col} NOT VALID"))
        conn.execute(text(f"ALTER TABLE {tbl} VALIDATE CONSTRAINT {ck}"))


def downgrade() -> None:
    # 实测：DROP CONSTRAINT 会让 attnotnull 回到 false，回滚干净、不动数据
    for tbl, col in _TARGETS:
        op.execute(f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {_cname(tbl, col)}")
