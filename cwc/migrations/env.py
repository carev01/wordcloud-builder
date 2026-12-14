"""Alembic environment: the URL comes from the caller or from DATABASE_URL."""

from alembic import context

from cwc.config import Settings
from cwc.db import make_engine
from cwc.models import Base

config = context.config
target_metadata = Base.metadata


def database_url() -> str:
    return config.get_main_option("sqlalchemy.url") or Settings.from_env().database_url


def run_migrations_offline() -> None:
    context.configure(url=database_url(), target_metadata=target_metadata, literal_binds=True, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(database_url())
    with engine.connect() as connection:
        if connection.dialect.name == "postgresql":
            # The web pod and the worker both migrate at start-up. One waits for the other here;
            # the lock is released when this connection closes.
            connection.exec_driver_sql("SELECT pg_advisory_lock(7272741)")
            connection.commit()
        # render_as_batch lets later migrations alter tables on SQLite
        context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
