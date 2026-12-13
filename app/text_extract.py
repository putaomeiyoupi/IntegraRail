"""兼容薄壳：抽取实现已迁至 `app.ingest.extract`（见 `docs/INGEST_CLEANING_PLAN.md` §6 step 2）。

**为什么保留本模块**：既有调用方按老路径 import，薄壳让迁移做到「零调用方改动」——
- `app/seed.py`：种子数据正文；
- `scripts/backfill_content_text.py`：存量回填；
- ⚠️ 2026-09-20（D18）起 **`app/routers/attachments.py` 不再调用**它 —— 上传路径已不做
  内容抽取（`content_text` 改由后台清洗时写回，见 `app/ingest/pipeline.py`）。

**新代码请直接 `from ..ingest.extract import ...`**，不要再往这里加东西 ——
壳只做承转，任何新增逻辑都属于实现模块。

⚠️ 用**显式 re-export** 而非 `from .ingest.extract import *`：
`import *` 会连带导出 `io` / `logging` / `re` / `zipfile` 等实现细节，
把「本模块对外提供什么」变得不可判。等价迁移的价值在于**可核对**，
`tests/test_ingest_extract.py` 会逐名断言「壳导出的对象 is 实现里的同一个对象」。
私有护栏常量一并承转，避免下游按老路径取用时断裂。
⚠️ **2026-09-17 起护栏按类型分级**，原单一的 `_MAX_INPUT_BYTES`（4MB）已**取消** ——
它会把 10–50MB 的说明书/手册类 PDF 整体静默拦掉（实测一份 15.7MB 手册可抽出 22.7 万字符）。
下游若需「某类型的入参上限」，请调 `ingest.extract._input_limit(ext)`，
**不要**再假设存在统一上限。
"""
from __future__ import annotations

from .ingest.extract import (  # noqa: F401 —— 壳模块 re-export：tests/test_ingest_extract.py 逐项断言
    _MAX_OFFICE_BYTES, _MAX_PDF_BYTES, _MAX_TEXT_BYTES, _MAX_TEXT_CHARS, _TEXT_EXTS,
    extract_text, supported_ext,
)

__all__ = ["extract_text", "supported_ext"]
