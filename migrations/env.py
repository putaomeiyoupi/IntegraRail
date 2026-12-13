"""Alembic 异步运行环境。

设计依据：design-security-hardening-2026-08-08.md §3.8。

- ``target_metadata = models.Base.metadata``：autogenerate 以 ORM 模型为准生成迁移。
- ``sqlalchemy.url`` 在运行时由 ``app.config.settings.database_url`` 注入
  （alembic.ini 中留空，避免明文密钥入库）。
- ``compare_type`` / ``compare_server_default`` 打开：列类型与 server_default 差异
  也会被 autogenerate 捕获，减少「迁移漏约束」类漂移。
"""
import asyncio
import os
import sys

from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

# 项目根加入 sys.path，确保能 import app.*
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings  # noqa: E402
from app import models  # noqa: E402,F401  确保模型已注册到 Base.metadata

config = context.config
# 运行时注入真实连接串（覆盖 alembic.ini 的空 sqlalchemy.url）。
# 外部注入优先（run_migrations 程序化调用时已 set_main_option，指向当前应用连接的库，
# 而非本进程 settings 的库——测试/临时库场景关键）；否则回退 settings.database_url。
if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = models.Base.metadata


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_offline() -> None:
    url = settings.database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
