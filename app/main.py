"""FastAPI 应用入口：装配路由、数据库初始化、CORS 与静态前端。

⚠️ **装配顺序即行为**（2026-09-11 审计批次 B 拆分后的单点契约，调整前先读这一段）：

    1. ``app = FastAPI(lifespan=lifespan)``
    2. ``middleware.register(app)``          ← 4 个中间件，**顺序 = 安全边界**
    3. ``exception_handlers.register(app)``
    4. ``include_router(...)`` ×20            ← 路由注册**留在本文件**
    5. 应用级端点：``/``、``/ui``（+ ``/ui/``、``/ui/index.html`` 三个**旧入口别名**，均 307 → ``/``）、
       ``/healthz``、``/healthz/db``
    6. ``static_ui.register(app, dev_tools=…)``  ← 挂载 ``/ui``（所有环境）与 ``/tools``（**仅非生产**），**不得上移**
    7. ``/uploads`` 端点

    第 6 步的位置不是风格问题：Starlette 按 ``app.routes`` 的注册顺序匹配请求，
    mount 上移到 router 之前会改变路由优先级。该顺序由批次 B 的基线快照用例逐字钉住。
    ⚠️ 同理，第 5 步那三个旧入口别名**必须在第 6 步之前注册**，否则会被 ``/ui`` 的 mount 抢走。

    【2026-09-13 订正 / 2026-09-26 实测刷新】本段原先写死的计数**已经过期** —— 写明"×20"时
    实测已是 **22**（硬编码计数必然过期）⇒ **下面只给命令与实测值，别再抄数字**：
    - 路由注册行数：``grep -c '^app\\.include_router' app/main.py``（**锚点 `^` 必需**，
      否则本段散文自身会命中）→ 2026-09-26 实测 **22**；
    - 应用级端点（本文件里 `@app.get` 直接注册的）→ 2026-09-26 实测 **7**：
      ``/``、``/healthz``、``/healthz/db``、``/uploads/{path:path}`` ＋ 三个旧入口别名
      （``/ui``、``/ui/``、``/ui/index.html``，见 ``legacy_ui_entry``）；
    - API 规模一律用 ``app.openapi()`` 复算，**别拿小说法互相印证**（两者不是同一个量）：
      2026-09-26 实测唯一路径 **149**、操作数(path+method) **208**；
      不进 schema 的 8 条 = ``/docs``、``/docs/oauth2-redirect``、``/openapi.json``、``/redoc``、
      ``/uploads/{path:path}`` ＋ 三个旧入口别名（旧入口是 HTML 重定向，不是 API）。

    ⚠️ 各子模块统一暴露 ``register(app)``，**不在 import 时用装饰器** —— 因为 handler 必须在
    ``app`` 实例存在之后才能注册（``main.py`` 先 import 子模块、再创建 app）。
"""
import mimetypes
import os

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import exception_handlers, middleware, models, static_ui
from .config import ENV_PRODUCTION, resolved_environment, settings, UPLOAD_DIR
from .database import engine, get_db
from .deps import get_user_bearer_or_query
from .lifespan import _STARTUP_STATE, lifespan
from .logging_utils import log_startup_banner, setup_logging
from .capacity import snapshot as _capacity_snapshot  # B3：容量红线观测量（/healthz 暴露）
from .ingest.worker import worker_health as _worker_health  # P4：清洗 worker 存活快照（/healthz 暴露）
from .storage import local_path as _storage_local_path, open_bytes as _storage_open_bytes
from .routers import auth_users, permission_catalog, parties, materials, supply, purchase, matching, export_xlsx, categories, contract_acl, qrcode, print_templates, permission_templates, numbering_templates, audits, audit_archive, library_tags, library_acl, commissioning, commissioning_print, ingest, settings as settings_router, warehouse, warehouse_transfer
# ⚠️ `attachments` 不再在此导入：R-0338 拆包后它是**共享 helper 层、不定义 router**
#    （端点全在 att_* 子模块）。`_ensure_attachment_access` 由下一行单独取。

