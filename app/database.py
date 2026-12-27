"""数据库引擎与会话管理（SQLAlchemy 2.0 异步，仅支持 PostgreSQL）。

⚠️ 本模块**不再建表**（2026-11-09）。建库/迁移的唯一路径是 ``run_migrations()``
（`alembic upgrade head`）。原 ``init_db()``（按 ORM 元数据全量建表 + 697 行裸 DDL 自愈）
与 ``stamp_head()``、``_migrate_roles_to_user_permissions()`` 已整体删除：
它们只服务"从未走迁移链、只跑过一次全量建表的历史库"，而本项目首次正式部署前
不存在这种库；留着就是双 DDL 真源，要靠 12 类对象差分测试常年钉住。
"""
from pathlib import Path
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from fastapi import Request

from .config import settings

# 项目根（用于定位 alembic.ini / migrations）：app/database.py -> 项目根
ROOT = Path(__file__).resolve().parent.parent

# 本项目仅支持 PostgreSQL，无需 SQLite 专属的 connect_args / WAL 配置。


def _build_connect_args(statement_timeout_ms: int) -> dict:
    """按配置构造 asyncpg 连接参数（审计批次 A3）。

    抽成纯函数是为了**可单测**：``connect_args`` 在模块导入时就已求值，
    若把逻辑内联在模块级，验证不同配置就得 reload 模块（会重建 engine，副作用大）。

    - ``statement_timeout`` 走 asyncpg 的 ``server_settings``：等价于连接建立后立即 SET，
      **每个新连接都会重新应用**，因此与 ``pool_pre_ping`` / ``pool_recycle``
      触发的重连天然兼容。
    - ⚠️ 值必须转成 ``str`` —— PG 会话参数在协议层是 text，直接传 int 会被 asyncpg 拒绝。
    - ``0`` = 不下发（默认），保持现状、零行为变化。
    """
    if statement_timeout_ms > 0:
        return {"server_settings": {"statement_timeout": str(statement_timeout_ms)}}
    return {}


connect_args: dict = _build_connect_args(settings.db_statement_timeout_ms)

engine = create_async_engine(
    settings.database_url,
    echo=False,
    future=True,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout,
    # 审计批次 A2：连接最大存活秒数，主动回收可能已被中间件单方面断开的连接。
    # pool_pre_ping 只管「取出时是否已死」，管不了「ping 通过后、用之前被对端 RST」的竞态。
    pool_recycle=settings.db_pool_recycle,
    connect_args=connect_args,
)

# 本项目仅支持 PostgreSQL（见 app/config.py）：迁移幂等补列、ON CONFLICT 行锁、
# TRUNCATE RESTART IDENTITY 等均为 PG 语义，其它方言未适配，非 PG 连接串不予支持。

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def run_migrations(dsn: Optional[str] = None) -> None:
    """程序化执行 ``alembic upgrade head`` —— 建库/迁移统一走 Alembic（第2轮-8）。

    - 默认用 ``settings.database_url``（应用连接的运行库）；传入 dsn 时（测试/临时库）
      用指定库。
    - 幂等：已到 head 时 no-op；全新空库从 0 建到 head；未达 head 的旧库自动补齐。
    - 依赖 migrations/env.py 的「外部注入优先」：本函数已 set_main_option，env.py 不再覆盖。
    - 同步函数：调用方在 async 上下文用 ``asyncio.to_thread`` 包裹，避免阻塞事件循环。
    """
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", dsn or settings.database_url)
    command.upgrade(cfg, "head")


async def get_db(request: Request):
    """FastAPI 依赖：每次请求提供一个数据库会话。

    **审计上下文（P4a / R-0230）**：写请求先往事务级 GUC 里塞「谁 / 点了什么 / 哪个请求」，
    由通用触发器（`ssr_audit_change`）读出来写进 `audit_tx` / `change_log` —— 业务代码零改动。

    - `set_config(..., true)` 是**事务级**：值与本次业务事务同生共死，结束即清空，
      不会随连接被池复用而泄漏到下一个请求（session 级 GUC 做不到这点）。
    - 只对非 GET 设置：读请求不写 change_log，没必要多付一次往返。
    - 解码失败/未登录一律 NULL：审计尽力而为，**绝不能**因为解析失败把业务请求打挂。
    """
    async with SessionLocal() as session:
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            actor_id = None
            try:
                auth = request.headers.get("authorization") or ""
                if auth.lower().startswith("bearer "):
                    from .security import decode_access_token
                    payload = decode_access_token(auth.split(" ", 1)[1].strip())
                    sub = str(payload.get("sub") or "")
                    actor_id = int(sub) if sub.isdigit() else None
            except Exception:  # noqa: BLE001
                actor_id = None
            try:
                await session.execute(
                    text(
                        "SELECT set_config('app.actor_id', :a, true), "
                        "       set_config('app.action', :b, true), "
                        "       set_config('app.request_id', :c, true)"
                    ),
                    {
                        "a": "" if actor_id is None else str(actor_id),
                        "b": f"{request.method} {request.url.path}"[:120],
                        "c": str(getattr(request.state, "request_id", "") or "")[:64],
                    },
                )
            except Exception:  # noqa: BLE001
                # B6-05：set_config 在 DB 层失败会把事务置 aborted ⇒ 必须回滚后再放行，
                #   否则端点第一条查询即 PendingRollbackError（与「放行」声明相反）
                try:
                    await session.rollback()
                except Exception:  # noqa: BLE001
                    pass
        try:
            yield session
        except Exception:
            # WP13-D：显式回滚，不再依赖 `async with SessionLocal()` 退出时的隐式行为；
            # handler 写后抛 4xx/异常时目标表不得留下部分写入。
            await session.rollback()
            raise


async def begin_snapshot_read(db: AsyncSession) -> None:
    """把当前会话切到「单快照只读」事务（REPEATABLE READ）。

    2026-10-28 审计 B6 的**读侧**收口。READ COMMITTED 下每条语句各取一个新快照，
    所以「合同头 + 明细 + 聚合」这类多语句响应可能拼出**跨时刻**的数字 ——
    刚提交的一笔收款只出现在其中一部分查询里，用户看到的就是「总额对不上」。
    REPEATABLE READ 让同一事务内的所有 SELECT 共享**一个**快照，从根上消除这种拼接。

    ⚠️ 必须先 ``commit()`` 结束认证阶段（依赖注入里的权限查询）已经开启的事务：
    ``SET TRANSACTION`` 只能在事务的第一条语句执行。认证阶段是纯读，commit 不会丢数据。
    ⚠️ **只用于只读端点**：若调用前有未提交的写入，commit 会把它们提前落库。
    ⚠️ 隔离级别在事务结束前一直有效；端点内的后续查询自动继承，无需重复调用。
    """
    await db.commit()
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))

