"""打印模板接口（打印管理-模板编辑）。

权限模型（与用户拍板一致）：
- 列表/读取：**任意已登录用户**可用（打印子页按 (form, print_content) 拉模板与默认模板）；
- 写操作（增/改/删）：`require_permission("print_template_edit")`，admin 内置且不可编辑。
- is_default 在 (form, print_content) 内唯一：置默认时同组其他模板自动降级。

底图：config 不含底图；bg 以 base64 dataURL 提交，解码 + 魔数校验后经 storage.py
存文件，行内只存 bg_key（逻辑键），渲染端用 /uploads/{bg_key}?token= 读取。
"""
import base64
import hashlib
import hmac
import random
import re
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from ..numbering_alloc import mark_printed, register_number  # 登记表（R-0229）
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import MAX_UPLOAD_BYTES, resolved_print_qr_secret
from ..contract_acl import ContractType, contract_is_visible, get_user_contract_perms
from ..database import get_db
from ..deps import get_current_user
from ..helpers import fill_creator, paginate
from ..permissions import ADMIN_CODE, has_permission, require_permission
from .. import models, schemas, storage

router = APIRouter(prefix="/print-templates", tags=["打印模板"])
# 打印二维码签名 / 打印日志（2026-08-26）：与模板 CRUD 同文件、独立前缀
qr_router = APIRouter(prefix="/print", tags=["打印二维码/日志"])

_BG_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg",
    "image/webp": ".webp", "image/bmp": ".bmp", "image/gif": ".gif",
}
_BG_SIGS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"BM")


def _decode_bg(data_url: Optional[str]) -> Optional[str]:
    """把 base64 dataURL 解码为 bytes 并存入 storage，返回存储键；空串/None 返回 None。"""
    if not data_url:
        return None
    m = re.match(r"^data:([a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+);base64,(.+)$", data_url, re.S)
    if not m:
        raise HTTPException(status_code=400, detail="底图格式不正确（应为 base64 dataURL）")
    mime, b64 = m.group(1), m.group(2)
    if mime not in _BG_EXT:
        raise HTTPException(status_code=400, detail=f"不支持的底图类型：{mime}")
    # B5-40：base64 解码前先按长度估算解码后字节（每 4 字符 → 3 字节），超限直接 413，
    # 避免把数百 MB 的底图整块解码进内存（其它上传路径统一受 MAX_UPLOAD_BYTES 约束）。
    if len(b64) // 4 * 3 > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"底图过大：解码后不得超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
        )
    try:
        content = base64.b64decode(b64)
    except Exception:
        raise HTTPException(status_code=400, detail="底图 base64 解码失败")
    if not any(content.startswith(s) for s in _BG_SIGS):
        raise HTTPException(status_code=400, detail="底图不是有效的图片文件（魔数校验失败）")
    key = f"print_templates/{uuid.uuid4().hex}{_BG_EXT[mime]}"
    storage.save_bytes(key, content)
    return key


def _clear_bg(bg_key: Optional[str]) -> None:
    """删除旧底图物理文件（失败仅告警，不阻断 DB 事务——storage 内部已处理）。"""
    if bg_key:
        storage.delete_by_key(bg_key)


def _read(t: models.PrintTemplate) -> schemas.PrintTemplateRead:
    r = schemas.PrintTemplateRead.model_validate(t)
    r.bg_url = storage.url_of(t.bg_key) if t.bg_key else None
    return r


async def _make_default(db: AsyncSession, tpl: models.PrintTemplate) -> None:
    """置默认时清掉同 (form, print_content) 组的其他默认，保证组内唯一。"""
    if not tpl.is_default:
        return
    await db.execute(
        update(models.PrintTemplate)
        .where(
            models.PrintTemplate.form == tpl.form,
            models.PrintTemplate.print_content == tpl.print_content,
            models.PrintTemplate.id != tpl.id,
        )
        .values(is_default=False)
    )


