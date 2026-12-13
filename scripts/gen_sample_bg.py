"""重新生成 `frontend/samples/*.png`（模板编辑页的「示例底图」）。

## 为什么要重做

这两张 PNG 会**随应用分发**（`frontend/samples/` ⇒ `/ui/samples/`，模板编辑页
「示例·竖版 / 示例·横版」按钮点击后 fetch 它们当底图）。它们原先是**用微软雅黑
渲染**的位图（`print.js` 旧注释自述「PIL 生成…微软雅黑+规整边框」）—— 商业授权字体
的渲染产物随 AGPL 项目分发，属发布前的许可隐患。本脚本改用 **OFL-1.1** 的
Noto Sans SC（见 `scripts/ofl_fonts.py`）。

## 为什么脚本要入库（原脚本已丢的教训）

生成这两张图的脚本原先不在仓库里 ⇒ 想改配色/字号时**无从下手**（只能凭截图重画）。
故本次把生成器连同版式参数一起入库：以后要调样式，改常量重跑即可，
且「字体是什么、许可是什么」有据可查。

## 版式来源

尺寸 / 配色 / 网格线位置**按原图逐项测量**得到（2026-09-25，见 CHANGELOG），
保证「除字体外与旧图等价」：

  竖版 1240×1754 · 横版 1754×1240
  调色板（Tailwind slate）：底 `#ffffff` · 填充 `#f1f5f9` · 线 `#94a3b8`
                           标题 `#334155` · 正文 `#475569` · 浅标 `#64748b`

用法：
    python scripts/gen_sample_bg.py            # 写入 frontend/samples/
    python scripts/gen_sample_bg.py --check    # 只测量并打印（不写文件）
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ofl_fonts import describe, open_font  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent.parent / "frontend" / "samples"

# ------------------------------------------------------------------ 调色板
WHITE = (255, 255, 255)
FILL = (241, 245, 249)     # #f1f5f9 表头 / 标签列底色
LINE = (148, 163, 184)     # #94a3b8 网格线
INK = (51, 65, 85)         # #334155 标题
BODY = (71, 85, 105)       # #475569 正文
MUTED = (100, 116, 139)    # #64748b 次要（「二维码」小字）

LW = 2                     # 网格线宽（实测原图 2px）

# ------------------------------------------------------ 竖版（供货下单）参数
P_W, P_H = 1240, 1754
P_COLS = (90, 410, 1149)                       # 左边界 / 标签列右 / 右边界
P_ROWS = (250, 326, 404, 482, 560, 638, 716, 794, 872, 950, 1028, 1106, 1256)
P_LABELS = ("单号", "合同号", "客户/甲方", "物资编码", "设备名称", "品牌",
            "规格", "数量", "下单日期", "收货方", "收货地址", "备注")
P_TITLE = "供货下单"
P_QR = (1020, 70, 1140, 190)                   # 二维码占位框 bbox

# ------------------------------------------------ 横版（供货移交单）参数
L_W, L_H = 1754, 1240
L_COLS = (80, 230, 570, 720, 970, 1080, 1279)
L_ROWS = (210, 288, 368, 448, 528, 608)        # 表头 + 4 个空行
L_HEAD = ("物资编码", "设备名称", "品牌", "规格", "数量", "序列号")
L_SUB_COLS = (80, 320, 718)                    # 下方 4 行的框
L_SUB_ROWS = (640, 718, 798, 888, 978)
L_SUB_LABELS = ("移交日期", "从", "到", "经手人")
L_TITLE = "供货移交单"
L_QR = (1554, 58, 1666, 170)

# 字号（由原图墨迹包围盒反推：汉字宽 ≈ 字号）
FS_TITLE_P = 72
FS_TITLE_L = 57
FS_LABEL = 28
FS_HEAD = 26
FS_SUB = 30
FS_QR = 22


def _grid(d: ImageDraw.ImageDraw, cols: tuple[int, ...], rows: tuple[int, ...]) -> None:
    """画网格线（cols 为竖线 x、rows 为横线 y）。"""
    for x in cols:
        d.rectangle([x, rows[0], x + LW - 1, rows[-1]], fill=LINE)
    for y in rows:
        d.rectangle([cols[0], y, cols[-1] + LW - 1, y + LW - 1], fill=LINE)


def _cell_fill(d: ImageDraw.ImageDraw, x0: int, x1: int, y0: int, y1: int) -> None:
    d.rectangle([x0 + LW, y0 + LW, x1 - 1, y1 - LW], fill=FILL)


def _qr(d: ImageDraw.ImageDraw, box: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    d.rectangle([x0, y0, x1, y1], outline=LINE, width=2)
    d.text(((x0 + x1) // 2, (y0 + y1) // 2), "二维码",
           font=open_font(FS_QR), fill=MUTED, anchor="mm")


def _contract_no_line(d: ImageDraw.ImageDraw, cx: int, y: int, fs: int = FS_SUB) -> None:
    """「合同号：＿ ＿ ＿ ＿ ＿ ＿」——原图为 6 段下划线占位。"""
    f = open_font(fs)
    text = "合同号："
    w = d.textlength(text, font=f)
    blanks = "_ " * 6
    total = w + d.textlength(blanks.rstrip(), font=f)
    x = cx - total / 2
    d.text((x, y), text, font=f, fill=BODY, anchor="lm")
    d.text((x + w, y), blanks.rstrip(), font=f, fill=BODY, anchor="lm")


def build_portrait() -> Image.Image:
    im = Image.new("RGB", (P_W, P_H), WHITE)
    d = ImageDraw.Draw(im)

    d.text((P_W // 2, 107), P_TITLE, font=open_font(FS_TITLE_P, weight="Bold"),
           fill=INK, anchor="mm")
    _contract_no_line(d, P_W // 2, 165)
    _qr(d, P_QR)

    # 标签列底色 + 网格
    for i in range(len(P_ROWS) - 1):
        _cell_fill(d, P_COLS[0], P_COLS[1], P_ROWS[i], P_ROWS[i + 1])
    _grid(d, P_COLS, P_ROWS)

    f = open_font(FS_LABEL)
    for i, label in enumerate(P_LABELS):
        yc = (P_ROWS[i] + P_ROWS[i + 1]) // 2
        d.text((P_COLS[0] + 22, yc), label, font=f, fill=BODY, anchor="lm")
    return im


def build_landscape() -> Image.Image:
    im = Image.new("RGB", (L_W, L_H), WHITE)
    d = ImageDraw.Draw(im)

    d.text((L_W // 2, 92), L_TITLE, font=open_font(FS_TITLE_L, weight="Bold"),
           fill=INK, anchor="mm")
    _contract_no_line(d, L_W // 2, 169)
    _qr(d, L_QR)

    # 表头底色（整行）
    _cell_fill(d, L_COLS[0], L_COLS[-1], L_ROWS[0], L_ROWS[1])
    # 下方 4 行的标签列底色
    for i in range(len(L_SUB_ROWS) - 1):
        _cell_fill(d, L_SUB_COLS[0], L_SUB_COLS[1], L_SUB_ROWS[i], L_SUB_ROWS[i + 1])

    _grid(d, L_COLS, L_ROWS)
    _grid(d, L_SUB_COLS, L_SUB_ROWS)

    fh = open_font(FS_HEAD, weight="Medium")
    for i, label in enumerate(L_HEAD):
        xc = (L_COLS[i] + L_COLS[i + 1]) // 2
        yc = (L_ROWS[0] + L_ROWS[1]) // 2
        d.text((xc, yc), label, font=fh, fill=BODY, anchor="mm")
    fs = open_font(FS_SUB)
    for i, label in enumerate(L_SUB_LABELS):
        yc = (L_SUB_ROWS[i] + L_SUB_ROWS[i + 1]) // 2
        d.text((L_SUB_COLS[0] + 22, yc), label, font=fs, fill=BODY, anchor="lm")
    return im


def _report(name: str, im: Image.Image) -> None:
    buf = im.tobytes()
    print(f"  {name}: {im.size[0]}x{im.size[1]} {im.mode} "
          f"sha256={hashlib.sha256(buf).hexdigest()[:16]} "
          f"({len(buf) / 1024:.0f} KiB 原始像素)")


def main() -> int:
    ap = argparse.ArgumentParser(description="生成示例底图（OFL 字体版）")
    ap.add_argument("--check", action="store_true", help="只构建并打印，不写文件")
    args = ap.parse_args()

    print("[字体] " + describe("sans"))
    targets = (("supply-order-portrait.png", build_portrait()),
               ("transfer-landscape.png", build_landscape()))
    for name, im in targets:
        _report(name, im)
        if not args.check:
            path = OUT_DIR / name
            path.parent.mkdir(parents=True, exist_ok=True)
            im.save(path, format="PNG", optimize=True)
            print(f"    已写入 {path.relative_to(OUT_DIR.parent.parent)} "
                  f"({path.stat().st_size / 1024:.1f} KiB)")
    if args.check:
        print("[check] 未写文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
