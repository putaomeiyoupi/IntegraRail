"""应用配置（支持环境变量 .env 覆盖）。"""
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: 项目根目录（app/config.py → parents[1]）。
#: ⚠️ 2026-12-17：`.env` 原先按 **cwd 相对路径** 查找 ⇒ stdio MCP 连接器被 WorkBuddy
#: 以自身 cwd 拉起（不是项目根）时读不到 `.env` 的 `JWT_SECRET` ⇒ MCP 令牌验签全失败
#: （"无效或过期的 MCP 服务令牌"）。改为按本文件位置推导的绝对路径，与 cwd 解耦。
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 源码**不再内置任何可用密钥**（2026-09-13 用户拍板）。
# 历史：此处曾是一串写死的随机 hex。源码 / 镜像一旦公开，任何人都能拿它离线签发一个
#   sub=admin 的**合法**令牌；而部署者若忘了设 ENVIRONMENT（默认 ""→development）就会被接受
#   ——纯离线攻击，服务端日志无痕。现在改为：
#     · development 且未设置 JWT_SECRET → 启动期生成**进程内随机密钥**（重启失效，需重登）；
#     · 其余环境未设置 → 直接 RuntimeError 拒启（fail-closed，见 app/lifespan.py）。
# 常量与下方 jwt_secret 的 default 必须是**同一个对象**（单点维护），否则「改了 default
# 忘了改常量」会让弱密钥判定静默失效；守卫 tests/api/test_jwt_secret_failclosed.py::test_b_ac5。
DEFAULT_JWT_SECRET = ""

# 运行环境名常量（**唯一出处**）：比较口径散落成字面量后，改名一处漏一处，
# 会出现「production 关了文档页、production 没关 CORS」这类半生效状态。
ENV_DEVELOPMENT = "development"
ENV_PRODUCTION = "production"


