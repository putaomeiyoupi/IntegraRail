"""MCP 知识库检索 Server 装配（D-20）。

运行方式（二选一，同一份代码）：
- stdio：  `python -m app.mcp.server`（本地 Agent 子进程拉起）
- HTTP：   uvicorn 承载本模块的 MCPServer streamable HTTP app（跨机/群晖）

凭据（按传输硬隔离，见 app/mcp/auth.py::resolve_mcp_token）：
- HTTP：每请求 `Authorization: Bearer <token>`（经 SDK 的 `ctx.headers` 取得），**绝不回退 env**；
- stdio：环境变量 `MCP_TOKEN`（优先）或 `MCP_KB_TOKEN`。
校验语义对齐 deps：scope ∈ {mcp_kb:read, mcp:read} + is_active + `mcp_token_version`。
"""
from __future__ import annotations

import logging
import sys
from typing import Mapping

# Windows 下 asyncio.run / uvicorn 默认 Proactor 对部分 asyncpg 操作不友好 → Selector
if sys.platform == "win32":  # pragma: no cover
    import asyncio

    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select

from ..database import SessionLocal
from .. import attachment_query, credential_guard, models
from ..security import create_media_token
# 标签级 ACL（P1-5）：`kb_list_trees` 需与 Web 端同源过滤，判据真源在
# `library_perm`（薄封装）/ `acl_engine`（引擎），系统树判定真源在 `system_trees`。
from ..library_perm import build_acl_from_db
from ..acl_engine import ACCESS_READ
from ..system_trees import SYSTEM_ROOT_NAMES
from ..permissions import has_permission, ADMIN_CODE
from .auth import (
    McpAuthError,
    McpPrincipal,
    authenticate_mcp_principal,
    plaintext_allowed,
    resolve_mcp_token,
)
from .audit import audit_filters, record_search_audit
from ..ingest import chunk as chunk_mod  # 块类型键名/取值的真源（parse_block_meta）
from ..ingest import rerank as rerank_mod
from .visible import ensure_readonly_user, search_clean_chunks, search_kb
from .tools import BUSINESS_TOOLS, register_all

logger = logging.getLogger("app.mcp.server")

#: 本 server 全部工具名（`kb_*` 7 个 + 业务注册表派生）；`kb_health` 的 `tools` 由此生成
KB_TOOL_NAMES: tuple[str, ...] = (
    "kb_health", "kb_list_trees", "kb_search", "kb_search_chunks",
    "kb_get_chunk", "kb_get_file", "kb_resolve_entity",
)


async def _auth_user(db, headers: Mapping[str, str] | None = None) -> McpPrincipal:
    """按传输取令牌并校验 → 返回 McpPrincipal（账号 + scope）；缺/无效抛 McpAuthError。

    headers 来自工具 handler 的 `ctx.headers`（None=stdio → env；非 None=HTTP → 只认 Authorization 头）。
    """
    token = resolve_mcp_token(headers)
    return await authenticate_mcp_principal(db, token)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
async def _kb_health() -> dict:
    """探活 + 能力自述（`tools` 由注册表派生：kb_* 固定清单 + 业务工具注册表）。"""
    return {
        "ok": True,
        "name": "sunshinerose-kb",
        "tools": [*KB_TOOL_NAMES, *BUSINESS_TOOLS.keys()],
        "note": ("检索范围 = 资料库自有文件 + 已归档业务附件（含正文快照）；"
                 "xls/图片/扫描件仅返回存在性。"
                 "kb_search = 附件级（哪份文件）；kb_search_chunks = 块级（具体哪一段，"
                 "带 seq 与语义距离）；kb_get_chunk = 取某块的前后上下文。"
                 "业务只读工具（contract_list / contract_get 等）需 mcp:read 范围的令牌，"
                 "返回业务数据原文（不做字段脱敏，按账号合同权限过滤）；"
                 "资料库 kb_* 仍默认脱敏（明文须显式授权）。"),
    }


