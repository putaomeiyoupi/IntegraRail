"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：commissioning

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 调试管理（v2.1 定稿，2026-09-08） -------------------------
# 设计蓝图：docs/system_design_commissioning.md（v2.1）。要点：
# - 完全独立台账：零 FK 到合同表；任意深度双树（项目树 + 每项目一棵系统分类树）；
# - 设备挂宿主叶子（项目树叶子 × 分类树叶子）；宿主加子层 → 设备自动冻结(is_frozen)，
#   解冻 = relocate 迁移到叶子 ∪ 删子层回滚（宿主恢复叶子自动解冻）；
# - 只关心调试阶段：status={pending,passed,failed}（passed=最近一次提交全项通过=锁定，
#   reopen 可重开一轮）；不做 archived/in_progress；
# - 调试记录 = 一轮提交：逐调试项明细入 commissioning_record_items（快照，历史可查），
#   record.result 由全项推导，devices.status 与最近一次 record.result 同事务同步；
# - 权限：全局码 commissioning:read/write/report + 项目树节点级 ACL（任意节点+子树作用域，
#   对齐 library_perm.py）；授权行 user_project_permission，审计 commissioning_permission_audit。

class ProjectNode(Base):
    """项目树节点（任意深度，递归 parent_id；根 = 项目一级，如"示例项目一期"）。

    - 层级判断不按深度，一律"是否有子节点"（has_children）；无子即叶子，可挂设备。
    - 删除保护：带子节点/设备的节点不可删（业务层 400）；删子层使父恢复叶子 → 其冻结设备自动解冻。
    - UNIQUE(parent_id, name)：同父下名字唯一；根(parent_id IS NULL)顶级重名 PG 不去重
      （NULL 不参与唯一比较），须业务层 is_not_distinct_from 显式查重（指南 §3.6）。
    """
    __tablename__ = "project_nodes"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_pn_parent", ondelete="RESTRICT"),
        default=None, index=True,
    )
    code: Mapped[Optional[str]] = mapped_column(String(50), default=None)  # 外部项目编码（可空）
    # 所属供货合同（**可选**，2026-12-13 订正）。
    # ⚠️ 原 R-0291 P3-B 定为 NOT NULL +「有合同才有项目」，但调试对象比合同宽：
    #   内部研发 / 改造 / 维保 / 框架外试点本来就没有供货合同；强挂会污染合同侧归属与
    #   客户快照，并让「按项目绑定实物码」在无合同项目上不可用。
    #   用途不变：项目领用出库时，**有合同**才由节点带出合同 → 客户 → 资产快照；
    #   无合同只落 `asset.project_node_id`（客户/合同快照留空，这是事实不是缺数据）。
    contract_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supply_contracts.id", name="fk_pn_contract", ondelete="RESTRICT"),
        nullable=True, default=None,
    )
    name: Mapped[str] = mapped_column(String(200), index=True)
    node_type: Mapped[Optional[str]] = mapped_column(String(50), default=None)  # 类型标记(站点/车站…)，自由文本
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_pn_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("parent_id", "name", name="uq_pn_parent_name"),
        # 显式命名：DB 里是 ix_pn_contract（迁移手写），index=True 会自动生成
        # ix_project_nodes_contract_id ⇒ alembic check 报 rename
        Index("ix_pn_contract", "contract_id"),
    )


class CommissioningCategory(Base):
    """系统分类树节点（每项目一棵，任意深度；v2.1：纯项目独立 + 树形，非全局字典）。

    - project_id → 项目一级根（project_nodes 根）；parent_id 自引用（NULL = 该树顶级 = 系统级）。
    - 叶子分类可挂模板/设备；分类加子层 → 其直接设备冻结（与项目树同款规则，见 CommissioningTemplate/Device）。
    - UNIQUE(project_id, parent_id, name)：同项目同父下唯一；顶级重名须业务层 is_not_distinct_from 查重。
    """
    __tablename__ = "commissioning_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_cc_project", ondelete="RESTRICT"), index=True
    )
    parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_categories.id", name="fk_cc_parent", ondelete="RESTRICT"),
        default=None, index=True,
    )
    name: Mapped[str] = mapped_column(String(200), index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_cc_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("project_id", "parent_id", "name", name="uq_cc_triple"),
    )


class CommissioningLocation(Base):
    """位置树节点（2026-12-16 新增 —— 挂在项目根下的第三棵树，每项目一棵，任意深度）。

    与系统分类树（commissioning_categories）同型，但**不是宿主**：
    - project_id → 项目树根（project_nodes.id，业务层强制该节点 `parent_id IS NULL`）；
    - parent_id 自引用（NULL = 该位置树顶级）；
    - 一期**不绑定设备/模板**、不参与冻结/滞留，仅记录位置信息；
    - UNIQUE(project_id, parent_id, name)：同项目同父下唯一；顶级重名 PG 不参与
      唯一比较（NULL），须业务层 is_not_distinct_from 显式查重（同分类树）。
    """
    __tablename__ = "commissioning_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_cl_project", ondelete="RESTRICT"), index=True
    )
    parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_locations.id", name="fk_cl_parent", ondelete="RESTRICT"),
        default=None, index=True,
    )
    name: Mapped[str] = mapped_column(String(200), index=True)
    code: Mapped[Optional[str]] = mapped_column(String(50), default=None)  # 位置编码（可空）
    node_type: Mapped[Optional[str]] = mapped_column(String(50), default=None)  # 自由文本类型
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_cl_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("project_id", "parent_id", "name", name="uq_cl_triple"),
        # 位置编码项目内唯一（2026-12-16，R-0412 续）：可空 ⇒ 用部分唯一索引（NULL 不参与比较）。
        # 业务层先查重给 400 文案；本索引是并发兜底（同一项目内非空 code 唯一）。
        Index("uq_cl_project_code", "project_id", "code", unique=True,
              postgresql_where=text("code IS NOT NULL")),
    )


