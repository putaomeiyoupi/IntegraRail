"""文本清洗：归一化 + PII 脱敏 + 近重复去重 + 页眉页脚去噪 + 标题层级识别。

（`docs/INGEST_CLEANING_PLAN.md` step 3 §2，2026-09-17）

**本模块全是纯函数**：`str` 进、结构出，不碰数据库、不碰存储、不依赖模型。
于是既能被 worker 调用，也能被单测逐条钉住 —— 清洗是启发式密集区，
**没有单测就等于没有契约**。

**为什么 PII 必须在这里做**（方案 §3/§5）：清洗块会被 embedding 并**对外经 MCP 取用**，
脏数据一旦进了向量就永久留在库里。故脱敏排在**编码之前**的最后一站。

⚠️ **凭据类**（2026-09-23，`D9` / `R-0034`）**只收「有判别信号」的两档** —— ① **厂商前缀型**
（`sk-` / `AKIA` / `AIza` / `ghp_` / `xox*` / JWT 的 `eyJ`）② **标签锚定型**（键名或中文标签 + 值）。
**刻意不收**「**无标签**的高熵字母数字串」：那一档 2026-09-18 已判定会**大批误伤业务编号**——
实测备用码 `uIH4PRmE9eO151ij` 与合同号 / 设备序列号**完全同构**，当时因此改走**命名维度**
（`app/credential_guard.py` 按文件名 / 标题 / 标签**整篇隔离**）。
本处补的正是它遗留的缺口：**内嵌在普通文档里的凭据**（文件名正常 ⇒ 不会被命名隔离；
正文里夹一段 key ⇒ 此前 5 条 PII 规则也不认）会随清洗块经 MCP 流出。

⚠️ **与 `attachments.content_text` 的关系**：那个是**未脱敏**的正文快照，供主应用内部
全文检索（受 RBAC/ACL 保护）；本模块产出的是**脱敏后**的清洗块，供对外供料。
🔴 **不可动摇的不变量 = 「两轨只差脱敏」**：`content_text` **必须保持未脱敏**，
**不要**把 content_text 也一起脱敏 —— 会让业务侧原有的精确搜索失效。
⚠️ 2026-09-20（D18）起两者**同源**（都出自 worker 那一次抽取，见 `pipeline.process_attachment`），
但**同源 ≠ 可合并**：块要脱敏、快照不能脱敏，这是两列存在的理由。

⚠️ **本模块不做的事**（有意留白，勿凭"看起来该做"补上）：
- **不做模糊相似度去重**：阈值型相似度会误删「只差一个金额/型号」的实质内容。
  这里只去「归一化指纹完全相等」的段落 —— 对空白/标点/全半角差异免疫，但绝不误伤。
- **不做压缩替换、不改写原文**：输入输出的差异仅限于「噪声与敏感信息」，
  不重排、不改写、不总结。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from . import notes

logger = logging.getLogger("app.ingest.clean")

# 与 `extract._MAX_TEXT_CHARS` 对齐：清洗不应成为新的容量放大点
MAX_CLEAN_CHARS = 300_000


# --------------------------------------------------------------------------- PII
@dataclass(frozen=True)
class _PiiRule:
    name: str
    pattern: re.Pattern
    placeholder: str


# ⚠️ **规则顺序即优先级**，不可随意重排：
#  18 位身份证（`\d{17}[\dXx]`）同时满足银行卡的 `\d{16,19}`，
#  故身份证必须排在银行卡**之前**，否则身份证会被错标成「[银行卡]」。
# ⚠️ 全部规则带 `(?<!\d)` / `(?!\d)` 边界断言：20 位流水号**不会**被切成 16+4 而被误掩，
#  因为两侧都是数字，任何 16–19 位的子串都不满足边界。这条断言是防误伤的关键。
#: 2FA 校验码的「形状」片段（构造块，仅供 `totp_backup_code` 复用）：
#: 连字符型 `XXXX-XXXX`（含 GitHub 的 5-5 数字型）/ 8–20 位**同时含字母与数字**的串
#: / 8–20 位纯数字。⚠️ 三支都要求「整串边界」——否则会从长串里截一段出来。
_TOTP_CODE = (
    r"[A-Za-z0-9]{4,6}-[A-Za-z0-9]{4,8}"
    r"|(?=[A-Za-z0-9]{8,20}(?![A-Za-z0-9]))(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{8,20}"
    r"|(?<!\d)\d{8,20}(?!\d)"
)
#: 2FA 相关**标签**（中英）—— 值只有紧跟这类标签时才判为备用码（标签锚定是本规则精度的全部来源）
_TOTP_LABEL = (
    r"(?:备用码|备用验证码|恢复码|恢复代码|一次性密码|动态口令"
    r"|backup\s*codes?|recovery\s*codes?|one[-\s]?time\s*codes?)"
)
#: 凭据**键名**（窄口径）—— 与 `credential_guard.CREDENTIAL_NAME_PATTERN` 同族但**不复用**：
#: 那个是**文件名**判据（含「验证码」这类会大面积出现的词），此处还要兼容英文键名写法。
#: ⚠️ 分隔符必须是 `[ _-]?`（**含空格**）：实测 `API Key: …` 这种写法极常见，
#: 只允许 `-`/`_` 会整类漏检（冒烟即抓到 —— 漏检方向对本规则是**不可接受**的）。
_CRED_KEY = (
    r"(?:api[ _-]?key|api[ _-]?secret|access[ _-]?key|secret[ _-]?key|client[ _-]?secret"
    r"|access[ _-]?token|auth[ _-]?token|refresh[ _-]?token|bearer[ _-]?token|private[ _-]?key"
    r"|password|passwd|pwd|密钥|私钥|口令|密码|凭证|凭据)"
)
#: 键名之后的值：**非中文**的 token 字符集，≥4 位；排除 `none` / `null` 这类占位词
#: （配置文档里 `api_key = none` 极常见，掩掉它只会损失信息、不带来安全收益）
_CRED_VALUE = (
    r"(?!none\b|null\b|true\b|false\b|unset\b|empty\b|xxx+\b)"
    r"[A-Za-z0-9][A-Za-z0-9_\-\.\+/]{3,}"
)

PII_RULES: tuple[_PiiRule, ...] = (
    _PiiRule("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[身份证]"),
    _PiiRule("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[银行卡]"),
    _PiiRule("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机号]"),
    # 固定电话**强制要求连字符**：`0\d{2,3}-?\d{7,8}` 会让 `01234567890` 这类 11 位数字也被吞掉
    _PiiRule("tel", re.compile(r"(?<!\d)0\d{2,3}-\d{7,8}(?!\d)"), "[固话]"),
    _PiiRule("email", re.compile(r"[\w.+-]+\s?@\s?[\w-]+\.[\w.-]+"), "[邮箱]"),
    # ---------------------------------------------------------------- 凭据类（2026-09-23 新增）
    # ⚠️ 一律**追加在最后**，刻意不动前 5 条的相对顺序（顺序即优先级，见上方注）。
    # ⚠️ 规则顺序：前缀型排在标签型之前 —— 前缀型能给出**更准确的语义**（`[API 密钥]` 优于 `[凭据]`），
    #    而 `api_key = sk-…` 这类写法两者都能命中，先命中者胜。
    #
    # ① 厂商前缀型：前缀本身就是格式信号（**大小写敏感**，`AKIA` / `sk-` 都是约定写法）
    _PiiRule("api_key_prefixed", re.compile(
        r"(?<![A-Za-z0-9])(?:"
        r"sk-[A-Za-z0-9_\-]{20,}"                  # OpenAI / Anthropic（`sk-ant-…` 亦落此支）
        r"|AKIA[0-9A-Z]{16}"                       # AWS access key id
        r"|AIza[0-9A-Za-z_\-]{35}"                 # Google API key
        r"|gh[pousr]_[A-Za-z0-9]{36}"              # GitHub token
        r"|github_pat_[A-Za-z0-9_]{22,}"           # GitHub fine-grained PAT
        r"|xox[baprs]-[A-Za-z0-9\-]{10,}"          # Slack
        r")(?![A-Za-z0-9])"
    ), "[API 密钥]"),
    # ② JWT：三段 base64url 且头部固定 `eyJ`（`{"` 的 base64）—— 格式信号极强、误伤面几乎为零
    _PiiRule("jwt", re.compile(
        r"(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    ), "[JWT]"),
    # ③ 标签锚定型：**必须先出现键名**才掩值（键名即上下文）—— 这是「无格式串」也能安全覆盖的原因
    _PiiRule("credential_labeled", re.compile(
        rf"{_CRED_KEY}\s*[:=：]\s*{_CRED_VALUE}", re.IGNORECASE
    ), "[凭据]"),
    # ④ 2FA 备用码：标签锚定 + 校验码形状；**允许一行多个 / 跨行成列**（`\s+` 含换行），
    #    遇第一个「不像码」的 token 即停 —— 故不会顺着列表吞掉后面的正文。
    _PiiRule("totp_backup_code", re.compile(
        rf"{_TOTP_LABEL}\s*[:：]?\s*(?:(?:{_TOTP_CODE})(?:\s+(?:{_TOTP_CODE})){{0,11}})",
        re.IGNORECASE,
    ), "[备用码]"),
)

# 归一化用正则
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # 保留 \t(09) / \n(0a)
_WS_RUN_RE = re.compile(r"[ \t\u3000]+")                     # 含全角空格
_BLANK_RUN_RE = re.compile(r"\n{3,}")
_FINGERPRINT_RE = re.compile(r"[\s\W_]+")                    # 去空白与标点（保留中文字与字母数字）

# 标题模式 → (层级推导方式, 名称)
_MD_RE = re.compile(r"^(#{1,6})\s+\S")
_CN_CHAPTER_RE = re.compile(r"^第([0-9一二三四五六七八九十百零]+)(章|篇|节|条|款|项(?!目|部))")
# ⚠️ **「项」必须带否定前瞻**（2026-09-22 补，`项(?!目|部)`）：`项目` / `项目部` 是**机构与事务名**
# （实测合成合同页语料 `G:/datasets/oldscan_batch` 里「第三项目部」这类写法常见），
# 裸收 `项` 会把「第三项目部发出的通知」误判成标题 —— 误判代价高于漏判（本模块既定取舍）。
# 而真·条款标记「第一项 结算依据：…」在**同一批语料**里出现 5 处/份，此前全部漏判
# ⇒ 该批合同的 5 条条款挤在同一个块里（切块粒度过粗）。
# ⚠️ 上面字符类**必须含 `0-9`**（2026-09-17 补）：现代/译制文档普遍写「第0章」「第1章」，
# 只认中文数字会让这类文档的标题**整体漏判** —— 实测 `BecomeAnXcoder`（68 页编程教程）
# 因此只认出 **10 个标题**、块平均 936 字（远超 `CHUNK_TARGET_CHARS` 600）。
# 配套：`rejoin_split_headings()` 负责修复 PDF 抽取把「第0章 标题」拆成三行的情况。
_CN_NUM_RE = re.compile(r"^([一二三四五六七八九十]+)[、.．]\s*")
_CN_PAREN_RE = re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]\s*")
# ⚠️ 数字编号：**分隔符后必须有标题文字，且那文字不能只是数字**（2026-09-22 修，实测缺陷）。
#
# 旧写法 `^(\d+(?:\.\d+)*)[、.．\s]` 只要求「数字 + 分隔符」，于是**金额行会被当成标题**：
# `2318.58` 会回溯匹配成 `2318` + 分隔符 `.`（那个点其实是**小数点**）⇒ 后果是双重的：
#   ① 切分点错位（`chunk._sections` 按标题切）⇒ 票据被切成几十个碎块；
#   ② 面包屑变成金额串（`content = f"【2318.58】\n…"`、`heading_path="2318.58"`），
#      而面包屑**进正文参与 embedding** ⇒ 检索"2318.58"会因**元数据**命中，属噪声。
# 实测（100 张真实手机拍摄票据）：686 个"标题"里 **531 个是纯数字**。
#
# 收紧为「编号 + 分隔符 + 非数字标题」后：`1 概述` / `1.2 范围` / `1.2.3 细则` 全部不受影响
# （既有 13 种标题形态用例全绿），而 `2318.58` / `7.95` / `2216.00` / 裸 `1` 不再命中。
# ⚠️ 代价：**裸编号行**（单独一行的 `1.2`、标题写在下一行）不再算标题 —— 与本模块
#    「误判代价高于漏判」的既定取舍一致（漏判只退化为固定窗口切分，不会出错）。
_NUM_RE = re.compile(r"^(\d+(?:\.\d+)*)[、.．\s]\s*(\S.*)$")
#: 分隔符之后的那段若**只是数字/金额符号**，就不是标题文字（那是小数被切开的产物）
_NUMERIC_ONLY_RE = re.compile(r"^[\d\s.,，、．%‰￥¥$]+$")
#: PII 占位符（`[手机号]` / `[身份证]` …）—— **从 `PII_RULES` 派生**，勿另抄一份字面量：
#: 加一条 PII 规则时这里自动跟上（否则新占位符会被当成"实义标题文字"）。
_PLACEHOLDER_RE = re.compile("|".join(re.escape(r.placeholder) for r in PII_RULES))


def _title_text_is_meaningless(rest: str) -> bool:
    """`_NUM_RE` 分隔符之后的那段文字是否**无实义** ⇒ 不算标题。

    两种无实义，都必须拒绝：

    1. **只是数字**（`1. 2318.58`）—— 那就是小数被回溯切开的产物（2026-09-22 修，
       实测 686 个"标题"里 531 个是纯数字）。
    2. **只是 PII 占位符**（`1. [手机号]`）—— ⚠️ 这是**脱敏引起的判定翻转**：
       原文 `1. 13800138000` 因"只是数字"**不**算标题，脱敏成 `1. [手机号]` 后
       反而**通过**了判定 ⇒ 该行被提成标题、**从正文里消失**，且
       `heading_path` 变成 `1. [手机号]` 随面包屑进正文污染检索。

    ⇒ 原则：**脱敏只许改写"内容"，不得改变"结构决策"**（与 `clean_text` 里
    「去重必须早于脱敏」同一条理由）。故占位符与数字**同等对待**；
    而 `1. 联系人 [手机号]` 仍算标题（有实义文字）。
    """
    stripped = _PLACEHOLDER_RE.sub("", rest).strip()
    return not stripped or bool(_NUMERIC_ONLY_RE.match(stripped))
# 大写字母编号（`A.` / `B）` / `C、`）—— 合同附件与测试文档里很常见的分节写法。
# ⚠️ 只认**大写**：小写 `a.` 更可能是正文里的子项序号，收进来会大面积误判。
# 实测来源：`uploads/.../900d5113….png`（扫码功能测试页）整篇用 A./B./C. 分节，
# 少了这条规则时 headings=0，整篇退化成单块。
_ALPHA_RE = re.compile(r"^([A-Z])[.、．)）]\s*\S")

# 标题行长度上限：超过这个长度更像正文而非标题（误判代价高于漏判）
MAX_HEADING_CHARS = 60
# 页眉页脚去噪的默认阈值（保守，理由见 strip_repeated_headers）
HEADER_MIN_REPEATS = 3
HEADER_MAX_CHARS = 80


@dataclass(frozen=True)
class Heading:
    """标题：`line_no` 是它在**清洗后文本**中的 0 基行号，供切分定位。"""
    line_no: int
    level: int
    title: str


@dataclass
class CleanResult:
    text: str
    headings: list[Heading] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)


# ------------------------------------------------------------------- 各步纯函数
def normalize_newlines(text: str) -> str:
    """`\\r\\n` / `\\r` 统一为 `\\n`（Windows 上传的文档全靠这一步）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def strip_control_chars(text: str) -> str:
    """去掉 C0/C1 控制符（保留 `\\t` 与 `\\n`）。

    ⚠️ 分页符 `\\f`（\\x0c）在此被**删除**而非保留：`extract` 目前不产出分页符
    （PDF 逐页文本用 `\\n` 串联后页边界已丢失），留着它只会变成检索噪声。
    若将来让 extract 保留分页以支持更准的页眉页脚识别，需同步改这一行。
    """
    return _CTRL_RE.sub("", text)


