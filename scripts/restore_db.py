"""从备份目录的 CSV 恢复所有表（seed --reset / 上线失败后的回滚手段）。

⚠️ 危险：会先 TRUNCATE 当前库所有表再导入，覆盖全部现有数据。
仅在你确认要从备份回滚时使用，且目标库为开发/演示库。

用法:
    # 连接串取自环境变量 DATABASE_URL（与 app 共用，不在此硬编码任何凭据）
    python scripts/restore_db.py
    # 指定备份目录（须与 backup_db.py 的输出目录一致）
    BACKUP_DIR=/path/to/backups python scripts/restore_db.py

前置（重要）:
    本脚本**只导数据、不建表**。全新库回滚流程 = 建库 → `alembic upgrade head` → 本脚本；
    目标库必须已有与备份同版本的表结构。

实现说明（2026-09-25 重写；`R-0113` 实测暴露两个**必现**缺陷，均属「上线当天才会发现」型）:
    1. 🔴 旧实现用 `ALTER TABLE ... DISABLE TRIGGER ALL` 规避 FK 顺序问题 —— 但该语句会连带
       触碰 FK 的**系统触发器**（`RI_ConstraintTrigger_*`）⇒ **需要超级用户**。而应用角色
       （库 owner，非 superuser）执行时直接报
       `asyncpg.exceptions.InsufficientPrivilegeError: ... 是一个系统触发器`。
       ⇒ 本版**完全不碰触发器**。
    2. 🔴 旧实现按 `ORDER BY table_name` 导入。实测本项目 77 条 FK 里 **49 条**的父表
       字母序排在子表之后 ⇒ 字母序导入**必然** FK 违例（旧实现只是被上面那句 DISABLE
       TRIGGER 掩盖了，权限一旦够就会撞上）。另有 **4 条自引用 FK**（`parent_id → id`），
       表间排序无解。
        ⇒ 本版改为：**表间按 FK 依赖拓扑序导入（父表先）** + **自引用表内对行做父优先排序**。
       实测本库表间依赖**无环**（拓扑排序可达 50/50），故无需任何特权即可完成回滚。
    3. 🔴 旧实现把 `information_schema.columns ORDER BY ordinal_position` 当作 COPY 的列列表。
       实测该顺序**与 CSV 的列序可能不同** —— CSV 由 `SELECT *` 导出（**源库**的物理列序），
       目标库若由不同版本的迁移链建出，列序可能有差异 ⇒ **静默错位**：
         · `InvalidTextRepresentationError: 类型json的输入语法无效  Token "t" is invalid`
           （bool 的 `t` 被送进 jsonb 列）
         · `无效的类型 integer 输入语法: "2026-09-01"`（日期被送进 integer 列）
       ⇒ 本版**以 CSV 表头为准**显式传给 `copy_to_table(columns=...)`（见 `csv_header`），
       目标库列序与源库不同也能正确落位。
    4. ⚠️ **前置（关于建库）**：目标库必须由 **`alembic upgrade head`** 建出（唯一路径）。
       ⚠️ 2026-11-09 起 `init_db`（含裸 DDL 补列）已整体删除 —— 本文件旧版要求的
       「alembic + init_db 两步」**不再成立**；只跑 `alembic upgrade head` 才是完整的 schema。
    5. 🔴 CSV 里含**生成列**（`GENERATED ALWAYS AS (...) STORED`）时，PG **不允许**在 COPY 中显式
       赋值 ⇒ 报 `InvalidColumnReferenceError: ... 生成的列不能在COPY中使用`。本项目
       `purchase_items.line_amount` / `supply_items.line_amount` 即属此类 ⇒ 本版导入前**剔除生成列**
       （键值由数据库按表达式自动算出，跳过不影响结果）。
"""
import asyncpg
import asyncio
import csv
import os
import sys
from collections import deque

RAW_DSN = os.environ.get("DATABASE_URL", "")
if not RAW_DSN:
    sys.exit("ERROR: 请先设置环境变量 DATABASE_URL（参考 .env）")
if not RAW_DSN.startswith("postgresql"):
    sys.exit(f"ERROR: restore_db 仅支持 PostgreSQL，当前 DATABASE_URL 为: {RAW_DSN}")
DSN = RAW_DSN.replace("+asyncpg", "")