class CommissioningTemplate(Base):
    """设备调试模板（挂在系统分类树叶子下；每叶可多个）。

    - v2.5 起模板**不保存**编号/命名参数（no_prefix/no_start/no_length/device_name_pattern 已删列）——
      这些只在「批量生成设备」时作为纯入参填写（设备 code/name 生成瞬间填好，之后与模板解耦）；
    - items：调试项 check-list（JSONB：[{name, remark?}]）。批量生成设备时**复制为设备 items 快照**
      （v2.1.2：此后本模板增/改/删均不影响已生成设备）；每轮调试提交明细入
      commissioning_record_items（逐轮快照，历史可查）；
    - preconditions：调试前置条件检查清单（JSONB：[{name, remark?}]，0~n 条可选，行样式同 items）。
      批量生成设备时同样**复制为设备 preconditions 快照**（v2.4）；调试提交时先逐条勾选「确认」，
      纯展示确认、不计入「全项通过」推导、不进记录历史明细；
    - 删除：被设备引用不再阻断——devices.template_id FK ON DELETE SET NULL，设备靠快照照常工作。
    """
    __tablename__ = "commissioning_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_categories.id", name="fk_ct_category", ondelete="RESTRICT"),
        default=None, index=True,
    )  # v2.6：可空 —— NULL = 共享模板库（is_shared=true，不属任何项目、不挂任何分类）
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[Optional[str]] = mapped_column(Text, default=None)
    default_install_location: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    items: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )  # 调试项 check-list [{name, remark?}]
    preconditions: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )  # 调试前置条件清单 [{name, remark?}]（v2.4：0~n 条，生成时复制为设备快照）
    is_shared: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )  # v2.6 共享模板库标记：true = 池内模板（category_id 恒 NULL，不属任何项目）
    #   ⚠️ 池内模板**不可直接用于生成设备** —— 设备定位需要 project_node_id + category_id 两个必填
    #      字段，而池内模板不属任何项目、「设备该挂哪」定不了 ⇒ 必须先复制到项目分类叶子。
    #      实现上**不需要新增禁止逻辑**：`POST /devices/batch` 现有的 `tpl.category_id != cat.id`
    #      校验天然拦住（NULL 恒不等于任何分类 id）—— 那一行**保持不动**。
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_ct_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        # v2.6：唯一约束拆成两条**部分唯一索引**，旧的整体 `UNIQUE(category_id, name)` 已废。
        # ⚠️ 为什么不保留旧约束只放宽列：PG 里 **NULL 不参与唯一比较** ⇒ 那会让池内
        #    （category_id IS NULL）可以建出**任意多个同名模板**，约束形同虚设。
        # ⚠️ 索引名必须与迁移 0065 逐字一致（对象差分守卫会比对两侧 DDL）。
        Index("uq_ct_cat_name", "category_id", "name", unique=True,
              postgresql_where=text("is_shared = false")),
        Index("uq_ct_shared_name", "name", unique=True,
              postgresql_where=text("is_shared = true")),
    )


