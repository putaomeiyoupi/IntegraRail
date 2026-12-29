"""/materials · 套装组成（BOM）CRUD（R-0338：从 materials.py 按域拆出）。"""
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from .. import warehouse_bom as bom
from ..contract_rules import bom_edit_state, bom_edit_states, ensure_bom_edit
from ..database import get_db
from ..deps import get_current_user
from ..permissions import require_permission, require_any

from .materials import _actor_id, _bom_change

router = APIRouter(tags=["物资主数据"])


# ------------------------- 套装组成（BOM，2026-11-07） -------------------------
# 主数据挂在物资档案下：**读用 material:read / 写用 material:write**（2026-12-02 起
# 从 party:* 拆出，物资管理员不再因此获得客户/供应商写权限）。真正的递归计算在 `app/warehouse_bom.py`（纯函数），这里只管 CRUD 与错误文案。

def _bom_labels(mats: dict[int, models.Material], ids) -> dict[int, str]:
    return {int(i): bom.label_of(mats.get(int(i)), int(i)) for i in ids}

async def _bom_edges_with(db: AsyncSession, extra: Optional[models.MaterialBom] = None,
                          skip_id: Optional[int] = None) -> dict[int, list[tuple[int, Decimal]]]:
    """启用中的 BOM 邻接表（可叠加一条尚未落库的行 / 忽略某行），用于保存前校验。"""
    stmt = select(models.MaterialBom).where(models.MaterialBom.is_active.is_(True))
    if skip_id:
        stmt = stmt.where(models.MaterialBom.id != int(skip_id))
    rows = (await db.execute(stmt)).scalars().all()
    edges: dict[int, list[tuple[int, Decimal]]] = {}
    for r in rows:
        edges.setdefault(int(r.product_material_id), []).append(
            (int(r.component_material_id), Decimal(str(r.qty_per)))
        )
    if extra is not None:
        edges.setdefault(int(extra.product_material_id), []).append(
            (int(extra.component_material_id), Decimal(str(extra.qty_per)))
        )
    return edges


async def _expand_bom(db: AsyncSession, mid: int):
    """展开 BOM 树的公共实现（供 `GET /materials/{mid}/bom` 与最小摘要复用）。"""
    root = await db.get(models.Material, mid)
    if root is None:
        raise HTTPException(status_code=404, detail="物资不存在")
    rows = (await db.execute(
        select(models.MaterialBom).order_by(models.MaterialBom.id)
    )).scalars().all()
    by_parent: dict[int, list[models.MaterialBom]] = {}
    for r in rows:
        by_parent.setdefault(int(r.product_material_id), []).append(r)
    mats = await bom.material_map(db, [r.component_material_id for r in rows])
    labels = _bom_labels(mats, [r.component_material_id for r in rows])

    out: list[dict] = []

    def walk(pid: int, depth: int, parent_total: Decimal, path_ids: list[int], seen: set[int]):
        for r in by_parent.get(pid, []):
            cid = int(r.component_material_id)
            if cid in seen:      # 脏数据兜底：不重复展开
                continue
            total = parent_total * Decimal(str(r.qty_per))
            _cm = mats.get(cid)   # 一次取出，避免「判空后又 get 一次」被 mypy 判为可能是 None
            out.append({
                "id": int(r.id), "material_id": cid, "parent_material_id": pid,
                "material_code": _cm.code if _cm is not None else None,
                "material_name": _cm.name if _cm is not None else None,
                "unit": _cm.unit if _cm is not None else None,
                "qty_per": float(r.qty_per), "qty_total": float(total),
                "depth": depth, "is_active": bool(r.is_active),
                "path": bom.path_text(labels, path_ids + [cid]),
                "remark": r.remark,
            })
            walk(cid, depth + 1, total, path_ids + [cid], seen | {cid})

    walk(int(mid), 1, Decimal("1"), [int(mid)], {int(mid)})
    return root, out


@router.get("/materials/options/bom-summary",
            dependencies=[Depends(require_any(
                "material:read", "supply:read", "purchase:read",
                "commissioning:read", "warehouse:read",
            ))])
async def material_bom_summary(mid: int = Query(..., ge=1), db: AsyncSession = Depends(get_db)):
    """BOM 摘要跨模块最小接口（WP11-C）。

    供合同/调试/仓库页的 BOM 徽标悬浮摘要使用（这些岗位不一定有 `material:read`）。
    只回根与子件的**识别/数量/层级/启用态**；**不含** `remark` / `path` / `edit_state` 等编辑态字段。
    完整树（含编辑态）仍走 `GET /materials/{mid}/bom`（仅 `material:read`）。
    """
    root, nodes = await _expand_bom(db, int(mid))
    return {
        "root": {
            "material_id": int(root.id), "material_code": root.code,
            "material_name": root.name, "unit": root.unit,
        },
        "rows": [{
            "material_id": n["material_id"],
            "material_code": n["material_code"],
            "material_name": n["material_name"],
            "qty_per": n["qty_per"],
            "depth": n["depth"],
            "is_active": n["is_active"],
        } for n in nodes],
    }


