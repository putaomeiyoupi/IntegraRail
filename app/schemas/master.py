"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：master

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import ORMModel
from datetime import datetime
from pydantic import BaseModel, Field, field_validator
from typing import List, Literal, Optional


def norm_version_tag(v) -> Optional[str]:
    """版本标签的**唯一归一化口径**：去首尾空白 + 限长 20，空 → `None`。

    为什么要统一：`version_tag` 落库有两种空形态（NULL / ''）时，将来按 `IS NULL` 过滤会漏。
    导入路径早已是「trim 后 or None」，手工 create / update / copy 三处必须同口径。
    ⚠️ 用 `mode="before"` 调用：先归一化再走 `Field(max_length=20)` 校验，超长按导入的
    既有行为**截断**（silently truncate），不会在 schema 层 422 而另一条路 200。
    """
    if v is None:
        return None
    s = str(v).strip()[:20]
    return s or None

# ------------------------- 往来单位 / 物资 -------------------------
class CustomerCreate(BaseModel):
    # ⚠️ 无 code 字段（批 2 编码收编）：编码由后端按「客户编码」模板在锁内分配，
    #    客户端传 code 会被 Pydantic 静默忽略（extra='ignore' 双保险）。
    # max_length 与 models.Customer 的 String(N) 一一对齐：超长输入在校验层直接 422，
    # 不再穿透到 PG 抛 value too long（500）。改动仅收紧入参，不动库表。
    name: str = Field(max_length=150)
    contact: Optional[str] = Field(default=None, max_length=50)
    phone: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = Field(default=None, max_length=255)


class CustomerRead(ORMModel):
    id: int
    code: str
    name: str
    contact: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    # 0097（R-0232 / DEC-3）：停用标记。列表默认含停用行（前端标记），下拉取 active=1。
    is_active: bool = True


class SupplierCreate(BaseModel):
    # 与 CustomerCreate 同口径（无 code，后端按「供应商编码」模板分配）
    name: str = Field(max_length=150)
    contact: Optional[str] = Field(default=None, max_length=50)
    phone: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = Field(default=None, max_length=255)


class SupplierRead(ORMModel):
    id: int
    code: str
    name: str
    contact: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    is_active: bool = True  # 0097：同 CustomerRead.is_active


class CustomerUpdate(BaseModel):
    code: Optional[str] = Field(default=None, max_length=40)
    name: Optional[str] = Field(default=None, max_length=150)
    contact: Optional[str] = Field(default=None, max_length=50)
    phone: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = Field(default=None, max_length=255)


class SupplierUpdate(BaseModel):
    code: Optional[str] = Field(default=None, max_length=40)
    name: Optional[str] = Field(default=None, max_length=150)
    contact: Optional[str] = Field(default=None, max_length=50)
    phone: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = Field(default=None, max_length=255)


class MaterialRefPriceOut(BaseModel):
    """参考价刷新结果（R-0326）。**只读展示，不参与记账。**"""
    ref_price: Optional[float] = None
    ref_price_base: Optional[float] = None
    ref_price_at: Optional[datetime] = None
    tax_rate: Optional[float] = None
    tax_default: bool = True
    window_days: int = 90


