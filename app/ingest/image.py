"""图片处理：OCR 文字识别 + 上传压缩（2026-09-17，`docs/INGEST_CLEANING_PLAN.md` §4.2）。

**为什么这两件事放在一起**：两者都要「解码图片 + 重编码」，都依赖 Pillow，
且共享同一套安全护栏（解压炸弹、像素上限）。合成一个模块可以只维护一份解码策略。

**依赖策略：全部惰性 import**（照 `extract.py` 里 `pypdf` 的先例）。
- 缺 `Pillow` / `rapidocr` / `onnxruntime` 时，本模块的函数**静默降级返回 None / 原字节**，
  绝不抛异常 —— 与「抽取失败不阻断上传」的全项目哲学一致；
- 这意味着主应用**不需要**为了兼容而强依赖 OCR 栈，但 `requirements.txt` 仍必须登记
  （项目硬规矩：曾因漏写 `segno`/`mcp` 致 CI 与启动全 500）。

**实测基线（2026-09-17，本机 Windows / CPU）**：
- `RapidOCR()` 初始化 ≈ **1.6s**（故做单例缓存，不能每张图都 init）；
- 单张 2000px 级图片识别 ≈ **1.7–3.2s**；无文字的图返回 `txts=None`（会打 `[RapidOCR]` 告警）；
- 模型**随 wheel 内置**于 `site-packages/rapidocr/models/`（`PP-OCRv6_det_small` 9.9MB +
  `PP-OCRv6_rec_small` 21.2MB + `ch_ppocr_mobile_v2.0_cls_mobile` 0.6MB ≈ **31.7MB**），
  **无需**构建期 `download_models`、运行时也不联网 —— 镜像直接 pip install 即可离线可用。

**⚠️ OCR 专用副本策略（2026-09-17 用户拍板，勿改成「上传时压缩」）**：
- **原始上传文件一律原样落盘，绝不改写、不压缩、不替换**。附件是业务凭证
  （现场照片 / 验收图 / 合同扫描件），压缩替换是不可逆的篡改，会让「原图」与人工核对依据
  同时消失；且一旦替换，OCR 之后的复核、审计、对外举证都失去原始依据。
- 仅当图片**大到影响识别**（最长边超 `OCR_MAX_SIDE`）时，才生成一份**仅供 OCR 使用的
  压缩副本**（见 `_prepare_for_engine`），识别结束后即失去引用。
- ⚠️ **该副本全程在内存中**（`BytesIO`），**不写任何临时文件** —— 因此不存在
  「临时目录残留 / 进程崩溃后留垃圾 / 并发同名冲突」这类问题，**也不需要清理逻辑**。
  后续改动请守住「不落盘」这条约束：写临时文件反而会引入前述三类问题。
"""
from __future__ import annotations

import io
import logging
import os
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from . import layout as layout_mod  # 阅读顺序重排（F3，2026-09-19）
from . import layout_detect as layout_detect_mod  # 版面检测（W0，2026-12-08）
from . import magic  # 图片扩展名集合的单一真源（IMAGE_EXTS = magic.ALL_IMAGE_EXTS）
# ⚠️ 别名 `params_mod`：本文件内部有 `RapidOCR(params={...})` 这样的**关键字实参**，
#    裸名 `params` 读起来极易与配置注册表混淆（不是影子，是**可读性**风险）。
from . import params as params_mod
from .ai_service import pick, read_kv
from . import notes as notes_mod  # 降级说明的统一出口（2026-09-20）

logger = logging.getLogger("app.ingest.image")

# --- OCR 护栏 ---------------------------------------------------------------
# 图片专用入参上限：**必须 ≥** 上传单文件上限（`config.MAX_UPLOAD_BYTES`），
# 否则「已合法上传却搜不到内容」—— 表现为静默跳过而非报错，极难排查。
# 为什么不是同一个值：上传上限是「准入」红线，这里是「愿不愿意处理」的取舍线。
# 2026-09-17 由 12MB 放宽到 64MB；**2026-12-17 随上传上限同步放到 100MB**，
# **与 `config.MAX_UPLOAD_BYTES` 取同一值** ——
# 目的：消除「能上传但搜不到内容」的认知缺口（本轮缺口 1 的教训：静默跳过极难排查）。
# 内存保护改由 `MAX_IMAGE_PIXELS`（50M 像素）承担，与字节数**解耦**。
OCR_MAX_INPUT_BYTES = 100 * 1024 * 1024

# OCR 前的最长边上限（超出即等比缩小）。目的有二：
#   ① 控制单张耗时（CPU 上耗时与像素数近似线性）；② 避免超大图吃爆内存。
# ⚠️ 用**自己的缩放**而不是引擎参数：RapidOCR 3.x 的引擎参数名跨版本有变动，
#    自己缩放与版本解耦，行为可测。
OCR_MAX_SIDE = 2000

# 单张 OCR 超时（秒）。超时即**放弃等待**并返回 None，后台线程自然跑完。
# ⚠️ 局限：Python 无法强杀线程，故这不是硬中断，只是「不阻塞上传事务」的兜底。
#    真正的进程级超时留给 step 5 的 worker（可 kill 子进程）。
OCR_TIMEOUT_SECONDS = 30

# 解码像素上限（防「解压炸弹」：几十 KB 的 PNG 可解出上亿像素 → 内存爆炸）。
# PIL 默认约 178M 像素只发 warning，这里收紧到 50M 并让它**报错**，
# 由外层 except 兜住并降级 —— 恶意/异常图片不得拖垮 worker。
MAX_IMAGE_PIXELS = 50_000_000

