"""供需匹配、支付匹配、追溯链与看板统计接口。"""
import time
from datetime import datetime
from decimal import Decimal
from typing import Optional
from pydantic import BaseModel

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select, func, or_, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import begin_snapshot_read, get_db
from ..capacity import note as capacity_note  # B3：列表全表装载容量红线告警
from .. import models, schemas
from ..constants import CONTRACT_DRAFT
from ..helpers import (
    fill_creator, fill_material_code_brand, fill_warehouse_names, paginate_rows, purchase_item_read,
)
from ..money import r2
from ..deps import get_current_user
from ..permissions import require_permission, has_permission, ADMIN_CODE
from ..contract_acl import (
    ContractType,
    get_user_contract_perms,
    contract_is_visible,
    effective_contract_codes,
    make_contract_item_dep,
)
from ..number_checks import payment_match_guard
from ..contract_rules import item_edit_state  # P3 编辑边界：明细状态派生（唯一实现）

router = APIRouter(tags=["供需匹配与追溯"])

# 审计 P0-3（matching.py 全模块无行锁 → TOCTOU）修复所需常量：
# PostgreSQL advisory xact lock 固定键（事务级，commit/rollback 自动释放，
# 无需迁移建表/序列）。key 取 8 字节 ASCII 字面量，避免与业务主键冲突。
_ADVISORY_BATCH_KEY = 0x5353525F42415443  # "SSR_BATC"：母项批次号分配串行化
_ADVISORY_AUTO_KEY = 0x5353525F4155544F   # "SSR_AUTO"：一键自动资金匹配串行化

#: 批量手工匹配的**单次条数上限**（审计 P6 B-2，2026-10-03）。
#: 每条 link 要 1 次 ACL 校验 + 2 次数量聚合查询 ⇒ 无上限时一次请求可打满 DB。
#: 取 500，与 `attachments._MAX_RECLEAN_BATCH` 同口径（同为「批量操作单次上限」这一类）。
_MAX_MATCH_BATCH_LINKS = 500

# 统一行锁顺序（防死锁）：**先供货侧、后采购侧**，与 supply.py create_shipment
# （锁 SupplyItem → 锁 PurchaseItem）及 purchase.py 保持一致。全模块所有加锁路径
# 必须遵守该顺序，禁止任何事务以相反顺序锁同两张表。

# 统一 datetime 序列化：与 Pydantic 响应模型字节级一致的 ISO8601（UTC，末尾 Z）
class _DtWrap(BaseModel):
    v: datetime


def _iso_z(dt):
    """将 datetime 渲染为与 Pydantic 响应模型一致的 ISO8601（UTC，末尾 Z）。"""
    return _DtWrap(v=dt).model_dump(mode="json")["v"] if dt is not None else None




# ------------------------- 合同级写校验辅助 -------------------------
def _contract_write_ok(user, perms_map, ct, cid) -> bool:
    """用户在指定合同上是否拥有 ``{ct}:write``（合同级 effective；super-admin 直通）。"""
    if cid is None:
        return True
    is_super = has_permission(user, ADMIN_CODE)
    eff = effective_contract_codes(
        user.permissions or [], perms_map, ct, cid, is_super_admin=is_super
    )
    return (ct.value + ":write") in eff


async def _require_match_write_acl(user, perms_map, s_cid, p_cid):
    """匹配/资金匹配写操作须在双方合同上均拥有对应 write 码（合同级 DENY 拦截）。

    - 物资匹配：供货合同需 ``supply:write``，采购合同需 ``purchase:write``。
    - 资金匹配：收款所属供货合同需 ``supply:write``，付款所属采购合同需 ``purchase:write``。
    - 任一侧 effective 不含对应 write 码（含被 DENY）→ 403；super-admin 直通。
    """
    if not _contract_write_ok(user, perms_map, ContractType.SUPPLY, s_cid):
        raise HTTPException(
            status_code=403,
            detail=f"无权限在该供货合同（supply:{s_cid}）上操作匹配（缺少 supply:write）",
        )
    if not _contract_write_ok(user, perms_map, ContractType.PURCHASE, p_cid):
        raise HTTPException(
            status_code=403,
            detail=f"无权限在该采购合同（purchase:{p_cid}）上操作匹配（缺少 purchase:write）",
        )


# ------------------------- 局部更新模型 -------------------------
class MatchUpdate(BaseModel):
    """更新匹配：双数量各自可改（两者都必须给，服务端不接受合并写法）。"""
    supply_qty: Optional[float] = None
    purchase_qty: Optional[float] = None
    note: Optional[str] = None


# ------------------------- 母项批次口径辅助 -------------------------
class PaymentMatchUpdate(BaseModel):
    matched_amount: float
    note: Optional[str] = None


# ------------------------- 富化辅助（批量预加载，消除列表 N+1） -------------------------
# 审计 P2：列表富化此前按行 `db.get` 8 次 + 每行 1 次 batch count → 全列表 N+1。
# 现改为「列表级一次 IN 预加载 → 行内 O(1) 查找」：可见性过滤与富化共用同一份缓存，
# 查询次数从 O(行数×9) 降为固定 ~8 条（与行数无关）。
async def _load_many(db, model_type, ids):
    """IN 子查询一次取回实体集合，返回 {id: obj}（自动去重、过滤 None）。"""
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    res = await db.execute(select(model_type).where(model_type.id.in_(ids)))
    return {o.id: o for o in res.scalars().all()}


class _EnrichCache:
    """富化缓存：列表路径一次批量预加载全部关联实体，行内 O(1) 查找。"""

    def __init__(self):
        self._maps: dict = {}
        self.batch_counts: dict = {}  # {batch_id: 条数}，单条 GROUP BY 一次取回

    def put(self, model_type, obj):
        self._maps.setdefault(model_type, {})[obj.id] = obj

    def get(self, model_type, obj_id):
        return self._maps.get(model_type, {}).get(obj_id) if obj_id is not None else None