async def _kb_list_trees(headers: Mapping[str, str] | None = None) -> dict:
    """列出资料库标签树（扁平节点：id/name/parent_id/level/exclusive/system）。

    🔴 标签级 ACL（P1-5，2026-10-03 修复）：本函数原先
    ``select(LibraryTag).order_by(id)`` **全量回包**，完全绕过标签 ACL。

    为何这是越权而不只是「多返回了点」：Web 端对**同一对象**做了过滤，且
    ``routers/library_tags.py::list_library_tags`` 的注释写明了理由 ——
    「**配置树节点名是敏感信息（项目名），未授权用户看不到，防止枚举泄露**」。
    本模块 docstring（``visible.py:1-19``）自称复刻主应用「双重校验」，
    而 MCP 是**对外供料面**（``credential_guard`` 的隔离规则只对它生效的理由正是这一点）
    ⇒ 未授权令牌可枚举全部标签树名。

    ⇒ 改为与 Web 端**同源**：``build_acl_from_db()`` + ``ctx.visible_nodes(user.id, ACCESS_READ)``；
    ``visible`` 为 ``None`` 表示「未配置授权树 ⇒ default-open 全量可见」（引擎既有语义，
    不是放行漏洞），此时才返回全量。
    """
    async with SessionLocal() as db:
        principal = await _auth_user(db, headers)
        user = principal.user
        await ensure_readonly_user(db, user)
        rows = (await db.execute(select(models.LibraryTag).order_by(models.LibraryTag.id))).scalars().all()

        # 标签级 ACL（与 Web 端同源；super-admin 直通）
        if has_permission(user, ADMIN_CODE):
            visible: set | None = None
        else:
            ctx = await build_acl_from_db(db)
            visible = ctx.visible_nodes(user.id, ACCESS_READ)
        if visible is not None:
            rows = [t for t in rows if t.id in visible]

        # level 推导
        by_id = {t.id: t for t in rows}
        nodes = []
        for t in rows:
            level = 1
            cur = t.parent_id
            depth = 0
            while cur is not None and depth < 100:
                p = by_id.get(cur)
                if p is None:
                    break
                level += 1
                cur = p.parent_id
                depth += 1
            # D-19：系统树判定 = 沿祖先上溯到根、根名 ∈ SYSTEM_ROOT_NAMES。
            # ⚠️ `LibraryTag` **没有** `is_system` 列（别去找它，也别用 getattr 兜成恒 False
            #    —— 那会让 Agent 拿到一个「永远 false」的字段，比缺字段更糟）。
            #    判据与 `routers/library_tags.py` 同源，真源是 `system_trees`。
            _root = by_id.get(root_id_of(by_id, t))
            system = bool(
                _root is not None and _root.parent_id is None and _root.name in SYSTEM_ROOT_NAMES
            )
            nodes.append({
                "id": t.id, "name": t.name, "parent_id": t.parent_id,
                "level": level, "exclusive": bool(t.exclusive),
                # ⚠️ 此前 docstring 声明返回 system 字段、实现没返回（声明与实现漂移）。
                #    MCP 是给 Agent 读的契约面，Agent 会据此误判「所有节点都非系统树」。
                "system": system,
            })
        return {"trees": nodes, "count": len(nodes)}


def root_id_of(by_id: dict, node) -> int:
    """沿 parent 上溯到根节点 id（100 层防环，与 engine 的 TREE_GUARD 同量级）。

    ⚠️ 上溯必须**逐跳**（每跳都要求父节点在 ``by_id`` 里）：``by_id`` 已被 ACL 过滤过，
    父节点不可见时该子树只能见到这一层 —— 此时返回自身 id、``system`` 自然判 False。
    这不是「漏判成 True」，而是**明确不猜**：看不到父节点就无法确认它在系统树里。
    """
    cur = node
    depth = 0
    while cur.parent_id is not None and depth < 100:
        p = by_id.get(cur.parent_id)
        if p is None:
            return cur.id
        cur = p
        depth += 1
    return cur.id


# ⚠️ 原 `_snippet(text, kw)`（未命中时**回落取开头**）已于 2026-09-18 删除：
#    它的语义无法区分「真命中」与「兜底展示」，会让「命中在清洗块」的结果显示
#    一段与关键字无关的正文开头（看起来像命中位置、实则误导）。
#    现统一走 `app/attachment_query.py::pick_snippet` —— 可单测的纯函数且标明来源。
#    **不要再把它加回来。**
def _pick_snippet(
    att: models.Attachment, kw: str, chunk_snips: dict[int, str], *, allow_plaintext: bool
) -> tuple[str | None, str | None]:
    """（薄壳）片段选择决策在 `app/attachment_query.py::pick_snippet`。

    ⚠️ 刻意放公共件：那是**可单测的纯函数**，不必为了测这段决策逻辑而 import 整个
    MCP server（本模块 import 时会构造 FastMCP 实例）。行为说明见该函数 docstring。

    ⚠️ **脱敏态传 `None` 顶替 `content_text`** —— 让明文分支**自然失效**，
    而不是依赖调用方「记得别用明文」。这样即使将来有人在上面加分支，
    也拿不到任何明文片段。
    """
    return attachment_query.pick_snippet(
        att.content_text if allow_plaintext else None, kw, chunk_snips.get(att.id)
    )


def _media_access(user, att: models.Attachment) -> dict:
    """下载访问信息：相对路径 + 短时媒体令牌（Agent 拼 `<base>/uploads/{key}?token={t}` 可下载）。
    令牌 scope=media、默认 5 分钟，与主应用 /uploads 媒体通道一致。

    B5-03：凭据类整篇隔离的文档**不下发**下载路径/媒体令牌（隔离 = 不提供正文，
    也不提供原文件下载入口）；`**_media_access(...)` 空字典即不出现这些键。"""
    if credential_guard.isolation_reason(
        original_name=att.original_name,
        title=att.title,
        tag_names=[t.name for t in (att.tags or [])],
    ):
        return {}
    key = att.storage_key
    mt = create_media_token(user.id, user.token_version or 0)
    return {
        "download_path": f"/uploads/{key}",
        "media_token": mt,
        "download_url_hint": "下载 = <你的系统BaseURL>/uploads/{storage_key}?token={media_token}",
    }


