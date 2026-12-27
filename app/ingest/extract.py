"""附件内容文本抽取（D-18 全文检索基础，2026-09-06；2026-09-17 迁入 ingest 包）。

**迁移说明**：本模块原为 `app/text_extract.py`（step 2「抽取层」）。迁移是**等价搬家**
——函数名、常量、判定顺序、返回值语义逐字不变；`app/text_extract.py` 转为薄壳 re-export，
既有调用方（`routers/attachments.py` / `seed.py` / `scripts/backfill_content_text.py`）零改动。

目的：把可抽取文本的附件内容落进 ``attachments.content_text``（可空 TEXT），
使 GET /attachments?q= 与 GET /attachments/archive?q= 的 ILIKE 匹配扩展到
**文件内容**，而不只是 title / original_name。

支持范围（按扩展名，**2026-09-17 大幅扩展**）：
- .txt / .md / .csv          ：直接解码（UTF-8 优先，GBK 兜底，errors=replace）
- .pdf                       ：pypdf 逐页抽取；**文本层不足时自动降级为「渲染 + OCR」**
                               （pypdfium2 渲染 → `image.ocr_text`，支持纯图片扫描件）
- .docx / .pptx              ：stdlib zipfile 读 OOXML 里 `<w:t>` / `<a:t>` 文本
- .xlsx                      ：openpyxl read_only 逐单元格值
- **.xls（老 Excel）**        ：xlrd（BIFF 格式）
- **.doc / .ppt（老 Office）** ：olefile 读 OLE2 stream + 可打印文本打捞（**降级方案**，
                               质量有限，详见 `_salvage_text` 的说明）
- .png/.jpg/.jpeg/.gif/.webp/.bmp/.tif/.tiff/.heic/.heif/.avif
                             ：**OCR 识别**（RapidOCR；实现见 `app/ingest/image.py`）
- **相机 RAW（.cr2/.nef/.arw/…）**：**只存不抽**（返回 None）——
  理由：RAW 是传感器原始数据，需 demosaic（CPU 数秒/张、内存数百 MB）且业务上
  「按内容搜 RAW 照片」需求低；**允许上传与存储**，但不进 OCR 管线。
- 压缩包（.zip/.rar/.7z）      ：无可靠抽取手段，返回 None

设计约束：
- **抽取失败绝不阻断上传/保存**：调用方须 try/except 包裹，本模块内部也全量兜底；
- **大小护栏按类型分级**（2026-09-17 起，见 `_input_limit`）—— 原单一 4MB 护栏会把
  说明书/手册类 PDF（普遍 10–50MB）整体拦掉且**静默**，实测一份 15.7MB 手册
  可抽出 22.7 万字符、信息量极大却被丢弃；
- 抽取结果截断到 `_MAX_TEXT_CHARS`，避免超大文档撑爆 TEXT 列与 ILIKE 扫描；
- **乱码防御**（`_looks_garbled`）：pypdf 对某些嵌入/繁体字体会产出大量 `U+FFFD`，
  若直接入库会**污染检索**（连 embedding 都会被噪声带偏）⇒ 超阈值时判为抽取失败；
- 纯函数（bytes in, str/None out），不接触存储层 —— 调用方自行决定何时读文件。
- ⚠️ **本模块只按扩展名分派**，不做魔数复核（格式识别真源 = `app/ingest/magic.py`）。
  原因：抽取侧改判会让「改名文件」拿到与上传准入不一致的结果，而 `detect_type`
  目前尚无调用方。**接入抽取路由时再显式接线**，不要在此处隐式改判。

**仍未纳入的一项**：
- HTML 抽取：当前无任何 owner_type 白名单开放 `.html` 上传，uploads/ 实测 0 个文件，
  实现即死代码；且开放前须先评估 `/uploads` 同源 XSS。（见方案 §6 step 2 偏差记录）

**图片 OCR（2026-09-17 补齐）**：选型为 **RapidOCR** 而非 tesseract —— 后者需系统级二进制，
**进不了 `requirements.txt`**，与「requirements.txt 是唯一依赖真源」的项目硬规矩冲突。
OCR 能力全部实现在 `app/ingest/image.py`，本模块只做分派。
"""
from __future__ import annotations

from typing import Optional

import io
import logging
import re
import zipfile

from . import crosspage as crosspage_mod  # 跨页表格合并（D7，2026-09-22）
from . import geometry as geometry_mod  # 块级几何旁路（F5b，2026-09-22）
from . import image, magic
from . import options as options_mod
from . import notes as notes_mod  # 降级说明的统一出口（2026-09-20）
from . import table_struct as table_struct_mod
from . import region_route as region_route_mod
from . import table_candidate as table_candidate_mod
from . import table_multi as table_multi_mod
from . import trace as trace_mod  # 抽取**路径**的结构化出口（D20b，2026-09-21）
from . import transcribe as transcribe_mod

logger = logging.getLogger("app.ingest.extract")

# --- 大小护栏（**按类型分级**，2026-09-17）-----------------------------------
# 历史：曾是单一 `_MAX_INPUT_BYTES = 4MB`。实测该值会把 15.7MB 的 PDF 手册
# 整体拦掉（绕过护栏可抽出 22.7 万字符）⇒ 按类型放宽。
# ⚠️ 数值须 ≥ 上传上限（`config.MAX_UPLOAD_BYTES`），否则「已合法上传却搜不到内容」。
# 2026-12-17 上传上限放到 100MB ⇒ 三类可抽取上限同步放到 100MB（能上传就必须能抽取，
# 否则 65–100MB 的 PDF/Office/文本会静默跳过、只标 skipped）；RAW 仍 128MB（仅存不抽）。
_MAX_TEXT_BYTES = 100 * 1024 * 1024        # 纯文本：100MB（与上传上限同值；产出另受 _MAX_TEXT_CHARS 截断）
_MAX_OFFICE_BYTES = 100 * 1024 * 1024      # OOXML / OLE2：100MB
_MAX_PDF_BYTES = 100 * 1024 * 1024         # PDF：100MB（手册/说明书常 10–50MB）
_MAX_RAW_BYTES = 128 * 1024 * 1024         # RAW：128MB（单张 20–60MB，留余量；仅存储不抽取）

