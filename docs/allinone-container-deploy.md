# sunshinerose all-in-one 镜像部署指南（供镜像使用者阅读）

> 本文档面向**仅拿到镜像、没有项目源码上下文**的部署者。
> 镜像（双仓同步，任选其一拉取）：
> - **阿里云 ACR（可选）**：`<your-acr-registry>/sunshinerose/allinone`
> - **GitHub GHCR**：`ghcr.io/putaomeiyoupi/integrarail:allinone`
> 该镜像内置 PostgreSQL 18，单容器即可运行完整系统（FastAPI 后端 + 前端页面 + 数据库）。

---

## 1. 镜像是什么

| 项 | 说明 |
|---|---|
| 应用 | 系统集成商合同物资管理系统（供货/采购合同、供需匹配、资金追溯、权限管理） |
| 数据库 | 内置 PostgreSQL 18（随容器启动，无需单独安装） |
| 前端 | 已包含在镜像内（访问 `/` 路径即可） |
| 架构 | amd64（x86 架构主机/群晖适用） |

## 2. 最低要求

- Docker 环境（或群晖 Container Manager 等 Docker 管理界面）
- 一个可用端口（默认 8000）
- 约 1GB 可用内存

## 3. 卷映射（必须）

容器内有 **3 个目录需要映射到宿主机**，否则容器重建后数据丢失：

| 容器内路径 | 用途 | 映射示例（群晖/宿主机） | 是否必须 |
|---|---|---|---|
| `/var/lib/postgresql/data` | **数据库数据**（最重要） | `/docker/sunshinerose/pgdata` | ✅ 必须 |
| `/app/uploads` | 附件上传（物资图片等） | `/docker/sunshinerose/uploads` | ✅ 建议 |
| `/app/data` | JWT 密钥等运行状态 | `/docker/sunshinerose/appdata` | ✅ 建议 |

### ⚠️ 卷权限设置（关键，否则启动失败）

| 卷 | 权限要求 | 原因 |
|---|---|---|
| pgdata | 属主必须为 **UID 999**（postgres 用户） | 容器内 PG 以 postgres 用户运行，无权写宿主机目录会 initdb 失败 |
| uploads / appdata | 建议宽松权限 | 应用进程需要写入 |

**Linux 宿主机执行：**
```bash
sudo mkdir -p /docker/sunshinerose/pgdata /docker/sunshinerose/uploads /docker/sunshinerose/appdata
sudo chown -R 999:999 /docker/sunshinerose/pgdata   # ← 必须
sudo chmod 777 /docker/sunshinerose/uploads /docker/sunshinerose/appdata
```

**群晖 Container Manager 用户**：通过「控制面板 → 终端机和 SNMP → 启用 SSH」后执行上面的命令；或 File Station 里对 uploads/appdata 目录设置可读写权限。

## 4. 环境变量（必须配置 2 个）

| 变量 | 必填 | 说明 |
|---|---|---|
| `ENVIRONMENT` | ✅ | 固定填 `production`（非开发环境，强制安全校验） |
| `JWT_SECRET` | ✅ | ≥32 位随机字符串（登录令牌签名密钥）。生成：`openssl rand -hex 32` |
| `PRINT_QR_SECRET` | 可选 | 打印二维码签名种子。**留空（推荐）时由 entrypoint 在首次启动固化为「当时的 JWT 种子」并持久化到 appdata 卷**；显式设置则与 JWT 完全解耦 |
| `POSTGRES_PASSWORD` | 建议 | 内置 PG 数据库密码（默认 `sunshinerose`，生产建议改） |
| `SEED_ON_START` | 可选 | `true` = 每次启动自动灌入演示账号（幂等；默认 `false` 空库）。**空库首次使用需先初始化账号**，详见「8. 账号初始化」 |
| `CORS_ORIGINS` | 可选 | 前端跨域来源（同源部署留空即可） |

> ⚠️ `ENVIRONMENT=production` 时若 `JWT_SECRET` 未设置或 <32 位，容器会**拒绝启动**（安全设计）。
>
> 💡 **两把种子的关系**：`PRINT_QR_SECRET` 留空时等于 `JWT_SECRET`，但首次启动会被**自动固化到 appdata 卷**。
> 一旦有单据打印出去，两把种子都应视为**长期不变**：轮换 `JWT_SECRET` 不再影响已固化的二维码；
> 而改动 `PRINT_QR_SECRET` 会**作废全部历史二维码**（纸质单据需重打）。

## 5. 端口映射

