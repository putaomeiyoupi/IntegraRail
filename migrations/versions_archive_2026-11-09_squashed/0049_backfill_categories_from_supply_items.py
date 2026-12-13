"""0049 按明细分类文字回填「分类」主数据树（收敛 2026-09-01 树形化留下的分叉）

背景：为什么会出现「物资明细有分类，但『分类』页 0 个分类」
----------------------------------------------------------
2026-09-01 的两次改造共同造成了这个分叉，**都不是 bug，是既定决策的后果**：

- ``0023``（分类下沉为合同级）：把全局分类**复制**到每个现有供货合同；其模块注释明确写着
  「明细 ``SupplyItem.cate1~cate4`` 为**自由文本快照，不受影响**」—— 即明细的分类文字
  **刻意不跟随**主数据。
- ``0024``（分类树形化）：因「0023 回填的平铺数据无树语义」而 ``DELETE FROM categories``
  （**用户当时拍板「清空掉」**）⇒ **所有合同的分类树归零**，等待用户按新树语义重建。

此后只有部分合同（手工 / Excel 导入）重建了树，其余合同的树一直为空，而它们明细里的
分类文字仍在 —— 于是「物资明细」有 3 级分类、「分类」页显示「共 0 个分类」。

本迁移做什么
------------
对每个供货合同，把其**全部明细**的 ``cate1..cate6`` 链**反向** find-or-create 进该合同的分类树。
收敛后：① 两个页面口径一致；② 明细弹窗的分类级联下拉可用（``cateTreeDepth`` 依赖树深度，
树空 ⇒ 不渲染任何分类下拉）；③ 分类页可按树检索这些明细。

与运行时同步函数的**语义对齐**
------------------------------
规则与 ``app/routers/supply.py::_sync_import_categories`` **逐条一致**（故人工新增 / 导入 /
本回填三条路径产出同一棵树）：按 ``cate1 → cate6`` 顺序逐级 find-or-create、**遇首个空级即截断**、
同级同父同名幂等复用、**仅新增，从不删除或改名**。

幂等性（存量库必须能直接 upgrade 上来）
--------------------------------------
本迁移在生产库上可能遇到三种状态，都已覆盖：
① 树为空 → 按明细建出完整链；② 树部分覆盖 → 只补缺的节点；③ 已完全覆盖 → **新增 0 条，纯 no-op**。
重跑同样成立（第二次运行新增 0 条）。

⚠️ **不能用 ``INSERT ... ON CONFLICT`` 实现幂等**
唯一约束是 ``uq_cat_contract_parent_name (contract_id, parent_id, name)``，
而 **PG 里 NULL 互不相等** ⇒ ``parent_id IS NULL`` 的**根级节点不被该约束去重**：
用 ON CONFLICT 会**重复插入根节点**（且不报错），幂等性静默失效。
故本迁移一律走「显式 SELECT 出该合同全部节点 → 内存建 ``(parent_id, name)`` 映射 → 缺则 INSERT」。

⚠️ **必须跳过 UI 占位文本**（否则生产库会冒出叫「（未选）」的分类节点）
旧版前端曾把下拉占位项的文本当分类值提交（2026-09-12 已修，dev 存量亦已清理）。
生产库是否残留同型脏值未知 ⇒ 本迁移在建树前先把这类段落**跳过**，
``_PLACEHOLDERS`` 是**写下本迁移时**的冻结快照。
（本迁移**只读不改** ``supply_items``：脏值清理是另一件事，不在本迁移职责内；
应用读侧已统一归一，故不清理也不会影响可见语义。）

⚠️ 字段名与占位符**刻意冻结内联**，不 ``import app.cate_levels``
---------------------------------------------------------------
与 ``0045`` 把权限码白名单字面写死同款纪律：迁移必须**冻结当时语义**，否则未来把层级容量
提到 8 级会让这个历史迁移的行为随版本漂移。**推论（有意为之）**：将来新增的 ``cate7/cate8``
**不会**由本迁移回填 —— 那是新增列的迁移该管的事。

Alembic 事务行为
----------------
``upgrade()`` 内的读写跑在 alembic 的**单一迁移事务**里（PG 支持事务性 DDL/DML），
任一步失败整体回滚，绝不会留下「建了一半的树」。
"""
from typing import Union

from alembic import op
import sqlalchemy as sa

revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, None] = "b1c2d3e4f5a6"  # 0048 供货明细新增 cate5/cate6 列
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

