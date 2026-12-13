# -*- coding: utf-8 -*-
"""一次性运维脚本：为存量附件回填 content_text（D-18 全文检索，2026-09-06）。

只补 ``content_text IS NULL`` 且扩展名可抽取的行；抽取失败静默跳过（保持 NULL，
下次运行会再试）。幂等：已抽取的行不动。默认 dry-run 只报告候选，``--apply``
才写库。

用法（项目根，venv 解释器）：
    python scripts/backfill_content_text.py           # dry-run
    python scripts/backfill_content_text.py --apply   # 实际写库
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, update  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.ingest.layout import resolve_config as resolve_layout_cfg  # noqa: E402
from app.ingest.options import ExtractOptions  # noqa: E402
from app.models import Attachment  # noqa: E402
from app.storage import open_bytes  # noqa: E402
from app.text_extract import extract_text, supported_ext  # noqa: E402


def _ext_of(name: str | None) -> str:
    return ("." + name.rsplit(".", 1)[-1].lower()) if name and "." in name else ""


async def main(apply: bool) -> int:
    async with SessionLocal() as db:
        rows = (await db.execute(
            select(Attachment).where(Attachment.content_text.is_(None))
        )).scalars().all()
        candidates = [r for r in rows if supported_ext(_ext_of(r.original_name))]
        print(f"content_text 为 NULL 共 {len(rows)} 行；其中可抽取类型 {len(candidates)} 行")
        if not apply:
            for r in candidates:
                print(f"  [dry-run] #{r.id} {_ext_of(r.original_name)} {r.original_name}")
            print("（--apply 实际抽取写库）")
            return 0
        done = fail = 0
        # F3（2026-09-19）：与上传路径 / 清洗管线用同一份 `layout.*` 配置。
        # ⚠️ 必须同源：否则「回填出来的老附件」与「新上传的附件」行序不同，
        # 而两者都进同一列 `content_text`，事后无从分辨（且回填是幂等的一次性动作，
        # 分类错误会永久留在库里）。解析失败退化为不重排，不阻断回填。
        try:
            layout_cfg = await resolve_layout_cfg(db)
        except Exception:  # noqa: BLE001
            layout_cfg = None
        for r in candidates:
            try:
                text = extract_text(
                    _ext_of(r.original_name), open_bytes(r.storage_key),
                    # ⚠️ 刻意**只给 `layout`**：与上传路径同一取舍 —— 回填产出的是
                    #    `content_text` 原文快照（与清洗块不同源，见 PII 双轨制），
                    #    带上 VLM 转写会让一次回填变成数小时的重操作。
                    ExtractOptions(layout=layout_cfg),
                )
            except Exception as e:  # noqa: BLE001  物理文件缺失等
                print(f"  [跳过] #{r.id} {r.original_name}：{e}")
                fail += 1
                continue
            if text:
                await db.execute(
                    update(Attachment).where(Attachment.id == r.id).values(content_text=text)
                )
                done += 1
                print(f"  [抽取] #{r.id} {r.original_name}（{len(text)} 字符）")
            else:
                fail += 1
                print(f"  [无文本] #{r.id} {r.original_name}")
        if done:
            await db.commit()
        print(f"完成：抽取 {done} 行 / 未产出 {fail} 行")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际写库（默认 dry-run）")
    raise SystemExit(asyncio.run(main(ap.parse_args().apply)))
