"""VLM 文档转写通道（F7，2026-09-19）。

**解决什么**：OCR（RapidOCR / CPU）在**低质扫描页**上会**读错字、漏整行** ——
实测（2026-09-18）真实扫描页上把「光荣使命」读成「兆荣速命」且漏掉一整行，而同页 VLM **全对**；
合成合同页上 VLM **关键串 6/6** 且**自发输出 Markdown 表格**。

**为什么零新依赖**：本机已有这条通道 —— `ingest/vision.py` 已接 LM Studio（`:18080`）+ 配置面板，
`image.prepare_for_engine`（内存副本、不落盘）与 `image.run_with_timeout`（软超时）可直接复用。
本模块只新增「**逐字转写**」这一**用途**：`vision.py` 做的是「画面描述」，
两者的 prompt / 触发判据 / 护栏 / 输出前缀**全都不同** ⇒ 独立成模块，避免两套语义纠缠。

**成本与默认值**：实测短页 4.8s ／ 1500 字页 ≈23s（比 OCR 慢 5–8 倍，与 MinerU basic 同量级）
⇒ **默认开启**（2026-09-22 用户拍板；此前关闭），且**只对「难页」触发**（``garbled_only``），绝不逐页跑。

**六道护栏（缺一条都可能往正文档里灌垃圾）**：
1. **`max_tokens` 硬限** —— 实测 VLM 在多语言页上会**幻觉出藏文并无限重复到 4096 tokens**
   （40.9s 全是垃圾），**prompt 里明写「逐字转录」也拦不住** ⇒ 只能靠生成上限封顶；
2. **重复检测** —— 输出里「重复出现的窗口」占比超阈值即判废：这是上述失控模式的**直接探针**；
3. **数字交叉校验** —— 与同页 OCR 的数字串比对，覆盖率过低即判废。
   ⚠️ **为什么数字单独校验**：金额 / 型号 / 规格是**幻觉代价最高**的内容，且它是唯一能**机械判对错**的
   （文字错字无法自动判对错，数字可以）。⚠️ 这不等于「OCR 更可信」—— 实测 OCR 也会读错字，
   故只对**数字**做判废，且阈值可配、方向保守（宁可回落 OCR）。
4. **长度合理性** —— 转写长度 / OCR 长度落在 ``[0.3, 5]`` 之外即判废（防"只吐几个字"或"暴涨"）；
5. **失败一律回落** —— 任何异常 / 任一护栏触发 ⇒ 返回**未转写**，调用方保留 OCR 原文，
   **绝不阻断**抽取（与 OCR 失败、图生文失败的取舍完全一致）；
6. **只对难页触发** —— ``mode=garbled_only``（默认）时仅在 OCR 明显可疑时调用；
   ``always`` 仅供人工排查。

⚠️ **本模块不做的事**（有意留白）：
- **不改写、不总结、不翻译**：转写 = 逐字抄，润色会破坏"可对账"；
- **不合并多页**（跨页表格合并属 F4，且当前**无验证条件**，见 `docs/requirements/` 的 `R-0071`（dropped））；
- **不替代 `vision.py`**：画面描述与文档转写是**并列**用途，可各自开关。

⚠️ **与 OCR 的关系（调用方必须遵守的语义）**：转写成功时**用转写结果替换该页的 OCR 文本**
（并加 ``CONTENT_PREFIX`` 标明来源）；未触发 / 失败 / 判废时**逐字保留 OCR 原文**
⇒ 「关闭本功能」与「接入前」行为**逐字相同**。
"""
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass, field
from typing import Optional, Sequence

import httpx2 as httpx
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from . import image, params
from .ai_service import as_bool, as_float, as_int, build_headers, models_url, pick, read_kv

logger = logging.getLogger("app.ingest.transcribe")

# --------------------------------------------------------------------------- 配置
# ---- DB 配置键（点分命名空间，与 `embedding.*` / `vision.*` / `rerank.*` 同族）----
K_ENABLED = "transcribe.enabled"
K_API_BASE = "transcribe.api_base"
K_MODEL = "transcribe.model"
K_API_KEY = "transcribe.api_key"
K_TIMEOUT = "transcribe.timeout_seconds"
K_MAX_TOKENS = "transcribe.max_tokens"
K_MODE = "transcribe.mode"
K_DIGIT_COVERAGE = "transcribe.digit_coverage"
K_TRIGGER_LOW_SCORE_RATIO = "transcribe.trigger_low_score_ratio"
#: ⭐ **A 类升级（D28 / P1，2026-09-22）**：以下两键原先**硬编码**，现可从界面配（有钳制）。
K_LOW_SCORE_THRESHOLD = "transcribe.low_score_threshold"
K_VLM_MAX_SIDE = "transcribe.vlm_max_side"

# ---- 内置默认（最低优先级）--------------------------------------------------
# ⚠️ **真源已迁到 `app/ingest/params.py`**（D28/P1）：这里改为**从注册表派生**的别名 ——
#    保留常量名 ⇒ 既有调用点与用例零改动；且不会出现"两处默认值各说各话"。
DEFAULT_API_BASE = params.default_of(K_API_BASE)
DEFAULT_MODEL = params.default_of(K_MODEL)
# ⚠️ 与图生文同样取 120s：客户端先掐断会让 LM Studio 中止引擎（下次还得重新加载）。
DEFAULT_TIMEOUT = params.default_of(K_TIMEOUT)
# ⚠️ **必须远大于图生文的 256**：整页转写的输出量是描述的数倍；
#    但仍要**硬顶**（护栏 1）—— 实测失控时它会一路吐到上限。
DEFAULT_MAX_TOKENS = params.default_of(K_MAX_TOKENS)
#: 数字覆盖率下限：转写里出现的数字，至少这么多比例要在同页 OCR 文本里出现过。
#: ⚠️ 保守方向：**宁可回落 OCR**（阈值调高 = 更严）。只对**数字**生效，不影响文字判定。
#: ⚠️ **0.60 → 0.55（2026-09-20 `D4` 重测后收紧）**：实测（150 张真实手机拍摄票据 + 人工 GT，
#:    脚本 `scripts/eval_guard_misfire.py --combine`）阈值扫描显示——配合并集落地后，
#:    0.55 相对 0.60 全语料 LCS **+0.0024**／BC **+0.0019**，即**同向微升**；
#:    而 0.70 起 LCS 明显掉（放行了"内容更少"的转写）。⇒ 0.55 至少在 0.55–0.60 之间更优。
#:    ⚠️ 这是"**以 LCS 换 BC 的取舍已被数据否决**"的一次：两者同向，故无取舍成本。
DEFAULT_DIGIT_COVERAGE = params.default_of(K_DIGIT_COVERAGE)