async def _kb_search(
    q: str = "", tag_ids: str = "", owner_types: str = "", limit: int = 10,
    headers: Mapping[str, str] | None = None,
) -> dict:
    """全文检索资料库。参数：
    - q：关键字（**脱敏态**匹配 标题/文件名/清洗块；**明文态**另含正文快照。空=仅按标签/来源过滤）
    - tag_ids：逗号分隔标签 id（多值 AND，含各自子孙）
    - owner_types：逗号分隔来源（library/material/supply_shipment/purchase_arrival；空=全部）
    - limit：返回条数（默认 10，上限 20）

    返回体带 `content_mode`：`plaintext`（本令牌已开启明文）或 `redacted`（**默认**，只供脱敏内容）。
    """
    async with SessionLocal() as db:
        principal = await _auth_user(db, headers)
        user = principal.user
        await ensure_readonly_user(db, user)
        # 明/脱敏的唯一判定（权限码 + 账号开关，默认 False = 脱敏）—— 见 mcp/auth.py。
        allow_pt = plaintext_allowed(user)
        tids = [int(x) for x in tag_ids.split(",") if str(x).strip().isdigit()] if tag_ids else None
        ots = [x.strip() for x in owner_types.split(",") if x.strip()] if owner_types else None
        hits = await search_kb(
            db, user, q=q or None, tag_ids=tids, owner_types=ots, limit=limit,
            include_plaintext=allow_pt,
        )
        # 命中可能来自**清洗块**（图片 / 扫描件的 OCR、将来的图生文描述）⇒ 批量取命中片段
        # 供展示回落；批量而非逐条，避免 N+1（见 attachment_query.fetch_chunk_snippets）。
        qkw = (q or "").strip()
        chunk_hits = (
            await attachment_query.fetch_chunk_snippet_hits(db, [a.id for a in hits], qkw)
            if qkw else {}
        )
        chunk_snips = {aid: h.snippet for aid, h in chunk_hits.items()}
        results = []
        for a in hits:
            tags = [t.id for t in (a.tags or [])]
            snippet, snippet_source = _pick_snippet(a, qkw, chunk_snips, allow_plaintext=allow_pt)
            # 片段页码（2026-12-18）：**只有片段来自清洗块**才有可核查的来源块页码
            # （content_text 是整篇明文快照、本身不带页码映射 ⇒ null，不猜）。
            snippet_page = None
            if snippet_source == "clean_chunks":
                _hit = chunk_hits.get(a.id)
                if _hit is not None:
                    _bbox, snippet_page = chunk_mod.parse_geom_meta(_hit.meta_json)
            results.append({
                "id": a.id,
                "owner_type": a.owner_type,
                "owner_id": a.owner_id,
                "title": a.title or a.original_name or f"#{a.id}",
                "original_name": a.original_name,
                "mime_type": a.mime_type,
                "size": a.size,
                "tag_ids": tags,
                "snippet": snippet,
                # content_text（明文快照）| clean_chunks（**脱敏**清洗产物）| null（兜底取开头）
                "snippet_source": snippet_source,
                # 片段来源页码（1 基）；⚠️ null = 无可信页码（snippet_source != clean_chunks，
                # 或该块没有几何锚定）—— 不得当第 1 页。
                "snippet_page": snippet_page,
                **_media_access(user, a),
            })
        # 可见性：被凭据隔离、但内容确实命中该词的附件数（**只给条数**，不泄露内容）。
        # ⚠️ 隔离若静默生效，使用方会以为「库里没有这份资料」而去排查错误方向 —— 必须可见。
        isolated_hits = (
            await attachment_query.count_isolated_hits(db, qkw, include_plaintext=allow_pt)
            if qkw else 0
        )
        out = {
            "results": results,
            "count": len(results),
            "content_mode": "plaintext" if allow_pt else "redacted",
            "isolated_hits": isolated_hits,
        }
        if isolated_hits:
            out["isolated_note"] = credential_guard.ISOLATION_NOTE
        await record_search_audit(
            db, actor=user, tool="kb_search", query_text=q,
            filters=audit_filters(tag_ids=tag_ids, owner_types=owner_types, limit=limit),
            hit_count=len(results), include_plaintext=allow_pt,
        )
        return out


