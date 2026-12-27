"""HTTP 中间件与 CORS 白名单（2026-09-11 审计批次 B：从 ``app/main.py`` 拆出）。

⚠️ **注册顺序 = 安全边界，不得调整**。Starlette 的 ``add_middleware`` 是**后加的先执行**，
``register()`` 把 4 个注册集中在本模块一处，顺序与原 ``main.py`` 逐字一致：

    注册顺序：CORS → GZip → SecurityHeaders → RequestId
    执行顺序：RequestId（最外层）→ SecurityHeaders → GZip → CORS（最内层）

⚠️ ``register(app)`` 必须在 ``app = FastAPI(...)`` 之后调用 —— handler 需要 app 实例已存在。
这正是拆出模块后**不在 import 时用装饰器**、而统一暴露 ``register(app)`` 的原因。
"""
from starlette.types import ASGIApp
import uuid
from urllib.parse import parse_qs

from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from .config import ENV_DEVELOPMENT, resolved_environment, settings
from .logging_utils import _startup_logger


# ------------------------- 安全响应头中间件（F-007，最外层注册） -------------------------
def _security_send_wrapper(
    send, *, is_https, _is_ui_entry, _is_ui_versioned, _is_ui, _path,
    _is_docs_page, _is_tools_page,
):
    """装配 `send_wrapper`（B1-06 把 `__call__` 拆短：仅把 send 包装移出，行为不变）。"""
    async def send_wrapper(message):
        if message["type"] == "http.response.start":
            h = list(message.get("headers", []))
            if _is_ui_entry:
                # no-cache：允许复用但必须回源校验；新版本发布后入口立即拿到新 BUILD_ID URL。
                h.append((b"cache-control", b"no-cache"))
            elif _is_ui_versioned:
                # URL 版本化资源：内容变更必然换 URL，一年强缓存安全（S18）。
                h.append((b"cache-control", b"public, max-age=31536000, immutable"))
            elif _is_ui:
                # 懒加载模块等无版本 URL 的 /ui 资源：维持 no-cache（旧行为）。
                h.append((b"cache-control", b"no-cache"))
            h.append((b"x-content-type-options", b"nosniff"))
            if _path.startswith("/uploads/"):
                # /uploads 文件响应下发 XFO:sameorigin（审计 P2-#11，D-16 修正）：
                # 资料库「文件浏览」的 PDF 预览由 /ui 页面以 <iframe> 内嵌浏览器原生阅读器，
                # 二者同源 ⇒ SAMEORIGIN 下预览仍可用；而**跨源**站点无法再把这个带 token 的
                # 文件响应嵌进自己的页面（此前的做法是完全省略 XFO，等于对任何来源开放 framing，
                # 属无必要暴露 —— 缺陷能潜伏是因为旧用例只断言「不是 deny」）。
                # 注意 XFO:deny 在此不可用：Chrome/Edge 的 PDF 渲染引擎会拒绝显示
                # （症状：预览窗口报「127.0.0.1 拒绝连接」）。
                h.append((b"x-frame-options", b"sameorigin"))
            else:
                # 其余路径（含 /ui、/api/*）保持 deny，防 HTML 页面被点击劫持。
                h.append((b"x-frame-options", b"deny"))
            h.append((b"referrer-policy", b"no-referrer"))
            # CSP：保留 default-src 'self'（拦截任何外部资源加载，是本项目 CSP 的主要防护价值）。
            #
            # 【2026-09-23 更新 · R-0043 内联事件外置收尾】历史注释说「script-src/style-src 都必须
            # 加 'unsafe-inline'，否则 /ui 整页白屏」——**script-src 那半已不再成立**：
            # 内联事件 580 → 0（改 `data-act` + 委托层 `frontend/js/inline_events.js`）、
            # 内联 <script> 0、`javascript:` URL 0、无 eval/new Function（均已实测，见 CHANGELOG
            # 2026-09-23）。⇒ 主站 script-src 已收紧为 'self'，**内联脚本无法再执行** ——
            # 这正是 CSP 的主要防护价值（内联事件处理器只能靠 'unsafe-inline' 放行：
            # nonce/hash 对其无效，hash 不覆盖 inline event handlers，见 W3C CSP3 §6.7.3.3）。
            # ⚠️ **style-src 也已收紧为 'self'**（2026-09-24 · R-0043 收口）：内联 `style=` 由门禁
            # C4 压到 **0**（344 → … → 24 → 0，基线 `scripts/convention_baseline.json` 同步为 0），
            # 且运行期三类隐性来源逐一排除 ——
            #   · `setAttribute('style', …)`（**会被** style-src 拦）全仓 0 处；
            #   · `A.innerHTML = B.innerHTML` 这类**往返搬运**（B 的样式若来自 CSSOM，序列化即变成
            #     内联属性 ⇒ 会被拦）：只剩 `matching.js::cselPick`，搬的是纯 class + `data-*`；
            #   · `el.style.x = v` / `setProperty('--x')` / `cssText`：**CSSOM，不受 style-src 管**
            #     （真 Chrome 实测：`scripts/probe_csp_style_semantics.py`）。
            # 回归防线：`tests/e2e/test_strict_csp_pages.py`（真浏览器 + 真 CSP，逐页断言"零 CSP 拦截"）。
            # 🔴 别把旧数字当现状引用：本段历史的「数百处 / 247 / 140 / 24」等计数**全部作废**，
            # 真实读数一律取自门禁。要让 style-src 回到宽松，必须先解释"哪里还需要它"。
            if _is_docs_page:
                # Swagger / ReDoc：页面含 FastAPI 生成的**内联脚本**（SwaggerUIBundle 配置）
                # ⇒ 必须放行 'unsafe-inline'；渲染引擎来自 jsdelivr CDN。
                # 生产环境这两个路由不注册（`main.py::DOCS_ENABLED`）⇒ 该分支只在开发/测试命中。
                csp = (
                    b"default-src 'self' https://cdn.jsdelivr.net; "
                    b"script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                    b"style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net"
                )
            elif _is_tools_page:
                # 开发工具页（tools/print-designer*.html 原型设计器）：自含内联 <script>/<style>，
                # 按 2026-09-23 的拍板**不改造** ⇒ 仅对该路径前缀放行；**且该面只在非生产挂载**
                # （见上，`main.py::DEV_TOOLS_ENABLED`）⇒ 生产既不下发本 CSP、也不存在这些页面。
                csp = (
                    b"default-src 'self'; script-src 'self' 'unsafe-inline'; "
                    b"style-src 'self' 'unsafe-inline'"
                )
            else:
                # 主站（`/ui` 与 `/api/*`）：**script-src 与 style-src 都已收紧为 'self'**
                # （见上，R-0043 收口）。img-src 放行 data: —— 打印管理·模板编辑的上传底图在
                # 浏览器内存里以 dataURL 承载（保存时才转存后端 storage），不加会整页图片被
                # CSP 拦截、底图“无法解析”。
                csp = (
                    b"default-src 'self'; img-src 'self' data:; script-src 'self'; "
                    b"style-src 'self'"
                )
            h.append((b"content-security-policy", csp))
            if is_https:
                h.append(
                    (b"strict-transport-security",
                     b"max-age=31536000; includeSubDomains")
                )
            message["headers"] = h
        await send(message)

    return send_wrapper