# 子路由聚合上移（2026-12-06 导入环修复）：四个域的子路由原先在**父文件底部**
# `router.include_router(...)`，而子模块顶部又要从父文件取 helper ⇒ 父子互引。
# 现统一在本文件 include。⚠️ 顺序必须与原先父文件内的 include 顺序一致（路由匹配
# 按注册顺序）；派生子路由自带 prefix/tags，wh_* 是裸 APIRouter，需显式补。
from .routers import (
    sup_arrival, sup_collection, sup_contract, sup_import, sup_shipment, sup_transfer,
    pur_arrival, pur_contract, pur_import, pur_payment, pur_signoff, pur_shipment,
    comm_device, comm_node, comm_perm, comm_record, comm_stage, comm_stats, comm_template,
    comm_location, comm_asset,
    wh_assembly, wh_asset, wh_overlap, wh_reconcile, wh_return, wh_stats,
    # 附件域（R-0338，2026-12-07 拆分；同上「聚合上移」理由：子模块顶部取父模块 helper）
    att_archive, att_bind, att_edit, att_list, att_reclean, att_upload,
    # 物资主数据（R-0338 续，2026-12-07）：BOM 与 Excel 导入按域拆出
    mat_bom, mat_import,
    # 系统设置（R-0340，2026-12-07）：模型服务与文档解析两组按域拆出
    set_model, set_parse,
    # 调试设备（R-0341，2026-12-07）：在册状态与阶段进度按域拆出
    comm_device_life, comm_device_stage,
    # 供货计价（R-0341）：从 sup_collection.py 拆出
    sup_pricing,
    # 采购明细（R-0341）：从 pur_contract.py 拆出
    pur_contract_item,
    # 合同重新打开（2026-12-28 走查 H-07）：closed → active（仅管理员）
    contract_reopen,
)
from .routers.attachments import _ensure_attachment_access
from .static_ui import _render_index_html

os.makedirs(UPLOAD_DIR, exist_ok=True)

# ── 应用级日志初始化（2026-09-18）────────────────────────────────────────────
# ⚠️ **必须在最早处执行**：uvicorn 只配置 `uvicorn` / `uvicorn.error` / `uvicorn.access`
#    三个 logger，**root logger 没有 handler** ⇒ 业务模块的 `logging.getLogger(__name__).info(...)`
#    会被**静默丢弃**（Python 的 `lastResort` 只兜 WARNING 及以上）。
#    实测代价：排查「全库重算漏 18 块」时，最需要的那条「本次重算了几块」根本不存在。
#    同时把日志**落盘到 `logs/app.log`**（5MB × 3 份轮转，防膨胀）—— 因为启动服务的
#    终端窗口关掉后日志就没了（`dev_server.err.log` 里只有 reloader 父进程的输出）。
#    uvicorn 自己那三个 logger 的落盘在 lifespan 里做（**必须晚于 uvicorn 的 dictConfig**），
#    见 `logging_utils.setup_uvicorn_file_logging`。
setup_logging()
# ⭐ 2026-09-20 启动审计行：写明「角色=web / pid / 日志等级 / 日志文件 / 线程预算」。
#    为什么需要：进程拆成 web + worker 后，**事后必须能判断某个进程带没带某项配置**
#    （当天正是因为没有这行，一次 OCR 超时无法归因：是配置没生效，还是机器瞬时负载）。
#    ⚠️ 纯 ASCII（日志文件编码纪律，见 logging_utils.log_startup_banner）。
log_startup_banner("web")

# 文档页（Swagger / ReDoc / OpenAPI）按环境开关：production 关闭，避免公网暴露接口结构；
# 其余环境开放，便于联调。开发环境 /docs 白屏由 middleware.SecurityHeadersMiddleware
# 对文档页放行 jsdelivr CDN 解决（见其 CSP 分支）。
# ⚠️ 解析口径统一走 config.resolved_environment()（唯一出处）；环境名常量取 config.ENV_PRODUCTION，
#    避免字面量散落后出现「关了文档页却忘了关 CORS」的半生效状态。
ENVIRONMENT = resolved_environment()
DOCS_ENABLED = ENVIRONMENT != ENV_PRODUCTION
# 开发工具面（``/tools/print-designer*.html`` 原型设计器）与生产**剥离**（2026-09-24）：
# 同一口径 —— 只在非生产环境挂载。⚠️ 生产不挂的前提是**应用自己的资源都不能放在 `tools/`**：
# 模板编辑的示例底图原先在 ``tools/samples/``、且 ``print.js`` 运行期 fetch 它（隐性生产依赖），
# 已搬到 ``frontend/samples/``（走 ``/ui/samples/…``，所有环境都挂）。见 static_ui.register 的说明。
DEV_TOOLS_ENABLED = ENVIRONMENT != ENV_PRODUCTION

