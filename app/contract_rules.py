"""合同写入规则集：终态守卫 + 日期一致性（审计 P2-#6「保守 A」）+ **编辑边界**（P3/R-0231）。

背景
====
``PATCH /supply-contracts/{cid}`` 与 ``PATCH /purchase-contracts/{cid}`` 此前是

    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(c, k, v)

入参原样落库，没有任何状态或日期约束。于是下面两类非法态都能写进去：

  1. ``closed → active``：把已关闭的合同悄悄「复活」，它随即重新出现在看板、
     计价、匹配的候选里 —— 而关闭它的人以为这笔业务已经收口了；
  2. ``expiry_date < effective_date``：合同「未生效即到期」，任何按有效期做的
     口径（在保期、应收账期）都会算出负数或空集。

编辑边界（P3，2026-10-29）
==========================
同一批 PATCH 端点还有第三个问题：**任何字段在任何状态都可改**，于是「建错了」只能删。
P3 用「改」替代「删」，把「实体 × 状态 × 字段组」的允许表**只写在这里一份**：

  - ``ensure_contract_edit`` / ``ensure_item_edit`` / ``ensure_tax_rate_edit`` = 写侧唯一入口
    （端点里只调用一次；批量税率端点与单条 PATCH 共用 ``tax_rate_locked_reason``）；
  - ``item_edit_state`` = 明细状态派生（``draft`` / ``flowed`` / ``closed``）的**唯一实现**，
    读侧（``SupplyItemRead.edit_state``）与写侧共用同一个函数 ⇒ 不会出现「前端说能改、
    后端说不许」的双口径；
  - ``contract_has_downstream`` = 「本合同是否已有下游单据」的**唯一判据**（供货/采购各一组）。

📖 矩阵的**人读版本**在 ``docs/DELETE_LEDGER_PLAN_2026-10-29.md`` §6.2「P3 编辑边界允许表」，
   下方 ``CONTRACT_EDIT_GROUPS`` / ``ITEM_EDIT_GROUPS`` 与它必须**逐格一致**（改一处要同步改另一处）。

⚠️ 幂等放行：前端整表提交会回传未改动字段，判定必须基于「值相对库内现值是否真的变了」，
   只有变了才套允许表。没变一律放行 —— 否则老客户端与既有用例会成片 400。

**只做保守 A 版**（2026-09-11 用户拍板）。刻意**不**做完整状态机白名单
（``draft→active→completed→closed`` 单向前进）：
``active ↔ completed`` 之间的来回在真实业务里是常态（合同追加明细后重新激活、
验收退回重做），在业务规则未确认前收紧只会挡住正常操作 —— 挡错比不挡更糟。
等业务侧给出明确口径再升级到全量状态机。

参数一律传「最终值」
====================
调用方必须传**合并后**的最终值（更新时 = 库内现值 ∪ 本次入参），本模块不区分
「本次是否显式传入」。判断依据只有一个：**写完之后库里会是什么样**。
这样才能拦住「单看入参都合法，与现值组合起来却非法」的形态
（例：只传 ``effective_date``，而库里的 ``expiry_date`` 比它还早）。
"""
from datetime import date
from decimal import Decimal
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import select

from . import models
from .cate_levels import CATE_FIELDS
from .constants import CONTRACT_STATUS_ZH, CONTRACT_TERMINAL_STATUSES

# 状态码 → 中文：真源 = app/constants.py（R-0333）。
# 保留 STATUS_ZH 这个名字，既有导入点无需改动。
STATUS_ZH: dict = CONTRACT_STATUS_ZH

# 终态：进入后不再允许迁出（保守 A 的核心）。
# 判据是「迁出会不会造成业务上的错误期待」，而不是「听起来像不像终点」——
# completed 刻意**不算**终态（见模块 docstring）。
TERMINAL_STATUSES: frozenset = CONTRACT_TERMINAL_STATUSES