class Settings(BaseSettings):
    # 本项目仅支持 PostgreSQL（纯 PG）。示例: postgresql+asyncpg://user:pass@host:5432/contract
    # 开发/生产均连 PostgreSQL；本地无 PG 时服务可启动但迁移与一致性不保证。
    database_url: str = Field(default="postgresql+asyncpg://ssr@localhost:5432/sunshinerose")

    # 运行环境标识（.env / 环境变量里设 ENVIRONMENT=production 即进入生产模式）。
    # ⚠️ 默认值是**空串 = 未设置**，而不是 "development" —— 二者语义必须区分（审计 §5.3 缺口 2）：
    #    · 未设置（空）    → 解析回落 development（本地零配置仍可跑），但启动期打**显著
    #      WARNING**（见 app/lifespan.py::_warn_if_environment_implicit）。因为「忘设
    #      ENVIRONMENT」正是生产静默退化的入口：/docs 公网可访问、CORS 宽松、源码默认
    #      JWT 密钥被接受 —— 风险在**值缺失**，不在逻辑错误。
    #    · 显式 development → 本地开发者主动选择，不告警（不打扰既有开发流程）。
    #    · production / 其它 → 严格自检（见 lifespan.py::_assert_jwt_secret_safe）。
    # ⚠️ 容器路径已有两道兜底，**不依赖本默认值**：docker-compose*.yml 显式注入
    #    `ENVIRONMENT: production`；entrypoint.sh 亦 `export ENVIRONMENT="${ENVIRONMENT:-production}"`。
    # 只用于启动期安全自检，不影响任何业务逻辑分支。
    environment: str = Field(default="")

    jwt_secret: str = Field(default=DEFAULT_JWT_SECRET)
    # 算法白名单（P2）：拒绝 none/其他值，防被误配为「不签名」。.env 若设了
    # JWT_ALGORITHM=none 会在启动期 Pydantic 校验直接失败（fail-closed）。
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = Field(default="HS256")

    # 打印二维码 HMAC 签名种子（2026-09-14 独立成项）。
    # 背景：此前签名密钥 = SHA-256(JWT_SECRET + ":print-qr")，与 JWT 密钥强耦合 ⇒
    #   **任何一次 JWT 密钥轮换（换部署环境、例行轮换）都会作废所有已打印单据上的二维码**，
    #   而纸质单据可能已在供应链上流转数月。
    # 语义：留空（默认）→ 回落 JWT_SECRET，**既有部署零改动、行为与旧版逐字一致**；
    #   显式设置 → 与 JWT 密钥解耦，轮换 JWT 不再影响历史二维码。
    # ⚠️ 一旦有单据在流转，本项即应视为**长期稳定值**：改动它等价于作废历史二维码。
    # ⚠️ 解析只走 config.resolved_print_qr_secret()（先 strip 再兜底），勿在调用点各写 `or`。
    print_qr_secret: str = Field(default="")

    # 审计冷库**连接密码**的加密密钥（2026-10-30，`R-0240` 追加）。
    # 背景：冷库密码以 Fernet 密文存在 `audit_archive_config.cold_password_enc`，密钥必须稳定；
    #   若直接用 JWT_SECRET，**每次轮换 JWT（换环境/例行轮换）都会让已存密码解不开** ——
    #   用户要在 UI 重新输入，且自动归档会因"密码不可读"静默停摆。
    # 语义：留空（默认）→ 回落 JWT_SECRET（既有部署零改动）；显式设置 → 与 JWT 解耦。
    # ⚠️ 一旦启用过审计分库，本项即应视为**长期稳定值**：改动它等价于作废已存密码
    #   （页面会提示重填，不会崩）。初值应取**当前 JWT_SECRET 的值**，这样已存密文仍可解。
    # ⚠️ 解析只走 config.resolved_audit_secret()（先 strip 再兜底），勿在调用点各写 `or`。
    audit_secret_key: str = Field(default="")
    access_token_expire_minutes: int = Field(default=480)  # 8 小时
    # 媒体专用令牌有效期（方案 B，?token= 传参安全收口）：登录时与主令牌一同签发，
    # 仅可访问 /uploads 与 /api/qr/* 媒体端点，过期后前端用主令牌静默换新。
    # 前端 <img>/<a> 标签无法带 Authorization 头，URL 中只能放这枚低价值短时效令牌，
    # 使「JWT 进 URL」的泄露影响从账号级降为 5 分钟只读媒体。
    media_token_expire_minutes: int = Field(default=5)

    # MCP 只读服务令牌有效期（天）：默认 **90d**（2026-09-26 由 365 收紧，`R-0146` A2）。
    # 依据：该令牌 scope=mcp_kb:read、只读、可审计；JWT exp 签发即锁、无法事后延长，
    # 「续期/作废」统一走「重置服务令牌」= users.mcp_token_version+1 全废旧令牌后重签
    # （见 docs/mcp_kb_design.md §4.1.1）。⇒ 收紧默认值的代价只是"重置频率由 1 次/年变 4 次/年"，
    # 而暴露窗口从 365 天缩到 90 天。
    # ⚠️ 改默认**只影响新签发**的令牌 —— 存量令牌的 exp 在签发时就已锁定（改不动，这是 JWT 的特性）。
    mcp_token_expire_days: int = Field(default=90)

    # 显式放行默认/弱 JWT 密钥（非 development 环境临时联调/CI 专用，禁止生产使用）。
    # 默认 False：生产/预发/staging 等非 development 环境若未设置 ≥32 位自定义密钥，
    # 启动即 RuntimeError 拒启（fail-closed，见 app/main.py::_assert_jwt_secret_safe）。
    allow_dev_secret: bool = Field(default=False)

    # CORS 白名单（逗号分隔的来源列表）。默认仅放行本地前端开发服务器；
    # 生产环境设 ENVIRONMENT=production 且 cors_origins 指向真实域名，或设 "*"/空
    # （非 development 时将被强制收紧为空列表，不回显任意 Origin，见 app/middleware.py::CORS_ORIGINS）。
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173"
    )

    # 预留给「未来」微信小程序的二维码落地地址（占位）。
    # 二维码内容 = order_qr_base_url + shipment_no，小程序扫码后打开查询页、凭 shipment_no 在本系统定位该笔下单记录。
    order_qr_base_url: str = "https://sunshinerose.app/order/"

    # 移交记录二维码落地地址（供未来微信小程序扫码定位该笔移交记录）。
    # 二维码内容 = transfer_qr_base_url + transfer_no，小程序扫码后凭 transfer_no 在本系统定位该笔移交记录。
    transfer_qr_base_url: str = "https://sunshinerose.app/transfer/"

    # 采购签收记录二维码落地地址（供未来微信小程序扫码定位该笔签收记录）。
    # 二维码内容 = signoff_qr_base_url + signoff_no，小程序扫码后凭 signoff_no 在本系统定位该笔签收记录。
    signoff_qr_base_url: str = "https://sunshinerose.app/signoff/"

    # 二维码端点限流（审计 P1-7 收尾）：按用户维度滑动窗口，防登录态滥用
    # （segno 为纯 Python 生成，CPU 成本随内容增长）。打印场景低频，60 次/分钟足够。
    # 环境变量：QR_RATE_LIMIT / QR_RATE_WINDOW_SECONDS
    qr_rate_limit: int = Field(default=60)
    qr_rate_window_seconds: int = Field(default=60)

    # 上传文件根目录：相对项目根（默认 "uploads"，已 gitignore）或绝对路径。
    # 仅当项目位于网络盘（如 NAS W:）且子进程无写权限时，才需改为本地盘绝对路径
    # （uvicorn 子进程可在本地盘自由创建分层目录）；本机磁盘开发用默认相对路径即可。
    # Docker 由 docker-compose.yml 的 environment 覆盖为 /app/uploads（与容器卷对齐）。
    upload_root: str = Field(default="uploads")

    # 附件存储后端开关：默认 "local"（本地磁盘）。将来接入对象存储时，在
    # app/storage.py 的 BACKENDS 注册对应后端类（实现 StorageBackend 契约），
    # 再把本项设为 "s3"/"oss"/"cos" 即可，业务表 / API / 前端零改动。
    storage_backend: str = Field(default="local")

    # ---- 对象存储（S3 兼容）后端配置（审计 P2-9；仅当 storage_backend="s3" 时生效）----
    # 兼容 AWS S3 / MinIO / 阿里 OSS-S3 / 腾讯 COS（后三者填 endpoint_url + path 寻址）。
    # 环境变量名 = 字段名大写（如 STORAGE_S3_BUCKET），与其它配置同口径。
    storage_s3_bucket: str = Field(default="")
    storage_s3_region: str = Field(default="")
    # 自定义端点（MinIO 等）；留空 = 官方 AWS S3（此时须配 storage_s3_region）。
    # 示例：http://minio:9000 / https://oss-cn-chengdu.aliyuncs.com
    storage_s3_endpoint_url: str = Field(default="")
    storage_s3_access_key: str = Field(default="")
    storage_s3_secret_key: str = Field(default="")
    # 对象键前缀（多环境共享同一桶时用于隔离，如 "prod/"）。留空 = 直接使用 storage_key。
    storage_s3_prefix: str = Field(default="")
    # 寻址风格："virtual"（AWS 默认域名）/ "path"（MinIO / IP 端点常用）。
    storage_s3_addressing_style: str = Field(default="virtual")
    storage_s3_use_ssl: bool = Field(default=True)
    # 签名 URL 有效期（秒）：> 0 时 url_of() 返回预签名直链；0（默认）= 仍返回
    # /uploads/{key} 由服务端代理下载（前端契约零改动）。
    storage_s3_presign_seconds: int = Field(default=0)

    # 登录防护阈值（第6项-③ 参数化；DB 持久化实现见 app/login_guard.py）：
    #   账号连续失败 M 次锁 T 秒；单 IP 在 W 秒滑动窗口内最多 N 次登录尝试。
    # 环境变量：SSR_LOGIN_MAX_FAILS_PER_ACCOUNT / SSR_LOGIN_LOCK_SECONDS /
    #           SSR_LOGIN_IP_WINDOW_SECONDS / SSR_LOGIN_MAX_ATTEMPTS_PER_IP
    login_max_fails_per_account: int = Field(default=5)
    login_lock_seconds: int = Field(default=15 * 60)
    login_ip_window_seconds: int = Field(default=60)
    login_max_attempts_per_ip: int = Field(default=5)  # 2026-09-26 由 10 收紧（R-0146 A3）

    # 连接池参数（第2轮-9 生产配置模板）：asyncpg 连接池，按业务并发/实例数调整。
    # 环境变量：DB_POOL_SIZE / DB_MAX_OVERFLOW / DB_POOL_TIMEOUT / DB_POOL_RECYCLE
    # 2026-10-28 多端审计 C2：5+10=15 在多用户场景下偏紧 —— 大文件下载（已改为提前归还
    # 连接）、慢查询、设置页连通性测试都会占住连接，第 16 个并发请求要等 30s 才 500。
    # 调到 10+20=30（PG 默认 max_connections=100，单实例 + worker 仍有余量）。
    # ⚠️ 多实例部署时总连接数 = 实例数 × 30，需同时看 PG 的 max_connections。
    db_pool_size: int = Field(default=10)
    db_max_overflow: int = Field(default=20)
    db_pool_timeout: float = Field(default=30.0)
    # 审计批次 A2：连接最大存活秒数。取值须**短于**中间件（云 LB / PgBouncer / NAT 网关）的
    # 空闲断连阈值，主动回收陈旧连接。注意 `pool_pre_ping` 只能兜住「取出时连接已死」，
    # 兜不住「ping 通过后、用之前被对端 RST」的竞态 —— pool_recycle 才是那一层的保险。
    # 常见中间件空闲超时在 350s~3600s 区间，故取 1800s 这一保守值。
    db_pool_recycle: int = Field(default=1800)

    # 审计批次 A3：单条 SQL 语句超时（毫秒）。**0 = 不设置（默认）** —— 保持现状、零行为变化。
    # ⚠️ 属「设错比不改更坏」类：值设小了会把正常业务打成失败，定值前必须在**生产数据量**下
    #    量测最长单条 SQL（量测方法与实测记录见 docs/review_audit_2026-09-11.md 批次 A3）。
    # 静态形态分析：批量导入是 openpyxl 逐行解析 + 批量 ORM 写入，**不存在长单条 SQL**；
    #    统计口径是常规 JOIN 聚合 → 一旦开启，宜取「兜底」级别（如 30000）而非精细化限制。
    # ⚠️ 耦合（实测）：超时抛 QueryCanceledError（SQLSTATE **57014**，class 57），既非 class 22
    #    （不走 422 翻译），也不属连接类故障族。
    # ✅ **2026-09-23 起已有专门处理**（`R-0044` 收口）：`app/exception_handlers.py::_db_error_handler`
    #    按 sqlstate 分派，57014 → **503 + 可读提示（含本配置的秒数）**，不再是兜底 500。
    #    即本条配置终于可以安全开启：用户能看懂「查询太大」而不是「服务器内部错误」。
    #    ⚠️ 仍未开启（默认 0），因为**定值**需要在生产数据量下量测 —— 那是另一件事，别顺手改默认值。
    # 环境变量：DB_STATEMENT_TIMEOUT_MS
    db_statement_timeout_ms: int = Field(default=0)

    # ---- embedding 服务（上传清洗管线 step 4+；见 docs/embedding-service-setup.md）----
    #
    # ⚠️ 这 6 项**刻意都用 str 而非 int/float/bool**：pydantic 会把「未设置」解析成字段默认值
    #    （0 / 0.0 / False），从而**无法区分「未设置」与「显式设为 0」**。而
    #    ``app/ingest/embed.py`` 的三级配置（DB > 环境变量 > 内置默认）**必须**靠
    #    「空串 = 未设置」判定是否回落，故此处一律用字符串承接，
    #    解析与兜底统一在 ``embed.resolve_config()`` 内完成（含非法值回落默认）。
    #
    # ⚠️ 这 6 项**不是配置真源**，只是「环境变量这一级」的入口；DB 层可在界面上覆盖
    #    （``app_settings`` 表），**改完即时生效、无需重启**（优先级见上）。
    #
    # 本机开发默认指向 LM Studio，**端口 18080**（不是它的默认 1234 —— 1234 落在 Windows
    # 「排除端口范围」内、任何进程都 bind 不了，见指南 §3.3）。
    # 生产（群晖）改指 TEI：api_base=http://<群晖IP>:18080/v1、model=BAAI/bge-m3。
    embedding_enabled: str = Field(default="")
    embedding_api_base: str = Field(default="")
    embedding_model: str = Field(default="")
    embedding_api_key: str = Field(default="")
    embedding_timeout_seconds: str = Field(default="")
    embedding_batch_size: str = Field(default="")

    # 图生文（step 8，`app/ingest/vision.py`）—— 与 `embedding_*` 同族的「环境变量这一级」入口。
    # ⚠️ 同样**不是配置真源**：DB（`app_settings` 的 `vision.*` 键）可在界面上覆盖且即时生效。
    # ⚠️ `enabled` 缺省 **开启**（2026-09-22 用户拍板；此前缺省关闭）—— 见 `layout_enabled` 上方的
    #    原则说明。图片会送到所配 VLM 服务 ⇒ **地址非本机时内容即离开本机**，
    #    该事实由设置页的「数据是否离开本机」提示条如实展示（判据 `ai_service.is_loopback`）。
    # ⚠️ `mode` 取值 `empty_only`（默认）/ `always`；非法值由 `vision.resolve_config` 告警并回落默认。
    vision_enabled: str = Field(default="")
    vision_api_base: str = Field(default="")
    vision_model: str = Field(default="")
    vision_api_key: str = Field(default="")
    vision_timeout_seconds: str = Field(default="")
    vision_max_tokens: str = Field(default="")
    vision_mode: str = Field(default="")

    # 检索重排（2026-09-18，`app/ingest/rerank.py`）—— 与上面两组**同族**的「环境变量这一级」入口。
    # ⚠️ 同样**不是配置真源**：DB（`app_settings` 的 `rerank.*` 键）可在界面上覆盖且即时生效。
    # ⚠️ `enabled` 默认关闭：重排会把**块正文**送往所配服务，未显式开启前不得发生。
    # ⚠️ 本机 lms **没有** `/v1/rerank` 端点（实测「200 + error 体」的假 200），故默认用
    #    LLM 做 listwise 重排（复用已加载的 `qwen3-vl-8b-instruct`，不额外占显存）。
    rerank_enabled: str = Field(default="")
    rerank_api_base: str = Field(default="")
    rerank_model: str = Field(default="")
    rerank_api_key: str = Field(default="")
    rerank_timeout_seconds: str = Field(default="")
    rerank_max_tokens: str = Field(default="")
    rerank_top_n: str = Field(default="")
    rerank_max_chars: str = Field(default="")

    # OCR 阅读顺序重排（F3，2026-09-19，`app/ingest/layout.py`）—— 同族的「环境变量这一级」入口。
    # ⚠️ 同样**不是配置真源**：DB（`app_settings` 的 `layout.*` 键）可在界面上覆盖且即时生效。
    # ⚠️ ⚠️ `enabled` 默认 **开启**（空串 ⇒ 解析器回落 True）。
    #    🔴 **一条原则于 2026-09-22 按用户拍板调整**（改动前先读这段，否则会误以为注释自相矛盾）：
    #    原先的原则是「**会把内容送出本机的增强，必须显式开启**」—— 故当时 `vision` /
    #    `transcribe` / `table` 与 `rerank` 全都默认关；而本模块纯本地算术、零出境零算力，
    #    默认开只是因为"默认关白白少一份收益"（与 `rerank` 的默认关**刻意相反**）。
    #    ⭐ 现调整为用户口径「**这四项是清洗链路该做的事**」⇒ 图生文 / 阅读顺序 / 转写 /
    #    表格结构化 **四项统一默认开启**；数据出境的可见性改由**设置页的
    #    「数据是否离开本机」提示条**承担（判据 = `ai_service.is_loopback`，看 embedding
    #    与 VLM 的**实际地址**是否本机）。
    #    ⚠️ `rerank_enabled` **仍默认关闭** —— 它不在四项内、沿用原原则（正文送出本机须显式同意）。
    # ⚠️ 它**只影响走 OCR 的路径**（图片 / 无文本层的扫描件 PDF），有文本层的 PDF 不受影响。
    layout_enabled: str = Field(default="")
    #: 策略：`xy`（默认，收益最大）| `xonly`（保守，怕过切的版面）| `none`（= 接入前行为）
    layout_strategy: str = Field(default="")
    layout_x_gap_ratio: str = Field(default="")
    layout_y_gap_ratio: str = Field(default="")
    #: 版面检测（W0/W4）：``1`` 开启（缺省，按页自动——无表格区的页自动视为未检测）；
    #: ``0`` 完全关闭。每页多约 0.11 秒 ONNX 推理。
    layout_regions: str = Field(default="")

    # VLM 文档转写（F7，2026-09-19，`app/ingest/transcribe.py`）—— 同族的「环境变量这一级」入口。
    # ⚠️ 同样**不是配置真源**：DB（`app_settings` 的 `transcribe.*` 键）可在界面上覆盖。
    # ⚠️ `enabled` 默认 **开启**（2026-09-22 用户拍板；原则说明见 `layout_enabled` 上方）。
    #    它会**替换**正文档的抽取结果，且单页成本 5–25s（比 OCR 慢 5–8 倍）
    #    ⇒ 成本靠「**只对难页触发**」控制，出境可见性靠设置页提示条。
    #    ⚠️ 触发范围仍**只限「难页」**（OCR 出现替换符 / 私用区 / 几乎没读出东西，判据见 `should_transcribe`）。
    transcribe_enabled: str = Field(default="")
    transcribe_api_base: str = Field(default="")
    transcribe_model: str = Field(default="")
    transcribe_api_key: str = Field(default="")
    transcribe_timeout_seconds: str = Field(default="")
    #: ⚠️ 默认远大于 `vision_max_tokens`（256）：整页转写的输出量是"画面描述"的数倍
    transcribe_max_tokens: str = Field(default="")
    #: `garbled_only`（默认，仅难页）/ `always`（人工排查用，极慢）
    transcribe_mode: str = Field(default="")
    #: 数字一致性下限（防 VLM 编造金额/型号；越高越保守）
    transcribe_digit_coverage: str = Field(default="")
    #: 「难页」判据 ④ 的阈值：低置信度行占比超过它才跑 VLM（**成本旋钮**；越高越省但可能漏页）
    transcribe_trigger_low_score_ratio: str = Field(default="")

    # ---- 表格结构化（S2/S3，2026-09-20）----------------------------------------
    # ⚠️ 同样**不是配置真源**：DB（`app_settings` 的 `table.*` 键）可在界面上覆盖。
    # ⚠️ `enabled` 默认 **开启**（2026-09-22 用户拍板；原则说明见 `layout_enabled` 上方）。
    #    它会**替换**该页的抽取结果（换成 Markdown 表格），且每页多调一次 VLM（6–10s/页）
    #    ⇒ 成本与出境可见性同上（设置页「数据是否离开本机」提示条）。
    # ⚠️ VLM 连接参数**不在这里**：直接复用 `transcribe.*`（同一台服务，运维只需配一处）。
    table_enabled: str = Field(default="")
    #: 表格候选（W3）：``b``（默认）/ ``a`` / ``auto``
    table_candidate: str = Field(default="")
    #: 覆盖率门禁 δ（W3）：空 = 未标定 ⇒ ``auto`` 恒回退 ``b``
    table_delta: str = Field(default="")

    @field_validator("allow_dev_secret", mode="before")
    @classmethod
    def _norm_allow_dev_secret(cls, v):
        """把常见真值字符串归一为 bool（跨 pydantic 版本稳健）。

        pydantic-settings v2 原生已支持 '1'/'true'/'yes'/'on' → True，但为防旧版或异常
        输入出现解析差异，显式兜底。仅当值确实以常见真值字符串出现时才为 True；
        其余（包括 '0'/'false'/空串/None）一律 False。
        """
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on", "y", "t")
        return bool(v)

    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")