# ------------------------- 列表（任意登录用户，打印子页复用） -------------------------
@router.get("", response_model=List[schemas.PrintTemplateRead], summary="打印模板列表")
async def list_print_templates(
    response: Response,
    form: Optional[str] = None,
    print_content: Optional[str] = None,
    include_inactive: bool = Query(False, description="含已停用模板（模板编辑器用；打印页默认只取在用）"),
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """打印模板列表（任意登录用户，打印子页复用）。

    S9 分页：主数据量小（~50/打印类型），默认 100 条、上限 100 兜底；
    X-Total-Count 回传过滤后全量数。
    """
    stmt = select(models.PrintTemplate).order_by(
        models.PrintTemplate.form,
        models.PrintTemplate.print_content,
        models.PrintTemplate.name,
    )
    if form:
        stmt = stmt.where(models.PrintTemplate.form == form)
    if print_content:
        stmt = stmt.where(models.PrintTemplate.print_content == print_content)
    # 2026-12-28（走查 M-18）：默认只回在用模板（打印页候选）；停用项仅编辑器 include_inactive=1 可见
    if not include_inactive:
        stmt = stmt.where(models.PrintTemplate.is_active.is_(True))
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset)
    return [_read(t) for t in rows]


# ------------------------- 写操作（print_template_edit） -------------------------
@router.post("", response_model=schemas.PrintTemplateRead, summary="新建打印模板")
async def create_print_template(
    payload: schemas.PrintTemplateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(require_permission("print_template_edit")),
):
    tpl = models.PrintTemplate(
        form=payload.form,
        print_content=payload.print_content,
        name=payload.name,
        config=payload.config or {},
        bg_key=_decode_bg(payload.bg),
        is_default=payload.is_default,
        created_by=current_user.id,
    )
    db.add(tpl)
    await db.flush()  # 先拿到 id（无业务外键，纯排序用）
    await _make_default(db, tpl)
    await db.commit()
    await db.refresh(tpl)
    return _read(tpl)


@router.put("/{tid}", response_model=schemas.PrintTemplateRead, summary="更新打印模板")
async def update_print_template(
    tid: int,
    payload: schemas.PrintTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(require_permission("print_template_edit")),
):
    tpl = await db.get(models.PrintTemplate, tid)
    if not tpl:
        raise HTTPException(status_code=404, detail="打印模板不存在")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        tpl.name = data["name"]
    if "config" in data and data["config"] is not None:
        tpl.config = data["config"]
    # 2026-12-28（走查 M-18）：停用/启用切换；停用即清默认；已停用不得设为默认
    new_active = bool(data["is_active"]) if data.get("is_active") is not None else bool(tpl.is_active)
    new_default = bool(data["is_default"]) if "is_default" in data and data["is_default"] is not None else bool(tpl.is_default)
    if new_default and not new_active:
        raise HTTPException(status_code=400, detail="已停用的模板不能设为默认，请先启用")
    if not new_active:
        new_default = False
    tpl.is_active = new_active
    tpl.is_default = new_default
    if payload.clear_bg or ("bg" in data and not data["bg"]):
        _clear_bg(tpl.bg_key)
        tpl.bg_key = None
    elif "bg" in data and data["bg"]:
        _clear_bg(tpl.bg_key)
        tpl.bg_key = _decode_bg(data["bg"])
    await _make_default(db, tpl)
    await db.commit()
    await db.refresh(tpl)
    return _read(tpl)


@router.delete("/{tid}", summary="停用打印模板（软停用，保留历史引用）")
async def delete_print_template(
    tid: int,
    db: AsyncSession = Depends(get_db),
    _: models.User = Depends(require_permission("print_template_edit")),
):
    """2026-12-28（走查 M-18）：由硬删改为**软停用**（保留底图与历史 print_logs 引用可追溯）。

    停用同时清 is_default（该打印内容回落到「系统默认」模板）；重新启用走 PUT {is_active:true}。
    """
    tpl = await db.get(models.PrintTemplate, tid)
    if not tpl:
        raise HTTPException(status_code=404, detail="打印模板不存在")
    tpl.is_active = False
    tpl.is_default = False
    await db.commit()
    return {"ok": True, "deactivated": tid}


