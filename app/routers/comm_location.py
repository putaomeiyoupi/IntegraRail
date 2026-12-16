"""调试 · 位置树（2026-12-16 新增）。

位置树 = 挂在**项目根**下的第三棵树（每项目一棵、任意深度）；与系统分类树
（`commissioning_categories`）同型，但**不是宿主**：一期不绑定设备/模板、不参与
冻结/滞留，只记录项目中的位置信息。

规则：
- `project_id` 必须是项目树根（`parent_id IS NULL`）—— 后端强制，否则 400
  （分类树只在接口层校验节点存在；这里按 2026-12-16 决定收紧，免得在枝节上
  长出第二棵树还不报错）；
- 读写权限复用 `commissioning:read/report` / `commissioning:write` + 项目根节点级
  ACL（`_require_node_write`），不新增权限码；
- 同级同名 400；顶级重名业务层查重（PG NULL 不参与唯一比较）；
- 删除仅允许叶子（有子节点 400）；停用节点下不允许新增子节点（同项目树/分类树）；
- 树端点不做 offset 切片（保层级完整），仅硬上限 max_nodes，超出 400。
"""
from typing import Dict, Iterable, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..deps import get_current_user
from ..permissions import require_any
from .commissioning import _get_node, _require_node_write, _visible_node_ids

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


def _location_read(
    l: models.CommissioningLocation, level: int, has_child: bool,
) -> schemas.CommissioningLocationRead:
    return schemas.CommissioningLocationRead(
        id=l.id, project_id=l.project_id, parent_id=l.parent_id, name=l.name,
        code=l.code, node_type=l.node_type, sort_order=l.sort_order,
        is_active=l.is_active, remark=l.remark,
        level=level, has_children=has_child, created_at=l.created_at,
    )


def _build_location_reads(
    locs: List[models.CommissioningLocation],
) -> List[schemas.CommissioningLocationRead]:
    """扁平节点 → 带 level / has_children 的读模型列表（组树交给前端，同分类树）。"""
    child_map: Dict[int, List[int]] = {}
    for l in locs:
        if l.parent_id is not None:
            child_map.setdefault(l.parent_id, []).append(l.id)
    level_of: Dict[int, int] = {}
    stack = [(l.id, 1) for l in locs if l.parent_id is None]
    while stack:
        lid, lv = stack.pop()
        level_of[lid] = lv
        for ch in child_map.get(lid, []):
            stack.append((ch, lv + 1))
    return [
        _location_read(l, level_of.get(l.id, 1), l.id in child_map)
        for l in locs
    ]


async def _require_project_root(db: AsyncSession, project_id: int) -> models.ProjectNode:
    """位置树只能挂在项目根下（`parent_id IS NULL`）—— 非根 400。"""
    node = await _get_node(db, project_id, "项目")
    if node.parent_id is not None:
        raise HTTPException(400, "位置树必须挂在项目根下")
    return node


async def _get_location(db: AsyncSession, loc_id: int) -> models.CommissioningLocation:
    loc = await db.get(models.CommissioningLocation, loc_id)
    if loc is None:
        raise HTTPException(404, "位置不存在")
    return loc


async def _dup_location(
    db: AsyncSession, project_id: int, parent_id: Optional[int], name: str,
    exclude_id: Optional[int] = None,
) -> bool:
    stmt = select(models.CommissioningLocation.id).where(
        models.CommissioningLocation.project_id == project_id,
        models.CommissioningLocation.name == name,
    )
    if parent_id is None:
        stmt = stmt.where(models.CommissioningLocation.parent_id.is_(None))
    else:
        stmt = stmt.where(models.CommissioningLocation.parent_id == parent_id)
    if exclude_id is not None:
        stmt = stmt.where(models.CommissioningLocation.id != exclude_id)
    return (await db.scalar(stmt)) is not None


