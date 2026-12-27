"""调试 · 调试记录（R-0336 4B：从 commissioning.py 按域拆出）。"""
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
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, func, delete as sa_delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..asset_code import normalize_material_code
from ..constants import COMMISSIONING_FAILED, COMMISSIONING_PASSED, COMMISSIONING_PENDING
from ..commissioning_perm import stage_write_reason
from ..database import get_db
from ..deps import get_current_user
from ..permissions import require_any

from ..numbering_alloc import allocate_no  # 记录号 CR 复用同一编号引擎（_NO_COLUMNS 已注册）




from .commissioning import (
    _compute_stage_status_cumulative, _get_device, _get_stage, _get_stage_state,
    _items_of_stage, _open_segment_id, _project_root_of, _recompute_device_status,
    _require_node_write, _stage_audit, _stage_items_or_full_snapshot, _stage_prev_blocked,
    _visible_node_ids,
)
from .comm_asset import assemble_asset

router = APIRouter(prefix="/commissioning", tags=["调试管理"])


# ============================== 5. 调试记录 ==============================
#: 「配合调试单位/人员」里**禁止**的分隔符（2026-10-09 需求：多个单位/人员**必须用 `/`**）。
#: ⚠️ 为什么禁而不是"兼容"：这列会被读侧当**名单**解析/展示，混用 3 种分隔符
#:    ⇒ 「谁参与了这轮调试」永远只能靠人眼猜。宁可 422 让人改一次。
_BAD_NAME_SEPARATORS = "、，,;；:：｜|　\t\n\r"


