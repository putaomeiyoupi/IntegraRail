"""表格结构化：把「图片里的表格」变成**行列可读的 Markdown 表格**（2026-09-20，S2）。

# 为什么需要它

OCR 遇到表格页时输出的是"**一格一行**"的碎片（实测 1984 年鉴 II—256 = 295 行）。
数字一个没丢、检索也搜得到，但**行列关系全丢** ⇒ 「哪个数字属于哪个科目」无从得知，
知识库问答拿到的是一堆无意义的数字。**结构只存在于位置里，而文本丢掉了位置。**

# 做法：两版取长补短（依据 = 2026-09-20 的真实件实测）

| 来源 | 提供什么 | 单独使用的问题 |
|---|---|---|
| **VLM** | **结构** —— 多级表头、行列关系、文本格（行业名等） | 数值会读错：逐格 **95.8%**，漏的**全是带小数的金额** |
| **OCR**（检测框坐标） | **数值** —— 对金标准 368 个数 **100% 命中** | 无结构（碎片） |

⇒ **VLM 给骨架、OCR 给数值**：合成后逐格 **100%** 且多级表头完整（实测；纯 VLM 只有 95.8%）。

# 一个关键简化（别过度设计）

**VLM 表格里的数字格顺序 == OCR 带里的数字顺序**（两边都是"从左到右"）⇒
两者**按顺序一一对应**即可，**不需要列聚类**。只在「两边数量一致」时才替换 ——
数量不一致说明行结构不同源，**宁可保留 VLM 原值也不冒险错位**（错位比读错更糟：
会把 A 科目的金额安到 B 科目上，静默且看不出来）。

# 护栏（任一不满足即**放弃**，回落原文本 —— 绝不输出半成品）

1. VLM 没输出 Markdown 表格（回 `NOTABLE` 或压根没有 `|` 行）；
2. OCR 未提供 `rects`（没有坐标就无从校正数值）；
3. VLM 表格有效行不足 3 行。

⚠️ **纯函数、只读**：不落库、不改配置（持久化由调用方 `pipeline` 决定）。
"""
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx2 as httpx

from ..config import settings
from . import image as image_mod
from . import params as params_mod  # 配置注册表（D28/P4：默认值真源）
from . import transcribe as transcribe_mod
from .ai_service import as_bool, pick, read_kv

logger = logging.getLogger("app.ingest.table_struct")

#: 表格专用 prompt。⚠️ 三条要点都有实测依据，勿随意改动：
#: ① **多级表头分多行输出**（合并单元格在 Markdown 里无处安放，摊成多行是唯一可解析形态）；
#: ② **看不清的留空，不用占位符号** —— F7 实测过：要求"用 □ 占位"会让 VLM 在空白处
#:    无限填 □ 直到 token 上限，把后面能读清的内容全丢光（崩塌率 18%）；表格上空单元格更多，
#:    沿用该措辞必然踩同一个坑；
#: ③ **无表格时回 `NOTABLE`** —— 给调用方一个明确的"没表格"信号，而不是靠"输出里没有竖线"猜。
PROMPT = (
    "请把这张图片里的表格**只**输出为 Markdown 表格。\n"
    "要求：\n"
    "1. 保留**多级表头**：合并单元格按层级拆成多行输出，该行缺失的列留空；\n"
    "2. **逐字照抄**单元格内容，不要改写、不要翻译、不要总结、不要补充单位外的文字；\n"
    "3. 看不清或空白的单元格**留空**，不要猜测，也**不要**用任何符号占位；\n"
    "4. 只输出表格本身，不要任何前言、后语或说明；\n"
    "5. 若图中**没有表格**，只回复一个词：NOTABLE"
)

#: 回绝标记（prompt 第 5 条）
NO_TABLE_MARK = "NOTABLE"

_RETRY_ATTEMPTS = 2
_RETRY_BASE_SECONDS = 1.0


class TableStructError(Exception):
    """VLM 调用失败（配置错 / 服务不可达 / 超时）。调用方应兜成"未结构化"。"""