# ------------------------- 打印二维码签名 / 打印日志（2026-08-26） -------------------------
# 二维码内容统一固定为「合同号|单号|打印账号|打印时间(到秒)|4位随机数」，由服务端权威生成
# （账号/时间/随机数均取服务端，前端无法伪造）；HMAC 签名密钥由 JWT_SECRET 派生、仅服务端持有。
# ⚠️ 2026-09-28（R-0163 阶段2）：**多条合并套打**时第 2 段改放**批次号**（`PB-…`）—— 仍是 5 段同一形态，
#    验签只认签名不看语义 ⇒ 无需改验签；单条 / 无单号时第 2 段与旧行为**逐字一致**。
def _qr_hmac_key() -> bytes:
    """签名密钥 = SHA-256(PRINT_QR_SECRET or JWT_SECRET + ':print-qr')（派生而非直接用，避免与 JWT 密钥同值滥用）。

    ⚠️ 2026-09-14 起种子改由 ``config.resolved_print_qr_secret()`` 解析：此前直接取 JWT_SECRET，
    导致**任何一次 JWT 密钥轮换都会作废已打印单据上的二维码**（纸质单据可能已流转数月）。
    未设置 ``PRINT_QR_SECRET`` 时得到的是同一把旧种子 ⇒ 既有部署行为逐字不变。
    """
    return hashlib.sha256((resolved_print_qr_secret() + ":print-qr").encode("utf-8")).digest()


def _qr_sign(payload: str) -> str:
    """HMAC-SHA256 截断前 12 位 hex（48bit，可接受碰撞概率极低）。"""
    return hmac.new(_qr_hmac_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:12]


# 一次打印的条数上限（防滥用）：远超底图上能画的格子数，正常使用碰不到。
MAX_PRINT_RECORDS = 200


# 作废态校验映射（R-0242 / 方案 §12.3）：(form, print_content) -> (模型, 单号列)
# ⚠️ `pricing_log` **刻意不在此表**：`pricing_applies` / `purchase_pricing_applies`
#    没有单号列（不参与编号分配），无法按 recs 反查 ⇒ 计价申请作废后仍可被打印。
#    这是已知缺口，补它需要给计价申请加单号（属新需求，不在 R-0242 范围）。
_VOID_CHECK = {
    ("supply", "order"): ("SupplyShipment", "shipment_no"),
    ("supply", "arrival"): ("SupplyShipment", "shipment_no"),
    ("supply", "transfer"): ("TransferRecord", "transfer_no"),
    ("supply", "collection"): ("SupplyCollection", "collection_no"),
    ("purchase", "order"): ("PurchaseOrder", "order_no"),
    ("purchase", "arrival"): ("PurchaseArrival", "arrival_no"),
    ("purchase", "payment"): ("PurchasePayment", "payment_no"),
}


def _norm_record_nos(payload) -> List[str]:
    """本次打印要覆盖的单号列表。

    - **保持前端提交的顺序**（＝勾选顺序，第 k 条 ↔ 模板第 k 组）；去空、去重（保首次出现的位置）；
    - 兼容旧前端：只给 `record_no` 时等价于 `[record_no]`；
    - 无单号内容（数量调整等）返回空列表 —— 与旧行为一致。
    """
    if payload.record_nos:
        raw = list(payload.record_nos)
    elif payload.record_no:
        raw = [payload.record_no]
    else:
        raw = []
    out: List[str] = []
    for v in raw:
        s = str(v or "").strip()
        if s and s not in out:
            out.append(s)
    return out


