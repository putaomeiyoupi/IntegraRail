"""调试 · 统计（R-0336 4B：从 commissioning.py 按域拆出）。"""
"""调试管理 API（v2.4 调试前置条件 + v2.3 冻结单维化 + v2.1.2 模板快照，2026-09-08）

蓝图：docs/system_design_commissioning.md v2.1 + v2.2 + v2.3 + v2.4 变更块。关键语义速记：
- 双树：项目树 project_nodes（任意深度，根=项目）+ 每项目一棵系统分类树
  commissioning_categories（任意深度，叶子挂模板）。
- 设备 = 一张调试表格：挂 项目树叶子 × 该项目分类树叶子；status={pending,passed,failed}；
  passed=最近一次提交全项通过=调试完成（锁定）；reopen 可重开一轮。
- 模板快照（v2.1.2）：批量生成设备时复制模板 items 为设备 items 快照；此后模板增/改/删
  均不影响已生成设备（提交轮次/修订以设备快照为准）；删模板不再被设备引用阻断
  （devices.template_id FK ON DELETE SET NULL）。⚠️ 推翻 v2.1「模板 items 变更只影响后续
  提交轮次」的活引用设计（用户拍板 2026-09-08「生成即快照」）。
- 调试前置条件（v2.4）：模板 preconditions（JSONB [{name,remark?}]，0~n 可选，行样式同
  调试项）→ 批量生成设备时随快照复制（devices.preconditions）；调试提交时先逐条勾选
  「确认」（纯展示勾选，UI 门禁），**不计入「全项通过」推导、不随记录落库、不进历史明细**。
- 冻结/滞留（v2.3 单维，用户拍板 2026-09-08）：**各树只管自己的直接资源**——
  · 项目树：宿主叶子节点加子层 → 该节点直接设备冻结（frozen_node，唯一冻结维度），
    要求迁移设备；与生成这些设备的模板无关、与分类树无关；解冻 = 删子层恢复叶子 /
    relocate 迁到叶子节点（只清 frozen_node）。
  · 分类树：宿主叶子分类加子层 → 只**滞留该分类下的模板**（模板冻结：不可再用于生成，
    可迁移到叶子分类恢复）；**不再冻结设备**（原 `devices.frozen_cat` 列已随迁移 `0002` 删除）。
  ⚠️ 推翻 v2.2「双维度独立（分类维度也冻结设备）」与 v2.1.1「仅分类冻结设备」：
  冻结概念收窄到设备所在的项目树；模板侧用「滞留」表达（v2.1.1 起既有的提示机制）。
- 调试记录 = 一轮提交：逐调试项 result → commissioning_record_items（逐轮快照）；
  record.result 全项推导；devices.status 与最近一次记录同事务同步。
- 编号/命名（v2.5）：模板**不保存** no_prefix/no_start/no_length/device_name_pattern——
  设备 code/name 由「批量生成设备」入参即时生成（前缀必填、起始缺省 1、补零可空、
  名称规则 {SEQ}/{NO} 可空）；记录号 record_no 走 numbering "CR"。
- 权限：commissioning:read/write/report + 项目树节点级 ACL（任意节点+子树，
  app/commissioning_perm.py；super-admin 直通；未配置授权树开放）。
铁律（见 DEV_CODING_GUIDE §3.3）：写操作 commit 必须在其全部回写之后一次性执行。
"""
from typing import Any, cast, Dict, List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models
from ..constants import (
    COMMISSIONING_FAILED,
    COMMISSIONING_PASSED,
    COMMISSIONING_PENDING,
    COMMISSIONING_STATUS_ZH,
)
from ..database import get_db
from ..permissions import require_any





from .commissioning import (
    _active_stages_of_project, _get_category, _get_node, _items_of_stage,
    _visible_node_ids,
)
from .comm_location import location_path_map, location_subtree_ids

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ============================== 6. 统计 ==============================
_STATUS_NAMES = COMMISSIONING_STATUS_ZH


def _stats_zero_row() -> dict:
    """统计行零值：设备数口径（count/pending/...）+ 调试点位口径（points/pt_*）双轨。"""
    return {"count": 0, "pending": 0, "passed": 0, "failed": 0, "frozen": 0,
            "points": 0, "pt_pending": 0, "pt_passed": 0, "pt_failed": 0, "pt_frozen": 0}


def _stats_acc_device(r: dict, d) -> None:
    """单台设备计入一行：设备数与调试点位双口径同事务累计。

    点位 = 设备 items 快照长度（调试模板调试项数量；手工建档无 items 计 0）。
    """
    pts = len(d.items or [])
    r["count"] += 1
    r[d.status] += 1
    r["points"] += pts
    r["pt_" + d.status] += pts
    if d.is_frozen:
        r["frozen"] += 1
        r["pt_frozen"] += pts


def _stats_dim_val(d, dim: str):
    if dim == "category":
        return d.category_id
    if dim == "template":
        return d.template_id
    if dim == "location":
        return d.location_id
    if dim == "status":
        return d.status
    if dim == "stage":
        return d.stage_id
    return d.project_node_id


