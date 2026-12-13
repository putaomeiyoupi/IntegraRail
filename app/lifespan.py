"""启动/关闭生命周期（2026-09-11 审计批次 B：从 ``app/main.py`` 拆出）。

⚠️ **``_STARTUP_STATE`` 是跨模块共享的单例对象**：本模块的 ``lifespan`` 写它、``main.py``
的 ``/healthz`` 读它。用**可变 dict** 而非模块级 bool，是为了避免 ``lifespan`` 内写
``global``；同时要求读方 ``from .lifespan import _STARTUP_STATE`` **绑定对象本身**，
绝不能写成「先 import 再重新赋值」——那会让 ``/healthz`` 恒报 ok、降级信号静默失效。
（它被拆成两个模块后，这一条是最容易踩的坑，故用基线快照的 ``/healthz`` 响应钉住。）
"""
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .config import (
    DEFAULT_JWT_SECRET,
    ENV_DEVELOPMENT,
    environment_is_explicit,
    resolved_environment,
    settings,
)
from .database import engine
from .logging_utils import _startup_logger, setup_uvicorn_file_logging
# 开关判定在叶子模块（2026-12-06）：此前为读 SSR_CAND_SCOPE 而 `from .routers import purchase`，
# 让启动装配反向依赖 HTTP 层 —— 基础设施层不得 import app.routers.*
from .feature_flags import cand_scope_enabled

# JWT_SECRET 模板占位特征（P1-2）：命中任一即视为「未真正配置」，任何环境拒启。
# 覆盖 .env.example 的占位串（「请改成…」）与常见英文占位词（changeme/change-me/
# your-secret/placeholder/example…）。比较前统一小写；关键词全部小写。
_PLACEHOLDER_SECRET_MARKERS = (
    "请改成", "请替换", "changeme", "change-me", "change_me",
    "your-secret", "your_secret", "placeholder", "example",
)


def _log_feature_switches() -> None:
    """启动时打印各降级开关的实际生效状态，便于线上排障时一眼确认当前档位。

    实现约束（务必遵守）：
      - **必须复用各模块自己的 xxx_enabled() 判定函数**，禁止在此重新 os.getenv()。
        两处独立读 env 必然随时间漂移（一处改了默认值另一处没跟上），是典型的双源真相缺陷。
      - 用标准 logging 而非 print：uvicorn 已配置好 logging，print 在无 tty 的部署形态
        （如 systemd）下可能丢失且不带时间戳。
      - 文案格式固定为 `[startup] <VAR> = ON|OFF  (<中文说明>)`，便于 grep。
    """
    from .ingest import worker as _ingest_worker  # 局部导入：避免模块级循环依赖

    log = _startup_logger()
    for var, enabled, on_desc, off_desc in (
        ("SSR_CAND_SCOPE", cand_scope_enabled(),
         "下单候选采购明细上下文校验：启用", "下单候选采购明细上下文校验：停用"),
        ("SSR_INGEST_ENQUEUE", _ingest_worker.ingest_enqueue_enabled(),
         "上传自动入队清洗：启用", "上传自动入队清洗：停用"),
        ("SSR_RUN_INGEST_WORKER", _ingest_worker.worker_in_process_enabled(),
         "清洗 worker 在本进程内启动：启用",
         "清洗 worker 在本进程内启动：停用（预期由独立 worker 进程消费队列）"),
    ):
        state = "ON " if enabled else "OFF"
        desc = on_desc if enabled else off_desc
        log.info("[startup] %s = %s (%s)", var, state, desc)


