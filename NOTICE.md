# 第三方许可证与版权声明（Third-Party Notices）

本项目（sunshinerose / 项目助手）是面向系统集成商的合同、物资、仓库、调试与资料管理平台。

## 项目许可证声明

以 GNU Affero General Public License version 3（AGPL-3.0）**单一许可证**发布（完整许可证全文见 [`LICENSE`](LICENSE)）：

- 任何人都可以免费使用、修改、再分发本软件，包括个人与商业用途；
- AGPL-3.0 是强 copyleft 许可证——若你通过网络（例如以 SaaS / 云服务形式）向他人提供本软件的功能，你必须按照 AGPL-3.0 向这些用户提供相应的完整源代码；
- 本软件**不提供**独立的商业授权，也不存在任何形式的收费授权。

下列第三方组件以各自许可证随本软件**聚合分发**（aggregation），版权归各自所有者；
分发本软件时须保留本文件，且不得更改各组件的原有许可证。

## 运行时与系统组件（非 Python 包）
| 组件 | 许可证 | 商业使用 |
|------|--------|----------|
| PostgreSQL 18 及扩展 **pg_trgm** / **pgvector** | PostgreSQL License（BSD 类） | ✅ 免费，无需付费 |
| Caddy（可选反向代理） | Apache-2.0 | ✅ 免费 |
| 基础容器镜像 **Debian 12 (bookworm)**（`python:3.13-slim-bookworm`） | 各组件分别为 MIT / BSD / GPL / LGPL 等（Debian 系**聚合分发**） | ✅ 免费 |
| `libgl1` / `libglib2.0-0`（**opencv 运行所需**，见 `Dockerfile` / `Dockerfile.app`） | `libgl1` = MIT 类（Mesa）；`libglib2.0-0` = **LGPL-2.1+** | ✅ 免费（LGPL 作为**动态链接的系统库**使用，对上层代码不产生 copyleft 传染） |
| Docker Engine / OCI 镜像规范 | Apache-2.0 | ✅ 免费（Docker Desktop GUI 另有商业门槛，与镜像分发无关） |

> ⚠️ **两处口径澄清（2026-09-17 核查修正）**
> 1. **基础镜像是 Debian 12（bookworm），不是 Alpine** —— 本表此前误写为 Alpine 系笔误；
>    实际两套 Dockerfile 均为 `FROM python:3.13-slim-bookworm`。Debian 镜像内含数百个
>    独立版权组件，其许可证随镜像分发（Debian 系按聚合分发处理）。
> 2. **系统层存在一个 LGPL，与「Python 依赖零 LGPL」不矛盾** —— 二者是**不同层**：
>    `pip-licenses` 扫的是 Python 包（实测零 GPL/LGPL/专有）；而 `libglib2.0-0` 是
>    **Debian 系统包**，作为 opencv 的动态链接依赖使用，不构成对上层代码的 copyleft 传染。

> 说明：PostgreSQL 官方承诺永久免费（含商业使用），本项目不因其商业收费而向
> PostgreSQL 支付任何授权费。若改用 Oracle / SQL Server / DB2 等商业数据库，
> 则需另行购买其数据库授权。

## 随 Python wheel 分发的原生库（`pip-licenses` 看不到）

下表是**第二层**许可 —— 上游把预编译好的原生库直接打进 wheel，随 `pip install` 一起落到
`site-packages`。它们**不会出现**在下方 Python 依赖表里：那张表的数据源（各包
`dist-info/METADATA` 的 `License` 字段）只描述**包自身**，不描述它内嵌的第三方库。

