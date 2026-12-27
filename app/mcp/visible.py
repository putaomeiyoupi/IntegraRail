"""MCP 检索与可见性（D-20）：只读视图，复刻主应用 /attachments + /attachments/archive 的
「双重校验」口径（业务侧可读 + 标签级 ACL），但按 MCP 账号（其权限决定可见范围）过滤。

复用原则：
- 标签子孙检索 / q 关键字过滤 / tags AND 语义与 routers/attachments.py 完全一致。
  ⚠️ q 关键字过滤自 2026-09-18 起**真正共享实现**（`app/attachment_query.py::apply_q_filter`，
  本模块 `_q_filter` 只是薄壳）—— 此前两边**各写一份**，属「声明与实现不符」：
  一旦漂移就会出现「主应用搜得到、MCP 搜不到」这类**无守卫可抓**的偏差。
- 可见性闸：mcp 账号带 user:manage（super-admin）→ 全放行（与主应用 admin 直通一致）；
  否则对业务桶行做业务侧可读检查 + 对打标行做标签 ACL file_allowed。
  因依赖 require 模块级权限是「整库可读」的前提（本 server 由管理员显式配 mcp 账号），
  此处不再重复校验 library:read——配了 mcp 令牌即代表已获准访问资料库表面。
- 合同级桶（supply_shipment / purchase_arrival）自 2026-09-11 起为**逐合同精确判定**：
  与 Web 读闸 ``routers/attachments.py::_ensure_attachment_access`` 同一判定真源
  （``contract_acl.contract_is_visible``，即 ``(全局 ∪ grant) − deny``），DENY 会被收回、
  仅 GRANT 亦可见。审计 §5.2 缺口 1「MCP 合同级越权」由此关闭。

本模块只做读查询，所有查询包在调用方 READ ONLY 语义事务内（不 commit/rollback）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence

from sqlalchemy import and_, not_, or_, select, ColumnElement
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .. import attachment_query, models
from ..ingest import chunk as chunk_mod
from ..ingest import rerank as rerank_mod
from ..permissions import ADMIN_CODE, has_permission
from ..library_perm import build_acl_from_db, ACCESS_READ
from ..contract_acl import ContractType, contract_is_visible, load_contract_perms
from ..archive_tags import ARCHIVE_OWNER_TYPES
from .auth import McpAuthError

# 资料库自有桶（文件直接归属资料库，owner_type=library、owner_id=1）
LIB_OWNER = "library"


def _q_filter(
    stmt,
    q: Optional[str],
    *,
    include_plaintext: bool = False,
    exclude_isolated: bool = True,
):
    """关键字过滤（与主应用同口径），**薄壳** —— 实现是
    `app/attachment_query.py::apply_q_filter`（口径唯一真源）。

    ⚠️ 默认 `include_plaintext=False`：只匹配 `title` / `original_name` / **清洗块**。
    MCP 是**对外**供料面，若拿未脱敏的 `content_text` 参与匹配，
    「是否命中」本身就泄露了「某段明文存在于某文件」（号码等可枚举验证）。
    是否放行明文由调用方按 `mcp/auth.py::plaintext_allowed(user)` 传入。

    ⚠️ 默认 `exclude_isolated=True`（**MCP 语义**）：排除**凭据类整篇隔离**文档的**内容**匹配
    （见 `app/credential_guard.py`）；主应用侧显式传 `False`（内部不隔离）。
    """
    return attachment_query.apply_q_filter(
        stmt, q, include_plaintext=include_plaintext, exclude_isolated=exclude_isolated
    )


async def _tag_filter(stmt, db: AsyncSession, tag_ids: Optional[list[int]]):
    """tags 过滤：逐标签取「自身+子孙」，文件须在每个集合都命中（AND，与 attachments 一致）。"""
    if not tag_ids:
        return stmt
    for tid in tag_ids:
        ids = await _tag_descendants(db, tid)
        if not ids:
            return stmt.where(False)
        stmt = stmt.where(
            select(1).where(
                models.AttachmentTag.attachment_id == models.Attachment.id,
                models.AttachmentTag.tag_id.in_(ids),
            ).exists()
        )
    return stmt


async def _tag_descendants(db: AsyncSession, tag_id: int) -> set[int]:
    """tag_id 及其全部子孙 id（父标签命中全部子孙挂载）。"""
    tree = (await db.execute(select(models.LibraryTag))).scalars().all()
    children_of: dict[int, list[int]] = {}
    for t in tree:
        if t.parent_id is not None:
            children_of.setdefault(t.parent_id, []).append(t.id)
    if tag_id not in {t.id for t in tree}:
        return set()
    out = {tag_id}
    stack = list(children_of.get(tag_id, []))
    while stack:
        c = stack.pop()
        if c in out:
            continue
        out.add(c)
        stack.extend(children_of.get(c, []))
    return out


#: `search_kb` 单桶最多扫描行数（B5-05）：极端 ACL 收窄下避免无界扫描整表。
_SEARCH_KB_SCAN_CAP = 400


async def _visible_bucket(
    db: AsyncSession, user: models.User, base_stmt, *,
    limit: int, memo: dict, admin: bool,
) -> list[models.Attachment]:
    """按 id 升序边扫边过滤，凑满 `limit` 条可见即停（B5-05：不再先 `LIMIT limit` 后过滤）。"""
    if admin:
        return list((await db.execute(base_stmt.limit(limit))).scalars().all())
    out: list[models.Attachment] = []
    last_id = 0
    scanned = 0
    page = max(limit, 20)
    while len(out) < limit and scanned < _SEARCH_KB_SCAN_CAP:
        batch = (await db.execute(
            base_stmt.where(models.Attachment.id > last_id)
            .order_by(models.Attachment.id).limit(page)
        )).scalars().all()
        if not batch:
            break
        scanned += len(batch)
        last_id = int(batch[-1].id)
        for r in batch:
            if await _biz_readable(db, user, r, memo=memo):
                out.append(r)
                if len(out) >= limit:
                    break
    return out


async def search_kb(
    db: AsyncSession,
    user: models.User,
    *,
    q: Optional[str] = None,
    tag_ids: Optional[list[int]] = None,
    owner_types: Optional[list[str]] = None,
    limit: int = 10,
    include_library: bool = True,
    include_archive: bool = True,
    include_plaintext: bool = False,
    exclude_isolated: bool = True,
) -> list[models.Attachment]:
    """全库检索：资料库自有文件（library）+ 已归档业务附件（archive）。

    可见性（与主应用一致）：
    - library 行：非 super-admin 时打标行须过标签 ACL（未配置授权树开放）；
    - archive 行：先业务侧可读闸（material→party:read、supply_shipment/purchase_arrival→
      所属合同 ACL；super-admin 直通），再标签 ACL。
    注：本 server 检索范围不含「无标签的未归档业务附件」（那些不在资料库表面）。

    ⚠️ `include_plaintext`（0053）：**默认 False = 只按脱敏内容匹配**。
    置 True 须由调用方用 `mcp/auth.py::plaintext_allowed(user)` 判定后传入 ——
    **不要**在这里自己读 `user.mcp_allow_plaintext`（会漏掉权限码那一半判定）。

    ⚠️ `exclude_isolated`（默认 True）：排除**凭据类整篇隔离**文档的内容匹配。
    隔离文档仍可被**标题 / 文件名**匹配（元信息不算内容），取正文时再明确告知被隔离。
    **可见性由调用方负责**（`kb_search` 返回 `isolated_hits` 计数）—— 本函数只负责过滤，
    静默过滤会制造「搜不到却不知道为什么」。
    """
    limit = max(1, min(int(limit or 10), 20))
    rows: list[models.Attachment] = []
    #: 本次调用级复用槽（archive 与 library 两处 `_biz_readable` 共用）：
    #: 判定要装载 ACL / 合同权限行，逐行重建代价高（limit≤20，最坏 20 次全量装载）。
    #: ⚠️ archive 分支内的 `memo: dict = {}` 会重置它（只损失复用效率，不影响结论）。
    memo: dict = {}

    if include_library and (not owner_types or LIB_OWNER in owner_types):
        stmt = select(models.Attachment).where(
            models.Attachment.owner_type == LIB_OWNER
        ).order_by(models.Attachment.id)
        stmt = _q_filter(
            stmt, q, include_plaintext=include_plaintext, exclude_isolated=exclude_isolated
        )
        stmt = await _tag_filter(stmt, db, tag_ids)
        # B5-05：边扫边过滤（凑满 limit 条可见才停），不再 `LIMIT limit` 后过滤。
        rows.extend(await _visible_bucket(
            db, user, stmt, limit=limit, memo=memo,
            admin=has_permission(user, ADMIN_CODE)))

    if include_archive and (not owner_types or any(o in ARCHIVE_OWNER_TYPES for o in owner_types)):
        want = [o for o in (owner_types or list(ARCHIVE_OWNER_TYPES))
                if o in ARCHIVE_OWNER_TYPES]
        stmt = select(models.Attachment).where(
            models.Attachment.owner_type.in_(want)
        ).order_by(models.Attachment.id)
        stmt = _q_filter(
            stmt, q, include_plaintext=include_plaintext, exclude_isolated=exclude_isolated
        )
        stmt = await _tag_filter(stmt, db, tag_ids)
        # 归档定义：须带 ≥1 标签（与 /attachments/archive 无过滤时一致）
        if not tag_ids:
            stmt = stmt.where(
                select(1).where(
                    models.AttachmentTag.attachment_id == models.Attachment.id
                ).exists()
            )
        # B5-05：同 library 桶 —— 边扫边过滤（memo 复用项目树/合同权限上下文）
        rows.extend(await _visible_bucket(
            db, user, stmt, limit=limit, memo=memo,
            admin=has_permission(user, ADMIN_CODE)))

    # 统一按 id 去重排序后截断（library+archive 可能重叠或超限）
    seen: dict[int, models.Attachment] = {}
    for r in rows:
        seen.setdefault(r.id, r)
    ordered = sorted(seen.values(), key=lambda r: r.id)
    return ordered[:limit]


# ---------------------------------------------------------------------------
# 块级检索（step 6a，2026-09-18）
# ---------------------------------------------------------------------------
#: 检索模式标注（`search_clean_chunks` 的第二个返回值）。**必须如实透给调用方**。
RETRIEVAL_VECTOR = "vector"
RETRIEVAL_KEYWORD = "keyword_only"
RETRIEVAL_HYBRID = "vector+keyword"
RETRIEVAL_FILTER_ONLY = "filter_only"


@dataclass
class ChunkSearchResult:
    """块级检索结果 = 命中 + **检索模式标注** + **重排标注**。

    ⚠️ `rerank` / `rerank_degraded_reason` 与 `retrieval` **同构：必须显式标注**，
    不让调用方把「没重排」误读成「重排过了、结果就是这样」。

    - `rerank="llm"`  ⇒ 已用 LLM 做 listwise 重排（顺序 = 模型判定的相关性）；
    - `rerank="none"` ⇒ **未重排**（保持向量 / 字面原顺序），原因见 `rerank_degraded_reason`。

    ⚠️ 提供 `__iter__` **仅为兼容既有的 2 元解包**（`hits, retrieval = await ...`）；
    新代码一律用属性访问 —— 解包形式拿不到 `rerank`。
    """

    hits: list[ChunkHit]
    retrieval: str
    rerank: str = "none"
    rerank_degraded_reason: Optional[str] = None

    def __iter__(self):
        return iter((self.hits, self.retrieval))


@dataclass
class ChunkHit:
    """一条块级命中：块 + 所属附件 + 命中方式。

    ⚠️ `content` 是**清洗块**原文 —— 与 `attachments.content_text`（**未脱敏**快照）
    **不同源**：清洗块经 `ingest/clean.py` 做过 PII 脱敏（`[手机号]` 等占位符）。
    调用方不得把它当原文（PII 双轨制，见 `TOPICS_contracts.md` 契约 ④）。
    """
    attachment_id: int
    seq: int
    content: str
    attachment: "models.Attachment"
    #: 余弦距离（0 最近，2 最远）；**仅向量召回时为数值**，字面检索时为 None
    distance: Optional[float] = None
    #: 本条是怎么命中的（取值见 `RETRIEVAL_*`）
    match: str = RETRIEVAL_KEYWORD
    #: 块类型（F5a，2026-09-21）：`paragraph` / `list` / `table`；取值真源
    #: `ingest/chunk.py::BLOCK_*`。**由 `meta_json` 派生**（此处不重算类型）。
    #: ⚠️ ``None`` = **未知**（F5a 之前清洗的老块 / meta_json 缺失或损坏）——
    #: 调用方**不得**把 None 当 `paragraph`（"没标过" ≠ "判过是段落"，同 `parse_block_meta` 的纪律）。
    block_type: Optional[str] = None
    #: 是否表格块；与 `block_type == "table"` **同批写入、必然一致**。
    is_table: Optional[bool] = None
    #: 来源页码（1 基）—— `F5b` 几何映射写入 `meta_json.page`，此处由
    #: `chunk.parse_geom_meta` 派生（与 bbox 同一唯一解析处）。
    #: ⚠️ ``None`` = **没有可信页码**（老块 / 文本层或 Office / 表格结构化或 VLM 转写替换过
    #: 文本 / 对齐判据不满足）—— 不得回落成 1（"宁可缺席不可猜错"，同 block_type=None 纪律）。
    page: Optional[int] = None

    @property
    def score(self) -> Optional[float]:
        """余弦相似度 = ``1 - distance``（越大越相关）；字面检索时为 ``None``。

        ⚠️ 只在**同一次**向量检索的结果之间可比 —— 别把 `keyword_only` 模式的
        `None` 当成 0，也别把不同查询的 score 混在一起排序。
        """
        return None if self.distance is None else 1.0 - float(self.distance)


def _coerce_embedding(embedding: Optional[Sequence[float]]) -> Optional[list[float]]:
    """把调用方给的查询向量规整成 ``list[float]``；**显式拒绝字符串**。

    ⚠️ 为什么必须挡字符串（2026-09-18 实测踩到）：pgvector 的 `Vector` 只接受浮点序列。
    若调用方用**原生 SQL**（`text("SELECT embedding …")`）或 JSON 反序列化拿到向量，
    得到的是 pgvector 的**文本表示**（`'[0.1,0.2,…]'`）—— 直接传进来时 pgvector 会把它
    当可迭代对象逐**字符**转 float，抛
    `ValueError: could not convert string to float: '['`，
    跟「向量维度不对」这类真问题完全看不出关系（本次就因此多耗了一轮排查）。

    此处**不猜也不解析**（解析要遍历上千个数字）—— 明确报错并把修法写在消息里。
    """
    if embedding is None:
        return None
    if isinstance(embedding, (str, bytes)):
        raise TypeError(
            "embedding 必须是浮点序列（List[float]），不能是字符串："
            "原生 SQL / JSON 取到的向量是 pgvector 的文本表示 '[…]'，"
            "请改用 ORM 查询 embedding 列，或先自行 json.loads"
        )
    return [float(v) for v in embedding]


def _bucket_cond(
    *,
    owner_types: Optional[list[str]],
    include_library: bool,
    include_archive: bool,
    has_tag_filter: bool,
):
    """「所属附件在本次检索范围内」的条件（library 桶 ∪ archive 桶）；两桶都不要时返回 None。

    ⚠️ 与 `search_kb` 的**有意差异**：那边分两次查询（每桶各自 `limit` 后再合并），
    这里必须**一次查询** —— 块级结果要按**全局**距离排序，分桶查会让「跨桶最近的块」
    被桶内 limit 提前截掉（排序语义失效）。
    ⚠️ archive 桶「须带 ≥1 标签」与 `/attachments/archive` 同定义：仅在**未指定
    `tag_ids`** 时追加（指定了标签本身就等于已归档）。
    """
    conds = []
    if include_library and (not owner_types or LIB_OWNER in owner_types):
        conds.append(models.Attachment.owner_type == LIB_OWNER)
    if include_archive and (not owner_types or any(o in ARCHIVE_OWNER_TYPES for o in owner_types)):
        want = [o for o in (owner_types or list(ARCHIVE_OWNER_TYPES)) if o in ARCHIVE_OWNER_TYPES]
        # R-0320：in_() 返回 BinaryExpression，and_() 返回 ColumnElement —— 同族但不相等
        arc: "ColumnElement[bool]" = models.Attachment.owner_type.in_(want)
        if not has_tag_filter:
            arc = and_(
                arc,
                select(1).where(models.AttachmentTag.attachment_id == models.Attachment.id).exists(),
            )
        conds.append(arc)
    if not conds:
        return None
    return or_(*conds)


async def search_clean_chunks(
    db: AsyncSession,
    user: models.User,
    *,
    q: Optional[str] = None,
    embedding: Optional[Sequence[float]] = None,
    tag_ids: Optional[list[int]] = None,
    owner_types: Optional[list[str]] = None,
    limit: int = 10,
    include_library: bool = True,
    include_archive: bool = True,
    exclude_isolated: bool = True,
    max_rows: Optional[int] = None,
    rerank_query: Optional[str] = None,
) -> ChunkSearchResult:
    """**块级**检索（step 6a）：pgvector 向量召回 + 可选关键字过滤 + 可见性闸。

    与 `search_kb`（**附件级**）的分工：
    - `search_kb` 回答「**哪份文件**里有」—— 按附件去重、每份给一个片段；
    - 本函数回答「**具体哪一段**」—— 按块返回，带 `seq`（文档内位置）与距离，
      使调用方能直接引用 / 续读上下文，不必先拉整份文件。

    **检索模式**（返回值第二个元素，取值见 `RETRIEVAL_*`）：

    | 输入 | 模式 | 语义 |
    |---|---|---|
    | `embedding` 有、`q` 空 | `vector` | 按余弦距离升序取最近块 |
    | `embedding` 有、`q` 有 | `vector+keyword` | **AND**：向量排序 + 内容须含关键字 |
    | `embedding` 无、`q` 有 | `keyword_only` | 纯字面（`content ILIKE`） |
    | 两者都无 | `filter_only` | 仅按标签 / 来源列块（与 `search_kb` 的「q 空」对称） |

    ⚠️ **`keyword_only` 就是 B 方案退化态**（embedding 服务不可用时，用户已拍板）：
    结果照给，但模式**必须**显式标注 —— 静默降级会让调用方把「只搜了字面」
    误读成「语义检索也跑了、确实没有」。

    ⚠️ **两条与附件级检索的语义差异**（改前务必读懂）：

    1. **凭据隔离在这里是「整块排除」**，而不是「只排除内容匹配」。
       `apply_q_filter` 中被隔离附件仍可被**标题 / 文件名**命中（元信息不算内容）；
       而本函数**返回的就是块内容** ⇒ `exclude_isolated=True`（默认）时把被隔离附件的块
       **全部剔除**，与 `q` 是否为空无关。
    2. **块内容恒为脱敏版**（PII 双轨制）⇒ 本函数**没有** `include_plaintext` 参数：
       无论令牌是否开启明文，块级检索都只能拿到脱敏文本。这不是缺陷，是刻意不同源。

    **可见性**：命中块必须通过「块继承所属附件可见性」的闸（`_biz_readable`，
    super-admin 直通）。实现上**先召回候选块、再对去重后的附件逐个判定** ——
    不做逐块判定（200 块往往只对应十几份附件，逐块装载 ACL 是纯浪费）。

    ⚠️ 因此**召回上限 `max_rows`（默认 `MAX_CHUNK_HIT_ROWS`=200）先于可见性过滤生效**：
    极端情况下（前 200 块恰好都属于不可见附件）返回条数会少于 `limit`。
    这是刻意的「不越权也不伪造」—— **不要**改成「过滤后不足就再扩大召回」。
    ✅ **与 `search_kb` 现已一致**（2026-09-18 收敛，commit `685e876`）：两者对 **library 行都走
    标签 ACL**。历史：本函数先收紧；`search_kb` 的 library 分支当时**未做任何权限判定**
    （与其模块 docstring 的声明不符 ⇒ 潜在越权读到标题/片段）⇒ 用户拍板「选 B = 按声明修」，
    `search_kb` 已同步（判定同源 `_biz_readable`，super-admin 直通 + memo 复用）。

    **纯向量检索会返回「最近的 N 块」，无论是否真的相关**（不做距离阈值过滤，
    以免静默剔除）。调用方若需要相关度门槛，用 `hit.score` 自行过滤。

    **重排（rerank，2026-09-18）**：向量召回是双塔（query 与块各自编码），「语义相关但用词
    相差大」的块容易排在 3–8 名 ⇒ 启用后在**可见性过滤之后**对候选做一次 LLM listwise 重排，
    再取前 `limit` 条。返回值里的 `rerank` 字段**必须看**：`"none"` = 本次**没排**
    （原因见 `rerank_degraded_reason`，如未启用 / 服务不可达 / 输出不完整判废）。
    ⚠️ 重排**不改动向量库、也不新增召回**（候选仍来自上面的 SQL），故对它的信任边界
    与 `retrieval` 一致：它是**排序增强**，不是「更全」。
    """
    lim = max(1, min(int(limit or 10), 20))
    cap = max(1, int(max_rows or attachment_query.MAX_CHUNK_HIT_ROWS))
    # 重排配置：**每次调用重解析** ⇒ 界面改了下一次检索即生效（与 embedding / 图生文同机制）。
    # ⚠️ 未启用时 `recall_target == lim` ⇒ 下面收集候选的口径与改动前**逐字一致**。
    rerank_cfg = await rerank_mod.resolve_config(db)
    recall_target = min(cap, max(lim, rerank_cfg.top_n)) if rerank_cfg.enabled else lim
    kw = (q or "").strip()
    emb = _coerce_embedding(embedding)
    if emb is None and not kw:
        mode = RETRIEVAL_FILTER_ONLY
    elif emb is None:
        mode = RETRIEVAL_KEYWORD
    elif kw:
        mode = RETRIEVAL_HYBRID
    else:
        mode = RETRIEVAL_VECTOR

    bucket = _bucket_cond(
        owner_types=owner_types,
        include_library=include_library,
        include_archive=include_archive,
        has_tag_filter=bool(tag_ids),
    )
    if bucket is None:
        return ChunkSearchResult([], mode)

    chunk_t = models.AttachmentCleanChunk
    stmt = (
        select(chunk_t, models.Attachment)
        .join(models.Attachment, models.Attachment.id == chunk_t.attachment_id)
        # 预取 tags：_tag_acl_allowed 要读 att.tags，async 下懒加载会炸（MissingGreenlet）
        .options(selectinload(models.Attachment.tags))
        .where(bucket)
    )
    stmt = await _tag_filter(stmt, db, tag_ids)
    if exclude_isolated:
        stmt = stmt.where(not_(attachment_query.isolated_cond()))
    if kw:
        stmt = stmt.where(chunk_t.content.ilike(f"%{kw}%"))
    if emb is not None:
        dist = chunk_t.embedding.cosine_distance(emb)
        stmt = stmt.where(chunk_t.embedding.is_not(None)).add_columns(
            dist.label("_distance")
        ).order_by(dist)
    else:
        stmt = stmt.order_by(models.Attachment.id, chunk_t.seq)

    rows = (await db.execute(stmt.limit(cap))).all()
    if not rows:
        return ChunkSearchResult([], mode)

    # 可见性：先对**去重后的附件**判定一次，再按原顺序过滤块（memo 复用，与 search_kb 同源）
    atts: dict[int, models.Attachment] = {}
    for row in rows:
        atts.setdefault(row[1].id, row[1])
    if has_permission(user, ADMIN_CODE):
        allowed: set[int] = set(atts)
    else:
        memo: dict = {}
        allowed = set()
        for aid, att in atts.items():
            if await _biz_readable(db, user, att, memo=memo):
                allowed.add(aid)

    # 收集候选：启用重排时多留一些（`recall_target`）交给重排挑；未启用时等价于旧逻辑。
    pool: list[ChunkHit] = []
    for row in rows:
        att = row[1]
        if att.id not in allowed:
            continue
        # 块类型：从 meta_json **派生**（键名/取值真源在 chunk 模块，此处不重算）。
        # ⚠️ 老块（F5a 之前清洗的）会得到 (None, None) = 未知 —— 属**预期**，不是缺陷。
        # ⚠️ 刻意**显式**赋两个关键字参数，不用 `*parse_block_meta(...)` 解包：
        #    解包会与 dataclass 的**字段顺序**耦合，日后调序即静默错位。
        b_type, b_table = chunk_mod.parse_block_meta(row[0].meta_json)
        # 页码（F5b）：与块类型同性质 —— 从 meta_json 派生、走唯一解析处；
        # 无可信坐标时 parse_geom_meta 返回 (None, None) ⇒ page=None（不猜）。
        _bbox, page = chunk_mod.parse_geom_meta(row[0].meta_json)
        pool.append(
            ChunkHit(
                attachment_id=att.id,
                seq=int(row[0].seq),
                content=row[0].content or "",
                attachment=att,
                distance=(float(row[2]) if emb is not None and row[2] is not None else None),
                match=mode,
                block_type=b_type,
                is_table=b_table,
                page=page,
            )
        )
        if len(pool) >= recall_target:
            break

    # 重排：**只在「召回之后」这一层**工作 ⇒ 不碰向量库（停用 / 换模型都不需要重洗）。
    # `rerank_documents` 自带全部触发判据与护栏（enabled / 候选<2 / 空查询 / 完整性判废），
    # 任何失败都返回「未重排」+ 原因 ⇒ 这里保持原顺序，绝不阻断检索。
    # ⚠️ 重排用 `rerank_query`（调用方传原始查询），**不是** `kw` —— semantic 模式下
    #    调用方刻意不把 q 交给 SQL（见 `_kb_search_chunks`），用 kw 会得到空查询 ⇒
    #    **默认模式永远不触发重排**（2026-09-18 端到端脚本抓到的真实缺陷）。
    outcome = await rerank_mod.rerank_documents(
        rerank_cfg, rerank_query or kw, [h.content for h in pool]
    )
    if outcome.applied and outcome.order:
        pool = [pool[i] for i in outcome.order]

    return ChunkSearchResult(
        hits=pool[:lim],
        retrieval=mode,
        rerank=outcome.mode,
        rerank_degraded_reason=outcome.reason,
    )


async def _biz_readable(
    db: AsyncSession,
    user: models.User,
    att: models.Attachment,
    *,
    memo: Optional[dict] = None,
) -> bool:
    """archive 业务桶行的业务侧可读检查（复刻 _archive_visible_rows 语义）。

    ``memo``：调用方（search_kb 行循环）传入的本次调用级复用槽，缓存 project ACL 上下文
    （见 ``_commissioning_visible``）与合同级权限行（见 ``_contract_visible``）。
    缺省 None = 不缓存，行为与本优化前一致。
    """
    # 标签 ACL：文件全部标签须放行读（含 library/project 之外的归档行）
    if att.owner_type in ARCHIVE_OWNER_TYPES:
        if not await _tag_acl_allowed(db, user, att):
            return False
        # 业务侧可读（material 桶 → party 桶全局读；shipment/arrival/transfer/signoff → 合同 ACL；
        # commissioning_record → 模块码 + 项目节点 ACL，Q2）
        if att.owner_type == "material":
            return has_permission(user, "party:read")
        if att.owner_type in ("supply_shipment", "purchase_arrival", "supply_transfer", "purchase_signoff"):
            return await _contract_visible(db, user, att, memo=memo)
        if att.owner_type == "commissioning_record":
            return await _commissioning_visible(db, user, att, memo=memo)
        if att.owner_type == "asset":
            # B5-04：与 Web `_ensure_attachment_access` 的 asset 分支同口径
            return (has_permission(user, "warehouse:read")
                    and await db.get(models.InventoryAsset, att.owner_id) is not None)
        if att.owner_type == "commissioning_guide":
            # B5-04：owner_id = 设备 id；模块码 + 设备所在项目节点读 ACL
            return await _commissioning_guide_visible(db, user, att, memo=memo)
        return True
    return await _tag_acl_allowed(db, user, att)


async def _commissioning_guide_visible(
    db: AsyncSession,
    user: models.User,
    att: models.Attachment,
    *,
    memo: Optional[dict] = None,
) -> bool:
    """调试指南附件（owner_id = 设备 id）业务读闸：commissioning:read + 设备节点读 ACL。"""
    if has_permission(user, ADMIN_CODE):
        return True
    if not has_permission(user, "commissioning:read"):
        return False
    dev = await db.get(models.Device, att.owner_id)
    if dev is None:
        return False
    from ..commissioning_perm import ACCESS_READ, build_project_acl_from_db
    ctx = (memo or {}).get("project")
    if ctx is None:
        ctx = await build_project_acl_from_db(db)
        if memo is not None:
            memo["project"] = ctx
    return ctx.node_allowed(user.id, dev.project_node_id, ACCESS_READ)


async def _commissioning_visible(
    db: AsyncSession,
    user: models.User,
    att: models.Attachment,
    *,
    memo: Optional[dict] = None,
) -> bool:
    """调试记录附件业务侧读闸：模块码 commissioning:read + 记录→设备→宿主节点 ACL。

    与 app/routers/attachments.py::_ensure_attachment_access 的 commissioning_record
    分支同口径（单一判定源 commissioning_perm.py）；避免 MCP 检索绕过 Web 读闸泄漏。

    ``memo``（P0-2(c)）：非 None 时把本次构建的 project ctx 存进 ``memo["project"]`` 复用，
    消掉「逐行重建」；None 时保持原语义（每次重建）。
    """
    if has_permission(user, ADMIN_CODE):
        return True
    if not has_permission(user, "commissioning:read"):
        return False
    rec = await db.get(models.CommissioningRecord, att.owner_id)
    if rec is None:
        return False
    dev = await db.get(models.Device, rec.device_id)
    if dev is None:
        return False
    from ..commissioning_perm import ACCESS_READ, build_project_acl_from_db
    ctx = (memo or {}).get("project")
    if ctx is None:
        ctx = await build_project_acl_from_db(db)
        if memo is not None:
            memo["project"] = ctx
    return ctx.node_allowed(user.id, dev.project_node_id, ACCESS_READ)


async def _tag_acl_allowed(db: AsyncSession, user: models.User, att: models.Attachment) -> bool:
    """标签级 ACL：文件全部标签须放行读（未配置授权的树保持开放）。"""
    if has_permission(user, ADMIN_CODE):
        return True
    if not (att.tags or []):
        return True
    ctx = await build_acl_from_db(db)
    if not ctx.configured_roots:
        return True
    return ctx.file_allowed(user.id, [t.id for t in att.tags], ACCESS_READ)


async def _contract_visible(
    db: AsyncSession,
    user: models.User,
    att: models.Attachment,
    *,
    memo: Optional[dict] = None,
) -> bool:
    """到货/发货桶行 → 所属合同的**逐合同精确判定**（2026-09-11 关闭审计 §5.2 缺口 1）。

    与 Web 读闸 ``routers/attachments.py::_ensure_attachment_access`` 对齐：同一判定真源
    ``contract_acl.contract_is_visible``（``effective = (全局 ∪ grant) − deny``）——
    - 被 DENY 收回 ``{type}:read`` 的合同 → 不可见（修复前：只要全局有 ``supply:read``
      或 ``purchase:read`` 就一律放行，等于**跨合同越权读**）；
    - 仅 GRANT（无全局码）→ **可见**（与 Web 一致；修复前该用户被粗暴拒绝）。

    与 Web 侧的两处**有意**差异：
    1. MCP 无 ``Request``，故不做 ``request.state`` 请求级缓存，改用调用方 ``memo``
       （``search_kb`` 的行循环里 limit≤20 行只装载一次权限行）；装载复用
       ``contract_acl.load_contract_perms``（聚合法单一真源，不另起第二套判定）。
    2. 业务对象不存在 → **False**（失败关闭）。MCP 是只读检索表面，静默剔除即可；
       Web 侧对应用 404 防枚举，返回码不同但「不可见」的结论一致。

    super-admin 直通，与 Web 的 ``is_super_admin`` 分支同结论（此处提前返回以省掉装载）。
    """
    if has_permission(user, ADMIN_CODE):
        return True
    # R-0320：row 在四个分支分别是四种单据，同函数复用 ⇒ 标 Any
    row: Any = None
    if att.owner_type == "supply_shipment":
        row = await db.get(models.SupplyShipment, att.owner_id)
        ctype = ContractType.SUPPLY
    elif att.owner_type == "purchase_arrival":
        row = await db.get(models.PurchaseArrival, att.owner_id)
        ctype = ContractType.PURCHASE
    elif att.owner_type == "supply_transfer":
        row = await db.get(models.TransferRecord, att.owner_id)
        ctype = ContractType.SUPPLY
    elif att.owner_type == "purchase_signoff":
        row = await db.get(models.PurchaseSignoff, att.owner_id)
        ctype = ContractType.PURCHASE
    else:  # pragma: no cover - 调用点（_biz_readable）已限定这几个桶；防御性失败关闭
        return False
    if row is None:
        return False  # 业务对象不存在：失败关闭（防借孤儿附件探测）
    perms_map = (memo or {}).get("contract_perms")
    if perms_map is None:
        perms_map = await load_contract_perms(db, user.id)
        if memo is not None:
            memo["contract_perms"] = perms_map
    return contract_is_visible(
        user.permissions or [], perms_map, ctype, row.contract_id,
        is_super_admin=False,
    )


async def ensure_readonly_user(db: AsyncSession, user: models.User) -> None:
    """检索前置：确认账号具备资料库读门槛（缺 library:read 视为未授权访问）。"""
    if not has_permission(user, "library:read") and not has_permission(user, ADMIN_CODE):
        raise McpAuthError("该账号缺少 library:read 权限，无法检索资料库")
