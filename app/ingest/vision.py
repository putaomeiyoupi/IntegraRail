"""图片 → 画面描述（图生文，step 8；规格见 `docs/INGEST_CLEANING_PLAN.md` §9）。

**解决什么**：OCR 只把「图上的字」变成可检索文本。现场照片 / 设备外观 / 场地云层这类
「**图上没有字**」的图在库里等于空的（无可用 chunk）⇒ 用户用任何描述性语句都召回不到，
而文件明明在库里、在 UI 上也看得见。本模块调 VLM 生成**画面描述**，把它当普通文本走既有
`clean → chunk → embed` 链路 ⇒ **零迁移、查询侧零改动**（与 OCR 文本同表、同向量空间）。

**⭐ 分工红线（2026-09-18 实测确立，勿删）**：**文字一律走 OCR，画面一律走 VLM**。
prompt 里已明令「不要转录文字」，但实测（ShopSign 中文招牌实景照 50 张）显示：
**在「文字即画面主体」的图上，红线 100% 失效** —— VLM 会直接用引号转录店名
（「一家“海澜之家 HLA”服装店的店面」）。根因是**任务本质矛盾**：不转录就描述不出这张图。
故本模块**不只靠 prompt**，而是**落库前过滤**：
`strip_ocr_overlap()` 拿**同图 OCR 文本**剔除描述中的重叠片段；
**若过滤后所剩无几 ⇒ 说明该图内容本来就是文字（该走 OCR）⇒ 返回 None 丢弃描述**。
⭐ 这一条**自动实现了「按文字角色分流」**，无需另设「文字占画面比例」之类的判据。

**触发判据（`vision.mode`）**
- `empty_only`（**默认**）= 仅当 OCR 结果为空 / 过短（< `VISION_MIN_OCR_CHARS`）才生成；
- `always`（**推荐**）= 所有图片都**尝试**生成，但**仍受上面的过滤 + 丢弃约束**
  （这也是它与旧「硬性互斥」的区别：混合型照片不再丢画面语义）。

**护栏（与 `image.py` 同构，不另造一套）**
- 字节上限沿用 `image.OCR_MAX_INPUT_BYTES`（与上传单文件上限同值，**必须 ≥** 上传上限，
  否则手机会照在进 VLM 前被**静默跳过** ⇒「能上传却搜不到」）；
- 最长边沿用 `image.OCR_MAX_SIDE`（2000px）、像素上限沿用 `image.MAX_IMAGE_PIXELS`（5000 万）；
- **复用同一份内存副本**（`image.prepare_for_engine`）⇒ 避免二次解码；
- 超时是**软超时**（Python 无法强杀线程），语义与 `image.py` 的 OCR 超时一致。
  ⚠️ 默认 **120s** 远大于 OCR 的 30s：VLM 需自回归生成 token，且**首次请求含模型加载**。
  实测三档耗时（2026-09-18，Qwen3-VL-8B Q4 + mmproj-F16 / RTX 3080 12G，LM Studio 日志取证）：

  1. **引擎加载 ≈ 3–4s**（2026-09-18 全天日志中 **13 次加载无一例外**都是 3–4s，如
     `03:22:06 → 03:22:09`；引擎内相对时间 `0.00.034` → `0.03.430` = 3.40s）；
  2. 已加载后**首个请求** 8–10s（含 vision encoder 初始化）；
  3. 预热后 2.3–2.8s/张。

  ⚠️ **曾观测到一次失败，但它的报错措辞极具误导性**：`03:14:54` 该次加载**已成功**
  （日志有 `llama_server: model loaded`）→ `03:15:50`（**56 秒后**）客户端断开，
  LM Studio 记 `Client disconnected. Stopping generation...` +
  `Failed to load model ... Engine protocol startup was aborted`。
  ⚠️ 真相：引擎**早已就绪**，是被「客户端断开」**停掉**的，**不是加载失败**
  （判据：报错前 56 秒就有 `model loaded`，且这 56 秒内**没有任何 loading 动作**）。
  真因是**那次请求本身耗时超过了客户端当时的 60s 超时**。
  ⇒ 超时给到 **120s** 的意义：**别让客户端先放弃、反过来把引擎也带停**
  （客户端一断，LM Studio 立即 `Stopping generation` ⇒ 下次请求还得重新加载）。

⚠️ **原图不可变**：只读入参字节，压缩副本仅在内存中生成、**不落盘**、无需清理逻辑。
⚠️ **失败/超时一律返回 None**，绝不阻断上传与其余 chunk 落库（沿用「抽取失败不阻断」哲学）。

**为什么是同步而不是 async**：本函数与 `image.ocr_text` 同族，都在 pipeline 的
**纯同步阶段** `prepare()` 内被调用（配置在外层 async 处解析好再传入）——
保持同步可复用同一套软超时与预处理，且不让 `prepare()` 被迫 async 化。
"""
from __future__ import annotations

