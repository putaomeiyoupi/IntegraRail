"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

⚠️ **本包必须显式逐个 import 全部子模块（见下），不得改成惰性/按需导入。**

原因（审计批次 C 坑 #1）：SQLAlchemy 的字符串关系（``Mapped["Customer"]`` /
``relationship("User")``）在 ``configure_mappers()`` 时按 **Base.registry** 解析，
registry 里有没有那个类，取决于它**有没有被 import 过**。少 import 一个子模块 →
``InvalidRequestError: expression 'X' failed to locate a name``；而**单测可能因为
import 顺序碰巧通过**，把问题留到运行期。守卫用例：tests/api/test_module_package_integrity.py。
"""

# 保真：原 models.py 的 SQLAlchemy / typing / datetime 原语名（String、func、mapped_column…）
# 曾直接暴露在 app.models 上，这里用 import * 原样承接，避免下游 `models.String` 类引用断掉。
from .base import *  # noqa: F401,F403
from .base import CONTRACT_STATUSES, SHIPMENT_KINDS, Base  # noqa: F401  显式兜底

from .asset import (
    ASSET_STATUSES, DOC_ASSET_ROLES, ENTRY_ORIGINS, LABEL_STATUSES,
    AssetCodeSeq, AssetLabelReprint, InventoryAsset, WhDocAsset,
    AssetCostChange,
)
# 拆包守卫（test_module_package_integrity）要求子模块的**每个顶层名**都能在包上取到，
# 含模块级 `__all__`；asset.py 是唯一带 `__all__` 的子模块，这里显式带出。
from .asset import __all__  # noqa: F401
from .identity import IpLoginFailure, PermissionTemplate, RateLimitWindow, User, UserAdminAudit
from .master import Category, Customer, Material, Supplier
from .library import (
    EMBED_DIM, Attachment, AttachmentCleanChunk, AttachmentTag, IngestJob,
    LibraryPermissionAudit, LibraryTag, UserLibraryPermission,
)
from .contract import (
    PricingApply, PurchaseContract, PurchaseItem, PurchasePricingApply, PurchasePricingDeduction, PurchaseQtyAdjustment,
    SupplyContract, SupplyItem, SupplyPricingDeduction, SupplyQtyAdjustment,
)
from .logistics import (
    PurchaseArrival, PurchaseOrder, PurchaseSignoff, ShipmentNoSeq,
    SupplyArrivalSource, SupplyShipment, SupplyShipmentStockSource, SupplySkuConversion,
    TransferRecord,
)
from .finance import (
    AmountEvent, PurchasePayment, PurchasePaymentShare, SupplyCollection, SupplyCollectionShare,
)
from .matching import PaymentMatch
from .acl import ContractPermissionAudit, RoundingAdjustment, UserContractPermission
from .audit import AuditArchiveConfig, AuditArchiveRun, AuditTx, ChangeLog
from .numbering import NumberAllocation, NumberingTemplate, NumberingTemplateAudit
from .printing import PrintBatch, PrintBatchRecord, PrintLog, PrintTemplate
from .commissioning import (
    CommissioningCategory, CommissioningDeviceAsset, CommissioningDeviceStageState,
    CommissioningLocation, CommissioningPermissionAudit,
    CommissioningRecord, CommissioningRecordItem, CommissioningStage, CommissioningStageAudit,
    CommissioningTemplate, CommissioningTemplateMaterial, Device, ProjectNode,
    UserProjectPermission, UserProjectStagePermission,
)
from .warehouse import (
    DOC_STATUSES, INBOUND_BIZ_TYPES, MOVE_BIZ_TYPES, MOVEMENT_MODES, MOVEMENT_TYPES,
    OUTBOUND_BIZ_TYPES, OWNER_SELF, OWNER_TYPES, STOCKTAKE_STATUSES, TRANSFER_STATUSES,
    WAREHOUSE_TYPES, MaterialBom, MaterialBomChange, StockBalance, StockMove, StockPendingLog, StockReservation, Warehouse, WarehouseLocation,
    WhInboundItem, WhInboundOrder, WhMovementLink, WhOutboundItem, WhOutboundOrder,
    AssemblyLine, AssemblyOrder,
    WhStocktakeAsset, WhStocktakeItem, WhStocktakeOrder, WhTransferItem, WhTransferOrder,
    StockOverlapReview,
)
# 往来单位地址簿（0108 / 2026-11-06）：客户/供应商多地址，供货下单与移交的目标来源
from .party_address import PartyAddress
from .mcp_audit import (
    MCP_AUDIT_TOOLS, MCP_READ_AUDIT_OUTCOMES, MCP_READ_AUDIT_TOOLS,
    McpReadAudit, McpSearchAudit,
)
# 应用级配置（key-value 通用表）：DB 配置 > 环境变量 > 内置默认，见 docs/embedding-service-setup.md §5.3
from .settings import AppSetting

# 0097（R-0232 P2-1）：表注释单一真源挂接 —— 逐表删除语义注释由 app.delete_guards.TABLE_COMMENTS
# 提供并在此写入 metadata（Table.comment），使 alembic autogenerate/check
# 两侧一致（对象差分守卫抓的就是这类漂移）。COMMENT ON TABLE 的 DDL 侧（0097）
# 也复用同一字典，避免注释文本两处分叉。
from ..delete_guards import TABLE_COMMENTS as _TABLE_COMMENTS
for _tbl, _cmt in _TABLE_COMMENTS.items():
    _t = Base.metadata.tables.get(_tbl)
    if _t is not None:
        _t.comment = _cmt
del _tbl, _cmt, _t
