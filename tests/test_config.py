from app.core.config import Settings


def test_settings_defaults_when_no_env_file():
    settings = Settings(_env_file=None)

    assert settings.PROJECT_NAME == "FlowFast"
    assert settings.API_V1_STR == "/api/v1"
    assert settings.SQL_ECHO is False
    assert settings.DATABASE_URL.startswith("postgresql+asyncpg://")
    assert settings.REDIS_URL.startswith("redis://")


def test_settings_can_be_overridden_by_env(monkeypatch):
    monkeypatch.setenv("PROJECT_NAME", "CustomName")
    monkeypatch.setenv("SQL_ECHO", "true")

    settings = Settings(_env_file=None)

    assert settings.PROJECT_NAME == "CustomName"
    assert settings.SQL_ECHO is True
