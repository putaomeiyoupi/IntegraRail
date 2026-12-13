"""系统级设置：整组清洗 / 检索参数的统一配置出口（读写 + 连通性测试）。

⚠️ 权限码显示名（真源 ``app/permissions.py::_CATALOG``）：**「系统级设置（清洗与检索全组）」**
   —— 本码**不只管 embedding**：向量化 / 图生文 / OCR 阅读顺序 / OCR 扫描 / 文档转写 /
   表格结构化 / 切块 / 检索重排 / 数据出境清单全在本模块，另有 ``POST /ingest/reclean-all``
   （整库重清洗）。旧名把本码写成「只管 embedding 服务」（设置页当时确实只有 embedding）
   ⇒ 2026-09-26 随 R-0140 修正（目的：让授权人一眼看清这枚码的真实覆盖面）。

**配置优先级**（``docs/embedding-service-setup.md`` §5.3）：

    DB（本模块写入 ``app_settings`` 表，**改完即时生效、无需重启**） > 环境变量 > 内置默认

⇒ 使用者可在界面上自行切换 embedding 服务（本机 LM Studio ↔ 群晖 TEI），
无需改 compose 并重启容器。worker 每轮都会重新 ``resolve_config``，
故保存后**下一个任务**即用新配置。

权限：本模块**全部端点**统一走 ``settings:manage``（配置含内网地址与服务凭据，不放给普通用户）；
      另 ``POST /ingest/reclean-all``（整库重清洗）用同一枚码 —— 故它的显示名必须覆盖整组（见上）。

⚠️ ``api_key`` **永不明文回显**（只回 ``has_api_key``）；清除需显式 ``clear_api_key=true``。

R-0340（2026-12-07）：本文件原有 960 行 / 22 个端点，按域拆为两个子模块，本文件保留
共享写入 helper（``_upsert`` / ``_delete_key`` / ``_apply_fields``）与两个跨组端点
（``/schema`` 注册表、``/data-egress`` 出境清单）：

- ``set_model``：embedding / 图生文 / 检索重排（各含 ``/test``）
- ``set_parse``：OCR 阅读顺序 / 表格结构化 / VLM 转写 / 切块 / OCR 组

⚠️ 聚合在 ``app/main.py``（父模块不 include 子模块，否则父子互引成环）。
"""
from fastapi import APIRouter, Depends
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..deps import get_db
from ..ingest import ai_service as ai_service_mod
from ..ingest import embed as embed_mod
from ..ingest import params as ingest_params
from ..ingest import rerank as rerank_mod
from ..ingest import table_struct as table_struct_mod
from ..ingest import transcribe as transcribe_mod
from ..ingest import vision as vision_mod
from ..permissions import require_permission

router = APIRouter(prefix="/settings", tags=["系统设置"])

async def _upsert(db: AsyncSession, key: str, value: str, operator_id: int) -> None:
    row = await db.get(models.AppSetting, key)
    if row is None:
        db.add(models.AppSetting(key=key, value=value, updated_by=operator_id))
    else:
        row.value = value
        row.updated_by = operator_id


async def _delete_key(db: AsyncSession, key: str) -> None:
    """删除某键 ⇒ 该键**回落环境变量/默认**（与「设为空串」语义一致，见 settings 模型注释）。"""
    await db.execute(delete(models.AppSetting).where(models.AppSetting.key == key))


async def _apply_fields(
    db: AsyncSession, provided: dict, mapping: dict[str, str], operator_id: int
) -> list[str]:
    """按**三态语义**写入一批配置键，返回变更摘要（供日志）。

    ⚠️ embedding 与图生文**共用本函数** —— 两处若各写一份循环，某天改了「空串语义」
    只会命中其中一处，另一处静默不同（项目戒律：同一事实只允许一处完整版）。

    三态（由「字段是否出现在请求体」区分，**不用值判断**）：
    缺席 ⇒ 不改动；空串 ⇒ 删 DB 覆盖；非空 ⇒ 写 DB。
    日志摘要里 ``api_key`` 的值**以 ``***`` 代替**，绝不回显密钥。
    """
    changed: list[str] = []
    for field_name, db_key in mapping.items():
        if field_name not in provided:
            continue
        raw = provided[field_name]
        if raw is None:
            continue
        value = str(raw).strip()
        if value == "":
            await _delete_key(db, db_key)
            changed.append(f"{field_name}=<清除DB覆盖>")
        else:
            await _upsert(db, db_key, value, operator_id)
            changed.append(
                f"{field_name}={'***' if field_name == 'api_key' else value}"
            )
    return changed

# ------------------------------------------------- 配置字段元数据（D28/P1，注册表）
@router.get("/schema", response_model=schemas.SettingsSchemaOut,
            summary="配置字段元数据（注册表）—— 前端按它渲染配置页")
