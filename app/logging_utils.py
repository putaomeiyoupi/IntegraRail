"""启动期日志工具（2026-09-11 审计批次 B：从 ``app/main.py`` 拆出）。

**为什么单独成模块**：``_startup_logger()`` 被 ``lifespan`` / ``middleware`` /
``exception_handlers`` / ``main`` 四处使用。若把它留在任何一个功能模块里，其余模块都得
反向 import 那个模块 —— 依赖方向别扭，且埋下循环导入隐患。本模块**只依赖标准库 logging**。

⚠️ 审计清单原定只拆 4 个模块（middleware / lifespan / exception_handlers / static_ui），
本模块是拆分过程中发现的必需补充：它是上述四者共同的底座。

## 2026-09-20 改造：**分角色 / 可调级 / 补时间戳 / 硬上限**

背景：清洗 worker 成为**独立进程**（见 ``docs/INGEST_PROCESS_SPLIT_PLAN.md`` §4.7），
日志随之暴露四个问题，本轮一并解决：

1. **分角色文件**（``SSR_LOG_PREFIX``，默认 ``app``）。
   ⚠️ 两进程**不能**写同一个文件：``RotatingFileHandler`` 的 rollover 在 Windows 上
   会因文件被占用抛 ``PermissionError``（下方 ``_FILE_HANDLER`` 的既有注释早已记录）。
2. **可调等级**（``SSR_LOG_LEVEL``，默认 ``INFO``；判定**只在 `log_level()` 一处**）。
   ⚠️ 但 ``httpx`` **恒定锁 ``WARNING``、不随等级放开** —— 它的 DEBUG 会打出请求头与 body
   （含 ``Authorization: Bearer …``）⇒ **令牌进日志是安全事故**，不能用"调试方便"换。
3. **补时间戳**：uvicorn 自己的格式**不含 ``asctime``**（实测 ``dev_server.err.log``
   3952 行里 **2728 行（69%）没有时间戳**，``mcp_server.err.log`` 达 **96%**）
   ⇒ 给它的 handler 换 formatter，见 `_stamp_uvicorn_formatters`。
4. **硬上限**：单片 ``SSR_LOG_MAX_MB``(5) × ``SSR_LOG_BACKUP_COUNT``(3) ⇒ 单文件 ≈20 MB 封顶。
5. **撞车不刷屏**（2026-12-13，R-0378）：轮转失败（Windows 上文件被别的进程持有）时，
   `SafeRotatingFileHandler` 吞掉异常并冷却 60s。⚠️ 这条不是"锦上添花"：裸
   ``RotatingFileHandler`` 在**每条日志**都重试轮转，失败一次就往外打一段 traceback ⇒
   实测把 ``dev_server.err.log`` 撑到 **225 MB / 310 万行（其中 2.7 万条 traceback）**，
   而真正的业务信息几乎被埋掉。生产环境的硬上限仍靠 ``scripts/log_rotate.py``。

⚠️ **文件名/等级一律"函数内求值"**（2026-09-20）：原先 ``LOG_FILE`` 是**模块级常量**
（import 时求值）⇒ worker 进程即便先设 ``SSR_LOG_PREFIX`` 也不生效
（"设了环境变量却没生效"是当天踩过的同类坑）。**勿把它们改回常量。**
"""
import logging
import os
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

logger = logging.getLogger("app.startup")

_LOG_FORMAT = "%(asctime)s %(levelname)s:     %(name)s: %(message)s"

#: 未设 ``SSR_LOG_PREFIX`` 时的角色名（保持既有 ``logs/app.log`` 不变）
DEFAULT_LOG_PREFIX = "app"