async def _kb_get_file(
    file_id: int, want_content: bool = True, headers: Mapping[str, str] | None = None,
) -> dict:
    """取单个文件详情（须对该账号可见）。"""
    async with SessionLocal() as db:
        principal = await _auth_user(db, headers)
        user = principal.user
        await ensure_readonly_user(db, user)
        # 明/脱敏判定（默认脱敏）—— 见 mcp/auth.py::plaintext_allowed。
        allow_pt = plaintext_allowed(user)
        att = await db.get(models.Attachment, file_id)
        if att is None:
            await record_search_audit(
                db, actor=user, tool="kb_get_file", target_file_id=file_id,
                hit_count=0, include_plaintext=allow_pt)
            return {"found": False, "note": f"文件 #{file_id} 不存在"}
        # 可见性（含归档业务桶行）
        from .visible import _biz_readable
        if not await _biz_readable(db, user, att):
            await record_search_audit(
                db, actor=user, tool="kb_get_file", target_file_id=file_id,
                hit_count=0, include_plaintext=allow_pt)
            return {"found": False, "note": "文件不存在或无权访问"}
        # 凭据类**整篇隔离**（对外）：命中即**不提供任何正文**（快照与清洗块都不给）。
        # ⚠️ 必须在取内容**之前**判定 —— 否则会先读到内容、再「忘记」屏蔽。
        iso_reason = credential_guard.isolation_reason(
            original_name=att.original_name,
            title=att.title,
            tag_names=[t.name for t in (att.tags or [])],
        )
        # 正文优先级：**明文态**取 `content_text`（未脱敏明文快照；2026-09-20 D18 起由后台
        # 清洗时抽取写回，故**刚上传、尚未清洗完**的附件此列为 NULL）；
        # 其余（含脱敏态）取清洗块（**脱敏**，含 OCR / 图生文描述）。
        # ⚠️ 回落是必需的（2026-09-18）：图片 / 扫描件的文字**只存在于清洗块**，
        #    不回落就会出现「kb_search 搜得到、kb_get_file 说没有内容」的断裂。
        content = None
        content_source = None
        if want_content and not iso_reason:
            if allow_pt and att.content_text:
                content, content_source = att.content_text[:30000], "content_text"
            else:
                content = await attachment_query.load_chunk_text(db, att.id)
                if content:
                    content_source = "clean_chunks"
        if iso_reason:
            # ⚠️ 「凭据隔离」「脱敏模式」「确实无正文」三种情形必须**分别说清** ——
            #    否则使用方会去排查错误的方向（本项目反复强调的「静默无效」陷阱）。
            note = f"{credential_guard.ISOLATION_NOTE}（本文件判定依据：{iso_reason}）"
        elif not want_content:
            # B5-08：调用方**主动不要正文** ≠ 文件无可读正文（别再误报"暂无清洗块"）
            note = "本次未请求正文（want_content=false）"
        elif content is None:
            if not allow_pt and att.content_text:
                # 明明有明文快照却没返回 ⇒ 是本令牌处于**脱敏模式**，不是「这个文件没内容」。
                note = ("本服务令牌为**脱敏模式**（默认），不提供明文正文；"
                        "该附件暂无清洗块可读（可能尚未完成清洗，或清洗被跳过）")
            else:
                note = "无可读正文：该类型不可抽取，或该附件尚未完成清洗"
        elif content_source == "clean_chunks":
            note = ("正文来自清洗块（OCR / 清洗产物）拼接，**已做 PII 脱敏**"
                    "（占位符如 [手机号]）；原因是正文快照为空，或本令牌处于脱敏模式")
        else:
            note = None
        await record_search_audit(
            db, actor=user, tool="kb_get_file", target_file_id=att.id,
            hit_count=1 if content else 0, include_plaintext=allow_pt,
        )
        return {
            "found": True,
            "id": att.id,
            "owner_type": att.owner_type,
            "owner_id": att.owner_id,
            "title": att.title or att.original_name,
            "original_name": att.original_name,
            "mime_type": att.mime_type,
            "size": att.size,
            "tag_ids": [t.id for t in (att.tags or [])],
            # B5-08：want_content=False 时区分「未取值」(null) 与「无正文」(false)
            "content_available": (None if (not want_content and not iso_reason) else bool(content)),
            # plaintext（本令牌已开启明文）| redacted（**默认**，只供脱敏内容）
            "content_mode": "plaintext" if allow_pt else "redacted",
            # 凭据类整篇隔离（对外）：true 时 content 恒为 null，note 会给出判定依据
            "isolated": bool(iso_reason),
            # content_text（明文快照）| clean_chunks（**脱敏**清洗产物）| null（无可读正文）
            "content_source": content_source,
            "content": content,
            **_media_access(user, att),
            "note": note,
        }


async def _kb_resolve_entity(
    q: str, limit: int = 10, headers: Mapping[str, str] | None = None,
) -> dict:
    """按业务对象名/编号检索相关附件（合同编号 SC-/PC-、物资名等）。先尝试精确到编号/名称，
    找不到则退化为全库关键字搜索。"""
    async with SessionLocal() as db:
        principal = await _auth_user(db, headers)
        user = principal.user
        await ensure_readonly_user(db, user)
        kw = (q or "").strip()
        if not kw:
            return {"results": [], "count": 0, "note": "q 必填"}
        # 明/脱敏判定与 _kb_search 同源（默认脱敏）—— 见 mcp/auth.py::plaintext_allowed。
        allow_pt = plaintext_allowed(user)
        # 合同编号精确匹配 → 找该合同下附件（owner 维度：供货/采购到货的 owner 是明细，
        # 无法按合同号直接筛附件；先用关键字命中（编号会出现在附件原文件名/正文中）
        hits = await search_kb(db, user, q=kw, limit=limit, include_plaintext=allow_pt)
        # 与 _kb_search 同口径：命中可能来自清洗块 ⇒ 同样做片段回落，
        # 否则这类结果会显示一段与关键字无关的 content_text 开头（看起来像命中位置、实则误导）。
        chunk_hits = await attachment_query.fetch_chunk_snippet_hits(db, [a.id for a in hits], kw)
        chunk_snips = {aid: h.snippet for aid, h in chunk_hits.items()}
        results = []
        for a in hits:
            snippet, snippet_source = _pick_snippet(a, kw, chunk_snips, allow_plaintext=allow_pt)
            snippet_page = None
            if snippet_source == "clean_chunks":
                _hit = chunk_hits.get(a.id)
                if _hit is not None:
                    _bbox, snippet_page = chunk_mod.parse_geom_meta(_hit.meta_json)
            results.append({
                "id": a.id, "owner_type": a.owner_type, "owner_id": a.owner_id,
                "title": a.title or a.original_name, "original_name": a.original_name,
                "snippet": snippet,
                "snippet_source": snippet_source,
                "snippet_page": snippet_page,
            })
        # 与 _kb_search 同口径的可见性提示（隔离只给条数，不泄露内容）
        isolated_hits = await attachment_query.count_isolated_hits(
            db, kw, include_plaintext=allow_pt
        )
        out = {
            "results": results,
            "count": len(results),
            "content_mode": "plaintext" if allow_pt else "redacted",
            "isolated_hits": isolated_hits,
        }
        if isolated_hits:
            out["isolated_note"] = credential_guard.ISOLATION_NOTE
        await record_search_audit(
            db, actor=user, tool="kb_resolve_entity", query_text=kw,
            filters=audit_filters(limit=limit), hit_count=len(hits),
            include_plaintext=allow_pt,
        )
        return out


