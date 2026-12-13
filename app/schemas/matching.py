"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：matching

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import MAX_AMOUNT, ORMModel
from datetime import datetime
from pydantic import BaseModel, Field
from typing import Optional

# ------------------------- 资金匹配（供需匹配 schema 已随 P2d-2 删除） -------------------------
class PaymentMatchCreate(BaseModel):
    collection_id: int
    payment_id: int
    matched_amount: float = Field(ge=0, le=MAX_AMOUNT)
    note: Optional[str] = None


class PaymentMatchRead(ORMModel):
    id: int
    collection_id: int
    payment_id: int
    matched_amount: float
    note: Optional[str] = None
    created_by: int
    created_at: Optional[datetime] = None


# ------------------------- 简易列表项（看板用） -------------------------
class TraceNode(BaseModel):
    type: str
    id: int
    label: str
    qty: Optional[float] = None
    amount: Optional[float] = None
    date: Optional[str] = None
