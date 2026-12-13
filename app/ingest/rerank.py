"""检索结果重排（LLM listwise rerank，2026-09-18）。

**解决什么**：向量召回是「双塔」——query 与块各自编码后再算余弦，**彼此没"看过"对方**。
于是「语义相关但用词相差大」的块很容易排在 3–8 名，而 Agent 只取前几条 ⇒ 正确答案被埋掉。
重排用 **cross-encoder 式**的做法（把 query 与候选一起喂给模型）来修这个偏差。

**为什么是「本机 LLM」而不是专用 reranker**（2026-09-18 实测，别重复试）：
```
POST http://127.0.0.1:18080/v1/rerank  → 200 {"error":"Unexpected endpoint or method. ..."}
POST http://127.0.0.1:18080/v1/score   → 200 同上
```
⚠️ 本机 lms **没有 rerank 端点**，且它是 **「200 + error 体」的假 200**（只看 `status_code` 会误判成可用）。
⇒ `bge-reranker-v2-m3` 这类专用模型**能下载但调不通**。可行路径只有：
① **用现有 LLM 做 listwise 重排**（本模块；零新增依赖、零数据出境）；
② 云侧 rerank API（需 key、**有数据出境**，届时只允许送 `attachment_clean_chunks` 的**脱敏**块）。

⚠️ **「能加载、还能对话」不等于能用**（2026-10-25 实证，别被 GUI 聊天界面骗了）：
`jina-reranker-v3.5` 的 `arch` 是 `qwen3`（基于 Qwen3-0.6B），llama.cpp 只认架构 ⇒ 照常加载；
LM Studio 把它标成 `type: "llm"`（其类型表只有 `llm` / `vlm` / `embeddings`，**根本没有 `rerank`**）
⇒ 被当成对话模型，能回「我能够与您进行对话」，**却答不出 1+1**、排序任务只吐 `urers: [0]`
（`</think>` 裸露在正文、`reasoning_content` 为空 ⇒ 连 chat 模板都不匹配）。
⇒ **唯一判断标准：服务端有没有 `/v1/rerank`**。支持它的服务端 = vLLM(`--task score`) / TEI /
Infinity / Xinference；届时须给本模块加 rerank 协议分支（在 `chat_url` 之外再拼 `rerank_url`，
响应按 `[{index, relevance_score}]` 解析，不走 `parse_order`）。
🔴 `jina-reranker-v3.5` 权重是 **CC-BY-NC-4.0（禁商用）**，本项目有 `COMMERCIAL-LICENSE.md`
⇒ 上生产前必须另签授权，或改选商用许可的 reranker。全文 → `docs/embedding-service-setup.md` §六。

**实测收益**（2026-09-18，可控合成语料 42 块 / 21 条口语化查询，候选 top-10）：
| 指标 | 向量召回（基线） | 本模块 |
|---|---|---|
| Recall@1 | 18/21（85.7%） | **21/21（100%）** |
| MRR | 0.914 | **1.000** |
基线错位的 3 例（5→1、2→1、2→1）**全部修正、0 例变差**；平均 **0.56s/次**、输出完整率 21/21。
⚠️ 合成语料 ⇒ 只证明「方向正向且一致」，**幅度不能外推**到真实库。

**护栏（缺一条都可能把垃圾写进检索结果）**：
1. **`max_tokens` 硬限** —— 生成式模型可能陷入重复循环（实测某页幻觉出藏文并重复到 4096 tokens、
   耗时 40.9s 全是垃圾）⇒ 必须封顶；
2. **输出完整率检查** —— 解析出的编号数 **必须等于候选数**，否则**判废回落**。
   ⚠️ 不许"未提及的按原序补尾"：那会把「任务没完成」悄悄变成「看起来正常」
   （2026-09-18 实验第一轮正是被这个掩盖，详见本项目 A/B 评测记录 §7.3 坑 5）；
3. **候选数与单候选长度上限** —— 防上下文爆炸；
4. **失败一律返回"未重排"**（`order=None` + 原因），由调用方保持原顺序 ⇒ 绝不阻断检索。

⚠️ **本模块不改动向量库**（不在召回侧做任何事），只在"召回之后"这一层工作 ⇒ 换/停用重排都不需重洗。

⚠️ **本模块不做的事**（有意留白，勿凭"看起来该做"补上）：
- 不做"生成答案"——调用方（Agent）本身就是大模型，再套一层是浪费 + 多一次数据出境；
- 不用它改写正文（正文必须来自抽取/OCR，保持逐字可对账）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx2 as httpx
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from .ai_service import as_bool, as_float, as_int, build_headers, pick, read_kv
from ..logging_utils import get_logger

logger = get_logger("app.ingest.rerank")

# --------------------------------------------------------------------------- 配置
# ---- DB 配置键（点分命名空间，与 `embedding.*` / `vision.*` 同族，勿硬编码字符串）----
K_ENABLED = "rerank.enabled"
K_API_BASE = "rerank.api_base"
K_MODEL = "rerank.model"
K_API_KEY = "rerank.api_key"
K_TIMEOUT = "rerank.timeout_seconds"
K_MAX_TOKENS = "rerank.max_tokens"
K_TOP_N = "rerank.top_n"
K_MAX_CHARS = "rerank.max_chars"

# ---- 内置默认（最低优先级）--------------------------------------------------
# ⚠️ 端口 18080 与 embedding / 图生文同源（LM Studio；默认 1234 落在 Windows 排除端口范围内）。
DEFAULT_API_BASE = "http://127.0.0.1:18080/v1"
# 复用已加载的多模态模型做**纯文本**重排：实测可用，且不额外占显存（避免同时加载两个模型）。
DEFAULT_MODEL = "qwen3-vl-8b-instruct"
# ⚠️ 与图生文同样取 120s：客户端先掐断会让 LM Studio 中止引擎（下次还得重新加载）。
DEFAULT_TIMEOUT = 120.0
# 只需输出候选编号 ⇒ 需求极小。给足余量但仍**硬顶**（护栏 1）。
DEFAULT_MAX_TOKENS = 200
# 送进重排的候选数上限。实测 10 个时单次 0.56s、质量已足够；
# 调大能提高"正确块被召回"的概率，但线性增加耗时与上下文。
DEFAULT_TOP_N = 10
# 单个候选送进 prompt 的字符上限（防上下文爆炸）。
DEFAULT_MAX_CHARS = 400

#: 候选数上限（配置界面写再大也按此截断）
MAX_TOP_N_CAP = 50
#: 单候选字符上限的硬顶
MAX_CHARS_CAP = 1200

#: `RerankOutcome.mode` 的取值。`none` = 本次**未做**重排（原顺序返回），原因见 `reason`。
MODE_LLM = "llm"
MODE_NONE = "none"

#: 「未启用」这一**正常态**的原因文案（**唯一真源**）。
#: 调用方据此区分「没开这个功能」（正常）与「开了但失败」（异常，值得提示）——
#: 用常量比较，**不要**在别处写字符串前缀匹配（改一次文案就会静默失配）。
REASON_DISABLED = "未启用（rerank.enabled=false）"

PROMPT_TEMPLATE = """你是检索重排器。下面是 {n} 个候选片段，编号 0 到 {n1}。