# ---- 参数：全部函数内求值（理由见模块 docstring 末尾）-------------------------
def log_dir() -> str:
    """日志目录（``SSR_LOG_DIR`` 覆盖；**默认 = 项目根下的 ``logs``**，不依赖进程 cwd）。

    ⚠️ 2026-12-17（MCP 连接器事故）：默认值原为相对路径 ``"logs"`` ⇒ 由 WorkBuddy 以
    自身 cwd 拉起的 stdio MCP 进程（如 ``C:\\Program Files\\...``，不可写）在
    ``_file_handler()`` 的 ``os.makedirs("logs")`` 处抛 ``PermissionError``，
    **进程启动即崩**（界面只看到 ``MCP error -32000: Connection closed``，无任何业务日志）。
    ⇒ 默认改为按本文件位置推导的**项目根绝对路径**（与 cwd 解耦）；显式设
    ``SSR_LOG_DIR``（可为相对）时仍按原样使用。
    """
    raw = (os.getenv("SSR_LOG_DIR") or "").strip()
    if raw:
        return raw
    return str(Path(__file__).resolve().parent.parent / "logs")


def log_prefix() -> str:
    """日志文件前缀 = **进程角色**（``SSR_LOG_PREFIX``：``web`` / ``worker`` / 默认 ``app``）。

    ⚠️ worker 独立进程必须由入口显式设成 ``worker``（见 `app.ingest.worker.main`），
    否则两进程会抢同一个文件（Windows 上 rollover 会直接报错，见模块 docstring）。
    """
    return (os.getenv("SSR_LOG_PREFIX") or "").strip() or DEFAULT_LOG_PREFIX


def log_file() -> str:
    """当前进程的日志文件全路径。"""
    return os.path.join(log_dir(), f"{log_prefix()}.log")


def log_max_bytes() -> int:
    """轮转阈值（``SSR_LOG_MAX_MB``，默认 5 MB）。"""
    return _env_int("SSR_LOG_MAX_MB", 5) * 1024 * 1024


def log_backup_count() -> int:
    """轮转保留份数（``SSR_LOG_BACKUP_COUNT``，默认 3）。"""
    return _env_int("SSR_LOG_BACKUP_COUNT", 3)


def log_level() -> int:
    """日志等级（``SSR_LOG_LEVEL``，默认 ``INFO``）。非法值**回落 INFO**（不抛）。

    ⚠️ **唯一判定点** —— `setup_logging` / `_startup_logger` / `get_logger` /
    ``setup_uvicorn_file_logging`` 都调它，**勿在别处再读 env**（本项目纪律：
    两处独立读同一 env 必然随时间漂移）。
    """
    raw = (os.getenv("SSR_LOG_LEVEL") or "").strip().upper()
    if not raw:
        return logging.INFO
    lv = getattr(logging, raw, None)
    return lv if isinstance(lv, int) else logging.INFO


def _env_int(name: str, default: int) -> int:
    """读整型 env；缺失/非法/负数一律回落默认值。"""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        return default
    return v if v >= 0 else default


#: 轮转撞车后的冷却秒数（期间不再尝试 rename，继续追加写）。
#: ⚠️ 必须 > uvicorn reload 的新旧进程重叠窗口（实测数百毫秒），60s 留足余量。
ROLLOVER_COOLDOWN_SECONDS = 60.0


