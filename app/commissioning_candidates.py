"""调试 · 实物码候选的**纯取数辅助**（§4 候选硬约束）

从 `routers/comm_asset.py` 拆出（2026-12-15）：那个文件已 812 行，撞 `C16 单文件 >800 行`
门禁（只降不升）。拆的是**无路由、无副作用**的查询/判定函数 —— 端点仍在 `comm_asset.py`，
模块登记（F1）不需要新增条目。

为什么这些规则必须留在后端一处（§6.2）：候选行的「能不能装」由 H1–H4 判定，
前端只负责展示；一旦前端重算，改规则就要改两处，且两处会慢慢分叉成两套口径。
"""
from typing import Dict, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import ASSET_DELIVERED


# ============================== 候选（§6.2）==============================
async def _subtree_node_ids(db: AsyncSession, root_id: int) -> Set[int]:
    """项目根下的全部节点 id（H1 比的是**根**，不是叶子：领用去向可能挂在任意子节点）。

    ⚠️ 比「相等」会把挂在项目树别的层的货全部漏掉 —— 领用去向是领用单上所选节点的抄写。
    """
    rows = (await db.execute(
        select(models.ProjectNode.id, models.ProjectNode.parent_id)
    )).all()
    children: Dict[Optional[int], List[int]] = {}
    for nid, pid in rows:
        children.setdefault(pid, []).append(nid)
    out: Set[int] = set()
    stack = [root_id]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        stack.extend(children.get(cur, ()))
    return out


async def _material_match_set(db: AsyncSession, template_id: Optional[int]) -> Set[int]:
    """模板适用物料的**替代链双向一层闭包**（§4.3）。

    换编码的官方路径是「停用 → 复制新建 → `supersedes_material_id` 指向旧物料」，
    于是「清单里是旧码、现场是新货」与「清单里是新码、现场是旧货」都会发生 ⇒ 两个方向都要带。
    按码段编码筛同样会漏（编码也变了），所以这与「码里含物料编码」无关。
    """
    if template_id is None:
        return set()
    ids = set((await db.execute(
        select(models.CommissioningTemplateMaterial.material_id).where(
            models.CommissioningTemplateMaterial.template_id == template_id)
    )).scalars().all())
    if not ids:
        return set()
    rows = (await db.execute(
        select(models.Material.id, models.Material.supersedes_material_id).where(
            (models.Material.id.in_(ids))
            | (models.Material.supersedes_material_id.in_(ids))
        )
    )).all()
    for mid, sup in rows:
        if mid in ids:
            if sup:
                ids.add(sup)          # 清单里是旧码 → 带出替代者
        else:
            ids.add(mid)              # 清单里是新码 → 带出被替代者
    return ids


def _asset_blockers(*, asset: models.InventoryAsset, project_root_name: Optional[str],
                    device_root_name: Optional[str], in_project: bool,
                    occupied_device: Optional[models.Device]) -> List[str]:
    """候选行 / 精确扫码的**拒绝理由**（规则只在后端一处，前端不重算 —— §6.2）。"""
    out: List[str] = []
    if asset.status != ASSET_DELIVERED:
        out.append(f"状态 {asset.status}，尚未领用到项目现场")
    if not in_project:
        out.append(
            f"领用去向是项目「{project_root_name or '（未记录）'}」，"
            f"与设备所属项目「{device_root_name or '（未记录）'}」不一致"
        )
    if occupied_device is not None:
        if occupied_device.is_void:
            out.append(f"已装在设备 {occupied_device.code}（已作废）")
        elif not occupied_device.is_active:
            out.append(
                f"已装在设备 {occupied_device.code}（已停用）；"
                "确认不再使用请先作废该设备"
            )
        else:
            out.append(f"已装在设备 {occupied_device.code}")
    return out


async def _occupancy_map(db: AsyncSession, asset_ids: List[int]
                         ) -> Dict[int, models.CommissioningDeviceAsset]:
    if not asset_ids:
        return {}
    rows = (await db.execute(
        select(models.CommissioningDeviceAsset).where(
            models.CommissioningDeviceAsset.asset_id.in_(asset_ids),
            models.CommissioningDeviceAsset.removed_at.is_(None),
        )
    )).scalars().all()
    return {r.asset_id: r for r in rows}
