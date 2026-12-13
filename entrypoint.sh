#!/usr/bin/env bash
# 单体镜像启动脚本：内置 PostgreSQL + FastAPI 应用
#
# 行为：
#   - 若环境变量 DATABASE_URL 已设置 → 视为外部数据库，跳过内置 PG，直接连它。
#   - 否则 → 启动内置 PostgreSQL（默认 18），自动建角色/库，并暴露 localhost 连接串。
#   - JWT_SECRET 未提供时自动生成并持久化到 /app/data（挂卷后重启不丢失会话）。
#   - PRINT_QR_SECRET 未提供时固化为「当时的 JWT 种子」并持久化（二维码与 JWT 解耦，且历史二维码不作废）。
#   - SEED_ON_START=true 时首次建表后灌入演示数据（默认 false，即空库）。
set -euo pipefail

# ---- PostgreSQL 路径参数（**只有「内置 PG」分支才真正需要**）----
# ⚠️ `PGVER` / `PGBIN` 刻意**延后到分支内**求值（2026-09-20 进程拆分 P3）：
#    `Dockerfile.app`（外部 DB 形态）的镜像里**没有 PostgreSQL** ⇒ 若在顶部就
#    `ls /usr/lib/postgresql` 失败，配合 `set -e` 会**直接退出** ⇒ 容器永远起不来。
PGDATA="/var/lib/postgresql/data"
PGLOG="/var/log/postgresql"
PGOPTS="-c listen_addresses=localhost -p 5432"
PGBIN=""

# ---- 目录与权限 ----
# 应用目录两种形态都需要；PG 数据目录只在「内置 PG」分支里建（那里才 chown postgres）
# ⚠️ 用 `${VAR:-默认}` 展开：这两个变量在下面「应用运行参数」段才会正式 export，
#    但目录必须先建 ⇒ 这里就地取默认值（`set -u` 下 `:-` 语法是安全的）。
mkdir -p "${UPLOAD_ROOT:-/app/uploads}" "${DATA_DIR:-/app/data}"

# ---- 应用运行参数（带默认值，可被环境变量覆盖） ----
export ENVIRONMENT="${ENVIRONMENT:-production}"
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8000}"
export UPLOAD_ROOT="${UPLOAD_ROOT:-/app/uploads}"
export ALLOW_DEV_SECRET="${ALLOW_DEV_SECRET:-false}"
export CORS_ORIGINS="${CORS_ORIGINS:-}"

# ---- 线程预算（2026-09-20，进程拆分 P3）--------------------------------------
# ⚠️ 与 `scripts/dev_start.sh` 是**同一套策略，两处必须一致** —— 否则 dev 与生产的
#    性能表现不同，问题只在其中一侧复现。
# ⚠️ **必须在启动任何 python 进程之前 export**：numpy / onnxruntime / OpenCV / OpenMP
#    都是在 **import 时**读这些变量决定线程池大小 ⇒ 进程起来之后再设已经太晚。
# ⚠️ **要解决什么**：默认每个库都按「容器可见核数」开满线程（onnxruntime 3 个 session × N
#    ＋ OpenBLAS N ＋ asyncio 池 ＋ OpenCV N）⇒ **线程超订** ⇒ 实测 OCR 从 ~3s 退化到
#    14–37s ⇒ 越过 30s 软超时 ⇒ 静默降级（完整排查见 .workbuddy/memory/2026-09-20.md）。
# ⇒ 默认值 = **min(容器可见核数, 4)**（群晖常见 2–4 核 ⇒ 不会超订；大机器也不吃满），
#    可用 `SSR_THREAD_BUDGET` 覆盖。
_NPROC="$(nproc 2>/dev/null || echo 4)"
case "$_NPROC" in ''|*[!0-9]*) _NPROC=4 ;; esac     # nproc 异常输出 ⇒ 回落 4
_DEFAULT_BUDGET=4
if [ "$_NPROC" -lt 4 ]; then _DEFAULT_BUDGET="$_NPROC"; fi
if [ "$_DEFAULT_BUDGET" -lt 1 ]; then _DEFAULT_BUDGET=1; fi
: "${SSR_THREAD_BUDGET:=$_DEFAULT_BUDGET}"
export OMP_NUM_THREADS="$SSR_THREAD_BUDGET"
export OPENBLAS_NUM_THREADS="$SSR_THREAD_BUDGET"
export MKL_NUM_THREADS="$SSR_THREAD_BUDGET"
export NUMEXPR_NUM_THREADS="$SSR_THREAD_BUDGET"
export OMP_WAIT_POLICY=PASSIVE      # 自旋等待 → 睡眠等待（消除「占着核空转」）
export KMP_BLOCKTIME=0             # Intel OpenMP 的同类开关
# ⚠️ **纯 ASCII 审计行**：与 dev 侧同形状 ⇒ 两处可用同一条 grep 取出来。
#    为什么需要：事后必须能判断「这个容器带没带预算」（当天正因缺这行，一次 OCR 超时无法归因）。
echo "[entrypoint] thread-budget SSR_THREAD_BUDGET=$SSR_THREAD_BUDGET (nproc=$_NPROC); OMP_WAIT_POLICY=$OMP_WAIT_POLICY"

