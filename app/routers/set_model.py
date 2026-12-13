"""/settings · 模型服务配置（embedding / 图生文 / 检索重排）（R-0340：按域拆出）。"""
import logging
from dataclasses import replace
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..deps import get_db
from ..ingest import embed as embed_mod
from ..ingest import fingerprint as fingerprint_mod
from ..ingest import rerank as rerank_mod
from ..ingest import vision as vision_mod
from ..permissions import require_permission

from .settings import _apply_fields, _delete_key

router = APIRouter(prefix="/settings", tags=["系统设置"])
logger = logging.getLogger(__name__)


# API 字段名 → app_settings 表的键名（**唯一映射处**，勿在别处再写一份）
_FIELD_TO_KEY: dict[str, str] = {
    "enabled": embed_mod.K_ENABLED,
    "api_base": embed_mod.K_API_BASE,
    "model": embed_mod.K_MODEL,
    "api_key": embed_mod.K_API_KEY,
    "timeout_seconds": embed_mod.K_TIMEOUT,
    "batch_size": embed_mod.K_BATCH_SIZE,
}
_VISION_FIELD_TO_KEY: dict[str, str] = {
    "enabled": vision_mod.K_ENABLED,
    "api_base": vision_mod.K_API_BASE,
    "model": vision_mod.K_MODEL,
    "api_key": vision_mod.K_API_KEY,
    "timeout_seconds": vision_mod.K_TIMEOUT,
    "max_tokens": vision_mod.K_MAX_TOKENS,
    "mode": vision_mod.K_MODE,
    "min_ocr_chars": vision_mod.K_MIN_OCR_CHARS,
    "overlap_min_chars": vision_mod.K_OVERLAP_MIN_CHARS,
}
# 检索重排（rerank）字段映射 —— 与上几组同构，键名取自模块常量，勿硬编码字符串
_RERANK_FIELD_TO_KEY: dict[str, str] = {
    "enabled": rerank_mod.K_ENABLED,
    "api_base": rerank_mod.K_API_BASE,
    "model": rerank_mod.K_MODEL,
    "api_key": rerank_mod.K_API_KEY,
    "timeout_seconds": rerank_mod.K_TIMEOUT,
    "max_tokens": rerank_mod.K_MAX_TOKENS,
    "top_n": rerank_mod.K_TOP_N,
    "max_chars": rerank_mod.K_MAX_CHARS,
}
def _fp_to_out(fp: fingerprint_mod.VectorFingerprint) -> schemas.VectorFingerprintOut:
    """指纹快照 → 响应模型（转换集中在此处，勿在端点里散着拼字段）。"""
    return schemas.VectorFingerprintOut(
        current_model=fp.current_model,
        models=list(fp.models),
        embedded_chunks=fp.embedded_chunks,
        unknown_chunks=fp.unknown_chunks,
        total_chunks=fp.total_chunks,
        stale_chunks=fp.stale_chunks,
        stale=fp.stale,
    )


async def _to_out(db: AsyncSession, cfg: embed_mod.EmbedConfig) -> schemas.EmbeddingConfigOut:
    """把 effective 配置 + **库内已应用向量指纹**转成响应模型（**绝不带出 api_key 明文**）。

    ⚠️ ``applied`` 是**块级统计**（迁移 0055），用于回答「换了模型要不要重洗」；
    它需要一次聚合查询，故本函数自 2026-09-18（A5）起为 async 且需要 db。
    """
    fp = await fingerprint_mod.compute(db)
    return schemas.EmbeddingConfigOut(
        enabled=cfg.enabled,
        api_base=cfg.api_base,
        model=cfg.model,
        has_api_key=bool(cfg.api_key),
        timeout_seconds=cfg.timeout,
        batch_size=cfg.batch_size,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
        applied=_fp_to_out(fp),
    )


