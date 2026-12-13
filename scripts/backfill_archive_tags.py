"""D-17 阶段3：存量业务附件补挂「业务附件」来源标签（一次性运维回填）。

背景：2026-09-06 起业务附件（material / supply_shipment / purchase_arrival）上传即自动挂
来源标签进入资料库归档（app/archive_tags.py 真源）。此前上传的历史附件没有标签 →
不在资料库归档列表中（「归档以标签为界」）。本脚本把它们统一补挂对应来源标签。

补充说明：
- supply「供货→采购」同步复制遗留行（purchase_arrival 桶、D-17 前 sync 未带标签）
  同样被覆盖（它们 owner_type=purchase_arrival → 补「采购到货」）。

安全边界：
- **只增不减**：仅给「当前无任何标签」的 ARCHIVE 桶附件补 1 个来源标签，
  不删 attachment_tags、不动业务数据、不动物理文件；
- **幂等**：可重复运行；已带任何标签的行跳过（不会重复/追加）；
- **cutoff 必填**（--apply 时）：自动打标机制上线前的存量行才补标。上线后仍无标签的
  行几乎只剩「归档管理页手动移出（清空标签）」，补标会把它们误拉回资料库——
  用 `--cutoff "<上线时刻>"` 精确限定范围（例如镜像/后端首次部署新代码的时间）。
  省略 cutoff 只允许 dry-run（报表会提示该风险）。
- **cutoff 一律按 UTC 解释**（DB 的 created_at 存 UTC）：无时区输入（如
  "2026-09-06 02:00:00"）视为 UTC；也可传显式时区 ISO（"2026-09-06T10:00:00+08:00"）。
  东八区本地时间请自行换算（本地 10:00 = UTC 02:00）——naive 值若交由 PG 会话时区
  解释会在 +08 的开发/部署机上整体偏移 8 小时，导致范围错位（实测踩坑）。
- 默认 dry-run：只出报表，不改库。显式 --apply 才写库。

用法（项目根执行，venv 激活）：
    python scripts/backfill_archive_tags.py --dry-run
    python scripts/backfill_archive_tags.py --dry-run --cutoff "2026-09-06 02:00:00"
    python scripts/backfill_archive_tags.py --apply --cutoff "2026-09-06 02:00:00"
    # 东八区本地 2026-09-06 10:00 上线 → UTC 02:00；或显式时区：
    python scripts/backfill_archive_tags.py --apply --cutoff "2026-09-06T10:00:00+08:00"
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PROJECT_ROOT)

from sqlalchemy import select  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import models  # noqa: E402
from app.archive_tags import ARCHIVE_OWNER_TYPES, source_tag_for  # noqa: E402
from app.database import SessionLocal  # noqa: E402

# 与 app.database 同一 PostgreSQL；无需额外配置（读 .env / 环境变量 DATABASE_URL）。
# Windows 下 asyncio.run 默认 Proactor 事件循环对 asyncpg 不友好 → 换 Selector。
if sys.platform == "win32":  # pragma: no cover
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def _parse_cutoff(raw: str | None) -> datetime | None:
    """解析 cutoff → **aware UTC** datetime。

    - 显式时区（ISO-8601：Z / ±HH:MM）→ 原样采用（自动归一为对应 UTC 时刻）；
    - 无时区（"YYYY-MM-DD[ HH:MM:SS|THH:MM:SS]"）→ 按 **UTC** 解释。

    ⚠️ 不可返回 naive：attachments.created_at 为 timestamptz（存 UTC），naive 参数绑进
    比较会被 PG 按**会话时区**解释（本机 +08），实际生效时刻整体偏移 8 小时 →
    与测试从 API 拿到的 UTC 时刻错位，候选恒为 0（实测复现）。aware UTC 与偏移无关。
    """
    if not raw:
        return None
    s = raw.strip()
    # 1) 显式时区：兼容尾部 Z 与 ±HH:MM
    t = s if not s.endswith(("Z", "z")) else s[:-1] + "+00:00"
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    # 2) 无时区 → 按 UTC 解释（DB 时间戳均存 UTC；文档化约定）
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise SystemExit(
        f"[backfill] 无法解析 --cutoff：{raw!r}（支持 YYYY-MM-DD[ HH:MM:SS] 按 UTC，"
        f"或带时区 ISO 如 2026-09-06T10:00:00+08:00）"
    )


async def _candidates(db, cutoff: datetime | None):
    """当前无任何标签的 ARCHIVE 桶附件；cutoff 非空则限 created_at < cutoff。"""
    stmt = (
        select(models.Attachment)
        .where(models.Attachment.owner_type.in_(ARCHIVE_OWNER_TYPES))
        .where(
            ~select(1)
            .where(models.AttachmentTag.attachment_id == models.Attachment.id)
            .exists()
        )
        .order_by(models.Attachment.id)
    )
    if cutoff is not None:
        stmt = stmt.where(models.Attachment.created_at < cutoff)
    return (await db.execute(stmt)).scalars().all()


_OWNER_MODEL = {
    "material": models.Material,
    "supply_shipment": models.SupplyShipment,
    "purchase_arrival": models.PurchaseArrival,
}


async def _drop_orphans(db, rows: list) -> tuple[list, int]:
    """剔除业务对象已不存在的孤儿行（归档按业务侧可读为界，孤儿打了标签也不可见，仅噪音）。"""
    ids_by_ot: dict[str, list[int]] = {}
    for r in rows:
        ids_by_ot.setdefault(r.owner_type, []).append(r.owner_id)
    kept: list = []
    orphan = 0
    for ot, ids in ids_by_ot.items():
        model = _OWNER_MODEL.get(ot)
        if model is None:
            continue
        exist = set((await db.execute(select(model.id).where(model.id.in_(ids)))).scalars())
        for r in rows:
            if r.owner_type == ot:
                if r.owner_id in exist:
                    kept.append(r)
                else:
                    orphan += 1
    return kept, orphan


async def run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run 只出报表）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只出报表不写库（默认行为；显式传入仅为自述清晰）")
    ap.add_argument("--cutoff", default=None,
                    help='只处理 created_at < cutoff 的行（--apply 必填）。无时区按 UTC 解释，'
                         '如 "2026-09-06 02:00:00"；也可带时区 ISO，如 "2026-09-06T10:00:00+08:00"')
    args = ap.parse_args(argv)
    cutoff = _parse_cutoff(args.cutoff)

    if args.apply and cutoff is None:
        raise SystemExit(
            "[backfill] --apply 必须带 --cutoff：自动打标上线后手动「移出归档」的行不能被误拉回。\n"
            "         请以首次部署新代码（自动打标生效）的时刻作为 cutoff；如需全量可用 dry-run 预览。"
        )

    async with SessionLocal() as db:
        rows = await _candidates(db, cutoff)
        rows, orphan = await _drop_orphans(db, rows)
        by_type: dict[str, list] = {}
        for r in rows:
            by_type.setdefault(r.owner_type, []).append(r)
        total = len(rows)
        print(f"[backfill] 候选：{total} 个无标签业务附件"
              + (f"（created_at < {cutoff}）" if cutoff else "（未设 cutoff：含自动打标上线后手动移出归档的行！）")
              + (f"，另有 {orphan} 个业务对象已删除的孤儿行跳过" if orphan else ""))
        for ot in sorted(by_type):
            print(f"           - {ot}: {len(by_type[ot])} 个")
        if not total:
            print("[backfill] 无可回填行，退出。")
            return 0

        if not args.apply:
            ex = rows[:5]
            print("[backfill] dry-run（不写库）。示例行：")
            for r in ex:
                print(f"           #{r.id} {ot_label(r.owner_type)} {r.original_name or r.storage_key} "
                      f"(owner={r.owner_type}#{r.owner_id}, created_at={r.created_at})")
            print("[backfill] 确认无误后加 --apply --cutoff \"<上线时刻>\" 执行。")
            return 0

        done = 0
        for ot in sorted(by_type):
            tag = await source_tag_for(db, ot)  # 幂等 ensure；来源树缺失自动补齐
            if tag is None:
                print(f"[backfill] owner_type={ot} 无来源标签映射，跳过该组")
                continue
            for r in by_type[ot]:
                # 候选集进入时已限定「无任何标签」；直接整体置 [来源标签]。
                # 幂等保证：第二次运行该行已带标签 → 不会再进候选集。
                r.tags = [tag]
                db.add(r)
                done += 1
                print(f"           #{r.id} {r.owner_type} ← {tag.name}")
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise
        print(f"[backfill] 完成：补标 {done} 个。")
        return 0


def ot_label(ot: str) -> str:
    return {"material": "物资附件", "supply_shipment": "供货到货",
            "purchase_arrival": "采购到货"}.get(ot, ot)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(sys.argv[1:])))