async def _build_payment_cache(db, ms) -> "_EnrichCache":
    """为一批资金匹配预加载全部关联实体（collections/payments + 双方合同）。"""
    cache = _EnrichCache()
    colls = await _load_many(db, models.SupplyCollection, [m.collection_id for m in ms])
    pays = await _load_many(db, models.PurchasePayment, [m.payment_id for m in ms])
    for o in colls.values():
        cache.put(models.SupplyCollection, o)
    for o in pays.values():
        cache.put(models.PurchasePayment, o)
    s_contracts = await _load_many(db, models.SupplyContract, [o.contract_id for o in colls.values()])
    p_contracts = await _load_many(db, models.PurchaseContract, [o.contract_id for o in pays.values()])
    for o in s_contracts.values():
        cache.put(models.SupplyContract, o)
    for o in p_contracts.values():
        cache.put(models.PurchaseContract, o)
    return cache


async def _enrich_payment_match(m, cache: "_EnrichCache"):
    coll = cache.get(models.SupplyCollection, m.collection_id)
    pay = cache.get(models.PurchasePayment, m.payment_id)
    c_contract = cache.get(models.SupplyContract, coll.contract_id) if coll else None
    p_contract = cache.get(models.PurchaseContract, pay.contract_id) if pay else None
    return {
        "id": m.id,
        "collection_id": m.collection_id,
        "payment_id": m.payment_id,
        "matched_amount": m.matched_amount,
        "note": m.note,
        "created_by": m.created_by,
        "created_at": _iso_z(m.created_at),
        "collection": {
            "no": coll.collection_no if coll else None,
            "amount": coll.amount if coll else None,
            "payer": coll.payer if coll else None,
            "contract_no": c_contract.contract_no if c_contract else None,
        },
        "payment": {
            "no": pay.payment_no if pay else None,
            "amount": pay.amount if pay else None,
            "payee": pay.payee if pay else None,
            "contract_no": p_contract.contract_no if p_contract else None,
        },
    }


async def _enrich_payment_match_one(m, db):
    """单条资金匹配富化（get/update 返回路径）：以单元素列表构建缓存。"""
    cache = await _build_payment_cache(db, [m])
    return await _enrich_payment_match(m, cache)


# ------------------------- 供需匹配 增 / 查 / 改 / 删 -------------------------
# P2d-2：供需匹配的七个端点已删除（匹配表随迁移 0007 DROP）；
# 资金匹配（/payment-matches*）保留在本文件，追溯与看板保留。
@router.post("/payment-matches", response_model=schemas.PaymentMatchRead, summary="创建支付匹配（资金流向）")
async def create_payment_match(
    payload: schemas.PaymentMatchCreate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission("match:write")),
    request: Request = None,  # type: ignore[assignment]
):
    # 审计 P0-3：行锁收款/付款行（供货侧先、采购侧后）。并发匹配同一笔收/付款时，
    # 锁使「读余量 → 校验 → INSERT」串行化，后到事务读到最新已匹配金额，杜绝超额匹配
    # （资金类错误：同一笔收款被两个并发匹配各占满，matched_amount 之和超过收款额）。
    coll = await db.scalar(
        select(models.SupplyCollection)
        .where(models.SupplyCollection.id == payload.collection_id)
        .with_for_update()
    )
    pay = await db.scalar(
        select(models.PurchasePayment)
        .where(models.PurchasePayment.id == payload.payment_id)
        .with_for_update()
    )
    if not coll or not pay:
        raise HTTPException(status_code=400, detail="收款/付款记录不存在")
    if coll.voided_at is not None or pay.voided_at is not None:  # B4-03 配套：作废终态
        raise HTTPException(status_code=400, detail="所选收款/付款记录已作废，不可建立资金匹配")
    if payload.matched_amount <= 0:
        raise HTTPException(status_code=400, detail="匹配金额必须大于 0")
    # 合同级写校验（B4-08：上方 400 判空已覆盖，原两段 404 判空为重复死代码，已删）
    perms_map = await get_user_contract_perms(request, current, db)
    await _require_match_write_acl(current, perms_map, coll.contract_id, pay.contract_id)
    # 数字逻辑关系检查：匹配金额不得超过收款/付款各自的可匹配余量
    await payment_match_guard(db, payload.collection_id, payload.payment_id, payload.matched_amount)
    match = models.PaymentMatch(
        collection_id=payload.collection_id,
        payment_id=payload.payment_id,
        matched_amount=payload.matched_amount,
        note=payload.note,
        created_by=current.id,
    )
    db.add(match)
    await db.commit()
    await db.refresh(match)
    return schemas.PaymentMatchRead.model_validate(match)


