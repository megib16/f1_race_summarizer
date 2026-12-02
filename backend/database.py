"""Connection configuration only. Run `python migrate.py` before starting services."""
import os

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def database_url():
    url = os.environ.get("DATABASE_URL")
    if not url:
        if os.environ.get("APP_ENV", "development").lower() == "production":
            raise RuntimeError("DATABASE_URL is required in production")
        return f"sqlite:///{os.path.join(BASE_DIR, 'f1_races.db')}"
    return url.replace("postgres://", "postgresql://", 1) if url.startswith("postgres://") else url


def make_engine(url):
    dialect = make_url(url).get_backend_name()
    kwargs = {"pool_pre_ping": True, "pool_timeout": 5}
    if dialect == "postgresql":
        kwargs["connect_args"] = {"connect_timeout": 10}
        if os.environ.get("APP_ENV", "development").lower() == "production":
            mode = make_url(url).query.get("sslmode", "require")
            if mode not in {"require", "verify-ca", "verify-full"}:
                raise ValueError("Production PostgreSQL connections must require TLS")
            kwargs["connect_args"]["sslmode"] = mode
    elif dialect == "sqlite":
        kwargs["connect_args"] = {"timeout": 5}
        # In-memory SQLite uses a singleton pool which has no queue timeout.
        if make_url(url).database in {None, "", ":memory:"}:
            kwargs.pop("pool_timeout")
    engine = create_engine(url, **kwargs)
    if dialect == "postgresql":
        @event.listens_for(engine, "connect")
        def bound_postgres_work(connection, _):
            # SET must survive rollbacks. Apply session defaults outside a transaction.
            previous = connection.autocommit
            connection.autocommit = True
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET statement_timeout = '10s'")
                    cursor.execute("SET lock_timeout = '5s'")
                    cursor.execute("SET idle_in_transaction_session_timeout = '30s'")
            finally:
                connection.autocommit = previous
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
    return engine


engine = make_engine(database_url())
SessionLocal = sessionmaker(bind=engine)
