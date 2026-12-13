"""0091 数量链延迟约束触发器（2026-10-28 并发审计 ① 的逻辑收口）

为什么需要本迁移
---------------
上一轮给「调整 / 明细编辑 / 批量调整」补了行锁，但**没有数据库级约束**：数量链
（`计划 ≥ 已下单 ≥ 已到货 ≥ 已移交`、`已计价 ≤ 计划`、均非负）的完整性只剩
「所有写路径都记得调用 lock_contract_items」这一道**约定**。新端点一旦绕过锁，
数据会静默破损，且没有任何报错。

为什么不用 CHECK
---------------
PostgreSQL 的 `CHECK` **不可延迟**：语句一执行就校验。而删单 / 回退 / 联动删除这些流程
在**同一事务内**存在「先减 A 再减 B」的中间态（例如删采购下单时先回退供货 `delivered_qty`
再回退采购 `ordered_qty`，中间那一刻 `arrived > delivered`），CHECK 会把正常流程打成 500。
（`SupplyContract` 已有的 `CHECK (status IN ...)` 之所以安全，是因为枚举值在任何时刻都合法。）

本迁移的做法
------------
用 **`CONSTRAINT TRIGGER ... DEFERRABLE INITIALLY DEFERRED`**：约束在 **COMMIT 时**才校验，
事务内的中间态自由，**只要最终状态合法**即放行。这正好补上 CHECK 缺的那一半能力，
并且是**服务端强制**的 —— 连 `psql` 里手写的 UPDATE 也拦，不依赖应用代码。

触发时机是 `AFTER INSERT OR UPDATE FOR EACH ROW`：删除不需要校验（删行不会让剩余行变坏）。

对存量数据的影响（刻意不中止升级）
--------------------------------
本迁移**不会**因为存量破损而拒绝升级 —— 那会让一次部署把整个系统卡在启动阶段。
改为：升级时统计破损行并打印；触发器照建。效果是「**只拦对坏行的再次写入**」，
其余数据完全不受影响。存量破损请用 `scripts/check_qty_invariants.py` 定位并修正。

错误码
------
触发器以 `ERRCODE = '23514'`（check_violation）抛出，由
`app/exception_handlers.py::classify_db_error` 翻成 **409 + 可读文案**。

downgrade
---------
删触发器与函数（幂等）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7d41c6a9e02"  # 0091
down_revision: Union[str, None] = "7e1c4a9b02d3"  # 0090 commissioning_guide_source_tree
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 容差与 app/number_checks.py::EPS 一致（1e-6）。改一处必须改两处，否则守卫与触发器会打架。
_EPS = "1e-6"

_SUPPLY_BAD = f"""
       NEW.planned_qty < NEW.delivered_qty - {_EPS}
    OR NEW.delivered_qty < NEW.arrived_qty - {_EPS}
    OR NEW.arrived_qty < NEW.transferred_qty - {_EPS}
    OR NEW.planned_qty < COALESCE(NEW.priced_qty, 0) - {_EPS}
    OR NEW.planned_qty < 0 OR NEW.delivered_qty < 0 OR NEW.arrived_qty < 0
    OR NEW.transferred_qty < 0 OR COALESCE(NEW.priced_qty, 0) < 0
"""

_PURCHASE_BAD = f"""
       NEW.planned_qty < NEW.ordered_qty - {_EPS}
    OR NEW.ordered_qty < NEW.arrived_qty - {_EPS}
    OR NEW.planned_qty < COALESCE(NEW.priced_qty, 0) - {_EPS}
    OR NEW.planned_qty < 0 OR NEW.ordered_qty < 0 OR NEW.arrived_qty < 0
    OR COALESCE(NEW.priced_qty, 0) < 0
"""

# ⚠️ **必须按主键回读当前行，不能用 NEW**：延迟约束触发器在 COMMIT 时触发，
#    但携带的是**语句执行当时**的行镜像。若事务内「先改坏、再改回」，队列里那条
#    坏镜像仍会在 COMMIT 时被校验 ⇒ 中间态照样被打死（本机实测过）。
#    回读当前行 = 只校验**最终状态**，这才是本迁移想要的效果。
_SUPPLY_FN = f"""
CREATE OR REPLACE FUNCTION ssr_supply_item_chain_ok() RETURNS trigger AS $$
DECLARE
    r supply_items%ROWTYPE;