import base64
import difflib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx2 as httpx
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from . import image, notes as notes_mod  # 审计 P2：移除未用的 `ai_service` 模块别名（只用到 from-import 的名字形式）
from . import params as params_mod  # 配置注册表（D28/P4：默认值与钳制的真源）
from .ai_service import as_bool, as_float, as_int, build_headers, models_url, pick, read_kv

logger = logging.getLogger("app.ingest.vision")

# ---- DB 配置键（点分命名空间，与 `embedding.*` 同族）------------------------
K_ENABLED = "vision.enabled"
K_API_BASE = "vision.api_base"
K_MODEL = "vision.model"
K_API_KEY = "vision.api_key"
K_TIMEOUT = "vision.timeout_seconds"
K_MAX_TOKENS = "vision.max_tokens"
K_MODE = "vision.mode"
#: ⭐ **D28/P4**：以下两键原为硬编码常量，现可配（有钳制）
K_MIN_OCR_CHARS = "vision.min_ocr_chars"
K_OVERLAP_MIN_CHARS = "vision.overlap_min_chars"

# ---- 内置默认（最低优先级）--------------------------------------------------
# ⚠️ 端口 18080 与 embedding 同源（LM Studio；默认 1234 落在 Windows 排除端口范围内）。
# ⚠️ 真源已迁到 `app/ingest/params.py`（D28/P4）：此处为**派生别名**（保名 ⇒ 调用点零改动）
DEFAULT_API_BASE = params_mod.default_of(K_API_BASE)
# LM Studio 里的**模型标识符**（非仓库名 —— 与 embedding 同坑）
DEFAULT_MODEL = params_mod.default_of(K_MODEL)
# ⚠️ 120s 而非 60s：正常加载只要 2–4s，但**曾观测到一次加载卡住 59s**
#    （客户端先掐断会连带中止引擎启动，见模块 docstring 的三档实测）。
DEFAULT_TIMEOUT = params_mod.default_of(K_TIMEOUT)
DEFAULT_MAX_TOKENS = params_mod.default_of(K_MAX_TOKENS)

# 触发模式
MODE_EMPTY_ONLY = params_mod.MODE_EMPTY_ONLY
MODE_ALWAYS = params_mod.MODE_ALWAYS
VISION_MODES = (MODE_EMPTY_ONLY, MODE_ALWAYS)
DEFAULT_MODE = MODE_EMPTY_ONLY

# OCR 文本短于此长度即视为「图上基本没字」（`empty_only` 模式据此触发）
VISION_MIN_OCR_CHARS = int(params_mod.default_of(K_MIN_OCR_CHARS))

# ---- 重叠过滤参数（据 2026-09-18 实测：红线会漏出店名等短标识符）-------------
# 公共子串短于此长度**不算重叠**：避免把「照片」「店面」这类常用词误判为转录。
OVERLAP_MIN_CHARS = int(params_mod.default_of(K_OVERLAP_MIN_CHARS))
# **连续匹配**长度达到此值即判定为转录（即使占整句比例不高）。
# 实测依据：`粉色招牌上装着白色立体字“DUSTO大東”` 与 OCR 的连续匹配正好 8 字，
# 但占整句仅 8/17 ≈ 0.47 ⇒ **单靠占比阈值会漏检**（50 张实测中真实发生）。
# 取 6 是权衡：真实转录（店名/型号/编号）几乎必然连续 ≥6 字，而正常描述与 OCR
# 偶然连续重合 6 字的概率极低。
OVERLAP_MIN_RUN = 6
# 单句与 OCR 文本的重叠占比 ≥ 此值 ⇒ 判定该句「就是在转录图上文字」⇒ 整句剔除。
SENTENCE_OVERLAP_RATIO = 0.5
# 过滤后剩余内容短于此长度 ⇒ 判定该图「内容本来就是文字」⇒ **丢弃描述**（交给 OCR）。
KEEP_MIN_CHARS = 10

