"""仓库管理 API（2026-11-05 新增，板块级模块）。

口径（与 `app/models/warehouse.py` 模块头一致，改逻辑前必读）
--------------------------------------------------------------
- 库存粒度 = 仓库 + 物料，**库位可选**（`warehouses.location_enabled`）；
- 金额 = 移动加权平均；出库按当前加权单价计价，**清仓时剩余金额全额带走**（零库存=零金额）；
- 单据联动 = 一键入库（采购到货单 → 生成入库单，仓库侧独立过账）；
- 流程 = 标准档：调拨两步（发出 → 在途 → 接收）、盘点（初盘 → 复盘 → 审核调账）。

🔴 四条铁律
1. **库存只由过账动作变动**：`stock_moves`（append-only）与 `stock_balances` 必须同事务写；
   作废已过账单据 = 写反向流水冲销，**绝不删除流水**。
2. **并发控制**：过账前先用 `INSERT … ON CONFLICT DO NOTHING` 铺平库存行，
   再 `SELECT … FOR UPDATE` 逐行加锁 —— 否则两个并发过账会撞部分唯一索引（500）。
3. **金额全程 Decimal**：入参 float 一律经 `money._d` 还原；金额合成用 `_q2`（HALF_UP 2 位）、
   数量用 `_q4`、单价用 `_q6`。不要把 Decimal 与 float 直接相减（契约 §⑱ 坑 1）。
4. **路由顺序**：固定路径（`/stock/moves`、`/assets`）必须排在 `/{id}` 之前，
   本仓已两次踩过「`/{id}` 把固定路径吃掉」的坑。

权限
----
`warehouse:read` 查询 / `warehouse:write` 建单 / **`warehouse:post` 过账**（R-0261：制单与
过账分离）/ `warehouse:adjust` 盘点审核调账 / `warehouse:config` 仓库与库位档案维护。
"""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from fastapi import APIRouter, HTTPException
from sqlalchemy import delete as sa_delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import asset_service, models
from ..constants import ASSET_DELIVERED, ASSET_IN_STOCK, ASSET_SCRAPPED, DOC_DRAFT
# 出入库计价原语的**唯一实现**在 warehouse_movement：本文件以前各有一份等价副本
# （`_apply_out` / `_apply_out_supplier` / `_avg_cost` / `_apply_in`），改一处漏一处，
# 2026-11-08 统一为别名，调用点不变。
from ..warehouse_movement import (
    apply_in as _apply_in,
    apply_out_normal as _apply_out,
    apply_out_supplier as _apply_out_supplier,
    avg_cost as _avg_cost,
    contracts_of_source as _contracts_of_source,
)
from ..money import _d, r2, r4
from ..permissions import require_any, require_permission
router = APIRouter(prefix="/warehouse", tags=["仓库管理"])

_READ = require_permission("warehouse:read")
# 下拉候选专用：仓库档案的**非敏感字段**（id/名称/所有者/启用态）也服务于合同页的下单、
# 到货弹窗。若沿用 `warehouse:read`，只做合同的账号会被迫连带获得库存/流水/单据可见性
# （跨模块过度授权，见 2026-11-28 复核）。故 options 端点放开到三个读码任一即可，
# 但**只回档案最小集**（`WarehouseOptionRead` 不含地址/负责人/备注/库存合计）。
_READ_ANY = require_any("warehouse:read", "supply:read", "purchase:read")
_WRITE = require_permission("warehouse:write")
# R-0261（0118）：过账与制单分离 —— 草稿 → 库存变动必须另有 post 码，
# 单靠 write 只能建单/改草稿（内控：一人制单、另一人过账）。
_POST = require_permission("warehouse:post")
_ADJUST = require_permission("warehouse:adjust")
_CONFIG = require_permission("warehouse:config")

_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")
_ZERO = Decimal(0)

# 期初库存导入：单次行数上限（每行要铺平 + 加锁 + 写一条流水，超大文件会拖垮事务）。
MAX_IMPORT_ROWS = 5000