class SecurityHeadersMiddleware:
    """手写 ASGI 中间件：注入安全响应头（零依赖，不读 body）。

    必须在 CORS 之后注册（即最外层），以覆盖 CORS 预检 OPTIONS 响应与 ``/ui`` 静态资源。
    HSTS 仅在 ``scheme == "https"`` 或 ``x-forwarded-proto == "https"`` 时下发
    （Q4，不引入 ``ProxyHeadersMiddleware``，仅读该 header 判断）。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # HSTS 判定（Q4）：直连 scheme==https，或经一层代理透传 x-forwarded-proto==https
        is_https = scope.get("scheme") == "https"
        if not is_https:
            for k, v in (scope.get("headers") or []):
                if k == b"x-forwarded-proto" and v.decode("latin-1").strip().lower() == "https":
                    is_https = True
                    break

        # /ui 静态前端 + `/` 首页缓存分层（S18，策略详见 static_ui._render_index_html 上方注释）：
        #   入口 HTML → no-cache（实时校验，第一时间拿到新版本资源 URL）；
        #   带 ?v= 的 /ui 资源 → immutable 一年强缓存（URL 版本化兜底内容变更）；
        #   其余 /ui 资源（懒加载模块等无版本 URL）→ no-cache，与旧行为一致。
        _path = scope.get("path", "")
        _is_ui = _path == "/ui" or _path.startswith("/ui/")
        _is_ui_entry = _path in ("/", "/ui", "/ui/", "/ui/index.html")
        # B1-06：按参数名精确判 `?v=`（以前 `b"v=" in query_string` 是子串匹配，
        #   ?rev=1 / ?prev= / ?dev=1 都会被误判为版本化 URL → 一年 immutable 强缓存）。
        _qs = parse_qs(
            (scope.get("query_string") or b"").decode("latin-1"),
            keep_blank_values=True,
        )
        _is_ui_versioned = bool(_is_ui and not _is_ui_entry and "v" in _qs)
        # 文档页（Swagger / ReDoc）渲染引擎来自 jsdelivr CDN，默认 default-src 'self'
        # 会拦截导致 /docs 白屏；仅对这两个页面放行该 CDN，其余路径维持严格 'self'。
        _is_docs_page = _path in ("/docs", "/redoc") or _path.startswith(("/docs/", "/redoc/"))
        # 开发工具页（tools/print-designer*.html 原型设计器）：页面**自含**内联 <script> 与 <style>。
        # 2026-09-23 拍板「开发工具、不改造」⇒ 只对该路径前缀放行 'unsafe-inline'；
        # 2026-09-24 起该面**与生产剥离**：`/tools` 只在非生产环境挂载（`main.py::DEV_TOOLS_ENABLED`
        # ⇒ `static_ui.register(dev_tools=)`），故本分支实际只在开发/测试环境命中。
        # 保留分档（而非随环境条件化）是因为它**无害**：生产未挂载时 `/tools/*` 直接 404，
        # 该分支最多给那条 404 多写一个 header；真要在生产也彻底干净，需把 `tools/` 移出镜像（已做）。
        _is_tools_page = _path == "/tools" or _path.startswith("/tools/")

        await self.app(
            scope, receive,
            _security_send_wrapper(
                send, is_https=is_https, _is_ui_entry=_is_ui_entry,
                _is_ui_versioned=_is_ui_versioned, _is_ui=_is_ui, _path=_path,
                _is_docs_page=_is_docs_page, _is_tools_page=_is_tools_page,
            ),
        )


# ------------------------- 请求追踪中间件（审计 P2：X-Request-ID 关联日志） -------------------------
class RequestIdMiddleware:
    """生成/透传 ``X-Request-ID``（响应头 + ``scope["state"]``，供异常日志关联）。

    审计 P2：此前无请求级标识，异常日志难以跨请求关联排障。本中间件：
      - 透传客户端提供的 ``X-Request-ID``（截断至 64 字符防滥用）；
      - 缺失时生成 12 位 hex 随机 id；
      - 写入 ``scope["state"]["request_id"]``（FastAPI 的 ``request.state`` 即映射该字典）；
      - 所有响应（含异常响应）统一回带 ``X-Request-ID`` 头。
    必须**最外层**注册（即最后一个 ``add_middleware``），保证内层任意环节抛错也能取到 id。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rid = ""
        for k, v in scope.get("headers") or []:
            if k == b"x-request-id":
                rid = v.decode("latin-1").strip()[:64]
                break
        if not rid:
            rid = uuid.uuid4().hex[:12]
        scope.setdefault("state", {})["request_id"] = rid

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                # ⚠️ **先查再补，不要无条件 append**（审计 P6 C 的修复副作用）：
                #   `wrap_request_id_outside_server_error` 会让本中间件**跑两次**
                #   （外层新增的那份 + 原本就有的那份），两层各自 append 一次
                #   ⇒ 客户端读到的 `X-Request-ID` 变成 "a, b"（httpx 会合并同名字段）。
                #   实测踩过：修完 500 有了 rid，但 200 的 rid 被污染成 '67bed…, 4f649…'。
                # ⇒ 已有同名字段就**不重复追加**（外层已写好的值优先，保持一致）。
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", rid.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


