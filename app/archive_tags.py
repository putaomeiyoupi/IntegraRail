"""合同业务附件 → 资料库「业务附件」来源树（D-17，2026-09-06 用户拍板路线 A）。

需求背景：合同管理内上传的附件（到货/物资）也要纳入资料库管理。用户决策三项：
1) 来源树 = 互斥单选树（exclusive 根「业务附件」+ 每来源一个子标签）；
2) 打标机制 = 上传自动挂（后端收口，零感知）+ 「归档管理」页人工可改；
3) 可见性 = 双重校验（业务侧可读 AND 资料库标签放行）。

本模块是「owner_type ↔ 来源标签」的唯一映射真源：

    material            →  业务附件 / 物资附件
    supply_shipment     →  业务附件 / 供货到货
    purchase_arrival    →  业务附件 / 采购到货
    supply_transfer     →  业务附件 / 供货移交    （2026-10-17：移交记录新增附件列）
    purchase_signoff    →  业务附件 / 采购签收    （2026-10-17：采购侧对称新功能）

    commissioning_record→  调试资料 / 调试记录    （Q2：调试记录附件 v1 就归档）
    commissioning_guide →  调试资料 / 调试指南    （2026-10-23：设备调试指南 PDF）

🔴 2026-10-23（用户拍板）：调试类附件**不再挂在「业务附件」树下** —— 单独建一棵
系统树「调试资料」（根 exclusive=True）。业务附件树保留其余 5 个来源。
理由：调试资料与「物资/到货/签收」类业务单据语义不同，混在一棵互斥树里既不好找、
也让「业务附件归档」页的措辞名不副实。
⚠️ 旧节点「业务附件/调试记录」由一次性迁移删除（实测 0 附件，见迁移脚本）。

约定：
- 系统来源标签由本模块**幂等 ensure**（按 (parent_id, name) 查重，NULL 父级唯一约束
  在 PG 不去重，故业务层显式查重 + IntegrityError 兜底）。
- 上传自动挂载**不需要**调用方具备该标签的 library 写授权：来源标签是系统溯源属性，
  业务用户可能根本没有资料库权限；是否在资料库可见仍由标签级 ACL 另行决定。
- 挂载规则（祖先链去重 / exclusive 树单选）由 attachments._validate_tag_set 统一把关，
  本模块只负责"找到/建出"来源子标签对象。
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import models

# 来源树根名（勿与既有标签重名，否则 ensure 会复用它）
SOURCE_ROOT_NAME = "业务附件"
# 调试资料来源树根名（2026-10-23 独立建树，见模块 docstring）
COMMISSIONING_ROOT_NAME = "调试资料"

# owner_type → 来源子标签名（命名与业务 UI 措辞一致；改动会改变自动归档归属）
SOURCE_LABEL_BY_OWNER: dict[str, str] = {
    "material": "物资附件",
    # R-0291 P3-B：资产交付佐证（现场装机 → 客户仓的确认依据）
    "asset": "资产交付佐证",
    "supply_shipment": "供货到货",
    "purchase_arrival": "采购到货",
    "supply_transfer": "供货移交",
    "purchase_signoff": "采购签收",
    "commissioning_record": "调试记录",
    "commissioning_guide": "调试指南",
}

# owner_type → 所属来源树根名（**缺省 = 业务附件**；只有调试类另起一棵树）
# ⚠️ 未列出的 owner_type 一律归业务附件树，加新树必须显式登记 —— 否则新叶子会悄悄
#    长到业务附件树下（互斥树单选 ⇒ 后面调试记录/指南互相挤掉）。
SOURCE_TREE_BY_OWNER: dict[str, str] = {
    "commissioning_record": COMMISSIONING_ROOT_NAME,
    "commissioning_guide": COMMISSIONING_ROOT_NAME,
}

ARCHIVE_OWNER_TYPES: tuple[str, ...] = tuple(SOURCE_LABEL_BY_OWNER)


def source_tree_name_for(owner_type: str) -> str:
    """返回 owner_type 所属来源树根名（未知 owner 也回落业务附件，见上注释）。"""
    return SOURCE_TREE_BY_OWNER.get(owner_type, SOURCE_ROOT_NAME)


async def _find(db: AsyncSession, parent_id: Optional[int], name: str) -> Optional[models.LibraryTag]:
    return (
        await db.execute(
            select(models.LibraryTag).where(
                models.LibraryTag.parent_id.is_not_distinct_from(parent_id),
                models.LibraryTag.name == name,
            )
        )
    ).scalars().first()


async def _ensure_node(
    db: AsyncSession,
    *,
    parent_id: Optional[int],
    name: str,
    exclusive: bool = False,
) -> models.LibraryTag:
    """幂等建节点：存在即返回；不存在则建（IntegrityError 并发兜底后重查）。"""
    node = await _find(db, parent_id, name)
    if node is not None:
        return node
    node = models.LibraryTag(parent_id=parent_id, name=name, exclusive=exclusive)
    try:
        # B6-03：用 SAVEPOINT 而非调用方事务的 commit/rollback ——
        #   并发唯一冲突只回滚到保存点，不把调用方已 flush 的业务写入（如 ship 行）一起回滚。
        async with db.begin_nested():
            db.add(node)
            await db.flush()
    except IntegrityError:
        node = await _find(db, parent_id, name)
        if node is not None:
            return node
        raise
    return node


async def ensure_source_tree(db: AsyncSession) -> Optional[int]:
    """幂等建**全部**来源树（业务附件 + 调试资料，各建根与其来源子标签）。

    返回「业务附件」根 id（历史签名；异常时由调用方决定是否容忍）。
    ⚠️ 2026-10-23 起来源树不止一棵：本函数按 `SOURCE_TREE_BY_OWNER` **分组**建树，
    新增来源树只需在映射里登记，无需改此处循环。
    """
    # 按树分组：root_name -> [子标签名...]（dict 保序 ⇒ 建树顺序稳定）
    grouped: dict[str, list[str]] = {}
    for owner, label in SOURCE_LABEL_BY_OWNER.items():
        grouped.setdefault(source_tree_name_for(owner), []).append(label)
    main_root_id: Optional[int] = None
    for root_name, labels in grouped.items():
        root = await _ensure_node(db, parent_id=None, name=root_name, exclusive=True)
        if root_name == SOURCE_ROOT_NAME:
            main_root_id = root.id
        for label in labels:
            await _ensure_node(db, parent_id=root.id, name=label)
    return main_root_id


async def source_tag_for(
    db: AsyncSession, owner_type: str
) -> Optional[models.LibraryTag]:
    """返回 owner_type 对应的来源子标签（所属树缺失自动幂等补齐）；未知 owner 返回 None。"""
    label = SOURCE_LABEL_BY_OWNER.get(owner_type)
    if not label:
        return None
    root_name = source_tree_name_for(owner_type)
    root = await _find(db, None, root_name)
    if root is None:
        root = await _ensure_node(db, parent_id=None, name=root_name, exclusive=True)
    child = await _find(db, root.id, label)
    if child is None:
        child = await _ensure_node(db, parent_id=root.id, name=label)
    return child


async def ensure_source_tree_on_startup() -> Optional[int]:
    """启动自检（main.lifespan 调用）：开独立会话幂等建来源树。

    失败不抛出（仅返回 None 并让调用方记日志）——业务附件上传路径会惰性补齐，
    来源树缺失不应阻断整个服务启动。
    """
    from .database import SessionLocal

    try:
        async with SessionLocal() as db:
            root = await ensure_source_tree(db)
            # B6-03：建树提交时机归调用方（_ensure_node 不再中途 commit）⇒ 启动入口自己 commit
            await db.commit()
            return root
    except Exception:
        return None