# LIKE / ILIKE 的统一转义符：用户输入里的 % / _ 必须转义，否则会放大结果集。
_LIKE_ESCAPE = "\\"


def escape_like(s) -> str:
    """转义 LIKE / ILIKE 通配符（配合 ``ilike(pattern, escape=_LIKE_ESCAPE)``）。

    用户输入里的 ``%`` / ``_`` / ``\\`` 一律按字面量匹配，不再放大结果集。
    """
    e = _LIKE_ESCAPE
    return str(s).replace(e, e + e).replace("%", e + "%").replace("_", e + "_")


def _assert_movement_type(value: Optional[str]) -> None:
    """移动类型合法性守卫：只允许 MOVEMENT_TYPES 声明的三种。"""
    if value and value not in models.MOVEMENT_TYPES:
        raise HTTPException(
            400, f"未知移动类型：{value}（允许 {'、'.join(models.MOVEMENT_TYPES)}）"
        )


_WAREHOUSE_TYPE_LABELS = (("main", "主仓"), ("project", "项目仓"), ("temp", "临时仓"))
_INBOUND_LABELS = (("purchase_in", "采购入库"), ("return_in", "退货入库"), ("other_in", "其他入库"))
# 销售出库 = **非合同销售**（2026-12-13）：合同交付必须走「供货合同 → 移交」，
# 否则供货移交量与计价会漏（详见 docs/contracts/warehouse-asset.md §10）。
_OUTBOUND_LABELS = (("project_out", "项目领用"), ("sale_out", "销售出库（非合同）"),
                     ("scrap_out", "报废出库"), ("other_out", "其他出库"))
_DOC_STATUS_LABELS = (("draft", "草稿"), ("posted", "已过账"), ("void", "已作废"))
_TRANSFER_STATUS_LABELS = (("draft", "草稿"), ("shipped", "在途"), ("received", "已接收"), ("void", "已作废"))
_STOCKTAKE_STATUS_LABELS = (
    ("draft", "草稿"), ("counting", "初盘中"), ("recheck", "待复盘"), ("posted", "已调账"), ("void", "已作废"),
)
_MOVE_BIZ_LABELS = {
    "init": "期初",
    "in_purchase": "采购入库", "in_return": "退货入库", "in_other": "其他入库", "in_sale": "客户入库",
    "out_purchase": "采购发出",
    "out_project": "项目领用", "out_sale": "销售出库", "out_scrap": "报废出库", "out_other": "其他出库",
    "transfer_out": "调拨发出", "transfer_in": "调拨接收", "transfer_void": "调拨作废回补",
    # 冲销行（作废单据的反向流水）：标签必须与「正向」区分，否则流水页看不出哪笔是冲销
    "inbound_void": "入库冲销", "outbound_void": "出库冲销",
    "stocktake_adjust": "盘点调整",
    # 套装组装（2026-11-07）：只在移交事务内出现，不参与"移交↔移动单"对账
    "out_assemble": "组装耗用", "in_assemble": "组装产出",
}


# ============================== 数值与时间 ==============================
def _q2(x) -> Decimal:
    """金额 → Decimal 2 位（HALF_UP，与 PG / 前端一致）。"""
    return _d(r2(x))


def _q4(x) -> Decimal:
    return _d(r4(x))


def _q6(x) -> Decimal:
    return _d(x).quantize(_Q6, rounding=ROUND_HALF_UP)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _assert_non_empty(items: Sequence, what: str = "明细") -> None:
    if not items:
        raise HTTPException(400, f"{what}不能为空")


# ============================== 通用取数 ==============================
async def _get_warehouse(db: AsyncSession, wid: int, *, must_active: bool = False) -> models.Warehouse:
    wh = await db.get(models.Warehouse, wid)
    if wh is None:
        raise HTTPException(404, "仓库不存在")
    if must_active and not wh.is_active:
        raise HTTPException(400, f"仓库「{wh.name}」已停用，不能继续作业")
    return wh


