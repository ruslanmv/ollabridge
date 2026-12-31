from __future__ import annotations

from sqlmodel import Session, SQLModel, create_engine

from ollabridge.core.settings import settings


def db_url() -> str:
    if settings.DATABASE_URL:
        return settings.DATABASE_URL
    return f"sqlite:///{settings.DATA_DIR / 'ollabridge.sqlite'}"


engine = create_engine(db_url(), echo=False)

if engine.dialect.name == "sqlite":
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record) -> None:
        # The request log commits once per API call. WAL + synchronous=NORMAL
        # turns that per-commit fsync into an append, without giving up
        # atomicity (a power cut can drop only the newest rows).
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()


def init_db():
    SQLModel.metadata.create_all(engine)


def session() -> Session:
    return Session(engine)