# 抽取结果上限（字符）：足够覆盖常规文档正文，防 TEXT 列膨胀
_MAX_TEXT_CHARS = 300_000

# --- 乱码防御阈值 -------------------------------------------------------------
#: 抽样检测的字符数（只测前 N 字符即可判定，避免长文本 O(n) 全扫）
_GARBLED_SAMPLE = 4000
#: 样本短于此长度**不做判定** —— 统计判据需要样本量；且短文本（如 3 个字符里 1 个替换符）
#: 的比例毫无意义，极易误伤（历史用例 `b"\xff\xfe\x00\x01\xff"` 就是这种短样本）。
_GARBLED_MIN_SAMPLE = 20
#: `U+FFFD`（替换符）占比阈值。取 30%：正常中文文档≈0；
#: 而字体编码缺失的 PDF（实测繁体主板手册）可达 35%+，留有余量。
_GARBLED_FFFD_RATIO = 0.30
#: 私用区（PUA, U+E000–U+F8FF）占比阈值。**刻意比替换符严得多（5%）** ——
#: PUA 字符在正常文本里几乎不可能出现（本项目的业务文本更是如此），
#: 而它是「字体子集乱码」的强特征，故阈值低才拦得住。
_GARBLED_PUA_RATIO = 0.05

# --- PDF 扫描件判定与 OCR ------------------------------------------------------
#: 文本层字符数低于「页数 × 此值」⇒ 视为扫描件，转渲染 + OCR
_PDF_TEXT_MIN_PER_PAGE = 20
#: 扫描件 PDF 页数上限：**0 = 全部页（默认）**；>0 = 只 OCR **前 N 页**（每页 ≈2–3s）。
#: ⭐ **D28/P2 起可配**：真源 = 注册表 `ocr.pdf_max_pages`（钳制 0–200，0 = 全部页），
#: 经 `ExtractOptions.ocr` 传进来（`_pdf_ocr_text` 是同步函数、拿不到 DB）；
#: 本常量只是**无 options 时**（CLI / 单测）的回落值。
_PDF_OCR_MAX_PAGES = image.DEFAULT_PDF_OCR_MAX_PAGES
#: 渲染缩放（2.0 ≈ 144 DPI，是 OCR 精度与耗时的折中）
_PDF_RENDER_SCALE = 2.0

_TEXT_EXTS = {".txt", ".md", ".csv"}
_STRUCT_EXTS = {".pdf", ".docx", ".pptx", ".xlsx"}
#: OLE2 老格式：.xls 走 xlrd，.doc/.ppt 走 office 降级打捞
_OLE2_EXTS = {".doc", ".xls", ".ppt"}
_XML_TAG = re.compile(r"<[^>]+>")


def _input_limit(ext: str) -> int:
    """该扩展名的入参字节上限（**分级**）。

    | 类型 | 上限 | 依据 |
    |---|---|---|
    | 图片（含 HEIC/TIFF） | `image.OCR_MAX_INPUT_BYTES` | 手机原图常在 3–15MB；且**必须 ≥ 上传上限**，否则「已合法上传的图片搜不到内容」 |
    | PDF | 100MB | 说明书/手册普遍 10–50MB；与上传上限同值（能上传就能抽取） |
    | Office（新老） | 100MB | 与上传上限同值（避免 65–100MB 文档静默跳过） |
    | 纯文本 | 100MB | 与上传上限同值（产出另受 `_MAX_TEXT_CHARS` 截断） |
    | RAW | 128MB | 仅存储不抽取（护栏只用于「别把巨物读进内存」，此处实际不读） |
    """
    if ext in image.IMAGE_EXTS:
        return image.OCR_MAX_INPUT_BYTES
    if ext == ".pdf":
        return _MAX_PDF_BYTES
    if ext in _STRUCT_EXTS or ext in _OLE2_EXTS:
        return _MAX_OFFICE_BYTES
    if ext in magic.RAW_EXTS:
        # ⚠️ RAW 实际不抽取（`supported_ext` 返回 False）⇒ 本值不影响行为；
        # 登记它是为了「护栏表」语义完整，避免被误读成 8MB（见 `_MAX_RAW_BYTES` 注释）。
        return _MAX_RAW_BYTES
    return _MAX_TEXT_BYTES


def supported_ext(ext: str) -> bool:
    """该扩展名是否**可能**产出内容文本（不含「依赖缺失才失败」的判断）。

    ⚠️ 相机 RAW **刻意返回 False** —— 它允许上传与存储，但设计上不做内容抽取。
    """
    e = ext.lower()
    return e in _TEXT_EXTS | _STRUCT_EXTS | _OLE2_EXTS | image.IMAGE_EXTS


def _looks_garbled(text: str) -> bool:
    """乱码检测：替换符 / 私用区字符占比超阈值。

    场景：pypdf 对缺少 ToUnicode 映射的嵌入字体（尤其**繁体**文档）会产出大量
    `U+FFFD`。这类文本若入库，会**污染全文检索**（ILIKE 匹配不到有用词）
    并**带偏 embedding**（向量被噪声主导）—— 表现为「该文件搜不到」而不是报错。
    ⇒ 宁可判为抽取失败（附件标 `skipped`），也不产出垃圾块。
    """
    sample = text[:_GARBLED_SAMPLE]
    if len(sample) < _GARBLED_MIN_SAMPLE:
        return False   # 样本过短：统计判据不适用（见 _GARBLED_MIN_SAMPLE 的说明）
    n = len(sample)
    pua = sum(1 for ch in sample if "\ue000" <= ch <= "\uf8ff")
    fffd = sample.count("\ufffd")
    pua_ratio, fffd_ratio = pua / n, fffd / n
    if pua_ratio > _GARBLED_PUA_RATIO or fffd_ratio > _GARBLED_FFFD_RATIO:
        logger.warning(
            "抽取出疑似乱码（替换符 %.1f%% / 私用区 %.1f%%）⇒ 判为失败",
            fffd_ratio * 100, pua_ratio * 100,
        )
        return True
    return False


