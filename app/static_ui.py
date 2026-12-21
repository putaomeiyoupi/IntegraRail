"""静态前端资源（2026-09-11 审计批次 B：从 ``app/main.py`` 拆出）。

含两件事：
  1. **BUILD_ID 版本化 + 分层 Cache-Control 的入口改写**（``_render_index_html``，
     配合 ``middleware.SecurityHeadersMiddleware`` 下发实际缓存头）；
  2. ``/ui``（所有环境）与 ``/tools``（**仅非生产环境**）的 StaticFiles 挂载（``register``）。

⚠️ ``register(app)`` 的调用位置**不得上移**（见其 docstring）：Starlette 按注册顺序匹配路由。
"""
import hashlib
import os
import re

from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend"))
# 开发工具静态资源（仅 `tools/print-designer*.html` 两个**独立原型页**，页面自含内联 script/style）。
# 🔴 **2026-09-24 起与生产剥离**：生产环境**不挂载** `/tools`（由 main.py 传入 ``dev_tools=False``）。
#    ⚠️ 原先这里还放过「模板编辑的示例底图」（``samples/*.png``），而 ``print.js`` 运行期 fetch 它
#    ⇒ 那是个**生产依赖**：一旦生产不挂 `/tools`，底图会**静默**降级成 canvas 画的粗糙版（不报错）。
#    同期已把底图搬进 ``frontend/samples/``（走 ``/ui/samples/…``，所有环境都挂），耦合才真正断开。
#    详见 `tests/api/test_dev_tools_decoupled_from_prod.py`。
TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "tools"))


# ------------------------- S18 静态资源缓存：BUILD_ID 版本化 + 分层 Cache-Control -------------------------
# 评审 S18：/ui 全量 no-cache 令每次页面加载都发 ~23 个条件请求（22 个同步 JS + index.css +
# 入口 HTML），桌面端高频操作下是可感知的额外往返。分层策略（中间件实现见
# middleware.SecurityHeadersMiddleware）：
#   - 入口 HTML —— **只有 `/`**：no-cache，每次回源校验，保证新版本发布后入口第一时间拿到
#     带新 BUILD_ID 的资源 URL；
#     ⚠️ `/ui`、`/ui/`、`/ui/index.html` 自 2026-09-26 起**不再是入口**，而是 307 → `/`
#     （见 `main.py::legacy_ui_entry`）。它们原本是 StaticFiles 的目录索引，与 `/` 构成
#     **两条服务路径** —— 那会让"将来任何加在路由层（`_render_index_html`）上的处理只作用于
#     `/`"成为**静默分叉面**（如按请求注入 CSP nonce、给资源加 SRI）。收敛为一个入口即为此。
#   - 入口引用的静态资源：返回入口前统一改写为 ?v=<BUILD_ID>（_render_index_html），
#     配 public, max-age=31536000, immutable 一年强缓存——URL 含版本号，内容变更必然
#     换 URL，可放心强缓存；普通刷新/回退不再发这批条件请求；
#   - 其余 /ui 资源（懒加载 commissioning.js / print.js，common.js lazyLoad 动态插入、
#     URL 无版本）与 /tools：维持 no-cache 不变，杜绝「内容变了 URL 没变还吃强缓存」陷阱。
# ⚠️ **`/ui` 这个 mount 必须保留**：它就是应用静态树的前缀本身（入口 HTML 里 30 处 `/ui/…`、
#    lazyLoad 的两个模块、`print.js` 的 `/ui/samples/*.png` 都指着它）。307 只截"页面"三条路径。
#
# BUILD_ID = 前端「入口 + index.css + 全部 js/*.js」的**内容哈希**（sha256 前 16 位十六进制，
# 每次渲染入口现算）：任何内容改动都会换 BUILD_ID → 换资源 URL → 浏览器自动拉新，
# 发布不再依赖用户硬刷新（Ctrl+Shift+R 机制上不再必需）。
# 🔴 2026-09-26 由「最大 mtime」改为「内容哈希」，原因是一个真实后果：mtime 派生的版本号在
#    **部署保留了 mtime** 时（`tar -p` / 固定 mtime 的镜像层 / 部分 rsync 场景）会"看不见"内容
#    变更 ⇒ 资源 URL 不变 ⇒ 在 `immutable` 一年强缓存下**浏览器继续用旧文件最长一年**（热修复
#    对老客户端不可见）。内容哈希没有这个洞，并且让版本号**可验**（审计时能回答"这个 URL 对应的
#    内容是不是我以为的那份"）。
#    ⚠️ 因此**刻意不做任何 mtime 短路/缓存**（那会把同一个洞重新引入）。代价实测 ~14ms/次
#    （33 文件 / ~1.0MB）—— 入口只在页面加载时渲染一次，可接受。
#    ⚠️ 输出**只含十六进制字符**：`_render_index_html` 是**正则直接往属性值里注入**的，
#    字符集一旦放宽（引号/尖括号）就是注入面。
_INDEX_HTML_CACHE: dict = {}