def ensure_contract_write(
    *,
    owner_label: str,
    final_status: str,
    final_effective_date: Optional[date] = None,
    final_expiry_date: Optional[date] = None,
    current_status: Optional[str] = None,
) -> None:
    """合同创建 / 更新前的统一校验入口。

    Args:
        owner_label: 中文侧别（"供货" / "采购"），仅用于拼装可读的错误文案。
        final_status: 写完之后库里的状态。**必填、不可为 None** —— 状态在库里
            永远有值（建表默认 ``draft``），留一个「不传即跳过校验」的口子只会
            让后来者误用，故不接受缺省。
        final_effective_date: 写完之后库里的生效日期（采购合同无此列，传 None）。
        final_expiry_date: 写完之后库里的到期日期（采购合同无此列，传 None）。
        current_status: **更新**时传库内当前状态；**创建**时传 None
            （新建无「迁移」可言，只有日期一致性适用）。

    Raises:
        HTTPException: 400，附中文说明（前端直接 toast 原样展示）。

    幂等性：``final_status == current_status`` 一律放行 —— 前端整表提交
    （未改动状态也回传原值）是常规做法，不该因此被拦。
    """
    if (
        current_status is not None
        and final_status != current_status
        and current_status in TERMINAL_STATUSES
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"{owner_label}合同已关闭（closed），状态不可再变更"
                f"（本次请求试图改为「{STATUS_ZH.get(final_status, final_status)}」）。"
                f"关闭是终态：如需继续该笔业务，请新建合同，"
                f"否则计价 / 匹配 / 看板会把已收口的合同重新算作在办。"
            ),
        )

    if (
        final_effective_date is not None
        and final_expiry_date is not None
        and final_expiry_date < final_effective_date
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"到期日期（{final_expiry_date}）不能早于生效日期（{final_effective_date}）："
                f"该组合会让{owner_label}合同「未生效即到期」"
            ),
        )


async def ensure_contract_open_by_id(
    db: Any, *, side: str, contract_id: int, action: str
) -> None:
    """下游写操作的前置守卫：合同已关闭（终态）⇒ 400（2026-12-28 用户拍板「A 完全冻结」）。

    口径（`docs/review_ui_walkthrough_2026-12-28.md` H-07 拍板结论）：
      - 已关闭（closed）的合同**只读**：查看 / 打印 / 导出 / 追溯照常；
        合同头仅允许改备注、外部编号、日期（`ensure_contract_edit` 既有口径）；
        其余一切下游写入（明细、导入、调整、下单、到货、移交、计价申请、收付款、签收、
        SKU 转换、分类维护、各类作废）一律 400，**不再放行空操作**。
      - 恢复路径：管理员在合同详情点「重新打开」
        （`POST /{side}-contracts/{cid}/reopen`）把状态退回「执行中」后再操作。
        该接口只认 `ADMIN_CODE`（管理员），且前置条件必须是 closed。
      - 读侧/日志无需改：状态变更自带审计（通用触发器写 `change_log`，含操作人）。

    为什么单独一个函数而不是在各端点手写 if：写入口有 30+ 个（供货 19 / 采购 16），
    手写必然漏一处 —— 漏掉的那处就是「关了还能写」的洞。调用点统一
    `await ensure_contract_open_by_id(db, side=..., contract_id=..., action="...")`。

    Args:
        db: AsyncSession（只读一次 status，不取行锁 —— 调用方后续自会加锁）。
        side: ``"supply"`` / ``"purchase"``。
        contract_id: 合同主键。
        action: 中文动作名，拼进报错文案「不能{action}」，如「新增物资明细」。
    """
    model = models.SupplyContract if side == "supply" else models.PurchaseContract
    status = await db.scalar(select(model.status).where(model.id == contract_id))
    if status is None:
        raise HTTPException(status_code=404, detail=f"{_OWNER_LABEL.get(side, side)}合同不存在")
    if status in TERMINAL_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{_OWNER_LABEL.get(side, side)}合同已关闭（closed），不能{action}。"
                f"合同关闭后为只读：如需继续该笔业务，请由管理员在合同详情点「重新打开」"
                f"（恢复为执行中），或新建合同。"
            ),
        )