def extract_text(
    ext: str,
    data: bytes,
    options: options_mod.ExtractOptions | None = None,
    *,
    sink: list | None = None,
    trace: "trace_mod.Trace | None" = None,
    geom: list | None = None,
) -> str | None:
    """从文件字节中抽取纯文本；不可抽取/失败/超限返回 None（绝不抛异常）。

    ``geom``（**F5b，2026-09-22，keyword-only**）：**几何旁路**出口 —— 逐页收集
    `geometry.PageGeom`（逐行文本 + 逐行检测框 + 画布尺寸），供上层把"块"锚回"原文位置"。
    ⚠️ 与 ``sink``（只收坏消息）/ ``trace``（路径事实）**并列的第三个出口**：本出口收的是
    **几何事实**，语义上是"这次到底拿没拿到可用的坐标"。
    ⚠️ **只在页面文本仍等于 OCR 原文时收集**：表格结构化与 VLM 转写会**替换**页文本
    （转写结果**根本没有坐标**）⇒ 收下来的框会与实际内容**错位**且不报错，故宁可整页不收。
    ⚠️ 刻意**不加位置参数**、默认 ``None`` ⇒ 行为与接入前**逐字相同**（同 `sink`/`trace` 的约定）。

    ``sink``（2026-09-19，**keyword-only**）：**降级**出口 —— 透传给 `_maybe_transcribe` /
    `_maybe_struct_table` / `_pdf_text`，收集「没做成 / 被打折扣」的说明，
    供上层写 `attachments.clean_note`。判据纪律 = **只收降级、不收正常**（见 `notes.py`）。

    ``trace``（D20b，2026-09-21，**keyword-only**）：**路径事实**出口 —— 记录"这一次到底
    走了哪条路"（文本层 / OCR / 扫描件 OCR / 结构化解析）、OCR 页数、表格结构化是否生效、
    是否用了 VLM 转写。供上层写 `attachments.clean_detail`。
    ⚠️ 与 ``sink`` **语义相反、刻意分成两个出口**：``sink`` 只收"坏消息"，
    ``trace`` 记的是**事实**（"走了 OCR"本身不是问题）；混在一起会让"有没有降级"失去意义。
    ⚠️ 也**不是**配置开关的抄本 —— 记的是「真的做了吗」，例：表格结构化**启用但没识别出表格**
    记 `off`（事实），不把 `enabled=1` 抄成"做了"。
    ⚠️ 刻意**不加位置参数**（该函数位置参数已由守卫用例冻结，见文末说明）；
    keyword-only 不破坏任何现有调用，默认 ``None`` ⇒ 行为与接入前逐字相同。

    ``options``（2026-09-19 **参数打包**）：抽取阶段的**全部可选增强配置**，
    见 `app.ingest.options.ExtractOptions`。为 ``None``（或全 None 的 options）时
    行为与**各项增强接入前逐字相同**。

    各增强的作用范围：
    - ``layout``（F3 阅读顺序重排）/ ``transcribe``（F7 VLM 转写）**只作用于走 OCR 的路径**
      （图片 / 无文本层的扫描件 PDF）。
    - ⚠️ **有文本层的 PDF 不受它们影响** —— 它走 `pypdf`，行的先后由 PDF 自身内容流决定。
    - ⚠️ ``transcribe`` 是**重**操作（难页 5–25s）⇒ **只应在后台清洗链路里传**
      （2026-09-20 D18 之前，上传路径那条 `content_text` 快照也走本函数、但刻意不传；
      现在上传路径**完全不抽取**了，回填脚本 `backfill_content_text.py` 仍刻意不传）。

    ⚠️ 本函数的位置参数**只有 ``(ext, data, options)``**，且已由守卫用例冻结 ——
    新增增强请往 ``ExtractOptions`` 加字段，**不要**在这里加参数
    （历史：连续三次因边界加参数而打掉十余处测试替身）。
    """
    opts = options or options_mod.ExtractOptions()
    try:
        ext = (ext or "").lower()
        if not data or len(data) > _input_limit(ext):
            return None
        text: str | None = None

        # 记「走了哪条路」—— 只写一次、各分支各写自己的（**事实**，非配置）。
        # ⚠️ 用局部小函数而非在每个分支写 `if trace is not None`：分支有 5 处，
        #    重复判空既啰嗦、也容易在某支漏写（漏记**不会报错**）。
        def _set_path(path: str) -> None:
            if trace is not None:
                trace.set_path(path)

        if ext in _TEXT_EXTS:
            _set_path(trace_mod.PATH_TEXT)
            text = _decode(data)
        elif ext in image.IMAGE_EXTS:
            # 图片无文本层可抽，只能 OCR（实现与护栏见 app/ingest/image.py）
            _set_path(trace_mod.PATH_OCR)
            # ⚠️ 取 `ocr_result`（而非 `ocr_text`）是为了把**逐行置信度**带出来 ——
            #    「难页」判据 ④（低置信度行占比）需要它，见 `transcribe.should_transcribe`。
            # ⚠️ `image.ocr_result` 只收 layout（不打包）：它只消费这一项，
            #    且 image 是 vision/transcribe 的下游，依赖 options 会成环（见 options 模块说明）。
            #
            # 🔴 P1-7 修订（2026-10-03）：**这里刻意不传 `notes=sink`**。
            # 降级上报的**唯一通道是下面那行 `add_from(sink, "ocr", ocr.note)`** ——
            # 它一直都在，只是此前 `ocr.note` 恒 None 才不生效（那才是 P1-1 的真缺陷）。
            # 若这里再传 `notes=sink`：
            #   ① 同一个降级会**被上报两次**（一次由 ocr_result 内部直写 sink，
            #      一次由下面这行读 `ocr.note` 再写）⇒ `clean_note` 出现重复条目；
            #   ② 所有 `monkeypatch.setattr(..., "ocr_result", ...)` 的**既有桩**都是
            #      两参签名 `(data, layout_cfg=None)`，多传一个 `notes=` 关键字会让它们
            #      抛 `TypeError` —— 而该 `TypeError` 会被 `ocr_result` 外的宽 `except`
            #      **静默吞成 `return None`**，表现为「OCR 突然认不出字」且**无任何报错**
            #      （2026-10-03 实测：`test_layout` / `test_transcribe` 四条用例因此变红）。
            # ⇒ 保持「返回值单通道」比「多路通道」更稳，也更符合「既有调用点零影响」纪律。
            ocr = image.ocr_result(data, opts.layout)
            # ⭐ 降级上报（2026-09-20）：OCR 侧的「没做成 / 被打折扣」**必须留痕**。
            #    否则「一个字都没识别出来」会被下游的图生文（`empty_only` 恰因 OCR 为空而触发）
            #    包装成「有内容的成功」—— 界面显示已清洗、库里却搜不到任何内容（实锤事故）。
            notes_mod.add_from(sink, "ocr", ocr.note)
            # 表格结构化（S3，2026-09-20）：成功则用 **Markdown 表格替换**该页文本；
            # 未启用 / 未识别出表格 / 失败一律返回 None ⇒ 下面沿用原路径，行为与接入前一致。
            gstats: dict = {}
            text = _maybe_struct_table(data, ocr, opts.table, sink=sink, trace=trace, stats=gstats)
            if text is None:
                text = _maybe_transcribe(data, ocr.text, opts.transcribe,
                                         scores=ocr.scores, sink=sink, trace=trace)
            # 几何旁路（F5b）：**只有页文本仍等于 OCR 原文**才收（见 `extract_text` 的 ``geom`` 说明）。
            if text == ocr.text:
                geometry_mod.collect(geom, 1, ocr)
            elif gstats.get("routed"):
                # R-0345：路由后的页文本 ≠ OCR 原文，但块仍可定位（正文按原框、表格块按表格区框）
                geometry_mod.collect_from_text(geom, 1, ocr, text)
        elif ext == ".pdf":
            text = _pdf_text(data, opts, sink=sink, trace=trace, geom=geom)
        elif ext == ".docx":
            _set_path(trace_mod.PATH_STRUCT)
            text = _docx_text(data)
        elif ext == ".pptx":
            _set_path(trace_mod.PATH_STRUCT)
            text = _pptx_text(data)
        elif ext == ".xlsx":
            _set_path(trace_mod.PATH_STRUCT)
            text = _xlsx_text(data)
        elif ext in _OLE2_EXTS:
            _set_path(trace_mod.PATH_STRUCT)
            text = _ole2_text(data, ext)
        if not text:
            return None
        text = re.sub(r"[ \t\r\f\v]+", " ", text).strip()
        if _looks_garbled(text):
            return None
        return text[:_MAX_TEXT_CHARS] or None
    except Exception as e:  # noqa: BLE001  抽取失败不阻断业务
        logger.warning("内容抽取失败（ext=%s）：%s", ext, e)
        return None


