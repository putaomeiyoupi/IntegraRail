"""用户直连权限（已移除角色 RBAC 中间层）。

模型
----
用户最终权限 = ``users.permissions``（JSONB 字符串数组），不再经 role -> role_permissions
-> permissions 三跳查询。鉴权退化为一次内存判等，零额外 SQL。

单一真源
--------
``_CATALOG`` 是本项目**唯一**的权限码定义处（code / 中文标签 / 分组 三元组），
``PERMISSIONS`` / ``PERMISSION_GROUPS`` / ``PERMISSION_CATALOG`` / ``VALID_PERMISSION_CODES``
全部由它派生，杜绝 label 与 group 两份字典互相漂移。
**任何地方（API 校验、迁移清洗、seed、测试、前端）都必须从这里取权限码，禁止写第二份列表。**
前端一律通过 ``GET /permissions`` 动态拉取，不得硬编码。

权限码 (code) 语义（= ``_CATALOG`` 的声明顺序与分组，**共 31 码**；新增码必须同步本清单）：
  # 模块访问 —— ⚠️ 它**不是访问闸门**：后端**没有任何端点** require_permission("module:...")，
  #            它只驱动**前端门户卡片显隐**（``frontend/js/app.js`` 的 MODULES）；
  #            各模块的数据一律由模块内的 read / write 码守。
  #            ✅ 2026-09-26 起（R-0141）它在**授予侧**多了一条「组合自洽」约束：
  #               写入用户 / 模板权限时，只要出现某模块的层-2 码，就**必须同时带该模块的准入码**，
  #               否则 400（实现见 ``normalize_permissions`` 与 ``MODULE_MEMBER_CODES``）。
  #               ⚠️ 两件事别混：这是「票面不许自相矛盾」，**不是**「拿它当门禁」——
  #                 它既不参与任何 ``require_permission``，也拦不住有授予权的人**成对**授予。
  module:contract          访问合同管理
  module:library           访问资料库
  module:commissioning     访问调试管理
  module:warehouse         访问仓库管理
  module:material          访问物资主数据（2026-12-02 从合同域拆出的独立入口）
  # 看板统计
  dashboard:view           查看看板/统计
  # 供货合同（合同级 ACL 在其上再叠 ``(全局 ∪ grant) − deny``，见 app/contract_acl.py）
  supply:read              查看供货合同
  supply:write             编辑供货合同（含数量调整、发货、移交、计价、收款）
  # 采购合同（同上）
  purchase:read            查看采购合同
  purchase:write           编辑采购合同（含下单、到货、付款）
  # 物流执行 —— 全项目**仅 1 处**后端使用：``GET /purchase-contracts/candidate-items``
  #            的 ``require_any("purchase:read", "logistics:read")``（供供货下单时选对应采购合同）
  #   🔴 2026-11-13 由 ``logistics:write`` 改名：它**不授予任何写操作**，也**不是**任何写端点的
  #      门槛（发货/到货/移交 = 合同级 ``supply:write`` / ``purchase:write``）。旧名让目录、
  #      文档与实际能力长期不符，且诱导后来人把"执行类"权限当写权限用。
  #   ⚠️ 不变量：**合同写路径只认 supply:write / purchase:write**；不得再引入第二个写码。
  logistics:read           供货下单时读取采购候选（不授予发货/到货/移交）
  # 供需匹配
  match:write              供需匹配与支付匹配
  # 收付款 —— ⚠️ **本模块无独立权限码**：原 ``payment:read`` / ``payment:write`` 已于
  #            2026-09-11 **整体移除**（2026-08-08 Q2=A2a 撤掉独立 gate 后的收尾工作）。
  #            收付款端点一律走合同级依赖 ``make_contract_dep("{type}:read|write")``，
  #            实际闸门 = supply/purchase 各自的 read / write 码。
  #            **不要再新增 payment 码** —— 它会被 ``GET /permissions`` 下发到前端勾选矩阵，
  #            造成「可勾但不生效」的误导（详见 CHANGELOG 与 2026-09-11 记录）。
  # 往来单位
  party:read               查看客户/供应商
  party:write              编辑客户/供应商
  # 物资主数据（2026-12-02 从往来单位域拆出，R-0291 P0）
  #   ⚠️ 仓库/合同的下拉不要求本码，沿用调用方权限；只有物资模块自身入口才判 material:*。
  material:read            查看物资主数据
  material:write           编辑物资主数据
  # 系统管理
  user:manage              用户与权限管理（= 管理员判定依据 ADMIN_CODE）
  print_template_edit      打印模板编辑（打印管理-模板编辑，admin 内置且不可编辑）
  settings:manage          系统级设置（清洗与检索全组）—— **不是「只管 embedding」**：
                           向量化 / 图生文 / OCR 阅读顺序 / OCR 扫描 / 文档转写 / 表格结构化 /
                           切块 / 检索重排 / 数据出境清单，20+ 端点见 app/routers/settings.py；
                           另有**整库重清洗** app/routers/ingest.py::reclean_all
  mcp:plaintext            MCP 令牌读取明文（含 PII）。⚠️ 与 ``users.mcp_allow_plaintext`` 构成
                           **双重判定**（两者同时满足才放行明文，见 app/mcp/auth.py）；
                           撤销本码即自动失效，无需回清各账号的开关
  # 资料库（标签级 ACL 在其上再叠「全局码 AND 标签放行」，见 app/library_perm.py）
  library:read             查看资料库
  library:write            编辑资料库
  # 调试管理（0037，v2.1 定稿：门户码 module:commissioning 见上，操作码三级在此）
  commissioning:read       查看调试台账
  commissioning:write      编辑调试台账
  commissioning:report     调试报表导出
  # 多调试阶段（R-0161，0067）：阶段的**增删改**与阶段授权矩阵的**编排**。
  #   ⚠️ 它管的是「阶段这个东西本身」；**阶段内的调试数据**仍由 commissioning:write
  #      （并经 stage_write_reason 按阶段授权特化）守 —— 别把两者混为一谈。
  #   ⚠️ 只删阶段（deactivate）不需要本码、改阶段需要；口径见 routers/commissioning.py。
  commissioning:stage_manage  管理调试阶段
  # 仓库管理（0106，2026-11-05）：读写与高风险调账分离
  warehouse:read           查看仓库库存与单据
  warehouse:write          编辑仓库单据（出入库/调拨/盘点录入）
  # R-0261（2026-11-08，0118）：过账与制单分离 —— 内控上「制单人不得自己过账」，
  #   故入库/出库的 POST /post 单独由本码守；warehouse:write 只管建单/改草稿。
  warehouse:post           仓库单据过账（出入库）
  warehouse:adjust         盘点审核调账
  warehouse:config         仓库与库位档案维护

约定（跨文件，改动前必读）
--------------------------
1. 存储口径：去重 -> 字典序 ``sorted()`` 升序（``normalize_permissions``），
   与 ``app/database.py`` 迁移 SQL 的 ``jsonb_agg(DISTINCT x ORDER BY x)`` 完全一致。
2. ``GET /permissions`` 的返回顺序是 ``_CATALOG`` 的**声明顺序**（非字典序），
   供前端稳定分组展示 —— 与第 1 条的存储排序是两码事。
3. ``user.permissions`` 恒为 ``list[str]``，空权限是 ``[]``，永不为 ``None``
   （DB 侧 ``NOT NULL DEFAULT '[]'::jsonb``）；读取时仍建议 ``user.permissions or []`` 防御。
4. 管理员判定统一用 ``ADMIN_CODE``，禁止把 "user:manage" 字面量散落各处。
5. ``require_permission`` / ``require_any`` 的**签名保持不变**（全项目 80+ 处调用点零改动），
   本次仅改函数体，并去掉了不再需要的 ``db`` 依赖（每请求省一次 DB 往返）。
"""
import logging
from typing import Iterable, Optional