| 承载包 | 内嵌原生库（实测文件名） | 许可证 | 本项目用法 / 边界 |
|--------|--------------------------|--------|-------------------|
| `pillow-heif` | `libheif-*.dll` / `libde265-*.dll` / `libx265-*.dll`；MinGW-w64 运行时 `libgcc_s_seh-1.dll` / `libstdc++-6.dll` / `libwinpthread-1.dll` | libheif **LGPLv3**；libde265 **LGPLv3**；x265 **GPL-2.0-or-later**；MinGW 运行时 GPL-3.0-with-GCC-exception（libgcc / libstdc++）、MIT 与 BSD（libwinpthread） | HEIC / HEIF / AVIF **解码**。⚠️ 上游把该 wheel 整体标为 GPLv2（`licenses/LICENSES_bundled.txt` 原文：*License for "pillow-heif" binary wheels: GPLv2, due to base library licenses*）；其中 x265 是 HEVC **编码器**，不在本项目调用路径上 |
| `rawpy` | `raw_r.dll`（LibRaw）；`vcomp140.dll` | LibRaw **LGPL-2.1**（或 CDDL-1.0，上游双许可二选一）；`vcomp140.dll` = MSVC OpenMP 运行时（微软可再分发组件） | 相机 RAW **只存档、不抽取** |
| `pypdfium2` | `pdfium.dll` | **BSD-3-Clause**（另含 Apache-2.0 与 CC-BY-4.0 数据，见其 `licenses/LICENSES/`） | 扫描件 PDF 渲染后再 OCR |
| `pyarrow` | `msvcp140*.dll` | 微软可再发行组件（MSVC C++ 运行时） | **仅评测脚本使用**（开发依赖） |
| `cffi` | `_cffi_backend*.pyd` | MIT | `cryptography` / `bcrypt` 的底层绑定 |

> ⚠️ **口径澄清（2026-09-25 补）**：本表**不可**与下方 Python 依赖表叠加成「全栈零 GPL」。
> `pip-licenses` 读的是「包自称的许可」，内嵌原生库必须**另看** `dist-info/licenses/` 与包内
> `*.dll`（`pip-licenses` 永远看不到它们）。这与「系统层 `libglib2.0-0` 是 LGPL、而 Python 包层
> 无 LGPL」属于**同一类分层问题**。
> 这些库均为**上游预编译、未作任何修改、以独立动态库形式随 wheel 分发**（聚合分发），
> 本项目不改写其代码、不静态链接、不从代码层调用其符号。
>
> **许可兼容性核查（2026-09-25）**：本表里唯一的强 copyleft 组件是 x265，逐项核对结论 ——
>
> - 🔴 **x265 是 `GPL-2.0-or-later`（GPLv2+），不是 `GPL-2.0-only`**。依据：上游源码头部为
>   "either version 2 of the License, **or (at your option) any later version**"；Debian 的
>   `debian/copyright`（x265 4.1-2）标 `GPL-2+`。⚠️ 上游 `pillow-heif` 的
>   `licenses/LICENSES_bundled.txt` 把它**简写**为 "GPLv2"（未标 or-later）—— **以源码声明为准**。
> - ⇒ **与本项目的 AGPL-3.0 兼容**：GPLv2+ 可选择按 GPLv3 使用，而 GPLv3 与 AGPLv3 允许
>   「把两者发布的独立模块合并到同一项目」（FSF 对 AGPL 的说明）。**本项目无需为此调整许可证，
>   也无需剔除该库。**
> - 其余组件：libheif / libde265 为 **LGPLv3**（可按 GPLv3 使用）；LibRaw 为
>   **LGPL-2.1 或 CDDL-1.0 二选一**（此处走 LGPL-2.1 分支，因 CDDL 与 GPL 系不兼容）；
>   pdfium 为 **BSD-3-Clause**；MSVC / MinGW 运行时为可再分发组件或带 GCC 例外条款。
> - 📌 **分水岭判据（留给后人）**：若哪天 x265 变成 `GPL-2.0-only`（或换用 v2-only 的替代品），
>   AGPL-3.0 **无法**容纳它（AGPLv3 与 GPLv2-only 不兼容），届时只有两条路 ——
>   ① 剔除该组件（本项目的 HEIC 路径**只解码**，而 x265 是**编码器**，剔除后功能不受影响）；
>   ② 把项目许可换成 `GPL-2.0-or-later`（代价：失去 AGPL 第 13 节的网络服务条款）。
>   **当前不触发，无需动作。**
>
> 取证方式：`ls .venv/Lib/site-packages/*.dll` ＋ 各包 `dist-info/licenses/`。

