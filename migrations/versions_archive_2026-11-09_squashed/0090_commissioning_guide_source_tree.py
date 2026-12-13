"""0090 调试资料独立来源树「调试资料」（+ 删除旧「业务附件/调试记录」）

背景（2026-10-23，使用者拍板）
-----------------------------
调试模块新增「上传调试指南（PDF）」功能，上传的文件同步进资料库并自动打来源标签。
使用者明确要求：**不要挂在「业务附件」树下**，单独建一棵树叫「调试资料」，
`调试记录` 与 `调试指南` 两个来源标签都放在这棵树下：

    调试资料（根，exclusive=true）
    ├── 调试记录   commissioning_record
    └── 调试指南   commissioning_guide

理由：调试资料与「物资/到货/签收」类业务单据语义不同，混在同一棵互斥树里既不好找，
也让「业务附件归档」页的措辞名不副实。旧节点「业务附件/调试记录」删除
（用户拍板「迁移删掉」；实测该标签下 **0 个附件**，删除零数据损失）。

本迁移做什么
-----------
1. **幂等建「调试资料」树**：根（exclusive=true）+ 两个子标签（缺失才 INSERT）。
   ⚠️ 建树这件事运行时由 `archive_tags.ensure_source_tree_on_startup`（lifespan）负责，
   此处同步建一遍只是为了让「刚 upgrade 完、尚未起服务」的库也自洽（e2e/脚本直连场景）。
   建法与运行时**逐字一致**：按 (parent_id, name) 查重，名字与
   `archive_tags.SOURCE_LABEL_BY_OWNER` 一致（改动那里请同步这里）。
2. **删除旧节点「业务附件/调试记录」**（含其标签级授权行）：
   - 先清 `user_library_permission`（FK RESTRICT，不清会挡住删标签）；
   - 再清 `attachment_tags`：**有挂载则保守跳过删除**并 NOTICE（宁可留一个空节点，
     也不静默丢文件的标签归属）—— 本次实测 0 挂载，故正常会删掉；
   - 最后删 `library_tags` 行。

幂等性
------
- 建树走 `WHERE NOT EXISTS`：复跑 0 行受影响。
- 删节点按「根名+父名」定位：节点已不存在 ⇒ 各 DELETE 均 0 行，no-op。

downgrade
---------
只把旧节点「业务附件/调试记录」补回来（幂等 INSERT）；**不删**「调试资料」树 ——
树由运行时 ensure 维护，删了下次启动又会重建，且历史挂载可能已指向它。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "7e1c4a9b02d3"  # 0090
down_revision: Union[str, None] = "f8fc16181c11"  # 0089 cr_record_no_per_device
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# ⚠️ 名字与 app/archive_tags.py 的 COMMISSIONING_ROOT_NAME / SOURCE_LABEL_BY_OWNER 一致
_NEW_ROOT = "调试资料"
_NEW_LABELS = ("调试记录", "调试指南")
_LEGACY_ROOT = "业务附件"
_LEGACY_LABEL = "调试记录"


def _legacy_tag_id(conn) -> Union[int, None]:
    """旧节点 id：业务附件根下的「调试记录」（不存在返回 None）。"""
    return conn.execute(
        sa.text(
            """
            SELECT t.id
              FROM library_tags t
              JOIN library_tags p ON p.id = t.parent_id
             WHERE p.parent_id IS NULL
               AND p.name = :root
               AND t.name = :label
            """
        ),
        {"root": _LEGACY_ROOT, "label": _LEGACY_LABEL},
    ).scalar()


def upgrade() -> None:
    conn = op.get_bind()

    # ---- 1) 幂等建「调试资料」树（根 exclusive=true + 两个来源子标签）----
    conn.execute(
        sa.text(
            """
            INSERT INTO library_tags (parent_id, name, exclusive)
            SELECT NULL, CAST(:root AS varchar(80)), true
             WHERE NOT EXISTS (
                   SELECT 1 FROM library_tags WHERE parent_id IS NULL AND name = :root)
            """
        ),
        {"root": _NEW_ROOT},
    )
    for label in _NEW_LABELS:
        conn.execute(
            sa.text(
                """
                INSERT INTO library_tags (parent_id, name, exclusive)
                SELECT r.id, CAST(:label AS varchar(80)), false
                  FROM library_tags r
                 WHERE r.parent_id IS NULL AND r.name = :root
                   AND NOT EXISTS (
                       SELECT 1 FROM library_tags c
                        WHERE c.parent_id = r.id AND c.name = :label)
                """
            ),
            {"root": _NEW_ROOT, "label": label},
        )

    # ---- 2) 删除旧节点「业务附件/调试记录」----
    tag_id = _legacy_tag_id(conn)
    if tag_id is None:
        return  # 已删（或从未建）⇒ no-op

    # 2a) 标签级授权行（FK RESTRICT ⇒ 必须先清；授权随标签一起失效是预期语义）
    conn.execute(
        sa.text("DELETE FROM user_library_permission WHERE tag_id = :tid"),
        {"tid": tag_id},
    )
    # 2b) 文件挂载行：有挂载则**保守跳过**（不静默丢归属），仅 NOTICE
    n_att = conn.execute(
        sa.text("SELECT count(*) FROM attachment_tags WHERE tag_id = :tid"),
        {"tid": tag_id},
    ).scalar()
    if n_att:
        # 保留节点 + NOTICE（alembic 无统一 logger 约定，用会话 NOTICE 留痕，不影响事务）
        conn.execute(
            sa.text(
                "DO $$ BEGIN RAISE NOTICE '0090: 旧标签「业务附件/调试记录」仍有 % 个文件挂载，"
                "已保留该节点未删除；请先在归档管理页改标后再复跑本迁移。', :n; END $$;"
            ),
            {"n": n_att},
        )
        return
    conn.execute(
        sa.text("DELETE FROM attachment_tags WHERE tag_id = :tid"), {"tid": tag_id}
    )
    # 2c) 删节点本身（无子节点：旧节点从未挂过子标签）
    conn.execute(sa.text("DELETE FROM library_tags WHERE id = :tid"), {"tid": tag_id})


def downgrade() -> None:
    """补回旧节点「业务附件/调试记录」（幂等）；调试资料树保留（由运行时 ensure 维护）。"""
    conn = op.get_bind()
    conn.execute(
        sa.text(
            """
            INSERT INTO library_tags (parent_id, name, exclusive)
            SELECT r.id, CAST(:label AS varchar(80)), false
              FROM library_tags r
             WHERE r.parent_id IS NULL AND r.name = :root
               AND NOT EXISTS (
                   SELECT 1 FROM library_tags c
                    WHERE c.parent_id = r.id AND c.name = :label)
            """
        ),
        {"root": _LEGACY_ROOT, "label": _LEGACY_LABEL},
    )
