"""OFL 开放授权中文字体的**唯一解析入口**（所有「用 PIL 渲染中文」的脚本共用）。

## 为什么必须用 OFL 字体，而不是 Windows 自带字体

原先各脚本直接从 `C:/Windows/Fonts/` 取 `msyh.ttc`（微软雅黑）/ `simhei.ttf`（黑体）/
`simsun.ttc`（宋体）—— 这些都是**商业授权**字体（Windows 系统附带的许可只覆盖在本机
Windows 上使用）。而本项目会把这些字体的**渲染产物**分发出去：

  · `frontend/samples/*.png`（模板编辑页的「示例底图」）**随应用分发**（走 `/ui/samples/`）；
  · 造数脚本生成的「旧扫描件样张」会被**上传进资料库**，随之进入归档与备份。

字体许可是否延伸到位图输出，法律上存在分歧；但对一个以 **AGPL-3.0** 发布的项目来说，
**换掉成本极低、争议成本很高**，故一律改用自由许可的 **Noto Sans SC / Noto Serif SC**
（Google Noto，OFL-1.1）/ 思源黑体（Source Han，OFL-1.1）/ 文泉驿（GPLv2 + font exception）。

> 注：仓库**不分发字体文件本身**（NotoSansSC-VF.ttf 有 17.7 MB，不入库），只用它渲染位图。

## 🔴 跨发行版：按**文件名模式**搜索，不依赖具体包名/子目录

各发行版把 Noto CJK 装在不同位置，**包名与子目录名都不统一**（实测沿用发行版约定）：

| 发行版 | 包 | 落盘位置（同一文件的不同路径） |
|---|---|---|
| Debian / Ubuntu | `fonts-noto-cjk` | `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc` |
| Fedora / RHEL | `google-noto-sans-cjk-fonts` | `/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc` |
| Arch | `noto-fonts-cjk` | `/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc` |
| openSUSE | `noto-sans-sc-fonts` | `/usr/share/fonts/truetype/NotoSansSC-Regular.otf` |
| Alpine | `font-noto-cjk` | `/usr/share/fonts/noto/NotoSansCJK-Regular.ttc` |
| 通用兜底 | `fonts-wqy-zenhei` | `/usr/share/fonts/**/wqy-zenhei.ttc` |

⇒ 故本模块**递归扫描** `SEARCH_DIRS`（Linux 只需 `/usr/share/fonts` 一层即可覆盖上表全部
发行版），按 `*_PATTERNS` 的**文件名模式**匹配，**不写死任何子目录**。若发行版把字体装在
别处，用环境变量 `SSR_FONT_DIRS` 追加目录即可。最后还有 `fc-list :lang=zh` 兜底。

## 🔴 TTC 的 face 陷阱：`NotoSansCJK-Regular.ttc` 的第 0 个 face 是 **JP**

TTC（TrueType Collection）把 SC/TC/JP/KR 四种字形的字体打进一个文件，**face 0 通常是
日文**。直接 `ImageFont.truetype(path, size)` 会拿到 **JP** ⇒ 简体中文能显示，但**字形是
日本写法**（如「直」「角」「骨」等差异字），属"看着能跑、其实不对"的隐性错误。
故本模块对 `.ttc` **逐个 face 试读 `getname()`，优先挑 family 里带 `SC` / `Simplified` /
`Hans` 的那个**（挑不到才退回 face 0 并保持可用）。

## 🔴 可变字体的坑：默认字重是 Thin

`NotoSansSC-VF.ttf` / `NotoSerifSC-VF.ttf` 是**可变字体**，PIL 打开后默认落在 **`Thin`（极细）**：

    ImageFont.truetype(path, 52).getname()        # ('Noto Sans SC', 'Thin')  ← 不是 Regular！

直接画字会得到明显「发虚」的笔画（实测 Pillow 12.3.0）。故**一律经
`open_font(size, weight=...)`**，内部用 `set_variation_by_name()` 显式选字重
（非 VF 字体上该调用会抛异常，已捕获忽略 —— 那些字体本身就是单一字重）。

用法：

    from ofl_fonts import open_font
    draw.text((x, y), '供货下单', font=open_font(72, weight='Bold'), fill=INK)

自检（打印命中路径 / 目录 / 字重是否生效）：

    python scripts/ofl_fonts.py            # 含跨发行版搜索说明
    python scripts/ofl_fonts.py --list     # 列出所有命中的候选文件
"""
from __future__ import annotations

