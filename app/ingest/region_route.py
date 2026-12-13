"""区域路由（W4）：把一页的 OCR 行按**版面区域**分开，让表格只吃表格、正文不再被整页替换。

**解决什么**：现状 `table_struct.structurize` 成功后会**替换整页文本**（`extract._maybe_struct_table`），
于是「一页里既有条款正文又有附表」的混合页，正文会被整页丢成一张表。

**做法**：只用已有信息做**归属**，不重跑 OCR、不改识别结果：
- 输入 = `OcrResult.regions`（payload 空间）+ `lines` / `rects`（同空间、逐行对齐）；
- 输出 = 一份 `RoutePlan`：表格区内的行、区外的行、未归属行。

**三条不变量**（对应方案 §5.1-①，缺一条就会静默丢文本）：
1. **全函数性**：每行落在且仅落在一处（某区域 / `unanchored`）；
2. **洗牌确定性**：同一组行打乱输入顺序，每行的归属不变（归属只依赖几何，不依赖下标）；
3. **优先级**：一行同时落在 `table` 与 `figure` 框内 ⇒ 归 `table`（表格常被整页扫描成 figure）。

⚠️ 本模块**纯函数、无 IO、不加载模型**；是否启用由调用方决定（`layout.regions` 开关）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from . import layout_detect as ld

#: 归属优先级：数值越小越优先。`table` 必须先于 `figure`（见不变量 3）。
_PRIORITY = {"table": 0, "figure": 1}

#: 判定「行属于某框」的判据：行**中心点**落在框内。
#: 为什么用中心点而不是相交面积：单元格文字常贴着框边，面积法会把边界行判给相邻框。
_CENTER_ONLY = True


@dataclass(frozen=True)
class RoutePlan:
    """一页的路由结果。索引均指向**原始 `lines` 下标**，保持可追溯。"""

    table_idx: tuple[int, ...]
    text_idx: tuple[int, ...]
    unanchored_idx: tuple[int, ...]
    #: 按**表格区域**分组的下标（R-0344）：多表页每张表一组，组内顺序 = 原始行序。
    #: 空元组 = 未分组（旧构造点）；`table_idx` 恒等于各组的并集，便于旧代码沿用。
    tables: tuple[tuple[int, ...], ...] = ()

    @property
    def is_mixed(self) -> bool:
        """既有表格行、又有区外正文行 ⇒ 才值得走「分区」路径。"""
        return bool(self.table_idx) and bool(self.text_idx)

    @property
    def total(self) -> int:
        return len(self.table_idx) + len(self.text_idx) + len(self.unanchored_idx)


def _center(rect: Sequence[float]) -> tuple[float, float]:
    return (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0


def _inside(px: float, py: float, box: Sequence[float]) -> bool:
    return box[0] <= px <= box[2] and box[1] <= py <= box[3]


def plan(regions: Sequence[ld.Region], rects: Sequence[Sequence[float]]) -> Optional[RoutePlan]:
    """按区域归属。``regions`` 为空 ⇒ ``None``（未检测 = 不路由，保持现状）。

    ⚠️ 不做「整页单块」特判：那是 `layout_detect.classify` 的事，本函数只管归属。
    """
    if not regions or not rects:
        return None
    # 只保留有优先级的类别；其余（text/title/…）视为「正文区」，不影响归属判定
    boxes = [(r.kind, r.box) for r in regions if r.kind in _PRIORITY]
    table_idx: list[int] = []
    text_idx: list[int] = []
    unanchored: list[int] = []
    #: 表格区域序号 → 落在该区内的行下标（R-0344：多表页要按区域分组）
    groups: dict[int, list[int]] = {}
    for i, rect in enumerate(rects):
        px, py = _center(rect)
        hit: Optional[tuple[str, int]] = None
        for ri, (kind, box) in enumerate(boxes):
            if _inside(px, py, box) and (hit is None or _PRIORITY[kind] < _PRIORITY[hit[0]]):
                hit = (kind, ri)
        if hit is not None and hit[0] == "table":
            table_idx.append(i)
            groups.setdefault(hit[1], []).append(i)
        elif hit is not None and hit[0] == "figure":
            # figure 区内的文字不进表格，也不算「正文」——归 unanchored，避免污染表格数值
            unanchored.append(i)
        else:
            text_idx.append(i)
    # 组按**区域出现顺序**排列（版面框自带的 y 序即文档序，比行序更稳）
    tables = tuple(tuple(v) for _, v in sorted(groups.items()))
    return RoutePlan(tuple(table_idx), tuple(text_idx), tuple(unanchored), tables)


def subset(ocr, idx: Sequence[int], *, offset: Optional[tuple[float, float]] = None,
           size: Optional[tuple[int, int]] = None):
    """按索引取子集，返回**新的 `OcrResult`**（只留给定行，坐标/画布/比例原样带过去）。

    为什么不用切片：`lines/scores/rects` 是**三路逐行对齐**的，任何一处漏切都会错位；
    这里统一用同一组下标，并在长度不一致时**退化为空**（宁可没有，不可错位）。

    ``offset`` / ``size``（R-0344）：把坐标平移到**裁剪图**空间并替换画布尺寸 ——
    多表页逐表裁剪后，结构化只该看到那一张表，坐标也必须跟着走。
    """
    from .image import OcrResult  # 延迟导入：避免 image ↔ region_route 的循环

    lines = tuple(ocr.lines[i] for i in idx)
    scores = tuple(ocr.scores[i] for i in idx) if len(ocr.scores) == len(ocr.lines) else ()
    rects: tuple[tuple[float, float, float, float], ...] = ()
    if len(ocr.rects) == len(ocr.lines):
        dx, dy = offset or (0.0, 0.0)
        rects = tuple(
            (ocr.rects[i][0] - dx, ocr.rects[i][1] - dy,
             ocr.rects[i][2] - dx, ocr.rects[i][3] - dy)
            for i in idx
        )
    width, height = (size if size else (ocr.width, ocr.height))
    return OcrResult(
        lines=lines,
        scores=scores,
        rects=rects,
        width=width,
        height=height,
        regions=ocr.regions,
        payload_scale=ocr.payload_scale,
    )
