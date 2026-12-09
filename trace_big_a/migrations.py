"""现有 SQLite 数据库的轻量、幂等迁移。

项目没有引入 Alembic。``create_all`` 只会创建新表，不会给已有表补列，
因此启动时先创建新表，再执行这里的增量变更。
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect

from . import db

log = logging.getLogger("trace.migrations")


def ensure_runtime_schema() -> None:
    """补齐旧库缺少的列和索引；重复执行安全。"""
    inspector = inspect(db.engine)
    tables = set(inspector.get_table_names())
    if "stocks" not in tables:
        return

    stock_columns = {column["name"] for column in inspector.get_columns("stocks")}
    with db.engine.begin() as connection:
        if "asset_type" not in stock_columns:
            connection.exec_driver_sql(
                "ALTER TABLE stocks "
                "ADD COLUMN asset_type VARCHAR(16) NOT NULL DEFAULT 'stock'"
            )
            log.info("数据库迁移：stocks.asset_type 已补充")

        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_stocks_asset_type "
            "ON stocks (asset_type)"
        )

