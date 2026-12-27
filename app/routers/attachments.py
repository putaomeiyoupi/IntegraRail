"""附件域共享层：常量 / 白名单 / 校验 / 归属鉴权 / 标签 ACL / 复用判据。

R-0338（2026-12-07）：本文件原有 1,593 行、10 个端点，超门禁 C16 的 800 行红线，
按域拆为 6 个子模块（端点）＋ 本文件（共享 helper）：

- ``att_upload``   POST ""            批量上传（一传多绑 / 内容寻址 / 清洗复用）
- ``att_bind``     POST /bind、GET /pool   零字节绑定与可复用池
- ``att_list``     GET ""、GET /{id}/chunks 列表与清洗块详情
- ``att_archive``  GET /archive       资料库归档聚合视图
- ``att_reclean``  POST /{id}/reclean、POST /reclean-batch  重新清洗
- ``att_edit``     PATCH /{id}、DELETE /{id}  元数据与删除

⚠️ **聚合在 ``app/main.py``，不在本文件**：子模块顶部要 ``from .attachments import``
取共享函数，若本文件底部再 ``include_router`` 子模块 ⇒ 父子互引成环（``commissioning``
2026-12-06 已踩过）。故本文件**不定义 router**，与 ``wh_*`` / ``comm_*`` 同模式。

设计目标（见项目讨论）：
- 物资库当前需要「多文件 + 多类型」；未来「项目资料库」要上传数量/类型更多的文件。
- 通过 owner_type + owner_id 把所有业务对象的附件统一收敛到一张 Attachment 表，
  业务侧无需各自建文件表。
- 类型白名单 ALLOWED_EXT_BY_OWNER 按 owner_type 定制；校验复用魔数 + 大小上限。
- 访问控制按附件归属动态校验（见 _ensure_attachment_access）：material 走全局
  material:read/write，supply_shipment / purchase_arrival 反查所属合同做合同级 ACL。
"""
from typing import Any, List, Optional, Sequence

# 审计 P4-8：上传失败回滚 / 重洗等路径的异常留痕依赖 logger（原定义在本文件，保持同名）。
import logging

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import attachment_query, attachment_store, models, schemas
from ..archive_tags import ARCHIVE_OWNER_TYPES
from ..contract_acl import (
    ContractType,
    contract_is_visible,
    effective_contract_codes,
    get_user_contract_perms,
)
from ..ingest import magic  # ingest：魔数真源（上传校验与抽取路由共用，勿再本地写一份）
from ..ingest import notes as ingest_notes  # 降级判据的唯一实现（notes.is_degraded）
from ..library_perm import ACCESS_READ, ACCESS_WRITE, build_acl_from_db
from ..permissions import ADMIN_CODE, has_permission
from ..storage import url_of

logger = logging.getLogger(__name__)


# 资料库附件桶（2026-09-05 收敛：文件按标签组织、无项目实体 → 单桶 owner_type='library'）。
# ⚠️ 2026-11-09 删除早期的 `'project'` 兼容项：它从未被实现完全支持 ——
#    `_ensure_attachment_access` 与 `ALLOWED_EXT_BY_OWNER` 都没有 project 分支，
#    真存在该 owner_type 的行反而会 400「不支持的 owner_type」。声明兼容却不兼容，
#    留着只会误导。`attachments.owner_type='project'` 的存量行随首次部署清零。
LIB_OWNER_TYPES = ("library",)