BEGIN
    -- 快路径：本条语句写入的值已经合法 ⇒ 无需回读（大批量更新的常态，省掉每行一次 PK 查找）。
    -- 合法性仍由「后来任何一次写坏」各自触发的那次校验兜住，因此不损失强度。
    IF NOT ({_SUPPLY_BAD}) THEN
        RETURN NEW;
    END IF;
    -- 慢路径：本语句写进去的值不合法，可能是「事务内中间态」⇒ 回读最终行再判。
    SELECT * INTO r FROM supply_items WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NEW;              -- 同事务内又被删了：没有行可校验
    END IF;
    IF {_SUPPLY_BAD.replace("NEW.", "r.")} THEN
        RAISE EXCEPTION
            'supply_items 数量链破损 (id=%, planned=%, delivered=%, arrived=%, transferred=%, priced=%)',
            r.id, r.planned_qty, r.delivered_qty, r.arrived_qty,
            r.transferred_qty, r.priced_qty
            USING ERRCODE = '23514',
                  HINT = '合法关系：计划>=已下单>=已到货>=已移交，已计价<=计划，且均非负';
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;
"""

_PURCHASE_FN = f"""
CREATE OR REPLACE FUNCTION ssr_purchase_item_chain_ok() RETURNS trigger AS $$
DECLARE
    r purchase_items%ROWTYPE;
BEGIN
    IF NOT ({_PURCHASE_BAD}) THEN
        RETURN NEW;              -- 快路径，理由同供货侧
    END IF;
    SELECT * INTO r FROM purchase_items WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    IF {_PURCHASE_BAD.replace("NEW.", "r.")} THEN
        RAISE EXCEPTION
            'purchase_items 数量链破损 (id=%, planned=%, ordered=%, arrived=%, priced=%)',
            r.id, r.planned_qty, r.ordered_qty, r.arrived_qty, r.priced_qty
            USING ERRCODE = '23514',
                  HINT = '合法关系：计划>=已下单>=已到货，已计价<=计划，且均非负';
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;
"""

_CHECKS = (
    ("supply_items", "计划量 < 已下单量", "planned_qty < delivered_qty"),
    ("supply_items", "已下单量 < 已到货量", "delivered_qty < arrived_qty"),
    ("supply_items", "已到货量 < 已移交量", "arrived_qty < transferred_qty"),
    ("supply_items", "计划量 < 已计价量", "planned_qty < COALESCE(priced_qty, 0)"),
    ("purchase_items", "计划量 < 已下单量", "planned_qty < ordered_qty"),
    ("purchase_items", "已下单量 < 已到货量", "ordered_qty < arrived_qty"),
    ("purchase_items", "计划量 < 已计价量", "planned_qty < COALESCE(priced_qty, 0)"),
)


def _report_legacy(conn) -> None:
    """升级前统计存量破损并打印（**不中止**，理由见模块 docstring）。"""
    for table, label, cond in _CHECKS:
        try:
            n = conn.execute(
                sa.text(f"SELECT count(*) FROM {table} WHERE {cond} - {_EPS}")
            ).scalar_one()
        except Exception as exc:  # noqa: BLE001 —— 表不存在等异常不该挡住迁移
            print(f"[0091] 跳过 {table}「{label}」统计：{type(exc).__name__}: {exc}")
            continue
        if n:
            print(f"[0091] ⚠️ 存量破损 {table}「{label}」: {n} 行（触发器只拦再次写入，请用脚本修正）")


def upgrade() -> None:
    conn = op.get_bind()
    _report_legacy(conn)

    op.execute(sa.text(_SUPPLY_FN))
    op.execute(sa.text(_PURCHASE_FN))

    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_supply_items_chain ON supply_items"))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_purchase_items_chain ON purchase_items"))

    op.execute(sa.text(
        "CREATE CONSTRAINT TRIGGER trg_supply_items_chain "
        "AFTER INSERT OR UPDATE OF planned_qty, delivered_qty, arrived_qty, transferred_qty, priced_qty ON supply_items "
        "DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION ssr_supply_item_chain_ok()"
    ))
    op.execute(sa.text(
        "CREATE CONSTRAINT TRIGGER trg_purchase_items_chain "
        "AFTER INSERT OR UPDATE OF planned_qty, ordered_qty, arrived_qty, priced_qty ON purchase_items "
        "DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION ssr_purchase_item_chain_ok()"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_supply_items_chain ON supply_items"))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_purchase_items_chain ON purchase_items"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS ssr_supply_item_chain_ok()"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS ssr_purchase_item_chain_ok()"))
