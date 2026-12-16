"""调试 · 设备台账（R-0336 4B：从 commissioning.py 按域拆出）。"""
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

R-0341（2026-12-07）：本文件原有 826 行 / 11 个端点，按域拆为两个子模块，本文件保留
设备档案（列表 / 新建 / 批量生成 / 编辑 / 删除）与共享 helper（`_host_leaf` / `_device_read`）：

- ``comm_device_life``：在册状态（作废 / 恢复 / 迁移 / 重开）
- ``comm_device_stage``：阶段进度（阶段汇总 / 单设备阶段视图）

⚠️ 聚合在 ``app/main.py``（父模块不 include 子模块，否则父子互引成环）。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError  # 审计 P3-3：delete 的库级 RESTRICT 兜底
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import COMMISSIONING_PENDING
from ..capacity import note as capacity_note  # B3：列表全表装载容量红线告警
from ..database import get_db
from ..deps import get_current_user
from ..permissions import require_any

from .commissioning import (
    _cat_leaf,
    _get_category,
    _get_device,
    _get_node,
    _get_template,
    _project_root_of,
    _require_node_write,
    _visible_node_ids,
)
from .comm_asset import _asset_summary, asset_summary_map
from .comm_location import install_location_text, location_path_map, location_subtree_ids
from ..commissioning_device_fields import apply_bound_fields, bound_fields_map

router = APIRouter(prefix="/commissioning", tags=["调试管理"])

# ============================== 4. 设备 ==============================
async def _host_leaf(db, node_id: int) -> bool:
    return not bool((await db.scalar(
        select(func.count(models.ProjectNode.id)).where(models.ProjectNode.parent_id == node_id))) or 0)




async def _resolve_device_location(db, loc_id: int, project_root_id: int) -> models.CommissioningLocation:
    """校验安装位置节点：存在 + 与设备同项目（位置树只挂项目根，project_id = 项目根 id）。"""
    loc = await db.get(models.CommissioningLocation, int(loc_id))
    if loc is None:
        raise HTTPException(404, "位置不存在")
    if loc.project_id != project_root_id:
        raise HTTPException(400, "该位置不属于设备所在项目")
    return loc


async def _device_read(d: models.Device, db) -> schemas.DeviceRead:
    rd = schemas.DeviceRead.model_validate(d)
    if d.template_id is not None:
        tpl = await db.get(models.CommissioningTemplate, d.template_id)
        rd.template_name = tpl.name if tpl else None
    # 台账「实物码」列（§7.4）：当前件 / 外部 / 未装三态由 `asset_external` + 本字段共同表达
    rd.asset_summary = await _asset_summary(db, d)
    # 安装位置（2026-12-16）：已绑定位置树 ⇒ 实时全路径；否则沿用旧文本
    if d.location_id is not None:
        rd.install_location = install_location_text(d, await location_path_map(db, [d.location_id]))
    # 2026-12-16（R-0416）：在装实物码期间，名称/型号/序列号实时取自实物码（唯一真源）
    apply_bound_fields(rd, (await bound_fields_map(db, [d.id])).get(d.id))
    return rd


