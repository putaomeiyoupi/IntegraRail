"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

⚠️ **本包必须显式逐个 import 全部子模块（见下），不得改成惰性/按需导入。**

原因（审计批次 C 坑 #1）：SQLAlchemy 的字符串关系（``Mapped["Customer"]`` /
``relationship("User")``）在 ``configure_mappers()`` 时按 **Base.registry** 解析，
registry 里有没有那个类，取决于它**有没有被 import 过**。少 import 一个子模块 →
``InvalidRequestError: expression 'X' failed to locate a name``；而**单测可能因为
import 顺序碰巧通过**，把问题留到运行期。守卫用例：tests/api/test_module_package_integrity.py。
"""

# 保真：原 schemas.py 的 pydantic / typing / datetime / app.security 名字同样原样承接。
from .common import *  # noqa: F401,F403
from .common import (  # noqa: F401  显式兜底（含下划线开头者，import * 不覆盖）
    ORMModel, MIN_PASSWORD_LENGTH, MAX_QTY, MAX_AMOUNT, MAX_TAX_RATE,
    CONTRACT_STATUS, _PASSWORD_POLICY_HELP, _check_password_policy,
)

from .auth import (
    LoginRequest, McpTokenIssueIn, McpTokenOut, MediaTokenOut, PasswordChangeIn, PasswordResetIn,
    Token,
)
from .identity import (
    McpPlaintextIn, PermissionCatalogItem, PermissionTemplateCreate, PermissionTemplateRead,
    PermissionTemplateUpdate, UserAdminAuditRead, UserCreate, UserRead, UserUpdate,
)
from .master import (
    AttachmentBindIn, AttachmentRead, AttachmentRefOwner, AttachmentRecleanBatchIn, AttachmentRecleanBatchOut,
    AttachmentTagsUpdate, AttachmentUpdate, CategoryCreate, CategoryRead,
    CategoryUpdate, CustomerCreate, CustomerRead, CustomerUpdate, MaterialCopyIn, MaterialCreate, MaterialRefPriceOut,
    MaterialImportLogItem, MaterialImportResult, MaterialOptionOut, MaterialRead, MaterialUpdate,
    SupplierCreate, SupplierRead, SupplierUpdate, norm_version_tag,
)
from .library import (
    LIB_ACCESS, AttachmentChunkRead, LibraryPermMatrixUser, LibraryPermissionMatrix,
    LibraryPermissionSaveItem,
    LibraryPermissionSaveRequest, LibraryPermissionSaveResult, LibraryTagCreate,
    LibraryTagPermissionRead, LibraryTagRead, LibraryTagUpdate,
)
from .contract import (
    ContractTaxRateIn,
    PricingApplyCreate, PricingApplyImportLogItem, PricingApplyImportResult,
    PricingApplyImportRow, PricingApplyRead, PricingApplyRow, PurchaseContractCreate,
    PurchaseContractRead, PurchaseContractUpdate, PurchaseItemCreate, PurchaseItemRead,
    PurchaseItemUpdate, PurchasePricingApplyCreate, PurchasePricingApplyRead,
    PurchasePricingApplyRow, PurchaseQtyAdjustmentCreate, PurchaseQtyAdjustmentRead,
    SupplyContractCreate, SupplyContractRead, SupplyContractUpdate, SupplyItemCreate,
    SupplyItemImportLogItem, SupplyItemImportResult, SupplyItemRead, SupplyItemUpdate,
    SupplyQtyAdjustImportLogItem, SupplyQtyAdjustImportResult, SupplyQtyAdjustmentCreate,
    SupplyQtyAdjustmentRead,
)
from .logistics import (
    ArrivalForSignoff, ArrivalForTransfer, PurchaseArrivalCreate, PurchaseArrivalRead, PurchaseCandidateItem,
    PurchaseOrderCreate, PurchaseOrderRead, PurchaseOrderUpdate, PurchaseSignoffCreate, PurchaseSignoffRead,
    SerialsUpdate, ShipmentUpdate, SupplyOrderOption,
    PurchaseAllocationIn, FulfillmentPurchaseIn, SkuConversionCreate, SkuConversionPreview, SkuConversionRead, StockArrivalCandidate, StockArrivalCreate, StockArrivalInfo, StockArrivalWarehouseOption, StockSourceIn, StockSourceWarehouseOption, SupplyShipmentCreate, SupplyShipmentRead, ShipmentStockSourceRead, TransferRecordCreate, TransferRecordRead,
    SupplyArrivalSourceRead,
)
from .finance import (
    PurchasePaymentCreate, PurchasePaymentRead, PurchasePaymentShareRead,
    SupplyCollectionCreate, SupplyCollectionRead, SupplyCollectionShareRead,
)
from .matching import (
    PaymentMatchCreate, PaymentMatchRead, TraceNode,
)
from .acl import (
    ContractPermissionApplyResult, ContractPermissionAuditRead, ContractPermissionFilter,
    ContractPermissionGrant, ContractPermissionMatrix, ContractPermissionMatrixRow,
    ContractPermissionRevoke, ContractPermissionUpdate, EffectiveUserItem, RoundingAdjustmentRead,
    UserContractPermissionRead,
)
from .numbering import NumberingTemplateAuditRead, NumberingTemplateRead, NumberingTemplateUpdate
from .mcp_audit import McpReadAuditRead, McpSearchAuditRead
from .printing import (
    PRINT_CONTENT, PRINT_FORM, PrintLogRead, PrintQrSignRequest, PrintQrSignResponse,
    PrintQrVerifyRequest, PrintQrVerifyResponse, PrintTemplateCreate, PrintTemplateRead,
    PrintTemplateUpdate, QrResolveResult,
)
from .commissioning import (
    CommissioningCategoryCreate, CommissioningCategoryRead, CommissioningCategoryUpdate,
    CommissioningLocationCreate, CommissioningLocationRead, CommissioningLocationUpdate,
    CommissioningMatrixRead, CommissioningPermRowRead, CommissioningPermSaveItem,
    CommissioningPermSaveRequest, CommissioningPermSaveResult, CommissioningPermissionAuditRead,
    CommissioningRecordRead, CommissioningTemplateCreate, CommissioningTemplateRead,
    CommissioningTemplateUpdate, DeviceBatchIn, DeviceCreate, DeviceRead, DeviceRelocateIn,
    DeviceUpdate, DeviceVoidIn, DeviceUnvoidIn,
    DependMode, ProjectNodeCreate, ProjectNodeRead, ProjectNodeUpdate,
    RecordCreateIn, RecordItemIn, RecordItemRead, RecordUpdateIn, ReopenIn, SharedTemplateCreate,
    StageAuditRead, StageCreate, StageMatrixRead, StagePermRowRead, StagePermSaveItem,
    StagePermSaveRequest, StageRead, StageUpdate,
    StageDeactivatePreview,
    DeviceStageProgressOut, DeviceStageProgressRow,
    DeviceStageSummaryItem, DeviceStageSummaryRow,
    TemplateBatchCopyIn, TemplateBatchCopyItem, TemplateBatchCopyResult,
    TemplateCopyIn, TemplateItemDef,
    # 打印（2026-10-19）
    PrintOptionsOut, PrintOptionsDevice, PrintOptionsStage, PrintOptionsTemplate,
    PrintOptionsCategory, PrintOptionsCatTemplate,
    PrintPayloadIn, PrintPayloadOut, PrintGroupOut, PrintDeviceOut,
    PrintItemOut, PrintRoundOut, PrintRoundItemOut, PrintNotDoneOut, PrintStatsOut,
    # 实物码 × 调试（2026-12-15，方案 v1.6.1）
    AssetBindIn, AssetBindOut, AssetCandidateExcluded, AssetCandidateItem, AssetCandidateList,
    AssetCandidateStats, AssetCommissioningDeviceRead, AssetCommissioningRead,
    AssetCommissioningRecordRead, AssetCommissioningSegmentRead, AssetDetachIn,
    AssetSummaryRead, DeviceAssetHistoryOut, DeviceAssetRead, DeviceReadLite,
)
# 清洗管线（step 4/5）：进度聚合 + embedding 服务配置；step 8 增图生文配置
from .ingest import (
    DataEgressOut, DataEgressServiceOut,
    EmbeddingConfigIn, EmbeddingConfigOut, EmbeddingTestOut, IngestFileItem,
    ChunkConfigIn, ChunkConfigOut, IngestFilesOut, IngestProgressOut, LayoutConfigIn,
    LayoutConfigOut, OcrConfigIn,
    OcrConfigOut, ParamFieldOut, RecleanAllIn,
    RecleanAllOut, RerankConfigIn, RerankConfigOut, RerankTestOut,
    SettingsGroupOut, SettingsSchemaOut,
    TableConfigIn, TableConfigOut, TranscribeConfigIn,
    TranscribeConfigOut, TranscribeTestOut, VectorFingerprintOut, VisionConfigIn, VisionConfigOut,
    VisionTestOut, WorkerHealthOut,
)

# 仓库管理（2026-11-05 新增板块）
from .warehouse import (  # noqa: F401
    InboundCreate, InboundItemIn, InboundItemRead, InboundRead, InboundUpdate,
    LocationCreate, LocationRead, LocationUpdate, OutboundCreate, OutboundItemIn, OutboundItemRead,
    OutboundRead, OutboundUpdate, StockBalanceRead, StockMoveRead, StockPendingLogRead, PendingReleaseIn, PendingReleaseRead, StockReservationRead, StocktakeCountIn,
    InventoryAssetRead, AssetConfirmIn, AssetReprintIn, AssetReprintRead, PurchaseReturnCreate,
    ReturnCreate, ReturnItemIn,
    StocktakeScanIn, StocktakeScanRead, StocktakeIssueRead, StocktakeResolveIn,
    StocktakeScanRecordRead,
    AssemblyCreate, OverlapCandidateOut, OverlapCandidateRow, OverlapReviewIn, OverlapReviewRead, AssemblyRead, AssemblyLineRead, AssetCostChangeRead,
    AssetDetailRead, AssetDocRef, AssetPeerRef, AssetReprintLogRead,
    AssetOwnershipParty, AssetOwnershipPreview, AssetOwnershipChange,
    AssemblyAvailability, AssemblyAvailabilityRow, AssemblyBottleneck,
    StocktakeCountRow, StocktakeCreate, StocktakeItemRead, StocktakeRead, StocktakeRecheckIn,
    StocktakeRecheckRow, TransitRow, TransferCreate, TransferItemIn, TransferItemRead, TransferRead,
    TransferUpdate, WarehouseCreate, WarehouseMeta, WarehouseOptionRead, ProjectNodeOptionRead, WarehouseOverview,
    WarehouseRead, WarehouseUpdate,
    InboundBizType, OutboundBizType, WarehouseType,
    OwnerType, PartyAddressCreate, PartyAddressRead, PartyAddressUpdate,
    CustomerSummary, CustomerSummaryRow, CustomerWarehouseRow,
    SupplierSummary, SupplierSummaryRow, SupplierWarehouseRow,
    ReconcileIssue, ReconcileResult, ArrivalDestDeviation, ArrivalDestDeviationRow,
    BomRowCreate, BomRowUpdate, BomNodeRow, BomTreeOut,
    KitBottleneck, KitTreeNode, KitRow,
)
