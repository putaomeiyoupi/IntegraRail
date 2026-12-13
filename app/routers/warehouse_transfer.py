# -*- coding: utf-8 -*-
"""仓库调拨的 HTTP 入口（R-0310，2026-12-03）。

🔴 **本文件只做协议适配，禁止写任何业务逻辑。**

为什么单独成文件而不是留在 `warehouse.py`：
    两步调拨的发/收一度有**两份实现** —— `warehouse.py` 一份（API 走它）、
    `warehouse_movement.py` 一份（seed 走它）。P3 做作废回滚时差点只改一边。
    合并后实现只剩 `warehouse_movement.ship_movement / receive_movement`，
    本文件把「调拨的 HTTP 入口」也收进独立文件 ⇒ `warehouse.py` 里再搜不到 ship/receive，
    **想分叉都没有落笔的地方**（这比「加一条测试检测分叉」更结构性）。

seed 为什么还直接调 service：它在 CLI 里造数据，没有 HTTP 上下文（端口/认证），
自调接口只会绕得更远。它调的是**同一份实现**，不是第二个入口。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from .. import schemas
from ..database import get_db
from ..deps import get_current_user
from ..warehouse_movement import receive_movement, ship_movement
from . import warehouse as wh
# 读模型转换的唯一实现在 wh_transfer（不随父文件再导出，见 2026-12-06 导入环修复）
from .wh_transfer import _transfer_read
from .. import models

router = APIRouter(prefix="/warehouse", tags=["仓库调拨"])


@router.post("/transfers/{tid}/ship", response_model=schemas.TransferRead,
             dependencies=[Depends(wh._POST)])
async def ship_transfer(tid: int, db: AsyncSession = Depends(get_db),
                        user: models.User = Depends(get_current_user)):
    """发出：源仓扣减、成本锁定，单据进入「在途」。实现见 `warehouse_movement.ship_movement`。"""
    order = await ship_movement(db, tid, user.id)
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)


@router.post("/transfers/{tid}/receive", response_model=schemas.TransferRead,
             dependencies=[Depends(wh._POST)])
async def receive_transfer(tid: int, db: AsyncSession = Depends(get_db),
                           user: models.User = Depends(get_current_user)):
    """接收：在途转入目标仓，成本按发出时锁定值原额入账。实现见 `warehouse_movement.receive_movement`。"""
    order = await receive_movement(db, tid, user.id)
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)