# ------------------------- CORS 白名单解析（F-005，Q2） -------------------------
def _resolve_cors_origins(raw: str, environment: str) -> list[str]:
    """解析 CORS 白名单。

    非 development 环境若配置为 ``*`` 或空 → 应用空列表（不回显任意 Origin）+ 启动告警；
    开发环境原样返回（便于本地联调）。

    ⚠️ ``environment`` 参数应当传 **已解析** 的环境名（``config.resolved_environment()``），
    不要再从这里做 ``or "development"`` 兜底 —— 解析口径只应有一处。
    """
    if not raw or raw.strip() == "*":
        if (environment or ENV_DEVELOPMENT).strip().lower() != ENV_DEVELOPMENT:
            _startup_logger().warning(
                "⚠️ CORS 配置为通配 '*' 或为空，非 development 环境不回显任意 Origin，"
                "已应用空列表。"
            )
        return []
    return [o.strip() for o in raw.split(",") if o.strip()]


CORS_ORIGINS = _resolve_cors_origins(settings.cors_origins, resolved_environment())


def register(app) -> None:
    """把 4 个中间件注册到 ``app``。

    ⚠️ **顺序就是安全边界，逐字照搬原 main.py 的调用顺序，不得调整**：
    Starlette 的 ``add_middleware`` 是**后加的先执行**（新加的包在更外层）。
    """
    # CORS 先注册 → 内层（靠近路由）；去掉 allow_credentials（Bearer 鉴权无 Cookie）
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # v2.6 S3（评审 §1.2 / §3.5 卡顿主因）：传输 -73%（684KB → 185KB JS）。
    #   minimum_size=1000 跳过小响应（<1KB 的 JSON API 不压，避免 CPU 浪费）；/ui/*.js 走
    #   StaticFiles 体积均 >20KB 全压。生产同享由 Caddyfile 加 `encode gzip zstd` 兜底（S4）。
    #   注意：GZip 应在 SecurityHeaders 之外侧（CORS 内层）—— 已位于 CORS 之后即可。
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    # 安全头后注册 → 最外层（包裹 CORS 与全部响应，含预检 OPTIONS 与 /ui，满足 A-AC7）
    app.add_middleware(SecurityHeadersMiddleware)

    # 请求追踪最后注册 → 真正最外层（审计 P2：任何内层异常都能取到 request_id 并回带响应头）
    app.add_middleware(RequestIdMiddleware)