| 容器内 | 宿主机 | 说明 |
|---|---|---|
| 8000 | 8000（可改） | 应用端口，访问 `http://主机IP:8000/` |

## 6. 启动命令

**镜像地址**（双仓同步，任选其一）：
- 阿里云 ACR（**可选**）：`<your-acr-registry>/sunshinerose/allinone`
- GitHub GHCR：`ghcr.io/putaomeiyoupi/integrarail:allinone`

```bash
# 先登录镜像仓库（ACR 用用户名+固定密码；GHCR 用 GitHub PAT read:packages）
docker login <your-acr-registry> -u <ACR登录用户名>

docker run -d --name sunshinerose \
  --restart unless-stopped \
  -p 8000:8000 \
  -e ENVIRONMENT=production \
  -e JWT_SECRET="你的64位随机密钥" \
  -v /docker/sunshinerose/pgdata:/var/lib/postgresql/data \
  -v /docker/sunshinerose/uploads:/app/uploads \
  -v /docker/sunshinerose/appdata:/app/data \
  <your-acr-registry>/sunshinerose/allinone
```

群晖 Container Manager：注册表 → 添加 `<your-acr-registry>`（填用户名/密码）→ 搜索 `sunshinerose/allinone` 拉取；创建容器 → 按上表配置「卷」「环境变量」「端口」即可，**无需开启特权模式**。Container Manager 支持 ACR 的用户名密码认证，无需 SSH 命令行。

## 7. 首次启动注意事项

1. 首次启动会初始化数据库（约 1 分钟），日志出现 `[entrypoint] 启动应用 (uvicorn)` 后等待 `Application startup complete` 即可访问。
2. 若容器反复重启：检查 pgdata 卷权限（`chown 999:999`）是否已执行；**曾用旧版本镜像初始化过的数据目录需清空后重试**。
3. 访问 `http://主机IP:8000/` 前，**必须先初始化账号**（见下方「8. 账号初始化（必读）」），否则空库无法登录。

### ⚠️ 关于 pgvector 扩展（镜像已内置，无需手动操作）

自附件清洗管线（迁移 `0050`）起，数据库需要 `vector` 扩展（向量检索，用于上传文件的语义搜索）。

| 项目 | 说明 |
|---|---|
| 扩展是否在镜像里 | ✅ 已内置（`postgresql-18-pgvector`，随 `apt` 安装，与内置 PG 18 同源） |
| 需要在库里执行吗 | ✅ 需要，但**由启动脚本自动完成**，使用者无需操作 |
| 由谁执行 | `entrypoint.sh` 以 `postgres` 超级用户在跑迁移**之前**执行 `CREATE EXTENSION vector`，随后把扩展 owner 移交应用账号 `ssr` |
| 为什么不能自动由应用账号建 | `vector` **不是** PG 13+ 的 trusted 扩展（`pg_trgm` 是），普通角色无法自行创建 |

**日志确认**：首次启动日志应出现下面两行，缺任一行说明走过兜底路径（仍可用，但建议排查）：

```
[entrypoint] 预装非 trusted 扩展（vector）…
[entrypoint] 执行数据库迁移（alembic upgrade head，幂等）…
```

**验证扩展已装好**（可选）：

```bash
sudo docker exec sunshinerose \
  su postgres -s /bin/sh -c '/usr/lib/postgresql/18/bin/psql -d sunshinerose -c "SELECT extname, extversion FROM pg_extension WHERE extname = '"'"'vector'"'"';"'
# 期望：vector | 0.8.6
```

> **升级说明**：从旧版本镜像（迁移 `0049` 及之前）升级到本版本，**直接 `docker compose -f docker-compose.single.yml up -d --build` 即可**，
> 启动脚本会自动装扩展并跑迁移 `0050`。**不要**删 pgdata 卷 —— 那会丢数据，且完全没必要。

## 8. 账号初始化（必读）

> 默认 `SEED_ON_START=false`（空库），**容器里没有任何账号，直接登录会失败**。首次使用前必须执行下面任一种方式创建账号。

**方式 A：容器启动后手动执行 seed（推荐，幂等、不重启、不动数据）**

```bash
sudo docker exec sunshinerose python -m app.seed
```

> ⚠️ **两个常见坑**：
> 1. **需要 `sudo`**：docker 命令要求 root 权限，不加会报 `permission denied while trying to connect to the Docker daemon socket`；
> 2. **容器名不一定叫 `sunshinerose`**：群晖 Container Manager 创建的容器名是自动生成的（如 `xxx-1`）。执行前先 `sudo docker ps` 查看实际容器名，把命令里的 `sunshinerose` 换成你的真实容器名。