## 前端第三方库（vendored，随仓库分发）

> 登记真源 = `demo_scene3d/VENDOR.json`（含逐文件 SHA256）；校验 = `python demo_scene3d/verify_vendor.py`。
> ⚠️ 本仓前端主体 `frontend/` 是**零构建纯手写**（无 npm / 无打包器），**不含任何第三方库**；
> 下表仅适用于 `demo_scene3d/`（3D 场景 demo，**独立应用、独立端口**，不并入门户单页）。

| 组件 | 版本 | 许可证 | 与 AGPL-3.0 兼容性 | 用途 / 边界 |
|------|------|--------|------------------|-------------|
| **Three.js**（`vendor/three/`，18 个文件 / 2,429,642 字节） | `0.186.1`（r186） | **MIT**（SPDX `MIT`，原文随库保留于 `vendor/three/LICENSE`） | ✅ **兼容** —— MIT 可并入 AGPL 项目，无 copyleft 冲突 | 3D 渲染引擎 + addons（`OrbitControls` / `TransformControls` / `GLTFLoader` / `EffectComposer` 等）。<br>来源 = npm 官方 tarball `three-0.186.1.tgz`（`gitHead 9b4a2ac`）。<br>🔴 **逐文件与上游比对 SHA256，18/18 完全一致 ⇒ 未作任何本地修改**（`modified: false`）。 |

**为什么必须 vendored（而非 CDN）**：Three.js r186 **不再提供 UMD 构建**（min 包已从 r186 移除，
官方要求「让你的打包器处理压缩」），且 addons 内部一律使用裸模块名（`from 'three'`）。
本仓零构建、无打包器 ⇒ 只能把 ESM 源码入库并用 `<script type="importmap">` 映射
（实测：`three.module.js` 内部只有 `from './three.core.js'` 这一条相对路径，故 `three.core.js`
自身不需 importmap；但 addons 全是裸模块名 ⇒ **两条映射缺一不可**）。
若改为 CDN 引用，则每次访问都要联网取第三方代码，与 AGPL 项目的可审计性相悖。

### 项目自有的 3D 资产（`demo_scene3d/assets/`）

| 文件 | 大小 | 许可证 | 说明 |
|------|------|--------|------|
| `probe_unit.glb` | 1,408 字节 | **AGPL-3.0**（本项目自有） | 占位设备模型，**由 `demo_scene3d/make_probe_glb.py` 程序化生成**，许可随本项目，无第三方许可问题 |

> 该文件是**本项目代码的产物**，不聚合任何外部资产。生成脚本与产物指纹登记在
> `demo_scene3d/VENDOR.json`（`assets[]`），校验命令 `python demo_scene3d/verify_vendor.py`。

### ✅ 已移除：`Duck.glb`（曾用占位模型，**已不再随本仓库分发**）

> 记录此条是为**留痕**：该文件曾入库，因许可原因已移除。**当前分发包中不含它。**

| 项 | 值 |
|---|---|
| 原文件 | `demo_scene3d/assets/Duck.glb`（120,484 字节） |
| 原 SHA256 | `65bf938f54d6073e619e76e007820bbf980cdc3dc0daec0d94830ffc4ae54ab5` |
| 原来源 | `KhronosGroup/glTF-Sample-Models` → `2.0/Duck/glTF-Binary/Duck.glb`（与上游同一文件） |
| 原许可 | **SCEA Shared Source License 1.0** |
| 原版权 | Copyright 2006 **Sony Computer Entertainment Inc.** |
| 是否 OSI 认可自由许可 | 🔴 **否** |
| 移除日期 | 2026-10-05 |
| 移除原因 | 🔴 与 AGPL-3.0 的兼容性未经法律确认 ⇒ 不随本仓库分发 |
| 替代物 | `assets/probe_unit.glb`（本项目自制，AGPL-3.0） |

⚠️ **留此记录的原因（勿当遗留问题）**：

1. **它不是 three.js 自带资产** —— 实测 `three@0.186.1` 的 npm tarball 里 `package/examples/`
   **只有 `jsm`**，不含任何模型文件 ⇒ Duck 是**外部引入**的第三方资产。