# ---------------------------------------------------------------------------
# 块级检索（step 6a/6b/6c，2026-09-18）
# ---------------------------------------------------------------------------
async def _query_embedding(db, kw: str, *, keyword_only: bool):
    """把查询语句编码成向量；不可用时返回 ``(None, 原因)``，由调用方走**字面退化**。

    ⚠️ **为什么必须有这一层**：MCP 的调用方是 Agent，它**给不出查询向量** ——
    向量只能由服务端自己算。所以「查询侧 embedding」是块级语义检索的**前置条件**，
    不是可选项；也正因如此，查询侧与**入库侧**必须是同一模型（都取 `resolve_config`）。

    ⚠️ **失败不等于报错**（用户已拍板的 B 方案）：embedding 不可用时退化为字面检索，
    但**原因必须如实带回**（返回体的 `retrieval_degraded_reason`）——
    静默降级会让 Agent 把「只搜了字面」误读成「语义也搜了、确实没有」。

    返回值第二项的语义：``None`` = 没想用语义（或调用方主动要求只做字面）；
    非 None = 想用但失败了，原因在此。
    """
    if keyword_only or not kw:
        return None, None
    from ..ingest import embed as embed_mod

    try:
        cfg = await embed_mod.resolve_config(db)
        if not cfg.enabled:
            return None, "embedding 服务未启用（配置项 embedding.enabled = false）"
        vecs = await embed_mod.embed_texts([kw], cfg)
        if not vecs or vecs[0] is None:
            return None, "embedding 服务返回空向量"
        return list(vecs[0]), None
    except Exception as e:  # noqa: BLE001  退化为字面检索，绝不因此让整次检索失败
        return None, f"embedding 调用失败：{type(e).__name__}: {str(e)[:160]}"