def _assert_self_warehouse(wh: models.Warehouse, action: str, *, allow_virtual: bool = True) -> None:
    """手工单据只能操作**自有仓**（R-0291 P3，PLAN §3.2）。

    客户仓/供应商仓是**收付台账**，由业务单据（移交 / 到货 / 退回）驱动：
    - 客户仓的货权已是客户的，我方不能替他出库；
    - 供应商仓的货权仍是供应商的，我方不能替他入库。
    放开这两条，等于在系统里替别人记账，且会让「客户收了多少 / 我采购了多少」失真。

    ⚠️ 校验放在 create / update / post **三处**：草稿期间改仓也要拦，否则可以
    先存草稿再改到外部仓，绕过创建时的检查。
    """
    # 先判「虚拟仓不参与盘点」：比笼统的「只能操作自有仓」更准确（盘点场景）。
    # 判据 = 非自有仓 **或** 标了 is_virtual —— 两者都可能出现（客户仓的 is_virtual
    # 标记并不总是置位，但 owner_type 一定不是 self），只看一个会漏。
    if not allow_virtual and (wh.owner_type != models.OWNER_SELF or wh.is_virtual):
        raise HTTPException(400, f"「{wh.name}」是虚拟仓，不参与盘点")
    if wh.owner_type != models.OWNER_SELF:
        raise HTTPException(
            400,
            f"{action}只能操作自有仓。「{wh.name}」属于客户/供应商，是收付台账，"
            "由移交/到货/退回等业务单据驱动，不能手工记账",
        )


async def _assert_not_last_party_warehouse(
    db: AsyncSession, *, owner_type: str, owner_id: Optional[int],
    wh_name: str, action: str,
) -> None:
    """客户/供应商名下**唯一**的仓不得停用或删除（2026-11-28）。

    为什么拦：合同侧的下单/到货/移交都要求对方有仓（客户仓 = 直供与移交的目的仓，
    供应商仓 = 采购发出量台账）。把最后一座仓停用/删掉，等于让该往来单位的所有合同
    在某个后续步骤突然无解，且错误发生在业务当下（下单/到货），而不是在"停用"这一刻。
    ⇒ 把校验前移到档案动作：要停用/删除，请先另建一个仓（实体仓或再建虚拟仓）。
    """
    if owner_type not in ("customer", "supplier") or not owner_id:
        return
    cond = (
        models.Warehouse.owner_customer_id == owner_id
        if owner_type == "customer"
        else models.Warehouse.owner_supplier_id == owner_id
    )
    count = await db.scalar(
        select(func.count()).select_from(models.Warehouse)
        .where(models.Warehouse.owner_type == owner_type, cond)
    ) or 0
    if count > 1:
        return
    party = await db.get(
        models.Customer if owner_type == "customer" else models.Supplier, int(owner_id))
    label = "客户" if owner_type == "customer" else "供应商"
    raise HTTPException(
        400,
        f"「{wh_name}」是{label}「{getattr(party, 'name', owner_id) if party else owner_id}」唯一的仓，"
        f"{action}后该{label}的合同将无法下单 / 到货 / 移交；"
        f"请先在「仓库管理」为其另建一个仓，再{action}这一个",
    )


async def _get_location(db: AsyncSession, lid: int) -> models.WarehouseLocation:
    loc = await db.get(models.WarehouseLocation, lid)
    if loc is None:
        raise HTTPException(404, "库位不存在")
    return loc


async def _name_map(db: AsyncSession, model, ids: Iterable[Optional[int]], attr: str = "name") -> Dict[int, str]:
    """批量取 id → 名称（列表页避免 N+1）。空集合直接返回，不发 SQL。"""
    clean = {int(i) for i in ids if i}
    if not clean:
        return {}
    rows = (await db.execute(select(model.id, getattr(model, attr)).where(model.id.in_(clean)))).all()
    return {int(i): (v or "") for i, v in rows}


