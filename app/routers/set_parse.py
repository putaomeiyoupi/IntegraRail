"""/settings · 文档解析配置（阅读顺序 / 表格 / 转写 / 切块 / OCR）（R-0340：按域拆出）。"""
import logging
from dataclasses import replace
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..deps import get_db
from ..ingest import chunk as chunk_mod
from ..ingest import image as image_mod
from ..ingest import layout as layout_mod
from ..ingest import table_struct as table_struct_mod
from ..ingest import transcribe as transcribe_mod
from ..permissions import require_permission

from .settings import _apply_fields, _delete_key

router = APIRouter(prefix="/settings", tags=["系统设置"])
logger = logging.getLogger(__name__)


_LAYOUT_FIELD_TO_KEY: dict[str, str] = {
    "enabled": layout_mod.K_ENABLED,
    "strategy": layout_mod.K_STRATEGY,
    "x_gap_ratio": layout_mod.K_X_GAP_RATIO,
    "y_gap_ratio": layout_mod.K_Y_GAP_RATIO,
    "regions": layout_mod.K_REGIONS,
}
_TRANSCRIBE_FIELD_TO_KEY: dict[str, str] = {
    "enabled": transcribe_mod.K_ENABLED,
    "api_base": transcribe_mod.K_API_BASE,
    "model": transcribe_mod.K_MODEL,
    "api_key": transcribe_mod.K_API_KEY,
    "timeout_seconds": transcribe_mod.K_TIMEOUT,
    "max_tokens": transcribe_mod.K_MAX_TOKENS,
    "mode": transcribe_mod.K_MODE,
    "digit_coverage": transcribe_mod.K_DIGIT_COVERAGE,
    "trigger_low_score_ratio": transcribe_mod.K_TRIGGER_LOW_SCORE_RATIO,
    "low_score_threshold": transcribe_mod.K_LOW_SCORE_THRESHOLD,
    "vlm_max_side": transcribe_mod.K_VLM_MAX_SIDE,
}
_TABLE_FIELD_TO_KEY: dict[str, str] = {
    "enabled": table_struct_mod.K_TABLE_ENABLED,
    "candidate": table_struct_mod.K_TABLE_CANDIDATE,
    "delta": table_struct_mod.K_TABLE_DELTA,
}
_CHUNK_FIELD_TO_KEY: dict[str, str] = {
    "target_chars": chunk_mod.K_TARGET_CHARS,
    "overlap_chars": chunk_mod.K_OVERLAP_CHARS,
    "max_chars": chunk_mod.K_MAX_CHARS,
    "min_chars": chunk_mod.K_MIN_CHARS,
}
_OCR_FIELD_TO_KEY: dict[str, str] = {
    "idle_unload_seconds": image_mod.K_IDLE_UNLOAD,
    "pdf_max_pages": image_mod.K_PDF_MAX_PAGES,
}
def _layout_to_out(cfg: layout_mod.LayoutConfig) -> schemas.LayoutConfigOut:
    """把阅读顺序 effective 配置转成响应模型（**本组无密钥字段**，故无 `has_api_key`）。"""
    return schemas.LayoutConfigOut(
        enabled=cfg.enabled,
        strategy=cfg.strategy,
        x_gap_ratio=cfg.x_gap_ratio,
        y_gap_ratio=cfg.y_gap_ratio,
        regions=cfg.regions,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


def _table_to_out(cfg: table_struct_mod.TableConfig) -> schemas.TableConfigOut:
    """表格结构化配置 → 响应模型（转换集中此处，勿在端点里散拼字段）。

    ⚠️ 只有 `enabled`：VLM 连接参数**跟随 `transcribe.*`**，本组不复述（见 schema 的说明）。
    """
    return schemas.TableConfigOut(
        enabled=cfg.enabled,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


def _transcribe_to_out(cfg: transcribe_mod.TranscribeConfig) -> schemas.TranscribeConfigOut:
    """把转写 effective 配置转成响应模型（**绝不带出 api_key 明文**）。"""
    return schemas.TranscribeConfigOut(
        enabled=cfg.enabled,
        api_base=cfg.api_base,
        model=cfg.model,
        has_api_key=bool(cfg.api_key),
        timeout_seconds=cfg.timeout,
        max_tokens=cfg.max_tokens,
        mode=cfg.mode,
        digit_coverage=cfg.digit_coverage,
        trigger_low_score_ratio=cfg.trigger_low_score_ratio,
        low_score_threshold=cfg.low_score_threshold,
        vlm_max_side=cfg.vlm_max_side,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


def _chunk_to_out(cfg: chunk_mod.ChunkConfig) -> schemas.ChunkConfigOut:
    """切块组 effective 配置 → 响应模型（D28/P3）。"""
    return schemas.ChunkConfigOut(
        target_chars=cfg.target_chars,
        overlap_chars=cfg.overlap_chars,
        max_chars=cfg.max_chars,
        min_chars=cfg.min_chars,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


def _ocr_to_out(cfg: image_mod.OcrConfig) -> schemas.OcrConfigOut:
    """OCR 组 effective 配置 → 响应模型（D28/P2）。"""
    return schemas.OcrConfigOut(
        idle_unload_seconds=cfg.idle_unload_seconds,
        pdf_max_pages=cfg.pdf_max_pages,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


# ------------------------------------- VLM 文档转写（transcribe，D6，2026-09-21）
@router.post("/transcribe/test", response_model=schemas.TranscribeTestOut,
             summary="测试 VLM 文档转写连接")
async def test_transcribe(
    payload: Optional[schemas.TranscribeConfigIn] = None,
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """测试服务可达性并**列出可用模型**（供核对模型 id 是否写错）。

    支持**「先测后存」**：请求体若给了 ``api_base`` / ``model`` / ``api_key``，
    则用这些值做**临时覆盖**（**不落库**）后再测。

    ⚠️ **刻意不触发推理**（与 ``/vision/test`` 同一条理由）：VLM 首次调用会加载整个模型
    （本机约 5.8 GiB 显存），在配置界面上点一下按钮就把显存占住、甚至 OOM，是不可接受的副作用。
    ⇒ 本端点只能证明「**服务可达 + 模型已下载**」，**不能**证明「模型能加载并出转写」；
    后者只能在真实清洗任务中体现（失败会走降级，在 `attachments.clean_note` 里可见）。

    ⚠️ 本组与「图生文」那一组**默认连同一台服务**（同一 `api_base` / `model`，且都复用同一台 VLM）
    ⇒ 两组都没改过时，两个「测试连接」按钮结果相同 —— 这是**预期**：两组配置独立可改，
    各测各的才有意义（核对各自的模型 id 是否写错）。
    """
    cfg = await transcribe_mod.resolve_config(db)

    # 临时覆盖（只支持最需要预试的三个字段；其余用 effective 值）
    if payload is not None:
        provided = payload.model_dump(exclude_unset=True)
        overrides: dict = {}
        for field in ("api_base", "model", "api_key"):
            if provided.get(field):
                overrides[field] = str(provided[field]).strip()
        if overrides:
            cfg = replace(cfg, **overrides)

    import time as _time

    t0 = _time.perf_counter()
    try:
        ids = list(await transcribe_mod.list_models(cfg))
    except Exception as e:  # noqa: BLE001  探活失败是**预期结果**，不是服务端错误
        return schemas.TranscribeTestOut(
            ok=False,
            error=f"无法连接 VLM 转写服务（{cfg.api_base}）：{e}",
            model=cfg.model,
            latency_ms=round((_time.perf_counter() - t0) * 1000, 1),
        )
    return schemas.TranscribeTestOut(
        ok=True,
        model=cfg.model,
        models=ids,
        # 模型不在清单里多半是 id 写错（LM Studio 用的是**模型标识符**而非仓库名）
        model_found=cfg.model in ids,
        latency_ms=round((_time.perf_counter() - t0) * 1000, 1),
    )


# --------------------------------------------- OCR 阅读顺序（layout，F3，2026-09-19）
@router.get("/layout", response_model=schemas.LayoutConfigOut, summary="读取 OCR 阅读顺序配置")
async def get_layout_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 effective 配置 + **每个键的来源**（界面据此提示哪一级在生效）。"""
    return _layout_to_out(await layout_mod.resolve_config(db))


@router.put("/layout", response_model=schemas.LayoutConfigOut, summary="保存 OCR 阅读顺序配置")
async def update_layout_config(
    payload: schemas.LayoutConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入配置（**三态语义与 embedding / 图生文 / 重排完全一致**，见 ``schemas.LayoutConfigIn``）。

    ⚠️ 与前三组**刻意不同：本组没有 `/layout/test` 端点** —— 它不是服务客户端，
    没有「地址 / 密钥 / 连通性」可测；策略效果只能靠真实文档的抽取结果衡量
    （可复跑评测见 ``scripts/eval_doc_layout_baseline.py``）。

    ⚠️ 保存后**下一个清洗任务即生效**（``pipeline.process_attachment`` 每轮都会
    ``resolve_config``，无需重启）。
    ⚠️ **存量附件不会自动变** —— 阅读顺序在**抽取阶段**就已固化进文本
    （``content_text`` 与清洗块），改配置只影响此后抽取的文件；要让老文件用上新策略
    必须**重跑清洗**。界面须如实提示，否则会形成"改了没反应"的认知缺口。
    """
    provided = payload.model_dump(exclude_unset=True)
    changed = await _apply_fields(db, provided, _LAYOUT_FIELD_TO_KEY, operator.id)
    await db.commit()
    if changed:
        logger.info(
            "[settings] 阅读顺序配置已更新（操作人 %s）：%s", operator.username, "; ".join(changed)
        )
    else:
        logger.info("[settings] 阅读顺序配置未变更（请求未携带任何字段）")

    return _layout_to_out(await layout_mod.resolve_config(db))


# ------------------------------------- 表格结构化（table，S2/S3，2026-09-20）
@router.get("/table", response_model=schemas.TableConfigOut, summary="读取表格结构化配置")
async def get_table_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 effective 配置 + **每个键的来源**。

    ⚠️ 只有 `enabled` 一个键 —— VLM 连接参数**跟随 `transcribe.*`**（同一台服务）。
    """
    return _table_to_out(await table_struct_mod.resolve_config(db))


@router.put("/table", response_model=schemas.TableConfigOut, summary="保存表格结构化配置")
async def update_table_config(
    payload: schemas.TableConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入配置（**三态语义与 embedding / 图生文 / 重排 / 阅读顺序 / 转写完全一致**）。

    ⚠️ 与 `/layout`、`/transcribe` 一样**没有 `/test` 端点**：真实效果只有拿
    **真实表格图**跑全链路才看得出来（列数对不对、数值有没有被 OCR 校正回来），
    那属于端到端验收（``scripts/verify_table_struct_e2e.py``），不是"点一下测试连接"能证明的。

    ⚠️ **开启的两个后果，界面必须如实提示**：
    ① 表格页图片会**离开本机**（送往所配 VLM 服务）；
    ② 它会**替换**该页抽取结果（换成 Markdown 表格）⇒ 存量附件需**重跑清洗**才会用上。

    ⚠️ 保存后**下一个清洗任务即生效**（`pipeline` 每轮都会 `resolve_config`，无需重启）。
    """
    provided = payload.model_dump(exclude_unset=True)
    changed = await _apply_fields(db, provided, _TABLE_FIELD_TO_KEY, operator.id)
    await db.commit()
    if changed:
        logger.info(
            "[settings] 表格结构化配置已更新（操作人 %s）：%s", operator.username, "; ".join(changed)
        )
    else:
        logger.info("[settings] 表格结构化配置未变更（请求未携带任何字段）")

    return _table_to_out(await table_struct_mod.resolve_config(db))


# ------------------------------------- VLM 文档转写（transcribe，F7，2026-09-19）
@router.get("/transcribe", response_model=schemas.TranscribeConfigOut,
            summary="读取 VLM 文档转写配置")
async def get_transcribe_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 effective 配置 + **每个键的来源**。"""
    return _transcribe_to_out(await transcribe_mod.resolve_config(db))


@router.put("/transcribe", response_model=schemas.TranscribeConfigOut,
            summary="保存 VLM 文档转写配置")
async def update_transcribe_config(
    payload: schemas.TranscribeConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入配置（**三态语义与 embedding / 图生文 / 重排 / 阅读顺序完全一致**）。

    ⚠️ 与 `/layout` 一样**没有 `/test` 端点**：它的真实验证必须**带一张"难页"样图**
    跑全链路（`/vision/test` 只列模型清单，证明不了"能不能逐字转写"），
    而那属于端到端验收，不适合放在配置界面里点一下触发器（单页 5–25s）。

    ⚠️ 开启意味着**难页会被送往所配服务**（图片**离开本机**）⇒ 界面必须如实提示；
    且它**替换**该页抽取结果，故 `garbage_only` 之外的过度触发只会白烧算力。
    ⚠️ 保存后**下一个清洗任务即生效**；**存量附件需重跑清洗**才会用上转写。
    """
    provided = payload.model_dump(exclude_unset=True)
    clear_api_key = bool(provided.pop("clear_api_key", False))

    changed = await _apply_fields(db, provided, _TRANSCRIBE_FIELD_TO_KEY, operator.id)
    if clear_api_key:
        await _delete_key(db, transcribe_mod.K_API_KEY)
        changed.append("api_key=<清除>")

    await db.commit()
    if changed:
        logger.info("[settings] VLM 转写配置已更新（操作人 %s）：%s",
                    operator.username, "; ".join(changed))
    else:
        logger.info("[settings] VLM 转写配置未变更（请求未携带任何字段）")

    return _transcribe_to_out(await transcribe_mod.resolve_config(db))


# ----------------------------------------------------------- 切块组（D28/P3）
@router.get("/chunk", response_model=schemas.ChunkConfigOut, summary="读取切块配置")
async def get_chunk_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回切块组 effective 配置 + 每个键的来源。

    ⚠️ 本组**直接决定检索粒度**：改完需「全量重清洗」才生效（存量块不会自动变）；
    调参请用 A/B 数据（同批资料两组参数对比检索命中），别凭手感。
    """
    return _chunk_to_out(await chunk_mod.resolve_config(db))


@router.put("/chunk", response_model=schemas.ChunkConfigOut, summary="保存切块配置")
async def update_chunk_config(
    payload: schemas.ChunkConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入切块配置（**三态语义与其它组完全一致**：缺席=不改动／空串=清除 DB 覆盖／非空=写入）。

    ⚠️ 越界值由**解析处**钳回；`max_chars < target_chars` 也会在解析处被**抬到** `target_chars` 并告警。
    ⚠️ 保存后**下一个清洗任务即生效**；**存量附件需重跑清洗**（全量重清洗）才会用上新参数。
    """
    provided = payload.model_dump(exclude_unset=True)
    changed = await _apply_fields(db, provided, _CHUNK_FIELD_TO_KEY, operator.id)
    await db.commit()
    if changed:
        logger.info("[settings] 切块配置已更新（操作人 %s）：%s",
                    operator.username, "; ".join(changed))
    else:
        logger.info("[settings] 切块配置未变更（请求未携带任何字段）")
    return _chunk_to_out(await chunk_mod.resolve_config(db))


# ----------------------------------------------------------- OCR 组（D28/P2）
@router.get("/ocr", response_model=schemas.OcrConfigOut, summary="读取 OCR 组配置")
async def get_ocr_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 OCR 组 effective 配置 + **每个键的来源**。

    ⚠️ 本组只有两个**成本旋钮**（空闲卸载 / 扫描件页数上限）；质量类护栏（最长边、超时等）
    刻意不给界面（判据见 `docs/INGEST_PARAMS.md` §二）。
    """
    return _ocr_to_out(await image_mod.resolve_config(db))


@router.put("/ocr", response_model=schemas.OcrConfigOut, summary="保存 OCR 组配置")
async def update_ocr_config(
    payload: schemas.OcrConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入 OCR 组配置（**三态语义与其它组完全一致**）。

    ⚠️ 越界值会被**解析处**钳回（`image.resolve_config` → `params.clamp`）——
    界面上限只是少犯错，**不当作约束**（DB 可被直接改）。
    ⚠️ 保存后**下一个清洗任务即生效**（解析发生在用之前）；`空闲卸载` 只在 worker 空闲分支判定。
    """
    provided = payload.model_dump(exclude_unset=True)
    changed = await _apply_fields(db, provided, _OCR_FIELD_TO_KEY, operator.id)
    await db.commit()
    if changed:
        logger.info("[settings] OCR 组配置已更新（操作人 %s）：%s",
                    operator.username, "; ".join(changed))
    else:
        logger.info("[settings] OCR 组配置未变更（请求未携带任何字段）")
    return _ocr_to_out(await image_mod.resolve_config(db))