class SafeRotatingFileHandler(RotatingFileHandler):
    """``RotatingFileHandler`` + **轮转失败不刷屏**（2026-12-13，R-0378）。

    ⚠️ **为什么要包这一层**（实测代价：一个 225 MB、310 万行的日志文件）：

    Windows 上日志文件被另一个进程持有（``uvicorn --reload`` 的新旧子进程会短暂重叠；
    或 dev 实例与 pytest 起的实例同时在跑）时，``doRollover()`` 里的
    ``os.rename`` 抛 ``PermissionError [WinError 32]``。而 CPython 的
    ``RotatingFileHandler.emit()`` 是**每条日志**先调 ``shouldRollover()``、
    超限就调 ``doRollover()`` —— 失败后文件大小没变，于是**下一条日志再试一次**：
    一条日志 = 一个约 100 行的 traceback 打到 stderr。累积 2.7 万次、占该文件 97%。

    ⇒ 本类的处理：**失败后进入 60 秒冷却**，冷却期内直接跳过轮转、照常追加写。
    单次失败只留一条 WARNING（而不是每行一条栈），文件该多大就多大 ——
    上限由启动侧轮换（``scripts/dev_start.sh`` 的 ``rotate_proc_log``）兜底，
    不靠这里反复重试。

    ⚠️ **不要**改成"失败就抛"：那正是刷屏的成因；也**不要**改成"失败就换文件名"：
    Windows 上 rename 失败时同样无法 rename，只是把异常挪到别处。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._rollover_blocked_until = 0.0

    def doRollover(self) -> None:  # noqa: N802  （标准库方法名）
        now = time.monotonic()
        if now < self._rollover_blocked_until:
            return                       # 冷却中：跳过轮转，继续写当前文件
        try:
            super().doRollover()
        except OSError as exc:           # PermissionError 是 OSError 子类
            self._rollover_blocked_until = now + ROLLOVER_COOLDOWN_SECONDS
            # ⚠️ 走 logging 而不是 print：这条要能进 logs/<角色>.log 一起取证。
            #    用 WARNING + 单行，**不带 traceback**（这正是本类要消灭的东西）。
            logger.warning(
                "[log] 轮转失败（文件被其他进程占用），%ds 内跳过轮转、继续追加：%s (%s)",
                int(ROLLOVER_COOLDOWN_SECONDS), self.baseFilename, exc,
            )


#: 文件 handler **唯一实例**：多个 handler 写同一文件会让 rollover 互相踩
#: （Windows 上表现为 PermissionError: 文件被另一进程占用）。
#: ⚠️ 角色在**进程启动时**确定，故首次创建后不再切换 —— 若进程内改 ``SSR_LOG_PREFIX``
#: 不会生效（刻意：换文件会让同一进程的日志裂成两半）。
_FILE_HANDLER = None
_ROOT_DONE = False
_UVICORN_DONE = False


def _file_handler() -> logging.Handler:
    """取（必要时创建）轮转文件 handler。``delay=True`` ⇒ 首次真正写日志时才建文件。

    ⚠️ 2026-12-17：建目录/建 handler 失败（只读文件系统、无权限 cwd 等）**不得拖垮进程** ——
    退化为仅控制台 handler（stderr）并留一条提示。此前 ``os.makedirs`` 的
    ``PermissionError`` 会把整个进程（如 stdio MCP 连接器）在 import 期打崩。
    """
    global _FILE_HANDLER
    if _FILE_HANDLER is None:
        try:
            os.makedirs(log_dir(), exist_ok=True)
            h: logging.Handler = SafeRotatingFileHandler(
                log_file(),
                maxBytes=log_max_bytes(),
                backupCount=log_backup_count(),
                encoding="utf-8",
                delay=True,
            )
        except OSError as exc:
            # ⚠️ 此处 root 尚未配置 ⇒ 走 lastResort（stderr），不会递归进 _file_handler
            logger.warning(
                "[log] 日志目录不可用（%s）：%s —— 退化为仅控制台日志（不影响进程运行）",
                log_dir(), exc,
            )
            h = logging.StreamHandler()
        h.setFormatter(logging.Formatter(_LOG_FORMAT))
        _FILE_HANDLER = h
    return _FILE_HANDLER


def _with_timestamp(fmt: logging.Formatter | None) -> logging.Formatter | None:
    """返回「格式串前加时间戳」的等价 formatter（**保留原类型**；幂等）。

    ⚠️ **必须保留原类型**：uvicorn 的 ``DefaultFormatter`` / ``AccessFormatter`` 在
    ``formatMessage`` 里会注入 ``levelprefix``（带颜色）与 ``client_addr`` / ``request_line`` /
    ``status_code`` 等字段 —— 换成普通 ``logging.Formatter`` 会让 **access 日志直接报格式化错误**
    （或丢字段）。故先按原类型重建，失败才退回"原地改格式串"。
    """
    if fmt is None:
        return None
    cur = getattr(fmt, "_fmt", None)
    if not isinstance(cur, str):
        return fmt
    if "%(asctime)" in cur:
        return fmt                     # 幂等：已经加过
    new_fmt = "%(asctime)s " + cur
    try:
        kwargs = {}
        if hasattr(fmt, "use_colors"):
            kwargs["use_colors"] = fmt.use_colors
        return type(fmt)(fmt=new_fmt, datefmt=getattr(fmt, "datefmt", None), **kwargs)
    except Exception:  # noqa: BLE001  保类型失败 ⇒ 退而原地改（次优，但不破坏字段）
        try:
            fmt._style = type(fmt._style)(new_fmt)
            fmt._fmt = new_fmt
        except Exception:  # noqa: BLE001
            pass
        return fmt


def _stamp_uvicorn_formatters() -> None:
    """给 uvicorn 三个 logger 的**既有 handler** 补上时间戳（幂等）。

    ⚠️ **为什么需要**：uvicorn 自己的格式是 ``'%(levelprefix)s %(message)s'``，
    **不含 asctime** ⇒ 它写出的行（``Started server process`` / ``Application startup complete`` /
    access 行 …）在本项目最主要的排障文件 ``dev_server.err.log`` 里**没有时间**
    （实测 69% 的行如此；``mcp_server.err.log`` 达 96%）。没有时间就无法回答
    "这次重启/这次报错发生在什么时候"。

    ⚠️ **只改 formatter，不动 handler 集合、不动 propagate**：``uvicorn.error`` 靠
    propagate 交给父级 ``uvicorn`` 输出（见 `setup_uvicorn_file_logging` 的既有注释），
    动 handler 集合会破坏那条约定（会造成同一条日志写两遍或丢失）。
    ⚠️ 故**父级 ``uvicorn`` 的 handler 也要改** —— 只改子级等于没改（真正落盘的是父级那个）。

    ⚠️ **覆盖范围 = 服务子进程**。``--reload`` 的 reloader 父进程**不执行本函数**
    （它不跑 lifespan）⇒ ``WatchFiles detected changes`` 那几行仍无时间戳，
    属开发期噪声；若要覆盖只能在启动脚本侧用 ``--log-config``（见方案文档 §4.7）。
    """
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        for h in list(logging.getLogger(name).handlers):
            f = getattr(h, "formatter", None)
            new = _with_timestamp(f)
            if new is not None and new is not f:
                h.setFormatter(new)


def setup_logging() -> None:
    """给 root logger 装「控制台 + 轮转文件」两个 handler（**幂等**）。

    ⚠️ 为什么需要它（2026-09-18 实测，代价一整轮排查）：uvicorn 只配置
    ``uvicorn`` / ``uvicorn.error`` / ``uvicorn.access`` 三个 logger，**root 没有 handler**
    ⇒ 业务模块的 ``logging.getLogger(__name__).info(...)`` 被**静默丢弃**
    （``lastResort`` 只兜 WARNING 及以上）。症状：排查「全库重算漏块」时，
    最需要的那条「本次重算了几块」根本不存在。

    ⚠️ 为什么还要写文件：「终端窗口会自动关闭」—— 用户启动服务的那个控制台一关，
    日志就全没了（``dev_server.err.log`` 里只有 reloader 父进程的输出，服务子进程的
    反而不在）。落到项目内 ``logs/<角色>.log`` 才能事后取证。

    ⚠️ ``force=True``：root 若已有 handler 也先移除再装 —— 否则 ``basicConfig`` 在
    「已有 handler」时是**静默 no-op**，留下"改了却没用"的假象。
    """
    global _ROOT_DONE
    if _ROOT_DONE:
        return
    sh = logging.StreamHandler()          # 控制台（终端的 stderr）
    sh.setFormatter(logging.Formatter(_LOG_FORMAT))
    logging.basicConfig(
        level=log_level(),                # ⚠️ 走唯一判定点（SSR_LOG_LEVEL）
        handlers=[sh, _file_handler()],
        force=True,
    )
    # ⚠️ `httpx` 的 INFO 是**每个请求一行**（实测：每次 embedding 调用都会落一行
    #    `HTTP Request: POST http://127.0.0.1:18080/v1/embeddings "HTTP/1.1 200 OK"`）。
    #    全库重算 1163 块会刷几十上百行，把真正有用的 `[ingest]` 汇总行冲散 ⇒ 降到 WARNING。
    #    出网异常时它仍会打 WARNING/ERROR，关键信息不丢。
    # ⚠️ **它刻意**不**跟随 `SSR_LOG_LEVEL`**：httpx 的 DEBUG 会把请求头（含
    #    `Authorization: Bearer <JWT>`）与 body 写进日志 ⇒ 令牌落盘是安全事故。
    #    要抓 HTTP 层请单独评估（并同时评估脱敏），**不要**在这里放开。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    _ROOT_DONE = True


def setup_uvicorn_file_logging() -> None:
    """把 uvicorn 自己的三个 logger 也接到**同一个**轮转文件上（**幂等**）。

    ⚠️ **必须在 lifespan startup 里调用，不能在模块 import 时**：uvicorn 会在
    ``Server.serve()`` 早期用 ``dictConfig`` 重设这三个 logger 的 handlers ——
    早于它的设置会被整个覆盖掉（这正是 ``main.py`` 里那句 basicConfig 管不到 uvicorn 的原因）。

    ⚠️ 用 ``addHandler`` 而**不是**替换 handlers：保留 uvicorn 原有的控制台 handler，
    使终端里仍能看到输出，同时多一份落盘。
    ⚠️ **只给 `uvicorn.error` / `uvicorn.access` 加，刻意跳过父级 `uvicorn`**：
    uvicorn 的 dictConfig 里 `uvicorn.error` **没有自己的 handler**（靠**传播**给父级 `uvicorn`，
    后者挂着写 stderr 的 `default` handler）。若两者都加同一个文件 handler，一条日志会走
    「自己的 fh」+「父级的 fh」⇒ **文件里每行出现两次**（2026-09-18 实测：`[startup]` 16 次、
    stderr 8 次，正好 2 倍）。只加 `uvicorn.error` 时：它写一次文件 + 传播给 `uvicorn`
    写一次 stderr ⇒ 终端与文件各一份，**不重复**。
    ⚠️ 只覆盖**服务子进程**；``--reload`` 的 reloader 父进程（打 ``WatchFiles detected changes``）
    不执行本函数，那几行仍只在终端 —— 属开发期噪声，可接受。

    ⭐ 2026-09-20：顺带调用 `_stamp_uvicorn_formatters()` 给 uvicorn 的**既有 handler**
    补时间戳（不改 handler 集合，故上面那两条"不重复/不丢失"的约定不受影响）。
    """
    global _UVICORN_DONE
    if _UVICORN_DONE:
        return
    fh = _file_handler()
    for name in ("uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        if fh not in lg.handlers:
            lg.addHandler(fh)
            lg.setLevel(log_level())
    _stamp_uvicorn_formatters()
    _UVICORN_DONE = True


def log_startup_banner(role: str) -> None:
    """写一行**纯 ASCII** 的启动审计痕迹（角色 / pid / 等级 / 日志文件 / 线程预算）。

    ⚠️ **为什么必须纯 ASCII**：dev 侧同一形状的审计行由 bash ``printf`` 直写日志文件，
    而 GBK 控制台写进 UTF-8 文件会变乱码（2026-09-20 实测踩到）。
    保持一致形状 ⇒ 两处可以同一条 grep 取出来。
    ⚠️ **为什么需要**：事后必须能判断「某个进程到底带没带某项配置」。当天正因为缺这一行，
    一次 OCR 超时**无法归因** —— 是配置没生效，还是机器瞬时负载。
    """
    # ⚠️ 读 **`OMP_NUM_THREADS`**（实际生效值），不是 `SSR_THREAD_BUDGET`（**用户意图值**）：
    #    后者在 `dev_start.sh` 里只是个 shell 变量、**未被 export** ⇒ 子进程读到的是 unset
    #    ⇒ 审计行会恒显 `omp=unset`，失去"这个进程到底带没带预算"的判定力（2026-09-20 实测踩到）。
    #    改成读实际传递值后，这一列才真的能回答"预算到了没有"。
    thread_budget = (os.getenv("OMP_NUM_THREADS") or "unset").strip()
    wait_policy = (os.getenv("OMP_WAIT_POLICY") or "unset").strip()
    logging.getLogger("app.startup").info(
        "[log] role=%s pid=%d level=%s omp=%s wait=%s file=%s",
        role, os.getpid(), logging.getLevelName(log_level()),
        thread_budget, wait_policy, log_file().replace("\\", "/"),
    )


def _reset_state() -> None:
    """仅测试用：清空 handler 单例与幂等标志，让后续调用按**当前** env 重新求值。"""
    global _FILE_HANDLER, _ROOT_DONE, _UVICORN_DONE
    _FILE_HANDLER = None
    _ROOT_DONE = False
    _UVICORN_DONE = False


def _startup_logger() -> logging.Logger:
    """返回一个「一定能把 INFO 打出来」的 logger。

    ⚠️ **2026-09-18 第二次修正：不再优先复用 `uvicorn.error`。**
    原实现假设「`uvicorn.error` 已有 handler ⇒ 复用它就可见」，但实测在 uvicorn 下
    `uvicorn.error` 的 handlers 是**空**（靠 propagate 交给父级 `uvicorn`），于是它退回
    「自建 StreamHandler」分支 —— 而那条分支只在**那一刻**有效：uvicorn 随后用 `dictConfig`
    重设 logging 时，这条日志链会整段消失（实测：`dev_server.err.log` 与 `logs/app.log` 里
    `[startup]` 均为 **0 命中**，而站点其实**正常服务**、healthz 返回 ok ——
    这正是「日志看起来没生效」却查不出原因的那类现象）。
    现在 `setup_logging()` 已保证 **root 一定有 handler**（控制台 + 轮转文件），
    故直接返回 `app.startup` —— 它的 `propagate` 保持默认 **True**，日志经 root 落盘。
    只有在「root 仍无 handler」（非 uvicorn 的嵌入式场景）时才自建兜底 handler。
    """
    lg = logging.getLogger("app.startup")
    lg.setLevel(log_level())          # ⚠️ 走 SSR_LOG_LEVEL，否则 ERROR-only 之类等级不生效
    if not logging.getLogger().handlers and not lg.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
        lg.addHandler(handler)
    return lg


def get_logger(name: str) -> logging.Logger:
    """返回一个**一定能把 INFO 打出来**的业务 logger。**业务模块一律用它**，
    不要直接写 ``logging.getLogger(__name__)``。

    ⚠️ 为什么必须有这个函数（2026-09-18 实测，代价一整轮排查）：
    uvicorn 只配置 ``uvicorn`` / ``uvicorn.error`` / ``uvicorn.access`` 三个 logger，
    **root logger 没有 handler**；而 Python logging 自带的 ``lastResort`` handler 只在
    **WARNING 及以上**才输出 ⇒ 直接 ``logging.getLogger("app.ingest.pipeline").info(...)``
    会被**静默丢弃**（不报错、不告警、什么都没有）。
    症状：``dev_server.err.log`` 里 alembic / uvicorn 的 INFO 正常出现，**``[ingest`` 一条都搜不到**
    —— 恰好在排查「全库重算漏块」时，最需要的那条「本次重算了几块」拿不到，只能靠猜。

    ⚠️ **第三次修正（2026-09-18 晚，实测）**：原实现是「复用 ``uvicorn.error.handlers[0]``，
    没有就自建 StreamHandler」，并 ``propagate = False``。但实测在本机 uvicorn 下
    ``uvicorn.error.handlers`` 是**空**（它靠 propagate 交给父级 ``uvicorn``）⇒ **恒走自建分支**
    ⇒ 业务日志**只到 stderr**：同一时刻 ``logs/app.log`` 里 ``[startup]``（走 root）有 12 行、
    **``[ingest]`` 一条都没有**。查漏块时只能去读 GBK 编码、被 uvicorn 与脚本混写的
    ``dev_server.err.log`` —— 正是要避免的取证方式。
    现在与 ``_startup_logger()`` **统一**：不自建 handler、不关 propagate，**直接交给 root**
    —— ``setup_logging()`` 已保证 root 挂着「控制台 + 轮转文件」两个 handler
    ⇒ 一处调用、两处可见；root 只有一份 handler，**不会重复**。
    """
    lg = logging.getLogger(name)
    lg.setLevel(log_level())          # ⚠️ 同上：必须走配置，否则 SSR_LOG_LEVEL 形同虚设
    if not logging.getLogger().handlers:
        # 兜底：非 uvicorn 嵌入式场景（root 无 handler）时补装，保证同样「控制台 + 落盘」。
        setup_logging()
    return lg