app = FastAPI(
    title="项目助手",
    description="项目助手 —— 面向系统集成商的合同与物资管理平台（C/S 架构，RESTful API，预留微信小程序对接）。"
    "管理供货合同与采购合同，并提供供需匹配与资金流向追溯。",
    version="1.24.0",
    lifespan=lifespan,
    docs_url="/docs" if DOCS_ENABLED else None,
    redoc_url="/redoc" if DOCS_ENABLED else None,
    openapi_url="/openapi.json" if DOCS_ENABLED else None,
)

# ------------------------- 装配（顺序契约见模块 docstring） -------------------------
# 中间件注册顺序 = 安全边界（RequestId 最外层 → … → CORS 最内层），集中在 middleware.register
middleware.register(app)
# 审计 P6 C：兜底 500 由 Starlette 最外层的 ServerErrorMiddleware 产出，它**在**全部
#   user_middleware 之外 ⇒ RequestIdMiddleware 的 send_wrapper 看不到那个 500
#   （实测：200 有 x-request-id、500 没有）⇒ 把 request_id 补包到 ServerError 之外。
#   ⚠️ 必须在 middleware.register(app) 之后调用（依赖其中已注册 RequestIdMiddleware）。
middleware.wrap_request_id_outside_server_error(app)

# 异常处理器：DBAPIError 按 sqlstate 分派（class 22 → 422；57014 超时 / class 08·57P01·57P03 → 503）；
# 未列入的一律上抛 → Exception 兜底 JSON 500。详见 app/exception_handlers.py 模块头（含实测结论）。
exception_handlers.register(app)

app.include_router(auth_users.router)
app.include_router(auth_users.user_router)
# 权限码字典 GET /permissions（仅要求登录）。原 GET /roles/permissions 及整个
# role_router 已随角色 RBAC 中间层一并移除。
app.include_router(permission_catalog.permission_router)
app.include_router(parties.router)
app.include_router(materials.router)  # 物资主数据（2026-12-02 从 parties 拆出，R-0291 P0）
# 物资子路由（R-0338 续）：顺序 = 拆分前文件内注册顺序（BOM 在 CRUD 之后、导入最后）
app.include_router(mat_bom.router)
app.include_router(mat_import.router)
# 附件域子路由（R-0338，2026-12-07）：原 attachments.py 10 个端点按域拆出。
# ⚠️ 顺序 = 拆分前文件内的注册顺序（路由匹配按注册顺序），勿随手调整。
app.include_router(att_upload.router)
app.include_router(att_bind.router)
app.include_router(att_list.router)
app.include_router(att_archive.router)
app.include_router(att_reclean.router)
app.include_router(att_edit.router)
app.include_router(supply.router)
# 供货域子路由（原 supply.py 底部聚合，顺序保持）
app.include_router(sup_contract.router)
app.include_router(contract_reopen.supply_router)  # H-07：供货合同「重新打开」（仅管理员）
app.include_router(sup_shipment.router)
app.include_router(sup_transfer.router)
app.include_router(sup_collection.router)
# 计价子路由（R-0341）：顺序 = 拆分前文件内注册顺序（收款 → 计价）
app.include_router(sup_pricing.router)
app.include_router(sup_import.router)
app.include_router(sup_arrival.router)
app.include_router(purchase.router)
# 采购域子路由（原 purchase.py 底部聚合，顺序保持）
app.include_router(pur_contract.router)
app.include_router(contract_reopen.purchase_router)  # H-07：采购合同「重新打开」（仅管理员）
# 采购明细子路由（R-0341）：合同头在前、明细在后（保持原注册顺序）
app.include_router(pur_contract_item.router)
app.include_router(pur_shipment.router)
app.include_router(pur_arrival.router)
app.include_router(pur_signoff.router)
app.include_router(pur_payment.router)
app.include_router(pur_import.router)
app.include_router(contract_acl.router)
app.include_router(matching.router)
app.include_router(export_xlsx.router)
app.include_router(categories.router)
app.include_router(library_tags.router)
app.include_router(library_acl.router)
app.include_router(qrcode.router)
app.include_router(print_templates.router)
app.include_router(print_templates.qr_router)
app.include_router(permission_templates.router)
app.include_router(numbering_templates.router)
app.include_router(audits.router)
app.include_router(audit_archive.router)
app.include_router(commissioning.router)
# 调试域子路由（原 commissioning.py 底部聚合，顺序保持；子路由自带 prefix/tags）
app.include_router(comm_stage.router)
app.include_router(comm_node.router)
app.include_router(comm_location.router)   # 位置树（2026-12-16，挂项目根下的第三棵树）
app.include_router(comm_template.router)
app.include_router(comm_device.router)
# 设备子路由（R-0341）：顺序 = 拆分前文件内注册顺序（档案 → 在册状态 → 阶段进度）
app.include_router(comm_device_life.router)
app.include_router(comm_device_stage.router)
app.include_router(comm_record.router)
# 实物码 × 调试（2026-12-15，方案 v1.6.1）：候选 / 装配 / 拆下 / 更换历史
app.include_router(comm_asset.router)
app.include_router(comm_stats.router)
app.include_router(comm_perm.router)
app.include_router(commissioning_print.router)   # 调试打印取数（2026-10-19）
app.include_router(warehouse.router)             # 仓库管理（2026-11-05，板块级模块）
# 仓库域子路由（原 warehouse.py 底部聚合，顺序保持）。
# ⚠️ wh_* 是裸 APIRouter()，path 相对（"/transfers" 等）⇒ 必须补父文件原有的
#    prefix 与 tags，否则全部落到根路径并丢失 OpenAPI 分组。
app.include_router(wh_asset.router, prefix="/warehouse", tags=["仓库管理"])
app.include_router(wh_assembly.router, prefix="/warehouse", tags=["仓库管理"])
app.include_router(wh_return.router, prefix="/warehouse", tags=["仓库管理"])
app.include_router(wh_overlap.router, prefix="/warehouse", tags=["仓库管理"])
app.include_router(wh_reconcile.router, prefix="/warehouse", tags=["仓库管理"])
app.include_router(wh_stats.router, prefix="/warehouse", tags=["仓库管理"])
# R-0310：调拨的 HTTP 入口单独成文件（实现唯一在 warehouse_movement）——
#   刻意放在 warehouse.router 之后，路径不重叠（/transfers/{tid}/ship|receive），顺序无关。
app.include_router(warehouse_transfer.router)    # 仓库调拨（发/收）
app.include_router(ingest.router)    # 清洗进度（前端标题栏轮询）
# R-0320：原来路由模块也叫 settings，把 42 行 import 的**配置对象**覆盖掉了。
#   目前只用到 `.router` 所以没炸，但只要有人写 `settings.DATABASE_URL` 就会 AttributeError。
app.include_router(settings_router.router)
# 设置子路由（R-0340）：两组路径与父模块互不重叠
app.include_router(set_model.router)
app.include_router(set_parse.router)  # 系统设置（embedding 服务配置）


