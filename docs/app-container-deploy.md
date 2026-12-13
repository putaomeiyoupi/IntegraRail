# sunshinerose app 镜像部署指南（供镜像使用者阅读）

> 本文档面向**仅拿到镜像、没有项目源码上下文**的部署者。
> 镜像（双仓同步，任选其一拉取）：
> - **阿里云 ACR（可选）**：`<your-acr-registry>/sunshinerose/app`
> - **GitHub GHCR**：`ghcr.io/putaomeiyoupi/integrarail:app`
> 该镜像**仅含应用**（FastAPI 后端 + 前端页面），**不含数据库**——需要自行提供 PostgreSQL 18。
> 适用于：已有外部 PG、或想数据库与应用分离部署的场景。

---

## 1. 镜像是什么

| 项 | 说明 |
|---|---|
| 应用 | 系统集成商合同物资管理系统（供货/采购合同、供需匹配、资金追溯、权限管理） |
| 数据库 | ❌ **不含**，需外部 PostgreSQL 18（应用启动时自动建表） |
| 前端 | 已包含在镜像内（访问 `/` 路径即可） |
| 架构 | amd64（x86 架构主机/群晖适用） |

> 想要"单容器自带数据库"的省心方案？请改用 **allinone 镜像**（`ghcr.io/putaomeiyoupi/integrarail:allinone`），部署指南见 [allinone-container-deploy.md](allinone-container-deploy.md)。

## 2. 架构

```
┌──────────────┐      DATABASE_URL       ┌──────────────────┐
│  app 容器     │ ──────────────────────▶ │  外部 PostgreSQL  │
│  (本镜像)     │  postgresql+asyncpg://  │  18（独立部署）    │
└──────────────┘                         └──────────────────┘
```

## 3. 前置准备：一个可用的 PostgreSQL 18（**必须带 pgvector**）

需要准备一个 PG 18 实例，并创建好用户和库：

```sql
CREATE USER ssr WITH PASSWORD '你的数据库密码' SUPERUSER;
CREATE DATABASE sunshinerose OWNER ssr;
```

### ⚠️ 必须额外安装并启用 pgvector（否则容器启动失败）

自附件清洗管线（迁移 `0050`）起，数据库需要 `vector` 扩展（上传文件的向量化语义检索）。
**app 镜像不含数据库，因此无法代为安装** —— 这一项由使用者在数据库侧完成。

```sql
-- ① 安装扩展包（Debian/Ubuntu + PGDG 源）
--    sudo apt install postgresql-18-pgvector
--    其他发行版见 https://github.com/pgvector/pgvector#installation
--    ⚠️ 若用 Docker，直接换 pgvector/pgvector:pg18 镜像即可，不用手工装（见下方方式 A）

-- ② 在目标库启用（只需一次，幂等）
\c sunshinerose
CREATE EXTENSION IF NOT EXISTS vector;

-- ③ 验证
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
-- 期望： vector | 0.8.6
```

> ⚠️ **`vector` 不是 trusted 扩展**（`pg_trgm` 是），普通角色无法自行 `CREATE EXTENSION`。
> 这也是上面 `CREATE USER ... SUPERUSER` 的原因 —— 应用启动时 `init_db` 会幂等兜底执行
> `CREATE EXTENSION IF NOT EXISTS vector`，该角色需有权限。

> ⚠️ **别照搬「开发机怎么装的」**：项目开发环境是 **Windows 版 PostgreSQL**，那里的 pgvector 是
> **下载社区构建的 zip 手动复制** `.dll` 进安装目录（因为官方 pgvector 不发 Windows 二进制）。
> 而 **Linux（本机镜像 / CI / 群晖 NAS / 你的服务器）只能走 `apt` 或官方预编译镜像** ——
> 两条渠道互不相通，版本号恰好都是 `0.8.6` 但**不是同一个包**（PGDG 是 `0.8.6-1.pgdg12+1`，
> Windows 社区版是 `0.8.6_18`）。本文档给出的都是 **Linux 侧**做法。

> 若不便给 SUPERUSER，则请 DBA 预先执行上方的 ②，之后应用账号无需任何扩展权限
> （**扩展已存在时 `CREATE EXTENSION IF NOT EXISTS` 不做权限检查**，是非特权 no-op）。

下面两种起库方式都已带 pgvector，任选其一：

**方式 A：pgvector 官方镜像（推荐，最省事）**

```bash
docker run -d --name sunshinerose-db --restart unless-stopped \
  -e POSTGRES_USER=ssr -e POSTGRES_PASSWORD=你的数据库密码 -e POSTGRES_DB=sunshinerose \
  -v /docker/sunshinerose-db/pgdata:/var/lib/postgresql/data \
  pgvector/pgvector:pg18
```

