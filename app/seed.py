"""初始化种子数据：演示账号（含直连权限）与演示业务数据。

运行：
  python -m app.seed                 # 幂等模式：仅建演示账号与系统权限模板
  python -m app.seed --demo-light    # 轻量演示：代码生成的主数据 + 业务全链路（测试套件用）
  python -m app.seed --demo          # 快照模式：灌入「演示规范集」快照（fixtures/demo_snapshot/）
  python -m app.seed --reset         # 重置模式：先清空可重建数据，再按模式重建
  python -m app.seed --reset --demo  # 清空后重建为演示规范集快照

⚠️ **2026-11-11 P2e 起 `--demo` 口径 = 演示规范集**（用户拍板 B）：
   `--demo` = 灌入 `fixtures/demo_snapshot/sunshinerose_demo.sql`（**内容源 = `app/seed.py --demo-light`**）。
   **不再等于 dev 库现状**；原 2026-10-22「demo 数据给成 dev 库现在这样」的拍板已被 P2e 取代。
   理由：dev 是临时工作库，拿它当分发快照既薄又会随随手实验漂移。
   两旗标区别 = 「文件快照（可脱离代码演进、容器直接灌）」vs「代码生成（随代码演进、测试套件用）」。
   两旗标**互斥**。**dev 备份请用 `pg_dump` / `scripts/backup_*.sh`，不要用本快照。**
   刷新快照：见 `scripts/export_demo_snapshot.py` docstring 的四步流程。

⚠️ `--demo` **在容器里同样可用**（2026-10-24 修正）：`fixtures/` 已从 `.dockerignore`
   移出并由 `Dockerfile` 显式 COPY 进镜像 ⇒ NAS/群晖等部署环境可直接
   `docker exec <容器> python -m app.seed --demo` 灌演示规范集。
   2026-10-22 ~ 10-24 期间该目录被排除在镜像外，容器内只能退回 `--demo-light`；
   快照缺失是**缺文件**问题，与「是否 dev 现状」无关。
   ⚠️ 公开仓镜像（`scripts/public/overrides/Dockerfile`）**不含**快照 ⇒ 公开镜像里
   `--demo` 仍会报「demo 快照缺失」，属预期（公开镜像用 `--demo-light`）。

⚠️ `--reset` 有**二次确认**（2026-09-10 加）：交互终端下会列出将被删除的数据与真实行数，
   要求**逐字输入 `RESET`** 才执行；非交互环境（管道 / CI / `docker compose exec -T`）
   一律直接中止，除非显式加 `--yes`：
     python -m app.seed --reset --yes [--demo|--demo-light]

⚠️ 默认模式（不带旗标）**不再注入**往来单位/物资主数据与演示业务数据：
   这些数据转由用户在界面手工维护。`--demo-light` 仅用于测试环境与演示用途
   （tests/conftest 与 e2e/conftest 均显式带 --demo-light）。

⚠️ `--reset` 会**删除**演示账号 / 全部业务单据 / 编号序列表 / **往来单位与物资主数据**
   （customers / suppliers / materials）—— 2026-09-10 拍板登记进 `_RESET_TABLES`：
   `--demo-light` 会注入 C001/S001/M001-M003，若 reset 不清就会跨次残留、演示库无法复现。
   ⚠️ **2026-09-22（`R-0089`）更正**：`categories` **也已登记进 `_RESET_TABLES`** ——
   它自 2026-09-01 起**下沉为合同级**（`contract_id` 非空、`ON DELETE CASCADE`），
   属**合同的从属业务数据**，不是纯配置：合同被清后分类无归属、留着即孤儿。
   （此前的文档写「categories 是纯配置、清了补不回来」，是**下沉时漏改的过期表述**。）
   实际仍**保留**的只有三张**纯配置**（唯一真源 = 下方 `_PRESERVED_TABLES`）：
   `print_templates`（打印模板配置）、`numbering_templates`（编号规则）与
   `app_settings`（应用级配置，迁移 0052 起）—— seed 不重建，清掉补不回来。
   ⚠️ 因此在生产库上执行 `--reset` 会**永久丢失**手工维护的往来单位/物资**与合同级分类**，
   务必先备份（`bash scripts/backup_all.sh`）。

⚠️ 已移除角色 RBAC 中间层：不再创建 permissions / roles / role_permissions 行，
   演示账号的权限直接写进 users.permissions（JSONB 数组），
   取值来自 app/permissions.py::DEFAULT_USER_PERMISSIONS（唯一真源）。

⚠️ 2026-10-18 起**不再注入调试管理演示数据**（原 v2.1 T04「城轨A线」PRJ-A-2026 那一套：
   项目树/分类/模板/设备/记录/冻结/ACL）：**代码生成路径**只服务于测试 ⇒ 改由测试侧自建
   （`tests/_commissioning_demo.py`，在测试临时库里 get-or-create，库级生命周期保证「测完即删」）。
   `--reset` 仍会清空调试管理表（见 _RESET_TABLES），只是不再重建。
   ⚠️ 2026-10-22 补记（**更正旧表述**「dev 无此数据」）：dev 库**现状**已含调试数据
   （18 条 commissioning 记录），`--demo` 快照会原样带上；但「代码生成演示数据」路径
   （`--demo-light`）仍不注入 —— 两者是不同口径，别混。
"""
from decimal import Decimal
import re
import sys
import os
from datetime import date
from pathlib import Path
from typing import List, Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .database import SessionLocal, run_migrations
from .constants import CONTRACT_ACTIVE, STOCKTAKE_POSTED
from . import models
from .security import hash_password
from .storage import (
    save_bytes, storage_key_for_content, sha256_hex, exists as storage_exists,
)
from .text_extract import extract_text
from .permissions import (
    ADMIN_CODE,
    DEFAULT_USER_PERMISSIONS,
    ensure_system_permission_templates,
    normalize_permissions,
)
# 合同编号统一走业务侧的分配器（与「新建合同」接口完全同源），演示数据不再硬编码 SC-001/PC-001。
# 无循环依赖：numbering_alloc.py 只依赖 models/numbering，其中没有任何一个 import 本模块。
from .numbering_alloc import allocate_no
from .rounding import _exact_total
from . import warehouse_movement
from . import warehouse_service

_d = lambda s: date.fromisoformat(s)