@app.get("/")
async def root():
    """根路径直接返回前端控制台单页（http://ip/ 即可进 UI）。

    旧路径 ``/ui/`` 自 2026-09-26 起**不再是入口**：``/ui``、``/ui/``、``/ui/index.html``
    一律 307 → 本入口（见下方 ``legacy_ui_entry``）。``/ui`` 这个 StaticFiles 挂载**仍然保留** ——
    它就是应用静态树的前缀本身（入口里所有资源都挂在它下面）。本入口返回前把静态资源引用统一
    改写为 ``?v=<BUILD_ID>``（见 static_ui._render_index_html；BUILD_ID = 前端**内容哈希**），
    配合 SecurityHeadersMiddleware 的分层 Cache-Control 实现「入口实时校验 + 资源一年强缓存」。
    """
    try:
        html = _render_index_html()
    except OSError:
        # 前端文件缺失（异常部署形态）：明确 404，不静默 500
        return JSONResponse(status_code=404, content={"detail": "前端页面不存在"})
    return Response(content=html, media_type="text/html")


@app.get("/ui", include_in_schema=False)
@app.get("/ui/", include_in_schema=False)
@app.get("/ui/index.html", include_in_schema=False)
async def legacy_ui_entry():
    """旧入口别名（3 条路径）→ 307 到唯一入口 ``/``。

    ⚠️ **为什么要收敛成一个入口**：``/ui/`` 过去由 ``StaticFiles(html=True)`` 的目录索引直接吐文件，
    与 ``/`` 构成**两条服务路径**。``/`` 走 ``_render_index_html``（改写资源 URL；将来若在此加
    按请求注入 CSP ``nonce``、给资源加 SRI 等，也都只会加在这里），而 ``/ui/`` **完全绕过应用代码**
    ⇒ 任何加在路由层的处理都会**只作用于 `/`、不作用于 `/ui/`**，且这种分叉**在代码里看不出来**
    （改动本身写得完全正确）。这是"两条入口"真正的风险面，也是收敛的动机。
    用例见 ``tests/api/test_app_assembly_order.py::test_entry_versioned_assets_and_legacy_alias_redirects``。

    ⚠️ **为什么是 307 而不是 404**：① 老书签 / 文档里的旧链接 / 反代规则 / 别人贴过的地址都能继续
    落到 ``/``（断链面≈0）；② 307 **不被浏览器缓存** ⇒ 旧路径的命中会留在访问日志里，可据此统计
    "还有谁在用"，为将来彻底删除提供依据。

    ⚠️ **只截"页面"这三条路径**：``/ui/js/*.js``、``/ui/index.css``、``/ui/samples/*`` 等**资源
    仍然挂在 ``/ui``**（``static_ui.register`` 的 mount 必须保留，否则入口里的 30 处引用全 404）。

    ⚠️ 本路由必须注册在 ``static_ui.register(app)``（文件末行）**之前** —— Starlette 按注册顺序匹配，
    否则三条路径都会先被 mount 接走。
    """
    return RedirectResponse("/", status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@app.get("/healthz")
async def healthz():
    """轻量健康检查（探针用）。不返回 environment/docs_enabled 等运行形态信息（P2）。

    ``degraded``（P2-11，评审 §3.6 F2）：启动期两棵树骨架 ensure 失败时置 true，使「半初始化」
    状态对外可见，而不必等首次上传/浏览才暴露。只回布尔、不回失败原因（不泄露运行形态）。
    HTTP 仍为 200：这是「降级可见」而非「不健康」——容器探针用的是 /healthz/db。

    ``capacity_alerts``（B3，评审 §3.2 B3）：已越过容量红线（默认 5000 行）的列表端点及其最新
    装载行数，形如 ``{"supply_contracts": 8123}``；未越线为空对象。只回实体名与整数——
    不回业务数据，用于回答「哪张表该加索引 / 下推过滤 / 归档了」。

    ``ingest``（P4，2026-09-20）：**清洗 worker 是否在跑** —— ``worker_alive`` 与
    ``worker_heartbeat_age_s``。拆成两进程后 worker 死掉不会影响本进程（HTTP 照常 200），
    故必须在这里给它一个可被外部观测的出口；否则「上传成功、排队中、永远不动」无人可见。
    ⚠️ 判据是**心跳新鲜度**，不是"有没有排队任务"（空闲时本就无任务 ⇒ 后者会假报死）。
    ⚠️ 只回布尔与秒数，**不回**文件名等业务信息。
    """
    degraded = bool(_STARTUP_STATE["degraded"])
    health = _worker_health()
    return {
        "status": "degraded" if degraded else "ok",
        "degraded": degraded,
        "capacity_alerts": _capacity_snapshot(),
        "ingest": {
            "worker_alive": health["alive"],
            "worker_heartbeat_age_s": health["age_seconds"],
            "worker_state": health["state"],
            "worker_in_process": health["in_process"],
        },
        "system": "项目助手",
        "version": "1.24.0",
    }


@app.get("/healthz/db")
async def healthz_db():
    """DB 连通性探针（容器 HEALTHCHECK 用，审计 P2）。

    ``SELECT 1`` 失败 → 503（DB 挂时容器判为不健康，替代此前只探 HTTP 200 的探针）。
    成功仅回 status，不返回库名/连接串等细节；不依赖 ``get_db`` 依赖层
    （连接失败发生在依赖解析阶段会落到全局兜底成 500，故这里直接用 engine 连接并自捕获）。
    """
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"detail": "database unavailable"})
    return {"status": "ok"}