#: 触发模式。``garbled_only``（默认）= 仅当 OCR 明显可疑；``always``（人工排查用，**极慢**）。
#: ⚠️ 取值真源在 `params.py`（注册表的 `options` 就是照它写的）—— 勿在此另立一套字面量。
MODE_GARBLED_ONLY = params.MODE_GARBLED_ONLY
MODE_ALWAYS = params.MODE_ALWAYS
#: 合法模式（**唯一真源**：界面下拉、写入校验、解析兜底都读这里）
TRANSCRIBE_MODES = (MODE_GARBLED_ONLY, MODE_ALWAYS)
DEFAULT_MODE = MODE_GARBLED_ONLY

#: 护栏阈值（常量集中在此，便于单测直接引用）
MIN_LEN_RATIO = 0.3
MAX_LEN_RATIO = 5.0
#: 重复窗口：长度 24 的窗口出现 ≥3 次即视为"重复内容"，其覆盖的字符占比超阈值 ⇒ 判废。
REPEAT_WINDOW = 24
REPEAT_MIN_HITS = 3
REPEAT_RATIO_MAX = 0.3
#: 「难页」判据：替换符占比 / 私用区占比超过它 ⇒ 认为 OCR 不可信（与 `extract._looks_garbled` 同源思路）
GARBLED_FFFD_RATIO = 0.02
GARBLED_PUA_RATIO = 0.02
#: OCR 短于此长度视为"几乎没读出东西" ⇒ 也算难页
GARBLED_MIN_CHARS = 12
#: 转写结果的**绝对字数下限**（去空白）。⚠️ 只在 **OCR 侧也几乎无内容**时生效 ——
#: 那种情况下「转写/OCR 长度比」完全失效（OCR 为 0 时该分支被整段跳过），必须用绝对量兜底。
#: 实测（2026-09-19 真机验收）：OCR 抽出 0 字时 VLM 只输出一个占位符，
#: 若不拦会以 `[VLM 转写]□` 入库 —— 比"该页标 skipped"更差。
MIN_CHARS_ABS = 4
#: 「难页」判据 ④（2026-09-19 **扩判据**）：**低置信度行占比**阈值。
#: 依据 = 18 页 × 4 档逐级降质的标定（脚本见 `scripts/eval_transcribe_trigger.py`）：
#: 清晰页该比值均值 **0.017**、明显降质页 **0.487**（相差 29 倍）；
#: ⚠️ 而原来的「替换符 / 私用区」两条在**三档降质里全是 0.000** —— 降质不会产生乱码，
#: 只会读错字 ⇒ 那两条抓不到 F7 要解决的问题，只有本条能与「读错」挂钩。
#: 取 `0.10`：清晰页**误报 0%**、明显降质页命中 33%
#: （未命中的是"降质后 OCR 仍读对"的页 ⇒ **本就不该触发**，属正确行为）。
#:
#: ⚠️ **2026-09-20 `D4` 重测后改版：0.10 → 0.25，且升为 DB 可配置项**
#:    （DB 键 `transcribe.trigger_low_score_ratio`，见 `K_TRIGGER_LOW_SCORE_RATIO`）。
#:    依据（150 张**真实手机拍摄**票据，`scripts/eval_guard_misfire.py --trigger` / `--combine`）：
#:    - 触发原因 **100% 都是本条**（①②③ 零命中）⇒ 它是**唯一决定"跑不跑 VLM"的参数**，
#:      而 VLM 单页成本 5–25s ⇒ **它就是成本旋钮**，故升为可配置（与 `digit_coverage` 同族）。
#:    - 收紧到 0.25：触发 28/150 → **8/150（VLM 调用省 71%）**；与阈值 0.55 + 并集叠加后
#:      全语料 ΔLCS **−0.0000（t=−0.00，不显著）**、ΔBC **+0.0121（t=+3.04，显著）**
#:      ⇒ 相对现状是**纯赚**（指标持平/提升 + 成本大降）。
#:    ⚠️ **代价（用户 09-20 明确接受）**：收益与 ④ 的值**不单调** —— `0.10–0.15` 档（8 条中 6 条
#:      VLM 更好，ΔLCS +0.083）会**一并被砍掉**。若哪天更看重指标而非算力，把它调回 `0.10`
#:      即可（无需发版 —— 这正是本条可配置的意义）。
LOW_SCORE_LINE_RATIO = params.default_of(K_TRIGGER_LOW_SCORE_RATIO)
#: 单行置信度低于此值即计为「低置信度行」（RapidOCR 的 `score` = 识别相似度，0–1）
#: ⭐ **A 类可配（D28/P1）**：它**跟着 OCR 引擎的评分分布走** ⇒ 换引擎/换版面就要重标。
LOW_SCORE_THRESHOLD = params.default_of(K_LOW_SCORE_THRESHOLD)

