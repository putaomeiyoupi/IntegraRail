"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：identity

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from typing import List, Optional

# ------------------------- 用户与权限（直连，无角色） -------------------------
# 已彻底移除 roles / permissions / role_permissions 三张表与 users.role_id 列，
# 用户最终权限直接落在 users.permissions（JSONB 字符串数组）上。
# 权限码白名单唯一真源见 app/permissions.py::PERMISSIONS。
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(100), default="")
    email: Mapped[Optional[str]] = mapped_column(String(120), default=None)
    hashed_password: Mapped[str] = mapped_column(String(255))
    # 权限码字符串数组，如 ["party:read","supply:read"]。空权限为 []，**永不为 NULL**。
    #
    # ⚠️ 改权限必须【整体重新赋值】：user.permissions = normalize_permissions(...)
    #    原地 .append() / .remove() / [i]=x **不会**被 SQLAlchemy 标脏（JSONB 默认非
    #    Mutable 类型），commit 后静默丢更新 —— 这是本列唯一的高危陷阱。
    # ⚠️ 用真 JSONB 而非项目其它列的 JSON().with_variant(JSONB(),"postgresql")：
    #    管理员计数依赖 PG 的 `@>` 包含操作符；本项目已声明纯 PG，无方言分支必要。
    #    server_default 必须与 database.py 迁移 ① 的 DEFAULT '[]'::jsonb 保持一致，
    #    否则「新建库」与「迁移库」的表结构会不一致（裸 SQL 插入会撞 NOT NULL）。
    permissions: Mapped[List[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # ── 上次登录留痕（`R-0146` A1，迁移 0063）────────────────────────────────
    # 用途：账号被盗用时，本人/管理员能一眼看出「上次登录不在我这儿 / 不是这个 IP」。
    # ⚠️ **只留最近一次**，刻意不建登录历史表（那要配套保留策略与清理，面大得多）。
    # ⚠️ 只记**成功**登录 —— 失败已由 `login_guard` 的 `ip_login_failures` 记录，两者互补。
    # ⚠️ 可空：存量用户没有历史值。写入在登录成功之后；改密/登出**不清**（语义是"最近一次成功登录"）。
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    last_login_ip: Mapped[Optional[str]] = mapped_column(String(64), default=None)
    # 令牌版本号：签发 JWT 时写入 payload 的 "ver"，鉴权时与本列比对，不一致即判定凭证失效。
    #
    # ⚠️ 用途是「改密后让旧令牌立即失效」。JWT 是无状态的，仅改 hashed_password 无法
    #    使已签发的令牌作废——密码被盗后受害者改密，攻击者手里的旧令牌仍可用到过期
    #    （默认 480 分钟）。改密 / 管理员重置密码时 +1，即可一次性踢掉该账号全部旧会话。
    # ⚠️ server_default 必须与 database.py 迁移 ① 的 DEFAULT 0 保持一致，否则
    #    「新建库」与「迁移库」的表结构不一致（裸 SQL 插入会撞 NOT NULL）。
    #    存量用户走 DEFAULT 0，与新签发令牌的 ver=0 天然匹配，升级后无需重新登录。
    token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # MCP 只读服务令牌独立版本号（D-20 bugfix，2026-09-06，迁移 0036）：
    # - MCP 令牌的 ver 比对本列（app/mcp/auth.py）——签发/重置 MCP 只 +1 本列，
    #   不影响主/媒体令牌（修复「给登录账号签发 MCP 导致主会话被踢登出」）；
    # - 改密/重置密码时 token_version 与本列**同时** +1（安全联动，旧 MCP 令牌也作废）。
    # ⚠️ server_default 须与 database.py 迁移①的 DEFAULT 0 保持一致（同 token_version 约束）。
    mcp_token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # MCP 明文读取开关（0053，2026-09-18）：该账号的 MCP 令牌能否读到**明文**资料。
    #
    # ⚠️ **默认 False = 只读脱敏内容**（清洗块，PII 已被替换为 `[手机号]` 等占位符）。
    #    开启后 MCP 的正文与检索片段优先取 `attachments.content_text`（**未脱敏**明文快照，
    #    2026-09-20 D18 起由后台清洗时抽取写回，不再在上传时抽）。
    # ⚠️ **为什么落点在 users 而不是「令牌」**：MCP 令牌是**无状态 JWT**，且签发新令牌会令
    #    该账号旧令牌立即作废（每账号同时只有一枚有效令牌）。把标志写进 claims 就等于
    #    「改开关必须重签令牌」；存本列后**同一枚令牌字符串不变**，管理员改完下次调用即生效。
    # ⚠️ ⚠️ **单靠本列不足以开明文**：运行时判定是
    #    `has_permission(user, "mcp:plaintext") AND 本列`（见 `app/mcp/auth.py::plaintext_allowed`）
    #    —— 撤销权限码即**自动失效**，无需回来逐个清开关。
    # ⚠️ server_default 须与 database.py 迁移① 的 `DEFAULT FALSE` 一致，否则「新建库」与
    #    「迁移库」表结构不一致（裸 SQL 插入会撞 NOT NULL）。
    mcp_allow_plaintext: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("FALSE")
    )
    # 登录防护（第6项-③，2026-08-21 起 DB 持久化）：连续失败计数 / 锁定期。
    # 取代 login_guard 旧进程内 dict——多 worker/多实例共享同一份锁状态。
    login_fail_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )


class IpLoginFailure(Base):  # 单 IP 登录频控（滑动窗口，DB 持久化）
    __tablename__ = "ip_login_failures"
    id: Mapped[int] = mapped_column(primary_key=True)
    ip: Mapped[str] = mapped_column(String(64), index=True)
    failed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    __table_args__ = (
        Index("ix_ip_login_failures_ip_time", "ip", "failed_at"),
    )