# ============================ P3 · 编辑边界（R-0231） ============================
#
# 允许表（**唯一真源**；改这里 = 改全站口径，前端只读 ``edit_state`` 不重算）：
#
# 合同头：
#   remark / external_no / dates ...... 全程可改（closed 也放行）
#     ⚠️ 2026-12-29 H-07 复核：前端已关闭合同仅开放「备注」入口；
#        external_no / 三个日期 后端仍允许改（本表未收紧），但前端未放开。
#   tax_rate .......................... draft 恒可改；active/completed 仅当**无下游单据**；
#                                       closed 一律不可改
#   subject（customer_id/supplier_id）.. 仅 draft **且**无下游单据
#   status ............................ 交给 ensure_contract_write（closed 终态），本模块不重复判
#
# 明细（状态由 item_edit_state 派生，不新增列）：
#   draft   → 全字段可改
#   flowed  → remark + text(name/spec/unit) 可改；material/cates/qty/price/tax_rate 不可改
#   closed  → 仅 remark 可改
#
# 「有下游单据」判据（两侧各一组，**不要另写**）：
#   供货：supply_shipments / supply_collections / pricing_applies / transfer_records
#         + 明细上的下游单据（P2d-2 起不再有供需匹配表）
#   采购：purchase_orders / purchase_arrivals / purchase_payments / purchase_signoffs
#         / purchase_pricing_applies（P2d-2 起不再有供需匹配表）

EDIT_STATE_DRAFT = "draft"
EDIT_STATE_FLOWED = "flowed"
EDIT_STATE_CLOSED = "closed"

#: 合同头字段组 → 字段名（新增可 PATCH 的合同字段时必须登记，否则视为「不受管」）。
CONTRACT_EDIT_GROUPS: Dict[str, tuple] = {
    "remark": ("remark",),
    "external_no": ("external_no",),
    "dates": ("sign_date", "effective_date", "expiry_date"),
    "tax_rate": ("tax_rate",),
    "subject": ("customer_id", "supplier_id"),
}

#: 明细字段组 → 字段名（供货 cates 用 CATE_FIELDS 展开；采购无分类列，字段不存在即不参与）。
ITEM_EDIT_GROUPS: Dict[str, tuple] = {
    "remark": ("remark",),
    # ⚠️ 未登记的字段会被 `_item_groups_changed` 静默跳过 ⇒ 等于对该字段**完全放行**，
    #    新增可 PATCH 的明细字段必须在此登记。
    "text": ("name", "spec", "unit"),
    "material": ("material_id",),
    "cates": CATE_FIELDS,
    "qty": ("planned_qty",),
    "price": ("unit_price",),
    "tax_rate": ("tax_rate",),
}

#: 明细「已流转」判据用到的累加列（供货 5 个数量列[P4d 增 sellable_qty]；
#: 采购 3 个数量列 + 已付款金额）。
ITEM_PROGRESS_FIELDS: Dict[str, tuple] = {
    "supply": ("delivered_qty", "arrived_qty", "sellable_qty", "transferred_qty", "priced_qty"),
    "purchase": ("ordered_qty", "arrived_qty", "priced_qty", "paid_amount"),
}

#: 合同头「下游单据」表与归属列（合同级）。
_CONTRACT_DOWNSTREAM: Dict[str, tuple] = {
    "supply": (
        (models.SupplyShipment, "contract_id"),
        (models.SupplyCollection, "contract_id"),
        (models.PricingApply, "contract_id"),
        (models.TransferRecord, "contract_id"),
    ),
    "purchase": (
        (models.PurchaseOrder, "contract_id"),
        (models.PurchaseArrival, "contract_id"),
        (models.PurchasePayment, "contract_id"),
        (models.PurchaseSignoff, "contract_id"),
        (models.PurchasePricingApply, "contract_id"),
    ),
}

#: 明细模型 / 匹配表归属列（明细级下游 = 参与过供需匹配）。
_ITEM_MODEL: Dict[str, Any] = {
    "supply": models.SupplyItem,
    "purchase": models.PurchaseItem,
}

_OWNER_LABEL: Dict[str, str] = {"supply": "供货", "purchase": "采购"}

#: 字段名 → 中文（错误文案要点名**具体哪个字段**，不能只说「该字段不可改」）。
ITEM_FIELD_ZH: Dict[str, str] = {
    "material_id": "物资",
    "name": "设备名称",
    "spec": "型号规格",
    "unit": "单位",
    "planned_qty": "计划数量",
    "unit_price": "不含税单价",
    "tax_rate": "税率",
    "remark": "备注",
    **{f: f"分类{i}" for i, f in enumerate(CATE_FIELDS, start=1)},
}

