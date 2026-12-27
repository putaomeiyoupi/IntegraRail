"""供货合同管理：合同/明细 CRUD、数量调整、到货跟踪、移交记录、计价管理。"""
from datetime import datetime
import io
import logging
import re
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List, Optional
from fastapi import APIRouter, HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas, number_checks
from ..contract_rules import contracts_downstream_map, item_edit_state
from ..helpers import fill_creator, orm_columns, read_import_excel
from ..money import r2
from ..rounding import _exact_total, display_line_amount
from ..number_checks import check_import_numbers, EPS, _r
from ..cate_levels import (
    MAX_CATE_LEVEL,
    CATE_FIELDS,
    CATE_LABELS,
    cate_label,
    cate_key,
    cate_values,
)
from openpyxl import load_workbook

logger = logging.getLogger(__name__)

router = APIRouter(tags=["供货合同管理"])

DEDUP_CONSTRAINT_NAMES = frozenset({
    "uq_supply_items_dedup",
    "uq_purchase_items_dedup",
    "uq_pricing_applies_period",
    # ⚠️ 采购侧计价申请是**独立的一张表** ⇒ 约束名也不同（首版漏了它，
    #    等于采购侧的并发重复期数没兜住）。见迁移 0071 的同名说明。
    "uq_purchase_pricing_applies_period",
})

async def _applied_pending_supply(db: AsyncSession, cid: int) -> tuple[float, float]:
    """本合同「已请款（净额口径）+ 待抵扣」（R-0203，合同详情/提交校验/弹窗展示同一出处）。

    已请款 = Σ普通(含税 − 本笔抵扣) + Σ无项目请款(全额)
    待抵扣 = Σ无项目请款 − Σ已抵扣（max(0,·) 兜底，理论上校验保证非负）

    ⚠️ 2026-10-18 口径切换：原 applied = Σ全部 amount_with_tax（无项目与普通混算）；
       用户拍板「净额入账」后改为上式。**无抵扣记录的老合同**两式结果完全一致
       （deductions 为空 ⇒ 净额=全额），历史显示零漂移。
    """
    ded_sub = (
        select(
            models.SupplyPricingDeduction.pricing_apply_id.label("pid"),
            func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0).label("ded"),
        )
        .group_by(models.SupplyPricingDeduction.pricing_apply_id)
        .subquery()
    )
    applied = await db.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (models.PricingApply.is_lump_sum.is_(True), models.PricingApply.amount_with_tax),
                        else_=models.PricingApply.amount_with_tax - func.coalesce(ded_sub.c.ded, 0),
                    )
                ),
                0,
            )
        )
        .select_from(models.PricingApply)
        .outerjoin(ded_sub, ded_sub.c.pid == models.PricingApply.id)
        .where(models.PricingApply.contract_id == cid,
               models.PricingApply.voided_at.is_(None))  # B4-02：作废申请不计入已请款
    )
    lump_total = await db.scalar(
        select(func.coalesce(func.sum(models.PricingApply.amount_with_tax), 0))
        .where(models.PricingApply.contract_id == cid,
               models.PricingApply.is_lump_sum.is_(True),
               models.PricingApply.voided_at.is_(None))  # R-0239 V4：作废行不算数
    )
    deducted = await db.scalar(
        select(func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0))
        .join(models.PricingApply, models.PricingApply.id == models.SupplyPricingDeduction.pricing_apply_id)
        .where(models.PricingApply.contract_id == cid,
               models.PricingApply.voided_at.is_(None))
    )
    return float(applied or 0), max(0.0, float(lump_total or 0) - float(deducted or 0))

