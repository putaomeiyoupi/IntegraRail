# sunshinerose（项目助手）项目总览与文档导航

> 本文档是**顶层导航**：从「这是什么」到「怎么跑起来、怎么用、怎么部署」。
> **原则：只索引、不重复** —— 各文档的详细内容以链接为准。

---

## 0. 项目一句话

**sunshinerose（项目助手）** 是面向**系统集成商**的**合同 + 物料管理平台**。

- **后端**：FastAPI + SQLAlchemy 2.0 async + PostgreSQL + Alembic，JWT 鉴权
  （去角色化 —— 权限码存于 `users.permissions`，前端按 `GET /permissions` 动态渲染）
- **前端**：纯静态 SPA（`frontend/index.html` + `frontend/js/*.js`，**零构建**，模块化 23 个文件）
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

### 1.3 图表

| 文档 | 内容 |
|---|---|
| [`docs/er-diagram.svg`](er-diagram.svg) | 实体关系图 |
| [`docs/class-diagram.mermaid`](class-diagram.mermaid) · [`docs/sequence-diagram.mermaid`](sequence-diagram.mermaid) | 类图 / 时序图（Mermaid） |
| [`docs/code_map.html`](code_map.html) | 代码结构图（用浏览器打开） |

### 1.4 变更与合规

| 文档 | 内容 |
|---|---|
| [`CHANGELOG.md`](../CHANGELOG.md) | 面向使用者的**功能与行为**变更记录 |
| [`NOTICE.md`](../NOTICE.md) | 第三方组件许可证与版权声明 |
| [`LICENSE`](../LICENSE) | GNU AGPL-3.0 全文 |

### 1.5 端侧

| 文档 | 内容 |
|---|---|
| [`miniprogram/README.md`](../miniprogram/README.md) | 微信小程序端功能与对接说明 |

---

## 2. 功能概览

| 板块 | 说明 |
|---|---|
| 合同管理 | 供货合同 / 采购合同 + 明细；编号自动生成（`<前缀>-<三位序号>`，删除后回收） |
| 物料与主数据 | 物资、客户、供应商；分类树按合同隔离维护（容量 6 级） |
| 供需匹配与下单 | 供货下单联动采购下单、供需匹配、资金匹配与计价申请 |
| 资料库 | 标签树 + 业务附件归档 + 标签级权限 + 全文检索 |
| 调试管理 | 项目树 + 项目分类树 + 设备模板批量生成 + 逐项调试台账 |
| 用户与权限 | 去角色化权限码 + 权限模板；合同级多维 ACL（授权 / 拒绝 / 审计） |
| 打印与追溯 | 打印模板与版式编辑、二维码追溯 |
| 微信小程序 | 核心浏览 + 高频写操作（复用同一套 REST API） |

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
