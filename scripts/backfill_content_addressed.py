"""存量附件**内容寻址回填**（R-0080：D25 的存量侧）。

背景
----
D25（2026-09-21 用户拍板）把**新上传**改成内容寻址：同一份内容（且同扩展名）在任何 owner
下都得到**同一个键** ⇒ 物理文件只存一份（`storage.storage_key_for_content`）。
但**存量行仍是 uuid 形态**（`storage_key_for` 生成的
``attachments/<owner_type>/<owner_id>/<uuid4hex><ext>``）—— 同一份内容在不同 owner 下
**各存一份**。本工具把存量行重指向内容寻址键，从而把重复字节合并掉。

⚠️ 为什么不写成 Alembic 迁移：本工具需要**读写物理文件**（算 sha256、搬字节）。
   迁移跑在没有 uploads 的环境（CI / 新库）时会直接失败或空转，且不可重跑；
   形态与既有的 `scripts/cleanup_orphan_attachments.py` 同类 ⇒ 保持一致：**独立脚本 + 默认干跑**。

用法（项目根）
-------------
    python -m scripts.backfill_content_addressed             # dry-run：只报告，不写盘不写库
    python -m scripts.backfill_content_addressed --apply     # 执行（幂等，可重跑）

安全顺序（**逐行独立**：任一行失败只跳过该行，不阻断其余，也不半途写库）
---------------------------------------------------------------
    ① 读旧文件 → 算 sha256 → 得目标 blob 键
    ② **先把字节落到 blob**（blob 已存在则跳过；同盘优先 ``os.rename`` 瞬时完成，
       失败（跨盘 / 沙箱拦截）退回复制）
    ③ ② 成功后才更新该行的 ``storage_key``  ← 保证任何时刻「DB 指向的文件都存在」
    ④ 全部行处理完并 **commit 之后**，才删除不再被任何行引用的旧文件 + 清空目录

幂等性
------
- 已是 blob 形态的键 → 跳过；
- 目标 blob 已存在 → 只改行、不搬字节；
- 重复执行结果不变（第二次会报告 0 项待处理）。

⚠️ 仅适用于本地后端（STORAGE_BACKEND=local）：工具要点读物理文件，对象存储下直接拒绝。
⚠️ 前置建议：先 `bash scripts/git_backup.sh` 备份 `.git`；生产库先备份 `uploads/`。
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import datetime as dt
import logging
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.config import UPLOAD_DIR  # noqa: E402
from app.database import engine  # noqa: E402
from app.storage import (  # noqa: E402
    LocalStorageBackend,
    get_storage_backend,
    sha256_hex,
    storage_key_for_content,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("backfill-content-addressed")

#: 内容寻址键的前缀（D25）。已是该前缀的行视为「无需回填」。
BLOB_PREFIX = "attachments/_blobs/"


def is_blob_key(key: str) -> bool:
    return bool(key) and key.startswith(BLOB_PREFIX)


def _clean_empty_dirs(root: str) -> int:
    """自底向上删除 root 下的空目录（不动 root 自身），返回删除数。

    ⚠️ **必须循环**：``os.walk`` 给每个目录的 ``dirnames`` 是**扫描时的快照** ——
    删掉子目录后，父目录当轮的 ``dirnames`` 仍非空 ⇒ **单趟只能删掉「叶子层」**。
    （2026-09-22 写用例时实测：``attachments/<type>/<id>/`` 搬空后，单趟只删 ``<id>``，
      ``<type>`` 与 ``attachments`` 要下一趟才轮到。）
    """
    removed = 0
    while True:
        batch = 0
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            if dirpath == root:
                continue
            if not dirnames and not filenames:
                try:
                    os.rmdir(dirpath)
                except OSError:
                    continue  # 非空 / 权限等，留着即可
                batch += 1
        if not batch:
            return removed
        removed += batch


def _place_blob(
    backend: LocalStorageBackend, root: str, src_path: str, blob_key: str
) -> tuple[bool, str]:
    """把 ``src_path`` 的字节放到 ``blob_key``。返回 (是否成功, 方式说明)。

    同盘优先 ``os.rename``（瞬时、不经 safe-delete 拦截）；跨盘 / 失败则退回复制并**校验长度**。
    blob 已存在时**不覆盖**（内容寻址下同名必然同内容；保留既有的即可）。

    ⚠️ ``root`` 必须显式传入（不读模块级 ``UPLOAD_DIR``）：本函数要拼**目标**物理路径，
       而目标文件此刻还不存在 ⇒ `local_path()` 返回 None、拿不到路径。
       显式传参让本函数可在临时目录里单测，而不必依赖进程级 env 解析结果。
    """
    dst = backend.local_path(blob_key)
    if dst is not None:
        return True, "blob 已存在（未覆盖）"
    dst_abs = os.path.join(root, *blob_key.split("/"))
    try:
        os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
        os.rename(src_path, dst_abs)
    except OSError:
        pass  # 落到复制路径
    else:
        if os.path.isfile(dst_abs) and not os.path.exists(src_path):
            return True, "rename"
        # rename 后回读不合预期（本环境「报告成功 ≠ 真的生效」）⇒ 走复制重来
    try:
        os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
        shutil.copyfile(src_path, dst_abs)
    except OSError as e:
        return False, f"复制失败：{e}"
    if os.path.getsize(dst_abs) != os.path.getsize(src_path):
        return False, "复制后长度不一致"
    return True, "copy"


async def main() -> None:
    ap = argparse.ArgumentParser(description="把存量附件键回填为内容寻址键（R-0080）")
    ap.add_argument("--apply", action="store_true", help="真正执行（默认干跑，只报告）")
    ap.add_argument(
        "--manifest-dir",
        default=None,
        help="回滚清单输出目录（默认 <项目根>/backups）。测试用临时目录时显式指定，避免写进仓库。",
    )
    args = ap.parse_args()

    backend = get_storage_backend()
    if not isinstance(backend, LocalStorageBackend):
        print(f"[中止] 当前存储后端为 {type(backend).__name__}，本工具仅适用于本地磁盘后端。")
        sys.exit(2)

    async with engine.connect() as conn:
        # ⚠️ 这里用**列级 select** 而非 `select(models.Attachment)`：在 `Connection`
        #    （非 Session）上执行 ORM 实体 select 只会拿到**第一列**（id），`.scalars()`
        #    得到的是 int，不是实体 —— 实测踩过。本工具只需 id + storage_key。
        rows = (
            await conn.execute(
                select(models.Attachment.id, models.Attachment.storage_key)
            )
        ).all()
    old_rows = [r for r in rows if not is_blob_key(r.storage_key or "")]
    print(f"attachments 行 = {len(rows)}｜已是内容寻址 = {len(rows) - len(old_rows)}｜待回填 = {len(old_rows)}")

    missing = [r for r in old_rows if backend.local_path(r.storage_key) is None]
    todo = [r for r in old_rows if backend.local_path(r.storage_key) is not None]
    if missing:
        print(f"⚠️ 破链（DB 有、磁盘无）{len(missing)} 条 —— 跳过，仅报告：")
        for r in missing[:20]:
            print(f"   ! id={r.id} {r.storage_key}")

    # 预演：算 sha → 目标键，统计「多少行会合并到同一个 blob」
    plan: list[tuple[int, str, str, int]] = []  # (row_id, old_key, blob_key, size)
    for r in todo:
        local = backend.local_path(r.storage_key)
        with open(local, "rb") as fh:
            digest = sha256_hex(fh.read())
        ext = os.path.splitext(r.storage_key)[1].lower()
        plan.append((r.id, r.storage_key, storage_key_for_content(digest, ext),
                     os.path.getsize(local)))

    by_blob = collections.Counter(b for _, _, b, _ in plan)
    merges = {b: n for b, n in by_blob.items() if n > 1}
    saved = sum(sz for _, _, b, sz in plan if by_blob[b] > 1) - sum(
        sz for b, sz in {b: sz for _, _, b, sz in plan}.items() if b in merges
    )
    print(f"将重指向 {len(plan)} 行 → {len(by_blob)} 个 blob")
    if merges:
        print(f"其中 **{len(merges)} 个 blob 被多行共享**（即真正合并掉的重复）：")
        for b, n in merges.items():
            print(f"   ✖ {n} 行 → {b}")
        print(f"   ⇒ 预计释放 {saved / 1024:.1f} KB")
    else:
        print("无多行共享的 blob（即无重复可合并；本次仅做「键形态归一」）。")

    if not args.apply:
        print("\n[dry-run] 未执行任何写操作。")
        print("  执行：python -m scripts.backfill_content_addressed --apply")
        return

    # ---------- 执行 ----------
    # ⚠️ 先写**回滚清单**：`row_id \t 旧键 \t 新键`。回滚 = 按清单把 storage_key 改回旧键，
    #    再把 blob 复制回旧路径即可（字节未变）。与 cleanup_orphan_attachments 的
    #    `_RESTORE_MANIFEST.tsv` 同一思路：**不可逆动作必须留反向映射**。
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    manifest_dir = args.manifest_dir or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backups"
    )
    os.makedirs(manifest_dir, exist_ok=True)
    manifest_path = os.path.join(manifest_dir, f"content_addressed_rollback_{stamp}.tsv")

    applied: list[tuple[int, str, str]] = []
    failed: list[tuple[int, str, str]] = []
    async with engine.begin() as conn:
        for row_id, old_key, blob_key, _sz in plan:
            local = backend.local_path(old_key)
            if local is None:
                failed.append((row_id, old_key, "执行期旧文件消失"))
                continue
            ok, how = _place_blob(backend, UPLOAD_DIR, local, blob_key)
            if not ok:
                failed.append((row_id, old_key, how))
                continue
            await conn.execute(
                models.Attachment.__table__.update()
                .where(models.Attachment.__table__.c.id == row_id)
                .values(storage_key=blob_key)
            )
            applied.append((row_id, old_key, blob_key))
            logger.debug("id=%s %s → %s（%s）", row_id, old_key, blob_key, how)

    with open(manifest_path, "w", encoding="utf-8") as fh:
        fh.write(f"# 回填时间 {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n")
        fh.write(f"# 共 {len(applied)} 行（回滚 = 按列2 写回 storage_key，再把 blob 字节复制回列2 路径）\n")
        fh.write("# 列1 = attachments.id；列2 = 旧键；列3 = 新键（内容寻址）\n")
        for row_id, old_key, blob_key in applied:
            fh.write(f"{row_id}\t{old_key}\t{blob_key}\n")

    print(f"\n完成（写入）：重指向 {len(applied)} 行，失败 {len(failed)} 行。")
    print(f"回滚清单：{manifest_path}")
    for row_id, key, why in failed:
        print(f"   ✖ id={row_id} {key} | {why}")

    # ---------- 收尾：删除不再被引用 的旧文件 ----------
    # 必须在 commit **之后**重新查一次引用，避免「自己把自己算进去」而永远删不掉。
    async with engine.connect() as conn:
        live = set((await conn.execute(select(models.Attachment.storage_key))).scalars().all())
    reclaimed = 0
    removed = 0
    for _row_id, old_key, _blob in applied:
        if old_key in live:
            continue  # 仍有行引用（理论不该发生，防御式保留）
        p = backend.local_path(old_key)
        if p is None:
            continue
        size = os.path.getsize(p)
        backend.delete_by_key(old_key)
        if backend.local_path(old_key) is None:
            reclaimed += size
            removed += 1
        else:
            logger.warning("旧文件删除后仍存在（可能被环境 safe-delete 拦截）：%s", old_key)
    emptied = _clean_empty_dirs(UPLOAD_DIR)
    print(f"收尾：删除旧文件 {removed} 个（释放 {reclaimed / 1024:.1f} KB），清理空目录 {emptied} 个。")


if __name__ == "__main__":
    asyncio.run(main())
