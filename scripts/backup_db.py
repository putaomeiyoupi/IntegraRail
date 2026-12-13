"""逻辑备份当前数据库所有表为 CSV（seed --reset / 上线前的回滚点）。

用法:
    # 连接串取自环境变量 DATABASE_URL（与 app 共用，.env 已被 gitignore，不在此硬编码任何凭据）
    python scripts/backup_db.py
    # 自定义备份目录
    BACKUP_DIR=/path/to/backups python scripts/backup_db.py

说明:
    - 连接串取自环境变量 DATABASE_URL；SQLAlchemy 风格 "postgresql+asyncpg://"
      会自动去掉驱动后缀以适配 asyncpg。仅支持 PostgreSQL。
    - 输出目录默认当前用户主目录下的 ~/sunshinerose_backup，可用 BACKUP_DIR 覆盖。
    - 文件名 "<table>.csv"（含表头）。
    - 该脚本只读导出，不修改数据库。
"""
import asyncpg
import asyncio
import os
import sys

RAW_DSN = os.environ.get("DATABASE_URL", "")
if not RAW_DSN:
    sys.exit("ERROR: 请先设置环境变量 DATABASE_URL（参考 .env）")
if not RAW_DSN.startswith("postgresql"):
    sys.exit(f"ERROR: backup_db 仅支持 PostgreSQL，当前 DATABASE_URL 为: {RAW_DSN}")
DSN = RAW_DSN.replace("+asyncpg", "")

OUT = os.environ.get("BACKUP_DIR", os.path.expanduser("~/sunshinerose_backup"))


async def main():
    os.makedirs(OUT, exist_ok=True)
    conn = await asyncpg.connect(DSN)
    try:
        tabs = [r["table_name"] for r in await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' ORDER BY table_name"
        )]
        for t in tabs:
            path = os.path.join(OUT, t + ".csv")
            with open(path, "wb") as f:
                await conn.copy_from_query(
                    f'SELECT * FROM "{t}"', output=f, format="csv", header=True, null="\\N"
                )
            print("backed up", t)
        print(f"DONE: {len(tabs)} tables -> {OUT}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
