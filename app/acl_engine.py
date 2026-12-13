"""树形 ACL 引擎（S8 归一化）：library_perm / commissioning_perm 共享判定核心。

语义（两套现状引擎逐行等价的部分，全部收拢于此；见 docs/spec_s8_acl_dedup_2026-09-09.md）：
- 授权粒度 = 任意树节点，作用域 = 该节点及其全部子孙（子树，OR 并集）；
- 树级开关：某树出现任一授权行 → 该树进入「授权白名单」模式（配置树）；
  未配置授权的树保持开放（default-open per tree，零配置零影响）；
- 读写分开（access ∈ {'read','write'}）；无 DENY（全项目唯一有 DENY 的是
  contract_acl，其平铺语义不并入本引擎，理由见 spec §2.4）；
- 节点不存在 → 放行（防历史数据误伤）；树深 guard<200 防环。

本层只做纯计算，不碰 db/session、不碰 FastAPI；DB 装载与缓存策略由
各薄壳（app/library_perm.py / app/commissioning_perm.py）持有。

术语表（三模块统一口径，防止未来第四套引擎出现）：
- 子树覆盖集：授权节点的子孙全集（含自身），作用域的基本单位；
- 配置树：出现任一授权行的树根（configured_roots），进入白名单模式；
- default-open：未配置树保持开放（未配置即拒绝是未来可选项，见 TreeAclPolicy）；
- granted 显式判定：仅查覆盖集成员，不含「开放树」语义（Q8「授权即能力」专用）。
"""
from __future__ import annotations

import asyncio
import time
from typing import (
    Awaitable,
    Callable,
    Dict,
    Generic,
    Iterable,
    List,
    NamedTuple,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
    TypeVar,
)

ACCESS_READ = "read"
ACCESS_WRITE = "write"
ACCESS_ALL = (ACCESS_READ, ACCESS_WRITE)

# 树深 / 祖先上溯防环 guard（与现状两套引擎逐字一致）
_TREE_GUARD = 200


class TreeAclPolicy(NamedTuple):
    """引擎行为开关（当前两个使用方取值相同，留出未来分化点，禁止无声扩大）。"""

    # 未配置树开放（default-open per tree）；False = 未配置即拒绝（未来可选项）
    default_open_when_unconfigured: bool = True


class _TreeNodeLike(Protocol):
    """树节点契约：只要有 id 与 parent_id 就能建 ACL 上下文。

    ⚠️ R-0320：原签名写的是 `Sequence[object]` —— mypy 于是把元素当 object，
    访问 `.id` 全部报 attr-defined。Protocol 表达真实契约，调用方不需要继承任何基类。
    """
    id: int
    parent_id: Optional[int]


class _AclRowLike(Protocol):
    """授权行契约：user_id + access（节点列名由 `row_node_attr` 动态指定，走 getattr）。"""
    user_id: int
    access: Optional[str]