# 各 owner_type 允许的文件扩展名（白名单）。物资保持窄范围；项目资料库等可在此扩展。
# --- 扩展名集合（**引用 `ingest/magic.py` 的单一真源**，勿在此再手写一份）------------
# 2026-09-17：图片集合由 magic 统一扩展为
#   png/jpg/jpeg/gif/webp/bmp + tiff/tif + heic/heif/avif（苹果拍照格式）+ 相机 RAW
#   （.cr2/.cr3/.nef/.arw/.dng/.raf/.orf/.rw2/.pef/.sr2/.raw）。
# ⚠️ 本次重构前这几个集合在此处**手写重复了 5 遍**、与 magic 各存一份 ⇒ 必然漂移
#    （上传准入放行、抽取侧却不认 ⇒ 表现为「能上传但搜不到内容」，极难排查）。
# ⚠️ RAW 体积较大（20–60MB）且设计上**只存不抽**（不做 OCR），故对全部含照片的
#    owner_type 一并开放 —— 是否上传由用户按业务判断，不做额外限制。
_PHOTO_EXTS = magic.ALL_IMAGE_EXTS | magic.RAW_EXTS
_OFFICE_EXTS = frozenset({".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"})
_TEXT_EXTS = frozenset({".txt", ".md", ".csv"})
_ARCHIVE_EXTS = frozenset({".zip", ".rar", ".7z"})

ALLOWED_EXT_BY_OWNER = {
    "material": _PHOTO_EXTS | {".pdf"},
    # 到货记录（供货 shipments，kind=arrive）附件：文件种类与物资库一致（照片/PDF）
    "supply_shipment": _PHOTO_EXTS | {".pdf"},
    # 采购到货记录（purchase_arrivals）附件：文件种类与物资库一致（照片/PDF）
    "purchase_arrival": _PHOTO_EXTS | {".pdf"},
    # 供货移交记录（transfer_records）附件：与到货记录同口径（照片/PDF），2026-10-17
    "supply_transfer": _PHOTO_EXTS | {".pdf"},
    # 采购签收记录（purchase_signoffs）附件：与到货记录同口径（照片/PDF），2026-10-17
    "purchase_signoff": _PHOTO_EXTS | {".pdf"},
    # 调试记录附件（Q2，v2.1）：现场照片/验收 PDF + Office 测试报告 + 文本日志；
    # 比到货记录宽（可挂 xlsx 报告），不开放压缩包（与业务归档惯例一致）
    "commissioning_record": _PHOTO_EXTS | {".pdf"} | _OFFICE_EXTS | _TEXT_EXTS,
    # 设备调试指南（2026-10-23）：**只允许 PDF** —— 用户明确要求「要求是 pdf 文件」。
    # ⚠️ 白名单只写 {".pdf"}：扩展名 + 魔数（%PDF）两道都由 _validate_head 把关，
    #    别为了「顺手支持图片」放宽 —— 指南是指导文档，混入照片会让调试窗口的
    #    「打开调试指南」预览行为不一致（图片需另做viewer）。
    "commissioning_guide": frozenset({".pdf"}),
    # 资料库单桶（标签组织文件）：办公文档 + 图片 + PDF + 压缩包等（2026-09-05 收敛；
    # D-18 补 .md/.csv 文本类，与设计文档 v1.0 白名单对齐）
    "library": _PHOTO_EXTS | {".pdf"} | _OFFICE_EXTS | _TEXT_EXTS | _ARCHIVE_EXTS,
}
def _validate_head(head: bytes, ext: str, owner_type: str) -> None:
    """仅校验文件头（扩展名白名单 + 魔数）。大小上限由 storage.save_stream 在流式写入时把关。

    魔数规则真源 = `app/ingest/magic.py`（2026-09-17 step 2 抽出）。本函数只保留
    「owner_type 白名单准入」这条**业务**判定，其余交给 `magic.magic_error()` ——
    错误文案与判定顺序与历史逐字一致（对外契约，勿改）。
    """
    allowed = ALLOWED_EXT_BY_OWNER.get(owner_type)
    if allowed is None:
        raise HTTPException(status_code=400, detail=f"不支持的 owner_type: {owner_type}")
    if ext not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"文件类型不允许：{ext}（{owner_type} 仅支持 {sorted(allowed)}）",
        )
    msg = magic.magic_error(head, ext)
    if msg:
        raise HTTPException(status_code=400, detail=msg)