2. **模型自身未声明许可** —— 实测 glTF 的 `asset.copyright` 为 `null`；许可事实来自
   Khronos 仓库内 `2.0/Duck/README.md` 的 License Information 段（Sony / SCEA SSL 1.0）。
3. **常见误解**：「three.js 官网示例里的模型 = three.js 的一部分 = MIT」是**错的** ——
   three 只发布代码（MIT），示例模型各有各的许可。

### 发布闸门现状

✅ `demo_scene3d/verify_vendor.py` 当前 **8/8 通过、退出码 0**（Duck 移除后闸门已消解）。
该脚本会在以下情况**重新报红挡发布**：资产指纹与登记不符、磁盘存在未登记文件、
或新登记的资产带非 OSI 认可许可（`agpl_compatibility: "UNRESOLVED"`）。

## 字体（仅用于**生成**素材；仓库不分发字体文件）

| 字体 | 许可证 | 用途 / 分发边界 |
|------|--------|----------------|
| **Noto Sans SC**（Google Noto） | **SIL OFL-1.1** | 用于生成 `frontend/samples/*.png`（模板编辑页的「示例底图」）与旧扫描件造数样张。✅ 免费（含商用）；OFL 允许嵌入与再分发 —— 但**本仓库不含字体文件**（17.7 MB 未入库），生成器在开发环境按需取用 |
| **Noto Serif SC**（Google Noto） | **SIL OFL-1.1** | 衬线备选（当前无产出依赖，解析器已支持） |

> 🔴 **2026-09-25 更换（许可隐患修正）**：上述示例底图原先由 **微软雅黑**（Windows 自带、
> **商业授权**）渲染 —— 字体许可是否延伸到位图输出存在分歧，而位图**随本软件分发**
> （走 `/ui/samples/`），对以 AGPL-3.0 发布的项目属不必要的争议成本 ⇒ 已改用 **OFL-1.1** 的
> Noto Sans SC 重新生成（**同一生成器可复现**，版式按原图逐项测量保持等价）。
> 字体解析统一按**文件名模式**跨发行版搜索自由字体、**从源头排除**商业字体
> （`msyh` / `simhei` / `simsun` / `ST*` 等）；该排除清单的**唯一真源**是
> `scripts/ofl_fonts.py` 的 `DENY_RE`（示例底图生成器亦复用它）。

## 随包内置的 OCR 模型权重（`rapidocr`）

| 模型文件 | 大小 | 用途 | 来源 / 许可证 |
|----------|------|------|---------------|
| `PP-OCRv6_det_small.onnx` | 9.9 MB | 文本检测 | PaddleOCR **PP-OCRv6**（Apache-2.0），由 RapidAI 转换为 ONNX |
| `PP-OCRv6_rec_small.onnx` | 21.2 MB | 文字识别 | 同上 |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | 0.6 MB | 文字方向分类 | PaddleOCR（Apache-2.0） |

> 说明：这三个模型**随 `rapidocr` wheel 内置**（`site-packages/rapidocr/models/`，合计约 31.7 MB），
> 运行时**不联网下载**，故 Docker 构建无需额外下载步骤；镜像体积中已含这部分。
> ⚠️ `rapidocr` 的 `dist-info` **不含任何许可文件**（连其自身的 Apache-2.0 文本也没有），
> 此处按其包元数据（`License-Expression: Apache-2.0`）与上游 PaddleOCR 的 Apache-2.0 一并登记。

## 随包内置的版面模型权重（`rapid-layout`）

| 模型文件 | 大小 | 用途 | 来源 / 许可证 |
|----------|------|------|---------------|
| `layout_cdla.onnx` | 6.9 MB | 版面区域检测（text/title/table/figure…10 类） | PaddleOCR **PP-DocLayout**（Apache-2.0），由 RapidAI 转换为 ONNX |

> 说明：随 `rapid-layout` wheel 内置（`site-packages/rapid_layout/models/`），运行时**不联网**。
> 由 `layout.regions` 开关控制（**缺省关**）；关闭时该模型不被加载。