def normalize_lines(text: str) -> str:
    """逐行去尾空白 + 行内连续空格/Tab/全角空格折叠为单空格。"""
    return "\n".join(_WS_RUN_RE.sub(" ", ln.rstrip()) for ln in text.split("\n"))


def collapse_blank_lines(text: str) -> str:
    """2 行以上连续空行折叠为 1 行（段落分隔保留，视觉空档不留）。"""
    return _BLANK_RUN_RE.sub("\n\n", text)


def redact_pii(text: str) -> tuple[str, dict[str, int]]:
    """PII 脱敏：命中即整段替换为占位符（如 `[手机号]`），返回计数供观测。

    为什么不做「138****5678」式半掩：清洗块会经 MCP 对外供料，
    半掩仍泄露前 3 后 4 位（足以撞库/社工）。占位符则彻底截断，
    同时**保留「此处有一个手机号」的语义**，不至于让检索完全失去线索。
    """
    counts: dict[str, int] = {}
    for rule in PII_RULES:
        text, n = rule.pattern.subn(rule.placeholder, text)
        if n:
            counts[rule.name] = n
    return text, counts


def _fingerprint(paragraph: str) -> str:
    """段落指纹：去空白 + 去标点 + 转小写。

    对「同一段落在不同页被重复粘贴」「全角/半角混用」「多一个空格」免疫，
    但对**任何实质字符差异**（含数字）敏感 —— 这正是我们要的分辨率。
    """
    return _FINGERPRINT_RE.sub("", paragraph).lower()


