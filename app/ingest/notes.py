"""清洗链路的「降级说明」统一出口（2026-09-20）。

**解决什么**：清洗管线里大量环节是「可选增强」或「带护栏的能力」—— OCR、表格结构化、
图生文、VLM 转写、扫描件页数上限……它们的失败一律**不阻断清洗**（这是对的）；但失败后
**只打日志**，就导致「界面显示已清洗、实际内容缺失或质量下降」无从察觉。

⭐ **实锤（2026-09-20）**：26MP 表格页 OCR 超时 ⇒ 抽取为空 ⇒ `vision` 的 `empty_only`
因「OCR 为空」补了一句画面描述 ⇒ `raw` 非空 ⇒ 清洗照常成功（`clean_status=done`）、
`clean_error=None`、**`clean_note=None`** —— 库里**一个字都搜不到**，而界面一切正常。
这与 T2 要解决的「任务成功但内容降级」**同型**，只是发生在 OCR 侧。

**设计**：本模块提供**唯一**的降级说明类型与汇总函数；各环节只负责「往 sink 里 append 一条」，
由 `pipeline.Prepared.note_text` 汇总后写入 `attachments.clean_note`
（⚠️ 该列的**唯一写入点仍在 `pipeline`**，勿散落到别处）。

⚠️ **只收降级、不收正常**：未启用 / 未触发 / 正常跳过 / 成功，**都不该进 sink**，
否则 UI 与日志会被噪声淹没（与 `transcribe` 那条纪律同源）。

⚠️ 为什么**不复用** `TranscribeOutcome`：转写的降级语义是「按页聚合的 outcome」，
而通用降级是「某环节发生了一件事」；两者的汇总文案与判据都不同（前者已被守卫用例锁死），
故各自成型、由 `pipeline` 合并，而不是硬塞进一个类型。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from ..constants import CLEAN_DONE, CLEAN_PENDING

#: 环节名 → 给人看的短标签（新增环节请在此登记，勿在调用点硬编码文案）
KIND_LABEL: dict[str, str] = {
    "ocr": "OCR 识别",
    "table": "表格结构化",
    "vision": "图生文",
    "pdf_pages": "扫描件页数",
    "options": "抽取配置",
    "clean": "文本清洗",
    "chunk": "切块",
    "dep": "依赖缺失",
}


@dataclass(frozen=True)
class DegradeNote:
    """一条**非致命**的降级说明（清洗仍成功，但结果被削弱）。

    ``kind`` 取 `KIND_LABEL` 的键（环节名）；``detail`` 是**给人看的原因**，
    应写清「发生了什么」而不是错误码堆栈（堆栈留给日志）。
    """

    kind: str
    detail: str


def add(sink: Optional[list], kind: str, detail: str) -> None:
    """往 sink 追加一条降级说明；``sink is None``（上传路径 / 回填脚本）⇒ **什么都不做**。

    ⚠️ 刻意做成「空安全」：调用点无需写 `if sink is not None`，
    与各模块「默认 None ⇒ 行为与接入前逐字相同」的既有约定一致。
    """
    if sink is None:
        return
    sink.append(DegradeNote(kind, detail))


def add_from(sink: Optional[list], kind: str, detail: Optional[str]) -> None:
    """「有则上报」：``detail`` 为空/None ⇒ 什么都不做。

    用于「上游已经把『成功时为空』表达成 Optional」的调用点
    （如 `image.OcrResult.note`）—— 那样调用点就不必再写一层 `if`。
    """
    if sink is None or not detail:
        return
    sink.append(DegradeNote(kind, detail))


def summarize_notes(notes: Iterable[Any]) -> Optional[str]:
    """把 sink 里的**通用降级说明**汇成一句给人看的话（``None`` = 无降级）。

    ``notes`` 里可能混着转写的 ``TranscribeOutcome``（同一个 sink）—— 本函数**只认**
    `DegradeNote`，其余原样忽略（转写那句由 `pipeline._summarize_transcribe_notes` 负责）。

    ⚠️ 同类失败**只列占比最高的一条**，其余用「另有 N 类原因」概括 ——
    同类失败时原因通常相同，全列会很长（实测一次掉线 ⇒ 17 页同一个错误）。
    """
    items = [n for n in notes if isinstance(n, DegradeNote)]
    if not items:
        return None
    by_kind: dict[str, list[str]] = {}
    for note in items:
        seen = by_kind.setdefault(note.kind, [])
        if note.detail not in seen:
            seen.append(note.detail)
    parts: list[str] = []
    for kind, details in by_kind.items():
        label = KIND_LABEL.get(kind, kind)
        n = sum(1 for x in items if x.kind == kind)
        head = details[0]
        more = f"（另有 {len(details) - 1} 类原因）" if len(details) > 1 else ""
        parts.append(f"{label}降级 {n} 处：{head}{more}" if n > 1 else f"{label}降级：{head}")
    return "；".join(parts)


def merge(*sentences: Optional[str]) -> Optional[str]:
    """把若干句「降级说明」合成一句（丢弃空串/None）；全空 ⇒ ``None``。

    ⚠️ 返回 ``None`` 而不是空串：`clean_note` 的语义是「无降级 = NULL」，
    写空串会被前端当成"有说明但看不到"（与 `_summarize_transcribe_notes` 同一纪律）。
    """
    got = [s.strip() for s in sentences if s and s.strip()]
    return "；".join(got) if got else None


def is_degraded(att: Any) -> bool:
    """附件是否「**清洗成功但发生了降级**」 —— ⚠️ **本判据的唯一实现**（2026-09-21 D3）。

    「降级」= `clean_status == "done"` **且** `clean_note` 非空。

    ⚠️ 为什么必须是**一个**函数、且必须由**后端**算：降级**不改变** `clean_status`
    （仍是 `done`）⇒ 只看状态列永远发现不了，也会被 `status=problem`（原判据 =
    `skipped` + `failed`）漏掉 —— 这正是 `D27` 的成因。前端 `ingest_status.js` 已明文
    拒绝用 `!!it.clean_note` 自行复推（那样两端口径必然漂移），故由本函数统一裁决、
    经 `AttachmentRead.degraded` / `IngestFileItem.degraded` 下发。

    ``att`` 可以是 ORM 行、pydantic 模型或任何带同名属性的对象 —— 刻意用
    `getattr` 而非类型标注：本模块要保持「**不依赖 DB / ORM / pydantic**」的纯函数性质
    （`pipeline` 与各 router 共用它，反向依赖会成环）。

    ⚠️ 两个条件**缺一不可**：`clean_note` 非空但状态不是 `done`（清洗**失败**同时留了说明）
    不属于降级 —— 那是 `clean_error` 的语义，两者严格分开。
    """
    return (getattr(att, "clean_status", None) or CLEAN_PENDING) == CLEAN_DONE and bool(
        getattr(att, "clean_note", None)
    )