@router.get("/materials/{mid}/bom", response_model=schemas.BomTreeOut,
            dependencies=[Depends(require_permission("material:read"))])
async def get_material_bom(mid: int, db: AsyncSession = Depends(get_db)):
    """套装组成的**树形子表**（扁平 + depth；含停用行，供恢复）。

    递归展开按父件分组；成环数据（理论上保存时已拦）在此按 visited 剪断，避免无限递归。
    """
    root, nodes = await _expand_bom(db, mid)
    out = [schemas.BomNodeRow(**n) for n in nodes]
    # P1 / B3c：**一次批量**算出根 + 每个节点的三级锁级别（逐节点调单条版就是 N+1）。
    # ⚠️ 级别是按「该物资**作为父件**」判的：根已下单（L2）不代表它下面的子装配也锁定 ——
    #    前端点「+ 子件」进到 L0 子装配时必须仍能改配方。
    states = await bom_edit_states(
        db,
        [int(mid)]
        + [row.material_id for row in out]
        + [row.parent_material_id for row in out],   # 父件显式并入（理论上已覆盖，防御）
    )
    for row in out:
        row.edit_state = states.get(int(row.material_id), "L0")
        # 行内按钮（改用量/停用/删除）作用于「父件 → 本子件」这条边 ⇒ 按**父件**的级别禁用。
        # 表格始终渲染整棵树，跨层级时父件 ≠ 当前视图父件，两者必须分开。
        row.parent_edit_state = states.get(int(row.parent_material_id), "L0")
    return schemas.BomTreeOut(
        material_id=int(root.id), material_code=root.code, material_name=root.name,
        unit=root.unit, rows=out,
        # 根成品自身的级别（前端用「当前父件」取：根 → 这里，子装配 → 对应行的 edit_state）
        edit_state=states.get(int(mid), "L0"),
    )


@router.post("/materials/{mid}/bom", response_model=schemas.BomTreeOut,
             dependencies=[Depends(require_permission("material:write"))])
async def add_material_bom(mid: int, payload: schemas.BomRowCreate,
                           db: AsyncSession = Depends(get_db),
                           current_user: models.User = Depends(get_current_user)):
    """新增一条套装组成。保存前做**成环 + 深度**校验（DFS），错误文案带层级路径。

    P1 / B2 三级锁（方案 §1.3）：L2 永久禁止；L1 必须带 `reason`；L0 原因可选。
    """
    root = await db.get(models.Material, mid)
    if root is None:
        raise HTTPException(status_code=404, detail="物资不存在")
    state = await bom_edit_state(db, int(mid))
    ensure_bom_edit(state=state, reason=payload.reason)
    comp = await db.get(models.Material, payload.component_material_id)
    if comp is None:
        raise HTTPException(status_code=400, detail="子件物资不存在")
    if int(comp.id) == int(mid):
        raise HTTPException(status_code=400, detail="不能把物资自己加为自己的子件")
    if payload.qty_per <= 0:
        raise HTTPException(status_code=400, detail="每 1 单位父件所需数量必须大于 0")
    dup = await db.scalar(select(models.MaterialBom.id).where(
        models.MaterialBom.product_material_id == int(mid),
        models.MaterialBom.component_material_id == int(comp.id),
    ))
    if dup:
        raise HTTPException(
            status_code=400,
            detail="该子件已在套装组成中（可能是已停用的原行）：请直接修改用量、启用原行，或先删除原行后再新增",
        )

    edges = await _bom_edges_with(db, extra=models.MaterialBom(
        product_material_id=int(mid), component_material_id=int(comp.id),
        qty_per=Decimal(str(payload.qty_per)),
    ))
    labels = {int(mid): bom.label_of(root, int(mid)),
              int(comp.id): bom.label_of(comp, int(comp.id))}
    # 精确路径：新边 mid → comp；若 comp 能走回 mid，就是成环
    cyc = bom.path_between(edges, int(comp.id), int(mid))
    if cyc:
        labels.update(_bom_labels(await bom.material_map(db, cyc), cyc))
        raise HTTPException(
            status_code=400,
            detail=f"BOM 成环：{bom.path_text(labels, [int(mid)] + cyc)}（不能把 "
                   f"「{bom.label_of(root, mid)}」加到自己的子件「{bom.label_of(comp, comp.id)}」下）",
        )
    # 兜底校验（库里可能已有历史环）：把邻接表涉及的物料名**全补齐**，
    # 否则报错路径会显示 `#123`，用户看不懂是哪个物料。
    _all_ids = set(edges) | {c for cs in edges.values() for c, _ in cs}
    labels.update(_bom_labels(await bom.material_map(db, _all_ids), _all_ids))
    bom.validate_graph(edges, labels)

    row = models.MaterialBom(
        product_material_id=int(mid), component_material_id=int(comp.id),
        qty_per=Decimal(str(payload.qty_per)), is_active=True, remark=payload.remark,
    )
    db.add(row)
    await db.flush()   # 取 row.id 记留痕（同事务，未提交）
    db.add(_bom_change(
        material_id=int(mid), bom_row_id=int(row.id), action="add",
        old_qty=None, new_qty=Decimal(str(payload.qty_per)),
        reason=payload.reason, actor_id=_actor_id(current_user),
    ))
    await db.commit()
    return await get_material_bom(mid, db)


