"""业务状态与枚举常量（**唯一真源**，`R-0333` / WP1）。

为什么需要本模块
----------------
状态值原先散落在三处：`models/*.py` 的元组、路由里的裸字符串、前端映射表。
DDL 的 `CheckConstraint` 能拦住非法写入，但**业务判断**用的是 `== "draft"` 这类
裸字面量 —— 新增或改名状态时，DDL 会报错，判断点却静默走 `else`，这是最难发现的一类漂移。

三条硬约束
----------
1. **值逐字冻结**：库里已有这些字符串，改值 = 数据迁移，必须另立迁移，不在本模块改。
2. **DDL 与历史迁移不 import 本模块**：`CheckConstraint` 的字符串在迁移里显式写出。
   否则日后调整常量会让"历史迁移"跟着变形 —— 迁移行为必须冻结在写下它的那一刻。
3. **前端镜像**：`frontend/js/common.js` 的 `Common.STATUS` 必须与本模块逐字一致，
   由 `tests/api/test_constants_parity.py` 锁死。两处硬编码必然漂移，用例是唯一护栏。

命名约定
--------
`<族>_<值>` 单值常量 + `<族>_STATUSES` 元组 + `<族>_STATUS_ZH` 中文映射。
不同族允许出现相同的字符串值（例如 `draft` 同时属于合同、单据、调拨、盘点）——
它们**不是同一个概念**，不要为了"去重"把它们合并成一个枚举。
"""

from __future__ import annotations

from typing import Literal

# ---------------------------------------------------------------------------
# 合同（供货 / 采购共用）
# ---------------------------------------------------------------------------
CONTRACT_DRAFT = "draft"
CONTRACT_ACTIVE = "active"
CONTRACT_COMPLETED = "completed"
CONTRACT_CLOSED = "closed"
CONTRACT_STATUSES: tuple[str, ...] = (
    CONTRACT_DRAFT,
    CONTRACT_ACTIVE,
    CONTRACT_COMPLETED,
    CONTRACT_CLOSED,
)
CONTRACT_STATUS_ZH: dict[str, str] = {
    CONTRACT_DRAFT: "草稿",
    CONTRACT_ACTIVE: "执行中",
    CONTRACT_COMPLETED: "已完成",
    CONTRACT_CLOSED: "已关闭",
}
#: 终态：进入后不再允许迁出。`completed` 刻意不算终态（它仍可回到 active 补录）。
CONTRACT_TERMINAL_STATUSES: frozenset[str] = frozenset({CONTRACT_CLOSED})

# ---------------------------------------------------------------------------
# 仓储单据（入库 / 出库）
# ---------------------------------------------------------------------------
DOC_DRAFT = "draft"
DOC_POSTED = "posted"
DOC_VOID = "void"
DOC_STATUSES: tuple[str, ...] = (DOC_DRAFT, DOC_POSTED, DOC_VOID)

# ---------------------------------------------------------------------------
# 调拨单
# ---------------------------------------------------------------------------
TRANSFER_DRAFT = "draft"
#: 一步式移动（采购/供货/移交/退回/组装）的终态：**建单即完成**，不走 `shipped`。
#: 2026-12-12 补：此前只写在代码里（`warehouse_movement.move_one_step` 等 8 处字面量），
#: `TRANSFER_STATUSES` 声明 4 值 ⇒ 声明与实况不符，前端 `STATUS_VALUES.TRANSFER`
#: 同样缺此值，一步式单据的状态徽标落空。值复用 `DOC_POSTED` 的 `posted`（同字不同族）。
TRANSFER_POSTED = "posted"
TRANSFER_SHIPPED = "shipped"
TRANSFER_RECEIVED = "received"
TRANSFER_VOID = "void"
TRANSFER_STATUSES: tuple[str, ...] = (
    TRANSFER_DRAFT,
    TRANSFER_POSTED,
    TRANSFER_SHIPPED,
    TRANSFER_RECEIVED,
    TRANSFER_VOID,
)

#: 仓储侧通用中文（单据与调拨共用；`warehouse_links.status_label` 使用）
WAREHOUSE_STATUS_ZH: dict[str, str] = {
    DOC_DRAFT: "草稿",
    DOC_POSTED: "已过账",
    TRANSFER_SHIPPED: "在途",
    TRANSFER_RECEIVED: "已接收",
    DOC_VOID: "已作废",
}