CONTRACT_FIELD_ZH: Dict[str, str] = {
    "customer_id": "客户",
    "supplier_id": "供应商",
    "sign_date": "签约日期",
    "effective_date": "生效日期",
    "expiry_date": "到期日期",
    "tax_rate": "合同税率",
    "remark": "备注",
    "external_no": "外部编号",
    "status": "状态",
}

_EPS = 1e-9


def _num_equal(a: Any, b: Any) -> bool:
    """数值比较（DB 侧是 NUMERIC ⇒ Decimal，入参是 float）。1e-9 容差吸收二进制尾差。"""
    try:
        return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal("1e-9")
    except Exception:  # noqa: BLE001 - 非数值（含 None）走下面的恒等比较
        return False


def _value_changed(old: Any, new: Any) -> bool:
    """库内现值 vs 本次入参：是否**真的**变了。

    ⚠️ 幂等放行的实现点：前端整表提交会回传未改动字段（含 ``0.13`` 这种 float ↔
       NUMERIC(6,4) 的往返），逐字符比较会把它们全判成「变了」⇒ 成片 400。
    """
    if old is None or new is None:
        return not (old is None and new is None)
    if isinstance(old, bool) or isinstance(new, bool):
        return old != new
    if isinstance(old, (int, float, Decimal)) and isinstance(new, (int, float, Decimal)):
        return not _num_equal(old, new)
    if isinstance(old, date) and isinstance(new, date):
        return old != new
    return old != new


def _group_of(field_name: str, groups: Dict[str, tuple]) -> Optional[str]:
    for group, members in groups.items():
        if field_name in members:
            return group
    return None


def _contract_groups_changed(obj: Any, data: Dict[str, Any]) -> Dict[str, list]:
    """合同头：{字段组: [实际变化的字段]}。``status`` 刻意不在此判定（见模块注释）。"""
    out: Dict[str, list] = {}
    for field_name in data:
        if field_name == "status":
            continue
        group = _group_of(field_name, CONTRACT_EDIT_GROUPS)
        if group is None:
            continue
        if _value_changed(getattr(obj, field_name, None), data[field_name]):
            out.setdefault(group, []).append(field_name)
    return out


def _item_groups_changed(item: Any, data: Dict[str, Any]) -> Dict[str, list]:
    out: Dict[str, list] = {}
    for field_name in data:
        group = _group_of(field_name, ITEM_EDIT_GROUPS)
        if group is None:
            continue
        if _value_changed(getattr(item, field_name, None), data[field_name]):
            out.setdefault(group, []).append(field_name)
    return out


def item_edit_state(*, side: str, item: Any, contract_status: str) -> str:
    """明细状态派生（**唯一实现**）：closed > flowed > draft。

    Args:
        side: ``"supply"`` / ``"purchase"``（决定看哪几列累加）。
        item: ORM 明细行；只读累加列，不写库。
        contract_status: 所属合同状态 —— closed 优先于一切（合同关了，明细全冻结）。
        （P2d-2：`has_match` 形参已删除——供需匹配表随 0007 DROP，编辑锁只看累加列。）
    """
    if contract_status == EDIT_STATE_CLOSED:
        return EDIT_STATE_CLOSED
    fields = ITEM_PROGRESS_FIELDS.get(side, ())
    for f in fields:
        try:
            if abs(float(getattr(item, f, 0) or 0)) > _EPS:
                return EDIT_STATE_FLOWED
        except (TypeError, ValueError):
            continue
    return EDIT_STATE_DRAFT


async def item_edit_state_for(
    db: Any, *, side: str, item: Any, contract_status: Optional[str] = None
) -> str:
    """``item_edit_state`` 的 async 包装：补齐合同状态与匹配引用（写侧/单条读侧用）。"""
    if contract_status is None:
        contract_model = models.SupplyContract if side == "supply" else models.PurchaseContract
        contract = await db.get(contract_model, item.contract_id)
        contract_status = contract.status if contract else EDIT_STATE_DRAFT
    return item_edit_state(side=side, item=item, contract_status=contract_status)


# ------------------------- 下游判据（合同级 / 明细级） -------------------------
def _contract_downstream_pairs(side: str):
    for model, col in _CONTRACT_DOWNSTREAM.get(side, ()):
        yield model, getattr(model, col)


