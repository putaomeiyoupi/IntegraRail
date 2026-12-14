"""Excel 导出接口（合同物资明细、物资库）。"""
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response as FastResponse
from sqlalchemy import select, distinct
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models
from ..permissions import require_permission
from ..contract_acl import make_contract_dep
from ..export_xlsx import (
    build_supply_items_xlsx,
    build_supply_items_adjust_xlsx,
    build_supply_items_pricing_xlsx,
    build_purchase_items_xlsx,
    build_purchase_items_adjust_xlsx,
    build_purchase_items_pricing_xlsx,
    build_materials_xlsx,
    build_materials_template_xlsx,
    build_supply_items_template_xlsx,
)

router = APIRouter(prefix="/export", tags=["导出"])

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(data: bytes, filename: str) -> Response:
    # filename 用 ASCII 兜底，避免中文编码问题；前端下载时按业务名另存
    return FastResponse(
        content=data,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _material_map(db: AsyncSession) -> dict:
    mats = (await db.execute(select(models.Material))).scalars().all()
    # ⚠️ 2026-09-12：不再返回 cate1~4 —— 物资主数据已移除四级分类（见 models/master.py）。
    #    供货导出的分类一律取明细级快照（SupplyItem.cate1~4），物资库不再是分类回退来源。
    return {m.id: {"code": m.code, "brand": m.brand, "unit": m.unit} for m in mats}


@router.get("/supply-contracts/{cid}", dependencies=[Depends(make_contract_dep("supply:read"))])
async def export_supply(cid: int, db: AsyncSession = Depends(get_db)):
    c = await db.get(models.SupplyContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),  # 0097：软删行不进导出
        )
    )).scalars().all()
    mats = await _material_map(db)
    data = await run_in_threadpool(build_supply_items_xlsx, c, items, mats)
    return _xlsx_response(data, "supply_items.xlsx")


@router.get("/supply-contracts/{cid}/adjust-template",
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def export_supply_adjust_template(cid: int, db: AsyncSession = Depends(get_db)):
    """下载「批量调整」模板：在导出的供货物资清单末列追加「调整后数量」（预填当前计划量）。

    用户修改该列后，通过供货合同详情的「批量调整」按钮导入即可批量调整合同计划数量。
    """
    c = await db.get(models.SupplyContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),  # 0097：软删行不进导出
        )
    )).scalars().all()
    mats = await _material_map(db)
    data = await run_in_threadpool(build_supply_items_adjust_xlsx, c, items, mats)
    return _xlsx_response(data, "supply_items_adjust_template.xlsx")


@router.get("/supply-contracts/{cid}/pricing-template",
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def export_supply_pricing_template(cid: int, db: AsyncSession = Depends(get_db)):
    """下载「计价申请」导入模板：供货明细导出列 + 末列「本次申请数量」（预填默认值）。

    用户修改该列后，在「计价申请」页点「导入Excel」上传，系统把数量回填到页面输入框
    （**不落库**），由用户核对金额后点「提交」。与 ``/export/supply-contracts/{cid}``
    逐列一致、仅多一列，故「先导出再自己补列」也能导入（解析按表头名定位）。
    """
    c = await db.get(models.SupplyContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),  # 0097：软删行不进导出
        )
    )).scalars().all()
    mats = await _material_map(db)
    data = await run_in_threadpool(build_supply_items_pricing_xlsx, c, items, mats)
    return _xlsx_response(data, "supply_items_pricing_template.xlsx")


@router.get("/purchase-contracts/{cid}", dependencies=[Depends(make_contract_dep("purchase:read"))])
async def export_purchase(cid: int, db: AsyncSession = Depends(get_db)):
    c = await db.get(models.PurchaseContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    items = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            models.PurchaseItem.deleted_at.is_(None),  # 0097：软删行不进导出
        )
    )).scalars().all()
    mats = await _material_map(db)
    data = await run_in_threadpool(build_purchase_items_xlsx, c, items, mats)
    return _xlsx_response(data, "purchase_items.xlsx")


@router.get("/purchase-contracts/{cid}/adjust-template",
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def export_purchase_adjust_template(cid: int, db: AsyncSession = Depends(get_db)):
    """下载「批量调整」模板：在导出的采购物资清单末列追加「调整后数量」（预填当前计划量）。"""
    c = await db.get(models.PurchaseContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    items = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            models.PurchaseItem.deleted_at.is_(None),  # 0097：软删行不进导出
        )
    )).scalars().all()
    mats = await _material_map(db)
    data = await run_in_threadpool(build_purchase_items_adjust_xlsx, c, items, mats)
    return _xlsx_response(data, "purchase_items_adjust_template.xlsx")


@router.get("/purchase-contracts/{cid}/pricing-template",
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def export_purchase_pricing_template(cid: int, db: AsyncSession = Depends(get_db)):
    """下载「计价申请」导入模板：采购明细导出列 + 末列「本次申请数量」（预填默认值）。

    约定与 ``/export/supply-contracts/{cid}/pricing-template`` 完全一致
    （采购已取消四级分类，故不含分类列）。
    """
    c = await db.get(models.PurchaseContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    items = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            models.PurchaseItem.deleted_at.is_(None),  # 0097：软删行不进导出
        )
    )).scalars().all()
    mats = await _material_map(db)
    data = await run_in_threadpool(build_purchase_items_pricing_xlsx, c, items, mats)
    return _xlsx_response(data, "purchase_items_pricing_template.xlsx")


@router.get("/purchase-items-template", dependencies=[Depends(require_permission("purchase:read"))])
async def export_purchase_items_template():
    """下载采购明细 Excel 导入模板（无需填写物资编码；采购已取消四级分类，故不含任何分类列）。"""
    data = await run_in_threadpool(build_supply_items_template_xlsx, include_cate=False)
    return _xlsx_response(data, "purchase_items_template.xlsx")


@router.get("/materials", dependencies=[Depends(require_permission("material:read"))])
async def export_materials(db: AsyncSession = Depends(get_db)):
    mats = (await db.execute(select(models.Material))).scalars().all()
    data = await run_in_threadpool(build_materials_xlsx, mats)
    return _xlsx_response(data, "materials.xlsx")


@router.get("/materials-template", dependencies=[Depends(require_permission("material:read"))])
async def export_materials_template(db: AsyncSession = Depends(get_db)):
    """下载物资导入模板（列：名称 / 型号规格 / 品牌 / 单位 / 类别 / 版本〔可选〕）。

    品牌 / 单位 / 类别 列附带已有内容下拉，并允许自行输入新值。
    """
    async def _distinct(col):
        rows = (await db.execute(
            select(distinct(col)).where(col.isnot(None))
        )).scalars().all()
        return [str(v).strip() for v in rows if str(v).strip()]

    brands = await _distinct(models.Material.brand)
    units = await _distinct(models.Material.unit)
    categories = await _distinct(models.Material.category)
    # 文件名用 ASCII（前端 exportXlsx 的 download 参数决定用户看到的名称）
    data = await run_in_threadpool(build_materials_template_xlsx, brands, units, categories)
    return _xlsx_response(data, "materials_template.xlsx")


@router.get("/supply-items-template", dependencies=[Depends(require_permission("supply:read"))])
async def export_supply_items_template():
    """下载供货明细 Excel 导入模板（无需填写物资编码；列：设备名称 / 型号规格 / 单位 / 计划量 / 单价(不含税) / 税率(%) / 备注）。"""
    data = await run_in_threadpool(build_supply_items_template_xlsx)
    return _xlsx_response(data, "supply_items_template.xlsx")