def wrap_request_id_outside_server_error(app) -> None:
    """把 ``RequestIdMiddleware`` 移到 **``ServerErrorMiddleware`` 之外层**（审计 P6 C）。

    背景（**已实测复现**）
    --------------------
    Starlette 的 ``build_middleware_stack`` 固定把 ``ServerErrorMiddleware`` 放在
    **最外层**，且它**不在** ``user_middleware`` 里::

        ServerErrorMiddleware(  ← 永远最外层，管 500
            RequestIdMiddleware( SecurityHeadersMiddleware( … ) )   ← user_middleware
        )

    ⇒ 而 ``app.add_exception_handler(Exception, …)`` 注册的兜底 handler **正是**
    ``ServerErrorMiddleware`` 的 handler ⇒ 它**直接产出** 500 响应，
    **根本不经过**内层 ``RequestIdMiddleware`` 的 ``send_wrapper``。

    实测（造一条抛 ``RuntimeError`` 的路由，``raise_app_exceptions=False``）：
    ``GET /openapi.json`` → 200 且 ``x-request-id`` 有值；
    同一 app 的 500 → **``x-request-id`` 缺失**、``x-content-type-options`` 等安全头也缺失。
    ⇒ 审计 C 的断言**成立**（此前审计自己标注「本轮未独立复现」）。

    修法
    ----
    覆写 ``build_middleware_stack``，在**其返回值之外**再包一层 ``RequestIdMiddleware``：

        RequestIdMiddleware( ServerErrorMiddleware( …原栈… ) )

    ⇒ 这样连 ``ServerErrorMiddleware`` 产出的 500 也会带上 ``X-Request-ID``。
    ⚠️ **只包 request_id，不包安全头**：``SecurityHeadersMiddleware`` 的策略是
    **按路径分档**的（``/ui`` 与 ``/docs`` 的 CSP、``cache-control``、HSTS 条件…），
    在这里复制一份必然与原实现**漂移** ⇒ 要修安全头应改 ``SecurityHeadersMiddleware``
    自身（例如让它容忍被跳过），**不要**在这里复刻。
    ⚠️ 内层的 ``RequestIdMiddleware`` **保留不动**（注册顺序契约不动）——
       覆写只是让它**多执行一次**；``send_wrapper`` 是幂等追加（同值覆盖），
       两次追加同一个 header 值也符合 HTTP 语义。
    ⚠️ 必须在**所有中间件与路由都注册完之后**调用（栈是懒构建的，调用时机不敏感，
       但放在 ``register(app)`` 之后最直观）。
    """
    original = app.build_middleware_stack

    def patched() -> "ASGIApp":          # noqa: F821 —— 字符串注解，避免为一个注解引入依赖
        return RequestIdMiddleware(original())

    app.build_middleware_stack = patched
