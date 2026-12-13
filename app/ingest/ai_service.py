"""AI 服务通用件：三级配置解析 + OpenAI 兼容 HTTP 公共部分（2026-09-18，step 8）。

**为什么存在**：`embed.py`（向量化）与 `vision.py`（图生文）是两个**独立的**
OpenAI 兼容服务客户端，但共享三件东西：
1. 「**DB（`app_settings`） > 环境变量 > 内置默认**」三级取值 + **来源标注**
   （配置界面要如实展示每个字段的生效来源，见 `settings.js` 的「当前来源」徽标）；
2. 读 DB 配置的**容错**路径（读失败即回落下一级，绝不让调用链崩掉）；
3. OpenAI 兼容的公共约定（Bearer 头、`/models` 列表地址）。

抽到本模块是为了**避免两份实现随时间漂移** —— 项目戒律「同一事实只允许一处完整版」；
若各写一份，某天改了超时解析规则只会命中其中一处，另一处静默不同。

⚠️ 本模块**只装配置与 HTTP 公共部分，不含任何业务语义**：批次大小、向量维度、
prompt、图生文触发判据等一律留在各自模块。
⚠️ 除 `read_kv` 外均为**纯函数**、无状态；`read_kv` 只读不写。
"""
from __future__ import annotations

import ipaddress
import logging
from typing import Any, Optional
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AppSetting

logger = logging.getLogger("app.ingest.ai_service")

# ---- 配置来源标记 -----------------------------------------------------------
# 配置界面按它渲染「界面配置 / 环境变量 / 内置默认」徽标（`settings.js::_SRC_LABEL`）。
SRC_DB = "db"
SRC_ENV = "env"
SRC_DEFAULT = "default"


async def read_kv(db: Optional[AsyncSession], keys: list[str]) -> dict[str, str]:
    """从 `app_settings` 读一批键，返回 `{key: value}`。

    - `db` 为 None（无 DB 上下文，如 CLI / 单测）时返回空 dict ⇒ 走「环境变量 > 默认」。
    - ⚠️ 键**不存在**或值为 **NULL** 都表示「未覆盖」⇒ 回落下一级
      （NULL 语义见 `app/models/settings.py`）。
    - **读失败只告警并返回空 dict**，绝不抛 —— 读配置失败不应让上传/worker 链路崩掉。
    """
    if db is None:
        return {}
    try:
        result = await db.execute(
            select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(keys))
        )
        return {k: v for k, v in result.all() if v is not None}
    except Exception as e:  # noqa: BLE001  读配置失败不应让整个调用链崩掉
        logger.warning("读取 DB 配置失败，回落到环境变量/默认值：%s", e)
        return {}


def pick(rows: dict[str, str], db_key: str, env_value: str, default: Any) -> tuple[Any, str]:
    """三级取值，返回 `(值, 来源)`；来源取值见 `SRC_*`。

    优先级：DB（界面配置） > 环境变量（部署预置） > 内置默认。
    ⚠️ 环境变量按 `strip()` 后**非空**才算提供（空白串视为未设置）。
    """
    if db_key in rows:
        return rows[db_key], SRC_DB
    if (env_value or "").strip():
        return env_value.strip(), SRC_ENV
    return default, SRC_DEFAULT


def as_bool(raw: str, default: bool) -> bool:
    """宽松布尔解析：`1/true/yes/on/y` 为真（大小写不敏感）；空串回落默认值。"""
    v = (raw or "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on", "y")


def as_float(raw: str, default: float) -> float:
    """正浮点解析；非法或**非正数**（含 0）一律回落默认值。

    ⚠️ 「0 视为无效」是有意的：这些值都是超时/批量一类的**非零才有意义**的参数，
    若允许 0 会产出一个「永不超时」或「零批量」的可用性陷阱。
    """
    try:
        v = float((raw or "").strip())
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def as_int(raw: str, default: int) -> int:
    """正整型解析；非法或非正数一律回落默认值（理由同 `as_float`）。"""
    try:
        v = int((raw or "").strip())
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def build_headers(api_key: str) -> dict[str, str]:
    """OpenAI 兼容请求头。

    ⚠️ 本地服务（LM Studio / TEI）通常**无需** key ⇒ 此时**不带** `Authorization`
    头，而不是带一个空 Bearer —— 部分后端对空 Bearer 会返回 401。
    """
    h = {"Content-Type": "application/json"}
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


def models_url(api_base: str) -> str:
    """`/models` 绝对地址（配置界面「测试连接」据此列出服务可用模型，避免填错模型 id）。"""
    return api_base.rstrip("/") + "/models"


#: 明确算作「本机」的 host。其余一律视为"内容会离开本机"。
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def is_loopback(url: str) -> bool:
    """服务地址是否在**本机** —— 「数据是否离开本机」的**唯一判据**（2026-09-22）。

    **为什么需要它**：图生文 / VLM 转写 / 表格结构化**默认开启**后（2026-09-22 用户拍板），
    内容会被送到所配服务 ⇒ 只要服务**不在本机**，内容就离开了本机。
    设置页据此**如实展示**（而不是写一句静态免责声明 —— 那种提示既拦不住人、也说不清发到哪）。

    ⚠️ 判据是**地址的 host**，不是"看起来像不像内网"：
    - `127.0.0.0/8` / `localhost` / `::1` ⇒ **本机**（不出网卡）；
    - 局域网（`192.168.*` / `10.*`）与公网域名 ⇒ **一律 False**。
      局域网虽未出内网，但**已经离开本机** ⇒ 提示条如实区分，**不做"内网 = 安全"的暗示**。

    ⚠️ 空串 / 解析不出 host ⇒ 返回 **True**：此时没有远程目标，
    增强只会因连不上而走降级路径（写 `clean_note`），**不会把内容发到任何地方**。
    """
    raw = (url or "").strip()
    if not raw:
        return True
    host = urlparse(raw).hostname
    if not host:
        # 没写 scheme（如 `127.0.0.1:18080/v1`）⇒ urlparse 取不到 hostname，退一步手工切。
        host = raw.split("//")[-1].split("/")[0].rsplit(":", 1)[0]
    host = host.strip("[]").lower()
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:      # 域名 ⇒ 非本机（`localhost` 已在上面拦下）
        return False