from fastapi import Depends, HTTPException, status

from .deps import get_current_user
from . import models

logger = logging.getLogger(__name__)

# (code, 中文标签, 分组) —— 声明顺序即 GET /permissions 的返回顺序与前端默认展示顺序
_CATALOG: tuple[tuple[str, str, str], ...] = (
    # 一级模块访问权限（门户按钮显隐 + 能否进入模块；二级为模块内操作权限）
    ("module:contract", "访问合同管理", "模块访问"),
    ("module:library", "访问资料库", "模块访问"),
    ("module:commissioning", "访问调试管理", "模块访问"),
    ("module:warehouse", "访问仓库管理", "模块访问"),
    # 物资主数据（2026-12-02 从合同域拆出）：P0 已拆端点，本码是它的**准入层**。
    #   ⚠️ 补它的原因：其余四模块都是「module 准入 + 层2 权限」，物资只有层2 ⇒ 会出现
    #      「有 material:read 却进不了门户」或「进得去但物资页 403」两种畸形组合。
    #   ⚠️ MODULE_SCOPE 自动派生「material:read ⇒ module:material」的 400 校验，无需另写规则。
    ("module:material", "访问物资主数据", "模块访问"),
    ("dashboard:view", "查看看板/统计", "看板统计"),
    ("supply:read", "查看供货合同", "供货合同"),
    ("supply:write", "编辑供货合同", "供货合同"),
    ("purchase:read", "查看采购合同", "采购合同"),
    ("purchase:write", "编辑采购合同", "采购合同"),
    ("logistics:read", "读取采购候选（下单联动）", "物流执行"),
    ("match:write", "供需与支付匹配", "供需匹配"),
    # 收付款无独立权限码（payment:read/write 于 2026-09-11 移除；闸门 = supply/purchase 的 read/write）
    ("party:read", "查看往来单位", "往来单位"),
    ("party:write", "编辑往来单位", "往来单位"),
    # 物资主数据（2026-12-02，R-0291 P0）：从「往来单位」域拆出。
    #   ⚠️ 拆分的理由：原物资端点寄生在 parties.py 且共用 party:*，导致「能改物资」
    #      必然获得客户/供应商写权限 —— 权限边界与业务边界不一致。
    #   ⚠️ 读取边界：仓库 /options/materials 与合同物料选择器**不要求**本码，沿用调用方权限；
    #      只有物资模块自身的读写入口才判 material:*（见 PLAN 文档 §4.3）。
    ("material:read", "查看物资主数据", "物资主数据"),
    ("material:write", "编辑物资主数据", "物资主数据"),
    ("user:manage", "用户与权限管理", "系统管理"),
    ("print_template_edit", "打印模板编辑", "系统管理"),
    # ⚠️ 显示名 2026-09-26 修正（R-0140）：本码守着**整组**清洗 / 检索参数 ＋ 整库重清洗，
    #    旧名把本码写成「只管 embedding 服务」（设置页当时确实只有 embedding）⇒ 会让管理员
    #    以为"不给它只是不能配向量化"，实际是整个设置页进不去。改名无需动前端（标签一律取自
    #    `GET /permissions`，前端禁硬编码）。
    ("settings:manage", "系统级设置（清洗与检索全组）", "系统管理"),
    # MCP 明文读取（0053，2026-09-18）：**能力**开关（能不能开），与 users.mcp_allow_plaintext
    # （**是否**开）构成双重判定。
    #   ⚠️ 口径（2026-09-25 用户拍板 **A**）：**内置 admin 持有全部目录码（含本码）**，
    #      其余账号默认**都不持有** ⇒ 默认脱敏仍被权限体系兜住。
    #      「持有能力码」≠「已开明文」：状态位 users.mcp_allow_plaintext 默认 false，
    #      单有这个码仍读不到明文（见 app/mcp/auth.py::plaintext_allowed 的双重判定）。
    #   ⚠️ 存量库的 admin 由迁移 `0062` 一次性补齐 —— `0053` 只加了码、**没写回填**，
    #      曾致「新库 21 项 / 老库 20 项」的静默漂移（见 TOPICS_contracts.md 同步点 ⑥）。
    ("mcp:plaintext", "MCP 令牌读取明文（含 PII）", "系统管理"),
    ("library:read", "查看资料库", "资料库"),
    ("library:write", "编辑资料库", "资料库"),
    # 调试管理（0037，v2.1 定稿：门户码 module:commissioning 见上，操作码三级在此）
    ("commissioning:read", "查看调试台账", "调试管理"),
    ("commissioning:write", "编辑调试台账", "调试管理"),
    ("commissioning:report", "调试报表导出", "调试管理"),
    # 多调试阶段（R-0161，0067）：阶段增删改 + 阶段授权矩阵编排。
    #   ⚠️ 与 commissioning:write 分工：本码管「阶段」本体，write 管「阶段内的调试数据」。
    #   ⚠️ sales / viewer 角色预设**不含**本码（见下方 DEFAULT_ROLE_PERMISSIONS，§11.4 B11）。
    ("commissioning:stage_manage", "管理调试阶段", "调试管理"),
    # 仓库管理（2026-11-05，新板块）：读 / 写 / 过账 / 盘调 / 档案 五档
    #   ⚠️ adjust 单列：盘点审核会直接改库存金额，属高风险动作，不能混在 write 里
    #   （否则"能开出入库单的人"就能清账，且事后只剩一条流水可查）。
    #   ⚠️ post 单列（R-0261，0118）：内控要求「制单人与过账人分离」——
    #      写类码能建单/改草稿，但把草稿变成库存变动必须另有本码。
    ("warehouse:read", "查看仓库库存与单据", "仓库管理"),
    ("warehouse:write", "编辑仓库单据（出入库/调拨/盘点录入）", "仓库管理"),
    ("warehouse:post", "仓库单据过账（出入库）", "仓库管理"),
    ("warehouse:adjust", "盘点审核调账", "仓库管理"),
    ("warehouse:config", "仓库与库位档案维护", "仓库管理"),
)

