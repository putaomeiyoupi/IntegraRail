# -*- coding: utf-8 -*-
"""多调试阶段（v3.0）：四张新表 + records.stage_id + 四件幂等回填

Revision ID: f5a6b7c8d9e0
Revises: e3f4a5b6c7d8
Create Date: 2026-09-29

真源
----
设计定稿 = ``docs/system_design_commissioning.md`` **§12**（v3.0，六点定稿 + 四轮口径确认）；
实施推演 = ``docs/COMMISSIONING_STAGES_PSEUDOCODE.md``；需求树 = **``R-0161``**。
⚠️ 本节**推翻 §11 的 D2 与 §11.7 全部落地形态**；冲突一律以 §12 为准。

本迁移 = §12.8 的 **刀 1（数据层）**。落点= §12.2「六个落点」的其中 5 个 + §12.7 四件回填。

新建四张表
----------
  1. ``commissioning_stages``                 阶段字典（**项目级**；唯一 ``(project_id, name)``）。
     前置关系**就挂在本行上**（``sort_prev`` + ``depend_mode``）—— §12.3「每个阶段各自可配」。
  2. ``commissioning_device_stage_states``    「设备 × 阶段」结论（懒创建；唯一 ``(device_id, stage_id)``）。
     ⚠️ ``status`` 只有 ``pending/passed/failed`` —— **``blocked`` 不落库**（§12.2）：
     它是「被前置挡住」的**派生显示态**，可由 stage_states + sort_prev 推出 ⇒ 落库即成第二真源。
  3. ``user_project_stage_permission``       阶段级授权（§12.5：**写权限的特化**，不是并列第二套）。
     ⚠️ ``access`` 列**保留但本轮恒写 'write'**（读侧不受约束，绝不在读侧读它）。
  4. ``commissioning_stage_audit``           阶段审计（append-only；§12.10.3 拍板 = **读法甲**）。
     承载 `sort/depend/create/update/deactivate/skip/delete/reopen` 八类事件；`device_id`（A1 补）
     用于追「哪台设备被跳阶段 / 被重开」。

扩一列
------
  ``commissioning_records.stage_id`` —— 记录能分出阶段。**可空但回填**（见回填 #2）。

四件幂等回填（§12.7「四件必做」）
--------------------------------
  #1 **建默认阶段**：每个已有项目根补一条 `name='单机调试'` / `sort_order=1`。
  #2 **记录回填**：存量 ``commissioning_records`` 挂到其设备所属项目的**第一个启用阶段**
     （使用者 09-29 拍板「回填到第一阶段」）。不回填 ⇒ 历史记录在阶段视图里**消失**。
  #3 **用户回填**：全部存量活跃、非 admin、且持 ``commissioning:write`` 的用户
     补 **全部启用阶段** 的写授权。⚠️ **这是唯一一次批量授权**（§12.5 二次定案：此后
     永不自动继承，含新用户）。不补 ⇒ 上线即全员停调（生产事故）。
  #4 **项标签回填**：存量 ``commissioning_templates.items`` / ``devices.items`` 的每条
     补 ``stages`` = **其所属项目第一个启用阶段的 id**（§12.9 A-1 选 (a)，与 #2 同口径）。
     ⚠️ 与 #2 是**两件事**（#2 动记录、#4 动项标签），别混。
     ⚠️ 只补 ``items``，**不动 preconditions** —— 前置条件不参与阶段过滤（§12.2 落点 3 只提 items）。

幂等性
------
全部 ``IF NOT EXISTS`` / ``ON CONFLICT DO NOTHING`` / ``WHERE ... IS NULL`` 条件更新 ⇒
可重复执行。历史库若已由 ``app/database.py::init_db`` 的 ``create_all`` 先建过新表，本迁移为 no-op。

⚠️ **命名必须与 SQLAlchemy 默认一致**（否则被对象差分守卫 ``test_alembic_migration.py`` 抓出）：
   · PK = ``<表名>_pkey``；FK 两侧都必须显式 ``name=`` 且**逐字一致**；
   · 单列 UNIQUE 由 PG 命名为 ``<表名>_<列>_key``（与模型 ``unique=True`` 的 create_all 产物同名）；
   · 组合 UNIQUE 走模型 ``UniqueConstraint(name=...)`` 的具名 ⇒ 迁移侧同名。

⚠️ **``commissioning_stages`` / ``commissioning_stage_audit`` 有 ``updated_at``**
   ⇒ 必须同步进 ``app/database.py::_AUDIT_UPDATED_AT_TABLES``（否则触发器只在迁移库有、
   新库 create_all 有列无触发器 ⇒ 两侧 triggers 类目差分报红）。
   ⚠️ ``commissioning_device_stage_states`` / ``user_project_stage_permission`` **都有** updated_at
   （前者随结论更新、后者随授权更新）—— 同样进该清单。
   ⚠️ ``commissioning_stage_audit`` 是 **append-only** ⇒ **不进** 该清单（与 ``print_logs`` 同族）。
"""
from alembic import op