async def contract_has_downstream(db: Any, *, side: str, contract_id: int) -> bool:
    """本合同是否已有**任何**下游单据。

    P2d-1b1：不再读供需匹配表 —— 编辑锁改由「下游单据表 + 明细累加列
    （ordered_qty / delivered_qty）」判定；手工匹配在 P2d-2 随表删除。
    """
    for model, col in _contract_downstream_pairs(side):
        if (await db.execute(select(model.id).where(col == contract_id).limit(1))).first():
            return True
    return False


async def contracts_downstream_map(
    db: Any, *, side: str, contract_ids: Iterable[int]
) -> Dict[int, bool]:
    """批量版 ``contract_has_downstream``：列表页用，查询数固定（不随合同数增长）。

    Returns:
        {contract_id: bool}，入参里的每个 id 都有键（无下游为 False）。
    """
    ids = [int(i) for i in contract_ids]
    out: Dict[int, bool] = {i: False for i in ids}
    if not ids:
        return out
    for model, col in _contract_downstream_pairs(side):
        for cid in (await db.execute(select(col).where(col.in_(ids)).distinct())).scalars():
            if cid in out:
                out[cid] = True
    return out


# ------------------------- 写侧守卫 -------------------------
def _fields_zh(fields: Iterable[str], table: Dict[str, str]) -> str:
    """「计划数量、税率」—— 错误文案点名**具体字段**，用户才知道改哪个。"""
    labels = [f"「{table.get(f, f)}」" for f in fields]
    return "、".join(labels)


def tax_rate_locked_reason(
    *, owner: str, status: str, has_downstream: bool
) -> Optional[str]:
    """税率是否被锁；返回可直接展示的中文文案，``None`` = 可改。

    **唯一判据**：合同头单条 PATCH（``ensure_contract_edit``）与批量端点
    （``ensure_tax_rate_edit``，即 ``PATCH /{side}-contracts/{cid}/tax-rate``）都走这里。
    两条路径各写一份 if 是典型的分叉源 —— 批量端点今天能整批改税率并重算尾差，
    漏掉它等于编辑边界只是装饰。

    规则（与方案 §6.2 矩阵逐格一致）：
      - closed ⇒ 锁死（终态，没有替代路径）；
      - draft ⇒ **放行**（合同还在起草，税率就是它的输入；即便已有下游也放行）；
      - active / completed 且有下游单据 ⇒ 锁死，改走明细行「调整」（带审计）；
      - active / completed 且无下游 ⇒ 放行。
    """
    if status == EDIT_STATE_CLOSED:
        return (
            f"{owner}合同已关闭（closed），合同税率与全部明细税率均不可再改。"
            f"关闭是终态：如需继续该笔业务，请新建合同。"
        )
    if status == EDIT_STATE_DRAFT:
        return None
    if has_downstream:
        return (
            f"{owner}合同已存在下游单据（下单/到货/收款/计价/移交/匹配），"
            f"税率不可整体修改：已发生的金额都按原税率算过。"
            f"如只需调整个别明细，请在该明细行使用「调整」（会写入调整审计，"
            f"可追溯谁在何时改了多少）；如需重谈价格体系，请新建合同。"
        )
    return None


def _contract_reject(
    *, owner: str, status: str, has_downstream: bool, group: str, fields: Iterable[str]
) -> HTTPException:
    status_zh = STATUS_ZH.get(status, status)
    named = _fields_zh(fields, CONTRACT_FIELD_ZH)
    if status == EDIT_STATE_CLOSED:
        return HTTPException(
            status_code=400,
            detail=(
                f"{owner}合同已关闭（closed），只能修改备注、外部编号与日期"
                f"（本次请求试图修改{named}）。"
                f"关闭是终态：如需继续该笔业务，请新建合同。"
            ),
        )
    if group == "tax_rate":
        # 理论上不会走到（tax_rate 分支已直接走 tax_rate_locked_reason）；
        # 保留兜底：万一将来新增调用点漏接，也不至于返回空 detail。
        return HTTPException(
            status_code=400,
            detail=tax_rate_locked_reason(
                owner=owner, status=status, has_downstream=has_downstream
            ) or f"{owner}合同税率当前不可修改",
        )
    return HTTPException(
        status_code=400,
        detail=(
            f"仅草稿状态且无任何下游单据时可更换{named}"
            f"（当前状态：{status_zh}，{'已有' if has_downstream else '无'}下游单据）。"
            f"已有的下单/到货/收款/计价都挂在原主体上，换主体会让历史单据与账目对不上；"
            f"请新建合同。"
        ),
    )


