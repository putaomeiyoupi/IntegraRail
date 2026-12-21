# 项目助手

> 开往交付｜让项目顺利抵达

给系统集成商用的内部管理平台，把合同、仓库、调试、资料和物资台账放在一起，几块数据是通的：采购到货、供货移交会自动生成仓库单据；设备类物资一件一个码，扫码能查到它从采购、入库到交付、调试的记录；合同、资料标签、调试节点的权限可以按人单独授权。

登录后的门户有 7 个入口：

- **合同管理**：供货合同、采购合同及其明细，下单、到货、移交、计价、收付款；供货下单可联动生成采购下单，另有资金匹配、物资追溯、往来单位、打印模板与二维码、编号规则。
- **调试管理**：用项目树和分类树管设备台账，按模板批量生成设备，逐项记录调试结果；支持多调试阶段、设备安装位置、装配与换装、统计报表、调试打印和节点级权限。
- **资料库**：文件浏览、上传、归档、标签树和标签级权限；合同、调试等业务附件会自动归档进来。上传后自动抽取文字（扫描件走 OCR，图片可做描述）、切块、向量化，支持全文检索和语义检索；外部 AI 工具可通过 MCP 知识库检索。
- **仓库管理**：库存总览与流水、入库、出库、调拨、客户退回/采购退货、盘点、组装/拆解、仓库与库位设置。库存只由过账动作变动。
- **物资主数据**：物料档案、启停、附件、导入导出、参考价、套件组成（BOM）；物料分数量记账和一物一码两种。
- **实物码**：一物一码的台账，一件一个码，扫码可查，支持标签打印和补打，能看这台设备的调试历史和装配记录。
- **用户管理**：账号、权限码、权限模板、资源授权（合同 / 资料标签 / 调试节点）和审计查询。

另外有微信小程序端，使用同一套接口：看板、扫码定位单据、合同查看与下单/到货/移交/签收（可现场拍照留证）、物资追溯与查询、资料库浏览。

后端 FastAPI + PostgreSQL，前端是零构建静态页面，一个 Docker 容器即可运行。

