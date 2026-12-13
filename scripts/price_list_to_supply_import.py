#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把「工程设备清单价格表」转换为本项目「供货合同物资明细导入模板」格式。

用法
----
    python scripts/price_list_to_supply_import.py <源文件.xlsx>
        [--out-dir DIR]        # 默认 deliverables/
        [--sheet NAME]         # 默认取活动工作表
        [--header-row N]       # 默认 0 = 自动探测含「设备名称」的表头行
        [--tax-rate 13]        # 写入「税率(%)」列，默认 13（=13%）
        [--default-spec S]     # 型号规格空值兜底
        [--default-brand B]    # 品牌空值兜底
        [--default-unit U]     # 单位空值兜底
        [--l1-at N]            # **正式生成必填**：源表顶级章节(L1) 填入模板第几级分类（1~MAX_CATE_LEVEL）
                               #   ⚠️ 无真默认值 —— 每次运行都必须向用户重新确认；`--dry-run` 可省（仅出分析）
        [--pad-cates A,B]      # L1 上方各级的填充值，由粗到细；**--l1-at > 1 时必填且每级都必须非空**
                               #   ⚠️ 不许留空：分类树按「遇首个空级截断」建路径，缺口会让分类整条丢弃
        [--no-merge-duplicates] # 关闭「重复明细合并数量」（**默认开启**）
        [--dry-run]            # 只打印识别报告，不落盘

产物
----
1. ``供货明细导入_<名>.xlsx`` —— 列数与表头**全部派生**自
   ``app/export_xlsx.SUPPLY_ITEM_IMPORT_HEADERS``（**单一真源**，其本身又派生自
   ``app/cate_levels.py::MAX_CATE_LEVEL``）。当前 6 级分类 ⇒ **14 列**
   （6 分类 + 设备名称/型号规格/单位/计划量/单价/税率/备注/原表格行号）。项目扩容时本脚本自动跟随。
   末列「原表格行号」写**源表物理行号**（2026-09-13 新增），供导入后回溯溯源。
2. ``物资库导入_<名>.xlsx`` —— 名称/型号规格/品牌/单位/类别，按三元组去重。

为什么要两个文件
----------------
``app/routers/supply.py::import_supply_items`` 的规则是：明细导入按「设备名称 + 型号规格」
到物资库匹配，**只要有一行匹配不到就整批不导入**。所以正确顺序是：
先导「物资库导入」把物资建库拿到编码，再导「供货明细导入」。

源表识别规则（本脚本的核心）
----------------------------
源表是典型的「工程量清单」形态：标题行 + 工程名称行 + 表头行，数据行靠**序号列**表达层级。
序号列取值有三类，判定顺序不可调换：

0. **章末汇总行**（最先判定）：名称列为空、而第 1 列写着「小计 / 不含税合计」（偶见错位的「定制」）
   → **直接排除**。不排除的话其第 1 列会被当成序号 → 误判为明细行，以空名称/空数量/空单价进入
   模板（导入必失败），空名称还会让多行撞成同一条「空明细」。
1. **分类行**
   - 中文数字（一/二/三…**十/十一/十二/十三**…）：若其数值恰好等于「顶级章节计数 + 1」→
     升级为**一级分类**；否则是当前章节内的**二级分类**。
     ⚠️ 中文数字必须解析到「十」以上：只认 `一~十` 会让「十一/十二/十三」等章节整章物资
     被错误归入上一章（实测发生过）。
     ⚠️ 是否额外要求「名称含系统」由 `cn_l1_hint()` 自动挑选 —— 当源表把中文数字**复用**于
     章节内分区时（出现跳号/重复），纯递增会把分区误判成顶级章节；可用 `--l1-hint` 手工覆盖。
   - 序号为空但名称非空 → **二级分类**（如「控制中心中央级（主中心）」「车辆段」）。
2. **分组父级行**：序号是数字（N 或 N.M），且**下一条非空行的序号以「本行序号.」开头**
   → 该行是分组标题（自身通常没有单价），其名称进分类列，不作为明细输出。
3. **明细行**：其余所有带设备名称的行。

分类列映射：``一级分类``=顶级章节，``二级分类``=二级行，``三级分类``=深度 1 父级，
``四级分类``=深度 2 父级（如「1.7 综合测控装置」这种二级分组），再深依次类推。

⚠️ **「落位两问」每次运行都必须重新问用户**（2026-09-12 追加㉗，**不可跳过**）
-------------------------------------------------------------------------------
L1 落位直接决定「源表哪一层进模板哪一列」，选错会让**整批分类系统性错位且不报错**。故本脚本
**刻意不提供任何静默默认值**：

- ``--l1-at`` 默认 ``None``（**不是 1**）⇒ 正式生成不回答就退出码 2；
  仅 ``--dry-run`` 允许省略（分析的意义就是「先看清层级再决定」），此时报告里的模板列分布
  按 ``--l1-at 1`` **预览并显式标注**，绝不冒充最终结论；
- ``--l1-at > 1`` 时，``--pad-cates`` **必须逐级给足且每级非空**，否则退出码 2。
  ⚠️ **「留空」不是合法答案**（2026-09-12 用户纠正）：分类树同步按「**遇首个空级截断**」
  构建路径（`_sync_import_categories` / 迁移 `0049` 同款口径）⇒ 上方缺格会让**从缺口起的
  整条分类链被丢弃**，表现为明细导入「成功」但分类根本没进系统 —— 又一种静默失败。
- 报告首部会打印一个 ``====`` 包起来的**落位决策块**，把本次落位与填充值摆在最显眼处。

**背景（一次真实事故）**：早期版本带 ``default=1`` / ``default=""``，导致「重跑同一文件」或
「换一个文件」时，调用方可以**把上一次用户拍板的结论直接抄进命令行**，表现为「这次根本没问用户」，
而脚本**照常绿、照常产出** —— 属本项目明令禁止的「看起来成功、其实没做」形态。
**同文件重跑也要重新问**（源表结构可能已改，用户判断也可能已变）。
对应的守卫用例：``tests/api/test_price_list_import_cli.py``（含「拆掉门禁即转红」的变异测试）。

⚠️ **层级容量 = 项目单一真源**（2026-09-12「浮动层级」改造）
--------------------------------------------------------
分类列数与层级上限**不再硬编码在本脚本里**，而是运行时从 ``app/cate_levels.py``
读取 ``MAX_CATE_LEVEL`` / ``CATE_FIELDS`` / ``CATE_LABELS`` 派生。
项目把容量从 4 级扩到 6 级后，本脚本**零改动自动跟随**（模板列数、去重键宽度、
``--l1-at`` 取值范围、对账列序全部同步）。**勿再往本文件写 ``cate1..cateN`` 字面量**
——手写会在下次扩容时静默漏项（少一级，不报错）。

分层语义（``chain`` 为**紧致链**，即从粗到细只保留非空层）
-----------------------------------------------------------
``chain[0]`` = 顶级章节、``chain[1]`` = 二级行（区域）、``chain[2:]`` = 各深度分组标题。
空层被**跳过**（不占位），故 ``chain[2]`` 不必然等于「深度 1 父级」。
本脚本的落列与对账**统一以 chain 为准**（``apply_l1_at`` 会按 ``--l1-at`` 平移后写满 N 列）。

重复明细合并（**默认开启**）
----------------------------
导入侧 ``supply.py::_cate_key(物资, 一级分类~N级分类)`` 的去重是**静默跳过**——源表里同一物资
落在同一分类路径下出现多次时，第二条起会被判 ``duplicate`` 丢掉，数量凭空蒸发。

本脚本的处理：**同键合并数量**，并在``备注``里写明数字来源（``合并自源表 193/209/226 行``）。
- 单价一致 ⇒ 合并后金额守恒（同一物资同分类下单价本就应当一致）；
- 单价不一致会在报告里单独标红，需人工裁定；
- 数量来源可追溯，对账时按「被吸收行数」计入行覆盖等式。

⚠️ 这是**默认行为**，但**必须让用户看过合并清单并确认**（见 skill 的交付话术）；
不接受时用 ``--no-merge-duplicates`` 关闭，届时重复行会按导入侧规则静默丢弃。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import sys
import types

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

try:  # 控制台中文
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --------------------------------------------------------------------------- #
# 层级容量「单一真源」的运行时加载
# --------------------------------------------------------------------------- #
#: 合成包名：让 ``app/*.py`` 里的相对导入（``from .cate_levels import ...``）可用，
#: 又**不触发** ``app/__init__.py``（后者将来可能拖入 FastAPI/SQLAlchemy 等重依赖，
#: 而本脚本只需 openpyxl —— 刻意保持「可脱离整个 app 包运行」）。
_SSR_PKG = "ssr_standalone"


def _load_app_file(stem: str):
    """按需加载 ``app/<stem>.py``（合成包方式，见 ``_SSR_PKG`` 说明）。重复调用返回同一模块对象。"""
    if _SSR_PKG not in sys.modules:
        pkg = types.ModuleType(_SSR_PKG)
        pkg.__path__ = [os.path.join(ROOT, "app")]
        sys.modules[_SSR_PKG] = pkg
    full = f"{_SSR_PKG}.{stem}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, os.path.join(ROOT, "app", stem + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod  # 先注册再执行：相对导入需要能在 sys.modules 里找到自己
    spec.loader.exec_module(mod)
    return mod


def load_export_module():
    """独立加载 ``app/export_xlsx.py``（只依赖 openpyxl + app/cate_levels）。"""
    return _load_app_file("export_xlsx")


CATE = _load_app_file("cate_levels")  # 层级容量单一真源：app/cate_levels.py

#: 分类列在模板中的**列数**（当前 6）。改项目容量即随之变化，本脚本无需改动。
MAX_CATE_LEVEL = CATE.MAX_CATE_LEVEL
#: 分类字段名元组 ``("cate1", ..., "cateN")`` —— 判重 / 落列 / 对账的唯一遍历真源。
CATE_FIELDS = CATE.CATE_FIELDS
#: 中文层级名 ``("一级分类", ..., "N级分类")`` —— 与 Excel 表头逐字一致。
CATE_LABELS = CATE.CATE_LABELS
#: 分类列右侧的固定列（顺序即模板列序，勿改）—— 与 ``SUPPLY_ITEM_IMPORT_HEADERS`` 一致。
#  ⚠️ 2026-09-13 追加 ``src_row_no``（末列「原表格行号」）：必须与
#     ``app/export_xlsx.SUPPLY_ITEM_IMPORT_HEADERS`` **同序同长** ——
#     两处是同一份列序的双真源，脚本侧 `_selfcheck` 的「表头逐字一致」对账会当场暴露脱节。
TAIL_FIELDS = ("name", "spec", "unit", "planned_qty", "unit_price", "tax_rate", "remark",
               "src_row_no")

#: 模板总列数：分类列 + 固定列。
TOTAL_COLS = len(CATE_FIELDS) + len(TAIL_FIELDS)

#: 固定列在行内的下标（供按位置读盘的函数使用，避免写死 7 / 10 这类魔数）。
IDX_QTY = len(CATE_FIELDS) + TAIL_FIELDS.index("planned_qty")
IDX_REMARK = len(CATE_FIELDS) + TAIL_FIELDS.index("remark")

CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_num(s: str):
    """解析中文数字序号：「一」→1，「十」→10，「十一」→11，「二十三」→23；解析不了返回 None。

    ⚠️ 只认 `CN_NUM`（一~十）会**漏掉十以上的章节**：实测某源表用「一…十、十一、十二、十三」
    表达 13 个顶级章节，漏识别会让「电源及接地」整章物资被错误归入上一章。
    """
    t = (s or "").strip()
    if not t:
        return None
    if t == "十":
        return 10
    if "十" in t:
        head, _, tail = t.partition("十")
        if (head and head not in CN_DIGITS) or (tail and tail not in CN_DIGITS):
            return None
        return (CN_DIGITS.get(head, 1) if head else 1) * 10 + (CN_DIGITS.get(tail, 0) if tail else 0)
    return CN_DIGITS.get(t)


def cn_l1_hint(rows) -> str:
    """自动判定该用哪种「顶级章节」判据，返回 "none" 或 "system"。

    中文数字序号在源表里可能**只**用于顶级章节，也可能被章节内的分区分区复用。
    判据：取中文数字值序列的**最长严格递增前缀长度 P** 与**全表最大值 M**。

    - ``P == M`` ⇒ 1..M 全部按序出现，说明中文数字序列完整未被复用 ⇒ ``"none"``（纯递增判据）；
    - ``P < M``  ⇒ 序列在某处断裂（跳号或重复）⇒ ``"system"``
      （额外要求名称含「系统」，避免把章节内的分区误认成顶级章节）。

    实测两支源表恰好各占一边：
      · 「一~五 + 章节内复用『三』」→ P=3 < M=5 ⇒ system
      · 「一~十三 + 章末重新从『一』」→ P=13 == M=13 ⇒ none
    """
    vals = [v for v in (cn_num(r["seq"]) for r in rows) if v is not None]
    if not vals:
        return "none"
    prefix, broken = 0, False
    for v in vals:
        if not broken and v == prefix + 1:
            prefix += 1
        else:
            broken = True
    return "none" if prefix == max(vals) else "system"

# 产地/国别词表：源表「制造商/原产地」形如「H3C/中国」，但偶尔写成「中国/研华」或只有「中国」。
# 取品牌时优先挑**非产地**的那一段，否则同规格物资会因品牌不一致在物资库出现重复条目，
# 进而让明细导入判 ambiguous 并整批拒绝。
PLACE_WORDS = {
    "中国", "中国台湾", "中国香港", "中国澳门", "台湾", "香港", "澳门",
    "美国", "法国", "德国", "日本", "韩国", "英国", "意大利", "奥地利", "墨西哥",
    "印度尼西亚", "马来西亚", "突尼斯", "瑞典", "瑞士", "荷兰", "西班牙", "加拿大",
    "以色列", "芬兰", "丹麦", "挪威", "比利时", "印度", "泰国", "越南", "新加坡",
    "澳大利亚", "捷克", "波兰", "匈牙利", "土耳其", "巴西", "俄罗斯", "爱尔兰",
    "新西兰", "菲律宾", "南非", "葡萄牙", "希腊", "阿根廷", "智利",
}


def pick_brand(maker: str) -> str:
    """从「厂商/产地」串里挑出品牌名。"""
    parts = [p.strip() for p in re.split(r"[/／]", maker or "") if p.strip()]
    for p in parts:
        if p not in PLACE_WORDS:
            return p
    return parts[0] if parts else ""

HEADER_FILL = PatternFill("solid", fgColor="2563EB")
HEADER_FONT = Font(color="FFFFFF", bold=True)
THIN = Side(style="thin", color="D1D5DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WARN_FILL = PatternFill("solid", fgColor="FEF3C7")  # 需人工确认的行


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).replace("\n", " ").strip()


def num(v):
    t = txt(v).replace(",", "")
    if not t:
        return None
    try:
        return float(t)
    except Exception:
        return None


def seq_depth(seq: str) -> int:
    """'1'->1, '1.1'->2, '1.7.1'->3, 其它->0。"""
    if not seq or not re.fullmatch(r"\d+(\.\d+)*", seq):
        return 0
    return seq.count(".") + 1


def norm_key(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).lower()


def safe_name(s: str, limit: int = 40) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", (s or "").strip()).strip("_")
    return (s or "清单")[:limit]


# --------------------------------------------------------------------------- #
# 空值处置（「**不能静默兜底**」的机械保证 —— 2026-09-12 追加㉘，用户指令）
# --------------------------------------------------------------------------- #
# 用户原话：「型号规格空沿用兜底『定制』，品牌空沿用兜底『自制』，**但是都要逐一向用户提示**。
#            『单位』空要**逐一向用户询问填什么**，写进 .py 和 skill 里，保证换个文件也一样。」
#
# 故把「静默兜底」拆成两种**强度不同**的处置：
#   · 【提示】型号规格 / 品牌：有内置约定值（定制 / 自制），**报告必须逐行列出**并标注将填什么；
#   · 【需你定值】单位 / 单价 / 计划量：**无约定值**，缺值即拒绝生成（rc=2），报告同样逐行列出。
# 与 `--l1-at` 同款纪律：**每次运行都要重新向用户确认，脚本不复用上一次的结论。**

#: 必须「有值才能导入」的字段 -> (中文名, 取值是否必须是数字)
BLANK_FIELDS = {
    "spec": ("型号规格", False),
    "brand": ("品牌", False),
    "unit": ("单位", False),
    "price": ("单价", True),
    "qty": ("计划量", True),
}

#: 走「提示」强度（有内置约定值）的字段；其余走「需你定值」强度。
BLANK_NOTICE_ONLY = ("spec", "brand")

#: `--distinguish-price-conflict` 的**告警阈值**（组数）。
#:
#: 追加一级分类 = **新增分类树节点 = 主数据**。小表上这是「修掉几处金额不守恒」的手术，
#: 大表上却可能是**成百个叶子**的膨胀 —— 实测某大型工程综合监控表：155 组 / 340 行追加，
#: 其中 55 组只能用「组内出现序 1/2」这种**零信息量**的数字（该表连备注列都没有）。
#: ⇒ 超过阈值就**不再静默产出**：正式生成必须由调用方把组数**写进 `--accept-price-split`**，
#: 以此强制「先读报告、再确认」。`--dry-run` 只告警、不拦（分析的意义就是先看清）。
PRICE_SPLIT_WARN_AT = 20


def is_blank(it, field: str) -> bool:
    """该明细行的指定字段是否为空（数字字段以 ``None`` 为准，其余按去空白后的空串）。"""
    v = it.get(field)
    if BLANK_FIELDS[field][1]:
        return v is None
    return not str(v or "").strip()


def blank_rows(items, field: str):
    """返回该字段为空的明细行（保持源表顺序）。"""
    return [it for it in items if is_blank(it, field)]


