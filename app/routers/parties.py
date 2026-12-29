"""客户、供应商、物资目录管理接口。"""
import os
from datetime import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..helpers import paginate, code_natural_order as _code_natural_order
from .. import models, schemas
from ..permissions import require_permission
# 合同级 ACL（P1-4）：`material_history` 需按 ContractType 逐行过滤，判据与
# `categories.py::_ensure_contract_scope` 同源（`effective_contract_codes` + super-admin 直通）。
from ..contract_acl import ContractType, effective_contract_codes
from ..numbering_alloc import allocate_no  # 批 2：客户/供应商/物资编码统一走编号分配引擎（锁内最小未用号）
from .. import warehouse_service as wh_service  # 往来单位虚拟仓自愈（唯一实现，2026-11-28 收口）

router = APIRouter(tags=["往来单位与物资"])

# 存储（P2-9）：本模块不直接拼物理路径 —— 物资附件/导入结果一律经 app.storage 抽象读写，
# 切换对象存储（STORAGE_BACKEND=s3）后无需改动本文件。导入结果文件的逻辑键前缀：
_IMPORT_RESULT_PREFIX = "material_import_results"

ALLOWED_PHOTO_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
ALLOWED_DOC_EXT = {".pdf"}


def _ext_of(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower()


# ------------------------- 客户（甲方） -------------------------
@router.get("/customers", response_model=List[schemas.CustomerRead], dependencies=[Depends(require_permission("party:read"))])
async def list_customers(
    response: Response,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    active: Optional[bool] = Query(None, description="None=全部（列表页）；true=仅在用（下拉候选）"),
    db: AsyncSession = Depends(get_db),
):
    """S9 分页：默认 200 条/页，X-Total-Count 回传全量数（前端 infinite scroll 用）。"""
    # 按编码「自然序（数值序）」返回：编码 <字母前缀><数字段>，字典序会把 C1000 排到 C999 前，
    # 故用 _code_natural_order 提取数字段转整数排序（覆盖列表页 + 合同表单下拉框）。
    # 此前未声明 ORDER BY ⇒ 顺序取决于物理行位置、编辑过的记录会飘到末尾（tests/README.md 已记此坑）。
    # 前端 parties.js 的 partyCodeCmp 渲染层排序保留作即时生效兜底。
    stmt = select(models.Customer).order_by(*_code_natural_order(models.Customer.code))
    if active is not None:  # 0097：停用（is_active=false）过滤；列表页不传=含停用行
        stmt = stmt.where(models.Customer.is_active == active)
    rows = await paginate(db, stmt, response=response, limit=limit,
                          offset=offset, capacity_name="customers")
    return [schemas.CustomerRead.model_validate(c) for c in rows]


async def _ensure_virtual_warehouse(
    db: AsyncSession, *, owner_type: str, owner_id: int, party_name: str
) -> None:
    """v4 §1.1：客户/供应商没有仓时自动建一个**虚拟仓**（统计用，同样是仓）。

    2026-11-28 起实现收口到 `warehouse_service.ensure_party_warehouse` ——
    建档、采购到货、供货下单/移交三处必须同口径（查仓含停用、同码不重建）。
    本函数保留为"建档时确保有仓"的语义入口，不返回值、不报"已停用"
    （建档/启用档案时不该因为历史仓停用而失败）。
    """
    await wh_service.ensure_party_warehouse(
        db, owner_type=owner_type, owner_id=owner_id,
        create_if_missing=True, require_active=False,
    )


@router.post("/customers", response_model=schemas.CustomerRead, dependencies=[Depends(require_permission("party:write"))])
async def create_customer(payload: schemas.CustomerCreate, db: AsyncSession = Depends(get_db)):
    # 批 2-A：编码收归后端——按「客户编码」模板（默认 C{SEQ:3}）在行锁内分配最小未用号；
    # 客户端传 code 已被 Pydantic 静默忽略（extra='ignore' 双保险）。
    c = models.Customer(code=await allocate_no(db, "CUSTOMER"), **payload.model_dump())
    db.add(c)
    await db.flush()
    await _ensure_virtual_warehouse(
        db, owner_type="customer", owner_id=int(c.id), party_name=c.name
    )
    await db.commit()
    await db.refresh(c)
    return schemas.CustomerRead.model_validate(c)


@router.get("/customers/{cid}", response_model=schemas.CustomerRead, dependencies=[Depends(require_permission("party:read"))])
async def get_customer(cid: int, db: AsyncSession = Depends(get_db)):
    c = await db.get(models.Customer, cid)
    if not c:
        raise HTTPException(status_code=404, detail="客户不存在")
    return schemas.CustomerRead.model_validate(c)


@router.patch("/customers/{cid}", response_model=schemas.CustomerRead, dependencies=[Depends(require_permission("party:write"))])
async def update_customer(cid: int, payload: schemas.CustomerUpdate, db: AsyncSession = Depends(get_db)):
    c = await db.get(models.Customer, cid)
    if not c:
        raise HTTPException(status_code=404, detail="客户不存在")
    data = payload.model_dump(exclude_unset=True)
    # 2026-12-28（走查 L-01）：编码由后端自动分配、界面只读展示 ⇒ PATCH 不得改编码
    # （此前允许改码，属界面与接口能力不一致的隐性后门）。
    new_code = data.pop("code", None)
    if new_code is not None and new_code != c.code:
        raise HTTPException(status_code=400, detail="客户编码由系统自动分配，不可修改")
    for k, v in data.items():
        setattr(c, k, v)
    await db.commit()
    await db.refresh(c)
    return schemas.CustomerRead.model_validate(c)


@router.delete("/customers/{cid}", dependencies=[Depends(require_permission("party:write"))])
async def delete_customer(cid: int, db: AsyncSession = Depends(get_db)):
    """停用客户（0097 / R-0232 P2 / DEC-3：主数据一律停用、不物理删、编码永不回收）。

    行为变更：原「未被引用才可物理删」改为「一律停用」——被合同引用的历史行
    仍指向本行（引用合法性不受影响），停用后仅从下拉候选消失（active=1 过滤）。
    """
    c = await db.get(models.Customer, cid)
    if not c:
        raise HTTPException(status_code=404, detail="客户不存在")
    if not c.is_active:
        raise HTTPException(status_code=400, detail="该客户已停用")
    c.is_active = False
    await db.commit()
    return {"ok": True, "deactivated": cid, "is_active": False}


@router.post("/customers/{cid}/activate", response_model=schemas.CustomerRead,
             dependencies=[Depends(require_permission("party:write"))])
async def activate_customer(cid: int, db: AsyncSession = Depends(get_db)):
    """重新启用已停用的客户（与停用对称；编码不回收所以可安全复启）。"""
    c = await db.get(models.Customer, cid)
    if not c:
        raise HTTPException(status_code=404, detail="客户不存在")
    c.is_active = True
    await db.commit()
    await db.refresh(c)
    return schemas.CustomerRead.model_validate(c)


# ------------------------- 供应商 -------------------------
@router.get("/suppliers", response_model=List[schemas.SupplierRead], dependencies=[Depends(require_permission("party:read"))])
async def list_suppliers(
    response: Response,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    active: Optional[bool] = Query(None, description="None=全部（列表页）；true=仅在用（下拉候选）"),
    db: AsyncSession = Depends(get_db),
):
    """S9 分页：默认 200 条/页，X-Total-Count 回传全量数。"""
    # 与 list_customers 同口径：按编码「自然序（数值序）」返回（S{SEQ:3}；用 _code_natural_order
    # 提取数字段转整数排序，越过 999 的 C1000 不再错排到 C999 前；前端 partyCodeCmp 作即时生效兜底）。
    stmt = select(models.Supplier).order_by(*_code_natural_order(models.Supplier.code))
    if active is not None:  # 0097：停用过滤
        stmt = stmt.where(models.Supplier.is_active == active)
    rows = await paginate(db, stmt, response=response, limit=limit,
                          offset=offset, capacity_name="suppliers")
    return [schemas.SupplierRead.model_validate(s) for s in rows]


@router.post("/suppliers", response_model=schemas.SupplierRead, dependencies=[Depends(require_permission("party:write"))])
async def create_supplier(payload: schemas.SupplierCreate, db: AsyncSession = Depends(get_db)):
    # 批 2-A：与 create_customer 同口径——编码由后端按「供应商编码」模板自动分配
    s = models.Supplier(code=await allocate_no(db, "SUPPLIER"), **payload.model_dump())
    db.add(s)
    await db.flush()
    await _ensure_virtual_warehouse(
        db, owner_type="supplier", owner_id=int(s.id), party_name=s.name
    )
    await db.commit()
    await db.refresh(s)
    return schemas.SupplierRead.model_validate(s)


@router.get("/suppliers/{sid}", response_model=schemas.SupplierRead, dependencies=[Depends(require_permission("party:read"))])
async def get_supplier(sid: int, db: AsyncSession = Depends(get_db)):
    s = await db.get(models.Supplier, sid)
    if not s:
        raise HTTPException(status_code=404, detail="供应商不存在")
    return schemas.SupplierRead.model_validate(s)


@router.patch("/suppliers/{sid}", response_model=schemas.SupplierRead, dependencies=[Depends(require_permission("party:write"))])
async def update_supplier(sid: int, payload: schemas.SupplierUpdate, db: AsyncSession = Depends(get_db)):
    s = await db.get(models.Supplier, sid)
    if not s:
        raise HTTPException(status_code=404, detail="供应商不存在")
    data = payload.model_dump(exclude_unset=True)
    # 2026-12-28（走查 L-01）：与客户侧同口径 —— 编码自动分配，PATCH 不可改码。
    new_code = data.pop("code", None)
    if new_code is not None and new_code != s.code:
        raise HTTPException(status_code=400, detail="供应商编码由系统自动分配，不可修改")
    for k, v in data.items():
        setattr(s, k, v)
    await db.commit()
    await db.refresh(s)
    return schemas.SupplierRead.model_validate(s)


@router.delete("/suppliers/{sid}", dependencies=[Depends(require_permission("party:write"))])
async def delete_supplier(sid: int, db: AsyncSession = Depends(get_db)):
    """停用供应商（0097 / DEC-3：同 delete_customer 口径 —— 停用不物理删）。"""
    s = await db.get(models.Supplier, sid)
    if not s:
        raise HTTPException(status_code=404, detail="供应商不存在")
    if not s.is_active:
        raise HTTPException(status_code=400, detail="该供应商已停用")
    s.is_active = False
    await db.commit()
    return {"ok": True, "deactivated": sid, "is_active": False}


@router.post("/suppliers/{sid}/activate", response_model=schemas.SupplierRead,
             dependencies=[Depends(require_permission("party:write"))])
async def activate_supplier(sid: int, db: AsyncSession = Depends(get_db)):
    """重新启用已停用的供应商（与停用对称）。"""
    s = await db.get(models.Supplier, sid)
    if not s:
        raise HTTPException(status_code=404, detail="供应商不存在")
    s.is_active = True
    await db.commit()
    await db.refresh(s)
    return schemas.SupplierRead.model_validate(s)



# ------------------------- 物资附件（照片 / 文档） -------------------------
# ------------------------- 往来单位地址簿（0108 / P2） -------------------------
# 为什么不物理删除：地址簿仍作主数据（联系人/开票地址等），且「这个收货点不用了」
# 也不需要抹掉历史；停用即可。v4（0116）起采购/供货/移交业务链已不再引用本表，
# 停用同时把 is_default 清掉 —— 否则部分唯一索引仍被这条占着，
# 同一客户再也设不出新的默认地址。


def _pa_display(a: models.PartyAddress) -> str:
    return f"{a.label}·{a.address}"


def _pa_read(a: models.PartyAddress) -> schemas.PartyAddressRead:
    item = schemas.PartyAddressRead.model_validate(a)
    item.display = _pa_display(a)
    return item


async def _clear_party_defaults(db: AsyncSession, customer_id: Optional[int],
                                supplier_id: Optional[int], *, exclude_id: Optional[int] = None) -> None:
    """把同一主体的其它默认地址清掉（两条部分唯一索引只保证「最多一个」，不会自动让位）。"""
    stmt = (
        models.PartyAddress.__table__.update()  # type: ignore[attr-defined]  # __table__ 标注是 FromClause，实际是 Table（有 .update()）
        .where(models.PartyAddress.is_default.is_(True))
        .values(is_default=False)
    )
    if customer_id:
        stmt = stmt.where(models.PartyAddress.customer_id == customer_id)
    else:
        stmt = stmt.where(models.PartyAddress.supplier_id == supplier_id)
    if exclude_id:
        stmt = stmt.where(models.PartyAddress.id != exclude_id)
    await db.execute(stmt)


async def _promote_party_default(db: AsyncSession, customer_id: Optional[int],
                                 supplier_id: Optional[int], *, exclude_id: int) -> None:
    """停用/删除默认地址后，把同主体另一条启用地址提升为默认（走查 L-02）。

    此前停用唯一默认地址后，主体会停在「有启用地址但没有默认」的悬空态：
    地址簿里看不出哪条是默认、下单对照也没了落点。这里按「已有默认优先，否则最早启用行」补位。
    """
    cond = (models.PartyAddress.customer_id == customer_id) if customer_id \
        else (models.PartyAddress.supplier_id == supplier_id)
    other = await db.scalar(
        select(models.PartyAddress).where(
            cond,
            models.PartyAddress.is_active.is_(True),
            models.PartyAddress.id != exclude_id,
        ).order_by(models.PartyAddress.is_default.desc(), models.PartyAddress.id).limit(1)
    )
    if other is not None and not other.is_default:
        other.is_default = True


@router.get("/party-addresses", response_model=List[schemas.PartyAddressRead],
            dependencies=[Depends(require_permission("party:read"))])
async def list_party_addresses(
    customer_id: Optional[int] = Query(None),
    supplier_id: Optional[int] = Query(None),
    include_inactive: bool = Query(True, description="含已停用（管理页需要看到，仓库下拉只取启用）"),
    db: AsyncSession = Depends(get_db),
):
    """地址簿列表：按客户或供应商过滤（两者都不传 = 全部）。

    排序：启用优先 → 默认优先 → id。单主体地址数量很小（<20 条），不分页。
    """
    stmt = select(models.PartyAddress)
    if customer_id:
        stmt = stmt.where(models.PartyAddress.customer_id == customer_id)
    if supplier_id:
        stmt = stmt.where(models.PartyAddress.supplier_id == supplier_id)
    if not include_inactive:
        stmt = stmt.where(models.PartyAddress.is_active.is_(True))
    stmt = stmt.order_by(models.PartyAddress.is_active.desc(),
                         models.PartyAddress.is_default.desc(),
                         models.PartyAddress.id)
    rows = (await db.execute(stmt)).scalars().all()
    return [_pa_read(a) for a in rows]


@router.post("/party-addresses", response_model=schemas.PartyAddressRead,
             dependencies=[Depends(require_permission("party:write"))])
async def create_party_address(payload: schemas.PartyAddressCreate,
                               db: AsyncSession = Depends(get_db)):
    """新增地址条目。**必须且只能**挂一个主体（客户 / 供应商）。

    该主体的第一条地址自动设为默认 —— 否则新建完去下单会发现「没有默认地址」，
    而用户并没有别的选择。
    """
    cid, sid = payload.customer_id, payload.supplier_id
    if bool(cid) == bool(sid):
        raise HTTPException(400, "地址必须且只能挂一个主体：客户或供应商")
    if cid and await db.get(models.Customer, cid) is None:
        raise HTTPException(404, "客户不存在")
    if sid and await db.get(models.Supplier, sid) is None:
        raise HTTPException(404, "供应商不存在")

    cond = (models.PartyAddress.customer_id == cid) if cid else (models.PartyAddress.supplier_id == sid)
    # B5-42：只数**启用**地址 —— 全部停用后新建的第一条必须自动成为默认（否则下单找不到默认地址）
    existing = await db.scalar(
        select(func.count(models.PartyAddress.id)).where(
            cond, models.PartyAddress.is_active.is_(True))
    ) or 0
    # 2026-12-28（走查 L-02）：不仅「首条自动默认」——若该主体当前没有任何启用的默认
    # （历史遗留 0 默认态），新条也自动补位，避免继续悬空。
    has_default = await db.scalar(
        select(func.count(models.PartyAddress.id)).where(
            cond, models.PartyAddress.is_active.is_(True),
            models.PartyAddress.is_default.is_(True))
    ) or 0
    is_default = bool(payload.is_default) or existing == 0 or not has_default
    if is_default:
        await _clear_party_defaults(db, cid, sid)

    addr = models.PartyAddress(
        customer_id=cid, supplier_id=sid,
        label=payload.label, address=payload.address.strip(),
        contact=payload.contact, phone=payload.phone,
        is_default=is_default, is_active=True,
    )
    db.add(addr)
    await db.commit()
    await db.refresh(addr)
    return _pa_read(addr)


@router.patch("/party-addresses/{aid}", response_model=schemas.PartyAddressRead,
              dependencies=[Depends(require_permission("party:write"))])
async def update_party_address(aid: int, payload: schemas.PartyAddressUpdate,
                               db: AsyncSession = Depends(get_db)):
    """编辑地址条目。

    ⚠️ 停用时**必须同时清 is_default**：部分唯一索引是「该主体最多一个默认」，
    停用但保留默认会让新默认地址撞唯一索引（500），而用户看不出原因。
    """
    addr = await db.get(models.PartyAddress, aid)
    if addr is None:
        raise HTTPException(404, "地址条目不存在")
    data = payload.model_dump(exclude_unset=True)
    was_default = bool(addr.is_default)
    new_active = bool(data.get("is_active", addr.is_active))

    if data.get("is_default") is True:
        # B5-42：停用地址不得占默认位（唯一索引不看 is_active）；同次 PATCH 显式启用的除外
        if not new_active:
            raise HTTPException(400, "停用的地址不能设为默认地址，请先启用再设默认")
        await _clear_party_defaults(db, addr.customer_id, addr.supplier_id, exclude_id=addr.id)
    elif data.get("is_default") is False and was_default and new_active:
        # 2026-12-28（走查 L-02）：编辑时直接取消当前默认 ⇒ 主体变 0 默认（悬空态）。
        # 不静默改选别的地址（会背着用户换默认），明确提示改走「把另一条设默认」。
        raise HTTPException(
            status_code=400,
            detail="每个往来单位需保留一个默认地址：不能直接取消默认；请先在地址簿把另一条启用地址设为默认",
        )
    deactivating_default = (data.get("is_active") is False and was_default)
    if data.get("is_active") is False:
        data["is_default"] = False
    if data.get("address") is not None:
        data["address"] = data["address"].strip()
    for k, v in data.items():
        setattr(addr, k, v)
    if deactivating_default:
        await db.flush()   # 先落「本行已让出默认位」，再提升另一条（否则撞每主体一个默认的唯一索引）
        await _promote_party_default(db, addr.customer_id, addr.supplier_id, exclude_id=addr.id)
    await db.commit()
    await db.refresh(addr)
    return _pa_read(addr)


@router.delete("/party-addresses/{aid}", dependencies=[Depends(require_permission("party:write"))])
async def delete_party_address(aid: int, db: AsyncSession = Depends(get_db)):
    """停用地址条目（不物理删：历史单据通过外键引用它，删了会 RESTRICT 报错）。

    停用的是默认地址时，自动把另一条启用地址提升为默认（走查 L-02）。
    """
    addr = await db.get(models.PartyAddress, aid)
    if addr is None:
        raise HTTPException(404, "地址条目不存在")
    was_default = bool(addr.is_default)
    addr.is_active = False
    addr.is_default = False   # 释放「每主体一个默认」的唯一索引位
    await db.flush()
    if was_default:
        await _promote_party_default(db, addr.customer_id, addr.supplier_id, exclude_id=addr.id)
    await db.commit()
    return {"ok": True, "id": aid, "is_active": False}
