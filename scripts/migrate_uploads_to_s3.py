"""存量本地文件 → 对象存储的一次性迁移脚本（审计 P2-9 切换动作的第 3 步）。

背景
----
``app/storage.py`` 的 ``storage_key`` 是**后端无关的逻辑键**（``attachments/{owner_type}/
{owner_id}/{uuid}{ext}`` 等），本地后端把它 join 到 ``UPLOAD_DIR``，S3 后端当作对象名。
所以**切换后端不需要修改任何 DB 值**——切换的全部动作只是：

  1) 代码：``main.py::serve_upload`` 走 ``storage.local_path()/open_bytes()`` 分流（已完成）；
     业务写入（附件 / 到货 / 打印底图 / 物资导入结果）全部经 ``app.storage``（已完成）；
  2) 依赖：``boto3``（已在 requirements.txt）；
  3) **本脚本**：把已落在本地磁盘的历史字节搬到桶里；
  4) 配置：``STORAGE_BACKEND=s3`` + ``STORAGE_S3_*``（就地改 .env 后重启）。

用法（在项目根执行）
--------------------
    python -m scripts.migrate_uploads_to_s3                    # dry-run：列清单 + 目标已存在情况
    python -m scripts.migrate_uploads_to_s3 --apply            # 执行迁移（需 STORAGE_BACKEND=s3）
    python -m scripts.migrate_uploads_to_s3 --apply --skip-existing
    python -m scripts.migrate_uploads_to_s3 --verify-only      # 只核查目标是否齐备（不写）
    python -m scripts.migrate_uploads_to_s3 --key attachments/library/1/xxx.pdf  # 指定键

迁移范围（默认）
----------------
  · ``attachments.*`` 中 **DB 已引用** 的键（Attachment.storage_key）；
  · ``print_templates.bg_key`` 中登记的打印底图键；
  · ``material_import_results/`` 全部文件（**无任何 DB 引用**，但最近一次导入返回给前端的
    下载 URL 指向它们；体积小，一并搬以避免切换后旧链接 404）。
  · ``attachments/`` 下 DB **未引用** 的孤儿文件**默认不迁**（没有任何入口能访问它们）——
    先跑 ``scripts/cleanup_orphan_attachments.py`` 清理更划算；确需一并搬用 ``--include-orphans``。

回滚预案（简版）
---------------
  1. 本脚本**默认不删本地源文件**（``--prune-local`` 才删），因此回滚 = 把 .env 的
     ``STORAGE_BACKEND`` 改回 ``local`` 并重启 —— 一行配置，秒级生效，无需数据搬迁；
  2. 若已用 ``--prune-local`` 删了源文件，回滚须先把对象从桶下载回 ``UPLOAD_DIR``
     （``aws s3 sync s3://<bucket>/<prefix> ./uploads/``），再改回 local；
  3. 灰度期可保留 ``STORAGE_S3_PRESIGN_SECONDS=0``（默认）→ ``url_of()`` 仍返回
     ``/uploads/{key}``，前端契约零改动，回滚不涉及前端。

⚠️ 为什么「新后端稳定运行前不要加 --prune-local」
-------------------------------------------------
``--prune-local`` 在**每个键写后 ``exists()`` 复核通过时删除该键的本地源文件**。它换来的是
磁盘空间，代价是把回滚从「R1：改一行 .env 回 local + 重启」升级为「R2：必须先
``aws s3 sync`` 把全部字节从桶拉回 ``UPLOAD_DIR`` 才能回滚」——恢复时间与数据量成正比。

切换初期下列环节都还没经过实战验证，任何一处出问题都会同时失去本地副本：

  · 桶权限/策略是否最小化正确（写能成功 ≠ 读/预签名/删除都正确）；
  · 出网链路与带宽（NAS/容器网络的稳定性、限流、代理）；
  · ``STORAGE_S3_PRESIGN_SECONDS`` 一旦调大，前端将直接依赖预签名 URL 的正确性与时效；
  · ``scripts/backup_all.sh`` 在非 local 后端下**不再打包附件字节**（只告警），桶侧版本化
    /生命周期/跨区复制是否真的配好，需要在切换后另行验证；
  · ``serve_upload`` 的 ``open_bytes`` 分支在真实浏览器/打印/预览场景下的表现。

结论：本地 ``uploads/`` 副本是切换期唯一的「后悔药」，成本只是暂时多占一份磁盘。建议在
新后端**稳定运行若干天**、且桶侧备份链路已单独验证过之后，再单独执行一次
``--prune-local``（或直接删除本地副本）来回收空间。生产上若本地盘紧张，宁可先扩容。

安全边界
--------
- 源固定为本机 ``UPLOAD_DIR``（本脚本就是为「本地存量 → 桶」而生，不反向）；
- ``--apply`` 要求当前后端**不是** local（否则等于本地拷本地，无意义且会造成假成功）；
- 逐键 try/except：单键失败只计数告警，不中断整批；
- 每键写后 ``exists()`` 复核，避免「报告成功其实没上去」。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

# 允许以 `python -m scripts.migrate_uploads_to_s3` 或直接运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app import models  # noqa: E402
from app.config import UPLOAD_DIR  # noqa: E402
from app.database import engine  # noqa: E402
from app.storage import LocalStorageBackend, get_storage_backend  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("migrate-uploads-to-s3")

# 无 DB 引用但仍在被下载 URL 使用的目录前缀（一并迁移，见模块 docstring）
IMPORT_RESULT_PREFIX = "material_import_results/"
# 附件桶前缀：孤儿判定与 scripts/cleanup_orphan_attachments.py 保持同一作用域
ATTACHMENTS_PREFIX = "attachments/"
PRINT_LIST_CAP = 50


def _walk(root: str) -> dict[str, str]:
    """本地 uploads 根 → {逻辑键: 绝对路径}（逻辑键统一 / 分隔，与 storage_key 对齐）。"""
    out: dict[str, str] = {}
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if fn == ".gitkeep":
                continue
            full = os.path.join(dirpath, fn)
            key = os.path.relpath(full, root).replace(os.sep, "/")
            out[key] = full
    return out


async def _db_referenced_keys() -> tuple[set[str], set[str]]:
    """返回 (DB 引用的对象键, 破链键)。破链 = DB 有引用但磁盘无文件（不迁移，仅报告）。"""
    async with engine.connect() as conn:
        att = set((await conn.execute(select(models.Attachment.storage_key))).scalars().all())
        bg = set(
            (
                await conn.execute(
                    select(models.PrintTemplate.bg_key).where(
                        models.PrintTemplate.bg_key.is_not(None)
                    )
                )
            )
            .scalars()
            .all()
        )
    return {k for k in (att | bg) if k}, set()


def _human(nbytes: int) -> str:
    return f"{nbytes / 1024 / 1024:.1f} MB"


def _group_prefix(key: str) -> str:
    """把逻辑键归到「目录前缀」（取目录部分的前 3 段），用于聚合展示。"""
    directory = key.rsplit("/", 1)[0] if "/" in key else "(uploads 根)"
    return "/".join(directory.split("/")[:3]) + "/"


def _select_candidates(
    local_files: dict[str, str],
    db_keys: set[str],
    *,
    keys: list[str] | None = None,
    include_orphans: bool = False,
    no_import_results: bool = False,
) -> list[str]:
    """待迁移键集合（纯函数，便于单测）。

    - ``keys`` 给定时完全以其为准（忽略其它范围选项）；
    - 默认 = DB 引用且本地存在的键 + ``material_import_results/`` 全部；
    - ``include_orphans`` 才追加 ``attachments/`` 下 DB 未引用的孤儿（与清理脚本同作用域）；
    - 结果去重且保序（DB 引用键在前）。
    """
    if keys:
        return list(dict.fromkeys(keys))
    out = sorted(k for k in db_keys if k in local_files)
    if not no_import_results:
        out += sorted(k for k in local_files if k.startswith(IMPORT_RESULT_PREFIX))
    if include_orphans:
        out += sorted(
            k for k in local_files
            if k.startswith(ATTACHMENTS_PREFIX) and k not in db_keys
        )
    return list(dict.fromkeys(out))


def _print_list(keys: list[str], title: str) -> None:
    print(f"{title}（{len(keys)} 个）：")
    for k in keys[:PRINT_LIST_CAP]:
        print(f"  - {k}")
    if len(keys) > PRINT_LIST_CAP:
        print(f"  … 其余 {len(keys) - PRINT_LIST_CAP} 个省略")


async def main() -> None:
    ap = argparse.ArgumentParser(
        description="把本地 uploads 存量文件迁移到当前配置的对象存储后端（P2-9 切换第 3 步）"
    )
    ap.add_argument("--apply", action="store_true", help="执行迁移（默认 dry-run 只列清单）")
    ap.add_argument("--verify-only", action="store_true", help="只核查目标是否已齐备，不写入")
    ap.add_argument("--skip-existing", action="store_true", help="目标已存在则跳过（默认覆盖并复核）")
    ap.add_argument("--include-orphans", action="store_true",
                    help="连同 attachments/ 下 DB 未引用的孤儿文件一起迁移（默认不迁）")
    ap.add_argument("--no-import-results", action="store_true",
                    help="不迁移 material_import_results/（默认迁移）")
    ap.add_argument("--prune-local", action="store_true",
                    help="⚠️ 每键复核通过后删除本地源文件；删后回滚升级为 R2（须从桶同步回本地），"
                         "新后端稳定运行前不要用。详见模块 docstring")
    ap.add_argument("--key", action="append", default=None,
                    help="只迁移指定逻辑键（可重复）；给定时忽略其它范围选项")
    args = ap.parse_args()

    backend = get_storage_backend()
    is_local = isinstance(backend, LocalStorageBackend)
    local_files = _walk(UPLOAD_DIR)
    db_keys, _ = await _db_referenced_keys()

    print(f"源（本地）: {UPLOAD_DIR} —— 磁盘文件 {len(local_files)} 个")
    print(f"目标后端  : {type(backend).__name__}")

    if args.key:
        candidates = _select_candidates(local_files, db_keys, keys=args.key)
    else:
        candidates = _select_candidates(
            local_files,
            db_keys,
            include_orphans=args.include_orphans,
            no_import_results=args.no_import_results,
        )

    # 破链报告（DB 有、磁盘无）
    broken = sorted(k for k in db_keys if k not in local_files)

    # 未纳入迁移的本地文件（按前缀聚合，避免刷屏；孤儿可先跑清理脚本）
    skipped = sorted(k for k in local_files if k not in set(candidates))

    total_bytes = sum(os.path.getsize(local_files[k]) for k in candidates if k in local_files)
    print()
    print(f"待迁移: {len(candidates)} 个 / {_human(total_bytes)}")

    if broken:
        print()
        _print_list(broken, "⚠️ 破链（DB 有引用、本地已无文件；请先排查，本脚本不处理）")

    if skipped:
        groups: dict[str, int] = {}
        for k in skipped:
            prefix = _group_prefix(k)
            groups[prefix] = groups.get(prefix, 0) + 1
        print()
        print(f"跳过（不在迁移范围）{len(skipped)} 个，按位置聚合：")
        for prefix, n in sorted(groups.items(), key=lambda kv: (-kv[1], kv[0]))[:12]:
            print(f"  · {prefix}  {n} 个")
        print("  （attachments/ 下的孤儿文件默认不迁；可先跑 scripts/cleanup_orphan_attachments.py）")

    if args.verify_only:
        missing = [k for k in candidates if not backend.exists(k)]
        print(f"核查结果：已在目标存在 {len(candidates) - len(missing)} 个，缺失 {len(missing)} 个")
        if missing:
            _print_list(missing, "缺失键")
            sys.exit(1)
        return

    if not args.apply:
        print("\n[dry-run] 未执行迁移。确认无误后加 --apply 执行（建议先 --verify-only 观察一次）。")
        return

    if is_local:
        print("\n[中止] 当前 STORAGE_BACKEND 解析为本地后端 —— --apply 等于本地拷本地，无意义。\n"
              "       请先配置 STORAGE_BACKEND=s3 与 STORAGE_S3_*（.env），再重跑本脚本。")
        sys.exit(2)

    if args.prune_local:
        print("\n⚠️ --prune-local 已启用：每个键复核通过后即删除其本地源文件。\n"
              "   删除后回滚不再是一行配置，而须先把对象从桶同步回 UPLOAD_DIR（R2），\n"
              "   耗时与数据量成正比。首次切换 / 新后端尚未稳定运行时请中止并去掉该参数。\n")

    done = skipped_n = failed = 0
    for i, key in enumerate(candidates, 1):
        src = local_files.get(key)
        if src is None:
            logger.warning("[%d/%d] 本地缺失，跳过：%s", i, len(candidates), key)
            skipped_n += 1
            continue
        if args.skip_existing and backend.exists(key):
            skipped_n += 1
            continue
        try:
            with open(src, "rb") as f:
                data = f.read()
            backend.save_bytes(key, data)
            # 写后复核：环境层可能静默拦截/远端可能丢包，「报告成功」不可信
            if not backend.exists(key):
                raise RuntimeError("写入后目标不存在（复核失败）")
        except Exception as e:  # noqa: BLE001 单键失败不阻断整批
            failed += 1
            logger.warning("[%d/%d] 迁移失败：%s | %s", i, len(candidates), key, e)
            continue
        done += 1
        if args.prune_local:
            try:
                os.remove(src)
            except OSError as e:
                logger.warning("本地源删除失败（保留即可，不影响迁移）：%s | %s", src, e)
        if i % 200 == 0 or i == len(candidates):
            print(f"  进度 {i}/{len(candidates)} …")

    print(f"\n完成：成功 {done} 个，跳过 {skipped_n} 个，失败 {failed} 个。")
    if failed:
        print("⚠️ 存在失败键，请重跑（幂等：已存在者可用 --skip-existing 跳过）后再次 --verify-only。")
    if not args.prune_local and done:
        print("本地源文件已保留（便于回滚）。确认新后端稳定后，可另行清理本地 uploads。")


if __name__ == "__main__":
    asyncio.run(main())