#: 落库前缀：标明该段文字**不是** OCR 读出来的（与 `vision.CONTENT_PREFIX` 并列、互不覆盖）
CONTENT_PREFIX = "[VLM 转写]"

#: VLM 侧的图片最长边上限（2026-09-19 新增）。
#: ⚠️ 与 OCR 的 `image.OCR_MAX_SIDE`(2000) **刻意不同**：转写只需"看清字"，不需要 OCR 那样的
#: 像素裕度。实测（`scripts/eval_vlm_image_resolution.py`，12 样本 × 4 档，**以生产 2000 档为基准**）：
#: 降到 1600 单张耗时 **−13%**、LCS/BC/金额召回均在噪声内；1280 亦可用；
#: **1024 会伤金额（−0.047）⇒ 勿再调低**。
#: ⚠️ 必须走 `image.prepare_for_engine`（**共用同一实现**），不得自写缩图 —— 见该函数说明。
VLM_MAX_SIDE = params.default_of(K_VLM_MAX_SIDE)
#: ⚠️ **解析处的强制下限**：1024 实测伤金额（−0.047）⇒ 即使 DB 被绕过界面改成 512，
#:    也必须钳回 `min`（这就是"钳制写在解析处、不依赖界面"的落点）。
VLM_MAX_SIDE_MIN = int(params.param(K_VLM_MAX_SIDE).min or 0)

#: ⚠️ **第 3 条于 2026-09-19 改版**（原为「看不清的字用 □ 占位，**不要猜测**」）。
#: 原措辞在真实件上引发**确定性崩塌**：VLM 遇到空/涂白/印章遮盖的字段后，按该指令**连续输出 `□`**，
#: 陷入重复生成直至 `max_tokens` 上限 ⇒ **把后面本来能读清的内容全部丢光**
#: （实测输出 = 前 30–60 字正常 + 约 2000 个 `□`，原始长度恒为 2055–2064）。
#: 实测（FinixDocBench track2 手机拍摄票据 150 张，含人工级逐字 GT）：**27/150 = 18.0%** 崩塌；
#: 它把 VLM 的整体收益由 **+0.023 拖成 −0.068**（LCS）。
#: A/B 对照（15 崩塌 + 5 正常，40 次调用，`scripts/eval_prompt_collapse_ab.py`）：
#: 改后**修复 15/15**、崩塌组 **ΔLCS +0.448**、**Δ金额召回 +0.629**（0.255 → 0.884），
#: 且**正常样本金额召回零损失**（LCS −0.016 属噪声）。
#: ⚠️ **代价**：不再标出"此处看不清"（原 `□` 的信息量）—— 权衡为「丢 90% 内容」vs「丢一个标记」。
#: ⚠️ **勿凭直觉改 prompt**：本机曾「用 prompt 约束输出粒度」实测**证伪**（行数 112 → 957）
#: ⇒ 任何 prompt 改动都必须实测。
PROMPT = (
    "你是文档 OCR 转写器。请**逐字转录**这张图片里的全部文字。\n"
    "要求：\n"
    "1. **逐字照抄**：不要改写、不要翻译、不要总结、不要补充解释；\n"
    "2. 保留原有段落与换行；表格用 Markdown 表格输出；\n"
    "3. **无法辨认的内容直接跳过，继续转录后面的内容**（不要猜测，也不要用任何符号占位）；\n"
    "4. 只输出转录结果本身，不要任何前言、后语或说明。"
)

_RETRY_ATTEMPTS = 2
_RETRY_BASE_SECONDS = 1.0

_PUA_RE = re.compile(r"[\ue000-\uf8ff]")
#: 数字串（含小数、千分位、百分号、常见单位后缀里的数字部分）
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")
#: 归一化：去掉所有空白（比较时用）
_WS_RE = re.compile(r"\s+")
#: 「无信息」字符：空白 / 替换符 / 空心实心方块等占位符。
#: ⚠️ **2026-09-19 起 `PROMPT` 已不再要求「用 `□` 占位」**（该指令会引发崩塌，见 `PROMPT` 上方说明）
#: —— 但**本正则必须保留**，理由有二：① **防御性**：VLM 未必遵从新指令，仍可能吐占位符；
#: ② 「整页只有占位符」等价于「一个字都没读出来」，而不是「读出了这些字符」。
_NO_INFO_RE = re.compile(
    r"[\s\ufffd\u25a1\u25a0\u25cb\u25cf\u25aa\u25ab\u25ad\u25ae\u2610\u2612\u2b1c\u2b1b]"
)


class TranscribeError(RuntimeError):
    """VLM 调用失败（网络 / HTTP / 响应格式异常）。"""


@dataclass(frozen=True)
class TranscribeConfig:
    """解析后的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。"""

    enabled: bool
    api_base: str
    model: str
    api_key: str
    timeout: float
    max_tokens: int
    mode: str
    digit_coverage: float
    #: 「难页」判据 ④ 的阈值（低置信度行占比 > 它 ⇒ 触发转写）。
    #: ⚠️ **无默认值是刻意的** —— 与 `digit_coverage` 同款：强制 `resolve_config` 显式提供，
    #:    避免"某处漏传 ⇒ 静默用某个内置值"（项目惯例，见 `TranscribeConfig` 全部字段）。
    trigger_low_score_ratio: float
    #: ⭐ **A 类可配（D28/P1）**：「什么算低置信度行」的阈值（0.5–0.99，解析处钳制）。
    #: ⚠️ 它决定判据 ④ 的输入，而 ④ 是**唯一决定跑不跑 VLM** 的判据 ⇒ 等效于成本旋钮的二阶参数。
    low_score_threshold: float
    #: ⭐ **A 类可配（D28/P1）**：送 VLM 的图片最长边（**解析处强制 ≥1280** —— 见 `VLM_MAX_SIDE_MIN`）。
    vlm_max_side: int
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def chat_url(self) -> str:
        return self.api_base.rstrip("/") + "/chat/completions"

    @property
    def db_overridden(self) -> tuple[str, ...]:
        return tuple(k for k, v in self.sources.items() if v == "db")