async def ensure_contract_edit(
    db: Any, *, side: str, contract: Any, data: Dict[str, Any]
) -> None:
    """合同头 PATCH 的编辑边界守卫（**每端点只调用一次**）。

    Args:
        db: AsyncSession（仅在确需判定下游时查库）。
        side: ``"supply"`` / ``"purchase"``。
        contract: 已加行锁的合同 ORM 行（库内现值 = 判定基准）。
        data: ``payload.model_dump(exclude_unset=True)`` 去掉非列字段后的入参。

    幂等：**逐字段**比「入参 vs 库内现值」，一个字段都没变（整表回传）⇒ 不查库、不抛错。
    允许表见模块顶部与 ``docs/DELETE_LEDGER_PLAN_2026-10-29.md`` §6.2（逐格一致）。
    """
    groups = _contract_groups_changed(contract, data)
    if not groups:
        return
    owner = _OWNER_LABEL.get(side, "")
    needs_downstream = bool({"tax_rate", "subject"} & set(groups))
    has_downstream = (
        await contract_has_downstream(db, side=side, contract_id=contract.id)
        if needs_downstream
        else False
    )
    if "tax_rate" in groups:
        # 与批量端点 /tax-rate **同一个判定函数**（draft 放行；closed、active/completed 有下游 ⇒ 拒）。
        reason = tax_rate_locked_reason(
            owner=owner, status=contract.status, has_downstream=has_downstream
        )
        if reason:
            raise HTTPException(status_code=400, detail=reason)
    if "subject" in groups:
        ok = contract.status == EDIT_STATE_DRAFT and not has_downstream
        if not ok:
            raise _contract_reject(
                owner=owner, status=contract.status, has_downstream=has_downstream,
                group="subject", fields=groups["subject"],
            )


async def ensure_tax_rate_edit(
    db: Any, *, side: str, contract: Any, new_tax_rate: Any
) -> None:
    """批量税率端点（``PATCH /{side}-contracts/{cid}/tax-rate``）的编辑边界。

    为什么必须与单条 PATCH 共用 ``tax_rate_locked_reason``：这个端点会**一条 UPDATE
    改掉合同头 + 全部明细**并触发 ``reconcile_rounding`` 重算尾差 —— 漏掉它，
    「有下游后改税率」就有了一条比单条 PATCH 更省事的旁路，整个编辑边界形同装饰。

    幂等：税率**没有实际变化**（合同头与全部明细都已是目标值）⇒ 直接放行，
    哪怕合同已 closed / 已有下游（此时请求是 no-op，不改任何金额）。
    """
    head_changed = not _num_equal(contract.tax_rate, new_tax_rate)
    if head_changed:
        # 合同头税率确实变了 ⇒ 走**单条 PATCH 的同一条路径**（同一个 ensure_contract_edit、
        # 同一个 tax_rate_locked_reason），两条入口的判定不可能分叉。
        await ensure_contract_edit(
            db, side=side, contract=contract, data={"tax_rate": new_tax_rate}
        )
        return
    item_model = _ITEM_MODEL[side]
    items_changed = (
        await db.execute(
            select(item_model.id)
            .where(
                item_model.contract_id == contract.id,
                item_model.tax_rate != new_tax_rate,
            )
            .limit(1)
        )
    ).first() is not None
    if not items_changed:
        return
    # 极端形态：合同头税率**已是**目标值，但某些明细还停在旧税率。
    # ensure_contract_edit 只看合同头（看不到「明细差异」）⇒ 这里用**同一条判据函数**补判。
    owner = _OWNER_LABEL.get(side, "")
    has_downstream = await contract_has_downstream(
        db, side=side, contract_id=contract.id
    )
    reason = tax_rate_locked_reason(
        owner=owner, status=contract.status, has_downstream=has_downstream
    )
    if reason:
        raise HTTPException(status_code=400, detail=reason)


