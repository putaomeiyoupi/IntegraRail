"""文本切分：按标题层级优先，超长回退滑窗（`docs/INGEST_CLEANING_PLAN.md` step 3 §2）。

**输出结构直接对齐 ORM**：`Chunk` 的 `seq / content / tokens / heading_path`
就是 `AttachmentCleanChunk` 的四个业务列 —— step 4 的编排层据此落库，不再做二次转换。
⚠️ 另有 `block_type` / `is_table` 两个字段**不落列**（2026-09-21 F5a）：它们是**块级元信息**，
由 `pipeline._chunk_meta` 汇总进 `meta_json`（JSON 文本）—— 与该列既有用途（图生文来源标记）同渠道。

**为什么是「混合切分」而不是单一策略**（方案 §3）：合同与物料文档里有天然层级
（章节 → 条款 → 表格），按层级切能保住语义完整；但扫描件 OCR 出来的是一大段无结构文本，
按层级切会切不动。故先按标题切节，节内超长再滑窗 —— 两条路都覆盖。

**为什么要 prepend 面包屑**：块被切碎后，「这条讲的是什么」的上下文就丢了。
把 `【合同管理 > 供货合同 > 付款条款】` 放在正文前，embedding 才会带上层级语义。
同时**另存**一份纯路径到 `heading_path` 列（不带 `【】`），供展示与过滤。
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from . import notes
from . import params as params_mod  # 配置注册表（D28/P3：默认值与钳制的真源）
from .ai_service import pick, read_kv  # 审计 P2：移除未用的 as_int（取值全走 pick + params_mod.clamp）
from .clean import Heading, detect_headings

logger = logging.getLogger("app.ingest.chunk")

# 目标块大小（字符）。为什么用字符而非 token：`bge-m3` 的 8192 token 上限对应中文
# 约 8000 字，600 字的块远在安全区，且省掉一个 tokenizer 依赖。
# ⚠️ 这是**目标**而非上限：段落不会被拦腰截断，宁可略超一点。
# ⚠️ 真源已迁到 `app/ingest/params.py`（D28/P3）：以下四个常量是**派生别名**（保名 ⇒ 既有调用点
#    与用例零改动）。`chunk_text(...)` 的四个 kw-only 参数默认取它们；生产路径改传 `ChunkConfig` 的值。
K_TARGET_CHARS = "chunk.target_chars"
K_OVERLAP_CHARS = "chunk.overlap_chars"
K_MAX_CHARS = "chunk.max_chars"
K_MIN_CHARS = "chunk.min_chars"
CHUNK_TARGET_CHARS = int(params_mod.default_of(K_TARGET_CHARS))
# 硬上限：超过**必须**切（单段超长、单句超长时由硬切兜底）
CHUNK_MAX_CHARS = int(params_mod.default_of(K_MAX_CHARS))
# 滑窗重叠：相邻块共享的尾部字符数，避免「关键句正好落在切缝上」而检索不到
CHUNK_OVERLAP_CHARS = int(params_mod.default_of(K_OVERLAP_CHARS))
# 小于此长度的块并进相邻块（避免产生一堆碎片块，它们只会污染向量库）
CHUNK_MIN_CHARS = int(params_mod.default_of(K_MIN_CHARS))
# 面包屑分隔符
BREADCRUMB_SEP = " > "


# --- 配置解析（D28/P3，2026-09-22）--------------------------------------------
@dataclass(frozen=True)
class ChunkConfig:
    """切块组的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。"""

    target_chars: int
    overlap_chars: int
    max_chars: int
    min_chars: int
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def db_overridden(self) -> tuple[str, ...]:
        return tuple(k for k, v in self.sources.items() if v == "db")


async def resolve_config(db: Optional[AsyncSession] = None) -> ChunkConfig:
    """解析切块组配置：**DB > 内置默认**（实现真源 `ai_service`）。

    ⚠️ 钳制在**解析处**执行（`params_mod.clamp`）—— DB 可被绕过界面直接改，界面约束不算数。

    ⚠️ **跨字段约束**：`max_chars` 必须 ≥ `target_chars`，否则切块逻辑会进死角
    （目标比上限还大 ⇒ `_pack` 的第一步就超限）。解析处**显式抬高并告警**，不静默改。

    🔴 **`max_chars` 是「软上限」**（2026-09-22 实测确认）：`_pack` 的 flush 分支会写入
    `tail(overlap) + "\\n" + piece(≤target)` ⇒ 单块实际可达 **`overlap + 1 + target`**。
    故**真实块上限 = `max(max_chars, overlap + 1 + target)`** —— 当 `max_chars` 小于后者时，
    它**约束不到**（实测：target=600 / overlap=120 / max_chars=600 ⇒ 最大块 **721** 而非 600）。
    ⚠️ **本函数只强制 `max_chars ≥ target_chars`，刻意不强制 `≥ overlap+1+target`** ——
    后者会把 `max_chars` 的可配范围压得极窄（overlap=400 + target=2000 ⇒ 须 ≥ 2401），
    且属**行为变更**，需先与用户确认。**改这条约束前请先读 `docs/INGEST_PARAMS.md` 阶段 9。**

    ⚠️ 本组**刻意没有 env 层**（`pick` 的第 3 个实参传空串）：这两个旋钮的合适取值
    取决于**语料**（块长 vs 文档结构），不是"部署环境差异" —— 故只留「界面 / 内置默认」两层。
    """
    rows = await read_kv(db, [K_TARGET_CHARS, K_OVERLAP_CHARS, K_MAX_CHARS, K_MIN_CHARS])
    tg_raw, s_tg = pick(rows, K_TARGET_CHARS, "", params_mod.default_of(K_TARGET_CHARS))
    ov_raw, s_ov = pick(rows, K_OVERLAP_CHARS, "", params_mod.default_of(K_OVERLAP_CHARS))
    mx_raw, s_mx = pick(rows, K_MAX_CHARS, "", params_mod.default_of(K_MAX_CHARS))
    mn_raw, s_mn = pick(rows, K_MIN_CHARS, "", params_mod.default_of(K_MIN_CHARS))

    target = int(params_mod.clamp(K_TARGET_CHARS, tg_raw))
    max_chars = int(params_mod.clamp(K_MAX_CHARS, mx_raw))
    if max_chars < target:
        logger.warning(
            "[chunk] chunk.max_chars=%d < chunk.target_chars=%d ⇒ 解析处抬到 %d（跨字段约束）",
            max_chars, target, target,
        )
        max_chars = target
    return ChunkConfig(
        target_chars=target,
        overlap_chars=int(params_mod.clamp(K_OVERLAP_CHARS, ov_raw)),
        max_chars=max_chars,
        min_chars=int(params_mod.clamp(K_MIN_CHARS, mn_raw)),
        sources={
            "target_chars": s_tg, "overlap_chars": s_ov,
            "max_chars": s_mx, "min_chars": s_mn,
        },
    )

# ----------------------------------------------------------- 块类型（F5a，2026-09-21）
#: 块类型取值 —— ⚠️ **这是契约**：它们会写进 `attachment_clean_chunks.meta_json.block_type`
#: 并经 MCP 的 `kb_search_chunks` / `kb_get_chunk` 下发给调用方。
#: 新增取值要同步：本模块 `classify_block` → `pipeline._chunk_meta` → `docs/mcp_kb_design.md`。
BLOCK_PARAGRAPH = "paragraph"
BLOCK_LIST = "list"
BLOCK_TABLE = "table"

#: 列表项行判据（**保守**）：项目符号 / 罗马-阿拉伯数字 / 括号数字 / 中文数字 / 字母序号 + 分隔符，
#: 且**序号后必须还有内容**（`\S`）—— 否则光秃秃的 `1.` 会被算成列表项。
_LIST_ITEM_RE = re.compile(
    r"^\s*(?:[-*•·▪◦●○]"
    r"|\(?\d{1,3}[.)、]"
    r"|[（(]\d{1,3}[）)]"
    r"|[一二三四五六七八九十百]+[、.)]"
    r"|[A-Za-z][.)])\s*\S"
)
#: 判为列表的**行数下限**。⚠️ 不能省：单行 `1. 总则` 的"占比 100%"没有统计意义
#: （只在 ≥3 行时才谈"多数行是列表项"）。
_LIST_MIN_LINES = 3
#: 判为列表的行占比下限（多数行是列表项才算列表块）。
_LIST_RATIO = 0.6


def classify_block(text: str, *, is_table: bool = False) -> str:
    """判定块类型，返回值 ∈ {``table``, ``list``, ``paragraph``}。

    ⚠️ **表格不做内容推断**：表格由 `_segments` 按 **Markdown 结构**判定（第 2 行必须是
    分隔行），那是**结构判断**；本函数只在此基础上对**文本段**再分「列表 / 段落」。
    不要在这里"看到竖线就当表格" —— 与 `_segments` 同一条纪律：**结构判断不押在巧合上**。
    ⇒ 传 ``is_table=True`` 时直接返回 ``table``，不看内容。

    列表判据：非空行里 ≥ ``_LIST_RATIO`` 的行为列表项，且非空行数 ≥ ``_LIST_MIN_LINES``。
    其余一律 ``paragraph``（**保守**：宁可少标，不可标错 —— 检索加权按此字段走，
    标错会让"表格/清单段"的权重被错误抬高）。

    ⚠️ 传入的应是**块正文**（不含 `【面包屑】` 前缀）—— 面包屑独占一行、会污染行占比。
    """
    if is_table:
        return BLOCK_TABLE
    lines = [ln for ln in (text or "").split("\n") if ln.strip()]
    if len(lines) < _LIST_MIN_LINES:
        return BLOCK_PARAGRAPH
    n = sum(1 for ln in lines if _LIST_ITEM_RE.match(ln))
    return BLOCK_LIST if n / len(lines) >= _LIST_RATIO else BLOCK_PARAGRAPH


def parse_block_meta(raw: Optional[str]) -> tuple[Optional[str], Optional[bool]]:
    """从 ``meta_json`` 原文派生 ``(block_type, is_table)`` —— **读取侧的唯一解析处**。

    返回 ``(None, None)`` 表示**未知**，三种来源：老块（F5a 之前写入的）、``meta_json`` 为
    ``None``、JSON 坏掉。
    ⚠️ **不要**把"未知"回落成 ``paragraph`` / ``False`` —— 那等于把「没标过」说成「已判定为段落」，
    调用方会据此做加权/展示决策（本项目反复栽在"把未知当已知"上）。
    """
    if not raw:
        return None, None
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None, None
    if not isinstance(obj, dict):
        return None, None
    bt = obj.get("block_type")
    return (bt if isinstance(bt, str) else None,
            obj.get("is_table") if isinstance(obj.get("is_table"), bool) else None)


def parse_geom_meta(
    raw: Optional[str],
) -> tuple[Optional[tuple[float, float, float, float]], Optional[int]]:
    """从 ``meta_json`` 派生 ``(bbox, page)`` —— **读取侧的唯一解析处**（`F5b`，2026-09-22）。

    ``bbox`` = **归一化** 0–1 的 ``(x0, y0, x1, y1)``（左上为原点，相对**该页画布**）；
    ``page`` = **1 基**页号（单图恒 1）。
    ``(None, None)`` = **没有可信坐标**，可能因为：老块（F5b 之前清洗的）、文本层 / docx / xlsx
    （天然没坐标）、该页被表格结构化或 VLM 转写**替换**过（转写结果根本没有坐标）、
    或对齐判据不满足（见 `app/ingest/geometry.py` 的"宁可缺席不可猜错"）。

    🔴 **绝不**把"未知"回落成默认框（如 ``(0,0,1,1)``）—— 那会让界面在整页上画一个大框，
    看起来"有定位"其实**是假的**（本项目反复栽在"把未知当已知"上，同 `parse_block_meta`）。
    ⚠️ 写入侧唯一处 = `pipeline._chunk_meta(..., geom=)`；键名 ``bbox`` / ``page`` 是**对外契约**
    （`TOPICS_contracts.md` 契约 ⑧）。
    """
    if not raw:
        return None, None
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None, None
    if not isinstance(obj, dict):
        return None, None
    page = obj.get("page")
    page = page if isinstance(page, int) and not isinstance(page, bool) and page >= 1 else None
    box = obj.get("bbox")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None, None
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None, None
    # 归一化 + 非退化：越界或零面积说明写进来的就不是可用坐标（宁可当"没有"）
    if not all(0.0 <= v <= 1.0 for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None, None
    return (x0, y0, x1, y1), page

# 句末标点（中英）——句子边界切分用
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；!?;])")
# 无标题结构时的「叶」节点名
_NO_HEADING = ""


@dataclass(frozen=True)
class Chunk:
    """一个待落库的清洗块（字段与 `AttachmentCleanChunk` 对齐）。

    ⚠️ 后两个字段**不进 ORM 列**，而是由 `pipeline._chunk_meta` 汇总进
    `AttachmentCleanChunk.meta_json`（JSON 文本）—— 因为它们属"块级元信息"，
    与既有 `meta_json` 同源同用途（该列 docstring 早就写着「页号 / 表格标记等」）。
    """
    seq: int
    content: str
    chars: int
    tokens: int
    heading_path: str | None
    #: 块类型（F5a）：`paragraph` / `list` / `table`，取值真源 `BLOCK_*` 常量。
    block_type: str = BLOCK_PARAGRAPH
    #: 是否**表格块** —— 恒等于 `block_type == BLOCK_TABLE`，由同一次判定一并给出
    #: （调用方用布尔更直观；⚠️ 两者**必须同批写入**，不要分两处各算一遍）。
    is_table: bool = False


def estimate_tokens(text: str) -> int:
    """近似 token 数：CJK 字符按 1 字 ≈ 1 token，其余按 4 字符 ≈ 1 token。

    ⚠️ 这是**近似值**，不是精确 tokenizer 结果。理由：`tokens` 列只用于容量控制与展示，
    为「估个大小」引入 tiktoken 这类重依赖不划算。**将来若真出现因超长被 embedding
    截断的情况，再引入与模型配套的 tokenizer 也不迟** —— 那时才有精确计数的必要。
    """
    cjk = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF:
            cjk += 1
    other = len(text) - cjk
    return cjk + (other + 3) // 4


def _split_sentences(paragraph: str) -> list[str]:
    """按句末标点切句（保留标点）。无标点的长串会整段返回，由上层硬切兜底。"""
    parts = [p for p in _SENT_SPLIT_RE.split(paragraph) if p]
    return parts or [paragraph]


def _hard_split(text: str, size: int) -> list[str]:
    """硬切兜底：无标点、无空白的超长串（如 OCR 出来的一长串数字/编码）。"""
    return [text[i : i + size] for i in range(0, len(text), size)] or [text]


def _iter_pieces(text: str, target: int) -> list[str]:
    """把文本拆成尽量 ≤ `target` 的片段：段落 → 句子 → 硬切（三级降级）。"""
    pieces: list[str] = []
    for para in text.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        if len(para) <= target:
            pieces.append(para)
            continue
        buf = ""
        for sent in _split_sentences(para):
            if len(sent) > target:  # 单句就超长 → 先冲掉缓冲，再硬切这句
                if buf:
                    pieces.append(buf)
                    buf = ""
                pieces.extend(_hard_split(sent, target))
                continue
            if buf and len(buf) + len(sent) > target:
                pieces.append(buf)
                buf = sent
            else:
                buf += sent
        if buf:
            pieces.append(buf)
    return pieces


def _pack(pieces: list[str], *, max_chars: int, overlap: int) -> list[str]:
    """把片段装成块：装到 `max_chars` 为止，块间保留 `overlap` 字符重叠。

    ⚠️ **刻意不收 `target`**（2026-09-22 清理）：它曾写在签名里，但**函数体从未引用**
    —— 装块只看 `max_chars`，`target` 的唯一作用点在 `_iter_pieces`（句子级切分粒度）。
    留着会让人误以为「块长由 target 决定」，与 2026-09-22 的 A/B 实测（主旋钮是 `max_chars`）
    相矛盾。**别再把它加回来。**
    """
    out: list[str] = []
    buf = ""
    for piece in pieces:
        if buf and len(buf) + 1 + len(piece) > max_chars:
            out.append(buf.strip())
            tail = buf[-overlap:] if overlap else ""
            buf = f"{tail}\n{piece}" if tail else piece
        else:
            buf = f"{buf}\n{piece}" if buf else piece
    if buf.strip():
        out.append(buf.strip())
    return out


def _merge_small(blocks: list[str], *, min_chars: int, max_chars: int) -> list[str]:
    """把过短的块并进前一块（并不过上限时）；首块过短则并进后一块。"""
    if not blocks:
        return []
    merged: list[str] = []
    for blk in blocks:
        if (
            merged
            and len(blk) < min_chars
            and len(merged[-1]) + 2 + len(blk) <= max_chars
        ):
            merged[-1] = f"{merged[-1]}\n\n{blk}"
        else:
            merged.append(blk)
    # 首块仍过短且后面还有块 → 前并
    if len(merged) > 1 and len(merged[0]) < min_chars and len(merged[0]) + 2 + len(merged[1]) <= max_chars:
        merged[1] = f"{merged[0]}\n\n{merged[1]}"
        merged.pop(0)
    return merged


# --------------------------------------------------- Markdown 表格保护（2026-09-20，T3 选项 C）
#: 为什么需要它：表格（Markdown 表格）一旦与正文一起进滑窗切分，会被**拦腰切断**，
#: 而**表头只留在第一块** ⇒ 后面每一块都是"没有列名的裸数字"，检索命中后无法被理解
#: （实测：34 行 / 2491 字的表被切成 4 块，后 3 块无表头）。
#: 故表格**按行分批、每批重复表头**，保证任何一块单独取出来都能读懂。
#:
#: ⚠️ **无表格的正文必须与原逻辑逐字相同** —— `_blocks_with_tables` 里对此有显式短路，
#: 这是不破坏既有 1400+ 用例与线上行为的前提。
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
#: 分隔行：`| --- | :---: |`
_TABLE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")
#: 「像数值的格子」：数字 / 千分位 / 小数 / 百分号 / 正负号 / 破折号（可带货币符）
_NUM_CELL_RE = re.compile(r"^[-—–−]?\s*[¥$￥]?\s*[\d,]+(?:\.\d+)?\s*%?$")
#: 表头行数上限 —— 防「纯文字表格」时把整张表都判成表头（那会让数据行为空）
_TABLE_HEADER_MAX = 4


def _is_num_cell(cell: str) -> bool:
    c = (cell or "").strip()
    return bool(c) and bool(_NUM_CELL_RE.match(c))


def _split_table_header(rows: list[str]) -> tuple[list[str], list[str]]:
    """把 Markdown 表格行切成 ``(表头, 数据行)``。

    表头 = 首行 + 分隔行 + 其后的**多级表头续行**。VLM 会把合并单元格摊成多行
    （如 ``|  |  | 合计 | 其中 |``），这些行的**数字格占比低** ⇒ 据此与数据行区分。

    判据：**全表扫一遍找"像数据"的行**（数字格占比 ≥ 50%）。
    - 找得到 ⇒ 表头 = 该行**之前**的所有行（即多级表头，含合并单元格摊开的续行）；
    - 找不到 ⇒ 这是**纯文字表格**（型号 / 名称 / 材质）⇒ 表头退回「前 2 行」，其余全作数据行。

    ⚠️ 两处易错：
    ① **不能**用"表头达到行数上限"当纯文字表格的判据 —— 多级表头正好用满上限时会被误判
       （实测 4 行表头被回退成 2 行 ⇒ 续行掉进数据行、每个块里错位重复）；
    ② **不能**把整表都当表头 —— 那会让数据行为空、整表挤成一块。
    """
    if len(rows) < 2:
        return rows, []
    data_idx: int | None = None
    for j in range(2, len(rows)):
        cells = [c for c in (x.strip() for x in rows[j].strip().strip("|").split("|")) if c]
        if cells and sum(1 for c in cells if _is_num_cell(c)) / len(cells) >= 0.5:
            data_idx = j
            break
    if data_idx is None:
        return rows[:2], rows[2:]                    # 纯文字表格 ⇒ 保守取前 2 行为表头
    cut = min(data_idx, _TABLE_HEADER_MAX)           # 表头行数上限只是防御，不参与"是否表格"的判断
    return rows[:cut], rows[cut:]


def _pack_table(header: list[str], data: list[str], *, max_chars: int) -> list[str]:
    """按行分批，**每一批都重复表头**（理由见本节顶部注释）。

    ⚠️ 为什么不整表作一块：块长会超 `max_chars`，影响 embedding 与展示；
    而**切了就必须带表头** —— 否则该块里的数字没有任何列名可依。
    """
    head = "\n".join(header)
    if not data:
        return [head]
    budget = max(max_chars - len(head) - 1, 200)     # 至少留一点数据空间
    out: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for row in data:
        if cur and cur_len + len(row) + 1 > budget:
            out.append(head + "\n" + "\n".join(cur))
            cur, cur_len = [], 0
        cur.append(row)
        cur_len += len(row) + 1
    if cur:
        out.append(head + "\n" + "\n".join(cur))
    return out


def _segments(body: str) -> list[tuple[str, list[str]]]:
    """按「表格 / 文本」把正文分段：``[("table"|"text", lines), …]``。

    判据：连续 ``|…|`` 行 **且第 2 行是分隔行** —— 只认标准 Markdown 表格，
    不把"恰好以竖线开头的普通行"当表格（结构判断不押在巧合上）。
    """
    lines = body.split("\n")
    out: list[tuple[str, list[str]]] = []
    buf: list[str] = []
    i = 0
    while i < len(lines):
        if (_TABLE_ROW_RE.match(lines[i]) and i + 1 < len(lines)
                and _TABLE_SEP_RE.match(lines[i + 1])):
            if buf:
                out.append(("text", buf))
                buf = []
            j = i
            # ⚠️ 表格主体判据放宽为「**以 `|` 开头**」（而不是"首尾都有 `|`"）：
            #    VLM 末行常被截断（实测左页末行是 `| 工业电`，缺尾竖线），
            #    若不容纳，它会掉进文本段变成 5 字碎片块。表格**已经开始**后，续行按前缀认更稳。
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            out.append(("table", lines[i:j]))
            i = j
        else:
            buf.append(lines[i])
            i += 1
    if buf:
        out.append(("text", buf))
    return out


def _blocks_with_tables(body: str, *, target: int, max_chars: int,
                        overlap: int, min_chars: int) -> list[tuple[str, bool]]:
    """分段处理：文本段走原逻辑、表格段走「表头 + 分批」。

    返回 ``[(块文本, 是否表格块), …]``。

    ⭐ 为什么把 `is_table` **带出来**（F5a，2026-09-21）：段类型是**这里已经算出来的事实**
    （`_segments` 按 Markdown 结构判定）。若下游再按"块里像不像表格"反推一遍，就是
    **同一条信息算两遍**、且两处判据迟早漂移。⇒ 判定一次、逐层传递。

    🔴 **无表格时走原路径，逐字相同**（不改变既有行为）—— 这是本改动的基本约束。
    """
    segs = _segments(body)
    if not any(k == "table" for k, _ in segs):
        pieces = _iter_pieces(body, target)
        blocks = _pack(pieces, max_chars=max_chars, overlap=overlap)
        return [(b, False) for b in _merge_small(blocks, min_chars=min_chars, max_chars=max_chars)]
    out: list[tuple[str, bool]] = []
    for kind, lines in segs:
        if kind == "table":
            header, data = _split_table_header(lines)
            tblocks = _pack_table(header, data, max_chars=max_chars)
            # 表格前的**短引导行**（如续表页的 `(续)`）并进表格首块 ——
            # 否则它会成为一个 2~5 字的碎片块（`_merge_small` 只在**段内**生效，
            # 跨段不合并），碎片块只会污染向量库。
            # ⚠️ 合并后该块**仍是表格块**（引导行只是续表标记）⇒ `is_table` 保持 True。
            if (out and len(out[-1][0]) < min_chars
                    and not out[-1][0].lstrip().startswith("|")):
                lead, _ = out.pop()
                tblocks[0] = lead + "\n" + tblocks[0]
            out.extend((b, True) for b in tblocks)
            continue
        txt = "\n".join(lines).strip()
        if not txt:
            continue
        pieces = _iter_pieces(txt, target)
        blks = _pack(pieces, max_chars=max_chars, overlap=overlap)
        out.extend((b, False) for b in _merge_small(blks, min_chars=min_chars, max_chars=max_chars))
    return [(b, t) for b, t in out if b.strip()]


def _sections(text: str, headings: list[Heading]) -> list[tuple[str, str]]:
    """按标题切节，返回 `[(breadcrumb, body), ...]`。

    面包屑靠**层级栈**维护：遇到更浅或同级的标题就弹栈，保证
    `1` → `1.1` → `1.1.1` 得到「一、总则 > 1.1 范围 > 1.1.1 …」而非并列拼接。
    """
    lines = text.split("\n")
    by_line = {h.line_no: h for h in headings}
    stack: list[Heading] = []
    out: list[tuple[str, str]] = []
    body: list[str] = []

    def _flush() -> None:
        if body:
            joined = "\n".join(body).strip()
            if joined:
                path = BREADCRUMB_SEP.join(h.title for h in stack)
                out.append((path, joined))
        body.clear()

    for i, line in enumerate(lines):
        h = by_line.get(i)
        if h is not None:
            _flush()
            while stack and stack[-1].level >= h.level:
                stack.pop()
            stack.append(h)
            continue
        body.append(line)
    _flush()
    return out


def chunk_text(
    text: str,
    headings: list[Heading] | None = None,
    *,
    target: int = CHUNK_TARGET_CHARS,
    max_chars: int = CHUNK_MAX_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
    min_chars: int = CHUNK_MIN_CHARS,
    sink: Optional[list] = None,
) -> list[Chunk]:
    """切分文本，返回有序块列表（`seq` 从 0 连续递增）。

    `headings` 缺省时自行识别（`clean.detect_headings`）——
    既可配合 `clean_text` 的结果使用，也可独立作用于任意文本。

    ``sink``（2026-09-20）：**降级出口**（见 `app/ingest/notes.py`）。本模块**唯一**会上报的降级
    是「整体异常 ⇒ 退化为整篇单块」（文末 ``except``）；正常路径（含标题切分 / 滑窗 /
    表格保护 / 小段合并）**一律不上报**。``None``（默认）⇒ 行为与接入前逐字相同。
    """
    if not text or not text.strip():
        return []
    try:
        if headings is None:
            headings = detect_headings(text)
        chunks: list[Chunk] = []
        for breadcrumb, body in _sections(text, headings):
            blocks = _blocks_with_tables(
                body, target=target, max_chars=max_chars,
                overlap=overlap, min_chars=min_chars,
            )
            for blk, is_table in blocks:
                # 面包屑进正文（供 embedding 带上层级语义），纯路径另存供展示/过滤
                content = f"【{breadcrumb}】\n{blk}" if breadcrumb else blk
                chunks.append(
                    Chunk(
                        seq=len(chunks),
                        content=content,
                        chars=len(content),
                        tokens=estimate_tokens(content),
                        heading_path=breadcrumb or None,
                        # ⚠️ 按 **blk**（不含面包屑）判定类型：面包屑独占一行、会污染行占比；
                        #    而表格属性直接来自 `_blocks_with_tables` 的段判定（不重算）。
                        block_type=classify_block(blk, is_table=is_table),
                        is_table=is_table,
                    )
                )
        return chunks
    except Exception as e:  # noqa: BLE001  切分失败不得阻断管线：退化为整篇一块
        logger.warning("切分失败，退化为单块：%s", e)
        # ⭐ 降级必须可见（2026-09-20）：退化为单块 ⇒ **丢掉标题层级**（`heading_path=None`，
        #    面包屑与"按标题过滤"一并失效），且整篇长度可能远超 `CHUNK_MAX_CHARS`
        #    ⇒ 该块在 embedding 侧有被截断的风险。只打日志时用户完全无从察觉。
        notes.add(sink, "chunk", f"退化为整篇单块（{type(e).__name__}），未按标题切分")
        txt = text.strip()
        # ⚠️ 本路径**刻意不做块类型判定**（`block_type`/`is_table` 取默认值）：段结构在异常里
        #    已经丢了，按内容反推"像不像表格"属**猜**。宁可标"段落"（默认）也不假装判过 ——
        #    与 `_segments` "结构判断不押在巧合上"同一条纪律。
        return [Chunk(0, txt, len(txt), estimate_tokens(txt), None)]
