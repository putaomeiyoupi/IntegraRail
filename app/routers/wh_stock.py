"""仓库 · 库存查询与期初导入（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

import io
import logging
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from openpyxl import load_workbook
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from .. import warehouse_bom as bom
from ..database import get_db
from ..deps import get_current_user
from ..export_xlsx import (
    build_stock_balances_xlsx, build_stock_import_template_xlsx, build_stock_moves_xlsx,
    xlsx_response,
)
from ..helpers import paginate_rows, read_import_excel, read_import_excel
from ..money import _d
from ..permissions import require_any
from ..warehouse_movement import avg_cost as _avg_cost
from .. import inventory_ledger as ledger
from ..inventory_actions import stock_adjust
from .warehouse import (
    MAX_IMPORT_ROWS, _LIKE_ESCAPE, _MOVE_BIZ_LABELS, _POST, _Q4, _READ, _ZERO,
    _ensure_balance_rows, _get_warehouse, _lock_balance, _name_map,
    _owned_warehouse_ids, _q2, _q4, _q6, escape_like,
)

router = APIRouter()


# ============================== 库存查询 ==============================
def _stock_stmt(
    *,
    warehouse_id: Optional[int] = None,
    material_id: Optional[int] = None,
    q: Optional[str] = None,
    only_nonzero: bool = True,
    include_external: bool = False,
    location_id: Optional[int] = None,
):
    """库存总览的**唯一**取数语句（列表页与导出共用）。"""
    stmt = (
        select(models.StockBalance, models.Warehouse.name, models.Warehouse.code,
               models.WarehouseLocation.code, models.Material,
               models.Warehouse.owner_type, models.Warehouse.owner_name, models.Warehouse.is_virtual)
        .join(models.Warehouse, models.Warehouse.id == models.StockBalance.warehouse_id)
        .join(models.Material, models.Material.id == models.StockBalance.material_id)
        .outerjoin(models.WarehouseLocation, models.WarehouseLocation.id == models.StockBalance.location_id)
        .order_by(models.Warehouse.sort_order, models.Warehouse.id, models.Material.code)
    )
    if warehouse_id:
        stmt = stmt.where(models.StockBalance.warehouse_id == warehouse_id)
    elif not include_external:
        # 0108：默认只列自有仓 —— 否则客户仓的货会混进「我方库存」
        stmt = stmt.where(models.Warehouse.owner_type == models.OWNER_SELF)
    if material_id:
        stmt = stmt.where(models.StockBalance.material_id == material_id)
    if location_id:
        stmt = stmt.where(models.StockBalance.location_id == location_id)
    if only_nonzero:
        # 2026-12-28（走查 M-15）：待检量也是实物库存（只是不可用）——「仅看有库存」要带上它
        stmt = stmt.where(or_(
            models.StockBalance.qty != 0, models.StockBalance.pending_qty != 0,
        ))
    if q and q.strip():
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(
            models.Material.code.ilike(kw, escape=_LIKE_ESCAPE), models.Material.name.ilike(kw, escape=_LIKE_ESCAPE), models.Material.spec.ilike(kw, escape=_LIKE_ESCAPE),
        ))
    # B5-24 方案 C′：一物一码库存真源是 inventory_assets（不再维护数量余额），
    # 余额侧查询排除 serial，由 `_stock_rows` 用资产台账派生行合并。
    stmt = stmt.where(or_(models.Material.tracking_mode.is_(None),
                          models.Material.tracking_mode != "serial"))
    return stmt


async def _stock_rows(
    db: AsyncSession, *,
    warehouse_id: Optional[int] = None, material_id: Optional[int] = None,
    q: Optional[str] = None, only_nonzero: bool = True,
    include_external: bool = False, location_id: Optional[int] = None,
) -> list[tuple]:
    """库存总览的合并行（数量物料读余额 + 一物一码读资产台账，按仓序/物料码排序）。

    返回元组形状与 `_stock_stmt` 的 select 完全一致：
    ``(bal, wh_name, wh_code, loc_code, Material, owner_type, owner_name, is_virtual)``；
    一物一码行的 `bal` 是 `ledger.DerivedBalance`（同形只读视图）。
    """
    rows = list((await db.execute(_stock_stmt(
        warehouse_id=warehouse_id, material_id=material_id, q=q,
        only_nonzero=only_nonzero, include_external=include_external, location_id=location_id,
    ))).all())
    serial = await ledger.serial_stock_rows(
        db, warehouse_id=warehouse_id, material_id=material_id, location_id=location_id,
        q=q, include_external=include_external,
    )
    sort_ids = {int(r[0].warehouse_id) for r in rows} | {r["warehouse_id"] for r in serial}
    sort_map: dict[int, int] = {}
    if sort_ids:
        sort_map = {int(i): int(so or 0) for i, so in (await db.execute(
            select(models.Warehouse.id, models.Warehouse.sort_order)
            .where(models.Warehouse.id.in_(sort_ids))
        )).all()}
    merged: list[tuple] = list(rows)
    for r in serial:
        if not only_nonzero and r["qty"] == 0:
            continue
        bal = ledger.DerivedBalance(
            id=0, warehouse_id=r["warehouse_id"], location_id=r["location_id"],
            material_id=r["material_id"], qty=r["qty"], amount=r["amount"],
            updated_at=r["updated_at"],
        )
        merged.append((bal, r["wh_name"], r["wh_code"], r["loc_code"], r["material"],
                       r["owner_type"], r["owner_name"], r["is_virtual"]))
    merged.sort(key=lambda t: (sort_map.get(int(t[0].warehouse_id), 0),
                               int(t[0].warehouse_id), t[4].code or ""))
    return merged


@router.get("/stock", response_model=List[schemas.StockBalanceRead], dependencies=[Depends(_READ)])
async def list_stock(
    response: Response,
    warehouse_id: Optional[int] = Query(None),
    material_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None, description="物料编码/名称/规格模糊"),
    only_nonzero: bool = Query(True, description="仅显示有库存的行（默认 true）"),
    include_external: bool = Query(False, description="含非自有仓（客户仓/供应商仓）；默认只看自有"),
    location_id: Optional[int] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    # ⚠️ 多列 select 不能用 helpers.paginate（它走 .scalars()，会把行压成单列 ⇒ 解包 TypeError）
    # ⇒ 先取全量再交给 paginate_rows（内存版，不做 scalars，X-Total-Count 由它写）
    all_rows = await _stock_rows(
        db, warehouse_id=warehouse_id, material_id=material_id, q=q,
        only_nonzero=only_nonzero, include_external=include_external, location_id=location_id,
    )
    rows = paginate_rows(all_rows, response=response, limit=limit, offset=offset,
                         capacity_name="stock_balances")
    out = []
    for bal, wh_name, wh_code, loc_code, mat, owner_type, owner_name, is_virtual in rows:
        out.append(schemas.StockBalanceRead(
            id=bal.id, warehouse_id=bal.warehouse_id, warehouse_code=wh_code, warehouse_name=wh_name,
            location_id=bal.location_id, location_code=loc_code,
            material_id=bal.material_id, material_code=mat.code, material_name=mat.name,
            unit=mat.unit, spec=mat.spec,
            tracking_mode=(getattr(mat, "tracking_mode", None) or "quantity"),
            qty=float(_d(bal.qty)), amount=float(_d(bal.amount)), avg_cost=float(_avg_cost(bal)),
            pending_qty=float(_d(getattr(bal, "pending_qty", 0) or 0)),
            pending_amount=float(_d(getattr(bal, "pending_amount", 0) or 0)),
            owner_type=owner_type, owner_name=owner_name, is_virtual=bool(is_virtual),
            updated_at=bal.updated_at,
        ))
    return out


@router.get("/stock/reservations", response_model=List[schemas.StockReservationRead],
            dependencies=[Depends(_READ)])
async def list_stock_reservations(
    material_id: Optional[int] = Query(None),
    warehouse_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """v7 P3：库存预留查询（数量物料；一物一码看码绑定）。"""
    stmt = select(models.StockReservation).order_by(models.StockReservation.id.desc()).limit(limit)
    if material_id:
        stmt = stmt.where(models.StockReservation.material_id == int(material_id))
    if warehouse_id:
        stmt = stmt.where(models.StockReservation.warehouse_id == int(warehouse_id))
    if status:
        stmt = stmt.where(models.StockReservation.status == status)
    return (await db.execute(stmt)).scalars().all()


@router.get("/stock/export", dependencies=[Depends(_READ)])
async def export_stock(
    warehouse_id: Optional[int] = Query(None),
    material_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None),
    only_nonzero: bool = Query(True),
    include_external: bool = Query(False),
    location_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """库存总览导出 xlsx（筛选口径与列表页**同一个** ``_stock_stmt``）。"""
    rows = await _stock_rows(
        db, warehouse_id=warehouse_id, material_id=material_id, q=q,
        only_nonzero=only_nonzero, include_external=include_external, location_id=location_id,
    )
    data = await run_in_threadpool(build_stock_balances_xlsx, rows)
    return xlsx_response(data, "stock_balances.xlsx")


# ------------------------- 期初库存 Excel 导入（R-0260） -------------------------
# 列头（归一化后精确匹配）。**物资编码是唯一匹配依据** —— 期初建账错配比不导更危险，
# 故刻意不做名称/规格模糊匹配（与采购明细导入的宽松匹配口径不同，理由写进模板说明）。
_STOCK_IMPORT_COLS = {
    "wh_code": ["仓库编码", "仓库代码", "warehouse_code"],
    "wh_name": ["仓库名称", "仓库", "warehouse_name"],
    "loc_code": ["库位编码", "库位代码", "库位", "location_code"],
    "mat_code": ["物资编码", "物料编码", "编码", "material_code", "code"],
    "qty": ["数量", "结存数量", "qty"],
    "amount": ["金额", "结存金额", "amount"],
    "remark": ["备注", "remark"],
}


def _imp_norm(h) -> str:
    return str(h or "").strip().replace(" ", "").lower()


def _imp_col(header: list, aliases: list) -> int:
    norm = [_imp_norm(h) for h in header]
    for a in aliases:
        if _imp_norm(a) in norm:
            return norm.index(_imp_norm(a))
    return -1


def _imp_cell(row, idx: int):
    if idx < 0 or idx >= len(row):
        return None
    v = row[idx]
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


@router.get("/stock/import-template", dependencies=[Depends(_READ)])
async def download_stock_import_template(db: AsyncSession = Depends(get_db)):
    """下载期初库存导入模板（含填写说明 + 现有仓库/物资清单）。"""
    whs = (await db.execute(
        select(models.Warehouse).order_by(models.Warehouse.code)
    )).scalars().all()
    mats = (await db.execute(
        select(models.Material).order_by(models.Material.code)
    )).scalars().all()
    data = await run_in_threadpool(build_stock_import_template_xlsx, whs, mats)
    return xlsx_response(data, "stock_import_template.xlsx")


@router.post("/stock/import", dependencies=[Depends(_POST)])
async def import_stock(
    file_obj: UploadFile = File(..., alias="file"),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """期初库存导入（**目标结存数**，非增量 ⇒ 重复导入不叠加）。

    口径
    ----
    - 每行给的是「该仓 + 该库位 + 该物资**应该有多少**」；
      导入时与当前余额比较，只把差额写成一条 ``biz_type='init'`` 的流水
      ⇒ 同一份表重复导入，差额为 0，**不产生任何流水**（幂等）；
    - 若目标数低于当前数，差额为负 → 同样写一条负向期初流水（相当于冲回，仍可追溯）；
    - 金额留空按 0 计；写流水时 ``unit_cost = 差额金额 / 差额数量``，数量为 0 时取 0；
    - 返回 ``created / unchanged / unmatched / failed`` 四类计数与明细，
      **未匹配清单**（仓库或物资编码不存在）与**行级失败**（缺列、数量非法、库位不存在）分开报，
      与采购明细导入「未匹配清单」同一范式。

    ⚠️ 只按**编码**精确匹配（去空白、忽略大小写）：期初建账不允许"猜"物料。
    """
    content = await read_import_excel(file_obj)
    try:
        wb = await run_in_threadpool(load_workbook, io.BytesIO(content), data_only=True)
    except Exception:
        raise HTTPException(400, "无法解析 Excel 文件，请上传 .xlsx 格式")
    ws = wb.active
    if ws is None:
        raise HTTPException(400, "Excel 文件无工作表")
    rows = await run_in_threadpool(list, ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(400, "Excel 文件为空")
    if len(rows) - 1 > MAX_IMPORT_ROWS:
        raise HTTPException(
            400, f"导入数据行 {len(rows) - 1} 行超过上限 {MAX_IMPORT_ROWS} 行，请拆分文件后分批导入"
        )
    header = list(rows[0])
    idx = {k: _imp_col(header, v) for k, v in _STOCK_IMPORT_COLS.items()}
    for need in ("wh_code", "mat_code", "qty"):
        if idx[need] < 0:
            raise HTTPException(
                400,
                "模板缺少必需列：" + {"wh_code": "仓库编码", "mat_code": "物资编码", "qty": "数量"}[need]
                + "（请用「下载模板」拿到的表头，不要改列名）",
            )

    # 一次性把仓库 / 物资 / 库位读进内存（编码量级 <= 数千，避免逐行查库）。
    # C1/M7：期初建账只允许写「启用中的自有仓 + 启用中的物资」；
    # 非自有仓 / 停用仓 / 停用物资都不进可写映射，命中时按原因单独提示。
    wh_all = (await db.execute(select(models.Warehouse))).scalars().all()
    wh_by_code = {
        str(w.code).strip().lower(): w for w in wh_all
        if w.owner_type == models.OWNER_SELF and w.is_active
    }
    wh_all_codes = {str(w.code).strip().lower() for w in wh_all}
    # B5-31：只收启用中的库位（停用库位不得再被期初建账命中）
    loc_rows = (await db.execute(select(models.WarehouseLocation))).scalars().all()
    loc_by_key = {(int(loc.warehouse_id), str(loc.code).strip().lower()): loc
                  for loc in loc_rows if loc.is_active}
    loc_all_keys = {(int(loc.warehouse_id), str(loc.code).strip().lower()) for loc in loc_rows}
    mat_all = (await db.execute(select(models.Material))).scalars().all()
    mat_by_code = {str(m.code).strip().lower(): m for m in mat_all if m.is_active}
    mat_all_codes = {str(m.code).strip().lower() for m in mat_all}

    created, unchanged = 0, 0
    unmatched: list[dict] = []
    failed: list[dict] = []
    seen: set[tuple] = set()   # 同表内重复行：后一行覆盖前一行会静默改数 ⇒ 直接判失败
    net_qty_delta, net_amt_delta = _ZERO, _ZERO   # 操作审计：导入前后净差额

    for i, row in enumerate(rows[1:], start=2):   # 表头 = 第 1 行
        wh_code = _imp_cell(row, idx["wh_code"])
        mat_code = _imp_cell(row, idx["mat_code"])
        qty_raw = _imp_cell(row, idx["qty"])
        if not any((wh_code, mat_code, qty_raw)):
            continue                                # 整行空：静默跳过（Excel 常见尾行）
        if not wh_code or not mat_code or not qty_raw:
            failed.append({"row": i, "reason": "仓库编码 / 物资编码 / 数量 均为必填",
                           "warehouse_code": wh_code, "material_code": mat_code})
            continue
        wh_key = wh_code.strip().lower()
        wh = wh_by_code.get(wh_key)
        if wh is None:
            reason = ("仓库编码不存在" if wh_key not in wh_all_codes
                      else "仓库非自有仓或已停用：期初导入只允许启用中的自有仓")
            unmatched.append({"row": i, "reason": reason, "warehouse_code": wh_code,
                              "material_code": mat_code})
            continue
        mat_key = mat_code.strip().lower()
        mat = mat_by_code.get(mat_key)
        if mat is None:
            reason = ("物资编码不存在" if mat_key not in mat_all_codes
                      else "物资已停用：期初导入只允许启用中的物资")
            unmatched.append({"row": i, "reason": reason, "warehouse_code": wh_code,
                              "material_code": mat_code})
            continue
        # R-0291 P3：一物一码物料不能按期初数量导入 —— 那会得到「有余额、无资产码」的死状态。
        if (mat.tracking_mode or "quantity") == "serial":
            failed.append({
                "row": i,
                "reason": "该物资是「一物一码」，不能按期初数量导入；请走入库建码，或先改为「数量记账」",
                "warehouse_code": wh_code, "material_code": mat_code,
            })
            continue
        loc_code = _imp_cell(row, idx["loc_code"])
        loc = None
        if loc_code:
            loc_key = (int(wh.id), loc_code.strip().lower())
            loc = loc_by_key.get(loc_key)
            if loc is None:
                reason = ("该库位已停用：期初导入只允许启用中的库位" if loc_key in loc_all_keys
                          else f"该仓下没有库位编码「{loc_code}」")
                failed.append({"row": i, "reason": reason,
                               "warehouse_code": wh_code, "material_code": mat_code})
                continue
            if not wh.location_enabled:
                failed.append({"row": i, "reason": "该仓未启用库位管理，不能填库位编码",
                               "warehouse_code": wh_code, "material_code": mat_code})
                continue
        elif wh.location_enabled:
            failed.append({"row": i, "reason": "该仓启用了库位管理：库位编码必填",
                           "warehouse_code": wh_code, "material_code": mat_code})
            continue
        key = (int(wh.id), int(mat.id), int(loc.id) if loc else None)
        if key in seen:
            failed.append({"row": i, "reason": "同一张表里重复出现（同仓/同库位/同物资）",
                           "warehouse_code": wh_code, "material_code": mat_code})
            continue
        try:
            target_qty = _q4(Decimal(qty_raw))
            amt_raw = _imp_cell(row, idx["amount"])
            target_amt = _q2(Decimal(amt_raw)) if amt_raw else _ZERO
        except Exception:
            failed.append({"row": i, "reason": "数量 / 金额不是合法数字",
                           "warehouse_code": wh_code, "material_code": mat_code})
            continue
        if target_qty < 0 or target_amt < 0:
            failed.append({"row": i, "reason": "数量 / 金额不能为负数（盘亏请走盘点单）",
                           "warehouse_code": wh_code, "material_code": mat_code})
            continue
        # H6：零库存必须零金额（清仓全额带走口径），否则对账 ③ 报差异
        if target_qty == 0:
            target_amt = _ZERO
        # M6：所有数值/非负校验通过后再占用去重键，失败行不得挡住后续同键合法行
        seen.add(key)

        loc_id = int(loc.id) if loc else None
        await _ensure_balance_rows(db, int(wh.id), [(int(mat.id), loc_id)])
        bal = await _lock_balance(db, int(wh.id), int(mat.id), loc_id)
        cur_qty, cur_amt = _q4(_d(bal.qty)), _q2(_d(bal.amount))
        dq, da = _q4(target_qty - cur_qty), _q2(target_amt - cur_amt)
        if dq == 0 and da == 0:
            unchanged += 1
            continue
        # 期初导入 = 按差额走统一入库/出库动作（正差入库、负差出库、零数量只调金额）
        await stock_adjust(
            db, warehouse=wh, location_id=loc_id, material_id=int(mat.id),
            qty_delta=dq, amount_delta=da, biz_type="init", doc_type="init_import",
            doc_id=None, user_id=user.id, unit_cost=_q6(da / dq) if dq else _ZERO,
            remark=(_imp_cell(row, idx["remark"]) or "") + f"（期初导入 第{i}行）",
        )
        net_qty_delta += dq
        net_amt_delta += da
        created += 1

    await db.commit()
    # C1：操作审计痕迹（项目审计层是 DB 触发器，无业务侧写日志 helper；
    # 这里补一条结构化 logging，记录操作人 / 文件 / 前后净差额，不新增表或迁移）。
    logging.getLogger(__name__).info(
        "期初库存导入（warehouse:post）：操作人=%s(%s) 文件=%s 数据行=%d "
        "created=%d unchanged=%d unmatched=%d failed=%d 净数量差额=%s 净金额差额=%s",
        user.id, user.username, file_obj.filename, len(rows) - 1,
        created, unchanged, len(unmatched), len(failed),
        _q4(net_qty_delta), _q2(net_amt_delta),
    )
    return {
        "total": created + unchanged + len(unmatched) + len(failed),
        "created": created, "unchanged": unchanged,
        "unmatched_count": len(unmatched), "failed_count": len(failed),
        "unmatched": unmatched, "failed": failed,
    }


@router.get("/kits", response_model=List[schemas.KitRow],
            dependencies=[Depends(require_any(
                "warehouse:read", "supply:read", "purchase:read"
            ))])
async def list_kits(
    warehouse_id: int = Query(..., description="仓库 id（只允许我方仓：可配套数是自有库存的派生视角）"),
    q: Optional[str] = Query(None, description="成品编码 / 名称 / 规格关键词"),
    db: AsyncSession = Depends(get_db),
):
    """**可配套数**（派生，不落库）：任意层 BOM 递归展开，毫秒级实时计算。

    权限口径：与 `/warehouse/options` 同族——供货/采购合同侧的「移交可配套提示」是合法只读用途，
    放行 `warehouse:read / supply:read / purchase:read` 任一；响应仅派生可用数与卡点树，
    **不含**仓档案地址/负责人/备注等敏感字段（WP11-D）。仓库业务面（如 `/warehouse/stock`）
    仍只认 `warehouse:read`。

    口径（设计 §4）：
    - ``supply(x) = stock(x) + min_c supply(c) / qty_per(x, c)``；叶子 ``supply = stock``；
    - 只统计 ``owner_type='self'`` 的我方仓；
    - 结果**向下取整到 4 位**（3.9999 套不能说 4 套）；
    - 共享子件按产品独立计算、互不扣减（前端给出提示）；
    - 无 BOM 的物资不出现在列表中（它不是"套装"）。
    """
    wh = await _get_warehouse(db, warehouse_id)
    if (wh.owner_type or models.OWNER_SELF) != models.OWNER_SELF:
        raise HTTPException(400, "可配套数只统计我方仓（客户仓 / 供应商仓不参与）")

    edges = await bom.active_edges(db)
    if not edges:
        return []
    stock = await bom.warehouse_stock(db, int(wh.id))
    all_ids = set(edges) | {c for kids in edges.values() for c, _ in kids}
    mats = await bom.material_map(db, all_ids)
    labels = {mid: bom.label_of(m, mid) for mid, m in mats.items()}

    kw = (q or "").strip().lower()

    def hit(mid: int) -> bool:
        if not kw:
            return True
        m = mats.get(mid)
        if m is None:
            return False
        return any(kw in str(v or "").lower() for v in (m.code, m.name, m.spec))

    products = [p for p in edges if edges.get(p) and hit(p)]
    def _code_of(pid) -> str:
        _m = mats.get(pid)
        return (_m.code if _m is not None else "") or ""

    products.sort(key=lambda p: (_code_of(p), p))

    out: List[schemas.KitRow] = []
    for pid in products:
        avail = bom.supply_qty(edges, stock, pid)
        # 向下取整（截断）：3.9 套只能说 3 套 —— 绝不允许"四舍五入给出做不到的数量"
        avail = _d(avail).quantize(_Q4, rounding=ROUND_DOWN)
        bn = bom.bottleneck(edges, stock, pid)
        leaf = bn["leaf_id"]
        lm = mats.get(leaf)
        tree: List[schemas.KitTreeNode] = []

        # Low：与 warehouse_bom 对齐 —— 深度上限 MAX_DEPTH=10 + 路径级 visited。
        # BOM 数据若绕过应用层校验成环，原递归会 RecursionError 500；
        # 这里在读取侧兜底，遇到环 / 超深直接停止展开（该分支不再追加子节点）。
        def walk(node: int, depth: int, parent_total: Decimal,
                 path_ids: List[int], visited: set):
            if depth > bom.MAX_DEPTH or node in visited:
                return
            for cid, qp in edges.get(node) or []:
                total = parent_total * _d(qp)
                cm = mats.get(cid)
                tree.append(schemas.KitTreeNode(
                    material_id=int(cid),
                    material_code=cm.code if cm else None,
                    material_name=cm.name if cm else None,
                    unit=cm.unit if cm else None,
                    qty_per=float(_d(qp)), qty_total=float(total),
                    stock_qty=float(_d(stock.get(cid, _ZERO))),
                    available_by_this=float(_d(bom.supply_qty(edges, stock, cid))),
                    depth=depth, path=bom.path_text(labels, path_ids + [cid]),
                ))
                walk(cid, depth + 1, total, path_ids + [cid], visited | {node})

        walk(pid, 1, Decimal("1"), [pid], set())
        pm = mats.get(pid)
        out.append(schemas.KitRow(
            product_material_id=int(pid),
            material_code=pm.code if pm else None,
            material_name=pm.name if pm else None,
            unit=pm.unit if pm else None,
            available_qty=float(avail),
            bottleneck=schemas.KitBottleneck(
                material_code=lm.code if lm else None,
                material_name=lm.name if lm else None,
                unit=lm.unit if lm else None,
                stock_qty=float(_d(bn["stock_qty"])),
                qty_per=float(_d(bn["qty_per"])),
                path=bom.path_text(labels, bn["path_ids"]),
            ),
            tree=tree,
        ))
    return out


def _parse_day(s: str, label: str):
    """``YYYY-MM-DD`` → ``date``（**必须先转 Python date 再比较**）。

    2026-11-08 实测：直接拿字符串比较 ``func.date(col) >= '2026-11-08'`` 会在 asyncpg 上
    报 ``operator does not exist: date >= character varying``（500）—— 流水页的日期筛选
    在 R-0262 之前一直是坏的（没有用例覆盖）。转成 ``datetime.date`` 后 asyncpg 按 date 绑定。
    """
    try:
        return datetime.strptime(str(s).strip(), "%Y-%m-%d").date()
    except Exception:
        raise HTTPException(400, f"{label}格式应为 YYYY-MM-DD：{s!r}")


async def _moves_stmt(
    db: AsyncSession,
    *,
    warehouse_id: Optional[int] = None,
    material_id: Optional[int] = None,
    biz_type: Optional[str] = None,
    doc_no: Optional[str] = None,
    q: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    include_external: bool = False,
):
    """库存流水的**唯一**取数语句（列表页与导出共用，避免两处筛选口径漂移）。

    ⚠️ 默认排除非自有仓（0108）：客户仓/供应商仓的出入库不是我方库存变动，
       混进来会让「库存流水」与「库存总览」对不上账；``include_external=True`` 才带上。
    ⚠️ ``q`` 匹配**物料编码 / 名称 / 规格**（流水页没有物料下拉，让用户直接搜更顺手）。
    """
    stmt = (
        select(
            models.StockMove, models.Warehouse.name, models.Warehouse.code,
            models.WarehouseLocation.code, models.Material,
        )
        .join(models.Warehouse, models.Warehouse.id == models.StockMove.warehouse_id)
        .join(models.Material, models.Material.id == models.StockMove.material_id)
        .outerjoin(models.WarehouseLocation, models.WarehouseLocation.id == models.StockMove.location_id)
        .order_by(models.StockMove.id.desc())
    )
    if warehouse_id:
        stmt = stmt.where(models.StockMove.warehouse_id == warehouse_id)
    elif not include_external:
        stmt = stmt.where(models.StockMove.warehouse_id.in_(await _owned_warehouse_ids(db) or [0]))
    if material_id:
        stmt = stmt.where(models.StockMove.material_id == material_id)
    if biz_type:
        stmt = stmt.where(models.StockMove.biz_type == biz_type)
    if doc_no:
        stmt = stmt.where(models.StockMove.doc_no.ilike(
            f"%{escape_like(doc_no.strip())}%", escape=_LIKE_ESCAPE
        ))
    if q and q.strip():
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(
            models.Material.code.ilike(kw, escape=_LIKE_ESCAPE), models.Material.name.ilike(kw, escape=_LIKE_ESCAPE),
            models.Material.spec.ilike(kw, escape=_LIKE_ESCAPE),
        ))
    if date_from:
        stmt = stmt.where(func.date(models.StockMove.occurred_at) >= _parse_day(date_from, "起始日期"))
    if date_to:
        stmt = stmt.where(func.date(models.StockMove.occurred_at) <= _parse_day(date_to, "结束日期"))
    return stmt


@router.get("/stock/moves", response_model=List[schemas.StockMoveRead], dependencies=[Depends(_READ)])
async def list_stock_moves(
    response: Response,
    warehouse_id: Optional[int] = Query(None),
    material_id: Optional[int] = Query(None),
    biz_type: Optional[str] = Query(None),
    doc_no: Optional[str] = Query(None),
    q: Optional[str] = Query(None, description="物料编码/名称/规格模糊"),
    include_external: bool = Query(False, description="含非自有仓流水；默认只看自有"),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = await _moves_stmt(
        db, warehouse_id=warehouse_id, material_id=material_id, biz_type=biz_type,
        doc_no=doc_no, q=q, date_from=date_from, date_to=date_to,
        include_external=include_external,
    )
    all_rows = (await db.execute(stmt)).all()
    rows = paginate_rows(all_rows, response=response, limit=limit, offset=offset,
                         capacity_name="stock_moves")
    op = await _name_map(db, models.User, (mv.operator_id for mv, *_ in rows), attr="full_name")
    out = []
    for mv, wh_name, wh_code, loc_code, mat in rows:
        out.append(schemas.StockMoveRead(
            id=mv.id, warehouse_id=mv.warehouse_id, warehouse_name=wh_name,
            location_id=mv.location_id, location_code=loc_code,
            material_id=mv.material_id, material_code=mat.code, material_name=mat.name, unit=mat.unit,
            biz_type=mv.biz_type, biz_label=_MOVE_BIZ_LABELS.get(mv.biz_type, mv.biz_type),
            qty_delta=float(_d(mv.qty_delta)), amount_delta=float(_d(mv.amount_delta)),
            unit_cost=float(_d(mv.unit_cost)),
            balance_qty=float(_d(mv.balance_qty)), balance_amount=float(_d(mv.balance_amount)),
            doc_type=mv.doc_type, doc_id=mv.doc_id, doc_no=mv.doc_no,
            source_type=mv.source_type, source_no=mv.source_no,
            operator_id=mv.operator_id, operator_name=op.get(int(mv.operator_id)) if mv.operator_id else None,
            occurred_at=mv.occurred_at, remark=mv.remark,
        ))
    return out


@router.get("/stock/moves/export", dependencies=[Depends(_READ)])
async def export_stock_moves(
    warehouse_id: Optional[int] = Query(None),
    material_id: Optional[int] = Query(None),
    biz_type: Optional[str] = Query(None),
    doc_no: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    include_external: bool = Query(False),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """库存流水导出 xlsx（筛选口径与列表页**同一个** ``_moves_stmt``）。"""
    stmt = await _moves_stmt(
        db, warehouse_id=warehouse_id, material_id=material_id, biz_type=biz_type,
        doc_no=doc_no, q=q, date_from=date_from, date_to=date_to,
        include_external=include_external,
    )
    rows = (await db.execute(stmt)).all()
    op = await _name_map(db, models.User, (mv.operator_id for mv, *_ in rows), attr="full_name")
    data = await run_in_threadpool(build_stock_moves_xlsx, rows, op)
    return xlsx_response(data, "stock_moves.xlsx")


@router.get("/stock/materials", dependencies=[Depends(_READ)])
async def stock_material_options(
    warehouse_id: int = Query(...),
    q: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    exclude_kits: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    """出入库选物料时的候选：**仅返回该仓有余额（含 0）的物料**，并带可用数量。

    出库必须从这里选 —— 直接填任意 material_id 会在过账时才报库存不足，体验更差。

    ``exclude_kits=true`` 时排除「有启用 BOM 的成品/半成品」（设计 §12 / §14.3）：
    成品按设计不落库存行；若曾被手工入库（盘盈退回）而出现余额行，也不应能直接从出库单发出。
    """
    stmt = (
        select(models.StockBalance, models.Material)
        .join(models.Material, models.Material.id == models.StockBalance.material_id)
        .where(models.StockBalance.warehouse_id == warehouse_id)
        # 2026-12-28（走查 M-03 A）：停用物资不再出现在出入库/调拨候选（只能选在用的/新编码）
        .where(models.Material.is_active.is_(True))
        # B5-24：一物一码不进数量余额（其可用量下面由资产台账派生）
        .where(or_(models.Material.tracking_mode.is_(None),
                   models.Material.tracking_mode != "serial"))
        .order_by(models.Material.code)
        .limit(limit)
    )
    kit_ids: set[int] = set()
    if exclude_kits:
        kit_ids = await bom.product_ids(db)
        if kit_ids:
            stmt = stmt.where(models.Material.id.notin_(kit_ids))
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.Material.code.ilike(kw, escape=_LIKE_ESCAPE), models.Material.name.ilike(kw, escape=_LIKE_ESCAPE),
                             models.Material.spec.ilike(kw, escape=_LIKE_ESCAPE)))
    rows = (await db.execute(stmt)).all()
    out = [
        {
            "material_id": m.id, "code": m.code, "name": m.name, "spec": m.spec, "unit": m.unit,
            # 一物一码标记（2026-12-10）：出库表单要据此把该行切成「选码」模式 ——
            # 后端 _validate_asset_picks 要求逐件 asset_ids，前端不知道就会一直撞 400。
            "tracking_mode": (m.tracking_mode or "quantity"),
            "location_id": bal.location_id,
            "qty": float(_d(bal.qty)), "avg_cost": float(_avg_cost(bal)),
        }
        for bal, m in rows
    ]
    # B5-24 方案 C′：一物一码不进数量余额 ⇒ 可用物料从资产台账派生（按物料汇总，仅本仓）
    seen = {int(v) for v in (x["material_id"] for x in out) if isinstance(v, int)}
    for r in await ledger.serial_stock_rows(db, warehouse_id=warehouse_id, q=q):
        m = r["material"]
        if int(m.id) in seen:
            continue
        if getattr(m, "is_active", True) is False:   # 停用物资不进候选（同数量物料口径）
            continue
        if exclude_kits and m.id in kit_ids:
            continue
        qty = _d(r["qty"])
        out.append({
            "material_id": m.id, "code": m.code, "name": m.name, "spec": m.spec, "unit": m.unit,
            "tracking_mode": "serial", "location_id": r["location_id"],
            "qty": float(qty),
            "avg_cost": float(_q6(_d(r["amount"]) / qty)) if qty else 0.0,
        })
        seen.add(int(m.id))
    return out[:limit]


