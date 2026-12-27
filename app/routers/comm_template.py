"""调试 · 设备调试模板（R-0336 4B：从 commissioning.py 按域拆出）。"""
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
import copy
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import TEMPLATE_COPY_COPIED, TEMPLATE_COPY_REJECTED, TEMPLATE_COPY_RENAMED
from ..database import get_db
from ..deps import get_current_user
from ..helpers import paginate_rows
from ..permissions import require_any





from .commissioning import (
    _apply_common_template_fields, _cat_leaf, _copy_template_materials,
    _dedup_template_name, _get_category,
    _get_template, _project_stage_ids, _require_node_write, _require_shared_write,
    _set_template_materials, _strip_foreign_stages, _template_material_ids_map,
    _validate_item_stages, _validate_template_items, _validate_template_preconditions,
    _visible_node_ids,
)

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ============================== 3. 设备调试模板 ==============================
#: 池内模板在列表里显示的固定分组名 —— **不得**换成真实项目名 / 分类名（防结构泄漏）。
_SHARED_LIB_LABEL = "共享模板库"


@router.get("/templates", response_model=List[schemas.CommissioningTemplateRead])
async def list_templates(
    response: Response,
    category_id: Optional[int] = None,
    scope: str = Query(
        "project",
        pattern="^(project|shared|all)$",
        description="project=项目内模板（默认，行为与改动前逐字一致）；"
                    "shared=共享模板库（池内，不做项目可见性过滤）；all=两者",
    ),
    limit: int = Query(200, ge=1, le=1000, description="每页条数（S9：默认 200，最大 1000）"),
    offset: int = Query(0, ge=0, description="偏移量"),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """模板列表（v2.6 起支持 `scope` 三态）。

    · `project`（**默认**）：只返回**项目内**模板，可见性按项目 ACL 过滤 ——
      **与改动前逐字一致**（`category_id` 过滤 + `_visible_node_ids`），现有调用方零感知；
    · `shared`：只返回**共享模板库**（池内）模板 —— 对**所有登录用户可见**（不参与项目 ACL），
      `category_name` 固定为「共享模板库」⇒ **响应里不出现任何项目名 / 分类名**；
    · `all`：两者都返回。

    ⚠️ 池内模板必须**先分出**再处理：它的 `category_id` 是 NULL，若混进下面那条
       「分类已删的孤儿模板」分支会被**静默跳过**（`cats.get(None)` 恒为 None）。
    ⚠️ `scope=shared` 时**忽略** `category_id`（池内不挂分类，带上它只会恒空）。
    """
    stmt = select(models.CommissioningTemplate).order_by(models.CommissioningTemplate.id)
    if scope == "project":
        stmt = stmt.where(models.CommissioningTemplate.is_shared.is_(False))
    elif scope == "shared":
        stmt = stmt.where(models.CommissioningTemplate.is_shared.is_(True))
    if scope != "shared" and category_id is not None:
        await _get_category(db, category_id)
        stmt = stmt.where(models.CommissioningTemplate.category_id == category_id)
    tpls = (await db.execute(stmt)).scalars().all()
    cat_ids = {t.category_id for t in tpls if t.category_id is not None}
    cats = {}
    if cat_ids:
        cats = {c.id: c for c in (await db.execute(
            select(models.CommissioningCategory).where(
                models.CommissioningCategory.id.in_(cat_ids)))).scalars().all()}
    vis = await _visible_node_ids(db, user)
    out = []
    for t in tpls:
        d = schemas.CommissioningTemplateRead.model_validate(t)
        if t.is_shared:
            # 池内模板：**不参与项目可见性过滤**（对所有登录用户可见）；
            # category_name 用固定文案 ⇒ 不泄漏任何项目名 / 分类名（R-0151 收口条件第 ② 条）。
            d.category_name = _SHARED_LIB_LABEL
            out.append(d)
            continue
        c = cats.get(t.category_id) if t.category_id is not None else None
        if c is None:
            continue  # 分类已删的孤儿模板（FK RESTRICT 下不应存在，双保险）
        if vis is not None and c.project_id not in vis:
            continue  # 项目不可见 → 模板不可见（分类树按项目整树共享）
        d.category_name = c.name
        out.append(d)
    # 适用物料：**一次聚合**填充（列表 100 行不做 100 次查询，§7.1）
    mmap = await _template_material_ids_map(db, [d.id for d in out])
    for d in out:
        d.material_ids = mmap.get(d.id, [])
    # S9 分页：可见性过滤已在 Python 层完成 → 此处只做计数 + 切片（X-Total-Count = 可见总数）。
    return paginate_rows(out, response=response, limit=limit, offset=offset)


@router.post("/templates", response_model=schemas.CommissioningTemplateRead)
async def create_template(
    body: schemas.CommissioningTemplateCreate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    cat = await _get_category(db, body.category_id)
    await _require_node_write(db, user, cat.project_id)
    # 模板只能挂分类树叶子
    if (await db.scalar(select(func.count(models.CommissioningCategory.id))
                        .where(models.CommissioningCategory.parent_id == cat.id))) or 0:
        raise HTTPException(400, "只能在该分类树的叶子分类下创建模板")
    if (await db.scalar(select(models.CommissioningTemplate.id).where(
            models.CommissioningTemplate.category_id == cat.id,
            models.CommissioningTemplate.name == body.name.strip()))) is not None:
        raise HTTPException(400, "该分类下已存在同名模板")
    items = [it.model_dump() for it in body.items]
    _validate_template_items(items)
    _validate_item_stages(items, await _project_stage_ids(db, cat.project_id))
    pres = [it.model_dump() for it in body.preconditions]
    _validate_template_preconditions(pres)
    tpl = models.CommissioningTemplate(
        category_id=cat.id, name=body.name.strip(), description=body.description,
        items=items, preconditions=pres, remark=body.remark, created_by=user.id,
    )
    db.add(tpl)
    # flush 拿 id 后写清单（清单行需要 template_id）；仍在**同一个事务**里，一次 commit。
    await db.flush()
    await _set_template_materials(db, tpl, body.material_ids)
    await db.commit()
    await db.refresh(tpl)
    d = schemas.CommissioningTemplateRead.model_validate(tpl)
    d.category_name = cat.name
    # 回填**落库后**的清单（已去重 + 按物料 id 排序），不直接用请求体 —— 前端要拿真值。
    d.material_ids = (await _template_material_ids_map(db, [tpl.id])).get(tpl.id, [])
    return d


@router.post("/templates/shared", response_model=schemas.CommissioningTemplateRead)
async def create_shared_template(
    body: schemas.SharedTemplateCreate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """在**共享模板库**新建模板（池内模板：`is_shared=true` 且 `category_id IS NULL`）。

    ⚠️ 池内模板**不能直接用于生成设备**（v2.6 核心边界）—— 设备定位由项目树节点 + 分类树分类
       两个**必填**字段决定，而池内模板不属任何项目、「设备该挂哪」定不了。要使用必须先
       `POST /templates/{id}/copy` 复制到某个项目的分类叶子。
       ⚠️ 实现上**无需**新增禁止逻辑：`POST /devices/batch` 现有的
       `tpl.category_id != cat.id` 校验天然拦住（NULL 恒不等于任何分类 id）。

    权限 = `_require_shared_write`（全局码，非节点级 ACL —— 池内模板没有可挂的项目节点）。
    """
    _require_shared_write(user)
    name = body.name.strip()
    dup = await db.scalar(select(models.CommissioningTemplate.id).where(
        models.CommissioningTemplate.is_shared.is_(True),
        models.CommissioningTemplate.name == name,
    ))
    if dup is not None:
        raise HTTPException(400, "共享模板库中已存在同名模板")
    items = [it.model_dump() for it in body.items]
    _validate_template_items(items)
    # ⚠️ 池内模板**强制清空 stages**：阶段是项目级字典，池内模板不属任何项目 ⇒ 任何 stage_id
    #    复制到别的项目后都是悬空引用（该项在任何阶段都不出现）。前端不渲染该控件，这里再兜一道
    #    （防直调 API / 未来误加控件）—— 与 `update_template` 的池内分支同口径。
    for it in items:
        it["stages"] = []
    pres = [it.model_dump() for it in body.preconditions]
    _validate_template_preconditions(pres)
    tpl = models.CommissioningTemplate(
        category_id=None, is_shared=True, name=name, description=body.description,
        items=items, preconditions=pres, remark=body.remark, created_by=user.id,
    )
    db.add(tpl)
    await db.flush()
    await _set_template_materials(db, tpl, body.material_ids)
    await db.commit()
    await db.refresh(tpl)
    d = schemas.CommissioningTemplateRead.model_validate(tpl)
    d.category_name = _SHARED_LIB_LABEL
    d.material_ids = (await _template_material_ids_map(db, [tpl.id])).get(tpl.id, [])
    return d


async def _copy_one_template_for_batch(
    db: AsyncSession, tid: int, tgt_id: int, tgt_stage_ids, used, user,
) -> Tuple[schemas.TemplateBatchCopyItem, Optional[models.CommissioningTemplate]]:
    """批量复制里的**单条**（不 commit，由调用方统一提交）。

    条目级问题一律转成 `rejected` 而不是抛错（「不跳过、不报错」的逐条结论口径）；
    成功时返回 `(item, new_tpl)`，失败返回 `(item, None)`。
    """
    src = await db.scalar(select(models.CommissioningTemplate).where(
        models.CommissioningTemplate.id == tid))
    if src is None:
        return schemas.TemplateBatchCopyItem(
            template_id=tid, status=TEMPLATE_COPY_REJECTED, reason="模板不存在"), None
    if not src.is_shared:
        return schemas.TemplateBatchCopyItem(
            template_id=tid, name=src.name, status=TEMPLATE_COPY_REJECTED,
            reason="该模板不在共享模板库中"), None
    if not src.is_active:
        # R-0158 口径：停用 = 冻结一切新用途（含被复制）
        return schemas.TemplateBatchCopyItem(
            template_id=tid, name=src.name, status=TEMPLATE_COPY_REJECTED, reason="模板已停用"), None
    # 深拷贝：浅拷会让两条模板共享同一批 dict，改一条污染另一条
    items = copy.deepcopy(list(src.items or []))
    pres = copy.deepcopy(list(src.preconditions or []))
    try:
        _validate_template_items(items)
        _validate_template_preconditions(pres)
    except HTTPException as exc:
        # 单条内容不合法不该拖垮整批 —— 转成逐条 rejected（与单条 copy 的校验口径一致）
        return schemas.TemplateBatchCopyItem(
            template_id=tid, name=src.name, status=TEMPLATE_COPY_REJECTED,
            reason=f"源模板内容不合法：{exc.detail}"), None
    # 源恒为池内模板（上面已判 `is_shared`），其 stages 恒空；仍统一走剔除以保持与单条 copy 同构
    items = await _strip_foreign_stages(items, tgt_stage_ids)
    final = _dedup_template_name(src.name, used)
    used.add(final)          # 本批后面的条目要看得见这个名字
    new_tpl = models.CommissioningTemplate(
        category_id=tgt_id, is_shared=False, name=final,
        description=src.description, items=items, preconditions=pres,
        remark=src.remark, created_by=user.id,
    )
    db.add(new_tpl)
    # 清单随模板一起复制（漏了就是「模板有物料、复制后没有」，§6.1 六条路径之一）。
    # flush 拿 id、仍在同一事务里（本端点刻意只 commit 一次）。
    await db.flush()
    await _copy_template_materials(db, src.id, new_tpl)
    item = schemas.TemplateBatchCopyItem(
        template_id=tid, name=src.name,
        status=TEMPLATE_COPY_COPIED if final == src.name else TEMPLATE_COPY_RENAMED,
        reason=None if final == src.name else "目标分类已有同名，已自动改名",
        new_name=final,
    )
    return item, new_tpl


@router.post("/templates/batch-copy", response_model=schemas.TemplateBatchCopyResult)
async def batch_copy_templates(
    body: schemas.TemplateBatchCopyIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """把**共享模板库**里的 N 个模板，一次复制到**同一个**目标分类叶子（R-0156）。

    与单条 `POST /templates/{id}/copy` 的分工：**同一套校验、同一个落库形态**，差别只在
    「入参是集合、结果是逐条」。**刻意不合并成一条端点** —— 单条那条是操作列里的高频
    快捷路径，改它的响应形态会波及既有调用方；批量这条只服务共享库的勾选流程。

    逐条语义（2026-09-27 使用者拍板）：
      · **重名不报错、不跳过** —— 目标分类已有同名 ⇒ 自动生成 `名-2` / `名-3`…（`renamed`）；
      · **停用被拒** —— `is_active=false` 的源模板不复制（`rejected`，理由「模板已停用」）；
      · **不做整体回滚** —— 一条被拒不影响其余条落库。这正是「不跳过、不报错」的含义：
        操作者一次拿回逐条结论，而不是被一条坏数据打断整批。

    ⚠️ 请求级校验（目标分类存在 / 是叶子 / 有目标项目 write）**在循环外一次做掉**并发 4xx；
       条目级问题才走 `rejected`。两者混在一起会把 403 说成「某一条失败」，掩盖权限问题。
    ⚠️ 单次 `commit`（与单条 copy 一致）：只在全部条目判定完后落库一次。
    ⚠️ 路由形状：本路径是**两段字面量**（`templates` + `batch-copy`），与
       `templates/{template_id}/copy`（三段）不冲突 —— 但仍刻意声明在参数化路由之前。
    """
    tgt = await _get_category(db, body.target_category_id)
    await _require_node_write(db, user, tgt.project_id)
    if not await _cat_leaf(db, tgt.id):
        raise HTTPException(400, "只能复制到分类树的叶子分类")

    # 目标分类下已占用的名字 —— 重名判据的唯一来源（本批内新落的名字也会加进来）
    used = set((await db.execute(select(models.CommissioningTemplate.name).where(
        models.CommissioningTemplate.category_id == tgt.id))).scalars().all())
    # 目标项目的阶段 id 集合（循环外算一次 —— 逐条复用，避免 N 次同样的查询）
    tgt_stage_ids = await _project_stage_ids(db, tgt.project_id)

    out_items: List[schemas.TemplateBatchCopyItem] = []
    # 已判定要落库的 (逐条结果, ORM 对象) —— commit 之后用它回填 new_id。
    # ⚠️ 刻意存**对象引用**而不是只存计数/索引：`out_items` 里混着 rejected，
    #    靠下标对齐是隐式约定，日后加一个 continue 分支就会错位。
    staged: List[Tuple[schemas.TemplateBatchCopyItem, models.CommissioningTemplate]] = []
    for tid in dict.fromkeys(body.template_ids):   # 去重 + 保序
        item, new_tpl = await _copy_one_template_for_batch(
            db, tid, tgt.id, tgt_stage_ids, used, user)
        out_items.append(item)
        if new_tpl is not None:
            staged.append((item, new_tpl))
    if staged:
        await db.commit()
        for item, new_tpl in staged:
            await db.refresh(new_tpl)
            item.new_id = new_tpl.id

    return schemas.TemplateBatchCopyResult(
        target_category_id=tgt.id, target_category_name=tgt.name,
        total=len(out_items),
        copied=sum(1 for it in out_items if it.status == TEMPLATE_COPY_COPIED),
        renamed=sum(1 for it in out_items if it.status == TEMPLATE_COPY_RENAMED),
        rejected=sum(1 for it in out_items if it.status == TEMPLATE_COPY_REJECTED),
        items=out_items,
    )


@router.patch("/templates/{template_id}", response_model=schemas.CommissioningTemplateRead)
async def update_template(
    template_id: int, body: schemas.CommissioningTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    tpl = await _get_template(db, template_id)
    if tpl.is_shared:
        # ── 池内模板（v2.6）──
        # ① 写闸用**全局码**（池内模板没有可挂的项目节点，`_get_category(None)` 会直接 404/500）；
        # ② **禁止**用本端点改 category_id —— 池内 ⇄ 项目内的转换走 `POST /templates/{id}/copy`，
        #    语义比"就地换 owner"清楚得多（复制是值拷贝，源模板不受影响）。
        _require_shared_write(user)
        if body.category_id is not None:
            raise HTTPException(400, "共享模板不挂分类；要落到某个项目请用 /templates/{id}/copy")
        if body.name is not None and body.name.strip() != tpl.name:
            tname = body.name.strip()
            dup = await db.scalar(select(models.CommissioningTemplate.id).where(
                models.CommissioningTemplate.is_shared.is_(True),
                models.CommissioningTemplate.name == tname,
                models.CommissioningTemplate.id != tpl.id,
            ))
            if dup is not None:
                raise HTTPException(400, "共享模板库中已存在同名模板")
            tpl.name = tname
        # `stage_ids=None` ⇒ 池内模板的 items 强制清空 stages（无项目上下文）
        _apply_common_template_fields(tpl, body, stage_ids=None)
        await _set_template_materials(db, tpl, body.material_ids)
        await db.commit()
        await db.refresh(tpl)
        d = schemas.CommissioningTemplateRead.model_validate(tpl)
        d.category_name = _SHARED_LIB_LABEL
        d.material_ids = (await _template_material_ids_map(db, [tpl.id])).get(tpl.id, [])
        return d
    # ── 项目内模板（原逻辑，行为不变）──
    cat = await _get_category(db, tpl.category_id)
    await _require_node_write(db, user, cat.project_id)
    # 迁移（category_id 变更）：目标须同项目且为叶子分类
    target_cat = cat
    if body.category_id is not None and body.category_id != tpl.category_id:
        target_cat = await _get_category(db, body.category_id)
        if target_cat.project_id != cat.project_id:
            raise HTTPException(400, "模板只能迁移到同项目的分类")
        if (await db.scalar(select(func.count(models.CommissioningCategory.id))
                            .where(models.CommissioningCategory.parent_id == target_cat.id))) or 0:
            raise HTTPException(400, "模板只能迁移到分类树的叶子分类")
        if (await db.scalar(select(models.CommissioningTemplate.id).where(
                models.CommissioningTemplate.category_id == target_cat.id,
                models.CommissioningTemplate.name == tpl.name,
                models.CommissioningTemplate.id != tpl.id))) is not None:
            raise HTTPException(400, "目标分类下已存在同名模板")
    if body.name is not None and body.name.strip() != tpl.name:
        if (await db.scalar(select(models.CommissioningTemplate.id).where(
                models.CommissioningTemplate.category_id == target_cat.id,
                models.CommissioningTemplate.name == body.name.strip(),
                models.CommissioningTemplate.id != tpl.id))) is not None:
            raise HTTPException(400, "目标分类下已存在同名模板")
        tpl.name = body.name.strip()
    _apply_common_template_fields(tpl, body, stage_ids=await _project_stage_ids(db, cat.project_id))
    # 清单：只有请求里**显式带了** `material_ids` 才替换（`None` = 不动）——
    # 否则改个模板名就会把清单静默清空（§6.1 的 exclude_unset 口径）。
    await _set_template_materials(db, tpl, body.material_ids)
    if body.category_id is not None and body.category_id != tpl.category_id:
        tpl.category_id = target_cat.id
    await db.commit()
    await db.refresh(tpl)
    d = schemas.CommissioningTemplateRead.model_validate(tpl)
    d.category_name = target_cat.name
    d.material_ids = (await _template_material_ids_map(db, [tpl.id])).get(tpl.id, [])
    return d


@router.delete("/templates/{template_id}")
async def delete_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """删除模板（v2.1.2：不再受「已生成设备」阻断——设备持有生成时 items 快照，
    删模板仅把 devices.template_id 置 NULL（FK ON DELETE SET NULL），设备照常调试）。"""
    tpl = await _get_template(db, template_id)
    if tpl.is_shared:
        # 池内模板：不属任何项目 ⇒ 全局码写闸（理由同 PATCH，见 `_require_shared_write`）。
        # ⚠️ 别走 `_get_category(tpl.category_id)` —— 池内模板的 category_id 是 NULL。
        _require_shared_write(user)
    else:
        cat = await _get_category(db, tpl.category_id)
        await _require_node_write(db, user, cat.project_id)
    await db.delete(tpl)
    await db.commit()
    return {"ok": True}


@router.post("/templates/{template_id}/copy", response_model=schemas.CommissioningTemplateRead)
async def copy_template(
    template_id: int, body: schemas.TemplateCopyIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """把模板（**池内或项目内**）复制到目标项目分类叶子 —— 共享模板库的**唯一使用路径**。

    权限口径（两段**都不可省**，这是「共享」不会变成越权写入的保证）：
      · **读源**：池内模板对所有登录用户可见（免项目读权限）；项目内模板须**可见**
        （按 `_visible_node_ids` 判 —— 不允许借共享动作绕过别人项目的可见性）；
      · **写目标**：**必须**有目标项目的 write（`_require_node_write`）—— 共享**不豁免**目标侧 ACL；
      · **源可用**：源模板须为启用态（`is_active`）—— 停用 = 冻结一切「新用途」，R-0158 见下。

    落库：`items` / `preconditions` **深拷贝**（`copy.deepcopy` —— 浅拷会让两条模板共享同一批
    dict，改一条会污染另一条）；`created_by` = 操作人；`category_id` = 目标分类；`is_shared=False`
    （复制出来的是**项目内**模板）。

    ⚠️ 复制之后与源模板**再无关系**（值拷贝，符合本板块既有的「生成即快照」心智）——
       源模板后续改动**不会**同步过来。若日后要「跟上游」，那是另一条需求。
    """
    src = await _get_template(db, template_id)
    if not src.is_shared:
        src_cat = await _get_category(db, src.category_id)
        vis = await _visible_node_ids(db, user)
        if vis is not None and src_cat.project_id not in vis:
            raise HTTPException(403, "无权读取源模板（所属项目对当前账号不可见）")
    # ── R-0158：**停用 = 冻结「新用途」**（2026-09-27 使用者拍板）──
    # 「停用」在删除确认框里对使用者的承诺是「只是暂时不想让人用，建议改用停用」
    # ⇒ 若复制这一路放行，停用就等于没停（各项目照旧能把它复制走再正常用）。
    # 故与「生成设备」「放入共享模板库」一起拦，三处口径统一。
    if not src.is_active:
        raise HTTPException(400, "源模板已停用，不能复制（请在模板管理里先启用它）")
    tgt = await _get_category(db, body.target_category_id)
    await _require_node_write(db, user, tgt.project_id)
    if not await _cat_leaf(db, tgt.id):
        raise HTTPException(400, "只能复制到分类树的叶子分类")
    name = (body.name or src.name).strip()
    dup = await db.scalar(select(models.CommissioningTemplate.id).where(
        models.CommissioningTemplate.category_id == tgt.id,
        models.CommissioningTemplate.name == name,
    ))
    if dup is not None:
        raise HTTPException(400, "目标分类下已存在同名模板")
    items = copy.deepcopy(list(src.items or []))
    pres = copy.deepcopy(list(src.preconditions or []))
    _validate_template_items(items)
    # ⚠️ 源可能是**别的项目**的模板（或池内模板，stages 恒空）⇒ 其 stage_id 在目标项目里
    #    无效。这里**剔除**而非 422（见 `_strip_foreign_stages` 的理由），
    #    被剔的行 = 不属于任何阶段，使用者到项目内模板里补勾即可。
    items = await _strip_foreign_stages(items, await _project_stage_ids(db, tgt.project_id))
    _validate_template_preconditions(pres)
    tpl = models.CommissioningTemplate(
        category_id=tgt.id, is_shared=False, name=name,
        description=src.description,         items=items, preconditions=pres, remark=src.remark, created_by=user.id,
    )
    db.add(tpl)
    await db.flush()
    await _copy_template_materials(db, src.id, tpl)
    await db.commit()
    await db.refresh(tpl)
    d = schemas.CommissioningTemplateRead.model_validate(tpl)
    d.category_name = tgt.name
    d.material_ids = (await _template_material_ids_map(db, [tpl.id])).get(tpl.id, [])
    return d


@router.post("/templates/{template_id}/share", response_model=schemas.CommissioningTemplateRead)
async def share_template_to_library(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """把**项目内**模板**复制一份**进共享模板库（原模板原地不动）。

    ⚠️ 语义是**复制**而不是「移动 / 就地打标记」，这个选择是刻意的（副作用最小、可逆）：
       · 复制：原项目内模板照旧可用（既有设备的 `template_name` 解析不受影响），池里多一份副本；
       · 移动则会把它从项目内列表里**摘掉**，该项目想继续用还得再复制回来。

    ⚠️ 这是一次**可见性范围变更**：放进池后该模板对**所有登录用户可见**（含无本项目权限者）。
       它**只暴露模板自身**（名称 + items + preconditions），**不暴露项目名 / 分类名**
       （池内列表的 `category_name` 固定为「共享模板库」）。⚠️ UI 必须把这点提示给操作者。

    权限**两道都要**：源侧项目 write（不能把别人项目的模板推广出去）+ 池侧全局写
    （`_require_shared_write`）—— 少任一道，「项目 write」就等于「可向全公司发布模板」。
    """
    tpl = await _get_template(db, template_id)
    if tpl.is_shared:
        raise HTTPException(400, "该模板已在共享模板库中")
    # ── R-0158：停用的模板不得被**推广**到共享库（与 copy / devices-batch 同一口径）──
    # 理由不只是「一致性」：放进池后它对**所有登录用户**可见，是一个可见性范围变更；
    # 把一个已下架的模板推成全公司可见，与「下架」的意图直接相悖。
    if not tpl.is_active:
        raise HTTPException(400, "该模板已停用，不能放入共享模板库")
    cat = await _get_category(db, tpl.category_id)
    await _require_node_write(db, user, cat.project_id)
    _require_shared_write(user)
    dup = await db.scalar(select(models.CommissioningTemplate.id).where(
        models.CommissioningTemplate.is_shared.is_(True),
        models.CommissioningTemplate.name == tpl.name,
    ))
    if dup is not None:
        raise HTTPException(400, "共享模板库中已存在同名模板")
    # B5-18：池内模板无项目上下文 ⇒ items[].stages 必须清空（与 create_shared_template 同款）
    shared_items = copy.deepcopy(list(tpl.items or []))
    for _it in shared_items:
        if isinstance(_it, dict):
            _it["stages"] = []
    shared = models.CommissioningTemplate(
        category_id=None, is_shared=True, name=tpl.name,
        description=tpl.description,         items=shared_items,
        preconditions=copy.deepcopy(list(tpl.preconditions or [])),
        remark=tpl.remark, created_by=user.id,
    )
    db.add(shared)
    await db.flush()
    await _copy_template_materials(db, tpl.id, shared)
    await db.commit()
    await db.refresh(shared)
    d = schemas.CommissioningTemplateRead.model_validate(shared)
    d.category_name = _SHARED_LIB_LABEL
    d.material_ids = (await _template_material_ids_map(db, [shared.id])).get(shared.id, [])
    return d


