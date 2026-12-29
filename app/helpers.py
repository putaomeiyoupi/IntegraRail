"""序列化辅助 + 上传校验 + 列表分页：仅拷贝 ORM 的列属性，避免触发异步关系懒加载（MissingGreenlet）。"""
import io
from datetime import datetime, timezone
from typing import Callable, Optional, Type, TypeVar

from fastapi import HTTPException, Response
from openpyxl import load_workbook
from pydantic import BaseModel
from sqlalchemy import inspect, func, cast, Numeric

from . import schemas
from .capacity import note as capacity_note  # 别名：note 太通用，易与局部变量撞名
from .config import MAX_UPLOAD_BYTES
from .rounding import display_line_amount

TSchema = TypeVar("TSchema", bound=BaseModel)


async def fill_warehouse_names(db, rows, fields=(("warehouse_id", "warehouse_name"),)) -> None:
    """批量回填仓库名（派生字段，不落库）。``fields`` 支持多个 (id_attr, name_attr) 对。

    为什么服务端做：打印模板与小程序都读同一份响应，让每个前端各自 join 会分叉。
    一次 IN 查询，避免 N+1。
    """
    from sqlalchemy import select

    from .models import Warehouse

    ids = set()
    for r in rows:
        for id_attr, _ in fields:
            v = getattr(r, id_attr, None)
            if v:
                ids.add(int(v))
    if not ids:
        return
    names = dict((await db.execute(
        select(Warehouse.id, Warehouse.name).where(Warehouse.id.in_(ids))
    )).all())
    for r in rows:
        for id_attr, name_attr in fields:
            v = getattr(r, id_attr, None)
            if v:
                setattr(r, name_attr, names.get(int(v)))


async def require_warehouse(db, warehouse_id: int, *, field: str = "仓库",
                           must_active: bool = True):
    """取仓库档案并校验可用；**未选择 / 不存在 / 已停用一律 400**。

    0108 起所有地点都是**纯外键**，写入前必须确认目标存在：
    外键报错是 `IntegrityError`（500 + 英文约束名），对使用者毫无意义。

    ⚠️ **不做任何默认仓兜底**：曾经尝试「没选仓时取唯一自有仓」，那是在猜货权归属 ——
    系统一旦有第二个仓（客户仓/项目仓），猜错就是把货记到别人账上，而且事后只有一条
    流水可查。缺字段就报错，让调用方明确选。
    """
    from .models import Warehouse

    if not warehouse_id:
        raise HTTPException(status_code=400, detail=f"请选择{field}")
    wh = await db.get(Warehouse, warehouse_id)
    if wh is None:
        raise HTTPException(status_code=404, detail=f"{field}不存在（id={warehouse_id}）")
    if must_active and not wh.is_active:
        raise HTTPException(status_code=400, detail=f"仓库「{wh.name}」已停用，不能用于新单据")
    return wh


