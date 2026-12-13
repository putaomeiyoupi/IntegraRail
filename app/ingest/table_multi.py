"""多表页逐表结构化（R-0344）。

**为什么单独成文件**：`extract.py` 已逼近 800 行硬线（C16 守卫），且本逻辑只依赖
`region_route` / `table_struct` / `table_candidate`，与抽取主流程无耦合。
"""

from __future__ import annotations

import io
import logging
import re
from typing import TYPE_CHECKING, Optional

from . import region_route as region_route_mod
from . import table_candidate as table_candidate_mod
from . import table_struct as table_struct_mod
from . import trace as trace_mod

if TYPE_CHECKING:  # 仅类型：运行时导入 image 会与 table_struct 形成多余耦合
    from . import image

logger = logging.getLogger("app.ingest.table_multi")


def struct_multi(
    data: bytes,
    ocr: "image.OcrResult",
    route: "region_route_mod.RoutePlan",
    cfg: "table_struct_mod.TableConfig",
    *,
    sink: list | None = None,
    trace: "trace_mod.Trace | None" = None,
) -> Optional[str]:
    """多表页逐表结构化（R-0344）。**任何一张表失败，该表的行原样保留为正文**（绝不丢）。

    全部失败 ⇒ 返回 ``None``，调用方回落到「整页原文本」，行为与接入前一致。
    """
    import io

    from PIL import Image

    blocks: list[tuple[float, str]] = []
    outside = sorted(route.text_idx + route.unanchored_idx)
    if outside:
        blocks.append((min(ocr.rects[i][1] for i in outside),
                       "\n".join(ocr.lines[i] for i in outside)))
    ok = 0
    for group in route.tables:
        x0 = min(ocr.rects[i][0] for i in group)
        y0 = min(ocr.rects[i][1] for i in group)
        x1 = max(ocr.rects[i][2] for i in group)
        y1 = max(ocr.rects[i][3] for i in group)
        raw_lines = "\n".join(ocr.lines[i] for i in group)
        try:
            im = Image.open(io.BytesIO(data)).convert("RGB")
            box = (max(0, int(x0)), max(0, int(y0)), min(im.width, int(x1)), min(im.height, int(y1)))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                raise ValueError("表格区过小")
            crop = im.crop(box)
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            sub = region_route_mod.subset(ocr, group, offset=(box[0], box[1]),
                                          size=(crop.width, crop.height))
            out = table_struct_mod.structurize(buf.getvalue(), sub, cfg.vlm)
            # 门禁逐表比较（R-0344 收口条件）：A 与 B 在同一张裁剪图上比，互不干扰
            if out is not None and out.applied and out.text and getattr(cfg, "candidate", "b") in ("a", "auto"):
                cand = table_candidate_mod.run(
                    buf.getvalue(), sub.rects, (0, 0, crop.width, crop.height), sub.lines
                )
                nums = set(re.findall(r"\d+(?:\.\d+)?", " ".join(sub.lines)))
                head = out.text.splitlines()[0] if out.text else ""
                choice, why = table_candidate_mod.decide(
                    cand, out.text, nums,
                    delta=getattr(cfg, "delta", None),
                    b_cols=max(0, head.count("|") - 1),
                )
                if choice == "a" and cand is not None:
                    out = table_struct_mod.TableOutcome(text=cand.markdown, replaced=0)
                logger.info("[ingest] 多表第 %d 张：选 %s（%s）", len(blocks), choice, why)
        except Exception as exc:  # noqa: BLE001 — 单表失败不得影响其它表
            logger.warning("[ingest] 多表拆分：某张表结构化失败，保留原文：%s", exc)
            out = None
        if out is not None and out.applied and out.text:
            ok += 1
            blocks.append((y0, out.text))
        else:
            blocks.append((y0, raw_lines))  # 失败 ⇒ 原行保留（不许丢）
    if not ok:
        return None
    blocks.sort(key=lambda b: b[0])
    logger.info("[ingest] 多表页：%d 张表，成功 %d", len(route.tables), ok)
    if trace is not None:
        trace.mark_state(trace_mod.K_TABLE, trace_mod.STATE_OK)
    return "\n\n".join(t for _, t in blocks)