class _StageDevView:
    """统计用「**设备 × 阶段**」视图（`group_by` 含 `stage` 时的累加主体）。

    为什么必须造这个 shim（`R-0161` §12.6 / §12.9.1）：统计的**唯一累加点**是
    ``_stats_acc_device``（四种维度共享、单/交叉共用）。阶段维度的语义是
    「**每台设备在每个阶段算一次**」，而 ``_stats_acc_device`` 的入参形状是"一台设备"——
    如果在这里分叉出第二套累加逻辑，就会复制 60 行且必然与主路径漂移。
    ⇒ 做法：把「设备 × 阶段」**也伪装成一台设备**（``status`` 取该阶段自己的结论、
    ``items`` 取该阶段子集、其余维度照抄宿主设备），喂进**同一个** ``_stats_acc_device``。

    ⚠️ **`points` 口径**（§9-B9）：``points`` = 该阶段在本设备下的**项数**。同一项若同属两阶段
    （``stages:[1,3]``）⇒ 会在两个阶段**各计一次** ⇒ **跨阶段相加以后不可直接相加**。
    这是**有意**的（"阶段实例项数"），前端脚注必须说明。
    """

    __slots__ = ("stage_id", "stage_name", "items", "status", "is_frozen",
                 "project_node_id", "category_id", "template_id", "location_id")

    def __init__(self, dev, stage_id: int, status: str, items: list) -> None:
        self.stage_id = stage_id
        self.stage_name = None  # 名称由调用方另填（组装 parts 时用）
        self.items = items
        self.status = status
        self.is_frozen = dev.is_frozen
        self.project_node_id = dev.project_node_id
        self.category_id = dev.category_id
        self.template_id = dev.template_id
        self.location_id = dev.location_id   # 2026-12-16：位置维度透传宿主设备的位置节点


def _stage_dev_views(devs, roots: Dict[int, int], stages_by_project: Dict[int, list],
                     states_by_device: Dict[int, Dict[int, str]]) -> List["_StageDevView"]:
    """把设备集合展开成「设备 × 阶段」视图列表（**只含该阶段在本设备下有项的**）。

    ⚠️ 只展开「有项的阶段」：无项的阶段不可提交、也不该出现在统计里（否则零值行淹没表）。
    ⚠️ 阶段取**其所属项目根**的启用阶段（设备可挂任意深度节点 ⇒ 一律上溯到根，§3.3）。
    """
    out: List[_StageDevView] = []
    for d in devs:
        root = roots.get(d.project_node_id, d.project_node_id)
        for s in stages_by_project.get(root, []):
            items = _items_of_stage(d.items, s.id)
            if not items:
                continue
            st = states_by_device.get(d.id, {}).get(s.id) or "pending"
            v = _StageDevView(d, s.id, st, list(items.values()))
            v.stage_name = s.name
            out.append(v)
    return out


async def _roots_of_nodes(db, node_ids) -> Dict[int, int]:
    """批量求「节点 → 项目根」映射（一次装载全表，避免逐节点上溯的 N 次查询）。"""
    rows = (await db.execute(
        select(models.ProjectNode.id, models.ProjectNode.parent_id))).all()
    parent = {nid: pid for nid, pid in rows}
    out: Dict[int, int] = {}
    for nid in set(node_ids):
        cur = nid
        seen = set()
        while parent.get(cur) is not None and cur not in seen:
            seen.add(cur)
            cur = parent[cur]
        out[nid] = cur
    return out


def _group_devs_by_root(devs, roots: Dict[int, int]) -> Dict[int, list]:
    """按「项目根」归组设备（stage 维取阶段集合的键是项目根，不是宿主节点）。"""
    out: Dict[int, list] = {}
    for d in devs:
        out.setdefault(roots.get(d.project_node_id, d.project_node_id), []).append(d)
    return out


def _exclude_non_active(devs: "Sequence") -> tuple:
    """统计口径：**排除已作废与已停用**设备，返回 ``(保留列表, 排除统计)``。

    🔴 2026-10-10：作废（`is_void`）与停用（`is_active=false`）的设备**都不算工作量**
       ⇒ 「本阶段需调试 N 台」「完成率」的分母必须排除它们，否则分母解释不了。
    ⚠️ **作废优先**：已作废设备恒为停用（不变式），若不排作废会把它们**重复计进停用**
       ⇒ 报表上「已排除 N 台作废设备，M 台停用设备」两个数字会重叠。
    ⚠️ 返回值用 tuple 而非全局缓存：全局缓存会**跨请求串**（并发下另一用户的统计覆盖自己的）。
    """
    kept, n_void, n_inactive = [], 0, 0
    for d in devs:
        if d.is_void:
            n_void += 1
        elif not d.is_active:
            n_inactive += 1
        else:
            kept.append(d)
    return kept, {"void": n_void, "inactive": n_inactive}


async def _cat_subtree_ids(db, cat_id: int) -> set:
    """分类子树 id 集（含自身；选分支 → 其下全部叶子）。"""
    cat = await _get_category(db, cat_id)
    allc = (await db.execute(select(models.CommissioningCategory).where(
        models.CommissioningCategory.project_id == cat.project_id))).scalars().all()
    ch: Dict[int, list] = {}
    for c in allc:
        if c.parent_id is not None:
            ch.setdefault(c.parent_id, []).append(c.id)
    out = {cat.id}
    stack = [cat.id]
    while stack:
        cur = stack.pop()
        for cid in ch.get(cur, []):
            if cid not in out:
                out.add(cid)
                stack.append(cid)
    return out


async def _node_subtree_ids(db, node_id: int) -> set:
    """项目树子树 id 集（含自身）。"""
    alln = (await db.execute(select(models.ProjectNode))).scalars().all()
    ch: Dict[int, list] = {}
    for n in alln:
        if n.parent_id is not None:
            ch.setdefault(n.parent_id, []).append(n.id)
    out = {node_id}
    stack = [node_id]
    while stack:
        cur = stack.pop()
        for nid in ch.get(cur, []):
            if nid not in out:
                out.add(nid)
                stack.append(nid)
    return out


