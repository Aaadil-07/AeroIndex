"""Runtime settings, read from environment variables (see ../.env.example)."""
import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo
from pathlib import Path
from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(ENV_FILE)


IST = ZoneInfo("Asia/Kolkata")


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default
def _float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, default))
        return value if 0.0 <= value <= 1.0 else default
    except (TypeError, ValueError):
        return default


def _list(name: str, default: str) -> list:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv(
        "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/airfare"))
    cors_origins: list = field(default_factory=lambda: _list("CORS_ORIGINS", "http://localhost:3000"))
    admin_token: str = field(default_factory=lambda: os.getenv("ADMIN_TOKEN", ""))

    # LLM chatbot (Ollama)
    ollama_host: str = field(default_factory=lambda: os.getenv("OLLAMA_HOST", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: os.getenv("OLLAMA_MODEL", "qwen2.5:7b"))

        # RAG configuration
    rag_min_score: float = field(
        default_factory=lambda: _float("RAG_MIN_SCORE", 0.58)
    )

    # primary provider (scraper worker agents)
    scraper_max_concurrent: int = field(default_factory=lambda: _int("SCRAPER_MAX_CONCURRENT", 5))
    scraper_timeout: int = field(default_factory=lambda: _int("SCRAPER_TIMEOUT", 240))
    scraper_headless: bool = field(default_factory=lambda: _bool("SCRAPER_HEADLESS", False))

    # secondary provider: "none" | "demo" | "package.module:ClassName" (an ApiFareProvider subclass)
    fallback_provider: str = field(default_factory=lambda: os.getenv("FALLBACK_PROVIDER", "none"))
    # use the fallback when the validated scraper rows are fewer than this
    min_valid_rows: int = field(default_factory=lambda: _int("MIN_VALID_ROWS", 3))

    # scheduler
    scheduler_enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", True))
    scheduler_tick_seconds: int = field(default_factory=lambda: _int("SCHEDULER_TICK_SECONDS", 30))
    retry_minutes: int = field(default_factory=lambda: _int("RETRY_MINUTES", 10))

    # API protection
    refresh_cooldown_seconds: int = field(default_factory=lambda: _int("REFRESH_COOLDOWN_SECONDS", 120))
    max_pending_jobs: int = field(default_factory=lambda: _int("MAX_PENDING_JOBS", 10))
    stale_after_minutes: int = field(default_factory=lambda: _int("STALE_AFTER_MINUTES", 180))

    # include synthetic 'demo' rows in analytics (development only)
    demo_mode: bool = field(default_factory=lambda: _bool("DEMO_MODE", False))

    @property
    def demo_clause(self) -> str:
        """SQL fragment (no user input) that hides synthetic rows unless DEMO_MODE is on."""
        return "TRUE" if self.demo_mode else "f.provider <> 'demo'"


def get_settings() -> Settings:
    return Settings()
