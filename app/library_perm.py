"""资料库标签级 ACL 判定（S8 壳化：判定核心已收拢至共享树形引擎 app/acl_engine.py）。

本模块自 S8 起为**薄兼容壳**：对外类名 / 函数签名逐字不变（LibraryAclContext /
tag_allowed / file_allowed / visible_nodes / build_acl_from_db / invalidate_acl_cache /
ACCESS_* 常量），全部调用方（routers/attachments、routers/library_tags、
routers/library_acl、mcp/visible）零改动。判定逻辑全部走
TreeAclContext（术语与语义见 acl_engine 模块 docstring）：

- tag_allowed ↔ 引擎 node_allowed（树未配置 default-open / 节点不存在放行 / ∈ 子树覆盖集）
- file_allowed ↔ 引擎 multi_allowed（文件所有标签须通过 = AND）
- visible_nodes ↔ 引擎 visible_nodes（无配置树 → None 全量可见）

S2 优化（评审 §3.1）原样保留在本壳：
- build_acl_from_db 装载查询 load_only(id, parent_id) + raiseload(attachments)（显式禁止加载/访问附件关系；
  SQLAlchemy 2.1 已弃用 `noload`，`selectinload` 会反向主动多查一次，勿用）；
- 进程级缓存 30s TTL（TtlContextCache 双检锁）+ 写端点 invalidate_acl_cache() 失效
  （失效调用点：routers/library_acl.py、routers/library_tags.py 三处）；
- super-admin 恒直通仍由调用方在模块级权限通过后传入（本层不判 admin）。
"""
from __future__ import annotations

from typing import cast, Iterable, Sequence

from .acl_engine import (
    ACCESS_ALL,  # noqa: F401  再导出：调用方从本模块导入，签名逐字不变
    ACCESS_READ,  # noqa: F401
    ACCESS_WRITE,  # noqa: F401
    TtlContextCache,
    TreeAclContext,
    _AclRowLike,
    _TreeNodeLike,
)

__all__ = [
    "ACCESS_ALL",
    "ACCESS_READ",
    "ACCESS_WRITE",
    "LibraryAclContext",
    "build_acl_from_db",
    "invalidate_acl_cache",
]


class LibraryAclContext(TreeAclContext):
    """兼容壳：保名 tag_allowed / file_allowed，逻辑全部走父类 TreeAclContext。"""

    @classmethod
    def build(cls, nodes: "Sequence[_TreeNodeLike]", rows: "Sequence[_AclRowLike]", **kwargs) -> "LibraryAclContext":
        """nodes: 带 .id/.parent_id 的序列；rows: 带 .user_id/.tag_id/.access 的序列。"""
        # R-0320：super().build 返回 TreeAclContext，子类类型靠 cast 表达（实际是同一个对象）
        return cast("LibraryAclContext", super().build(nodes, rows, row_node_attr="tag_id", **kwargs))

    def tag_allowed(self, user_id: int, tag_id: int, access: str) -> bool:
        """单标签判定（引擎 node_allowed 的保名映射）。"""
        return self.node_allowed(user_id, tag_id, access)

    def file_allowed(self, user_id: int, tag_ids: Iterable[int], access: str) -> bool:
        """文件判定：无标签开放；否则所有标签逐一放行（引擎 multi_allowed 的保名映射）。"""
        return self.multi_allowed(user_id, tag_ids, access)


# --------------------------------------------------------------------------
# 进程级缓存（S2 评审 §3.1 语义原样迁移至 TtlContextCache）：
# 资料库标签 + 授权全表用一次 DB 查询；同一请求/同一进程内复用。
# 失效：写端点（标签/授权变更）显式调 invalidate_acl_cache()；
# TTL 30s 兜底，防止异常路径漏调导致长期脏读（既有已知行为，spec 风险 R9）。
# --------------------------------------------------------------------------
_ACL_TTL_SEC = 30.0
_cache: TtlContextCache["LibraryAclContext"] = TtlContextCache(_ACL_TTL_SEC)


def invalidate_acl_cache() -> None:
    """写端点调：标签/授权变更后清缓存，下次请求重建。协程安全。"""
    _cache.invalidate()


async def build_acl_from_db(db) -> LibraryAclContext:
    """从 DB 一次装载标签全量 + 授权全量 → 判定上下文（各路由共用，单一装载点）。

    S2 优化（评审 §3.1，查询构造原样保留；2026-12-22 loader 选项换非弃用写法）：
    - load_only(id, parent_id) 跳开 name/exclusive/timestamps/关系
    - raiseload(attachments)：**显式禁止**加载/访问附件关系（SQLAlchemy 2.1 弃用 `noload`
      —— 其返回 None 会产生错误结果；`selectinload` 反而会主动多拉一次 attachment_tags，
      属反向操作）。模型层 `LibraryTag.attachments` 亦为 `lazy="raise"`，双重显式收口
    - 进程级缓存（默认 30s TTL）+ 写端点 invalidate_acl_cache() 失效
    """
    from . import models
    from sqlalchemy import select
    from sqlalchemy.orm import raiseload, load_only  # 局部导入：顶层导入会 500（S2 实测）

    nodes_q = (
        select(models.LibraryTag)
        .options(
            load_only(models.LibraryTag.id, models.LibraryTag.parent_id),
            raiseload(models.LibraryTag.attachments),  # 显式禁止加载（替代已弃用的 noload）
        )
    )
    rows_q = (
        select(models.UserLibraryPermission)
        .options(
            load_only(
                models.UserLibraryPermission.user_id,
                models.UserLibraryPermission.tag_id,
                models.UserLibraryPermission.access,
            )
        )
    )

    async def _build() -> LibraryAclContext:
        nodes = (await db.execute(nodes_q)).scalars().all()
        rows = (await db.execute(rows_q)).scalars().all()
        return LibraryAclContext.build(nodes, rows)

    return await _cache.get_or_build(_build)
