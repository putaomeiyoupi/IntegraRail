"""导出 Excel（.xlsx）工具：合同物资清单与物资库。

所有导出表头统一使用最新命名：物资编码 / 设备名称 / 品牌 / 型号规格。
"""
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.worksheet.datavalidation import DataValidation

from .cate_levels import (  # 层级容量单一真源
    MAX_CATE_LEVEL, CATE_FIELDS, CATE_LABELS, cate_values, normalize_cates,
)

HEADER_FILL = PatternFill("solid", fgColor="2563EB")
HEADER_FONT = Font(color="FFFFFF", bold=True)
THIN = Side(style="thin", color="D1D5DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

# M12（2026-11-08）：导出行数上限；超限直接拒绝，避免超大结果集拖垮事务/内存。
MAX_EXPORT_ROWS = 50000
# Excel / WPS 会把以这些字符开头的文本当公式执行；仓库名/物资名/备注等用户可控
# 文本进入导出后须强制标记为字符串（data_type='s'），见 _write_sheet。
_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _supply_arrived_qty(it) -> Decimal:
    """供货明细的「已到货」量（v7 收口：只取 ``arrived_qty``）。

    v7 §5.2 起库存销售并入「从库存到货」，采购自动反推与从库存到货都累加
    ``arrived_qty``；旧列 ``sellable_qty`` 已退役（迁移 0037 清零），不再参与
    展示/导出/计价口径。采购侧同函数同式。

    ⚠️ 必须返回 **Decimal**：调用方直接与 ``it.delivered_qty``（NUMERIC ⇒ Decimal）
    做减法，返回 float 会在 ``Decimal - float`` 上抛 TypeError（实测导出 500）。
    """
    return Decimal(str(it.arrived_qty or 0))


def _enforce_export_row_limit(nrows: int) -> None:
    """导出行数上限（M12 单一真源）：超限抛 400，提示文案对所有导出路径一致。

    ``_write_sheet`` 与供货明细导入模板 builder 共用，避免后者直接 ``ws.append``
    写出超大数据集却绕过上限。
    """
    if nrows > MAX_EXPORT_ROWS:
        from fastapi import HTTPException  # 局部导入：保持本模块对 fastapi 的零顶层依赖
        raise HTTPException(
            status_code=400,
            detail=f"导出行数 {nrows} 超过上限 {MAX_EXPORT_ROWS} 行，请缩小筛选范围后重试",
        )


def _guard_formula_cells(cells) -> None:
    """单元格公式注入防护（M12 单一真源）：把以 = + - @ 开头的 str 单元格强制为字符串类型。

    Excel / WPS 会把这类文本当公式执行。仅命中 str 单元格，数值/日期类型不受影响；
    **不设置 border/alignment、不改写单元格值** ⇒ 普通（非公式前缀）数据的输出字节
    完全不变。``_write_sheet`` 与 ``build_supply_items_template_xlsx`` 两条写入路径共用，
    避免模板 builder 直接 ``ws.append`` 绕过防护。
    """
    for c in cells:
        if isinstance(c.value, str) and c.value.startswith(_FORMULA_PREFIXES):
            c.data_type = "s"


def _write_sheet(ws, headers, rows):
    rows = list(rows)
    _enforce_export_row_limit(len(rows))
    ws.append(headers)
    for c in ws[1]:
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BORDER
    for r in rows:
        ws.append(r)
        row_cells = ws[ws.max_row]
        for c in row_cells:
            c.border = BORDER
            c.alignment = Alignment(horizontal="left", vertical="center")
        _guard_formula_cells(row_cells)  # 公式注入防护走共用 helper
    # 列宽自适应（中文按 2 个字符宽估算）
    for col in ws.columns:
        width = 8
        for c in col:
            if c.value is not None:
                txt = str(c.value)
                w = sum(2 if ord(ch) > 127 else 1 for ch in txt)
                width = max(width, w)
        ws.column_dimensions[col[0].column_letter].width = min(width + 3, 32)
    ws.freeze_panes = "A2"


def _to_bytes(wb: Workbook) -> bytes:
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def build_supply_items_xlsx(contract, items, mats):
    """供货合同物资明细导出。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "供货物资清单"
    headers = [*CATE_LABELS, "物资编码", "设备名称", "品牌", "型号规格", "单位",
               "计划量", "单价(不含税)", "税率", "已下单", "未下单", "已到货", "未到货", "已移交", "未移交", "已计价数量", "未计价数量", "含税总价"]
    # 各级分类直接取明细快照（物质库已无分类可回退，见 models/master.py）；
    # 层级数由 CATE_FIELDS 派生，勿手写 cate1..cateN。
    # ⚠️ 过 normalize_cates：历史脏数据存过占位文本 '（未选）'，导出不应该把它当成分类名带出去。
    rows = [[
        *normalize_cates(cate_values(it)),
        mats.get(it.material_id, {}).get("code"),
        it.name,
        mats.get(it.material_id, {}).get("brand"),
        it.spec,
        it.unit,
        it.planned_qty, it.unit_price, it.tax_rate,
        it.delivered_qty, (it.planned_qty or 0) - (it.delivered_qty or 0),
        _supply_arrived_qty(it), (it.delivered_qty or 0) - _supply_arrived_qty(it),
        it.transferred_qty, _supply_arrived_qty(it) - (it.transferred_qty or 0),
        # ⚠️ 2026-09-16 修正：此处原写死为 ``0, (it.planned_qty or 0)``，导致导出的
        #    「已计价数量」恒为 0、「未计价数量」恒等于计划量（采购侧同列一直取真实
        #    priced_qty，属**单侧遗漏**）。计价基线错误会让用户误判「每行还剩多少可申请」。
        #    口径 = number_checks._pricing_guard 的 unpriced（计划量 − 已计价），两侧同源。
        it.priced_qty or 0, (it.planned_qty or 0) - (it.priced_qty or 0),
        it.line_amount,
    ] for it in items]
    _write_sheet(ws, headers, rows)
    return _to_bytes(wb)


def build_supply_items_adjust_xlsx(contract, items, mats):
    """批量调整模板：在供货明细导出列基础上，末列追加「调整后数量」（预填当前计划量）。

    用户在导出的 Excel 上直接修改「调整后数量」列，再导入即可批量调整合同计划数量。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "供货物资清单(批量调整)"
    headers = [*CATE_LABELS, "物资编码", "设备名称", "品牌", "型号规格", "单位",
               "计划量", "单价(不含税)", "税率", "已下单", "未下单", "已到货", "未到货", "已移交", "未移交", "已计价数量", "未计价数量", "含税总价", "调整后数量"]
    # 分类列与 build_supply_items_xlsx 同源（CATE_FIELDS 派生），保证两个导出模板列序一致；
    # 同样过 normalize_cates 滤掉占位脏值。
    rows = [[
        *normalize_cates(cate_values(it)),
        mats.get(it.material_id, {}).get("code"),
        it.name,
        mats.get(it.material_id, {}).get("brand"),
        it.spec,
        it.unit,
        it.planned_qty, it.unit_price, it.tax_rate,
        it.delivered_qty, (it.planned_qty or 0) - (it.delivered_qty or 0),
        _supply_arrived_qty(it), (it.delivered_qty or 0) - _supply_arrived_qty(it),
        it.transferred_qty, _supply_arrived_qty(it) - (it.transferred_qty or 0),
        (it.priced_qty or 0), (it.planned_qty or 0) - (it.priced_qty or 0),   # B3-02
        it.line_amount,
        it.planned_qty,  # 预填当前计划量，便于修改
    ] for it in items]
    _write_sheet(ws, headers, rows)
    return _to_bytes(wb)


#: 采购明细导出列 = 批量调整模板 / 计价模板的**共同前缀**（模板 = 本列表 + 各自末列）。
#: ⚠️ 三处必须逐列同名同序：`tests/api/test_pricing_apply_import.py::
#:    test_purchase_template_equals_export_plus_qty_column` 钉着这条不变量 ——
#:    增删列只改这里，不要在某个构造函数里单独加（2026-12-13 单位三列就是这么漂的）。
PURCHASE_ITEM_EXPORT_HEADERS = [
    "物资编码", "设备名称", "品牌", "型号规格", "单位",
    "计划量", "单价(不含税)", "税率",
    "已下单", "未下单", "已到货", "未到货",
    "已计价数量", "未计价数量", "已付金额", "含税总价",
]


def _purchase_item_export_row(it, mats) -> list:
    """一行采购明细的导出行（列序与 :data:`PURCHASE_ITEM_EXPORT_HEADERS` 严格对齐）。"""
    m = mats.get(it.material_id, {})
    return [
        m.get("code"),
        it.name,
        m.get("brand"),
        it.spec,
        it.unit,                       # = 物料码库存单位（终局 A）
        it.planned_qty, it.unit_price, it.tax_rate,
        it.ordered_qty, (it.planned_qty or 0) - (it.ordered_qty or 0),
        it.arrived_qty, (it.ordered_qty or 0) - (it.arrived_qty or 0),
        it.priced_qty or 0, (it.planned_qty or 0) - (it.priced_qty or 0),
        it.paid_amount, float(it.line_amount or 0),
    ]


def build_purchase_items_xlsx(contract, items, mats):
    """采购合同物资明细导出（已计价/未计价；以「已付金额」对应供货侧的「已移交/未移交」）。

    ⚠️ 采购已取消四级分类，故**不含任何分类列**（供货 build_supply_items_xlsx 仍保留全部
       MAX_CATE_LEVEL 级）。批量调整回导按表头名定位列（_col_index），少若干列不影响匹配。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "采购物资清单"
    rows = [_purchase_item_export_row(it, mats) for it in items]
    _write_sheet(ws, PURCHASE_ITEM_EXPORT_HEADERS, rows)
    return _to_bytes(wb)


def build_purchase_items_adjust_xlsx(contract, items, mats):
    """采购明细批量调整模板：在采购明细导出列基础上，末列追加「调整后数量」（预填当前计划量）。

    ⚠️ 与 build_purchase_items_xlsx 一致：采购已取消四级分类，不含任何分类列。
    ⚠️ 前缀列必须与导出逐列一致（共享 :data:`PURCHASE_ITEM_EXPORT_HEADERS`）：回导按表头名
       定位，前缀一旦漂移会出现「列在、值空」的静默错位。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "采购物资清单(批量调整)"
    headers = PURCHASE_ITEM_EXPORT_HEADERS + ["调整后数量"]
    rows = [_purchase_item_export_row(it, mats) + [it.planned_qty] for it in items]
    _write_sheet(ws, headers, rows)
    return _to_bytes(wb)


def _pricing_default_qty(item) -> float:
    """计价申请「本次申请数量」的默认值 = ``已到货 − 已计价``，下限 0。

    ⚠️ 必须与前端 ``frontend/js/pricing_apply.js::stats`` **未编辑分支**的公式同口径：
       用户在网页上不做任何输入时，呈现与提交的就是这个值。模板预填它，
       才能保证「下载模板 → 原样导入 → 提交」与「什么都不做直接提交」结果一致。
    ⚠️ **夹到 0 而非原样输出**：``PricingApplyRow.qty`` / ``PurchasePricingApplyRow.qty``
       都带 ``ge=0`` 约束，而「已计价 > 已到货」在异常数据下会产生负余量。
       若预填负数，用户原样导回会被判「数量非法」并**整批拒绝** —— 那是数据异常，
       不该以「用户填错了」的形态呈现。夹到 0 的语义 = 该行当前无可申请余量。
    """
    try:
        _arrived = float(item.arrived_qty or 0)
        return max(0.0, round(_arrived - float(item.priced_qty or 0), 4))
    except (TypeError, ValueError):
        return 0.0


def build_supply_items_pricing_xlsx(contract, items, mats):
    """供货合同「计价申请」导入模板：供货明细导出列 + 末列「本次申请数量」（预填默认值）。

    用途：用户在「计价申请」页点「下载导入模板」，逐行核对/修改末列后上传，
    系统把数量**回填到页面**（不落库），由用户核对金额后点「提交」。

    ⚠️ 列序列与 :func:`build_supply_items_xlsx` **逐列一致**、仅末列多一项，
       因此「先点导出 Excel、再自己补一列」与「直接下载本模板」得到的表头完全相同，
       解析端按**表头名**定位列（不依赖列序），两种来源都能导入。
    ⚠️ 分类列与其它导出同源（``CATE_FIELDS`` 派生 + ``normalize_cates`` 滤占位脏值），
       勿手写 cate1..cateN，否则提高层级上限时会静默错位。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "供货计价申请导入"
    headers = [*CATE_LABELS, "物资编码", "设备名称", "品牌", "型号规格", "单位",
               "计划量", "单价(不含税)", "税率", "已下单", "未下单", "已到货", "未到货", "已移交", "未移交", "已计价数量", "未计价数量", "含税总价", "本次申请数量"]
    rows = [[
        *normalize_cates(cate_values(it)),
        mats.get(it.material_id, {}).get("code"),
        it.name,
        mats.get(it.material_id, {}).get("brand"),
        it.spec,
        it.unit,
        it.planned_qty, it.unit_price, it.tax_rate,
        it.delivered_qty, (it.planned_qty or 0) - (it.delivered_qty or 0),
        _supply_arrived_qty(it), (it.delivered_qty or 0) - _supply_arrived_qty(it),
        it.transferred_qty, _supply_arrived_qty(it) - (it.transferred_qty or 0),
        it.priced_qty or 0, (it.planned_qty or 0) - (it.priced_qty or 0),
        it.line_amount,
        _pricing_default_qty(it),
    ] for it in items]
    _write_sheet(ws, headers, rows)
    return _to_bytes(wb)


def build_purchase_items_pricing_xlsx(contract, items, mats):
    """采购合同「计价申请」导入模板：采购明细导出列 + 末列「本次申请数量」（预填默认值）。

    ⚠️ 与 :func:`build_purchase_items_xlsx` 一致：采购已取消四级分类，**不含任何分类列**。
    其余约定（列序逐列一致 / 预填口径 / 按表头名定位）同 :func:`build_supply_items_pricing_xlsx`。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "采购计价申请导入"
    headers = PURCHASE_ITEM_EXPORT_HEADERS + ["本次申请数量"]
    rows = [_purchase_item_export_row(it, mats) + [_pricing_default_qty(it)] for it in items]
    _write_sheet(ws, headers, rows)
    return _to_bytes(wb)


def build_materials_xlsx(materials):
    """物资库导出。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "物资库"
    # 2026-12-28（走查 M-05）：补「版本 / 记账模式 / 停用状态」三列 ——
    #   此前导出缺列，带版本物资再导入会被当无版本新增（重复）；停用/记账模式也无法核对。
    headers = ["编码", "名称", "型号规格", "品牌", "单位", "类别", "成品交付", "版本", "记账模式", "停用状态"]
    # v6 / D3：逐编码标志随导出回带（"是"/"否"），改完后可直接拿这份 Excel 走导入解析
    rows = [[m.code, m.name, m.spec, m.brand, m.unit, m.category,
             "否" if m.is_whole_unit is False else "是",
             m.version_tag or "",
             "一物一码" if (getattr(m, "tracking_mode", None) == "serial") else "数量记账",
             "已停用" if getattr(m, "is_active", True) is False else "在用"] for m in materials]
    _write_sheet(ws, headers, rows)
    return _to_bytes(wb)


def _distinct(values):
    """去重并剔除空值，保持出现顺序。"""
    seen = set()
    out = []
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def build_materials_template_xlsx(brands=None, units=None, categories=None):
    """物资 Excel 导入模板（仅表头，编码由系统自动生成，导入时按「名称+型号规格+品牌+版本」去重）。

    品牌 / 单位 / 类别 列附带下拉选择（含系统已有内容），并允许自行输入新值。
    「版本」（P1 / B3a）是**可选**列：同名+同规格+同品牌的两代配比靠它共存；
    留空 = 无版本，与手工新建不填版本等价。
    「整件计量」（v6 / D3）同为**可选**列：填「是 / 否」，留空默认「是」＝
    由采购到货散件反推整件时派生数量只取整数；「否」允许小数。这是每个物资编码
    各自的属性，不是系统级开关。
    「记账模式」（2026-12-29 走查 M-05 复核）同为**可选**末列（H）：填「一物一码 / 数量记账」，
    留空默认「数量记账」；供跨库建档时直接导入一物一码物资（与导出列回灌同口径）。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "物资导入模板"
    headers = ["名称", "型号规格", "品牌", "单位", "类别", "版本", "成品交付", "记账模式"]
    _write_sheet(ws, headers, [])

    # 各列已有候选值（去重、去空）
    opt_values = {
        "品牌": _distinct(brands or []),
        "单位": _distinct(units or []),
        "类别": _distinct(categories or []),
    }
    # 仅当确实存在候选时才加下拉
    col_letter = {"品牌": "C", "单位": "D", "类别": "E"}
    if any(opt_values.values()):
        opt = wb.create_sheet("选项")
        opt.sheet_state = "hidden"  # 隐藏候选来源表
        src_col = {"品牌": "A", "单位": "B", "类别": "C"}
        for key in ("品牌", "单位", "类别"):
            vals = opt_values[key]
            if not vals:
                continue
            sc = src_col[key]
            for i, v in enumerate(vals, start=1):
                opt[f"{sc}{i}"] = v
            ref = f"'选项'!${sc}$1:${sc}${len(vals)}"
            dv = DataValidation(type="list", formula1=f"={ref}", allow_blank=True)
            # 允许自行输入：关闭错误提示，不在列表中的值也能录入
            dv.showErrorMessage = False
            dv.showInputMessage = True
            dv.promptTitle = key
            dv.prompt = "可从下拉选择已有内容，也可直接输入新值"
            ws.add_data_validation(dv)
            dv.add(f"{col_letter[key]}2:{col_letter[key]}1000")
    # v6 / D3：「成品交付」列固定为第 7 列（G；原「整件计量」）；导入按**表头名**识别（别名同时认 成品交付/整件计量），提供 是/否 下拉并允许留空
    dv_whole = DataValidation(type="list", formula1='"是,否"', allow_blank=True)
    dv_whole.showErrorMessage = False
    dv_whole.showInputMessage = True
    dv_whole.promptTitle = "成品交付"
    dv_whole.prompt = "是＝散件反推整件时数量取整；否＝允许小数；留空默认「是」"
    ws.add_data_validation(dv_whole)
    dv_whole.add("G2:G1000")
    # 2026-12-29（走查 M-05 复核）：末列 H「记账模式」可选下拉（放末列不移动既有列位）
    dv_track = DataValidation(type="list", formula1='"一物一码,数量记账"', allow_blank=True)
    dv_track.showErrorMessage = False
    dv_track.showInputMessage = True
    dv_track.promptTitle = "记账模式"
    dv_track.prompt = "一物一码＝逐码台账；数量记账＝按数量；留空默认「数量记账」"
    ws.add_data_validation(dv_track)
    dv_track.add("H2:H1000")
    return _to_bytes(wb)


# 供货明细导入模板表头（无需填写物资编码；系统按「设备名称 + 型号规格」自动匹配物资库填码）
# 各级分类为可选列、置于最左侧：填写后随导入同步到「分类」主数据（仅新增不存在的项）。
# ⚠️ 分类列由 CATE_LABELS **派生**（层级容量单一真源 = app/cate_levels.py）—— **勿手写**
#    「一级分类」…「四级分类」字面量：手写会在提高上限时与之脱节，表现为新级别列识别不到。
#
# 2026-09-13 追加「原表格行号」（位于「备注」之后、**恒为末列**）：
#   承载源表（外部工程设备清单）中的**物理行号**，用于导入后回溯「这条明细来自源表第几行」。
#   - 由 `scripts/price_list_to_supply_import.py` 在转换时自动填入；手工填模板时可留空。
#   - 落库到 `SupplyItem.src_row_no`（可空 INTEGER），明细页最左列展示。
#   - ⚠️ 列**顺序**即语义：本列表是模板列序的**单一真源**，
#     `scripts/price_list_to_supply_import.py` 的 `TAIL_FIELDS` / `IDX_*` 与它逐列对齐，
#     改这里必须同步改脚本（脚本侧有「表头逐字一致」自检会当场暴露）。
SUPPLY_ITEM_IMPORT_HEADERS = [*CATE_LABELS,
                              "设备名称", "型号规格", "单位",
                              "计划量", "单价(不含税)", "税率(%)", "备注", "原表格行号"]


def build_supply_items_template_xlsx(rows=None, include_cate: bool = True):
    """供货 / 采购明细 Excel 导入模板。

    - rows 为空：生成空白模板（仅表头），供用户按格式填写后上传。
      模板**无需填写物资编码**，系统会按「设备名称 + 型号规格」自动匹配物资库已有物资并填码。
      可选列「一级分类~N级分类」（N = MAX_CATE_LEVEL，当前为 6）：
      填写后随导入同步到「分类」主数据（仅新增不存在的项）。
    - rows 非空：生成「未匹配物资清单」——把未能匹配到物资库的行原样列出
      （设备名称 / 型号规格 / 单位 / [各级分类] / 计划量 / 单价(不含税) / 税率(%) / 备注 / 原表格行号），
      供补全到物资库（获得编码）后重新导入明细。
      rows 元素字段：name / spec / unit / cate1..cateN（按 CATE_FIELDS 顺序）/
      planned_qty / unit_price / tax_rate / remark / src_row_no

    Args:
        rows: 预填行数据；None/空 表示生成空白模板。
        include_cate: 是否包含「一级分类~N级分类」共 MAX_CATE_LEVEL 列。
            ⚠️ **默认必须为 True** —— 供货侧两处调用不传参，行为逐字节不变（红线）。
            采购侧已取消四级分类，其两处调用显式传 ``include_cate=False``。

    Returns:
        bytes: xlsx 文件字节流。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "供货明细导入"
    # ⚠️ 切片位置由 len(CATE_FIELDS) 派生，**不要写死 [4:]** —— 提高层级上限时会静默错位
    headers = (SUPPLY_ITEM_IMPORT_HEADERS if include_cate
               else SUPPLY_ITEM_IMPORT_HEADERS[len(CATE_FIELDS):])
    _write_sheet(ws, headers, [])
    if rows:
        rows = list(rows)
        # M12：模板数据行同样受行数上限约束，与 _write_sheet 抛「同样的 400」。
        _enforce_export_row_limit(len(rows))
        for r in rows:
            cate_cells = [r.get(f) or "" for f in CATE_FIELDS] if include_cate else []
            ws.append(cate_cells + [
                r.get("name") or "",
                r.get("spec") or "",
                r.get("unit") or "",
                r.get("planned_qty") if r.get("planned_qty") is not None else "",
                r.get("unit_price") if r.get("unit_price") is not None else "",
                r.get("tax_rate") if r.get("tax_rate") is not None else "",
                r.get("remark") or "",
                # 「原表格行号」：源表物理行号（1-based）。无值写空串而非 0 —— 0 会被误读成
                # 「第 0 行」这种不存在的行号；空串在导入侧被 _int_or_none 归一为 None。
                r.get("src_row_no") if r.get("src_row_no") is not None else "",
            ])
            # M12：数据行直接 ws.append 绕过了 _write_sheet 的公式防护，这里补上同一
            # 防护（只处理公式前缀 → data_type='s'）。**不加 border/alignment**：模板数据行
            # 原本就没有样式，补样式会改变视觉输出；普通（非公式前缀）数据字节保持不变。
            _guard_formula_cells(ws[ws.max_row])
    return _to_bytes(wb)


# ============================== 仓库（2026-11-08，R-0260 / R-0262） ==============================
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def xlsx_response(data: bytes, filename: str):
    """统一的 xlsx 下载响应（Content-Disposition 用 ASCII 名，前端另存时改名）。"""
    from fastapi.responses import Response as FastResponse

    return FastResponse(
        content=data,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _num(v):
    """数值单元格：Decimal/float → float，None 留空（**不要写 0**：0 与"没有数"是两件事）。"""
    if v is None:
        return ""
    try:
        return float(v)
    except (TypeError, ValueError):
        return ""


def build_stock_balances_xlsx(rows):
    """库存总览导出。

    ``rows`` = ``[(StockBalance, warehouse_name, warehouse_code, location_code, Material,
    owner_type, owner_name, is_virtual), ...]``（与 ``GET /warehouse/stock`` 的 select 同序）。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "库存总览"
    headers = ["仓库编码", "仓库", "所有者类型", "库位", "物资编码", "设备名称", "型号规格",
               "单位", "数量", "金额", "待检量", "待检金额", "加权单价", "记账口径", "更新时间"]
    # R-0327：口径列是**必需的**，不是装饰 —— serial 的金额是个别计价，quantity 是移动加权，
    #   两者放在同一张表里可以看，但**不能相加后当"库存金额"比较**（口径不同）。
    _mode_label = {"serial": "个别计价", "quantity": "移动加权"}
    owner_label = {"self": "我方", "customer": "客户", "supplier": "供应商", "other": "其他"}
    out = []
    for bal, wh_name, wh_code, loc_code, mat, owner_type, owner_name, _is_virtual in rows:
        qty = _num(bal.qty)
        amount = _num(bal.amount)
        pending_qty = _num(getattr(bal, "pending_qty", 0) or 0)
        pending_amount = _num(getattr(bal, "pending_amount", 0) or 0)
        # 供应商仓是「采购发出量」台账（余额为负）⇒ 导出取绝对值，与界面同口径
        if owner_type == "supplier":
            qty = abs(qty or 0)
            amount = abs(amount or 0)
        avg = (abs(amount or 0) / abs(qty)) if qty else None
        out.append([
            wh_code, wh_name,
            owner_label.get(owner_type or "self", owner_type or ""),
            loc_code or "", mat.code, mat.name, mat.spec or "", mat.unit or "",
            qty, amount, pending_qty, pending_amount, avg,
            _mode_label.get((getattr(mat, "tracking_mode", None) or "quantity"), "移动加权"),
            bal.updated_at.strftime("%Y-%m-%d %H:%M") if bal.updated_at else "",
        ])
    _write_sheet(ws, headers, out)
    return _to_bytes(wb)


def build_stock_moves_xlsx(rows, op_names=None):
    """库存流水导出。

    ``rows`` = ``[(StockMove, warehouse_name, warehouse_code, location_code, Material), ...]``
    ``op_names`` = ``{user_id: 姓名}``（经手人；由路由层批量查，builder 不碰 DB）。
    """
    from .models.warehouse import MOVE_BIZ_TYPES  # 局部导入：仅用于标签兜底

    op_names = op_names or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "库存流水"
    headers = ["时间", "仓库编码", "仓库", "库位", "物资编码", "设备名称", "型号规格", "单位",
               "业务类型", "数量变动", "金额变动", "结存数量", "结存金额", "单据类型",
               "单据号", "来源单号", "经手人", "备注"]
    # 业务类型中文名与 routers/warehouse.py::_MOVE_BIZ_LABELS 同源口径；
    # 这里不 import 路由（会循环），改用模型常量列表做「是否已知」判断 + 原始值兜底。
    labels = {
        "init": "期初", "in_purchase": "采购入库", "in_return": "退货入库", "in_other": "其他入库",
        "in_sale": "客户入库", "out_purchase": "采购发出", "out_project": "项目出库",
        "out_sale": "销售出库", "out_scrap": "报废出库", "out_other": "其他出库",
        "transfer_out": "调拨发出", "transfer_in": "调拨接收", "transfer_void": "调拨冲销",
        "inbound_void": "入库冲销", "outbound_void": "出库冲销", "stocktake_adjust": "盘点调整",
        "out_assemble": "组装耗用", "in_assemble": "组装产出",
        "inspect_release": "检验放行",
    }
    doc_labels = {"inbound": "入库单", "outbound": "出库单", "transfer": "调拨单",
                  "movement": "移动单", "stocktake": "盘点单", "init_import": "期初导入"}
    out = []
    for mv, wh_name, wh_code, loc_code, mat in rows:
        out.append([
            mv.occurred_at.strftime("%Y-%m-%d %H:%M") if mv.occurred_at else "",
            wh_code, wh_name, loc_code or "",
            mat.code, mat.name, mat.spec or "", mat.unit or "",
            labels.get(mv.biz_type) or (mv.biz_type if mv.biz_type in MOVE_BIZ_TYPES else mv.biz_type),
            _num(mv.qty_delta), _num(mv.amount_delta), _num(mv.balance_qty), _num(mv.balance_amount),
            doc_labels.get(mv.doc_type or "", mv.doc_type or ""),
            mv.doc_no or "", mv.source_no or "",
            op_names.get(int(mv.operator_id)) if mv.operator_id else "",
            mv.remark or "",
        ])
    _write_sheet(ws, headers, out)
    return _to_bytes(wb)


def build_stocktake_xlsx(order, items, warehouse_name=None):
    """盘点表导出（含账面/初盘/复盘/最终/差异与原因，供线下签字留档）。

    ``items`` = ``list[schemas.StocktakeItemRead]``（字段已由 ``_stocktake_read`` 补齐）。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "盘点表"
    headers = ["序号", "物资编码", "设备名称", "单位", "库位",
               "账面数量", "初盘数量", "复盘数量", "最终数量", "差异数量", "差异金额", "差异原因"]
    out = []
    for i, row in enumerate(items, start=1):
        out.append([
            i, row.material_code or "", row.material_name or "", row.unit or "",
            row.location_code or "",
            _num(row.book_qty), _num(row.count_qty), _num(row.recheck_qty), _num(row.final_qty),
            _num(row.diff_qty), _num(row.diff_amount), row.diff_reason or "",
        ])
    _write_sheet(ws, headers, out)
    # 单头信息写在第二张表（不破坏明细表的列结构，便于再导入核对）
    meta = wb.create_sheet("盘点单信息")
    _write_sheet(meta, ["项目", "值"], [
        ["盘点单号", order.order_no],
        ["仓库", warehouse_name or ""],
        ["范围", "全仓" if order.scope_type == "all" else "按物料"],
        ["状态", order.status],
        ["初盘时间", order.counted_at.strftime("%Y-%m-%d %H:%M") if order.counted_at else ""],
        ["调账时间", order.posted_at.strftime("%Y-%m-%d %H:%M") if order.posted_at else ""],
    ])
    return _to_bytes(wb)


def build_stock_import_template_xlsx(warehouses=None, materials=None):
    """期初库存导入模板（R-0260）。

    列：仓库编码 / 仓库名称（校验用，可空）/ 库位编码 / 物资编码 / 数量 / 金额 / 备注。
    - **物资编码**是唯一匹配依据（期初导入不做模糊匹配：错配比不导更危险）；
    - 仓库编码必填、库位编码在启用库位的仓里必填；
    - 金额留空按 0 计（入库金额为 0 会让加权单价被拉低，故模板里给一句提示）。
    另附「填写说明」与「现有仓库/物资」两张参考表，避免用户去猜编码。
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "期初库存"
    _write_sheet(ws, ["仓库编码", "仓库名称", "库位编码", "物资编码", "数量", "金额", "备注"], [])
    tip = wb.create_sheet("填写说明")
    _write_sheet(tip, ["字段", "说明"], [
        ["仓库编码", "必填。填仓库档案里的编码（见「仓库清单」表）"],
        ["仓库名称", "可空。仅用于人工核对，导入时以编码为准"],
        ["库位编码", "该仓启用了库位管理时必填；未启用则留空"],
        ["物资编码", "必填。必须是物资库已存在的编码（见「物资清单」表）"],
        ["数量", "必填，可带小数。**这是目标结存数，不是增量**：重复导入不会叠加"],
        ["金额", "可空（按 0 计）。期初建账建议填成本金额，否则加权单价会被拉低"],
        ["备注", "可空，会写进对应流水"],
    ])
    if warehouses:
        wh = wb.create_sheet("仓库清单")
        _write_sheet(wh, ["编码", "名称", "类型", "启用库位", "状态"],
                     [[w.code, w.name, w.warehouse_type,
                       "是" if w.location_enabled else "否",
                       "启用" if w.is_active else "停用"] for w in warehouses])
    if materials:
        mt = wb.create_sheet("物资清单")
        _write_sheet(mt, ["编码", "名称", "型号规格", "单位"],
                     [[m.code, m.name, m.spec or "", m.unit or ""] for m in materials])
    return _to_bytes(wb)
