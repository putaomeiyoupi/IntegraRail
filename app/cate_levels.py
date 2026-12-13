"""供货合同「明细级分类」的层级容量 —— **单一真源**。

背景（2026-09-12「浮动层级」改造）
----------------------------------
改造前：层级数被硬编码为 4，散落在 9 个后端文件 + 2 个前端文件的魔数里
（``cate4`` 字面量、``>= 4`` 门禁、``[4:]`` 切片、``[1,2,3,4]`` 数组…）。
改造后：**层级数只由本模块的 ``MAX_CATE_LEVEL`` 决定**，其余各处一律派生。

⚠️ **禁止再次硬编码**：任何地方出现字面量 4 / "四级" / 四个 ``cate*`` 的显式展开，
都应改为遍历 ``CATE_FIELDS`` / ``CATE_LABELS``，或引用 ``MAX_CATE_LEVEL``。
守卫用例：``tests/api/test_supply_cate_level.py``（含前端常量同步校验）。

为什么是 6（实测依据，dev 库 2026-09-12）
-----------------------------------------
    categories 树 max(level)          : 4      （16 节点：1级4 / 2级6 / 3级5 / 4级仅1）
    各合同实际树深                    : 最深 4（contract 6）；另两个 3
    supply_items 12 行实际用到的深度  : 3级 = 9 行（75%）、4级 = 1、2级 = 1、未分类 = 1
    cate1~cate4 非空                  : 11 / 11 / 10 / 1
    独立旁证                          : 某工程源表近千行，chain 最长 4 层

⇒ **现实极值 4 级**，且现行 4 级上限**从未被顶住过**（全库仅 1 行用到第 4 级）。
⇒ ``6 = 现实极值 + 2 层余量``（约现实用量的 2 倍）。

**刻意不取 8/10**：实施成本差≈0（本模块把层级数单点化后，加级只改一个数字），
但会让 Excel 模板多出 8~10 个分类列（填表人的认知成本）+ 库里多出几乎恒 NULL 的列
（schema 噪声），换的是 0 概率的收益。**6 不是墙，是可调默认值。**

如何提高上限（三步，约 15 分钟）
--------------------------------
1. 改本文件的 ``MAX_CATE_LEVEL``（并同步前端 ``contracts_supply.js`` 的
   ``CATE_LEVELS`` —— 有守卫用例会强制两者一致）；
2. ``app/models/contract.py`` 的 ``SupplyItem`` 与 ``app/schemas/contract.py`` 的
   Create / Read / Update 各补显式字段声明（**刻意保持显式**：显式优于动态生成，
   且迁移行为需冻结在写下它的那一刻）；
3. 新增一个幂等迁移 ``ADD COLUMN IF NOT EXISTS``。
   其余全部派生：导入别名、判重键、导入管线、导出表头、分类树门禁、前端层。

安全性不变量（已写成守卫用例）
------------------------------
扩容**不改变任何历史数据的判重结果**：``_cate_key`` 尾部全为 ``None``，
``(mid, cate1..cate4, None, None)`` 与扩容前的 4 元组**语义逐字等价**。
"""

from typing import Optional, Tuple

# 明细级分类的**容量上限**（= 可用的最深层级）。改这一个数字即可调整全局上限。
MAX_CATE_LEVEL: int = 6

#: 列名字段元组 ``("cate1", ..., "cateN")`` —— 判重 / 导入 / 导出 / DDL 的遍历真源。
CATE_FIELDS: Tuple[str, ...] = tuple(f"cate{i}" for i in range(1, MAX_CATE_LEVEL + 1))

#: 中文数字（支持到十级；再往上需扩本元组 —— 但到那时更该重新评估存储方案）。
_CATE_CN: Tuple[str, ...] = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")


def cate_label(level: int) -> Optional[str]:
    """第 ``level`` 级的中文名（``3 → "三级分类"``）；超出 ``_CATE_CN`` 范围返回 ``None``。

    导入侧用它构造「超出容量上限」的表头别名集，从而对超限模板做**显式拒绝**
    而不是静默忽略（静默忽略 = 用户以为填了、实际没生效，属本项目明令禁止的误导形态）。
    """
    if 1 <= level <= len(_CATE_CN):
        return f"{_CATE_CN[level - 1]}级分类"
    return None


#: 中文层级名 ``("一级分类", ..., "N级分类")`` —— Excel 表头与导入别名真源。
CATE_LABELS: Tuple[str, ...] = tuple(
    (cate_label(i) or "") for i in range(1, MAX_CATE_LEVEL + 1)
)

#: 「未选」类**占位文本**（UI 下拉的占位项文案）—— 它们**不是**分类名。
#: ⚠️ 2026-09-12 实测的重大数据污染坑：弹窗下拉的占位项是
#: ``<option value="">（未选）</option>``，而保存路径取的是 ``option.text`` 而非 ``value``，
#: 于是用户「不选分类」时，``'（未选）'`` 这个**字符串本身**被当成分类文本写进了
#: ``supply_items.cateN``。后果不止难看：判重键会把它当「有值」，与真 ``NULL`` 的同一物资
#: **判不出重复**；分类树同步还会把「（未选）」当成真实分类名建节点。
#: 故在**所有入口**（schema / 导入 / 前端）一律归一为 ``None``。
CATE_PLACEHOLDERS: frozenset = frozenset({
    "（未选）", "(未选)", "未选",
    "（空）", "(空)",
})


def normalize_cate(v) -> Optional[str]:
    """把单个分类值归一化：``None`` / 纯空白 / **占位文本** → ``None``；其余返回 strip 后的原值。

    只做归一，不抛错 —— 因为「未选」的语义就是「没有分类」，是**合法的**输入，
    只是不该以文本形式落库（见 ``CATE_PLACEHOLDERS`` 的说明）。
    本函数是分类值进入系统的**唯一净化入口**，三处消费：schema 校验、Excel 导入、前端镜像。
    """
    if v is None:
        return None
    s = str(v).strip()
    if not s or s in CATE_PLACEHOLDERS:
        return None
    return s


def normalize_cates(values) -> Tuple:
    """按序归一化一串分类值（与 ``CATE_FIELDS`` 对齐使用）。"""
    return tuple(normalize_cate(v) for v in values)


def cate_values(obj) -> Tuple:
    """按 ``CATE_FIELDS`` 顺序取出 ORM 对象 / schema 对象的各级分类值。

    ⚠️ 一律用本函数取「一串分类」，不要手写 ``obj.cate1, obj.cate2, ...`` ——
    手写会在提高层级上限时漏项，且漏项是**静默**的（判重/落库少一级，不报错）。
    """
    return tuple(getattr(obj, f, None) for f in CATE_FIELDS)


def cate_key(material_id, cates) -> Tuple:
    """供货明细去重键：物资 + 各级分类一起判定（空串与 None 等价）。

    ``cates`` 为按 ``CATE_FIELDS`` 顺序的分类值序列。
    **所有调用点必须传满 ``len(CATE_FIELDS)`` 个值**（用 ``cate_values()`` 取），
    否则元组长度不一致 ⇒ 判重失效、历史行会被重复导入。
    """
    return (material_id,) + tuple((v or None) for v in cates)


__all__ = [
    "MAX_CATE_LEVEL",
    "CATE_FIELDS",
    "CATE_LABELS",
    "CATE_PLACEHOLDERS",
    "cate_label",
    "normalize_cate",
    "normalize_cates",
    "cate_values",
    "cate_key",
]