def _assert_jwt_secret_safe() -> None:
    """启动期安全自检：fail-closed——除显式 development 或 ALLOW_DEV_SECRET=1 外，
    未设置 ≥32 位自定义 JWT_SECRET 一律 RuntimeError 拒启，绝不外提供服务。

    背景（历史）：app/config.py 曾内置一串写死在源码里的开发默认密钥。只要部署忘了在 .env
    里覆盖它，任何拿到本仓库（或镜像）的人都能离线签发一个 sub=admin 的**合法**令牌，直接
    拿到全部权限——这是纯离线攻击，服务端日志上看不出任何异常。
    现状（2026-09-13 用户拍板）：源码**不再内置任何可用密钥**（jwt_secret 默认值为空串）：
      · development 未设置 → 启动期生成**进程内随机密钥**（仅告警，不阻断）；
      · 其余环境未设置 → 直接 RuntimeError 拒启（比「仅拒默认值」更早、更硬）。

    策略（fail-closed）：
      - 占位特征（P1-2）：密钥含「请改成 / changeme / example」等模板占位词，**任何
        环境一律拒启**。占位串是公开已知密钥，与源码默认值同级风险——部署者直接
        ``cp .env.example .env`` 就能绕过「非默认值且 ≥32 位」门槛（.env.example 的
        占位串恰好满足该门槛），等于全系统共用攻击者已知的密钥。
      - env == "development"：永远放行（本地开发不受影响）。弱密钥只打 WARNING。
      - 其余环境（production / staging / prod / 拼写错误 / 缺省非 development）：
          · 若 allow_dev_secret == True（ALLOW_DEV_SECRET=1）：放行（WARNING 级），
            仅供临时联调/CI，禁止生产使用；
          · 否则若密钥为默认值或长度 < 32：抛 RuntimeError，拒绝启动（不连库）。
          · 否则：自定义强密钥（≥32 位且非默认）→ 正常启动（INFO 记录 OK）。

    ⚠️ 放在 lifespan 里且**先于建库**执行：配置不合规就直接拒启，避免带着弱密钥
       对外提供服务；失败得越早越干净。
    ⚠️ 用 _startup_logger() 而非 logging.warning()：见 _startup_logger 的注释，
       root logger 在 uvicorn 下没有 handler，直接打会被静默丢弃。
    """
    log = _startup_logger()
    env = resolved_environment()
    secret = settings.jwt_secret or ""
    secret_l = secret.lower()
    is_placeholder = any(m in secret_l for m in _PLACEHOLDER_SECRET_MARKERS)
    is_weak = secret == DEFAULT_JWT_SECRET or len(secret) < 32
    allow_dev = bool(getattr(settings, "allow_dev_secret", False))

    if is_placeholder:
        # 占位串 = 公开已知密钥，任何环境（含 development）一律拒启，绝不放行。
        raise RuntimeError(
            "JWT_SECRET 仍是模板占位值（命中占位特征："
            f"{next(m for m in _PLACEHOLDER_SECRET_MARKERS if m in secret_l)}）。"
            "占位串是公开已知的，任何部署者 `cp .env.example .env` 都会得到同一把密钥，"
            "攻击者可用它离线伪造管理员令牌。请用 `openssl rand -hex 32` 生成真实密钥后写入 .env。"
        )

    if env == ENV_DEVELOPMENT:
        # 本地开发环境：绝不因密钥弱而阻断启动（否则「本地零配置即跑」被破坏）。
        if not secret:
            # 源码已不内置任何可用密钥（2026-09-13）：未设置时生成进程内随机密钥。
            # 代价：进程重启后旧令牌失效、需重新登录；要跨重启稳定请在 .env 设 JWT_SECRET。
            settings.jwt_secret = secrets.token_urlsafe(48)
            log.warning(
                "⚠️ 未设置 JWT_SECRET：已为本次进程生成临时随机密钥（重启即失效，需重新登录）。"
                "如需令牌跨重启稳定，请在 .env 中设置 JWT_SECRET。"
            )
        elif is_weak:
            log.warning(
                "⚠️ 使用弱 jwt_secret，仅限开发环境；生产部署前请设置 ≥32 位自定义密钥。"
            )
        return

    if allow_dev:
        # 非 development 但显式放行（CI/联调专用）：告警但不拒启。
        log.warning(
            "⚠️ ALLOW_DEV_SECRET=1 在非 development 环境放行默认密钥（临时联调/CI 专用，"
            "禁止生产使用）。"
        )
        return

    if is_weak:
        raise RuntimeError(
            "非 development 环境必须显式设置 JWT_SECRET（≥32 位）：源码已不内置任何默认密钥，"
            "未设置或过弱一律拒启，否则任何人可离线伪造管理员令牌。"
            "（本地开发保持 ENVIRONMENT=development；临时联调可设 ALLOW_DEV_SECRET=1）"
        )

    log.info("[startup] JWT_SECRET = OK  (自定义密钥校验通过)")


def _warn_if_environment_implicit() -> None:
    """``ENVIRONMENT`` 未显式设置 → 打**显著 WARNING**（审计 §5.3 缺口 2 的后半）。

    为什么需要：``ENVIRONMENT`` 缺失时解析回落 development，于是 ``/docs`` +
    ``/openapi.json`` + ``/redoc`` 公网可访问、CORS 走宽松分支、源码内置的默认 JWT 密钥
    被接受 —— **风险在「值缺失」而非「逻辑错误」**，而静默退化是最难排查的一类。
    容器路径已有两道兜底（``docker-compose*.yml`` 显式注入 / ``entrypoint.sh``
    ``${ENVIRONMENT:-production}``），但裸 ``uvicorn app.main:app``、systemd、其它编排器
    都会绕过它们，故这里补最后一道**可见性**。

    ⚠️ **只在「未显式设置」时告警，不在「显式 development」时告警**：本地开发者按
    ONBOARD / CONTRIBUTING 写明 ``ENVIRONMENT=development`` 是正确做法，不该被反复打扰 ——
    告警一旦沦为日常噪声，真出问题时反而没人看（这一条是本函数与「见 warning 就加」的分界）。

    ⚠️ 与 :func:`_assert_jwt_secret_safe` 的分工：那个管「已经是非 development 但密钥弱 → 拒启」；
    这个管「根本没说是什么环境 → 至少要把它说出来」。两者互补，**都不可删**。
    """
    if environment_is_explicit():
        return
    _startup_logger().warning(
        "[startup] ⚠️ ENVIRONMENT 未设置，已回落 development —— 这是**危险的默认**，"
        "仅适用于本机开发。当前模式下：\n"
        "            · /docs、/openapi.json、/redoc 对外可访问（暴露完整接口结构）；\n"
        "            · CORS 走宽松分支（cors_origins 配成 * 或空时不会收紧）；\n"
        "            · 源码内置的默认 JWT 密钥被接受 ⇒ 任何人可离线伪造管理员令牌。\n"
        "            生产/预发请在编排或 .env 中显式设置 ENVIRONMENT=production。\n"
        "            （docker-compose*.yml 与 entrypoint.sh 已默认注入；"
        "裸 uvicorn / systemd / 其它编排需自行设置）"
    )


def missing_admin_codes(admin_permissions: list[str] | None) -> list[str]:
    """内置管理员相对**权限目录**缺了哪些码（纯函数，便于单测）。

    期望集合取 ``DEFAULT_USER_PERMISSIONS["admin"]``（= ``list(PERMISSIONS.keys())``，即全量）：
    这是「admin = 全部权限」这条设计的可执行表达。
    """
    from .permissions import DEFAULT_USER_PERMISSIONS

    return sorted(set(DEFAULT_USER_PERMISSIONS["admin"]) - set(admin_permissions or []))


