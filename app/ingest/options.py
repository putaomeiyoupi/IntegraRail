"""抽取链路的**可选增强配置打包**（``ExtractOptions``，2026-09-19）。

## 为什么要有这个模块

``pipeline.prepare`` / ``extract.extract_text`` 的「可选增强配置」是一个个加上来的，
每加一个就要**在边界上多一个位置参数**，于是：

- 调用方（worker / 上传路径 / 回填脚本 / 测试）要一路透传 N 个 ``*_cfg``；
- **测试替身都按位置收参** ⇒ 边界签名一变，替身立刻 ``TypeError``。

实锤（连续三次、都是同一形态）：F3 加 ``layout_cfg`` 打掉 **5 处**替身、
F7 加 ``transcribe_cfg`` 又打掉 **7 处**。每次都要在「改产品代码」之外再修一遍测试，
且**漏掉任何一处就是用例静默失效**（替身收不到参数 → 断言打在空中）。

⇒ 把「抽取阶段用到的全部可选配置」收敛成**一个不可变对象**，
边界签名从此冻结为 ``(data, ext, options=None)``；
新增一类增强只需在 ``ExtractOptions`` 上加字段，**调用方与替身一律不受影响**。
签名冻结由 ``tests/api/test_extract_options.py`` 的守卫用例强制。

## 与 ``image.ocr_text`` 的关系（刻意**不**打包）

``image.ocr_text`` 只消费 ``layout`` 一项，且 ``image`` 是 ``vision`` / ``transcribe``
的**下游**（两者都 ``from . import image``）⇒ 若让 ``image`` 依赖本模块就会**成环**。
故该函数继续收 ``layout_cfg``，由 ``extract`` 侧从 options 取出后传入。

## 语义约定（与各配置自身一致）

任一字段为 ``None`` ⇒ 该类增强**未启用**，行为与接入前**逐字相同**；
``ExtractOptions()``（全 None）等价于「不传 options」—— 两者的等价性有探针实测
（见 ``TOPICS_audit_discipline.md`` 的等价重构口径）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from . import chunk as chunk_mod
from . import image as image_mod
from . import layout as layout_mod
from . import table_struct as table_struct_mod
from . import transcribe as transcribe_mod
from . import vision as vision_mod

logger = logging.getLogger("app.ingest.options")

#: 三份配置的解析清单：``(字段名, 中文名, 解析失败时的动作说明, 解析函数)``。
#:
#: ⚠️ 顺序 = 日志顺序，与打包前的逐项 ``try/except`` **逐字一致**（便于跨版本比对日志）。
#: ⚠️ 每项的失败日志文案也必须与旧实现逐字相同 —— 这三条是排查「为什么这个增强没生效」
#: 的唯一线索，措辞变化会让历史日志对不上。
_PIECES: tuple[
    tuple[str, str, str, Callable[[Optional[AsyncSession]], Awaitable[Any]]], ...
] = (
    ("vision", "图生文", "跳过图生文", vision_mod.resolve_config),
    ("layout", "阅读顺序", "不做重排", layout_mod.resolve_config),
    ("transcribe", "VLM 转写", "不做转写", transcribe_mod.resolve_config),
    # ⚠️ 新增项**一律追加在末尾**（插队会让历史日志的项序对不上）
    ("table", "表格结构化", "不做表格结构化", table_struct_mod.resolve_config),
    # ⭐ D28/P2 追加：OCR 组参数（**不是"开不开"类增强**，故解析失败时回落内置默认而非"停用"）
    ("ocr", "OCR", "回落内置默认（OCR 仍照常跑）", image_mod.resolve_config),
    # ⭐ D28/P3 追加：切块组参数（**不是"开不开"类增强**，故解析失败回落内置默认而非"停用"）
    ("chunk", "切块", "回落内置默认（切块仍照常跑）", chunk_mod.resolve_config),
)


@dataclass(frozen=True)
class ExtractOptions:
    """抽取阶段的**可选增强**配置打包（全部可选；全 ``None`` = 关闭全部增强）。

    ``frozen=True``：配置在解析后**不应再被改写** —— 它会被跨线程传进
    ``asyncio.to_thread`` 执行的 ``prepare``，可变对象在这里是隐患。

    各字段语义见对应模块的 ``*Config``；本对象只负责**搬运**，不做任何解释。
    """

    #: 图生文（step 8）：给图片追加 VLM 画面描述
    vision: Optional[vision_mod.VisionConfig] = None
    #: OCR 阅读顺序重排（F3）：只影响走 OCR 的路径
    layout: Optional[layout_mod.LayoutConfig] = None
    #: VLM 文档转写（F7）：**重**操作，只应在后台清洗链路启用
    transcribe: Optional[transcribe_mod.TranscribeConfig] = None
    #: 表格结构化（S2/S3）：把表格页换成 Markdown 表格（结构 + 数值双来源）。
    #: ⚠️ **重**操作（每页多调一次 VLM），且会**替换**该页抽取结果；**默认开启**（2026-09-22 用户拍板）。
    table: Optional[table_struct_mod.TableConfig] = None
    #: OCR 组参数（**D28/P2**）：空闲卸载阈值 + 扫描件 OCR 页数上限。
    #: ⚠️ **它不是「增强开关」**（另一类语义）：这四项是"开不开某能力"，而 OCR 组是
    #:    "这个能力跑多久 / 占多少内存"的参数，**始终存在默认值** ⇒ 见 `is_empty`。
    ocr: Optional[image_mod.OcrConfig] = None
    #: 切块组参数（**D28/P3**）：目标块长 / 重叠 / 上限 / 下限。
    #: ⚠️ 与 `ocr` 同类 —— 是**参数**（恒有默认值），不是「开不开某增强」⇒ 见 `is_empty`。
    chunk: Optional[chunk_mod.ChunkConfig] = None

    @property
    def is_empty(self) -> bool:
        """四项**增强开关**全 ``None`` ⇒ 「无需任何增强」的等价态。

        ⚠️ **刻意不计入 `ocr` / `chunk`**（D28/P2、P3）：它们是**参数**（有内置默认值、永远在生效），
        不是"开/不开某增强"。若把它们算进来，`resolve()` 之后 `is_empty` 将恒为 False，
        该判据就废了（它现在的用途是"与不传 options 是否等价"）。
        """
        return (self.vision is None and self.layout is None
                and self.transcribe is None and self.table is None)

    @classmethod
    async def resolve(cls, db: Optional[AsyncSession] = None) -> "ExtractOptions":
        """解析三份 effective 配置：**DB > 环境变量 > 内置默认**（实现真源 ``ai_service``）。

        ``db`` 为 ``None``（CLI / 单测）时仅走「环境变量 > 默认」。

        ⚠️ **任一解析失败都不阻断**：三类都是可选增强，退化成 ``None`` 即等价于未启用。
        这与打包前逐项 ``try/except`` 的行为一致 —— 一个坏配置绝不能让整批附件清洗失败。
        """
        resolved: dict[str, Any] = {}
        for field_name, label, note, resolver in _PIECES:
            try:
                resolved[field_name] = await resolver(db)
            except Exception as e:  # noqa: BLE001
                logger.warning("[ingest] %s配置解析失败，本附件%s：%s", label, note, e)
                resolved[field_name] = None
        return cls(**resolved)
