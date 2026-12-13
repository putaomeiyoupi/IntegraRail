"""系统管理树（D-19，2026-09-06 用户拍板三棵树 + 编辑保护 + 附件自动打标）。

用户决策（AskUserQuestion 确认）：
1. 合同树（互斥 exclusive 根「合同」）：一级「供货合同」「采购合同」，二级叶子 = 合同编号，
   随合同管理模块下合同的 新建/删除 同步新建/删除；合同编号全局唯一 → 树内不重名。
2. 物资树（互斥根「物资」）：一级叶子 = 物资库「类别」，随物资库 category 严格双向同步
   （某类别不再被任何物资引用 → 自动删叶；受附件挂载 RESTRICT 约束）。
3. 编辑保护：「合同」「业务附件」「物资」三棵树在资料库「标签管理」中不可编辑
   （新建/改名/删除/加子全部拒绝，连 admin 也拒绝——系统树只由业务生命周期驱动）。
4. 附件自动打标：合同管理上传附件按其来源（owner_type + 反查）匹配三棵树最低一级叶子挂标签；
   能推到哪棵就挂哪棵（material→业务附件·物资附件 + 物资树类别叶；
   supply_shipment/purchase_arrival→业务附件·到货 + 合同树合同叶 + 物资树类别叶[可推则挂]）。

实现约定：
- 本模块是「三棵树结构 + 幂等建节点 + 同步函数 + 系统保护判定」唯一真源。
- 系统树判定 = 根名 ∈ {合同, 物资, 业务附件, 调试资料} 的整棵子树（根 parent_id IS NULL 且名字匹配）。
  不新增 DB 字段（避免迁移）；前端经 LibraryTagRead.system 只读字段知晓并隐藏编辑按钮。
- 与 archive_tags.py（业务附件树 / 附件自动归档可见性）并行：archive_tags 只管「业务附件」来源树
  与归档可见性双重校验；本模块管「合同」「物资」两棵新树 + 系统保护。业务附件树建树仍走
  archive_tags（此处只读引用其根名做保护判定，不重复建）。

⛔ **已删除的四个 commit 型入口（审计 P2，2026-10-03）—— 勿重新添加**
  ``ensure_contract_leaf`` / ``ensure_material_category_leaf`` /
  ``remove_contract_leaf`` / ``drop_material_category_leaf``
  （删除前全仓**零调用**、不在 ``__all__``。）

  **为何要删而不是留**：它们走 ``_ensure_node`` / ``db.commit()`` 这条**独立提交**的路，
  而本项目的铁律是「建/删系统树必须用 ``stage_*`` 事务内暂存」——
  ``stage_contract_tree_and_leaf`` 的 docstring 与 ``numbering_alloc.py:113-118``
  都明写「中间 commit 会释放 ``allocate_no`` 行锁 ⇒ **编号并发互斥失效**」。

  ⇒ 这四个函数是**看起来能用、实则是陷阱**的入口：任何后人「顺手调用它们建树/删叶」
  都会在编号分配或合同删除的事务中途提交，从而破坏并发互斥，且**不报错**。
  ⇒ 正确入口只有两个：
    - 建树 + 建叶（业务事务内）：``stage_contract_tree_and_leaf`` / ``stage_material_category_leaf``
    - 启动时补骨架（独立事务，无并发压力）：``ensure_system_trees_on_startup``
    - 删叶（业务事务内）：``stage_drop_category_leaf_if_free``
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .archive_tags import (  # noqa: F401  引用单一真源
    ARCHIVE_OWNER_TYPES,
    COMMISSIONING_ROOT_NAME,
    SOURCE_LABEL_BY_OWNER,
)

# ---------------------------------------------------------------------------
# 系统树结构与常量（唯一真源）
# ---------------------------------------------------------------------------
CONTRACT_ROOT = "合同"      # 互斥根
CONTRACT_BRANCHES = ("供货合同", "采购合同")
MATERIAL_ROOT = "物资"      # 互斥根
# 业务附件树根（真实建树在 archive_tags.py；此处仅引用以作保护判定/引用）
ARCHIVE_ROOT = "业务附件"
# 调试资料树根（2026-10-23 独立建树；真实建树同样在 archive_tags.ensure_source_tree）
COMMISSIONING_ROOT = COMMISSIONING_ROOT_NAME

# 全部系统树根名（编辑保护判定集）
# ⚠️ 新增系统树**必须在此登记**：未登记 ⇒ 该树在「标签管理」页可被人工改名/删除，
#    从而把自动归档的来源标签弄丢（表现为上传后资料库里查不到，且不报错）。
SYSTEM_ROOT_NAMES = frozenset(
    {CONTRACT_ROOT, MATERIAL_ROOT, ARCHIVE_ROOT, COMMISSIONING_ROOT}
)


async def _find(db, parent_id: Optional[int], name: str) -> Optional[models.LibraryTag]:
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
    db.add(node)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        node = await _find(db, parent_id, name)
        if node is not None:
            return node
        raise
    await db.refresh(node)
    return node


async def _root(db: AsyncSession, root_name: str) -> Optional[models.LibraryTag]:
    return await _find(db, None, root_name)


async def _stage_node(
    db: AsyncSession,
    *,
    parent_id: Optional[int],
    name: str,
    exclusive: bool = False,
) -> models.LibraryTag:
    """事务内暂存建节点（**不 commit、不 rollback**）：供业务主事务内随主记录一同提交。

    调用方在自身 commit 前调用；已存在则返回既有节点。⚠️ 不得在本函数内 rollback——
    会破坏调用方主事务（其已 add 未 flush 的业务记录将一并回滚）。并发撞唯一约束属
    极端情形：让 IntegrityError 上抛使整个业务事务原子失败（正确语义），由调用方外层处理。
    """
    node = await _find(db, parent_id, name)
    if node is not None:
        return node
    node = models.LibraryTag(parent_id=parent_id, name=name, exclusive=exclusive)
    db.add(node)
    await db.flush()
    return node


# ---------------------------------------------------------------------------
# 合同树（根「合同」→ 供货合同/采购合同 → 合同编号）
# ---------------------------------------------------------------------------
async def ensure_contract_tree(db: AsyncSession) -> int:
    """幂等建合同树骨架（根 + 供货/采购两级分支）。返回根 id。"""
    root = await _ensure_node(db, parent_id=None, name=CONTRACT_ROOT, exclusive=True)
    for b in CONTRACT_BRANCHES:
        await _ensure_node(db, parent_id=root.id, name=b)
    return root.id


async def contract_leaf(db: AsyncSession, branch: str, contract_no: str) -> Optional[models.LibraryTag]:
    """定位合同编号叶（分支不存在则返回 None，由调用方决定是否补齐）。"""
    root = await _root(db, CONTRACT_ROOT)
    if root is None:
        return None
    branch_node = await _find(db, root.id, branch)
    if branch_node is None:
        return None
    return await _find(db, branch_node.id, contract_no)


async def stage_contract_tree_and_leaf(
    db: AsyncSession, branch: str, contract_no: str
) -> Optional[models.LibraryTag]:
    """事务内暂存：合同树骨架（根+分支）+ 编号叶，**不 commit**——随合同创建主事务一并提交。

    供 create_supply_contract / create_purchase_contract 在最终 commit 前调用，
    避免因中间 commit 释放 allocate_no 行锁（编号并发互斥失效）。
    """
    root = await _stage_node(db, parent_id=None, name=CONTRACT_ROOT, exclusive=True)
    branch_node = await _stage_node(db, parent_id=root.id, name=branch)
    return await _stage_node(db, parent_id=branch_node.id, name=contract_no)


# ---------------------------------------------------------------------------
# 物资树（根「物资」→ 类别叶）
# ---------------------------------------------------------------------------
async def ensure_material_tree(db: AsyncSession) -> int:
    """幂等建物资树（仅根；类别叶由物资生命周期驱动）。返回根 id。"""
    root = await _ensure_node(db, parent_id=None, name=MATERIAL_ROOT, exclusive=True)
    return root.id


async def material_category_leaf(db: AsyncSession, category: str) -> Optional[models.LibraryTag]:
    """定位类别叶（category 空 → None）。"""
    if not category or not str(category).strip():
        return None
    root = await _root(db, MATERIAL_ROOT)
    if root is None:
        return None
    return await _find(db, root.id, str(category).strip())


async def stage_material_category_leaf(db: AsyncSession, category: Optional[str]) -> Optional[models.LibraryTag]:
    """事务内暂存：物资树根 + 类别叶（不 commit），随物资创建主事务提交。category 空 → None。

    R-0320：签名原收 `str`，但调用方传的是 `mat.category`（Optional）—— 内部本就用
    `(category or "").strip()` 处理空值，签名跟着放宽才对。
    """
    category = (category or "").strip()
    if not category:
        return None
    root = await _stage_node(db, parent_id=None, name=MATERIAL_ROOT, exclusive=True)
    return await _stage_node(db, parent_id=root.id, name=category)


async def stage_drop_category_leaf_if_free(db: AsyncSession, category: str) -> bool:
    """事务内删类别叶（不 commit）：仅当叶存在且无附件挂载时删。返回是否已删/无需删。"""
    category = (category or "").strip()
    if not category:
        return True
    leaf = await material_category_leaf(db, category)
    if leaf is None:
        return True
    ref = (await db.execute(
        select(models.AttachmentTag.attachment_id).where(models.AttachmentTag.tag_id == leaf.id).limit(1)
    )).first()
    if ref:
        return False
    await db.delete(leaf)
    return True


async def category_still_in_use(db: AsyncSession, category: str, exclude_material_id: Optional[int] = None) -> bool:
    """某类别是否仍被物资引用（exclude_material_id 用于删除/改名前排除自身）。"""
    category = (category or "").strip()
    if not category:
        return False
    stmt = select(models.Material.id).where(models.Material.category == category)
    if exclude_material_id is not None:
        stmt = stmt.where(models.Material.id != exclude_material_id)
    return (await db.execute(stmt.limit(1))).first() is not None


# ---------------------------------------------------------------------------
# 附件自动打标：owner_type/owner_id → 可挂的系统树叶子（能推则挂）
# ---------------------------------------------------------------------------
async def resolve_attachment_biz_tags(
    db: AsyncSession, owner_type: str, owner_id: int
) -> list[models.LibraryTag]:
    """按附件来源解析应挂的「合同/物资」树叶子标签（业务附件树来源标签由 archive_tags 管，不在此列）。

    - material           → 物资树：该物资 category 叶（category 空则无）
    - supply_shipment    → 合同树「供货合同/{contract_no}」叶 + 物资树：到货明细物资的 category 叶
    - purchase_arrival   → 合同树「采购合同/{contract_no}」叶 + 物资树：到货明细物资的 category 叶
    - supply_transfer    → 合同树「供货合同/{contract_no}」叶 + 物资树：关联到货单明细物资的 category 叶（2026-10-17）
    - purchase_signoff   → 合同树「采购合同/{contract_no}」叶 + 物资树：关联到货单明细物资的 category 叶（2026-10-17）
    - 其它/推不到        → 空列表（能推则挂；推不到该维度不挂，不阻断上传）

    返回叶节点列表（可能为空）。⚠️ 内部用 staged 变体（**不 commit**）——附件上传调用方处于
    自身事务中，提前 commit 会破坏上传原子性；叶缺失自动补齐随上传事务一并提交。
    """
    out: list[models.LibraryTag] = []
    if owner_type == "material":
        mat = await db.get(models.Material, owner_id)
        if mat and (mat.category or "").strip():
            leaf = await stage_material_category_leaf(db, mat.category)
            if leaf:
                out.append(leaf)
        return out

    if owner_type == "supply_shipment":
        ship = await db.get(models.SupplyShipment, owner_id)
        if ship is None:
            return out
        # R-0320：c 被三个分支复用（供货/采购×2），mypy 只认第一次推断 ⇒ 分别命名
        sc = await db.get(models.SupplyContract, ship.contract_id)
        if sc:
            leaf = await stage_contract_tree_and_leaf(db, "供货合同", sc.contract_no)
            if leaf:
                out.append(leaf)
        item = await db.get(models.SupplyItem, ship.item_id)
        if item:
            mat = await db.get(models.Material, item.material_id)
            if mat and (mat.category or "").strip():
                leaf = await stage_material_category_leaf(db, mat.category)
                if leaf:
                    out.append(leaf)
        return out

    if owner_type == "purchase_arrival":
        pa = await db.get(models.PurchaseArrival, owner_id)
        if pa is None:
            return out
        pc = await db.get(models.PurchaseContract, pa.contract_id)
        if pc:
            leaf = await stage_contract_tree_and_leaf(db, "采购合同", pc.contract_no)
            if leaf:
                out.append(leaf)
        pit = await db.get(models.PurchaseItem, pa.item_id)
        if pit is not None:
            mat = await db.get(models.Material, pit.material_id)
            if mat and (mat.category or "").strip():
                leaf = await stage_material_category_leaf(db, mat.category)
                if leaf:
                    out.append(leaf)
        return out

    if owner_type == "supply_transfer":
        tr = await db.get(models.TransferRecord, owner_id)
        if tr is None:
            return out
        # R-0320：这个函数里 c 被多个分支复用（供货/采购合同），mypy 只认第一次推断
        sc = await db.get(models.SupplyContract, tr.contract_id)
        if sc:
            leaf = await stage_contract_tree_and_leaf(db, "供货合同", sc.contract_no)
            if leaf:
                out.append(leaf)
        ship = await db.get(models.SupplyShipment, tr.shipment_id) if tr.shipment_id else None
        item = await db.get(models.SupplyItem, ship.item_id) if ship else None
        if item:
            mat = await db.get(models.Material, item.material_id)
            if mat and (mat.category or "").strip():
                leaf = await stage_material_category_leaf(db, mat.category)
                if leaf:
                    out.append(leaf)
        return out

    if owner_type == "purchase_signoff":
        sg = await db.get(models.PurchaseSignoff, owner_id)
        if sg is None:
            return out
        pc2 = await db.get(models.PurchaseContract, sg.contract_id)
        if pc2:
            leaf = await stage_contract_tree_and_leaf(db, "采购合同", pc2.contract_no)
            if leaf:
                out.append(leaf)
        arr = await db.get(models.PurchaseArrival, sg.arrival_id) if sg.arrival_id else None
        pit = await db.get(models.PurchaseItem, arr.item_id) if arr else None
        if pit is not None:
            mat = await db.get(models.Material, pit.material_id)
            if mat and (mat.category or "").strip():
                leaf = await stage_material_category_leaf(db, mat.category)
                if leaf:
                    out.append(leaf)
        return out
    return out


# ---------------------------------------------------------------------------
# 系统保护判定（编辑拦截 + 前端只读下发共用）
# ---------------------------------------------------------------------------
async def tag_system_root_name(db: AsyncSession, tag_id: int) -> Optional[str]:
    """返回节点所在树的系统根名（若为系统树），否则 None。沿 parent 上溯到根。"""
    node = await db.get(models.LibraryTag, tag_id)
    if node is None:
        return None
    # R-0320：cur 会在循环里被赋成 Optional（db.get 可能返回 None），标注要跟上
    cur: Optional[models.LibraryTag] = node
    guard = 0
    while cur is not None and cur.parent_id is not None and guard < 100:
        cur = await db.get(models.LibraryTag, cur.parent_id)
        if cur is None:
            return None
        guard += 1
    if cur is None:   # R-0320：循环条件为假时 cur 可能是 None（上面 while 已判，这里补出口）
        return None
    if cur.parent_id is None and cur.name in SYSTEM_ROOT_NAMES:
        return cur.name
    return None


# ---------------------------------------------------------------------------
# 启动自检（main.lifespan 调用）：确保合同/物资树骨架存在
# ---------------------------------------------------------------------------
async def ensure_system_trees_on_startup() -> Optional[str]:
    """启动自检：独立会话幂等建「合同」「物资」两棵系统树骨架。失败不阻断启动。

    业务附件树由 archive_tags 负责（D-17 已在 main.lifespan 调用 ensure_source_tree_on_startup）。
    返回第一个失败描述（None 表示就绪）；合同/物资叶子由业务生命周期驱动，不在此建。
    """
    from .database import SessionLocal

    errs: list[str] = []
    async with SessionLocal() as db:
        try:
            await ensure_contract_tree(db)
        except Exception as e:  # noqa: BLE001
            errs.append(f"合同树: {e}")
        try:
            await ensure_material_tree(db)
        except Exception as e:  # noqa: BLE001
            errs.append(f"物资树: {e}")
    return "; ".join(errs) if errs else None
