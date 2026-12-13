# -*- coding: utf-8 -*-
"""附件物理文件的**引用计数删除**（`D25`，2026-09-21 用户拍板）。

用户的设计原话
    「数据库内条目**各存各**，上传一次存一条，但是对应的实体文件**只保留一个**。
     只有这个文件对应的数据库条目**全部删了**，这个文件才能物理删除。」

⇒ 上传时物理文件按**内容寻址**共享（`storage.storage_key_for_content`），
于是**多条 `attachments` 行可以指向同一个 `storage_key`**；
⇒ 因此**任何删除路径都不能直接删物理文件** —— 必须先确认没有别的行还在引用它。

⚠️ **权限与物理文件无关（但「一键多行」必须显式定义语义，别当成不存在）**：
ACL 判定基于 `attachments` **行**（owner_type / owner_id / 标签）⇒ 每行的**可见性各自独立**、
互不影响 —— 这一半永远成立。⚠️ **但反查那一半不成立**：`/uploads/{key}` 这类入口**只拿得到
`storage_key`、拿不到行 id**，必须**从键反查行**再判 ACL；内容寻址下 1 键可被**多行**引用
（且可**跨 owner**）⇒ 反查语义必须**显式定义**，现为「**对任一引用行有权限即可**」
（见 `app/main.py` 的 `/uploads` 路由）。**`R-0087`（2026-09-22）就是这句话被读成
「天然无冲突」而漏掉的缺陷**：原用 `.first()` 任取一行 ⇒ 授权判定不确定、误拒。
⇒ **凡按 `storage_key` 反查行的新代码，一律不得用 `.first()`。**

⚠️ **为什么单独成模块，而不是放进 `storage.py`**：`storage.py` 是**后端无关**的存储层
（Local / S3 / …），**不认识数据库**；引用计数需要查 `attachments` 表 ⇒ 塞进去会把 DB 依赖
灌进存储层。本模块只做「**判引用 + 删文件**」这一件事，供各路由复用（单一真源）。

⚠️ **调用顺序（必须）**：先把**自己那一行**删掉（或改成别的 `storage_key`）并 `flush()`，
**再**调本函数 —— 否则 `count` 会把自己算进去，于是**永远删不掉**：
症状是「附件删了、磁盘文件还在」，属**静默泄漏**（不报错、不告警）。
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import CLEAN_DONE
from .storage import delete_by_key

logger = logging.getLogger("app.attachment_store")


# ---------------------------------------------------------------------------
# 2026-10-23：**同内容清洗结果复用**（调试指南"一次上传绑定 N 台"的配套）
#
# 同一份文件被绑到 N 台设备 ⇒ N 条 `attachments` 行共享一个 `storage_key`。
# 它们的**清洗结果本来就完全相同**（同一份字节）⇒ 只该跑一次抽取/切块/向量化。
#
# ⚠️ 复用判据**只认 `clean_status == 'done'`**：还在队列里的行"结果尚未产生"，
#    复制不到任何东西 ⇒ 那种情况让新行**正常入队**（正确性优先：宁可多跑一次，
#    也不能留一条永远 pending 的行）。
# ---------------------------------------------------------------------------
#: 复用时写进 `clean_note` 的说明（与"真跑过管线"区分，便于事后排查）
REUSE_CLEAN_NOTE = "复用同一份文件的既有清洗结果（内容寻址命中，未重复抽取）"


async def find_clean_source(db: AsyncSession, storage_key: str) -> Optional[models.Attachment]:
    """同内容（同 ``storage_key``）且**已清洗完成**的行；没有则 None。"""
    sid = await db.scalar(
        select(models.Attachment.id)
        .where(
            models.Attachment.storage_key == storage_key,
            models.Attachment.clean_status == CLEAN_DONE,
        )
        .order_by(models.Attachment.id)
        .limit(1)
    )
    if sid is None:
        return None
    return await db.get(models.Attachment, sid)


async def copy_clean_chunks(db: AsyncSession, target_id: int, source_id: int) -> None:
    """把源附件的**清洗块（含向量）**整批复制给目标行 —— 同内容 ⇒ 块与向量完全相同。

    ⚠️ 用裸 SQL 的 ``INSERT ... SELECT`` 而非 ORM 逐行 ``add``：一份指南可切出数百块，
    乘以几百台设备就是**几万行**，Python 侧循环既慢又把向量全量拉进内存。
    ⚠️ 块表有 ``uq_clean_chunks_att_seq`` 唯一约束 ⇒ 目标行**必须原本没有块**
    （新建行天然满足；重洗路径已由 `pipeline.clear_chunks` 先删旧块）。
    """
    await db.execute(
        text(
            """
            INSERT INTO attachment_clean_chunks
                (attachment_id, seq, content, tokens, heading_path,
                 meta_json, embedding, embedding_model, created_at)
            SELECT :target_id, seq, content, tokens, heading_path,
                   meta_json, embedding, embedding_model, now()
              FROM attachment_clean_chunks
             WHERE attachment_id = :source_id
            """
        ),
        {"target_id": target_id, "source_id": source_id},
    )


async def apply_clean_reuse(
    db: AsyncSession, target: models.Attachment, source: models.Attachment
) -> int:
    """把 `source` 的清洗结果整体搬给 `target`，返回**复制的块数**。

    ⚠️ 必须在 `target` 已 flush（有 id）之后调用 —— 块复制要用它的 id。
    ⚠️ 状态置 `done` 而不入队：这就是"第二次其实不用再处理一遍"的落地。
    """
    target.content_text = source.content_text
    target.clean_status = CLEAN_DONE
    target.clean_error = None
    target.clean_note = REUSE_CLEAN_NOTE
    target.clean_detail = source.clean_detail
    await db.flush()
    await copy_clean_chunks(db, target.id, source.id)
    n = await db.scalar(
        select(func.count())
        .select_from(models.AttachmentCleanChunk)
        .where(models.AttachmentCleanChunk.attachment_id == target.id)
    )
    return int(n or 0)


async def count_references(db: AsyncSession, storage_key: str) -> int:
    """当前还有多少条 `attachments` 行引用该物理文件（内容寻址的引用计数）。"""
    return int(
        await db.scalar(
            select(func.count())
            .select_from(models.Attachment)
            .where(models.Attachment.storage_key == storage_key)
        )
        or 0
    )


async def delete_file_if_unreferenced(db: AsyncSession, storage_key: str) -> bool:
    """**仅当没有任何 `attachments` 行引用**时才删物理文件；返回是否真的删了。

    ⚠️ 前置条件见模块 docstring：调用方必须**先删掉（或改掉）自己那行并 `flush()`**。
    ⚠️ 物理文件删除失败**不抛**（只告警）：DB 行已经删了，此时把 500 抛给用户没有意义
    （文件成了孤儿，可由 `scripts/cleanup_orphan_attachments.py` 兜底）——
    这与 `parties.py` / `attachments.py` 既有的 "best-effort" 取舍保持一致。
    """
    n = await count_references(db, storage_key)
    if n:
        logger.debug(
            "[attach-store] 保留物理文件（仍被 %d 条记录引用）：%s", n, storage_key
        )
        return False
    try:
        delete_by_key(storage_key)
    except Exception as e:  # noqa: BLE001  物理删除 best-effort（见 docstring）
        logger.warning(
            "[attach-store] 物理文件删除失败（已成孤儿，可另行清理）：%s：%s", storage_key, e
        )
        return False
    logger.info("[attach-store] 已删除无引用的物理文件：%s", storage_key)
    return True