BK = os.environ.get("BACKUP_DIR", os.path.expanduser("~/sunshinerose_backup"))

FK_SQL = """
SELECT tc.table_name AS child, kcu.column_name AS child_col,
       ccu.table_name AS parent, ccu.column_name AS parent_col
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
JOIN information_schema.constraint_column_usage ccu
  ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema
WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = 'public'
"""


def csv_header(path: str) -> list[str]:
    """读 CSV 的表头作为导入列名 —— **必须**显式传给 COPY。

    ⚠️ 为什么不能省：CSV 由 `SELECT *` 导出（**源库**的物理列序），而目标库若由不同路径建出
    不同版本的迁移链建出的表）**列序可能不同** ⇒ 不指定列名会**静默错位**
    （实测：日期值被送进 integer 列、bool 的 `t` 被送进 jsonb 列）。
    """
    with open(path, newline="", encoding="utf-8") as f:
        return next(csv.reader(f))


def topo_order(tabs: list[str], fks: list) -> list[str]:
    """按 FK 依赖给出导入顺序（**父表在前**）。自引用不计入表间依赖（由表内行排序处理）。"""
    tabset = set(tabs)
    parents: dict[str, set[str]] = {t: set() for t in tabs}
    for f in fks:
        c, p = f["child"], f["parent"]
        if c != p and p in tabset:
            parents[c].add(p)
    children: dict[str, set[str]] = {t: set() for t in tabs}
    indeg = {t: len(parents[t]) for t in tabs}
    for c, ps in parents.items():
        for p in ps:
            children[p].add(c)
    q = deque(sorted(t for t in tabs if indeg[t] == 0))
    order: list[str] = []
    while q:
        n = q.popleft()
        order.append(n)
        for m in sorted(children[n]):
            indeg[m] -= 1
            if indeg[m] == 0:
                q.append(m)
    if len(order) != len(tabs):
        rest = sorted(tabset - set(order))
        print(f"WARN: FK 依赖存在环，无法完全拓扑排序；剩余表按字母序追加: {rest}")
        order += rest
    return order


def reorder_self_ref(path: str, child_col: str, key_col: str) -> str:
    """自引用表：把 CSV 行按「父行在前」重排，写到一个 `.ordered` 临时文件并返回其路径。

    边语义：行 R 的 `child_col`（如 parent_id）非空时，指向同一表中 `key_col`（如 id）等于该值的行。
    """
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if len(rows) <= 1:
        return path
    header, body = rows[0], rows[1:]
    ip, ik = header.index(child_col), header.index(key_col)

    by_key = {r[ik]: i for i, r in enumerate(body)}
    deps = {i: 0 for i in range(len(body))}
    rev: dict[int, list[int]] = {i: [] for i in range(len(body))}
    for i, r in enumerate(body):
        pid = r[ip]
        # `\N` 是 COPY CSV 的 NULL 表示；指向本表内不存在的 key 也不构成依赖
        if pid and pid != "\\N" and pid in by_key and pid != r[ik]:
            deps[i] += 1
            rev[by_key[pid]].append(i)

    q = deque(sorted(i for i in range(len(body)) if deps[i] == 0))
    out: list[list[str]] = []
    while q:
        i = q.popleft()
        out.append(body[i])
        for j in sorted(rev[i]):
            deps[j] -= 1
            if deps[j] == 0:
                q.append(j)
    if len(out) != len(body):
        # 理论上不会发生（自引用环只能是数据错误）⇒ 保持原序、把剩余行附加，交由 FK 报错暴露
        print(f"    WARN: {os.path.basename(path)} 自引用存在环，剩余 "
              f"{len(body) - len(out)} 行保持原序追加")
        out += [body[i] for i in range(len(body)) if deps[i] > 0]

    tmp = path + ".ordered"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(out)
    return tmp


def drop_columns_to_tmp(path: str, drop: set[str]) -> str:
    """把 CSV 里指定的列**整列删掉**，写到 `.dropped` 临时文件并返回其路径。

    ⚠️ 为什么必须重写整个 CSV：`copy_to_table(columns=...)` 只指定**列名映射**，**不改变**
    CSV 每行的字段数 —— PG 要求字段数恰好等于 `columns` 个数，否则报
    `BadCopyFileFormatError: 最后期望字段后有额外数据`。
    """
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header = rows[0]
    keep = [i for i, c in enumerate(header) if c not in drop]
    tmp = path + ".dropped"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([header[i] for i in keep])
        for r in rows[1:]:
            w.writerow([r[i] if i < len(r) else "" for i in keep])
    return tmp