def _frontend_build_id(frontend_dir: str | None = None) -> str:
    """前端静态资源版本号 = **内容哈希**（sha256 前 16 位十六进制）。

    参与集合与 S18 原口径一致：``index.html`` + ``index.css`` + 全部 ``js/*.js``
    （``samples/*.png`` 不在内 —— 它们走无版本 URL + `no-cache`，见文件头说明）。

    - **每次渲染入口现算、结果不缓存** ⇒ 不重启进程直接改前端文件也能立刻换版本；
      且**完全不依赖 mtime**（`tar -p` / 固定 mtime 的镜像层无法让它"看不见"内容变更）。
    - 哈希**含相对路径**（同内容换位置/改名也会换版本号），分隔符用 ``\\0`` 防路径与内容拼接歧义。
    - ``frontend_dir`` 只为可测性开放（默认 ``FRONTEND_DIR``）—— 生产调用方不要传。
    """
    root = frontend_dir or FRONTEND_DIR
    files = [os.path.join(root, "index.html"), os.path.join(root, "index.css")]
    js_dir = os.path.join(root, "js")
    if os.path.isdir(js_dir):
        files += [
            os.path.join(js_dir, n)
            for n in sorted(os.listdir(js_dir))
            if n.endswith(".js")
        ]
    h = hashlib.sha256()
    for p in sorted(files):
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError:  # 单个文件缺失不阻断（镜像/开发树总有一份完整前端）
            continue
        h.update(os.path.relpath(p, root).replace("\\", "/").encode("utf-8"))
        h.update(b"\0")
        h.update(data)
        h.update(b"\0")
    return h.hexdigest()[:16]


# 仅命中入口 HTML 里的静态资源引用 URL（src="...js" / href="...css" 里的 /ui/... 部分）。
# 入口 0 内联脚本（v2.6 S11 已核），不会误伤 JS 字符串；(?=") 只在闭合引号前插入，
# 对已带 ?v= 的 URL 不再二次命中（[^"?]+ 排除了问号），天然幂等。
_ASSET_URL_RE = re.compile(r'(?P<url>/(?:ui/js/[^"?]+\.js|ui/index\.css))(?=")')


def _render_index_html() -> str:
    """读入口 HTML 并把 /ui 静态资源引用改写为 ``?v=<BUILD_ID>``（按 BUILD_ID 缓存改写结果）。"""
    vid = _frontend_build_id()
    if _INDEX_HTML_CACHE.get("v") == vid:
        return _INDEX_HTML_CACHE["html"]
    with open(os.path.join(FRONTEND_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read()
    html = _ASSET_URL_RE.sub(lambda m: f'{m.group("url")}?v={vid}', html)
    _INDEX_HTML_CACHE.clear()  # 只保当前版本，避免文件反复改动时字典无限增长
    _INDEX_HTML_CACHE["v"] = vid
    _INDEX_HTML_CACHE["html"] = html
    return html


def register(app, *, dev_tools: bool = True) -> None:
    """挂载静态目录。

    ⚠️ **调用位置不得上移**：Starlette 按 ``app.routes`` 的注册顺序匹配请求。原 ``main.py``
    里这两个 mount 位于 ``/``、``/healthz``、``/healthz/db`` **之后**、``/uploads/{path:path}``
    **之前**；把它上移到 router 注册之前会改变路由优先级（``/ui`` 与 ``/api/*`` 虽不冲突，
    但这是隐式契约，靠测试钉住：批次 B 的基线快照含 ``app.routes`` 顺序逐字比对）。

    :param dev_tools: 是否挂载 ``/tools``（开发工具面：``print-designer*.html`` 原型设计器）。
        **生产传 ``False``**（与 ``DOCS_ENABLED`` 同一口径，由 ``main.py`` 计算）。
        ⚠️ 生产不挂 ````/tools`` 的前提是**应用自己的东西都不能放在那里** —— 2026-09-24
        把模板编辑的示例底图从 ``tools/samples/`` 搬到 ``frontend/samples/`` 就是为了这个
        （``print.js`` 曾运行期 fetch ``/tools/samples/*.png``，属隐性的生产依赖）。
    """
    # 🔴 /ui-config.js 必须在 mount("/ui") **之前**注册：它注入后端真源常量，
    #   挂到 /ui 下面会被 StaticFiles 抢先匹配成 404（静态目录里没有这个文件）。
    #   R-0317（2026-12-03）：前端 CATE_LEVELS 曾硬编码 6，改后端要手改两处 —— 现由此注入。
    @app.get("/ui-config.js", include_in_schema=False)
    async def _ui_config_js():
        from .cate_levels import MAX_CATE_LEVEL
        from .config import MAX_UPLOAD_BYTES, MAX_UPLOAD_TOTAL_BYTES
        body = (
            f"window.__SSR_CONFIG__={{cateLevels:{int(MAX_CATE_LEVEL)},"
            f"maxUploadBytes:{int(MAX_UPLOAD_BYTES)},"
            f"maxUploadTotalBytes:{int(MAX_UPLOAD_TOTAL_BYTES)}}};"
        )
        return Response(body, media_type="application/javascript")

    if os.path.isdir(FRONTEND_DIR):
        app.mount("/ui", StaticFiles(directory=FRONTEND_DIR, html=True), name="ui")

    # 开发工具面（原型设计器）：**仅非生产环境**。生产不挂 ⇒ 其 CSP 分档也随之成为开发期专用。
    if dev_tools and os.path.isdir(TOOLS_DIR):
        app.mount("/tools", StaticFiles(directory=TOOLS_DIR), name="tools")