# 参与 OCR 的图片扩展名 —— **引用 `magic.ALL_IMAGE_EXTS`（单一真源）**，不在此处再列一份
# （两处硬编码必然漂移：上传准入放行、抽取侧却不认，表现为「能上传但搜不到」）。
# 2026-09-17 经 magic 扩展后可识别：png/jpg/jpeg/gif/webp/bmp + tiff/tif + heic/heif/avif。
# ⚠️ **刻意不含相机 RAW**（.cr2/.nef/.arw/.dng…）：RAW 需 demosaic（CPU 数秒/张、
#    内存数百 MB），且「按内容搜 RAW 照片」需求低 ⇒ 设计上**只存不抽**
#    （`extract.supported_ext` 对它返回 False）。
# ⚠️ HEIC/HEIF/AVIF 要先经 `pillow-heif` 注册才能被 Pillow 打开，见 `_ensure_heif()`。
IMAGE_EXTS = magic.ALL_IMAGE_EXTS

# --- HEIF 解码器注册（幂等）---------------------------------------------------
_heif_ready = False


def _ensure_heif() -> None:
    """注册 `pillow-heif`（幂等）—— 注册后 Pillow 可直接 `Image.open()` HEIC/HEIF/AVIF。

    为什么需要注册而不是直接解码：Pillow 本身**不认识** HEIF 容器，
    必须由插件往 `Image.OPEN` 注册解码器；这是 pillow-heif 的标准用法。
    惰性 + 只试一次：依赖缺失时打印一次提示即可，避免逐张图重复 import 失败。
    """
    global _heif_ready
    if _heif_ready:
        return
    _heif_ready = True   # 无论成败都只试一次（进程内）
    try:
        from pillow_heif import register_heif_opener  # noqa: PLC0415
    except ImportError:
        logger.info("pillow-heif 未安装，HEIC/HEIF/AVIF 无法解码（pip install pillow-heif 可启用）")
        return
    try:
        register_heif_opener()
    except Exception as e:  # noqa: BLE001  注册失败不影响其它格式
        logger.warning("pillow-heif 注册失败：%s", e)

# --- 引擎单例 ---------------------------------------------------------------
_engine = None
_engine_lock = threading.Lock()
#: 引擎**最后一次被使用**的单调时钟时刻（`None` = 本进程还没有引擎）。
#: 单调时钟而非墙上时钟：卸载判据必须是"过了多久"，不受系统改时间影响。
_engine_last_used: Optional[float] = None
#: 正在使用引擎的调用数（>0 ⇒ **有 OCR 在跑，绝不允许卸载**）。
#: 依据：卸载会把 `_engine` 置 None，若此刻仍有线程持有它调用，虽然不会崩，
#: 但会白跑一次（并让"卸载"这件事看起来像没生效）。本项目 worker **顺序处理**、
#: 卸载点又在**空闲分支** ⇒ 正常永远为 0；此处是给"将来有人在别的线程 OCR"兜底。
_engine_inflight = 0


def _get_engine():
    """懒加载并缓存 OCR 引擎（初始化约 1.6s，必须单例）。依赖缺失返回 None。"""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                try:
                    from rapidocr import RapidOCR  # noqa: PLC0415  重依赖，惰性加载
                except ImportError:
                    logger.info("rapidocr 未安装，图片 OCR 跳过（pip install rapidocr 可启用）")
                    return None
                # ⚠️ 日志抑制**必须在实例化之后**做（2026-09-17 实测修正）：
                #    rapidocr/main.py 每次实例化都会执行
                #    `logger.setLevel(cfg.Global.log_level.upper())`，把**事前**设的 level
                #    覆盖回 INFO；且它的 logger 设了 `propagate = False` 并**自带 handler**
                #    （handler 的 level 同样独立为 INFO）⇒ **只设 logger.level 根本不够。**
                #    背景：RapidOCR 每次调用都会打多行「Using …model」，而上传/回填是
                #    逐文件循环，不压掉会刷屏、淹没业务日志。
                try:
                    # 双保险之一：通过它的配置项在**源头**降级。键名是其内部 config 路径，
                    # 若版本变动导致构造失败则静默回落默认构造，由下面 _silence 兜底。
                    _engine = RapidOCR(params={"Global.log_level": "WARNING"})
                except Exception:  # noqa: BLE001
                    _engine = RapidOCR()
                _silence_rapidocr_logger()
    return _engine


# --- 引擎空闲卸载（2026-09-20，P4；用户拍板）--------------------------------
#: 配置键（**D28/P2**：由 env 升为「DB > env > 默认」三级，注册表 `app/ingest/params.py` 是真源）
K_IDLE_UNLOAD = "ocr.idle_unload_seconds"
K_PDF_MAX_PAGES = "ocr.pdf_max_pages"
#: 环境变量名**保持不变**（向后兼容：既有部署已在用这个变量）
ENV_IDLE_UNLOAD = "SSR_OCR_IDLE_UNLOAD_SECONDS"
#: 新增 env（部署级预置；不设也能跑 —— 该键仍有 DB 与内置默认两层）
ENV_PDF_MAX_PAGES = "SSR_OCR_PDF_MAX_PAGES"

