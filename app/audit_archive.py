"""审计冷库归档（P4a-5 / `R-0240`）—— 配置约束 + 两阶段搬运。

用户拍板的语义（2026-10-30 定稿，0102 追加）
------------------------------------------
- **走分库**：热数据留主库，超过 `hot_days`（90/180/360）的审计行搬到**另一个 database**。
- **冷库可以在同实例，也可以在别的实例**：`cold_mode = same_instance`（只填库名，复用主库
  连接与账号）/ `remote`（填主机、端口、库名、用户名、密码）。
- **是否启用、何时启用、阈值多少由用户决定**（审计页「归档设置」），但**一旦确认启用
  就不可取消**。
- 「取消」的合法形态 = **暂停归档**（`paused_at`）：停止搬运但保留全部历史，随时可继续。

三条不变式（**别混为一谈**，UI 也按这三条写）
--------------------------------------------
1. **启用不可撤销** —— `enabled_at` 不可回退（DB 触发器兜底）；
2. **冷库库名冻结** —— `cold_db_name` 是台账的坐标基准，换名 = 换一条归档线；
3. **连接地址可改** —— 迁移冷库/搬实例/备份恢复到新机器都要改地址。改完写
   `conn_changed_at`，**未重新校验通过前拒绝继续归档**（`verified_at < conn_changed_at`
   ⇒ 400）。地址只是"怎么连"，不改变"数据在哪个库"。

为什么必须不可逆（而不是"允许关掉"）
------------------------------------
1. 关闭会产生「数据分居两库 + 查询要合并 + 备份要两套」的**半开状态**，比开着更难维护；
2. 已归档数据若搬回主库 = 反向搬运，风险与正向相同却没有任何收益；
3. 所以把"启用"设计成**一次性决策**，把"反悔"的出口收窄为"暂停"——既不丢数据，也不
   制造两库不一致。

两阶段搬运（跨库无分布式事务）
------------------------------
① 主库按 id 升序取批（`BATCH` 行，`at < cutoff`）；
② 写冷库 `INSERT ... ON CONFLICT DO NOTHING`（幂等，重跑安全）；
③ 校验：冷库该 id 区间行数 + 两侧 checksum 必须一致；
④ **校验通过才**删主库同 id 区间；再删「因明细搬走而变空壳」的 `audit_tx`；
⑤ 全程写 `audit_archive_runs` 台账（谁、何时、搬了哪些 id、多少行、checksum）。

任何一步失败都停在 ④ 之前 —— **宁可重复，不可丢**。

SQL 真源：本模块的 `config_guard_sqls()` 供迁移 `0100` 使用。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from typing import List

from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import models
from .constants import AUDIT_FAILED, AUDIT_RUNNING, AUDIT_SUCCESS
from .secret_box import decrypt_secret

#: 热数据保留天数可选项（与模型 CheckConstraint 同口径，两处必须一起改）
HOT_DAYS_CHOICES = (90, 180, 360)
#: 默认冷库名（同实例、复用当前连接与账号）
DEFAULT_COLD_DB = "sunshinerose_audit_cold"
#: 冷库 DSN 环境变量（运维迁移冷库时唯一要改的地方；密码只在这里，不进 DB/UI）
COLD_URL_ENV = "AUDIT_COLD_DATABASE_URL"
#: 单批搬运行数（一次 /run 可跑多批，见 MAX_BATCHES）
BATCH = 5000
#: 一次 /run 最多搬运多少批（防单请求跑太久；剩余的下次继续）
MAX_BATCHES = 20

_DB_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,62}$")


# ---------------------------------------------------------------------------
# 不可逆约束（DB 层兜底）
# ---------------------------------------------------------------------------
_CONFIG_GUARD_DDL = [
    """
    CREATE OR REPLACE FUNCTION ssr_audit_archive_config_guard() RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION '审计归档配置不可删除（分库一旦启用不可取消，只能暂停归档）';
        END IF;
        IF OLD.enabled_at IS NOT NULL THEN
            IF NEW.enabled_at IS NULL THEN
                RAISE EXCEPTION '审计分库一旦启用不可取消；如需停止搬运请使用「暂停归档」';
            END IF;
            IF NEW.enabled_at IS DISTINCT FROM OLD.enabled_at THEN
                RAISE EXCEPTION '启用时刻不可修改';
            END IF;
            IF NEW.cold_db_name IS DISTINCT FROM OLD.cold_db_name THEN
                RAISE EXCEPTION '冷库库名在启用后不可修改（台账的坐标基准）。迁移到别的实例请保持同名库、只改地址或账号';
            END IF;
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql;
    """,
    "DROP TRIGGER IF EXISTS trg_audit_archive_config_guard ON audit_archive_config",
    "CREATE TRIGGER trg_audit_archive_config_guard BEFORE UPDATE OR DELETE ON audit_archive_config\n"
    " FOR EACH ROW EXECUTE FUNCTION ssr_audit_archive_config_guard();",
]


def config_guard_sqls() -> List[str]:
    """不可逆约束（迁移 0100 使用；逐条执行，均幂等）。"""
    return list(_CONFIG_GUARD_DDL)


# ---------------------------------------------------------------------------
# 冷库建库 / 建表
# ---------------------------------------------------------------------------
def validate_db_name(name: str) -> str:
    """冷库名只允许小写字母开头的 [a-z0-9_]，3–63 字符（避免引号/大小写歧义）。"""
    name = (name or "").strip()
    if not _DB_NAME_RE.match(name):
        raise ValueError("库名只允许小写字母开头、由 a-z0-9_ 组成、长度 3–63（建议 sunshinerose_audit_cold）")
    return name


class ColdConfigError(RuntimeError):
    """冷库连接配置不可用（缺字段/密码解不开/连不上）—— 端点转 400，不转 500。"""


def _as_asyncpg(raw: str):
    """任意 PG DSN → `postgresql+asyncpg://` 的 URL 对象。"""
    u = make_url(raw)
    if u.drivername == "postgresql":
        u = u.set(drivername="postgresql+asyncpg")
    return u


def is_same_instance(cfg) -> bool:
    """冷库是否"同实例"（复用主库连接与账号）。

    `AUDIT_COLD_DATABASE_URL` 一旦设置就视为**外部/异地**（运维强制覆盖）——
    因为那条 DSN 自带 host/账号，跟"复用主库"是互斥语义。
    """
    if (os.getenv(COLD_URL_ENV) or "").strip():
        return False
    return (getattr(cfg, "cold_mode", None) or "same_instance") == "same_instance"


def cold_dsn(base_url: str, cfg, *, database: str | None = None) -> str:
    """冷库 DSN 的**唯一出口**（三条路径，优先级从高到低）：

    1. `AUDIT_COLD_DATABASE_URL`（环境变量）—— 运维紧急覆盖/强制迁移，不进 DB 不进 UI；
    2. `cold_mode = remote` —— 用配置里的 host/port/user + 解密后的密码；
    3. `cold_mode = same_instance` —— 主库 DSN 换个 database 名。

    ⚠️ 必须 `render_as_string(hide_password=False)`：`str(url)` 会把密码渲染成 `***`
       （SQLAlchemy 的防泄漏默认），拿去连库就是 InvalidPasswordError（实测踩过）。
    """
    db = database if database is not None else (getattr(cfg, "cold_db_name", None) or "")
    if not db:
        raise ColdConfigError("尚未填写冷库名")

    raw = (os.getenv(COLD_URL_ENV) or "").strip()
    if raw:
        u = _as_asyncpg(raw)
        if database is not None:
            u = u.set(database=database)
        return u.render_as_string(hide_password=False)

    if not is_same_instance(cfg):
        host = (getattr(cfg, "cold_host", None) or "").strip()
        user = (getattr(cfg, "cold_user", None) or "").strip()
        if not host:
            raise ColdConfigError("独立实例模式未填写主机地址")
        if not user:
            raise ColdConfigError("独立实例模式未填写用户名")
        pwd = decrypt_secret(getattr(cfg, "cold_password_enc", None))
        if pwd is None:
            raise ColdConfigError(
                "冷库密码不可读（可能 JWT_SECRET 已变更/开发环境重启）——请在「归档设置」重新输入密码"
            )
        u = URL.create(
            "postgresql+asyncpg",
            username=user,
            password=pwd,
            host=host,
            port=int(getattr(cfg, "cold_port", None) or 5432),
            database=db,
        )
        return u.render_as_string(hide_password=False)

    return make_url(base_url).set(database=db).render_as_string(hide_password=False)


def cold_target_info(base_url: str, cfg) -> dict:
    """冷库当前指向哪里（**脱敏**：只给 host/port/db 与来源，绝不回传密码）。"""
    db = getattr(cfg, "cold_db_name", None) if cfg is not None else None
    mode = (getattr(cfg, "cold_mode", None) or "same_instance") if cfg is not None else "same_instance"
    if not db:
        return {"configured": False, "source": "none", "mode": mode,
                "host": None, "port": None, "database": None}
    src = "env" if (os.getenv(COLD_URL_ENV) or "").strip() else (
        "remote" if mode != "same_instance" else "same_instance"
    )
    try:
        u = make_url(cold_dsn(base_url, cfg))
        host, port = u.host, u.port
    except ColdConfigError:
        # 配置不全（例如 remote 没填主机）——仍是"已配置一个目标"，但不假装能连
        host, port = getattr(cfg, "cold_host", None), getattr(cfg, "cold_port", None)
    return {"configured": True, "source": src, "mode": mode,
            "host": host, "port": port, "database": db}


def needs_verify(cfg) -> bool:
    """连接配置改过、但改完还没校验通过 ⇒ 必须先「校验冷库」才能继续归档。

    目的：换库/搬实例后如果不校验就继续搬，会把新批次的台账写在"连到空库"的状态上
    —— 老批次的 checksum 对不上时才发现，已经又搬了一批。这道闸门把它挡在搬之前。
    """
    changed = getattr(cfg, "conn_changed_at", None)
    if changed is None:
        return False
    verified = getattr(cfg, "verified_at", None)
    return verified is None or verified < changed


async def verify_run(base_url: str, cfg, run) -> dict:
    """按台账校验**一个批次**的数据是否仍在冷库且未被改动。

    基准 = 台账里那一批的 `range_min..range_max`、`rows_change_log`、`checksum`。
    ⚠️ 主库那些行已经删了，所以**台账 checksum 是唯一可校验的基准**——这正是
       `audit_archive_runs` 必须逐批落库、且 checksum 不能只存最后一批的原因。
    冷库若被备份恢复/迁移过，重算结果与台账一致即证明「数据完整且未变」。

    ⚠️ 用**当前配置的连接**去查历史区间（不是台账里的 cold_host）：
       整体迁移冷库后，旧地址已失效 ⇒ 按当前地址核对"新库是否含全部已归档批次"才是
       用户要问的那个问题；台账里的 host/db 只作历史记录。
    """
    engine = create_async_engine(cold_dsn(base_url, cfg))
    try:
        async with engine.connect() as cold:
            rows = (await cold.execute(
                select(models.ChangeLog.id, models.ChangeLog.txid, models.ChangeLog.op)
                .where(models.ChangeLog.id.between(run.range_min, run.range_max))
            )).all()
    finally:
        await engine.dispose()

    actual_rows = len(rows)
    actual_sum = _checksum([(r[0], r[1], r[2]) for r in rows])
    ok = actual_rows == int(run.rows_change_log or 0) and actual_sum == (run.checksum or "")
    return {
        "run_id": run.id,
        "cold_db_name": run.cold_db_name,
        "cold_host": run.cold_host,
        "range_min": run.range_min,
        "range_max": run.range_max,
        "expected_rows": int(run.rows_change_log or 0),
        "actual_rows": actual_rows,
        "expected_checksum": run.checksum,
        "actual_checksum": actual_sum,
        "ok": ok,
    }


async def ensure_cold_database(base_url: str, cfg) -> None:
    """确保冷库存在（不存在则 `CREATE DATABASE`）。

    · 同实例：复用**应用正在用的 engine**（AUTOCOMMIT）—— 测试/部署环境中
      「应用引擎能连、裸 DSN 连不上」真实存在（密码编码/认证方式差异，实测
      InvalidPasswordError），不要另起一条 asyncpg 连接；
    · 独立实例：先试直连目标库（多数情况 DBA 已预建）；连不上再试该实例的 `postgres`
      库建库；都失败 ⇒ 可读错误（400），不抛 500。
    """
    name = validate_db_name(getattr(cfg, "cold_db_name", "") or "")

    if is_same_instance(cfg):
        engine = create_async_engine(base_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                exists = await conn.scalar(
                    text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
                )
                if exists:
                    return
                try:
                    await conn.execute(text(f'CREATE DATABASE "{name}"'))
                except Exception as exc:  # noqa: BLE001
                    msg = str(exc)
                    if "permission denied" in msg.lower() or "CREATEDB" in msg:
                        raise PermissionError(
                            f"应用账号无 CREATEDB 权限，无法创建冷库 {name}；"
                            f"请由 DBA 执行 CREATE DATABASE {name} 或授予 CREATEDB 后重试"
                        ) from exc
                    raise
        finally:
            await engine.dispose()
        return

    # 独立实例：先直连目标库
    try:
        probe = create_async_engine(cold_dsn(base_url, cfg))
        try:
            async with probe.connect() as conn:
                await conn.scalar(text("SELECT 1"))
            return
        finally:
            await probe.dispose()
    except ColdConfigError:
        raise
    except Exception:  # noqa: BLE001 - 连不上就走建库分支，最终失败再抛可读错误
        pass

    admin_dsn = cold_dsn(base_url, cfg, database="postgres")
    engine = create_async_engine(admin_dsn, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
            )
            if exists:
                return
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    except ColdConfigError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PermissionError(
            f"无法连接独立实例上的冷库 {name}（且自动建库失败）：{type(exc).__name__}: {exc}。"
            "请确认主机/端口/账号密码，或由 DBA 预先建好该库"
        ) from exc
    finally:
        await engine.dispose()


async def ensure_cold_tables(base_url: str, cfg) -> None:
    """在冷库建 `audit_tx` / `change_log`（复用模型定义 ⇒ 结构不漂）。"""
    engine = create_async_engine(cold_dsn(base_url, cfg))
    try:
        async with engine.begin() as conn:
            for table in (models.AuditTx.__table__, models.ChangeLog.__table__):
                await conn.run_sync(lambda sync_conn, t=table: t.create(sync_conn, checkfirst=True))  # type: ignore[misc]  # lambda 默认参让 mypy 推不出签名
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 搬运
# ---------------------------------------------------------------------------
def _checksum(rows) -> str:
    """对 (id, txid, op) 序列取指纹——行数相同但内容不同也能被发现。"""
    h = hashlib.md5()
    for r in sorted(rows, key=lambda x: x[0]):
        h.update(f"{r[0]}:{r[1]}:{r[2]}".encode())
    return h.hexdigest()


async def _archive_copy_and_verify(
    base_url: str, cfg, rows: list, tx_rows: list, ids: list[int],
) -> str:
    """把一批热行写入冷库并校验（行数 + checksum）；通过后返回本地 checksum。

    冷库连接由 `cfg` 决定（同实例 / 独立实例 / env 覆盖三种形态，见 `cold_dsn`）。
    任何一步失败都停在「删主库」之前 —— **宁可重复，不可丢**（模块头 ②③）。
    """
    engine = create_async_engine(cold_dsn(base_url, cfg))
    try:
        # ② 写冷库（幂等）
        async with engine.begin() as cold:
            await cold.execute(
                pg_insert(models.ChangeLog.__table__)  # type: ignore[arg-type]  # __table__ 标注是 FromClause，实际是 Table
                .values([
                    {"id": r.id, "txid": r.txid, "table_name": r.table_name, "row_key": r.row_key,
                     "op": r.op, "before": r.before, "after": r.after, "at": r.at}
                    for r in rows
                ])
                .on_conflict_do_nothing(index_elements=["id"])
            )
            if tx_rows:
                await cold.execute(
                    pg_insert(models.AuditTx.__table__)  # type: ignore[arg-type]
                    .values([
                        {"txid": t.txid, "actor_id": t.actor_id, "action": t.action,
                         "request_id": t.request_id, "started_at": t.started_at}
                        for t in tx_rows
                    ])
                    .on_conflict_do_nothing(index_elements=["txid"])
                )

        # ③ 校验：行数 + checksum（两侧都按 id 区间重算）
        async with engine.connect() as cold:
            n_cold = int(await cold.scalar(
                select(func.count()).select_from(models.ChangeLog).where(models.ChangeLog.id.in_(ids))
            ) or 0)
            cold_rows = (await cold.execute(
                select(models.ChangeLog.id, models.ChangeLog.txid, models.ChangeLog.op)
                .where(models.ChangeLog.id.in_(ids))
            )).all()
        if n_cold != len(ids):
            raise RuntimeError(f"冷库校验失败：应 {len(ids)} 行，实际 {n_cold} 行（未删除主库数据）")
        local_sum = _checksum([(r.id, r.txid, r.op) for r in rows])
        cold_sum = _checksum([(r[0], r[1], r[2]) for r in cold_rows])
        if local_sum != cold_sum:
            raise RuntimeError("冷库校验失败：checksum 不一致（未删除主库数据）")
        return local_sum
    finally:
        await engine.dispose()


async def archive_once(
    db: AsyncSession,
    *,
    base_url: str,
    cfg,
    hot_days: int,
    operator_id: int | None = None,
) -> dict:
    """执行**一批**搬运并返回统计；调用方负责写 `audit_archive_runs` 台账。

    冷库连接由 `cfg` 决定（同实例 / 独立实例 / env 覆盖三种形态，见 `cold_dsn`）。

    返回：{rows_change_log, rows_audit_tx, range_min, range_max, checksum, has_more}
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=hot_days)
    remaining = int(
        await db.scalar(select(func.count()).select_from(models.ChangeLog).where(models.ChangeLog.at < cutoff)) or 0
    )
    if remaining == 0:
        return {"rows_change_log": 0, "rows_audit_tx": 0, "range_min": None,
                "range_max": None, "checksum": None, "has_more": False}

    rows = (
        await db.execute(
            select(models.ChangeLog)
            .where(models.ChangeLog.at < cutoff)
            .order_by(models.ChangeLog.id)
            .limit(BATCH)
        )
    ).scalars().all()
    if not rows:
        return {"rows_change_log": 0, "rows_audit_tx": 0, "range_min": None,
                "range_max": None, "checksum": None, "has_more": False}

    ids = [r.id for r in rows]
    txids = sorted({r.txid for r in rows})
    tx_rows = (
        await db.execute(select(models.AuditTx).where(models.AuditTx.txid.in_(txids)))
    ).scalars().all()

    local_sum = await _archive_copy_and_verify(base_url, cfg, list(rows), list(tx_rows), ids)

    # ④ 删除主库（校验通过后才执行）
    await db.execute(delete(models.ChangeLog).where(models.ChangeLog.id.in_(ids)))
    # 再删「已无明细引用」的空壳事务头（仍被引用的保留）
    tx_deleted = int((await db.execute(
        delete(models.AuditTx).where(
            models.AuditTx.started_at < cutoff,
            ~select(1).where(models.ChangeLog.txid == models.AuditTx.txid).exists(),
        )
    )).rowcount or 0)  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
    await db.commit()

    left = int(
        await db.scalar(select(func.count()).select_from(models.ChangeLog).where(models.ChangeLog.at < cutoff)) or 0
    )
    return {
        "rows_change_log": len(ids),
        "rows_audit_tx": len(tx_rows),
        "tx_purged": tx_deleted,
        "range_min": min(ids),
        "range_max": max(ids),
        "checksum": local_sum,
        "has_more": left > 0,
    }