## 随包内置的表格结构模型权重（`rapid-table`）

| 模型文件 | 大小 | 用途 | 来源 / 许可证 |
|----------|------|------|---------------|
| `slanet-plus.onnx` | 7.4 MB | 表格结构（单元格与合并关系） | PaddleOCR **SLANet-plus**（Apache-2.0），由 RapidAI 转换为 ONNX |

> 随 `rapid-table` wheel 内置（`site-packages/rapid_table/models/`），运行时**不联网**。
> 由 `table.candidate` 控制（缺省 `b` = 不启用）。
> 口径依据：PaddleOCR 官方声明其模型（含 PP-OCRv6）以 Apache-2.0 提供（2026-09-25 核查）。

## Python 依赖（由 pip-licenses 自动生成）

| Name                      | Version    | License                                            |
|---------------------------|------------|----------------------------------------------------|
| alembic                   | 1.20.1     | MIT                                                |
| annotated-doc             | 0.0.7      | MIT                                                |
| annotated-types           | 0.8.0      | MIT                                                |
| anyio                     | 4.16.0     | MIT                                                |
| ast_serialize             | 0.13.1     | MIT                                                |
| asyncpg                   | 0.32.0     | Apache-2.0                                         |
| attrs                     | 26.1.0     | MIT                                                |
| bcrypt                    | 5.1.0      | Apache-2.0                                         |
| boto3                     | 1.44.21    | Apache-2.0                                         |
| botocore                  | 1.44.21    | Apache-2.0                                         |
| certifi                   | 2026.11.20 | MPL-2.0; Mozilla Public License 2.0 (MPL 2.0)      |
| cffi                      | 2.1.1      | MIT-0                                              |
| charset-normalizer        | 3.5.3      | MIT                                                |
| click                     | 8.5.1      | BSD-3-Clause                                       |
| colorama                  | 0.4.6      | BSD License                                        |
| colorlog                  | 6.12.0     | MIT License                                        |
| cryptography              | 51.0.1     | Apache-2.0 OR BSD-3-Clause                         |
| dnspython                 | 2.9.2      | ISC                                                |
| email-validator           | 2.4.0      | The Unlicense (Unlicense); Unlicense               |
| et_xmlfile                | 2.0.0      | MIT; MIT License                                   |
| execnet                   | 2.1.2      | MIT                                                |
| fastapi                   | 0.166.0    | MIT                                                |
| flatbuffers               | 25.12.19   | Apache 2.0; Apache Software License                |
| fonttools                 | 4.69.1     | MIT                                                |
| git-filter-repo           | 2.47.0     | MIT License                                        |
| greenlet                  | 3.5.6      | MIT AND PSF-2.0                                    |
| h11                       | 0.16.0     | MIT; MIT License                                   |
| httpcore2                 | 2.18.1     | BSD-3-Clause                                       |
| httptools                 | 0.9.0      | MIT                                                |
| httpx2                    | 2.18.1     | BSD-3-Clause                                       |
| httpx2-jsfetch            | 1.0        | BSD License                                        |
| idna                      | 3.21       | BSD-3-Clause                                       |
| iniconfig                 | 2.3.1      | MIT                                                |
| jmespath                  | 1.1.0      | MIT; MIT License                                   |
| jsonschema                | 4.26.0     | MIT                                                |
| jsonschema-specifications | 2025.9.1   | MIT                                                |
| librt                     | 0.17.0     | MIT                                                |
| Mako                      | 1.4.3      | MIT                                                |
| MarkupSafe                | 3.0.4      | BSD-3-Clause                                       |
| mcp                       | 2.3.0      | MIT; MIT License                                   |
| mcp-types                 | 2.3.0      | MIT; MIT License                                   |
| mypy                      | 2.4.1      | MIT                                                |
| mypy_extensions           | 1.2.0      | MIT                                                |
| numpy                     | 2.5.5      | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| olefile                   | 0.47       | BSD; BSD License                                   |
| omegaconf                 | 2.4.0      | BSD License                                        |
| onnxruntime               | 1.32.0     | MIT License                                        |
| opencv-python             | 5.1.0.95   | Apache 2.0; Apache Software License                |
| openpyxl                  | 3.1.5      | MIT; MIT License                                   |
| opentelemetry-api         | 1.46.1     | Apache-2.0                                         |
| packaging                 | 26.4       | Apache-2.0 OR BSD-2-Clause                         |
| pathspec                  | 1.1.1      | Mozilla Public License 2.0 (MPL 2.0)               |
| pgvector                  | 0.5.1      | MIT                                                |
| pillow                    | 13.0.0     | MIT-CMU                                            |
| pillow_heif               | 1.9.0      | BSD-3-Clause                                       |
| pip-licenses              | 6.0.1      | MIT                                                |
| playwright                | 1.65.3     | Apache-2.0                                         |
| pluggy                    | 1.7.0      | MIT; MIT License                                   |
| prettytable               | 3.19.0     | BSD-3-Clause                                       |
| protobuf                  | 7.36.2     | 3-Clause BSD License                               |
| pyarrow                   | 26.0.1     | Apache-2.0                                         |
| pyclipper                 | 1.4.0      | MIT; MIT License                                   |
| pycparser                 | 3.12       | BSD-3-Clause                                       |
| pydantic                  | 2.14.4     | MIT                                                |
| pydantic_core             | 2.50.5     | MIT                                                |
| pydantic-settings         | 2.16.4     | MIT                                                |
| Pygments                  | 2.21.0     | BSD-2-Clause                                       |
| PyJWT                     | 2.15.1     | MIT                                                |
| pypdf                     | 7.3.1      | BSD-3-Clause                                       |
| pypdfium2                 | 5.15.2     | BSD-3-Clause, Apache-2.0, dependency licenses      |
| pytest                    | 9.2.0      | MIT                                                |
| pytest-asyncio            | 1.5.0      | Apache-2.0                                         |
| pytest-split              | 0.11.0     | MIT; MIT License                                   |
| pytest-xdist              | 3.8.0      | MIT                                                |
| python-dateutil           | 2.9.0.post0 | MIT                                               |
| python-dotenv             | 1.2.4      | BSD-3-Clause                                       |
| python-multipart          | 0.0.34     | Apache-2.0                                         |
| pywin32                   | 312        | PSF; Python Software Foundation License            |
| PyYAML                    | 6.0.4      | MIT; MIT License                                   |
| rapid-layout              | 1.2.1      | Apache-2.0                                         |
| rapid_table               | 3.0.2      | Apache-2.0                                         |
| rapidocr                  | 3.9.2      | Apache-2.0                                         |
| rawpy                     | 0.28.0     | MIT                                                |
| referencing               | 0.37.0     | MIT                                                |
| requests                  | 2.34.2     | Apache Software License; Apache-2.0                |
| rpds-py                   | 2026.9.1   | MIT                                                |
| ruff                      | 0.17.6     | MIT                                                |
| s3transfer                | 0.19.3     | Apache License 2.0; Apache Software License        |
| segno                     | 1.6.6      | BSD License                                        |
| setuptools                | 84.2.1     | MIT                                                |
| shapely                   | 2.2.0      | BSD-3-Clause                                       |
| six                       | 1.17.0     | MIT; MIT License                                   |
| SQLAlchemy                | 2.1.10     | MIT                                                |
| sse-starlette             | 3.7.1      | BSD-3-Clause                                       |
| starlette                 | 1.10.0     | BSD-3-Clause                                       |
| tqdm                      | 4.70.1     | MPL-2.0 AND MIT                                    |
| truststore                | 0.10.5     | MIT                                                |
| typing_extensions         | 4.16.0     | PSF-2.0                                            |
| typing-inspection         | 0.4.5      | MIT                                                |
| urllib3                   | 2.8.0      | MIT                                                |
| uv                        | 0.13.13    | MIT OR Apache-2.0                                  |
| uvicorn                   | 0.56.0     | BSD-3-Clause                                       |
| uvloop                    | 0.24.0     | Apache-2.0 OR MIT                                  |
| watchfiles                | 1.3.0      | MIT; MIT License                                   |
| wcwidth                   | 0.9.6      | MIT                                                |
| websockets                | 17.4       | BSD-3-Clause                                       |
| wheel                     | 0.48.0     | MIT                                                |
| xlrd                      | 2.0.2      | BSD; BSD License                                   |