class CommissioningTemplateMaterial(Base):
    """模板 ↔ 物料（M:N，可空）—— 装配选码时的**初筛清单**，不是硬规则。

    - 关系表，**不叫** `_material`。一个模板可对应多个物料，一个物料也可对应多个模板（L2）。
    - **只作候选排序 / 初筛**：模板物料非必选（L1，调试的设备不一定都是自己采购的），
      ⇒ 任何地方都不得拿它当提交校验或装配拦截的依据。
    - 写入校验走「配置期」口径（`docs/contracts/commissioning.md:66-84`）：**允许引用停用物料，不拦、不 400**
      —— 停用 ≠ 归属非法，若候选只列在用物料，已绑的那行在界面上看得见却取消不掉（只能改库删）。
    - **不做逻辑删除**：删一行 = 移除一个适用物料，历史无价值（模板配置本身也不留历史）。
    - **不另加 `created_by`**：该表挂了审计触发器（迁移 0036 第 12 步）⇒ INSERT 的 actor 已在
      `audit_tx.actor_id`，再加一列就是第二个「谁加的」真源。
    """
    __tablename__ = "commissioning_template_materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    template_id: Mapped[int] = mapped_column(
        # CASCADE：清单是模板的从属配置，模板删了它没有独立意义。
        # ⚠️ 不加 `index=True`：`uq_ctm_pair (template_id, material_id)` 的最左前缀已覆盖
        #    「查某模板的清单」；再加一个单列索引只会多一个与迁移对不上的对象（alembic check 判红）。
        ForeignKey("commissioning_templates.id", name="fk_ctm_template", ondelete="CASCADE"),
    )
    material_id: Mapped[int] = mapped_column(
        # RESTRICT 不会 500：物料删除端点实际是**停用**（`app/routers/materials.py:437-449`），不物理删。
        ForeignKey("materials.id", name="fk_ctm_material", ondelete="RESTRICT"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("template_id", "material_id", name="uq_ctm_pair"),
        # 反向查「哪些模板适用物料 X」；这也是不用 JSONB 数组的理由。
        Index("ix_ctm_material", "material_id"),
    )


class CommissioningDeviceAsset(Base):
    """装配段 —— 一条 = 某台**设备位置**装过某一件**实物**的一段历史。

    - 「当前装的是哪件」= 该设备 **`seq` 最大的那一段**。⚠️ `removed_at IS NULL` 只表示
      「还没拆下」，**不参与「哪一件」的判定**：设备作废会关闭最后一段（`remove_reason='设备作废'`），
      此时它没有在装段，但当前件仍在（见方案 §3.2 / §5.3 / §7.6）。
    - 两个原子动作：**装配**（建段，`seq = max+1`）与**拆下**（关段 + 清阶段结论，不建新段）。
      业务上说的「换装」= 先拆下、再装新件，**不是第三个动作**，接口层没有 `/asset/swap`。
    - 留痕就是本表：`installed_by/at`、`removed_by/at`、`remove_reason` 是一等字段。
      因此**不扩** `commissioning_stage_audit` 的 action 白名单（同类信息只留一个出口，
      见 `CommissioningStageAudit` 的判据）；行级流水由通用 `change_log` 触发器记录。
    - `remove_reason`：拆下**必填**（≥4 字，业务层校验）；作废设备时由系统写「设备作废」。
      `note`：补充说明（如 `override_reason`「为什么用了与模板物料不符的码」），与拆下原因分列写，不拼串。
    """
    __tablename__ = "commissioning_device_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(
        # 设备物理删除时历史随之清；业务层本就禁删有记录的设备。
        ForeignKey("devices.id", name="fk_cda_device", ondelete="CASCADE"),
    )
    asset_id: Mapped[int] = mapped_column(
        # 资产无删除端点，RESTRICT 不伤流程。
        ForeignKey("inventory_assets.id", name="fk_cda_asset", ondelete="RESTRICT"),
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # 该设备第几件（从 1 起）
    installed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    installed_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_cda_installed_by", ondelete="RESTRICT"), nullable=False
    )
    removed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    removed_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_cda_removed_by", ondelete="RESTRICT"), default=None
    )
    remove_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    note: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("device_id", "seq", name="uq_cda_seq"),
        # 一个位置同时只装一件；一件实物同时只在一个位置。
        # ⚠️ 只在「同时」维度上唯一：跨时间允许一件实物先后装到不同位置（返修再调），
        #    也允许一个位置先后装多件（换装）。部分唯一索引必须用 postgresql_where 表达，
        #    否则 `alembic check` 报 drift（同 `ix_devices_not_void` 的教训）。
        Index("uq_cda_device_open", "device_id", unique=True, postgresql_where=text("removed_at IS NULL")),
        Index("uq_cda_asset_open", "asset_id", unique=True, postgresql_where=text("removed_at IS NULL")),
        Index("ix_cda_device", "device_id", "seq"),
        # 码页反查（这件实物被装过几次）。
        # 方案写的是 `(asset_id, installed_at DESC)`；`desc` 无法在模型里表达为普通 Index
        # （同 `ix_acc_asset` 的既有注释），故模型与迁移统一按**升序**建，
        # 查询 `ORDER BY installed_at DESC` 由索引反向扫描，效果等价。
        Index("ix_cda_asset", "asset_id", "installed_at"),
    )


