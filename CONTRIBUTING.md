# 贡献指南（Contributing Guide）

感谢你关注 **sunshinerose（项目助手）**。本指南说明如何参与本项目：环境准备、分支与提交规范、自测要求与 PR 流程。

> 📄 **本文件是公开发布版的贡献指南**。本项目**只发布可用于生产部署的内容** ——
> 测试套件、开发工具链与内部开发记录**不在公开仓内**，因此本指南不含「跑测试」的章节，
> 改为**自测说明**的要求（见 §5）。
>
> **相关文档**：项目整体情况见 [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md)，
> 接口与使用示例见 [`docs/USAGE.md`](docs/USAGE.md)，部署见 [`README.md`](README.md)。

---

## 1. 项目概况（30 秒）

- **技术栈**：FastAPI + SQLAlchemy 2.0 async + PostgreSQL + Alembic + JWT
- **前端**：纯静态 SPA（`frontend/index.html` + `frontend/js/*.js`，**零构建**，无第三方库）
- **小程序**：`miniprogram/`（微信原生，复用同一套 REST API）
- **授权**：AGPL-3.0（单一许可证，详见 [`LICENSE`](LICENSE)）

---

## 2. 环境准备

| 依赖 | 版本 | 说明 |
|------|------|------|
| Python | 3.13+（3.11 亦可） | 用到了 pydantic 2 的 `field_validator` / `Literal` 语法 |
| PostgreSQL | 14+（CI/镜像用 18） | **仅支持 PG**，不支持 SQLite（迁移幂等补列、行级锁均为 PG 语义） |
| 一个含 `pgvector` 扩展的 PG 实例 | — | 迁移链里会 `CREATE EXTENSION vector`（镜像用 `pgvector/pgvector:pg18`） |
| Node.js（可选） | 18+ | 仅用于前端 JS 语法自检 `node --check frontend/js/<file>.js` |

启动步骤：

```bash
# 1) 克隆 + 建虚拟环境
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux/macOS
pip install -r requirements.txt

# 2) 配置 .env（至少这两项）
#   DATABASE_URL=postgresql+asyncpg://user:password@127.0.0.1:5432/sunshinerose
#   JWT_SECRET=请改成随机串

# 3) 建库（二选一）
python -m alembic upgrade head  # 只建/升级表结构
python -m app.seed              # 建表 + 内置演示账号与权限模板（幂等）

# 4) 启动
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 打开 http://127.0.0.1:8000/ 即控制台；/docs 是 Swagger
```

---

## 3. 开发流程

### 3.1 分支策略

- 从最新主分支切出功能分支（**公开仓是 `main`**）；分支名建议 `feat/xxx`、`fix/xxx`；
- 一次 PR 只做一件事，便于 review 与回滚。

### 3.2 改数据库：**走 Alembic 迁移，不要手改库结构**

- 迁移目录 `migrations/versions/`；`alembic` 是 schema 的唯一真源；
- **只新增迁移，不改历史迁移**；新迁移必须**幂等**（重复执行不报错）；
- 改模型后自测时务必确认迁移链能从零跑到头：`python -m alembic upgrade head`。

### 3.3 新增第三方依赖

- 生产依赖写 `requirements.txt`，并**同时**在 `NOTICE.md` 登记（许可证与来源）—— 两者要一致；
- 前端**不引入**第三方库（保持零构建、无打包工具）。

### 3.4 容易踩的同步点

- 权限码目录（`app/permissions.py` 的 `_CATALOG`）是权限码的**唯一真源**：新增/删除权限码要同步
  前端读取路径与存量数据的回填迁移（前端一律走 `GET /permissions` 动态取，**禁硬编码**）。
- ORM 模型的 `app/models/__init__.py` 必须显式 import 全部子模块，否则运行期才报错。

---

## 4. 提交规范（Commit Convention）

### 4.1 提交类型（Type）

| 类型 | 用途 |
|------|------|
| `feat(db)` / `feat(ui)` | 新功能（后端 / 前端） |
| `fix` | 缺陷修复 |
| `docs` | 文档（README、docs/、CHANGELOG） |
| `chore` | 构建、依赖、配置等杂项 |

示例：

```
fix: 修复单号分配 TOCTOU 竞态（PG 行锁串行化）
feat(ui): 供货合同明细新增数量调整审计弹窗
docs: 更新 CHANGELOG（2026-09-08）
```

### 4.2 提交前自检（必做）

1. `git add` 用**精确路径**，不 `git add .`；
2. 改过任何 `frontend/js/*.js` → `node --check frontend/js/<file>.js`；
3. 改过后端 → 按 §5 在本地实测（含数据库迁移）；
4. **`CHANGELOG.md` 已更新**；
5. 敏感信息检查：`.env`、上传文件、日志不得入库。

### 4.3 提交纪律

- **不要随意切换分支**；切分支后必须 `git status` 回读校验，发现无关文件缺失立即恢复；
- **删除文件类操作同样谨慎**，删前先提交重要改动，删后回读校验；
- **推送规则**：除非维护者明确要求，否则**不要主动 push**；推送后以 `git ls-remote` 校验远端引用。

---

## 5. 自测要求（公开仓不含测试套件）

🔴 **公开仓里没有测试套件**（测试属开发资产，不随发布版发布）。因此**每个 PR 都必须自己说明怎么验的**：