# ------------------------- --reset：清空演示数据 -------------------------
# 删除顺序 = 子表 -> 父表。PostgreSQL 的 TRUNCATE ... RESTART IDENTITY CASCADE
# 会按依赖自动处理顺序，本清单与业务侧保持一致即可。
#
# 🔴 **上面这句「CASCADE 会按依赖自动处理顺序」只对了一半 —— 它同时会连带清空
#    「不在本清单里、但有出边 FK 指向本清单内表」的表**（2026-09-22 实测更正，
#    原注释此处有一段**已被推翻**的断言）。
#    实测两例（事务内执行与下方 `_reset_data` 逐字同形的语句、测后 ROLLBACK 校验行数一致）：
#      · `app_settings`  FK `updated_by → users`（users 在本清单内）⇒ 19 行 → 0
#        ⇒ **已修**（`R-0088`）：摘掉该 FK（`updated_by` 回归纯整数溯源，迁移 0059），
#          与本仓 `numbering_templates.updated_by` 的既有定论一致 ⇒ 现已不再被连带清空。
#      · `categories`    FK `contract_id → supply_contracts`（在本清单内）⇒ 30 行 → 0
#        ⇒ **已拍板**（`R-0089`）：它自上而下属合同级数据，**承认被清**并已显式登记进本清单。
#    ⚠️ **判据只看「出边」**：原断言据「`categories` 不被任何表引用」断定它绝不会被连带
#       清掉 —— 那是**入边**，而 CASCADE 打穿靠的是**出边**。别再重复这个错误。
#    ⚠️ 因此：**「没写进 `_RESET_TABLES`」≠「`--reset` 后还在」**。新增或审查清单/豁免表时，
#       必须查它的**出边 FK** 是否落在本清单内。
#    ⚠️ **已拍板**（`R-0089`，2026-09-22）：`categories` **承认被清**，并已显式登记进本清单。
#       **未**走 customers/suppliers/materials 那种「承认被清 + seed 重建演示分类」路线 ——
#       它自 2026-09-01 起属**合同级从属数据**（`contract_id` 非空 + CASCADE），随合同消失，
#       无独立重建路径（界面「分类」页面由用户手工维护，seed 连 --demo 也不建它）。
#       ⇒ **本文件对 categories 的口径统一为「会被 `--reset` 清空」**；
#          下方 `_PRESERVED_TABLES` 及所有打印/提示文案均已同步更正（2026-09-30）。
_RESET_TABLES: tuple = (
    # ---- 资产 / 项目域（必须排在最前：它们的父表都在清单中后段，子先父）----
    # ⚠️ 2026-12-03 由 test_reset_contract 抓到：inventory_assets 曾列在 warehouses/materials 之后。
    #    运行期是单条 TRUNCATE ... CASCADE（顺序不影响行为），本段只为满足清单的拓扑约定。
    "asset_cost_changes",   # 成本变更历史（FK→inventory_assets/users）
    "assembly_lines",   # 组装/拆解明细（FK→assembly_orders/inventory_assets）
    "assembly_orders",   # 组装/拆解单头（FK→warehouses/materials/users）
    "asset_label_reprints",   # 标签补打（FK→inventory_assets/users）
    "wh_doc_assets",   # 单据↔资产关联（FK→inventory_assets + 各单据）
    "wh_stocktake_assets",   # 盘点现场记录（FK→inventory_assets/wh_stocktake_orders）
    "inventory_assets",   # 资产台账（FK→project_nodes/warehouses/materials/customers/contracts/users）
    "user_project_permission",   # 项目节点级授权（FK→users/project_nodes）
    "commissioning_categories",   # 调试分类（FK→project_nodes）
    "commissioning_locations",    # 位置树（2026-12-16；FK→project_nodes + 自引用）
    "commissioning_stages",   # 调试阶段（FK→project_nodes）
    "devices",   # 调试设备（FK→project_nodes）
    "wh_outbound_orders",   # 出库单（FK→project_nodes）
    "project_nodes",   # 项目树（自引用 parent_id + created_by FK→users）
    # ---- R-0291 P4：组装/拆解与成本变更历史 ----
    # ⚠️ 放在**最前**：它们 FK 到 warehouses / materials / users / inventory_assets，
    #    而这几张父表都在清单中后段 —— 排在后面就会「先删父表」，TRUNCATE 直接撞外键。
    #    （2026-12-03 由 test_seed_reset_contract 抓到）
    # ⚠️ 以下四张表的数据依赖（FK）都在清单中后段，必须排在**最前**（子先父）。
    #   2026-12-03 由 test_reset_contract 抓到：inventory_assets 曾列在 warehouses/materials 之后。
    # 登录防护（IP 失败窗口，第6项-③ 起 DB 持久化；不随业务数据保留）
    "ip_login_failures",
    # 通用限流窗口（2026-10-29 起 DB 固定窗口，取代进程内内存）：纯运行态计数，无外键、
    # 不随业务数据保留；reset 后从 0 开始，不会影响任何业务行。
    "rate_limit_windows",
    # 编号占用登记（2026-10-29 / R-0229）：**派生自业务列**的占用状态。reset 会清空业务行，
    # 若留下登记行就会把号永久占死；故与业务数据同清（清空后由下一次分配自行登记）。
    "number_allocations",
    # 审计层（P4a / R-0230）：change_log 引用的是业务行的历史快照，业务行都清了留着毫无意义；
    # audit_tx 是它的父级，一并清空（顺序：先子后父，见 _RESET_TABLES 的倒序删除）。
    "change_log",
    "audit_tx",
    # 金额事件账（0098 / R-0235）：item_id 多态指向明细行（无 FK，不会被 CASCADE 连带），
    # 业务行清空后事件即成孤儿 ⇒ 显式登记同清。无出边 FK，位置任意（放在审计组旁）。
    "amount_events",
    # 匹配类（引用收付款/明细）
    "payment_matches",
    # 文件-标签关联（FK→attachments CASCADE + FK→library_tags RESTRICT；必须先于两张父表）
    "attachment_tags",
    # 清洗管线产物（0050）：均 FK→attachments CASCADE，必须先于 attachments 清空
    "attachment_clean_chunks",        # 清洗块（文本 + 向量）
    "ingest_jobs",                    # 清洗任务队列
    # 通用附件（owner_type+owner_id 解耦，无外键；与业务表一起清空避免残留）
    "attachments",
    # 收/付款分摊明细（0086）：FK→收付款主表 + 明细（均 CASCADE）⇒ 子先于父，
    #   须排在 supply_collections / purchase_payments **及** supply_items / purchase_items 之前
    "supply_collection_shares",
    "purchase_payment_shares",
    # 采购侧流水（P2a / 迁移 0005：`purchase_orders.supply_shipment_id → supply_shipments`
    #   新增外键 ⇒ 按「子表先于父表」的清库**清单约定**，采购下单必须排在供货单之前；
    #   而 `purchase_arrivals.purchase_order_id → purchase_orders` 又要求到货更早。
    #   ⚠️ 运行期是**一条** `TRUNCATE ... CASCADE`，PostgreSQL 自己处理依赖顺序 ——
    #   本顺序不改变 `--reset` 行为，只为满足
    #   `test_seed_reset_contract.py::test_reset_tables_ordered_child_before_parent` 的哨兵约定。）
    # v6 来源表 FK→purchase_arrivals / supply_shipments ⇒ 子先父后，须排在两者之前
    "supply_arrival_sources",
    "purchase_signoffs",               # 采购签收（FK→purchase_arrivals CASCADE，须先于到货清空）
    "purchase_payments",
    "purchase_arrivals",
    "purchase_orders",
    # 供货侧流水
    "transfer_records",
    # v6：认领两表已随迁移 0012 删除，来源表登记见上方 "supply_arrival_sources"
    # 2026-12-28（走查 M-12）：库存销售下单的我方源仓分配（FK→supply_shipments/warehouses，子先父）
    "supply_shipment_stock_sources",
    "supply_shipments",
    # 0108：地址簿被上面两张引用（RESTRICT）⇒ 必须排在它们之后、customers / suppliers 之前
    "party_addresses",
    "supply_collections",
    # 数量调整 / 计价
    "supply_qty_adjustments",
    "purchase_qty_adjustments",
    # 计价申请抵扣（R-0203，FK→pricing_applies/purchase_pricing_applies 两级 CASCADE，须先于两者清空）
    "supply_pricing_deductions",
    "purchase_pricing_deductions",
    "pricing_applies",
    "purchase_pricing_applies",
    # 尾差补差审计（FK→users.id 的 created_by，须在 users 之前清空；rounding_adj 列随明细清空）
    "rounding_adjustments",
    # 物资分类主数据（2026-09-22 `R-0089` 拍板登记）：自 2026-09-01 起**下沉为合同级** ——
    #   `contract_id` **非空**（Mapped[int]）+ FK→supply_contracts `ON DELETE CASCADE`
    #   ⇒ 它是**合同的从属业务数据**，不是纯配置：合同被清后分类无归属、留着即孤儿
    #     （且违反 NOT NULL FK，改 SET NULL 不可行）。
    #   ⚠️ 顺序必须在 `supply_contracts` 之前（子表在前，漂移哨兵会校验）。
    #   ⚠️ 此前它被误列为「纯配置豁免」，实际靠 CASCADE 被**隐式**清掉（实测 30 行 → 0）——
    #      那正是「看不见的行为」；现改为**显式**登记，行为不变、可读性变好。
    "categories",
    # 仓库管理（0106 / 2026-11-05，0108 调整顺序）：**子表在前**。
    # ⚠️ 0108 起 `warehouses` 自身 FK→supply_contracts / purchase_contracts（所有者可挂合同）
    #    ⇒ 整组必须排在 **合同之前**；而它又被上面那些物流单据引用 ⇒ 排在它们之后。
    #    顺序：物流单据 → 仓库组 → 合同 → 合同明细（漂移哨兵会校验）。
    "wh_stocktake_items",
    "wh_stocktake_orders",
    "wh_transfer_items",
    # v4：移动单 ↔ 业务单据链接（FK→wh_transfer_orders CASCADE，须先于移动单清空）
    "wh_movement_links",
    "wh_transfer_orders",
    "wh_inbound_items",
    "wh_inbound_orders",
    "wh_outbound_items",
    # R-0328：疑似重复核实记录。FK 指向 stock_moves（CASCADE），必须**先于**它清
    "stock_overlap_reviews",
    "supply_sku_conversions",
    "stock_reservations",
    # 2026-12-28（走查 M-15）：待检量台账流水（FK→warehouses/materials/users），须先于父表清
    "stock_pending_logs",
    "stock_moves",
    "stock_balances",
    "warehouse_locations",
    "warehouses",
    # 合同明细 -> 合同
    "supply_items",
    "purchase_items",
    "supply_contracts",
    "purchase_contracts",
    # 合同级权限（均 FK→users.id，须在 users 之前清空）
    "user_contract_permission",       # 合同级权限：用户权限行
    "contract_permission_audit",      # 合同级权限：审计
    # 资料库标签级权限（FK→users/library_tags，须在两张父表之前清空；library_tags 清空
    # 会连带使 FK RESTRICT 的授权行无法残留——本清单显式清空 + TRUNCATE CASCADE 双保险）
    "user_library_permission",
    "library_permission_audit",
    # 编号模板变更审计（FK→users.id 的 actor_id，须在 users 之前清空；
    # numbering_templates 配置本身刻意排除 —— 与 print_templates/app_settings 同为
    # 用户维护的配置，reset 不清，见 0025 迁移注释）
    "numbering_template_audit",
    # 权限模板（FK→users.id 的 created_by，须在 users 之前清空；seed 会重建 4 条内置模板）
    "permission_templates",
    # 调试管理（0037，v2.1；子表在前；均 FK→users/project_nodes 等，须在父表之前清空。
    # project_nodes.created_by FK→users → 亦须在 users 之前）
    "commissioning_record_items",        # 记录逐项明细（FK→records CASCADE）
    # 装配段（0036 / 2026-12-15）：FK→devices CASCADE + inventory_assets/users RESTRICT，
    # 且 commissioning_records.device_asset_id → 本表（SET NULL）⇒ **必须排在 records 与
    # devices / inventory_assets 之前**（子先父）。
    "commissioning_device_assets",       # 设备位置 × 实物 × 在装区间
    "commissioning_records",             # 调试记录（FK→devices CASCADE + users + stages）
    # 多调试阶段（v3.0，迁移 0067）：**子表在前**。
    # ⚠️ 顺序要求（漂移哨兵 test_reset_tables_ordered_child_before_parent 会校验）：
    #    commissioning_device_stage_states → devices + commissioning_stages
    #    user_project_stage_permission     → users + commissioning_stages
    #    commissioning_stage_audit         → users
    #    commissioning_stages              → project_nodes（项目根）+ users + 自引用
    #    ⇒ 四条都排在 devices / users / project_nodes 之前；stage_states 与 upsp 还须排在
    #      commissioning_stages 之前（子先于父）。
    "commissioning_device_stage_states",  # 「设备 × 阶段」结论（FK→devices/stages）
    "user_project_stage_permission",      # 阶段级授权（FK→users/stages）
    "commissioning_stage_audit",          # 阶段审计 append-only（FK→users；stage/device 无 FK）
    # 模板 ↔ 物料清单（0036 / 2026-12-15）：FK→commissioning_templates CASCADE + materials RESTRICT
    # ⇒ 必须排在两张父表（commissioning_templates / materials）之前。
    "commissioning_template_materials",
    "commissioning_templates",           # 调试模板（FK→categories）
    "commissioning_permission_audit",    # 项目树 ACL 审计（FK→users；node 无 FK）
    # 用户管理操作审计（P2-#2，迁移 0043）：actor_id/target_user_id 均 FK→users，
    # 须在 users 之前清空（target 侧是 SET NULL，不清虽不报错但会留下指向已删账号的孤儿审计）。
    "user_admin_audit",
    # MCP 检索审计（R-0041，迁移 0061）：actor_id FK→users（默认 RESTRICT），
    # 须在 users 之前清空；审计行跨次累积 ⇒ 必须清（与既有 5 张审计表同策略）。
    "mcp_search_audit",
    # MCP 业务只读工具审计（2026-12-22，迁移 0041）：actor_id FK→users（默认 RESTRICT），
    # 须在 users 之前清空。⚠️ 与 mcp_search_audit 同策略放 **_RESET_TABLES**（不是 _PRESERVED）：
    # 它的出边 FK 指向 users（在清库清单内），放保留表会被 TRUNCATE ... CASCADE 连带清空，
    # 且 test_preserved_tables_have_no_outbound_fk_into_reset_list 直接判红。
    "mcp_read_audit",
    # 套装（BOM）变更留痕（P1 / B2，2026-11-10）：actor_id FK→users（RESTRICT 语义同审计表）
    # ⇒ **必须排在 users 之前**；它同时 FK→materials / material_boms（两者在 users 之后，
    # 天然满足「子先于父」）。属业务运行数据（不是纯配置），reset 必须清。
    "material_bom_changes",
    # 账号主数据（权限已内联为 users.permissions，无角色三表可清）
    "users",
    # 业务主数据（2026-09-10 拍板登记）：`--demo-light` 会注入 C001/S001/M001-M003，reset 若不清
    # 就会跨次残留 → 演示库不可复现。顺序上必须在引用它们的子表之后（supply_items /
    # purchase_items → supply_contracts / purchase_contracts 均已在前），漂移哨兵
    # test_reset_tables_ordered_child_before_parent 会校验。
    # ⚠️ categories 不在此处 —— 它自 2026-09-01 起已**下沉为合同级数据**，
    #    登记在下方「合同」段（2026-09-22 `R-0089` 拍板；原文写「纯配置、清了补不回来」是漏改的过期表述）。
    "customers",
    "suppliers",
    # 套装（BOM）组成（0117 / 2026-11-07）：FK→materials，须在 materials 之前清空；
    # 它是**物料主数据的从属结构**（不是纯配置），reset 后由用户重建 / seed 场景重建。
    "material_boms",
    "materials",
    # 编号分配锁表：必须一起清，否则 shipment_no_seq 残留行不影响编号结果但会留脏数据
    "shipment_no_seq",
    # 资料库标签树（自引用 parent_id；--reset 清掉 → 用「标签管理」页重新建；无业务不可逆影响）
    "library_tags",
    # 打印审计日志（append-only，运行时产生；随演示数据清空。print_templates 是用户
    # 手工维护的配置，刻意保留 —— 见下方 _PRESERVED_TABLES（豁免唯一真源））
    "print_logs",
    # 打印批次 + 批次明细（多记录合并套打的追溯底座，2026-09-28 `R-0163` 阶段 2）：
    # 与 print_logs **同族**（运行时产生的审计数据 ⇒ 随演示数据一起清）。
    # ⚠️ 顺序：明细必须先于批次（明细对批次有 FK），保持"子先于父"。
    "print_batch_records",
    "print_batches",
    # 一物一码（R-0291 P2）：资产行是业务数据，reset 必须清；
    #   件号序列同清 —— reset 是「清空重建演示库」，所有资产行一并删除后从 1 开始不会撞号。
    #   ⚠️ 生产库不应执行 --reset（会丢失手工维护的往来单位/物资/合同级分类，见文件头）。
    "asset_code_seq",
)