class Device(Base):
    """设备 = 一张"调试表格"。挂项目树叶子 × 同项目分类树叶子，按模板批量生成。

    - status：pending 待调试 / passed 调试完成(最近一次提交全项通过，锁定) / failed 最近未过（可再提交）；
      与最近一次 commissioning_records.result 同事务同步；reopen 把 passed → pending（复测/整改）。
    - items：调试项**快照**（生成时从模板 items 复制；此后模板增/改/删均不影响本设备——
      提交轮次/修订的项校验与取名一律以本设备快照为准）。手工建档设备 = 空列表。
    - preconditions：调试前置条件**快照**（生成时从模板 preconditions 复制，v2.4；手工建档 = 空）。
      调试提交时先逐条勾选确认（UI 门禁），不随记录落库、不计入通过判定。
    - template_id：来源模板（可空 = 手工建档）；模板被删后置 NULL（FK ON DELETE SET NULL），
      设备因持有 items 快照仍可正常调试，仅来源名（template_name）消失。
    - is_frozen：宿主**项目树叶子**加子层后挂载点失效 → 冻结（v2.3 唯一维度 frozen_node；
      不可调用：不可选调试/不可作生成与迁移目标；可查看/迁移/删除，统计仍计入）。
      解冻 = 项目树 relocate 迁移到叶子 ∪ 删子层回滚。分类树加子层**不冻结设备**
      （只滞留该分类下的模板）；设备换分类宿主不涉及冻结。
    - UNIQUE(project_node_id, category_id, code)：同宿主下编号唯一（Q1 拍板）。
    """
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_node_id: Mapped[int] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_d_node", ondelete="RESTRICT"), index=True
    )
    category_id: Mapped[int] = mapped_column(
        ForeignKey("commissioning_categories.id", name="fk_d_category", ondelete="RESTRICT"),
        index=True,
    )
    template_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_templates.id", name="fk_d_template", ondelete="SET NULL"),
        default=None, index=True,
    )  # 来源模板（可空=手工建档；模板删除 → NULL，设备靠 items 快照继续工作）
    code: Mapped[str] = mapped_column(String(100))       # 设备编号（生成时填好）
    name: Mapped[Optional[str]] = mapped_column(String(200), default=None)  # 设备名称（模板规则生成/手工）
    model: Mapped[Optional[str]] = mapped_column(String(100), default=None)
    serial_no: Mapped[Optional[str]] = mapped_column(String(100), default=None)
    install_location: Mapped[Optional[str]] = mapped_column(String(200), default=None)  # 默认安装位置
    # 安装位置树节点（2026-12-16）：可空 FK → commissioning_locations（同项目任意节点，单选）。
    # 非空时**唯一真源**：展示/打印按实时全路径派生（位置改名跟随），install_location 文本
    # 仅给旧数据兜底；选定位置后置空旧文本。被设备引用的位置节点禁删（业务层 400 + FK RESTRICT）。
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_locations.id", name="fk_d_location", ondelete="RESTRICT"),
        default=None, index=True,
    )
    items: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )  # 调试项快照 [{name, remark?}]（生成时复制模板 items，此后与模板解耦）
    preconditions: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )  # 前置条件快照 [{name, remark?}]（v2.4：生成时复制模板 preconditions，调试前勾选确认）
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default=text("'pending'")
    )  # pending | passed | failed
    # ---- 冻结（v2.3：仅项目树维度）----
    # 宿主 project_node 叶子加子层 → 设备 frozen_node=true（唯一冻结维度，分类维度不再
    # 冻结设备——v2.3 起分类加子层只滞留该分类下的模板）。
    # ⚠️ 原 `frozen_cat` 列已于 2026-11-09 删除（迁移 `0002`）：v2.2 的分类维度冻结在
    #    v2.3 起就恒 false，业务层只写不读、前端只显示不判断 —— 留着它会让「冻结有两维」
    #    这个已废弃的概念一直出现在模型与接口里。**勿加回**。
    # is_frozen = 汇总位（= frozen_node），由业务层在同一 UPDATE 里同步维护，勿单独改。
    frozen_node: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_frozen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )  # 汇总 = frozen_node
    frozen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # ---- 作废位（2026-10-10，迁移 0076）：**与 `is_active` 正交**，不是三态一列 ----
    # - `status`     = 调试进度（pending/passed/failed）
    # - `is_active`  = 停用位（`R-0158`：冻结一切「新用途」，不再接受调试提交，历史照常可见）
    # - `is_void`    = 作废位（从台账划掉：不参与任何统计口径；**历史记录一行不动**）
    is_void: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    void_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)   # 作废原因（必填，见 void_device）
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # ---- 外部设备位（2026-12-15，迁移 0036）----
    # `true` = **非本公司采购、无我方实物码** ⇒ 必须没有未卸载的装配段（业务层不变式）。
    # 与 `is_void` / `is_active` 正交：它表达的是「这台机器上装的东西不归我们编号」，
    # 不是「这台设备不用了」。列表显示「外部」而不是「未装」（前者是事实、后者是待办）。
    # ⚠️ 刻意**不建 DB CHECK** 表达 `asset_external ⇒ 无在装段`：与本仓对
    #    `is_void ⇒ is_active=false` 的处置一致 —— 约束会把业务错误变成 IntegrityError 500，
    #    业务层拦 + 400 才能给出可读理由。
    asset_external: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # 🔴 **不变式：`is_void=True ⇒ is_active=False`** ——「停用」的前提是**设备还在册、
    #    只是暂时不用**；作废是**从册子上划掉** ⇒ 一台不存在的设备谈不上启用/停用。
    #    ⇒ 作废后「启用」是**不可达状态**；「恢复在册」只回到停用，需人再明确启用一次
    #    （刻意**不还原**作废前状态：作废期间项目情况可能已变，自动启用会让一台刚恢复的
    #      设备**立刻计入「本阶段需调试 N 台」而无人注意**）。
    # ⚠️ 刻意**不建 DB CheckConstraint**：约束会把「先作废、再直调改 is_active」变成
    #    IntegrityError 500，而业务层拦 + 400 能给出可读理由（见 `void_device`）。
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_d_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("project_node_id", "category_id", "code", name="uq_d_node_cat_code"),
        CheckConstraint("status IN ('pending', 'passed', 'failed')", name="ck_d_status"),
        Index("ix_devices_status", "status"),
        # 迁移 0076 建的**部分索引**（`WHERE is_void = false`）必须在此声明，
        # 否则 `alembic check` 报 `remove_index ix_devices_not_void`（CI 判红、镜像构建被跳过）。
        # 🔴 部分索引用 `postgresql_where` 表达 WHERE 子句；漏了它会退化成全列索引、与迁移不一致。
        Index("ix_devices_not_void", "id", postgresql_where=text("is_void = false")),
    )