> 本表由 `pip-licenses --format=markdown` 生成（口径 = venv **全量包，含开发依赖**；开发依赖不随
> 生产镜像分发，但一并登记以便审计）。**依赖变更后须重新生成**。
> 合规抽查：`pip-licenses --format=csv | grep -iE "GPL|MPL|CC|Affero"`。
> ⚠️ 本表**只**反映各包的元数据声明，**不含** wheel 内嵌的原生库（见上方「随 Python wheel
> 分发的原生库」节），也**不含**随包分发的模型权重（见「随包内置的 OCR 模型权重」节）。

> ⚠️ **本表只登记 `opencv-python`，没有 `opencv-python-headless` —— 这不是漏项（2026-12-07 更正）**
> OpenCV 官方发行两个名字（`opencv-python` / `opencv-python-headless`），共用 `cv2` 命名空间、
> 同为 Apache-2.0，上游明确要求**同一环境只装其中一个**（功能互斥）。本项目装的是
> **`opencv-python`**，三处证据一致：
> · `requirements.txt`：`opencv-python>=5.0,<6`（无 headless 声明，开发机与镜像同一份文件）；
> · 本机 venv：实测只装 `opencv-python 5.0.0.93`；
> · 生产镜像：`Dockerfile` / `Dockerfile.app` 另装系统库 `libgl1` / `libglib2.0-0`
>   供其动态链接 `libGL.so.1`（缺则**构建全绿、跑 OCR 才崩**，见两处 Dockerfile 的注释）。
>
> **未采用 headless 的原因**：`rapidocr` 的依赖名写死 `opencv_python`，换 headless 需 `--no-deps`
> 强行绕开、反而更脆；直接补系统库更可控。
> ⚠️ 本表 **2026-10-11 曾补记"两行并存勿删其一、生产镜像装 headless"** —— 该结论与
> `requirements.txt` / `Dockerfile` 的**实际安装事实相反**（`pip-licenses` 在本机 venv 里也从未
> 输出过 headless，已核实）。2026-12-07 重生成时删除该行并改写本段。若将来真切换到 headless，
> 须同时改 `requirements.txt`、两个 Dockerfile 与本节，**不可只改本表**。

