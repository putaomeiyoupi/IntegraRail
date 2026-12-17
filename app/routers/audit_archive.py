"""审计冷库归档设置 API（P4a-5 / `R-0240`）—— 仅管理员。

端点（前缀 `/audits/archive`）：
- `GET  /config`      当前配置（未启用也返回完整默认值，前端一次性渲染全部区块）
- `PUT  /settings`    **统一保存设置**（连接形态/地址/库名/保留期/自动归档）—— UI 唯一写入口
- `POST /enable`      **一次性启用**（确认后不可取消；`confirm=true` 必填）
- `POST /pause`       暂停归档（数据不搬回、不丢）
- `POST /resume`      继续归档
- `POST /run`         执行归档（`dry_run=true` 只统计不搬）
- `POST /verify`      按台账校验冷库（迁移/恢复后必跑；通过才解除「变更未校验」闸门）
- `GET  /runs`        归档台账（谁、何时、多少行、checksum）

三条不变式（与 `models/audit.py::AuditArchiveConfig` 一致）：
1. 启用不可撤销；2. 冷库**库名**启用后冻结；3. **连接地址可改**，但改完必须先校验。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models
from ..constants import AUDIT_DRY_RUN, AUDIT_SUCCESS
from ..audit_archive import (
    COLD_URL_ENV,
    DEFAULT_COLD_DB,
    HOT_DAYS_CHOICES,
    ColdConfigError,
    cold_target_info,
    ensure_cold_database,
    ensure_cold_tables,
    needs_verify,
    run_batches,
    validate_db_name,
    verify_run,
)
from ..config import settings
from ..database import get_db
from ..deps import get_current_user
from ..permissions import ADMIN_CODE, has_permission
from ..secret_box import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/audits/archive", tags=["审计归档"])

COLD_MODE_CHOICES = ("same_instance", "remote")


def _admin_only(user: models.User) -> None:
    if not has_permission(user, ADMIN_CODE):
        raise HTTPException(status_code=403, detail="审计归档设置仅管理员可用")


def _cfg_dict(cfg: models.AuditArchiveConfig) -> dict:
    pwd_set = bool(cfg.cold_password_enc)
    return {
        "enabled": cfg.enabled_at is not None,
        "enabled_at": cfg.enabled_at.isoformat() if cfg.enabled_at else None,
        "cold_mode": cfg.cold_mode or "same_instance",
        "cold_mode_choices": list(COLD_MODE_CHOICES),
        "cold_db_name": cfg.cold_db_name,
        "cold_host": cfg.cold_host,
        "cold_port": cfg.cold_port,
        "cold_user": cfg.cold_user,
        # 🔴 密码**永不回传**（连密文都不给）：只告诉前端「设过没有 / 现在读不读得开」
        "password_set": pwd_set,
        "password_readable": (decrypt_secret(cfg.cold_password_enc) is not None) if pwd_set else False,
        "hot_days": cfg.hot_days,
        "paused": cfg.paused_at is not None,
        "paused_at": cfg.paused_at.isoformat() if cfg.paused_at else None,
        "last_run_at": cfg.last_run_at.isoformat() if cfg.last_run_at else None,
        "auto_enabled": bool(cfg.auto_enabled),
        "auto_hour": int(cfg.auto_hour or 0),
        "last_auto_at": cfg.last_auto_at.isoformat() if cfg.last_auto_at else None,
        "default_cold_db": DEFAULT_COLD_DB,
        "hot_days_choices": list(HOT_DAYS_CHOICES),
        "irreversible": cfg.enabled_at is not None,
        # 连接配置改过但未校验 ⇒ 归档会被拒（UI 要把这条做成显著提示）
        "conn_changed_at": cfg.conn_changed_at.isoformat() if cfg.conn_changed_at else None,
        "verified_at": cfg.verified_at.isoformat() if cfg.verified_at else None,
        "needs_verify": needs_verify(cfg),
        # 当前实际连的冷库（脱敏）：迁移后这里显示新目标
        "cold_target": cold_target_info(settings.database_url, cfg),
        "cold_url_env": COLD_URL_ENV,
        "env_override": bool((__import__("os").getenv(COLD_URL_ENV) or "").strip()),
    }


async def _get_or_create(db: AsyncSession) -> models.AuditArchiveConfig:
    cfg = await db.get(models.AuditArchiveConfig, 1)
    if cfg is None:
        cfg = models.AuditArchiveConfig(id=1, hot_days=180)
        db.add(cfg)
        await db.commit()
        await db.refresh(cfg)
    return cfg


@router.get("/config", summary="审计归档配置")
async def get_config(
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    return _cfg_dict(cfg)


class SettingsBody(BaseModel):
    """统一保存（未启用/已启用都可用）。

    ⚠️ 已启用时改**连接类**字段必须带 `confirm_conn_change=true`（前端二次确认），
       否则 400；改完 `conn_changed_at` 置位，未校验通过前 /run 与自动归档都会被拒。
    ⚠️ `cold_db_name` 已启用后**不可改**（库名冻结）——这是「冷库库名」而非「地址」。
    """

    cold_mode: str = "same_instance"
    cold_db_name: str | None = Field(default=None, max_length=63)
    cold_host: str | None = Field(default=None, max_length=255)
    cold_port: int | None = None
    cold_user: str | None = Field(default=None, max_length=63)
    #: None / 空串 = **不修改**已存密码（前端永远不回显，避免误清空）
    cold_password: str | None = None
    clear_password: bool = False
    hot_days: int = 180
    auto_enabled: bool = False
    auto_hour: int = 3
    confirm_conn_change: bool = False


def _conn_signature(cfg: models.AuditArchiveConfig) -> tuple:
    """连接类字段的指纹（用于判断"这次保存是否真的改了连接"）。"""
    return (
        cfg.cold_mode or "same_instance",
        (cfg.cold_host or "").strip(),
        int(cfg.cold_port or 0),
        (cfg.cold_user or "").strip(),
        cfg.cold_password_enc or "",
    )


async def _apply_settings(
    db: AsyncSession,
    cfg: models.AuditArchiveConfig,
    payload: SettingsBody,
    user: models.User,
) -> None:
    """把 SettingsBody 落进 cfg（不 commit）。返回前只做校验与字段赋值。"""
    if payload.cold_mode not in COLD_MODE_CHOICES:
        raise HTTPException(status_code=400, detail=f"冷库形态只允许 {list(COLD_MODE_CHOICES)}")
    if payload.hot_days not in HOT_DAYS_CHOICES:
        raise HTTPException(status_code=400, detail=f"保留期只允许 {HOT_DAYS_CHOICES} 天")
    if not (0 <= int(payload.auto_hour) <= 23):
        raise HTTPException(status_code=400, detail="执行小时必须在 0–23 之间")
    if payload.cold_port is not None and not (1 <= int(payload.cold_port) <= 65535):
        raise HTTPException(status_code=400, detail="端口必须在 1–65535 之间")

    # ① 库名：启用后冻结；未启用时允许设置/改名
    if payload.cold_db_name:
        try:
            name = validate_db_name(payload.cold_db_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if cfg.enabled_at is not None and name != (cfg.cold_db_name or ""):
            raise HTTPException(
                status_code=400,
                detail="冷库库名在启用后不可修改（台账的坐标基准）。"
                       "迁移到别的实例请保持同名库，只改主机/端口/账号；确需改名请由 DBA 走手工迁移",
            )
        cfg.cold_db_name = name

    # ② 连接地址：可改，但已启用时要求显式确认
    before = _conn_signature(cfg)
    cfg.cold_mode = payload.cold_mode
    if payload.cold_mode == "remote":
        cfg.cold_host = (payload.cold_host or "").strip() or None
        cfg.cold_port = int(payload.cold_port) if payload.cold_port else 5432
        cfg.cold_user = (payload.cold_user or "").strip() or None
    else:
        # 同实例：地址字段无意义，保留旧值会让 UI 误以为还在连旧地址 ⇒ 清空
        cfg.cold_host = None
        cfg.cold_port = None
        cfg.cold_user = None
    if payload.clear_password:
        cfg.cold_password_enc = None
    elif payload.cold_password:
        cfg.cold_password_enc = encrypt_secret(payload.cold_password)
    after = _conn_signature(cfg)

    if after != before and cfg.enabled_at is not None:
        if not payload.confirm_conn_change:
            raise HTTPException(
                status_code=400,
                detail="已启用归档，修改冷库连接配置需要二次确认（confirm_conn_change=true）；"
                       "改完还必须「校验冷库」通过才能继续归档",
            )
        # 库名冻结只约束 cold_db_name；地址变更合法，但要留下"未校验"标记
        cfg.conn_changed_at = datetime.now(timezone.utc)

    # ③ 保留期与自动归档
    cfg.hot_days = payload.hot_days
    cfg.auto_enabled = bool(payload.auto_enabled)
    cfg.auto_hour = int(payload.auto_hour)
    cfg.updated_by = user.id


@router.put("/settings", summary="保存归档设置（连接/地址/保留期/自动归档）")
async def save_settings(
    payload: SettingsBody,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    await _apply_settings(db, cfg, payload, current_user)
    await db.commit()
    await db.refresh(cfg)
    return _cfg_dict(cfg)


class EnableAtomicBody(BaseModel):
    """启用 + 完整设置**原子提交**入参（WP13-C：全字段必填、无默认覆盖）。

    ⚠️ 不复用 `SettingsBody` 的默认值做「半更新」：所有设置字段必填（密码除外——前端永不
    回显已存密码，`cold_password=None` 表示沿用已存密码），避免默认值把已存 remote 配置
    打回同实例（2026-11-09 的旧坑）。设置与 `enabled_at` 在**同一 app 库事务**提交；
    冷库建库/建表为事务外幂等副作用，失败则配置不变、重试安全。
    """

    cold_mode: str
    cold_db_name: str
    cold_host: Optional[str] = None
    cold_port: Optional[int] = None
    cold_user: Optional[str] = None
    cold_password: Optional[str] = None
    hot_days: int
    auto_enabled: bool
    auto_hour: int
    confirm: bool


@router.post("/enable-atomic", summary="原子启用审计冷库归档（设置 + enabled_at 同一事务）")
async def enable_atomic(
    payload: EnableAtomicBody,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """WP13-C：单请求原子启用 —— 先完成全部校验与冷库准备，再「写设置 + 置 enabled_at」一次提交。

    失败（权限/必填/连接不可达/冷库准备失败）时，应用库配置**完全不变**（无半更新）。
    旧 `PUT /settings` + `POST /enable` 为兼容既有调用保留；前端启用改走本端点。
    """
    _admin_only(current_user)
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="必须勾选「我确认启用后不可取消」才能启用")
    cfg = await db.get(models.AuditArchiveConfig, 1)
    if cfg is not None and cfg.enabled_at is not None:
        raise HTTPException(
            status_code=400,
            detail="审计分库已启用，不可重复启用、也不可取消；如需停止搬运请用「暂停归档」",
        )
    if not (payload.cold_db_name or "").strip():
        raise HTTPException(status_code=400, detail="必须先填写冷库名")
    if payload.cold_mode not in COLD_MODE_CHOICES:
        raise HTTPException(status_code=400, detail=f"冷库形态只允许 {list(COLD_MODE_CHOICES)}")
    if payload.cold_mode == "remote" and (not (payload.cold_host or "").strip()
                                          or not (payload.cold_user or "").strip()):
        raise HTTPException(status_code=400, detail="独立实例模式需填写主机与用户名")

    created_row = cfg is None
    if cfg is None:
        cfg = models.AuditArchiveConfig(id=1, hot_days=payload.hot_days, cold_mode="same_instance")
        db.add(cfg)
    # 1) 在内存/未提交事务里应用完整设置（含 validate_db_name / 保留期 / 小时 / 端口校验）
    settings_body = SettingsBody(
        cold_mode=payload.cold_mode, cold_db_name=payload.cold_db_name,
        cold_host=payload.cold_host, cold_port=payload.cold_port,
        cold_user=payload.cold_user, cold_password=payload.cold_password,
        hot_days=payload.hot_days, auto_enabled=payload.auto_enabled,
        auto_hour=payload.auto_hour, confirm_conn_change=False,
    )
    await _apply_settings(db, cfg, settings_body, current_user)
    # 2) 冷库建库/建表（幂等外部副作用；失败即抛 400，未提交的配置修改随回滚丢弃）
    try:
        await ensure_cold_database(settings.database_url, cfg)
        await ensure_cold_tables(settings.database_url, cfg)
    except ColdConfigError as exc:
        if created_row:
            await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        if created_row:
            await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        if created_row:
            await db.rollback()
        raise HTTPException(status_code=400, detail=f"冷库准备失败：{type(exc).__name__}: {exc}") from exc
    # 3) 设置 + enabled_at 同一事务一次提交
    cfg.enabled_at = datetime.now(timezone.utc)
    cfg.created_by = current_user.id
    cfg.updated_by = current_user.id
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(cfg)
    return _cfg_dict(cfg)


class EnableBody(BaseModel):
    """启用请求：**只带 `confirm`**。

    设置一律走 `PUT /settings`（前端就是「先保存、再启用」两步）。
    ⚠️ 2026-11-09 删掉原先那批「全字段默认 `None` = 不覆盖已保存值」的兼容入参：
    半更新语义要求调用方理解「显式传 None」与「没传」的区别，而它存在的唯一理由
    ——「启用时一次性全传」—— 前端从来没用过（`audit.js::arcEnable` 先 PUT 再 POST）。
    """

    confirm: bool = False


@router.post("/enable", summary="启用审计冷库归档（一次性，不可取消）")
async def enable(
    payload: EnableBody,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    if cfg.enabled_at is not None:
        raise HTTPException(
            status_code=400,
            detail="审计分库已启用，不可重复启用、也不可取消；如需停止搬运请用「暂停归档」",
        )
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="必须勾选「我确认启用后不可取消」才能启用")

    # 设置一律走 `PUT /settings`（前端就是「先保存、再启用」两步）。
    # ⚠️ 2026-11-09 删除「启用时一次性全传设置」的兼容入参与其合并逻辑：那套
    #    「字段为 None 即不覆盖」的半更新语义，曾因 `SettingsBody` 的默认值把刚保存的
    #    remote 配置打回同实例（建库连到错的地方）。少一个入口，就少一处可漂移的校验。
    if not cfg.cold_db_name:
        raise HTTPException(status_code=400, detail="必须先填写冷库名")

    # 建库 + 建表（失败即中止，enabled_at 不落库 —— 避免「配置说已启用、实际没有库」）
    try:
        await ensure_cold_database(settings.database_url, cfg)
        await ensure_cold_tables(settings.database_url, cfg)
    except ColdConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"冷库准备失败：{type(exc).__name__}: {exc}") from exc

    cfg.enabled_at = datetime.now(timezone.utc)
    cfg.created_by = current_user.id
    cfg.updated_by = current_user.id
    await db.commit()
    await db.refresh(cfg)
    return _cfg_dict(cfg)


@router.post("/pause", summary="暂停归档（非取消）")
async def pause(
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    if cfg.enabled_at is None:
        raise HTTPException(status_code=400, detail="尚未启用审计分库")
    if cfg.paused_at is None:
        cfg.paused_at = datetime.now(timezone.utc)
        cfg.updated_by = current_user.id
        await db.commit()
        await db.refresh(cfg)
    return _cfg_dict(cfg)


@router.post("/resume", summary="继续归档")
async def resume(
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    if cfg.enabled_at is None:
        raise HTTPException(status_code=400, detail="尚未启用审计分库")
    if cfg.paused_at is not None:
        cfg.paused_at = None
        cfg.updated_by = current_user.id
        await db.commit()
        await db.refresh(cfg)
    return _cfg_dict(cfg)


# 注：原 `PUT /hot-days` 与 `PUT /auto` 两个"兼容保留"端点已于 2026-11-09 删除。
# 保留期与自动归档的唯一写入口是 `PUT /settings`（`SettingsBody` 已含 hot_days /
# auto_enabled / auto_hour），UI 一直走那里。保留双入口只会让校验规则漂移。


class RunBody(BaseModel):
    dry_run: bool = True


@router.post("/run", summary="执行归档（dry_run=true 只统计）")
async def run(
    payload: RunBody,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    if cfg.enabled_at is None or not cfg.cold_db_name:
        raise HTTPException(status_code=400, detail="尚未启用审计分库")
    if cfg.paused_at is not None:
        raise HTTPException(status_code=400, detail="归档已暂停，请先「继续归档」")

    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg.hot_days)
    if payload.dry_run:
        # ⚠️ 预演**不**受 needs_verify 限制：它只数主库行数、不碰冷库。
        #    换库后用户正需要先看"还有多少要搬"再决定怎么处理。
        n_log = int(await db.scalar(
            select(func.count()).select_from(models.ChangeLog).where(models.ChangeLog.at < cutoff)
        ) or 0)
        n_tx = int(await db.scalar(
            select(func.count()).select_from(models.AuditTx).where(models.AuditTx.started_at < cutoff)
        ) or 0)
        run_row = models.AuditArchiveRun(
            finished_at=datetime.now(timezone.utc), cutoff=cutoff,
            rows_change_log=n_log, rows_audit_tx=n_tx, status=AUDIT_DRY_RUN,
            dry_run=True, operator_id=current_user.id,
        )
        db.add(run_row)
        await db.commit()
        return {"dry_run": True, "cutoff": cutoff.isoformat(),
                "would_archive_change_log": n_log, "would_archive_audit_tx": n_tx,
                "run_id": run_row.id, "needs_verify": needs_verify(cfg)}

    if needs_verify(cfg):
        raise HTTPException(
            status_code=400,
            detail="冷库连接配置已变更但尚未校验；请先点「校验冷库」确认数据完整，再继续归档"
                   "（避免把新批次写到连错的库上）",
        )

    try:
        res = await run_batches(
            db, cfg, base_url=settings.database_url,
            operator_id=current_user.id, auto=False,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"归档失败（主库数据未丢）：{type(exc).__name__}: {exc}") from exc

    return {"dry_run": False, **{k: res[k] for k in ("cutoff", "batches", "rows_change_log", "rows_audit_tx", "cold_target")}}


class VerifyBody(BaseModel):
    limit: int = 50


@router.post("/verify", summary="按台账校验冷库数据（迁移/备份恢复后必跑）")
async def verify(
    payload: VerifyBody,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """逐个成功批次重算 checksum 并与台账比对。

    主库那些行已经删了 ⇒ **台账是唯一基准**。冷库被迁移/用备份恢复后跑一次：
    - 全部 `ok` ⇒ 数据完整且未被改动，**写 `verified_at`**（解除「变更未校验」闸门）；
    - 有 mismatch ⇒ 该批次缺失/被改，需从备份补回，**不要**继续归档（暂停），不写 verified_at。

    ⚠️ 已启用但**还没有任何批次**时也要能"校验"（换库后首次）：此时只探活 —— 连得上即通过，
       否则用户会卡在「必须先校验」但"没东西可校验"的死循环里。
    """
    _admin_only(current_user)
    cfg = await _get_or_create(db)
    if cfg.enabled_at is None:
        raise HTTPException(status_code=400, detail="尚未启用审计分库")
    limit = max(1, min(payload.limit, 500))
    runs = (
        await db.execute(
            select(models.AuditArchiveRun)
            .where(models.AuditArchiveRun.status == AUDIT_SUCCESS, models.AuditArchiveRun.dry_run.is_(False))
            .order_by(models.AuditArchiveRun.id.desc())
            .limit(limit)
        )
    ).scalars().all()

    results = []
    for r in runs:
        try:
            results.append(await verify_run(settings.database_url, cfg, r))
        except Exception as exc:  # noqa: BLE001  连不上冷库：逐批记录，不中断其它批次
            results.append({
                "run_id": r.id, "cold_db_name": r.cold_db_name, "cold_host": r.cold_host,
                "range_min": r.range_min, "range_max": r.range_max,
                "expected_rows": int(r.rows_change_log or 0), "actual_rows": None,
                "expected_checksum": r.checksum, "actual_checksum": None,
                "ok": False, "error": f"{type(exc).__name__}: {exc}",
            })

    # 没有批次可校验时只探活（连不上 ⇒ 失败）
    probe_error = None
    if not runs:
        try:
            await ensure_cold_tables(settings.database_url, cfg)
        except Exception as exc:  # noqa: BLE001
            probe_error = f"{type(exc).__name__}: {exc}"

    mismatches = [x for x in results if not x.get("ok")]
    all_ok = not mismatches and probe_error is None
    if all_ok:
        cfg.verified_at = datetime.now(timezone.utc)
        cfg.updated_by = current_user.id
        await db.commit()
        await db.refresh(cfg)
    return {
        "checked": len(results),
        "ok": all_ok,
        "mismatches": mismatches,
        "probe_error": probe_error,
        "verified_at": cfg.verified_at.isoformat() if cfg.verified_at else None,
        "needs_verify": needs_verify(cfg),
        "cold_target": cold_target_info(settings.database_url, cfg),
    }


@router.get("/runs", summary="归档台账")
async def list_runs(
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _admin_only(current_user)
    limit = max(1, min(limit, 100))
    rows = (
        await db.execute(
            select(models.AuditArchiveRun).order_by(models.AuditArchiveRun.id.desc()).limit(limit)
        )
    ).scalars().all()
    return [
        {
            "id": r.id,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "cutoff": r.cutoff.isoformat() if r.cutoff else None,
            "range_min": r.range_min,
            "range_max": r.range_max,
            "rows_change_log": r.rows_change_log,
            "rows_audit_tx": r.rows_audit_tx,
            "checksum": r.checksum,
            "cold_db_name": r.cold_db_name,
            "cold_host": r.cold_host,
            "status": r.status,
            "dry_run": r.dry_run,
            "auto": bool(r.auto),
            "error": r.error,
        }
        for r in rows
    ]