async def _warn_if_admin_missing_catalog_codes() -> None:
    """启动告警：内置管理员缺少目录里的权限码（**只告警，不阻断启动**）。

    ⚠️ 为什么需要它（2026-09-25 实测踩到）：``DEFAULT_USER_PERMISSIONS["admin"]`` 只在
    **新建**账号时生效，而 ``app/seed.py`` 对已存在账号**只补空权限、绝不覆盖**
    （避免抹掉管理员手工调整过的集合）⇒ **目录新增一个权限码后，存量库的 admin 不会得到它**。
    而唯一的人工补救路径 ``PATCH /users/{id}`` 对 admin 是**整体 400**
    （「系统内置、不可编辑」，防自我降权）⇒ **admin 自己永远补不上**，只能靠一条回填迁移
    （先例 ``migrations/versions/0017_print_template_edit_permission.py``）。

    实测后果（就是本函数的诞生原因）：``mcp:plaintext``（``0053``，2026-09-18）**只加列、没回填**
    ⇒ 存量库 admin 20/21 项，于是（a）管理界面上那一项恒为灰的未勾选状态、看着像"没这个权限"，
    （b）``app/mcp/auth.py::plaintext_allowed`` 要求「**有码** AND 开关开」⇒ 给 admin 自己的
    MCP 令牌开明文会直接 400「尚未获得权限」。而**新库 seed 出来的 admin 是 21 项** ——
    同一份代码两种行为，且不报任何错。

    ⚠️ 本函数**不写死具体码数**（判据一律取自 ``_CATALOG`` 实时对比）⇒ 目录增删后它仍正确；
    上面那些数字只是当年的实测记录，**勿当现行预期值**。

    ⚠️ 只告警、不拒启：缺码不影响绝大多数功能（admin 仍持有 ``ADMIN_CODE``），
    把「忘了写迁移」升级成「服务起不来」是更大的事故（与 ``_warn_if_environment_implicit``
    同一条分界：这里管**可见性**，拒启留给真正不可运行的情形）。
    """
    try:
        from .permissions import PROTECTED_ADMIN_USERNAME

        async with AsyncSession(engine) as session:
            admin = await session.scalar(
                select(models.User).where(models.User.username == PROTECTED_ADMIN_USERNAME)
            )
        if admin is None:
            return  # 全新空库：seed 还没跑，无账号可查
        missing = missing_admin_codes(admin.permissions)
        if missing:
            _startup_logger().warning(
                "[startup] ⚠️ 内置管理员 %s 缺 %d 个权限码：%s\n"
                "            · 原因：目录新增码**不会**自动回填存量账号（seed 不覆盖已有权限），"
                "而 admin 的权限在界面上整体不可编辑（后端 400）。\n"
                "            · 影响：缺的那一项在管理界面上恒为灰的未勾选状态；"
                "若它是某个能力码（如 mcp:plaintext），依赖它的功能对该账号恒不生效。\n"
                "            · 修法：补一条回填迁移（先例 0017_print_template_edit_permission.py）：\n"
                "              UPDATE users SET permissions = permissions || '[\"<码>\"]'::jsonb "
                "WHERE username = '%s' AND NOT (permissions @> '[\"<码>\"]'::jsonb);\n"
                "            · 新库不受影响（seed 的 admin = list(PERMISSIONS.keys()) 天然全量）。",
                PROTECTED_ADMIN_USERNAME,
                len(missing),
                ", ".join(missing),
                PROTECTED_ADMIN_USERNAME,
            )
    except Exception as e:  # pragma: no cover - 防御性兜底（自检失败绝不阻断启动）
        _startup_logger().warning(f"[startup] 管理员权限码完整性自检失败（不影响启动）: {e}")