# 权限码 -> 中文标签。**值类型保持 dict[str, str] 不变**（向后兼容既有调用方）。
PERMISSIONS: dict[str, str] = {code: label for code, label, _group in _CATALOG}

# 权限码 -> 分组名（前端按分组渲染勾选矩阵）
PERMISSION_GROUPS: dict[str, str] = {code: group for code, _label, group in _CATALOG}

# GET /permissions 的响应体（纯常量，不查 DB）
PERMISSION_CATALOG: list[dict[str, str]] = [
    {"code": code, "label": label, "group": group} for code, label, group in _CATALOG
]

# 白名单：写入 users.permissions 前的唯一校验依据
VALID_PERMISSION_CODES: frozenset[str] = frozenset(PERMISSIONS)

# 管理员权限码（「最后管理员保护」与迁移期硬校验都以它为准）
ADMIN_CODE: str = "user:manage"

# admin 账号是系统内置超级管理员（seed 创建、JWT fail-closed 直通 sub=admin）。
# ⚠️ 定义放这里而不是 `routers/auth_users.py`（2026-12-06 分层修复）：
#    启动审计（`app/lifespan.py` 的 admin 缺码检查）要按该用户名查账号，常量若留在
#    路由层，基础设施层就只能 `from .routers.auth_users import ...` —— 分层倒置。
PROTECTED_ADMIN_USERNAME: str = "admin"