#: 「空闲多久卸载 OCR 引擎」的默认阈值（秒）。0 之上才有意义；置 0 = **从不卸载**。
#: ⚠️ 真源 = 注册表（D28）：这里只做**派生别名**，保名以免既有调用点与用例改动。
DEFAULT_OCR_IDLE_UNLOAD_SECONDS = float(params_mod.default_of(K_IDLE_UNLOAD))
#: 扫描件 OCR 页数上限的**内置默认**（真源同样是注册表）—— `extract._PDF_OCR_MAX_PAGES`
#: 取它做派生别名，保证"两处默认值"不会各说各话。
DEFAULT_PDF_OCR_MAX_PAGES = int(params_mod.default_of(K_PDF_MAX_PAGES))


@dataclass(frozen=True)
class OcrConfig:
    """OCR 组 effective 配置 + 每个键的**来源**（供配置界面如实展示）。

    只含 **A 类**（可由运维自行判断）的两项；`OCR_MAX_SIDE` / 超时 / 入参上限 / 像素上限
    属 B、C 类，**刻意不进配置**（仍为模块常量，判据见 `docs/INGEST_PARAMS.md` §二）。
    """

    #: 空闲超过它即卸载引擎（**0 = 从不卸载**）
    idle_unload_seconds: float
    #: 扫描件 PDF 页数上限：**0 = 全部页（默认）**；>0 = 只 OCR 前 N 页（每页 ≈2–3s）
    pdf_max_pages: int
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def db_overridden(self) -> tuple[str, ...]:
        return tuple(k for k, v in self.sources.items() if v == "db")


async def resolve_config(db: Optional[AsyncSession] = None) -> OcrConfig:
    """解析 OCR 组配置：**DB > 环境变量 > 内置默认**（实现真源 `ai_service`）。

    ⚠️ 钳制在**解析处**执行（`params_mod.clamp`）—— DB 可被绕过界面直接改，
    界面约束不算数（`docs/INGEST_PARAMS.md` §四.4）。
    ⚠️ 本函数**异步**（要读 DB）；同步路径（如 `unload_if_idle()` 无参调用）回落
    `ocr_idle_unload_seconds()`，后者只认 env + 默认。
    """
    rows = await read_kv(db, [K_IDLE_UNLOAD, K_PDF_MAX_PAGES])
    iu_raw, s_iu = pick(rows, K_IDLE_UNLOAD, os.getenv(ENV_IDLE_UNLOAD, ""),
                        params_mod.default_of(K_IDLE_UNLOAD))
    pm_raw, s_pm = pick(rows, K_PDF_MAX_PAGES, os.getenv(ENV_PDF_MAX_PAGES, ""),
                        params_mod.default_of(K_PDF_MAX_PAGES))
    return OcrConfig(
        idle_unload_seconds=float(params_mod.clamp(K_IDLE_UNLOAD, iu_raw)),
        pdf_max_pages=int(params_mod.clamp(K_PDF_MAX_PAGES, pm_raw)),
        sources={"idle_unload_seconds": s_iu, "pdf_max_pages": s_pm},
    )


def ocr_idle_unload_seconds() -> float:
    """空闲卸载阈值（秒）：环境变量 ``SSR_OCR_IDLE_UNLOAD_SECONDS``，默认 **300**。

    ``0``（或负数）⇒ **从不卸载**，等价于接入本机制之前的行为。

    ⚠️ 判定**只走本函数** —— 调用点再写一次 ``os.getenv`` 必然随时间漂移
    （本项目 `lifespan._log_feature_switches` 的既定纪律，与 `worker` 的两个开关同源）。
    """
    raw = (os.getenv("SSR_OCR_IDLE_UNLOAD_SECONDS") or "").strip()
    if not raw:
        return float(DEFAULT_OCR_IDLE_UNLOAD_SECONDS)
    try:
        return float(raw)
    except ValueError:
        logger.warning("SSR_OCR_IDLE_UNLOAD_SECONDS 取值非法（%r），回落默认 %ss",
                       raw, DEFAULT_OCR_IDLE_UNLOAD_SECONDS)
        return float(DEFAULT_OCR_IDLE_UNLOAD_SECONDS)


def ocr_engine_loaded() -> bool:
    """引擎当前是否已加载（**只读探针**，不触发加载）。供日志 / 用例断言。"""
    return _engine is not None


def unload_if_idle(max_idle_seconds: Optional[float] = None) -> bool:
    """引擎空闲超过阈值则**卸载**，返回是否真的卸了。

    **卸载 = 丢掉 `_engine` 引用**（RapidOCR + 3 个 onnxruntime session + 模型），
    下次需要时 `_get_engine()` **本就是懒加载** ⇒ 自动重建，**不需要任何新机制**。

    ⚠️ **为什么卸载引擎而不是退出进程**（与"按需启动 worker"的关键区别）：
    进程仍在 ⇒ 队列发现延迟仍是 3s，**不牺牲响应性**；而"按需启动进程"会把
    OCR 冷启动（≈1.6s init + 模型加载）加在一次真实任务上。

    ⚠️ **调用时机由调用方保证**：只在"确定没有 OCR 在跑"时调用
    （worker 主循环的**空闲分支**；worker 顺序处理且 `D18` 之后只有它调 OCR）。
    本函数内部另有一道 `_engine_inflight` 护栏兜底。

    ⚠️ 阈值语义：以**最后一次使用**为起点计算空闲时长 —— 不是"最后一次启动"。
    """
    global _engine, _engine_last_used
    limit = ocr_idle_unload_seconds() if max_idle_seconds is None else float(max_idle_seconds)
    if limit <= 0:
        return False
    with _engine_lock:
        if _engine is None or _engine_last_used is None or _engine_inflight > 0:
            return False
        idle = time.monotonic() - _engine_last_used
        if idle < limit:
            return False
        _engine = None
        _engine_last_used = None
    # 版面检测与 OCR 共用同一个空闲判据（不另设计时器）：OCR 卸了，它一起卸。
    layout_detect_mod.unload()
    logger.info(
        "[OCR] 引擎已空闲 %.0fs（阈值 %.0fs）⇒ 卸载 OCR 引擎释放内存（下次使用自动重建）",
        idle, limit,
    )
    return True