@dataclass(frozen=True)
class TranscribeOutcome:
    """转写结果。``text is None`` = **未转写**（调用方**必须**保留 OCR 原文），原因见 ``reason``。"""

    text: Optional[str]
    mode: str = "none"          # "vlm" | "none"
    reason: Optional[str] = None
    #: 数字覆盖率（仅当做过该校验时有值）—— 供日志/排查
    digit_coverage: Optional[float] = None
    #: **是否真的触发过转写**（2026-09-19 新增，供**可观测性**用）。
    #: ⚠️ 必须与 `applied` 配合才能区分三种情形，**不可只看 `reason`**：
    #: - `triggered=False` ⇒ **正常跳过**（未启用 / OCR 未见可疑信号）⇒ **不是降级**，不该报警；
    #: - `triggered=True and applied=False` ⇒ ⭐ **降级**（调用失败 / 超时 / 判废）⇒ 该页已回落 OCR，
    #:   必须让用户看得见（落 `attachments.clean_note`，见 `pipeline.Prepared.transcribe_note`）；
    #: - `triggered=True and applied=True` ⇒ 正常转写。
    #: 为什么不用 `reason` 字符串前缀判断：那对**新增的跳过原因**会静默失效（脆弱判据）。
    triggered: bool = False

    @property
    def applied(self) -> bool:
        return self.text is not None


def normalize_mode(raw: str, *, default: str = DEFAULT_MODE) -> str:
    """模式名归一；非法值**告警并回落**默认，绝不抛（DB 可被直接改）。"""
    v = (raw or "").strip().lower()
    return v if v in TRANSCRIBE_MODES else default


async def resolve_config(db: Optional[AsyncSession] = None) -> TranscribeConfig:
    """解析 effective 配置：**DB > 环境变量 > 内置默认**（实现真源 `ai_service`）。

    ⚠️ ``enabled`` 缺省为 **False** —— 它会**替换**正文档的抽取结果，未显式开启前不得发生。
    """
    rows = await read_kv(
        db,
        # 🔴 审计 P1-2（2026-10-03 修复）：键清单此前**漏了** `K_LOW_SCORE_THRESHOLD` 与
        #    `K_VLM_MAX_SIDE`，而下面两行 `pick(rows, …)` 照常读它们 ⇒ `rows` 里永远没有
        #    这两项 ⇒ 无论 DB / 界面怎么改，一律回落内置默认。
        #    为什么一直没人发现（完整假绿链，逐环都已核实）：
        #      · `params` 里两项 `include_in_ui=True` ⇒ `GET /settings/schema` 吐字段；
        #      · `routers/settings.py` 的字段↔键映射齐备 ⇒ PUT **真写库**；
        #      · schema 有字段、`_transcribe_to_out` 会回显 ⇒ **界面显示「已保存」并回显新值**；
        #      · 唯独 `resolve_config` 读不回来。既有用例只测 `params.clamp` 这个纯函数，
        #        **无任何用例断言「DB 有值 ⇒ resolve_config 取到」**。
        # ⚠️ 加键时务必同步下面两行 `pick`（已用 AST 核对：7 个配置模块中**仅此一处**曾遗漏）。
        [K_ENABLED, K_API_BASE, K_MODEL, K_API_KEY, K_TIMEOUT, K_MAX_TOKENS, K_MODE,
         K_DIGIT_COVERAGE, K_TRIGGER_LOW_SCORE_RATIO,
         K_LOW_SCORE_THRESHOLD, K_VLM_MAX_SIDE],
    )
    # ⚠️⚠️ **真源 = 这里的第 4 个实参（内置默认值）**，**不是**下面 `as_bool(..., True)` 的第 2 个！
    #    `as_bool` 的 `default` 只在值为**空串**时生效；这里给了非空默认（"0"/"1"）⇒ 它永远用不上。
    #    2026-09-22 改默认值时**栽过**：只改 `as_bool` 的 False→True ⇒ **行为没变而测试全绿**
    #    （"测试不受影响" ≠ "改动生效"）⇒ 判据只能是 `resolve_config(None).enabled` 的实际返回值。
    en_raw, s_en = pick(rows, K_ENABLED, settings.transcribe_enabled, "1")
    base_raw, s_base = pick(rows, K_API_BASE, settings.transcribe_api_base, DEFAULT_API_BASE)
    model_raw, s_model = pick(rows, K_MODEL, settings.transcribe_model, DEFAULT_MODEL)
    key_raw, s_key = pick(rows, K_API_KEY, settings.transcribe_api_key, "")
    to_raw, s_to = pick(rows, K_TIMEOUT, settings.transcribe_timeout_seconds, "")
    mt_raw, s_mt = pick(rows, K_MAX_TOKENS, settings.transcribe_max_tokens, "")
    mode_raw, s_mode = pick(rows, K_MODE, settings.transcribe_mode, DEFAULT_MODE)
    dc_raw, s_dc = pick(rows, K_DIGIT_COVERAGE, settings.transcribe_digit_coverage, "")
    tl_raw, s_tl = pick(
        rows, K_TRIGGER_LOW_SCORE_RATIO, settings.transcribe_trigger_low_score_ratio, ""
    )
    # ⭐ A 类两键（D28/P1）：现也可从界面配（各有钳制，见注册表）
    lst_raw, s_lst = pick(rows, K_LOW_SCORE_THRESHOLD, "", params.default_of(K_LOW_SCORE_THRESHOLD))
    vms_raw, s_vms = pick(rows, K_VLM_MAX_SIDE, "", params.default_of(K_VLM_MAX_SIDE))

    return TranscribeConfig(
        # ⚠️ 缺省改为 **True**（2026-09-22 用户拍板）：清洗链路该做的事不再"默认关"。
        #    ⚠️ 它会把**难页整页图片**送到所配 VLM 服务 ⇒ 服务不在本机时内容即离开本机
        #    （设置页「数据是否离开本机」提示条如实展示，判据 `ai_service.is_loopback`）。
        #    ⚠️ 服务不可用/超时/判废一律**回落 OCR 原文**并写 `clean_note`，绝不静默。
        enabled=as_bool(str(en_raw), True),
        api_base=str(base_raw).strip() or DEFAULT_API_BASE,
        model=str(model_raw).strip() or DEFAULT_MODEL,
        api_key=str(key_raw).strip(),
        timeout=params.clamp(K_TIMEOUT, as_float(str(to_raw), DEFAULT_TIMEOUT)),
        # 下限 128：转写输出天然比描述长，给太小的值只会白烧一次调用（钳制真源 → 注册表）
        max_tokens=params.clamp(K_MAX_TOKENS, max(128, as_int(str(mt_raw), DEFAULT_MAX_TOKENS))),
        mode=normalize_mode(str(mode_raw)),
        digit_coverage=params.clamp(K_DIGIT_COVERAGE, as_float(str(dc_raw), DEFAULT_DIGIT_COVERAGE)),
        # 上界 1.0：占比不可能超过 1；下界 0.0 = 恒不因该条触发（等于关掉判据 ④）
        trigger_low_score_ratio=params.clamp(
            K_TRIGGER_LOW_SCORE_RATIO,
            max(0.0, as_float(str(tl_raw), LOW_SCORE_LINE_RATIO)),
        ),
        low_score_threshold=params.clamp(
            K_LOW_SCORE_THRESHOLD, as_float(str(lst_raw), params.default_of(K_LOW_SCORE_THRESHOLD))
        ),
        # ⚠️ 强制 ≥1280：1024 实测伤金额（−0.047）⇒ 即使 DB 被直接改成 512 也不生效
        vlm_max_side=int(params.clamp(
            K_VLM_MAX_SIDE, max(VLM_MAX_SIDE_MIN, as_int(str(vms_raw), VLM_MAX_SIDE))
        )),
        sources={
            "enabled": s_en, "api_base": s_base, "model": s_model, "api_key": s_key,
            "timeout_seconds": s_to, "max_tokens": s_mt, "mode": s_mode,
            "digit_coverage": s_dc, "trigger_low_score_ratio": s_tl,
            "low_score_threshold": s_lst, "vlm_max_side": s_vms,
        },
    )


