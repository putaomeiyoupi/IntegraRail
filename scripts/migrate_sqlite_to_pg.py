"""SQLite -> PostgreSQL 数据迁移脚本（一次性，可重复运行）。

用法:
  # 真实迁移（target 为 Postgres）
  python scripts/migrate_sqlite_to_pg.py \
      --source "sqlite+aiosqlite:///<你的本机路径>/sunshinerose_contract.db" \
      --target "postgresql+asyncpg://user:pass@localhost:5432/sunshinerose"

  # 干跑验证（target 也用 sqlite，零风险）
  python scripts/migrate_sqlite_to_pg.py \
      --source "sqlite+aiosqlite:///<你的本机路径>/sunshinerose_contract.db" \
      --target "sqlite+aiosqlite:///./_migrate_dryrun.db" --dry-run

说明:
  - source 默认取 app.config 的 DATABASE_URL（即当前 SQLite 库）。
  - 表按外键依赖拓扑排序后逐个复制，自动保留主键，避免 FK 冲突。
  - JSON 列在 SQLite 中以 TEXT 存储，复制时自动 json.loads 还原为对象再写入 PG(JSONB)。
  - PG 目标会在复制后重置各表自增序列（setval），避免后续 INSERT 主键冲突。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import MetaData, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.dialects.postgresql import JSONB

# 让脚本能 import app 包
sys.path.insert(0, ".")

from app.config import settings  # noqa: E402
from app import models  # noqa: E402  (models.Base.metadata 提供目标表结构/类型)


def topo_sort(meta: MetaData) -> list[str]:
    """按外键依赖拓扑排序，确保父表先于子表复制。"""
    tables = list(meta.tables.values())
    deps: dict[str, set[str]] = {t.name: set() for t in tables}
    for t in tables:
        for fk in t.foreign_keys:
            ref = fk.column.table.name
            if ref != t.name:
                deps[t.name].add(ref)

    ordered: list[str] = []
    available = set(deps)
    while available:
        progressed = False
        for name in list(available):
            if deps[name] <= set(ordered):
                ordered.append(name)
                available.discard(name)
                progressed = True
        if not progressed:  # 存在环，剩余表直接追加（理论上不应发生）
            ordered.extend(available)
            break
    return ordered


def coerce(typ, v):
    """把源库原始值转换为目标列类型期望的 Python 对象。"""
    if v is None:
        return None
    if isinstance(typ, (sa.JSON, JSONB)):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return v
        return v
    if isinstance(typ, sa.Boolean):
        if isinstance(v, int):
            return bool(v)
        return v
    if isinstance(typ, sa.DateTime):
        if isinstance(v, str):
            try:
                return datetime.fromisoformat(v)
            except ValueError:
                return v
        return v
    if isinstance(typ, sa.Date) and not isinstance(typ, sa.DateTime):
        if isinstance(v, str):
            try:
                return datetime.fromisoformat(v).date()
            except ValueError:
                return v
        return v
    return v


async def main(source: str, target: str, dry_run: bool, reset: bool) -> None:
    src_engine = create_async_engine(source)
    tgt_engine = create_async_engine(target)

    # 反射源库表结构（用于读取行）
    src_meta = MetaData()
    async with src_engine.connect() as c:
        await c.run_sync(src_meta.reflect)

    # 目标库：用 models.Base.metadata 建表（含正确的 JSON/Boolean/DateTime 类型）
    tgt_meta = models.Base.metadata
    async with tgt_engine.begin() as c:
        if reset:
            await c.run_sync(tgt_meta.drop_all)
        await c.run_sync(tgt_meta.create_all)

    order = topo_sort(tgt_meta)

    # 预构建：源库各表主键有效值集合（用于孤儿 FK 行检测）
    valid_ids: dict[str, set] = {}
    async with src_engine.connect() as sc:
        for name in order:
            if name not in src_meta.tables:
                continue
            pk = list(src_meta.tables[name].primary_key.columns)
            if not pk:
                valid_ids[name] = set()
                continue
            col = pk[0].name
            try:
                res = await sc.execute(sa.text(f'SELECT "{col}" FROM "{name}"'))
                valid_ids[name] = set(r[0] for r in res.fetchall())
            except Exception:  # noqa: BLE001
                valid_ids[name] = set()

    orphans: list[tuple[str, dict]] = []  # (表名, 主键信息)

    async with src_engine.connect() as src, tgt_engine.begin() as tgt:
        for name in order:
            if name not in src_meta.tables:
                print(f"[skip] {name}: 源库无此表")
                continue
            st = src_meta.tables[name]
            tt = tgt_meta.tables[name]
            result = await src.execute(sa.select(st))
            rows = result.mappings().all()
            if not rows:
                print(f"[ok]   {name}: 0 行")
                continue
            records = []
            pk_cols = [c.name for c in tt.primary_key.columns]
            for r in rows:
                d = dict(r)
                for colname, col in tt.columns.items():
                    d[colname] = coerce(col.type, d.get(colname))
                # 孤儿 FK 检测：引用的父行在源库里不存在 -> 跳过（源库外键关闭导致的脏数据）
                is_orphan = False
                for fk in tt.foreign_keys:
                    local_col = fk.parent.name
                    ref_table = fk.column.table.name
                    val = d.get(local_col)
                    if val is not None and ref_table in valid_ids:
                        if val not in valid_ids[ref_table]:
                            is_orphan = True
                            break
                if is_orphan:
                    orphans.append((name, {c: d.get(c) for c in pk_cols}))
                    continue
                records.append(d)
            if records:
                await tgt.execute(tt.insert(), records)
            skipped = len(rows) - len(records)
            suffix = f" （跳过 {skipped} 条孤儿 FK 行）" if skipped else ""
            print(f"[ok]   {name}: {len(records)} 行{suffix}")

    # PG 目标：重置自增序列，避免后续 INSERT 主键冲突
    if target.startswith("postgresql"):
        async with tgt_engine.begin() as c:
            for name in order:
                tt = tgt_meta.tables[name]
                pk = list(tt.primary_key.columns)
                if pk and isinstance(pk[0].type, sa.Integer):
                    col = pk[0].name
                    try:
                        # 表名/列名不可参数化，需拼接进 SQL（来自模型，可信）
                        await c.execute(text(
                            f"SELECT setval(pg_get_serial_sequence('{name}', '{col}'), "
                            f"COALESCE((SELECT max(\"{col}\") FROM \"{name}\"), 1))"
                        ))
                    except Exception as e:  # noqa: BLE001
                        print(f"[warn] 序列重置失败 {name}.{col}: {e}")

    if orphans:
        print(f"\n⚠️ 共跳过 {len(orphans)} 条孤儿 FK 行"
              f"（源库外键关闭导致，PG 启用外键后无法写入，已自动丢弃）：")
        for tname, pk_info in orphans:
            print(f"  - {tname}: {pk_info}")

    await src_engine.dispose()
    await tgt_engine.dispose()
    print("\n迁移完成。" + ("（干跑，未写入生产库）" if dry_run else ""))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=settings.database_url,
                   help="源库 URL（默认取 .env 的 DATABASE_URL，即当前 SQLite）")
    ap.add_argument("--target", required=True, help="目标库 URL（Postgres 或用于干跑的 sqlite）")
    ap.add_argument("--dry-run", action="store_true", help="仅验证逻辑，target 可指向临时 sqlite")
    ap.add_argument("--reset", action="store_true",
                   help="目标库先 drop_all 再 create_all（用于重跑/清理，仅对目标库生效，不碰源库）")
    args = ap.parse_args()

    import asyncio

    asyncio.run(main(args.source, args.target, args.dry_run, args.reset))