def _to_read(att: models.Attachment) -> schemas.AttachmentRead:
    return schemas.AttachmentRead(
        id=att.id,
        owner_type=att.owner_type,
        owner_id=att.owner_id,
        category=att.category,
        storage_key=att.storage_key,
        original_name=att.original_name,
        mime_type=att.mime_type,
        size=att.size,
        url=url_of(att.storage_key),
        created_at=att.created_at,
        tags=sorted(t.id for t in (att.tags or [])),
        # D-18 资料库元数据：creator（username）由 fill_creator 批量回填
        title=att.title,
        description=att.description,
        created_by=att.created_by,
        # 清洗状态镜像（2026-09-18）：供「清洗状态」页与「重新清洗」入口判定
        clean_status=att.clean_status,
        clean_error=att.clean_error,
        clean_note=att.clean_note,
        # 降级角标（2026-09-21 D3）：列表与详情抽屉据此提示「清洗成功但内容降级」。
        # ⚠️ 一律由后端算（`notes.is_degraded`）—— 前端不得用 clean_status/clean_note 复推。
        degraded=ingest_notes.is_degraded(att),
    )
# ---------------------------------------------------------------- 标签挂载规则
async def _load_tag_tree(db: AsyncSession) -> dict[int, models.LibraryTag]:
    """全量加载标签节点（树 <1k 节点，一次拉全供内存判链）。"""
    rows = (await db.execute(select(models.LibraryTag))).scalars().all()
    return {t.id: t for t in rows}


async def _validate_tag_set(db: AsyncSession, tag_ids: list[int]) -> list[models.LibraryTag]:
    """校验并返回「文件将挂载的标签集合」的合法性（上传与 PATCH 共用）。

    规则（2026-09-05 用户拍板，标签树级语义）：
    1. 标签必须存在；
    2. **同一条祖先链不可并存**（如 示例项目 与其子孙 示例项目/第1标段）——
       子孙已隐含祖先（检索父节点命中子孙），并存属冗余 → 400 提示只保留最深；
    3. **互斥树（根 exclusive=true）内至多 1 个标签** → 400 提示该树单选、后贴替换。
    """
    ids = sorted(set(int(x) for x in tag_ids if str(x).strip()))
    if not ids:
        return []
    by_id = await _load_tag_tree(db)
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise HTTPException(status_code=400,
                            detail=f"tags 包含不存在的标签 id: {missing}")
    # 祖先链集合（tag_id -> 全部祖先 id），内存循环上溯（单亲树无环，深度上限防御）
    def ancestors(tid: int) -> set[int]:
        out: set[int] = set()
        cur = by_id[tid].parent_id
        guard = 0
        while cur is not None and guard < 200:
            out.add(cur)
            nxt = by_id.get(cur)
            if nxt is None:
                break
            cur = nxt.parent_id
            guard += 1
        return out

    for tid in ids:
        anc = ancestors(tid)
        hit = anc & set(ids)
        if hit:
            raise HTTPException(
                status_code=400,
                detail=f"标签「{by_id[tid].name}」与其上级标签「{by_id[min(hit)].name}」"
                       f"同属一条链路，请只保留最深的一层（下级标签已隐含上级）",
            )
    # 互斥树内去重：每个标签上溯到根，若根 exclusive=true 且集合内该树出现多个 → 400
    # R-0320 修正：value 是标签 id 列表，不是 int
    tree_of: dict[int, list] = {}
    for tid in ids:
        root = tid
        cur = by_id[tid]
        guard = 0
        while cur.parent_id is not None and guard < 200:
            root = cur.parent_id
            cur = by_id[root]
            guard += 1
        tree_of.setdefault(root, []).append(tid)
    for root, tids in tree_of.items():
        if by_id[root].exclusive and len(tids) > 1:
            names = "、".join(by_id[t].name for t in sorted(tids))
            raise HTTPException(
                status_code=400,
                detail=f"树「{by_id[root].name}」为互斥（单选）树，一个文件只能选其一：{names}",
            )
    return [by_id[i] for i in ids]