def _norm_performer_name(raw: Optional[str]) -> Optional[str]:
    """归一化「配合调试单位/人员」：去空白 + 合并多余 `/` + 拒其它分隔符（返回 None 或干净串）。

    - 空 / 全空白 ⇒ `None`（**可空**：没有配合单位时不硬塞）；
    - 用 `/` 分隔多个单位或人名（需求硬规则）；`A//B`、`/A`、`A/` 一律**归一**为 `A/B`；
    - 出现 ``、，,;；:：｜|`` / 换行 / 制表符等其它分隔符 ⇒ **422**（带 offending 字符，
      前端可直接提示）。⚠️ 判别**在归一之前**做：先把换行折成空格就永远查不出「漏打 `/` 的多行名单」。
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    bad = sorted({c for c in _BAD_NAME_SEPARATORS if c in s})
    if bad:
        shown = " ".join("\\n" if c == "\n" else "\\t" if c == "\t" else c for c in bad)
        raise HTTPException(
            422, f"配合调试单位/人员含不支持的分隔符 {shown}：多个单位/人员请用「/」分隔")
    parts = [p.strip() for p in s.split("/")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    out = "/".join(parts)
    if len(out) > 200:
        raise HTTPException(422, "配合调试单位/人员合计不能超过 200 字")
    return out


def _performer_display(user_name: Optional[str], performer_name: Optional[str]) -> Optional[str]:
    """记录列表/详情的「调试人员」展示串：`登录人 / 配合单位人员`（后者可空 ⇒ 只显示登录人）。

    ⚠️ 存量行（`performed_by` 为空的老外协记录）⇒ 只显示 `performer_name`，显示层无需再分叉。
    """
    a = (user_name or "").strip()
    b = (performer_name or "").strip()
    if a and b:
        return f"{a} / {b}"
    return a or b or None


@router.get("/devices/{device_id}/records", response_model=List[schemas.CommissioningRecordRead])
async def list_device_records(
    device_id: int,
    response: Response,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_any("commissioning:read", "commissioning:report")),
):
    """S9 分页：默认 200 条/页（SQL 侧 limit/offset），X-Total-Count 回传全量数；
    仅加载当前页记录的 items 明细，避免切掉页的无效加载。"""
    dev = await _get_device(db, device_id)
    vis = await _visible_node_ids(db, user)
    if vis is not None and dev.project_node_id not in vis:
        raise HTTPException(403, "无权查看该设备")
    total = await db.scalar(
        select(func.count()).select_from(models.CommissioningRecord)
        .where(models.CommissioningRecord.device_id == device_id)
    )
    # 本端点是全仓唯一的**真 SQL 侧分页**（COUNT(*) + .offset().limit()），不存在「全量 rows」，
    # 故不经 helpers.paginate —— 门禁 R3 以此为豁免（# paginate-exempt）。
    response.headers["X-Total-Count"] = str(total or 0)  # paginate-exempt：SQL 侧分页，见上
    records = (await db.execute(
        select(models.CommissioningRecord)
        .where(models.CommissioningRecord.device_id == device_id)
        .order_by(models.CommissioningRecord.id.desc())
        .offset(offset)
        .limit(limit)
    )).scalars().all()
    if not records:
        return []
    rec_ids = [r.id for r in records]
    items_rows = (await db.execute(
        select(models.CommissioningRecordItem)
        .where(models.CommissioningRecordItem.record_id.in_(rec_ids))
        .order_by(models.CommissioningRecordItem.record_id, models.CommissioningRecordItem.item_no)
    )).scalars().all()
    items_by_rec: Dict[int, list] = {}
    for it in items_rows:
        items_by_rec.setdefault(it.record_id, []).append(
            schemas.RecordItemRead.model_validate(it))
    uids = {r.performed_by for r in records if r.performed_by}
    unames = {}
    if uids:
        unames = {u.id: u.username for u in (await db.execute(
            select(models.User).where(models.User.id.in_(uids)))).scalars().all()}
    sid_set = {r.stage_id for r in records if r.stage_id}
    sname = {}
    if sid_set:
        sname = {s.id: s.name for s in (await db.execute(
            select(models.CommissioningStage)
            .where(models.CommissioningStage.id.in_(sid_set)))).scalars().all()}
    out = []
    for r in records:
        rd = schemas.CommissioningRecordRead.model_validate(r)
        rd.device_code = dev.code
        rd.stage_name = sname.get(r.stage_id) if r.stage_id else None
        rd.items = items_by_rec.get(r.id, [])
        # 🔴 2026-10-09：`performer_display` 由「二选一」改为「登录人 / 配合单位人员」**拼接**
        #    （两者都记）。存量行 `performed_by` 为空 ⇒ `unames.get(None)` = None ⇒ 退化为只显名字。
        rd.performer_display = _performer_display(
            unames.get(r.performed_by) if r.performed_by else None, r.performer_name)
        out.append(rd)
    return out


@router.post("/devices/{device_id}/records", response_model=schemas.CommissioningRecordRead)
async def create_record(
    device_id: int, body: schemas.RecordCreateIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """提交一轮调试（v3.0 **按阶段**）。

    与 v2.1 的差异（§3.1）：
    ① 写闸从**设备级**细化为 ``stage_write_reason``（项目写 ∧ 阶段授权，§12.5）；
    ② ``passed`` 拦截从**设备级**改为**阶段级**（只拦该阶段已通过）；
    ③ 新增前置门禁（硬门禁 409 / 软提示 + ``confirm_skip`` 二次确认）；
    ④ items 校验从「设备快照**全集**相等」改为「该阶段**子集**相等」；
    ⑤ 同事务维护阶段结论（懒创建/更新）+ 重算设备**汇总位**；跳阶段写 ``skip`` 审计。

    🔴 2026-10-09 调试人员口径：``performed_by`` **恒 = 提交人（登录账号）**，
    ``performer_name`` = 配合调试单位/人员（可空，多个用 ``/`` 分隔）⇒ 两者**都记**。
    ⚠️ 同日取消「安装位置」：位置是**设备属性**且装好后固定 ⇒ 记录表**不再有该列**
    （迁移 0075 删列）；旧客户端传 ``install_location`` 一律忽略。
    """
    dev = await _get_device(db, device_id)
    await _require_node_write(db, user, dev.project_node_id)   # ① 项目级写闸（不变）
    if dev.is_frozen:
        raise HTTPException(400, "设备已冻结（挂载点失效），请先迁移解冻后再调试")
    # 🔴 2026-10-10：作废设备**不可调试**（查在 `is_active` 之前 ——
    #    作废必然置停用，若只靠 `is_active` 报错会给出「已停用」这个**误导性理由**，
    #    使用者会去点「启用」而那永远无效（作废后启用不可达）⇒ 必须报「已作废」）。
    if dev.is_void:
        raise HTTPException(400, "设备已作废，不能调试；如需继续请先「恢复在册」并启用")
    if not dev.is_active:
        raise HTTPException(400, "设备已停用，不能调试")

    # ---- ② 装配闸（2026-12-15，方案 v1.6.1 §6.4 判定矩阵；同日用户拍板改为**选填**）----
    # 调试**不强制**选实物码 —— 设备可能不是本公司的：
    #   · 带码（机位空着）⇒ 同事务装配并归属新段（下面的 `elif body.asset_code`）；
    #   · 勾外部 ⇒ `asset_external=true`、记录不归属段；
    #   · **都不选** ⇒ 照常提交，记录 `device_asset_id = NULL`、设备不标外部（不是绕过口：
    #     这一段调试记录不归任何实物，之后装配也不会把历史算进新件 —— 见 `assemble_asset`
    #     的「只回填一次」与 `_compute_stage_status_cumulative` 的段过滤）。
    # 顺序：本段在阶段校验之前 —— 它判的是「这台机器上装的是哪一件」，
    # 比「提交哪个阶段」更前置（§5.2 的步骤 3 / 4）。
    open_seg_id = await _open_segment_id(db, dev.id)
    seg_count = await db.scalar(
        select(func.count(models.CommissioningDeviceAsset.id)).where(
            models.CommissioningDeviceAsset.device_id == dev.id)
    ) or 0
    if open_seg_id is not None:
        if body.external:
            raise HTTPException(
                400, "该设备当前装着实物码，不能标记为「非自采」；如需更换请先『拆下』")
        if body.asset_code:
            cur_seg = await db.get(models.CommissioningDeviceAsset, open_seg_id)
            cur_asset = (await db.get(models.InventoryAsset, cur_seg.asset_id)
                         if cur_seg is not None else None)
            if cur_asset is not None and \
                    normalize_material_code(body.asset_code) != cur_asset.asset_code:
                raise HTTPException(
                    400,
                    "如需更换实物，请先在设备详情『拆下』（需填原因）再装新件；"
                    "本轮提交不能顺带更换",
                )
        # 有在装件：不带码 / 带相同码 ⇒ 记录写入当前段（幂等）
        segment_id: Optional[int] = open_seg_id
    elif body.asset_code and dev.asset_external:
        raise HTTPException(400, "该设备已标记为「非自采」；请先在设备详情清除该标记，再装配实物")
    elif body.asset_code:
        # 首轮装配与记录**同事务**：装配失败 ⇒ 整笔回滚（不留「装了码但记录没提交」）。
        # ⚠️ 用保存点包住：class 23 会继续上抛（exception_handlers 明写），
        #    捕获后转 409；没有保存点的话回滚会连带丢掉本轮记录。
        try:
            async with db.begin_nested():
                seg = await assemble_asset(
                    db, dev, user, body.asset_code, body.override_reason)
        except IntegrityError:
            raise HTTPException(409, "该实物码刚刚被其它设备占用，请刷新后重试")
        segment_id = seg.id
    elif body.external:
        dev.asset_external = True
        segment_id = None
    else:
        # 2026-12-15（用户二次拍板，推翻当天早些时候的 v1.6.2「选填」）：**严格二选一** ——
        # 机位空着时必须扫我方实物码或勾「非本公司采购」，不许都不选。
        # ⚠️ 本分支只在**机位空着**时到达：有在装段走上面的 `open_seg_id is not None`，
        #    那一路不带码/不勾外部是合法的（记录写当前段），不要在这里误伤。
        raise HTTPException(
            400, "请扫实物码，或勾选「非本公司采购（无实物码）」；二者只能选一项")

    # ---- ①' 阶段写闸：阶段须存在 / 同项目 / 启用，且用户获该阶段授权 ----
    stage = await _get_stage(db, body.stage_id)
    if stage.project_id != await _project_root_of(db, dev.project_node_id):
        raise HTTPException(422, "调试阶段与设备不属于同一项目")
    if not stage.is_active:
        raise HTTPException(400, "该阶段已停用，不能提交")
    reason = await stage_write_reason(db, user, dev, stage.id)
    if reason:
        raise HTTPException(403, reason)

    # ---- ② 阶段级 passed 拦截（不再看设备汇总位）----
    # ⚠️ 顺序说明（保留原注释的教训）：本段必须在「人员归一化」**之前**返回，
    #    否则锁定态（400）会被人员 422 抢答（实测踩过：`test_e1` 期望 400 实得 422）。
    dss = await _get_stage_state(db, dev.id, stage.id)
    if dss is not None and dss.status == COMMISSIONING_PASSED:
        raise HTTPException(400, "该阶段调试已完成（锁定），如需复测请先“重开该阶段”")

    # ---- ②' 调试人员（2026-10-09 新口径）：登录人 + 配合调试单位/人员 ----
    # `performed_by` **恒 = 当前登录用户**（前端不再选人；请求里传的一律忽略）
    # ⇒ 「谁提交的这轮」永远真实可追溯，且断掉代填他人账号的路径。
    # `performer_name` = 配合单位/人员（可空），多个用 `/` 分隔（不合规 ⇒ 422）。
    coop_name = _norm_performer_name(body.performer_name)

    # ⚠️ **已删除**（2026-10-20 `R-0208`）：原「②'' 取该阶段最新一轮 + prev_items」整段 ——
    #   它只服务于旧的「沿用」机制（把上一轮结果抄进本轮明细）。新口径下
    #   `_compute_stage_status_cumulative` 自行按 record 倒序取每个项的最新明细，
    #   不再需要预先物化上一轮。⚠️ 旧实现还存在一处隐患：一轮里同一 item_no 只会一行，
    #   但 `prev_items[it.item_no] = it` 对重复 item_no 是**后者覆盖前者**，静默丢数据。
    # ⚠️ 「全跳过」（本轮一项都不调）由 `RecordCreateIn.items` 的 `min_length=1` 挡住。

    # ---- ③ 前置门禁（硬门禁 409 / 软提示 + confirm_skip）----
    prev_block = await _stage_prev_blocked(db, dev, stage)
    if prev_block is not None:
        # ⚠️ 拆下/换件后阶段结论行已被删 ⇒ `_stage_prev_blocked` 会把「本阶段已经提交过」判成
        #    「没提交过」，后序阶段被硬 409 挡住。语义上这是对的（新件从零开始），
        #    但现场一定会当 bug 报，故文案要说明原因（方案 §5.3 的告知条）。
        _seg_hint = "（本设备已更换实物，前置阶段需重新调试）" if seg_count else ""
        if stage.depend_mode == "hard":
            raise HTTPException(
                409, f"前置阶段「{prev_block.name}」未通过，不能提交本阶段（硬门禁）{_seg_hint}")
        if not body.confirm_skip:
            raise HTTPException(
                409, f"SKIP_CONFIRM_REQUIRED：前置阶段未通过，需确认跳阶段{_seg_hint}")

    # ---- ④ items 校验：该阶段快照**子集**相等 ----
    # 项集合口径的**唯一实现在 `_stage_items_or_full_snapshot`**（三档说明见其 docstring）；
    # 此处不再复述判据 —— 原先「结论计算」与「提交校验」各写一遍，任一处漂移都会造成
    # 「提交门禁与结论判定不一致」。
    stage_items = _stage_items_or_full_snapshot(dev.items, stage.id)
    # 🔴 2026-10-20（`R-0208`）沿用项处理**整体改写**（旧口径见下方注释块）：
    #   `skip_item_nos` 由「补齐全阶段的必填手段」降级为**兼容字段**，前端不再发。
    #   ⚠️ **不再把沿用项写进本轮明细** —— 旧写法硬编码 `result="passed"`，那会把
    #      上一轮**没通过**的项洗成通过，与新口径「以最新一轮为准」直接冲突。
    #      新口径下"该项历史结论"由 `_compute_stage_status_cumulative` 查历史得出，
    #      不需要往本轮明细里塞沿用行。
    if stage_items:
        req_nos = {it.item_no for it in body.items}
        unknown = req_nos - set(stage_items)
        if unknown:
            # ⚠️ 只校验「多出来的项」：**缺项是合法的**（本轮不调的项不提交）。
            raise HTTPException(
                422, f"以下调试项不属于本阶段（项已改归属？）：{sorted(unknown)}")
        name_of = {no: str((it or {}).get("name") or f"项{no}") for no, it in stage_items.items()}
    else:
        # 两种情形都走这里，均按「自由录入」处理：仅要求请求 items 自洽，名称取**提交值**
        # （R-0213：提交弹窗逐行自报项名），缺省退化「项N」。
        #   ① 设备无 items 快照（手工建档）；
        #   ② 设备有 items、但本阶段一个项都没配（项全归属其它阶段）——
        #      ⚠️ 这**不是**漏洞补丁而是现状：原先此处挂过一条「该阶段没配项」的 422，
        #      但它写在了 `if stage_items:` 分支内部，恒不可达（2026-11-09 清理时发现并删除）。
        #      要不要改成拒绝属产品口径，需单独立项，别在清理里顺手改行为。
        name_of = {it.item_no: ((it.name or "").strip() or f"项{it.item_no}")
                   for it in body.items}

    # ⚠️ **已删除的三条旧校验**（v3.0 `R-0161` §12.9 A-1 / 2026-10-09b 增量复调）：
    #   ① `(req_nos | skip_nos) != set(stage_items)` → 「本轮必须覆盖该阶段全部项」。
    #      ⇒ 直接导致**首轮被迫测满全部项**（首轮无任何可沿用项 ⇒ 沿用集合恒空）。
    #      使用者 2026-10-20 定调「调试本就要多轮，允许每轮只调部分项（含首轮）」。
    #   ② `not_passed` → 「沿用项必须在最新一轮是 passed」，报错文案在首轮语境下误导
    #      （根本没有上一轮）。真实案例：QSH-1 首轮只想调 1 项被 422「以下项上一轮未通过」
    #      挡住，而该设备该阶段零历史记录。
    #   ③ `overlap` → 「同一项不能既本轮调试又沿用」（随 ①② 一并失去意义）。
    #   `items` 仍由 schema 兜底 `min_length=1`（防"本轮一项都不调"的空转记录）。

    # 本轮写入的明细 = **仅实测项**（不再附加沿用行，理由见上方注释）
    # 🔴 2026-10-10（迁移 0078）：每项多带一个 `test_data`（**实测数据**，调试端录）。
    final_rows: list = [(it.item_no, name_of.get(it.item_no, f"项{it.item_no}"),
                         it.result, it.note, it.test_data) for it in body.items]

    # `rec.result` = **这一轮记录**的结论（记录列表显示用）= 本轮提交的项是否全过。
    # ⚠️ 它**不再等于**阶段结论：阶段结论走下面的累积式判定（跨轮）。
    result = COMMISSIONING_PASSED if all(r == COMMISSIONING_PASSED for _, _, r, _, _ in final_rows) else COMMISSIONING_FAILED

    # 🔴 2026-10-20（R-0209）：CR 编号**按每台设备独立** —— {CONTRACT} 槽传设备编号
    #    （模板静态段 = CR-<设备编号>-，扫描/锁都按它分组 ⇒ 每台设备各自从 001 起算，
    #     如 CR-QSH-2-001；存量 CR-001 形式与新形式按字面前缀共存，互不撞号）。
    #    ⚠️ 截断到 40 字符：record_no 列 String(50)，出厂 {SEQ:3} 下最坏
    #       3+40+1+3=47 ≤ 50（{SEQ:6} 恰好 50）；设备编号理论上限 100，不截断有
    #       极小概率撑爆列（DataError 500）。两台编号前 40 字符相同的设备会共享一个
    #       scope（顺序计数、仍不撞唯一约束），可接受。
    #    ⚠️ 空编号兜底 str(dev.id)：code 非空但防御性处理 —— 空串会让 {CONTRACT}
    #       渲染直接抛 ValueError（500），兜底值保证任何设备都能取到号。
    scope_code = (dev.code or "").strip()[:40] or f"DEV{dev.id}"
    try:
        record_no = await allocate_no(db, "CR", contract_no=scope_code)
    except ValueError as e:  # 模板未注册等
        raise HTTPException(500, f"记录编号分配失败：{e}")

    rec = models.CommissioningRecord(
        device_id=dev.id, stage_id=stage.id, record_no=record_no, performed_at=func.now(),
        # 归属到「哪一件实物在装的那一段」（装配闸算出的 segment_id；外部 / 无码 ⇒ NULL）。
        # ⚠️ 只存段 id，不存 asset_id / 物料 / 序列号 —— 那些都是段的派生值（方案 §2.3）。
        device_asset_id=segment_id,
        # ⚠️ 2026-10-09：`performed_by` **恒为提交人**（不再是"前端选的调试人"）；
        # `performer_name` = 配合调试单位/人员（可空，已归一为 `/` 分隔）。
        performed_by=user.id, performer_name=coop_name,
        # ⚠️ 2026-10-09：**不写位置** —— 位置是设备属性且固定，唯一录入处是设备台账
        #   （`devices.install_location`）；记录表已无该列（迁移 0075）。
        result=result, summary=body.summary, created_by=user.id,
    )
    db.add(rec)
    await db.flush()
    for item_no, item_name, item_result, item_note, item_test_data in final_rows:
        db.add(models.CommissioningRecordItem(
            record_id=rec.id, item_no=item_no, item_name=item_name,
            result=item_result, note=item_note, test_data=item_test_data,
        ))

    # ---- ⑤ 阶段结论（懒创建 / 更新）+ 汇总位重算（同事务）----
    # 🔴 2026-10-20（`R-0208`）：`dss.status` **不再等于本轮结果**，改用**跨轮累积**判定
    #   （`_compute_stage_status_cumulative`）—— 「本轮全过」只是阶段完成的一个**充分**
    #   条件；反过来「本轮只测了部分项且全过」**不等于**阶段完成（其余项还没被调试过）。
    #   ⚠️ 必须在**明细 flush 之后**再算：新判据要读本轮刚写入的明细。
    if dss is None:
        # ⚠️ 这里**可以**建行（不像 `update_record` 那条路要挡）：本端点判过设备「未作废 /
        #    未冻结 / 启用」，且未装件时也可自由提交（实物码选填，用户 2026-12-15 定）——
        #    没有段的记录 `device_asset_id` 恒 NULL，`_compute_stage_status_cumulative`
        #    的第②/③种情形按「NULL 记录」算结论，不会把别的件的通过算进来。
        #    真正的坑在「更正历史记录」：那条路会在设备已拆下时把结论行造回来（B-8-2）。
        dss = models.CommissioningDeviceStageState(device_id=dev.id, stage_id=stage.id)
        db.add(dss)
    await db.flush()
    dss.status = await _compute_stage_status_cumulative(db, dev, stage.id, dss=dss)
    await db.flush()
    dev.status = await _recompute_device_status(db, dev)       # 汇总位（§3.3）

    if prev_block is not None:  # 跳阶段留痕（A1：带 device_id）
        db.add(_stage_audit(user.id, stage.project_id, "skip", stage_id=stage.id,
                            device_id=dev.id,
                            after={"stage": stage.name, "prev": prev_block.name,
                                   "record_no": record_no}))
    await db.commit()
    await db.refresh(rec)
    rd = schemas.CommissioningRecordRead.model_validate(rec)
    rd.device_code = dev.code
    rd.stage_name = stage.name
    rd.items = [schemas.RecordItemRead.model_validate(x) for x in (
        await db.execute(select(models.CommissioningRecordItem)
                         .where(models.CommissioningRecordItem.record_id == rec.id)
                         .order_by(models.CommissioningRecordItem.item_no))).scalars().all()]
    rd.performer_display = _performer_display(user.username, coop_name)
    return rd


async def _replace_record_items(
    db: AsyncSession, rec: models.CommissioningRecord, dev: models.Device,
    body: schemas.RecordUpdateIn,
) -> None:
    """更正路径：整体替换 items 并重算 `rec.result`（名称快照优先取所属阶段）。

    手工建档设备（无快照）沿用该记录已存名称，避免退化成「项N」；
    自由录入设备更正时**允许改名**（提交显式带 `name` 优先于沿用旧名，R-0213）——
    ⚠️ 只对手工建档（无快照）分支生效：有快照的设备名称唯一真源是快照。
    """
    if not body.items:
        raise HTTPException(422, "调试项不能为空")
    # 修订时整体替换 items；名称快照优先取该记录**所属阶段**的设备项快照（v2.1.2 与模板解耦），
    stage_items = (_items_of_stage(dev.items, rec.stage_id)
                   if rec.stage_id is not None else {})
    if stage_items:
        # B5-14：更正路径与 create 同口径 —— 项号必须属于本阶段（未知项号 422，而非静默写成「项N」）
        unknown = {it.item_no for it in body.items} - set(stage_items)
        if unknown:
            raise HTTPException(
                422, f"以下调试项不属于本阶段（项已改归属？）：{sorted(unknown)}")
        name_of = {no: str((it or {}).get("name") or f"项{no}")
                   for no, it in stage_items.items()}
    elif dev.items:
        name_of = {i + 1: str((dev.items[i] or {}).get("name") or f"项{i + 1}")
                   for i in range(len(dev.items))}
    else:
        old_rows = (await db.execute(
            select(models.CommissioningRecordItem).where(
                models.CommissioningRecordItem.record_id == rec.id))).scalars().all()
        name_of = {r.item_no: r.item_name for r in old_rows}
        # 🔴 2026-10-20（R-0213）：自由录入设备更正时**允许改名** —— 提交显式带
        #    `name` 优先于沿用旧名。
        for it in body.items:
            nm = (it.name or "").strip()
            if nm:
                name_of[it.item_no] = nm
    await db.execute(sa_delete(models.CommissioningRecordItem).where(
        models.CommissioningRecordItem.record_id == rec.id))
    rec.result = COMMISSIONING_PASSED if all(it.result == COMMISSIONING_PASSED for it in body.items) else COMMISSIONING_FAILED
    for it in body.items:
        db.add(models.CommissioningRecordItem(
            record_id=rec.id, item_no=it.item_no,
            item_name=name_of.get(it.item_no, f"项{it.item_no}"),
            result=it.result, note=it.note,
            # 🔴 2026-10-10：更正路径同样带实测数据（整体替换 items）
            test_data=it.test_data))


@router.patch("/records/{record_id}", response_model=schemas.CommissioningRecordRead)
async def update_record(
    record_id: int, body: schemas.RecordUpdateIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """更正一轮调试（修订留痕：整体替换 items 并重推**该阶段结论** + 设备汇总位）。

    ⚠️ v3.0：记录**归属的阶段**不可改（`RecordUpdateIn` 不含 `stage_id`）；
    改 items ⇒ 若仍是该阶段**最新一轮**，同步把 `stage_states.status` 推成新结果，
    再重算设备汇总位（§3.3）。

    🔴 2026-10-09：`performed_by`（= 提交人）**不再可更正** —— 它是"谁提交的这轮"这一**事实**，
    不是笔误；改它等于改历史提交人（且旧口径下它曾被误当"调试人"，更正更容易被滥用）。
    请求里传 `performed_by` 一律**忽略**（不报错，避免打断旧客户端）。
    可更正的只有 `performer_name`（配合调试单位/人员，仍按 `/` 分隔校验）。
    ⚠️ 同日：`install_location` 也**不存在了**（记录表已删列，迁移 0075）⇒ 传了忽略。
    """
    rec = await db.get(models.CommissioningRecord, record_id)
    if rec is None:
        raise HTTPException(404, "调试记录不存在")
    dev = await _get_device(db, rec.device_id)
    await _require_node_write(db, user, dev.project_node_id)
    # 记录人 / 安装位置**不可更正**（提交事实、设备属性）：两者已从入参删除，
    # 旧客户端硬传会被 Pydantic 忽略，走不到这里。
    if body.performer_name is not None:
        rec.performer_name = _norm_performer_name(body.performer_name)
    if body.summary is not None:
        rec.summary = body.summary
    if body.items is not None:
        await _replace_record_items(db, rec, dev, body)
    # 阶段结论重推：编辑的是**该阶段最新一轮**才可能改变结论
    # 🔴 2026-10-20（`R-0208`）：改用**跨轮累积**判定（与 `create_record` 同一函数）——
    #   更正一轮的结果会改变「该项最新一次结果」⇒ 必须重算整段历史，而不是拿本轮结果当结论。
    # ⚠️ 仍只在该记录是**该阶段最新一轮**时重推：更早的轮次不是任何项的「最新」，改它不影响结论。
    if rec.stage_id is not None:
        latest_of_stage = await db.scalar(
            select(models.CommissioningRecord.id)
            .where(models.CommissioningRecord.device_id == dev.id,
                   models.CommissioningRecord.stage_id == rec.stage_id)
            .order_by(models.CommissioningRecord.id.desc()))
        # B5-15：只有属于**当前聚合范围**的记录才可重推结论（换件后更正旧件记录不得给新件建 failed）
        open_seg_id = await _open_segment_id(db, dev.id)
        seg_cnt = await db.scalar(select(func.count(models.CommissioningDeviceAsset.id))
                                  .where(models.CommissioningDeviceAsset.device_id == dev.id)) or 0
        in_scope = (True if not seg_cnt else
                    (rec.device_asset_id == open_seg_id if open_seg_id is not None
                     else rec.device_asset_id is None))
        if latest_of_stage == rec.id and in_scope:
            dss = await _get_stage_state(db, dev.id, rec.stage_id)
            # 🔴 2026-12-15（方案 v1.6.1 阻断 B-8-2）：**设备没有在装件时不得重建结论行**。
            #   拆下会删掉该设备全部 `dss` 行（§5.3）；若这里照旧 `if dss is None: db.add(...)`，
            #   就会出现「机位空着、台账却显示已通过/未通过」—— 与「删行 ⇒ 回未开始」正面冲突。
            #   触发条件很日常：拆下送修后，有人顺手更正一条历史记录。
            #   ⚠️ 判据是「有没有在装件」（不是「有没有段」）：拆下但装回同一件时是在装，可正常重建。
            if dss is None and await _open_segment_id(db, dev.id) is not None:
                dss = models.CommissioningDeviceStageState(
                    device_id=dev.id, stage_id=rec.stage_id)
                db.add(dss)
                await db.flush()
            if dss is not None:
                dss.status = await _compute_stage_status_cumulative(
                    db, dev, rec.stage_id, dss=dss)
        await db.flush()
        dev.status = await _recompute_device_status(db, dev)     # 汇总位（§3.3）
    await db.commit()
    await db.refresh(rec)
    rd = schemas.CommissioningRecordRead.model_validate(rec)
    rd.device_code = dev.code
    if rec.stage_id is not None:
        _stg = await db.get(models.CommissioningStage, rec.stage_id)
        rd.stage_name = _stg.name if _stg else None
    rd.items = [schemas.RecordItemRead.model_validate(x) for x in (
        await db.execute(select(models.CommissioningRecordItem)
                         .where(models.CommissioningRecordItem.record_id == rec.id)
                         .order_by(models.CommissioningRecordItem.item_no))).scalars().all()]
    # 回填「调试人员」展示串（同 create/list 口径：登录人 / 配合单位人员）
    _u = await db.get(models.User, rec.performed_by) if rec.performed_by else None
    rd.performer_display = _performer_display(
        _u.username if _u else None, rec.performer_name)
    return rd


@router.delete("/records/{record_id}")
async def delete_record(
    record_id: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """删记录（修订粒度：仅允许删除该设备最新一轮；阶段结论 + 设备汇总位同步回退）。

    ⚠️ v3.0：删的若是**该阶段最新一轮**且删后**该阶段已无任何记录** ⇒
    结论行回退为 `pending`（保留行：该阶段"调过"的事实仍在，A6 门禁判据依赖它）；
    若删后仍有记录 ⇒ 结论 = 剩余最新一轮的结果。
    """
    rec = await db.get(models.CommissioningRecord, record_id)
    if rec is None:
        raise HTTPException(404, "调试记录不存在")
    dev = await _get_device(db, rec.device_id)
    await _require_node_write(db, user, dev.project_node_id)
    att_cnt = (await db.scalar(
        select(func.count(models.Attachment.id)).where(
            models.Attachment.owner_type == "commissioning_record",
            models.Attachment.owner_id == rec.id))) or 0
    if att_cnt:
        raise HTTPException(400, "该记录已挂附件，请先删除附件")
    latest = await db.scalar(
        select(models.CommissioningRecord.id)
        .where(models.CommissioningRecord.device_id == dev.id)
        .order_by(models.CommissioningRecord.id.desc()))
    if latest != rec.id:
        raise HTTPException(400, "只能删除该设备最近一轮的记录（历史修订请用更正）")
    stage_id = rec.stage_id
    await db.delete(rec)  # items CASCADE
    await db.flush()
    if stage_id is not None:
        # B5-13：删后按累计口径重推（含 reopen_from 基线 + 段过滤）；已无任何记录 ⇒ pending
        remaining = await db.scalar(
            select(func.count(models.CommissioningRecord.id))
            .where(models.CommissioningRecord.device_id == dev.id,
                   models.CommissioningRecord.stage_id == stage_id)) or 0
        dss = await _get_stage_state(db, dev.id, stage_id)
        if dss is not None:
            dss.status = (await _compute_stage_status_cumulative(db, dev, stage_id, dss=dss)
                          if remaining else COMMISSIONING_PENDING)
        await db.flush()
    dev.status = await _recompute_device_status(db, dev)
    await db.commit()
    return {"ok": True, "device_status": dev.status}