def _silence_rapidocr_logger() -> None:
    """把 RapidOCR 的日志级别压到 WARNING。

    ⚠️ **必须在 `RapidOCR()` 实例化之后调用**（原因见 `_get_engine` 内注释）：
    实例化会覆盖 level，且它 `propagate=False` + 自带 handler，
    故 **logger 与其 handlers 都要设** —— 只设 logger.level 时日志仍会照打（实测）。
    """
    lg = logging.getLogger("RapidOCR")
    lg.setLevel(logging.WARNING)
    for h in lg.handlers:  # handler 的 level 独立于 logger，必须一并设置
        h.setLevel(logging.WARNING)


def _run_with_timeout(fn, timeout: int, on_release=None):
    """在 daemon 线程里跑 `fn`，超时返回 None。

    用裸 `threading.Thread(daemon=True)` 而非 `ThreadPoolExecutor`：
    后者的工作线程是 non-daemon 且注册了 atexit join，一旦某个 OCR 卡住，
    **整个进程都无法退出**；daemon 线程则随主进程一起结束。

    ``on_release``（B2-04）：真正的工作线程结束（或主线程确认它已结束）时恰好调用一次
    —— 超时返回后线程仍在跑，调用方（`_run_engine`）必须等它真正结束再释放 in-flight 计数。
    """
    box: dict = {}
    lock = threading.Lock()
    state = {"released": False}

    def _release() -> None:
        with lock:
            if state["released"]:
                return
            state["released"] = True
        if on_release is not None:
            try:
                on_release()
            except Exception:  # noqa: BLE001
                pass

    def _wrap() -> None:
        try:
            box["value"] = fn()
        except Exception as e:  # noqa: BLE001  线程内异常必须兜住，否则静默丢失
            box["error"] = e
        finally:
            _release()

    t = threading.Thread(target=_wrap, daemon=True, name="ssr-ocr")
    t.start()
    t.join(timeout)
    if t.is_alive():
        logger.warning("图片 OCR 超时（>%ss），放弃等待并返回空结果", timeout)
        return None
    _release()   # 幂等兜底（正常已由 _wrap 的 finally 调用）
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _prepare_for_engine(
    data: bytes,
    max_side: int = OCR_MAX_SIDE,
    *,
    notes: Optional[list] | None = None,
) -> bytes | None:
    """为引擎生成**内存内**的压缩副本；最长边已达标则直接复用原字节。

    ``max_side``：目标最长边，默认 ``OCR_MAX_SIDE``（OCR 侧行为**完全不变**）。
    ⚠️ **VLM 转写侧传更小的值**（`transcribe.VLM_MAX_SIDE = 1600`）—— 2026-09-19 实测
    （`scripts/eval_vlm_image_resolution.py`，12 样本 × 4 档，以生产 2000 档为基准）：
    **1600 单张耗时 −13%、LCS/BC/金额召回均在噪声内**；1280 亦可用；**1024 明确伤金额**
    （−0.047）⇒ **勿再往下调**。
    ⚠️ **三处（OCR / 图生文 / 转写）共用本函数、而非各自实现缩图**，这是有意的：保证
    「原图不可变、副本不落盘」约束、
    通道语义（回编码 PNG 规避 BGR/RGB 歧义）与 RGB 转换在三处（OCR / 图生文 / 转写）**一致**。

    返回可喂给引擎的字节；不可用时返回 None。**全程不落盘**（见模块 docstring 的
    OCR 专用副本策略）：副本随函数返回失去引用并被 GC 回收，无需任何清理逻辑。

    ⚠️ **为什么回编码成字节而不是直接传 ndarray**（实测踩到的坑）：
    RapidOCR 的 `img_content` 接受 ndarray，但它按 OpenCV 的 **BGR** 约定解释；
    而 Pillow 解码出来的是 **RGB**。直接 `np.array(pil_img)` 传进去会让红蓝通道互换，
    彩色文档（红章、彩色表格线）识别率下降，且**不报错**、极难发现。
    回编码成 PNG 字节让引擎自己走标准解码路径，从根上规避通道歧义。
    尺寸已达标的小图直接返回原字节，零额外编解码开销。
    """
    try:
        from PIL import Image  # noqa: PLC0415
    except ImportError:
        # 无 Pillow 也能识别：引擎自带 cv2 解码路径，只是无法缩放（大图偏慢）
        logger.info("Pillow 未安装，跳过 OCR 前缩放（识别仍可用，大图较慢）")
        notes_mod.add(notes, "dep", "Pillow 未安装，跳过 OCR 前缩放（大图会明显变慢）")
        return data
    # HEIC/HEIF/AVIF 需先注册解码器，否则下面的 Image.open 会抛 UnidentifiedImageError
    _ensure_heif()
    try:
        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
        with Image.open(io.BytesIO(data)) as im:
            # 按**图片头**先拦像素炸弹：PIL 只在超过阈值 2 倍时才抛错，
            # 1~2 倍区间仅发 warning —— 显式二次检查才拦得住。
            if im.width * im.height > MAX_IMAGE_PIXELS:
                logger.warning(
                    "图片像素超安全上限（%dx%d），拒绝 OCR 以防内存爆炸",
                    im.width, im.height,
                )
                notes_mod.add(
                    notes, "ocr",
                    f"图片像素超安全上限（{im.width}x{im.height}），未识别",
                )
                return None
            if max(im.size) <= max_side:
                return data
            im.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
    except Image.DecompressionBombError:
        # 必须**单独**拦：像素炸弹绝不能被当作「预处理失败」而原样交给引擎，
        # 否则引擎照样要解码，内存爆炸的风险原封不动地漏过去。
        logger.warning("图片像素超 PIL 安全阈值（疑似解压炸弹），拒绝 OCR")
        notes_mod.add(notes, "ocr", "疑似解压炸弹，拒绝识别")
        return None
    except Exception as e:  # noqa: BLE001  预处理失败不致命：交引擎自己试解码
        # ⚠️ 这条**必须上报**：回退原字节意味着引擎直接吃原图 ⇒ 耗时可能翻数倍，
        #    正是 2026-09-20 那次 26MP OCR 超时的可疑诱因之一（只打日志时完全无痕）。
        logger.warning("图片预处理失败，按原字节交给引擎：%s", e)
        notes_mod.add(
            notes, "ocr",
            f"预处理失败，已按原图交给引擎（会更慢）：{type(e).__name__}",
        )
        return data


