"""扫描件 PDF 的**跨页表格合并**（D7，2026-09-22）。

# 解决什么

扫描件 PDF 的表格经常跨页（年鉴的「左右对开」、跨页的长清单）。抽取层是**逐页**跑的
（`extract._pdf_ocr_text`：渲染每页 → OCR → 表格结构化），但返回时是 `"\\n".join(parts)`
⇒ 相邻两页的表格变成**两张互不相干的表**，行列关系恰好在页边界处断掉。

# 只做什么（`T3` 的纪律，勿越界）

`T3`（2026-09-19，见 `TOPICS_vlm.md` §3.6）在真实年鉴对开页上实测：

- ✅ **块级对齐可行** —— 两页的表头与列数一致即可判定"这是同一张表"；
- ❌ **行级不可判定** —— 原表里的 `—` **不产生任何 OCR 文本**（无痕），
  「中间缺了哪一行」在数据里**没有信号** ⇒ **只能标注，绝不可猜测**。

⇒ 本模块**不做任何内容推断**：只在**结构上**判定为续表时拼接，
   并把「拼了哪几页」作为**路径事实**交给调用方（`trace.K_CROSSPAGE`），
   ⚠️ **不往文本里写任何标注**（理由见下方 `_NOTE_TPL` 处实测记录）。

# 判据（全部满足才合并；任一不满足即原样返回，绝不"尽量拼一下"）

1. 两页都是**规范 Markdown 表格** —— 判据 = `chunk._TABLE_ROW_RE` / `chunk._TABLE_SEP_RE`
   且**分隔行在第 2 行**。⚠️ 与 `chunk._segments` **刻意同源**：
   本模块产出的表若不符合那一判据，切块器就认不出它是表格、也就不会"按行分批 + 每块带表头"
   ⇒ **能合并的表必须同时是切块器认得的表**。
2. **列数一致**；
3. **表头逐字一致**（连续表的常见形态 = 次页重复表头）。

⚠️ 特意**不**做"首列标签连续性""行业名接得上"这类语义判据 —— 那是猜测的入口（T3 已证明其不可靠）。

# 为什么不需要新的配置开关

它只在**表格结构化已启用**时才有输入（否则两页都是 OCR 碎片，判据 1 天然不成立）
⇒ 跟随 `table.enabled` 即可，**不引入新旋钮**。

# 纯函数、只读

不落库、不改配置、不发起任何外部调用（合并是纯文本操作，零额外算力、零数据出境）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

#: 与 `app.ingest.chunk` 的表格判据**同源**（那边是切块器的唯一真源）。
#: ⚠️ 不在本模块另立一套：两处判据一旦分叉，就会出现"合并了但切块器不认"的静默失配。
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")

#: ⚠️ **为什么不把「拼了哪几页」写成表格前的 HTML 注释**（2026-09-22 实测后否掉）：
#: 注释行会被 `chunk._segments` 判成**独立文本段**（实测返回 `[('text', [注释]), ('table', […])]`）
#: ⇒ 切块时多出一个无意义的短块、污染检索。故把拼接事实改走**路径事实**
#: （`trace.K_CROSSPAGE` → `clean_detail.path` → 清洗状态页可见）：文本保持纯净，事实照样可核查。


@dataclass(frozen=True)
class MergeOutcome:
    """合并结果。``groups`` 为空 ⇒ **什么都没合并**（调用方零行为变化）。"""

    #: 逐段文本（与输入等长或更短）
    texts: list[str]
    #: 被合并的页区间（**0-based 闭区间**），按出现顺序
    groups: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class MdTable:
    """一张**规范** Markdown 表（分隔行固定在第 2 行）。"""

    #: 表头行（分隔行之前；按上述判据这里恒为 1 行）
    head: tuple[str, ...]
    #: 分隔行
    sep: str
    #: 数据行
    rows: tuple[str, ...]

    @property
    def cols(self) -> int:
        """列数（按**第一行**的竖线数推；用于两页是否同表的快速判据）。"""
        return max(self.head[0].count("|") - 1, 0)


def parse_table(text: Optional[str]) -> Optional[MdTable]:
    """把整段文本解析为一张表；**不是"整页就是一张规范表"就返回 ``None``**。

    为什么要求"整页都是表"：本模块的输入是**表格结构化生效后的整页结果**
    （`extract._maybe_struct_table` 是**替换**语义，生效时整页即表）。
    一旦页里混着正文/图注 ⇒ 边界无法可靠判定 ⇒ **放弃合并**比冒险拼接安全。
    """
    if not text:
        return None
    lines = [ln.rstrip() for ln in text.strip().split("\n") if ln.strip()]
    if len(lines) < 3:                       # 表头 + 分隔 + ≥1 数据行
        return None
    if not all(_TABLE_ROW_RE.match(ln) for ln in lines):
        return None
    if not _TABLE_SEP_RE.match(lines[1]):    # 与 `chunk._segments` 同判据
        return None
    return MdTable(head=(lines[0],), sep=lines[1], rows=tuple(lines[2:]))


def can_merge(prev: MdTable, nxt: MdTable) -> bool:
    """两张表是否构成**跨页续表**（结构判据，全部满足才算）。

    ⚠️ 表头必须**逐字相同**：这是"同一张表跨页"最强、且**不需要语义判断**的证据。
    两页表头不同 ⇒ 是两张不同的表，不得拼接。
    """
    return prev.head == nxt.head and prev.cols == nxt.cols


def merge_pages(pages: Sequence[tuple[int, str]]) -> MergeOutcome:
    """把**逐页结果**按需合并；返回 `MergeOutcome`（合并后的文本 + 拼接事实）。

    ``pages`` = ``[(页序号 0-based, 该页文本), …]``（只含**非空**页 —— 与
    `extract._pdf_ocr_text` 的 ``parts`` 收集口径一致）。

    行为：
    - 连续 **≥2 页**都是"表头一致的同列表格" ⇒ 合并为一张（**只保留一份表头**），
      并在 `groups` 里记下页区间；
    - 其余情况**逐字原样返回**（单页表格、表头不一致、非表格页都不受影响）；
    - **不做任何内容补全**：跨页处是否缺行在数据里无信号，故只记事实、不猜（T3 纪律）。
    """
    out: list[str] = []
    groups: list[tuple[int, int]] = []
    i = 0
    n = len(pages)
    while i < n:
        first_no, first_text = pages[i]
        first = parse_table(first_text)
        if first is None:
            out.append(first_text)
            i += 1
            continue
        rows = list(first.rows)
        last_no = first_no
        j = i + 1
        # 向后连续吸收（第 3 页起仍要与**第一页**表头一致）
        while j < n:
            nxt = parse_table(pages[j][1])
            if nxt is None or not can_merge(first, nxt):
                break
            rows.extend(nxt.rows)
            last_no = pages[j][0]
            j += 1
        if last_no == first_no:              # 没有可合并的邻居 ⇒ 原样
            out.append(first_text)
            i = j
            continue
        out.append("\n".join([first.head[0], first.sep, *rows]))
        groups.append((first_no, last_no))
        i = j
    return MergeOutcome(texts=out, groups=tuple(groups))