async def _material_map(db: AsyncSession, ids: Iterable[Optional[int]]) -> Dict[int, models.Material]:
    clean = {int(i) for i in ids if i}
    if not clean:
        return {}
    rows = (await db.execute(select(models.Material).where(models.Material.id.in_(clean)))).scalars().all()
    return {int(m.id): m for m in rows}


async def _assert_location_scope(
    db: AsyncSession, wh: models.Warehouse, pairs: Iterable[Tuple[Optional[int], Optional[int]]]
) -> None:
    """校验库位用法：未启用库位的仓库不得填 location_id；已填的库位必须属于该仓且在启用状态。

    ``pairs`` = (warehouse_id, location_id) 序列 —— 调拨单两侧仓库不同，故按对传入。
    """
    loc_ids = {int(lid) for _wid, lid in pairs if lid}
    if not loc_ids:
        return
    rows = (await db.execute(
        select(models.WarehouseLocation).where(models.WarehouseLocation.id.in_(loc_ids))
    )).scalars().all()
    by_id = {int(loc.id): loc for loc in rows}
    for wid, lid in pairs:
        if lid is None:   # R-0320：`not lid` 对 int 0 也成立，mypy 收窄不到 None
            continue
        loc = by_id.get(int(lid or 0))
        if loc is None:
            raise HTTPException(404, f"库位 id={lid} 不存在")
        if int(loc.warehouse_id or 0) != int(wid or 0):
            raise HTTPException(400, f"库位「{loc.code}」不属于目标仓库，不能混用")
        if not loc.is_active:
            raise HTTPException(400, f"库位「{loc.code}」已停用")
    # 未启用库位的仓库：只要出现 location_id 就拒绝（避免"看不见的库位账"）
    wh_ids = {int(wid or 0) for wid, lid in pairs if lid}
    if wh_ids:
        whs = (await db.execute(select(models.Warehouse).where(models.Warehouse.id.in_(wh_ids)))).scalars().all()
        for w in whs:
            if not w.location_enabled:
                raise HTTPException(400, f"仓库「{w.name}」未启用库位管理，不能指定库位")


# ============================== 库存核心 ==============================
async def _owned_warehouse_ids(db: AsyncSession) -> List[int]:
    """自有仓 id（`owner_type='self'`）。

    ⚠️ 库存口径一律以自有为界：非自有仓（客户仓/供应商仓）的货**不是我方库存**，
    不进口径统计、不进成本、不触发低库存。漏一处就会把客户的货算成自己的。
    """
    return list((await db.execute(
        select(models.Warehouse.id).where(models.Warehouse.owner_type == models.OWNER_SELF)
    )).scalars().all())
async def _ensure_balance_rows(
    db: AsyncSession, warehouse_id: int, keys: Iterable[Tuple[int, Optional[int]]]
) -> None:
    """铺平库存行（幂等）。

    ⚠️ 必须用 `ON CONFLICT DO NOTHING`（不带 target）：
    库存余额的唯一性是**两条部分唯一索引**（有库位 / 无库位各一条），
    指定单列 target 在 `location_id IS NULL` 时匹配不上，会退化成 500。
    """
    for material_id, location_id in {(int(m), (int(l) if l else None)) for m, l in keys}:
        await db.execute(
            text(
                "INSERT INTO stock_balances "
                "(warehouse_id, location_id, material_id, qty, amount, updated_at) "
                "VALUES (:wid, :lid, :mid, 0, 0, now()) "
                "ON CONFLICT DO NOTHING"
            ),
            {"wid": warehouse_id, "lid": location_id, "mid": material_id},
        )


