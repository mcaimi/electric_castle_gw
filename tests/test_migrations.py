from electric_castle_gw.db import migrate


async def test_upgrade_empty_database_reaches_head(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/m.db"
    assert await migrate.current_revision(url) is None
    migrate.upgrade(url)
    assert await migrate.current_revision(url) == migrate.head_revision()


def test_models_match_migrations(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path}/m.db"
    migrate.upgrade(url)
    migrate.check(url)  # raises if the ORM models drifted from the migrations


async def test_startup_refuses_outdated_schema_without_auto_migrate(settings):
    import pytest

    from electric_castle_gw.config import DatabaseSettings
    from electric_castle_gw.runtime import Runtime, SchemaOutdatedError

    rt = Runtime(settings.model_copy(update={"database": DatabaseSettings(auto_migrate=False)}))
    with pytest.raises(SchemaOutdatedError, match="db upgrade"):
        await rt.prepare_database()
    await rt.engine.dispose()


def test_usage_cost_backfilled_from_current_prices(tmp_path):
    import sqlite3

    url = f"sqlite+aiosqlite:///{tmp_path}/m.db"
    migrate.upgrade(url, "0001")
    db = sqlite3.connect(tmp_path / "m.db")
    db.executescript(
        """
        INSERT INTO backends (id, name, kind, base_url, enabled, created_at)
            VALUES (1, 'b', 'openai_compat', 'http://up/v1', 1, '2026-01-01');
        INSERT INTO models (id, public_name, backend_id, upstream_name,
                            input_price_per_mtok, output_price_per_mtok, enabled, created_at)
            VALUES (1, 'priced', 1, 'p', 2.0, NULL, 1, '2026-01-01'),
                   (2, 'free', 1, 'f', NULL, NULL, 1, '2026-01-01');
        INSERT INTO api_keys (id, name, prefix, key_hash, enabled, allow_all_models, created_at)
            VALUES (1, 'k', 'ecg_x', 'h', 1, 0, '2026-01-01');
        """
    )
    for rid, model_id in (("r1", 1), ("r2", 2), ("r3", None)):
        db.execute(
            "INSERT INTO usage_records (api_key_id, model_id, model_name, response_id,"
            " input_tokens, output_tokens, cached_tokens, estimated, tool_calls,"
            " upstream_calls, latency_ms, status, created_at)"
            " VALUES (1, ?, 'm', ?, 500000, 300000, 0, 0, 0, 1, 1, 'completed', '2026-01-01')",
            (model_id, rid),
        )
    db.commit()
    db.close()

    migrate.upgrade(url)
    db = sqlite3.connect(tmp_path / "m.db")
    costs = dict(db.execute("SELECT response_id, cost FROM usage_records").fetchall())
    db.close()
    assert costs == {"r1": 1.0, "r2": None, "r3": None}
