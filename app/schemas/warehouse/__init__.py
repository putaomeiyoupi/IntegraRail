"""仓库管理域 schema 聚合面（R-0336 4C 拆包后保持 ``schemas.warehouse.X`` 可用）。

⚠️ 必须显式 re-export 全部类：导入方（routers / tests）一律按 ``schemas.warehouse.X`` 取用，
   少一个就是运行时 ``AttributeError``。
"""
from .master import (  # noqa: F401
    WarehouseCreate, WarehouseUpdate, WarehouseOptionRead, WarehouseRead,
    ProjectNodeOptionRead,
    LocationCreate, LocationUpdate, LocationRead, StockBalanceRead, StockReservationRead,
    StockMoveRead, StockPendingLogRead, PendingReleaseIn, PendingReleaseRead,
)

from .movement import (  # noqa: F401
    InboundItemIn, InboundCreate, InboundUpdate, InboundItemRead,
    InboundRead, OutboundItemIn, OutboundCreate, OutboundUpdate,
    OutboundItemRead, OutboundRead, TransferItemIn, TransferCreate,
    TransferUpdate, TransferItemRead, TransferRead, TransitRow,
)

from .stocktake import (  # noqa: F401
    StocktakeCreate, StocktakeCountRow, StocktakeCountIn, StocktakeRecheckRow,
    StocktakeRecheckIn, StocktakeItemRead, StocktakeRead,
)

from .bom import (  # noqa: F401
    BomRowCreate, BomRowUpdate, BomNodeRow, BomTreeOut,
    KitBottleneck, KitTreeNode, KitRow,
)

from .overview import (  # noqa: F401
    WarehouseMeta, WarehouseOverview, ReconcileIssue, ArrivalDestDeviationRow,
    ArrivalDestDeviation, ReconcileResult, PartyAddressRead, PartyAddressCreate,
    PartyAddressUpdate, CustomerSummaryRow, CustomerWarehouseRow, CustomerSummary,
    SupplierSummaryRow, SupplierWarehouseRow, SupplierSummary,
)

from .asset import (  # noqa: F401
    AssetReprintIn, AssetReprintRead, InventoryAssetRead, AssetConfirmIn,
    ReturnItemIn, ReturnCreate, PurchaseReturnCreate, StocktakeScanIn,
    StocktakeScanRead, StocktakeIssueRead, StocktakeResolveIn, StocktakeScanRecordRead,
    OverlapReviewRead, OverlapCandidateRow, OverlapReviewIn, OverlapCandidateOut,
    AssemblyCreate, AssemblyLineRead, AssemblyRead, AssetCostChangeRead,
    AssetDetailRead, AssetDocRef, AssetPeerRef, AssetReprintLogRead,
    AssetOwnershipParty, AssetOwnershipPreview, AssetOwnershipChange,
    AssemblyAvailability, AssemblyAvailabilityRow, AssemblyBottleneck,
)

from .master import OwnerType, InboundBizType, OutboundBizType, WarehouseType  # noqa: F401

__all__ = [
    "WarehouseCreate",
    "WarehouseUpdate",
    "WarehouseOptionRead",
    "ProjectNodeOptionRead",
    "WarehouseRead",
    "LocationCreate",
    "LocationUpdate",
    "LocationRead",
    "StockBalanceRead",
    "StockReservationRead",
    "StockReservationRead",
    "StockMoveRead",
    "StockPendingLogRead",
    "PendingReleaseIn",
    "PendingReleaseRead",
    "InboundItemIn",
    "InboundCreate",
    "InboundUpdate",
    "InboundItemRead",
    "InboundRead",
    "OutboundItemIn",
    "OutboundCreate",
    "OutboundUpdate",
    "OutboundItemRead",
    "OutboundRead",
    "TransferItemIn",
    "TransferCreate",
    "TransferUpdate",
    "TransferItemRead",
    "TransferRead",
    "TransitRow",
    "StocktakeCreate",
    "StocktakeCountRow",
    "StocktakeCountIn",
    "StocktakeRecheckRow",
    "StocktakeRecheckIn",
    "StocktakeItemRead",
    "StocktakeRead",
    "BomRowCreate",
    "BomRowUpdate",
    "BomNodeRow",
    "BomTreeOut",
    "KitBottleneck",
    "KitTreeNode",
    "KitRow",
    "WarehouseMeta",
    "WarehouseOverview",
    "ReconcileIssue",
    "ArrivalDestDeviationRow",
    "ArrivalDestDeviation",
    "ReconcileResult",
    "PartyAddressRead",
    "PartyAddressCreate",
    "PartyAddressUpdate",
    "CustomerSummaryRow",
    "CustomerWarehouseRow",
    "CustomerSummary",
    "SupplierSummaryRow",
    "SupplierWarehouseRow",
    "SupplierSummary",
    "AssetReprintIn",
    "AssetReprintRead",
    "InventoryAssetRead",
    "AssetConfirmIn",
    "ReturnItemIn",
    "ReturnCreate",
    "PurchaseReturnCreate",
    "StocktakeScanIn",
    "StocktakeScanRead",
    "StocktakeIssueRead",
    "StocktakeResolveIn",
    "StocktakeScanRecordRead",
    "OverlapReviewRead",
    "OverlapCandidateRow",
    "OverlapReviewIn",
    "OverlapCandidateOut",
    "AssemblyCreate",
    "AssemblyLineRead",
    "AssemblyRead",
    "AssetCostChangeRead",
    "AssetDetailRead",
    "AssetOwnershipParty", "AssetOwnershipPreview", "AssetOwnershipChange",
    "AssetDocRef",
    "AssetPeerRef",
    "AssetReprintLogRead",
    "AssemblyAvailability",
    "AssemblyAvailabilityRow",
    "AssemblyBottleneck",
]
