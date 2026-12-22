from pydantic_settings import BaseSettings, SettingsConfigDict
from urllib.parse import quote_plus


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── App ──────────────────────────────────────────────────────────────────
    APP_ENV: str = "development"

    # ── LLM ──────────────────────────────────────────────────────────────────
    LLM_PROVIDER: str = "openai"

    AZURE_OPENAI_ENDPOINT: str = ""
    AZURE_OPENAI_API_KEY: str = ""
    AZURE_OPENAI_DEPLOYMENT: str = ""
    AZURE_OPENAI_EMBEDDING_DEPLOYMENT: str = ""
    AZURE_OPENAI_API_VERSION: str = "2024-02-15-preview"

    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o"

    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-sonnet-4-6"

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3"

    # aliases used by orchestrator (lowercase property names)
    @property
    def llm_provider(self) -> str:
        return self.LLM_PROVIDER

    @property
    def azure_openai_endpoint(self) -> str:
        return self.AZURE_OPENAI_ENDPOINT

    @property
    def azure_openai_api_key(self) -> str:
        return self.AZURE_OPENAI_API_KEY

    @property
    def azure_openai_deployment_name(self) -> str:
        return self.AZURE_OPENAI_DEPLOYMENT

    @property
    def azure_openai_api_version(self) -> str:
        return self.AZURE_OPENAI_API_VERSION

    @property
    def openai_api_key(self) -> str:
        return self.OPENAI_API_KEY

    @property
    def openai_model(self) -> str:
        return self.OPENAI_MODEL

    @property
    def anthropic_api_key(self) -> str:
        return self.ANTHROPIC_API_KEY

    @property
    def anthropic_model(self) -> str:
        return self.ANTHROPIC_MODEL

    # ── Database ──────────────────────────────────────────────────────────────
    SYSTEM_DB_HOST: str = "localhost"
    SYSTEM_DB_PORT: int = 3306
    SYSTEM_DB_NAME: str = ""
    SYSTEM_DB_USER: str = ""
    SYSTEM_DB_PASSWORD: str = ""
    SYSTEM_DB_SSL_CA: str = ""  # Path to CA cert; leave empty to disable SSL

    @property
    def database_url(self) -> str:
        password = quote_plus(self.SYSTEM_DB_PASSWORD)
        return f"mysql+pymysql://{self.SYSTEM_DB_USER}:{password}@{self.SYSTEM_DB_HOST}:{self.SYSTEM_DB_PORT}/{self.SYSTEM_DB_NAME}"

    @property
    def database_connect_args(self) -> dict:
        if self.SYSTEM_DB_SSL_CA:
            return {"ssl": {"ca": self.SYSTEM_DB_SSL_CA}}
        return {}

    # ── Auth / Security ───────────────────────────────────────────────────────
    SECRET_KEY: str = ""
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    CREATION_KEY: str = ""

    # ── Azure AD ──────────────────────────────────────────────────────────────
    AZURE_TENANT_ID: str = ""
    AZURE_CLIENT_ID: str = ""

    # ── CORS ──────────────────────────────────────────────────────────────────
    # Comma-separated allowed origins. Replaces a wildcard "*", which is an
    # unsafe combination with allow_credentials=True — credentialed requests
    # (including this API's httponly refresh-token cookie) shouldn't be
    # allowed from an arbitrary origin. Set this to the real frontend
    # origin(s) via env var in each deployment.
    CORS_ALLOWED_ORIGINS: str = "http://localhost:5173,http://localhost:3000"

    @property
    def cors_allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ALLOWED_ORIGINS.split(",") if o.strip()]

    # ── Azure AI Search ───────────────────────────────────────────────────────
    AZURE_SEARCH_ENDPOINT: str = ""
    AZURE_SEARCH_KEY: str = ""

    AZURE_SEARCH_ONTOLOGY_TERMS_INDEX: str = ""
    AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX: str = ""
    AZURE_SEARCH_BUSINESS_RULES_INDEX: str = ""
    AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX: str = ""
    AZURE_SEARCH_QUERY_EXAMPLES_INDEX: str = ""

    AZURE_SEARCH_DOCUMENT_CHUNKS_INDEX: str = ""
    AZURE_SEARCH_DOCUMENT_PROFILES_INDEX: str = ""
    AZURE_SEARCH_DOCUMENT_TABLE_DESCRIPTIONS_INDEX: str = ""

    # ── Azure Document Intelligence ───────────────────────────────────────────
    AZURE_DI_ENDPOINT: str = ""
    AZURE_DI_KEY: str = ""

    # ── Azure Blob Storage ────────────────────────────────────────────────────
    AZURE_BLOB_CONNECTION_STRING: str = ""
    AZURE_BLOB_CONTAINER: str = ""

    # ── Redis ─────────────────────────────────────────────────────────────────
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: str = ""

    # ── Anomaly Detection ─────────────────────────────────────────────────────
    ANOMALY_RESULTS_DIR: str = "anomaly_results"

    # ── Deployment-specific NL-to-SQL behavior ────────────────────────────────
    # For deployments with a small, well-curated ontology catalog (e.g. PVR):
    # replaces embedding-based term/table retrieval with a catalog-grounded LLM
    # extraction + deterministic table_mappings intersection (see
    # app/domain/nl_to_sql/intent_extraction.py). Off by default — other
    # deployments keep the existing embedding-driven pipeline.
    DETERMINISTIC_INTENT_EXTRACTION: bool = False


settings = Settings()

# Per-request runtime overrides (workspace-level LLM config).
# Keys are lowercase setting names; set/clear per request context if needed.
_runtime_overrides: dict = {}


def get_runtime_override(key: str):
    return _runtime_overrides.get(key)
