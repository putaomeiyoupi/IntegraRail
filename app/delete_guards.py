"""P2 删除语义（R-0232）—— 表注释真源 + 数据库层兜底触发器。

设计依据：`docs/DELETE_LEDGER_PLAN_2026-10-29.md` §6 P2、§7 ADR D1–D5、
§10.1 DEC-2（双轴）/ DEC-3（主数据编码永不回收）、§10.2 DEC-4（明细软删前提）。

四类删除语义（D1）与双轴（DEC-2）
----------------------------------
每张业务表有且只有一个**主语义**；「限制性物理删」作为**附加路径**仅允许在
写明的前提下发生（空聚合纠错）。本模块回答「数据库怎么兜住」：

1. **停用**（`is_active=false`）：materials / customers / suppliers / categories。
   DEC-3：主数据编码永不回收 ⇒ 一律停用、不物理删，`code` 保持普通 UNIQUE。
2. **作废**（`voided_at`，单向 NULL→非空，B3 不能复活）：
   supply_shipments / purchase_orders / purchase_arrivals / transfer_records /
   supply_collections / purchase_payments / pricing_applies / purchase_pricing_applies。
3. **软删**（`deleted_at`）：supply_items / purchase_items。
   DEC-4：累加列全 0 + 无下游才可软删；**物理删由触发器拦截**（累加列非 0 ⇒ RAISE）。
4. **限制性物理删**：supply_contracts / purchase_contracts。
   仅当无任何明细/下游单据才可删（现有应用层守卫 + 本模块 BEFORE DELETE 触发器兜底）。

三类兜底触发器（防直连 SQL 绕过应用层守卫）
--------------------------------------------
- `ssr_block_dirty_delete`：明细表 BEFORE DELETE —— TG_ARGV 传累加列名，
  任一 |值|>1e-9 ⇒ RAISE（DEC-4 的 DB 层形态）。
- `ssr_block_parent_delete`：合同表 BEFORE DELETE —— TG_ARGV 传「直接挂
  contract_id 的下游表」，任一存在行 ⇒ RAISE。应用端点的级联删除在同一事务
  **先删下游、最后删合同**，到触发器时判据已空 ⇒ 正常路径放行。
- `ssr_block_printed_delete`：单据表 BEFORE DELETE —— 按 TG_ARGV[0] 指定的
  单号列查 `print_logs.record_no`，已打印 ⇒ RAISE（R-0228 的 DB 层兜底；
  B1 打印即外发，号永不回收）。

⚠️ 与 0096 审计触发器共存：本模块全部 BEFORE、审计全部 AFTER，互不影响。
⚠️ 挂接范围刻意与**现有物理删除端点**对齐（shipments/orders 两张单据表）；
   其余单据表当前没有删除端点，不挂 print 守卫（表注释已写明主语义）。

迁移（0097）使用本模块的 SQL 文本，避免迁移内联一份、应用侧再抄一份。
"""
from typing import Dict, List

