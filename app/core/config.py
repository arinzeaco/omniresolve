"""Application settings.

Values can be overridden with environment variables or a .env file
in the project root. Example:

    DATABASE_URL=postgresql://mac@localhost:5432/omniresolve
    QDRANT_URL=http://localhost:6333
    SECRET_KEY=use-a-long-random-string
    FIRST_SUPERUSER=admin@example.com
    FIRST_SUPERUSER_PASSWORD=changethis
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Env-backed settings. Unknown environment variables are ignored."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "FastAPI Learning API"
    database_url: str = "postgresql://mac@localhost:5432/omniresolve"
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "resolved_tickets"
    qdrant_documents_collection: str = "document_chunks"
    document_storage_dir: str = "storage/documents"
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""
    r2_endpoint: str = ""
    faq_score_threshold: float = 0.72
    excerpt_score_threshold: float = 0.45
    embedding_model: str = "all-MiniLM-L6-v2"
    ollama_embed_model: str = "nomic-embed-text"
    openai_api_key: str = ""
    openai_embedding_model: str = "text-embedding-3-small"
    secret_key: str = "change-this-dev-secret-use-32-bytes"  # used to sign JWTs
    resend_api_key: str = ""
    resend_from_email: str = ""
    # Invite links in email use this origin. Compose and local uvicorn both serve the page.
    public_base_url: str = "http://localhost:8000"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    api_key: str = "dev-api-key-change-me"  # X-API-Key for admin user routes
    # FIRST_SUPERUSER, FIRST_SUPERUSER_EMAIL, and STAFF_EMAIL are one setting.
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
    # FIRST_SUPERUSER_PASSWORD and STAFF_PASSWORD are one setting.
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
    # Extra browser origins for the staff dashboard, comma-separated.
    # Localhost on any port is allowed in main.py so the Vite app can call this API.
    cors_origins: str = ""

    @property
    def staff_email(self) -> str:
        """Same value as first_superuser."""
        return self.first_superuser

    @property
    def staff_password(self) -> str:
        """Same value as first_superuser_password."""
        return self.first_superuser_password


settings = Settings()
