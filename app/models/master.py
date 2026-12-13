"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：master

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 往来单位 -------------------------
class Customer(Base):  # 甲方 / 客户
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(150))
    contact: Mapped[Optional[str]] = mapped_column(String(50), default=None)
    phone: Mapped[Optional[str]] = mapped_column(String(40), default=None)
    address: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    # 停用标记（0097 / R-0232 P2-2 / DEC-3）：主数据一律停用、不物理删、编码永不回收。
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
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


class Supplier(Base):  # 供应商
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(150))
    contact: Mapped[Optional[str]] = mapped_column(String(50), default=None)
    phone: Mapped[Optional[str]] = mapped_column(String(40), default=None)
    address: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    # 停用标记（0097 / DEC-3）：同 Customer.is_active。
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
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


# ------------------------- 物资目录 -------------------------
class Material(Base):
    __tablename__ = "materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(150))
    spec: Mapped[Optional[str]] = mapped_column(String(150), default=None)
    brand: Mapped[Optional[str]] = mapped_column(String(150), default=None)  # 品牌
    unit: Mapped[str] = mapped_column(String(20), default="件")
    # ⚠️ 2026-09-12：物资的 cate1~cate4 已**移除**（勿加回）。
    #    它们是 2026-09-01「物资分类下沉为合同级」改造的**遗漏残留**：改造前明细分类由物资库
    #    带出，改造后改由 SupplyItem 自己从**合同级分类树**（categories 表）选，物资库不再是
    #    分类来源 ⇒ 这 4 列失去写入方。清理前实测全库 8 行物资该 4 列**全为空**（零数据）。
    #    ⚠️ 物资自身的归类走下面的 ``category`` 单字段（配套「物资类别树」，见 parties.py 的
    #       stage_material_category_leaf），与合同的四级分类是**两套独立体系**，勿混淆。
    #    ⛔ **2026-12-11 拍板：两套刻意独立，不要"收敛"**。合同分类是供货合同特有（配合合同
    #       清单形式），物资类别是全局通用主数据（跨合同复用）；"物资类别并入合同树"会要求物资
    #       归到唯一一棵合同树，"明细 cate 派生自物资类别"会丢掉快照语义与 6 级层级 —— 两个方向
    #       都已被否决。理由与对比见 `docs/contracts/cate.md` 末节。
    category: Mapped[Optional[str]] = mapped_column(String(80), default=None)
    photo_url: Mapped[Optional[str]] = mapped_column(String(300), default=None)  # 实体型号部位照片（公开 URL）
    doc_url: Mapped[Optional[str]] = mapped_column(String(300), default=None)    # 相关文档（PDF 公开 URL）
    # 停用标记（0097 / DEC-3）：同 Customer.is_active。
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    # ---------------- 供需匹配 P1 / B1（迁移 0003）：物资版本三字段 ----------------
    # version_tag：版本标签（如 A/B），纳入查重键第四维 —— 同名+同规格+同品牌的两代配比
    #   可以共存，名称保持干净（方案 §4.0.1 方案 B）。NULL 与空串在查重口径里等价（归一化哨兵）。
    version_tag: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    # supersedes_material_id：替代关系（旧码 → 新码）。被其它物资指向的行=「已被替代」，
    #   永久不可再启用（§4.2）；删除替代者 / 清空该列即解除替代。
    supersedes_material_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("materials.id", ondelete="SET NULL", name="fk_materials_supersedes"),
        default=None,
    )
    # is_whole_unit：整件计量标志（D1），BOM 折算按它取整。
    is_whole_unit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    # tracking_mode（R-0291 P1）：serial = 一物一码（设备/整机）；quantity = 按数量记账（耗材）。
    #   ⚠️ 默认 quantity 是**刻意**的：新建物料不该默认要求录码，否则耗材会被迫走个体台账。
    #   ⚠️ 不加 DB CHECK：枚举日后可能扩（如 batch），校验放 Pydantic，避免每扩一次要迁移。
    # R-0326：参考价缓存（只读，不参与记账）。窗口与口径见 app/ref_price.py
    ref_price: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 4), default=None)
    ref_price_base: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 4), default=None)
    ref_price_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    tracking_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="quantity", server_default=text("'quantity'")
    )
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

    __table_args__ = (
        # 物资模糊检索（第2轮-5）：name/spec/brand 的 pg_trgm GIN 索引，
        # 加速 list_materials?q= 的 %kw% ilike（需 CREATE EXTENSION pg_trgm，见迁移 0014）。
        Index(
            "ix_materials_trgm",
            "name", "spec", "brand",
            postgresql_using="gin",
            postgresql_ops={
                "name": "gin_trgm_ops", "spec": "gin_trgm_ops", "brand": "gin_trgm_ops",
            },
        ),
        # 替代关系反查（迁移 0003）：activate_material 与候选列表据此找「谁替代了本行」。
        # ⚠️ 索引名必须与迁移 0003 逐字一致，否则 alembic check 报 drift。
        Index("ix_materials_supersedes", "supersedes_material_id"),
    )


# ------------------------- 物资分类主数据（四级，合同级隔离） -------------------------
class Category(Base):
    """物资分类主数据：按供货合同隔离（contract_id），树形组织（parent_id 自引用）。

    2026-09-01 树形化：每个下级有且只有一个上级（单亲约束，parent_id 天然满足）；
    level(1~4) 由父级推导（NULL 父=一级，父级 level+1）；同一合同内同一父级下
    名称唯一，不同父级下可同名（唯一约束 (contract_id, parent_id, name)）。

    仅作下拉候选与层级录入用——明细（SupplyItem）上的 cate1~cate4 仍存自由文本，
    删除主数据不会改动已绑定到明细的分类文字。
    """
    __tablename__ = "categories"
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
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("supply_contracts.id", name="fk_categories_contract_supply_contracts", ondelete="CASCADE"), index=True)  # 所属供货合同（2026-09-01 下沉为合同级）
    parent_id: Mapped[Optional[int]] = mapped_column(  # 父分类 id；NULL=顶级（一级）
        ForeignKey("categories.id", name="fk_categories_parent_id_categories",
                   ondelete="RESTRICT"), index=True, default=None)
    level: Mapped[int] = mapped_column(Integer, index=True)        # 1=一级分类 … 4=四级分类（由父级推导）
    name: Mapped[str] = mapped_column(String(80), index=True)
    __table_args__ = (
        UniqueConstraint("contract_id", "parent_id", "name", name="uq_cat_contract_parent_name"),
        # 树遍历 + 按级过滤常用（与迁移 0024 的 ix_categories_parent_level 保持一致）
        Index("ix_categories_parent_level", "parent_id", "level"),
    )
