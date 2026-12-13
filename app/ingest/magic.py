"""文件类型判定（魔数）—— 上传校验与抽取路由的共用真源。

**为什么独立成模块**（`docs/INGEST_CLEANING_PLAN.md` §2/§5）：上传接口
（`routers/attachments.py::_validate_head`）与清洗管线的「抽取路由」都要回答同一个问题
——「这串字节实际是什么格式」。两处各维护一份映射必然漂移，而漂移的代价很隐蔽：
抽取侧若只看扩展名分派，一个改名成 `.docx` 的 PDF 会走进 OOXML 解析器，异常被
「抽取失败不阻断」的兜底吞掉，最终表现为**内容搜不到**而不是上传被拒，排查成本极高。

**职责边界**：本模块只做**格式识别**，不做准入决策。
- 准入（扩展名白名单 + 拒绝上传）留在路由层 —— 那是业务规则，含 `owner_type` 维度；
- 本模块提供 `magic_error()`：校验不通过时返回**与历史 400 提示逐字一致**的文案，
  路由层只负责把文案包成 `HTTPException`。文案是前端/测试/用户可见的对外契约，勿改。

**纯函数、零副作用、不依赖 FastAPI**（守护：`tests/test_ingest_extract.py`）。
"""
from __future__ import annotations

# --- 魔数常量 ---------------------------------------------------------------
_PDF = b"%PDF"
_OLE2 = b"\xD0\xCF\x11\xE0"          # OLE2 复合文档：Office 97-2003（.doc/.xls/.ppt）
_ZIP = b"PK\x03\x04"                 # ZIP 容器：OOXML（.docx/.xlsx/.pptx）本质上也是它
_RAR = b"Rar!"                       # Rar4/Rar5 通用前缀
_SEVENZ = b"7z\xBC\xAF\x27\x1C"
# 2026-09-17 扩展（手机拍照 / 苹果压缩格式 / RAW）
_TIFF_LE = b"II*\x00"                # TIFF 小端 —— 也是绝大多数 RAW 的基底（CR2/NEF/ARW/DNG/PEF…）
_TIFF_BE = b"MM\x00*"                # TIFF 大端
_FTYP = b"ftyp"                      # ISO BMFF 容器：HEIC/HEIF/AVIF（品牌在第 8–12 字节）
_RAF = b"FUJIFILMCCD-RAW"            # 富士 RAW 独立魔数
_ORF_LE, _ORF_BE = b"IIRO", b"MMOR"  # 奥林巴斯 RAW
_RW2 = b"IIU\x00"                    # 松下 RAW

# --- 扩展名分组（判定顺序与历史 _validate_head 的 if/elif 链严格一致）------
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"})
#: ISO BMFF 图片（苹果 iOS 默认拍照格式 / 其 AVIF 变体）。
#: 判定 = 第 4–8 字节 `ftyp` + 第 8–12 字节品牌在白名单内（**不细分品牌**：
#: 对安全而言只需确认「是 ISO BMFF 图片容器」，且 .heic 文件品牌常写成通用 `mif1`）。
BMFF_EXTS = frozenset({".heic", ".heif", ".avif"})
_BMFF_BRANDS = frozenset({
    b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs",
    b"mif1", b"msf1", b"avif", b"avis",
})
#: 相机 RAW。⚠️ 魔数**不统一**：多数是 TIFF 基底，少数有独立前缀 ⇒ 按 ext 分派（见 raw_magic_ok）。
RAW_EXTS = frozenset({
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2", ".pef", ".sr2", ".raw",
})
#: **图片大全**（`IMAGE_EXTS ∪ BMFF_EXTS`）—— 供上传白名单与抽取分派引用的**单一真源**。
#: ⚠️ 刻意**不含 RAW**：RAW 允许上传与存储，但设计上不做内容抽取（见 `RAW_EXTS` 上方与
#: `extract.supported_ext`）。需要「照片类」全集时用 `ALL_IMAGE_EXTS | RAW_EXTS`。
ALL_IMAGE_EXTS = IMAGE_EXTS | BMFF_EXTS
OLE2_EXTS = frozenset({".doc", ".xls", ".ppt"})
ZIP_EXTS = frozenset({".docx", ".xlsx", ".pptx", ".zip"})
# 纯文本无可靠魔数：白名单 + 大小上限兜底（与设计文档 §1.2.6 一致）
# ⚠️ 刻意**不含** .html/.htm：当前所有 owner_type 白名单都不开放 HTML 上传
# （`routers/attachments.py::ALLOWED_EXT_BY_OWNER`），uploads/ 实测 0 个 html。
# 开放前须先评估 `/uploads` 的同源 XSS 风险（浏览器会执行同源 HTML），见
# `docs/INGEST_CLEANING_PLAN.md` step 2 偏差记录 —— 登记在此会诱导「已支持」的误读。
NO_MAGIC_EXTS = frozenset({".txt", ".md", ".csv"})