async def _lock_balance(
    db: AsyncSession, warehouse_id: int, material_id: int, location_id: Optional[int]
) -> models.StockBalance:
    stmt = select(models.StockBalance).where(
        models.StockBalance.warehouse_id == warehouse_id,
        models.StockBalance.material_id == material_id,
    )
    if location_id is None:
        stmt = stmt.where(models.StockBalance.location_id.is_(None))
    else:
        stmt = stmt.where(models.StockBalance.location_id == location_id)
    bal = (await db.execute(stmt.with_for_update())).scalar_one_or_none()
    if bal is None:
        # `_ensure_balance_rows` 已铺过，正常不会走到；留兜底避免静默 NPE
        #   报错带参数：只有「请重试」时根本查不出是哪个仓/物料/库位（2026-12-03 踩过）
        raise HTTPException(
            500,
            f"库存行初始化失败：warehouse_id={warehouse_id} material_id={material_id} "
            f"location_id={location_id}（ensure_balance_rows 之后仍取不到）",
        )
    return bal


def _recalc_totals(order, items) -> None:
    """单据头合计的**唯一写入点**（明细增删改之后 / 过账时调用）。

    ⚠️ 不要在端点里另写 ``total += ...``：0106 曾有 8 + 4 处分散累加，
    任一处漏调就是「明细改了、列表合计没变」，而且不报错、只能靠人肉对账发现。
    """
    order.total_qty = _q4(sum((_d(i.qty) for i in items), _ZERO))
    order.total_amount = _q2(sum((_d(i.amount) for i in items), _ZERO))


async def _write_move(
    db: AsyncSession,
    *,
    warehouse_id: int,
    location_id: Optional[int],
    material_id: int,
    biz_type: str,
    qty_delta: Decimal,
    amount_delta: Decimal,
    unit_cost: Decimal,
    balance_qty: Decimal,
    balance_amount: Decimal,
    user_id: Optional[int],
    doc_type: Optional[str] = None,
    doc_id: Optional[int] = None,
    doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None,
    source_type: Optional[str] = None,
    source_id: Optional[int] = None,
    source_no: Optional[str] = None,
    remark: Optional[str] = None,
) -> models.StockMove:
    # R-0291 P2：来源派生 —— movement 一律业务单据驱动（auto）；入库/出库单是人工建单（manual）；
    #   期初与盘点调整属 system。显式写，不依赖 server_default（那只是历史回填用的）。
    entry_origin = (
        "auto" if doc_type in ("movement", "transfer")
        else "system" if doc_type in ("init_import", "stocktake")
        else "manual"
    )
    # R-0291 P3（L1）：两步调拨也由业务单据驱动，流水要带合同维度。
    #   路由层的 _write_move 没有 movement 对象（只有 doc_type/doc_id），按 doc_id 反查再派生。
    pc = sc = None
    if doc_type == "transfer" and doc_id:
        _mv = await db.get(models.WhTransferOrder, int(doc_id))
        if _mv is not None:
            pc, sc = await _contracts_of_source(db, _mv)
    mv = models.StockMove(
        warehouse_id=warehouse_id, location_id=location_id, material_id=material_id,
        biz_type=biz_type, qty_delta=qty_delta, amount_delta=amount_delta, unit_cost=unit_cost,
        balance_qty=balance_qty, balance_amount=balance_amount,
        doc_type=doc_type, doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id,
        source_type=source_type, source_id=source_id, source_no=source_no,
        operator_id=user_id, remark=remark, entry_origin=entry_origin,
        purchase_contract_id=pc, supply_contract_id=sc,
    )
    db.add(mv)
    await db.flush()
    return mv


# ============================== 单据公共 ==============================

async def _supplier_default_warehouse(db: AsyncSession, supplier_id: int) -> models.Warehouse:
    """取该供应商的虚拟仓（余额 = 该供应商对我的累计销售额，负数）。

    与客户仓同构：建档时由 parties 自动生成；取不到说明档案是绕过接口造的 ⇒ 400 指路。
    """
    rows = (await db.execute(
        select(models.Warehouse)
        .where(models.Warehouse.owner_supplier_id == supplier_id,
               models.Warehouse.owner_type == "supplier")
        .order_by(models.Warehouse.is_default.desc(), models.Warehouse.id)
        .limit(1)
    )).scalars().all()
    if not rows:
        raise HTTPException(
            400,
            "该供应商还没有供应商仓：请到客户/供应商档案里重新保存一次以生成虚拟仓",
        )
    return rows[0]