# `_RESET_TABLES` 刻意**不清**的表（纯配置类）。与 `_RESET_TABLES` 构成**完整覆盖**：
#
#     set(_RESET_TABLES) | set(_PRESERVED_TABLES) == 全部模型表
#
# ⚠️ **本元组是「哪些表豁免清库」的唯一真源**（2026-09-22 拍板，R-0083）：
#     · 门禁 `scripts/check_conventions.py` 的 P2 检查**按名解析本元组**（该脚本刻意不 import
#       app，只做 AST 解析）；判据 = 模型表既不在 `_RESET_TABLES` 也不在本元组 ⇒ **ERROR 阻断**，
#       且**没有**「已知待拍板 ⇒ 只 WARN」的逃生门（那种通道实际打不开：测试侧哨兵只认本元组，
#       塞进去照样红 —— 留着只会误导）。
#     · 测试 `tests/api/test_seed_reset_contract.py` 的漂移哨兵同样以本元组为准。
#   ⇒ 两处消费方都**从这里派生**，一律不要各自再写一份。
#     旧实现两处各写一份，于是漂进两条死项：`alembic_version`（根本不是模型表，永不生效）
#     与 `users`（已在清单内）—— 后者还**吸收**了「把 users 移出清库清单」这一破坏性改动，
#     门禁因此**漏检**（2026-09-22 变异实测：删掉 users 后门禁仍报 OK，只有 pytest 哨兵红）。
#
# 为什么是这 3 张（共同理由：系统**没有**「启动自动重建默认配置」的逻辑，清掉即永久丢失）：
#   · print_templates      打印模板（设计器导出 JSON + 底图，seed 不建默认模板）
#   · numbering_templates  编号/编码模板配置（迁移 0025/0044/0085 预置默认行，管理员可改）
#   · app_settings         应用级配置（0052：embedding 服务等）
# ⚠️ `users` **不在此列**：它是账号主数据、`--reset` 会清（残留账号 + 各种 FK→users 的
#    审计行会跨次累积）。把 users 挪出 `_RESET_TABLES` 属**破坏性**改动，门禁会 ERROR。
# ⚠️ `categories` **已于 2026-09-22 移出本元组**（`R-0089` 拍板）—— 它自 2026-09-01 起
#    **下沉为合同级数据**（`contract_id` 非空 + CASCADE），属合同的从属业务数据而非纯配置，
#    已登记进 `_RESET_TABLES`（在 `supply_contracts` 之前）。它先前放在这里却仍被 CASCADE
#    **隐式**清空（实测 30 行 → 0）—— 「清单说保留、实际被清」正是本条缺陷。
_PRESERVED_TABLES: tuple = (
    "print_templates",
    "numbering_templates",
    "app_settings",
    # 0100 / P4a-5（R-0240）：归档配置与台账属**运维状态**，不随业务数据清空 ——
    # 「分库一旦启用不可取消」如果被 `--reset` 抹掉，冷库里的历史就变成无主数据。
    "audit_archive_config",
    "audit_archive_runs",
)


def _want_reset(argv: Optional[List[str]] = None) -> bool:
    """判断命令行是否要求重置模式（`--reset`）。"""
    args = sys.argv[1:] if argv is None else argv
    return "--reset" in args


def _want_demo(argv: Optional[List[str]] = None) -> bool:
    """判断命令行是否要求灌入**演示规范集**快照（`--demo`）。

    ⚠️ 2026-11-11 P2e 口径（用户拍板 B）：`--demo` = 灌入
    `fixtures/demo_snapshot/sunshinerose_demo.sql`，内容源 = `--demo-light`，
    **不再等于 dev 库现状**（dev 备份请用 pg_dump）。
    """
    args = sys.argv[1:] if argv is None else argv
    return "--demo" in args


def _want_demo_light(argv: Optional[List[str]] = None) -> bool:
    """判断命令行是否要求注入轻量演示主数据/业务全链路（`--demo-light`）。

    即 2026-10-22 之前 `--demo` 的语义：代码生成 C001/S001/M001-M003 与
    完整业务链路（测试环境与演示用途）。
    """
    args = sys.argv[1:] if argv is None else argv
    return "--demo-light" in args


def _validate_demo_flags(demo: bool, demo_light: bool) -> None:
    """`--demo` 与 `--demo-light` 互斥（口径不同，叠加会灌出四不像数据）。"""
    if demo and demo_light:
        raise SystemExit(
            "--demo 与 --demo-light 互斥：--demo 灌演示规范集快照"
            "（fixtures/demo_snapshot/sunshinerose_demo.sql），--demo-light 是代码生成的"
            "轻量演示数据（测试套件用，见 tests/conftest.py）。"
        )


# ------------------------- --reset 二次确认（2026-09-10） -------------------------
# 设计要点：
#  · 确认只在 **CLI 入口 main()** 里做，不在 _reset_data()/_seed() 里 —— 后两者是供
#    测试与程序化调用的纯函数，塞交互会污染（test_seed_reset_contract 直接调 _reset_data）；
#  · 交互环境：必须先打印风险清单 + **真实行数**，再要求逐字输入确认短语；
#  · 非交互环境（管道 / CI / `docker compose exec -T`）：**默认中止**（fail-closed），
#    不允许「悄悄执行」；确认无误时显式加 `--yes`；
#  · 退出码 3 = 用户放弃 / 环境不允许（区别于运行期异常）。
RESET_CONFIRM_PHRASE = "RESET"

# 二次确认里展示「真实行数」的抽样表（覆盖用户最关心的几类；缺失/报错则跳过该行）
_RESET_COUNT_TABLES: tuple = (
    ("users", "登录账号"),
    ("supply_contracts", "供货合同"),
    ("purchase_contracts", "采购合同"),
    ("payment_matches", "资金匹配"),
    ("commissioning_records", "调试记录"),
    ("customers", "客户（手工维护）"),
    ("suppliers", "供应商（手工维护）"),
    ("materials", "物资（手工维护）"),
    ("attachments", "附件记录"),
)


def _want_yes(argv: Optional[List[str]] = None) -> bool:
    """判断是否显式跳过 `--reset` 二次确认（`--yes` / `-y`）。"""
    args = sys.argv[1:] if argv is None else argv
    return "--yes" in args or "-y" in args