# 启动期「非致命初始化失败」标记（评审 §3.6 F2 / 优化清单 P2-11）。
# 背景：lifespan 内两棵树骨架 ensure 失败只 WARNING 不阻断启动，此前对外**完全不可见**——
# 半初始化状态下 /healthz 仍报 ok，问题延后到首次上传/浏览才暴露。
# 约定：只记布尔，**不记原因**（/healthz 明确不泄露运行形态细节，见 healthz 端点注释）。
# 用可变 dict 而非模块级 bool，避免 lifespan 内 `global` 声明（少一处易错点）。
_STARTUP_STATE: dict[str, bool] = {"degraded": False}


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 日志：把 uvicorn 自己的三个 logger 也接到落盘 handler 上。
    # ⚠️ **必须在这里**（不能更早）：uvicorn 会在 Server.serve() 早期用 dictConfig 重设它们的
    #    handlers，早于它做的任何设置都会被整个覆盖掉。root 的落盘已在 main.py 装好了。
    setup_uvicorn_file_logging()
    # 密钥自检必须在建库之前：配置不合规就直接拒启，避免带着弱密钥对外提供服务
    _assert_jwt_secret_safe()
    # 紧随其后做「环境标识可见性」告警（审计 §5.3 缺口 2）：它与密钥自检是同一类
    # 「部署配置漏填」风险，且必须在建库/对外服务之前把话说明白。**不阻断启动**。
    _warn_if_environment_implicit()
    # （2026-10-29）原先这里还有 ratelimit.warn_if_multi_process：限额已改为 DB 固定窗口，
    # 多进程不再使额度翻倍，告警随之删除。多 worker 的其余阻塞项见 run.py 的说明。
    # 建库/迁移**唯一**走 Alembic（2026-11-09 起）：启动时 upgrade head。
    # 幂等——已到 head 即 no-op，全新空库从 0 建到 head，未达 head 的旧库自动补齐。
    # ⚠️ 原 `init_db()`（create_all + 697 行裸 DDL 自愈）已整体删除：
    #    它只服务"从未走迁移链、只跑过 create_all 的历史库"，而本项目首次正式部署前
    #    不存在这种库。留着它就是双 DDL 真源，必须靠 12 类对象差分测试常年钉住。
    # to_thread：alembic 为同步 API，避免阻塞事件循环（启动期一次性，可接受）。
    #
    # ⚠️ SSR_SKIP_STARTUP_DB_INIT=1（allinone 镜像 entrypoint 已建库并 export）：
    #    uvicorn 进程内 asyncio.to_thread(run_migrations)（alembic env.py 内部再 asyncio.run）
    #    在长驻进程里会挂起（独立子进程则正常，entrypoint 已验证可靠），故跳过重复执行。
    import os
    import sys
    if os.getenv("SSR_SKIP_STARTUP_DB_INIT", "0") == "1":
        _startup_logger().info(
            "[startup] SSR_SKIP_STARTUP_DB_INIT=1：数据库已由 entrypoint 初始化，跳过迁移/建表"
        )
    else:
        import asyncio
        import subprocess
        # 启动时执行一次、不在热路径 ⇒ 同步 os.path 无实际影响
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # noqa: ASYNC240

        def _run_migrations_in_subprocess() -> subprocess.CompletedProcess:
            """在**独立子进程**里跑迁移（同步 API，故任何事件循环都能在线程池里执行）。

            ⚠️ 为什么必须子进程（2026-09-18 修，见当日日志「四十·补5」）：
               原先用 `asyncio.to_thread(run_migrations)` 直接在**本进程的线程**里跑，而
               alembic 的 `env.py` 内部会再 `asyncio.run(...)`；在 uvicorn 这类**长驻事件循环
               进程**里会**挂起**（本文件上方原有注释已记录该现象，但只被用来解释"为什么
               allinone 要跳过"，并没有真正修掉）。后果：**startup 永不完成** ⇒ 新进程卡死、
               日志停在 alembic 为止 ⇒ 表现为「重启后改动好像没生效」。子进程天然拿到干净的
               事件循环，这条路径与 entrypoint 一致（已验证可靠）。

            ⚠️ 为什么不用 `asyncio.create_subprocess_exec`（同日的第二个坑，启动直接崩）：
               它需要事件循环实现子进程 transport，而 **uvicorn 在本机跑的是
               `SelectorEventLoop`**（`base_events._make_subprocess_transport` 直接
               `raise NotImplementedError`）⇒ `Application startup failed. Exiting.`。
               同步 `subprocess.run` 走线程池，与事件循环实现无关，**两种 loop 下都可用**。
            """
            return subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from app.database import run_migrations; run_migrations()",
                ],
                cwd=project_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                check=False,
            )

        try:
            cp = await asyncio.to_thread(_run_migrations_in_subprocess)
            out = f"{cp.stdout or ''}{cp.stderr or ''}"
            if cp.returncode != 0:
                raise RuntimeError(
                    f"迁移子进程退出码 {cp.returncode}；输出尾部：{out[-800:]}"
                )
            for line in [ln.strip() for ln in out.splitlines() if ln.strip()][-4:]:
                _startup_logger().info(f"[startup] 迁移子进程: {line[:200]}")
        except Exception as e:
            _startup_logger().error(f"[startup] 迁移/初始化失败: {e}")
            raise
    # D-17：幂等建「业务附件」来源树（互斥根 + 每业务来源一子标签），资料库归档管理/
    # 文件浏览并入的数据基础。失败不阻断启动（业务附件上传时会按需惰性补齐），仅记日志。
    try:
        from .archive_tags import ensure_source_tree_on_startup
        src_root = await ensure_source_tree_on_startup()
        if src_root:
            _startup_logger().info(f"[startup] 业务附件来源树就绪（根 id={src_root}）")
        else:
            _STARTUP_STATE["degraded"] = True  # P2-11：对外可见（/healthz）
            _startup_logger().warning(
                "[startup] 业务附件来源树暂未建出（后续上传/浏览时会惰性补齐）"
            )
    except Exception as e:  # pragma: no cover - 防御性兜底
        _STARTUP_STATE["degraded"] = True  # P2-11：对外可见（/healthz）
        _startup_logger().warning(f"[startup] 业务附件来源树初始化异常（上传时惰性补齐）: {e}")
    # D-19：幂等建「合同」「物资」两棵系统树骨架（互斥根；叶子随业务生命周期驱动）。
    # 失败不阻断启动（业务建合同/建物资时会按需补齐），仅记日志。
    try:
        from .system_trees import ensure_system_trees_on_startup
        sys_err = await ensure_system_trees_on_startup()
        if sys_err:
            _STARTUP_STATE["degraded"] = True  # P2-11：对外可见（/healthz）
            _startup_logger().warning(f"[startup] 系统树骨架初始化异常: {sys_err}")
        else:
            _startup_logger().info("[startup] 合同/物资系统树骨架就绪")
    except Exception as e:  # pragma: no cover - 防御性兜底
        _STARTUP_STATE["degraded"] = True  # P2-11：对外可见（/healthz）
        _startup_logger().warning(f"[startup] 系统树骨架初始化异常: {e}")
    # v2.6 S5a（评审 §1.2 首次冷启动惩罚 -100ms）：连接池 + 简单查询预热。
    #   实测首次请求 `/dashboard` 388/79/147ms（vs 稳态 13ms），主因是 engine 连接池首建 +
    #   查询计划/ORM 首编译。lifespan 内 async 预热即可消除该惩罚。
    #   ⚠️ 必须在事件循环 await（勿 asyncio.to_thread，避开 SSR_SKIP_STARTUP_DB_INIT 挂起坑——
    #   alembic run_migrations 在长驻进程内曾挂起，独立连接则正常；这里 SELECT 1 极简，仍走 async）。
    #
    #   v2.6 S5b（评审 §1.2 /dashboard 首次冷启动再 -60~320ms）：`SELECT 1` 仅预热连接池；
    #   /dashboard 端点起手是 `select(SupplyContract.id)` + `select(PurchaseContract.id)`
    #   （matching.py:1403-1404），首次执行触发 ORM 模型编译 + PG plan 缓存。lifespan 内
    #   直接跑两条同样查询（无 user 上下文不能调端点本身——get_user_contract_perms 需 user），
    #   预热 SQL 路径；limit(1) 减少 IO。修后首次 /dashboard 应从 388ms → ~30ms。
    try:
        from sqlalchemy import text as _sa_text
        async with engine.connect() as _conn:
            await _conn.execute(_sa_text("SELECT 1"))
        async with AsyncSession(engine) as _ws:
            await _ws.execute(select(models.SupplyContract.id).limit(1))
            await _ws.execute(select(models.PurchaseContract.id).limit(1))
        _startup_logger().info("[startup] DB 预热 OK（连接池 + ORM + /dashboard 关键查询）")
    except Exception as _we:  # pragma: no cover - 防御性兜底（预热失败不阻断启动）
        _startup_logger().warning(f"[startup] DB 预热失败（不影响启动）: {_we}")
    # 「目录新增码 → 存量库管理员没补」的可见性检查（2026-09-25）：只告警不拒启。
    # 放在建库/预热**之后**：需要能查 users 表，且与迁移同一次启动内才准确
    # （迁移刚回填过的话，这里就不该再喊）。
    await _warn_if_admin_missing_catalog_codes()
    _log_feature_switches()

    # 上传清洗管线的后台 worker（**in-process** asyncio 任务，step 4/5）。
    #
    # 关键语义（用户明确要求「不影响前台交互」）：
    #   · 任务在**服务端进程内**跑 ⇒ 关闭浏览器 / 登出**都不影响**；前端重开页面时进度
    #     从 DB 状态继续显示。真正会中断任务的是**服务进程本身**（热重载 / 容器重启），
    #     由 worker 的两级「卡死回收」兜底（见 app/ingest/worker.py::reclaim_stale）。
    #   · pipeline 的 extract/clean/chunk（含 **OCR**，同步 CPU 密集）**一律 to_thread**，
    #     且 worker 顺序处理 ⇒ 不占用事件循环、不抢满 CPU。
    # ⚠️ 失败**不阻断启动**：embedding 服务可能尚未就绪，worker 自己会轮询等待
    #    （与上面业务树骨架同属「可选功能失败只告警」的既定模式）。
    #
    # ⭐ 2026-09-20 **进程拆分**：本进程是否起 worker 由 `SSR_RUN_INGEST_WORKER` 决定
    #    （唯一判定点 = `app/ingest/worker.worker_in_process_enabled`）：
    #      · 默认 **1（开）** ⇒ 与拆分前**逐字相同** —— 旧部署（只更新代码、未更新启动脚本）
    #        不会静默停止清洗；
    #      · 设 **0** ⇒ 本进程只管 HTTP，清洗交由独立 worker 进程
    #        （`python -m app.ingest.worker`）。
    #    ⚠️ 设 0 时若那侧并未真的在跑，任务会**一直排队**（P3 会用心跳把它暴露到界面上）
    #       —— 故本分支**必须把这句话打进日志**，不能让它静默。
    #    ⚠️ 同一批改动里还有一条必须一起理解：`reclaim_stale(on_startup=True)` 的
    #       「本机遗留」判据已从 hostname 前缀改为 **pid 存活探测** —— 否则同机的
    #       web / worker 两个进程会互相把对方的任务误判成"死任务"。
    import asyncio as _asyncio
    _ingest_stop: object | None = None
    _ingest_task: object | None = None
    try:
        from .ingest import worker as _ingest_worker
        if _ingest_worker.worker_in_process_enabled():
            _ingest_stop = _asyncio.Event()
            _ingest_task = _asyncio.create_task(_ingest_worker.run_worker(_ingest_stop))
            _startup_logger().info("[startup] 清洗 worker 已启动（in-process asyncio）")
        else:
            _startup_logger().info(
                "[startup] 清洗 worker 未在本进程启动（SSR_RUN_INGEST_WORKER=0）"
                " —— 应由独立的 worker 进程消费队列；若那侧未在运行，任务会一直排队"
            )
    except Exception as e:  # pragma: no cover - 防御性兜底
        _startup_logger().warning(f"[startup] 清洗 worker 启动失败（不影响主服务）: {e}")

    # 审计自动归档调度（P4a-5 / `R-0240` 追加，2026-10-30）：
    # 每分钟检查一次配置；未启用 / 未开自动 / 已暂停 / 今天已跑过 ⇒ 空转，无任何写入。
    # 与上面清洗 worker 同款「起 task + stop_event 优雅退出」范式。
    _arch_stop: "_asyncio.Event | None" = None
    # R-0320：原来是 `object | None` ⇒ `.cancel()` 报错只能靠 type: ignore 压住。
    #   标注真实类型后 ignore 可以删掉（根因修掉比压住好）。
    _arch_task: "_asyncio.Task[None] | None" = None
    try:
        from . import audit_archive as _audit_archive
        from .config import settings as _settings
        from .database import SessionLocal as _SessionLocal

        _arch_stop = _asyncio.Event()
        _arch_task = _asyncio.create_task(
            _audit_archive.scheduler_loop(_SessionLocal, _settings.database_url, _arch_stop)
        )
        _startup_logger().info("[startup] 审计自动归档调度已启动（每分钟检查一次配置）")
    except Exception as e:  # pragma: no cover - 防御性兜底
        _startup_logger().warning(f"[startup] 审计自动归档调度启动失败（不影响主服务）: {e}")

    yield

    # ---- shutdown ----
    # 优雅停机：先置停止位（worker 会把**未开始**的任务放回 pending、并等**当前**附件跑完），
    # 再给它一段收尾时间；超时才取消。这样正常重启（SIGTERM）可做到**零重跑**。
    if _arch_stop is not None and _arch_task is not None:
        try:
            _arch_stop.set()
            await _asyncio.wait_for(_arch_task, timeout=10)
            _startup_logger().info("[shutdown] 审计自动归档调度已退出")
        except _asyncio.TimeoutError:
            _arch_task.cancel()

    if _ingest_stop is not None and _ingest_task is not None:
        from .ingest.worker import SHUTDOWN_GRACE_SECONDS  # noqa: PLC0415
        try:
            _ingest_stop.set()  # type: ignore[attr-defined]
            await _asyncio.wait_for(_ingest_task, timeout=SHUTDOWN_GRACE_SECONDS)  # type: ignore[arg-type]
            _startup_logger().info("[shutdown] 清洗 worker 已优雅退出")
        except _asyncio.TimeoutError:
            _ingest_task.cancel()  # type: ignore[attr-defined]
            _startup_logger().warning(
                "[shutdown] 清洗 worker 未在宽限期内退出，已取消（未完成任务将由下次启动回收）"
            )
        except Exception as e:  # pragma: no cover - 防御性兜底
            _startup_logger().warning(f"[shutdown] 清洗 worker 退出异常: {e}")