# 单文件上传大小上限（2026-09-17 由 10MB → 64MB；**2026-12-17 放宽到 100MB**）。
# 放宽原因：新增支持手机拍照原图（3–15MB）、扫描 TIFF、HEIC/AVIF、相机 RAW（20–60MB）；
# 12-17 用户反馈批量上传中 4 个超 64MB 的文件被拒（413）⇒ 放到 100MB。
# ⚠️ **与 `ingest/image.py::OCR_MAX_INPUT_BYTES` 取同一值（100MB）**：
#   两者不一致会造成「能上传但搜不到内容」——静默跳过、极难排查（本轮缺口 1 的教训）。
#   内存保护由 `MAX_IMAGE_PIXELS`（50M 像素）与 `extract._input_limit` 的类型分级各自承担。
MAX_UPLOAD_BYTES: int = 100 * 1024 * 1024

# 单次请求批量上传的上限（审计 P2-#4）：
# - 单请求文件数上限：实测批量上传端点原先**只**有「单文件 10MB」限制，无条数限制，
#   一次请求塞 N 个文件即可绕过 10MB 的总量约束、快速耗尽磁盘。
# - 单请求总字节上限：文件数受限后仍需兜总量，写入循环内累计超限即 413（已写盘文件由
#   端点的事务性清理回滚，不留孤儿）。
MAX_UPLOAD_FILES: int = 20
# 2026-09-17 随单文件上限同步放宽（50MB → 256MB）：单文件已 64MB，4 个即超原 50MB 总量，
# 不改会让「放宽单文件」形同虚设。256MB 同时兜住磁盘；worker 逐个处理、不并发，内存可控。
# 2026-12-17 单文件已 100MB：逐文件上传（资料库等）每次请求只含 1 个文件 ⇒ 100MB < 256MB 不受阻；
# 多文件同请求的路径（设备批量 / 供货到货 with-files）最多容纳 2 个 100MB，属独立的总量防线。
MAX_UPLOAD_TOTAL_BYTES: int = 256 * 1024 * 1024