class CommissioningStage(Base):
    """调试阶段字典（**项目级**，v3.0 多阶段 §12.2 落点 1）。

    - 阶段是**项目自己的划分**（"单机调试 / 联调 / 系统调试"），不是全局字典；
    唯一 ``(project_id, name)``；``project_id`` → 项目树**根节点**（``project_nodes.parent_id IS NULL``）。
    - ``sort_prev`` + ``depend_mode`` = **前置关系就挂在本行上**（§12.3「每个阶段各自可配」）：
      ``sort_prev`` 可空（= 无前置）；``depend_mode`` ∈ ``hard``（硬门禁·后端 409）/ ``soft``（软提示·
      显示"待前置"但仍可见）/ ``warn``（跳阶段要额外确认 + 审计留痕）。
      ⚠️ ``sort_prev`` 只允许指向 ``sort_order`` **更小**的阶段（保存时校验）⇒ 结构上杜绝环，
      **不引入环检测复杂度**（§12.3）。⚠️ **多前置（B 要求 A1 且 A2）本轮不支持**（§12.9 D-11）。
    - ``is_active`` = **停用位**（复用模板/设备同款语义，`R-0158`）：停用 ⇒ **不再接受新提交**，
      但历史记录与已产生结论**照常可见**。⚠️ 停用是**删除的安全替代** ——
      **有结论或有记录的阶段不可删**（§12.9 C-7 推论），只能停用。
      前置阶段被停用 ⇒ **视为"前置不成立"**（不再构成通过条件，§12.10.2）。
    - 调整 ``sort_order`` / ``sort_prev`` / ``depend_mode`` ⇒ **派生结果当场重算**，
      且调整前的派生快照**入审计** ``commissioning_stage_audit``（读法甲，§12.10.3）。
    """
    __tablename__ = "commissioning_stages"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_cstg_project", ondelete="RESTRICT"), index=True
    )  # → 项目树根节点（新建立即：同一项目下阶段名唯一）
    name: Mapped[str] = mapped_column(String(200))
    code: Mapped[Optional[str]] = mapped_column(String(50), default=None)  # 外部编码（可空）
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    sort_prev: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_stages.id", name="fk_cstg_sort_prev", ondelete="RESTRICT"),
        default=None, index=True,
    )  # 前置阶段 id（可空 = 无前置）；只允许指向 sort_order 更小的阶段（业务层校验）
    depend_mode: Mapped[str] = mapped_column(
        String(10), nullable=False, default="soft", server_default=text("'soft'")
    )  # hard | soft | warn（§12.3 三档）
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_cstg_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_cstg_project_name"),
        CheckConstraint("depend_mode IN ('hard', 'soft', 'warn')", name="ck_cstg_depend_mode"),
    )


class CommissioningDeviceStageState(Base):
    """「设备 × 阶段」结论（懒创建，v3.0  §12.2 落点 5）。

    - 唯一 ``(device_id, stage_id)``；``status`` ∈ ``pending/passed/failed``。
      ⚠️ **``blocked``（待前置）不在此列** —— 它是「被前置挡住」的**派生显示态**
      （= 该阶段未开始且前置未通过），完全可由本表 + ``commissioning_stages.sort_prev`` 推出，
      落库即成**第二真源** ⇒ 不落库、不影响 ``devices.status``（仍算 pending）。
    - **懒创建**：只有真正提交过（或需要显式锁定）时才写行；"未开始"由"无行"表达。
    - ``devices.status`` 是**汇总位**（同 ``is_frozen`` = ``frozen_node`` 先例）：
      任一阶段 ``failed`` ⇒ ``failed``；**全部启用阶段** ``passed`` ⇒ ``passed``；否则 ``pending``。
      由业务层在**同一事务**内维护，**勿单独改**。
    - ``reopen`` 粒度随之变为**按阶段**（``reopen(stage_id)``），汇总位同事务重算。
    """
    __tablename__ = "commissioning_device_stage_states"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", name="fk_cdss_device", ondelete="CASCADE"), index=True
    )
    stage_id: Mapped[int] = mapped_column(
        ForeignKey("commissioning_stages.id", name="fk_cdss_stage", ondelete="RESTRICT"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default=text("'pending'")
    )  # pending | passed | failed（无 blocked，见类 docstring）
    # 🔴 2026-10-20（迁移 0088）：**复测窗口基线** —— 「重开该阶段」的时刻。
    #   阶段完成判据改为「跨轮累积」后，重开必须有基线可依：历史记录**不该再参与**完成判定，
    #   否则重开瞬间历史里已经全过 ⇒ 又立刻满足完成条件 ⇒ 重开形同无效。
    #   - **NULL = 从未重开** ⇒ 统计全部历史记录（也是**存量行**的语义 ⇒ 存量设备阶段状态
    #     不会因口径变更而集体从「已完成」掉回「进行中」）。
    #   - 比较侧统一 `performed_at >= reopen_from`（**用时间不用 id**：记录可被更正，
    #     id 序与时间序未必一致）。
    reopen_from: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),  # 理由同 CommissioningStage.updated_at
    )

    __table_args__ = (
        UniqueConstraint("device_id", "stage_id", name="uq_cdss_device_stage"),
        CheckConstraint("status IN ('pending', 'passed', 'failed')", name="ck_cdss_status"),
        Index("ix_cdss_status", "status"),
    )