async def _kb_search_chunks(
    q: str = "", tag_ids: str = "", owner_types: str = "",
    limit: int = 8, match_mode: str = "semantic",
    headers: Mapping[str, str] | None = None,
) -> dict:
    """**块级**检索：返回具体段落（含文档内序号与语义距离），而不是整份文件。

    与 `kb_search` 的分工：`kb_search` 回答「**哪份文件**里有」，本工具回答「**哪一段**」；
    拿到 `file_id` + `seq` 后，用 `kb_get_chunk` 取该段前后文继续判断。

    - q：查询语句（自然语言或关键字都可）
    - tag_ids / owner_types：与 `kb_search` 同口径（逗号分隔）
    - limit：段落数（默认 8，上限 20）
    - `match_mode`：**本次用哪种召回**，三选一 ——
      · `semantic`（**默认**）：只用**语义**召回（q 不参与 SQL 过滤）；
      · `hybrid`：语义 + 字面**同时**满足（AND）；
      · `keyword`：只用字面（不调 embedding 服务）。

    ⚠️ **为什么默认是 `semantic` 而不是 `hybrid`（真机实测，2026-09-18）**：
    库里 att#44 的文件名就叫「…项目**设备资金计划**表(1).xlsx」，但用它查
    `hybrid` **0 命中** —— 因为清洗块是**句子 / 表格单元级**，连续词串常被切分打断，
    而 AND 要求块内容里出现完整词串。Agent 的自然语言提问
    （实测「那个轨道交通的监控平台软件」同样 **0 命中**）在这种库上几乎必然搜不到。
    ⇒ 默认走语义；需要**精确词形**（如型号、编号）时才用 `hybrid`。

    ⚠️ **`retrieval` 字段是契约**，必须据它解释结果：
      `vector`（语义）/ `keyword_only`（字面）/ `vector+keyword`（两者皆用，即 hybrid）/ `filter_only`。
      **`keyword_only` 不代表库里没有相关内容** —— 只代表本次没做语义召回，
      原因见 `retrieval_degraded_reason`。
    ⚠️ `content_mode` 恒为 `redacted`：清洗块**本身就是脱敏产物**，即使令牌已开启明文，
      块级也只能拿到脱敏文本（明文快照属 `kb_get_file` 的范畴 —— PII 双轨制）。
    """
    async with SessionLocal() as db:
        principal = await _auth_user(db, headers)
        user = principal.user
        await ensure_readonly_user(db, user)
        kw = (q or "").strip()
        mode = (match_mode or "semantic").strip().lower()
        if mode not in ("semantic", "hybrid", "keyword"):
            mode = "semantic"
        want_vec = mode in ("semantic", "hybrid")
        vec, degraded = await _query_embedding(db, kw, keyword_only=(not want_vec))
        # ⚠️ **semantic 模式下 q 不进 SQL**（理由见 docstring）：否则「语义为主」会退化成
        #    「语义 ∩ 连续词串」，而后者在句子/单元级切分下几乎恒为空集。
        #    向量拿不到时（退化 / keyword 模式）必须把 q 交给 SQL —— 那是唯一的召回手段。
        sql_q = kw if (kw and (mode == "hybrid" or vec is None)) else None
        tids = [int(x) for x in tag_ids.split(",") if str(x).strip().isdigit()] if tag_ids else None
        ots = [x.strip() for x in owner_types.split(",") if x.strip()] if owner_types else None

        res = await search_clean_chunks(
            db, user, q=sql_q, embedding=vec, tag_ids=tids, owner_types=ots, limit=limit,
            # ⚠️ 重排判据用**原始查询**：semantic 模式下 sql_q 为 None（q 不进 SQL），
            #    但重排仍需要查询文本 ⇒ 两个角色必须分开传（2026-09-18）。
            rerank_query=kw,
        )
        hits = res.hits
        retrieval = res.retrieval
        results = []
        for h in hits:
            att = h.attachment
            snip = attachment_query.window_around(h.content, kw) if kw else None
            results.append({
                "file_id": h.attachment_id,
                "seq": h.seq,
                "score": h.score,
                "match": h.match,
                "title": att.title or att.original_name or f"#{att.id}",
                "original_name": att.original_name,
                "owner_type": att.owner_type,
                # 命中窗口优先；取不到窗口（如语义命中但字面不含该词）时给段首
                "excerpt": snip if snip else h.content[:300],
                "excerpt_is_hit_window": bool(snip),
                # 块类型（F5a，2026-09-21）：让调用方能分辨「这段是表格 / 清单 / 普通段落」
                # （例：问金额时优先读 table 块）。⚠️ `null` = **该块未标注**（F5a 之前清洗的
                # 老块），**不是** paragraph —— 不要把 null 读成"已判定为段落"。
                "block_type": h.block_type,
                "is_table": h.is_table,
                # 页码（F5b，2026-12-18 下发）：1 基；⚠️ null = 无可信页码
                # （老块 / 文本层或 Office / 表格结构化或 VLM 转写替换过 / 对齐判据不满足）
                # —— 不得回落成 1，调用方也不要把 null 当第 1 页。
                "page": h.page,
                **_media_access(user, att),
            })
        out = {
            "results": results,
            "count": len(results),
            "retrieval": retrieval,
            "rerank": res.rerank,
            "content_mode": "redacted",
            "content_note": ("内容为**清洗块**（已 PII 脱敏，非原文快照）；"
                             "seq = 该段在文档中的顺序号，可用 kb_get_chunk 取前后文；"
                             "page = 该块来源页码（1 基，null = 无可信页码，勿当第 1 页）。"),
        }
        if degraded:
            out["retrieval_degraded_reason"] = degraded
            out["retrieval_degraded_note"] = (
                "⚠️ 本次**未做语义检索**，只有字面匹配 ⇒ 「没搜到」不代表库里没有相关内容。"
            )
        # 索引新鲜度（A5 向量指纹）：库内向量与当前模型不一致时，语义检索会**静默不准**
        if retrieval != "keyword_only":
            from ..ingest import fingerprint as fp_mod

            fp = await fp_mod.compute(db)
            if fp.stale:
                out["index_stale"] = True
                out["index_stale_note"] = (
                    f"⚠️ 库内 {fp.stale_chunks} 块的向量与当前模型（{fp.current_model}）不一致，"
                    "语义检索结果可能不准 —— 请管理员在「资料库 → 清洗设置」执行「只重算向量」。"
                )
        # 重排状态：与 retrieval 同构 —— **必须显式标注**，别让 Agent 把「没重排」
        # 误读成「模型判定的相关性就是如此」。⚠️ 用常量比较（文案真源在 rerank.py），
        # 不做字符串前缀匹配。
        if res.rerank_degraded_reason and res.rerank_degraded_reason != rerank_mod.REASON_DISABLED:
            out["rerank_degraded_reason"] = res.rerank_degraded_reason
            out["rerank_degraded_note"] = (
                "⚠️ 本次**未做重排**，顺序即向量 / 字面召回的原始顺序 —— 结果集本身不受影响。"
            )
        await record_search_audit(
            db, actor=user, tool="kb_search_chunks", query_text=q,
            filters=audit_filters(tag_ids=tag_ids, owner_types=owner_types, limit=limit),
            hit_count=len(hits), include_plaintext=False,
        )
        return out