@dataclass(frozen=True)
class OcrResult:
    """OCR 一页的结果：正文行 + **与之严格对齐**的逐行置信度（2026-09-19 新增）。

    为什么要暴露 `scores`：`transcribe.should_transcribe` 的「难页」判据原来只有
    「乱码 / 字数」两维，而**实测标定（见 `_tmp_calib_signal.py` 的结论）显示
    替换符率与私用区率在 18 页 × 4 档降质里**恒为 0**，只有「低置信度行占比」
    能把"读坏"与"读对"分开（高保真组 0.017 vs 低保真组 0.487）。

    ⚠️ ``scores`` 为空元组 = **引擎未提供置信度**（或没识别出任何行）——
    调用方必须把它与「置信度全为 0」区分开：前者**不该**触发低置信度判据。

    💡 为什么要暴露 ``rects``（2026-09-20，表格结构化 S1）：
    表格的**行列结构**只存在于**位置**里 —— `lines` 是一串彼此无关的文本（实测表格页会被
    打成"一格一行"的碎片），没有坐标就无从知道"哪个数字属于哪一行/哪一列"。
    暴露坐标是「表格结构化」的前置条件（本次**只暴露、不改任何现有行为**）。
    """

    #: 识别出的非空文本行（已按阅读顺序重排）
    lines: tuple[str, ...] = ()
    #: 与 `lines` **逐行对齐**的置信度；空 = 未提供
    scores: tuple[float, ...] = ()
    #: 与 `lines` **逐行对齐**的检测框外接矩形 ``(x0, y0, x1, y1)``；空 = 未提供。
    #: ⚠️ 与 `scores` 同一套对齐护栏：长度不符或过滤空行时未同步 ⇒ **整体丢弃**，
    #: 绝不错位配对（错位比缺失更糟：会把 A 格的坐标安到 B 格上，静默污染结构）。
    rects: tuple[tuple[float, float, float, float], ...] = ()
    #: ⚠️ **检测框所在坐标系的画布尺寸**（`F5b`，2026-09-22）：`rects` 是在**这一次实际送进
    #: 引擎的那张图**上量的，而 OCR 前会按 `max_side` 缩放（见 `_prepare_payload`）⇒
    #: 想把坐标变成"占整页的比例"（前端才能在任意显示尺寸上叠加），就必须知道这个尺寸。
    #: ``None`` = 未知（Pillow 缺失、读头失败）⇒ 调用方**必须放弃**画框，不得猜。
    width: Optional[int] = None
    height: Optional[int] = None
    #: 版面区域（W2，2026-12-08）：空 = 未检测 / 检测失败 / 开关关闭。
    #: ⚠️ 与 `rects` **同一坐标系**（payload 空间）——`layout_detect.detect()` 吃的是同一份 payload。
    regions: tuple[layout_detect_mod.Region, ...] = ()
    #: payload 相对**原图**的缩放比（原图 → payload）。1.0 = 未缩放。
    #: 为什么需要：`payload` 在本函数返回后即丢，下游只有 `rects/width/height`（payload 空间）；
    #: 要回原图裁剪或对齐，必须知道这个比值（`_PDF_RENDER_SCALE=2.0` 时原图与 payload 差一倍）。
    payload_scale: float = 1.0
    #: ⚠️ **非致命降级说明**（2026-09-20）：本次识别**没做成**或**被打折扣**时的原因    #: （超时 / 引擎缺失 / 像素超限 / 预处理回退…）。``None`` = 正常。
    #: 语义与 `attachments.clean_note` 对齐：**只记降级、不记正常**；
    #: 由 `extract` 收进 sink、最终落到界面（见 `app/ingest/notes.py`）。
    #:
    #: 为什么必须有它：OCR 失败时本函数**只打日志**，上游拿到的是「空文本」——
    #: 而 `vision` 的 `empty_only` 恰好会因「OCR 为空」补一条画面描述 ⇒ 附件变成
    #: 「有内容的成功」，**界面显示已清洗、库里一个字都搜不到**（2026-09-20 实锤）。
    note: Optional[str] = None

    @property
    def text(self) -> Optional[str]:
        """多行文本（与 `ocr_text` 的历史返回语义一致：无行 ⇒ None）。"""
        return "\n".join(self.lines) or None


