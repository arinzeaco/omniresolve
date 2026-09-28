"""Application settings.

Values can be overridden with environment variables or a .env file
in the project root. Example:

    DATABASE_URL=sqlite:///./sql_app.db
    SECRET_KEY=use-a-long-random-string
    FIRST_SUPERUSER=admin@example.com
    FIRST_SUPERUSER_PASSWORD=changethis
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "FastAPI Learning API"
    database_url: str = "sqlite:///./sql_app.db"
    secret_key: str = "change-this-dev-secret-use-32-bytes"  # used to sign JWTs
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    api_key: str = "dev-api-key-change-me"  # X-API-Key for admin user routes
    first_superuser: str = Field(
        default="admin@example.com",
        validation_alias=AliasChoices(
            "FIRST_SUPERUSER",
            "FIRST_SUPERUSER_EMAIL",
            "STAFF_EMAIL",
            "first_superuser",
            "staff_email",
        ),
    )
    first_superuser_password: str = Field(
        default="changethis",
        validation_alias=AliasChoices(
            "FIRST_SUPERUSER_PASSWORD",
            "STAFF_PASSWORD",
            "first_superuser_password",
            "staff_password",
        ),
    )
    ticket_rate_limit: int = 10
    ticket_rate_window_seconds: int = 60

    @property
    def staff_email(self) -> str:
        return self.first_superuser

    @property
    def staff_password(self) -> str:
        return self.first_superuser_password


settings = Settings()
