"""0060 清理 supply_items 分类列里的 UI 占位文本（D10 / R-0032）

## 背景：脏值就是「占位符文本本身」被写进了值

2026-09-12 定位到一处**在线数据污染**（见 CHANGELOG「追加㉒」）：新增明细弹窗读的是
``option.text``，而占位项的 ``text`` 就是 ``（未选）`` 这个**真值** ⇒ 提交时把占位文本
当成分类值写进了库：``supply_items.cate1~cate4 = '（未选）'``（``cate5/6`` 是真 ``NULL``）。

真实危害（**不是显示问题**）：
① **判重键**把它当成「有值」⇒ 与真 ``NULL`` 的同一物资**判不出重复**；
② 分类树同步会建出名字就叫「（未选）」的**分类节点**；
③ 导出 Excel 把占位符当分类名带出去。

## 当时的处置，以及本迁移补的是哪一块

2026-09-12 建了**七处归一化防线**（前端提交 / Excel 导入 / API 入参三处 / API 出参 /
导出 / ``matching`` 直读 ORM 的独立泄漏路径 / 前端镜像），真源 = ``app/cate_levels.py``
的 ``CATE_PLACEHOLDERS`` + ``normalize_cate()``。其中「API 出参」这一处让
**存量脏值在出口即变 ``None``** ⇒ 所有消费方拿到的是干净语义。

⚠️ **但那七处防线改的是「出入口」，改不了库里的字节。** dev 库当时的存量是**另行手工清掉的
（一次性 SQL，没有留存成迁移）**，于是留下这个缺口：**任何 2026-09-12 之前写入过明细的库**
（典型：早期通过 Docker 部署的那台）—— 升级镜像时 ``entrypoint.sh`` 会跑
``alembic upgrade head``，却**没有任何迁移会修它** ⇒ 脏字节永久留存；而库内字节仍参与
判重键等**服务端内部逻辑**（防线只在 API 出入口生效）。

本迁移就是补这一环：**把「存量清理」写成幂等迁移 ⇒ 随部署自动跑，不依赖人记得**。
⇒ 这也正是 ``R-0032`` 判据里那句「纯 SQL 幂等 ⇒ 应写成迁移，自动跑不会忘」的落地。

## 判据：让库里的值与 ``normalize_cate()`` 一致

``normalize_cate()`` 的语义 = ``None`` / 纯空白 / **占位文本**，三者一律视为「无分类」。故本迁移把
``cate1..cate6`` 中命中上述三类的值统一置为 ``NULL``。``NULL`` 与「未选」语义等价，
**且这正是 API 这些天一直在对外表达的语义** ⇒ **不改变任何对外行为**，只是让存储追上语义。

⚠️ **本文件里的字面量是「冻结快照」**（与 ``app/cate_levels.py::CATE_PLACEHOLDERS`` /
``MAX_CATE_LEVEL`` 同源，但**刻意不复用**）：迁移必须能在**没有应用代码**的环境里独立重放
（0049 同一取舍）。真源将来新增占位符变体时，**是否也要修存量需另行判断** ——
不要指望本文件自动跟随。

## 幂等与可逆

- **幂等**：只有命中脏值才更新；跑完再跑命中 **0 行** ⇒ 纯 no-op。
  全新空库 / 已清理库 / 已升级过的库，三种状态都安全（可直接 ``upgrade`` 上来）。
- **``downgrade`` 是 no-op**（并注明原因）：占位符文本**已无信息量**，无法也**不应**还原 ——
  还原等于把已知脏值写回库。
- 顺带**报告**（不删）``categories`` 里占位符命名的节点：删业务行不可逆，须单独拍板。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
# ⚠️ id 必须**先查重再取**（2026-09-23 实测踩到）：本仓 id 是手挑的十六进制串，61 个迁移里
#    相近值很多 —— 我第一版用了 ``e5f6a7b8c9d0``，**与 ``0031_library_tags.py`` 完全撞号**
#    ⇒ 立即变成「Cycle is detected in revisions」，且报错列表长得看不出真因。
#    校验方式：`grep -rn "<candidate>" migrations/` 必须为空，且改完 `alembic heads` 仍是**单头**。
revision: str = "c0f1a2b3d4e5"
down_revision: Union[str, None] = "7c1d2e3f4a5b"  # 0059 去掉 app_settings.updated_by 的 FK
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: UI 占位文本（**冻结快照**，见模块 docstring 的说明）
PLACEHOLDERS: tuple = ("（未选）", "(未选)", "未选", "（空）", "(空)")
#: 分类列（容量 6 同样冻结为字面量；真源 ``app/cate_levels.py::CATE_FIELDS``）
CATE_COLS: tuple = ("cate1", "cate2", "cate3", "cate4", "cate5", "cate6")


def _in_list() -> str:
    """占位符的 SQL 字面量列表 —— 常量、无引号字符，故不需要参数化。"""
    return ", ".join("'" + p + "'" for p in PLACEHOLDERS)


def _dirty_cond(col: str) -> str:
    """该列「脏」的判据 —— 与 ``normalize_cate()`` 逐条对齐（占位文本 / 纯空白）。

    ⚠️ 必须**括号包起来**：本表达式会与外层其它列以 ``OR`` 拼接连用。
    ⚠️ ``col`` 为 ``NULL`` 时两条件都是 ``NULL``（不是 true）⇒ 天然不会被选中。
    """
    return f"({col} IN ({_in_list()}) OR btrim({col}) = '')"


def cleanup_placeholder_cates(bind) -> tuple:
    """把 ``supply_items`` 分类列里的脏值置 ``NULL``；返回 ``(处理前脏行数, 处理后脏行数)``。

    ⚠️ **独立成函数**是为了让用例能直接驱动**迁移的真实代码路径**
    （在测试里另抄一份 SQL 就成了「照抄实现自证」，属项目明令禁止的做法）。
    """
    cond = " OR ".join(_dirty_cond(c) for c in CATE_COLS)
    before = bind.execute(sa.text(f"SELECT count(*) FROM supply_items WHERE {cond}")).scalar()
    if not before:
        print("[分类脏值清理] 命中 0 行（全新库 / 已清理库 / 已升过级），纯 no-op")
        return 0, 0

    # 只把**命中的列**置 NULL，干净列原样保留（不做整行覆盖）
    sets = ", ".join(
        f"{c} = CASE WHEN {_dirty_cond(c)} THEN NULL ELSE {c} END" for c in CATE_COLS
    )
    bind.execute(sa.text(f"UPDATE supply_items SET {sets} WHERE {cond}"))
    after = bind.execute(sa.text(f"SELECT count(*) FROM supply_items WHERE {cond}")).scalar()
    print(
        f"[分类脏值清理] supply_items：脏行 {before} → {after}"
        f"（占位文本 / 纯空白 置 NULL；NULL 与「未选」语义等价）"
    )

    n_nodes = bind.execute(
        sa.text(f"SELECT count(*) FROM categories WHERE name IN ({_in_list()})")
    ).scalar()
    if n_nodes:
        print(
            f"[分类脏值清理] ⚠️ categories 里另有 {n_nodes} 个占位符命名的节点。"
            f"本轮**刻意不动**：删业务行不可逆，需单独拍板后手工处理。"
        )
    return before, after


def upgrade() -> None:
    cleanup_placeholder_cates(op.get_bind())


def downgrade() -> None:
    """no-op：数据修复不可逆，且**不应**把已知脏值还原回库（见模块 docstring）。"""
    print("[分类脏值清理] downgrade 为 no-op（占位符文本已无信息量，不还原）")