# ---------------------------------------------------------------------------
# 盘点单
# ---------------------------------------------------------------------------
STOCKTAKE_DRAFT = "draft"
STOCKTAKE_COUNTING = "counting"
STOCKTAKE_RECHECK = "recheck"
STOCKTAKE_POSTED = "posted"
STOCKTAKE_VOID = "void"
STOCKTAKE_STATUSES: tuple[str, ...] = (
    STOCKTAKE_DRAFT,
    STOCKTAKE_COUNTING,
    STOCKTAKE_RECHECK,
    STOCKTAKE_POSTED,
    STOCKTAKE_VOID,
)

#: 盘点差异处理状态（`wh_stocktake_diffs.status`）
STOCKTAKE_DIFF_PENDING = "pending"
STOCKTAKE_DIFF_DUPLICATE = "duplicate"
STOCKTAKE_DIFF_BOTH_OK = "both_ok"
STOCKTAKE_DIFF_STATUSES: tuple[str, ...] = (
    STOCKTAKE_DIFF_PENDING,
    STOCKTAKE_DIFF_DUPLICATE,
    STOCKTAKE_DIFF_BOTH_OK,
)

# ---------------------------------------------------------------------------
# 组装 / 拆解单
# ---------------------------------------------------------------------------
#: 组装单只有两种状态：草稿 → 已过账，**没有作废路径**（作废走反向拆解/冲销）。
#: 因此独立成族而不是并入 `DOC_STATUSES` —— 后者含 `void`，并进去就等于声明
#: 一个本不存在的流转。值复用文档两态（同字不同族），见 `docs/contracts/schema-sync.md`。
ASSEMBLY_DRAFT = DOC_DRAFT
ASSEMBLY_POSTED = DOC_POSTED
ASSEMBLY_STATUSES: tuple[str, ...] = (ASSEMBLY_DRAFT, ASSEMBLY_POSTED)

# ---------------------------------------------------------------------------
# 资产台账（一物一码）
# ---------------------------------------------------------------------------
ASSET_IN_STOCK = "in_stock"
ASSET_IN_TRANSIT = "in_transit"
ASSET_DELIVERED = "delivered"
ASSET_CONSUMED = "consumed"
ASSET_MISSING = "missing"
ASSET_SCRAPPED = "scrapped"
ASSET_PENDING_INSPECTION = "pending_inspection"
ASSET_DISASSEMBLED = "disassembled"
ASSET_STATUSES: tuple[str, ...] = (
    ASSET_IN_STOCK,
    ASSET_IN_TRANSIT,
    ASSET_DELIVERED,
    ASSET_CONSUMED,
    ASSET_MISSING,
    ASSET_SCRAPPED,
    ASSET_PENDING_INSPECTION,
    ASSET_DISASSEMBLED,
)

#: 标签打印状态
LABEL_PENDING = "pending"
LABEL_PRINTED = "printed"
LABEL_CONFIRMED = "confirmed"
LABEL_STATUSES: tuple[str, ...] = (LABEL_PENDING, LABEL_PRINTED, LABEL_CONFIRMED)

#: 单据-资产角色（不是状态，是关联语义）
DOC_ASSET_PRODUCE = "produce"
DOC_ASSET_DELIVER = "deliver"
DOC_ASSET_CONSUME = "consume"
DOC_ASSET_RETURN = "return"
DOC_ASSET_ROLES: tuple[str, ...] = (
    DOC_ASSET_PRODUCE,
    DOC_ASSET_DELIVER,
    DOC_ASSET_CONSUME,
    DOC_ASSET_RETURN,
)
#: 角色的展示中文。放这里而不是各路由各写一张表：资产详情要显示，
#: 「产出/交付/耗用/退回」四个词一旦两处不一致，用户会以为是两种语义。
DOC_ASSET_ROLE_ZH: dict[str, str] = {
    DOC_ASSET_PRODUCE: "产出",
    DOC_ASSET_DELIVER: "交付",
    DOC_ASSET_CONSUME: "耗用",
    DOC_ASSET_RETURN: "退回",
}

#: 资产来源
ENTRY_AUTO = "auto"
ENTRY_MANUAL = "manual"
ENTRY_SYSTEM = "system"
ENTRY_ORIGINS: tuple[str, ...] = (ENTRY_AUTO, ENTRY_MANUAL, ENTRY_SYSTEM)