# ------------------------------------------------------------------- 纯函数（可单测）
def low_score_ratio(
    scores: Optional[Sequence[float]], *, threshold: float = LOW_SCORE_THRESHOLD
) -> float:
    """**低置信度行占比**：`scores` 里小于 ``threshold`` 的行所占比例。

    ⚠️ 没有可信的 `scores`（``None`` / 空 / 非数值）时返回 **0.0**（= 不触发该判据），
    而不是 `None` / `NaN` —— 让判据形式保持「比值 > 阈值」一种，调用方不必到处判空。

    ``threshold``（**D28/P1 起可配**）：生产路径由 `transcribe_page` 传
    ``cfg.low_score_threshold``；省略时回落内置常量 ⇒ 既有调用点零改动。
    """
    if not scores:
        return 0.0
    try:
        xs = [float(s) for s in scores]
    except (TypeError, ValueError):   # 引擎给了非数值（理论上不会）⇒ 视为未提供
        return 0.0
    if not xs:
        return 0.0
    return sum(1 for s in xs if s < threshold) / len(xs)


def should_transcribe(
    ocr_text: Optional[str],
    mode: str = DEFAULT_MODE,
    *,
    scores: Optional[Sequence[float]] = None,
    trigger_ratio: float = LOW_SCORE_LINE_RATIO,
    score_threshold: float = LOW_SCORE_THRESHOLD,
) -> bool:
    """该页**是否值得**跑一次 VLM 转写（成本 5–25s/页 ⇒ 判据必须保守）。

    - ``always``：恒 True（仅供人工排查，正常配置不要用）；
    - ``garbled_only``（默认）：OCR 呈现**可疑信号**时才转 ——
      ① 几乎没读出东西（去空白后短于 ``GARBLED_MIN_CHARS``）；
      ② 替换符占比超 ``GARBLED_FFFD_RATIO``（典型的"整片认不出"）；
      ③ 私用区字符占比超 ``GARBLED_PUA_RATIO``（字体编码错乱）；
      ④ **低置信度行占比**超 ``trigger_ratio``（2026-09-19 新增；**2026-09-20 起可配置**）。

    ``scores`` = 逐行置信度（来自 `image.OcrResult.scores`）。**可选** ——
    为 ``None`` 时跳过 ④，行为与接入前**逐字相同**（既有调用方零改动）。

    ``trigger_ratio`` = ④ 的阈值，默认回落内置 ``LOW_SCORE_LINE_RATIO`` ——
    生产路径由 `transcribe_page` 传 ``cfg.trigger_low_score_ratio``（DB 可配）。
    ⚠️ 只有 ④ 可配、①②③ 仍为常量：实测（150 张真实票据）触发原因 **100% 都是 ④**，
    ①②③ 零命中 ⇒ 它们抓的是"整片乱码"（结构损坏），不存在按现场标定的需求。

    ⚠️ **为什么必须加 ④**（实测标定，18 页 × 4 档降质）：①②③ 在降质场景下
    **恒不触发**（替换符率 / 私用区率在三档里全是 `0.000`）—— 它们只能抓
    「整片认不出（乱码）」，而 F7 要解决的是**「读错字」**（不产生乱码信号）。
    ⇒ 扩判据前 `garbled_only` 在 23 张真实样本上 **0 触发**，等于形同虚设。
    """
    if mode == MODE_ALWAYS:
        return True
    t = ocr_text or ""
    core = _WS_RE.sub("", t)
    if len(core) < GARBLED_MIN_CHARS:
        return True
    n = max(len(core), 1)
    if core.count("\ufffd") / n > GARBLED_FFFD_RATIO:
        return True
    if len(_PUA_RE.findall(core)) / n > GARBLED_PUA_RATIO:
        return True
    if low_score_ratio(scores, threshold=score_threshold) > trigger_ratio:
        return True
    return False


