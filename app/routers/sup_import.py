"""供货 · 明细导入与批量调整（R-0336 4B：从 supply.py 按域拆出）。"""
from __future__ import annotations

import base64
from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, Form
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas, number_checks
from ..contract_acl import make_contract_dep
from ..helpers import load_xlsx_rows, read_import_excel
from ..money import r2
from ..rounding import reconcile_rounding, lock_contract_items
from ..export_xlsx import build_supply_items_template_xlsx
from ..number_checks import check_import_numbers, EPS, _r
from ..cate_levels import MAX_CATE_LEVEL, CATE_FIELDS, CATE_LABELS, cate_values, normalize_cate
from ..unit_consistency import unit_issue

from .supply import (
    _COL_ALIASES, _OVERFLOW_CATE_ALIASES, _cate_key, _cell,
    _col_index, _norm_header, _norm_match, _sync_import_categories,
    _to_float, _to_int_or_none,
)

router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])


@router.post("/{cid}/items/import", response_model=schemas.SupplyItemImportResult)
async def import_supply_items(cid: int, file_obj: UploadFile = File(..., alias="file"), db: AsyncSession = Depends(get_db), current_user: models.User = Depends(make_contract_dep("supply:write"))):
    """供货明细 Excel 导入（物资编码由系统自动匹配填入）。

    流程：扫描全文件所有拟导入项目，按「设备名称 + 型号规格」与物资库已有物资自动匹配：
    - 唯一匹配 -> 自动取该物资编码，可导入；
    - 无匹配 -> unmatched（需先补全到物资库）；
    - 匹配到多个 -> ambiguous（物资库存在重复，无法唯一确定）；
    - 计划量 / 单价非数字 -> bad_value。
    只要存在 unmatched / ambiguous / bad_value 任一情况，则**不导入任何行**，
    并返回 template_b64（未匹配物资清单），供补全到物资库后重新导入。
    仅当全部项目均能匹配到唯一物资时才执行导入，并返回详细报告。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    content = await read_import_excel(file_obj)  # P1-5：扩展名白名单 + 大小 413 + ZIP 魔数
    try:
        rows = await run_in_threadpool(load_xlsx_rows, content)
    except Exception:
        raise HTTPException(status_code=400, detail="无法解析 Excel 文件，请上传 .xlsx 格式")
    if rows is None:
        raise HTTPException(status_code=400, detail="Excel 文件无工作表")
    if not rows:
        raise HTTPException(status_code=400, detail="Excel 文件为空")
    header = [str(c).strip() if c is not None else "" for c in rows[0]]

    # ⚠️ 超出容量上限的分类列 → **显式拒绝**（判据与理由见 _OVERFLOW_CATE_ALIASES 的注释）。
    #    刻意放在最前面：先于任何数据解析报错，避免"部分处理后才失败"的模糊反馈。
    _overflow = sorted({h for h in header if _norm_header(h) in _OVERFLOW_CATE_ALIASES})
    if _overflow:
        raise HTTPException(
            status_code=400,
            detail=(
                f"导入模板含超出上限的分类列：{'、'.join(_overflow)}。"
                f"当前最多支持 {MAX_CATE_LEVEL} 级分类（最深到「{CATE_LABELS[-1]}」），"
                f"请删除该列后重试；确需更深层级请联系管理员提高上限。"
            ),
        )

    # 物资编码列为可选（若提供且有效则直接采用，否则按名称+型号规格匹配）
    idx = {k: _col_index(header, _COL_ALIASES[k]) for k in _COL_ALIASES}

    # 物资库：编码映射 + (名称,型号规格) 归一化映射（支持多匹配检测）
    mats = (await db.execute(select(models.Material))).scalars().all()
    code_map = {m.code.strip().lower(): m for m in mats if m.code}
    name_key: dict = {}
    for m in mats:
        key = (_norm_match(m.name or ""), _norm_match(m.spec or ""))
        name_key.setdefault(key, []).append(m)

    # 该合同已有明细（用于去重，避免重复导入「同物资 + 同级分类」的明细）
    # ⚠️ 0097：软删行不参与导入判重（与应用层 _assert / DB 部分唯一三处口径一致）
    existing = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),
        )
    )).scalars().all()
    existing_keys = {_cate_key(it.material_id, cate_values(it)) for it in existing}

    records: list = []
    total = 0
    for ri, row in enumerate(rows[1:], start=2):  # Excel 行号（表头为第 1 行）
        if all((c is None or str(c).strip() == "") for c in row):
            continue  # 整行空，忽略不计
        total += 1
        code = _cell(row, idx["material_code"])
        name = _cell(row, idx["name"])
        spec = _cell(row, idx["spec"])
        unit = _cell(row, idx["unit"])
        qty = _to_float(_cell(row, idx["planned_qty"]))
        price = _to_float(_cell(row, idx["unit_price"]))
        tax_raw = _to_float(_cell(row, idx["tax_rate"]))
        tax = None
        if tax_raw is not None:
            tax = tax_raw / 100 if tax_raw > 1 else tax_raw
        remark = _cell(row, idx["remark"])
        # 原表格行号（模板末列，可选）：源表物理行号，仅溯源用。非法值不报错、静默置 None ——
        # 它是**辅助信息**而非业务必填项，为它阻断整批导入（全批原子）代价过大。
        src_row_no = _to_int_or_none(_cell(row, idx["src_row_no"]))
        # 各级分类按 CATE_FIELDS 顺序取值（表头缺该列 ⇒ idx = -1 ⇒ _cell 返回 None，不报错）
        # ⚠️ 必须过 normalize_cate：Excel 里可能填了「（未选）」这类**占位文本**（用户从别处
        #    复制粘贴很常见），不过滤就会被当成真实分类名入库并污染判重键。
        cates = tuple(normalize_cate(_cell(row, idx[f])) for f in CATE_FIELDS)

        mat = None
        kind = None
        reason = None
        cands = name_key.get((_norm_match(name), _norm_match(spec)), [])
        if code:
            cm = code.strip().lower()
            if cm in code_map:
                mat, kind = code_map[cm], "valid"
            elif len(cands) == 1:
                mat, kind = cands[0], "valid"
            elif len(cands) > 1:
                kind, reason = "ambiguous", "提供的编码无效，且按名称+型号规格匹配到多个物资，无法唯一确定"
            else:
                kind, reason = "unmatched", "提供的编码在物资库中不存在，且按名称+型号规格未匹配到物资"
        else:
            if not name or not spec:
                kind, reason = "unmatched", "缺少设备名称或型号规格，无法匹配物资库"
            elif len(cands) == 1:
                mat, kind = cands[0], "valid"
            elif len(cands) > 1:
                kind, reason = "ambiguous", "按名称+型号规格匹配到多个物资，无法唯一确定（请先在物资库清理重复）"
            else:
                kind, reason = "unmatched", "按名称+型号规格未在物资库匹配到物资"

        if kind == "valid" and (qty is None or price is None):
            kind, reason = "bad_value", "计划量或单价不是有效数字"
        # ⚠️ 导入路径直接构造 ORM，绕过 SupplyItemCreate 的 ge=0 / le=... 约束，
        #    必须在此显式复核，否则负数/超精度值会静默落库（负数金额会污染合同总额统计）。
        if kind == "valid":
            bad = check_import_numbers(qty, price, tax)
            if bad:
                kind, reason = "bad_value", bad
        # 单位口径（终局 A）：单位必须 = 物料码库存单位（与采购同一判据）
        if kind == "valid":
            assert mat is not None
            issue = unit_issue(unit, mat.unit, side="供货", code=mat.code)
            if issue:
                kind, reason = "bad_value", issue

        records.append({
            "ri": ri, "code": code, "name": name, "spec": spec, "unit": unit,
            "qty": qty, "price": price, "tax": tax, "remark": remark,
            "src_row_no": src_row_no,
            # 分类存为「按 CATE_FIELDS 顺序的元组」——避免 cate1..cateN 的平行键散落各处
            "cates": cates,
            "mat": mat, "kind": kind, "reason": reason,
        })

    unmatched = sum(1 for r in records if r["kind"] == "unmatched")
    ambiguous = sum(1 for r in records if r["kind"] == "ambiguous")
    bad_value = sum(1 for r in records if r["kind"] == "bad_value")
    valid = sum(1 for r in records if r["kind"] == "valid")

    # 任一不可导入行 -> 不导入，生成未匹配物资清单
    if unmatched or ambiguous or bad_value:
        template_rows = []
        for r in records:
            if r["kind"] == "unmatched" and r["name"] and r["spec"]:
                template_rows.append({
                    "name": r["name"] or "",
                    "spec": r["spec"] or "",
                    "unit": r["unit"] or "",
                    **{f: (r["cates"][i] or "") for i, f in enumerate(CATE_FIELDS)},
                    "planned_qty": r["qty"] if r["qty"] is not None else "",
                    "unit_price": r["price"] if r["price"] is not None else "",
                    "tax_rate": r2(r["tax"] * 100) if r["tax"] is not None else "",
                    "remark": r["remark"] or "",
                    # 「未匹配物资清单」回带原表格行号：补全到物资库后重新导入时，
                    # 行号仍能对应源表，否则用户在这两个文件之间无法对位。
                    "src_row_no": r["src_row_no"],
                })
        template_b64 = (
            base64.b64encode(build_supply_items_template_xlsx(template_rows)).decode("ascii")
            if template_rows else None
        )
        log = [schemas.SupplyItemImportLogItem(
            row=r["ri"],
            material_code=r["mat"].code if r["mat"] else None,
            name=r["name"], spec=r["spec"],
            action=r["kind"],
            reason=r["reason"] or ("已匹配到物资（本次因存在未匹配/异常行未导入）" if r["kind"] == "valid" else None),
        ) for r in records]
        return schemas.SupplyItemImportResult(
            imported=False, total=total, valid=valid, unmatched=unmatched,
            ambiguous=ambiguous, bad_value=bad_value, imported_count=0,
            duplicate_count=0, skipped=0, template_b64=template_b64, log=log,
        )

    # 全部有效 -> 执行导入（按行号顺序）
    imported_count = 0
    duplicate_count = 0
    log = []
    for r in records:
        mat = r["mat"]
        row_key = _cate_key(mat.id, r["cates"])
        if row_key in existing_keys:
            duplicate_count += 1
            log.append(schemas.SupplyItemImportLogItem(
                row=r["ri"], material_code=mat.code, name=r["name"], spec=r["spec"],
                action="duplicate", reason="该合同下已存在相同物资且各级分类一致的明细，跳过"))
            continue
        item = models.SupplyItem(
            contract_id=cid, created_by=current_user.id, material_id=mat.id,
            name=r["name"] or mat.name,
            spec=r["spec"] or mat.spec,
            unit=r["unit"] or mat.unit,
            planned_qty=r["qty"] or 0,
            unit_price=r["price"] or 0,
            tax_rate=r["tax"] if r["tax"] is not None else contract.tax_rate,
            remark=r["remark"],
            src_row_no=r["src_row_no"],
            **{f: r["cates"][i] for i, f in enumerate(CATE_FIELDS)},
        )
        db.add(item)
        existing_keys.add(row_key)
        imported_count += 1
        log.append(schemas.SupplyItemImportLogItem(
            row=r["ri"], material_code=mat.code, name=item.name, spec=item.spec,
            action="imported", reason="已匹配并导入"))

    # 同步各级分类到「分类」主数据：仅新增不存在的项（幂等）
    synced_categories = await _sync_import_categories(db, cid, records)

    await db.flush()
    await reconcile_rounding(db, "supply", cid, created_by=current_user.id)
    await db.commit()
    return schemas.SupplyItemImportResult(
        imported=True, total=total, valid=valid, unmatched=0, ambiguous=0,
        bad_value=0, imported_count=imported_count, duplicate_count=duplicate_count,
        skipped=0, template_b64=None, log=log, synced_categories=synced_categories,
    )


# ------------------------- 明细批量调整（基于导出 Excel，末列追加「调整后数量」） -------------------------
@router.post("/{cid}/items/adjust-batch", response_model=schemas.SupplyQtyAdjustImportResult,
             summary="供货明细批量调整（导入 Excel）")
async def adjust_supply_items_batch(
    cid: int,
    file_obj: UploadFile = File(..., alias="file"),
    reason: str = Form(None),
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(make_contract_dep("supply:write")),
):
    """供货明细「批量调整」：基于导出的物资清单 Excel（末列追加「调整后数量」）批量更新合同计划数量。

    - 按「物资编码」匹配本合同已有明细，将 planned_qty 改为「调整后数量」，并写入 supply_qty_adjustments 审计日志。
    - 「全有或全无」：只要存在 缺少编码 / 编码不在本合同 / 调整后数量非法 任一情况，则**不改动任何行**，返回报告。
    - 「调整后数量」留空的行视为无需调整，跳过（不计为异常）。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    content = await read_import_excel(file_obj)  # P1-5：扩展名白名单 + 大小 413 + ZIP 魔数
    try:
        rows = await run_in_threadpool(load_xlsx_rows, content)
    except Exception:
        raise HTTPException(status_code=400, detail="无法解析 Excel 文件，请上传 .xlsx 格式")
    if rows is None:
        raise HTTPException(status_code=400, detail="Excel 文件无工作表")
    if not rows:
        raise HTTPException(status_code=400, detail="Excel 文件为空")
    header = [str(c).strip() if c is not None else "" for c in rows[0]]

    code_idx = _col_index(header, ["物资编码", "编码", "物料编码", "code", "materialcode"])
    if code_idx < 0:
        raise HTTPException(status_code=400, detail="缺少「物资编码」列，无法匹配明细")
    adj_idx = _col_index(header, ["调整后数量", "调整后量", "调整数量", "adjustqty", "newqty"])
    if adj_idx < 0:
        raise HTTPException(status_code=400, detail="缺少「调整后数量」列，请基于导出的 Excel 在末列追加该列")
    name_idx = _col_index(header, ["设备名称", "名称"])
    spec_idx = _col_index(header, ["型号规格", "规格"])

    # 2026-10-28 并发审计 B1（批量路径同源）：先按 id 升序锁全合同明细再读，使
    # 「读计划量 → 校验 → 写」与单个调整/下单互斥。否则两个批量导入会各自基于旧值覆盖。
    await lock_contract_items(db, "supply", cid)
    # 本合同明细：物资编码（小写）-> item，用于匹配
    # ⚠️ 0097：软删行不进 code_map（批量调整不可命中已删明细）。
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),
        )
    )).scalars().all()
    mats = {m.id: m for m in (await db.execute(select(models.Material))).scalars().all()}
    # B4-11：值改为列表（同合同允许同物资多分类明细 ⇒ 同一编码可对应多条，命中 >1 报 ambiguous）
    code_map: dict = {}
    for it in items:
        m = mats.get(it.material_id)
        if m and m.code:
            code_map.setdefault(m.code.strip().lower(), []).append(it)

    recs: list = []
    total = 0
    for ri, row in enumerate(rows[1:], start=2):
        if all((c is None or str(c).strip() == "") for c in row):
            continue
        total += 1
        code = _cell(row, code_idx)
        adj_raw = _cell(row, adj_idx)
        name = _cell(row, name_idx) if name_idx >= 0 else None
        spec = _cell(row, spec_idx) if spec_idx >= 0 else None
        rec = {"ri": ri, "code": code, "name": name, "spec": spec,
               "old_qty": None, "new_qty": None, "item": None,
               "kind": None, "reason": None}
        if not code:
            rec["kind"] = "missing_code"
            rec["reason"] = "缺少物资编码"
        else:
            # R-0320：`it` 在上面的循环里是明细对象，这里复用它接 Optional 会冲突
            _hits = code_map.get(code.strip().lower()) or []
            if not _hits:
                rec["kind"] = "not_found"
                rec["reason"] = "该物资编码不在本合同明细中"
            elif len(_hits) > 1:
                rec["kind"] = "ambiguous"
                rec["reason"] = (f"物资编码「{code}」在本合同匹配到 {len(_hits)} 条明细"
                                 f"（同物资多分类），无法确定是哪一条")
            else:
                _hit = _hits[0]
                rec["old_qty"] = _hit.planned_qty
                if adj_raw is None:
                    rec["kind"] = "no_change"
                    rec["reason"] = "未填写调整后数量，跳过"
                else:
                    adj = _to_float(adj_raw)
                    # ⚠️ 本路径直接改 ORM 的 planned_qty，绕过 SupplyItemUpdate 的 ge=0/le=...；
                    #    负数虽会被下方 below_child 挡住，但报错文案指向「已发生业务量」，极具误导，
                    #    故在此先按与 schema 相同的口径给出准确原因，并补上缺失的上限校验。
                    bad_num = check_import_numbers(adj, None) if adj is not None else None
                    if adj is None:
                        rec["kind"] = "bad_value"
                        rec["reason"] = "调整后数量不是有效数字"
                    elif bad_num:
                        rec["kind"] = "bad_value"
                        rec["reason"] = bad_num.replace("计划量", "调整后数量")
                    # ⚠️ planned_qty 列是 NUMERIC(14,4,asdecimal=True)，ORM 取出时运行时类型是
                    #    Decimal（不是注解写的 float）。与 float 直接做减法会抛 TypeError
                    #    （审计 P0-1：合法行必 500、只有「编码不匹配/非数字/负数」等报错路径才 200）。
                    #    必须先 float() 再比较 —— 勿改回直接相减。
                    elif abs(adj - float(_hit.planned_qty)) < 1e-9:
                        rec["kind"] = "no_change"
                        rec["reason"] = "调整后数量与原计划量相同，跳过"
                    else:
                        # 数字逻辑关系检查：调整后数量不得低于已发生业务量
                        child_max = max(_r(_hit.delivered_qty), _r(_hit.arrived_qty),
                                        _r(_hit.transferred_qty), _r(_hit.priced_qty))
                        if adj < child_max - EPS:
                            rec["kind"] = "below_child"
                            rec["reason"] = (f"调整后数量({adj})不得小于已发生业务量"
                                            f"（已下单/已到货/已移交/已计价），当前最大 {child_max}")
                        else:
                            rec["kind"] = "valid"
                            rec["item"] = _hit
                            rec["new_qty"] = adj
        recs.append(rec)

    not_found = sum(1 for r in recs if r["kind"] == "not_found")
    missing_code = sum(1 for r in recs if r["kind"] == "missing_code")
    bad_value = sum(1 for r in recs if r["kind"] == "bad_value")
    below_child = sum(1 for r in recs if r["kind"] == "below_child")
    ambiguous = sum(1 for r in recs if r["kind"] == "ambiguous")

    # 任一异常 -> 不改动任何行，返回报告
    if not_found or missing_code or bad_value or below_child or ambiguous:
        log = [schemas.SupplyQtyAdjustImportLogItem(
            row=r["ri"], material_code=r["code"] or None, name=r["name"], spec=r["spec"],
            old_qty=r["old_qty"],
            new_qty=r["new_qty"] if r["kind"] == "valid" else None,
            action=r["kind"], reason=r["reason"],
        ) for r in recs]
        return schemas.SupplyQtyAdjustImportResult(
            adjusted=False, total=total,
            matched=sum(1 for r in recs if r["item"] is not None),
            not_found=not_found, missing_code=missing_code, bad_value=bad_value,
            below_child=below_child, ambiguous=ambiguous,
            no_change=sum(1 for r in recs if r["kind"] == "no_change"),
            adjusted_count=0, log=log,
        )

    # 全部有效 -> 执行调整并写审计日志
    reason_val = (reason or "").strip() or "批量调整导入"
    adjusted_count = 0
    log = []
    for r in recs:
        if r["kind"] == "valid":
            it = r["item"]
            new_qty = r["new_qty"]
            db.add(models.SupplyQtyAdjustment(
                item_id=it.id, old_qty=it.planned_qty, new_qty=new_qty,
                reason=reason_val, adjusted_by=current.id,
            ))
            it.planned_qty = new_qty
            adjusted_count += 1
            log.append(schemas.SupplyQtyAdjustImportLogItem(
                row=r["ri"], material_code=r["code"], name=r["name"], spec=r["spec"],
                old_qty=r["old_qty"], new_qty=new_qty, action="adjusted",
                reason=reason_val))
        else:  # no_change
            log.append(schemas.SupplyQtyAdjustImportLogItem(
                row=r["ri"], material_code=r["code"] or None, name=r["name"], spec=r["spec"],
                old_qty=r["old_qty"], new_qty=r["old_qty"], action="no_change",
                reason=r["reason"]))
    await db.flush()
    await reconcile_rounding(db, "supply", cid, created_by=current.id)
    await db.commit()
    return schemas.SupplyQtyAdjustImportResult(
        adjusted=True, total=total,
        matched=sum(1 for r in recs if r["item"] is not None),
        not_found=0, missing_code=0, bad_value=0, below_child=0,
        no_change=sum(1 for r in recs if r["kind"] == "no_change"),
        adjusted_count=adjusted_count, log=log,
    )