@router.get("/payment-matches", summary="资金匹配列表（含单号/往来单位富化，按合同级权限过滤；S9 分页）")
async def list_payment_matches(
    response: Response,
    limit: int = Query(200, ge=1, le=1000, description="每页条数（默认 200，最大 1000）"),
    offset: int = Query(0, ge=0, description="偏移量"),
    request: Request = None,  # type: ignore[assignment]
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """列出资金匹配：仅需登录，按 effective 合同级 read 过滤（修复 P1）。

    一条资金匹配在「其收款所属供货合同可见」**或**「其付款所属采购合同可见」时展示；
    两端均不可见则过滤。super-admin 直通；被 DENY 的合同不出现。

    S9 分页（评审 §5）：过滤后切片 + ``X-Total-Count``。
    """
    perms_map = await get_user_contract_perms(request, user, db)
    is_super = has_permission(user, ADMIN_CODE)
    rows = (await db.execute(select(models.PaymentMatch).order_by(models.PaymentMatch.id.desc()))).scalars().all()
    capacity_note("payment_matches", len(rows))  # B3：全表装载越线告警（不改行为）
    # 批量预加载（审计 P2）：可见性过滤与富化共用同一缓存，消除按行 db.get N+1
    cache = await _build_payment_cache(db, rows)
    out = []
    for m in rows:
        coll = cache.get(models.SupplyCollection, m.collection_id)
        pay = cache.get(models.PurchasePayment, m.payment_id)
        s_cid = coll.contract_id if coll else None
        p_cid = pay.contract_id if pay else None
        sv = contract_is_visible(user.permissions or [], perms_map, ContractType.SUPPLY, s_cid, is_super_admin=is_super) if s_cid else False
        pv = contract_is_visible(user.permissions or [], perms_map, ContractType.PURCHASE, p_cid, is_super_admin=is_super) if p_cid else False
        if sv or pv:
            out.append(await _enrich_payment_match(m, cache))
    return paginate_rows(out, response=response, limit=limit, offset=offset)


@router.put("/payment-matches/{mid}", summary="修改资金匹配（金额/说明）")
async def update_payment_match(
    mid: int,
    body: PaymentMatchUpdate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission("match:write")),
    request: Request = None,  # type: ignore[assignment]
):
    m = await db.get(models.PaymentMatch, mid)
    if not m:
        raise HTTPException(status_code=404, detail="资金匹配记录不存在")
    if body.matched_amount <= 0:
        raise HTTPException(status_code=400, detail="匹配金额必须大于 0")
    # 审计 P0-3：行锁收款/付款行（先供货后采购），与 create_payment_match 同口径，
    # 使「读余量（排除自身）→ 改金额」与并发 create/update 串行化。
    coll = await db.scalar(
        select(models.SupplyCollection)
        .where(models.SupplyCollection.id == m.collection_id)
        .with_for_update()
    )
    pay = await db.scalar(
        select(models.PurchasePayment)
        .where(models.PurchasePayment.id == m.payment_id)
        .with_for_update()
    )
    if coll is None or pay is None:
        raise HTTPException(404, "收款或付款记录不存在")
    perms_map = await get_user_contract_perms(request, current, db)
    await _require_match_write_acl(current, perms_map, coll.contract_id, pay.contract_id)
    # 数字逻辑关系检查：匹配金额不得超过收款/付款各自的可匹配余量（排除自身）
    await payment_match_guard(db, m.collection_id, m.payment_id, body.matched_amount, exclude_id=m.id)
    # R-0320：body 是 float（schema 层），列是 NUMERIC ⇒ 必须经 str 转 Decimal，
    #   直接赋 float 会丢精度（§⑱ 金额精度纪律）。
    m.matched_amount = Decimal(str(body.matched_amount))
    m.note = body.note
    await db.commit()
    await db.refresh(m)
    return await _enrich_payment_match_one(m, db)


@router.delete("/payment-matches/{mid}", summary="删除资金匹配")
async def delete_payment_match(
    mid: int,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_permission("match:write")),
    request: Request = None,  # type: ignore[assignment]
):
    m = await db.get(models.PaymentMatch, mid)
    if not m:
        raise HTTPException(status_code=404, detail="资金匹配记录不存在")
    # 合同级写校验
    coll = await db.get(models.SupplyCollection, m.collection_id)
    pay = await db.get(models.PurchasePayment, m.payment_id)
    if coll is None or pay is None:
        raise HTTPException(404, "收款或付款记录不存在")
    perms_map = await get_user_contract_perms(request, _, db)
    await _require_match_write_acl(_, perms_map, coll.contract_id, pay.contract_id)
    await db.delete(m)
    await db.commit()
    return {"ok": True, "id": mid}


