"""/attachments · 上传（R-0338：从 attachments.py 按域拆出）。"""
import logging
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..constants import CLEAN_DONE
from ..database import get_db
from ..archive_tags import ARCHIVE_OWNER_TYPES, source_tag_for
from ..config import MAX_UPLOAD_BYTES, MAX_UPLOAD_FILES, MAX_UPLOAD_TOTAL_BYTES
from ..deps import get_current_user
from ..helpers import fill_creator
from ..ingest import worker as ingest_worker
from ..storage import (
    _ext_of,
    delete_by_key,
    exists as storage_exists,
    save_bytes,
    sha256_hex,
    storage_key_for_content,
)
from ..system_trees import resolve_attachment_biz_tags

from .attachments import (
    LIB_OWNER_TYPES,
    REUSE_CLEAN_NOTE,
    _copy_clean_chunks,
    _ensure_attachment_access,
    _find_clean_source,
    _parse_owner_targets,
    _require_file_tag_access,
    _to_read,
    _validate_head,
    _validate_tag_set,
)

router = APIRouter(prefix="/attachments", tags=["附件"])
# 审计 P4-8 / D25：上传失败回滚的留痕（与拆分前同名、同口径）。
logger = logging.getLogger(__name__)

#: 调用方可传入的批次号格式：8–64 位字母/数字/连字符/下划线（UUID 合规）。
#: ⚠️ 只用于「标题栏进度按批聚合」，**不授予任何权限**（读侧仍叠 `created_by` 过滤）。
_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _resolve_batch_id(raw: Optional[str]) -> str:
    """解析本次上传的批次号：调用方传入优先，缺省服务端生成。

    为什么需要调用方传入（2026-12-17，D26 补漏）：资料库上传页是**逐文件发请求**
    （`library_upload.js::go()` 的 for-await 循环），若批号在**每个请求内**生成，
    一次选 N 个文件就会变成 N 个各含 1 条任务的「批」⇒ 标题栏「已处理 a / 需处理 b」
    的分母恒为 1（且 `latest` 取最后上传的那个，worker 又是 FIFO ⇒ 全程停在 0/1）。
    ⇒ 批号必须由**前端在一次用户动作开始时生成一次**、随每个上传请求传进来
    （`newBatchId()`，见 `frontend/js/common.js`）。缺省仍生成新批号 ⇒ 单文件上传与旧客户端不受影响。
    """
    if raw is None:
        return ingest_worker.new_batch_id()
    v = raw.strip()
    if not v:
        return ingest_worker.new_batch_id()
    if not _BATCH_ID_RE.match(v):
        raise HTTPException(
            status_code=400,
            detail="batch_id 格式错误：需为 8–64 位字母、数字、连字符或下划线",
        )
    return v