async def _dup_location_code(
    db: AsyncSession, project_id: int, code: str, exclude_id: Optional[int] = None,
) -> bool:
    """位置编码项目内唯一（2026-12-16）：同 project_id 下非空 code 不得重复（跨层级/跨顶级根）。"""
    stmt = select(models.CommissioningLocation.id).where(
        models.CommissioningLocation.project_id == project_id,
        models.CommissioningLocation.code == code,
    )
    if exclude_id is not None:
        stmt = stmt.where(models.CommissioningLocation.id != exclude_id)
    return (await db.scalar(stmt)) is not None


async def location_subtree_ids(db: AsyncSession, loc_id: int) -> set:
    """位置节点子树 id 集（含自身）—— 设备按位置筛选 / 统计 scope 共用。位置不存在 404。"""
    loc = await db.get(models.CommissioningLocation, int(loc_id))
    if loc is None:
        raise HTTPException(404, "位置不存在")
    rows = (await db.execute(
        select(models.CommissioningLocation.id, models.CommissioningLocation.parent_id)
        .where(models.CommissioningLocation.project_id == loc.project_id)
    )).all()
    ch: Dict[Optional[int], list] = {}
    for i, pid in rows:
        if pid is not None:
            ch.setdefault(pid, []).append(i)
    out = {loc.id}
    stack = [loc.id]
    while stack:
        cur = stack.pop()
        for cid in ch.get(cur, []):
            if cid not in out:
                out.add(cid)
                stack.append(cid)
    return out


async def _location_level(db: AsyncSession, loc: models.CommissioningLocation) -> int:
    level = 1
    cur = loc
    guard = 0
    while cur.parent_id is not None and guard < 100:
        parent = await db.get(models.CommissioningLocation, cur.parent_id)
        if parent is None:
            break
        level += 1
        cur = parent
        guard += 1
    return level


async def location_path_map(
    db: AsyncSession, location_ids: Iterable[Optional[int]],
) -> Dict[int, str]:
    """按位置节点 id 集合批量拼全路径（"父 / 子"）；缺失/断链的不进结果。

    一层一层按 IN 查（BFS 补祖先），不逐条查库 —— 设备列表/详情/打印导出共用。
    """
    need = {int(i) for i in location_ids if i is not None}
    if not need:
        return {}
    nodes: Dict[int, tuple] = {}
    pending = set(need)
    while pending:
        rows = (await db.execute(
            select(
                models.CommissioningLocation.id,
                models.CommissioningLocation.name,
                models.CommissioningLocation.parent_id,
            ).where(models.CommissioningLocation.id.in_(pending))
        )).all()
        if not rows:
            break
        nxt = set()
        for lid, name, pid in rows:
            nodes[int(lid)] = (name, pid)
            if pid is not None and pid not in nodes:
                nxt.add(int(pid))
        pending = nxt
    out: Dict[int, str] = {}
    for lid in need:
        if lid not in nodes:
            continue
        chain: List[str] = []
        cur: Optional[int] = lid
        guard = 0
        while cur is not None and cur in nodes and guard < 500:
            name, pid = nodes[cur]
            chain.append(name)
            cur = pid
            guard += 1
        out[lid] = " / ".join(reversed(chain))
    return out


def install_location_text(dev, paths: Dict[int, str]) -> Optional[str]:
    """设备「安装位置」展示值：已绑定位置树 ⇒ 实时全路径（改名跟随）；否则回落旧文本。"""
    lid = getattr(dev, "location_id", None)
    if lid is not None:
        p = paths.get(int(lid))
        if p:
            return p
    return getattr(dev, "install_location", None)


