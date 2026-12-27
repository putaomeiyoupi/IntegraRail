# -*- coding: utf-8 -*-
"""B5-16：调试打印报告的「重开基线」判定（`OCR-B5-16`，2026-12-27 从 `commissioning_print` 抽出）。

与阶段结论真源 `commissioning._compute_stage_status_cumulative` 同口径：
  - `reopen_from` 为 NULL（从未重开 / 存量行）⇒ 全部历史记录参与；
  - 非 NULL ⇒ 仅 `performed_at >= reopen_from` 的记录参与；
  - 「逐项取最新」按 record id 倒序（不是 performed_at 序）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Mapping, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models


async def reopen_baselines(
    db: AsyncSession, dev_ids: List[int], stage_ids: List[int]
) -> Dict[Tuple[int, int], datetime]:
    """批量取 (device_id, stage_id) → reopen_from（仅非 NULL 的）。"""
    out: Dict[Tuple[int, int], datetime] = {}
    if not dev_ids or not stage_ids:
        return out
    rows = (await db.execute(
        select(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id.in_(dev_ids),
            models.CommissioningDeviceStageState.stage_id.in_(stage_ids),
        )
    )).scalars().all()
    for r in rows:
        if r.reopen_from is not None:
            out[(r.device_id, r.stage_id)] = r.reopen_from
    return out


def report_records(
    rs: List[models.CommissioningRecord], baseline: Optional[datetime]
) -> List[models.CommissioningRecord]:
    """report 模式参与结论的记录：基线之后（无基线 ⇒ 全部）。"""
    return [r for r in rs if r.performed_at >= baseline] if baseline is not None else rs


def latest_items(
    rs: List[models.CommissioningRecord],
    items_by_rec: Mapping[int, List[models.CommissioningRecordItem]],
) -> Dict[int, Tuple[models.CommissioningRecord, models.CommissioningRecordItem]]:
    """逐项取「最新一条」= record id 倒序首次出现（与阶段结论真源同口径）。"""
    latest: Dict[int, Tuple[models.CommissioningRecord, models.CommissioningRecordItem]] = {}
    for r in sorted(rs, key=lambda x: x.id, reverse=True):
        for ri in items_by_rec.get(r.id, []):
            latest.setdefault(ri.item_no, (r, ri))
    return latest