# 模块访问码 -> 该模块的**口径**：``gates`` = 真正决定「看不看得见内容」的读类权限码；
# ``groups`` = 该模块在权限目录里覆盖哪些分组（前端据此把「模块未准入」标到对应分组上）。
#
# ⚠️ 为什么需要这张表：``module:*`` 只驱动前端门户卡片显隐、**不是访问闸门**（见上「单一真源」段）；
#    而「给了模块入口却没给读权限」是**允许**的组合（结果是「进得去、但页面是空的」）。
#    前端用户管理页用它做三件事：① 渲染准入表的「实际闸门」列；② 双向一致性提醒；
#    ③ 下半权限表里把「未准入模块」的分组压暗。
# ⚠️ **这是派生事实，不是新真源**：真源是各模块端点上的 ``require_permission(...)`` /
#    ``make_contract_dep("{type}:read|write")``。改任一模块的读闸门时**必须同步本表** ——
#    守卫 ``tests/api/test_permission_module_scope.py`` 会核对「gates 都在 _CATALOG 中、
#    且都不是 module: 码」「groups 都是 _CATALOG 里出现过的分组名」「每个 module 码都有且仅有一条」。
# ⚠️ gates 只列**读**类码：写类码不决定「看不看得见」，混进来会让提醒文案失真。
MODULE_SCOPE: dict[str, dict[str, tuple[str, ...]]] = {
    "module:contract": {
        # ⚠️ 「看板统计」2026-09-26 起归入本模块（R-0139，**使用者拍板**）：看板就是合同管理主界面
        #    顶部那 4 列统计卡（`index.html` 的 `#dashboard`），它是本模块的**一个区域**、不是独立入口
        #    ⇒ 授 `dashboard:view` 必须同时给 `module:contract` —— 这条**不需要另写规则**，
        #    R-0141 那条不变量（成员码 ⇒ 准入码）会自动强制它。
        # ⚠️ **刻意不把 `dashboard:view` 放进 gates**：gates 的语义是「缺了就整块看不见内容」——
        #    前端拿它算「准入开、闸门全 0 ⇒ 能进却什么都看不到」的提醒；把看板塞进去会让
        #    「只有看板权限、合同读码全无」的账号**不再触发那条提醒**，而那种账号确实看不到合同。
        #    看板是模块内的一个区域，不是整模块的闸门。
        "gates": ("supply:read", "purchase:read", "party:read"),
        "groups": ("供货合同", "采购合同", "物流执行", "供需匹配", "往来单位", "看板统计"),
    },
    "module:library": {
        "gates": ("library:read",),
        "groups": ("资料库",),
    },
    "module:commissioning": {
        "gates": ("commissioning:read",),
        "groups": ("调试管理",),
    },
    "module:warehouse": {
        "gates": ("warehouse:read",),
        "groups": ("仓库管理",),
    },
    "module:material": {
        "gates": ("material:read",),
        "groups": ("物资主数据",),
    },
}

# 模块访问码 -> **层-2 成员码集合**（该模块名下有哪些权限码）。
#
# ⚠️ **由 MODULE_SCOPE + PERMISSION_GROUPS 派生，不是第二份清单** —— 改 MODULE_SCOPE 的 groups
#    本表自动跟着变，所以它**不构成新的"同步点"**（这正是选派生而非手写的原因）。
# ⚠️ 它是 R-0141 那条「组合自洽」约束的判据来源：见 ``assert_module_admission``。
MODULE_MEMBER_CODES: dict[str, frozenset[str]] = {
    mod: frozenset(
        code for code, group in PERMISSION_GROUPS.items() if group in set(spec["groups"])
    )
    for mod, spec in MODULE_SCOPE.items()
}


# ------------------------------------------------------------------
# 分层混合「模块包模式」（WP12 / D10=A）：只做**派生**，不新增权限码、不改运行时判定
# ------------------------------------------------------------------
# 非 `:read` 命名但属只读查看的码；新增此类码须登记于此（守卫 test_permission_bundles.py）。
READ_BUNDLE_EXTRA: frozenset[str] = frozenset({"dashboard:view"})

# 敏感动作（D10=A）：默认**不随模块「可操作」自动授予**，须管理员显式单独勾选。
#   warehouse:post          仓库过账（制单/过账分离 R-0261）
#   warehouse:adjust        盘点审核调账（直接改库存金额）
#   warehouse:config        仓库/库位档案维护
#   commissioning:stage_manage 调试阶段编排
#   user:manage             用户与权限管理（= 管理员判定 ADMIN_CODE）
#   print_template_edit     打印模板编辑
#   settings:manage         系统级设置（清洗/检索/重清洗）
#   mcp:plaintext           MCP 令牌读取明文（含 PII）
SENSITIVE_CODES: frozenset[str] = frozenset({
    "warehouse:post", "warehouse:adjust", "warehouse:config", "commissioning:stage_manage",
    "user:manage", "print_template_edit", "settings:manage", "mcp:plaintext",
})