# ⚠️ **web 进程不再在自身进程内起清洗 worker**（2026-09-20 进程拆分 P3）：
#    由下面那个**独立 worker 进程**承担（同容器两进程，`wait -n` 守护）。
#    ⚠️ 若这一行被去掉，web 会**再起一个** worker ⇒ 两个 worker 同时消费队列
#    （不会重复处理同一任务 —— `FOR UPDATE SKIP LOCKED` 保证 —— 但线程预算与排障都会变乱）。
export SSR_RUN_INGEST_WORKER=0

# 数据库凭据（内置 PG 使用；外部 DB 模式下仅用于提示）。
# ⚠️ 口令不在此处设置默认值（P1-17）：缺失/为空在「内置 PG 分支」内 fail-fast 报错退出，
#    避免回落到公开已知口令。外部 DATABASE_URL 模式不要求 POSTGRES_PASSWORD。
PG_USER="${POSTGRES_USER:-ssr}"
PG_DB="${POSTGRES_DB:-sunshinerose}"
export POSTGRES_USER="$PG_USER"
export POSTGRES_DB="$PG_DB"

# ---- 通用：生成随机密钥（2026-09-20，进程拆分 P3）----------------------------
# ⚠️ 优先 `openssl`（all-in-one 镜像已装）；**回落 python** —— `Dockerfile.app`
#    （外部 DB 形态）**没有装 openssl**，而两个镜像**共用本脚本**
#    ⇒ 不能让"镜像里有没有 openssl"决定能不能启动。
_gen_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    python -c 'import secrets; print(secrets.token_hex(32))'
  fi
}

# 数据目录（密钥持久化位置）：可用 `DATA_DIR` 覆盖（默认 /app/data）
DATA_DIR="${DATA_DIR:-/app/data}"

# JWT 密钥：未提供则生成并持久化到 $DATA_DIR（挂卷后重启不丢）
SECRET_FILE="$DATA_DIR/jwt_secret"
if [ -z "${JWT_SECRET:-}" ]; then
  if [ -f "$SECRET_FILE" ]; then
    JWT_SECRET="$(cat "$SECRET_FILE")"
  else
    JWT_SECRET="$(_gen_secret)"
    printf '%s' "$JWT_SECRET" > "$SECRET_FILE"
    chmod 600 "$SECRET_FILE"
  fi
fi
export JWT_SECRET

# 打印二维码签名种子：未提供则固化到 /app/data（与 JWT 解耦）。
# ⚠️ 首次生成的初值刻意取「当时的 JWT 种子」，而不是新随机值：
#    · 存量部署：种子逐字不变 ⇒ 已打印单据上的二维码**不作废**，且从此刻起与 JWT 解耦
#      （今后轮换 JWT_SECRET 不再影响历史二维码）；
#    · 全新部署：此时 $JWT_SECRET 本身就是刚生成的随机值 ⇒ 等价于「首次随机 + 固化」。
#    若把初值改成 openssl rand，升级镜像的那一刻就会作废全部历史二维码（破坏性升级）。
QR_SECRET_FILE="$DATA_DIR/print_qr_secret"
if [ -z "${PRINT_QR_SECRET:-}" ]; then
  if [ -f "$QR_SECRET_FILE" ]; then
    PRINT_QR_SECRET="$(cat "$QR_SECRET_FILE")"
  else
    PRINT_QR_SECRET="$JWT_SECRET"
    printf '%s' "$PRINT_QR_SECRET" > "$QR_SECRET_FILE"
    chmod 600 "$QR_SECRET_FILE"
  fi