async def main():
    if not os.path.isdir(BK):
        sys.exit(f"ERROR: 备份目录不存在: {BK}")
    conn = await asyncpg.connect(DSN)
    try:
        tabs = [r["table_name"] for r in await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' ORDER BY table_name"
        )]
        fks = list(await conn.fetch(FK_SQL))

        # 1) 清空现有数据（含自增序列重置），准备干净导入
        if tabs:
            await conn.execute(
                "TRUNCATE " + ", ".join(f'"{t}"' for t in tabs) + " RESTART IDENTITY CASCADE"
            )

        # 2) 按 FK 拓扑序导入（父表先）；自引用表额外做**行级**父优先排序
        order = topo_order(tabs, fks)
        self_refs = {(f["child"], f["child_col"], f["parent_col"])
                     for f in fks if f["child"] == f["parent"]}
        done = 0
        failed: list[tuple[str, str, str]] = []
        for t in order:
            path = os.path.join(BK, t + ".csv")
            if not os.path.exists(path):
                print("skip (no backup)", t)
                continue
            sr = next((x for x in self_refs if x[0] == t), None)
            tmps: list[str] = []
            src = path
            if sr:
                r2 = reorder_self_ref(src, sr[1], sr[2])
                if r2 != src:                 # ⚠️ 行数 ≤1 时函数原样返回 ⇒ 别把源 CSV 当临时文件删掉
                    tmps.append(r2)
                    src = r2
            # ⚠️ **必须把「生成列」整列剔除**（PG 不允许在 COPY 中给生成列赋值）：这里的剔除是
            #    **重写 CSV** 而非只改列名映射 —— 否则字段数不匹配会报
            #    `BadCopyFileFormatError: 最后期望字段后有额外数据`。
            gen_cols = {r["attname"] for r in await conn.fetch(
                "SELECT attname FROM pg_attribute WHERE attrelid=$1::regclass "
                "AND attgenerated <> ''", t)}
            if gen_cols:
                src = drop_columns_to_tmp(src, gen_cols)
                tmps.append(src)
                print(f"    note: {t} 剔除生成列 {sorted(gen_cols)}（值由数据库按表达式自动计算）")
            try:
                cols_csv = csv_header(src)
                with open(src, "rb") as f:
                    # ⚠️ **按 CSV 表头显式指定列名**（见文件头缺陷 3）：CSV 的列序来自源库的
                    #    `SELECT *`，而目标库若由不同版本的迁移链建出，列序可能不同
                    #    ⇒ 不指定会**静默错位**。
                    await conn.copy_to_table(
                        t, source=f, format="csv", header=True, null="\\N", columns=cols_csv
                    )
            except Exception as e:                      # noqa: BLE001 —— 逐表收集，末尾汇总
                failed.append((t, type(e).__name__, str(e).replace("\n", " ")[:200]))
                print(f"FAILED {t}: {type(e).__name__}: {str(e).replace(chr(10), ' ')[:160]}")
            else:
                print(("restored (self-ref reordered) " if sr else "restored ") + t)
                done += 1
            finally:
                for p2 in tmps:
                    if os.path.exists(p2):
                        os.remove(p2)
        print(f"DONE: {done} tables" + (f"，FAILED {len(failed)}" if failed else ""))
        if failed:
            print("失败表清单（请先看它们各自的上游表是否已成功导入）:")
            for t, k, m in failed:
                print(f"   - {t}  {k}: {m}")

        # 3) 收尾自检：FK 违例在 COPY 阶段已由约束拦截，这里显式校验一遍
        bad = await conn.fetch(
            "SELECT conrelid::regclass::text AS tbl, conname FROM pg_constraint "
            "WHERE contype='f' AND NOT convalidated"
        )
        if bad:
            print("WARN: 存在未通过的 FK 约束（请检查导入顺序）:")
            for b in bad:
                print(f"   - {b['tbl']} {b['conname']}")
        else:
            print("FK 约束全部有效（convalidated）")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