# 模块包：按 MODULE_SCOPE 声明顺序、_CATALOG 目录顺序派生。**不含** module:* 准入码本身。
MODULE_BUNDLES: dict[str, dict[str, tuple[str, ...]]] = {}
for _mod, _spec in MODULE_SCOPE.items():
    _members = [c for c, _l, _g in _CATALOG if c in MODULE_MEMBER_CODES[_mod]]
    _read = tuple(c for c in _members if c.endswith(":read") or c in READ_BUNDLE_EXTRA)
    _sens = tuple(c for c in _members if c in SENSITIVE_CODES)
    _op = tuple(c for c in _members if c not in _read and c not in _sens)
    MODULE_BUNDLES[_mod] = {"read": _read, "operate": _op, "sensitive": _sens}

# 系统管理码：不属于任何模块分组且非「模块访问」的目录码（永远独立显式勾选）。
_MODULE_GROUPS = {g for _s in MODULE_SCOPE.values() for g in _s["groups"]}
SYSTEM_CODES: tuple[str, ...] = tuple(
    c for c, _l, g in _CATALOG if g != "模块访问" and g not in _MODULE_GROUPS
)


def bundle_state(codes: Iterable[str], module: str) -> str:
    """当前权限集合与模块三态标准包的比对（仅测试/文档用，不参与运行期鉴权）。

    - ``none``：无模块准入且无该模块成员码；
    - ``read``：有准入，成员码恰为只读包；
    - ``operate``：有准入，只读+操作包齐全，且只多出敏感码（敏感项另见 sensitive 计数）；
    - ``custom``：其余（缺读码、只有部分写码、有码无准入等）。
    """
    owned = set(codes or [])
    b = MODULE_BUNDLES.get(module)
    if b is None:
        return "none"
    read, operate, sensitive = set(b["read"]), set(b["operate"]), set(b["sensitive"])
    members = read | operate | sensitive
    got = owned & members
    if module not in owned and not got:
        return "none"
    if module not in owned:
        return "custom"
    if got == read:
        return "read"
    if read <= got and operate <= got and (got - read - operate) <= sensitive:
        return "operate"
    return "custom"


def assert_module_admission(codes: Iterable[str]) -> None:
    """校验「模块准入」与「模块内权限」的组合自洽（R-0141），不自洽则抛 400。

    不变量（**单向蕴含**）：
        「集合里出现某模块的层-2 权限」 ⇒ 「该模块的准入码也必须在集合里」

    反方向（有准入、没给任何层-2 权限）**不拦** —— 那是"进得去但页面空"，属既有提醒管的范围。

    为什么需要（R-0141 的原始指控）：前端把「模块未准入 ⇒ 层 2 不可勾选」做成了硬禁用，
    而后端对这个组合零约束 ⇒ 前端等于**造了一条后端不存在的规则**：绕过前端直接调 API 就能造出
    「库里有 ``library:read``、却没有 ``module:library``」的账号 —— 这种账号在界面上被压暗 + 禁用，
    **管理员看不出它其实有权限**，会据"我关过准入"做出错误的安全判断。
    ⇒ 现把同一条约束落到**后端唯一写入入口**上，二者同向（"前端禁止、后端不管"的错位消失）。

    ⚠️ **这不是访问控制**：它不参与任何 ``require_permission``，也不限制"谁能授予什么"
    （持有 ``user:manage`` 者本来就能**成对**授予，那是他的职权）。它管的是"票面不得自相矛盾"。

    Args:
        codes: 已经过 ``normalize_permissions`` 规范化（去重 + 白名单）的权限码序列。

    Raises:
        HTTPException: 存在「有层-2 权限、却无对应准入码」的模块时，400 + 中文 detail（列出全部）。
    """
    owned = set(codes)
    problems: list[str] = []
    for mod, members in sorted(MODULE_MEMBER_CODES.items()):
        present = sorted(owned & members)
        if present and mod not in owned:
            problems.append(
                f"{'、'.join(present)} 需要先有 {mod}（{PERMISSIONS[mod]}）"
            )
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="权限组合不自洽：" + "；".join(problems),
        )