# ---------------------------------------------------------------------------
# 批量执行（路由 / 自动定时任务共用）
# ---------------------------------------------------------------------------
def should_run_auto(cfg, now: datetime) -> bool:
    """今天这个时刻是否该自动归档（纯函数，便于单测）。

    条件：已启用 + 开关打开 + 未暂停 + 已过设定小时 + **今天还没自动跑过**
    + **连接配置没有「改过但未校验」**（换库后自动任务绝不能先动手）。

    `last_auto_at` 只由自动执行写入 ⇒ 手动归档**不会**吞掉当天的自动任务。
    """
    if cfg is None or cfg.enabled_at is None or not getattr(cfg, "auto_enabled", False):
        return False
    if getattr(cfg, "paused_at", None) is not None:
        return False
    if needs_verify(cfg):
        return False
    if now.hour < int(getattr(cfg, "auto_hour", 0) or 0):
        return False
    last = getattr(cfg, "last_auto_at", None)
    if last is not None:
        try:
            last = last.astimezone()
        except Exception:  # pragma: no cover - naive datetime
            pass
        if last.date() >= now.date():
            return False
    return True


async def run_batches(
    db: AsyncSession,
    cfg,
    *,
    base_url: str,
    operator_id: int | None = None,
    auto: bool = False,
    max_batches: int = MAX_BATCHES,
) -> dict:
    """连续搬若干批并逐批落台账；返回汇总。失败时该批记 failed 后抛出（主库未丢）。

    ⚠️ 调用方必须先过 `needs_verify()` 闸门（连接改过而未校验 ⇒ 不许搬），
       否则会在"连到空库/旧库"的状态下继续写台账。
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(cfg.hot_days))
    target = cold_target_info(base_url, cfg)
    batch_ids: list[int] = []
    total_log = total_tx = 0
    for _ in range(max_batches):
        run_row = models.AuditArchiveRun(
            cutoff=cutoff, status=AUDIT_RUNNING, dry_run=False, auto=auto,
            operator_id=operator_id, cold_db_name=cfg.cold_db_name, cold_host=target.get("host"),
        )
        db.add(run_row)
        await db.commit()
        await db.refresh(run_row)
        run_id = int(run_row.id)
        try:
            stat = await archive_once(
                db,
                base_url=base_url,
                cfg=cfg,
                hot_days=int(cfg.hot_days),
                operator_id=operator_id,
            )
        except Exception as exc:
            # B3-03：archive_once 可能已在主库 DELETE 阶段把会话拖进 aborted ⇒ 先回滚再写失败台账
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001
                pass
            fresh = await db.get(models.AuditArchiveRun, run_id)
            if fresh is not None:
                fresh.status = AUDIT_FAILED
                fresh.finished_at = datetime.now(timezone.utc)
                fresh.error = f"{type(exc).__name__}: {exc}"
                try:
                    await db.commit()
                except Exception:  # noqa: BLE001
                    await db.rollback()
            raise

        run_row.status = AUDIT_SUCCESS
        run_row.finished_at = datetime.now(timezone.utc)
        run_row.rows_change_log = stat["rows_change_log"]
        run_row.rows_audit_tx = stat["rows_audit_tx"]
        run_row.range_min = stat["range_min"]
        run_row.range_max = stat["range_max"]
        run_row.checksum = stat["checksum"]
        await db.commit()
        batch_ids.append(run_row.id)
        total_log += stat["rows_change_log"]
        total_tx += stat["rows_audit_tx"]
        if not stat["has_more"]:
            break

    cfg.last_run_at = datetime.now(timezone.utc)
    if auto:
        cfg.last_auto_at = datetime.now(timezone.utc)
    await db.commit()
    return {"batches": batch_ids, "rows_change_log": total_log,
            "rows_audit_tx": total_tx, "cutoff": cutoff.isoformat(), "cold_target": target}


async def scheduler_loop(session_factory, base_url: str, stop_event, interval: int = 60) -> None:
    """后台循环：每分钟看一次「今天该不该自动归档」。

    ⚠️ 与 ingest worker 同款范式（lifespan 起 task、stop_event 优雅退出）。
    ⚠️ 失败只记日志、不改配置：下一轮会重试；同一天不会因为失败而放弃。
    """
    import logging

    log = logging.getLogger(__name__)
    while not stop_event.is_set():
        try:
            async with session_factory() as db:
                cfg = await db.get(models.AuditArchiveConfig, 1)
                if should_run_auto(cfg, datetime.now()):
                    res = await run_batches(db, cfg, base_url=base_url, operator_id=None, auto=True)
                    log.info("[audit-archive] 自动归档完成：%s 行 / %s 批",
                             res["rows_change_log"], len(res["batches"]))
        except Exception as exc:  # noqa: BLE001
            log.warning("[audit-archive] 自动归档失败（下一轮重试）：%s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
