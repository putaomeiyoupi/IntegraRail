"""审计层（P4a / R-0230）：通用行级变更日志 + 事务上下文。

**零业务改动**是这一层的设计目标：业务代码不写一行审计，靠三样东西拼起来——
1. 中间件/会话依赖把「谁、点了什么、哪个请求」放进**事务级 GUC**（`app.actor_id` 等）；
2. 一个**通用触发器**挂在所有业务表上，把 before/after 写进 `change_log`；
3. 触发器的第一次写入顺带在 `audit_tx` 落一行（`ON CONFLICT DO NOTHING`）。

为什么不用「一个大而全的 JSON 事件表当唯一真源」
------------------------------------------------
change_log 的价值是**事后追责**（谁在什么时候把哪一行改成了什么），它做不到
「可重建当前值」——因为它是「变更流水」，不是「业务事实」。数量/金额的可验证性
由 P4′ 的对账脚本承担（见 docs/review_v2_design_2026-10-29.md D2/D5）。

敏感与噪音表：**整表排除**
--------------------------
`users` / `app_settings` 里有口令哈希与令牌，通用触发器会把它们原样写进 JSONB；
`users` 本身已有 `user_admin_audit` 覆盖，故整表排除，不做列级脱敏（列级清单需要维护，
漏一列就是泄密，不值得）。
运行态高churn表（限流窗口、登录失败、编号锁、编号登记、派生文本）也排除，避免
change_log 被无意义行淹没。
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# 整表排除（含理由）——新增敏感表时**必须**加到这里
EXCLUDED_TABLES = {
    # 审计自身（否则自己记自己，无限膨胀）
    "change_log": "审计表自身",
    "audit_tx": "审计表自身",
    "alembic_version": "迁移版本，无业务含义",
    # 敏感：口令哈希 / 令牌 / 密钥
    "users": "口令哈希与令牌；另有 user_admin_audit 覆盖",
    "app_settings": "可能存密钥",
    # 纯运行态 / 高 churn：记了也没有追溯价值，反而淹没业务变更
    "rate_limit_windows": "限流计数，秒级变化",
    "ip_login_failures": "登录失败计数",
    "shipment_no_seq": "编号分配锁行（空更新也会触发）",
    "number_allocations": "编号登记表，本身即为占用真源",
    "attachment_clean_chunks": "派生文本分块，量大且可重算",
    # 金额事件账（0098 / R-0235）：仅由 DB 差分触发器写入；明细行的审计记录
    # 已含金额列 before/after，这里再记一份是纯重复（且会把每次收款/付款翻倍膨胀）。
    "amount_events": "触发器写入的事件账，明细审计已覆盖",
    # 仓库库存流水（0106 / 2026-11-05）：append-only 证据表，每次出入库都写一行；
    # 再记一份 change_log 只会把业务变更淹没（同 amount_events 的理由）。
    "stock_moves": "append-only 库存流水，本身即证据源",
    # 套装（BOM）变更留痕（P1 / B2，2026-11-10 · 迁移 0004）：**本身就是**一份
    # 面向人的变更账（action / old_qty / new_qty / reason / actor_id）——
    # 再套一层通用触发器只会把每条变更记两遍，且 change_log 里那份**没有原因**，
    # 追溯价值反而更低。同 amount_events / stock_moves 的取舍。
    "material_bom_changes": "专用变更留痕表，本身即证据源（含原因）",
}

_TRIGGER_NAME = "trg_audit_change"

# 触发器函数：**不含任何业务知识**，只做「取上下文 + 写两行」。
# ⚠️ pg_current_xact_id()::text::bigint 的理由见 app/models/audit.py 模块注释。
_FN_SQL = """
CREATE OR REPLACE FUNCTION ssr_audit_change() RETURNS trigger AS $$
DECLARE
    v_actor  int;
    v_action text;
    v_rid    text;
    v_txid   bigint;
BEGIN
    -- 上下文走 GUC（事务级）。缺失/非法一律 NULL —— 审计绝不能因为解析失败把业务写挂。
    BEGIN
        v_actor  := nullif(current_setting('app.actor_id', true), '')::int;
        v_action := nullif(current_setting('app.action', true), '');
        v_rid    := nullif(current_setting('app.request_id', true), '');
    EXCEPTION WHEN others THEN
        v_actor := NULL; v_action := NULL; v_rid := NULL;
    END;

    v_txid := pg_current_xact_id()::text::bigint;

    INSERT INTO audit_tx (txid, actor_id, action, request_id)
    VALUES (v_txid, v_actor, v_action, v_rid)
    ON CONFLICT (txid) DO NOTHING;

    INSERT INTO change_log (txid, table_name, row_key, op, before, after)
    VALUES (
        v_txid,
        TG_TABLE_NAME,
        coalesce(to_jsonb(NEW) ->> 'id', to_jsonb(OLD) ->> 'id'),
        TG_OP,
        CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
        CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END
    );
    RETURN NULL;
END $$ LANGUAGE plpgsql;
"""


# ⚠️ 2026-11-09：原 `ensure_audit_triggers()` 已删除 —— 它唯一的调用方是 `init_db`，
# 而 `init_db` 已整体删除（建库唯一走 Alembic）。
#
# 🔴 **新纪律（替代原「启动期自动补齐」）**：审计触发器挂载**完全由迁移链负责**。
#   · 0096 用 DO 循环覆盖"当时已存在的表"；此后每张新表由**它自己的迁移**显式
#     `CREATE TRIGGER {_TRIGGER_NAME} ... EXECUTE FUNCTION ssr_audit_change()` 补挂。
#   · 实测（alembic 从零建库）：83 张表全部有触发器，无遗漏。
#   · 新增业务表若忘记挂，该表**静默无审计**（不报错、不告警）⇒ 守卫用例
#     `tests/api/test_alembic_migration.py::test_all_business_tables_have_audit_trigger`
#     会判红。改表结构前先跑它。


async def prune(conn: AsyncConnection, days: int = 90) -> dict:
    """清理超过保留期的审计行。返回删除条数。

    ⚠️ `audit_tx` 与 `change_log` 分开清理：先删 change_log 再删变成空壳的 audit_tx。
    """
    res1 = await conn.execute(
        text("DELETE FROM change_log WHERE at < now() - make_interval(days => :d)"), {"d": days}
    )
    res2 = await conn.execute(
        text(
            "DELETE FROM audit_tx t WHERE t.started_at < now() - make_interval(days => :d) "
            "AND NOT EXISTS (SELECT 1 FROM change_log c WHERE c.txid = t.txid)"
        ),
        {"d": days},
    )
    return {"change_log": res1.rowcount or 0, "audit_tx": res2.rowcount or 0}
