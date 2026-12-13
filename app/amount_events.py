"""金额变动事件账（P4′ / R-0235，DEC-1=D 的金额侧）—— SQL 单一真源。

设计依据：`docs/DELETE_LEDGER_PLAN_2026-10-29.md` §10.1 DEC-1=D、§10.2 DEC-6、
req-tree `R-0235` 收口条件。

为什么金额侧要事件账而数量侧不用
----------------------------------
数量 4 维有独立事实源（shipments / arrivals / orders / transfer_records / 计价），
纯 SQL 聚合即可复现列值（实测 supply 7/7、purchase 7/7 全等）⇒ 对账脚本够用。
金额 2 维（supply_items.received_amount / purchase_items.paid_amount）**没有**独立
事实源（实测 purchase_items#5/#6 有值而 purchase_payment_shares 0 行）⇒ 只能由
「列被改了」这个事件本身留痕：`NEW − OLD` 差分触发器。

⚠️ telescoping 恒等式（期初 backfill + ΣΔ == 列）只能证明「**不漏记**」，
不能证明「**列对**」——如果某条写路径把列改错（比如分摊算错金额），事件账会
忠实记录错误的差分，恒等式照样成立。**禁止**把它当金额正确性校验用。

形态
----
- 表 `amount_events`：append-only（登记后不 UPDATE/DELETE；**DB 层强制**，见
  `append_only_sqls()` —— 守卫触发器 `trg_amount_events_append_only` 拒绝改/删，
  仅 `set_config('app.amount_event_purge','on',…)` 受控豁免；测试还原器用该通道，
  seed `--reset` 走 TRUNCATE 不触发行级触发器）。列：side / item_id / delta / txid / at / op。
  `item_id` 多态指向 supply_items / purchase_items（按 side 区分），**不建硬 FK**
  （两表二选一建不了单 FK；测试还原器按水位线清行时也无 FK 依赖）。
- 触发器：`AFTER INSERT OR UPDATE OF <金额列>`，差分非 0 才记（0→0 的 INSERT、
  值未变的 UPDATE 不产生行，保持账面最小）。**DB 层**是关键：既有写路径全部是
  裸 SQL UPDATE（supply.py 收款回写 ×2、purchase.py 付款回写 ×2），应用层钩子
  盖不住裸 SQL，触发器盖得住（同一事务、同一行，直接可见）。
- 期初回填（backfill）：迁移/自愈时对「金额非 0 且尚无任何事件」的存量行各记一条
  `delta=列值, op='backfill', txid=NULL`，使恒等式对**全部历史行**成立。
  幂等：`NOT EXISTS` 判重 —— 已有事件的行（迁移后已被触发器记过账）不再补期初行。
- `op` 语义：触发器行 = `<表名>.<列名>`（发生地），backfill 行 = `'backfill'`。
  它只标「这条差分从哪来」，不是业务操作名 —— 业务语义（哪笔收款/付款）在
  change_log / 审计层，两层各司其职。
- `txid` 口径**与审计层（R-0230）逐字一致**：`pg_current_xact_id()::text::bigint`
  （理由见 `app/models/audit.py` 模块注释；`txid_current()` 是 PG13+ 的弃用别名，
  两者取值相同，但全仓统一走前者，便于同事务内与 audit_tx/change_log 对账）。
- 触发器比 R-0235 收口条件的「AFTER UPDATE OF」**多了 INSERT 分支**：新明细若以
  非零金额创建（ORM 直插 / 导入 / 未来端点），UPDATE-only 会漏记 ⇒ 恒等式天生破；
  INSERT 时 `old=0`、0→0 被 `IS DISTINCT FROM` 挡掉（零成本），收口条件承诺的
  UPDATE 差分行为不变。

迁移（0098/0099）使用本模块的 SQL 文本，避免迁移内联一份、应用侧再抄一份。
"""
from typing import Dict, List, Tuple

# 表名 → (side, 金额列)：触发器挂接配置（与 models 两张明细表对齐）
AMOUNT_EVENT_TABLES: Dict[str, Tuple[str, str]] = {
    "supply_items": ("supply", "received_amount"),
    "purchase_items": ("purchase", "paid_amount"),
}

