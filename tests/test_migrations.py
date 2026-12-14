from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from cwc.db import make_engine, upgrade_to_head
from cwc.models import Base


def test_migrations_build_exactly_the_model_schema(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.sqlite3'}"
    upgrade_to_head(url)
    engine = make_engine(url)
    tables = set(inspect(engine).get_table_names())
    assert {"vendors", "runs", "urls", "fetch_jobs", "documents", "analyses", "term_counts", "stopwords", "synonyms"} <= tables
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
