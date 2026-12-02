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