@qr_router.post("/qr-code", response_model=schemas.PrintQrSignResponse, summary="生成签名二维码并记录打印日志")
async def sign_print_qr(
    payload: schemas.PrintQrSignRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """为一次打印生成签名二维码：同事务落**一个批次**（print_batches + 明细）+ **一条** print_logs。

    多记录合并套打（`R-0163` 阶段 2）：
      - **单条 / 无单号** ⇒ payload 第 2 段与旧行为**逐字一致**（单号 / 空串）⇒ 老码、老前端都不受影响；
      - **多条** ⇒ 第 2 段放**批次号**（`PB-…`，**定长** ⇒ 二维码尺寸不随条数变化，`R-0166` 决策）。

    逐条追溯靠 `print_batch_records`（`seq` = 勾选顺序）—— 这正是「一次打印一行」的 print_logs 做不到的。
    打印页数据受合同 ACL 保护：无该合同 read 权限 → 403（即便前端漏掉，接口层兜底）。
    """
    ct = ContractType.SUPPLY if payload.form == "supply" else ContractType.PURCHASE
    is_super = has_permission(current_user, ADMIN_CODE)
    if not contract_is_visible(
        current_user.permissions or [], perms_map, ct, payload.contract_id, is_super_admin=is_super
    ):
        raise HTTPException(status_code=403, detail="无该合同的查看权限，无法生成打印二维码")
    model_cls = models.SupplyContract if payload.form == "supply" else models.PurchaseContract
    contract = await db.get(model_cls, payload.contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="合同不存在")

    recs = _norm_record_nos(payload)
    # 🔴 作废单不得进入打印（R-0242 / 方案 §12.3 已拍板「不作水印例外路径」）。
    # 后端兜底的必要性：前端候选过滤只是入口，直调接口（或旧版前端缓存）仍能绕过；
    # 而打印即外发（B1），一旦打出纸就再也收不回来。
    entry = _VOID_CHECK.get((payload.form, payload.print_content))
    if entry and recs:
        model_name, col_name = entry
        model = getattr(models, model_name)
        voided = await db.scalar(
            select(func.count()).select_from(model).where(
                getattr(model, col_name).in_(recs),
                model.voided_at.is_not(None),
            )
        )
        if voided:
            raise HTTPException(
                status_code=400,
                detail=f"所选单据中有 {voided} 条已作废，不能打印；请刷新列表后重新选择",
            )
    if len(recs) > MAX_PRINT_RECORDS:
        raise HTTPException(
            status_code=400, detail=f"一次最多打印 {MAX_PRINT_RECORDS} 条，本次 {len(recs)} 条"
        )

    # R-0320：contract 是供货/采购两种合同的联合，getattr 取同名属性
    contract_no = getattr(contract, "contract_no", "") or ""
    now = datetime.now()
    # 批次号：时间到秒 + 4 位随机；撞唯一约束时重生成（同秒并发才可能）。
    batch_no = ""
    for _ in range(5):
        cand = "PB-" + now.strftime("%Y%m%d-%H%M%S") + "-" + f"{random.randint(0, 9999):04d}"
        if not await db.scalar(select(models.PrintBatch.id).where(models.PrintBatch.batch_no == cand)):
            batch_no = cand
            break
    if not batch_no:
        raise HTTPException(status_code=400, detail="批次号生成冲突，请重试")

    rand4 = f"{random.randint(0, 9999):04d}"
    if len(recs) == 1:
        seg2 = recs[0]          # 单条：仍是单号（旧形态逐字不变）
    elif len(recs) > 1:
        seg2 = batch_no         # 多条：批次号（定长）
    else:
        seg2 = ""               # 无单号内容：空串（旧形态逐字不变）
    qr_payload = "|".join([
        contract_no,
        seg2,
        current_user.username or "",
        now.strftime("%Y-%m-%d %H:%M:%S"),
        rand4,
    ])
    sig = _qr_sign(qr_payload)

    batch = models.PrintBatch(
        batch_no=batch_no,
        contract_type=payload.form,
        contract_id=payload.contract_id,
        print_content=payload.print_content,
        template_id=payload.template_id,
        record_count=len(recs),
        created_by=current_user.id,
    )
    db.add(batch)
    await db.flush()            # 取 batch.id（同一事务）
    for i, no in enumerate(recs, start=1):
        db.add(models.PrintBatchRecord(batch_id=batch.id, seq=i, record_no=no))
    db.add(models.PrintLog(
        contract_type=payload.form,
        contract_id=payload.contract_id,
        print_content=payload.print_content,
        record_no=(recs[0] if len(recs) == 1 else None),
        template_id=payload.template_id,
        qr_content=qr_payload,
        batch_no=batch_no,
        record_count=len(recs),
        created_by=current_user.id,
    ))
    # 登记表（R-0229 / B1「打印即外发」）：本批涉及的单号与批次号都标记为已打印 ⇒ **永不回收**，
    # 宁可跳号不重号；批次号同时进册（B4），但不参与 seq 分配（seq 留空）。
    await mark_printed(db, recs)
    await register_number(db, batch_no, doc_type="batch", static_prefix="PB-")
    await db.commit()
    return schemas.PrintQrSignResponse(
        qr_text=qr_payload + "|" + sig,
        payload=qr_payload,
        signature=sig,
        batch_no=batch_no,
        record_count=len(recs),
    )


@qr_router.post("/qr-verify", response_model=schemas.PrintQrVerifyResponse, summary="验签（小程序扫码防伪）")
async def verify_print_qr(
    body: schemas.PrintQrVerifyRequest,
    _: models.User = Depends(get_current_user),
):
    """拆出末段签名并重算比对；payload 含 | 分隔，故用 rsplit 取最后一段。"""
    text = (body.qr_text or "").strip()
    if not text or "|" not in text:
        return schemas.PrintQrVerifyResponse(valid=False)
    # R-0320：`_` 在函数参数里是 current User（FastAPI 依赖），复用成 str 会类型冲突
    payload, _sep, sig = text.rpartition("|")
    expect = _qr_sign(payload)
    ok = hmac.compare_digest(sig, expect)
    return schemas.PrintQrVerifyResponse(valid=ok, payload=payload if ok else None)


@qr_router.get("/logs", response_model=List[schemas.PrintLogRead], summary="打印日志（合同级 ACL；全局仅管理员）")
async def list_print_logs(
    contract_type: Optional[str] = None,
    contract_id: Optional[int] = None,
    page: int = 1,
    size: int = 50,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
    perms_map: dict = Depends(get_user_contract_perms),
):
    stmt = select(models.PrintLog).order_by(models.PrintLog.id.desc())
    if contract_type and contract_id is not None:
        if contract_type not in ("supply", "purchase"):
            raise HTTPException(status_code=400, detail="contract_type 仅支持 supply/purchase")
        ct = ContractType.SUPPLY if contract_type == "supply" else ContractType.PURCHASE
        is_super = has_permission(current_user, ADMIN_CODE)
        if not contract_is_visible(
            current_user.permissions or [], perms_map, ct, contract_id, is_super_admin=is_super
        ):
            raise HTTPException(status_code=403, detail="无该合同的查看权限")
        stmt = stmt.where(
            models.PrintLog.contract_type == contract_type,
            models.PrintLog.contract_id == contract_id,
        )
    else:
        # 不带合同维度 = 全局查询，仅管理员可查
        if not has_permission(current_user, ADMIN_CODE):
            raise HTTPException(status_code=403, detail="全局打印日志仅管理员可查")
    stmt = stmt.limit(min(max(size, 1), 100)).offset(max(page - 1, 0) * min(max(size, 1), 100))
    rows = (await db.execute(stmt)).scalars().all()
    rets = [schemas.PrintLogRead.model_validate(r) for r in rows]
    await fill_creator(db, rets)
    return rets