def extract_digits(text: str) -> list[str]:
    """抽出文本里的数字串（去重后按出现顺序返回）。

    ⚠️ 千分位/小数点**原样保留**（`1,234` 与 `1234` 视为**不同**串）——
    归一化会把「VLM 编造的数字」洗成与 OCR 相同，那就失去了校验意义。
    """
    seen: set[str] = set()
    out: list[str] = []
    for m in _NUM_RE.findall(text or ""):
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


def digit_coverage(text: str, ocr_text: str) -> Optional[float]:
    """**转写里的数字**有多大比例也在 OCR 文本里出现过（无数字可比时返回 ``None``）。

    ⚠️ 方向是**单向**的（分子 = 转写的数字）：我们要防的是 VLM **编造** OCR 里没有的数字。
    反过来"OCR 漏读了数字"不构成本校验的失败 —— 那恰恰是 VLM 的价值所在。
    """
    d_text = extract_digits(text)
    if not d_text:
        return None
    d_ocr = set(extract_digits(ocr_text or ""))
    hit = sum(1 for d in d_text if d in d_ocr)
    return hit / len(d_text)


def repeat_ratio(text: str, *, window: int = REPEAT_WINDOW, min_hits: int = REPEAT_MIN_HITS) -> float:
    """「重复内容」占比：被**出现 ≥``min_hits`` 次**的 ``window`` 长窗口覆盖的字符比例。

    为什么是它：实测的失控模式是**同一段文字无限重复**（藏文幻觉重复到 4096 tokens）——
    这种输出的特征就是"绝大部分字符都落进重复窗口里"，而正常文档几乎不会（专有名词/表头重复面积极小）。

    ⚠️ 复杂度是 O(n)（滑动窗口 + 计数），不回溯、不做两两比较。

    **实测边界（2026-09-19，22 个真实样本）**：OCR 出来的**文档页**（demo 18 页，含多栏报纸、
    双栏论文、扫描件）全部 **≤ 0.018**、中位 0.000 ⇒ 离阈值 0.3 有 16 倍余量；
    而**失控重复**（实测的藏文幻觉模式：同段文字无限重复）为 **1.0** ⇒ 区分度充分。
    ⚠️ 唯一偏高的是 **xlsx 表格**转出的文本（0.395–0.613，每行结构相似所致）——
    但转写**只作用于 OCR 路径**（图片 / 扫描件 PDF），xlsx 走 `_xlsx_text`，**根本不会调用本模块**
    ⇒ 实际无影响。若将来把转写扩到非 OCR 路径，**必须重新评估本阈值**。
    """
    s = _WS_RE.sub("", text or "")
    if len(s) < window:
        return 0.0
    counts: dict[str, int] = {}
    for i in range(0, len(s) - window + 1):
        w = s[i:i + window]
        counts[w] = counts.get(w, 0) + 1
    covered = bytearray(len(s))
    for i in range(0, len(s) - window + 1):
        if counts.get(s[i:i + window], 0) >= min_hits:
            for j in range(i, i + window):
                covered[j] = 1
    return sum(covered) / len(s)


def has_substance(text: str) -> bool:
    """文本去掉「无信息字符」（占位符 / 替换符 / 空白）后**是否还剩东西**。

    ⚠️ `□` 等占位符 = 模型自行判定「此处看不清」⇒ **整页全是占位符**就是「一个字都没读出来」，
    不能当作有效转写。
    ⚠️ 2026-09-19 前 `PROMPT` **要求**输出 `□` 占位（该指令已移除，见 `PROMPT` 上方说明），
    但 VLM 未必遵从新指令 ⇒ **本判据继续保留**。
    """
    return bool(_NO_INFO_RE.sub("", text or "").strip())