def _dt_key(dt: datetime) -> datetime:
    """把 ``updated_at`` 归一到「UTC + 毫秒精度」再比较。

    为什么要截到毫秒：前端若把时间串过了一遍 ``new Date()``（某些表格/组件会这么做），
    微秒会被抹成毫秒；若拿它跟库里的微秒值**逐位相等**比较，会凭空造出一堆假 409。
    截断的代价是「同一毫秒内的两次修改检测不到」——在 10–30 人内部系统里可忽略。
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)   # 无时区按 UTC 解释（本项目全部写 UTC）
    dt = dt.astimezone(timezone.utc)
    return dt.replace(microsecond=(dt.microsecond // 1000) * 1000)


def assert_fresh(obj, expected: Optional[datetime], *, label: str) -> None:
    """乐观并发校验：客户端提交的 ``expected_updated_at`` 必须等于库内当前值。

    2026-10-28 并发审计 B2 的收口件。**行锁只治「同时」，不治「过时」**：
    张三 10:00 打开调整弹窗、李四 10:05 改成 120、张三 10:10 提交「110」——
    锁会保证两条请求串行，但张三那 110 仍然会**静默覆盖**李四的 120。
    本函数把「基于旧快照的写入」变成一次可读的 409，由用户决定是否刷新重来。

    契约：``expected`` 为 ``None`` 时**跳过校验**（老前端 / 非 UI 调用方零改动），
    因此这是纯增量防护，不会把既有调用方打死。

    Args:
        obj: 已加锁并 refresh 过的 ORM 行（``updated_at`` 必须是**锁内现值**）。
        expected: 客户端提交的版本标记；``None`` = 不校验。
        label: 中文对象名（用于提示文案，如「该明细」「该合同」）。

    Raises:
        HTTPException: 409，版本不一致时。
    """
    if expected is None:
        return
    current = getattr(obj, "updated_at", None)
    if current is None:      # 模型没有该列：不做校验，保持向后兼容
        return
    if _dt_key(current) != _dt_key(expected):
        raise HTTPException(
            status_code=409,
            detail=(
                f"{label}已被他人修改（你看到的是旧版本），本次修改未生效。"
                f"请关闭弹窗、刷新后重新操作。"
            ),
        )


def load_xlsx_rows(content: bytes):
    """同步解析 xlsx → 二维行列表（**必须**经 ``run_in_threadpool`` 调用）。

    2026-10-28 并发审计 C1：``openpyxl.load_workbook`` 是纯 CPU 解析，直接写在
    ``async def`` 里会**阻塞整个事件循环** —— 一次 5MB 明细导入期间，所有用户
    （含小程序）的请求全部停摆。openpyxl 没有异步 API，正确做法就是丢进线程池。

    返回 ``None`` 表示工作簿没有活动工作表（调用方按「Excel 文件无工作表」400 处理）；
    解析失败由 openpyxl 自然抛异常，调用方统一翻成「无法解析 Excel 文件」。
    """
    # B6-08：read_only=True 流式解析（不建全量 Cell/样式对象）—— 100MB 级 .xlsx 不再内存放大数倍
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        ws = wb.active
        if ws is None:
            return None
        return list(ws.iter_rows(values_only=True))
    finally:
        wb.close()


async def read_import_excel(
    file_obj,
    *,
    max_bytes: Optional[int] = None,
) -> bytes:
    """流式读取 Excel 上传并做三层校验，返回完整字节（供 load_workbook 解析）。

    审计 P1-5：5 个 Excel 导入端点此前直接 ``await file.read()`` 一次性读入内存，
    无大小限制、无扩展名/魔数校验——持写权限者可上传数百 MB 或 zip bomb 打爆实例内存。
    本函数统一收口（5 个导入端点共用，禁止再手写裸 read）：
      1. 扩展名白名单：仅 ``.xlsx``（openpyxl 不支持 .xls，模板均导出 .xlsx）；
      2. 大小上限：按 1MB 块流式读取边读边累加，超 ``max_bytes``（默认
         ``config.MAX_UPLOAD_BYTES``，**数值以常量为准、勿在此复述** —— 该常量
         2026-09-17 已由 10MB 放宽到 64MB、2026-12-17 再放到 100MB，此处复述即会漂移）抛 413——zip bomb 在解压前体积即被卡住；
      3. ZIP 魔数：xlsx 本质是 zip，前 4 字节须为 ``PK\\x03\\x04``，防「改扩展名的
         任意文件」进入 openpyxl（解析大文件前的廉价预检）。

    Args:
        file: ``starlette.datastructures.UploadFile``（FastAPI 的 ``File(...)`` 参数）。
        max_bytes: 大小上限；缺省用 ``MAX_UPLOAD_BYTES``（测试可注入小值）。

    Returns:
        完整文件字节（已通过三层校验）。

    Raises:
        HTTPException(400): 扩展名不合规 / 空文件 / ZIP 魔数不符。
        HTTPException(413): 超过大小上限。
    """
    limit = max_bytes if max_bytes is not None else MAX_UPLOAD_BYTES
    filename = (file_obj.filename or "").lower()
    if not filename.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx 格式的 Excel 文件")
    chunks = []
    total = 0
    while True:
        chunk = await file_obj.read(1024 * 1024)  # 1MB 块，边读边累加
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"文件过大，最大允许 {limit // (1024 * 1024)}MB",
            )
        chunks.append(chunk)
    content = b"".join(chunks)
    if not content:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if content[:4] != b"PK\x03\x04":
        raise HTTPException(status_code=400, detail="文件不是有效的 .xlsx（ZIP 魔数校验失败）")
    return content


def orm_columns(obj) -> dict:
    return {col.key: getattr(obj, col.key) for col in inspect(obj).mapper.column_attrs}


def purchase_item_read(p_item) -> Optional["schemas.PurchaseItemRead"]:
    """采购明细 ORM -> PurchaseItemRead，并回填 line_amount（计划含税金额）。

    ⚠️ 供货 / 采购两侧在这一点上**不对称**，是历史遗留的踩坑点：
      - ``models.SupplyItem`` 上有 ``line_amount`` hybrid_property，
        ``SupplyItemRead.model_validate(...)`` 能自动带出；
      - ``models.PurchaseItem`` **没有**同名属性，``line_amount`` 只是
        ``PurchaseItemRead`` 上默认 ``0.0`` 的 schema-only 字段。

    因此凡是直接 ``PurchaseItemRead.model_validate(...)`` 的地方都必须显式回填，
    否则「采购含税金额」恒为 0.00（追溯页曾因此长期显示 0）。本函数即该回填的唯一实现，
    新增返回采购明细的接口一律走这里，不要再手写 ``model_validate``。

    公式与 ``purchase.build_purchase_contract_read`` 保持一致（单点口径，不得漂移）：
        ``line_amount = planned_qty * unit_price * (1 + tax_rate)``，保留 2 位小数。

    Args:
        p_item: ``models.PurchaseItem`` 实例；为 None 时原样返回 None（调用方常见的可空场景）。
    Returns:
        回填了 line_amount 的 ``PurchaseItemRead``；入参为 None 时返回 None。
    """
    if p_item is None:
        return None
    ir = schemas.PurchaseItemRead.model_validate(p_item)
    # 展示金额 = DB line_amount + rounding_adj（尾差补差，A-1 形态 2）：
    # 不在此重算，避免与 PG Computed 口径漂移；补差见 app/rounding.py::reconcile_rounding。
    ir.line_amount = display_line_amount(p_item)
    return ir


async def fill_material_code_brand(db, reads) -> None:
    """批量回填明细读模型的 ``material_code`` / ``material_brand``（走查 L-08）。

    合同读模型（``supply.build_supply_contract_read`` / ``purchase.build_purchase_contract_read``）
    一直有回填这两列；追溯等直接 ``model_validate`` 的端点漏了 ⇒ 概览显示「物资编码/品牌 = —」。
    一次 IN 查询按 ``material_id`` 回填；入参为 None 的元素跳过。
    """
    from sqlalchemy import select

    from . import models

    rows = [r for r in reads if r is not None and getattr(r, "material_id", None)]
    if not rows:
        return
    mats = {
        int(mid): (code, brand)
        for mid, code, brand in (await db.execute(
            select(models.Material.id, models.Material.code, models.Material.brand)
            .where(models.Material.id.in_({int(r.material_id) for r in rows}))
        )).all()
    }
    for r in rows:
        code, brand = mats.get(int(r.material_id), (None, None))
        r.material_code = code
        r.material_brand = brand


def with_adjuster_name(schema_cls: Type[TSchema], adjustment) -> TSchema:
    """数量调整日志 ORM → Read schema，并回填「调整人」账号名。

    供货侧 SupplyQtyAdjustment 与采购侧 PurchaseQtyAdjustment 结构同构，
    共用本函数以保证两侧行为一致。

    ⚠️ 调用方必须先 ``selectinload(<Model>.adjusted_by_user)`` 预加载关系；
       异步会话下懒加载会抛 MissingGreenlet。
    ⚠️ ``adjusted_by_username`` 是 schema-only 字段（ORM 上无同名属性），
       ``model_validate`` 不会自动带出，必须在此显式回填。
    """
    row = schema_cls.model_validate(adjustment)
    user = getattr(adjustment, "adjusted_by_user", None)
    # R-0320：adjusted_by_username 是 schema-only 字段（泛型 TSchema 上没有），用 setattr
    setattr(row, "adjusted_by_username", user.username if user else None)
    return row


async def fill_creator(db, reads) -> None:
    """批量回填 ``created_by`` → ``creator``（username），供前端展示「创建人/下单账号」。

    对传入的 Read schema 列表，一次性查出全部 ``created_by`` 对应用户名并写回
    ``creator`` 字段，避免 N+1；空列表 / 无 ``created_by``（历史行）安全跳过。

    ⚠️ 要求 Read schema 同时含 ``created_by`` 与 ``creator`` 两个字段
       （``creator`` 是 schema-only 展示字段，ORM 上无同名属性，
       ``model_validate`` 不会自动带出，必须显式回填，与 ``with_adjuster_name`` 同理）。

    Args:
        db: 异步会话。
        reads: 已 ``model_validate`` 的 Read schema 对象列表（可为空；元素须非 None）。
    """
    ids = {getattr(r, "created_by", None) for r in reads if getattr(r, "created_by", None) is not None}
    if not ids:
        return
    from . import models  # 函数内导入避免模块级循环依赖
    from sqlalchemy import select  # noqa: PLC0415 局部导入避免顶部依赖面扩大

    names = {
        u.id: u.username
        for u in (
            await db.execute(select(models.User.id, models.User.username).where(models.User.id.in_(ids)))
        ).all()
    }
    for r in reads:
        cb = getattr(r, "created_by", None)
        if cb is not None:
            r.creator = names.get(cb)


# ---------------------------------------------------------------------------
# S9 列表分页「三件套」（审计 §6.2 → 批次 G1）
#
# 全项目 31 个列表端点此前各写一份「全表装载 → 容量告警 → ``X-Total-Count`` → 切片」。
# 收敛到下面两个函数，**唯一目的是让 ``X-Total-Count`` 的口径只有一个出处**。
#
# ⚠️ 口径是**易错点**，两条铁律（改这里之前先读）：
#   1. ``X-Total-Count`` = **客户端看到的那个集合**的总数，不是数据库行数：
#      - 「无过滤」端点 = 全量行数；
#      - 「内存 ACL 过滤」端点 = **过滤后**行数（DENY 掉的合同不进计数，
#        否则前端 infinite scroll 会按不可见的行数去翻页，翻到空页）。
#      → 这正是 `acl_visible_page` 存在的原因，别用 ``paginate(rows)`` 顶替它。
#   2. ``capacity_note`` 打点是**装载进内存的行数**（过滤前），与 ``X-Total-Count``
#      （可能是过滤后）**刻意不同** —— 容量红线关心的是「读了多少行」，不是「返回多少行」。
#
# ⚠️ **本对辅助函数只服务「全表装载 + 内存切片」形态**。若端点已做**真 SQL 侧分页**
#   （``COUNT(*)`` + ``.offset().limit()``），它不存在「全量 rows」，**不要硬套** ——
#   直接在端点里写 ``response.headers["X-Total-Count"] = str(total)`` 即可。
#   已知唯一此类端点：``commissioning.list_records``（设备逐项台账，注释已标明）。
# ---------------------------------------------------------------------------
async def paginate(
    db,
    stmt,
    *,
    response: Response,
    limit: int,
    offset: int,
    capacity_name: Optional[str] = None,
) -> list:
    """S9 分页三件套（DB 版）：执行 ``stmt`` → 容量告警 → ``X-Total-Count`` → 切片。

    ``X-Total-Count`` = 本 ``stmt`` 的**总行数**。若端点还要在 Python 层做 ACL 过滤，
    **不要**用本函数 —— 改用 :func:`paginate_rows` 并把 ``predicate`` 传进去，
    否则计数会把不可见行也算进去。

    Args:
        db: 异步会话。
        stmt: ``select`` 语句（本函数不做过滤/排序，调用方自己写好）。
        response: FastAPI ``Response``，用于写 ``X-Total-Count`` 响应头。
        limit / offset: 分页参数（校验由端点签名上的 ``Query(ge=…, le=…)`` 负责）。
        capacity_name: 越线告警用的实体名（如 ``"customers"``）；缺省不打点。

    Returns:
        ``rows[offset:offset + limit]`` 切片。
    """
    rows = (await db.execute(stmt)).scalars().all()
    if capacity_name:
        capacity_note(capacity_name, len(rows))
    response.headers["X-Total-Count"] = str(len(rows))
    return rows[offset:offset + limit]


def like_contains(keyword: str) -> str:
    """把用户输入转成「包含匹配」的 LIKE 模式，并转义 ``%`` ``_`` ``\\`` 三个元字符。

    ⚠️ **必须转义**：不转义时用户输入的 ``%`` 会被当成通配符 —— 「搜 % 返回全表」
    在合同/审计这类查询里会被误读成「数据出问题了」。调用方给 ``col.ilike(...)``
    传 ``escape`` 参数（反斜杠），本函数已把元字符转成反斜杠转义形式。

    ⚠️ 只负责**转义 + 包裹**，不 trim 判空：调用方先判 ``if kw:`` 再调用，语义更直白。
    """
    s = (keyword or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{s}%"


def paginate_rows(
    rows,
    *,
    response: Response,
    limit: int,
    offset: int,
    predicate: Optional[Callable] = None,
    capacity_name: Optional[str] = None,
) -> list:
    """S9 分页三件套（内存版）：容量告警（**过滤前**）→ 过滤 → ``X-Total-Count``（**过滤后**）→ 切片。

    用于「已把全量读进内存、且可见性无法下推 SQL」的端点（合同级 ACL、标签级 ACL、
    项目树可见性）。``predicate`` 缺省时不过滤（等价于只做计数 + 切片）。

    ⚠️ 两个计数**刻意不同**：容量告警按过滤**前**行数（关心读了多少），
    ``X-Total-Count`` 按过滤**后**行数（前端按它翻页）。详见本段上方注释。
    """
    if capacity_name:
        capacity_note(capacity_name, len(rows))
    visible = [r for r in rows if predicate(r)] if predicate is not None else list(rows)
    response.headers["X-Total-Count"] = str(len(visible))
    return visible[offset:offset + limit]

def code_natural_order(col):
    """编码「自然序（数值序）」排序键（客户 / 供应商 / 物资三处共用）。

    🔴 R-0266（2026-11-12 实测定性）：数字段必须转 **NUMERIC**，不能转 Integer。
    ``code`` 是 ``String(40)``，用户/导入完全可能写出 >10 位连续数字的编码
    （如 ``QALONG20261112011915000001``），``as Integer`` 会抛 sqlstate 22003
    「out of range for type integer」，被 ``exception_handlers`` 的 class-22 掩码
    变成 **422「输入数据超出字段允许范围」**。而下拉是 ``limit=500`` 的全量查询 ⇒
    **任意一条**异常编码就能让所有人的物料下拉失效（表现为「偶发 422」）。
    NUMERIC 无溢出、排序语义与整数序一致。

    2026-12-02 从 ``routers/parties.py`` 提取至此：物资模块拆分后，
    parties 与 materials 两个 router 都要用它，留在任一方都会造成横向依赖。
    """
    return (
        func.regexp_replace(col, r"\d", "", "g"),
        cast(func.nullif(func.regexp_replace(col, r"\D", "", "g"), ""), Numeric),
    )