# --- 对外文案（历史 400 detail，逐字沿用）-----------------------------------
MSG_PDF = "文件内容不是有效的 PDF 文档"
MSG_IMAGE = "文件内容不是有效的图片"
MSG_OLE2 = "文件内容不是有效的 Office 文档"
MSG_ZIP = "文件内容不是有效的压缩/Office 文档"
MSG_RAR = "文件内容不是有效的 RAR 压缩包"
MSG_7Z = "文件内容不是有效的 7z 压缩包"

# ext → 归一化类型名（detect_type 的回落表）
EXT_KIND: dict[str, str] = {
    ".pdf": "pdf",
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".gif": "gif",
    ".webp": "webp",
    ".bmp": "bmp",
    ".doc": "ole2",
    ".xls": "ole2",
    ".ppt": "ole2",
    ".docx": "zip",
    ".xlsx": "zip",
    ".pptx": "zip",
    ".zip": "zip",
    ".rar": "rar",
    ".7z": "7z",
    # 2026-09-17 扩展
    ".tiff": "tiff",
    ".tif": "tiff",
    ".heic": "heif",
    ".heif": "heif",
    ".avif": "avif",
}
for _e in RAW_EXTS:      # RAW 基底多为 TIFF，归一化类型统一标 raw（抽取侧按 ext 分派）
    EXT_KIND[_e] = "raw"
for _e in NO_MAGIC_EXTS:  # 文本类统一归 "text"
    EXT_KIND[_e] = "text"


def bmff_magic_ok(head: bytes) -> bool:
    """HEIC/HEIF/AVIF 判定：ISO BMFF 容器（第 4–8 字节 `ftyp`）+ 品牌白名单。

    ⚠️ **不细分品牌**：`.heic` 文件品牌常写成通用 `mif1`（甚至同机不同 App 写法不同），
    按扩展名去卡具体品牌会大面积误拒。对**安全**而言，只需确认「是 ISO BMFF 图片容器」。
    """
    return head[4:8] == _FTYP and head[8:12] in _BMFF_BRANDS


def raw_magic_ok(head: bytes, ext: str) -> bool:
    """相机 RAW 魔数 —— **按 ext 分派**（RAW 的魔数并不统一）。

    | 扩展名 | 魔数 |
    |---|---|
    | `.cr2`/`.nef`/`.arw`/`.dng`/`.pef`/`.sr2`/`.raw` | **TIFF 基底**（`II*\\x00` / `MM\\x00*`）—— RAW 本质是 TIFF 变体 |
    | `.raf`（富士） | `FUJIFILMCCD-RAW` |
    | `.orf`（奥林巴斯） | `IIRO` / `MMOR` |
    | `.rw2`（松下） | `IIU\\x00` |
    | `.cr3`（佳能新） | ISO BMFF（`ftyp`） |
    """
    if ext == ".raf":
        return head[:15] == _RAF
    if ext == ".orf":
        return head[:4] in (_ORF_LE, _ORF_BE)
    if ext == ".rw2":
        return head[:4] == _RW2
    if ext == ".cr3":
        return head[4:8] == _FTYP
    return head[:4] in (_TIFF_LE, _TIFF_BE)