# 冻结快照（2026-09-12）：层级容量 6 ⇒ 明细侧的 6 个分类列。**不要**改为 import 单一真源。
_CATE_FIELDS: tuple[str, ...] = ("cate1", "cate2", "cate3", "cate4", "cate5", "cate6")

# 冻结快照（2026-09-12）：UI 占位文本，绝不建成分类节点。与 app.cate_levels.CATE_PLACEHOLDERS 同源快照。
_PLACEHOLDERS: frozenset = frozenset({
    "（未选）", "(未选)", "未选",
    "（空）", "(空)",
})


def _paths_from_rows(rows) -> dict[int, list[tuple[str, ...]]]:
    """把明细行折成「合同 → 去重后的分类路径列表」。遇首个空级（或占位符）即截断。

    纯函数（不碰 DB），便于在用例里直接验证截断 / 去重 / 跳占位符三条规则。
    """
    out: dict[int, list[tuple[str, ...]]] = {}
    seen: set[tuple[int, tuple[str, ...]]] = set()
    for r in rows:
        path: list[str] = []
        for f in _CATE_FIELDS:
            seg = (r[f] or "").strip()
            if not seg or seg in _PLACEHOLDERS:
                break
            path.append(seg)
        if not path:
            continue
        key = (r["contract_id"], tuple(path))
        if key in seen:
            continue
        seen.add(key)
        out.setdefault(r["contract_id"], []).append(tuple(path))
    return out


def upgrade() -> None:
    bind = op.get_bind()

    # ---------- ① 取全部明细的分类列（一次性读完，避免逐行查询） ----------
    cols = ", ".join(_CATE_FIELDS)
    rows = bind.execute(
        sa.text(f"SELECT id, contract_id, {cols} FROM supply_items ORDER BY contract_id, id")
    ).mappings().all()

    paths_by_cid = _paths_from_rows(rows)
    if not paths_by_cid:
        print("[分类回填] 明细里没有可用的分类文字，跳过（全新库 / 未填分类的库均为 no-op）")
        return

    # ---------- ② 逐合同 find-or-create ----------
    total_added = 0
    for cid in sorted(paths_by_cid):
        # 载入该合同全部现有节点 → (parent_id, name) 映射。
        # ⚠️ 键里的 parent_id 可能是 None（根级）；比较时一律用元组直接比，
        #    天然 NULL-safe（不要写成 SQL 的 `parent_id = :pid`，那对 NULL 永远不成立）。
        existing = {}
        for n in bind.execute(
            sa.text(
                "SELECT id, parent_id, name, level FROM categories WHERE contract_id = :cid"
            ),
            {"cid": cid},
        ).mappings():
            existing[(n["parent_id"], n["name"])] = n

        added = 0
        for path in paths_by_cid[cid]:
            parent_id = None
            parent_level = 0
            for name in path:
                node = existing.get((parent_id, name))
                if node is None:
                    new_id = bind.execute(
                        sa.text(
                            "INSERT INTO categories "
                            "(created_at, updated_at, contract_id, parent_id, level, name) "
                            "VALUES (now(), now(), :cid, :pid, :lvl, :name) RETURNING id"
                        ),
                        {"cid": cid, "pid": parent_id, "lvl": parent_level + 1, "name": name},
                    ).scalar()
                    node = {"id": new_id, "level": parent_level + 1}
                    existing[(parent_id, name)] = node
                    added += 1
                parent_id = node["id"]
                parent_level = node["level"]
        total_added += added
        print(f"[分类回填] 合同 {cid}：新增 {added} 个分类节点")

    print(f"[分类回填] 完成：合计新增 {total_added} 个分类节点（已有节点全部复用，未删改任何数据）")


def downgrade() -> None:
    """回退本迁移 —— **刻意不做数据回滚**（与 ``0045`` / ``0025`` 同款声明）。

    本迁移只新建分类节点，且**没有留标记**记录「哪些节点是它建的」；而在它之后，
    用户完全可能继续手工编辑这棵树（改名 / 加子级 / 删除无子级的节点）。
    此时按「删除新增节点」回滚会**误删用户自己建的数据**，或撞上
    ``parent_id`` 的 ``ON DELETE RESTRICT`` 而失败 —— 属破坏性操作，不做。

    ⚠️ 因此 ``downgrade`` 是 no-op：回退本迁移**不会**让分类树回到迁移前的样子。
    这与项目既有惯例一致（数据回填类迁移的 downgrade 只保证链可回退、``upgrade`` 可重放；
    重放时因幂等而新增 0 条，结果与首次执行相同）。
    """
