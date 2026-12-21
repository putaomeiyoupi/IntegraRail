"""清洗管线参数注册表（**D28 / P1**，2026-09-22）。

## 为什么要有这个模块

参数分散在**三层**（硬编码常量 / 环境变量 / DB 界面配置，见 `docs/INGEST_PARAMS.md` §一），
而每加**一个键**要手工改**后端 4–5 处** ——
① 模块里的 `K_*` 键常量；② `resolve_config` 的 `pick(...)` + 单独写的钳制；
③ `schemas/*ConfigOut` 的字段；④ `GET`/`PUT` 处理器里逐键搬运；⑤ 前端 `settings.js` 的 `fields`。
本仓库在 **RBAC 权限码**上已吃过"加一个码要改 5 处"的亏（→ `TOPICS_contracts.md`）。

本模块 = **一份声明式注册表**：每项在一处声明
``key / group / label / type / default / min / max / recommended / options / hint / risk / stage``，供

1. 各模块 `resolve_config` 取**内置默认值**与**钳制范围**；
2. `GET /settings/schema` 生成前端字段元数据 ⇒ 前端**按注册表渲染**（加参数只改这一处）；
3. 守卫用例断言「`ConfigOut` 的字段集 == 注册表该组的字段集」⇒ **漏登记必红**，
   把"忘记同步第 3/5 处"从静默失效变成失败用例。

## 两条硬约束（`docs/INGEST_PARAMS.md` §四）

- 🔴 **钳制写在解析处，不依赖界面** —— DB 里的值可被直接改（绕过界面），
  故 `min/max` 必须由 `clamp_*()` 在 `resolve_config` 里落实。
- ⚠️ **不把 C 类参数搬上界面**：`include_in_ui=False` 的项仍可被解析（有默认值/钳制），
  但**不进** `GET /settings/schema` 的 `fields`。C 类 = "调错会静默改变行为且症状隐蔽"。
  （本文件 P1 只登记 `transcribe` 组；`image`/`chunk`/`clean`/`vision`/`table` 见 P2–P4。）

## 与各模块既有常量的关系

本模块的 `default` **就是真源**；模块内原有的 `DEFAULT_*` 常量改为**从本表派生**的别名
（保留名字 ⇒ 既有调用点与用例零改动，且不会出现"两处默认值各说各话"）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# --------------------------------------------------------------------------- 类型
TYPE_TEXT = "text"
TYPE_PASSWORD = "password"
TYPE_INT = "int"
TYPE_FLOAT = "float"
TYPE_BOOL = "bool"
TYPE_SELECT = "select"

#: 风险标注（供界面分级提示；`high` 的项调错代价大）
RISK_LOW = "low"
RISK_MID = "mid"
RISK_HIGH = "high"


@dataclass(frozen=True)
class Param:
    """一个可解析的配置项（**不是**每个参数都上界面，见模块 docstring）。"""

    key: str
    label: str
    type: str = TYPE_TEXT
    #: 内置默认值（**真源**）。⚠️ `TYPE_PASSWORD` 的 `""` 表示"未设置"，不是"空密码"。
    default: Any = ""
    #: 钳制范围（仅数值型）；写在解析处，见模块 docstring。
    min: Optional[float] = None
    max: Optional[float] = None
    #: 推荐值（等于 `default` 者有意义的项才填；供界面提示"建议用这个"）。
    recommended: Any = None
    #: `TYPE_SELECT` 的候选：`((值, 中文标签), ...)`
    options: tuple[tuple[str, str], ...] = ()
    #: 字段下方说明（**逐字取自既有前端**，避免文案漂移）。
    hint: str = ""
    #: 输入框占位符（界面用；`default` 有值时界面也会自行提示）。
    ph: str = ""
    #: 前端宽度类（如 `u-w92`）。
    cls: str = ""
    #: `TYPE_BOOL` 的勾选框文案。
    ck_label: str = ""
    risk: str = RISK_LOW
    #: 是否进 `GET /settings/schema` 的界面字段（C 类为 False）。
    include_in_ui: bool = True
    #: 管线阶段号（对齐 `docs/INGEST_PARAMS.md` §三；仅作信息标注）
    stage: int = 0


@dataclass(frozen=True)
class Group:
    """一组配置（= 配置页的一张卡片 = 一组 GET/PUT 端点）。"""

    id: str
    title: str
    subtitle: str
    stage: int = 0
    #: **配置页卡片顺序**（D28/P1-b）。⚠️ 与 `stage` **刻意分开**：`stage` 是「属于管线第几步」
    #: （信息），`order` 是「界面上排第几」（展示）—— 二者不必一致（embedding 是最后一步，
    #: 但历史上一直排在页面首位）。前端按它排序 ⇒ **卡片顺序的唯一真源在注册表**。
    order: int = 100
    prefix: str = ""
    has_test: bool = False
    #: 卡片顶部长说明（**逐字取自既有前端**）。
    note: str = ""
    params: tuple[Param, ...] = field(default_factory=tuple)

    @property
    def path(self) -> str:
        """配置端点路径（约定：`/settings/{id}`）。"""
        return f"/settings/{self.id}"


# --------------------------------------------------------------------- 注册表数据
#: 转写服务默认地址（与 embedding / 图生文 / rerank **共用同一台 LM Studio**）。
_DEFAULT_AI_BASE = "http://127.0.0.1:18080/v1"
#: 默认视觉模型（LM Studio 用**模型标识符**，不是仓库名）。
_DEFAULT_VLM_MODEL = "qwen3-vl-8b-instruct"

MODE_GARBLED_ONLY = "garbled_only"
MODE_ALWAYS = "always"
#: 图生文的触发模式之一（与 `transcribe` 的 `always` 同值，复用同一个字面量真源）
MODE_EMPTY_ONLY = "empty_only"

TRANSCRIBE = Group(
    id="transcribe",
    title="VLM 文档转写",
    subtitle="对 OCR 读不准的「难页」改用视觉模型逐字转写，修正错字与漏行",
    stage=6,
    order=40,          # 排在「OCR」之后、「表格结构化」之前
    prefix="trc",
    has_test=True,
    note=(
        "配置优先级同 embedding（<b>界面配置</b> &gt; 环境变量 &gt; 内置默认）。<br>"
        "⚠️ <b>默认开启</b>（2026-09-22 起；此前默认关）。<b>难页的整页图片会送往所配服务</b>"
        "—— 地址不是 <b>127.0.0.1 / localhost</b> 时<b>图片离开本机</b>"
        "（见本页顶部「数据是否离开本机」），且它<b>替换</b>该页的抽取结果（不是追加）。<br>"
        "⚠️ <b>只对「难页」触发</b>：OCR 出现大量替换符 / 私用区字符、或几乎没读出东西时才调用；"
        "正常页<b>一次都不调用</b>（零成本、零行为变化）。<br>"
        "⚠️ <b>成本很高</b>：难页约 <b>5–25 秒／页</b>（比 OCR 慢 5–8 倍）；扫描件 PDF 页数由"
        "「OCR / 扫描件」组的页数上限控制（默认全部页）"
        "⇒ 页数多时最坏可达数十分钟，请按需开启。<br>"
        "⚠️ <b>六道护栏</b>（任一触发即<b>回落 OCR 原文</b>）：生成上限硬顶、<b>重复内容检测</b>"
        "（实测失控模式会把同一段无限重复到上限）、<b>数字一致性校验</b>（防编造金额/型号）、"
        "长度合理性、失败回落、仅难页触发。转写结果带 <code>[VLM 转写]</code> 前缀标记来源。<br>"
        "⚠️ <b>存量附件需重跑清洗</b>才会用上转写。"
    ),
    params=(
        Param(
            key="transcribe.api_base", label="服务地址（OpenAI 兼容 /v1）",
            default=_DEFAULT_AI_BASE, ph=_DEFAULT_AI_BASE, stage=6, risk=RISK_HIGH,
            hint="与本机 embedding / 图生文共用同一个 LM Studio 端口",
        ),
        Param(
            key="transcribe.model", label="模型 ID",
            default=_DEFAULT_VLM_MODEL, ph=_DEFAULT_VLM_MODEL, stage=6, risk=RISK_HIGH,
            hint="需视觉模型（能读图）；LM Studio 用模型标识符而非仓库名",
        ),
        Param(
            key="transcribe.api_key", label="API Key（可留空）",
            type=TYPE_PASSWORD, default="", stage=6, risk=RISK_HIGH,
            hint="本地服务通常无需。⚠️ 只回「是否已设置」，**绝不回明文**",
        ),
        Param(
            key="transcribe.timeout_seconds", label="超时（秒）",
            type=TYPE_FLOAT, default=120.0, min=5, max=600, recommended=120.0,
            ph="120", cls="u-w92", stage=6, risk=RISK_MID,
            hint="与图生文一致取 120：客户端先掐断会让 LM Studio 中止引擎，下次还得重新加载。"
                 "⚠️ **勿调小**（本机实测）",
        ),
        Param(
            key="transcribe.max_tokens", label="生成上限（token）",
            type=TYPE_INT, default=2048, min=64, max=32768, recommended=2048,
            ph="2048", cls="u-w92", stage=6, risk=RISK_MID,
            hint="远大于图生文的 256（整页输出量大得多）；这是防「失控重复」的硬护栏，勿调小",
        ),
        Param(
            key="transcribe.mode", label="触发模式",
            type=TYPE_SELECT, default=MODE_GARBLED_ONLY,
            options=((MODE_GARBLED_ONLY, "仅难页（默认）"), (MODE_ALWAYS, "所有页（极慢，仅排查）")),
            cls="u-w200", stage=6, risk=RISK_MID,
            hint="选「所有页」会对每一页都调用 VLM（含扫描件 PDF 的全部 OCR 页），仅用于人工排查",
        ),
        Param(
            key="transcribe.digit_coverage", label="数字一致性下限",
            type=TYPE_FLOAT, default=0.55, min=0.0, max=1.0, recommended=0.55,
            ph="0.55", cls="u-w92", stage=6, risk=RISK_MID,
            hint="转写里的数字至少这么多比例要在同页 OCR 中出现过，否则判废 —— 防 VLM 编造金额/型号。"
                 "越高越保守（1.0 = 必须全部对得上）。建议值 0.55：实测配合并集后 LCS 与 BC 同向微升；"
                 "调到 0.70 起会放行「内容更少」的转写",
        ),
        Param(
            key="transcribe.trigger_low_score_ratio", label="难页触发阈值",
            type=TYPE_FLOAT, default=0.25, min=0.0, max=1.0, recommended=0.25,
            ph="0.25", cls="u-w92", stage=6, risk=RISK_MID,
            hint="「低置信度行占比」超过它才对该页调用 VLM —— 这是唯一的成本旋钮（每页 5–25 秒）。"
                 "调高 = 更省调用但可能漏掉该转写的页。建议值 0.25：实测比 0.10 少跑 71% 的调用，"
                 "而全语料 LCS 持平（差异不显著）、BC 反而显著提升",
        ),
        Param(
            key="transcribe.low_score_threshold", label="低置信度行判定",
            type=TYPE_FLOAT, default=0.80, min=0.50, max=0.99, recommended=0.80,
            ph="0.80", cls="u-w92", stage=6, risk=RISK_MID,
            hint="「什么算低置信度行」的定义（OCR 评分低于它即计入占比）。"
                 "⚠️ 它**跟着 OCR 引擎的评分分布走** —— 换引擎或换版面就要重标，属典型 A 类可配项。"
                 "钳制范围 0.50–0.99",
        ),
        Param(
            key="transcribe.vlm_max_side", label="送模型图片最长边（px）",
            type=TYPE_INT, default=1600, min=1280, max=4096, recommended=1600,
            ph="1600", cls="u-w92", stage=6, risk=RISK_HIGH,
            hint="🔴 **有实测硬边界：1024 会伤金额识别（−0.047）** ⇒ 解析处**强制钳 min=1280**，"
                 "即使 DB 被直接改成 512 也不会生效。调大 = 更清楚但更慢/更占显存",
        ),
        Param(
            key="transcribe.enabled", label="启用 VLM 文档转写",
            type=TYPE_BOOL, default=True, stage=6, risk=RISK_HIGH,
            ck_label="难页改用视觉模型逐字转写（图片会发送到上面的服务；转写与 OCR 原文**合并**入库）",
        ),
    ),
)

OCR = Group(
    id="ocr",
    title="OCR / 扫描件",
    subtitle="本地 OCR 引擎的**成本旋钮**（内存占用 ↔ 首帧耗时、扫描件 OCR 页数）",
    stage=3,
    order=35,          # 紧随「OCR 阅读顺序」之后
    prefix="ocr",
    has_test=False,
    note=(
        "⚠️ 本组只放 **A 类**（运维能感知、且能自己判断）的参数 —— "
        "其余 OCR 护栏（最长边 `OCR_MAX_SIDE` / 超时 / 入参上限 / 像素上限）属 **B、C 类**："
        "调错会静默改变行为或引来 OOM，**刻意不给界面**（判据见 `docs/INGEST_PARAMS.md` §二）。<br>"
        "⚠️ <b>两个键都是「成本旋钮」而非「质量旋钮」</b>：OCR 结果由引擎决定，"
        "这里改的是<b>跑多久 / 占多少内存</b>。<br>"
        "⚠️ 改了<b>下一个清洗任务即生效</b>（解析发生在用之前）；"
        "但<b>空闲卸载</b>只在 worker 的<b>空闲分支</b>判定。<br>"
        "⚠️ 若开启「版面区域检测」，空闲卸载会<b>一并卸掉版面检测引擎</b>（同一判据，不另设计时器）。"
    ),
    params=(
        Param(
            key="ocr.idle_unload_seconds", label="OCR 引擎空闲卸载（秒）",
            type=TYPE_FLOAT, default=300.0, min=0, max=3600, recommended=300.0,
            ph="300", cls="u-w92", stage=3, risk=RISK_LOW,
            hint="空闲超过这么久就**卸载 OCR 引擎**（丢掉 onnxruntime session 与模型，省内存）—— "
                 "下次需要时**自动重建**（约 1.6s init + 模型加载）。**0 = 从不卸载**。"
                 "⚠️ 调小 = 更省内存但每次冷启动更慢；调大 = 常驻更快但一直占内存",
        ),
        Param(
            key="ocr.pdf_max_pages", label="扫描件 OCR 页数上限（0 = 全部页）",
            type=TYPE_INT, default=0, min=0, max=200, recommended=0,
            ph="0", cls="u-w92", stage=2, risk=RISK_MID,
            hint="扫描件 PDF 每页 OCR ≈2–3s。**0 = 全部页（默认，不设上限）**；填 N（1–200）"
                 "则**只 OCR 前 N 页** —— 超出部分<b>没有内容</b>，"
                 "但会在降级说明里如实写「只 OCR 了前 N 页」。"
                 "⚠️ 纯成本旋钮：调大只影响耗时，不会提⾼已 OCR 页的质量",
        ),
    ),
)

VISION = Group(
    id="vision",
    title="图生文（图片画面描述）",
    subtitle="为「图上没有字」的照片生成可检索的描述",
    stage=7,
    order=20,
    prefix="vis",
    has_test=True,
    note=(
        "配置优先级同 embedding（<b>界面配置</b> &gt; 环境变量 &gt; 内置默认）。<br>"
        "⚠️ <b>默认开启</b>（2026-09-22 起；此前默认关）。每个图片附件都会调用 VLM（占用 GPU），"
        "<b>存量图片需重跑清洗</b>才会补上描述。<br>"
        "⚠️ <b>图片会送往上面配置的 VLM 服务</b> —— 地址不是 <b>127.0.0.1 / localhost</b> 时，"
        "<b>图片就离开本机</b>（见本页顶部「数据是否离开本机」）。<br>"
        "⚠️ 描述会先与<b>同图 OCR 文本</b>做重叠过滤；若过滤后所剩无几，说明该图以文字为主 "
        "⇒ <b>丢弃描述、只留 OCR</b>。<br>"
        "⚠️ 描述是<b>生成式</b>结果（可能不准），仅作「<b>找得到</b>」的线索，"
        "<b>不作内容准确性判据</b>（金额/型号类判断勿采信）。"
    ),
    params=(
        Param(
            key="vision.api_base", label="服务地址（OpenAI 兼容 /v1）",
            default=_DEFAULT_AI_BASE, ph=_DEFAULT_AI_BASE, stage=7, risk=RISK_HIGH,
            hint="与本机 embedding 共用同一个 LM Studio 端口",
        ),
        Param(
            key="vision.model", label="模型 ID",
            default=_DEFAULT_VLM_MODEL, ph=_DEFAULT_VLM_MODEL, stage=7, risk=RISK_HIGH,
            hint="⚠️ LM Studio 用模型标识符（非仓库名）；主模型与 mmproj 需同目录",
        ),
        Param(
            key="vision.api_key", label="API Key（可留空）",
            type=TYPE_PASSWORD, default="", stage=7, risk=RISK_HIGH,
            hint="本地服务通常无需。⚠️ 只回「是否已设置」，**绝不回明文**",
        ),
        Param(
            key="vision.timeout_seconds", label="超时（秒）",
            type=TYPE_FLOAT, default=120.0, min=5, max=600, recommended=120.0,
            ph="60", cls="u-w92", stage=7, risk=RISK_MID,
            hint="首次调用含模型加载与视觉编码初始化（冷启动较慢），不宜小于 120",
        ),
        Param(
            key="vision.max_tokens", label="描述长度上限（token）",
            type=TYPE_INT, default=256, min=16, max=4096, recommended=256,
            ph="256", cls="u-w92", stage=7, risk=RISK_LOW,
            hint="描述比整页转写短得多（转写是 2048）；调大只会让描述更长更慢",
        ),
        Param(
            key="vision.mode", label="触发模式",
            type=TYPE_SELECT, default="empty_only",
            options=(("empty_only", "仅无字图（默认）"), ("always", "所有图片（推荐）")),
            cls="u-w200", stage=7, risk=RISK_MID,
            hint="「所有图片」让现场照这类「既有画面又有文字」的图也带上画面语义",
        ),
        # ⭐ D28/P4 新增（A 类，原为硬编码）
        Param(
            key="vision.min_ocr_chars", label="「无字图」判定（OCR 字符数）",
            type=TYPE_INT, default=10, min=0, max=200, recommended=10,
            ph="10", cls="u-w92", stage=7, risk=RISK_MID,
            hint="`empty_only` 模式下：同图 OCR 文本短于这么多字才算「无字图」、才生成描述。"
                 "⚠️ 它**跟着 OCR 引擎与版面走**（换引擎可能整体偏长/偏短）⇒ 属典型 A 类可配。"
                 "**0 = 只要有字就不生成**（等于只对完全空白的图生成）",
        ),
        Param(
            key="vision.overlap_min_chars", label="重叠过滤最短片段（字符）",
            type=TYPE_INT, default=4, min=0, max=50, recommended=4,
            ph="4", cls="u-w92", stage=7, risk=RISK_MID,
            hint="与同图 OCR 比对时，短于此长度的候选片段**不参与**重叠判定（避免把「的」「了」这类"
                 "单字偶然重合当成整句剔除）。⚠️ 调大 = 更少剔除（描述更容易留下）；调小 = 更激进地剔除",
        ),
        Param(
            key="vision.enabled", label="启用图生文",
            type=TYPE_BOOL, default=True, stage=7, risk=RISK_HIGH,
            ck_label="清洗时为图片生成画面描述",
        ),
    ),
)

TABLE = Group(
    id="table",
    title="表格结构化",
    subtitle="把表格页抽成「带行列结构」的 Markdown 表格，让检索与问答能看懂哪个数属于哪个科目",
    stage=8,
    order=50,
    prefix="tbl",
    has_test=False,
    note=(
        "配置优先级同 embedding（<b>界面配置</b> &gt; 环境变量 &gt; 内置默认）。<br>"
        "⚠️ <b>内置默认开启</b>（2026-09-22 起；此前默认关）—— "
        "<b>是否真的开启以复选框为准</b>（界面配置可覆盖默认值，覆盖后以复选框为准）。请确认这三件事：<br>"
        "① 表格页图片会<b>送往 VLM 服务</b>；地址不是 <b>127.0.0.1 / localhost</b> 时即<b>离开本机</b>"
        "（见本页顶部「数据是否离开本机」）—— 连接参数<b>跟随「VLM 文档转写」那一组</b>，"
        "本组刻意不重复配置（同一台服务，配两处只会「改了 A 没改 B」）；<br>"
        "② 它会<b>替换</b>该页的抽取结果（换成 Markdown 表格，取舍与 VLM 转写一致）；<br>"
        "③ 每页要多调一次 VLM（约 <b>6–10 秒／页</b>）。<br>"
        "⚠️ <b>只影响走 OCR 的文件</b>（图片 / 无文本层的扫描件 PDF），且<b>逐页判定</b> ——"
        "同一份 PDF 里只有表格页会被结构化，其余页完全不受影响。<br>"
        "⚠️ 任何失败（VLM 不可达 / 图中没有表格）都<b>只回落原文本</b>，绝不产出半成品。<br>"
        "⚠️ 结构化在<b>抽取阶段</b>固化进文本 ⇒ <b>存量附件需重跑清洗</b>才会用上。<br>"
        "<b>推荐组合</b>"
        '<table class="u-note-tbl">'
        "<tr><th>设置</th><th>建议</th><th>说明</th></tr>"
        "<tr><td>启用表格结构化</td><td>需要表格可检索时开</td>"
        "<td>每页多一次 VLM（约 6–10 秒）；图片会发往所配 VLM 服务</td></tr>"
        "<tr><td>表格候选</td><td><b>仅 VLM</b>（默认）</td>"
        "<td>选「门禁择优」<b>必须同时填 δ</b>，否则等于没开（δ 留空时恒回退 VLM）</td></tr>"
        "<tr><td>覆盖率门禁 δ</td><td>留空；想试 SLANet 填 <code>0.05</code></td>"
        "<td>37 个单表页标定：δ=0.05 时 12 页切换、<b>0 页更差</b>（83%，CI 下界 55% 未达 80% ⇒ 未设默认）</td></tr>"
        "</table>"
    ),
    params=(
        Param(
            key="table.enabled", label="启用表格结构化",
            type=TYPE_BOOL, default=True, stage=8, risk=RISK_HIGH,
            ck_label="表格页改抽成 Markdown 表格（图片会发送到 VLM 服务，约 6–10 秒／页）",
        ),
        Param(
            key="table.candidate", label="表格候选（b=仅 VLM / a=仅 SLANet / auto=门禁择优）",
            type=TYPE_SELECT, default="b", stage=8, risk=RISK_MID,
            ck_label="auto 会用版面定位表格区，再按门禁与 VLM 结果比较（δ 未标定时恒选 VLM）",
            options=(("b", "仅 VLM（现状）"), ("a", "仅 SLANet"), ("auto", "门禁择优")),
        ),
        Param(
            key="table.delta", label="覆盖率门禁 δ（留空 = 未标定，auto 恒回退 VLM）",
            type=TYPE_FLOAT, default=None, min=0.0, max=1.0, recommended=0.05, stage=8, risk=RISK_MID,
            ck_label="候选 A 的 OCR 数字覆盖率需比 B 高出该值才被采用；留空即未标定",
        ),
    ),
)

CHUNK = Group(
    id="chunk",
    title="切块（影响检索粒度）",
    subtitle="把清洗后的正文切成检索用的块：块长 / 重叠 / 上限 / 下限",
    stage=9,
    order=55,          # 排在「表格结构化」(50) 之后、「检索重排」(60) 之前
    prefix="chk",
    has_test=False,
    note=(
        "⚠️ <b>本组直接决定检索粒度</b>（块越大语义越完整、但一个块里混杂的内容也越多；"
        "块越小定位越准、但可能切断上下文）。<b>改完需「全量重清洗」才生效</b>"
        "（切块发生在清洗阶段，存量块不会自动变）。<br>"
        "⚠️ 本项目已有 <b>A/B 评测流程</b>（同一批资料用两组参数跑、对比检索命中）"
        "⇒ <b>调参数请用数据说话，别凭手感</b>。<br>"
        "⚠️ <b>面包屑分隔符刻意不给界面</b>（属<b>数据格式契约</b>：改了会让历史块的 "
        "<code>heading_path</code> 不可比）。"
    ),
    params=(
        Param(
            key="chunk.target_chars", label="切分粒度（字符）",
            type=TYPE_INT, default=600, min=200, max=2000, recommended=600,
            ph="600", cls="u-w92", stage=9, risk=RISK_MID,
            hint="标题段内长文本按 <b>句子</b> 切成不超过此长度的片段（之后仍会被「块长上限」重新装块）。"
                 "⚠️ <b>实测对最终块长影响极小</b> —— 块长主要由<b>标题切分</b>与「块长上限」决定："
                 "A/B 实测把它 300 ↔ 1200，块数仅差 <b>1.2%</b>（1671 vs 1651）、均块长 294 vs 295。"
                 "⇒ <b>想改变块大小请调「块长上限」</b>，本项只影响切分点的对齐方式",
        ),
        Param(
            key="chunk.overlap_chars", label="块间重叠（字符）",
            type=TYPE_INT, default=120, min=0, max=400, recommended=120,
            ph="120", cls="u-w92", stage=9, risk=RISK_MID,
            hint="相邻块共享的尾巴长度 —— 防止「答案正好跨在两块之间」时两边都搜不到。<b>0 = 不重叠</b>。"
                 "⚠️ 本项读数<b>分口径</b>：在「<b>整块 top-1 命中</b>」口径下差异在噪声内"
                 "（0 vs 120 ⇒ 块数 1691 vs 1699、命中率 31.7% vs 33.3%）；"
                 "但「<b>跨边界完整性</b>」口径下差异<b>显著</b>（既有实测：散文类跨边界精确包含率 "
                 "<b>49.8% vs 12.1%</b>，见本项目 A/B 评测记录 §5.2）"
                 "⇒ <b>不要据本项读数把重叠置 0</b>",
        ),
        Param(
            key="chunk.max_chars", label="块长上限（字符）",
            type=TYPE_INT, default=1200, min=200, max=8000, recommended=1200,
            ph="1200", cls="u-w92", stage=9, risk=RISK_LOW,
            hint="<b>每个标题段内</b>装块的上限 —— <b>实测这是唯一实质改变块形态的旋钮</b>。"
                 "A/B 实测 600 / 1200 / 2400 ⇒ 块数 1889 / 1699 / 1577、单块上限 781 / 1245 / 2448、"
                 "top-1 块均长 328 / 426 / 468（<b>命中率无显著差异</b>）。"
                 "调大 = 块更大、给 LLM 的上下文更长（代价：更稀释、更费 token）。"
                 "⚠️ <b>它是「软上限」</b>：`_pack` 的 flush 会写入「overlap 尾巴 + 片段」⇒ "
                 "单块实际可达 <b>「重叠 + 1 + 切分粒度」</b>（默认配置 = <b>721</b>）"
                 "⇒ 设 600 时真实最大块是 <b>721</b> 而非 600。"
                 "⚠️ 解析处<b>强制 ≥ 切分粒度</b>（小于它会把切块逻辑逼进死角）",
        ),
        Param(
            key="chunk.min_chars", label="块长下限（字符）",
            type=TYPE_INT, default=60, min=0, max=500, recommended=60,
            ph="60", cls="u-w92", stage=9, risk=RISK_LOW,
            hint="短于此的块会被并入相邻块（避免产生大量「孤零零一句话」的碎片块）",
        ),
    ),
)

#: 全部组（P1 = transcribe；P2 = ocr；P4 = vision / table；P3 = chunk）。
GROUPS: tuple[Group, ...] = (TRANSCRIBE, OCR, VISION, TABLE, CHUNK)

#: 键 → 项（含不上界面的项，供 `resolve_config` 使用）
PARAMS: dict[str, Param] = {p.key: p for g in GROUPS for p in g.params}


# --------------------------------------------------------------------- 取值/钳制
def param(key: str) -> Param:
    """按键取项；未登记 ⇒ `KeyError`（**刻意不静默**：漏登记必须立刻炸）。"""
    try:
        return PARAMS[key]
    except KeyError as e:  # pragma: no cover - 只会在漏登记时命中
        raise KeyError(f"配置项未登记进注册表 params.py：{key!r}") from e


def default_of(key: str) -> Any:
    """内置默认值（`pick` 的第 4 个实参用它 —— 那才是默认值真源）。"""
    return param(key).default


def clamp(key: str, value: Any) -> Any:
    """把数值钳进该键的 `[min, max]`；非数值型原样返回。

    ⚠️ 这是"钳制写在解析处"的落实点：**DB 可被绕过界面直接改**，
      故界面约束不算数（`docs/INGEST_PARAMS.md` §四.4）。
    """
    p = param(key)
    if p.min is None and p.max is None:
        return value
    try:
        out = float(value)
    except (TypeError, ValueError):
        return p.default
    if p.min is not None:
        out = max(out, float(p.min))
    if p.max is not None:
        out = min(out, float(p.max))
    # 整数型保持整数（避免 1600.0 之类进配置对象）
    return int(out) if p.type == TYPE_INT else out


def keys_of(group_id: str) -> tuple[str, ...]:
    """某组的全部键（含不上界面者）—— 守卫用例用它比对 `ConfigOut` 字段集。"""
    g = next((x for x in GROUPS if x.id == group_id), None)
    if g is None:
        raise KeyError(f"未登记的配置组：{group_id!r}")
    return tuple(p.key for p in g.params)


def ui_fields(group_id: str) -> list[dict]:
    """`GET /settings/schema` 里某组的界面字段（`include_in_ui=False` 的项被滤掉）。

    ⚠️ 字段名与前端 `settings.js` 既有描述符**保持一致**（`key` 用**去组前缀**的短名，
    与 `GET /settings/{id}` 返回体的字段名一致），否则前端渲染会找不到值。
    """
    short = f"{group_id}."
    out: list[dict] = []
    for p in param_iter(group_id):
        if not p.include_in_ui:
            continue
        item: dict[str, Any] = {
            "key": p.key[len(short):] if p.key.startswith(short) else p.key,
            "label": p.label,
            "type": p.type,
            "default": p.default,
            "hint": p.hint,
            "risk": p.risk,
            "stage": p.stage,
        }
        if p.recommended is not None:
            item["recommended"] = p.recommended
        if p.min is not None:
            item["min"] = p.min
        if p.max is not None:
            item["max"] = p.max
        if p.options:
            item["options"] = [{"value": v, "label": lbl} for v, lbl in p.options]
        if p.ph:
            item["ph"] = p.ph
        if p.cls:
            item["cls"] = p.cls
        if p.ck_label:
            item["ck_label"] = p.ck_label
        out.append(item)
    return out


def param_iter(group_id: str) -> Iterable[Param]:
    """遍历某组的项（顺序 = 声明顺序 = 界面渲染顺序）。"""
    g = next((x for x in GROUPS if x.id == group_id), None)
    if g is None:
        raise KeyError(f"未登记的配置组：{group_id!r}")
    return g.params


def schema() -> list[dict]:
    """`GET /settings/schema` 的响应体：逐组给出展示元数据 + 界面字段。"""
    return [
        {
            "id": g.id,
            "title": g.title,
            "subtitle": g.subtitle,
            "path": g.path,
            "prefix": g.prefix,
            "has_test": g.has_test,
            "stage": g.stage,
            "order": g.order,
            "note": g.note,
            "fields": ui_fields(g.id),
        }
        for g in GROUPS
    ]
