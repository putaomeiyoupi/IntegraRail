"""删除前的「是否已打印」检查（P0，需求 R-0228）。

为什么需要它
------------
`app/numbering_alloc.py::allocate_no` 的占用集合是**扫描现存单据行**推导的（返回最小未占用号），
所以**删掉一张单据 = 它的号被回收**，下一次分配会优先补这个洞。
而打印是「单号外发」的动作：纸面上的 SO-003 一旦存在，再发一张 SO-003 就是两张纸同号。

现状是：所有删除端点都不查 `print_logs`。只要有人删掉一张**已打印**的单，
这个号就会被重新发出去。这不是"将来加删除功能才有的风险"，而是**现在就存在**的隐患。

本模块只做一件事：删之前问一句「这个号（或这个合同下的任何东西）打印过吗」，
打印过就 400 拒绝，把"号外流"堵在删除这一步。

⚠️ 两个坑（都来自实际代码结构，不是假设）
--------------------------------------
1. **合并套打时 `print_logs.record_no` 是 NULL** —— 多记录打印只写一行 `print_logs`，
   单号落在 `print_batch_records.record_no`（`print_templates.py::sign_print_qr`）。
   只查 `print_logs` 会漏掉所有"套打过的单"。故两表都要查。
2. **删单会级联删另一侧单据** —— 删供货下单会连带删掉联动生成的采购下单，
   删采购下单也会连带删掉联动的供货下单。所以调用方不仅要查自己这张单的号，
   还要查**即将被级联删除**的那张单的号。
"""
from typing import Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models

#: 删除被拒时的统一措辞。刻意写明「为什么不能删」与「应该怎么做」——
#: 只说「禁止删除」会让使用者去找绕过路径（比如先改单号再删）。
_HINT = "该单号会被重新分配给新单据，与已发出的纸面单据冲突。如需更正，请修改内容而不是删除。"


async def first_print_record(
    db: AsyncSession,
    *,
    record_no: Optional[str] = None,
    contract_type: Optional[str] = None,
    contract_id: Optional[int] = None,
) -> Optional[Tuple[str, int]]:
    """返回第一条命中打印记录 `(来源说明, 记录 id)`；没有则 None。

    查序：单号（print_logs → print_batch_records）→ 合同级（print_logs）。
    合同级只在显式给了 contract_type/contract_id 时查，供「删合同」使用
    （删合同会级联掉旗下所有单据，逐张查反而会漏）。
    """
    if record_no:
        pid = await db.scalar(
            select(models.PrintLog.id).where(models.PrintLog.record_no == record_no).limit(1)
        )
        if pid is not None:
            return ("打印日志", int(pid))
        bid = await db.scalar(
            select(models.PrintBatchRecord.id)
            .where(models.PrintBatchRecord.record_no == record_no)
            .limit(1)
        )
        if bid is not None:
            return ("套打批次明细", int(bid))

    if contract_type and contract_id is not None:
        pid = await db.scalar(
            select(models.PrintLog.id)
            .where(
                models.PrintLog.contract_type == contract_type,
                models.PrintLog.contract_id == contract_id,
            )
            .limit(1)
        )
        if pid is not None:
            return ("打印日志", int(pid))

    return None


async def refuse_if_printed(
    db: AsyncSession,
    *,
    label: str,
    record_no: Optional[str] = None,
    contract_type: Optional[str] = None,
    contract_id: Optional[int] = None,
) -> None:
    """已打印 ⇒ 400。可以在同一个端点里多次调用（自查 + 级联对象各查一次）。

    Args:
        label: 面向前端的对象名（如 `下单/到货单据 SO-003`、`联动采购下单 PO-007`）。
        record_no: 单据号；None 表示不按单号查。
        contract_type / contract_id: 合同级检查（仅删合同时用）。
    """
    hit = await first_print_record(
        db, record_no=record_no, contract_type=contract_type, contract_id=contract_id
    )
    if hit is None:
        return
    src, rid = hit
    raise HTTPException(
        status_code=400,
        detail=f"{label} 已打印（{src} #{rid}），不能删除：{_HINT}",
    )
