"""供货 / 采购合同「重新打开」（closed → 执行中，仅管理员）—— 走查 H-07 口径 A（2026-12-28）。

口径（`docs/review_ui_walkthrough_2026-12-28.md` §8 / 需求树 `R-0432`）：
  - 已关闭（closed）合同**只读**：`contract_acl.make_contract_dep` 对 `:write` 依赖统一拦截，
    下游写端点一律 400；管理员可在合同详情点「重新打开」恢复为执行中（active）。
  - 只接受 closed（其他状态 400，不把「重开」当万能改状态用）；回到 active 而非 draft；
  - 状态 before / after 由通用审计触发器写 `change_log`（带操作人），无需另写审计行；
  - 行锁与 PATCH 改状态同一把（FOR UPDATE），避免并发 reopen / 改状态交错。

为什么单独一个文件：两个 reopen 端点若留在 `sup_contract.py` / `pur_contract.py`，
会让本就贴着 800 行上限（门禁 C16 单文件行数）的 `sup_contract.py` 越线。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import CONTRACT_ACTIVE, CONTRACT_CLOSED, CONTRACT_STATUS_ZH
from ..contract_acl import ContractType, require_contract_permission
from ..database import get_db
from ..permissions import ADMIN_CODE, require_permission
from .purchase import build_purchase_contract_read
from .supply import build_supply_contract_read

supply_router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])
purchase_router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])


def _not_closed_detail(status: str) -> str:
    return "只有已关闭的合同可以重新打开（当前状态：" + CONTRACT_STATUS_ZH.get(status, status) + "）"


@supply_router.post(
    "/{cid}/reopen",
    response_model=schemas.SupplyContractRead,
    dependencies=[
        Depends(require_permission(ADMIN_CODE)),
        Depends(require_contract_permission("supply:write", ContractType.SUPPLY)),
    ],
    summary="重新打开已关闭的供货合同（仅管理员）",
)
async def reopen_supply_contract(cid: int, db: AsyncSession = Depends(get_db)):
    c = (
        await db.execute(
            select(models.SupplyContract).where(models.SupplyContract.id == cid).with_for_update()
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    if c.status != CONTRACT_CLOSED:
        raise HTTPException(status_code=400, detail=_not_closed_detail(c.status))
    c.status = CONTRACT_ACTIVE
    await db.commit()
    read = await build_supply_contract_read(db, c)
    read.can_write = True  # 本端点要求 ADMIN_CODE（管理员）
    return read


@purchase_router.post(
    "/{cid}/reopen",
    response_model=schemas.PurchaseContractRead,
    dependencies=[
        Depends(require_permission(ADMIN_CODE)),
        Depends(require_contract_permission("purchase:write", ContractType.PURCHASE)),
    ],
    summary="重新打开已关闭的采购合同（仅管理员）",
)
async def reopen_purchase_contract(cid: int, db: AsyncSession = Depends(get_db)):
    c = (
        await db.execute(
            select(models.PurchaseContract).where(models.PurchaseContract.id == cid).with_for_update()
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    if c.status != CONTRACT_CLOSED:
        raise HTTPException(status_code=400, detail=_not_closed_detail(c.status))
    c.status = CONTRACT_ACTIVE
    await db.commit()
    read = await build_purchase_contract_read(db, c)
    read.can_write = True  # 本端点要求 ADMIN_CODE（管理员）
    return read