def _item_reject(
    *, owner: str, state: str, group: str, fields: Iterable[str]
) -> HTTPException:
    named = _fields_zh(fields, ITEM_FIELD_ZH)
    if state == EDIT_STATE_CLOSED:
        return HTTPException(
            status_code=400,
            detail=(
                f"{owner}合同已关闭（closed），明细只能修改备注"
                f"（本次请求试图修改{named}）。"
                f"关闭是终态：如需继续该笔业务，请新建合同。"
            ),
        )
    if group in ("qty", "tax_rate"):
        return HTTPException(
            status_code=400,
            detail=(
                f"该明细已有下游单据，不能直接修改{named}；"
                f"请走「调整」（调整会写入审计日志，可追溯谁在何时改了多少）。"
                f"直接编辑会让历史单据失去对账依据。"
            ),
        )
    return HTTPException(
        status_code=400,
        detail=(
            f"该明细已有下游单据，不能修改{named}："
            f"会让已发生的下单/到货/计价与明细对不上；"
            f"请新建合同后重录，或撤销下游单据后再改。"
        ),
    )


def ensure_item_edit(
    *, side: str, item: Any, state: str, data: Dict[str, Any]
) -> None:
    """明细 PATCH 的编辑边界守卫（**每端点只调用一次**，``state`` 由 item_edit_state 给）。

    允许表（见模块顶部与方案 §6.2）：draft 全放行；flowed 只放 remark + text；
    closed 只放 remark。判定同样**逐字段**：只对真正变化的字段套允许表。
    """
    groups = _item_groups_changed(item, data)
    if not groups:
        return
    owner = _OWNER_LABEL.get(side, "")
    if state == EDIT_STATE_DRAFT:
        return
    if state == EDIT_STATE_CLOSED:
        allowed = {"remark"}
    else:  # flowed
        allowed = {"remark", "text"}
    for group, fields in groups.items():
        if group in allowed:
            continue
        raise _item_reject(owner=owner, state=state, group=group, fields=fields)


# ------------------------- 套装组成（BOM）三级锁（P1 / B2，2026-11-10） -------------------------
# 判据真源：`docs/system_design_supply_demand_match_v5_2026-11-10.md` §1.3（L0/L1/L2 三级锁）。
#
# 为什么锁在「父件物资」这一层：BOM 记录的是「每 1 单位父件要几个子件」，一旦这个父件
# 下过单，配比就已经变成采购需求 / 到货数量 / 成本归集的依据 —— 改它等于事后改写历史。
# 所以判定对象是 `material_boms.product_material_id`，不是单条 BOM 行。
BOM_STATE_L0 = "L0"   # 无任何合同明细引用 → 自由改（原因可选）
BOM_STATE_L1 = "L1"   # 已进合同、未下单 → 可改，但必须填原因
BOM_STATE_L2 = "L2"   # 有任何下单（含已作废） → 永久禁止


async def bom_edit_state(db: Any, material_id: int) -> str:
    """判定某父件物资的 BOM 编辑级别（``L0`` / ``L1`` / ``L2``）。

    两条查询，先判最严的那条：

    1. **L2**：存在任何下单行（``supply_shipments.kind='order'`` / ``purchase_orders``）
       其明细 ``material_id`` 命中本物资。⚠️ **不过滤作废**：方案 §1.3 明确「含已作废的
       历史」—— 作废只是单据状态，历史需求已经发生过，回改配比仍会让那份历史对不上。
    2. **L1**：存在**未软删**（``deleted_at IS NULL``）的 ``supply_items`` / ``purchase_items``
       引用本物资。软删行不算「进了合同」—— 软删意味着那条明细不再生效。
       未命中即 **L0**。
    """
    mid = int(material_id)

    # ① L2：下单行（含已作废）
    order_hit = (
        await db.execute(
            select(models.SupplyShipment.id)
            .join(models.SupplyItem, models.SupplyItem.id == models.SupplyShipment.item_id)
            .where(
                models.SupplyItem.material_id == mid,
                models.SupplyShipment.kind == "order",
            )
            .limit(1)
        )
    ).first()
    if not order_hit:
        order_hit = (
            await db.execute(
                select(models.PurchaseOrder.id)
                .join(models.PurchaseItem, models.PurchaseItem.id == models.PurchaseOrder.item_id)
                .where(models.PurchaseItem.material_id == mid)
                .limit(1)
            )
        ).first()
    if order_hit:
        return BOM_STATE_L2

    # ② L1：未软删的合同明细引用
    item_hit = (
        await db.execute(
            select(models.SupplyItem.id)
            .where(models.SupplyItem.material_id == mid, models.SupplyItem.deleted_at.is_(None))
            .limit(1)
        )
    ).first()
    if not item_hit:
        item_hit = (
            await db.execute(
                select(models.PurchaseItem.id)
                .where(models.PurchaseItem.material_id == mid, models.PurchaseItem.deleted_at.is_(None))
                .limit(1)
            )
        ).first()
    if item_hit:
        return BOM_STATE_L1

    return BOM_STATE_L0