@router.patch("/materials/bom-rows/{rid}", response_model=schemas.BomTreeOut,
              dependencies=[Depends(require_permission("material:write"))])
async def update_material_bom(rid: int, payload: schemas.BomRowUpdate,
                              db: AsyncSession = Depends(get_db),
                              current_user: models.User = Depends(get_current_user)):
    """修改用量 / 启用状态 / 备注。**重新启用**时同样做成环与深度校验（停用期间可能已变形）。

    P1 / B2 三级锁（方案 §1.3）：锁的判定对象是**父件**（product_material_id），不是这一行 ——
    L2 永久禁止；L1 必须带 `reason`；L0 原因可选。
    """
    row = await db.get(models.MaterialBom, rid)
    if row is None:
        raise HTTPException(status_code=404, detail="套装组成行不存在")
    state = await bom_edit_state(db, int(row.product_material_id))
    ensure_bom_edit(state=state, reason=payload.reason)

    new = payload.model_dump(exclude_unset=True)
    old_qty = Decimal(str(row.qty_per))
    old_active = bool(row.is_active)
    if "qty_per" in new and new["qty_per"] is not None:
        row.qty_per = Decimal(str(new["qty_per"]))
    if "is_active" in new and new["is_active"] is not None:
        row.is_active = bool(new["is_active"])
    if "remark" in new:
        row.remark = new["remark"]

    if row.is_active:
        edges = await _bom_edges_with(db, skip_id=int(row.id))
        edges.setdefault(int(row.product_material_id), []).append(
            (int(row.component_material_id), Decimal(str(row.qty_per)))
        )
        pid, cid = int(row.product_material_id), int(row.component_material_id)
        cyc = bom.path_between(edges, cid, pid)
        if cyc:
            mats = await bom.material_map(db, [pid, cid] + cyc)
            labels = _bom_labels(mats, [pid, cid] + cyc)
            raise HTTPException(
                status_code=400,
                detail=f"BOM 成环：{bom.path_text(labels, [pid] + cyc)}（启用该行会形成循环）",
            )
        # 兜底校验同样补齐全部物料名（库内历史环的报错也要可读，不能只给 #id）
        _all_ids = set(edges) | {c for cs in edges.values() for c, _ in cs}
        bom.validate_graph(edges, _bom_labels(await bom.material_map(db, _all_ids), _all_ids))

    # 留痕：改用量 → update；只切启用状态 → disable / enable；只改备注也算 update。
    if bool(row.is_active) != old_active:
        action = "enable" if row.is_active else "disable"
    else:
        action = "update"
    db.add(_bom_change(
        material_id=int(row.product_material_id), bom_row_id=int(row.id), action=action,
        old_qty=old_qty, new_qty=Decimal(str(row.qty_per)),
        reason=payload.reason, actor_id=_actor_id(current_user),
    ))
    await db.commit()
    return await get_material_bom(int(row.product_material_id), db)


@router.delete("/materials/bom-rows/{rid}",
               dependencies=[Depends(require_permission("material:write"))])
async def delete_material_bom(rid: int, reason: Optional[str] = Query(default=None, max_length=200),
                              db: AsyncSession = Depends(get_db),
                              current_user: models.User = Depends(get_current_user)):
    """删除一条套装组成（历史单据已落 `stock_moves`，不受影响）。

    DELETE 没有 body ⇒ 原因走 query 参数 `?reason=`。P1 / B2 三级锁同 add/update。
    """
    row = await db.get(models.MaterialBom, rid)
    if row is None:
        raise HTTPException(status_code=404, detail="套装组成行不存在")
    state = await bom_edit_state(db, int(row.product_material_id))
    ensure_bom_edit(state=state, reason=reason)

    db.add(_bom_change(
        material_id=int(row.product_material_id), bom_row_id=int(row.id), action="delete",
        old_qty=Decimal(str(row.qty_per)), new_qty=None,
        reason=reason, actor_id=_actor_id(current_user),
    ))
    await db.delete(row)
    await db.commit()
    return {"ok": True, "deleted": rid}
