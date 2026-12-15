"""调试管理 API（v2.4 调试前置条件 + v2.3 冻结单维化 + v2.1.2 模板快照，2026-09-08）

蓝图：docs/system_design_commissioning.md v2.1 + v2.2 + v2.3 + v2.4 变更块。关键语义速记：
- 双树：项目树 project_nodes（任意深度，根=项目）+ 每项目一棵系统分类树
  commissioning_categories（任意深度，叶子挂模板）。
- 设备 = 一张调试表格：挂 项目树叶子 × 该项目分类树叶子；status={pending,passed,failed}；
  passed=最近一次提交全项通过=调试完成（锁定）；reopen 可重开一轮。
- 模板快照（v2.1.2）：批量生成设备时复制模板 items 为设备 items 快照；此后模板增/改/删
  均不影响已生成设备（提交轮次/修订以设备快照为准）；删模板不再被设备引用阻断
  （devices.template_id FK ON DELETE SET NULL）。⚠️ 推翻 v2.1「模板 items 变更只影响后续
  提交轮次」的活引用设计（用户拍板 2026-09-08「生成即快照」）。
- 调试前置条件（v2.4）：模板 preconditions（JSONB [{name,remark?}]，0~n 可选，行样式同
  调试项）→ 批量生成设备时随快照复制（devices.preconditions）；调试提交时先逐条勾选
  「确认」（纯展示勾选，UI 门禁），**不计入「全项通过」推导、不随记录落库、不进历史明细**。
- 冻结/滞留（v2.3 单维，用户拍板 2026-09-08）：**各树只管自己的直接资源**——
  · 项目树：宿主叶子节点加子层 → 该节点直接设备冻结（frozen_node，唯一冻结维度），
    要求迁移设备；与生成这些设备的模板无关、与分类树无关；解冻 = 删子层恢复叶子 /
    relocate 迁到叶子节点（只清 frozen_node）。
  · 分类树：宿主叶子分类加子层 → 只**滞留该分类下的模板**（模板冻结：不可再用于生成，
    可迁移到叶子分类恢复）；**不再冻结设备**（原 `devices.frozen_cat` 列已随迁移 `0002` 删除）。
  ⚠️ 推翻 v2.2「双维度独立（分类维度也冻结设备）」与 v2.1.1「仅分类冻结设备」：
  冻结概念收窄到设备所在的项目树；模板侧用「滞留」表达（v2.1.1 起既有的提示机制）。
- 调试记录 = 一轮提交：逐调试项 result → commissioning_record_items（逐轮快照）；
  record.result 全项推导；devices.status 与最近一次记录同事务同步。
- 编号/命名（v2.5）：模板**不保存** no_prefix/no_start/no_length/device_name_pattern——
  设备 code/name 由「批量生成设备」入参即时生成（前缀必填、起始缺省 1、补零可空、
  名称规则 {SEQ}/{NO} 可空）；记录号 record_no 走 numbering "CR"。
- 权限：commissioning:read/write/report + 项目树节点级 ACL（任意节点+子树，
  app/commissioning_perm.py；super-admin 直通；未配置授权树开放）。
铁律（见 DEV_CODING_GUIDE §3.3）：写操作 commit 必须在其全部回写之后一次性执行。
"""
import json
from datetime import datetime, timezone
from typing import cast, Dict, List, Optional, Tuple, Literal

from fastapi import APIRouter, HTTPException
from sqlalchemy import delete as sa_delete, select, func, update as sa_update, case as sa_case
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import COMMISSIONING_FAILED, COMMISSIONING_PASSED
from ..commissioning_perm import (
    ACCESS_READ, build_project_acl_from_db, project_node_write_reason,
    stage_write_reason,
)
from ..permissions import has_permission, ADMIN_CODE


def _items_of_stage(items, stage_id: int) -> Dict[int, dict]:
    """设备 items 快照里**属于该阶段**的项 ⇒ ``{item_no: item}``。

    ⚠️ ``item_no`` 口径 = **设备 items 数组内的 1-based 下标**（与既有 ``create_record``
    一致，§3.2 问题⑥已论证**可以不变**）：同一项若同属两阶段（``stages:[1,3]``），
    会在两个阶段各提交一条记录，``item_no`` 相同但**分属不同 record** ⇒ 不撞
    ``uq_cri_record_item``（每条记录内唯一）。
    ⚠️ ``stages`` 缺失或 `[]` ⇒ **不属于任何阶段**（与 ``_stages_touched_by_items`` 同口径）。
    """
    out: Dict[int, dict] = {}
    for i, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        if stage_id in (it.get("stages") or []):
            out[i + 1] = it
    return out

async def _cat_leaf(db, cid: int) -> bool:
    return not bool((await db.scalar(
        select(func.count(models.CommissioningCategory.id))
        .where(models.CommissioningCategory.parent_id == cid))) or 0)

async def _subtree_ids(db, root_id: int) -> List[int]:
    """项目根及其全部子孙节点 id（阶段/设备统计按整棵项目树收敛）。"""
    all_nodes = (await db.execute(select(models.ProjectNode.id, models.ProjectNode.parent_id))).all()
    children: Dict[Optional[int], List[int]] = {}
    for nid, pid in all_nodes:
        children.setdefault(pid, []).append(nid)
    out: List[int] = []
    stack = [root_id]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out

def _stage_items_or_full_snapshot(items, stage_id: int) -> Dict[int, dict]:
    """某阶段的调试项；**设备整体未打任何阶段标签**时退化为「全快照」。

    判据的**唯一实现**（原先在「结论计算」与「提交校验」两处各写一遍，任一处漂移都会
    造成「提交门禁与结论判定不一致」）：

    ① 本阶段有标签项 ⇒ 只认这些项（v3.0 正常路径）；
    ② 设备有 items 但**一条阶段标签都没打** ⇒ 视为未回填，退化为 v2.1「全快照」口径，
       名称仍取设备快照名（否则改名后列表会变成「项N」）；
    ③ 设备连 items 都没有（手工建档）⇒ 返回空，由调用方走「自由录入」分支。

    🔴 判据必须是「**设备整体**没打标签」（`_stages_touched_by_items` 为空），
    不能写成「本阶段子集为空」—— 后者会把「设备已打标签、只是打给了别的阶段」
    误判成未回填，导致该阶段本就没有项却能提交整份快照（审计 P3-1）。
    """
    items_of_stage = _items_of_stage(items, stage_id)
    if items_of_stage:
        return items_of_stage
    if not items or _stages_touched_by_items(items):
        return {}
    return {i + 1: it for i, it in enumerate(items) if isinstance(it, dict)}

async def _get_stage_state(db, device_id: int, stage_id: int):
    """取「设备 × 阶段」结论行；**未开始 ⇒ None**（懒创建语义，不是 pending 行）。"""
    return await db.scalar(
        select(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id == device_id,
            models.CommissioningDeviceStageState.stage_id == stage_id,
        )
    )

async def _current_segment_id(db, device_id: int) -> Optional[int]:
    """该设备**当前件**（`seq` 最大段）的 id；无任何段 ⇒ `None`（存量/外部设备）。

    ⚠️ 「当前件」≠「在装段」：设备作废会关闭最后一段（`removed_at` 非空），
    但它仍是这台设备的当前件 —— 按 `removed_at IS NULL` 判会让作废设备退化成
    「统计全部段」⇒ 结论跨段混算（方案 §3.2 / §5.3 / §7.6）。
    """
    return await db.scalar(
        select(models.CommissioningDeviceAsset.id)
        .where(models.CommissioningDeviceAsset.device_id == device_id)
        .order_by(models.CommissioningDeviceAsset.seq.desc())
        .limit(1)
    )


async def _open_segment_id(db, device_id: int) -> Optional[int]:
    """该设备**在装段**的 id（`removed_at IS NULL`，每设备至多一条）。"""
    return await db.scalar(
        select(models.CommissioningDeviceAsset.id).where(
            models.CommissioningDeviceAsset.device_id == device_id,
            models.CommissioningDeviceAsset.removed_at.is_(None),
        )
    )