fi
export PRINT_QR_SECRET

# ---- 数据库：外部 or 内置 ----
if [ -n "${DATABASE_URL:-}" ]; then
  echo "[entrypoint] 检测到外部 DATABASE_URL，跳过内置 PostgreSQL 启动"
else
  # ⭐ 内置 PG 模式：**到这里才探测 PG 二进制/建目录**（理由见上方「路径参数」段的注释）
  if [ ! -d /usr/lib/postgresql ]; then
    echo "[entrypoint] 错误：未设置 DATABASE_URL，且镜像内不含 PostgreSQL —— 「内置 PG」模式不可用。" >&2
    echo "[entrypoint]       请设置 DATABASE_URL 指向外部 PG；或改用 all-in-one 镜像（Dockerfile）。" >&2
    exit 1
  fi
  PGVER="$(ls /usr/lib/postgresql | sort -n | tail -1)"
  PGBIN="/usr/lib/postgresql/${PGVER}/bin"
  mkdir -p "$PGDATA" "$PGLOG"
  chown -R postgres:postgres "$PGDATA" "$PGLOG"

  # 内置 PG 模式：口令必填（P1-17，不再回落硬编码口令；空串同样拒绝）
  if [ -z "${POSTGRES_PASSWORD:-}" ]; then
    echo "[entrypoint] 错误：未设置 POSTGRES_PASSWORD。内置 PostgreSQL 模式必须显式提供强口令（建议 ≥16 位），请通过环境变量注入。" >&2
    exit 1
  fi
  PG_PASS="$POSTGRES_PASSWORD"
  export POSTGRES_PASSWORD="$PG_PASS"
  # 首次初始化数据目录
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    echo "[entrypoint] 初始化 PostgreSQL 数据目录…"
    su postgres -s /bin/sh -c "$PGBIN/initdb -D $PGDATA -E UTF8 --locale=C.UTF-8 -U postgres"
    su postgres -s /bin/sh -c "$PGBIN/pg_ctl -D $PGDATA -o '$PGOPTS' -l $PGLOG/init.log -w start"
    su postgres -s /bin/sh -c "$PGBIN/psql -c \"ALTER USER postgres WITH PASSWORD '$PG_PASS';\""
    # ⚠️ 应用账号不建为 SUPERUSER（P1-17）：仅授库 owner。库 owner 对 public schema
    #    有 CREATE 权限，pg_trgm 属 trusted 扩展（PG13+ 非超级用户可建），
    #    Alembic 迁移的 DDL 均可用；同时杜绝 SUPERUSER + SQL 注入 = 接管实例的风险。
    su postgres -s /bin/sh -c "$PGBIN/psql -c \"CREATE USER $PG_USER WITH PASSWORD '$PG_PASS';\"" || true
    su postgres -s /bin/sh -c "$PGBIN/psql -c \"CREATE DATABASE $PG_DB OWNER $PG_USER;\"" || true
    su postgres -s /bin/sh -c "$PGBIN/pg_ctl -D $PGDATA -m fast -w stop"
  fi

  echo "[entrypoint] 启动内置 PostgreSQL…"
  su postgres -s /bin/sh -c "$PGBIN/pg_ctl -D $PGDATA -o '$PGOPTS' -l $PGLOG/server.log -w start"

  for i in $(seq 1 30); do
    if su postgres -s /bin/sh -c "$PGBIN/pg_isready -h localhost -p 5432" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done

  # 卷复用场景：确保角色/库仍然存在（非 SUPERUSER，同 P1-17 约束）
  su postgres -s /bin/sh -c "$PGBIN/psql -c \"CREATE USER $PG_USER WITH PASSWORD '$PG_PASS';\"" || true
  su postgres -s /bin/sh -c "$PGBIN/psql -c \"CREATE DATABASE $PG_DB OWNER $PG_USER;\"" || true

  # 预装非 trusted 扩展（vector，0050 部署闭环）。
  #
  # ⚠️ 为什么不直接让应用账号装：
  #    ``vector`` **不是** PG 13+ 的 trusted 扩展（``pg_trgm`` 是），普通角色在自己库里
  #    ``CREATE EXTENSION vector`` 会被拒；而应用账号按 P1-17 刻意不建为 SUPERUSER。
  #    二者相交 ⇒ 迁移 0050 建扩展那句会失败，容器永远起不来。
  #    另一条路（改 ``vector.control`` 加 ``trusted = true``）**不可取**：只对本机安装生效、
  #    会被镜像重建覆盖，且要改发行版自带的扩展控制文件。改镜像配方才是根治。
  #
  # ⚠️ 用 ``postgres`` 超级用户装扩展（应用账号不持有数据库级 ``CREATE``）。
  # 🔴 2026-11-29 实测纠正：原这里还有一句 ``ALTER EXTENSION vector OWNER TO ssr``，
  #    **PostgreSQL 根本没有这个语法**（``ALTER EXTENSION`` 只支持 UPDATE / SET SCHEMA /
  #    ADD / DROP），每次启动都会打一行 ``ERROR: syntax error at or near "OWNER"``；
  #    因为带 ``|| true`` 不致命，但日志噪声会把真问题淹没（本次排障就被它带偏过）。
  #    ⇒ 删除该句。扩展 owner 留 postgres 不影响使用：应用只需要 ``USAGE``（public 类型默认可用），
  #    真正需要「谁拥有」的场景不存在。
  # ⚠️ 必须排在 ``alembic upgrade head`` **之前** —— 迁移 0050 的 CREATE TABLE 带 vector 列，
  #    扩展未装时迁移直接失败（entrypoint 会 exit 1 并靠 restart 策略重试成死循环）。
  #
  # ⚠️ 逐句带 ``|| true`` 但**末尾回读校验**：静默失败会让错误延后到迁移处才爆，
  #    日志指向「迁移 0050 失败」而非「扩展没装上」，排障会被带偏。故装完必须查一次。
  echo "[entrypoint] 预装非 trusted 扩展（vector）…"
  su postgres -s /bin/sh -c "$PGBIN/psql -q -d $PG_DB -c \"CREATE EXTENSION IF NOT EXISTS vector;\"" || true

  # 回读校验：拿不到 0.8.x 版本号即视为「扩展未就绪」，直接 exit 1 并给出可操作的提示。
  # 这样失败点与根因在同一段日志里，不必再去猜迁移为什么挂。
  VECTOR_VER="$(su postgres -s /bin/sh -c "$PGBIN/psql -tA -d $PG_DB -c \"SELECT extversion FROM pg_extension WHERE extname='vector';\"" 2>/dev/null || true)"
  if [ -z "$VECTOR_VER" ]; then
    echo "[entrypoint] 错误：vector 扩展未装成功，容器无法继续（迁移 0050 需要它）。" >&2
    echo "[entrypoint] 排查：确认镜像含 postgresql-18-pgvector（Dockerfile 已固定安装）；" >&2
    echo "[entrypoint]      本机内置 PG 场景下若不缺包，通常是 PGDATA 卷损坏，清空卷重建即可。" >&2
    exit 1
  fi
  echo "[entrypoint] vector 扩展就绪（版本 $VECTOR_VER）"

  # ---- 版本链自检（2026-11-29）：库里的 alembic_version 必须能在本镜像里找到 ----
  # 背景：2026-11-09 迁移链压平（120 → 1）与 2026-11-28 二次压平（14 → 1）都会让
  # **旧数据目录**的版本号从链上消失；此时 alembic 只抛一句
  # `Can't locate revision identified by 'xxxx'` + 40 行 traceback，entrypoint 退出、
  # restart 策略无限重试，用户看不出「其实是旧库」。
  # ⇒ 在这里提前判出来，给**可执行**的两条出路。
  CUR_REV="$(su postgres -s /bin/sh -c "$PGBIN/psql -tA -d $PG_DB -c \"SELECT version_num FROM alembic_version;\"" 2>/dev/null || true)"
  if [ -n "$CUR_REV" ] && ! grep -Rq -- "$CUR_REV" migrations/versions; then
    echo "[entrypoint] 错误：数据库版本 '$CUR_REV' 不在当前镜像的迁移链里。" >&2
    echo "[entrypoint] 成因：这个数据目录是**更早版本**的镜像初始化过的（本项目做过两次迁移链压平）。" >&2
    echo "[entrypoint] 出路一（数据可弃，推荐）：停容器 → 删除 pgdata 卷 → 重启，重新初始化。" >&2
    echo "[entrypoint]      单容器：docker compose -f docker-compose.single.yml down && docker volume rm <项目名>_pgdata" >&2
    echo "[entrypoint]      双容器：清空 SSR_DATA_ROOT 下的 pg 目录（先 mv 备份）后重启。" >&2
    echo "[entrypoint] 出路二（数据需保留）：需按归档旧链升级，见 docs/recover-legacy-db.md。" >&2
    exit 1
  fi
  export DATABASE_URL="postgresql+asyncpg://${PG_USER}:${PG_PASS}@localhost:5432/${PG_DB}"