@router.get("/stats/excluded")
async def stats_excluded(
    node_id: Optional[int] = None,
    category_id: Optional[int] = None,
    location_id: Optional[int] = None,
    template_id: Optional[int] = None,
    template_ids: Optional[str] = None,
    status: Optional[str] = None,
    stage_ids: Optional[str] = None,
    void_kinds: Optional[str] = None,
    include_inactive: bool = False,
    include_void: bool = False,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """**统计排除量**（2026-10-10）—— 前端在报表上显示「已排除 N 台作废设备，M 台停用设备」。

    🔴 **独立端点而非把计数塞进 `/stats` 的返回体**：`/stats` 的返回形状是
       「单维返数组 / 多维返 dict」（历史形状，`§12.6`），塞字段会破坏既有契约与前端取值。
       独立端点 = 零破坏 ⇒ 统计口径变化对既有渲染**完全无感**。
    ⚠️ 只统计**当前权限可见**的设备（与 `/stats` 同一套 `_visible_node_ids` 口径），
       否则 ACL 受限用户会看到「排除 N 台」而那 N 台他根本无权查看 ⇒ 数字对不上。
    """
    # B5-21：与 /stats **同一组筛选参数**（复用 _stats_scope；apply_void=False 先拿未按
    # void_kinds 裁的候选集，再按本次 void_kinds 计算「被排除」量）
    devs, _dims, _vis = await _stats_scope(
        db, user, group_by="status", node_id=node_id, category_id=category_id,
        location_id=location_id, template_id=template_id, template_ids=template_ids,
        status=status, void_kinds=None, include_inactive=False, include_void=False,
        apply_void=False,
    )
    if stage_ids and stage_ids.strip():
        try:
            _wanted = {int(x) for x in stage_ids.split(",") if x.strip()}
        except ValueError:
            raise HTTPException(422, "stage_ids 须为逗号分隔的阶段ID")
        if _wanted:
            devs = [d for d in devs if any(_items_of_stage(d.items, sid) for sid in _wanted)]
    kept = _apply_void_kinds(devs, void_kinds, include_inactive, include_void)
    kept_ids = {id(d) for d in kept}
    excluded = [d for d in devs if id(d) not in kept_ids]
    return {
        "excluded_void": sum(1 for d in excluded if d.is_void),
        "excluded_inactive": sum(1 for d in excluded if not d.is_void and not d.is_active),
        "total_scope": len(devs),
    }


def _stats_by_status(devs: list) -> dict:
    """单维 status（历史形状 + points），从 :func:`_stats_single_dim` 抽出。"""
    from collections import Counter
    # R-0320：`c` 在本函数前面是 CommissioningCategory，复用会让 mypy 把 Counter 当它
    st_cnt = Counter(d.status for d in devs)
    frozen = sum(1 for d in devs if d.is_frozen)

    def _pt(pred) -> int:
        return sum(len(d.items or []) for d in devs if pred(d))

    return {
        "pending": st_cnt.get("pending", 0), "passed": st_cnt.get("passed", 0),
        "failed": st_cnt.get("failed", 0), "frozen": frozen,
        "points": sum(len(d.items or []) for d in devs),
        "pt_pending": _pt(lambda d: d.status == COMMISSIONING_PENDING),
        "pt_passed": _pt(lambda d: d.status == COMMISSIONING_PASSED),
        "pt_failed": _pt(lambda d: d.status == COMMISSIONING_FAILED),
        "pt_frozen": _pt(lambda d: d.is_frozen),
    }


def _stats_by_stage(
    devs: list, *, stage_names: Dict[int, str], stage_needed: Dict[int, int],
) -> list:
    """单维 stage（设备 × 阶段），不做跨阶段合计。"""
    # 阶段维单维：一行 = 一个阶段，行内 status 分档 = 该阶段自己的结论分布
    # ⚠️ 每行附 `stage_needed`（该阶段有项的**设备数**）⇒ 前端渲染「本阶段需调试 N 台」小计。
    # ⚠️ 不做跨阶段合计（一台设备跨多阶段，叠加无意义；points 亦然，§9-B9）。
    rows_s: Dict[int, dict] = {}
    # R-0320：devs 在部分分支是纯 Device（无 stage_id），只有展开后的 shim 才有
    for d in devs:
        r = rows_s.setdefault(d.stage_id, _stats_zero_row())
        _stats_acc_device(r, d)
    out_s = []
    for sid, r in rows_s.items():
        r["stage_id"] = sid
        r["stage_name"] = stage_names.get(sid, f"#{sid}")
        r["stage_needed"] = stage_needed.get(sid, 0)
        out_s.append(r)
    out_s.sort(key=lambda x: x["stage_id"])
    return out_s


async def _stats_by_template(db: AsyncSession, devs: list) -> list:
    """单维 template。"""
    rows_t: Dict[int, dict] = {}
    for d in devs:
        if d.template_id is None:
            continue
        r = rows_t.setdefault(int(d.template_id), _stats_zero_row())
        _stats_acc_device(r, d)
    tids = [t for t in rows_t if t is not None]
    names = {}
    if tids:
        names = {t.id: t.name for t in (await db.execute(
            select(models.CommissioningTemplate).where(
                models.CommissioningTemplate.id.in_(tids)))).scalars().all()}
    out = []
    for tid, r in rows_t.items():
        r["template_id"] = tid
        r["template_name"] = names.get(tid) if tid else "(手工建档)"
        out.append(r)
    return out


async def _stats_by_category(
    db: AsyncSession, devs: list, *, category_id: Optional[int], rollup: bool,
) -> list:
    """单维 category（rollup 时收敛到选中分类）。"""
    rows_t: Dict[int, dict] = {}
    # 🔴 2026-10-21（`R-0219`）：`rollup` + 选了分类 ⇒ **只出选中分类一行**（整棵子树的汇总），
    #    不按设备各自的叶子分类分行（否则等于把「子分类统计信息」又摊开）。
    #    ⚠️ `devs` 已被 `category_id` 子树裁剪过（该筛选对所有维度生效）⇒ 直接归并即可。
    cat_key = category_id if (rollup and category_id is not None) else None
    for d in devs:
        r = rows_t.setdefault(cat_key if cat_key is not None else d.category_id,
                            _stats_zero_row())
        _stats_acc_device(r, d)
    cids = list(rows_t)
    names = {}
    if cids:
        names = {c.id: c.name for c in (await db.execute(
            select(models.CommissioningCategory).where(
                models.CommissioningCategory.id.in_(cids)))).scalars().all()}
    out = []
    for cid, r in rows_t.items():
        r["category_id"] = cid
        r["category_name"] = names.get(cid, f"#{cid}")
        out.append(r)
    return out


async def _stats_by_location(db: AsyncSession, devs: list) -> list:
    """单维 location（2026-12-16）：按设备绑定的位置节点分组；未绑定归入「(未设置位置)」。

    位置名用**全路径**（多顶级根/同名不同位置可区分，与设备台账展示同口径）。
    """
    rows_l: Dict[Optional[int], dict] = {}
    for d in devs:
        r = rows_l.setdefault(d.location_id, _stats_zero_row())
        _stats_acc_device(r, d)
    lids = [i for i in rows_l if i is not None]
    paths = await location_path_map(db, lids) if lids else {}
    out = []
    for lid in sorted(rows_l, key=lambda x: (x is None, x or 0)):
        r = rows_l[lid]
        r["location_id"] = lid
        r["location_name"] = (paths.get(lid, f"#{lid}") if lid is not None else "(未设置位置)")
        out.append(r)
    return out


async def _stats_by_node(
    db: AsyncSession, devs: list, *, node_id: Optional[int], vis: Optional[set], rollup: bool,
) -> list:
    """单维 node（子树递归聚合）。"""
    # gb == node：给定 node_id（或全部根）的子树递归聚合
    # 🔴 2026-10-21（`R-0219`）：`rollup` = 只出选中节点一行的汇总（父节点口径）。
    if node_id is None:
        roots_q = select(models.ProjectNode).where(models.ProjectNode.parent_id.is_(None))
        if vis is not None:   # B5-22：未选节点时只返回可见项目根
            roots_q = roots_q.where(models.ProjectNode.id.in_(vis))
        roots = (await db.execute(roots_q)).scalars().all()
        scope_nodes = list(roots)
    else:
        root = await _get_node(db, node_id)
        if vis is not None and node_id not in vis:
            raise HTTPException(403, "无权查看该节点")
        alln = (await db.execute(select(models.ProjectNode))).scalars().all()
        ids = {root.id}
        changed = True
        while changed:
            changed = False
            for n in alln:
                if n.parent_id in ids and n.id not in ids:
                    ids.add(n.id)
                    changed = True
        # 🔴 `rollup`：**只聚合选中节点这一个**（数值 = 整棵子树汇总）。
        #    ⚠️ 必须**自己裁 `devs` 并把它们全部挂到选中节点** ——
        #    ① 上方按子树裁设备的分支带 `not with_node` 条件，而这里 `with_node` 为真
        #       （group_by=node）⇒ 那段没跑 ⇒ 不裁的话 `dev_by_node` 里还留着全库设备；
        #    ② 更关键：`scope_nodes` 收敛为 `[root]` ⇒ `child_map` 为空 ⇒ `_agg(root)` 只会
        #       累加 `dev_by_node[root]`（本节点**直属**设备）⇒ **子节点的设备全丢**。
        #       ⇒ 裁剪后把子树内所有设备统一挂到 root 下，才能得到「整棵子树汇总」。
        #    （多维交叉分支不需要这两刀：那边的 `with_node` 循环逐节点判 `d.project_node_id in sub`。）
        if rollup:
            devs = [d for d in devs if d.project_node_id in ids]
        scope_nodes = [root] if rollup else [n for n in alln if n.id in ids]
    dev_by_node: Dict[int, list] = {}
    if rollup and node_id is not None:
        # 子树内全部设备归到选中节点名下（见上方注记②）
        dev_by_node[root.id] = list(devs)
    else:
        for d in devs:
            dev_by_node.setdefault(d.project_node_id, []).append(d)
    # 后序聚合（子 → 父）
    child_map: Dict[int, list] = {}  # if/else 两分支各定义一次，非 bug
    for n in scope_nodes:
        if n.parent_id is not None:
            child_map.setdefault(n.parent_id, []).append(n.id)
    by_id = {n.id: n for n in scope_nodes}
    name_by = {n.id: n.name for n in scope_nodes}
    agg: Dict[int, dict] = {}

    def _agg(nid: int) -> dict:
        if nid in agg:
            return agg[nid]
        acc = {"node_id": nid, "node_name": name_by.get(nid, f"#{nid}"), "children": [],
               **_stats_zero_row()}
        for c in child_map.get(nid, []):
            acc["children"].append(_agg(c))
            for k in ("count", "pending", "passed", "failed", "frozen",
                      "points", "pt_pending", "pt_passed", "pt_failed", "pt_frozen"):
                acc[k] += acc["children"][-1][k]
        for d in dev_by_node.get(nid, []):
            _stats_acc_device(acc, d)
        agg[nid] = acc
        return acc

    return [_agg(n.id) for n in scope_nodes]


async def _stats_single_dim(
    db: AsyncSession,
    devs: list,
    gb: str,
    *,
    stage_names: Dict[int, str],
    stage_needed: Dict[int, int],
    vis: Optional[set],
    node_id: Optional[int],
    category_id: Optional[int],
    rollup: bool,
) -> dict | list:
    """单维度统计（status / stage / template / category / node），从 :func:`stats` 抽出。

    行为与抽取前逐字一致；`devs` 已在主函数完成可见性、void_kinds、状态、模板、
    子树与阶段筛选。
    """
    # ---------- 单维度（历史形状 + points 追加）----------
    if gb == "status":
        return _stats_by_status(devs)
    if gb == "stage":
        return _stats_by_stage(devs, stage_names=stage_names, stage_needed=stage_needed)
    if gb == "template":
        return await _stats_by_template(db, devs)
    if gb == "category":
        return await _stats_by_category(db, devs, category_id=category_id, rollup=rollup)
    if gb == "location":
        return await _stats_by_location(db, devs)
    return await _stats_by_node(db, devs, node_id=node_id, vis=vis, rollup=rollup)


async def _stats_multi_rows(
    db: AsyncSession,
    devs: list,
    dims: list[str],
    *,
    with_node: bool,
    node_id: Optional[int],
    vis: Optional[set],
    rollup: bool,
    category_id: Optional[int],
    stage_names: Dict[int, str],
    stage_needed: Dict[int, int],
) -> list[dict]:
    """多维度交叉统计（≥2 维），从 :func:`stats` 抽出；行为与抽取前逐字一致。"""
    name_by: Dict[int, str] = {}
    scope_nodes: list = []
    name_by, scope_nodes, child_map = await _stats_multi_scope(
        db, node_id=node_id, vis=vis, rollup=rollup, with_node=with_node,
    )
    rows: Dict[tuple, dict] = {}

    def _acc(key_parts, d) -> None:
        r = rows.setdefault(tuple(key_parts), _stats_zero_row())
        _stats_acc_device(r, d)

    # 🔴 2026-10-21（`R-0219`）：`rollup` 下**分类维也收敛到选中的那个分类** ——
    #    否则选了父分类 C，交叉表仍会按设备的叶子分类（C 的各子分类）分行
    #    ⇒ 等于又把「子节点统计信息」摊开，与使用者的要求相悖。
    #    归并口径 = 「该分类整棵子树的汇总」；设备侧已被 `category_id` 子树裁过
    #    （`category_id` 筛选对所有维度生效）⇒ 直接改分组键即可，无需重算。
    cat_rollup_id = (category_id if (rollup and category_id is not None
                                    and "category" in dims) else None)

    def _dim_val(d, dim: str):
        if dim == "category" and cat_rollup_id is not None:
            return cat_rollup_id
        return _stats_dim_val(d, dim)

    if with_node:
        # node = 子树聚合（含子层）：每台设备计入其宿主节点的每个祖先 scope 行
        # ⚠️ `rollup` 时 `scope_nodes` 已收敛为 `[root]`（见上）⇒ 只建「选中节点」这一行，
        #    其数值含整棵子树（`d.project_node_id in sub` 判定 sub = root 的子树）。
        for n in scope_nodes:
            sub = {n.id}
            stack = [n.id]
            while stack:
                cur = stack.pop()
                for c in child_map.get(cur, []):
                    if c not in sub:
                        sub.add(c)
                        stack.append(c)
            for d in devs:
                if d.project_node_id in sub:
                    _acc([(dim, n.id if dim == "node" else _dim_val(d, dim))
                          for dim in dims], d)
    else:
        for d in devs:
            _acc([(dim, _dim_val(d, dim)) for dim in dims], d)

    cat_ids = {v for k in rows for (dim, v) in k if dim == "category" and v is not None}
    tpl_ids = {v for k in rows for (dim, v) in k if dim == "template" and v is not None}
    loc_ids = {v for k in rows for (dim, v) in k if dim == "location" and v is not None}
    cat_names = {c.id: c.name for c in (await db.execute(
        select(models.CommissioningCategory).where(
            models.CommissioningCategory.id.in_(cat_ids)))).scalars().all()} if cat_ids else {}
    tpl_names = {t.id: t.name for t in (await db.execute(
        select(models.CommissioningTemplate).where(
            models.CommissioningTemplate.id.in_(tpl_ids)))).scalars().all()} if tpl_ids else {}
    loc_names = await location_path_map(db, loc_ids) if loc_ids else {}
    out = []
    for key, r in rows.items():
        parts = []
        for (dim, v) in key:
            if dim == "node":
                parts.append({"dim": dim, "id": v, "name": name_by.get(v, f"#{v}")})
            elif dim == "category":
                parts.append({"dim": dim, "id": v, "name": cat_names.get(v, f"#{v}")})
            elif dim == "template":
                parts.append({"dim": dim, "id": v, "name": tpl_names.get(v) if v else "(手工建档)"})
            elif dim == "stage":
                parts.append({"dim": dim, "id": v, "name": stage_names.get(v, f"#{v}"),
                              "needed": stage_needed.get(v, 0)})
            elif dim == "location":
                parts.append({"dim": dim, "id": v,
                              "name": (loc_names.get(v, f"#{v}") if v is not None else "(未设置位置)")})
            else:
                parts.append({"dim": dim, "id": v, "name": _STATUS_NAMES.get(v, v)})
        r["dims"] = parts
        out.append(r)
    return out



async def _stats_scope(
    db: AsyncSession,
    user: models.User,
    *,
    group_by: str,
    node_id: Optional[int],
    category_id: Optional[int],
    location_id: Optional[int],
    template_id: Optional[int],
    template_ids: Optional[str],
    status: Optional[str],
    void_kinds: Optional[str],
    include_inactive: bool,
    include_void: bool,
    apply_void: bool = True,
) -> tuple[list, list[str], Optional[set]]:
    """统计作用域：维度解析 + 可见性 + void_kinds + 状态/模板/子树筛选（从 :func:`stats` 抽出）。

    `stage_ids` 刻意不在这里：它是阶段维筛选，必须在「设备 × 阶段」展开之后才生效。
    """
    dims = _dedupe_dims(group_by)
    with_node = "node" in dims
    with_stage = "stage" in dims
    vis = await _visible_node_ids(db, user)
    dev_stmt = select(models.Device)
    if template_id is not None:
        dev_stmt = dev_stmt.where(models.Device.template_id == template_id)
    devs = (await db.execute(dev_stmt)).scalars().all()
    if vis is not None:
        devs = [d for d in devs if d.project_node_id in vis]

    # 🔴 2026-10-10：统计**默认口径 = 仅启用**（作废与停用都不算工作量 —— 完成率的分母
    #    必须能解释）。⚠️ 与 `list_devices` **刻意相反**：那里默认不过滤（台账要看全量），
    #    这里默认排除（统计要干净口径）。这个区别是有意的，勿"对齐"。
    # ⚠️ `void_kinds` **可任意组合**（使用者二次订正：曾做成「启用不可取消」被否）。
    #    缺省 = 仅启用；要「只统计停用」就传 `void_kinds=inactive`。
    if apply_void:
        devs = _apply_void_kinds(devs, void_kinds, include_inactive, include_void)
    # ⚠️ 过滤在**全表装载之后、其它筛选之前** ⇒ 作用域（node/category 子树 + ACL）、
    #    status / template_ids / stage_ids 等**后续筛选全部照常作用于已筛过的集合**，
    #    不需要像早先那版那样"再从全表把排除的取回来并重跑一遍作用域"（那版分支复杂且
    #    一旦漏重跑作用域就会让纳入的设备越界）。

    # ---- 统计页筛选（五栏：项目树 / 分类树 / 状态 / 阶段 / 模板；前四含子层语义）----
    if status:
        st_set = {x.strip() for x in status.split(",") if x.strip()}
        if st_set - {"pending", "passed", "failed"}:
            raise HTTPException(422, "status 仅支持 pending|passed|failed（逗号分隔）")
        devs = [d for d in devs if d.status in st_set]
    if template_ids:
        try:
            tid_set = {int(x) for x in template_ids.split(",") if x.strip()}
        except ValueError:
            raise HTTPException(422, "template_ids 须为逗号分隔的模板ID")
        devs = [d for d in devs if d.template_id in tid_set]
    if location_id is not None:
        # 位置筛选 = 子树（含子层；2026-12-16）：只保留绑定在该位置节点及其子孙位置上的设备
        #   （未绑定位置/绑定在子树外的设备被排除；选父位置可看其下全部位置绑定的设备）。
        loc_sub = await location_subtree_ids(db, location_id)
        devs = [d for d in devs if d.location_id in loc_sub]
    if category_id is not None:
        # 分类筛选 = 子树（含子层）：选分支 → 其下全部叶子分类的设备
        cat = await _get_category(db, category_id)
        allc = (await db.execute(select(models.CommissioningCategory).where(
            models.CommissioningCategory.project_id == cat.project_id))).scalars().all()
        cat_ch: Dict[int, list] = {}
        for c in allc:
            if c.parent_id is not None:
                cat_ch.setdefault(c.parent_id, []).append(c.id)
        cat_sub = {cat.id}
        cat_stack = [cat.id]
        while cat_stack:
            cur = cat_stack.pop()
            for cid in cat_ch.get(cur, []):
                if cid not in cat_sub:
                    cat_sub.add(cid)
                    cat_stack.append(cid)
        devs = [d for d in devs if d.category_id in cat_sub]
    if node_id is not None and not with_node:
        # node 维度：node_id 仅用于选定「聚合子树根」（递归聚合自会归并，设备不过滤）；
        # 其余维度：node_id = 子树范围筛选（含子层，与台账树选语义一致）。
        root = await _get_node(db, node_id)
        if vis is not None and node_id not in vis:
            raise HTTPException(403, "无权查看该节点")
        alln = (await db.execute(select(models.ProjectNode))).scalars().all()
        node_ch: Dict[int, list] = {}
        for n in alln:
            if n.parent_id is not None:
                node_ch.setdefault(n.parent_id, []).append(n.id)
        node_sub = {root.id}
        node_stack = [root.id]
        while node_stack:
            cur = node_stack.pop()
            for nid in node_ch.get(cur, []):
                if nid not in node_sub:
                    node_sub.add(nid)
                    node_stack.append(nid)
        devs = [d for d in devs if d.project_node_id in node_sub]

    return list(devs), dims, vis


async def _stats_expand_stages(
    db: AsyncSession,
    devs: list,
    *,
    with_stage: bool,
    stage_ids: Optional[str],
) -> tuple[list, Dict[int, str], Dict[int, int]]:
    """把「设备」展开为「设备 × 阶段」，并在展开后按 stage_ids 裁行（从 :func:`stats` 抽出）。"""
    stage_needed: Dict[int, int] = {}
    stage_names: Dict[int, str] = {}
    if with_stage:
        _roots = await _roots_of_nodes(db, [d.project_node_id for d in devs])
        _stages_by_proj: Dict[int, list] = {}
        for _pid in set(_roots.values()):
            _stages_by_proj[_pid] = await _active_stages_of_project(db, _pid)
        _states_by_dev: Dict[int, Dict[int, str]] = {}
        _dev_ids = [d.id for d in devs]
        if _dev_ids:
            for _row in (await db.execute(
                select(models.CommissioningDeviceStageState).where(
                    models.CommissioningDeviceStageState.device_id.in_(_dev_ids))
            )).scalars().all():
                _states_by_dev.setdefault(_row.device_id, {})[_row.stage_id] = _row.status
        # stage_needed：**在展开前、用筛后的设备**算（口径 = 该阶段有项的设备数）
        for _pid, _ds in _group_devs_by_root(devs, _roots).items():
            for _s in _stages_by_proj.get(_pid, []):
                stage_names[_s.id] = _s.name
                stage_needed[_s.id] = stage_needed.get(_s.id, 0) + sum(
                    1 for _d in _ds if _items_of_stage(_d.items, _s.id))
        _views = _stage_dev_views(devs, _roots, _stages_by_proj, _states_by_dev)
        # R-0320：shim 与 Device 同形但不继承它（多了 stage_id 等展开字段）⇒ 标 Any，
        #   否则 mypy 按 Device 推断，`d.stage_id` 会报 attr-defined。
        devs = cast("list[Any]", _views)
        # ⚠️ `stage_ids` = **阶段维筛选**（不是设备维）：在「设备 × 阶段」展开**之后**裁行。
        #    放在展开后是刻意的 —— 展开前设备还没带 stage_id，无法判断它属于哪个阶段。
        #    语义 = 勾选阶段即「只看这些阶段」，未勾 = 不裁（全部阶段）。
        #    🔴 判据用**解析后的集合是否非空**，不能用 `if stage_ids:`（裸串）——
        #       `"  "` 是真值，但 split 后全是空片段 ⇒ 解析集为空 ⇒ 会把全部行裁光、
        #       静默退化成"空统计"（实测踩过：`test_filter_empty_means_all_stages` 暴露）。
        if stage_ids and stage_ids.strip():
            try:
                _wanted = {int(x) for x in stage_ids.split(",") if x.strip()}
            except ValueError:
                raise HTTPException(422, "stage_ids 须为逗号分隔的阶段ID")
            if _wanted:
                devs = [d for d in devs if d.stage_id in _wanted]


    return devs, stage_names, stage_needed


def _apply_void_kinds(
    devs: Sequence,
    void_kinds: Optional[str],
    include_inactive: bool,
    include_void: bool,
) -> list:
    """按在册/启用状态裁设备（缺省仅启用；`void_kinds` 可任意组合）。

    `include_inactive` / `include_void` 是上一版放宽式参数的兼容入口。
    """
    if void_kinds is not None:
        kinds = {x.strip() for x in void_kinds.split(",") if x.strip()}
        if kinds - {"active", "inactive", "void"}:
            raise HTTPException(422, "void_kinds 仅支持 active|inactive|void（逗号分隔）")
    else:
        kinds = set()
    if include_inactive:
        kinds.add("inactive")            # 兼容旧参数
    if include_void:
        kinds.add("void")                # 兼容旧参数
    if not kinds:
        kinds = {"active"}               # 缺省 = 仅启用
    devs = [d for d in devs
            if ("void" if d.is_void else ("active" if d.is_active else "inactive")) in kinds]

    return devs


def _dedupe_dims(group_by: str) -> list[str]:
    """解析并去重 group_by（`node|category|template|status|stage|location`，逗号分隔）。"""
    dims = [x.strip() for x in (group_by or "").split(",") if x.strip()] or ["status"]
    bad = [x for x in dims if x not in ("node", "category", "template", "status", "stage", "location")]
    if bad:
        raise HTTPException(422, "group_by 仅支持 node|category|template|status|stage|location（可逗号分隔多维度）")
    seen: set = set()
    _dims = []
    for _x in dims:
        if _x not in seen:
            seen.add(_x)
            _dims.append(_x)
    dims = _dims

    return dims


async def _stats_multi_scope(
    db: AsyncSession,
    *,
    node_id: Optional[int],
    vis: Optional[set],
    rollup: bool,
    with_node: bool,
) -> tuple[Dict[int, str], list, Dict[int, list]]:
    """多维交叉的节点作用域：name_by / scope_nodes / child_map（从 :func:`_stats_multi_rows` 抽出）。"""
    name_by: Dict[int, str] = {}
    scope_nodes: list = []
    child_map: Dict[int, list] = {}
    if with_node:
        alln = (await db.execute(select(models.ProjectNode))).scalars().all()
        # B5-22：名称表只收可见节点（不得借 name_by 暴露不可见项目根名）
        name_by = {n.id: n.name for n in alln if vis is None or n.id in vis}
        if node_id is not None:
            root = await _get_node(db, node_id)
            if vis is not None and node_id not in vis:
                raise HTTPException(403, "无权查看该节点")
            # 🔴 2026-10-21（`R-0219`）：`rollup` = **只按选中节点出一行汇总**。
            #    下方 `with_node` 循环里 node 行 = 该节点子树的聚合（每台设备计入其宿主节点的
            #    每个祖先），所以只要 `scope_nodes` 收敛为 `[root]`，行集就只剩「选中节点 × 其它维」
            #    —— 数值与原「父节点行」逐字相同（子树聚合口径未变），只是不再铺开子节点行。
            #    ⚠️ 收敛在这里而不是改 `_acc`：`devs` 的子树裁剪在别处已完成（`node_sub`），
            #    这里只决定「为哪些节点建行」。
            if rollup:
                scope_nodes = [root]
            else:
                ids = {root.id}
                changed = True
                while changed:
                    changed = False
                    for n in alln:
                        if n.parent_id in ids and n.id not in ids:
                            ids.add(n.id)
                            changed = True
                scope_nodes = [n for n in alln if n.id in ids]
        else:
            scope_nodes = [n for n in alln
                           if n.parent_id is None and (vis is None or n.id in vis)]
        child_map: Dict[int, list] = {}  # type: ignore[no-redef]  # 与上处同因：分支各定义一次
        for n in alln:
            if n.parent_id is not None:
                child_map.setdefault(n.parent_id, []).append(n.id)


    return name_by, scope_nodes, child_map


@router.get("/stats")
async def stats(
    group_by: str = "status",        # node | category | template | status；可逗号分隔多维度（如 node,category）
    node_id: Optional[int] = None,   # 项目树选点：node 维度=聚合子树根；其余维度=子树范围筛选（含子层）
    # 🔴 2026-10-21（`R-0219`）：**选中父级只出汇总行** —— 统计页把项目节点/系统分类都改成必选，
    #    且选中的节点/分类**恒按「该节点（分类）整棵子树的汇总」出一行**，不再逐个列出子级行。
    #    使用者原话：「如果选中的是父节点的时候，统计信息表里就以父节点汇总就行，不需要再出现
    #    子节点的统计信息」。
    #    ⚠️ 缺省 `false` = 保留历史行为（按子树逐层聚合 + 嵌套 `children`），
    #    **刻意不默认值即改**：既有 API 调用方与测试的返回形状零感知。
    rollup: bool = False,
    category_id: Optional[int] = None,  # 分类树选点：子树范围筛选（含子层，选分支=其下全部叶子）
    location_id: Optional[int] = None,  # 位置树选点（2026-12-16）：子树范围筛选（含子层；只出绑定在该位置子树的设备）
    template_id: Optional[int] = None,
    template_ids: Optional[str] = None,  # 逗号分隔多模板筛选（统计页模板复选，跨分类累积）
    status: Optional[str] = None,        # 逗号分隔多状态筛选（pending|passed|failed）
    stage_ids: Optional[str] = None,     # 逗号分隔多阶段筛选（统计页阶段复选；⚠️ 只保留"有项属该阶段"的阶段视图）
    # 🔴 2026-10-10：在册/启用状态筛选 —— **三项任意组合**（`void_kinds` 逗号分隔）。
    #    缺省（空）= 「仅启用」；`active` / `inactive` / `void` 可任意组合，
    #    如「只统计停用」= `void_kinds=inactive`。
    # ⚠️ `include_inactive` / `include_void` 是**上一版的放宽式参数**，保留兼容但**语义已偏**：
    #    「取消勾选启用」无法用它们表达 ⇒ 正式入口是 `void_kinds`，前端已改用它。
    void_kinds: Optional[str] = None,
    include_inactive: bool = False,      # 兼容：纳入已停用（等价于 void_kinds 含 inactive）
    include_void: bool = False,          # 兼容：纳入已作废（等价于 void_kinds 含 void）
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """任意维度（单/多）统计。

    - group_by 逗号分隔 = 多维度交叉（如 node,category）；单维度保持历史形状（status 字典 /
      template|category 行数组 / node 子树递归树），并追加 points/pt_* 调试点位字段。
    - ⚠️ v3.0 新增 `stage` 维度（`R-0161` §12.6）：累加主体从「设备」改为「**设备 × 阶段**」
      （见 `_StageDevView`）；每行附 `stage_needed`（A10 = 该阶段有项的设备数）。
      ⚠️ **跨阶段无总计**（同一台设备跨多阶段，叠加无意义；`points` 亦然，见 §9-B9）。
    - 每行同时返回设备数口径（count/pending/...）与点位口径（points/pt_*），口径切换由前端完成。
    - node 维度 = 子树聚合（含子层）；多维度时 node_id（或缺省全部根）为聚合范围。
      ⚠️ `rollup=true`（`R-0219`）：**只按选中节点出一行汇总**，不铺开子节点行 ——
      使用者口径「选中父节点就以父节点汇总就行，不需要再出现子节点的统计信息」。
      缺省 `false` = 逐层铺开（历史行为，既有调用方零感知）。
    - 筛选：node_id / category_id 均为子树语义（含子层）；status / template_ids / stage_ids 多值。
      ⚠️ `stage_ids` 是**阶段维筛选**：与 status/template 的「设备维筛选」不同 —— 它不挑设备，
      而是**裁掉展开后不属于所选阶段的「设备 × 阶段」行**（见下方 with_stage 展开后的过滤）。
    - 完成率 = passed / (pending+failed+passed)；冻结设备仍计入（标注 frozen 计数）。
    """
    devs, dims, vis = await _stats_scope(
        db, user,
        group_by=group_by, node_id=node_id, category_id=category_id, location_id=location_id,
        template_id=template_id, template_ids=template_ids, status=status,
        void_kinds=void_kinds, include_inactive=include_inactive, include_void=include_void,
    )
    with_node = "node" in dims
    with_stage = "stage" in dims

    # ---------- stage 维度：把「设备」展开为「设备 × 阶段」（§12.6）----------
    # ⚠️ 展开必须在**所有筛选之后**（筛选是设备维的，阶段维只是把筛后的设备再切分），
    #    否则"按状态筛选 + 按阶段分组"会算到不该出现的设备。
    devs, stage_names, stage_needed = await _stats_expand_stages(
        db, devs, with_stage=with_stage, stage_ids=stage_ids,
    )
    if len(dims) > 1:
        return await _stats_multi_rows(
            db, devs, dims,
            with_node=with_node, node_id=node_id, vis=vis, rollup=rollup,
            category_id=category_id, stage_names=stage_names, stage_needed=stage_needed,
        )
    return await _stats_single_dim(
        db, devs, dims[0],
        stage_names=stage_names, stage_needed=stage_needed,
        vis=vis, node_id=node_id, category_id=category_id, rollup=rollup,
    )


