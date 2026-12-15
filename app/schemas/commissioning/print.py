"""Pydantic 数据模型 —— 调试管理域 · 打印（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from ..common import ORMModel


class CommissioningPermissionAuditRead(ORMModel):
    """调试管理授权变更审计行（/audits/commissioning-permissions，仅管理员）。

    对齐 ContractPermissionAuditRead：actor/target 用户名与 node/stage 名由后端回填；
    目标已删除时对应 name=None（审计表不建 FK，历史可读）。

    ⚠️ **两个目标列互斥**（2026-09-29 补 `stage_id`）：节点级授权行只有 `node_id`、
    阶段级授权行只有 `stage_id`。前端按「哪列非空」渲染目标列。
    """
    id: int
    actor_id: int
    actor_name: Optional[str] = None          # 回填
    target_user_id: int
    target_user_name: Optional[str] = None    # 回填
    node_id: Optional[int] = None
    node_name: Optional[str] = None           # 回填（节点可能已删 → None）
    stage_id: Optional[int] = None
    stage_name: Optional[str] = None          # 回填（阶段可能已删 → None）
    access: Optional[str] = None              # 'read' | 'write'；clear_all 时可为 None
    action: Literal["grant", "revoke", "clear_all"]
    source: Optional[str] = None              # 'matrix' | 'api'
    created_at: Optional[datetime] = None


# ============================================================================
# 打印（2026-10-19，方案 docs/system_design_commissioning_print.md）
# ============================================================================
# ⚠️ 这里的载荷刻意**不含 HTML**：后端只出结构化数据，渲染在前端
#    （`frontend/js/commissioning_print.js`）。理由同合同打印：模板坐标/字号是前端概念，
#    后端一旦拼 HTML 就会把「版式」与「取数」绑死，改模板要改后端。

class PrintOptionsDevice(BaseModel):
    """打印工作台的设备行（只带打印要用的字段，不含 items 快照）。"""
    id: int
    code: str
    name: Optional[str] = None
    model: Optional[str] = None
    install_location: Optional[str] = None
    category_name: Optional[str] = None
    category_id: Optional[int] = None   # 🔴 打印页「系统树」按分类筛设备用（台账页同口径）
    template_id: Optional[int] = None
    template_name: Optional[str] = None
    project_node_id: int
    project_root_id: int
    is_active: bool = True
    is_void: bool = False
    item_count: int = 0
    record_count: int = 0


class PrintOptionsStage(BaseModel):
    """打印工作台的阶段项。`project_root_id` 用于按设备所属项目过滤阶段。"""
    id: int
    project_id: int
    name: str
    code: Optional[str] = None
    sort_order: int = 0
    is_active: bool = True


class PrintOptionsTemplate(BaseModel):
    id: int
    name: str
    form: str
    print_content: str
    is_default: bool = False
    has_config: bool = False


class PrintOptionsCategory(BaseModel):
    """打印工作台「系统树」节点（= 系统分类树节点）。

    与台账页 `CommissioningCategoryRead` 同构但更轻：只带渲染树与筛选必需的字段。
    ⚠️ `device_count` = 该节点**直接**挂载的设备数；`subtree_device_count` = 含所有后代。
    """
    id: int
    project_id: int
    parent_id: Optional[int] = None
    name: str
    sort_order: int = 0
    is_active: bool = True
    level: int = 1
    has_children: bool = False
    device_count: int = 0
    template_count: int = 0
    subtree_device_count: int = 0
    subtree_template_count: int = 0


class PrintOptionsCatTemplate(BaseModel):
    """挂在系统树分类下的设备调试模板（`category_id` 指向分类）。"""
    id: int
    category_id: Optional[int] = None
    name: str
    is_active: bool = True
    device_count: int = 0


class PrintOptionsOut(BaseModel):
    nodes: List[dict] = Field(default_factory=list)
    devices: List[PrintOptionsDevice] = Field(default_factory=list)
    stages: List[PrintOptionsStage] = Field(default_factory=list)
    templates: List[PrintOptionsTemplate] = Field(default_factory=list)
    # 🔴 打印页左栏「系统树」：分类树 + 其下挂载的调试模板（2026-10-21 用户需求）
    categories: List[PrintOptionsCategory] = Field(default_factory=list)
    cat_templates: List[PrintOptionsCatTemplate] = Field(default_factory=list)


class PrintPayloadIn(BaseModel):
    """取数入参。`merge` 只对 report 有意义；record 恒为 single。

    ⚠️ `signatories` / `extras` 不参与取数（纯打印期数据），故**不在此入参**；
       它们由前端渲染、随打印批次快照留存（见 §4.5 / §4.6）。

    🔴 2026-12-15（方案 v1.6.1 §7.6 要点 12/13）：**打印范围分两个入口**
    - `scope=current`（**默认**）：主入口，按**设备**出，只打该设备**当前件**；
      入参 = `device_ids` + `stage_ids`（与改造前逐字一致 ⇒ 前端三个现有调用点不传 `scope` 即旧行为）。
    - `scope=segments`：独立入口（换下件：实物码详情 → 调试段；设备详情 → 更换历史），
      按**装配段**出；入参 = `segment_ids`，**不传 `device_ids` / `stage_ids`**
      —— 阶段由后端按段所在设备所属项目解析（调用方手里那组阶段是「当前选中项目」的，
      历史件可能装在别的项目下，用它会 404「部分调试阶段不存在」）。
    两套同时给 ⇒ 422（**不静默取舍**）。
    ⚠️ `device_ids` / `stage_ids` 因此从「必填」改为「按 scope 必填」：
       原 `min_length=1` 会把「按段出」这张请求挡在 Pydantic 校验层（422），实现者无从下手。
    """
    mode: Literal["record", "report"] = "report"
    merge: Literal["single", "book", "matrix"] = "single"
    scope: Literal["current", "segments"] = "current"
    device_ids: List[int] = Field(default_factory=list, max_length=200)
    stage_ids: List[int] = Field(default_factory=list, max_length=10)
    segment_ids: List[int] = Field(default_factory=list, max_length=200)
    include_void: bool = False


class PrintItemOut(BaseModel):
    """报告口径的一行：该项**最后一次通过**的快照。"""
    item_no: int
    item_name: str
    standard: Optional[str] = None      # 模板 items[].standard（可空；无则不渲染该列）
    test_data: Optional[str] = None
    note: Optional[str] = None
    result: Literal["passed"] = "passed"
    performed_at: Optional[datetime] = None
    record_no: Optional[str] = None


class PrintRoundItemOut(BaseModel):
    item_no: int
    item_name: str
    standard: Optional[str] = None
    test_data: Optional[str] = None
    note: Optional[str] = None
    result: Literal["passed", "failed"]


class PrintRoundOut(BaseModel):
    record_no: str
    performed_at: Optional[datetime] = None
    performed_by_name: Optional[str] = None
    performer_name: Optional[str] = None
    result: Literal["passed", "failed"]
    summary: Optional[str] = None
    items: List[PrintRoundItemOut] = Field(default_factory=list)


class PrintDeviceOut(BaseModel):
    id: int
    code: str
    name: Optional[str] = None
    model: Optional[str] = None
    install_location: Optional[str] = None
    category_name: Optional[str] = None
    template_id: Optional[int] = None
    template_name: Optional[str] = None
    ok: bool = False
    missing_count: int = 0
    # 🔴 2026-12-15（§7.6 要点 10 / T33）：**页头项目名一律取段所在项目**。
    #   独立入口天然跨项目（一件实物返修后可能装到别的项目的设备上），
    #   前端原来的「当前选中节点名」在那种场景下会印成 B 项目的纸上写着 A 项目。
    #   故后端直接给出设备所属**项目根**名；主入口与它取值相同，不影响既有版面。
    project_name: Optional[str] = None
    # report 页「调试人员」= 该阶段最后一轮的提交人（record 模式用 rounds[].performed_by_name）
    performer_name: Optional[str] = None
    # report 用 items；record 用 rounds —— 二者按 mode 只填一个，避免把两套数据都传一遍
    items: List[PrintItemOut] = Field(default_factory=list)
    rounds: List[PrintRoundOut] = Field(default_factory=list)
    # ---- 实物码（2026-12-15，方案 v1.6.1 §7.6 要点 3）----
    # 一份凭证 = 一件实物 × 一个阶段。实物码**必印、不做开关** —— 凭证上少了实物码
    # 就等于没有凭证资格；物料与出厂序列号跟随同一行（拆开只会造出「有码没型号」的怪凭证）。
    # ⚠️ **全部可空**：存量设备（无装配段）、外部设备（无我方码）原样打，字段为 None，
    #    前端印「未绑定」/「外部设备」。
    asset_code: Optional[str] = None
    asset_material_code: Optional[str] = None
    asset_material_name: Optional[str] = None
    asset_vendor_serial: Optional[str] = None
    segment_id: Optional[int] = None
    segment_seq: Optional[int] = None        # 第几件（凭证编号后缀 S{n} 与页头「第 N 件」都用它）
    segment_total: Optional[int] = None      # 该设备共几件（「第 N 件 / 共 M 件」）
    segment_installed_at: Optional[datetime] = None
    segment_removed_at: Optional[datetime] = None       # 非空 = 已拆下（独立入口才会出现）
    segment_removed_reason: Optional[str] = None


class PrintGroupOut(BaseModel):
    """一组 = 一个 (template_id, stage_id)。矩阵一张表、合订一节的边界。"""
    template_id: Optional[int] = None
    template_name: Optional[str] = None
    stage_id: int
    stage_name: str
    stage_code: Optional[str] = None
    signature: str = ""                 # item_no:item_name 序列 MD5（前端校验同组一致性）
    devices: List[PrintDeviceOut] = Field(default_factory=list)


class PrintNotDoneOut(BaseModel):
    device_id: int
    device_code: str
    device_name: Optional[str] = None
    stage_id: int
    stage_name: str
    reason: Literal["no_record", "last_failed", "no_items", "missing_items"]
    detail: List[str] = Field(default_factory=list)   # 未通过/缺失项名（最多前 8 个）


class PrintStatsOut(BaseModel):
    device_count: int = 0
    stage_count: int = 0
    group_count: int = 0
    item_total: int = 0
    item_passed: int = 0
    record_count: int = 0


class PrintPayloadOut(BaseModel):
    mode: Literal["record", "report"]
    merge: Literal["single", "book", "matrix"]
    groups: List[PrintGroupOut] = Field(default_factory=list)
    not_done: List[PrintNotDoneOut] = Field(default_factory=list)
    stats: PrintStatsOut = Field(default_factory=PrintStatsOut)
    warnings: List[str] = Field(default_factory=list)