def ocr_result(
    data: bytes,
    layout_cfg: Optional[layout_mod.LayoutConfig] = None,
    notes: Optional[list] | None = None,
) -> OcrResult:
    """图片 → `OcrResult`（含逐行置信度）。护栏与 `ocr_text` **完全一致**。

    本函数是「富结果」入口；`ocr_text` 是它的薄壳（只取 `.text`）——
    两者共用同一份护栏与预处理，**不会出现"一个过一个不过"**。

    🔴 ``notes``（审计 P1-1，2026-10-03 修复）：**非致命降级的上报通道，必须传**。

    背景：本函数原先**每个降级分支都只 `return OcrResult()`**（走缺省 ``note=None``），
    而下游 ``extract.py`` 有两处 ``notes_mod.add_from(sink, "ocr", ocr.note)``
    是**唯一**指望这个字段的地方 ⇒ **生产端从未接线、消费端恒 no-op**，
    于是 2026-09-20 记载的那次实锤事故（`clean_status=done` + `clean_error=None`
    + `clean_note=None` + 库里一个字搜不到）当时**只修了消费端**。

    现在两条路都接上了：
      ① 本函数把各分支的降级原因**既**写进局部 sink、**也**填进 ``OcrResult.note``
         （两者同源，避免「上报文案」与「返回值」两处各写一份而漂移）；
      ② ``_prepare_for_engine(data, notes=notes)`` 把 notes 透传下去 ——
         它内部本来就有 4 处 ``notes_mod.add``（Pillow 缺失 / 像素超限 / 解压炸弹 /
         预处理回退），此前**全部空跑**。

    ⚠️ 形参默认 ``None`` 是为了**不改变既有调用点的行为**（``notes.add`` 是空安全的），
    但**清洗链路必须显式传入 sink** —— 见 ``extract.py`` 的两个调用点。
    """
    # 局部 sink：与传入的 notes 合并上报（传入 None 时仍能拿到本函数自己产生的降级）
    local: list = []

    def _report(kind: str, detail: str) -> None:
        notes_mod.add(local, kind, detail)
        notes_mod.add(notes, kind, detail)

    try:
        if not data:
            return OcrResult()
        if len(data) > OCR_MAX_INPUT_BYTES:
            logger.info("图片超 OCR 护栏（%d > %d 字节），跳过识别", len(data), OCR_MAX_INPUT_BYTES)
            _report("ocr", f"图片超 OCR 护栏（{len(data)} > {OCR_MAX_INPUT_BYTES} 字节），未识别")
            return OcrResult(note=_join_notes(local))
        # ⚠️ 调 `_prepare_for_engine` 时**必须容忍桩/替换实现不认 `notes` 关键字**。
        #
        #    背景：项目里有多处测试用 `monkeypatch.setattr(image_mod, "_prepare_for_engine",
        #    lambda d: d)` 这种**单参 lambda** 打桩（`test_layout.py:378` 等）。若这里直接
        #    `notes=local`，桩会抛 `TypeError: unexpected keyword argument 'notes'`，
        #    而该异常被本函数外层的宽 `except` **静默吞成 `return OcrResult()`**
        #    ⇒ 表现为「OCR 突然一个字都认不出」且**日志只有一行 warning、无任何报错**
        #    （2026-10-03 实测：`test_layout` 一条用例变红，排查成本远高于改一行）。
        #
        #    纪律：**新增的关键字参数不得破坏既有可替换点**（测试桩也是调用点）。
        #    ⇒ 传不出去就退回两参调用；`local` 收不到预处理阶段的降级只是少几条 note，
        #       不影响正确性（且那种桩本就是测试替身，不该指望它的副作用）。
        try:
            payload = _prepare_for_engine(data, notes=local)
        except TypeError:
            payload = _prepare_for_engine(data)
        # ⚠️ `_prepare_for_engine` 只认它拿到的那个 sink ⇒ 上面传的是 `local`，
        #    它内部的降级（像素超限 / 解压炸弹 / 预处理回退）**不会**自动进调用方的 `notes`。
        #    必须在这里补同步，否则「只传 sink 不看返回值」的调用路径收不到这几条 ——
        #    而 extract.py 现在正是靠 sink 上报（`add_from(sink,...)` 读 ocr.note 只是双保险）。
        for n in list(local):
            notes_mod.add(notes, n.kind, n.detail)
        if not payload:
            # `_prepare_for_engine` 已把原因写进 local（像素超限 / 解压炸弹 / 预处理失败）
            return OcrResult(note=_join_notes(local))
        engine = _get_engine()
        if engine is None:  # 依赖缺失（_get_engine 已记日志）
            _report("dep", "OCR 引擎不可用（依赖缺失），未识别")
            return OcrResult(note=_join_notes(local))
        res = _run_engine(engine, payload, layout_cfg)
        if res is None:      # 超时 / 线程内异常（`_run_with_timeout` 的约定）
            # ⚠️ 这条最要紧：超时不写 note ⇒ 界面显示"已清洗"、库里搜不到字（2026-09-20 实锤）
            _report("ocr", "OCR 超时或引擎异常，未识别到文字")
            return OcrResult(note=_join_notes(local))
        if not res.lines:
            # 引擎跑成了但一行都没读出来 —— 与「成功读到空页」不同，同样要说清
            _report("ocr", "OCR 未识别到任何文字（图片可能过淡 / 空白 / 分辨率过低）")
        # 正常路径：把预处理阶段可能产生的降级（缩放、预处理回退）也带进 note
        if local:
            res = replace(res, note=_join_notes(local))
        # payload 相对**原图**的缩放比（原图 → payload）：下游回原图裁剪/对齐要用。
        # ⚠️ 只读图片头（`_canvas_size` 不解码整图），失败则保持 1.0（宁可保守不可猜）。
        if res.width:
            ow, _ = _canvas_size(data)
            if ow:
                res = replace(res, payload_scale=res.width / ow)
        return res
    except Exception as e:  # noqa: BLE001  识别失败不阻断上传/回填
        logger.warning("图片 OCR 失败：%s", e)
        _report("ocr", f"图片 OCR 失败：{type(e).__name__}")
        return OcrResult(note=_join_notes(local))