async def bom_edit_states(db: Any, material_ids: Iterable[int]) -> Dict[int, str]:
    """批量版 ``bom_edit_state``：一次算出一批物资的 BOM 编辑级别（**4 条 IN 查询**）。

    为什么必须批量：一棵 BOM 树动辄几十个节点，逐节点调单条版 = 4N 次往返（N+1 放大）。
    语义与单条版**逐条等价**（同一个 L2 优先、L2 不过滤作废、L1 只认未软删）：

    1. L2 —— 供货下单（``supply_shipments.kind='order'``）明细命中；
    2. L2 —— 采购下单明细命中；
    3. L1 —— 未软删供货明细命中（只对**尚未判成 L2** 的那些查，少一次全表命中）；
    4. L1 —— 未软删采购明细命中。

    Returns:
        ``{material_id: "L0"|"L1"|"L2"}``，入参里的每个 id 都有键（无引用 = L0）。
    """
    ids = {int(i) for i in (material_ids or []) if i is not None}
    out: Dict[int, str] = {i: BOM_STATE_L0 for i in ids}
    if not ids:
        return out

    def _hit(rows) -> set:
        return {int(r) for r in rows if int(r) in out}

    # ① 供货下单（含已作废 —— 不过滤 voided_at，与单条版同口径）
    rows = (await db.execute(
        select(models.SupplyItem.material_id).distinct()
        .join(models.SupplyShipment, models.SupplyItem.id == models.SupplyShipment.item_id)
        .where(
            models.SupplyItem.material_id.in_(list(ids)),
            models.SupplyShipment.kind == "order",
        )
    )).scalars().all()
    for mid in _hit(rows):
        out[mid] = BOM_STATE_L2

    # ② 采购下单
    rows = (await db.execute(
        select(models.PurchaseItem.material_id).distinct()
        .join(models.PurchaseOrder, models.PurchaseItem.id == models.PurchaseOrder.item_id)
        .where(models.PurchaseItem.material_id.in_(list(ids)))
    )).scalars().all()
    for mid in _hit(rows):
        out[mid] = BOM_STATE_L2

    # ③④ 未软删的合同明细（只查还没升到 L2 的）
    rest = [i for i, v in out.items() if v != BOM_STATE_L2]
    if rest:
        rows = (await db.execute(
            select(models.SupplyItem.material_id).distinct()
            .where(models.SupplyItem.material_id.in_(rest),
                   models.SupplyItem.deleted_at.is_(None))
        )).scalars().all()
        for mid in _hit(rows):
            out[mid] = BOM_STATE_L1
        rows = (await db.execute(
            select(models.PurchaseItem.material_id).distinct()
            .where(models.PurchaseItem.material_id.in_(rest),
                   models.PurchaseItem.deleted_at.is_(None))
        )).scalars().all()
        for mid in _hit(rows):
            out[mid] = BOM_STATE_L1

    return out


def ensure_bom_edit(*, state: str, reason: Optional[str]) -> None:
    """BOM 写接口的统一守卫（``state`` 由 ``bom_edit_state`` 给）。

    - ``L2`` → 400，文案必须指向**新建物资编码**（只说「禁止」用户会去偷偷改数据）；
    - ``L1`` → 400，除非 ``reason`` trim 后非空（原因随 ``material_bom_changes`` 留痕）；
    - ``L0`` → 放行，原因可选。
    """
    if state == BOM_STATE_L2:
        raise HTTPException(
            status_code=400,
            detail=(
                "该物资已有下单记录，套装组成已锁定；"
                "如需改变配比，请新建物资编码（可用「复制为新编码」）"
            ),
        )
    if state == BOM_STATE_L1 and not (reason or "").strip():
        raise HTTPException(
            status_code=400,
            detail="该物资已进入合同，修改套装组成必须填写原因",
        )