def check_guards(
    text: str, ocr_text: Optional[str], cfg: TranscribeConfig
) -> tuple[bool, Optional[str], Optional[float]]:
    """跑「事后」护栏（空 / 重复 / 数字 / 实质内容 / 长度），返回 ``(通过?, 原因, 数字覆盖率)``。

    ⚠️ 任一条不过都**不是**"打个标记继续用"，而是**判废回落 OCR** ——
    转写结果会**替换正文**，带着可疑内容进向量库的代价远大于"这次白跑一趟"。
    """
    core = _WS_RE.sub("", text or "")
    if not core:
        return False, "转写结果为空", None

    ratio = repeat_ratio(text)
    if ratio > REPEAT_RATIO_MAX:
        return False, f"重复内容占比过高（{ratio:.0%} > {REPEAT_RATIO_MAX:.0%}，疑似失控重复）", None

    cov = digit_coverage(text, ocr_text or "")
    if cov is not None and cov < cfg.digit_coverage:
        return False, f"数字一致性过低（{cov:.0%} < {cfg.digit_coverage:.0%}，疑似编造数字）", cov

    ocr_core = _WS_RE.sub("", ocr_text or "")

    # ---- 实质内容（2026-09-19 补：真机验收实测到的盲区）----
    # ⚠️ 为什么必须有它：长度护栏用的是**相对比**，而「OCR 侧为空」时该判据整段失效 ——
    #    实测 OCR 抽出 0 字、VLM 只吐一个 `□` 时**所有护栏都放行**（当时 `PROMPT` 明写「用 □ 占位」，
    #    模型照做；该指令已于 2026-09-19 移除 —— 它会引发 18% 的整段崩塌，但本护栏继续保留），
    #    最终以 `[VLM 转写]□` 替换入库 —— 比「该页标 skipped」更差：
    #    它把「一页没读出内容」伪装成了「一页有内容」。
    if not has_substance(core):
        return False, "转写结果只有占位符 / 不可识别字符（等于没读出来）⇒ 回落 OCR", cov
    if len(core) < MIN_CHARS_ABS and len(ocr_core) < MIN_CHARS_ABS:
        return False, (
            f"内容量过少（转写 {len(core)} 字 / OCR {len(ocr_core)} 字，均 < {MIN_CHARS_ABS}）"
            f"⇒ 不足以构成有效正文，回落 OCR"
        ), cov

    if ocr_core:
        r = len(core) / len(ocr_core)
        if r < MIN_LEN_RATIO or r > MAX_LEN_RATIO:
            return False, f"长度异常（转写/OCR = {r:.2f}，合理区间 {MIN_LEN_RATIO}–{MAX_LEN_RATIO}）", cov

    return True, None, cov


def merge_union(vlm_text: str, ocr_text: Optional[str]) -> str:
    """**并集合并**：以 VLM 转写为骨架，接上 OCR 原文里 VLM 没有的行（保序、行级去重）。

    ⚠️ **这是 2026-09-20 `D4` 落地的决定，且它**推翻了**本模块此前"替换而非追加"的论证**
       （原论证：追加会让 OCR 读错的版本继续留在库里）。新依据（150 张真实手机拍摄票据 +
       人工 GT，`scripts/eval_guard_misfire.py --combine`，**零 VLM 复算**）：
         · 仅并集（相对纯替换）：全语料 LCS **0.8136 → 0.8202**、BC **0.9283 → 0.9470**
         · 并集 + 阈值 0.55：LCS **0.8226** / BC **0.9489**（本批最终形态里指标最高的一档）
       即"**检索覆盖率**"的提升显著大于"**纯度**"的损失 ⇒ 取舍方向反转。
       ⚠️ 与 09-19 的「对齐合并 / ROVER」方案**刻意不同**：那类方案试图把两版融成一份"更正确"
       的单一文本，实测**取舍不当会丢互补内容**（见 `scripts/eval_transcribe_union.py` 表）；
       本函数**不做任何内容判断**，只做"你没有的我补上"。

    ⚠️ **已知代价（勿当 bug）**：同一行的两份读法会**同时存在**（去重判据是「**整行完全相同**」，
       差一个字就不去重）⇒ 文本冗余上升（实测冗余率 0.080 → 0.392）。这正是"覆盖率"的价钱：
       检索能命中，但读者可能同时看到 OCR 的错字与 VLM 的正确字。

    ⚠️ 去重判据**刻意从严**（只去空白，**不做标点归一、不做模糊匹配**）：
    模糊匹配会把"只差一个字"的两行判成同一行 ⇒ **真的丢内容**（那是本方案唯一的风险点）。
    也不做全局集合去重（会打乱行序、破坏版面）。

    ⚠️ 只对**触发的难页**生效（未触发页根本不跑 VLM ⇒ 天然是纯 OCR 原文）。
    """
    def k(line: str) -> str:
        # ⚠️ 必须与 `scripts/eval_transcribe_union.py::dedup_join` 的判据**逐字一致**
        #    （同一个 `_WS_RE`：`\s` 在 str 模式下已包含全角空格 U+3000），
        #    否则会出现"评测说收益为正、生产行为不同"的分叉。
        return _WS_RE.sub("", line)

    primary = vlm_text or ""
    extra = ocr_text or ""
    seen = {k(x) for x in primary.splitlines() if x.strip()}
    out = [x for x in primary.splitlines() if x.strip()]
    for x in extra.splitlines():
        if x.strip() and k(x) not in seen:
            out.append(x)
            seen.add(k(x))
    return "\n".join(out)


# ------------------------------------------------------------------------- 调用
async def list_models(cfg: TranscribeConfig) -> tuple[str, ...]:
    """列出服务暴露的模型 id（配置界面「测试连接」用，避免手填模型名出错）。

    2026-09-21（`D6`）新增 —— 此前**五组配置里只有本组漏了 `/test` 端点**
    （`embedding` / `vision` / `rerank` 都有；`layout` **刻意无**，因为它不是服务客户端、
    没有地址/密钥/连通性可测）。而本组是**远程调用**，漏掉它属遗漏而非设计。

    ⚠️ **只列清单、不触发推理** —— VLM 首次推理会加载整个模型（本机约 5.8 GiB 显存），
    配置界面上点一下按钮就占住显存甚至 OOM 是不可接受的副作用。故「能列出模型」
    **不等于**「能加载并出转写」，该限制由前端如实提示（见 `schemas.TranscribeTestOut`）。

    ⚠️ **与「图生文」那一组的 `/test` 可能测到同一台服务**（两者的 `api_base` / `model`
    默认值相同，且都复用同一台 VLM）—— 这是**刻意的**：两组配置各自独立可改，
    用户可能只改了本组的 `api_base` 或 `model` ⇒ 各测各的才有意义（核对各自的模型 id 是否写错）。
    """
    url = models_url(cfg.api_base)   # 公共件：`/models` 绝对地址（与 vision 同源，避免两处拼法漂移）
    async with httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=True) as client:
        resp = await client.get(url, headers=build_headers(cfg.api_key))
        resp.raise_for_status()
        return tuple(m.get("id", "") for m in (resp.json().get("data") or []) if m.get("id"))


