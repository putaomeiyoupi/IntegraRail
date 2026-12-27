"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：library

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import ORMModel
from datetime import datetime
from pydantic import BaseModel, Field
from typing import List, Literal, Optional

class AttachmentChunkRead(ORMModel):
    """一个清洗块（含块级元信息与**归一化坐标**）—— `F5b`，2026-09-22。

    用途：界面「预览图上定位」＋ 人工核对"系统从这张图里到底读出了什么"。

    ⚠️ ``content`` 是**清洗块原文（已脱敏）**，与 `attachments.content_text`（**未脱敏**全文快照）
    **不同源**（PII 双轨制，见 `TOPICS_contracts.md` 契约 ④）——
    这里给的是**更保守**的那一轨，故对只读使用者安全（与 MCP 只供脱敏内容同一取向）。

    ⚠️ ``bbox`` = ``None`` 表示该块**没有可信坐标**（文本层 / docx / xlsx 天然没坐标；
    该页被表格结构化或 VLM 转写**替换**过；对齐判据不满足）⇒ 界面**不得画框**，
    更**不得**用"默认框"冒充定位（"没定位" ≠ "定位到整页"）。
      归一化 0–1，``(x0, y0, x1, y1)``，左上为原点，相对**该页画布**；``page`` 为 **1 基**页号。
    """
    seq: int
    content: str
    #: 字符数（= `len(content)`，与 `chunk.Chunk.chars` 同口径；块内**含**面包屑行）
    chars: int
    tokens: Optional[int] = None
    heading_path: Optional[str] = None
    #: 块类型（F5a）：取值真源 `ingest/chunk.py::BLOCK_*`；``None`` = **未标注**（老块），
    #: ⚠️ **不等于** ``paragraph``。
    block_type: Optional[str] = None
    is_table: Optional[bool] = None
    #: 归一化坐标；``None`` = **没有可信坐标**（见类 docstring）。
    bbox: Optional[List[float]] = None
    page: Optional[int] = None


class LibraryTagCreate(BaseModel):
    """新建标签。父标签 id 缺省为顶级（NULL）；同一父级下不允许重名。

    exclusive：树级互斥（仅建根标签时允许传 true）= 该树内一个文件至多贴 1 个标签；
    非根标签建分支时该字段被忽略（分支是否互斥由树根决定）。"""
    name: str = Field(max_length=80)
    parent_id: Optional[int] = None
    exclusive: bool = False


class LibraryTagUpdate(BaseModel):
    """改标签名（同级重名由后端查重拒绝）；exclusive 仅在根节点上允许变更。"""
    name: str = Field(max_length=80)
    exclusive: Optional[bool] = None


class LibraryTagRead(ORMModel):
    """标签树节点。level 由后端按父级推导（1 起）；child_count 为直接子节点数。"""
    id: int
    parent_id: Optional[int] = None
    name: str
    exclusive: bool = False    # 树级互斥标记（根节点携带该树的互斥属性）
    level: int
    child_count: int = 0
    file_count: int = 0    # 挂载本标签（含子孙）的文件数
    system: bool = False   # 系统管理树节点（合同/物资/业务附件）——前端据此隐藏编辑入口
    #: F6-07：当前账号对该标签子树是否有写授权（上传/改标签页据此把只读标签置灰；None=未计算）
    can_write: Optional[bool] = None


# ------------------------- 资料库标签级权限（2026-09-05） -------------------------
LIB_ACCESS = Literal["read", "write"]


class LibraryTagPermissionRead(ORMModel):
    """资料库标签级授权行。作用域=tag_id 及其全部子孙。"""
    id: int
    user_id: int
    tag_id: int
    access: LIB_ACCESS
    granted_by: int
    created_at: Optional[datetime] = None


class LibraryPermMatrixUser(BaseModel):
    """矩阵行：可被授权的资料库用户（活跃且非 admin；admin 恒直通无需行）。"""
    user_id: int
    username: str
    full_name: str = ""
    global_read: bool = False     # 全局是否持 library:read（无 read 授权时打标提示）
    global_write: bool = False    # 全局是否持 library:write


class LibraryPermissionMatrix(BaseModel):
    """资料库标签权限矩阵：可用用户 + 授权行扁平列表（前端按标签树铺格）。"""
    users: List[LibraryPermMatrixUser] = Field(default_factory=list)
    grants: List[LibraryTagPermissionRead] = Field(default_factory=list)


class LibraryPermissionSaveItem(BaseModel):
    """单格 diff：grant=True 授权 / grant=False 收回该 (user, tag, access)。"""
    user_id: int
    tag_id: int
    access: LIB_ACCESS
    grant: bool


class LibraryPermissionSaveRequest(BaseModel):
    changes: List[LibraryPermissionSaveItem] = Field(default_factory=list)


class LibraryPermissionSaveResult(BaseModel):
    granted: int = 0
    revoked: int = 0
