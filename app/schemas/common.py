"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：common

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
"""Pydantic 数据模型（请求/响应校验与序列化）。"""
from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..security import MAX_PASSWORD_BYTES, validate_password_policy


# 密码最短长度（新建用户 / 管理员重置 / 本人改密 三处共用同一口径）
MIN_PASSWORD_LENGTH = 8

# 口令策略（审计 P2-#10）：长度上限按 **字节** 而非字符计数（bcrypt 的 72 是字节上限，
# 全中文口令 24 个字符就顶到 72 字节了），故这一条只能写成 validator，不能用 Field(max_length)。
# 三处「设置口令」的字段共用同一个校验：建号 / 管理员重置 / 本人改密。
_PASSWORD_POLICY_HELP = (
    f"密码长度 8~{MAX_PASSWORD_BYTES} 字节（UTF-8；中文等非 ASCII 字符按 3 字节计），"
    f"且不得为常见弱口令。"
)


def _check_password_policy(value: str) -> str:
    """口令策略统一入口（三处共用）。

    ⚠️ 必须用 mode="after"（Pydantic 默认）：``min_length`` 失败时 Pydantic 会跳过
    字段级 after-validator，因此「太短」与「太长」不会叠加成两条互相矛盾的报错。
    """
    validate_password_policy(value)  # 不合规 → ValueError → 422（message 原样给前端）
    return value

# ------------------------- 数值上限（与 DB NUMERIC 精度严格对齐） -------------------------
# 超出这些上限的入参会在 PG 侧抛 numeric field overflow（500），因此在 schema 层前置拦截为 422。
MAX_QTY = 9999999999.9999      # NUMERIC(14, 4) —— 数量类（planned/delivered/arrived/matched...）
MAX_AMOUNT = 999999999999.99   # NUMERIC(14, 2) —— 金额与单价类（amount/price/paid/received...）
MAX_TAX_RATE = 99.9999         # NUMERIC(6, 4)  —— 税率

# 合同状态枚举（与 models.CONTRACT_STATUSES 严格同步；DB 侧另有 CHECK 兜底，双层防护防漂移）
CONTRACT_STATUS = Literal["draft", "active", "completed", "closed"]


# ------------------------- 通用配置 -------------------------
class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ------------------------- 单据作废请求（0104 / R-0247） -------------------------
class VoidRequest(BaseModel):
    """8 个作废端点共用的请求体。

    **原因必填**：作废不可恢复（B3），半年后必须能解释「这张单为什么不算数」——
    这正是方案 P2-6 对作废簿的原始要求（哪些号 / 原因 / 谁 / 何时）里 R-0243 漏掉的两项。
    不给默认值、不做「留空即通过」：留空等于没记，而没记的原因事后补不回来。
    """

    reason: str = Field(min_length=1, max_length=200, description="作废原因（1~200 字）")

    @field_validator("reason")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        """全空白也算空 —— `min_length=1` 挡不住 `"   "`，而空白原因与不填等价。"""
        v = (v or "").strip()
        if not v:
            raise ValueError("作废原因不能为空")
        return v
