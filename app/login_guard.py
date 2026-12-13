"""登录频控 / 锁号防护（DB 持久化版，2026-08-21 第6项-③）。

设计依据：``deliverables/software-company/design-security-hardening-2026-08-08.md`` §3.1；
实现由「进程内内存 dict」升级为「PostgreSQL 持久化」——多 worker / 多实例部署共享同一份
锁状态（旧内存版只在单 worker 下有效，云部署起多进程会失效）。

实现要点
--------
- 账户级锁号：状态落在 ``users.login_fail_count`` / ``users.locked_until``（新增列）。
- 单 IP 频控：滑动窗口落在 ``ip_login_failures`` 表（每次失败插一行，查询窗口内计数）。
- 阈值参数化：``app/config.py`` 的 ``SSR_LOGIN_*`` 环境变量，默认 5 次 / 15min / 10 次每 60s。
- dummy bcrypt 哈希在**模块导入时预算一次**，用于「用户名不存在」分支计时对齐，消除
  「用户名是否存在」的计时侧信道（R1 / A-AC1）：两条失败分支都跑一次 ``verify_password``。
- ``check_login_allowed`` 必须在查库**之前**调用（对每次登录都执行相同的两条只读查询，
  不泄露「用户名是否存在」的查询时机）。
- 账户锁号失败文案统一为「用户名或密码错误」，不暴露锁号与密码错的区别；
  **IP 频控的 429 例外**——它是 IP 维度、与具体账号无关，不构成账号枚举，
  且必须让用户知道「该等一会儿」而不是「密码错了」（2026-10-28 审计 A4）。
- ``record_failure`` 内部 ``commit()``：失败记录立即持久化（其后的 401 抛出不影响锁状态）；
  ``record_success`` 清零并 ``commit()``。

并发安全（2026-10-28 审计 A1/A2）
--------------------------------
原实现是两处 **TOCTOU**：① IP 侧「先 ``count`` 后 ``insert``」——N 个并发请求都读到
0，整批放行；② 账户侧「读 ``login_fail_count`` → +1 → 写」——N 个并发失败各自读到
同一旧值，最终只 +1，5 次锁 15 分钟形同虚设。

现改为两层互斥，均为 **PostgreSQL 原生、零进程内状态**（多 worker / 多实例同样成立）：

1. **IP 维度：事务级 advisory lock**（``pg_advisory_xact_lock(hashtext('login-ip:<ip>'))``）。
   在 ``check_login_allowed`` 开头抢锁，锁一直持有到本次登录的 ``record_failure`` /
   ``record_success`` 提交为止 ⇒ 「查计数 → 校验密码 → 写失败」整段串行。
   不同 IP 的哈希不同 ⇒ 互不等待；哈希碰撞只会让两个 IP 偶发串行（无害）。
   ⚠️ 代价：同一出口 IP 的并发登录会排队（每条约一次 bcrypt，~100ms）。这是有意取舍——
   NAT 出口下排队 1 秒，换来的是频控真的能拦住撞库。
2. **账户维度：``SELECT ... FOR UPDATE``**。``record_failure`` 在锁内 +1，
   不同 IP 同时打同一账号也不会丢计数。
"""
import random
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .security import BCRYPT_ROUNDS
from . import models

# 统一文案：不暴露「锁号」与「密码错」之分（亦不与 401 文案区分）。
_REJECT_DETAIL = "用户名或密码错误"

# ------------------------- dummy bcrypt（R1 计时对齐） -------------------------
# P1-3 后 dummy 与目标轮数（BCRYPT_ROUNDS=11）对齐：部署后存量账号经「登录透明重哈希」
# 逐步收敛到 11 轮，收敛完成后两条失败分支都稳定 ~97ms，计时对齐恢复。
# ⚠️ 过渡期残留偏差：未升级的存量 12 轮账号「密码错误」分支 ~193ms vs 「用户名不存在」
#    ~97ms——泄露的仅是「该存在账号仍是旧哈希」，远弱于 R1 修复前 0 vs 193ms 的信号。
_DUMMY_PLAIN: str = "login-guard-dummy-placeholder"
_DUMMY_HASH_STR: str = bcrypt.hashpw(
    _DUMMY_PLAIN.encode(), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
).decode()


#: 事务级 advisory lock：把「同一 IP 的整次登录」串行化（见模块头「并发安全」第 1 条）。
#: ``hashtext`` 是 PG 内建函数，无需扩展；返回 int4，显式转 bigint 以匹配单参重载。
_LOCK_LOGIN_IP_SQL = text("SELECT pg_advisory_xact_lock(hashtext(:k)::bigint)")

#: 失败记录的概率清理（见 ``_maybe_cleanup``）：只在 1% 的失败上触发，避免每次登录都扫表。
_CLEANUP_PROBABILITY = 0.01
#: 清理阈值 = 频控窗口 × 该倍数（窗口外的记录对判定已无用，纯属历史噪音）。
_CLEANUP_WINDOW_MULTIPLIER = 10


