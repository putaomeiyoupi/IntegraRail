"""异常处理器（2026-09-11 审计批次 B：从 ``app/main.py`` 拆出）。

⚠️ ``register(app)`` 必须在 ``app = FastAPI(...)`` 之后调用（见 ``register`` docstring）。

命名沿革：本模块的分派函数原名 ``_db_input_error_handler``；2026-09-23 起它不再只管
「输入越界」（新增超时与 DB 暂不可用两档）⇒ 改名 ``_db_error_handler``。改名同时更新了
引用它的两处守卫用例（``test_p1_hardening.py`` / ``test_audit_batch_a_config_logging.py``）
与 ``test_app_assembly_order.py`` 的注册表断言。
"""
import re
from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

from .config import settings
from .logging_utils import _startup_logger, logger

# ------------------------- DB 层异常 -> HTTP 语义：按 sqlstate 分派 -------------------------
# 三档；**未列入的一律上抛**，由兜底 handler 转 500（保持「这是 bug / 业务冲突」的红色信号）：
#   class 22 = data_exception  → 422  输入越界（2026-09-11 批次 B）
#   57014    = query_canceled  → 503  语句超时（`R-0044`，2026-09-23）
#   class 08 / 57P01 / 57P03   → 503  DB 暂不可用（`R-0098`，2026-09-23）
#
# ⚠️ 为什么用 503 而不是 504（用户 2026-09-23 拍板）：
#   504（Gateway Timeout）的语义是「**上游/代理**未及时响应」，而本项目 DB 是同进程依赖、
#   前面没有网关 ⇒ 用它等于自比为代理，会把排障方向带偏。503（Service Unavailable）
#   表达「服务器此刻无法完成该请求」，正对。
#   408（Request Timeout）更不对：它指向**客户端**没在时限内发完请求。
# ⚠️ 刻意**不发** ``Retry-After`` 头：超时/故障的恢复时间不可预测，凭猜测给一个值比不给更糟
#   （调用方会把它当成承诺）。重试时机交给调用方既定的退避策略。
#
# —— 以下三条实测结论，改这段之前必须看，否则会写出「看着对但不生效」的代码 ——
#   1) 本项目 asyncpg + SQLAlchemy 2.0 组合下，22001/22003/22P02 **以及 57014** 抛出的都是
#      **sqlalchemy.exc.DBAPIError 基类本身**，不是各自语义的子类（DataError 未映射；
#      QueryCanceledError 同样未映射）。原因见 sqlalchemy/dialects/postgresql/asyncpg.py 的
#      _asyncpg_error_translate：它只映射了 IntegrityConstraintViolationError /
#      SyntaxOrAccessError 等少数几支，其余沿 MRO 回退命中 PostgresError -> 通用 Error
#      -> DBAPIError。所以 handler 必须注册在 DBAPIError 上，并**在内部按 sqlstate 分派**
#      （Starlette 按异常 MRO 查 ``app.exception_handlers`` 这张 dict，同类只能有一个 handler
#      ⇒ 无法为「超时」单独注册第二个函数）。
#      57014 的实测取证（2026-09-23）：server_settings statement_timeout=50ms + select pg_sleep(1)
#      ⇒ 异常类型 DBAPIError、MRO=DBAPIError > StatementError > SQLAlchemyError、
#      orig 类型 sqlalchemy.dialects.postgresql.asyncpg.Error、sqlstate=pgcode=57014。
#   2) PG 的报错文案会随服务端 lc_messages 本地化，本机实测为中文。因此**不能靠英文关键词判定**，
#      必须以 sqlstate 为准；关键词只作为拿不到 sqlstate 时的兜底，且中英文都要列
#      （⚠️ 关键词兜底**只对输入越界档**生效 —— 无法从文案可靠区分「超时」与「连不上」，
#      乱猜会把排障方向带偏，故那两档只认 sqlstate）。
#   3) SQLAlchemy 的 asyncpg 适配层会把原始异常类名拼进 message（形如
#      "<class 'asyncpg.exceptions.StringDataRightTruncationError'>: 值太长了(5)"）。
#      这串类名对最终用户毫无意义，回给前端前先剥掉，只留可读的 PG 原文。
_PG_DATA_EXCEPTION_CLASS = "22"
#: ⚠️ 刻意**不带** `_PG_` 前缀：这份清单是「**拿不到 sqlstate** 时」的兜底（非 PG 驱动 /
#: 包装异常），与 SQLSTATE 分类无关。
_INPUT_ERROR_KEYWORDS = (
    "value too long", "too long", "out of range", "numeric field overflow",
    "invalid input syntax", "字段溢出", "值太长", "超出范围", "无效的类型",
)
_PG_QUERY_CANCELED = "57014"
#: 「数据库暂时不可用」族：class 08 连接异常 + 57P01 管理员关闭 / 57P03 暂不可连接。
#: 语义 = **重试可能成功**，且与用户输入无关。刻意**不**含 08004（服务端拒绝连接，
#: 多为配置/鉴权错误 ⇒ 属运维配置问题，应保持 500 让人去查）。
_PG_UNAVAILABLE_STATES = ("08001", "08003", "08006", "57P01", "57P03")
_ORIG_TYPE_PREFIX = re.compile(r"^<class '[^']+'>:\s*")