fi

# ---- 建表（幂等）：**唯一**路径 = alembic upgrade head ----
# ⚠️ 2026-11-09 起删除了 init_db（create_all + 697 行裸 DDL 自愈）。建库只有这一条路径，
#    不再有"两套 DDL 必须保持一致"的双真源约束。lifespan 侧同样只跑迁移。
# ⚠️ 迁移失败必须 exit 1（而非仅告警）：否则会置 DB_INIT_DONE=1 →
#    SSR_SKIP_STARTUP_DB_INIT=1 让应用侧永久跳过迁移，而 alembic_version 从未落盘，
#    之后任何新迁移都不会被应用。restart: unless-stopped 会自动重试，直到成功。
echo "[entrypoint] 执行数据库迁移（alembic upgrade head，幂等）…"
if ! python -c "from app.database import run_migrations; run_migrations()"; then
  echo "[entrypoint] run_migrations 失败，退出并交由 restart 策略重试"
  exit 1
fi
DB_INIT_DONE=1

# 建库已由本 entrypoint 完成 → 让 uvicorn lifespan 跳过重复迁移/建表。
# 背景：uvicorn 进程内 asyncio.to_thread(run_migrations)（alembic 内部再 asyncio.run）
#       在长驻进程里会挂起（独立子进程则正常），故用开关让应用侧跳过。
export SSR_SKIP_STARTUP_DB_INIT="${DB_INIT_DONE:-0}"