@dataclass(frozen=True)
class TableOutcome:
    """结构化结果。``text is None`` ⇒ **未结构化**，调用方必须原样保留 OCR 文本。"""

    #: Markdown 表格文本；None = 未结构化
    text: Optional[str] = None
    #: 未结构化的原因（供日志/排查）
    reason: Optional[str] = None
    #: 被 OCR 数值校正过的单元格数（仅统计**值发生变化**的格）
    replaced: int = 0
    #: VLM 表格的数据行数（诊断用）
    vlm_rows: int = 0
    #: **真失败**（⭐ 2026-09-20）：``True`` = 这次没做成是**环境/服务的问题**
    #: （VLM 调用失败 / 抛异常），而**不是**「本页本来就没有表格」这类正常判定。
    #: 只有它为 True 时才该上报给用户（见 `app/ingest/notes.py`）——
    #: 「VLM 判定图中无表格」「行数不足」属**正常不适用**，报出来只会变成噪声。
    #: ⚠️ 「OCR 未提供检测框坐标」**也不算**真失败：根因在 OCR 侧，
    #: 由 `image.OcrResult.note` 单独上报，此处再报一次就是同一个问题的两条噪声。
    failed: bool = False

    @property
    def applied(self) -> bool:
        return self.text is not None


# ------------------------------------------------------------------ 解析

#: Markdown 表格行（首尾都有竖线）
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
#: 分隔行 `| --- | :---: |`
_SEP_ROW_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")
#: 「像数值的格子」——与 `chunk.py` 的同名判据保持一致的语义（见那里的说明）
_NUM_CELL_RE = re.compile(r"^[-—–−]?\s*[¥$￥]?\s*[\d,]+(?:\.\d+)?\s*%?$")


def is_num_cell(cell: str) -> bool:
    c = (cell or "").strip()
    return bool(c) and bool(_NUM_CELL_RE.match(c))


def parse_md_table(md: str) -> list[list[str]]:
    """把 Markdown 表格解析成**单元格矩阵**（含表头行，已剔除分隔行）。"""
    rows: list[list[str]] = []
    for line in (md or "").splitlines():
        s = line.strip()
        if not _TABLE_ROW_RE.match(s):
            continue
        if _SEP_ROW_RE.match(s):
            continue
        rows.append([c.strip() for c in s.strip("|").split("|")])
    return rows


def render_md_table(rows: list[list[str]]) -> str:
    """单元格矩阵 → Markdown（列数取最大行，不足处补空，保证渲染成规整表格）。"""
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    out: list[str] = []
    for i, r in enumerate(rows):
        cells = list(r) + [""] * (width - len(r))
        out.append("| " + " | ".join(cells) + " |")
        if i == 0:
            out.append("| " + " | ".join(["---"] * width) + " |")
    return "\n".join(out)


# ------------------------------------------------------------------ 数值对齐