# F-009：输入越界类 DB 错误统一返回的通用文案；原始 PG 报错只经 logger 留服务端，不回前端。
_GENERIC_INPUT_ERROR_MSG = "输入数据超出字段允许范围，请检查数值/文本长度"
# 503 两档的通用文案（同样只留服务端原始报错，不回前端）。
_GENERIC_UNAVAILABLE_MSG = "数据库暂时不可用，请稍后重试"

#: CHECK 约束违反（含 0091 的数量链延迟约束触发器，它以 23514 抛出）。
#: 语义 = 「本次写入会让数据处于非法状态，已被拒绝」⇒ **409**（与当前状态冲突），
#: 不是 500（服务端没坏）、也不是 422（输入单个字段本身没问题，是组合不成立）。
_PG_CHECK_VIOLATION = "23514"
_GENERIC_CHAIN_MSG = (
    "该操作会使数据不满足一致性约束（如数量关系：计划 ≥ 已下单 ≥ 已到货 ≥ 已移交、"
    "已计价 ≤ 计划），已被数据库拒绝。请刷新后重试；若持续出现请联系管理员。"
)


def _req_log_ctx(request) -> tuple:
    """取 ``(request_id, path)`` 供服务端日志关联（审计批次 A1）。

    让三档分支的日志字段口径一致，线上可按 request_id 串起完整链路。

    ⚠️ 必须容忍 ``request=None``：既有用例（``test_p1_hardening.py`` /
    ``test_security_hardening.py``）会**直接以 ``None`` 调用**本模块的 exception handler
    做单测，直接取 ``request.state`` 会 AttributeError。故一律走双层 ``getattr`` 兜底。
    """
    return (
        getattr(getattr(request, "state", None), "request_id", None),
        getattr(getattr(request, "url", None), "path", None),
    )


#: class 22 等「被掩码」的数据库错误里，asyncpg 会在**原生异常对象**上带出结构定位字段。
#: ⚠️ 只写服务端日志，**绝不回客户端** —— 泄露表名/列名/约束名等于给攻击者画库结构。
_DB_LOCATOR_ATTRS = ("table_name", "column_name", "constraint_name", "datatype_name")


def db_error_locator(exc: DBAPIError) -> str:
    """从原生异常里取结构性定位信息，拼成 ``table_name=… column_name=…``（无则空串）。

    R-0266 的教训：422 只回「输入数据超出字段允许范围」，日志里也只有 PG 原文，
    **看不出是哪张表哪一列** ⇒ 排查只能靠猜（当时靠手工造 24 位编码才定位到自然排序）。
    asyncpg 对 22001/22003/23502 等会给 ``column_name`` / ``table_name`` / ``constraint_name``，
    取到就写进日志；取不到（伪造异常、非 PG 驱动）返回空串，不编造。
    """
    orig = getattr(exc, "orig", None)
    parts = []
    for attr in _DB_LOCATOR_ATTRS:
        val = getattr(orig, attr, None)
        if val:
            parts.append(f"{attr}={val}")
    return " ".join(parts)


