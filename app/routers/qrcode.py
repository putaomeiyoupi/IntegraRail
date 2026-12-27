"""二维码生成端点（供前端 <img> 同源引用，满足 CSP 约束）。

当前仅服务「供货下单打印单」场景：下单记录打印单右上角预留一个二维码，
供**未来**的微信小程序扫码后凭 shipment_no 在本系统定位该笔下单记录。

二维码必须由同源后端生成（CSP 禁止加载外部 <script> CDN，也不允许内联第三方 QR JS 库），
前端以 ``<img src="/api/qr/...">`` 引用，同源图片不在 CSP 限制之列。

鉴权（P1-7）：三个端点均需登录。前端 ``<img>`` 不带 Authorization 头，
故依赖 ``get_user_bearer_or_query``（Bearer 头优先、?token= 兜底，与 /uploads 同款）。
限流（P1-7 收尾）：已登录仍需防滥用（segno 纯 Python 生成），按用户维度计数。
⚠️ 2026-10-29 起改为 **DB 固定窗口**（`rate_limit_windows` + 原子 upsert，见 `app/ratelimit.py`）：
原先的进程内滑动窗口在 N 个 worker 下会变成 N 倍额度，是多进程部署的硬阻塞。
阈值仍由 ``QR_RATE_LIMIT`` / ``QR_RATE_WINDOW_SECONDS`` 配置（默认 60 次/分钟）。
"""
import hmac
import io
from typing import Any, cast, Optional
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..config import settings
from ..contract_acl import ContractType, effective_contract_codes, get_user_contract_perms
from ..database import get_db
from ..deps import get_current_user, get_user_bearer_or_query
from ..permissions import ADMIN_CODE, has_permission
from ..ratelimit import check_rate_limit
# 签名真源在 print_templates（_qr_sign / _qr_hmac_key），此处只引用、**不要另写一份**：
# 两份实现一旦漂移，就会出现「打印端签名有效、扫码端判伪造」的假警报。
from .print_templates import _qr_sign


router = APIRouter(tags=["二维码"])


async def _check_qr_rate_limit(db: AsyncSession, user_id: int, scope: str) -> None:
    """二维码端点统一限流（按用户维度，**DB 固定窗口**：跨进程/跨实例计数一致）。"""
    await check_rate_limit(
        db,
        f"qr:{scope}:{user_id}",
        settings.qr_rate_limit,
        float(settings.qr_rate_window_seconds),
    )


def _qr_png(text: str, scale: int = 8, border: int = 2) -> bytes:
    """用 segno 生成 QR PNG 字节流（纯 Python，无需 PIL）。

    scale 越大像素越粗，border 为安静区模块数（二维码四周留白）。
    """
    import segno

    buf = io.BytesIO()
    qr = segno.make(text, error="m")
    qr.save(buf, kind="png", scale=scale, border=border)
    return buf.getvalue()


@router.get("/api/qr/order/{shipment_no}")
async def order_qr(
    shipment_no: str,
    db: AsyncSession = Depends(get_db),
    _user: models.User = Depends(get_user_bearer_or_query),
):
    """供未来微信小程序扫码定位该笔下单记录。

    二维码内容 = order_qr_base_url + shipment_no（占位地址，待小程序上线后替换）。
    """
    url = settings.order_qr_base_url + shipment_no
    await _check_qr_rate_limit(db, _user.id, "order")
    png = _qr_png(url, scale=8, border=2)
    return Response(content=png, media_type="image/png")


@router.get("/api/qr/transfer/{transfer_no}")
async def transfer_qr(
    transfer_no: str,
    db: AsyncSession = Depends(get_db),
    _user: models.User = Depends(get_user_bearer_or_query),
):
    """供未来微信小程序扫码定位该笔移交记录。内容 = transfer_qr_base_url + transfer_no。"""
    url = settings.transfer_qr_base_url + transfer_no
    await _check_qr_rate_limit(db, _user.id, "transfer")
    png = _qr_png(url, scale=8, border=2)
    return Response(content=png, media_type="image/png")


@router.get("/api/qr/signoff/{signoff_no}")
async def signoff_qr(
    signoff_no: str,
    db: AsyncSession = Depends(get_db),
    _user: models.User = Depends(get_user_bearer_or_query),
):
    """供未来微信小程序扫码定位该笔采购签收记录。内容 = signoff_qr_base_url + signoff_no。"""
    url = settings.signoff_qr_base_url + signoff_no
    await _check_qr_rate_limit(db, _user.id, "signoff")
    png = _qr_png(url, scale=8, border=2)
    return Response(content=png, media_type="image/png")


#: B5-43：/api/qr 文本上限（与 resolve_qr 的 code max_length=400 同量级；防 segno 纯 Python
#: 生成超大二维码吃 CPU/内存）。
_QR_TEXT_MAX = 500