class RateLimitWindow(Base):  # 固定窗口限流计数（DB 持久化，2026-10-29）
    """固定窗口限流计数（取代进程内内存窗口）。

    为什么改 DB（2026-10-28 审计 C4）：原来的窗口是**进程内内存**，N 个 worker/实例就有
    N 份独立计数 ⇒ 实际额度变成 N 倍，而且没有任何现象提示已失效。
    改成「一行一窗口」后，计数由 ``INSERT ... ON CONFLICT DO UPDATE ... RETURNING``
    单语句原子完成（见 ``app/ratelimit.py``），跨进程/跨实例天然一致。

    粒度：``(bucket, window_start)`` 唯一。``window_start`` = 按 ``window_seconds`` 向下取整
    的时间戳，由 **数据库时钟** 计算（``statement_timestamp()``），避免多机时钟漂移。
    """

    __tablename__ = "rate_limit_windows"

    bucket: Mapped[str] = mapped_column(String(120), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    window_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        # 只为「清理过期窗口」服务：清理按 window_start 做范围删除，
        # 主键 (bucket, window_start) 的前缀是 bucket，用不上。
        Index("ix_rate_limit_windows_start", "window_start"),
    )


class UserAdminAudit(Base):
    """用户管理操作审计（append-only，2026-09-11，审计 P2-#2）。

    背景：冻结类操作（合同权限 / 资料库权限 / 编号模板 / 调试授权）都有审计表，
    唯独**用户管理本身全程不写审计** —— 建号、删号、改权限、重置密码都不可追溯。
    一个被授予 ``user:manage`` 的账号可以给自己加满权限、给别人降权、重置任意账号的
    密码（等于接管），出事后**数据库里没有任何痕迹**。本表补齐这一环。

    覆盖动作（``action`` 取值，与路由一一对应，见 ``auth_users.py``）：
      - ``create_user``      POST   /users
      - ``update_user``      PATCH  /users/{id}（含改权限、启停用）
      - ``reset_password``   POST   /users/{id}/reset-password
      - ``issue_mcp_token``  POST   /users/{id}/mcp-token
      - ``delete_user``      DELETE /users/{id}

    ⚠️ 刻意**不含**本人改密（POST /auth/change-password）与自助登出：那两项的
    actor == target、不具备「管理员越权」风险面，混进来只会淹没真正的管理动作。

    两处关键取舍（改前先读，很容易踩）：
    1. ``target_user_id`` 是 **ondelete="SET NULL"** 的可空 FK，**不是**像
       ``library_permission_audit`` 那样的普通 FK。理由：本表存在的意义之一就是审计
       「删号」，若用 RESTRICT，则「删用户」会先撞上本表的 FK 约束而失败 —— 把
       「删用户」变成「必须先删审计」，而审计又是 append-only 不可删，等于**永久无法删号**。
       SET NULL 则删号后 id 置空、行本身保留，删除不被卡住，痕迹也不丢。
    2. 因此必须**冗余 ``target_username`` 快照**：id 被置空后，只有快照能回答
       「当年被删的是谁」。这也是本表与其它审计表最大的形态差异。

    ``detail`` 存本次变更的摘要（JSONB），如 ``{"permissions": [...]}`` /
    ``{"is_active": false}`` / ``{"fields": ["full_name","email"]}``。
    ⚠️ **绝不落密码明文 / 哈希**（重置密码只记「发生了」，不记内容）。
    """

    __tablename__ = "user_admin_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 操作人（恒为持 user:manage 的管理员）。策略与 numbering_template_audit.actor_id 一致：
    # 普通 FK（RESTRICT）—— 已执行过管理动作的账号不应被物理删除（delete_user 的
    # IntegrityError 分支会给出「请改为停用」的可读提示）。
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_user_admin_audit_actor_users")
    )
    # 被操作账号；删号后由 DB 置空（见上方取舍 1），故可空。
    target_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_user_admin_audit_target_users"),
        default=None,
    )
    # 冗余用户名快照：id 会被 SET NULL 冲掉，没有它就无法回答「当时删的是谁」。
    target_username: Mapped[str] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(24))
    detail: Mapped[Optional[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('create_user','update_user','reset_password',"
            "'issue_mcp_token','delete_user')",
            name="ck_user_admin_audit_action",
        ),
        # 审计查询中心两种主模式：按被操作用户回溯 / 按操作人回溯（均倒序取最近 N 条）
        Index("ix_user_admin_audit_target_id", "target_user_id", "id"),
        Index("ix_user_admin_audit_actor_id", "actor_id", "id"),
    )


class PermissionTemplate(Base):  # 用户权限模板（2026-08-31 新增）
    """用户权限模板：预置/自定义的权限码组合，新建用户时一键填充。

    - 语义为**快照**：新建用户时把模板 permissions 复制进 users.permissions，
      之后模板改动**不影响**已建用户（无引用关系，删模板无需检查引用）。
    - is_system=True 为系统内置模板（seed 预置：商务/采购/财务/只读），
      不可删除、不可改名，权限数组可调整；False 为管理员自定义模板。
    - name 唯一；permissions 与 users.permissions 同口径（JSONB 字符串数组，
      去重 + 白名单 + 字典序，写入走 normalize_permissions()）。
    - server_default 与迁移 0021 一致；updated_at 触发器见 0021 / database.py。
    """
    __tablename__ = "permission_templates"
    __table_args__ = (
        # 与迁移 0021 的 ix_permission_templates_name 保持一致（name 本身 unique，
        # 显式索引便于覆盖查询与 alembic check 不报 drift）
        Index("ix_permission_templates_name", "name"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    description: Mapped[str] = mapped_column(String(200), default="", server_default=text("''"))
    permissions: Mapped[List[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )
