"""认证、用户与权限管理接口（用户直连权限，已无角色中间层）。

路由分布
--------
- ``/auth``       登录、当前用户、本人改密、媒体令牌换新
- ``/users``      用户 CRUD 与管理员重置密码（全部要求 ``user:manage``）
- ``/permissions`` 权限码字典（仅要求已登录，供前端渲染勾选矩阵）

关键约定
--------
1. **写权限一律走 ``normalize_permissions()``**：去重 + 白名单校验 + 字典序，
   与迁移 SQL 的 ``jsonb_agg(DISTINCT x ORDER BY x)`` 同口径。非法码统一 400。
   ⚠️ 2026-09-26 起它**还会**校验「模块准入 ↔ 模块内权限」的组合自洽（R-0141）：
   出现某模块的层-2 码就必须同时带该模块的准入码，否则 400。前端已同向（未准入即禁用勾选），
   所以这条只在**绕过前端**写入时才可能被撞到 —— 撞到就该**拒绝**，不要改成静默收敛
   （静默收敛会把"调用方以为授了"与"实际没授"变成新的不一致）。
2. **JSONB 列必须整体重新赋值**（``user.permissions = [...]``）：原地 append/remove
   不会被 SQLAlchemy 标脏，commit 后静默丢更新。
3. **最后管理员保护**：删除 / 停用 / 摘掉 ``user:manage`` 之前，必须确认系统里
   还剩至少一个「启用且含 user:manage」的**其他**用户，否则 400 拒绝 ——
   防止管理员把自己锁在系统外面（此时只能改库才能救回来）。
4. **任何返回体都不含口令**：统一用 ``schemas.UserRead.model_validate(user)``，
   它只读取声明过的字段，``hashed_password`` 结构上无法泄漏。
"""
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..config import settings
from ..deps import get_current_user
from .. import login_guard, security
from ..security import (
    verify_password, create_access_token, create_media_token, create_mcp_token,
    hash_password, password_needs_rehash,
)
from .. import models, schemas
from ..permissions import (
    ADMIN_CODE,
    MCP_PLAINTEXT_CODE,
    MODULE_SCOPE,
    PERMISSION_CATALOG,
    PROTECTED_ADMIN_USERNAME,
    normalize_permissions,
    require_permission,
)

router = APIRouter(prefix="/auth", tags=["认证"])

# admin 账号是系统内置超级管理员（seed 创建、JWT fail-closed 直通 sub=admin）。
# 其权限为系统关键、整体不可编辑，仅允许重置密码与启停（启停受最后管理员保护）。
# 任何用户（含管理员）直接调 API 改 admin 的 permissions 都会被拒绝，避免绕过前端 UI。
# ⚠️ 常量本体在 `app/permissions.py`（2026-12-06）：lifespan 的启动审计也要用，
#    留在本文件会让基础设施层反向依赖路由层。

#: 「最后管理员」守卫的跨请求互斥键（任意固定值，须在 bigint 范围内）。
#: ⚠️ 只用于用户管理写路径，与登录的 IP advisory lock 是不同键空间，不会互相阻塞。
_ADMIN_GUARD_LOCK_KEY = 5_352_848_264_001


async def _lock_admin_guard(db: AsyncSession) -> None:
    """把「数一数还剩几个管理员 → 改」整段串行化（事务级锁，commit/rollback 即释放）。

    🔴 2026-10-28 并发审计 B3：``_guard_last_admin`` 是「先 ``count`` 再改」的典型 TOCTOU。
    两个管理员**同时互相降权**时，各自都看到「另外还有一个在岗管理员」，双双通过校验，
    最终系统剩 0 名管理员 —— 此时只能改数据库才能恢复。

    锁的粒度刻意取「全局一把」而非按用户：本操作是低频管理动作，全局串行零成本，
    换来的是「永远不可能出现两个降权同时通过校验」这一简单不变量。
    """
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADMIN_GUARD_LOCK_KEY}
    )


# ------------------------- 内部工具 -------------------------
async def _count_other_active_admins(db: AsyncSession, exclude_user_id: int) -> int:
    """统计「除 exclude_user_id 之外」仍然启用且拥有 ADMIN_CODE 的用户数。

    ``models.User.permissions.contains([...])`` 在 PG 上编译为 JSONB 的 ``@>``
    包含操作符，判断由数据库完成，无需把全部用户拉进内存。

    Args:
        db: 数据库会话。
        exclude_user_id: 被排除的用户 id（即本次要删除/停用/降权的那个）。

    Returns:
        其余在岗管理员数量。为 0 意味着本次操作会让系统失去最后一名管理员。
    """
    stmt = (
        select(func.count())
        .select_from(models.User)
        .where(
            models.User.id != exclude_user_id,
            models.User.is_active.is_(True),
            models.User.permissions.contains([ADMIN_CODE]),
        )
    )
    return int((await db.execute(stmt)).scalar_one())


async def _guard_last_admin(db: AsyncSession, user: models.User, action: str) -> None:
    """若 user 是最后一名在岗管理员，则拒绝会使其失去管理能力的操作。

    Args:
        db: 数据库会话。
        user: 即将被操作的用户（**操作前**的状态）。
        action: 中文动作名，用于拼装错误提示，如 "删除" / "停用" / "移除管理员权限"。

    Raises:
        HTTPException: 400，当 user 当前是管理员且系统中已无其他在岗管理员。
    """
    if ADMIN_CODE not in (user.permissions or []) or not user.is_active:
        # 本来就不是「在岗管理员」，操作它不会减少管理员数量。
        return
    if await _count_other_active_admins(db, user.id) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不能{action}：{user.username} 是系统最后一名启用的管理员，"
                   f"请先为其他账号勾选「用户与权限管理」权限。",
        )


def _audit_user_admin(
    db: AsyncSession,
    *,
    actor_id: int,
    action: str,
    target_username: str,
    target_user_id: Optional[int] = None,
    detail: Optional[dict] = None,
) -> models.UserAdminAudit:
    """写一条用户管理审计（审计 P2-#2）：只 ``add``，**不 commit**。

    事务边界一律交给调用方 —— 与 ``contract_acl_service.write_audit`` 同一约定。
    这样「操作失败即无审计」天然成立：业务变更与审计行同生共死，不会出现
    「审计说有、实际没做」或反之的漂移。

    Args:
        db: 数据库会话。
        actor_id: 操作人（持 ``user:manage`` 的管理员）的 user id。
        action: 五选一，取值受 ``ck_user_admin_audit_action`` 约束：
            create_user / update_user / reset_password / issue_mcp_token / delete_user。
        target_username: 被操作账号的用户名**快照**。删号会把 ``target_user_id``
            置空（FK 为 SET NULL），届时只有它还能回答「当年删的是谁」。
        target_user_id: 被操作账号 id。**删号场景传 None**（见下）。
        detail: 变更摘要 JSONB。⚠️ **绝不放密码明文或哈希**。

    ⚠️ 删号时传 ``target_user_id=None`` 而不是先写 id 再让 DB 置空：同一事务里
    「INSERT 审计行（带 FK）→ DELETE 用户行触发 SET NULL」依赖 SQLAlchemy flush
    内部的语句排序（saves 先于 deletes）才成立，属隐式依赖；直接写 None 语义等价
    （该账号即将不存在）且顺序无关，省掉一个只在特定 flush 顺序下才正确的陷阱。
    """
    rec = models.UserAdminAudit(
        actor_id=actor_id,
        target_user_id=target_user_id,
        target_username=target_username,
        action=action,
        detail=detail,
    )
    db.add(rec)
    return rec


# ------------------------- 认证 -------------------------
@router.post("/login", response_model=schemas.Token, summary="登录获取令牌")
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    client_ip = request.client.host if request.client else "unknown"
    # 1) 频控 + 锁号前置检查（先于查库，避免泄露「用户名是否存在」的查询时机）
    await login_guard.check_login_allowed(db, client_ip, form_data.username)

    # 2) 查用户
    user = (
        await db.execute(select(models.User).where(models.User.username == form_data.username))
    ).scalar_one_or_none()

    # 3) 两条失败分支各跑一次 verify_password，计时对齐（R1 / A-AC1，消除计时侧信道）。
    #    v2.6 S7（评审 §1.2 性能卡顿）：bcrypt rounds=12 ~193ms 同步阻塞事件循环，期间其他
    #    请求/响应全部排队等待。包 run_in_threadpool 让出事件循环，193ms 期间 FastAPI 仍可
    #    处理其他连接（静态资源 / API / SSE 等）。两分支都用同一线程池，计时对齐不变。
    if user is None:
        # 不存在的用户名：跑一次 dummy bcrypt，与「存在但密码错」分支耗时一致
        await run_in_threadpool(
            security.verify_password, login_guard._DUMMY_PLAIN, login_guard._DUMMY_HASH_STR
        )
        await login_guard.record_failure(db, client_ip, form_data.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    if not await run_in_threadpool(verify_password, form_data.password, user.hashed_password):
        await login_guard.record_failure(db, client_ip, form_data.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    # 4) 成功：清零该账户失败计数与锁定期
    await login_guard.record_success(db, form_data.username)

    if not user.is_active:
        # P2：统一 401（与「不存在/密码错误」一致），避免状态码差异暴露账号状态
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    # 4.1) R-0146 A1：留痕「最近一次成功登录」。⚠️ **必须先取旧值再覆盖** —— 响应里要返回的是
    #      **本次之前**那一次（前端据此提示「上次登录：X · IP」，那才是能暴露盗用的信息）。
    #      放在 is_active 检查**之后**：未启用的账号不该被留痕。
    prev_login_at = user.last_login_at
    prev_login_ip = user.last_login_ip
    user.last_login_at = datetime.now(timezone.utc)
    user.last_login_ip = client_ip
    await db.commit()

    # 4.5) P1-3（perf_login 评审）透明重哈希：存量 12 轮哈希在首次成功登录时规整到当前
    #    BCRYPT_ROUNDS，此后该账号每次登录 ~193ms → ~97ms。仅在验证通过 + 账号启用后执行
    #    （明文在手、不会给失败分支增耗，无计时侧信道）；不改 token_version——重哈希不是
    #    改密，不应踢掉已登录会话。失败不阻断登录（下次登录再试）。
    # 🔴 这两个值必须在下面那个 rollback **之前**取：`rollback()` 会过期实例，
    #    之后再读 `user.id` / `user.token_version` 会触发同步懒加载 ⇒ MissingGreenlet ⇒
    #    登录 500（与 delete_user 同一族，2026-11-13 一并修）。重哈希不改 token_version，
    #    所以提前取不会读到旧值。
    _uid, _tv = user.id, user.token_version
    if password_needs_rehash(user.hashed_password):
        try:
            user.hashed_password = await run_in_threadpool(
                hash_password, form_data.password
            )
            await db.commit()
        except Exception:  # pragma: no cover - 重哈希失败不影响本次登录结果
            await db.rollback()

    # 令牌里带上当前 token_version：改密 / 重置密码会把该值 +1，届时本次签发的令牌自动失效。
    # 方案 B：同时签发一枚媒体专用令牌（scope=media、5 分钟），供前端 <img>/<a>
    # 直连的媒体端点（/uploads、/api/qr/*）经 ?token= 使用——主令牌从此不进 URL。
    #
    # 🔴 `_uid` / `_tv` 已在进入重哈希分支**之前**取好（见上），这里直接用。
    return {
        "access_token": create_access_token(_uid, _tv),
        "token_type": "bearer",
        "media_token": create_media_token(_uid, _tv),
        "media_expires_in": settings.media_token_expire_minutes * 60,
        # R-0146 A1：「上次登录」（本次之前那一次；首次登录为 None）。见上方 4.1) 的取值时机说明。
        "prev_login_at": prev_login_at,
        "prev_login_ip": prev_login_ip,
    }


@router.post("/media-token", response_model=schemas.MediaTokenOut,
             summary="换新媒体令牌（主令牌鉴权，前端静默续期用）")
async def renew_media_token(user: models.User = Depends(get_current_user)):
    """用主令牌换取一枚新的媒体专用令牌（scope=media、5 分钟）。

    前端 ``<img>/<a>`` 直连媒体端点用的 ``?token=`` 媒体令牌有效期短（默认 5 分钟），
    过期前由前端携带**主令牌**静默调用本端点换新。媒体令牌自身无法调用本端点
    （``get_current_user`` 对 scope=media 一律 403），杜绝用低价值令牌自我续期。
    """
    return {
        "media_token": create_media_token(user.id, user.token_version),
        "media_expires_in": settings.media_token_expire_minutes * 60,
    }


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="服务端登出（作废该账号全部已签发令牌）",
)
async def logout(
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """服务端登出：``token_version += 1``，使该账号**所有设备**的既有令牌立即失效。

    审计 P2-#1：此前前端 ``logout()`` 只清本地 ``A.token`` —— JWT 是无状态的，
    服务端**不以任何方式知晓**用户已登出，那枚令牌在有效期内（默认 480 分钟）依旧
    可被使用：共享电脑上「退出」后下一位使用者、或被复制的令牌，都还能继续访问。
    本端点让「退出」真正具备服务端语义。

    ## 语义：全端下线（非单端）
    复用 ``users.token_version``（迁移已有列，**零 schema 变更 / 零迁移**）——
    它没有「设备/会话」维度，比对是「令牌 ver vs 库内 ver」，因此 +1 会一次性作废
    该账号**全部**会话（含手机端小程序、其他浏览器标签）。这是本项目的**刻意取舍**：
    零迁移即可上线，且「怀疑账号被盗」时全端下线正是想要的效果；代价是无法只登出
    某一台设备。若将来需要单端登出，需另建 sessions 表（本项不在 P2 范围）。

    ## 与相邻机制的边界（勿混淆）
    - ``/auth/change-password``：改密 + ``token_version += 1`` + ``mcp_token_version += 1``。
      即**改密会连带作废 MCP 令牌**。
    - 本端点：**只 +1 ``token_version``，不动 ``mcp_token_version``**。MCP 令牌是管理员
      显式签发给外部 Agent 的长期服务凭据（默认 90 天，有自己的重置入口
      ``POST /users/{id}/mcp-token``），网页端点一次「退出」不应让定时跑的检索集成
      突然拿不到资料库。要作废 MCP 令牌请走重置入口或改密。
    - 本条令牌自身随即失效——这是预期行为（前端先调本端点、再清本地态），
      客户端本就要丢弃该令牌；不做「登出后仍可用」的特殊豁免。

    ## 幂等性
    对已失效令牌调用会先被 ``get_current_user`` 以 401 拦下（版本比对不过），
    前端捕获后仍照常清本地态，故用户侧不会卡住。重复调用不会累积副作用
    （只影响版本号单调递增，无其他写入）。
    """
    user.token_version = int(user.token_version or 0) + 1
    await db.commit()


@router.get("/me", response_model=schemas.UserRead, summary="当前用户信息")
async def me(user: models.User = Depends(get_current_user)):
    """返回当前登录用户（含 permissions 数组，前端据此控制菜单与按钮显隐）。

    权限不进 JWT：每次请求都现读 users 行，管理员改权后对方**下一个请求即生效**。
    """
    return schemas.UserRead.model_validate(user)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT, summary="本人修改密码")
async def change_password(
    payload: schemas.PasswordChangeIn,
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """当前登录用户修改自己的密码，必须校验原密码。

    仅要求「已登录」，不要求 ``user:manage`` —— 任何账号都该能改自己的密码。

    ⚠️ 改密后必须让**旧令牌立即失效**：JWT 无状态，只换 hashed_password 不影响已签发的
       令牌，密码泄露后受害者改密，攻击者手里的旧令牌仍可用到过期（默认 480 分钟），
       改密形同虚设。故此处同步 ``token_version += 1``，deps 侧比对不上即返回 401。
       副作用是本人**当前这条会话的令牌也会作废**，需要重新登录——这是预期行为
       （与主流系统一致），前端收到 401 后走统一的跳登录页逻辑。
    """
    # v2.6 S7 收尾（评审 P1-4 残留）：bcrypt 是同步 CPU 密集调用（rounds=11 ≈ 97ms），
    # 在 async 端点内直接调用会阻塞整个事件循环——与 /auth/login 同型。此端点虽低频，
    # 但改密/建号/重置密码同样不该在全进程范围内制造 ~100ms 停顿（尤其重置密码常发生在
    # 事故处理期，最不需要雪上加霜）。统一 run_in_threadpool，语义与耗时完全等价。
    if not await run_in_threadpool(verify_password, payload.old_password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="原密码不正确")
    user.hashed_password = await run_in_threadpool(hash_password, payload.new_password)
    user.token_version = int(user.token_version or 0) + 1
    # D-20 安全联动：改密/重置密码同时作废该账号全部 MCP 令牌（旧 MCP 凭据不可继续用）
    user.mcp_token_version = int(user.mcp_token_version or 0) + 1
    await db.commit()


# ------------------------- 权限字典 -------------------------
# 独立 router：路径是根级 /permissions，且只要求登录（不要求 user:manage）——
# 普通用户的「我的权限」页面也要能把权限码翻译成中文标签。
permission_router = APIRouter(tags=["用户管理"])


@permission_router.get(
    "/permissions",
    response_model=List[schemas.PermissionCatalogItem],
    summary="权限码字典（前端勾选矩阵数据源）",
    dependencies=[Depends(get_current_user)],
)
async def list_permission_catalog():
    """返回全部可用权限码（code / 中文标签 / 分组），纯常量不查库。

    顺序 = ``permissions._CATALOG`` 的声明顺序（业务模块顺序，非字典序），
    前端可直接按 group 分段渲染。**前端禁止硬编码权限码，一律从此接口拉取。**
    """
    return PERMISSION_CATALOG


@permission_router.get(
    "/permissions/modules",
    response_model=Dict[str, Dict[str, List[str]]],
    summary="模块访问码 → 该模块的实际闸门与所属分组（用户管理页准入表的数据源）",
    dependencies=[Depends(get_current_user)],
)
async def list_module_scope():
    """返回 ``{module 码: {"gates": [...], "groups": [...]}}``，纯常量不查库。

    ⚠️ 为什么要下发而不是让前端写死：``module:*`` 在后端**零校验**（只是导航开关），
    「给了入口、没给读权限」是能配出来的组合 —— 前端要靠它**如实展示**该模块
    「缺了哪个码就会是空页面」，并双向提醒。真源是各端点上的 ``require_permission(...)``，
    本表是它的派生镜像（见 ``app/permissions.py::MODULE_SCOPE``）。
    """
    return {m: {"gates": list(v["gates"]), "groups": list(v["groups"])}
            for m, v in MODULE_SCOPE.items()}


# ------------------------- 用户管理 -------------------------
user_router = APIRouter(prefix="/users", tags=["用户管理"])


@user_router.get(
    "",
    response_model=List[schemas.UserRead],
    summary="用户列表",
    dependencies=[Depends(require_permission(ADMIN_CODE))],
)
async def list_users(db: AsyncSession = Depends(get_db)):
    """按 id 升序返回全部用户（含各自的 permissions 数组）。"""
    users = (await db.execute(select(models.User).order_by(models.User.id))).scalars().all()
    return [schemas.UserRead.model_validate(u) for u in users]


@user_router.post(
    "",
    response_model=schemas.UserRead,
    # 刻意沿用 200（而非 REST 更规范的 201）：本次改造只做「去角色化」，
    # 不顺手改动既有 HTTP 契约，避免 QA 探针 / 前端 / 测试出现无关回归。
    summary="新建用户",
)
async def create_user(
    payload: schemas.UserCreate,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """新建用户并直接写入权限数组。

    权限码经 ``normalize_permissions`` 白名单校验，非法码返回 400 并列出全部非法项。
    审计 P2-#2：建号落 ``user_admin_audit``（``action=create_user``）——「谁在何时造了
    一个有这些权限的账号」是管理动作追溯链的起点，**绝不能**有账号无建档记录。
    """
    username = payload.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    if await db.scalar(select(models.User).where(models.User.username == username)):
        raise HTTPException(status_code=400, detail="用户名已存在")

    user = models.User(
        username=username,
        full_name=payload.full_name,
        email=payload.email,
        # bcrypt 同步 ~97ms：移出事件循环（同 P1-4；建号后要立刻回列表，不值得阻塞全局）
        hashed_password=await run_in_threadpool(hash_password, payload.password),
        permissions=normalize_permissions(payload.permissions),
        is_active=payload.is_active,
    )
    db.add(user)
    try:
        # 先 flush 取到自增 id —— 审计行要引用它；与业务行同一事务，失败一起回滚。
        await db.flush()
        # 审计只记「权限集 / 启用态 / 资料」，**不记密码**（明文与哈希都不落）。
        _audit_user_admin(
            db,
            actor_id=operator.id,
            action="create_user",
            target_user_id=user.id,
            target_username=user.username,
            detail={
                "permissions": list(user.permissions or []),
                "is_active": bool(user.is_active),
                "full_name": user.full_name,
                "email": user.email,
            },
        )
        await db.commit()
    except IntegrityError:
        # 并发下两个请求抢同一个用户名，唯一索引兜底。必须先回滚再返回，
        # 否则会话残留失败事务，同一请求后续任何查询都会抛 PendingRollbackError。
        await db.rollback()
        raise HTTPException(status_code=400, detail="用户名已存在")
    await db.refresh(user)
    return schemas.UserRead.model_validate(user)


@user_router.patch(
    "/{user_id}",
    response_model=schemas.UserRead,
    summary="编辑用户（资料 / 权限 / 启停）",
)
async def update_user(
    user_id: int,
    payload: schemas.UserUpdate,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """更新用户资料、权限数组或启用状态（PATCH 语义：不传的字段不动）。

    ⚠️ permissions 是**整体替换**而非增量合并；传 [] 即清空该用户全部权限。
    ⚠️ 触发「降权 / 停用最后一名管理员」时返回 400 拒绝。
    审计 P2-#2：落 ``action=update_user``，并记录 **before/after 快照** ——
    只记「改成了什么」而不记「原来是什么」的审计，在追查「谁把权限降下来的」时
        答不上关键一问，等于白记。
    """
    # 并发审计 B3：先抢「最后管理员」全局锁，再读目标行 —— 读取必须发生在锁内，
    # 否则 _guard_last_admin 的计数仍然基于旧快照。
    await _lock_admin_guard(db)
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")

    data = payload.model_dump(exclude_unset=True)

    # 🔴 审计 P0-2（2026-10-03）：`is_active` 显式传 `null` 必须**拒绝**，不能让它走到 `bool(None)`。
    #
    # 缺陷机理：`UserUpdate.is_active` 是 `Optional[bool]`，而 Pydantic 的 `min_length` 之类的
    # 约束**不拦 None** ⇒ `{"is_active": null}` 合法通过校验；`exclude_unset=True` 又会把
    # **显式传的 null** 放进 `data`（"未传" 与 "传 null" 在 dump 后的区别仅此一处）⇒
    #   - 守卫判据 `data.get("is_active") is False` 对 None **不成立** ⇒ 最后管理员守卫被跳过；
    #   - 落库时 `user.is_active = bool(data["is_active"])` ⇒ `bool(None)` = **False** ⇒ 账号被停用。
    # 两者叠加 ⇒ **可把系统最后一名管理员停用，只能改库恢复**。
    #
    # 为什么不能"顺手把 null 当 False"：PATCH 语义下 null 的自然含义是「不改」，
    # 而 `bool(None)=False` 是"停用" —— 语义完全相反，静默 coerce 会制造新的数据损坏。
    # 正确做法是**显式 400**，让调用方知道自己传了非法值。
    #
    # 📌 同类字段 `email`（`Mapped[Optional[str]]`）刻意保留 null 语义（清空邮箱），
    #    不适用本守卫 —— 只有 bool 字段有「null 被 coerce 成 False」这个陷阱。
    if data.get("is_active", ...) is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="is_active 不接受 null（启用传 true、停用传 false；不修改请不要传该字段）",
        )

    # admin 账号权限为系统内置、整体不可编辑（防止绕过前端 UI 直接调 API 改权/降权）。
    # 注意：即便只传 [] 清空也一并拒绝 —— admin 必须始终保留其管理员权限。
    if user.username == PROTECTED_ADMIN_USERNAME and "permissions" in data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="admin 账号权限为系统内置，不可编辑（仅可重置密码 / 启停）",
        )

    # 先做最后管理员保护，再落任何字段 —— 避免「改了一半又抛错」。
    if "permissions" in data:
        new_perms = normalize_permissions(data["permissions"])
        still_active = data.get("is_active", user.is_active)
        if ADMIN_CODE not in new_perms or not still_active:
            await _guard_last_admin(db, user, "移除该账号的管理员权限")
    # ⚠️ 判据必须是 `not data["is_active"]` 而非 `data.get(...) is False`：
    #    两者对 `False` 等价，但只有前者对「值缺失」与「值 falsy」的区分是显式的
    #    （上方的 null 守卫已保证这里的值只能是真正的 bool）。
    if "is_active" in data and not data["is_active"]:
        await _guard_last_admin(db, user, "停用该账号")

    # 审计快照的「改动前」值必须在下面 setattr 之前取（否则读到的是已改过的值）。
    before = {
        k: (list(user.permissions or []) if k == "permissions" else getattr(user, k))
        for k in ("full_name", "email", "is_active", "permissions")
        if k in data
    }

    if "full_name" in data:
        user.full_name = data["full_name"] or ""
    if "email" in data:
        user.email = data["email"]
    if "is_active" in data:
        user.is_active = bool(data["is_active"])
    if "permissions" in data:
        # 整体重新赋值：JSONB 非 Mutable 类型，原地改动不会被标脏。
        # ⚠️ 复用上面算过的 ``new_perms``（同一份输入），别再调一次 ——
        #    ``normalize_permissions`` 现在带两道校验（白名单 + 模块准入自洽，R-0141），重复调用是白跑一遍。
        user.permissions = new_perms

    after = {
        k: (list(user.permissions or []) if k == "permissions" else getattr(user, k))
        for k in before
    }
    # R-0146 B1/B2：管理员码的「授予 / 移除」单独打标，供审计页**精确筛出提权动作**。
    # ⚠️ 刻意**不阻断** —— 管理员本就有此职权（那是权限模型的一部分），缺的从来不是"拦住"，
    #    而是"看得见"。前端保存时另有二次确认（B1 的人机侧），两者配合。
    escalation = None
    if "permissions" in before:
        had_admin = ADMIN_CODE in (before["permissions"] or [])
        has_admin = ADMIN_CODE in (after["permissions"] or [])
        if has_admin and not had_admin:
            escalation = "grant_admin"
        elif had_admin and not has_admin:
            escalation = "revoke_admin"
    _audit_user_admin(
        db,
        actor_id=operator.id,
        action="update_user",
        target_user_id=user.id,
        target_username=user.username,
        detail={
            "changed": sorted(before.keys()),
            "before": before,
            "after": after,
            # 只在真的是提权/降权时才写这个键（否则审计页按它筛选会把无关行也带出来）
            **({"escalation": escalation} if escalation else {}),
        },
    )

    await db.commit()
    await db.refresh(user)
    return schemas.UserRead.model_validate(user)


@user_router.post(
    "/{user_id}/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="管理员重置他人密码",
)
async def reset_password(
    user_id: int,
    payload: schemas.PasswordResetIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """管理员直接把目标用户的密码改成新值（不需要原密码）。

    刻意与 PATCH /users/{id} 分离：密码不混在普通资料更新里，避免误改。

    ⚠️ 与本人改密同理，同步 ``token_version += 1`` 强制目标账号全部旧令牌作废。
       这里尤其关键：管理员重置密码的典型场景就是「该账号疑似被盗」，若不作废旧令牌，
       攻击者的会话会原封不动地继续存活到过期，重置密码根本挡不住人。

    审计 P2-#2：落 ``action=reset_password``。这是**权限最高**的管理动作（等价于
    接管目标账号），必须留痕；``detail`` 只记「已作废旧会话」，**绝不记密码内容**。
    """
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    # bcrypt 同步 ~97ms：移出事件循环（同 P1-4）
    user.hashed_password = await run_in_threadpool(hash_password, payload.new_password)
    user.token_version = int(user.token_version or 0) + 1
    # D-20 安全联动：改密/重置密码同时作废该账号全部 MCP 令牌（旧 MCP 凭据不可继续用）
    user.mcp_token_version = int(user.mcp_token_version or 0) + 1
    _audit_user_admin(
        db,
        actor_id=operator.id,
        action="reset_password",
        target_user_id=user.id,
        target_username=user.username,
        # ⚠️ 不含任何密码材料：只证明「该账号全部旧会话/MCP 令牌已被作废」
        detail={"revoked_sessions": True, "revoked_mcp_tokens": True},
    )
    await db.commit()


@user_router.post(
    "/{user_id}/mcp-token",
    response_model=schemas.McpTokenOut,
    summary="签发/重置 MCP 只读服务令牌",
)
async def issue_mcp_token(
    user_id: int,
    payload: schemas.McpTokenIssueIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """为指定账号签发一枚 MCP 只读服务令牌（scope=mcp_kb:read，供外部 Agent 检索资料库）。

    「签发」与「重置」二合一（D-20，2026-09-06 bugfix）：每次调用都会
    ``mcp_token_version += 1`` 使该账号**此前签发的全部 MCP 令牌**立即作废，再按当前
    有效期签一枚新的——旧令牌不可延长（JWT exp 签发即锁定）。

    ⚠️ 只 +1 ``mcp_token_version``（独立版本列，迁移 0036），**不碰** ``token_version``：
    MCP 令牌是低敏只读凭据，重置它不应影响该账号的主/媒体会话（修复「给当前登录账号
    签发 MCP 导致自己被登出」）；安全联动见改密/重置密码（两者同时 +1）。

    令牌只返回一次，服务端不存明文；后续经「首页 → 用户管理 → 权限」管理该账号权限即可
    控制 Agent 可见范围（标签级 ACL + 合同 ACL 随账号权限走）。
    """
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    # 停用账号不可签发（无意义——令牌校验依赖 is_active）
    if not user.is_active:
        raise HTTPException(status_code=400, detail="该账号已停用，无法签发 MCP 服务令牌")
    user.mcp_token_version = int(user.mcp_token_version or 0) + 1
    expires_days = payload.expires_days or settings.mcp_token_expire_days
    mcp_token = create_mcp_token(user.id, user.mcp_token_version, expires_days=expires_days)
    _audit_user_admin(
        db,
        actor_id=operator.id,
        action="issue_mcp_token",
        target_user_id=user.id,
        target_username=user.username,
        # ⚠️ 只记有效期与版本号，**不记令牌原文**（令牌只该在响应里出现一次）
        detail={"expires_days": expires_days, "mcp_token_version": user.mcp_token_version},
    )
    await db.commit()
    return schemas.McpTokenOut(mcp_token=mcp_token, expires_days=expires_days)


@user_router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除用户",
)
async def delete_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """删除用户。

    三重保护：
    1. 不能删除当前登录账号（删完自己令牌立刻失效，纯属误操作）。
    2. 不能删掉最后一名在岗管理员。
    3. 该用户已产生业务数据（合同 created_by / 调整记录 adjusted_by 等外键引用）时，
       DB 抛 IntegrityError -> 回滚 -> 400，引导改用「停用」。

    审计 P2-#2：落 ``action=delete_user``，并**快照**被删账号的资料/权限/启用态 ——
    行删掉后这些值再也查不到，不写进 ``detail`` 就等于彻底丢失。
    ``target_user_id`` 传 None（该账号即将不存在）；本表历史行上的 id 会被
    ``ON DELETE SET NULL`` 一并置空，靠 ``target_username`` 快照保持可追溯。
    """
    # 并发审计 B3：同 update_user —— 计数与删除必须在同一把锁内。
    await _lock_admin_guard(db)
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if user.id == operator.id:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号，请改用其他管理员账号操作")

    await _guard_last_admin(db, user, "删除该账号")

    # 快照必须在 delete 之前取（delete 后属性即不可靠）。
    _audit_user_admin(
        db,
        actor_id=operator.id,
        action="delete_user",
        target_user_id=None,  # 见 docstring：账号即将消失，不引用其 id
        target_username=user.username,
        detail={
            "full_name": user.full_name,
            "email": user.email,
            "permissions": list(user.permissions or []),
            "is_active": bool(user.is_active),
        },
    )

    # 🔴 f-string 里的用户名必须**先取出来**：`rollback()` 会让 ORM 实例过期，
    #    之后再读 `user.username` 会触发同步懒加载 ⇒ MissingGreenlet ⇒ 500。
    #    （2026-11-13 实测：该账号有 contract_permission_audit 外键行时，
    #      本应返回 400「请改为停用」，实际返回 500。）
    _username = user.username

    await db.delete(user)
    try:
        await db.commit()
    except IntegrityError:
        # 必须先 rollback：失败事务未回滚时，会话上任何后续语句都会抛 PendingRollbackError。
        # 注意：回滚同时丢弃上面那条审计行 —— 这正是想要的语义（删号没成功就没有删号记录）。
        await db.rollback()
        raise HTTPException(
            status_code=400,
            detail=f"不能删除 {_username}：该账号已产生业务数据（合同/单据/数量调整等），"
                   f"删除会破坏操作追溯。请改为「停用」该账号。",
        )


@user_router.put(
    "/{user_id}/mcp-plaintext",
    response_model=schemas.UserRead,
    summary="开关某账号 MCP 令牌的明文读取",
)
async def set_mcp_plaintext(
    user_id: int,
    payload: schemas.McpPlaintextIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission(ADMIN_CODE)),
):
    """设置该账号的 MCP 令牌**能否读到明文**（默认关 ⇒ 只供脱敏内容）。

    ⚠️ **这只是双重判定的一半**：开启前目标账号必须已被授予权限码 ``mcp:plaintext``
    （在「首页 → 用户管理 → 权限」中勾选）。未授予时本端点直接 **400** 并说明原因 ——
    否则会出现「开关显示已开、实际读不到明文」的**静默无效**
    （`app/mcp/auth.py::plaintext_allowed` 要求「有权限码 **且** 开关开」）。

    ⚠️ **即时生效、不需要重签令牌**：判定在每次 MCP 调用时读 DB，
    所以手上那枚令牌字符串一个字符都不变也能立刻切换 ——
    这正是把标志存 DB 而非写进 JWT claims（无状态、改不了）的目的。

    ⚠️ 关闭开关**立即**让该账号的 MCP 回到脱敏模式（收回授权不必等令牌过期）。

    ⚠️ 账号被**停用**时 MCP 令牌本就整体失效（`is_active` 在鉴权时校验），无需在此联动。
    """
    user = await db.get(models.User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if payload.allow and MCP_PLAINTEXT_CODE not in set(user.permissions or []):
        raise HTTPException(
            status_code=400,
            detail=("该账号尚未获得「MCP 令牌读取明文」权限，此时打开开关不会生效。"
                    "请先在「首页 → 用户管理 → 权限」中选中该账号、勾选该项并保存，再打开本开关。"),
        )
    user.mcp_allow_plaintext = bool(payload.allow)
    _audit_user_admin(
        db,
        actor_id=operator.id,
        # 复用 update_user 而非新增动作：新动作要同步改 CHECK 约束（迁移）+ 后端白名单
        # + 前端标签映射三处，收益为零而漂移面 +3。此处用 detail 精确记录改了哪个字段。
        action="update_user",
        target_user_id=user.id,
        target_username=user.username,
        detail={"field": "mcp_allow_plaintext", "value": bool(payload.allow)},
    )
    await db.commit()
    await db.refresh(user)
    return schemas.UserRead.model_validate(user)