async def _kb_get_chunk(
    file_id: int, seq: int, context: int = 2, headers: Mapping[str, str] | None = None,
) -> dict:
    """取某段落的**前后文**（前后各 `context` 块，`context` 上限 10）。

    典型用法：`kb_search_chunks` 命中一段后，用它看这段在讲什么 ——
    切分边界会把一句话劈开，只看单块经常判断不了是否真的是要找的内容。
    """
    async with SessionLocal() as db:
        principal = await _auth_user(db, headers)
        user = principal.user
        await ensure_readonly_user(db, user)
        att = await db.get(models.Attachment, file_id)
        if att is None:
            await record_search_audit(
                db, actor=user, tool="kb_get_chunk", target_file_id=file_id,
                target_seq=seq, hit_count=0, include_plaintext=False)
            return {"found": False, "note": f"文件 #{file_id} 不存在"}
        from .visible import _biz_readable

        if not await _biz_readable(db, user, att):
            await record_search_audit(
                db, actor=user, tool="kb_get_chunk", target_file_id=file_id,
                target_seq=seq, hit_count=0, include_plaintext=False)
            return {"found": False, "note": "文件不存在或无权访问"}
        # 凭据隔离：**取正文之前**先判（与 _kb_get_file 同口径），否则会先读到内容
        iso = credential_guard.isolation_reason(
            original_name=att.original_name,
            title=att.title,
            tag_names=[t.name for t in (att.tags or [])],
        )
        if iso:
            # B5-07：隔离/早返回同样落审计（与 kb_get_file 口径一致，可审计「谁试图取过」）
            await record_search_audit(
                db, actor=user, tool="kb_get_chunk", target_file_id=file_id,
                target_seq=seq, hit_count=0, include_plaintext=False)
            return {
                "found": True, "file_id": file_id, "isolated": True, "chunks": [],
                "note": f"{credential_guard.ISOLATION_NOTE}（本文件判定依据：{iso}）",
            }
        ctx = max(0, min(int(context or 0), 10))
        rows = await attachment_query.load_chunk_context(db, att.id, seq, context=ctx)
        chunks: list[dict] = []
        for s, c, meta_raw in rows:
            # 块类型（F5a）：与 kb_search_chunks 同口径、同来源（`chunk.parse_block_meta`）。
            # ⚠️ 两个键**始终存在**：`null` 表示"该块未标注"（老块），与"键缺失 = 服务端太旧"
            #    区分开 —— 后者会让 Agent 把「服务没升级」误读成「这段确实是段落」。
            b_type, b_table = chunk_mod.parse_block_meta(meta_raw)
            # 页码（F5b）：与 kb_search_chunks 同口径、同唯一解析处（parse_geom_meta）；
            # 两个键始终存在，null = 无可信页码（不猜）。
            _bbox, page = chunk_mod.parse_geom_meta(meta_raw)
            chunks.append({
                "seq": s,
                "content": c[:1200],
                "is_target": (s == seq),
                "block_type": b_type,
                "is_table": b_table,
                "page": page,
            })
        await record_search_audit(
            db, actor=user, tool="kb_get_chunk", target_file_id=att.id, target_seq=seq,
            hit_count=len(chunks), include_plaintext=False,
        )
        target_page = next(
            (c["page"] for c in chunks if c["seq"] == seq), None
        )
        return {
            "found": True,
            "file_id": att.id,
            "title": att.title or att.original_name,
            "seq": seq,
            # 目标块本身的页码（1 基；null = 无可信页码）—— 与 chunks[].page 同源
            "page": target_page,
            "context": ctx,
            "content_mode": "redacted",
            "chunks": chunks,
            "note": (None if rows else
                     f"该文件没有 seq={seq} 附近的块（可能尚未清洗完成，或 seq 越界）"),
        }


# ---------------------------------------------------------------------------
# MCPServer 装配（mcp 2.x；1.x 的 FastMCP 已改名）
# ---------------------------------------------------------------------------
async def _run_tool(fn, *args, **kwargs):
    """统一把 McpAuthError 转成 ToolError。

    ⚠️ mcp 2.x 起，handler 里未捕获的异常会被收敛成通用文案
    ``Error executing tool <name>``（实测：2.3.0 抛 ``UnexpectedToolError``），
    客户端就看不到「令牌未配置 / 已过期 / 已作废」这类**排障必需**的原因了。
    ToolError 的文本会原样回传并保留 ``isError=true`` 语义，故在此单点转换。
    """
    try:
        return await fn(*args, **kwargs)
    except McpAuthError as e:
        raise ToolError(str(e)) from e


