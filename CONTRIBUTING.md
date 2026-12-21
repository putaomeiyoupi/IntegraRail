# 贡献指南

谢谢你看这个项目。无论是报一个 bug、改一处文档、提一条建议，还是直接写代码，都欢迎。

本文说明：你可以怎么参与、项目怎么跑起来、改完怎么验证，以及提交 PR 的几点约定。

> 只想知道怎么部署和使用？看 [`README.md`](README.md)。
> 想先了解功能全貌？看 [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md)。
> 想看接口怎么调？看 [`docs/USAGE.md`](docs/USAGE.md)。

---

## 1. 参与方式

| 你想做的 | 从哪里开始 |
|---|---|
| 报告 bug / 提功能建议 | 在 [GitHub Issues](https://github.com/putaomeiyoupi/IntegraRail/issues) 开一条 |
| 改进文档、示例、错别字 | 直接提 PR，不需要搭整套开发环境 |
| 修 bug / 加功能 | 建议先开 Issue 说一下思路（涉及数据库、权限、金额、编号等功能请务必先开），再提 PR |

**报 bug 请尽量带上：**

- 复现步骤（点了哪里、输入了什么）
- 期望结果与实际结果（报错信息、截图或日志更好）
- 运行环境：部署方式（Docker 镜像 / 源码运行）、操作系统、Python 与 PostgreSQL 版本、项目版本（仓库根目录 `VERSION` 文件或镜像 tag）

一个 Issue 聚焦一个问题；功能建议请描述使用场景和想解决的问题，而不是直接给实现方案。

---

## 2. 准备开发环境

### 2.1 两条路

- **只想先看看实际效果 / 验证一个现象**：按 [`README.md`](README.md) 的「Docker 镜像部署」用 `allinone` 镜像起一套即可，不需要装 Python 和数据库。
- **要改代码**：按下面的「从源码运行」在本地起一套。

### 2.2 从源码运行

**环境要求**

| 依赖 | 说明 |
|---|---|
| Python | 3.13+（3.11 亦可） |
| PostgreSQL | 18，需要 `pgvector` 扩展（迁移会用到） |
| Node.js（可选） | 18+，只用来做前端 JS 语法检查 |

**步骤**

```bash
# 1) 克隆
git clone https://github.com/putaomeiyoupi/IntegraRail.git
cd IntegraRail

# 2) 虚拟环境与依赖
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux / macOS
pip install -r requirements.txt

# 3) 配置 .env（从模板复制，至少改这几项）
#    ENVIRONMENT=development
#    DATABASE_URL=postgresql+asyncpg://ssr:密码@127.0.0.1:5432/sunshinerose
#    JWT_SECRET=换成一串随机字符

# 4) 建表 + 演示账号（二选一）
python -m app.seed              # 建表 + 内置演示账号（幂等，可重复执行）
# python -m alembic upgrade head   # 只执行迁移、不创建演示账号

# 5) 启动
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

启动后：

- 控制台：<http://127.0.0.1:8000/>
- 演示账号：`admin / admin123`（仅限本地开发，别用在生产）
- 接口文档：<http://127.0.0.1:8000/docs>

**日常改动提示**

- 改了后端代码：重启 uvicorn 进程。
- 改了 `frontend/` 下的文件：前端是零构建的静态文件，刷新浏览器即可；如果还是旧效果，用 **Ctrl+Shift+R** 硬刷新。
- 前端改动后的语法自检：`node --check frontend/js/<文件>.js`。

---

## 3. 改代码前值得知道的约定

下面几条不是个人风格偏好，而是这块业务对数据一致性的要求。不确定时，先在 Issue 里问一下，能省掉返工。

| 范围 | 约定 |
|---|---|
| 数据库 | 表结构只通过 Alembic 迁移变更（`migrations/versions/`）；**只新增迁移、不改历史迁移**；新迁移要幂等（重复执行不报错）。 |
| 权限 | 权限码集中定义在 `app/permissions.py`，前端通过 `GET /permissions` 动态获取，不要在前端硬编码权限列表。 |
| 金额与数量 | 金额舍入统一走 `app/money.py`；分摊、合计不要在各处自行累加。 |
| 单号 | 按现有的编号规则生成（最小未用号 + 数据库行锁），不要绕过既有函数。 |
| 前端 | 零构建、不引入第三方库；`index.html` 中脚本的加载顺序就是依赖顺序。 |
| 新依赖 | 写进 `requirements.txt`，同时在 `NOTICE.md` 登记来源与许可证。 |
| 接口变更 | 尽量保持向后兼容；如确实不兼容，在 PR 里明确说明影响范围。 |

---

## 4. 改完怎么验证

公开仓库不包含自动化测试套件（测试属开发资产，不随发布版提供）。因此**每个 PR 请在描述里写清楚你是怎么验证的**，方便复核。

- **后端 / 接口改动**：在本地 PostgreSQL 上起服务，实际调用受影响的接口（正常路径和异常分支都走一遍）；PR 里写明「请求 / 输入 / 期望结果 / 实际结果」，贴响应片段或截图更好。
- **数据库改动**：确认 `python -m alembic upgrade head` 在**已有数据的库**上升级成功、在空库上从零建库成功，并且重复执行不报错。
- **前端改动**：用 `node --check` 检查改动过的 JS 文件，并说明在浏览器里实际点过哪些页面；PR 里提醒一句「部署后需硬刷新」。
- **文档改动**：本地预览一下渲染效果即可。

---

## 5. 提交与 PR

### 5.1 分支与提交

- 从最新 `main` 切功能分支：`feat/<描述>`、`fix/<描述>`、`docs/<描述>`；一次 PR 只做一件事，便于审查和回滚。
- 提交信息用「类型: 摘要」开头：

| 类型 | 用途 |
|---|---|
| `feat` | 新功能（可在括号里注明范围，如 `feat(ui): ...`） |
| `fix` | 缺陷修复 |
| `docs` | 文档 |
| `test` | 测试（如涉及） |
| `chore` | 依赖、配置等杂项 |

示例：

```
fix: 修复单号分配在并发下的重复问题
feat(ui): 供货合同明细新增数量调整审计弹窗
docs: 补充仓库调拨的接口说明
```

### 5.2 贡献者协议（DCO）

本项目采用 **DCO（Developer Certificate of Origin 1.1）**，不需要另签 CLA，也不需要到任何网站注册。

每个提交在提交信息末尾带一行：

```
Signed-off-by: 你的名字 <你的邮箱>
```

即表示你确认有权按本项目的 AGPL-3.0 许可提交这份贡献（条款见 <https://developercertificate.org/>）。

最简单的做法是提交时加上 `-s`：

```bash
git commit -s -m "fix: 修复某处越界判断"
```

它会自动追加 `Signed-off-by: <git config user.name> <git config user.email>`，请先确认这两项是你的真实信息。

如果已经提交但忘了签名，可以补上：

```bash
git rebase --signoff <分支起点>
git push --force-with-lease
```

CI 会校验 PR 内每个提交是否带有这一行；缺少时会失败，并提示修复命令。

### 5.3 PR 描述

建议包含三部分：

1. **改了什么**（关联的 Issue 编号）
2. **为什么**（解决了什么问题）
3. **怎么验证的**（按第 4 节写）

标题带上提交类型前缀（如 `fix: ...`）。

> 不需要修改 `CHANGELOG.md` —— 发布记录由维护者在发版时统一整理，避免冲突。

### 5.4 CI 与合并

提 PR 后会自动运行：

- **DCO 签名校验**
- **Docker 镜像构建验证**（PR 只验证能否构建成功，不推送镜像）

合并前维护者会看：改动是否保持向后兼容、数据库迁移是否幂等、是否遵守第 3 节的约定、PR 里的验证步骤是否可复现。CI 通过且审查无异议后合并。

---

## 6. 行为准则

- 友善、专业地交流，讨论问题本身，不针对个人。
- 尊重不同的经验水平；提问和回答都请尽量给出上下文。
- **安全漏洞请不要公开开 Issue**，而是通过维护者的 GitHub 主页联系方式私下报告，给修复留出时间。

---

## 7. 相关链接

| 文档 | 用途 |
|---|---|
| [`README.md`](README.md) | 部署与使用（Docker 镜像 / 源码运行 / 配置） |
| [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md) | 项目总览：功能现状与路线 |
| [`docs/USAGE.md`](docs/USAGE.md) | 接口使用示例（curl 全链路演练） |
| [`CHANGELOG.md`](CHANGELOG.md) | 版本变更记录 |
| [`LICENSE`](LICENSE) · [`NOTICE.md`](NOTICE.md) | 开源许可与第三方组件声明 |