import fnmatch
import functools
import os
import shutil
import subprocess
import sys

try:
    from PIL import ImageFont
except ImportError:  # pragma: no cover - PIL 是 requirements 依赖
    ImageFont = None  # type: ignore[assignment]

# ------------------------------------------------------------------ 搜索目录
#: 递归扫描这些目录（顺序即优先级）。**故意只写到 `/usr/share/fonts` 这一层**：
#: 各发行版把 Noto CJK 放在其下的不同子目录，递归即可全覆盖（见模块 docstring 的表）。
SEARCH_DIRS: tuple[str, ...] = (
    "/usr/share/fonts",                        # Debian/Ubuntu/Fedora/openSUSE/Arch/Alpine
    "/usr/local/share/fonts",                  # 手工/容器内安装
    "/System/Library/Fonts",                   # macOS
    "/Library/Fonts",
    "C:/Windows/Fonts",                        # Windows（若装了 Noto）
    # 用户级安装（fontconfig 标准位置）。用 os.path.join 而非写死 "/"：Windows 上
    # 拼出 `C:\Users\x\.local\share\fonts`，避免出现 「C:\Users\x/.local/...」这种混用。
    os.path.join(os.path.expanduser("~"), ".local", "share", "fonts"),
    os.path.join(os.path.expanduser("~"), ".fonts"),
)

#: 文件名模式（**顺序即优先级**）。只列自由许可家族：
#:   Noto Sans/Serif CJK·SC·Hans（OFL-1.1）· Source Han（OFL-1.1）· 文泉驿（GPLv2+FE）
SANS_PATTERNS: tuple[str, ...] = (
    "NotoSansCJK*", "NotoSansSC*", "NotoSansHans*", "NotoSans*SC*",
    "SourceHanSans*", "NotoSansCJKsc*",
    "wqy-zenhei*", "wqy-microhei*",
)
SERIF_PATTERNS: tuple[str, ...] = (
    "NotoSerifCJK*", "NotoSerifSC*", "NotoSerifHans*", "NotoSerif*SC*",
    "SourceHanSerif*",
)

#: 明确**拒绝**的商业字体（即便被搜到/被 fc-list 报出来也不许用）。
#: ⚠️ 本正则同时是「不许写回代码」的黑名单，门禁守卫 tests/api/test_font_license_contract.py
#:    用同一份字符集扫 scripts/ 与 frontend/。
#: ⚠️ **不要裸写 `times`** —— 它会命中 `timestamp` / `timestamptz`（本仓大量出现）造成误报；
#:    要拦 Times New Roman 就写全（实测踩过：守卫首版把 `timestamptz` 报成商业字体）。
DENY_RE = (r"msyh|simhei|simsun|simkai|simfang|STFANGSO|STKAITI|STSONG|STXIHEI|"
           r"mingliub|LHANDW|arial|consola|times\s*new\s*roman")
_DENY = None  # 延迟编译（见 _deny）

#: 环境变量：直接指定字体文件（最高优先级）
ENV_SANS = "SSR_FONT_SANS"
ENV_SERIF = "SSR_FONT_SERIF"
#: 环境变量：追加搜索目录（`os.pathsep` 分隔）
ENV_DIRS = "SSR_FONT_DIRS"

#: TTC 里「简体中文 face」的**词级**识别标记（判据见 `is_sc_family`，已抽成纯函数便于单测）
_SC_WORD_HINTS = ("simplified", "hans")
_SC_TOKENS = ("sc", "cn")


def is_sc_family(name: str) -> bool:
    """family 名是否属于**简体中文**字形（TTC 挑 face 的判据）。

    ⚠️ **不能**简单 `"sc" in name.lower()` —— 那样 `Source Han Sans` 之类会被误判；
    也不能只看 `.ttc` 的第 0 个 face（`NotoSansCJK-Regular.ttc` 的 face 0 通常是**日文**，
    用它渲染简体中文会得到日文字形：能显示、但字形错，属"看着能跑其实不对"）。
    """
    n = " ".join(str(name).strip().lower().replace("-", " ").replace("_", " ")
                 .replace("/", " ").split())
    if any(h in n for h in _SC_WORD_HINTS):
        return True
    tokens = n.split()
    return any(t in _SC_TOKENS for t in tokens) or n.endswith("sc")

#: 字重名 → 可变字体轴值（OpenType `wght`）
_WEIGHT_AXES = {"Thin": 100, "Light": 300, "DemiLight": 350, "Regular": 400,
                "Medium": 500, "SemiBold": 600, "Bold": 700, "Black": 900}

