"""编号/编码模板配置 API（2026-09-02 批 1，仅管理员 user:manage）。

- GET /numbering-templates         模板列表（13 行，按注册顺序 id 升序）
- PUT /numbering-templates/{key}   编辑某类格式（单行更新：只改 format）

设计要点（详见 deliverables/numbering_decisions_2026-09-02.md）：
- prefix/label/template_key 为系统内置键位，**不可编辑**——改 prefix 会让存量号与
  新号前缀断裂，且 {PREFIX} 槽与扫描前缀需保持一致；
- 保存校验 = 单行结构校验（numbering.validate_format）+ SO/SA 跨行可区分校验
  （两者共享 supply_shipments.shipment_no 唯一列，静态段相同会撞唯一约束，A4）；
- 每次修改写 numbering_template_audit（append-only），并置 is_default=false
  （首登横幅「仍为默认」判定依据；改回出厂文本也不恢复，横幅只在从未自定义时出现）；
- 修改**即刻生效**于后续所有取号路径（allocate_no 每次实时读模板行，无缓存）。
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, numbering, schemas
from ..database import get_db
from ..helpers import paginate, like_contains
from ..permissions import require_permission, ADMIN_CODE

router = APIRouter(
    prefix="/numbering-templates",
    tags=["编号规则"],
)


# ------------------------- 作废簿「谁 / 原因」（0104 / R-0247） -------------------------
# 作废原因的**业务真源是单据表**（0104 新加的两列），不是 `number_allocations` ——
# 后者是「号」的占用真源，且被审计排除（自身即真源）⇒ 记不下「为什么」。
# 这里按 `template_key` 反查对应单据表；前缀与 `allocate_no` 的 prefix 逐字一致。
# ⚠️ 计价申请（pricing_applies / purchase_pricing_applies）**不在表内**：它们没有单号列、
#    不参与编号分配，因此本来就不会出现在作废簿里（原因见单据自身的列表接口）。
VOID_DOC_LOOKUP: dict[str, tuple] = {
    "AR": (models.PurchaseArrival, "arrival_no"),
    "PO": (models.PurchaseOrder, "order_no"),
    "SO": (models.SupplyShipment, "shipment_no"),
    "SA": (models.SupplyShipment, "shipment_no"),
    "TR": (models.TransferRecord, "transfer_no"),
    "RC": (models.SupplyCollection, "collection_no"),
    "PY": (models.PurchasePayment, "payment_no"),
}


async def void_doc_meta(db: AsyncSession, rows) -> dict[str, dict]:
    """按 `template_key + rendered_no` 反查单据的 **id / 作废原因 / 操作人**。

    返回 `{rendered_no: {"doc_id", "void_reason", "voided_by", "voided_by_name"}}`；
    查不到时返回空 dict，调用方按 None 展示 —— **不编造**（套打批次号 `PB-` 本来就没有业务行；
    0104 之前的存量作废行 `void_reason` 恒为 NULL，历史不可追溯）。

    ⚠️ `doc_id` **必须走这里反查**，不能直接用 `number_allocations.doc_id`：那一列从来没被
       写入过（`allocate_no`/`void_no` 都不写它），恒为 NULL —— 拿它当"单据 id"是假字段。
       反查的代价是每个前缀一次 `IN` 查询（作废簿一页 ≤200 行，最多 7 次），可以接受。
    """
    by_key: dict[str, list[str]] = {}
    for r in rows:
        key = r.template_key or ""
        if key in VOID_DOC_LOOKUP:
            by_key.setdefault(key, []).append(r.rendered_no)
    meta: dict[str, dict] = {}
    user_ids: set[int] = set()
    for key, nos in by_key.items():
        model, colname = VOID_DOC_LOOKUP[key]
        col = getattr(model, colname)
        recs = (
            await db.execute(
                select(model.id, col, model.void_reason, model.voided_by).where(col.in_(nos))
            )
        ).all()
        for row_id, no, reason, uid in recs:
            meta[no] = {"doc_id": row_id, "void_reason": reason, "voided_by": uid}
            if uid:
                user_ids.add(uid)
    if user_ids:
        names: dict[int, str] = dict(
            (
                await db.execute(
                    select(models.User.id, models.User.username).where(
                        models.User.id.in_(user_ids)
                    )
                )
            ).all()
        )
        for v in meta.values():
            v["voided_by_name"] = names.get(v["voided_by"])
    return meta


def _serialize(tpl: models.NumberingTemplate) -> schemas.NumberingTemplateRead:
    """模板行 → 读模型，并回填「当前格式的展示样例」（引擎按今天渲染）。

    示例必须由后端 numbering.sample_of 生成（与校验/取号共用同一渲染引擎），
    前端不得自行拼样例——曾硬编码 C-202609-0001 与默认格式 {PREFIX}{SEQ:3}
    不一致（2026-09-03 修复，示例改为随当前格式实时渲染）。
    """
    read = schemas.NumberingTemplateRead.model_validate(tpl)
    # 🔴 key 一并传入：CR 的 {CONTRACT} 样例按**设备编号**渲染（R-0209），
    #    不传会退化成合同号样例「CR-SC-000001-001」，在编号规则页误导。
    return read.model_copy(update={"sample": numbering.sample_of(
        read.format, prefix=read.prefix, key=read.template_key)})


@router.get(
    "/voided",
    summary="作废簿：编号 voided 记录（仅管理员）",
    dependencies=[Depends(require_permission(ADMIN_CODE))],
)
async def list_voided_numbers(response: Response,
                              q: str | None = Query(default=None, description="按单号模糊过滤"),
                              limit: int = Query(default=100, ge=1, le=500),
                              offset: int = Query(default=0, ge=0),
                              db: AsyncSession = Depends(get_db)):
    """列出 `number_allocations.state = 'voided'` 的号 —— 即 R-0239 的「作废簿」。

    与「删除回收」的区别（B3）：`recycled` 的号**还能再发出去**，`voided` 的号**永久占位**，
    所以这张表回答的是「哪些号已经作废、什么时候作废的、对应哪条单据」。

    返回裸 dict 而非 schema：这是纯只读投影（无写入、无复用、字段随登记表演进），
    建 Pydantic 模型只会多一处要同步的定义。

    ⚠️ `voided_at` 依赖迁移 0103：0103 之前作废的号该列为 NULL（历史上也没有别的记录可反查 ——
    本表在 `audit.EXCLUDED_TABLES` 里，没有 change_log 兜底）。
    """
    stmt = select(models.NumberAllocation).where(models.NumberAllocation.state == "voided")
    if q:
        stmt = stmt.where(models.NumberAllocation.rendered_no.ilike(
            like_contains(q.strip()), escape="\\"
        ))
    rows = await paginate(
        db,
        stmt.order_by(
            models.NumberAllocation.voided_at.desc().nullslast(),
            models.NumberAllocation.id.desc(),
        ),
        response=response, limit=limit, offset=offset,
    )
    meta = await void_doc_meta(db, rows)
    return [{
        "rendered_no": r.rendered_no,
        "template_key": r.template_key,
        "static_prefix": r.static_prefix,
        "seq": r.seq,
        "doc_type": r.doc_type,
        # doc_id 走反查：number_allocations.doc_id 从未被写入（恒 NULL），不能当真值用
        "doc_id": (meta.get(r.rendered_no) or {}).get("doc_id"),
        "voided_at": r.voided_at,
        "printed_at": r.printed_at,
        # 0104 / R-0247：谁、为什么。查不到即缺失（套打批次号无业务行；0104 前的存量作废行）
        "void_reason": (meta.get(r.rendered_no) or {}).get("void_reason"),
        "voided_by": (meta.get(r.rendered_no) or {}).get("voided_by"),
        "voided_by_name": (meta.get(r.rendered_no) or {}).get("voided_by_name"),
    } for r in rows]


@router.get(
    "",
    response_model=list[schemas.NumberingTemplateRead],
    summary="编号/编码模板列表（仅管理员）",
    dependencies=[Depends(require_permission(ADMIN_CODE))],
)
async def list_numbering_templates(response: Response,
                                   limit: int = Query(default=100, ge=1, le=100),
                                   offset: int = Query(default=0, ge=0),
                                   db: AsyncSession = Depends(get_db)):
    """按注册顺序（= TEMPLATE_DEFS 顺序，id 升序）返回模板行。

    S9 分页：模板行固定 13 条（主数据），默认 100 条、上限 100 兜底；
    X-Total-Count 回传全量数。
    """
    rows = await paginate(db, select(models.NumberingTemplate).order_by(models.NumberingTemplate.id),
                          response=response, limit=limit, offset=offset)
    return [_serialize(t) for t in rows]


@router.put(
    "/{key}",
    response_model=schemas.NumberingTemplateRead,
    summary="编辑编号格式（仅管理员）",
)
async def update_numbering_template(
    key: str,
    payload: schemas.NumberingTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """更新某类编号格式。校验失败 / SO-SA 无法区分时回 400 中文原因。"""
    tpl = await db.scalar(
        select(models.NumberingTemplate).where(models.NumberingTemplate.template_key == key)
    )
    if tpl is None:
        raise HTTPException(status_code=404, detail=f"未知的编号类型：{key}")

    new_format = payload.format.strip()
    # 1) 单行结构校验（语法/槽位/{CONTRACT} 合法性/字面大小写/渲染长度上限）
    try:
        norm = numbering.validate_format(new_format, key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 2) A4：SO/SA 共享 shipment_no 列，格式必须可区分（静态段不得相同）
    if norm != tpl.format:
        other_key = "SA" if key == "SO" else ("SO" if key == "SA" else None)
        if other_key:
            other = await db.scalar(
                select(models.NumberingTemplate).where(
                    models.NumberingTemplate.template_key == other_key
                )
            )
            other_fmt = other.format if other else numbering.DEFAULT_FORMATS[other_key]
            if numbering.column_share_conflict(norm, key, other_fmt, other_key):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"「{tpl.label}」与「{numbering.DEF_BY_KEY[other_key].label}」共用同一个"
                        "单号列，当前两格式会渲染出完全相同的前缀、单号必然冲突。"
                        "格式必须能区分彼此：请保留 {PREFIX} 槽（前缀"
                        f" {numbering.DEF_BY_KEY[key].prefix} 与 {numbering.DEF_BY_KEY[other_key].prefix}"
                        " 天然不同），或改用彼此不同的字面/日期/合同前缀"
                    ),
                )

    old_format = tpl.format
    if norm == old_format:
        # 内容无变化：不写审计、不置脏（仍是幂等保存）
        return _serialize(tpl)

    # 3) 落库 + 审计（同一事务；更新后 allocate_no 实时读到新格式）
    tpl.format = norm
    tpl.is_default = False  # 一经自定义即不再「全默认」（首登横幅据此隐藏）
    tpl.updated_by = operator.id
    db.add(models.NumberingTemplateAudit(
        template_key=key,
        old_format=old_format,
        new_format=norm,
        actor_id=operator.id,
    ))
    await db.commit()
    await db.refresh(tpl)
    return _serialize(tpl)


# ------------------------- 作废簿（0097 / R-0232 P2-6） -------------------------
@router.get(
    "/voided-ledger",
    summary="作废簿：被作废/回收的编号台账（解释跳号）",
    dependencies=[Depends(require_permission("dashboard:view"))],
)
async def voided_ledger(
    response: Response,
    state: str = Query(default="all", pattern="^(all|voided|recycled)$"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """列出 `number_allocations` 中 state ∈ {voided, recycled} 的登记行。

    数据源（P2-6 最小闭环）：P1 的编号占用登记表 —— 作废/回收是**显式状态转移**
    （`allocate_no` 回收 / `release_no`），本端点把「哪些号被作废、谁、何时」可查化：
    - `voided`：作废（仍占号，不可再分配）；
    - `recycled`：显式回收（未打印才会回收，B1 打印即外发 ⇒ `printed_at` 有值的号
      永远停在 live/voided，不会出现 recycled）。
    单据级作废（voided_at）挂 R-0239（与对账口径联动），本端点暂不含单据行。
    """
    stmt = select(models.NumberAllocation).where(
        models.NumberAllocation.state.in_(["voided", "recycled"])
    )
    if state != "all":
        stmt = stmt.where(models.NumberAllocation.state == state)
    stmt = stmt.order_by(models.NumberAllocation.id.desc())
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset,
                          capacity_name="voided_ledger")
    meta = await void_doc_meta(db, rows)
    return [{
        "id": r.id,
        "rendered_no": r.rendered_no,
        "template_key": r.template_key,
        "state": r.state,
        # doc_id 走反查（同上：登记表那一列从未写入过）
        "doc_id": (meta.get(r.rendered_no) or {}).get("doc_id"),
        "doc_type": r.doc_type,
        "printed_at": r.printed_at.isoformat() if r.printed_at else None,
        "recycled_at": r.recycled_at.isoformat() if r.recycled_at else None,
        # 作废时间此前只给了 recycled_at（回收），作废行的时间点看不到 —— 0104 一并补上
        "voided_at": r.voided_at.isoformat() if r.voided_at else None,
        # 0104 / R-0247：谁、为什么（P2-6 四项里 R-0243 未落的两项）
        "void_reason": (meta.get(r.rendered_no) or {}).get("void_reason"),
        "voided_by": (meta.get(r.rendered_no) or {}).get("voided_by"),
        "voided_by_name": (meta.get(r.rendered_no) or {}).get("voided_by_name"),
        "created_at": r.created_at.isoformat() if r.created_at else None,
    } for r in rows]