async def _applied_pending_supply_batch(db: AsyncSession, cids: list) -> dict:
    """``_applied_pending_supply`` 的列表批量版（审计 P2 同款：GROUP BY 各 1 条，无 N+1）。"""
    ded_sub = (
        select(
            models.SupplyPricingDeduction.pricing_apply_id.label("pid"),
            func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0).label("ded"),
        )
        .group_by(models.SupplyPricingDeduction.pricing_apply_id)
        .subquery()
    )
    applied_rows: dict[int, Decimal] = dict((await db.execute(
        select(
            models.PricingApply.contract_id,
            func.coalesce(
                func.sum(
                    case(
                        (models.PricingApply.is_lump_sum.is_(True), models.PricingApply.amount_with_tax),
                        else_=models.PricingApply.amount_with_tax - func.coalesce(ded_sub.c.ded, 0),
                    )
                ),
                0,
            ),
        )
        .select_from(models.PricingApply)
        .outerjoin(ded_sub, ded_sub.c.pid == models.PricingApply.id)
        .where(models.PricingApply.contract_id.in_(cids),
               models.PricingApply.voided_at.is_(None))  # B4-02：作废申请不计入已请款
        .group_by(models.PricingApply.contract_id)
    )).all())
    lump_rows: dict[int, Decimal] = dict((await db.execute(
        select(
            models.PricingApply.contract_id,
            func.coalesce(func.sum(models.PricingApply.amount_with_tax), 0),
        )
        .where(models.PricingApply.contract_id.in_(cids), models.PricingApply.is_lump_sum.is_(True),
               models.PricingApply.voided_at.is_(None))  # B4-02：与单查版同口径
        .group_by(models.PricingApply.contract_id)
    )).all())
    ded_rows: dict[int, Decimal] = dict((await db.execute(
        select(
            models.PricingApply.contract_id,
            func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0),
        )
        .select_from(models.SupplyPricingDeduction)
        .join(models.PricingApply, models.PricingApply.id == models.SupplyPricingDeduction.pricing_apply_id)
        .where(models.PricingApply.contract_id.in_(cids),
               models.PricingApply.voided_at.is_(None))  # B4-02：与单查版同口径
        .group_by(models.PricingApply.contract_id)
    )).all())
    return {
        cid: (
            float(applied_rows.get(cid, 0) or 0),
            max(0.0, float(lump_rows.get(cid, 0) or 0) - float(ded_rows.get(cid, 0) or 0)),
        )
        for cid in cids
    }


ITEM_DEDUP_CONSTRAINT_NAMES = frozenset({
    "uq_supply_items_dedup",
    "uq_purchase_items_dedup",
})


async def _is_dedup_violation(e: IntegrityError) -> bool:
    """该 IntegrityError 是否来自**判重唯一约束**（而不是别的约束，如 FK / NOT NULL）。

    🔴 审计 P5 A-1（2026-10-03）：迁移 0071 加了三条唯一约束，而本文件与
    ``purchase.py`` 的插入点会捕获 ``IntegrityError`` ⇒ 若不做甄别，
    **任何**约束冲突（外键指向不存在的物资、数值越界…）都会被报成
    「重复明细」⇒ 把真实错误误导到「去检查是否重复」的方向。
    ⇒ 按**约束名**判定（PG 的异常里带 ``diag.constraint_name``）。
    ⚠️ 约束名集中在这里定义，迁移改名时**只有这一处要改**（守卫会核对两处一致）。
    """
    name = getattr(getattr(e, "orig", None), "diag", None)
    name = getattr(name, "constraint_name", None) or ""
    return name in DEDUP_CONSTRAINT_NAMES
def _constraint_name(e: IntegrityError) -> str:
    """取 PG 报的约束名（``diag.constraint_name``）；取不到返回空串。"""
    diag = getattr(getattr(e, "orig", None), "diag", None)
    return getattr(diag, "constraint_name", None) or ""