async def _count_reset_targets() -> dict:
    """尽力统计「将被 --reset 删除」的抽样表行数（失败返回空 dict，绝不阻断流程）。

    ⚠️ 用**独立的临时引擎 + NullPool**，完全不动 app.database.engine —— 本函数在
    main() 里由一次独立的 asyncio.run 驱动，若复用全局引擎会与其连接池的 event loop
    绑定冲突（asyncpg 连接不可跨 loop 复用）。
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    eng = create_async_engine(settings.database_url, poolclass=NullPool)
    counts: dict = {}
    try:
        async with eng.connect() as conn:
            for table, label in _RESET_COUNT_TABLES:
                try:
                    n = (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
                    counts[label] = int(n or 0)
                except Exception:  # noqa: BLE001 表不存在 / 权限不足都只跳过该行
                    continue
    except Exception:  # noqa: BLE001 库连不上：不阻断（确认流程继续，只是不显示行数）
        return {}
    finally:
        try:
            await eng.dispose()
        except Exception:  # noqa: BLE001
            pass
    return counts


def _print_reset_warning(counts: Optional[dict] = None, echo=print) -> None:
    """打印 `--reset` 的风险清单（含真实行数）—— 文字必须明确、不可含糊。"""
    echo("")
    echo("=" * 74)
    echo("⚠️  危险操作：`--reset` 会【永久删除】下列数据，且【无法撤销、无法恢复】")
    echo("=" * 74)
    echo("  · 全部登录账号（users）—— 含 admin，删完由本命令重建为默认密码")
    echo("  · 全部业务单据：供货/采购合同与明细、发货、到货、收付款、")
    echo("    资金匹配、数量调整、计价申请、尾差补差")
    echo("  · 全部调试管理数据：项目树、分类树、模板、设备、调试记录、节点授权")
    echo("  · 全部资料库标签树 + 附件元数据 + 打印日志")
    echo("  · 【往来单位与物资主数据】customers / suppliers / materials")
    echo("    >>> 这批是您在界面上手工维护的真实数据，seed 无法重建，删掉就没有了 <<<")
    echo("  · 【分类】categories（合同级分类数据）")
    echo("    >>> 2026-09-22 起已登记进清库清单：--reset 会清空它，且 seed 不重建 <<<")
    echo("")
    echo("  保留（纯配置，清掉也补不回来，故不清）：")
    echo("    print_templates（打印模板）/ numbering_templates（编号规则）/ app_settings（应用级配置）")
    if counts:
        echo("")
        echo("  当前库中将被删除的行数（抽样）：")
        for label, n in counts.items():
            echo(f"    {label:<18} {n}")
    echo("")
    echo("  ⚠️ 严禁在生产库执行本命令。执行前请先备份：bash scripts/backup_all.sh")
    echo("  ⚠️ 物理文件不受影响：uploads/ 下的历史附件不会被删除（TRUNCATE 只删数据库行）。")
    echo("=" * 74)


def _require_reset_confirmation(
    argv: Optional[List[str]] = None,
    *,
    reader=None,
    isatty=None,
    echo=print,
) -> None:
    """`--reset` 的二次确认闸门（CLI 专用）。通过则返回；否则 `SystemExit(3)`。

    - `--yes` / `-y`：显式跳过确认（供 CI / 脚本 / `docker compose exec -T` 使用）；
    - 非交互（stdin 非终端）且未给 `--yes`：**中止**（fail-closed，绝不静默执行）；
    - 交互：打印风险清单后要求**逐字输入** `RESET`，任何其它输入（含直接回车、
      Ctrl-C、EOF）均视为放弃。

    `reader` / `isatty` / `echo` 可注入，便于单测（不依赖真实终端）。
    """
    if _want_yes(argv):
        echo("[--reset] 已通过 --yes 跳过二次确认。")
        return

    if isatty is None:
        interactive = sys.stdin.isatty()
    else:
        # 兼容注入：可为可调用（lambda: bool）或直接给 bool
        interactive = bool(isatty() if callable(isatty) else isatty)
    if not interactive:
        echo("")
        echo("[--reset] 检测到非交互环境（stdin 不是终端），为避免误删已【中止】，未删除任何数据。")
        echo("          确认无误请显式附加 --yes：python -m app.seed --reset --yes [--demo|--demo-light]")
        raise SystemExit(3)

    ask = input if reader is None else reader
    try:
        answer = ask(f'请输入 "{RESET_CONFIRM_PHRASE}"（全大写）以确认删除，其它输入一律放弃：')
    except (EOFError, KeyboardInterrupt):
        echo("")
        echo("[--reset] 未收到确认（EOF / 中断 / stdin 非交互），已【中止】，未删除任何数据。")
        echo("          脚本或 CI 场景请显式附加 --yes：python -m app.seed --reset --yes [--demo|--demo-light]")
        raise SystemExit(3)
    if (answer or "").strip() != RESET_CONFIRM_PHRASE:
        echo("[--reset] 确认短语不匹配，已【中止】，未删除任何数据。")
        raise SystemExit(3)
    echo("[--reset] 确认通过，开始执行。")


def topo_reset_order() -> list[str]:
    """按「子表先于父表」对 ``_RESET_TABLES`` 做拓扑排序（2026-12-03，R-0291 P3-B 教训）。

    为什么不再**手工**维护顺序：P3-B 让 ``inventory_assets`` 依赖 ``project_nodes``，
    而 ``project_nodes`` 又被 ``commissioning_*`` / ``devices`` / ``wh_outbound_orders`` 依赖 ——
    扁平清单上人工排序会「改一处、错三处」：父表提前后，它自己的子表又变成违规
    （2026-12-03 实测：局部前移 13 张表后，又冒出 8 条新违规）。

    运行期是**一条** ``TRUNCATE ... RESTART IDENTITY CASCADE``，PostgreSQL 自行处理依赖，
    顺序本不影响行为；本函数生成顺序是为了「将来若改逐表删除仍安全」，并让契约测试
    校验的是**实际使用的顺序**，而不是一份需要人工维护的复制品。
    """
    names = list(_RESET_TABLES)
    known = set(names)
    tables = models.Base.metadata.tables
    parents: dict[str, set[str]] = {}
    for name in names:
        t = tables.get(name)
        if t is None:
            parents[name] = set()
            continue
        parents[name] = {
            fk.column.table.name for fk in t.foreign_keys
            if fk.column.table.name != name and fk.column.table.name in known
        }

    # Kahn 拓扑：边 child → parent 表示「child 必须先于 parent」。
    #   入度 = 还有多少个 child 尚未输出 ⇒ 入度 0 的节点（没有子依赖它）可以先删。
    #   ⚠️ 不能用「按清单顺序 DFS」：DFS 的输出取决于遍历起点，先访问父表就会把父排在前面
    #   （2026-12-03 实测：assembly_lines 被排到了 inventory_assets 之后）。
    indeg: dict[str, int] = {n: 0 for n in names}
    for child, ps in parents.items():
        for p in ps:
            indeg[p] += 1

    queue = [n for n in names if indeg[n] == 0]
    out: list[str] = []
    while queue:
        n = queue.pop(0)
        out.append(n)
        for p in parents.get(n, ()):
            indeg[p] -= 1
            if indeg[p] == 0:
                queue.append(p)

    # 环（互相引用）时上面的队列会提前空 —— 剩余节点按清单原序追加，
    #   运行期是单条 CASCADE，环不影响清库；这里只保证「不丢表」。
    for n in names:
        if n not in out:
            out.append(n)
    return out


async def _reset_data(db: AsyncSession) -> None:
    """清空全部可重建数据（保留 print_templates/numbering_templates/app_settings），供 `--reset` 前调用。

    - PostgreSQL：一条 `TRUNCATE ... RESTART IDENTITY CASCADE` 搞定，自增序列一并归零，
      因此重建后 id 从 1 开始、演示数据整洁可复现。asyncpg 支持事务内 TRUNCATE。
    - 本项目仅支持 PostgreSQL（见 app/config.py），不再保留其它方言的清空路径。
    - ⚠️ 清单**包含** customers/suppliers/materials（2026-09-10 拍板）：`--demo` 会注入
      C001/S001/M001-M003，不清就会跨次残留、演示库无法复现。代价是 `--reset` 会删掉
      用户手工维护的主数据，**不可逆**，生产库严禁执行。
    """
    # TRUNCATE RESTART IDENTITY CASCADE：清空全部演示表并重置自增序列；
    # print_templates/numbering_templates/app_settings 不在清单内，保留。
    # ⚠️ categories **在**清单内（2026-09-22 R-0089）⇒ 它会被本语句清空，勿再写成「保留」。
    await db.execute(text(
        "TRUNCATE TABLE " + ", ".join(topo_reset_order()) + " RESTART IDENTITY CASCADE"
    ))
    await db.commit()
    print(f"[--reset] 已清空 {len(_RESET_TABLES)} 张表的数据（保留 print_templates/"
          f"numbering_templates/app_settings；⚠️ 往来单位与物资主数据、合同级分类 categories 已一并清空）。")


# ------------------------- 演示业务数据 -------------------------

# 1x1 透明 PNG（demo 资料库示例图片用；与 e2e 用例同款最小 PNG）
_PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d4944415478da63fcffff3f0300050001a5f6454000"
    "00000049454e44ae426082"
)


async def _seed_demo_library(db: AsyncSession, admin_id: Optional[int]) -> None:
    """创建资料库演示内容（D-18）：示例标签树 + 3 个示例文件（真实落盘 + 挂标签）。

    幂等锚点：library_tags 表已有**任意**标签行即整段跳过 —— 用户已自建树时不污染；
    `--reset` 会清空 library_tags/attachments（见 _RESET_TABLES），重建后重新注入。

    ⚠️ 标签命名刻意避开 e2e/api 用例自建的树名（项目/标段A/标段B/资料/合同/甲方合同/
       变更签证/现场/照片），双保险防 (parent_id,name) 唯一约束撞车。
    ⚠️ 测试会话跳过：SSR_TEST_DB_DSN 存在（api/e2e conftest 注入）或显式
       SSR_SKIP_DEMO_LIBRARY=1 时不注入 —— 否则示例文件的绝对计数会破坏
       test_library_browse_d12 / test_archive_d17 的「先传 N 个、断言恰好 N」口径。

    ⚠️ --reset 不清物理文件：TRUNCATE 只删元数据行，uploads/ 下历史示例文件会残留
       （UUID 文件名不会覆盖）；可跑 scripts/cleanup_orphan_attachments.py 清理。
    """
    if os.environ.get("SSR_SKIP_DEMO_LIBRARY") == "1" or os.environ.get("SSR_TEST_DB_DSN"):
        return
    if await db.scalar(select(models.LibraryTag).limit(1)) is not None:
        return
    print("[--demo-light] 注入资料库演示内容（示例标签树 + 3 个示例文件）…")

    async def _tag(name: str, parent: Optional[models.LibraryTag] = None,
                   exclusive: bool = False) -> models.LibraryTag:
        t = models.LibraryTag(
            name=name,
            parent_id=parent.id if parent else None,
            exclusive=exclusive,
        )
        db.add(t)
        await db.flush()
        return t

    # 示例树 1：互斥「项目」树（叶子=标段，与线上「项目树=互斥单选」用法一致）
    proj_root = await _tag("示例项目", exclusive=True)
    p1 = await _tag("示例标段一", proj_root)
    p2 = await _tag("示例标段二", proj_root)
    # 示例树 2：多选「类别」树（两级：合同 / 验收）
    cat_root = await _tag("示例类别")
    cat_contract = await _tag("示例合同", cat_root)
    cat_accept = await _tag("示例验收", cat_root)
    await db.flush()

    # R-0320：元素是 dict 字面量，mypy 推成 dict[str, object] ⇒ 下标取值报 object 不可索引
    demo_files: list[dict] = [
        {
            "name": "资料库使用说明.txt", "mime": "text/plain",
            "content": (
                "sunshinerose 资料库演示说明\n"
                "===========================\n"
                "1. 文件按标签组织：上传时勾选标签，浏览页按标签多选（AND）过滤；\n"
                "2. 「示例项目」是互斥树（单选）：一个文件在该树内至多贴 1 个标签；\n"
                "3. 「示例类别」是多选树：可跨分支组合；勾父节点 = 含全部子孙；\n"
                "4. 在浏览页点开文件可预览/重命名/补描述；关键字搜索匹配标题与文件名。\n"
            ).encode("utf-8"),
            "title": "资料库使用说明", "desc": "演示：标签体系与浏览/检索用法",
            "tags": [p1.id, cat_contract.id], "category": "doc",
        },
        {
            "name": "机柜布局示意图.png", "mime": "image/png",
            "content": _PNG_1PX,
            "title": "机柜布局示意图", "desc": "演示：图片可页内预览",
            "tags": [p1.id, cat_accept.id], "category": "photo",
        },
        {
            "name": "设备台账.csv", "mime": "text/csv",
            "content": "设备,型号,数量\n核心交换机,S5735,2\n机架服务器,R740,1\n".encode("utf-8"),
            "title": None, "desc": None,   # 无标题 → 前端按原始文件名展示（对照效果）
            "tags": [p2.id], "category": "doc",
        },
    ]
    for f in demo_files:
        # ⚠️ D25（2026-09-21）：与上传链路同口径 —— **内容寻址**（同内容共用一份物理文件）。
        # 种子数据虽小，但键形态必须与生产一致，否则演示库里两类键混着、以后排查会误判。
        _ext = "." + f["name"].rsplit(".", 1)[1]
        key = storage_key_for_content(sha256_hex(f["content"]), _ext)
        if not storage_exists(key):
            save_bytes(key, f["content"])
        size = len(f["content"])
        att = models.Attachment(
            owner_type="library", owner_id=1, category=f["category"],
            storage_key=key, original_name=f["name"], mime_type=f["mime"],
            size=size, created_by=admin_id,
            title=f["title"], description=f["desc"],
            # D-18 全文检索：与上传链路同口径，入库时抽取内容快照（失败=None 不阻断种子）
            content_text=extract_text(_ext, f["content"]),
        )
        if f["tags"]:
            att.tags = list(await db.scalars(
                select(models.LibraryTag).where(models.LibraryTag.id.in_(f["tags"]))
            ))
        db.add(att)
    await db.commit()
    print(f"[--demo-light] 已注入 {len(demo_files)} 个示例文件（挂标签：项目树/类别树组合）。")


async def _seed_demo_business(db: AsyncSession, admin_id: Optional[int]) -> None:
    """创建一整套演示业务数据：供货/采购合同 -> 明细 -> 匹配 -> 下单/到货 -> 收付款/移交。

    幂等：以「是否已存在演示供货合同」为锚点，命中则整段跳过。

    ⚠️ 幂等锚点必须是**常量**，因此这里判断的是编号字面量 SC-001 / SC-2026-001，
       而**不是**「刚 allocate 出来的号」：编号若在运行时才确定，「是否已存在演示合同」
       就无从判断，每跑一次 seed 都会重插一份演示合同 + 明细 + 下单 + 到货
       + 收付款（真 bug，不是风格问题）。锚点同时兼容旧库已有的 SC-2026-001。

       锚点与 allocate_no 为什么不冲突：空库上 allocate_no(db, "SC") 取「最小未用正整数」
       必然返回 SC-001，恰好等于锚点值；下次再跑 seed 时锚点命中 -> 跳过，幂等成立。
    """
    if await db.scalar(
        select(models.SupplyContract).where(
            models.SupplyContract.contract_no.in_(("SC-001", "SC-2026-001"))
        )
    ):
        return

    cust = await db.scalar(select(models.Customer).where(models.Customer.code == "C001"))
    sup = await db.scalar(select(models.Supplier).where(models.Supplier.code == "S001"))
    m1 = await db.scalar(select(models.Material).where(models.Material.code == "M001"))
    m2 = await db.scalar(select(models.Material).where(models.Material.code == "M002"))
    # R-0320（mypy）：`db.scalar()` 返回 `X | None`。上面已保证演示主数据存在，
    #   这里把「不可能为 None」显式化 —— 否则 31 条 union-attr 全堆在这一段，
    #   真出问题时反而看不出是哪一条。
    assert cust is not None, "演示种子前置缺失：客户 C001 不存在"
    assert sup is not None, "演示种子前置缺失：供应商 S001 不存在"
    assert m1 is not None, "演示种子前置缺失：物资 M001 不存在"
    assert m2 is not None, "演示种子前置缺失：物资 M002 不存在"

    # 5) 演示供货合同（编号由业务侧 allocate_no 自动分配，与页面「新建合同」完全同一条路径）
    sc_no = await allocate_no(db, "SC")
    sc = models.SupplyContract(
        contract_no=sc_no,
        external_no="CUST-PO-2026-001",   # 合同外部编号：客户方采购订单号（演示真实语义）
        customer_id=cust.id, sign_date=_d("2026-01-10"), status=CONTRACT_ACTIVE, created_by=admin_id,
    )
    db.add(sc)
    await db.flush()
    s_item1 = models.SupplyItem(contract_id=sc.id, material_id=m1.id, name=m1.name, spec=m1.spec, unit=m1.unit, planned_qty=100, unit_price=2000, tax_rate=0.13)
    s_item2 = models.SupplyItem(contract_id=sc.id, material_id=m2.id, name=m2.name, spec=m2.spec, unit=m2.unit, planned_qty=10, unit_price=50000, tax_rate=0.13)
    db.add_all([s_item1, s_item2])
    await db.flush()
    sc.signed_amount = _exact_total([s_item1, s_item2])
    await db.commit()
    print(f"已创建演示供货合同 {sc_no}（外部编号 {sc.external_no}）")

    # 6) 演示采购合同（编号同样走 allocate_no）
    pc_no = await allocate_no(db, "PC")
    pc = models.PurchaseContract(
        contract_no=pc_no,
        external_no="SUP-PI-2026-001",    # 合同外部编号：供应商方形式发票号（演示真实语义）
        supplier_id=sup.id, sign_date=_d("2026-01-12"), status=CONTRACT_ACTIVE, created_by=admin_id,
    )
    db.add(pc)
    await db.flush()
    p_item1 = models.PurchaseItem(contract_id=pc.id, material_id=m1.id, name=m1.name, spec=m1.spec, unit=m1.unit, planned_qty=100, unit_price=1500, tax_rate=0.13)
    p_item2 = models.PurchaseItem(contract_id=pc.id, material_id=m2.id, name=m2.name, spec=m2.spec, unit=m2.unit, planned_qty=30, unit_price=42000, tax_rate=0.13)
    db.add_all([p_item1, p_item2])
    await db.flush()
    pc.signed_amount = _exact_total([p_item1, p_item2])
    await db.commit()
    print(f"已创建演示采购合同 {pc_no}（外部编号 {pc.external_no}）")

    # 7) 仓库（v4：我方多仓 + 客户仓）
    wh_main = models.Warehouse(code="WH001", name="主仓", warehouse_type="main", owner_type=models.OWNER_SELF)
    wh2 = models.Warehouse(code="WH003", name="备用仓", warehouse_type="project", owner_type=models.OWNER_SELF)
    wh_cust = models.Warehouse(
        code="WH002", name="客户备件仓", warehouse_type="temp",
        owner_type="customer", owner_customer_id=sc.customer_id,
    )
    db.add_all([wh_main, wh2, wh_cust])
    await db.flush()
    # 供应商虚拟仓（v4：采购发出量台账，余额为负）
    sup_wh_id = await warehouse_service._supplier_warehouse(db, sup.id)

    # 8) 采购供货（我方仓）：采购到货 → 供货到货（同一移动）→ 移交
    po1 = models.PurchaseOrder(
        contract_id=pc.id, item_id=p_item1.id, order_no="PO-001", qty=50,
        order_date=_d("2026-01-15"), deliver_to_warehouse_id=wh_main.id,
        from_warehouse_id=sup_wh_id,
    )
    db.add(po1); await db.flush()
    p_item1.ordered_qty = Decimal("50")
    arr1 = models.PurchaseArrival(
        contract_id=pc.id, item_id=p_item1.id, arrival_no="AR-001", qty=50,
        arrival_date=_d("2026-02-01"), warehouse_id=wh_main.id,
        from_warehouse_id=sup_wh_id,
        # P2b 双写：外键与 order_no 快照同时写（P2d 删匹配表后仍可追溯）
        order_no="PO-001", purchase_order_id=po1.id,
    )
    db.add(arr1); await db.flush()
    p_item1.arrived_qty = Decimal("50")
    mv1 = await warehouse_service.create_movement_from_purchase_arrival(db, arr1, admin_id)

    so1 = models.SupplyShipment(
        contract_id=sc.id, item_id=s_item1.id, shipment_no="SO-001", kind="order", qty=50,
        shipment_date=_d("2026-02-10"), receiver="客户仓库", created_by=admin_id,
        to_warehouse_id=wh_main.id, fulfillment="purchase",
    )
    db.add(so1); await db.flush()
    # P2b/2d：采购下单 → 供货下单直接外键（匹配表已随 0007 删除）
    po1.supply_shipment_id = so1.id
    s_item1.delivered_qty = Decimal("60")
    sa1 = models.SupplyShipment(
        contract_id=sc.id, item_id=s_item1.id, shipment_no="SA-001", kind="arrive", qty=50,
        shipment_date=_d("2026-02-11"), receiver="客户仓库", created_by=admin_id,
        parent_shipment_id=so1.id, order_no="SO-001", to_warehouse_id=wh_main.id,
    )
    db.add(sa1); await db.flush()
    s_item1.arrived_qty = Decimal("50")
    # v6：供货到货不生成移动单 —— 采购到货（arr1）是唯一实物事实，
    # 交付腿由下方 tr1 移交承担（设计稿 §3 / §6）。
    # ⚠️ 这条演示数据现在代表「纯供货手工到货」，与自动反推生成的单据形态不同；
    #    D4 会按 B4 路线重置三库并用真实接口回放重建流程数据。

    tr1 = models.TransferRecord(
        contract_id=sc.id, shipment_id=sa1.id, from_warehouse_id=wh_main.id,
        to_warehouse_id=wh_cust.id, qty=50, transfer_date=_d("2026-02-12"), handler="王工",
    )
    db.add(tr1); await db.flush()
    s_item1.transferred_qty = Decimal("50")
    await warehouse_service.create_movement_from_transfer(db, tr1, admin_id)

    # 9) 库存销售：先有历史采购入库，再出库到客户仓（无供应商、无匹配）
    po2 = models.PurchaseOrder(
        contract_id=pc.id, item_id=p_item2.id, order_no="PO-002", qty=20,
        order_date=_d("2026-02-04"), deliver_to_warehouse_id=wh_main.id,
        from_warehouse_id=sup_wh_id,
    )
    db.add(po2); await db.flush()
    p_item2.ordered_qty = Decimal("20")
    arr2 = models.PurchaseArrival(
        contract_id=pc.id, item_id=p_item2.id, arrival_no="AR-002", qty=20,
        arrival_date=_d("2026-02-05"), warehouse_id=wh_main.id,
        from_warehouse_id=sup_wh_id,
        # P2b 双写（这是**手工**采购入库：无供货来源，故 supply_shipment_id 仍为 NULL）
        order_no="PO-002", purchase_order_id=po2.id,
    )
    db.add(arr2); await db.flush()
    p_item2.arrived_qty = Decimal("20")
    await warehouse_service.create_movement_from_purchase_arrival(db, arr2, admin_id)

    so2 = models.SupplyShipment(
        contract_id=sc.id, item_id=s_item2.id, shipment_no="SO-002", kind="order", qty=5,
        shipment_date=_d("2026-02-20"), receiver="客户仓库", created_by=admin_id,
        to_warehouse_id=wh_cust.id, fulfillment="stock",
    )
    db.add(so2); await db.flush()
    # 库存销售不产生到货单（货早已在我方仓）⇒ 移交直接引用下单行。
    # v7（2026-12-15）：sellable_qty 已退役（迁移 0037 清零），不再写入；本行已到货 5
    # 来自下方 sa3（直供采购供货的到货单，有采购来源 arr3），已下单 10 = so2(5)+so3(5)，
    # 已到货 5 与已移交 5 持平（数量链 arrived_qty >= transferred_qty）。
    s_item2.delivered_qty = Decimal("10"); s_item2.arrived_qty = Decimal("5")
    tr2 = models.TransferRecord(
        contract_id=sc.id, shipment_id=so2.id, from_warehouse_id=wh_main.id,
        to_warehouse_id=wh_cust.id, qty=5, transfer_date=_d("2026-02-21"), handler="李工",
    )
    db.add(tr2); await db.flush()
    s_item2.transferred_qty = Decimal("5")
    await warehouse_service.create_movement_from_transfer(db, tr2, admin_id)

    # 10) 直供：供应商仓 → 客户仓，一张移动单，无移交
    so3 = models.SupplyShipment(
        contract_id=sc.id, item_id=s_item2.id, shipment_no="SO-003", kind="order", qty=5,
        shipment_date=_d("2026-02-25"), created_by=admin_id,
        to_warehouse_id=wh_cust.id, fulfillment="purchase",
    )
    db.add(so3); await db.flush()
    po3 = models.PurchaseOrder(
        contract_id=pc.id, item_id=p_item2.id, order_no="PO-003", qty=5,
        order_date=_d("2026-02-25"), deliver_to_warehouse_id=wh_cust.id,
        from_warehouse_id=sup_wh_id,
        # P2b/2d：直供单的供货来源；整件采购
        supply_shipment_id=so3.id,
    )
    db.add(po3); await db.flush()
    p_item2.ordered_qty = Decimal("25")
    arr3 = models.PurchaseArrival(
        contract_id=pc.id, item_id=p_item2.id, arrival_no="AR-003", qty=5,
        arrival_date=_d("2026-02-26"), warehouse_id=wh_cust.id,
        from_warehouse_id=sup_wh_id,
        # P2b 双写：直供到货同样落外键 + 单号快照
        order_no="PO-003", purchase_order_id=po3.id,
    )
    db.add(arr3); await db.flush()
    p_item2.arrived_qty = Decimal("25")
    await warehouse_service.create_movement_from_purchase_arrival(db, arr3, admin_id)
    sa3 = models.SupplyShipment(
        contract_id=sc.id, item_id=s_item2.id, shipment_no="SA-003", kind="arrive", qty=5,
        shipment_date=_d("2026-02-26"), created_by=admin_id,
        parent_shipment_id=so3.id, order_no="SO-003", to_warehouse_id=wh_cust.id,
    )
    db.add(sa3); await db.flush()
    # v6：直供同样以采购到货（arr3）为唯一实物事实，供货到货 sa3 不生成移动单。
    # `arr3.supply_shipment_id` 是旧反向联动留下的展示快照，仅为历史数据兼容保留，
    # 不再承载「两边共用同一张移动单」的语义。
    arr3.supply_shipment_id = sa3.id
    await db.flush()

    # 11) 仓库调拨（我方仓 → 我方仓，两步）
    mv_t = await warehouse_movement.create_movement(
        db, movement_type="transfer", mode="two_step",
        from_warehouse_id=wh_main.id, to_warehouse_id=wh2.id,
        items=[{"material_id": m2.id, "qty": 3}], user_id=admin_id,
        remark="演示：主仓 → 备用仓",
    )
    await warehouse_movement.ship_movement(db, mv_t.id, admin_id)
    await warehouse_movement.receive_movement(db, mv_t.id, admin_id)
    # 12) 盘点（已审核、账实一致，仅作演示入口）
    st = models.WhStocktakeOrder(
        order_no="ST-001", warehouse_id=wh_main.id, status=STOCKTAKE_POSTED,
        scope_type="all", total_items=1, diff_items=0, posted_by=admin_id,
    )
    db.add(st)

    # 13) 1 供货 → N 采购（母项匹配）：一条供货需求匹配两张采购单
    so4 = models.SupplyShipment(
        contract_id=sc.id, item_id=s_item1.id, shipment_no="SO-004", kind="order", qty=10,
        shipment_date=_d("2026-03-02"), created_by=admin_id,
        to_warehouse_id=wh_main.id, fulfillment="purchase",
    )
    db.add(so4); await db.flush()
    pc2_no = await allocate_no(db, "PC")
    pc2 = models.PurchaseContract(
        contract_no=pc2_no, supplier_id=sup.id, sign_date=_d("2026-03-01"),
        status=CONTRACT_ACTIVE, created_by=admin_id,
    )
    db.add(pc2); await db.flush()
    pi_a = models.PurchaseItem(
        contract_id=pc2.id, material_id=m1.id, name=m1.name, spec=m1.spec,
        unit=m1.unit, planned_qty=20, unit_price=1500, tax_rate=0.13,
    )
    pi_b = models.PurchaseItem(
        contract_id=pc2.id, material_id=m2.id, name=m2.name, spec=m2.spec,
        unit=m2.unit, planned_qty=20, unit_price=42000, tax_rate=0.13,
    )
    db.add_all([pi_a, pi_b]); await db.flush()
    pc2.signed_amount = _exact_total([pi_a, pi_b])
    po_a = models.PurchaseOrder(
        contract_id=pc2.id, item_id=pi_a.id, order_no="PO-004", qty=5,
        order_date=_d("2026-03-02"), deliver_to_warehouse_id=wh_main.id,
        from_warehouse_id=sup_wh_id,
        # P2b 双写：1 供货 → N 采购时，两张采购单**各自**指向同一张供货单
        # （`purchase_orders.supply_shipment_id` 是 N:1，允许多对一）
        supply_shipment_id=so4.id,
    )
    db.add(po_a); await db.flush()
    # v7：联动采购必须同物料，pi_b（另一种物资）不再造组件采购单
    pi_a.ordered_qty = Decimal("5"); pi_b.ordered_qty = Decimal("0")

    # 10) 收付款 + 支付匹配
    db.add(models.SupplyCollection(contract_id=sc.id, collection_no="RC-001", amount=100000, collect_date=_d("2026-03-01"), payer="示例政企客户", method="电汇"))
    db.add(models.PurchasePayment(contract_id=pc.id, payment_no="PY-001", amount=75000, pay_date=_d("2026-03-05"), payee="示例设备供应商", method="电汇"))
    p_item1.paid_amount = Decimal("75000")
    await db.flush()
    coll = await db.scalar(select(models.SupplyCollection).where(models.SupplyCollection.collection_no == "RC-001"))
    pay = await db.scalar(select(models.PurchasePayment).where(models.PurchasePayment.payment_no == "PY-001"))
    # 上面刚 add + flush 过这两条，查回来必然存在（R-0320）
    assert coll is not None and pay is not None, "演示种子前置缺失：收付款记录未落库"
    db.add(models.PaymentMatch(collection_id=coll.id, payment_id=pay.id, matched_amount=75000, note="回款覆盖采购付款", created_by=admin_id))
    await db.commit()
    print("已创建演示采购下单/到货、供货发货/到货/移交、收付款与支付匹配。")

    # 14) 套装（BOM）演示场景（2026-11-07 批 5）
    # 本次随 seed 一并执行：建新库（`--demo-light`）时自动带上演示 BOM 数据。
    await _seed_demo_kit_bom(db, admin_id)


async def _get_or_create_material(db: AsyncSession, code: str, **fields) -> tuple:
    """按编码取物资；不存在才建。返回 (material, created)。

    ⚠️ 幂等粒度必须是**单个物料**，不能像旧实现那样「见到 A 就整段跳过」——
    否则老库（已有 A/B/C/D）永远补不进后加的演示物料（如 M-KIT-E）。
    """
    m = await db.scalar(select(models.Material).where(models.Material.code == code))
    if m is not None:
        return m, False
    m = models.Material(code=code, **fields)
    db.add(m)
    await db.flush()
    return m, True


async def _seed_demo_kit_bom(db: AsyncSession, admin_id: Optional[int]) -> None:
    """三层套装 + 共享子件演示（幂等，按物料编码逐个 get_or_create）。

    结构：
    - A（盆栽，成品）← B（花盆）×1 + C（花苗）×1；B（半成品）← D（育苗土）×2；
    - E（双株盆栽，成品）← B ×1 + C ×2；
    - 于是 A 与 E **共用** B、C，可配套视图能直接演示「共享子件按产品独立计算」（设计 §4.2）。

    口径（与设计 §4 / §6 一致）：
    - **只给叶子 D、C 建库存**；B 是"半成品但无库存"⇒ 可配套数会展开到 D；
    - **成品 A/E 不建库存**（它们永远只是可配套数派生，移交时才在事务内瞬时产出）；
    - 库存只在**叶子物料本次新建**时补一次，老库重跑不会重复入库。
    """
    sup = await db.scalar(select(models.Supplier).where(models.Supplier.code == "S001"))
    wh_main = await db.scalar(select(models.Warehouse).where(models.Warehouse.code == "WH001"))
    if sup is None or wh_main is None:
        return
    sup_wh_id = await warehouse_service._supplier_warehouse(db, sup.id)

    plant, _ = await _get_or_create_material(
        db, "M-KIT-A", name="演示盆栽（成品）", spec="套装演示",
        brand="演示", unit="套", category="演示")
    pot, _ = await _get_or_create_material(
        db, "M-KIT-B", name="演示花盆（半成品）", spec="套装演示",
        brand="演示", unit="个", category="演示")
    flower, flower_created = await _get_or_create_material(
        db, "M-KIT-C", name="演示花苗（叶子）", spec="套装演示",
        brand="演示", unit="株", category="演示")
    soil, soil_created = await _get_or_create_material(
        db, "M-KIT-D", name="演示育苗土（叶子）", spec="套装演示",
        brand="演示", unit="kg", category="演示")
    double, _ = await _get_or_create_material(
        db, "M-KIT-E", name="演示双株盆栽（成品）", spec="套装演示",
        brand="演示", unit="套", category="演示")

    bom_rows = [
        (plant.id, pot.id, 1, "1 盆栽 = 1 花盆"),
        (plant.id, flower.id, 1, "1 盆栽 = 1 花苗"),
        (pot.id, soil.id, 2, "1 花盆 = 2kg 育苗土（三层：盆栽→花盆→育苗土）"),
        # E 与 A 共用 B、C：可配套视图按产品独立计算，直接演示共享子件（§4.2）
        (double.id, pot.id, 1, "1 双株盆栽 = 1 花盆"),
        (double.id, flower.id, 2, "1 双株盆栽 = 2 花苗"),
    ]
    rows = (await db.execute(select(models.MaterialBom.product_material_id,
                                    models.MaterialBom.component_material_id))).all()
    existing = {(int(p), int(c)) for p, c in rows}
    for pid, cid, qty, remark in bom_rows:
        if (int(pid), int(cid)) in existing:
            continue
        db.add(models.MaterialBom(product_material_id=pid, component_material_id=cid,
                                  qty_per=qty, remark=remark))
    await db.flush()

    # 叶子建库存（供应商仓 → 我方主仓）；B/成品不建 ⇒ 演示"展开到 D"
    stock_items = []
    if soil_created:
        stock_items.append({"material_id": soil.id, "qty": 100, "unit_cost": 2})
    if flower_created:
        stock_items.append({"material_id": flower.id, "qty": 40, "unit_cost": 8})
    if stock_items:
        await warehouse_movement.create_movement(
            db, movement_type="procurement", mode="one_step",
            from_warehouse_id=int(sup_wh_id), to_warehouse_id=int(wh_main.id),
            items=stock_items,
            user_id=admin_id, remark="演示：套装组件到货（育苗土/花苗）",
        )
    await db.commit()
    print("已创建套装演示：A（盆栽）← 花盆×1 + 花苗×1，E（双株）← 花盆×1 + 花苗×2，"
          "花盆 ← 育苗土×2（A/E 共用花盆与花苗，成品不建库存）")


# ------------------------- --demo 快照模式（2026-11-11 P2e 口径） -------------------------
# 口径：`--demo` = 演示规范集（内容源 = `--demo-light`），**不再等于 dev 库现状**；
#   快照 = fixtures/demo_snapshot/sunshinerose_demo.sql（入库 git，新克隆/新机器直接可用；
#   不进公开仓、进私有镜像），`--demo` = TRUNCATE 快照覆盖的全部表 + 按 FK 拓扑序原样灌回。
#   dev 备份改走 pg_dump / scripts/backup_*.sh。
# 🔴 2026-10-24 修正：`fixtures/` 已进镜像（.dockerignore 不再排除 + Dockerfile 显式 COPY）
#    ⇒ 容器内 `docker exec <容器> python -m app.seed --demo` 可直接用；
#    快照缺失是**缺文件**问题，与「是否 dev 现状」无关。
#    公开仓镜像不含快照（走 overrides/Dockerfile），那边 `--demo` 报缺失属预期。
#
# 设计要点：
#  · **幂等且是精确复刻**（不是合并）：先清再灌 ⇒ 重复执行结果一致，
#    目标库里多出来的行也会被清掉（连 users / print_templates / numbering_templates /
#    app_settings 都以快照为准 —— 这正是「给成现在这样」的语义）。
#  · **不关约束**：导出脚本已按 FK 拓扑序输出，导入即校验数据一致性（无需超级用户）。
#  · **fail-closed 防御**：表名从文件注释解析后，必须与 pg_tables 对得上且不在排除清单，
#    才允许 TRUNCATE —— 防手改文件注入 DDL；语句不是「一行一条完整 SQL」即报错。
#  · 文件格式契约（与 scripts/export_demo_snapshot.py **同源，改一边必须改另一边**）：
#    每个非注释行 = 一条完整 SQL（行尾 `;`）；表清单取 `-- {table}: N 行` 注释
#    （**含 0 行表** —— 空表也要清，才能让目标库与快照完全一致（不多不少））。
SNAPSHOT_FILE = Path(__file__).resolve().parent.parent / "fixtures" / "demo_snapshot" / "sunshinerose_demo.sql"

#: 不进快照的表（与导出脚本 EXCLUDE_TABLES 一致，理由见该脚本 docstring）：
#: alembic_version = 迁移状态（灌它会让「库处于哪个 head」说谎）；
#: ip_login_failures = 登录失败噪音（运行期垃圾，非演示数据）。
#: 快照**不得包含**的表（灌入前的校验闸门）。
#: ⚠️ 与 `scripts/export_demo_snapshot.py::EXCLUDE_TABLES` 是**双真源**，增删必须两处同步。
#: 2026-10-30 补齐：派生表（amount_events / change_log / audit_tx）由触发器在灌入时重建，
#: 带进快照会重复记账（金额恒等式翻倍）；audit_archive_config 含 Fernet 密文，不该进 git。
SNAPSHOT_EXCLUDE_TABLES: tuple = (
    "alembic_version",
    "ip_login_failures",
    "rate_limit_windows",
    "amount_events",
    "change_log",
    "audit_tx",
    "audit_archive_config",
    "audit_archive_runs",
)

_SNAPSHOT_TABLE_COMMENT_RE = re.compile(r"^-- ([a-z_][a-z0-9_]*): \d+ 行$")


def _parse_demo_snapshot(path: Path) -> tuple:
    """解析快照文件 ⇒ (表清单, SQL 语句清单)。格式契约见上方注释。"""
    tables: List[str] = []
    stmts: List[str] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("--"):
            m = _SNAPSHOT_TABLE_COMMENT_RE.match(line)
            if m:
                tables.append(m.group(1))
            continue
        if line in ("BEGIN;", "COMMIT;"):
            continue  # 事务由 SQLAlchemy 会话统一管理（整包灌入，要么全成要么全不成）
        if not line.endswith(";"):
            raise RuntimeError(
                f"demo 快照格式损坏：{path.name} 第 {lineno} 行不是完整 SQL 语句"
                "（每行必须行尾带分号）——文件被手改过？请重跑 "
                "python scripts/export_demo_snapshot.py 重新生成。"
            )
        stmts.append(line[:-1])
    return tables, stmts


async def _load_demo_snapshot(db: AsyncSession) -> None:
    """`--demo`：把演示规范集快照灌入当前库（TRUNCATE + 原样 INSERT，幂等）。

    ✅ **2026-10-30 起：快照已含 `number_allocations`，无需任何手工回填**
    --------------------------------------------------------------------
    旧快照（2026-10-24 版，59 表）生成时还没有 `number_allocations`（迁移 `0095`，10-29），
    而 `--reset` 会清它 ⇒ 当时恢复后 `check_number_registry.py` 报 14 项「缺登记」，
    必须手工重放 `_backfill_sql()`。

    本快照已刷新为 2026-10-30 版（60 表 / 309 行，覆盖到迁移 `0104`），**自带 49 行登记**；
    已在一个全新空库验证：`alembic upgrade head` → `seed --demo` →
    `check_qty_invariants` **18 项 0 破损** / `check_number_registry` **干净**，全程零手工步骤。

    顺带说明为什么 `amount_events` / `change_log` **不在**快照里（见 `SNAPSHOT_EXCLUDE_TABLES`）：
    它们是触发器的产物，灌入业务行时自动重建（实测 3 条 / 219 条）——
    放进快照反而会与触发器重复记账（金额事件 Σdelta 翻倍，恒等式直接破）。
    """
    if not SNAPSHOT_FILE.exists():
        raise SystemExit(
            f"demo 快照缺失：{SNAPSHOT_FILE}\n"
            "  新克隆应自带该文件（已入库 git）；dev 机刷新："
            "python scripts/export_demo_snapshot.py"
        )
    tables, stmts = _parse_demo_snapshot(SNAPSHOT_FILE)
    if not tables or not stmts:
        raise RuntimeError(f"demo 快照为空或损坏：{SNAPSHOT_FILE}")

    # 防御：表名必须真实存在（public schema）且不在排除清单
    rows = await db.execute(text(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    ))
    existing = {r[0] for r in rows}
    bad = [t for t in tables if t in SNAPSHOT_EXCLUDE_TABLES or t not in existing]
    if bad:
        raise RuntimeError(
            f"demo 快照含非法表名（不存在或属排除清单 {SNAPSHOT_EXCLUDE_TABLES}）：{bad}"
            " —— 文件被手改过？请重跑 python scripts/export_demo_snapshot.py"
        )

    quoted = ", ".join(f'"{t}"' for t in tables)
    await db.execute(text(f"TRUNCATE {quoted} RESTART IDENTITY CASCADE"))
    for stmt in stmts:
        await db.execute(text(stmt))
    await db.commit()
    print(f"已灌入 demo 快照：{len(tables)} 张表 / {len(stmts)} 条语句"
          f"（{SNAPSHOT_FILE.name}，演示规范集；含 users/权限模板/打印与编号模板/app_settings）")
    # 快照是**某一时刻**的导出：权限码演进后（如 2026-12-02 拆出 material:*），
    # 快照里的 admin 会缺新码 —— 实测灌入后 admin 缺 material:write，管理员自己都建不了物料。
    # admin 必须恒为全量，故灌完快照后强制补齐（幂等；只动 admin，不碰演示角色）。
    await _restore_admin_full_permissions()


async def _restore_admin_full_permissions() -> None:
    """把 admin 的权限补成 `_CATALOG` 全量（快照灌入后调用）。

    ⚠️ 只补 admin。demo1~4 的权限是**演示岗位裁剪**过的，补齐会破坏演示语义。
    """
    from .permissions import VALID_PERMISSION_CODES

    async with SessionLocal() as db:
        admin = await db.scalar(select(models.User).where(models.User.username == "admin"))
        if admin is None:
            return
        cur = set(admin.permissions or [])
        full = set(VALID_PERMISSION_CODES)
        if cur != full:
            admin.permissions = sorted(full)
            await db.commit()
            print(f"  ↻ 已补全新 admin 权限（+{len(full - cur)} 项：{sorted(full - cur)}）")

async def _seed(reset: Optional[bool] = None, demo: Optional[bool] = None,
                demo_light: Optional[bool] = None) -> None:
    """执行种子数据初始化。

    Args:
        reset: 是否先清空再重建。None 表示从命令行参数 `--reset` 推断。
        demo: 是否灌入演示规范集快照。None 表示从命令行参数 `--demo` 推断。
        demo_light: 是否注入轻量演示主数据与业务全链路（旧 `--demo` 语义）。
            None 表示从命令行参数 `--demo-light` 推断。
    """
    if reset is None:
        reset = _want_reset()
    if demo is None:
        demo = _want_demo()
    if demo_light is None:
        demo_light = _want_demo_light()
    _validate_demo_flags(demo, demo_light)

    # 建表由调用方（`main()` → `run_migrations()`）完成；本函数只灌数据。
    async with SessionLocal() as db:
        # 0) --reset：在任何 seed 动作之前清空演示数据
        #    （仅 print_templates/numbering_templates/app_settings 保留；categories 会被清）
        if reset:
            await _reset_data(db)

        # 0.5) --demo 快照模式：灌入演示规范集快照（TRUNCATE + 原样 INSERT）。
        #      刻意放在「演示账号兜底」**之前** —— 快照自带 users/permission_templates，
        #      先灌快照 ⇒ 下面的补空权限逻辑对快照账号是 no-op，admin 自检校验的
        #      也正是快照里的 admin（快照缺 admin / 缺权限会直接红，不会静默产出
        #      不可用的演示库）。
        if demo:
            await _load_demo_snapshot(db)

        # 1~2) 权限与角色表已随 RBAC 中间层删除，无需再建 —— 权限直接内联到账号上。

        # 3) 演示账号（⚠️ 账号名**不代表岗位**：2026-11-13 使用者定调，早期 sales/purchase/
        #    finance/viewer 只是随手取的，已统一为 demo1..demo4。每个账号的能力见
        #    app/permissions.py::DEFAULT_USER_PERMISSIONS 的注释，不要再按名字推岗位。）
        #    密码统一 >= 8 位，与 schemas.MIN_PASSWORD_LENGTH 口径一致，
        #    否则演示账号自己都过不了「本人改密 / 管理员重置」的长度校验。
        demo_users = [
            ("admin", "系统管理员", "admin@example.com", "admin123", "admin"),
            ("demo1", "演示账号 1", "demo1@example.com", "demo1123", "demo1"),
            ("demo2", "演示账号 2", "demo2@example.com", "demo2123", "demo2"),
            ("demo3", "演示账号 3", "demo3@example.com", "demo3123", "demo3"),
            ("demo4", "演示账号 4", "demo4@example.com", "demo4123", "demo4"),
        ]
        for username, full_name, email, pwd, preset in demo_users:
            existing = await db.scalar(select(models.User).where(models.User.username == username))
            # strict=False：预置集合本就来自 _CATALOG，这里只是顺手归一成「去重 + 字典序」，
            # 与迁移 SQL、API 写入三方口径统一。
            perms = normalize_permissions(DEFAULT_USER_PERMISSIONS.get(preset, []), strict=False)
            if not existing:
                db.add(models.User(
                    username=username, full_name=full_name, email=email,
                    hashed_password=hash_password(pwd), permissions=perms, is_active=True,
                ))
                print(f"已创建账号：{username} / {pwd}（权限 {len(perms)} 项）")
            # ⚠️ 2026-11-09 删除「既有账号权限为空 ⇒ 补默认权限」的分支：那服务的是
            #    去角色化迁移把演示账号权限清空的旧库。新库不存在该状态，且该分支会
            #    覆盖管理员在界面上主动清空的权限（把「这个人已停权」悄悄改回来）。
            #    需要重置演示账号请显式 `python -m app.seed --reset`。
        await db.commit()

        # 记录创建人（admin 真实 id，避免硬编码 1 在开启外键的库上触发 FK 违例；
        # 供 --demo-light 演示业务数据与权限模板的 created_by 使用）
        admin_user = await db.scalar(select(models.User).where(models.User.username == "admin"))
        admin_id = admin_user.id if admin_user else None

        # 兜底自检：seed 之后必须存在可用管理员，否则整套演示数据没人管得了。
        if admin_user and ADMIN_CODE not in (admin_user.permissions or []):
            raise RuntimeError(
                f"seed 异常：admin 账号缺少 {ADMIN_CODE} 权限，"
                f"请检查 app/permissions.py::DEFAULT_USER_PERMISSIONS['admin']。"
            )

        # 3.5) 系统内置权限模板（2026-08-31）：预置 4 个常用模板，新建用户时一键填充。
        #     name 存在即跳过（**绝不覆盖**管理员在界面上调整过的模板权限）；
        #     权限集合与演示账号同源（DEFAULT_USER_PERMISSIONS），避免双源漂移。
        #     与迁移 0044 的预置共享同一实现（ensure_system_permission_templates）：
        #     建库时 0044 已预置 4 个模板，此处重跑 seed 只是幂等 no-op。
        created_tpls = await ensure_system_permission_templates(db)
        for _n in created_tpls:
            print(f"已创建系统权限模板：{_n}")

        # 4~11) 轻量演示主数据与业务全链路 —— **仅 --demo-light 模式注入**
        #      默认模式下往来单位/物资主数据与业务单据均由用户在界面手工维护，
        #      seed 不创建；但 `--reset` 会清掉它们（已登记 _RESET_TABLES，2026-09-10 拍板）。
        #      ⚠️ 2026-10-22：原 `--demo` 语义已平移至 `--demo-light`（`--demo` 改灌快照）。
        if demo_light:
            # 4) 演示往来单位与物资
            if not await db.scalar(select(models.Customer).where(models.Customer.code == "C001")):
                db.add(models.Customer(code="C001", name="示例政企客户", contact="张总", phone="13800000000", address="北京市"))
                await db.commit()
            if not await db.scalar(select(models.Supplier).where(models.Supplier.code == "S001")):
                db.add(models.Supplier(code="S001", name="示例设备供应商", contact="李经理", phone="13900000000", address="深圳市"))
                await db.commit()
            mats = [
                ("M001", "核心交换机", "48口", "华为", "台", "网络设备"),
                ("M002", "机架服务器", "2U", "戴尔", "台", "服务器"),
                ("M003", "六类网线", "305m/箱", "康普", "箱", "线缆"),
            ]
            for code, name, spec, brand, unit, cat in mats:
                existing = await db.scalar(select(models.Material).where(models.Material.code == code))
                if not existing:
                    db.add(models.Material(code=code, name=name, spec=spec, brand=brand, unit=unit,
                                           category=cat))
                # ⚠️ 2026-11-09 删除「既有物资 brand/category 为空 ⇒ 回填」的分支：
                #    那服务的是"早期没有品牌/类别字段"的旧库。新库由上面一次写全，
                #    重跑 seed 不应改动用户已编辑过的主数据。
                # 另：物资主数据的 cate1~4 列已于 2026-09-12 移除（见 models/master.py）。
            await db.commit()

            # 4.1) 物资分类主数据（4 级分类）始终由用户在「分类」页面手工维护，
            #      即使 --demo-light 也不创建它；⚠️ 但 `--reset` **会**清空 categories
            #      （2026-09-22 `R-0089` 起已登记进 _RESET_TABLES，且 seed 不重建）。

            # 5~10) 演示业务全链路
            await _seed_demo_business(db, admin_id)

            # 11) 资料库演示内容（D-18）：示例标签树 + 示例文件（测试会话自动跳过）
            await _seed_demo_library(db, admin_id)

            # ⚠️ 2026-10-18 起**不再注入调试管理演示数据**（对齐 dev 库：dev 无此数据）。
            #    原 `_seed_demo_commissioning`（v2.1 T04，PRJ-A-2026 那一套）已删除，
            #    改由测试侧自建（`tests/_commissioning_demo.py`）；`--reset` 仍会清空
            #    调试管理表（见 _RESET_TABLES），只是不再重建。


def main():
    import asyncio
    reset = _want_reset()
    demo = _want_demo()
    demo_light = _want_demo_light()
    _validate_demo_flags(demo, demo_light)
    if reset:
        # 二次确认（CLI 专用）：先展示风险清单 + 真实行数，再要求逐字输入 RESET。
        # ⚠️ 统计用独立临时引擎（见 _count_reset_targets），不触碰全局引擎的连接池。
        _print_reset_warning(asyncio.run(_count_reset_targets()))
        _require_reset_confirmation()
        print("[--reset] 重置模式：将先清空演示数据（仅保留 print_templates/"
              "numbering_templates/app_settings；⚠️ categories 会被清空），再从零重建。")
    if demo:
        print("[--demo] 快照模式：将清空并灌入演示规范集快照"
              "（fixtures/demo_snapshot/sunshinerose_demo.sql；含 users / 权限模板 / "
              "打印与编号模板 / app_settings 在内的全部快照表都先清空再灌回）。")
    elif demo_light:
        print("[--demo-light] 演示模式：将额外注入演示主数据与业务全链路。")
    # 建库/迁移**唯一**走 Alembic（2026-11-09 起；原 `init_db` 已删）。
    # ⚠️ 必须放在这里、不能放进 `_seed`：alembic 的 env.py 内部自己 `asyncio.run`，
    #    在 `_seed` 的运行中事件循环里调用会直接抛 "cannot be called from a running event loop"。
    run_migrations()
    asyncio.run(_seed(reset=reset, demo=demo, demo_light=demo_light))
    print("种子数据初始化完成。")


if __name__ == "__main__":
    main()
