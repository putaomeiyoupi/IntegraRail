"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：printing

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import ORMModel
from datetime import date, datetime
from pydantic import BaseModel, Field
from typing import List, Literal, Optional

# ------------------------- 打印模板（打印管理-模板编辑，2026-08-25） -------------------------
PRINT_FORM = Literal["supply", "purchase"]
PRINT_CONTENT = Literal[
    "order", "arrival", "transfer", "pricing_log", "collection", "payment", "qty_adjust"
]


class PrintTemplateCreate(BaseModel):
    """新建打印模板。config 为设计器导出的 JSON（zones/paper/style，不含底图）。"""
    form: PRINT_FORM
    print_content: PRINT_CONTENT
    name: str = Field(min_length=1, max_length=100)
    config: dict = Field(default_factory=dict)
    bg: Optional[str] = None  # 底图 base64 dataURL（data:image/png;base64,...），留空=无底图
    is_default: bool = False


class PrintTemplateUpdate(BaseModel):
    """更新打印模板。bg 传 dataURL 替换底图、传 "" 或 clear_bg=True 清空底图；不传则不动作。"""
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    config: Optional[dict] = None
    bg: Optional[str] = None
    clear_bg: bool = False
    is_default: Optional[bool] = None
    # 2026-12-28（走查 M-18）：停用/启用切换（停用同时清默认；已停用不可设为默认）
    is_active: Optional[bool] = None


class PrintTemplateRead(ORMModel):
    id: int
    form: str
    print_content: str
    name: str
    config: dict = Field(default_factory=dict)
    bg_key: Optional[str] = None
    is_default: bool = False
    is_active: bool = True
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # 底图下载地址 = storage.url_of() 的结果，即 **纯 `/uploads/{key}`**（后端不拼 query、也不带签）。
    # `?token=` 由**前端** `frontend/js/http.js::up()` 在渲染 <img>/<a> 时按需拼（媒体令牌方案 B）。
    # ⚠️ 2026-09-24 更正：本行原写「/uploads/{key}?token=」，与 `LocalDiskStorage.url_of()` 不符
    #    （它只返回 `/uploads/{storage_key}`）—— 当时排查 `R-0103`（二维码 401）时按这句注释
    #    误以为底图 URL 已自带 token、会撞出双 `?`，多绕了一圈。前端消费前别再按旧注释判断。
    bg_url: Optional[str] = None


# ------------------------- 打印二维码签名 / 打印日志（2026-08-26） -------------------------
class PrintQrSignRequest(BaseModel):
    """请求为某条单据生成签名二维码（同时落一条打印日志）。

    服务端权威组装 payload = 合同号|单号|打印账号|时间到秒|4位随机数，并对 payload 做
    HMAC-SHA256 截断签名——账号/时间/随机数均由服务端生成，前端无法伪造。

    ⚠️ 多记录合并套打（2026-09-28，`R-0163`）：新增 ``record_nos``（一次勾选多条）。
       - **按勾选顺序**提交 ⇒ 第 k 条 ↔ 模板的「第 k 组」；
       - 只给 ``record_no`` 时等价于 ``[record_no]``（向后兼容，旧前端不用改）；
       - 多条时 payload 第 2 段放**批次号**（`PB-…`），单条时仍放**单号** ⇒ 旧码形态与旧前端行为逐字不变。
    """
    form: PRINT_FORM
    contract_id: int
    print_content: PRINT_CONTENT
    record_no: Optional[str] = None  # 单号（SO-xxx/RC-xxx…）；数量调整等无单号内容可为空
    record_nos: Optional[List[str]] = None  # 多记录合并套打：一次提交多条（按勾选顺序）
    template_id: Optional[int] = None


class PrintQrSignResponse(BaseModel):
    qr_text: str      # payload|signature —— 完整二维码内容，渲染端直接拼 /api/qr?text=
    payload: str      # 合同号|单号（或批次号）|账号|时间|随机数
    signature: str    # HMAC 截断（hex）
    batch_no: Optional[str] = None  # 打印批次号（R-0163：单条打印也有）
    record_count: int = 0           # 本次打印含几条单据


class PrintQrVerifyRequest(BaseModel):
    qr_text: str  # 完整二维码内容（payload|signature）


class PrintQrVerifyResponse(BaseModel):
    valid: bool
    payload: Optional[str] = None  # 验签通过时返回 payload


class QrResolveResult(BaseModel):
    """扫码解析结果：**定位**（单据归属）+ **防伪**（打印签名）一次返回。

    供小程序扫纸质单据/标签上的二维码后直接跳转，替代「合同类型 → 合同 → 明细」
    三级级联导航。

    ``verified`` 是**三态**，前端必须区分：
      - ``None``：该码不携带签名（如 ``/api/qr/order/...`` 生成的普通 URL 码），未做验签；
      - ``True``：签名校验通过，是本源打印的真单；
      - ``False``：签名不匹配 —— 疑似伪造或内容被篡改，**前端必须拦截、不得跳转**。

    ``kind == "unknown"`` 表示码合法但唯一定位失败（批次号、合同号等非单据码），
    此时 ``message`` 说明原因，前端只提示不跳转。
    """

    kind: str  # shipment | transfer | signoff | unknown
    verified: Optional[bool] = None
    contract_type: Optional[str] = None  # supply | purchase
    contract_id: Optional[int] = None
    contract_no: Optional[str] = None
    record_id: Optional[int] = None
    record_no: Optional[str] = None
    item_id: Optional[int] = None
    material_code: Optional[str] = None
    item_name: Optional[str] = None
    qty: Optional[float] = None
    record_date: Optional[date] = None
    shipment_kind: Optional[str] = None  # order | arrive（仅 kind=shipment）
    message: Optional[str] = None


class PrintLogRead(ORMModel):
    id: int
    contract_type: str
    contract_id: int
    print_content: str
    record_no: Optional[str] = None
    template_id: Optional[int] = None
    qr_content: str
    batch_no: Optional[str] = None      # 打印批次号（R-0163；单条打印也有）
    record_count: Optional[int] = None  # 这一行日志代表几条单据（存量行 = 1）
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    creator: Optional[str] = None  # 打印人 username（fill_creator 解析，仅展示不落库）
