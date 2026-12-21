# sunshinerose（项目助手）项目总览与文档导航

> 本文档是**顶层导航**：从「这是什么」到「怎么跑起来、怎么用、怎么部署」。
> **原则：只索引、不重复** —— 各文档的详细内容以链接为准。

---

## 0. 项目一句话

**sunshinerose（项目助手）** 是面向**系统集成商**的合同、物资、仓库、调试与资料管理平台。

- **后端**：FastAPI + SQLAlchemy 2.0 async + PostgreSQL + Alembic，JWT 鉴权
  （去角色化 —— 权限码存于 `users.permissions`，前端按 `GET /permissions` 动态渲染）
- **前端**：纯静态 SPA（`frontend/index.html` + `frontend/js/*.js`，**零构建**，模块化 37 个文件）
- **小程序**：`miniprogram/`（微信原生，复用同一套 REST API）
- **授权**：AGPL-3.0（单一许可证，免费开源；见 [`LICENSE`](../LICENSE)）
- **演示账号**：`admin` / `admin123`（生产环境请立即更换）

---

## 1. 文档导航

### 1.1 入门

| 文档 | 内容 |
|---|---|
| [`README.md`](../README.md) | 项目定位、架构总览、镜像与快速开始 |
| [`docs/USAGE.md`](USAGE.md) | **使用示例**：REST API 实战调用 + 业务全链路演练 |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | 贡献指南（环境搭建、开发流程、提交规范、PR 流程） |

### 1.2 部署

| 文档 | 适用场景 |
|---|---|
| [`docs/allinone-container-deploy.md`](allinone-container-deploy.md) | 单体镜像（内置 PostgreSQL），最快上手 |
| [`docs/app-container-deploy.md`](app-container-deploy.md) | 应用镜像 + 外部 PostgreSQL，分离部署 |
| [`部署到云指南.md`](../部署到云指南.md) | 云主机部署（反向代理 + 自动证书） |

### 1.3 变更与合规

| 文档 | 内容 |
|---|---|
| [`CHANGELOG.md`](../CHANGELOG.md) | 面向使用者的**功能与行为**变更记录 |
| [`NOTICE.md`](../NOTICE.md) | 第三方组件许可证与版权声明 |
| [`LICENSE`](../LICENSE) | GNU AGPL-3.0 全文 |

### 1.4 端侧

| 文档 | 内容 |
|---|---|
| [`miniprogram/README.md`](../miniprogram/README.md) | 微信小程序端功能与对接说明 |

---

## 2. 功能概览

门户登录后有 7 个入口：

| 模块 | 说明 |
|---|---|
| 合同管理 | 供货合同 / 采购合同及明细，下单、到货、移交、计价、收付款；供货下单联动采购下单、资金匹配、物资追溯、往来单位、打印模板与二维码、编号规则 |
| 调试管理 | 项目树 + 分类树台账、模板批量生成设备、逐项调试记录、多调试阶段、设备安装位置、装配与换装、统计报表、打印、节点级 ACL |
| 资料库 | 标签树 + 系统树双维目录、节点级标签 ACL、业务附件自动归档、文件浏览；上传后自动清洗（文本抽取 / 扫描件 OCR / 图片描述 / 切块 / 向量化）与全文 + 语义检索；外部 AI 工具可通过 MCP 知识库检索 |
| 仓库管理 | 多仓库存台账、出入库、调拨（发出→在途→接收）、客户退回 / 采购退货、盘点、组装拆解、仓库与库位设置；与合同到货/移交联动自动生成移动单 |
| 物资主数据 | 物料档案、启停、附件、Excel 导入导出、参考价；数量记账 / 一物一码两种模式；套装组成（BOM）与可配套数 |
| 实物码 | 一物一码台账（设备类物料过账建码）、扫码查询、标签打印/补打、采购→入库→出库→交付→调试全链路与装配段历史 |
| 用户管理 | 账号、权限码、权限模板、资源授权（合同 / 资料标签 / 调试节点）和审计查询 |

另有**微信小程序端**（`miniprogram/`，复用同一套 REST API）：看板、扫码定位单据、合同查看与下单/到货/移交/签收（可现场拍照留证）、物资追溯与查询、资料库浏览。

> 逐版本的功能与行为变更见 [`CHANGELOG.md`](../CHANGELOG.md)；接口字段细节以运行实例的 Swagger `/docs` 为准。

---

## 3. 推荐阅读顺序

1. [`README.md`](../README.md) —— 项目是什么、技术栈、怎么起
2. [`docs/USAGE.md`](USAGE.md) —— 接口怎么调、业务链路怎么走
3. [`docs/allinone-container-deploy.md`](allinone-container-deploy.md) 或
   [`docs/app-container-deploy.md`](app-container-deploy.md) —— 部署
4. [`CONTRIBUTING.md`](../CONTRIBUTING.md) —— 要改代码时读

---

## 4. 维护说明

- 本文档是**导航层**，不复制各文档细节；某功能的字段、方案、验收以原文档为准。
- 新增面向使用者的文档后，请同步更新 §1 对应表格。