用户查询：{q}

请按「与查询的语义相关程度」从高到低排序。**必须输出全部 {n} 个编号**，用英文逗号分隔，不要解释、不要遗漏。
示例（5 个候选）：2,0,4,1,3"""

#: 「纯编号行」：只含数字与分隔符。优先在**这类行**里解析，避免把候选文本里的数字当成编号。
_PURE_NUM_LINE_RE = re.compile(r"^[\d\s,，、;；|]+$")
_NUM_RE = re.compile(r"\d+")


class RerankError(RuntimeError):
    """重排调用失败（网络 / HTTP 错误 / 响应格式异常）。"""


@dataclass(frozen=True)
class RerankConfig:
    """解析后的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。"""

    enabled: bool
    api_base: str
    model: str
    api_key: str
    timeout: float
    max_tokens: int
    top_n: int
    max_chars: int
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def chat_url(self) -> str:
        return self.api_base.rstrip("/") + "/chat/completions"

    @property
    def db_overridden(self) -> tuple[str, ...]:
        """被 DB 覆盖的键（界面提示「这些已由界面配置接管」）。"""
        return tuple(k for k, v in self.sources.items() if v == "db")


@dataclass(frozen=True)
class RerankOutcome:
    """重排结果。`order is None` = **未重排**（调用方必须保持原顺序），原因见 `reason`。"""

    order: Optional[list[int]]
    mode: str = MODE_NONE
    reason: Optional[str] = None

    @property
    def applied(self) -> bool:
        return self.order is not None


async def resolve_config(db: Optional[AsyncSession] = None) -> RerankConfig:
    """解析 effective 配置：**DB > 环境变量 > 内置默认**（实现真源 `ai_service`）。

    `db` 为 None（CLI / 单测）时仅走「环境变量 > 默认」。
    ⚠️ `enabled` 缺省为 **False** —— 重排会把**块正文**送往所配服务，未显式开启前不得发生。
    ⚠️ 该地址与 `enabled` **自 2026-09-25 起也列在**设置页「数据是否离开本机」提示条
    （判据 `ai_service.is_loopback`，`R-0127`）—— 该清单此前只覆盖清洗阶段，
    把会出境的说成不出境同属**安全叙事**错误。改动本函数的取址口径时须同步核对那张清单。
    """
    rows = await read_kv(
        db,
        [K_ENABLED, K_API_BASE, K_MODEL, K_API_KEY, K_TIMEOUT, K_MAX_TOKENS, K_TOP_N, K_MAX_CHARS],
    )

    en_raw, s_en = pick(rows, K_ENABLED, settings.rerank_enabled, "0")
    base_raw, s_base = pick(rows, K_API_BASE, settings.rerank_api_base, DEFAULT_API_BASE)
    model_raw, s_model = pick(rows, K_MODEL, settings.rerank_model, DEFAULT_MODEL)
    key_raw, s_key = pick(rows, K_API_KEY, settings.rerank_api_key, "")
    to_raw, s_to = pick(rows, K_TIMEOUT, settings.rerank_timeout_seconds, "")
    mt_raw, s_mt = pick(rows, K_MAX_TOKENS, settings.rerank_max_tokens, "")
    tn_raw, s_tn = pick(rows, K_TOP_N, settings.rerank_top_n, "")
    mc_raw, s_mc = pick(rows, K_MAX_CHARS, settings.rerank_max_chars, "")

    return RerankConfig(
        enabled=as_bool(str(en_raw), False),
        api_base=str(base_raw).strip() or DEFAULT_API_BASE,
        model=str(model_raw).strip() or DEFAULT_MODEL,
        api_key=str(key_raw).strip(),
        timeout=as_float(str(to_raw), DEFAULT_TIMEOUT),
        max_tokens=as_int(str(mt_raw), DEFAULT_MAX_TOKENS),
        top_n=max(2, min(as_int(str(tn_raw), DEFAULT_TOP_N), MAX_TOP_N_CAP)),
        max_chars=max(50, min(as_int(str(mc_raw), DEFAULT_MAX_CHARS), MAX_CHARS_CAP)),
        sources={
            "enabled": s_en,
            "api_base": s_base,
            "model": s_model,
            "api_key": s_key,
            "timeout_seconds": s_to,
            "max_tokens": s_mt,
            "top_n": s_tn,
            "max_chars": s_mc,
        },
    )


# ------------------------------------------------------------------- 纯函数（可单测）
def build_prompt(query: str, docs: list[str], *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """构造 listwise 重排 prompt（候选按**传入顺序**编号 0..n-1）。

    ⚠️ 编号与调用方给出的顺序**绑定** —— 解析出的编号必须按此顺序回映射，别假设别处也同序。
    """
    listing = "\n".join(f"[{i}] {d[:max_chars]}" for i, d in enumerate(docs))
    return PROMPT_TEMPLATE.format(n=len(docs), n1=len(docs) - 1, q=query) + "\n\n" + listing


def parse_order(raw: str, n: int) -> tuple[list[int], bool]:
    """从 LLM 输出解析排序，返回 `(order, complete)`。

    **`complete=False` ⇒ 没排完 ⇒ 调用方必须判废回落**。
    ⚠️ 刻意**不**把"未提及的候选按原序补尾"当作正常结果：那会把「任务没完成」悄悄变成
    「看起来正常」，实际测出来的是 top1 选择而非完整重排（2026-09-18 实验第一轮即被此掩盖）。

    解析策略：优先只取**纯编号行**（`0,1,2…` 这种），避免把候选正文里的数字误当编号；
    没有纯编号行时才回退到全文找数字。越界编号丢弃、重复编号只计首次出现。
    """
    lines = (raw or "").splitlines()
    pure = [s for ln in lines if (s := ln.strip().strip("`[](){}。.：: ")) and _PURE_NUM_LINE_RE.match(s)]
    src = " ".join(pure) if pure else (raw or "")
    order: list[int] = []
    seen: set[int] = set()
    for x in (int(v) for v in _NUM_RE.findall(src)):
        if 0 <= x < n and x not in seen:
            seen.add(x)
            order.append(x)
    return order, len(order) == n


# ------------------------------------------------------------------------- 调用
async def rerank_documents(
    cfg: RerankConfig, query: str, docs: list[str], *, client: Optional[httpx.AsyncClient] = None
) -> RerankOutcome:
    """对候选做 listwise 重排，返回 `RerankOutcome`。

    **任何失败都不抛给调用方**：一律返回「未重排」+ 原因 ⇒ 检索退化为原顺序（绝不阻断）。

    触发判据（不满足即直接返回 `order=None` + 原因，**不发请求**）：
    - `cfg.enabled=False`（默认）；
    - 候选 < 2（重排一个没有意义）；
    - `query` 为空（没有相关性判据可用，硬排等于瞎猜）。
    """
    if not cfg.enabled:
        return RerankOutcome(None, MODE_NONE, REASON_DISABLED)
    if len(docs) < 2:
        return RerankOutcome(None, MODE_NONE, "候选不足 2 条，无需重排")
    q = (query or "").strip()
    if not q:
        return RerankOutcome(None, MODE_NONE, "查询为空，缺少相关性判据")

    prompt = build_prompt(q, docs, max_chars=cfg.max_chars)
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": cfg.max_tokens,     # 护栏 1：硬限，防生成式重复循环
        "temperature": 0,
    }
    try:
        if client is not None:
            resp = await client.post(cfg.chat_url, json=payload, headers=build_headers(cfg.api_key))
        else:
            async with httpx.AsyncClient(timeout=cfg.timeout) as c:
                resp = await c.post(cfg.chat_url, json=payload, headers=build_headers(cfg.api_key))
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"]
    except Exception as e:  # noqa: BLE001  重排是增强项，失败必须回落而非上抛
        logger.warning("重排调用失败（%s）：%s: %s", cfg.chat_url, type(e).__name__, e)
        return RerankOutcome(None, MODE_NONE, f"调用失败：{type(e).__name__}")

    order, complete = parse_order(raw, len(docs))
    if not complete:
        # 护栏 2：判废。**绝不静默补尾**（见 docstring 与 skill §7.3 坑 5）。
        logger.warning("重排输出不完整（解析 %d / 应为 %d）⇒ 判废回落原顺序", len(order), len(docs))
        return RerankOutcome(None, MODE_NONE, f"输出不完整（解析 {len(order)}/{len(docs)}）")
    logger.info("重排完成：%d 个候选，模型 %s", len(docs), cfg.model)
    return RerankOutcome(order, MODE_LLM, None)