@router.post("/payment-matches/auto", summary="按资金自动匹配（收款冲付款，仅填充未匹配金额）")
async def auto_payment_match(
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission("match:write")),
    request: Request = None,  # type: ignore[assignment]
):
    # 审计 P0-3：一键自动匹配是「全表读余量 → 批量 INSERT」。并发两次会基于同一份
    # existing 快照重复建同额匹配（双双 created=N，总额翻倍）。
    # advisory xact lock 全局串行化：后到事务等待期间先到事务已 commit，
    # 其 SELECT 重新读到最新匹配，不会重复建单（事务结束自动释放锁）。
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_AUTO_KEY}
    )
    # ⚠️ 审计 P1-1：上面那把 advisory lock 只串行化「自动 × 自动」。手工 create_payment_match /
    #    update_payment_match **不走这把锁**（它们走「行锁 collection → payment + payment_match_guard」），
    #    于是存在 TOCTOU：自动读到余量快照 → 手工事务提交一笔匹配 → 自动基于**陈旧余量**建单
    #    → 同一笔收款/付款的 matched_amount 之和超过其金额（与历史「并发收款 1200>1130」同类）。
    #    对策 = 对同一批行取同样的 FOR UPDATE，使「自动 × 手工」也串行化。
    #    锁序与手工侧保持一致（先供货 collection、后采购 payment），并按 id 升序确定性获取以防死锁。
    #    必须在取锁**之后**才读 existing，否则读到的仍是陈旧快照。
    #    ⚠️ 不锁 PaymentMatch 行本身：delete_payment_match 不取行锁，但删除只会**降低**占用，
    #       至多让自动匹配少配一点（保守方向，重跑自愈），不会造成超额 —— 不必也不应据此给 delete 加锁。
    # 2026-12-28（走查 H-03）：只取**未作废**的收付款。作废单的占位已在作废时回退，
    # 若不排除会被自动匹配重新配上（绕过 create_payment_match 的作废校验）。
    collections = (
        await db.execute(
            select(models.SupplyCollection)
            .where(models.SupplyCollection.voided_at.is_(None))
            .order_by(models.SupplyCollection.id)
            .with_for_update()
        )
    ).scalars().all()
    payments = (
        await db.execute(
            select(models.PurchasePayment)
            .where(models.PurchasePayment.voided_at.is_(None))
            .order_by(models.PurchasePayment.id)
            .with_for_update()
        )
    ).scalars().all()
    existing = (await db.execute(select(models.PaymentMatch))).scalars().all()
    # 合同级写校验依赖：被 DENY 的合同不参与自动匹配
    perms_map = await get_user_contract_perms(request, current, db)

    c_matched: dict = {}
    p_matched: dict = {}
    for m in existing:
        c_matched[m.collection_id] = c_matched.get(m.collection_id, 0) + m.matched_amount
        p_matched[m.payment_id] = p_matched.get(m.payment_id, 0) + m.matched_amount

    created = []
    ci = pi = 0
    while ci < len(collections) and pi < len(payments):
        c, p = collections[ci], payments[pi]
        # 合同级 DENY：被 DENY 的合同不参与自动匹配（按被 DENY 的一侧让出）
        if not _contract_write_ok(current, perms_map, ContractType.SUPPLY, c.contract_id):
            ci += 1
            continue
        if not _contract_write_ok(current, perms_map, ContractType.PURCHASE, p.contract_id):
            pi += 1
            continue
        c_rem = c.amount - c_matched.get(c.id, 0)
        p_rem = p.amount - p_matched.get(p.id, 0)
        if c_rem <= 1e-9:
            ci += 1
            continue
        if p_rem <= 1e-9:
            pi += 1
            continue
        a = min(c_rem, p_rem)
        m = models.PaymentMatch(
            collection_id=c.id, payment_id=p.id,
            matched_amount=a, note="自动匹配", created_by=current.id,
        )
        db.add(m)
        created.append(m)
        c_matched[c.id] = c_matched.get(c.id, 0) + a
        p_matched[p.id] = p_matched.get(p.id, 0) + a
        if abs(c_rem - a) < 1e-9:
            ci += 1
        if abs(p_rem - a) < 1e-9:
            pi += 1

    await db.commit()
    return {
        "created": len(created),
        "details": [
            {"collection_id": m.collection_id, "payment_id": m.payment_id, "matched_amount": m.matched_amount}
            for m in created
        ],
    }


