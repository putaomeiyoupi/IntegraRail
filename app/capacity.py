"""列表端点「容量红线」告警（评审 §3.2 B3 / §3.5 E4 / 优化清单 B3）。

背景
----
本项目的多份列表端点是「``SELECT`` 全表 → 内存过滤（ACL）→ 切片返回」：扫描量与
**数据总量**线性相关、与页大小无关。这是清醒的取舍（正确性优先于扫描量，见
DEV_CODING_GUIDE §3.4），本模块**不改变该行为**，只补上此前缺失的一环——可见性：
数据涨到几十万行时，端点只会表现为「越来越慢」，没有任何信号提示是哪张表到了什么量级。

用法
----
在「已把 N 行读进内存」处调一次::

    from ..capacity import note as capacity_note   # 别名：note 太通用，易与局部变量撞名
    contracts = res.scalars().all()
    capacity_note("supply_contracts", len(contracts))

- 纯日志 + 进程内计数，**不改行为、不抛异常、不阻塞**（异常安全：内部全部 try 兜住）。
- 去抖：同一实体只在**首次越线**与**数量翻倍**时记录，避免每请求刷屏。
- 红线默认 5000 行，可用环境变量 ``SSR_CAPACITY_WARN_ROWS`` 覆盖（调低用于压测验证）。
- 已越线实体的最新行数可从 `/healthz` 的 ``capacity_alerts`` 读到（只回整数，不回业务细节）。

为什么阈值是「行数」而不是「耗时」：行数是数据侧客观量，与机器性能无关，可直接用于
回答「该加索引 / 该下推过滤 / 该归档了吗」。
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

_DEFAULT_WARN_ROWS = 5000

# entity -> 已告警过的最大行数（用于去抖：未翻倍不再重复告警）
_alerted: dict[str, int] = {}


def warn_rows() -> int:
    """红线行数（环境变量 ``SSR_CAPACITY_WARN_ROWS``，非法/非正值回退默认）。"""
    raw = os.getenv("SSR_CAPACITY_WARN_ROWS", "")
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_WARN_ROWS
    return val if val > 0 else _DEFAULT_WARN_ROWS


def note(entity: str, count: int) -> None:
    """在「已把 ``count`` 行读进内存」处打点；跨红线时告警（去抖，见模块 docstring）。"""
    try:
        limit = warn_rows()
        if count < limit:
            return
        prev = _alerted.get(entity, 0)
        if prev and count < prev * 2:
            return  # 去抖：未翻倍不重复告警
        _alerted[entity] = int(count)
        logger.warning(
            "[capacity] %s 单次装载 %d 行（红线 %d）：该端点全表进内存后过滤/切片，"
            "扫描量与数据总量线性相关。请评估「加索引 / 把过滤下推到 SQL / 归档冷数据」"
            "（评审 B3，DEV_CODING_GUIDE §3.4）。",
            entity,
            count,
            limit,
        )
    except Exception:  # pragma: no cover - 告警路径绝不可影响业务请求
        logger.debug("[capacity] note() 内部异常（已忽略）", exc_info=True)


def snapshot() -> dict[str, int]:
    """已越线实体的最新行数快照（供 /healthz 暴露；只含整数，无业务细节）。"""
    return dict(_alerted)


def reset() -> None:
    """测试用：清空去抖状态。"""
    _alerted.clear()