# 落库标记：`content` 前缀供**人**一眼看出「这不是图上文字」（幻觉风险必须对用户可见）；
# `meta_json.source` 供**程序**区分。两者是刻意的**双标记**（见方案 §9.3 ③）。
CONTENT_PREFIX = "[图片描述]"

# 生成指令。⚠️ 这段是**红线的一部分**，但**不能只靠它**（见模块 docstring 的实测结论）：
# 实测在「文字即主体」的图上它会失效，故必须配合 `strip_ocr_overlap()` 过滤。
PROMPT = (
    "只描述这张图片里**可见的画面内容**（场景、物体、环境、光线、构图等）。"
    "不要转录、也不要推断图片中的任何文字、数字、型号或金额。"
    "用中文回答，不超过 120 字。"
)

# 网络类失败的退避重试次数。⚠️ VLM 单次调用较贵（预热后 2–3s；冷启动 + 一次推理可能达数十秒），
# 故只重试 2 次（比 embedding 的 3 次更保守），避免一个坏任务长时间占住 worker。
_RETRY_ATTEMPTS = 2
_RETRY_BASE_SECONDS = 1.0


class VisionError(RuntimeError):
    """VLM 调用失败（网络 / HTTP 错误 / 响应格式异常）。"""


@dataclass(frozen=True)
class VisionConfig:
    """解析后的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。"""

    enabled: bool
    api_base: str
    model: str
    api_key: str
    timeout: float
    max_tokens: int
    mode: str
    #: ⭐ D28/P4：「无字图」判定阈值（同图 OCR 文本短于它才算无字图）
    min_ocr_chars: int
    #: ⭐ D28/P4：重叠过滤的最短参与片段（短于此不参与比对）
    overlap_min_chars: int
    # 每个键的来源：'db' | 'env' | 'default'
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def chat_url(self) -> str:
        return self.api_base.rstrip("/") + "/chat/completions"

    @property
    def db_overridden(self) -> tuple[str, ...]:
        """被 DB 覆盖的键（界面提示「这些已由界面配置接管」）。"""
        return tuple(k for k, v in self.sources.items() if v == "db")


