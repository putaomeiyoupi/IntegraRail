"""孤儿附件清理工具：对比 DB attachments.storage_key 与 uploads/ 实际文件。

背景：附件删除（DELETE /attachments/{id}）与物资删除（DELETE /materials/{id}）
均会 best-effort 删除物理文件，但历史版本（沙箱/受限环境 os.remove 被拦截、
或旧版删物资不清理附件）可能留下「DB 无引用、磁盘有文件」的孤儿附件。
本脚本兜底清理，并顺带报告「DB 有引用、磁盘缺失」的破链（不处理）。

用法（在项目根执行）：
    python -m scripts.cleanup_orphan_attachments                     # dry-run：只列清单不删
    python -m scripts.cleanup_orphan_attachments --quarantine        # 推荐：改名隔离，可回滚
    python -m scripts.cleanup_orphan_attachments --delete            # 直删（不可逆）

⚠️ 为什么默认提供 ``--quarantine``（2026-09-10 用户拍板「先隔离不删除」）
---------------------------------------------------------------------
隔离 = 把孤儿**重命名**到 ``uploads/_orphan_trash_<日期>/``（``os.rename`` 同盘瞬时、
不受本环境 safe-delete 拦截），并在该目录写 ``_RESTORE_MANIFEST.tsv``（列1 隔离后路径 /
列2 原始路径）。两种语义的取舍：

  · ``--quarantine``：应用侧立刻看不到这些文件（等价于已清理），但字节还在，随时可
    「反向 rename」一键还原。磁盘不释放 —— 这正是隔离的价值：错判了还能救。
  · ``--delete``：立刻释放空间，不可逆。仅在**已确认新目录稳定**（隔离版跑过若干天、
    页面/下载/预览均无异常）后才用，或磁盘确实吃紧时用。

⚠️ 作用域（2026-09-10 修正误删风险）
----------------------------------
本工具**只处理 ``attachments/`` 前缀**的对象 —— 只有这批键才可能出现在
``attachments.storage_key``（见 app/storage.py::storage_key_for）。uploads/ 下另有：

  · ``print_templates/``         打印模板底图（键登记在 print_templates.bg_key，属另一张表）
  · ``material_import_results/`` 物资导入结果文件（**无任何 DB 引用**，仅由接口即时返回 URL）

这两类文件既不参与 attachments 的引用比对，也**永不被本工具删除**，只做计数报告。
⚠️ 修正前的版本不加前缀限制，会把上述两类判为「孤儿」——本机实测一旦 ``--delete``
   会误删 690 个导入结果 + 32 张打印底图（后者仍在被下载 URL 使用）。故此处硬编码白名单。

⚠️ 仅适用于本地后端（STORAGE_BACKEND=local）：本工具遍历 UPLOAD_DIR 物理目录比对。
   切对象存储后请改用桶自身的生命周期规则 / 版本化，本脚本会直接拒绝执行（退出码 2）。

安全边界：
- 只扫描 UPLOAD_DIR 下 attachments/ 前缀；
- 跳过文件名 .gitkeep（空目录占位，不视为孤儿）；
- 删除为 best-effort：os.remove 失败仅告警，绝不回滚/报错中断；
- 隔离为「先改名后校验」：改完回读确认目标存在且源已消失，才算成功（本环境
  「报告成功 ≠ 真的生效」）；
- 两种情况都只清理到 uploads 根为止的空目录（不向上越界，也不动隔离目录自身）。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import os
import sys

# 允许以 `python -m scripts.cleanup_orphan_attachments` 或直接运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.config import UPLOAD_DIR  # noqa: E402
from app.database import engine  # noqa: E402
from app.storage import LocalStorageBackend, get_storage_backend  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("cleanup-orphan-attachments")

SKIP_NAMES = {".gitkeep"}

# 唯一纳入清理的对象前缀：与 storage_key_for() 生成的键空间严格一致
# （attachments/{owner_type}/{owner_id}/{uuid}{ext}）
MANAGED_PREFIX = "attachments/"


def _walk_files(root: str) -> list[tuple[str, str]]:
    """返回 (相对逻辑键, 绝对路径) 列表；逻辑键用正斜杠，与 DB storage_key 对齐。"""
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            if fn in SKIP_NAMES:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full))
    return out


def _clean_empty_dirs(root: str, skip_top: str | None = None) -> int:
    """自底向上删除 root 下空目录（不含 root 本身），返回删除数。"""
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        if dirpath == root:
            continue
        rel_parts = os.path.relpath(dirpath, root).split(os.sep)
        if skip_top and rel_parts[0] == skip_top:
            continue  # 隔离目录整棵不碰
        if not dirnames and not filenames:
            try:
                os.rmdir(dirpath)
                removed += 1
            except OSError:
                pass
    return removed


def _top_of(rel: str) -> str:
    return rel.split("/", 1)[0] if "/" in rel else "(uploads 根)"


def _partition(files: list[tuple[str, str]], db_keys: set[str]) -> tuple[list[str], list[str]]:
    """按作用域切分磁盘文件 → (孤儿键, 作用域外键)。

    孤儿 = 位于 ``MANAGED_PREFIX`` 下且不在 ``db_keys`` 内。
    ⚠️ 作用域外文件（print_templates/、material_import_results/ 等）**永不出现在孤儿集合里**
    —— 这正是 2026-09-10 修正的误删风险（旧逻辑把它们一律当孤儿）。
    """
    orphans = sorted(
        rel for rel, _ in files if rel.startswith(MANAGED_PREFIX) and rel not in db_keys
    )
    others = sorted(rel for rel, _ in files if not rel.startswith(MANAGED_PREFIX))
    return orphans, others


# 隔离目录名前缀（在 UPLOAD_DIR 下）；用户拍板「先隔离不删除」后成为推荐路径
QUARANTINE_PREFIX = "_orphan_trash_"
RESTORE_MANIFEST = "_RESTORE_MANIFEST.tsv"


def quarantine(orphans: list[str], upload_dir: str, trash_name: str) -> tuple[int, int, str]:
    """把孤儿文件**改名**进隔离目录（不删除），返回 (moved, failed, manifest 路径)。

    - 纯目录操作，便于单测（调用方给出 upload_dir 与 trash_name）；
    - 同盘 rename 瞬时完成，且不受本环境 safe-delete 拦截（这是选它而非 os.remove 的原因）；
    - 改名后回读校验（目标存在且源已消失）才算成功 —— 本环境「报告成功 ≠ 真的生效」；
    - 在隔离目录写 ``_RESTORE_MANIFEST.tsv``：列1 隔离后路径 / 列2 原始路径（相对 uploads），
      回滚即按列 1→列 2 反向 rename。
    """
    trash_dir = os.path.join(upload_dir, trash_name)
    moved = failed = 0
    manifest: list[tuple[str, str]] = []
    for rel in orphans:
        src = os.path.join(upload_dir, *rel.split("/"))
        dst_rel = f"{trash_name}/{rel}"
        dst = os.path.join(upload_dir, *dst_rel.split("/"))
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(src, dst)
        except OSError as e:
            failed += 1
            logger.warning("隔离失败（文件原样保留）：%s | %s", rel, e)
            continue
        if os.path.exists(dst) and not os.path.exists(src):
            moved += 1
            manifest.append((dst_rel, rel))
        else:
            failed += 1
            logger.warning(
                "隔离后校验不通过（目标存在=%s 源仍在=%s）：%s",
                os.path.exists(dst), os.path.exists(src), rel,
            )
    manifest_path = os.path.join(trash_dir, RESTORE_MANIFEST)
    if manifest:
        os.makedirs(trash_dir, exist_ok=True)
        with open(manifest_path, "w", encoding="utf-8") as fh:
            fh.write(f"# 隔离时间 {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n")
            fh.write(f"# 共 {len(manifest)} 个文件（回滚 = 按列 1 → 列 2 反向 rename）\n")
            fh.write("# 列1 = 隔离后路径（相对 uploads）；列2 = 原始路径（相对 uploads）\n")
            for dst_rel, src_rel in manifest:
                fh.write(f"{dst_rel}\t{src_rel}\n")
    return moved, failed, manifest_path


async def main() -> None:
    ap = argparse.ArgumentParser(description="清理 uploads/attachments/ 下无 DB 引用的孤儿附件")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--quarantine", action="store_true",
                      help="改名隔离到 uploads/_orphan_trash_<日期>/（推荐：可回滚，不释放磁盘）")
    mode.add_argument("--delete", action="store_true", help="直接删除（不可逆，释放磁盘）")
    ap.add_argument("--trash-name", default=None,
                    help=f"隔离目录名（默认 {QUARANTINE_PREFIX}<今天日期>）")
    args = ap.parse_args()

    # 前置守卫：本工具基于本地物理目录比对，对象存储后端下无意义（且会把全量对象误报为孤儿）。
    backend = get_storage_backend()
    if not isinstance(backend, LocalStorageBackend):
        print(f"[中止] 当前存储后端为 {type(backend).__name__}，本工具仅适用于本地磁盘后端。")
        print("       对象存储请改用桶生命周期规则 / 版本化 / 前缀清理策略。")
        sys.exit(2)

    async with engine.connect() as conn:
        db_keys = set((await conn.execute(select(models.Attachment.storage_key))).scalars().all())

    files = _walk_files(UPLOAD_DIR)
    managed_keys = {rel for rel, _ in files if rel.startswith(MANAGED_PREFIX)}
    on_disk = {rel for rel, _ in files}
    orphans, others = _partition(files, db_keys)
    broken = sorted(k for k in db_keys if k not in on_disk)  # DB 有引用但磁盘缺失（破链，仅报告）

    print(f"uploads 根: {UPLOAD_DIR}")
    print(f"清理作用域: {MANAGED_PREFIX}*（其余前缀不处理）")
    print(f"DB 引用: {len(db_keys)} 条 | 磁盘文件: {len(on_disk)} 个（作用域内 {len(managed_keys)} 个）")
    print(f"孤儿（作用域内磁盘有、DB 无）: {len(orphans)} 个")
    for rel in orphans:
        print(f"  - {rel}")
    if broken:
        print(f"破链（DB 有、磁盘无，不处理）: {len(broken)} 条")
        for key in broken:
            print(f"  ! {key}")

    if others:
        counts: dict[str, int] = {}
        for rel in others:
            counts[_top_of(rel)] = counts.get(_top_of(rel), 0) + 1
        print(f"[跳过] 作用域外文件 {len(others)} 个（各自有独立生命周期或本无 DB 引用，不清理）：")
        for top, n in sorted(counts.items()):
            tail = "（隔离目录：确认应用无异常后可整体删除）" if top.startswith(QUARANTINE_PREFIX) else ""
            print(f"  · {top}/  {n} 个{tail}")

    if not orphans:
        print("无孤儿文件，无需清理。")
        return

    if not (args.delete or args.quarantine):
        print("\n[dry-run] 未执行任何写操作。")
        print("  推荐：--quarantine（改名隔离，可一键回滚，不释放磁盘）")
        print("  可选：--delete    （直接删除，不可逆）")
        return

    if args.quarantine:
        trash_name = args.trash_name or f"{QUARANTINE_PREFIX}{dt.datetime.now():%Y%m%d}"
        moved, failed, manifest_path = quarantine(orphans, UPLOAD_DIR, trash_name)
        emptied = _clean_empty_dirs(UPLOAD_DIR, skip_top=trash_name)
        print(f"\n完成（隔离）：改名 {moved} 个孤儿，失败 {failed} 个，清理空目录 {emptied} 个。")
        print(f"隔离目录: {os.path.join(UPLOAD_DIR, trash_name)}")
        if moved:
            print(f"回滚清单: {manifest_path}")
            print("回滚方法：按清单列 1 → 列 2 反向 rename 即可还原（字节未动）。")
        return

    deleted = failed = 0
    for rel in orphans:
        full = os.path.join(UPLOAD_DIR, *rel.split("/"))
        try:
            os.remove(full)
        except OSError as e:
            failed += 1
            logger.warning("删除失败（可能残留）：%s | %s", rel, e)
        else:
            # 环境安全层可能把 os.remove 劫持为「回收站优先、不可用则 fail-closed 静默拒绝」，
            # 不抛异常但文件仍在；删后验证避免误报成功。
            if os.path.exists(full):
                failed += 1
                logger.warning("删除后文件仍存在（可能被环境 safe-delete 拦截）：%s", rel)
            else:
                deleted += 1
                print(f"  删除 {rel}")
    emptied = _clean_empty_dirs(UPLOAD_DIR)
    print(f"完成（删除）：删除 {deleted} 个孤儿文件，失败 {failed} 个，清理空目录 {emptied} 个。")


if __name__ == "__main__":
    asyncio.run(main())