@router.get("/api/qr")
async def text_qr(
    text: Optional[str] = Query(default=None, description="要编码的任意文本"),
    size: int = Query(default=8, description="二维码 scale（像素粗细），1~40"),
    db: AsyncSession = Depends(get_db),
    _user: models.User = Depends(get_user_bearer_or_query),
):
    """通用二维码：把任意文本编码为 PNG（size 即 segno scale）。

    text 为空/缺失 → 400。仅供打印模板的 HMAC 签名二维码渲染使用（schemas.qr_text），
    需登录（P1-7）防可信域名下的匿名 quishing。
    """
    if not text:
        raise HTTPException(status_code=400, detail="text 参数不能为空")
    if len(text) > _QR_TEXT_MAX:
        raise HTTPException(status_code=400, detail=f"text 过长：上限 {_QR_TEXT_MAX} 字符")
    await _check_qr_rate_limit(db, _user.id, "text")
    # scale 做安全夹紧，避免过大把内存撑爆或过小生成失败
    scale = max(1, min(int(size), 40))
    png = _qr_png(text, scale=scale, border=2)
    return Response(content=png, media_type="image/png")


# ------------------------- 扫码解析：定位 + 防伪（2026-10-25） -------------------------
# 纸质单据 / 标签上的二维码有两种形态，**统一由本端点识别**，小程序只调一次：
#   1) URL 码：<order_qr_base_url>/<shipment_no>（见上面三个生成端点）—— 定位用，无签名；
#   2) 签名码：合同号|单号或批次号|打印账号|打印时间|4位随机|HMAC —— 先验签，再定位。
# 把形态判断收在后端，前端就不必维护三套前缀解析；将来加设备码 / 资料码也只改这一处。
#
# ⚠️ 验签失败**一律不查库、不返回任何单据字段**：否则伪造码就成了「按码枚举单据」的入口。
_BATCH_PREFIX = "PB-"


def _normalize_single_no(raw: str) -> str:
    """从扫码文本里取出候选单号：兼容完整 URL、纯单号、尾斜杠与 query。"""
    s = (raw or "").strip()
    if not s:
        return ""
    if "://" in s:
        s = s.split("#", 1)[0].split("?", 1)[0].rstrip("/")
        s = s.rsplit("/", 1)[-1]
    return unquote(s).strip()


def _verify_print_text(text: str):
    """尝试按「打印签名码」验签。

    Returns:
        ``(verified, payload)``：``verified is None`` 表示这段文本不带签名段（非打印码）；
        ``False`` 表示带签名但不匹配（疑似伪造 / 被改）；``True`` 时 ``payload`` 为原文。
    """
    if "|" not in text:
        return None, None
    payload, _, sig = text.rpartition("|")
    ok = hmac.compare_digest(sig.strip(), _qr_sign(payload))
    return ok, (payload if ok else None)


def _require_contract_read(
    user: models.User, perms_map: dict, ct: ContractType, contract_id: int
) -> None:
    """按合同级有效权限校验 ``{ct}:read``。

    复用 ``effective_contract_codes``（全局 ∪ grant − deny）——**不另写一套合并算法**。
    反查端点路径上没有 ``cid``，使不了 ``require_contract_permission`` 依赖，故在查到
    归属合同后手工判定；判定口径与该依赖逐字一致（超管直通、deny 覆盖全局）。
    """
    code = f"{ct.value}:read"
    effective = effective_contract_codes(
        user.permissions or [],
        perms_map,
        ct,
        contract_id,
        is_super_admin=has_permission(user, ADMIN_CODE),
    )
    if code not in effective:
        raise HTTPException(
            status_code=403,
            detail=f"无权限查看该合同（缺少 {code}，合同范围 {ct.value}:{contract_id}）",
        )


def _unknown(raw_verified, message: str) -> "schemas.QrResolveResult":
    return schemas.QrResolveResult(kind="unknown", verified=raw_verified, message=message)