def image_magic_ok(head: bytes, ext: str) -> bool:
    """图片魔数判定（自 `attachments._image_magic_ok` 等价迁移）。

    ⚠️ 保留两个易被「顺手优化」掉的历史语义：
    1. `.webp` 是**独立分支且先判** —— 内容以 PNG 开头但扩展名是 `.webp` 时返回 True
       （webp 分支直接 return，不落到通用魔数循环）；
    2. 其余魔数按**插入序**逐个前缀比较 —— 前缀互相不重叠，顺序不影响结果，
       但改成集合迭代会引入不确定性，不利于复现。

    2026-09-17 扩展：新增 TIFF 与 HEIC/HEIF/AVIF、相机 RAW 分支。
    **既有分支的顺序与语义一字未动**（新分支插在 webp 之后、通用循环之前）。
    """
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in (".tiff", ".tif"):
        return head[:4] in (_TIFF_LE, _TIFF_BE)
    if ext in BMFF_EXTS:
        return bmff_magic_ok(head)
    if ext in RAW_EXTS:
        return raw_magic_ok(head, ext)
    magics = {b"\x89PNG": True, b"\xff\xd8\xff": True, b"GIF8": True, b"BM": True}
    for magic in magics:
        if head[: len(magic)] == magic:
            return True
    return False


def magic_error(head: bytes, ext: str) -> str | None:
    """魔数校验：通过返回 ``None``，不通过返回 400 文案。

    未知扩展名与 `NO_MAGIC_EXTS`（.txt/.md/.csv）一律放行 ——
    与历史 `_validate_head` 末尾那条「纯文本无可靠魔数」的注释同义。
    """
    if ext == ".pdf":
        return None if head[:4] == _PDF else MSG_PDF
    # IMAGE_EXTS ∪ BMFF_EXTS ∪ RAW_EXTS 统一走 image_magic_ok（内部按 ext 分派）
    # ⚠️ 三组**共用同一条对外文案** MSG_IMAGE —— **不新增文案**，老前端/测试的契约不变
    if ext in IMAGE_EXTS or ext in BMFF_EXTS or ext in RAW_EXTS:
        return None if image_magic_ok(head, ext) else MSG_IMAGE
    if ext in OLE2_EXTS:
        return None if head[:4] == _OLE2 else MSG_OLE2
    if ext in ZIP_EXTS:
        return None if head[:4] == _ZIP else MSG_ZIP
    if ext == ".rar":
        return None if head[:4] == _RAR else MSG_RAR
    if ext == ".7z":
        return None if head[:6] == _SEVENZ else MSG_7Z
    return None


def _sniff_image(head: bytes) -> str | None:
    # 2026-09-17 扩展：TIFF 与 ISO BMFF 图片放在最前 —— 其特征比 `BM` 这类
    # 两字节前缀强得多（`BM` 会被纯文本意外命中），先判更稳。
    if head[:4] in (_TIFF_LE, _TIFF_BE):
        return "tiff"
    if head[4:8] == _FTYP and head[8:12] in _BMFF_BRANDS:
        return "heif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] == b"\x89PNG":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:4] == b"GIF8":
        return "gif"
    if head[:2] == b"BM":
        return "bmp"
    return None


def sniff(head: bytes) -> str | None:
    """仅按魔数判定实际类型；不认识返回 ``None``（不猜）。

    优先判 OLE2/ZIP/PDF 等**容器类**：它们的魔数是强特征，
    而图片前缀（如 `BM`）可能被纯文本意外命中，故放在后面。
    """
    if head[:4] == _PDF:
        return "pdf"
    if head[:4] == _OLE2:
        return "ole2"
    if head[:4] == _ZIP:
        return "zip"
    if head[:4] == _RAR:
        return "rar"
    if head[:6] == _SEVENZ:
        return "7z"
    return _sniff_image(head)


def detect_type(head: bytes, ext: str) -> str:
    """归一化实际类型（供抽取路由选择抽取器）。

    规则（**不承担安全校验**，准入请用 `magic_error`）：
    1. 扩展名属 `NO_MAGIC_EXTS` → 直接 ``"text"``。理由：纯文本无魔数，
       而部分魔数前缀会误命中文本（如正文以 `BM` 开头的 txt 会被认成 bmp），
       对文本类**不采信**魔数更稳；
    2. 其余情况以魔数判定为准（扩展名可被伪造，例如 `.docx` 实为 PDF）；
    3. 魔数不认识的容器走 `EXT_KIND` 回落；都不认识 → ``"unknown"``。
    """
    if ext in NO_MAGIC_EXTS:
        return "text"
    return sniff(head) or EXT_KIND.get(ext, "unknown")