async def _sync_import_categories(db, cid: int, records) -> int:
    """把明细的各级分类同步进**该供货合同**的「分类」主数据（Category，树形）。

    ⚠️ **共用函数**（不是"只给导入用"，名字因红线守卫按字面断言而保留，勿据此误判用途）：
    调用方共四处 —— ① Excel 导入；② ``add_supply_item``（人工新增）；③ ``update_supply_item``
    （人工改分类）；④ 迁移 ``0049`` 的存量回填（那边为冻结语义而内联同款逻辑，不 import 本函数）。
    2026-09-12 收口前只有 ① 会同步，才有了「物资明细有分类、分类页为空」的分叉。

    2026-09-01 树形化后按路径建树：对每条明细按 ``CATE_FIELDS`` 顺序的各级分类逐级
    find-or-create——一级挂 NULL、二级挂一级、依此类推，保证层级路径与明细一致；
    同级同父同名幂等复用（不重复创建），仅新增、不从主数据删除任何项。
    返回本次新增的分类条数。

    ⚠️ 入参 ``records`` 的分类载荷是**按 CATE_FIELDS 顺序的元组** ``r["cates"]``
    （2026-09-12 浮动层级改造后，已不再是 cate1..cateN 的平行键），故此处按**序号**取值。
    **勿改回** ``r.get("cate1")``：那会静默取到 None ⇒ 分类一条都不同步且不报错。
    """
    # 收集全部完整路径（去重；分类名 strip 后逐级截断，断档即路径终止）
    paths: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for r in records:
        vals = r.get("cates") or ()
        path: list[str] = []
        for pos in range(len(CATE_FIELDS)):  # 层级容量单一真源
            seg = (vals[pos] if pos < len(vals) else None) or ""
            seg = seg.strip()
            if not seg:
                break
            path.append(seg)
        if path and tuple(path) not in seen:
            seen.add(tuple(path))
            paths.append(path)
    if not paths:
        return 0
    # 载入现有节点，建立 (parent_id, name) → Category 映射（parent_id 用 None 表示顶级）
    existing = (await db.execute(
        select(models.Category).where(models.Category.contract_id == cid)
    )).scalars().all()
    by_key = {(c.parent_id, c.name): c for c in existing}
    added = 0
    for path in paths:
        parent_id = None
        parent_level = 0
        for name in path:
            key = (parent_id, name)
            node = by_key.get(key)
            if node is None:
                node = models.Category(contract_id=cid, parent_id=parent_id,
                                       level=parent_level + 1, name=name)
                db.add(node)
                # 立即 flush 拿到 id：下一级需引用本节点作 parent_id
                await db.flush()
                by_key[key] = node
                added += 1
            parent_id = node.id
            parent_level = node.level
    return added



def _norm_header(h: str) -> str:
    return (h or "").strip().replace(" ", "").lower()


def _norm_match(s: str) -> str:
    """用于「名称 + 型号规格」匹配的归一化：去空格、转小写、合并连续空白。"""
    return re.sub(r"\s+", "", (s or "").strip().lower())


# ------------------------- Excel 解析辅助（供货明细导入） -------------------------
_COL_ALIASES = {
    "material_code": ["物资编码", "编码", "物料编码", "code", "materialcode"],
    "name": ["设备名称", "名称", "物资名称", "name"],
    "spec": ["型号规格", "规格", "型号", "spec", "model"],
    "unit": ["单位", "unit"],
    "planned_qty": ["计划量", "数量", "计划数量", "qty", "plannedqty"],
    "unit_price": ["单价", "不含税单价", "单价(不含税)", "price", "unitprice"],
    "tax_rate": ["税率", "税率(%)", "tax", "taxrate"],
    "remark": ["备注", "remark", "note"],
    # 原表格行号（2026-09-13）：模板末列，承载源表物理行号。**可选**（缺列 ⇒ idx=-1 ⇒ None）。
    "src_row_no": ["原表格行号", "源表行号", "行号", "srcrownum", "srcrewno", "srcrowno", "rownum"],
}
# 分类列别名（cate1..cateN）由 CATE_LABELS **派生** —— 层级数 = MAX_CATE_LEVEL，改常量即生效。
# ⚠️ 刻意不手写 cate1..cate6：手写会在提高层级上限时**静默漏项**（表头识别不到 ⇒ 该级分类
#    整体丢失，导入不报错、只是数据少一列）。
for _lv, _label in enumerate(CATE_LABELS, start=1):
    _COL_ALIASES[f"cate{_lv}"] = [
        _label, f"{_lv}级分类", f"类别{_lv}", f"cate{_lv}", f"category{_lv}",
    ]