async def resolve_config(db: Optional[AsyncSession] = None) -> VisionConfig:
    """解析 effective 配置：**DB > 环境变量 > 内置默认**（实现真源 `ai_service`）。

    `db` 为 None（CLI / 单测）时仅走「环境变量 > 默认」。
    ⚠️ `enabled` 缺省为 **True**（2026-09-22 用户拍板；此前 False）—— 见下方 `_pick(...)` 处的说明：
    **缺省值写在 `_pick` 的实参里**，改 `as_bool` 的 default 是无效的。
    """
    rows = await read_kv(
        db,
        [K_ENABLED, K_API_BASE, K_MODEL, K_API_KEY, K_TIMEOUT, K_MAX_TOKENS, K_MODE,
         K_MIN_OCR_CHARS, K_OVERLAP_MIN_CHARS],
    )

    def _pick(db_key: str, env_value: str, default: Any) -> tuple[Any, str]:
        return pick(rows, db_key, env_value, default)

    # ⚠️⚠️ **真源 = 这里的第 3 个实参（内置默认值）**，**不是**下面 `as_bool(..., True)` 的第 2 个！
    #    `as_bool` 的 `default` 只在"值为**空串**"时才生效；只要这里给了非空默认（"0"/"1"），
    #    那个 default 就**永远用不上**。2026-09-22 改默认值时**栽在这上面**：
    #    只把 `as_bool` 的 False 改成 True ⇒ **行为一点没变，而所有测试都是绿的**
    #    （"测试不受影响" ≠ "改动生效"）⇒ 唯一判据是 `resolve_config(None).enabled` 的**实际返回值**。
    en_raw, s_en = _pick(K_ENABLED, settings.vision_enabled, "1")
    base_raw, s_base = _pick(K_API_BASE, settings.vision_api_base, DEFAULT_API_BASE)
    model_raw, s_model = _pick(K_MODEL, settings.vision_model, DEFAULT_MODEL)
    key_raw, s_key = _pick(K_API_KEY, settings.vision_api_key, "")
    to_raw, s_to = _pick(K_TIMEOUT, settings.vision_timeout_seconds, "")
    mt_raw, s_mt = _pick(K_MAX_TOKENS, settings.vision_max_tokens, "")
    mode_raw, s_mode = _pick(K_MODE, settings.vision_mode, DEFAULT_MODE)
    moc_raw, s_moc = _pick(K_MIN_OCR_CHARS, "", params_mod.default_of(K_MIN_OCR_CHARS))
    omc_raw, s_omc = _pick(K_OVERLAP_MIN_CHARS, "", params_mod.default_of(K_OVERLAP_MIN_CHARS))

    mode = str(mode_raw).strip().lower()
    if mode not in VISION_MODES:
        # 非法值回落默认模式（配置界面下拉理论上不会产生，但 DB 可被直接改）
        logger.warning("vision.mode 取值非法（%r），回落 %s", mode, DEFAULT_MODE)
        mode = DEFAULT_MODE

    return VisionConfig(
        # ⚠️ 缺省改为 **True**（2026-09-22 用户拍板）：这四项是清洗链路**该做**的事，
        #    不再靠"默认关"来回避。⚠️ 但它会把图片送到所配 VLM 服务 ⇒
        #    **服务不在本机时内容即离开本机**，该事实由设置页的
        #    「数据是否离开本机」提示条如实展示（判据 `ai_service.is_loopback`）。
        enabled=as_bool(str(en_raw), True),
        api_base=str(base_raw).strip() or DEFAULT_API_BASE,
        model=str(model_raw).strip() or DEFAULT_MODEL,
        api_key=str(key_raw).strip(),
        # B2-02：与 transcribe 对齐 —— 钳制写在解析处（DB 可被直接改，不依赖界面）
        timeout=float(params_mod.clamp(K_TIMEOUT, as_float(str(to_raw), DEFAULT_TIMEOUT))),
        max_tokens=int(params_mod.clamp(K_MAX_TOKENS, as_int(str(mt_raw), DEFAULT_MAX_TOKENS))),
        mode=mode,
        min_ocr_chars=int(params_mod.clamp(K_MIN_OCR_CHARS, moc_raw)),
        overlap_min_chars=int(params_mod.clamp(K_OVERLAP_MIN_CHARS, omc_raw)),
        sources={
            "enabled": s_en,
            "api_base": s_base,
            "model": s_model,
            "api_key": s_key,
            "timeout_seconds": s_to,
            "max_tokens": s_mt,
            "mode": s_mode,
            "min_ocr_chars": s_moc,
            "overlap_min_chars": s_omc,
        },
    )


def should_describe(
    ocr_text: Optional[str],
    mode: str = DEFAULT_MODE,
    *,
    min_ocr_chars: int = VISION_MIN_OCR_CHARS,
) -> bool:
    """是否应当为该图生成描述（触发判据）。

    - `empty_only`：OCR 为空或过短（< `VISION_MIN_OCR_CHARS`）才生成 —— 有文字的图已有语料；
    - `always`：一律尝试（**但仍会被 `strip_ocr_overlap` 过滤 + 丢弃**，见模块 docstring）。

    ⚠️ 判据刻意用「**OCR 文本长度**」而非「chunk 数」：chunk 数受切分参数影响，
    长度才是「图上到底有没有字」的直接原因。
    """
    if mode == MODE_ALWAYS:
        return True
    return len((ocr_text or "").strip()) < min_ocr_chars


# ---- OCR 重叠过滤（红线兜底）-------------------------------------------------
# 标点作为切句边界：中英文标点都要认（VLM 输出可能中英混杂）。
_SENTENCE_SPLIT_CHARS = "。！？；!?;\n"
# 归一化时剔除的字符：空白 + 常见标点（比对只看「字」，不看排版）
_STRIP_CHARS = " \t\r\n\u3000，。、；：！？,.;:!?\"'“”‘’（）()[]【】<>《》—-…~·|/\\"


def _normalize(text: str) -> str:
    """归一化：去除空白与标点（含中英文），只保留实义字符，用于重叠比对。"""
    if not text:
        return ""
    out = [ch for ch in text if ch not in _STRIP_CHARS]
    return "".join(out)


