"""embedding 客户端：把文本编码为向量（OpenAI 兼容协议）。

**为什么走 HTTP 而非进程内模型**（「方式 B」，2026-09-17 用户拍板）：
主镜像**零 torch**；且换后端（本机 LM Studio ↔ 群晖 TEI ↔ 云端）**只改配置**、
业务代码零改动。有成熟项目实证（`private-gpt` 同样选择本方案），见
``deliverables/2026-09-17-ingest管线前置调研-可移植做法与源码位置.md`` §四。

**配置优先级**（``docs/embedding-service-setup.md`` §5.3）：

    DB（``app_settings`` 表，UI 可改、**即时生效**） > 环境变量（部署预置） > 内置默认

**两条设计依据来自本机实测**（``docs/embedding-service-setup.md`` §4.3）：
- 单条 p50 **18–25 ms**；**批量 32 条 = 12.3 ms/条（81 条/秒）** —— 比逐条快约一倍
  ⇒ 故本模块**按批提交**（``batch_size`` 默认 32），**不做逐条调用**。
- 首次调用含模型加载约 **2.8 s** ⇒ 超时默认 30 s 留足余量。

⚠️ 本模块**只做 HTTP**，不 import 任何模型库（torch / sentence-transformers 一概无）。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx2 as httpx
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings

# 三级配置解析 / OpenAI 兼容公共件 —— 与 `vision.py`（step 8 图生文）**共用同一份实现**。
# ⚠️ 别名保留本模块既有私有名（`_as_bool` 等），使调用点零改动；
#    实现真源统一在 `app/ingest/ai_service.py`（项目戒律：同一事实只允许一处完整版）。
from .ai_service import (
    build_headers,
    models_url,
    read_kv,
)
from .ai_service import as_bool as _as_bool
from .ai_service import as_float as _as_float
from .ai_service import as_int as _as_int
from .ai_service import pick as _pick

logger = logging.getLogger("app.ingest.embed")

# ---- DB 配置键（点分命名空间，避免不同模块键名相撞）----
K_ENABLED = "embedding.enabled"
K_API_BASE = "embedding.api_base"
K_MODEL = "embedding.model"
K_API_KEY = "embedding.api_key"
K_TIMEOUT = "embedding.timeout_seconds"
K_BATCH_SIZE = "embedding.batch_size"

# ---- 内置默认（最低优先级；本地开发零配置即可跑通 LM Studio）----
# ⚠️ 端口 18080 而非 LM Studio 默认的 1234 —— 后者落在 Windows 「排除端口范围」内，
#    任何进程都 bind 不了（见 docs/embedding-service-setup.md §3.3）。
DEFAULT_API_BASE = "http://127.0.0.1:18080/v1"
DEFAULT_MODEL = "text-embedding-bge-m3"
DEFAULT_TIMEOUT = 30.0
# 实测最优批量（32 条 = 12.3 ms/条，见模块 docstring）✓
DEFAULT_BATCH_SIZE = 32

# 网络类失败的退避重试（据 pgqueuer 的 exponential backoff 做法，见调研 §九-4）。
_RETRY_ATTEMPTS = 3
_RETRY_BASE_SECONDS = 0.5


class EmbedError(RuntimeError):
    """embedding 调用失败（网络 / HTTP 错误 / 响应格式异常）。"""


@dataclass(frozen=True)
class EmbedConfig:
    """解析后的 effective 配置 + 每个键的**来源**（供配置界面如实展示）。"""

    enabled: bool
    api_base: str
    model: str
    api_key: str
    timeout: float
    batch_size: int
    # 每个键的来源：'db' | 'env' | 'default'
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def embeddings_url(self) -> str:
        return self.api_base.rstrip("/") + "/embeddings"

    @property
    def db_overridden(self) -> tuple[str, ...]:
        """被 DB 覆盖的键（界面提示「这些已由界面配置接管」）。"""
        return tuple(k for k, v in self.sources.items() if v == "db")


async def resolve_config(db: Optional[AsyncSession] = None) -> EmbedConfig:
    """解析 effective 配置：**DB > 环境变量 > 内置默认**。

    - ``db`` 为 None（无 DB 上下文，如 CLI 场景）时仅走「环境变量 > 默认」。
    - 键在 DB 中**不存在**或值为 **NULL** 都表示「未覆盖」⇒ 回落下一级
      （见 ``app/models/settings.py`` 对 NULL 语义的说明）。
    """
    rows = await read_kv(
        db, [K_ENABLED, K_API_BASE, K_MODEL, K_API_KEY, K_TIMEOUT, K_BATCH_SIZE]
    )

    def pick(db_key: str, env_value: str, default: Any) -> tuple[Any, str]:
        """三级取值（实现真源 `ai_service.pick`；此处仅绑定本模块的 `rows`）。"""
        return _pick(rows, db_key, env_value, default)

    enabled_raw, s_enabled = pick(K_ENABLED, settings.embedding_enabled, "1")
    base_raw, s_base = pick(K_API_BASE, settings.embedding_api_base, DEFAULT_API_BASE)
    model_raw, s_model = pick(K_MODEL, settings.embedding_model, DEFAULT_MODEL)
    key_raw, s_key = pick(K_API_KEY, settings.embedding_api_key, "")
    to_raw, s_to = pick(K_TIMEOUT, settings.embedding_timeout_seconds, "")
    bs_raw, s_bs = pick(K_BATCH_SIZE, settings.embedding_batch_size, "")

    return EmbedConfig(
        enabled=_as_bool(str(enabled_raw), True),
        api_base=str(base_raw).strip() or DEFAULT_API_BASE,
        model=str(model_raw).strip() or DEFAULT_MODEL,
        api_key=str(key_raw).strip(),
        timeout=_as_float(str(to_raw), DEFAULT_TIMEOUT),
        batch_size=_as_int(str(bs_raw), DEFAULT_BATCH_SIZE),
        sources={
            "enabled": s_enabled,
            "api_base": s_base,
            "model": s_model,
            "api_key": s_key,
            "timeout_seconds": s_to,
            "batch_size": s_bs,
        },
    )


def _headers(cfg: EmbedConfig) -> dict[str, str]:
    """OpenAI 兼容请求头（实现真源 `ai_service.build_headers`）。"""
    return build_headers(cfg.api_key)


async def _post_batch(client: httpx.AsyncClient, cfg: EmbedConfig, batch: list[str]) -> list[list[float]]:
    """提交单批并解析向量。带**指数退避**重试（仅网络类错误）。"""
    payload = {"model": cfg.model, "input": batch}
    last_err: Exception | None = None
    for attempt in range(_RETRY_ATTEMPTS):
        try:
            resp = await client.post(cfg.embeddings_url, json=payload, headers=_headers(cfg))
            if resp.status_code >= 400:
                # HTTP 层错误通常是配置问题（模型名错/维度不符），重试无益 ⇒ 直接抛
                body = (resp.text or "")[:300]
                raise EmbedError(f"embedding 服务返回 {resp.status_code}：{body}")
            data = resp.json()
            items = data.get("data") or []
            if len(items) != len(batch):
                raise EmbedError(
                    f"embedding 返回条数不符：请求 {len(batch)} 条，返回 {len(items)} 条"
                )
            # OpenAI 兼容实现应带 index，按它排序以防服务端乱序；缺 index 则视为已按序
            if all("index" in it for it in items):
                items = sorted(items, key=lambda it: it["index"])
            return [it["embedding"] for it in items]
        except EmbedError:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as e:
            last_err = e
            if attempt < _RETRY_ATTEMPTS - 1:
                wait = _RETRY_BASE_SECONDS * (2**attempt)  # 0.5s → 1s → 2s
                logger.warning(
                    "embedding 调用失败（第 %d/%d 次），%.1fs 后重试：%s",
                    attempt + 1, _RETRY_ATTEMPTS, wait, e,
                )
                await asyncio.sleep(wait)
    raise EmbedError(f"embedding 调用失败（已重试 {_RETRY_ATTEMPTS} 次）：{last_err}")


async def embed_texts(
    texts: list[str],
    cfg: EmbedConfig,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> list[list[float]]:
    """把多段文本编码为向量，**返回顺序与入参一一对应**。

    内部按 ``cfg.batch_size`` 分批提交（实测批量比逐条快约一倍，见模块 docstring）。
    ``client`` 传入时复用（worker 场景持有一个长连接池），否则自建一次性连接。

    ⚠️ 空列表直接返回 ``[]``（不发请求）；``texts`` 中的**空串会被替换为单个空格**
    —— 部分后端对空串会报错或返回异常向量，而空白串的语义等价。
    """
    if not texts:
        return []
    safe = [(t or "").strip() or " " for t in texts]
    bs = max(1, cfg.batch_size)
    out: list[list[float]] = []

    async def _run(c: httpx.AsyncClient) -> None:
        for i in range(0, len(safe), bs):
            out.extend(await _post_batch(c, cfg, safe[i : i + bs]))

    if client is not None:
        await _run(client)
    else:
        async with httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=True) as c:
            await _run(c)
    return out


@dataclass(frozen=True)
class ProbeResult:
    """自检结果。"""

    ok: bool
    dim: Optional[int] = None
    error: Optional[str] = None
    models: tuple[str, ...] = ()


async def probe(cfg: EmbedConfig, *, client: Optional[httpx.AsyncClient] = None) -> ProbeResult:
    """探活 + **维度校验**（供配置界面的「测试连接」与 worker 启动自检用）。

    ⚠️ **维度必须与 ``EMBED_DIM`` 一致**，否则向量无法入库（PG 的 ``vector(n)`` 是固定维度），
    且失败会在**写入时**才爆发 —— 故此处前置校验。调用方应把它当作**强校验**：
    不一致时不要开始入库。
    """
    from ..models import EMBED_DIM  # 局部导入：避免模块级循环依赖

    try:
        async def _do(c: httpx.AsyncClient) -> ProbeResult:
            vecs = await embed_texts(["ping"], cfg, client=c)
            if not vecs:
                return ProbeResult(ok=False, error="服务返回空向量")
            dim = len(vecs[0])
            if dim != EMBED_DIM:
                return ProbeResult(
                    ok=False,
                    dim=dim,
                    error=(
                        f"向量维度不匹配：服务返回 {dim} 维，而库表列定义为 vector({EMBED_DIM})"
                        f"（真源 app/models/library.py::EMBED_DIM）。"
                        f"请改用 {EMBED_DIM} 维模型，或按 docs/embedding-service-setup.md §六 的流程"
                        f"「改常量 + 新增迁移改列维度 + 全量重算」后再切换。"
                    ),
                )
            return ProbeResult(ok=True, dim=dim)

        if client is not None:
            return await _do(client)
        async with httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=True) as c:
            return await _do(c)
    except EmbedError as e:
        return ProbeResult(ok=False, error=str(e))
    except httpx.HTTPError as e:
        return ProbeResult(ok=False, error=f"无法连接 embedding 服务（{cfg.api_base}）：{e}")


async def list_models(cfg: EmbedConfig, *, client: Optional[httpx.AsyncClient] = None) -> tuple[str, ...]:
    """列出服务暴露的模型 id（配置界面「测试连接」时展示可选值，避免填错）。"""
    url = models_url(cfg.api_base)   # 公共件：`/models` 绝对地址（避免两处拼法漂移）

    async def _do(c: httpx.AsyncClient) -> tuple[str, ...]:
        resp = await c.get(url, headers=_headers(cfg))
        resp.raise_for_status()
        return tuple(m.get("id", "") for m in (resp.json().get("data") or []) if m.get("id"))

    if client is not None:
        return await _do(client)
    async with httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=True) as c:
        return await _do(c)