def _join_notes(sink: list) -> Optional[str]:
    """把 sink 里的多条降级合成 ``OcrResult.note`` 那一行文本。

    ⚠️ 与 ``pipeline`` 侧 ``Prepared.note_text`` 的汇总口径**保持一致**（``kind：detail``
    用全角冒号连接）—— 否则同一件事在 ``clean_note`` 与 ``OcrResult.note`` 里
    会长得不一样，排查时对不上。空 sink ⇒ ``None``（= 无降级，符合字段语义）。
    """
    if not sink:
        return None
    parts = []
    for n in sink:
        detail = getattr(n, "detail", None)
        parts.append(f"{n.kind}：{detail}" if detail else str(n.kind))
    return "；".join(parts)



def _run_engine(engine, payload: bytes, layout_cfg: Optional[layout_mod.LayoutConfig]):
    """跑一次引擎，并在**同处**维护两项记账（引擎空闲卸载的判据来源）。

    ① `_engine_last_used` = 空闲时长的**起点**：在**调用前后各更新一次**
       —— 开头更新让"正在跑的这次"也算刚用过；结尾更新让"刚跑完"重新计时。
    ② `_engine_inflight` > 0 ⇒ `unload_if_idle` **绝不卸载**。

    ⚠️ 记账与调用**写在同一个函数里**是有意的：唯一调用点 ⇒ 结构上不可能漏记账
    （若散在调用点，将来新增一个 OCR 入口就会悄悄绕过卸载的护栏）。
    """
    global _engine_last_used, _engine_inflight
    _engine_last_used = time.monotonic()
    _engine_inflight += 1
    lock = threading.Lock()
    state = {"released": False}

    def _release() -> None:
        # B2-04：超时返回后工作线程仍在用引擎 ⇒ in-flight 计数必须等线程真正结束才减，
        #   否则 unload_if_idle 会卸掉仍在用的引擎（瞬时双份 onnx 内存）。
        global _engine_last_used, _engine_inflight
        with lock:
            if state["released"]:
                return
            state["released"] = True
        _engine_inflight -= 1
        _engine_last_used = time.monotonic()

    try:
        return _run_with_timeout(
            lambda: _recognize_rich(engine, payload, layout_cfg), OCR_TIMEOUT_SECONDS,
            on_release=_release,
        )
    except BaseException:
        _release()
        raise


def ocr_text(
    data: bytes, layout_cfg: Optional[layout_mod.LayoutConfig] = None
) -> str | None:
    """图片 → 纯文本（OCR）。依赖缺失/超限/失败/超时/无文字一律返回 None，绝不抛异常。

    返回的多行文本按识别顺序用 `\\n` 连接 —— 与其它抽取器的「行」语义一致，
    供后续 `clean.py` 做版面还原与切分。

    ``layout_cfg``（F3，2026-09-19）：**阅读顺序重排**配置。为 ``None`` 时行为与接入前
    **逐字相同**（不重排）—— 与 `vision_cfg` 同一「安全增量」约定：由调用方
    （`pipeline.prepare`）解析后传入；`layout.resolve_config` 是 async（要读 DB），
    而本函数刻意保持同步。

    ⚠️ 需要**逐行置信度**时改用 `ocr_result`（本函数是它的薄壳，行为逐字不变）。
    """
    return ocr_result(data, layout_cfg).text


