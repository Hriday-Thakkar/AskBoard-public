from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_ENV: str = "development"

    DATABASE_URL: str = "mysql+asyncmy://app_user:password@mysql:3306/qna"
    REDIS_URL: str = "redis://redis:6379/0"

    JWT_PRIVATE_KEY: str = ""
    JWT_PUBLIC_KEY: str = ""

    # Required for /auth/oauth2-callback to accept X-Auth-Request-* identity
    # headers. Unset (the default) means the callback refuses every request —
    # fail closed, since those headers are otherwise a trivial impersonation
    # vector for anyone with network access to this service. Set this to a
    # random secret and configure the same value in the OAuth2 reverse proxy
    # sitting in front of this service, which must strip any client-supplied
    # copy of this header and set its own.
    OAUTH2_PROXY_SHARED_SECRET: str = ""

    CORS_ORIGINS: str = (
        "http://localhost:8080,http://localhost:8000,http://localhost:5173"
    )
    FRONTEND_URL: str = "http://localhost:8080"

    # Bootstrap — set once to create the first admin; ignored once an admin exists
    ADMIN_USERNAME: str = ""
    ADMIN_PASSWORD: str = ""

    # Course grader account — base64 of a bcrypt hash published by course staff.
    # When set, startup keeps an ADMIN user named "grader" with this hash, so
    # staff can sign in to your deployment without you sharing a password.
    GRADER_PASSWORD_HASH: str = ""

    # --- RAG ingestion (docs/design-rag.md sections 8.1 and 10) ---
    # Where source snapshots live (a named volume in production).
    RAG_DATA_DIR: str = "/data/rag"
    # Repositories may only be cloned from these hosts (comma-separated).
    # Empty means "just GITLAB_HOST".
    RAG_GIT_HOSTS: str = ""
    # The only host that ever receives GITLAB_ACCESS_TOKEN.
    GITLAB_HOST: str = "git.doit.wisc.edu"
    # Runtime secret used to clone private course repositories. Set it in .env on
    # the machine that runs the app; never commit it and never store it as a
    # CI/CD variable.
    GITLAB_ACCESS_TOKEN: str = ""

    # --- RAG answering (docs/design-rag.md section 10) ---
    # The model services, reached over the Compose network (no published ports).
    INFINITY_URL: str = "http://infinity:7997"
    OLLAMA_URL: str = "http://ollama:11434"
    CHROMA_URL: str = "http://chroma:8000"
    # Per-request limit for Infinity. One ingestion batch of 32 chunks through
    # gte-Qwen2-1.5B on the 4-vCPU VM takes minutes, far past the old 60 s.
    INFINITY_TIMEOUT_SECONDS: float = 600.0
    # Global kill switch for auto-answering new questions.
    RAG_AUTO_ANSWER_ENABLED: bool = True
    # Defaults used by auto-answer. /rag/compare takes all three per request.
    RAG_DEFAULT_PROFILE: str = "sliding-window"
    RAG_SIMILARITY_THRESHOLD: float = 0.40
    RAG_GENERATION_MODEL: str = "qwen2.5:1.5b"
    RAG_SYSTEM_PROMPT: str = (
        "Only use the information provided in the tagged context to answer "
        "questions. If the context does not contain enough information to answer, "
        "say so rather than guessing."
    )
    RAG_TOP_K: int = 4
    # Abuse control: auto-answers per asking user per clock hour, and the most
    # auto-answers queued or running at once in this process.
    RAG_MAX_AUTO_ANSWERS_PER_USER_PER_HOUR: int = 10
    RAG_MAX_QUEUE: int = 10

    @property
    def rag_git_hosts_list(self) -> list[str]:
        hosts = [h.strip().lower() for h in self.RAG_GIT_HOSTS.split(",") if h.strip()]
        return hosts or [self.GITLAB_HOST.lower()]

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",")]

    @property
    def is_development(self) -> bool:
        return self.APP_ENV == "development"


settings = Settings()
