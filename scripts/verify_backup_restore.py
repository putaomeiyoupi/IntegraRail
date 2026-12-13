"""回滚预案验证器：在本机**真跑** backup_db.py / restore_db.py，验证备份 → 恢复链路可用。

用途：发布前 / 定期演练「上线失败要回滚」这条路径 —— 避免等到真出事当天才发现备份或恢复是坏的
（本脚本首跑即查出 `restore_db.py` 的三处必现缺陷，见其文件头说明）。

它做什么（全自动，无需手工建库）：
    建临时库 → 建 schema（**只需 `alembic upgrade head` 一步**）
    → 对源库做只读导出 → 恢复到临时库
    → 比对：逐表行数、全表内容指纹（列名有序拼接取 md5）；不一致时进一步定位到**具体列**
    → 清理（DROP 临时库 + 删备份目录）

⚠️ 为什么建 schema **只需一步**（2026-09-25 独立实测更正，`R-0113`）：
    本脚本初版写的是「alembic + `init_db()` 两步」，理由记作「DDL 双真源 —— `create_all`
    不给已存在的表加列」。**该归因经独立实测已证伪**，故删去第二步：
      · 全新空库**只跑** `alembic upgrade head` ⇒ 与 dev 库结构 + 种子**完全等价**
        （50 表 / 510 列 / 24 触发器 / 185 索引 / 3 扩展 / head 版本号，逐项相同；
        `numbering_templates` 13 行与 `permission_templates` 4 行两路也都齐）；
      · 在**该库上再跑** `init_db()` ⇒ schema 与种子**零变化**（rc=0、stdout 0 行）
        ⇒ `init_db` 对「由 alembic 管理的库」是 no-op。
    `init_db` 的定位曾是「从未走迁移的历史库」的自愈兜底，不是「建库的第二步」。
    ⚠️ 2026-11-09 该函数已整体删除 —— 建库唯一路径就是 `alembic upgrade head`，
    「建库要把两处 DDL 拼起来」这一错误认知从此没有代码载体。

用法：
    .venv/Scripts/python.exe scripts/verify_backup_restore.py
    # 连接串与备份目录取自 .env / 环境变量 DATABASE_URL（源库）；临时库名固定为 ssr_rb_verify

🔴 安全设计：
    · `restore_db.py` 会 **TRUNCATE 目标库所有表** ⇒ 目标**必须**是新建的临时库；本脚本在连库前
      做**硬断言**（目标库名必须等于临时库名、且不等于源库名），不满足直接退出。
    · 对源库**只做只读导出**（`backup_db.py` 本身只读）。
    · 临时库以 `DROP DATABASE ... WITH (FORCE)` 创建与回收。

判据强度说明（为什么不止比行数）：
    「行数一致」挡不住**同类型列错位**（如两个 text 列互换后行数依然相等）。故加**内容指纹**
    ——按**列名排序**后把整行拼串、整表聚合取 md5 ⇒ 目标库列序与源库不同也不影响判定。
    ⚠️ 这里必须按**列名**排序而非各库自己的列序：实测源库与「新建库」有 3 张表列序不同，
    用各自的列序拼串会产生**假红**（本脚本首版即如此，已修）。
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit, urlunsplit

import asyncpg
from dotenv import dotenv_values

ROOT = pathlib.Path(__file__).resolve().parents[1]
PY = sys.executable                       # 本脚本已由目标解释器运行 ⇒ 直接复用
TMP_DB = "ssr_rb_verify"
BK = pathlib.Path(tempfile.gettempdir()) / "ssr_rb_verify_bk"

_env = dotenv_values(ROOT / ".env")
# ⚠️ 两种形态都要留：
#   · alembic / SQLAlchemy 需要带 `+asyncpg`（env.py 注入 settings.database_url，
#     去掉驱动后缀会退回 psycopg2 ⇒ ModuleNotFoundError: No module named 'psycopg2'）
#   · backup_db.py / restore_db.py 直接把 DSN 交给 asyncpg，**不能**带驱动后缀
DEV_DSN_SQLA = os.environ.get("DATABASE_URL") or _env.get("DATABASE_URL")
if not DEV_DSN_SQLA:
    sys.exit("ERROR: 未取到 DATABASE_URL（.env 与环境变量都没有）")
DEV_DSN = DEV_DSN_SQLA.replace("+asyncpg", "")


def with_db(dsn: str, db: str) -> str:
    sp = urlsplit(dsn)
    return urlunsplit((sp.scheme, sp.netloc, "/" + db, "", ""))


def db_of(dsn: str) -> str:
    return urlsplit(dsn).path.lstrip("/")


DEV_DB = db_of(DEV_DSN)
ADMIN_DSN = with_db(DEV_DSN, "postgres")
TMP_DSN = with_db(DEV_DSN, TMP_DB)
TMP_DSN_SQLA = with_db(DEV_DSN_SQLA, TMP_DB)

# 🔴 硬断言 —— 本脚本最重要的一行：绝不让 restore 落到源库上
assert db_of(TMP_DSN) == TMP_DB, "临时 DSN 的库名不对"
assert db_of(TMP_DSN) != DEV_DB, f"临时库与源库同名（{DEV_DB}），拒绝执行"

print(f"[配置] 源库 = {DEV_DB}（只读导出）")
print(f"[配置] 临时库 = {TMP_DB}（restore 目标）")
print(f"[配置] 备份目录 = {BK}")
print()


async def admin_exec(sql: str) -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


async def columns_of(dsn: str) -> dict[str, list[str]]:
    """每张表的列名，按 attnum 序（与 `SELECT *` / COPY 的顺序一致）。"""
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT c.relname AS t, a.attname AS col FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname='public' AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped "
            "ORDER BY c.relname, a.attnum")
        out: dict[str, list[str]] = {}
        for r in rows:
            out.setdefault(r["t"], []).append(r["col"])
        return out
    finally:
        await conn.close()


async def col_fingerprints(dsn: str, t: str, cols: list[str]) -> dict[str, str]:
    """逐列指纹 —— 指纹不一致时用来定位「哪一列不同」。"""
    conn = await asyncpg.connect(dsn)
    try:
        out: dict[str, str] = {}
        for c in cols:
            sql = (f'SELECT md5(coalesce(string_agg(r, chr(29) ORDER BY r), \'\')) FROM '
                   f'(SELECT coalesce("{c}"::text, chr(30)) AS r FROM "{t}") s')
            out[c] = await conn.fetchval(sql)
        return out
    finally:
        await conn.close()


async def values_of(dsn: str, t: str, c: str, limit: int = 5) -> list[str]:
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            f'SELECT "{c}"::text AS v FROM "{t}" ORDER BY 1 NULLS FIRST LIMIT {limit}')
        return [r["v"] for r in rows]
    finally:
        await conn.close()


async def fingerprints(dsn: str) -> dict[str, str]:
    """全表内容指纹：把每行按**列名排序**拼成一个串，整表排序后取 md5。

    ⚠️ 为什么需要它：「行数一致」挡不住**同类型列的错位**（两个 text 列互换后行数仍相等）。
    ⚠️ 为什么必须按**列名**排序：源库与新建库的同表列序**可能不同**（实测 3 张表如此），
    用各库自己的列序拼串会因拼接顺序不同而**误报**不一致。
    """
    conn = await asyncpg.connect(dsn)
    try:
        out: dict[str, str] = {}
        for t, cols in (await columns_of(dsn)).items():
            ordered = sorted(cols)
            expr = " || chr(31) || ".join(f'coalesce("{c}"::text, chr(30))' for c in ordered)
            sql = (f'SELECT md5(coalesce(string_agg(r, chr(29) ORDER BY r), \'\')) FROM '
                   f'(SELECT ({expr}) AS r FROM "{t}") s')
            out[t] = await conn.fetchval(sql)
        return out
    finally:
        await conn.close()


async def counts(dsn: str) -> tuple[list[str], dict[str, int]]:
    conn = await asyncpg.connect(dsn)
    try:
        tabs = [r["table_name"] for r in await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' ORDER BY table_name")]
        out = {t: await conn.fetchval(f'SELECT count(*) FROM "{t}"') for t in tabs}
        return tabs, out
    finally:
        await conn.close()


def run(cmd: list[str], env_extra: dict[str, str], label: str, full: bool = False) -> tuple[int, str]:
    print(f"── {label}")
    print(f"   $ {' '.join(cmd[1:3])} …")
    t0 = time.time()
    r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       env={**os.environ, **env_extra}, check=False)
    dt = time.time() - t0
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    print(f"   rc={r.returncode}  用时 {dt:.1f}s  输出 {len(lines)} 行")
    show = lines if (r.returncode != 0 or full) else lines[-4:]
    for ln in show:
        print(f"   | {ln[:162]}")
    if r.returncode != 0 and r.stderr.strip():
        print(f"   [stderr 尾部] {r.stderr.strip()[-300:]}")
    return r.returncode, r.stdout


async def main() -> int:
    results: dict[str, object] = {}

    # ---------- 1. 建临时库 ----------
    print("── 1) 重建临时库")
    await admin_exec(f'DROP DATABASE IF EXISTS "{TMP_DB}" WITH (FORCE)')
    await admin_exec(f'CREATE DATABASE "{TMP_DB}"')
    print(f"   ✅ 已创建空库 {TMP_DB}")

    # ---------- 2. 按真实流程建 schema（两步，缺一不可）----------
    rc, _ = run([str(PY), "-m", "alembic", "upgrade", "head"],
                {"DATABASE_URL": TMP_DSN_SQLA}, "2) 建 schema：alembic upgrade head")
    if rc != 0:
        return 2
    tabs_tmp0, _ = await counts(TMP_DSN)
    print(f"   ✅ 建表后临时库有 {len(tabs_tmp0)} 张表（应为空数据）")
    print("   （**只跑 alembic 即足够** —— 见文件头「为什么只需一步」；init_db 已删除）")

    # ---- 2c) 列结构对比（把「只跑 alembic 会缺列 / 列序不同」这一事实显式化）----
    print("\n── 2c) 列结构对比（源库 vs 临时库）")
    col_dev = await columns_of(DEV_DSN)
    col_tmp = await columns_of(TMP_DSN)
    missing = {t: sorted(set(c) - set(col_tmp.get(t, []))) for t, c in col_dev.items()
               if set(c) != set(col_tmp.get(t, []))}
    orderdiff = {t: (col_dev[t], col_tmp[t]) for t in col_dev
                 if col_tmp.get(t) and col_dev[t] != col_tmp[t]
                 and set(col_dev[t]) == set(col_tmp[t])}
    if missing:
        print(f"   ⚠️ 列集合不同的表 {len(missing)} 张"
              f"（临时库与源库结构不同 ⇒ 先查迁移链是否到 head，而不是先怀疑建库步骤缺失）:")
        for t, cs in list(missing.items())[:12]:
            print(f"      {t}: 缺 {cs}")
    else:
        print(f"   ✅ {len(col_dev)} 张表列集合完全一致")
    if orderdiff:
        print(f"   ⚠️ 列集合相同但**顺序不同**的表 {len(orderdiff)} 张"
              f"（⇒ restore 必须按 CSV 表头指定列名，否则静默错位）:")
        for t, (a, b) in list(orderdiff.items())[:6]:
            print(f"      {t}:")
            print(f"         源库  : {a}")
            print(f"         临时库: {b}")
    else:
        print("   ✅ 列顺序也完全一致")

    # ---------- 3. 备份源库（只读导出）----------
    if BK.exists():
        for p in BK.glob("*.csv"):
            p.unlink()
    rc, _ = run([str(PY), "scripts/backup_db.py"],
                {"DATABASE_URL": DEV_DSN, "BACKUP_DIR": str(BK)}, "3) 备份源库（只读导出）")
    if rc != 0:
        return 3
    csvs = sorted(BK.glob("*.csv"))
    total_bytes = sum(p.stat().st_size for p in csvs)
    print(f"   ✅ 产出 {len(csvs)} 个 CSV，合计 {total_bytes / 1024:.1f} KB")
    results["备份文件数"] = len(csvs)

    # ---------- 4. 恢复到临时库 ----------
    rc, _ = run([str(PY), "scripts/restore_db.py"],
                {"DATABASE_URL": TMP_DSN, "BACKUP_DIR": str(BK)}, "4) 恢复到临时库", full=True)
    if rc != 0:
        return 4

    # ---------- 5. 逐表行数比对 ----------
    print("\n── 5) 逐表行数比对（源库 vs 临时库）")
    tabs_dev, c_dev = await counts(DEV_DSN)
    tabs_tmp, c_tmp = await counts(TMP_DSN)
    print(f"   源库表数={len(tabs_dev)} · 临时库表数={len(tabs_tmp)}")
    diff = [(t, c_dev[t], c_tmp.get(t)) for t in tabs_dev if c_dev[t] != c_tmp.get(t)]
    only_dev = sorted(set(tabs_dev) - set(tabs_tmp))
    tot_dev, tot_tmp = sum(c_dev.values()), sum(c_tmp.values())
    print(f"   总行数：源库={tot_dev} · 临时库={tot_tmp}")
    print(f"   仅源库有：{only_dev or '（无）'}")
    if diff:
        print(f"   ❌ 行数不一致 {len(diff)} 张表：")
        for t, a, b in diff[:20]:
            print(f"      {t}: 源库={a} vs tmp={b}")
    else:
        print(f"   ✅ 全部 {len(tabs_dev)} 张表行数**逐表一致**")
    nonempty = sorted(((t, c_dev[t]) for t in tabs_dev if c_dev[t] > 0), key=lambda x: -x[1])[:8]
    print("   主要表行数（源库）：" + ", ".join(f"{t}={n}" for t, n in nonempty))
    results.update({"源库表数": len(tabs_dev), "临时库表数": len(tabs_tmp),
                    "源库总行数": tot_dev, "临时库总行数": tot_tmp, "行数不一致表数": len(diff)})

    # ---------- 5b) 内容指纹比对（挡“同类型列错位”这类行数看不出的问题）----------
    print("\n── 5b) 全表内容指纹比对（按列名排序拼接后取 md5）")
    fp_dev = await fingerprints(DEV_DSN)
    fp_tmp = await fingerprints(TMP_DSN)
    fdiff = sorted(t for t in fp_dev if fp_dev[t] != fp_tmp.get(t))
    if fdiff:
        print(f"   ❌ 指纹不一致 {len(fdiff)} 张表:")
        for t in fdiff[:20]:
            print(f"      {t}: 源库={fp_dev[t]}  tmp={fp_tmp.get(t)}")
    else:
        print(f"   ✅ 全部 {len(fp_dev)} 张表内容指纹**完全一致**（含全部列与全部行）")
    results["内容指纹不一致表数"] = len(fdiff)

    # ---------- 5c) 差异列定位 ----------
    if fdiff:
        print("\n── 5c) 差异列定位")
        for t in fdiff[:5]:
            cols = col_dev[t]
            fa = await col_fingerprints(DEV_DSN, t, cols)
            fb = await col_fingerprints(TMP_DSN, t, cols)
            badcols = [c for c in cols if fa[c] != fb.get(c)]
            print(f"   {t}：差异列 = {badcols}")
            for c in badcols[:4]:
                print(f"      {c:<24} 源库={await values_of(DEV_DSN, t, c)}")
                print(f"      {'':<24} tmp ={await values_of(TMP_DSN, t, c)}")

    # ---------- 6. 清理 ----------
    print("\n── 6) 清理")
    await admin_exec(f'DROP DATABASE IF EXISTS "{TMP_DB}" WITH (FORCE)')
    print(f"   ✅ 已删除临时库 {TMP_DB}")
    n = 0
    if BK.exists():
        for p in BK.glob("*.csv"):
            p.unlink()
            n += 1
        BK.rmdir()
    print(f"   ✅ 已清理 {n} 个 CSV 与备份目录")

    print("\n===== 验证结论 =====")
    for k, v in results.items():
        print(f"   {k}: {v}")
    ok = (not diff) and (not only_dev) and (tot_dev == tot_tmp) and (not fdiff)
    print("   " + ("✅ 回滚预案可用：备份产物可被 restore 读入；"
                   "恢复后**逐表行数与全表内容指纹均一致**" if ok else "❌ 存在问题，见上"))
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
