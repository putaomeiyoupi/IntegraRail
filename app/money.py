"""金额 / 数量舍入统一口径（2026-08-31 审计 P3 落地）。

背景：全链三层舍入口径此前不一致——
- PG ``numeric`` 的 ``round`` = HALF_AWAY_FROM_ZERO（正数即四舍五入），
  ``app/models/`` 的 ``line_amount`` Computed 列与大量 ``UPDATE round(CAST(... AS NUMERIC))`` 均走此口径；
- 前端 ``Math.round`` / ``toFixed`` = 正数四舍五入；
- Python 内置 ``round(float, n)`` 与 ``Decimal.quantize()`` 默认 **HALF_EVEN（银行家舍入）**——
  唯一异类，在 .5 边界（如 2.675 → 2.67 而非 2.68）与 DB / 前端差 0.01。

本模块提供 ``r2``（金额 2 位）/ ``r4``（数量 4 位）：以 ``Decimal + ROUND_HALF_UP`` 实现
「四舍五入」，与 DB / 前端对齐。

实现要点：
- float 经 ``str()`` 转 Decimal（Python 3 的最短十进制表示），可还原用户输入的 .675 类值，
  规避 ``round(2.675, 2) == 2.67`` 这类 float 二进制误差陷阱；
- ``ROUND_HALF_UP`` 对负数同样 away from zero（-0.005 → -0.01），与 PG / 业务直觉一致；
- **仅用于「金额合成 / 展示 / 写库归一化」**；校验比较类（``number_checks._r``、余量计算等）
  保持 float 容错语义，勿替换。

⚠️ 金额合成务必全程 Decimal（qty、unit_price、tax_rate 在 ORM 上本就是 Decimal）——
   切勿「float 乘法后再 r2」：float 误差可能把精确 .375 变成 .37499999999999998，
   ``str()`` 如实呈现后 HALF_UP 也救不回来。乘法先转 Decimal，最后一步才 r2。
"""
from decimal import Decimal, ROUND_HALF_UP

_QUANT_2 = Decimal("0.01")
_QUANT_4 = Decimal("0.0001")


def _d(x) -> Decimal:
    """任意输入 → Decimal（None/空 → 0，float 经 str 还原最短十进制表示）。"""
    if x is None:
        return Decimal(0)
    if isinstance(x, bool):
        return Decimal(1) if x else Decimal(0)
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def r2(x) -> float:
    """金额四舍五入到 2 位小数（元），HALF_UP，与 PG / 前端一致。"""
    return float(_d(x).quantize(_QUANT_2, rounding=ROUND_HALF_UP))


def r4(x) -> float:
    """数量四舍五入到 4 位小数，HALF_UP，与 PG ``round(CAST(... AS NUMERIC), 4)`` 一致。"""
    return float(_d(x).quantize(_QUANT_4, rounding=ROUND_HALF_UP))