async def _tag_descendant_ids(db: AsyncSession, tag_id: int) -> set[int]:
    """返回 tag_id 及其全部子孙 id（继承检索：点父标签命中所有子孙挂载）。"""
    by_id = await _load_tag_tree(db)
    if tag_id not in by_id:
        raise HTTPException(status_code=404, detail="标签不存在")
    children_of: dict[int, list[int]] = {}
    for t in by_id.values():
        if t.parent_id is not None:
            children_of.setdefault(t.parent_id, []).append(t.id)
    out: set[int] = {tag_id}
    stack = list(children_of.get(tag_id, []))
    while stack:
        c = stack.pop()
        if c in out:
            continue
        out.add(c)
        stack.extend(children_of.get(c, []))
    return out
# ---------------------------------------------------------------- D-17 业务附件来源树并入
async def _can_read_attachment(
    request: Request, user: models.User, db: AsyncSession, att: models.Attachment,
    memo: Optional[dict] = None,
) -> bool:
    """业务侧可读闸门（复用 _ensure_attachment_access）：403/404 静默剔除（列表语境不抛错防枚举）。

    ``memo`` 透传 ACL 上下文复用容器（见 _ensure_attachment_access）。
    """
    try:
        await _ensure_attachment_access(
            request, user, db, att.owner_type, att.owner_id, need_write=False, memo=memo,
            attachment=att,
        )
        return True
    except HTTPException:
        return False


async def _archive_visible_rows(
    request: Request, user: models.User, db: AsyncSession, rows: "Sequence[models.Attachment]"
) -> "Sequence[models.Attachment]":
    """对业务桶行做业务侧可读过滤；admin 直通。library 桶行不受此闸门限制。

    ⚠️ 性能（评审 P0-2(c) 同款手法，2026-09-10）：本函数是**逐行**调用（归档列表分页在
    Python 层后置切片，N = 归档总量而非页大小），而 commissioning_record 行的读闸会全量
    装载项目树 ACL。故此处建一个**请求内** memo 传给每次判定 —— 把 N 次全量装载降为 1 次。
    判定语义零改动（同一请求窗口内不做 ACL 变更）。
    """
    if has_permission(user, ADMIN_CODE):
        return rows
    memo: dict = {}
    out: list[models.Attachment] = []
    for r in rows:
        if r.owner_type in ARCHIVE_OWNER_TYPES and not await _can_read_attachment(
            request, user, db, r, memo=memo
        ):
            continue
        out.append(r)
    return out
# ---------------------------------------------------------------- 标签级 ACL 守卫（2026-09-05）
async def _require_file_tag_access(
    db: AsyncSession, user: models.User, *,
    owner_type: str, read_tags: Optional[list] = None, write_tags: Optional[list] = None,
    action: str = "操作", memo: Optional[dict] = None,
) -> None:
    """资料库文件的标签级 ACL 守卫（读/写分开；所有标签须通过；未配置树开放）。

    - super-admin（user:manage）恒直通（模块级 library 权限已在 _ensure_attachment_access 校验）。
    - 对 LIB_OWNER_TYPES（library）与 ARCHIVE_OWNER_TYPES（material/supply_shipment/
      purchase_arrival，D-17 业务附件归档后可带资料库标签）生效；
      其余 owner_type 无标签语义，直接放行。
    - read_tags/write_tags 为空/None 时跳过对应判定（无标签文件按开放处理）。
    """
    if owner_type not in LIB_OWNER_TYPES and owner_type not in ARCHIVE_OWNER_TYPES:
        return
    if has_permission(user, ADMIN_CODE):
        return
    if not read_tags and not write_tags:
        return
    ctx = (memo or {}).get("__lib_acl_ctx__")
    if ctx is None:
        ctx = await build_acl_from_db(db)
        if memo is not None:
            memo["__lib_acl_ctx__"] = ctx
    if read_tags is not None and not ctx.file_allowed(user.id, read_tags, ACCESS_READ):
        raise HTTPException(
            status_code=403,
            detail=f"该文件含你在授权树外（或未开通读权限）的标签，无法{action}；"
                   f"请让管理员在「资料库权限管理」中开通对应标签",
        )
    if write_tags is not None and not ctx.file_allowed(user.id, write_tags, ACCESS_WRITE):
        raise HTTPException(
            status_code=403,
            detail=f"目标标签含你在授权树外（或未开通写权限）的标签，无法{action}；"
                   f"请让管理员在「资料库权限管理」中开通对应标签",
        )