async def _compute_stage_status_cumulative(
    db, dev: models.Device, stage_id: int, dss=None,
) -> str:
    """🔴 2026-10-20（`R-0208`）：按**跨轮累积**判该阶段的结论 —— 返回 ``passed`` / ``failed``。

    **新口径**（取代 v3.0 的「本轮全项通过 = 完成」）：

    > 阶段完成 ⟺ 该阶段的**每个**项 ① 在**基线之后被调试过**，且 ② 每个项的
    > **最新一次**结果是「通过」。

    - ① 管**覆盖面**（防漏）：防止某项从没被人碰过，阶段却显示「已完成」。
    - ② 管**结论**（取最新）：同一项多轮结果不一致时**以最新一轮为准** ——
      哪怕它曾经通过过，只要最新一次是未过，这一项就算未通过。
    ⚠️ 两条**各管一件事、互不重叠**，不可退回「通过过一次就永远过关」的旧解读。

    **基线**（`dss.reopen_from`）：重开该阶段后的复测窗口起点，之前的历史**不参与**判定
    ⇒ 否则重开瞬间历史里已全过 ⇒ 又立刻满足完成条件，重开形同无效。
    ``NULL``（从未重开，也是**存量行**的取值）⇒ 统计全部历史。

    ⚠️ 用 ``performed_at >= reopen_from`` 比较而**不用 id 序**：记录可被更正
       （``update_record`` 整体替换明细），id 序与时间序未必一致。
    ⚠️ 存量明细里 ``result='passed'`` 且备注为「沿用 CR-xxx」的**沿用行算「通过过」**
       —— 它们确实通过了；不算的话存量设备的阶段会集体从「已完成」掉回「进行中」。

    「某阶段全部项都不属于任何阶段」（手工建档设备 ``dev.items`` 为空）时，
    **退化为「本轮所有明细都通过即 passed」**（沿用旧语义，无参照项可比）。
    """
    if dss is None:
        dss = await _get_stage_state(db, dev.id, stage_id)
    baseline = dss.reopen_from if dss is not None else None

    # 该阶段应覆盖的项（③种口径见 `_stage_items_or_full_snapshot`）
    stage_items = _stage_items_or_full_snapshot(dev.items, stage_id)

    # 基线之后该阶段的全部明细（一次取回，按 record 倒序 ⇒ 后出现的在前）
    rec_q = select(models.CommissioningRecordItem).join(
        models.CommissioningRecord,
        models.CommissioningRecord.id == models.CommissioningRecordItem.record_id,
    ).where(
        models.CommissioningRecord.device_id == dev.id,
        models.CommissioningRecord.stage_id == stage_id,
    )
    if baseline is not None:
        rec_q = rec_q.where(models.CommissioningRecord.performed_at >= baseline)
    # 🔴 2026-12-15（实物码 × 调试）：**结论只按「当前这件实物」的记录算**。
    #   铁的事实：旧实物通过的项，不能算新实物通过 —— 拆下/换件时已删结论行，
    #   若不在这里加段过滤，下一次提交重算会把旧段记录重新算进来（结论错误，非显示问题）。
    #   分三种情形（**都不允许退化成「统计全部段」**，方案 §3.5 ⑦ / §5.3 末）：
    #     ① 有在装段 ⇒ 只算该段的记录（正常调试中）；
    #     ② 无在装段但有段 ⇒ 设备已拆下（送修/退库）：只算**未归属**记录 ——
    #        这类设备只有在标了「非自采」时才能提交（§6.4），其记录本就是 NULL；
    #        用「最后一段」在这里会让「拆下后标外部继续调」永远算成 failed。
    #     ③ 无任何段 ⇒ 存量 / 外部设备：不加条件，行为逐字不变。
    #   ⚠️ 为什么不用 `removed_at IS NULL` 直接当①②的分界：设备**作废**也会关闭最后一段，
    #      但它不属于①②中的「已拆下可继续调」场景 —— 本函数对作废设备只会被
    #      「更正/删除历史记录」触达，而那两处已有「无在装件不重建结论行」的闸（B-8-2）。
    has_seg = await db.scalar(
        select(func.count(models.CommissioningDeviceAsset.id)).where(
            models.CommissioningDeviceAsset.device_id == dev.id)
    ) or 0
    if has_seg:
        open_seg_id = await _open_segment_id(db, dev.id)
        if open_seg_id is not None:
            rec_q = rec_q.where(models.CommissioningRecord.device_asset_id == open_seg_id)
        else:
            rec_q = rec_q.where(models.CommissioningRecord.device_asset_id.is_(None))
    rows = (await db.execute(
        rec_q.order_by(models.CommissioningRecord.id.desc()))).scalars().all()

    # 每个 item_no 取**最新一条**（record id 倒序下首次出现即最新）
    latest: Dict[int, str] = {}
    for r in rows:
        if r.item_no not in latest:
            latest[r.item_no] = r.result

    if not stage_items:
        # 无参照项（手工建档 / 自由录入）⇒ 以**「轮」为单元**：最新一轮全部明细通过
        # 即 passed（docstring 原意「本轮所有明细都通过即 passed」）。
        # 🔴 2026-10-20（R-0213）：不能按 item_no 跨轮取最新 —— 自由录入的项号是
        #    **每轮自报的标签**（本轮「项1」与上轮「项1」未必是同一项）⇒ 跨轮按号
        #    聚合会把无关项混为一谈（上轮一项未过 ⇒ 之后每轮全过也永远 failed）。
        if not rows:
            return COMMISSIONING_FAILED
        latest_rid = rows[0].record_id      # rows 已按 record id 倒序 ⇒ 首行即最新一轮
        return COMMISSIONING_PASSED if all(
            r.result == COMMISSIONING_PASSED for r in rows if r.record_id == latest_rid) else COMMISSIONING_FAILED

    # ① 覆盖面：每个项都要有记录；② 结论：该项最新一条必须是 passed
    for no in stage_items:
        if latest.get(no) != COMMISSIONING_PASSED:
            return "failed"
    return "passed"

async def _stage_states_of_device(db, device_id: int) -> Dict[int, str]:
    """该设备全部阶段结论 ⇒ ``{stage_id: status}``（汇总位重算用）。"""
    rows = (await db.execute(
        select(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id == device_id)
    )).scalars().all()
    return {r.stage_id: r.status for r in rows}

async def _recompute_device_status(db, dev: models.Device) -> str:
    """重算设备**汇总位** ``devices.status``（§3.3）。

    判据：任一相关阶段 ``failed`` ⇒ ``failed``；全部相关阶段 ``passed`` ⇒ ``passed``；
    否则 ``pending``。

    ⚠️ 「相关阶段」= ① 该阶段在本设备**有项**（``_items_of_stage`` 非空）；② 或该阶段**已有结论行**。
    - 只算①会漏掉**手工建档设备**（`dev.items` 为空 ⇒ 一条项都不属任何阶段 ⇒ 永远 pending，
      实测踩过 `test_e1`）与**存量未回填设备**；
    - 只算①也会把「已提交过结论、但项标签被后续改掉」的设备算漏。
    ⇒ 用「有项 **或** 有结论行」才既保住 §9-A3 兜底（无项又无结论 ⇒ pending），
      又让任何**实际提交过**的阶段都参与聚合。
    🔴 2026-10-21（`R-0214`）：手工建档设备（`dev.items` 为空）**全部启用阶段**都算
       relevant（判据见 `_relevant_stages_for_device`）—— 只按「有结论行」收会让首个
       阶段 passed 即设备 passed（实测 DYPDX-1：接口调试/全功能测试从未参与聚合，
       台账「调试」按钮消失、只剩「重开调试」）。
    ⚠️ 为什么不用 ``dev.items`` 全集去比：项是**按阶段切分**的，某阶段无项 = 该设备不调这一阶段。
    """
    stages = await _active_stages_of_project(db, await _project_root_of(db, dev.project_node_id))
    states = await _stage_states_of_device(db, dev.id)          # {stage_id: status}
    # 🔴 R-0214：relevant 判据收敛到 `_relevant_stages_for_device`（单点真源，勿在此内联复制）
    relevant = _relevant_stages_for_device(dev, stages, states)
    if not relevant:
        return "pending"                                        # 无项无结论 ⇒ pending（§9-A3）
    if any(states.get(s.id) == COMMISSIONING_FAILED for s in relevant):
        return "failed"
    if all(states.get(s.id) == COMMISSIONING_PASSED for s in relevant):
        return "passed"
    return "pending"

