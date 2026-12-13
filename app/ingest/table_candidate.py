"""表格候选 A（SLANet）：裁剪表格区 → 结构识别 → Markdown，供门禁与候选 B 比较。

**为什么不自己写网格**：`rapid_table.table_matcher.TableMatch` 已经做了「结构 token + 单元格框 +
OCR 行」的匹配与合并；本模块只补两件它没有的事：
① 把它的 HTML 展开成**规整矩阵**（处理 colspan/rowspan）；
② 用项目已有的 `table_struct.render_md_table` 出 Markdown（列数对齐、缺格补空）。

**门禁**（方案 §5.2）：字典序、短路、不做加权。任一硬条件不满足即回退候选 B。
⚠️ δ 未标定 ⇒ `decide()` 直接返回 "b"（宁可不用，不可负优化）。

**已知风险**（实现评审实测）：
- `dt_boxes` 必须 **N×4 `[x0,y0,x1,y1]`**，且四件各包一层 list；漏包会**静默只回 `'<html>'`**；
- `TableMatch` 内部 `min_iou=0.18` 等于无阈值 ⇒ 本模块只把**表格框内**的行交给它，降低误挂；
- 灰度/RGBA 输入会抛 `ValueError` ⇒ 入口统一转 BGR。
"""

from __future__ import annotations

import io
import logging
import threading
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Optional, Sequence

logger = logging.getLogger("app.ingest.table_candidate")

#: rowspan 延续格的占位符（与「真正的空单元格」区分，否则后续行会覆盖它）
_SPAN = "\x00"

_engine: Optional[object] = None
_engine_failed = False
_lock = threading.Lock()


@dataclass(frozen=True)
class CandidateA:
    """候选 A 的结果。``cols`` 用于门禁的列数比较。"""

    markdown: str
    score: float
    rows: int
    cols: int


def _get_engine():
    global _engine, _engine_failed
    if _engine is not None or _engine_failed:
        return _engine
    with _lock:
        if _engine is not None or _engine_failed:
            return _engine
        try:
            from rapid_table import RapidTable, RapidTableInput
            from rapid_table.utils.typings import ModelType

            _engine = RapidTable(
                RapidTableInput(model_type=ModelType.SLANETPLUS, engine_cfg={"intra_op_num_threads": 2})
            )
        except Exception as exc:  # noqa: BLE001
            _engine_failed = True
            logger.warning("表格候选 A 不可用（依赖/模型缺失）：%s", exc)
    return _engine


class _TableParser(HTMLParser):
    """HTML 表格 → 矩阵（处理 colspan/rowspan；只认 <tr>/<td>/<th>）。"""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[tuple[str, int, int]]] = []
        self._cell: list[str] = []
        self._span = (1, 1)
        self._in_cell = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self._in_cell = True
            self._cell = []
            d = dict(attrs)
            self._span = (_int(d.get("colspan")), _int(d.get("rowspan")))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._in_cell:
            text = " ".join("".join(self._cell).split())
            if self.rows:
                self.rows[-1].append((text, self._span[0], self._span[1]))
            self._in_cell = False

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell.append(data)


def _int(v: Optional[str]) -> int:
    try:
        return max(1, int(str(v)))
    except (TypeError, ValueError):
        return 1


def html_to_matrix(html: str) -> list[list[str]]:
    """HTML 表格 → 规整矩阵。rowspan 用空格占位（Markdown 无跨行概念）。"""
    p = _TableParser()
    p.feed(html or "")
    matrix: list[list[str]] = []
    for r, row in enumerate(p.rows):
        while len(matrix) <= r:
            matrix.append([])
        col = 0
        for text, cspan, rspan in row:
            while col < len(matrix[r]) and matrix[r][col] != "":
                col += 1
            for dc in range(cspan):
                for dr in range(rspan):
                    while len(matrix) <= r + dr:
                        matrix.append([])
                    target = matrix[r + dr]
                    while len(target) <= col + dc:
                        target.append("")
                    target[col + dc] = text if (dc == 0 and dr == 0) else _SPAN
            col += cspan
    width = max((len(x) for x in matrix), default=0)
    # 占位符（rowspan 的延续格）在 Markdown 里只能表现为空格
    return [[("" if c == _SPAN else c) for c in (x + [""] * (width - len(x)))] for x in matrix]