class UserProjectStagePermission(Base):
    """阶段级授权行（v3.0 §12.5）—— **写权限的特化，不是并列的第二套授权**。

    🔴 **核心口径（务必先读懂再改任何判定）**：
      ``阶段授权不是独立的一层，而是「写权限」的细化。``

        第 1 步（前置，不变）：项目级写权限 —— ``project_node_write_reason(...) == None``
                              ↳ 该函数是**写闸单一真源**（3 个消费方共用），**不动它**
        第 2 步（新增，细化）：在该写权限**已放行**的前提下，再判「能否调这个阶段」
                              ↳ 只影响 ``commissioning_records`` 的写入 / ``reopen(stage_id)``

    ⚠️ **因此它必须由 ``app/commissioning_perm.py`` 里的**兄弟函数** ``stage_write_reason`` 消费** ——
    **不能塞进 ``project_node_write_reason``**：那个函数被三个消费方共用
    （① ``routers/commissioning.py::_require_node_write`` 25+ 处 ② ``routers/attachments.py`` 附件写闸
    ③ ``mcp/visible.py`` MCP 读闸），一改会连带影响附件上传与 MCP 检索（那两处没有"阶段"概念）。

    🔴 **读侧不受约束**（"这样不影响统计啥的"= 使用者原话）：
      读（设备/记录/阶段进度）、统计/看板/台账聚合 **一律不读本表**。
      ⇒ ``access`` 列**保留但本轮恒写 ``'write'``**（留列是为了将来若真要开读侧细分不必再改表），
        **绝不能在读侧读它** —— 否则阶段授权会旁路影响统计，正是要避免的。

    🔴 **默认态：未配阶段 = 无阶段**（§12.5 二次定案）：
      有项目写权限、但本表里没有行 ⇒ **一个阶段都调不了**（提交/reopen 全拒）。
      **阶段权限必须「显式单独授权」，永不自动继承 —— 包括新用户/新项目**。
      迁移 ``0067`` 的「用户回填」是**唯一一次**批量授权，此后不再有任何自动授权。
      ``admin``（``ADMIN_CODE``）恒直通，不进本表。

    - 对齐 ``user_project_permission``（节点级 ACL）语义：仅存 grant，收回 = 删行，不留 deny。
    - FK：user CASCADE（用户删除自动清授权）、stage RESTRICT（有授权行的阶段不可直接删）。
    """
    __tablename__ = "user_project_stage_permission"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_upsp_user", ondelete="CASCADE"), index=True
    )
    stage_id: Mapped[int] = mapped_column(
        ForeignKey("commissioning_stages.id", name="fk_upsp_stage", ondelete="RESTRICT"), index=True
    )
    access: Mapped[str] = mapped_column(
        String(8), nullable=False, default="write", server_default=text("'write'")
    )  # ⚠️ 本轮恒 'write'；读侧不读本列（见类 docstring 红线）
    granted_by: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_upsp_granted_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),  # 理由同 CommissioningStage.updated_at
    )

    __table_args__ = (
        UniqueConstraint("user_id", "stage_id", "access", name="uq_upsp_triple"),
        CheckConstraint("access IN ('read', 'write')", name="ck_upsp_access"),
    )


