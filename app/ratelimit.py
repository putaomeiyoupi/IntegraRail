"""DB 固定窗口限流（2026-10-29 取代进程内内存窗口）。

为什么改
--------
旧实现是**进程内内存**滑动窗口：N 个 worker / N 个实例就有 N 份独立计数 ⇒ 实际额度变成
N 倍，而且没有任何现象提示限流已失效（审计 C4）。这是「将来多进程部署」的唯一硬阻塞，
`run.py` 因此对 `SSR_WEB_WORKERS>1` 直接拒启。

现在计数落在 `rate_limit_windows`（迁移 `0092`），每次请求执行一条::

    INSERT INTO rate_limit_windows (bucket, window_start, window_seconds, count)
    VALUES (:b, <按窗口向下取整的 statement_timestamp()>, :wi, 1)
    ON CONFLICT (bucket, window_start)
    DO UPDATE SET count = rate_limit_windows.count + 1
    RETURNING count, window_start

单语句原子 ⇒ 跨进程/跨实例天然一致，不需要额外锁。

为什么是**固定窗口**而不是滑动窗口
--------------------------------
滑动窗口要「先插一行、再 count」，两条语句之间存在 TOCTOU（登录 IP 频控当年就是这个问题，
最后用 advisory lock 解的）。固定窗口把计数压成**一行**，一次 upsert 就完成「+1 并读回新值」，
判定与写入不可分割。代价是窗口边界处最多可过 2× 额度 —— 对二维码这类「已登录、低频、
纯 CPU」端点属标准取舍。

⚠️ 本函数**会 commit**：计数必须立即落库，否则请求事务回滚会把计数一起丢掉，限流形同虚设。
   ⇒ 调用方不能假设「本请求此前的写入与后续还在同一事务」。当前唯一调用方是二维码端点
   （纯读 + 生成 PNG），无副作用。
⚠️ 计数失败 **fail-open**（记 warning、放行）：限流是防滥用、不是访问控制，不能因为限流表
   出问题把正常打印卡死；真到那一步，DB 本身也不可用，端点会在别处失败。
"""
import logging
import random
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

#: 窗口起点由**数据库时钟**算（不用应用进程的时钟）：多机部署时不会因为时钟漂移把
#: 同一个逻辑窗口切成两半。``:w1`` / ``:w2`` 是同一个值的两个参数名 —— 避免同一语句里
#: 重复命名参数在不同方言下的绑定差异（asyncpg 走 $n 位置参数）。
_UPSERT_SQL = text(
    """
    INSERT INTO rate_limit_windows AS w (bucket, window_start, window_seconds, count)
    VALUES (
        :b,
        to_timestamp(floor(extract(epoch FROM statement_timestamp()) / :w1) * :w2),
        :wi,
        1
    )
    ON CONFLICT (bucket, window_start)
    DO UPDATE SET count = w.count + 1, window_seconds = EXCLUDED.window_seconds
    RETURNING count, window_start
    """
)

#: 过期窗口清理：按「本行自己的窗口长度 × 2」判断（不写死全局常数，将来加长窗口也成立）。
_CLEANUP_SQL = text(
    """
    DELETE FROM rate_limit_windows
    WHERE window_start < statement_timestamp() - make_interval(secs => window_seconds * 2)
    """
)

#: 只在 1% 的调用上做一次清理，避免每个请求都扫一遍表（表很小，但没必要）。
_CLEANUP_PROBABILITY = 0.01


async def check_rate_limit(
    db: AsyncSession,
    key: str,
    limit: int,
    window_seconds: float,
) -> None:
    """固定窗口限流：同一 ``key`` 在 ``window_seconds`` 内最多 ``limit`` 次。

    Args:
        db: 当前请求的会话（**本函数会 commit**，见模块头）。
        key: 限流桶，如 ``qr:order:12``。
        limit: 窗口内允许的次数（含本次）。
        window_seconds: 窗口长度（秒）。

    Raises:
        HTTPException: 429，附「还需等几秒」的可读提示。
    """
    window = float(window_seconds)
    if window <= 0 or limit <= 0:
        return  # 配置关闭限流

    try:
        row = (
            await db.execute(
                _UPSERT_SQL,
                # window_seconds 只用于「按本行窗口清理」，必须 >= 1：亚秒窗口（测试用）存 0 会让
                # 清理条件变成「删掉所有早于此刻的行」，把当前窗口也删掉。
                {"b": key, "w1": window, "w2": window, "wi": max(1, int(round(window)))},
            )
        ).first()
        # ⚠️ 必须立刻提交：请求若在后续回滚，计数会一起消失（限流就白做了）。
        await db.commit()
    except Exception:  # noqa: BLE001 —— 见模块头「fail-open」
        logger.warning("限流计数失败，本次放行（fail-open）: key=%s", key, exc_info=True)
        # B6-04：失败后会话可能 aborted，不回滚会让后续业务查询 PendingRollbackError → 500
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return

    if row is None:  # 理论上 RETURNING 必有行；防御性放行
        return

    count, window_start = int(row[0]), row[1]
    if count <= limit:
        await _maybe_cleanup(db)
        return

    now = datetime.now(timezone.utc)
    if window_start.tzinfo is None:  # 防御：理论上 timestamptz 必带时区
        window_start = window_start.replace(tzinfo=timezone.utc)
    remain = (window_start + timedelta(seconds=window) - now).total_seconds()
    raise HTTPException(
        status_code=429,
        detail=f"操作过于频繁，请约 {max(1, int(remain) + 1)} 秒后再试",
    )


async def _maybe_cleanup(db: AsyncSession) -> None:
    """概率性清理过期窗口（可被任意请求顺带触发，DELETE 幂等）。"""
    if random.random() >= _CLEANUP_PROBABILITY:
        return
    try:
        await db.execute(_CLEANUP_SQL)
        await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("限流窗口清理失败（不影响本次请求）", exc_info=True)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