async def _lock_login_ip(db: AsyncSession, ip: str) -> None:
    """抢占该 IP 的登录互斥锁（事务级，提交/回滚即释放）。

    ⚠️ 锁的生命周期**必须**覆盖到失败记录的写入为止：``login`` 端点在失败分支里调用
    :func:`record_failure`（内部 commit），成功分支调用 :func:`record_success`（内部 commit）。
    两条路径都会结束当前事务、释放锁；若将来新增「既不成功也不失败」的分支，
    必须在其中显式 ``commit``/``rollback``，否则锁会一直持有到 session 关闭。
    """
    await db.execute(_LOCK_LOGIN_IP_SQL, {"k": f"login-ip:{ip}"})


async def _get_user(db: AsyncSession, username: str, *, for_update: bool = False):
    """按用户名取用户行；``for_update=True`` 时加行锁（账户失败计数用）。"""
    stmt = select(models.User).where(models.User.username == username)
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def check_login_allowed(db: AsyncSession, ip: str, username: str) -> None:
    """登录前置检查。

    超限抛 ``HTTPException``：IP 频控 ``429``（带可读等待提示）；账户锁号 ``401``
    （与「不存在/密码错误」统一，避免账号枚举）。

    ⚠️ **第一句就抢 IP 锁**：这一步同时承担两件事 —— 互斥（见模块头）与「读计数前先
    排到他后面」。若移到查库之后，TOCTOU 又回来了。
    """
    await _lock_login_ip(db, ip)

    now = datetime.now(timezone.utc)

    # 1) 账户锁号判定（先于 IP，避免无谓记录；两者文案一致，顺序无泄露差异）
    user = await _get_user(db, username)
    if user is not None and user.locked_until and user.locked_until > now:
        raise HTTPException(status_code=401, detail=_REJECT_DETAIL)

    # 2) 单 IP 滑动窗口频控（ip_login_failures 表计数）
    since = now - timedelta(seconds=settings.login_ip_window_seconds)
    cnt = (
        await db.scalar(
            select(func.count()).select_from(models.IpLoginFailure).where(
                models.IpLoginFailure.ip == ip,
                models.IpLoginFailure.failed_at >= since,
            )
        )
    ) or 0
    if cnt >= settings.login_max_attempts_per_ip:
        # ⚠️ 刻意**不**复用 _REJECT_DETAIL：这句是 IP 维度、不泄露任何账号信息，
        #    而「用户名或密码错误」会让用户继续重试，把窗口越拖越长（审计 A4）。
        raise HTTPException(
            status_code=429,
            detail=(
                f"登录尝试过于频繁，请约 {int(settings.login_ip_window_seconds)} 秒后再试。"
                f"若为多人共用一个网络出口，请稍候或错开登录时间。"
            ),
        )


async def _maybe_cleanup(db: AsyncSession, now: datetime) -> None:
    """概率性清理过期失败记录（审计 A8：此前只增不删）。

    判据 = 早于「频控窗口 × 10」的记录，对任何判定都不再有贡献。
    ⚠️ 用概率而非每次：这是一次全表条件删除（``failed_at`` 无独立索引），
    每次登录都做会白白增加写放大。1% 的频率在万级表上足够把体量压住；
    若将来失败量级上来，应改为独立定时任务 + ``failed_at`` 索引，而不是调高概率。
    """
    if random.random() >= _CLEANUP_PROBABILITY:
        return
    cutoff = now - timedelta(
        seconds=settings.login_ip_window_seconds * _CLEANUP_WINDOW_MULTIPLIER
    )
    await db.execute(
        delete(models.IpLoginFailure).where(models.IpLoginFailure.failed_at < cutoff)
    )


async def record_failure(db: AsyncSession, ip: str, username: str) -> None:
    """记录一次失败：IP 窗口插一行；账户失败计数 +1，达阈值置 locked_until。

    失败记录立即 ``commit()``（随后端点抛 401，不影响已持久化的锁状态）。

    ⚠️ 账户行用 ``FOR UPDATE`` 读取（审计 A1）：不同 IP 同时打同一账号时，
    没有这把锁就会丢计数，锁号永远不触发。
    """
    now = datetime.now(timezone.utc)
    db.add(models.IpLoginFailure(ip=ip, failed_at=now))
    user = await _get_user(db, username, for_update=True)
    if user is not None:
        user.login_fail_count = (user.login_fail_count or 0) + 1
        if user.login_fail_count >= settings.login_max_fails_per_account:
            user.locked_until = now + timedelta(seconds=settings.login_lock_seconds)
    await _maybe_cleanup(db, now)
    await db.commit()


async def record_success(db: AsyncSession, username: str) -> None:
    """登录成功：清零该账户失败计数与锁定期。"""
    user = await _get_user(db, username, for_update=True)
    if user is not None:
        user.login_fail_count = 0
        user.locked_until = None
        await db.commit()