class TreeAclContext:
    """一次装载的判定上下文（纯内存数据）。

    字段与现状 LibraryAclContext / ProjectAclContext 逐字段相同：
    parent_of / children_of / root_of / grant_map / configured_roots。
    """

    def __init__(self, policy: TreeAclPolicy = TreeAclPolicy()) -> None:
        self.policy = policy
        self.parent_of: Dict[int, Optional[int]] = {}          # node_id -> parent_id
        self.children_of: Dict[int, List[int]] = {}            # node_id -> [child ids]
        self.root_of: Dict[int, int] = {}                      # node_id -> 树根 id
        self.grant_map: Dict[Tuple[int, str], Set[int]] = {}   # (user_id, access) -> 覆盖节点集
        self.configured_roots: Set[int] = set()                # 有任一授权行的树根

    # ---------------- 构建 ----------------
    @classmethod
    def build(
        cls,
        nodes: Sequence[_TreeNodeLike],
        rows: Sequence[_AclRowLike],
        *,
        row_node_attr: str = "tag_id",
        policy: TreeAclPolicy = TreeAclPolicy(),
    ) -> "TreeAclContext":
        """nodes: 带 .id/.parent_id 的序列；rows: 带 .user_id/.{row_node_attr}/.access。

        唯一的调用方差异点就是 row_node_attr（'tag_id' | 'node_id'）；
        授权指向已不存在节点 → 跳过（FK 已挡，双保险）。
        """
        ctx = cls(policy)
        for n in nodes:
            ctx.parent_of[n.id] = n.parent_id
            if n.parent_id is not None:
                ctx.children_of.setdefault(n.parent_id, []).append(n.id)

        def _root_of(tid: int) -> int:
            cur: int = tid
            guard = 0
            while guard < _TREE_GUARD:
                _p = ctx.parent_of.get(cur)
                if _p is None:   # R-0320：.get() 与 [] 是两次取值，mypy 不会跨取值收窄
                    break
                cur = _p
                guard += 1
            return cur

        for tid in ctx.parent_of:
            ctx.root_of[tid] = _root_of(tid)

        # 授权行 → 覆盖集（作用域 = 授权节点的子孙集）
        for r in rows:
            acc = str(r.access or ACCESS_READ).strip().lower()
            if acc not in ACCESS_ALL:
                continue
            node_id = getattr(r, row_node_attr)
            if node_id not in ctx.parent_of:  # 授权指向已不存在节点（FK 双保险）
                continue
            ctx.configured_roots.add(ctx.root_of[node_id])
            cov = ctx.grant_map.setdefault((r.user_id, acc), set())
            cov.update(ctx._desc_set(node_id))
        return ctx

    def _desc_set(self, node_id: int) -> Set[int]:
        """node_id 及其全部子孙（作用域=子树，防环）。"""
        out: Set[int] = {node_id}
        stack = list(self.children_of.get(node_id, []))
        while stack:
            c = stack.pop()
            if c in out:
                continue
            out.add(c)
            stack.extend(self.children_of.get(c, []))
        return out

    # ---------------- 判定（两套引擎的公共语义） ----------------
    def _coverage(self, user_id: int, access: str) -> Set[int]:
        return self.grant_map.get((user_id, access), set())

    def node_allowed(self, user_id: int, node_id: int, access: str) -> bool:
        """单节点判定：节点不存在→放行；树未配置→按 policy（default-open）；否则 ∈ 覆盖集。"""
        root = self.root_of.get(node_id)
        if root is None:
            return True  # 节点已不存在：按放行处理（防历史数据误伤）
        if root not in self.configured_roots:
            return self.policy.default_open_when_unconfigured  # 该树未配置授权
        return node_id in self._coverage(user_id, access)

    def multi_allowed(self, user_id: int, node_ids: Iterable[int], access: str) -> bool:
        """多节点 AND 判定：空集（或全 None）→ True；否则逐节点 node_allowed。

        = library「文件的所有标签都须通过」的泛化；对 commissioning 传单元素
        等价 node_allowed（OR 语义本就是单节点判定）。
        """
        ids = [t for t in node_ids if t is not None]
        if not ids:
            return True
        return all(self.node_allowed(user_id, t, access) for t in ids)

    def granted(self, user_id: int, node_id: int, access: str) -> bool:
        """节点是否落在该用户该 access 的**显式授权覆盖集**内（不含「开放树」语义）。

        供写操作门禁区分「凭授权行放行」与「凭全局码放行」（v2.1 Q8：授权即能力）。

        ⚠️ 覆盖集是**向下展开**的：授权行挂在子节点时**不包含祖先**
        ⇒ ``granted(user, 根节点, …)`` 会是 False。**这不是 bug，是子树的定义**；
        需要「项目内任一节点有写权限」语义时请用 :meth:`granted_in_tree`。
        """
        return node_id in self._coverage(user_id, access)

    def granted_in_tree(self, user_id: int, root_id: int, access: str) -> bool:
        """该用户在这棵树（``root_id`` 所辖）**任一节点**是否有该 access 的覆盖。

        与 :meth:`granted` 的区别：``granted`` 判**单节点**，本方法判**整棵树**。
        二者的差异只在「授权挂在子节点、而查询方问的是根/祖先」时显现
        —— 那时 ``granted`` 为 False 而本方法为 True。

        ⚠️ 2026-10-03 新增（审计 P3-5）：用于「阶段级写闸」——阶段挂项目上、判定时
        没有具体设备，只能问项目 ⇒ 必须用本方法，否则「授权挂子节点」时
        `list_stages.can_write` 与 `create_record` 的逐设备判定**结论相反**。
        """
        cov = self._coverage(user_id, access)
        if not cov:
            return False
        for nid in cov:
            if self.root_of.get(nid) == root_id:
                return True
        return False

    def tree_configured(self, node_id: int) -> bool:
        """节点所在树是否已进入授权白名单模式（出现任一授权行）。"""
        root = self.root_of.get(node_id)
        return root is not None and root in self.configured_roots

    def visible_nodes(self, user_id: int, access: str) -> Optional[Set[int]]:
        """用户可见的节点集。

        返回 None 表示「全量可见」（无任何配置树）；否则为开放树全部节点 ∪
        配置树中覆盖集节点及其祖先（保证树形展示不断链）。
        """
        if not self.configured_roots:
            return None
        vis: Set[int] = set()
        for tid in self.parent_of:
            root = self.root_of[tid]
            if root not in self.configured_roots:
                vis.add(tid)  # 开放树节点全可见
        cov = self._coverage(user_id, access)
        # 覆盖集节点 + 逐级祖先（仅配置树内，防环 guard）
        for tid in cov:
            cur: Optional[int] = tid
            guard = 0
            while cur is not None and guard < _TREE_GUARD:
                if self.root_of.get(cur) in self.configured_roots:
                    vis.add(cur)
                cur = self.parent_of.get(cur)
                guard += 1
        return vis