> 本项目是用 WorkBuddy 开发的 vibecoding 作品：需求、代码、测试和文档大部分由 AI 参与完成，作者负责提需求、做决定和验收。如果它帮到了你，欢迎 [请作者喝杯咖啡](#接受捐助)（自愿，非必须）。

---

> 📄 **本文件是公开发布版的 README**（面向使用者与部署者）。
> 本项目**只发布可用于生产部署的内容**：测试套件、开发工具链与内部开发记录**不在公开仓内**。

| 想做什么 | 去哪里 |
|---|---|
| 了解功能现状与路线图 | **[docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md)**（顶层文档枢纽） |
| 部署到服务器 / NAS | **[docs/allinone-container-deploy.md](docs/allinone-container-deploy.md)**（单容器，推荐）· **[docs/app-container-deploy.md](docs/app-container-deploy.md)**（应用与库分离） |
| 调用 API（curl 全链路演练） | **[docs/USAGE.md](docs/USAGE.md)** |
| 参与贡献 | **[CONTRIBUTING.md](CONTRIBUTING.md)** |
| 许可与第三方组件 | **[LICENSE](LICENSE)** · **[NOTICE.md](NOTICE.md)** |

---

## 🐳 Docker 镜像部署（快速开始）

> 只拿到镜像、不了解项目源码的部署者，请直接阅读完整指南：
> - **单容器自带数据库**：**[docs/allinone-container-deploy.md](docs/allinone-container-deploy.md)**（内置 PostgreSQL，推荐）
> - **应用与数据库分离**：**[docs/app-container-deploy.md](docs/app-container-deploy.md)**（app 镜像，需外部 PG）

**两种镜像**（可从源码用随附 Dockerfile 自行构建，也可使用下述公开镜像）：

| 镜像 | 特点 | 适用 |
|---|---|---|
| `…:allinone` | 内置 PostgreSQL 18，单容器即完整系统 | 最快上手，推荐 |
| `…:app` | 仅应用，需外部 PG 18（`DATABASE_URL` 连接） | 已有数据库 / 分离架构 |

镜像地址（GHCR = GitHub Container Registry）：
- 公开镜像：`ghcr.io/putaomeiyoupi/integrarail:{allinone,app}`
- 自建 / 镜像到自己的仓库：把下面的 `<your-registry>` 换成你的 registry 地址即可，
  镜像名同为 `<your-registry>/sunshinerose:{allinone,app}`

### allinone 镜像快速开始

**三个必须的卷映射**：

| 容器内路径 | 用途 | 权限要求 |
|---|---|---|
| `/var/lib/postgresql/data` | 数据库数据 | 属主 **UID 999**（postgres），否则 initdb 失败 |
| `/app/uploads` | 附件上传 | 可读写 |
| `/app/data` | JWT 密钥与二维码签名种子持久化 | 可读写 |

**环境变量（前两个必填，第三个可选）**：

| 变量 | 值 |
|---|---|
| `ENVIRONMENT` | `production` |
| `JWT_SECRET` | ≥32 位随机串（生成：`openssl rand -hex 32`） |
| `PRINT_QR_SECRET` | 打印二维码签名种子；留空 = 回落 `JWT_SECRET`（单容器镜像首次启动会自动固化到数据卷）。改动它会作废历史二维码 |

```bash
docker run -d --name sunshinerose --restart unless-stopped -p 8000:8000 \
  -e ENVIRONMENT=production -e JWT_SECRET="你的64位随机密钥" \
  -v /docker/sunshinerose/pgdata:/var/lib/postgresql/data \
  -v /docker/sunshinerose/uploads:/app/uploads \
  -v /docker/sunshinerose/appdata:/app/data \
  ghcr.io/putaomeiyoupi/integrarail:allinone   # 或 <your-registry>/sunshinerose:allinone
```

**账号初始化（空库无账号，必做）**：
```bash
# ⚠️ 需要 sudo；容器名以 `docker ps` 查到的实际为准（部分 NAS 平台自动生成的可能是 xxx-1）
sudo docker exec sunshinerose python -m app.seed
```
> 创建 admin/admin123 等演示账号；幂等，不清数据。报 `permission denied ... docker.sock` 就是少了 `sudo`。

启动后访问 `http://主机IP:8000/`。

---

系统管理两类合同：

- **供货合同**（面向甲方/客户）：物资数量调整、到货跟踪、移交记录、计价与收款管理。
- **采购合同**（面向供应商）：采购下单、到货跟踪、签收、支付管理。

供货下单可以直接带出采购下单，采购到货会**同事务反推**对应的供货到货；**资金匹配**把甲方收款与供应商付款对应起来，保证可追溯。

---

## 功能模块

| 模块 | 核心能力 |
|------|----------|
| 认证与权限 | JWT 登录、密码哈希、基于权限码的细粒度权限（users.permissions JSONB，去角色化），多用户并发与权限隔离 |
| 合同级权限（ACL） | 管理员按「用户 × 合同」粒度 grant/deny 权限，叠加在全局权限之上（`/contract-permissions/*`），含审计 |
| 往来单位 | 客户（甲方）、供应商、物资库的基础数据维护（含物资历史追溯） |
| 供货合同管理 | 合同 CRUD、物资明细、数量调整（带审计日志）、下单/到货跟踪、移交记录、计价、甲方收款、明细 Excel 导入与批量调整 |
| 采购合同管理 | 合同 CRUD、物资明细、采购下单、到货跟踪、签收、供应商付款、明细 Excel 导入 |
| 下单联动 | 供货下单联动生成采购下单（`PurchaseOrder.supply_shipment_id`）；采购到货同事务自动反推供货到货 |
| 资金匹配 | 甲方收款 ↔ 供应商付款 的对应关系（回款冲采购款，支持自动匹配） |
| 追溯与看板 | 单条物资的「物资+资金」双向追溯；全局统计看板 |
| 物资主数据 | 物料档案、启停、附件、Excel 导入导出、参考价；数量记账 / 一物一码两种模式；套装组成（BOM）与可配套数 |
| 仓库管理 | 多仓库存台账、出入库、调拨（发出→在途→接收）、客户退回 / 采购退货、盘点、组装拆解、仓库与库位设置；与合同到货/移交联动自动生成移动单 |
| 实物码 | 一物一码台账（设备类物料过账建码）、扫码查询、标签打印/补打、采购→入库→出库→交付→调试全链路与装配段历史 |
| 调试管理 | 项目树 + 分类树台账、模板批量生成设备、逐项调试记录、多调试阶段、位置管理、装配换装、统计报表、打印、节点级 ACL |
| 资料库 | 标签树 + 系统树双维目录、节点级标签 ACL、业务附件自动归档、文件浏览；上传后自动清洗（文本抽取 / 扫描件 OCR / 图片描述 / 切块 / 向量化）与全文 + 语义检索 |
| MCP 知识库 | 外部 Agent（MCP 客户端）检索资料库，支持全文/向量检索与脱敏控制（`/mcp`） |
| 打印管理 | 打印模板编辑（含示例底图）、二维码生成（下单/移交单 QR，`/api/qr*`） |
| 系统管理 | 用户管理、权限模板、编号模板、审计日志（`/audits`） |

### 演示账号（权限范围）

| 账号 | 密码 | 说明 | 权限范围 |
|------|------|------|----------|
| `admin` | `admin123` | 管理员 | 全部权限 + 用户与权限管理 |
| `demo1` | `demo1123` | 演示账号 1 | 供货合同读写（含收款）、调试台账读写、仓库只读 |
| `demo2` | `demo2123` | 演示账号 2 | 采购合同读写（含付款）、往来单位只读、资金匹配 |
| `demo3` | `demo3123` | 演示账号 3 | 供货/采购合同只读、资金匹配（无往来/物资库） |
| `demo4` | `demo4123` | 演示账号 4 | 全模块只读 |

> ⚠️ 账号名 `demo1..demo4` **不代表岗位**：它们只是四个演示账号的序号，
> 能做什么**只看右列权限**。历史上的 `sales` / `purchase` / `finance` / `viewer`
> 已于 2026-11-13 改名（迁移 `0013`）。

> ⚠️ 以上为**初始化演示账号**，生产环境请立即修改密码或按需重建账号。
>
> 权限模型已**去角色化**：权限码（如 `supply:write`、`user:manage`）在 `app/permissions.py` 中集中定义，用户的权限直接存于 `users.permissions`（JSONB 权限码数组，由 `app/seed.py` 按 `DEFAULT_USER_PERMISSIONS` 初始化）。无角色表；权限字典通过 `GET /permissions` 动态获取，前端零硬编码。

---

## 从源码运行（不用镜像）

### 1. 环境
- Python 3.13+（镜像/本机均已对齐 3.13；3.11 亦可运行）
- 操作系统：Windows / Linux / macOS
- 一个 PostgreSQL 18 实例（需 `pgvector` 扩展；迁移会用到）

### 2. 安装依赖
```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux/macOS
pip install -r requirements.txt
```

### 3. 初始化数据库与演示账号
```bash
python -m app.seed              # 建表 + 内置 5 个演示账号与系统权限模板
python -m app.seed --demo-light # 额外注入演示主数据（客户/供应商/物资）与业务全链路
```
需通过 `.env` 的 `DATABASE_URL` 指向一个 PostgreSQL 库。默认**不再注入**主数据与业务单据（由用户在界面手工维护）；演示环境加 `--demo-light` 注入一套演示合同、匹配、收付款数据。

### 4. 启动后端
```bash
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```
- 交互式 API 文档：`http://127.0.0.1:8000/docs`（Swagger UI）
- OpenAPI Schema：`http://127.0.0.1:8000/openapi.json`

### 5. 打开控制台（C/S 客户端）
直接用浏览器打开 `frontend/index.html`，在登录框填入后端 API 地址（默认 `http://127.0.0.1:8000`）与账号即可。
也可托管静态目录后访问，例如：
```bash
python -m http.server 8080 --directory frontend
# 浏览器访问 http://127.0.0.1:8080
```

> 💡 镜像部署时不需要这一步 —— 应用会自行托管静态控制台，访问 `http://主机IP:8000/` 即是界面。

---

## 配置 PostgreSQL（生产）

本项目仅支持 PostgreSQL（迁移幂等补列、行级锁、`TRUNCATE RESTART IDENTITY` 等均为 PG 语义，其它方言未适配）。仅需配置 `DATABASE_URL` 环境变量即可，无需改动业务代码。

`.env`（或系统环境变量）：
```ini
# PostgreSQL（唯一支持的数据库）
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/contract_db
JWT_SECRET=请修改为强随机字符串
```

驱动 `asyncpg` 已包含在 `requirements.txt` 中。初始化与启动步骤不变（先 `python -m app.seed`，再启动 uvicorn）。

---

## 接口在哪里看

| 需求 | 位置 |
|---|---|
| 交互式试调用（含全部端点与 schema） | 运行后的 `/docs`（Swagger UI） |
| 机器可读契约 | 运行后的 `/openapi.json` |
| 业务链路演练（登录 → 建客户/物资 → 供货合同 → 下单/到货/移交/收款 → 采购 → 资金匹配 → 追溯 → 权限 → 附件） | **[docs/USAGE.md](docs/USAGE.md)** |

所有写接口需携带 `Authorization: Bearer <token>` 头；权限受细粒度权限码（`users.permissions`）控制。

---

## 微信小程序对接说明

小程序（或任何第三方客户端）只需：
1. 调用 `POST /auth/login` 获取 JWT；
2. 在后续请求头携带 `Authorization: Bearer <token>`；
3. 按接口文档调用对应 JSON 接口。

后端已做如下预留，便于小程序直接对接：
- 纯 JSON / REST 风格，无服务端渲染依赖；
- 统一错误格式（`{"detail": ...}`），便于小程序统一拦截；
- 分页/过滤参数标准化，便于移动端列表；
- 所有金额、数量为数值类型，日期为 `YYYY-MM-DD` 字符串。

建议小程序端将 `API_BASE` 指向本服务的公网地址（可配合 Nginx + HTTPS 反向代理）。

---

## 数据一致性说明

- 数量类字段（已发货/已到货/已移交/已下单/已付款）在对应业务动作（发货、到货、移交、下单、付款）发生时**自动累加**，保证与明细一致。
- 含税总价 `line_amount` 与合同总额由「数量 × 单价 ×(1+税率)」**实时计算**，不冗余存储，避免脏数据。
- 数量调整写入独立审计表 `supply_qty_adjustments`，可追溯「谁、何时、由多少改为多少、原因」。
- 供货下单与采购下单通过 `supply_shipment_id` 关联，采购到货在同一事务里反推对应的供货到货；资金匹配为独立关联表，记录甲方收款与供应商付款之间的对应关系。

---

## 单号分配的并发安全

系统单号（`SO-` 供货下单 / `SA-` 供货到货 / `TR-` 移交 / `PO-` 采购下单 / `AR-` 采购到货）采用
「**扫描已用号 → 取最小未用正整数**」策略，因此**支持回收**：删掉 `SO-004` 后，
下一次分配会重新拿到 `SO-004`，不留空洞。编号格式为冻结契约 `f"{prefix}-{n:03d}"`。

这个策略天然存在 TOCTOU 竞态：两个并发请求会读到同一份「已用号」快照、算出同一个号，
后提交的那个撞 unique 约束 → 整事务回滚 → 偶发 500。**单 worker 也会发生**
（`await db.execute(...)` 就是协程让出点，不需要多进程）。

修复方式（PostgreSQL）：分配前先对 `shipment_no_seq` 表按 `prefix` 取**排他行锁**，
把「扫描 → 计算 → 插入 → 提交」串行化。锁生命周期 = 事务，随 `create_shipment` 唯一的
`db.commit()` 释放。

几个容易踩的点：

- `shipment_no_seq` 只是**锁的载体**，它的 `last_value` 恒为 0、**不参与编号计算** ——
  编号始终由实时扫描得出，这样才能保住回收语义。
- `peek_next_no`（预览下一个号）**永远不得加锁**，否则光是打开下单弹窗就会阻塞真实下单。
- 加锁只覆盖 `SO / SA / TR / PO / AR` 五个自动分配前缀；用户手填的单号不走这条路径。
- 兜底：提交处均捕获 `IntegrityError`，转成 `400 单号冲突，请重试`，不再向用户抛 500。

---

## 功能降级开关

出问题时可以单独关掉某个特性回退到旧行为，**无需回滚代码**。取值 `0` = 关闭，
其余（含未设置）= 开启。启动时会在日志里打印当前状态：

```
INFO:     [startup] SSR_CAND_SCOPE = ON  (下单候选采购明细上下文校验：启用)
```

| 环境变量 | 默认 | 作用 | 关闭后 |
| --- | --- | --- | --- |
| `SSR_CAND_SCOPE` | ON | `candidate-items` 强制校验 `supply_contract_id`，且物资必须属于该供货合同 | 回退旧行为：只按 `material_id` 查，不做上下文约束 |

`SSR_CAND_SCOPE` 解决的是一个信息泄露问题：改造前该接口只做模块级权限校验，
持 `logistics:read`（2026-11-13 前名为 `logistics:write`）的用户曾可以遍历 `material_id` 枚举出全库的采购合同号、供应商名、
计划量与未下单量。开启后可查询面被压缩到「当前供货合同的明细物资」。

---

## 贡献指南

欢迎外部贡献。参与前请先阅读 **[CONTRIBUTING.md](CONTRIBUTING.md)**（分支与提交规范、DCO 署名要求、代码风格、PR 流程）。

> ⚠️ **公开仓不含测试套件与开发工具链**（它们属开发资产，不随发布版发布）。提交代码时请在 PR 里
> 说明你的自测方式（建议按上面的「从源码运行」在本地 PostgreSQL 上起服务实测，并附操作步骤）。

---

## 接受捐助

如果这个项目帮到了你，欢迎请作者喝杯咖啡，金额随意，纯属自愿。

想捐助的，可以通过 [GitHub Issues](https://github.com/putaomeiyoupi/sunshinerose/issues) 联系作者获取收款方式。捐助不是买服务，不附带任何承诺，也不影响项目的开源许可。

---

## 许可证

**AGPL-3.0 —— 单一许可证，免费开源**：

在 GNU Affero General Public License v3 条款下免费使用、修改、再分发（含个人与商业用途）。
注意 AGPL-3.0 是强 copyleft —— 若通过 SaaS / 云服务形式向他人提供本软件功能，
必须按 AGPL-3.0 向用户提供相应的完整源代码。

本软件**不提供**商业授权，也不存在任何形式的收费授权（不接受"付费换取免除 copyleft 义务"的安排）。

第三方组件声明见 [`NOTICE.md`](NOTICE.md)。