> ⚠️ **不要用 `postgres:18.4`** —— 该镜像**不含** pgvector，容器会在迁移 `0050` 处失败。
> `pgvector/pgvector:pg18` = 官方 postgres 18 + 已编译安装的 pgvector，由 pgvector 仓库自行维护，
> 追踪 PG 18 最新补丁版。用主版本 tag（`:pg18.4` 在 pgvector 侧不存在）。
> 镜像内扩展**已编译但未安装到库**，仍需对库执行一次上方 ② 的 `CREATE EXTENSION`；
> 应用会幂等兜底，`POSTGRES_USER` 在官方 postgres 镜像中是 SUPERUSER，故无需额外操作。

**方式 B：用已有的 `postgres:18.4`（需自行装扩展）**

```bash
docker exec -it sunshinerose-db bash
apt-get update && apt-get install -y postgresql-18-pgvector   # 需先挂 PGDG 源
psql -U ssr -d sunshinerose -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

## 4. 卷映射

| 容器内路径 | 用途 | 是否必须 |
|---|---|---|
| `/app/uploads` | 附件上传（物资图片等） | ✅ 建议（不映射则容器重建后附件丢失） |

权限：容器内应用以非 root 用户运行，宿主机映射目录需可写：

```bash
sudo mkdir -p /docker/sunshinerose/uploads
sudo chmod 777 /docker/sunshinerose/uploads
```

## 5. 环境变量（必须配置 3 个）

| 变量 | 必填 | 说明 |
|---|---|---|
| `DATABASE_URL` | ✅ | 外部数据库连接串，格式：`postgresql+asyncpg://用户:密码@主机:5432/库名` |
| `ENVIRONMENT` | ✅ | 固定填 `production` |
| `JWT_SECRET` | ✅ | ≥32 位随机字符串（登录令牌签名密钥）。生成：`openssl rand -hex 32` |
| `PRINT_QR_SECRET` | 可选 | 打印二维码签名种子。**留空则回落 `JWT_SECRET`**（此时轮换 JWT_SECRET 会作废历史二维码）；需长期稳定请在 `.env` 显式设置，**初值建议取当前 `JWT_SECRET` 的值**以免作废已打印单据的二维码 |

> ⚠️ 与 allinone 不同：app 镜像**没有** entrypoint 的密钥兜底，`JWT_SECRET` **必须显式设置**。
> 自 2026-09-14 起源码**不再内置任何默认密钥**（默认值为空串）⇒ 未设置时 `production` 直接**拒启**，
> 不存在「回落到公开已知密钥」的情形（比旧版「用默认值才拒启」更硬）。
> ⚠️ 应用启动时自动建表（Alembic 迁移 + init_db 兜底），**无需手动建表**。

## 6. 启动命令（单容器方式）

```bash
# 先登录镜像仓库（ACR 用用户名+固定密码；GHCR 用 GitHub PAT read:packages）
docker login <your-acr-registry> -u <ACR登录用户名>

docker run -d --name sunshinerose \
  --restart unless-stopped \
  -p 8000:8000 \
  -e DATABASE_URL="postgresql+asyncpg://ssr:你的数据库密码@数据库主机IP:5432/sunshinerose" \
  -e ENVIRONMENT=production \
  -e JWT_SECRET="你的64位随机密钥" \
  -v /docker/sunshinerose/uploads:/app/uploads \
  <your-acr-registry>/sunshinerose/app
```

## 7. 推荐方式：docker compose（应用 + 数据库一起管理）

官方编排（仓库内 `docker-compose.yml`）同时起 **pgvector 版 PG 18** + 应用，`DATABASE_URL` 自动注入：

```yaml
# docker-compose.yml（要点）
services:
  db:
    # ⚠️ 必须用 pgvector 官方镜像；postgres:18.4 不含扩展，迁移 0050 会失败
    image: pgvector/pgvector:pg18
    environment:
      POSTGRES_USER: ssr
      POSTGRES_PASSWORD: 你的数据库密码
      POSTGRES_DB: sunshinerose
    volumes:
      - /docker/sunshinerose-db/pgdata:/var/lib/postgresql/data
  web:
    image: <your-acr-registry>/sunshinerose/app
    depends_on:
      db:
        condition: service_healthy
    environment:
      DATABASE_URL: postgresql+asyncpg://ssr:你的数据库密码@db:5432/sunshinerose
      ENVIRONMENT: production
      JWT_SECRET: 你的64位随机密钥
    volumes:
      - /docker/sunshinerose/uploads:/app/uploads
    ports:
      - "8000:8000"
```

```bash
docker compose up -d
```

> **升级注意**：从旧版（迁移 `0049` 及之前）升到本版，需把 db 服务的 `postgres:18.4`
> 改成 `pgvector/pgvector:pg18` 并 `docker compose up -d`。**原 pgdata 卷可直接复用**
> （同 PG 大版本 18，数据兼容），启动后应用会自动装扩展 + 跑迁移 `0050`。

## 8. 账号初始化（必读）

应用启动自动建表，但**默认空库没有账号**，直接登录会失败。初始化账号：

