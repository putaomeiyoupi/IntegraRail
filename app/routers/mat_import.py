"""/materials · Excel 导入（R-0338：从 materials.py 按域拆出）。"""
import io
import os
import re
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..helpers import read_import_excel
from ..numbering_alloc import allocate_no
from ..permissions import require_permission
from ..storage import exists as storage_exists, save_bytes, url_of
from ..system_trees import stage_material_category_leaf

from .materials import _norm_key
from .warehouse import MAX_IMPORT_ROWS

router = APIRouter(tags=["物资主数据"])

# 导入结果文件逻辑键前缀（经 app.storage 抽象读写，切对象存储后无需改）
_IMPORT_RESULT_PREFIX = "material_import_results"


# ------------------------- 物资 Excel 导入 -------------------------
# 导入列头映射（归一化后精确匹配）：名称 / 型号规格 / 品牌 / 单位 / 类别 / （旧模板遗留的）编码
# 批 2-D 查重键 = 归一化(名称) + 归一化(型号规格) + 归一化(品牌) 三元组；三字段任一为空 → 行级 failed。
# 编码列（旧模板）不再作为录入通道：检测到即显式忽略并记入 warnings（D14，不静默）。
_COL_ALIASES = {
    "name": ["名称", "名字", "物资名称", "name"],
    "spec": ["型号规格", "规格", "型号", "spec", "model"],
    "brand": ["品牌", "brand"],
    "unit": ["单位", "unit"],
    "category": ["类别", "分类", "category"],
    "code": ["编码", "物资编码", "code"],
    # P1 / B3a：版本列**可选**（旧模板没有这一列 ⇒ 缺省按 NULL 处理，不报错）
    "version": ["版本", "版本号", "version", "version_tag"],
    # v6 / D3：整件计量列**可选**（旧模板没有 ⇒ 缺省按 True 处理，与 DB server_default 一致）
    # 2026-12-28（走查 H-12）：导出模板的列名是「成品交付」而别名表只认「整件计量」⇒
    # 用户按模板第 7 列填「否」会被静默丢弃。模板列名（成品交付）与旧名（整件计量）都要认。
    "whole": ["成品交付", "成品交付取整", "整件计量", "是否整件", "整件", "is_whole_unit", "whole_unit"],
    # 2026-12-28（走查 M-05）：导出新增的「停用状态」列 —— 标「已停用」的行跳过不建
    "status": ["停用状态", "启用状态"],
    # 2026-12-29（走查 M-05 复核）：导出「记账模式」列此前只登记了别名从未读取 ⇒
    #   跨库/清库重导会把一物一码物资建成默认数量记账。现按列值落 tracking_mode。
    "tracking": ["记账模式", "计量模式"],
}

#: v6 逐编码「整件计量」的 Excel 取值口径（留空 = True，与列默认值一致）
_WHOLE_TRUE = {"是", "true", "1", "yes", "y", "整件", "whole"}
_WHOLE_FALSE = {"否", "false", "0", "no", "n", "可分割", "小数", "非整件"}


#: 记账模式列的取值口径（留空 = quantity，与模型默认 server_default 一致）
_TRACK_SERIAL = {"一物一码", "一物一码管理", "逐码", "逐码管理", "串号", "串号管理", "serial", "serial_no", "sn"}
_TRACK_QUANTITY = {"数量记账", "数量", "按数量", "数量管理", "quantity", "qty"}


def _parse_tracking_cell(v) -> tuple[str, bool]:
    """返回 ``(tracking_mode, 取值是否可识别)``；空值/无列按 quantity（与模型默认一致）。"""
    if v is None or str(v).strip() == "":
        return "quantity", True
    s = str(v).strip().lower()
    if s in _TRACK_SERIAL:
        return "serial", True
    if s in _TRACK_QUANTITY:
        return "quantity", True
    return "quantity", False


def _parse_whole_cell(v) -> tuple[bool, bool]:
    """返回 ``(is_whole_unit, 取值是否可识别)``；空值按 True（与 DB 默认一致）。"""
    if v is None or str(v).strip() == "":
        return True, True
    s = str(v).strip().lower()
    if s in _WHOLE_TRUE:
        return True, True
    if s in _WHOLE_FALSE:
        return False, True
    return True, False