@router.get("/devices", response_model=List[schemas.DeviceRead])
async def list_devices(
    response: Response,                 # 2026-10-27：回 X-Total-Count（前端分页控件按它算页数）
    node_id: Optional[int] = None,
    category_id: Optional[int] = None,
    template_id: Optional[int] = None,
    location_id: Optional[int] = None,  # 安装位置子树筛选（含子层；2026-12-16）：只出绑定在该位置子树内的设备
    frozen: Optional[int] = None,       # 1=仅冻结 0=仅非冻结 空=全部
    status: Optional[str] = None,       # pending/passed/failed 空=全部
    active_state: Optional[str] = None,  # active|inactive|all 停用位（空=全部，不过滤）
    void_state: Optional[str] = None,    # registered|void|all 在册位（空=all=含作废，不排除）
    include_subtree: bool = False,      # node_id 时含子孙设备
    limit: int = 200,                   # v2.6：默认 200 防全表回包；上限 1000（评审 §3.5 E3 顺带加）
    offset: int = 0,                    # v2.6：分页偏移
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    if node_id is None and category_id is None and template_id is None and location_id is None:
        raise HTTPException(422, "请至少按 节点/分类/模板/位置 之一过滤")
    if limit < 1 or limit > 1000:
        raise HTTPException(422, "limit 应在 1..1000 之间")
    if offset < 0:
        raise HTTPException(422, "offset 不能为负")
    vis = await _visible_node_ids(db, user)
    ids = None
    if node_id is not None:
        await _get_node(db, node_id)
        if vis is not None and node_id not in vis:
            raise HTTPException(403, "无权查看该节点")
        if include_subtree:
            # v2.6（评审 §3.5 E3）：原 `while changed: for n in sub` 是 O(N²) Python 定点迭代，
            # 且重复 select 全表（实际 vis 已聚合过子树）；改为一次查询 + dict DFS = O(N)。
            all_pairs = (await db.execute(
                select(models.ProjectNode.id, models.ProjectNode.parent_id)
            )).all()
            children_of: dict[int, list[int]] = {}
            for nid, pid in all_pairs:
                if pid is not None:
                    children_of.setdefault(pid, []).append(nid)
            ids = set()
            stack = [node_id]
            while stack:
                cur = stack.pop()
                if cur in ids:  # 防环保险（理论上 ProjectNode 无环）
                    continue
                ids.add(cur)
                stack.extend(children_of.get(cur, []))
    stmt = select(models.Device).order_by(models.Device.id)
    if node_id is not None:
        stmt = stmt.where(models.Device.project_node_id.in_(ids or {node_id}))
    if category_id is not None:
        await _get_category(db, category_id)
        stmt = stmt.where(models.Device.category_id == category_id)
    if template_id is not None:
        await _get_template(db, template_id)
        stmt = stmt.where(models.Device.template_id == template_id)
    if location_id is not None:
        loc_ids = await location_subtree_ids(db, location_id)
        stmt = stmt.where(models.Device.location_id.in_(loc_ids))
    if frozen is not None:
        stmt = stmt.where(models.Device.is_frozen.is_(bool(frozen)))
    if status is not None:
        stmt = stmt.where(models.Device.status == status)
    # 🔴 2026-10-10：停用位 / 在册位两个**正交**筛选。
    # ⚠️ **默认不过滤**（空 = 全部）：列表是台账视图，要看全量才不漏；
    #    「默认排除作废/停用」只施加在**统计**上（口径必须干净）⇒ 这个区别是有意的，勿对齐。
    if active_state is not None:
        if active_state == "active":
            stmt = stmt.where(models.Device.is_active.is_(True))
        elif active_state == "inactive":
            stmt = stmt.where(models.Device.is_active.is_(False))
        elif active_state != "all":
            raise HTTPException(422, "active_state 仅支持 active|inactive|all")
    if void_state is not None:
        if void_state == "registered":
            stmt = stmt.where(models.Device.is_void.is_(False))
        elif void_state == "void":
            stmt = stmt.where(models.Device.is_void.is_(True))
        elif void_state != "all":
            raise HTTPException(422, "void_state 仅支持 registered|void|all")
    # 可见性下推 SQL + 回总数（2026-10-27）：
    # ① 原实现先 SQL 分页、再 Python 过滤 vis ⇒ 受限账号某页会缺行（页内条数 < limit）；
    # ② 本端点此前**没有 X-Total-Count**，前端 apiPage 只能拿「当前页行数」当总数
    #    ⇒ 永远 1 页，第 limit+1 台起翻不到（实测 60 台只显示 50 台且标「共 50 条」）。
    if vis is not None:
        stmt = stmt.where(models.Device.project_node_id.in_(vis))
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    rows = (await db.execute(stmt.limit(limit).offset(offset))).scalars().all()
    capacity_note("devices", len(rows))  # B3：本页装载量（分页后不再是全表）
    # paginate-exempt：本端点分页在 **SQL 侧**（limit/offset），helpers 的两个分页器只做内存切片，
    # 无法给出「过滤后总数」；此处用同一份 where 条件的 count(*) 单独计数。
    response.headers["X-Total-Count"] = str(total)  # paginate-exempt：SQL 侧 limit/offset，helpers 只做内存切片
    tids = {d.template_id for d in rows if d.template_id}
    tnames = {}
    if tids:
        tnames = {t.id: t.name for t in (await db.execute(
            select(models.CommissioningTemplate).where(models.CommissioningTemplate.id.in_(tids))
        )).scalars().all()}
    # 🔴 2026-10-10：批量取记录条数（删除可行性真源）。⚠️ **一次 group-by 聚合**，
    #    不逐台 count（那是 N+1）；无记录的设备不进结果集 ⇒ 前端按缺省 0 判。
    rec_counts: dict = {}
    if rows:
        for did, cnt in (await db.execute(
            select(models.CommissioningRecord.device_id,
                   func.count(models.CommissioningRecord.id))
            .where(models.CommissioningRecord.device_id.in_([d.id for d in rows]))
            .group_by(models.CommissioningRecord.device_id)
        )).all():
            rec_counts[did] = cnt
    out = []
    summaries = await asset_summary_map(db, [d.id for d in rows])
    loc_paths = await location_path_map(db, [d.location_id for d in rows if d.location_id is not None])
    # 2026-12-16（R-0416）：在装实物码期间名称/型号/序列号实时取自实物码（批量一次查询）
    bound_fields = await bound_fields_map(db, [d.id for d in rows])
    for d in rows:
        rd = schemas.DeviceRead.model_validate(d)
        if d.template_id in tnames:
            rd.template_name = tnames[d.template_id]
        rd.record_count = rec_counts.get(d.id, 0)
        rd.asset_summary = summaries.get(d.id)
        if d.location_id is not None:
            rd.install_location = install_location_text(d, loc_paths)
        apply_bound_fields(rd, bound_fields.get(d.id))
        out.append(rd)
    return out


@router.post("/devices", response_model=schemas.DeviceRead)
async def create_device(
    body: schemas.DeviceCreate,  # v2.6：原裸 dict（§3.1 A3）改为 Pydantic——必填/类型/长度由 FastAPI 自动 422
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    node = await _get_node(db, body.project_node_id)
    await _require_node_write(db, user, node.id)
    cat = await _get_category(db, body.category_id)
    if cat.project_id != await _project_root_of(db, node.id):
        raise HTTPException(400, "设备宿主节点与分类树不属于同一项目")
    if not await _host_leaf(db, body.project_node_id):
        raise HTTPException(400, "该节点非叶子（有子层），请在叶子节点下挂设备")
    if not await _cat_leaf(db, body.category_id):
        raise HTTPException(400, "该分类非叶子，请在分类树叶子下挂设备")
    if (await db.scalar(select(models.Device.id).where(
            models.Device.project_node_id == body.project_node_id,
            models.Device.category_id == body.category_id,
            models.Device.code == body.code))) is not None:
        raise HTTPException(400, "该(节点,分类)下已存在相同设备编号")
    location_id = None
    if body.location_id is not None:
        loc = await _resolve_device_location(db, body.location_id, await _project_root_of(db, node.id))
        if not loc.is_active:
            raise HTTPException(400, "该位置已停用，不能选作安装位置")
        location_id = loc.id
    dev = models.Device(
        project_node_id=body.project_node_id,
        category_id=body.category_id,
        template_id=None,  # 手工建档不走模板；批量生成走 /devices/batch（DeviceBatchIn）
        code=body.code, name=body.name, model=body.model,
        serial_no=body.serial_no,
        # 绑定位置树后旧文本清空（展示/打印按 location_id 实时派生）；未绑定沿用旧文本入参
        install_location=(None if location_id is not None else body.install_location),
        location_id=location_id,
        status=COMMISSIONING_PENDING, remark=body.remark, created_by=user.id,
    )
    db.add(dev)
    await db.commit()
    await db.refresh(dev)
    return await _device_read(dev, db)


@router.post("/devices/batch", response_model=List[schemas.DeviceRead])
async def batch_create_devices(
    body: schemas.DeviceBatchIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """批量生成（v2.1 核心）：模板 + 编号规则 → count 台设备，code 直接填好。

    铁律：行锁/冲突预检与 INSERT 同一事务；commit 只在全部回写后一次性执行。
    """
    node = await _get_node(db, body.node_id)
    await _require_node_write(db, user, node.id)
    cat = await _get_category(db, body.category_id)
    tpl = await _get_template(db, body.template_id)
    if not await _host_leaf(db, body.node_id):
        raise HTTPException(400, "该节点非叶子，请选择最底层节点生成设备")
    if not await _cat_leaf(db, body.category_id):
        raise HTTPException(400, "该分类非叶子，请在分类树叶子下生成设备")
    if cat.project_id != await _project_root_of(db, body.node_id):
        raise HTTPException(400, "设备节点与分类树不属于同一项目")
    if tpl.category_id != cat.id:
        raise HTTPException(400, "所选模板不属于该系统分类")
    # ── R-0158：停用的模板不得用于**新生成设备**（2026-09-27 使用者拍板）──
    # ⚠️ 前端批量生成弹窗**早就**把停用模板从下拉里滤掉了（`commissioning.js` 的
    #    `S.tpls.filter(t => t.is_active)`），但那时**只有前端在挡** —— 直接调 API 可绕开。
    # ⚠️ 别和「滞留模板」混为一谈：滞留是**分类不再是叶子**派生出来的（表里没有列），
    #    停用是列上的显式状态；两者判据不同、都拦，互不替代。
    if not tpl.is_active:
        raise HTTPException(400, "所选模板已停用，不能用于生成设备")

    # v2.5：编号/命名参数纯来自批量弹窗入参（模板不再保存 no_*，无模板回退）
    no_prefix = (body.no_prefix or "").strip()
    if not no_prefix:
        raise HTTPException(422, "缺少编号固定前缀（批量生成必填）")
    no_start = body.no_start if body.no_start is not None else 1
    if no_start < 0:
        raise HTTPException(422, "编号起始数字不能为负")

    # 冲突预检：生成范围 vs (node, category) 内既有 code（DB 唯一约束兜底）
    codes = []
    width = body.no_length
    for i in range(body.count):
        seq = no_start + i
        suffix = str(seq).zfill(width) if width else str(seq)
        codes.append(f"{no_prefix}{suffix}")
    used = set((await db.execute(
        select(models.Device.code).where(
            models.Device.project_node_id == body.node_id,
            models.Device.category_id == body.category_id,
            models.Device.code.in_(codes),
        ))).scalars().all())
    hit = next((c for c in codes if c in used), None)
    if hit:
        raise HTTPException(400, f"编号冲突（{hit} 已存在），请调整起始数字或前缀")

    devices = []
    for i, code in enumerate(codes):
        name = None
        if body.device_name_pattern:
            name = body.device_name_pattern.replace("{NO}", str(no_start + i)).replace("{SEQ}", str(no_start + i))
        devices.append(models.Device(
            project_node_id=body.node_id, category_id=body.category_id,
            template_id=tpl.id, code=code, name=name,
            # 🔴 2026-10-10（使用者指正）：安装位置**既不在模板、也不在批量生成** ——
            #    它是**设备属性**（每台设备装在哪儿不同、装好后固定）⇒ 逐台在「设备 → 编辑」填。
            #    批量生成时给默认值只会让全批设备静默带上同一个多半错误的位置。
            #    保留 `body.install_location` 入口是为兼容（可选传），但**前端已不再提供**。
            install_location=body.install_location,
            # v2.1.2 快照语义：复制模板 items 为设备自身快照，此后模板增改删不影响本设备
            items=[dict(it) for it in (tpl.items or [])],
            # v2.4 前置条件：同样随快照复制（调试前逐条勾选确认；不计分、不落记录）
            preconditions=[dict(it) for it in (tpl.preconditions or [])],
            status=COMMISSIONING_PENDING, created_by=user.id,
        ))
    db.add_all(devices)
    # 🔴 2026-10-28 并发审计 B5：上面的冲突预检是「先查后插」——两个请求同时生成同一段编号
    #    时可同时通过预检，真正兜底的是 DB 的 UNIQUE(project_node_id, category_id, code)。
    #    此前 commit() 无捕获 ⇒ 撞约束直接 500（用户看到「服务器内部错误」，还以为是系统坏了）。
    #    翻成 409 + 可读原因，与 relocate_devices 同口径。
    try:
        await db.commit()
    except IntegrityError as e:  # noqa: PERF203
        await db.rollback()
        raise HTTPException(
            409,
            "生成失败：所选编号段已被其他人生成（并发提交），请刷新后重试或改用其它起始编号",
        ) from e
    for d in devices:
        await db.refresh(d)
    out = []
    for d in devices:
        rd = schemas.DeviceRead.model_validate(d)
        rd.template_name = tpl.name
        out.append(rd)
    return out


@router.patch("/devices/{device_id}", response_model=schemas.DeviceRead)
async def update_device(
    device_id: int, body: schemas.DeviceUpdate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    # 🔴 2026-12-16（R-0416）：绑定实物码期间，名称/型号/序列号来自实物码（实时派生），
    #    设备台账**不能反向编辑**这三项；试图改成与实物码不同的值 ⇒ 400（可读文案）。
    #    未绑定（未装/外部/拆下后）照旧可自由编辑。
    locked = ("name", "model", "serial_no")
    if any(f in body.model_fields_set for f in locked):
        bf = (await bound_fields_map(db, [dev.id])).get(dev.id)
        if bf:
            labels = {"name": "名称", "model": "型号", "serial_no": "序列号"}
            for f in locked:
                if f in body.model_fields_set and getattr(body, f) != bf.get(f):
                    raise HTTPException(
                        400,
                        f"{labels[f]}来自实物码 {bf.get('asset_code')}，不能反向修改；"
                        "如需修改请在库存台账维护实物码/物料资料，或先拆下实物码",
                    )
    if body.name is not None:
        dev.name = body.name
    if body.model is not None:
        dev.model = body.model
    if body.serial_no is not None:
        dev.serial_no = body.serial_no
    if body.install_location is not None:
        dev.install_location = body.install_location
    # 安装位置树（2026-12-16）：三态 —— 不传=不改；传 null=清除（连旧文本）；传 id=绑定（清旧文本）
    if "location_id" in body.model_fields_set:
        if body.location_id is None:
            dev.location_id = None
            dev.install_location = None
        else:
            loc = await _resolve_device_location(
                db, body.location_id, await _project_root_of(db, dev.project_node_id))
            if loc.id != dev.location_id and not loc.is_active:
                raise HTTPException(400, "该位置已停用，不能选作安装位置")
            dev.location_id = loc.id
            dev.install_location = None
    if body.is_active is not None:
        # 🔴 2026-10-10：作废设备的启停**不可达**（不变式 `is_void ⇒ not is_active`）。
        #    这里拦的是**直调 PATCH**（绕过前端按钮）⇒ 不拦就会出现「作废且启用」这种
        #    概念矛盾状态，且 UI 上无法自愈（前端根本不给启用按钮）。
        #    唯一出路 = 先「恢复在册」。
        if dev.is_void:
            raise HTTPException(400, "该设备已作废，启用/停用不可用；请先「恢复在册」")
        dev.is_active = body.is_active
    if body.remark is not None:
        dev.remark = body.remark
    await db.commit()
    await db.refresh(dev)
    return await _device_read(dev, db)


@router.delete("/devices/{device_id}")
async def delete_device(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)
    # 🔴 2026-10-10：冻结设备**先拦在删除之前**。
    # ⚠️ 冻结 = 宿主节点不是叶子（v2.3 单维），设计上的出路口是「迁移」——
    #    迁移会同时换宿主并解冻。若允许删除，就等于用「删档」绕过「迁档」这道手续，
    #    且与前端同行的「编辑」按钮（对冻结设备隐藏）自相矛盾：
    #    出现「不能改、但能删」的反常组合。
    # ⚠️ 检查顺序放在**记录判定之前**：冻结是更本质的约束（先解冻再谈删不删）。
    if dev.is_frozen:
        raise HTTPException(400, "该设备已冻结（宿主节点非叶子），不能删除；请先「迁移」到叶子节点再操作")
    rec_cnt = (await db.scalar(select(func.count(models.CommissioningRecord.id))
                               .where(models.CommissioningRecord.device_id == dev.id))) or 0
    if rec_cnt:
        raise HTTPException(400, "该设备已有调试记录，不能删除（可停用）")
    if dev.is_void:
        # 🔴 已作废设备：**先恢复在册**再删 —— 否则「作废」会退化成永久隐藏，
        #    而作废的语义只是「不参与口径」，不是「不可逆销案」。
        raise HTTPException(400, "该设备已作废，不能删除；请先「恢复在册」再操作")
    await db.delete(dev)
    await db.commit()
    return {"ok": True}
