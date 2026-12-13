"""调试管理项目树节点级 ACL 判定（S8 壳化：判定核心已收拢至共享树形引擎 app/acl_engine.py）。

本模块自 S8 起为**薄兼容壳**：对外函数/类名与签名一字不变，3 个调用方
（routers/commissioning、routers/attachments、mcp/visible）零改动。
判定逻辑全部走 TreeAclContext（术语与语义见 acl_engine 模块 docstring）：

- node_allowed ↔ 引擎 node_allowed（树未配置 default-open / 节点不存在放行 / ∈ 子树覆盖集）
- granted / tree_configured ↔ 引擎一等公民（Q8「授权即能力」显式覆盖集判定，不含开放树语义）
- visible_nodes ↔ 引擎 visible_nodes（无配置树 → None 全量可见）
- device_allowed / project_node_write_reason：本模块特有（设备宿主节点判定 / 写闸单一真源），
  原样保留。

R-0161 多调试阶段（2026-09-29）新增 ``stage_write_reason`` / ``build_stage_perm_rows``：
**兄弟函数，不是替代** —— 在项目级写闸之上再叠一层「阶段授权」（见该函数 docstring）。
⚠️ 它**只被** ``routers/commissioning.py`` 的 ``create_record`` / ``reopen`` 调用；
``attachments`` / ``mcp/visible`` 仍走项目级闸门，**零改动**（阶段是调试数据之下的细分，
"读附件"与"MCP 检索"都不属于"调试该阶段"这个动作）。

v2.1 拍板 Q8 语义（不变）：
- 授权粒度 = 任意项目树节点，作用域 = 该节点及其全部子孙（子树）；
- 读写分开：'read' = 子树内设备/记录/统计可见；'write' = 编辑/建删/批量生成/冻结迁移/reopen；
- 树级开关：某项目树内出现任何授权行 → 该树进入「授权白名单」模式（未配置授权的树
  保持开放：有全局 commissioning:read/write 即可访问）——保证零配置零影响；
- 仅存 grant，收回 = 删行；不留 deny。super-admin 恒直通（由调用方在模块级权限通过后
  传入；写闸内部另判 user:manage，见 project_node_write_reason）。

装载策略（spec 风险 R7，**明确不加进程级缓存、不动装载 SQL**）：
build_project_acl_from_db 全量 select（无 load_only/noload），经 TtlContextCache(ttl=None)
直通——每次调用都重建，因为写端点无失效调用点，进程级缓存会脏读。
**唯一的优化是「单请求 memo」**（2026-09-10，评审 P0-2(c) 同款手法）：调用方传一个 dict，
同一请求内的多处判定共用一次装载结果（归档列表逐行读闸 N→1）。语义不变（请求窗口内无 ACL
变更），且不引入任何失效钩子；跨请求仍是每次重建。用法见 build_project_acl_from_db。
"""
from __future__ import annotations

from typing import cast, Optional, Sequence

from .acl_engine import (
    ACCESS_ALL,  # noqa: F401  再导出：调用方从本模块导入，签名逐字不变
    ACCESS_READ,  # noqa: F401
    ACCESS_WRITE,  # noqa: F401
    TtlContextCache,
    TreeAclContext,
    _AclRowLike,
    _TreeNodeLike,
)

__all__ = [
    "ACCESS_ALL",
    "ACCESS_READ",
    "ACCESS_WRITE",
    "ProjectAclContext",
    "WRITE_DENY_CONFIGURED",
    "WRITE_DENY_NO_CODE",
    "WRITE_DENY_STAGE",
    "build_project_acl_from_db",
    "build_stage_perm_rows",
    "project_node_write_reason",
    "project_scope_write_reason",
    "stage_write_reason",
]


class ProjectAclContext(TreeAclContext):
    """兼容壳：node_allowed/granted/tree_configured/visible_nodes 全部走父类。"""

    @classmethod
    def build(cls, nodes: "Sequence[_TreeNodeLike]", rows: "Sequence[_AclRowLike]", **kwargs) -> "ProjectAclContext":
        """nodes: 带 .id/.parent_id 的序列；rows: 带 .user_id/.node_id/.access 的序列。"""
        return cast("ProjectAclContext", super().build(nodes, rows, row_node_attr="node_id", **kwargs))

    def device_allowed(self, user_id: int, device: object, access: str) -> bool:
        """设备判定：按设备宿主项目节点（device 须带 .project_node_id）。"""
        nid = getattr(device, "project_node_id", None)
        if nid is None:
            return True
        return self.node_allowed(user_id, nid, access)


# 直通缓存（ttl=None）：不缓存、每次重建 —— 见模块 docstring「装载策略」（风险 R7）
_project_cache: TtlContextCache["ProjectAclContext"] = TtlContextCache(None)

# 单请求内复用的 memo 键（调用方传 dict，见 build_project_acl_from_db 的 memo 参数）
_MEMO_KEY = "project_acl"