def run(png: bytes, rects: Sequence[Sequence[float]], box: Sequence[float],
        texts: Sequence[str]) -> Optional[CandidateA]:
    """在 ``box`` 指定的表格区上跑 SLANet。任何失败返回 ``None``（调用方回退候选 B）。"""
    engine = _get_engine()
    if engine is None or not png or not rects:
        return None
    try:
        import numpy as np
        from PIL import Image
        from rapid_table.table_matcher import TableMatch

        im = Image.open(io.BytesIO(png)).convert("RGB")
        x0, y0, x1, y1 = (int(round(v)) for v in box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(im.width, x1), min(im.height, y1)
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        crop = np.asarray(im.crop((x0, y0, x1, y1)))[:, :, ::-1]  # RGB → BGR（灰度会抛 ValueError）
        if crop.ndim != 3:
            return None
        structures, cell_bboxes = engine.table_structure([crop])
        if not structures:
            return None
        score = float(structures[0][1]) if len(structures[0]) > 1 else 0.0

        dt: list[list[float]] = []
        rec: list[list] = []
        for r, t in zip(rects, texts):
            cx, cy = (r[0] + r[2]) / 2 - x0, (r[1] + r[3]) / 2 - y0
            if 0 <= cx <= (x1 - x0) and 0 <= cy <= (y1 - y0):
                dt.append([float(r[0] - x0), float(r[1] - y0), float(r[2] - x0), float(r[3] - y0)])
                rec.append([t, 0.99])
        if not dt:
            return None
        html = TableMatch()(structures, cell_bboxes, [dt], [rec])[0]
        if not html or not isinstance(html, str):
            return None
        matrix = html_to_matrix(html)
        if not matrix:
            return None
        from .table_struct import render_md_table

        md = render_md_table(matrix)
        return CandidateA(markdown=md, score=score, rows=len(matrix), cols=len(matrix[0]))
    except Exception as exc:  # noqa: BLE001 — 候选 A 永远不得影响主链路
        logger.warning("表格候选 A 失败，回退候选 B：%s", exc)
        return None


def coverage(text: str, ocr_numbers: set[str]) -> float:
    """表格文本对 OCR 数字的多重集合覆盖率（两侧同分母，见方案 §5.2-③）。"""
    if not ocr_numbers:
        return 0.0
    got = {n for n in ocr_numbers if n in (text or "")}
    return len(got) / len(ocr_numbers)


def decide(
    a: Optional[CandidateA],
    b_text: Optional[str],
    ocr_numbers: set[str],
    *,
    delta: Optional[float] = None,
    gt_head_rows: Optional[int] = None,
    b_cols: Optional[int] = None,
) -> tuple[str, str]:
    """字典序门禁。返回 ``("a"|"b", 理由)``。**任一硬条件不满足即 "b"**。"""
    if a is None or not a.markdown:
        return "b", "候选 A 无结果"
    if delta is None:
        return "b", "δ 未标定（GATE_UNCALIBRATED）"
    if gt_head_rows is not None and a.rows and _head_rows(a.markdown) < gt_head_rows:
        return "b", f"多级表头不足（A {_head_rows(a.markdown)} < GT {gt_head_rows}）"
    if b_cols is not None and a.cols != b_cols:
        return "b", f"列数不一致（A {a.cols} ≠ B {b_cols}）"
    a_cov = coverage(a.markdown, ocr_numbers)
    b_cov = coverage(b_text or "", ocr_numbers)
    if a_cov - b_cov < delta:
        return "b", f"覆盖率不足（A {a_cov:.3f} − B {b_cov:.3f} < δ {delta:.3f}）"
    # 反幻觉上限：A 的数字 token 不得显著多于 OCR（防「把 OCR 行全塞进 HTML」）
    a_nums = _count_numbers(a.markdown)
    if a_nums > len(ocr_numbers) * 1.05:
        return "b", f"数字 token 超上限（A {a_nums} > OCR {len(ocr_numbers)}×1.05）"
    return "a", f"覆盖率更优（A {a_cov:.3f} vs B {b_cov:.3f}）"


def _head_rows(md: str) -> int:
    """Markdown 表格的表头行数：分隔行（``|---|``）之前的数据行。"""
    n = 0
    for line in md.splitlines():
        if set(line.replace("|", "").replace(" ", "")) <= {"-", ":"}:
            return n
        if line.strip().startswith("|"):
            n += 1
    return n


def _count_numbers(text: str) -> int:
    import re

    return len(re.findall(r"\d+(?:\.\d+)?", text or ""))
