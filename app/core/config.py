from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True)

    PROJECT_NAME: str = "FlowFast"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"

    # Ces valeurs seront écrasées par le Docker Compose en production
    DATABASE_URL: str = "postgresql+asyncpg://flowfast:secret_password@localhost:5432/flowfast_db"
    REDIS_URL: str = "redis://localhost:6379/0"

    # Active les logs SQL verbeux (CREATE TABLE, requêtes...). À désactiver en production.
    SQL_ECHO: bool = False

    # Clé partagée attendue dans l'en-tête X-API-Key. À surcharger en production.
    API_KEY: str = "dev-secret-key"


settings = Settings()