def dedupe_paragraphs(text: str, *, min_chars: int = 20) -> tuple[str, int]:
    """去掉指纹完全相同的重复段落，返回 (新文本, 删除数)。

    `min_chars` 以下的短段落（如单独一行的小标题、`---` 分隔线）**不参与去重** ——
    它们的重复是正常排版，删掉会破坏结构。
    """
    blocks = text.split("\n\n")
    seen: set[str] = set()
    kept: list[str] = []
    removed = 0
    for block in blocks:
        core = block.strip()
        if len(core) < min_chars:
            kept.append(block)
            continue
        fp = _fingerprint(core)
        if not fp:  # 纯标点/纯符号块：不参与去重
            kept.append(block)
            continue
        if fp in seen:
            removed += 1
            continue
        seen.add(fp)
        kept.append(block)
    return "\n\n".join(kept), removed


def strip_repeated_headers(
    text: str, *, min_repeats: int = HEADER_MIN_REPEATS, max_chars: int = HEADER_MAX_CHARS
) -> tuple[str, int]:
    """去掉疑似页眉/页脚：**短、反复出现、且出现间距均匀**的行。

    ⚠️ **局限必须知道**：`extract` 不产出分页符（PDF 逐页文本拼成一段后页边界已丢失），
    故这里只能用「同一短行在全文反复出现」这个**弱信号**，无法真正按页判定。

    为压住误删风险（正文里反复出现的小标题/表头绝不能删），条件三重收紧：
    1. 行长度 ≤ `max_chars`（页眉页脚总是短的）；
    2. 出现次数 ≥ `min_repeats`；
    3. **出现间距均匀**（相邻出现位置的间距，标准差 < 均值的 30%）——
       页眉页脚按页规律出现，正文重复项（如小标题）则分布随意。

    三条同时满足才删，宁可漏判也不误删。
    """
    lines = text.split("\n")
    positions: dict[str, list[int]] = {}
    for i, ln in enumerate(lines):
        key = ln.strip()
        if key and len(key) <= max_chars:
            positions.setdefault(key, []).append(i)

    drop: set[int] = set()
    for key, idxs in positions.items():
        if len(idxs) < min_repeats:
            continue
        gaps = [b - a for a, b in zip(idxs, idxs[1:])]
        mean = sum(gaps) / len(gaps)
        if mean <= 0:
            continue
        var = sum((g - mean) ** 2 for g in gaps) / len(gaps)
        if (var ** 0.5) / mean < 0.3:  # 间距够均匀 → 像按页出现的页眉页脚
            drop.update(idxs)

    if not drop:
        return text, 0
    return "\n".join(ln for i, ln in enumerate(lines) if i not in drop), len(drop)


