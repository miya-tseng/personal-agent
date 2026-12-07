import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]

load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_MODELS = {
    "gemini": "gemini-flash-latest",
    "anthropic": "claude-opus-5-5",
}

DEFAULT_FALLBACK_MODELS = {
    "gemini": "gemini-3.1-flash-lite,gemini-3.5-flash-lite",
    "anthropic": "",
}

STORAGE_BACKENDS = {"firestore", "memory"}


def _parse_list(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    llm_provider: str
    model: str
    fallback_models: tuple[str, ...]
    timezone: str
    default_city: str
    google_maps_api_key: str
    prompts_dir: Path
    mcp_config_file: Path
    skills_dir: Path
    knowledge_dir: Path
    data_dir: Path
    embedding_model: str
    embedding_cache_dir: str | None
    line_channel_secret: str
    line_channel_access_token: str
    line_allowed_user_ids: frozenset[str]
    owner_user_id: str
    server_host: str
    server_port: int
    public_base_url: str
    task_token: str
    storage_backend: str
    gcp_project: str
    firestore_database: str
    token_encryption_key: str
    google_oauth_client_id: str
    google_oauth_client_secret: str

    @property
    def vector_store_dir(self) -> Path:
        return self.data_dir / "vector_store"

    def is_owner(self, user_id: str) -> bool:
        return bool(self.owner_user_id) and user_id == self.owner_user_id


def load_settings() -> Settings:
    data_dir = Path(os.getenv("DATA_DIR", PROJECT_ROOT / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    llm_provider = os.getenv("LLM_PROVIDER", "gemini").lower()
    if llm_provider not in DEFAULT_MODELS:
        raise SystemExit(f"LLM_PROVIDER 只能是 {', '.join(DEFAULT_MODELS)}")
    storage_backend = os.getenv("STORAGE_BACKEND", "firestore").lower()
    if storage_backend not in STORAGE_BACKENDS:
        raise SystemExit(f"STORAGE_BACKEND 只能是 {', '.join(sorted(STORAGE_BACKENDS))}")
    allowed_user_ids = frozenset(_parse_list(os.getenv("LINE_ALLOWED_USER_IDS", "")))
    owner_user_id = os.getenv("OWNER_USER_ID", "")
    if not owner_user_id and len(allowed_user_ids) == 1:
        owner_user_id = next(iter(allowed_user_ids))
    return Settings(
        llm_provider=llm_provider,
        model=os.getenv("AGENT_MODEL") or DEFAULT_MODELS[llm_provider],
        fallback_models=_parse_list(os.getenv("AGENT_FALLBACK_MODELS", DEFAULT_FALLBACK_MODELS[llm_provider])),
        timezone=os.getenv("TIMEZONE", "Asia/Taipei"),
        default_city=os.getenv("DEFAULT_CITY", "台北"),
        google_maps_api_key=os.getenv("GOOGLE_MAPS_API_KEY", ""),
        prompts_dir=PROJECT_ROOT / "prompts",
        mcp_config_file=Path(os.getenv("MCP_CONFIG_FILE", PROJECT_ROOT / "mcp_servers.json")),
        skills_dir=Path(os.getenv("SKILLS_DIR", PROJECT_ROOT / "skills")),
        knowledge_dir=Path(os.getenv("KNOWLEDGE_DIR", PROJECT_ROOT / "knowledge")),
        data_dir=data_dir,
        embedding_model=os.getenv("EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"),
        embedding_cache_dir=os.getenv("EMBEDDING_CACHE_DIR") or None,
        line_channel_secret=os.getenv("LINE_CHANNEL_SECRET", ""),
        line_channel_access_token=os.getenv("LINE_CHANNEL_ACCESS_TOKEN", ""),
        line_allowed_user_ids=allowed_user_ids,
        owner_user_id=owner_user_id,
        server_host=os.getenv("HOST", "127.0.0.1"),
        server_port=int(os.getenv("PORT", "8000")),
        public_base_url=os.getenv("PUBLIC_BASE_URL", ""),
        task_token=os.getenv("TASK_TOKEN", ""),
        storage_backend=storage_backend,
        gcp_project=os.getenv("GCP_PROJECT", "gen-lang-client-0602787227"),
        firestore_database=os.getenv("FIRESTORE_DATABASE", "(default)"),
        token_encryption_key=os.getenv("TOKEN_ENCRYPTION_KEY", ""),
        google_oauth_client_id=os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
        google_oauth_client_secret=os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", ""),
    )