def _recognize_rich(
    engine, payload: bytes, layout_cfg: Optional[layout_mod.LayoutConfig] = None
) -> OcrResult:
    """调引擎识别，返回**正文行 + 与之严格对齐的逐行置信度**。

    ``txts`` 为 None（无文字）→ 空结果。

    **阅读顺序重排的位置很关键**（2026-09-19，F3）：
    ⚠️ 必须拿**未过滤**的 `txts` 去重排 —— `layout` 的工作方式是"用 `boxes` 的几何
    去置换 `txts`"，两者靠**下标**一一对应；一旦先剔除空串，下标就与 `boxes` 脱钩，
    置换会把 A 行的文字安到 B 行上（**静默的数据污染**，不会报错）。
    故顺序固定为：取原始 txts/scores → 用**同一个置换**同步重排 → 才过滤空白。
    ⚠️ scores 必须跟着**同一次**置换走（不能各自调一次重排）—— 见
    `layout.compute_order` 里那段说明。

    置信度有两条**对齐护栏**（任一不满足即整体丢弃 scores，绝不错位配对）：
    ① 引擎给的 `scores` 与 `txts` 长度不等 ⇒ 丢弃；
    ② 过滤空行时**同步过滤** scores（下标同源）。

    检测框（`rects`，2026-09-20 S1）走**同一套规则**：与 `txts` 不同长 ⇒ 丢弃；
    跟着**同一次置换**重排；过滤空行时同步过滤 ⇒ 与 `lines` 严格逐行对齐。
    """
    res = engine(payload)
    raw = list(getattr(res, "txts", None) or [])
    sc = [float(s) for s in (getattr(res, "scores", None) or [])]
    if len(sc) != len(raw):
        sc = []                     # ⚠️ 长度不匹配 ⇒ 视为「引擎未提供」，宁可没有也不错位
    bx = layout_mod.rects_from_boxes(getattr(res, "boxes", None))
    if len(bx) != len(raw):
        bx = []                     # 同上：坐标错位比缺失更糟（会静默污染表格结构）
    cw, ch = _canvas_size(payload)
    # 版面预筛（W0）：表格主导页**跳过重排**。
    # ⚠️ 2026-12-08 实测**未证实收益**：78 含表页页级胜负 39:39，阈值扫描最好 64%（基线 50%）。
    #    ⇒ `layout.regions` 缺省 False；本分支仅为重测保留，**不得**据此改默认值。
    # ⚠️ 检测失败返回空元组 ⇒ classify 得 unknown ⇒ 照常重排（降级方向 = 现状，不是丢内容）。
    skip_order = False
    regions: tuple[layout_detect_mod.Region, ...] = ()
    # ⚠️ `cw/ch` 为 None（图片头读不出）时**不判**：分类需要真实画布面积，拿 None 去算会抛。
    if layout_cfg is not None and layout_cfg.regions and cw and ch:
        regions = layout_detect_mod.detect(payload)
        # 按页自动（2026-12-08）：**没有表格区**的页等同未检测 —— 纯文本页不路由、不进候选 A，
        # 行为与"关闭检测"逐字相同；含表的页才多做事。
        if regions and not any(r.kind == "table" for r in regions):
            regions = ()
        shape = layout_detect_mod.classify(regions, cw, ch)
        skip_order = layout_detect_mod.should_skip_reorder(shape)
    if layout_cfg is not None and len(raw) >= 2 and not skip_order:
        order = layout_mod.compute_order(
            getattr(res, "boxes", None),
            len(raw),
            strategy=layout_cfg.active_strategy,
            x_gap_ratio=layout_cfg.x_gap_ratio,
            y_gap_ratio=layout_cfg.y_gap_ratio,
        )
        if order is not None:
            raw = [raw[i] for i in order]
            sc = [sc[i] for i in order] if sc else []
            bx = [bx[i] for i in order] if bx else []
    keep = [i for i, t in enumerate(raw) if t and t.strip()]
    return OcrResult(
        lines=tuple(raw[i].strip() for i in keep),
        scores=tuple(sc[i] for i in keep) if sc else (),
        rects=tuple(bx[i] for i in keep) if bx else (),
        width=cw,
        height=ch,
        regions=regions,
    )


def _canvas_size(payload: bytes) -> tuple[Optional[int], Optional[int]]:
    """取「引擎看到的画布」尺寸（只读图片头，不整张解码）。

    为什么需要：`rects` 在**缩放后**的空间里量（`_prepare_payload` 会按 `max_side` 缩），
    归一化必须用同一个基准，否则比例整体偏差、框会画歪（且**不报错**）。
    失败一律返回 ``(None, None)`` ⇒ 上层放弃画框（"宁可缺席不可猜错"）。
    """
    try:
        from PIL import Image  # noqa: PLC0415
    except ImportError:
        return None, None
    try:
        with Image.open(io.BytesIO(payload)) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001  读头失败不致命，只是没有可用坐标
        return None, None


def _recognize(
    engine, payload: bytes, layout_cfg: Optional[layout_mod.LayoutConfig] = None
) -> list[str]:
    """`_recognize_rich` 的**薄壳**（只取正文行），返回类型与行为逐字不变。

    ⚠️ 刻意保持 `list[str]`：既有调用点与测试替身都按 list 构造/断言，
    改返回类型会一次性打掉一批 —— 与「抽取边界参数」那次同类
    （见 `app/ingest/options.py` 的模块说明）。需要置信度时用 `_recognize_rich`。
    """
    return list(_recognize_rich(engine, payload, layout_cfg).lines)


# --- 供其它 AI 客户端复用（step 8 `vision.py`，2026-09-18）--------------------
# ⚠️ 下面两个工具**不是 OCR 私有**，图生文需要**完全相同的语义**：
#   · `prepare_for_engine` 产出的是「供引擎使用的内存副本」——对 VLM 完全同义；
#     复用同一份副本可**避免二次解码**，并自动继承「原图不可变、副本不落盘」的既有约束
#     （见模块 docstring 的 OCR 专用副本策略）。
#   · `run_with_timeout` 是**通用软超时执行器**（daemon 线程），图生文的超时语义与 OCR 一致。
# 刻意保留 `_` 私有名（既有调用点与文档引用零改动），公开名供跨模块使用。
prepare_for_engine = _prepare_for_engine
run_with_timeout = _run_with_timeout