#: 独立成行的「纯编号」（`0章` / `三节` / `第` 的下半截）—— 见 `rejoin_split_headings`
_NUM_ONLY_CHAPTER_RE = re.compile(r"^([0-9一二三四五六七八九十百零]{1,4})\s*([章节篇])$")
#: 重连时允许并入的标题文本长度上限（超过则视为正文，不并入）
_TAIL_HEADING_MAX = 40


def _try_append_title(lines: list[str], i: int, n: int, prefix: str) -> tuple[str, int]:
    """尝试把 ``lines[i]`` 作为标题文本并入 ``prefix``；返回 ``(结果, 新下标)``。"""
    if i < n:
        tail = lines[i].strip()
        if (
            tail
            and len(tail) <= _TAIL_HEADING_MAX
            and not _NUM_ONLY_CHAPTER_RE.match(tail)
            and not tail.startswith("第")
        ):
            return f"{prefix} {tail}", i + 1
    return prefix, i


def rejoin_split_headings(text: str) -> str:
    """重连被**跨行拆断**的标题编号（PDF 抽取的典型产物，2026-09-17）。

    实测（`BecomeAnXcoder` 68 页 PDF）：原文「第0章 在开始之前」被 pypdf 抽成**三行**
    —— `第` / `0章` / `在开始之前` ⇒ `_CN_CHAPTER_RE`（要求 `^第X章`）完全失效 ⇒
    该文档**只识别出 10 个标题**、块平均 936 字（远超 `CHUNK_TARGET_CHARS` 600）。

    规则（**刻意保守：只在「整行仅编号」时触发**，避免误合并正文）：
    1. `第` 独占一行 + 下一行 `N章` ⇒ 合成 `第N章`，再尝试并入紧随的标题文本；
    2. `N章` 独占一行（无「第」，目录页常见）⇒ 同样并入下一行标题文本。

    ⚠️ 两道保险，防止把正文误当标题：并入文本 ≤ `_TAIL_HEADING_MAX` 字，
    且本身不是编号行（否则「1章」+「2章」会被并成一行）。
    """
    lines = text.split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        cur = lines[i].strip()
        # 形式 1：独立一行的「第」 + 下一行「N章」
        if cur == "第" and i + 1 < n:
            m = _NUM_ONLY_CHAPTER_RE.match(lines[i + 1].strip())
            if m:
                merged, j = _try_append_title(
                    lines, i + 2, n, f"第{m.group(1)}{m.group(2)}"
                )
                out.append(merged)
                i = j
                continue
        # 形式 2：独立一行的「N章」
        m2 = _NUM_ONLY_CHAPTER_RE.match(cur)
        if m2:
            base = f"{m2.group(1)}{m2.group(2)}"
            merged, j = _try_append_title(lines, i + 1, n, base)
            if merged != base:          # 只有成功并入标题文本才算「重连」
                out.append(merged)
                i = j
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _chapter_level(marker: str) -> int:
    """「章/篇」=1，「节」=2，「条/款」=3，「项」=4（2026-09-22 补「项」）。

    层级只用于 `heading_path` 的**嵌套展示**；数值本身不参与切分判定。
    """
    return {"章": 1, "篇": 1, "节": 2, "条": 3, "款": 3, "项": 4}.get(marker, 1)