settings = Settings()


def resolved_environment() -> str:
    """解析后的运行环境名（**唯一出处**）。

    ⚠️ 不要在别处再写 ``(settings.environment or "development").strip().lower()`` ——
    这段解析原先在 ``main.py`` / ``middleware.py`` / ``lifespan.py`` 各有一份，
    新增一处调用就多一份漂移风险（三处的 ``or`` 兜底少写一个，行为就分叉）。

    空值（= ``ENVIRONMENT`` 未设置）回落 ``development``，保证本地零配置可跑；
    「未设置」与「显式 development」的语义差别由 :func:`environment_is_explicit` 判定。

    ⚠️ **必须「先 strip 再兜底」**（2026-09-12 由本模块用例抓出）：写成
    ``(settings.environment or ENV_DEVELOPMENT).strip()`` 时，``ENVIRONMENT="   "``
    （纯空白）会先因**真值**绕过 ``or``，strip 后剩空串 ⇒ 返回 ``""``——而
    :func:`environment_is_explicit` 视其为「未设置」⇒ 两处判定**互相矛盾**：
    告警说「已回落 development」，``_assert_jwt_secret_safe`` 却把它当非 development
    走 fail-closed 拒启。顺序错了就是这种「一处说 A、一处做 B」的静默分叉。
    """
    return (settings.environment or "").strip().lower() or ENV_DEVELOPMENT