# ------------------------- 追溯链 -------------------------
@router.get("/traceability/supply-item/{item_id}", summary="供货明细的物资与资金追溯（合同级 supply:read 校验）")
async def trace_supply_item(
    item_id: int,
    _=Depends(make_contract_item_dep("supply:read", item_model=models.SupplyItem)),
    db: AsyncSession = Depends(get_db),
):
    s_item = await db.get(models.SupplyItem, item_id)
    if not s_item:
        raise HTTPException(status_code=404, detail="供货明细不存在")
    contract = await db.get(models.SupplyContract, s_item.contract_id)
    customer = await db.get(models.Customer, contract.customer_id) if contract else None

    # P2d-1b2：追溯改按新外键 —— 供货明细的下单行 → 其联动采购单 → 采购明细/到货。
    # 手工匹配不再展示（P2d-2 随匹配表删除）；响应结构与键名保持不变。
    ships = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.item_id == item_id,
            models.SupplyShipment.kind == "order",
            models.SupplyShipment.voided_at.is_(None),
        ).order_by(models.SupplyShipment.id)
    )).scalars().all()
    _ship_ids = [int(x.id) for x in ships]
    pos = (await db.execute(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.supply_shipment_id.in_(_ship_ids),
            models.PurchaseOrder.voided_at.is_(None),
        ).order_by(models.PurchaseOrder.id)
    )).scalars().all() if _ship_ids else []

    matched: list[dict] = []
    # 集合式预取（P4-9 口径不变）：4 个 IN 查询，与联动采购单数无关。
    _pids = sorted({int(po.item_id) for po in pos})
    p_items = {x.id: x for x in (
        (await db.execute(select(models.PurchaseItem).where(models.PurchaseItem.id.in_(_pids)))).scalars().all()
    )} if _pids else {}
    _cids = sorted({x.contract_id for x in p_items.values() if x.contract_id is not None})
    p_contracts = {x.id: x for x in (
        (await db.execute(select(models.PurchaseContract).where(models.PurchaseContract.id.in_(_cids)))).scalars().all()
    )} if _cids else {}
    _suids = sorted({x.supplier_id for x in p_contracts.values() if x.supplier_id is not None})
    suppliers = {x.id: x for x in (
        (await db.execute(select(models.Supplier).where(models.Supplier.id.in_(_suids)))).scalars().all()
    )} if _suids else {}
    arrivals_by_po: dict = {}
    if pos:
        for a in (await db.execute(
            select(models.PurchaseArrival).where(
                models.PurchaseArrival.purchase_order_id.in_([int(po.id) for po in pos]),
                models.PurchaseArrival.voided_at.is_(None),
            ).order_by(models.PurchaseArrival.id)
        )).scalars().all():
            arrivals_by_po.setdefault(int(a.purchase_order_id or 0), []).append(a)

    for po in pos:
        p_item = p_items.get(int(po.item_id))
        p_contract = p_contracts.get(p_item.contract_id) if p_item else None
        supplier = suppliers.get(p_contract.supplier_id) if p_contract else None
        arrivals = arrivals_by_po.get(int(po.id), [])
        p_item_read = purchase_item_read(p_item)
        if p_item_read is not None:
            # 编辑边界：P2d-1b2 起不再以匹配行判 flowed（累加列已足够）。
            p_item_read.edit_state = item_edit_state(
                side="purchase", item=p_item,
                contract_status=p_contract.status if p_contract else "draft",
            )
        matched.append({
            "match_qty": float(po.qty),
            "note": None,
            "purchase_item": p_item_read,
            "purchase_contract_no": p_contract.contract_no if p_contract else None,
            "supplier_name": supplier.name if supplier else None,
            "orders": [schemas.PurchaseOrderRead.model_validate(po)],
            "arrivals": [schemas.PurchaseArrivalRead.model_validate(a) for a in arrivals],
        })
    await fill_creator(db, [r for row in matched for r in (row["orders"] + row["arrivals"])])

    shipments = (
        await db.execute(select(models.SupplyShipment).where(models.SupplyShipment.item_id == item_id))
    ).scalars().all()
    # 2026-12-28（走查 M-17 ①）：移交记录按「本明细的发运单」过滤（此前按 contract_id 取全合同，
    # 同合同其它明细的移交也会串进来）。TransferRecord.shipment_id → SupplyShipment.item_id。
    transfers = (
        await db.execute(
            select(models.TransferRecord).where(
                models.TransferRecord.shipment_id.in_(
                    select(models.SupplyShipment.id).where(models.SupplyShipment.item_id == item_id)
                )
            ).order_by(models.TransferRecord.id)
        )
    ).scalars().all()
    # 2026-12-28（走查 M-17 ③）：资金段 —— 本合同未作废收款（合同级）+ 本明细按分摊明细已收
    collections = (
        await db.execute(
            select(models.SupplyCollection).where(
                models.SupplyCollection.contract_id == s_item.contract_id,
                models.SupplyCollection.voided_at.is_(None),
            ).order_by(models.SupplyCollection.id)
        )
    ).scalars().all()
    collection_reads = [schemas.SupplyCollectionRead.model_validate(c) for c in collections]
    await fill_creator(db, collection_reads)
    _item_received = await db.scalar(
        select(func.coalesce(func.sum(models.SupplyCollectionShare.share_amount), 0))
        .join(models.SupplyCollection, models.SupplyCollection.id == models.SupplyCollectionShare.collection_id)
        .where(
            models.SupplyCollectionShare.supply_item_id == item_id,
            models.SupplyCollection.voided_at.is_(None),
        )
    )

    supply_item_read = schemas.SupplyItemRead.model_validate(s_item)
    # 编辑边界（P3/R-0231）：追溯页只读，但读模型必须与详情页同一口径
    # （本函数里 matched 非空 = 该明细确实被匹配过 ⇒ flowed）。
    supply_item_read.edit_state = item_edit_state(
        side="supply", item=s_item,
        contract_status=contract.status if contract else "draft",
    )
    await fill_creator(db, [supply_item_read])  # 回填创建人（username）
    transfer_reads = [schemas.TransferRecordRead.model_validate(t) for t in transfers]
    # 0108：补源仓/目标仓名派生字段（与 list_transfers 同口径），否则
    # from_warehouse_name / to_warehouse_name 恒为 None、前端只能拿外键 id 兜底。
    await fill_warehouse_names(db, transfer_reads, fields=(
        ("from_warehouse_id", "from_warehouse_name"),
        ("to_warehouse_id", "to_warehouse_name"),
    ))
    # 2026-12-28（走查 L-08）：概览「物资编码/品牌」与联动采购明细同合同读模型口径补齐
    await fill_material_code_brand(
        db, [supply_item_read] + [m["purchase_item"] for m in matched],
    )
    return {
        "supply_item": supply_item_read,
        "supply_contract_no": contract.contract_no if contract else None,
        "customer_name": customer.name if customer else None,
        "matched_purchases": matched,
        "shipments": [schemas.SupplyShipmentRead.model_validate(s) for s in shipments],
        "transfers": transfer_reads,
        "collections": collection_reads,
        "item_received_amount": float(_item_received or 0),
    }


async def _trace_purchase_orders_arrivals(db: AsyncSession, item_id: int):
    """M-17 ②：本明细**未作废**的采购下单与到货。"""
    orders = (await db.execute(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.item_id == item_id,
            models.PurchaseOrder.voided_at.is_(None),
        ).order_by(models.PurchaseOrder.id)
    )).scalars().all()
    arrivals = (await db.execute(
        select(models.PurchaseArrival).where(
            models.PurchaseArrival.item_id == item_id,
            models.PurchaseArrival.voided_at.is_(None),
        ).order_by(models.PurchaseArrival.id)
    )).scalars().all()
    return orders, arrivals


async def _trace_purchase_payments(db: AsyncSession, *, contract_id: int, item_id: int):
    """M-17：本明细的付款（按付款分摊收窄、排除作废）与分摊已付合计。"""
    rows = (await db.execute(
        select(models.PurchasePayment).where(
            models.PurchasePayment.contract_id == contract_id,
            models.PurchasePayment.voided_at.is_(None),
            models.PurchasePayment.id.in_(
                select(models.PurchasePaymentShare.payment_id).where(
                    models.PurchasePaymentShare.purchase_item_id == item_id
                )
            ),
        ).order_by(models.PurchasePayment.id)
    )).scalars().all()
    item_paid = await db.scalar(
        select(func.coalesce(func.sum(models.PurchasePaymentShare.share_amount), 0))
        .join(models.PurchasePayment, models.PurchasePayment.id == models.PurchasePaymentShare.payment_id)
        .where(
            models.PurchasePaymentShare.purchase_item_id == item_id,
            models.PurchasePayment.voided_at.is_(None),
        )
    )
    return [schemas.PurchasePaymentRead.model_validate(p) for p in rows], float(item_paid or 0)


