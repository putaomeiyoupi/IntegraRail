"""数据模型 —— 仓库管理域（R-0336 4C 拆包后按域分文件，保持 ``models.warehouse.X`` 可用）。

设计口径（用户 2026-11-05 拍板，四条，改表结构前必读）
------------------------------------------------------
1. 库存粒度 = 仓库 + 物料，库位可选。
2. 金额核算 = 移动加权平均（均价派生不落库；清仓时剩余金额全部计入本次出库成本）。
3. 单据联动 = 一键入库（库存只由仓库单据过账变动，到货单不碰库存）。
4. 流程标准档：调拨两步（发出 → 在途 → 接收）；盘点初盘 → 复盘 → 审核调账。

⚠️ 铁律：库存变动必须同事务写 stock_moves（append-only）+ stock_balances；
   数量 NUMERIC(18,4) / 金额 (18,2) / 单价 (18,6)，注解一律 Mapped[Decimal]；
   业务外键 ondelete=RESTRICT，仅「明细属于单头」用 CASCADE。

⚠️ 必须显式 re-export 全部模型类 —— 导入方一律按 ``models.warehouse.X`` 取用。
"""
from .master import (  # noqa: F401
    Warehouse, WarehouseLocation,
)

from .stock import (  # noqa: F401
    StockBalance, StockMove, StockOverlapReview, StockPendingLog, StockReservation,
)

from .docs import (  # noqa: F401
    WhInboundOrder, WhInboundItem, WhOutboundOrder, WhOutboundItem,
    WhTransferOrder, WhMovementLink, WhTransferItem,
)

from .bom import (  # noqa: F401
    MaterialBom, MaterialBomChange, AssemblyOrder, AssemblyLine,
)

from .stocktake import (  # noqa: F401
    WhStocktakeOrder, WhStocktakeItem, WhStocktakeAsset,
)

from ...constants import DOC_STATUSES, STOCKTAKE_STATUSES, TRANSFER_STATUSES  # noqa: F401
from .master import (  # noqa: F401
    INBOUND_BIZ_TYPES, MOVE_BIZ_TYPES, MOVEMENT_MODES, MOVEMENT_TYPES,
    OUTBOUND_BIZ_TYPES, OWNER_SELF, OWNER_TYPES, WAREHOUSE_TYPES,
)

__all__ = [
    "Warehouse",
    "WarehouseLocation",
    "StockBalance",
    "StockReservation",
    "StockMove",
    "StockOverlapReview",
    "StockPendingLog",
    "WhInboundOrder",
    "WhInboundItem",
    "WhOutboundOrder",
    "WhOutboundItem",
    "WhTransferOrder",
    "WhMovementLink",
    "WhTransferItem",
    "MaterialBom",
    "MaterialBomChange",
    "AssemblyOrder",
    "AssemblyLine",
    "WhStocktakeOrder",
    "WhStocktakeItem",
    "WhStocktakeAsset",
]