# ---------------------------------------------- 模块内权限的「读写耦合」（R-0147）
# 不变量（使用者 2026-09-26 定调，2026-11-28 复核为**全模块**口径）：
#   ① 有写 ⇒ 必须有对应读（能改却看不见 = 权限给了却没效果，属 R-0137 同族）；
#   ② 取消写 ⇒ **允许**保留读（只读账号是正当配置，不得双向联动）；
#   ③ 取消读 ⇒ 必须同步取消写（读没了写就不该留；不允许落库成"有写无读"）。
#   ③ 的两个落点：前端 `users.js::edOnChange` 连带取消勾选；后端
#   `normalize_permissions(strict=True)` 拒绝保存（400，不静默丢权限）。
#   合同级另有闭包（`contract_acl.effective_contract_codes`）= "不可见即不可改"。
#
# ⚠️ **派生优先，不手写清单**：`X:write` 的前缀同名读码存在时自动成对
#    （supply / purchase / party / library / commissioning 五组都是这种命名）；
#    其余**写类码 / 非 read 命名的读类码**必须显式登记 —— 判据是「它改数据，
#    而看数据用的是另一个码」。目前五条：
#    · `commissioning:report`（调试报表导出，按同族规则也属"读"；使用者 2026-09-26 拍板「算」）
#    · `commissioning:stage_manage`（阶段的增删改；阶段列表 GET 要 `commissioning:read`
#      ⇒ 单给本码等于"能建阶段却进不去台账"）
#    · `warehouse:post`（过账，R-0261）：过账要用单据界面，单给过账码却看不到单据
#      等于"票面上给了权力、实际上点不了"，同属 R-0137 那族
#    · `warehouse:adjust`（盘点审核调账）：要先看到盘点单与账面数才能审
#    · `warehouse:config`（仓库 / 库位档案维护）：要先看到仓库列表才能维护
#      （后两条 2026-11-28 复核补登：此前漏配 ⇒ 可配出"能改库存金额 / 能建仓，
#        却看不到任何库存与仓档案"的账号）
#
# ⚠️ `match:write` **刻意不在此表**：它的读侧是**合同级**的 `supply:read` /
#    `purchase:read`（取决于被匹配的那两份合同，不是全局 1:1 关系，映射成任一个都会误伤
#    procurement-only / supply-only 账号）。其"无读即无写"由
#    `contract_acl.effective_contract_codes` 的闭包保证；`tests/api/test_module_admission_contract.py`
#    的完整性守卫把它列为唯一显式例外，新增写类码必须在该守卫里表态。
# ⚠️ 前端 `frontend/js/users.js` 有一份**同义镜像**（勾 write 时自动勾 read 用）。
#    守卫 `tests/api/test_module_admission_contract.py::test_js_read_implied_mirror_matches_backend`
#    会逐字核对两份显式表 ⇒ **别只改一边**。
_READ_IMPLIED_EXPLICIT: dict[str, str] = {
    "commissioning:report": "commissioning:read",
    "commissioning:stage_manage": "commissioning:read",
    "warehouse:post": "warehouse:read",
    "warehouse:adjust": "warehouse:read",
    "warehouse:config": "warehouse:read",
}


def _derive_read_implied() -> dict[str, str]:
    """派生「写类码 → 它的读类码」，再并入手写的那几条。

    派生部分只覆盖 `X:write → X:read` 同名成对的五组；显式表收两类：
    ① 非 read/write 命名的**读类**码（`commissioning:report`）；
    ② 不叫 `:write` 但会改数据的**写类**码（`warehouse:post/adjust/config`、
       `commissioning:stage_manage`）—— 这些码的页面入口由各自 read 码守，必须成对。
    """
    out: dict[str, str] = {}
    for code in VALID_PERMISSION_CODES:
        if code.endswith(":write"):
            read = code[: -len("write")] + "read"
            if read in VALID_PERMISSION_CODES:
                out[code] = read
    # 显式表里的两端都必须真实存在（改名会让它静默失效 ⇒ 守卫会核对）
    out.update(
        {w: r for w, r in _READ_IMPLIED_EXPLICIT.items()
         if w in VALID_PERMISSION_CODES and r in VALID_PERMISSION_CODES}
    )
    return out


#: 写类（及其它"读类但非 read 命名"）权限码 → 它隐含要求的读类码。**派生**，不是第二份清单。
READ_IMPLIED_BY: dict[str, str] = _derive_read_implied()


def assert_read_implied(codes: Iterable[str]) -> None:
    """校验「编辑权限 ⇒ 查看权限」的成对（R-0147），不自洽则抛 400。

    不变量（**单向蕴含**）：
        「集合里出现 ``X:write``（或显式读类码，如 ``commissioning:report``）」
        ⇒ 「``X:read`` 也必须在集合里」

    反方向（只给 read、不给 write）**允许** —— 只读账号是正当配置。

    为什么需要：目录里 5 组码都是 read/write 成对存在，但此前**前后端都不强制**
    ⇒ 能配出「能改却看不见」的账号：写端点（`X:write`）能过，列表/详情页却 403（要 `X:read`）
    —— 正是 R-0137 那族"权限给了却没效果"，只是从"准入 / 入口"换到了"读 / 写"这一维。

    ⚠️ 它同样**不是访问控制**：不参与任何 ``require_permission``，只管"票面不得自相矛盾"。

    Raises:
        HTTPException: 存在「有编辑权限、却无对应查看权限」的码时，400 + 中文 detail（列出全部）。
    """
    owned = set(codes)
    problems: list[str] = []
    for write_code, read_code in sorted(READ_IMPLIED_BY.items()):
        if write_code in owned and read_code not in owned:
            problems.append(
                f"{write_code} 需要同时有 {read_code}（{PERMISSIONS.get(read_code, read_code)}）"
            )
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="权限组合不自洽（有编辑权限却没有查看权限）：" + "；".join(problems),
        )


# MCP 明文读取权限码（0053，2026-09-18）：决定某账号**能否**开 MCP 明文；
# 「**是否**开」= ``users.mcp_allow_plaintext``。两者构成**双重判定**（同时满足才放行明文），
# 见 ``app/mcp/auth.py::plaintext_allowed``。管理员开关某账号时也要用它做前置校验
# （未授予本码就打开开关 ⇒ 静默无效，故路由层直接 400）。
MCP_PLAINTEXT_CODE: str = "mcp:plaintext"