def detect_headings(text: str, *, max_chars: int = MAX_HEADING_CHARS) -> list[Heading]:
    """识别标题行及其层级（供 `chunk.py` 做结构化切分）。

    只认**明确的结构标记**（Markdown `#`、`第X章/节/条`、`一、`、`（一）`、`1.2.3`、`A.`），
    **不使用**「短行 + 前后空行」这类弱信号 —— 误判标题会让切分点错位，
    代价高于漏判；漏判只是退化成固定窗口切分，不会出错。
    """
    out: list[Heading] = []
    for i, raw in enumerate(text.split("\n")):
        line = raw.strip()
        if not line or len(line) > max_chars:
            continue
        m = _MD_RE.match(line)
        if m:
            out.append(Heading(i, len(m.group(1)), line.lstrip("# ").strip()))
            continue
        m = _CN_CHAPTER_RE.match(line)
        if m:
            out.append(Heading(i, _chapter_level(m.group(2)), line))
            continue
        if _CN_NUM_RE.match(line):
            out.append(Heading(i, 1, line))
            continue
        if _CN_PAREN_RE.match(line):
            out.append(Heading(i, 2, line))
            continue
        m = _NUM_RE.match(line)
        if m and not _title_text_is_meaningless(m.group(2)):
            # `1` → 1 级；`1.2` → 2 级；`1.2.3` → 3 级（点数 + 1）
            # ⚠️ `group(2)` = 分隔符之后的标题文字；它若"无实义"（只是数字 / 只是 PII 占位符），
            #    就不是标题 —— 判据与理由见 `_title_text_is_meaningless`。
            out.append(Heading(i, m.group(1).count(".") + 1, line))
            continue
        if _ALPHA_RE.match(line):
            out.append(Heading(i, 1, line))
    return out