@router.get("/traceability/purchase-item/{item_id}", summary="采购明细的物资与资金追溯（合同级 purchase:read 校验）")
async def trace_purchase_item(
    item_id: int,
    _=Depends(make_contract_item_dep("purchase:read", item_model=models.PurchaseItem)),
    db: AsyncSession = Depends(get_db),
):
    p_item = await db.get(models.PurchaseItem, item_id)
    if not p_item:
        raise HTTPException(status_code=404, detail="采购明细不存在")
    contract = await db.get(models.PurchaseContract, p_item.contract_id)
    supplier = await db.get(models.Supplier, contract.supplier_id) if contract else None

    # P2d-1b2：采购追溯改按新外键 —— 本明细的未作废采购下单 → 其挂的供货单 → 供货明细。
    # 手工匹配不再展示（P2d-2 随匹配表删除）；响应结构与键名保持不变。
    _pos = (await db.execute(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.item_id == item_id,
            models.PurchaseOrder.voided_at.is_(None),
        ).order_by(models.PurchaseOrder.id)
    )).scalars().all()
    _linked = [po for po in _pos if po.supply_shipment_id]
    _linked_ship_ids = sorted({int(po.supply_shipment_id or 0) for po in _linked})
    ships = {x.id: x for x in (
        (await db.execute(
            select(models.SupplyShipment).where(models.SupplyShipment.id.in_(_linked_ship_ids))
        )).scalars().all()
    )} if _linked_ship_ids else {}
    _sids2 = sorted({int(sh.item_id) for sh in ships.values()})
    s_items = {x.id: x for x in (
        (await db.execute(select(models.SupplyItem).where(models.SupplyItem.id.in_(_sids2)))).scalars().all()
    )} if _sids2 else {}
    _scids = sorted({x.contract_id for x in s_items.values() if x.contract_id is not None})
    s_contracts = {x.id: x for x in (
        (await db.execute(select(models.SupplyContract).where(models.SupplyContract.id.in_(_scids)))).scalars().all()
    )} if _scids else {}
    _custids = sorted({x.customer_id for x in s_contracts.values() if x.customer_id is not None})
    customers = {x.id: x for x in (
        (await db.execute(select(models.Customer).where(models.Customer.id.in_(_custids)))).scalars().all()
    )} if _custids else {}
    shipments_by_item: dict = {}
    if _sids2:
        for sh in (await db.execute(
            select(models.SupplyShipment).where(models.SupplyShipment.item_id.in_(_sids2))
            .order_by(models.SupplyShipment.id)
        )).scalars().all():
            shipments_by_item.setdefault(int(sh.item_id), []).append(sh)

    # 同一供货明细可能挂多张采购下单 ⇒ 按供货明细聚合成一行，match_qty = Σ PO.qty
    _qty_by_sitem: dict = {}
    for po in _linked:
        _sh = ships.get(int(po.supply_shipment_id or 0))
        if _sh is None:
            continue
        _qty_by_sitem[int(_sh.item_id)] = _qty_by_sitem.get(int(_sh.item_id), 0.0) + float(po.qty)

    matched: list[dict] = []
    for s_iid in sorted(_qty_by_sitem):
        s_item = s_items.get(int(s_iid))
        if s_item is None:
            continue
        s_contract = s_contracts.get(s_item.contract_id) if s_item else None
        customer = customers.get(s_contract.customer_id) if s_contract else None
        shipments = shipments_by_item.get(int(s_iid), [])
        s_item_read = schemas.SupplyItemRead.model_validate(s_item)
        # 编辑边界：P2d-1b2 起不再以匹配行判 flowed（累加列已足够）。
        s_item_read.edit_state = item_edit_state(
            side="supply", item=s_item,
            contract_status=s_contract.status if s_contract else "draft",
        )
        matched.append({
            "match_qty": round(float(_qty_by_sitem[int(s_iid)]), 4),
            "note": None,
            "supply_item": s_item_read,
            "supply_contract_no": s_contract.contract_no if s_contract else None,
            "customer_name": customer.name if customer else None,
            "shipments": [schemas.SupplyShipmentRead.model_validate(s) for s in shipments],
        })
    await fill_creator(db, [r for row in matched for r in row["shipments"]])

    # 2026-12-28（走查 M-17 ②）：下单/到货/付款只取**未作废**；付款按本明细的付款分摊收窄
    # （此前取全合同付款且含作废单，同合同其它明细的付款也会串进来）。
    orders, arrivals = await _trace_purchase_orders_arrivals(db, item_id)
    payment_reads, _item_paid = await _trace_purchase_payments(
        db, contract_id=p_item.contract_id, item_id=item_id
    )
    order_reads = [schemas.PurchaseOrderRead.model_validate(o) for o in orders]
    arrival_reads = [schemas.PurchaseArrivalRead.model_validate(a) for a in arrivals]
    await fill_creator(db, order_reads + arrival_reads + payment_reads)  # 回填下单/操作账号（username）
    p_item_read = purchase_item_read(p_item)
    await fill_creator(db, [p_item_read])  # 回填创建人（username）
    await fill_material_code_brand(db, [p_item_read] + [m["supply_item"] for m in matched])  # L-08
    return {
        "purchase_item": p_item_read,
        "purchase_contract_no": contract.contract_no if contract else None,
        "supplier_name": supplier.name if supplier else None,
        "matched_supplies": matched,
        "orders": order_reads,
        "arrivals": arrival_reads,
        "payments": payment_reads,
        "item_paid_amount": float(_item_paid or 0),
    }


