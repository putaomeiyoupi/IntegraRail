"""Pydantic 数据模型 —— 调试管理域 · 设备（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field

from ..common import ORMModel
from .asset import AssetSummaryRead


class DeviceCreate(BaseModel):
    """手工建档（v2.6 评审 §3.1 A3 follow-up）：补 Pydantic 校验。

    与 `DeviceBatchIn` 的区别：本端点用于「手工单条建档」（运维/补录场景）；
    `code` 在 (project_node_id, category_id) 下唯一，由前端填入；模板与编号规则
    不在本端点（模板留空、流水起始/前缀等参数均不适用，批量生成走 `/devices/batch`）。
    字段名 `project_node_id` 与前端手工建档弹窗 `submitManual()` 完全对齐（v2.6）。
    """
    project_node_id: int = Field(gt=0)
    category_id: int = Field(gt=0)
    code: str = Field(min_length=1, max_length=100)
    name: Optional[str] = Field(default=None, max_length=200)
    model: Optional[str] = Field(default=None, max_length=100)
    serial_no: Optional[str] = Field(default=None, max_length=100)
    install_location: Optional[str] = Field(default=None, max_length=200)
    location_id: Optional[int] = None  # 安装位置树节点（2026-12-16；与 install_location 二选一，给了位置即清文本）
    remark: Optional[str] = Field(default=None, max_length=2000)


class DeviceBatchIn(BaseModel):
    """批量生成：模板 + 编号/命名规则 → count 台设备（code 生成时填好）。

    v2.5 起模板不再存 no_prefix/no_start/no_length/device_name_pattern——
    以下均为**纯生成入参**（弹窗必填/可填，无模板回退）：
    - no_prefix：编号固定前缀（必填，空 → 422）；
    - no_start：流水起始数字（缺省 1，可为 0）；
    - no_length：流水宽度补零位数（可空 = 自然递增不补零）；
    - device_name_pattern：设备名称规则，可含 {SEQ}/{NO}（可空 = 设备名留空手填）。

    🔴 2026-10-10（使用者指正）：**安装位置不再由模板持有**，改为此处的**生成入参**。
    判据同「测试数据」：**位置是设备属性**（每台设备装在哪儿不同，且装好后固定），
    模板是配置 —— 让模板提供一个"默认位置"只会让批量生成时**静默**给所有设备填同一个位置，
    而那些位置多半是错的（同一批设备不会装在同一个点）。
    ⚠️ 与「编号规则」同类：都属于「生成时按次给」的值，不是模板的固有属性。
    """
    node_id: int          # 项目树叶子
    category_id: int      # 同项目分类树叶子
    template_id: int
    count: int = Field(ge=1, le=500)
    no_prefix: Optional[str] = Field(default=None, max_length=50)   # 必填（空 → 422）
    no_start: Optional[int] = Field(default=None, ge=0)             # 缺省 1
    no_length: Optional[int] = Field(default=None, ge=1, le=12)     # 补零位数，可空
    device_name_pattern: Optional[str] = Field(default=None, max_length=200)  # 名称规则 {SEQ}/{NO}
    install_location: Optional[str] = Field(default=None, max_length=200)    # 安装位置（可空 = 留空手填）


class DeviceUpdate(BaseModel):
    """改台账（code/status/宿主不可直接改；冻结迁移走 relocate，重开调试走 reopen）。

    🔴 `is_active` 对**已作废**设备无效（作废后启停不可达，见 `void_device` 的不变式）：
    作废设备的启停只能先「恢复在册」。服务端会拦下直调并报 400。
    """
    name: Optional[str] = Field(default=None, max_length=200)
    model: Optional[str] = Field(default=None, max_length=100)
    serial_no: Optional[str] = Field(default=None, max_length=100)
    install_location: Optional[str] = Field(default=None, max_length=200)
    # 安装位置树节点（2026-12-16）：三态（靠 model_fields_set）—— 不传=不改；传 null=清除（连旧文本一并清）；传 id=绑定。
    location_id: Optional[int] = None
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class DeviceVoidIn(BaseModel):
    """**作废**一台设备的入参（2026-10-10）。

    🔴 `reason` **必填**（`min_length=1`，Pydantic 直接 422）—— 无原因作废等于给了
    「静默藏数据」的口子，而审计恰恰要求可解释。
    ⚠️ 刻意**不给** `is_active` 入参：作废**必然**置停用（不变式），不接受「作废但启用」。
    """
    reason: str = Field(min_length=1, max_length=2000)


class DeviceUnvoidIn(BaseModel):
    """**恢复在册**的入参。

    🔴 `note` **必填**：恢复是**重新把设备放回统计口径**的操作（基数会变大），
    必须留下「为什么当初作废、现在又回来」的说明，与作废原因对称。
    ⚠️ 恢复后 `is_active=False`（停用）—— 需人**再明确启用一次**。
    """
    note: str = Field(min_length=1, max_length=2000)


class DeviceRelocateIn(BaseModel):
    """冻结设备迁移：改宿主（至少一项）。迁移成功自动解冻。"""
    device_ids: List[int] = Field(min_length=1, max_length=200)
    target_node_id: Optional[int] = None      # 目标项目树叶子
    target_category_id: Optional[int] = None  # 目标分类树叶子（须与 target_node_id 同项目）
    # 业务校验：两者至少给一项；均给时两者须同属一个项目。


class DeviceRead(ORMModel):
    id: int
    project_node_id: int
    category_id: int
    template_id: Optional[int] = None
    code: str
    name: Optional[str] = None
    model: Optional[str] = None
    serial_no: Optional[str] = None
    install_location: Optional[str] = None   # 已绑定位置树时 = 位置全路径（后端实时派生）；否则 = 旧文本
    location_id: Optional[int] = None       # 安装位置树节点（2026-12-16；null=未绑定）
    items: list = Field(default_factory=list)      # 调试项快照（生成时复制模板 items，与模板解耦）
    preconditions: list = Field(default_factory=list)  # 前置条件快照（v2.4：生成时复制模板 preconditions）
    status: str = "pending"        # pending | passed | failed
    frozen_node: bool = False      # 冻结源=项目树维度（宿主项目节点已加子层；v2.3 唯一冻结维度）
    # ⚠️ 原 `frozen_cat` 已于 2026-11-09 删除（列随迁移 `0002` 一并删）：
    #    分类维度冻结自 v2.3 起恒 false，前端只显示不判断、业务层只写不读。
    is_frozen: bool = False        # 汇总位 = frozen_node
    frozen_at: Optional[datetime] = None
    is_active: bool = True
    remark: Optional[str] = None
    template_name: Optional[str] = None   # 便捷回填
    node_name: Optional[str] = None       # 宿主项目节点名（含路径? 只存本级，前端树上下文有）
    category_name: Optional[str] = None
    latest_result: Optional[str] = None   # 最近一次调试结果（与 status 一致）
    # ---- 作废位（2026-10-10）：与 `is_active` **正交**，不是三态一列 ----
    # `is_void=True ⇒ is_active=False`（不变式由业务层守，见 routers 的 void_device）
    is_void: bool = False
    void_reason: Optional[str] = None    # 作废原因（作废时必填）
    voided_at: Optional[datetime] = None
    # 🔴 2026-10-10：该设备的**调试记录条数**（删除可行性的**唯一真源**）。
    # ⚠️ 前端过去拿 `status === 'pending'` 当「可删」判据，与 `delete_device` 的真守卫
    #    （`commissioning_records` 是否有行）**不是同一个真源** ⇒ 契约漂移：
    #    「重开调试」把阶段状态由 passed 改回 pending 后，`_recompute_device_status`
    #    返回 pending 而记录仍在 ⇒ 前端放出删除按钮 → 点击被后端 400 拒。
    #    改为前端按本字段判，与后端同源。
    # ⚠️ 仅 `GET /devices`（列表）填充；单设备其它读路径可能为 0 ⇒ 前端判据须写成
    #    `record_count > 0 ⇒ 不可删`，即**缺字段时从宽**（不误锁删除），
    #    且后端 `delete_device` 的 400 仍是最终防线（两层都留着）。
    record_count: int = 0
    # ---- 实物码（2026-12-15，迁移 0036）----
    # `asset_external=true` = 非本公司采购、无我方码 ⇒ 必须没有未卸载的装配段（业务层不变式）。
    # 与「未装」是两件事：前者是事实，后者是待办（§5.4）。
    asset_external: bool = False
    # 当前件摘要（台账「实物码」列）：空 = 未装。列表页由后端一次聚合填充，
    # 单点读路径若未填则为 None（前端按「未装」渲染，且不据此判可不可以装）。
    asset_summary: Optional[AssetSummaryRead] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ---- 调试记录（逐项） ----