```bash
# 方式 A：手动 seed（推荐，幂等、不动数据）
# ⚠️ 需要 sudo（docker 要求 root）；容器名以 docker ps 查到的实际为准，不一定是 sunshinerose
sudo docker exec sunshinerose python -m app.seed

# 方式 B：compose 场景（群晖等无 docker 组权限的环境同样需 sudo 前缀）
sudo docker compose exec web python -m app.seed
```

> 若报 `permission denied while trying to connect to the Docker daemon socket` → 命令前面加 `sudo`。

**seed 创建的演示账号：**

| 账号 | 密码 | 权限范围 |
|---|---|---|
| `admin` | `admin123` | 全部权限 + 用户与权限管理 |
| `demo1` | `demo1123` | 供货合同读写（含收款）、调试台账读写、仓库只读 |
| `demo2` | `demo2123` | 采购合同读写（含付款）、往来单位只读、资金匹配 |
| `demo3` | `demo3123` | 供货/采购合同只读、资金匹配（无往来/物资库） |
| `demo4` | `demo4123` | 全模块只读 |

> ⚠️ **切勿使用 `python -m app.seed --reset`**：`--reset` 会**永久删除**全部业务单据、演示账号，以及**您在界面上手工维护的往来单位 / 物资主数据**（仅保留 `print_templates` / `numbering_templates` / `app_settings` 三张纯配置表；⚠️ **合同级分类 `categories` 自 2026-09-22 起已登记进清库清单，会被一并清空且 seed 不重建**）。**生产环境绝对不要碰。**
> 该命令有**二次确认**：会列出将被删除的数据与真实行数，须逐字输入 `RESET`；非交互场景（脚本 / CI）必须显式加 `--yes` 才会执行。
> 若不想用演示账号：登录 admin 后在「用户管理」里创建自己的账号。

## 9. 验证是否成功

```bash
docker logs -f sunshinerose        # 看到 Application startup complete 即成功
curl http://localhost:8000/     # 返回页面 HTML
```

## 10. 备份与恢复

```bash
# 备份数据库（app 容器内执行）
docker exec sunshinerose pg_dump -U ssr sunshinerose > backup.sql
# 附件在 uploads 卷目录，直接复制即可
```

---

## 常见问题（FAQ）

- **Q: 容器一直重启 / 报连不上数据库？** → 检查 `DATABASE_URL` 是否正确、外部 PG 是否可达（`pg_isready -h 数据库主机IP`）、PG 版本是否为 18。
- **Q: 日志报 `permission denied to create extension "vector"` 或 `type "vector" does not exist`？** → 数据库缺 pgvector。这是**外部库模式最常见的启动失败原因**（app 镜像不含数据库，无法代为安装）。解决见「3. 前置准备」：
  ```sql
  -- 以超级用户对目标库执行一次
  CREATE EXTENSION IF NOT EXISTS vector;
  ```
  若还未装扩展包，先 `apt install postgresql-18-pgvector`（或直接换用 `pgvector/pgvector:pg18` 镜像）。装好后重启应用容器即可，**不需要**清空数据库。
- **Q: 端口 8000 被占用？** → 映射到其他宿主机端口（如 `-p 9000:8000`）。
- **Q: 想连云数据库 / RDS？** → 直接改 `DATABASE_URL` 指向云 PG 即可。⚠️ 但**云 PG 通常不提供 pgvector 的自动安装**，需在控制台启用扩展（阿里云 RDS 的「插件管理」、腾讯云 TDSQL-C 的「扩展管理」等），或确认所选规格已内置。当前**未在云 PG 上实测过**，首次使用请先按「3. 前置准备」验证扩展可用。
- **Q: 忘记密码？** → 数据在外部 PG，可连库重置；或删卷重建（数据将丢失）。
- **Q: 与 allinone 镜像有何区别？** → allinone 内置 PG 单容器搞定（**扩展自动装好，零额外操作**）；app 需外部 PG、适合已有数据库或数据库分离的架构（**扩展需自备**）。功能上二者完全一致。
- **Q: 容器里能跑 `scripts/` 下的运维脚本吗？** → **不能，镜像刻意不含 `scripts/`**（只打包 `app` / `frontend` / `tools` / `migrations` + `alembic.ini` / `run.py` / `entrypoint.sh`）。容器内运维请用**镜像内已有**的入口：`python -m app.seed`（账号初始化 / 重置）、`pg_dump` / `psql`（备份与查库）。确实需要某个脚本时的临时做法：
  ```bash
  docker cp scripts/<脚本>.py <容器名>:/app/scripts/
  docker exec <容器名> python scripts/<脚本>.py      # 默认 dry-run，确认后再加 --apply
  ```
  > ⚠️ **2026-09-23 拍板：不把 `scripts/` 放进镜像**（`scripts/` 共 105 文件 / 3.0 MB，含 `cleanup_orphan_attachments --delete`、`restore_db` 等破坏性脚本）。理由与「什么情况下应重开此决定」见需求节点 `R-0091`。

