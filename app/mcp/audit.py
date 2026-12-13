"""MCP 检索审计写入（`R-0041`，2026-09-23）。

为什么**不吞异常**
------------------
审计是**合规要求**：静默失败等于留下「看起来有审计、其实没记」的假象 —— 本仓最忌讳的
「假装成功」（假绿比红更危险）。所以这里**不 try/except**：写审计失败就让该次 MCP 调用失败，
当场暴露，而不是事后才发现审计有洞。

为什么这里要 **commit**（2026-09-23 实测定位，勿改回只 flush）
------------------------------------------------------------
`app/mcp/server.py` 的工具全部是 `async with SessionLocal() as db:` 且**全程不 commit**
（它们是只读工具，本来也不需要）。而 `AsyncSession` 作为上下文管理器退出时只 `close()`、
**会回滚**未提交的事务 ⇒ 若本函数只 `flush()`，审计行就随会话关闭一起消失，
**表现恰好是「看起来有审计、其实没记」**（本条是实测出来的，不是推演）。

⚠️ 因此本函数**自带事务提交**：调用方的事务边界会因此改变。
只在「会话内除审计外无其它写入」（= 当前 5 个 MCP 读工具）的场景下使用；
若日后要在有写操作的事务里记审计，必须改为由调用方统一 commit（否则会提前提交半截事务）。
守卫：`tests/api/test_mcp_search_audit.py`（库里查不到即变红）。

⚠️ **只落检索词与计数，绝不落命中内容** —— 内容的可见性仍由 attachments / 清洗块的既有 ACL 决定。
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from .. import models

#: 列宽上限（与 `app/models/mcp_audit.py` 一致）：超长就截断 ——
#: 审计不该因为一个超长检索词而让整次检索失败。
_QUERY_MAX = 500
_FILTERS_MAX = 300


def audit_filters(**parts) -> Optional[str]:
    """把过滤条件拼成人类可读的摘要串（如 `tag_ids=3,5 owner_types=library limit=10`）。

    - 值为空（`None` / `""` / `[]`）的键**不出现**；
    - 全部为空 ⇒ 返回 `None`（库里存 NULL，而不是空串 —— 便于用 `IS NULL` 区分「本次无过滤」）。
    """
    items = []
    for key, value in parts.items():
        if value is None or value == "" or value == []:
            continue
        items.append("%s=%s" % (key, value))
    return (" ".join(items))[:_FILTERS_MAX] or None


async def record_search_audit(
    db: AsyncSession,
    *,
    actor: models.User,
    tool: str,
    query_text: Optional[str] = None,
    filters: Optional[str] = None,
    target_file_id: Optional[int] = None,
    target_seq: Optional[int] = None,
    hit_count: Optional[int] = None,
    include_plaintext: bool = False,
) -> None:
    """写一行 MCP 检索审计并**提交**（见模块头「为什么这里要 commit」）。

    - `tool` 不属于 `models.MCP_AUDIT_TOOLS` ⇒ 立刻抛 `ValueError`（DB 侧还有 CheckConstraint 兜底，
      但在这里失败能给出更清楚的报错）；
    - `query_text` 超长自动截断到列宽；
    - `actor` 即 MCP 令牌换来的那个账号（`app/mcp/auth.py::authenticate_mcp_token`）。
    """
    if tool not in models.MCP_AUDIT_TOOLS:
        raise ValueError("未知的 MCP 审计工具：%s" % tool)
    query = (query_text or "").strip()
    row = models.McpSearchAudit(
        actor_id=actor.id,
        tool=tool,
        query_text=query[:_QUERY_MAX] or None,
        filters=(filters or None),
        target_file_id=target_file_id,
        target_seq=target_seq,
        hit_count=hit_count,
        include_plaintext=bool(include_plaintext),
    )
    db.add(row)
    # ⚠️ flush 之后再 commit：分开写是为了让「行已构造好但约束拒绝」这类错误在 flush 处
    #    就带着完整上下文抛出（否则只能看到一个笼统的 commit 失败）。
    await db.flush()
    await db.commit()