# --------------------------------------------------------------------- 编排入口
def clean_text(
    raw: str | None,
    *,
    redact: bool = True,
    dedupe: bool = True,
    strip_headers: bool = True,
    sink: Optional[list] = None,
) -> CleanResult:
    """清洗管线（顺序有讲究，勿随意调整）：

    1. 换行统一 → 2. 去控制符 → 3. 行内归一 → 4. 空行折叠
       → **4.5 标题行重连**（PDF 抽取常把「第0章 标题」拆成多行 ⇒ 不修则标题识别失效）
       → 5. **页眉页脚去噪**（必须在去重之前：它是按「行重复」判的，
            若先去重把重复段落合掉，页眉的重复特征会被破坏）
       → 6. **近重复段落去重**（⚠️ **必须在脱敏之前** —— 2026-09-22 更正顺序，理由见下）
       → 7. **PII 脱敏** → 8. 标题识别 → 9. 收尾 strip

    🔴 **铁律：脱敏只许改写「内容」，不得改变「结构决策」**（2026-09-22 定）
    —— 页眉去噪 / 段落去重 / 标题判定都属于结构决策，一律跑在**未脱敏文本**上。
    违反的两处**都出过真实缺陷**：

    - **去重**（本函数内）：先脱敏 ⇒ 只差一个手机号的两段指纹相同 ⇒ **合并掉一条记录**
      （实测：删 1 段 / 80 字 vs 保留 / 174 字）。
    - **标题判定**（`detect_headings`）：先脱敏 ⇒ `1. 13800138000` 本来是"只是数字"不算标题，
      脱敏成 `1. [手机号]` 后**反而算标题** ⇒ 该行从正文消失 + `heading_path` 被占位符污染
      （实测：标题数 0 → 5）。判据已收到 `_title_text_is_meaningless`。

    三个开关默认全开，供测试与将来按 owner_type 分化策略时单独关闭。

    ``sink``（2026-09-20）：**降级出口**（见 `app/ingest/notes.py`）。本模块**唯一**会上报的降级
    是「整体异常 ⇒ 退回仅归一化」（文末 ``except``）；正常路径（含页眉去噪 / 去重 / 脱敏的命中）
    **一律不上报**，它们只进 `CleanResult.stats`。``None``（默认）⇒ 行为与接入前逐字相同。
    """
    if not raw:
        return CleanResult("", [], {})
    try:
        text = normalize_newlines(raw)
        text = strip_control_chars(text)
        text = normalize_lines(text)
        text = collapse_blank_lines(text)
        # 4.5 **标题行重连**：PDF 抽取常把「第0章 标题」拆成多行 ⇒ 标题识别会整体失效
        #     （实测见 `rejoin_split_headings`）。只依赖行结构，且必须早于 `detect_headings`。
        text = rejoin_split_headings(text)

        stats: dict[str, int] = {}
        if strip_headers:
            text, n = strip_repeated_headers(text)
            if n:
                stats["headers_removed"] = n
        # ⚠️ **去重必须早于脱敏**（2026-09-22 更正：原顺序正好相反）。
        #    旧顺序的理由是"不然只差号码的两段不会被合并"—— 实测后判定那是**错的方向**：
        #    去重按**指纹**判重，先脱敏会让 `138…0` 与 `139…1` 双双变成 `[手机号]`
        #    ⇒ 指纹相同 ⇒ **合并掉一条真实记录**。而"只差一个 PII 值"的两段
        #    几乎总是**两条独立业务记录**，合并 = 丢内容。逐字相同的真·重复样板
        #    在两种顺序下都会被合并 ⇒ 换顺序不损失去重本身的收益。
        if dedupe:
            text, dup = dedupe_paragraphs(text)
            if dup:
                stats["dup_paragraphs"] = dup
        if redact:
            text, pii = redact_pii(text)
            for k, v in pii.items():
                stats[f"pii_{k}"] = v

        text = collapse_blank_lines(text).strip()[:MAX_CLEAN_CHARS]
        return CleanResult(text, detect_headings(text), stats)
    except Exception as e:  # noqa: BLE001  清洗失败不得阻断管线：退化为「只归一化」
        logger.warning("清洗失败，退回仅归一化结果：%s", e)
        # ⭐ **回退也必须遵守脱敏**（2026-09-20 `D21`）—— 这是**安全要求**，不是质量取舍：
        #    清洗块是**经 MCP 对外供料**的那一轨（见本模块顶部「PII 双轨制」）⇒ 回退路径若跳过
        #    `redact_pii`，等于"一次降级"就把**未脱敏内容**放了出去。原实现（`D21` 登记时）
        #    只把这一事实**可见化**（降级文案点明"本路径未脱敏"），**行为未改** ⇒ 本次修掉。
        # ⚠️ 刻意**不 try 包住 `redact_pii`**：脱敏自身若失败，异常**直接冒泡** ——
        #    上层 `pipeline.process_attachment` 会把它变成 `_mark_failed`（任务失败 + 退避重试）
        #    ⇒ 宁可"这次没有任何内容"，也**绝不**把未脱敏内容当成功写进库。
        #    （这条不属"重试对确定性 bug 无效"那一类：它是**极端兜底**，正常路径不会走到。）
        fallback = collapse_blank_lines(normalize_lines(strip_control_chars(normalize_newlines(raw))))
        fallback_stats: dict[str, int] = {}
        if redact:
            fallback, pii = redact_pii(fallback)
            for k, v in pii.items():
                fallback_stats[f"pii_{k}"] = v
        detail = f"退回仅归一化（{type(e).__name__}）"
        if redact:
            # ⚠️ 文案随之更正：旧文案说"本路径未脱敏"（当时是事实），现在已补脱敏 ——
            #    留着旧话会让用户误以为内容仍含明文 PII（而实际已脱敏），属**假警报**。
            detail += "（已补脱敏）"
        notes.add(sink, "clean", detail)
        return CleanResult(
            fallback.strip()[:MAX_CLEAN_CHARS], detect_headings(fallback), fallback_stats
        )
