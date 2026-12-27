"""资料库标签树端点（2026-09-05 资料库三原则落地）。

三原则：1) 文件查找与权限管理基于标签；2) 标签树形组织；3) 每文件可有多个标签。

- 标签**全局共享**（用户拍板）：不按项目/合同隔离，跨项目文件按同一标签检索；
  与物资分类（categories，合同级隔离）刻意不同。
- 树形：单亲（parent_id 自引用），NULL=顶级；level 由 API 层按父级推导（1 起）。
- 唯一约束 (parent_id, name)：同父不重名、跨父可同名。
  ⚠️ PG 唯一约束对 parent_id IS NULL 不去重 → 业务层用 is_not_distinct_from 显式查重。
- 删除守卫：有子节点（RESTRICT 兜底）或有文件挂载（RESTRICT 兜底）返回 400 拒绝；
  软删除不引入（标签是检索维度，删错重建成本低，硬删 + 守卫足够）。
- 权限：树 CRUD 需 library:write；查询标签树需 library:read。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select, func, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas
from ..deps import get_current_user
from ..permissions import has_permission, require_permission, ADMIN_CODE
from ..library_perm import build_acl_from_db, ACCESS_READ, ACCESS_WRITE, invalidate_acl_cache
from ..system_trees import SYSTEM_ROOT_NAMES, tag_system_root_name

router = APIRouter(prefix="/library-tags", tags=["资料库标签"])

# 标签名长度（与 models.String(80) 同步）
MAX_NAME_LEN = 80


def _check_name(name: Optional[str]) -> str:
    name = (name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="标签名称不能为空")
    if len(name) > MAX_NAME_LEN:
        raise HTTPException(status_code=400, detail=f"标签名称过长（最多 {MAX_NAME_LEN} 字）")
    return name


async def _load_tree(db: AsyncSession) -> list[models.LibraryTag]:
    """一次取出全部标签节点（树规模小，<1k 个节点全量加载）。"""
    rows = (await db.execute(
        select(models.LibraryTag).order_by(models.LibraryTag.id)
    )).scalars().all()
    return list(rows)


def _build_read(nodes: list[models.LibraryTag],
                child_count: dict[int, int],
                file_count: dict[int, int]) -> list[schemas.LibraryTagRead]:
    """节点列表 → 树形响应（含 level 推导、子节点数、挂载文件数、系统树标记）。"""
    by_id = {n.id: n for n in nodes}
    # D-19：system 标记 = 沿祖先上溯到根，根名 ∈ 系统保留树名集合
    def _root_name(n):
        cur = n
        depth = 0
        while cur.parent_id is not None and depth < 100:
            cur = by_id.get(cur.parent_id)
            if cur is None:
                break
            depth += 1
        if cur is not None and cur.parent_id is None and cur.name in SYSTEM_ROOT_NAMES:
            return cur.name
        return None

    out: list[schemas.LibraryTagRead] = []
    for n in nodes:
        level = 1
        cur = n.parent_id
        depth = 0
        while cur is not None and depth < 100:  # 环保护（理论上单亲树无环）
            p = by_id.get(cur)
            if p is None:
                break
            level += 1
            cur = p.parent_id
            depth += 1
        out.append(schemas.LibraryTagRead(
            id=n.id, parent_id=n.parent_id, name=n.name,
            exclusive=bool(n.exclusive),
            level=level,
            child_count=child_count.get(n.id, 0),
            file_count=file_count.get(n.id, 0),
            system=_root_name(n) is not None,
        ))
    return out


async def _tree_view(db: AsyncSession) -> list[schemas.LibraryTagRead]:
    """整棵树的统一视图（GET/POST/PATCH 共用，保证口径一致）。

    含：节点列表、子节点计数、挂载文件计数（含子孙递归求和）。"""
    nodes = await _load_tree(db)
    if not nodes:
        return []
    child_counts: dict[int, int] = dict((await db.execute(  # type: ignore[arg-type]
        select(models.LibraryTag.parent_id, func.count(models.LibraryTag.id))
        .where(models.LibraryTag.parent_id.is_not(None))
        .group_by(models.LibraryTag.parent_id)
    )).all())
    by_id = {n.id: n for n in nodes}
    children_of: dict[int, list[int]] = {}
    for n in nodes:
        if n.parent_id is not None:
            children_of.setdefault(n.parent_id, []).append(n.id)

    def _descendants(tid: int) -> set[int]:
        out: set[int] = {tid}
        stack = list(children_of.get(tid, []))
        while stack:
            c = stack.pop()
            if c in out:
                continue
            out.add(c)
            stack.extend(children_of.get(c, []))
        return out

    tag_counts: dict[int, int] = dict((await db.execute(
        select(models.AttachmentTag.tag_id, func.count(models.AttachmentTag.attachment_id))
        .group_by(models.AttachmentTag.tag_id)
    )).all())
    file_counts: dict[int, int] = {}
    for n in nodes:
        total = 0
        for t in _descendants(n.id):
            total += tag_counts.get(t, 0)
        file_counts[n.id] = total
    return _build_read(nodes, child_counts, file_counts)


@router.get("", response_model=List[schemas.LibraryTagRead])
async def list_library_tags(request: Request,
                            max_nodes: int = Query(2000, ge=1, le=2000,
                                                   description="节点数硬上限（S9 兜底：树形端点不做切片——切片会断层级；仅防极端膨胀全表回包）"),
                            user: models.User = Depends(get_current_user),
                            db: AsyncSession = Depends(get_db)):
    """返回整棵标签树（扁平列表，前端自行组树/折叠）。library:read 可查。

    标签级 ACL（2026-09-05）：非 super-admin 只可见「开放树全部节点 ∪ 自己有读授权的
    配置树节点（含其祖先，保证树形展示不断链）」。配置树节点名是敏感信息（项目名），
    未授权用户看不到，防止枚举泄露。

    S9（评审 §5）：树形端点**不做 offset 切片**（切片产生孤儿节点破坏树语义），
    仅以 ``max_nodes``（默认=上限 2000）作服务端兜底；超限时 400 提示走归档筛选。
    """
    if not has_permission(user, "library:read"):
        raise HTTPException(status_code=403, detail="无权限查看标签树（缺少 library:read）")
    view = await _tree_view(db)
    if has_permission(user, ADMIN_CODE):
        for t in view:   # F6-07：超级管理员全部可写（前端据此启用勾选）
            t.can_write = True
        if len(view) > max_nodes:
            raise HTTPException(status_code=400,
                                detail=f"标签树节点数（{len(view)}）超过上限 {max_nodes}，请先归档整理")
        return view
    ctx = await build_acl_from_db(db)
    visible = ctx.visible_nodes(user.id, ACCESS_READ)
    if visible is None:
        # 尚无任何授权配置 → 全量可见且全可写（与 _require_tag_write 的开放语义一致）
        for t in view:
            t.can_write = True
        if len(view) > max_nodes:
            raise HTTPException(status_code=400,
                                detail=f"标签树节点数（{len(view)}）超过上限 {max_nodes}，请先归档整理")
        return view
    if not visible:
        return []
    out = [t for t in view if t.id in visible]
    # F6-07：节点级写权（上传/改标签页据此把只读标签置灰，避免提交才 403）
    for t in out:
        t.can_write = bool(ctx.tag_allowed(user.id, t.id, ACCESS_WRITE))
    if len(out) > max_nodes:
        raise HTTPException(status_code=400,
                            detail=f"可见标签节点数（{len(out)}）超过上限 {max_nodes}，请先归档整理")
    return out


async def _require_tag_write(db: AsyncSession, user: models.User, tag_id: int,
                             what: str) -> None:
    """标签级写守卫：非 super-admin 须对该标签子树持有 write 授权。

    - 该标签所在树未配置授权（开放）→ 放行（现状语义）；
    - 已配置树内无 write 授权 → 403，提示先找管理员开通（避免把「全局 library:write
      可写」误解为任意子树可写）。
    """
    # D-19：系统管理树（合同/物资/业务附件）不可人工编辑——连 admin 也拒绝；
    # 只能由业务生命周期（合同/物资/附件归档）驱动。须在 ACL 检查前拦截。
    sys_root = await tag_system_root_name(db, tag_id)
    if sys_root is not None:
        raise HTTPException(
            status_code=400,
            detail=f"「{sys_root}」为系统管理树，标签由业务操作自动维护，不支持在资料库中编辑",
        )
    if has_permission(user, ADMIN_CODE):
        return
    ctx = await build_acl_from_db(db)
    if not ctx.tag_allowed(user.id, tag_id, ACCESS_WRITE):
        raise HTTPException(
            status_code=403,
            detail=f"无该标签子树的写授权，无法{what}；请先在「资料库权限管理」中为当前账号开通",
        )


@router.post("", response_model=schemas.LibraryTagRead,
             dependencies=[Depends(require_permission("library:write"))])
async def create_library_tag(payload: schemas.LibraryTagCreate,
                             user: models.User = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)):
    """新建标签。parent_id 缺省/None=顶级（一棵新树之根）。同一父级下重名返回 409。

    exclusive 仅在创建根标签时生效；非根节点忽略（互斥性是树根的属性）。"""
    name = _check_name(payload.name)
    parent_id = payload.parent_id
    # D-19：禁止手建系统树同名根（合同/物资/业务附件）——系统树根名保留给系统使用
    if parent_id is None and name in SYSTEM_ROOT_NAMES:
        raise HTTPException(
            status_code=400,
            detail=f"「{name}」为系统保留树名（业务操作自动维护），不支持手动新建同名树",
        )
    if parent_id is not None:
        parent = await db.get(models.LibraryTag, parent_id)
        if not parent:
            raise HTTPException(status_code=404, detail="父标签不存在")
        await _require_tag_write(db, user, parent_id, "在该标签下新建子标签")
    dup = (await db.execute(
        select(models.LibraryTag.id).where(
            models.LibraryTag.name == name,
            models.LibraryTag.parent_id.is_not_distinct_from(parent_id),
        )
    )).first()
    if dup:
        raise HTTPException(status_code=409, detail="该父标签下已存在同名标签")
    exclusive = payload.exclusive and parent_id is None   # 互斥仅对树根有效
    tag = models.LibraryTag(parent_id=parent_id, name=name, exclusive=exclusive)
    db.add(tag)
    try:
        await db.commit()
        await db.refresh(tag)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="该父标签下已存在同名标签")
    invalidate_acl_cache()  # S2：新增标签 → ACL 树结构变更 → 失效缓存
    # 返回该节点（统一口径：含 level/child_count/file_count）
    view = await _tree_view(db)
    return next(t for t in view if t.id == tag.id)


@router.patch("/{tag_id}", response_model=schemas.LibraryTagRead,
              dependencies=[Depends(require_permission("library:write"))])
async def update_library_tag(tag_id: int, payload: schemas.LibraryTagUpdate,
                             user: models.User = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)):
    """改标签名（同级重名返回 409）；exclusive 创建后锁定：PATCH 尝试变更根节点互斥属性返回 400（非根节点携带则忽略）。"""
    tag = await db.get(models.LibraryTag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="标签不存在")
    await _require_tag_write(db, user, tag_id, "重命名该标签")
    name = _check_name(payload.name)
    if name != tag.name:
        # D-19：顶级（非系统树）改名成系统保留名 → 拒绝（防止伪造系统树根）
        if tag.parent_id is None and name in SYSTEM_ROOT_NAMES:
            raise HTTPException(
                status_code=400,
                detail=f"「{name}」为系统保留树名（业务操作自动维护），不可用作自定义树名",
            )
        dup = (await db.execute(
            select(models.LibraryTag.id).where(
                models.LibraryTag.name == name,
                models.LibraryTag.parent_id.is_not_distinct_from(tag.parent_id),
                models.LibraryTag.id != tag_id,
            )
        )).first()
        if dup:
            raise HTTPException(status_code=409, detail="该父标签下已存在同名标签")
        tag.name = name
    # exclusive：**创建后锁定**（用户拍板：树是否单选在创建时一次决定，不可更改）。
    # 若 PATCH 尝试变更（且与当前值不同）→ 400 明确提示；非根节点携带则忽略。
    if payload.exclusive is not None and tag.parent_id is None:
        if bool(payload.exclusive) != bool(tag.exclusive):
            raise HTTPException(
                status_code=400,
                detail="树级互斥（单选）属性在创建后不可更改；如需变更请重建该树",
            )
    try:
        await db.commit()
        await db.refresh(tag)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="该父标签下已存在同名标签")
    invalidate_acl_cache()  # S2：标签改名/移动 → parent_of 树结构变化 → 失效缓存
    # 返回完整树形响应（与 POST/GET 口径一致：含 level/child_count/file_count）
    view = await _tree_view(db)
    return next(t for t in view if t.id == tag_id)


@router.delete("/{tag_id}", dependencies=[Depends(require_permission("library:write"))])
async def delete_library_tag(tag_id: int,
                             user: models.User = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)):
    """删除标签。有子节点或有文件挂载返回 400 拒绝（RESTRICT 兜底）。"""
    tag = await db.get(models.LibraryTag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="标签不存在")
    await _require_tag_write(db, user, tag_id, "删除该标签")
    # 有子节点
    child = (await db.execute(
        select(models.LibraryTag.id).where(models.LibraryTag.parent_id == tag_id).limit(1)
    )).first()
    if child:
        raise HTTPException(status_code=400, detail="该标签存在子标签，请先删除或迁移子标签")
    # 有文件挂载
    mounted = (await db.execute(
        select(models.AttachmentTag.attachment_id)
        .where(models.AttachmentTag.tag_id == tag_id).limit(1)
    )).first()
    if mounted:
        raise HTTPException(status_code=400, detail="该标签已被文件使用，请先移除文件上的该标签")
    await db.delete(tag)
    await db.commit()
    invalidate_acl_cache()  # S2：删除标签 → parent_of 树结构变化 → 失效缓存
    return {"ok": True}