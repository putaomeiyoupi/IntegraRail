"""编号/编码模板引擎（2026-09-02 批 1，纯方案 b：扫描取号，无计数器）。

背景与设计（详见 deliverables/numbering_decisions_2026-09-02.md）：
- 14 类编号/编码（11 单据号 + 客户/供应商/物资编码）各对应 numbering_templates 表一行，
  格式由管理员在「编号规则」页自定义；升级/全新库由迁移 0025 + 0044（CR）+ 0085（PS）
  + 迁移链预置默认行（= 现状格式），**升级零感知**；模板行缺失时本模块回退默认格式（防御）。
- 格式语法（槽位 + 字面混排）：
    {PREFIX}          模板行的 prefix 列取值（如 SC / C / S / M）
    {DATE[:fmt]}      服务器**本地日期**（容器 TZ=Asia/Shanghai），fmt 用 strftime
                      语法（%Y%m%d…）；无 fmt 时默认 %Y%m%d
    {CONTRACT}        单据直接所属合同号（仅「子单据」类型合法：SO/SA/TR/PO/AR/RC/PY/PS/CR；
                      🔴 CR 取**设备编号**而非合同号 —— 2026-10-20 R-0209：调试记录编号
                      按每台设备独立计数，作用域键 = 设备编号，如 CR-QSH-2-001）
    {SEQ:n}           序号段，恰好一个；n = 最小补零宽度（1~12），如 {SEQ:3} -> 001
- 取号语义（批 1 起由 numbering_alloc.allocate_no 实现）：按「模板渲染静态段（去 SEQ）」作为
  scope 锁键与扫描前缀——同 scope 并发互斥、最小未用号、删除单据后号可回收复用，
  与旧机制（prefix 固定 + ilike 'SO-%'）在默认模板下完全等价，存量断言不漂移。
- 字面禁止小写字母（ilike 大小写折叠会使 "so-001" 与 "SO-001" 分裂成两个号）。

本模块为**纯函数 + 模板行读取**，不含任何写路径与 HTTP 语义；供
numbering_alloc.py（allocate_no 引擎）与 routers/numbering_templates.py
（配置 API 校验）共同复用，避免两处规则漂移。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as _date_cls
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models

# ------------------------- 19 类模板注册表（单点真相） -------------------------
# 字段：key=模板键（DB 唯一 + API 路径）｜label=设置页中文名｜prefix={PREFIX} 槽取值
#       default_format=出厂格式（= 现状格式，升级零感知）
#       sub_doc=是否「子单据」（可含 {CONTRACT} 槽：取直接所属合同号；
#                🔴 CR 例外 —— 取**设备编号**，见 R-0209 / TemplateDef("CR") 注释）
#       col_width=渲染结果所在列的 VARCHAR 上限（保存校验参考）
@dataclass(frozen=True)
class TemplateDef:
    key: str
    label: str
    prefix: str
    default_format: str
    sub_doc: bool
    col_width: int


TEMPLATE_DEFS: tuple = (
    # ---- 单据号（9 类，默认 = 现状 allocate_no 输出 f"{prefix}-{n:03d}"） ----
    TemplateDef("SC", "供货合同号", "SC", "{PREFIX}-{SEQ:3}", False, 60),
    TemplateDef("PC", "采购合同号", "PC", "{PREFIX}-{SEQ:3}", False, 60),
    TemplateDef("SO", "供货下单号", "SO", "{PREFIX}-{SEQ:3}", True, 60),
    TemplateDef("SA", "供货到货号", "SA", "{PREFIX}-{SEQ:3}", True, 60),
    TemplateDef("TR", "移交单号", "TR", "{PREFIX}-{SEQ:3}", True, 60),
    TemplateDef("PS", "签收单号", "PS", "{PREFIX}-{SEQ:3}", True, 60),  # 采购签收（2026-10-17，镜像 TR）
    TemplateDef("PO", "采购下单单号", "PO", "{PREFIX}-{SEQ:3}", True, 60),
    TemplateDef("AR", "采购到货单号", "AR", "{PREFIX}-{SEQ:3}", True, 60),
    TemplateDef("RC", "收款单号", "RC", "{PREFIX}-{SEQ:3}", True, 60),
    TemplateDef("PY", "付款单号", "PY", "{PREFIX}-{SEQ:3}", True, 60),
    # 🔴 2026-10-20（R-0209）：CR 默认格式含 {CONTRACT} 槽 —— 槽位取**设备编号**
    #    （调用点 allocate_no(db, "CR", contract_no=设备编号)），实现「每台设备独立编号」：
    #    静态段 = CR-<设备编号>-，扫描/锁都按它分组 ⇒ 每台设备各自从 001 起算。
    #    存量 CR-001 形式（无设备段）与新形式按字面前缀共存，互不撞号（扫描按字面 + 剩余段
    #    须为纯数字，旧号剩余段含设备段非纯数字 ⇒ 天然不被误纳入）。
    TemplateDef("CR", "调试记录号", "CR", "{PREFIX}-{CONTRACT}-{SEQ:3}", True, 60),  # 0037 调试管理
    # 仓库管理（2026-11-05）：四类单据号 + 仓库编码。
    #   ⚠️ sub_doc=False：仓库单据**不挂合同**，格式里不要加 {CONTRACT} 槽（含槽会要求传合同号）。
    TemplateDef("WI", "入库单号", "WI", "{PREFIX}-{SEQ:3}", False, 60),
    TemplateDef("WO", "出库单号", "WO", "{PREFIX}-{SEQ:3}", False, 60),
    TemplateDef("WT", "调拨单号", "WT", "{PREFIX}-{SEQ:3}", False, 60),
    TemplateDef("WS", "盘点单号", "WS", "{PREFIX}-{SEQ:3}", False, 60),
    TemplateDef("AS", "组装/拆解单号", "AS", "{PREFIX}-{SEQ:3}", False, 60),
    # ---- 编码（3 类，批 2 接入后端生成；批 1 仅建行 + 可配置，取号引擎暂不消费） ----
    TemplateDef("CUSTOMER", "客户编码", "C", "{PREFIX}{SEQ:3}", False, 40),
    TemplateDef("SUPPLIER", "供应商编码", "S", "{PREFIX}{SEQ:3}", False, 40),
    TemplateDef("MATERIAL", "物资编码", "M", "{PREFIX}{SEQ:3}", False, 40),
    TemplateDef("WAREHOUSE", "仓库编码", "WH", "{PREFIX}{SEQ:3}", False, 40),
)

KIND_KEYS: tuple = tuple(d.key for d in TEMPLATE_DEFS)
CHILD_KINDS: frozenset = frozenset(d.key for d in TEMPLATE_DEFS if d.sub_doc)
DEF_BY_KEY: dict = {d.key: d for d in TEMPLATE_DEFS}
DEFAULT_FORMATS: dict = {d.key: d.default_format for d in TEMPLATE_DEFS}
# SO/SA 共享 supply_shipments.shipment_no 列（unique）——两者的渲染格式必须可区分，
# 否则同合同下 SO-001 与 SA-001 会撞唯一约束（A4 保存校验的跨行对比对象）。
_COLUMN_SHARE_PAIRS: tuple = (("SO", "SA"),)

FORMAT_MAX_LEN = 120            # 与迁移 0025 / models.format 列宽一致
_SEQ_MIN, _SEQ_MAX = 1, 12      # {SEQ:n} 补零宽度范围
_LOCK_COL_WIDTH = 200           # shipment_no_seq.prefix 锁键列宽（= 静态段最坏长度）
# {CONTRACT} 槽的「代表性样例合同号」（保存校验估算渲染长度用；真实超长由 DB 422 兜底）
_SAMPLE_CONTRACT = "SC-000001"
# 🔴 2026-10-20（R-0209）：CR 的 {CONTRACT} 槽取**设备编号**（不是合同号）⇒ 展示样例
#    按设备编号渲染，否则编号规则页会给 CR 显示「CR-SC-000001-001」这种误导示例。
_SAMPLE_SCOPE_BY_KEY: dict = {"CR": "QSH-2"}


# ------------------------- 格式解析 -------------------------
_TOKEN_RE = re.compile(r"\{([A-Za-z]+)(?::([^{}]*))?\}")
_SLOT_NAMES = {"PREFIX", "DATE", "CONTRACT", "SEQ"}


def parse_format(fmt: str) -> list:
    """把格式字符串解析为 token 列表。

    返回元素形如 ("LITERAL", 文本) 或 ("PREFIX"|"DATE"|"CONTRACT"|"SEQ", 参数)；
    SEQ/DATE 参数为字符串（SEQ 为位数串、DATE 为 strftime 格式，可为空表示默认）。
    语法错误抛 ValueError（中文消息，直接可回给用户）。
    """
    if not fmt:
        raise ValueError("编号格式不能为空")
    if len(fmt) > FORMAT_MAX_LEN:
        raise ValueError(f"编号格式过长（最多 {FORMAT_MAX_LEN} 字符）")
    if fmt.count("{") != fmt.count("}"):
        raise ValueError("编号格式花括号不配对（槽位写法 {SEQ:3}）")

    tokens: list = []
    pos = 0
    for m in _TOKEN_RE.finditer(fmt):
        if m.start() > pos:
            tokens.append(("LITERAL", fmt[pos:m.start()]))
        name = m.group(1).upper()
        if name not in _SLOT_NAMES:
            raise ValueError(f"不支持的槽位 {{{m.group(1)}}}（仅支持 PREFIX/DATE/CONTRACT/SEQ）")
        tokens.append((name, m.group(2) or ""))
        pos = m.end()
    if pos < len(fmt):
        tokens.append(("LITERAL", fmt[pos:]))
    return tokens


def validate_format(fmt: str, key: str) -> str:
    """校验某类编号的格式（保存前）。通过则返回**标准化后**的格式串（槽位名转大写）。

    规则（决策文档 §六-批1「模板保存校验」）：
    1. 语法：parse_format 可解析、{SEQ:n} 恰好一个且 n ∈ [1,12]；
    2. 槽位不重复（PREFIX/DATE/CONTRACT 各至多一次）；
    3. {CONTRACT} 仅子单据类型合法（SC/PC/三类编码不可用）；
    4. 字面禁止小写字母（大小写折叠会导致扫描/唯一性分裂）；
    5. 样例渲染长度 ≤ 该类型所在列宽（{DATE} 按今天渲染、{CONTRACT} 按代表性
       合同号 8 字符估算；真实超长属运行时数据问题，由 PG 422 兜底）。
    校验失败抛 ValueError（中文消息）。key 非法抛 ValueError。
    """
    if key not in DEF_BY_KEY:
        raise ValueError(f"未知编号类型：{key}")
    tokens = parse_format(fmt)
    # 标准化：槽位名统一大写（字面照抄）
    norm = "".join(
        f"{{{t[0]}}}" if t[0] in ("PREFIX", "CONTRACT") else
        f"{{{t[0]}:{t[1]}}}" if t[0] in ("DATE", "SEQ") else
        t[1]
        for t in tokens
    )
    kinds = [t[0] for t in tokens if t[0] != "LITERAL"]

    for k in ("PREFIX", "DATE", "CONTRACT"):
        if kinds.count(k) > 1:
            raise ValueError(f"槽位 {{{k}}} 最多出现一次")
    if kinds.count("SEQ") != 1:
        raise ValueError("编号格式必须且只能包含一个 {SEQ:n} 序号槽位")
    seq_width = next(t[1] for t in tokens if t[0] == "SEQ")
    if not seq_width.isdigit() or not (_SEQ_MIN <= int(seq_width) <= _SEQ_MAX):
        raise ValueError(f"{{SEQ:n}} 的补零位数 n 必须是 {_SEQ_MIN}~{_SEQ_MAX} 的整数")

    for t in tokens:
        if t[0] == "DATE" and len(t[1]) > 20:
            raise ValueError("{DATE:fmt} 的日期格式过长（最多 20 字符）")
    # {CONTRACT} 合法性：仅子单据可引用直接所属合同
    if "CONTRACT" in kinds and key not in CHILD_KINDS:
        raise ValueError(f"「{DEF_BY_KEY[key].label}」没有直接所属合同，不能使用 {{CONTRACT}} 槽位")

    # 字面禁止小写字母
    for t in tokens:
        if t[0] == "LITERAL" and re.search(r"[a-z]", t[1]):
            raise ValueError("编号格式中的字母请使用大写（小写会造成单号大小写分裂）")

    # 静态段必须非空：scope 锁键/扫描前缀全靠它，为空则所有类型共享序号空间
    if not render_static(
        norm, prefix=DEF_BY_KEY[key].prefix,
        date=_date_cls(2000, 1, 1), contract_no=_SAMPLE_CONTRACT,
    ):
        raise ValueError("编号格式必须包含静态前缀（字面、{PREFIX}/{DATE}/{CONTRACT} 至少其一）")

    # 样例渲染长度 ≤ 列宽（防御数据层故障：渲染超列宽直接落库 500）
    sample = render_full(
        norm, prefix=DEF_BY_KEY[key].prefix,
        date=_date_cls(2000, 1, 1), contract_no=_SAMPLE_CONTRACT,
        seq=10 ** int(seq_width),  # 渲染到「恰好多一位」的最坏样例（如 {SEQ:3} -> 1000）
    )
    if len(sample) > DEF_BY_KEY[key].col_width:
        raise ValueError(
            f"样例渲染「{sample}」长度 {len(sample)} 超过「{DEF_BY_KEY[key].label}」"
            f"允许的 {DEF_BY_KEY[key].col_width} 字符，请缩短字面或日期格式"
        )
    return norm


def column_share_conflict(fmt: str, key: str, other_fmt: str, other_key: str) -> bool:
    """A4：共享同一编号列的两种类型（现仅 SO/SA 共 supply_shipments.shipment_no），
    若按各自 prefix 渲染的静态段（去 SEQ）相同，则同 scope 内会撞唯一约束 → True。"""
    if (key, other_key) not in _COLUMN_SHARE_PAIRS and (other_key, key) not in _COLUMN_SHARE_PAIRS:
        return False
    prefix = DEF_BY_KEY[key].prefix
    other_prefix = DEF_BY_KEY[other_key].prefix
    return render_static(fmt, prefix=prefix, date=_date_cls(2000, 1, 1), contract_no=_SAMPLE_CONTRACT) == \
        render_static(other_fmt, prefix=other_prefix, date=_date_cls(2000, 1, 1), contract_no=_SAMPLE_CONTRACT)


# ------------------------- 渲染 -------------------------
def _render(fmt: str, *, prefix: str, date: _date_cls, contract_no: Optional[str], seq: Optional[int]) -> str:
    """按 token 渲染完整格式。seq=None 时跳过 SEQ 槽（用于取「静态段」）。"""
    out: list = []
    for kind, arg in parse_format(fmt):
        if kind == "LITERAL":
            out.append(arg)
        elif kind == "PREFIX":
            out.append(prefix)
        elif kind == "DATE":
            out.append(date.strftime(arg or "%Y%m%d"))
        elif kind == "CONTRACT":
            if not contract_no:
                raise ValueError("编号模板含 {CONTRACT} 槽位，但调用方未提供合同号")
            out.append(contract_no)
        elif kind == "SEQ":
            if seq is not None:
                out.append(f"{seq:0{int(arg)}d}")
    return "".join(out)


def render_static(fmt: str, *, prefix: str, date: _date_cls, contract_no: Optional[str]) -> str:
    """渲染「静态段」= 去掉序号段的部分。作为 scope 锁键与扫描前缀。

    ⚠️ 同一格式下，静态段相同的号共享序号空间（锁 + 扫描都按它分组）。
    """
    return _render(fmt, prefix=prefix, date=date, contract_no=contract_no, seq=None)


def render_full(fmt: str, *, prefix: str, date: _date_cls, contract_no: Optional[str], seq: int) -> str:
    """渲染完整编号（SEQ 段按补零宽度输出）。"""
    return _render(fmt, prefix=prefix, date=date, contract_no=contract_no, seq=seq)


def sample_of(fmt: str, *, prefix: str, key: Optional[str] = None) -> str:
    """把某类「当前格式」渲染成展示样例（设置页 / 编辑弹窗「示例」行用）。

    规则：{DATE} 按服务器今天渲染、{CONTRACT}（仅子单据类型可含）按代表性作用域号占位
    （普通子单据 = 合同号 SC-000001；🔴 CR = 设备编号 QSH-2，见 R-0209）、
    {SEQ:n} 取 1（如 {SEQ:3} -> 001）。与 validate_format 的样例校验**共用同一渲染引擎**，
    保证页面上「当前格式」与「示例」永远自洽（修复 2026-09-03：示例曾在前端硬编码
    C-202609-0001，与默认格式 {PREFIX}{SEQ:3} 渲染出的 C001 不一致）。
    渲染失败（正常不会发生，格式已过 validate_format）返回空串，由调用方兜底忽略。
    """
    try:
        return render_full(
            fmt,
            prefix=prefix,
            date=_date_cls.today(),
            contract_no=(
                _SAMPLE_SCOPE_BY_KEY.get(key or "", _SAMPLE_CONTRACT)
                if "{CONTRACT}" in fmt else None
            ),
            seq=1,
        )
    except ValueError:
        return ""


# ------------------------- 模板行读取（缺行回退默认） -------------------------
async def get_format(db: AsyncSession, key: str) -> str:
    """读取某类的当前格式。模板行缺失（正常不会发生，迁移链预置）时
    回退默认格式——保证「缺配置回退默认」铁律：任何部署都不会因缺行而 500。"""
    row = await db.scalar(
        select(models.NumberingTemplate.format).where(
            models.NumberingTemplate.template_key == key
        )
    )
    return row if row else DEFAULT_FORMATS.get(key, f"{key}-{{SEQ:3}}")