def environment_is_explicit() -> bool:
    """``ENVIRONMENT`` 是否由环境变量 / ``.env`` **显式**提供（而非缺失后回落默认）。

    用途：把「生产忘拷 .env → 静默退化为开发模式」这一路径**变成可见的告警**。
    详见 ``app/lifespan.py::_warn_if_environment_implicit``。
    """
    return bool((settings.environment or "").strip())

# 解析上传根目录（相对项目根或绝对路径），app/storage.py 与 app/main.py 共用，单一真源。
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def resolved_print_qr_secret() -> str:
    """打印二维码 HMAC 签名种子的**唯一解析出口**：``PRINT_QR_SECRET`` 优先，留空回落 ``JWT_SECRET``。

    ⚠️ 不要在调用点各写 ``settings.print_qr_secret or settings.jwt_secret`` —— 同
    :func:`resolved_environment` 的教训：一处 strip、一处不 strip 就会分叉
    （``PRINT_QR_SECRET="   "`` 在部分调用点会被当成「已设置」，实际是一把空白密钥）。

    与旧版**逐字兼容**：本项未设置时，得到的就是旧的 ``JWT_SECRET`` 种子，
    因此既有部署的二维码验签结果一字不变。
    """
    return (settings.print_qr_secret or "").strip() or settings.jwt_secret