async def _stage_prev_blocked(
    db, dev: models.Device, stage: models.CommissioningStage,
    *, states: Optional[Dict[int, str]] = None,
    prev_stages: Optional[Dict[int, models.CommissioningStage]] = None,
):
    """前置门禁：返回**未通过的前置阶段**（没有则 None）⇒ 供硬门禁 409 / 跳阶段确认。

    ⚠️ 判据（§11.3 A6 定案）：**只拦「从未通过前置」的提交**。若本阶段**已经提交过**
    （有 ``stage_states`` 行）⇒ 视为**整改**，放行 —— 否则「前置被重开」会把一个
    历史正确的阶段**永久锁死**（§9-A6 的逻辑死角）。
    ⚠️ 前置是**单级**（``sort_prev`` 只有一个）⇒ 只判直接前置，不递归整链
    （结构上 ``sort_prev`` 只能指更早的 ``sort_order``，链上任意一环未过都等价于
    "其直接下游会被自己这一环挡住"）。

    🔴 **前置阶段被停用 ⇒ 视为「前置不成立」**（§12.3 / §12.10.2，2026-09-30 补）：
    停用的语义是「不再接受新提交」，**不是**「把下游永久锁死」。若仍把它当前置 ⇒
    用户停用某阶段后，下游会**莫名其妙提交不了**（409）且 UI 不解释原因，
    只能靠重新启用那个阶段才能解锁 —— 这是设计明确要求避免的（`system_design:1095-1096`）。
    ⚠️ **本函数是读侧（`device_stage_progress`）与写侧（`create_record`）共用的唯一判据**
    ⇒ 在此处收口，两处自动一致（不要在调用点各判一次）。

    🔴 审计 P3-6（2026-10-03）：``states`` / ``prev_stages`` 是**可选注入**参数，
    用来消掉两处循环里的 N+1。
    原实现每个阶段都独立查 3 遍库（``_get_stage_state`` + ``db.get(Stage)`` +
    ``_stage_states_of_device``），而**调用方本就持有**该设备的 ``states`` 与阶段表：
      - `device_stage_progress`：200 设备 × 6 阶段 ⇒ 最多 **1200 次重复查询**；
      - `list_device_stage_progress`（旧端点）：同样是逐设备逐阶段循环。
    ⇒ 调用方把自己已有的数据传进来，本函数在**没传**时行为与之前**逐字相同**
    （`create_record` 只调一次、无循环，保持不传最简）。
    ⚠️ 传 `states` 时**必须**是同一设备的阶段结论（调用方已有保证），
      否则会误判「前置已过」而放行 —— 守卫用例钉住这一点。
    """
    if stage.sort_prev is None:
        return None
    if states is not None:
        # 已提交过 ⇒ 允许整改（A6）。用注入的 states 免一次查询。
        if stage.id in states:
            return None
    elif await _get_stage_state(db, dev.id, stage.id) is not None:
        return None  # 已提交过 ⇒ 允许整改（A6）
    if prev_stages is not None:
        prev = prev_stages.get(stage.sort_prev)
    else:
        prev = await db.get(models.CommissioningStage, stage.sort_prev)
    if prev is None:
        return None  # 前置已被清引用（脏值容错）
    if not prev.is_active:
        return None  # 🔴 前置已停用 ⇒ 不构成通过条件（§12.3 / §12.10.2）
    if states is not None:
        if states.get(prev.id) == COMMISSIONING_PASSED:
            return None
    elif (await _stage_states_of_device(db, dev.id)).get(prev.id) == COMMISSIONING_PASSED:
        return None
    return prev

async def _submitted_stages_of_device(db, device_id: int) -> set:
    """该设备**已提交过记录**的阶段 id 集合（B5：已提交过 ⇒ 优先自身结论）。

    ⚠️ 抽成函数是为**单设备端点与批量端点共用**：批量端点须**一次批量查全**
    （`stage_id IN (...)` 会变成 N 次查询）；单设备端点直接把 device_id 传进来即可。
    """
    return set((await db.execute(
        select(models.CommissioningRecord.stage_id).where(
            models.CommissioningRecord.device_id == device_id,
            models.CommissioningRecord.stage_id.is_not(None),
        ).distinct()
    )).scalars().all())

async def _submitted_stages_of_devices(db, device_ids: List[int]) -> Dict[int, set]:
    """多设备的「已提交阶段集合」**一次查全** ⇒ ``{device_id: {stage_id, ...}}``。

    ⚠️ 批量端点专用：避免 per-device 查询（N 设备 × 1 查询）。空入参直接返回空。
    """
    if not device_ids:
        return {}
    rows = (await db.execute(
        select(models.CommissioningRecord.device_id, models.CommissioningRecord.stage_id).where(
            models.CommissioningRecord.device_id.in_(device_ids),
            models.CommissioningRecord.stage_id.is_not(None),
        ).distinct()
    )).all()
    out: Dict[int, set] = {}
    for dev_id, stage_id in rows:
        out.setdefault(dev_id, set()).add(stage_id)
    return out

def _relevant_stages_for_device(dev: models.Device, stages, states) -> List:
    """该设备的**相关阶段** = 有项 **或** 有结论行，且阶段仍启用（§3.3 / `_recompute_device_status` 同口径）。

    🔴 2026-10-21（`R-0214`）：**手工建档设备**（`dev.items` 为空 ⇒ 无任何阶段标签可依）
    ⇒ **全部启用阶段都是它的调试范围**（与前端 `openRecord` 对 freeForm 设备的放行口径
    一致：后端 `create_record` 档③本就接受任意阶段的自由录入）。只收「有结论行」的阶段
    会把还没轮到的阶段漏掉 ⇒ 设备汇总位**过早 passed**（实测 DYPDX-1：单机调试一轮全过
    即设备 passed，接口调试/全功能测试从未参与聚合）⇒ 台账「调试」按钮消失、只剩
    「重开调试」，后续阶段在 UI 上永远「待前置」。
    ⚠️ **存量未回填设备**（有 items、无阶段标签）**不纳入**本分支：档②「全快照」语义下
       每阶段结论都按**同一批**全快照项算，全部启用阶段 relevant 会让同一批项在每个
       阶段重复收口 —— 语义错误，维持原判据（有结论行才 relevant）。
    ⚠️ 与 `_recompute_device_status` 里的 relevant 判据**同源**（该函数直接调本函数，
       勿在内联复制）：两处若分叉，「无阶段」兜底文案会与汇总位不一致（§9-A3）。
    """
    items = dev.items or []
    if not items:
        # 手工建档：无快照可依 ⇒ 每个启用阶段都是自由录入范围（勿用「有结论行」过滤）
        return [s for s in stages if s.is_active]
    return [s for s in stages
            if s.is_active and (_items_of_stage(items, s.id) or s.id in states)]