def read_sqlstate(exc: DBAPIError) -> str:
    """读 SQLSTATE；拿不到时返回空串（**不猜**）。

    先 ``sqlstate`` 再 ``pgcode``：asyncpg 原生异常带前者，PG 官方驱动带后者。
    """
    orig = getattr(exc, "orig", None)
    return str(getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None) or "")


def timeout_message(statement_timeout_ms: Optional[int] = None) -> str:
    """语句超时的可读文案 —— 能拿到配置值就写出来（用户才知道「多久算超时」）。

    ``statement_timeout_ms <= 0`` 表示该开关**未开启**；此时 57014 仍可能出现
    （客户端取消查询 / ``pg_cancel_backend`` 主动取消），故不写具体上限、只说被取消。
    """
    ms = statement_timeout_ms
    if ms is None:
        ms = int(getattr(settings, "db_statement_timeout_ms", 0) or 0)
    if ms <= 0:
        return "查询执行超时，已被数据库取消，请缩小查询范围或稍后重试"
    if ms % 1000 == 0:
        return "查询执行超时（数据库语句超时上限 %d 秒），请缩小查询范围或稍后重试" % (ms // 1000)
    return "查询执行超时（数据库语句超时上限 %.1f 秒），请缩小查询范围或稍后重试" % (ms / 1000.0)


def classify_db_error(sqlstate: str, msg: str) -> Optional[tuple]:
    """按 SQLSTATE 分派 → ``(状态码, 回前端的通用文案, 日志用中文短语)``；未列入返回 None。

    抽成**纯函数**是为了可单测（不必构造 Request / 跑 async）。判定顺序即优先级。
    """
    if sqlstate.startswith(_PG_DATA_EXCEPTION_CLASS) or (
        # 仅在完全拿不到 sqlstate 时才退化到文本匹配，避免误伤 23505 等有明确编码的错误
        not sqlstate and any(k in msg.lower() for k in _INPUT_ERROR_KEYWORDS)
    ):
        return 422, _GENERIC_INPUT_ERROR_MSG, "输入越界"
    if sqlstate == _PG_QUERY_CANCELED:
        return 503, timeout_message(), "语句超时"
    if sqlstate == _PG_CHECK_VIOLATION:
        # 0091 的数量链触发器 + 既有的 status CHECK 都走这里。顺序放在 422 之后、
        # 503 之前：23514 属 class 23（完整性），不是 class 22（数据异常），不会误撞上面那档。
        return 409, _GENERIC_CHAIN_MSG, "一致性约束（数量链/枚举）"
    if sqlstate in _PG_UNAVAILABLE_STATES:
        return 503, _GENERIC_UNAVAILABLE_MSG, "暂不可用"
    return None


async def _db_error_handler(request: Request, exc: DBAPIError):
    """把 DB 层异常按 **sqlstate** 翻译成合适的 HTTP 语义；未列入的一律上抛（仍是 500）。

    - 422：class 22 输入越界（既有行为，**逐字未动**）；
    - 503：57014 语句超时（`R-0044`）、class 08 / 57P01 / 57P03 DB 暂不可用（`R-0098`）；
    - 其余（class 23 唯一键冲突 / class 42 列名写错 / 连接池耗尽…）**继续上抛** ——
      那些是业务冲突或代码 bug，必须保持红色，绝不能被这里吞成「看起来正常」的 4xx/5xx。

    三档都只回**通用文案**，原始 PG 报错经 ``_startup_logger().warning`` 仅留服务端
    （带 request_id / path），既不泄露表结构与约束细节、又保证线上可定位。
    """
    sqlstate = read_sqlstate(exc)
    msg = str(getattr(exc, "orig", None) or exc)
    verdict = classify_db_error(sqlstate, msg)
    if verdict is None:
        raise exc  # 未列入 ⇒ 照常上抛，由 _unhandled_exception_handler 转 500

    status, detail, phrase = verdict
    rid, path = _req_log_ctx(request)
    locator = db_error_locator(exc)
    # trace_id 就是 X-Request-ID（中间件对**所有**响应回带该头，含异常响应）⇒ 用户报错时
    # 从「网络」面板即可取到，运维按它在日志里反查这一条。
    _startup_logger().warning(
        "DB %s（trace_id=%s, path=%s, sqlstate=%s%s，已向客户端返回通用 %s）：%s",
        phrase, rid or "-", path, sqlstate or "无",
        (" " + locator) if locator else "",
        status, _ORIG_TYPE_PREFIX.sub("", msg).strip(),
    )
    return JSONResponse(status_code=status, content={"detail": detail})


async def _unhandled_exception_handler(request: Request, exc: Exception):
    """兜底：未预期异常统一回 JSON 500（审计 P2，替代 Starlette 默认 500 HTML）。

    - 完整 traceback 留服务端日志（logger.error + exc_info），并带 request_id/path 便于关联；
    - 客户端只收到统一 JSON，不泄露堆栈/内部细节；
    - DBAPIError / HTTPException 等已注册的更具体 handler 优先
      （Starlette 按异常 MRO 查找注册表），不受本兜底影响。
    """
    rid, path = _req_log_ctx(request)
    logger.error(
        "未捕获异常（request_id=%s, path=%s）: %s",
        rid, path, exc,
        exc_info=exc,
    )
    # 2026-12-03（R-0291 P3-B 排障教训）：文案保持通用（不泄露堆栈），但把请求编号带给客户端。
    #   此前 detail 恒为「服务器内部错误」，用户只能截图这句话，运维只能靠时间点猜日志；
    #   而现在这一条编号在中间件的 X-Request-ID 与日志里都存在，一问一答即可定位。
    #   ⚠️ 编号是随机 hex，不含业务信息；不要在这里塞异常类名或 SQL。
    detail = f"服务器内部错误（请求编号 {rid}）" if rid else "服务器内部错误"
    return JSONResponse(status_code=500, content={"detail": detail})


def register(app) -> None:
    """注册异常处理器（须在 ``app`` 实例创建之后调用）。

    ⚠️ 这里用 ``app.add_exception_handler`` 而**不是** ``@app.exception_handler`` 装饰器：
    装饰器要求 ``app`` 在**本模块 import 时**就已存在，而 ``main.py`` 是先 import 本模块、
    再创建 app 的。两者写入的是**同一个** ``app.exception_handlers`` 映射，行为等价
    （既有用例断言的 ``app.exception_handlers.get(DBAPIError) is _db_error_handler``
    对两种写法都成立）。

    ⚠️ 注册顺序无关紧要：Starlette 按异常 MRO 查找，注册表是 dict 而非链。
    ⚠️ **一个异常类型只能有一个 handler**（后者覆盖前者）—— 所以超时/不可用**不可能**
    单独注册第二个函数，只能在 ``_db_error_handler`` 内部按 sqlstate 分派。
    """
    from .domain_errors import DomainError

    app.add_exception_handler(DBAPIError, _db_error_handler)
    # R-0330：service 层只抛 DomainError，这里统一翻译（必须在 Exception 兜底之前语义上成立）
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)

# ------------------------- 领域异常 -> HTTP（R-0330） -------------------------
# service 层不 import fastapi，只抛 DomainError；这里统一翻译。
# ⚠️ 注册顺序无关（Starlette 按异常类型查表，不是按注册先后），但必须**早于**
#    兜底 `Exception` handler 被匹配 —— 子类优先，所以 DomainError 一定能接住。
async def _domain_error_handler(request: Request, e) -> JSONResponse:
    """DomainError -> HTTP（状态码与 detail 文案原样透出，前端分支不用改）。"""
    return JSONResponse(status_code=getattr(e, "status", 400), content={"detail": getattr(e, "message", str(e))})