async def _assert_outbound_customer(db: AsyncSession, wh: models.Warehouse,
                                    to_customer_id: Optional[int]) -> None:
    """出库单「客户」字段的规则校验。

    A1：**客户仓出库必须留空** —— 客户已由 `warehouses.owner_customer_id` 确定，
    单据上再填一遍就是同一事实存两份，改仓归属或改单据会让两处给出不同答案。
    自有仓卖给/送给客户时才填，且必须是存在的客户。
    """
    if not to_customer_id:
        return
    if wh.owner_type != models.OWNER_SELF:
        raise HTTPException(
            400,
            "该仓库属于客户/供应商，客户已由仓库所有者确定；"
            "出库单不要再选客户（否则同一客户会存在两处、可能互相矛盾）",
        )
    if await db.get(models.Customer, to_customer_id) is None:
        raise HTTPException(404, "客户不存在")


async def _customer_default_warehouse(db: AsyncSession, customer_id: int) -> models.Warehouse:
    """取该客户的**默认客户仓**（R-0263：自有仓直发客户时，货权要落到这里）。

    客户建档时会自动生成一个虚拟仓（`parties._ensure_virtual_warehouse`），迁移也回填过；
    仍取不到说明档案是绕过接口造的 ⇒ 400 指路，而不是静默丢掉货权。
    """
    rows = (await db.execute(
        select(models.Warehouse)
        .where(models.Warehouse.owner_customer_id == customer_id,
               models.Warehouse.owner_type == "customer")
        .order_by(models.Warehouse.is_default.desc(), models.Warehouse.id)
        .limit(1)
    )).scalars().all()
    if not rows:
        raise HTTPException(
            400,
            "该客户还没有客户仓，货权无处可落：请先在「仓库设置」为客户建一个仓"
            "（所有者类型选「客户」），或到客户档案里重新保存一次以生成虚拟仓",
        )
    return rows[0]


def _assert_doc_follows_source(doc, label: str) -> None:
    """自动生成的**草稿**仓库单据不能单独作废 / 删除：它的生命周期跟随源单。

    2026-11-06 收口「补生成」入口后，若允许单独抹掉这张单，源单就会变成
    「有业务、无单据」且没有恢复入口。正确路径有两条：
      - 内容有误（含仓选错）→ 直接编辑本单（草稿可改仓与数量）；
      - 整笔不要 → 作废源单，本单会随源单自动作废（`void_draft_live_doc`）。
    已过账 / 已发出 的不受此限：作废是反向冲销的账务动作，必须允许。
    """
    if getattr(doc, "source_id", None) and getattr(doc, "status", None) == DOC_DRAFT:
        raise HTTPException(
            400,
            f"该{label}由业务单据 {doc.source_no or ''} 自动生成，不能单独作废或删除："
            f"内容有误请直接编辑本单（草稿可改仓与数量）；整笔不要请作废对应业务单据，本单会随之作废",
        )

async def _get_inbound(db: AsyncSession, oid: int) -> models.WhInboundOrder:
    o = await db.get(models.WhInboundOrder, oid)
    if o is None:
        raise HTTPException(404, "入库单不存在")
    return o


async def _get_outbound(db: AsyncSession, oid: int) -> models.WhOutboundOrder:
    o = await db.get(models.WhOutboundOrder, oid)
    if o is None:
        raise HTTPException(404, "出库单不存在")
    return o


async def _get_transfer(db: AsyncSession, tid: int) -> models.WhTransferOrder:
    o = await db.get(models.WhTransferOrder, tid)
    if o is None:
        raise HTTPException(404, "调拨单不存在")
    return o