async def _stage_rows_for_device(db, dev: models.Device, stages, states,
                                 submitted_stages: set, user, memo: dict
                                 ) -> List[schemas.DeviceStageProgressRow]:
    """按**六态派生**算一台设备的各阶段进度行（§12.10.1；**不落库**、当场算）。

    ⚠️ **本函数是「单设备端点」与「批量端点」共用的唯一派生死算源** ⇒ 抽出来的目的就是
    让列表页点串与详情页进度条**不可能出现两套口径**（这是本仓反复强调的单一真源纪律）。
    ⚠️ `states` = `{stage_id: status}`（`stage_states` 结论行）；`submitted_stages` =
    已提交过记录的阶段集合（B5）；`memo` = 阶段授权单请求 memo（批量端点里跨设备复用同
    一份 memo —— `stage_write_reason` 的 memo 是「本请求内装载一次」，跨设备复用是安全的）。
    """
    names = {s.id: s.name for s in stages}
    prev_name_of = {s.id: (names.get(s.sort_prev) if s.sort_prev else None) for s in stages}
    # 🔴 P3-6（2026-10-03 修复 N+1）：阶段表索引，供循环内 `_stage_prev_blocked` 查前置。
    #   原实现每个阶段都独立查 3 遍库（`_get_stage_state` + `db.get(Stage)` +
    #   `_stage_states_of_device`），而本函数**已持有** `stages` 与 `states`
    #   ⇒ 批量端点 200 设备 × 6 阶段 = 最多 1200 次重复查询。
    #   ⚠️ 本函数是「单设备端点」与「批量端点」共用的唯一派生源 ⇒ 在这里收口，
    #     两处一并受益（不是只优化批量那条路径）。
    _stage_by_id = {s.id: s for s in stages}
    stage_by_id = {s.id: s for s in stages}
    out: List[schemas.DeviceStageProgressRow] = []
    for s in stages:
        st = states.get(s.id)
        stage_items = _items_of_stage(dev.items, s.id)
        # 🔴 前置阶段是否已停用（§12.3 / §12.10.2）：停用 = 前置不成立 ⇒ 不会被挡，
        #    但 UI 要说明"因为前置阶段已停用"，故此处置位一并下发（与 state 正交）。
        prev_obj = stage_by_id.get(s.sort_prev) if s.sort_prev else None
        prev_inactive = bool(prev_obj is not None and not prev_obj.is_active)
        if not s.is_active:
            state = "skipped"
        elif st == COMMISSIONING_PASSED:
            state = "passed"
        elif st == COMMISSIONING_FAILED:
            state = "failed"
        elif s.id in submitted_stages:
            # B5：已有提交记录、但最新一轮未全通过（passed 已被上面拦掉；failed 亦已拦；
            # 走到这里 = 结论行是 pending【reopen 后】或……理论上无行但历史有记录）
            # ⇒ 「进行中」，绝不再回落到 ready/blocked。
            state = "in_progress"
        else:
            # 🔴 P3-6：传入本函数已持有的 states / stages（语义与不传时逐字相同）
            blocked = await _stage_prev_blocked(db, dev, s, states=states,
                                                prev_stages=_stage_by_id)
            state = "blocked" if blocked is not None else "ready"
        can_write = (await stage_write_reason(db, user, dev, s.id, memo=memo)) is None
        out.append(schemas.DeviceStageProgressRow(
            stage_id=s.id, name=s.name, sort_order=s.sort_order, is_active=s.is_active,
            depend_mode=s.depend_mode, sort_prev=s.sort_prev,
            sort_prev_name=prev_name_of.get(s.id),
            state=cast('Literal["passed", "failed", "blocked", "ready", "in_progress", "skipped"]', state), can_write=can_write,
            needed=bool(stage_items), item_count=len(stage_items),
            prev_name=(prev_name_of.get(s.id) if state == "blocked" else None),
            prev_inactive=prev_inactive,
        ))
    return out

def _stages_touched_by_items(items) -> set:
    """设备/模板项快照里出现过的 stage_id 集合（`[]` / 缺失 ⇒ 不算，与 `_items_of_stage` 同口径）。"""
    out = set()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        for sid in it.get("stages") or []:
            if isinstance(sid, int):
                out.add(sid)
    return out

router = APIRouter(tags=["调试管理"])


# ============================== helpers ==============================
def _is_admin(user: models.User) -> bool:
    return has_permission(user, ADMIN_CODE)


async def _get_node(db: AsyncSession, node_id: int, what: str = "节点") -> models.ProjectNode:
    n = await db.get(models.ProjectNode, node_id)
    if n is None:
        raise HTTPException(404, f"{what}不存在")
    return n


async def _set_subtree_contract(
    db: AsyncSession, root_id: int, contract_id: Optional[int]
) -> None:
    """把以 ``root_id`` 为根的整棵子树的合同统一改为 ``contract_id``（R-0337）。

    合同只在树根承载；根改合同时必须级联，否则「子节点与根同合同」这条不变量
    会被一次编辑打破，后续按合同汇总客户/成本时会出现半新半旧。
    ``contract_id`` 可为 None（2026-12-13 起项目可以没有合同），级联同样是把
    整棵子树清空 —— 否则会出现「根没合同、子节点还挂着旧合同」的半截状态。
    """
    tree = (
        select(models.ProjectNode.id)
        .where(models.ProjectNode.id == root_id)
        .cte(recursive=True)
    )
    tree = tree.union_all(
        select(models.ProjectNode.id).where(models.ProjectNode.parent_id == tree.c.id)
    )
    await db.execute(
        sa_update(models.ProjectNode)
        .where(models.ProjectNode.id.in_(select(tree.c.id)))
        .values(contract_id=contract_id)
    )


async def _get_category(db: AsyncSession, cid: Optional[int]) -> models.CommissioningCategory:
    # R-0320：调用方传的是可空字段（schema 里 category_id: Optional[int]）——
    #   原签名收 int，要么调用方漏判空，要么这里静默接受 None 去 db.get（返回 None 再 404）。
    if cid is None:
        raise HTTPException(400, "系统分类不能为空")
    c = await db.get(models.CommissioningCategory, cid)
    if c is None:
        raise HTTPException(404, "系统分类不存在")
    return c


async def _get_template(db: AsyncSession, tid: int) -> models.CommissioningTemplate:
    t = await db.get(models.CommissioningTemplate, tid)
    if t is None:
        raise HTTPException(404, "调试模板不存在")
    return t


async def _get_device(db: AsyncSession, did: int) -> models.Device:
    d = await db.get(models.Device, did)
    if d is None:
        raise HTTPException(404, "设备不存在")
    return d


async def _project_root_of(db, node_id: int) -> int:
    """取 node 所在项目树的一级根 id（沿 parent 链上溯；树根=项目）。"""
    cur = node_id
    guard = 0
    while guard < 500:
        n = await db.get(models.ProjectNode, cur)
        if n is None or n.parent_id is None:
            return cur
        cur = n.parent_id
        guard += 1
    return cur


async def _node_level_of(db, node_id: int) -> int:
    """沿 parent 链数层级（根=1）。"""
    lv = 1
    cur = node_id
    guard = 0
    while guard < 500:
        n = await db.get(models.ProjectNode, cur)
        if n is None or n.parent_id is None:
            return lv
        cur = n.parent_id
        lv += 1
        guard += 1
    return lv


# ---- 树视图构造（扁平 + 前端自组装；level/has_children 由后端推导）----
def _node_read(n: models.ProjectNode, level: int, has_child: bool,
               frozen: int) -> schemas.ProjectNodeRead:
    return schemas.ProjectNodeRead(
        id=n.id, contract_id=n.contract_id, parent_id=n.parent_id, code=n.code, name=n.name,
        node_type=n.node_type, sort_order=n.sort_order, is_active=n.is_active,
        remark=n.remark, level=level, has_children=has_child,
        frozen_device_count=frozen, created_at=n.created_at,
    )


def _build_node_tree(nodes: List[models.ProjectNode],
                     frozen_by_node: Dict[int, int]) -> List[schemas.ProjectNodeRead]:
    """整棵项目树：根(level=1) → BFS 推导 level。"""
    by_id = {n.id: n for n in nodes}
    child_map: Dict[int, List[int]] = {}
    for n in nodes:
        if n.parent_id is not None:
            child_map.setdefault(n.parent_id, []).append(n.id)
    level_of: Dict[int, int] = {}
    stack = [(n.id, 1) for n in nodes if n.parent_id is None]
    while stack:
        nid, lv = stack.pop()
        level_of[nid] = lv
        for c in child_map.get(nid, []):
            stack.append((c, lv + 1))
    out = []
    for n in nodes:
        out.append(_node_read(
            n, level_of.get(n.id, 1),
            n.id in child_map,
            frozen_by_node.get(n.id, 0),
        ))
    return out


def _cat_read(c: models.CommissioningCategory, level: int, has_child: bool,
              device_count: int = 0, template_count: int = 0,
              subtree_device_count: int = 0, subtree_template_count: int = 0) -> schemas.CommissioningCategoryRead:
    return schemas.CommissioningCategoryRead(
        id=c.id, project_id=c.project_id, parent_id=c.parent_id, name=c.name,
        sort_order=c.sort_order, is_active=c.is_active, remark=c.remark,
        level=level, has_children=has_child, created_at=c.created_at,
        device_count=device_count, template_count=template_count,
        subtree_device_count=subtree_device_count, subtree_template_count=subtree_template_count,
    )


