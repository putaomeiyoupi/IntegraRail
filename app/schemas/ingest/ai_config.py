"""清洗管线 schema —— AI 服务配置（R-0336 4C：从 ingest.py 按域拆出）。"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .progress import VectorFingerprintOut


class EmbeddingConfigOut(BaseModel):
    """effective 配置（DB > 环境变量 > 默认）+ **每个键的来源**。"""

    enabled: bool
    api_base: str
    model: str
    #: ⚠️ 只回「是否已设置」，**绝不回明文**
    has_api_key: bool
    timeout_seconds: float
    batch_size: int
    #: 每个键的来源：``db`` | ``env`` | ``default``（界面据此提示「哪一级在生效」）
    sources: dict[str, str]
    #: 被 DB 覆盖的键（界面提示「这些由界面配置接管」）
    db_overridden: list[str]
    #: 库内**已应用**向量的指纹（迁移 0055）：与上面的 `model` 不一致 ⇒ 需要重洗。
    #: `None` 仅出现在「不提供该信息的调用方」——本项目的 HTTP 响应恒为非 None。
    applied: Optional[VectorFingerprintOut] = None


class EmbeddingConfigIn(BaseModel):
    """配置写入。

    ⚠️ **三态语义**（靠「字段是否出现在请求体」区分，勿用值判断）：

    - **字段缺席** ⇒ 不改动该键；
    - **空串 ``""``** ⇒ **清除 DB 覆盖**（回落环境变量 / 默认）；
    - **非空值** ⇒ 写入 DB。

    ``api_key`` 额外支持 ``clear_api_key=true`` 显式清除（因为前端回显的是掩码，
    不能靠「空串」表达「我要清掉」——空串也可能是用户忘填）。
    所有值都是 ``str``：与 ``app/config.py`` 的 embedding 字段同口径，
    便于统一走 ``embed.resolve_config`` 的解析与兜底。
    """

    enabled: Optional[str] = None
    api_base: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    timeout_seconds: Optional[str] = None
    batch_size: Optional[str] = None
    #: true ⇒ 清除已存的 API Key（与「不改动」区分开）
    clear_api_key: bool = False


class EmbeddingTestOut(BaseModel):
    """「测试连接」结果。"""

    ok: bool
    dim: Optional[int] = Field(default=None, description="服务返回的向量维度")
    error: Optional[str] = None
    #: 服务暴露的可用模型 id 列表（供界面下拉选择，避免手填模型名出错）
    models: list[str] = Field(default_factory=list)
    #: 实测往返耗时（毫秒）
    latency_ms: Optional[float] = None


class VisionConfigOut(BaseModel):
    """图生文（step 8）effective 配置（DB > 环境变量 > 默认）+ **每个键的来源**。

    ⚠️ 与 ``EmbeddingConfigOut`` 同构：``api_key`` 只回 ``has_api_key``，**绝不回明文**。
    """

    enabled: bool
    api_base: str
    model: str
    #: ⚠️ 只回「是否已设置」，**绝不回明文**
    has_api_key: bool
    timeout_seconds: float
    max_tokens: int
    #: 触发模式：``empty_only``（仅无字图）| ``always``（所有图都尝试，仍受过滤约束）
    mode: str
    #: ⭐ D28/P4：「无字图」判定阈值（同图 OCR 文本短于它才算无字图；**0 = 有字就不生成**）
    min_ocr_chars: int
    #: ⭐ D28/P4：重叠过滤的最短参与片段（短于此长度不参与比对）
    overlap_min_chars: int
    #: 每个键的来源：``db`` | ``env`` | ``default``
    sources: dict[str, str]
    #: 被 DB 覆盖的键（界面提示「这些由界面配置接管」）
    db_overridden: list[str]


class VisionConfigIn(BaseModel):
    """图生文配置写入（**三态语义与 ``EmbeddingConfigIn`` 完全一致**，见其 docstring）。

    - **字段缺席** ⇒ 不改动该键；
    - **空串 ``""``** ⇒ **清除 DB 覆盖**（回落环境变量 / 默认）；
    - **非空值** ⇒ 写入 DB。

    ⚠️ ``mode`` 只接受 ``empty_only`` / ``always``，非法值由 ``vision.resolve_config``
    告警并回落默认（界面给的是下拉，但 DB 可被直接改）。
    """

    enabled: Optional[str] = None
    api_base: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    timeout_seconds: Optional[str] = None
    max_tokens: Optional[str] = None
    mode: Optional[str] = None
    #: ⭐ D28/P4：两键均为 A 类可配（钳制在 `vision.resolve_config` 里做）
    min_ocr_chars: Optional[str] = None
    overlap_min_chars: Optional[str] = None
    #: true ⇒ 清除已存的 API Key（与「不改动」区分开）
    clear_api_key: bool = False


class VisionTestOut(BaseModel):
    """图生文「测试连接」结果。

    ⚠️ **只探 ``GET /models``（服务可达 + 模型清单），不触发实际推理** ——
    VLM 首次推理会加载整个模型（本机约 5.8 GiB 显存），若在配置界面点一下按钮就
    占住显存、甚至因默认 context 过大而 OOM，是**不可接受的副作用**。
    因此本结果只能证明「服务可达 + 模型已下载」，**不能**证明「模型能加载并出描述」；
    该限制由前端如实提示（见 ``settings.js``）。
    """

    ok: bool
    error: Optional[str] = None
    #: 本次测试实际使用的模型 id（回显 —— 让界面能明确「查的是哪个模型」）
    model: Optional[str] = None
    #: 服务暴露的可用模型 id 列表（供界面核对模型 id 是否写错）
    models: list[str] = Field(default_factory=list)
    #: 实测往返耗时（毫秒）
    latency_ms: Optional[float] = None
    #: 目标模型是否出现在服务清单里（None = 未取得清单，无从判断）
    model_found: Optional[bool] = None


class RerankConfigOut(BaseModel):
    """检索重排（listwise rerank）effective 配置 + **每个键的来源**。

    ⚠️ 与 ``VisionConfigOut`` / ``EmbeddingConfigOut`` 同构：
    ``api_key`` 只回 ``has_api_key``，**绝不回明文**。
    """

    enabled: bool
    api_base: str
    model: str
    #: ⚠️ 只回「是否已设置」，**绝不回明文**
    has_api_key: bool
    timeout_seconds: float
    #: 生成上限（**硬护栏**：防生成式模型重复循环，见 ``rerank`` 模块 docstring）
    max_tokens: int
    #: 送进重排的候选数上限（调大提高"正确块被召回"概率，线性增耗时）
    top_n: int
    #: 单个候选送进 prompt 的字符上限（防上下文爆炸）
    max_chars: int
    #: 每个键的来源：``db`` | ``env`` | ``default``
    sources: dict[str, str]
    #: 被 DB 覆盖的键（界面提示「这些由界面配置接管」）
    db_overridden: list[str]


class RerankConfigIn(BaseModel):
    """重排配置写入（**三态语义与 ``VisionConfigIn`` 完全一致**，见其 docstring）。

    - **字段缺席** ⇒ 不改动该键；
    - **空串 ``""``** ⇒ **清除 DB 覆盖**（回落环境变量 / 默认）；
    - **非空值** ⇒ 写入 DB。

    ⚠️ ``enabled`` 打开意味着**块正文会被送往所配服务**（PII 双轨制下送的是
    已脱敏的 ``attachment_clean_chunks.content``），界面必须如实提示。
    """

    enabled: Optional[str] = None
    api_base: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    timeout_seconds: Optional[str] = None
    max_tokens: Optional[str] = None
    top_n: Optional[str] = None
    max_chars: Optional[str] = None
    #: true ⇒ 清除已存的 API Key（与「不改动」区分开）
    clear_api_key: bool = False


class RerankTestOut(BaseModel):
    """重排「测试连接」结果。

    ⚠️ 与图生文**刻意不同：这里会触发一次真实重排**（固定 3 条极短样本）。
    理由：重排调用很便宜（实测 ~0.5s、输出仅十几个 token），而「只列模型清单」
    证明不了真正要验的事 —— **模型能否按编号输出完整排序**。
    判据就是 ``order_complete``（护栏 2 的现场值）。
    """

    ok: bool
    error: Optional[str] = None
    #: 本次测试实际使用的模型 id（回显 —— 让界面能明确「查的是哪个模型」）
    model: Optional[str] = None
    #: 服务暴露的可用模型 id 列表（供界面核对模型 id 是否写错）
    models: list[str] = Field(default_factory=list)
    #: 实测往返耗时（毫秒）
    latency_ms: Optional[float] = None
    #: 目标模型是否出现在服务清单里（None = 未取得清单，无从判断）
    model_found: Optional[bool] = None
    #: 真实重排返回的候选编号顺序（3 条样本）
    order: list[int] = Field(default_factory=list)
    #: 编号是否完整（``False`` ⇒ 该模型的输出不可用，检索会回落原顺序）
    order_complete: Optional[bool] = None


class LayoutConfigOut(BaseModel):
    """OCR 阅读顺序重排（F3，2026-09-19）effective 配置 + **每个键的来源**。

    ⚠️ 与上面三组**结构相似但不全同**：本组**没有 `api_key` / `has_api_key`** ——
    它不是外部服务客户端，而是**纯本地几何算法**（递归 XY-cut），
    既不发送数据、也不连接任何地址 ⇒ 「测试连接」这个概念对它不成立。
    """

    enabled: bool
    #: 策略：``xy``（默认）| ``xonly`` | ``none``（= 接入前行为）
    strategy: str
    #: 纵切阈值（占页宽比例）：相邻框 x 间隔超过它才算「栏缝」
    x_gap_ratio: float
    #: 横切阈值（占页高比例）
    y_gap_ratio: float
    #: 版面检测（W0/W4）：开启后对混合页做区域路由（表格只吃表格区、正文不再被整页替换）
    regions: bool = False
    #: 每个键的来源：``db`` | ``env`` | ``default``
    sources: dict[str, str]
    #: 被 DB 覆盖的键（界面提示「这些由界面配置接管」）
    db_overridden: list[str]


class LayoutConfigIn(BaseModel):
    """阅读顺序配置写入（**三态语义与 ``EmbeddingConfigIn`` 完全一致**，见其 docstring）。

    - **字段缺席** ⇒ 不改动该键；
    - **空串 ``""``** ⇒ **清除 DB 覆盖**（回落环境变量 / 默认）；
    - **非空值** ⇒ 写入 DB。

    ⚠️ ``strategy`` 只接受 ``xy`` / ``xonly`` / ``none``（合法值真源 =
    ``layout.STRATEGIES``，此处刻意不复述枚举）；非法值由 ``layout.resolve_config``
    告警并回落默认（界面给的是下拉，但 DB 可被直接改）。
    """

    enabled: Optional[str] = None
    strategy: Optional[str] = None
    x_gap_ratio: Optional[str] = None
    y_gap_ratio: Optional[str] = None
    #: 版面检测开关（三态同其它字段：缺席=不改 / 空串=清除覆盖 / 非空=写入）
    regions: Optional[str] = None


class TableConfigOut(BaseModel):
    """表格结构化（S2/S3，2026-09-20）effective 配置 + **每个键的来源**。

    ⚠️ 本组**刻意只有 `enabled`** —— VLM 的连接参数（地址 / 模型 / 密钥 / 超时 / 上限）
    全部**复用 `transcribe.*`**：两者打的是**同一台服务**，让运维配两处只会产生
    "改了 A 没改 B"的静默不一致。界面也据此呈现（把 VLM 状态显示为"跟随 VLM 转写配置"）。
    """

    enabled: bool
    #: 候选选择（W3）：``b`` = 仅 VLM（现状）/ ``a`` = 仅 SLANet / ``auto`` = 门禁择优
    candidate: str = "b"
    #: 覆盖率门禁 δ（W3）；``None`` = 未标定 ⇒ ``auto`` 恒回退 ``b``
    delta: Optional[float] = None
    #: 每个键的来源：``db`` | ``env`` | ``default``
    sources: dict[str, str]
    #: 被 DB 覆盖的键（界面提示「这些由界面配置接管」）
    db_overridden: list[str]


class TableConfigIn(BaseModel):
    """表格结构化配置写入（**三态语义与 ``EmbeddingConfigIn`` 完全一致**，见其 docstring）。

    - **字段缺席** ⇒ 不改动该键；
    - **空串 ``""``** ⇒ **清除 DB 覆盖**（回落环境变量 / 默认）；
    - **非空值** ⇒ 写入 DB。

    ⚠️ 开启意味着**表格页图片会被送往所配 VLM 服务**（**离开本机**），
    且会**替换**该页的抽取结果 ⇒ 界面必须如实提示这两点。
    """

    enabled: Optional[str] = None


class TranscribeConfigOut(BaseModel):
    """VLM 文档转写（F7，2026-09-19）effective 配置 + **每个键的来源**。

    ⚠️ 与 `VisionConfigOut` 同构（同一个 LM Studio 服务、同样有 api_key）——
    但**用途不同**：vision 产出「画面描述」（追加、供"找得到"），
    transcribe 产出「逐字转写」（**替换**该页 OCR 文本，用于修正 OCR 的错字漏行）。
    """

    enabled: bool
    api_base: str
    model: str
    #: ⚠️ 只回「是否已设置」，**绝不回明文**
    has_api_key: bool
    timeout_seconds: float
    #: 生成上限（**硬护栏**：实测失控时会一路吐到上限，见模块 docstring 护栏 1）
    max_tokens: int
    #: 触发模式：``garbled_only``（默认，仅"难页"）/ ``always``（人工排查用，极慢）
    mode: str
    #: 数字一致性下限（防 VLM 编造金额/型号；越高越保守，1.0 = 必须全部对得上）
    digit_coverage: float
    #: 「难页」判据 ④ 的阈值：低置信度行占比超过它才跑 VLM。
    #: ⚠️ 这是**成本旋钮**（VLM 5–25s/页）：调高 = 更省调用但可能漏掉该转写的页。
    trigger_low_score_ratio: float
    #: ⭐ A 类可配（D28/P1）：「什么算低置信度行」的阈值（0.50–0.99，**解析处钳制**）
    low_score_threshold: float
    #: ⭐ A 类可配（D28/P1）：送 VLM 的最长边（**解析处强制 ≥1280** —— 1024 实测伤金额）
    vlm_max_side: int
    sources: dict[str, str]
    db_overridden: list[str]


class TranscribeConfigIn(BaseModel):
    """转写配置写入（**三态语义与 `VisionConfigIn` 完全一致**，见其 docstring）。

    - **字段缺席** ⇒ 不改动该键；
    - **空串 ``""``** ⇒ **清除 DB 覆盖**（回落环境变量 / 默认）；
    - **非空值** ⇒ 写入 DB。

    ⚠️ ``mode`` 只接受 ``garbled_only`` / ``always``（合法值真源 = ``transcribe.TRANSCRIBE_MODES``，
    此处**刻意不复述枚举**）；非法值由 ``transcribe.resolve_config`` 告警并回落默认。
    """

    enabled: Optional[str] = None
    api_base: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    timeout_seconds: Optional[str] = None
    max_tokens: Optional[str] = None
    mode: Optional[str] = None
    digit_coverage: Optional[str] = None
    #: 「难页」判据 ④ 阈值（低置信度行占比）—— 成本旋钮，越高越省 VLM 调用
    trigger_low_score_ratio: Optional[str] = None
    #: ⭐ A 类可配（D28/P1）：低置信度行判定阈值（钳制 0.5–0.99）
    low_score_threshold: Optional[str] = None
    #: ⭐ A 类可配（D28/P1）：送 VLM 的最长边（**解析处强制 ≥1280**）
    vlm_max_side: Optional[str] = None
    #: true ⇒ 清除已存的 API Key（与「不改动」区分开）
    clear_api_key: bool = False


class ParamFieldOut(BaseModel):
    """注册表里的**一个界面字段**（D28/P1；`GET /settings/schema` 用）。

    ⚠️ 字段名与前端 `settings.js` 的字段描述符对齐（`key` = **短名**，与 `GET /settings/{id}`
    返回体的字段名一致）；`min/max` 是**服务端解析处**真正执行的钳制范围（不是界面提示）。
    """

    key: str
    label: str
    type: str
    default: Any = None
    min: Optional[float] = None
    max: Optional[float] = None
    recommended: Any = None
    options: List[Dict[str, str]] = Field(default_factory=list)
    hint: str = ""
    ph: str = ""
    cls: str = ""
    ck_label: str = ""
    risk: str = "low"
    stage: int = 0


class SettingsGroupOut(BaseModel):
    """注册表里的**一组配置**（= 配置页一张卡片 = 一组 GET/PUT 端点）。"""

    id: str
    title: str
    subtitle: str
    path: str
    prefix: str
    has_test: bool
    stage: int
    note: str
    fields: List[ParamFieldOut]


class SettingsSchemaOut(BaseModel):
    """`GET /settings/schema` —— **配置字段元数据的唯一出口**（D28/P1）。

    用途：前端按它渲染配置页 ⇒ 以后**加一个参数只改 `app/ingest/params.py` 一处**，
    不必再"后端 5 处 + 前端 1 处"地手工同步（本仓库在 RBAC 权限码上已吃过这个亏）。
    """

    groups: List[SettingsGroupOut]


class ChunkConfigOut(BaseModel):
    """切块组 effective 配置 + **每个键的来源**（D28/P3，2026-09-22）。

    ⚠️ 本组**直接决定检索粒度** ⇒ 改完需「全量重清洗」才生效；调参请用 A/B 数据
    （本项目已沉淀 A/B 评测流程：同批资料两组参数对比检索命中）。
    """

    #: 目标块长（字符）—— 实际按标题/段落边界就近调整，不是硬切
    target_chars: int
    #: 相邻块共享的尾部字符数（0 = 不重叠）
    overlap_chars: int
    #: 块长上限（不可再切时的兜底）；⚠️ 解析处**强制 ≥ target_chars**
    max_chars: int
    #: 块长下限（短于此并入相邻块）
    min_chars: int
    sources: dict[str, str]
    db_overridden: list[str]


class ChunkConfigIn(BaseModel):
    """切块组写入（**三态语义与其它组完全一致**：缺席=不改动／空串=清除 DB 覆盖／非空=写入）。

    ⚠️ 钳制与跨字段约束（`max_chars ≥ target_chars`）都在 `chunk.resolve_config` 里做。
    """

    target_chars: Optional[str] = None
    overlap_chars: Optional[str] = None
    max_chars: Optional[str] = None
    min_chars: Optional[str] = None


class OcrConfigOut(BaseModel):
    """OCR 组 effective 配置 + **每个键的来源**（D28/P2，2026-09-22）。

    ⚠️ 本组**刻意只有两个"成本旋钮"**（空闲卸载 / 扫描件页数上限）—— 其余 OCR 护栏
    （最长边 / 超时 / 入参上限 / 像素上限）属 B、C 类，**不给界面**（`docs/INGEST_PARAMS.md` §二）。
    """

    #: 空闲超过它即卸载 OCR 引擎（**0 = 从不卸载**）；下次用自动重建
    idle_unload_seconds: float
    #: 扫描件 PDF 页数上限：**0 = 全部页（默认）**；>0 = 只 OCR 前 N 页（超出页无内容，但降级说明会写明）
    pdf_max_pages: int
    sources: dict[str, str]
    db_overridden: list[str]


class OcrConfigIn(BaseModel):
    """OCR 组写入（**三态语义与其它组完全一致**：缺席=不改动／空串=清除 DB 覆盖／非空=写入）。

    ⚠️ 解析与钳制都在 `image.resolve_config` 里做（DB 可被绕过界面直接改 ⇒ 界面约束不算数）。
    """

    idle_unload_seconds: Optional[str] = None
    pdf_max_pages: Optional[str] = None


class TranscribeTestOut(BaseModel):
    """VLM 文档转写「测试连接」结果（2026-09-21 `D6` 新增，与 `VisionTestOut` **同构**）。

    ⚠️ **只探 ``GET /models``（服务可达 + 模型清单），不触发实际推理** ——
    VLM 首次推理会加载整个模型（本机约 5.8 GiB 显存），配置界面上点一下按钮就占住显存
    甚至 OOM 是不可接受的副作用（与图生文那一组同一条理由）。
    故本结果只能证明「**服务可达 + 模型已下载**」，**不能**证明「模型能加载并出转写」；
    后者只能在真实清洗任务中体现（失败会走降级：`attachments.clean_note` 可见）。

    ⚠️ 本组与「图生文」默认连**同一台服务**（同一 `api_base` / `model`）⇒ 若两组都没改过，
    两个「测试连接」按钮会得到相同结果 —— 这是**预期**（两组配置独立可改，各测各的）。
    """

    ok: bool
    error: Optional[str] = None
    #: 本次测试实际使用的模型 id（回显 —— 让界面能明确「查的是哪个模型」）
    model: Optional[str] = None
    #: 服务暴露的可用模型 id 列表（供界面核对模型 id 是否写错）
    models: list[str] = Field(default_factory=list)
    #: 实测往返耗时（毫秒）
    latency_ms: Optional[float] = None
    #: 目标模型是否出现在服务清单里（None = 未取得清单，无从判断）
    model_found: Optional[bool] = None