# ---------------------------------------------------------------------------
# 调试记录 / 调试项
# ---------------------------------------------------------------------------
COMMISSIONING_PENDING = "pending"
COMMISSIONING_PASSED = "passed"
COMMISSIONING_FAILED = "failed"
COMMISSIONING_STATUSES: tuple[str, ...] = (
    COMMISSIONING_PENDING,
    COMMISSIONING_PASSED,
    COMMISSIONING_FAILED,
)
COMMISSIONING_STATUS_ZH: dict[str, str] = {
    COMMISSIONING_PENDING: "待调试",
    COMMISSIONING_PASSED: "调试完成",
    COMMISSIONING_FAILED: "未通过",
}

#: 模板批量复制的结果（`TemplateBatchCopyResult.items[].status`，**不是持久化状态**）
TEMPLATE_COPY_COPIED: Literal["copied"] = "copied"
TEMPLATE_COPY_RENAMED: Literal["renamed"] = "renamed"
TEMPLATE_COPY_REJECTED: Literal["rejected"] = "rejected"
TEMPLATE_COPY_STATUSES: tuple[str, ...] = (
    TEMPLATE_COPY_COPIED,
    TEMPLATE_COPY_RENAMED,
    TEMPLATE_COPY_REJECTED,
)

# ---------------------------------------------------------------------------
# 附件清洗（`attachments.clean_status`；真源是 `ingest_jobs.status`）
# ---------------------------------------------------------------------------
CLEAN_PENDING = "pending"
CLEAN_PROCESSING = "processing"
CLEAN_DONE = "done"
CLEAN_FAILED = "failed"
CLEAN_SKIPPED = "skipped"
CLEAN_STATUSES: tuple[str, ...] = (
    CLEAN_PENDING,
    CLEAN_PROCESSING,
    CLEAN_DONE,
    CLEAN_FAILED,
    CLEAN_SKIPPED,
)
#: 清洗状态排序权重（越小越靠前；`routers/ingest.py` 的列表排序使用）
CLEAN_STATUS_PRIORITY: dict[str, int] = {
    CLEAN_FAILED: 0,
    CLEAN_SKIPPED: 1,
    CLEAN_PENDING: 2,
    CLEAN_PROCESSING: 3,
    CLEAN_DONE: 4,
}

# ---------------------------------------------------------------------------
# 清洗任务队列（`ingest_jobs.status`）
# ---------------------------------------------------------------------------
INGEST_JOB_PENDING = "pending"
INGEST_JOB_PROCESSING = "processing"
INGEST_JOB_DONE = "done"
INGEST_JOB_FAILED = "failed"
INGEST_JOB_STATUSES: tuple[str, ...] = (
    INGEST_JOB_PENDING,
    INGEST_JOB_PROCESSING,
    INGEST_JOB_DONE,
    INGEST_JOB_FAILED,
)

# ---------------------------------------------------------------------------
# 审计归档任务（`audit_archive_tx.status`）
# ---------------------------------------------------------------------------
AUDIT_RUNNING = "running"
AUDIT_SUCCESS = "success"
AUDIT_FAILED = "failed"
AUDIT_DRY_RUN = "dry_run"
AUDIT_STATUSES: tuple[str, ...] = (AUDIT_RUNNING, AUDIT_SUCCESS, AUDIT_FAILED, AUDIT_DRY_RUN)
AUDIT_STATUS_ZH: dict[str, str] = {
    AUDIT_RUNNING: "运行中",
    AUDIT_SUCCESS: "成功",
    AUDIT_FAILED: "失败",
    AUDIT_DRY_RUN: "试运行",
}

# ---------------------------------------------------------------------------
# 前端状态徽标（`common.js::statusPill`）的中文口径 —— **R-0331 / WP1 收尾**
# ---------------------------------------------------------------------------
# 各族的单值可能有同形不同义（`pending` 在标签/清洗/调试里分别是「待打印 / 待清洗 / 待调试」），
# 因此：
#   1. 每族给**自己**的 ZH 表（本段统一补齐，此前只有 CONTRACT / WAREHOUSE / COMMISSIONING）；
#   2. `STATUS_ZH_ALL` 只作**默认兜底**（冲突值取通用词），前端 `statusPill(s, family?)`
#      在需要精确语义的页面传第二参。
# 前端镜像是 `frontend/js/common.js` 的 `STATUS-PARITY` 块，`test_constants_parity.py` 守漂移。
STOCKTAKE_STATUS_ZH: dict[str, str] = {
    STOCKTAKE_DRAFT: "草稿",
    STOCKTAKE_COUNTING: "盘点中",
    STOCKTAKE_RECHECK: "复盘中",
    STOCKTAKE_POSTED: "已过账",
    STOCKTAKE_VOID: "已作废",
}