def _call_vlm(cfg: TranscribeConfig, payload: bytes) -> str:
    """调 VLM 做一次转写；失败抛 ``TranscribeError``（由调用方统一兜成"未转写"）。"""
    b64 = base64.b64encode(payload).decode("ascii")
    body = {
        "model": cfg.model,
        "max_tokens": cfg.max_tokens,   # 护栏 1：硬限（失控重复时靠它止损）
        "temperature": 0.0,             # 转写要"抄"，不要发挥
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
    }
    last_err: Exception | None = None
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            with httpx.Client(timeout=cfg.timeout, follow_redirects=True) as client:
                resp = client.post(cfg.chat_url, json=body, headers=build_headers(cfg.api_key))
            if resp.status_code >= 400:
                # HTTP 层错误多为配置问题（模型 id 错 / 未加载 / context 不足）⇒ 重试无益
                raise TranscribeError(f"VLM 服务返回 {resp.status_code}：{(resp.text or '')[:300]}")
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise TranscribeError("VLM 响应缺少 choices")
            content = ((choices[0].get("message") or {}).get("content") or "").strip()
            if not content:
                raise TranscribeError("VLM 返回空转写")
            return content
        except TranscribeError:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as e:
            last_err = e
            if attempt < _RETRY_ATTEMPTS - 1:
                wait = _RETRY_BASE_SECONDS * (2**attempt)
                logger.warning("VLM 转写失败（第 %d/%d 次），%.1fs 后重试：%s",
                               attempt + 1, _RETRY_ATTEMPTS, wait, e)
    raise TranscribeError(f"VLM 转写失败（已重试 {_RETRY_ATTEMPTS} 次）：{last_err}")


def transcribe_page(
    data: bytes,
    cfg: TranscribeConfig,
    *,
    ocr_text: Optional[str] = None,
    ocr_scores: Optional[Sequence[float]] = None,
    union: bool = True,
) -> TranscribeOutcome:
    """一页图片 → 逐字转写；**任何失败/判废/未触发都返回"未转写"**（调用方保留 OCR 原文）。

    这是给抽取侧的**唯一入口**（护栏全收在这里，调用方不必自己判）。

    ``ocr_text`` / ``ocr_scores``：同一次 OCR 的**正文与逐行置信度**
    （后者来自 `image.OcrResult.scores`，与正文**逐行对齐**）。
    ``ocr_scores`` 用于「难页」判据 ④（低置信度行占比）；为 ``None`` 时跳过它 ——
    即"只传文本"的调用方行为与接入前**逐字相同**。

    ``union``（2026-09-20 `D4` 新增，**默认 True**）= 通过护栏后是否走 `merge_union`
    （VLM 为骨架 + OCR 独有行）。``False`` ⇒ 纯替换（**旧行为**，保留给单测做对照与应急回退，
    ⚠️ 勿在配置界面暴露成旋钮：实测并集在 LCS 与 BC 上**双向更优**，没有"按现场选"的场景）。
    """
    if not cfg.enabled:
        return TranscribeOutcome(None, "none", "未启用（transcribe.enabled=false）")
    if not should_transcribe(
        ocr_text, cfg.mode, scores=ocr_scores, trigger_ratio=cfg.trigger_low_score_ratio,
        score_threshold=cfg.low_score_threshold,
    ):
        return TranscribeOutcome(None, "none", f"OCR 未见可疑信号（mode={cfg.mode}）")
    # ⚠️ 以下**全部** triggered=True：判据已触发 ⇒ 任何"没用上 VLM"的结局都是**降级**
    #    （区别于上面两条「正常跳过」），必须让用户看得见（落 `attachments.clean_note`）。
    try:
        if not data:
            return TranscribeOutcome(None, "none", "空数据", triggered=True)
        if len(data) > image.OCR_MAX_INPUT_BYTES:
            return TranscribeOutcome(None, "none", "超出图片护栏", triggered=True)
        payload = image.prepare_for_engine(data, cfg.vlm_max_side)
        if not payload:
            return TranscribeOutcome(None, "none", "图片预处理失败", triggered=True)
        raw = image.run_with_timeout(lambda: _call_vlm(cfg, payload), int(cfg.timeout))
        if not raw:
            logger.warning("VLM 转写未取得结果（超时或空响应）⇒ 回落 OCR")
            return TranscribeOutcome(None, "none", "超时或空响应", triggered=True)
        ok, reason, cov = check_guards(raw, ocr_text, cfg)
        if not ok:
            logger.warning("VLM 转写被判废（%s）⇒ 回落 OCR 原文", reason)
            return TranscribeOutcome(None, "none", reason, cov, triggered=True)
        text = merge_union(raw, ocr_text) if union else raw
        logger.info(
            "VLM 转写通过全部护栏（转写 %d 字 → 并集 %d 字，数字一致性 %s）",
            len(raw), len(text), f"{cov:.0%}" if cov is not None else "n/a",
        )
        return TranscribeOutcome(text, "vlm", None, cov, triggered=True)
    except TranscribeError as e:
        logger.warning("VLM 转写调用失败（回落 OCR）：%s", e)
        return TranscribeOutcome(None, "none", f"调用失败：{e}", triggered=True)
    except Exception as e:  # noqa: BLE001  转写是增强项，失败绝不阻断抽取
        logger.warning("VLM 转写异常（回落 OCR）：%s", e)
        return TranscribeOutcome(None, "none", f"异常：{type(e).__name__}", triggered=True)
