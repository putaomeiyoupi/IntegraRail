# -*- coding: utf-8 -*-
"""块级向量指纹：判断「库内向量是不是由**当前配置的模型**算出来的」（迁移 0055）。

它解决什么
----------
向量检索的前提是「查询向量与库内向量**在同一向量空间**」。换 embedding 模型后，新的查询向量
与旧库内向量**不在同一空间**，余弦距离失去意义 —— 而**它不会报错**：检索看起来正常工作，
结果却静默错乱（比崩溃更难发现，因为没有异常可抓）。

在迁移 0055 之前，「库内向量是哪个模型算的」**没有任何记录** ⇒ 「是否需要重洗」只能靠人记得。
本模块把这件事变成**系统可判**的事实。

为什么按「块」统计，而不是一个全局标记
------------------------------------
系统允许**单文件重新清洗**（`POST /attachments/{id}/reclean` 与批量版）⇒ 随时可能出现
「一部分块已是新模型、一部分还是老模型」的**混合态**。全局标记在这种情形下**必然撒谎**
（要么说"已是最新"而实际有老块，要么说"需重洗"而实际只有个别块）。
按块统计则**任何时刻都准确**，还能给出「到底有多少块过期」。

判据（`VectorFingerprint.stale`）
--------------------------------
- 存在块「**有向量但模型未知**」⇒ `stale`（指纹功能上线前入库的老块，**保守**视为可能过期）；
- 或存在块的模型 != 当前配置模型 ⇒ `stale`；
- **一块向量都没有** ⇒ **不** `stale`（没有可比的东西：库刚建、或 embedding 从未启用）。

⚠️ `stale` 是**保守**判定：它只能证明「库里存在非当前模型的向量」，
**不能**证明「用当前模型重算会更好」（那取决于模型本身的能力，属另一件事）。

本模块**只读**
--------------
该列的写入点**都在 `app/ingest/pipeline.py`**：① 全流程落块（`process_attachment`）、
② 只重算向量（`reembed_attachment`，迁移 0056 起）。**本模块不写** ——
读取方若另写一份写入逻辑，「哪份是真源」会立刻分叉，故此处只提供查询。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AttachmentCleanChunk
from . import embed as embed_mod


@dataclass(frozen=True)
class VectorFingerprint:
    """库内向量的指纹快照（不可变；由 `compute()` 产出）。

    - ``models``：库内实际出现的模型名（去重、排序）。**空元组**表示一块向量都没有，
      或全部有向量的块都属于「模型未知」那一类（此时看 ``unknown_chunks``）。
    - ``embedded_chunks``：**有向量**的块数（`embedding IS NOT NULL`）。
    - ``unknown_chunks``：有向量但 ``embedding_model IS NULL`` 的块数（老块）。
    - ``total_chunks``：块总数（含未编码/无向量的块）。
    - ``stale_chunks``：需要重算的块数 = 模型未知 + 模型与当前配置不一致。
    """

    current_model: str
    models: tuple[str, ...] = ()
    embedded_chunks: int = 0
    unknown_chunks: int = 0
    total_chunks: int = 0
    stale_chunks: int = 0
    #: 非空时说明本次统计只覆盖了一部分附件（可见范围内），供 UI 措辞使用。
    scope: Optional[str] = None

    @property
    def stale(self) -> bool:
        """是否需要重洗（保守判定，见模块 docstring）。"""
        return self.stale_chunks > 0

    @property
    def not_embedded_chunks(self) -> int:
        """**无向量**的块数（未启用 embedding / 未编码）—— 与「模型未知」是两件事。"""
        return max(0, self.total_chunks - self.embedded_chunks)


async def compute(
    db: AsyncSession,
    *,
    attachment_ids: Optional[Sequence[int]] = None,
) -> VectorFingerprint:
    """统计库内向量指纹。

    - ``attachment_ids=None``（默认）⇒ **全库**口径（设置页用，判断"整库是否需要重洗"）。
    - 传入 id 列表 ⇒ **该范围**口径（供「清洗状态」页按**可见附件**统计）。
      ⚠️ 传空列表 ⇒ 直接返回"无可比对象"的空指纹，**不发出 `IN ()` 查询**
      （避免把"用户一个文件都看不到"误算成"库是干净的"）。

    单次查询完成聚合（按 ``embedding_model`` 分组），不做逐块遍历 —— 全库块数是万级时也无压力。
    """
    cfg = await embed_mod.resolve_config(db)

    scope = []
    if attachment_ids is not None:
        ids = list(attachment_ids)
        if not ids:
            return VectorFingerprint(current_model=cfg.model, scope="attachments")
        scope.append(AttachmentCleanChunk.attachment_id.in_(ids))

    total_chunks = (
        await db.execute(
            select(func.count()).select_from(AttachmentCleanChunk).where(*scope)
        )
    ).scalar() or 0

    # ⚠️ 只统计**有向量**的块：`embedding IS NULL` 表示"从未编码"（未启用 embedding 等），
    #    把它算作"过期"会得出「永远需重洗」的错误结论。
    rows = (
        await db.execute(
            select(AttachmentCleanChunk.embedding_model, func.count())
            .where(AttachmentCleanChunk.embedding.is_not(None), *scope)
            .group_by(AttachmentCleanChunk.embedding_model)
        )
    ).all()

    embedded_chunks = sum(n for _, n in rows)
    models = tuple(sorted({m for m, _ in rows if m}))
    unknown_chunks = sum(n for m, n in rows if not m)
    stale_chunks = unknown_chunks + sum(n for m, n in rows if m and m != cfg.model)

    return VectorFingerprint(
        current_model=cfg.model,
        models=models,
        embedded_chunks=embedded_chunks,
        unknown_chunks=unknown_chunks,
        total_chunks=total_chunks,
        stale_chunks=stale_chunks,
        scope="attachments" if attachment_ids is not None else None,
    )