revision = "f5a6b7c8d9e0"
down_revision = "e3f4a5b6c7d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------ #
    # 1. commissioning_stages —— 阶段字典（项目级）
    # ------------------------------------------------------------------ #
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS commissioning_stages (
            id SERIAL PRIMARY KEY,
            project_id INTEGER NOT NULL,
            name VARCHAR(200) NOT NULL,
            code VARCHAR(50),
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_active BOOLEAN NOT NULL DEFAULT true,
            sort_prev INTEGER,
            depend_mode VARCHAR(10) NOT NULL DEFAULT 'soft',
            remark TEXT,
            created_by INTEGER,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_cstg_project
                FOREIGN KEY (project_id) REFERENCES project_nodes (id) ON DELETE RESTRICT,
            CONSTRAINT fk_cstg_sort_prev
                FOREIGN KEY (sort_prev) REFERENCES commissioning_stages (id) ON DELETE RESTRICT,
            CONSTRAINT fk_cstg_created_by
                FOREIGN KEY (created_by) REFERENCES users (id),
            CONSTRAINT uq_cstg_project_name UNIQUE (project_id, name),
            CONSTRAINT ck_cstg_depend_mode
                CHECK (depend_mode IN ('hard', 'soft', 'warn'))
        )
        """
    )
    # ⚠️ 索引名/集合必须与 ORM 元数据（``index=True`` 或 ``Index(...)``）**逐字一致**，
    #    否则 ``test_alembic_migration.py`` 的 indexes 类目差分报红。
    #    ⇒ ``commissioning_stages`` 侧只有这两条（``is_active`` **没有** index=True，别多加）。
    op.execute("CREATE INDEX IF NOT EXISTS ix_commissioning_stages_project_id ON commissioning_stages (project_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_commissioning_stages_sort_prev ON commissioning_stages (sort_prev)")

    # ------------------------------------------------------------------ #
    # 2. commissioning_device_stage_states —— 「设备 × 阶段」结论（懒创建）
    # ------------------------------------------------------------------ #
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS commissioning_device_stage_states (
            id SERIAL PRIMARY KEY,
            device_id INTEGER NOT NULL,
            stage_id INTEGER NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            remark TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_cdss_device
                FOREIGN KEY (device_id) REFERENCES devices (id) ON DELETE CASCADE,
            CONSTRAINT fk_cdss_stage
                FOREIGN KEY (stage_id) REFERENCES commissioning_stages (id) ON DELETE RESTRICT,
            CONSTRAINT uq_cdss_device_stage UNIQUE (device_id, stage_id),
            CONSTRAINT ck_cdss_status
                CHECK (status IN ('pending', 'passed', 'failed'))
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_commissioning_device_stage_states_device_id "
               "ON commissioning_device_stage_states (device_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_commissioning_device_stage_states_stage_id "
               "ON commissioning_device_stage_states (stage_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_cdss_status ON commissioning_device_stage_states (status)")

    # ------------------------------------------------------------------ #
    # 3. user_project_stage_permission —— 阶段级授权（写权限的特化）
    # ------------------------------------------------------------------ #
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_project_stage_permission (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            stage_id INTEGER NOT NULL,
            access VARCHAR(8) NOT NULL DEFAULT 'write',
            granted_by INTEGER NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_upsp_user
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
            CONSTRAINT fk_upsp_stage
                FOREIGN KEY (stage_id) REFERENCES commissioning_stages (id) ON DELETE RESTRICT,
            CONSTRAINT fk_upsp_granted_by
                FOREIGN KEY (granted_by) REFERENCES users (id),
            CONSTRAINT uq_upsp_triple UNIQUE (user_id, stage_id, access),
            CONSTRAINT ck_upsp_access CHECK (access IN ('read', 'write'))
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_user_project_stage_permission_user_id "
               "ON user_project_stage_permission (user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_user_project_stage_permission_stage_id "
               "ON user_project_stage_permission (stage_id)")

    # ------------------------------------------------------------------ #
    # 4. commissioning_stage_audit —— 阶段审计（append-only，读法甲）
    # ------------------------------------------------------------------ #
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS commissioning_stage_audit (
            id SERIAL PRIMARY KEY,
            actor_id INTEGER NOT NULL,
            project_id INTEGER NOT NULL,
            action VARCHAR(20) NOT NULL,
            stage_id INTEGER,
            device_id INTEGER,
            before_json TEXT,
            after_json TEXT,
            snapshot_json TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_csa_actor
                FOREIGN KEY (actor_id) REFERENCES users (id),
            CONSTRAINT ck_csa_action CHECK (action IN (
                'sort', 'depend', 'create', 'update', 'deactivate',
                'skip', 'delete', 'reopen'))
        )
        """
    )
    # ⚠️ stage_id / device_id / project_id **刻意不建 FK**（同 commissioning_permission_audit.node_id 策略）
    #    —— 阶段/设备删除后历史审计仍须可读。
    op.execute("CREATE INDEX IF NOT EXISTS ix_csa_stage_time ON commissioning_stage_audit (stage_id, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_csa_device_time ON commissioning_stage_audit (device_id, created_at)")
    # ⚠️ 单列索引由 ORM ``index=True`` 生成 ⇒ PG 命名为 ``ix_<表名>_<列名>``（不是 ix_csa_project）
    op.execute("CREATE INDEX IF NOT EXISTS ix_commissioning_stage_audit_project_id "
               "ON commissioning_stage_audit (project_id)")

    # ------------------------------------------------------------------ #
    # 5. commissioning_records.stage_id —— 记录分阶段（可空但回填）
    # ------------------------------------------------------------------ #
    op.execute("ALTER TABLE commissioning_records ADD COLUMN IF NOT EXISTS stage_id INTEGER")
    # ⚠️ FK **必须**补上（ORM 侧是 ForeignKey(...) ⇒ create_all 会建），否则 fks 类目差分报红。
    #    ⚠️ 与 ORM 逐字同名 ``fk_cr_stage``、同动作 ``ON DELETE RESTRICT``（有记录的阶段不可直接删）。
    #    ON DELETE RESTRICT 的业务含义：删阶段前必须先处理其记录 —— 与 §12.10.2「有结论/有记录
    #    的阶段只能停用、不能删」互补：此处是**物理防线**，业务层给友好 400。
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_cr_stage'
            ) THEN
                ALTER TABLE commissioning_records
                    ADD CONSTRAINT fk_cr_stage
                    FOREIGN KEY (stage_id) REFERENCES commissioning_stages (id)
                    ON DELETE RESTRICT;
            END IF;
        END $$;
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_commissioning_records_stage_id "
               "ON commissioning_records (stage_id)")

    # ------------------------------------------------------------------ #
    # 6. updated_at 触发器（三张有 updated_at 的新表）
    # ------------------------------------------------------------------ #
    # ⚠️ ``init_db`` 路径由 ``_AUDIT_UPDATED_AT_TABLES`` 循环建触发器；迁移路径必须**显式**建，
    #    否则 triggers 类目差分报红（本迁移首次提交时实测：n_alembic=24 / n_initdb=27）。
    # ⚠️ ``commissioning_stage_audit`` **刻意不建** —— append-only、无 updated_at 列。
    op.execute(
        "CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$ "
        "BEGIN NEW.updated_at = now(); RETURN NEW; END; $$ LANGUAGE plpgsql"
    )
    for _t in ("commissioning_stages", "commissioning_device_stage_states",
               "user_project_stage_permission"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{_t}_updated_at ON {_t}")
        op.execute(
            f"CREATE TRIGGER trg_{_t}_updated_at BEFORE UPDATE ON {_t} "
            f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )

    # ================================================================== #
    # 四件幂等回填
    # ================================================================== #
    # --- #1 建默认阶段：每个项目根补一条「单机调试」---
    # ⚠️ ON CONFLICT 依据 = uq_cstg_project_name；重复跑为 no-op。
    # ⚠️ `created_by` 置 NULL（系统补建，非人为）。
    op.execute(
        """
        INSERT INTO commissioning_stages (project_id, name, sort_order, is_active, depend_mode)
        SELECT pn.id, '单机调试', 1, true, 'soft'
        FROM project_nodes pn
        WHERE pn.parent_id IS NULL
        ON CONFLICT (project_id, name) DO NOTHING
        """
    )

    # --- #2 记录回填：存量记录挂到「其设备所属项目的第一个启用阶段」---
    # 口径 = §12.7 #2（使用者拍板「回填到第一阶段」）：按 (project_id, sort_order, id) 取第一条。
    # ⚠️ 只补 stage_id IS NULL 的行 ⇒ 幂等。
    # 🔴 **必须先把设备所在节点解析到「项目根」**（递归 CTE）—— 设备可挂在**任意深度**的
    #    项目树节点上（如 dev23 → node16 → node15=根），而 ``commissioning_stages.project_id``
    #    恒指**项目根**。首版直接 ``JOIN project_nodes pn ON pn.id = d.project_node_id`` 是错的：
    #    它会拿 node16 当 project_id 去找阶段 ⇒ 一个都匹配不上 ⇒ 存量记录全部漏回填
    #    （2026-09-29 dev 库实测：记录 3 条、回填 0 条）。
    op.execute(
        """
        WITH RECURSIVE node_root AS (
            SELECT id AS node_id, id AS root_id FROM project_nodes WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, nr.root_id
            FROM project_nodes c JOIN node_root nr ON c.parent_id = nr.node_id
        )
        UPDATE commissioning_records r
        SET stage_id = s.id
        FROM devices d
        JOIN node_root nr ON nr.node_id = d.project_node_id
        JOIN LATERAL (
            SELECT st.id
            FROM commissioning_stages st
            WHERE st.project_id = nr.root_id AND st.is_active = true
            ORDER BY st.sort_order, st.id
            LIMIT 1
        ) s ON true
        WHERE r.device_id = d.id AND r.stage_id IS NULL
        """
    )

    # --- #3 用户回填：全部存量活跃 / 非 admin / 持 commissioning:write 的用户 ---
    # 补 **全部启用阶段** 的写授权。⚠️ 唯一一次批量授权（§12.5 二次定案）。
    # ⚠️ granted_by = 该用户自身（系统补建，无真人操作者；FK 非空故不能置 NULL）。
    # ⚠️ admin（user:manage）恒直通、不进阶段表 ⇒ 排除。
    # ⚠️ `permissions` 是 JSONB 数组，用 `@>` 判包含（与 normalize_permissions 口径一致）。
    op.execute(
        """
        INSERT INTO user_project_stage_permission (user_id, stage_id, access, granted_by)
        SELECT u.id, st.id, 'write', u.id
        FROM users u
        CROSS JOIN commissioning_stages st
        WHERE u.is_active = true
          AND st.is_active = true
          AND u.permissions @> '["commissioning:write"]'::jsonb
          AND NOT (u.permissions @> '["user:manage"]'::jsonb)
        ON CONFLICT (user_id, stage_id, access) DO NOTHING
        """
    )

    # --- #4 项标签回填：存量模板 / 设备 items 每条补 stages=[第一阶段 id] ---
    # §12.9 A-1 选 (a)：与 #2 同口径。旧数据 stages 全空在新语义下 = "哪个阶段都不做"
    # ⇒ 不回填则存量项的调试功能整体失效。
    # ⚠️ jsonb_array_elements + jsonb_agg 重建数组；只处理「缺 stages 或 stages=[]」的项。
    # ⚠️ 已打过标签的项**原样保留**（CASE 分支），不覆盖用户已有配置。
    # ⚠️ **不过滤 `is_active`** —— §12.7 #4 说的是"存量模板/设备的**所有**项"。
    #    停用模板的设备可能仍在活跃使用（快照已复制）⇒ 漏回填会让这些设备调不了。
    # ⚠️ 模板：分类自带 ``project_id`` **恒为项目根**（`commissioning_categories.project_id`
    #    → `project_nodes` 根，2026-09-29 在 dev 库实测确认 16/16 行 parent_id IS NULL）
    #    ⇒ 直接用，无需递归求根。
    # ⚠️ 共享模板库（``category_id IS NULL`` / ``is_shared=true``）**跳过**：不属任何项目
    #    ⇒ 无阶段可挂（其项在复制到项目分类时再打标签）。
    # ⚠️ 无启用阶段的项目（阶段全被停用）⇒ LEFT JOIN 得 NULL ⇒ 该行不更新（保持原样）。
    op.execute(
        """
        WITH first_stage AS (
            SELECT DISTINCT ON (project_id) project_id, id AS stage_id
            FROM commissioning_stages
            WHERE is_active = true
            ORDER BY project_id, sort_order, id
        )
        UPDATE commissioning_templates t
        SET items = (
            SELECT COALESCE(jsonb_agg(
                CASE
                    WHEN je.value ? 'stages' AND je.value -> 'stages' <> '[]'::jsonb
                        THEN je.value
                    ELSE jsonb_set(je.value, '{stages}', to_jsonb(ARRAY[fs.stage_id]))
                END
            ), '[]'::jsonb)
            FROM jsonb_array_elements(t.items) AS je(value)
        )
        FROM commissioning_categories cc
        JOIN first_stage fs ON fs.project_id = cc.project_id
        WHERE t.category_id = cc.id
          AND EXISTS (
              SELECT 1 FROM jsonb_array_elements(t.items) AS e(v)
              WHERE NOT (e.v ? 'stages') OR e.v -> 'stages' = '[]'::jsonb
          )
        """
    )
    op.execute(
        """
        WITH RECURSIVE node_root AS (
            SELECT id AS node_id, id AS root_id FROM project_nodes WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, nr.root_id
            FROM project_nodes c JOIN node_root nr ON c.parent_id = nr.node_id
        ),
        first_stage AS (
            SELECT DISTINCT ON (project_id) project_id, id AS stage_id
            FROM commissioning_stages
            WHERE is_active = true
            ORDER BY project_id, sort_order, id
        )
        UPDATE devices d
        SET items = (
            SELECT COALESCE(jsonb_agg(
                CASE
                    WHEN je.value ? 'stages' AND je.value -> 'stages' <> '[]'::jsonb
                        THEN je.value
                    ELSE jsonb_set(je.value, '{stages}', to_jsonb(ARRAY[fs.stage_id]))
                END
            ), '[]'::jsonb)
            FROM jsonb_array_elements(d.items) AS je(value)
        )
        FROM node_root nr
        JOIN first_stage fs ON fs.project_id = nr.root_id
        WHERE d.project_node_id = nr.node_id
          AND EXISTS (
              SELECT 1 FROM jsonb_array_elements(d.items) AS e(v)
              WHERE NOT (e.v ? 'stages') OR e.v -> 'stages' = '[]'::jsonb
          )
        """
    )


def downgrade() -> None:
    # ⚠️ 逆序：触发器随表 DROP 自动消失；本函数共享（``set_updated_at``）**不删**（其他表还在用）。
    # ⚠️ 先删 FK 所在的列，再删被引用的表（``commissioning_stages``）—— 顺序颠倒会被 FK 挡住。
    op.execute("DROP INDEX IF EXISTS ix_commissioning_records_stage_id")
    op.execute("ALTER TABLE commissioning_records DROP COLUMN IF EXISTS stage_id")
    op.execute("DROP TABLE IF EXISTS commissioning_stage_audit")
    op.execute("DROP TABLE IF EXISTS user_project_stage_permission")
    op.execute("DROP TABLE IF EXISTS commissioning_device_stage_states")
    op.execute("DROP TABLE IF EXISTS commissioning_stages")