def _is_transcribed(
    fragment_norm: str, ocr_norm: str, *, min_chars: int = OVERLAP_MIN_CHARS
) -> bool:
    """判断一个句子是否「**就是在转录图上文字**」。

    两条判据**满足其一**即算（阈值均据 2026-09-18 的 50 张实测调出，勿轻易改）：
    1. **连续匹配块** ≥ `OVERLAP_MIN_RUN`（6 字）—— 覆盖「店名 / 型号被整段抄进去」
       这类**占比不高但特征极强**的情况。实测样本：
       `粉色招牌上装着白色立体字“DUSTO大東”` 与 OCR 的连续匹配正好 8 字，占比却只有
       8/17 ≈ 0.47，**单靠占比判据会漏检**。
    2. **匹配占比** ≥ `SENTENCE_OVERLAP_RATIO`（0.5）—— 覆盖「整句几乎照抄」的情况。

    ⚠️ 两条**都必须留**：只留占比会漏掉第 1 类（已实测发生）；只留连续块会把长句里的
    偶然重合放大成整句剔除（误杀画面描述）。
    """
    if len(fragment_norm) < min_chars or not ocr_norm:
        return False
    matcher = difflib.SequenceMatcher(None, fragment_norm, ocr_norm, autojunk=False)
    blocks = matcher.get_matching_blocks()
    if max((b.size for b in blocks), default=0) >= OVERLAP_MIN_RUN:
        return True
    matched = sum(b.size for b in blocks)
    return matched / len(fragment_norm) >= SENTENCE_OVERLAP_RATIO


def strip_ocr_overlap(
    desc: str, ocr_text: Optional[str], *, min_chars: int = OVERLAP_MIN_CHARS
) -> str:
    """剔除描述中**与同图 OCR 文本重叠**的片段，返回剩余文本（可能为 `""`）。

    **为什么必须做**：prompt 禁止转录的文字约束在「文字即画面主体」的图上会失效
    （50 张招牌照实测 100% 越界），必须用**机械过滤**兜底 —— 详见模块 docstring。

    策略（**句级**，简单可解释可测）：
    - 按中英文标点切句；逐句算与 OCR 文本的重叠占比；
    - 占比 ≥ `SENTENCE_OVERLAP_RATIO` ⇒ 判定该句就是在转录图上文字 ⇒ **整句剔除**；
    - 其余句子保留并重新拼接。

    ⚠️ 句子被剔除后**不做「空引号」之类的修补**：调用方拿到的就是「剩余可用语料」，
    残缺标点对检索毫无影响，补它反而增加出错面。
    """
    if not desc:
        return ""
    ocr_norm = _normalize(ocr_text or "")
    # 没有 OCR 文本可比对（如 OCR 失败）⇒ 无从判断，原样返回（不误删）
    if not ocr_norm:
        return desc.strip()

    kept: list[str] = []
    buf = ""
    for ch in desc:
        buf += ch
        if ch in _SENTENCE_SPLIT_CHARS:
            if not _is_transcribed(_normalize(buf), ocr_norm, min_chars=min_chars):
                kept.append(buf)
            buf = ""
    if buf and not _is_transcribed(_normalize(buf), ocr_norm, min_chars=min_chars):
        kept.append(buf)
    return "".join(kept).strip()


def source_meta(model: str) -> str:
    """落库用的 `meta_json` 快照（供**程序**区分来源；前缀供**人**看）。"""
    return json.dumps({"source": "vision", "model": model}, ensure_ascii=False)


async def list_models(cfg: Any) -> tuple[str, ...]:
    """列出服务暴露的模型 id（配置界面「测试连接」用，避免手填模型名出错）。

    ⚠️ R-0320：签名原收 `VisionConfig`，但 rerank 探活（settings.test_rerank）也复用本函数
    —— 它只用 `api_base` / `api_key` / `timeout` 三个字段，两个配置都有。收 Any 表达这一点。

    ⚠️ **只列清单、不触发推理** —— VLM 首次推理会加载整个模型（本机约 5.8 GiB 显存），
    配置界面上点一下按钮就占住显存甚至 OOM 是不可接受的副作用。故「能列出模型」
    **不等于**「能加载并出描述」，该限制由前端如实提示（见 `schemas.VisionTestOut`）。
    """
    url = models_url(cfg.api_base)   # 公共件：`/models` 绝对地址（避免两处拼法漂移）
    async with httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=True) as client:
        resp = await client.get(url, headers=build_headers(cfg.api_key))
        resp.raise_for_status()
        return tuple(m.get("id", "") for m in (resp.json().get("data") or []) if m.get("id"))