> `seed` 是幂等的：已存在的账号跳过、缺失的补建，**不会**清空任何已有数据。执行一次即可。

**方式 B：设置环境变量自动灌入（容器每次启动都会执行 seed，同样幂等）**

创建容器时加环境变量 `SEED_ON_START=true`；或容器已创建后，在容器配置的环境变量里加上再重启。

**seed 创建的演示账号：**

| 账号 | 密码 | 权限范围 |
|---|---|---|
| `admin` | `admin123` | 全部权限 + 用户与权限管理 |
| `demo1` | `demo1123` | 供货合同读写（含收款）、调试台账读写、仓库只读 |
| `demo2` | `demo2123` | 采购合同读写（含付款）、往来单位只读、资金匹配 |
| `demo3` | `demo3123` | 供货/采购合同只读、资金匹配（无往来/物资库） |
| `demo4` | `demo4123` | 全模块只读 |

> ⚠️ **切勿使用 `python -m app.seed --reset`**：`--reset` 会**永久删除**全部业务单据、演示账号，以及**您在界面上手工维护的往来单位 / 物资主数据**（仅保留 `print_templates` / `numbering_templates` / `app_settings` 三张纯配置表；⚠️ **合同级分类 `categories` 自 2026-09-22 起已登记进清库清单，会被一并清空且 seed 不重建**），仅用于重建演示库。**生产环境绝对不要碰。**
> 该命令有**二次确认**：会列出将被删除的数据与真实行数，须逐字输入 `RESET`；非交互场景（脚本 / CI）必须显式加 `--yes` 才会执行。

> 若不想用演示账号：登录 `admin` 后在「用户管理」里创建自己的账号，再停用/删除演示账号即可。

## 9. 验证是否成功

```bash
docker logs -f sunshinerose   # 看到 Application startup complete 即成功
curl http://localhost:8000/   # 返回页面 HTML
```

## 10. 备份与恢复

```bash
# 备份数据库（容器内执行）
docker exec sunshinerose pg_dump -U ssr sunshinerose > backup.sql
# 附件在 uploads 卷目录，直接复制即可
```

---

## 常见问题（FAQ）

- **Q: 容器一直重启？** → ① 检查 pgdata 卷 `chown 999:999`；② 检查 JWT_SECRET 是否 ≥32 位；③ 用 `docker logs` 查看具体报错。
- **Q: 端口 8000 被占用？** → 映射到其他宿主机端口（如 `-p 9000:8000`），访问 `http://IP:9000/`。
- **Q: 想连外部数据库？** → 设置 `DATABASE_URL`（asyncpg 连接串），镜像将跳过内置 PG。
  ⚠️ **但外部库必须预先装好 `vector` 扩展**（本镜像的自动预装只在「使用内置 PG」时生效）：
  ```sql
  -- 以超级用户对目标库执行一次（外部 PG 无 entrypoint，需 DBA 操作）
  CREATE EXTENSION IF NOT EXISTS vector;
  ```
  未装时容器会停在迁移 `0050` 并反复重启，日志报 `permission denied to create extension "vector"`。
- **Q: 忘记密码？** → 数据在 pgdata 卷，可连库重置；或删卷重建（数据将丢失）。
- **Q: 启动日志报 `type "vector" does not exist` / `permission denied to create extension`？** → 扩展未装且当前角色无权限建。内置 PG 模式请确认用的是**本版本及之后的镜像**（旧镜像不含 pgvector 包）；外部库模式请按上一条由 DBA 预装。
- **Q: 容器里能跑 `scripts/` 下的运维脚本吗？** → **不能，镜像刻意不含 `scripts/`**（只打包 `app` / `frontend` / `tools` / `migrations` + `alembic.ini` / `run.py` / `entrypoint.sh`）。容器内运维请用**镜像内已有**的入口：`python -m app.seed`（账号初始化 / 重置）、`pg_dump` / `psql`（备份与查库）。确实需要某个脚本时的临时做法：
  ```bash
  docker cp scripts/<脚本>.py sunshinerose:/app/scripts/
  docker exec sunshinerose python scripts/<脚本>.py      # 默认 dry-run，确认后再加 --apply
  ```
  > ⚠️ **2026-09-23 拍板：不把 `scripts/` 放进镜像**（`scripts/` 共 105 文件 / 3.0 MB，含 `cleanup_orphan_attachments --delete`、`restore_db` 等破坏性脚本）。理由与「什么情况下应重开此决定」见需求节点 `R-0091`。