class MaterialCreate(BaseModel):
    # ⚠️ 无 code 字段（批 2 编码收编）：编码由后端按「物资编码」模板在锁内分配。
    #    名称/型号规格/品牌/单位/类别由路由层做强校验（任一为空 → 400），与 Excel 导入硬校验口径一致。
    # photo_url / doc_url 由上传接口回填，**不在**本 schema 中，故此处无需 max_length=300
    name: str = Field(max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    brand: Optional[str] = Field(default=None, max_length=150)
    unit: str = Field(default="件", max_length=20)
    category: Optional[str] = Field(default=None, max_length=80)
    # 供需匹配 P1 / B1（迁移 0003）：版本标签（查重键第四维；不传=NULL 视为同一版本）。
    version_tag: Optional[str] = Field(default=None, max_length=20)
    # 整件计量标志（D1），BOM 折算按它取整；不传时默认 True。
    is_whole_unit: bool = True
    # 2026-12-02（R-0291 P1）：记账模式。serial = 一物一码，quantity = 数量记账（默认）。
    tracking_mode: Literal["serial", "quantity"] = "quantity"
    # 替代关系（旧码 → 新码）：新建时可选；被其它物资指向的一方将不可再启用。
    supersedes_material_id: Optional[int] = None
    # ⚠️ 2026-09-12：cate1~4 已移除（物资不再携带四级分类，见 models/master.py 的 Material 注释）。
    #    老客户端继续硬传会被 Pydantic 静默丢弃（extra='ignore'），不代表字段仍然有效。

    @field_validator("version_tag", mode="before")
    @classmethod
    def _norm_vtag(cls, v):
        return norm_version_tag(v)


class MaterialRead(ORMModel):
    id: int
    code: str
    name: str
    spec: Optional[str] = None
    brand: Optional[str] = None
    unit: str
    category: Optional[str] = None
    # ⚠️ 2026-09-12：物资的 cate1~4 已移除，不再随响应下发（见 models/master.py）。
    photo_url: Optional[str] = None
    doc_url: Optional[str] = None
    is_active: bool = True  # 0097：同 CustomerRead.is_active
    # 供需匹配 P1 / B1（迁移 0003）：版本三字段。is_whole_unit 有 server_default，历史行为 True。
    version_tag: Optional[str] = None
    supersedes_material_id: Optional[int] = None
    is_whole_unit: bool = True
    tracking_mode: str = "quantity"  # 历史行由 server_default 回填为 quantity
    # R-0291：是否成品（有 BOM）。前端「成品交付」列只对成品显示值，叶子物料显示「—」。
    has_bom: bool = False
    attachments: List["AttachmentRead"] = []
    # R-0326：参考价缓存（只读，不参与记账）
    ref_price: Optional[float] = None
    ref_price_base: Optional[float] = None
    ref_price_at: Optional[datetime] = None


class MaterialOptionOut(BaseModel):
    """物资下拉候选（`GET /materials/options`）—— **最小候选字段（11 个）**，刻意不含
    `attachments` / `photo_url` / `doc_url` / `category` 等大字段。

    为什么单独一个 schema 而不是复用 `MaterialRead`：合同/仓库/调试下拉每页 500 条，
    `MaterialRead` 的附件数组（每个附件 ~250–300 B）是 payload 的大头，而下拉根本不用它。
    `has_bom` / `bom_item_count` 由**一次聚合**随列表返回（杜绝逐条查 BOM 的 N+1）。
    `tracking_mode` 支撑仓库退货/调试模板区分「一物一码 / 数量物料」；
    `is_active` 支撑 `include_inactive=1` 时对停用物资做灰标（默认只回启用行）。
    """
    id: int
    code: str
    name: str
    spec: Optional[str] = None
    unit: str
    version_tag: Optional[str] = None
    is_whole_unit: bool = True
    has_bom: bool = False
    bom_item_count: int = 0
    tracking_mode: str = "quantity"
    is_active: bool = True


class MaterialCopyIn(BaseModel):
    """「复制为新编码（含 BOM）」入参（P1 / B3a）。

    `code` 必填（新码）；其余可选：不传则**继承源物资**。
    查重口径与新建一致（名称+型号规格+品牌+版本），故通常要同时给新的 `version_tag`，
    否则会与源物资撞四元组 → 400（文案会提示改版本或名称，而不是静默复制出重复物资）。
    """
    # 2026-12-28（走查 M-03 ①）：可省略 —— 不传=系统按编号规则自动分配；传了仍兼容（校验+去重）
    code: Optional[str] = Field(default=None, max_length=40)
    version_tag: Optional[str] = Field(default=None, max_length=20)
    name: Optional[str] = Field(default=None, max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    brand: Optional[str] = Field(default=None, max_length=150)
    unit: Optional[str] = Field(default=None, max_length=20)
    is_whole_unit: Optional[bool] = None
    tracking_mode: Optional[Literal["serial", "quantity"]] = None
    # 默认把源物资停用：复制新码的本意就是「旧码退役、新码接管」（方案 §1.3 L2）。
    # 2026-12-28（走查 M-03 ②）：默认**不停用**源物资（仍可由调用方显式传 true）；此前默认 True 会让
    # 复制新码顺手把源码停用 —— 而停用物资在仓库作业里会被拦（入库/出库/调拨候选或过账）。
    deactivate_source: bool = False

    @field_validator("version_tag", mode="before")
    @classmethod
    def _norm_vtag(cls, v):
        return norm_version_tag(v)


class AttachmentRefOwner(BaseModel):
    """聚合视图里的一条「引用归属」：哪条 attachments 行、属于哪个业务对象（R-0285）。"""

    attachment_id: int
    owner_type: str
    owner_id: int
    #: 业务侧名称（调试指南 = 设备编号 + 名称；其它桶暂缺省）
    label: Optional[str] = None


class AttachmentRead(ORMModel):
    """单个附件的响应模型；url 由端点基于 storage_key 计算（/uploads/{storage_key}）。"""
    id: int
    owner_type: str
    owner_id: int
    category: Optional[str] = None
    storage_key: str
    original_name: Optional[str] = None
    mime_type: Optional[str] = None
    size: Optional[int] = None
    url: str
    created_at: datetime
    # 资料库标签（多对多）：附件所属标签 id 列表；非资料库附件为空数组。
    tags: List[int] = Field(default_factory=list)
    # D-18 资料库元数据：标题/描述（仅资料库桶有值）+ 上传人（created_by 对应
    # username 仅展示不落库；历史行 / 未注入端点为 None）。
    title: Optional[str] = None
    description: Optional[str] = None
    created_by: Optional[int] = None
    creator: Optional[str] = None  # 上传人账号（created_by 对应 username，仅展示，不落库）
    # 清洗管线状态镜像（step 4/5）：`pending` / `processing` / `done` / `failed` / `skipped`。
    # 2026-09-18 新增 —— 「清洗状态」页靠它展示状态并决定是否给「重新清洗」入口。
    # ⚠️ `skipped` 是**终态**（`_mark_skipped` 不重试），能力增强后需人工触发重跑。
    clean_status: str = "pending"
    clean_error: Optional[str] = None
    #: **非致命降级说明**（2026-09-19 T2）：清洗**成功**但过程中发生降级时的说明
    #: （目前唯一来源 = VLM 转写失败/超时/判废 ⇒ 该页回落 OCR 原文）。
    #: ⚠️ 与 `clean_error` **严格分开**：后者是"清洗**失败**原因"，二者可同时为 None/非 None 的语义不同。
    clean_note: Optional[str] = None
    #: **是否发生了清洗降级**（2026-09-21 D3）—— 由后端 `notes.is_degraded` 判定后下发，
    #: 前端**只读、不得用 `clean_status`/`clean_note` 自行复推**（判据单一真源，同 D27）。
    #: ⚠️ 与 `clean_status` **正交**：降级时前者仍是 `done` ⇒ 列表/抽屉要单独出角标，
    #: 否则「任务成功」与「内容降级」在界面上完全无法区分。
    degraded: bool = False
    #: **同内容引用聚合**（R-0285 / 2026-11-20）：同一 `storage_key`（内容寻址）可能对应多条
    #: `attachments` 行——每个业务归属一条（如一份调试指南挂 N 台设备，物理只存 1 份）。
    #: `/attachments/archive` 按 `storage_key` 聚合展示：`ref_count` = **本视图（经过滤后）**
    #: 该内容的引用行数；`ref_owners` = 至多 `REF_OWNERS_CAP` 条归属，超出时
    #: `ref_owners_truncated=True`（前端显示「等 N 处」）。
    #: ⚠️ 非聚合端点（`/attachments`、`/pool`）保持默认 1 / 空数组，前端据此判断是否渲染聚合态。
    ref_count: int = 1
    ref_owners: List[AttachmentRefOwner] = Field(default_factory=list)
    ref_owners_truncated: bool = False
    #: F6-07：归档列表（/attachments/archive）按行回填「当前账号可否编辑该附件（改标签/移出归档）」；
    #: 其它端点不填（None）。前端据此隐藏/禁用写入口，避免提交才 403。
    can_edit: Optional[bool] = None


class AttachmentBindIn(BaseModel):
    """「一次绑定多台」请求（2026-10-23：调试指南同内容复用）。

    把**已存在的附件行**复制绑定到多个 owner（owner_id 各不同），**不重新上传字节**：

    - 物理文件按内容寻址本来就是共享的（`D25`）⇒ 绑定只是**多一条 `attachments` 行**；
    - 已清洗完成的源 ⇒ 新行**直接继承清洗结果**（正文快照 + 清洗块 + 向量），
      **不再进清洗队列** —— 这就是用户要的「第二次其实不用再处理一遍」。

    ⚠️ `owner_type` 现只允许 `commissioning_guide`：本端点是**调试指南**专用通道，
    不对其它业务桶开放（避免"复制附件行"变成绕过各业务上传校验的通用后门）。
    """

    source_attachment_id: int = Field(description="被复用的源附件 id")
    owner_type: str = Field(default="commissioning_guide", description="目标业务类型（现仅支持 commissioning_guide）")
    owner_ids: List[int] = Field(default_factory=list, description="要绑定到的 owner id 列表（设备 id）")
    category: Optional[str] = Field(default=None, max_length=20, description="业务侧分类（仅前端分组用）")


class AttachmentRecleanBatchIn(BaseModel):
    """批量重新清洗请求（2026-09-18 新增，「清洗状态」页用）。

    ``ids`` 由端点在服务端**去重并保序**；单次上限也在端点校验（防一次点爆队列，
    也防前端误传超大数组）。
    """

    ids: List[int] = Field(default_factory=list, description="要重新清洗的附件 id 列表")


class AttachmentRecleanBatchOut(BaseModel):
    """批量重新清洗结果 —— **部分成功**语义。

    ⚠️ 一条无权 / 不存在 / 已在队列**都不会**让整批失败：否则前端「全选」只要碰到
    一个无权限文件就整批报废，用户被迫手工逐条排查。
    调用方按四组分别提示即可（例：「成功 3 · 已在队列 1 · 无权 1」）。
    """

    ok: List[int] = Field(default_factory=list, description="已重新入队（会开始清洗）")
    already_active: List[int] = Field(
        default_factory=list, description="已有活跃任务，本次未重复入队（幂等命中）"
    )
    forbidden: List[int] = Field(default_factory=list, description="无写权限，已跳过")
    not_found: List[int] = Field(default_factory=list, description="附件不存在，已跳过")


class AttachmentUpdate(BaseModel):
    """更新附件元数据（D-18）：tags 整体替换（既有语义，None=不动标签）；
    title/description 仅资料库桶（library/project）可写，空串按 NULL 落库。"""
    tags: Optional[List[int]] = None
    title: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = None


class AttachmentTagsUpdate(BaseModel):
    """更新附件标签（整体替换，资料库场景）。tags 为标签 id 列表。"""
    tags: List[int] = Field(default_factory=list)


class MaterialUpdate(BaseModel):
    code: Optional[str] = Field(default=None, max_length=40)
    name: Optional[str] = Field(default=None, max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    brand: Optional[str] = Field(default=None, max_length=150)
    unit: Optional[str] = Field(default=None, max_length=20)
    category: Optional[str] = Field(default=None, max_length=80)
    # 供需匹配 P1 / B1（迁移 0003）：三字段均为 Optional，保持 PATCH 语义
    # （`model_dump(exclude_unset=True)`：未传的键不会进更新集，也不会把库值清空）。
    version_tag: Optional[str] = Field(default=None, max_length=20)
    supersedes_material_id: Optional[int] = None
    is_whole_unit: Optional[bool] = None
    # 2026-12-02（R-0291 P1）：记账模式。切换受服务端守卫（有库存不能切 serial）。
    tracking_mode: Optional[Literal["serial", "quantity"]] = None
    # ⚠️ 2026-09-12：cate1~4 已移除（与 MaterialCreate 同理）。

    @field_validator("version_tag", mode="before")
    @classmethod
    def _norm_vtag(cls, v):
        # 传 "" / 纯空格 = 「清空版本」⇒ None（落库不出现 '' 形态）
        return norm_version_tag(v)


# ------------------------- 物资分类主数据（四级，合同级隔离） -------------------------
class CategoryCreate(BaseModel):
    contract_id: int               # 所属供货合同（2026-09-01 下沉为合同级）
    name: str = Field(max_length=80)
    # 2026-09-01 树形化：父分类 id，NULL=一级；level 由父级推导（1~4），不再由前端指定。
    # 单亲约束（每个下级有且只有一个上级）由 parent_id 结构天然满足。
    parent_id: Optional[int] = None


class CategoryUpdate(BaseModel):
    name: str = Field(max_length=80)


class CategoryRead(ORMModel):
    id: int
    contract_id: int
    parent_id: Optional[int] = None   # 树形化后新增：父分类 id（NULL=顶级）
    level: int
    name: str


class MaterialImportLogItem(BaseModel):
    """导入逐行明细日志。"""
    row: int                       # Excel 行号（含表头，从 1 开始）
    name: Optional[str] = None
    spec: Optional[str] = None
    brand: Optional[str] = None
    action: str                    # created / duplicate / failed
    code: Optional[str] = None     # 仅新增（created）时回填系统分配的编码
    reason: Optional[str] = None


class MaterialImportResult(BaseModel):
    """Excel 导入结果汇总 + 详细日志（批 2：failed 行级 + 结果文件回写）。"""
    total: int                     # 参与处理的数据行数（不含表头；整行全空静默忽略不计）
    created: int                   # 成功新增
    duplicates: int                # 因 名称+型号规格+品牌+版本 四元组重复被排除
    failed: int                    # 名称/型号规格/品牌任一缺失（行级失败，不连坐整批）
    log: List[MaterialImportLogItem]
    result_file_url: Optional[str] = None   # 结果文件（原文件追加「导入结果/分配编码」两列），/uploads 鉴权
    warnings: List[str] = []                # 非致命提示（如检测到编码列已忽略）