async def _get_stocktake(db: AsyncSession, sid: int) -> models.WhStocktakeOrder:
    o = await db.get(models.WhStocktakeOrder, sid)
    if o is None:
        raise HTTPException(404, "盘点单不存在")
    return o


async def _assert_materials(db: AsyncSession, ids: Iterable[int]) -> Dict[int, models.Material]:
    clean = {int(i) for i in ids}
    rows = (await db.execute(select(models.Material).where(models.Material.id.in_(clean)))).scalars().all()
    by_id = {int(m.id): m for m in rows}
    missing = clean - set(by_id)
    if missing:
        raise HTTPException(400, f"物料不存在：id={sorted(missing)[:5]}")
    inactive = [m.name for m in by_id.values() if not m.is_active]
    if inactive:
        raise HTTPException(400, f"物料已停用，不能继续作业：{'、'.join(inactive[:5])}")
    return by_id


# ============================== 对账 ==============================
async def _validate_asset_picks(
    db: AsyncSession, *, warehouse_id: int, material_id: int, qty: Decimal,
    asset_ids: Optional[list[int]], doc_label: str,
) -> list[models.InventoryAsset]:
    """校验出库单某行选的件：属于该仓、状态可出、物料一致、数量吻合。

    R-0291 P3-B：一物一码物料**必须**逐件指定——数量记账只对耗材成立，
    设备发哪台必须留痕（否则售后问「那台去哪了」答不出来）。
    """
    material = await db.get(models.Material, int(material_id))
    if material is None:
        raise HTTPException(404, f"物料不存在：{material_id}")
    serial = (material.tracking_mode or "quantity") == "serial"
    ids = [int(i) for i in (asset_ids or [])]
    if not serial:
        if ids:
            raise HTTPException(400, "数量记账的物料不需要指定具体件（该物资不是一物一码）")
        return []
    n = int(_d(qty))
    if _d(qty) != n:
        raise HTTPException(400, f"一物一码物料的数量必须为整数（当前 {qty}）")
    if len(ids) != n:
        raise HTTPException(
            400,
            f"{doc_label}：物资「{material.name}」数量为 {n}，但只选了 {len(ids)} 件；"
            "一物一码物料必须逐件扫码/选择",
        )
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "同一件资产被重复选择")
    rows = (await db.execute(
        select(models.InventoryAsset).where(models.InventoryAsset.id.in_(ids))
    )).scalars().all()
    if len(rows) != len(ids):
        raise HTTPException(404, "选择的资产中有不存在的件")
    by_id = {int(a.id): a for a in rows}
    for aid in ids:
        a = by_id[aid]
        if int(a.material_id) != int(material_id):
            raise HTTPException(400, f"资产 {a.asset_code} 不属于该物料，不能挂到本行")
        if a.status != ASSET_IN_STOCK:
            raise HTTPException(400, f"资产 {a.asset_code} 当前状态为 {a.status}，不能出库")
        if a.warehouse_id is None or int(a.warehouse_id) != int(warehouse_id):
            raise HTTPException(400, f"资产 {a.asset_code} 不在本仓，不能从该仓出库")
    return [by_id[i] for i in ids]


async def _sync_doc_assets(
    db: AsyncSession, *, doc_type: str, doc_id: int,
    pairs: list[tuple[int, Optional[int], int]],
) -> None:
    """覆盖式同步单据↔资产关联（草稿可反复改，以最后一次为准）。"""
    await db.execute(sa_delete(models.WhDocAsset).where(
        models.WhDocAsset.doc_type == doc_type,
        models.WhDocAsset.doc_id == int(doc_id),
    ))
    for item_id, asset_id, _unused in pairs:
        if asset_id is None:   # R-0320：无资产关联的行不该建 WhDocAsset（int(None) 会 500）
            continue
        db.add(models.WhDocAsset(
            doc_type=doc_type, doc_id=int(doc_id), doc_item_id=item_id,
            asset_id=int(asset_id), role="deliver",
        ))
    await db.flush()


