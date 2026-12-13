"""PostgreSQL schema 优化迁移脚本（sunshinerose）—— 🔴 **已归档，请勿再运行**

> ## ⛔ 本脚本是 2026-08 的**一次性历史迁移**，其职责已全部完成
>
> **2026-10-03 实测（dev 库）**：下面四件事**全部已落地，残留为 0**
>
> | 项 | 实测残留 | 脚本原目标 |
> |---|---|---|
> | 仍是 `json` 的列 | **0** | 2 列转 jsonb |
> | 仍是 `timestamp without time zone` 的列 | **0** | 18 列转 timestamptz |
> | 仍是 `double precision` 的列 | **0** | 32 列转 numeric |
> | `ON DELETE CASCADE` 的外键 | **34 个** | 23 个（已超额） |
>
> **schema 的唯一真源是 `migrations/versions/`（Alembic）**
> —— 15 个迁移文件已在管 `jsonb` / `timestamptz` / `NUMERIC`。
> ⇒ 将来若还需要改 schema，**写新迁移**，不要跑本脚本。
>
> ### 为什么是「归档」而不是「加护栏」
>
> 审计 medium #39 指出本脚本 32 条 `ALTER`（含 FK `NO ACTION`→`CASCADE`）
> **无 dry-run、无库名护栏**。看似该补护栏，但**补了反而更危险**：
>
> - 护栏（dry-run 开关 + 库名校验）**降低了误操作的代价**，
>   客观上**提高了「有人再跑一次」的概率**；
> - 而「再跑一次」在今天**没有正确性收益**（全部 `[SKIP] 已是目标类型`），
>   却有真实风险：它会按 `PG_DSN` 指向的库**批量 ALTER**——
>   若有人配错 DSN 指到生产库，即便幂等也仍是无人期望的一次全表重写。
>
> ⇒ 结论：**降低「它看起来还能用」的程度，比降低「运行它」的风险更有效**。
> ⇒ 残留数由 `tests/api/test_p6_schema_archival.py` 钉住为 0（哪天有人真需要再转，守卫会红）。

原用途（历史留档）：把正在运行的 PG 库 schema 对齐到优化后的 `app/models/`：

1. JSON -> JSONB                     （2 列）
2. timestamp -> timestamptz          （18 列）
3. double precision -> numeric(p,s)  （32 列：金额 14,2 / 数量 14,4 / 单价 14,2 / 税率 6,4）
4. 23 个从属子表外键 -> ON DELETE CASCADE（主数据/审计外键保持 NO ACTION）

特性（**当时**的）：
- 执行前用 pg_dump 全量备份（找不到 pg_dump 客户端则跳过并告警）
- 所有 DDL 在**同一个事务**内执行，任意一步抛错即 ROLLBACK，绝不部分生效
- 每条 ALTER 前先查 information_schema 确认「当前类型 != 目标类型」，幂等可重复执行
- 提交后重新连库做一轮自检并打印结果

⚠️ **无 dry-run、无库名护栏**（审计 #39）—— 故本脚本不应再被执行。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import shutil
import subprocess
import sys
import traceback
from typing import Dict, List, Optional, Tuple

try:
    import asyncpg
except ImportError:  # pragma: no cover
    print("[FATAL] 缺少 asyncpg，请先 pip install asyncpg")
    sys.exit(1)


# --------------------------------------------------------------------------
# 连接配置
# --------------------------------------------------------------------------
DSN: str = os.environ.get(
    "PG_DSN", "postgresql://ssr@localhost:5432/sunshinerose"
)
PG_HOST: str = os.environ.get("PGHOST", "localhost")
PG_PORT: str = os.environ.get("PGPORT", "5432")
PG_USER: str = os.environ.get("PGUSER", "ssr")
PG_PASSWORD: str = os.environ.get("PGPASSWORD", "")
PG_DB: str = os.environ.get("PGDATABASE", "sunshinerose")
BACKUP_DIR: str = os.environ.get("BACKUP_DIR", os.path.expanduser("~"))


# --------------------------------------------------------------------------
# 目标 schema 定义
# --------------------------------------------------------------------------
# (table, column)
JSONB_COLUMNS: List[Tuple[str, str]] = [
    ("pricing_applies", "items"),
    ("purchase_pricing_applies", "items"),
]

# (table, column)
TIMESTAMPTZ_COLUMNS: List[Tuple[str, str]] = [
    ("users", "created_at"),
    ("customers", "created_at"),
    ("suppliers", "created_at"),
    ("materials", "created_at"),
    ("supply_contracts", "created_at"),
    ("supply_qty_adjustments", "adjusted_at"),
    ("pricing_applies", "created_at"),
    ("purchase_contracts", "created_at"),
    ("purchase_qty_adjustments", "adjusted_at"),
    ("purchase_pricing_applies", "created_at"),
    ("supply_shipments", "created_at"),
    ("transfer_records", "created_at"),
    ("purchase_arrivals", "created_at"),
    ("purchase_orders", "created_at"),
    ("supply_collections", "created_at"),
    ("purchase_payments", "created_at"),
    ("supply_demand_matches", "created_at"),
    ("payment_matches", "created_at"),
]

# (table, column, precision, scale)
NUMERIC_COLUMNS: List[Tuple[str, str, int, int]] = [
    # ---- 金额 numeric(14,2) ----
    ("pricing_applies", "amount_no_tax", 14, 2),
    ("pricing_applies", "amount_with_tax", 14, 2),
    ("purchase_pricing_applies", "amount_no_tax", 14, 2),
    ("purchase_pricing_applies", "amount_with_tax", 14, 2),
    ("payment_matches", "matched_amount", 14, 2),
    ("purchase_items", "paid_amount", 14, 2),
    ("purchase_payments", "amount", 14, 2),
    ("supply_collections", "amount", 14, 2),
    # ---- 数量 numeric(14,4) ----
    ("purchase_arrivals", "qty", 14, 4),
    ("purchase_orders", "qty", 14, 4),
    ("supply_shipments", "qty", 14, 4),
    ("transfer_records", "qty", 14, 4),
    ("supply_demand_matches", "supply_qty", 14, 4),
    ("supply_demand_matches", "purchase_qty", 14, 4),
    ("supply_qty_adjustments", "old_qty", 14, 4),
    ("supply_qty_adjustments", "new_qty", 14, 4),
    ("purchase_qty_adjustments", "old_qty", 14, 4),
    ("purchase_qty_adjustments", "new_qty", 14, 4),
    ("supply_items", "arrived_qty", 14, 4),
    ("supply_items", "delivered_qty", 14, 4),
    ("supply_items", "planned_qty", 14, 4),
    ("supply_items", "priced_qty", 14, 4),
    ("supply_items", "transferred_qty", 14, 4),
    ("purchase_items", "arrived_qty", 14, 4),
    ("purchase_items", "ordered_qty", 14, 4),
    ("purchase_items", "planned_qty", 14, 4),
    ("purchase_items", "priced_qty", 14, 4),
    # ---- 单价 numeric(14,2) ----
    ("supply_items", "unit_price", 14, 2),
    ("purchase_items", "unit_price", 14, 2),
    # ---- 税率 numeric(6,4) ----
    ("supply_contracts", "tax_rate", 6, 4),
    ("purchase_contracts", "tax_rate", 6, 4),
    ("supply_items", "tax_rate", 6, 4),
    ("purchase_items", "tax_rate", 6, 4),
]

# (constraint_name, table, column, ref_table, ref_column)
CASCADE_FKS: List[Tuple[str, str, str, str, str]] = [
    ("payment_matches_collection_id_fkey", "payment_matches", "collection_id",
     "supply_collections", "id"),
    ("payment_matches_payment_id_fkey", "payment_matches", "payment_id",
     "purchase_payments", "id"),
    ("pricing_applies_contract_id_fkey", "pricing_applies", "contract_id",
     "supply_contracts", "id"),
    ("purchase_arrivals_contract_id_fkey", "purchase_arrivals", "contract_id",
     "purchase_contracts", "id"),
    ("purchase_arrivals_item_id_fkey", "purchase_arrivals", "item_id",
     "purchase_items", "id"),
    ("purchase_items_contract_id_fkey", "purchase_items", "contract_id",
     "purchase_contracts", "id"),
    ("purchase_orders_contract_id_fkey", "purchase_orders", "contract_id",
     "purchase_contracts", "id"),
    ("purchase_orders_item_id_fkey", "purchase_orders", "item_id",
     "purchase_items", "id"),
    ("purchase_payments_contract_id_fkey", "purchase_payments", "contract_id",
     "purchase_contracts", "id"),
    ("purchase_payments_purchase_item_id_fkey", "purchase_payments", "purchase_item_id",
     "purchase_items", "id"),
    ("purchase_pricing_applies_contract_id_fkey", "purchase_pricing_applies", "contract_id",
     "purchase_contracts", "id"),
    ("purchase_qty_adjustments_item_id_fkey", "purchase_qty_adjustments", "item_id",
     "purchase_items", "id"),
    ("supply_collections_contract_id_fkey", "supply_collections", "contract_id",
     "supply_contracts", "id"),
    ("supply_demand_matches_purchase_item_id_fkey", "supply_demand_matches", "purchase_item_id",
     "purchase_items", "id"),
    ("supply_demand_matches_supply_item_id_fkey", "supply_demand_matches", "supply_item_id",
     "supply_items", "id"),
    ("supply_items_contract_id_fkey", "supply_items", "contract_id",
     "supply_contracts", "id"),
    ("supply_qty_adjustments_item_id_fkey", "supply_qty_adjustments", "item_id",
     "supply_items", "id"),
    ("supply_shipments_contract_id_fkey", "supply_shipments", "contract_id",
     "supply_contracts", "id"),
    ("supply_shipments_item_id_fkey", "supply_shipments", "item_id",
     "supply_items", "id"),
    ("transfer_records_contract_id_fkey", "transfer_records", "contract_id",
     "supply_contracts", "id"),
    ("transfer_records_shipment_id_fkey", "transfer_records", "shipment_id",
     "supply_shipments", "id"),
    # ⚠️ 已移除 role_permissions 的两个外键：roles / permissions / role_permissions
    #    三张表连同 users.role_id 列已在 app/database.py 的去角色化迁移中删除，
    #    权限改为直接落在 users.permissions（JSONB）上，不再有中间表可级联。
]


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------
def log(msg: str = "") -> None:
    """打印并立即 flush，便于后台执行时实时看到进度。"""
    print(msg, flush=True)


def section(title: str) -> None:
    log("")
    log("=" * 78)
    log(f"  {title}")
    log("=" * 78)


def find_pg_dump() -> Optional[str]:
    """定位 pg_dump 可执行文件；找不到返回 None。

    查找顺序：环境变量 PG_DUMP -> PATH -> 各盘常见 PostgreSQL/pgAdmin 安装目录。
    本机实测安装在非默认盘符（E:\\Program Files\\x64\\PostgreSQL\\18\\bin），
    故这里对多个盘符与目录布局做兜底扫描。
    """
    env_exe = os.environ.get("PG_DUMP")
    if env_exe and os.path.isfile(env_exe):
        return env_exe

    found = shutil.which("pg_dump")
    if found:
        return found

    # 各盘 + 常见目录布局兜底扫描
    bases: List[str] = []
    for drive in ("C:", "D:", "E:", "F:", "W:"):
        bases.extend([
            rf"{drive}\Program Files\PostgreSQL",
            rf"{drive}\Program Files (x86)\PostgreSQL",
            rf"{drive}\Program Files\x64\PostgreSQL",
            rf"{drive}\PostgreSQL",
        ])

    candidates: List[str] = []
    for base in bases:
        if not os.path.isdir(base):
            continue
        try:
            versions = sorted(os.listdir(base), reverse=True)
        except OSError:
            continue
        for ver in versions:
            exe = os.path.join(base, ver, "bin", "pg_dump.exe")
            if os.path.isfile(exe):
                candidates.append(exe)
    if candidates:
        return candidates[0]

    # 最后兜底：pgAdmin 自带的 runtime
    for drive in ("C:", "D:", "E:", "F:", "W:"):
        exe = rf"{drive}\Program Files\x64\pgAdmin 4\runtime\pg_dump.exe"
        if os.path.isfile(exe):
            return exe
        exe = rf"{drive}\Program Files\pgAdmin 4\runtime\pg_dump.exe"
        if os.path.isfile(exe):
            return exe
    return None


def run_backup() -> Optional[str]:
    """用 pg_dump 全量备份数据库，返回备份文件路径；失败/无客户端返回 None。"""
    section("STEP 1 / 备份（pg_dump）")
    exe = find_pg_dump()
    if not exe:
        log("[WARN] 未找到 pg_dump 客户端（PATH 与常见安装目录均未命中），跳过备份。")
        return None
    log(f"[INFO] pg_dump = {exe}")

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(BACKUP_DIR, f"sunshinerose_optimize_backup_{stamp}.sql")
    os.makedirs(BACKUP_DIR, exist_ok=True)

    env = dict(os.environ)
    env["PGPASSWORD"] = PG_PASSWORD
    cmd = [
        exe, "-h", PG_HOST, "-p", PG_PORT, "-U", PG_USER,
        "-d", PG_DB, "--no-owner", "--no-privileges",
        "-f", out_path,
    ]
    log(f"[INFO] 执行: {' '.join(cmd)}")
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        log(f"[ERROR] pg_dump 失败 (returncode={proc.returncode})")
        log(f"[ERROR] stdout: {proc.stdout}")
        log(f"[ERROR] stderr: {proc.stderr}")
        return None
    size = os.path.getsize(out_path) if os.path.exists(out_path) else 0
    log(f"[OK] 备份完成: {out_path}  ({size:,} bytes)")
    return out_path


async def fetch_column_types(conn: "asyncpg.Connection") -> Dict[Tuple[str, str], dict]:
    """一次性拉取 public schema 所有列的类型信息，key=(table, column)。"""
    rows = await conn.fetch(
        """
        SELECT table_name, column_name, data_type, udt_name,
               numeric_precision, numeric_scale
        FROM information_schema.columns
        WHERE table_schema = 'public'
        """
    )
    return {
        (r["table_name"], r["column_name"]): dict(r)
        for r in rows
    }


async def fetch_fk_rules(conn: "asyncpg.Connection") -> Dict[str, dict]:
    """拉取所有外键约束的 delete_rule 与所在表，key=constraint_name。"""
    rows = await conn.fetch(
        """
        SELECT c.conname            AS constraint_name,
               rel.relname          AS table_name,
               CASE c.confdeltype
                   WHEN 'a' THEN 'NO ACTION'
                   WHEN 'r' THEN 'RESTRICT'
                   WHEN 'c' THEN 'CASCADE'
                   WHEN 'n' THEN 'SET NULL'
                   WHEN 'd' THEN 'SET DEFAULT'
               END                  AS delete_rule
        FROM pg_constraint c
        JOIN pg_class rel ON rel.oid = c.conrelid
        JOIN pg_namespace ns ON ns.oid = rel.relnamespace
        WHERE c.contype = 'f' AND ns.nspname = 'public'
        """
    )
    return {r["constraint_name"]: dict(r) for r in rows}


# --------------------------------------------------------------------------
# 迁移主体
# --------------------------------------------------------------------------
async def migrate() -> Tuple[bool, List[str]]:
    """执行全部 DDL（单事务）。返回 (是否成功, 差异/告警列表)。"""
    section("STEP 2 / 迁移 DDL（单事务）")
    warnings: List[str] = []
    conn = await asyncpg.connect(DSN)
    try:
        tz = await conn.fetchval("SHOW timezone")
        ver = await conn.fetchval("SELECT version()")
        log(f"[INFO] server timezone = {tz}")
        log(f"[INFO] {ver}")

        cols = await fetch_column_types(conn)
        fks = await fetch_fk_rules(conn)

        # 逐项比对，收集真正需要执行的 DDL --------------------------------
        ddl: List[Tuple[str, str]] = []  # (描述, SQL)

        # ① JSON -> JSONB
        for table, col in JSONB_COLUMNS:
            info = cols.get((table, col))
            if info is None:
                warnings.append(f"[MISSING] 库中不存在列 {table}.{col}（jsonb 目标），跳过")
                continue
            if info["data_type"] == "jsonb":
                log(f"[SKIP] {table}.{col} 已是 jsonb")
                continue
            ddl.append((
                f"{table}.{col}: {info['data_type']} -> jsonb",
                f'ALTER TABLE "{table}" ALTER COLUMN "{col}" TYPE jsonb USING "{col}"::jsonb;',
            ))

        # ② timestamp -> timestamptz
        for table, col in TIMESTAMPTZ_COLUMNS:
            info = cols.get((table, col))
            if info is None:
                warnings.append(f"[MISSING] 库中不存在列 {table}.{col}（timestamptz 目标），跳过")
                continue
            if info["data_type"] == "timestamp with time zone":
                log(f"[SKIP] {table}.{col} 已是 timestamptz")
                continue
            ddl.append((
                f"{table}.{col}: {info['data_type']} -> timestamptz",
                f'ALTER TABLE "{table}" ALTER COLUMN "{col}" TYPE timestamptz '
                f"USING \"{col}\" AT TIME ZONE 'UTC';",
            ))

        # ③ float -> numeric(p,s)
        for table, col, prec, scale in NUMERIC_COLUMNS:
            info = cols.get((table, col))
            if info is None:
                warnings.append(
                    f"[MISSING] 库中不存在列 {table}.{col}（numeric({prec},{scale}) 目标），跳过"
                )
                continue
            already = (
                info["data_type"] == "numeric"
                and info["numeric_precision"] == prec
                and info["numeric_scale"] == scale
            )
            if already:
                log(f"[SKIP] {table}.{col} 已是 numeric({prec},{scale})")
                continue
            cur = info["data_type"]
            if cur == "numeric":
                cur = f"numeric({info['numeric_precision']},{info['numeric_scale']})"
            ddl.append((
                f"{table}.{col}: {cur} -> numeric({prec},{scale})",
                f'ALTER TABLE "{table}" ALTER COLUMN "{col}" TYPE numeric({prec},{scale}) '
                f'USING "{col}"::numeric({prec},{scale});',
            ))

        # ④ FK -> ON DELETE CASCADE
        for name, table, col, ref_table, ref_col in CASCADE_FKS:
            info = fks.get(name)
            if info is None:
                warnings.append(f"[MISSING] 库中不存在外键约束 {name}（{table}.{col}），跳过")
                continue
            if info["table_name"] != table:
                warnings.append(
                    f"[MISMATCH] 约束 {name} 实际在表 {info['table_name']}，"
                    f"预期 {table}；仍按实际表处理"
                )
            actual_table = info["table_name"]
            if info["delete_rule"] == "CASCADE":
                log(f"[SKIP] {name} 已是 ON DELETE CASCADE")
                continue
            ddl.append((
                f"FK {name} ({actual_table}.{col} -> {ref_table}.{ref_col}): "
                f"{info['delete_rule']} -> CASCADE",
                f'ALTER TABLE "{actual_table}" DROP CONSTRAINT "{name}"; '
                f'ALTER TABLE "{actual_table}" ADD CONSTRAINT "{name}" '
                f'FOREIGN KEY ("{col}") REFERENCES "{ref_table}"("{ref_col}") ON DELETE CASCADE;',
            ))

        log("")
        log(f"[INFO] 待执行 DDL 语句组：{len(ddl)} 条")
        if not ddl:
            log("[OK] schema 已经是目标状态，无需变更（幂等空跑）。")
            return True, warnings

        # 单事务执行 -------------------------------------------------------
        try:
            async with conn.transaction():
                # 避免个别语句被长事务卡死太久
                await conn.execute("SET LOCAL lock_timeout = '30s'")
                await conn.execute("SET LOCAL statement_timeout = '300s'")
                for idx, (desc, sql) in enumerate(ddl, 1):
                    log(f"  [{idx:>3}/{len(ddl)}] {desc}")
                    await conn.execute(sql)
            log("")
            log(f"[OK] 事务已提交，{len(ddl)} 条 DDL 全部生效。")
            return True, warnings
        except Exception as exc:  # noqa: BLE001 - 需要打印完整错误后退出
            log("")
            log("[FATAL] DDL 执行失败，事务已 ROLLBACK，数据库未发生任何变更。")
            log(f"[FATAL] {type(exc).__name__}: {exc}")
            log(traceback.format_exc())
            return False, warnings
    finally:
        await conn.close()


# --------------------------------------------------------------------------
# 自检
# --------------------------------------------------------------------------
async def verify() -> bool:
    """重新连库逐项确认目标 schema 已生效。"""
    section("STEP 3 / 自检（重新连库 introspection）")
    conn = await asyncpg.connect(DSN)
    ok = True
    try:
        cols = await fetch_column_types(conn)
        fks = await fetch_fk_rules(conn)

        log("--- ① JSONB ---")
        for table, col in JSONB_COLUMNS:
            info = cols.get((table, col))
            actual = info["data_type"] if info else "<缺失>"
            good = actual == "jsonb"
            ok &= good
            log(f"  {'OK ' if good else 'BAD'}  {table}.{col} = {actual}")

        log("--- ② TIMESTAMPTZ ---")
        bad_ts = 0
        for table, col in TIMESTAMPTZ_COLUMNS:
            info = cols.get((table, col))
            actual = info["data_type"] if info else "<缺失>"
            good = actual == "timestamp with time zone"
            if not good:
                bad_ts += 1
                ok = False
                log(f"  BAD  {table}.{col} = {actual}")
        log(f"  {len(TIMESTAMPTZ_COLUMNS) - bad_ts}/{len(TIMESTAMPTZ_COLUMNS)} 列已是 timestamptz")

        log("--- ③ NUMERIC ---")
        bad_num = 0
        for table, col, prec, scale in NUMERIC_COLUMNS:
            info = cols.get((table, col))
            if info is None:
                actual = "<缺失>"
                good = False
            else:
                actual = info["data_type"]
                if actual == "numeric":
                    actual = f"numeric({info['numeric_precision']},{info['numeric_scale']})"
                good = (
                    info["data_type"] == "numeric"
                    and info["numeric_precision"] == prec
                    and info["numeric_scale"] == scale
                )
            if not good:
                bad_num += 1
                ok = False
                log(f"  BAD  {table}.{col} = {actual} (期望 numeric({prec},{scale}))")
        log(f"  {len(NUMERIC_COLUMNS) - bad_num}/{len(NUMERIC_COLUMNS)} 列已是目标 numeric 精度")

        log("--- ④ FK ON DELETE CASCADE ---")
        bad_fk = 0
        for name, table, col, _rt, _rc in CASCADE_FKS:
            info = fks.get(name)
            rule = info["delete_rule"] if info else "<缺失>"
            good = rule == "CASCADE"
            if not good:
                bad_fk += 1
                ok = False
                log(f"  BAD  {name} ({table}.{col}) delete_rule={rule}")
        log(f"  {len(CASCADE_FKS) - bad_fk}/{len(CASCADE_FKS)} 个外键 delete_rule=CASCADE")

        log("--- ⑤ 应保持 NO ACTION 的主数据/审计外键 ---")
        protected = [
            "supply_contracts_customer_id_fkey", "purchase_contracts_supplier_id_fkey",
            "supply_items_material_id_fkey", "purchase_items_material_id_fkey",
            # users_role_id_fkey 已随 users.role_id 列一并删除（去角色化）。
            "payment_matches_created_by_fkey", "pricing_applies_created_by_fkey",
            "purchase_contracts_created_by_fkey", "purchase_pricing_applies_created_by_fkey",
            "supply_contracts_created_by_fkey", "supply_demand_matches_created_by_fkey",
            "purchase_qty_adjustments_adjusted_by_fkey",
            "supply_qty_adjustments_adjusted_by_fkey",
        ]
        for name in protected:
            info = fks.get(name)
            rule = info["delete_rule"] if info else "<缺失>"
            good = rule == "NO ACTION"
            if not good:
                ok = False
            log(f"  {'OK ' if good else 'BAD'}  {name} delete_rule={rule}")

        # 额外：库里是否还残留未覆盖的 double precision 列
        leftovers = [
            f"{t}.{c}" for (t, c), i in sorted(cols.items())
            if i["data_type"] == "double precision"
        ]
        log("--- ⑥ 残留 double precision 列 ---")
        log(f"  {leftovers if leftovers else '无'}")

        # ⑦ 去角色化：三张角色表 + users.role_id 必须已消失，users.permissions 必须已就位。
        log("--- ⑦ 去角色化（用户直连权限）---")
        legacy = await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() "
            "AND table_name IN ('roles', 'permissions', 'role_permissions')"
        )
        if legacy:
            ok = False
            log(f"  BAD  角色中间层残留表: {sorted(r['table_name'] for r in legacy)}")
        else:
            log("  OK   roles / permissions / role_permissions 三表已删除")

        perm_col = await conn.fetchrow(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = current_schema() "
            "AND table_name = 'users' AND column_name = 'permissions'"
        )
        if not perm_col:
            ok = False
            log("  BAD  users.permissions 列不存在")
        elif perm_col["data_type"] != "jsonb" or perm_col["is_nullable"] != "NO":
            ok = False
            log(f"  BAD  users.permissions 类型/可空性异常: "
                f"{perm_col['data_type']} nullable={perm_col['is_nullable']}")
        else:
            log(f"  OK   users.permissions jsonb NOT NULL default={perm_col['column_default']}")

        role_id_col = await conn.fetchrow(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = 'users' AND column_name = 'role_id'"
        )
        if role_id_col:
            ok = False
            log("  BAD  users.role_id 列仍然存在（迁移未完成）")
        else:
            log("  OK   users.role_id 列已删除")

        return ok
    finally:
        await conn.close()


async def main() -> int:
    # 🔴 已归档（2026-10-03）：**执行即拒**。理由见模块 docstring。
    #   这里不只靠「注释劝退」—— 注释对赶时间的人无效，而本脚本会按 PG_DSN
    #   批量 ALTER（32 列 + 23 个 FK）。DANGEROUS=true 是**显式越过归档**的逃生门，
    #   留给「拿到一份未优化过的老库、需要复刻那次迁移」的场合。
    if os.environ.get("SSR_SCHEMA_MIGRATION_UNARCHIVED", "") != "1":
        print(
            "[FATAL] 本脚本已于 2026-10-03 **归档**：它要做的四件事在实测库里残留均为 0，\n"
            "        schema 真源是 migrations/versions/（Alembic）。\n"
            "        继续执行会按 PG_DSN 指向的库**批量 ALTER**（32 列 + 23 个外键），\n"
            "        而今天没有任何正确性收益。\n"
            "        需要改 schema ⇒ 写新 Alembic 迁移。\n"
            "        确实要对一份未优化老库复刻这次迁移 ⇒ 显式设 "
            "SSR_SCHEMA_MIGRATION_UNARCHIVED=1。",
            file=sys.stderr,
        )
        return 2
    print(
        "[WARN] 已显式越过归档门（SSR_SCHEMA_MIGRATION_UNARCHIVED=1）\n"
        "       正在对 PG_DSN 指向的库执行批量 ALTER —— 请确认那不是生产库。",
        file=sys.stderr,
    )
    section("sunshinerose PostgreSQL schema 优化迁移")
    log(f"目标库: {PG_DB} @ {PG_HOST}:{PG_PORT}  用户: {PG_USER}")

    backup_path = run_backup()

    success, warnings = await migrate()
    if not success:
        section("结果")
        log("[FAIL] 迁移失败，已回滚。")
        if backup_path:
            log(f"[INFO] 备份文件仍可用: {backup_path}")
        return 2

    verified = await verify()

    section("结果")
    log(f"备份文件      : {backup_path or '（未生成，pg_dump 不可用）'}")
    log(f"迁移事务      : 成功提交")
    log(f"自检          : {'全部通过' if verified else '存在未通过项（见上）'}")
    if warnings:
        log("库结构差异告警：")
        for w in warnings:
            log(f"  {w}")
    else:
        log("库结构差异告警：无（真实库列/约束与预期清单完全一致）")
    return 0 if verified else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
