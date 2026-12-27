"""Pydantic 数据模型 —— 调试管理域 · 调试记录 / 阶段（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from ..common import ORMModel


def _no_dup_item_no(items):
    """B5-14：同一轮内 item_no 不得重复（否则撞 uq_cri_record_item ⇒ 500）。"""
    nos = [it.item_no for it in items]
    if len(nos) != len(set(nos)):
        dup = sorted({n for n in nos if nos.count(n) > 1})
        raise ValueError(f"调试项编号重复：{dup}")
    return items


class RecordItemIn(BaseModel):
    item_no: int = Field(ge=1)
    result: Literal["passed", "failed"]
    note: Optional[str] = Field(default=None, max_length=2000)
    # 🔴 2026-10-20（R-0213）：**自由录入项名**（仅对手工建档设备有意义）。
    #   手工建档设备无 items 快照 ⇒ 提交弹窗让使用者逐行自报项名；带上本字段时
    #   落库即用它，缺省仍退化「项N」（兼容旧客户端与既有测试）。
    #   ⚠️ 有快照的设备**忽略本字段**（名称唯一真源 = 设备/模板快照，防止提交侧改名）。
    name: Optional[str] = Field(default=None, max_length=200)
    # 🔴 2026-10-10：**实测数据**（迁移 0078）。⚠️ 可空：有些项无可测数值（如「指示灯正常」）。
    test_data: Optional[str] = Field(default=None, max_length=2000)


class RecordCreateIn(BaseModel):
    """提交一轮调试。

    ⚠️ v3.0（`R-0161` §12.4）：**提交改为两步** —— 步 1 选阶段（**必做**），步 2 填项。
    - `stage_id`：**必填**（缺失 ⇒ 422）。候选项由前端从 `GET /stages` 取（含 `can_write`）；
    - `confirm_skip`：**跳阶段确认**（§12.3 ③ 档）。前置未通过却要提交 ⇒ 后端先回
      `409 SKIP_CONFIRM_REQUIRED`，前端弹确认框后带 `confirm_skip=true` 重发；
      放行时写审计 `action='skip'`（⚠️ **不再往 `summary` 塞标记**）。

    🔴 2026-10-09 需求：「调试人员」不再由前端**二选一**，改为
    「**登录人（服务端从 token 取，恒定有值）+ 配合调试单位/人员（自由文本）**」：
    - 记录人：服务端**恒写当前登录用户**（`commissioning_records.performed_by`）⇒
      既保证「谁提交的这轮」永远可追溯，也断掉「代填他人账号」的路径。
      ⚠️ 入参里**没有** `performed_by`（2026-11-09 删除）：旧客户端硬传会被
      Pydantic 的 extra='ignore' 静默丢弃 —— 不报错，但不代表还生效；
    - `performer_name` = 配合调试单位/人员，**可空**；多个单位/人名**必须用 `/` 分隔**
      （归一化 + 禁其它分隔符，见 `app.routers.commissioning._norm_performer_name`）。

    🔴 2026-10-09 需求：取消「安装位置」填写 —— 位置是**设备属性**且装好后**固定**
    （唯一录入处 = 设备台账），不属于「调试记录」这一事实。
    - 入参里**没有** `install_location`（2026-11-09 删除）：记录表的同名列早已删
      （迁移 0075），旧客户端硬传会被 Pydantic 忽略，不会报错。

    🔴 2026-10-09b 需求：**增量复调** —— 处于「进行中」的阶段不必每轮重测全部项。
    - `items`：**本轮实际调试**的项（≥1）；
    - 入参里**没有** `skip_item_nos`（2026-11-09 删除；2026-10-20 起服务端就已不读它，
      `R-0208`）。旧语义「本轮不调、沿用最新一轮结果」与新口径冲突（它把沿用项硬编码成
      `passed` 写进明细 ⇒ 会把上一轮没通过的项洗成通过），且「必须补齐全阶段」直接导致
      **首轮被迫测满全部项**。旧客户端仍可传，被忽略。

    🔴 2026-10-20（`R-0208`）**允许每轮只调部分项（含首轮）**：
    - 本轮**不必**覆盖该阶段全部项 —— 只提交本轮真调了的那些即可；
    - **阶段完成判据改「跨轮累积」**：该阶段每个项 ① 在**基线之后被调试过**
      （覆盖面，防漏）且 ② 每个项的**最新一次**结果为「通过」（结论）—— 两者都满足
      才算「已完成」。⚠️ 哪怕某项**曾经通过过**，只要**最新一次是未通过**，该项仍算未通过。
    - 「重开该阶段」= 记**复测窗口基线**（`commissioning_device_stage_states.reopen_from`），
      之前的历史不再参与判定。
    """
    stage_id: int = Field(gt=0)          # 必填：步 1 选阶段（§12.4）
    # ⚠️ 入参只保留真正读取的字段。`performed_by` / `install_location` / `skip_item_nos`
    #    已于 2026-11-09 从入参删除（三者早已废弃、服务端从未读）—— 删掉它们不会改变
    #    旧客户端行为：Pydantic 默认 extra='ignore'，硬传一样被静默丢弃。
    performer_name: Optional[str] = Field(default=None, max_length=200)
    items: List[RecordItemIn] = Field(min_length=1)
    summary: Optional[str] = Field(default=None, max_length=4000)
    confirm_skip: bool = False           # 跳阶段确认（§12.3 ③）
    # ---- 实物装配（2026-12-15，方案 v1.6.1 §6.4）----
    # 首轮提交时「选码」与「填项」在**同一弹窗、同一次请求**里完成（否则勾了非自采还要先调
    # 另一个接口）。服务端判定矩阵见 `create_record` 的「装配闸」段：
    #   无在装件 + 非外部 ⇒ 码 / external 二选一，缺一 400；
    #   有在装件 ⇒ 码必须相同（幂等）或不带码；带不同码 / external=true ⇒ 400。
    # ⚠️ 「必填」在**服务端**判，前端只给提示（前端提示不是约束）。
    asset_code: Optional[str] = Field(default=None, max_length=32)
    external: bool = False
    override_reason: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _asset_code_and_external_are_exclusive(self):
        """2026-12-15（用户拍板）：实物码 / 非自采**严格二选一**，不许同时给。

        前端提交曾写成 `if (code) ... else if (ext) ...` ⇒ 勾了外部又填码时
        **静默丢弃外部勾选**、把件装上，用户以为标了非自采却装了码。校验放 schema
        可同时挡住 UI 与直接调 API 的绕过（前端提示不是约束）。
        ⚠️ 「都不给」**不在 schema 判**：有在装段的设备提交本就不带这两项（写当前段），
        只有在路由层按 `open_seg_id` 判机位空着时才拒。
        """
        if self.asset_code and self.external:
            raise ValueError("实物码与「非本公司采购（无实物码）」只能二选一")
        _no_dup_item_no(self.items)
        return self


class RecordUpdateIn(BaseModel):
    """更正一轮调试（修订留痕；items 整体替换）。

    ⚠️ **不可改 `stage_id`**（记录属于哪个阶段是**事实**，改它等于篡改历史）；
    要换阶段就重新提交一轮。`items` 校验口径 = 该记录原属阶段的快照子集（见 `update_record`）。
    ⚠️ 记录人（`performed_by`）**不可更正** —— 它是提交事实，不是笔误；
    `install_location` 同理（位置是设备属性，改它请走设备台账）。两者都已从入参删除
    （2026-11-09），旧客户端硬传会被 Pydantic 忽略。
    """
    performer_name: Optional[str] = Field(default=None, max_length=200)
    items: Optional[List[RecordItemIn]] = None
    summary: Optional[str] = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _items_unique(self):
        if self.items is not None:
            _no_dup_item_no(self.items)
        return self


class RecordItemRead(ORMModel):
    id: int
    record_id: int
    item_no: int
    item_name: str
    result: Literal["passed", "failed"]
    note: Optional[str] = None
    test_data: Optional[str] = None   # 🔴 实测数据（2026-10-10，迁移 0078）


class ReopenIn(BaseModel):
    """重开调试（v3.0 **按阶段**，§11.3 A4）。

    ``stage_id=None``（或不传 body）⇒ 重开该设备**全部已通过阶段**（设备级按钮语义）；
    指定 ``stage_id`` ⇒ 只重开该阶段。
    """
    stage_id: Optional[int] = Field(default=None, gt=0)


class CommissioningRecordRead(ORMModel):
    id: int
    device_id: int
    device_code: Optional[str] = None      # 便捷回填
    stage_id: Optional[int] = None         # v3.0：所属阶段（存量记录由迁移 0067 回填）
    stage_name: Optional[str] = None       # 回填
    record_no: str
    performed_at: Optional[datetime] = None
    performed_by: Optional[int] = None        # 提交人（登录账号）
    performer_name: Optional[str] = None    # 配合调试单位/人员（`/` 分隔，可空）
    performer_display: Optional[str] = None  # 回填：`登录人 / 配合调试单位人员`
    # ⚠️ 无 `install_location` 字段（2026-10-09 迁移 0075 删列）：位置是**设备属性**且固定，
    #   唯一录入处 = 设备台账 `devices.install_location`；要查位置请走设备台账/台账列表。
    result: Literal["passed", "failed"]
    summary: Optional[str] = None
    items: List[RecordItemRead] = Field(default_factory=list)
    # ---- 装配段归属（2026-12-15，迁移 0036）----
    # `device_asset_id` = 这条记录属于「哪一件实物在装的那一段」；NULL = 外部设备 / 未绑定的存量记录。
    # `asset_seq` / `asset_code` 为回填（前端要显示「第 N 件 · 码 X」，不另发请求）。
    device_asset_id: Optional[int] = None
    asset_seq: Optional[int] = None
    asset_code: Optional[str] = None
    created_at: Optional[datetime] = None
    created_by: Optional[int] = None


# ---- 调试阶段（v3.0 多调试阶段，R-0161 §12.2）----
DependMode = Literal["hard", "soft", "warn"]


class StageCreate(BaseModel):
    """新建阶段（项目级）。⚠️ 前置关系 `sort_prev` + `depend_mode` **就挂在这一行上**（§12.3）。

    - `project_id` = 项目树**根节点** id（不是任意节点）；
    - `sort_prev` 可空 = 无前置；⚠️ 只能指向**同项目**且 `sort_order` **更小**的阶段
      （保存时校验 ⇒ 结构上杜绝环，§12.3「不引入环检测的复杂度」）；
    - `depend_mode` ∈ `hard`（硬门禁）/ `soft`（软提示）/ `warn`（跳阶段确认）；缺省 `soft`。
    """
    project_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=200)
    code: Optional[str] = Field(default=None, max_length=50)
    sort_order: int = 0
    sort_prev: Optional[int] = None
    depend_mode: DependMode = "soft"
    remark: Optional[str] = Field(default=None, max_length=2000)


class StageUpdate(BaseModel):
    """改阶段（改名/排序/前置/依赖模式/停用）。⚠️ 全部可选 = PATCH 语义（None = 不改）。

    ⚠️ **`is_active=True` 是"启用"、`False` 是"停用"**（停用 = 不再接受新提交，历史照常可见，
    定义见 §12.10.2；语义同模板/设备停用，`R-0158`）。
    ⚠️ `sort_prev` **刻意不支持"清空"以外的哨兵值** —— 传 `null` 是"不改"（PATCH 惯例），
    要清空前置请用 `clear_sort_prev=true`（否则「不改」与「清空」无法区分）。
    """
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    code: Optional[str] = Field(default=None, max_length=50)
    sort_order: Optional[int] = None
    sort_prev: Optional[int] = None
    clear_sort_prev: bool = False   # 显式清空前置（与「不改」区分，见 docstring）
    depend_mode: Optional[DependMode] = None
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class StageDeactivatePreview(BaseModel):
    """**停用阶段前**的后果预检（§12.10.2 的两个「必须拦住的边界」① ②）。

    ⚠️ 本端点是**只读预检**、**不做任何拦截** —— 停用是**允许**的（`R-0158`：停用 = 冻结新用途），
    只是要让用户在动手前知道后果，避免停用变成"隐形地雷"（设计原文：给**警告**，不是硬拦）。

    - ``downstream_stages``：**直接**把本阶段当 ``sort_prev`` 的阶段名（停用后它们不再被本阶段
      的门禁挡住 —— 因为前置停用 = 前置不成立 §12.3；但用户要知道有谁挂在它后面）；
    - ``devices_losing_all_stages``：停用后**将一台可提交阶段都不剩**的设备数
      （= 这些设备当前的「可提交候选阶段」里，除了本阶段以外全都没项/已停用）；
      ⚠️ 该数 > 0 时必须提示 —— 否则用户停用后会发现某些设备"什么时候都提交不了"。
    """
    stage_id: int
    stage_name: str
    is_active: bool = True
    #: 直接下游阶段名（把本阶段当 sort_prev 的启用阶段）。
    downstream_stages: List[str] = Field(default_factory=list)
    #: 停用后「再无任何可提交阶段」的设备数（0 = 无此风险）。
    devices_losing_all_stages: int = 0
    #: 受影响设备示例（最多若干台，供弹窗列名；不影响上面的计数）。
    sample_device_codes: List[str] = Field(default_factory=list)


class StageRead(ORMModel):
    """阶段行。

    - `depend_mode` / `sort_prev` / `sort_prev_name`：前置关系的展示与编辑；
    - ⭐ `can_write`（A9 定案）：**服务端按 `stage_write_reason` 判**该用户能否对这个阶段
      提交/reopen。⚠️ 前端**不复刻权限逻辑**，一律读本字段；
      ⚠️ 该字段**与读侧无关**（阶段授权是写权限的特化 ⇒ 读侧/统计不受它影响，§12.5）；
    - `stage_needed`（A10 定案）：**该阶段下"有项的设备数"** = 统计小计行的分母。
      ⚠️ 只在 `GET /stages` 带 `project_id` 时计算（否则为 0）。
    """
    id: int
    project_id: int
    name: str
    code: Optional[str] = None
    sort_order: int = 0
    is_active: bool = True
    sort_prev: Optional[int] = None
    sort_prev_name: Optional[str] = None   # 回填
    depend_mode: DependMode = "soft"
    remark: Optional[str] = None
    can_write: bool = False                # A9：服务端判定，前端直接读
    stage_needed: int = 0                  # A10：该阶段有项的设备数
    has_conclusion: bool = False           # 是否已产生结论/记录（决定能否删，§12.10.2）
    # ⚠️ 仅 PATCH 会填：改 sort_order 后**全项目重校验**中被清掉前置的阶段名（§12.3 / B1）。
    #    空列表 = 无连锁修正。放在**读模型**上是因为 PATCH 的响应就是这个模型（不另造一个）。
    fixed_prevs: List[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class StageAuditRead(ORMModel):
    """阶段审计行（append-only，§12.10.3 读法甲）。

    ⚠️ `stage_id` / `device_id` / `project_id` **无 FK** ⇒ 阶段/设备删除后历史仍可读
    （名称可能回填为 None）。
    """
    id: int
    actor_id: int
    actor_name: Optional[str] = None       # 回填
    project_id: int
    action: str                             # sort|depend|create|update|deactivate|skip|delete|reopen
    stage_id: Optional[int] = None
    stage_name: Optional[str] = None        # 回填（阶段已删 → None）
    device_id: Optional[int] = None
    device_code: Optional[str] = None       # 回填（设备已删 → None）
    before_json: Optional[str] = None
    after_json: Optional[str] = None
    snapshot_json: Optional[str] = None     # 读法甲：调整前的派生结果快照（永不参与业务判定）
    created_at: Optional[datetime] = None


# ---- 设备 × 阶段进度（刀 3：前端阶段进度条 / 按阶段重开的数据源，§11.3 A4） ----
class DeviceStageProgressRow(BaseModel):
    """单台设备的某阶段进度行（`GET /commissioning/devices/{id}/stages`）。

    ``state`` = **六态派生显示态**（§12.10.1；**不落库**、当场算，避免第二真源）：

    - ``passed``   该阶段结论 = passed；
    - ``failed``   该阶段结论 = failed；
    - ``blocked``  未开始 **且** 前置未通过（"待前置"）；
    - ``ready``    未开始、前置已通过或被停用（可提交，"进行中"的入口态）；
    - ``in_progress`` **已提交过**（有 ``records`` 行）但结论尚未回到 passed/failed 终态
      —— 典型来源 = **按阶段 reopen** 把结论清回 ``pending``（B5：已提交过 ⇒ 优先自身结论，
      不回落 ``ready``/"未开始"，否则用户会以为填过的东西没了）；
    - ``skipped``  已停用阶段（``is_active=False``，不再接受新提交）。

    ⚠️ ``can_write`` = 服务端按 ``stage_write_reason`` 判（A9：前端不复刻权限逻辑）。
    ⚠️ ``items`` = 该阶段在本设备的**项快照子集**（前端提交弹窗直接用，免再算一次）。
    ⚠️ ``needed`` = 该阶段有项 ⇒ True（该设备是否要调这个阶段）；``item_count`` = 项数。
    """
    stage_id: int
    name: str
    sort_order: int = 0
    is_active: bool = True
    depend_mode: DependMode = "soft"
    sort_prev: Optional[int] = None
    sort_prev_name: Optional[str] = None
    state: Literal["passed", "failed", "blocked", "ready", "in_progress", "skipped"] = "ready"
    can_write: bool = False
    needed: bool = False          # 该阶段在本设备有项（= 要调这个阶段）
    item_count: int = 0           # 该阶段项数（前端小计/展示用）
    prev_name: Optional[str] = None   # blocked 时的"卡在哪个前置"（展示用；= sort_prev_name）
    #: 🔴 前置阶段**已停用** ⇒ 视为「前置不成立」、不再阻挡（§12.3 / §12.10.2）。
    #: 展示用：UI 须说明「因为前置阶段已停用」，别让用户对着"前置没过却能调"发呆。
    #: 与 ``state`` 正交 —— 它不产生 ``blocked``，只是把「为什么没被挡」讲清楚。
    prev_inactive: bool = False


class DeviceStageProgressOut(BaseModel):
    """`GET /commissioning/devices/{id}/stages` 的响应（含设备汇总位）。"""
    device_id: int
    device_status: str = "pending"          # 汇总位（须与重算一致）
    stages: List[DeviceStageProgressRow] = Field(default_factory=list)
    #: ⚠️ 无阶段可调（该设备在任何启用阶段都无项，且无结论行）⇒ 前端显示兜底文案（§9-A3）。
    no_stage_hint: bool = False


class DeviceStageSummaryRow(BaseModel):
    """**设备列表页**点串用的**轻量**阶段行（`GET /commissioning/devices/stage-summary`）。

    ⚠️ 与 `DeviceStageProgressRow` **刻意不同**：列表页每行只需「画一个点」所需最小字段，
    **不带** `items` / `can_write` / `item_count` 等详情页才要的字段 ⇒ 200 台 × N 阶段
    的响应体积可控（详情页仍走 `/{id}/stages` 拿全量）。

    - ``state`` = 同一套**六态派生显示态**（§12.10.1），由后端 `_stage_rows_for_device`
      同一函数算出 ⇒ **列表点串与详情进度条不可能两套口径**；
    - ``needed`` 一并下发：列表点串可用它区分「该设备不调这个阶段」（灰点）与「调但未开始」，
      且是**纯派生**（有项即真），不在前端复刻 `_items_of_stage` 的 `stages` 归属逻辑。
    """
    stage_id: int
    name: str
    sort_order: int = 0
    is_active: bool = True
    state: Literal["passed", "failed", "blocked", "ready", "in_progress", "skipped"] = "ready"
    needed: bool = False          # 该阶段在本设备有项（= 要调这个阶段；灰点/「-」的判据）


class DeviceStageSummaryItem(BaseModel):
    """单台设备的阶段摘要（批量端点响应元素）。"""
    device_id: int
    stages: List[DeviceStageSummaryRow] = Field(default_factory=list)
    #: ⚠️ 与详情页同为「无阶段可调」兜底判据（§9-A3）；列表点串位显示「—」。
    no_stage_hint: bool = False


# ---- ACL（项目树节点级，v2.1 Q8） ----
