"""附件检索的**口径唯一真源**：关键字过滤 + 命中片段装配。

（2026-09-18，`docs/INGEST_CLEANING_PLAN.md` 后续）

**为什么必须独立成模块**：同一条搜索口径有两处调用方 —— 主应用
（`routers/attachments.py::_apply_q_filter`，服务 `/attachments` 与 `/attachments/archive`）
与 MCP（`mcp/visible.py::_q_filter`）。二者一旦各写一份，
「主应用搜得到、MCP 搜不到」（或反之）这类漂移**没有任何守卫能抓住**。
`mcp/visible.py` 的模块 docstring 早已声明「q 关键字过滤与 routers/attachments.py 完全一致，
直接 import 其纯函数」，但此前实为**两份独立实现**；本模块把该声明落实为代码，
并由 `tests/test_attachment_query.py` 断言两处委托后编译出的 SQL **逐字相同**。

**匹配范围（四者取 OR）**：

| 字段 | 来源 |
|---|---|
| `title` / `original_name` | 文件级元信息（D-18） |
| `content_text` | 正文快照（含图片 / PDF OCR）—— **2026-09-20（D18）起由后台清洗时抽取并写回**，不再在上传时抽 |
| `attachment_clean_chunks.content` | 清洗管线产出的文本块（**2026-09-18 新增**） |

⚠️ **为什么必须纳入清洗块**：清洗块此前**只写不读**（全仓唯一读点是进度界面的
`count(*)`），而它承载四类 `content_text` 所无的内容 ——
① 存量图片 / 扫描件的 OCR 文本（那几条 `content_text` 为 NULL —— **2026-09-20 D18 起
这个状态还多了"刚上传、后台尚未清洗完"的短暂窗口**；两处都需要本兜底，
见 `TOPICS_contracts.md` 契约 ④）；② step 8 的**图生文描述**（只会写进清洗块）；
③ 去噪 / 去重后的干净文本；④ 脱敏占位符。
不纳入的后果是「清洗产物无法被发现」—— 图生文描述即使入库也搜不到，
`vision.mode=always` 的价值会大打折扣。

⚠️ 用 **EXISTS 子查询而非 join**：一个附件命中多个块时，join 会让它在结果里
**重复出现**（与 `routers/attachments.py::_apply_tag_filters` 同一取舍）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Sequence

from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import credential_guard, models
from .helpers import like_contains

logger = logging.getLogger("app.attachment_query")

#: 命中片段默认窗口（字符）。沿用 MCP server 原 `_snippet` 的默认值，避免展示宽度变化。
DEFAULT_SNIPPET_WINDOW = 400
#: 单次批量取命中块的上限（防「一个高频词命中上千块」把响应撑爆）。
MAX_CHUNK_HIT_ROWS = 200


def apply_q_filter(
    stmt,
    q: Optional[str],
    *,
    include_plaintext: bool = False,
    exclude_isolated: bool = True,
):
    """给附件查询附加「关键字全文检索」条件；**空白关键字 = 原样返回（不过滤）**。

    ⚠️ **本函数是口径唯一真源** —— 调用方（主应用 / MCP）请直接调用它，
    **不要另写一份 `or_(...)`**：那正是本次要消除的漂移源。

    **两档匹配源**（`include_plaintext`）：

    | 档 | 匹配字段 | 用在哪 |
    |---|---|---|
    | `False`（**默认 = 脱敏**） | `title` + `original_name` + **清洗块** | MCP 未开启明文的令牌 |
    | `True`（明文） | 上面三项 + **`content_text`** | 主应用内部检索；已开启明文的 MCP 令牌 |

    ⚠️ **为什么默认 `False`**：`content_text` 是**未脱敏**快照。若脱敏态仍拿它做匹配，
    则「是否命中」本身就泄露了「某段明文存在于某文件」——号码等低熵信息可被**枚举验证**
    （拿一批候选值去搜，命中即证明库里存了它），脱敏随之失效。故脱敏态只匹配脱敏后的清洗块。
    调用方必须**显式**传 `True` 才获得明文匹配（主应用内部检索即如此）。

    **凭据隔离**（`exclude_isolated`，默认 `True`）：

    - 被隔离附件（文件名 / 标题 / 标签名命中凭据关键词，见 `credential_guard`）的**内容**
      不参与匹配（快照与清洗块都被挡住）；
    - 但它的 **`title` / `original_name` 仍可匹配** —— 元信息不算内容，且「可见性」要求
      使用方能发现它的存在（取正文时再明确告知被隔离）；
    - 主应用**显式传 `False`**（内部检索不隔离，见 `credential_guard` 模块 docstring）。

    ⚠️ `content_text` 与清洗块 `content` 都可能为 NULL（前者对不可抽取类型、
    后者在附件尚未清洗时）—— ILIKE 对 NULL 恒假，故不参与命中，OR 短路安全。

    参数 `stmt` 必须是针对 `models.Attachment` 的 select（本函数按
    `Attachment.id` 关联清洗块与标签）。
    """
    kw = (q or "").strip()
    if not kw:
        return stmt
    # B6-02：转义 LIKE 元字符（% / _ / \），与 helpers.like_contains 口径一致
    pat = like_contains(kw)
    clauses = [
        models.Attachment.title.ilike(pat, escape="\\"),
        models.Attachment.original_name.ilike(pat, escape="\\"),
    ]
    if include_plaintext:
        clauses.append(_content_clause(models.Attachment.content_text.ilike(pat, escape="\\"), exclude_isolated))
    clauses.append(_content_clause(_chunk_matches(pat), exclude_isolated))
    return stmt.where(or_(*clauses))


def _content_clause(cond, exclude_isolated: bool):
    """内容类匹配条件：按需叠加「该附件未被凭据隔离」。"""
    if not exclude_isolated:
        return cond
    return and_(cond, not_(isolated_cond()))


def isolated_cond():
    """「该附件被凭据隔离」的 SQL 条件（文件名 / 标题 / 标签名任一命中）。

    ⚠️ **关键词 pattern 直接取 `credential_guard.CREDENTIAL_NAME_PATTERN.pattern`** ——
    保证 SQL 判定（匹配层）与 Python 判定（`credential_guard.is_isolated`，取值层）
    **逐字同源**。两处若各写一份，就会出现「搜得到却取不到」这类无法解释的偏差。

    ⚠️ ⚠️ **两列必须 `coalesce` 成空串再比对** —— 这是本函数唯一的严重陷阱：
    `title` / `original_name` 可以为 **NULL**，而 `NULL ~* pattern` 在 SQL 三值逻辑里
    求值为 **NULL**（既非 true 也非 false）。本条件被 `not_(...)` 包裹后，
    **NULL 会被传染成「不匹配」**，于是「标题为 NULL 的正常文件」的内容匹配也会被否掉
    —— 表现为**搜不到本该搜到的文件**，而且不报任何错。

    实测（2026-09-18）：漏掉 coalesce 时 `kb_search('7788')` 从命中 #42 变成 0 命中，
    且**连 admin 都搜不到**（与权限无关，纯 SQL 语义）。
    ⚠️ 这个 bug **单测抓不到** —— 结构断言（含 `~*`、出现次数）测不出 NULL 语义，
    必须有**真实库行为测试**（见 `tests/api/test_credential_guard_behavior.py`）。
    """
    pat = credential_guard.CREDENTIAL_NAME_PATTERN.pattern
    tag_hit = (
        select(1)
        .select_from(models.AttachmentTag)
        .join(models.LibraryTag, models.LibraryTag.id == models.AttachmentTag.tag_id)
        .where(
            models.AttachmentTag.attachment_id == models.Attachment.id,
            models.LibraryTag.name.op("~*")(pat),
        )
        .exists()
    )
    return or_(
        func.coalesce(models.Attachment.original_name, "").op("~*")(pat),
        func.coalesce(models.Attachment.title, "").op("~*")(pat),
        tag_hit,
    )


def _chunk_matches(pat: str):
    """「该附件存在内容命中关键字的清洗块」子查询（EXISTS，不产生重复行）。"""
    return (
        select(1)
        .where(
            models.AttachmentCleanChunk.attachment_id == models.Attachment.id,
            models.AttachmentCleanChunk.content.ilike(pat, escape="\\"),
        )
        .exists()
    )


async def count_isolated_hits(
    db: AsyncSession, kw: Optional[str], *, include_plaintext: bool = False
) -> int:
    """统计「**被凭据隔离、但其内容确实命中关键字**」的附件数 —— 供**可见提示**。

    ⚠️ 只返回**条数**，不返回文件名也不返回内容：让使用方知道「搜不到不是因为没有」，
    同时不泄露被隔离文档的任何内容。

    ⚠️ 为什么需要它：隔离若静默生效，使用方会以为「库里没有这个资料」而去排查错误方向 ——
    这正是本项目反复强调的「静默无效」陷阱。
    """
    clean = (kw or "").strip()
    if not clean:
        return 0
    pat = like_contains(clean)
    hit_conds = [_chunk_matches(pat)]
    if include_plaintext:
        hit_conds.append(models.Attachment.content_text.ilike(pat, escape="\\"))
    stmt = (
        select(func.count())
        .select_from(models.Attachment)
        .where(isolated_cond(), or_(*hit_conds))
    )
    return int((await db.execute(stmt)).scalar() or 0)


def window_around(text: Optional[str], kw: str, window: int = DEFAULT_SNIPPET_WINDOW) -> Optional[str]:
    """以**首次命中**为中心取窗；**未命中返回 `None`**。

    ⚠️ 与 MCP 原 `_snippet`（2026-09-18 已删除）的关键区别：那个在未命中时会**回落取开头**，
    于是「命中在清洗块」的结果会显示一段与关键字无关的开头，看起来像命中位置、
    实则误导。本函数把「真命中」与「兜底展示」区分开，由调用方决定怎么组合
    （组合规则见 `pick_snippet`）。
    """
    if not text or not kw:
        return None
    i = text.lower().find(kw.lower())
    if i < 0:
        return None
    start = max(0, i - window // 2)
    return text[start : start + window]


def pick_snippet(
    content_text: Optional[str],
    kw: str,
    chunk_hit: Optional[str],
    *,
    window: int = DEFAULT_SNIPPET_WINDOW,
) -> tuple[Optional[str], Optional[str]]:
    """选检索结果的展示片段，返回 ``(片段, 来源)``；来源 = ``content_text`` / ``clean_chunks`` / ``None``。

    优先级（**命中位置优先于兜底展示**）：

    1. `content_text` **真命中** ⇒ 用它的窗口；
    2. 否则若**清洗块命中** ⇒ 用清洗块片段。这一步是必需的（2026-09-18）：
       图片 / 扫描件的文字只存在于清洗块，若不回落，命中这类文件时会显示
       `content_text` 的**开头**（与关键字无关）—— 看起来像命中位置、实则误导；
    3. 都不命中（如只命中标题 / 文件名）⇒ 保留原行为，取 `content_text` 开头，来源 `None`。

    ⚠️ 来源要如实返回：`clean_chunks` 是**脱敏后**的清洗产物（`[手机号]` 等占位符），
    与 `content_text` 的明文快照**不同源**，使用方不该误以为拿到的是原文。
    """
    hit = window_around(content_text, kw, window)
    if hit:
        return hit, "content_text"
    if chunk_hit:
        return chunk_hit, "clean_chunks"
    return (content_text[:window] if content_text else None), None


@dataclass(frozen=True)
class ChunkSnippetHit:
    """一条「附件首个命中清洗块」的片段 + 其来源块定位（2026-12-18 加 seq/meta_json）。

    ``meta_json`` 原样带出、不在此解析 —— 页码 / 块类型的键名真源在 ``ingest/chunk.py``，
    由调用方（MCP server）走 ``parse_geom_meta`` / ``parse_block_meta`` 唯一解析处。
    """
    snippet: str
    seq: int
    meta_json: Optional[str] = None


async def fetch_chunk_snippet_hits(
    db: AsyncSession,
    attachment_ids: Sequence[int],
    kw: Optional[str],
    *,
    window: int = DEFAULT_SNIPPET_WINDOW,
) -> dict[int, ChunkSnippetHit]:
    """批量取「每个附件**首个**命中关键字的清洗块」的片段 + ``seq`` / ``meta_json``。

    为什么批量：一次查询取回全部命中块，避免逐条附件查询（N+1）。MCP 一次最多返回
    20 条，但一次 IN 查询的代价远低于 20 次往返。

    ⚠️ 每附件**只保留首个命中块**（按 `seq` 升序，即文档顺序）—— 展示片段不宜过长，
    且「为什么命中」只需一个例子。上限 `MAX_CHUNK_HIT_ROWS` 防止高频词把结果撑爆。
    ⚠️ 返回的 ``seq`` / ``meta_json`` 只描述**那个首个命中块**（不是整份文件）——
    供调用方据此回答「这段片段出自第几页」，无 meta_json ⇒ 页码未知（不猜）。
    """
    ids = [i for i in attachment_ids if i is not None]
    clean_kw = (kw or "").strip()
    if not ids or not clean_kw:
        return {}
    # B6-07：改为「每附件首个命中块」DISTINCT ON —— 不再用全局 LIMIT 200（命中集中在低 id 附件时
    #   高 id 附件会一行都分不到）；每个附件最多一行，行数上限 == 附件数。
    rows = await db.execute(
        select(
            models.AttachmentCleanChunk.attachment_id,
            models.AttachmentCleanChunk.seq,
            models.AttachmentCleanChunk.content,
            models.AttachmentCleanChunk.meta_json,
        )
        .where(
            models.AttachmentCleanChunk.attachment_id.in_(ids),
            models.AttachmentCleanChunk.content.ilike(like_contains(clean_kw), escape="\\"),
        )
        .distinct(models.AttachmentCleanChunk.attachment_id)
        .order_by(
            models.AttachmentCleanChunk.attachment_id,
            models.AttachmentCleanChunk.seq,
        )
        .limit(len(set(ids)))
    )
    out: dict[int, ChunkSnippetHit] = {}
    for att_id, seq, content, meta_json in rows.all():
        if att_id in out:          # 已有首个命中块 ⇒ 跳过后续（按 seq 升序，先到者即首个）
            continue
        snippet = window_around(content, clean_kw, window)
        if snippet:
            out[att_id] = ChunkSnippetHit(
                snippet=snippet, seq=int(seq or 0), meta_json=meta_json
            )
    return out


async def fetch_chunk_snippets(
    db: AsyncSession,
    attachment_ids: Sequence[int],
    kw: Optional[str],
    *,
    window: int = DEFAULT_SNIPPET_WINDOW,
) -> dict[int, str]:
    """``fetch_chunk_snippet_hits`` 的薄封装：只要片段文本（保持既有调用方兼容）。

    新调用方若需片段来源定位（seq / 页码），直接用 ``fetch_chunk_snippet_hits``。
    """
    hits = await fetch_chunk_snippet_hits(db, attachment_ids, kw, window=window)
    return {aid: h.snippet for aid, h in hits.items()}


async def load_chunk_text(
    db: AsyncSession, attachment_id: int, *, max_chars: int = 30_000
) -> Optional[str]:
    """按 `seq` 拼接某附件的全部清洗块文本；无块返回 `None`。

    用途：`kb_get_file` 取正文时，对 `content_text` 为空的附件（图片 / 扫描件 ——
    其文字只存在于 OCR 后的清洗块里）**回落**到清洗块，避免「搜得到、取不到」的断裂。

    ⚠️ 清洗块是**脱敏后**的文本（`[手机号]` 等占位符），与 `content_text` 的明文
    快照**不同源**；调用方必须把来源如实标出（见 `mcp/server.py::_kb_get_file`
    的 `content_source` 字段），不要让使用方误以为拿到的是原文。
    """
    rows = await db.execute(
        select(models.AttachmentCleanChunk.content)
        .where(models.AttachmentCleanChunk.attachment_id == attachment_id)
        .order_by(models.AttachmentCleanChunk.seq)
    )
    parts = [c for c in rows.scalars().all() if c]
    if not parts:
        return None
    return "\n\n".join(parts)[:max_chars]


async def load_chunk_context(
    db: AsyncSession, attachment_id: int, seq: int, *, context: int = 2
) -> list[tuple[int, str, Optional[str]]]:
    """取某块的**上下文**（`seq` 前后各 `context` 块），按 `seq` 升序返回
    ``(seq, content, meta_json)``。

    用途：MCP 的 `kb_get_chunk` —— 调用方拿到一个命中块后，需要看**前后在讲什么**
    才能判断「这段是不是我要的」。只给单块往往不够：切分边界会把一句话劈开，
    而"这是哪一节里的表格行"这类信息只在邻块里。

    ⚠️ 返回的是**清洗块**文本（脱敏产物），与 `load_chunk_text` 同源，不是原文快照。
    ⚠️ `meta_json` 是**原文**、不在本层解析（键名/取值真源在 `ingest/chunk.py`）——
    本模块只负责取数，解析交给调用方（`mcp.server` 用 `chunk.parse_block_meta`）。
    ⚠️ 不做权限判定：可见性由调用方按附件判定（本函数只负责取数）。
    """
    lo = max(0, int(seq) - max(0, int(context)))
    hi = int(seq) + max(0, int(context))
    rows = await db.execute(
        select(
            models.AttachmentCleanChunk.seq,
            models.AttachmentCleanChunk.content,
            models.AttachmentCleanChunk.meta_json,
        )
        .where(
            models.AttachmentCleanChunk.attachment_id == attachment_id,
            models.AttachmentCleanChunk.seq >= lo,
            models.AttachmentCleanChunk.seq <= hi,
        )
        .order_by(models.AttachmentCleanChunk.seq)
    )
    return [(int(s), c or "", m) for s, c, m in rows.all()]
