from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def create_schema() -> None:
    from . import models  # noqa: F401

    Base.metadata.create_all(engine)
    # Keep local Compose upgrades compatible with databases created by v0.2.
    with engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE documents "
                "ADD COLUMN IF NOT EXISTS verification_report JSONB "
                "NOT NULL DEFAULT '{}'"
            )
        )


def get_session() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session