# 通用差分函数：TG_ARGV[0]=金额列名，TG_ARGV[1]=side。
# ⚠️ 单语句文本（asyncpg 拒多语句）；to_jsonb(NEW/OLD)->>col 取列值，
#    INSERT 视 old=0（新行的初始值本身就是第一笔事件）。
_FN_DDL = """
CREATE OR REPLACE FUNCTION ssr_amount_event_log() RETURNS trigger AS $$
DECLARE
    col   text := TG_ARGV[0];
    side  text := TG_ARGV[1];
    old_v numeric := 0;
    new_v numeric;
BEGIN
    new_v := coalesce((to_jsonb(NEW) ->> col)::numeric, 0);
    IF TG_OP = 'UPDATE' THEN
        old_v := coalesce((to_jsonb(OLD) ->> col)::numeric, 0);
    END IF;
    IF new_v IS DISTINCT FROM old_v THEN
        INSERT INTO amount_events (side, item_id, delta, txid, at, op)
        VALUES (side, NEW.id, new_v - old_v, pg_current_xact_id()::text::bigint, now(),
                TG_TABLE_NAME || '.' || col);
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""


def _trigger_sqls() -> List[str]:
    """按配置生成触发器语句（DROP+CREATE 幂等；每条单语句）。"""
    out: List[str] = []
    for tbl, (side, col) in AMOUNT_EVENT_TABLES.items():
        out.append(f"DROP TRIGGER IF EXISTS trg_amount_event_log ON {tbl}")
        out.append(
            f"CREATE TRIGGER trg_amount_event_log AFTER INSERT OR UPDATE OF {col} ON {tbl}\n"
            f" FOR EACH ROW EXECUTE FUNCTION ssr_amount_event_log('{col}', '{side}');"
        )
    return out


def event_trigger_sqls() -> List[str]:
    """函数 DDL + 触发器 DDL（迁移使用；逐条执行，均幂等）。"""
    return [_FN_DDL] + _trigger_sqls()


# ---------------------------------------------------------------------------
# append-only 守卫（0099 / R-0235 复查）：拒绝 UPDATE / DELETE
# ---------------------------------------------------------------------------
# 为什么**必须**在 DB 层强制（而不是只写注释）：
#   telescoping 恒等式（backfill+ΣΔ==列）的全部证明力都建立在「事件行不可被篡改」上。
#   若能改/删事件，任何人都可以用改事件来掩盖对金额列的改动 —— 恒等式照样成立、
#   而 R-0235 收口条件②（差分留痕）与④（恒等式只证不漏记）同时失效。
#   且 `amount_events` 已列入审计排除表（EXCLUDED_TABLES）⇒ 改它**零痕迹**。
#
# 受控豁免通道：`set_config('app.amount_event_purge','on', <local>)`。仅两处合法：
#   · 测试共享库还原器（按水位线清本文件造的行）；
#   · 运维排障时的事务级清理（需显式打开，审计日志/操作记录另行留痕）。
#   seed `--reset` 走 TRUNCATE —— **不触发行级 BEFORE 触发器**，无需豁免。
_APPEND_ONLY_FN_DDL = """
CREATE OR REPLACE FUNCTION ssr_amount_events_append_only() RETURNS trigger AS $$
BEGIN
    IF coalesce(current_setting('app.amount_event_purge', true), '') = 'on' THEN
        IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
    END IF;
    RAISE EXCEPTION 'amount_events 为 append-only 事件账（R-0235）：禁止 %', TG_OP
        USING HINT = '确需清理（仅测试还原器 / 运维事务）请先执行 '
                     'select set_config(''app.amount_event_purge'', ''on'', true)';
END;
$$ LANGUAGE plpgsql;
"""

_APPEND_ONLY_TRIGGER_SQLS = [
    "DROP TRIGGER IF EXISTS trg_amount_events_append_only ON amount_events",
    "CREATE TRIGGER trg_amount_events_append_only BEFORE UPDATE OR DELETE ON amount_events\n"
    " FOR EACH ROW EXECUTE FUNCTION ssr_amount_events_append_only();",
]


def append_only_sqls() -> List[str]:
    """append-only 守卫（0099 迁移使用；逐条执行，均幂等）。"""
    return [_APPEND_ONLY_FN_DDL] + list(_APPEND_ONLY_TRIGGER_SQLS)


def backfill_sqls() -> List[str]:
    """期初回填（幂等）：金额非 0 且**无任何事件**的存量行各记一条 backfill。

    ⚠️ 必须在触发器**创建之后**执行也不出错的形态：backfill 只 INSERT 进
    amount_events，不碰明细行 ⇒ 不会自触发。`NOT EXISTS` 保证对「迁移后已被
    触发器记过账」的行不重复补期初行。
    """
    out: List[str] = []
    for tbl, (side, col) in AMOUNT_EVENT_TABLES.items():
        out.append(
            f"INSERT INTO amount_events (side, item_id, delta, txid, at, op) "
            f"SELECT '{side}', i.id, i.{col}, NULL, now(), 'backfill' "
            f"FROM {tbl} i WHERE i.{col} <> 0 AND NOT EXISTS ("
            f"SELECT 1 FROM amount_events e WHERE e.side = '{side}' AND e.item_id = i.id)"
        )
    return out


def identity_sql(table: str) -> str:
    """telescoping 恒等式对账 SQL：count(期初+ΣΔ ≠ 列) 的破损行数。

    ⚠️ 语义（勿误用）：恒等式成立只证明「列的每次变动都记了账（不漏记）」，
    **不**证明列值正确 —— 错误的写路径会被如实记账。禁止当金额正确性校验。
    """
    side, col = AMOUNT_EVENT_TABLES[table]
    return (
        f"SELECT count(*) FROM {table} i "
        f"WHERE abs(i.{col} - coalesce(("
        f"SELECT sum(e.delta) FROM amount_events e "
        f"WHERE e.side = '{side}' AND e.item_id = i.id), 0)) > 1e-6"
    )