def _norm_header(h: str) -> str:
    return (h or "").strip().replace(" ", "").lower()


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


def _write_import_result_file(orig_name: Optional[str], ws, header: List[str], log) -> str:
    """把导入逐行结果追加为原文件末尾两列（导入结果 / 分配编码），落盘并返回下载 URL。

    - 追加列起点取「表头宽与当前最大列的最大值 + 1」，不覆盖模板原有内容；
    - 每行至多一条日志（created/duplicate/failed），整行全空的静默行两列留空；
    - 结果文件**永久保留**（量小、文件名带时间戳不冲突；清理入口列为后续待办）。
    - P2-9：经 app.storage 抽象写入（逻辑键 material_import_results/{fname}），不再直写
      物理目录 —— 切对象存储后同样可下载，且本地目录与 app.config.UPLOAD_DIR 不再可能分叉。
    """
    # 结果文件列追加：表头写在工作表第 1 行（iter_rows 无参从物理第 1 行开始遍历，
    # 表头不在第 1 行会因「缺少名称列」400 拦截，故此处固定基准行 = 1，勿用 ws.min_row）。
    start_col = max(ws.max_column, len(header)) + 1
    ws.cell(row=1, column=start_col, value="导入结果")
    ws.cell(row=1, column=start_col + 1, value="分配编码")
    action_text = {"created": "成功新增", "duplicate": "重复排除", "failed": "行级失败"}
    for item in log:
        row_no = item.row  # log.row = Excel 物理行号（表头=1，数据从 2 起；iter_rows 无参从第 1 行遍历）
        ws.cell(row=row_no, column=start_col, value=action_text.get(item.action, item.action))
        if item.action == "created" and item.code:
            ws.cell(row=row_no, column=start_col + 1, value=item.code)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = os.path.splitext(os.path.basename(orig_name or "materials"))[0]
    stem = re.sub(r'[\\/:*?"<>|\s]+', "_", stem).strip("_") or "materials"
    key = f"{_IMPORT_RESULT_PREFIX}/{stem}_{ts}.xlsx"
    n = 1
    while storage_exists(key):  # 同一秒内重名则追加序号，避免互相覆盖
        n += 1
        key = f"{_IMPORT_RESULT_PREFIX}/{stem}_{ts}_{n}.xlsx"
    buf = io.BytesIO()
    ws.parent.save(buf)
    save_bytes(key, buf.getvalue())
    return url_of(key)
@router.post("/materials/import", response_model=schemas.MaterialImportResult,
             dependencies=[Depends(require_permission("material:write"))])