# ---- 可选：灌演示数据 ----
if [ "${SEED_ON_START:-false}" = "true" ]; then
  echo "[entrypoint] SEED_ON_START=true，初始化演示数据…"
  python -m app.seed || echo "[entrypoint] seed 失败（可忽略）"
fi

# ---- 优雅关闭：**先停应用进程（web + worker），再停 PG** ----
# ⚠️ 不能用 `exec ...`：exec 会替换当前 shell，trap 随之消失 ⇒ docker stop 时
#    内置 PostgreSQL 收不到关闭信号、最终被 SIGKILL（非干净关闭）。
#    必须让应用作为子进程运行（后台 + wait），trap 才管得住。
# ⚠️ **顺序（2026-09-20 进程拆分 P3 修正）**：原先**先停 PG** —— 当时只有一个进程、
#    停掉就不再写库，问题不显；现在多了一个 worker，它可能**正在处理附件**
#    （写 attachment_clean_chunks）⇒ PG 先停会让它写库失败（白跑、甚至留半成品）。
#    故必须**先停应用、再停 PG**。
WEB_PID=""
WORKER_PID=""
SKIP_BUILTIN_PG=0
if [ -n "${DATABASE_URL:-}" ]; then SKIP_BUILTIN_PG=1; fi

stop_all() {
  _code="${1:-0}"
  echo "[entrypoint] 收到停止信号：先停应用进程（web + worker），再停 PostgreSQL…"
  # ① 通知两个应用进程优雅退出（worker 会把**未开始**的任务放回 pending、等**当前**附件跑完）
  for p in "$WORKER_PID" "$WEB_PID"; do
    if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
      kill -TERM "$p" 2>/dev/null || true
    fi
  done
  # ② 等它们退出；超时才强杀。25s 的来历：worker 自身 SHUTDOWN_GRACE_SECONDS=20s、
  #    单附件实测最长约 9.7s ⇒ 25s 足够；compose 侧 stop_grace_period 给 30s（留余量）。
  # ⚠️ 这里**刻意不用 `wait "$p"`**（2026-09-20 本地实测发现的缺陷）：
  #    若进程因**任何**原因杀不掉（僵尸 / 权限 / 平台差异），`wait` 会**永久阻塞**
  #    ⇒ 脚本挂死、容器停不下来。docker 的 `stop_grace_period` 虽能兜底，
  #    但脚本自己不该挂 ⇒ 改为「`kill -0` 轮询 + 计数上限」。
  # ⚠️ 用**计数**而非 `date` 比较：省掉每轮一次外部命令调用（容器内更省）。
  _GRACE_ROUNDS=25      # 25 × 1s ≈ 25s；worker 自身 SHUTDOWN_GRACE_SECONDS=20s，留出余量
  for p in "$WORKER_PID" "$WEB_PID"; do
    [ -n "$p" ] || continue
    _i=0
    while kill -0 "$p" 2>/dev/null; do
      _i=$(( _i + 1 ))
      if [ "$_i" -ge "$_GRACE_ROUNDS" ]; then
        echo "[entrypoint]   pid=$p 未在宽限期内退出，强制终止"
        kill -KILL "$p" 2>/dev/null || true
        break
      fi
      sleep 1
    done
  done
  # ③ 最后停 PG（此时已无应用进程在写库）
  if [ "$SKIP_BUILTIN_PG" != "1" ]; then
    echo "[entrypoint] 停止内置 PostgreSQL…"
    su postgres -s /bin/sh -c "$PGBIN/pg_ctl -D $PGDATA -m fast -w stop" 2>/dev/null || true
  fi
  exit "$_code"
}
trap 'stop_all 0' SIGTERM SIGINT

