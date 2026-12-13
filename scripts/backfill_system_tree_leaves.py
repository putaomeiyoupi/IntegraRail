"""D-19 存量回填：把现有合同/物资数据一次性建成系统树叶子（一次性运维脚本）。

背景：2026-09-06 D-19 上线后，「合同」「物资」系统树骨架（互斥根 + 分支）随启动建立，
叶子只随**后续**业务操作（新建合同/新建物资）同步。本系统部署前已存在的存量数据
（已有供货/采购合同的编号、已有物资的类别）没有对应叶子——本脚本补齐。

覆盖（幂等，可重复跑）：
- 合同树：遍历 supply_contracts / purchase_contracts 全部 contract_no → 「合同/供货合同|采购合同/{编号}」叶
- 物资树：遍历 materials 的 DISTINCT category（非空）→ 「物资/{类别}」叶
- 存量业务附件补挂（--attachments）：D-19 前上传的业务附件（material / supply_shipment /
  purchase_arrival）只有 D-17 来源标签，缺「合同」/「物资」树业务叶 → 按来源反查补挂（能推则挂）。

安全边界：
- **只增不减**：仅建缺失的系统树叶/补挂缺失的业务叶标签，不删任何标签/树节点，不动业务数据；
- **幂等**：已存在同名同父叶跳过；附件已含目标标签跳过；可重复运行；
- 系统保护不变：脚本直连 DB 建树（不经 /library-tags API），不触碰编辑保护逻辑（保护
  拦截的是人工 API 操作，不影响系统侧自动维护——与合同/物资业务钩子同权限边界）。

用法（项目根执行，venv 激活）：
    python scripts/backfill_system_tree_leaves.py                    # dry-run（默认）
    python scripts/backfill_system_tree_leaves.py --apply            # 建叶
    python scripts/backfill_system_tree_leaves.py --apply --attachments   # 建叶 + 存量附件补挂
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PROJECT_ROOT)

from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.archive_tags import ARCHIVE_OWNER_TYPES  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.system_trees import (  # noqa: E402
    ensure_contract_tree,
    ensure_material_tree,
    _ensure_node,
    resolve_attachment_biz_tags,
)

# Windows 下 asyncio.run 默认 Proactor 事件循环对 asyncpg 不友好 → 换 Selector。
if sys.platform == "win32":  # pragma: no cover
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


async def _collect() -> dict:
    """收集**数据侧全量清单**（不是「待建」——待建须再与库中现有叶做差，见 `_missing_leaves`）。

    ⚠️ **2026-09-23 修正**：本函数原先的返回值被直接当作「待建清单」打印，导致 dry-run 在**已经完成
    回填**的库上仍然报「存量待建 N 个」（N = 数据条数，与「叶是否已建」无关）——
    表现为**判据永不归零**，运维据此会以为回填没生效。真正缺失与否只有 `--apply` 路径里的
    `_leaf_exists` 才判（即「幂等」成立，但**报告口径错了**）。
    """
    plan = {"contract_supply": [], "contract_purchase": [], "material": []}
    async with SessionLocal() as db:
        rows = (await db.execute(select(models.SupplyContract.contract_no))).scalars().all()
        plan["contract_supply"] = sorted({str(x).strip() for x in rows if str(x).strip()})
        rows = (await db.execute(select(models.PurchaseContract.contract_no))).scalars().all()
        plan["contract_purchase"] = sorted({str(x).strip() for x in rows if str(x).strip()})
        rows = (await db.execute(
            select(models.Material.category).where(
                models.Material.category.isnot(None),
                models.Material.category != "",
            ).distinct()
        )).scalars().all()
        plan["material"] = sorted({str(x).strip() for x in rows if str(x).strip()})
    return plan


async def _leaf_exists(db, *, parent_id, name: str) -> bool:
    return (await db.execute(
        select(models.LibraryTag.id).where(
            models.LibraryTag.parent_id == parent_id,
            models.LibraryTag.name == name,
        ).limit(1)
    )).first() is not None


def _missing_names(all_names, existing_names) -> list[str]:
    """纯函数：从**数据侧全量清单**里减去**库中已存在的名字**（保持原顺序）。

    抽成纯函数是为了可单测 —— 「全量 ≠ 待建」这个口径一旦被改回去，
    dry-run 就会重新变成假阳性（本脚本 2026-09-23 修过一次，见模块内注）。
    """
    existing = set(existing_names)
    return [n for n in all_names if n not in existing]


async def _missing_leaves(plan: dict) -> dict:
    """「全量清单」减去「库中现有叶」⇒ **真正的待建清单**（全程只读）。

    ⚠️ 刻意**不调用** `ensure_contract_tree` / `ensure_material_tree` —— 那两个函数会**写库**建骨架；
    dry-run 必须零副作用。骨架不存在时，视为「该棵树下的叶子全部待建」（与 `--apply` 的最终效果一致）。
    """
    out = {"contract_supply": [], "contract_purchase": [], "material": []}

    async def _only_child_id(pid, name):
        return (await db.execute(
            select(models.LibraryTag.id).where(
                models.LibraryTag.parent_id == pid, models.LibraryTag.name == name,
            ).limit(1)
        )).scalar()

    async def _diff(names, parent_id):
        if parent_id is None:
            return list(names)   # 父节点都不存在 ⇒ 全部待建
        existing = (await db.execute(
            select(models.LibraryTag.name).where(models.LibraryTag.parent_id == parent_id)
        )).scalars().all()
        return _missing_names(names, existing)

    async with SessionLocal() as db:
        root_id = (await db.execute(
            select(models.LibraryTag.id).where(
                models.LibraryTag.parent_id.is_(None), models.LibraryTag.name == "合同",
            ).limit(1)
        )).scalar()
        out["contract_supply"] = await _diff(
            plan["contract_supply"],
            await _only_child_id(root_id, "供货合同") if root_id is not None else None,
        )
        out["contract_purchase"] = await _diff(
            plan["contract_purchase"],
            await _only_child_id(root_id, "采购合同") if root_id is not None else None,
        )
        mat_root_id = (await db.execute(
            select(models.LibraryTag.id).where(
                models.LibraryTag.parent_id.is_(None), models.LibraryTag.name == "物资",
            ).limit(1)
        )).scalar()
        out["material"] = await _diff(plan["material"], mat_root_id)
    return out


async def _apply_one(db, *, kind: str, name: str) -> str:
    """幂等建叶，返回动作描述（existing=已存在 / created=新建）。"""
    if kind == "contract_supply":
        await ensure_contract_tree(db)
        root = (await db.execute(
            select(models.LibraryTag).where(
                models.LibraryTag.parent_id.is_(None),
                models.LibraryTag.name == "合同",
            )
        )).scalars().first()
        branch = await _ensure_node(db, parent_id=root.id, name="供货合同")
        existed = await _leaf_exists(db, parent_id=branch.id, name=name)
        await _ensure_node(db, parent_id=branch.id, name=name)
    elif kind == "contract_purchase":
        await ensure_contract_tree(db)
        root = (await db.execute(
            select(models.LibraryTag).where(
                models.LibraryTag.parent_id.is_(None),
                models.LibraryTag.name == "合同",
            )
        )).scalars().first()
        branch = await _ensure_node(db, parent_id=root.id, name="采购合同")
        existed = await _leaf_exists(db, parent_id=branch.id, name=name)
        await _ensure_node(db, parent_id=branch.id, name=name)
    else:  # material
        await ensure_material_tree(db)
        root = (await db.execute(
            select(models.LibraryTag).where(
                models.LibraryTag.parent_id.is_(None),
                models.LibraryTag.name == "物资",
            )
        )).scalars().first()
        existed = await _leaf_exists(db, parent_id=root.id, name=name)
        await _ensure_node(db, parent_id=root.id, name=name)
    return "existing" if existed else "created"


async def backfill_attachments(db) -> tuple[int, int]:
    """存量业务附件补挂合同/物资树业务叶。返回 (补挂数, 跳过/无业务叶数)。"""
    added = skipped = 0
    rows = (await db.execute(
        select(models.Attachment).where(models.Attachment.owner_type.in_(ARCHIVE_OWNER_TYPES))
    )).scalars().all()
    for a in rows:
        biz = await resolve_attachment_biz_tags(db, a.owner_type, a.owner_id)
        if not biz:
            skipped += 1
            continue
        cur_ids = {t.id for t in (a.tags or [])}
        new_tags = [t for t in biz if t.id not in cur_ids]
        if not new_tags:
            skipped += 1
            continue
        a.tags = list(a.tags or []) + new_tags
        added += 1
    return added, skipped


async def run(apply: bool, attachments: bool) -> int:
    plan = await _collect()
    # ⚠️ 报告与执行都必须用**差集**（plan 是数据侧全量，不是待建）—— 见 _collect / _missing_leaves 内注。
    missing = await _missing_leaves(plan)
    n_sup = len(missing["contract_supply"])
    n_pur = len(missing["contract_purchase"])
    n_mat = len(missing["material"])
    total = n_sup + n_pur + n_mat
    n_all = sum(len(v) for v in plan.values())
    print(f"数据侧清单（全量）：供货合同编号 {len(plan['contract_supply'])} / "
          f"采购合同编号 {len(plan['contract_purchase'])} / 物资类别 {len(plan['material'])}（共 {n_all}）")
    print(f"存量待建（已减去库中现有叶）：供货合同编号叶 {n_sup} 个 / 采购合同编号叶 {n_pur} 个 / 物资类别叶 {n_mat} 个（共 {total}）")
    if total == 0:
        print("无待建叶子。")
    else:
        print("  供货合同编号：", ", ".join(missing["contract_supply"][:20]) + ("…" if n_sup > 20 else ""))
        print("  采购合同编号：", ", ".join(missing["contract_purchase"][:20]) + ("…" if n_pur > 20 else ""))
        print("  物资类别：    ", ", ".join(missing["material"][:20]) + ("…" if n_mat > 20 else ""))

    if attachments:
        async with SessionLocal() as db:
            n_att, n_skip = await backfill_attachments(db)
            if apply:
                await db.commit()
                print(f"  存量业务附件补挂：{n_att} 个已补 / {n_skip} 个无需补")
            else:
                await db.rollback()
                print(f"  存量业务附件待补挂：{n_att} 个（dry-run 未写）")

    if not apply:
        print("\n[dry-run] 未写库。加 --apply 实际建叶。")
        return 0

    stats = {"created": 0, "existing": 0}
    async with SessionLocal() as db:
        for kind, names in (
            ("contract_supply", missing["contract_supply"]),
            ("contract_purchase", missing["contract_purchase"]),
            ("material", missing["material"]),
        ):
            for name in names:
                res = await _apply_one(db, kind=kind, name=name)
                stats[res] += 1
    print(f"\n[apply] 完成：新建 {stats['created']} / 已存在 {stats['existing']}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="D-19 存量回填：现有合同/物资 → 系统树叶子")
    ap.add_argument("--apply", action="store_true", help="实际写库（默认 dry-run 只出报表）")
    ap.add_argument("--attachments", action="store_true",
                    help="同时回填存量业务附件（补挂合同/物资树业务叶，幂等）")
    args = ap.parse_args()
    raise SystemExit(asyncio.run(run(apply=args.apply, attachments=args.attachments)))


if __name__ == "__main__":
    main()