async def _cat_tree_with_counts(db, project_id) -> List[schemas.CommissioningCategoryRead]:
    """某项目分类树（扁平 + parent_id + 直接/子树挂载计数）。

    返回每个节点：device_count/template_count（直接计数）+ subtree_device_count/
    subtree_template_count（含所有后代的分类汇总，供前端徽标与删除门禁）。
    """
    cats = (await db.execute(
        select(models.CommissioningCategory)
        .where(models.CommissioningCategory.project_id == project_id)
        .order_by(models.CommissioningCategory.sort_order, models.CommissioningCategory.id)
    )).scalars().all()
    ids = [c.id for c in cats]
    child_map: Dict[int, List[int]] = {}
    for c in cats:
        if c.parent_id is not None:
            child_map.setdefault(c.parent_id, []).append(c.id)
    level_of: Dict[int, int] = {}
    stack = [(c.id, 1) for c in cats if c.parent_id is None]
    while stack:
        cid, lv = stack.pop()
        level_of[cid] = lv
        for cc in child_map.get(cid, []):
            stack.append((cc, lv + 1))
    # 直接计数（GROUP BY category_id）
    dev_counts: Dict[int, int] = dict(
        (await db.execute(
            select(models.Device.category_id, func.count(models.Device.id))
            .where(models.Device.category_id.in_(ids))
            .group_by(models.Device.category_id)
        )).all()
    ) if ids else {}
    tpl_counts: Dict[int, int] = dict(
        (await db.execute(
            select(models.CommissioningTemplate.category_id, func.count(models.CommissioningTemplate.id))
            .where(models.CommissioningTemplate.category_id.in_(ids))
            .group_by(models.CommissioningTemplate.category_id)
        )).all()
    ) if ids else {}
    # 子树汇总（后序遍历：节点 = 自身直接 + 各子树汇总）
    sub_dev: Dict[int, int] = {}
    sub_tpl: Dict[int, int] = {}
    order: List[int] = []
    seen: set = set()
    def _visit(cid):
        if cid in seen:
            return
        seen.add(cid)
        for ch in child_map.get(cid, []):
            _visit(ch)
        order.append(cid)
    for c in cats:
        if c.parent_id is None:
            _visit(c.id)
    for cid in order:
        d = dev_counts.get(cid, 0)
        t = tpl_counts.get(cid, 0)
        for ch in child_map.get(cid, []):
            d += sub_dev.get(ch, 0)
            t += sub_tpl.get(ch, 0)
        sub_dev[cid] = d
        sub_tpl[cid] = t
    out = []
    for c in cats:
        out.append(_cat_read(
            c, level_of.get(c.id, 1), c.id in child_map,
            dev_counts.get(c.id, 0), tpl_counts.get(c.id, 0),
            sub_dev[c.id], sub_tpl[c.id],
        ))
    return out


# ---- ACL 判定装载（每请求一次，列表脱敏 / 单点鉴权共用）----
async def _visible_node_ids(db, user) -> Optional[set]:
    """返回用户可见项目节点集；None = 全量可见（无任何配置授权树）。"""
    ctx = await build_project_acl_from_db(db)
    if _is_admin(user):
        return None
    return ctx.visible_nodes(user.id, ACCESS_READ)


async def _require_node_write(db, user, node_id: int) -> None:
    """节点级写闸（v2.1 Q8：ACL 授权即能力，全局码兜底）——判定在
    commissioning_perm.project_node_write_reason 单一真源，router / 附件写闸共用。"""
    reason = await project_node_write_reason(db, user, node_id)
    if reason:
        raise HTTPException(403, reason)


# ---- v2.6 共享模板库（池内模板）的写闸与公共工具 ----
def _require_shared_write(user: models.User) -> None:
    """**共享模板库**的写闸：池内模板不属任何项目 ⇒ 用**全局码**，不走节点级 ACL。

    规则（与 `project_node_write_reason` 的前两条对齐）：
      · super-admin（`user:manage`）直通；
      · 否则须持 `commissioning:write`。

    ⚠️ **复用现有全局码是刻意的取舍**（不新开权限码 ⇒ 不触发「权限码 6 处同步点」）；
       代价 = 「凡持 `commissioning:write` 者皆可改共享模板」。维护者变多时再收紧成独立码
       —— 那是一次独立评估（要连带改 `permissions.py` 的目录与回填迁移）。
    ⚠️ **别复用 `_require_node_write`**：它要一个 node_id，而池内模板**没有可挂的项目节点**
       （`category_id IS NULL`）—— 这正是本函数存在的理由。
    """
    if has_permission(user, ADMIN_CODE) or has_permission(user, "commissioning:write"):
        return
    raise HTTPException(403, "共享模板库需要 commissioning:write 权限")


def _apply_common_template_fields(tpl: models.CommissioningTemplate,
                                  body: schemas.CommissioningTemplateUpdate,
                                  stage_ids: Optional[set] = None) -> None:
    """把 PATCH 入参里「项目内 / 池内**语义相同**」的字段应用到模板（不含 name 与 category_id）。

    ⚠️ 刻意**不**收 name / category_id：这两者的校验规则两个分支**不同** ——
       项目内按 (category_id, name) 查重且允许迁移分类；池内按 name 全局查重且禁止迁移。

    等价重构说明（2026-09-27）：本函数是把 `update_template` 里原本内联的那几段字段赋值
    原样提出来的，**行为逐字不变**；既有模板 CRUD 用例覆盖这条路径。

    `stage_ids`（`R-0161` 刀 5）：**项目内**模板传「该项目全部阶段 id 集合」⇒ 校验项标签归属；
    池内模板传 `None` ⇒ 强制清空 `stages`（池内无项目上下文，理由见 `create_shared_template`）。
    """
    if body.description is not None:
        tpl.description = body.description
    # ⚠️ `default_install_location` **不再写入**（2026-10-10 使用者指正「默认安装位置不应在
    #    模板中」）：位置是**设备属性**（每台不同、装好后固定），模板持有它只会让批量生成
    #    静默给全批设备填同一个多半错误的位置 ⇒ 改由 `DeviceBatchIn.install_location` 按次给。
    #    刻意**不删列、不删 schema 字段**（读侧仍保留）：存量模板里已有该值，删了会读不出来
    #    （与迁移 0076 的 `is_void` 同思路：只停写、不破坏读）。
    if body.items is not None:
        items = [it.model_dump() for it in body.items]
        _validate_template_items(items)
        if stage_ids is None:
            for it in items:
                it["stages"] = []
        else:
            _validate_item_stages(items, stage_ids)
        tpl.items = items      # v2.1.2：只影响以后新生成设备；已生成设备持有自身 items 快照
    if body.preconditions is not None:
        pres = [it.model_dump() for it in body.preconditions]
        _validate_template_preconditions(pres)
        tpl.preconditions = pres   # v2.4：同上，已生成设备持有 preconditions 快照
    if body.is_active is not None:
        tpl.is_active = body.is_active
    if body.remark is not None:
        tpl.remark = body.remark


# ---- 模板适用物料（M:N，v1.6.1 §3.1 / §6.1）----
#: 模板清单的**配置期口径**（`docs/contracts/commissioning.md:66-84`）：
#: **允许引用停用物料，不拦、不 400**。理由与「模板项的所属阶段」逐字同构 ——
#: 停用 ≠ 归属非法；若校验层顺手加 `is_active` 过滤，已绑的那行在界面上会「看得见却取消不掉」；
#: 且配置与使用本就解耦（先配好、后启用）。
async def _template_material_ids_map(db: AsyncSession,
                                     template_ids: List[int]) -> Dict[int, List[int]]:
    """一次聚合取「模板 id → 物料 id 列表」。

    ⚠️ 列表页**必须**用这个：模板 100 行若逐行查清单就是 100 次查询。
    """
    if not template_ids:
        return {}
    rows = (await db.execute(
        select(models.CommissioningTemplateMaterial.template_id,
               models.CommissioningTemplateMaterial.material_id)
        .where(models.CommissioningTemplateMaterial.template_id.in_(template_ids))
        .order_by(models.CommissioningTemplateMaterial.template_id,
                  models.CommissioningTemplateMaterial.material_id)
    )).all()
    out: Dict[int, List[int]] = {}
    for tid, mid in rows:
        out.setdefault(tid, []).append(mid)
    return out


