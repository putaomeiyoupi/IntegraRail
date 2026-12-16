"""调试 · 绑定实物码期间的设备字段派生（2026-12-16，R-0416）。

使用者拍板口径：
- **已绑定** = 设备存在在装段（`commissioning_device_assets.removed_at IS NULL`）。
- 绑定期间，设备台账的 **名称 / 型号 / 序列号** 唯一真源 = 当前在装实物码：
    - 名称  ← 物料名称 `materials.name`
    - 型号  ← 物料规格 `materials.spec`
    - 序列号 ← 实物码出厂序列号 `inventory_assets.vendor_serial`
  读取一律**实时派生**（物料改名/改规格、实物码序列号在出入库同步中更新后自动跟随）；
  设备表这三列只作为**未绑定态**的值。
- **装配**（含提交调试同事务首轮装配）：以实物码三项**覆盖**设备列；原「设备序列号与
  实物码不一致 ⇒ 400」校验随新口径撤销（否则拆下后再绑新件必被上一件旧序列号拦住）。
- **拆下 / 作废关闭在装段**：把最后一件的三项**固化**进设备列，再恢复可编辑
  （台账不空白；`removed_at` 置位后在装段判据消失，读取自动落回设备列）。
- **未绑定**（未装 / 非本公司采购 / 拆下后）：三项仍由设备列承载，自由编辑。

写操作铁律：本模块只改 ORM 对象字段，不 commit —— 由调用方在各自事务里一次性提交。
"""
from typing import Dict, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models


async def bound_fields_map(
    db: AsyncSession, device_ids: Iterable[int],
) -> Dict[int, Dict[str, Optional[str]]]:
    """批量取「已绑定设备」的实物码派生字段。

    返回 `{device_id: {asset_code, name, model, serial_no}}`；未绑定（无在装段）的设备
    不出现在结果里（调用方据此决定是否锁字段 / 是否用派生值覆盖读取结果）。
    ⚠️ 一次批量查询（join 段→实物码→物料），**不要**逐台查（台账 200 行 = 600 次查询）。
    """
    ids = [int(x) for x in device_ids if x is not None]
    if not ids:
        return {}
    rows = (await db.execute(
        select(
            models.CommissioningDeviceAsset.device_id,
            models.InventoryAsset.asset_code,
            models.InventoryAsset.vendor_serial,
            models.Material.name,
            models.Material.spec,
        )
        .join(
            models.InventoryAsset,
            models.InventoryAsset.id == models.CommissioningDeviceAsset.asset_id,
        )
        .join(
            models.Material,
            models.Material.id == models.InventoryAsset.material_id,
        )
        .where(
            models.CommissioningDeviceAsset.device_id.in_(ids),
            models.CommissioningDeviceAsset.removed_at.is_(None),
        )
    )).all()
    out: Dict[int, Dict[str, Optional[str]]] = {}
    for did, asset_code, vendor_serial, mname, spec in rows:
        out[int(did)] = {
            "asset_code": asset_code,
            "name": mname,
            "model": spec,
            "serial_no": vendor_serial,
        }
    return out


def apply_bound_fields(obj, fields: Optional[dict]) -> None:
    """把派生字段盖到读模型对象（DeviceRead / DeviceReadLite / Print* 等）上。"""
    if not fields:
        return
    obj.name = fields.get("name")
    obj.model = fields.get("model")
    obj.serial_no = fields.get("serial_no")


async def sync_device_from_asset(db: AsyncSession, dev: models.Device,
                                 asset: models.InventoryAsset) -> None:
    """把实物码三项写入设备列（不 commit）。

    - 装配时调用 ⇒ 设备列成为未绑定态兜底快照；
    - 拆下 / 作废关段前调用 ⇒ 把「最后一件」的三项固化进设备列（台账不空白）。
    """
    mat = await db.get(models.Material, asset.material_id)
    dev.name = mat.name if mat is not None else None
    dev.model = mat.spec if mat is not None else None
    dev.serial_no = asset.vendor_serial