# 超出容量上限的分类列别名 —— 导入时**显式拒绝**（本项目红线：不制造静默误导：
# 若静默忽略，用户会以为「填了五级/七级分类」，实际一个字都没落库）。
# 覆盖面 = 上限之上 4 级的所有常见写法（中文层名 / N级分类 / 类别N / cateN / categoryN）。
# ⚠️ 刻意不覆盖「十一级分类」这类 _CATE_CN 之外的写法 —— 到那时更该重新评估存储方案，而非兼容。
_OVERFLOW_CATE_ALIASES: set = set()
for _lv in range(MAX_CATE_LEVEL + 1, MAX_CATE_LEVEL + 5):
    for _form in (cate_label(_lv), f"{_lv}级分类", f"类别{_lv}", f"cate{_lv}", f"category{_lv}"):
        if _form:
            _OVERFLOW_CATE_ALIASES.add(_norm_header(_form))


def _cate_key(material_id, cates):
    """供货明细去重键：物资 + 各级分类一起判定（空串与 None 等价）。

    ⚠️ 2026-09-12 浮动层级改造：签名由「逐级 4 个位置参数」改为**分类值序列**
    （调用方一律传 ``cate_values(obj)``，或按 ``CATE_FIELDS`` 顺序构造的元组），
    实现落在 ``app/cate_levels.py::cate_key``（层级容量的单一真源）。
    函数名**刻意保留**：``tests/api/test_purchase_cate_removal.py`` 以 ``def _cate_key(``
    为红线哨兵（防采购侧误删供货侧判重），改名会误伤该守卫。
    """
    return cate_key(material_id, cates)


def _col_index(header: List[str], aliases: List[str]) -> int:
    norm = [_norm_header(h) for h in header]
    for alias in aliases:
        a = _norm_header(alias)
        if a in norm:
            return norm.index(a)
    return -1


