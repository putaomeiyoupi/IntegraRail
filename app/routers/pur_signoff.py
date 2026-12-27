"""采购 · 采购签收（R-0336 4B：从 purchase.py 按域拆出）。"""
"""采购合同管理：合同/明细 CRUD、下单、到货跟踪、支付管理、数量调整、计价管理。"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Response, Query
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas
from ..contract_acl import make_contract_dep
from ..helpers import fill_creator, fill_warehouse_names, paginate, require_warehouse
from ..number_checks import purchase_signoff_guard
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。


router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])


@router.post("/{cid}/signoffs", response_model=schemas.PurchaseSignoffRead, summary="采购签收")
async def create_signoff(
    cid: int,
    payload: schemas.PurchaseSignoffCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 行锁：锁定本合同下目标到货单行（FOR UPDATE），使同一到货单的并发签收串行化。
    # 签收是「先读 SUM(purchase_signoffs) 校验剩余可签收量 → 再落库」，不加锁时两个
    # 并发签收会读到同一份累计量，双双通过 purchase_signoff_guard，最终签收量超过到货量。
    arr = (await db.execute(
        select(models.PurchaseArrival).where(
            models.PurchaseArrival.id == payload.arrival_id,
            models.PurchaseArrival.contract_id == cid,
        ).with_for_update()
    )).scalar_one_or_none()
    if not arr:
        raise HTTPException(status_code=400, detail="关联到的采购到货单不存在或不属于本合同")
    if arr.voided_at is not None:  # B4-06：作废到货单不可再签收
        raise HTTPException(status_code=400, detail="该到货单已作废，不可签收")
    # ⚠️ 数量必须大于 0：schema 仅 ge=0，qty=0 可穿透 guard（0 > 剩余可签收量 恒假 → 放行）落库，
    #    污染列表与打印。与 create_arrival 同口径前置拦截。
    if float(payload.qty) <= 1e-9:
        raise HTTPException(status_code=400, detail="签收数量必须大于 0")
    # 签收数量不得超过该到货单的剩余可签收量
    await purchase_signoff_guard(db, payload.arrival_id, payload.qty)
    # 签收单号：系统按序号表顺序自动分配（PS- 前缀），保证并发下不重复（镜像 TR）
    # v4 §3.5：签收不选仓、不动库存；仓继承到货目的仓（客户端传值一律忽略）
    await require_warehouse(db, arr.warehouse_id, field="到货目的仓")
    signoff_no = await allocate_no(db, "PS", contract_no=contract.contract_no)
    data = payload.model_dump()
    data["warehouse_id"] = arr.warehouse_id
    data["contract_id"] = cid
    data["signoff_no"] = signoff_no
    data["created_by"] = current_user.id
    # 唯一性兜底（极端并发下）
    if await db.scalar(select(models.PurchaseSignoff).where(models.PurchaseSignoff.signoff_no == signoff_no)):
        raise HTTPException(status_code=400, detail="签收单号已存在，请重试")
    sg = models.PurchaseSignoff(**data)
    db.add(sg)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if sqlstate == "23505":
            raise HTTPException(status_code=400, detail="签收单号冲突，请重试")
        raise HTTPException(status_code=400, detail="数据不满足数据库约束，写入被拒绝，请检查填写内容后重试")
    await db.refresh(sg)
    return schemas.PurchaseSignoffRead.model_validate(sg)


@router.get("/{cid}/signoffs", response_model=List[schemas.PurchaseSignoffRead],
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def list_signoffs(cid: int,
                        response: Response,
                        limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                        offset: int = Query(0, ge=0, description="偏移量"),
                        db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数；切片在富化前完成。"""
    signoffs = await paginate(
        db,
        select(models.PurchaseSignoff).where(models.PurchaseSignoff.contract_id == cid)
        .order_by(models.PurchaseSignoff.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    # 关联到货单 → 取 item_id
    arr_ids = [s.arrival_id for s in signoffs if s.arrival_id]
    arrs = (
        {a.id: a for a in (await db.execute(
            select(models.PurchaseArrival).where(models.PurchaseArrival.id.in_(arr_ids))
        )).scalars().all()}
        if arr_ids else {}
    )
    # 关联到货单所属物资 → 物资编码（material_code 由 Material.code 派生，ORM 无此列）
    item_ids = {a.item_id for a in arrs.values() if a.item_id}
    items = (
        {i.id: i for i in (await db.execute(
            select(models.PurchaseItem).where(models.PurchaseItem.id.in_(item_ids))
        )).scalars().all()}
        if item_ids else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    # 富化在 schema 对象上进行（与 list_arrivals 同款）：fill_creator 按对象属性取
    # created_by ⇒ 必须传对象列表，传 model_dump() 后的 dict 会静默不填（实测 creator 恒空）。
    out = []
    for s in signoffs:
        read = schemas.PurchaseSignoffRead.model_validate(s)
        a = arrs.get(s.arrival_id)
        read.item_id = a.item_id if a else None
        if a:
            it = items.get(a.item_id)
            read.material_code = mats[it.material_id].code if it and it.material_id in mats else None
        else:
            read.material_code = None
        out.append(read)
    await fill_creator(db, out)  # 批量回填操作账号（username）
    await fill_warehouse_names(db, out)  # 0108：回填签收仓名
    return out

@router.get("/{cid}/arrivals-for-signoff", response_model=List[schemas.ArrivalForSignoff],
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def list_arrivals_for_signoff(cid: int,
                                    response: Response,
                                    limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                                    offset: int = Query(0, ge=0, description="偏移量"),
                                    db: AsyncSession = Depends(get_db)):
    """可供新建签收记录选择的到货单：返回每个到货单的到货数量、已签收数量与剩余可签收量。
    前端据此仅展示「剩余可签收 > 0」（即已签收数量 < 到货数量）的到货单。

    S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数（切片在已签收聚合前完成）。
    """
    arrs = await paginate(
        db,
        select(models.PurchaseArrival).where(
            models.PurchaseArrival.contract_id == cid,
            models.PurchaseArrival.voided_at.is_(None),  # B4-07：作废到货不进候选
        ),
        response=response, limit=limit, offset=offset,
    )
    if not arrs:
        return []
    # 关联该合同的签收记录，按到货单聚合已签收数量
    rows = (
        await db.execute(
            text(
                "SELECT arrival_id, COALESCE(SUM(qty),0) FROM purchase_signoffs "
                "WHERE contract_id = :cid GROUP BY arrival_id"
            ),
            {"cid": cid},
        )
    ).all()
    sums = {r[0]: float(r[1]) for r in rows}
    item_ids = {a.item_id for a in arrs}
    items = (
        {i.id: i for i in (await db.execute(
            select(models.PurchaseItem).where(models.PurchaseItem.id.in_(item_ids))
        )).scalars().all()}
        if arrs else {}
    )
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_({i.material_id for i in items.values()}))
        )).scalars().all()}
        if items else {}
    )
    wh_names = {
        int(w.id): w.name
        for w in (await db.execute(
            select(models.Warehouse).where(
                models.Warehouse.id.in_({int(a.warehouse_id) for a in arrs})
            )
        )).scalars().all()
    }
    out = []
    for a in arrs:
        signed = sums.get(a.id, 0.0)
        remaining = round(float(a.qty) - signed, 4)
        it = items.get(a.item_id)
        code = mats[it.material_id].code if it and it.material_id in mats else None
        out.append(schemas.ArrivalForSignoff(
            id=a.id, arrival_no=a.arrival_no, qty=float(a.qty),
            signed_qty=signed, remaining=remaining, material_code=code,
            serial_numbers=a.serial_numbers,
            warehouse_id=a.warehouse_id,
            warehouse_name=wh_names.get(int(a.warehouse_id)),
        ))
    return out


# ------------------------- 支付管理 -------------------------