class CommissioningStageAudit(Base):
    """阶段审计（append-only，v3.0 §12.10.3 —— ✅ 拍板 = **读法甲**）。

    - **存什么**：「**调整动作 + 调整前的派生结果快照**」—— 每次改 ``sort_order`` / ``sort_prev`` /
      ``depend_mode`` 时，系统**当场算一次**受影响的各设备各阶段派生状态，把这份**快照**连同
      "改了什么"一起写进本表。
    - **快照的地位**：⚠️ **永不参与业务判定** —— 它只是留痕。阶段状态**始终当场派生**
      ⇒ **不引入第二真源**。（❌ 读法乙"阶段状态落库、每次调整冻结上一版"已废弃：与
      §12.2「可派生/懒创建」冲突且引入双真源，本仓对双真源零容忍。）
    - ``action`` 取值（**封闭枚举**，§12.12 拍板）：
      ``sort``（改 sort_order）/ ``depend``（改 sort_prev / depend_mode）/ ``create``（建阶段）/
      ``update``（改名等）/ ``deactivate``（停用）/ ``skip``（**跳阶段提交**，来自 §12.3 ③ 档；⚠️
      留痕只走本表，**不再往记录 ``summary`` 塞标记** —— 同类信息只留一个出口）/
      ``delete``（删阶段）/ ``reopen``（**按阶段重开**，来自 §12.2 ``reopen(stage_id)``）。
    - ``device_id``（2026-09-29 补，A-1）：``skip`` 与 ``reopen`` 是**针对某台设备**的事件，
      没有它就追不出是谁跳的。⚠️ 同时供 §12.3 ③ 档的「跳阶段确认」留痕。
    - ⚠️ ``stage_id`` / ``project_id`` / ``device_id`` **刻意不建 FK**（同
      ``commissioning_permission_audit.node_id`` 策略）：阶段/设备删除后历史审计仍须可读。
    - ⚠️ **append-only**：只 insert，无更新/删除端点 ⇒ **不设 ``updated_at``**、
      **不要**加进 ``app/database.py::_AUDIT_UPDATED_AT_TABLES``。
    - ⚠️ **B-3 的「跳阶段确认留痕」（``action='skip'``）与本条的「排序/前置调整留痕」共用本表**，
      用 ``action`` 字段区分事件类型 ⇒ **只建一张，不要建两张**（同类信息两个出口）。
    """
    __tablename__ = "commissioning_stage_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_csa_actor"))
    project_id: Mapped[int] = mapped_column(Integer, index=True)   # 无 FK（删项目后审计仍可读）
    action: Mapped[str] = mapped_column(String(20))
    stage_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)   # 无 FK
    device_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)  # 无 FK（skip/reopen 用）
    before_json: Mapped[Optional[str]] = mapped_column(Text, default=None)
    after_json: Mapped[Optional[str]] = mapped_column(Text, default=None)
    snapshot_json: Mapped[Optional[str]] = mapped_column(Text, default=None)  # 读法甲：派生结果快照
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            # 🔴 2026-10-10 新增 `void` / `unvoid`（设备作废 / 恢复在册）—— 改白名单**必须**
            #    配一条迁移（`0077`），否则**写入即 500**（CheckViolationError，实测踩过）。
            "action IN ('sort', 'depend', 'create', 'update', 'deactivate',"
            " 'skip', 'delete', 'reopen', 'void', 'unvoid')",
            name="ck_csa_action",
        ),
        Index("ix_csa_stage_time", "stage_id", "created_at"),
        Index("ix_csa_device_time", "device_id", "created_at"),
    )


class CommissioningRecord(Base):
    """调试记录 = 一轮调试提交（N:1 设备）。

    - 一次提交 = 对本设备调试项快照（devices.items，生成时复制模板）逐项填结果 →
      items 明细入 commissioning_record_items（逐轮快照）；
    - result 由全项推导（全 passed → 'passed'，否则 'failed'）；同事务同步 devices.status；
    - stage_id（v3.0 新增）：本记录属哪个调试阶段。⚠️ **可空但迁移回填**（§12.7 #2）——
      存量记录一律回填到「设备所属项目的第一个启用阶段」，不回填则历史记录在阶段视图里**消失**。
      新记录由 ``create_record`` 强制带 ``stage_id``（步 1 必选，§12.4）。
    - performed_by/performer_name 双轨（2026-10-09 调整口径）：
      ``performed_by`` = **提交人（登录账号，服务端从 token 取，恒有值）**；
      ``performer_name`` = **配合调试单位/人员**（可空；多个用 ``/`` 分隔，VARCHAR(200)）。
      旧的「二选一（选内部账号 or 填外协）」已下线：内部账号由服务端写死，外协不再顶替登录人；
    - ⚠️ **无 `install_location` 列**（2026-10-09 删除，见迁移 0075）：安装位置是**设备属性**，
      唯一录入处 = 设备台账 ``devices.install_location``，且设备装好后**位置固定** ⇒
      抄进每轮记录只是「每轮重复同一个字符串」的冗余，还会制造两处不一致的假象。
      要看位置请查设备台账 / 台账列表。
    - 记录删除保护（约定 12）：默认禁删历史（append-only），更正走 PATCH 修订留痕。
    """
    __tablename__ = "commissioning_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", name="fk_cr_device", ondelete="CASCADE"), index=True
    )  # CASCADE：业务层禁止删带记录的设备；物理删除时自动清记录（从属子表语义）
    stage_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("commissioning_stages.id", name="fk_cr_stage", ondelete="RESTRICT"),
        default=None, index=True,
    )  # v3.0：所属阶段（迁移 0067 回填；新记录必填）。RESTRICT：有记录的阶段不可直接删（只能停用）
    record_no: Mapped[str] = mapped_column(String(50))  # numbering 引擎分配（唯一约束见 __table_args__ uq_cr_record_no）
    performed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    performed_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_cr_performed_by", ondelete="RESTRICT"),
        default=None, index=True,
    )  # 可空 = 存量外协记录；新记录恒为**提交人（登录账号）**，服务端写入
    performer_name: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    # ⚠️ 原 `install_location` 列已删（2026-10-09 迁移 0075）：位置固定 = 设备属性，不进记录
    # ---- 装配段归属（2026-12-15，迁移 0036）----
    # 这条记录属于「哪一件实物在装的那一段」。**存段 id，不存 `asset_id`**：
    #   `asset_id` / 物料 / 序列号都是段的派生值，抄进来 = 快照双轨（同 0075 删位置的判据）；
    #   而「写这条记录时这个位置装的就是这一件」是**归属事实**，不存就只能靠
    #   `performed_at` 落在 `[installed_at, removed_at)` 区间内反推，在「同一天换装 + 补录/更正」时必然串账。
    # `NULL` = 设备从未装过我方实物（外部设备 / 尚未绑定的存量记录）。
    # ⚠️ `SET NULL` 而不是 `RESTRICT`：设备物理删除时 `devices → records` 与 `devices → 段`
    #    两条 CASCADE 的先后不可控，RESTRICT 会让删除失败；而记录本身也随之被删，置空无害。
    device_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "commissioning_device_assets.id", name="fk_cr_device_asset", ondelete="SET NULL"
        ),
        default=None,
    )
    result: Mapped[str] = mapped_column(String(20), nullable=False)  # passed | failed（全项推导）
    summary: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_cr_created_by"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("record_no", name="uq_cr_record_no"),  # 与迁移 0037 命名一致（防 autogenerate 漂移）
        CheckConstraint("result IN ('passed', 'failed')", name="ck_cr_result"),
        # 装配段归属反查（码页 / 打印按段取记录）。索引用显式名字，与迁移 0036 逐字一致。
        Index("ix_cr_device_asset", "device_asset_id"),
    )