async def _apply_outbound_asset_states(
    db: AsyncSession, order: models.WhOutboundOrder,
    items: "Sequence[models.WhOutboundItem]", user_id: int,
) -> None:
    """出库过账时推进一物一码资产状态（R-0291 P3-B）。

    映射（PLAN §7.2）：
      sale_out    → delivered + customer_id + 客户仓
      project_out → delivered + project_node_id + 合同/客户快照（不进仓）
      scrap_out   → scrapped（保留最后位置）
      other_out   → delivered（无客户无项目）
    """
    mats = {int(m.id): m for m in (await db.execute(
        select(models.Material).where(
            models.Material.id.in_({int(i.material_id) for i in items}))
    )).scalars().all()}
    node = await db.get(models.ProjectNode, int(order.project_node_id)) if order.project_node_id else None
    contract = (await db.get(models.SupplyContract, int(node.contract_id))
                if node is not None and node.contract_id else None)
    cwh_id = None
    if order.biz_type == "sale_out" and order.to_customer_id:
        cwh = await _customer_default_warehouse(db, int(order.to_customer_id))
        cwh_id = int(cwh.id)

    for it in items:
        m = mats.get(int(it.material_id))
        if m is None or (m.tracking_mode or "quantity") != "serial":
            continue
        picked = (await db.execute(
            select(models.InventoryAsset)
            .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
            .where(
                models.WhDocAsset.doc_type == "outbound",
                models.WhDocAsset.doc_id == order.id,
                models.WhDocAsset.doc_item_id == it.id,
            )
        )).scalars().all()
        n = int(_d(it.qty))
        if len(picked) != n:
            raise HTTPException(
                400,
                f"物资「{m.name}」数量 {n}，但只关联了 {len(picked)} 件；"
                "一物一码物料必须逐件指定",
            )
        for a in picked:
            if a.status != ASSET_IN_STOCK:
                raise HTTPException(409, f"资产 {a.asset_code} 当前状态为 {a.status}，不能出库")
            if a.warehouse_id is None or int(a.warehouse_id) != int(order.warehouse_id):
                raise HTTPException(409, f"资产 {a.asset_code} 不在本仓，不能过账")
            # v7 不变量：已绑合同的码必须有供货到货记录（历史“绑而无到货”在出库/领用前拦住）
            await asset_service.assert_asset_has_supply_arrival(db, a)
            a.outbound_doc_type = "outbound"
            a.outbound_doc_id = int(order.id)
            a.outbound_at = _now()
            # ⚠️ 状态必须用 `constants.ASSET_*` 而非字面量：字面量与 `ASSET_STATUSES`
            #    是两个真源，改名/加状态时不会有任何东西报错（2026-12-12 收敛）。
            if order.biz_type == "scrap_out":
                a.status = ASSET_SCRAPPED
            else:
                a.status = ASSET_DELIVERED
                if order.biz_type == "sale_out":
                    a.customer_id = order.to_customer_id
                    a.warehouse_id = cwh_id
                elif order.biz_type == "project_out":
                    a.project_node_id = order.project_node_id
                    if node is not None:
                        # 无合同项目（内部研发/改造/维保）只落项目节点：客户与合同快照留空，
                        # 这是事实而非缺数据（2026-12-13 解耦）。
                        a.contract_id = node.contract_id
                        a.customer_id = contract.customer_id if contract else None
                    a.warehouse_id = None
                else:
                    a.warehouse_id = None


# 🔴 子路由聚合在 `app/main.py`（2026-12-06 导入环修复）。
#    本文件是 13 个 wh_* 子模块的**共享 helper 层**；底部 include 子模块会与
#    「子模块顶部取本文件 helper」构成环。聚合改由 `main.py` 直接做（补
#    prefix="/warehouse" + 本文件原有 tags），本文件**别再在底部 include**。
#    `_transfer_read` 也不再从 wh_transfer 再导出：唯二消费方（warehouse_transfer.py）
#    直接 import 定义处。