async def _set_template_materials(db: AsyncSession, tpl: models.CommissioningTemplate,
                                  material_ids: Optional[List[int]]) -> None:
    """**全量替换**模板的适用物料清单（`[]` = 清空；`None` = 不动）。

    - 全量替换而非增量 add/remove：前端是多选弹窗，增量接口会造出
      「两个弹窗并发编辑互相覆盖」的经典问题（§6.1）。
    - 重复 id **去重保序**；不存在的物料 400 可读文案（不让 FK 的 IntegrityError 变成 500）。
    - **不校验 `is_active`**（见上方配置期口径）；也**不校验 `tracking_mode`** ——
      数量物料在界面上不列（永远筛不出码，是噪音），但存量里有人绑过就照常保留。
    - 同事务 bump `updated_at`：模板列表的「适用物料 N」与看板指纹都以它为判据（§12）。
    """
    if material_ids is None:
        return
    ids = list(dict.fromkeys(int(i) for i in material_ids))
    if ids:
        found = set((await db.execute(
            select(models.Material.id).where(models.Material.id.in_(ids))
        )).scalars().all())
        missing = [i for i in ids if i not in found]
        if missing:
            raise HTTPException(400, f"物料不存在：{missing[0]}")
    await db.execute(sa_delete(models.CommissioningTemplateMaterial).where(
        models.CommissioningTemplateMaterial.template_id == tpl.id))
    for mid in ids:
        db.add(models.CommissioningTemplateMaterial(template_id=tpl.id, material_id=mid))
    # ⚠️ 必须用 **Python 端可调用**（不是 onupdate=func.now()）：同 `CommissioningTemplate.updated_at`
    #    的注释 —— SQL 表达式会让 ORM 标记该列过期，asyncpg 下触发 MissingGreenlet。
    tpl.updated_at = datetime.now(timezone.utc)


async def _copy_template_materials(db: AsyncSession, src_tpl_id: int,
                                   dst_tpl: models.CommissioningTemplate) -> None:
    """把源模板的适用物料清单**整份拷到**新模板（复制/共享的 4 条路径共用）。

    ⚠️ 复制之后与源模板**再无关系**（与本板块「生成即快照」的心智一致）。
    ⚠️ 池内模板与项目内模板**都带清单**（清单不挂项目，不存在「跨项目悬空引用」问题，
       与 `items.stages` 的 `_strip_foreign_stages` 不同 —— 后者指向项目级阶段字典）。
    """
    mids = (await db.execute(
        select(models.CommissioningTemplateMaterial.material_id).where(
            models.CommissioningTemplateMaterial.template_id == src_tpl_id)
    )).scalars().all()
    for mid in mids:
        db.add(models.CommissioningTemplateMaterial(template_id=dst_tpl.id, material_id=mid))


#: `commissioning_templates.name` 的列宽（`String(200)`）—— 加后缀时按它截断 base。
_TEMPLATE_NAME_MAX = 200


def _dedup_template_name(base: str, used: set) -> str:
    """给 `base` 找一个在 `used` 里不冲突的名字：`base` → `base-2` → `base-3` …（不改 `base` 本身）。

    R-0156 的「重名自动加后缀」就落在这里 —— **不跳过、不报错**。

    ⚠️ `used` 必须**同时**装「目标分类里已存在的名字」与「本批前面几条刚落的名字」：
       只装前者的话，同一批里的相似模板会挑到同一个后缀，直到 INSERT 才撞唯一索引
       （那时整批 500，前面的都白拷了）。
    ⚠️ 本函数只做**预判**，部分唯一索引 `uq_ct_cat_name` 仍是最后一道闸；不 commit、不改库。
    ⚠️ `name` 列是 `String(200)`：加后缀前先按长度截断 base，否则超长要到 INSERT 才报错。
    """
    if base not in used:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        cand = f"{base[: _TEMPLATE_NAME_MAX - len(suffix)]}{suffix}"
        if cand not in used:
            return cand
        n += 1


# ---- 冻结 / 解冻（v2.3 仅项目树维度；同事务内调用，不 commit）----
# v2.3 语义（用户拍板 2026-09-08）：冻结/滞留只作用于宿主叶子的**直接资源**——
#   · 项目树：宿主叶子节点加子层 → 该节点直接设备冻结（frozen_node），要求迁移设备；
#     与生成这些设备的模板无关、与分类树无关。
#   · 分类树：宿主叶子分类加子层 → 只滞留该分类下的**模板**（模板冻结：不可再用于生成设备，
#     可迁移到叶子分类恢复；v2.1.2 起设备持自身 items 快照，本就与模板解耦）；
#     **不再冻结设备**（原 `devices.frozen_cat` 列已随迁移 `0002` 删除，勿加回）。
# is_frozen = 汇总位（= frozen_node），同一 UPDATE 内维护：
#   freeze: SET frozen_node=true, is_frozen=true, frozen_at=首冻才记（旧 is_frozen=false 时 now）
#   thaw:   SET frozen_node=false, is_frozen=false, frozen_at=NULL
async def _freeze_direct_devices(db, node_id: int) -> int:
    """项目树叶子节点加子层后调用：其直接设备冻结（节点维度）。返回受影响数。"""
    r = await db.execute(
        sa_update(models.Device)
        .where(models.Device.project_node_id == node_id, models.Device.frozen_node.is_(False))
        .values({
            models.Device.frozen_node: True,
            models.Device.is_frozen: True,
            models.Device.frozen_at: sa_case(
                (models.Device.is_frozen.is_(True), models.Device.frozen_at),
                else_=func.now(),
            ),
        })
    )
    return r.rowcount or 0


async def _thaw_direct_devices(db, node_id: int) -> int:
    """宿主恢复叶子（删子层）后调用：清该节点维度冻结。返回受影响数。"""
    r = await db.execute(
        sa_update(models.Device)
        .where(models.Device.project_node_id == node_id, models.Device.frozen_node.is_(True))
        .values({
            models.Device.frozen_node: False,
            models.Device.is_frozen: False,
            models.Device.frozen_at: None,
        })
    )
    return r.rowcount or 0


# ---- 同级重名查重（根级 parent_id NULL 用 is_not_distinct_from，指南 §3.6）----
async def _dup_project_node(db, parent_id: Optional[int], name: str, exclude_id: Optional[int] = None) -> bool:
    if parent_id is None:
        stmt = select(models.ProjectNode.id).where(
            models.ProjectNode.parent_id.is_(None),
            models.ProjectNode.name == name,
        )
    else:
        stmt = select(models.ProjectNode.id).where(
            models.ProjectNode.parent_id == parent_id,
            models.ProjectNode.name == name,
        )
    if exclude_id is not None:
        stmt = stmt.where(models.ProjectNode.id != exclude_id)
    return (await db.scalar(stmt)) is not None


async def _dup_category(db, project_id: int, parent_id: Optional[int], name: str,
                        exclude_id: Optional[int] = None) -> bool:
    if parent_id is None:
        stmt = select(models.CommissioningCategory.id).where(
            models.CommissioningCategory.project_id == project_id,
            models.CommissioningCategory.parent_id.is_(None),
            models.CommissioningCategory.name == name,
        )
    else:
        stmt = select(models.CommissioningCategory.id).where(
            models.CommissioningCategory.project_id == project_id,
            models.CommissioningCategory.parent_id == parent_id,
            models.CommissioningCategory.name == name,
        )
    if exclude_id is not None:
        stmt = stmt.where(models.CommissioningCategory.id != exclude_id)
    return (await db.scalar(stmt)) is not None


def _validate_template_items(items: List[dict]) -> None:
    """模板 items 校验：非空且每项必须有 name；序号按数组序（1 起）。

    空模板生成的设备没有可勾选调试项，提交记录时 items 无法匹配（见 create_record），
    永远无法完成调试 → 创建/更新模板时强制至少 1 项。
    """
    if not items:
        raise HTTPException(422, "模板至少包含 1 个调试项")
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict) or not str(it.get("name") or "").strip():
            raise HTTPException(422, f"调试项第 {i} 项缺少名称")