# ---------------------------------------------------------------------------
# 表注释（主语义归类；DEC-2 双轴：主语义 + 附加删除路径前提）
# ---------------------------------------------------------------------------
TABLE_COMMENTS: Dict[str, str] = {
    # ---- 停用 ----
    "materials": "删除语义=停用(is_active)。DEC-3：编码永不回收、不物理删；code 普通 UNIQUE。",
    "customers": "删除语义=停用(is_active)。DEC-3：编码永不回收、不物理删。",
    "suppliers": "删除语义=停用(is_active)。DEC-3：编码永不回收、不物理删。",
    "categories": "删除语义=停用(随合同级联消失，FK CASCADE)；合同存在期间不删行。",
    # ---- 作废 ----
    "supply_shipments": "删除语义=作废(voided_at，单向，B3 不复活)。附加路径=限制性物理删："
                        "未打印+无下游+空聚合(回退累加后)；已打印由触发器拦截。",
    "purchase_orders": "删除语义=作废(voided_at，单向，B3 不复活)。附加路径=限制性物理删："
                       "未打印+无下游+空聚合；已打印由触发器拦截。",
    "purchase_arrivals": "删除语义=作废(voided_at，单向)。当前无物理删端点。",
    "transfer_records": "删除语义=作废(voided_at，单向)。当前无物理删端点。",
    "supply_collections": "删除语义=作废(voided_at，单向)。当前无物理删端点。",
    "purchase_payments": "删除语义=作废(voided_at，单向)。当前无物理删端点。",
    "pricing_applies": "删除语义=作废(voided_at，单向)。当前无物理删端点。",
    "purchase_pricing_applies": "删除语义=作废(voided_at，单向)。当前无物理删端点。",
    # ---- 软删 ----
    "supply_items": "删除语义=软删(deleted_at)。前提(DEC-4)：累加列全0+无下游；物理删由触发器拦截。",
    "purchase_items": "删除语义=软删(deleted_at)。前提(DEC-4)：累加列全0+无下游；物理删由触发器拦截。",
    # ---- 限制性物理删 ----
    "supply_contracts": "删除语义=限制性物理删：无明细/无下游单据/未打印/无附件挂载才可删；"
                        "触发器兜底。不加 deleted_at（方案附录 A 裁决）。",
    "purchase_contracts": "删除语义=限制性物理删：无明细/无下游单据/未打印才可删；触发器兜底。",
    # ---- 现有规则 / 不删 ----
    "attachments": "删除语义=现有规则(本次不动)。",
    "library_tags": "删除语义=现有规则(本次不动)。",
    "audit_tx": "append-only，不删；保留策略另行处理。",
    "change_log": "append-only，不删；保留策略另行处理。",
    "print_logs": "append-only，不删；打印即外发(B1)的证据源。",
    "print_batches": "append-only，不删。",
    "number_allocations": "append-only 风格，不删；state(live/voided/recycled) 即编号语义真源。",
    # ---- 金额事件账（0098 / R-0235，DEC-1=D 金额侧）----
    "amount_events": "append-only 事件账，不删不改（写入方仅 DB 触发器）。telescoping "
                     "恒等式（backfill+ΣΔ==列）只证不漏记、不证列对，禁当金额校验。",
    # ---- 仓库管理（0106 / 2026-11-05）----
    "warehouses": "删除语义=停用(is_active)。有库存/单据/库位/流水的仓库不物理删（业务层 400）。",
    "warehouse_locations": "删除语义=停用(is_active)。有库存(qty!=0)或流水不物理删。",
    "stock_balances": "当前账，随过账更新；不删（清零保留行）。唯一性=两条部分唯一索引（有无库位各一条）。",
    # 0108（2026-11-06）：往来单位地址簿。删除语义 = 停用（is_active）；有单据引用时 RESTRICT。
    # ⚠️ 与迁移 0108 的 COMMENT ON TABLE 逐字一致（对象差分把表注释当对象比对）
    "party_addresses": "往来单位地址簿（客户/供应商多地址；互斥双 FK + 每主体一个默认地址）。2026-11-06 / 0108",
    "stock_moves": "append-only 库存流水，不删不改；库存变动的唯一证据源。",
    "wh_inbound_orders": "删除语义=作废(voided_at，单向)。已过账作废须写反向流水冲销，禁删流水。",
    "wh_inbound_items": "随单头 DELETE CASCADE；单头已过账时不可删单头。",
    "wh_outbound_orders": "删除语义=作废(voided_at，单向)。已过账作废回补库存并写反向流水。",
    "wh_outbound_items": "随单头 DELETE CASCADE；单头已过账时不可删单头。",
    "wh_transfer_orders": "删除语义=作废(voided_at，单向)。draft 可直接作废；shipped 先回补源仓；received 不可作废。",
    "wh_transfer_items": "随单头 DELETE CASCADE；成本在发出时锁定。",
    "wh_stocktake_orders": "删除语义=作废(voided_at，单向)。已调账(posted)不可作废，须反向盘点。",
    "wh_stocktake_items": "随单头 DELETE CASCADE；book_* 为启动时冻结的账面快照。",
}


# ---------------------------------------------------------------------------
# 触发器挂接配置
# ---------------------------------------------------------------------------
# 明细表 → 累加列（DEC-4「全 0 才可软删」的 DB 兜底；列清单与 models 对齐）
ITEM_ACC_COLUMNS: Dict[str, List[str]] = {
    "supply_items": ["delivered_qty", "arrived_qty", "sellable_qty", "transferred_qty", "priced_qty", "received_amount"],
    "purchase_items": ["ordered_qty", "arrived_qty", "priced_qty", "paid_amount"],
}

# 单据表 → 单号列（print_logs.record_no 查询键；范围与现有物理删端点对齐）
PRINT_GUARD_TABLES: Dict[str, str] = {
    "supply_shipments": "shipment_no",
    "purchase_orders": "order_no",
}

# 合同表 → 直接挂 contract_id 的下游表（应用端点级联先删下游、最后删合同）
CONTRACT_DOWNSTREAM: Dict[str, List[str]] = {
    "supply_contracts": [
        "supply_items", "supply_shipments", "supply_collections",
        "pricing_applies", "transfer_records",
    ],
    "purchase_contracts": [
        "purchase_items", "purchase_orders", "purchase_arrivals",
        "purchase_payments", "purchase_pricing_applies",
    ],
}