async def import_materials(file_obj: UploadFile = File(..., alias="file"), db: AsyncSession = Depends(get_db)):
    content = await read_import_excel(file_obj)  # P1-5：扩展名白名单 + 大小 413 + ZIP 魔数
    try:
        # 普通模式（非 read_only）加载：同一工作簿稍后可直接追加「导入结果/分配编码」列并存为结果文件
        # ⚠️ 解析是纯 CPU（2026-10-28 并发审计 C1）：必须走线程池，否则整段时间事件循环停摆，
        #    所有用户（含小程序）的请求一起排队。本函数后续还要拿 wb 回写结果，故只把
        #    load_workbook 与行物化丢进线程，不改成「返回 rows」的形态。
        wb = await run_in_threadpool(load_workbook, io.BytesIO(content), data_only=True)
    except Exception:
        raise HTTPException(status_code=400, detail="无法解析 Excel 文件，请上传 .xlsx 格式")

    ws = wb.active
    if ws is None:
        raise HTTPException(status_code=400, detail="Excel 文件无工作表")
    rows = await run_in_threadpool(list, ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(status_code=400, detail="Excel 文件为空")
    # B5-44：行数上限（与期初/库存导入同一常量）—— 每行 allocate_no 持 MATERIAL 编号行锁
    # 到唯一 commit，不限行数会让单请求长时间占锁阻塞其它物资新建/导入。
    if len(rows) - 1 > MAX_IMPORT_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"导入数据行 {len(rows) - 1} 行超过上限 {MAX_IMPORT_ROWS} 行，请拆分文件后分批导入",
        )
    header = [str(c).strip() if c is not None else "" for c in rows[0]]
    i_name = _col_index(header, _COL_ALIASES["name"])
    i_spec = _col_index(header, _COL_ALIASES["spec"])
    i_brand = _col_index(header, _COL_ALIASES["brand"])
    i_unit = _col_index(header, _COL_ALIASES["unit"])
    i_cat = _col_index(header, _COL_ALIASES["category"])
    # 版本列可选：旧模板（名称/型号规格/品牌/单位/类别）没有这一列 ⇒ i_ver = -1，全按 NULL
    i_ver = _col_index(header, _COL_ALIASES["version"])
    # v6 / D3：整件计量列同样可选（旧模板没有 ⇒ i_whole = -1，全按 True）
    i_whole = _col_index(header, _COL_ALIASES["whole"])
    i_status = _col_index(header, _COL_ALIASES["status"])      # 可选：各状态（已停用行跳过）
    i_mode = _col_index(header, _COL_ALIASES["tracking"])      # 可选：记账模式（留空/无列 ⇒ quantity）
    if i_name < 0:
        raise HTTPException(status_code=400, detail="缺少「名称」列，无法导入")
    if i_unit < 0:
        raise HTTPException(status_code=400, detail="缺少「单位」列，无法导入")
    if i_cat < 0:
        raise HTTPException(status_code=400, detail="缺少「类别」列，无法导入")

    warnings: List[str] = []
    if _col_index(header, _COL_ALIASES["code"]) >= 0:
        # D14：旧模板遗留「编码」列——显式忽略并在结果中说明，不静默、不拒绝（非结构性错误）
        warnings.append("检测到「编码」列：编码已改由系统自动分配，该列内容已忽略，不影响本次导入")

    existing = (await db.execute(select(models.Material))).scalars().all()
    # 批 2-D 查重键：归一化(名称) + 归一化(型号规格) + 归一化(品牌) + 归一化(版本) 四元组；
    # 空字段归一化为 ""（确定哨兵而非通配符，D12）→ 「同四元组且含空字段」也能正确判重。
    # ⚠️ 供需匹配 P1 / B1：第四维 version_tag 必须与手工新建/编辑同口径 —— 否则会出现
    #    「手工建不了（版本 A 已存在）、导入却能进」的分叉。
    # ⚠️ P1 / B3a：模板已支持**可选**「版本」列（旧模板没有该列 ⇒ 导入行版本按 NULL 处理，
    #    与手工不填版本等价）。
    seen: set = {
        (_norm_key(m.name), _norm_key(m.spec), _norm_key(m.brand), _norm_key(m.version_tag))
        for m in existing
    }

    log: List[schemas.MaterialImportLogItem] = []
    created = duplicates = failed = 0

    for ri, row in enumerate(rows[1:], start=2):  # ri = Excel 物理行号（iter_rows 无参从第 1 行遍历，表头=1 → 数据从 2 起）
        # 整行全空则静默忽略（不计入日志/统计）
        if all(c is None or str(c).strip() == "" for c in row):
            continue
        name = _cell(row, i_name)
        spec_raw = _cell(row, i_spec)
        brand_raw = _cell(row, i_brand)
        unit = _cell(row, i_unit)
        category = _cell(row, i_cat)
        # 版本列可选：trim 后限长 20（与版本列 VARCHAR(20) 对齐），空 → NULL
        ver_raw = _cell(row, i_ver) if i_ver >= 0 else None
        ver = (ver_raw or "").strip()[:20]
        # v6：逐编码整件计量（留空/无该列 ⇒ True）；填了但无法识别的值 ⇒ 该行 failed（不再按 True 静默创建）
        status_raw = _cell(row, i_status) if i_status >= 0 else None
        if status_raw is not None and str(status_raw).strip() in ("已停用", "停用", "inactive"):
            duplicates += 1
            log.append(schemas.MaterialImportLogItem(
                row=ri, name=name, spec=spec_raw, brand=brand_raw, action="duplicate",
                reason="该行「停用状态」为已停用：跳过不导入（停用物资不通过导入新建/恢复）"))
            continue
        track_raw = _cell(row, i_mode) if i_mode >= 0 else None
        tracking, track_ok = _parse_tracking_cell(track_raw)
        if not track_ok:
            # 2026-12-29（走查 M-05 复核 / 沿用 H-12 口径 A）：列存在但值不可识别 ⇒ 本行 failed
            failed += 1
            log.append(schemas.MaterialImportLogItem(
                row=ri, name=name, spec=spec_raw, brand=brand_raw, action="failed",
                reason=(f"「记账模式」值「{str(track_raw).strip()}」无法识别，"
                        "请填 一物一码/数量记账 或留空（留空按数量记账）")))
            continue
        whole_raw = _cell(row, i_whole) if i_whole >= 0 else None
        whole, whole_ok = _parse_whole_cell(whole_raw)
        if not whole_ok:
            # 2026-12-29（走查 H-12 口径 A）：列存在但值不可识别 ⇒ 本行 failed，不按默认值静默创建
            failed += 1
            log.append(schemas.MaterialImportLogItem(
                row=ri, name=name, spec=spec_raw, brand=brand_raw, action="failed",
                reason=(f"「整件计量/成品交付」值「{str(whole_raw).strip()}」无法识别，"
                        "请填 是/否/1/0 或留空（留空按整件）")))
            continue
        nk, sk, bk = _norm_key(name), _norm_key(spec_raw), _norm_key(brand_raw)
        uk = "" if (unit or "").strip() == "" else unit.strip()
        ck = "" if (category or "").strip() == "" else category.strip()

        # 行级失败：名称/型号规格/品牌/单位/类别 任一为空——只影响本行，不连坐整批
        missing = [lab for k, lab in (
            (nk, "名称"), (sk, "型号规格"), (bk, "品牌"), (uk, "单位"), (ck, "类别")
        ) if not k]
        if missing:
            failed += 1
            log.append(schemas.MaterialImportLogItem(
                row=ri, name=name, spec=spec_raw, brand=brand_raw, action="failed",
                reason="缺少必填字段：" + "、".join(missing)))
            continue

        key = (nk, sk, bk, _norm_key(ver))
        if key in seen:
            duplicates += 1
            log.append(schemas.MaterialImportLogItem(
                row=ri, name=name, spec=spec_raw, brand=brand_raw, action="duplicate",
                reason="名称+型号规格+品牌+版本与已有/本批物资重复（忽略大小写与空格），排除"))
            continue

        # 编码由后端分配（锁内最小未用号）。⚠️ 必须**逐行立即 db.add + flush**：
        # allocate_no 的锁内扫描走 SELECT 只读 DB，看不到未 flush 的会话内新行——
        # 若攒到循环结束才 add_all，同批第 2 行起会重复分到同一编码（commit 时唯一约束 500）。
        # flush 只落会话不提交，行锁仍持有到最终 commit()，互斥语义不受影响。
        code = await allocate_no(db, "MATERIAL")
        db.add(models.Material(
            code=code,
            name=name,
            spec=spec_raw or None,
            brand=brand_raw or None,
            unit=uk,
            category=ck,
            version_tag=ver or None,
            is_whole_unit=whole,
            tracking_mode=tracking,
        ))
        # D-19 物资树同步：导入产生的新类别同批暂存建叶（幂等；随导入最终 commit 提交）
        if ck:
            await stage_material_category_leaf(db, ck)
        await db.flush()
        seen.add(key)
        created += 1
        log.append(schemas.MaterialImportLogItem(
            row=ri, name=name, spec=spec_raw, brand=brand_raw, action="created",
            code=code, reason="新增（系统自动分配编码）"))

    if created:
        await db.commit()

    # 结果文件回写（best-effort：失败仅追加 warning，绝不反向影响已提交的导入结果）
    result_file_url = None
    try:
        result_file_url = _write_import_result_file(file_obj.filename, ws, header, log)
    except Exception as e:  # noqa: BLE001 附带产物，不允许它连坐导入
        warnings.append(f"结果文件生成失败：{e}")

    return schemas.MaterialImportResult(
        total=created + duplicates + failed,
        created=created,
        duplicates=duplicates,
        failed=failed,
        log=log,
        result_file_url=result_file_url,
        warnings=warnings,
    )