# ---- VLM 调用 ---------------------------------------------------------------
def _call_vlm(cfg: VisionConfig, image_bytes: bytes) -> str:
    """同步调一次 `/v1/chat/completions`（带图），返回描述文本；失败抛 `VisionError`。

    ⚠️ 同步（`httpx.Client`）而非 async：见模块 docstring 的「为什么是同步」。
    """
    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": cfg.model,
        "max_tokens": cfg.max_tokens,
        "temperature": 0.2,   # 低温度：描述任务要客观稳定，不要发挥
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
    }
    last_err: Exception | None = None
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            with httpx.Client(timeout=cfg.timeout, follow_redirects=True) as client:
                resp = client.post(cfg.chat_url, json=payload, headers=build_headers(cfg.api_key))
            if resp.status_code >= 400:
                # HTTP 层错误多为配置问题（模型 id 错 / 未加载 / context 不足）⇒ 重试无益
                body = (resp.text or "")[:300]
                raise VisionError(f"VLM 服务返回 {resp.status_code}：{body}")
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise VisionError("VLM 响应缺少 choices")
            content = ((choices[0].get("message") or {}).get("content") or "").strip()
            if not content:
                raise VisionError("VLM 返回空描述")
            return content
        except VisionError:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as e:
            last_err = e
            if attempt < _RETRY_ATTEMPTS - 1:
                wait = _RETRY_BASE_SECONDS * (2**attempt)
                logger.warning(
                    "VLM 调用失败（第 %d/%d 次），%.1fs 后重试：%s",
                    attempt + 1, _RETRY_ATTEMPTS, wait, e,
                )
    raise VisionError(f"VLM 调用失败（已重试 {_RETRY_ATTEMPTS} 次）：{last_err}")


def describe_image(
    data: bytes,
    cfg: VisionConfig,
    *,
    ocr_text: Optional[str] = None,
    notes: Optional[list] | None = None,
) -> Optional[str]:
    """图片 → 画面描述；任何失败/超限/无可入库内容一律返回 None，**绝不抛异常**。

    `ocr_text` 传**同图 OCR 结果**时启用红线兜底（重叠过滤 + 过滤后不足即丢弃）；
    不传（如 OCR 失败）则跳过过滤 —— 此时无从判断是否转录，宁可不删。

    ⚠️ 返回值**已去除落库前缀**；调用方需要时自行拼 `CONTENT_PREFIX`
    （便于单测直接比对文案，也避免前缀混进过滤判定）。
    """
    try:
        if not data:
            return None
        if len(data) > image.OCR_MAX_INPUT_BYTES:
            logger.info(
                "图片超图生文护栏（%d > %d 字节），跳过描述",
                len(data), image.OCR_MAX_INPUT_BYTES,
            )
            # ⭐ 降级上报：该图**本该有**画面描述（`should_describe` 已判 True），
            #    因护栏被跳过 ⇒ 必须让用户知道「不是判定为无描述，而是被拦了」。
            notes_mod.add(notes, "vision", "图片超图生文护栏（超过入参上限），未生成描述")
            return None
        if not cfg.enabled:
            return None
        # 复用 `image.py` 的预处理（内存副本，不落盘）—— 同一份副本 OCR 与 VLM 共用
        payload = image.prepare_for_engine(data)
        if not payload:
            notes_mod.add(notes, "vision", "图片预处理失败，未生成描述")
            return None

        desc = image.run_with_timeout(lambda: _call_vlm(cfg, payload), int(cfg.timeout))
        if not desc:
            # 超时或返回空（`run_with_timeout` 超时返回 None）
            logger.warning("图生文未取得描述（超时或空响应），跳过")
            notes_mod.add(
                notes, "vision",
                f"未取得描述（超时或空响应，timeout={int(cfg.timeout)}s）",
            )
            return None

        filtered = strip_ocr_overlap(desc, ocr_text, min_chars=cfg.overlap_min_chars)
        if len(_normalize(filtered)) < KEEP_MIN_CHARS:
            # ⭐ 过滤后所剩无几 ⇒ 该图内容本来就是文字 ⇒ **交给 OCR**，不产生描述 chunk。
            #    这一条同时挡住两类：招牌/文档（文字即主体）与「VLM 基本只转录了文字」的情况。
            #    ⚠️ **这是正常设计，刻意不上报** —— 否则每张"文字为主"的图都会刷一条噪声。
            logger.info(
                "图生文过滤后无足够画面内容（原 %d 字 → 剩 %d 字），判定该图以文字为主，丢弃描述",
                len(desc), len(_normalize(filtered)),
            )
            return None
        return filtered
    except VisionError as e:
        # 「服务坏了」：与服务没开（enabled=False / 连不上）区分开记日志，便于排障
        logger.warning("图生文调用失败：%s", e)
        notes_mod.add(notes, "vision", f"调用失败（回落为仅 OCR 文本）：{e}")
        return None
    except Exception as e:  # noqa: BLE001  描述失败绝不阻断上传与其余 chunk 落库
        logger.warning("图生文异常失败：%s", e)
        notes_mod.add(notes, "vision", f"异常失败（回落为仅 OCR 文本）：{type(e).__name__}")
        return None


