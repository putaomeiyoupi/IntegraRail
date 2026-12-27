"""调试记录 / 调试报告 —— 打印取数 API（2026-10-19）

方案：`docs/system_design_commissioning_print.md` v1（已拍板）。

铁律（照抄 `routers/commissioning.py` 的同名约定）：
- **本模块只出结构化数据，不拼 HTML** —— 版式在前端 `commissioning_print.js`。
- 权限：记录打印走 `commissioning:read`；报告要 `commissioning:report`；
  设备可见性走项目树节点级 ACL（**后端过滤**，不信前端勾选）。
- 报告口径（拍板①）：**阶段最后一轮必须 passed 才进正文**；未通过的只进 `not_done`。
- 通过项按**项**取「最后一次 passed」，**不能先过滤整轮 failed**（一项通过的证据可能就在失败轮里）。
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Literal, cast, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import COMMISSIONING_PASSED
from ..commissioning_reopen_baseline import latest_items, reopen_baselines, report_records
from ..commissioning_perm import ACCESS_READ, build_project_acl_from_db
from ..commissioning_device_fields import bound_fields_map
from ..database import get_db
from ..permissions import ADMIN_CODE, has_permission, require_any
from .comm_location import install_location_text, location_path_map

router = APIRouter(prefix="/commissioning/print", tags=["调试管理-打印"])

MAX_DEVICES = 200          # 接口保护值（非打印上限）：一次取数 / 传输的上限
MAX_STAGES = 10
MAX_DETAIL_NAMES = 8       # 未完成清单里列出的项名条数


def _is_admin(user: models.User) -> bool:
    return has_permission(user, ADMIN_CODE)


async def _visible_nodes(db: AsyncSession, user: models.User) -> Optional[Set[int]]:
    """用户可见的项目节点集；None = 全量可见（无任何授权配置树）。与台账同一真源。"""
    if _is_admin(user):
        return None
    ctx = await build_project_acl_from_db(db)
    return ctx.visible_nodes(user.id, ACCESS_READ)


async def _node_parent_map(db: AsyncSession) -> Dict[int, Optional[int]]:
    rows = (await db.execute(
        select(models.ProjectNode.id, models.ProjectNode.parent_id))).all()
    return {i: p for i, p in rows}


def _root_of(node_id: int, parent: Dict[int, Optional[int]]) -> int:
    """沿 parent_id 上溯到项目根。带环保护（脏数据不至于死循环）。"""
    seen: Set[int] = set()
    cur = node_id
    while True:
        p = parent.get(cur)
        if p is None or cur in seen:
            return cur
        seen.add(cur)
        cur = p


def _item_defs(dev: models.Device, stage_id: int) -> List[dict]:
    """设备调试项快照 → [{no, name, standard}]，口径**与 `create_record` 完全一致**（v3.0 三档）：

    ① 设备 items 里**有任何**阶段标签 ⇒ 只取属于本阶段的项（`stages` 含 stage_id）；
    ② 一条阶段标签都没有（存量未回填 / 老模板）⇒ 退化为**全量**；
    ③ 设备无 items（手工建档）⇒ 空。

    ⚠️ 不要简化成"直接按 stages 过滤"：那会让存量设备（无标签）在打印里变成 0 项，
       与调试端提交时看到的内容不一致 —— 纸面和系统说的不是同一件事。
    ⚠️ 序号 = 数组内 1-based 下标，与 `record_items.item_no` 对齐（同 `_items_of_stage`）。
    """
    items = dev.items or []
    has_tag = any(isinstance(it, dict) and (it.get("stages") or []) for it in items)
    out: List[dict] = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            continue
        if has_tag and stage_id not in (it.get("stages") or []):
            continue
        out.append({
            "no": i,
            "name": str(it.get("name") or f"项{i}"),
            # 「标准要求」列 = 模板 items[].expected（v3.1 的「预期效果」，语义即判定标准）。
            # ⚠️ 2026-11-09 删除 `standard` 键的读侧回退：那是 v3.1 之前原型模板的键名，
            #    新库模板只写 `expected`（迁移 0079 已把历史 `remark` 并入 `expected`）。
            "standard": (it.get("expected") if isinstance(it.get("expected"), str) else None),
        })
    return out


def _signature(defs: List[dict]) -> str:
    """调试项签名（item_no:item_name 序列）。同组设备应完全一致。"""
    raw = "|".join(f'{d["no"]}:{d["name"]}' for d in defs)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


@router.get("/options", response_model=schemas.PrintOptionsOut, summary="打印工作台选项")
async def print_options(
    node_id: Optional[int] = Query(default=None, description="项目树节点；不传=全部可见"),
    include_subtree: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """一次取齐：项目树节点 / 设备 / 阶段 / 打印模板。

    ⚠️ 设备与阶段都按**节点 ACL** 过滤：只读用户看不到未授权子树里的设备
       （打印件是外发物，不能靠前端不勾选来兜底）。
    """
    vis = await _visible_nodes(db, user)
    parent = await _node_parent_map(db)

    all_nodes = (await db.execute(
        select(models.ProjectNode).order_by(
            models.ProjectNode.sort_order, models.ProjectNode.id))).scalars().all()
    if vis is not None:
        all_nodes = [n for n in all_nodes if n.id in vis]

    # 子节点索引，用于 node_id 子树过滤
    kids: Dict[Optional[int], List[int]] = defaultdict(list)
    for n in all_nodes:
        kids[n.parent_id].append(n.id)

    scope_ids: Optional[Set[int]] = None
    if node_id is not None:
        if vis is not None and node_id not in vis:
            raise HTTPException(403, "无权查看该节点")
        scope_ids = set()
        stack = [node_id]
        while stack:
            x = stack.pop()
            if x in scope_ids:
                continue
            scope_ids.add(x)
            if include_subtree:
                stack.extend(kids.get(x, []))

    # ---- 设备 ----
    dev_q = select(models.Device)
    if scope_ids is not None:
        dev_q = dev_q.where(models.Device.project_node_id.in_(scope_ids))
    if vis is not None:
        dev_q = dev_q.where(models.Device.project_node_id.in_(vis))
    devs = (await db.execute(dev_q.order_by(models.Device.code))).scalars().all()
    loc_paths = await location_path_map(db, [d.location_id for d in devs if d.location_id is not None])
    # 2026-12-16（R-0416）：在装实物码期间名称/型号/序列号取自实物码（实时派生）
    bound_fields = await bound_fields_map(db, [d.id for d in devs])
    def _dev_field(d, key):
        bf = bound_fields.get(d.id)
        return bf.get(key) if bf else getattr(d, key)

    node_name = {n.id: n.name for n in all_nodes}
    cat_ids = {d.category_id for d in devs}
    cats = (await db.execute(
        select(models.CommissioningCategory).where(
            models.CommissioningCategory.id.in_(cat_ids)))).scalars().all() if cat_ids else []
    cat_name = {c.id: c.name for c in cats}

    tpl_ids = {d.template_id for d in devs if d.template_id}
    tpls = (await db.execute(
        select(models.CommissioningTemplate).where(
            models.CommissioningTemplate.id.in_(tpl_ids)))).scalars().all() if tpl_ids else []
    tpl_name = {t.id: t.name for t in tpls}

    # 记录条数（一次聚合，避免逐台 count）
    rec_count: Dict[int, int] = {}
    if devs:
        rows = (await db.execute(
            select(models.CommissioningRecord.device_id, func.count())
            .where(models.CommissioningRecord.device_id.in_([d.id for d in devs]))
            .group_by(models.CommissioningRecord.device_id))).all()
        rec_count = {did: n for did, n in rows}

    root_cache: Dict[int, int] = {}

    def _root(nid: int) -> int:
        if nid not in root_cache:
            root_cache[nid] = _root_of(nid, parent)
        return root_cache[nid]

    dev_out = [
        schemas.PrintOptionsDevice(
            id=d.id, code=d.code, name=_dev_field(d, "name"), model=_dev_field(d, "model"),
            install_location=install_location_text(d, loc_paths),
            category_name=cat_name.get(d.category_id),
            category_id=d.category_id,
            template_id=d.template_id,
            # R-0320：template_id 可空，dict.get(None) 类型不合法（运行时虽不崩，但语义上就该判空）
            template_name=(tpl_name.get(d.template_id) if d.template_id is not None else None),
            project_node_id=d.project_node_id, project_root_id=_root(d.project_node_id),
            is_active=d.is_active, is_void=d.is_void,
            item_count=len(d.items or []), record_count=rec_count.get(d.id, 0),
        ) for d in devs
    ]

    # ---- 阶段：只给可见项目（阶段挂在项目根上） ----
    visible_roots = {_root(n.id) for n in all_nodes} if all_nodes else set()
    st_q = select(models.CommissioningStage)
    if vis is not None:
        st_q = st_q.where(models.CommissioningStage.project_id.in_(visible_roots))
    stages = (await db.execute(
        st_q.order_by(models.CommissioningStage.project_id,
                      models.CommissioningStage.sort_order,
                      models.CommissioningStage.id))).scalars().all()

    # ---- 打印模板（form=commissioning） ----
    ptpls = (await db.execute(
        select(models.PrintTemplate).where(models.PrintTemplate.form == "commissioning")
        .order_by(models.PrintTemplate.print_content, models.PrintTemplate.name))).scalars().all()

    # ---- 系统树（系统分类树）及其下挂载的调试模板 ----
    # 🔴 2026-10-21（用户需求）：打印页左栏在项目树下方加一棵「系统树」，
    #    口径与调试台账页**完全一致**（点分类名 = 按该分类筛设备）。
    #    分类按 project_id 归属项目 ⇒ 只取「可见项目根」下的分类树。
    cat_roots = {_root(n.id) for n in all_nodes} if all_nodes else set()
    cats: List[models.CommissioningCategory] = []  # type: ignore[no-redef]  # if/else 两分支各定义一次，非 bug
    if cat_roots:
        cats = list((await db.execute(
            select(models.CommissioningCategory)
            .where(models.CommissioningCategory.project_id.in_(cat_roots))
            .order_by(models.CommissioningCategory.project_id,
                      models.CommissioningCategory.sort_order,
                      models.CommissioningCategory.id))).scalars().all())
    # R-0320 删除一行死代码：原 `cat_ids = [c.id for c in cats]` —— 下面 233 行的
    #   `if cat_ids` 用的是 151 行那个 set（可见设备分类），这个 list 从未被读取。
    cat_kids: Dict[Optional[int], List[int]] = defaultdict(list)
    for c in cats:
        cat_kids[c.parent_id].append(c.id)
    # 直接挂载计数（设备按**可见设备**口径计，与打印可选集一致）
    # 🔴 必须用 `devs`（已按可见项目 + 节点子树过滤）统计，不能用全表 Device ——
    #    否则徽标数字会大于实际能筛出的设备数（点进去台数对不上）。
    cat_dev_cnt: Dict[int, int] = {}
    for d in devs:
        if d.category_id is not None:
            cat_dev_cnt[d.category_id] = cat_dev_cnt.get(d.category_id, 0) + 1
    cat_tpl_rows: List[models.CommissioningTemplate] = []
    all_cat_ids = [c.id for c in cats]   # B5-17：按**可见分类**挂模板（不是「恰好有设备」的分类）
    if all_cat_ids:
        cat_tpl_rows = list((await db.execute(
            select(models.CommissioningTemplate)
            .where(models.CommissioningTemplate.category_id.in_(all_cat_ids))
            .order_by(models.CommissioningTemplate.category_id, models.CommissioningTemplate.name)
        )).scalars().all())
    cat_tpl_cnt: Dict[int, int] = {}
    for t in cat_tpl_rows:
        if t.category_id is None:
            continue
        cat_tpl_cnt[t.category_id] = cat_tpl_cnt.get(t.category_id, 0) + 1
    # 子树汇总（后序遍历）
    cat_sub_dev: Dict[int, int] = {}
    cat_sub_tpl: Dict[int, int] = {}
    cat_order: List[int] = []
    cat_seen: set = set()

    def _visit_cat(cid: int) -> None:
        if cid in cat_seen:
            return
        cat_seen.add(cid)
        for ch in cat_kids.get(cid, []):
            _visit_cat(ch)
        cat_order.append(cid)

    for c in cats:
        if c.parent_id is None:
            _visit_cat(c.id)
    for cid in cat_order:
        # R-0320：这里原来是 d/t —— `d` 在本函数前面是 Device（for d in devs），
        #   同名复用让 mypy 把计数当成 Device，`Device + int` 直接报错。
        cnt_d = cat_dev_cnt.get(cid, 0)
        cnt_t = cat_tpl_cnt.get(cid, 0)
        for ch in cat_kids.get(cid, []):
            cnt_d += cat_sub_dev.get(ch, 0)
            cnt_t += cat_sub_tpl.get(ch, 0)
        cat_sub_dev[cid] = cnt_d
        cat_sub_tpl[cid] = cnt_t
    # 层级（用于缩进兜底）
    cat_level: Dict[int, int] = {}
    _lvl_stack: List[Tuple[int, int]] = [(c.id, 1) for c in cats if c.parent_id is None]
    while _lvl_stack:
        cid, lv = _lvl_stack.pop()
        cat_level[cid] = lv
        for ch in cat_kids.get(cid, []):
            _lvl_stack.append((ch, lv + 1))
    # 模板挂载的设备数（模板 → 设备）
    tpl_dev_cnt: Dict[int, int] = {}
    for d in devs:
        if d.template_id:
            tpl_dev_cnt[d.template_id] = tpl_dev_cnt.get(d.template_id, 0) + 1

    return schemas.PrintOptionsOut(
        nodes=[{
            "id": n.id, "parent_id": n.parent_id, "name": n.name,
            "code": n.code, "node_type": n.node_type, "sort_order": n.sort_order,
            "is_active": n.is_active,
        } for n in all_nodes],
        devices=dev_out,
        stages=[schemas.PrintOptionsStage(
            id=s.id, project_id=s.project_id, name=s.name, code=s.code,
            sort_order=s.sort_order, is_active=s.is_active) for s in stages],
        templates=[schemas.PrintOptionsTemplate(
            id=t.id, name=t.name, form=t.form, print_content=t.print_content,
            is_default=t.is_default,
            has_config=bool((t.config or {}).get("zones")),
        ) for t in ptpls],
        categories=[schemas.PrintOptionsCategory(
            id=c.id, project_id=c.project_id, parent_id=c.parent_id, name=c.name,
            sort_order=c.sort_order, is_active=c.is_active,
            level=cat_level.get(c.id, 1),
            has_children=bool(cat_kids.get(c.id)),
            device_count=cat_dev_cnt.get(c.id, 0),
            template_count=cat_tpl_cnt.get(c.id, 0),
            subtree_device_count=cat_sub_dev.get(c.id, 0),
            subtree_template_count=cat_sub_tpl.get(c.id, 0),
        ) for c in cats],
        cat_templates=[schemas.PrintOptionsCatTemplate(
            id=t.id, category_id=t.category_id, name=t.name,
            is_active=t.is_active,
            device_count=tpl_dev_cnt.get(t.id, 0),
        ) for t in cat_tpl_rows],
    )


@router.post("/payload", response_model=schemas.PrintPayloadOut, summary="打印取数（记录/报告）")
async def print_payload(
    body: schemas.PrintPayloadIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """按「设备 × 阶段」取数，组装成打印文档。

    - `mode=record`：全部轮次（含未通过），口径无歧义；
    - `mode=report`：**阶段最后一轮 passed** 的组合才进 `groups`，其余进 `not_done`；
      通过项按**项**取最后一次 passed（不是"最后一次通过的那一轮的全部项"）。
    """
    if body.mode == "report" and not (_is_admin(user) or has_permission(user, "commissioning:report")):
        raise HTTPException(403, "打印调试报告需要 commissioning:report 权限")

    warnings: List[str] = []
    # ---- 入参形状：两个入口各自单一语义（§7.6 要点 12 / 13）----
    if body.scope == "segments":
        if body.device_ids or body.stage_ids:
            raise HTTPException(
                422, "按装配段打印时不能同时传设备/阶段；阶段由后端按段所在项目解析")
        if not body.segment_ids:
            raise HTTPException(422, "请选择要打印的装配段")
        seg_ids = list(dict.fromkeys(body.segment_ids))
        if len(seg_ids) > MAX_DEVICES:
            raise HTTPException(422, f"单次最多 {MAX_DEVICES} 段，请分批")
        segs = (await db.execute(
            select(models.CommissioningDeviceAsset)
            .where(models.CommissioningDeviceAsset.id.in_(seg_ids))
            .order_by(models.CommissioningDeviceAsset.device_id,
                      models.CommissioningDeviceAsset.seq))).scalars().all()
        if len(segs) != len(seg_ids):
            raise HTTPException(404, "部分装配段不存在")
        dev_ids = list(dict.fromkeys(s.device_id for s in segs))
        stage_ids: List[int] = []
    else:
        if body.segment_ids:
            raise HTTPException(422, "按设备打印时不能传装配段；换下件请用「打印该件凭证」入口")
        if not body.device_ids or not body.stage_ids:
            raise HTTPException(422, "请选择设备与调试阶段")
        dev_ids = list(dict.fromkeys(body.device_ids))
        stage_ids = list(dict.fromkeys(body.stage_ids))
        if len(dev_ids) > MAX_DEVICES:
            raise HTTPException(422, f"单次最多 {MAX_DEVICES} 台设备，请按项目树分批")
        if len(stage_ids) > MAX_STAGES:
            raise HTTPException(422, f"单次最多 {MAX_STAGES} 个调试阶段")
        segs = []

    devs = (await db.execute(
        select(models.Device).where(models.Device.id.in_(dev_ids))
        .order_by(models.Device.code))).scalars().all()
    if len(devs) != len(dev_ids):
        raise HTTPException(404, "部分设备不存在或已被删除")

    vis = await _visible_nodes(db, user)
    if body.scope == "current":
        # ⚠️ 主入口**保持整单 403**（改造前的既有行为与测试）：只改 `segments` 那一侧，
        #    两者一起改会把「选中一台无权设备就整单拒绝」的语义推翻（§7.6 要点 9）。
        if vis is not None:
            denied = [d.code for d in devs if d.project_node_id not in vis]
            if denied:
                raise HTTPException(403, "无权打印以下设备：" + "、".join(denied[:5]))
        if not body.include_void:
            devs = [d for d in devs if not d.is_void]
            if not devs:
                raise HTTPException(422, "所选设备均已作废；如需打印历史请勾选「含作废设备」")
    else:
        # 独立入口天然跨项目：**逐段**判权，无权的段不出现，只报条数
        # ⚠️ 提示里**不得带项目名/设备编号** —— 否则等于靠 warning 泄露越权对象的名称。
        dev_by_id = {d.id: d for d in devs}
        keep = [s for s in segs
                if vis is None or dev_by_id[s.device_id].project_node_id in vis]
        skipped = len(segs) - len(keep)
        if skipped:
            warnings.append(f"另有 {skipped} 段无权查看")
        if not keep:
            raise HTTPException(403, "无权打印所选装配段")
        segs = keep
        seg_dev_ids = {s.device_id for s in segs}
        devs = [d for d in devs if d.id in seg_dev_ids]
        dev_ids = [d.id for d in devs]

    loc_paths = await location_path_map(db, [d.location_id for d in devs if d.location_id is not None])
    # 2026-12-16（R-0416）：在装实物码期间设备名称/型号/序列号取自实物码（实时派生）
    bound_fields = await bound_fields_map(db, [d.id for d in devs])
    def _dev_field(d, key):
        bf = bound_fields.get(d.id)
        return bf.get(key) if bf else getattr(d, key)

    # 所选设备的**全部**装配段 —— 一次批量。这里有两个必须分开的概念：
    #   ① `segs_by_dev` = 该设备的**全部**段：判「当前件 = seq 最大」要用它，
    #      算「第 N 件 / 共 M 件」也要用它。独立入口只勾了其中几段时，`segment_total`
    #      仍须是全部件数 —— 否则会印出「第 2 件 / 共 2 件」而设备其实装过 3 件。
    #   ② `printed` = 本次**要出凭证**的段：主入口 = 每台的当前件（一台设备一份），
    #      独立入口 = 选中的段（一段一份，§7.6 要点 11「一件多段 = 多页」）。
    all_segs = (await db.execute(
        select(models.CommissioningDeviceAsset)
        .where(models.CommissioningDeviceAsset.device_id.in_(dev_ids))
        .order_by(models.CommissioningDeviceAsset.device_id,
                  models.CommissioningDeviceAsset.seq))).scalars().all()
    segs_by_dev: Dict[int, List[models.CommissioningDeviceAsset]] = defaultdict(list)
    for s in all_segs:
        segs_by_dev[s.device_id].append(s)
    # 当前件 = seq 最大的段（**不是** removed_at IS NULL：设备作废会关闭最后一段，
    # 但它仍是这台设备的当前件，照打；§7.6「当前件的判据」）
    cur_of: Dict[int, Optional[models.CommissioningDeviceAsset]] = {
        d.id: (segs_by_dev[d.id][-1] if segs_by_dev.get(d.id) else None) for d in devs}
    if body.scope == "segments":
        printed = list(segs)        # 前面已按 ACL 收窄，且保持 (device_id, seq) 升序
    else:
        printed = [s for s in (cur_of[d.id] for d in devs) if s is not None]

    if body.scope == "segments":
        # 阶段一律**按段所在项目**解析，绝不用调用方那组：历史件可能装在另一个项目下，
        # 其阶段 id 不在调用方的列表里 ⇒ 现实现会直接 404「部分调试阶段不存在」。
        parent_for_stage = await _node_parent_map(db)
        proj_ids = {_root_of(d.project_node_id, parent_for_stage) for d in devs}
        stages = (await db.execute(
            select(models.CommissioningStage).where(
                models.CommissioningStage.project_id.in_(proj_ids),
                models.CommissioningStage.is_active.is_(True))
            .order_by(models.CommissioningStage.sort_order, models.CommissioningStage.id)
        )).scalars().all()
        if not stages:
            raise HTTPException(422, "所选装配段所在项目没有启用的调试阶段")
        stage_ids = [s.id for s in stages]
        stage_map = {s.id: s for s in stages}
    else:
        stages = (await db.execute(
            select(models.CommissioningStage).where(
                models.CommissioningStage.id.in_(stage_ids)))).scalars().all()
        if len(stages) != len(stage_ids):
            raise HTTPException(404, "部分调试阶段不存在")
        stage_map = {s.id: s for s in stages}

    parent = await _node_parent_map(db)
    proj_of_dev = {d.id: _root_of(d.project_node_id, parent) for d in devs}

    # 阶段按项目分桶：`scope=segments` 时每个段只走**它所在项目**的阶段（§7.6 要点 13）——
    # 独立入口的设备可能跨项目，用「全部阶段」逐个跑一遍只会满屏
    # 「与阶段 X 不属于同一项目，已跳过」，而真正要印的页头又必须取段所在项目。
    stage_ids_by_proj: Dict[int, List[int]] = defaultdict(list)
    for st in stages:
        stage_ids_by_proj[st.project_id].append(st.id)

    reopen_baseline = await reopen_baselines(db, dev_ids, stage_ids)   # B5-16
    # 项目根名：页头项目名取**段/设备所在项目**，不取当前选中项目（§7.6 要点 10 / T33）
    proj_names: Dict[int, str] = {}
    root_ids = set(proj_of_dev.values())
    if root_ids:
        proj_names = {i: n for i, n in (await db.execute(
            select(models.ProjectNode.id, models.ProjectNode.name)
            .where(models.ProjectNode.id.in_(list(root_ids))))).all()}

    # 实物码信息（凭证必印）：只取**要出凭证**的那些段的资产与物料
    seg_asset_ids = {s.asset_id for s in printed}
    asset_map: Dict[int, models.InventoryAsset] = {}
    if seg_asset_ids:
        asset_map = {a.id: a for a in (await db.execute(
            select(models.InventoryAsset).where(
                models.InventoryAsset.id.in_(list(seg_asset_ids))))).scalars().all()}
    mat_ids = {a.material_id for a in asset_map.values()}
    mat_map: Dict[int, models.Material] = {}
    if mat_ids:
        mat_map = {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_(list(mat_ids))))).scalars().all()}

    def _seg_fields(seg: Optional[models.CommissioningDeviceAsset],
                    total: int) -> dict:
        """PrintDeviceOut 的实物字段（全部可空：存量/外部设备原样打）。

        ⚠️ 段起止时间是否印在纸面由**前端字段开关**控制（`segment`），后端一律给出 ——
           后端不按版式裁剪数据，否则「勾了没反应」又要多一处判据。
        """
        if seg is None:
            return {}
        a = asset_map.get(seg.asset_id)
        m = mat_map.get(a.material_id) if a is not None else None
        return dict(
            asset_code=a.asset_code if a else None,
            asset_material_code=((m.code if m else None) or (a.material_code_snapshot if a else None)),
            asset_material_name=m.name if m else None,
            asset_vendor_serial=a.vendor_serial if a else None,
            segment_id=seg.id, segment_seq=seg.seq, segment_total=total,
            segment_installed_at=seg.installed_at,
            segment_removed_at=seg.removed_at,
            segment_removed_reason=seg.remove_reason,
        )

    # ---- 记录 + 明细（两次查询；不做 N+1） ----
    # 🔴 2026-12-15（§7.6 要点 1 / 6）：**按段过滤**，只取「当前件 / 选中段」的轮次 ——
    #   否则一张凭证会叠着已被换下（甚至已退货）那件实物的结果，而打印件是带签字盖章的
    #   对外凭证，签字人分不清签的是哪件。
    #   `device_asset_id IS NULL` 的记录不能丢（打印最不能出的错就是静默漏数据）：
    #   该设备**只有 1 段**时并入该段（等价于 §5.3 的补录回填，但打印侧要兜住「回填没做成」）；
    #   段数 > 1 时不猜，排除并在 `warnings` 计数。
    #   ⚠️ `target_seg_ids` 取的是 `printed`（**要出凭证**的段），不是 `all_segs` ——
    #      主入口的 `segs_by_dev` 里躺着该设备的历史段，用它当白名单等于没过滤。
    #   ⚠️ 每条记录都要算出「它属于哪一段」（`seg_of_rec`），因为聚合 key 已改为
    #      `(segment_id, stage_id)`（§7.6 要点 2）：不按段分桶，`report` 的「取最新一条」
    #      就会跨段取，印出「系统未通过 / 纸上通过」。
    target_seg_ids = {s.id for s in printed}
    recs_all = (await db.execute(
        select(models.CommissioningRecord)
        .where(models.CommissioningRecord.device_id.in_([d.id for d in devs]),
               models.CommissioningRecord.stage_id.in_(stage_ids))
        .order_by(models.CommissioningRecord.device_id,
                  models.CommissioningRecord.stage_id,
                  models.CommissioningRecord.performed_at,
                  models.CommissioningRecord.id))).scalars().all()

    recs: List[models.CommissioningRecord] = []
    seg_of_rec: Dict[int, Optional[int]] = {}   # record.id → 段 id（None = 无段设备）
    unowned: Dict[Tuple[int, Optional[int]], int] = {}
    for r in recs_all:
        dev_segs = segs_by_dev.get(r.device_id, [])
        rec_seg: Optional[int]
        if r.device_asset_id is not None:
            rec_seg = r.device_asset_id
        elif not dev_segs:
            rec_seg = None                       # 无段设备（存量 / 外部）：行为不变
        elif len(dev_segs) == 1:
            rec_seg = dev_segs[0].id             # 只有一段 ⇒ 归入该段（兜住「回填没做成」）
        else:
            rec_seg = None                       # 段数 > 1：不猜
        if rec_seg is not None and rec_seg not in target_seg_ids:
            continue                             # 属其它段（历史件 / 未选中的段）：不进本凭证
        if r.device_asset_id is None and rec_seg is None and len(dev_segs) > 1:
            unowned[(r.device_id, r.stage_id)] = unowned.get((r.device_id, r.stage_id), 0) + 1
            continue
        recs.append(r)
        seg_of_rec[r.id] = rec_seg
    for (dev_id, _sid), cnt in unowned.items():
        _d = next((d for d in devs if d.id == dev_id), None)
        warnings.append(
            f"{_d.code if _d else dev_id} 有 {cnt} 条未归属记录，未计入本凭证（该设备装过多次实物）")

    rec_items: Dict[int, List[models.CommissioningRecordItem]] = defaultdict(list)
    if recs:
        rows = (await db.execute(
            select(models.CommissioningRecordItem)
            .where(models.CommissioningRecordItem.record_id.in_([r.id for r in recs]))
            .order_by(models.CommissioningRecordItem.record_id,
                      models.CommissioningRecordItem.item_no))).scalars().all()
        for ri in rows:
            rec_items[ri.record_id].append(ri)

    # 提交人用户名（performed_by 是 user id）
    uids = {r.performed_by for r in recs if r.performed_by}
    users = (await db.execute(
        select(models.User.id, models.User.username, models.User.full_name)
        .where(models.User.id.in_(uids)))).all() if uids else []
    uname = {i: (full or un) for i, un, full in users}

    # 🔴 2026-12-15（§7.6 要点 2）：桶 key 从 `(device_id, stage_id)` 改为
    #   `(segment_id, stage_id)`。主入口不加段也不会混（一台设备只取当前件），
    #   但独立入口复用同一个函数 —— 不改 key，「取最新」就会跨段取（T31 专测此点）。
    #   `segment_id` 用 Optional：无段设备（存量 / 外部）为 None，退化回「按设备」。
    recs_by: Dict[Tuple[Optional[int], int], List[models.CommissioningRecord]] = defaultdict(list)
    for r in recs:
        if r.stage_id is None:   # R-0320：stage_id 可空（历史数据），空的不参与按阶段聚合
            continue
        recs_by[(seg_of_rec.get(r.id), r.stage_id)].append(r)

    # 模板名（组标题用）
    tpl_ids = {d.template_id for d in devs if d.template_id}
    tpl_names: Dict[int, str] = {}
    if tpl_ids:
        tpl_names = {t.id: t.name for t in (await db.execute(
            select(models.CommissioningTemplate).where(
                models.CommissioningTemplate.id.in_(tpl_ids)))).scalars().all()}

    groups: Dict[Tuple[Optional[int], int, Optional[int]], schemas.PrintGroupOut] = {}
    not_done: List[schemas.PrintNotDoneOut] = []
    # ⚠️ 这里**不要**再写 `warnings = []`：`warnings` 在函数开头就建好了，此前的
    #    「另有 N 段无权查看」「N 条未归属记录」都在里面。原地重绑会把它们静默丢掉 ——
    #    而 §7.6 要点 9 正是靠这条提示告知「有段被跳过了」（打印最不能出的错是静默漏数据）。
    sig_map: Dict[Tuple[int, int], str] = {}
    # 「应调项合计」= 设备 × 阶段 的**应调项**之和（含未通过/无记录的组合）。
    # ⚠️ 不能写成 `sum(len(dev.items)) * len(stage_ids)`：那样既忽略阶段标签过滤，
    #    又把同项目以外的阶段乘进来，摘要上会出现「应调 720 / 已通过 420」的假缺口。
    item_total = 0

    # 取数单位 = (设备, 段) —— §7.6「打印单位从设备改为装配段」的落点：
    #   主入口：每台设备**恰好一个**元素（当前件；无段设备为 None ⇒ 退化为按设备出，存量零破坏）。
    #           故 `PrintGroupOut.devices[]` 的一个元素恒等于一台设备，一台设备在一份凭证里只出现一次。
    #   独立入口：每段**一个**元素 ⇒ 一段一页，绝不跨段合并（要点 11：一件多段 = 多页）。
    dev_by_id = {d.id: d for d in devs}
    units: List[Tuple[models.Device, Optional[models.CommissioningDeviceAsset]]] = (
        [(dev_by_id[s.device_id], s) for s in printed if s.device_id in dev_by_id]
        if body.scope == "segments"
        else [(d, cur_of[d.id]) for d in devs])

    for dev, seg in units:
        seg_id = seg.id if seg is not None else None
        proj_name = proj_names.get(proj_of_dev[dev.id])
        # 「第 N 件 / 共 M 件」的 M = 该设备**全部**段数（不是本次要打的段数）
        seg_fields = _seg_fields(seg, len(segs_by_dev.get(dev.id, [])))
        # 独立入口的组 key 再带段 id ⇒ 一段一节一页；主入口**不能**带段 id，
        # 否则同一模板/阶段的设备会按各自当前件拆成多组，矩阵表一列一台的版式就散了。
        grp_seg = seg_id if body.scope == "segments" else None
        # 阶段：主入口沿用调用方那组（既有行为与测试不变，含「不同项目已跳过」提示）；
        #       独立入口按段所在项目解析（要点 13）
        sids = (stage_ids_by_proj.get(proj_of_dev[dev.id], [])
                if body.scope == "segments" else stage_ids)
        for sid in sids:
            st = stage_map[sid]
            defs = _item_defs(dev, sid)   # 本阶段应调项（三档口径同 create_record）
            sig = _signature(defs)        # 项签名 = 设备 × 阶段（同模板不同阶段本就不同）
            sig_map[(dev.id, sid)] = sig
            base = dict(
                device_id=dev.id, device_code=dev.code, device_name=_dev_field(dev, "name"),
                stage_id=sid, stage_name=st.name,
            )

            # 阶段必须属于设备的项目（否则是选错了项目阶段，不能伪装成"无记录"）
            if st.project_id != proj_of_dev[dev.id]:
                warnings.append(f"{dev.code} 与阶段「{st.name}」不属于同一项目，已跳过")
                continue

            item_total += len(defs)   # 只统计「设备 × 本项目阶段」的应调项

            rs = recs_by.get((seg_id, sid), [])
            if not rs:
                # R-0320：base 是 dict[str, object]（dict() 字面量推断），解包给 Pydantic
                #   模型时类型信息丢失 —— TypedDict 能解决但为一行构造引入类型定义不划算。
                not_done.append(schemas.PrintNotDoneOut(
                    reason="no_record", **base))
                continue

            if body.mode == "record":
                rounds = []
                for r in rs:
                    rounds.append(schemas.PrintRoundOut(
                        record_no=r.record_no,
                        performed_at=r.performed_at,
                        performed_by_name=uname.get(r.performed_by) if r.performed_by else None,
                        performer_name=r.performer_name,
                        # R-0320：DB 列是 str，CHECK 约束保证只可能是 passed/failed ⇒ cast
                        result=cast('Literal["passed", "failed"]', r.result),
                        summary=r.summary,
                        items=[schemas.PrintRoundItemOut(
                            item_no=ri.item_no, item_name=ri.item_name,
                            standard=next((d["standard"] for d in defs if d["no"] == ri.item_no), None),
                            test_data=ri.test_data, note=ri.note,
                            result=cast('Literal["passed", "failed"]', ri.result),
                        ) for ri in rec_items.get(r.id, [])],
                    ))
                key = (dev.template_id, sid, grp_seg)
                g = groups.get(key)
                if g is None:
                    g = groups[key] = schemas.PrintGroupOut(
                        template_id=dev.template_id,
                        template_name=(tpl_names.get(dev.template_id) if dev.template_id is not None else "手工建档"),
                        stage_id=sid, stage_name=st.name, stage_code=st.code,
                        signature=sig,
                    )
                g.devices.append(schemas.PrintDeviceOut(
                    id=dev.id, code=dev.code,
                    name=_dev_field(dev, "name"), model=_dev_field(dev, "model"),
                    install_location=install_location_text(dev, loc_paths),
                    project_name=proj_name,
                    template_id=dev.template_id,
                    template_name=(tpl_names.get(dev.template_id) if dev.template_id is not None else None),
                    # 🔴 `R-0208`：record 模式逐轮列出，`ok` 仍按「该轮本身是否全过」
                    #    （这一栏的语义是**这一轮**的结论，不是阶段结论）。
                    ok=rs[-1].result == COMMISSIONING_PASSED,
                    rounds=rounds,
                    **seg_fields,   # §7.6 要点 3：实物码 / 物料 / 序列号 / 段号与起止时间
                ))
                continue

            # ---- report ----
            if not defs:
                not_done.append(schemas.PrintNotDoneOut(reason="no_items", **base))
                continue

            rs_report = report_records(rs, reopen_baseline.get((dev.id, sid)))  # B5-16
            # 🔴 2026-10-20（`R-0208`）：**逐项取「最新一条」**，不再取「最后一次 passed」。
            #   旧写法（`ri.result == "passed"` 才收）会把「早期通过、最新又失败」的项
            #   **洗回通过** —— 与新口径「以最新一轮为准」直接冲突。
            #   ⚠️ 判定必须与阶段结论**同一把尺子**：下列 `latest` 的构造与
            #   `commissioning._compute_stage_status_cumulative` 同口径（record id 倒序取首次出现）。
            latest = latest_items(rs_report, rec_items)

            failed = [ri.item_name for _, ri in latest.values() if ri.result != COMMISSIONING_PASSED]
            if failed:
                # ⚠️ 文案/枚举沿用 `last_failed`（schema 的 Literal 契约），但**语义已变**：
                #   现在是「有项的最新一次结果不是通过」，不再指「最后一轮整体未过」。
                not_done.append(schemas.PrintNotDoneOut(
                    reason="last_failed", **base, detail=failed[:MAX_DETAIL_NAMES]))
                continue

            picked: List[schemas.PrintItemOut] = []
            missing: List[str] = []
            for d in defs:
                hit = latest.get(d["no"])
                if hit:
                    r, ri = hit
                    picked.append(schemas.PrintItemOut(
                        item_no=ri.item_no, item_name=ri.item_name,
                        standard=d["standard"], test_data=ri.test_data, note=ri.note,
                        performed_at=r.performed_at, record_no=r.record_no,
                    ))
                else:
                    missing.append(d["name"])

            if missing:
                # 走到这里 = 有项**从未被提交过**（不是"数据不自洽"了 ——
                # `R-0208` 允许分轮提交，部分项本轮/往轮没测是**正常状态**）。
                not_done.append(schemas.PrintNotDoneOut(
                    reason="missing_items", **base, detail=missing[:MAX_DETAIL_NAMES]))
                continue

            key = (dev.template_id, sid, grp_seg)
            g = groups.get(key)
            if g is None:
                g = groups[key] = schemas.PrintGroupOut(
                    template_id=dev.template_id,
                    template_name=(tpl_names.get(dev.template_id) if dev.template_id is not None else "手工建档"),
                    stage_id=sid, stage_name=st.name, stage_code=st.code,
                    signature=sig,
                )
            g.devices.append(schemas.PrintDeviceOut(
                id=dev.id, code=dev.code,
                name=_dev_field(dev, "name"), model=_dev_field(dev, "model"),
                install_location=install_location_text(dev, loc_paths),
                template_id=dev.template_id,
                template_name=(tpl_names.get(dev.template_id) if dev.template_id is not None else None),
                project_name=proj_name,
                # 报告页的「调试人员」= **最新一轮**的提交人（`last` 变量已删，
                # 改用 `rs[-1]`；⚠️ 逐项取值来自各自最新那一轮，故人员取全局最新一轮）
                # ⚠️ `performed_by` 可空（历史数据）⇒ 先判空再查 dict（`dict.get(None)` 与显式 None
                #   语义等价，此处只是让类型收敛，供 mypy 门禁；行为不变）
                performer_name=(
                    (uname.get(rs_report[-1].performed_by) if rs_report[-1].performed_by is not None else None)
                    or rs_report[-1].performer_name or None
                ),
                ok=True, missing_count=0, items=picked,
                **seg_fields,   # §7.6 要点 3：实物码 / 物料 / 序列号 / 段号与起止时间
            ))

    # ---- 同组签名校验（方案承诺的守卫）----
    for g in groups.values():
        sigs = {sig_map.get((d.id, g.stage_id)) for d in g.devices}
        if len(sigs) > 1:
            warnings.append(
                f"模板「{g.template_name or '—'}」/ 阶段「{g.stage_name}」下设备调试项不一致，"
                f"矩阵或合订表头按 {g.devices[0].code} 生成，请核对")

    group_list = sorted(
        groups.values(),
        # 末位 `segment_seq` 只用来给「独立入口里同一台设备的多个件」定序：
        # 主入口一组唯一（一台设备一份），该位不参与比较，排序结果与改造前一致。
        key=lambda g: (g.template_name or "", g.stage_name, g.template_id or 0, g.stage_id,
                       (g.devices[0].segment_seq or 0) if g.devices else 0))

    stats = schemas.PrintStatsOut(
        # ⚠️ 口径不动（§7.6 要点 7「摘要口径不变」）：独立入口一次一件，份数不构成批量；
        #    这里仍是「涉及的设备台数」，页数由 `group_count` 表达。
        device_count=len({d.id for d in devs}),
        stage_count=len(stage_ids),
        group_count=len(group_list),
        item_total=item_total,
        item_passed=sum(len(d.items) for g in group_list for d in g.devices),
        record_count=len(recs),
    )

    return schemas.PrintPayloadOut(
        mode=body.mode, merge=body.merge,
        groups=group_list, not_done=not_done, stats=stats, warnings=warnings,
    )