async def _ensure_attachment_access(
    request: Request,
    user: models.User,
    db: AsyncSession,
    owner_type: str,
    owner_id: int,
    *,
    need_write: bool,
    memo: Optional[dict] = None,
    attachment: Optional[models.Attachment] = None,
) -> None:
    """按附件归属做合同级/域级鉴权（与各业务路由同源，合并算法单一真源）。

    - ``material``（物资库，无合同域）→ 全局 ``party:read`` / ``party:write``；
    - ``library``（资料库单桶，2026-09-05 收敛：文件按标签组织、无项目实体）→
      全局 ``library:read`` / ``library:write``；
    - ``supply_shipment`` → 反查 ``SupplyShipment.contract_id``，做合同级
      ``supply:read`` / ``supply:write`` 校验（DENY 收回、GRANT-only 追加同列表口径）；
    - ``purchase_arrival`` → 反查 ``PurchaseArrival.contract_id``，做合同级
      ``purchase:read`` / ``purchase:write`` 校验；
    - ``supply_transfer`` → 反查 ``TransferRecord.contract_id``，合同级 supply 校验
      （2026-10-17：移交记录新增附件列）；
    - ``purchase_signoff`` → 反查 ``PurchaseSignoff.contract_id``，合同级 purchase 校验
      （2026-10-17：采购签收，供货移交的镜像）。

    对象不存在一律 404（避免枚举）；未知 owner_type 400；无权限 403。

    ``memo``（可选）= 单次请求内的 ACL 上下文复用容器，仅作用于 commissioning_record
    分支的项目树判定（逐行循环时 N 次全量装载 → 1 次）；传 None 则每次重建。

    ``attachment``（可选，B5-36 单一附件闸）：传入附件行时，对 library / 归档桶追加**标签级 ACL**
    （读要全部标签 READ、写要全部标签 WRITE）—— 所有按附件鉴权的端点（chunks / reclean /
    ingest-files / uploads / 归档列表…）自动获得标签闸；按 owner 的上传校验不传（无附件行）。
    """
    if attachment is not None and (
        attachment.owner_type in LIB_OWNER_TYPES
        or attachment.owner_type in ARCHIVE_OWNER_TYPES
    ):
        tag_ids = [t.id for t in (attachment.tags or [])]
        if need_write:
            await _require_file_tag_access(
                db, user, owner_type=attachment.owner_type, write_tags=tag_ids,
                action="修改该文件", memo=memo,
            )
        else:
            await _require_file_tag_access(
                db, user, owner_type=attachment.owner_type, read_tags=tag_ids,
                action="查看该文件", memo=memo,
            )
    code: Optional[str] = None
    ctype: Optional[ContractType] = None
    contract_id: Optional[int] = None
    if owner_type == "material":
        # ⚠️ 2026-12-02（R-0291 P0）：物资已拆出 party 域，附件跟着走 material:*
        code = "material:write" if need_write else "material:read"
        if not has_permission(user, code):
            raise HTTPException(
                status_code=403,
                detail=f"无权限访问该物资附件（缺少 {code}）",
            )
        return
    if owner_type == "asset":
        # R-0291 P3-B：资产交付佐证（移交单/验收单/调试报告）
        code = "warehouse:write" if need_write else "warehouse:read"
        if not has_permission(user, code):
            raise HTTPException(
                status_code=403,
                detail=f"无权限访问该资产佐证（缺少 {code}）",
            )
        if await db.get(models.InventoryAsset, int(owner_id)) is None:
            raise HTTPException(404, "资产不存在")
        return
    if owner_type == "library":
        # 资料库单桶：无业务对象实体可查，鉴权仅看模块级 library 权限。
        code = "library:write" if need_write else "library:read"
        if not has_permission(user, code):
            raise HTTPException(
                status_code=403,
                detail=f"无权限访问资料库附件（缺少 {code}）",
            )
        return
    # R-0320：row 在下面四个分支里分别是四种单据（供货/采购到货/移交/签收），
    #   同函数复用 ⇒ mypy 只认第一次推断。标 Any 表达"这里是鸭子类型"。
    row: Any = None
    if owner_type == "supply_shipment":
        row = await db.get(models.SupplyShipment, owner_id)
        if row is None:
            raise HTTPException(status_code=404, detail="供货记录不存在")
        ctype, contract_id = ContractType.SUPPLY, row.contract_id
        code = "supply:write" if need_write else "supply:read"
    elif owner_type == "purchase_arrival":
        row = await db.get(models.PurchaseArrival, owner_id)
        if row is None:
            raise HTTPException(status_code=404, detail="采购到货记录不存在")
        ctype, contract_id = ContractType.PURCHASE, row.contract_id
        code = "purchase:write" if need_write else "purchase:read"
    elif owner_type == "supply_transfer":
        row = await db.get(models.TransferRecord, owner_id)
        if row is None:
            raise HTTPException(status_code=404, detail="供货移交记录不存在")
        ctype, contract_id = ContractType.SUPPLY, row.contract_id
        code = "supply:write" if need_write else "supply:read"
    elif owner_type == "purchase_signoff":
        row = await db.get(models.PurchaseSignoff, owner_id)
        if row is None:
            raise HTTPException(status_code=404, detail="采购签收记录不存在")
        ctype, contract_id = ContractType.PURCHASE, row.contract_id
        code = "purchase:write" if need_write else "purchase:read"
    elif owner_type == "commissioning_record":
        # Q2（v2.1）：调试记录附件读闸 = 模块码 commissioning:read + 节点级 ACL；
        # 写闸（上传/删除）与 commissioning router **同一真源**（commissioning_perm 的
        # project_node_write_reason）：显式 write 覆盖集内放行（仅 commissioning:read 码
        # 的用户被授节点 write 亦可上传，Q8「授权即能力」），否则全局
        # commissioning:write × 开放树；super-admin 恒直通。
        rec = await db.get(models.CommissioningRecord, owner_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="调试记录不存在")
        dev = await db.get(models.Device, rec.device_id)
        if dev is None:
            raise HTTPException(status_code=404, detail="调试记录关联设备不存在")
        from ..commissioning_perm import (  # 局部导入防循环（commissioning_perm 仅依赖 models）
            ACCESS_READ, build_project_acl_from_db, project_node_write_reason,
        )
        if has_permission(user, ADMIN_CODE):
            return
        if need_write:
            reason = await project_node_write_reason(db, user, dev.project_node_id, memo=memo)
            if reason:
                raise HTTPException(status_code=403, detail=reason)
            return
        # 读闸（与 /commissioning 列表口径一致：全局码 + 节点 ACL 范围）
        if not has_permission(user, "commissioning:read"):
            raise HTTPException(
                status_code=403,
                detail="无权限访问该调试记录附件（缺少 commissioning:read）",
            )
        ctx = await build_project_acl_from_db(db, memo=memo)
        if not ctx.node_allowed(user.id, dev.project_node_id, ACCESS_READ):
            raise HTTPException(
                status_code=403,
                detail="无权限访问该调试记录附件（设备所在节点未对您开放）",
            )
        return
    elif owner_type == "commissioning_guide":
        # 2026-10-23：设备调试指南（PDF）—— 归属实体是**设备**（owner_id = device.id），
        # 与调试记录附件走**同一真源**的调试权限口径（写 = 项目节点写闸；
        # 读 = commissioning:read + 节点 ACL；super-admin 恒直通）。
        # ⚠️ 未登记本分支 ⇒ 上传/下载一律 400「不支持的 owner_type」。
        dev = await db.get(models.Device, owner_id)
        if dev is None:
            raise HTTPException(status_code=404, detail="设备不存在")
        from ..commissioning_perm import (  # 局部导入防循环（同 commissioning_record 分支）
            ACCESS_READ as _ACCESS_READ,
            build_project_acl_from_db as _build_project_acl_from_db,
            project_node_write_reason as _project_node_write_reason,
        )
        if has_permission(user, ADMIN_CODE):
            return
        if need_write:
            reason = await _project_node_write_reason(db, user, dev.project_node_id, memo=memo)
            if reason:
                raise HTTPException(status_code=403, detail=reason)
            return
        if not has_permission(user, "commissioning:read"):
            raise HTTPException(
                status_code=403,
                detail="无权限访问该设备调试指南（缺少 commissioning:read）",
            )
        ctx = await _build_project_acl_from_db(db, memo=memo)
        if not ctx.node_allowed(user.id, dev.project_node_id, _ACCESS_READ):
            raise HTTPException(
                status_code=403,
                detail="无权限访问该设备调试指南（设备所在节点未对您开放）",
            )
        return
    else:
        raise HTTPException(status_code=400, detail=f"不支持的 owner_type: {owner_type}")

    is_super_admin = has_permission(user, ADMIN_CODE)
    perms_map = await get_user_contract_perms(request, user, db)
    if need_write:
        effective = effective_contract_codes(
            user.permissions or [], perms_map, ctype, contract_id,
            is_super_admin=is_super_admin,
        )
        if code not in effective:
            raise HTTPException(
                status_code=403,
                detail=f"无权限访问该合同附件（缺少 {code}，合同范围 {ctype.value}:{contract_id}）",
            )
        return
    if not contract_is_visible(
        user.permissions or [], perms_map, ctype, contract_id,
        is_super_admin=is_super_admin,
    ):
        raise HTTPException(
            status_code=403,
            detail=f"无权限查看该合同附件（合同范围 {ctype.value}:{contract_id}）",
        )