# 演示账号 -> 默认权限集合（seed 时直接写入 users.permissions，可在界面中调整）。
# ⚠️ **键 = 演示账号的用户名，不代表岗位**（2026-11-13 使用者定调：账号不按角色分类，
#    历史上的 sales/purchase/finance/viewer 只是早期随手取的名字，已统一改为 demo1..demo4）。
#    每个键注释的是**这组权限能做什么**，不是"这个人是什么职位"。
DEFAULT_USER_PERMISSIONS: dict[str, list[str]] = {
    # 一级模块权限：admin 全量；其余演示账号均可进合同管理（module:contract）
    "admin": list(PERMISSIONS.keys()),
    # demo1：供货合同读写 + 现场调试读写 + 仓库只读（权限最宽的非 admin 演示账号）
    # demo1 额外带 logistics:read：它是唯一做「供货下单」的演示账号，缺该码会导致
    # 「对应采购合同 / 按组件采购」下拉 403 → 显示"加载失败"（2026-11-13 实测）。
    "demo1": ["module:contract", "module:commissioning", "module:warehouse", "dashboard:view", "supply:read", "supply:write", "party:read", "module:material", "material:read", "match:write", "logistics:read", "commissioning:read", "commissioning:write", "commissioning:report", "warehouse:read"],
    # demo2：采购合同读写 + 资金匹配写
    "demo2": ["module:contract", "dashboard:view", "purchase:read", "purchase:write", "party:read", "module:material", "material:read", "match:write"],
    # demo3：两侧合同只读 + 资金匹配写（无 party:read，看不到往来单位/物资库）
    "demo3": ["module:contract", "dashboard:view", "supply:read", "purchase:read", "match:write"],
    # demo4：全模块只读（合同/调试/仓库都是 read，不含任何写码）
    "demo4": ["module:contract", "module:commissioning", "module:warehouse", "dashboard:view", "supply:read", "purchase:read", "party:read", "module:material", "material:read", "commissioning:read", "warehouse:read"],
}


def normalize_permissions(
    codes: Optional[Iterable[str]],
    *,
    strict: bool = True,
) -> list[str]:
    """把任意权限码集合规范化为「去重 + 白名单过滤 + 字典序升序」的**新** list。

    这是 API 侧写入 ``users.permissions`` 的唯一入口，其输出口径与
    ``app/database.py`` 迁移 SQL 的 ``jsonb_agg(DISTINCT x ORDER BY x)`` 严格一致，
    保证「迁移来的用户」与「API 改过的用户」数组顺序不会漂移。

    Args:
        codes: 待规范化的权限码序列；``None`` 视为空集合。
        strict: ``True``（默认，**API 写入场景**）做**三道**校验：未知权限码抛 400（列出全部）、
            **模块准入 ↔ 模块内权限**的组合自洽（``assert_module_admission``，R-0141）、
            以及**编辑权限 ↔ 查看权限**的成对（``assert_read_implied``，R-0147）。
            ``False``（迁移 / 清洗 / 预置场景）**三道都不做**、只静默丢弃未知码 ——
            历史库既可能残留已下线的权限码（如 QA 造的 ``qa:ghost``），也可能存在
            「有层-2 权限但没准入码」的存量行（准入是后加的功能）⇒ 此时不该让整次清洗失败。

    Returns:
        规范化后的权限码列表（**永远是新对象**，可直接整体赋值给 JSONB 列）。

    Raises:
        HTTPException: ``strict=True`` 且（存在未知权限码 **或** 组合不自洽）时，400 + 中文 detail。
    """
    items = [str(c).strip() for c in (codes or []) if str(c).strip()]
    invalid = sorted({c for c in items if c not in VALID_PERMISSION_CODES})
    if invalid and strict:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"存在非法权限码：{', '.join(invalid)}",
        )
    result = sorted({c for c in items if c in VALID_PERMISSION_CODES})
    # ⚠️ 顺序不能反：先挡住非法码，再做组合自洽校验 —— 否则报错文案里会混进
    #    「某个根本不存在的码属于某模块」这种误导性解释。
    # ⚠️ 两道自洽校验也**有先后**：先「准入 ↔ 成员」（R-0141），再「写 ↔ 读」（R-0147）——
    #    前者是模块级、后者是模块内，先报模块级的更贴近管理员实际要补的那一步。
    if strict:
        assert_module_admission(result)
        assert_read_implied(result)
    return result


# 系统内置权限模板（2026-08-31）：权限集合与演示账号同源（DEFAULT_USER_PERMISSIONS），
# 新建用户时一键填充。预置由迁移 0044 负责；ensure_system_permission_templates() 供
# seed 共享同一实现），name 存在即跳过，绝不覆盖管理员在界面上调整过的模板权限。
_SYSTEM_TEMPLATES: list[tuple[str, str, str]] = [
    ("商务专员", "系统内置：与演示账号 demo1 权限一致", "demo1"),
    ("采购专员", "系统内置：与演示账号 demo2 权限一致", "demo2"),
    ("财务专员", "系统内置：与演示账号 demo3 权限一致", "demo3"),
    ("只读查看员", "系统内置：与演示账号 demo4 权限一致", "demo4"),
]


