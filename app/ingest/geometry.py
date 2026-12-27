"""块级几何映射（`F5b`）：把「清洗后的块」锚回「OCR 源行」⇒ 给出**归一化坐标**。

## 为什么需要它，以及为什么长这样

几何信息（逐行检测框）在 OCR 层就有：`image.OcrResult.rects` 与 `lines` **严格逐行对齐**
（错位即整体丢弃，见 `image._recognize_rich` 的对齐护栏）。但它到不了块：
`extract_text` 把逐页文本拼成**一个字符串**，之后 `clean_text(str)` → `chunk_text(str)`
全是**纯字符串通道**（`Chunk` 只有 seq/content/chars/tokens/heading_path）。

⇒ 两条路：**改造 clean/chunk 走「带坐标的块序列」**（动两条核心链路），
或**事后锚定**（本模块）。实测选了后者（`scripts/eval_bbox_anchor_feasibility.py`，
100 张真实手机拍摄票据）：在「可判定」的块里命中率 **99.1%**、跨度比 p50=1.0。

## 判据纪律（"宁可缺席不可猜错"，同 T3）

不满足任一条 ⇒ **返回 None**（调用方就什么都不写；**不写"大概位置"**）：

1. **只能对上「可判定」的块** —— 块内全是 1–3 字短行（票据里的 `男`/`保`/`NO`）时
   短行天然多义，**无法判定**（实测占 20.8%）⇒ 放弃；
2. **覆盖率** ≥ ``MIN_COVERAGE``：锚上的有效行占比太低说明只是"碰巧对上几个字"；
3. **跨度比** `span / 锚上行数` ≤ ``MAX_SPAN_RATIO``：锚点散落在相隔很远的区域 = 错锚；
4. **必须落在同一页**：跨页的并集在单页坐标系里**没有意义** ⇒ 放弃（不硬拉框）。

## 三处实测坑（都是"看起来对、其实错"）

- **chunker 合成行必须排除**：`chunk.py` 会给每块加一行面包屑 `【…】`，原文里**没有**这一行
  （实测 441/544 块含）⇒ 拿它去要求"锚回原文"必然失败、会把整块判废。
- **必须容错匹配，不能只认完全相等**：`clean.rejoin_split_headings` 与切块的小段合并会把
  **多个源行拼成一行** ⇒ 块里的行是"以某源行为前缀"。只认相等时实测 53.5%，容错后 78.5%。
- **归一化要用「引擎看到的画布尺寸」**：OCR 前会按 `max_side` 缩放（`image._prepare_payload`），
  检测框在**缩放后**的空间里 ⇒ 记录 `OcrResult.width/height`（缩放后的尺寸）才能算出正确比例。
  尺寸未知（Pillow 缺失等）⇒ 放弃，不猜。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Tuple, cast, Any, Optional, Sequence

#: 归一化用：去掉全部空白（OCR 常把「金 额」拆开）
_ALL_WS = re.compile(r"\s+")
#: chunker **合成**的面包屑行（`chunk.py` 的 `content = f"【{breadcrumb}】\n{blk}"`）—— 非原文
_SYNTHETIC_LINE = re.compile(r"^【[^】]*】$")
#: 参与覆盖率统计的最短归一化长度（`男`/`保`/`NO` 这类短行匹配上也不作数）
_MIN_LINE = 4
#: 「互为前缀」容错匹配要求的最短长度（太短会大量误配）
_MIN_PREFIX = 8
#: 覆盖率下限
MIN_COVERAGE = 0.6
#: 跨度比上限
MAX_SPAN_RATIO = 2.5


@dataclass(frozen=True)
class PageGeom:
    """一页的几何：逐行文本 + 逐行外接矩形 + **该框所在坐标系的画布尺寸**。

    ``page`` 为 **1 基**页号（单图 = 1；扫描件 PDF 按渲染顺序递增）。
    ``rects`` 与 ``lines`` 严格逐行对齐（上游已保证；不等长时本模块直接放弃该页）。
    """
    page: int
    lines: tuple[str, ...]
    rects: tuple[tuple[float, float, float, float], ...]
    width: Optional[int] = None
    height: Optional[int] = None
    #: payload 相对原图的缩放比（W2，2026-12-08）。1.0 = 未缩放。
    #: ⚠️ `rects` 在 payload 空间；要映射回**原图**（PDF 2× 渲染 / 相机原图）时乘它。
    payload_scale: float = 1.0

    @property
    def usable(self) -> bool:
        """能否参与映射：要有**等长**的坐标，且**画布尺寸已知**（否则无法归一化）。"""
        return (
            bool(self.lines)
            and len(self.lines) == len(self.rects)
            and bool(self.width)
            and bool(self.height)
        )


@dataclass(frozen=True)
class ChunkGeom:
    """一个块的定位结果（**归一化**坐标，0–1，左上为原点）。"""
    bbox: tuple[float, float, float, float]
    page: int
    #: 锚上的有效行占「可判定行」的比例（判据与诊断用）
    coverage: float
    #: 跨度比（= 源行跨度 / 锚上行数；1.0 表示在原文里连续）
    span_ratio: float

    def as_meta(self) -> dict[str, Any]:
        """写进 `meta_json` 的形态 —— ⚠️ 键名是**对外契约**（`chunk.parse_geom_meta` 是读取侧唯一解析处）。"""
        return {
            "bbox": [round(v, 4) for v in self.bbox],
            "page": self.page,
        }


def collect(sink: Optional[list], page: int, ocr: Any) -> None:
    """把一次 OCR 的几何收进 ``sink``（``sink is None`` ⇒ 什么都不做，与 `notes` 同一约定）。

    ``ocr`` = `image.OcrResult`（只读 ``lines`` / ``rects`` / ``width`` / ``height``）。
    ``usable`` 为假的页**照样收集**（调用方/测试可见"这页本来就没坐标"），
    映射时会被 `locate` 跳过。
    """
    if sink is None:
        return
    sink.append(PageGeom(
        page=page,
        lines=tuple(getattr(ocr, "lines", ()) or ()),
        rects=tuple(
            cast("Tuple[float, float, float, float]", tuple(map(float, r)))
            for r in (getattr(ocr, "rects", ()) or ())
        ),
        width=getattr(ocr, "width", None),
        height=getattr(ocr, "height", None),
        payload_scale=float(getattr(ocr, "payload_scale", 1.0) or 1.0),
    ))


def collect_from_text(sink: Optional[list], page: int, ocr: Any, text: Optional[str]) -> None:
    """按**最终页文本**收集几何（R-0345）：混合页走路由后，`text != ocr.text`，旧的
    `collect()` 只能存 OCR 原文行，导致块内容对不上、前端没有高亮框。

    做法：
    - 正文行：按**多重集合**顺序消耗 OCR 的 (行, 框)（同一行出现多次也不会串位）；
    - 表格块内的行（Markdown 行 / 分隔行）：统一用**表格区的外接框**（`ocr.regions` 里 `table` 的并集）；
    - 两者都没有的行（理论上不该有）：**丢弃** —— 宁可没有框，也不给错框。

    ``sink is None`` ⇒ 什么都不做（与 `collect` 同一约定）。
    """
    if sink is None:
        return
    from collections import defaultdict, deque

    buckets: dict[str, deque] = defaultdict(deque)
    for line, rect in zip(
        (getattr(ocr, "lines", ()) or ()), (getattr(ocr, "rects", ()) or ())
    ):
        buckets[line].append(rect)
    table_box = _table_bbox(getattr(ocr, "regions", ()) or ())

    out_lines: list[str] = []
    out_rects: list[tuple[float, float, float, float]] = []
    for line in (text or "").splitlines():
        rect = buckets[line].popleft() if buckets[line] else table_box
        if rect is None:
            continue
        out_lines.append(line)
        out_rects.append((float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])))
    sink.append(PageGeom(
        page=page,
        lines=tuple(out_lines),
        rects=tuple(out_rects),
        width=getattr(ocr, "width", None),
        height=getattr(ocr, "height", None),
        payload_scale=float(getattr(ocr, "payload_scale", 1.0) or 1.0),
    ))


def _table_bbox(regions) -> Optional[tuple[float, float, float, float]]:
    """所有 `table` 区域的外接框；没有则 ``None``。"""
    boxes = [r.box for r in regions if getattr(r, "kind", "") == "table"]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def norm(text: str) -> str:
    return _ALL_WS.sub("", text or "")


def content_lines(content: str) -> list[str]:
    """块正文的**可锚定行**：剔除空行与 chunker 合成行（见模块说明）。"""
    out: list[str] = []
    for ln in (content or "").split("\n"):
        t = ln.strip()
        if t and not _SYNTHETIC_LINE.match(t):
            out.append(ln)
    return out


def _matchable(a: str, b: str) -> bool:
    """两行是否**可认为对应**：完全相等，或长度 ≥ ``_MIN_PREFIX`` 且互为前缀（容纳"合并行"）。"""
    if not a or not b:
        return False
    if a == b:
        return True
    return len(a) >= _MIN_PREFIX and len(b) >= _MIN_PREFIX and (
        a.startswith(b) or b.startswith(a)
    )


def _align_full(content: str, src_lines: Sequence[str]) -> tuple[list[int], str, float]:
    """``align`` 的内部实现：额外返回真实覆盖率 ``matched / len(eff)``（B2-05）。"""
    a = [norm(ln) for ln in content_lines(content)]
    eff = [i for i, t in enumerate(a) if len(t) >= _MIN_LINE]
    if not eff:
        return [], "short_only", 0.0
    b = [norm(s) for s in src_lines]
    j = 0
    mapped: list[int] = []
    matched = 0
    for i, t in enumerate(a):
        if not t:
            continue
        k = j
        while k < len(b) and not _matchable(t, b[k]):
            k += 1
        if k >= len(b):
            continue                       # 这一行允许缺席（被改写 / 被合并）
        mapped.append(k)
        j = k + 1
        if i in eff:
            matched += 1
    if not mapped or not matched:
        return [], "no_anchor", 0.0
    ratio = matched / len(eff)
    span_ratio = (max(mapped) - min(mapped) + 1) / len(mapped)
    if ratio < MIN_COVERAGE:
        return mapped, "low_coverage", ratio
    if span_ratio > MAX_SPAN_RATIO:
        return mapped, "span_too_wide", ratio
    return mapped, "ok", ratio


def align(content: str, src_lines: Sequence[str]) -> tuple[list[int], str]:
    """把块内每一行**贪心单调**锚到 ``src_lines`` 的下标（允许行缺席）。

    返回 ``(下标列表, 判定)``；判定 ∈ ``ok`` / ``short_only`` / ``no_anchor`` /
    ``low_coverage`` / ``span_too_wide``。**判定不是 ``ok`` 就不要用它的下标**。
    """
    mapped, verdict, _ratio = _align_full(content, src_lines)
    return mapped, verdict


def locate(content: str, pages: Sequence[PageGeom]) -> Optional[ChunkGeom]:
    """块内容 → **归一化坐标**；判据不满足 ⇒ ``None``（不猜）。

    只对**可用页**（有等长坐标 + 画布尺寸已知）做映射；命中行**必须同页**。
    """
    for pg in pages:
        if not pg.usable:
            continue
        idx, verdict, matched_ratio = _align_full(content, pg.lines)
        if verdict != "ok":
            continue
        xs0 = [pg.rects[i][0] for i in idx]
        ys0 = [pg.rects[i][1] for i in idx]
        xs1 = [pg.rects[i][2] for i in idx]
        ys1 = [pg.rects[i][3] for i in idx]
        # R-0320：pypdfium2 的 width/height 标注是 int|None
        w, h = float(pg.width or 0), float(pg.height or 0)
        # 夹紧到 [0,1]：引擎偶发越界框（实测有）不该让前端算出画外的框
        clamp = lambda v: min(1.0, max(0.0, v))
        bbox = (clamp(min(xs0) / w), clamp(min(ys0) / h),
                clamp(max(xs1) / w), clamp(max(ys1) / h))
        # B2-05：覆盖率直接取 align 判定的同一分子/分母（旧实现拿源行下标与块内行下标错位取交集）
        cov = matched_ratio
        span_ratio = (max(idx) - min(idx) + 1) / len(idx)
        return ChunkGeom(bbox=bbox, page=pg.page, coverage=cov, span_ratio=span_ratio)
    return None