_GUARD_DDL = [
    # 1) 通用函数：明细脏删拦截（to_jsonb(OLD) 取列值，NUMERIC 归一后判零）
    """
    CREATE OR REPLACE FUNCTION ssr_block_dirty_delete() RETURNS trigger AS $$
    DECLARE
        col  text;
        val  numeric;
    BEGIN
        FOREACH col IN ARRAY TG_ARGV LOOP
            val := coalesce((to_jsonb(OLD) ->> col)::numeric, 0);
            IF abs(val) > 1e-9 THEN
                RAISE EXCEPTION '物理删除被拒绝：%.% 非零（%）。该表为软删语义（DEC-4），'
                                '累加列非 0 的行禁止物理删除，请走软删（deleted_at）。',
                                TG_TABLE_NAME, col, val;
            END IF;
        END LOOP;
        RETURN OLD;
    END;
    $$ LANGUAGE plpgsql;
    """,
    # 2) 通用函数：合同下游拦截（TG_ARGV = 下游表名，均须有 contract_id 列）
    """
    CREATE OR REPLACE FUNCTION ssr_block_parent_delete() RETURNS trigger AS $$
    DECLARE
        tbl text;
        n   bigint;
    BEGIN
        FOREACH tbl IN ARRAY TG_ARGV LOOP
            EXECUTE format(
                'SELECT count(*) FROM %I WHERE contract_id = $1', tbl)
                INTO n USING OLD.id;
            IF n > 0 THEN
                RAISE EXCEPTION '合同删除被拒绝：下游表 % 仍有 % 行（contract_id=%）。'
                                '请先清理下游数据（空聚合纠错前先作废/软删）。',
                                tbl, n, OLD.id;
            END IF;
        END LOOP;
        RETURN OLD;
    END;
    $$ LANGUAGE plpgsql;
    """,
    # 3) 通用函数：已打印单据拦截（TG_ARGV[0] = 本表单号列）
    """
    CREATE OR REPLACE FUNCTION ssr_block_printed_delete() RETURNS trigger AS $$
    DECLARE
        n bigint;
    BEGIN
        SELECT count(*) INTO n FROM print_logs
         WHERE record_no = (to_jsonb(OLD) ->> TG_ARGV[0]);
        IF n > 0 THEN
            RAISE EXCEPTION '已打印单据禁止删除（B1 打印即外发，号永不回收）：'
                            '%=% 命中 % 条打印日志。请走作废（voided_at）。',
                            TG_ARGV[0], to_jsonb(OLD) ->> TG_ARGV[0], n;
        END IF;
        RETURN OLD;
    END;
    $$ LANGUAGE plpgsql;
    """,
]


def _trigger_sqls() -> List[str]:
    """按配置生成全部触发器语句（幂等）。

    ⚠️ 每条字符串必须**只含一条**语句：asyncpg（多语句会被拒，见 0097 首跑实测）。
    """
    out: List[str] = []
    for tbl, cols in ITEM_ACC_COLUMNS.items():
        args = ", ".join(f"'{c}'" for c in cols)
        out.append(f"DROP TRIGGER IF EXISTS trg_block_dirty_delete ON {tbl}")
        out.append(
            f"CREATE TRIGGER trg_block_dirty_delete BEFORE DELETE ON {tbl}\n"
            f" FOR EACH ROW EXECUTE FUNCTION ssr_block_dirty_delete({args});"
        )
    for tbl, no_col in PRINT_GUARD_TABLES.items():
        out.append(f"DROP TRIGGER IF EXISTS trg_block_printed_delete ON {tbl}")
        out.append(
            f"CREATE TRIGGER trg_block_printed_delete BEFORE DELETE ON {tbl}\n"
            f" FOR EACH ROW EXECUTE FUNCTION ssr_block_printed_delete('{no_col}');"
        )
    for tbl, children in CONTRACT_DOWNSTREAM.items():
        args = ", ".join(f"'{c}'" for c in children)
        out.append(f"DROP TRIGGER IF EXISTS trg_block_parent_delete ON {tbl}")
        out.append(
            f"CREATE TRIGGER trg_block_parent_delete BEFORE DELETE ON {tbl}\n"
            f" FOR EACH ROW EXECUTE FUNCTION ssr_block_parent_delete({args});"
        )
    return out


def guard_sqls() -> List[str]:
    """函数 DDL + 触发器 DDL（迁移使用；逐条执行，均幂等）。"""
    return _GUARD_DDL + _trigger_sqls()


def comment_sqls() -> List[str]:
    """表注释语句（迁移使用；COMMENT 天然幂等）。

    ⚠️ 每条**自带存在性判断**（`DO` + `to_regclass`）：TABLE_COMMENTS 是**全局**真源，
    后续迁移新增的表会被**早先**迁移里的全量调用撞上「表不存在」（2026-10-30
    0097→0098 链首跑实锤：0097 试图 COMMENT 尚未创建的 amount_events）。
    迁移不可回头改 ⇒ 把判断放进 SQL 本身，今后往真源加表**不需要动任何旧迁移**。
    每条仍是**单语句**（asyncpg 拒多语句）；注释文本走 `$cmt$…$cmt$` 美元引用，
    表内单引号只需按 COMMENT 字面量加倍一次。
    """
    out: List[str] = []
    for tbl, c in sorted(TABLE_COMMENTS.items()):
        lit = c.replace(chr(39), chr(39) * 2)
        out.append(
            "DO $do$ BEGIN "
            f"IF to_regclass('public.{tbl}') IS NOT NULL THEN "
            f"EXECUTE $cmt$COMMENT ON TABLE {tbl} IS '{lit}'$cmt$; "
            "END IF; END $do$"
        )
    return out