# ---------------------------------------------------------------------------
# 一次上传 / 一次绑定 → **多台设备**（2026-10-23，调试指南）
#
# 背景（用户拍板）：批量生成 100 台设备时同一份指南 PDF **只该传一次**；
# 第二批再用同一份文件时，前端「看起来没区别」、后端也**不该重跑一遍管线**。
#
# ⚠️ 这三件事是**三件不同的事**，别混为一谈（前两条此前常被当成一回事）：
#   ① **磁盘**：内容寻址（`D25`）早就只存一份 —— 这是**老机制**，不是本次新增；
#   ② **网络**：字节是否真的从浏览器传上来（此前 100 台 = 100 次全量上传，本次消灭）；
#   ③ **管线**：抽取/切块/向量化是否重跑（此前每次上传都入队一次，本次按内容去重）。
# ---------------------------------------------------------------------------

#: 单次「一传多绑」的 owner 上限（防一次请求建出上万行；业务侧批量建档量级远低于此）
MAX_BIND_OWNERS = 500
#: 复用清洗结果时写进 `clean_note` 的说明（真源在 `attachment_store`，此处仅转出避免两处字面量）
REUSE_CLEAN_NOTE = attachment_store.REUSE_CLEAN_NOTE
def _parse_owner_targets(
    owner_id: Optional[int], owner_ids_text: Optional[str], owner_ids_body: Optional[List[int]] = None
) -> List[int]:
    """解析「一次上传/绑定多台」的目标 owner 集合（去重保序）。

    - ``owner_ids_text``：query 形态（逗号分隔，上传端点用）；
    - ``owner_ids_body``：JSON 形态（绑定端点用）；
    - 两者都空时回落单值 ``owner_id``（旧调用方零改动）。
    """
    if owner_ids_body is not None:
        ids = [int(x) for x in owner_ids_body]
    elif owner_ids_text:
        try:
            ids = [int(x) for x in owner_ids_text.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(
                status_code=400, detail="owner_ids 参数格式错误：应为逗号分隔的 id"
            )
    elif owner_id is not None:
        ids = [int(owner_id)]
    else:
        raise HTTPException(status_code=400, detail="缺少 owner_id 或 owner_ids")
    if not ids:
        raise HTTPException(status_code=400, detail="owner 目标为空")
    if len(ids) > MAX_BIND_OWNERS:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多绑定 {MAX_BIND_OWNERS} 个对象（本次 {len(ids)} 个）",
        )
    seen: set[int] = set()
    out: List[int] = []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out