async def get_settings_schema(
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """返回**全部配置组与其界面字段**：默认值 / **钳制范围** / 推荐值 / 说明 / 风险 / 阶段。

    ⚠️ 这是 **D28/P1** 的核心出口 —— **字段元数据的唯一真源 = `app/ingest/params.py`**。
    前端按它渲染 ⇒ 加一个参数**只改注册表一处**（此前要改"后端 4–5 处 + 前端 1 处"，
    本仓库在 RBAC 权限码上已吃过这个亏）。

    ⚠️ 与 `GET /settings/{组}` 的**分工**：本端点只说"**有哪些字段、怎么显示**"，**不给值**；
    值仍走各组端点（值要按组做鉴权与 api_key 脱敏，元数据不需要）。
    ⚠️ `min/max` 是**服务端解析处真正执行**的钳制范围，**不是**界面提示 ——
    界面只负责少犯错，DB 被绕过界面直接改时由解析处兜住（`docs/INGEST_PARAMS.md` §四.4）。
    """
    return {"groups": ingest_params.schema()}


# ------------------------------------- 数据是否离开本机（2026-09-22）
@router.get("/data-egress", response_model=schemas.DataEgressOut,
            summary="数据是否离开本机（按当前配置的实际地址判定）")
async def get_data_egress(
    db: AsyncSession = Depends(get_db),
    _operator: models.User = Depends(require_permission("settings:manage")),
):
    """如实回答「清洗与检索时内容会不会离开本机」—— **只读**，不写任何配置。

    **为什么需要它**（2026-09-22 用户要求）：图生文 / VLM 转写 / 表格结构化改为
    **默认开启**后，内容会被送到所配服务 ⇒ 必须有一处**按实际地址**如实告知，
    而不是写一句静态免责声明（那种提示既拦不住人、也说不清发到哪）。

    ⚠️ **判定真源在后端**（`ai_service.is_loopback`）—— 前端只渲染、不自己解析 host：
    判据分两份的后果是"后端改了规则、界面还在说不会出境"，而这是**安全叙事**错误
    （把会出境的说成不出境），比普通 bug 严重。

    ⚠️ `embedding` **恒定列出**：向量化是清洗的**必经步骤**（只要切块就会调它），
    与各可选增强不同；它指向远程同样意味着正文离开本机。
    ⚠️ **表格结构化不单列**：它复用 `transcribe.*` 的连接参数（同一台服务），
    故与「VLM 文档转写」共用同一行地址；但它的 `enabled` 是独立的 ⇒ label 里注明。

    ⚠️ **检索重排（`rerank`）自 2026-09-25 起**也列入（用户拍板，`R-0127`）：它把
    **候选块正文 + 查询语**拼进 prompt 发往 `rerank.api_base`（`rerank.build_prompt`）。
    此前它缺席该清单 ⇒ 重排指向公网时提示条照旧全显「本机」，属同一类
    **安全叙事**错误（把会出境的说成不出境）。
    与其余各项的差别如实写进 label：① 它发生在**检索瞬间**而非清洗阶段；
    ② 候选取自 `clean_chunks`（**已脱敏**），不是原文快照。二者都**不改变**
    「是否离开本机」这一判断（脱敏不等于不出境）。
    """
    emb = await embed_mod.resolve_config(db)
    vis = await vision_mod.resolve_config(db)
    tr = await transcribe_mod.resolve_config(db)
    tbl = await table_struct_mod.resolve_config(db)
    rr = await rerank_mod.resolve_config(db)

    rows = (
        ("embedding", "Embedding 服务（切块向量化）", emb.api_base, True),
        ("vision", "图生文（VLM）", vis.api_base, vis.enabled),
        ("transcribe", "VLM 文档转写（表格结构化同址）", tr.api_base,
         tr.enabled or tbl.enabled),
        # 末位：它是唯一在**检索阶段**发送的一项（其余都在清洗阶段）⇒ 排在清洗类之后更易读
        ("rerank", "检索重排（rerank · 检索时发送，候选为脱敏块）", rr.api_base, rr.enabled),
    )
    services = [
        schemas.DataEgressServiceOut(
            key=key, label=label, api_base=base,
            loopback=ai_service_mod.is_loopback(base),
            enabled=enabled,
        )
        for key, label, base, enabled in rows
    ]
    # ⚠️ 只算**已启用**的：关掉的项即便指向公网也不会发内容，
    #    把它算成"会出境"会制造假警报 —— 喊多了就没人看了。
    #    ⚠️ 检索重排的 `enabled` 是**独立**开关（默认关），语义与清洗类各增强一致：
    #       关着就真的不会发 → 同样不计入（2026-09-25 纳入 rerank 时确认）。
    active_remote = [s for s in services if s.enabled and not s.loopback]
    warning = None
    if active_remote:
        detail = "；".join(f"{s.label} → {s.api_base}" for s in active_remote)
        # ⚠️ 文案**不再写「清洗时」**：纳入 rerank 后，清单里同时含清洗阶段与检索阶段两项
        #    （逐项的阶段差别写在 label 里）⇒ 总述句必须覆盖两者，否则又是一次失真。
        warning = (
            f"⚠️ 以下服务不在本机，相应内容会发往该地址：{detail}。"
            "若要内容不出本机，请把地址改成 127.0.0.1 / localhost，"
            "或在下方关掉对应的开关。"
        )
    return schemas.DataEgressOut(
        services=services, all_local=not active_remote, warning=warning,
    )
