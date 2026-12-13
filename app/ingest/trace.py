"""抽取**路径**的结构化出口（D20b，2026-09-21）。

**解决什么**：`D20a` 落地的是**计数类**明细（抽取多少字 / 切几块 / 去页眉几处 / 脱敏几处），
但用户真正想回答的是另一个问题 —— 「**这个文件到底是怎么被读取的**」：
走了文本层还是 OCR？表格结构化生效了吗？用了图生文吗？
⇒ 这些是**路径事实**（positive facts），与「降级说明」（negative facts）**互补且不重叠**。

⚠️ **为什么不复用 `notes` 的 sink**：`notes.py` 的纪律是「**只收降级、不收正常**」
（未启用 / 未触发 / 成功**都不该进 sink**），否则 UI 与日志会被噪声淹没。
而本模块要记的恰恰是**正常路径**（"走了 OCR"本身不是问题，是事实）⇒ **两套出口、两种语义**，
硬塞进同一个 sink 会让"有没有降级"这个判断失去意义。故各自独立、由 `pipeline` 分别消费。

⚠️ **只记「实际发生了什么」，不记「配置开关的值」**：
配置（`table.enabled` / `vision.enabled`）在设置页随时可看，而本模块要回答的是
「**这一次**真的走了那条路吗」。例：表格结构化**启用了但没识别出表格** ⇒ 记 `miss`（事实），
而不是把 `enabled=1` 抄成"做了表格结构化"（那是**把配置当结果**，本项目反复栽在这上面）。

⚠️ 序列化后挂在 `attachments.clean_detail` 的 `path` 子键下（**不新增列、不动迁移**），
读取侧 = 现有的 `/ingest/files.clean_detail`（D20a 已打通）+ 清洗状态页展示。
"""
from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------- 路径取值（**契约**）
#: 纯文本层解码（`.txt` / `.csv` 等）
PATH_TEXT = "text"
#: PDF 的**文本层**（pypdf 抽到足够内容，未走 OCR）
PATH_PDF_TEXT = "pdf_text"
#: PDF **无文本层** ⇒ 渲染页面 + OCR（扫描件 / 影印版）
PATH_PDF_OCR = "pdf_ocr"
#: 图片 ⇒ OCR（无文本层可抽）
PATH_OCR = "ocr"
#: 结构化解析（docx / pptx / xlsx / ole2）—— 走的是库解析、不是 OCR
PATH_STRUCT = "struct"

#: 某增强**这一次真的生效了**
STATE_OK = "ok"
#: 某增强**启用了、但这次没命中**（如表格结构化：图中没有表格 / 行列对不上）
STATE_MISS = "miss"
#: 某增强这一次**没有生效**（未启用 / 未触发 —— 具体原因看 `clean_note` 的降级说明）
STATE_OFF = "off"

#: 状态强弱序：多页逐页判定时**取更强的一个**（见 `Trace.mark_state`）。
_STATE_RANK: dict[str, int] = {STATE_OFF: 0, STATE_MISS: 1, STATE_OK: 2}

# 键名（写进 `clean_detail.path`；⚠️ 前端按名读取 ⇒ 改名即破坏契约）
K_PATH = "extract_path"
K_OCR_PAGES = "ocr_pages"
K_TABLE = "table_struct"
K_TRANSCRIBE = "transcribe"
K_VISION = "vision"
#: 跨页表格拼接（D7，2026-09-22）：值形如 ``"第 1-2 页"``。
#: ⚠️ **只在真的发生过合并时才写**（未合并 ⇒ 该键根本不出现）⇒ 对既有文件零行为变化。
K_CROSSPAGE = "crosspage"

#: 前端展示用的中文标签（**真源在此**，勿在 JS 里再抄一份）
PATH_LABEL: dict[str, str] = {
    PATH_TEXT: "文本层",
    PATH_PDF_TEXT: "PDF 文本层",
    PATH_PDF_OCR: "扫描件 OCR",
    PATH_OCR: "图片 OCR",
    PATH_STRUCT: "结构化解析",
}


class Trace:
    """一次抽取的**路径记录器**（可变；用后取 `to_dict()` 落库）。

    ⚠️ 刻意是**可变对象**而非"每步返回新值"：抽取链路上有 5~6 个分支要补记，
    返回式写法会逼着每个调用点回传并可能漏掉某一支（**漏记不会报错**）。
    ⚠️ 生命周期 = **单次 `prepare` 调用**，与 `degrade_sink` 同级（`asyncio.to_thread`
    下**不得跨调用共享**，务必在函数内新建）。
    """

    __slots__ = ("_d",)

    def __init__(self) -> None:
        self._d: dict[str, Any] = {}

    def set_path(self, path: str) -> None:
        """记「本文件走的是哪条路」。同一文件只有一条主路径 ⇒ 后写覆盖（不累加）。"""
        self._d[K_PATH] = path

    def set(self, key: str, value: Any) -> None:
        self._d[key] = value

    def mark_state(self, key: str, state: str) -> None:
        """记「某增强这次做到哪一步」，**取更强的一个**（`ok` > `miss` > `off`）。

        ⚠️ 为什么不能直接 `set`：**扫描件 PDF 是逐页判定的**（同一份里可能只有某几页是表格）
        ⇒ 若每页都覆盖，最后一页的结果会抹掉前面「真的做成了」的事实
        （表现为"明明有表格，却显示没命中"）。这条规则由 `_STATE_RANK` 单一界定。
        """
        cur = self._d.get(key)
        if cur is None or _STATE_RANK.get(state, -1) > _STATE_RANK.get(str(cur), -1):
            self._d[key] = state

    def bump(self, key: str, n: int = 1) -> None:
        """计数类键累加（如 OCR 页数）。"""
        self._d[key] = int(self._d.get(key, 0)) + int(n)

    def to_dict(self) -> dict[str, Any]:
        """给 `clean_detail` 用的快照；**未记任何东西 ⇒ 空 dict**（调用方据此决定要不要带该子键）。"""
        return dict(self._d)
