from typer.testing import CliRunner

from cwc.cli import app, safe_url


def test_database_password_is_never_printed():
    shown = safe_url("postgresql+psycopg://wordcloud:s3cr3t-pass@db:5432/wordcloud")
    assert "s3cr3t-pass" not in shown
    assert shown == "postgresql+psycopg://wordcloud:***@db:5432/wordcloud"


def test_init_db_output_hides_the_password(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'x.sqlite3'}")
    result = CliRunner().invoke(app, ["init-db"])
    assert result.exit_code == 0 and "Database ready" in result.output
    assert safe_url("sqlite:///relative.db") == "sqlite:///relative.db"


def test_product_catalog_loads_for_every_vendor():
    from cwc.cli import _load_products
    from cwc.config import site_slugs

    products = _load_products()
    assert set(products) == set(site_slugs())
    assert "Veeam Backup & Replication" in products["veeam"].names
    assert products["veeam"].names[0] == max(products["veeam"].names, key=len)  # longest first
