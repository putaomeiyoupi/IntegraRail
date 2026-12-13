#!/usr/bin/env python3
"""一次性迁移脚本：将 materials 表的旧 photo_url / doc_url 登记进通用 Attachment 表。

背景：物资库原先用 material.photo_url / doc_url 两个单值字段各存一个附件，现统一收敛到
通用 Attachment 表（owner_type='material'），以支持多文件 + 多类型，并为未来项目资料库预留。

行为：
- 扫描 photo_url / doc_url 非空的物资；
- 将物理文件从 uploads/materials/{fn} 移动到 uploads/attachments/material/{id}/{uuid}{ext}（分层目录）；
- 在 attachments 表登记（owner_type='material', category=photo/doc）；
- 清空 material 的 photo_url / doc_url（已不再使用）；
- 幂等：若 attachments 已存在该 (material, category) 记录，跳过登记（仅确保旧字段清空）；可重复运行。

运行（项目根目录，venv 激活）：
    python scripts/migrate_material_attachments.py
"""
import asyncio
import os
import sys
import uuid

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PROJECT_ROOT)

from sqlalchemy import select  # noqa: E402

from app.config import UPLOAD_DIR  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import models  # noqa: E402

UPLOAD_ROOT = UPLOAD_DIR  # 与运行中的 app 共用上传根目录（可被 UPLOAD_ROOT 环境变量覆盖）


async def main():
    async with SessionLocal() as db:
        mats = (
            await db.execute(
                select(models.Material).where(
                    (models.Material.photo_url.is_not(None))
                    | (models.Material.doc_url.is_not(None))
                )
            )
        ).scalars().all()
        if not mats:
            print("[migrate] 没有需要迁移的旧附件（photo_url/doc_url 均为空）。")
            return

        migrated = 0
        skipped = 0
        for m in mats:
            for category, url in (("photo", m.photo_url), ("doc", m.doc_url)):
                if not url:
                    continue
                # 幂等：已登记则跳过（仅确保旧字段清空）
                existing = (
                    await db.execute(
                        select(models.Attachment).where(
                            models.Attachment.owner_type == "material",
                            models.Attachment.owner_id == m.id,
                            models.Attachment.category == category,
                        )
                    )
                ).scalars().first()
                if existing:
                    print(f"[migrate] material#{m.id} {category}: 已存在记录，跳过登记")
                    skipped += 1
                    setattr(m, f"{category}_url", None)
                    continue

                fn = url.rsplit("/", 1)[-1]
                src = os.path.join(UPLOAD_ROOT, "materials", fn)
                if not os.path.isfile(src):
                    print(f"[migrate] material#{m.id} {category}: 物理文件缺失 {src}，仅清空无效 url")
                    setattr(m, f"{category}_url", None)
                    continue

                ext = os.path.splitext(fn)[1].lower()
                new_key = os.path.join(
                    "attachments", "material", str(m.id), f"{uuid.uuid4().hex}{ext}"
                ).replace("\\", "/")
                dst = os.path.join(UPLOAD_ROOT, *new_key.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.replace(src, dst)

                att = models.Attachment(
                    owner_type="material",
                    owner_id=m.id,
                    category=category,
                    storage_key=new_key,
                    original_name=fn,
                    mime_type=None,
                    size=os.path.getsize(dst),
                )
                db.add(att)
                setattr(m, f"{category}_url", None)
                migrated += 1
                print(f"[migrate] material#{m.id} {category}: {fn} -> {new_key}")
        await db.commit()
        print(f"[migrate] 完成：登记 {migrated} 条，跳过 {skipped} 条；旧字段已清空。")


if __name__ == "__main__":
    asyncio.run(main())