def _decode(data: bytes) -> str | None:
    """纯文本解码：**先按 BOM 判编码**，再 UTF-8 → GBK 兜底，最后 errors=replace。

    ⚠️ BOM 必须**先判**：`b"\\xff\\xfe…"` 是 UTF-16LE BOM，用 utf-8/gbk 解都会产出
    满屏 `U+FFFD` —— 旧实现把这当作「部分可读」交出垃圾文本。
    （本改动由既有用例 `test_extract_undecodable_bytes_uses_replace_not_failure` 的样本暴露：
    它的输入 `b"\\xff\\xfe\\x00\\x01\\xff"` 实为**带 BOM 的 UTF-16LE 文本**。）
    """
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", errors="replace")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        # ⚠️ 用显式 "utf-16-le"/"utf-16-be" 而非通用 "utf-16"：
        # 通用名会**再**吃一次 BOM（上面已剥掉），导致首个字符丢失。
        return data[2:].decode(
            "utf-16-le" if data[:2] == b"\xff\xfe" else "utf-16-be", errors="replace"
        )
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# --- PDF：文本层 + 扫描件 OCR 降级 ---------------------------------------------
def _pdf_text_layer(data: bytes) -> str | None:
    """pypdf 逐页抽文本层（原 `_pdf_text` 的逻辑，原样保留）。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415  可选依赖，缺失时跳过
    except ImportError:
        logger.info("pypdf 未安装，PDF 内容跳过抽取（pip install pypdf 可启用）")
        return None
    reader = PdfReader(io.BytesIO(data))
    pages = [(p.extract_text() or "") for p in reader.pages]
    return "\n".join(pages) if any(pages) else None


def _pdf_text(
    data: bytes,
    options: options_mod.ExtractOptions,
    *,
    sink: list | None = None,
    trace: "trace_mod.Trace | None" = None,
    geom: list | None = None,
) -> str | None:
    """PDF 抽取：**先文本层，文本层不足则渲染 + OCR**。

    为什么要降级：扫描件/影印版 PDF 没有文本层（或只有零星页码），
    原实现直接返回 None ⇒ 附件标 skipped、内容永久搜不到。
    这里用 pypdfium2 渲染页面再走既有 OCR 能力。

    ``options`` 里的 ``layout`` / ``transcribe`` 只作用于**降级后的 OCR 分支**
    （有文本层时直接返回）。

    ⚠️ 页数上限 `ocr.pdf_max_pages`（**默认 0 = 全部页**，2026-12-17 起；此前固定 30 页）：
    填 N 时只 OCR 前 N 页（每页 OCR ≈ 2–3s），不设限会让一个几百页的扫描件把 worker 占住
    十几分钟。⚠️ **开了 VLM 转写后成本量级会变**（难页 5–25s/页）⇒ 页数多且全难时可达
    数十分钟，配置界面必须如实提示。
    """
    text = _pdf_text_layer(data)
    if text:
        # 粗略判定：平均每页字符数达标 ⇒ 认为是「有文本层」的正常 PDF
        try:
            from pypdf import PdfReader  # noqa: PLC0415

            n_pages = len(PdfReader(io.BytesIO(data)).pages)
        except Exception:  # noqa: BLE001
            n_pages = 1
        if n_pages <= 0 or len(text.strip()) >= n_pages * _PDF_TEXT_MIN_PER_PAGE:
            # 路径事实（D20b）：这一支 = **文本层可用**，没走 OCR（也就没花 OCR/转写的钱）。
            if trace is not None:
                trace.set_path(trace_mod.PATH_PDF_TEXT)
            return text
        logger.info("PDF 文本层偏少（%d 字 / %d 页）⇒ 尝试渲染 + OCR", len(text.strip()), n_pages)
    # 落到 OCR 分支：**无论 OCR 最终成不成功**，路径事实都是「走了扫描件 OCR」
    # （失败原因由 `sink` 的降级说明交代 —— 两个出口各管一半，别在这里重复叙述失败）。
    if trace is not None:
        trace.set_path(trace_mod.PATH_PDF_OCR)
    return _pdf_ocr_text(data, options, sink=sink, trace=trace, geom=geom) or text


def _ocr_page_count(total_pages: int, max_pages: int) -> int:
    """扫描件 PDF 本次要 OCR 的页数：``max_pages <= 0`` ⇒ **全部页**（默认）；否则取 min(总页数, 上限)。

    ⚠️ 单独抽成纯函数：`0 = 全部页` 的语义（2026-12-17 默认改全部页）要有直接单测钉住，
    不能只靠 `_pdf_ocr_text` 里那一行 `if`（改错成 `min(0, n)=0` 会让扫描件整篇无内容）。
    """
    if max_pages <= 0:
        return total_pages
    return min(total_pages, max_pages)


def _pdf_ocr_text(
    data: bytes,
    options: options_mod.ExtractOptions,
    *,
    sink: list | None = None,
    trace: "trace_mod.Trace | None" = None,
    geom: list | None = None,
) -> str | None:
    """扫描件 PDF：pypdfium2 渲染每页 → 复用 `image.ocr_text`（含逐页顺序重排 + 可选 VLM 转写）。"""
    try:
        import pypdfium2 as pdfium  # noqa: PLC0415  可选依赖
    except ImportError:
        logger.info("pypdfium2 未安装，扫描件 PDF 跳过 OCR（pip install pypdfium2 可启用）")
        return None
    doc = pdfium.PdfDocument(io.BytesIO(data))
    #: ``(页序号 0-based, 该页文本)`` —— **保留页序**是 D7 跨页合并的前提：
    #: 页码用于在合并结果里如实标注"拼了哪几页"，而不是事后从文本反推。
    parts: list[tuple[int, str]] = []
    #: 页数上限（**D28/P2 起可配**）：走 `ExtractOptions.ocr`；无 options（CLI / 单测）⇒ 回落常量。
    #: ⚠️ `_pdf_ocr_text` 是**同步函数**、拿不到 DB ⇒ 只能靠上层解析好再传进来。
    #: ⚠️ **0（或负数，防御）= 全部页**（2026-12-17 默认改全部页，此前固定前 30 页）。
    _max_pages = options.ocr.pdf_max_pages if options.ocr is not None else _PDF_OCR_MAX_PAGES
    n = _ocr_page_count(len(doc), _max_pages)
    if len(doc) > n:
        logger.info("扫描件共 %d 页，按上限只 OCR 前 %d 页", len(doc), n)
        # ⭐ 降级上报：**超出的页会被静默丢弃**（内容缺失是用户最需要知道的），必须留痕。
        notes_mod.add(
            sink, "pdf_pages",
            f"扫描件共 {len(doc)} 页，按上限只 OCR 了前 {n} 页（其余页无内容）",
        )
    for i in range(n):
        page = doc[i]
        bitmap = page.render(scale=_PDF_RENDER_SCALE)
        pil = bitmap.to_pil()
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        png = buf.getvalue()
        # 逐页路径同上：降级经返回值 `ocr.note` 单通道上报（理由见图片分支的注释）
        ocr = image.ocr_result(png, options.layout)
        # 路径事实（D20b）：**真的 OCR 了几页** —— 与降级说明里"共 N 页只做了前 M 页"互补
        # （这里记实际做了多少；那里记被丢了多少）。
        if trace is not None:
            trace.bump(trace_mod.K_OCR_PAGES)
        # ⭐ 逐页上报 OCR 降级（原因里带上页码，便于定位是哪一页读坏了）。
        notes_mod.add_from(sink, "ocr", f"第 {i + 1} 页 {ocr.note}" if ocr.note else None)
        # 表格结构化（S3）：逐页判定 —— 同一份 PDF 里可能只有某些页是表格。
        pstats: dict = {}
        page_text = _maybe_struct_table(png, ocr, options.table, sink=sink, trace=trace, stats=pstats)
        if page_text is None:
            page_text = _maybe_transcribe(png, ocr.text, options.transcribe,
                                          scores=ocr.scores, sink=sink, trace=trace)
        # 几何旁路（F5b）：**只有该页文本仍等于 OCR 原文**才收（被替换则坐标必然错位）。
        if page_text == ocr.text:
            geometry_mod.collect(geom, i + 1, ocr)
        elif pstats.get("routed"):
            geometry_mod.collect_from_text(geom, i + 1, ocr, page_text)
        if page_text:
            parts.append((i, page_text))
    if not parts:
        return None
    # D7（2026-09-22）：把**相邻页的同一张表**合并为一张（判据见 `crosspage` 模块）。
    # ⚠️ 只做**结构**判定 —— 跨页处是否缺行在数据里无信号（T3 实测 `—` 不留痕），
    #    故合并结果只**记录事实**、绝不猜测补全。
    merged = crosspage_mod.merge_pages(parts)
    if merged.groups and trace is not None:
        # 路径事实（与 D20b 同出口）：值写成人类可读的页码，前端无需再做格式化。
        trace.set(
            trace_mod.K_CROSSPAGE,
            "第 " + "、".join(f"{a + 1}-{b + 1}" for a, b in merged.groups) + " 页",
        )
    return "\n".join(merged.texts)


def _maybe_struct_table(
    data: bytes,
    ocr: "image.OcrResult",
    cfg: Optional[table_struct_mod.TableConfig],
    *,
    sink: list | None = None,
    trace: "trace_mod.Trace | None" = None,
    stats: dict | None = None,
) -> Optional[str]:
    """表格结构化（S3）：成功返回 **Markdown 表格文本**；未启用 / 未识别出表格 / 失败返回 ``None``。

    ⚠️ 为什么是**替换**而不是像图生文那样**追加**（与 F7 转写同一取舍，勿"统一"）：
    本功能的目标就是"让检索与问答看到行列关系"，而 OCR 碎片版**行列关系是丢的** ——
    两版都留在库里，命中碎片版时**仍旧看不懂**，且两版数字还可能不一致，
    等于把歧义转嫁给使用者。

    ⚠️ **失败绝不阻断**：任何原因（VLM 不可达 / 图中无表格 / 两侧列数对不上）都只返回 ``None``，
    调用方逐字沿用原 OCR 文本 ⇒ 与未开启该功能时**完全一致**。
    """
    if cfg is None or not cfg.enabled:
        # 路径事实（D20b）：**未启用** —— 与下面的 `miss` 严格区分（"没开" vs "开了没命中"）。
        if trace is not None:
            trace.mark_state(trace_mod.K_TABLE, trace_mod.STATE_OFF)
        return None
    # 区域路由（W4）：混合页只把**表格区**喂给结构化，区外正文原样保留（否则整页正文被替换掉）。
    # ⚠️ 仅当版面检测已开启（`layout.regions`）且确实「既有表、又有区外正文」时生效；
    #    其余情况 `target is ocr` ⇒ 与接入前逐字相同。
    target = ocr
    prefix = ""
    outside_n = 0
    route = region_route_mod.plan(ocr.regions, ocr.rects) if getattr(ocr, "regions", ()) else None
    if stats is not None and route is not None and (len(route.tables) >= 2 or route.is_mixed):
        stats["routed"] = True
    # 多表页（R-0344）：逐表裁剪 + 分别结构化，按版面 y 序拼接；区外正文照旧保留。
    if route is not None and len(route.tables) >= 2:
        return table_multi_mod.struct_multi(data, ocr, route, cfg, sink=sink, trace=trace)
    if route is not None and route.is_mixed:
        target = region_route_mod.subset(ocr, route.table_idx)
        # ⚠️ `unanchored`（落在 figure 框内的行）也属**非表格**文字，必须一起保留；
        #    否则「扫描图 + 正文」的页会把图内文字静默丢掉。按原始下标合并以保持原序。
        outside_idx = sorted(route.text_idx + route.unanchored_idx)
        outside_n = len(outside_idx)
        outside = "\n".join(ocr.lines[i] for i in outside_idx)
        prefix = outside + "\n\n" if outside else ""
    out = table_struct_mod.structurize(data, target, cfg.vlm)
    if not out.applied:
        logger.info("[ingest] 表格结构化未生效：%s", out.reason)
        # 路径事实：启用了但这次没命中（图中无表格 / 行列对不上 / 调用失败**都属这里**）。
        if trace is not None:
            trace.mark_state(trace_mod.K_TABLE, trace_mod.STATE_MISS)
        # ⭐ 只上报**真失败**（VLM 调用失败 / 异常）。「VLM 判定图中无表格 / 行数不足」
        #    属**正常不适用**，报出来只会变成噪声（判据见 `TableOutcome.failed` 的说明）。
        if out.failed:
            notes_mod.add(sink, "table", out.reason or "未说明原因")
        return None
    if out.text is None:
        # R-0320（mypy）：`failed=False` 但 text 为空是**契约外的状态** ——
        #   以前直接 .splitlines() 会 AttributeError，整个抽取线程静默死掉。
        notes_mod.add(sink, "table", "结构化成功但无文本，按未识别处理")
        return None
    # 候选 A（W3）：仅在 candidate=a/auto 且已定位到表格区时参与比较。
    # ⚠️ δ 未标定时 `decide` 恒返回 "b" ⇒ 行为与现状一致（见 `table_candidate.decide`）。
    if getattr(cfg, "candidate", "b") in ("a", "auto") and route is not None and route.table_idx:
        idx = route.table_idx
        box = (
            min(ocr.rects[i][0] for i in idx), min(ocr.rects[i][1] for i in idx),
            max(ocr.rects[i][2] for i in idx), max(ocr.rects[i][3] for i in idx),
        )
        cand = table_candidate_mod.run(
            data, [ocr.rects[i] for i in idx], box, [ocr.lines[i] for i in idx]
        )
        nums = set(re.findall(r"\d+(?:\.\d+)?", " ".join(ocr.lines)))
        head = out.text.splitlines()[0] if out.text else ""
        choice, why = table_candidate_mod.decide(
            cand, out.text, nums,
            delta=getattr(cfg, "delta", None),
            b_cols=max(0, head.count("|") - 1),
        )
        logger.info("[ingest] 表格候选比较：选 %s（%s）", choice, why)
        if choice == "a" and cand is not None:
            return prefix + cand.markdown
    logger.info("[ingest] 表格结构化生效：%d 行，用 OCR 校正 %d 格%s",
                len(out.text.splitlines()), out.replaced,
                "（区域路由：表格区 %d 行 / 区外正文 %d 行）" % (len(target.lines), outside_n)
                if outside_n else "")
    if trace is not None:
        trace.mark_state(trace_mod.K_TABLE, trace_mod.STATE_OK)
    return prefix + out.text


def _maybe_transcribe(
    data: bytes,
    ocr_text: str | None,
    cfg: transcribe_mod.TranscribeConfig | None,
    *,
    scores: tuple[float, ...] | None = None,
    sink: list[transcribe_mod.TranscribeOutcome] | None = None,
    trace: "trace_mod.Trace | None" = None,
) -> str | None:
    """对**难页**用 VLM 转写**替换**该页文本；未启用 / 未触发 / 判废一律原样返回原值。

    ``scores`` = 同一次 OCR 的**逐行置信度**（与 `ocr_text` 逐行对齐），
    供「难页」判据 ④（低置信度行占比）使用；为 ``None`` 时跳过该判据 ——
    即"只传文本"的调用方行为与接入前逐字相同。

    ``sink``（2026-09-19 新增）= **可观测性出口**：传入时，凡「判据已触发但没用上 VLM」
    （调用失败 / 超时 / 判废）的 outcome 都 append 进去，由上层汇总落 `attachments.clean_note`。
    ⚠️ **只收降级、不收正常**（未启用 / 未见可疑信号 / 成功转写**都不进** sink），
    否则清洗日志与 UI 会被噪声淹没；判据 = `out.triggered and not out.applied`。
    ⚠️ 默认 ``None`` ⇒ 行为与接入前**逐字相同**（上传路径 / 回填脚本**刻意不传**）。

    ⚠️ 为什么是**替换**而不是像图生文那样**追加**（刻意不同，勿"统一"）：
    图生文补的是「画面语义」——OCR 根本产不出，追加是唯一合理形态；
    而转写要修的是「OCR 读错了字」——**追加会让错误版本继续留在库里**，
    既可能被检索命中，又可能与正确版本被切进同一个块，把不一致转嫁给使用者。

    ⚠️ 未触发（`garbled_only` 下的正常页）时**一次调用都不发** ⇒ 零成本、零行为变化。
    ``cfg is None``（如上传路径、回填脚本按老口径调用）⇒ 与接入前**逐字相同**。
    """
    if cfg is None or not cfg.enabled:
        # 路径事实（D20b）：未启用 ⇒ 记 `off`（**不记配置值**，记的是"这次真的没用上"）。
        if trace is not None:
            trace.mark_state(trace_mod.K_TRANSCRIBE, trace_mod.STATE_OFF)
        return ocr_text
    out = transcribe_mod.transcribe_page(data, cfg, ocr_text=ocr_text, ocr_scores=scores)
    if sink is not None and out.triggered and not out.applied:
        sink.append(out)          # ⭐ 降级（触发过但没用上 VLM）⇒ 上浮给调用方
    if not out.applied:
        # 路径事实：**这一页没用上 VLM**（未触发 / 触发后判废都属这里）。
        # ⚠️ 这一支也必须记：否则"启用了但没触发"的页会**什么都不记**，
        #    界面上与"根本没接入这一层"无法区分（漏记不会报错，属静默缺失）。
        #    判废的原因由 `sink` 的降级说明交代 —— 两个出口各管一半。
        if trace is not None:
            trace.mark_state(trace_mod.K_TRANSCRIBE, trace_mod.STATE_OFF)
        return ocr_text
    # 路径事实：**这一页真的用了 VLM 转写**（多页时 `mark_state` 取更强 ⇒ 不会被子页覆盖）。
    if trace is not None:
        trace.mark_state(trace_mod.K_TRANSCRIBE, trace_mod.STATE_OK)
    # ⚠️ 前缀由调用方拼（与被替换的文本一起入库），使"这段不是 OCR 读的"对人和程序都可见；
    #    与 `vision.CONTENT_PREFIX`（`[图片描述]`）并列、互不覆盖。
    return f"{transcribe_mod.CONTENT_PREFIX}{out.text}"


# --- OOXML（zip + XML）--------------------------------------------------------
# B2-03：OOXML 解压上限（防 zip bomb 在 worker 进程里 OOM —— 100MB 的压缩上传可解出 GB 级 XML）
_ZIP_MAX_MEMBER_BYTES = 50 * 1024 * 1024
_ZIP_MAX_TOTAL_BYTES = 200 * 1024 * 1024
_ZIP_MAX_RATIO = 100
_ZIP_RATIO_MIN_SIZE = 1 * 1024 * 1024   # 小于 1MB 的成员不按压缩比拦（正常 XML 压缩比可较高）


def _zip_xml_text(data: bytes, member_pred, tag_pattern: re.Pattern) -> str | None:
    """通用 OOXML 文本抽取：从 zip 成员里抓指定标签的文本内容。

    B2-03：读取前按 zip 目录中的 `file_size`/`compress_size` 判上限（成员 ≤50MB、
    合计 ≤200MB、>1MB 的成员压缩比 ≤100），并用 `zf.open` 流式读取截断上限。
    """
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        parts: list[str] = []
        total = 0
        for name in zf.namelist():
            if not member_pred(name):
                continue
            zi = zf.getinfo(name)
            if zi.file_size > _ZIP_MAX_MEMBER_BYTES:
                raise ValueError(f"压缩包成员 {name} 解压后过大（{zi.file_size} 字节）")
            total += int(zi.file_size or 0)
            if total > _ZIP_MAX_TOTAL_BYTES:
                raise ValueError("压缩包解压总量超过上限")
            if (zi.compress_size and zi.file_size >= _ZIP_RATIO_MIN_SIZE
                    and zi.file_size / zi.compress_size > _ZIP_MAX_RATIO):
                raise ValueError(f"压缩包成员 {name} 压缩比异常（>{_ZIP_MAX_RATIO}）")
            with zf.open(name) as fh:
                raw = fh.read(_ZIP_MAX_MEMBER_BYTES + 1)
            if len(raw) > _ZIP_MAX_MEMBER_BYTES:
                raise ValueError(f"压缩包成员 {name} 解压后过大")
            xml = raw.decode("utf-8", errors="replace")
            # 按「文本节点」切：<w:t>正文</w:t> —— 先抽各文本标签内容再拼接
            for m in tag_pattern.finditer(xml):
                inner = _XML_TAG.sub("", m.group(1))
                if inner.strip():
                    parts.append(inner)
        return "\n".join(parts) if parts else None


def _docx_text(data: bytes) -> str | None:
    # <w:t>…</w:t>：word/document.xml 的文本运行
    return _zip_xml_text(data, lambda n: n == "word/document.xml",
                         re.compile(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", re.S))


def _pptx_text(data: bytes) -> str | None:
    # <a:t>…</a:t>：ppt/slides/slideN.xml 的文本框内容
    return _zip_xml_text(data, lambda n: n.startswith("ppt/slides/slide") and n.endswith(".xml"),
                         re.compile(r"<a:t(?:\s[^>]*)?>(.*?)</a:t>", re.S))


def _xlsx_text(data: bytes) -> str | None:
    try:
        import openpyxl  # noqa: PLC0415
    except ImportError:
        return None
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts: list[str] = []
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            for cell in row:
                if isinstance(cell, str) and cell.strip():
                    parts.append(cell)
    wb.close()
    return "\n".join(parts) if parts else None


# --- OLE2 老格式（Office 97-2003）---------------------------------------------
def _ole2_text(data: bytes, ext: str) -> str | None:
    """Office 97-2003 抽取入口：`.xls` 走 xlrd，`.doc` / `.ppt` 走降级打捞。"""
    if ext == ".xls":
        return _xls_text(data)
    return _ole2_salvage(data, ext)


def _xls_text(data: bytes) -> str | None:
    """老 Excel（BIFF8）用 xlrd —— 它是专为此格式而生的纯 Python 库。"""
    try:
        import xlrd  # noqa: PLC0415
    except ImportError:
        logger.info("xlrd 未安装，.xls 内容跳过抽取（pip install xlrd 可启用）")
        return None
    book = xlrd.open_workbook(file_contents=data)
    parts: list[str] = []
    for sh in book.sheets():
        for r in range(sh.nrows):
            for cell in sh.row_values(r):
                if isinstance(cell, str) and cell.strip():
                    parts.append(cell)
    return "\n".join(parts) if parts else None


#: 各 OLE2 格式里最可能承载正文的 stream 名（按优先级）
_OLE2_STREAMS: dict[str, tuple[str, ...]] = {
    ".doc": ("WordDocument", "1Table", "0Table"),
    ".ppt": ("PowerPoint Document", "Current User"),
}


def _ole2_salvage(data: bytes, ext: str) -> str | None:
    """`.doc` / `.ppt` 的**降级**抽取：读 OLE2 stream 并打捞可打印文本。

    ⚠️ **这是"尽力而为"，不是解析**。老 Office 的正文并非以明文存放在 stream 里
    （`.doc` 用 FIB + piece table，`.ppt` 用记录链表），正确解析需要完整实现
    二进制格式或依赖 LibreOffice 做格式转换（镜像将增大约 500MB）。

    本项目选择**打捞**：目标是**全文检索能命中关键词**，不追求段落还原。
    实测可捞到绝大多数中文与英文本体（Word 的中文文本以 UTF-16LE 存放）。

    ⇒ 定位：**够用即可**。若将来出现「老文档内容搜不准」的实际问题，
    再考虑引入 LibreOffice 转换（属独立增量，需评估镜像体积）。
    """
    try:
        import olefile  # noqa: PLC0415
    except ImportError:
        logger.info("olefile 未安装，%s 内容跳过抽取（pip install olefile 可启用）", ext)
        return None
    if not olefile.isOleFile(io.BytesIO(data)):
        return None
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        blobs: list[bytes] = []
        for name in _OLE2_STREAMS.get(ext, ()):
            if ole.exists(name):
                try:
                    blobs.append(ole.openstream(name).read())
                except Exception as e:  # noqa: BLE001
                    logger.debug("读 OLE2 stream %s 失败：%s", name, e)
        if not blobs:
            return None
        parts = [_salvage_text(b) for b in blobs]
        merged = "\n".join(p for p in parts if p)
        return merged or None
    finally:
        ole.close()


#: 打捞时保留的"词"形态：连续的中文/日文/韩文/字母/数字（长度 ≥2），标点与空白作分隔
_SALVAGE_RUN = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afA-Za-z0-9]{2,}")


def _salvage_text(blob: bytes) -> str:
    """从二进制块里打捞可读文本（UTF-16LE 与单字节两路，去重后拼接）。

    - **UTF-16LE**：Word 的中文/西文正文主要以此存放 ⇒ 覆盖面最广；
    - **单字节**：兼容老式 CP1252/GBK 片段与夹杂的 ASCII 记录。
    """
    runs: list[str] = []
    # 路径 1：UTF-16LE（按 2 字节滑动，兼容奇偶两种对齐）
    for offset in (0, 1):
        try:
            decoded = blob[offset:].decode("utf-16-le", errors="ignore")
        except Exception:  # noqa: BLE001
            continue
        runs.extend(_SALVAGE_RUN.findall(decoded))
    # 路径 2：单字节（latin-1 不会失败，非法字节自然被正则排除）
    runs.extend(_SALVAGE_RUN.findall(blob.decode("latin-1", errors="ignore")))

    if not runs:
        return ""
    # 去重但**保留出现顺序**（顺序对下游切分有意义）
    seen: set[str] = set()
    uniq: list[str] = []
    for r in runs:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return " ".join(uniq)