class CommissioningRecordItem(Base):
    """调试记录逐项明细（快照；历史永久可查，不受模板 items 后续编辑影响）。"""
    __tablename__ = "commissioning_record_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(
        ForeignKey("commissioning_records.id", name="fk_cri_record", ondelete="CASCADE"),
        index=True,
    )
    item_no: Mapped[int] = mapped_column(Integer)                  # 模板 items 内序号
    item_name: Mapped[str] = mapped_column(String(200))            # 名称快照
    result: Mapped[str] = mapped_column(String(20), nullable=False)  # passed | failed
    note: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 🔴 2026-10-10（迁移 0078）：**实测数据**（如「220V±10%，实测 218V，30 分钟×3 次」）。
    # ⚠️ 刻意**不在模板里**：凡「每次运行都不同」的量都属调试端 —— 放模板等于给出一个
    #    看起来像「当时测的」实际是「计划测什么」的**假历史事实**。
    #    判据同 0075（删记录里的位置）：配置 vs 运行时，别混。
    test_data: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("record_id", "item_no", name="uq_cri_record_item"),
        CheckConstraint("result IN ('passed', 'failed')", name="ck_cri_result"),
    )


class UserProjectPermission(Base):
    """调试管理项目树节点级 ACL 授权行（v2.1 拍板 Q8：任意节点 + 子树作用域）。

    对齐 user_library_permission（2026-09-05 标签 ACL 收敛）语义：
    - 作用域 = 子树：授权挂到任意项目节点，覆盖该节点及其全部子孙；
    - access ∈ read|write（读写分开）；仅存 grant，收回 = 删行，不留 deny；
    - 树级开关：某项目树出现任何授权行 → 该树进入授权白名单模式（未配置树保持开放）；
    - 只读端判定算法不落库（见 app/commissioning_perm.py，对齐 library_perm.py）；
    - FK：user CASCADE（用户删除自动清授权）、node RESTRICT（有授权行的节点不可直接删）。
    """
    __tablename__ = "user_project_permission"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_upp_user", ondelete="CASCADE"), index=True
    )
    node_id: Mapped[int] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_upp_node", ondelete="RESTRICT"), index=True
    )
    access: Mapped[str] = mapped_column(String(8), default="read")  # 'read' | 'write'
    granted_by: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_upp_granted_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint("user_id", "node_id", "access", name="uq_upp_triple"),
        CheckConstraint("access IN ('read', 'write')", name="ck_upp_access"),
    )


class CommissioningPermissionAudit(Base):
    """调试管理授权变更审计（append-only，对齐 library_permission_audit）。

    - ``node_id`` / ``stage_id`` 刻意不建 FK：节点/阶段删除后历史审计仍可读
      （与合同/标签审计同策略）；
    - ⚠️ **两个目标列互斥**（2026-09-29 补 ``stage_id``）：节点级授权行填 ``node_id``、
      ``stage_id`` 为 NULL；阶段级授权行填 ``stage_id``、``node_id`` 为 NULL
      —— 否则「阶段授权给了谁」在审计里查不出来（同 `R-0161` A1 给 ``stage_audit`` 加
      ``device_id`` 的动机）。两列都无 FK，语义上「目标」由哪列非空决定。
    - append-only：只 insert，无更新/删除端点。
    """
    __tablename__ = "commissioning_permission_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_cpa_actor"))
    target_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", name="fk_cpa_target"))
    node_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)  # clear_all 时为 None；无 FK
    stage_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)  # 阶段级授权用；无 FK
    access: Mapped[Optional[str]] = mapped_column(String(8), default=None)  # 'read' | 'write'
    action: Mapped[str] = mapped_column(String(20))  # 'grant' | 'revoke' | 'clear_all'
    source: Mapped[Optional[str]] = mapped_column(String(20), default=None)  # 'matrix' | 'api'
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("action IN ('grant', 'revoke', 'clear_all')", name="ck_cpa_action"),
        CheckConstraint("source IN ('matrix', 'api')", name="ck_cpa_source"),
        CheckConstraint("access IS NULL OR access IN ('read', 'write')", name="ck_cpa_access"),
        Index("ix_cpa_node_time", "node_id", "created_at"),
        Index("ix_cpa_stage_time", "stage_id", "created_at"),
    )