def _vision_to_out(cfg: vision_mod.VisionConfig) -> schemas.VisionConfigOut:
    """把图生文 effective 配置转成响应模型（**绝不带出 api_key 明文**）。"""
    return schemas.VisionConfigOut(
        enabled=cfg.enabled,
        api_base=cfg.api_base,
        model=cfg.model,
        has_api_key=bool(cfg.api_key),
        timeout_seconds=cfg.timeout,
        max_tokens=cfg.max_tokens,
        mode=cfg.mode,
        min_ocr_chars=cfg.min_ocr_chars,
        overlap_min_chars=cfg.overlap_min_chars,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


def _rerank_to_out(cfg: rerank_mod.RerankConfig) -> schemas.RerankConfigOut:
    """把重排 effective 配置转成响应模型（**绝不带出 api_key 明文**）。"""
    return schemas.RerankConfigOut(
        enabled=cfg.enabled,
        api_base=cfg.api_base,
        model=cfg.model,
        has_api_key=bool(cfg.api_key),
        timeout_seconds=cfg.timeout,
        max_tokens=cfg.max_tokens,
        top_n=cfg.top_n,
        max_chars=cfg.max_chars,
        sources=dict(cfg.sources),
        db_overridden=list(cfg.db_overridden),
    )


@router.get("/embedding", response_model=schemas.EmbeddingConfigOut, summary="读取 embedding 配置")
async def get_embedding_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 effective 配置 + **每个键的来源**（界面据此提示哪一级在生效）。

    另返回 ``applied``：**库内已应用向量的指纹**（迁移 0055）—— 它与 ``model`` 不一致
    即说明「换过模型 ⇒ 库内向量需重算」，界面据此给出重洗入口（见「清洗设置」页）。
    """
    cfg = await embed_mod.resolve_config(db)
    return await _to_out(db, cfg)


@router.put("/embedding", response_model=schemas.EmbeddingConfigOut, summary="保存 embedding 配置")
async def update_embedding_config(
    payload: schemas.EmbeddingConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入配置。**三态语义见 ``schemas.EmbeddingConfigIn``**：

    - 字段**缺席** ⇒ 不改动；
    - **空串** ⇒ 清除该键的 DB 覆盖（回落环境变量/默认）；
    - 非空 ⇒ 写入 DB。

    ⚠️ 只写 DB，**不校验连通性** —— 校验请先用 ``POST /settings/embedding/test``
    （支持「先测后存」，避免把不可用配置存进去把 worker 卡住）。
    """
    provided = payload.model_dump(exclude_unset=True)
    clear_api_key = bool(provided.pop("clear_api_key", False))

    changed = await _apply_fields(db, provided, _FIELD_TO_KEY, operator.id)
    if clear_api_key:
        await _delete_key(db, embed_mod.K_API_KEY)
        changed.append("api_key=<清除>")

    await db.commit()
    if changed:
        logger.info("[settings] embedding 配置已更新（操作人 %s）：%s", operator.username, "; ".join(changed))
    else:
        logger.info("[settings] embedding 配置未变更（请求未携带任何字段）")

    cfg = await embed_mod.resolve_config(db)
    # ⚠️ 保存后**必须重算指纹**：刚改的 `model` 会让库内向量立刻"过期"，
    #    响应里带出新指纹，界面才能在保存后**立刻**提示「需重洗 N 块」。
    return await _to_out(db, cfg)


@router.post("/embedding/test", response_model=schemas.EmbeddingTestOut, summary="测试 embedding 连接")
async def test_embedding(
    payload: Optional[schemas.EmbeddingConfigIn] = None,
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """测试连通性并**校验向量维度**。

    支持**「先测后存」**：请求体若给了 ``api_base`` / ``model`` / ``api_key``，
    则用这些值做**临时覆盖**（**不落库**）后再测 —— 使用者可先确认可用再保存。

    返回内容：是否可用、实测维度、可用模型列表、往返耗时。
    ⚠️ 维度与 ``EMBED_DIM`` 不一致时 ``ok=false`` 且 ``error`` 给出处置指引。
    """
    cfg = await embed_mod.resolve_config(db)

    # 临时覆盖（只支持最需要预试的三个字段；其余用 effective 值）
    if payload is not None:
        provided = payload.model_dump(exclude_unset=True)
        overrides: dict = {}
        if provided.get("api_base"):
            overrides["api_base"] = str(provided["api_base"]).strip()
        if provided.get("model"):
            overrides["model"] = str(provided["model"]).strip()
        if provided.get("api_key"):
            overrides["api_key"] = str(provided["api_key"]).strip()
        if overrides:
            cfg = replace(cfg, **overrides)

    import time as _time

    t0 = _time.perf_counter()
    probe = await embed_mod.probe(cfg)
    latency_ms = (_time.perf_counter() - t0) * 1000

    models_list: list[str] = []
    if probe.ok or probe.error is None:
        try:
            models_list = list(await embed_mod.list_models(cfg))
        except Exception as e:  # noqa: BLE001  列模型失败不影响连通性结论
            logger.info("[settings] 列出模型失败（不影响连通性结论）：%s", e)

    return schemas.EmbeddingTestOut(
        ok=probe.ok,
        dim=probe.dim,
        error=probe.error,
        models=models_list,
        latency_ms=round(latency_ms, 1),
    )


# ------------------------------------------------------------ 图生文（step 8）
# ⚠️ 三个端点与 embedding **同权限码 `settings:manage`**：配置含内网地址与凭据，
#    且图生文要调 GPU（误配会让 worker 反复失败），不放给普通用户。


@router.get("/vision", response_model=schemas.VisionConfigOut, summary="读取图生文配置")
async def get_vision_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 effective 配置 + **每个键的来源**（界面据此提示哪一级在生效）。"""
    return _vision_to_out(await vision_mod.resolve_config(db))


@router.put("/vision", response_model=schemas.VisionConfigOut, summary="保存图生文配置")
async def update_vision_config(
    payload: schemas.VisionConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入配置（**三态语义与 embedding 完全一致**，见 ``schemas.VisionConfigIn``）。

    ⚠️ 保存后 **worker 下一轮即生效** —— `pipeline.process_attachment` 对每个附件都会
    重新 ``resolve_config``，无需重启服务（与 embedding 同一机制）。
    ⚠️ 只写 DB、**不校验连通性**：先 ``POST /settings/vision/test``（「先测后存」）。
    """
    provided = payload.model_dump(exclude_unset=True)
    clear_api_key = bool(provided.pop("clear_api_key", False))

    changed = await _apply_fields(db, provided, _VISION_FIELD_TO_KEY, operator.id)
    if clear_api_key:
        await _delete_key(db, vision_mod.K_API_KEY)
        changed.append("api_key=<清除>")

    await db.commit()
    if changed:
        logger.info(
            "[settings] 图生文配置已更新（操作人 %s）：%s", operator.username, "; ".join(changed)
        )
    else:
        logger.info("[settings] 图生文配置未变更（请求未携带任何字段）")

    return _vision_to_out(await vision_mod.resolve_config(db))


@router.post("/vision/test", response_model=schemas.VisionTestOut, summary="测试图生文连接")
async def test_vision(
    payload: Optional[schemas.VisionConfigIn] = None,
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """测试服务可达性并**列出可用模型**（供核对模型 id 是否写错）。

    支持**「先测后存」**：请求体若给了 ``api_base`` / ``model`` / ``api_key``，
    则用这些值做**临时覆盖**（**不落库**）后再测。

    ⚠️ **刻意不触发推理**：VLM 首次调用会加载整个模型（本机约 5.8 GiB 显存），
    在配置界面上点一下按钮就把显存占住、甚至因默认 context 过大而 OOM，是不可接受的副作用。
    ⇒ 本端点只能证明「**服务可达 + 模型已下载**」，**不能**证明「模型能加载并出描述」。
    后者只能在真实清洗任务中体现（降级路径见 ``pipeline._append_vision``：失败即退化为只用 OCR）。
    """
    cfg = await vision_mod.resolve_config(db)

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
        ids = list(await vision_mod.list_models(cfg))
    except Exception as e:  # noqa: BLE001  探活失败是**预期结果**，不是服务端错误
        return schemas.VisionTestOut(
            ok=False,
            error=f"无法连接图生文服务（{cfg.api_base}）：{e}",
            model=cfg.model,
            latency_ms=round((_time.perf_counter() - t0) * 1000, 1),
        )
    return schemas.VisionTestOut(
        ok=True,
        model=cfg.model,
        models=ids,
        # 模型不在清单里多半是 id 写错（LM Studio 用的是**模型标识符**而非仓库名）
        model_found=cfg.model in ids,
        latency_ms=round((_time.perf_counter() - t0) * 1000, 1),
    )

# ----------------------------------------------------------- 检索重排（rerank）
@router.get("/rerank", response_model=schemas.RerankConfigOut, summary="读取检索重排配置")
async def get_rerank_config(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回 effective 配置 + **每个键的来源**（界面据此提示哪一级在生效）。"""
    return _rerank_to_out(await rerank_mod.resolve_config(db))


@router.put("/rerank", response_model=schemas.RerankConfigOut, summary="保存检索重排配置")
async def update_rerank_config(
    payload: schemas.RerankConfigIn,
    db: AsyncSession = Depends(get_db),
    operator: models.User = Depends(require_permission("settings:manage")),
):
    """写入配置（**三态语义与 embedding / 图生文完全一致**，见 ``schemas.RerankConfigIn``）。

    ⚠️ 保存后**下一次检索即生效** —— ``visible.search_clean_chunks`` 每次都会
    ``resolve_config``，无需重启服务（与本文件另两组同一机制）。
    ⚠️ 打开 ``enabled`` 意味着**块正文会被送往所配服务**。本项目 PII 双轨制下送的是
    ``attachment_clean_chunks.content``（**已脱敏**），但仍属「数据离开本机」，
    故该项**默认关闭**，且界面必须如实提示。
    ⚠️ 只写 DB、**不校验连通性**：先 ``POST /settings/rerank/test``（「先测后存」）。
    """
    provided = payload.model_dump(exclude_unset=True)
    clear_api_key = bool(provided.pop("clear_api_key", False))

    changed = await _apply_fields(db, provided, _RERANK_FIELD_TO_KEY, operator.id)
    if clear_api_key:
        await _delete_key(db, rerank_mod.K_API_KEY)
        changed.append("api_key=<清除>")

    await db.commit()
    if changed:
        logger.info(
            "[settings] 重排配置已更新（操作人 %s）：%s", operator.username, "; ".join(changed)
        )
    else:
        logger.info("[settings] 重排配置未变更（请求未携带任何字段）")

    return _rerank_to_out(await rerank_mod.resolve_config(db))


@router.post("/rerank/test", response_model=schemas.RerankTestOut, summary="测试检索重排")
async def test_rerank(
    payload: Optional[schemas.RerankConfigIn] = None,
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """测试服务可达性**并真做一次重排**（固定 3 条极短样本），支持「先测后存」。

    ⚠️ 与 ``/vision/test`` **刻意不同：这里会触发一次真实推理**。理由：重排调用很便宜
    （实测 ≈0.5s、输出仅十几个 token），而「只列模型清单」证明不了真正要验的事 ——
    **模型能否按编号输出完整排序**（判据 ``order_complete``）。
    ⚠️ 探活失败**正常返回** ``ok=false``（不 500）—— 否则使用者会朝错误方向排查。
    """
    cfg = await rerank_mod.resolve_config(db)

    # 临时覆盖（与 /vision/test 同一策略：只支持最需要预试的三个字段）
    if payload is not None:
        provided = payload.model_dump(exclude_unset=True)
        overrides: dict = {}
        for field in ("api_base", "model", "api_key"):
            if provided.get(field):
                overrides[field] = str(provided[field]).strip()
        if overrides:
            cfg = replace(cfg, **overrides)

    # 固定极短样本：3 条候选、语义差异明显 ⇒ 期望输出形如 [2,0,1]
    probe_query = "设备坏了多久有人来修"
    probe_docs = [
        "机柜与配线：JG-600 型号，42U 标准机柜，含理线架与 PDU 配电单元。",
        "巡检安排：每季度提供一次免费巡检，出具巡检报告并给出优化建议。",
        "响应时限：接到报修后 2 小时内响应，一般故障 24 小时内修复。",
    ]

    import time as _time

    t0 = _time.perf_counter()
    ids: list[str] = []
    list_err: Optional[str] = None
    try:
        ids = list(await vision_mod.list_models(cfg))
    except Exception as e:  # noqa: BLE001  探活失败是**预期结果**，不是服务端错误
        list_err = f"{type(e).__name__}: {e}"

    # ⚠️ 探活时**强制 enabled=True**（否则未启用直接返回"未启用"，测不出真东西）
    outcome = await rerank_mod.rerank_documents(
        replace(cfg, enabled=True), probe_query, probe_docs
    )
    latency = round((_time.perf_counter() - t0) * 1000, 1)

    if not outcome.applied:
        return schemas.RerankTestOut(
            ok=False,
            error=f"重排不可用（{cfg.api_base}）：{outcome.reason}"
            + (f"；模型清单探测失败：{list_err}" if list_err else ""),
            model=cfg.model,
            models=ids,
            model_found=(cfg.model in ids) if ids else None,
            latency_ms=latency,
        )
    return schemas.RerankTestOut(
        ok=True,
        model=cfg.model,
        models=ids,
        model_found=(cfg.model in ids) if ids else None,
        latency_ms=latency,
        order=list(outcome.order or []),
        order_complete=True,
    )