@router.get("/locations", response_model=List[schemas.CommissioningLocationRead])
async def list_locations(
    project_id: int,
    max_nodes: int = Query(2000, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """某项目的位置树（扁平 + parent_id + level/has_children）。

    S9：树端点不做 offset 切片（保层级完整），仅硬上限 max_nodes，超出 400。"""
    await _require_project_root(db, project_id)
    vis = await _visible_node_ids(db, user)
    if vis is not None and project_id not in vis:
        raise HTTPException(403, "无权查看该项目")
    locs = (await db.execute(
        select(models.CommissioningLocation)
        .where(models.CommissioningLocation.project_id == project_id)
        .order_by(models.CommissioningLocation.sort_order, models.CommissioningLocation.id)
    )).scalars().all()
    if len(locs) > max_nodes:
        raise HTTPException(400, f"位置节点数 {len(locs)} 超过单次上限 {max_nodes}")
    if not locs:
        return []
    return _build_location_reads(list(locs))


@router.post("/locations", response_model=schemas.CommissioningLocationRead)
async def create_location(
    body: schemas.CommissioningLocationCreate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    await _require_project_root(db, body.project_id)
    await _require_node_write(db, user, body.project_id)
    if body.parent_id is not None:
        parent = await _get_location(db, body.parent_id)
        if parent.project_id != body.project_id:
            raise HTTPException(400, "父位置不属于该项目")
        if not parent.is_active:
            raise HTTPException(400, "父位置已停用，不能在其下新建")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "位置名称不能为空")
    code = (body.code or "").strip() or None
    if code and await _dup_location_code(db, body.project_id, code):
        raise HTTPException(400, "同项目内已存在相同位置编码")
    if await _dup_location(db, body.project_id, body.parent_id, name):
        raise HTTPException(400, "同级下已存在同名位置")
    loc = models.CommissioningLocation(
        project_id=body.project_id, parent_id=body.parent_id, name=name,
        code=code, node_type=body.node_type, sort_order=body.sort_order,
        remark=body.remark, created_by=user.id,
    )
    db.add(loc)
    try:
        await db.commit()
    except IntegrityError as e:   # 并发兜底（部分唯一索引 uq_cl_project_code / uq_cl_triple）
        await db.rollback()
        raise HTTPException(400, "保存失败：同级位置名称或位置编码已存在") from e
    await db.refresh(loc)
    return _location_read(loc, await _location_level(db, loc), False)


@router.patch("/locations/{location_id}", response_model=schemas.CommissioningLocationRead)
async def update_location(
    location_id: int, body: schemas.CommissioningLocationUpdate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    loc = await _get_location(db, location_id)
    await _require_node_write(db, user, loc.project_id)
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "位置名称不能为空")
        if name != loc.name:
            if await _dup_location(db, loc.project_id, loc.parent_id, name, exclude_id=loc.id):
                raise HTTPException(400, "同级下已存在同名位置")
            loc.name = name
    if "code" in body.model_fields_set:
        code = (body.code or "").strip() or None
        if code and code != loc.code and await _dup_location_code(db, loc.project_id, code, exclude_id=loc.id):
            raise HTTPException(400, "同项目内已存在相同位置编码")
        loc.code = code
    if "node_type" in body.model_fields_set:
        loc.node_type = body.node_type
    if body.sort_order is not None:
        loc.sort_order = body.sort_order
    if body.is_active is not None:
        loc.is_active = body.is_active
    if "remark" in body.model_fields_set:
        loc.remark = body.remark
    try:
        await db.commit()
    except IntegrityError as e:
        await db.rollback()
        raise HTTPException(400, "保存失败：同级位置名称或位置编码已存在") from e
    await db.refresh(loc)
    child_cnt = (await db.scalar(
        select(func.count(models.CommissioningLocation.id))
        .where(models.CommissioningLocation.parent_id == loc.id))) or 0
    return _location_read(loc, await _location_level(db, loc), bool(child_cnt))


@router.delete("/locations/{location_id}")
async def delete_location(
    location_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    loc = await _get_location(db, location_id)
    await _require_node_write(db, user, loc.project_id)
    child_cnt = (await db.scalar(
        select(func.count(models.CommissioningLocation.id))
        .where(models.CommissioningLocation.parent_id == loc.id))) or 0
    if child_cnt:
        raise HTTPException(400, "该位置下有子位置，不能删除")
    dev_cnt = (await db.scalar(
        select(func.count(models.Device.id))
        .where(models.Device.location_id == loc.id))) or 0
    if dev_cnt:
        raise HTTPException(400, f"该位置下有 {dev_cnt} 台设备，请先清除或改绑这些设备的安装位置")
    await db.delete(loc)
    await db.commit()
    return {"ok": True}
