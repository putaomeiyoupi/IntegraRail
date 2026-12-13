# -*- coding: utf-8 -*-
"""Windows 混合架构 CPU（P/E 核）电源节流退避 —— **纯标准库、零副作用**的单一真源。

为什么单独成模块
----------------
本函数原先只存在于 ``app/ingest/worker.py``（D23 根因修复）。2026-09-22 引入
pytest 并行（xdist）时需要**测试侧**也调用它 —— 若把实现抄一份到 ``tests/``，
就变成"两处实现、改一处另一处失效"（本仓库的既有教训："多份一起错"）。
故抽到这里：**应用侧与测试侧同一份实现**，各自按需调用、各自决定日志措辞。

⚠️ 本模块刻意**不 import 任何应用内的其它模块**（不引 logger / config），
   以便测试进程在 conftest 导入期安全调用 —— 那时不应触发日志系统初始化。

机理与实证（详见 ``docs/INGEST_OCR_SLOW_FORENSICS.md`` §9）
----------------------------------------------------------------
本机 i7-12700KF = 8 性能核 + 4 能效核（20 逻辑处理器）。**无窗口后台进程**的线程会被
Windows Thread Director / EcoQoS 启发式调度到 4 个 E 核 ⇒ 并行度塌缩到 ~3.5 核，
进程内一切计算慢 3–17×（实测：onnxruntime OCR 26MP 图从 ~3.5s 退化到 >30s 超时）。
进程亲和性 / 优先级 / Job / CPU Sets **全部正常** —— 不要往那里查。

``SetProcessInformation(ProcessPowerThrottling, ControlMask=1, StateMask=0)``
显式声明「全速执行」即把线程调度回 P 核。**进程级一次设置覆盖之后创建的全部线程**。

⚠️ 调用时机：要在**起计算线程之前**（worker 侧是在 ``main()`` 最前面；测试侧是
   ``tests/conftest.py`` 的**模块导入期**，早于任何用例与任何 uvicorn 子进程）。
"""
from __future__ import annotations

import sys

#: 状态字常量（调用方按需映射成日志措辞，避免本模块依赖日志设施）
STATUS_SKIP = "skip"      #: 非 Windows：本机制不存在，属正常
STATUS_OK = "ok"          #: 已成功声明「全速执行」
STATUS_FAIL = "fail"      #: 调用失败或抛异常（**不阻断启动**，只降级为警告）


def opt_out_power_throttling() -> tuple[str, str]:
    """显式退出 Windows 电源节流（EcoQoS）。返回 ``(状态, 详情)``。

    状态取值见 :data:`STATUS_SKIP` / :data:`STATUS_OK` / :data:`STATUS_FAIL`；
    ``STATUS_FAIL`` 时详情为失败原因（err=… 或异常文本）。

    ⚠️ **任何失败都不抛异常**：本函数是性能优化，不是功能前置条件 ——
       在 E 核上测试只是慢，不该让启动直接失败。

    Returns:
        ``(状态, 详情)``：``("ok", "")`` / ``("skip", "非 Windows（机制不存在）")``
        / ``("fail", 原因)``。
    """
    if sys.platform != "win32":
        return STATUS_SKIP, "非 Windows（该机制不存在）"
    try:
        import ctypes

        class _PTState(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_ulong),
                ("ControlMask", ctypes.c_ulong),
                ("StateMask", ctypes.c_ulong),
            ]

        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetProcessInformation.restype = ctypes.c_int
        k32.SetProcessInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ]
        # Version=1（⚠️ 必须设 1：设 0 时调用失败且缓冲区全零，极易被误读成"未节流"）；
        # 控制 EXECUTION_SPEED；StateMask=0 = 不限速。
        state = _PTState(1, 1, 0)
        # 4 = ProcessPowerThrottling
        ok = k32.SetProcessInformation(
            k32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state)
        )
        if ok:
            return STATUS_OK, ""
        return STATUS_FAIL, f"err={ctypes.get_last_error()}"
    except Exception as e:  # noqa: BLE001  性能修复失败不阻断
        return STATUS_FAIL, f"{type(e).__name__}: {e}"