def _validate_template_preconditions(pres: List[dict]) -> None:
    """模板 preconditions 校验（v2.4）：可选 0~n 条；有行则每行必须有 name。"""
    for i, it in enumerate(pres, 1):
        if not isinstance(it, dict) or not str(it.get("name") or "").strip():
            raise HTTPException(422, f"前置条件第 {i} 项缺少名称")


def _validate_item_stages(items: List[dict], stage_ids: set) -> None:
    """模板 items 的 `stages` 归属校验（`R-0161` 刀 5）—— schema 注释里写明的「必须属于本项目」。

    ⚠️ 为什么必须在这里拦（而不是靠前端不写）：`stages` 是 `commissioning_stages.id`，
       而 id **只在它所属的项目内有意义**。一旦写进一个不属于目标项目的 id：
         · 读侧 `_items_of_stage` / `_stages_touched_by_items` 都按 `id in it["stages"]` 过滤
           ⇒ 该 id 在**任何**阶段都不命中 ⇒ 这个调试项**静默消失**（导入照报成功、对账全绿）。
       这正是本仓反复踩过的「静默丢弃」类事故（同款先例：分类链遇空级截断）。
    ⚠️ 只校验 **items**，不校验 preconditions —— 前置条件不参与阶段过滤（§12.2 落点 3）。
    """
    for i, it in enumerate(items, 1):
        raw = it.get("stages") if isinstance(it, dict) else None
        for sid in (raw or []):
            if not isinstance(sid, int) or isinstance(sid, bool):
                raise HTTPException(422, f"调试项第 {i} 项的 stages 必须是阶段 id 整数")
            if sid not in stage_ids:
                raise HTTPException(422, f"调试项第 {i} 项引用了不属于本项目的调试阶段（id={sid}）")


async def _project_stage_ids(db: AsyncSession, project_id: Optional[int]) -> set:
    """某项目的**全部**（含停用）阶段 id 集合 —— 用于校验项标签的归属。

    ⚠️ 含停用阶段：停用 = 「不再接受**新提交**」，**不是**「把历史标签判为非法」
       （与模板/设备的 `is_active` 语义一致）。若只收启用阶段 ⇒ 一旦停用某阶段，
       所有打了该标签的模板都改不动了（编辑保存即 422），那才是真 bug。
    """
    if project_id is None:
        return set()
    rows = (await db.execute(select(models.CommissioningStage.id).where(
        models.CommissioningStage.project_id == project_id))).scalars().all()
    return set(rows)


async def _strip_foreign_stages(items: List[dict], stage_ids: set) -> List[dict]:
    """把 items 里**不属于目标项目**的 stage_id 剔除（返回新列表，不改入参）。

    用在「复制模板到别的项目」这条路：源模板可能来自另一个项目（或池内），
    其 `stages` 里的 id 在新项目里无意义。⚠️ 这里**不能**直接 422 ——
    使用者点「复制」的诉求是「把这张表拿过来用」，因为阶段对不上就整个拒绝太生硬；
    正确做法是**保留可映射的部分、丢掉对不上的**（丢掉后该行 = 不属于任何阶段，
    使用者到项目内模板里补勾即可 —— 与前端在共享模板弹窗里的提示口径一致）。
    """
    out = []
    for it in items:
        if not isinstance(it, dict):
            out.append(it); continue
        row = dict(it)
        raw = row.get("stages") or []
        row["stages"] = [sid for sid in raw if isinstance(sid, int) and not isinstance(sid, bool) and sid in stage_ids]
        out.append(row)
    return out


# ---- 多调试阶段（R-0161）辅助：阶段取用 / 查重 / 前置校验 / 审计 ----
#: 新建项目时自动补建的默认阶段名（§11.1 规则 R2）。⚠️ 与迁移 0067 回填用的名字**逐字一致**。
DEFAULT_STAGE_NAME = "单机调试"


async def _get_stage(db: AsyncSession, sid: int) -> models.CommissioningStage:
    s = await db.get(models.CommissioningStage, sid)
    if s is None:
        raise HTTPException(404, "调试阶段不存在")
    return s


async def _dup_stage_name(db, project_id: int, name: str,
                          exclude_id: Optional[int] = None) -> bool:
    """同项目内阶段名查重（对齐 `_dup_category` 的写法；`uq_cstg_project_name` 是兜底）。"""
    stmt = select(models.CommissioningStage.id).where(
        models.CommissioningStage.project_id == project_id,
        models.CommissioningStage.name == name,
    )
    if exclude_id is not None:
        stmt = stmt.where(models.CommissioningStage.id != exclude_id)
    return (await db.scalar(stmt)) is not None


async def _stages_of_project(db, project_id: int) -> List[models.CommissioningStage]:
    """某项目全部阶段（**含停用**，按 sort_order,id 稳定排序）。"""
    return list((await db.execute(
        select(models.CommissioningStage)
        .where(models.CommissioningStage.project_id == project_id)
        .order_by(models.CommissioningStage.sort_order, models.CommissioningStage.id)
    )).scalars().all())


async def _active_stages_of_project(db, project_id: int) -> List[models.CommissioningStage]:
    """某项目**启用**阶段（汇总位重算 / 阶段进度 的基准集）。"""
    return [s for s in await _stages_of_project(db, project_id) if s.is_active]


def _validate_stage_prev(stage: Optional[models.CommissioningStage], prev: Optional[models.CommissioningStage],
                         project_id: int, own_sort_order: Optional[int] = None) -> None:
    """前置阶段校验（§12.3：只允许指向 sort_order **更小**的阶段 ⇒ 结构上杜绝环）。

    ``stage`` = 被校验的**已持久化**阶段（改阶段时传实例）；``None`` = 新建。
    ⚠️ **新建时必须传 `own_sort_order`** —— 否则排序比较整段被跳过，会放进
    「前置排序 ≥ 自己」的脏行（实测踩过：新建时指 `sort_prev=` 同序阶段被 201 接受，
    真因是原实现只在 ``stage is not None`` 时才比 sort_order，而新建路径恒传 None）。
    ``own_sort_order`` 缺省时回退读 ``stage.sort_order``（改阶段路径的主要用法）。
    """
    if prev is None:
        return
    if prev.project_id != project_id:
        raise HTTPException(422, "前置阶段必须属于同一项目")
    if stage is not None and prev.id == stage.id:
        raise HTTPException(422, "阶段不能把自己设为前置")
    own = own_sort_order if own_sort_order is not None else (stage.sort_order if stage else None)
    if own is not None and prev.sort_order >= own:
        raise HTTPException(422, "前置阶段必须排在当前阶段之前（sort_order 更小）")


async def _validate_all_prevs(db, project_id: int) -> List[str]:
    """全项目重跑前置校验，**非法者 `sort_prev` 置 NULL**（§12.3 / B1）。

    为什么需要：改某阶段的 `sort_order` 会让**别的**阶段的 `sort_prev` 变非法
    （A 排到 B 后面，而 C 的前置还指着 A）⇒ 库里会出现「prev 的 sort_order ≥ 自己」的脏行，
    环检测的前提失效。**只在 sort_order 变更后调用**（其余路径单条校验即可）。
    返回被清掉的阶段名列表（供响应回报 `fixed_prevs`）。
    """
    stages = await _stages_of_project(db, project_id)
    by_id = {s.id: s for s in stages}
    fixed: List[str] = []
    for s in stages:
        if s.sort_prev is None:
            continue
        prev = by_id.get(s.sort_prev)
        # 前置已不存在（跨项目脏值）/ 指向自己 / 排序不再更小 ⇒ 一律清引用
        if prev is None or prev.id == s.id or prev.sort_order >= s.sort_order:
            s.sort_prev = None
            fixed.append(s.name)
    return fixed


