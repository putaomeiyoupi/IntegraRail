"""清洗流水线：``extract → clean → chunk → embed → 落库``。

**编排设计**（据 2026-09-17 ragflow 调研的取舍，见
``deliverables/2026-09-17-ingest管线前置调研-可移植做法与源码位置.md`` §十）：

- **显式阶段函数**、**不引入节点式 DAG 框架** —— 我们的流水线是**固定直线**，
  框架带不来收益、只增维护面。但保留节点化真正值钱的那部分：**每阶段独立可测**。
- **状态机与阶段解耦**：阶段函数只管计算与产物（``prepare()`` 是**纯同步函数**、
  不碰 DB），``IngestJob`` / ``attachment.clean_status`` 的推进放在编排层
  ⇒ 阶段逻辑可在**无 DB** 场景下单测。

**前台不阻塞**（用户硬要求）：``extract`` 含 **OCR（同步 CPU 密集）** ⇒ 由调用方
（worker）用 ``asyncio.to_thread`` 把 ``prepare()`` 丢进线程池执行，**绝不占用事件循环**。

**幂等**（重跑安全）：落库前**先删该附件的旧块**再插入 —— 重传 / 重跑 / 崩溃后重试
都不会产生重复块（与 ``uq_clean_chunks_att_seq`` 唯一约束双保险）。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx2 as httpx
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..constants import CLEAN_DONE, CLEAN_FAILED, CLEAN_PROCESSING, CLEAN_SKIPPED
from ..logging_utils import get_logger
from ..models import Attachment, AttachmentCleanChunk
from .. import attachment_store  # 同内容清洗结果复用（2026-10-23：N 台设备共享一份指南）
from ..storage import _ext_of, open_bytes
from . import chunk as chunk_mod
from . import clean as clean_mod
from . import embed as embed_mod
from . import extract as extract_mod
from . import geometry as geometry_mod  # 块级几何（F5b，2026-09-22）
from . import image as image_mod
from . import notes as notes_mod  # 降级说明的统一出口（2026-09-20）
from . import options as options_mod
from . import transcribe as transcribe_mod
from . import trace as trace_mod  # 抽取**路径**的结构化出口（D20b，2026-09-21）
from . import vision as vision_mod

# ⚠️ 用 `get_logger` 而**不是** `logging.getLogger`：后者在 uvicorn 下（root 无 handler）
#    INFO 会被**静默丢弃** —— 2026-09-18 排查「全库重算漏块」时 `[ingest` 一条都搜不到，
#    最需要的那条「本次重算了几块」拿不到，只能靠猜。详见 `app/logging_utils.get_logger`。
logger = get_logger("app.ingest.pipeline")

# 状态值：**一律用 `app.constants.CLEAN_*`，本模块不再定义 `ST_*`**。
# ⚠️ 这里原先有一组 `ST_PENDING` / `ST_PROCESSING` / `ST_DONE` / `ST_FAILED` / `ST_SKIPPED`
#    （同值异名），与 `constants.CLEAN_*` 构成**两套真源** —— 值相同 ⇒ 改一处漏另一处不会报错，
#    是典型「一起错」盲区（与五族那次同构）。2026-12-12 收敛（R-0371）。


@dataclass
class Prepared:
    """阶段 1–3 的产物（**纯计算，不依赖 DB**）。"""

    chunks: list[chunk_mod.Chunk] = field(default_factory=list)
    #: **块级几何**（`F5b`，2026-09-22）：与 ``chunks`` **按下标一一对应**；
    #: ``None`` = 该块**没有可信坐标**（文本层 / 结构化解析天然没坐标；OCR 页被
    #: 表格结构化或 VLM 转写**替换**过；或对齐判据不满足 ⇒ 见 `ingest/geometry.py`）。
    #: ⚠️ 与 `degrade_note` 同一纪律：**只记"有"，绝不发明"大概位置"**。
    chunk_geoms: list = field(default_factory=list)
    #: 非 None ⇒ 应把附件标记为 ``skipped``（如「该格式不支持内容抽取」）
    skip_reason: Optional[str] = None
    #: 抽取到的原始字符数（0 表示抽取为空 —— 与「不支持」区分开）
    raw_chars: int = 0
    #: 清洗统计（进日志，便于排查「为什么没切出块」）
    clean_stats: dict[str, Any] = field(default_factory=dict)
    #: **非致命的降级说明**（2026-09-19 起；2026-09-20 扩展为**全链路**）。
    #: 本附件在清洗中「没做成 / 被打折扣」的**汇总句**（无降级 ⇒ ``None``）。
    #: 来源两类（**同一个 sink 出口**，见 `app/ingest/notes.py`）：
    #:   · **VLM 转写（F7）**：失败 / 超时 / 判废 ⇒ 该页回落 OCR 原文；
    #:   · **通用降级**：OCR 超时 / 超护栏 / 引擎缺失、表格结构化**真失败**、图生文失败、
    #:     扫描件只 OCR 前 N 页……
    #: ⭐ 为什么必须存在：这些环节失败都**不阻断清洗**（这是对的），但只打日志时
    #: 「界面显示已清洗、实际内容缺失」就无从察觉 —— 实测一次 VLM 掉线 ⇒ 17/150 张静默降级；
    #: 又一次 OCR 超时 ⇒ 抽取为空、被图生文包装成"有内容的成功"，**库里一个字都搜不到**。
    #: 由 `worker` 写入 `attachments.clean_note`（⚠️ 该列的**唯一写入点**就在本文件）。
    #: ⚠️ **与 `clean_error` 严格分开**：后者在清洗**成功时会被置 None**，语义是"清洗失败原因"。
    degrade_note: Optional[str] = None
    #: **抽取到的原文**（D18，2026-09-20）：供写回 `attachments.content_text`（**未脱敏**全文快照）。
    #: ⚠️ 取的是**图生文之前**的抽取结果 —— 图生文描述是**模型生成**的内容（有幻觉风险、
    #: 带 `[图片描述]` 标记），只属**清洗块**那一轨；正文快照要的是"文档里本来就有的字"。
    #: ``None`` = 抽取无文本（或该格式不支持）⇒ 此时**保留**库里原值，不覆盖。
    raw_text: Optional[str] = None
    #: **抽取路径事实**（D20b，2026-09-21）：`trace.Trace.to_dict()` 的快照，形如
    #: ``{"extract_path": "pdf_ocr", "ocr_pages": 3, "table_struct": "miss", "vision": "off"}``。
    #: 由 `_clean_detail_json` 挂进 `attachments.clean_detail` 的 **`path` 子键**
    #: （**不新增列、不动迁移**）。空 dict ⇒ 不带该子键（老调用方 / 无路径信息时）。
    #: ⚠️ 与 `degrade_note`（降级="坏消息"）**互补不重叠**：这里记的是**事实**。
    path: dict[str, Any] = field(default_factory=dict)


def _summarize_degrade_notes(notes: list[Any]) -> Optional[str]:
    """把「VLM 转写降级」的 outcome 列表汇成**一句给人看的话**（``None`` = 无降级）。

    ⚠️ **只汇总降级**（`triggered and not applied`）—— 正常跳过（未启用 / 未见可疑信号）
    与成功转写**都不该到这里**；过滤已在 `extract._maybe_transcribe` 完成（见其 ``sink`` 说明）。

    ⚠️ 文案**首句就点明"降级"并给出页数**，再附**占比最高的那类原因**：同类失败时原因通常相同，
    全列会很长（本项目实测一次掉线 ⇒ 17 页全是同一个 `WinError 10061`）。
    """
    outcomes = [n for n in notes if isinstance(n, transcribe_mod.TranscribeOutcome)]
    sentence: Optional[str] = None
    if outcomes:
        counts: dict[str, int] = {}
        for out in outcomes:
            key = (out.reason or "未说明原因").strip()
            counts[key] = counts.get(key, 0) + 1
        head = max(counts.items(), key=lambda kv: kv[1])[0]
        more = f"（另有 {len(counts) - 1} 类其他原因）" if len(counts) > 1 else ""
        sentence = f"VLM 转写降级 {len(outcomes)} 页：{head}{more}（这些页面已使用 OCR 原文）"
    # ⭐ 通用降级（OCR / 表格结构化 / 图生文 / 扫描件页数…，见 `notes.DegradeNote`）
    #    与转写那句**合成一句** ⇒ 同一个 `clean_note` 同时承载两类降级，前端零改动。
    return notes_mod.merge(sentence, notes_mod.summarize_notes(notes))


def _append_vision(
    raw: Optional[str],
    data: bytes,
    cfg: vision_mod.VisionConfig,
    *,
    sink: list | None = None,
) -> Optional[str]:
    """给图片抽取结果追加 VLM 画面描述（**失败绝不阻断管线**，但会**上报降级**）。

    ``sink``（2026-09-20）：降级出口 —— 透传给 `describe_image`，把「本该有描述却没拿到」
    的原因（超时 / 调用失败 / 护栏拦截）收进同一个 sink，由上层汇总写 `clean_note`。
    ⚠️ **「过滤后判定该图以文字为主」属正常设计，刻意不上报**（否则每张文字图都刷噪声）。

    触发判据交给 `vision.should_describe`（`empty_only`：OCR 为空/过短才触发；
    `always`：所有图片都尝试）；描述在 `vision.describe_image` 内部做**红线兜底**
    （与同图 OCR 文本的重叠过滤 + 过滤后无内容即丢弃，见该函数 docstring）。

    ⚠️ **任何异常都吃掉**：图生文是**可选增强** —— VLM 服务不可用（未启动 / 超时 /
    模型未加载）时必须退化成「只有 OCR 文本」，而不是让整个附件的清洗失败。
    这与 `extract` 里 OCR 失败的处理同一取舍。
    """
    try:
        if not vision_mod.should_describe(
            raw, cfg.mode, min_ocr_chars=cfg.min_ocr_chars
        ):
            return raw
        desc = vision_mod.describe_image(data, cfg, ocr_text=raw, notes=sink)
        if not desc:
            return raw
        block = f"{vision_mod.CONTENT_PREFIX}{desc}"
        # 描述作为**独立段落**追加：`clean` 阶段按空行切段，故它会成为独立 chunk 候选，
        # 而 `meta_json` / 前缀让下游能辨「这不是图上文字」。
        return f"{raw}\n\n{block}" if raw else block
    except Exception as e:  # noqa: BLE001
        logger.warning("[ingest] 图生文失败（跳过，保留 OCR 结果）：%s", e)
        return raw


def _chunk_meta(
    chunk: chunk_mod.Chunk,
    vision_meta: Optional[str],
    *,
    geom: Optional["geometry_mod.ChunkGeom"] = None,
) -> Optional[str]:
    """块级元信息（JSON 文本）—— 键：``block_type`` / ``is_table``（F5a）＋
    可选的图生文来源标记 ``source`` / ``model``（step 8）＋ 可选的几何 ``bbox`` / ``page``（F5b）。

    ⚠️ **``geom`` 为 ``None`` ⇒ 一个几何键都不写**（不是写 ``null``）：语义是"**没有可信坐标**"
    （文本层 / docx / xlsx 天然没坐标；OCR 页被表格结构化或 VLM 转写**替换**过；
    或对齐判据不满足）。判据真源见 `ingest/geometry.py`，**"宁可缺席不可猜错"**。
    ⚠️ 读数侧**只能**经 `chunk.parse_geom_meta` 解析（同名纪律见 `parse_block_meta`）。

    ⚠️ **语义已变更**（2026-09-21 F5a）：本函数不再"仅含图生文描述的块非 None" ——
    `block_type` 是**每个块都有**的，故 `meta_json` 现在**常规块也非 NULL**。
      · 写入量：每块一个小 JSON（约 50 字节），可忽略；
      · **对外可见性不变**：MCP 只下发**派生字段**（`block_type`/`is_table`），
        不下发本列原文 —— 故 `content_mode` / PII 双轨制**不受影响**。

    ⚠️ **既有契约必须保住**（勿在重构里丢掉）：含图生文描述的块仍须带
    ``source="vision"`` + ``model`` —— 前缀 `[图片描述]` 是给**人**看的、本字段是给**程序**看的，
    方案 §9.3 ③ 要求**双标记缺一不可**（`scripts/verify_vision_pipeline.py` 直接断言它）。
    判定依据仍是内容里的 `vision.CONTENT_PREFIX` —— 因为 `chunk_text` 会**合并段落**
    （`_pack` / `_merge_small`），描述段可能与 OCR 段落进**同一个块**，
    故该标记的语义是「**该块中含**图生文描述」，而不是「该块纯粹是描述」。
    """
    meta: dict = {
        # 块类型来自切分阶段的**结构判定**（`chunk.classify_block`），此处不重算。
        "block_type": chunk.block_type,
        "is_table": chunk.is_table,
    }
    if vision_meta and chunk.content and vision_mod.CONTENT_PREFIX in chunk.content:
        # ⚠️ `vision_meta` 是本进程 `vision.source_meta()` 的 `json.dumps` 产物，必为合法 JSON 对象；
        #    合并而非覆盖 —— 否则图生文块会丢掉 block_type（反之亦然）。
        meta.update(json.loads(vision_meta))
    if geom is not None:
        # 几何（F5b）：与上面**同一条合并纪律** —— 用 `update` 而不是 `meta =`，
        # 否则会把 block_type / 图生文标记一起丢掉（这个函数已经栽过一次同类的坑）。
        meta.update(geom.as_meta())
    return json.dumps(meta, ensure_ascii=False)


def prepare(
    data: bytes,
    ext: str,
    options: Optional[options_mod.ExtractOptions] = None,
) -> Prepared:
    """``extract → clean → chunk``（**同步纯函数**）。

    ⚠️ ``extract_text`` 内部可能触发 **OCR**（图片）、pypdf / openpyxl 解析 —— 均为
    同步 CPU 密集操作。调用方**必须**用 ``asyncio.to_thread`` 执行本函数，否则会阻塞事件循环、
    拖慢前台 API（这正是「不影响前台交互」的实现方式）。

    ``options``（2026-09-19 **参数打包**）：抽取阶段全部**可选增强**配置
    （图生文 / 阅读顺序重排 / VLM 转写，见 `app.ingest.options.ExtractOptions`）。
    为 ``None``（或全 None 的 options）时行为与**各增强接入前逐字相同**。
    配置由调用方解析后传入 —— `ExtractOptions.resolve` 是 async（要读 DB），
    而本函数刻意保持同步纯函数。

    ⚠️ ``options.transcribe`` 是**重**操作（难页 5–25s）⇒ **只在此处（后台清洗）传**。
    历史（2026-09-20 D18 之前）：上传路径另跑一次抽取写 `content_text` 快照，故此处的增强
    **不能**影响那份快照；现在上传路径**已不抽取**（`routers/attachments.py` 只落盘 + 入队），
    `content_text` 就由**本次抽取**顺手写回（见 `process_attachment`）——
    即两轨**同源、只差脱敏**。⚠️ 但「同源」不等于「可合并」：`content_text` **必须保持未脱敏**。

    ⚠️ 本函数的位置参数**只有 ``(data, ext, options)``**，且已由守卫用例冻结 ——
    新增增强请往 ``ExtractOptions`` 加字段。历史教训：连续三次在此加参数
    （`vision_cfg` / `layout_cfg` / `transcribe_cfg`），每次都打掉一批按位置收参的测试替身。
    """
    opts = options or options_mod.ExtractOptions()
    # ⭐ 可观测性（2026-09-19；2026-09-20 扩为**全链路**）：同一个 sink 收集本附件的**全部**
    #    降级说明 —— 两类来源：`transcribe.TranscribeOutcome`（VLM 转写降级，按页）
    #    与 `notes.DegradeNote`（通用：OCR / 表格结构化 / 图生文 / 扫描件页数 / 清洗 / 切块 / 配置）。
    # ⚠️ 用**局部** sink，**刻意不放进 `ExtractOptions`** —— 那是配置语义且不可变，
    #    塞输出通道既不合语义，又会在 `asyncio.to_thread` 下有跨调用共享的隐患。
    degrade_sink: list[Any] = []
    # ⭐ 路径事实出口（D20b）：与 sink **同级、同生命周期**（本次调用），但语义相反 ——
    #    这里记的是"真的走了哪条路"，不是"哪里出问题了"。理由见 `app/ingest/trace.py`。
    trace = trace_mod.Trace()

    def _done(**kw: Any) -> Prepared:
        """本函数的**唯一构造出口**：把路径快照一并带上。

        ⚠️ 为什么必须有它：`prepare` 有 **5 个 return**（4 条 early-return + 成功路径），
        若在每个 `Prepared(...)` 上手写 `path=trace.to_dict()`，**漏掉任一处都不会报错**
        —— 只是那条路径上的附件永远没有路径明细（静默缺失）。收成一处后，
        由一个结构性守卫用例保证"本函数内不得直接调用 `Prepared(`"。
        """
        return Prepared(path=trace.to_dict(), **kw)

    # 几何旁路（F5b，2026-09-22）：逐页收集「逐行文本 + 逐行检测框 + 画布尺寸」。
    # ⚠️ 只走 **OCR 路径**才有内容（图片 / 扫描件 PDF）；文本层 / docx / xlsx 天然没有坐标。
    geoms: list = []
    raw = extract_mod.extract_text(ext, data, opts, sink=degrade_sink, trace=trace, geom=geoms)
    # ⭐ D18（2026-09-20）：**正文快照取图生文之前**的抽取原文。
    #    上传路径已不再抽取（否则同一张图会被 OCR 两次、且卡住上传请求），
    #    故 `content_text` 由这里写回 —— 与清洗块**同一次抽取**，区别只在"是否脱敏"。
    #    ⚠️ 图生文描述**不进快照**：那是模型生成的内容（幻觉风险），只属清洗块那一轨。
    raw_for_snapshot = raw
    # ---- 图生文（step 8）：追加 VLM 画面描述 ----
    # ⚠️ **必须在 `raw is None` 判断之前**：`empty_only` 模式恰恰针对「OCR 抽不出文字」的图片，
    #    而那种情况下 `extract_text` 返回的正是 None —— 若先判 None 就 return，描述永远不会生成。
    if opts.vision is not None and opts.vision.enabled and ext in image_mod.IMAGE_EXTS:
        raw = _append_vision(raw, data, opts.vision, sink=degrade_sink)
        # 路径事实（D20b）：判据是**结果里真的出现了描述前缀**，而不是"配置开着" ——
        # 图生文失败时 `_append_vision` 原样返回、且已进 sink 成为降级说明；
        # 只看 `enabled` 会把它误报成"用了图生文"。
        if raw and vision_mod.CONTENT_PREFIX in raw:
            trace.mark_state(trace_mod.K_VISION, trace_mod.STATE_OK)
        else:
            trace.mark_state(trace_mod.K_VISION, trace_mod.STATE_OFF)
    if raw is None:
        # extract_text 对「无法抽取」与「抽取为空」都返回 None（见 extract 模块说明），
        # 但从流水线视角两者都无需再处理 ⇒ 统一按 skipped 记录，理由里带上扩展名便于排查。
        return _done(skip_reason=f"该类型（{ext}）无可抽取的文本内容（或为空）",
                     degrade_note=_summarize_degrade_notes(degrade_sink))
    if not raw.strip():
        return _done(skip_reason=f"抽取结果为空（{ext}）", raw_chars=len(raw),
                     raw_text=raw_for_snapshot,
                     degrade_note=_summarize_degrade_notes(degrade_sink))

    cleaned = clean_mod.clean_text(raw, sink=degrade_sink)
    if not cleaned.text.strip():
        return _done(
            skip_reason="清洗后无有效文本（可能全为页眉页脚/重复内容）",
            raw_chars=len(raw),
            raw_text=raw_for_snapshot,
            clean_stats=dict(cleaned.stats),
            degrade_note=_summarize_degrade_notes(degrade_sink),
        )
    # 切块参数（**D28/P3 起可配**）：走 `ExtractOptions.chunk`（同步函数拿不到 DB ⇒ 由上层解析好传进来）。
    # ⚠️ `options.chunk is None`（CLI / 单测 / 未传 options）⇒ **逐字回到模块默认**，与接入前行为相同。
    if options is not None and options.chunk is not None:
        _ck = options.chunk
        chunks = chunk_mod.chunk_text(
            cleaned.text, cleaned.headings, sink=degrade_sink,
            target=_ck.target_chars, overlap=_ck.overlap_chars,
            max_chars=_ck.max_chars, min_chars=_ck.min_chars,
        )
    else:
        chunks = chunk_mod.chunk_text(cleaned.text, cleaned.headings, sink=degrade_sink)
    if not chunks:
        return _done(
            skip_reason="切分后无文本块",
            raw_chars=len(raw),
            raw_text=raw_for_snapshot,
            clean_stats=dict(cleaned.stats),
            degrade_note=_summarize_degrade_notes(degrade_sink),
        )
    # 几何映射（F5b）：**逐块**把内容锚回 OCR 源行 ⇒ 归一化坐标（判据不满足 ⇒ None）。
    # ⚠️ 放在这里（不是写库处）是因为：**纯计算**、与 DB 无关，且 `Prepared` 是
    #    "阶段 1–3 的产物（纯计算，不依赖 DB）" ⇒ 保持该性质，写库侧只消费结果。
    chunk_geoms = [geometry_mod.locate(c.content, geoms) for c in chunks]
    return _done(
        chunks=chunks, raw_chars=len(raw), raw_text=raw_for_snapshot,
        clean_stats=dict(cleaned.stats),
        degrade_note=_summarize_degrade_notes(degrade_sink),
        chunk_geoms=chunk_geoms,
    )


def _clean_detail_json(prepared: Prepared) -> str:
    """把**清洗过程明细**序列化成 JSON 文本（D20a，2026-09-20）。

    形态与取值口径见 `models/library.py::Attachment.clean_detail` —— 内容 = `clean_stats`
    （去页眉 / PII 脱敏 / 段落去重计数，即 `clean.CleanResult.stats` **原样透传**）
    ＋ 固定键 `raw_chars`（抽取字符数）/ `chunks`（切块数）。

    ⚠️ 固定键**后写**：万一 `stats` 将来出现同名键，以「权威计数」为准（不静默被 stats 覆盖）。
    ⚠️ `ensure_ascii=False`：该列是**给人看的摘要**（界面展示 / 人工查库排障），
    中文不该被转义成 `\\uXXXX`。
    ⚠️ 本函数**只做序列化、不做判断** —— 写入时机（跳过 / 成功两条路都要写）见调用点。

    形态（2026-09-21 D20b 起）::

        {"raw_chars": 1777, "chunks": 43, "headers_removed": 3, "pii_phone": 2,
         "path": {"extract_path": "pdf_ocr", "ocr_pages": 3, "table_struct": "miss"}}

    - **计数类键**（`clean.CleanResult.stats` 原样透传 + 两个固定键）平铺在**顶层**；
    - **路径事实**统一收在 **`path` 子键**下（键名/取值真源 = `app/ingest/trace.py`）。
      ⚠️ 刻意**嵌套**而不是平铺：路径键里有**字符串**取值（`pdf_ocr` / `miss`），
      与"计数"混在同一层会让"哪些是数、哪些是状态"要靠猜；嵌套也让
      D20a 已上线的前端（只渲染数值键）**无需任何改动就自然忽略它**。
    - `path` 为空 dict ⇒ **不带该子键**（无路径信息的老调用方 / 极端分支）。
    """
    detail: dict[str, Any] = dict(prepared.clean_stats)
    detail["raw_chars"] = prepared.raw_chars
    detail["chunks"] = len(prepared.chunks)
    if prepared.path:
        detail["path"] = dict(prepared.path)
    return json.dumps(detail, ensure_ascii=False)


async def process_attachment(
    db: AsyncSession,
    att: Attachment,
    cfg: embed_mod.EmbedConfig,
    *,
    client: Optional[httpx.AsyncClient] = None,
    worker: Optional[str] = None,
) -> int:
    """完整处理一个附件，**返回落库的块数**（0 表示 skipped）。

    状态推进（本函数负责，阶段函数不管）：

    - 开始 → ``processing``
    - 跳过 → ``skipped`` + ``clean_error`` 记原因
    - 成功 → ``done`` + 清空 ``clean_error``
    - 异常 → ``failed`` + ``clean_error`` 记异常摘要（**不抛给调用方**，
      由 worker 决定重试；见 ``attempts`` / ``next_run_at``）

    ⚠️ **落库前先删旧块**：重跑 / 重传 / 崩溃重试都不会产生重复块。
    """
    # ---- 0) **同内容复用**（2026-10-23）：同一份文件绑到 N 台设备 ⇒ 只跑一次管线 ----
    # 场景：批量生成 100 台设备、共用一份调试指南 PDF ⇒ 100 条 attachments 行共享一个
    # storage_key，而它们的清洗结果**本来就完全相同**（同一份字节）。
    # 上传侧已能复用"当时已 done"的行，但**同批第 2~N 台**在入队时源还没跑完 ⇒ 只能入队。
    # ⇒ 把复用判定**下沉到这里**（处理时再看一次）：前一条跑完后，剩下的直接继承结果，
    #   抽取 / 切块 / 向量化**一次也不重跑**。
    # ⚠️ `src.id != att.id` 必须判：重洗（reclean）时会先清自己的块，若把自己当源会自锁。
    src = await attachment_store.find_clean_source(db, att.storage_key)
    if src is not None and src.id != att.id:
        n = await attachment_store.apply_clean_reuse(db, att, src)
        logger.info(
            "[ingest] 附件 #%s 复用同内容 #%s 的清洗结果（%d 块，未重复抽取）",
            att.id, src.id, n,
        )
        return n

    att.clean_status = CLEAN_PROCESSING
    att.clean_error = None
    # ⚠️ 降级说明也**每次清洗开始时清空** —— 否则上一次的降级信息会挂在本次结果上
    #    （与 `clean_error` 同一取舍：状态列必须只反映**本次**运行的结论）。
    att.clean_note = None
    # ⚠️ 清洗明细**同理清空**（D20a）：它描述的是"本次怎么清洗的"，
    #    残留上一次的数字会让用户拿**旧结果**判断"要不要重洗"（正好与用途相反）。
    #    ⚠️ 与 `clean_note` 的区别：后者只在上方两条**成功但降级**的路上写回，
    #    明细则在**跳过**与**成功**两条路上都写（"为什么没切出块"恰恰最需要它）。
    att.clean_detail = None
    await db.flush()

    # 1) 取扩展名 + 读原始字节（读盘失败按不可处理记，避免整批上传被个别文件拖崩）
    ext = _ext_of(att.storage_key or "")
    try:
        data = await asyncio.to_thread(open_bytes, att.storage_key)
    except Exception as e:  # noqa: BLE001
        return await _mark_skipped(db, att, f"读取文件失败：{type(e).__name__}: {e}")

    # 2) extract → clean → chunk（**线程池**：含 OCR / 图生文等同步 CPU 密集操作）
    #    三类可选增强（图生文 / 阅读顺序 / VLM 转写）在此一次性解析并**打包** ——
    #    `ExtractOptions.resolve` 是 async（要读 DB），而 `prepare` 刻意保持同步纯函数。
    #    ⚠️ 解析失败**不得阻断管线**：`resolve` 内部已逐项吞异常、退化成 None（等价于未启用）。
    #    外层再兜一层，防「打包本身」出意外（如 dataclass 构造异常）。
    #    ⚠️ 打包（2026-09-19）：边界签名从此冻结 —— 再加增强只需往 ExtractOptions 加字段，
    #    不必再改 `prepare` / `extract_text` 签名（历史：连续三次加参数打掉十余处测试替身）。
    # ⭐ 通用降级出口（2026-09-20）：本函数自己产生的降级说明收在这里，
    #    与 `prepare` 汇总出的那句**合并**后写入 `clean_note`（见下方两处赋值）。
    extra_notes: list = []
    try:
        opts = await options_mod.ExtractOptions.resolve(db)
    except Exception as e:  # noqa: BLE001
        logger.warning("[ingest] 抽取配置打包失败，本附件按「无增强」处理：%s", e)
        # ⚠️ 这条**必须上报**：配置解析失败意味着**布局重排 / 表格结构化 / 转写全部静默失效**，
        #    结果与"用户没开这些功能"完全一样，只看日志根本发现不了。
        notes_mod.add(
            extra_notes, "options",
            "抽取配置解析失败，本次按「无增强」处理（布局重排 / 表格结构化 / VLM 转写均未生效）",
        )
        opts = options_mod.ExtractOptions()
    try:
        prepared = await asyncio.to_thread(prepare, data, ext, opts)
    except Exception as e:  # noqa: BLE001
        return await _mark_failed(db, att, f"抽取/清洗失败：{type(e).__name__}: {e}")

    # ⭐ **D18（2026-09-20）**：`content_text`（主应用全文检索的**未脱敏**原文快照）改由
    #    本进程在抽取后写回 —— 上传路径已不再同步抽取（否则同一张图会被 OCR 两次、
    #    且 OCR 超时会卡住上传请求）。**同一份抽取结果**，故不新增任何计算。
    #    ⚠️ 只在拿到原文时赋值：抽取失败/为空时**保留库中原值** —— 重跑一次失败，
    #       不该让全文检索比之前更差（旧值至少还有内容）。
    #    ⚠️ 这是本列的**写入点之一**（另一处是 `seed.py` 造数据）；清洗块仍是脱敏轨，
    #       两者**不要混**（契约见 `TOPICS_contracts.md` 契约 ④）。
    if prepared.raw_text:
        att.content_text = prepared.raw_text

    if prepared.skip_reason is not None:
        # ⭐ 降级说明**不因「跳过」而丢失**：extract 阶段可能已降级
        #    （如扫描件 PDF 每页转写都失败 / OCR 全空），用户仍需知道原因。
        att.clean_note = notes_mod.merge(
            prepared.degrade_note, notes_mod.summarize_notes(extra_notes)
        )
        # 明细**也写**：跳过恰恰是最需要它的情况 —— 用户想知道"抽到几个字符才判成没内容"
        # （`raw_chars=0` ⇒ 抽取全空；`raw_chars` 不小却仍跳过 ⇒ 被清洗/切分整批去掉了）。
        att.clean_detail = _clean_detail_json(prepared)
        logger.info("[ingest] 跳过附件 #%s（%s）：%s", att.id, ext, prepared.skip_reason)
        return await _mark_skipped(db, att, prepared.skip_reason)

    logger.info(
        "[ingest] 附件 #%s（%s）抽取 %d 字符 → 清洗 → %d 块，stats=%s",
        att.id, ext, prepared.raw_chars, len(prepared.chunks), prepared.clean_stats,
    )

    # 3) 编码（网络 IO，直接 await；批量提交在 embed 内完成）
    try:
        vectors = await embed_mod.embed_texts(
            [c.content for c in prepared.chunks], cfg, client=client
        )
    except Exception as e:  # noqa: BLE001
        return await _mark_failed(db, att, f"向量化失败：{type(e).__name__}: {e}")

    # 几何（F5b）：与 `prepared.chunks` 按下标对齐；**补齐 None** 以防上游没给
    # （老构造点 / 替身只传 chunks）⇒ 缺几何只会"没有坐标"，不会错位。
    chunk_geoms = list(prepared.chunk_geoms) + [None] * (
        len(prepared.chunks) - len(prepared.chunk_geoms)
    )

    if len(vectors) != len(prepared.chunks):
        return await _mark_failed(
            db, att,
            f"向量条数不符：{len(prepared.chunks)} 块 vs {len(vectors)} 条向量",
        )

    # 4) 幂等落库（先删后插）
    try:
        # 图生文标记（step 8）：只对**含描述**的块写 meta_json —— 双标记的「机器可辨」那一半
        # （人可辨的那一半是内容前缀 `[图片描述]`），见 `_chunk_meta` 的说明。
        vision_meta = (
            vision_mod.source_meta(opts.vision.model)
            if opts.vision is not None and opts.vision.enabled
            else None
        )
        await db.execute(
            delete(AttachmentCleanChunk).where(
                AttachmentCleanChunk.attachment_id == att.id
            )
        )
        db.add_all([
            AttachmentCleanChunk(
                attachment_id=att.id,
                seq=c.seq,
                content=c.content,
                tokens=c.tokens,
                heading_path=c.heading_path,
                # meta_json：块级元信息快照（据 unstructured 的「保留原始元素」做法，
                # 见调研 §二-7）。**2026-09-21（F5a）起每个块都写** —— `block_type` /
                # `is_table` 由切分阶段的**结构判定**传递而来（表格保护 T3 落地后，
                # `chunk._segments` 已确切知道哪一段是表格，无需再猜）。
                # ⚠️ **页号 / 坐标仍然拿不到**：extract 只产纯文本，几何信息在**抽取阶段**就丢了
                #    （切块发生在清洗后的纯文本上）⇒ 这是 `bbox` 做不了的原因，已拆为 **F5b**，
                #    与"表格边界拿不到"**不是**同一件事（后者已随 T3 解决）。
                meta_json=_chunk_meta(c, vision_meta, geom=gm),
                embedding=vec,
                # 块级向量指纹（迁移 0055）：记**本次实际使用的模型** ⇒ 换模型后能精确判出
                # 哪些块过期（见 `app/ingest/fingerprint.py`）。⚠️ 这是该列的**唯一写入点**。
                # 无向量时留 NULL —— 与「有向量但模型未知（老块）」靠 embedding 列区分。
                embedding_model=(cfg.model if vec is not None else None),
            )
            for c, vec, gm in zip(prepared.chunks, vectors, chunk_geoms)
        ])
        await db.flush()
    except Exception as e:  # noqa: BLE001
        return await _mark_failed(db, att, f"写库失败：{type(e).__name__}: {e}")

    att.clean_status = CLEAN_DONE
    att.clean_error = None
    # ⭐ **T2 可观测性（2026-09-19）＋ 全链路降级（2026-09-20）**：清洗成功 ≠ 一切正常 ——
    #    OCR 超时 / 表格结构化失败 / 图生文失败 / VLM 转写降级 都可能已**静默发生**。
    #    合并写进 `clean_note` 供 UI 显著提示（无降级时为 None）。
    #    ⚠️ 这是本列**唯一**写入点，勿散落到别处（单一真源）。
    att.clean_note = notes_mod.merge(
        prepared.degrade_note, notes_mod.summarize_notes(extra_notes)
    )
    # ⭐ **清洗过程明细（D20a，2026-09-20）**：这些数（抽取字符数 / 切块数 / 去页眉 / 脱敏 /
    #    去重）**本来只进上面那行日志** ⇒ 用户看不到"这个文件到底怎么清洗的"。
    #    落库后即可在「清洗状态」页展示，供判断是否值得重洗。
    #    ⚠️ 写入点共 2 处（此处 + 上面 `skip_reason` 分支），与本列的清空点**同源**。
    att.clean_detail = _clean_detail_json(prepared)
    await db.flush()
    # ⚠️ `worker` 形参此前**声明并被 worker.py:609 传值、但函数体内从未使用**（审计 P2 发现）
    # ⇒ 典型「传了不生效」的假接口：调用方以为执行者标识已留痕，实际被静默丢弃。
    # 现真正用起来：worker 是长驻进程，出问题时「这个附件是哪台 worker 处理的」
    # 是排查多实例/多 worker 场景的第一问，此前日志答不了。
    # 传 None（测试与回填脚本直调）时退化为旧格式，不加前缀。
    _who = f"[{worker}] " if worker else ""
    logger.info("%s[ingest] 附件 #%s 完成：%d 块已入库%s", _who, att.id, len(prepared.chunks),
                f"｜⚠️ {att.clean_note}" if att.clean_note else "")
    return len(prepared.chunks)


async def _mark_skipped(db: AsyncSession, att: Attachment, reason: str) -> int:
    att.clean_status = CLEAN_SKIPPED
    att.clean_error = reason[:1000]
    await db.flush()
    return 0


async def _mark_failed(db: AsyncSession, att: Attachment, reason: str) -> int:
    # B2-01：写库异常后会话可能已 aborted（PG 事务不可继续）——先 flush 试写，
    #   失败则 rollback 并重取 att 再写（否则 PendingRollbackError 穿透，失败态永不落库）。
    att.clean_status = CLEAN_FAILED
    att.clean_error = reason[:1000]
    try:
        await db.flush()
    except Exception:  # noqa: BLE001
        await db.rollback()
        fresh = await db.get(Attachment, att.id) if att.id is not None else None
        if fresh is not None:
            fresh.clean_status = CLEAN_FAILED
            fresh.clean_error = reason[:1000]
            await db.flush()
    # ⚠️ 不 re-raise：worker 依 ``IngestJob.attempts`` 决定是否重试，
    #    编排层把「失败」表达为状态而非异常，避免异常穿透打断整批任务。
    logger.warning("[ingest] 附件 #%s 失败：%s", att.id, reason)
    return 0


async def clear_chunks(db: AsyncSession, attachment_id: int) -> int:
    """清空某附件的清洗块（重算入口用）。返回删除行数。"""
    result = await db.execute(
        delete(AttachmentCleanChunk).where(
            AttachmentCleanChunk.attachment_id == attachment_id
        )
    )
    return result.rowcount or 0  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）


async def reembed_attachment(
    db: AsyncSession,
    att: Attachment,
    cfg: embed_mod.EmbedConfig,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> int:
    """**只重算向量**：读回该附件**已有**的块 → 重新编码 → 更新 ``embedding`` / ``embedding_model``。

    返回重算的块数（``0`` = 没有需要重算的块 ⇒ **no-op，不算失败**）。

    **与 ``process_attachment`` 的分工**：本函数**不重抽取、不重切分、不改 ``clean_status``**
    —— 文本一字不变。**仅换 embedding 模型时用它**（跳过 OCR/解析，快得多）；
    换了切分规则、或怀疑抽取本身有问题时，才需要走全流程。

    **挑选口径必须与 ``app/ingest/fingerprint.py`` 同源**（否则"该重算哪些"两处会分叉）：
    只挑 ``embedding IS NOT NULL`` 且 ``embedding_model`` 为 NULL **或** ≠ 当前模型 的块。
    ⚠️ **无向量的块（``embedding IS NULL``）刻意不动** —— 那是"从未编码"（曾未启用 embedding），
    属全流程粒度的职责；把它算作"过期"会让指纹**永远**显示需重洗。

    ⚠️ 成功后**必须同时写** ``embedding_model = cfg.model``：这是该列的两个写入点之一
    （另一处是 ``process_attachment`` 落块）。漏写 ⇒ 本次重算在指纹上**看不出来**，
    界面会一直提示"需重洗"，而实际已经重算过（静默不自洽）。
    """
    chunks = (
        await db.execute(
            select(AttachmentCleanChunk)
            .where(
                AttachmentCleanChunk.attachment_id == att.id,
                AttachmentCleanChunk.embedding.is_not(None),
                or_(
                    AttachmentCleanChunk.embedding_model.is_(None),
                    AttachmentCleanChunk.embedding_model != cfg.model,
                ),
            )
            .order_by(AttachmentCleanChunk.seq)
        )
    ).scalars().all()
    if not chunks:
        logger.info("[ingest] 附件 #%s 无需重算向量（无过期块）", att.id)
        return 0

    vectors = await embed_mod.embed_texts([c.content for c in chunks], cfg, client=client)
    if len(vectors) != len(chunks):
        # 条数不符 ⇒ **整体失败**（不部分写入）：否则会留下"哪几块是新模型"无法解释的混合态
        raise RuntimeError(f"向量条数不符：{len(chunks)} 块 vs {len(vectors)} 条向量")
    # ⚠️ **用「显式 UPDATE」而不是「逐对象赋值 + flush」**（2026-09-18 晚改，起因见当日日志「四十·补7」）：
    #    服务 worker 路径下**稳定复现**过「写入 524 块后仍有 126 块待重算」（自检日志打出）。
    #    残留块的特征：``embedding`` 非 NULL、该附件**行数与 ``max(id)`` 均未变**、
    #    **无重复 ``(attachment_id, seq)``**、``created_at`` 是老值
    #    ⇒ 排除「被重建」「被别人覆盖」「并发冲突」，结论是**那 126 行的 UPDATE 根本没发出**。
    #    而 ORM 只在对象被判为 dirty 时才发 UPDATE——这条依赖在两个进程里表现不一致
    #    （同一函数、同一批数据、同一 session 结构：脚本进程写全，服务进程漏）。
    #    显式 UPDATE 与 ORM 的脏判定**完全解耦**，逐块一条 ``WHERE id = ?``，行为确定、不可能漏行。
    #    代价：524 块约 0.5s 往返，相对 embedding 计算（10s+）可忽略。
    #    ⚠️ 副作用：**不再同步 ORM 对象的内存状态** ⇒ 调用方不要假设 ``chunk.embedding_model`` 已更新
    #    （本函数后续只用 SQL 聚合自检，不读这些对象）。
    for c, vec in zip(chunks, vectors):
        await db.execute(
            update(AttachmentCleanChunk)
            .where(AttachmentCleanChunk.id == c.id)
            .values(embedding=vec, embedding_model=cfg.model)
        )
    await db.flush()

    # ⚠️ **写后自检**（2026-09-18 加，起因见当日日志「四十一」）：在同事务内再数一次
    #    「该附件仍待重算的块数」。正常恒为 0；**非 0 就是本次漏块** —— 它把
    #    「重算完了、界面却还提示需重洗」这种最难查的形态，变成一个日志里的数字。
    #    此前没有这行，只能靠「对比两次重算的耗时」这类间接线索去猜。
    #    口径必须与上面的挑块条件**逐字同源**（有向量 + 模型 NULL 或 ≠ 当前），否则自检会自己骗自己。
    left = (
        await db.execute(
            select(func.count())
            .select_from(AttachmentCleanChunk)
            .where(
                AttachmentCleanChunk.attachment_id == att.id,
                AttachmentCleanChunk.embedding.is_not(None),
                or_(
                    AttachmentCleanChunk.embedding_model.is_(None),
                    AttachmentCleanChunk.embedding_model != cfg.model,
                ),
            )
        )
    ).scalar() or 0
    if left:
        logger.warning(
            "[ingest] 附件 #%s 只重算向量：写入 %d 块后**仍有 %d 块待重算**（模型 %s）"
            " —— 挑块与写库不一致，请查！",
            att.id, len(chunks), left, cfg.model,
        )
    else:
        logger.info(
            "[ingest] 附件 #%s 只重算向量完成：写入 %d 块，写后无残留（模型 %s）",
            att.id, len(chunks), cfg.model,
        )
    return len(chunks)