async def _find_clean_source(db: AsyncSession, storage_key: str) -> Optional[models.Attachment]:
    """同内容且已清洗完成的行（**唯一真源在 `attachment_store`**，管线侧复用同一判据）。"""
    return await attachment_store.find_clean_source(db, storage_key)


async def _copy_clean_chunks(db: AsyncSession, target_id: int, source_id: int) -> None:
    """复制清洗块（**唯一真源在 `attachment_store`**，避免两处各写一份 INSERT...SELECT）。"""
    await attachment_store.copy_clean_chunks(db, target_id, source_id)
async def _apply_tag_filters(
    db: AsyncSession, stmt, *, tags: Optional[str], tag_id: Optional[int]
):
    """资料库标签过滤（/attachments 与 /attachments/archive 共用，保证口径一致）。

    - ``tags``：多选 AND。每个选中标签均须在其「自身+全部子孙」集合中命中至少 1 个标签，
      用 EXISTS 子查询（不用 join），避免同一附件因命中多个标签而重复返回。
    - ``tag_id``：单选继承检索（命中自身及全部子孙）。
    二者同时给出时以 tags 为准（与既有 list_attachments 语义相同）。
    """
    if tags is not None:
        ids: list[int] = []
        for part in tags.split(","):
            p = part.strip()
            if not p:
                continue
            if not p.isdigit():
                raise HTTPException(status_code=400, detail="tags 参数格式错误：应为逗号分隔的标签 id")
            ids.append(int(p))
        for tid in ids:
            desc = await _tag_descendant_ids(db, tid)  # 未知 id 抛 404（与 tag_id 口径一致）
            stmt = stmt.where(
                select(1)
                .where(
                    models.AttachmentTag.attachment_id == models.Attachment.id,
                    models.AttachmentTag.tag_id.in_(desc),
                )
                .exists()
            )
    elif tag_id is not None:
        desc = await _tag_descendant_ids(db, tag_id)
        # B5-37：与 tags 分支同构的 EXISTS —— 同附件挂同子树多个兄弟标签时不得重复出行
        stmt = stmt.where(
            select(1)
            .where(
                models.AttachmentTag.attachment_id == models.Attachment.id,
                models.AttachmentTag.tag_id.in_(desc),
            )
            .exists()
        )
    return stmt