> 重生成记录：**2026-12-09** 用 `pip-licenses` **6.0.1** 全量重跑。工具格式变化：
> `Version` 列 11 → **10** 字符（整行宽 97 → 95），属工具升级带来的排版差异，非内容变化。
> 本次覆盖 C1–C3 与 D1：`mcp 2.3.0`、`httpx2 2.18.1`、`httpcore2`、`truststore`、`mcp-types`、
> `setuptools 84.2.1` 入表；`httpx 0.29.0` / `httpcore 1.0.9` / `httpx-sse 0.4.3` 随依赖移除。
> ⚠️ `pip-licenses` 6.x **不列出自身及其依赖**（`prettytable` / `wcwidth`），本表仍手工补入。
> ⚠️ 6.x 还会把 PEP 440 的 post 版本**去掉点**（`2.9.0.post0` → `2.9.0post0`），
> 本表已手工修正回正确写法（该行 License 列少 1 空格，以保持整行宽 95）。
>
> 重生成记录：2026-12-07 用 `pip-licenses` 5.5.5（`--format=markdown`）对本机 venv 全量重跑：
> 补入新增的开发依赖 `ruff 0.17.6`（MIT），`pillow` 同步至 13.0.0（与 `requirements.txt` 的
> `pillow>=13,<14` 一致），并按实际安装事实删除 `opencv-python-headless`（见上段）。
> ⚠️ **`uvloop` 一行是手动保留**、不由本机 venv 决定，勿因"重生成"删掉：
> `requirements.txt` 以 `uvloop>=0.21,<1; sys_platform != "win32"` 声明，仅 Linux / macOS
> （含生产镜像）安装，Windows 开发机必然没有它。
