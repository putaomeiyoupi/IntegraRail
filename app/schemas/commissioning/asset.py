"""调试管理 · 实物码装配（件级装配段、候选、资产页调试历史）

对应方案 `docs/PLAN_asset_commissioning_2026-12-14.md` v1.6.1：
§3.2（装配段）、§6.2（候选）、§6.3/§6.3b（装配 / 拆下）、§6.5（资产详情调试段）。

⚠️ 命名口径（别改成同义词）：
- **装配段**（segment）= 某个设备位置装过某一件实物的一段历史（`commissioning_device_assets` 一行）；
- **当前件** = 该设备 **`seq` 最大**的那一段 —— `removed_at` 为空只表示「还没拆下」，
  设备作废会关闭最后一段、但它仍是这台设备的当前件；
- **换装** = 拆下 + 装新件两次动作，接口层没有 `/asset/swap`。
"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from ..common import ORMModel


# ------------------------------ 装配段 ------------------------------
class DeviceAssetRead(ORMModel):
    """一段装配（一件实物在某台设备上的一次在装）。"""
    id: int
    device_id: int
    asset_id: int
    seq: int = 1                              # 该设备第几件（从 1 起）
    installed_at: Optional[datetime] = None
    installed_by: Optional[int] = None
    installed_by_name: Optional[str] = None   # 回填
    removed_at: Optional[datetime] = None     # 空 = 还没拆下（**不等于**「不是当前件」）
    removed_by: Optional[int] = None
    removed_by_name: Optional[str] = None     # 回填
    remove_reason: Optional[str] = None       # 拆下原因（必填项；作废设备时系统写「设备作废」）
    note: Optional[str] = None
    # ---- 实物快照（回填，不落本表：实物码是 authoritative，段只存 asset_id）----
    asset_code: Optional[str] = None
    material_id: Optional[int] = None
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    vendor_serial: Optional[str] = None
    is_current: bool = False                  # = 该设备 seq 最大的那一段
    is_open: bool = False                     # = removed_at 为空（还在装着）


class DeviceAssetHistoryOut(BaseModel):
    """设备详情「更换历史」（§7.4）：段按 `seq` 升序，第 1 件在最上面。"""
    device_id: int
    device_code: Optional[str] = None
    asset_external: bool = False              # 非自采（无我方码）—— 与「未装」是两件事
    segment_count: int = 0
    segments: List[DeviceAssetRead] = Field(default_factory=list)


class AssetBindIn(BaseModel):
    """装配 / 标记外部（§6.3）。三语义按字段组合判，顺序见端点：

    - `asset_code` 有值 ⇒ 装配（建段）；
    - `asset_code=None` + `external=true` ⇒ 只置 `asset_external=true`（不建段）；
    - `asset_code=None` + `external=false` ⇒ 只**清除**「非自采」标记（不建段）。
    """
    asset_code: Optional[str] = Field(default=None, max_length=32)
    external: bool = False
    # 为什么用了与模板物料不符的码：落该段 `note`（**不写审计表**，§5.6）。
    # 非必填 —— 初筛不拦，强制填只会在现场制造无意义摩擦（§4.2）。
    override_reason: Optional[str] = Field(default=None, max_length=500)


class AssetDetachIn(BaseModel):
    """拆下（§6.3b）：`reason` **必填** ≥4 字，写 `remove_reason`。

    这条闸取代了原「换装原因」闸 —— 「为什么换」和「为什么拆」本就是同一个原因。
    ⚠️ 刻意**不给默认值**、不做「不填就写空」：拆下原因是留痕的全部价值所在。
    """
    reason: str = Field(min_length=4, max_length=500)
    note: Optional[str] = Field(default=None, max_length=500)


class AssetBindOut(BaseModel):
    device: "DeviceReadLite"
    segment: Optional[DeviceAssetRead] = None       # 装配返回新段；拆下返回刚关闭的段
    changed: bool = True                            # false = 幂等命中（同一码重复装）


class DeviceReadLite(BaseModel):
    """装配/拆下响应用的设备摘要（**不复用** DeviceRead：那一份带 items 快照，几个字段就够）。

    字段与 `DeviceRead.asset_summary` 一致，前端拿它原地刷新台账那一行。
    """
    id: int
    code: str
    name: Optional[str] = None
    model: Optional[str] = None          # 2026-12-16（R-0416）：绑定实物码时来自物料规格
    status: str = "pending"
    serial_no: Optional[str] = None
    asset_external: bool = False
    asset_summary: Optional["AssetSummaryRead"] = None


class AssetSummaryRead(BaseModel):
    """设备台账「实物码」列的数据源（§7.4：当前件 / 外部 / 未装 三态）。"""
    asset_id: Optional[int] = None
    asset_code: Optional[str] = None            # 当前件；None + asset_external=false = 未装
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    vendor_serial: Optional[str] = None
    segment_id: Optional[int] = None
    segment_seq: Optional[int] = None           # 第几件（>1 时台账加「第 N 件」小标）
    segment_count: int = 0                      # 共几件（= 有历史件可打的前提，§7.6 T34）
    installed_at: Optional[datetime] = None


# ------------------------------ 候选 ------------------------------
class AssetCandidateItem(BaseModel):
    """候选行（§6.2）。字段最小化：**不返回**成本、合同金额、客户联系方式。"""
    asset_id: int
    asset_code: str
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    vendor_serial: Optional[str] = None
    project_node_id: Optional[int] = None
    project_node_name: Optional[str] = None
    status: str
    installed_device_id: Optional[int] = None
    installed_device_code: Optional[str] = None
    # 2026-12-16：删 `contract_same`（「合同一致/不一致」）—— 项目根可不挂合同、一项目可多合同，
    #    比较没有可靠语义（项目根没合同时恒 False 误报「不一致」）。改为**纯展示**资产自身的
    #    当前归属合同信息（`contract_id` → 合同号/外部编号/甲方名称），不做任何判断；无合同为 None。
    contract_no: Optional[str] = None
    contract_external_no: Optional[str] = None
    contract_customer_name: Optional[str] = None
    material_match: bool = False      # ∈ 模板适用物料的替代链闭包（仅排序 + 打标）
    material_mismatch_reason: Optional[str] = None   # 「该码属于物料 PMP-001，本模板适用 PMP-002」
    source: Literal["project_out", "transfer"] = "project_out"  # transfer = H1b 兜底（按合同归属）
    blockers: List[str] = Field(default_factory=list)  # 空 = 可装；规则只在后端一处


class AssetCandidateExcluded(BaseModel):
    """被剔除的行数分布 —— 没有它，使用者只会得到「我的码不见了」这一种体感（§4.2）。"""
    other_device: int = 0      # 已被其它设备在装
    out_of_project: int = 0    # 已交付、但领用去向不在本项目（且不满足按合同兜底）
    status: int = 0            # 去向在本项目、但状态不是「已交付」（含在库件）
    out_of_acl: int = 0        # 同项目兄弟子树、当前账号无读权（§8.4）


class AssetCandidateStats(BaseModel):
    project_total: int = 0     # 领用去向在本项目内的资产总数（含未交付）——「项目内共 N 件」
    candidate: int = 0         # 本次可装（未被占用、有读权）——「可装 M 件」
    occupied: int = 0          # 已被其它设备占用 ——「已被其它设备占用 K 件」
    material_match: int = 0    # 物料命中模板适用清单的件数
    excluded: AssetCandidateExcluded = Field(default_factory=AssetCandidateExcluded)


class AssetCandidateList(BaseModel):
    items: List[AssetCandidateItem] = Field(default_factory=list)
    stats: AssetCandidateStats = Field(default_factory=AssetCandidateStats)


# ------------------------------ 资产页调试历史（§6.5）------------------------------
class AssetCommissioningRecordRead(BaseModel):
    record_id: int
    record_no: str
    stage_name: Optional[str] = None
    performed_at: Optional[datetime] = None
    performed_by_name: Optional[str] = None
    performer_name: Optional[str] = None
    result: str
    items_passed: int = 0
    items_total: int = 0


class AssetCommissioningDeviceRead(BaseModel):
    device_id: int
    device_code: str
    device_name: Optional[str] = None
    project_node_name: Optional[str] = None
    status: str = "pending"
    is_void: bool = False
    voided_at: Optional[datetime] = None


class AssetCommissioningSegmentRead(BaseModel):
    """一段 = 这件实物在这台设备上的一次在装（§6.5「按装配段分组」）。"""
    segment_id: int
    seq: int                                    # 该设备第几件
    installed_at: Optional[datetime] = None
    installed_by_name: Optional[str] = None
    removed_at: Optional[datetime] = None       # 空 = 当前在装
    removed_by_name: Optional[str] = None
    remove_reason: Optional[str] = None
    device: AssetCommissioningDeviceRead
    records: List[AssetCommissioningRecordRead] = Field(default_factory=list)


class AssetCommissioningRead(BaseModel):
    """资产详情的 `commissioning` 段。

    ⚠️ **`null` vs `{segments: []}` 是有意的**（§8.6）：无权限 ⇒ `null`，
    有权限但该码无调试记录 ⇒ 空数组。无权限者无法区分「无记录」与「无权」，
    因此不泄露「该实物是否被调试过」。
    """
    segments: List[AssetCommissioningSegmentRead] = Field(default_factory=list)


AssetBindOut.model_rebuild()
DeviceReadLite.model_rebuild()