async def build_project_acl_from_db(db, memo: Optional[dict] = None) -> "ProjectAclContext":
    """从 DB 一次装载项目节点全量 + 授权全量 → 判定上下文（各路由共用，单一装载点）。

    装载 SQL 与 S8 前逐字相同（全量 select，无 load_only/noload、无进程级缓存）。

    ``memo``（可选）= **单次请求内**的复用容器：传入时按 ``_MEMO_KEY`` 缓存本次构建结果，
    供同一请求内的多处判定共享（典型：归档列表逐行读闸、附件循环写闸），把 N 次全量装载
    降为 1 次。生命周期严格限于一次请求 —— 该窗口内不做 ACL 变更，故与「每次重建」等价、
    不会脏读。不传 memo 时维持原有语义（每次调用都重建）。
    """
    from . import models
    from sqlalchemy import select

    if memo is not None:
        cached = memo.get(_MEMO_KEY)
        if cached is not None:
            return cached

    async def _build() -> "ProjectAclContext":
        nodes = (await db.execute(select(models.ProjectNode))).scalars().all()
        rows = (await db.execute(select(models.UserProjectPermission))).scalars().all()
        return ProjectAclContext.build(nodes, rows)

    ctx = await _project_cache.get_or_build(_build)
    if memo is not None:
        memo[_MEMO_KEY] = ctx
    return ctx


# ---- 写闸统一判定（v2.1 Q8「授权即能力」，router / 附件写闸 / 未来消费方共用同一真源） ----
WRITE_DENY_CONFIGURED = "无权操作该节点（其所在项目已配置授权，且未对您开放写权限）"
WRITE_DENY_NO_CODE = "无权限执行该操作（缺少 commissioning:write）"


async def project_scope_write_reason(
    db, user, root_id: int, memo: Optional[dict] = None
) -> Optional[str]:
    """**项目级**写判定：用户在该项目**内任一节点**有写覆盖即放行（子树粒度授权同样算数）。

    🔴 审计 P3-5（2026-10-03 修复）：`list_stages` 此前用 ``_StageProbe(项目根)`` 走
    ``project_node_write_reason(db, user, <项目根>)``，而**授权覆盖集是「向下展开」的**
    （`acl_engine.TreeAclContext.granted` = ``node_id in 覆盖集``，授权行挂在子节点时
    **不包含祖先**）⇒ **授权挂在子节点时**：
        list_stages 的 ``can_write`` = False（前端禁按钮）
        create_record 的逐设备判定（传设备宿主节点，落在覆盖集内）= 放行
    ⇒ **同一用户同一阶段，两个入口结论相反**（运行时实证，见 CHANGELOG 对照表）。

    ⇒ 本函数按**项目的正确语义**判：该用户在这个项目的**任何节点**有写覆盖 ⇒ 放行。
    这与逐设备判定**必然一致**（设备宿主节点 ∈ 项目内某节点），从而消灭矛盾。
    ⚠️ 刻意**不**放宽成「持 commissioning:write 码即放行」—— 那是另一套语义（开放树），
    由 `project_node_write_reason` 按 `tree_configured` 区分，两者不要混。
    """
    from .permissions import ADMIN_CODE, has_permission  # 局部导入：本模块仅依赖 models

    if has_permission(user, ADMIN_CODE):
        return None
    ctx = await build_project_acl_from_db(db, memo=memo)
    if ctx.granted_in_tree(user.id, root_id, ACCESS_WRITE):
        return None
    if has_permission(user, "commissioning:write") and not ctx.tree_configured(root_id):
        return None
    return WRITE_DENY_CONFIGURED if ctx.tree_configured(root_id) else WRITE_DENY_NO_CODE


async def project_node_write_reason(
    db, user, node_id: int, memo: Optional[dict] = None
) -> Optional[str]:
    """节点级写判定：返回 None = 放行，否则为 403 文案（单一真源，勿在各消费方另写一套）。

    - super-admin（user:manage）恒直通；
    - 目标节点落在该用户 write 覆盖集内（任意粒度授权行，作用域=子树）→ 放行，
      即使该用户仅有 commissioning:read 码——权限矩阵勾「写」即授子树内写能力；
    - 无显式覆盖：持 commissioning:write 码且所在树未配置授权（开放）→ 放行；
    - 其余（配置树未覆盖 / 无码无覆盖）→ 返回对应拒绝文案。

    ``memo`` 透传给 build_project_acl_from_db（同一次请求内多处写闸可复用同一上下文）。
    """
    from .permissions import ADMIN_CODE, has_permission  # 局部导入：本模块仅依赖 models

    if has_permission(user, ADMIN_CODE):
        return None
    ctx = await build_project_acl_from_db(db, memo=memo)
    if ctx.granted(user.id, node_id, ACCESS_WRITE):
        return None
    if has_permission(user, "commissioning:write") and not ctx.tree_configured(node_id):
        return None
    return WRITE_DENY_CONFIGURED if ctx.tree_configured(node_id) else WRITE_DENY_NO_CODE