@router.get(
    "/api/qr/resolve",
    response_model=schemas.QrResolveResult,
    summary="扫码解析：单据定位 + 打印防伪验签（小程序）",
)
async def resolve_qr(
    code: str = Query(
        ...,
        min_length=1,
        max_length=400,
        description="扫码原始文本：URL 码 / 纯单号 / 打印签名码均可",
    ),
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    perms_map: dict = Depends(get_user_contract_perms),
):
    """把一张纸质单据的二维码解析成「哪份合同、哪条单据」，并顺带完成防伪验签。

    三种返回（前端据此分支）：
      - ``verified is False`` → 拦截，提示疑似伪造，**不跳转**；
      - ``kind`` 命中 → 凭 ``contract_type + contract_id + record_no`` 直接打开详情并高亮；
      - ``kind == "unknown"`` → 只提示 ``message``（批次号、单据已删除等）。

    权限：按单据**归属合同**校验 ``supply:read`` / ``purchase:read``，与合同详情端点同口径。
    """
    await _check_qr_rate_limit(db, user.id, "resolve")

    text = (code or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="code 不能为空")

    verified, payload = _verify_print_text(text)
    if verified is False:
        return _unknown(False, "签名校验不通过：该二维码不是本系统打印，或内容已被篡改")

    # 签名码取第 2 段（合同号|单号|账号|时间|随机）；其余形态从 URL / 原文里取单号。
    if payload:
        parts = payload.split("|")
        target = (parts[1] if len(parts) > 1 else "").strip()
        if target.startswith(_BATCH_PREFIX):
            return _unknown(
                True,
                "该二维码属于多条合并套打（批次号 " + target + "），请按单据号单独查询",
            )
    else:
        target = _normalize_single_no(text)

    if not target:
        return _unknown(verified, "该二维码不含可定位的单据号")

    # 依次按单号查三张表。**不依赖单号前缀**：编号规则可配置（app/numbering.py），
    # 前缀只是默认值，靠前缀分发会在自定义编号后静默失效。三列都有唯一索引，代价可忽略。
    ship = (
        await db.execute(
            select(models.SupplyShipment).where(models.SupplyShipment.shipment_no == target)
        )
    ).scalar_one_or_none()
    if ship is not None:
        _require_contract_read(user, perms_map, ContractType.SUPPLY, ship.contract_id)
        contract = await db.get(models.SupplyContract, ship.contract_id)
        item = await db.get(models.SupplyItem, ship.item_id)
        return schemas.QrResolveResult(
            kind="shipment",
            verified=verified,
            contract_type=ContractType.SUPPLY.value,
            contract_id=ship.contract_id,
            contract_no=contract.contract_no if contract else None,
            record_id=ship.id,
            record_no=ship.shipment_no,
            item_id=ship.item_id,
            material_code=getattr(item, "material_code", None) if item else None,
            item_name=item.name if item else None,
            qty=float(ship.qty) if ship.qty is not None else None,
            record_date=ship.shipment_date,
            shipment_kind=ship.kind,
        )

    tr = (
        await db.execute(
            select(models.TransferRecord).where(models.TransferRecord.transfer_no == target)
        )
    ).scalar_one_or_none()
    if tr is not None:
        _require_contract_read(user, perms_map, ContractType.SUPPLY, tr.contract_id)
        contract = await db.get(models.SupplyContract, tr.contract_id)
        # 移交记录自身不带 item_id（只挂到货单），要沿 shipment 反查物资
        tr_ship = await db.get(models.SupplyShipment, tr.shipment_id) if tr.shipment_id else None
        item = await db.get(models.SupplyItem, tr_ship.item_id) if tr_ship else None
        return schemas.QrResolveResult(
            kind="transfer",
            verified=verified,
            contract_type=ContractType.SUPPLY.value,
            contract_id=tr.contract_id,
            contract_no=contract.contract_no if contract else None,
            record_id=tr.id,
            record_no=tr.transfer_no,
            item_id=tr_ship.item_id if tr_ship else None,
            material_code=getattr(item, "material_code", None) if item else None,
            item_name=item.name if item else None,
            qty=float(tr.qty) if tr.qty is not None else None,
            record_date=tr.transfer_date,
        )

    sg = (
        await db.execute(
            select(models.PurchaseSignoff).where(models.PurchaseSignoff.signoff_no == target)
        )
    ).scalar_one_or_none()
    if sg is not None:
        _require_contract_read(user, perms_map, ContractType.PURCHASE, sg.contract_id)
        # R-0320：contract/item 在上面的供货分支是 SupplyContract/SupplyItem，这里换采购侧 ⇒ 同名复用
        contract = cast(Any, await db.get(models.PurchaseContract, sg.contract_id))
        # 签收记录同样只挂到货单，沿 arrival 反查物资
        sg_arr = await db.get(models.PurchaseArrival, sg.arrival_id) if sg.arrival_id else None
        item = cast(Any, await db.get(models.PurchaseItem, sg_arr.item_id)) if sg_arr else None
        return schemas.QrResolveResult(
            kind="signoff",
            verified=verified,
            contract_type=ContractType.PURCHASE.value,
            contract_id=sg.contract_id,
            contract_no=contract.contract_no if contract else None,
            record_id=sg.id,
            record_no=sg.signoff_no,
            item_id=sg_arr.item_id if sg_arr else None,
            material_code=getattr(item, "material_code", None) if item else None,
            item_name=item.name if item else None,
            qty=float(sg.qty) if sg.qty is not None else None,
            record_date=sg.signoff_date,
        )

    return _unknown(verified, "未找到单号 " + target + " 对应的单据（可能已删除）")