def _cell(row, idx: int):
    if idx < 0 or idx >= len(row):
        return None
    v = row[idx]
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _to_float(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s == "":
        return None
    try:
        return float(s)
    except Exception:
        return None


def _to_int_or_none(v):
    """把单元格转成正整数（原表格行号），非法/缺失一律 None。

    ⚠️ 只接受 **≥1 的整数**：行号 0 / 负数没有语义（Excel 行号 1-based），
    与 `app/export_xlsx.py` 写模板时「无值写空串而非 0」是同一口径 ——
    若把 0 当行号存下，明细页会出现「第 0 行」这种不存在的溯源，属静默误导。
    浮点写整数（如 "12.0"）按 12 收，其余（"12.5" / "abc" / ""）一律 None。
    """
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s == "":
        return None
    try:
        f = float(s)
    except Exception:
        return None
    if f != int(f):
        return None
    n = int(f)
    return n if n >= 1 else None


# ------------------------- 计价申请 Excel 导入（解析回填，不落库） -------------------------
# 「本次申请数量」列的表头别名。供货 / 采购**共用**（采购侧从本模块 import），
# 保证两侧对同一份模板的识别口径只有一个出处。
PRICING_QTY_ALIASES = ["本次申请数量", "本次申请量", "申请数量", "thispricing", "applyqty"]


def _pricing_match_maps(items, mats) -> tuple:
    """构造计价导入的两级匹配表（供货 / 采购共用）。

    - ``code_map``：物资编码（小写）-> item。**首选匹配键**，模板里本就带这一列。
    - ``ns_map``：「归一化设备名称|归一化型号规格」-> [item, ...]。**缺码时的回退键**。
      值刻意用**列表**：同名同规格在合同内出现多条时不能猜，解析端以「长度为 1 才算唯一」
      判定，>1 报「匹配不唯一」并阻止整批导入（与明细导入的 ambiguous 同口径，
      见 ``_norm_match`` 的既有用法）。

    ⚠️ 不要把它简化成「编码找不到就按名称规格找」—— 编码**写了但不在本合同**属用户明确
       指向了错误的合同/物资，必须直接报错而不是静默改判（本项目红线：不制造静默误导）。
       回退仅发生在**编码列为空**时。
    """
    # R-0320 修正：原来标成 dict[int, str]（第一批猜的），实际 key 是规范化后的字符串、
    #   value 是明细对象 / 列表 —— 标注写错比不写更糟，它会让 mypy 放过真错误。
    # B4-11：值改为**列表**（同合同允许同物资多分类明细 ⇒ 编码可对应多条；命中 >1 报「匹配不唯一」，
    #   与 ns_map 同口径；旧实现后写覆盖前写导致一行 Excel 静默改错/不改）。
    code_map: dict[str, list] = {}
    ns_map: dict[str, list] = {}
    for it in items:
        m = mats.get(it.material_id)
        if m and m.code:
            code_map.setdefault(m.code.strip().lower(), []).append(it)
        key = _norm_match(it.name) + "|" + _norm_match(it.spec)
        ns_map.setdefault(key, []).append(it)
    return code_map, ns_map


def build_pricing_import_result(content: bytes, items, mats) -> "schemas.PricingApplyImportResult":
    """把计价申请 Excel 解析成「待回填行」——供货 / 采购**共用实现**。

    两侧的计价申请页结构同构（明细字段同名同义、默认值口径与未计价数量口径全等），
    故解析逻辑只此一份：任何一侧新增校验都自动对另一侧生效，杜绝「修复只改一侧」的分叉
    （与 ``number_checks._pricing_guard`` 的合并动机一致）。

    调用方负责：取合同 → 取本合同 items 与其 mats → ``await read_import_excel(file)`` 拿字节。
    本函数只做「定位列 → 逐行匹配 → 数值校验 → 汇总」，**不触库、不写库**。

    Raises:
        HTTPException(400): 文件无法解析 / 无工作表 / 空 / 缺「本次申请数量」列 /
            缺匹配依据列。
    """
    try:
        wb = load_workbook(io.BytesIO(content), read_only=False, data_only=True)
    except Exception:
        raise HTTPException(status_code=400, detail="无法解析 Excel 文件，请上传 .xlsx 格式")
    ws = wb.active
    if ws is None:
        raise HTTPException(status_code=400, detail="Excel 文件无工作表")
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(status_code=400, detail="Excel 文件为空")
    header = [str(c).strip() if c is not None else "" for c in rows[0]]

    qty_idx = _col_index(header, PRICING_QTY_ALIASES)
    if qty_idx < 0:
        raise HTTPException(
            status_code=400,
            detail="缺少「本次申请数量」列，请点「下载导入模板」获取带该列的文件",
        )
    code_idx = _col_index(header, _COL_ALIASES["material_code"])
    name_idx = _col_index(header, _COL_ALIASES["name"])
    spec_idx = _col_index(header, _COL_ALIASES["spec"])
    if code_idx < 0 and (name_idx < 0 or spec_idx < 0):
        raise HTTPException(
            status_code=400,
            detail="缺少匹配依据：需含「物资编码」列，或同时含「设备名称」「型号规格」列",
        )

    code_map, ns_map = _pricing_match_maps(items, mats)
    recs: list = []
    total = 0
    for ri, row in enumerate(rows[1:], start=2):
        if all((c is None or str(c).strip() == "") for c in row):
            continue
        total += 1
        code = _cell(row, code_idx)
        name = _cell(row, name_idx) if name_idx >= 0 else None
        spec = _cell(row, spec_idx) if spec_idx >= 0 else None
        raw = _cell(row, qty_idx)
        rec = {"ri": ri, "code": code, "name": name, "spec": spec,
               "qty": None, "item": None, "kind": None, "reason": None}
        if code:
            # R-0320：`it` 在上面的循环里是 SupplyItem，这里复用它接 Optional 会冲突
            _hits = code_map.get(code.strip().lower()) or []
            if not _hits:
                rec["kind"] = "not_found"
                rec["reason"] = "该物资编码不在本合同明细中"
            elif len(_hits) > 1:
                rec["kind"] = "ambiguous"
                rec["reason"] = (f"物资编码「{code}」在本合同匹配到 {len(_hits)} 条明细"
                                 f"（同物资多分类），无法确定是哪一条")
            else:
                it = _hits[0]
        else:
            cands = ns_map.get(_norm_match(name or "") + "|" + _norm_match(spec or "")) or []
            if not cands:
                rec["kind"] = "not_found"
                rec["reason"] = "未填物资编码，且按「设备名称 + 型号规格」未匹配到本合同明细"
            elif len(cands) > 1:
                rec["kind"] = "ambiguous"
                rec["reason"] = (f"未填物资编码，且「设备名称 + 型号规格」在本合同匹配到 "
                                 f"{len(cands)} 条明细，无法确定是哪一条")
            else:
                it = cands[0]
        if rec["kind"] is None:
            if raw is None:
                # 留空 = 未编辑：不回填 ⇒ 页面上该行沿用默认值（到货量 − 已计价量）。
                # ⚠️ 这与「填 0」语义**不同**（0 = 本条不申请），文案必须写清楚，
                #    否则用户以为「留空就是不申请」而实际提交了默认量。
                rec["kind"] = "blank"
                rec["reason"] = "末列留空，按「未编辑」处理（提交时沿用默认值：到货量 − 已计价量）"
            else:
                q = _to_float(raw)
                bad = check_import_numbers(q, None) if q is not None else None
                if q is None:
                    rec["kind"] = "bad_value"
                    rec["reason"] = "「本次申请数量」不是有效数字"
                elif bad:
                    rec["kind"] = "bad_value"
                    rec["reason"] = bad.replace("计划量", "本次申请数量")
                else:
                    # 与提交端点的余量口径完全一致（number_checks._pricing_guard：
                    # 未计价数量 = 计划量 − 已计价）。这里提前拦，避免用户填完才发现提交失败。
                    unpriced = round(_r(it.planned_qty) - _r(it.priced_qty), 4)
                    if q > unpriced + EPS:
                        rec["kind"] = "over_unpriced"
                        rec["reason"] = (f"本次申请数量({q})超过未计价数量(计划量 {_r(it.planned_qty)} "
                                         f"- 已计价 {_r(it.priced_qty)} = {unpriced})")
                    else:
                        rec["kind"] = "will_fill"
                        rec["item"] = it
                        rec["qty"] = q
        recs.append(rec)

    not_found = sum(1 for r in recs if r["kind"] == "not_found")
    ambiguous = sum(1 for r in recs if r["kind"] == "ambiguous")
    bad_value = sum(1 for r in recs if r["kind"] == "bad_value")
    over_unpriced = sum(1 for r in recs if r["kind"] == "over_unpriced")
    blank = sum(1 for r in recs if r["kind"] == "blank")
    # 「全有或全无」：任一异常行 ⇒ 一行都不回填。部分回填会留下「一半新值、一半旧值」的
    # 界面状态，用户无法分辨哪些生效了 —— 与明细批量调整同一取舍。
    parsed = not (not_found or ambiguous or bad_value or over_unpriced)
    fills = ([schemas.PricingApplyImportRow(item_id=r["item"].id, qty=r["qty"])
              for r in recs if r["kind"] == "will_fill"] if parsed else [])
    log = [schemas.PricingApplyImportLogItem(
        row=r["ri"], material_code=r["code"] or None, name=r["name"], spec=r["spec"],
        qty=r["qty"], action=r["kind"], reason=r["reason"],
    ) for r in recs]
    return schemas.PricingApplyImportResult(
        parsed=parsed, total=total, filled=len(fills), blank=blank,
        not_found=not_found, ambiguous=ambiguous, bad_value=bad_value,
        over_unpriced=over_unpriced, rows=fills, log=log,
    )


# ------------------------- 读取辅助 -------------------------
async def build_supply_contract_read(db: AsyncSession, contract: models.SupplyContract) -> schemas.SupplyContractRead:
    items = (
        await db.execute(select(models.SupplyItem).where(
            models.SupplyItem.contract_id == contract.id,
            models.SupplyItem.deleted_at.is_(None),  # 0097：软删行不出现在合同详情
        ))
    ).scalars().all()
    mat_ids = {i.material_id for i in items}
    mats = (
        {m.id: m for m in (await db.execute(select(models.Material).where(models.Material.id.in_(mat_ids)))).scalars().all()}
        if mat_ids else {}
    )
    item_reads: List[schemas.SupplyItemRead] = []
    ordered_amount = Decimal(0)
    priced_amount = Decimal(0)
    # 编辑边界（P3/R-0231）：合同级「有无下游」+ 明细级「是否参与匹配」各一次查询，
    # 明细状态由 contract_rules.item_edit_state 统一派生（读侧与写侧同一函数）。
    has_downstream = (await contracts_downstream_map(
        db, side="supply", contract_ids=[contract.id]
    )).get(contract.id, False)
    for it in items:
        # 已下单金额（供货侧「已下单」取 delivered_qty）/ 已计价金额（priced_qty），均含税
        ordered_amount += (it.delivered_qty or 0) * it.unit_price * (1 + it.tax_rate)
        priced_amount += (it.priced_qty or 0) * it.unit_price * (1 + it.tax_rate)
        ir = schemas.SupplyItemRead.model_validate(it)
        ir.edit_state = item_edit_state(
            side="supply", item=it, contract_status=contract.status,
        )
        # 明细展示金额 = line_amount + rounding_adj（尾差补差，A-1 形态 2）
        ir.line_amount = display_line_amount(it)
        ir.material_code = mats[it.material_id].code if it.material_id in mats else None
        ir.material_brand = mats[it.material_id].brand if it.material_id in mats else None
        # ⚠️ 2026-09-12：原「明细级为空则回退物资库分类」分支已删除 —— 物资主数据不再携带
        #    四级分类（见 models/master.py）。各级分类（cate1~cateN）由上面的
        #    model_validate(it) 直接取自明细快照，本处无需任何回填。
        item_reads.append(ir)
    # 一次性回填 created_by → creator（username），供前端展示「创建人」
    await fill_creator(db, item_reads)
    # 已申请金额 + 待抵扣（净额入账口径，R-0203）：一条 helper 同时供
    # 合同详情 / 提交校验 / 提交弹窗展示，三处口径永不漂移。
    applied_amount, pending_deduct = await _applied_pending_supply(db, contract.id)
    # 已收款金额 = Σ 收款记录 amount（含税，实际回款）
    received_amount = await db.scalar(
        select(func.coalesce(func.sum(models.SupplyCollection.amount), 0.0)).where(
            models.SupplyCollection.contract_id == contract.id,
            models.SupplyCollection.voided_at.is_(None),  # R-0239 V4：作废行不算数
        )
    ) or 0.0
    cust = await db.get(models.Customer, contract.customer_id)
    return schemas.SupplyContractRead(
        **orm_columns(contract),
        items=item_reads,
        total_amount=float(_exact_total(items)),  # 合同总额 = round(Σ精确,2)（HALF_UP），A-1 形态 2
        ordered_amount=r2(ordered_amount),
        priced_amount=r2(priced_amount),
        applied_amount=r2(applied_amount),
        received_amount=r2(received_amount),
        pending_deduct_amount=r2(pending_deduct),
        customer_name=cust.name if cust else None,
        has_downstream=has_downstream,
    )


async def _build_supply_contract_reads_batch(db: AsyncSession, contracts) -> dict:
    """列表路径批量构建 SupplyContractRead（审计 P2：消除每合同 5 条 N+1）。

    与 ``build_supply_contract_read`` 逐合同逻辑**完全一致**（金额口径、分类回退、
    creator 回填规则不漂移），仅把取数改为列表级批量：
      - items / materials / customers：IN 子查询各 1 条；
      - applied（计价申请）/ received（收款）：GROUP BY contract_id 聚合各 1 条；
      - creator 回填：对全部明细一次 ``fill_creator``（其内部本就是 IN 批量）。
    总查询数固定 ~6 条，与合同数无关。

    Args:
        contracts: 已按可见性过滤的合同列表（可为空）。

    Returns:
        {contract.id: SupplyContractRead}。
    """
    contracts = list(contracts)
    if not contracts:
        return {}
    cids = [c.id for c in contracts]
    # items 一次性取回，按合同分组；同时收集物资 id
    items_by_contract: dict = {}
    mat_ids = set()
    for it in (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id.in_(cids),
            models.SupplyItem.deleted_at.is_(None),  # 0097：软删行不出现在列表富化
        )
    )).scalars().all():
        items_by_contract.setdefault(it.contract_id, []).append(it)
        if it.material_id:
            mat_ids.add(it.material_id)
    # 物资 / 客户：IN 批量各 1 条
    mats = (
        {m.id: m for m in (await db.execute(
            select(models.Material).where(models.Material.id.in_(mat_ids))
        )).scalars().all()}
        if mat_ids else {}
    )
    cust_ids = {c.customer_id for c in contracts if c.customer_id}
    customers = (
        {u.id: u for u in (await db.execute(
            select(models.Customer).where(models.Customer.id.in_(cust_ids))
        )).scalars().all()}
        if cust_ids else {}
    )
    # applied / pending_deduct / received：GROUP BY 聚合各 1 条（口径与单合同路径一致，R-0203 净额入账）
    ap_map = await _applied_pending_supply_batch(db, cids)
    received_map: dict[int, Decimal] = dict((await db.execute(
        select(
            models.SupplyCollection.contract_id,
            func.coalesce(func.sum(models.SupplyCollection.amount), 0.0),
        )
        .where(models.SupplyCollection.contract_id.in_(cids), models.SupplyCollection.voided_at.is_(None))  # R-0239 V4
        .group_by(models.SupplyCollection.contract_id)
    )).all())
    # 逐合同组装（纯内存，无 DB 往返）
    result: dict = {}
    all_item_reads: list = []
    # 编辑边界（P3/R-0231）：列表页批量取「合同有无下游」「明细是否参与匹配」各 1 条，
    # 明细状态逐行由 item_edit_state 派生 —— 查询数固定，不随合同数增长。
    down_map = await contracts_downstream_map(db, side="supply", contract_ids=cids)
    all_items = [it for c in contracts for it in items_by_contract.get(c.id, [])]
    for c in contracts:
        items = items_by_contract.get(c.id, [])
        ordered_amount = Decimal(0)
        priced_amount = Decimal(0)
        item_reads: List[schemas.SupplyItemRead] = []
        for it in items:
            # 已下单金额（供货侧「已下单」取 delivered_qty）/ 已计价金额（priced_qty），均含税
            ordered_amount += (it.delivered_qty or 0) * it.unit_price * (1 + it.tax_rate)
            priced_amount += (it.priced_qty or 0) * it.unit_price * (1 + it.tax_rate)
            ir = schemas.SupplyItemRead.model_validate(it)
            ir.edit_state = item_edit_state(
                side="supply", item=it, contract_status=c.status,
            )
            # 明细展示金额 = line_amount + rounding_adj（尾差补差，A-1 形态 2）
            ir.line_amount = display_line_amount(it)
            ir.material_code = mats[it.material_id].code if it.material_id in mats else None
            ir.material_brand = mats[it.material_id].brand if it.material_id in mats else None
            # ⚠️ 2026-09-12：原「回退物资库分类」分支已删除，同 build_supply_contract_read。
            item_reads.append(ir)
        cust = customers.get(c.customer_id) if c.customer_id else None
        _applied_c, _pending_c = ap_map.get(c.id, (0.0, 0.0))
        result[c.id] = schemas.SupplyContractRead(
            **orm_columns(c),
            items=item_reads,
            total_amount=float(_exact_total(items)),  # 合同总额 = round(Σ精确,2)（HALF_UP），A-1 形态 2
            ordered_amount=r2(ordered_amount),
            priced_amount=r2(priced_amount),
            applied_amount=r2(_applied_c),
            received_amount=r2(received_map.get(c.id, 0.0) or 0.0),
            pending_deduct_amount=r2(_pending_c),
            customer_name=cust.name if cust else None,
            has_downstream=down_map.get(c.id, False),
        )
        all_item_reads.extend(item_reads)
    # 一次性回填 created_by → creator（username）
    await fill_creator(db, all_item_reads)
    return result


# ------------------------- 合同 CRUD -------------------------

# 🔴 子路由聚合在 `app/main.py`（2026-12-06 导入环修复）。
#    原因同 purchase.py：父文件底部 include 子模块 + 子模块顶部反哺父文件 helper
#    = 导入环，子模块先被导入时直接半初始化报错。
#    原底部的 `_shipment_qty_columns` 再导出也已删除，消费方直接从
#    `app.routers.sup_shipment` 导入（唯一定义处）。