async def ensure_system_permission_templates(db) -> list[str]:
    """幂等预置 4 个系统内置权限模板，返回本次新建的模板名列表。

    - 迁移 0044 负责建库时预置（``SEED_ON_START=false`` 也有模板）；seed 只做幂等重跑，
      保证模板存在（permission_templates 表已由迁移 0021 / create_all 建好）；
    - name 存在即跳过（**绝不覆盖**管理员在界面上调整过的模板权限）；
    - created_by 记录 admin 用户 id（存在时）；全新空库（尚无任何用户）为 NULL；
    - 函数内部自行 commit（有新建才提交；调用方 session 中不应有未决的待提交对象）。
    """
    from sqlalchemy import select

    admin_user = await db.scalar(select(models.User).where(models.User.username == "admin"))
    admin_id = admin_user.id if admin_user else None
    created: list[str] = []
    for tpl_name, tpl_desc, preset in _SYSTEM_TEMPLATES:
        existing = await db.scalar(
            select(models.PermissionTemplate).where(models.PermissionTemplate.name == tpl_name)
        )
        if existing:
            continue
        tpl_perms = normalize_permissions(DEFAULT_USER_PERMISSIONS.get(preset, []), strict=False)
        db.add(models.PermissionTemplate(
            name=tpl_name, description=tpl_desc,
            permissions=tpl_perms, is_system=True, created_by=admin_id,
        ))
        created.append(tpl_name)
    if created:
        await db.commit()
    return created


def has_permission(user: models.User, code: str) -> bool:
    """判断用户是否拥有某权限码（统一入口，避免各处重复写 or [] 防御）。"""
    return code in (user.permissions or [])


def _warn_unknown_codes(where: str, codes: Iterable[str]) -> None:
    """把不在 ``_CATALOG`` 中的权限码记为警告（不抛异常，避免拖垮启动）。

    权限码写错（如 ``supply:wirte``）不会报错，只会让该接口对**所有人**恒 403，
    且现象与「确实没授权」完全一致，线上极难定位。此处在启动阶段就把它喊出来。
    """
    unknown = sorted({c for c in codes if c not in VALID_PERMISSION_CODES})
    if unknown:
        logger.warning(
            "%s 引用了未在 _CATALOG 中定义的权限码：%s —— 该依赖将对所有用户恒返回 403，"
            "请核对拼写或先在 _CATALOG 中登记",
            where, ", ".join(unknown),
        )


def require_any(*codes: str):
    """返回一个依赖：当前用户拥有给定权限码中的任意一个即可通过。

    ⚠️ 签名与全部调用点保持不变；改造后不再需要 ``db`` 参数（零额外 SQL）。

    防呆（务必保留）：不传任何 code 时，``set(codes) & owned`` 恒为空集，该依赖会对
    **包括管理员在内的所有人**永久返回 403，且 detail 里的权限清单是空串
    （"需要以下权限之一："），排查时毫无线索。这是纯粹的调用方笔误，不存在合法用途，
    因此在**构造依赖时**（= 路由模块 import 时 = 应用启动时）直接抛 ValueError 快速失败，
    而不是留到运行期变成一个看起来"权限没配对"的 403。

    Raises:
        ValueError: 未传入任何权限码时，在应用启动阶段立即抛出。
    """
    if not codes:
        raise ValueError(
            "require_any() 必须至少传入一个权限码：不传会使该接口对所有用户恒返回 403。"
            "若某接口本就只需「已登录」而不需要具体权限，请直接依赖 get_current_user。"
        )
    _warn_unknown_codes(f"require_any({', '.join(codes)})", codes)

    async def checker(
        user: models.User = Depends(get_current_user),
    ) -> models.User:
        owned = set(user.permissions or [])
        if not (set(codes) & owned):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"无权限（需要以下权限之一：{', '.join(codes)}）",
            )
        return user

    return checker


def require_permission(code: str):
    """返回一个 FastAPI 依赖，校验当前用户是否拥有指定权限码。

    ⚠️ 签名与全部调用点保持不变；改造后不再需要 ``db`` 参数（零额外 SQL）。
    权限不进 JWT，每请求现读 DB 行 -> 管理员改权后对方**下一个请求即生效**，无需重登。

    防呆：与 ``require_any`` 同口径，空码 / 纯空白同样是恒 403 的笔误，启动时即失败。

    Raises:
        ValueError: ``code`` 为空或纯空白时，在应用启动阶段立即抛出。
    """
    if not code or not str(code).strip():
        raise ValueError(
            "require_permission() 的权限码不能为空：空码会使该接口对所有用户恒返回 403。"
            "若某接口本就只需「已登录」，请直接依赖 get_current_user。"
        )
    _warn_unknown_codes(f"require_permission({code})", [code])

    async def checker(
        user: models.User = Depends(get_current_user),
    ) -> models.User:
        if code not in (user.permissions or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"无权限执行该操作（缺少 {code}）",
            )
        return user

    return checker