ASSET_STATUS_ZH: dict[str, str] = {
    ASSET_IN_STOCK: "在库",
    ASSET_IN_TRANSIT: "在途",
    ASSET_DELIVERED: "已交付",
    ASSET_CONSUMED: "已耗用",
    ASSET_MISSING: "盘亏",
    ASSET_SCRAPPED: "已报废",
    ASSET_PENDING_INSPECTION: "待检",
    ASSET_DISASSEMBLED: "已拆解",
}

LABEL_STATUS_ZH: dict[str, str] = {
    LABEL_PENDING: "待打印",
    LABEL_PRINTED: "已打印",
    LABEL_CONFIRMED: "已确认",
}

CLEAN_STATUS_ZH: dict[str, str] = {
    CLEAN_PENDING: "待清洗",
    CLEAN_PROCESSING: "清洗中",
    CLEAN_DONE: "已清洗",
    CLEAN_FAILED: "清洗失败",
    CLEAN_SKIPPED: "已跳过",
}

INGEST_JOB_STATUS_ZH: dict[str, str] = {
    INGEST_JOB_PENDING: "等待中",
    INGEST_JOB_PROCESSING: "处理中",
    INGEST_JOB_DONE: "已完成",
    INGEST_JOB_FAILED: "失败",
}

TEMPLATE_COPY_STATUS_ZH: dict[str, str] = {
    TEMPLATE_COPY_COPIED: "已复制",
    TEMPLATE_COPY_RENAMED: "改重名后复制",
    TEMPLATE_COPY_REJECTED: "被拒绝",
}

#: `statusPill` 的默认兜底表：值 → 中文。同形冲突值取**通用词**（精确语义靠族参数）。
STATUS_ZH_ALL: dict[str, str] = {
    **CONTRACT_STATUS_ZH,
    **WAREHOUSE_STATUS_ZH,
    **STOCKTAKE_STATUS_ZH,
    **ASSET_STATUS_ZH,
    **LABEL_STATUS_ZH,
    **COMMISSIONING_STATUS_ZH,
    **CLEAN_STATUS_ZH,
    **INGEST_JOB_STATUS_ZH,
    **AUDIT_STATUS_ZH,
    "pending": "待处理",      # 兜底：各族 pending 语义不同（待打印 / 待清洗 / 待调试）
    "processing": "处理中",
    "done": "已完成",
    "failed": "失败",
    "running": "运行中",
    "success": "成功",
    "dry_run": "试运行",
    "counted": "已盘",
    "duplicate": "重复",
    "both_ok": "两处一致",
    "copied": "已复制",
    "renamed": "改重名后复制",
    "rejected": "被拒绝",
    "skipped": "已跳过",
}

#: 状态族 → 该族的中文表（前端 `statusPill(s, family)` 用）
STATUS_ZH_BY_FAMILY: dict[str, dict[str, str]] = {
    "contract": CONTRACT_STATUS_ZH,
    "warehouse": WAREHOUSE_STATUS_ZH,
    "stocktake": STOCKTAKE_STATUS_ZH,
    "asset": ASSET_STATUS_ZH,
    "label": LABEL_STATUS_ZH,
    "commissioning": COMMISSIONING_STATUS_ZH,
    "clean": CLEAN_STATUS_ZH,
    "ingest": INGEST_JOB_STATUS_ZH,
    "audit": AUDIT_STATUS_ZH,
    "template_copy": TEMPLATE_COPY_STATUS_ZH,
}

#: 供货下单履约方式（v7，2026-12-14）：待定 / 采购同物料 / 库存销售
FULFILLMENT_PENDING = "pending"
FULFILLMENT_PURCHASE = "purchase"
FULFILLMENT_STOCK = "stock"
FULFILLMENT_PLANS: tuple[str, ...] = (FULFILLMENT_PENDING, FULFILLMENT_PURCHASE, FULFILLMENT_STOCK)
#: 供货库存预留状态（v7 P3）
RESERVATION_ACTIVE = "active"
RESERVATION_CONSUMED = "consumed"
RESERVATION_RELEASED = "released"

#: 同合同 SKU 转换状态（v7 P4）
SKU_CONVERSION_COMPLETED = "completed"
SKU_CONVERSION_VOIDED = "voided"

# B6-06：__all__ 必须在文件**末尾**求值 —— 以前写在文件中段，其后定义的
# FULFILLMENT_* / RESERVATION_* / SKU_CONVERSION_* 共 9 个常量不在 __all__ 里。
__all__ = [name for name in globals() if name.isupper()]