# ---- 启动应用：**同容器两个进程**（web + 清洗 worker，2026-09-20 进程拆分 P3）----
# 为什么拆：见 `docs/INGEST_PROCESS_SPLIT_PLAN.md` —— 把「延迟敏感的 HTTP」与
# 「吞吐型清洗（含 OCR）」隔到两个进程 ⇒ 前台不被抢核、清洗崩溃不拖垮 API、超时可强杀。
echo "[entrypoint] 启动应用进程（web + 清洗 worker）…"
python run.py &
WEB_PID=$!
python -m app.ingest.worker &
WORKER_PID=$!
echo "[entrypoint]   web pid=$WEB_PID ; worker pid=$WORKER_PID"

# ⚠️ `wait -n`（bash 4.3+）：**任一**进程退出即返回 ⇒ 容器随之退出，交 `restart` 策略拉起。
#    这正是「**容器状态与两个进程都相关**」的实现（用户 2026-09-20 明确要求）：
#    绝不允许「worker 悄悄死掉、而容器看起来仍然健康」—— 那会让上传的文件一直排队且无人处理。
#    ⚠️ 必须 `set +e` 包住：子进程失败时 `wait -n` 返回非 0，配合脚本开头的 `set -e`
#    会在**拿到退出码之前**就退出（那样连"哪个进程死了"都来不及记）。
set +e
wait -n
_EXIT_CODE=$?
set -e
echo "[entrypoint] 有应用进程退出（退出码 $_EXIT_CODE）⇒ 停止另一个进程并退出容器"
stop_all "$_EXIT_CODE"