# ------------------------- 看板统计 -------------------------
# P1-5（docs/review_perf_login_2026-09-09.md）：/dashboard 把明细/发货/订单全表拉到
# Python 内存聚合，且被 30+ 处写操作后调用——数据量增长后是「定时炸弹」。
# 方案：**数据指纹缓存**——每次调用先跑 1 条指纹 SQL（10 张看板数据源表 ×
# count/max(id)/max(updated_at) 单往返聚合），指纹未变直接回缓存结果；任何业务
# 增/删/改都会拨动指纹 → 缓存自动失效，写后刷新立即正确，无陈旧宽限期。
# 失效正确性依赖两个约定（已固化 DEV_CODING_GUIDE §3.9）：
#   1) 指纹表的 ORM 更新靠 updated_at 的 onupdate=func.now()（app/models/ 已全量加）；
#   2) 裸 text() SQL 写指纹表时必须手动 `updated_at = now()`（现有 13 处裸写均只碰
#      看板未使用的列，不影响正确性；今后新增裸写若碰指纹表必须遵守本规则）。
# 权限侧不进指纹：缓存键已含 (user.id, permissions 快照, is_super)；合同级授权变更走
# S8 引擎既有 30s TTL 语义（与全局一致），另设 30s 兜底 TTL 双保险。
_DASH_FINGERPRINT_TABLES = (
    models.SupplyContract, models.PurchaseContract,
    models.SupplyItem, models.PurchaseItem,
    models.SupplyShipment, models.PurchaseOrder,
    models.PaymentMatch,
    models.SupplyCollection, models.PurchasePayment,
)
_DASH_CACHE: dict = {}
_DASH_CACHE_TTL = 30.0   # 兜底 TTL（秒）：即使指纹漏判，最多陈旧 30s（与 S8 引擎一致）
_DASH_CACHE_MAX = 64     # 容量上限：按 (指纹×用户×权限) 分键，用户量小，正常远达不到


async def _dashboard_fingerprint(db: AsyncSession):
    """10 张看板数据源表的轻量指纹（单往返聚合）。

    INSERT（count、max(id) 变）/ DELETE（count 变）/ ORM UPDATE（onupdate 刷
    updated_at）都会拨动指纹；代价比全表拉取 + Python 聚合低一个量级。

    ⚠️ **裸 SQL 改聚合表不会拨动指纹**：`updated_at` 只有 ORM 的 `onupdate` 才会刷，
    不经 ORM 的裸 SQL UPDATE（如 `doc_void.revert_accum` 里那句）不会。
    ⇒ 若某条写路径**只**改累加列、且同事务内没有任何 ORM 更新，看板会陈旧到
    `_DASH_CACHE_TTL`（30s）兜底。现有写路径都带 ORM 伴随（作废走 `mark_voided`、
    软删/编辑走 ORM），暂不构成问题；**新增「纯裸 SQL」写路径时**，要么顺手刷
    `updated_at`，要么接受最多 30s 的陈旧（2026-10-30 作废功能实测：作废后卡片即时刷新）。

    ⚠️ 已知盲区（P2d-1b2 记录）：作废/修改**非最新**行时，count / max(id) /
    max(updated_at) 三者可能都不变 ⇒ 指纹不拨动、缓存最多 30s 陈旧（P1-5 既有行为，
    P2e 评估是否补全局版本号之类的拨动源）。
    """
    cols = []
    for m in _DASH_FINGERPRINT_TABLES:
        cols.extend([
            select(func.count(m.id)).scalar_subquery(),
            select(func.max(m.id)).scalar_subquery(),
            select(func.extract("epoch", func.max(m.updated_at))).scalar_subquery(),
        ])
    row = (await db.execute(select(*cols))).one()
    return tuple(row)