def _apply_q_filter(stmt, q: Optional[str]):
    """关键字全文搜索（D-18）：匹配 title / original_name / content_text **及清洗块内容**。

    ⚠️ 实现已迁至 `app/attachment_query.py::apply_q_filter`（**口径唯一真源**）——
    本函数只是**保留旧名的薄壳**，让两个调用点（`list_attachments` /
    `list_archive_attachments`）零改动。改搜索口径**请改那边**：
    MCP（`mcp/visible.py::_q_filter`）是同一个实现的另一处委托，
    两处的 SQL 由 `tests/test_attachment_query.py` 断言逐字相同。

    历史（2026-09-18 更新）：原实现只匹配 title / original_name / content_text。
    清洗块 `attachment_clean_chunks` 此前**只写不读**，导致其独有内容
    （存量图片/扫描件的 OCR 文本、将来的图生文描述）无法被搜索发现 ——
    现四者取 OR，理由见公共模块 docstring。

    ⚠️ **显式传 `include_plaintext=True`**：主应用是**内部**检索，使用者已通过
    `_ensure_attachment_access` + 标签 ACL 的鉴权，故始终可搜明文正文快照。
    这与 MCP 侧（默认只搜脱敏内容）是**有意的差异**：MCP 是对外供料面。
    **不要**因为「看起来应该统一」而把它改成默认值。

    ⚠️ 同理 **`exclude_isolated=False`**：**凭据类整篇隔离只在 MCP（对外）生效**。
    主应用是内部检索，按「内部明文化」原则**不隔离** ——
    否则内部连自己的运维文档（如「XX系统密码交接说明.pdf」）都搜不到。
    见 `app/credential_guard.py` 模块 docstring。
    """
    return attachment_query.apply_q_filter(
        stmt, q, include_plaintext=True, exclude_isolated=False
    )