- **后端改动**：在本地 PostgreSQL 上按 §2 起服务，实测受影响的接口（含异常分支）；
  PR 描述里写清「命令 / 输入 / 期望 / 实际」，截图或响应片段更佳。
- **数据库改动**：必须演示 `python -m alembic upgrade head` 从**已有库**升级成功，
  以及新库从零建库成功；迁移需幂等（可重复执行）。
- **前端改动**：`node --check` 全部改动文件；并说明在浏览器里点过的路径；
  改动前端后请在 PR 里提示维护者「部署后需硬刷新（Ctrl+Shift+R）」。
- **不要**提交「我看代码应该没问题」这类无自测的 PR。

> 💡 若你的改动确实需要自动化验证，可在 PR 描述中说明**你会如何验证**，维护者会在合并前自行复验。

---

## 6. PR 流程

1. 从最新主分支切出功能分支（公开仓是 `main`）；
2. 开发 + 按 §5 自测，并在 PR 描述中给出复现/验证步骤；
3. **提交必须带 `Signed-off-by`**（见下方「贡献者协议」）—— 提交时用 `git commit -s` 即可；
4. 更新 `CHANGELOG.md`（格式见 §4.2）；
5. 推送分支，创建 PR（标题用提交规范类型前缀）；
6. CI 通过 + 维护者 review 通过后合并。

### 贡献者协议（DCO）

本项目采用 **DCO（Developer Certificate of Origin 1.1）**，**不需要**签署单独的 CLA、
也不需要在任何网站注册：

- 每个提交的**信息里带一行** `Signed-off-by: 你的名字 <你的邮箱>`，即表示你声明自己有权按本项目的
  AGPL-3.0 许可提交这份贡献（条款全文见 <https://developercertificate.org/>）。
- 加签名最简单的方式是提交时带上 `-s`：

  ```bash
  git commit -s -m "fix(api): 修正某处越界"
  ```

  它会在提交信息末尾自动追加 `Signed-off-by: <git config user.name> <git config user.email>`
  ⇒ 请先确认 `git config user.name` / `user.email` 是真实信息。

- 已经提交但忘了签名，可以整段补上后强推：

  ```bash
  git rebase --signoff <分支起点>
  git push --force-with-lease
  ```

- **CI 会校验**（`.github/workflows/dco.yml`）：PR 内任一提交缺少该行即失败，并在任务摘要里
  给出修复命令。⚠️ 校验**只在 PR 上运行**，直接推送到主分支的提交不受影响。

### PR 审查要点（维护者）

- 是否漏了 `CHANGELOG.md` 更新？
- 是否动到权限码目录 / ORM 模型导出而未同步（§3.4）？
- 新依赖是否写进 `requirements.txt` **并**在 `NOTICE.md` 登记（§3.3）？
- 金额 / 编号 / 事务锁 / ACL 相关改动是否遵守既有铁律？
- 前端改动是否保持零构建、无第三方库混入？
- PR 描述里的自测步骤是否可复现（§5）？

---

## 7. 代码风格要点

编码约定速查（每条规则背后都是真实事故）：

| 领域 | 要点 |
|------|------|
| 后端 | 金额统一 `r2`/`r4` 舍入（`app/money.py`）；分摊守恒（`app/rounding.py`）；展示层**勿自行累加**合同总额 |
| 编号 | 冻结契约 `f"{prefix}-{n:03d}"`；最小未用号 + 回收；PG 行锁串行化；`peek_next_no` 永远不得加锁 |
| 事务 | 先取行锁再分摊回写再 commit（中途 commit 会提前放行锁致并发超额） |
| 权限 | 去角色化：权限码存 `users.permissions`（JSONB 数组）；字典经 `GET /permissions` 动态下发，前端零硬编码 |
| 前端 | 零构建；模块加载顺序即依赖顺序（`index.html` 中固定）；样式走 CSS 变量（`--xxx`）与工具类，避免内联样式 |
| 安全 | 所有写接口需 `Authorization: Bearer <token>`；上传文件下载需登录 + 归属校验（防 IDOR） |
| 打印 | 打印属**套打**（底图 + 百分比绝对定位）；改动打印相关代码前先读 `docs/PROJECT_OVERVIEW.md` 的相关说明 |

---

## 8. 文档规范

- 新增设计 / 规划文档后，同步更新 `docs/PROJECT_OVERVIEW.md` 的索引；
- 用户面向的改动建议同时更新 `README.md` 对应章节。

---

## 9. 行为准则

本项目无独立 CODE_OF_CONDUCT 文件，遵循通用开源社区准则：

- 友好、专业地交流；讨论代码而非人身；
- 报告 bug 时给出：复现步骤、期望行为、实际行为、环境（OS / Python / PG 版本）；
- 安全漏洞请**私下**联系维护者（勿公开披露）。

---

## 10. 相关链接

| 文档 | 用途 |
|------|------|
| [`README.md`](README.md) | 部署与使用（Docker / 源码运行 / 配置） |
| [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md) | 顶层导航（功能 / 路径 / 路线 / 规划） |
| [`docs/USAGE.md`](docs/USAGE.md) | 使用示例（API 调用 + 业务全链路） |
| [`CHANGELOG.md`](CHANGELOG.md) | 变更历史 |
| [`LICENSE`](LICENSE) · [`NOTICE.md`](NOTICE.md) | 许可与第三方组件声明 |