def _stage_read(s: models.CommissioningStage, *, can_write: bool,
                stage_needed: int = 0, has_conclusion: bool = False,
                sort_prev_name: Optional[str] = None) -> schemas.StageRead:
    """组装 StageRead（`can_write` 由调用方按 `stage_write_reason` 服务端判定）。"""
    return schemas.StageRead(
        id=s.id, project_id=s.project_id, name=s.name, code=s.code,
        sort_order=s.sort_order, is_active=s.is_active, sort_prev=s.sort_prev,
        sort_prev_name=sort_prev_name, remark=s.remark,
        # R-0320：DB 列是 str，CHECK 约束保证取值域 ⇒ cast
        depend_mode=cast('Literal["hard", "soft", "warn"]', s.depend_mode),
        created_at=s.created_at, updated_at=s.updated_at,
        can_write=can_write, stage_needed=stage_needed, has_conclusion=has_conclusion,
    )


#: 阶段更新时进入审计快照的字段（读法甲：`before_json`/`after_json` 只记**差异字段**，
#: `snapshot_json` 记**变更后全量**，供事后追因不必回放整条链）。
_STAGE_TRACKED = ("name", "code", "sort_order", "is_active", "sort_prev", "depend_mode", "remark")


def _stage_snapshot(s: models.CommissioningStage) -> dict:
    """阶段**字段级**全量快照（供 `before_json`/`after_json` 求差）。

    ⚠️ 注意别与 `snapshot_json` 混淆：`snapshot_json` 存的是**派生结果快照**
    （`_derive_stage_snapshot`），本函数只服务"改了什么字段"这件事（§12.10.3 读法甲）。
    """
    return {k: getattr(s, k) for k in _STAGE_TRACKED}


async def _derive_stage_snapshot(db, project_id: int) -> dict:
    """**派生结果快照**（§12.10.3 读法甲）：当场算一次"受影响的各设备各阶段派生状态"。

    ⚠️ **只留痕、永不参与业务判定** —— 阶段状态始终当场派生 ⇒ 不引入第二真源。
    ⚠️ 只在**结构变化**（`sort_order` / `sort_prev` / `depend_mode`）时调用：这些才会改派生结果；
       改名/改备注调用它纯属浪费（会白扫全项目设备）。调用点见 `update_stage`。
    ⚠️ 快照形态刻意**只收「有派生意义的阶段」**（有项或有结论行，同 `_recompute_device_status`
       的 relevant 判据）⇒ 无项阶段不入快照，避免把几千个"本来就无意义"的格子写进 JSON。
    ⚠️ 每设备每阶段一行 `{device_code, stage_name, state}` —— **用名字而非 id**：
       快照是给人事后追因看的，id 在阶段/设备删除后就成"孤儿数字"。
    """
    stages = await _stages_of_project(db, project_id)
    stages = [s for s in stages if s.is_active]     # 停用阶段不参与"可提交/门禁"派生
    if not stages:
        return {"devices": []}
    dev_rows = (await db.execute(select(models.Device).where(
        models.Device.project_node_id.in_(await _subtree_ids(db, project_id))
    ))).scalars().all()
    if not dev_rows:
        return {"devices": []}
    dev_ids = [d.id for d in dev_rows]
    # 一次查全：结论行 + 已提交阶段（避免 per-device 查询）
    states_by_dev: Dict[int, Dict[int, str]] = {}
    for r in (await db.execute(
        select(models.CommissioningDeviceStageState).where(
            models.CommissioningDeviceStageState.device_id.in_(dev_ids))
    )).scalars().all():
        states_by_dev.setdefault(r.device_id, {})[r.stage_id] = r.status
    submitted_by_dev = await _submitted_stages_of_devices(db, dev_ids)
    # 🔴 P3-6：阶段表索引，供循环内 `_stage_prev_blocked` 查前置用（消 N+1）；
    # 语义与函数内原本的 `db.get(Stage, sort_prev)` **完全相同**（同一批已加载的对象）。
    _stage_by_id: Dict[int, models.CommissioningStage] = {s.id: s for s in stages}

    out_devices: List[dict] = []
    for dev in dev_rows:
        states = states_by_dev.get(dev.id, {})
        submitted = submitted_by_dev.get(dev.id, set())
        # 与 `_stage_rows_for_device` 同口径算派生态（但不判权限 ⇒ 不传 user/memo）
        rows: List[dict] = []
        # 🔴 2026-10-21（R-0214）：手工建档设备（`dev.items` 为空）⇒ **全部启用阶段**
        #   都画点（与 `_relevant_stages_for_device` 同口径：每个启用阶段都是它的自由
        #   录入范围，不能因「还没结论行」就不画 —— 否则列表页点串会比进度条少阶段）。
        free_form_dev = not (dev.items or [])
        for s in stages:
            if not free_form_dev and not (_items_of_stage(dev.items, s.id) or s.id in states):
                continue                            # 无项又无结论 ⇒ 该阶段对该设备无意义
            st = states.get(s.id)
            if st == COMMISSIONING_PASSED:
                state = "passed"
            elif st == COMMISSIONING_FAILED:
                state = "failed"
            elif s.id in submitted:
                state = "in_progress"
            else:
                # 🔴 P3-6：传入本设备已持有的 states 与 stages 表（消 N+1）
                blocked = await _stage_prev_blocked(db, dev, s, states=states,
                                                    prev_stages=_stage_by_id)
                state = "blocked" if blocked is not None else "ready"
            rows.append({"stage_name": s.name, "state": state})
        if rows:
            out_devices.append({"device_code": dev.code, "stages": rows})
    return {"devices": out_devices}


def _stage_audit(actor_id: int, project_id: int, action: str,
                 stage_id: Optional[int] = None, device_id: Optional[int] = None,
                 before: Optional[dict] = None, after: Optional[dict] = None,
                 snapshot: Optional[dict] = None) -> models.CommissioningStageAudit:
    """构造一条阶段审计行（append-only；**只构造不提交** —— 由调用方随业务同事务 commit）。

    ⚠️ `action` 受 `ck_csa_action` 约束：sort/depend/create/update/deactivate/skip/delete/reopen。
    ⚠️ `skip` 必须带 `device_id`（§9-A1：没有它就追不出"哪台设备跳了哪个前置"）。
    """
    def _dump(d):
        return None if d is None else json.dumps(d, ensure_ascii=False, default=str)

    return models.CommissioningStageAudit(
        actor_id=actor_id, project_id=project_id, action=action,
        stage_id=stage_id, device_id=device_id,
        before_json=_dump(before), after_json=_dump(after), snapshot_json=_dump(snapshot),
    )


def _stage_diff(before: dict, after: dict) -> Tuple[dict, dict]:
    """取前后快照的**差异字段**（两个 dict 只含变化的键；无变化则都为空 dict）。"""
    b = {k: v for k, v in before.items() if after.get(k) != v}
    a = {k: v for k, v in after.items() if before.get(k) != v}
    return b, a


def _stage_action_of(before: dict, after: dict) -> str:
    """按差异字段推导 action（`is_active` 变化优先记为 deactivate —— 前端有独立按钮）。"""
    if before.get("is_active") != after.get("is_active"):
        return "deactivate"
    if before.get("sort_order") != after.get("sort_order") or before.get("sort_prev") != after.get("sort_prev"):
        return "sort"
    if before.get("depend_mode") != after.get("depend_mode"):
        return "depend"
    return "update"


# ========== 1.5 调试阶段（R-0161 v3.0 多调试阶段；排在项目树之后、分类树之前）==========
# 权限口径（§12.9 C-5 / §11.4 B11）：
#   · **读**（GET）走既有 commissioning:read / report —— 阶段是台账的一部分；
#   · **增删改**（POST/PATCH/DELETE）要求 commissioning:stage_manage **且**项目可写
#     （两把锁：前者是"能不能管阶段这个东西"，后者是"能不能动这个项目的配置"）。
#   ⚠️ 阶段**内的调试数据**（提交/reopen）**不看本码**，看 commissioning:write +
#      `stage_write_reason` 的阶段授权 —— 两者别混（见 commissioning_perm docstring）。

# 🔴 子路由聚合在 `app/main.py`（2026-12-06 导入环修复）。
#    本文件是 6 个 comm_* 子模块的**共享 helper 层**；底部 include 子模块会与
#    「子模块顶部取本文件 helper」构成环（comm_device 先导入时直接 AttributeError）。
#    聚合改由 `main.py` 直接做（子路由自带 prefix="/commissioning" 与 tags）。
#    `_StageProbe` 也不再从这里再导出：唯一消费方（tests）直接 import comm_stage。