_FONT_EXT = (".ttf", ".ttc", ".otf", ".otc")


class FontUnavailable(RuntimeError):
    """找不到可用的自由许可字体（**不要**静默退回商业字体或位图默认字体）。"""


def _deny():
    global _DENY
    if _DENY is None:
        import re
        _DENY = re.compile(DENY_RE, re.I)
    return _DENY


def search_dirs() -> tuple[str, ...]:
    extra = [p for p in os.environ.get(ENV_DIRS, "").split(os.pathsep) if p.strip()]
    return tuple(extra) + SEARCH_DIRS


def patterns(kind: str = "sans") -> tuple[str, ...]:
    return SANS_PATTERNS if kind == "sans" else SERIF_PATTERNS


@functools.lru_cache(maxsize=4)
def _scan() -> tuple[tuple[str, str], ...]:
    """扫描一次全部搜索目录（带缓存）：返回 `(小写文件名, 绝对路径)` 元组。

    ⚠️ 只走一层 `os.walk`（字体目录最深 ~4 层），跳过隐藏目录；
    ⚠️ 过滤掉商业字体（`DENY_RE`）—— 从源头杜绝「本机装了 msyh 就被误用」。
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for d in search_dirs():
        if not os.path.isdir(d):
            continue
        for root, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            if root.count(os.sep) - d.count(os.sep) > 4:
                dirs[:] = []
                continue
            for fn in files:
                if not fn.lower().endswith(_FONT_EXT) or _deny().search(fn):
                    continue
                p = os.path.join(root, fn)
                if p in seen:
                    continue
                seen.add(p)
                out.append((fn.lower(), p))
    return tuple(out)


def found(kind: str = "sans") -> list[str]:
    """按模式优先级返回命中的字体文件（供自检/测试；不含商业字体）。

    ⚠️ 去重必须**跨模式**做：同一个文件常被多个模式命中（如 `NotoSansSC-VF.ttf`
    同时匹配 `NotoSansSC*` 与 `NotoSans*SC*`），只按模式内去重会在列表里重复出现。
    """
    scan = _scan()
    out: list[str] = []
    seen: set[str] = set()
    for pat in patterns(kind):
        for fn, p in scan:
            if p in seen or not fnmatch.fnmatch(fn, pat.lower()):
                continue
            seen.add(p)
            out.append(p)
    return out


def _from_fontconfig() -> str | None:
    """`fc-list` 兜底：发行版把字体装在非标准目录时仍能找到（无该命令则跳过）。"""
    exe = shutil.which("fc-list")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, ":lang=zh", "-f", "%{file}\\n"],
                           capture_output=True, text=True, timeout=10, check=False)
    except Exception:  # noqa: BLE001 - 命令存在但不可用
        return None
    for line in r.stdout.splitlines():
        p = line.strip()
        if p and os.path.isfile(p) and not _deny().search(os.path.basename(p)):
            return p
    return None


def resolve(kind: str = "sans") -> str | None:
    """返回可用的字体文件路径；找不到返回 None（不抛异常，供探测/自检用）。

    顺序：① `SSR_FONT_SANS` 环境变量（指定了但不存在 ⇒ 直接报错，不静默换别的）
          ② 按模式在 `search_dirs()` 里搜到的第一个
          ③ `fc-list :lang=zh` 的第一个命中
    """
    env = os.environ.get(ENV_SANS if kind == "sans" else ENV_SERIF, "").strip()
    if env:
        if os.path.isfile(env):
            return env
        raise FontUnavailable(
            f"{ENV_SANS if kind == 'sans' else ENV_SERIF} 指向的文件不存在：{env}")
    hits = found(kind)
    if hits:
        return hits[0]
    return _from_fontconfig()


def apply_weight(font, weight: str) -> bool:
    """把可变字体实例设为指定字重。返回是否成功（非 VF 字体会失败 ⇒ False，属正常）。"""
    name = {"Semibold": "SemiBold", "Normal": "Regular"}.get(weight, weight)
    for attempt in (lambda: font.set_variation_by_name(name),
                    lambda: font.set_variation_by_axes([_WEIGHT_AXES.get(name, 400)])):
        try:
            attempt()
            return True
        except Exception:  # noqa: BLE001 - 非 VF 字体 / FreeType 不支持
            continue
    return False


def _open_face(path: str, size: int):
    """打开字体文件；对 `.ttc`/`.otc` 挑**简体中文 face**（face 0 常是日文，见模块 docstring）。"""
    if not path.lower().endswith((".ttc", ".otc")):
        return ImageFont.truetype(path, size)
    fallback = None
    for idx in range(12):
        try:
            f = ImageFont.truetype(path, size, index=idx)
        except Exception:  # noqa: BLE001 - 越界/非法 index
            break
        if fallback is None:
            fallback = f
        family, _style = f.getname()
        if is_sc_family(family):
            return f
    return fallback if fallback is not None else ImageFont.truetype(path, size)


def open_font(size: int, *, weight: str = "Regular", kind: str = "sans",
              fallback_default: bool = False):
    """打开一个指定字号与字重的自由许可字体。

    :param weight: `Thin` / `Light` / `Regular` / `Medium` / `Bold`（VF 字体上生效）
    :param fallback_default: True 时在完全找不到字体的情况下退回 `load_default(size)`
        （仅用于**测试造图**这类「必须能跑完」的场景；生成产物/生产脚本保持 False，
        让缺字体变成**显式失败**）
    """
    if ImageFont is None:  # pragma: no cover
        raise FontUnavailable("Pillow 未安装（requirements.txt 的 pillow）")
    path = resolve(kind)
    if path is None:
        if fallback_default:
            # Pillow ≥ 10.1 的 `load_default(size)` 支持指定字号；老版本只有固定 ~11px
            # 位图字体（画在大图上字会小到 OCR 认不出，见 tests/test_ingest_extract.py）。
            try:
                return ImageFont.load_default(size)
            except TypeError:  # pragma: no cover - 老版本 Pillow
                return ImageFont.load_default()
        raise FontUnavailable(
            "找不到可用的自由许可中文字体。\n"
            "  Debian/Ubuntu: apt-get install -y fonts-noto-cjk\n"
            "  Fedora/RHEL:   dnf install -y google-noto-sans-cjk-fonts\n"
            "  Arch:          pacman -S noto-fonts-cjk\n"
            "  Alpine:        apk add font-noto-cjk\n"
            f"  或用环境变量 {ENV_SANS} 指定字体文件、{ENV_DIRS} 追加搜索目录。\n"
            f"  已搜索目录：\n    " + "\n    ".join(search_dirs()) +
            f"\n  已尝试文件名模式：{patterns(kind)}"
        )
    font = _open_face(path, size)
    apply_weight(font, weight)
    return font


def describe(kind: str = "sans") -> str:
    """一行说明实际选中的字体（供脚本打印，便于取证/排查）。"""
    env = os.environ.get(ENV_SANS if kind == "sans" else ENV_SERIF, "").strip()
    try:
        path = resolve(kind)
    except FontUnavailable as exc:
        return f"{kind}: 不可用（{exc}）"
    if path is None:
        return f"{kind}: 未找到（搜索 {len(search_dirs())} 个目录 / {len(patterns(kind))} 个模式）"
    src = "env" if (env and path == env) else "search"
    detail = ""
    if ImageFont is not None:
        try:
            probe = _open_face(path, 24)
            # ⚠️ 必须先设字重：VF 字体不设则落在 `Thin`，getname() 会显示成
            #    「Noto Sans SC/Thin」 —— 与实际渲染用的 Regular 不符，会误导排查。
            apply_weight(probe, "Regular")
            detail = " | " + "/".join(probe.getname())
        except Exception:  # noqa: BLE001
            detail = ""
    return f"{kind}: {path} [{src}]{detail}"


def main() -> int:
    ap_list = "--list" in sys.argv[1:]
    print("[搜索目录] " + os.pathsep.join(search_dirs()))
    print("[文件名模式] sans=" + ",".join(SANS_PATTERNS))
    print("             serif=" + ",".join(SERIF_PATTERNS))
    print("[命中] " + describe("sans"))
    print("[命中] " + describe("serif"))
    if ap_list:
        for kind in ("sans", "serif"):
            hits = found(kind)
            print(f"  {kind}: {len(hits)} 个候选")
            for h in hits[:20]:
                print("    " + h)
        scan = _scan()
        print(f"  （扫描到 {len(scan)} 个字体文件，已排除商业字体）")
    if resolve("sans") is None:
        print("❌ 没找到可用中文字体 —— 按上面的提示装包，或设 SSR_FONT_SANS / SSR_FONT_DIRS")
        return 1
    for w in ("Regular", "Bold"):
        f = open_font(28, weight=w)
        print(f"  weight={w:8s} -> getname()={f.getname()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