@router.post(
    "",
    response_model=List[schemas.AttachmentRead],
)
async def upload_attachments(
    request: Request,
    owner_type: str = Query(...),
    owner_id: Optional[int] = Query(default=None),
    owner_ids: Optional[str] = Query(
        default=None,
        description="逗号分隔的多个 owner_id：**一次上传绑定多台设备**（与 owner_id 二选一）",
    ),
    category: Optional[str] = Query(default=None),
    tags: Optional[str] = Query(default=None),
    title: Optional[str] = Query(default=None, max_length=200, description="资料标题（仅资料库桶生效；缺省用原始文件名展示）"),
    description: Optional[str] = Query(default=None, description="资料描述（仅资料库桶生效）"),
    batch_id: Optional[str] = Query(
        default=None,
        description=(
            "本次上传所属批次号（一次用户动作一个，由前端 newBatchId() 生成；"
            "逐文件上传时同一批共用它，标题栏进度才能按批显示 a/b）。缺省由服务端生成"
        ),
    ),
    files: List[UploadFile] = File(...),
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """批量上传附件（多文件）。owner_type/owner_id 定位业务对象，category 仅作前端分组。

    **一次上传绑定多台（2026-10-23）**：传 `owner_ids`（逗号分隔）而非 `owner_id` 时，
    批内每个文件会为**每个 owner 各建一行** —— 字节只传一次、物理文件也只落一份，
    100 台设备 = **1 次 HTTP 请求**（此前是 100 次全量上传）。

    权限按附件归属动态校验（`_ensure_attachment_access` 为唯一真源）：`material` →
    `material:read/write`；`library` → `library:*`；`commissioning_*` → `commissioning:*`
    + 项目节点 ACL；`supply_shipment` / `supply_transfer` / `purchase_arrival` /
    `purchase_signoff` → 所属合同的合同级 ACL（`supply:*` / `purchase:*`）；`asset` →
    `warehouse:read/write`。缺对应权限返回 403。
    ⚠️ 多目标时**逐个**校验：任一个目标无权即整批 403（不做"部分成功"，
    否则用户无从判断到底哪台挂上了）。
    tags：可选，逗号分隔的标签 id（资料库 owner_type 场景；对批内所有文件生效）。
    title/description：可选，资料库元数据（D-18；仅 owner_type ∈ library/project 生效，
    业务桶忽略——业务附件的展示语义归属原业务模块）。
    D-17：业务桶附件（material/supply_shipment/purchase_arrival）上传即自动挂对应
    「业务附件」来源标签进入资料库管理（见 archive_tags），无需也不接受调用方传 tags。"""
    # 审计 P2-#4：单请求文件数上限。此前只有 save_stream 的单文件 10MB 限制，没有条数限制，
    # 一次请求塞 N 个文件就能绕开总量约束、快速耗尽磁盘。总字节上限在下方写入循环内累计判定。
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多上传 {MAX_UPLOAD_FILES} 个文件（本次 {len(files)} 个）",
        )
    # 批号：调用方传入优先（一次用户动作一个，逐文件上传共用），缺省服务端生成。
    # 格式非法 ⇒ 立刻 400（不静默忽略、也不等到入队才报）。
    _batch_id = _resolve_batch_id(batch_id)
    # ---- 目标 owner 集合（一次上传 → 多台设备）----
    targets = _parse_owner_targets(owner_id, owner_ids)
    # ⚠️ 权限**逐个**校验（不做部分成功，见 docstring）。
    #    memo 复用项目树 ACL 上下文：同批设备多在同一节点 ⇒ N 次判定只装载 1 次。
    acl_memo: dict = {}
    for _t in targets:
        await _ensure_attachment_access(
            request, current_user, db, owner_type, _t, need_write=True, memo=acl_memo
        )
    # 解析 tags：逗号分隔的标签 id 列表（仅资料库 owner_type 生效；其余类型忽略）
    tag_ids: list[int] = []
    batch_tags: list[models.LibraryTag] = []
    if tags and owner_type in LIB_OWNER_TYPES:
        try:
            tag_ids = [int(x) for x in tags.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(status_code=400, detail="tags 参数格式错误：应为逗号分隔的标签 id")
        # 挂载规则（存在性 / 同链禁并存 / 互斥树单选）整批校验一次
        batch_tags = await _validate_tag_set(db, tag_ids)
        # 标签级 ACL（写）：目标标签全部须对当前账号有 write 授权（未配置树自动放行）
        await _require_file_tag_access(
            db, current_user, owner_type=owner_type,
            write_tags=tag_ids, action="上传到这些标签",
        )
    # 审计复核（2026-08-31）两遍法：第一遍先校验全部文件的扩展名与魔数，
    # 任一失败即 400 且未落盘任何文件；第二遍全部通过后再逐个流式落盘，
    # 避免「第 2+ 个文件校验失败时前序已写盘文件成孤儿」的磁盘泄漏。
    # ⭐ **D18（2026-09-20 用户拍板）：上传路径不再做任何内容抽取**。
    # 原实现在这里解析「阅读顺序重排」配置，并**同步**跑一次 `extract_text` 写
    # `content_text` 快照 —— 那是「同一张图被 OCR 两次」的来源之一，且 OCR 超时会把
    # **上传请求卡 ≥30s**（批量上传夹大图时尤其明显）。
    # 现在：**上传 = 文件落盘 + 入队**，抽取 / 清洗 / 向量化全交后台 worker
    # （`pipeline.process_attachment`，它顺手把同一次抽取的原文写进 `content_text`）。
    # ⚠️ **代价（用户已知情并接受）**：上传完成 ≠ **立刻**能全文搜索到 —— 要等后台清洗
    #    跑完（通常数秒～数十秒）。检索侧对 `content_text` 为空**本来就有兜底**
    #    （回落到清洗块，见 `app/attachment_query.py`），故不存在"搜不到任何东西"。
    prepared: List[tuple] = []
    for f in files:
        ext = _ext_of(f.filename or "")
        head = await f.read(16)  # 仅读文件头做魔数校验，不整文件入内存
        _validate_head(head, ext, owner_type)
        prepared.append((f, ext, head))

    # ⚠️ 2026-09-21（D25）：原先这里是 `_chunks()` 生成器（把 16 字节文件头 + 1MB 分块
    # 喂给 `save_stream` 流式落盘）。改为**内容寻址**后必须先拿到全量字节算 sha256，
    # 故该生成器与 `save_stream` 一并移除（单文件上限 100MB ⇒ 峰值内存可控）。

    # D-17 业务附件自动归档：按 owner_type 取「业务附件」来源树子标签并整批预取一次。
    # - 系统级自动挂载，**不要求**调用方具备该标签的 library 写授权（业务用户可能没有
    #   资料库权限）；source_tag_for 幂等，来源树缺失时自动补齐。
    # - 业务桶（material/supply_shipment/purchase_arrival）依旧忽略调用方手选 tags 参数
    #   （历史语义不变）；人工改标统一走 PATCH /attachments/{id}（资料库「归档管理」页）。
    # - 资料库桶（library/project）不走此路径：沿用上方用户手选标签流程。
    source_tag: Optional[models.LibraryTag] = None
    # D-19 合同/物资树业务叶（biz_tags）：业务桶上传时按来源反查并一并挂载（能推则挂）。
    # staged 变体不 commit，随上传事务一并提交；树骨架/叶缺失自动补齐。
    biz_tags: list[models.LibraryTag] = []
    if owner_type in ARCHIVE_OWNER_TYPES:
        source_tag = await source_tag_for(db, owner_type)
        # B5-41：单目标时无论来自 owner_id 还是 owner_ids，都在外层预取一次业务叶标签；
        # 下方循环 `biz_tags if len(targets) == 1 else 按 _t 解析` 复用本结果。
        biz_tags = (
            await resolve_attachment_biz_tags(db, owner_type, targets[0])
            if len(targets) == 1 else []
        )

    created: List[models.Attachment] = []
    # D25（2026-09-21）：**本批真正新建**的物理文件（回滚只清这些）
    new_keys: List[str] = []
    # D25：本批**复用已有**的物理文件键 —— 内容寻址下它可能正被别的记录引用，
    # 故回滚时**绝不能删**（见下方 except 的注释）。
    reused_keys: List[str] = []
    total_bytes = 0  # 审计 P2-#4：本批已落盘字节累计（对应 MAX_UPLOAD_TOTAL_BYTES）
    # 2026-10-23：本批中**真正需要跑清洗管线**的行（未命中"同内容已清洗完成"的那些）。
    # ⚠️ 与 `created` **不是一回事**：命中复用的行已继承结果，**再入队就是重复劳动**
    #    （同一份 PDF 抽 N 遍）—— 这正是用户要消灭的"每次都处理一遍"。
    enqueue_rows: List[models.Attachment] = []
    # 2026-10-23：命中复用 ⇒ 行 flush 出 id 后再复制清洗块，故先记 (目标行, 源行 id)
    copy_pairs: List[tuple] = []
    # D-18：title/description 仅资料库桶写入（strip 后空串按 NULL，避免空串污染）
    lib_title = (title or "").strip() or None if owner_type in LIB_OWNER_TYPES else None
    lib_desc = (description or "").strip() or None if owner_type in LIB_OWNER_TYPES else None
    try:
        for f, ext, head in prepared:
            # ---- D25（2026-09-21）：物理文件按**内容寻址**共享 ----
            # ⚠️ 读全量到内存再算 sha256（单文件上限 100MB ⇒ 峰值可控）；边读边累计大小，
            #    **超限立即中断且此时尚未落盘** —— 比原流式写后再回收半成品更干净。
            buf = bytearray(head)
            while True:
                chunk = await f.read(1024 * 1024)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        # ⚠️ 文案**必须由常量派生**：2026-09-17 前此处硬编码 "10MB"，
                        # 上限先后放宽到 64MB / 100MB 后会对用户**误报**（说 10MB、实际能传 100MB）。
                        detail=(
                            "文件过大，单个附件不得超过 "
                            f"{MAX_UPLOAD_BYTES // (1024 * 1024)}MB"
                        ),
                    )
            data = bytes(buf)
            key = storage_key_for_content(sha256_hex(data), ext)
            if storage_exists(key):
                # ⭐ 同一份内容（且同扩展名）已存在 ⇒ **只建数据库行，不再落盘**（省空间）。
                #    ⚠️ 该键**不能**进 `new_keys`：它可能正被别的记录引用，本批回滚
                #    **绝不能删它**（删了会让别人的附件 404，且不报错）。
                size = len(data)
                reused_keys.append(key)
            else:
                size = save_bytes(key, data)
                new_keys.append(key)
            # 审计 P2-#4：单请求总字节上限。**按实际读入字节计**（与是否落盘无关 ——
            # 要限的是"用户这次传了多少"）。
            total_bytes += size
            if total_bytes > MAX_UPLOAD_TOTAL_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"单次上传总大小不得超过 {MAX_UPLOAD_TOTAL_BYTES // (1024 * 1024)}MB",
                )
            # 2026-10-23：**内容级清洗复用** —— 同 key 且已清洗完成 ⇒ 新行直接继承结果，
            # 不进队列（同一份文件第二次起就是"建行 + 复制"，抽取/向量化零重跑）。
            src_row = await _find_clean_source(db, key)
            # ⚠️ 每台设备各建一行（一次上传多绑）；物理文件在上面只落了一次。
            for _t in targets:
                att = models.Attachment(
                    owner_type=owner_type,
                    owner_id=_t,
                    category=category,
                    storage_key=key,
                    original_name=f.filename,
                    mime_type=f.content_type or None,
                    size=size,
                    # D-18：上传人全桶注入（业务附件同样留痕，供归档页追溯）
                    created_by=current_user.id,
                )
                if src_row is not None:
                    att.content_text = src_row.content_text
                    att.clean_status = CLEAN_DONE
                    att.clean_error = None
                    att.clean_note = REUSE_CLEAN_NOTE
                    att.clean_detail = src_row.clean_detail
                # ⭐ **D18**：`content_text` 快照**不再在上传时抽取**（原先这里同步跑一次
                # `extract_text`）—— 抽取统一由 worker 在清洗时做一次，并把原文写回本列
                # （见 `pipeline.process_attachment`）；命中复用时上面已直接继承源行结果。
                if owner_type in LIB_OWNER_TYPES:
                    att.title = lib_title
                    att.description = lib_desc
                    if tag_ids:
                        # 资料库场景：挂用户所选标签（规则已由 _validate_tag_set 校验，
                        # 同批共享同一 tag 对象列表，SQLAlchemy 按 id 复用）。
                        att.tags = batch_tags
                elif source_tag is not None:
                    # D-17：业务附件自动挂来源标签（进入资料库管理的唯一入口，零感知）
                    # D-19：追加合同/物资树业务叶标签（能推则挂）——同一附件可挂多标签。
                    # ⚠️ 业务叶按 **owner 反查** ⇒ 多目标时每台各自解析（单目标沿用外层结果，省一次查询）。
                    _biz = biz_tags if len(targets) == 1 else await resolve_attachment_biz_tags(db, owner_type, _t)
                    att.tags = [source_tag] + _biz
                db.add(att)
                created.append(att)
                if src_row is None:
                    enqueue_rows.append(att)
                else:
                    copy_pairs.append((att, src_row.id))
        # ---- 入队清洗（step 5）----
        # ⚠️ **与附件同一事务提交** ⇒ 杜绝「附件在、任务丢」的孤儿（见 app/ingest/worker.py 模块 docstring）。
        # ⚠️ 入队**不阻塞上传**：此处只多写一行队列表；真正的抽取/清洗/向量化由后台 worker
        #    异步完成（浏览器关闭也不影响，见 worker 模块 docstring）。
        #
        # 🔴 审计 P4-8（2026-10-03 修复）：`flush` / `commit` 原先在这个 `try` **之外**，
        #    而物理文件回滚只捕 `except HTTPException` ⇒ 这两步失败时（DB 断连、
        #    唯一约束冲突、序列化失败）**异常直接冒到顶层**，下面的
        #    `for k in new_keys: delete_by_key(k)` **根本不执行** ⇒ **磁盘留下孤儿文件**
        #    （库里没有记录、文件却占着空间；内容寻址下永久不会被复用、也无人回收）。
        # ⇒ 把 flush + 入队 + commit 一并纳入**同一个 try**，回滚对**所有**失败路径生效。
        # ⚠️ 必须先 flush 才拿得到 att.id —— 一次 flush（循环外），而非循环内 N 次。
        await db.flush()
        # 2026-10-23：复制清洗块（**须在 flush 之后** —— 此时新行才有 id）
        for _att, _src_id in copy_pairs:
            await _copy_clean_chunks(db, _att.id, _src_id)
        if enqueue_rows and ingest_worker.ingest_enqueue_enabled():
            # `created_by` = **入队人**（不是附件上传者，两者在此恰好同一人，但语义按"入队人"记）
            # ⇒ 「向量化进度」才能按人过滤（admin 看全库、其他人只看自己入的队）。
            # ⚠️ **本端点是多文件上传**（一次请求可含 N 个文件 × M 个 owner）⇒ 这些必须属于
            #    **同一个批次**（D26）：`batch_id` 只在此处生成**一次**。若改成"每条生成一个"，
            #    标题栏分母又会退回 1。
            # ⚠️ 2026-12-17：**逐文件上传**（资料库上传页）是 N 次独立请求 ⇒ 批号由前端
            #    一次用户动作生成一次、随每个请求传入（`_resolve_batch_id`）；只在缺省时
            #    才在此新生成。此前批号在请求内生成 ⇒ 121 个文件 = 117 个「批」、
            #    每批 1 条 ⇒ 标题栏恒显「已处理 0 / 需处理 1」。
            db.add_all([
                models.IngestJob(
                    attachment_id=a.id, created_by=current_user.id, batch_id=_batch_id,
                )
                for a in enqueue_rows
            ])
        await db.commit()
    except HTTPException:
        # ⚠️ D25（2026-09-21）：**只清本批「真正新建」的物理文件**。
        # 复用已有键（`reused_keys`）的文件**绝不能删** —— 内容寻址下它可能正被别的
        # 记录引用，删掉会让别人的附件变成 404（**静默数据损坏**，不报错）。
        for k in new_keys:
            delete_by_key(k)
        raise
    except Exception:
        # 🔴 P4-8：非 HTTPException 的失败（DB 层异常等）同样要清文件，否则留孤儿。
        #   先回滚再清：不回滚会让 Session 带着未提交的 INSERT 悬挂。
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001  回滚本身失败也要继续清文件
            logger.exception("[attachments] 回滚失败，仍继续清理新建的物理文件")
        for k in new_keys:
            try:
                delete_by_key(k)
            except Exception:  # noqa: BLE001  单个文件删不掉不该阻断其余清理
                logger.exception("[attachments] 清理新建物理文件失败：key=%s", k)
        raise
    for att in created:
        await db.refresh(att)
    reads = [_to_read(att) for att in created]
    await fill_creator(db, reads)
    return reads