# ⚠️ 静态挂载必须在上面三个端点之后（Starlette 按注册顺序匹配），见模块 docstring 第 6 条
static_ui.register(app, dev_tools=DEV_TOOLS_ENABLED)

# ------------------------- 物资附件下载（F-008：需登录，兼容前端 img/a 带 ?token=） -------------------------
async def require_upload_auth(
    request: Request,
    token: str | None = Query(
        default=None,
        description="JWT 令牌（兼容前端 <img>/<a> 标签不带 Authorization 头）",
    ),
    db: AsyncSession = Depends(get_db),
) -> models.User:
    """``/uploads`` 鉴权依赖。

    前端 ``<img src="/uploads/...">`` / ``<a href="/uploads/...">`` 不会带 ``Authorization`` 头，
    故除 ``Authorization: Bearer <jwt>`` 外，允许通过 ``?token=<jwt>`` 查询参数传令牌，
    使已登录用户（含前端 img 带参）可下载；未登录直接 401（满足 F-008）。

    逻辑统一收敛在 deps.get_user_bearer_or_query（qrcode 等 <img> 直连端点复用），
    此处仅作薄封装保持签名与既有调用不变。
    """
    return await get_user_bearer_or_query(request, token, db)


# 存储抽象（P2-9，2026-09-10 已收敛）：本端点不再直接拼物理路径，改由 app.storage 分流 ——
#   · 本地后端（默认）：local_path() 给出物理路径 → FileResponse 零拷贝回源，保留
#     Range/ETag/Last-Modified（资料库 PDF 预览的分段请求依赖 Range，**勿**退回 Response）；
#   · 对象存储后端（STORAGE_BACKEND=s3）：local_path() 返回 None → open_bytes() 按 key 代理回读。
@app.get("/uploads/{path:path}", include_in_schema=False, summary="物资附件下载（需登录）")
async def serve_upload(
    path: str,
    request: Request,
    user: models.User = Depends(require_upload_auth),
    db: AsyncSession = Depends(get_db),
):
    # 本地后端返回物理路径（内含路径穿越防护，越界/缺失均为 None）；对象后端恒 None。
    local_file = _storage_local_path(path)
    blob: bytes | None = None
    if local_file is None:
        try:
            blob = _storage_open_bytes(path)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="文件不存在")
    # 附件（Attachment 体系）按归属鉴权：反查表 + 合同级/域级校验，
    # 堵住「拿到 storage_key 即可下载任意附件」的 IDOR（与 /api/attachments 同源）。
    # 非附件文件（如 print_templates/ 背景图、物资导入结果，均不落 Attachment 表）维持仅登录可下载。
    #
    # ⚠️ **一键可多行**（D25 内容寻址，2026-09-21 起）：同一 blob 会被**多行**引用，
    #    且**可跨 owner**（同一份 PDF 既挂在供货记录、又挂在采购到货记录）。
    #    原实现取 `.first()`（无 ORDER BY）⇒ 拿哪一行做 ACL **不确定**，只对一个 owner
    #    有权限的用户会被不稳定地判 403（**误拒**；不越权，因为字节本来就相同）。
    #    ⇒ 语义定为「**对任一引用行有权限即可**」：逐行试，任一行放行即放行；全拒才 403。
    #    多行时 404/400 **不终止**：某个引用对象已不存在 ≠ 请求者无权限，别的行可能仍授权。
    if path.startswith("attachments/"):
        rows = (
            await db.execute(
                select(models.Attachment)
                .where(models.Attachment.storage_key == path)
                .order_by(models.Attachment.id)
            )
        ).scalars().all()
        if not rows:
            raise HTTPException(status_code=404, detail="文件不存在")
        if len(rows) == 1:
            # 快路径：单行（绝对多数）与历史行为**逐字一致**，含异常语义。
            await _ensure_attachment_access(
                request, user, db, rows[0].owner_type, rows[0].owner_id, need_write=False,
                attachment=rows[0],
            )
        else:
            granted = False
            denied: HTTPException | None = None
            for r in rows:
                try:
                    await _ensure_attachment_access(
                        request, user, db, r.owner_type, r.owner_id, need_write=False,
                        attachment=r,
                    )
                except HTTPException as exc:
                    if exc.status_code == 403:
                        denied = exc
                    continue  # 404/400 不终止：别的引用行可能仍授权
                granted = True
                break
            if not granted:
                raise denied or HTTPException(
                    status_code=403,
                    detail="无权限访问该附件（其所有引用归属均不可访问）",
                )
    # 🔴 2026-10-28 并发审计 C3：鉴权与归属校验已全部完成，这里**显式结束会话事务**，
    #    把连接立即归还池子。原因：返回 FileResponse 后，依赖（get_db）的收尾发生在
    #    **响应发送完毕之后**（本机实测：依赖 exit 与请求结束同一时刻），大文件下载/PDF
    #    预览会整段占住一条连接；连接池默认 30 条（10+20），几十份大 PDF 并发预览仍能把
    #    池子拖到 30s 超时。close() 幂等，依赖收尾时再 close 一次也无副作用。
    #    ⚠️ 必须放在所有 DB 读取之后，否则后续查询会基于已关闭的 session 报错。
    await db.close()

    if local_file is not None:
        return FileResponse(local_file)
    return Response(
        content=blob,
        media_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
        # 对象存储代理回读不支持分段：显式声明，避免客户端发起 Range 得到整文件却报错
        headers={"Accept-Ranges": "none"},
    )
