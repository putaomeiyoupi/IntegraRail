# syntax=docker/dockerfile:1
# =============================================================================
# 仅应用镜像（不含数据库）—— 生产推荐形态，多阶段构建
#   数据库由 docker-compose.yml 的 db 服务提供（postgres:18.4）
#   构建：docker compose build
#         或 docker build -t sunshinerose:app -f Dockerfile.app .
#
# 多阶段收益：
#   - builder 只负责装 Python 依赖（venv），runtime 仅拷贝虚拟环境 →
#     pip 缓存 / 字节码 / 安装器残留一律不进最终镜像，显著减小体积
#   - 本项目全部依赖均有官方 wheel（fastapi/asyncpg/bcrypt/uvloop…），
#     runtime 不需要 gcc / libpq-dev 等编译工具
#   - 最终层只 COPY 运行必需目录（app/frontend/migrations），不再 COPY . .
# =============================================================================
ARG PYTHON_VERSION=3.13

# 基础镜像钉死 bookworm 变体：浮动标签 python:3.13-slim 已切到 trixie，
# 与单体 Dockerfile 保持一致可复现（PGDG 的 bookworm-pgdg 依赖 bookworm 专有库）。
# Python 版本 2026-08-24 由 3.11 → 3.13：与本机开发环境对齐（详见 Dockerfile 注释）。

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

# ---------- Stage 2: runtime（最小运行环境） ----------
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    PIP_NO_CACHE_DIR=1 \
    # 直接复用 builder 的虚拟环境（含其解释器与全部依赖）
    PATH="/opt/venv/bin:$PATH"

# 系统依赖仅保留运行必需：tzdata 保证 TZ 生效；curl/ca-certificates 便于容器内排障。
# ⚠️ libgl1 / libglib2.0-0 = **图片 OCR 的运行期硬依赖**（2026-09-17）：
#    图片 OCR 走 rapidocr → opencv-python（非 headless），后者动态链接 libGL.so.1。
#    slim 基础镜像不带这两个库，缺失时 **构建全绿、只在真正跑 OCR 时才**
#    `ImportError: libGL.so.1` —— 必须在此显式安装（与 Dockerfile 的 allinone 镜像同源要求）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tzdata curl ca-certificates libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app app

WORKDIR /app

# 从 builder 拷贝虚拟环境（关键步骤：只带运行库，不带构建残留）
COPY --from=builder /opt/venv /opt/venv

# 按目录精确拷贝运行所需（避免 .dockerignore 遗漏项混入镜像）
COPY app ./app
COPY frontend ./frontend
# ⚠️ 不 COPY `tools/`（2026-09-24）：开发工具面（`print-designer*.html` 原型设计器），生产不挂载、也不进镜像。
#    理由与依赖说明见根 `Dockerfile` 同名处（两处必须一致）。
COPY migrations ./migrations
COPY alembic.ini .
COPY run.py .
# ⭐ 2026-09-20 进程拆分 P3：本镜像是「外部 DB」形态，但**同样要跑两个进程**
#    （web + 清洗 worker）⇒ 复用与 all-in-one 镜像**同一份** entrypoint.sh（单一真源）。
#    ⚠️ entrypoint 的「内置 PG」段会自动跳过（compose 已注入 DATABASE_URL）；
#      它需要的 `openssl` 本镜像**没装** ⇒ entrypoint 已改为**回落 python** 生成密钥。
COPY entrypoint.sh .

# 上传目录兜底 + 全量归 app 用户（运行时 compose 挂卷覆盖此目录）
# ⚠️ 顺带回填 entrypoint.sh 的可执行位（它在源码树里可能没有 +x）
RUN mkdir -p uploads/materials \
    && chmod +x /app/entrypoint.sh \
    && chown -R app:app /app

# 非 root 运行：降低容器内提权风险
USER app

EXPOSE 8000

# 容器自检（compose 中定义的 healthcheck 会覆盖本项；两处探针已同步为 /healthz/db）
# 审计 P2：此前仅探 HTTP 200（/ui/），DB 挂也判健康；现探 /healthz/db（SELECT 1），
# DB 不可用返回 503 → urlopen 抛 HTTPError → 非零退出 → 判不健康。
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://localhost:8000/healthz/db', timeout=5); sys.exit(0)" || exit 1

# ⭐ 2026-09-20 进程拆分 P3：入口从 `python run.py` 改为 **entrypoint.sh** ——
#    它起 **web + 清洗 worker 两个进程**并用 `wait -n` 守护
#    ⇒ **容器状态与两个进程都相关**（任一退出即容器退出，交 restart 策略拉起），
#    并负责线程预算注入与 SIGTERM 优雅停机（先停应用、再停 PG）。
#    `run.py` 仍由 entrypoint 内部调用（读 HOST/PORT，默认 0.0.0.0:8000）。
CMD ["/app/entrypoint.sh"]
