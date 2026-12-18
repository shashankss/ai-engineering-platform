"""Migrations apply, roll back, and match the models (SQLite here; PostgreSQL in tests/integration)."""

from __future__ import annotations

from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from alembic import command
from app.persistence.base import Base

BACKEND = Path(__file__).resolve().parents[2]


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def test_upgrade_matches_models_and_downgrades(tmp_path: Path) -> None:
    async_url = f"sqlite+aiosqlite:///{tmp_path.as_posix()}/m.db"
    sync_url = f"sqlite:///{tmp_path.as_posix()}/m.db"
    cfg = alembic_config(async_url)

    command.upgrade(cfg, "head")
    engine = create_engine(sync_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diff == [], f"models and migrations differ: {diff}"
        tables = set(inspect(conn).get_table_names())
        # 0003 swapped enum CHECK constraints: the new values must really be allowed.
        ddl = {
            name: sql
            for name, sql in conn.exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE type='table'")
        }
        assert "'queued'" in ddl["workflow_runs"]
        assert "'changes_requested'" in ddl["approvals"]
        assert "'plan'" in ddl["artifacts"]
        assert "'review'" in ddl["artifacts"]
    assert set(Base.metadata.tables) <= tables

    command.downgrade(cfg, "base")
    with engine.connect() as conn:
        assert set(inspect(conn).get_table_names()) <= {"alembic_version"}
    engine.dispose()