def resolve_blank_fill(raw):
    """解析「空值处置」参数为 ``(统一值, {行号: 值})``。

    两种写法都支持：``"套"`` -> ``("套", {})``；``"230=套,233=台"`` -> ``("", {230:"套",233:"台"})``。
    **为什么要支持逐行指定**：单价 / 单位这类字段同一份表里各行的取值可能并不相同，
    只允许给一个统一值会逼用户在两行之间二选一。
    """
    if raw is None:
        return None, {}
    raw = str(raw).strip()
    if raw == "":
        return "", {}
    if "=" not in raw:
        return raw, {}
    default, per_row = "", {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
            per_row[int(k.strip())] = v.strip()
        else:
            default = part
    return default, per_row


def unresolved_blank(items, field: str, raw):
    """返回「给了处置值之后**仍然为空**」的行。

    门禁判据用这个而不是「有没有传参数」—— 传了 ``"230=套"`` 但漏掉第 233 行时，
    参数是「有」的、那行却依旧空白，只看参数存在与否会放过它。
    """
    default, per_row = resolve_blank_fill(raw)
    return [it for it in items
            if is_blank(it, field)
            and it["row"] not in per_row
            and default in (None, "")]


def fill_blank(items, field: str, raw):
    """把「空值处置」落到明细行上，返回被填充的行号列表。

    ⚠️ 只在**合并之后、写文件之前**调用：单位/计划量不参与任何分组键，但**单价会参与
    「合并组单价是否一致」的判定** —— 提前填会把「组内有空白行」洗成「单价一致」，
    掩盖本该人工裁定的冲突。
    """
    default, per_row = resolve_blank_fill(raw)
    filled = []
    for it in items:
        if not is_blank(it, field):
            continue
        v = per_row.get(it["row"], default)
        if v in (None, ""):
            continue
        it[field] = num(v) if BLANK_FIELDS[field][1] else v
        filled.append(it["row"])
    return filled


def find_header_row(ws, max_scan: int = 15):
    for r in range(1, min(max_scan, ws.max_row) + 1):
        vals = [txt(c.value) for c in ws[r]]
        if any("设备名称" in v for v in vals) and any(("规格" in v) or ("型号" in v) for v in vals):
            return r, vals
    return None, None


def find_col(header, keys, excludes=()):
    """按 keys 顺序优先精确匹配，其次子串匹配；excludes 命中即跳过。

    ⚠️ 不要用「含税」做排除词：源表头「不含税单价（元）」含该子串会被误杀。
    """
    norm = [h.replace(" ", "").replace("\n", "") for h in header]
    for k in keys:
        for i, hh in enumerate(norm):
            if hh == k and not any(e in hh for e in excludes):
                return i
    for k in keys:
        for i, hh in enumerate(norm):
            if k in hh and not any(e in hh for e in excludes):
                return i
    return -1


def resolve_cols(header):
    return {
        "seq": find_col(header, ["序号"], excludes=["型号", "规格"]),
        "name": find_col(header, ["设备名称", "物资名称", "名称"]),
        "spec": find_col(header, ["规格型号", "型号规格", "规格"]),
        "maker": find_col(header, ["制造商/原产地", "制造商", "品牌", "厂商"]),
        "unit": find_col(header, ["单位"]),
        "qty": find_col(header, ["数量"], excludes=["单价", "合价", "总价"]),
        "price": find_col(header, ["不含税单价", "单价"], excludes=["合价", "总价"]),
        "remark": find_col(header, ["备注"]),
    }


# --------------------------------------------------------------------------- #
# 解析
# --------------------------------------------------------------------------- #
def _remark_head(remark, limit: int = 12) -> str:
    """取备注的**首个分句**作为「场景关键词」（如「主备控制中心，包括：400回线MDF单元…」→「主备控制中心」）。

    取不到就返回 ``""``（备注为空、或首段超过 ``limit`` 字 —— 那多半是规格描述而非场景词，
    拿它当分类值只会污染分类树）。
    """
    s = (remark or "").strip()
    if not s:
        return ""
    head = re.split(r"[，,；;。]", s, maxsplit=1)[0].strip()
    return head if 0 < len(head) <= limit else ""


def _distinguishers(members, limit: int = 12):
    """给一个「单价不一致」的判重组挑**区分值**。

    Returns:
        ``(values, kind)`` —— ``values`` 与 ``members`` 等长且两两不同；
        ``kind`` ∈ ``"remark"`` / ``"seq"`` / ``"order"``，报告里要照实写明来源。

    优先级（**先源表已有的、再退到编号**，任何一步都不编造业务含义）：

    1. ``remark`` 备注首分句 —— 组内**互不相同**且都非空时采用（通信表组 1：主备控制中心 / 车辆段 / 车站）；
    2. ``seq`` 源表序号 —— 备注不可用时采用（通信表组 2：1.5 / 1.4；组 3-8：1.6 / 1.7 / …）；
    3. ``order`` 组内出现序 ``1/2/3…`` —— 连序号都取不到或撞车时的最后兜底，保证一定互不相同。
    """
    heads = [_remark_head(m.get("remark"), limit) for m in members]
    if all(heads) and len(set(heads)) == len(heads):
        return heads, "remark"
    seqs = [(m.get("seq") or "").strip() for m in members]
    if all(seqs) and len(set(seqs)) == len(seqs):
        return seqs, "seq"
    return [str(i + 1) for i in range(len(members))], "order"


def _write_cate_cells(it) -> None:
    """把 ``it["chain"]`` 写进 ``CATE_FIELDS``。

    ⚠️ 勿手写 ``"cate1": cate1, "cate2": cate2, ...``：手写会在提高层级上限时静默漏项。
    """
    chain = it.get("chain") or []
    for _i, _f in enumerate(CATE_FIELDS):
        it[_f] = chain[_i] if _i < len(chain) else ""


def _own_amount(rec):
    """本行自带金额（数量 × 单价）；缺任一者返回 ``None``。"""
    if rec.get("qty") is None or rec.get("price") is None:
        return None
    return rec["qty"] * rec["price"]


def _children_amount(rows, i: int) -> float:
    """第 ``i`` 行「名下子行」的金额合计。

    子行 = 紧随其后、序号以 ``本行序号 + "."`` 开头的**连续**块（含更深层）。
    """
    seq = rows[i]["seq"]
    total = 0.0
    for r in rows[i + 1:]:
        if not r["seq"].startswith(seq + "."):
            break
        amt = _own_amount(r)
        if amt:
            total += amt
    return total


def is_priced_detail(rows, i: int) -> bool:
    """「分组父级行」的**例外**判据：本行自带金额、且 ≠ 名下子行金额之和 ⇒ 它是独立明细。

    源表常见形态：``1.1 UPS`` 那行既是「UPS」分组的标题行，又确实是一条要采购的明细
    （自带数量 22 / 单价 85747.2），紧随其后的 ``1.1.1 温度补偿`` 是它的配件子项。

    判据（2026-09-12 修，此前一律按分组父级排除 ⇒ 通信表丢 5 行 / 251.68 万元）：

    - 本行金额 **==** 子行金额之和 ⇒ **冗余小计**，仍按分组父级排除（否则重复计钱）；
    - 本行金额 **≠** 子行金额之和 ⇒ **独立明细**，收进 items。
    """
    amt = _own_amount(rows[i])
    if amt is None or abs(amt) < 1e-9:
        return False
    return abs(amt - _children_amount(rows, i)) > 1e-9


def parse(ws, hr: int, cols: dict, l1_hint: str = "auto",
          distinguish_price_conflict: bool = False):
    """返回 (明细行, 统计, 异常)。

    Args:
        l1_hint: 顶级章节判据 —— ``"auto"``（默认，按 ``cn_l1_hint()`` 自动挑选）、
            ``"none"``（纯递增）、``"system"``（递增且名称含「系统」）。
        distinguish_price_conflict: 对「**单价不一致**」的判重组，逐成员在**链尾追加一级分类**
            以把它们区分开（值取备注首分句 / 源表序号 / 组内序，见 ``_distinguishers()``）。
            单价一致的组**不动** —— 那才是真重复，按默认规则合并。

    ⚠️ 返回的 ``chain`` 一律是**致密**的（无空段）——见循环后的「链收尾」注释。
    """
    rows = []
    for r in range(hr + 1, ws.max_row + 1):
        get = lambda k: (
            ws.cell(r, cols[k] + 1).value if cols.get(k, -1) >= 0 else None
        )
        rec = {
            "row": r,
            "seq": txt(get("seq")),
            "name": txt(get("name")),
            "spec": txt(get("spec")),
            "maker": txt(get("maker")),
            "unit": txt(get("unit")),
            "qty_raw": get("qty"),
            "price_raw": get("price"),
            "remark": txt(get("remark")),
        }
        rec["qty"] = num(rec["qty_raw"])
        rec["price"] = num(rec["price_raw"])
        if not rec["name"] and not rec["seq"]:
            continue  # 整行空
        rows.append(rec)

    # 顶级章节判据：中文数字序号连续递增；是否额外要求「名称含系统」由 cn_l1_hint() 自动挑选
    # （理由见该函数 docstring：中文数字若被章节内的分区复用，纯递增会把分区误判成顶级章节）。
    _hint = l1_hint if l1_hint in ("none", "system") else cn_l1_hint(rows)
    use_system_hint = (_hint == "system")

    # ⚠️ 下面这组 ``sec_*`` 是**源表侧的层级游标**（顶级章节 / 二级区域），
    #    与模板分类列无关 —— 模板列一律走 CATE_FIELDS 派生，勿把两者混为一谈
    #    （原名 cate1/cate2 易被误读成模板列，2026-09-12 扩容时改名）。
    top, sec_top, sec_reg = 0, "", ""
    parents: dict[int, tuple[str, str]] = {}  # depth -> (序号, 名称)
    #: (前缀链, 分组名) -> [(序号, 源表行号), ...]；用于识别「同一前缀链下同名」的分组父级行。
    group_use: dict[tuple, list] = {}
    items, problems = [], []
    cat_rows, group_rows = [], []  # 分类行 / 分组父级行的源表行号（供「每行都有去向」对账）
    subtotal_rows = []             # 章末汇总行的源表行号（小计 / 不含税合计）

    for i, rec in enumerate(rows):
        seq, name = rec["seq"], rec["name"]

        # --- 0) 章末汇总行：名称列为空，但第 1 列写着「小计」「不含税合计」（偶见错位的「定制」）---
        # ⚠️ 不加这一步，这些行的第 1 列会被当成序号 → 误判为明细行，以空名称/空数量/空单价进入
        # 模板（导入必失败）；更糟的是空名称+空规格使多行撞成同一条「空明细」被合并。
        if not name:
            subtotal_rows.append(rec["row"])
            continue

        # --- 1) 分类行 ---
        _n = cn_num(seq)
        if _n is not None:
            n = _n
            is_top = n == top + 1 and (not use_system_hint or "系统" in name)
            if is_top:
                top, sec_top, sec_reg = n, name, ""
            else:
                sec_reg = name
            cat_rows.append(rec["row"])
            parents.clear()
            continue
        if not seq:
            sec_reg = name
            cat_rows.append(rec["row"])
            parents.clear()
            continue

        # --- 2) 分组父级行（下一条非空行序号 = 本行序号 + "."） ---
        #    ⚠️ 例外（2026-09-12 修）：本行若**自带金额且 ≠ 名下子行金额之和**，它是
        #    **独立明细**而不是纯标题行 —— 源表常见「主设备 + 数量 + 单价」写在父级行、
        #    下面再挂 .1/.2 配件子项的形态（通信表 5 行 / 251.68 万元曾被整行丢掉）。
        #    此时**仍登记为分组**（供名下子行继承这一级分类），但**不计入 group_rows**
        #    （行覆盖等式里它已归入「明细」，重复计数会让等式失衡）。
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        if nxt and nxt["seq"].startswith(seq + "."):
            _priced = is_priced_detail(rows, i)
            depth = seq_depth(seq)
            parents = {d: v for d, v in parents.items() if d < depth}
            parents[depth] = (seq, name)
            if not _priced:
                group_rows.append(rec["row"])
                continue
            # 自带金额的独立明细：继续往下走「明细行」分支。
            # ⚠️ 本行是**分组父级行同时又是明细行**，属于「一行两种身份」，下方明细分支
            #    遍历 parents 时因 `seq` 不匹配自身前缀（"1.1" vs "1.1."）而不会把自己算进链。

        # --- 3) 明细行 ---
        # 父级必须与序号真匹配（"1.1" 才继承父级 "1"），否则一个自身即明细的整数行
        # （如「29 配电及接地装置」）会错误继承上一组的分类。
        #
        # 链部件带**来源标记**，而不是直接拼成字符串：
        #   ("sec", 章节或区域名, None, None) —— 顶级章节 / 二级区域（可能为空串）
        #   ("grp", 分组名, 序号, 前缀链)      —— 分组父级行（前缀链 = 它上面各级的实际取值）
        # 分开记账是为了循环后能①删空段②把「同一前缀链下同名」的分组按序号区分。
        parts: list[tuple] = [("sec", sec_top, None, None),
                              ("sec", sec_reg, None, None)]
        _pfx_live = [sec_top] if sec_top else []
        if sec_reg:
            _pfx_live.append(sec_reg)
        for _d in sorted(parents):
            _p = parents.get(_d)
            if not (_p and seq.startswith(_p[0] + ".")):
                continue
            _pfx = tuple(_pfx_live)
            parts.append(("grp", _p[1], _p[0], _pfx))
            group_use.setdefault((_pfx, _p[1]), []).append((_p[0], rec["row"]))
            _pfx_live.append(_p[1])

        items.append({
            "row": rec["row"],
            "seq": rec["seq"],          # 源表序号：供「单价冲突组」做区分值（可追溯，非编造）
            "_parts": parts,
            "name": name,
            "spec": rec["spec"],
            "brand": pick_brand(rec["maker"]),
            "maker": rec["maker"],
            "unit": rec["unit"],
            "qty": rec["qty"],
            "price": rec["price"],
            "remark": rec["remark"],
        })
        if not rec["spec"]:
            problems.append((rec["row"], name, "源表型号规格为空（未兜底时导入按名称+规格匹配，空规格多半匹配不到）"))
        if rec["qty"] is None:
            problems.append((rec["row"], name, "源表计划量为空或非数字"))
        if rec["price"] is None:
            problems.append((rec["row"], name, f"源表单价为空或非数字（原值 {txt(rec['price_raw'])!r}）"))

    # ------------------------------------------------------------------ #
    # 链收尾：① 致密化（删空段） ② 「单价冲突」的判重组追加一级分类以区分
    # ------------------------------------------------------------------ #
    # ① **致密化**：源表里「顶级章节直接进分组」的章节（第 2 位「二级区域」不存在），
    #    旧实现的 chain 是 ``[章节, "", 分组, 子分组]`` —— 中间留了个空格。
    #    而导入侧建分类路径是「**遇首个空级截断**」（``supply.py::_sync_import_categories``
    #    与迁移 0049 同款口径）⇒ 从缺口起的分类**整条丢不掉也不报错**：
    #    明细导入显示成功、分类树里却只剩第 1 级。故此处必须让 chain 致密。
    #    实测：通信表 1178 行里 517 行（43.9%）第 2 位为空；综合监控表 0 行（本步对其为恒等变换）。
    #
    # ② **「单价冲突」的判重组追加一级分类**（2026-09-12 用户指令，替代早先的「同名分组
    #    前缀序号」方案）：判重键 = 物资 + 各级分类，所以**能区分两条明细的通道只有两个** ——
    #    「物资（名称+规格）」与「各级分类值」。用户选定走**分类**这一条：在链尾**多加一级**，
    #    值取「备注首分句 → 源表序号 → 组内序」（见 ``_distinguishers()``）。
    #    判据刻意只覆盖**单价不一致**的组：单价一致 = 同一条明细被重复列出 ⇒ 合并才是对的
    #    （通信表 12 组里 4 组正是这种，其中 3 组还是 3 行撞成 1 条）。
    _collide = {k for k, v in group_use.items() if len({s for s, _r in v}) > 1}
    holes: list[tuple] = []          # [(行号, 名称, 原始链)] —— 存在「中间空洞」的行
    for it in items:
        raw = it.pop("_parts")
        _rv = [p[1] for p in raw]
        _idx = [i for i, v in enumerate(_rv) if v]
        if _idx and any(not v for v in _rv[_idx[0]:_idx[-1] + 1]):
            holes.append((it["row"], it["name"], _rv))
        it["chain"] = [p[1] for p in raw if p[1]]
        _write_cate_cells(it)

    # ---- ② 「单价冲突」的判重组：链尾追加一级分类 ----
    _split, _overflow = [], []       # 已追加的组（逐组记账） / 链已满无法追加的组
    if distinguish_price_conflict:
        _gi = 0
        for _k, _members in find_duplicate_groups(items).items():
            _prices = sorted({m["price"] for m in _members if m["price"] is not None})
            if len(_prices) < 2:
                continue                                    # 单价一致 ⇒ 真重复，交给默认合并
            _full = [m for m in _members if len(m["chain"]) >= MAX_CATE_LEVEL]
            if _full:
                _overflow.append({"rows": [m["row"] for m in _members],
                                  "name": _members[0]["name"]})
                continue                                    # 无位可加 ⇒ 不硬塞，交回人工
            _gi += 1                                        # 只给「真被处理」的组编号，避免报告里出现跳号
            _vals, _kind = _distinguishers(_members)
            for _m, _v in zip(_members, _vals):
                _m["chain"] = list(_m["chain"]) + [_v]
                _write_cate_cells(_m)
            _split.append({
                "group": _gi, "kind": _kind,
                "name": _members[0]["name"], "spec": _members[0]["spec"],
                "prices": _prices,
                "members": [{"row": m["row"], "value": v, "seq": m.get("seq"),
                             "price": m["price"], "cates": list(m["chain"])}
                            for m, v in zip(_members, _vals)],
            })

    _collisions = [
        {"name": nm, "prefix": list(pfx),
         "seqs": sorted({s for s, _r in v}), "rows": [r for _s, r in v]}
        for (pfx, nm), v in group_use.items() if (pfx, nm) in _collide
    ]

    stats = {
        "total_nonempty": len(rows),
        "items": len(items),
        "cat_rows": cat_rows,
        "group_rows": group_rows,
        "subtotal_rows": subtotal_rows,
        "l1_hint": _hint,
        "cate_first": sorted({it[CATE_FIELDS[0]] for it in items if it[CATE_FIELDS[0]]}),
        "levels": describe_levels(items),
        # ---- 链收尾的两项记账（供报告打印 + 守卫用例断言）----
        #: 存在「中间空洞」的行（原始链），已致密化
        "chain_holes": [(r, n) for r, n, _c in holes],
        "chain_hole_sample": holes[0] if holes else None,
        #: 「同一前缀链下同名」的分组父级行（**只提示**，区分动作由下面的②做）
        "group_collisions": _collisions,
        #: ② 的记账：已追加的区分级 / 链已满而没能追回的组
        "price_split": _split,
        "price_split_enabled": bool(distinguish_price_conflict),
        "price_split_overflow": _overflow,
    }
    return items, stats, problems


#: 源表层级链的**位置**标签。
#: ⚠️ 链已致密化（删空段，见 ``parse()`` 的「链收尾」）⇒ 同一位置在不同章节可能对应不同语义：
#: 有的章节有「二级区域」、有的没有而直接进「设备分组」。故标签只描述**位置**，
#: 具体含义一律以样本取值为准（勿据标签反推源表结构）。
LEVEL_LABELS = {1: "顶级章节", 2: "二级（区域/分组）", 3: "三级（分组/子分组）", 4: "四级"}

#: 源表层级链的展示深度上限。**必须留出「容量之外的溢出层」**，
#: 否则「源表有 N+1 层、模板只装得下 N 层」这类截断会被静默吞掉。
MAX_CHAIN_DISPLAY = MAX_CATE_LEVEL + 2


def describe_levels(items, sample: int = 6):
    """统计源表层级结构：每层有多少个不同取值、样本是什么。

    「一级分类从源表哪一层开始填」这一步必须让用户**看着真实层级样本**来选，
    所以分析报告要先把 L1/L2/L3… 的名称样本打出来。

    每层带 ``overflow`` 标记：``True`` 表示该层深度已**超出模板容量**
    （``MAX_CATE_LEVEL``，在 ``--l1-at`` 平移后判断更准，见 ``quantify_truncation``）。
    """
    out = []
    for i in range(MAX_CHAIN_DISPLAY):
        vals = sorted({it["chain"][i] for it in items if len(it["chain"]) > i and it["chain"][i]})
        if vals:
            out.append({
                "level": i + 1,
                "label": LEVEL_LABELS.get(i + 1, f"L{i + 1}"),
                "count": len(vals),
                "sample": vals[:sample],
                "has_more": len(vals) > sample,
                "overflow": i + 1 > MAX_CATE_LEVEL,
            })
    return out


def quantify_truncation(items, l1_at: int):
    """量化「源表层级被模板容量截断」的规模 —— 截断**必须给出数字**，不能只说「有截断」。

    某个 chain 值会落到的模板列号 = ``chain 下标 + l1_at``；> ``MAX_CATE_LEVEL`` 即被丢弃。

    Returns:
        dict(limit=int, affected=int, lost_levels=[{chain_level, target_col, values, rows}])
        ``affected`` = 至少有 1 个非空 chain 值会被截断的明细行数。
    """
    lost: dict = {}
    affected = 0
    for it in items:
        chain = list(it.get("chain") or [])
        hit = []
        for pos, val in enumerate(chain):
            if not val:
                continue
            target = pos + l1_at  # 1-based 模板列号
            if target > MAX_CATE_LEVEL:
                hit.append((pos + 1, target, val))
        if hit:
            affected += 1
            for pos, target, val in hit:
                d = lost.setdefault(pos, {"chain_level": pos, "target_col": target,
                                          "values": set(), "rows": []})
                d["values"].add(val)
                d["rows"].append(it["row"])
    return {
        "limit": MAX_CATE_LEVEL,
        "affected": affected,
        "lost_levels": [
            {"chain_level": d["chain_level"], "target_col": d["target_col"],
             "values": sorted(d["values"]), "rows": d["rows"]}
            for _, d in sorted(lost.items())
        ],
    }


def apply_l1_at(items, l1_at: int, pad_cates=None):
    """把「源表 L1（顶级章节）」对齐到模板的第 l1_at 级分类。

    l1_at=1（默认）→ 一级分类 = 综合监控系统 / 火灾自动报警系统…；
    l1_at=2 → L1 落到「二级分类」，「一级分类」则填 pad_cates 的第 1 个值（未给即留空）；
    l1_at=3/4/5/6 依此类推 —— **L1 上方的每一级都必须交代填什么**，这是本步的硬要求。
    右侧超出模板容量的层级会被截断，截断规模由 ``quantify_truncation()`` 量化后打印
    （**不允许静默丢弃**）。

    列数 = ``MAX_CATE_LEVEL``（单一真源）：项目换容量时本函数**无需修改**。

    Args:
        l1_at: 源表顶级章节落到模板第几级分类（1~MAX_CATE_LEVEL）。
        pad_cates: L1 **上方**各级的填充值，按由粗到细排列（如 ["工程物资", "设备"]）。
            长度不足时剩余列留空；多余的忽略。
    """
    n = MAX_CATE_LEVEL
    pad = max(1, min(int(l1_at), n)) - 1
    pads = [str(v) for v in (pad_cates or [])][:pad]
    pads += [""] * (pad - len(pads))  # 不足补空串
    for it in items:
        # 先补足 n 个空串再截断：链本身可能只有 2 层（顶级 + 区域），直接切片会短于 n
        cells = (pads + list(it.get("chain") or []) + [""] * n)[:n]
        for _i, _f in enumerate(CATE_FIELDS):
            it[_f] = cells[_i]
    return items


def cate_cells(it) -> tuple:
    """按 ``CATE_FIELDS`` 顺序取出一行明细的分类列值（判重 / 落列 / 对账统一走这里）。"""
    return tuple(it.get(f) or "" for f in CATE_FIELDS)


def dup_key(it) -> tuple:
    """导入侧去重键的对齐实现：``supply.py::_cate_key(物资, 各级分类)``。

    键宽 = ``2 + MAX_CATE_LEVEL``（物资以「名称 + 规格」代表）。两侧宽度必须一致，
    否则判重失效、重复行会被静默丢弃。**勿手写 ``cate1..cateN``**。
    """
    return (norm_key(it["name"]), norm_key(it["spec"])) + cate_cells(it)


def find_duplicate_groups(items):
    """只做检测不改动：返回 {dup_key: [item, ...]}（仅含成员数 > 1 的组），保持首次出现顺序。"""
    buckets: dict = {}
    for it in items:
        buckets.setdefault(dup_key(it), []).append(it)
    return {k: v for k, v in buckets.items() if len(v) > 1}


def merge_duplicate_items(items):
    """**默认规则**：同去重键的明细合并数量，并在备注标注来源行号。

    与「硬凑成多条」相比，合并的理由：同物资同分类路径的单价必然一致，
    合并后数量/金额守恒，且不会为了区分而伪造分类值污染分类主数据。

    Returns:
        (merged_items, info) —— info 供报告打印与对账记账：
            groups         每个合并组的明细（保留行、来源行号、各自数量、合计数量）
            absorbed       被吸收的行数（行覆盖等式要把它算进去）
            qty_missing    组内有行数量为空（合计按非空项相加，需人工复核）
            price_conflicts 组内单价不一致（金额不再守恒，必须人工裁定）
    """
    buckets: dict = {}
    order: list = []
    for it in items:
        k = dup_key(it)
        if k not in buckets:
            buckets[k] = []
            order.append(k)
        buckets[k].append(it)

    merged, info = [], {"groups": [], "absorbed": 0, "qty_missing": [], "price_conflicts": []}
    for k in order:
        members = buckets[k]
        if len(members) == 1:
            merged.append(members[0])
            continue

        head = dict(members[0])  # 副本：不就地改解析结果，保留原始数量以便对账
        src_rows = [m["row"] for m in members]
        qtys = [m["qty"] for m in members]
        prices = [m["price"] for m in members]
        head["qty"] = sum(q for q in qtys if q is not None) if any(q is not None for q in qtys) else None

        note = "合并自源表 %s 行" % "/".join(str(r) for r in src_rows)
        head["remark"] = f"{head['remark']}；{note}" if head.get("remark") else note

        if any(q is None for q in qtys):
            info["qty_missing"].append((src_rows, head["name"]))
        distinct = sorted({p for p in prices if p is not None})
        if len(distinct) > 1:
            info["price_conflicts"].append((src_rows, head["name"], distinct))

        info["groups"].append({
            "keep_row": src_rows[0], "src_rows": src_rows, "absorbed": len(members) - 1,
            "name": head["name"], "spec": head["spec"],
            "qty_each": qtys, "qty": head["qty"], "unit": head["unit"],
            "cates": list(cate_cells(head)),
        })
        info["absorbed"] += len(members) - 1
        merged.append(head)
    return merged, info


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
def write_supply_items(items, path, tax_rate, default_spec="", default_unit=""):
    """写「供货明细导入模板」。

    注意：型号规格/单位的兜底值必须与 write_materials **完全一致**，
    否则物资库建的是「定制」，明细里却仍是空串 ⇒ 匹配不上 ⇒ 整批 unmatched。

    分类列按 ``CATE_FIELDS`` **遍历**写入（列数与表头由 ``app/export_xlsx`` 从
    ``app/cate_levels.py`` 派生）—— 本函数不感知容量是 4 还是 6，扩容时无需改动。
    """
    exp = load_export_module()
    rows = [{
        **{f: it.get(f) for f in CATE_FIELDS},
        "name": it["name"],
        "spec": it["spec"] or default_spec,
        "unit": it["unit"] or default_unit,
        "planned_qty": it["qty"] if it["qty"] is not None else "",
        "unit_price": it["price"] if it["price"] is not None else "",
        "tax_rate": tax_rate,
        "remark": it["remark"],
        # 原表格行号（2026-09-13）：该明细在**源表**中的物理行号（1-based）。
        # 直接取解析阶段记录的 ``it["row"]``——它贯穿「解析 → 重复合并 → 写字」全程，
        # 合并组保留首个成员的行号（其余来源行号已写进该行备注「合并自源表 a/b/c 行」）。
        # 无值时写空串（不写 0）：0 会被误读成「源表第 0 行」，且导入侧 _to_int_or_none
        # 只收 ≥1 的整数，空串与非法值都会归零成 None。
        "src_row_no": it.get("row") if it.get("row") is not None else "",
    } for it in items]
    data = exp.build_supply_items_template_xlsx(rows, include_cate=True)
    with open(path, "wb") as f:
        f.write(data)
    return len(rows)


def write_materials(items, path, default_spec="", default_brand="", default_unit=""):
    """物资库导入模板：名称/型号规格/品牌/单位/类别。

    三点硬约束（对应 app/routers/parties.py::import_materials）：
      - 名称 / 型号规格 / 品牌 / 单位 / 类别 **任一为空即该行失败**；
      - 去重键 = (名称, 型号规格, 品牌) 三元组；
      - 明细导入是按「名称 + 型号规格」到物资库找唯一匹配，**同名同规格存在两条即 ambiguous、
        整批明细都导不进去**。故这里额外做「同(名称+规格)品牌归并」：只保留首次出现的品牌。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "物资导入模板"
    headers = ["名称", "型号规格", "品牌", "单位", "类别"]
    ws.append(headers)
    for c in ws[1]:
        c.fill, c.font = HEADER_FILL, HEADER_FONT
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BORDER

    # 同 (名称+规格) 品牌归并，避免制造 ambiguous
    brand_by_spec: dict = {}
    conflicts: dict = {}
    for it in items:
        b = it["brand"] or default_brand
        k = (norm_key(it["name"]), norm_key(it["spec"]))
        if k not in brand_by_spec:
            brand_by_spec[k] = b
        elif b and b != brand_by_spec[k]:
            conflicts.setdefault(k, {brand_by_spec[k]}).add(b)

    seen, out, no_brand, no_unit, no_spec = set(), [], [], [], []
    for it in items:
        k = (norm_key(it["name"]), norm_key(it["spec"]))
        spec = it["spec"] or default_spec
        brand = brand_by_spec.get(k, "") or default_brand
        unit = it["unit"] or default_unit
        if not brand:
            no_brand.append(it["row"])
        if not unit:
            no_unit.append(it["row"])
        if not spec:
            no_spec.append(it["row"])
        dk = (norm_key(it["name"]), norm_key(spec), norm_key(brand))
        if dk in seen:
            continue
        seen.add(dk)
        # 类别：取**第一个非空**分类（原实现写死 `cate1 or cate2`，此处按 CATE_FIELDS 泛化）
        out.append([it["name"], spec, brand, unit,
                    next((v for v in cate_cells(it) if v), "")])

    for r in out:
        ws.append(r)
        for c in ws[ws.max_row]:
            c.border = BORDER
            c.alignment = Alignment(horizontal="left", vertical="center")
    for col, w in zip("ABCDE", (34, 46, 16, 8, 22)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    if path:  # path=None -> 只做诊断，不落盘（dry-run）
        wb.save(path)
    return {
        "rows": len(out),
        "no_brand": no_brand,
        "no_unit": no_unit,
        "no_spec": no_spec,
        "brand_conflicts": conflicts,
    }


# --------------------------------------------------------------------------- #
# 对账：证明「源表每一行都进了模板」，而不是只看格式对不对
# --------------------------------------------------------------------------- #
def verify_roundtrip(items, stats, path, tax_rate, default_spec="", default_unit="", merged_away=0):
    """把生成的模板读回来，与解析结果对账。两层判据缺一不可：

    A. **行覆盖**：源表非空行 == 明细 + 分类行 + 分组父级行 + 章末汇总行 + 被合并吸收行
       ⇒ 证明没有任何源表行被静默吞掉（既没进明细，也没被当成分类/分组/汇总行，
         也没有在合并里凭空消失——被合并的行必须**记账**在 merged_away 里）。
    B. **表头/列数**：产物第 1 行必须与 ``app/export_xlsx.SUPPLY_ITEM_IMPORT_HEADERS``
       逐字一致（含 ``MAX_CATE_LEVEL`` 个分类列）⇒ 证明列数与层级容量同步、没有少写一级。
    C. **字段一致**：模板第 i 行与 items[i] 逐列相等（N 级分类/名称/规格/单位/数量/单价/税率/备注）
       ⇒ 证明没有写错列、没有写丢值。

    Args:
        merged_away: 因重复合并而被吸收（不再单独占行）的源表行数。

    Returns:
        dict(coverage=(已归类行数, 源表非空行数), row_mismatch=[...], header=[...], ok=bool)
    """
    exp_mod = load_export_module()
    exp_headers = ["" if h is None else str(h) for h in exp_mod.SUPPLY_ITEM_IMPORT_HEADERS]
    ncol = len(exp_headers)  # 与 TOTAL_COLS 同源；以导出模块的表头为最终裁判

    ws = load_workbook(path, data_only=True).active
    rows = [list(r) for r in ws.iter_rows(min_row=2, values_only=True)]

    want = (stats["items"] + len(stats["cat_rows"]) + len(stats["group_rows"])
            + len(stats.get("subtotal_rows", [])) + merged_away)
    res = {"coverage": (want, stats["total_nonempty"]), "row_mismatch": [], "header": [],
           "cols": ncol, "ok": True}

    got_headers = ["" if c.value is None else str(c.value).strip() for c in ws[1]]
    if ws.max_column != ncol or got_headers[:ncol] != exp_headers:
        res["ok"] = False
        res["header"].append((exp_headers, got_headers, ws.max_column))

    def norm(v):
        if v is None:
            return ""
        return v.strip() if isinstance(v, str) else v

    def eq(a, b):
        a, b = norm(a), norm(b)
        if isinstance(a, (int, float)) or isinstance(b, (int, float)):
            try:
                return abs(float(a or 0) - float(b or 0)) < 1e-9
            except Exception:
                return False
        return a == b

    if len(rows) != len(items):
        res["ok"] = False
        res["row_mismatch"].append(("行数", f"模板 {len(rows)} 行 != 解析 {len(items)} 行"))

    for it, r in zip(items, rows):
        exp = list(cate_cells(it)) + [
            it["name"], it["spec"] or default_spec, it["unit"] or default_unit,
            it["qty"], it["price"], tax_rate, it["remark"],
            # 「原表格行号」是末列，必须一并参与逐列比对 —— 否则该列写错（如写成 0、
            # 写成模板行号）不会被这张对账表发现，正是本函数要防的「写错列」。
            it.get("row") if it.get("row") is not None else ""]
        # 本行列数 ≠ 表头列数 ⇒ 分类列与表头**脱节**（例如容量常量各处不一致）。
        # 显式判掉而不是靠切片截断：截断会让「少写一级」看起来完全正常。
        if len(exp) != ncol:
            res["ok"] = False
            res["row_mismatch"].append(
                (it["row"], [("列数", f"本行按 CATE_FIELDS 展开 {len(exp)} 列 != 表头 {ncol} 列"
                                       f"（分类列与表头不同源）")]))
            continue
        got = list(r[:ncol])
        diff = [j for j in range(ncol) if not eq(exp[j], got[j])]
        if diff:
            res["ok"] = False
            res["row_mismatch"].append((it["row"], [(j, exp[j], got[j]) for j in diff]))

    if res["coverage"][0] != res["coverage"][1]:
        res["ok"] = False
    return res


def verify_merge_conservation(src_ws, cols, merge_info, path):
    """**独立判据**：合并后的数量必须等于「源表原始单元格」数量之和，且备注须含全部来源行号。

    为什么不能只靠 verify_roundtrip：那个函数拿的是**合并后**的 items 与模板比，
    属于自证 —— 合并逻辑本身算错（例如只取首行数量）它也照样判绿。
    这里把两端换成**互不依赖**的证据：
        一端 = 源表原始单元格（未被本脚本加工过的输入）
        另一端 = 最终产物 .xlsx 文件（python 重新读盘）
    合并算错、备注漏行号，都会当场暴露。

    Returns:
        dict(checked=参与校验的组数, bad=[(源表行号列表, 原因), ...])
    """
    if not merge_info["groups"]:
        return {"checked": 0, "bad": []}

    ws = load_workbook(path, data_only=True).active
    # 备注 -> (数量, 行序号)；直接用备注作为定位键（它本身就是本次写入的证据）
    # ⚠️ 列下标由 CATE_FIELDS **派生**（IDX_QTY / IDX_REMARK）—— 原实现写死 10/7，
    #    那是 4 级分类时代的备注/数量列；扩到 6 级后写死值会读到完全无关的列**且不报错**。
    by_remark = {}
    for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=1):
        if len(r) <= IDX_REMARK:
            continue
        by_remark[str(r[IDX_REMARK] or "").strip()] = (r[IDX_QTY], i)

    qcol = cols.get("qty", -1) + 1
    bad = []
    for g in merge_info["groups"]:
        src_sum = sum(v for v in (num(src_ws.cell(r, qcol).value) for r in g["src_rows"]) if v is not None)
        note = "合并自源表 %s 行" % "/".join(str(r) for r in g["src_rows"])
        hit = next(((k, v) for k, v in by_remark.items() if note in k), None)
        if hit is None:
            bad.append((g["src_rows"], f"模板中找不到备注含「{note}」的行（备注漏写或行未落盘）"))
            continue
        got_qty = hit[1][0]
        if abs(float(got_qty or 0) - src_sum) > 1e-9:
            bad.append((g["src_rows"], f"模板数量 {got_qty} ≠ 源表各行原始数量合计 {src_sum}"))
    return {"checked": len(merge_info["groups"]), "bad": bad}


# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description="工程清单价格表 → 供货明细导入模板")
    ap.add_argument("src")
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "deliverables"))
    ap.add_argument("--sheet", default=None)
    ap.add_argument("--header-row", type=int, default=0)
    ap.add_argument("--tax-rate", type=float, default=13.0)
    ap.add_argument("--default-spec", default="定制",
                    help="【提示级·有约定值】源表型号规格为空时的兜底值（默认「定制」）。"
                         "报告会**逐行列出**受影响的源表行号，必须由用户过目确认。")
    ap.add_argument("--default-brand", default="自制",
                    help="【提示级·有约定值】源表品牌为空时的兜底值（默认「自制」）。同上，逐行列出。")
    ap.add_argument("--default-unit", default=None,
                    help="【需你定值·刻意无默认】源表单位为空时的填充值。**存在单位空行时必填**，"
                         "缺失即拒绝生成（rc=2）—— 单位各表不同，脚本不替用户默认。"
                         '需要逐行不同时写 "230=套,233=台"。')
    ap.add_argument("--blank-price", default=None,
                    help="【需你定值·刻意无默认】源表单价为空时的填充值。**存在单价空行时必填**，"
                         '缺失即拒绝生成（rc=2）。可给统一值，或逐行 "230=0,233=5200"。')
    ap.add_argument("--blank-qty", default=None,
                    help="【需你定值·刻意无默认】源表计划量为空时的填充值。存在空数量行时必填。"
                         "（对称补充：数量与单价同属「空值救不回来就必须问用户」的字段。）")
    ap.add_argument("--l1-at", type=int, default=None,
                    choices=tuple(range(1, MAX_CATE_LEVEL + 1)),
                    help=f"【正式生成必填·每次运行都要向用户重新确认】源表顶级章节(L1) 填入模板"
                         f"第几级分类（1~{MAX_CATE_LEVEL}）。**刻意不给真默认值** —— 有默认值就能"
                         f"把上一次的结论抄进来冒充「这次问过了」。`--dry-run` 时可不给（仅出分析报告）。")
    ap.add_argument("--pad-cates", default=None,
                    help="L1 上方各级分类的填充值，逗号分隔、由粗到细（如 \"工程物资,设备\"）。"
                         "**--l1-at > 1 时必填，且每一级都必须非空** —— 留空会让分类树在缺口处"
                         "截断、分类整条进不去系统（分类树按「遇首个空级截断」建路径）。")
    ap.add_argument("--l1-hint", choices=("auto", "none", "system"), default="auto",
                    help="顶级章节判据：auto=按源表结构自动挑选（默认）；none=纯中文数字递增；"
                         "system=递增且名称含「系统」（用于中文数字被章节内分区复用的表）")
    ap.add_argument("--distinguish-price-conflict", dest="distinguish_price_conflict",
                    action="store_true",
                    help="对「**单价不一致**」的判重组，逐成员在**链尾追加一级分类**以区分开"
                         "（值取备注首分句 → 源表序号 → 组内序）。默认**关闭** —— "
                         "它会给分类树新增节点（分类值 = 主数据）；单价一致的组不受影响（那是真重复，仍走合并）。")
    ap.add_argument("--accept-price-split", dest="accept_price_split", type=int, default=None,
                    metavar="N",
                    help=f"当 `--distinguish-price-conflict` 要追加的组数 **> {PRICE_SPLIT_WARN_AT}** 时，"
                         "正式生成必须用本参数**把报告里的组数原样报出来**（防「复制粘贴旧命令」"
                         "静默膨胀主数据）。给的 N < 实际组数 ⇒ 拒绝生成并回显实际值。")
    ap.add_argument("--no-merge-duplicates", dest="merge_duplicates", action="store_false",
                    help="关闭「重复明细合并数量」（默认开启：同分类路径下同物资多次出现时合并数量，"
                         "并在备注标注来源行号）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    # ------------------------------------------------------------------ #
    # 「落位两问」硬门禁：正式生成前必须有**本次**的答案
    # ------------------------------------------------------------------ #
    # ⚠️ 历史事故：`--l1-at` 曾有 default=1、`--pad-cates` 曾有 default=""，
    #    于是「重跑同一文件」或「换一个文件」时，可以把上一次用户拍板的结论
    #    直接抄进命令行 —— 表现为「这次根本没问用户」，而脚本照常绿、照常产出。
    #    故此处把这个「行为约定」升级成**机械门禁**。
    #
    # ⚠️ 门禁位置刻意区分两种模式：
    #    · `--dry-run`（分析）**允许**不指定落位 —— 分析的意义就是"先看清层级再决定"，
    #      此时报告里的模板列分布按 --l1-at 1 **预览**并显式标注，绝不冒充最终结论；
    #    · 正式生成（会写文件）**必须**已有落位结论，缺一即拒绝 —— 产物一旦落盘就会被导入，
    #      用错落位 = 整批分类系统性错位且不报错。
    l1_given = args.l1_at is not None
    if not l1_given:
        if not args.dry_run:
            print('[x] 未指定「源表顶级章节(L1) 填入模板第几级分类」（--l1-at）。')
            print("    正式生成必须显式给出本次的落位 —— 这是**每次运行都要向用户重新确认**的问题，")
            print('    脚本不复用上一次的结论。先跑 `--dry-run` 拿到层级样本，问完用户再正式生成。')
            return 2
        print("⚠ 未指定 --l1-at：本次仅输出**分析报告**；下方「模板N级分类」按 --l1-at 1 "
              "**预览**，不是最终落位。")
        print("  正式生成前必须先向用户确认「落位两问」（L1 落第几级 + 上方各级填什么）。")
        args.l1_at = 1  # 仅为把报告展开出来；l1_given 已单独记录，不会冒充「已确认」
        args.pad_cates = "" if args.pad_cates is None else args.pad_cates

    pad_cates = [s.strip() for s in (args.pad_cates or "").split(",") if s.strip()]

    # ⚠️ 「L1 上方各级」**不许留空** —— 这不是洁癖，是导入契约：
    #    分类树同步（`supply.py::_sync_import_categories` / 迁移 0049 同款口径）按
    #    「**遇首个空级截断**」构建路径 ⇒ 上方一旦出现空格（如 --l1-at 3 却不填一级分类），
    #    从缺口起的整条分类链都会被丢弃：明细导入「成功」，但分类**根本没进系统**（静默失败）。
    #    故此处对空值/缺项一律拒绝；空串在下面的列表推导里已被过滤，天然落进「值不够」分支。
    if args.l1_at > 1:
        _need = args.l1_at - 1
        if args.pad_cates is None:
            print(f"[x] 未交代「L1 上方各级填什么」（--pad-cates）：--l1-at {args.l1_at} 时 L1 上方有 {_need} 级"
                  f"（{'、'.join(CATE_LABELS[:_need])}），必须**逐级**回答本次的取值。")
            print("    ⚠️ 这几级**不能留空**：分类树按「遇首个空级截断」构建路径，上方一旦缺格，")
            print("       从缺口起的分类链会被整条丢弃 ⇒ 明细导入看似成功、分类实际没进系统。")
            print("    ⚠️ 这是**每次运行都要重新向用户确认**的问题，脚本不复用上一次的结论。")
            return 2
        if len(pad_cates) < _need:
            _miss = "、".join(CATE_LABELS[len(pad_cates):_need])
            print(f"[x] 「L1 上方各级」只给了 {len(pad_cates)} 个非空值，但 --l1-at {args.l1_at} "
                  f"需要 {_need} 个（缺：{_miss}）。")
            print(f'    请逐级给足、每级都非空（由粗到细）：--pad-cates "'
                  f'{"、".join(["<值>"] * _need)}"')
            print("    ⚠️ 空值会导致分类树在缺口处截断，分类进不去系统。")
            return 2

    if not os.path.isfile(args.src):
        print(f"[x] 源文件不存在：{args.src}")
        return 2

    wb = load_workbook(args.src, data_only=True, read_only=False)
    ws = wb[args.sheet] if args.sheet else wb.active
    if ws is None:
        print("[x] 工作簿没有工作表")
        return 2

    if args.header_row:
        hr = args.header_row
        header = [txt(c.value) for c in ws[hr]]
    else:
        hr, header = find_header_row(ws)
        if hr is None:
            print("[x] 未找到表头行（需同时出现「设备名称」与「规格/型号」）")
            return 2

    cols = resolve_cols(header)
    missing = [k for k, v in cols.items() if v < 0 and k in ("name", "spec", "qty", "price")]
    if missing:
        print(f"[x] 表头缺少必需列：{missing}（表头={header}）")
        return 2

    items, stats, problems = parse(ws, hr, cols, args.l1_hint,
                                   distinguish_price_conflict=args.distinguish_price_conflict)
    apply_l1_at(items, args.l1_at, pad_cates)

    # ---- 顶部「本次参数确认」块：落位 + 空值处置 ----
    # 位置刻意摆在所有统计输出之前：这两项是「脚本这次按谁的答案在跑」的凭据，
    # 必须比任何数字更早出现，免得「跑完才发现落位/兜底是上一次的」。
    #
    # ⚠️ 与 --l1-at 同款纪律：**每次运行都要重新向用户确认，脚本不复用上一次的结论。**
    #    历史事故：--l1-at 带 default=1 时「忘了问」会被伪装成「已确认」；
    #    空值兜底同理 —— 静默填「定制/自制/套」时用户看到的是一份"成功"的产物，
    #    并不知道里面有几十行是脚本替他决定的。
    _arg_of = {"spec": args.default_spec, "brand": args.default_brand,
               "unit": args.default_unit, "price": args.blank_price, "qty": args.blank_qty}
    _blank = {f: blank_rows(items, f) for f in BLANK_FIELDS}
    _unresolved = {f: unresolved_blank(items, f, _arg_of[f]) for f in BLANK_FIELDS}

    print("=" * 72)
    if not l1_given:
        print("落位决策      : ⚠ **尚未确定**（调用方未指定 --l1-at）")
        print("                本次仅输出分析报告，**不具备生成资格**；下方模板列分布按 --l1-at 1 预览。")
        print("                下一步：把「源表层级结构」交给用户，问完「落位两问」再正式生成。")
    else:
        print(f"落位决策      : 源表顶级章节(L1) → 模板「{CATE_LABELS[args.l1_at - 1]}」")
        if args.l1_at == 1:
            print("                （L1 即模板最高级，上方无层级需要填充）")
        else:
            _ups = [f"{CATE_LABELS[i]}={pad_cates[i] if i < len(pad_cates) else '（留空）'}"
                    for i in range(args.l1_at - 1)]
            print(f"                L1 上方 {' / '.join(_ups)}")
        _pc = args.pad_cates or ""
        print(f"                本次参数：--l1-at {args.l1_at} --pad-cates \"{_pc}\""
              f"   ← 每次运行必须显式指定（脚本无默认值）")
    print("-" * 72)

    if not any(_blank.values()):
        print("空值处置      : ✓ 源表无空值（型号规格 / 品牌 / 单位 / 单价 / 计划量 均无缺失）")
    else:
        print("空值处置      : 源表存在空值 —— **逐项列出，脚本不静默处理**（每次运行都要重新确认）")
        for _f, (_cn, _numeric) in BLANK_FIELDS.items():
            _rows = _blank[_f]
            if not _rows:
                continue
            _tag = f"{_cn}空"
            _rt = "、".join(str(x["row"]) for x in _rows[:20]) + (" …" if len(_rows) > 20 else "")
            if _f in BLANK_NOTICE_ONLY:
                print(f"    · {_tag:<7}{len(_rows):>3} 行 -> 【提示】将兜底为「{_arg_of[_f]}」"
                      f"（有约定值，但**请你过目**）；行号 {_rt}")
            elif _unresolved[_f]:
                _us = _unresolved[_f]
                _ut = "、".join(str(x["row"]) for x in _us[:20]) + (" …" if len(_us) > 20 else "")
                print(f"    · {_tag:<7}{len(_rows):>3} 行 -> 【需你定值】**尚未给出**，"
                      f"仍缺 {len(_us)} 行：{_ut}")
            else:
                print(f"    · {_tag:<7}{len(_rows):>3} 行 -> 【需你定值】已给出本次处置；行号 {_rt}")
    print("-" * 72)

    # ---- 分类链处置：① 致密化（自动）② 同名分组在分级上区分（需显式开启）----
    # 与「落位/空值」同列，因为它同样决定**分类值长什么样**（分类树节点名）。
    _hh = stats.get("chain_holes") or []
    _ex = stats.get("chain_hole_sample")
    if _hh:
        print(f"分类链致密化  : ⚠ 源表 {len(_hh)} 行的分类链存在「**中间空洞**」，已自动删除空段")
        if _ex:
            _before = [v if v else "（空）" for v in _ex[2]]
            print(f"    例：源表行 {_ex[0]}「{_ex[1][:14]}」{_before}")
            print(f"        → 致密后 {[v for v in _ex[2] if v]}")
        print("    ⚠ 不删会被导入侧的「**遇首个空级截断**」吃掉：从缺口起的分类**全部进不了")
        print("      分类树**，而明细导入照样显示成功（静默失败）。")
    else:
        print("分类链致密化  : ✓ 分类链无中间空洞（无需处理）")

    _col = stats.get("group_collisions") or []
    if not _col:
        print("同名分组提示  : ✓ 没有「同一前缀链下同名」的分组父级行")
    else:
        print(f"同名分组提示  : ⚠ {len(_col)} 处「同一前缀链下**同名**」的分组父级行（只提示，不改）")
        for c in _col:
            print(f"    · 「{c['name']}」序号 {c['seqs']}"
                  f"（源表行 {'/'.join(str(r) for r in c['rows'])}）"
                  f" 祖先链：{' / '.join(c['prefix']) or '（无）'}")
        print("    这会让其下明细的分类链长得一样 —— 若它们单价不一致，下面的「重复明细区分」会处理。")

    # ---- 「重复明细区分」的**量级硬门禁**：追加组数超阈值即拒绝生成 ----
    # 与 --l1-at / 空值门禁同款：不是「提醒一下」，而是**没把组数报到就不产出**。
    # 追加一级分类 = 分类树新增节点 = 主数据；且「组内出现序」兜底出的纯数字（1/2/…）
    # 零业务信息量。故阈值以上**必须由调用方把报告里的组数原样报出来**。
    _split_n = len(stats.get("price_split") or [])
    if (stats.get("price_split_enabled") and not args.dry_run
            and _split_n > PRICE_SPLIT_WARN_AT
            and (args.accept_price_split is None or args.accept_price_split < _split_n)):
        _rows_n = sum(len(g["members"]) for g in (stats.get("price_split") or []))
        _kc: dict = {}
        for _g in (stats.get("price_split") or []):
            _kc[_g["kind"]] = _kc.get(_g["kind"], 0) + 1
        _cn = {"remark": "备注首分句", "seq": "源表序号", "order": "组内出现序"}
        print()
        print(f"[x] `--distinguish-price-conflict` 本次要追加 **{_split_n} 组 / {_rows_n} 行**"
              f"（告警阈值 {PRICE_SPLIT_WARN_AT} 组），**尚未确认**。")
        print(f"    来源分布：{'、'.join(f'{_cn.get(k, k)} {v} 组' for k, v in sorted(_kc.items()))}")
        print(f"    ⚠️ 追加 = **分类树新增 {_rows_n} 个节点**（分类值 = 主数据）；"
              f"「组内出现序」是**纯数字**，节点名没有可读性。")
        if args.accept_price_split is not None:
            print(f"    你给的 `--accept-price-split {args.accept_price_split}` **小于实际组数"
                  f" {_split_n}** —— 疑似抄了上一次运行的数字，已拒绝。")
        print(f"    确认方式：**把报告里的组数原样写进来** ⇒ `--accept-price-split {_split_n}`。")
        print("    （`--dry-run` 不拦：分析的意义就是「先看清再决定」，此时只报告不改文件。）")
        return 2

    # ---- 「重复明细区分」：单价冲突组 → 链尾追加一级分类 ----
    _split = stats.get("price_split") or []
    _ovf = stats.get("price_split_overflow") or []
    _kind_cn = {"remark": "备注首分句", "seq": "源表序号", "order": "组内出现序"}
    if stats.get("price_split_enabled"):
        _n = sum(len(g["members"]) for g in _split)
        print(f"重复明细区分  : ⚠ 已对「单价不一致」的 {len(_split)} 组**在链尾追加一级分类**"
              f"（{_n} 行 / **请确认**）")
        if len(_split) > PRICE_SPLIT_WARN_AT:
            _kc = {}
            for _g in _split:
                _kc[_g["kind"]] = _kc.get(_g["kind"], 0) + 1
            _dist = "、".join(f"{_kind_cn.get(k, k)} {v} 组" for k, v in sorted(_kc.items()))
            print(f"    ✗✗ 量级告警：追加 **{len(_split)} 组 / {_n} 行** = 分类树新增"
                  f" **{_n} 个节点**（探针阈值 {PRICE_SPLIT_WARN_AT} 组）")
            print(f"        来源分布：{_dist}")
            print(f"        ⚠️ 「组内出现序」= 纯数字（1/2/…），**零业务信息量**；该来源占比高时，"
                  f"追加出来的节点名基本没有可读性。")
            if args.dry_run:
                print(f"        → 本次是 `--dry-run`，只告警不拦。正式生成需显式加"
                      f" `--accept-price-split {len(_split)}`。")
            else:
                print(f"        → 正式生成已用 `--accept-price-split {args.accept_price_split}` 放行。")
        for _g in _split:
            _ps = "、".join(str(p) for p in _g["prices"])
            print(f"    · 组 {_g['group']}「{_g['name']} / {_g['spec'][:24]}」单价 {_ps}"
                  f"　来源 = {_kind_cn.get(_g['kind'], _g['kind'])}")
            for _m in _g["members"]:
                print(f"        源表行 {_m['row']:>5} 单价 {_m['price']} → 追加分类级"
                      f"「**{_m['value']}**」 ⇒ 分类路径 {' / '.join(_m['cates'])}")
        print("    ⚠ 追加值来源是**备注首分句**或**源表序号**（源表已有信息，脚本不编造）；")
        print("      它会**新增分类树节点**，故必须由你过目确认。单价一致的组不受影响（仍走合并）。")
        if _ovf:
            print(f"    ✗ 另有 {len(_ovf)} 组**无法追加**（分类链已达 {MAX_CATE_LEVEL} 级容量上限）：")
            for _o in _ovf:
                print(f"        - {_o['name']}（源表行 {'/'.join(str(r) for r in _o['rows'])}）"
                      f" → 只能合并或人工裁定")
    else:
        _pc = [(k, v) for k, v in find_duplicate_groups(items).items()
               if len({m["price"] for m in v if m["price"] is not None}) > 1]
        if _pc:
            _rows_n = sum(len(v) for _k, v in _pc)
            print(f"重复明细区分  : ⚠ 检测到 {len(_pc)} 组「**单价不一致**」的重复明细"
                  f"（{_rows_n} 行，**本次未区分**）")
            for _k, _v in _pc[:12]:
                _rows = "/".join(str(m["row"]) for m in _v)
                _ps = sorted({m["price"] for m in _v if m["price"] is not None})
                print(f"    · {_v[0]['name']} / {_v[0]['spec'][:20]}"
                      f"（源表行 {_rows}）单价 {_ps}")
            if len(_pc) > 12:
                print(f"    ... 其余 {len(_pc) - 12} 组略")
            print("    默认会被**合并**（数量累加、单价取首行）⇒ 金额不再守恒。")
            print("    要区分它们（在链尾追加一级分类）时加 `--distinguish-price-conflict`。")
        else:
            print("重复明细区分  : ✓ 没有「单价不一致」的重复明细")
    print("=" * 72)

    # ---- 「需你定值」类空值的硬门禁：缺值即拒绝生成 ----
    # 与 --l1-at 同款：不是「提醒一下」，而是**拿不到答案就不产出**。
    _flag_of = {"unit": "--default-unit", "price": "--blank-price", "qty": "--blank-qty"}
    _eg_of = {"unit": ("套", "230=套,233=台"),
              "price": ("0", "230=0,233=5200"),
              "qty": ("1", "230=1,233=2")}
    _hard = [f for f in BLANK_FIELDS
             if f not in BLANK_NOTICE_ONLY and _unresolved[f]]
    if _hard and not args.dry_run:
        print()
        for _f in _hard:
            _cn = BLANK_FIELDS[_f][0]
            _fl = _flag_of[_f]
            _eg1, _eg2 = _eg_of[_f]
            _us = _unresolved[_f]
            print(f"[x] 源表「{_cn}」为空 {len(_us)} 行，且未给出本次填充值（{_fl}）。")
            print(f"    行号：{'、'.join(str(x['row']) for x in _us[:30])}"
                  + (" …" if len(_us) > 30 else ""))
            print(f"    ⚠️ {_cn}必须**逐一向用户询问填什么** —— 这是**每次运行都要重新确认**的")
            print(f"       问题，脚本不复用上一次的结论（与 --l1-at 同款纪律）。")
            print(f"       可给统一值（{_fl} \"{_eg1}\"），也可逐行指定（{_fl} \"{_eg2}\"）。")
        print("    （`--dry-run` 不拦：分析的意义就是「先看清再决定」，此时只报告不改文件。）")
        return 2

    print(f"工作表        : {ws.title}")
    print(f"表头行        : 第 {hr} 行")
    print(f"列定位        : { {k: (v + 1 if v >= 0 else None) for k, v in cols.items()} }")

    # ---- 重复明细合并（**默认规则**）----
    # 导入侧同去重键的第二条起会被判 duplicate **静默丢弃**，数量凭空蒸发。
    # 故默认合并数量，并在备注标注来源行号，保证「数量有出处、总额守恒、行行有去向」。
    dup_groups = find_duplicate_groups(items)
    stats["items_parsed"] = len(items)
    merge_info = {"groups": [], "absorbed": 0, "qty_missing": [], "price_conflicts": []}
    if dup_groups and args.merge_duplicates:
        items, merge_info = merge_duplicate_items(items)
    stats["items"] = len(items)
    stats["merged_away"] = merge_info["absorbed"]

    print(f"非空数据行    : {stats['total_nonempty']}")
    print(f"识别明细行    : {stats['items_parsed']}")
    _sub = stats.get("subtotal_rows", [])
    if _sub:
        _shown = str(_sub[:12])[1:-1] + (" ..." if len(_sub) > 12 else "")
        print(f"已排除汇总行  : {len(_sub)} 行（章末「小计 / 不含税合计」类，名称列为空）-> 源表行号 {_shown}")
    _hint_txt = {"none": "纯中文数字递增", "system": "递增 + 名称含「系统」"}
    print(f"顶级章节判据  : {_hint_txt.get(stats.get('l1_hint'), stats.get('l1_hint'))}"
          f"（--l1-hint {args.l1_hint}）")
    print("源表层级结构  :")
    for lv in stats["levels"]:
        tail = " ..." if lv["has_more"] else ""
        # 溢出标记按**实际落位列**判断（l1_at 平移后超过容量的层会被截断）；
        # 落位未定时不标 —— 那时「是否溢出」本身还没有答案。
        _warn = ("   ⚠ 超出模板容量（会被截断）"
                 if l1_given and (lv["level"] + args.l1_at - 1) > MAX_CATE_LEVEL else "")
        print(f"    L{lv['level']} {lv['label']}（{lv['count']} 个）: {' | '.join(lv['sample'])}{tail}{_warn}")
    if stats.get("chain_holes"):
        print(f"    ⚠ 本表已致密化 {len(stats['chain_holes'])} 行（删掉分类链里的空段）⇒ 部分章节"
              f"没有「二级区域」层、其后的层级整体上提，")
        print("      故同一层号在不同章节语义可能不同 —— 判定落位时**以样本取值**为准。")
    if l1_given:
        print(f"L1 落位       : 源表顶级章节 → 模板「{CATE_LABELS[args.l1_at - 1]}」"
              + (f"；上方各级依次填 {' / '.join(pad_cates)}" if (args.l1_at > 1 and pad_cates) else ""))
    else:
        print("L1 落位       : ⚠ 未定（见顶部「落位决策」；下方模板列分布为预览）")
    for _i, _f in enumerate(CATE_FIELDS):
        _vals = sorted({it[_f] for it in items if it.get(_f)})
        _head = " | ".join(_vals[:5]) + (" ..." if len(_vals) > 5 else "")
        print(f"模板{CATE_LABELS[_i]}   : {len(_vals)} 个 -> {_head or '（全空）'}")

    # ---- 「被截断」必须量化：不能只说「有截断」，要给出行数与被丢弃的取值 ----
    # 落位未定时跳过：截断与否取决于最终落位，此时给数字等于编造结论。
    if l1_given:
        _tr = quantify_truncation(items, args.l1_at)
        if _tr["affected"]:
            print(f"⚠ 层级截断    : {_tr['affected']} 行的分类层级超出模板容量（{MAX_CATE_LEVEL} 级），"
                  f"最深部分未写入模板：")
            for d in _tr["lost_levels"]:
                _vals = " | ".join(d["values"][:6]) + (" ..." if len(d["values"]) > 6 else "")
                print(f"    - chain L{d['chain_level']}（本应落到第 {d['target_col']} 级，> 容量）"
                      f"：{len(d['values'])} 个取值、{len(d['rows'])} 行 -> {_vals}")
            print(f"      处置：提高 --l1-at 的上方填充、或把该层并入上一级名称/备注后再导入。")
    print(f"异常/待确认行 : {len(problems)}")
    for row, name, why in problems[:25]:
        print(f"    - 第{row}行 「{name}」：{why}")
    if len(problems) > 25:
        print(f"    ... 其余 {len(problems) - 25} 条略")
    if problems:
        print("    （上述空值的处置见顶部「空值处置」块 —— 型号规格/品牌为【提示】级（有约定值、"
              "须你过目），单位/单价/计划量为【需你定值】级（无约定值、缺值即拒绝生成）。"
              "**脚本不静默兜底**。）")

    # ---- 重复明细处理报告（**默认合并，但必须由用户确认**）----
    def _fmt_qty(v):
        if v is None:
            return "空"
        return str(int(v)) if float(v).is_integer() else str(v)

    if dup_groups and args.merge_duplicates:
        print(f"重复明细合并  : ⚠ 已按默认规则合并（**请确认**）：{len(dup_groups)} 组、吸收 {merge_info['absorbed']} 行")
        for g in merge_info["groups"]:
            _rows = "/".join(str(r) for r in g["src_rows"])
            _cates = " / ".join([v for v in g["cates"] if v]) or "（无分类）"
            _each = "+".join(_fmt_qty(q) for q in g["qty_each"])
            print(f"    - 源表 {_rows} 行 → 保留第 {g['keep_row']} 行 "
                  f"「{g['name']} {g['spec']}」：{_each} = {_fmt_qty(g['qty'])} {g['unit']}")
            print(f"      分类路径：{_cates}")
            print(f"      备注写入：合并自源表 {_rows} 行")
        print(f"    合并后明细    : {stats['items_parsed']} → {stats['items']} 行")
        print("    ⚠ 这是默认规则，但需你确认：若不同意，用 --no-merge-duplicates 重跑；")
        print("      届时这些行会被导入侧按 duplicate **静默丢弃**（数量不会进入合同）。")
        if merge_info["price_conflicts"]:
            print(f"    ✗ 单价不一致（金额不守恒，**必须人工裁定**）：{len(merge_info['price_conflicts'])} 组")
            for rows, name, ps in merge_info["price_conflicts"]:
                _r = "/".join(str(r) for r in rows)
                print(f"        - 源表 {_r} 行「{name}」单价 {ps}")
        if merge_info["qty_missing"]:
            print(f"    ✗ 组内存在空数量（合计仅累加非空项）：{len(merge_info['qty_missing'])} 组")
    elif dup_groups:
        print(f"重复明细      : ⚠ {len(dup_groups)} 组未合并（已指定 --no-merge-duplicates）")
        print("    导入时每组只保留第一条，其余会被判 duplicate 丢弃 —— 数量将凭空减少。")
        for _k, _members in list(dup_groups.items())[:10]:
            _r = "/".join(str(m["row"]) for m in _members)
            print(f"    - {_members[0]['name']}（源表行 {_r}）")
    else:
        print("重复明细合并  : ✓ 无需合并（没有同分类路径下的重复物资）")

    # 安全网：合并后仍存在同键（正常应为 0 组）
    _left = find_duplicate_groups(items)
    if _left:
        print(f"⚠ 合并后仍残留重复: {len(_left)} 组（未预期，请检查）")

    # ---- 空值落值（**合并之后、写盘之前**）----
    # 单位/计划量不参与任何分组键，但**单价会参与「合并组单价是否一致」的判定** ——
    # 提前填会把「组内本有空白行」洗成「单价一致」，掩盖本该人工裁定的冲突。
    _filled = {}
    for _f in ("unit", "price", "qty"):
        _got = fill_blank(items, _f, _arg_of[_f])
        if _got:
            _filled[_f] = _got

    # 物资侧诊断（dry-run 同样执行，path=None 不落盘）
    md = write_materials(items, None, args.default_spec, args.default_brand, args.default_unit or "")
    print(f"物资库待建        : {md['rows']} 条（按名称+规格+品牌去重）")
    if md["brand_conflicts"]:
        print(f"品牌冲突已归并     : {len(md['brand_conflicts'])} 组（同名称+规格出现不同品牌，取首次出现的）")
        for k, v in list(md["brand_conflicts"].items())[:5]:
            print(f"    - {k[0][:26]} / {k[1][:26]} -> {sorted(v)}")
    fb = [f"型号规格→{args.default_spec}", f"品牌→{args.default_brand}"]
    for _f, _rows in _filled.items():
        fb.append(f"{BLANK_FIELDS[_f][0]}→{len(_rows)} 行（本次指定）")
    print(f"空值兜底          : {'、'.join(fb)}（**均已在上方「空值处置」块逐行列出**）")
    for label, lst in (("品牌", md["no_brand"]), ("单位", md["no_unit"]), ("型号规格", md["no_spec"])):
        if lst:
            shown = lst[:12]
            print(f"⚠ 必填缺失-{label}: {len(lst)} 行（**处置后仍为空**，该行会导入失败）-> 源表行号 {shown}{' ...' if len(lst) > 12 else ''}")

    if args.dry_run:
        print("\n[dry-run] 未写文件。")
        return 0

    os.makedirs(args.out_dir, exist_ok=True)
    base = safe_name(ws.title)
    p1 = os.path.join(args.out_dir, f"供货明细导入_{base}.xlsx")
    p2 = os.path.join(args.out_dir, f"物资库导入_{base}.xlsx")
    n1 = write_supply_items(items, p1, args.tax_rate, args.default_spec, args.default_unit or "")
    write_materials(items, p2, args.default_spec, args.default_brand, args.default_unit or "")

    print(f"\n[ok] 供货明细导入模板：{p1}  （{n1} 行数据）")
    print(f"[ok] 物资库导入模板  ：{p2}  （{md['rows']} 条物资）")

    # ---- 对账：证明源表每一行都有去向、且逐列写对（不靠肉眼） ----
    vr = verify_roundtrip(items, stats, p1, args.tax_rate, args.default_spec, args.default_unit or "",
                          merged_away=stats.get("merged_away", 0))
    want, total = vr["coverage"]
    cov = "✓ 每一行都有去向" if want == total else f"✗ 有 {total - want} 行未归类"
    _mg = stats.get("merged_away", 0)
    _st = len(stats.get("subtotal_rows", []))
    print(f"对账-行覆盖   : 源表非空 {total} 行 = 明细 {stats['items']} + 分类 {len(stats['cat_rows'])}"
          f" + 分组父级 {len(stats['group_rows'])}"
          + (f" + 章末汇总 {_st}" if _st else "")
          + (f" + 被合并吸收 {_mg}" if _mg else "")
          + f" -> {cov}")
    if vr["header"]:
        _exp_h, _got_h, _ncol = vr["header"][0]
        print(f"对账-表头列数 : ✗ 与导入模板真源不一致（期望 {len(_exp_h)} 列，实际 {_ncol} 列）")
        print(f"    期望: {_exp_h}")
        print(f"    实际: {_got_h}")
    else:
        print(f"对账-表头列数 : ✓ {vr['cols']} 列 = {len(CATE_FIELDS)} 分类列 + {len(TAIL_FIELDS)} 固定列，"
              f"表头与 SUPPLY_ITEM_IMPORT_HEADERS 逐字一致")
    if vr["row_mismatch"]:
        print(f"对账-字段一致 : ✗ {len(vr['row_mismatch'])} 处不一致")
        for row, d in vr["row_mismatch"][:8]:
            print(f"    - 源表第{row}行: {d}")
    else:
        print(f"对账-字段一致 : ✓ 模板 {len(items)} 行与解析结果（含兜底值）逐列一致")

    # ---- 合并守恒（独立证据：源表原始单元格 ↔ 最终产物文件）----
    mv = verify_merge_conservation(ws, cols, merge_info, p1)
    if mv["checked"]:
        if mv["bad"]:
            print(f"对账-合并守恒 : ✗ {len(mv['bad'])} 组不符")
            for rows, why in mv["bad"]:
                print(f"    - 源表 {'/'.join(str(r) for r in rows)} 行：{why}")
        else:
            print(f"对账-合并守恒 : ✓ {mv['checked']} 组：数量 = 源表原始各行之和，备注含全部来源行号")
    return 0 if (vr["ok"] and not mv["bad"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
