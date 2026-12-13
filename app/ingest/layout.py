"""按版面几何重排 OCR 行的**阅读顺序**（F3，2026-09-19）。

**解决什么**：RapidOCR 的输出顺序来源于检测框的**纵向排序**（同一水平带上按 x 排），
于是多栏文档（论文 / 说明书 / 报纸）会被**逐行交替**输出：

    左栏第 1 行 → 左栏第 2 行 → … 到某行高度后 ← 右栏的同一高度行插进来 → 再回左栏…

段落因此被**物理打散**，切块后每一块都是「半句话 + 页面另一处的半句话」，
检索命中段落时看到的是支离破碎的文本（实测读数见本模块末「实测」一节）。

**做法：只重排已有检测框，不重跑 OCR**。``RapidOCROutput`` 同时给出 ``boxes``（N,4,2）
与 ``txts``（N 元组），**同索引一一对应** ⇒ 按几何算出阅读顺序后做一次**索引置换**即可。
⇒ **零额外算力**（不增加任何一次识别）、**零数据出境**（纯本地算术）、
也**不改动**识别结果本身（文本、框、置信度全部原样，只是顺序变了）。

**算法：递归 XY-cut**（先纵切、再横切，轴交替）。
- 纵切（x 轴）：把框按 x 区间投影，间隔 > ``x_gap_ratio × 页宽`` 处切开 ⇒ 得到「栏」；
- 横切（y 轴）：同理切出「块」；
- 某一轴切不动时**换另一轴**（这正是它比"只切一次 x"强的关键：整页被一个跨栏元素
  —— 如通栏标题 —— 桥接住时，只切 x 会直接退化，而交替切法仍能从 y 上分段后再在各段内切 x）。

⚠️ **实现必须用显式栈而不是递归**：最坏情形是每次只切出一个框 ⇒ 递归深度 O(N)，
而单页 OCR 框数可达数百，Python 默认递归上限（1000）会被打穿 ⇒ ``RecursionError``。

**护栏（唯一一条，但缺了会写错文本）**：``len(txts) != len(boxes)`` ⇒ **放弃重排**、
原序返回。理由是重排的本质是"用 boxes 的几何去置换 txts"，两者不同长时任何置换都是**错配**，
会把 A 行的文字安到 B 行的位置上（静默的、看不出来的数据污染）。

⚠️ **本模块不做的事**：
- **不做"自动安全阀"**（试过四种：调大 y_gap、只切 x、x 投影覆盖率判据、参数全扫描 ——
  **全部失败**，与 F1 同型的"怎么调都不对 = 判据不可用"）。实测存在**反例文档**
  （三栏报纸：没有贯穿的纵向栏缝），xy 策略在它上面会**变差**。故正确形态是
  **配置开关**（``layout.strategy`` = ``xy`` / ``xonly`` / ``none``，默认 ``xy``），
  由运维在遇到反例版面时切换，而不是假装算法能自动分辨。
- 不解析表格结构、不做页面旋转校正、不做去噪 —— 那些是 F2 的范畴。

**配置**：``layout.*``（DB ``app_settings`` > 环境变量 > 内置默认，与 ``vision`` / ``rerank`` 同族）。
⚠️ **默认开启**（与 rerank 刻意不同）：rerank 默认关是因为它把正文**送出本机**；
本模块纯本地算术、零算力增量，默认关只会白白少一份收益。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from .ai_service import as_bool, as_float, pick, read_kv

# --------------------------------------------------------------------------- 配置
# ---- DB 配置键（点分命名空间，与 `vision.*` / `rerank.*` 同族，勿硬编码字符串）----
K_ENABLED = "layout.enabled"
K_STRATEGY = "layout.strategy"
K_X_GAP_RATIO = "layout.x_gap_ratio"
K_Y_GAP_RATIO = "layout.y_gap_ratio"
#: 版面检测（W0）：开启后对**表格主导页**跳过重排（重排会把表格按坐标打散）。
#: ⚠️ 与 ``layout.enabled`` 正交：关掉重排 ≠ 关掉检测，反之亦然。
K_REGIONS = "layout.regions"

# ---- 策略取值 ---------------------------------------------------------------
#: 递归 XY-cut（默认）：交替纵/横切分，多栏收益最大，但存在反例版面（见模块 docstring）。
STRATEGY_XY = "xy"
#: 只做一次纵切 + 栏内按 y 排：零反例风险（最坏等价于原序），但被跨栏元素桥接时收益有限。
STRATEGY_XONLY = "xonly"
#: 完全不重排（= 接入前的行为）。用于 A/B 对照与紧急回退。
STRATEGY_NONE = "none"
#: 合法策略（**唯一真源**：界面的下拉、写入校验、解析兜底都读这里）
STRATEGIES: tuple[str, ...] = (STRATEGY_XY, STRATEGY_XONLY, STRATEGY_NONE)

DEFAULT_STRATEGY = STRATEGY_XY
#: 纵切阈值（占**页宽**比例）：相邻框 x 间隔超过它才算"栏缝"。
DEFAULT_X_GAP_RATIO = 0.010
#: 横切阈值（占**页高**比例）。
DEFAULT_Y_GAP_RATIO = 0.008

#: 比例上下限 —— 过小切不动（等价于没开），过大把一行切成多个"栏"（过切）。
X_GAP_RATIO_MIN, X_GAP_RATIO_MAX = 0.002, 0.05
Y_GAP_RATIO_MIN, Y_GAP_RATIO_MAX = 0.002, 0.05

#: 矩形 = (x0, y0, x1, y1)，像素坐标、**原点在左上**（y 向下增大 ⇒ 升序 = 从上到下）
Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class LayoutConfig:
    """解析后的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。"""

    enabled: bool
    strategy: str
    x_gap_ratio: float
    y_gap_ratio: float
    #: 是否启用版面检测（默认 **False**：多一次 ONNX 推理，且模型需预置）
    regions: bool = False
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def db_overridden(self) -> tuple[str, ...]:
        """被 DB 覆盖的键（界面提示「这些已由界面配置接管」）。"""
        return tuple(k for k, v in self.sources.items() if v == "db")

    @property
    def active_strategy(self) -> str:
        """实际会生效的策略：总开关关闭时恒为 ``none``（**判据单点**，别处勿重复判 ``enabled``）。"""
        return self.strategy if self.enabled else STRATEGY_NONE


def normalize_strategy(raw: str, *, default: str = DEFAULT_STRATEGY) -> str:
    """策略名归一（大小写/空白不敏感）；非法值**告警并回落**默认，绝不抛异常。

    ⚠️ 回落而不是报错：本值可被直接写进 DB（绕过界面）⇒ 解析器必须自我防御，
    这与 ``vision.resolve_config`` 对 ``mode`` 的处理同一取舍。
    """
    v = (raw or "").strip().lower()
    if v in STRATEGIES:
        return v
    return default


def _clamp_ratio(v: float, lo: float, hi: float) -> float:
    return max(lo, min(v, hi))


async def resolve_config(db: Optional[AsyncSession] = None) -> LayoutConfig:
    """解析 effective 配置：**DB > 环境变量 > 内置默认**（实现真源 `ai_service`）。

    ``db`` 为 None（CLI / 单测）时仅走「环境变量 > 默认」。
    ⚠️ 本函数**不会**抛异常（``read_kv`` 已吞掉读库失败并回落）。
    """
    rows = await read_kv(db, [K_ENABLED, K_STRATEGY, K_X_GAP_RATIO, K_Y_GAP_RATIO, K_REGIONS])

    en_raw, s_en = pick(rows, K_ENABLED, settings.layout_enabled, "1")
    st_raw, s_st = pick(rows, K_STRATEGY, settings.layout_strategy, DEFAULT_STRATEGY)
    xg_raw, s_xg = pick(rows, K_X_GAP_RATIO, settings.layout_x_gap_ratio, "")
    yg_raw, s_yg = pick(rows, K_Y_GAP_RATIO, settings.layout_y_gap_ratio, "")
    # ⚠️ 缺省 **"1"**（2026-12-08 起）：开启检测，但**没有表格区的页自动视为未检测**
    #    （见 `image._recognize_rich`）⇒ 纯文本页行为与关闭时一致，只有含表的页才多做事。
    rg_raw, s_rg = pick(rows, K_REGIONS, settings.layout_regions, "1")

    return LayoutConfig(
        # ⚠️ 缺省 **True** —— 纯本地算术，无需用户显式开启（与 rerank 的 False 刻意相反）
        enabled=as_bool(str(en_raw), True),
        strategy=normalize_strategy(str(st_raw)),
        x_gap_ratio=_clamp_ratio(
            as_float(str(xg_raw), DEFAULT_X_GAP_RATIO), X_GAP_RATIO_MIN, X_GAP_RATIO_MAX
        ),
        y_gap_ratio=_clamp_ratio(
            as_float(str(yg_raw), DEFAULT_Y_GAP_RATIO), Y_GAP_RATIO_MIN, Y_GAP_RATIO_MAX
        ),
        # ⚠️ 缺省 **True**（按页自动）：检测到无表格区 ⇒ `image` 侧丢弃结果，等同关闭
        regions=as_bool(str(rg_raw), True),
        sources={
            "enabled": s_en,
            "strategy": s_st,
            "x_gap_ratio": s_xg,
            "y_gap_ratio": s_yg,
            "regions": s_rg,
        },
    )


# ------------------------------------------------------------------- 纯函数（可单测）
def rects_from_boxes(boxes: Any) -> list[Rect]:
    """把检测框统一成外接矩形列表 `[(x0,y0,x1,y1), …]`。

    兼容两种形态（同一函数吃两种，是为了让单测能直接写字面量而不必构造 ndarray）：
    - ``(N, 4, 2)`` 的**四角点**（RapidOCR 的实际输出形态，可能是 ndarray 或嵌套 list）；
    - 已是 ``(x0, y0, x1, y1)`` 的**矩形**。
    """
    out: list[Rect] = []
    for item in boxes if boxes is not None else []:
        pts = list(item)
        if len(pts) != 4:
            continue
        first = pts[0]
        if hasattr(first, "__len__"):   # 四角点形态：每个点是 (x, y)
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
        else:                            # 已是矩形
            xs = [float(pts[0]), float(pts[2])]
            ys = [float(pts[1]), float(pts[3])]
        out.append((min(xs), min(ys), max(xs), max(ys)))
    return out


def _split(indices: list[int], rects: Sequence[Rect], gap: float, axis: int) -> list[list[int]]:
    """沿 ``axis``（0=x / 1=y）做投影切分：相邻区间间隔 > ``gap`` 处断开。

    返回的每一段内部按**该轴的升序**排列（左→右 / 上→下）。
    ``gap`` 为负时退化为"按 1 像素容差合并"，不会出现"切出 0 段"。
    """
    if len(indices) <= 1:
        return [list(indices)]
    lo_i, hi_i = (0, 2) if axis == 0 else (1, 3)
    segs = sorted(((rects[i][lo_i], rects[i][hi_i], i) for i in indices), key=lambda t: (t[0], t[1]))
    groups: list[list[int]] = [[segs[0][2]]]
    reach = segs[0][1]           # 当前段的**最右/最下**边界（不是"上一个框"的边界）
    for lo, hi, i in segs[1:]:
        if lo - reach > gap:
            groups.append([i])
            reach = hi
        else:
            groups[-1].append(i)
            if hi > reach:
                reach = hi
    return groups


def _sort_axis(indices: list[int], rects: Sequence[Rect], axis: int) -> list[int]:
    """按 ``axis`` 升序排（同位置用另一轴做次键）。

    `sorted` 是**稳定**的 ⇒ 主键相同的行保持原有相对次序（这正是"兜底 = 退回行序"能成立的前提）。

    ⚠️ 作为"不可再分"的兜底时**只传 ``axis=1``（行序）**，理由见 `_walk` 的 docstring：
    按 x 排会在同一栏内因 ±2px 抖动把行序打乱，那比不重排更差。
    保留 ``axis`` 参数是因为 **`xonly` 策略**需要"先按 x 分栏、栏内再按 y 排"。
    """
    if axis == 0:
        return sorted(indices, key=lambda i: (rects[i][0], rects[i][1]))
    return sorted(indices, key=lambda i: (rects[i][1], rects[i][0]))


def _walk(indices: list[int], rects: Sequence[Rect], x_gap: float, y_gap: float) -> list[int]:
    """递归 XY-cut 的**显式栈**实现（先 x、后 y 交替；见模块 docstring 说明为何不递归）。

    每个栈帧先试当前轴：切得动就按段细分（轴交替）；切不动就换另一轴；
    两轴都切不动 ⇒ 该段已"不可再分"，按 y（行）排序输出。

    ⚠️ **兜底为什么恒按 y、而不是"当前轴"**（2026-09-19 用例暴露后修正）：
    兜底最常见的触发场景是**栏内的相邻行 y 区间互相重叠**（行距小于框高时）——
    此时纵切切不动（同一栏 x 无白缝）、横切也切不动（行框首尾相接）⇒ 落在兜底。
    而"栏内多行"的**正确顺序就是按 y 排**。
    若兜底按 x（`x0`）排，则一旦同一栏的行边缘有 ±2px 抖动（OCR 常态），
    行序会被**按 x 错序排开** —— 那是主动制造错误，比不重排更差。
    恒按 y 的语义是「不可再分 ⇒ 回到行序」，与接入前行为一致 ⇒ **最坏也只是不改善**。
    （`test_spanning_title_then_two_columns` 给 x0 加了抖动来锁住这条。）

    终止性：每次细分都严格缩小段规模（`_split` 只返回长度之和相等的若干段），
    兜底分支直接输出 ⇒ 不存在死循环。
    """
    result: list[int] = []
    stack: list[tuple[list[int], bool]] = [(list(indices), True)]   # (索引, 是否先切 x)
    while stack:
        idxs, x_first = stack.pop()
        if len(idxs) <= 1:
            result.extend(idxs)
            continue
        axis = 0 if x_first else 1
        groups = _split(idxs, rects, x_gap if x_first else y_gap, axis)
        if len(groups) == 1:
            alt = 1 - axis
            groups = _split(idxs, rects, y_gap if x_first else x_gap, alt)
            if len(groups) == 1:
                result.extend(_sort_axis(idxs, rects, 1))   # 不可再分 ⇒ 恒按行序（见 docstring）
                continue
        # 逆序压栈：pop 时按「左→右 / 上→下」的自然顺序取出
        for g in reversed(groups):
            stack.append((g, not x_first))
    return result


def order_rects(
    rects: Sequence[Rect],
    *,
    strategy: str = DEFAULT_STRATEGY,
    x_gap_ratio: float = DEFAULT_X_GAP_RATIO,
    y_gap_ratio: float = DEFAULT_Y_GAP_RATIO,
) -> list[int]:
    """算出阅读顺序的**索引排列**（长度恒等于 ``len(rects)``）。

    返回的是置换而不是重排后的列表：调用方据此同时置换 ``txts``（必要时还有 ``scores``），
    保证"文字 / 框 / 置信度"三者不错配。

    ⚠️ **页宽/页高用 `max(x1)` / `max(y1)` 估计**（不是真实页尺寸）：OCR 框不会铺满页边距，
    但阈值是**比例**且只用于比较间隔 ⇒ 尺度无关，估小了只是等效于把阈值调紧一点。
    该估计使本函数**不需要**知道图片尺寸，也就不用改动调用链去传尺寸。
    真正需要的是"相对白缝"，不是"绝对像素"。
    """
    n = len(rects)
    if n < 2 or strategy == STRATEGY_NONE:
        return list(range(n))
    page_w = max((r[2] for r in rects), default=0.0)
    page_h = max((r[3] for r in rects), default=0.0)
    if page_w <= 0 or page_h <= 0:
        return list(range(n))
    x_gap = max(1.0, x_gap_ratio * page_w)
    y_gap = max(1.0, y_gap_ratio * page_h)

    all_idx = list(range(n))
    if strategy == STRATEGY_XONLY:
        out: list[int] = []
        for g in _split(all_idx, rects, x_gap, 0):
            out.extend(_sort_axis(g, rects, 1))
        return out
    return _walk(all_idx, rects, x_gap, y_gap)


def compute_order(
    boxes: Any,
    n_items: int,
    *,
    strategy: str = DEFAULT_STRATEGY,
    x_gap_ratio: float = DEFAULT_X_GAP_RATIO,
    y_gap_ratio: float = DEFAULT_Y_GAP_RATIO,
) -> Optional[list[int]]:
    """算出「行序置换」；**无需重排或不确定时返回 ``None``**（调用方按原序处理）。

    ⚠️ 为什么把它单独抽出来（2026-09-19）：调用方需要**用一个置换同时重排多个等长序列**
    （`image._recognize_rich` 要重排 `txts` 与逐行 `scores`，两者必须严格对齐）——
    若各自调用一次重排函数，两次都会"成功"，但**第二次的置换未必与第一次相同**
    （`order_rects` 在边界情形下可能给出不同的段序），scores 就会错位配到别行上。
    这种错配**不会报错**，只会让置信度判据失灵 ⇒ 必须单点计算、多处套用。

    护栏与 ``reorder_lines`` 完全一致（本函数就是它的内核）：
    - 策略为 ``none`` / 少于 2 行 ⇒ ``None``（即原序）；
    - ⚠️ ``len(rects) != n_items`` ⇒ ``None``（见模块 docstring 的护栏说明）；
    - 置换结果不是合法排列（理论上不会发生，但**守卫比信任便宜**）⇒ ``None``。
    """
    if strategy == STRATEGY_NONE or n_items < 2:
        return None
    rects = rects_from_boxes(boxes)
    if len(rects) != n_items:
        return None
    order = order_rects(
        rects, strategy=strategy, x_gap_ratio=x_gap_ratio, y_gap_ratio=y_gap_ratio
    )
    if sorted(order) != list(range(n_items)):   # 非法置换 ⇒ 放弃
        return None
    return order


def reorder_lines(
    boxes: Any,
    texts: Sequence[str],
    *,
    strategy: str = DEFAULT_STRATEGY,
    x_gap_ratio: float = DEFAULT_X_GAP_RATIO,
    y_gap_ratio: float = DEFAULT_Y_GAP_RATIO,
) -> list[str]:
    """按版面重排文本行；**任何不确定情形一律原序返回**（绝不抛异常、绝不猜）。

    这是给 OCR 调用方的**唯一入口**（护栏都收在这里，调用方不必自己判）；
    实现 = `compute_order` + 套用（见该函数的护栏说明）。
    """
    items = list(texts)
    order = compute_order(
        boxes, len(items), strategy=strategy,
        x_gap_ratio=x_gap_ratio, y_gap_ratio=y_gap_ratio,
    )
    return items if order is None else [items[i] for i in order]


# --------------------------------------------------------------------------- 实测
# 口径与复跑：`scripts/eval_doc_layout_baseline.py --layout`（同一脚本、同一判据，
# 只把「未重排」与「用本模块重排」的输出各算一遍）。数据：OmniDocBench demo **18 页**
# （9 单栏 / 9 多栏，RapidOCR 识别），2026-09-19 本机实测。
#
# | 指标（**多栏页**） | 未重排（= 接入前） | `xy`（默认）         | `xonly`              |
# |--------------------|--------------------|----------------------|----------------------|
# | 段落被打断         | 15.8%              | **11.5%**（−27%）    | 19.4%（**变差**）    |
# | 顺序错乱           | 14.9%              | **5.3%**（−64%）     | 10.1%                |
# | 段落完整连续       | 21.6%              | **30.9%**（+9.3pp）  | 18.0%（**变差**）    |
# | 单栏页（错序/打断）| 0.0% / 0.0%        | **0.0% / 0.0%**（一格不动） | 同左          |
#
# **逐页**：`xy` 在错序上 **18/18 页零变差**、11 页改善；在"被打断"上 **17/18 页零变差**，
# 唯一变差的是 `newspaper_5e266dfd`（三栏报纸，打断 4 → 9，同页错序 20.0% → 10.0% 改善）。
# ⚠️ 该页就是上一轮原型实验里那页反例 —— 它的几何特征是**没有贯穿全页的纵向栏缝**
#    （三栏被栏间的小图/标题桥接），属 XY-cut 的固有困难，不是实现缺陷。
#
# ⚠️ **`xonly` 不是"零风险的保守档"**：它在"被打断"与"完整连续"两项上**比不重排更差**。
#    只有在 `xy` 出现反例版面时才值得一试，且改完仍需重洗才有意义。
#
# ⚠️ **参数敏感性**（同一 18 页）：`x_gap_ratio` 取 0.008 / 0.010 / 0.012 读数几乎相同
#    （0.012 略好，但差异落在单页级别）；`y_gap_ratio` 取 0.005 变差（打断 13.7%），
#    0.012 与默认持平 —— **单栏页在所有取值下都是 0.0% 不动**。
#    默认值（0.010 / 0.008）取在"安全区"中央，不追求单页最优。
#
# ⚠️ 样本仅 18 页 demo，**不是完整基准** ⇒ 只证明"方向正向且一致"，幅度不可外推。
#
# ⚠️ **已知取舍（2026-09-19 实测后定稿，勿凭直觉"修"）**：「不可再分」的兜底**恒按行序（y）**。
#    另一版实现让兜底**按当前轴**排（即 x 优先时按 `x0` 排），实测聚合指标更好看
#    （多栏被打断 6.5%、错序 6.7%），但那是因为它用 `x0` 做了个**廉价的分栏近似** ——
#    其收益**依赖同名栏内 `x0` 严格相等**，而 OCR 框边缘本就有 ±2px 抖动：
#    一旦抖动，同一栏的行会被按 `x0` 错序排开（`test_spanning_title_then_two_columns`
#    已用抖动锁住该缺陷）。即"更好的读数"建立在**不鲁棒的判据**之上 ⇒ 不采用。
#    若日后要拿回那部分收益，正确做法是**显式实现带容差的粗分栏**
#    （按 `x0` 分桶、桶内按 y 排），并在真实数据上重新验证 —— 而不是让兜底按 x 排序。