def _ocr_number_rows(ocr: image_mod.OcrResult) -> list[list[str]]:
    """OCR 结果 → **按行分组的数字列表**（行 = 同一视觉带，行内按 x 从左到右）。

    ⚠️ 只取"整格是数字"的行 —— 与 VLM 侧 `is_num_cell` 同口径，否则两侧数量对不上。
    """
    lines, rects = ocr.lines, ocr.rects
    if not rects or len(rects) != len(lines):
        return []
    cells: list[tuple[str, float, float]] = []
    for text, rect in zip(lines, rects):
        if not is_num_cell(text):
            continue
        x0, y0, x1, y1 = rect
        cells.append((text.replace(",", "").strip(), (x0 + x1) / 2, (y0 + y1) / 2))
    if not cells:
        return []
    heights = sorted((r[3] - r[1]) for r in rects)
    tol = max(heights[len(heights) // 2] * 0.5, 5.0)
    cells.sort(key=lambda c: c[2])
    bands: list[list[tuple[str, float, float]]] = []
    for c in cells:
        if bands and c[2] - bands[-1][-1][2] <= tol:
            bands[-1].append(c)
        else:
            bands.append([c])
    return [[v for v, _x, _y in sorted(b, key=lambda t: t[1])] for b in bands]


def _vlm_number_rows(rows: list[list[str]]) -> list[tuple[int, list[str]]]:
    """VLM 表格 → ``[(行号, 该行数字格列表), …]``，并**保留原行号**供回填。"""
    out: list[tuple[int, list[str]]] = []
    for i, r in enumerate(rows):
        nums = [c.replace(",", "").strip() for c in r if is_num_cell(c)]
        if nums:
            out.append((i, nums))
    return out


def _replace_pairs(vlm_nums: list[str], ocr_nums: list[str]) -> list[tuple[int, str]]:
    """对齐两串数字，给出**可安全替换**的位置 → ``[(vlm 下标, OCR 值), …]``。

    用 `SequenceMatcher` 找 `replace` 段，**只在两段等长时**逐位替换。
    ⚠️ 为什么必须等长才换（而不是"按序硬配"）：数字序列的错位**看不出来** ——
    把 A 科目的金额填进 B 科目，输出依然是张格式正确的表，只是数据错了，
    且**永远不会报错**。等长才换是"宁可少修，不可错修"。
    ⚠️ 为什么按**数字序列**而不是**整行**对齐（第一版就是整行、实测 `replaced=0`）：
    VLM 常在某行多读/少读一个格 ⇒ 整行数量不等 ⇒ 整行都被跳过 ⇒ **校正完全失效**
    （实测右页 30 行里 0 格被修，而它恰恰是 VLM 漏值的那一页）。序列级对齐能把
    "只有个别数字不同"的情形救回来。
    """
    import difflib

    if not vlm_nums or not ocr_nums:
        return []
    sm = difflib.SequenceMatcher(None, vlm_nums, ocr_nums, autojunk=False)
    pairs: list[tuple[int, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace" and (i2 - i1) == (j2 - j1):
            for k in range(i2 - i1):
                pairs.append((i1 + k, ocr_nums[j1 + k]))
    return pairs


def merge_rows(vlm_rows: list[list[str]], ocr_rows: list[list[str]]
               ) -> tuple[list[list[str]], int]:
    """**用 OCR 数值校正 VLM 表格**：结构与文本格取自 VLM，数字以 OCR 为准。

    行对齐：两边都只取"含数字的行"，**按顺序一一对应**（两边都是左→右）。
    行内对齐：见 `_replace_pairs`（序列级、等长才换）。

    返回 ``(新矩阵, 被改写的格子数)``。
    """
    targets = _vlm_number_rows(vlm_rows)
    merged = [list(r) for r in vlm_rows]
    replaced = 0
    if not targets or not ocr_rows:
        return merged, 0
    for (row_idx, vlm_nums), ocr_nums in zip(targets, ocr_rows):
        row = merged[row_idx]
        slots = [k for k, c in enumerate(row) if is_num_cell(c)]
        if len(slots) == len(row) and ocr_nums and len(ocr_nums) != len(vlm_nums):
            # 整行都是数字格（**纯数字行**：续表/无行标签的表）且两侧数量不符
            # ⇒ VLM 在这行**漏读或多读**了（实测实例：VLM 9 格 vs OCR 10 格，漏了 `3328`）。
            # 纯数字行没有文本格会丢，且 OCR 数值实测 100% ⇒ **整行以 OCR 为准**。
            # ⚠️ 只在 `len(slots) == len(row)`（无文本格）时这么做 —— 有行标签的行不能整行替换，
            #    否则会把"行业名/年份"一起丢掉（那才是表里最值钱的部分）。
            merged[row_idx] = list(ocr_nums)
            replaced += abs(len(ocr_nums) - len(vlm_nums))
            continue
        pairs = _replace_pairs(vlm_nums, ocr_nums)
        if not pairs:
            continue
        for num_idx, want in pairs:
            if num_idx >= len(slots):
                continue
            k = slots[num_idx]
            if row[k].replace(",", "").strip() != want:
                row[k] = want
                replaced += 1
    return merged, replaced


# ------------------------------------------------------------------ VLM 调用

def _call_vlm(prompt: str, cfg: transcribe_mod.TranscribeConfig, payload: bytes) -> str:
    """调 VLM（复用 `transcribe` 的连接配置与重试策略）。

    ⚠️ 为什么自带一份而不复用 `transcribe._call_vlm`：那一个把 `PROMPT` **写死在函数里**
    （转写用的"逐字转录"指令），表格要的是另一套指令。连接参数仍取同一份配置 ⇒ 运维只有一个地方要配。
    """
    b64 = base64.b64encode(payload).decode("ascii")
    body = {
        "model": cfg.model,
        "max_tokens": cfg.max_tokens,
        "temperature": 0.0,           # 抄表，不要发挥
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
    }
    last_err: Exception | None = None
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            with httpx.Client(timeout=cfg.timeout, follow_redirects=True) as client:
                resp = client.post(cfg.chat_url, json=body,
                                   headers=transcribe_mod.build_headers(cfg.api_key))
            if resp.status_code >= 400:
                raise TableStructError(
                    f"VLM 服务返回 {resp.status_code}：{(resp.text or '')[:200]}")
            choices = (resp.json().get("choices") or [])
            if not choices:
                raise TableStructError("VLM 响应缺少 choices")
            return ((choices[0].get("message") or {}).get("content") or "").strip()
        except TableStructError:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as e:
            last_err = e
            if attempt < _RETRY_ATTEMPTS - 1:
                logger.warning("表格结构化 VLM 调用失败（第 %d/%d 次）：%s",
                               attempt + 1, _RETRY_ATTEMPTS, e)
    raise TableStructError(f"VLM 调用失败（已重试 {_RETRY_ATTEMPTS} 次）：{last_err}")


# ------------------------------------------------------------------ 主入口

def structurize(png: bytes, ocr: image_mod.OcrResult,
                cfg: transcribe_mod.TranscribeConfig,
                *, max_side: Optional[int] = None) -> TableOutcome:
    """图片 + OCR 结果 → **结构化 Markdown 表格**（失败一律回落，绝不抛异常给调用方）。

    ``max_side`` 缺省取 `transcribe.VLM_MAX_SIDE`（与 VLM 转写同一口径，见那里的实测）。
    """
    try:
        if not ocr.rects:
            return TableOutcome(reason="OCR 未提供检测框坐标（无法校正数值）")
        if len(ocr.rects) != len(ocr.lines):
            return TableOutcome(reason="检测框与文本行数不一致（坐标不可信）")
        if not png:
            return TableOutcome(reason="空图片数据")
        payload = image_mod.prepare_for_engine(
            png, max_side if max_side is not None else transcribe_mod.VLM_MAX_SIDE)
        if not payload:
            return TableOutcome(reason="图片预处理失败")
        md = _call_vlm(PROMPT, cfg, payload)
        if not md or NO_TABLE_MARK in md.upper():
            return TableOutcome(reason="VLM 判定图中无表格")
        rows = parse_md_table(md)
        # 至少「表头 + 1 个数据行」才值得结构化（解析后分隔行已被剔除）。
        # ⚠️ 门槛定高了会误杀"只有一行数据的表"（如单据上的单行明细）—— 实测用例即栽在这。
        if len(rows) < 2:
            return TableOutcome(reason=f"VLM 未输出可用表格（仅 {len(rows)} 行）")
        ocr_rows = _ocr_number_rows(ocr)
        merged, replaced = merge_rows(rows, ocr_rows)
        text = render_md_table(merged)
        if not text.strip():
            return TableOutcome(reason="结构化结果为空")
        logger.info("表格结构化完成：%d 行 × 最多 %d 列，用 OCR 校正 %d 格",
                    len(merged), max(len(r) for r in merged), replaced)
        return TableOutcome(text=text, replaced=replaced, vlm_rows=len(rows))
    except TableStructError as e:
        logger.warning("表格结构化放弃（VLM 调用失败）：%s", e)
        return TableOutcome(reason=f"调用失败：{e}", failed=True)
    except Exception as e:  # noqa: BLE001  结构化是增强项，失败绝不阻断抽取
        logger.warning("表格结构化异常：%s", e)
        return TableOutcome(reason=f"异常：{type(e).__name__}", failed=True)


# ------------------------------------------------------------------ 配置（S3）

#: DB 配置键（点分命名空间，与 `vision.*` / `transcribe.*` 同族，勿硬编码字符串）
K_TABLE_ENABLED = "table.enabled"
#: 候选选择（W3）：``b`` = 只用 VLM（现状）；``a`` = 只用 SLANet；``auto`` = 门禁比较后择优。
#: ⚠️ 缺省 ``b`` —— 门禁的 δ 尚未标定，``auto`` 在未标定时会**恒选 b**（见 `table_candidate.decide`）。
K_TABLE_CANDIDATE = "table.candidate"
#: 覆盖率门禁的 δ（W3）。**空 = 未标定** ⇒ `auto` 强制回退 ``b``，不得取默认值蒙混。
K_TABLE_DELTA = "table.delta"
#: 该键的内置默认（**真源 = 注册表**；此处转成 `pick` 惯用的 "0"/"1" 字符串）
_TABLE_ENABLED_DEFAULT = "1" if params_mod.default_of(K_TABLE_ENABLED) else "0"


@dataclass(frozen=True)
class TableConfig:
    """解析后的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。

    ⚠️ **VLM 连接参数刻意不在这里**：直接复用 `transcribe` 的那份配置 ——
    两者打的是**同一台 VLM 服务**，让运维配两处只会产生"改了 A 没改 B"的静默不一致。
    """

    enabled: bool
    #: VLM 连接配置（复用 `transcribe.*`）
    vlm: transcribe_mod.TranscribeConfig
    #: 候选选择：``b``（默认）/ ``a`` / ``auto``（W3）
    candidate: str = "b"
    #: 覆盖率门禁 δ；``None`` = 未标定 ⇒ ``auto`` 恒回退 ``b``
    delta: Optional[float] = None
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def db_overridden(self) -> tuple[str, ...]:
        return tuple(k for k, v in self.sources.items() if v == "db")


def _normalize_candidate(raw: str) -> str:
    """候选取值归一：非法值一律回落 ``b``（现状），不做"猜你想用哪个"。"""
    v = (raw or "").strip().lower()
    return v if v in ("a", "b", "auto") else "b"


def _parse_delta(raw: str) -> Optional[float]:
    """δ 解析：空/非法/越界 ⇒ ``None``（**未标定**），不得用默认值蒙混。"""
    try:
        v = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return v if 0.0 <= v <= 1.0 else None


async def resolve_config(db: Any = None) -> TableConfig:
    """解析 effective 配置：**DB > 环境变量 > 内置默认**（实现真源 `ai_service`）。

    ⚠️ 默认**关闭** —— 它会**替换**该页的抽取结果（换成 Markdown 表格），
    且每页要多调一次 VLM（~6–10s）。只在确实需要"表格能被看懂"的资料库开启。
    ⚠️ 本函数**不会**抛异常（`read_kv` 已吞掉读库失败并回落）。
    """
    vlm = await transcribe_mod.resolve_config(db)
    rows = await read_kv(db, [K_TABLE_ENABLED, K_TABLE_CANDIDATE, K_TABLE_DELTA])
    # ⚠️⚠️ **真源 = 这里的第 4 个实参（内置默认值）**，**不是**下面 `as_bool(..., True)` 的第 2 个！
    #    `as_bool` 的 `default` 只在值为**空串**时生效；这里给了非空默认（"0"/"1"）⇒ 它永远用不上。
    #    2026-09-22 改默认值时**栽过**：只改 `as_bool` 的 False→True ⇒ **行为没变而测试全绿**
    #    （"测试不受影响" ≠ "改动生效"）⇒ 判据只能是 `resolve_config(None).enabled` 的实际返回值。
    en_raw, s_en = pick(rows, K_TABLE_ENABLED, settings.table_enabled, _TABLE_ENABLED_DEFAULT)
    cd_raw, s_cd = pick(rows, K_TABLE_CANDIDATE, settings.table_candidate, "b")
    dl_raw, s_dl = pick(rows, K_TABLE_DELTA, settings.table_delta, "")
    return TableConfig(
        # ⚠️ 缺省改为 **True**（2026-09-22 用户拍板）：清洗链路该做的事不再"默认关"。
        #    ⚠️ 它会把**表格页图片**送到所配 VLM 服务 ⇒ 服务不在本机时内容即离开本机
        #    （设置页「数据是否离开本机」提示条如实展示，判据 `ai_service.is_loopback`）。
        #    ⚠️ 失败/无表格/行列对不上 一律回落原 OCR 文本（`TableOutcome.applied` 为假），绝不输出半成品。
        enabled=as_bool(str(en_raw), True),
        vlm=vlm,
        candidate=_normalize_candidate(str(cd_raw)),
        delta=_parse_delta(str(dl_raw)),
        sources={"enabled": s_en, "candidate": s_cd, "delta": s_dl},
    )
