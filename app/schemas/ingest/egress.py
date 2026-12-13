"""清洗管线 schema —— 数据出口（R-0336 4C：从 ingest.py 按域拆出）。"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class DataEgressServiceOut(BaseModel):
    """「数据是否离开本机」提示条的一行（只读，2026-09-22）。

    ⚠️ 判据（``loopback``）**只由后端给**（``ai_service.is_loopback``）——
    前端**不得**自己解析 host 判断：判据一旦分两份，某天后端改了规则、界面还在按老规则
    说「不出本机」，而那是**安全叙事**错误（把会出境的说成不出境），比普通 bug 严重。
    """

    key: str
    #: 中文名（如「Embedding 服务」）
    label: str
    #: effective 地址（**原样展示**，便于用户自己核对）
    api_base: str
    #: 该地址是否在**本机**（判定真源 = `ai_service.is_loopback`）
    loopback: bool
    #: 该项**当前是否启用**（未启用 ⇒ 不会有内容发往该地址 —— 清洗类看各自的开关，
    #: 检索重排看 `rerank.enabled`，默认关）
    enabled: bool


class DataEgressOut(BaseModel):
    """「数据是否离开本机」总览（2026-09-22 用户要求：四项默认开启后必须如实提示）。

    提示的判据是**配置里的实际地址**，不是静态免责声明 ——
    "写了但拦不住人、也说不清发到哪"的提示等于没有。

    ⚠️ 覆盖范围**同时含清洗阶段与检索阶段**（2026-09-25 起纳入 `rerank`，`R-0127`）——
    逐项的阶段差别写在各自的 ``label`` 里；总述口径不得只写「清洗」（那会重新变成失真）。
    """

    services: list[DataEgressServiceOut]
    #: **所有已启用的**项都在本机 ⇒ 清洗与检索的内容都不出本机
    all_local: bool
    #: 非本机时的人类可读提示（**文案只有这一份**，前端原样渲染）；全本机时为 None
    warning: Optional[str] = None
