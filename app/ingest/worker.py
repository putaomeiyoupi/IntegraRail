"""后台清洗 worker（in-process asyncio 任务）。

**为什么是 in-process 而非独立进程**（⚠️ 与方案文档 step 5 原文「``dev_start`` 起 worker」
的**有意偏离**，2026-09-17 用户知情）：

- 群晖 compose 不必多一个 service、`uvicorn --reload` 下自动跟随；
- 代价是**前台隔离需自己做** ⇒ ``pipeline.prepare()``（含 OCR，同步 CPU 密集）
  **一律用 ``asyncio.to_thread`` 丢线程池**，且本 worker **顺序处理、天然限流**
  —— 绝不占用事件循环、不抢满 CPU（用户硬要求：不影响前台交互）。

**从 pgqueuer 提炼并落地的四条**（见 ``deliverables/2026-09-17-ingest管线前置调研…`` §九）：

1. ``FOR UPDATE SKIP LOCKED`` 抢占（多 worker/多实例安全，不重复处理）；
2. **指数退避**：失败置 ``next_run_at = now() + BASE × 2^attempts``（原实现「失败立即回 pending」
   会形成忙等重试）；
3. **可观测**：进度由 ``routers/ingest.py`` 的聚合接口对外提供（含 Time-in-Queue 思路）；
4. **卡死任务回收**（pgqueuer 未覆盖、我们必须自己处理）：见 ``reclaim_stale``。
   本项目 ``--reload`` 每次热重载都会重启进程 ⇒ 必须有两级回收。

**与浏览器的关系**：任务跑在**服务端进程内**，与前端浏览器**完全无关**
—— 关标签页 / 关浏览器 / 登出都不影响；前端重开页面时进度**从 DB 状态继续显示**。
真正会中断任务的是**服务进程本身**（热重载 / 容器重启），由两级回收兜底。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence, Any, Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import logging_utils, perf_power
from ..constants import (
    CLEAN_DONE,
    CLEAN_FAILED,
    CLEAN_SKIPPED,
    INGEST_JOB_DONE,
    INGEST_JOB_FAILED,
    INGEST_JOB_PENDING,
    INGEST_JOB_PROCESSING,
)
from ..database import SessionLocal
from ..logging_utils import get_logger
from ..models import Attachment, IngestJob
from . import embed as embed_mod
from . import image as image_mod
from . import pipeline

# ⚠️ 用 `get_logger` 而非 `logging.getLogger`：在 uvicorn 下 **root logger 没有 handler**，
#    `logger.info` 会被**静默丢弃**（2026-09-18 实测：`dev_server.err.log` 里 `[ingest` 0 命中，
#    而 alembic / uvicorn 的 INFO 正常落盘）。`logger.warning` 及以上仍会经 logging 的
#    `lastResort` handler 输出到 stderr（同轮实测确认），**但 INFO 不会** —— 而本模块的
#    启动 / 开工 / 回收日志几乎全是 INFO，恰恰是排查时最需要的那批。
#    `import logging` 仍保留：`main()`（独立进程入口）用 `logging.getLogger` + `signal`。
logger = get_logger("app.ingest.worker")

# 空闲时的轮询间隔（秒）。任务入队后最坏延迟这么久被拾取（未用 LISTEN/NOTIFY，见调研 §九-5）。
POLL_INTERVAL_SECONDS = 3.0
# 单轮最多抢占的任务数。**顺序处理**（不并发）—— 与「不影响前台」的取舍见模块 docstring。
BATCH_SIZE = 3
# 失败重试上限；达到即置 failed（不再回 pending）
MAX_ATTEMPTS = 3
# 退避基数（秒）：失败后等待 BASE × 2^(attempts-1) ⇒ 15s / 30s / 60s
BACKOFF_BASE_SECONDS = 15
# 退避上限（秒）——防 attempts 很大时算出天文数字
BACKOFF_MAX_SECONDS = 600
# 「卡死」判定：processing 且 started_at 早于 now-此值 ⇒ 回收（正常单附件应 < 2 分钟）
STALE_TIMEOUT_SECONDS = 15 * 60
# embedding 服务不可用时的重试间隔（秒）——此时**不消费任务**，避免把任务误判为失败
EMBED_UNAVAILABLE_RETRY_SECONDS = 15.0
# 优雅停机宽限（秒）：shutdown 时等当前附件跑完的上限。超时才强杀任务。
# 取 20s 的依据 = 单附件实测最长约 **9.7s**（PNG 走 OCR，含引擎首次加载）留一倍余量。
SHUTDOWN_GRACE_SECONDS = 20.0

# ---- 心跳 / 存活可见性（P4，2026-09-20）----------------------------------------
# 为什么需要它：worker 拆成**独立进程**后，「它死了」对 web 完全不可见 ——
# 用户看到「上传成功、排队中」然后**永远不动**（历史工单 D20 / 方案 §4.4；原记录见
# `.workbuddy/memory/_archive_history/TOPICS_wip.md`）。
# 判据**必须是「心跳新鲜度」**，不能是「有没有 pending 任务」：空闲时队列本来就没有任务
# ⇒ 用任务数判会**假报死**（这正是"服务好好的却提示未运行"的经典假警报来源）。
#
#: 心跳写入间隔（秒）。
HEARTBEAT_INTERVAL_SECONDS = 3.0
#: 心跳「过期」阈值（秒）= 5 × 间隔：容忍写盘/调度抖动，又能 ~15s 内发现 worker 消失。
#: ⚠️ **设计要害**：心跳由**独立 asyncio 任务**写（与主循环解耦）⇒ 单个附件跑 5 分钟
#:    也不会停更；若把心跳写进主循环，长任务期间就会**假报警**。
HEARTBEAT_STALE_SECONDS = 15.0

#: 心跳状态取值（**单一真源**：后端判定与前端文案都按这几个值分支，勿在别处写字面量）。
HB_STATE_STARTING = "starting"    # 已起、启动回收尚未完成
HB_STATE_IDLE = "idle"            # 活着、队列空闲
HB_STATE_BUSY = "busy"            # 正常处理某个附件
HB_STATE_BLOCKED = "blocked"      # 活着但**干不了活**（如 embedding 服务不可用）—— 必须让用户看见
HB_STATE_STOPPED = "stopped"      # 已优雅停机（写了它就等于"明确宣告已停"，无需再等 15s 过期）

#: 本进程 worker 的当前状态（心跳内容来源）。**单进程单 worker** ⇒ 模块级字典足够。
_STATE: dict[str, Any] = {"state": HB_STATE_STARTING, "detail": None, "attachment_id": None}

# ---- 任务粒度（迁移 0056）-----------------------------------------------------
# ⚠️ **常量真源**：模型注释、路由、用例一律引用这两个名字，**勿在别处硬编码字符串**
#    （本项目戒律：同一事实只允许一处完整版）。
#: 全流程：`extract → clean → chunk → embed`（含 OCR/解析，慢）
JOB_MODE_FULL = "full"
#: 只重算向量：读回**已有**块重新编码，**文本一字不变**（仅换模型时用，快）
JOB_MODE_VECTORS_ONLY = "vectors_only"


def worker_ident() -> str:
    """本进程的 worker 标识：``<hostname>:<pid>``。

    ⚠️ ``reclaim_stale(on_startup=True)`` 依赖 ``hostname`` 前缀识别「本机遗留」，
    故格式**不要改**（改了会让启动时回收失效）。
    """
    return f"{socket.gethostname()}:{os.getpid()}"


def ingest_enqueue_enabled() -> bool:
    """上传时是否自动入队清洗（环境变量 ``SSR_INGEST_ENQUEUE``，默认**开**）。

    ⚠️ 判定**只走本函数**，勿在调用点再写 ``os.getenv`` —— 两处独立读 env 必然随时间漂移
    （本项目 ``app/lifespan.py::_log_feature_switches`` 的既定纪律）。
    关掉它的用途：调试、或暂时不希望上传触发向量化（存量另行用回填脚本处理）。
    """
    raw = os.getenv("SSR_INGEST_ENQUEUE", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def new_batch_id() -> str:
    """生成一个**批次标识**（2026-09-20 迁移 ``0058``；``D26``）。

    语义 = 「**一次用户动作**」：一次上传（哪怕 N 个文件）/ 一次单条重洗 / 一次批量重洗 /
    一次全量重洗，各自生成**一个** id，并写进该次入队的**每一条** ``ingest_jobs`` 行。

    ⚠️ **必须在"动作"的最外层调用一次**（端点函数里），**不要**在逐条循环/逐文件里调用 ——
    那样等于又回到"每个任务一批"，与引入本字段的目的正好相反。
    ⚠️ 生成放在本模块（入队领域）：`batch_id` 是**入队**的属性，不是路由的属性；
    路由与本模块是唯一需要它的两方（本项目戒律：同一事实只允许一处完整版）。
    """
    return str(uuid.uuid4())


def worker_in_process_enabled() -> bool:
    """**web 进程**是否在自身进程内起清洗 worker（``SSR_RUN_INGEST_WORKER``，默认**开**）。

    ⚠️ **默认必须是「开」**，两个理由缺一不可：

    ① **旧部署形态不受影响**：只更新代码、未更新启动脚本时，清洗**不会静默停止**。
       反之若默认关，任务会一直排队而无人处理，且界面看不出来 —— 那是最坏的一类回归
       （与 `D17` 同型的静默失败）。
    ② **测试依赖它**：`tests/api/test_reclean_all.py` 等 e2e 用例的 worker 是
       **in-process 起在测试子进程里**的（其模块 docstring 已明确说明），默认改关会让它们全红。

    拆分形态（worker 独立进程）由**启动脚本**显式设 ``SSR_RUN_INGEST_WORKER=0``。

    ⚠️ 判定**只走本函数**，勿在调用点再读 env（与 `ingest_enqueue_enabled` 同一条纪律：
    两处独立读同一 env 必然随时间漂移）。
    """
    raw = os.getenv("SSR_RUN_INGEST_WORKER", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def heartbeat_path() -> Path:
    """心跳文件路径：``SSR_WORKER_HEARTBEAT`` 覆盖，默认 ``<日志目录>/worker_heartbeat.json``。

    ⚠️ **放日志目录**（不是项目根、不是临时目录）的理由：web 与 worker **两个进程都要能读写**，
    而日志目录本来就已被两边共用（`logging_utils.log_dir()` 是同一份环境变量真源）；
    容器里也同属一层可写目录。

    ⚠️ 用**文件而非数据库**：心跳每 3s 一次，写库会让"空闲期零 DB 写入"这条既有优化失效
    （`_has_pending` 的注释记录了"空闲也在打扰服务"的教训）。
    """
    raw = (os.getenv("SSR_WORKER_HEARTBEAT") or "").strip()
    if raw:
        return Path(raw)
    return Path(logging_utils.log_dir()) / "worker_heartbeat.json"


def _set_state(
    state: str, *, detail: Optional[str] = None, attachment_id: Optional[int] = None
) -> None:
    """更新本进程 worker 的**自报状态**（心跳下一次写出时带上它）。"""
    _STATE["state"] = state
    _STATE["detail"] = detail
    _STATE["attachment_id"] = attachment_id


def _write_heartbeat() -> None:
    """把当前状态写进心跳文件（**原子替换**：先写 `.tmp` 再 `os.replace`）。

    ⚠️ 原子替换不是洁癖：读方（web 进程）每 3–8s 读一次，非原子写会被读到**半截 JSON**
    ⇒ 读方按"心跳损坏"处理 ⇒ **假报警**。心跳机制一旦会假报警，用户就会学会忽略它。
    """
    payload = {
        "pid": os.getpid(),
        "ident": worker_ident(),
        "ts": time.time(),
        "iso": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "state": _STATE["state"],
        "detail": _STATE["detail"],
        "attachment_id": _STATE["attachment_id"],
    }
    p = heartbeat_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except Exception as e:  # noqa: BLE001  心跳写不出去也绝不能影响清洗本身
        logger.warning("[ingest-worker] 心跳写入失败（不影响清洗）：%s", e)


def read_heartbeat() -> Optional[dict]:
    """读心跳文件；**读不到 / 半截 / 坏掉一律返回 ``None``**，绝不抛异常。"""
    try:
        data = json.loads(heartbeat_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001  不存在 / 权限 / 半截 JSON —— 一律按"没有心跳"
        return None
    return data if isinstance(data, dict) else None


def worker_health(*, stale_after: Optional[float] = None) -> dict:
    """worker 存活快照（供 `/healthz` 与 `/ingest/progress` 对外暴露）。

    ⚠️ 判据**只能是心跳新鲜度**（见 `HEARTBEAT_STALE_SECONDS` 上的说明）。

    返回字段（**对外契约**，前端按它分支，勿随意改名）：
      - ``alive``：心跳新鲜 **且** 状态不是 ``stopped``。
      - ``state``：``starting`` / ``idle`` / ``busy`` / ``blocked`` / ``stopped``；无心跳 ⇒ ``None``。
      - ``detail``：``blocked`` 时的**原因**（给用户看的"怎么办"依据）。
      - ``age_seconds``：心跳距今秒数（``None`` = 没有心跳）。
      - ``in_process``：写心跳的 pid == 本进程 pid ⇒ worker 跑在**本进程内**
        （读方即 web 进程 ⇒ 这就是"in-process 形态"的**机器可判**依据）。
    """
    limit = HEARTBEAT_STALE_SECONDS if stale_after is None else float(stale_after)
    hb = read_heartbeat()
    if not hb:
        return {"alive": False, "state": None, "detail": None,
                "age_seconds": None, "in_process": None}
    ts = hb.get("ts")
    age = max(0.0, time.time() - float(ts)) if isinstance(ts, (int, float)) else None
    state = hb.get("state")
    alive = bool(age is not None and age <= limit and state != HB_STATE_STOPPED)
    pid = hb.get("pid")
    return {
        "alive": alive,
        "state": state,
        "detail": hb.get("detail"),
        "age_seconds": age,
        "in_process": (pid == os.getpid()) if isinstance(pid, int) else None,
    }


def stall_reason(health: Optional[dict] = None) -> Optional[str]:
    """存活快照 → 「**等不下去了**」的原因；``None`` = worker 正常（可以继续等）。

    ⚠️ **判据只此一处**：调用方（运维脚本 `scripts/backfill_ingest.py --wait`、将来的监控/探针）
    一律走本函数，**不要**各自去读心跳文件或自行解释 ``state`` —— 那必然随时间与
    `worker_health` 漂移（本项目戒律：同一事实只允许一处完整版）。前端两处提示
    （标题栏 / 清洗状态页）同样由 `worker_health()` 驱动，故三方口径天然一致。

    ⚠️ 为什么需要它（2026-09-20，`D1` 演练暴露的真实缺陷）：worker **未运行**或
    **依赖掉线被暂停**（`blocked`）时，任务会**永远停在 `pending`** —— 从"队列里还有几条"
    这个读数上看，与"正常忙碌"**完全一样**，于是等待方（尤其 `--wait`，默认超时 **1 小时**）
    只会一路干等，**看起来就是卡死**，且没有任何原因提示。

    ⚠️ 语义边界：``alive is False`` 同时覆盖「心跳过期」与「从没写过心跳」——
    对"我要等 worker 干活"这个诉求而言两者等价（**都没人干**）。
    ``health=None`` ⇒ 自行取一次快照（调用方通常已有一份，传进来可避免重复读盘）。
    """
    h = worker_health() if health is None else health
    h = h or {}
    if h.get("alive") is False:
        return "清洗 worker 未在运行（心跳缺失或已过期）⇒ 入队的任务不会有人消费"
    if h.get("state") == HB_STATE_BLOCKED:
        return (
            f"清洗已暂停：{h.get('detail') or '依赖服务不可用'}"
            f"（worker 活着但不消费任务）"
        )
    return None


async def _heartbeat_loop(stop_event: asyncio.Event) -> None:
    """周期性写心跳（**独立任务**，与主循环解耦 —— 理由见 `HEARTBEAT_STALE_SECONDS`）。

    ``stop_event`` 置位后**再写一次** `stopped`：让界面**立刻**知道"服务已停"，
    不必等满 15s 的过期窗口（这是"给用户一条明确结论"，不是省 15s）。
    """
    while not stop_event.is_set():
        await asyncio.to_thread(_write_heartbeat)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            pass
    _set_state(HB_STATE_STOPPED)
    await asyncio.to_thread(_write_heartbeat)


def _maybe_unload_ocr_engine(max_idle_seconds: Optional[float] = None) -> None:
    """空闲分支里检查并卸载 OCR 引擎。

    阈值来源（**D28/P2 起可配**）：调用方从 DB 解析后传入 `max_idle_seconds`；
    传 ``None`` ⇒ 回落 `image.ocr_idle_unload_seconds()`（**环境变量 > 内置默认**），
    即与"DB 可配"之前**逐字相同**的行为。

    ⚠️ **只在空闲分支调用**：此刻确定没有 OCR 在跑 —— worker **顺序处理**，且 `D18`
    （上传路径去同步 OCR）之后**只有本进程会调 OCR** ⇒ 卸载不存在并发风险。
    ⚠️ 卸载的是**引擎**、**进程仍在** ⇒ 队列发现延迟仍是 3s，不牺牲响应性。
    """
    try:
        image_mod.unload_if_idle(max_idle_seconds)
    except Exception as e:  # noqa: BLE001  释放内存的机会成本不该影响清洗
        logger.warning("[ingest-worker] 引擎空闲卸载检查失败（继续运行）：%s", e)


def _ident_pid(ident: Optional[str]) -> Optional[int]:
    """从 worker 标识 ``<hostname>:<pid>`` 里取出 pid（取不到 ⇒ ``None``）。

    ⚠️ **从右侧切**（`rpartition(":")`）：格式一旦被改坏，右侧取 pid 的容错比左侧好
    （`worker_ident()` 的格式由既有注释与守卫用例钉住）。
    """
    if not ident:
        return None
    _host, _sep, tail = ident.rpartition(":")
    return int(tail) if tail.isdigit() else None


def _pid_alive(pid: int) -> bool:
    """判断**本机**某 pid 是否仍存活（跨平台）。

    ⚠️ **Windows 上绝不能用 `os.kill(pid, 0)` 做探测**：CPython 的 Windows 实现里，
    除 ``CTRL_C_EVENT`` / ``CTRL_BREAK_EVENT`` 外的任何 sig 都会走
    ``OpenProcess`` + **``TerminateProcess``** —— 那是**真把进程杀掉**，不是探测。
    故 Windows 分支改用 ``OpenProcess`` + ``GetExitCodeProcess``（``STILL_ACTIVE`` 判定），
    POSIX 分支才用标准的 ``os.kill(pid, 0)``（不存在抛 ``ProcessLookupError``）。

    ⚠️ **已知局限（pid 复用）**：旧进程死后 pid 若被新进程复用，会被判成"还活着"
    ⇒ 该任务的**启动回收不发生**，退回由运行期 15 分钟超时兜底。
    方向是**安全**的：宁可不回收，也不误抢别人的活。
    """
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - 平台分支（CI 跑 Linux）
        import ctypes

        _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        _STILL_ACTIVE = 259
        # `ctypes.WinDLL` 仅 Windows 存在（typeshed 按 sys.platform 分叉）：直接写会让
        # Linux（CI）的 mypy 报 attr-defined。用 getattr 取 —— 跨平台类型检查都能过；
        # 运行时本分支只在 os.name == "nt" 进入，Windows 上同样拿到 WinDLL。
        k32 = getattr(ctypes, "WinDLL")(  # noqa: B009 -- 见上注：Linux typeshed 无 WinDLL
            "kernel32", use_last_error=True
        )
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False                    # 打不开 ⇒ 进程不存在（或无权限，按不存在处理）
        try:
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                         # 存在，但当前用户无权限发信号 ⇒ 仍算存活
    except OSError:
        return False
    return True


def _dead_job_ids(
    rows: "Sequence", *, pid_alive: Optional[Callable[[int], bool]] = None
) -> list[int]:
    """从「本机 processing 任务」的 ``[(job_id, worker_ident), …]`` 里挑出**死任务** id。

    ⭐ 这是 `reclaim_stale(on_startup=True)` 的**判据核心**，刻意抽成纯函数以便单测 ——
    拆分出 worker 独立进程后，这一条判错的代价是**抢活**
    （重复计算，甚至并发写同一附件的块），必须有用例钉死。

    判死 = ① 标识里**解析不出 pid**（损坏 / 旧格式），**或** ② 该 pid 在本机**已不存在**。
    其余一律**不动** —— 宁可交给运行期 15 分钟超时兜底，也不误抢别人的活。
    """
    alive = pid_alive or _pid_alive
    dead: list[int] = []
    for jid, ident in rows:
        p = _ident_pid(ident)
        if p is None or not alive(p):
            dead.append(jid)
    return dead


async def reclaim_stale(
    db: AsyncSession, *, ident: Optional[str] = None, on_startup: bool = False
) -> int:
    """回收「死」的 ``processing`` 任务，返回回收条数。

    **两级语义**（据调研 §九）：

    - ``on_startup=True``（**启动时立即回收，零等待**）：回收「``worker`` 标识属于**本机**
      且**该进程已不存在**」的 ``processing`` 任务。
      ⭐ 2026-09-20 **进程拆分后判据升级**（原实现只看 ``hostname:`` 前缀，**已失效**）：
      拆分后**同一台机器上有两个进程**（web / worker），hostname **完全相同**
      ⇒ 只看前缀会把**另一个进程正在处理的任务**当成"死任务"抢回来重跑
      （重复计算，甚至并发写同一附件的块）。故现在必须**解析 pid 并做存活探测**
      —— 这正是 `worker_ident()` 注释里早就写下的那条"将来要改"。
      ⚠️ 由此本函数**只应由 worker 进程调用**（即 `run_worker` 里那两处）；
      **web 进程不得持此能力**，否则它会去抢 worker 的活。
    - ``on_startup=False``（**运行期超时回收，兜底**）：回收 ``processing`` 且 ``started_at``
      超时（15 分钟）的任务 —— 兜住「worker 卡死但进程还活着」与**其它实例崩溃**。
      ⚠️ 运行期**不按 hostname 过滤**（否则别的实例崩了就没人收）；靠长超时保证不误伤。
    """
    if on_startup:
        # 启动模式：**逐条按 pid 存活探测**（2026-09-20 改，理由见 docstring）。
        # ⚠️ 不能再写成一条 UPDATE：判据（pid 存活性）不在 SQL 里，必须逐条解析后探测。
        # ⚠️ **不叠加时间条件** —— 否则「刚跑 10 秒就热重载」留下的任务要再等满 15 分钟。
        host = socket.gethostname()
        rows = (
            await db.execute(
                select(IngestJob.id, IngestJob.worker).where(
                    IngestJob.status == INGEST_JOB_PROCESSING,
                    IngestJob.worker.like(f"{host}:%"),
                )
            )
        ).all()
        # 判死逻辑在 `_dead_job_ids`（纯函数，有用例钉住）；此处只负责查与改。
        dead_ids = _dead_job_ids(rows)
        n = 0
        if dead_ids:
            result = await db.execute(
                update(IngestJob)
                .where(IngestJob.id.in_(dead_ids))
                .values(status=INGEST_JOB_PENDING, worker=None)
            )
            n = result.rowcount or 0  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
        if n:
            logger.warning(
                "[ingest-worker] 回收 %d 个卡死的 processing 任务"
                "（启动时：本机且所属进程已不存在；本机 processing 共扫描 %d 条）",
                n, len(rows),
            )
        return n

    # 运行期模式：**不按 hostname 过滤**（否则**别的实例**崩了没人收），靠长超时保证不误伤。
    result = await db.execute(
        update(IngestJob)
        .where(
            IngestJob.status == INGEST_JOB_PROCESSING,
            IngestJob.started_at
            < datetime.now(timezone.utc) - timedelta(seconds=STALE_TIMEOUT_SECONDS),
        )
        .values(status=INGEST_JOB_PENDING, worker=None)
    )
    n = result.rowcount or 0  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
    if n:
        logger.warning(
            "[ingest-worker] 回收 %d 个卡死的 processing 任务（超时 >%ss）",
            n, STALE_TIMEOUT_SECONDS,
        )
    return n


def _pending_cond():
    """「可立即处理」的待办条件（``_has_pending`` 与 ``_claim_batch`` **共用**，勿写两份）。

    含退避调度判定：``next_run_at`` 为 NULL（未排期）或已到期
    （见 ``app/models/library.py::IngestJob.next_run_at``）。
    """
    return (
        IngestJob.status == INGEST_JOB_PENDING,
        (IngestJob.next_run_at.is_(None))
        | (IngestJob.next_run_at <= datetime.now(timezone.utc)),
    )


async def _has_pending(db: AsyncSession) -> bool:
    """是否还有可立即处理的待办任务。

    ⚠️ 作用**不只是省一次查询**：main 循环靠它决定「要不要做 embedding 自检」
    —— 没有待办时直接跳过自检 ⇒ **空闲期零 embedding 请求**。
    （原先每轮都自检，实测**空闲 10 秒就打 3 次请求**，持续无谓打扰 embedding 服务。）
    """
    row = (
        await db.execute(select(IngestJob.id).where(*_pending_cond()).limit(1))
    ).scalar_one_or_none()
    return row is not None


async def _claim_batch(db: AsyncSession, ident: str) -> list[int]:
    """抢占一批待办任务并**立即置为 processing**，返回 ``IngestJob.id`` 列表。

    ``FOR UPDATE SKIP LOCKED`` ⇒ 多 worker/多实例并发安全（各自取到不同任务，不重复处理）。
    ⚠️ 调用方**必须 commit**：行锁在事务提交后才释放，且 ``status`` 已变为 processing
    从而使其他 worker 不会重复取到（靠状态过滤而非锁）。
    """
    ids = (
        await db.execute(
            select(IngestJob.id)
            .where(*_pending_cond())
            .order_by(IngestJob.created_at)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)
        )
    ).scalars().all()
    if not ids:
        return []
    await db.execute(
        update(IngestJob)
        .where(IngestJob.id.in_(ids))
        .values(
            status=INGEST_JOB_PROCESSING,
            worker=ident,
            started_at=datetime.now(timezone.utc),
            error=None,
        )
    )
    await db.commit()
    return list(ids)


async def _finish_job(
    db: AsyncSession,
    job: IngestJob,
    att: Optional[Attachment],
    *,
    ok: Optional[bool] = None,
    error: Optional[str] = None,
) -> None:
    """按处理结果推进任务状态（成功 / 重试 / 终失败）。

    ``ok=None`` 时**由附件状态推断**（全流程路径的既定判据：附件被置 ``done``/``skipped`` 即成功）。

    ⚠️ ``vectors_only`` 任务**必须显式传 ``ok``**：它刻意**不改** ``att.clean_status``
    （文本没变，状态本就该保持 ``done``）⇒ 若沿用「看附件状态」的推断，
    **重算失败也会被判成功**（任务静默丢失，且不会重试）。这是本函数保留 ``ok`` 的唯一理由。
    """
    if ok is None:
        ok = att is not None and att.clean_status in (CLEAN_DONE, CLEAN_SKIPPED)
    if ok:
        job.status = INGEST_JOB_DONE
        job.finished_at = datetime.now(timezone.utc)
        job.next_run_at = None
        return

    job.attempts = (job.attempts or 0) + 1
    short = error or (att.clean_error if att is not None else None) or "未知错误"
    job.error = short[:1000]
    if job.attempts >= MAX_ATTEMPTS:
        job.status = INGEST_JOB_FAILED
        job.finished_at = datetime.now(timezone.utc)
        job.next_run_at = None
        logger.warning(
            "[ingest-worker] 任务 #%s 达重试上限（%d 次）置 failed：%s",
            job.id, job.attempts, short,
        )
        return
    # 指数退避后重试（据 pgqueuer 的 exponential backoff，见调研 §九-4）
    wait = min(BACKOFF_BASE_SECONDS * (2 ** (job.attempts - 1)), BACKOFF_MAX_SECONDS)
    job.status = INGEST_JOB_PENDING
    job.next_run_at = datetime.now(timezone.utc) + timedelta(seconds=wait)
    logger.info(
        "[ingest-worker] 任务 #%s 第 %d 次失败，%ds 后重试：%s",
        job.id, job.attempts, wait, short,
    )


async def _process_one(db: AsyncSession, job_id: int) -> None:
    """处理单个任务（含附件加载与状态推进）。"""
    job = await db.get(IngestJob, job_id)
    if job is None:
        return
    # 心跳里带上"正在处理哪个附件" —— 用户看到「清洗服务运行中」时能知道**在跑哪个文件**
    # （也是"卡住但没死"与"正常处理中"的唯一区分依据）。调用方负责跑完后置回 idle。
    _set_state(HB_STATE_BUSY, attachment_id=job.attachment_id)
    att = await db.get(Attachment, job.attachment_id)
    if att is None:
        # 附件已被删（FK 是 CASCADE，正常不会出现；防御性处理）
        job.status = INGEST_JOB_DONE
        job.finished_at = datetime.now(timezone.utc)
        # 🔴 审计 P1-3（2026-10-03 修复）：此处原先直接 `return`，**跳过了函数末尾唯一的
        #    `await db.commit()`** ⇒ `status="done"` 只改了 ORM 对象，随 `async with
        #    SessionLocal()` 退出被回滚 ⇒ 该 job 永远停在 `processing`。
        #    注释自称「FK 是 CASCADE，正常不会出现」—— 但**防御性分支写错了就是防御性失效**：
        #    回收判据按 pid 存活扫描，而 worker 进程**仍活着** ⇒ `reclaim_stale` 判为「活任务」
        #    不回收；只能等运行期 15 分钟兜底，期间前端一直显示「处理中」。
        await db.commit()
        logger.info(
            "[ingest-worker] 任务 #%s 的附件 #%s 已不存在，标记为 done（已提交）",
            job.id, job.attachment_id,
        )
        return

    cfg = await embed_mod.resolve_config(db)
    # 按任务粒度分派（迁移 0056）。⚠️ 两条路径**成功判据不同**：
    #   - 全流程：由附件最终状态推断（done/skipped 即成功）；
    #   - 只重算向量：**显式**按是否抛异常判定 —— 它不动 clean_status，
    #     沿用状态推断会把失败静默判成功（见 `_finish_job` 说明）。
    if job.mode == JOB_MODE_VECTORS_ONLY:
        err: Optional[str] = None
        # 开工留痕：把「哪条 job 处理哪个附件」写进日志。没有这行时，事后只能靠
        # `started_at/finished_at` 反推，且**无法区分「挑中 0 块」与「挑了但写失败」**。
        logger.info(
            "[ingest-worker] 任务 #%s 开始（只重算向量）：附件 #%s（%s）",
            job.id, att.id, att.original_name or "",
        )
        try:
            await pipeline.reembed_attachment(db, att, cfg)
        except Exception as e:  # noqa: BLE001  最后兜底 ⇒ 交 _finish_job 走退避重试
            err = f"{type(e).__name__}: {e}"[:1000]
            logger.exception("[ingest-worker] 任务 #%s（只重算向量）未捕获异常", job.id)
        await _finish_job(db, job, att, ok=err is None, error=err)
    else:
        att_id = att.id
        try:
            await pipeline.process_attachment(db, att, cfg, worker=job.worker)
            await _finish_job(db, job, att)
        except Exception as e:  # noqa: BLE001  pipeline 内部已消化异常，此处为最后兜底
            # B2-01：DB 异常后会话可能已 aborted ⇒ 先回滚，再重取 att/job 写失败态
            #   （否则 commit 抛 PendingRollbackError，任务卡 processing 且失败原因丢失）
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001
                logger.warning("[ingest-worker] 任务 #%s 失败后回滚异常", job_id, exc_info=True)
            fresh_att = await db.get(Attachment, att_id)
            fresh_job = await db.get(IngestJob, job_id)
            if fresh_att is None or fresh_job is None:
                logger.exception("[ingest-worker] 任务 #%s 处理异常且记录已不可用", job_id)
                return
            fresh_att.clean_status = CLEAN_FAILED
            fresh_att.clean_error = f"{type(e).__name__}: {e}"[:1000]
            logger.exception("[ingest-worker] 任务 #%s 处理时未捕获异常", job_id)
            await _finish_job(db, fresh_job, fresh_att)

    await db.commit()


async def run_worker(stop_event: asyncio.Event) -> None:
    """worker 主循环（由 ``app/lifespan.py`` 在 startup 时创建、shutdown 时置停止位）。

    **优雅停机**：收到 ``stop_event`` 后**不打断**正在处理的附件，等它跑完再退出
    ⇒ 正常重启（SIGTERM）可做到**零重跑**（与两级回收共同构成兜底，见 ``reclaim_stale``）。
    """
    ident = worker_ident()
    logger.info(
        "[ingest-worker] 启动（标识 %s；轮询 %.0fs / 批量 %d / 重试上限 %d）",
        ident, POLL_INTERVAL_SECONDS, BATCH_SIZE, MAX_ATTEMPTS,
    )

    # ⭐ 心跳（P4）：**先落一次**再起周期任务 —— 否则从启动到首次心跳之间，
    #    界面会短暂显示「清洗服务未运行」（用户刚重启就看到红灯，是最伤信任的一类假警报）。
    _set_state(HB_STATE_STARTING)
    await asyncio.to_thread(_write_heartbeat)
    hb_task = asyncio.create_task(_heartbeat_loop(stop_event))

    # 启动时立即回收本机遗留的死任务（零等待，见 reclaim_stale 注释）
    try:
        async with SessionLocal() as db:
            await reclaim_stale(db, ident=ident, on_startup=True)
            await db.commit()
    except Exception as e:  # noqa: BLE001  回收失败不阻断 worker 启动
        logger.warning("[ingest-worker] 启动回收失败（继续运行）：%s", e)

    rounds_since_gc = 0
    while not stop_event.is_set():
        try:
            # 1) 配置每轮重解析 ⇒ 界面上改 embedding 配置**即时生效**（无需重启）
            async with SessionLocal() as db:
                cfg = await embed_mod.resolve_config(db)
                # OCR 组参数（**D28/P2**）：**只在引擎已加载时**才查配置 ——
                # 引擎没加载就没什么可卸载，省掉空闲期每轮一次无谓查询。
                # ⚠️ 取不到 ⇒ None ⇒ `unload_if_idle` 回落「环境变量 > 内置默认」，
                #    与"DB 可配"之前的行为**逐字相同**（坏配置不得影响清洗）。
                ocr_idle_limit: Optional[float] = None
                if image_mod.ocr_engine_loaded():
                    try:
                        ocr_idle_limit = (
                            await image_mod.resolve_config(db)
                        ).idle_unload_seconds
                    except Exception as e:  # noqa: BLE001
                        logger.warning(
                            "[ingest-worker] OCR 组配置解析失败，回落环境变量/默认：%s", e
                        )
                if not cfg.enabled:
                    # embedding 未启用 ⇒ 不消费任务（属"正常配置"，界面另有「向量化未启用」分支；
                    # ⚠️ 这里**不报 blocked** —— blocked 的语义是"该干活却干不了"，是异常）
                    _set_state(HB_STATE_IDLE)
                    _maybe_unload_ocr_engine(ocr_idle_limit)
                    await _idle(stop_event, EMBED_UNAVAILABLE_RETRY_SECONDS)
                    continue

                # 2) **无待办则直接空闲** —— 避免空闲期每轮都做 embedding 自检
                #    （实测空闲 10s 就打了 3 次请求，见 _has_pending 注释）。
                if not await _has_pending(db):
                    _set_state(HB_STATE_IDLE)
                    # ⭐ 空闲 = 卸载 OCR 引擎的唯一时机（省内存；下次用自动重建）。
                    #    放在这里而不是"每轮无条件"，因为只有这条分支能保证没有 OCR 在跑。
                    _maybe_unload_ocr_engine(ocr_idle_limit)
                    await _idle(stop_event, POLL_INTERVAL_SECONDS)
                    continue

                # 3) 有任务才做可用性自检：**不可用时不消费任务**，避免把任务误判为失败
                probe = await embed_mod.probe(cfg)
                if not probe.ok:
                    logger.warning(
                        "[ingest-worker] embedding 服务不可用，暂不消费任务（%ds 后重试）：%s",
                        int(EMBED_UNAVAILABLE_RETRY_SECONDS), probe.error,
                    )
                    # ⭐ 必须上报（P4）：这是"worker 活着但干不了活"—— 只打日志时，
                    #    界面会一直显示「⏳ 向量化中」（pending 不降），把"卡住"伪装成"正在干活"。
                    _set_state(HB_STATE_BLOCKED, detail=f"清洗依赖的 AI 服务不可用：{probe.error}")
                    await _idle(stop_event, EMBED_UNAVAILABLE_RETRY_SECONDS)
                    continue

                # 4) 运行期兜底回收（每 ~10 轮做一次，避免每轮都写库）
                rounds_since_gc += 1
                if rounds_since_gc >= 10:
                    rounds_since_gc = 0
                    await reclaim_stale(db, on_startup=False)
                    await db.commit()

                # 5) 抢任务
                job_ids = await _claim_batch(db, ident)

            # 6) 处理（**顺序**，不并发 —— 保前台，见模块 docstring）
            if not job_ids:
                _set_state(HB_STATE_IDLE)
                _maybe_unload_ocr_engine(ocr_idle_limit)
                await _idle(stop_event, POLL_INTERVAL_SECONDS)
                continue
            for idx, jid in enumerate(job_ids):
                if stop_event.is_set():
                    # 🔴 审计 P4-7（2026-10-03 修复）：停机时把**本批剩余的全部** job
                    #   放回 pending。原实现只放回**当前**这个 `jid` 就 `break`
                    #   ⇒ 同批已 `_claim_batch` 抢占（状态置 processing）、但还没轮到处理的
                    #   其余 job 被**永久留在 processing**。
                    #   为何永久：回收判据 `reclaim_stale` 按「worker 进程是否存活」扫描
                    #   （见 `reclaim_stale` docstring），而本进程**仍在运行**（只是收到停机请求）
                    #   ⇒ 不满足回收条件 ⇒ 只能等 `next_run_at` 的兜底超时。
                    #   ⇒ 一次停机会静默「吃掉」最多 `BATCH_SIZE - 1` 个任务。
                    rest = list(job_ids[idx:])
                    async with SessionLocal() as db:
                        await db.execute(
                            update(IngestJob)
                            .where(
                                IngestJob.id.in_(rest),
                                IngestJob.status == INGEST_JOB_PROCESSING,
                            )
                            .values(status=INGEST_JOB_PENDING, worker=None)
                        )
                        await db.commit()
                    logger.info(
                        "[ingest-worker] 停机：已把本批剩余 %d 个任务放回 pending（%s）",
                        len(rest), rest,
                    )
                    break
                async with SessionLocal() as db:
                    await _process_one(db, jid)
                # 一批跑完可能还有剩余 ⇒ 显式回到 idle（状态由 `_process_one` 置 busy）
                _set_state(HB_STATE_IDLE)
        except asyncio.CancelledError:
            logger.info("[ingest-worker] 收到取消信号，退出")
            raise
        except Exception as e:  # noqa: BLE001  主循环绝不因单轮异常而退出
            logger.exception("[ingest-worker] 主循环异常（%.0fs 后继续）：%s", POLL_INTERVAL_SECONDS, e)
            await _idle(stop_event, POLL_INTERVAL_SECONDS)

    # 正常退出（stop_event 置位）：停心跳并留下一条明确的 stopped 记录。
    # ⚠️ 心跳任务自己也会写一次 stopped（见 `_heartbeat_loop`），此处是**兜底**
    #    （覆盖"主循环因异常退出"这类不走 stop_event 的路径）。
    hb_task.cancel()
    try:
        await hb_task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001  收尾不阻断停机
        pass
    _set_state(HB_STATE_STOPPED)
    await asyncio.to_thread(_write_heartbeat)
    logger.info("[ingest-worker] 已停止（标识 %s）", ident)


async def _idle(stop_event: asyncio.Event, seconds: float) -> None:
    """可被 ``stop_event`` 立刻打断的等待（比 ``sleep`` 响应停机快得多）。"""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


def _opt_out_windows_power_throttling() -> None:  # pragma: no cover - Windows 进程级行为
    """**Windows 混合架构 CPU（P/E 核）修复**（D23 根因，2026-09-20 结案；
    法证全程见 ``docs/INGEST_OCR_SLOW_FORENSICS.md``）。

    **根因**：本机 i7-12700KF = 8 性能核 + 4 能效核（20 逻辑处理器）。worker 是
    **无窗口后台进程**，Windows 的 Thread Director / 电源节流启发式把它的线程
    调度到 **4 个 E 核** ⇒ onnxruntime 并行度从 ~14 核（P）塌缩到 ~3.5 核
    （= 4 个 E 核，无超线程），26MP 图 OCR 从 ~3.5s 退化到 >30s 超时降级
    （附件「已清洗」却搜不到字）；进程内一切计算同慢 7–17×（纯 Python / numpy）。
    独立进程（前台 shell 直接启动）不受影响 —— 这正是排查被长期误导的原因。
    ⚠️ 「线程预算压低并行度」假设（报告 §6.1）**证伪**：3.5 ≈ 4 是 E 核数的巧合。

    **修复**：``SetProcessInformation(ProcessPowerThrottling, ControlMask=1, StateMask=0)``
    显式声明「全速执行」⇒ 线程调度回 P 核。实测（2026-09-20）：对运行中 worker
    设置后，同一张图（#74）从「>30s 超时、降级 88–120 字符」恢复为
    「无超时、1459 字符 → 4 块正常入库」。

    ⚠️ 只在 ``main()`` 调用、且只此一处：进程级一次设置覆盖之后创建的全部线程；
    OCR 的唯一调用方是本 worker（D18 后）。非 Windows 直接跳过（生产是 Linux/Docker）。

    ⚠️ **实现已抽到 ``app/perf_power.py``**（2026-09-22）：测试侧（pytest 并行前的
    ``tests/conftest.py`` 导入期）需要同一份退避逻辑 —— 抄一份到这里会变成"两处实现、
    改一处另一处失效"。本函数只保留**日志措辞**（应用侧的角色/等级上下文），
    底层 ctypes 调用与状态判定在真源模块里。
    """
    status, detail = perf_power.opt_out_power_throttling()
    if status == perf_power.STATUS_OK:
        logger.info("[perf] 已显式退出 Windows 电源节流（EcoQoS）⇒ 线程调度到性能核（混合 CPU 修复，D23）")
    elif status == perf_power.STATUS_FAIL:
        logger.warning("[perf] 退出电源节流失败（%s）；混合 CPU 上 OCR 可能仍被压到能效核", detail)
    # STATUS_SKIP（非 Windows）：静默 —— 生产是 Linux/Docker，属正常路径，不该刷警告


def main() -> None:  # pragma: no cover - 独立进程入口（手工调试 / 容器）
    """**独立进程入口**：``python -m app.ingest.worker``。

    本进程只消费 ``ingest_jobs`` 队列（**DB 即队列**），**不监听任何端口**；
    与 web 进程的分工见 ``docs/INGEST_PROCESS_SPLIT_PLAN.md``。
    ⚠️ 模块 docstring 里"生产走 in-process"那句已**过期** —— 现在两种形态都支持：
    in-process（默认；由 ``lifespan`` 按 ``SSR_RUN_INGEST_WORKER`` 决定）
    或本入口起的独立进程（启动脚本把该开关设 0）。

    ⚠️ **三条纪律**，每条都对应一次实机事故：

    1. **角色必须最先定，且要重置日志状态**：日志文件名是按 ``SSR_LOG_PREFIX``
       **函数内求值**的，但本模块在 **import 时**就会经 `get_logger` 建立日志
       （其兜底分支见 root 无 handler 就会 `setup_logging()`）⇒ 那一刻角色还是默认的
       ``app``，且 ``_ROOT_DONE`` 会把它锁死 —— 于是"设了环境变量却不生效"。
       故这里：先设环境变量 → `_reset_state()` 清锁 → 重装（`force=True` 换掉 root 旧 handler）。
       ⚠️ **推荐路径仍是由启动脚本设该环境变量**（更早、更明确）；这里只是兜底，
       保证"直接手工跑本模块"也不会写错文件。
    2. **必须处理 SIGTERM**：容器停机的信号是 SIGTERM（**不是** KeyboardInterrupt），
       不处理就是"跑一半被强杀" ⇒ 当前附件白跑。复用 `run_worker` 的 stop_event 语义
       ⇒ 「当前附件跑完即退、未开始的放回 pending」，与 lifespan 的 in-process 启停**同一套**。
       ⚠️ ``docker stop`` 默认只给 **10s** 宽限，而单附件实测最长约 9.7s
       ⇒ 生产侧须把 ``stop_grace_period`` 提到 30s（属 P3 部署项）。
    3. **审计行必须留痕**：角色 / pid / 等级 / 线程预算 —— 否则事后无法判断
       "这个进程到底带没带配置"（当天已因缺这行踩过一次无法归因）。
    """
    # ① 角色最先定（见 docstring 纪律 1）
    os.environ.setdefault("SSR_LOG_PREFIX", "worker")
    logging_utils._reset_state()
    logging_utils.setup_logging()
    # ⚠️ import 时 `get_logger` 已按**当时**的配置设过本 logger 的等级 ⇒ 按现配置重设一次，
    #    否则 `SSR_LOG_LEVEL=DEBUG` 对 worker 进程不生效（logger 自己卡在 INFO）。
    logging.getLogger("app.ingest.worker").setLevel(logging_utils.log_level())
    logging_utils.log_startup_banner("worker")
    # ⓪ Windows 混合 CPU（8P+4E）：先退出 EcoQoS 再起任何计算线程（D23 根因修复）
    _opt_out_windows_power_throttling()

    # ② 信号 → stop_event（见 docstring 纪律 2）
    stop = asyncio.Event()

    def _on_signal(signum, _frame):
        logging.getLogger("app.ingest.worker").warning(
            "[ingest-worker] 收到信号 %s ⇒ 优雅退出（当前附件跑完即退，未开始的放回 pending）",
            signum,
        )
        stop.set()

    for _name in ("SIGINT", "SIGTERM"):
        _sig = getattr(signal, _name, None)
        if _sig is None:
            continue
        try:
            signal.signal(_sig, _on_signal)
        except (ValueError, OSError):
            # 非主线程注册 / 平台不支持 ⇒ 退化为 KeyboardInterrupt 兜底，**不阻断启动**
            pass

    try:
        asyncio.run(run_worker(stop))
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":  # pragma: no cover
    main()
