# sunshinerose（项目助手）微信小程序

与现有 FastAPI 后端（`../` 的 `app/`）配套的微信小程序，复用同一套 RESTful API 与 JWT 权限模型（去角色化：`users.permissions` 为权限码数组）。

## 功能范围（v1 · 核心浏览 + 高频写操作）

| 模块 | 内容 |
| --- | --- |
| 登录 | 用户名/密码 → `POST /auth/login`（OAuth2 密码模式）→ 存储 JWT → `GET /auth/me` 拉取权限 |
| 看板 | `GET /dashboard` 业务概览与金额统计（按合同级 read 权限过滤）；顶部「扫码定位」入口 |
| **扫码定位** | 扫纸质单据 / 标签二维码 → `GET /api/qr/resolve` 一次解析 → 直达对应单据并高亮；打印件二维码同时做 **HMAC 防伪验签**（`verified=false` 一律拦截不跳转） |
| 供货合同 | 列表/详情（物资明细、下单、到货、移交）+ **供货下单 / 供货到货 / 移交**（写）；到货与移交可**现场拍照留证** |
| 采购合同 | 列表/详情（物资明细、下单、到货、签收）+ **采购下单 / 采购到货 / 采购签收**（写）；到货与签收可**现场拍照留证** |
| 物资追溯 | 三级级联（合同类型 → 合同编号 → 物资明细）→ `GET /traceability/*` |
| 往来单位 | 客户 / 供应商（只读查看）；支持**一键拨号 / 复制号码** |
| 物资查询 | 按 名称 / 规格 / 品牌 **服务端搜索** + 触底分页；展示规格·品牌·单位·分类；行内展开物资附件（照片 / 图纸）并可预览 |
| 资料库 | 文件浏览（`owner_type=library` 桶）+ 业务归档（`/attachments/archive`）；关键字搜索、一级标签筛选、触底分页；图片预览、PDF/Office 用 `wx.openDocument`、文本降级显示前 2000 字 |
| 我的 | 当前用户、权限码展示、往来单位与资料库入口、退出登录 |

> 扫码解析的三种码形态（URL 码 / 纯单号 / 打印签名码 `合同号|单号|账号|时间|随机|HMAC`）
> 全部由后端识别，小程序只负责「扫 → 调一次 → 按 `kind` 跳转」，不在前端重复实现。
>
> 未纳入 v1（留 web 端）：供需/资金匹配、提交计价申请、合同级权限矩阵维护、明细导入/批量调整、用户与分类管理。需扩展时按现有 `utils/request.js` 的 `api.*` 直接加页面即可。

## 如何运行

1. 后端已在运行（标准 SOP：`uvicorn app.main:app --host 0.0.0.0 --port 8000`）。
2. 安装**微信开发者工具**，选择「导入项目」→ 目录指向本 `miniprogram/` 文件夹。
3. AppID 用 `project.config.json` 里已配置的值（**开源版为 `touristappid` 游客号**；正式发布请在
   微信公众平台申请自己的 AppID 后替换）。若只做本地试玩、当前账号无该 AppID 权限，可在导入时
   改用自己的测试号 —— 但那会改动**已跟踪**的 `project.config.json`，提交前记得还原。
4. 开发者工具 →「详情 → 本地设置」确认已勾选 **不校验合法域名、TLS 版本以及 HTTPS 证书**
   （`project.config.json` 的 `setting.urlCheck=false` 通常已默认关闭校验）。
5. 后端地址有两条途径，优先级从高到低（方案 C，2026-08-31）：
   - **登录页「服务器地址」输入框**：登录时写入本地 storage，随时可改、改完即时生效；
     点「恢复默认」清掉覆盖值。换机 / 换网络不必改代码。
   - `config.js` 的 `API_BASE_URL`：**兜底默认值**（开源版为 `http://127.0.0.1:8000`；开发版按
     本机网络自行设置）。本机同机调试建议在登录页填 `http://127.0.0.1:8000`；真机预览填电脑
     **局域网 IP**，例如 `http://192.168.1.100:8000`。
6. 编译预览，使用演示账号登录：`admin/admin123`（全权限）、`demo1`、`demo2`、`demo3`、`demo4`（账号名不代表岗位，权限见根 README 账号表）。
   ⚠️ 演示账号由 `config.js` 的 `DEMO_LOGIN_ENABLED` 控制，口令与后端 `app/seed.py` 一致；
   发布前必须处理（置于 `packOptions.ignore` 或构建期剔除 —— 仅把开关改 `false` **不能**从代码包里去掉字符串）。

## 真机 / 生产部署注意

- 微信要求 request 域名必须为 **HTTPS**，且需在
  **微信公众平台 → 开发管理 → 开发设置 → 服务器域名 → request 合法域名**
  中加入后端域名（如 `https://api.example.com`）。
- ⚠️ **`downloadFile` 合法域名要单独配置**（与 request 域名是两个列表）：资料库预览、
  现场照片查看都走 `wx.downloadFile`。只配 request 域名时表现为「列表能看，点开文件报
  `downloadFile:fail url not in domain list`」——这两个列表都要加同一个域名。
- 生产环境后端需开启 `ENVIRONMENT=production` 并设置 ≥32 位 `JWT_SECRET`（见后端 `app/main.py` 的启动自检）。
- 本小程序当前用「用户名/密码」登录以直接复用后端权限模型；如需「微信一键登录」，需在后端新增 `wx.login` code→用户 绑定端点（本项目后端已在 API 描述中预留小程序对接）。

## 目录结构

```
miniprogram/
├── app.js / app.json / app.wxss      # 全局配置、tabBar、样式
├── config.js                        # API 兜底地址 / 演示账号开关
├── project.config.json              # 开发者工具项目配置（含 AppID）
├── project.private.config.json      # 本机私有设置（已 gitignore，不入库）
├── sitemap.json
├── utils/
│   ├── request.js                   # wx.request 封装 + JWT + 统一错误
│   ├── auth.js                      # 登录态 / 权限判断 hasPerm / isSuper
│   ├── qr.js                        # 扫码定位 + 防伪验签（扫 → /api/qr/resolve → 跳转）
│   ├── files.js                     # 文件类型判定 + 带鉴权下载 + 预览/打开
│   ├── attachments.js               # 附件列表 / 上传 / 选图（含资料库两个数据源）
│   ├── scan-picker.js               # 相机扫码/OCR 候选确认（序列号录入）
│   └── format.js                    # 金额、日期、状态样式
└── pages/
    ├── login/        dashboard/
    ├── supply/  (list, detail)      # 供货合同
    ├── purchase/ (list, detail)     # 采购合同
    ├── trace/                       # 物资追溯
    ├── material/                    # 物资查询（从看板 / 我的进入）
    ├── parties/                     # 往来单位（从看板 / 我的进入）
    ├── library/                     # 资料库浏览（从看板 / 我的进入）
    └── profile/                     # 我的
```
