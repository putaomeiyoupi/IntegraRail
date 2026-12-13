"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：numbering

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import ORMModel
from datetime import datetime
from pydantic import BaseModel, Field
from typing import Optional

class NumberingTemplateRead(ORMModel):
    """编号/编码模板行（编号规则设置页，仅管理员 user:manage）。"""

    id: int
    template_key: str
    label: str
    prefix: str  # {PREFIX} 槽取值（系统内置键位，不随格式编辑）
    format: str
    sample: str = ""  # 当前格式的展示样例（numbering.sample_of 按今天渲染，如默认客户编码 C001）；编辑弹窗「示例」行用
    is_default: bool  # 出厂后从未被改动过（首登横幅「仍为默认」判定依据）
    updated_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class NumberingTemplateUpdate(BaseModel):
    """编辑某类编号格式（PUT /numbering-templates/{key}）。

    只允许改 format 字段；prefix/label/template_key 为系统内置键位不可改。
    校验（单行 + SO/SA 跨行可区分）在路由层执行，失败回 400 中文原因。
    """

    format: str = Field(min_length=1, max_length=120)


class NumberingTemplateAuditRead(ORMModel):
    """编号模板格式变更审计（审计查询中心 → 编号规则，仅管理员）。"""

    id: int
    template_key: str
    old_format: str
    new_format: str
    actor_id: int
    actor_name: Optional[str] = None  # 操作人 username（audits router 回填，仅展示不落库）
    created_at: Optional[datetime] = None
