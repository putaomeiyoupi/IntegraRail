"""版面检测（W0 预筛）：只回答「这页是什么形态」，**不改任何输出结构**。

用途：
1. 表格页识别 —— 供后续「表格页免重排」与 W4 区域路由使用；
2. 混合页识别 —— 现状 `structurize` 会把整页替换成一张表，混合页的正文会丢。

设计约束（见 `docs/PLAN_ingest_docparse_borrow_2026-12-07.md` §3、§6）：
- **懒加载 + 进程级单例**：模型 6.9MB，但 ONNX 会话不能每页新建；
- **永不抛**：检测失败只返回空元组并记 warning，调用方按「无版面信息」处理；
- **线程数钉死 2**：默认 -1 会吃满核，与 VLM 抢 CPU（`intra_op_num_threads`）；
- **只做分类，不做坐标换算**：返回的 box 是**原图像素空间**，与 OCR payload 的换算由调用方负责。
"""

from __future__ import annotations

import io
import logging
import threading
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger("app.ingest.layout_detect")

#: 类别归并：CDLA 10 类（含 `equation`，**无 `list`**，按 rapid_layout 实测钉死）
_TABLE_KINDS = frozenset({"table"})
_TEXT_KINDS = frozenset({"text", "title", "reference", "header", "footer"})
_FIGURE_KINDS = frozenset({"figure"})

#: 判定阈值 —— **开发期初值，n=4 张年鉴页 + 1 张票据**。
#: ⚠️ 改这些数必须先在 S0 语料（78 含表页 / 34 双栏页）上重标，并把新读数写进方案 §8。
TABLE_RATIO_TABLE = 0.45  # 表格页：表格面积占比下限
TEXT_RATIO_TABLE_MAX = 0.25  # 表格页：正文占比上限（超过即视为混合）
TABLE_RATIO_MIXED = 0.05  # 混合页：表格面积占比下限
TEXT_RATIO_MIXED = 0.10  # 混合页：正文面积占比下限
FIGURE_RATIO_FIGURE = 0.60  # 图页：图片面积占比下限


@dataclass(frozen=True)
class Region:
    """一个版面区域。``box`` 为 ``(x1, y1, x2, y2)``，**原图像素空间**。"""

    kind: str
    box: tuple[float, float, float, float]
    score: float


@dataclass(frozen=True)
class PageShape:
    """页面形态判定结果。"""

    kind: str  # table / mixed / text / figure / unknown
    table_ratio: float
    text_ratio: float
    figure_ratio: float
    n_regions: int


_engine: Optional[Any] = None
_engine_failed = False
_lock = threading.Lock()


def _get_engine() -> Optional[Any]:
    """懒加载单例。失败只记一次 warning，之后直接返回 None（不重试、不刷日志）。"""
    global _engine, _engine_failed
    if _engine is not None or _engine_failed:
        return _engine
    with _lock:
        if _engine is not None or _engine_failed:
            return _engine
        try:
            from rapid_layout import RapidLayout, RapidLayoutInput
            from rapid_layout.utils.typings import ModelType

            _engine = RapidLayout(
                RapidLayoutInput(
                    model_type=ModelType.PP_LAYOUT_CDLA,
                    engine_cfg={"intra_op_num_threads": 2},
                )
            )
        except Exception as exc:  # noqa: BLE001 — 缺依赖/缺模型都走这里，调用方必须能继续跑
            _engine_failed = True
            logger.warning("版面检测不可用，后续按「无版面信息」处理：%s", exc)
    return _engine


def detect(payload: bytes) -> tuple[Region, ...]:
    """检测一张图。任何异常都返回空元组（调用方不得据此中断清洗）。"""
    engine = _get_engine()
    if engine is None:
        return ()
    try:
        import numpy as np
        from PIL import Image

        arr = np.asarray(Image.open(io.BytesIO(payload)).convert("RGB"))
        out = engine(arr)
        boxes = list(getattr(out, "boxes", None) or [])
        names = list(getattr(out, "class_names", None) or [])
        scores = list(getattr(out, "scores", None) or [])
        if not (len(boxes) == len(names) == len(scores)):
            logger.warning(
                "版面输出长度不一致（boxes=%d names=%d scores=%d），丢弃",
                len(boxes),
                len(names),
                len(scores),
            )
            return ()
        regions = []
        for box, name, score in zip(boxes, names, scores):
            if len(box) < 4:
                continue
            regions.append(
                Region(
                    kind=str(name),
                    box=(float(box[0]), float(box[1]), float(box[2]), float(box[3])),
                    score=float(score),
                )
            )
        return tuple(regions)
    except Exception as exc:  # noqa: BLE001
        logger.warning("版面检测失败，按无版面信息处理：%s", exc)
        return ()


def classify(regions: tuple[Region, ...] | list[Region], width: int, height: int) -> PageShape:
    """按面积占比判定页面形态。纯函数，不依赖模型，可直接单测。"""
    total = float(max(1, width) * max(1, height))

    def ratio(kinds: frozenset[str]) -> float:
        area = 0.0
        for r in regions:
            if r.kind in kinds:
                x1, y1, x2, y2 = r.box
                area += max(0.0, x2 - x1) * max(0.0, y2 - y1)
        return min(1.0, area / total)

    table = ratio(_TABLE_KINDS)
    text = ratio(_TEXT_KINDS)
    figure = ratio(_FIGURE_KINDS)

    if table >= TABLE_RATIO_TABLE and text < TEXT_RATIO_TABLE_MAX:
        kind = "table"
    elif table >= TABLE_RATIO_MIXED and text >= TEXT_RATIO_MIXED:
        kind = "mixed"
    elif figure >= FIGURE_RATIO_FIGURE:
        kind = "figure"
    elif text > 0:
        kind = "text"
    else:
        kind = "unknown"

    return PageShape(
        kind=kind,
        table_ratio=table,
        text_ratio=text,
        figure_ratio=figure,
        n_regions=len(regions),
    )


def should_skip_reorder(shape: PageShape) -> bool:
    """表格页不做阅读顺序重排 —— **⚠️ 实验性，未经证实，勿在生产开启**。

    2026-12-08 在 78 个含表页上配对实测（同一份 OCR，两种顺序）：
    - 页级胜负 **39 : 39**（完全对半）；
    - 按 `kind == "table"` 判定只有 **62%** 命中（13 对 / 8 错）；
    - 扫表格面积阈值 0.30–0.70，最好也只有 **64%**（0.40，覆盖 25 页），基线 50%。

    ⇒ 「表格页免重排」这条假设**不成立**，故 `layout.regions` 缺省为关。
    保留本函数仅为后续用更可靠的判据（如单元格级顺序）重测，**不要**据此改默认值。
    """
    return shape.kind == "table"


def unload() -> bool:
    """丢掉引擎引用（下次调用自动重建）。返回是否真的卸了。

    复用 `image.unload_if_idle` 的**同一个空闲判据** —— 不另设计时器，
    避免"OCR 卸了、版面没卸"的两套生命周期。
    """
    global _engine
    with _lock:
        if _engine is None:
            return False
        _engine = None
        return True
