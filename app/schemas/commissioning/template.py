"""Pydantic 数据模型 —— 调试管理域 · 设备调试模板（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from ..common import ORMModel


class _NameStripped:
    """名称字段统一 strip + 非空（B5-20）：`"   "` 不得落成空串。"""

    @field_validator("name", check_fields=False)
    @classmethod
    def _strip_name(cls, v):
        if v is None:
            return v
        s = v.strip()
        if not s:
            raise ValueError("名称不能为空或纯空白")
        return s


class TemplateItemDef(_NameStripped, BaseModel):
    """模板 check-list 行元素（items / preconditions JSONB 共用：name + 可选 remark）。

    ⚠️ v3.0 多调试阶段（`R-0161`）：`items` 的行**多一个 `stages`**（该调试项**属于哪些阶段**）。
    - **缺省 `[]` = 不属于任何阶段**（该阶段不出现该项）—— ⚠️ **不是"通用"**；
      使用者原话「不要搞不选就是通用，这个做法太反直觉」（见设计 §12.1 #2）；
    - 元素 = `commissioning_stages.id`，**必须属于本项目**（校验见 B4）；
    - `preconditions` 的行**不参与阶段过滤**（前置条件是整机级的确认清单，§12.2 落点 3 只提 items）
      ⇒ 该字段对 preconditions 无意义，允许缺省。

    🔴 v3.1（2026-10-10 使用者要求）：调试项由「名称 + 备注」两字段扩为**四要素**。
    🔴 v3.1 订正 ①（当日晚）：**「通过/不通过判断」不属于模板** ——
       原话「通过与否不应该在模板里，应该是在调试阶段判定」。通过/未过是**运行时结论**
       （`commissioning_record_items.result`，提交时逐项勾选），模板预录判据会让人
       误以为「模板已定结论」。⇒ 该字段**已删除**，不留入口。
    🔴 v3.1 订正 ②（同日，使用者二次指正）：**「测试数据」不属于模板** ——
       原话「测试数据也应是在测试中填写，不是在模板中」。它是**每次实测的具体读数**
       ⇒ 属运行时，落 `commissioning_record_items.test_data`（迁移 0078）。
    🔴 v3.1 订正 ③（同日，使用者三次指正）：**「备注」不属于模板** ——
       实查存量，模板那栏写的全是「指示灯状态正常」这类**判定标准**，与「预期效果」
       **语义重复**（两个入口迟早填出不一致内容）⇒ 归并进 `expected`，前端不再录入。
       真正的备注语义 = **该项在本次调试中需说明的其它事项**（如「第 2 次复测才通过，
       接触不良」），在**调试端**逐项填，落 `record_items.note`。

    🔴 **本日四次订正收敛出的判据（长期有效）**：
       **凡「每次运行都不同」的量，一律属调试端，不属模板。**
       三例 = 通过/未过（结论）、测试数据（读数）、默认安装位置（设备属性）。

    ⚠️ `remark` **仍然在用**，但只对 `preconditions` 有意义（前置条件编辑器是「名称 + 备注」
       两栏，见前端 `tplPresEditor`）；调试项侧已不写它。**别把字段删掉** ——
       删了会静默吞掉前置条件的备注。
    ⚠️ 调试项侧的 `test_data` 键已于 2026-11-09 删除（订正 ② 之后前端就再也不写它；
       库内 `templates.items` / `devices.items` 实测 0 处含该键）。
    ⚠️ `expected` 可空（存量缺省即空）。
    ⚠️ **只有 `items` 用这两要素**；`preconditions` 仍是「名称 + 备注」两字段 ——
       它是整机级的确认清单，无「预期效果」语义（同 `stages` 的处理思路）。
    """
    name: str = Field(min_length=1, max_length=200)
    # ⚠️ `expected` 一律 `Optional` + `max_length=2000`：不设必填约束，
    #    否则**存量 items JSONB 回读即 422**（Pydantic 缺键报错）⇒ 模板列表直接打不开。
    expected: Optional[str] = Field(default=None, max_length=2000)  # ② 预期效果（已含原「备注」的判定标准语义）
    remark: Optional[str] = Field(default=None, max_length=2000)    # ③ 备注（仅 preconditions 使用）
    # ⚠️ 用 List[int] 而非 Optional：JSONB 里缺该键与写 [] 语义**相同**（都不属任何阶段）；
    #    默认 factory 让"没写"与"写了 []"在读取侧归一，避免前端拿到 None 再判空。
    stages: List[int] = Field(default_factory=list)


class CommissioningTemplateCreate(_NameStripped, BaseModel):
    category_id: int
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    # v2.5：编号/命名参数（no_prefix/no_start/no_length/device_name_pattern）不再随模板保存，
    # 只在「批量生成设备」入参（DeviceBatchIn）填写
    default_install_location: Optional[str] = Field(default=None, max_length=200)
    items: List[TemplateItemDef] = Field(default_factory=list)
    preconditions: List[TemplateItemDef] = Field(default_factory=list)  # 0~n 条可选（v2.4）
    remark: Optional[str] = Field(default=None, max_length=2000)
    # 适用物料（M:N、**非必选**，v1.6.1 §3.1）：只作选码时的候选初筛/排序，**不是硬校验** ——
    # 调试的设备不一定都是自己采购的（L1），所以它在任何地方都不得拦提交或装配。
    material_ids: List[int] = Field(default_factory=list)


class SharedTemplateCreate(_NameStripped, BaseModel):
    """**共享模板库**（池内模板）的创建入参 —— 无 `category_id`（池内模板不挂任何分类）。

    ⚠️ 刻意**不复用** `CommissioningTemplateCreate`：那个的 `category_id` 是**必填**，
       而池内模板的 `category_id` 恒为 NULL；两者混用会让「项目内 / 池内」两种语义
       在入口处就分不开。
    ⚠️ 池内模板**不能直接用于生成设备**（见 `docs/system_design_commissioning.md` v2.6）：
       设备定位需要 project_node_id + category_id 两个必填字段，而池内模板不属任何项目。
       要使用必须先 `POST /commissioning/templates/{id}/copy` 复制到某个项目的分类叶子。
    """
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    default_install_location: Optional[str] = Field(default=None, max_length=200)
    items: List[TemplateItemDef] = Field(default_factory=list)
    preconditions: List[TemplateItemDef] = Field(default_factory=list)
    remark: Optional[str] = Field(default=None, max_length=2000)
    material_ids: List[int] = Field(default_factory=list)  # 适用物料（非必选；随复制一起带走）


class TemplateCopyIn(_NameStripped, BaseModel):
    """把模板（池内或项目内）**复制**到某个项目分类叶子的入参。

    ⚠️ 复制是**值拷贝**：复制完与源模板再无关系（源后续改动不会同步过来），
       与本板块既有的「生成即快照」心智一致。
    """
    target_category_id: int
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)  # 缺省沿用源模板名


class TemplateBatchCopyIn(BaseModel):
    """**共享模板库**批量复制到**同一个**目标分类叶子的入参（R-0156）。

    ⚠️ 只选**一个**目标分类（2026-09-27 使用者拍板）：批量复制的痛点是「一次拷多个」，
       不是「一次拷到多处」；允许多目标会让「重名自动加后缀」退化成 N×M 的组合判定，
       而操作者真正要的是「把这几个一起搬进本项目的某个系统分类」。
    ⚠️ `template_ids` 在服务端**去重且保序**（`dict.fromkeys`）—— 同一个 id 重复提交
       只复制一份，不会因为前端勾选抖动凭空多出一份。
    """
    template_ids: List[int] = Field(min_length=1, max_length=200)
    target_category_id: int


class TemplateBatchCopyItem(BaseModel):
    """批量复制里**单条**的结果 —— 逐条汇报，整批不做回滚。

    - `status`：`copied` = 原名落库 / `renamed` = 目标分类已有同名、自动加后缀后落库 /
      `rejected` = 这一条没复制（原因见 `reason`）；
    - `new_id` / `new_name` 仅在这条已落库（`copied` / `renamed`）时才有值；
    - `name` 是**源**模板名（源模板已被删时为空串，此时靠 `template_id` 辨认）。
    """
    template_id: int
    name: str = ""
    status: Literal["copied", "renamed", "rejected"]
    reason: Optional[str] = None
    new_id: Optional[int] = None
    new_name: Optional[str] = None


class TemplateBatchCopyResult(BaseModel):
    """批量复制的汇总（前端照着它渲染结果弹窗：顶部计数 + 逐条明细）。"""
    target_category_id: int
    target_category_name: Optional[str] = None
    total: int = 0
    copied: int = 0     # 原名落库
    renamed: int = 0    # 自动加后缀后落库
    rejected: int = 0   # 未复制（停用 / 不存在 / 非池内 / 源内容不合法）
    items: List[TemplateBatchCopyItem] = Field(default_factory=list)


class CommissioningTemplateUpdate(_NameStripped, BaseModel):
    category_id: Optional[int] = None  # 迁移到同项目另一叶子分类
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    default_install_location: Optional[str] = Field(default=None, max_length=200)
    items: Optional[List[TemplateItemDef]] = None
    preconditions: Optional[List[TemplateItemDef]] = None  # None=不改；[]=清空（v2.4）
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=2000)
    # 适用物料 —— **全量替换语义**：只有请求里显式出现该键才替换（传 `[]` = 清空），
    # 不传 = 清单不动。⚠️ 改个模板名就把清单静默清空，是 PATCH 全量字段最容易踩的一脚
    # （同 `MaterialUpdate` 顶部注释的口径）。
    material_ids: Optional[List[int]] = None


class CommissioningTemplateRead(ORMModel):
    id: int
    # ⚠️ v2.6 起**必须可空**：共享模板库里的模板（is_shared=true）不挂任何分类，category_id 为 NULL。
    #    这里若继续写 `int`，池内模板一被读出就 Pydantic 校验失败 ⇒ 模板列表整页 500。
    category_id: Optional[int] = None
    name: str
    description: Optional[str] = None
    default_install_location: Optional[str] = None
    items: List[dict] = Field(default_factory=list)  # [{name, remark?}]
    preconditions: List[dict] = Field(default_factory=list)  # [{name, remark?}] 调试前置条件（v2.4）
    is_shared: bool = False  # v2.6：true = 池内模板（共享模板库，不属任何项目）
    is_active: bool = True
    remark: Optional[str] = None
    category_name: Optional[str] = None  # 便捷回填（模板管理页按项目分组展示）
    # 适用物料 id 列表（**非必选**；列表页由后端一次聚合填充，不做逐行懒加载）。
    # ⚠️ 不是 ORM 列 —— 由路由层显式赋值，所以有默认值，避免忘记填时校验失败。
    material_ids: List[int] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ---- 设备 ----