@dataclass(frozen=True)
class ProbeResult:
    """自检结果（配置界面「测试连接」用）。"""

    ok: bool
    latency_ms: Optional[int] = None
    error: Optional[str] = None
    models: tuple[str, ...] = ()


def probe(cfg: VisionConfig, *, sample: Optional[bytes] = None) -> ProbeResult:
    """探活：列出服务可用模型；给了 `sample` 就**真跑一次带图描述**（最可信的判据）。

    ⚠️ **为什么不只探 `/models`**：VLM 的典型故障是「能列模型、能加载、**一传图就崩**」
    （mmproj 缺失 / BF16 不被 CUDA 支持）—— 只看 `/models` 会给出假绿。
    故配置界面的「测试连接」应尽量带一张样图，走 `describe_image` 全链路。
    """
    import time  # noqa: PLC0415  局部导入：仅探活用

    t0 = time.monotonic()
    models: tuple[str, ...] = ()
    try:
        with httpx.Client(timeout=cfg.timeout, follow_redirects=True) as client:
            resp = client.get(models_url(cfg.api_base), headers=build_headers(cfg.api_key))
        if resp.status_code < 400:
            models = tuple(m.get("id", "") for m in (resp.json().get("data") or []) if m.get("id"))
    except Exception as e:  # noqa: BLE001  /models 失败不算致命，下面还会真跑一次
        logger.info("列出 VLM 可用模型失败（不影响后续真跑）：%s", e)

    if sample:
        desc = describe_image(sample, cfg)
        ms = int((time.monotonic() - t0) * 1000)
        if desc is None:
            return ProbeResult(
                ok=False,
                latency_ms=ms,
                models=models,
                error="带图测试未取得描述（详见服务端日志：可能未加载模型 / context 过小 / 无画面内容）",
            )
        return ProbeResult(ok=True, latency_ms=ms, models=models)

    return ProbeResult(ok=True, latency_ms=int((time.monotonic() - t0) * 1000), models=models)


def public_fields() -> tuple[str, ...]:
    """对外暴露的配置键（供路由与前端共用，避免两处各列一份）。

    🔴 审计 P2（2026-10-03）：原实现含 ``K_OCR_FALLBACK``，而该常量**在本模块内
    从未定义**（`CHANGELOG` 记载 2026-09-25 删除该 Param 时漏删了这处引用）
    ⇒ 一旦有人按「路由与前端共用，避免两处各列一份」的注释去调用它，**立刻抛 NameError**。
    当前无调用方，属潜伏问题。

    ⇒ 修法：**从注册表派生**（``params.keys_of``），不再手列。
      这才是根治：手写清单迟早又与注册表漂移，**而漂移正是本缺陷的根因**
      （原列表 8 项 vs 注册表 9 项：既含已删的 `K_OCR_FALLBACK`，
      又漏了 `vision.min_ocr_chars` / `vision.overlap_min_chars`）。
      `keys_of` 的 docstring 也写明它就是给「比对字段集」用的。
    """
    return params_mod.keys_of("vision")
