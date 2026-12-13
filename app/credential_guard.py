"""凭据类文档的**整篇隔离**（2026-09-18）。

## 背景：为什么不能靠内容正则

⚠️ **2026-09-23 收窄（`D9` / `R-0034`）**：本节原结论写作「凭据类**没有可辨识格式** ⇒ 内容正则
**永远**覆盖不到」。**该表述过宽，已更正** —— 凭据里有**两档确实带判别信号**，已在
`clean.py::PII_RULES` 落地：① **厂商前缀型**（`sk-` / `AKIA` / `AIza` / `ghp_` / `xox*` / JWT 的 `eyJ`）
—— 前缀本身即格式；② **标签锚定型**（键名或中文标签 + 值，如 `API Key: …`、`备用码：…`）
—— **标签即上下文**，正是「无格式串」缺的那一半。
⇒ 本模块与内容规则是**互补的两层**，不是二选一：
   本模块管「**整篇就是凭据**的文档」（按命名，不看正文），
   内容规则管「**内嵌在普通文档里的凭据**」（文件名正常 ⇒ 本模块看不到）。

**但下面这条结论今天仍然成立** —— `clean.py` 至今**不收**「**无标签**的高熵字母数字串」：

实测（2026-09-18）：附件 #46「TB备用验证码.pdf」整篇就是 teambition 的两步验证备用码，
形如 `uIH4PRmE9eO151ij` —— 与普通编号 / 序列号**完全同构**。
若为此写「16 位字母数字混合」这类内容规则，会**大批误伤业务编号**（合同号、设备序列号）。
🔴 **该排除项由用例钉住**：`tests/test_ingest_clean_chunk.py::test_credential_rules_do_not_overreach`
的第一条守卫就是这个串 —— 将来若有人把规则放宽成「高熵串即掩」，它会当场变红。

## 因此换一个维度：按「命名」判定整篇

本模块按**文件名 / 标题 / 标签名**判定该附件是否属于凭据类文档，命中即**整篇隔离**。

- ✅ **不误伤内容**：编号、序列号写在**内容**里，不在文件名里 —— 实测 834 个真实业务文件名
  命中率 **0.00%**（而目标文件「TB备用验证码.pdf」正常命中）。
- ⚠️ **代价一：依赖命名规范** —— 改个名就失效。
  （2026-09-23 起**部分缓解**：内嵌凭据会被 `clean.py` 的两档内容规则掩掉，但只覆盖
  「有厂商前缀」或「带键名/中文标签」的写法，整篇裸码仍只能靠本模块。）
- ⚠️ **代价二：会误隔离** —— 如「密码锁安装说明.pdf」「Key Account 客户名单.xlsx」。
  缓解：**误隔离方向是安全的**（少给内容、不泄露），且**必须可见**
  （见下「可见性」）。

## 关键词取「窄口径」

**刻意不含**单独的 `key` / `token` —— 它们是英文常用词（Keyboard / keynote / Key Account），
纳入会造成明显误伤。只认语义明确的凭据词。

## 可见性（硬要求）

⚠️ **绝不静默剔除**（本项目最忌讳「静默无效」）。隔离必须让使用方看见：

- 检索：返回体带 `isolated_hits`（**只给条数**，不泄露被隔离文档的内容或文件名）；
- 取文件：`kb_get_file` 的 `note` 说明「因凭据隔离不提供正文」，
  与「确实无正文」明确区分 —— 否则使用方会去排查错误的方向。

## 生效范围

⚠️ **只在 MCP（对外供料面）生效**。主应用是内部检索、使用者已过 RBAC + 标签 ACL，
按「内部明文化」原则**不隔离** —— 否则内部连自己的运维文档都搜不到。
（`routers/attachments.py` 调用时显式传 `exclude_isolated=False`。）
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

#: 凭据类关键词（**窄口径**：不含单独的 key / token）。
#:
#: ⚠️ **本 pattern 是唯一真源**：SQL 侧（`attachment_query.py` 的 `~*` 条件）
#: 直接取 `CREDENTIAL_NAME_PATTERN.pattern`，**不要另写一份字面量** ——
#: Python 判定与 SQL 判定必须逐字同源，否则会出现「搜得到但取不到」这类不一致。
CREDENTIAL_NAME_PATTERN = re.compile(
    r"密码|口令|验证码|备用码|密钥|私钥|凭据|secret|password|passwd|credential"
    r"|private[_-]?key|api[_-]?key",
    re.IGNORECASE,
)

#: 隔离说明（对外文案）。⚠️ 必须同时说清「是什么」与「可能是误判、如何解除」——
#: 只写「已隔离」会让使用方无从判断该怎么办。
ISOLATION_NOTE = (
    "该文件按「凭据类文档」**整篇隔离**：文件名 / 标题 / 标签命中凭据关键词"
    "（如 密码、验证码、密钥、secret、credential）。隔离后**不参与对外检索、不提供正文**。"
    "⚠️ 这是按**命名**做的保守措施，可能误判；若确属正常文档，"
    "请改名（去掉该类词）或联系管理员。"
)


def isolation_reason(
    *,
    original_name: Optional[str] = None,
    title: Optional[str] = None,
    tag_names: Optional[Iterable[str]] = None,
) -> Optional[str]:
    """返回命中的**字段名与文本**（供日志/排障）；未命中返回 `None`。

    与 `is_isolated` 同一判据，只是额外告诉调用方「是哪一项命中的」——
    排障时「为什么这个文件被隔离」必须能一眼看出，否则只能靠猜。
    """
    for field, text in (("文件名", original_name), ("标题", title)):
        if text and CREDENTIAL_NAME_PATTERN.search(text):
            return f"{field}命中凭据关键词：{text}"
    for name in tag_names or ():
        if name and CREDENTIAL_NAME_PATTERN.search(name):
            return f"标签名命中凭据关键词：{name}"
    return None


def is_isolated(
    *,
    original_name: Optional[str] = None,
    title: Optional[str] = None,
    tag_names: Optional[Iterable[str]] = None,
) -> bool:
    """该附件是否应整篇隔离（按文件名 / 标题 / 标签名任一命中）。"""
    return isolation_reason(
        original_name=original_name, title=title, tag_names=tag_names
    ) is not None
