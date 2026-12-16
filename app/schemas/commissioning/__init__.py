"""调试管理域 schema 聚合面（R-0336 4C 拆包后保持 ``schemas.commissioning.X`` 可用）。

⚠️ 必须显式 re-export 全部类：导入方一律按 ``schemas.commissioning.X`` 取用。
"""
from .node import (  # noqa: F401
    ProjectNodeCreate, ProjectNodeUpdate, ProjectNodeRead, CommissioningCategoryCreate,
    CommissioningCategoryUpdate, CommissioningCategoryRead,
)

from .location import (  # noqa: F401
    CommissioningLocationCreate, CommissioningLocationUpdate, CommissioningLocationRead,
)

from .template import (  # noqa: F401
    TemplateItemDef, CommissioningTemplateCreate, SharedTemplateCreate, TemplateCopyIn,
    TemplateBatchCopyIn, TemplateBatchCopyItem, TemplateBatchCopyResult, CommissioningTemplateUpdate,
    CommissioningTemplateRead,
)

from .device import (  # noqa: F401
    DeviceCreate, DeviceBatchIn, DeviceUpdate, DeviceVoidIn,
    DeviceUnvoidIn, DeviceRelocateIn, DeviceRead,
)

from .record import (  # noqa: F401
    RecordItemIn, RecordCreateIn, RecordUpdateIn, RecordItemRead,
    ReopenIn, CommissioningRecordRead, StageCreate, StageUpdate,
    StageDeactivatePreview, StageRead, StageAuditRead, DeviceStageProgressRow,
    DeviceStageProgressOut, DeviceStageSummaryRow, DeviceStageSummaryItem,
)

from .perm import (  # noqa: F401
    CommissioningPermSaveItem, CommissioningPermSaveRequest, CommissioningPermSaveResult, CommissioningPermRowRead,
    CommissioningMatrixRead, StagePermSaveItem, StagePermSaveRequest, StagePermRowRead,
    StageMatrixRead,
)

from .print import (  # noqa: F401
    CommissioningPermissionAuditRead, PrintOptionsDevice, PrintOptionsStage, PrintOptionsTemplate,
    PrintOptionsCategory, PrintOptionsCatTemplate, PrintOptionsOut, PrintPayloadIn,
    PrintItemOut, PrintRoundItemOut, PrintRoundOut, PrintDeviceOut,
    PrintGroupOut, PrintNotDoneOut, PrintStatsOut, PrintPayloadOut,
)

from .asset import (  # noqa: F401
    AssetBindIn, AssetBindOut, AssetCandidateExcluded, AssetCandidateItem, AssetCandidateList,
    AssetCandidateStats, AssetCommissioningDeviceRead, AssetCommissioningRead,
    AssetCommissioningRecordRead, AssetCommissioningSegmentRead, AssetDetachIn,
    AssetSummaryRead, DeviceAssetHistoryOut, DeviceAssetRead, DeviceReadLite,
)

from .record import DependMode  # noqa: F401

__all__ = [
    "DependMode",
    "ProjectNodeCreate",
    "ProjectNodeUpdate",
    "ProjectNodeRead",
    "CommissioningCategoryCreate",
    "CommissioningCategoryUpdate",
    "CommissioningCategoryRead",
    "CommissioningLocationCreate",
    "CommissioningLocationUpdate",
    "CommissioningLocationRead",
    "TemplateItemDef",
    "CommissioningTemplateCreate",
    "SharedTemplateCreate",
    "TemplateCopyIn",
    "TemplateBatchCopyIn",
    "TemplateBatchCopyItem",
    "TemplateBatchCopyResult",
    "CommissioningTemplateUpdate",
    "CommissioningTemplateRead",
    "DeviceCreate",
    "DeviceBatchIn",
    "DeviceUpdate",
    "DeviceVoidIn",
    "DeviceUnvoidIn",
    "DeviceRelocateIn",
    "DeviceRead",
    "RecordItemIn",
    "RecordCreateIn",
    "RecordUpdateIn",
    "RecordItemRead",
    "ReopenIn",
    "CommissioningRecordRead",
    "StageCreate",
    "StageUpdate",
    "StageDeactivatePreview",
    "StageRead",
    "StageAuditRead",
    "DeviceStageProgressRow",
    "DeviceStageProgressOut",
    "DeviceStageSummaryRow",
    "DeviceStageSummaryItem",
    "CommissioningPermSaveItem",
    "CommissioningPermSaveRequest",
    "CommissioningPermSaveResult",
    "CommissioningPermRowRead",
    "CommissioningMatrixRead",
    "StagePermSaveItem",
    "StagePermSaveRequest",
    "StagePermRowRead",
    "StageMatrixRead",
    "CommissioningPermissionAuditRead",
    "PrintOptionsDevice",
    "PrintOptionsStage",
    "PrintOptionsTemplate",
    "PrintOptionsCategory",
    "PrintOptionsCatTemplate",
    "PrintOptionsOut",
    "PrintPayloadIn",
    "PrintItemOut",
    "PrintRoundItemOut",
    "PrintRoundOut",
    "PrintDeviceOut",
    "PrintGroupOut",
    "PrintNotDoneOut",
    "PrintStatsOut",
    "PrintPayloadOut",
]
