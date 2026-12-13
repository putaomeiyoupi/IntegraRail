# syntax=docker/dockerfile:1
# =============================================================================
# ⚠️⚠️ 这是**公开仓（生产发布版）专用的 Dockerfile 覆盖副本** ⚠️⚠️
#    来源：dev 仓 `Dockerfile`（真源）→ `scripts/sync_public.py` 的 OVERRIDES 映射。
#    差分**只有一处**：本文件**没有** `COPY fixtures ./fixtures`。
#      理由：`fixtures/demo_snapshot/sunshinerose_demo.sql` 是 dev 库真实业务快照
#            （客户/合同/金额/账号），公开仓既不含该目录（sync_public 白名单不收），
#            也不允许它随公开镜像分发。
#    🔴 维护纪律：改 dev 版 `Dockerfile` 时**必须**同步改本文件（除 fixtures 段外应逐字一致）；
#       反之改本文件也要回看 dev 版。漏同步的后果是公开镜像与私有镜像行为漂移。
# =============================================================================
# 单体镜像（all-in-one）：FastAPI 应用 + 内置 PostgreSQL 18
#   一条命令即可部署：应用与数据库同容器，数据用卷持久化。
#   构建：docker build -t sunshinerose:allinone -f Dockerfile .
#         或 docker compose -f docker-compose.single.yml up -d --build
#
# 多阶段构建：
#   - builder 只装 Python 依赖（venv），runtime 仅拷虚拟环境 → 编译/缓存不进镜像
#   - ⚠️ 内置 PostgreSQL（initdb/pg_ctl/psql/pg_isready）是 entrypoint.sh 的
#     运行必需，必须保留在 runtime 层——系统层无法像纯 Python 镜像那样精简
# =============================================================================
ARG PYTHON_VERSION=3.13

# ⚠️ 基础镜像必须钉死 bookworm 变体（勿改回浮动标签 python:3.13-slim）：
#    该标签 2026 年起已切到 Debian trixie，而 PGDG 的 bookworm-pgdg 源里
#    postgresql-18 依赖 libicu72 / libldap-2.5-0（bookworm 专有），trixie 上
#    装不了（是 libicu76 / libldap2）→ apt 依赖解析失败（exit 100），构建必挂。
#    显式 -slim-bookworm 与 bookworm-pgdg 匹配，保证可复现。
#    Python 版本 2026-08-24 由 3.11 → 3.13：与本机开发环境（3.13）对齐，
#    消除「镜像运行 3.11、验证却在 3.13」的不一致（全量测试 3.13 全绿）。

# ---------- Stage 1: builder（安装 Python 依赖） ----------
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# 仅拷贝依赖清单 → 命中层缓存（requirements.txt 不变时此层不重建）
COPY requirements.txt .

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
    && find /opt/venv -type d -name "__pycache__" -exec rm -rf {} + \
    && find /opt/venv -type f -name "*.pyc" -delete

# ---------- Stage 2: runtime（内置 PostgreSQL + 应用） ----------
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    PIP_NO_CACHE_DIR=1 \
    PATH="/opt/venv/bin:$PATH"

# 系统依赖：
#   - openssl：首次启动生成 ≥32 位 JWT 密钥（entrypoint.sh 使用）
#   - postgresql-18 / postgresql-client-18（经 PGDG 源安装，与本地/生产 18.4 大版本对齐）
#   - tzdata / curl / ca-certificates：时区与排障
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates gnupg openssl tzdata \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] http://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update && apt-get install -y --no-install-recommends \
        postgresql-18 postgresql-client-18 \
        postgresql-18-pgvector \
        libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# ⚠️ libgl1 / libglib2.0-0 = **图片 OCR 的运行期硬依赖**（2026-09-17）。
#    图片 OCR 走 rapidocr → opencv-python（非 headless），后者动态链接 libGL.so.1。
#    slim 基础镜像**不带**这两个库，缺失时的表现是最坑的一类：
#    **Docker 构建完全成功**，直到真正跑到 OCR 那一刻才
#    `ImportError: libGL.so.1: cannot open shared object file` —— 构建绿、运行崩。
#    另一条路是改用 opencv-python-headless，但 rapidocr 的依赖名写死 `opencv_python`，
#    换 headless 得 `--no-deps` 强行绕开，反而更脆；直接装系统库更可控。

# ⚠️ postgresql-18-pgvector 必须显式安装（0050 起为硬依赖）：
#    附件清洗管线的 embedding 列是 pgvector 的 ``vector`` 类型，迁移 0050 与 init_db
#    都会 ``CREATE EXTENSION vector``。缺这个包时容器启动即在迁移处失败。
#    ✅ 官方 PGDG 源提供 ``postgresql-18-pgvector``（版本线 0.8.4 / 0.8.5 / 0.8.6），
#       与上面的 postgresql-18 同源同版本线，**无需 apt pin**（非官方源混装才需要）。
#    ✅ 与本机开发环境版本对齐：本机装的是 0.8.6，PGDG bookworm 最新也是 0.8.6。
#    ⚠️ 该包附带的 ``vector.control`` **不含** ``trusted = true``（实测拆包确认），
#       即普通角色无法自行 ``CREATE EXTENSION`` —— 故扩展必须由 entrypoint 以
#       postgres 超级用户预装，见 entrypoint.sh「预装非 trusted 扩展」段。

# 删除 Debian 自动创建的默认集群，改用 entrypoint 自建 PGDATA（避免端口/目录冲突）
RUN PGVER=$(ls /usr/lib/postgresql | sort -n | tail -1) \
    && pg_dropcluster --stop "$PGVER" main 2>/dev/null || true

WORKDIR /app

# 从 builder 拷贝虚拟环境
COPY --from=builder /opt/venv /opt/venv

# 按目录精确拷贝运行所需（避免 .dockerignore 遗漏项混入镜像）
COPY app ./app
COPY frontend ./frontend
# ⚠️ 不 COPY `tools/`（2026-09-24）：那是**开发工具面**（`print-designer*.html` 原型设计器），
#    生产环境既不挂载 `/tools`（`main.py::DEV_TOOLS_ENABLED` ⇒ `static_ui.register(dev_tools=)`），
#    也不该把自含内联 script/style 的原型页带进生产镜像。
#    ⚠️ 曾经 `tools/samples/*.png` 是**生产运行期依赖**（`print.js` fetch 示例底图）—— 已搬到
#    `frontend/samples/`（走 `/ui/samples/…`）。若将来往 `tools/` 放任何**应用要读**的东西，
#    必须同时改这里与 `DEV_TOOLS_ENABLED`，否则生产会**静默**少功能。
COPY migrations ./migrations
COPY alembic.ini .
COPY run.py .
COPY entrypoint.sh /app/entrypoint.sh

# ⚠️ **刻意不 COPY fixtures**（本文件相对 dev 版 Dockerfile 的唯一差分）：
#    公开仓不含 `fixtures/demo_snapshot/sunshinerose_demo.sql`（dev 业务快照，不允许公开分发）。
#    连带后果：公开镜像里 `python -m app.seed --demo` 会报「demo 快照缺失」——
#    这是**预期行为**，公开镜像的演示路径是 `--demo-light`（代码生成、自包含）。

RUN chmod +x /app/entrypoint.sh \
    && mkdir -p /app/uploads/materials

EXPOSE 8000

# ⚠️ 须以 root 运行：entrypoint.sh 内部 su postgres 管理内置 PG 生命周期
# 由 entrypoint 负责：启动内置 PG → 建库/建表 → 启动 uvicorn
CMD ["/app/entrypoint.sh"]