# --------------------------------------------------------------------------
# 进程级 TTL 缓存（S2 语义泛化，见 spec §2.2）：双检锁 + monotonic 时钟 + 显式失效。
# library_perm 用 TTL=30.0s；commissioning_perm 传 ttl=None 表示直通不缓存
# （写端点无失效调用点，缓存会脏读 —— spec 风险 R7，优化留待独立任务）。
# --------------------------------------------------------------------------
_C = TypeVar("_C")


class TtlContextCache(Generic[_C]):
    """进程级 TTL 缓存：同一时刻仅一份上下文，并发重建由 asyncio.Lock 双检收敛。

    与 S2 现实现（app/library_perm.py 2026-09-09 版）逐项一致：
    - 锁外先查（无锁快路径）→ 拿锁后再查一次（双检，防并发重复重建）；
    - 时钟用 time.monotonic()（不受系统时间跳变影响）；
    - invalidate() 清上下文并归零时间戳，下次请求重建。
    """

    def __init__(self, ttl_sec: Optional[float]) -> None:
        self._ttl = ttl_sec
        self._ctx: Optional[_C] = None
        self._cached_at: float = 0.0
        self._lock = asyncio.Lock()

    def _fresh(self, now: float) -> bool:
        """缓存是否命中：有上下文且（ttl 为 None 时永不命中；否则未过期）。"""
        if self._ctx is None:
            return False
        return self._ttl is not None and (now - self._cached_at) < self._ttl

    async def get_or_build(self, builder: Callable[[], Awaitable[_C]]) -> _C:
        """命中则返回缓存上下文；否则（并发下仅一次）执行 builder 重建并缓存。

        ttl=None 直通：每次调用都重建，不缓存（commissioning_perm 现状语义）。
        """
        if self._ttl is None:
            return await builder()
        now = time.monotonic()
        if self._fresh(now):
            return self._ctx  # type: ignore[return-value]
        # 双检防止并发首个请求重复重建（FastAPI 单进程单 event loop 实际竞争极少）
        async with self._lock:
            now = time.monotonic()
            if self._fresh(now):
                return self._ctx  # type: ignore[return-value]
            ctx = await builder()
            self._ctx = ctx
            self._cached_at = time.monotonic()
            return ctx

    def invalidate(self) -> None:
        """写端点调：上下文变更后清缓存，下次请求重建。协程安全。"""
        self._ctx = None
        self._cached_at = 0.0