# ---- 阶段级写闸（R-0161 多调试阶段；`stage_write_reason`） ----
WRITE_DENY_STAGE = "无权调试该阶段（未获该阶段的调试授权）"

# user_project_stage_permission 授权行的**单请求 memo 键**
# （与项目 ACL 的 _MEMO_KEY 分开：两者装载的表不同、失效节奏也不同）
_STAGE_MEMO_KEY = "stage_perm_rows"


async def build_stage_perm_rows(db, user_id: int, memo: Optional[dict] = None) -> frozenset:
    """一次取回该用户在 ``user_project_stage_permission`` 里的**全部** stage_id（集合）。

    单请求 memo（同 ``build_project_acl_from_db`` 手法）：同一请求内多次阶段写闸判定
    只查一次库（提交弹窗逐阶段判 ``can_write`` 的 N 次查询降为 1 次）。请求窗口内
    不做授权变更 ⇒ 与「每次重建」等价，不引入失效钩子、无脏读。
    """
    from . import models
    from sqlalchemy import select

    if memo is not None:
        cached = memo.get(_STAGE_MEMO_KEY)
        if cached is not None and cached[0] == user_id:
            return cached[1]

    rows = (
        await db.execute(
            select(models.UserProjectStagePermission.stage_id).where(
                models.UserProjectStagePermission.user_id == user_id
            )
        )
    ).scalars().all()
    out = frozenset(rows)
    if memo is not None:
        memo[_STAGE_MEMO_KEY] = (user_id, out)
    return out


async def stage_write_reason(
    db, user, device, stage_id: int, memo: Optional[dict] = None
) -> Optional[str]:
    """**阶段级**写判定：返回 None = 放行，否则为 403 文案。

    ⚠️ **两层，不是一层**（`R-0161` §12.5）：本函数是 ``project_node_write_reason`` 的**兄弟**
    而非替代 —— 它在项目级写权限**之上再叠一层**阶段授权，两步都过才放行：

    1. **项目写闸**（复用真源，不复制逻辑）：设备宿主节点要先可写；
    2. **阶段授权**：该用户在 ``user_project_stage_permission`` 里**显式**持有本 stage 的行。

    ⚠️ **刻意不做"继承项目写权限"**（`R-0161` §11.1 规则 R1，使用者 2026-09-29 拍板）：
    「调试权限需要**明确的单独授权**，包括新用户」⇒ 未配阶段 = **无**该阶段权限，**不是**继承。
    迁移 ``0067`` 的 #3 回填是**唯一一次**批量授权（给存量用户补），此后新建项目 / 新用户
    / 新阶段一律**不自动授权** —— 靠 §11.1 的三层「忘授权」提示兜底，而非靠隐式继承。
    ⇒ 若后人想在这里加「无行则继承」，**先回看 §11.1 R1**：那会推翻使用者的明确口径。

    ⚠️ **只读侧完全不受本函数约束**：看不见某阶段 = 前端按 ``can_write`` 禁按钮 + 后端 403；
    **读**（台账/统计/阶段进度）仍只由 ``commissioning:read`` 与项目 ACL 决定。

    消费方**仅** ``create_record`` 与 ``reopen``（含批量全重开）。⚠️
    ``routers/attachments.py`` / ``mcp/visible.py`` **零改动** —— 它们用的是项目级闸门，
    阶段是"调试数据"这一层之下的细分，附件与 MCP 检索不属于"调试该阶段"这个动作。
    """
    from .permissions import ADMIN_CODE, has_permission

    # 🔴 审计 P3-5（2026-10-03 修复）：原先无条件走
    #   `project_node_write_reason(db, user, device.project_node_id)`。
    #   当 `device` 是 `_StageProbe`（阶段级判定，**没有具体设备**，只有项目根）时，
    #   传项目根去问「单节点 granted」⇒ 授权挂在**子节点**时覆盖集不含根 ⇒ False
    #   ⇒ `list_stages.can_write=False`（前端禁按钮），
    #   而 `create_record` 传真实设备宿主节点（落在覆盖集内）⇒ **放行**
    #   ⇒ **同一用户同一阶段两个入口结论相反**（运行时已实证）。
    # ⇒ 现在按「项目内任一节点有写权限」判（`granted_in_tree`），
    #   它与逐设备判定**必然一致**（设备宿主节点本身就是项目内某节点）。
    if getattr(device, "_is_stage_probe", False):
        base = await project_scope_write_reason(db, user, device.project_node_id, memo=memo)
    else:
        base = await project_node_write_reason(db, user, device.project_node_id, memo=memo)
    if base:
        return base
    if has_permission(user, ADMIN_CODE):
        return None
    granted = await build_stage_perm_rows(db, user.id, memo=memo)
    if stage_id in granted:
        return None
    return WRITE_DENY_STAGE