@router.get("/dashboard", summary="总体看板统计（按合同级 read 权限过滤）")
async def dashboard(
    request: Request = None,  # type: ignore[assignment]
    user: models.User = Depends(require_permission("dashboard:view")),
    db: AsyncSession = Depends(get_db),
):
    """看板统计按合同级 read 权限过滤（修复残留：此前跨合同总量会泄漏给无权限用户）。

    - 可见合同 = effective 含 ``{type}:read`` 的合同（super-admin 全部可见；被 DENY 的合同不计入）。
    - 合同绑定指标（合同数、匹配数、收付款金额）仅统计可见合同；
      匹配/资金匹配在「供货侧或采购侧可见」时计入（与列表端点同口径）。
    - 客户/供应商/物料按可见合同关联统计（「已挂合同」口径：未挂合同的客户/供应商/物资不计数）。
    - 2026-12-28 走查 M-20 用户拍板：**排除草稿、不排除已关闭**（active/completed/closed 计入）；
      总额为明细含税合计；毛利=供货含税−采购含税（仍含税口径）。
    - P1-5：结果按「数据指纹 + 用户 + 权限」缓存（见上方 _DASH_CACHE 注释），
      业务写自动失效；指纹查询失败时 fail-open 直算不缓存。
    """
    # 单快照读（2026-10-28 审计 B6）：看板要跑十几条聚合查询，READ COMMITTED 下它们各自
    # 取新快照 ⇒ 同一张卡片的分子/分母可能来自不同时刻；更隐蔽的是「数据指纹」与聚合结果
    # 错位（指纹已含新写入、数字还是旧的，于是缓存按新指纹存了旧值，TTL 内一直错）。
    await begin_snapshot_read(db)
    perms_map = await get_user_contract_perms(request, user, db)
    is_super = has_permission(user, ADMIN_CODE)

    # 指纹先行（必须先于聚合查询读取，保证缓存键与结果的数据时点一致）
    try:
        fp = await _dashboard_fingerprint(db)
    except Exception:  # pragma: no cover - 指纹失败退化为直算（fail-open）
        fp = None
    ck = (fp, user.id, tuple(sorted(user.permissions or [])), is_super) if fp is not None else None
    if ck is not None:
        hit = _DASH_CACHE.get(ck)
        if hit is not None and (time.monotonic() - hit[0]) < _DASH_CACHE_TTL:
            return hit[1]

    # 可见合同集合（2026-12-28 走查 M-20：排除草稿、不排除已关闭 —— 所有看板指标统一此口径）
    supply_ids = [r[0] for r in (await db.execute(
        select(models.SupplyContract.id).where(models.SupplyContract.status != CONTRACT_DRAFT)
    )).all()]
    purchase_ids = [r[0] for r in (await db.execute(
        select(models.PurchaseContract.id).where(models.PurchaseContract.status != CONTRACT_DRAFT)
    )).all()]
    visible_supply = {
        cid for cid in supply_ids
        if contract_is_visible(user.permissions or [], perms_map, ContractType.SUPPLY, cid, is_super_admin=is_super)
    }
    visible_purchase = {
        cid for cid in purchase_ids
        if contract_is_visible(user.permissions or [], perms_map, ContractType.PURCHASE, cid, is_super_admin=is_super)
    }

    supply_contracts = len(visible_supply)
    purchase_contracts = len(visible_purchase)

    # 明细（仅可见合同；0097：软删行不计入看板金额口径）
    s_items = (
        (await db.execute(select(models.SupplyItem).where(
            models.SupplyItem.contract_id.in_(visible_supply),
            models.SupplyItem.deleted_at.is_(None),
        ))).scalars().all()
        if visible_supply else []
    )
    p_items = (
        (await db.execute(select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id.in_(visible_purchase),
            models.PurchaseItem.deleted_at.is_(None),
        ))).scalars().all()
        if visible_purchase else []
    )

    # 金额合成全程 Decimal（ORM 列即 Decimal），规避 float 乘法误差 + HALF_EVEN 双重偏差
    supply_amount = sum(
        (it.planned_qty or 0) * (it.unit_price or 0) * (1 + (it.tax_rate or 0)) for it in s_items
    ) if s_items else 0
    purchase_amount = sum(
        (it.planned_qty or 0) * (it.unit_price or 0) * (1 + (it.tax_rate or 0)) for it in p_items
    ) if p_items else 0

    # v6：供需未匹配数字已下线 —— 匹配在下单 / 到货自动联动时解决，
    # 未关联供货单的手工采购单是合法形态（C4），不再被计为「待办异常」。
    payment_matches = 0
    if visible_supply or visible_purchase:
        # 资金匹配：两端任一可见即计入（SQL 层按可见合同过滤，避免全表拉取后在 Python 端聚合）
        conds = []
        if visible_supply:
            conds.append(models.SupplyCollection.contract_id.in_(visible_supply))
        if visible_purchase:
            conds.append(models.PurchasePayment.contract_id.in_(visible_purchase))
        if conds:
            payment_matches = (await db.scalar(
                select(func.count(models.PaymentMatch.id))
                .join(models.SupplyCollection, models.SupplyCollection.id == models.PaymentMatch.collection_id)
                .join(models.PurchasePayment, models.PurchasePayment.id == models.PaymentMatch.payment_id)
                .where(
                    or_(*conds),
                    # R-0242：任一端已作废的匹配不计入看板（作废时守卫已拒绝「有匹配的单」，
                    # 这里兜的是历史数据与并发窗口，不是主路径）
                    models.SupplyCollection.voided_at.is_(None),
                    models.PurchasePayment.voided_at.is_(None),
                )
            )) or 0
        else:
            payment_matches = 0

    # 收付款金额（仅可见合同）
    collections = (
        await db.scalar(
            select(func.coalesce(func.sum(models.SupplyCollection.amount), 0)).where(
                models.SupplyCollection.contract_id.in_(visible_supply),
                models.SupplyCollection.voided_at.is_(None),  # R-0239 V4：作废行不算数
            )
        )
        if visible_supply else 0
    )
    payments = (
        await db.scalar(
            select(func.coalesce(func.sum(models.PurchasePayment.amount), 0)).where(
                models.PurchasePayment.contract_id.in_(visible_purchase),
                models.PurchasePayment.voided_at.is_(None),  # R-0239 V4：作废行不算数
            )
        )
        if visible_purchase else 0
    )

    # 客户/供应商/物料（按可见合同关联）
    cust_ids = (
        (await db.scalars(select(models.SupplyContract.customer_id).where(models.SupplyContract.id.in_(visible_supply)))).all()
        if visible_supply else []
    )
    supp_ids = (
        (await db.scalars(select(models.PurchaseContract.supplier_id).where(models.PurchaseContract.id.in_(visible_purchase)))).all()
        if visible_purchase else []
    )
    mat_ids = set(it.material_id for it in s_items) | set(it.material_id for it in p_items)

    result = {
        "counts": {
            "supply_contracts": supply_contracts,
            "purchase_contracts": purchase_contracts,
            "customers": len(set(cust_ids)),
            "suppliers": len(set(supp_ids)),
            "materials": len(mat_ids),
            "payment_matches": payment_matches,
        },
        "amounts": {
            "supply_contract_total": r2(supply_amount or 0),
            "purchase_contract_total": r2(purchase_amount or 0),
            "collections_total": r2(collections or 0),
            "payments_total": r2(payments or 0),
            "gross_margin": r2((supply_amount or 0) - (purchase_amount or 0)),
        },
    }
    # P1-5：写入缓存（只读返回，FastAPI 仅序列化不修改；容量超限整体清空重建）
    if ck is not None:
        if len(_DASH_CACHE) >= _DASH_CACHE_MAX:
            _DASH_CACHE.clear()
        _DASH_CACHE[ck] = (time.monotonic(), result)
    return result