def resolved_audit_secret() -> str:
    """审计冷库密码加密密钥的**唯一解析出口**：``AUDIT_SECRET_KEY`` 优先，留空回落 ``JWT_SECRET``。

    为什么要独立（2026-10-30，`R-0240`）：冷库密码以 Fernet 密文落库，密钥若只取
    ``JWT_SECRET``，**每次轮换 JWT 都会让已存密码解不开** —— 用户要去 UI 重填，
    自动归档还会因"密码不可读"静默停摆。

    与 :func:`resolved_print_qr_secret` 同款语义：留空 ⇒ 与旧版逐字一致（回落 JWT_SECRET），
    既有部署零改动；显式设置 ⇒ 与 JWT 解耦。

    ⚠️ 不要在别处写 ``settings.audit_secret_key or settings.jwt_secret``：一处 strip、
    一处不 strip 就会分叉（``AUDIT_SECRET_KEY="   "`` 会被当成已设置，实际是空密钥）。
    """
    return (settings.audit_secret_key or "").strip() or settings.jwt_secret


def _resolve_upload_dir(raw: str) -> str:
    if os.path.isabs(raw):
        return os.path.abspath(raw)
    return os.path.abspath(os.path.join(_PROJECT_ROOT, raw))


UPLOAD_DIR = _resolve_upload_dir(settings.upload_root)