def build_server() -> MCPServer:
    mcp = MCPServer(
        name="sunshinerose-kb",
        instructions=(
            "sunshinerose 资料库只读检索：搜索合同/物资/项目文档、附件与已归档业务附件。"
            "⚠️ **默认脱敏模式**：本服务只提供**脱敏后**的文本（PII 显示为 [手机号] / [身份证] 等占位符），"
            "检索范围为 标题 / 文件名 / 清洗块（图片与扫描件的 OCR 文字、图片内容描述）。"
            "返回体带 content_mode：redacted（默认）/ plaintext（该令牌已被管理员显式开启明文）。"
            "⚠️ 脱敏模式下载不到明文内容属**预期行为**，不要据此判断文件是空的。"
            "多轮对话中如需原文，先用 kb_search 定位再 kb_get_file 取内容。"
            "⚠️ 找**具体段落**用 kb_search_chunks（返回文档内 seq、来源页码 page 与语义距离/相似度），"
            "再用 kb_get_chunk(file_id, seq) 取该段前后文；page 为 null 表示无可信页码，不要当第 1 页；"
            "它的 retrieval 字段标明本次**实际**用了哪种检索 —— retrieval=keyword_only 表示"
            "「只匹配了字面、没做语义召回」，此时「没搜到」不代表库里没有相关内容。"
        ),
    )

    @mcp.tool()
    async def kb_health() -> dict:
        """探活并返回能力自述。"""
        return await _run_tool(_kb_health)

    @mcp.tool()
    async def kb_list_trees(ctx: Context) -> dict:
        """列出资料库全部标签树（供 Agent 了解有哪些主题分类后定向检索）。"""
        return await _run_tool(_kb_list_trees, headers=ctx.headers)

    @mcp.tool()
    async def kb_search(ctx: Context, q: str = "", tag_ids: str = "", owner_types: str = "", limit: int = 10) -> dict:
        """全文检索资料库文件与归档业务附件。q 为空则仅按标签/来源过滤。
        ⚠️ 默认**脱敏模式**：只匹配 标题/文件名/清洗块（脱敏文本），搜不到明文 PII 本身。
        返回体带 content_mode 标明当前模式；每条结果含 snippet 与 snippet_source；
        `snippet_page` = 片段来源页码（1 基；仅 snippet_source=clean_chunks 时可能非空，
        null = 无可信页码，勿当第 1 页）。"""
        return await _run_tool(_kb_search, q, tag_ids, owner_types, limit, headers=ctx.headers)

    @mcp.tool()
    async def kb_search_chunks(
        ctx: Context,
        q: str = "", tag_ids: str = "", owner_types: str = "",
        limit: int = 8, match_mode: str = "semantic",
    ) -> dict:
        """**块级**检索：返回具体段落（比 kb_search 更细，直接给「哪一段」及其 seq）。
        match_mode：`semantic`（默认，只用语义召回）/ `hybrid`（语义+字面**都要**，需要精确
        词形如型号、编号时用）/ `keyword`（只字面，不调 embedding 服务）。
        ⚠️ 必看返回体的 retrieval 字段：`keyword_only` = **本次只做了字面匹配**，
        「没搜到」不代表库里没有相关内容；`vector` 才是语义召回。
        每条结果含 `block_type`：`table`（表格行，含表头）/ `list`（清单条款）/ `paragraph`；
        ⚠️ `null` = 该块**未标注**（本功能上线前清洗的存量块），**不等于** paragraph。
        问「金额 / 型号 / 汇总」这类问题时优先读 `table` 块，命中率更高。
        每条结果含 `page`：来源页码（1 基；⚠️ null = 无可信页码 —— 老块 / 文本层或 Office /
        表格结构化或 VLM 转写替换过 / 对齐判据不满足，**不要当第 1 页**）。
        拿到结果后用 kb_get_chunk(file_id, seq) 取该段前后文。"""
        return await _run_tool(
            _kb_search_chunks, q, tag_ids, owner_types, limit, match_mode, headers=ctx.headers
        )

    @mcp.tool()
    async def kb_get_chunk(ctx: Context, file_id: int, seq: int, context: int = 2) -> dict:
        """取某段落的前后文（file_id / seq 取自 kb_search_chunks 的结果）。
        每个 chunk 也带 `block_type` / `is_table` 与 `page`（来源页码，1 基；null = 无可信页码）；
        顶层 `page` = 目标块（seq）的页码。看表格的相邻块时，表头往往落在 `table` 块里。
        ⚠️ 内容为清洗块（已 PII 脱敏），非原文；context 上限 10。"""
        return await _run_tool(_kb_get_chunk, file_id, seq, context, headers=ctx.headers)

    @mcp.tool()
    async def kb_get_file(ctx: Context, file_id: int, want_content: bool = True) -> dict:
        """取单个文件详情与正文（须对当前账号可见）。
        ⚠️ 默认**脱敏模式**（content_mode=redacted）：正文取清洗块（已脱敏），不返回明文快照。
        字段 content_source 标明来源：content_text（明文，仅明文模式）/ clean_chunks（脱敏）。"""
        return await _run_tool(_kb_get_file, file_id, want_content, headers=ctx.headers)

    @mcp.tool()
    async def kb_resolve_entity(ctx: Context, q: str, limit: int = 10) -> dict:
        """按合同编号/物资名等业务对象词检索相关附件（退化=全库关键字搜索）。"""
        return await _run_tool(_kb_resolve_entity, q, limit, headers=ctx.headers)

    # 业务只读工具（工具名/实现见 app/mcp/tools/；需 mcp:read 范围令牌）
    register_all(mcp)

    return mcp


def main() -> None:
    """stdio 入口：python -m app.mcp.server"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    mcp = build_server()
    mcp.run()  # stdio transport


def http_app():
    """构建 streamable HTTP ASGI app（每次调用新建，独立工具注册表）。"""
    mcp = build_server()
    return mcp.streamable_http_app()


# HTTP+SSE 挂载：uvicorn app.mcp.server:app（模块级单例；--port 8090 之类自行指定）
app = http_app()


if __name__ == "__main__":
    main()
